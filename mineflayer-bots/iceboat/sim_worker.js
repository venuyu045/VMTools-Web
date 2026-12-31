'use strict';
/**
 * sim_worker.js — 浏览器 Web Worker 并行评估节点
 * 主线程把 trackData 与一批候选基因组发过来，Worker 独立零阻塞高速跑完整圈评估！
 */
importScripts('/lib/track_map.js', '/lib/boat_physics.js', '/lib/optimizer.js');

const { TrackMap } = self.IceboatTrackMap;
const {
  buildRacingLineFromGenome,
  rolloutRacingLine,
  replayActions,
  optimizeActionWindow,
  runGlobalBeamSearch,
  runTubeBeamRefinement,
} = self.IceboatOptimizer;

let track = null;
let cachedBaseVer = -1;
let cachedBaseActions = null;
let cachedBaseSnapshots = null;
let cachedBaseCfgKey = '';

function ensureBaseSnapshots(baseVer, baseActions, cfg) {
  const cfgKey = `${cfg.concreteRule || 'free'}|${cfg.dynamicMode || 'up'}|${cfg.safetyMargin ?? 0.2}|${cfg.wallPenalty ?? 110}|${cfg.slimePenalty ?? 14}|${cfg.marginWeight ?? 14}`;
  if (cachedBaseVer === baseVer && cachedBaseSnapshots && cachedBaseCfgKey === cfgKey) {
    return;
  }
  const rep = replayActions(track, baseActions, cfg, false, true);
  cachedBaseVer = baseVer;
  cachedBaseActions = rep.actions;
  cachedBaseSnapshots = rep.snapshots;
  cachedBaseCfgKey = cfgKey;
}

self.onmessage = function (ev) {
  const msg = ev.data || {};
  if (msg.type === 'init') {
    const raw = msg.trackData;
    // 直接复用主线程算好的 SDF 距离场与冰宽数组，彻底跳过 12 核重复重算！
    if (msg.staticSdf) raw._staticSdf = msg.staticSdf;
    if (msg.halfWidths) raw._halfWidths = msg.halfWidths;
    track = new TrackMap(raw);
    cachedBaseVer = -1;
    cachedBaseActions = null;
    cachedBaseSnapshots = null;
    cachedBaseCfgKey = '';
    self.postMessage({ type: 'ready' });
    return;
  }
  if (msg.type === 'eval' && track) {
    const { taskId, genome, cfg, recordTrajectory } = msg;
    const line = buildRacingLineFromGenome(track, genome);
    const res = rolloutRacingLine(track, line, genome, cfg, !!recordTrajectory);
    self.postMessage({
      type: 'result',
      taskId,
      genome,
      result: {
        finished: res.finished,
        finishTick: res.finishTick,
        lapTimeSec: res.lapTimeSec,
        passedCps: res.passedCps,
        totalCps: res.totalCps,
        maxProgress: res.maxProgress,
        collisions: res.collisions,
        concreteTicks: res.concreteTicks,
        slimeTicks: res.slimeTicks,
        marginViolation: res.marginViolation,
        score: res.score,
        sectorTicks: res.sectorTicks,
        actions: recordTrajectory ? res.actions : null,
        trajectory: res.trajectory || null,
      },
    });
    return;
  }
  if (msg.type === 'replayActions' && track) {
    const { taskId, actions, cfg, recordTrajectory } = msg;
    const res = replayActions(track, actions, cfg, !!recordTrajectory, false);
    self.postMessage({
      type: 'result',
      taskId,
      result: {
        finished: res.finished,
        finishTick: res.finishTick,
        lapTimeSec: res.lapTimeSec,
        passedCps: res.passedCps,
        totalCps: res.totalCps,
        maxProgress: res.maxProgress,
        collisions: res.collisions,
        concreteTicks: res.concreteTicks,
        slimeTicks: res.slimeTicks,
        marginViolation: res.marginViolation,
        score: res.score,
        sectorTicks: res.sectorTicks,
        actions: res.actions,
        trajectory: res.trajectory || null,
      },
    });
    return;
  }
  if (msg.type === 'globalBeam' && track) {
    const { taskId, cfg, beamOpts } = msg;
    const res = runGlobalBeamSearch(track, cfg, beamOpts);
    self.postMessage({
      type: 'result',
      taskId,
      result: {
        finished: res.finished,
        finishTick: res.finishTick,
        lapTimeSec: res.lapTimeSec,
        passedCps: res.passedCps,
        totalCps: res.totalCps,
        maxProgress: res.maxProgress,
        collisions: res.collisions,
        concreteTicks: res.concreteTicks,
        slimeTicks: res.slimeTicks,
        marginViolation: res.marginViolation,
        score: res.score,
        sectorTicks: res.sectorTicks,
        actions: res.actions,
        trajectory: res.trajectory || null,
        beamMeta: res.beamMeta || null,
      },
    });
    return;
  }
  if (msg.type === 'tubeBeam' && track) {
    const { taskId, baseActions, cfg, tubeOpts } = msg;
    const res = runTubeBeamRefinement(track, baseActions, cfg, tubeOpts);
    self.postMessage({
      type: 'result',
      taskId,
      result: {
        finished: res.finished,
        finishTick: res.finishTick,
        lapTimeSec: res.lapTimeSec,
        passedCps: res.passedCps,
        totalCps: res.totalCps,
        maxProgress: res.maxProgress,
        collisions: res.collisions,
        concreteTicks: res.concreteTicks,
        slimeTicks: res.slimeTicks,
        marginViolation: res.marginViolation,
        score: res.score,
        sectorTicks: res.sectorTicks,
        actions: res.actions,
        trajectory: res.trajectory || null,
        tubeMeta: res.tubeMeta || null,
      },
    });
    return;
  }
  if (msg.type === 'actionWindow' && track) {
    const { taskId, baseVer, baseActions, baseScore, startTick, windowLen, cfg, seed } = msg;
    ensureBaseSnapshots(baseVer, baseActions, cfg);
    const snap = cachedBaseSnapshots[Math.min(startTick, cachedBaseSnapshots.length - 1)];
    const endIdx = Math.min(startTick + windowLen, cachedBaseSnapshots.length - 1);
    const endAnchor = cachedBaseSnapshots[endIdx] || null;
    const improved = optimizeActionWindow(track, cachedBaseActions, snap, startTick, windowLen, cfg, seed, baseScore, endAnchor);
    if (!improved) {
      self.postMessage({ type: 'result', taskId, improved: null });
      return;
    }
    self.postMessage({
      type: 'result',
      taskId,
      improved: {
        actions: improved.actions,
        result: improved.result,
        method: improved.method,
        startTick: improved.startTick,
        endTick: improved.endTick,
        evalCount: improved.evalCount,
      },
    });
  }
};
