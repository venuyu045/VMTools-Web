'use strict';
/**
 * probe_single_tune.js — 单 bot 端到端「逼近放置上限」调参探针（真机 Pumpkin 26.3 :25565）
 *
 * 设计要点：
 *  - 高空干净平台（buildY 默认 140，平台 buildY-1），彻底避开地面历史遗留结构干扰；
 *  - strip_sweep 主循环 + direct 直走移动原语（与 probe_strip_sweep_bench 同源），全部参数可 env 调；
 *  - 计时拆分：movement(包裹 move_to) / placement(包裹 blockHandlers.place_block，含其内部确认) / 其余(校验+引擎循环+换带)；
 *  - 输出 RESULT {elapsedMs, ratePerSec, verified, moveTimeMs, placeTimeMs, ...}
 *
 * 用法：MB_* 环境变量控制；位置参数可选 <size> <colors> [label]
 *   node mineflayer-bots/printer/probe_single_tune.js 16 8 base
 * 主要 env：MB_SIZE MB_COLORS MB_PATTERN(mixed|noise|stripes|tiles8)
 *   MB_SY(140) MB_OX(24) MB_OZ(24)
 *   MB_R(4) MB_STEP MB_BANDAXIS(auto|x|z) MB_STAND_OFFSET(1) MB_ADVANCE(0) MB_MOVETO
 *   MB_BPT(32) MB_BATCH(16) MB_TICK(10) MB_PLACEINTERVAL(0)
 *   MB_VERIFY(1) MB_VERIFYPOLL(8) MB_VERIFYD(120) MB_VERIFYTO(400)
 *   MB_FASTLOOK(1) MB_CONTROLFACING(1)
 */
const MFDIR = '/workspace/VMTools-Web/vmtools-next/mineflayer-bots/node_modules';
const mfVersion = require(MFDIR + '/mineflayer/lib/version');
if (!mfVersion.testedVersions.includes('26.1')) mfVersion.testedVersions.push('26.1');
mfVersion.latestSupportedVersion = mfVersion.testedVersions[mfVersion.testedVersions.length - 1];
const mineflayer = require(MFDIR + '/mineflayer');
const { Vec3 } = require(MFDIR + '/vec3');
const { normId } = require('./schematic');

const SIZE = Math.max(4, parseInt(process.argv[2] || process.env.MB_SIZE || '16', 10));
const NCOLORS = Math.max(1, parseInt(process.argv[3] || process.env.MB_COLORS || '8', 10));
const LABEL = process.argv[4] || process.env.MB_LABEL || `tune_${SIZE}_c${NCOLORS}`;
const PATTERN = process.env.MB_PATTERN || 'mixed';
const SY = parseInt(process.env.MB_SY || '140', 10);
const OX = parseInt(process.env.MB_OX || '24', 10);
const OZ = parseInt(process.env.MB_OZ || '24', 10);
const envInt = (k, d) => (process.env[k] == null || process.env[k] === '') ? d : parseInt(process.env[k], 10);
const envBool = (k, d) => (process.env[k] == null || process.env[k] === '') ? d : (process.env[k] === '1' || process.env[k] === 'true');

const R = envInt('MB_R', 4);
const STEP = process.env.MB_STEP == null || process.env.MB_STEP === '' ? null : parseInt(process.env.MB_STEP, 10);
const BANDAXIS = process.env.MB_BANDAXIS || 'auto';
const STANDOFF = envInt('MB_STAND_OFFSET', 1);
const ADVANCE = envInt('MB_ADVANCE', 0);
const MOVETO = envInt('MB_MOVETO', 0);
const BPT = envInt('MB_BPT', 32);
const BATCH = envInt('MB_BATCH', 16);
const TICK = envInt('MB_TICK', 10);
const PLACEINT = envInt('MB_PLACEINTERVAL', 0);
const VERIFY = envBool('MB_VERIFY', true);
const VERIFYPOLL = envInt('MB_VERIFYPOLL', 8);
const VERIFYD = envInt('MB_VERIFYD', 120);
const VERIFYTO = envInt('MB_VERIFYTO', 400);
const FASTLOOK = envBool('MB_FASTLOOK', true);
const CONTROLFACING = envBool('MB_CONTROLFACING', true);

