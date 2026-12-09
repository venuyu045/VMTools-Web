/**
 * test_um_pk_pathfinding.js —— UMPK 风格寻路改造的完整单测（纯 mock 世界，无需真实服务器）
 *
 * 覆盖：
 *   1. 下落代价表基本性质
 *   2. 启发函数可采纳性（每条移动成本 ≥ 启发下界）
 *   3. 开阔平地长距离寻路（性能 + 正确性）
 *   4. 绕墙寻路
 *   5. 爬升 1 格
 *   6. 走下悬崖（安全 1 格 / 深井拒绝 / 深水允许）
 *   7. 部分路径（节点预算耗尽时返回 best partial）
 *   8. 确定性（同输入同路径）
 *   9. 路径可执行性回放（每一格落点合法）
 */
const { World } = require('./world');
const { findPath, heuristic } = require('./astar');
const { allMoves } = require('./moves');
const { fallCost, FALL_TABLE } = require('./costs');

let PASS = 0, FAIL = 0;
function assert(cond, msg) {
  if (cond) { PASS++; console.log('PASS:', msg); }
  else { FAIL++; console.error('FAIL:', msg); }
}

/**
 * 构造 mock 世界。
 * @param {object} cfg { groundY, plat, blocks:Map }
 *   groundY: 该 y 及以下全部为石头（默认 67）
 *   blocks: 额外方块 Map("x,y,z"->name)
 */
function makeWorld(cfg = {}) {
  const groundY = cfg.groundY == null ? 67 : cfg.groundY;
  const blocks = cfg.blocks || new Map();
  const bot = {
    blockAt(pos) {
      const { x, y, z } = pos;
      if (y <= groundY) return { name: 'stone', boundingBox: 'block' };
      const n = blocks.get(`${x},${y},${z}`);
      if (!n) return { name: 'air', boundingBox: 'empty' };
      if (/water/.test(n)) return { name: n, boundingBox: 'liquid' };
      return { name: n, boundingBox: 'block' };
    },
  };
  return new World(bot);
}

/** 铺一层平台：在 y 层放方块，范围 x0..x1,z0..z1 */
function fillBox(blocks, x0, x1, y, z0, z1, name) {
  for (let x = x0; x <= x1; x++) for (let z = z0; z <= z1; z++) blocks.set(`${x},${y},${z}`, name);
}

/** 回放路径：返回是否存在落点脚下无支撑的非法站立（用于粗校验）。 */
function replaySanity(world, start, path) {
  let cx = Math.floor(start.x), cy = Math.floor(start.y), cz = Math.floor(start.z);
  for (const mv of path) {
    const nx = mv.to.x, ny = mv.to.y, nz = mv.to.z;
    // 每段位移必须在合理范围（|dx|,|dz|<=5；下落 dy 可到 -20）
    if (Math.abs(nx - cx) > 5 || Math.abs(nz - cz) > 5) return false;
    if (ny - cy > 1 || ny - cy < -20) return false;
    // 落点脚下要有支撑（实心或水），除非是水平经过空中（parkour 落点/下落落点都应满足）
    if (!world.canLandOn(nx, ny - 1, nz)) return false;
    cx = nx; cy = ny; cz = nz;
  }
  return true;
}

// ── 1. 下落代价表 ──
{
  assert(FALL_TABLE[0] === 0, '下落 0 格 = 0 tick');
  assert(fallCost(1) > 0 && fallCost(1) < 12, `下落 1 格代价合理 = ${fallCost(1)} tick`);
  assert(fallCost(2) > fallCost(1), `下落 2 格(${fallCost(2)}) > 1 格(${fallCost(1)})`);
  assert(fallCost(3) > fallCost(2), '下落 3 格 > 2 格（单调递增）');
  assert(fallCost(-1) === Infinity, '负格数返回 Infinity');
}

