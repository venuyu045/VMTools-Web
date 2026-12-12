'use strict';
/**
 * probe_strip_sweep_bench.js — 条带扫掠 S 型 / greedy / band 三策略真机对比探针
 *   （Pumpkin 原生 26.3 直连 :25565，N×N 多色交错平面）
 *
 * 与 probe_multicolor_bench.js 的关系：同一套真机场景 + 同一移动原语（direct 直走，撞墙跳一格），
 * 额外支持 strip_sweep 模式（引擎自主沿中线推进），用于「真机有条带扫掠 vs 排序策略」对比。
 *
 * 用法：
 *   node printer/probe_strip_sweep_bench.js <strip|greedy|band> <size> <colors> [label]
 *   例： node printer/probe_strip_sweep_bench.js strip  16 8 strip_r4_s9
 *        node printer/probe_strip_sweep_bench.js greedy 16 8 greedy
 *        node printer/probe_strip_sweep_bench.js band   16 8 band_r4_s9
 *
 * 环境变量（条带参数）：
 *   MB_R=4         水平半径 R（带宽 W=2R+1）
 *   MB_STEP=9      带间距 step（默认 2R+1；可 2R 留 1 格重叠）
 *   MB_BANDAXIS=auto  分带轴 auto|x|z（auto：较长边作行走轴、较短边作分带轴）
 *   MB_STAND_OFFSET=1 站立面：bot 脚 y=buildY+offset（1=站画层顶，0=站画层同层靠平台）
 *   MB_ADVANCE=0   每步前进格数（0=自动 min(R,3)）
 *
 * 输出最后一行：RESULT {json}（含 elapsedMs / 块/s / moveCount / moveDist / verified/total /
 *               engine.stats / strips / bands / mismatches）
 */
const MFDIR = '/workspace/VMTools-Web/vmtools-next/mineflayer-bots/node_modules';
const mfVersion = require(MFDIR + '/mineflayer/lib/version');
if (!mfVersion.testedVersions.includes('26.1')) mfVersion.testedVersions.push('26.1');
mfVersion.latestSupportedVersion = mfVersion.testedVersions[mfVersion.testedVersions.length - 1];
const mineflayer = require(MFDIR + '/mineflayer');
const { Vec3 } = require(MFDIR + '/vec3');
const { normId } = require('./schematic');

const MODE = process.argv[2] || 'strip';           // strip | greedy | band
const SIZE = Math.max(4, parseInt(process.argv[3] || '16', 10));
const NCOLORS = Math.max(1, parseInt(process.argv[4] || '8', 10));
const LABEL = process.argv[5] || `${MODE}_size${SIZE}_c${NCOLORS}`;
const R = Math.max(1, parseInt(process.env.MB_R || '4', 10));
const STEP = (process.env.MB_STEP == null || process.env.MB_STEP === '' ) ? null : parseInt(process.env.MB_STEP, 10);
const BANDAXIS = process.env.MB_BANDAXIS || 'auto';
const STANDOFF = process.env.MB_STAND_OFFSET == null ? 1 : parseInt(process.env.MB_STAND_OFFSET, 10);
const ADVANCE = parseInt(process.env.MB_ADVANCE || '0', 10);
const MOVETO = parseInt(process.env.MB_MOVETO || '0', 10);

const log = (...a) => console.log('[sbench]', ...a);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const rnd = Math.floor(Math.random() * 1e6);
const botName = 'MB' + rnd;

const bot = mineflayer.createBot({ host: '127.0.0.1', port: 25565, username: botName, auth: 'offline', version: '26.3' });
bot.on('kicked', (r) => log('KICKED', JSON.stringify(r)));
bot.on('error', (e) => log('ERR', e.message));
const pr = (x, y, z) => { const b = bot.blockAt(new Vec3(x, y, z)); return b ? { n: b.name, ...b.getProperties() } : null; };

