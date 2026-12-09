'use strict';
/**
 * schematic.js — 打印机任务（投影）数据模型
 *
 * 用途：把一份「投影」抽象成 mf 打印引擎可直接消费的「目标方块集合」。
 * 参照 litematica-printer(Hana) 的语义：每个目标 = 世界坐标 + 期望方块状态
 * （来自服务端的实物方块世界），引擎逐格把当前世界改造成期望状态。
 *
 * 坐标铁律：
 *   - 本文件内所有坐标一律是 **世界坐标（整数）**。
 *   - 相对/矩阵坐标（地图画 2D）在加载时由调用方加上 origin 转成世界坐标后再进来，
 *     避免引擎里出现两套坐标系（历史踩坑：1-based / 0-based 混淆导致整幅画偏移 1 格）。
 *
 * 目标条目结构：
 *   {
 *     x, y, z,              // 世界坐标（整数）
 *     block: 'minecraft:smooth_stone',  // 期望方块 id（带命名空间，内部会归一化）
 *     item?:  'minecraft:smooth_stone',  // 放置所需物品 id，缺省 = block（绝大多数方块物品同名）
 *     state?: { type: 'top' }            // 可选：需要精确匹配的方块状态子集（如半砖 type）
 *   }
 */

/** 统一去掉命名空间并转小写：'minecraft:Smooth_Stone' -> 'smooth_stone' */
function normId(id) {
  if (id === null || id === undefined) return '';
  let s = String(id).trim().toLowerCase();
  if (s.startsWith('minecraft:')) s = s.slice('minecraft:'.length);
  return s;
}

/** 生成坐标键，引擎内部用字符串 Map 做去重 / 索引 */
function positionKey(x, y, z) {
  return `${x | 0},${y | 0},${z | 0}`;
}

/** 方块名是否属于「下落方块」（沙/砾石/混凝土粉末/铁砧/龙蛋等受重力影响） */
function isFallingBlockName(name) {
  const n = normId(name);
  if (!n) return false;
  if (n === 'gravel' || n === 'sand' || n === 'red_sand' || n === 'soul_sand') return true;
  if (n === 'anvil' || n === 'chipped_anvil' || n === 'damaged_anvil') return true;
  if (n === 'dragon_egg' || n === 'pointed_dripstone') return false; // 龙蛋/滴水石有特殊规则，单独处理，这里不当作普通下落
  if (n === 'concrete_powder' || n.endsWith('_concrete_powder')) return true;
  // 其它 *_sand（如 suspicious_sand）
  if (n.endsWith('_sand')) return true;
  return false;
}

/** 一个打印任务：持有目标集合、包围盒、统计信息 */
class PrinterJob {
  /**
   * @param {string} [name] 任务名（仅用于展示/日志）
   */
  constructor(name = 'printer-job') {
    /** @type {string} */
    this.name = name;
    /** @type {Map<string, {x:number,y:number,z:number,block:string,item:string,state:object|null,key:string}>} */
    this.targets = new Map();
    /** @type {{minX:number,minY:number,minZ:number,maxX:number,maxY:number,maxZ:number}|null} */
    this.bounds = null;
    this._finalized = false;
  }

  /**
   * 添加单个目标（世界坐标）。重复坐标以最后一次为准（同格重复投影取后者）。
   * @returns {boolean} 是否新增（false=同坐标覆盖或非法）
   */
  addTarget(x, y, z, block, state = null, item = null) {
    const b = normId(block);
    if (!b) return false;
    const ix = Math.round(Number(x));
    const iy = Math.round(Number(y));
    const iz = Math.round(Number(z));
    if (!Number.isFinite(ix) || !Number.isFinite(iy) || !Number.isFinite(iz)) return false;
    const key = positionKey(ix, iy, iz);
    const existed = this.targets.has(key);
    this.targets.set(key, {
      x: ix, y: iy, z: iz,
      block: b,
      item: normId(item || block),
      state: state && typeof state === 'object' ? { ...state } : null,
      key,
    });
    this._finalized = false;
    return !existed;
  }

