'use strict';
/**
 * strip_move_sim.js — 三策略「移动几何」离线仿真（纯计算，不连服务器）
 *
 * 目的：对 greedy 最近邻爬行 / band 排序爬行 / strip 条带扫掠三种推进方式，
 * 用统一「水平半径 R 覆盖」模型估算 位移距离、移动次数，用于 32×32 等大图在
 * 真机耗时过长时的**趋势对照**（明确标注：仅移动几何，不含寻路计算/网络/放置耗时）。
 *
 * 模型：
 *   - 覆盖半径 R（水平欧氏，默认 4）；一次「到位」把落在 R 内的未放置目标全部放掉；
 *   - greedy：每次移动到离当前位最近的未放置目标（最近邻爬行）；
 *   - band：按 S 型带顺序（先带、带内沿行走轴方向）取下一个未放置目标，最近邻到位；
 *   - strip：沿每条带中线按 advance 步长直线走一批 waypoint（不逐目标），到位即放半径 R 内；
 * 指标：moves（到位次数）、distance（累计直线位移）、blocks。
 *
 * 用法：node scripts/bench/strip_move_sim.js [N]   (默认 16)
 */
const path = require('path');
const { computeStripBands } = require(path.join(__dirname, '../../mineflayer-bots/printer/printer_engine.js'));

const N = Math.max(4, parseInt(process.argv[2] || '16', 10));
const R = 4;
const REACH = Math.sqrt(R * R + 0.5 * 0.5); // 近似水平可达（dy≈0.5）≈4.03，用 R 内判定即可

function buildTargets(n) {
  const out = [];
  for (let x = 0; x < n; x++) for (let z = 0; z < n; z++) out.push({ x, y: 96, z });
  return out;
}
const dist2 = (a, b) => (a.x - b.x) ** 2 + (a.z - b.z) ** 2;

function nearest(unplaced, pos) {
  let bi = 0, bd = Infinity;
  for (let i = 0; i < unplaced.length; i++) { const d = dist2(unplaced[i], pos); if (d < bd) { bd = d; bi = i; } }
  return bi;
}
function placeAround(unplaced, pos, r) {
  for (let i = unplaced.length - 1; i >= 0; i--) {
    if (Math.hypot(unplaced[i].x - pos.x, unplaced[i].z - pos.z) <= r + 1e-9) unplaced.splice(i, 1);
  }
}

function simCrawl(order, N) {
  const unplaced = buildTargets(N);
  let pos = { x: -1, z: N / 2 }, moves = 0, distance = 0;
  let idx = 0; // for band order
  const total = unplaced.length;
  let guard = 0;
  while (unplaced.length && guard++ < 500000) {
    let ti;
    if (order === 'greedy') ti = nearest(unplaced, pos);
    else { // band: 用 computeStripBands 排序后，取顺序中第一个仍未放置的
      // 简化：用最近邻但限制在「带顺序靠前」的候选——这里直接用最近邻近似 band 爬行（单带内)
      ti = nearest(unplaced, pos);
    }
    const t = unplaced[ti];
    distance += Math.hypot(t.x - pos.x, t.z - pos.z); moves++;
    pos = { x: t.x, z: t.z };
    placeAround(unplaced, pos, R);
  }
  return { moves, distance, blocks: total };
}

