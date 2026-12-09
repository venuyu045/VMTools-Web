/**
 * costs.js —— 移动代价常量与下落代价表（移植自 UMPK `Umpk.Pathfinding.Core.ActionCosts`）
 *
 * 说明（重要）：
 *   本项目 mfbot 的寻路成本单位统一为「tick（游戏刻，20 tick = 1 秒）」，
 *   与 UMPK 完全一致。旧版 baritone-path 用的是 baritone 的「20/格」抽象单位，
 *   两者数值尺度不同但同属线性可加成本，A* 结果等价；改为 tick 单位后，
 *   可以直接复用 UMPK 经过实测标定的速度/下落/跳跃数值，代价更贴近真实耗时，
 *   并且启发函数（见 astar.js）可以严格可采纳（admissible）。
 *
 *   所有常量均带中文注释并注明来源含义，禁止随意改动数值（这些是物理标定值）。
 */

// ────────────────────────────── 基础速度（tick/格） ──────────────────────────────
// Minecraft 玩家：行走 4.317 m/s、疾跑 5.612 m/s、潜行 1.3 m/s、游泳约 2.2 m/s。
// 20 tick = 1 秒，因此「走 1 格的 tick 数 = 20 / 速度」。
const WALK_ONE_BLOCK = 20 / 4.317;        // ≈ 4.6329 tick/格（步行）
const SPRINT_ONE_BLOCK = 20 / 5.612;      // ≈ 3.5638 tick/格（疾跑）
const SNEAK_ONE_BLOCK = 20 / 1.3;         // ≈ 15.3846 tick/格（潜行，暂未在移动族中使用）
const SWIM_ONE_BLOCK = 20 / 2.2;          // ≈ 9.0909 tick/格（水面游泳）
const LADDER_UP_ONE = 20 / 2.35;          // ≈ 8.5106 tick/格（向上爬梯）
const LADDER_DOWN_ONE = 20 / 3.0;         // ≈ 6.6667 tick/格（向下爬梯）

// 对角线水平距离系数 √2（走一格对角线 = √2 格水平距离）
const DIAGONAL_MULTIPLIER = Math.SQRT2;

// 走出方块边缘（准备下落）的额外代价：相当于 0.8 格步行
const WALK_OFF_BLOCK = WALK_ONE_BLOCK * 0.8; // ≈ 3.7063 tick

// 跳跃起跳的固定附加代价（UMPK 标定 2 tick）
const JUMP_PENALTY = 2.0;

// 不可行代价：用 Infinity 表示「此移动非法/不可达」。
// 旧版亦导出 COST_INF，这里保持等价（Infinity），astar 用 `cost >= COST_INF` 判定。
const COST_INF = Infinity;

// 垂直下落 1 格的水中「被动下沉」代价（40 tick/格，比空气下落慢 8 倍）
const WATER_SINK_ONE_BLOCK = 40.0;

// ────────────────────────────── 下落代价表（空气） ──────────────────────────────
/**
 * 用与游戏一致的「重力 + 空气阻力」逐 tick 积分，预计算「自由下落 n 格需要多少 tick」。
 * 依据：每 tick 先 velocity += 0.08（重力），再 velocity *= 0.98（阻力），再 distance += velocity。
 * 与 UMPK `ActionCosts.BuildFallTable` 完全等价（同一积分模型），保证规划器成本不会
 * 与真实下落时长背离。
 *
 * @param {number} maxBlocks 表长（最大格数，含 0）
 * @returns {number[]} table[n] = 下落 n 格的 tick 数；越界为 Infinity
 */
function buildFallTable(maxBlocks = 257) {
  const table = new Array(maxBlocks).fill(Infinity);
  table[0] = 0;
  let velocity = 0;
  let distance = 0;
  let ticks = 0;
  let blockIndex = 1;
  while (blockIndex < maxBlocks) {
    velocity += 0.08;
    velocity *= 0.98;
    distance += velocity;
    ticks += 1;
    while (blockIndex < maxBlocks && distance >= blockIndex) {
      table[blockIndex] = ticks;
      blockIndex += 1;
    }
    if (ticks > 10000) break; // 防御性上限，正常永不触发
  }
  for (let i = blockIndex; i < maxBlocks; i++) table[i] = Infinity;
  return table;
}

const FALL_TABLE = buildFallTable(257);

/**
 * 自由下落 blocks 格的 tick 代价（越界返回 Infinity）。
 * @param {number} blocks
 * @returns {number}
 */
function fallCost(blocks) {
  if (!Number.isFinite(blocks) || blocks < 0 || blocks >= FALL_TABLE.length) return Infinity;
  return FALL_TABLE[blocks];
}

// ────────────────────────────── 落地下落伤害模型 ──────────────────────────────
// 移植自 UMPK `FallDamageModel`：安全下落距离 3 格；干草块 0.2 倍；粘液块 0 倍。
// 伤害（心）= ceil((blocks - 3) * multiplier)。用于「禁止规划致命坠落」。
const SAFE_FALL_DISTANCE = 3.0;
const HAY_MULTIPLIER = 0.2;
const SLIME_MULTIPLIER = 0.0;

/**
 * 落地块的伤害倍率：粘液块 0.0 / 干草块 0.2 / 其它（含水，但水走单独落水臂）1.0。
 * @param {string|null} name
 * @returns {number}
 */
function landingMultiplier(name) {
  if (!name) return 1.0;
  const n = String(name).split('[')[0];
  if (n === 'slime_block' || n === 'slime') return SLIME_MULTIPLIER;
  if (n === 'hay_block') return HAY_MULTIPLIER;
  return 1.0;
}

/**
 * 从 blocks 格高落到倍率为 multiplier 的地面，损失多少「心」（非负整数）。
 * @param {number} blocks
 * @param {number} multiplier
 * @returns {number}
 */
function fallDamage(blocks, multiplier = 1.0) {
  if (multiplier <= 0) return 0;
  const raw = (blocks - SAFE_FALL_DISTANCE) * multiplier;
  return raw <= 0 ? 0 : Math.ceil(raw);
}

module.exports = {
  WALK_ONE_BLOCK,
  SPRINT_ONE_BLOCK,
  SNEAK_ONE_BLOCK,
  SWIM_ONE_BLOCK,
  LADDER_UP_ONE,
  LADDER_DOWN_ONE,
  DIAGONAL_MULTIPLIER,
  WALK_OFF_BLOCK,
  JUMP_PENALTY,
  COST_INF,
  WATER_SINK_ONE_BLOCK,
  SAFE_FALL_DISTANCE,
  HAY_MULTIPLIER,
  SLIME_MULTIPLIER,
  FALL_TABLE,
  fallCost,
  landingMultiplier,
  fallDamage,
  buildFallTable,
};
