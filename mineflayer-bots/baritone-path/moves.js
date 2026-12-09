/**
 * moves.js —— baritone / UMPK 风格移动族（Moves）
 *
 * 状态空间 = 3D 方块格 (x, y, z)，y 为 bot「脚所在格」：bot 站在 (x, y-1, z) 方块顶。
 *
 * 相比旧版（固定 24 个静态移动）的改进（参考 UMPK `Moves/` 与 `JumpFeasibility`）：
 *   1) 移动族改为「展开器（expander）」结构：每个移动可以按世界动态决定落点
 *      （下落 FALL / 走下悬崖 DESCEND 需要按实际高度扫描），旧版固定偏移无法表达；
 *   2) 疾跑跳（PARKOUR）引入 UMPK 标定的极限距离、冷启动/助跑判定、起跳地板判定、
 *      对角线肩位判定——避免规划出「跳不过去」的路径；
 *   3) 下落引入「下落代价表」与「落地伤害/落水」判定：超过安全高度（3 格实心地面）
 *      的下落一律判不可行（防止 bot 跳崖摔死）；落水最多允许 20 格（水吸收伤害）；
 *   4) 走下悬崖（DESCEND）按实际下落高度计费 + 落水/安全门控。
 *
 * 兼容性：仍导出 `allMoves()` 与 `COST_INF`，返回的每个 move 带 `name` 与
 * `expand(world,x,y,z)`，供新版 astar.js 使用。
 */

const {
  WALK_ONE_BLOCK,
  DIAGONAL_MULTIPLIER,
  WALK_OFF_BLOCK,
  JUMP_PENALTY,
  COST_INF,
  WATER_SINK_ONE_BLOCK,
  fallCost,
  landingMultiplier,
  fallDamage,
} = require('./costs');
const {
  maxParkourDistance,
  hasRunUp,
  canTakeOffForJump,
  parkourCost,
} = require('./physics');

// ────────────────────────────── 危险方块（不可落/不可走） ──────────────────────────────
const HAZARD_BLOCKS = new Set([
  'lava', 'flowing_lava', 'fire', 'soul_fire', 'magma_block', 'cactus',
  'sweet_berry_bush', 'powder_snow', 'wither_rose', 'campfire', 'soul_campfire',
  'pointed_dripstone',
]);
function isHazardBlock(name) {
  if (!name) return false;
  const n = String(name).split('[')[0];
  return HAZARD_BLOCKS.has(n);
}

// ────────────────────────────── 基础可行性判定 ──────────────────────────────
/** 目标格 (x,y,z) 能站：脚下实心 + 身体 y、y+1 可穿过。 */
function standableAt(world, x, y, z) {
  if (!world.canWalkOn(x, y - 1, z)) return false;
  if (!world.canWalkThrough(x, y, z)) return false;
  if (!world.canWalkThrough(x, y + 1, z)) return false;
  return true;
}

/** 某一列 (x,z) 在脚层 y 与头层 y+1 都能穿过。 */
function columnPassable(world, x, y, z) {
  return world.canWalkThrough(x, y, z) && world.canWalkThrough(x, y + 1, z);
}

/** 水平走（同层）合法性：目标可站 + 身体列可穿。 */
function traverseValid(world, x, y, z, dx, dz) {
  return standableAt(world, x + dx, y, z + dz);
}

/**
 * 爬升 1 格合法性：目标站立面 (nx, y, nz) 实心（脚到 y+1 站其顶）
 * + 目标身体 (y+1,y+2) 可穿 + 源上方 (y+1,y+2) 可穿（跳起空间）。
 */
function ascendValid(world, x, y, z, dx, dz) {
  const nx = x + dx, nz = z + dz;
  if (!world.canWalkOn(nx, y, nz)) return false;
  if (!world.canWalkThrough(nx, y + 1, nz)) return false;
  if (!world.canWalkThrough(nx, y + 2, nz)) return false;
  if (!world.canWalkThrough(x, y + 1, z)) return false;
  if (!world.canWalkThrough(x, y + 2, z)) return false;
  return true;
}

/** 对角水平走：目标可站 + 两个肩位列可穿过（防穿角）。 */
function diagonalValid(world, x, y, z, dx, dz) {
  const nx = x + dx, nz = z + dz;
  if (!standableAt(world, nx, y, nz)) return false;
  if (!columnPassable(world, x + dx, y, z)) return false; // X 侧肩位
  if (!columnPassable(world, x, y, z + dz)) return false; // Z 侧肩位
  return true;
}

