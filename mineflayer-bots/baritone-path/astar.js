/**
 * astar.js —— A* 寻路核心（参考 UMPK `AStarPathFinder` / `BinaryHeapOpenSet` / `GoalBlock` 重写）
 *
 * 相对旧版的关键改进：
 *   1) 开放集改为支持「减少键（decrease-key）」的二叉堆（见 hashHeap.js）：同一格找到更优
 *      路径时原地更新并上浮，不再重复 push 同一节点——旧版重复入堆会让热格反复展开，
 *      在 20k 节点预算下极易搜不完。
 *   2) 启发函数改为「八角距离（octile）+ 疾跑速度」且【不含垂直项】——与 UMPK 一致。
 *      垂直项会高估剩余代价，使 A* 在纯爬升地形上关闭不该关闭的节点；UMPK 实测去掉垂直项
 *      后最优路径成本不变、节点数不增（详见 GoalBlock.DistanceHeuristic 注释）。
 *      该启发严格可采纳：任何移动单元的成本都 ≥ 启发每格的疾跑成本。
 *   3) 增加「最佳部分路径（best partial path）」：当超时/超节点/区块未加载时，返回已探索到
 *      的最优前缀（按 H + 0.5G 评分），让执行器先走一段再重规划，而不是直接 no_path。
 *   4) 搜索循环内按 1024 节点粒度检查墙钟超时；支持 deadline 传入。
 *   5) 节点键打包为单个 Number（20+20+12 位），越界回退字符串；显著降低 Map 开销。
 *
 * 兼容性：`findPath(world, start, goalX,goalY,goalZ, maxOffset, maxNodes, opts)`
 *   返回 movement 序列数组（含 name/dx/dy/dz/from/to）；未找到返回 null。
 *   数组上附加 `.partial`（是否部分路径）与 `.reason`（原因），不影响旧调用方。
 */

const { allMoves, COST_INF } = require('./moves');
const { PathHeap } = require('./hashHeap');
const { SPRINT_ONE_BLOCK } = require('./costs');

// ────────────────────────────── 节点键打包 ──────────────────────────────
// 20 位 x、20 位 z、12 位 y：世界范围 ±524288、y∈[-2048,2047]。
// 组合后最大约 4.5e15 < 2^53-1，可安全用 Number 作 Map 键（比字符串快很多）。
const PACK_OFF = 524288;
const PACK_YOFF = 2048;
const PACK_MASK = 1048576; // 2^20
const PACK_YMASK = 4096;   // 2^12

function packKey(x, y, z) {
  if (x < -PACK_OFF || x >= PACK_OFF || z < -PACK_OFF || z >= PACK_OFF
    || y < -PACK_YOFF || y >= PACK_YOFF + PACK_YMASK) {
    return `${x},${y},${z}`; // 越界回退字符串键（罕见）
  }
  return (((x + PACK_OFF) * PACK_MASK) + (z + PACK_OFF)) * PACK_YMASK + (y + PACK_YOFF);
}

// ────────────────────────────── 启发函数 ──────────────────────────────
/**
 * 八角距离（octile）启发，按疾跑速度计价，不含垂直项（可采纳）。
 * 对角线每格 = SPRINT_ONE_BLOCK * √2，直线每格 = SPRINT_ONE_BLOCK。
 */
function heuristic(dx, dz) {
  const ax = Math.abs(dx), az = Math.abs(dz);
  const diag = Math.min(ax, az);
  const straight = Math.max(ax, az) - diag;
  return diag * SPRINT_ONE_BLOCK * Math.SQRT2 + straight * SPRINT_ONE_BLOCK;
}

/**
 * 目标判定（保持旧版语义，兼容既有单测/调用）：
 *   maxOffset === 1：水平必须与目标格一致（x,z 完全相等），y 偏差 ≤ 1；
 *   maxOffset  > 1：水平允许 ±maxOffset，y 允许 ±3。
 */
function makeGoalTest(goalX, goalY, goalZ, maxOffset) {
  const yTol = maxOffset === 1 ? 1 : 3;
  const hTol = maxOffset === 1 ? 0 : maxOffset;
  return (x, y, z) =>
    Math.abs(x - goalX) <= hTol
    && Math.abs(z - goalZ) <= hTol
    && Math.abs(y - goalY) <= yTol;
}

// ────────────────────────────── 起终点修正 ──────────────────────────────
/**
 * 起点修正：若脚格被方块占据但头格可穿 → 说明身体嵌在方块里、实际站在更高一格，sy++。
 *
 * ⚠️ 刻意【不做】UMPK 的「悬空起点向下扫描重定位」：本项目生产环境 Via 代理不推送
 * blockUpdate，客户端 world 可能读到「旧 air」（交接文档明确记录），若因脚下读到 air
 * 就把起点下移，会把起点错误地放到更低的平台，导致规划出完全错误的路径。起点保持在
 * bot 真实坐标（botFoot）即可，脚下安全由调用方 ensure_standable / 落地校验兜底。
 */
