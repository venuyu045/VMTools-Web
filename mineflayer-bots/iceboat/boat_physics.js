(function (root) {
'use strict';
/**
 * boat_physics.js — MC 26.3 原版平面冰船物理引擎（纯 JS，浏览器与 Node 通用）
 *
 * 严格对齐 Java 版 AbstractBoat.tick() 核心逻辑：
 *   1. 船体轴对齐碰撞箱：宽 1.375 (HALF_W = 0.6875)，高 0.5625（不随 yaw 旋转）
 *   2. getGroundFriction()：船底 AABB 覆盖范围内所有底下方块滑度的算术平均
 *   3. floatBoat()：vx/vz/deltaRotation 乘以当前地面摩擦系数
 *   4. controlBoat()：左右转向累计 deltaRotation(±1)，yaw += deltaRotation；
 *      forward(+0.04) / backward(-0.005) / 纯转向(+0.005)；
 *      vx += sin(-yaw * DEG2RAD) * thrust, vz += cos(yaw * DEG2RAD) * thrust
 *   5. move()：X/Z 轴分离连续扫掠碰撞（杜绝蓝冰 3.63 格/tick 隧穿 0.25 宽栅栏）
 *
 * 离散动作编号（0..8，共 9 种有效划船动作）：
 *   0: 空滑     (    )
 *   1: 前进     (W   )
 *   2: 前进+左  (W+A )
 *   3: 前进+右  (W+D )
 *   4: 纯左转   (  A )
 *   5: 纯右转   (  D )
 *   6: 倒车     (S   )
 *   7: 倒车+左  (S+A )
 *   8: 倒车+右  (S+D )
 */

const BOAT_WIDTH = 1.375;
const BOAT_HALF_W = BOAT_WIDTH / 2; // 0.6875
const BOAT_HEIGHT = 0.5625;
const DEG2RAD = Math.PI / 180;
const RAD2DEG = 180 / Math.PI;
const EPS = 1e-7;

// 9 种标准离散动作表
const ACTIONS = [
  { id: 0, label: '空滑', forward: false, backward: false, left: false, right: false },
  { id: 1, label: 'W',    forward: true,  backward: false, left: false, right: false },
  { id: 2, label: 'W+A',  forward: true,  backward: false, left: true,  right: false },
  { id: 3, label: 'W+D',  forward: true,  backward: false, left: false, right: true  },
  { id: 4, label: 'A',    forward: false, backward: false, left: true,  right: false },
  { id: 5, label: 'D',    forward: false, backward: false, left: false, right: true  },
  { id: 6, label: 'S',    forward: false, backward: true,  left: false, right: false },
  { id: 7, label: 'S+A',  forward: false, backward: true,  left: true,  right: false },
  { id: 8, label: 'S+D',  forward: false, backward: true,  left: false, right: true  },
];

// 常用高速竞速子集（优化器主搜索空间，不含倒车，加速收敛）
const RACING_ACTION_IDS = [0, 1, 2, 3, 4, 5];

/** 将角度归一化到 (-180, 180] */
function wrapYawDeg(yaw) {
  let y = yaw % 360;
  if (y > 180) y -= 360;
  if (y <= -180) y += 360;
  return y;
}

/** 构造初始船体状态 */
function createBoatState(x, z, yawDeg = 90.0) {
  return {
    x,
    z,
    vx: 0.0,
    vz: 0.0,
    yaw: wrapYawDeg(yawDeg),
    deltaRotation: 0.0,
    friction: 0.98,
    onVoid: false,
    onConcrete: false,
    onSlime: false,
    onBlueIce: false,
    collidedX: false,
    collidedZ: false,
    collided: false,
    leftPaddle: false,
    rightPaddle: false,
    tick: 0,
  };
}

/** 克隆状态（零嵌套分配） */
function cloneBoatState(s) {
  return {
    x: s.x,
    z: s.z,
    vx: s.vx,
    vz: s.vz,
    yaw: s.yaw,
    deltaRotation: s.deltaRotation,
    friction: s.friction,
    onVoid: s.onVoid,
    onConcrete: s.onConcrete,
    onSlime: s.onSlime,
    onBlueIce: s.onBlueIce,
    collidedX: s.collidedX,
    collidedZ: s.collidedZ,
    collided: s.collided,
    leftPaddle: s.leftPaddle,
    rightPaddle: s.rightPaddle,
    tick: s.tick,
  };
}

/** 将 actionId 或 {forward,backward,left,right} 统一规整 */
function normalizeInput(input) {
  if (typeof input === 'number') {
    return ACTIONS[input] || ACTIONS[0];
  }
  if (!input) return ACTIONS[0];
  return input;
}

/** 计算输入对应的离散 actionId（0..8） */
function inputToActionId(input) {
  if (typeof input === 'number') return input;
  if (!input) return 0;
  const f = !!input.forward;
  const b = !!input.backward;
  const l = !!input.left;
  const r = !!input.right;
  if (l && r) {
    if (f && !b) return 1;
    if (b && !f) return 6;
    return 0;
  }
  if (f && !b) return l ? 2 : (r ? 3 : 1);
  if (b && !f) return l ? 7 : (r ? 8 : 6);
  if (l) return 4;
  if (r) return 5;
  return 0;
}

/**
 * 复刻 AbstractBoat.getGroundFriction()：
 * 对船底 AABB 覆盖范围内所有具摩擦系数方块求算术平均值，并顺带返回路面类别标记。
 */
function sampleGroundFriction(track, x, z) {
  const minX = Math.floor(x - BOAT_HALF_W + 0.001);
  const maxX = Math.floor(x + BOAT_HALF_W - 0.001);
  const minZ = Math.floor(z - BOAT_HALF_W + 0.001);
  const maxZ = Math.floor(z + BOAT_HALF_W - 0.001);

  let sum = 0.0;
  let count = 0;
  let hasVoid = false;
  let hasConcrete = false;
  let hasSlime = false;
  let hasBlueIce = false;

  for (let gz = minZ; gz <= maxZ; gz++) {
    for (let gx = minX; gx <= maxX; gx++) {
      const code = track.getSurfaceCode(gx, gz);
      if (code === 48 /* void */ || code === 54 /* water */) {
        hasVoid = true;
        continue;
      }
      const slip = track.getBlockSlipperiness(gx, gz);
      if (slip !== null) {
        sum += slip;
        count++;
        if (code === 50 /* blue_ice */) hasBlueIce = true;
        else if (code === 52 /* slime */) hasSlime = true;
        else if (code === 53 /* solid/concrete */) hasConcrete = true;
      }
    }
  }

  return {
    friction: count > 0 ? sum / count : 0.9,
    onVoid: count === 0 || hasVoid && count === 0,
    onConcrete: hasConcrete,
    onSlime: hasSlime,
    onBlueIce: hasBlueIce,
    landCount: count,
  };
}

/**
 * 单轴连续扫掠裁剪（对应 MC Entity.collideBoundingBox 的 XZ 部分）：
 * 移动船体 AABB [bx0..bx1, bz0..bz1] 指定位移 (dx, 0) 或 (0, dz)，返回被阻挡后的最大合法位移。
 */
function clipAxisX(bx0, bz0, bx1, bz1, dx, colliders) {
  if (dx === 0 || colliders.length === 0) return dx;
  let clipped = dx;
  for (let i = 0; i < colliders.length; i++) {
    const c = colliders[i];
    // Z 轴必须真正重叠（排除仅擦边的贴合）
    if (c.maxZ <= bz0 + EPS || c.minZ >= bz1 - EPS) continue;
    if (clipped > 0 && c.minX >= bx1 - EPS) {
      const maxMove = c.minX - bx1;
      if (maxMove < clipped) clipped = maxMove;
    } else if (clipped < 0 && c.maxX <= bx0 + EPS) {
      const maxMove = c.maxX - bx0;
      if (maxMove > clipped) clipped = maxMove;
    }
  }
  return clipped;
}

function clipAxisZ(bx0, bz0, bx1, bz1, dz, colliders) {
  if (dz === 0 || colliders.length === 0) return dz;
  let clipped = dz;
  for (let i = 0; i < colliders.length; i++) {
    const c = colliders[i];
    if (c.maxX <= bx0 + EPS || c.minX >= bx1 - EPS) continue;
    if (clipped > 0 && c.minZ >= bz1 - EPS) {
      const maxMove = c.minZ - bz1;
      if (maxMove < clipped) clipped = maxMove;
    } else if (clipped < 0 && c.maxZ <= bz0 + EPS) {
      const maxMove = c.maxZ - bz0;
      if (maxMove > clipped) clipped = maxMove;
    }
  }
  return clipped;
}

/**
 * 执行 1 个原版 tick 的平面船体物理推进（原地修改 state，零额外对象垃圾；传入 opts.clone=true 可返回副本）
 *
 * @param {object} track — TrackMap 实例
 * @param {object} state — 船体状态
 * @param {number|object} input — actionId (0..8) 或 {forward, backward, left, right}
 * @param {object} [opts]
 *   @param {number} [opts.frictionScale=1.0] — 用于域随机化鲁棒测试的滑度扰动乘子
 *   @param {boolean} [opts.gateOpen] — 覆盖发车门开关态
 *   @param {string} [opts.dynamicMode] — 覆盖动态活塞模式
 * @returns {object} 更新后的 state
 */
function stepBoat(track, state, input, opts = null) {
  const inp = normalizeInput(input);
  const f = !!inp.forward;
  const b = !!inp.backward;
  const l = !!inp.left;
  const r = !!inp.right;
  const frictionScale = opts && opts.frictionScale !== undefined ? opts.frictionScale : 1.0;

  // 1) floatBoat()：采样脚下加权摩擦系数并衰减速度与角速度
  const ground = sampleGroundFriction(track, state.x, state.z);
  let invFriction = ground.friction;
  if (frictionScale !== 1.0 && invFriction > 0) {
    // 围绕 1.0 轻微扰动阻尼 (1 - f)
    invFriction = Math.max(0.1, Math.min(0.995, 1.0 - (1.0 - invFriction) * frictionScale));
  }

  let vx = state.vx * invFriction;
  let vz = state.vz * invFriction;
  let deltaRotation = state.deltaRotation * invFriction;

  // 原版极小速度截断
  if (Math.abs(vx) < 1e-6) vx = 0;
  if (Math.abs(vz) < 1e-6) vz = 0;
  if (Math.abs(deltaRotation) < 1e-6) deltaRotation = 0;

  // 2) controlBoat()：先累计舵角再推进朝向，再施加浆划前向/后向推力
  if (l) deltaRotation -= 1.0;
  if (r) deltaRotation += 1.0;
  const yaw = wrapYawDeg(state.yaw + deltaRotation);

  let thrust = 0.0;
  if (r !== l && !f && !b) {
    thrust += 0.005;
  }
  if (f) {
    thrust += 0.04;
  }
  if (b) {
    thrust -= 0.005;
  }

  const rad = -yaw * DEG2RAD;
  vx += Math.fround(Math.sin(rad)) * thrust;
  vz += Math.fround(Math.cos(rad)) * thrust;

  // 船桨动画包标志（对应 C2S packet_steer_boat 的 leftPaddle / rightPaddle）
  const leftPaddle = (r && !l) || (f && !b);
  const rightPaddle = (l && !r) || (f && !b);

  // 3) move()：轴分离连续扫掠碰撞（按位移绝对值决定先解哪轴，防止角点卡死）
  const sweepMinX = Math.min(state.x, state.x + vx) - BOAT_HALF_W - 0.05;
  const sweepMaxX = Math.max(state.x, state.x + vx) + BOAT_HALF_W + 0.05;
  const sweepMinZ = Math.min(state.z, state.z + vz) - BOAT_HALF_W - 0.05;
  const sweepMaxZ = Math.max(state.z, state.z + vz) + BOAT_HALF_W + 0.05;
  const colliders = track.collectColliders(sweepMinX, sweepMinZ, sweepMaxX, sweepMaxZ, state.tick, opts);

  let bx0 = state.x - BOAT_HALF_W;
  let bx1 = state.x + BOAT_HALF_W;
  let bz0 = state.z - BOAT_HALF_W;
  let bz1 = state.z + BOAT_HALF_W;

  let dx = vx;
  let dz = vz;
  let collidedX = false;
  let collidedZ = false;

  if (Math.abs(vx) >= Math.abs(vz)) {
    const cx = clipAxisX(bx0, bz0, bx1, bz1, dx, colliders);
    if (cx !== dx) { collidedX = true; dx = cx; }
    bx0 += dx; bx1 += dx;
    const cz = clipAxisZ(bx0, bz0, bx1, bz1, dz, colliders);
    if (cz !== dz) { collidedZ = true; dz = cz; }
    bz0 += dz; bz1 += dz;
  } else {
    const cz = clipAxisZ(bx0, bz0, bx1, bz1, dz, colliders);
    if (cz !== dz) { collidedZ = true; dz = cz; }
    bz0 += dz; bz1 += dz;
    const cx = clipAxisX(bx0, bz0, bx1, bz1, dx, colliders);
    if (cx !== dx) { collidedX = true; dx = cx; }
    bx0 += dx; bx1 += dx;
  }

  // 碰撞清零该轴速度（贴墙保留另一轴速度滑行）
  if (collidedX) vx = 0;
  if (collidedZ) vz = 0;

  state.x = (bx0 + bx1) * 0.5;
  state.z = (bz0 + bz1) * 0.5;
  state.vx = vx;
  state.vz = vz;
  state.yaw = yaw;
  state.deltaRotation = deltaRotation;
  state.friction = ground.friction;
  state.onVoid = ground.onVoid;
  state.onConcrete = ground.onConcrete;
  state.onSlime = ground.onSlime;
  state.onBlueIce = ground.onBlueIce;
  state.collidedX = collidedX;
  state.collidedZ = collidedZ;
  state.collided = collidedX || collidedZ;
  state.leftPaddle = leftPaddle;
  state.rightPaddle = rightPaddle;
  state.tick = state.tick + 1;
  return state;
}

/** 计算当前船速（格/tick 与 m/s） */
function getSpeed(state) {
  return Math.hypot(state.vx, state.vz);
}

/** 计算船头朝向与实际速度矢量的侧滑漂移角（度，[-180, 180]） */
function getSlipAngleDeg(state) {
  const spd = Math.hypot(state.vx, state.vz);
  if (spd < 0.02) return 0;
  const velYawDeg = Math.atan2(-state.vx, state.vz) * RAD2DEG;
  return wrapYawDeg(velYawDeg - state.yaw);
}

/** 计算朝向目标点 (tx, tz) 的有符号转向角误差（度，>0 需右转，<0 需左转） */
function getAngleErrorToTarget(state, tx, tz) {
  const targetYaw = Math.atan2(-(tx - state.x), tz - state.z) * RAD2DEG;
  return wrapYawDeg(targetYaw - state.yaw);
}

const exported = {
  BOAT_WIDTH,
  BOAT_HALF_W,
  BOAT_HEIGHT,
  DEG2RAD,
  RAD2DEG,
  ACTIONS,
  RACING_ACTION_IDS,
  wrapYawDeg,
  createBoatState,
  cloneBoatState,
  normalizeInput,
  inputToActionId,
  sampleGroundFriction,
  stepBoat,
  getSpeed,
  getSlipAngleDeg,
  getAngleErrorToTarget,
};

if (typeof module !== 'undefined' && module.exports) {
  module.exports = exported;
}
if (root) {
  root.IceboatPhysics = exported;
}
})(typeof globalThis !== 'undefined' ? globalThis : this);
