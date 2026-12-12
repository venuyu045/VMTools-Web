'use strict';
/**
 * printer_real_bench.js — 打印机「真机」对照基准（原生 26.3 直连 Mineflayer bot → Pumpkin :25565）
 *
 * 用途：在同一台真机测试服上，用「同一场景、同数量方块」对比
 *   - old : 复现改动前行为（楼梯 face=AUTO/不转头；校验固定 120ms×3）
 *   - new : 改动后行为（楼梯 half→点击面 + facing→bot.look；校验本地缓存轮询 8ms，300ms 超时）
 * 记录：成功率（独立读服务器方块状态复核）+ 耗时（墙钟）。
 *
 * 运行： node printer/printer_real_bench.js <scenario> <mode>
 *   scenario: stone | slab | stairs | cal
 *   mode:     new | old
 * 输出最后一行： RESULT {json}
 */
const MFDIR = '/workspace/VMTools-Web/vmtools-next/mineflayer-bots/node_modules';
const mfVersion = require(MFDIR + '/mineflayer/lib/version');
if (!mfVersion.testedVersions.includes('26.1')) mfVersion.testedVersions.push('26.1');
mfVersion.latestSupportedVersion = mfVersion.testedVersions[mfVersion.testedVersions.length - 1];
const mineflayer = require(MFDIR + '/mineflayer');
const { Vec3 } = require(MFDIR + '/vec3');
const { normId } = require('./schematic');

const scenario = process.argv[2] || 'stone';
const mode = process.argv[3] || 'new';
const log = (...a) => console.log('[bench]', ...a);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const rnd = Math.floor(Math.random() * 1e6);
const botName = 'PB' + rnd;

// 2026-12-11 起：原生 26.3 直连 Pumpkin :25565（不再经 ViaProxy）
const bot = mineflayer.createBot({ host: '127.0.0.1', port: 25565, username: botName, auth: 'offline', version: '26.3' });
const chats = []; bot.on('message', (m) => chats.push(m.toString()));
bot.on('kicked', (r) => log('KICKED', JSON.stringify(r)));
bot.on('error', (e) => log('ERR', e.message));
const nm = (x, y, z) => { const b = bot.blockAt(new Vec3(x, y, z)); return b ? b.name : 'NULL'; };
const pr = (x, y, z) => { const b = bot.blockAt(new Vec3(x, y, z)); return b ? { n: b.name, ...b.getProperties() } : null; };

async function waitRead(x, y, z, pred, timeoutMs) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    const b = pr(x, y, z);
    if (b && pred(b)) return b;
    await wait(300);
  }
  return pr(x, y, z);
}

function yawToFacingArr() {
  const PI = Math.PI;
  return [
    { yaw: 0, name: 'south' },
    { yaw: PI / 2, name: 'west' },
    { yaw: PI, name: 'north' },
    { yaw: -PI / 2, name: 'east' },
  ];
}

// 用真实 handlers 构造 printer（与生产一致）
const { createBlockHandlers } = require('../handlers/blocks');
const { createInventoryHandlers } = require('../handlers/inventory');
const { createMovementHandlers } = require('../handlers/movement');
const { createPrinterHandlers } = require('../handlers/printer');

let SITE = null;
let handlers = null;
let cfg = null;