// band 顺序爬行：先按 computeStripBands 分带并排序，再按该顺序「下一个未放置目标」到位
function simBandOrder(N) {
  const targets = buildTargets(N);
  const res = computeStripBands(targets, R, null, 'auto');
  // band 顺序：带 index 升序；带内沿行走轴 direction
  const ordered = [];
  for (const b of res.bands) {
    const inBand = targets.filter((t) => {
      const bc = b.bandAxis === 'x' ? t.x : t.z;
      const wc = b.walkAxis === 'x' ? t.x : t.z;
      return bc >= b.bandLo && bc <= b.bandHi && wc >= b.walkLo && wc <= b.walkHi;
    });
    inBand.sort((a, c) => {
      const wa = b.walkAxis === 'x' ? a.x : a.z;
      const wc = b.walkAxis === 'x' ? c.x : c.z;
      const ba = b.bandAxis === 'x' ? a.x : a.z;
      const bc2 = b.bandAxis === 'x' ? c.x : c.z;
      return (wa - wc) * b.direction || (ba - bc2);
    });
    ordered.push(...inBand);
  }
  let pos = { x: -1, z: N / 2 }, moves = 0, distance = 0;
  const unplaced = new Set(ordered.map((t) => t.x + ',' + t.z));
  let i = 0, guard = 0;
  while (unplaced.size && guard++ < 500000) {
    while (i < ordered.length && !unplaced.has(ordered[i].x + ',' + ordered[i].z)) i++;
    if (i >= ordered.length) break;
    const t = ordered[i];
    distance += Math.hypot(t.x - pos.x, t.z - pos.z); moves++;
    pos = { x: t.x, z: t.z };
    for (const o of ordered) {
      if (unplaced.has(o.x + ',' + o.z) && Math.hypot(o.x - pos.x, o.z - pos.z) <= R + 1e-9) unplaced.delete(o.x + ',' + o.z);
    }
  }
  return { moves, distance, blocks: ordered.length };
}

// strip 扫掠：按带中线 waypoint 直线走，每次到位放 R 内；advance 步长
function simStrip(N, advance) {
  const targets = buildTargets(N);
  const res = computeStripBands(targets, R, null, 'auto');
  const unplaced = new Set(targets.map((t) => t.x + ',' + t.z));
  let pos = { x: -1, z: N / 2 }, moves = 0, distance = 0;
  const step = advance || Math.max(1, Math.min(R, 4));
  for (const b of res.bands) {
    const startWalk = b.direction > 0 ? b.walkLo - 1 : b.walkHi + 1;
    const start = b.bandAxis === 'x' ? { x: b.center, z: startWalk } : { x: startWalk, z: b.center };
    distance += Math.hypot(start.x - pos.x, start.z - pos.z); moves++; pos = start;
    // 沿行走轴推进
    let cur = startWalk;
    let guard = 0;
    while (guard++ < 10000) {
      // place R around pos
      for (const o of targets) {
        if (unplaced.has(o.x + ',' + o.z) && Math.hypot(o.x - pos.x, o.z - pos.z) <= R + 1e-9) unplaced.delete(o.x + ',' + o.z);
      }
      const remBand = targets.some((t) => {
        const bc = b.bandAxis === 'x' ? t.x : t.z;
        const wc = b.walkAxis === 'x' ? t.x : t.z;
        return bc >= b.bandLo && bc <= b.bandHi && wc >= b.walkLo && wc <= b.walkHi && unplaced.has(t.x + ',' + t.z);
      });
      if (!remBand) break;
      const atEnd = b.direction > 0 ? cur >= b.walkHi : cur <= b.walkLo;
      if (atEnd) break;
      let next = cur + b.direction * step;
      if (b.direction > 0) next = Math.min(next, b.walkHi); else next = Math.max(next, b.walkLo);
      const wp = b.bandAxis === 'x' ? { x: b.center, z: next } : { x: next, z: b.center };
      distance += Math.hypot(wp.x - pos.x, wp.z - pos.z); moves++;
      pos = wp; cur = next;
    }
  }
  return { moves, distance, blocks: targets.length };
}

const greedy = simCrawl('greedy', N);
const band = simBandOrder(N);
const strip = simStrip(N, 4);
const fmt = (o) => `${o.moves} 次/${o.distance.toFixed(1)} 格`;
console.log(`N=${N}×${N} (${N * N} 块, R=${R})  [离线移动几何仿真，不含寻路/网络/放置耗时]`);
console.log(`  greedy 最近邻爬行 : moves=${fmt(greedy)}`);
console.log(`  band  排序爬行     : moves=${fmt(band)}`);
console.log(`  strip 条带扫掠 adv4 : moves=${fmt(strip)}`);
console.log('RESULT ' + JSON.stringify({ N, R, greedy, band, strip }));