const PALETTE = [
  'white_concrete', 'orange_concrete', 'magenta_concrete', 'light_blue_concrete',
  'yellow_concrete', 'lime_concrete', 'pink_concrete', 'gray_concrete',
  'red_concrete', 'green_concrete', 'blue_concrete', 'black_concrete',
];

let SITE = null, handlers = null, PLAT = null;
let started = false;
let moveCount = 0;
let moveDist = 0;
let _monTimer = null, _lastSample = null;

bot.on('spawn', async () => {
  if (started) return;
  started = true;
  try {
    await wait(1500);
    bot.chat('/op ' + botName); await wait(1200);
    bot.chat('/op ' + botName); await wait(800);

    const p = bot.entity.position;
    // 多 bot 专用：用环境变量强制显式、不相交站点偏移（默认退回单 bot 行为）
    const sy = parseInt(process.env.MB_SY || '96', 10);
    const pad = 6;
    const dx = parseInt(process.env.MB_DX || '24', 10);
    const dz = parseInt(process.env.MB_DZ || '24', 10);
    const sx = Math.floor(p.x) + dx;
    const sz = Math.floor(p.z) + dz;
    SITE = { sx, sy, sz, size: SIZE };
    log('spawn', p.x.toFixed(1), p.y.toFixed(1), p.z.toFixed(1), 'SITE', JSON.stringify(SITE), 'MODE', MODE);

    // 1) 平台（比建造区大 pad 一圈）+ 清空建造区上方
    const h = Math.floor(SIZE / 2);
    const x0 = sx - h, x1 = sx - h + SIZE - 1;
    const z0 = sz - h, z1 = sz - h + SIZE - 1;
    bot.chat(`/fill ${x0 - pad} ${sy - 1} ${z0 - pad} ${x1 + pad} ${sy - 1} ${z1 + pad} minecraft:stone`);
    await wait(1200);
    bot.chat(`/fill ${x0 - pad} ${sy} ${z0 - pad} ${x1 + pad} ${sy + 4} ${z1 + pad} minecraft:air`);
    await wait(1000);
    PLAT = { xmin: x0 - pad + 1, xmax: x1 + pad - 1, zmin: z0 - pad + 1, zmax: z1 + pad - 1 };
    const plat = pr(sx, sy - 1, sz);
    if (!plat || plat.n !== 'stone') { log('SETUP_FAIL platform', JSON.stringify(plat)); return finish({ ok: false, error: 'platform_unreadable' }); }

    // 2) 站到建造区边缘外（x0-2），落地
    bot.chat(`/tp ${botName} ${x0 - 2} ${sy} ${sz}`);
    await wait(2500);
    let bp = bot.entity.position;
    if (Math.abs(bp.y - sy) > 1.5) { bot.chat(`/tp ${botName} ${x0 - 2} ${sy} ${sz}`); await wait(2500); bp = bot.entity.position; }
    if (Math.abs(bp.y - sy) > 1.5) { log('SETUP_FAIL fell', bp.y); return finish({ ok: false, error: 'fell_off_platform' }); }
    log('stand pos', bp.x.toFixed(1), bp.y.toFixed(1), bp.z.toFixed(1));

    // 3) 发料：每种颜色 64
    const colors = PALETTE.slice(0, NCOLORS);
    for (const c of colors) {
      let ok = false;
      for (let a = 0; a < 5 && !ok; a++) {
        bot.chat(`/give ${botName} minecraft:${c} 64`); await wait(700);
        ok = bot.inventory.items().some((x) => x.name === c && (x.count || 0) > 0);
      }
      if (!ok) log('GIVE_FAIL', c);
    }
    const invNames = new Set(bot.inventory.items().map((i) => i.name));
    const miss = colors.filter((n) => !invNames.has(n));
    if (miss.length) { log('SETUP_FAIL missing', JSON.stringify(miss)); return finish({ ok: false, error: 'missing_inventory', missing: miss }); }
    log('inv', bot.inventory.items().map((i) => i.name + 'x' + i.count).join(','));

    // 4) 构造多色平面 targets（交错伪随机图案）
    const targets = [];
    for (let dx = 0; dx < SIZE; dx++) {
      for (let dz = 0; dz < SIZE; dz++) {
        const ci = ((dx * 3 + dz * 7 + ((dx >> 1) * (dz >> 1))) % NCOLORS + NCOLORS) % NCOLORS;
        targets.push([x0 + dx, sy, z0 + dz, 'minecraft:' + colors[ci]]);
      }
    }
    log('targets', targets.length, 'colors', NCOLORS, 'layout', `${SIZE}x${SIZE}`);

    // 5) handlers
    const { createBlockHandlers } = require('../handlers/blocks');
    const { createInventoryHandlers } = require('../handlers/inventory');
    const { createMovementHandlers } = require('../handlers/movement');
    const { createPrinterHandlers } = require('../handlers/printer');
    const blockHandlers = createBlockHandlers(bot);
    const inventoryHandlers = createInventoryHandlers(bot, { broadcast: () => {}, createEvent: (e, d) => ({ e, d }) });
    const rawMovement = createMovementHandlers(bot);

    // 统一移动原语：平坦平台上「直走 + 撞墙跳一格」，greedy/band 的 autoAdvance 与 strip 的
    // 沿中线推进都用它 → 三策略只差「推进组织方式」，move 原语一致，对比公平。
    async function directMove({ x, y, z, max_offset = 1, timeout_ms = 8000 }) {
      moveCount++;
      const deadline = Date.now() + Math.min(timeout_ms || 8000, 8000);
      try { await bot.lookAt(new Vec3(x + 0.5, bot.entity.position.y, z + 0.5), true); } catch (e) {}
      bot.setControlState('forward', true);
      let ok = false;
      let last = { x: bot.entity.position.x, z: bot.entity.position.z };
      let still = 0, relook = 0;
      while (Date.now() < deadline) {
        await wait(40);
        const p = bot.entity.position;
        if (PLAT && (p.x < PLAT.xmin - 1 || p.x > PLAT.xmax + 1 || p.z < PLAT.zmin - 1 || p.z > PLAT.zmax + 1)) break;
        const d = Math.hypot(p.x - (x + 0.5), p.z - (z + 0.5));
        if (d < 0.7) { ok = true; break; }
        // 每隔 ~240ms 重新对准方向，减少窄带上的横向漂移（漂出 9 格宽带会掉下平台）
        if (++relook >= 6) { relook = 0; try { await bot.lookAt(new Vec3(x + 0.5, bot.entity.position.y, z + 0.5), true); } catch (e) {} }
        const moved = Math.hypot(p.x - last.x, p.z - last.z);
        if (moved < 0.05) {
          still++;
          // 撞到刚铺的画层：跳一格踩上去（jump 按住 + 持续前进）
          if (still === 3 || still === 10) { bot.setControlState('jump', true); await wait(140); bot.setControlState('jump', false); }
          if (still >= 26) break;   // ~1s 仍未动 → 放弃该段
        } else still = 0;
        last = { x: p.x, z: p.z };
      }
      bot.setControlState('forward', false);
      return { success: ok, position: bot.entity.position };
    }
    const movementHandlers = {
      ...rawMovement,
      move_to: async (params) => { return await directMove(params); },
    };
    handlers = createPrinterHandlers(bot, { blockHandlers, inventoryHandlers, movementHandlers, broadcast: () => {}, createEvent: (e, d) => ({ e, d }) });

    // 6) 引擎配置
    const base = {
      verify: true, controlFacing: true, reconcileOnStart: false,
      bandRadius: R, bandStep: STEP, bandMargin: 0,
      batchVerify: true, blocksPerTick: 32, tickIntervalMs: 10,
      fastLook: true, referenceAware: true, safeMode: false,
      stallTimeoutMs: 60000, stallAction: 'skip',
    };
    let cfg;
    if (MODE === 'strip') {
      cfg = { ...base, stripSweep: true, stripBandAxis: BANDAXIS, stripStandOffset: STANDOFF, stripAdvance: ADVANCE, stripMoveTimeoutMs: (MOVETO > 0 ? MOVETO : 10000), autoAdvance: false };
    } else if (MODE === 'greedy') {
      cfg = { ...base, bandScan: false, autoAdvance: true };
    } else {
      cfg = { ...base, bandScan: true, autoAdvance: true };
    }
    log('cfg', JSON.stringify(cfg));

    const lr = await handlers.methods.printer_load_job({ name: `sbench-${LABEL}`, targets, commit: true, config: cfg });
    if (!lr || !lr.success) { log('LOAD_FAIL', JSON.stringify(lr)); return finish({ ok: false, error: 'load_fail', lr }); }

    // 7) 移动距离监控（每 100ms 采样位置累计水平位移）
    _lastSample = { x: bot.entity.position.x, z: bot.entity.position.z };
    _monTimer = setInterval(() => {
      try {
        const q = bot.entity.position;
        if (_lastSample) moveDist += Math.hypot(q.x - _lastSample.x, q.z - _lastSample.z);
        _lastSample = { x: q.x, z: q.z };
      } catch (e) {}
    }, 100);

    const t0 = Date.now();
    const sr = await handlers.methods.printer_start({});
    if (!sr || !sr.success) { log('START_FAIL', JSON.stringify(sr)); return finish({ ok: false, error: 'start_fail', sr }); }
    let st = null;
    const deadline = Date.now() + 600000;
    while (Date.now() < deadline) {
      const r = await handlers.methods.printer_status({});
      st = r.status;
      if (st && (st.state === 'completed' || st.state === 'stopped' || st.state === 'failed' || (st.remaining === 0))) break;
      await wait(200);
    }
    const elapsedMs = Date.now() - t0;
    if (_monTimer) { clearInterval(_monTimer); _monTimer = null; }
    await handlers.methods.printer_stop({});
    await wait(700);

    const check = verifyTargets(targets);
    const out = {
      ok: true, label: LABEL, mode: MODE, size: SIZE, colors: NCOLORS,
      R, step: STEP, bandAxis: BANDAXIS, standOffset: STANDOFF, advance: ADVANCE,
      total: targets.length, verified: check.matched, verifiedTotal: check.total,
      successRate: Number((check.matched / check.total).toFixed(4)),
      ratePerSec: Number((check.matched / (elapsedMs / 1000)).toFixed(3)),
      elapsedMs, moveCount, moveDist: Number(moveDist.toFixed(1)),
      engine: st && { state: st.state, done: st.done, skipped: st.skipped, failed: st.failed, remaining: st.remaining,
                      strips_total: st.strips_total, strips_done: st.strips_done, bands_total: st.bands_total, bands_done: st.bands_done },
      stats: st && st.stats,
      mismatches: check.mismatches.slice(0, 10),
    };
    log('RESULT_OBJ', JSON.stringify(out));
    return finish(out);
  } catch (e) {
    log('EXC', e.message, e.stack);
    return finish({ ok: false, error: 'exception:' + e.message });
  }
});

function verifyTargets(targets) {
  let matched = 0; const mismatches = [];
  for (const t of targets) {
    const [x, y, z, block] = t;
    const b = pr(x, y, z);
    const ok = b && normId(b.n) === normId(block);
    if (ok) matched++; else if (mismatches.length < 10) mismatches.push({ pos: [x, y, z], expect: block, actual: b && b.n });
  }
  return { matched, total: targets.length, mismatches };
}

let finished = false;
function finish(out) {
  if (finished) return; finished = true;
  if (_monTimer) { try { clearInterval(_monTimer); } catch (e) {} }
  console.log('RESULT ' + JSON.stringify(out));
  setTimeout(async () => { try { if (handlers) await handlers.cleanup(); } catch (e) {} try { bot.quit(); } catch (e) {} process.exit(0); }, 400);
}
setTimeout(() => { log('TIMEOUT_GLOBAL'); finish({ ok: false, error: 'timeout' }); }, 600000);