bot.on('spawn', async () => {
  try {
    await wait(1800);
    // 先自封 op（Pumpkin default_op_level=4，可自 op）：否则出生点 16 格保护会阻止放置/填充
    bot.chat('/op ' + botName);
    await wait(1500);
    bot.chat('/op ' + botName); // 幂等重发，确保 op 已生效（首条偶发被吞）
    await wait(1000);
    const p = bot.entity.position;
    // 选出生点外 >16 格（避开 spawn_protection 拦右键放置）、仍在初始视距内（区块可同步）的位点，
    // 并按运行号做抖动，避免复用上一轮遗留结构。
    const jx = (rnd % 4) * 4, jz = ((rnd >> 2) % 3) * 4;
    const sy = 96;
    const sx = Math.floor(p.x) + 22 + jx;
    const sz = Math.floor(p.z) + 22 + jz;
    SITE = { sx, sy, sz };
    log('spawn', p.x.toFixed(1), p.y.toFixed(1), p.z.toFixed(1), 'SITE', JSON.stringify(SITE));

    // 1) 平台 + 清空（幂等）
    bot.chat(`/fill ${sx - 8} ${sy - 1} ${sz - 8} ${sx + 8} ${sy - 1} ${sz + 8} minecraft:stone`);
    await wait(1200);
    bot.chat(`/fill ${sx - 8} ${sy} ${sz - 8} ${sx + 8} ${sy + 8} ${sz + 8} minecraft:air`);
    await wait(1000);
    const plat = await waitRead(sx, sy - 1, sz, (b) => b.n === 'stone', 9000);
    log('platform center read=', JSON.stringify(plat));
    if (!plat || plat.n !== 'stone') {
      log('SETUP_FAIL platform not readable (client chunk sync?)');
      return finish({ ok: false, error: 'platform_unreadable' });
    }

    // 2) 站到平台上（sz-3 处），确认没掉下去
    bot.chat(`/tp ${botName} ${sx} ${sy} ${sz - 3}`);
    await wait(3000);
    let bp = bot.entity.position;
    if (Math.abs(bp.x - sx) > 1.5 || Math.abs(bp.z - (sz - 3)) > 1.5) {
      // 兜底：重发一次 tp（偶发首次未生效）
      bot.chat(`/tp ${botName} ${sx} ${sy} ${sz - 3}`);
      await wait(3000);
      bp = bot.entity.position;
    }
    log('stand pos', bp.x.toFixed(1), bp.y.toFixed(1), bp.z.toFixed(1));
    if (Math.abs(bp.y - sy) > 1.5) {
      log('SETUP_FAIL fell off (y=' + bp.y.toFixed(1) + ')');
      return finish({ ok: false, error: 'fell_off_platform' });
    }

    // 3) 发物品（逐条 give 并校验背包；Pumpkin 连续 give 偶发丢包，带重试）
    const wantItems = ['minecraft:stone', 'minecraft:oak_slab', 'minecraft:oak_stairs'];
    for (const it of wantItems) {
      const bare = it.replace('minecraft:', '');
      let okItem = false;
      for (let attempt = 0; attempt < 6 && !okItem; attempt++) {
        bot.chat(`/give ${botName} ${it} 64`);
        await wait(800);
        okItem = bot.inventory.items().some((x) => x.name === bare && (x.count || 0) > 0);
      }
      if (!okItem) log('GIVE_FAIL', it);
    }
    log('inv', bot.inventory.items().map((i) => i.name + 'x' + i.count).join(','));
    // 备料自检：缺料则直接判失败，避免把「缺料」误当成性能问题
    {
      const invNames = new Set(bot.inventory.items().map((i) => i.name));
      const need = scenario.startsWith('slab') ? ['oak_slab'] : (scenario === 'stairs' ? ['oak_stairs'] : ['stone']);
      const miss = need.filter((n) => !invNames.has(n));
      if (miss.length) { log('SETUP_FAIL missing_inventory', JSON.stringify(miss)); return finish({ ok: false, error: 'missing_inventory', missing: miss, inv: Array.from(invNames) }); }
    }

    // cal 场景：直接校准楼梯 yaw→facing
    if (scenario === 'cal') {
      const stairs = bot.inventory.items().find((i) => i.name === 'oak_stairs');
      if (stairs) await bot.equip(stairs, 'hand');
      await wait(300);
      const out = [];
      let i = 0;
      for (const { yaw, name } of yawToFacingArr()) {
        await bot.look(yaw, 0, true); await wait(300);
        const x = sx - 3 + 2 * i, y = sy, z = sz; i++; // 间隔 2 格，避免相邻楼梯自动变形/连角
        const rb = bot.blockAt(new Vec3(x, y - 1, z));
        try { await bot._genericPlace(rb, new Vec3(0, 1, 0), { swingArm: 'right', forceLook: 'ignore' }); } catch (e) { log('perr', e.message); }
        await wait(500);
        out.push({ lookYawDeg: Math.round(yaw * 180 / Math.PI), expectIfFacingEqualsLook: name, actual: pr(x, y, z) });
      }
      log('CAL_RESULT', JSON.stringify(out));
      return finish({ ok: true, cal: out });
    }

    // 4) 构造场景 targets
    const targets = buildTargets(SITE);
    log('targets', targets.length, JSON.stringify(targets));

    // 5) 用 printer handlers 跑引擎
    const blockHandlers = createBlockHandlers(bot);
    const inventoryHandlers = createInventoryHandlers(bot, { broadcast: () => {}, createEvent: (e, d) => ({ e, d }) });
    const movementHandlers = createMovementHandlers(bot);
    handlers = createPrinterHandlers(bot, {
      blockHandlers, inventoryHandlers, movementHandlers,
      broadcast: () => {}, createEvent: (e, d) => ({ e, d }),
    });

    if (mode === 'default') {
      // 2026-12-11：默认配置验证 —— 不覆盖 safeMode/batch/fastLook/bpt/tick，完全走 printer_engine DEFAULT_OPTIONS，
      // 用于证明「不改任何配置」真机默认即 ≥20 块/s。
      cfg = { verify: true, controlFacing: true, reconcileOnStart: false };
    } else {
    const isNew = mode !== 'old';
    cfg = {
      range: 4.5, blocksPerTick: 8, tickIntervalMs: 20, verify: true,
      reconcileOnStart: false, controlFacing: isNew,
      verifyPollMs: isNew ? 8 : 120,
      verifyTimeoutMs: isNew ? 300 : 360,
      // Phase3：old=逐块校验（复现改动前 6.2 块/s）；new/fast=批量流水线
      batchVerify: isNew,
      // bench 显式关掉 safeMode，避免把「限速」误当成性能上限；new 档单独开启以示保守档差异
      safeMode: false,
      // 参考就绪感知：墙/多层场景按「层」推进，避免客户端世界未同步导致垫块兜底（flat 不受影响）
      referenceAware: true,
    };
    if (mode === 'new') {
      // 保守档对照：开启 safeMode（每秒≤20 包），展示「真实服安全档」与「高速档」差异
      cfg.safeMode = true;
      cfg.safeModeMaxPacketsPerSec = 20;
    } else if (mode === 'fast') {
      // 高速档：关闭限速、放大批量/每 tick、缩短 tick —— 冲刺 ≥20 块/s
      cfg.batchSize = 16;
      cfg.blocksPerTick = 32;
      cfg.tickIntervalMs = 10;
      cfg.verifyTimeoutMs = 400;
      // 高速发 look 包：非朝向类跳过逐块 lookAt（每批一次 force look），单块 ~80ms→~1ms
      cfg.fastLook = true;
    }
    }
    const lr = await handlers.methods.printer_load_job({ name: 'bench-' + scenario, targets, commit: true, config: cfg });
    if (!lr || !lr.success) { log('LOAD_FAIL', JSON.stringify(lr)); return finish({ ok: false, error: 'load_fail', lr }); }

    const t0 = Date.now();
    const sr = await handlers.methods.printer_start({});
    if (!sr || !sr.success) { log('START_FAIL', JSON.stringify(sr)); return finish({ ok: false, error: 'start_fail', sr }); }
    let st = null;
    const deadline = Date.now() + 60000;
    while (Date.now() < deadline) {
      const r = await handlers.methods.printer_status({});
      st = r.status;
      if (st && (st.state === 'completed' || st.state === 'stopped' || (st.remaining === 0))) break;
      // 若长期无进展（无剩余可放且非运行）也退出
      await wait(200);
    }
    const elapsedMs = Date.now() - t0;
    await handlers.methods.printer_stop({});

    // 6) 独立读服务器方块复核（force_local=false，读到的即服务器同步状态）
    await wait(600);
    const check = verifyTargets(targets);
    const out = {
      ok: true, scenario, mode, total: targets.length,
      engine: { state: st && st.state, done: st && st.done, failed: st && st.failed, remaining: st && st.remaining },
      stats: st && st.stats,
      verified: check.matched, verifiedTotal: check.total, elapsedMs,
      ratePerSec: Number((check.matched / (elapsedMs / 1000)).toFixed(3)),
      mismatches: check.mismatches.slice(0, 20), cfg,
    };
    log('RESULT_OBJ', JSON.stringify(out));
    return finish(out);
  } catch (e) {
    log('EXC', e.message, e.stack);
    return finish({ ok: false, error: 'exception:' + e.message });
  }
});

