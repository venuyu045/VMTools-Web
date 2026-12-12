'use strict';
/**
 * probe_fill_cap.js — 服务端批量指令 /fill 放置天花板实测探针（真机 Pumpkin 26.3 :25565）
 *
 * 目的：测「/fill 批量放置」绝对吞吐上限，判断地图画 100× 提速是否可行。
 *   - solid  : 单条 /fill 铺一整块 N×N 实心区，测单命令延迟与块/s（绝对上限）
 *   - mapart : 合成多色平面（stone 平台 + 多色混凝土），按颜色做 RLE 合并成 run/矩形，
 *              逐条 /fill 填充，测命令数/耗时/块/s/成功率，并算相对逐块放置(36.8/s)倍数
 *
 * 用法：
 *   node scripts/bench/probe_fill_cap.js solid <size> [sy] [offx] [offz]
 *   node scripts/bench/probe_fill_cap.js mapart <size> <colors> <pattern> <pipeline 0|1> [sy] [offx] [offz]
 *     pattern: mixed(大色块) | tiles8 | stripes | noise
 *     pipeline: 0=逐条等确认(串行) 1=批量连发后统计(流水线)
 *
 * 约束：单条 /fill 超 32768 块会被服务端拒绝——本探针单层 N×N（N≤181）恒 <32768，无需拆；
 *       若给定 size>181 会自动拆分为多条（按行带）。
 * 输出最后一行： RESULT {json}
 */
const MFDIR = '/workspace/VMTools-Web/vmtools-next/mineflayer-bots/node_modules';
const mfVersion = require(MFDIR + '/mineflayer/lib/version');
if (!mfVersion.testedVersions.includes('26.1')) mfVersion.testedVersions.push('26.1');
mfVersion.latestSupportedVersion = mfVersion.testedVersions[mfVersion.testedVersions.length - 1];
const mineflayer = require(MFDIR + '/mineflayer');
const { Vec3 } = require(MFDIR + '/vec3');

const TYPE = process.argv[2] || 'solid';
const SIZE = Math.max(2, parseInt(process.argv[3] || '64', 10));
// 位置参数：<type> <size> [colors] [pattern] [pipeline 0|1]；其余用环境变量
//   solid  <size>
//   mapart <size> <colors> <pattern> <pipeline>
// 环境变量：MB_SY(默认110) MB_OFFX(40) MB_OFFZ(40) MB_DECOMP(rect|run)
const NCOLORS = Math.max(1, parseInt(process.argv[4] || '8', 10));
const PATTERN = process.argv[5] || 'mixed';
const PIPE = process.argv[6] === '1';
const SY = parseInt(process.env.MB_SY || '110', 10);
const OFFX = parseInt(process.env.MB_OFFX || '40', 10);
const OFFZ = parseInt(process.env.MB_OFFZ || '40', 10);
const DECOMP = process.env.MB_DECOMP || 'rect'; // rect=二维矩形合并(最快) | run=逐行run(规范朴素)

const log = (...a) => console.log('[fillcap]', ...a);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const rnd = Math.floor(Math.random() * 1e6);
const botName = 'FC' + rnd;
const FILL_LIMIT = 32768;

// 短名（用于 bot.blockAt().name 比对）；命令里统一加 minecraft: 前缀
const PALETTE = [
  'white_concrete', 'orange_concrete', 'magenta_concrete', 'light_blue_concrete',
  'yellow_concrete', 'lime_concrete', 'pink_concrete', 'gray_concrete',
  'red_concrete', 'green_concrete', 'blue_concrete', 'black_concrete',
];
const MB = (n) => 'minecraft:' + n;

const bot = mineflayer.createBot({ host: '127.0.0.1', port: 25565, username: botName, auth: 'offline', version: '26.3' });
bot.on('kicked', (r) => log('KICKED', JSON.stringify(r)));
bot.on('error', (e) => log('ERR', e.message));

