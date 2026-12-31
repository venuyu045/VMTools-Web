#!/usr/bin/env node
'use strict';
/**
 * calibrate.js — 真服探针记录 vs 离线 boat_physics.js 逐 tick 偏差比对工具
 *
 * 用法：
 *   node mineflayer-bots/iceboat/calibrate.js --track iceboat/tracks/default_track.json --probe probe.json
 */
const fs = require('node:fs');
const { TrackMap } = require('./track_map');
const { createBoatState, stepBoat } = require('./boat_physics');

function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    if (argv[i].startsWith('--') && argv[i + 1]) {
      out[argv[i].slice(2)] = argv[i + 1];
      i++;
    }
  }
  return out;
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  if (!args.track || !args.probe) {
    console.log('用法: node calibrate.js --track <track.json> --probe <probe.json>');
    process.exit(1);
  }
  const track = new TrackMap(JSON.parse(fs.readFileSync(args.track, 'utf8')));
  const probe = JSON.parse(fs.readFileSync(args.probe, 'utf8'));
  const records = Array.isArray(probe) ? probe : (probe.records || []);
  if (!records.length) {
    console.error('探针记录为空');
    process.exit(1);
  }
  const r0 = records[0];
  const s = createBoatState(r0.x, r0.z, r0.yaw);
  let maxPosErr = 0;
  let maxYawErr = 0;
  for (let i = 1; i < records.length; i++) {
    const r = records[i];
    stepBoat(track, s, r.a, { gateOpen: true, dynamicMode: 'down' });
    const pe = Math.hypot(s.x - r.x, s.z - r.z);
    const ye = Math.abs(s.yaw - r.yaw);
    if (pe > maxPosErr) maxPosErr = pe;
    if (ye > maxYawErr) maxYawErr = ye;
    if (i <= 5 || pe > 0.005 || i === records.length - 1) {
      console.log(`t=${r.t} a=${r.a} Δpos=${pe.toFixed(5)} Δyaw=${ye.toFixed(4)}° (sim=${s.x.toFixed(3)},${s.z.toFixed(3)} real=${r.x.toFixed(3)},${r.z.toFixed(3)})`);
    }
  }
  console.log(`\n校准总结：共 ${records.length} tick，最大位置误差 ${maxPosErr.toFixed(5)} 格，最大航向误差 ${maxYawErr.toFixed(4)}°`);
  console.log(maxPosErr < 0.01 ? '结果：PASS（物理模型高度对齐，可放心离线优化）' : '结果：需进一步微调滑度/碰撞或检查服务端拉回');
}

main();