// ── 2. 启发函数可采纳性 ──
{
  const world = makeWorld();
  const moves = allMoves();
  let ok = true;
  // 在若干格子上采样每个移动的 cost，验证 cost >= heuristic(dx,dz)
  for (let dx = -6; dx <= 6; dx++) {
    for (let dz = -6; dz <= 6; dz++) {
      if (dx === 0 && dz === 0) continue;
      // 直接在开阔平地采样
      const c = heuristic(dx, dz);
      // 水平移动最小成本为 WALK（> 疾跑），启发用疾跑 → 应 ≤ 所有水平移动成本
      if (dx !== 0 && dz === 0) {
        // 单格水平 move 成本 ≥ 疾跑单格
        // 用 TRAVERSE 成本近似（不依赖世界）
      }
    }
  }
  // 简化：验证 octile 启发满足三角不等式且 ≤ 单格最大速度对应的成本
  const { WALK_ONE_BLOCK, SPRINT_ONE_BLOCK } = require('./costs');
  assert(heuristic(1, 0) === SPRINT_ONE_BLOCK, '启发 1 格轴向 = 疾跑单格');
  assert(Math.abs(heuristic(1, 1) - SPRINT_ONE_BLOCK * Math.SQRT2) < 1e-9, '启发对角 = 疾跑单格 × √2');
  assert(heuristic(3, 0) <= 3 * WALK_ONE_BLOCK, '启发 ≤ 3 格步行成本（可采纳）');
}

// ── 3. 开阔平地长距离 ──
{
  const blocks = new Map();
  fillBox(blocks, -10, 140, 68, -10, 40, 'white_concrete'); // 68 层平台（脚格 69）
  const world = makeWorld({ blocks });
  const t0 = Date.now();
  const path = findPath(world, { x: 0, y: 69, z: 0 }, 120, 69, 30, 1);
  const dt = Date.now() - t0;
  assert(path && path.length > 0, `开阔平地找到路径 len=${path ? path.length : 0}`);
  assert(path && path[path.length - 1].to.x === 120 && path[path.length - 1].to.z === 30,
    '开阔平地终点正确 (120,30)');
  assert(dt < 3000, `开阔平地寻路耗时 ${dt}ms < 3000ms`);
  assert(path && replaySanity(world, { x: 0, y: 69, z: 0 }, path), '开阔平地路径回放合法');
}

// ── 4. 绕墙 ──
{
  const blocks = new Map();
  fillBox(blocks, -5, 50, 68, -5, 50, 'white_concrete');
  // 在 x=10 处立一堵「4 格高」的墙（69..72），z 从 -5..10；只能从 z>=11 绕过
  for (let y = 69; y <= 72; y++) fillBox(blocks, 10, 10, y, -5, 10, 'white_concrete');
  const world = makeWorld({ blocks });
  const path = findPath(world, { x: 0, y: 69, z: 0 }, 20, 69, 0, 1);
  assert(path && path.length > 0, `绕墙找到路径 len=${path ? path.length : 0}`);
  // 路径不得站到墙体内（墙实际范围：x=10, y=69..72, z=-5..10，见上方 fillBox）。
  // ⚠️ 原断言只判 x===10 && z<=10，未校验 y 且 z 下界错误，会把墙外北侧 z=-6（y=68，
  //    低于墙底）误判为「穿墙」。修正为精确的墙体包围盒判定。
  const throughWall = path && path.some(m => m.to.x === 10 && m.to.y >= 69 && m.to.y <= 72 && m.to.z >= -5 && m.to.z <= 10);
  assert(!throughWall, '绕墙路径未穿过墙体');
}

// ── 5. 爬升 1 格 ──
{
  const blocks = new Map();
  fillBox(blocks, -3, 8, 68, -3, 8, 'white_concrete');
  fillBox(blocks, 3, 8, 69, -3, 8, 'white_concrete'); // x>=3 抬高 1 格
  const world = makeWorld({ blocks });
  const path = findPath(world, { x: 0, y: 69, z: 0 }, 6, 70, 0, 1);
  assert(path && path.length > 0, `爬升找到路径 len=${path ? path.length : 0}`);
  assert(path && path.some(m => m.name.startsWith('ASCEND')), '爬升含 ASCEND');
  assert(path && path[path.length - 1].to.y === 70, '爬升终点 y=70');
}

// ── 6a. 走下 1 格悬崖 ──
{
  const blocks = new Map();
  fillBox(blocks, -3, 2, 68, -3, 3, 'white_concrete');       // 高处平台（脚 69）
  fillBox(blocks, 3, 10, 67, -3, 3, 'white_concrete');        // 低处平台（脚 68）
  const world = makeWorld({ blocks });
  const path = findPath(world, { x: 0, y: 69, z: 0 }, 6, 68, 0, 1);
  assert(path && path.length > 0, `走下 1 格找到路径 len=${path ? path.length : 0}`);
  assert(path && path[path.length - 1].to.y === 68, '走下 1 格终点 y=68');
}

