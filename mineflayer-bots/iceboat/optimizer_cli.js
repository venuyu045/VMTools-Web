#!/usr/bin/env node
'use strict';
/**
 * optimizer_cli.js — 命令行高速离线冰船优化 + 鲁棒性压测 + 方案导出工具
 *
 * 用法示例：
 *   node iceboat/optimizer_cli.js --preset robust --iters 300 --out iceboat/plans/robust.json
 *   node iceboat/optimizer_cli.js --preset extreme --iters 500 --concrete free --out iceboat/plans/extreme.json
 */
const fs = require('node:fs');
const path = require('node:path');
const { TrackMap } = require('./track_map');
const { PRESETS, optimizeTrack, runRobustnessTest, buildPlanPackage } = require('./optimizer');

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith('--')) {
      const k = a.slice(2);
      const v = argv[i + 1];
      if (v && !v.startsWith('--')) {
        out[k] = v;
        i++;
      } else {
        out[k] = true;
      }
    }
  }
  return out;
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  const trackFile = args.track || path.join(__dirname, 'tracks', 'default_track.json');
  const presetName = args.preset && PRESETS[args.preset] ? args.preset : 'robust';
  const preset = PRESETS[presetName];
  const cfg = {
    ...preset,
    iterations: args.iters ? Number(args.iters) : preset.iterations,
    safetyMargin: args.margin !== undefined ? Number(args.margin) : preset.safetyMargin,
    concreteRule: args.concrete || preset.concreteRule,
    dynamicMode: args.dynamic || preset.dynamicMode,
  };
  const outFile = args.out || path.join(__dirname, 'plans', `${presetName}_${cfg.concreteRule}.json`);
  const trials = args.trials ? Number(args.trials) : 60;

  console.log(`[iceboat-opt] 读取赛道: ${trackFile}`);
  const trackData = JSON.parse(fs.readFileSync(trackFile, 'utf8'));
  const track = new TrackMap(trackData);

  const t0 = Date.now();
  const optRes = optimizeTrack(track, cfg, (p) => {
    if (p.improved || p.iter % 20 === 0 || p.iter === p.total) {
      const spd = p.speedPerSec ? p.speedPerSec.toFixed(1) : '?';
      console.log(
        `  [${p.phase}] iter=${p.iter}/${p.total} (${spd}轮/s) ` +
        `完赛=${p.finished ? '是' : '否'} ` +
        `圈速=${p.bestLapSec.toFixed(2)}s (${p.bestTick}t) ` +
        `碰撞=${p.collisions} 池=${p.archiveSize ?? 1} 新颖=${p.novelAccepted ?? 0} 退火=${p.saAccepted ?? 0} score=${p.bestScore.toFixed(1)}`
      );
    }
  });
  const elapsed = ((Date.now() - t0) / 1000).toFixed(2);
  console.log(`[iceboat-opt] 优化耗时: ${elapsed}s | 基线: ${optRes.baselineResult.lapTimeSec.toFixed(2)}s (碰撞${optRes.baselineResult.collisions}) -> 最优: ${optRes.result.lapTimeSec.toFixed(2)}s (碰撞${optRes.result.collisions}, 完赛=${optRes.result.finished})`);

  const plan = buildPlanPackage(track, optRes, { preset: presetName });

  if (trials > 0) {
    console.log(`[iceboat-opt] 正在执行 ${trials} 次微扰压测（开环 vs MPC 闭环）...`);
    const openLoop = runRobustnessTest(track, plan, trials, { useMpc: false, dynamicMode: 'random' });
    const closedLoop = runRobustnessTest(track, plan, trials, { useMpc: true, dynamicMode: 'random' });
    console.log(`  开环回放: 完赛率 ${(openLoop.finishRate * 100).toFixed(1)}% (${openLoop.finishedCount}/${trials}), 平均碰撞 ${openLoop.avgCollisions.toFixed(2)}, 平均圈速 ${openLoop.avgLapSec ? openLoop.avgLapSec.toFixed(2) + 's' : '-'}`);
    console.log(`  MPC 闭环: 完赛率 ${(closedLoop.finishRate * 100).toFixed(1)}% (${closedLoop.finishedCount}/${trials}), 平均碰撞 ${closedLoop.avgCollisions.toFixed(2)}, 平均圈速 ${closedLoop.avgLapSec ? closedLoop.avgLapSec.toFixed(2) + 's' : '-'}, MPC 介入 ${(closedLoop.mpcRatio * 100).toFixed(1)}%`);
    plan.meta.robustness = { openLoop, closedLoop };
  }

  fs.mkdirSync(path.dirname(outFile), { recursive: true });
  fs.writeFileSync(outFile, JSON.stringify(plan), 'utf8');
  const kb = (fs.statSync(outFile).size / 1024).toFixed(1);
  console.log(`[iceboat-opt] 方案包已导出: ${outFile} (${kb} KB)`);
}

main();
