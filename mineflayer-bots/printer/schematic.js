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

/** 方块名是否半砖 */
function isSlabBlock(name) {
  return normId(name).endsWith('_slab');
}

/** 方块名是否楼梯（含 *_stairs，如 oak_stairs / stone_brick_stairs） */
function isStairBlock(name) {
  const n = normId(name);
  return n.endsWith('_stairs');
}

/** 方块名是否活板门（*_trapdoor，如 oak_trapdoor / iron_trapdoor） */
function isTrapdoorBlock(name) {
  return normId(name).endsWith('_trapdoor');
}

/** 方块名是否栅栏门（*_fence_gate，如 oak_fence_gate） */
function isFenceGateBlock(name) {
  return normId(name).endsWith('_fence_gate');
}

/**
 * 水平朝向（facing）→ mineflayer `bot.look(yaw)` 的 yaw（弧度）。
 * ⚠️ 2026-12-16 修 K1：mineflayer 的 bot.entity.yaw = π − 原版 yaw（见 mineflayer/lib/conversions.js
 *    toNotchianYaw = deg(π − yaw)），所以与原版 yaw 的 north/south 正好相反：
 *    mineflayer yaw 0 → 朝 north；π → 朝 south；π/2 → west；−π/2 → east。
 *    （经 2026-12-16 测试服实测：站目标南侧 lookAt→yaw 0 → 放置楼梯 facing=north。）
 * @param {string} facing 'north'|'south'|'east'|'west'|'up'|'down'
 * @returns {number|null} 弧度，未知返回 null
 */
const FACING_TO_YAW = {
  north: 0,
  south: Math.PI,
  west: Math.PI / 2,
  east: -Math.PI / 2,
};
function directionYaw(facing) {
  const n = normId(facing);
  return Object.prototype.hasOwnProperty.call(FACING_TO_YAW, n) ? FACING_TO_YAW[n] : null;
}

module.exports = {
  PrinterJob,
  positionKey,
  normId,
  isFallingBlockName,
  isSlabBlock,
  isStairBlock,
  isTrapdoorBlock,
  isFenceGateBlock,
  directionYaw,
  resolvePlacement,
};

/**
 * 根据「期望方块 + 状态」推断如何放置（点击参考面 / 朝向 / 次数）。
 *
 * 对「能由点击面 + 玩家朝向确定状态」的方块给确定性方案：
 *   - 半砖 slab.type: bottom→UP（点下方块顶面）；top→DOWN（点上方块底面）；double→UP 放两次（先底后合并）
 *   - 柱状 axis: y→UP；x→EAST（点西邻东面）；z→SOUTH（点北邻南面）
 *   - 楼梯 *_stairs: half=bottom→UP / half=top→DOWN，并按 facing 设置 bot.look 的 yaw，
 *     使放置时玩家朝向决定楼梯 FACING（对齐 mod StairGuide 的 setSides + setLookDirection）。
 *   - 活板门 *_trapdoor / 栅栏门 *_fence_gate: half=bottom→UP / half=top→DOWN，
 *     且水平 facing → 设置 bot.look 的 yaw（facing 缺 → experimental=true）。
 *
 * 对其余朝向类（告示/方向方块 facing/rotation 等）仍**不假装能精确控制**：
 *   返回 face='AUTO' + experimental=true + note，引擎按 AUTO 放，若状态一直不符会按
 *   stateMismatchMax 上限判失败（不死循环）。
 *
 * @returns {{face:string, lookYaw:number|null, lookPitch:number|null, passes:number, experimental:boolean, note:string}}
 */
function resolvePlacement(blockName, state) {
  const n = normId(blockName);
  const st = state && typeof state === 'object' ? state : {};
  const res = { face: 'AUTO', lookYaw: null, lookPitch: null, passes: 1, experimental: false, note: '' };

  // 半砖
  if (st.type && isSlabBlock(n)) {
    if (st.type === 'bottom') res.face = 'UP';
    else if (st.type === 'top') res.face = 'DOWN';
    else if (st.type === 'double') { res.face = 'UP'; res.passes = 2; res.note = 'double-slab：先放底半砖，再放一次合并为双层'; }
    return res;
  }

  // 楼梯：half 决定点击面，facing 决定玩家朝向（yaw）
  if (isStairBlock(n)) {
    if (st.half === 'top') res.face = 'DOWN';
    else if (st.half === 'bottom') res.face = 'UP';
    if (st.facing !== undefined && st.facing !== null) {
      const yaw = directionYaw(st.facing);
      if (yaw !== null) {
        res.lookYaw = yaw;
        res.lookPitch = 0;
        res.experimental = false;
        res.note = `楼梯 half=${st.half || '?'} facing=${st.facing}：点击面 ${res.face} + bot.look(${yaw.toFixed(3)})`;
        return res;
      }
    }
    // 有 half 无 facing：点击面确定，朝向交给当前 yaw（可能不符，按校验兜底）
    if (res.face !== 'AUTO') {
      res.experimental = true;
      res.note = `楼梯 half=${st.half}，facing 未给/yaw 未知，仅按点击面放置`;
    }
    return res;
  }

  // 活板门 / 栅栏门：half 决定点击面（top→DOWN / bottom→UP），水平 facing 决定玩家朝向（yaw）
  if (isTrapdoorBlock(n) || isFenceGateBlock(n)) {
    if (st.half === 'top') res.face = 'DOWN';
    else if (st.half === 'bottom') res.face = 'UP';
    if (st.facing !== undefined && st.facing !== null) {
      const yaw = directionYaw(st.facing);
      if (yaw !== null) {
        res.lookYaw = yaw;
        res.lookPitch = 0;
        res.experimental = false;
        res.note = `活板门/栅栏门 half=${st.half || '?'} facing=${st.facing}：点击面 ${res.face} + bot.look(${yaw.toFixed(3)})`;
        return res;
      }
    }
    // facing 未给（或非水平朝向）：点击面可定、朝向交给当前 yaw → 标实验性
    res.experimental = true;
    res.note = `活板门/栅栏门 half=${st.half || '?'}，facing 未给/yaw 未知，仅按点击面放置`;
    return res;
  }

  // 柱状/原木 axis
  if (st.axis) {
    if (st.axis === 'y') res.face = 'UP';
    else if (st.axis === 'x') res.face = 'EAST';
    else if (st.axis === 'z') res.face = 'SOUTH';
    return res;
  }

  // 其它朝向类：不精确控制，交给 AUTO；标注实验性
  if (st.facing || st.rotation || st.orientation) {
    res.experimental = true;
    res.note = `朝向类状态(${JSON.stringify(st)})无法仅凭点击面保证，按 AUTO 放置，可能需实机校准`;
  }
  return res;
}

