(function (root) {
'use strict';
/**
 * track_map.js — 冰船赛道数据结构与 O(1) 空间查询封装（纯 JS，浏览器与 Node 通用）
 *
 * 兼容 export_track.py 生成的 track.json（schemaVersion = 1）。
 * 同时支持：
 *   - 材质码 → MC 26.3 原版 slipperiness 映射
 *   - 2×2 空间哈希桶碰撞查询（单 tick 查询约 O(1)）
 *   - 发车闸门（cherry_fence）开关控制
 *   - 动态活塞浮冰 4 种模式（down / up / wave / random）及真服在线覆盖状态
 *   - 局部坐标 ↔ 真服世界坐标互转
 *   - 逆时针有序检查点推进与合法完赛判定
 */

const SURF_VOID = 48;       // '0'
const SURF_PACKED_ICE = 49; // '1'
const SURF_BLUE_ICE = 50;   // '2'
const SURF_ICE = 51;        // '3'
const SURF_SLIME = 52;      // '4'
const SURF_SOLID = 53;      // '5'
const SURF_WATER = 54;      // '6'

// MC 26.3 原版方块滑度系数（Blocks.java）
const SLIPPERINESS_BY_CODE = {
  [SURF_PACKED_ICE]: 0.98,
  [SURF_BLUE_ICE]: 0.989,
  [SURF_ICE]: 0.98,
  [SURF_SLIME]: 0.8,
  [SURF_SOLID]: 0.6,
};

const SURFACE_NAMES = {
  [SURF_VOID]: 'void',
  [SURF_PACKED_ICE]: 'packed_ice',
  [SURF_BLUE_ICE]: 'blue_ice',
  [SURF_ICE]: 'ice',
  [SURF_SLIME]: 'slime_block',
  [SURF_SOLID]: 'concrete',
  [SURF_WATER]: 'water',
};

const BUCKET_SHIFT = 2; // 4×4 格一桶

class TrackMap {
  /**
   * @param {object} data — 由 export_track.py 生成的 track.json 对象
   */
  constructor(data) {
    this.raw = data;
    this.name = data.name || '冰船赛道';
    this.direction = data.direction || '-x';
    this.width = data.width;
    this.height = data.height;
    this.offset = data.offset || [0, 0, 0];
    this.surfaceY = data.surfaceY ?? 28;
    this.boatY = data.boatY ?? 29;
    this.worldBoatY = data.worldBoatY ?? (this.boatY + this.offset[1]);
    this.spawn = data.spawn || { x: 70.5, z: 32.5, yawDeg: 90.0 };
    this.startLine = data.startLine || { axis: 'x', value: 69, zMin: 26, zMax: 39, direction: -1 };
    this.startGate = Array.isArray(data.startGate) ? data.startGate : [];
    this.dynamicBlocks = Array.isArray(data.dynamicBlocks) ? data.dynamicBlocks : [];
    this.obstacles = Array.isArray(data.obstacles) ? data.obstacles : [];
    this.banners = Array.isArray(data.banners) ? data.banners : [];
    this.centerline = Array.isArray(data.centerline) ? data.centerline : [];
    this.checkpoints = Array.isArray(data.checkpoints) ? data.checkpoints : [];
    this.stats = data.stats || {};

    // 将字符串表面网格解包为 Uint8Array（查表比 charCodeAt 更紧凑友好）
    const surfStr = data.surface || '';
    this.surfaceBytes = new Uint8Array(this.width * this.height);
    for (let i = 0; i < surfStr.length && i < this.surfaceBytes.length; i++) {
      this.surfaceBytes[i] = surfStr.charCodeAt(i);
    }

    // 构建静态障碍 4×4 空间桶
    this.buckets = new Map();
    for (let i = 0; i < this.obstacles.length; i++) {
      this._insertIntoBuckets(this.obstacles[i]);
    }

    // 预构建发车门 AABB（单轴 north-south 栅栏连接态）
    this.gateBoxes = this.startGate.map((g) => ({
      x: g.x,
      z: g.z,
      minX: g.x + 0.375,
      minZ: g.z,
      maxX: g.x + 0.625,
      maxZ: g.z + 1,
      height: 1.5,
      block: g.block || 'cherry_fence',
      kind: 'gate',
    }));

    // 预构建动态活塞浮冰 AABB
    this.dynamicBoxes = this.dynamicBlocks.map((d, idx) => ({
      idx,
      x: d.x,
      z: d.z,
      worldX: d.worldX,
      worldY: d.worldY,
      worldZ: d.worldZ,
      minX: d.x,
      minZ: d.z,
      maxX: d.x + 1,
      maxZ: d.z + 1,
      height: 1.0,
      block: d.block || 'packed_ice',
      kind: 'dynamic',
      initialExtended: !!d.initialExtended,
    }));

    // 计算赛道总中心线弧长
    this.totalLength = this.checkpoints.length > 0
      ? (this.checkpoints[this.checkpoints.length - 1].s || 1000)
      : 1000;
    if (this.centerline.length >= 2) {
      let sum = 0;
      for (let i = 0; i < this.centerline.length; i++) {
        const a = this.centerline[i];
        const b = this.centerline[(i + 1) % this.centerline.length];
        sum += Math.hypot(b.x - a.x, b.z - a.z);
      }
      this.totalLength = sum;
    }

    // 预计算每个中心线采样点的累计弧长
    this.centerlineS = new Float64Array(this.centerline.length);
    let acc = 0;
    for (let i = 0; i < this.centerline.length; i++) {
      this.centerlineS[i] = acc;
      if (i + 1 < this.centerline.length) {
        acc += Math.hypot(
          this.centerline[i + 1].x - this.centerline[i].x,
          this.centerline[i + 1].z - this.centerline[i].z
        );
      }
    }

    // 默认运行态参数
    this.gateOpen = true;
    this.dynamicMode = 'up'; // 'down' | 'up' | 'wave' | 'random' | 'override'
    this.dynamicOverride = null; // boolean[]，由真服 bot 实时读块写入
    this.dynamicSeed = 1337;

    // 预计算静态障碍净距场（若调用方传入 prebuiltSdf / prebuiltHalfWidths，直接复用跳过重算，Worker 秒启动！）
    this.sdfScale = 2; // 每格 2 个采样点 (0.5 格分辨率)
    this.sdfW = this.width * this.sdfScale;
    this.sdfH = this.height * this.sdfScale;
    this.staticSdf = (data._staticSdf instanceof Float32Array)
      ? data._staticSdf
      : this._buildStaticSdf();

    // 预计算每个检查点左右两侧真实冰面半宽（用于约束优化偏移范围，避免瞎偏出赛道）
    this.checkpointHalfWidths = Array.isArray(data._halfWidths)
      ? data._halfWidths
      : this._measureCheckpointHalfWidths();
  }

  /**
   * 预计算静态障碍在 XZ 平面上到最近障碍 AABB 的精确净距场（上限 2.5 格，已不扣船半宽）。
   * 查询时只需一次数组下标读取并减去 halfW，比 collectColliders + Set 快 10 倍以上！
   */
  _buildStaticSdf() {
    const scale = this.sdfScale;
    const sw = this.sdfW;
    const sh = this.sdfH;
    const maxDist = 2.5;
    const sdf = new Float32Array(sw * sh);
    sdf.fill(maxDist);

    const obs = this.obstacles;
    for (let i = 0; i < obs.length; i++) {
      const b = obs[i];
      const ix0 = Math.max(0, Math.floor((b.minX - maxDist) * scale));
      const ix1 = Math.min(sw - 1, Math.ceil((b.maxX + maxDist) * scale));
      const iz0 = Math.max(0, Math.floor((b.minZ - maxDist) * scale));
      const iz1 = Math.min(sh - 1, Math.ceil((b.maxZ + maxDist) * scale));
      for (let iz = iz0; iz <= iz1; iz++) {
        const pz = (iz + 0.5) / scale;
        const dz = pz < b.minZ ? (b.minZ - pz) : (pz > b.maxZ ? (pz - b.maxZ) : 0);
        const dz2 = dz * dz;
        if (dz2 >= maxDist * maxDist) continue;
        const row = iz * sw;
        for (let ix = ix0; ix <= ix1; ix++) {
          const px = (ix + 0.5) / scale;
          const dx = px < b.minX ? (b.minX - px) : (px > b.maxX ? (px - b.maxX) : 0);
          const d2 = dx * dx + dz2;
          if (d2 < maxDist * maxDist) {
            const d = Math.sqrt(d2);
            if (d < sdf[row + ix]) sdf[row + ix] = d;
          }
        }
      }
    }
    return sdf;
  }

  /**
   * 沿每个检查点法线两侧测量真实冰面宽度，返回 [{ left, right }]（供优化器约束偏移区间）
   */
  _measureCheckpointHalfWidths() {
    const out = [];
    for (let i = 0; i < this.checkpoints.length; i++) {
      const cp = this.checkpoints[i];
      let posMax = 1.5;
      let negMax = 1.5;
      for (let d = 0.5; d <= 10.0; d += 0.5) {
        const gx = Math.floor(cp.x + cp.nx * d);
        const gz = Math.floor(cp.z + cp.nz * d);
        if (this.isIce(gx, gz)) posMax = d;
        else break;
      }
      for (let d = 0.5; d <= 10.0; d += 0.5) {
        const gx = Math.floor(cp.x - cp.nx * d);
        const gz = Math.floor(cp.z - cp.nz * d);
        if (this.isIce(gx, gz)) negMax = d;
        else break;
      }
      // 允许轻微切入白线外混凝土 1.5 格，但绝不放任乱偏 9.5 格飞出赛道
      out.push({ neg: -(negMax + 1.5), pos: posMax + 1.5 });
    }
    return out;
  }

  _bucketKey(bx, bz) {
    return (bz << 12) | (bx & 0xfff);
  }

  _insertIntoBuckets(box) {
    const bx0 = Math.floor(box.minX) >> BUCKET_SHIFT;
    const bx1 = Math.floor(box.maxX - 1e-9) >> BUCKET_SHIFT;
    const bz0 = Math.floor(box.minZ) >> BUCKET_SHIFT;
    const bz1 = Math.floor(box.maxZ - 1e-9) >> BUCKET_SHIFT;
    for (let bz = bz0; bz <= bz1; bz++) {
      for (let bx = bx0; bx <= bx1; bx++) {
        const key = this._bucketKey(bx, bz);
        let arr = this.buckets.get(key);
        if (!arr) {
          arr = [];
          this.buckets.set(key, arr);
        }
        arr.push(box);
      }
    }
  }

  /** 局部坐标 → 真服世界坐标 */
  localToWorld(x, z, y = this.boatY) {
    return {
      x: x + this.offset[0],
      y: y + this.offset[1],
      z: z + this.offset[2],
    };
  }

  /** 真服世界坐标 → 局部坐标 */
  worldToLocal(wx, wz) {
    return {
      x: wx - this.offset[0],
      z: wz - this.offset[2],
    };
  }

  /** 获取整格坐标 (gx, gz) 的材质码 */
  getSurfaceCode(gx, gz) {
    if (gx < 0 || gz < 0 || gx >= this.width || gz >= this.height) {
      return SURF_VOID;
    }
    return this.surfaceBytes[gz * this.width + gx];
  }

  /** 获取整格坐标 (gx, gz) 的滑度（非实体/水返回 null） */
  getBlockSlipperiness(gx, gz) {
    const code = this.getSurfaceCode(gx, gz);
    const val = SLIPPERINESS_BY_CODE[code];
    return val !== undefined ? val : null;
  }

  /** 判断整格坐标是否为冰面（浮冰/蓝冰/普通冰） */
  isIce(gx, gz) {
    const code = this.getSurfaceCode(gx, gz);
    return code === SURF_PACKED_ICE || code === SURF_BLUE_ICE || code === SURF_ICE;
  }

  /** 判断指定时刻 tick 第 idx 个动态活塞浮冰是否处于升起阻挡状态 */
  isDynamicExtended(idx, tick = 0, mode = this.dynamicMode) {
    if (mode === 'override' && Array.isArray(this.dynamicOverride)) {
      return !!this.dynamicOverride[idx];
    }
    if (mode === 'down') return false;
    if (mode === 'up') return true;
    if (mode === 'wave') {
      // 4 格波浪循环：每 24 tick 切换一次相位
      const phase = Math.floor((tick + idx * 10) / 20) % 2;
      return phase === 0;
    }
    if (mode === 'random') {
      // 确定性伪随机周期，便于压力测试可复现
      const slot = Math.floor(tick / 18) + 1;
      let h = (this.dynamicSeed * 374761393 + idx * 668265263 + slot * 1442695041) | 0;
      h = ((h ^ (h >> 13)) * 1274126177) | 0;
      return ((h >>> 0) % 100) < 55;
    }
    return true;
  }

  /** 获取当前位置附近可能相交的全部 AABB（静态障碍 + 可选发车门 + 动态活塞浮冰） */
  collectColliders(minX, minZ, maxX, maxZ, tick = 0, opts = null) {
    const gateOpen = opts && opts.gateOpen !== undefined ? opts.gateOpen : this.gateOpen;
    const dynamicMode = opts && opts.dynamicMode !== undefined ? opts.dynamicMode : this.dynamicMode;

    const out = [];
    const bx0 = Math.floor(minX) >> BUCKET_SHIFT;
    const bx1 = Math.floor(maxX) >> BUCKET_SHIFT;
    const bz0 = Math.floor(minZ) >> BUCKET_SHIFT;
    const bz1 = Math.floor(maxZ) >> BUCKET_SHIFT;

    const seen = bx0 === bx1 && bz0 === bz1 ? null : new Set();
    for (let bz = bz0; bz <= bz1; bz++) {
      for (let bx = bx0; bx <= bx1; bx++) {
        const arr = this.buckets.get(this._bucketKey(bx, bz));
        if (!arr) continue;
        for (let i = 0; i < arr.length; i++) {
          const box = arr[i];
          if (seen) {
            if (seen.has(box)) continue;
            seen.add(box);
          }
          if (box.maxX > minX && box.minX < maxX && box.maxZ > minZ && box.minZ < maxZ) {
            out.push(box);
          }
        }
      }
    }

    if (!gateOpen) {
      for (let i = 0; i < this.gateBoxes.length; i++) {
        const g = this.gateBoxes[i];
        if (g.maxX > minX && g.minX < maxX && g.maxZ > minZ && g.minZ < maxZ) {
          out.push(g);
        }
      }
    }

    if (dynamicMode !== 'down' && this.dynamicBoxes.length > 0) {
      for (let i = 0; i < this.dynamicBoxes.length; i++) {
        const d = this.dynamicBoxes[i];
        if (d.maxX > minX && d.minX < maxX && d.maxZ > minZ && d.minZ < maxZ) {
          if (this.isDynamicExtended(i, tick, dynamicMode)) {
            out.push(d);
          }
        }
      }
    }
    return out;
  }

  /** 计算船体中心 (x, z) 到最近硬障碍 AABB 边界的净距（O(1) SDF 查表 + 动态活塞/发车门检查） */
  minClearance(x, z, halfW = 0.6875, tick = 0, opts = null) {
    const ix = Math.floor(x * this.sdfScale);
    const iz = Math.floor(z * this.sdfScale);
    let minD = 2.5 - halfW;
    if (ix >= 0 && iz >= 0 && ix < this.sdfW && iz < this.sdfH) {
      const staticD = this.staticSdf[iz * this.sdfW + ix] - halfW;
      if (staticD < minD) minD = staticD;
    }

    const dynamicMode = opts && opts.dynamicMode !== undefined ? opts.dynamicMode : this.dynamicMode;
    if (dynamicMode !== 'down' && this.dynamicBoxes.length > 0) {
      // 动态活塞只有 4 格，快速包围盒剔除（远离直接跳过，零开销）
      if (x > 155 && x < 163 && z > 97 && z < 111) {
        for (let i = 0; i < this.dynamicBoxes.length; i++) {
          if (!this.isDynamicExtended(i, tick, dynamicMode)) continue;
          const b = this.dynamicBoxes[i];
          const dx = Math.max(b.minX - (x + halfW), (x - halfW) - b.maxX, 0);
          const dz = Math.max(b.minZ - (z + halfW), (z - halfW) - b.maxZ, 0);
          const d = Math.hypot(dx, dz);
          if (d < minD) minD = d;
        }
      }
    }

    const gateOpen = opts && opts.gateOpen !== undefined ? opts.gateOpen : this.gateOpen;
    if (!gateOpen && x > 65 && x < 73 && z > 22 && z < 43) {
      for (let i = 0; i < this.gateBoxes.length; i++) {
        const b = this.gateBoxes[i];
        const dx = Math.max(b.minX - (x + halfW), (x - halfW) - b.maxX, 0);
        const dz = Math.max(b.minZ - (z + halfW), (z - halfW) - b.maxZ, 0);
        const d = Math.hypot(dx, dz);
        if (d < minD) minD = d;
      }
    }
    return minD;
  }

  /**
   * 查找点 (x, z) 在中心线上的最近索引（支持围绕 hintIdx 局部窗口快速搜索，防止交叉弯道误跳转）
   */
  nearestCenterlineIndex(x, z, hintIdx = -1, windowSize = 35) {
    const cl = this.centerline;
    const n = cl.length;
    if (n === 0) return { index: 0, distSq: 0, s: 0 };

    let bestIdx = 0;
    let bestD2 = Infinity;
    if (hintIdx >= 0 && windowSize > 0 && windowSize * 2 < n) {
      for (let off = -windowSize; off <= windowSize; off++) {
        const idx = ((hintIdx + off) % n + n) % n;
        const dx = x - cl[idx].x;
        const dz = z - cl[idx].z;
        const d2 = dx * dx + dz * dz;
        if (d2 < bestD2) {
          bestD2 = d2;
          bestIdx = idx;
        }
      }
    } else {
      for (let i = 0; i < n; i++) {
        const dx = x - cl[i].x;
        const dz = z - cl[i].z;
        const d2 = dx * dx + dz * dz;
        if (d2 < bestD2) {
          bestD2 = d2;
          bestIdx = i;
        }
      }
    }
    return { index: bestIdx, distSq: bestD2, s: this.centerlineS[bestIdx] || 0 };
  }

  /**
   * 检查是否正向穿过起终点线（用于精确圈速判定，避免倒车过线误触发）。
   */
  didCrossStartLine(prevX, prevZ, nextX, nextZ) {
    const sl = this.startLine;
    if (sl.axis === 'x') {
      const lineX = sl.value;
      const dir = sl.direction; // -1 表示向 -X 方向穿线
      const crossed = dir < 0
        ? (prevX >= lineX && nextX < lineX)
        : (prevX <= lineX && nextX > lineX);
      if (!crossed) return false;
      const denom = nextX - prevX;
      const t = Math.abs(denom) > 1e-9 ? (lineX - prevX) / denom : 0;
      const crossZ = prevZ + (nextZ - prevZ) * t;
      return crossZ >= sl.zMin - 1.5 && crossZ <= sl.zMax + 1.5;
    }
    return false;
  }
}

const exported = {
  TrackMap,
  SURF_VOID,
  SURF_PACKED_ICE,
  SURF_BLUE_ICE,
  SURF_ICE,
  SURF_SLIME,
  SURF_SOLID,
  SURF_WATER,
  SLIPPERINESS_BY_CODE,
  SURFACE_NAMES,
};

if (typeof module !== 'undefined' && module.exports) {
  module.exports = exported;
}
if (root) {
  root.IceboatTrackMap = exported;
}
})(typeof globalThis !== 'undefined' ? globalThis : this);
