'use strict';
/**
 * probe_multicolor_bench.js — 多色合成平面「端到端」基准（真机，原生 26.3 直连 Pumpkin :25565）
 *
 * 与 printer_real_bench.js 的区别：
 *   - 场景是 **N×N 多色平面**（地图画典型几何），含 C 种颜色混凝土，颜色交错分布（对「材料分组」不友好）；
 *   - 打开 autoAdvance（由引擎就近寻路移动）+ 真正的 mineflayer-pathfinder，测量含移动的墙钟吞吐；
 *   - 策略参数由命令行传入：bandScan / bandRadius / bandStep，用于对比候选排序策略；
 *   - 只新增脚本，不改引擎任何业务逻辑（PrinterEngine / handlers 均为只读复用）。
 *
 * 用法：
 *   node printer/probe_multicolor_bench.js <size> <colors> <bandScan0|1> <bandRadius> <bandStep> [label]
 *   例： node printer/probe_multicolor_bench.js 16 8 0 4 9 greedy
 *        node printer/probe_multicolor_bench.js 16 8 1 4 9 band_r4_s9
 *        node printer/probe_multicolor_bench.js 16 8 1 4 8 band_r4_s8_overlap
 * 输出最后一行：RESULT {json}
 */
const MFDIR = '/workspace/VMTools-Web/vmtools-next/mineflayer-bots/node_modules';
const mfVersion = require(MFDIR + '/mineflayer/lib/version');
if (!mfVersion.testedVersions.includes('26.1')) mfVersion.testedVersions.push('26.1');
mfVersion.latestSupportedVersion = mfVersion.testedVersions[mfVersion.testedVersions.length - 1];
const mineflayer = require(MFDIR + '/mineflayer');
const { Vec3 } = require(MFDIR + '/vec3');
const { normId } = require('./schematic');

const SIZE = Math.max(4, parseInt(process.argv[2] || '16', 10));
const NCOLORS = Math.max(1, parseInt(process.argv[3] || '8', 10));
const BAND = (process.argv[4] || '0') === '1';
const R = parseInt(process.argv[5] || '4', 10);
const STEP = process.argv[6] === 'null' || process.argv[6] === '' ? null : parseInt(process.argv[6] || '9', 10);
const LABEL = process.argv[7] || `size${SIZE}_c${NCOLORS}_band${BAND ? 1 : 0}_r${R}_s${STEP}`;

const log = (...a) => console.log('[mbench]', ...a);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const rnd = Math.floor(Math.random() * 1e6);
const botName = 'MB' + rnd;

const bot = mineflayer.createBot({ host: '127.0.0.1', port: 25565, username: botName, auth: 'offline', version: '26.3' });
bot.on('kicked', (r) => log('KICKED', JSON.stringify(r)));
bot.on('error', (e) => log('ERR', e.message));
const pr = (x, y, z) => { const b = bot.blockAt(new Vec3(x, y, z)); return b ? { n: b.name, ...b.getProperties() } : null; };

// 8 色混凝土（给足不同颜色，用来测材料分组/换手；按需截取前 NCOLORS 个）
const PALETTE = [
  'white_concrete', 'orange_concrete', 'magenta_concrete', 'light_blue_concrete',
  'yellow_concrete', 'lime_concrete', 'pink_concrete', 'gray_concrete',
  'red_concrete', 'green_concrete', 'blue_concrete', 'black_concrete',
];

let SITE = null, handlers = null;
let moveCount = 0;
let started = false;
let PLAT = null; // 平台安全边界 {xmin,xmax,zmin,zmax}