function resolveStart(world, sx, sy, sz) {
  if (!world.canWalkThrough(sx, sy, sz) && world.canWalkThrough(sx, sy + 1, sz)) {
    return sy + 1;
  }
  return sy;
}

/**
 * A* 寻路。
 * @param {World} world
 * @param {{x:number,y:number,z:number}} start bot 脚格（bot 站在 (x,y-1,z) 方块顶）
 * @param {number} goalX @param {number} goalY @param {number} goalZ 目标（方块坐标）
 * @param {number} maxOffset 水平容差
 * @param {number} maxNodes 搜索节点上限（防爆炸）
 * @param {object} [opts] { deadline, maxFallHeight, maxFallHeightWater, allowParkour, allowSprint, allowScaffold }
 * @returns {null|Array<{name,dx,dy,dz,from,to}>}
 */
function findPath(world, start, goalX, goalY, goalZ, maxOffset = 1, maxNodes = 20000, opts = {}) {
  const moves = allMoves(opts);
  const isGoal = makeGoalTest(goalX, goalY, goalZ, maxOffset);
  const keyOf = packKey;

  let sx = Math.floor(start.x), sy = Math.floor(start.y), sz = Math.floor(start.z);
  sy = resolveStart(world, sx, sy, sz);

  // 起点已是目标
  if (isGoal(sx, sy, sz)) {
    const empty = [];
    empty.partial = false;
    empty.reason = 'already_there';
    return empty;
  }

  const open = new PathHeap(4096);
  const nodes = new Map();

  const startNode = {
    x: sx, y: sy, z: sz, g: 0,
    h: heuristic(goalX - sx, goalZ - sz),
    f: 0, parent: null, moveName: null, closed: false, heapIndex: -1, seq: 0,
  };
  startNode.f = startNode.g + startNode.h;
  open.push(startNode);
  nodes.set(keyOf(sx, sy, sz), startNode);

  let nodesExplored = 0;
  let bestPartialNode = startNode;
  let bestPartialScore = startNode.h + startNode.g * 0.5;
  let aborted = false;
  let abortReason = '';

  const deadline = opts.deadline || 0;

  while (!open.isEmpty()) {
    // 每 1024 节点检查一次墙钟超时（避免每次读时钟拖慢热路径）
    if ((nodesExplored & 1023) === 0 && deadline && Date.now() > deadline) {
      aborted = true; abortReason = 'timeout'; break;
    }
    if (nodesExplored >= maxNodes) { aborted = true; abortReason = 'node_budget'; break; }

    const cur = open.pop();
    cur.closed = true;
    nodesExplored++;

    if (isGoal(cur.x, cur.y, cur.z)) {
      const path = reconstruct(cur);
      path.partial = false;
      path.reason = 'done';
      return path;
    }

    for (let mi = 0; mi < moves.length; mi++) {
      const move = moves[mi];
      const neighbors = move.expand(world, cur.x, cur.y, cur.z);
      for (let ni = 0; ni < neighbors.length; ni++) {
        const nb = neighbors[ni];
        const nx = nb.to.x, ny = nb.to.y, nz = nb.to.z;
        const ng = cur.g + nb.cost;
        const k = keyOf(nx, ny, nz);
        const existing = nodes.get(k);

        if (existing) {
          if (existing.closed) {
            if (existing.g <= ng) continue;
            // 已关闭但找到更优 → 重新打开（标准 A* 一致性假设下少见）
            existing.closed = false;
          } else if (ng >= existing.g) {
            continue;
          }
          existing.g = ng;
          existing.parent = cur;
          existing.moveName = nb.name;
          existing.f = ng + existing.h;
          open.update(existing);
          const score = existing.h + ng * 0.5;
          if (score < bestPartialScore) { bestPartialScore = score; bestPartialNode = existing; }
        } else {
          const h = heuristic(goalX - nx, goalZ - nz);
          const node = {
            x: nx, y: ny, z: nz, g: ng, h, f: ng + h,
            parent: cur, moveName: nb.name, closed: false, heapIndex: -1, seq: 0,
          };
          nodes.set(k, node);
          open.push(node);
          const score = h + ng * 0.5;
          if (score < bestPartialScore) { bestPartialScore = score; bestPartialNode = node; }
        }
      }
    }
  }

  // 未找到完整路径：若探索过有效前缀，返回最佳部分路径
  if (bestPartialNode !== startNode) {
    const path = reconstruct(bestPartialNode);
    path.partial = true;
    path.reason = aborted ? abortReason : 'no_full_path';
    return path;
  }

  return null;
}

/** 由终点回溯出 movement 序列。 */
function reconstruct(end) {
  const path = [];
  let n = end;
  while (n && n.parent) {
    const p = n.parent;
    path.unshift({
      name: n.moveName,
      dx: n.x - p.x,
      dy: n.y - p.y,
      dz: n.z - p.z,
      from: { x: p.x, y: p.y, z: p.z },
      to: { x: n.x, y: n.y, z: n.z },
    });
    n = p;
  }
  return path;
}

module.exports = { findPath, heuristic, packKey, PathHeap, BinaryHeap: PathHeap };