const log = (...a) => console.log('[tune]', ...a);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
// 诊断：MB_PROF=1 时统计 printer_engine.js 内各 sleep 调用点的累计 ms（定位「其余」耗时）
if (process.env.MB_PROF === '1') {
  const _st = global.setTimeout; const acc = {};
  global.setTimeout = function (fn, ms, ...a) {
    try { const st = (new Error().stack || '').split('\n'); const m = st.find((l) => l.includes('printer_engine.js')); if (m) { const key = m.trim().replace(/^at\s+/, '').slice(0, 70); acc[key] = (acc[key] || 0) + (ms || 0); } } catch (e) {}
    return _st(fn, ms, ...a);
  };
  process.on('exit', () => { try { const top = Object.entries(acc).sort((x, y) => y[1] - x[1]).slice(0, 12); console.error('[prof-sleep]', JSON.stringify(top)); } catch (e) {} });
}
const rnd = Math.floor(Math.random() * 1e6);
const botName = 'TU' + rnd;

const PALETTE = [
  'white_concrete', 'orange_concrete', 'magenta_concrete', 'light_blue_concrete',
  'yellow_concrete', 'lime_concrete', 'pink_concrete', 'gray_concrete',
  'red_concrete', 'green_concrete', 'blue_concrete', 'black_concrete',
];

const bot = mineflayer.createBot({ host: '127.0.0.1', port: 25565, username: botName, auth: 'offline', version: '26.3' });
bot.on('kicked', (r) => log('KICKED', JSON.stringify(r)));
bot.on('error', (e) => log('ERR', e.message));
// 包裹 bot.blockAt 计时/计数（在 spawn 后做，因 blockAt 此时才存在）
let readTimeMs = 0, readCount = 0, _inRead = false, _wrappedBlockAt = false;
function wrapBlockAt() {
  if (_wrappedBlockAt || typeof bot.blockAt !== 'function') return;
  _wrappedBlockAt = true;
  const _blockAt = bot.blockAt.bind(bot);
  bot.blockAt = function (pos, ...rest) {
    if (_inRead) return _blockAt(pos, ...rest);
    _inRead = true; const t = Date.now();
    try { return _blockAt(pos, ...rest); } finally { readTimeMs += Date.now() - t; readCount++; _inRead = false; }
  };
}
const pr = (x, y, z) => { const b = bot.blockAt(new Vec3(x, y, z)); return b ? { n: b.name, ...b.getProperties() } : null; };

let SITE = null, handlers = null, PLAT = null;
let started = false;
let moveCount = 0, moveDist = 0, moveTimeMs = 0, placeTimeMs = 0, placeCount = 0;
let _monTimer = null, _lastSample = null;