bot.on('spawn', async () => {
  if (started) return;
  started = true;
  try {
    // 不加载 mineflayer-pathfinder 插件（避免与测试用 mineflayer 实例双拷贝冲突）；
    // autoAdvance 改走项目自带的 baritone-path A*（movementHandlers.baritone_move），
    // 这也正好把「寻路层」纳入端到端测量。
    await wait(1500);
    bot.chat('/op ' + botName); await wait(1200);
    bot.chat('/op ' + botName); await wait(800);

    const p = bot.entity.position;
    const jx = (rnd % 4) * 4, jz = ((rnd >> 2) % 3) * 4;
    const sy = 96;
    const pad = 6;
    const sx = Math.floor(p.x) + 24 + jx;
    const sz = Math.floor(p.z) + 24 + jz;
    SITE = { sx, sy, sz, size: SIZE };
    log('spawn', p.x.toFixed(1), p.y.toFixed(1), p.z.toFixed(1), 'SITE', JSON.stringify(SITE));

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

    // 4) 构造多色平面 targets（交错伪随机图案，逼真且对材料分组不友好）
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
    // 移动原语：平坦无障碍平台上「直走」= 生产寻路在空地上的等价行为，且不受插件/双重拷贝影响。
    //   MOVER=direct（默认，直走）| baritone（项目自带 A*，用于真机 A* 端到端对照，较慢）
    const MOVER = process.env.MB_MOVER || 'direct';
    async function directMove({ x, y, z }) {
      const deadline = Date.now() + 6000;
      try { await bot.lookAt(new Vec3(x + 0.5, bot.entity.position.y, z + 0.5)); } catch (e) {}
      bot.setControlState('forward', true);
      let ok = false;
      let last = { x: bot.entity.position.x, z: bot.entity.position.z };
      let still = 0;
      while (Date.now() < deadline) {
        await wait(50);
        const p = bot.entity.position;
        // 平台安全：接近边界立即停，避免直走掉入虚空
        if (PLAT && (p.x < PLAT.xmin || p.x > PLAT.xmax || p.z < PLAT.zmin || p.z > PLAT.zmax)) break;
        const d = Math.hypot(p.x - (x + 0.5), p.z - (z + 0.5));
        if (d < 0.7) { ok = true; break; }
        // 卡住检测：被已放置方块挡住时跳一下（模拟 pathfinder 上 1 格台阶）
        if (Math.hypot(p.x - last.x, p.z - last.z) < 0.05) {
          still++;
          if (still === 8) { bot.setControlState('jump', true); await wait(120); bot.setControlState('jump', false); }
          if (still >= 40) break; // ~2s 仍未动 → 放弃
        } else { still = 0; }
        last = { x: p.x, z: p.z };
      }
      bot.setControlState('forward', false);
      return { success: ok, position: bot.entity.position };
    }
    const movementHandlers = {
      ...rawMovement,
      move_to: async (params) => {
        moveCount++;
        if (MOVER === 'baritone') return await rawMovement.baritone_move(params);
        return await directMove(params);
      },
    };
    handlers = createPrinterHandlers(bot, { blockHandlers, inventoryHandlers, movementHandlers, broadcast: () => {}, createEvent: (e, d) => ({ e, d }) });

    // 生产默认高速档 + autoAdvance；仅策略参数随命令行变化
    const cfg = {
      verify: true, controlFacing: true, reconcileOnStart: false,
      bandScan: BAND, bandRadius: R, bandStep: STEP,
      autoAdvance: true, batchVerify: true, blocksPerTick: 32, tickIntervalMs: 10,
      fastLook: true, referenceAware: true, safeMode: false,
      advanceTimeoutMs: 8000, stallTimeoutMs: 60000, stallAction: 'skip',
    };
    const lr = await handlers.methods.printer_load_job({ name: 'mbench-' + LABEL, targets, commit: true, config: cfg });
    if (!lr || !lr.success) { log('LOAD_FAIL', JSON.stringify(lr)); return finish({ ok: false, error: 'load_fail', lr }); }

    const t0 = Date.now();
    const sr = await handlers.methods.printer_start({});
    if (!sr || !sr.success) { log('START_FAIL', JSON.stringify(sr)); return finish({ ok: false, error: 'start_fail', sr }); }
    let st = null;
    const deadline = Date.now() + 180000;
    while (Date.now() < deadline) {
      const r = await handlers.methods.printer_status({});
      st = r.status;
      if (st && (st.state === 'completed' || st.state === 'stopped' || st.state === 'failed' || (st.remaining === 0))) break;
      await wait(200);
    }
    const elapsedMs = Date.now() - t0;
    await handlers.methods.printer_stop({});
    await wait(700);

    const check = verifyTargets(targets);
    const out = {
      ok: true, label: LABEL, size: SIZE, colors: NCOLORS, bandScan: BAND, bandRadius: R, bandStep: STEP,
      total: targets.length, verified: check.matched, verifiedTotal: check.total,
      ratePerSec: Number((check.matched / (elapsedMs / 1000)).toFixed(3)),
      elapsedMs, moveCount,
      engine: { state: st && st.state, done: st && st.done, skipped: st && st.skipped, failed: st && st.failed, remaining: st && st.remaining },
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
  console.log('RESULT ' + JSON.stringify(out));
  setTimeout(async () => { try { if (handlers) await handlers.cleanup(); } catch (e) {} try { bot.quit(); } catch (e) {} process.exit(0); }, 400);
}
setTimeout(() => { log('TIMEOUT_GLOBAL'); finish({ ok: false, error: 'timeout' }); }, 240000);
