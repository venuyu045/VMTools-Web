'use strict';
/**
 * handlers/iceboat.js — MC 26.3 全自动 AI 冰船 WS 方法适配层与闭环执行引擎
 *
 * 暴露给 Python 后端插件 plugins/builtin/iceboat.py 的 WS 方法：
 *   iceboat_load_plan({ plan })                                  → 加载 plan.json 方案包
 *   iceboat_start({ laps?, wait_for_gate?, mode?, auto_mount?, mount_radius? }) → 启动执行
 *   iceboat_stop({})                                             → 立即停止
 *   iceboat_status({})                                           → 查询状态/圈速/偏差/拉回统计
 *   iceboat_unload({})                                           → 卸载当前方案
 *   iceboat_record_probe({ ticks?, actions? })                   → 真服逐 tick 物理校准探针
 *
 * 关键协议细节（MC 26.3 / 协议 777）：
 *   1. mineflayer 4.39 上船后会把 shouldUsePhysics 置 false（不发玩家 move 包），
 *      但 physics.js 的 tickPhysics 仍会每 tick 发一次 tick_end（防踢补丁）。
 *      本引擎挂载在 bot.on('physicsTick') 内，严格依次发送：
 *        player_input → steer_boat → vehicle_move
 *      然后交由 physics.js 发出本 tick 唯一的 tick_end，绝不双发/漏发。
 *   2. 监听服务端 S2C vehicle_move（反校正/拉回），立即重同步本地积分状态并由 MPC 纠偏。
 *   3. 实时读取 dynamicBlocks 对应世界方块状态（如 X=3371, Y=64, Z=7796..7802 活塞浮冰），
 *      动态注入 MPC 局部碰撞盒实现“升起绕行、收回抄近道”。
 */

let Vec3;
try {
  ({ Vec3 } = require('vec3'));
} catch {
  Vec3 = class Vec3Compat {
    constructor(x, y, z) { this.x = x; this.y = y; this.z = z; }
  };
}
const { TrackMap } = require('../iceboat/track_map');
const {
  createBoatState,
  stepBoat,
  getSpeed,
  wrapYawDeg,
} = require('../iceboat/boat_physics');
const {
  computeControlAction,
  computeStagingAction,
  actionToInputs,
} = require('../iceboat/mpc_controller');

function isBoatEntity(ent) {
  if (!ent) return false;
  const name = String(ent.name || ent.entityType || '').toLowerCase();
  return name.includes('boat') || name.includes('raft');
}

