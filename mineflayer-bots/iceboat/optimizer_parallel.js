#!/usr/bin/env node
'use strict';
/**
 * optimizer_parallel.js — Node.js 多核 worker_threads 稳健精修优化器
 *
 * 榨干多核 CPU（例如 20 核 Xeon），严格采用「在每个更好的跑法内部逐弯微调」策略：
 *   1. 先并行评估 5 组稳健种子，锁定最快完赛基准；
 *   2. 使用全部工作线程并行对当前最优路线做局部单弯微调（步长粗→细）+ 温和交叉；
 *   3. 每当任意线程发现更优解，立刻更新全局最优并继续在它内部往下微调！
 *
 * 用法：
 *   node iceboat/optimizer_parallel.js --preset robust --iters 400 --workers 12 --out iceboat/plans/polished.json
 */
const os = require('node:os');
const fs = require('node:fs');
const path = require('node:path');
const { Worker, isMainThread, parentPort, workerData } = require('node:worker_threads');

const { TrackMap } = require('./track_map');
const {
  PRESETS,
  createRng,
  buildRacingLineFromGenome,
  rolloutRacingLine,
  mutatePolishGenome,
  buildInitialSeeds,
  tryInsertArchive,
  buildPlanPackage,
} = require('./optimizer');

if (!isMainThread) {
  const track = new TrackMap(workerData.trackData);
  parentPort.on('message', (msg) => {
    const { taskId, genome, cfg, recordTrajectory } = msg;
    const line = buildRacingLineFromGenome(track, genome);
    const res = rolloutRacingLine(track, line, genome, cfg, !!recordTrajectory);
    parentPort.postMessage({ taskId, genome, result: res });
  });
} else {
  function parseArgs(argv) {
    const out = {};
    for (let i = 0; i < argv.length; i++) {
      if (argv[i].startsWith('--') && argv[i + 1] && !argv[i + 1].startsWith('--')) {
        out[argv[i].slice(2)] = argv[i + 1];
        i++;
      }
    }
    return out;
  }

  async function runParallel() {
    const args = parseArgs(process.argv.slice(2));
    const trackFile = args.track || path.join(__dirname, 'tracks', 'default_track.json');
    const presetName = args.preset && PRESETS[args.preset] ? args.preset : 'robust';
    const preset = PRESETS[presetName];
    const totalIters = args.iters ? Number(args.iters) : 320;
    const workerCount = Math.max(1, Math.min(os.cpus().length, args.workers ? Number(args.workers) : Math.max(2, Math.floor(os.cpus().length * 0.65))));
    const cfg = {
      ...preset,
      safetyMargin: args.margin !== undefined ? Number(args.margin) : preset.safetyMargin,
      concreteRule: args.concrete || preset.concreteRule,
      dynamicMode: args.dynamic || preset.dynamicMode,
      iterations: totalIters,
    };
    const outFile = args.out || path.join(__dirname, 'plans', `${presetName}_polished.json`);

    const trackData = JSON.parse(fs.readFileSync(trackFile, 'utf8'));
    const track = new TrackMap(trackData);
    const rng = createRng(20261219);

    console.log(`[iceboat-par] CPU ${os.cpus().length} 核 | 启动 ${workerCount} 个并行 Worker | 迭代 ${totalIters} 轮 | 预设 ${presetName}`);

    const workers = [];
    const pending = new Map();
    let nextTaskId = 1;
    const idle = [];
    const waitIdle = [];

    function dispatch(worker, payload) {
      return new Promise((resolve) => {
        const taskId = nextTaskId++;
        pending.set(taskId, resolve);
        worker.postMessage({ taskId, ...payload });
      });
    }
    function acquireWorker() {
      if (idle.length > 0) return Promise.resolve(idle.pop());
      return new Promise((r) => waitIdle.push(r));
    }
    function releaseWorker(w) {
      if (waitIdle.length > 0) waitIdle.shift()(w);
      else idle.push(w);
    }

    for (let i = 0; i < workerCount; i++) {
      const w = new Worker(__filename, { workerData: { trackData } });
      w.on('message', (msg) => {
        const res = pending.get(msg.taskId);
        pending.delete(msg.taskId);
        releaseWorker(w);
        if (res) res(msg);
      });
      workers.push(w);
      idle.push(w);
    }

    const t0 = Date.now();
    const archive = [];
    let best = null;
    let baseline = null;
    let novelCount = 0;

    // 1) 并行评估初始稳健种子
    const seeds = buildInitialSeeds(track, cfg, rng);
    const seedRes = await Promise.all(seeds.map(async (sd) => {
      const w = await acquireWorker();
      return { name: sd.name, ...(await dispatch(w, { genome: sd.genome, cfg, recordTrajectory: true })) };
    }));
    seedRes.forEach((sr, idx) => {
      if (idx === 0) baseline = sr.result;
      tryInsertArchive(archive, { genome: sr.genome, result: sr.result }, 8, 0.4);
      if (!best || sr.result.score < best.result.score) {
        best = { genome: sr.genome, result: sr.result };
      }
      console.log(`  [种子:${sr.name}] 完赛=${sr.result.finished ? '是' : '否'} 圈速=${sr.result.lapTimeSec.toFixed(2)}s 碰撞=${sr.result.collisions} score=${sr.result.score.toFixed(1)}`);
    });

    function writePlanAtomic(filePath, planObj) {
      fs.mkdirSync(path.dirname(filePath), { recursive: true });
      const tmpPath = `${filePath}.${process.pid}.${Date.now()}.tmp`;
      fs.writeFileSync(tmpPath, JSON.stringify(planObj), 'utf8');
      fs.renameSync(tmpPath, filePath);
      return +(fs.statSync(filePath).size / 1024).toFixed(1);
    }

    // 2) 多核并行在当前最优好跑法内部稳健微调！
    let completed = 0;
    let inFlight = 0;
    let sent = 0;
    let recordCount = 0;
    let bestScore = best ? best.result.score : Infinity;

    await new Promise((resolveAll) => {
      const pump = async () => {
        while (sent < totalIters && idle.length > 0) {
          const iter = ++sent;
          const progress = iter / totalIters;
          // 80% 直接基于当前最优 best 微调，20% 基于精英池
          const pA = rng() < 0.8 ? best.genome : archive[Math.floor(rng() * archive.length)].genome;
          const pB = archive.length > 1 ? archive[Math.floor(rng() * archive.length)].genome : null;
          // 轮询聚焦各检查点，保证全赛道每个弯都被仔细微调过！
          const focusCp = 1 + (iter % Math.max(1, track.checkpoints.length - 1));
          const g = mutatePolishGenome(track, pA, pB, rng, progress, cfg.concreteRule, rng() < 0.6 ? focusCp : -1);
          const w = idle.pop();
          inFlight++;
          dispatch(w, { genome: g, cfg, recordTrajectory: false }).then((msg) => {
            completed++;
            inFlight--;
            const arch = tryInsertArchive(archive, { genome: msg.genome, result: msg.result }, 8, 0.4);
            if (arch.inserted && arch.isNovel) novelCount++;
            if (msg.result.score < bestScore) {
              bestScore = msg.result.score;
              recordCount++;
              const line = buildRacingLineFromGenome(track, msg.genome);
              const full = rolloutRacingLine(track, line, msg.genome, cfg, true);
              if (!best || full.score <= best.result.score) {
                best = { genome: msg.genome, result: full };
                const rps = (completed / Math.max(0.001, (Date.now() - t0) / 1000)).toFixed(1);
                const recPlan = buildPlanPackage(track, { cfg, result: full, bestGenome: msg.genome, stats: { workerCount, avgRate: Number(rps), recordCount, novelCount } }, { preset: presetName });
                const kb = writePlanAtomic(outFile, recPlan);
                console.log(`  [微调破纪录 #${recordCount}] ${completed}/${totalIters} (${rps}轮/s) 完赛=${full.finished ? '是' : '否'} 圈速=${full.lapTimeSec.toFixed(2)}s 碰撞=${full.collisions} score=${full.score.toFixed(1)} [已自动保存 ${kb}KB]`);
              }
            } else if (completed % 50 === 0) {
              const rps = (completed / Math.max(0.001, (Date.now() - t0) / 1000)).toFixed(1);
              console.log(`  [进度] ${completed}/${totalIters} (${rps}轮/s) 当前最优=${best.result.lapTimeSec.toFixed(2)}s 碰撞=${best.result.collisions} 池=${archive.length}`);
            }
            if (completed >= totalIters && inFlight === 0) {
              resolveAll();
            } else {
              pump();
            }
          });
        }
      };
      pump();
    });

    const elapsed = ((Date.now() - t0) / 1000).toFixed(2);
    const avgRate = (totalIters / Math.max(0.001, (Date.now() - t0) / 1000)).toFixed(1);
    console.log(`\n[iceboat-par] 完成！耗时 ${elapsed}s | 平均速度 ${avgRate} 轮/秒 | 破纪录 ${recordCount} 次 | 基线 ${baseline.lapTimeSec.toFixed(2)}s -> 最优 ${best.result.lapTimeSec.toFixed(2)}s (完赛=${best.result.finished}, 碰撞=${best.result.collisions})`);

    const plan = buildPlanPackage(track, { cfg, result: best.result, bestGenome: best.genome, stats: { workerCount, avgRate: Number(avgRate), recordCount, novelCount } }, { preset: presetName });
    const finalKB = writePlanAtomic(outFile, plan);
    console.log(`[iceboat-par] 方案已保存: ${outFile} (${finalKB} KB)`);

    for (const w of workers) await w.terminate();
  }

  runParallel().catch((err) => {
    console.error(err);
    process.exit(1);
  });
}
