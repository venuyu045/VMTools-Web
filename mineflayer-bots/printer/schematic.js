'use strict';
const fs = require('fs');
const path = require('path');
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


// ────────────────────────────── 轻松放置协议 V3（Accurate Block Placement）──────────────────────────────
// 参考 Litematica 的 EasyPlaceUtils.applyPlacementProtocolV3 + PlacementHandler：
//   1) 第一个 Direction 属性：protocolValue |= 方向 3D data value << 1（占 3 bit，bit0 留空）；
//   2) 其余属性按「属性名」升序排序，白名单属性（且非黑名单 waterlogged/powered）按
//      「可能值升序的索引」依次位打包（bits = ceil(log2(可能值数量))）；
//   3) hitVec.x = 方块 x + relX + 2 + protocolValue → 服务端按
//      (int)(hitVec.x - blockX) - 2 还原 protocolValue。
//   本文件只做纯数值编码：返回 { eligible, protocolValue, cursorX, cursorXOffset }。
//   cursorX = 2.5 + protocolValue（原始 hitVec 取方块中心 0.5）；
//   cursorXOffset = 2 + protocolValue（相对中心的偏移）。
// 说明：V3 需要服务端 Litemoretica 支持；默认关闭（accuratePlacementV3=false）。
const V3_DIRECTION_3D = { down: 0, up: 1, north: 2, south: 3, west: 4, east: 5 };
const V3_DIRECTION_ORDER = ['down', 'up', 'north', 'south', 'west', 'east'];
// PlacementHandler.WHITELISTED_PROPERTIES（已按 26.3 方块状态 JSON 的实际属性名对齐）
const V3_WHITELIST = new Set([
  'inverted', 'open', 'attachment', 'axis', 'half', 'face', 'type', 'mode', 'hinge',
  'facing', 'orientation', 'shape', 'copper_golem_pose', 'bites', 'delay', 'note', 'rotation',
]);
// PlacementHandler.BLACKLISTED_PROPERTIES：永远不进协议（避免把水浸/通电当状态编码）
const V3_BLACKLIST = new Set(['waterlogged', 'powered']);
const V3_DIRECTION_PROP_NAMES = ['facing', 'horizontal_facing', 'facing_hopper'];

let _v3BlocksByName = null;
function _v3Blocks() {
  if (_v3BlocksByName !== null) return _v3BlocksByName;
  _v3BlocksByName = new Map();
  try {
    const file = path.join(__dirname, '..', 'mc-data-26.3', 'data', 'pc', '26.3', 'blocks.json');
    const arr = JSON.parse(fs.readFileSync(file, 'utf8'));
    if (Array.isArray(arr)) for (const b of arr) if (b && b.name) _v3BlocksByName.set(normId(b.name), b);
  } catch (e) { /* 数据文件不在时用下面的静态兜底 */ }
  return _v3BlocksByName;
}

const V3_FALLBACK_VALUES = {
  half: ['top', 'bottom'],
  type: ['top', 'bottom', 'double'],
  axis: ['x', 'y', 'z'],
  mode: ['compare', 'subtract'],
  hinge: ['left', 'right'],
  face: ['floor', 'wall', 'ceiling'],
  attachment: ['floor', 'ceiling', 'single_wall', 'double_wall'],
  shape: ['straight', 'inner_left', 'inner_right', 'outer_left', 'outer_right'],
  delay: ['1', '2', '3', '4'],
  rotation: ['0','1','2','3','4','5','6','7','8','9','10','11','12','13','14','15'],
};