/**
 * 疾跑跳合法：水平跨 D 格（跳过 D-1 格空隙）。
 * 综合 UMPK JumpFeasibility/ParkourFeasibility 的关键门控。
 */
function parkourValid(world, x, y, z, dx, dz, D, yDelta, opts) {
  if (!opts.allowParkour || !opts.allowSprint) return false;
  const maxD = maxParkourDistance(yDelta, dx !== 0 && dz !== 0);
  if (D > maxD) return false;
  // 起跳点资格（速度地板/悬挂/液体）
  if (!canTakeOffForJump(world, x, y, z)) return false;
  // 助跑判定（长跳需要起跳点后方有可用地面）
  if (!hasRunUp(world, x, y, z, dx * D, dz * D, yDelta)) return false;

  const stepX = Math.sign(dx);
  const stepZ = Math.sign(dz);
  const nx = x + dx * D, nz = z + dz * D;
  const ny = y + yDelta;

  // 空中途经列（第 1..D-1 格）身体必须可穿过
  for (let i = 1; i < D; i++) {
    const mx = x + stepX * i, mz = z + stepZ * i;
    if (!world.canWalkThrough(mx, y, mz)) return false;
    if (!world.canWalkThrough(mx, y + 1, mz)) return false;
    // 关键：中间列必须是「真空隙」——脚下 (y-1) 不可站立。
    // ⚠️ 实机验证 2026-12-09 发现：旧版只检查中间格脚/头可穿过，平地上 y-1 是实心地面
    //   也能通过该检查 → A* 把平地直线规划成 PARKOUR 疾跑跳 → 执行时连续跳冲过目标掉沟。
    //   真正的疾跑跳只应跨越「下方无落点」的空隙；平地应走 TRAVERSE。
    if (world.canLandOn(mx, y - 1, mz)) return false;
  }
  // 起跳格上方空间（跳起需要）
  if (!world.canWalkThrough(x, y + 1, z) || !world.canWalkThrough(x, y + 2, z)) return false;
  // 落点：脚下可落 + 身体列可穿
  if (!world.canLandOn(nx, ny - 1, nz)) return false;
  if (!world.canWalkThrough(nx, ny, nz) || !world.canWalkThrough(nx, ny + 1, nz)) return false;
  // 落点不得是危险方块
  if (isHazardBlock(world.nameAt(nx, ny - 1, nz))) return false;
  return true;
}

/**
 * 从起跳脚格 y 向下扫描，找第一个「落点/水面」。
 * @returns {null|{landY:number, kind:'solid'|'water', drop:number, hazard:boolean}}
 *   landY = 落点「脚格」；drop = 实际下落格数。
 */
function scanLanding(world, x, y, z, maxScan) {
  // 若脚下就是实心（无下落空间），返回 null（不是下落移动）
  for (let d = 1; d <= maxScan; d++) {
    const cy = y - d;
    const cat = world.blockAt(x, cy, z);
    if (!cat.loaded) return null;
    if (cat.water) {
      // 落水：落在水体格里，脚格 = cy，下落 d 格
      return { landY: cy, kind: 'water', drop: d, hazard: false };
    }
    if (cat.liquid) {
      // 岩浆 → 危险，禁止
      return { landY: cy, kind: 'solid', drop: d, hazard: true };
    }
    if (cat.passable) continue; // 空气/可穿，继续下落
    if (cat.solid) {
      // 落在该方块顶部：脚格 = cy+1，下落 (y-(cy+1)) 格
      const drop = y - (cy + 1);
      return { landY: cy + 1, kind: 'solid', drop, hazard: isHazardBlock(cat.name) };
    }
    return null; // 其它（不应出现）
  }
  return null;
}

/**
 * 下落安全性：给定落点类型与下落格数，判断是否允许，并返回 tick 代价。
 * 规则（移植 UMPK MoveFall/MoveDescend 的高度门控）：
 *   - 落水：drop <= maxFallHeightWater（默认 20）→ 允许，代价 fallCost(drop)（或水中被动下沉）；
 *   - 落实心：drop <= maxFallHeight（默认 3）→ 允许；粘液块任意高度（0 伤害）；干草块在
 *     drop <= maxFallHeight 内允许；超过 3 格的一般地面 → 禁止（防摔死）。
 */
