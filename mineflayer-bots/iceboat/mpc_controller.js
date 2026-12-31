(function (root) {
'use strict';
/**
 * mpc_controller.js — 冰船名义轨迹追踪 + 轻量短视域 MPC 闭环纠偏控制器（纯 JS）
 *
 * 设计要点：
 *   1. 正常状态（误差 < 阈值）：直接采用 plan.json 中预存的最优动作 u[k]，零开销贴近极限。
 *   2. 扰动状态（发车微偏、拉回、网络抖动、擦墙、动态活塞升起）：
 *      在当前真实船状态上启动短视域滚动预测（默认 horizon=8 tick），
 *      枚举宏动作序列，利用同一套 boat_physics.js 挑出能安全回到参考轨迹的最佳动作。
 *   3. 脱困/发车对齐：提供独立函数 computeStagingAction 与 computeRecoveryAction。
 */

const physicsMod = (typeof require === 'function')
  ? require('./boat_physics')
  : root.IceboatPhysics;

const {
  ACTIONS,
  RACING_ACTION_IDS,
  BOAT_HALF_W,
  cloneBoatState,
  stepBoat,
  getSpeed,
  getAngleErrorToTarget,
  wrapYawDeg,
} = physicsMod;

/**
 * 在 plan.trajectory 中围绕 hintIdx 局部搜索最近参考点索引
 */
function findNearestTrajectoryIndex(traj, x, z, hintIdx = 0, back = 18, ahead = 45) {
  const n = traj.length;
  if (n === 0) return { index: 0, dist: 0 };
  const start = Math.max(0, hintIdx - back);
  const end = Math.min(n - 1, hintIdx + ahead);
  let bestIdx = start;
  let bestD2 = Infinity;
  for (let i = start; i <= end; i++) {
    const dx = x - traj[i].x;
    const dz = z - traj[i].z;
    const d2 = dx * dx + dz * dz;
    if (d2 < bestD2) {
      bestD2 = d2;
      bestIdx = i;
    }
  }
  return { index: bestIdx, dist: Math.sqrt(bestD2) };
}

/**
 * 默认控制器参数
 */
const DEFAULT_MPC_CONFIG = {
  posTolerance: 0.16,       // 位置误差小于该值且角度正常 → 直接使用名义动作
  yawToleranceDeg: 3.5,     // 航向误差阈值（度）
  speedTolerance: 0.18,     // 速度误差阈值（格/tick）
  horizon: 14,              // MPC 滚动预测步数（tick，约 0.7s 前瞻，确保急弯与动态活塞区来得及修正）
  safetyMargin: 0.18,       // 与栅栏/活塞的安全余量
  concreteRule: 'free',     // 'free' | 'soft' | 'forbid'
  recoveryDist: 8.5,        // 偏离超过该距离触发脱困
  dynamicLookahead: 22,     // 靠近动态活塞障碍时强制启用 MPC
};

/**
 * 评估一次短视域模拟的代价（越小越好）
 */
function evaluateRolloutCost(track, state, traj, refIdx, cfg, hitWallCount, hitDynCount, minClr, onConcreteCount, onSlimeCount) {
  const n = traj.length;
  const targetIdx = Math.min(n - 1, refIdx + cfg.horizon);
  const tgt = traj[targetIdx];
  const dx = state.x - tgt.x;
  const dz = state.z - tgt.z;
  const posErr = Math.hypot(dx, dz);
  const yawErr = Math.abs(wrapYawDeg(state.yaw - tgt.yaw));
  const spd = getSpeed(state);
  const tgtVx = tgt.vx || 0;
  const tgtVz = tgt.vz || 0;
  const tgtSpd = Math.hypot(tgtVx, tgtVz);
  const spdErr = Math.abs(spd - tgtSpd);
  // 速度矢量与参考速度矢量差（比单纯标量速度更能稳住漂移角！）
  const velVecErr = Math.hypot(state.vx - tgtVx, state.vz - tgtVz);

  // 推进奖励：尽量往参考终点方向跑得更远
  const near = findNearestTrajectoryIndex(traj, state.x, state.z, targetIdx, 18, 22);
  const progressBonus = (near.index - refIdx) * 0.85;

  let cost =
    posErr * 2.4 +
    velVecErr * 3.8 +
    (yawErr / 30.0) * 1.8 +
    spdErr * 1.2 -
    progressBonus;
  // 严禁停滞
  if (spd < 0.08 && tgtSpd > 0.15) cost += 20.0;

  if (hitWallCount > 0) cost += 90 * hitWallCount;
  if (hitDynCount > 0) cost += 140 * hitDynCount;
  if (minClr < cfg.safetyMargin) {
    const gap = cfg.safetyMargin - Math.max(0, minClr);
    cost += gap * gap * 110 + gap * 16;
  }
  if (onSlimeCount > 0) cost += onSlimeCount * 10.0;
  if (cfg.concreteRule === 'forbid') {
    cost += onConcreteCount * 45.0;
  } else if (cfg.concreteRule === 'soft') {
    cost += onConcreteCount * 2.2;
  }
  return cost;
}

/**
 * 是否处在动态活塞障碍敏感区（提前切入闭环避障）
 */
function isNearDynamicBlock(track, x, z, radius = 22) {
  const dyn = track.dynamicBlocks;
  if (!dyn || dyn.length === 0) return false;
  for (let i = 0; i < dyn.length; i++) {
    const d = dyn[i];
    if (Math.hypot(x - (d.x + 0.5), z - (d.z + 0.5)) <= radius) return true;
  }
  return false;
}

/**
 * 核心单步决策：返回 { actionId, mode: 'nominal'|'mpc'|'recovery', refIdx, posErr, yawErr }
 *
 * @param {object} track — TrackMap 实例
 * @param {object} state — 当前真实船状态
 * @param {object} plan — 方案包（含 trajectory）
 * @param {number} hintIdx — 上一帧匹配的参考轨迹索引
 * @param {object} [userCfg] — 可选参数覆盖
 * @param {object} [simOpts] — 透传给 stepBoat（如 dynamicMode:'override'）
 */
function computeControlAction(track, state, plan, hintIdx = 0, userCfg = null, simOpts = null) {
  const cfg = userCfg ? { ...DEFAULT_MPC_CONFIG, ...userCfg } : DEFAULT_MPC_CONFIG;
  const traj = plan.trajectory;
  if (!traj || traj.length === 0) {
    return { actionId: 1, mode: 'fallback', refIdx: 0, posErr: 0, yawErr: 0 };
  }

  const near = findNearestTrajectoryIndex(traj, state.x, state.z, hintIdx);
  const refIdx = near.index;
  const ref = traj[refIdx];
  const posErr = near.dist;
  const yawErr = Math.abs(wrapYawDeg(state.yaw - ref.yaw));
  const curSpd = getSpeed(state);
  const refSpd = Math.hypot(ref.vx || 0, ref.vz || 0);
  const spdErr = Math.abs(curSpd - refSpd);

  // 偏离过大或低速卡墙：交给脱困逻辑倒车摆头脱离
  if (posErr > cfg.recoveryDist || (state.collided && curSpd < 0.05)) {
    const tgtAhead = traj[Math.min(traj.length - 1, refIdx + 12)];
    return {
      actionId: computeRecoveryAction(track, state, tgtAhead.x, tgtAhead.z, simOpts),
      mode: 'recovery',
      refIdx,
      posErr,
      yawErr,
    };
  }

  // 靠近动态活塞区且启用实时避障，或者误差超出容差 → 启用 MPC 滚动寻优
  const forceMpcForDynamic = isNearDynamicBlock(track, state.x, state.z, cfg.dynamicLookahead);
  const withinTol = posErr <= cfg.posTolerance
    && yawErr <= cfg.yawToleranceDeg
    && spdErr <= cfg.speedTolerance
    && !state.collided;

  if (withinTol && !forceMpcForDynamic) {
    return {
      actionId: ref.a !== undefined ? ref.a : 1,
      mode: 'nominal',
      refIdx,
      posErr,
      yawErr,
    };
  }

  // 轻量 MPC：枚举“前段 4 tick 动作 a1 + 后段 (H-4) tick 动作 a2”共 6×6 = 36 组，外加 1 组名义参考序列
  // 36 × 8 ≈ 288 次 stepBoat，单核耗时 < 0.2ms，完全可在 50ms tick 预算内秒完成
  const horizon = cfg.horizon;
  const split = Math.max(2, Math.floor(horizon / 2));

  let bestCost = Infinity;
  let bestAction = ref.a !== undefined ? ref.a : 1;

  // 候选 0：直接沿着参考动作跑完 horizon
  {
    const sim = cloneBoatState(state);
    let hitWall = 0, hitDyn = 0, conc = 0, slime = 0, minClr = 2.5;
    for (let t = 0; t < horizon; t++) {
      const k = Math.min(traj.length - 1, refIdx + t);
      const act = traj[k].a !== undefined ? traj[k].a : 1;
      stepBoat(track, sim, act, simOpts);
      if (sim.collided) {
        if (isNearDynamicBlock(track, sim.x, sim.z, 2.2)) hitDyn++;
        else hitWall++;
      }
      if (sim.onConcrete) conc++;
      if (sim.onSlime) slime++;
      const c = track.minClearance(sim.x, sim.z, BOAT_HALF_W, sim.tick, simOpts);
      if (c < minClr) minClr = c;
    }
    bestCost = evaluateRolloutCost(track, sim, traj, refIdx, cfg, hitWall, hitDyn, minClr, conc, slime);
    bestAction = ref.a !== undefined ? ref.a : 1;
  }

  // 候选 1..36：两段宏动作搜索
  const candidates = curSpd < 0.12 ? [1, 2, 3, 4, 5, 7, 8] : RACING_ACTION_IDS;
  for (let i = 0; i < candidates.length; i++) {
    const a1 = candidates[i];
    for (let j = 0; j < RACING_ACTION_IDS.length; j++) {
      const a2 = RACING_ACTION_IDS[j];
      const sim = cloneBoatState(state);
      let hitWall = 0, hitDyn = 0, conc = 0, slime = 0, minClr = 2.5;
      for (let t = 0; t < horizon; t++) {
        const act = t < split ? a1 : a2;
        stepBoat(track, sim, act, simOpts);
        if (sim.collided) {
          if (isNearDynamicBlock(track, sim.x, sim.z, 2.2)) hitDyn++;
          else hitWall++;
        }
        if (sim.onConcrete) conc++;
        if (sim.onSlime) slime++;
        const c = track.minClearance(sim.x, sim.z, BOAT_HALF_W, sim.tick, simOpts);
        if (c < minClr) minClr = c;
      }
      const cost = evaluateRolloutCost(track, sim, traj, refIdx, cfg, hitWall, hitDyn, minClr, conc, slime);
      if (cost < bestCost) {
        bestCost = cost;
        bestAction = a1;
      }
    }
  }

  return {
    actionId: bestAction,
    mode: 'mpc',
    refIdx,
    posErr,
    yawErr,
  };
}

/**
 * 脱困动作：朝目标点转向推进；若正面对障碍撞停则倒车转向
 */
function computeRecoveryAction(track, state, tx, tz) {
  const err = getAngleErrorToTarget(state, tx, tz);
  const absErr = Math.abs(err);
  if (state.collided && absErr < 65) {
    return err >= 0 ? 7 : 8; // S+A / S+D 倒车摆头
  }
  if (absErr > 55) {
    return err > 0 ? 5 : 4; // 原地纯转向
  }
  if (absErr > 12) {
    return err > 0 ? 3 : 2; // W+D / W+A
  }
  return 1; // W
}

/**
 * 发车线对齐动作：用于 bot 在发车门打开前把船精准微调到 spawn (x0, z0, yaw0)
 * 返回 { ready: boolean, actionId: number, dist: number, yawErr: number }
 */
function computeStagingAction(state, targetX, targetZ, targetYawDeg, posTol = 0.08, yawTol = 2.0) {
  const dist = Math.hypot(targetX - state.x, targetZ - state.z);
  const yawErr = wrapYawDeg(targetYawDeg - state.yaw);
  const spd = getSpeed(state);

  if (dist <= posTol && Math.abs(yawErr) <= yawTol && spd <= 0.03) {
    return { ready: true, actionId: 0, dist, yawErr };
  }

  // 先移动到点附近，再原地调头
  if (dist > 0.35) {
    const dirErr = getAngleErrorToTarget(state, targetX, targetZ);
    if (Math.abs(dirErr) > 35) {
      return { ready: false, actionId: dirErr > 0 ? 5 : 4, dist, yawErr };
    }
    if (spd > 0.15) {
      return { ready: false, actionId: 0, dist, yawErr }; // 滑行减速
    }
    if (Math.abs(dirErr) > 8) {
      return { ready: false, actionId: dirErr > 0 ? 3 : 2, dist, yawErr };
    }
    return { ready: false, actionId: 1, dist, yawErr };
  }

  // 已经在发车点内：只调朝向和等停稳
  if (Math.abs(yawErr) > yawTol) {
    return { ready: false, actionId: yawErr > 0 ? 5 : 4, dist, yawErr };
  }
  return { ready: false, actionId: 0, dist, yawErr };
}

/**
 * 将 actionId 转换为 Mineflayer 所需的布尔输入对象与船桨状态
 */
function actionToInputs(actionId) {
  const a = ACTIONS[actionId] || ACTIONS[0];
  return {
    forward: a.forward,
    backward: a.backward,
    left: a.left,
    right: a.right,
  };
}

const exported = {
  DEFAULT_MPC_CONFIG,
  findNearestTrajectoryIndex,
  computeControlAction,
  computeRecoveryAction,
  computeStagingAction,
  actionToInputs,
};

if (typeof module !== 'undefined' && module.exports) {
  module.exports = exported;
}
if (root) {
  root.IceboatMPC = exported;
}
})(typeof globalThis !== 'undefined' ? globalThis : this);