/** 取某方块某属性的「按 Comparable 排序后」的可能值列表（字符串小写）。 */
function _v3PossibleValues(blockName, propName) {
  const b = _v3Blocks().get(normId(blockName));
  if (b && Array.isArray(b.states)) {
    const st = b.states.find((x) => x && x.name === propName);
    if (st) {
      if (Array.isArray(st.values) && st.values.length) return st.values.map((v) => String(v).toLowerCase());
      // blocks.json 的 bool 型不给 values（num_values=2）→ Comparable 排序后 false, true
      if (st.type === 'bool' || st.num_values === 2) return ['false', 'true'];
      if (st.type === 'int' && st.num_values > 0) {
        const arr = []; for (let i = 0; i < st.num_values; i++) arr.push(String(i));
        return arr;
      }
    }
  }
  if (V3_FALLBACK_VALUES[propName]) return V3_FALLBACK_VALUES[propName].slice();
  if (propName === 'open' || propName === 'inverted') return ['false', 'true'];
  return null;
}

function _v3DirectionValues(blockName, propName) {
  const vals = _v3PossibleValues(blockName, propName) || V3_DIRECTION_ORDER;
  // Direction 枚举 Comparable 顺序 = Direction 的枚举声明顺序（3D data value）
  return V3_DIRECTION_ORDER.filter((d) => vals.includes(d));
}

/** 找「第一个 Direction 属性」：优先按方块状态定义顺序、再按常见属性名。 */
function _v3FirstDirectionProp(blockName, state) {
  const b = _v3Blocks().get(normId(blockName));
  if (b && Array.isArray(b.states)) {
    for (const st of b.states) {
      if (!st || !Object.prototype.hasOwnProperty.call(state, st.name)) continue;
      if (Array.isArray(st.values) && st.values.length && st.values.every((v) => V3_DIRECTION_3D[String(v).toLowerCase()] !== undefined)) {
        return st.name;
      }
    }
  }
  for (const k of V3_DIRECTION_PROP_NAMES) if (state[k] !== undefined) return k;
  return null;
}

function _v3Bits(n) {
  if (n <= 1) return 0;
  let bits = 0; let x = n - 1;
  while (x > 0) { bits++; x >>= 1; }
  return bits;
}

/**
 * 轻松放置协议 V3 编码（纯函数，可单测）。
 *
 * @param {string} blockName 方块名（可带 minecraft:）
 * @param {object|null} state 方块状态子集（如 { facing:'east', half:'bottom' }）
 * @returns {{eligible:boolean, protocolValue:number, cursorX:number, cursorXOffset:number}|null}
 *          null = 该方块没有可编码属性（调用方按原行为回退，不发送 cursorX 偏移）
 */
function encodeAccuratePlacementV3(blockName, state) {
  if (!state || typeof state !== 'object') return null;
  const dirProp = _v3FirstDirectionProp(blockName, state);
  let protocolValue = 0;
  let shiftAmount = 1;
  let propCount = 0;

  if (dirProp && dirProp !== 'vertical_direction') {
    const d = String(state[dirProp] === undefined ? '' : state[dirProp]).toLowerCase();
    const dv = V3_DIRECTION_3D[d];
    if (dv === undefined) return null;
    protocolValue |= (dv << shiftAmount);
    shiftAmount += 3;
    propCount++;
  }

  const propNames = Object.keys(state).sort();
  for (const name of propNames) {
    if (name === dirProp) continue;
    if (!V3_WHITELIST.has(name) || V3_BLACKLIST.has(name)) continue;
    const list = name === dirProp ? _v3DirectionValues(blockName, name) : _v3PossibleValues(blockName, name);
    if (!list || !list.length) continue;
    const v = String(state[name] === undefined ? '' : state[name]).toLowerCase();
    const idx = list.indexOf(v);
    if (idx < 0) continue;
    const bits = _v3Bits(list.length);
    protocolValue = (protocolValue | (idx << shiftAmount)) >>> 0;
    shiftAmount += bits;
    propCount++;
  }

  if (propCount <= 0) return null;
  const pv = protocolValue >>> 0;
  return {
    eligible: true,
    protocolValue: pv,
    cursorXOffset: 2 + pv,
    cursorX: 2.5 + pv,
  };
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
  encodeAccuratePlacementV3,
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