function fallSafety(world, landName, kind, drop, opts) {
  if (kind === 'water') {
    if (drop > opts.maxFallHeightWater) return { ok: false };
    return { ok: true, cost: fallCost(drop) };
  }
  // 实心
  const mult = landingMultiplier(landName);
  const dmg = fallDamage(drop, mult);
  if (mult <= 0) {
    // 粘液块：任意高度 0 伤害
    return { ok: true, cost: fallCost(drop) };
  }
  if (drop <= opts.maxFallHeight) {
    return { ok: true, cost: fallCost(drop) };
  }
  // 超过安全高度：普通地面/干草块都禁止（无血量信息，保守）
  return { ok: false };
}

// ────────────────────────────── 移动族构造 ──────────────────────────────
const DIRS = [[1, 0], [-1, 0], [0, 1], [0, -1]];
const DIAGS = [[1, 1], [1, -1], [-1, 1], [-1, -1]];

function dirName(dx, dz) {
  if (dx === 0 && dz === -1) return 'N';
  if (dx === 0 && dz === 1) return 'S';
  if (dx === 1 && dz === 0) return 'E';
  if (dx === -1 && dz === 0) return 'W';
  if (dx === 1 && dz === 1) return 'SE';
  if (dx === 1 && dz === -1) return 'NE';
  if (dx === -1 && dz === 1) return 'SW';
  if (dx === -1 && dz === -1) return 'NW';
  return '?';
}

/** 构造静态移动（确定性偏移，expand 返回 0/1 个邻居）。 */
function staticMove(name, dx, dy, dz, validFn, costFn) {
  return {
    name, dx, dy, dz,
    expand(world, x, y, z) {
      if (!validFn(world, x, y, z)) return [];
      const c = costFn(world, x, y, z);
      if (!(c < COST_INF)) return [];
      return [{ name, dx, dy, dz, cost: c, to: { x: x + dx, y: y + dy, z: z + dz } }];
    },
  };
}

/**
 * 构造「走下悬崖」移动：向 (dx,dz) 走一步，脚下无地面则向下扫描落点。
 * 这是 DESCEND 的动态实现（旧版仅支持固定 1 格）。
 */
function descentMove(name, dx, dz) {
  return {
    name, dx, dy: -1, dz,
    expand(world, x, y, z) {
      const nx = x + dx, nz = z + dz;
      // 进入目标列：目标层 y 与 y+1 身高必须可穿过（不能是墙）
      if (!world.canWalkThrough(nx, y, nz) || !world.canWalkThrough(nx, y + 1, nz)) return [];
      // 目标脚下若是实心 → 属于同层行走（TRAVERSE 负责），此处不处理
      if (world.canWalkOn(nx, y - 1, nz)) return [];
      // 向下扫描落点
      const scan = scanLanding(world, nx, y, nz, 32);
      if (!scan) return [];
      if (scan.hazard) return [];
      const landName = world.nameAt(nx, scan.landY - 1, nz);
      const safe = fallSafety(world, landName, scan.kind, scan.drop, this._opts || DEFAULT_OPTS);
      if (!safe.ok) return [];
      // 落点身体空间必须可穿过
      if (scan.kind === 'solid') {
        if (!world.canWalkThrough(nx, scan.landY, nz) || !world.canWalkThrough(nx, scan.landY + 1, nz)) return [];
      }
      const cost = WALK_OFF_BLOCK + safe.cost;
      const dy = scan.landY - y;
      return [{ name, dx, dy, dz, cost, to: { x: nx, y: scan.landY, z: nz } }];
    },
  };
}

/**
 * 构造垂直下落移动（FALL）：原地（同 x,z）向下扫描落点。
 */
