/**
 * physics.js —— 跳跃/助跑/起跳可行性模型（移植自 UMPK
 *   `Umpk.Pathfinding.Moves.JumpFeasibility` 与 `ParkourFeasibility`）
 *
 * 为什么需要这一层：
 *   旧版 moves.js 的 ascendValid / parkourValid 只做「方块是否挡路」的粗判定，
 *   并不知道：
 *     1) 疾跑跳的极限水平距离（上坡 3 格、平/下坡 5 格，对角线另有上限）；
 *     2) 「冷启动」起跳（无助跑）可达距离更短，超过就必须有 1~2 格助跑；
 *     3) 起跳点必须在正常速度地板上（灵魂沙/蜂蜜块起跳无力）；
 *     4) 对角线跳需要一个「肩位」（侧向空隙），否则会卡角。
 *   结果是 A* 经常规划出「理论上可行、执行时跳不过去摔下去」的路径。
 *   本文件把这些约束按 UMPK 的标定值实现，供 moves.js 调用。
 *
 *   所有距离为「格」的整数/半整数阈值，均来自 UMPK 实测（见源码注释）。
 */

const { SPRINT_ONE_BLOCK, JUMP_PENALTY } = require('./costs');

// 起跳点速度倍率 < 1 的地板（灵魂沙 / 蜂蜜块），起跳无力，禁止作为疾跑跳起跳点。
const SLOW_JUMP_FLOORS = new Set(['soul_sand', 'honey_block']);

/**
 * 疾跑跳允许的最大水平位移（按 y 变化方向分档）。
 * 移植自 UMPK JumpFeasibility：上坡 3、下坡 5、平 5（枢轴方向 cardinal）。
 * 对角线用 maxMajor（取两轴较大者）分档：上坡 3、下坡 5、平 4。
 *
 * @param {number} yDelta 目标相对高度（>0 上、<0 下、=0 平）
 * @param {boolean} diagonal 是否对角线
 * @returns {number}
 */
function maxParkourDistance(yDelta, diagonal) {
  if (diagonal) {
    if (yDelta > 0) return 3;
    if (yDelta < 0) return 5;
    return 4;
  }
  if (yDelta > 0) return 3;
  if (yDelta < 0) return 5;
  return 5;
}

/**
 * 助跑阈值用的「水平可达距离」：对角线取 |dx|+|dz|（要跨越的格数之和，不是直线距离），
 * 轴向取 |d|。移植自 UMPK ParkourFeasibility.RunUpReach。
 */
function runUpReach(dx, dz) {
  if (dx !== 0 && dz !== 0) return Math.abs(dx) + Math.abs(dz);
  return Math.sqrt(dx * dx + dz * dz);
}

/**
 * 是否需要助跑；返回 false 表示「需要助跑但起跳点后方没有 1~2 格可用地面」→ 禁止该跳。
 * 移植自 UMPK ParkourFeasibility.HasRunUp：
 *   - 水平可达距离 <= 冷启动可达距离 → 无需助跑，直接允许；
 *   - 否则检查起跳点「后方」（主导方向的反方向）最多 2 格是否可站立 + 列可穿过；
 *     任一格不可用 → 不允许。
 *
 * @param {World} world
 * @param {number} x @param {number} y @param {number} z 起跳脚格
 * @param {number} dx @param {number} dz 期望水平位移（带符号）
 * @param {number} yDelta
 * @returns {boolean}
 */
function hasRunUp(world, x, y, z, dx, dz, yDelta) {
  const horiz = runUpReach(dx, dz);
  const coldStartReach = yDelta > 0 ? 2.5 : (yDelta < 0 ? 3.3 : 3.2);
  if (horiz <= coldStartReach) return true;

  // 主导轴方向：|dx|>=|dz| 走 X，否则走 Z
  const forwardX = Math.abs(dx) >= Math.abs(dz) ? Math.sign(dx) : 0;
  const forwardZ = forwardX === 0 ? Math.sign(dz) : 0;
  if (forwardX === 0 && forwardZ === 0) return true;

  for (let i = 1; i <= 2; i++) {
    const rx = x - forwardX * i;
    const rz = z - forwardZ * i;
    // 后方格必须「脚下能站」且「身体列可穿过（y、y+1 都空）」
    if (!world.canWalkOn(rx, y - 1, rz)) return false;
    if (!columnPassable(world, rx, y, rz)) return false;
  }
  return true;
}

/**
 * 起跳点的「全功率起跳」资格：
 *   - 起跳地板不能是灵魂沙/蜂蜜块（速度倍率 0.4，跳不远）；
 *   - 不能悬挂在梯子/藤蔓里（无地面起跳、横向被夹）；
 *   - 起跳格不能是液体（水中没有 0.42 的跳跃冲量）。
 *
 * @param {World} world
 * @param {number} x @param {number} y @param {number} z
 * @returns {boolean}
 */
function canTakeOffForJump(world, x, y, z) {
  const floor = world.blockAt(x, y - 1, z);
  if (floor && SLOW_JUMP_FLOORS.has(floor.name)) return false;
  // 起跳格本身若是攀爬物 → 悬挂，禁止
  const here = world.blockAt(x, y, z);
  if (here && here.climbable) return false;
  if (here && here.liquid) return false;
  return true;
}

/**
 * 某一列 (x,z) 在脚层 y 与头层 y+1 是否都能穿过（身体可通过）。
 */
function columnPassable(world, x, y, z) {
  return world.canWalkThrough(x, y, z) && world.canWalkThrough(x, y + 1, z);
}

/**
 * 一个跳跃（parkour）移动的 tick 代价。
 * 移植自 UMPK JumpFeasibility：水平位移按疾跑速度计费，再加起跳惩罚/下落代价。
 *   上坡：horizDist * SPRINT + JUMP_PENALTY * 2
 *   下坡：horizDist * SPRINT + JUMP_PENALTY + fallCost(下落格数)
 *   平：  horizDist * SPRINT + JUMP_PENALTY
 *
 * @param {number} dx @param {number} dz @param {number} yDelta
 * @param {number} fallCostFn 下落表函数（由 costs.js 传入，避免循环依赖）
 * @returns {number}
 */
function parkourCost(dx, dz, yDelta, fallCostFn) {
  const horizDist = Math.sqrt(dx * dx + dz * dz);
  let cost = horizDist * SPRINT_ONE_BLOCK + JUMP_PENALTY;
  if (yDelta > 0) cost += JUMP_PENALTY;
  else if (yDelta < 0) cost += fallCostFn(-yDelta);
  return cost;
}

module.exports = {
  SLOW_JUMP_FLOORS,
  maxParkourDistance,
  runUpReach,
  hasRunUp,
  canTakeOffForJump,
  columnPassable,
  parkourCost,
};
