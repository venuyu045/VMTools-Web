'use strict';
/**
 * astar_bench.js — baritone-path A* 寻路层微基准（离线仿真，合成平坦世界）
 *
 * 目的：量化「A* 寻路」相对于「直走（欧氏直线）」的
 *   1) 计算耗时（ms/路径）
 *   2) 路径步数 vs 直线距离（绕行率 steps / ceil(直线距离)）
 * 场景：平坦无障碍平台（y=64 石台，站立层 y=65），与真机地图画几何一致。
 * 该层不涉及放置；只测寻路计算与路程，供「寻路开销」横向对照。
 *
 * 用法：node scripts/bench/astar_bench.js [size] [pairs]
 * 输出：每规模一行汇总 + 末行 RESULT {json}
 */
const path = require('path');
const MP = path.resolve(__dirname, '../../mineflayer-bots/baritone-path');
const { findPath } = require(path.join(MP, 'astar'));
const { World } = require(path.join(MP, 'world'));

const SIZE = parseInt(process.argv[2] || '32', 10);   // 世界边长（格）
const PAIRS = parseInt(process.argv[3] || '200', 10);  // 采样路径数
const FLOOR_Y = 64; // 站立层 = 65，地面 = 64

// 合成世界：y<=64 石台，y>64 空气；用 mock bot 提供 blockAt
function makeWorld(size) {
  const bot = {
    blockAt(v) {
      const y = Math.floor(v.y);
      if (y <= FLOOR_Y) return { name: 'stone', boundingBox: 'block' };
      return { name: 'air', boundingBox: 'empty' };
    },
  };
  return new World(bot);
}
const world = makeWorld(SIZE);

function rndInt(n) { return Math.floor(Math.random() * n); }
function dist(a, b) { return Math.hypot(a.x - b.x, a.z - b.z); }

const results = [];
const t0all = Date.now();
let totalMs = 0, totalSteps = 0, totalStraight = 0, totalRatio = 0, okCount = 0, partial = 0, fail = 0;
const MARGIN = Math.min(8, Math.max(2, Math.floor(SIZE / 4)));
const SPAN = Math.max(2, SIZE - 2 * MARGIN);
for (let i = 0; i < PAIRS; i++) {
  const ax = MARGIN + rndInt(SPAN), az = MARGIN + rndInt(SPAN);
  const bx = MARGIN + rndInt(SPAN), bz = MARGIN + rndInt(SPAN);
  if (ax === bx && az === bz) { i--; continue; }
  const start = { x: ax + 0.5, y: FLOOR_Y + 1, z: az + 0.5 };
  const t0 = process.hrtime.bigint();
  const p = findPath(world, start, bx, FLOOR_Y + 1, bz, 1, 40000, {});
  const t1 = process.hrtime.bigint();
  const ms = Number(t1 - t0) / 1e6;
  if (!p) { fail++; continue; }
  if (p.partial) partial++;
  const steps = p.length;
  const straight = dist({ x: ax, z: az }, { x: bx, z: bz });
  totalMs += ms; totalSteps += steps; totalStraight += straight;
  totalRatio += straight > 0 ? steps / straight : 1;
  okCount++;
}
const avgMs = okCount ? totalMs / okCount : 0;
const avgSteps = okCount ? totalSteps / okCount : 0;
const avgStraight = okCount ? totalStraight / okCount : 0;
const avgRatio = okCount ? totalRatio / okCount : 0;
const out = {
  scene: `flat_${SIZE}x${SIZE}`, pairs: PAIRS, ok: okCount, partial, fail,
  avgPathMs: Number(avgMs.toFixed(4)),
  avgSteps: Number(avgSteps.toFixed(2)),
  avgStraightDist: Number(avgStraight.toFixed(2)),
  detourRatio: Number(avgRatio.toFixed(3)),
  totalWallMs: Number((Date.now() - t0all).toFixed(1)),
};
console.log(`[astar] size=${SIZE} pairs=${okCount}/${PAIRS} avgPathMs=${out.avgPathMs} avgSteps=${out.avgSteps} avgStraight=${out.avgStraightDist} detour=${out.detourRatio}`);
console.log('RESULT ' + JSON.stringify(out));