function fallMove() {
  return {
    name: 'FALL', dx: 0, dy: -1, dz: 0,
    expand(world, x, y, z) {
      // 脚下若已实心 → 没有下落空间，不是 Fall 移动（避免 drop=0 自环）
      if (world.canWalkOn(x, y - 1, z)) return [];
      const scan = scanLanding(world, x, y, z, 32);
      if (!scan || scan.drop <= 0) return [];
      // 若脚下第一格就是实心（无下落），scanLanding 会返回 null，此处已排除
      if (scan.hazard) return [];
      const landName = world.nameAt(x, scan.landY - 1, z);
      const safe = fallSafety(world, landName, scan.kind, scan.drop, this._opts || DEFAULT_OPTS);
      if (!safe.ok) return [];
      if (scan.kind === 'solid') {
        if (!world.canWalkThrough(x, scan.landY, z) || !world.canWalkThrough(x, scan.landY + 1, z)) return [];
      }
      const dy = scan.landY - y;
      return [{ name: 'FALL', dx: 0, dy, dz: 0, cost: safe.cost, to: { x, y: scan.landY, z } }];
    },
  };
}

const DEFAULT_OPTS = {
  allowParkour: true,
  allowSprint: true,
  allowScaffold: true,
  // 是否把「搭柱（PILLAR）」纳入 A* 图。默认关闭：在开阔/平台上无条件生成 PILLAR 会让
  // A* 向天空无限「搭柱上升」浪费节点预算；需要垫方块时由 pathfinder 的 scaffold 兜底
  // 或上层直接调用 scaffold_to。保留该移动实现，按需通过 allowPillar:true 开启。
  allowPillar: false,
  maxFallHeight: 3,
  maxFallHeightWater: 20,
};

/**
 * 构造全部移动族。
 * @param {object} [opts]
 * @returns {Array}
 */
function allMoves(opts = {}) {
  const o = Object.assign({}, DEFAULT_OPTS, opts);
  const moves = [];

  for (const [dx, dz] of DIRS) {
    const dn = dirName(dx, dz);
    // 水平走
    moves.push(staticMove('TRAVERSE_' + dn, dx, 0, dz,
      (w, x, y, z) => traverseValid(w, x, y, z, dx, dz),
      () => WALK_ONE_BLOCK));
    // 爬升 1 格
    moves.push(staticMove('ASCEND_' + dn, dx, 1, dz,
      (w, x, y, z) => ascendValid(w, x, y, z, dx, dz),
      () => WALK_ONE_BLOCK + JUMP_PENALTY));
    // 走下悬崖（动态下落）
    const dm = descentMove('DESCEND_' + dn, dx, dz);
    dm._opts = o;
    moves.push(dm);
    // 疾跑跳（平跳跨空隙 D=2..3，保守上限；D=3 可跨越 2 格空隙，覆盖建造平台常见缺口）
    for (let D = 2; D <= 3; D++) {
      moves.push(staticMove(`PARKOUR${D}_` + dn, dx * D, 0, dz * D,
        (w, x, y, z) => parkourValid(w, x, y, z, dx, dz, D, 0, o),
        () => parkourCost(dx * D, dz * D, 0, fallCost)));
    }
    // 说明：不生成「上跳跨空隙（PARKOUR*UP）」——多格上跳风险高且与简单 ASCEND 竞争，
    // 建造场景用 ASCEND（1 格台阶）+ 水平 PARKOUR 已足够，保守优先。
  }

  // 对角水平走
  for (const [dx, dz] of DIAGS) {
    const dn = dirName(dx, dz);
    moves.push(staticMove('DIAGONAL_' + dn, dx, 0, dz,
      (w, x, y, z) => diagonalValid(w, x, y, z, dx, dz),
      () => WALK_ONE_BLOCK * DIAGONAL_MULTIPLIER));
  }

  // 垂直下落
  const fm = fallMove();
  fm._opts = o;
  moves.push(fm);

  // 搭柱（PILLAR）——供需要垫方块的场景（executor 会转 scaffold 兜底）。默认关闭
  // （见 allowPillar 注释），避免 A* 向天空无限搭柱膨胀搜索。
  if (o.allowPillar) {
    moves.push(staticMove('PILLAR', 0, 1, 0,
      (w, x, y, z) => w.canWalkThrough(x, y + 1, z) && w.canWalkThrough(x, y + 2, z),
      () => WALK_ONE_BLOCK + JUMP_PENALTY + 10));
  }

  return moves;
}

module.exports = {
  allMoves,
  COST_INF,
  // 内部辅助导出（测试用）
  _internal: { scanLanding, fallSafety, traverseValid, ascendValid, diagonalValid, parkourValid, isHazardBlock },
};