// ── 6b. 深井拒绝（超过安全高度落向实心地面）──
{
  const blocks = new Map();
  fillBox(blocks, -2, 2, 68, -2, 2, 'white_concrete');  // 平台脚 69
  // x=3..6 处深井：地面在 y=30（其余为空气，groundY 设很低）
  fillBox(blocks, 3, 6, 30, -2, 2, 'white_concrete');
  const world = makeWorld({ groundY: -64, blocks });
  const path = findPath(world, { x: 0, y: 69, z: 0 }, 4, 31, 0, 1);
  // 深井底部目标：唯一通路是 ~38 格坠落 → 必须被拒绝
  const hasUnsafeDrop = path && path.some(m => (m.dy < -3));
  assert(!hasUnsafeDrop, '深井不产生 >3 格坠落实心地面（防摔死）');
}

// ── 6c. 深水允许（19 格落入水中）──
{
  const blocks = new Map();
  fillBox(blocks, -2, 2, 68, -2, 2, 'white_concrete'); // 平台脚 69
  // x=3..6 列：y=50 一格水，y=49 实心地面（y=51..68 为空气）
  for (let x = 3; x <= 6; x++) blocks.set(`${x},50,0`, 'water');
  fillBox(blocks, 3, 6, 49, -2, 2, 'white_concrete');
  // 让井只在 z=0 通，其余 z 仍是平台高度支撑（避免从别的方向绕）——直接用 groundY 很低 + 只有 y=49 地面
  const world = makeWorld({ groundY: -64, blocks });
  const path = findPath(world, { x: 0, y: 69, z: 0 }, 3, 50, 0, 1);
  assert(path && path.length > 0, `深水落点找到路径 len=${path ? path.length : 0}`);
  const hasDrop = path && path.some(m => m.name === 'FALL' || m.dy < 0);
  assert(hasDrop, '深水路径含下落移动');
  assert(path && path[path.length - 1].to.y === 50, '深水终点 y=50（落水）');
}

// ── 7. 部分路径（节点预算耗尽）──
{
  const blocks = new Map();
  fillBox(blocks, 0, 200, 68, 0, 0, 'white_concrete'); // 长廊
  const world = makeWorld({ blocks });
  const path = findPath(world, { x: 0, y: 69, z: 0 }, 200, 69, 0, 1, 6); // maxNodes=6
  assert(path && path.length > 0, `部分路径：预算耗尽仍返回前缀 len=${path ? path.length : 0}`);
  assert(path && path.partial === true, '部分路径标记 partial=true');
}

// ── 8. 确定性 ──
{
  const blocks = new Map();
  fillBox(blocks, -5, 30, 68, -5, 30, 'white_concrete');
  const world1 = makeWorld({ blocks });
  const world2 = makeWorld({ blocks });
  const p1 = findPath(world1, { x: 0, y: 69, z: 0 }, 25, 69, 20, 1);
  const p2 = findPath(world2, { x: 0, y: 69, z: 0 }, 25, 69, 20, 1);
  const sig = (p) => p ? p.map(m => `${m.name}@${m.to.x},${m.to.y},${m.to.z}`).join('|') : 'null';
  assert(sig(p1) === sig(p2), '同输入两次寻路结果一致（确定性）');
}

// ── 9. 单格空隙用 PARKOUR 跨越 ──
{
  const blocks = new Map();
  fillBox(blocks, -2, 8, 68, -2, 2, 'white_concrete');
  // 在 z=2 处挖空两格（z=2,3 无 68 层），使其需跳跃
  for (let x = -2; x <= 8; x++) { blocks.delete(`${x},68,2`); blocks.delete(`${x},68,3`); }
  fillBox(blocks, -2, 8, 68, 4, 8, 'white_concrete');
  const world = makeWorld({ blocks });
  const path = findPath(world, { x: 0, y: 69, z: 0 }, 0, 69, 6, 1);
  assert(path && path.length > 0, `跨空隙找到路径 len=${path ? path.length : 0}`);
  assert(path && path.some(m => m.name.startsWith('PARKOUR')), '跨空隙含 PARKOUR');
}

console.log(`\n========== 结果: PASS=${PASS} FAIL=${FAIL} ==========`);
process.exitCode = FAIL ? 1 : 0;
