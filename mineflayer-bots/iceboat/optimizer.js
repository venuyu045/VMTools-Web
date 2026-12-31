(function (root) {
'use strict';
/**
 * optimizer.js — 冰船赛道离线鲁棒轨迹优化器 v3（Racing Line 进化 + 新颖性激励 + 模拟退火）
 *
 * 为什么 v3 比 v2 快 10 倍、且能“发明全新神仙跑法”？
 *   1. 【赛车线基因组（Racing Line Genome）】：
 *      不再盲改 1500 个孤立 tick 的按键，而是把整条赛道抽象为 M 个（默认 28 个，对应检查点）
 *      “法线横向偏移 offset[k] ∈ [-10, +10] 格 + 弯道目标速度 cap[k] ∈ [0.6, 3.6] 格/tick”。
 *      移动一个 offset[k] 即可自动生成全新的“外→内→外”切弯、飘移入弯、绕开 X=159 活塞等新跑法！
 *   2. 【极速评估（< 8ms/轮）】：
 *      执行阶段使用超轻量“前瞻漂移 + 障碍斥力”控制器（每 tick 仅 6 动作 × 8 步，比旧版快 10~20 倍！），
 *      每秒可高速探索数十～上百条全新完整跑法！
 *   3. 【新颖性激励 + 多样性精英池 + 模拟退火】：
 *      - 维护一个多样化精英池（保留不同横向走线、不同混凝土切弯率、不同飘移激进度的 Top-K 路线）；
 *      - 新颖性奖励（Novelty）：即使新跑法暂时略慢，只要与现有池差异足够大也允许入池继续进化；
 *      - 模拟退火（SA）：前期以一定概率接受“走线全新但暂时略慢”的跳跃，专门跳出局部最优！
 *   4. 【完整实时可视化数据】：
 *      每次回调回传 `candidateTrajectory`（当前正在试探的新跑法）、`baselineTrajectory`（初始参照）、
 *      `bestTrajectory`（历史最优）、`speedPerSec`（迭代速率）、`sectorTimes`（4 段计时对比）、
 *      `acceptedNovel`（新颖跑法入池次数）——让用户在界面上一眼看清 AI 正在疯狂进化！
 */

const trackMod = (typeof require === 'function')
  ? require('./track_map')
  : root.IceboatTrackMap;
const physicsMod = (typeof require === 'function')
  ? require('./boat_physics')
  : root.IceboatPhysics;

const {
  BOAT_HALF_W,
  RACING_ACTION_IDS,
  createBoatState,
  cloneBoatState,
  stepBoat,
  getSpeed,
  wrapYawDeg,
} = physicsMod;

/** 可复现的快速 PRNG（Mulberry32） */
function createRng(seed = 20261219) {
  let a = seed >>> 0;
  return function next() {
    a |= 0;
    a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** 预设参数 */
const PRESETS = {
  robust: {
    label: '稳健挂机',
    safetyMargin: 0.25,
    concreteRule: 'free',
    dynamicMode: 'up',
    wallPenalty: 140,
    slimePenalty: 18,
    marginWeight: 20,
    iterations: 160,
    perturbTrials: 60,
    maxTicks: 2200,
    noveltyWeight: 0.45,
  },
  extreme: {
    label: '极限冲榜',
    safetyMargin: 0.08,
    concreteRule: 'free',
    dynamicMode: 'up',
    wallPenalty: 85,
    slimePenalty: 10,
    marginWeight: 5,
    iterations: 220,
    perturbTrials: 60,
    maxTicks: 2200,
    noveltyWeight: 0.65,
  },
};

/** 限制数值范围 */
function clamp(v, lo, hi) {
  return v < lo ? lo : (v > hi ? hi : v);
}

/** 高斯近似随机（Box-Muller 简易版） */
function randn(rng) {
  return (rng() + rng() + rng() + rng() - 2.0) * 1.15;
}

/** 计算基因组之间欧氏距离（衡量“新跑法的新颖程度”） */
function genomeDistance(a, b) {
  let sum = 0;
  const n = a.offsets.length;
  for (let i = 0; i < n; i++) {
    const doff = (a.offsets[i] - b.offsets[i]) / 3.0;
    const dcap = (a.caps[i] - b.caps[i]) / 0.8;
    sum += doff * doff + dcap * dcap;
  }
  return Math.sqrt(sum / Math.max(1, n));
}

/**
 * 将赛车线基因组（28 个检查点的法线偏移 + 目标速度）插值为平滑密集的 2D 航路点与目标速度表
 */
function buildRacingLineFromGenome(track, genome) {
  const cps = track.checkpoints;
  const m = cps.length;
  const ctrl = [];
  for (let i = 0; i < m; i++) {
    const cp = cps[i];
    const off = genome.offsets[i] || 0;
    ctrl.push({
      x: cp.x + cp.nx * off,
      z: cp.z + cp.nz * off,
      cap: genome.caps[i] || 2.0,
    });
  }

  // 每段插值 6 个点（共约 168 点），并对控制点做轻度 Catmull/二次平滑，自然拉出顺滑切弯曲线
  const dense = [];
  const sub = 6;
  for (let i = 0; i < m; i++) {
    const p0 = ctrl[(i - 1 + m) % m];
    const p1 = ctrl[i];
    const p2 = ctrl[(i + 1) % m];
    const p3 = ctrl[(i + 2) % m];
    for (let k = 0; k < sub; k++) {
      const t = k / sub;
      const t2 = t * t;
      const t3 = t2 * t;
      // Catmull-Rom 闭环样条插值
      const x = 0.5 * (
        (2 * p1.x) +
        (-p0.x + p2.x) * t +
        (2 * p0.x - 5 * p1.x + 4 * p2.x - p3.x) * t2 +
        (-p0.x + 3 * p1.x - 3 * p2.x + p3.x) * t3
      );
      const z = 0.5 * (
        (2 * p1.z) +
        (-p0.z + p2.z) * t +
        (2 * p0.z - 5 * p1.z + 4 * p2.z - p3.z) * t2 +
        (-p0.z + 3 * p1.z - 3 * p2.z + p3.z) * t3
      );
      const cap = p1.cap * (1 - t) + p2.cap * t;
      dense.push({ x, z, cap });
    }
  }

  // 预计算累计弧长
  const sArr = new Float64Array(dense.length);
  let acc = 0;
  for (let i = 0; i < dense.length; i++) {
    sArr[i] = acc;
    const nxt = dense[(i + 1) % dense.length];
    acc += Math.hypot(nxt.x - dense[i].x, nxt.z - dense[i].z);
  }
  return { points: dense, sArr, totalLen: acc };
}

/**
 * 超轻量快速评估：沿指定 Racing Line 用 1 层前瞻漂移控制器跑完整圈（比旧版快 10~20 倍！）
 */
function rolloutRacingLine(track, line, genome, cfg = {}, recordTrajectory = false) {
  const maxTicks = cfg.maxTicks || 2200;
  const safetyMargin = cfg.safetyMargin !== undefined ? cfg.safetyMargin : 0.2;
  const concreteRule = cfg.concreteRule || 'free';
  const wallPenalty = cfg.wallPenalty !== undefined ? cfg.wallPenalty : 110;
  const slimePenalty = cfg.slimePenalty !== undefined ? cfg.slimePenalty : 14;
  const marginWeight = cfg.marginWeight !== undefined ? cfg.marginWeight : 14;
  const dynamicMode = cfg.dynamicMode || 'up';
  const simOpts = { gateOpen: true, dynamicMode };

  const pts = line.points;
  const nPts = pts.length;
  const cps = track.checkpoints;
  const s = createBoatState(track.spawn.x, track.spawn.z, track.spawn.yawDeg);

  // 全局参数基因：前瞻距离系数、航向对齐权重、混凝土敏感度
  const lookMul = genome.lookMul || 3.0;
  const yawW = genome.yawW || 1.2;
  const concW = concreteRule === 'forbid' ? 85 : (concreteRule === 'soft' ? 12 : (genome.concW !== undefined ? genome.concW : 4.2));
  // 黄金两段宏动作（10 组 × 14 tick）：保留纯左/右甩尾 [4,4]/[5,5] 过发卡弯，同时保持 ~6 轮/秒高速迭代！
  const macroPairs = [
    [1, 1], [1, 2], [1, 3],
    [2, 2], [2, 3],
    [3, 3], [3, 2],
    [0, 1], [4, 4], [5, 5],
  ];
  const split = 5;
  const horizon = 14;

  let hint = 0;
  let nextCp = 1;
  let passedCps = 0;
  let maxProgress = 0;
  let collisions = 0;
  let concreteTicks = 0;
  let slimeTicks = 0;
  let marginViolation = 0;
  let finished = false;
  let finishTick = maxTicks;
  const actions = [];
  const trajectory = recordTrajectory ? [] : null;
  // 4 段计时（S1/S2/S3/S4）
  const sectorTargets = [7, 14, 21, cps.length - 1];
  const sectorTicks = [null, null, null, null];

  for (let t = 0; t < maxTicks; t++) {
    // 局部窗口匹配当前 racing line 索引
    let bestIdx = hint;
    let bestD2 = Infinity;
    for (let off = -12; off <= 20; off++) {
      const idx = ((hint + off) % nPts + nPts) % nPts;
      const dx = s.x - pts[idx].x;
      const dz = s.z - pts[idx].z;
      const d2 = dx * dx + dz * dz;
      if (d2 < bestD2) {
        bestD2 = d2;
        bestIdx = idx;
      }
    }
    hint = bestIdx;
    const curS = line.sArr[hint];
    if (curS > maxProgress) maxProgress = curS;

    const curSpd = getSpeed(s);
    const isOffIce = s.onConcrete || s.onSlime;
    const lookSteps = isOffIce ? 3 : Math.max(3, Math.min(12, Math.round(3 + curSpd * lookMul)));
    const tgtIdx = (hint + lookSteps) % nPts;
    const tx = pts[tgtIdx].x;
    const tz = pts[tgtIdx].z;
    const nextIdx = (tgtIdx + 2) % nPts;
    const segTx = pts[nextIdx].x - tx;
    const segTz = pts[nextIdx].z - tz;
    const segLen = Math.hypot(segTx, segTz) || 1;
    const tanX = segTx / segLen;
    const tanZ = segTz / segLen;
    const localCap = pts[tgtIdx].cap;

    // 黄金 12 组两段前瞻（覆盖加速、早入弯飘移、纯左/右甩尾、出弯拉直）
    let bestAct = 1;
    let bestCost = Infinity;
    for (let i = 0; i < macroPairs.length; i++) {
      const a1 = macroPairs[i][0];
      const a2 = macroPairs[i][1];
      const sim = cloneBoatState(s);
      let wall = 0, conc = 0, slime = 0, minClr = 2.0;
      for (let k = 0; k < horizon; k++) {
        stepBoat(track, sim, k < split ? a1 : a2, simOpts);
        if (sim.collided) wall++;
        if (sim.onConcrete) conc++;
        if (sim.onSlime) slime++;
        if (k === horizon - 1) {
          const c = track.minClearance(sim.x, sim.z, BOAT_HALF_W, sim.tick, simOpts);
          if (c < minClr) minClr = c;
        }
      }
      // 推进量：沿当前 racing line 局部向前走得越多越好（防止只盯着远点横穿冲进混凝土！）
      let simBestIdx = hint;
      let simBestD2 = Infinity;
      for (let off = -6; off <= 16; off++) {
        const idx = ((hint + off) % nPts + nPts) % nPts;
        const dx = sim.x - pts[idx].x;
        const dz = sim.z - pts[idx].z;
        const d2 = dx * dx + dz * dz;
        if (d2 < simBestD2) { simBestD2 = d2; simBestIdx = idx; }
      }
      let prog = line.sArr[simBestIdx] - curS;
      if (prog < -line.totalLen * 0.5) prog += line.totalLen;
      if (prog > line.totalLen * 0.5) prog -= line.totalLen;
      const clDist = Math.sqrt(simBestD2);

      const dTgt = Math.hypot(sim.x - tx, sim.z - tz);
      const simSpd = getSpeed(sim);
      const velProj = sim.vx * tanX + sim.vz * tanZ;
      const wantYaw = Math.atan2(-(tx - sim.x), tz - sim.z) * (180 / Math.PI);
      const yawDiff = Math.abs(wrapYawDeg(wantYaw - sim.yaw));
      const overCap = simSpd > localCap ? (simSpd - localCap) * (simSpd - localCap) * 10 : 0;

      let cost = -prog * 2.6 - velProj * 4.8 + dTgt * 0.32 + clDist * (isOffIce ? 3.8 : 0.7) + (yawDiff / 45.0) * yawW + overCap;
      if (simSpd < 0.08) cost += 28;
      if (wall > 0) cost += wall * 145;
      if (slime > 0) cost += slime * 22;
      if (minClr < safetyMargin) {
        const g = safetyMargin - Math.max(0, minClr);
        cost += g * g * 140 + g * 18;
      }
      cost += conc * concW;

      if (cost < bestCost) {
        bestCost = cost;
        bestAct = a1;
      }
    }

    const prevX = s.x;
    const prevZ = s.z;
    stepBoat(track, s, bestAct, simOpts);
    actions.push(bestAct);

    if (s.collided) collisions++;
    if (s.onConcrete) concreteTicks++;
    if (s.onSlime) slimeTicks++;
    if (safetyMargin > 0) {
      const clr = track.minClearance(s.x, s.z, BOAT_HALF_W, t, simOpts);
      if (clr < safetyMargin) marginViolation += (safetyMargin - Math.max(0, clr));
    }

    if (recordTrajectory) {
      trajectory.push({
        t,
        x: round3(s.x),
        z: round3(s.z),
        vx: round4(s.vx),
        vz: round4(s.vz),
        yaw: round2(s.yaw),
        dr: round3(s.deltaRotation),
        a: bestAct,
        spd: round3(getSpeed(s)),
        col: s.collided ? 1 : 0,
        conc: s.onConcrete ? 1 : 0,
        slime: s.onSlime ? 1 : 0,
      });
    }

    if (nextCp < cps.length) {
      const cp = cps[nextCp];
      if (Math.hypot(s.x - cp.x, s.z - cp.z) <= (cp.radius || 12.0)) {
        passedCps++;
        for (let si = 0; si < 4; si++) {
          if (sectorTicks[si] === null && nextCp >= sectorTargets[si]) {
            sectorTicks[si] = t + 1;
          }
        }
        nextCp++;
      }
    }
    if (passedCps >= Math.floor((cps.length - 1) * 0.85) && t > 180) {
      if (track.didCrossStartLine(prevX, prevZ, s.x, s.z)) {
        finished = true;
        finishTick = t + 1;
        sectorTicks[3] = finishTick;
        break;
      }
    }
  }

  let concretePen = 0;
  if (concreteRule === 'forbid') concretePen = concreteTicks * 60.0;
  else if (concreteRule === 'soft') concretePen = concreteTicks * 1.2;

  const extraPenalty =
    collisions * wallPenalty +
    slimeTicks * slimePenalty +
    marginViolation * marginWeight +
    concretePen;

  const score = finished
    ? (finishTick + extraPenalty)
    : (100000 + Math.max(0, line.totalLen - maxProgress) * 12.0 + extraPenalty - passedCps * 120);

  return {
    finished,
    finishTick,
    lapTimeSec: finishTick / 20.0,
    passedCps,
    totalCps: cps.length - 1,
    maxProgress,
    collisions,
    concreteTicks,
    slimeTicks,
    marginViolation,
    score,
    actions,
    trajectory,
    sectorTicks,
  };
}

/**
 * 兼容旧接口：直接评估一段动作序列
 */
function simulateRun(track, actions, cfg = {}, perturbs = null) {
  const maxTicks = cfg.maxTicks || 2200;
  const safetyMargin = cfg.safetyMargin !== undefined ? cfg.safetyMargin : 0.2;
  const concreteRule = cfg.concreteRule || 'free';
  const wallPenalty = cfg.wallPenalty !== undefined ? cfg.wallPenalty : 120;
  const slimePenalty = cfg.slimePenalty !== undefined ? cfg.slimePenalty : 14;
  const marginWeight = cfg.marginWeight !== undefined ? cfg.marginWeight : 14;
  const dynamicMode = (perturbs && perturbs.dynamicMode) || cfg.dynamicMode || 'up';
  const recordTrajectory = !!cfg.recordTrajectory;

  const s = createBoatState(
    track.spawn.x + (perturbs ? (perturbs.dx || 0) : 0),
    track.spawn.z + (perturbs ? (perturbs.dz || 0) : 0),
    track.spawn.yawDeg + (perturbs ? (perturbs.dyaw || 0) : 0)
  );
  const cps = track.checkpoints;
  let nextCp = 1, passedCps = 0, centerHint = 0, maxProgress = 0;
  let collisions = 0, concreteTicks = 0, slimeTicks = 0, marginViolation = 0;
  let finished = false, finishTick = maxTicks;
  const trajectory = recordTrajectory ? [] : null;
  const simOpts = { gateOpen: true, dynamicMode };
  const limit = Math.min(maxTicks, actions.length);

  for (let t = 0; t < limit; t++) {
    const prevX = s.x, prevZ = s.z;
    const act = actions[t] !== undefined ? actions[t] : 1;
    stepBoat(track, s, act, simOpts);
    if (s.collided) collisions++;
    if (s.onConcrete) concreteTicks++;
    if (s.onSlime) slimeTicks++;
    if (safetyMargin > 0) {
      const clr = track.minClearance(s.x, s.z, BOAT_HALF_W, t, simOpts);
      if (clr < safetyMargin) marginViolation += (safetyMargin - Math.max(0, clr));
    }
    if (recordTrajectory) {
      trajectory.push({
        t, x: round3(s.x), z: round3(s.z), vx: round4(s.vx), vz: round4(s.vz),
        yaw: round2(s.yaw), dr: round3(s.deltaRotation), a: act,
        spd: round3(getSpeed(s)), col: s.collided ? 1 : 0, conc: s.onConcrete ? 1 : 0, slime: s.onSlime ? 1 : 0,
      });
    }
    const nc = track.nearestCenterlineIndex(s.x, s.z, centerHint, 28);
    centerHint = nc.index;
    if (nc.s > maxProgress) maxProgress = nc.s;
    if (nextCp < cps.length && Math.hypot(s.x - cps[nextCp].x, s.z - cps[nextCp].z) <= (cps[nextCp].radius || 12.0)) {
      passedCps++; nextCp++;
    }
    if (passedCps >= Math.floor((cps.length - 1) * 0.85) && t > 180 && track.didCrossStartLine(prevX, prevZ, s.x, s.z)) {
      finished = true; finishTick = t + 1; break;
    }
  }
  const concretePen = concreteRule === 'forbid' ? concreteTicks * 60 : (concreteRule === 'soft' ? concreteTicks * 1.2 : 0);
  const extra = collisions * wallPenalty + slimeTicks * slimePenalty + marginViolation * marginWeight + concretePen;
  const score = finished ? (finishTick + extra) : (100000 + Math.max(0, track.totalLength - maxProgress) * 12 + extra - passedCps * 120);
  return { finished, finishTick, lapTimeSec: finishTick / 20.0, passedCps, totalCps: cps.length - 1, maxProgress, collisions, concreteTicks, slimeTicks, marginViolation, score, trajectory };
}

/** 创建初始中线基因组（支持不同速度风格种子） */
function createSeedGenome(track, capVal = 1.6, concW = 4.2, lookMul = 2.9, yawW = 1.2, offsetScale = 0, rng = null) {
  const m = track.checkpoints.length;
  const offsets = new Array(m);
  const caps = new Array(m);
  for (let i = 0; i < m; i++) {
    offsets[i] = offsetScale > 0 && rng ? clamp(randn(rng) * offsetScale, -7.5, 7.5) : 0;
    caps[i] = clamp(capVal + (offsetScale > 0 && rng ? randn(rng) * 0.35 : 0), 0.7, 3.6);
  }
  // 起点前后锁死小偏移，确保从发车格直线冲出
  offsets[0] = 0;
  return { offsets, caps, lookMul, yawW, concW };
}

/** 变异一个赛车线基因组（支持“局部切弯”、“弯道大跳跃探索”、“双亲交叉”三种算子！） */
function mutateGenome(parentA, parentB, rng, progress, concreteRule) {
  const m = parentA.offsets.length;
  const offsets = new Array(m);
  const caps = new Array(m);
  const doCross = !!parentB && rng() < 0.45;
  const cut = Math.floor(rng() * m);

  for (let i = 0; i < m; i++) {
    const src = doCross && i >= cut ? parentB : parentA;
    offsets[i] = src.offsets[i];
    caps[i] = src.caps[i];
  }

  // 温度随进度衰减：前期大幅探索新跑法，后期精细打磨切线
  const temp = 1.0 - 0.65 * progress;
  const mutRoll = rng();

  if (mutRoll < 0.42) {
    // 算子 A：连续弯段整体向内/向外平移（真正制造“外→内→外”新赛车线！）
    const center = 1 + Math.floor(rng() * Math.max(1, m - 2));
    const span = 1 + Math.floor(rng() * 3);
    const deltaOff = randn(rng) * (4.2 * temp + 0.8);
    const deltaCap = randn(rng) * (0.75 * temp + 0.15);
    for (let k = -span; k <= span; k++) {
      const idx = ((center + k) % m + m) % m;
      if (idx === 0) continue;
      const w = 1 - Math.abs(k) / (span + 1);
      offsets[idx] = clamp(offsets[idx] + deltaOff * w, -9.5, 9.5);
      caps[idx] = clamp(caps[idx] + deltaCap * w, 0.75, 3.6);
    }
  } else if (mutRoll < 0.76) {
    // 算子 B：单点激进提速 + 随机小幅切线（专治某个弯莫名减速）
    const cnt = 2 + Math.floor(rng() * 4);
    for (let e = 0; e < cnt; e++) {
      const idx = 1 + Math.floor(rng() * (m - 1));
      offsets[idx] = clamp(offsets[idx] + randn(rng) * (3.2 * temp + 0.6), -9.5, 9.5);
      caps[idx] = clamp(caps[idx] + (rng() < 0.65 ? Math.abs(randn(rng)) * 0.65 : randn(rng) * 0.55), 0.75, 3.6);
    }
  } else {
    // 算子 C：大胆新跑法跃迁（随机抬高全圈速度上限 + 平滑随机偏移）
    const boost = 0.15 + rng() * 0.45 * temp;
    for (let i = 1; i < m; i++) {
      caps[i] = clamp(caps[i] + boost + randn(rng) * 0.18, 0.75, 3.6);
      if (rng() < 0.35) offsets[i] = clamp(offsets[i] + randn(rng) * 2.5 * temp, -9.5, 9.5);
    }
  }

  offsets[0] = 0;
  const maxConcW = concreteRule === 'forbid' ? 85 : (concreteRule === 'soft' ? 14 : 9.0);
  const minConcW = concreteRule === 'forbid' ? 85 : (concreteRule === 'soft' ? 6 : 0.4);
  return {
    offsets,
    caps,
    lookMul: clamp(parentA.lookMul + randn(rng) * 0.35 * temp, 1.8, 4.6),
    yawW: clamp(parentA.yawW + randn(rng) * 0.25 * temp, 0.25, 2.6),
    concW: clamp(parentA.concW + randn(rng) * 1.4 * temp, minConcW, maxConcW),
  };
}

/** 维护多样化精英池（保留最优 + 鼓励新颖走线入池！） */
function tryInsertArchive(archive, entry, maxSize = 10, minNoveltyDist = 0.55) {
  if (archive.length < maxSize) {
    archive.push(entry);
    archive.sort((a, b) => a.result.score - b.result.score);
    return { inserted: true, isNovel: true };
  }
  // 检查与池中现有成员的最小距离（新颖度）
  let minD = Infinity;
  for (let i = 0; i < archive.length; i++) {
    const d = genomeDistance(entry.genome, archive[i].genome);
    if (d < minD) minD = d;
  }
  const worst = archive[archive.length - 1];
  const strictlyBetter = entry.result.score < worst.result.score;
  // 新颖度奖励：只要新跑法与池子足够不同，且成绩相差不大，就允许替换池尾并保留多样性！
  const novelAccept = entry.result.finished && minD >= minNoveltyDist && entry.result.score < archive[0].result.score * 1.18;
  if (strictlyBetter || novelAccept) {
    archive[archive.length - 1] = entry;
    archive.sort((a, b) => a.result.score - b.result.score);
    return { inserted: true, isNovel: minD >= minNoveltyDist };
  }
  return { inserted: false, isNovel: false };
}

/** 根据赛道真实冰面半宽约束控制点偏移（防止瞎偏 9.5 格飞出赛道浪费算力！） */
function clampOffsetForCp(track, idx, val) {
  const hw = track && track.checkpointHalfWidths && track.checkpointHalfWidths[idx];
  if (hw) return clamp(val, Math.max(-7.5, hw.neg), Math.min(7.5, hw.pos));
  return clamp(val, -6.5, 6.5);
}

/**
 * 稳健局部微调算子（用户建议：在每个更好的跑法里面精修微调，不乱砸碎好骨架！）
 *   - 80% 概率：一次只动 1 个弯（或相邻 2 个控制点），步长随进度从粗到细收敛；
 *   - 20% 概率：小幅跨弯融合 / 温和探索，防局部死胡同。
 */
function mutatePolishGenome(track, parentA, parentB, rng, progress, concreteRule, focusCp = -1) {
  const m = parentA.offsets.length;
  const offsets = parentA.offsets.slice();
  const caps = parentA.caps.slice();
  // 步长阶梯：前期 ±1.6 格 / ±0.35 速 → 后期 ±0.25 格 / ±0.08 速
  const offStep = 1.6 * (1 - 0.82 * progress) + 0.12;
  const capStep = 0.38 * (1 - 0.78 * progress) + 0.05;

  const mode = rng();
  if (mode < 0.72) {
    // 单弯微调：只改 1 个检查点（及其相邻点一半权重），稳健不破坏其他已调好的弯！
    const idx = (focusCp >= 1 && focusCp < m) ? focusCp : (1 + Math.floor(rng() * (m - 1)));
    offsets[idx] = clampOffsetForCp(track, idx, offsets[idx] + randn(rng) * offStep);
    caps[idx] = clamp(caps[idx] + randn(rng) * capStep, 0.8, 3.6);
    if (rng() < 0.5 && idx + 1 < m) {
      offsets[idx + 1] = clampOffsetForCp(track, idx + 1, offsets[idx + 1] + randn(rng) * offStep * 0.45);
    }
    if (rng() < 0.4 && idx - 1 >= 1) {
      offsets[idx - 1] = clampOffsetForCp(track, idx - 1, offsets[idx - 1] + randn(rng) * offStep * 0.45);
    }
  } else if (mode < 0.90 && parentB) {
    // 温和单段交叉：仅替换一段 3~5 个检查点，保持其余骨架不变
    const start = 1 + Math.floor(rng() * Math.max(1, m - 5));
    const len = 2 + Math.floor(rng() * 4);
    for (let k = 0; k < len; k++) {
      const idx = (start + k) % m;
      if (idx === 0) continue;
      offsets[idx] = clampOffsetForCp(track, idx, parentB.offsets[idx]);
      caps[idx] = parentB.caps[idx];
    }
  } else {
    // 小幅速度微抬：温和尝试更快过弯，不乱改全局风格权重
    const idx = 1 + Math.floor(rng() * (m - 1));
    caps[idx] = clamp(caps[idx] + 0.12 + rng() * 0.25, 0.8, 3.6);
    offsets[idx] = clampOffsetForCp(track, idx, offsets[idx] + randn(rng) * offStep * 0.8);
  }

  offsets[0] = 0;
  const maxConcW = concreteRule === 'forbid' ? 85 : (concreteRule === 'soft' ? 14 : 8.5);
  const minConcW = concreteRule === 'forbid' ? 85 : (concreteRule === 'soft' ? 6 : 0.8);
  return {
    offsets,
    caps,
    lookMul: clamp(parentA.lookMul + randn(rng) * 0.08 * (1 - 0.6 * progress), 2.2, 4.2),
    yawW: clamp(parentA.yawW + randn(rng) * 0.06 * (1 - 0.6 * progress), 0.35, 2.2),
    concW: clamp(parentA.concW + randn(rng) * 0.25 * (1 - 0.6 * progress), minConcW, maxConcW),
  };
}

/**
 * 同步/异步统一核心：Racing Line v3 优化器
 */
function buildInitialSeeds(track, cfg, rng) {
  const cr = cfg.concreteRule || 'free';
  const cw = cr === 'forbid' ? 85 : (cr === 'soft' ? 12 : 4.2);
  return [
    { name: '稳健中线', genome: createSeedGenome(track, 1.45, cw, 3.0, 1.15, 0) },
    { name: '流畅飘移', genome: createSeedGenome(track, 1.85, cr === 'forbid' ? 85 : 3.2, 3.2, 0.90, 0) },
    { name: '高速直冲', genome: createSeedGenome(track, 2.25, cr === 'forbid' ? 85 : 2.2, 3.4, 0.72, 0) },
    { name: '温和微偏A', genome: createSeedGenome(track, 1.90, cr === 'forbid' ? 85 : 2.8, 3.2, 0.85, 1.4, rng) },
    { name: '温和微偏B', genome: createSeedGenome(track, 2.10, cr === 'forbid' ? 85 : 2.4, 3.3, 0.78, 1.8, rng) },
  ];
}

function optimizeTrack(track, userCfg = {}, onProgress = null, shouldStop = null) {
  const cfg = { ...PRESETS.robust, ...userCfg };
  const rng = createRng(cfg.seed || 20261219);
  const totalIters = Math.max(0, cfg.iterations || 160);
  const archive = [];
  const history = [];
  let baselineResult = null;
  let best = null;
  let novelAccepted = 0;
  let saAccepted = 0;
  const t0 = Date.now();

  const seeds = buildInitialSeeds(track, cfg, rng);
  for (let i = 0; i < seeds.length; i++) {
    const line = buildRacingLineFromGenome(track, seeds[i].genome);
    const res = rolloutRacingLine(track, line, seeds[i].genome, cfg, true);
    if (i === 0) baselineResult = res;
    const entry = { genome: seeds[i].genome, line, result: res };
    tryInsertArchive(archive, entry, 10, 0.5);
    const improved = !best || res.score < best.result.score;
    if (improved) {
      best = entry;
      history.push({ iter: 0, lapTimeSec: res.lapTimeSec, score: res.score, collisions: res.collisions, finished: res.finished, note: seeds[i].name });
    }
    if (typeof onProgress === 'function') {
      onProgress({
        iter: i + 1,
        total: totalIters,
        bestTick: best.result.finishTick,
        bestLapSec: best.result.lapTimeSec,
        bestScore: best.result.score,
        candLapSec: res.lapTimeSec,
        candFinished: res.finished,
        finished: best.result.finished,
        collisions: best.result.collisions,
        improved,
        phase: `种子:${seeds[i].name}`,
        speedPerSec: (i + 1) / Math.max(0.001, (Date.now() - t0) / 1000),
        archiveSize: archive.length,
        novelAccepted,
        saAccepted,
        baselineTrajectory: baselineResult.trajectory,
        candidateTrajectory: res.trajectory,
        trajectory: improved ? best.result.trajectory : null,
        sectorTicks: best.result.sectorTicks,
      });
    }
  }

  let current = best;
  for (let iter = 1; iter <= totalIters; iter++) {
    if (typeof shouldStop === 'function' && shouldStop()) break;
    const progress = iter / Math.max(1, totalIters);
    // 多样性抽样：60% 从精英池随机挑双亲（鼓励跨流派交叉），40% 从当前模拟退火游走点出发
    const pA = rng() < 0.6 ? archive[Math.floor(rng() * archive.length)].genome : current.genome;
    const pB = archive.length > 1 ? archive[Math.floor(rng() * archive.length)].genome : null;
    const g = mutateGenome(pA, pB, rng, progress, cfg.concreteRule || 'free');
    const line = buildRacingLineFromGenome(track, g);
    const res = rolloutRacingLine(track, line, g, cfg, false);
    const entry = { genome: g, line, result: res };

    const archRes = tryInsertArchive(archive, entry, 10, 0.5);
    if (archRes.inserted && archRes.isNovel) novelAccepted++;

    const improved = res.score < best.result.score;
    const delta = res.score - current.result.score;
    const saTemp = Math.max(2.0, 120.0 * (1.0 - progress));
    if (delta < 0) {
      current = entry;
    } else if (res.finished && rng() < Math.exp(-delta / saTemp)) {
      current = entry;
      saAccepted++;
    }

    if (improved) {
      const fullBest = rolloutRacingLine(track, line, g, cfg, true);
      best = { genome: g, line, result: fullBest };
      history.push({ iter, lapTimeSec: fullBest.lapTimeSec, score: fullBest.score, collisions: fullBest.collisions, finished: fullBest.finished });
    }

    if (typeof onProgress === 'function' && (improved || iter % 4 === 0 || iter === totalIters)) {
      onProgress({
        iter,
        total: totalIters,
        bestTick: best.result.finishTick,
        bestLapSec: best.result.lapTimeSec,
        bestScore: best.result.score,
        candLapSec: res.lapTimeSec,
        candFinished: res.finished,
        finished: best.result.finished,
        collisions: best.result.collisions,
        improved,
        phase: improved ? '破纪录！' : 'RacingLine进化',
        speedPerSec: iter / Math.max(0.001, (Date.now() - t0) / 1000),
        archiveSize: archive.length,
        novelAccepted,
        saAccepted,
        trajectory: improved ? best.result.trajectory : null,
        sectorTicks: best.result.sectorTicks,
      });
    }
  }

  return {
    cfg,
    actions: best.result.actions,
    result: best.result,
    baselineResult,
    history,
    bestGenome: best.genome,
    stats: { archiveSize: archive.length, novelAccepted, saAccepted },
  };
}

/**
 * 异步时间片优化器（浏览器专用：每帧跑满 14ms 自动让出主线程刷新 Canvas 与图表！）
 */
async function optimizeTrackAsync(track, userCfg = {}, onProgress = null, shouldStop = null) {
  const yieldFrame = () => new Promise((resolve) => {
    if (typeof requestAnimationFrame === 'function') requestAnimationFrame(() => resolve());
    else setTimeout(resolve, 0);
  });

  const cfg = { ...PRESETS.robust, ...userCfg };
  const rng = createRng(cfg.seed || 20261219);
  const totalIters = Math.max(0, cfg.iterations || 160);
  const archive = [];
  const history = [];
  let baselineResult = null;
  let best = null;
  let novelAccepted = 0;
  let saAccepted = 0;
  const t0 = performance.now();

  const seeds = buildInitialSeeds(track, cfg, rng);
  for (let i = 0; i < seeds.length; i++) {
    if (typeof shouldStop === 'function' && shouldStop()) break;
    const line = buildRacingLineFromGenome(track, seeds[i].genome);
    const res = rolloutRacingLine(track, line, seeds[i].genome, cfg, true);
    if (i === 0) baselineResult = res;
    const entry = { genome: seeds[i].genome, line, result: res };
    tryInsertArchive(archive, entry, 10, 0.5);
    const improved = !best || res.score < best.result.score;
    if (improved) {
      best = entry;
      history.push({ iter: 0, lapTimeSec: res.lapTimeSec, score: res.score, collisions: res.collisions, finished: res.finished, note: seeds[i].name });
    }
    if (typeof onProgress === 'function') {
      onProgress({
        iter: 0,
        total: totalIters,
        bestTick: best.result.finishTick,
        bestLapSec: best.result.lapTimeSec,
        bestScore: best.result.score,
        candLapSec: res.lapTimeSec,
        candFinished: res.finished,
        finished: best.result.finished,
        collisions: best.result.collisions,
        improved,
        phase: `种子竞选 ${i + 1}/${seeds.length}: ${seeds[i].name}`,
        speedPerSec: (i + 1) / Math.max(0.001, (performance.now() - t0) / 1000),
        archiveSize: archive.length,
        novelAccepted,
        saAccepted,
        baselineTrajectory: baselineResult.trajectory,
        candidateTrajectory: res.trajectory,
        trajectory: improved ? best.result.trajectory : null,
        sectorTicks: best.result.sectorTicks,
      });
    }
    await yieldFrame();
  }

  let current = best;
  let frameStart = performance.now();
  for (let iter = 1; iter <= totalIters; iter++) {
    if (typeof shouldStop === 'function' && shouldStop()) break;
    const progress = iter / Math.max(1, totalIters);
    const pA = rng() < 0.6 ? archive[Math.floor(rng() * archive.length)].genome : current.genome;
    const pB = archive.length > 1 ? archive[Math.floor(rng() * archive.length)].genome : null;
    const g = mutateGenome(pA, pB, rng, progress, cfg.concreteRule || 'free');
    const line = buildRacingLineFromGenome(track, g);
    const needCandTraj = (performance.now() - frameStart) > 10 || iter === 1 || iter === totalIters;
    const res = rolloutRacingLine(track, line, g, cfg, needCandTraj);
    const entry = { genome: g, line, result: res };

    const archRes = tryInsertArchive(archive, entry, 10, 0.5);
    if (archRes.inserted && archRes.isNovel) novelAccepted++;

    const improved = res.score < best.result.score;
    const delta = res.score - current.result.score;
    const saTemp = Math.max(2.0, 120.0 * (1.0 - progress));
    if (delta < 0) current = entry;
    else if (res.finished && rng() < Math.exp(-delta / saTemp)) { current = entry; saAccepted++; }

    if (improved) {
      const fullBest = res.trajectory ? res : rolloutRacingLine(track, line, g, cfg, true);
      best = { genome: g, line, result: fullBest };
      history.push({ iter, lapTimeSec: fullBest.lapTimeSec, score: fullBest.score, collisions: fullBest.collisions, finished: fullBest.finished });
    }

    if (improved || needCandTraj || iter === totalIters) {
      if (typeof onProgress === 'function') {
        onProgress({
          iter,
          total: totalIters,
          bestTick: best.result.finishTick,
          bestLapSec: best.result.lapTimeSec,
          bestScore: best.result.score,
          candLapSec: res.lapTimeSec,
          candFinished: res.finished,
          finished: best.result.finished,
          collisions: best.result.collisions,
          improved,
          phase: improved ? '破纪录！' : 'RacingLine进化',
          speedPerSec: iter / Math.max(0.001, (performance.now() - t0) / 1000),
          archiveSize: archive.length,
          novelAccepted,
          saAccepted,
          candidateTrajectory: res.trajectory || null,
          trajectory: improved ? best.result.trajectory : null,
          sectorTicks: best.result.sectorTicks,
        });
      }
      await yieldFrame();
      frameStart = performance.now();
    }
  }

  return {
    cfg,
    actions: best.result.actions,
    result: best.result,
    baselineResult: baselineResult || best.result,
    history,
    bestGenome: best.genome,
    stats: { archiveSize: archive.length, novelAccepted, saAccepted },
  };
}

/** 兼容旧调用 */
function buildBaselineRun(track, cfg = {}) {
  const rng = createRng(cfg.seed || 20261219);
  const g = createSeedGenome(track, 1.5, 4.2, 3.0, 1.1, 0, rng);
  const line = buildRacingLineFromGenome(track, g);
  const result = rolloutRacingLine(track, line, g, cfg, true);
  return { actions: result.actions, result };
}

/**
 * 阶段 3：对方案执行 N 次随机微扰鲁棒性压测（对比开环 vs MPC 闭环）
 */
function runRobustnessTest(track, plan, trials = 100, opts = {}) {
  const rng = createRng(opts.seed || 99887766);
  const useMpc = opts.useMpc !== false;
  const mpcMod = useMpc
    ? ((typeof require === 'function') ? require('./mpc_controller') : root.IceboatMPC)
    : null;
  const dynamicMode = opts.dynamicMode || (plan.meta && plan.meta.dynamicMode) || 'random';
  const posJitter = opts.posJitter !== undefined ? opts.posJitter : 0.05;
  const yawJitter = opts.yawJitter !== undefined ? opts.yawJitter : 1.5;
  const dropProb = opts.dropProb !== undefined ? opts.dropProb : 0.015;
  const lagProb = opts.lagProb !== undefined ? opts.lagProb : 0.25;

  const actions = plan.trajectory.map((p) => p.a);
  const lapTicks = [];
  let finishedCount = 0;
  let totalCollisions = 0;
  let mpcTicks = 0;
  let nominalTicks = 0;

  const maxTicks = Math.max(actions.length + 550, 1400);
  const mpcCfg = {
    safetyMargin: (plan.meta && plan.meta.safetyMargin) || 0.18,
    concreteRule: (plan.meta && plan.meta.concreteRule) || 'free',
    horizon: 14,
  };

  for (let i = 0; i < trials; i++) {
    const dx0 = (rng() * 2 - 1) * posJitter;
    const dz0 = (rng() * 2 - 1) * posJitter;
    const dyaw0 = (rng() * 2 - 1) * yawJitter;
    const oldSeed = track.dynamicSeed;
    track.dynamicSeed = Math.floor(rng() * 1e9);

    const s = createBoatState(track.spawn.x + dx0, track.spawn.z + dz0, track.spawn.yawDeg + dyaw0);
    const simOpts = { gateOpen: true, dynamicMode };
    const cps = track.checkpoints;
    let nextCp = 1, passedCps = 0, hintIdx = 0, cols = 0, finished = false, fTick = maxTicks;
    const hasLag = rng() < lagProb;
    const lagTick = hasLag ? (80 + Math.floor(rng() * Math.max(50, actions.length - 120))) : -1;

    for (let t = 0; t < maxTicks; t++) {
      const prevX = s.x;
      const prevZ = s.z;
      let act;
      if (useMpc && mpcMod) {
        const dec = mpcMod.computeControlAction(track, s, plan, hintIdx, mpcCfg, simOpts);
        hintIdx = dec.refIdx;
        act = dec.actionId;
        if (dec.mode === 'nominal') nominalTicks++;
        else mpcTicks++;
      } else {
        act = actions[t] !== undefined ? actions[t] : 1;
      }

      if (rng() < dropProb) {
        act = t > 0 ? (actions[Math.min(t - 1, actions.length - 1)] || 0) : 0;
      }

      stepBoat(track, s, act, simOpts);
      if (t === lagTick) {
        s.x += (rng() * 2 - 1) * 0.18;
        s.z += (rng() * 2 - 1) * 0.18;
      }
      if (s.collided) cols++;

      if (nextCp < cps.length) {
        const cp = cps[nextCp];
        if (Math.hypot(s.x - cp.x, s.z - cp.z) <= (cp.radius || 12.0)) {
          passedCps++;
          nextCp++;
        }
      }
      if (passedCps >= Math.floor((cps.length - 1) * 0.85) && t > 180) {
        if (track.didCrossStartLine(prevX, prevZ, s.x, s.z)) {
          finished = true;
          fTick = t + 1;
          break;
        }
      }
    }

    track.dynamicSeed = oldSeed;
    totalCollisions += cols;
    if (finished) {
      finishedCount++;
      lapTicks.push(fTick);
    }
  }

  lapTicks.sort((a, b) => a - b);
  const avgTick = lapTicks.length ? lapTicks.reduce((a, b) => a + b, 0) / lapTicks.length : 0;

  return {
    trials,
    useMpc,
    dynamicMode,
    finishedCount,
    finishRate: finishedCount / trials,
    avgCollisions: totalCollisions / trials,
    bestLapSec: lapTicks.length ? lapTicks[0] / 20 : null,
    avgLapSec: lapTicks.length ? avgTick / 20 : null,
    worstLapSec: lapTicks.length ? lapTicks[lapTicks.length - 1] / 20 : null,
    mpcRatio: (mpcTicks + nominalTicks) > 0 ? mpcTicks / (mpcTicks + nominalTicks) : 0,
  };
}

/** 构建自包含 plan.json 方案包 */
function buildPlanPackage(track, optResult, metaOverrides = {}) {
  const res = optResult.result;
  const cfg = optResult.cfg || {};
  return {
    schemaVersion: 1,
    planType: 'vmtools-iceboat-plan',
    meta: {
      name: metaOverrides.name || `${track.name}-${cfg.concreteRule === 'forbid' ? '严格' : '自由'}-${res.lapTimeSec.toFixed(2)}s`,
      preset: metaOverrides.preset || (cfg.safetyMargin >= 0.2 ? 'robust' : 'extreme'),
      trackName: track.name,
      direction: track.direction,
      lapTicks: res.finishTick,
      lapTimeSec: round3(res.lapTimeSec),
      finished: res.finished,
      collisions: res.collisions,
      concreteTicks: res.concreteTicks,
      slimeTicks: res.slimeTicks,
      safetyMargin: cfg.safetyMargin !== undefined ? cfg.safetyMargin : 0.2,
      concreteRule: cfg.concreteRule || 'free',
      dynamicMode: cfg.dynamicMode || 'up',
      createdAt: new Date().toISOString(),
      robustness: metaOverrides.robustness || null,
      sectorTicks: res.sectorTicks || null,
      optimizerStats: optResult.stats || null,
      genome: optResult.bestGenome || null,
    },
    world: {
      offset: track.offset,
      boatY: track.boatY,
      worldBoatY: track.worldBoatY,
      spawnLocal: track.spawn,
      spawnWorld: {
        ...track.localToWorld(track.spawn.x, track.spawn.z, track.boatY),
        yawDeg: track.spawn.yawDeg,
      },
      startLine: track.startLine,
      startGate: track.startGate,
      dynamicBlocks: track.dynamicBlocks,
    },
    controlConfig: {
      posTolerance: 0.16,
      yawToleranceDeg: 3.5,
      speedTolerance: 0.18,
      horizon: 14,
      safetyMargin: cfg.safetyMargin !== undefined ? cfg.safetyMargin : 0.18,
      concreteRule: cfg.concreteRule || 'free',
      recoveryDist: 8.5,
      dynamicLookahead: 22,
    },
    checkpoints: track.checkpoints,
    trackSnapshot: {
      name: track.name,
      direction: track.direction,
      width: track.width,
      height: track.height,
      offset: track.offset,
      surfaceY: track.surfaceY,
      boatY: track.boatY,
      worldBoatY: track.worldBoatY,
      spawn: track.spawn,
      startLine: track.startLine,
      startGate: track.startGate,
      dynamicBlocks: track.dynamicBlocks,
      obstacles: track.obstacles,
      checkpoints: track.checkpoints,
      centerline: track.centerline,
      surface: track.raw.surface,
    },
    trajectory: res.trajectory || [],
  };
}

function round2(v) { return Math.round(v * 100) / 100; }
function round3(v) { return Math.round(v * 1000) / 1000; }
function round4(v) { return Math.round(v * 10000) / 10000; }

/**
 * Genome <-> 连续向量（供 Sep-CMA-ES 使用）
 */
function genomeToVector(track, genome, concreteRule = 'free') {
  const m = genome.offsets.length;
  const vec = [];
  for (let i = 1; i < m; i++) vec.push(clamp(genome.offsets[i], -9.5, 9.5));
  for (let i = 1; i < m; i++) vec.push(clamp(genome.caps[i], 0.75, 3.6));
  vec.push(clamp(genome.lookMul !== undefined ? genome.lookMul : 2.8, 1.4, 4.6));
  vec.push(clamp(genome.yawW !== undefined ? genome.yawW : 1.0, 0.15, 2.6));
  const minConcW = concreteRule === 'forbid' ? 85 : (concreteRule === 'soft' ? 6 : 0.3);
  const maxConcW = concreteRule === 'forbid' ? 85 : (concreteRule === 'soft' ? 14 : 9.0);
  vec.push(clamp(genome.concW !== undefined ? genome.concW : 4.2, minConcW, maxConcW));
  return vec;
}

function vectorToGenome(track, vec, concreteRule = 'free') {
  const m = track.checkpoints.length;
  const offsets = new Array(m);
  const caps = new Array(m);
  offsets[0] = 0;
  caps[0] = 1.85;
  let k = 0;
  for (let i = 1; i < m; i++) offsets[i] = clamp(vec[k++], -9.5, 9.5);
  for (let i = 1; i < m; i++) caps[i] = clamp(vec[k++], 0.75, 3.6);
  const lookMul = clamp(vec[k++], 1.4, 4.6);
  const yawW = clamp(vec[k++], 0.15, 2.6);
  const minConcW = concreteRule === 'forbid' ? 85 : (concreteRule === 'soft' ? 6 : 0.3);
  const maxConcW = concreteRule === 'forbid' ? 85 : (concreteRule === 'soft' ? 14 : 9.0);
  const concW = clamp(vec[k++], minConcW, maxConcW);
  return { offsets, caps, lookMul, yawW, concW };
}

/**
 * 构建各维度基准尺度（让 offsets / caps / 权重在 Sep-CMA-ES 中处于同一数量级）
 */
function buildGenomeScales(track) {
  const m = track.checkpoints.length;
  const s = [];
  for (let i = 1; i < m; i++) s.push(0.55);  // 横向偏移尺度（格）
  for (let i = 1; i < m; i++) s.push(0.22);  // 速度上限尺度（格/tick）
  s.push(0.12); // lookMul
  s.push(0.10); // yawW
  s.push(0.35); // concW
  return s;
}

/**
 * Sep-CMA-ES（可分离协方差矩阵自适应进化策略，Ros & Hansen 2008）
 * 相比纯随机高斯变异：自动沿变快的方向更新均值与各弯道方差，并自适应步长 sigma。
 */
function createSepCmaEs(initMean, scales, lambda, rng) {
  const n = initMean.length;
  const pop = Math.max(4, lambda || (4 + Math.floor(3 * Math.log(n))));
  const mu = Math.max(1, Math.floor(pop / 2));

  const weights = new Array(mu);
  let wSum = 0;
  for (let i = 0; i < mu; i++) {
    weights[i] = Math.log(mu + 0.5) - Math.log(i + 1);
    wSum += weights[i];
  }
  let wSqSum = 0;
  for (let i = 0; i < mu; i++) {
    weights[i] /= wSum;
    wSqSum += weights[i] * weights[i];
  }
  const muEff = 1 / wSqSum;

  const cc = (4 + muEff / n) / (n + 4 + 2 * muEff / n);
  const cs = (muEff + 2) / (n + muEff + 5);
  const c1 = 2 / ((n + 1.3) * (n + 1.3) + muEff);
  const cmu = Math.min(1 - c1, 2 * (muEff - 2 + 1 / muEff) / ((n + 2) * (n + 2) + muEff));
  const sepFactor = (n + 2) / 3;
  const c1Sep = Math.min(1, c1 * sepFactor);
  const cmuSep = Math.min(1 - c1Sep, cmu * sepFactor);
  const damps = 1 + 2 * Math.max(0, Math.sqrt((muEff - 1) / (n + 1)) - 1) + cs;
  const chiN = Math.sqrt(n) * (1 - 1 / (4 * n) + 1 / (21 * n * n));

  const mean = initMean.slice();
  const diagC = new Array(n).fill(1.0);
  const diagD = new Array(n).fill(1.0);
  const pc = new Array(n).fill(0.0);
  const ps = new Array(n).fill(0.0);
  let sigma = 0.65;
  let generation = 0;

  // Box-Muller 标准正态分布
  function stdNormal() {
    let u = 0, v = 0;
    while (u === 0) u = rng();
    while (v === 0) v = rng();
    return Math.sqrt(-2.0 * Math.log(u)) * Math.cos(2.0 * Math.PI * v);
  }

  function ask(count = pop) {
    const samples = [];
    for (let k = 0; k < count; k++) {
      const z = new Array(n);
      const y = new Array(n);
      const x = new Array(n);
      for (let i = 0; i < n; i++) {
        z[i] = stdNormal();
        y[i] = diagD[i] * z[i];
        x[i] = mean[i] + sigma * scales[i] * y[i];
      }
      samples.push({ x, y, z });
    }
    return samples;
  }

  function tell(evaluated) {
    if (!evaluated || evaluated.length < 2) return;
    generation++;
    evaluated.sort((a, b) => a.score - b.score);
    const useMu = Math.min(mu, evaluated.length);

    const oldMean = mean.slice();
    const yMean = new Array(n).fill(0);
    const zMean = new Array(n).fill(0);
    let wNorm = 0;
    for (let k = 0; k < useMu; k++) wNorm += weights[k];
    for (let k = 0; k < useMu; k++) {
      const wk = weights[k] / wNorm;
      const e = evaluated[k];
      for (let i = 0; i < n; i++) {
        yMean[i] += wk * e.y[i];
        zMean[i] += wk * e.z[i];
      }
    }
    for (let i = 0; i < n; i++) {
      mean[i] = oldMean[i] + sigma * scales[i] * yMean[i];
    }

    let psNorm2 = 0;
    const csCoeff = Math.sqrt(cs * (2 - cs) * muEff);
    for (let i = 0; i < n; i++) {
      ps[i] = (1 - cs) * ps[i] + csCoeff * zMean[i];
      psNorm2 += ps[i] * ps[i];
    }
    const psNorm = Math.sqrt(psNorm2);
    const hsig = (psNorm / Math.sqrt(1 - Math.pow(1 - cs, 2 * generation)) / chiN) < (1.4 + 2 / (n + 1)) ? 1 : 0;

    const ccCoeff = Math.sqrt(cc * (2 - cc) * muEff);
    for (let i = 0; i < n; i++) {
      pc[i] = (1 - cc) * pc[i] + hsig * ccCoeff * yMean[i];
      let rankMu = 0;
      for (let k = 0; k < useMu; k++) {
        const wk = weights[k] / wNorm;
        const yi = evaluated[k].y[i];
        rankMu += wk * yi * yi;
      }
      diagC[i] = clamp(
        (1 - c1Sep - cmuSep) * diagC[i] + c1Sep * (pc[i] * pc[i] + (1 - hsig) * cc * (2 - cc) * diagC[i]) + cmuSep * rankMu,
        0.04,
        16.0
      );
      diagD[i] = Math.sqrt(diagC[i]);
    }

    sigma = clamp(sigma * Math.exp((cs / damps) * (psNorm / chiN - 1)), 0.03, 2.2);
  }

  return {
    ask,
    tell,
    getSigma: () => sigma,
    getGeneration: () => generation,
    getMean: () => mean.slice(),
    setSigma: (s) => { sigma = clamp(s, 0.03, 2.2); },
  };
}

/**
 * 确定性回放一段动作序列，返回与 rolloutRacingLine 同构的结果（可选保存每 tick 状态快照）
 */
function replayActions(track, actions, cfg = {}, recordTrajectory = false, recordSnapshots = false) {
  const maxTicks = cfg.maxTicks || 2200;
  const safetyMargin = cfg.safetyMargin !== undefined ? cfg.safetyMargin : 0.2;
  const concreteRule = cfg.concreteRule || 'free';
  const wallPenalty = cfg.wallPenalty !== undefined ? cfg.wallPenalty : 110;
  const slimePenalty = cfg.slimePenalty !== undefined ? cfg.slimePenalty : 14;
  const marginWeight = cfg.marginWeight !== undefined ? cfg.marginWeight : 14;
  const dynamicMode = cfg.dynamicMode || 'up';
  const simOpts = { gateOpen: true, dynamicMode };
  const cps = track.checkpoints;
  const sectorTargets = [7, 14, 21, cps.length - 1];
  const sectorTicks = [null, null, null, null];

  const s = createBoatState(track.spawn.x, track.spawn.z, track.spawn.yawDeg);
  let nextCp = 1, passedCps = 0, centerHint = 0, maxProgress = 0;
  let collisions = 0, concreteTicks = 0, slimeTicks = 0, marginViolation = 0;
  let finished = false, finishTick = maxTicks;
  const trajectory = recordTrajectory ? [] : null;
  const snapshots = recordSnapshots ? [] : null;
  const usedActions = [];

  for (let t = 0; t < maxTicks; t++) {
    if (recordSnapshots) {
      snapshots.push({
        state: cloneBoatState(s),
        nextCp,
        passedCps,
        centerHint,
        maxProgress,
        collisions,
        concreteTicks,
        slimeTicks,
        marginViolation,
        sectorTicks: sectorTicks.slice(),
      });
    }
    const prevX = s.x, prevZ = s.z;
    const act = actions[t] !== undefined ? actions[t] : 1;
    stepBoat(track, s, act, simOpts);
    usedActions.push(act);

    if (s.collided) collisions++;
    if (s.onConcrete) concreteTicks++;
    if (s.onSlime) slimeTicks++;
    if (safetyMargin > 0) {
      const clr = track.minClearance(s.x, s.z, BOAT_HALF_W, t, simOpts);
      if (clr < safetyMargin) marginViolation += (safetyMargin - Math.max(0, clr));
    }

    if (recordTrajectory) {
      trajectory.push({
        t,
        x: round3(s.x),
        z: round3(s.z),
        vx: round4(s.vx),
        vz: round4(s.vz),
        yaw: round2(s.yaw),
        dr: round3(s.deltaRotation),
        a: act,
        spd: round3(getSpeed(s)),
        col: s.collided ? 1 : 0,
        conc: s.onConcrete ? 1 : 0,
        slime: s.onSlime ? 1 : 0,
      });
    }

    const nc = track.nearestCenterlineIndex(s.x, s.z, centerHint, 28);
    centerHint = nc.index;
    if (nc.s > maxProgress) maxProgress = nc.s;
    if (nextCp < cps.length && Math.hypot(s.x - cps[nextCp].x, s.z - cps[nextCp].z) <= (cps[nextCp].radius || 12.0)) {
      passedCps++;
      for (let si = 0; si < 4; si++) {
        if (sectorTicks[si] === null && nextCp >= sectorTargets[si]) {
          sectorTicks[si] = t + 1;
        }
      }
      nextCp++;
    }
    if (passedCps >= Math.floor((cps.length - 1) * 0.85) && t > 180 && track.didCrossStartLine(prevX, prevZ, s.x, s.z)) {
      finished = true;
      finishTick = t + 1;
      sectorTicks[3] = finishTick;
      break;
    }
  }

  let concretePen = 0;
  if (concreteRule === 'forbid') concretePen = concreteTicks * 60.0;
  else if (concreteRule === 'soft') concretePen = concreteTicks * 1.2;
  const extraPenalty =
    collisions * wallPenalty +
    slimeTicks * slimePenalty +
    marginViolation * marginWeight +
    concretePen;
  const score = finished
    ? (finishTick + extraPenalty)
    : (100000 + Math.max(0, track.totalLength - maxProgress) * 12.0 + extraPenalty - passedCps * 120);

  return {
    finished,
    finishTick,
    lapTimeSec: finishTick / 20.0,
    passedCps,
    totalCps: cps.length - 1,
    maxProgress,
    collisions,
    concreteTicks,
    slimeTicks,
    marginViolation,
    score,
    actions: usedActions,
    trajectory,
    sectorTicks,
    snapshots,
  };
}

/**
 * 从指定状态快照出发，仅回放 actions[startTick..] 到终点（高速分段精修核心）
 */
function simulateFromSnapshot(track, snap, startTick, fullActions, cfg = {}) {
  const maxTicks = cfg.maxTicks || 2200;
  const safetyMargin = cfg.safetyMargin !== undefined ? cfg.safetyMargin : 0.2;
  const concreteRule = cfg.concreteRule || 'free';
  const wallPenalty = cfg.wallPenalty !== undefined ? cfg.wallPenalty : 110;
  const slimePenalty = cfg.slimePenalty !== undefined ? cfg.slimePenalty : 14;
  const marginWeight = cfg.marginWeight !== undefined ? cfg.marginWeight : 14;
  const dynamicMode = cfg.dynamicMode || 'up';
  const simOpts = { gateOpen: true, dynamicMode };
  const cps = track.checkpoints;
  const sectorTargets = [7, 14, 21, cps.length - 1];
  const sectorTicks = snap.sectorTicks.slice();

  const s = cloneBoatState(snap.state);
  let nextCp = snap.nextCp;
  let passedCps = snap.passedCps;
  let centerHint = snap.centerHint;
  let maxProgress = snap.maxProgress;
  let collisions = snap.collisions;
  let concreteTicks = snap.concreteTicks;
  let slimeTicks = snap.slimeTicks;
  let marginViolation = snap.marginViolation;
  let finished = false;
  let finishTick = maxTicks;

  for (let t = startTick; t < maxTicks; t++) {
    const prevX = s.x, prevZ = s.z;
    const act = fullActions[t] !== undefined ? fullActions[t] : 1;
    stepBoat(track, s, act, simOpts);

    if (s.collided) collisions++;
    if (s.onConcrete) concreteTicks++;
    if (s.onSlime) slimeTicks++;
    if (safetyMargin > 0) {
      const clr = track.minClearance(s.x, s.z, BOAT_HALF_W, t, simOpts);
      if (clr < safetyMargin) marginViolation += (safetyMargin - Math.max(0, clr));
    }

    const nc = track.nearestCenterlineIndex(s.x, s.z, centerHint, 28);
    centerHint = nc.index;
    if (nc.s > maxProgress) maxProgress = nc.s;
    if (nextCp < cps.length && Math.hypot(s.x - cps[nextCp].x, s.z - cps[nextCp].z) <= (cps[nextCp].radius || 12.0)) {
      passedCps++;
      for (let si = 0; si < 4; si++) {
        if (sectorTicks[si] === null && nextCp >= sectorTargets[si]) {
          sectorTicks[si] = t + 1;
        }
      }
      nextCp++;
    }
    if (passedCps >= Math.floor((cps.length - 1) * 0.85) && t > 180 && track.didCrossStartLine(prevX, prevZ, s.x, s.z)) {
      finished = true;
      finishTick = t + 1;
      sectorTicks[3] = finishTick;
      break;
    }
  }

  let concretePen = 0;
  if (concreteRule === 'forbid') concretePen = concreteTicks * 60.0;
  else if (concreteRule === 'soft') concretePen = concreteTicks * 1.2;
  const extraPenalty =
    collisions * wallPenalty +
    slimeTicks * slimePenalty +
    marginViolation * marginWeight +
    concretePen;
  const score = finished
    ? (finishTick + extraPenalty)
    : (100000 + Math.max(0, track.totalLength - maxProgress) * 12.0 + extraPenalty - passedCps * 120);

  return {
    finished,
    finishTick,
    lapTimeSec: finishTick / 20.0,
    passedCps,
    totalCps: cps.length - 1,
    maxProgress,
    collisions,
    concreteTicks,
    slimeTicks,
    marginViolation,
    score,
    sectorTicks,
  };
}

/**
 * 局部窗口全动作精修（突破 macroPairs 天花板：开放全部 9 种离散动作 [0..8] + 切换时序平移 + 局部束搜索）
 * 返回严格优于 baseScore 的最优 { actions, result, method }；未改进返回 null。
 */
function optimizeActionWindow(track, baseActions, baseSnap, startTick, windowLen, cfg = {}, seed = 1, baseScore = Infinity, endAnchor = null) {
  const n = baseActions.length;
  const sTick = clamp(Math.floor(startTick), 0, Math.max(0, n - 2));
  const wLen = clamp(Math.floor(windowLen), 6, Math.min(80, n - sTick));
  const endTick = sTick + wLen;
  const rng = createRng(seed >>> 0);
  const fullActs = [0, 1, 2, 3, 4, 5, 6, 7, 8];
  const fastActs = [0, 1, 2, 3, 4, 5, 6];

  let bestScore = baseScore;
  let bestActions = null;
  let bestResult = null;
  let bestMethod = '';
  let evalCount = 0;

  function tryCandidate(candActions, method) {
    evalCount++;
    const res = simulateFromSnapshot(track, baseSnap, sTick, candActions, cfg);
    if (res.score < bestScore - 1e-6) {
      bestScore = res.score;
      bestActions = candActions;
      bestResult = res;
      bestMethod = method;
    }
  }

  // 1) 关键切换点时序平移（提前/延后 1~3 tick 转向或松 W）
  const transitions = [];
  for (let t = sTick + 1; t < endTick; t++) {
    if (baseActions[t] !== baseActions[t - 1]) transitions.push(t);
  }
  const pickedTrans = transitions.slice(0, 6);
  for (let i = 0; i < pickedTrans.length; i++) {
    const tr = pickedTrans[i];
    const prevA = baseActions[tr - 1];
    const nextA = baseActions[tr];
    for (const shift of [-3, -2, -1, 1, 2, 3]) {
      const nt = tr + shift;
      if (nt < sTick || nt >= endTick) continue;
      const cand = baseActions.slice();
      if (shift < 0) {
        for (let k = nt; k < tr; k++) cand[k] = nextA;
      } else {
        for (let k = tr; k < nt; k++) cand[k] = prevA;
      }
      tryCandidate(cand, 'shift');
    }
  }

  // 2) 短窗口压缩/删帧（尝试删除 1~2 tick，直接测试能不能更快过弯！）
  for (let step = 0; step < 2; step++) {
    const dropAt = sTick + Math.floor(rng() * wLen);
    const cand = baseActions.slice(0, dropAt).concat(baseActions.slice(dropAt + 1));
    cand.push(1);
    tryCandidate(cand, 'shorten');
  }

  // 窗口内局部单动作段替换 + 成对反打微调（含纯左/右甩尾、空滑控速、S 点刹）
  const curBase = bestActions || baseActions;
  for (let trial = 0; trial < 12; trial++) {
    const len = 1 + Math.floor(rng() * Math.min(5, wLen));
    const at = sTick + Math.floor(rng() * Math.max(1, wLen - len + 1));
    const act = (trial < 7 ? fastActs : fullActs)[Math.floor(rng() * (trial < 7 ? fastActs.length : fullActs.length))];
    if (len === 1 && curBase[at] === act) continue;
    const cand = curBase.slice();
    for (let k = 0; k < len; k++) cand[at + k] = act;
    // 一半概率加一个反打补偿 tick（中和净偏航漂移，避免 500 tick 后甩飞撞墙）
    if (trial % 2 === 1 && at + len + 1 < endTick && (act === 2 || act === 3 || act === 4 || act === 5)) {
      const opp = act === 2 ? 3 : (act === 3 ? 2 : (act === 4 ? 5 : 4));
      cand[at + len] = opp;
    }
    tryCandidate(cand, 'pulse');
  }

  // 4) 局部全动作 Beam Search（仅在有目标锚点时寻找“更快切到锚点”的新微操）
  if (endAnchor && wLen >= 10 && wLen <= 55) {
    const simOpts = { gateOpen: true, dynamicMode: cfg.dynamicMode || 'up' };
    const concreteRule = cfg.concreteRule || 'free';
    const safetyMargin = cfg.safetyMargin !== undefined ? cfg.safetyMargin : 0.2;
    const beamW = 8;
    const chunk = 3; // 每层扩展 3 tick（用 1 种动作持续 3 tick，覆盖细粒度切弯）
    const targetX = endAnchor.state.x;
    const targetZ = endAnchor.state.z;
    const targetSpd = getSpeed(endAnchor.state);
    const targetYaw = endAnchor.state.yaw;
    let beam = [{ state: cloneBoatState(baseSnap.state), seq: [], pen: 0 }];
    const steps = Math.max(2, Math.floor((wLen - 1) / chunk));
    const bridgeCandidates = [];

    for (let st = 0; st < steps; st++) {
      const nextBeam = [];
      const curBest = curBase[Math.min(n - 1, sTick + st * chunk)];
      const expandActs = [curBest, 0, 1, 2, 3, 4, 5, 6];
      const seen = new Set();
      for (let b = 0; b < beam.length; b++) {
        const node = beam[b];
        for (let ai = 0; ai < expandActs.length; ai++) {
          const act = expandActs[ai];
          if (seen.has(`${b}_${act}`)) continue;
          seen.add(`${b}_${act}`);
          const ns = cloneBoatState(node.state);
          let pen = node.pen;
          for (let c = 0; c < chunk; c++) {
            stepBoat(track, ns, act, simOpts);
            if (ns.collided) pen += 120;
            if (ns.onSlime) pen += 15;
            if (concreteRule === 'forbid' && ns.onConcrete) pen += 50;
            else if (concreteRule === 'soft' && ns.onConcrete) pen += 1.2;
            if (safetyMargin > 0) {
              const clr = track.minClearance(ns.x, ns.z, BOAT_HALF_W, ns.tick, simOpts);
              if (clr < safetyMargin) pen += (safetyMargin - Math.max(0, clr)) * 18;
            }
          }
          const dPos = Math.hypot(ns.x - targetX, ns.z - targetZ);
          const dYaw = Math.abs(wrapYawDeg(targetYaw - ns.yaw)) / 45;
          const dSpd = Math.abs(getSpeed(ns) - targetSpd);
          const ticksLeft = Math.max(0, wLen - (st + 1) * chunk);
          const h = dPos * 1.15 + dYaw * 1.2 + dSpd * 1.8 + pen - ticksLeft * 0.08;
          nextBeam.push({ state: ns, seq: node.seq.concat(Array(chunk).fill(act)), pen, h, dPos });
        }
      }
      nextBeam.sort((a, b) => a.h - b.h);
      beam = nextBeam.slice(0, beamW);
      if (st >= steps - 3 && beam[0] && beam[0].dPos < 4.5) {
        bridgeCandidates.push(beam[0]);
      }
    }

    const tops = bridgeCandidates.slice(0, 3).concat(beam.slice(0, 2));
    for (let i = 0; i < tops.length; i++) {
      const seq = tops[i].seq;
      if (!seq || !seq.length) continue;
      // 用新前缀替换 [sTick, endTick)，后面直接接原动作序列
      const cand = baseActions.slice(0, sTick).concat(seq).concat(baseActions.slice(endTick));
      // 补齐末尾避免越界
      while (cand.length < n) cand.push(1);
      tryCandidate(cand, 'beam');
      // 若 seq 更短，顺便测试不缩短对齐版
      if (seq.length < wLen) {
        const candPad = baseActions.slice();
        for (let k = 0; k < seq.length && sTick + k < n; k++) candPad[sTick + k] = seq[k];
        tryCandidate(candPad, 'beam_pad');
      }
    }
  }

  if (!bestActions) return null;
  return {
    actions: bestActions,
    result: bestResult,
    method: bestMethod,
    startTick: sTick,
    endTick,
    evalCount,
  };
}

/**
 * 构建全局测地剩余时间场（Dijkstra Time-to-Go Field）
 *   - 以终点线接近侧为 0，在起终点线铺设单向薄屏障防止反向绕近道；
 *   - 按真实方块滑度加权（蓝冰最快、浮冰次之、混凝土慢、黏液极慢、障碍不可穿）；
 *   - 同时预计算每个格子的最优推进方向向量（摆脱几何中心线偏见，天然指向切内角赛车线！）。
 */
function buildGeodesicCostField(track, concreteRule = 'free') {
  if (!track._geoFields) track._geoFields = {};
  if (track._geoFields[concreteRule]) return track._geoFields[concreteRule];

  const w = track.width;
  const h = track.height;
  const total = w * h;
  const INF = 1e9;
  const cost = new Float32Array(total);
  cost.fill(INF);
  const blocked = new Uint8Array(total);

  const surf = track.surfaceBytes;
  const cellRate = new Float32Array(total);
  for (let z = 0; z < h; z++) {
    const row = z * w;
    for (let x = 0; x < w; x++) {
      const idx = row + x;
      const code = surf[idx];
      if (code === 48 || code === 54) { // void / water
        blocked[idx] = 1;
        continue;
      }
      if (code === 50) cellRate[idx] = 1 / 2.25;      // blue_ice
      else if (code === 49 || code === 51) cellRate[idx] = 1 / 1.45; // packed_ice / ice
      else if (code === 52) cellRate[idx] = 1 / 0.35; // slime
      else if (code === 53) {                         // concrete
        if (concreteRule === 'forbid') cellRate[idx] = 1 / 0.14;
        else if (concreteRule === 'soft') cellRate[idx] = 1 / 0.28;
        else cellRate[idx] = 1 / 0.55;
      } else {
        cellRate[idx] = 1 / 0.8;
      }
    }
  }

  // 标记静态障碍格
  for (let i = 0; i < track.obstacles.length; i++) {
    const b = track.obstacles[i];
    const x0 = Math.max(0, Math.floor(b.minX + 0.05));
    const x1 = Math.min(w - 1, Math.floor(b.maxX - 0.05));
    const z0 = Math.max(0, Math.floor(b.minZ + 0.05));
    const z1 = Math.min(h - 1, Math.floor(b.maxZ - 0.05));
    for (let z = z0; z <= z1; z++) {
      const row = z * w;
      for (let x = x0; x <= x1; x++) blocked[row + x] = 1;
    }
  }

  // 仅在赛道走廊（距中心线 <= 14 格）内传播，既加速 5~10 倍又彻底杜绝绕过发车线后方泄漏！
  if (track.centerline && track.centerline.length > 0) {
    const corridor = new Uint8Array(total);
    const cl = track.centerline;
    const rad = 14;
    const rad2 = rad * rad;
    for (let i = 0; i < cl.length; i++) {
      const cx = Math.round(cl[i].x);
      const cz = Math.round(cl[i].z);
      const x0 = Math.max(0, cx - rad);
      const x1 = Math.min(w - 1, cx + rad);
      const z0 = Math.max(0, cz - rad);
      const z1 = Math.min(h - 1, cz + rad);
      for (let z = z0; z <= z1; z++) {
        const dz = z - cz;
        const dz2 = dz * dz;
        const row = z * w;
        for (let x = x0; x <= x1; x++) {
          const dx = x - cx;
          if (dx * dx + dz2 <= rad2) corridor[row + x] = 1;
        }
      }
    }
    for (let i = 0; i < total; i++) {
      if (!corridor[i]) blocked[i] = 1;
    }
  }

  // 在起终点线铺设全走廊单向薄屏障（厚 2 格杜绝斜向穿缝），并把终点接近侧作为源点 (cost = 0)
  const sl = track.startLine || { axis: 'x', value: 69, zMin: 26, zMax: 39, direction: -1 };
  const seeds = [];
  if (sl.axis === 'z') {
    const bz = Math.max(0, Math.min(h - 1, Math.floor(sl.value)));
    const xLo = Math.max(0, Math.floor((sl.xMin ?? 0) - 20));
    const xHi = Math.min(w - 1, Math.ceil((sl.xMax ?? w - 1) + 20));
    const dir = sl.direction || 1;
    const sz = Math.max(0, Math.min(h - 1, bz - dir * 2));
    for (let x = xLo; x <= xHi; x++) {
      blocked[bz * w + x] = 1;
      const bz2 = bz - dir;
      if (bz2 >= 0 && bz2 < h) blocked[bz2 * w + x] = 1;
      const si = sz * w + x;
      if (!blocked[si]) seeds.push(si);
    }
  } else {
    const bx = Math.max(0, Math.min(w - 1, Math.floor(sl.value)));
    const zLo = Math.max(0, Math.floor((sl.zMin ?? 0) - 20));
    const zHi = Math.min(h - 1, Math.ceil((sl.zMax ?? h - 1) + 20));
    const dir = sl.direction || -1;
    const sx = Math.max(0, Math.min(w - 1, bx - dir * 2));
    for (let z = zLo; z <= zHi; z++) {
      blocked[z * w + bx] = 1;
      const bx2 = bx - dir;
      if (bx2 >= 0 && bx2 < w) blocked[z * w + bx2] = 1;
      const si = z * w + sx;
      if (!blocked[si]) seeds.push(si);
    }
  }

  // 轻量二进制最小堆（zero object allocations + visited 剪枝）
  const visited = new Uint8Array(total);
  const heapCap = total * 4;
  const heapIdx = new Int32Array(heapCap);
  const heapVal = new Float32Array(heapCap);
  let heapSize = 0;
  function heapPush(idx, val) {
    if (heapSize >= heapCap) return;
    let i = heapSize++;
    heapIdx[i] = idx;
    heapVal[i] = val;
    while (i > 0) {
      const p = (i - 1) >> 1;
      if (heapVal[p] <= heapVal[i]) break;
      const ti = heapIdx[p], tv = heapVal[p];
      heapIdx[p] = heapIdx[i]; heapVal[p] = heapVal[i];
      heapIdx[i] = ti; heapVal[i] = tv;
      i = p;
    }
  }
  function heapPop() {
    const top = heapIdx[0];
    const topVal = heapVal[0];
    heapSize--;
    if (heapSize > 0) {
      heapIdx[0] = heapIdx[heapSize];
      heapVal[0] = heapVal[heapSize];
      let i = 0;
      while (true) {
        let l = (i << 1) + 1;
        let r = l + 1;
        let smallest = i;
        if (l < heapSize && heapVal[l] < heapVal[smallest]) smallest = l;
        if (r < heapSize && heapVal[r] < heapVal[smallest]) smallest = r;
        if (smallest === i) break;
        const ti = heapIdx[i], tv = heapVal[i];
        heapIdx[i] = heapIdx[smallest]; heapVal[i] = heapVal[smallest];
        heapIdx[smallest] = ti; heapVal[smallest] = tv;
        i = smallest;
      }
    }
    return [top, topVal];
  }

  for (let i = 0; i < seeds.length; i++) {
    const si = seeds[i];
    if (cost[si] > 0) {
      cost[si] = 0;
      heapPush(si, 0);
    }
  }

  const dirs = [
    [-1, 0, 1.0], [1, 0, 1.0], [0, -1, 1.0], [0, 1, 1.0],
    [-1, -1, 1.4142], [1, -1, 1.4142], [-1, 1, 1.4142], [1, 1, 1.4142],
  ];

  while (heapSize > 0) {
    const [cur, curC] = heapPop();
    if (visited[cur]) continue;
    visited[cur] = 1;
    if (curC > cost[cur] + 1e-4) continue;
    const cx = cur % w;
    const cz = (cur - cx) / w;
    const rCur = cellRate[cur];
    for (let d = 0; d < 8; d++) {
      const nx = cx + dirs[d][0];
      const nz = cz + dirs[d][1];
      if (nx < 0 || nz < 0 || nx >= w || nz >= h) continue;
      const ni = nz * w + nx;
      if (blocked[ni] || visited[ni]) continue;
      const stepCost = dirs[d][2] * 0.5 * (rCur + cellRate[ni]);
      const nc = curC + stepCost;
      if (nc < cost[ni]) {
        cost[ni] = nc;
        heapPush(ni, nc);
      }
    }
  }

  // 预计算每个可达格子的最速下降单位向量 (dirX, dirZ)
  const dirX = new Float32Array(total);
  const dirZ = new Float32Array(total);
  for (let z = 1; z < h - 1; z++) {
    const row = z * w;
    for (let x = 1; x < w - 1; x++) {
      const idx = row + x;
      if (cost[idx] >= INF * 0.5) continue;
      const cL = cost[idx - 1] < INF * 0.5 ? cost[idx - 1] : cost[idx];
      const cR = cost[idx + 1] < INF * 0.5 ? cost[idx + 1] : cost[idx];
      const cU = cost[idx - w] < INF * 0.5 ? cost[idx - w] : cost[idx];
      const cD = cost[idx + w] < INF * 0.5 ? cost[idx + w] : cost[idx];
      const gx = cL - cR;
      const gz = cU - cD;
      const gl = Math.hypot(gx, gz);
      if (gl > 1e-5) {
        dirX[idx] = gx / gl;
        dirZ[idx] = gz / gl;
      }
    }
  }

  // 计算发车格初始测地代价（减去发车线跨越偏移）
  const sx0 = Math.max(0, Math.min(w - 1, Math.floor(track.spawn.x + (sl.direction || -1) * 2)));
  const sz0 = Math.max(0, Math.min(h - 1, Math.floor(track.spawn.z)));
  const spawnCost = cost[sz0 * w + sx0] < INF * 0.5 ? cost[sz0 * w + sx0] : 900;

  const field = { w, h, cost, dirX, dirZ, spawnCost, INF };
  track._geoFields[concreteRule] = field;
  return field;
}

function queryGeodesic(field, x, z) {
  const gx = Math.max(1, Math.min(field.w - 2, Math.floor(x)));
  const gz = Math.max(1, Math.min(field.h - 2, Math.floor(z)));
  const idx = gz * field.w + gx;
  const c = field.cost[idx];
  return {
    valid: c < field.INF * 0.5,
    cost: c,
    dx: field.dirX[idx],
    dz: field.dirZ[idx],
  };
}

/**
 * 全局赛道高速束搜索（Global Track Beam Search + 测地时间场启发）
 *   - 彻底摆脱 RacingLine 基因组与 10 组写死宏动作的天花板！
 *   - 直接在真实物理与完整竞速动作空间 [0..5]（可选 [0..6] 含刹车）上按进度 + 前向速度 + 测地方向 + 姿态多样性分桶搜索；
 *   - 使用链表回溯动作序列（零数组反复拷贝），单核 ~1 秒即可从零规划出高速甩尾零碰撞完整圈！
 */
function runGlobalBeamSearch(track, cfg = {}, beamOpts = {}) {
  const maxTicks = cfg.maxTicks || 2200;
  const safetyMargin = cfg.safetyMargin !== undefined ? cfg.safetyMargin : 0.08;
  const concreteRule = cfg.concreteRule || 'free';
  const wallPenalty = cfg.wallPenalty !== undefined ? cfg.wallPenalty : 110;
  const slimePenalty = cfg.slimePenalty !== undefined ? cfg.slimePenalty : 14;
  const marginWeight = cfg.marginWeight !== undefined ? cfg.marginWeight : 14;
  const dynamicMode = cfg.dynamicMode || 'up';
  const simOpts = { gateOpen: true, dynamicMode };

  const beamW = Math.max(40, Math.min(800, beamOpts.beamW || 220));
  const chunk = Math.max(1, Math.min(6, beamOpts.chunk || 3));
  const lookAhead = Math.max(4, Math.min(24, beamOpts.lookAhead || 10));
  const vProjW = beamOpts.vProjW !== undefined ? beamOpts.vProjW : 16.0;
  const vLookW = beamOpts.vLookW !== undefined ? beamOpts.vLookW : 7.0;
  const spdW = beamOpts.spdW !== undefined ? beamOpts.spdW : 7.5;
  const yawW = beamOpts.yawW !== undefined ? beamOpts.yawW : 0.05;
  const geoW = beamOpts.geoW !== undefined ? beamOpts.geoW : 0.9;
  const useGeodesic = beamOpts.useGeodesic !== false;
  const bucketLat = beamOpts.bucketLat || 1.6;
  const bucketYaw = beamOpts.bucketYaw || 18;
  const bucketSpd = beamOpts.bucketSpd || 0.3;
  const maxPerBucket = beamOpts.maxPerBucket || 2;
  const allowBrake = !!beamOpts.allowBrake;
  const acts = allowBrake ? [0, 1, 2, 3, 4, 5, 6] : [0, 1, 2, 3, 4, 5];
  const concW = concreteRule === 'forbid'
    ? 80
    : (concreteRule === 'soft' ? (beamOpts.concW !== undefined ? Math.max(1.2, beamOpts.concW) : 2.2) : (beamOpts.concW !== undefined ? beamOpts.concW : 0.55));
  const maxWallHits = beamOpts.maxWallHits !== undefined ? beamOpts.maxWallHits : 0;
  const distW = beamOpts.distW !== undefined ? beamOpts.distW : 1.5;

  const geoField = useGeodesic ? buildGeodesicCostField(track, concreteRule) : null;

  const cl = track.centerline;
  const nCl = cl.length;
  const clS = track.centerlineS;
  const totalLen = track.totalLength;
  const cps = track.checkpoints;
  const reqCps = Math.floor((cps.length - 1) * 0.85);
  const maxSteps = Math.ceil(maxTicks / chunk);

  // 预计算每个中心线节点的局部切线 & 前瞻弯道切线
  const curTanX = new Float64Array(nCl);
  const curTanZ = new Float64Array(nCl);
  const lookTanX = new Float64Array(nCl);
  const lookTanZ = new Float64Array(nCl);
  for (let i = 0; i < nCl; i++) {
    const n1 = (i + 1) % nCl;
    const dx1 = cl[n1].x - cl[i].x;
    const dz1 = cl[n1].z - cl[i].z;
    const l1 = Math.hypot(dx1, dz1) || 1;
    curTanX[i] = dx1 / l1;
    curTanZ[i] = dz1 / l1;

    const nj = (i + lookAhead) % nCl;
    const dx2 = cl[nj].x - cl[i].x;
    const dz2 = cl[nj].z - cl[i].z;
    const l2 = Math.hypot(dx2, dz2) || 1;
    lookTanX[i] = dx2 / l2;
    lookTanZ[i] = dz2 / l2;
  }

  function queryProgress(x, z, hint) {
    let best = hint;
    let bestD2 = Infinity;
    for (let off = -18; off <= 36; off++) {
      const i = ((hint + off) % nCl + nCl) % nCl;
      const dx = x - cl[i].x;
      const dz = z - cl[i].z;
      const d2 = dx * dx + dz * dz;
      if (d2 < bestD2) {
        bestD2 = d2;
        best = i;
      }
    }
    const ux = curTanX[best];
    const uz = curTanZ[best];
    const rx = x - cl[best].x;
    const rz = z - cl[best].z;
    const proj = rx * ux + rz * uz;
    const lat = -rx * uz + rz * ux;
    return { idx: best, s: clS[best] + proj, ux, uz, lat, dist: Math.sqrt(bestD2) };
  }

  function reconstructActions(node) {
    const chunks = [];
    let cur = node;
    while (cur && cur.parent) {
      chunks.push({ act: cur.act, ticks: cur.ticks });
      cur = cur.parent;
    }
    const out = [];
    for (let i = chunks.length - 1; i >= 0; i--) {
      const c = chunks[i];
      for (let k = 0; k < c.ticks; k++) out.push(c.act);
    }
    return out;
  }

  const s0 = createBoatState(track.spawn.x, track.spawn.z, track.spawn.yawDeg);
  let beam = [{
    s: s0,
    hint: 0,
    prog: 0,
    passed: 0,
    nextCp: 1,
    col: 0,
    conc: 0,
    slime: 0,
    mViol: 0,
    parent: null,
    act: 1,
    ticks: 0,
    score: 0,
    lat: 0,
    spd: 0,
    yawErr: 0,
  }];
  let bestFinished = null;
  let bestProgressNode = beam[0];

  for (let st = 0; st < maxSteps; st++) {
    const next = [];
    for (let bi = 0; bi < beam.length; bi++) {
      const n = beam[bi];
      for (let ai = 0; ai < acts.length; ai++) {
        const a = acts[ai];
        const ns = cloneBoatState(n.s);
        let col = n.col;
        let conc = n.conc;
        let slime = n.slime;
        let mViol = n.mViol;
        let passed = n.passed;
        let nextCp = n.nextCp;
        let finished = false;
        let finishTick = 0;
        let usedTicks = 0;

        for (let k = 0; k < chunk; k++) {
          if (ns.tick >= maxTicks) break;
          const px = ns.x;
          const pz = ns.z;
          stepBoat(track, ns, a, simOpts);
          usedTicks++;
          if (ns.collided) col++;
          // 起跑发车格前 15 tick 本身在混凝土上，严禁出线规则从发车离开后开始拦截
          if (ns.onConcrete && (concreteRule !== 'forbid' || ns.tick > 15)) conc++;
          if (ns.onSlime) slime++;
          if (safetyMargin > 0) {
            const c = track.minClearance(ns.x, ns.z, BOAT_HALF_W, ns.tick - 1, simOpts);
            if (c < safetyMargin) mViol += (safetyMargin - Math.max(0, c));
          }
          if (nextCp < cps.length && Math.hypot(ns.x - cps[nextCp].x, ns.z - cps[nextCp].z) <= (cps[nextCp].radius || 12.0)) {
            passed++;
            nextCp++;
          }
          if (passed >= reqCps && ns.tick > 180 && track.didCrossStartLine(px, pz, ns.x, ns.z)) {
            finished = true;
            finishTick = ns.tick;
            break;
          }
        }

        if (finished) {
          const concretePen = concreteRule === 'forbid' ? conc * 60.0 : (concreteRule === 'soft' ? conc * 1.2 : 0);
          const finScore = finishTick + col * wallPenalty + slime * slimePenalty + mViol * marginWeight + concretePen;
          if (!bestFinished || finScore < bestFinished.score) {
            bestFinished = {
              score: finScore,
              finishTick,
              node: { parent: n, act: a, ticks: usedTicks },
            };
          }
          continue;
        }

        if (col > maxWallHits) continue;
        if (concreteRule === 'forbid' && conc > 0) continue;

        const q = queryProgress(ns.x, ns.z, n.hint);
        let prog = q.s;
        if (passed >= Math.floor((cps.length - 1) * 0.8) && prog < totalLen * 0.25) prog += totalLen;

        const spd = getSpeed(ns);
        const vProj = ns.vx * q.ux + ns.vz * q.uz;
        const ltx = lookTanX[q.idx];
        const ltz = lookTanZ[q.idx];
        const vLook = ns.vx * ltx + ns.vz * ltz;
        const wantYaw = Math.atan2(-ltx, ltz) * (180 / Math.PI);
        const yawErr = Math.abs(wrapYawDeg(wantYaw - ns.yaw));

        // 融合测地剩余时间场（彻底摆脱几何中心线偏见，奖励切内角高速线！）
        let geoBonus = 0;
        let vGeo = vProj;
        if (geoField && ns.tick > 18) {
          const geo = queryGeodesic(geoField, ns.x, ns.z);
          if (geo.valid) {
            const geoProg = geoField.spawnCost - geo.cost;
            // 起终点跨越前避免单向屏障造成的尾部跳变
            if (passed < reqCps || geo.cost > 25) {
              geoBonus = (geoProg - (prog / totalLen) * geoField.spawnCost) * geoW;
            }
            vGeo = ns.vx * geo.dx + ns.vz * geo.dz;
          }
        }

        const h = prog
          + geoBonus
          + (vProj * 0.55 + vGeo * 0.45) * vProjW
          + vLook * vLookW
          + spd * spdW
          - yawErr * yawW
          - col * 95
          - conc * concW
          - slime * 12
          - mViol * 2.5
          - Math.max(0, q.dist - 9.0) * distW;

        const node = {
          s: ns,
          hint: q.idx,
          prog,
          passed,
          nextCp,
          col,
          conc,
          slime,
          mViol,
          parent: n,
          act: a,
          ticks: usedTicks,
          score: h,
          lat: q.lat,
          spd,
          yawErr,
        };
        if (prog > bestProgressNode.prog) bestProgressNode = node;
        next.push(node);
      }
    }

    if (!next.length) break;
    next.sort((a, b) => b.score - a.score);

    const picked = [];
    const buckets = new Map();
    const overflow = [];
    for (let i = 0; i < next.length && picked.length < beamW; i++) {
      const it = next[i];
      const latBin = Math.round(it.lat / bucketLat);
      const yawBin = Math.round(it.yawErr / bucketYaw);
      const spdBin = Math.round(it.spd / bucketSpd);
      const bKey = (latBin << 14) | ((yawBin + 25) << 6) | (spdBin & 0x3f);
      const cnt = buckets.get(bKey) || 0;
      if (cnt < maxPerBucket) {
        buckets.set(bKey, cnt + 1);
        picked.push(it);
      } else if (overflow.length < beamW) {
        overflow.push(it);
      }
    }
    for (let i = 0; i < overflow.length && picked.length < beamW; i++) {
      picked.push(overflow[i]);
    }
    beam = picked;

    if (bestFinished && (st + 1) * chunk >= bestFinished.finishTick) break;
  }

  const targetNode = bestFinished ? bestFinished.node : bestProgressNode;
  const actions = reconstructActions(targetNode);
  const res = replayActions(track, actions, cfg, true, false);
  res.beamMeta = { beamW, chunk, lookAhead, concW, vProjW, vLookW, spdW, yawW, geoW, useGeodesic, bucketLat, allowBrake };
  return res;
}

/**
 * 窄管逐帧束精修（Iterative Narrow-Tube Beam Refinement, chunk = 1 或 2）
 *   - 围绕当前最优轨迹（如 54.50s）开出 ±tubeRadius 格窄管，用 chunk=1 tick 逐帧精修！
 *   - 融合测地剩余时间场 + 参考帧进度差（refIdx - t = 真实省下的 tick 数）+ 多样性分桶！
 */
function runTubeBeamRefinement(track, baseActions, cfg = {}, tubeOpts = {}) {
  const ref = replayActions(track, baseActions, cfg, true, false);
  const refTraj = ref.trajectory;
  const nRef = refTraj.length;
  if (nRef < 20) return ref;

  const maxTicks = Math.min(cfg.maxTicks || 2200, nRef + 20);
  const safetyMargin = cfg.safetyMargin !== undefined ? cfg.safetyMargin : 0.08;
  const concreteRule = cfg.concreteRule || 'free';
  const wallPenalty = cfg.wallPenalty !== undefined ? cfg.wallPenalty : 110;
  const slimePenalty = cfg.slimePenalty !== undefined ? cfg.slimePenalty : 14;
  const marginWeight = cfg.marginWeight !== undefined ? cfg.marginWeight : 14;
  const dynamicMode = cfg.dynamicMode || 'up';
  const simOpts = { gateOpen: true, dynamicMode };

  const chunk = Math.max(1, Math.min(3, tubeOpts.chunk || 1));
  const beamW = Math.max(40, Math.min(400, tubeOpts.beamW || 180));
  const tubeRadius = tubeOpts.tubeRadius || 12.0;
  const lookAheadTicks = tubeOpts.lookAheadTicks || 16;
  const vRefW = tubeOpts.vRefW !== undefined ? tubeOpts.vRefW : 10.0;
  const vLookW = tubeOpts.vLookW !== undefined ? tubeOpts.vLookW : 7.0;
  const spdW = tubeOpts.spdW !== undefined ? tubeOpts.spdW : 4.5;
  const yawW = tubeOpts.yawW !== undefined ? tubeOpts.yawW : 0.05;
  const geoW = tubeOpts.geoW !== undefined ? tubeOpts.geoW : 0.3;
  const concW = concreteRule === 'forbid'
    ? 80
    : (concreteRule === 'soft' ? (tubeOpts.concW !== undefined ? Math.max(1.2, tubeOpts.concW) : 2.0) : (tubeOpts.concW !== undefined ? tubeOpts.concW : 0.55));
  const allowBrake = !!tubeOpts.allowBrake;
  const acts = allowBrake ? [0, 1, 2, 3, 4, 5, 6] : [0, 1, 2, 3, 4, 5];
  const bucketLat = tubeOpts.bucketLat || 1.5;
  const bucketSpd = tubeOpts.bucketSpd || 0.28;
  const bucketYaw = tubeOpts.bucketYaw || 18;
  const maxPerBucket = tubeOpts.maxPerBucket || 2;
  const maxWallHits = tubeOpts.maxWallHits !== undefined ? tubeOpts.maxWallHits : ref.collisions;

  const geoField = buildGeodesicCostField(track, concreteRule);
  const cps = track.checkpoints;
  const reqCps = Math.floor((cps.length - 1) * 0.85);
  const maxSteps = Math.ceil(maxTicks / chunk);

  // 预计算参考轨迹局部切线 + 前瞻弯道切线 + 累计弧长（彻底修复高速入弯撞墙剪枝！）
  const refTanX = new Float64Array(nRef);
  const refTanZ = new Float64Array(nRef);
  const refLookX = new Float64Array(nRef);
  const refLookZ = new Float64Array(nRef);
  const refS = new Float64Array(nRef);
  for (let i = 0; i < nRef; i++) {
    if (i > 0) refS[i] = refS[i - 1] + Math.hypot(refTraj[i].x - refTraj[i - 1].x, refTraj[i].z - refTraj[i - 1].z);
    const j1 = Math.min(nRef - 1, i + 4);
    const dx1 = refTraj[j1].x - refTraj[i].x;
    const dz1 = refTraj[j1].z - refTraj[i].z;
    const l1 = Math.hypot(dx1, dz1) || 1;
    refTanX[i] = dx1 / l1;
    refTanZ[i] = dz1 / l1;

    const j2 = Math.min(nRef - 1, i + lookAheadTicks);
    const dx2 = refTraj[j2].x - refTraj[i].x;
    const dz2 = refTraj[j2].z - refTraj[i].z;
    const l2 = Math.hypot(dx2, dz2) || 1;
    refLookX[i] = dx2 / l2;
    refLookZ[i] = dz2 / l2;
  }

  function queryRef(x, z, hint) {
    let best = hint;
    let bestD2 = Infinity;
    const lo = Math.max(0, hint - 12);
    const hi = Math.min(nRef - 1, hint + 30);
    for (let i = lo; i <= hi; i++) {
      const dx = x - refTraj[i].x;
      const dz = z - refTraj[i].z;
      const d2 = dx * dx + dz * dz;
      if (d2 < bestD2) {
        bestD2 = d2;
        best = i;
      }
    }
    const ux = refTanX[best];
    const uz = refTanZ[best];
    const rx = x - refTraj[best].x;
    const rz = z - refTraj[best].z;
    const lat = -rx * uz + rz * ux;
    const proj = rx * ux + rz * uz;
    return { idx: best, s: refS[best] + proj, dist: Math.sqrt(bestD2), lat, proj, ux, uz };
  }

  function reconstructActions(node) {
    const chunks = [];
    let cur = node;
    while (cur && cur.parent) {
      chunks.push({ act: cur.act, ticks: cur.ticks });
      cur = cur.parent;
    }
    const out = [];
    for (let i = chunks.length - 1; i >= 0; i--) {
      const c = chunks[i];
      for (let k = 0; k < c.ticks; k++) out.push(c.act);
    }
    return out;
  }

  const s0 = createBoatState(track.spawn.x, track.spawn.z, track.spawn.yawDeg);
  let refBranch = {
    s: cloneBoatState(s0),
    refIdx: 0,
    passed: 0,
    nextCp: 1,
    col: 0,
    conc: 0,
    slime: 0,
    mViol: 0,
    parent: null,
    act: 1,
    ticks: 0,
    score: 0,
    lat: 0,
    spd: 0,
    yawErr: 0,
    isRef: true,
  };
  let beam = [refBranch];
  let bestFinished = null;

  for (let st = 0; st < maxSteps; st++) {
    // 推进参考分支（确保 54.30s 原轨迹在任意弯道都可被无损分叉优化，绝不会因贪心陷入死胡同！）
    let nextRefBranch = null;
    if (refBranch && refBranch.s.tick < nRef) {
      const rns = cloneBoatState(refBranch.s);
      let rCol = refBranch.col, rConc = refBranch.conc, rSlime = refBranch.slime, rMViol = refBranch.mViol;
      let rPassed = refBranch.passed, rNextCp = refBranch.nextCp;
      let rParent = refBranch;
      let rFinished = false;
      for (let k = 0; k < chunk && rns.tick < nRef; k++) {
        const px = rns.x, pz = rns.z;
        const ra = baseActions[rns.tick] !== undefined ? baseActions[rns.tick] : 1;
        stepBoat(track, rns, ra, simOpts);
        if (rns.collided) rCol++;
        if (rns.onConcrete && (concreteRule !== 'forbid' || rns.tick > 15)) rConc++;
        if (rns.onSlime) rSlime++;
        if (safetyMargin > 0) {
          const c = track.minClearance(rns.x, rns.z, BOAT_HALF_W, rns.tick - 1, simOpts);
          if (c < safetyMargin) rMViol += (safetyMargin - Math.max(0, c));
        }
        if (rNextCp < cps.length && Math.hypot(rns.x - cps[rNextCp].x, rns.z - cps[rNextCp].z) <= (cps[rNextCp].radius || 12.0)) {
          rPassed++;
          rNextCp++;
        }
        rParent = { parent: rParent, act: ra, ticks: 1 };
        if (rPassed >= reqCps && rns.tick > 180 && track.didCrossStartLine(px, pz, rns.x, rns.z)) {
          rFinished = true;
          const concretePen = concreteRule === 'forbid' ? rConc * 60.0 : (concreteRule === 'soft' ? rConc * 1.2 : 0);
          const finScore = rns.tick + rCol * wallPenalty + rSlime * slimePenalty + rMViol * marginWeight + concretePen;
          if (!bestFinished || finScore < bestFinished.score) {
            bestFinished = { score: finScore, finishTick: rns.tick, node: rParent };
          }
          break;
        }
      }
      if (!rFinished) {
        const rq = queryRef(rns.x, rns.z, refBranch.refIdx);
        nextRefBranch = {
          s: rns,
          refIdx: rq.idx,
          passed: rPassed,
          nextCp: rNextCp,
          col: rCol,
          conc: rConc,
          slime: rSlime,
          mViol: rMViol,
          parent: rParent.parent,
          act: rParent.act,
          ticks: rParent.ticks,
          score: rq.s,
          lat: rq.lat,
          spd: getSpeed(rns),
          yawErr: 0,
          isRef: true,
        };
      }
    }

    const next = [];
    for (let bi = 0; bi < beam.length; bi++) {
      const n = beam[bi];
      for (let ai = 0; ai < acts.length; ai++) {
        const a = acts[ai];
        const ns = cloneBoatState(n.s);
        let col = n.col, conc = n.conc, slime = n.slime, mViol = n.mViol;
        let passed = n.passed, nextCp = n.nextCp;
        let finished = false, finishTick = 0, usedTicks = 0;

        for (let k = 0; k < chunk; k++) {
          if (ns.tick >= maxTicks) break;
          const px = ns.x, pz = ns.z;
          stepBoat(track, ns, a, simOpts);
          usedTicks++;
          if (ns.collided) col++;
          if (ns.onConcrete && (concreteRule !== 'forbid' || ns.tick > 15)) conc++;
          if (ns.onSlime) slime++;
          if (safetyMargin > 0) {
            const c = track.minClearance(ns.x, ns.z, BOAT_HALF_W, ns.tick - 1, simOpts);
            if (c < safetyMargin) mViol += (safetyMargin - Math.max(0, c));
          }
          if (nextCp < cps.length && Math.hypot(ns.x - cps[nextCp].x, ns.z - cps[nextCp].z) <= (cps[nextCp].radius || 12.0)) {
            passed++;
            nextCp++;
          }
          if (passed >= reqCps && ns.tick > 180 && track.didCrossStartLine(px, pz, ns.x, ns.z)) {
            finished = true;
            finishTick = ns.tick;
            break;
          }
        }

        if (finished) {
          const concretePen = concreteRule === 'forbid' ? conc * 60.0 : (concreteRule === 'soft' ? conc * 1.2 : 0);
          const finScore = finishTick + col * wallPenalty + slime * slimePenalty + mViol * marginWeight + concretePen;
          if (!bestFinished || finScore < bestFinished.score) {
            bestFinished = { score: finScore, finishTick, node: { parent: n, act: a, ticks: usedTicks } };
          }
          continue;
        }

        if (col > maxWallHits) continue;
        if (concreteRule === 'forbid' && conc > 0) continue;

        const q = queryRef(ns.x, ns.z, n.refIdx);
        if (q.dist > tubeRadius) continue;

        const spd = getSpeed(ns);
        const vRef = ns.vx * q.ux + ns.vz * q.uz;
        const ltx = refLookX[q.idx];
        const ltz = refLookZ[q.idx];
        const vLook = ns.vx * ltx + ns.vz * ltz;
        const wantYaw = Math.atan2(-ltx, ltz) * (180 / Math.PI);
        const yawErr = Math.abs(wrapYawDeg(wantYaw - ns.yaw));
        let geoBonus = 0;
        let vGeo = vRef;
        if (geoW > 0 && ns.tick > 18 && (passed < reqCps || q.idx < nRef - 60)) {
          const geo = queryGeodesic(geoField, ns.x, ns.z);
          if (geo.valid) {
            const refGeo = queryGeodesic(geoField, refTraj[q.idx].x, refTraj[q.idx].z);
            if (refGeo.valid) geoBonus = (refGeo.cost - geo.cost) * geoW;
            vGeo = ns.vx * geo.dx + ns.vz * geo.dz;
          }
        }

        // 核心：以参考弧长进度 q.s + 提前量前瞻 + 测地时间差综合引导窄管逐帧精修！
        const h = q.s
          + geoBonus
          + (vRef * 0.65 + vGeo * 0.35) * vRefW
          + vLook * vLookW
          + spd * spdW
          - yawErr * yawW
          - col * 110
          - conc * concW
          - slime * 14
          - mViol * 2.5
          - Math.max(0, q.dist - tubeRadius * 0.7) * 1.2;

        next.push({
          s: ns,
          refIdx: q.idx,
          passed,
          nextCp,
          col,
          conc,
          slime,
          mViol,
          parent: n,
          act: a,
          ticks: usedTicks,
          score: h,
          lat: q.lat,
          spd,
          yawErr,
        });
      }
    }

    if (!next.length) break;
    next.sort((a, b) => b.score - a.score);

    const picked = [];
    const buckets = new Map();
    const overflow = [];
    for (let i = 0; i < next.length && picked.length < beamW; i++) {
      const it = next[i];
      const bKey = (Math.round(it.lat / bucketLat) << 14) | ((Math.round(it.yawErr / bucketYaw) + 25) << 6) | (Math.round(it.spd / bucketSpd) & 0x3f);
      const cnt = buckets.get(bKey) || 0;
      if (cnt < maxPerBucket) {
        buckets.set(bKey, cnt + 1);
        picked.push(it);
      } else if (overflow.length < beamW) {
        overflow.push(it);
      }
    }
    for (let i = 0; i < overflow.length && picked.length < beamW; i++) picked.push(overflow[i]);
    if (nextRefBranch) {
      if (picked.length >= beamW) picked[picked.length - 1] = nextRefBranch;
      else picked.push(nextRefBranch);
    }
    refBranch = nextRefBranch;
    beam = picked;

    if (bestFinished && (st + 1) * chunk >= bestFinished.finishTick) break;
  }

  if (!bestFinished) return ref;
  const newActs = reconstructActions(bestFinished.node);
  const res = replayActions(track, newActs, cfg, true, false);
  res.tubeMeta = { chunk, beamW, tubeRadius, concW, vRefW, spdW, geoW, allowBrake };
  return res.score < ref.score ? res : ref;
}

const exported = {
  PRESETS,
  createRng,
  buildRacingLineFromGenome,
  rolloutRacingLine,
  mutateGenome,
  mutatePolishGenome,
  clampOffsetForCp,
  genomeToVector,
  vectorToGenome,
  buildGenomeScales,
  createSepCmaEs,
  replayActions,
  simulateFromSnapshot,
  optimizeActionWindow,
  buildGeodesicCostField,
  queryGeodesic,
  runGlobalBeamSearch,
  runTubeBeamRefinement,
  buildInitialSeeds,
  tryInsertArchive,
  simulateRun,
  buildBaselineRun,
  optimizeTrack,
  optimizeTrackAsync,
  runRobustnessTest,
  buildPlanPackage,
};

if (typeof module !== 'undefined' && module.exports) {
  module.exports = exported;
}
if (root) {
  root.IceboatOptimizer = exported;
}
})(typeof globalThis !== 'undefined' ? globalThis : this);