function genTargets(x0, z0, size, ncolors, pattern) {
  const g = [];
  const noise = (() => { let a = 0x9e3779b9; return () => { a |= 0; a = (a + 0x6D2B79F5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; })();
  for (let dx = 0; dx < size; dx++) {
    const col = [];
    for (let dz = 0; dz < size; dz++) {
      let ci;
      if (pattern === 'noise') ci = Math.floor(noise() * ncolors);
      else if (pattern === 'stripes') { const w = Math.max(1, Math.floor(size / (ncolors * 2))); ci = Math.floor(dx / w) % ncolors; }
      else if (pattern === 'tiles8') ci = (Math.floor(dx / 8) * 3 + Math.floor(dz / 8) * 7) % ncolors;
      else { const T = Math.max(4, Math.floor(size / 8)); ci = (Math.floor(dx / T) * 3 + Math.floor(dz / T) * 7) % ncolors; }
      col.push(ci);
    }
    g.push(col);
  }
  const targets = [];
  for (let dx = 0; dx < size; dx++) for (let dz = 0; dz < size; dz++) {
    targets.push([x0 + dx, SY, z0 + dz, 'minecraft:' + PALETTE[g[dx][dz] % PALETTE.length]]);
  }
  return targets;
}

let finished = false;
function finish(out) {
  if (finished) return; finished = true;
  if (_monTimer) { try { clearInterval(_monTimer); } catch (e) {} }
  console.log('RESULT ' + JSON.stringify(out));
  setTimeout(async () => { try { if (handlers) await handlers.cleanup(); } catch (e) {} try { bot.quit(); } catch (e) {} process.exit(0); }, 400);
}

bot.on('spawn', async () => {
  if (started) return; started = true;
  try {
    await wait(1500);
    wrapBlockAt();
    bot.chat('/op ' + botName); await wait(1200);
    bot.chat('/op ' + botName); await wait(800);

    const p = bot.entity.position;
    const cx = Math.floor(p.x) + OX;
    const cz = Math.floor(p.z) + OZ;
    const h = Math.floor(SIZE / 2);
    const x0 = cx - h, z0 = cz - h;
    const pad = 6;
    SITE = { x0, z0, sy: SY, size: SIZE, cx, cz };
    log('spawn', p.x.toFixed(1), p.y.toFixed(1), p.z.toFixed(1), 'SITE', JSON.stringify(SITE));

    // 高空干净平台：平台 buildY-1，清空 buildY..buildY+3
    bot.chat(`/fill ${x0 - pad} ${SY - 1} ${z0 - pad} ${x0 + SIZE - 1 + pad} ${SY - 1} ${z0 + SIZE - 1 + pad} minecraft:stone`);
    await wait(1200);
    bot.chat(`/fill ${x0 - pad} ${SY} ${z0 - pad} ${x0 + SIZE - 1 + pad} ${SY + 3} ${z0 + SIZE - 1 + pad} minecraft:air`);
    await wait(1000);
    PLAT = { xmin: x0 - pad + 1, xmax: x0 + SIZE - 1 + pad - 1, zmin: z0 - pad + 1, zmax: z0 + SIZE - 1 + pad - 1 };
    await wait(600);
    const plat = pr(cx, SY - 1, cz);
    log('platform read', JSON.stringify(plat));
    if (!plat || plat.n !== 'stone') { return finish({ ok: false, error: 'platform_unreadable', plat }); }

    // 站到平台边缘（x0-2, 脚=SY，站在平台 SY-1 上）
    bot.chat(`/tp ${botName} ${x0 - 2} ${SY} ${cz}`);
    await wait(2500);
    let bp = bot.entity.position;
    if (Math.abs(bp.y - SY) > 1.5) { bot.chat(`/tp ${botName} ${x0 - 2} ${SY} ${cz}`); await wait(2500); bp = bot.entity.position; }
    if (Math.abs(bp.y - SY) > 1.5) { log('SETUP_FAIL fell', bp.y); return finish({ ok: false, error: 'fell_off_platform', y: bp.y }); }
    log('stand pos', bp.x.toFixed(1), bp.y.toFixed(1), bp.z.toFixed(1));

    // 发料
    const colors = PALETTE.slice(0, NCOLORS);
    for (const c of colors) {
      let ok = false;
      for (let a = 0; a < 5 && !ok; a++) { bot.chat(`/give ${botName} minecraft:${c} 64`); await wait(650); ok = bot.inventory.items().some((x) => x.name === c && (x.count || 0) > 0); }
      if (!ok) log('GIVE_FAIL', c);
    }
    const invNames = new Set(bot.inventory.items().map((i) => i.name));
    const miss = colors.filter((n) => !invNames.has(n));
    if (miss.length) { return finish({ ok: false, error: 'missing_inventory', missing: miss }); }

    const targets = genTargets(x0, z0, SIZE, NCOLORS, PATTERN);
    log('targets', targets.length, 'colors', NCOLORS, 'pattern', PATTERN);

    const { createBlockHandlers } = require('../handlers/blocks');
    const { createInventoryHandlers } = require('../handlers/inventory');
    const { createMovementHandlers } = require('../handlers/movement');
    const { createPrinterHandlers } = require('../handlers/printer');
    const blockHandlers = createBlockHandlers(bot);
    // 包裹 place_block 计时/计数
    const _pb = blockHandlers.place_block.bind(blockHandlers);
    blockHandlers.place_block = async (args) => { const t = Date.now(); try { return await _pb(args); } finally { placeTimeMs += Date.now() - t; placeCount++; } };
    const inventoryHandlers = createInventoryHandlers(bot, { broadcast: () => {}, createEvent: (e, d) => ({ e, d }) });
    // 天花板探针：MB_FASTSELECT=1 时用「无 500ms Via 保护延迟」的快速切换（仅测上限，不改生产）
    if (process.env.MB_FASTSELECT === '1' && inventoryHandlers && inventoryHandlers.select_hotbar_item) {
      const clean = (s) => String(s).replace(/^minecraft:/, '');
      inventoryHandlers.select_hotbar_item = async ({ item_type }) => {
        const items = bot.inventory.items();
        const match = items.find((it) => clean(it.name) === clean(item_type) || clean(it.type) === clean(item_type));
        if (!match) return { success: false, error: `Item ${item_type} not found in inventory` };
        if (match.slot >= 36 && match.slot <= 44) { bot.setQuickBarSlot(match.slot - 36); return { success: true, slot: match.slot - 36, item: { name: match.name, count: match.count } }; }
        try { await bot.equip(match.type, 'hand'); return { success: true, item: { name: match.name, count: match.count }, equipped_from_inventory: true }; } catch (e) { return { success: false, error: e.message }; }
      };
    }
    const rawMovement = createMovementHandlers(bot);

    async function directMove({ x, y, z, max_offset = 1, timeout_ms = 8000 }) {
      const t = Date.now();
      moveCount++;
      const deadline = Date.now() + Math.min(timeout_ms || 8000, 8000);
      try { await bot.lookAt(new Vec3(x + 0.5, bot.entity.position.y, z + 0.5), true); } catch (e) {}
      bot.setControlState('forward', true);
      let ok = false; let last = { x: bot.entity.position.x, z: bot.entity.position.z }; let still = 0, relook = 0;
      while (Date.now() < deadline) {
        await wait(40);
        const q = bot.entity.position;
        if (PLAT && (q.x < PLAT.xmin - 1 || q.x > PLAT.xmax + 1 || q.z < PLAT.zmin - 1 || q.z > PLAT.zmax + 1)) break;
        const d = Math.hypot(q.x - (x + 0.5), q.z - (z + 0.5));
        if (d < 0.7) { ok = true; break; }
        if (++relook >= 6) { relook = 0; try { await bot.lookAt(new Vec3(x + 0.5, bot.entity.position.y, z + 0.5), true); } catch (e) {} }
        const moved = Math.hypot(q.x - last.x, q.z - last.z);
        if (moved < 0.05) { still++; if (still === 3 || still === 10) { bot.setControlState('jump', true); await wait(140); bot.setControlState('jump', false); } if (still >= 26) break; } else still = 0;
        last = { x: q.x, z: q.z };
      }
      bot.setControlState('forward', false);
      moveTimeMs += Date.now() - t;
      return { success: ok, position: bot.entity.position };
    }
    const movementHandlers = { ...rawMovement, move_to: async (params) => await directMove(params) };
    handlers = createPrinterHandlers(bot, { blockHandlers, inventoryHandlers, movementHandlers, broadcast: () => {}, createEvent: (e, d) => ({ e, d }) });

    const cfg = {
      verify: VERIFY, controlFacing: CONTROLFACING, reconcileOnStart: false,
      bandRadius: R, bandStep: STEP, bandMargin: 0,
      batchVerify: true, blocksPerTick: BPT, batchSize: BATCH, tickIntervalMs: TICK, placeIntervalMs: PLACEINT,
      fastLook: FASTLOOK, referenceAware: true, safeMode: false,
      verifyPollMs: VERIFYPOLL, verifyDelayMs: VERIFYD, verifyTimeoutMs: VERIFYTO,
      stallTimeoutMs: 60000, stallAction: 'skip',
      stripSweep: true, stripBandAxis: BANDAXIS, stripStandOffset: STANDOFF,
      stripAdvance: ADVANCE, stripMoveTimeoutMs: (MOVETO > 0 ? MOVETO : 10000), autoAdvance: false,
    };
    log('cfg', JSON.stringify(cfg));
    const lr = await handlers.methods.printer_load_job({ name: `tune-${LABEL}`, targets, commit: true, config: cfg });
    if (!lr || !lr.success) { log('LOAD_FAIL', JSON.stringify(lr)); return finish({ ok: false, error: 'load_fail', lr }); }

    _lastSample = { x: bot.entity.position.x, z: bot.entity.position.z };
    _monTimer = setInterval(() => { try { const q = bot.entity.position; if (_lastSample) moveDist += Math.hypot(q.x - _lastSample.x, q.z - _lastSample.z); _lastSample = { x: q.x, z: q.z }; } catch (e) {} }, 100);

    const t0 = Date.now();
    readTimeMs = 0; readCount = 0;
    const sr = await handlers.methods.printer_start({});
    if (!sr || !sr.success) { log('START_FAIL', JSON.stringify(sr)); return finish({ ok: false, error: 'start_fail', sr }); }
    let st = null;
    const deadline = Date.now() + 600000;
    while (Date.now() < deadline) {
      const r = await handlers.methods.printer_status({}); st = r.status;
      if (st && (st.state === 'completed' || st.state === 'stopped' || st.state === 'failed' || st.remaining === 0)) break;
      await wait(150);
    }
    const elapsedMs = Date.now() - t0;
    if (_monTimer) { clearInterval(_monTimer); _monTimer = null; }
    await handlers.methods.printer_stop({});
    await wait(700);

    let matched = 0; const mism = [];
    for (const t of targets) { const b = pr(t[0], t[1], t[2]); if (b && normId(b.n) === normId(t[3])) matched++; else if (mism.length < 8) mism.push({ pos: [t[0], t[1], t[2]], expect: t[3], actual: b && b.n }); }

    const nonMoveNonPlaceMs = Math.max(0, elapsedMs - moveTimeMs - placeTimeMs);
    const out = {
      ok: true, label: LABEL, size: SIZE, colors: NCOLORS, pattern: PATTERN,
      R, step: STEP, bandAxis: BANDAXIS, standOffset: STANDOFF, advance: ADVANCE, moveto: MOVETO,
      bpt: BPT, batch: BATCH, tick: TICK, placeInterval: PLACEINT, verify: VERIFY, verifyPoll: VERIFYPOLL, verifyD: VERIFYD, verifyTo: VERIFYTO, fastLook: FASTLOOK, controlFacing: CONTROLFACING,
      site: SITE, total: targets.length, verified: matched, verifiedTotal: targets.length,
      successRate: Number((matched / targets.length).toFixed(4)),
      elapsedMs, ratePerSec: Number((matched / (elapsedMs / 1000)).toFixed(3)),
      moveCount, moveDist: Number(moveDist.toFixed(1)),
      moveTimeMs, placeTimeMs, nonMoveNonPlaceMs, placeCount,
      readTimeMs, readCount,
      movePct: Number((moveTimeMs / elapsedMs * 100).toFixed(1)),
      placePct: Number((placeTimeMs / elapsedMs * 100).toFixed(1)),
      readPct: Number((readTimeMs / elapsedMs * 100).toFixed(1)),
      otherPct: Number((nonMoveNonPlaceMs / elapsedMs * 100).toFixed(1)),
      engine: st && { state: st.state, done: st.done, skipped: st.skipped, failed: st.failed, remaining: st.remaining, strips_total: st.strips_total, strips_done: st.strips_done, stats: st.stats },
      mismatches: mism,
    };
    log('RESULT_OBJ', JSON.stringify(out));
    return finish(out);
  } catch (e) {
    log('EXC', e.message, e.stack);
    return finish({ ok: false, error: 'exception:' + e.message });
  }
});
setTimeout(() => { log('TIMEOUT_GLOBAL'); finish({ ok: false, error: 'timeout' }); }, 600000);