function buildTargets(S) {
  const { sx, sy, sz } = S;
  const list = [];
  if (scenario === 'stone') {
    // 5 宽 × 3 高 墙，共 15 块
    for (let dx = -2; dx <= 2; dx++) {
      for (let dy = 0; dy <= 2; dy++) {
        list.push([sx + dx, sy + dy, sz, 'minecraft:stone']);
      }
    }
  } else if (scenario === 'slab') {
    // 5 块：3 底部 + 2 顶部（顶部需上方参考块，先放石头）——精度场景
    for (let dx = -2; dx <= 2; dx++) {
      const isTop = (dx === -2 || dx === 2);
      if (isTop) bot.chat(`/setblock ${sx + dx} ${sy + 1} ${sz} minecraft:stone`);
      list.push([sx + dx, sy, sz, 'minecraft:oak_slab', { type: isTop ? 'top' : 'bottom' }]);
    }
  } else if (scenario === 'slab_big') {
    // 15 块半砖平铺单层（5 宽 × 3 深，纯 bottom，参考=正下方平台）——半砖吞吐基准。
    //   必须平铺而非竖向叠放：竖向叠半砖会触发「双击合并成 double」语义，属另一套状态，不代表吞吐。
    for (let dx = -2; dx <= 2; dx++) {
      for (let rz = 0; rz <= 2; rz++) {
        list.push([sx + dx, sy, sz - rz, 'minecraft:oak_slab', { type: 'bottom' }]);
      }
    }
  } else if (scenario === 'stairs') {
    // 4 块底部楼梯（four facings） + 2 块顶部楼梯（带上方参考）
    const facings = ['south', 'north', 'east', 'west'];
    for (let i = 0; i < 4; i++) {
      list.push([sx - 2 + i, sy, sz, 'minecraft:oak_stairs', { facing: facings[i], half: 'bottom' }]);
    }
    const topFacings = ['south', 'east'];
    for (let i = 0; i < 2; i++) {
      bot.chat(`/setblock ${sx + i} ${sy + 2} ${sz} minecraft:stone`);
      list.push([sx + i, sy + 1, sz, 'minecraft:oak_stairs', { facing: topFacings[i], half: 'top' }]);
    }
  }
  return list;
}

function verifyTargets(targets) {
  let matched = 0; const mismatches = [];
  for (const t of targets) {
    const [x, y, z, block, state] = t;
    const b = pr(x, y, z);
    let ok = b && normId(b.n) === normId(block);
    if (ok && state && typeof state === 'object') {
      for (const k of Object.keys(state)) {
        if (String(b[k]) !== String(state[k])) { ok = false; break; }
      }
    }
    if (ok) matched++; else mismatches.push({ pos: [x, y, z], expect: block, state: state || null, actual: b });
  }
  return { matched, total: targets.length, mismatches };
}

let finished = false;
function finish(out) {
  if (finished) return;
  finished = true;
  console.log('RESULT ' + JSON.stringify(out));
  setTimeout(async () => { try { if (handlers) await handlers.cleanup(); } catch (e) {} try { bot.quit(); } catch (e) {} process.exit(0); }, 400);
}

setTimeout(() => { log('TIMEOUT_GLOBAL'); finish({ ok: false, error: 'timeout' }); }, 120000);
