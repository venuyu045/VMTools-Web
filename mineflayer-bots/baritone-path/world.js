/**
 * world.js —— baritone 风格世界模型（从 mineflayer bot 读取方块）
 *
 * 移植自 baritone MovementHelper（canWalkOn / canWalkThrough / fullyPassable）并在
 * 2026-12 参考 UMPK `MoveHelper` 做了扩展：
 *   - 方块分类：solid（可站立）/ passable（可穿过）/ liquid（液体）/ climbable（可攀爬）
 *   - 新增：landing 落地分类（普通地面 / 水 / 粘液块 / 干草块）供下落伤害与落水判定
 *   - 新增：isWater / isAfloat / canLandOn 等辅助判定，供 moves.js 的落水/跳落使用
 *
 * 坐标语义（务必理解）：
 *   状态空间格 (x, y, z) 中的 y 为「bot 脚所在格」。bot 站在方块 (x, y-1, z) 的顶面上。
 *   例：bot 站在 y=68 的方块上，则脚格 y=69。
 */

// ────────────────────────────── 方块名集合 ──────────────────────────────
// 液体方块名（含流动变体与气泡柱）
const LIQUID_RE = /(water|flowing_water|lava|flowing_lava|bubble_column)/;
// 岩浆名（落水伤害判定要排除岩浆）
const LAVA_RE = /(lava|flowing_lava)/;
// 半格高方块（台阶 slab / 楼梯 stairs）：可走上（0.5 格）也可穿过（身体空间在台阶上方）
const HALF_HEIGHT_RE = /(slab|stair|stairs)$|^(slab|stairs)/;

// 明确可站立的实心方块（有完整碰撞箱）。未命中时按 boundingBox 兜底判断。
const SOLID_HINTS = new Set([
  'grass_block', 'dirt', 'stone', 'cobblestone', 'andesite', 'granite', 'diorite',
  'sand', 'sandstone', 'gravel', 'clay', 'terracotta', 'white_terracotta',
  'oak_planks', 'spruce_planks', 'birch_planks', 'jungle_planks',
  'oak_log', 'spruce_log', 'birch_log', 'jungle_log',
  'white_concrete', 'orange_concrete', 'magenta_concrete', 'light_blue_concrete',
  'yellow_concrete', 'lime_concrete', 'pink_concrete', 'gray_concrete',
  'light_gray_concrete', 'cyan_concrete', 'purple_concrete', 'blue_concrete',
  'brown_concrete', 'green_concrete', 'red_concrete', 'black_concrete',
  'white_wool', 'orange_wool', 'magenta_wool', 'light_blue_wool',
  'yellow_wool', 'lime_wool', 'pink_wool', 'gray_wool',
  'light_gray_wool', 'cyan_wool', 'purple_wool', 'blue_wool',
  'brown_wool', 'green_wool', 'red_wool', 'black_wool',
  'glass', 'obsidian', 'netherrack', 'bricks', 'stone_bricks',
  'smooth_stone', 'polished_andesite', 'quartz_block', 'iron_block',
  'gold_block', 'diamond_block', 'emerald_block', 'coal_block',
  'deepslate', 'cobbled_deepslate', 'tuff', 'calcite', 'dripstone_block',
  'mud', 'packed_mud', 'mud_bricks', 'mangrove_planks', 'mangrove_log',
  'crimson_planks', 'warped_planks', 'crimson_nylium', 'warped_nylium',
  'end_stone', 'purpur_block', 'purpur_pillar', 'prismarine', 'sea_lantern',
  // 落叶/草径/耕地等常见可站地面
  'dirt_path', 'grass_path', 'farmland', 'podzol', 'mycelium', 'moss_block',
  'soul_sand', 'honey_block', 'snow_block', 'packed_ice', 'blue_ice', 'ice',
]);

// 明确可穿过的方块（空气/非实体/可穿越装饰）
const PASSABLE_HINTS = new Set([
  'air', 'cave_air', 'void_air', 'grass', 'tall_grass', 'fern', 'large_fern',
  'dead_bush', 'poppy', 'dandelion', 'torch', 'wall_torch', 'redstone_torch',
  'redstone_wire', 'carpet', 'white_carpet', 'snow', 'sugar_cane',
  'bamboo', 'bamboo_sapling', 'vine', 'ladder', 'rail', 'water', 'lava',
  'bubble_column', 'cobweb', 'end_rod', 'flower_pot', 'lever', 'button',
  'stone_button', 'tripwire', 'tripwire_hook', 'redstone',
]);

function isLiquid(name) { return LIQUID_RE.test(name || ''); }
function isLavaName(name) { return LAVA_RE.test(name || ''); }
function isClimbable(name) { return name === 'ladder' || name === 'vine'; }

/**
 * 解析方块为 world 可用的分类对象。
 * @param {object|null} block mineflayer block（或 null=未知/未加载）
 * @returns {{name:string, solid:boolean, passable:boolean, liquid:boolean, water:boolean,
 *            climbable:boolean, loaded:boolean}}
 */