function createIceboatHandlers(bot, deps = {}) {
  const { broadcast, createEvent } = deps;

  let plan = null;
  let track = null;
  let state = 'IDLE'; // IDLE | MOUNTING | STAGING | WAIT_GATE | RACING | FINISHED | PROBING | ERROR
  let simState = null;
  let runMode = 'mpc'; // 'mpc' | 'open_loop'
  let targetLaps = 1;
  let completedLaps = 0;
  let currentLapStartTick = 0;
  let lapTimesSec = [];
  let waitForGate = true;
  let autoMount = true;
  let mountRadius = 5.0;

  let tickListener = null;
  let vehicleMoveListener = null;
  let dismountListener = null;

  let refIdx = 0;
  let nextCp = 1;
  let passedCps = 0;
  let pullbackCount = 0;
  let mpcTicks = 0;
  let nominalTicks = 0;
  let recoveryTicks = 0;
  let lastPosErr = 0;
  let lastError = null;
  let currentDynamicStates = [];
  let totalRunTicks = 0;

  // 校准探针状态
  let probeResolve = null;
  let probeActions = [];
  let probeRecords = [];
  let probeTick = 0;

  function emit(event, data) {
    try {
      if (typeof broadcast === 'function' && typeof createEvent === 'function') {
        broadcast(createEvent(event, data || {}));
      }
    } catch { /* 广播失败不影响主循环 */ }
  }

  function detachListeners() {
    if (tickListener) {
      bot.removeListener('physicsTick', tickListener);
      tickListener = null;
    }
    if (vehicleMoveListener && bot._client) {
      bot._client.removeListener('vehicle_move', vehicleMoveListener);
      vehicleMoveListener = null;
    }
    if (dismountListener) {
      bot.removeListener('dismount', dismountListener);
      dismountListener = null;
    }
  }

  function writeBoatPackets(inputs, leftPaddle, rightPaddle, worldX, worldY, worldZ, yawDeg) {
    if (!bot._client || bot._client.state !== 'play') return;
    try {
      bot._client.write('player_input', {
        inputs: {
          forward: !!inputs.forward,
          backward: !!inputs.backward,
          left: !!inputs.left,
          right: !!inputs.right,
          jump: false,
          shift: false,
          sprint: false,
        },
      });
    } catch { /* 忽略单个包兼容异常 */ }
    try {
      bot._client.write('steer_boat', {
        leftPaddle: !!leftPaddle,
        rightPaddle: !!rightPaddle,
      });
    } catch { /* ignore */ }
    try {
      bot._client.write('vehicle_move', {
        x: worldX,
        y: worldY,
        z: worldZ,
        yaw: yawDeg,
        pitch: 0,
        onGround: true,
      });
    } catch { /* ignore */ }
  }

  function findNearestBoat(radius = 5.0) {
    if (!bot.entities || !bot.entity) return null;
    const p = bot.entity.position;
    let best = null;
    let bestD = radius;
    for (const ent of Object.values(bot.entities)) {
      if (!isBoatEntity(ent) || !ent.position) continue;
      const d = p.distanceTo(ent.position);
      if (d <= bestD) {
        bestD = d;
        best = ent;
      }
    }
    return best;
  }

  function readWorldBlockName(wx, wy, wz) {
    try {
      if (typeof bot.blockAt !== 'function') return null;
      const blk = bot.blockAt(new Vec3(Math.floor(wx), Math.floor(wy), Math.floor(wz)));
      return blk ? String(blk.name || '').toLowerCase() : null;
    } catch {
      return null;
    }
  }

  function refreshDynamicBlocks() {
    if (!track || !track.dynamicBlocks.length) return;
    const states = [];
    for (let i = 0; i < track.dynamicBlocks.length; i++) {
      const d = track.dynamicBlocks[i];
      const name = readWorldBlockName(d.worldX, d.worldY, d.worldZ);
      // 未知/未加载区块保守按“升起”处理；显式空气/水视为已收回
      const ext = name === null ? true : (name !== 'air' && name !== 'cave_air' && name !== 'void_air' && name !== 'water');
      states.push(ext);
    }
    track.dynamicOverride = states;
    track.dynamicMode = 'override';
    currentDynamicStates = states;
  }

  function isStartGateOpen() {
    if (!track || !track.startLine || !track.startLine.watchWorld) return true;
    const [wx, wy, wz] = track.startLine.watchWorld;
    const name = readWorldBlockName(wx, wy, wz);
    if (name === null) return false;
    return !name.includes('fence');
  }

  function syncSimFromVehicle() {
    if (!track || !bot.vehicle || !bot.vehicle.position) return false;
    const vp = bot.vehicle.position;
    const loc = track.worldToLocal(vp.x, vp.z);
    // mineflayer yaw 为弧度（0=南/+Z 或北取决于映射），统一优先保留自身积分角
    const yawDeg = simState ? simState.yaw : track.spawn.yawDeg;
    simState = createBoatState(loc.x, loc.z, yawDeg);
    return true;
  }

  function stopInternal(reason = 'stopped') {
    detachListeners();
    if (probeResolve) {
      const r = probeResolve;
      probeResolve = null;
      r({ ok: false, reason, records: probeRecords });
    }
    if (state !== 'IDLE' && state !== 'FINISHED' && state !== 'ERROR') {
      state = 'IDLE';
      emit('iceboat_status', getStatus());
    }
  }

  function getStatus() {
    const worldPos = (track && simState)
      ? track.localToWorld(simState.x, simState.z, track.boatY)
      : (bot.entity && bot.entity.position ? { x: bot.entity.position.x, y: bot.entity.position.y, z: bot.entity.position.z } : null);
    return {
      state,
      plan_loaded: !!plan,
      plan_name: plan && plan.meta ? plan.meta.name : null,
      target_lap_sec: plan && plan.meta ? plan.meta.lapTimeSec : null,
      mode: runMode,
      target_laps: targetLaps,
      completed_laps: completedLaps,
      lap_times_sec: lapTimesSec,
      current_lap_sec: simState ? +((totalRunTicks - currentLapStartTick) / 20).toFixed(2) : 0,
      passed_cps: passedCps,
      total_cps: track ? Math.max(0, track.checkpoints.length - 1) : 0,
      speed_mps: simState ? +(getSpeed(simState) * 20).toFixed(2) : 0,
      world_pos: worldPos,
      pos_err: +lastPosErr.toFixed(3),
      pullback_count: pullbackCount,
      mpc_ticks: mpcTicks,
      nominal_ticks: nominalTicks,
      recovery_ticks: recoveryTicks,
      dynamic_states: currentDynamicStates,
      mounted: !!bot.vehicle,
      last_error: lastError,
    };
  }

  function bindRuntimeListeners() {
    detachListeners();

    vehicleMoveListener = (pkt) => {
      if (!track || !simState || !pkt) return;
      const loc = track.worldToLocal(pkt.x, pkt.z);
      const err = Math.hypot(loc.x - simState.x, loc.z - simState.z);
      if (err > 0.12) {
        pullbackCount++;
        simState.x = loc.x;
        simState.z = loc.z;
        simState.vx = 0;
        simState.vz = 0;
        if (typeof pkt.yaw === 'number' && Number.isFinite(pkt.yaw)) {
          simState.yaw = wrapYawDeg(pkt.yaw);
        }
        lastPosErr = err;
        emit('iceboat_pullback', { error: +err.toFixed(3), pullback_count: pullbackCount, world_pos: { x: pkt.x, y: pkt.y, z: pkt.z } });
      }
    };

    dismountListener = () => {
      if (state === 'RACING' || state === 'STAGING' || state === 'WAIT_GATE' || state === 'PROBING') {
        lastError = '意外下船或船只被破坏';
        state = 'ERROR';
        stopInternal('dismounted');
        emit('iceboat_error', { reason: lastError });
      }
    };

    tickListener = () => {
      try {
        onPhysicsTick();
      } catch (err) {
        lastError = String(err && err.message ? err.message : err);
        state = 'ERROR';
        detachListeners();
        emit('iceboat_error', { reason: lastError });
      }
    };

    bot.on('physicsTick', tickListener);
    bot.on('dismount', dismountListener);
    if (bot._client) {
      bot._client.on('vehicle_move', vehicleMoveListener);
    }
  }

  function onPhysicsTick() {
    if (state === 'PROBING') {
      if (!bot.vehicle) return;
      const act = probeActions[probeTick] !== undefined ? probeActions[probeTick] : 0;
      const inputs = actionToInputs(act);
      stepBoat(track, simState, act, { gateOpen: true, dynamicMode: 'override' });
      const wp = track.localToWorld(simState.x, simState.z, track.boatY);
      writeBoatPackets(inputs, simState.leftPaddle, simState.rightPaddle, wp.x, wp.y, wp.z, simState.yaw);
      probeRecords.push({
        t: probeTick,
        a: act,
        x: +simState.x.toFixed(4),
        z: +simState.z.toFixed(4),
        vx: +simState.vx.toFixed(5),
        vz: +simState.vz.toFixed(5),
        yaw: +simState.yaw.toFixed(3),
      });
      probeTick++;
      if (probeTick >= probeActions.length) {
        const res = { ok: true, records: probeRecords };
        const fn = probeResolve;
        probeResolve = null;
        state = 'IDLE';
        detachListeners();
        if (fn) fn(res);
      }
      return;
    }

    if (!plan || !track) return;

    if (state === 'MOUNTING') {
      if (bot.vehicle) {
        syncSimFromVehicle();
        state = 'STAGING';
        emit('iceboat_status', getStatus());
        return;
      }
      const boat = findNearestBoat(mountRadius);
      if (boat) {
        try { bot.mount(boat); } catch { /* wait retry */ }
      }
      return;
    }

    if (!bot.vehicle) {
      if (autoMount) {
        state = 'MOUNTING';
        return;
      }
      lastError = '未上船';
      state = 'ERROR';
      detachListeners();
      return;
    }

    if (!simState) {
      syncSimFromVehicle();
    }

    if (state === 'STAGING') {
      const dec = computeStagingAction(simState, track.spawn.x, track.spawn.z, track.spawn.yawDeg);
      const inputs = actionToInputs(dec.actionId);
      stepBoat(track, simState, dec.actionId, { gateOpen: false });
      const wp = track.localToWorld(simState.x, simState.z, track.boatY);
      writeBoatPackets(inputs, simState.leftPaddle, simState.rightPaddle, wp.x, wp.y, wp.z, simState.yaw);
      lastPosErr = dec.dist;
      if (dec.ready) {
        state = waitForGate ? 'WAIT_GATE' : 'RACING';
        if (state === 'RACING') {
          currentLapStartTick = totalRunTicks;
          refIdx = 0;
          nextCp = 1;
          passedCps = 0;
        }
        emit('iceboat_status', getStatus());
      }
      return;
    }

    if (state === 'WAIT_GATE') {
      writeBoatPackets({ forward: false, backward: false, left: false, right: false }, false, false,
        track.localToWorld(simState.x, simState.z, track.boatY).x,
        track.worldBoatY,
        track.localToWorld(simState.x, simState.z, track.boatY).z,
        simState.yaw);
      if (isStartGateOpen()) {
        state = 'RACING';
        currentLapStartTick = totalRunTicks;
        refIdx = 0;
        nextCp = 1;
        passedCps = 0;
        emit('iceboat_gate_open', { tick: totalRunTicks });
      }
      return;
    }

    if (state === 'RACING') {
      refreshDynamicBlocks();
      const simOpts = { gateOpen: true, dynamicMode: 'override' };
      const prevX = simState.x;
      const prevZ = simState.z;

      let act;
      if (runMode === 'open_loop') {
        const k = Math.min(plan.trajectory.length - 1, totalRunTicks - currentLapStartTick);
        act = plan.trajectory[k] ? plan.trajectory[k].a : 1;
        nominalTicks++;
      } else {
        const mpcCfg = plan.controlConfig || {};
        const dec = computeControlAction(track, simState, plan, refIdx, mpcCfg, simOpts);
        refIdx = dec.refIdx;
        lastPosErr = dec.posErr;
        act = dec.actionId;
        if (dec.mode === 'nominal') nominalTicks++;
        else if (dec.mode === 'recovery') recoveryTicks++;
        else mpcTicks++;
      }

      const inputs = actionToInputs(act);
      stepBoat(track, simState, act, simOpts);
      const wp = track.localToWorld(simState.x, simState.z, track.boatY);
      writeBoatPackets(inputs, simState.leftPaddle, simState.rightPaddle, wp.x, wp.y, wp.z, simState.yaw);
      totalRunTicks++;

      const cp = track.checkpoints[nextCp];
      if (cp && Math.hypot(simState.x - cp.x, simState.z - cp.z) <= (cp.radius || 12.0)) {
        passedCps++;
        nextCp++;
      }

      if (passedCps >= Math.floor((track.checkpoints.length - 1) * 0.85)
        && (totalRunTicks - currentLapStartTick) > 180
        && track.didCrossStartLine(prevX, prevZ, simState.x, simState.z)) {
        const lapSec = +((totalRunTicks - currentLapStartTick) / 20).toFixed(2);
        completedLaps++;
        lapTimesSec.push(lapSec);
        emit('iceboat_lap_complete', { lap: completedLaps, lap_time_sec: lapSec, target_laps: targetLaps });
        if (completedLaps >= targetLaps) {
          state = 'FINISHED';
          detachListeners();
          emit('iceboat_finished', getStatus());
        } else {
          currentLapStartTick = totalRunTicks;
          refIdx = 0;
          nextCp = 1;
          passedCps = 0;
        }
      } else if (totalRunTicks % 10 === 0) {
        emit('iceboat_status', getStatus());
      }
    }
  }

  // ── 对外暴露的 WS 方法 ──
  const methods = {
    async iceboat_load_plan({ plan: rawPlan } = {}) {
      if (!rawPlan || typeof rawPlan !== 'object' || !Array.isArray(rawPlan.trajectory) || !rawPlan.trackSnapshot) {
        return { ok: false, reason: 'INVALID_PLAN', error: '方案包缺少 trajectory 或 trackSnapshot' };
      }
      stopInternal('reloading');
      plan = rawPlan;
      track = new TrackMap(rawPlan.trackSnapshot);
      simState = null;
      lastError = null;
      state = 'IDLE';
      return {
        ok: true,
        plan_name: rawPlan.meta ? rawPlan.meta.name : '未命名方案',
        lap_time_sec: rawPlan.meta ? rawPlan.meta.lapTimeSec : null,
        trajectory_len: rawPlan.trajectory.length,
      };
    },

    async iceboat_start({ laps = 1, wait_for_gate = true, mode = 'mpc', auto_mount = true, mount_radius = 5.0 } = {}) {
      if (!plan || !track) {
        return { ok: false, reason: 'NO_PLAN', error: '请先加载方案包' };
      }
      targetLaps = Math.max(1, Math.min(99, Math.round(Number(laps) || 1)));
      waitForGate = !!wait_for_gate;
      runMode = mode === 'open_loop' ? 'open_loop' : 'mpc';
      autoMount = !!auto_mount;
      mountRadius = Math.max(1, Math.min(12, Number(mount_radius) || 5.0));
      completedLaps = 0;
      lapTimesSec = [];
      totalRunTicks = 0;
      currentLapStartTick = 0;
      refIdx = 0;
      nextCp = 1;
      passedCps = 0;
      pullbackCount = 0;
      mpcTicks = 0;
      nominalTicks = 0;
      recoveryTicks = 0;
      lastError = null;

      if (bot.vehicle) {
        syncSimFromVehicle();
        state = 'STAGING';
      } else if (autoMount) {
        state = 'MOUNTING';
      } else {
        return { ok: false, reason: 'NOT_MOUNTED', error: 'bot 当前未坐在船上' };
      }
      bindRuntimeListeners();
      emit('iceboat_status', getStatus());
      return { ok: true, status: getStatus() };
    },

    async iceboat_stop() {
      stopInternal('stopped');
      return { ok: true, status: getStatus() };
    },

    async iceboat_status() {
      return { ok: true, status: getStatus() };
    },

    async iceboat_unload() {
      stopInternal('unloaded');
      plan = null;
      track = null;
      simState = null;
      return { ok: true };
    },

    async iceboat_record_probe({ actions = [1, 1, 1, 1, 1, 1, 1, 1, 1, 1] } = {}) {
      if (!bot.vehicle || !track) {
        return { ok: false, reason: 'NOT_READY', error: '需先加载方案并让 bot 上船' };
      }
      stopInternal('probe');
      syncSimFromVehicle();
      probeActions = Array.isArray(actions) ? actions : [];
      probeRecords = [];
      probeTick = 0;
      state = 'PROBING';
      bindRuntimeListeners();
      return new Promise((resolve) => {
        probeResolve = resolve;
      });
    },
  };

  return {
    methods,
    cleanup() {
      stopInternal('cleanup');
    },
  };
}

module.exports = { createIceboatHandlers };