  /**
   * 批量添加目标。list 元素支持：
   *   [x, y, z, block, state?, item?]  （数组，节省带宽）
   *   {x, y, z, block, state?, item?}  （对象，可读性好）
   * @returns {number} 实际处理条数
   */
  addTargets(list) {
    if (!Array.isArray(list)) return 0;
    let n = 0;
    for (const e of list) {
      if (!e) continue;
      if (Array.isArray(e)) {
        this.addTarget(e[0], e[1], e[2], e[3], e[4] || null, e[5] || null);
      } else {
        this.addTarget(e.x, e.y, e.z, e.block, e.state || null, e.item || null);
      }
      n++;
    }
    return n;
  }

  /** 计算包围盒并冻结任务（start 前置校验用） */
  finalize() {
    if (this.targets.size === 0) {
      this.bounds = null;
      this._finalized = true;
      return this;
    }
    let minX = Infinity, minY = Infinity, minZ = Infinity;
    let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
    for (const t of this.targets.values()) {
      if (t.x < minX) minX = t.x;
      if (t.y < minY) minY = t.y;
      if (t.z < minZ) minZ = t.z;
      if (t.x > maxX) maxX = t.x;
      if (t.y > maxY) maxY = t.y;
      if (t.z > maxZ) maxZ = t.z;
    }
    this.bounds = { minX, minY, minZ, maxX, maxY, maxZ };
    this._finalized = true;
    return this;
  }

  get size() { return this.targets.size; }
  get finalized() { return this._finalized; }

  /** 是否落在包围盒内（世界坐标） */
  contains(x, y, z) {
    const b = this.bounds;
    if (!b) return false;
    return x >= b.minX && x <= b.maxX && y >= b.minY && y <= b.maxY && z >= b.minZ && z <= b.maxZ;
  }
}

module.exports = {
  PrinterJob,
  positionKey,
  normId,
  isFallingBlockName,
  resolvePlacement,
};

/**
 * 根据「期望方块 + 状态」推断如何放置（点击参考面 / 是否需要朝向）。
 *
 * 只对「能由点击面确定状态」的方块给确定性方案：
 *   - 半砖 slab.type: bottom→UP（点下方块顶面）；top→DOWN（点上方块底面）；double→UP（需两次，标注）
 *   - 柱状 axis: y→UP；x→EAST（点西邻东面）；z→SOUTH（点北邻南面）
 *
 * 对「朝向类」（楼梯/告示/方向方块 facing/rotation 等）**不假装能精确控制**：
 *   返回 face='AUTO' + experimental=true + note，引擎按 AUTO 放，若状态一直不符会按
 *   stateMismatchMax 上限判失败（不死循环）。真正的朝向控制需配合 bot.look 且需实机校准。
 *
 * @returns {{face:string, lookYaw:number|null, lookPitch:number|null, experimental:boolean, note:string}}
 */
function resolvePlacement(blockName, state) {
  const n = normId(blockName);
  const st = state && typeof state === 'object' ? state : {};
  const res = { face: 'AUTO', lookYaw: null, lookPitch: null, experimental: false, note: '' };

  // 半砖
  if (st.type && n.endsWith('_slab')) {
    if (st.type === 'bottom') res.face = 'UP';
    else if (st.type === 'top') res.face = 'DOWN';
    else if (st.type === 'double') { res.face = 'UP'; res.note = 'double-slab 需两次放置，当前按单次（可能不足）'; }
    return res;
  }

  // 柱状/原木 axis
  if (st.axis) {
    if (st.axis === 'y') res.face = 'UP';
    else if (st.axis === 'x') res.face = 'EAST';
    else if (st.axis === 'z') res.face = 'SOUTH';
    return res;
  }

  // 朝向类：不精确控制，交给 AUTO；标注实验性
  if (st.facing || st.rotation || st.orientation) {
    res.experimental = true;
    res.note = `朝向类状态(${JSON.stringify(st)})无法仅凭点击面保证，按 AUTO 放置，可能需实机校准`;
  }
  return res;
}