// ---- 服务器消息 -> /fill 确认 等待器 ----
let waiters = [];
let successCount = 0, failCount = 0, lastFillMsg = '';
bot.on('message', (m) => {
  const s = m.toString();
  if (/Successfully filled/i.test(s)) { successCount++; lastFillMsg = s; }
  else if (/not loaded|Too many|Cannot|expected|error|Error|outside|invalid|exceeds|too large|unknown/i.test(s)) { failCount++; lastFillMsg = s; }
  const hit = waiters.find((w) => w.re.test(s));
  if (hit) { waiters = waiters.filter((x) => x !== hit); hit.resolve(s); }
});
function waitMsg(re, timeoutMs) {
  return new Promise((res) => {
    const w = { re, resolve: (s) => { clearTimeout(tm); res(s); } };
    const tm = setTimeout(() => { waiters = waiters.filter((x) => x !== w); res('__TIMEOUT__'); }, timeoutMs);
    waiters.push(w);
  });
}

const pr = (x, y, z) => { const b = bot.blockAt(new Vec3(x, y, z)); return b ? b.name : null; };

let SITE = null;
let t0 = 0, tSendAll = 0;

// ---- RLE：行 run ----
function rowRuns(grid, size) {
  const out = [];
  for (let dz = 0; dz < size; dz++) {
    let x = 0;
    while (x < size) {
      const c = grid[x][dz];
      let x2 = x;
      while (x2 + 1 < size && grid[x2 + 1][dz] === c) x2++;
      out.push({ dx: x, dz, w: x2 - x + 1, h: 1, color: c, count: x2 - x + 1 });
      x = x2 + 1;
    }
  }
  return out;
}
// ---- RLE：贪心矩形合并（二维）----
function rects(grid, size) {
  const used = Array.from({ length: size }, () => new Uint8Array(size));
  const out = [];
  for (let dz = 0; dz < size; dz++) {
    for (let dx = 0; dx < size; dx++) {
      if (used[dx][dz]) continue;
      const c = grid[dx][dz];
      let w = 1;
      while (dx + w < size && !used[dx + w][dz] && grid[dx + w][dz] === c) w++;
      let h = 1;
      outer: while (dz + h < size) {
        for (let k = 0; k < w; k++) if (used[dx + k][dz + h] || grid[dx + k][dz + h] !== c) break outer;
        h++;
      }
      for (let a = 0; a < w; a++) for (let b = 0; b < h; b++) used[dx + a][dz + b] = 1;
      out.push({ dx, dz, w, h, color: c, count: w * h });
    }
  }
  return out;
}
// ---- 图案生成（grid[dx][dz] = 颜色索引）----
function genGrid(size, ncolors, pattern) {
  const g = Array.from({ length: size }, () => new Int16Array(size));
  if (pattern === 'solid') { for (let x = 0; x < size; x++) for (let z = 0; z < size; z++) g[x][z] = 0; return g; }
  if (pattern === 'noise') {
    // mulberry32 真随机（JS 双精度下 LCG 会溢出退化，改用 imul）
    let a = 0x9e3779b9;
    const r = () => { a |= 0; a = (a + 0x6D2B79F5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
    for (let x = 0; x < size; x++) for (let z = 0; z < size; z++) g[x][z] = Math.floor(r() * ncolors);
    return g;
  }
  if (pattern === 'stripes') {
    // 宽 w 的竖条纹，满高同色（竖向可 RLE，行 run 多但矩形少）
    const w = Math.max(1, Math.floor(size / (ncolors * 2)));
    for (let x = 0; x < size; x++) { const ci = Math.floor(x / w) % ncolors; for (let z = 0; z < size; z++) g[x][z] = ci; }
    return g;
  }
  if (pattern === 'tiles8') {
    const T = 8;
    for (let x = 0; x < size; x++) for (let z = 0; z < size; z++) g[x][z] = (Math.floor(x / T) * 3 + Math.floor(z / T) * 7) % ncolors;
    return g;
  }
  // mixed(默认)：大面积同色块(T≈size/8) + 底部 1/4 横向色带（交错多色但 RLE 友好）
  const T = Math.max(4, Math.floor(size / 8));
  for (let x = 0; x < size; x++) for (let z = 0; z < size; z++) {
    const tx = Math.floor(x / T), tz = Math.floor(z / T);
    g[x][z] = (tx * 3 + tz * 7) % ncolors;
  }
  // 底部 1/4 区改成每 2 行一色的横向条带（整行同色 → 行 run 友好、矩形也更少）
  const bandStart = Math.floor(size * 3 / 4);
  for (let z = bandStart; z < size; z++) {
    const ci = Math.floor((z - bandStart) / 2) % ncolors;
    for (let x = 0; x < size; x++) g[x][z] = ci;
  }
  return g;
}

// ---- 把 rect/run 列表转 /fill 命令（单层；>32768 自动按行拆）----
function toCommands(items, x0, z0) {
  const cmds = [];
  for (const it of items) {
    const x1 = x0 + it.dx, x2 = x0 + it.dx + it.w - 1;
    const z1 = z0 + it.dz, z2 = z0 + it.dz + it.h - 1;
    const block = PALETTE[it.color % PALETTE.length];
    if (it.count <= FILL_LIMIT) {
      cmds.push({ x1, y: SY, z1, x2, y2: SY, z2, block, count: it.count, cmd: `/fill ${x1} ${SY} ${z1} ${x2} ${SY} ${z2} ${MB(block)}` });
    } else {
      // 按 z 行带拆
      let remaining = it.h, cz = z1;
      while (remaining > 0) {
        const rows = Math.floor(FILL_LIMIT / it.w);
        const take = Math.min(remaining, Math.max(1, rows));
        cmds.push({ x1, y: SY, z1: cz, x2, y2: SY, z2: cz + take - 1, block, count: it.w * take, cmd: `/fill ${x1} ${SY} ${cz} ${x2} ${SY} ${cz + take - 1} ${MB(block)}` });
        cz += take; remaining -= take;
      }
    }
  }
  return cmds;
}

// ---- setup 用：把大体积 /fill 拆成 ≤32768 块逐条发送并等确认（不计入测量）----
async function fillChunked(x1, y1, z1, x2, y2, z2, block) {
  const nx = x2 - x1 + 1, ny = y2 - y1 + 1, nz = z2 - z1 + 1;
  const vol = nx * ny * nz;
  if (vol <= FILL_LIMIT) {
    bot.chat(`/fill ${x1} ${y1} ${z1} ${x2} ${y2} ${z2} ${block}`);
    await waitMsg(/Successfully|not loaded|Too many|Cannot|outside|invalid/i, 15000);
    return;
  }
  // 沿最大维切分成 slab（保持其余两维），每片 ≤ limit
  const perZ = Math.max(1, Math.floor(FILL_LIMIT / (nx * ny)));
  let cz = z1;
  while (cz <= z2) {
    const zz = Math.min(z2, cz + perZ - 1);
    bot.chat(`/fill ${x1} ${y1} ${cz} ${x2} ${y2} ${zz} ${block}`);
    await waitMsg(/Successfully|not loaded|Too many|Cannot|outside|invalid/i, 15000);
    cz = zz + 1;
  }
}

function verifyRegion(x0, z0, size, grid) {
  let matched = 0; const mism = [];
  for (let dx = 0; dx < size; dx++) for (let dz = 0; dz < size; dz++) {
    const name = pr(x0 + dx, SY, z0 + dz);
    const exp = PALETTE[grid[dx][dz] % PALETTE.length];
    if (name === exp) matched++;
    else if (mism.length < 8) mism.push({ pos: [x0 + dx, SY, z0 + dz], exp, actual: name });
  }
  return { matched, total: size * size, mism };
}

let finished = false;
function finish(out) {
  if (finished) return; finished = true;
  console.log('RESULT ' + JSON.stringify(out));
  setTimeout(async () => { try { bot.quit(); } catch (e) {} process.exit(0); }, 300);
}

bot.on('spawn', async () => {
  try {
    await wait(1500);
    bot.chat('/op ' + botName); await wait(1200);
    bot.chat('/op ' + botName); await wait(800);

    const p = bot.entity.position;
    const cx = Math.floor(p.x) + OFFX;
    const cz = Math.floor(p.z) + OFFZ;
    const h = Math.floor(SIZE / 2);
    const x0 = cx - h, z0 = cz - h;
    SITE = { x0, z0, sy: SY, size: SIZE, cx, cz };
    log('spawn', p.x.toFixed(1), p.y.toFixed(1), p.z.toFixed(1), 'SITE', JSON.stringify(SITE), 'TYPE', TYPE);

    // 确保区块已加载：bot 在原始地面即可（区块为整列加载，含 y=SY）；清空建造层上方防旧结构干扰
    await fillChunked(x0, SY - 1, z0, x0 + SIZE - 1, SY + 2, z0 + SIZE - 1, 'minecraft:air');
    // 铺 stone 平台（下方一层）供地图画落脚
    await fillChunked(x0, SY - 1, z0, x0 + SIZE - 1, SY - 1, z0 + SIZE - 1, 'minecraft:stone');
    await wait(400);
    const plat = pr(cx, SY - 1, cz);
    log('platform read', plat);
    if (plat !== 'stone') { log('SETUP_FAIL platform unreadable', plat); return finish({ ok: false, error: 'platform_unreadable', plat }); }

    let plan;
    if (TYPE === 'solid') {
      const grid = genGrid(SIZE, 1, 'solid');
      plan = rects(grid, SIZE); // 实心 = 1 个矩形（若 >32768 自动拆）
    } else {
      const grid = genGrid(SIZE, NCOLORS, PATTERN);
      global.__grid = grid;
      plan = (DECOMP === 'run') ? rowRuns(grid, SIZE) : rects(grid, SIZE);
    }
    const rowRunCount = (TYPE === 'solid') ? plan.length : rowRuns(global.__grid, SIZE).length;
    const rectCount = (TYPE === 'solid') ? plan.length : rects(global.__grid, SIZE).length;
    const cmdList = toCommands(plan, x0, z0);
    log('plan', 'decomp=' + (TYPE === 'solid' ? 'rect' : DECOMP), 'items=' + plan.length, 'rects=' + rectCount, 'rowRuns=' + rowRunCount, 'commands=' + cmdList.length, 'blocks=' + SIZE * SIZE);

    // 计时执行
    successCount = 0; failCount = 0;
    t0 = Date.now();
    if (!PIPE) {
      let i = 0;
      for (const c of cmdList) {
        bot.chat(c.cmd);
        const r = await waitMsg(/Successfully filled|not loaded|Too many|Cannot|outside|invalid|exceeds|too large/i, 20000);
        i++;
        if (i % 200 === 0) log('progress', i + '/' + cmdList.length);
      }
      tSendAll = Date.now();
    } else {
      for (const c of cmdList) bot.chat(c.cmd);
      tSendAll = Date.now();
      // 等所有确认：期望 success+fail ≈ cmdList.length
      const deadline = Date.now() + 120000;
      while (Date.now() < deadline && (successCount + failCount) < cmdList.length) await wait(50);
    }
    const elapsedMs = Date.now() - t0;
    await wait(1200); // 让客户端应用方块更新

    // 独立复核
    let check;
    if (TYPE === 'solid') {
      let matched = 0; const mism = [];
      // 抽样 + 全量（小区域全量）
      for (let dx = 0; dx < SIZE; dx++) for (let dz = 0; dz < SIZE; dz++) {
        const n = pr(x0 + dx, SY, z0 + dz);
        if (n === PALETTE[0]) matched++; else if (mism.length < 5) mism.push([x0 + dx, SY, z0 + dz, n]);
      }
      check = { matched, total: SIZE * SIZE, mism };
    } else {
      check = verifyRegion(x0, z0, SIZE, global.__grid);
    }

    const blocks = SIZE * SIZE;
    const perSec = blocks / (elapsedMs / 1000);
    const avgCmdMs = cmdList.length ? (elapsedMs / cmdList.length) : elapsedMs;
    const out = {
      ok: true, type: TYPE, size: SIZE, colors: (TYPE === 'solid' ? 1 : NCOLORS), pattern: (TYPE === 'solid' ? 'solid' : PATTERN),
      decomp: (TYPE === 'solid' ? 'rect' : DECOMP), pipeline: PIPE,
      site: SITE, blocks, commands: cmdList.length, rects: rectCount, rowRuns: rowRunCount,
      elapsedMs, avgCmdMs: Number(avgCmdMs.toFixed(2)), blocksPerSec: Number(perSec.toFixed(1)),
      serverSuccessMsgs: successCount, serverFailMsgs: failCount, lastFillMsg,
      verified: check.matched, verifyTotal: check.total, successRate: Number((check.matched / check.total).toFixed(4)),
      mismatches: check.mism, speedupVs36_8: Number((perSec / 36.8).toFixed(1)),
      estRowRunPerSec: Number((blocks / ((avgCmdMs * rowRunCount) / 1000)).toFixed(1)),
    };
    log('RESULT_OBJ', JSON.stringify(out));
    return finish(out);
  } catch (e) {
    log('EXC', e.message, e.stack);
    return finish({ ok: false, error: 'exception:' + e.message });
  }
});
setTimeout(() => { log('TIMEOUT_GLOBAL'); finish({ ok: false, error: 'timeout' }); }, 240000);