function classify(block) {
  if (!block) {
    // 未加载/未知：保守判定——不可站、不可穿（配合 pathfinder 的 chunk 预检，
    // 避免 A* 在空 chunk 上规划踩空路径）。
    return { name: null, solid: false, passable: false, liquid: false, water: false, climbable: false, loaded: false };
  }
  const name = block.name || '';
  const bb = block.boundingBox || 'block';
  let solid = false;
  let passable = false;
  if (SOLID_HINTS.has(name)) {
    solid = true;
  } else if (PASSABLE_HINTS.has(name)) {
    passable = true;
  } else {
    // 兜底：mineflayer boundingBox 语义（'block'=完整方块,'empty'=可穿过,'liquid'=液体）
    if (isLiquid(name)) {
      passable = true; // 液体视为可穿过（游泳/不阻挡寻路，成本惩罚）
    } else if (bb === 'empty' || bb === 'cross' || bb === 'non-full') {
      passable = true;
    } else if (bb === 'block') {
      solid = true;
    } else {
      passable = true; // 未知类型默认可穿过（避免误判为墙）
    }
  }
  // 半格高方块（slab/stair）可站 + 可穿——覆盖上面的分类。
  if (HALF_HEIGHT_RE.test(name)) {
    solid = true;
    passable = true;
  }
  const liquid = isLiquid(name);
  return {
    name,
    solid,
    passable,
    liquid,
    water: liquid && !isLavaName(name),
    climbable: isClimbable(name),
    loaded: true,
  };
}

/**
 * world 实例：绑定 bot，提供 blockAt / canWalkOn / canWalkThrough 及落地/水体判定。
 * 带 LRU 缓存（同一坐标短时重复读取免 WS/实体查询开销）。
 */
class World {
  constructor(bot) {
    this.bot = bot;
    this._cache = new Map();
    this._cacheMax = 4096;
    // vec3 构造器延迟加载（避免顶层 require 失败影响纯 mock 测试）
    this._Vec3 = null;
  }

  _key(x, y, z) { return x + ',' + y + ',' + z; }

  clearCache() { this._cache.clear(); }

  _vec3(x, y, z) {
    if (!this._Vec3) this._Vec3 = require('vec3');
    return new this._Vec3(x, y, z);
  }

  blockAt(x, y, z) {
    const key = this._key(x, y, z);
    if (this._cache.has(key)) return this._cache.get(key);
    let b = null;
    try {
      b = this.bot.blockAt(this._vec3(x, y, z));
    } catch (e) { /* 未加载/异常 */ }
    const c = classify(b);
    if (this._cache.size > this._cacheMax) this._cache.clear();
    this._cache.set(key, c);
    return c;
  }

  /** 方块名（无方块返回 null），供落地分类/伤害模型使用。 */
  nameAt(x, y, z) { return this.blockAt(x, y, z).name; }

  /** 目标格 (x,y,z) 的方块顶能否站立（站在该方块上）。未加载块保守返回 false。 */
  canWalkOn(x, y, z) {
    const b = this.blockAt(x, y, z);
    if (!b.loaded) return false;
    return b.solid;
  }

  /** 目标格 (x,y,z) 的方块能否穿过（身体/头空间）。未加载块保守返回 false。 */
  canWalkThrough(x, y, z) {
    const b = this.blockAt(x, y, z);
    if (!b.loaded) return false;
    return b.passable;
  }

  /** 完全可穿过（可跳跃通过；液体/攀爬物不算）。 */
  fullyPassable(x, y, z) {
    const b = this.blockAt(x, y, z);
    if (!b.loaded) return false;
    return b.passable && !b.liquid && !b.climbable;
  }

  /** 是否为水（非岩浆液体）。 */
  isWater(x, y, z) {
    const b = this.blockAt(x, y, z);
    return b.loaded && b.water;
  }

  /** 是否为岩浆。 */
  isLava(x, y, z) {
    const b = this.blockAt(x, y, z);
    return b.loaded && b.liquid && !b.water;
  }

  /** 是否为可攀爬（梯子/藤蔓）。 */
  isClimbableAt(x, y, z) {
    const b = this.blockAt(x, y, z);
    return b.loaded && b.climbable;
  }

  /**
   * 落地判定：跳跃/下落落点「脚下」是否可以承载身体。
   * 实心地面直接可落；水面也可落（落水由专门的下落臂计费，不按实心落地算）。
   * 岩浆不可落。
   */
  canLandOn(x, y, z) {
    const b = this.blockAt(x, y, z);
    if (!b.loaded) return false;
    if (b.solid) return true;
    if (b.water) return true;
    return false;
  }

  /** chunk 是否已加载（粗略：blockAt 有数据）。 */
  isLoaded(x, z) {
    return this.blockAt(x, 0, z).loaded;
  }

  /**
   * 水平移动的「标准 2 高」合法性检查（baritone MovementTraverse/MovementHelper）：
   * 目标站立面 (dx, y-1, dz) 能站 + 身体空间 (dx,y,dz) 与 (dx,y+1,dz) 能穿过。
   */
  canTraverse(dx, dy, dz, fromY) {
    const standY = dy - 1;
    if (!this.canWalkOn(dx, standY, dz)) return false;
    if (!this.canWalkThrough(dx, dy, dz)) return false;
    if (!this.canWalkThrough(dx, dy + 1, dz)) return false;
    return true;
  }
}

module.exports = { World, classify, isLiquid };
