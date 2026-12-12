'use strict';
/**
 * strip_prod_harness.js — 条带扫掠「生产建造链路」真机验证的 Node 侧假 bot 服务。
 *
 * 与 probe_strip_sweep_bench.js 的区别（关键）：
 *   - 移动原语用【生产 pathfinder move_to】（handlers/movement.move_to），不再是探针里的
 *     direct 直走 → 验证「生产 move_to + strip 扫掠」在真机上的表现（任务 B 要求）。
 *   - 不自己驱动引擎；而是起 WS 服务，把「真实 bot + 真实 createPrinterHandlers」暴露给
 *     Python 生产侧（MineflayerBridgeClient + MapArtSweeperCoordinator）驱动，
 *     从而走【真实地图画建造主链路】：printer_load_job / printer_start / printer_status。
 *
 * 用法：
 *   node scripts/bench/strip_prod_harness.js <size> <colors> <targetsFile> <infoFile>
 *   （配合 scripts/bench/strip_prod_verify.py 使用；由 subagent-g 的 bash 编排）
 *
 * 输出：世界/平台/物料准备完成后，把 {port, total, size, colors, site, targetsFile}
 *       写入 infoFile 并打印 "HARNESS_READY"；随后等待 Python 驱动直至 bench_shutdown。
 */
const MFDIR = '/workspace/VMTools-Web/vmtools-next/mineflayer-bots/node_modules';
const BOTDIR = '/workspace/VMTools-Web/vmtools-next/mineflayer-bots';
const mfVersion = require(MFDIR + '/mineflayer/lib/version');
if (!mfVersion.testedVersions.includes('26.1')) mfVersion.testedVersions.push('26.1');
mfVersion.latestSupportedVersion = mfVersion.testedVersions[mfVersion.testedVersions.length - 1];
const mineflayer = require(MFDIR + '/mineflayer');
const { Vec3 } = require(MFDIR + '/vec3');
const { WebSocketServer } = require(MFDIR + '/ws');
const fs = require('fs');

const { createBlockHandlers } = require(BOTDIR + '/handlers/blocks');
const { createInventoryHandlers } = require(BOTDIR + '/handlers/inventory');
const { createMovementHandlers } = require(BOTDIR + '/handlers/movement');
const { createPrinterHandlers } = require(BOTDIR + '/handlers/printer');
const { createSuccessResponse, createErrorResponse, createEvent } = require(BOTDIR + '/ws_protocol');
const { normId } = require(BOTDIR + '/printer/schematic');

const SIZE = Math.max(4, parseInt(process.argv[2] || '16', 10));
const NCOLORS = Math.max(1, parseInt(process.argv[3] || '8', 10));
const TARGETS_FILE = process.argv[4] || '/workspace/mc-test-runtime/run/strip_targets.json';
const INFO_FILE = process.argv[5] || '/workspace/mc-test-runtime/run/strip_harness_info.json';

const log = (...a) => console.log('[harness]', ...a);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const rnd = Math.floor(Math.random() * 1e6);
const botName = 'PH' + rnd;

const PALETTE = [
  'white_concrete', 'orange_concrete', 'magenta_concrete', 'light_blue_concrete',
  'yellow_concrete', 'lime_concrete', 'pink_concrete', 'gray_concrete',
  'red_concrete', 'green_concrete', 'blue_concrete', 'black_concrete',
];

const bot = mineflayer.createBot({
  // 走生产同款链路：mineflayer(26.1) → ViaProxy(:25566) → Pumpkin(:25565)，数据版本与服务端匹配，
  // pathfinder（Movements 需要完整 block shapes）可用（直接用 :25565/26.3 会因数据缺失崩）。
  host: '127.0.0.1', port: 25566, username: botName, auth: 'offline', version: '26.1',
});
// pathfinder：在 inject_allowed 后加载插件（使用 mineflayer-pathfinder 默认 Movements）。
// 注：生产 pathfinder_setup 的自定义 Movements（allowFreeMotion=false 等）在本 1.8G 测试机上对该
// 场景 A* 过重、会阻塞事件循环触发 keepalive 掉线，故 harness 用插件默认 movements 作为「可跑通的
// 生产 move_to」基线；真实服可换回 pathfinder_setup 参数复测（见验证文档「限制」）。
bot.once('inject_allowed', () => {
  try {
    const pf = require(MFDIR + '/mineflayer-pathfinder');
    if (!bot.pathfinder) bot.loadPlugin(pf.pathfinder);
    log('pathfinder loaded (default movements)');
  } catch (e) { log('pf setup err', e.message); }
});
bot.on('kicked', (r) => log('KICKED', JSON.stringify(r)));
bot.on('error', (e) => log('ERR', e.message));

const pr = (x, y, z) => { const b = bot.blockAt(new Vec3(x, y, z)); return b ? { n: b.name } : null; };

let SITE = null, PLAT = null, TARGETS = null;
let started = false;
let moveCount = 0, moveDist = 0, _monTimer = null, _lastSample = null;
let printerHandlers = null;
let blockHandlersRef = null;

bot.on('spawn', async () => {
  if (started) return;
  started = true;
  try {
    await wait(1500);
    bot.chat('/op ' + botName); await wait(1200);
    bot.chat('/op ' + botName); await wait(800);

    // 先捕获出生点坐标（bot.entity.position 是会被原地更新的 Vec3，务必立即取数值快照）
    const spx = Math.floor(bot.entity.position.x);
    const spy = Math.floor(bot.entity.position.y);
    const spz = Math.floor(bot.entity.position.z);
    // 固定站点（spawn + (40,40)）：每次跑覆盖清理同一处，确定性清静，避免历史建造累积干扰 pathfinder。
    // 站点离 spawn 约 2.5 chunk（视野内已加载），单层低空建（pathfinder 有地形参考最快）。
    const pad = 10;
    const sx = spx + 40;
    const sz = spz + 40;
    const sy = spy + 1;   // 建造层 = 出生地面 +1
    SITE = { sx, sy, sz, size: SIZE };
    log('spawn', spx, spy, spz, 'SITE', JSON.stringify(SITE));

    const h = Math.floor(SIZE / 2);
    const x0 = sx - h, x1 = sx - h + SIZE - 1;
    const z0 = sz - h, z1 = sz - h + SIZE - 1;
    const buildPlat = async () => {
      bot.chat(`/fill ${x0 - pad} ${sy - 1} ${z0 - pad} ${x1 + pad} ${sy - 1} ${z1 + pad} minecraft:stone`);
      await wait(1800);
      bot.chat(`/fill ${x0 - pad} ${sy} ${z0 - pad} ${x1 + pad} ${sy + 6} ${z1 + pad} minecraft:air`);
      await wait(1600);
    };
    await buildPlat();
    PLAT = { xmin: x0 - pad + 1, xmax: x1 + pad - 1, zmin: z0 - pad + 1, zmax: z1 + pad - 1 };
    let plat = pr(sx, sy - 1, sz);
    if (!plat || plat.n !== 'stone') {
      log('plat not loaded, tp to load chunk & rebuild');
      bot.chat(`/tp ${botName} ${sx} ${sy + 2} ${sz}`); await wait(2500);
      await buildPlat();
      plat = pr(sx, sy - 1, sz);
    }
    if (!plat || plat.n !== 'stone') { log('SETUP_FAIL platform', JSON.stringify(plat)); return finish({ ok: false, error: 'platform_unreadable' }); }

    // 单次 tp 到平台中央并落地。若不在平台上则重试（间隔 3s，避免连发 Wrong teleport id），
    // 最终仍不在平台 → SETUP_FAIL（绝不能带错误位置继续跑，否则整轮数据作废）。
    const isOnPlat = (b) => !PLAT || (b.x >= PLAT.xmin - 1 && b.x <= PLAT.xmax + 1
      && b.z >= PLAT.zmin - 1 && b.z <= PLAT.zmax + 1 && Math.abs(b.y - sy) <= 2.0);
    let bp = bot.entity.position;
    for (let t = 0; t < 3; t++) {
      bot.chat(`/tp ${botName} ${sx} ${sy} ${sz}`);
      await wait(3200);
      bp = bot.entity.position;
      log('tp try', t, bp.x.toFixed(1), bp.y.toFixed(1), bp.z.toFixed(1));
      if (isOnPlat(bp)) break;
    }
    if (!isOnPlat(bp)) { log('SETUP_FAIL not_on_platform', bp.x, bp.y, bp.z); return finish({ ok: false, error: 'tp_failed_off_platform' }); }
    log('stand ok', bp.x.toFixed(1), bp.y.toFixed(1), bp.z.toFixed(1));

    // 发料：每种颜色按需求给足；多轮兜底（ViaProxy 库存同步偶发延迟）。给前先 /clear。
    const colors = PALETTE.slice(0, NCOLORS);
    const perColorStacks = Math.ceil((SIZE * SIZE) / Math.max(1, NCOLORS) / 64) + 1;
    const cntOf = (c) => bot.inventory.items().filter((x) => x.name === c).reduce((s, x) => s + (x.count || 0), 0);
    bot.chat(`/clear ${botName}`); await wait(1400);
    for (let round = 0; round < 5; round++) {
      let allOk = true;
      for (const c of colors) {
        if (cntOf(c) >= perColorStacks * 64) continue;
        allOk = false;
        bot.chat(`/give ${botName} minecraft:${c} 64`);
        await wait(700);
      }
      await wait(500);
      const missNow = colors.filter((c) => cntOf(c) < perColorStacks * 64);
      if (!missNow.length) break;
      if (round === 4) log('GIVE_STILL_MISSING', JSON.stringify(missNow.map((c) => c + ':' + cntOf(c))));
    }
    await wait(500);
    const invNames = new Set(bot.inventory.items().map((i) => i.name));
    const miss = colors.filter((n) => !invNames.has(n));
    if (miss.length) { log('SETUP_FAIL missing', JSON.stringify(miss)); return finish({ ok: false, error: 'missing_inventory', missing: miss }); }
    log('inv', bot.inventory.items().map((i) => i.name + 'x' + i.count).join(','));

    // 目标：多色交错平面（世界坐标）
    TARGETS = [];
    for (let dx = 0; dx < SIZE; dx++) {
      for (let dz = 0; dz < SIZE; dz++) {
        const ci = ((dx * 3 + dz * 7 + ((dx >> 1) * (dz >> 1))) % NCOLORS + NCOLORS) % NCOLORS;
        TARGETS.push({ x: x0 + dx, y: sy, z: z0 + dz, block: 'minecraft:' + colors[ci], item: 'minecraft:' + colors[ci] });
      }
    }
    fs.writeFileSync(TARGETS_FILE, JSON.stringify(TARGETS));
    log('targets', TARGETS.length, 'colors', NCOLORS, 'layout', `${SIZE}x${SIZE}`);

    // 真实 handlers（生产 pathfinder move_to）
    const blockHandlers = createBlockHandlers(bot);
    blockHandlersRef = blockHandlers;
    const inventoryHandlers = createInventoryHandlers(bot, { broadcast: () => {}, createEvent: (e, d) => ({ e, d }) });
    const rawMovement = createMovementHandlers(bot);
    const movementHandlers = {
      ...rawMovement,
      move_to: async (params) => { moveCount++; return await rawMovement.move_to(params); },
    };
    printerHandlers = createPrinterHandlers(bot, {
      blockHandlers, inventoryHandlers, movementHandlers,
      broadcast: (msg) => broadcast(msg), createEvent,
    });

    // 位置采样统计移动距离
    _lastSample = { x: bot.entity.position.x, z: bot.entity.position.z };
    _monTimer = setInterval(() => {
      try {
        const q = bot.entity.position;
        if (_lastSample) moveDist += Math.hypot(q.x - _lastSample.x, q.z - _lastSample.z);
        _lastSample = { x: q.x, z: q.z };
      } catch (e) {}
    }, 100);

    startWs();
  } catch (e) {
    log('EXC', e.message, e.stack);
    return finish({ ok: false, error: 'exception:' + e.message });
  }
});

// ── WS 服务：暴露真实 printer 方法 + 位置/方块/统计/复核 ──
let wss = null;
function broadcast(msg) {
  if (!wss) return;
  const json = JSON.stringify(msg);
  for (const ws of wss.clients) if (ws.readyState === 1) ws.send(json);
}

function verifyTargets() {
  let matched = 0; const mismatches = [];
  for (const t of TARGETS) {
    const b = bot.blockAt(new Vec3(t.x, t.y, t.z));
    const ok = b && normId(b.name) === normId(t.block);
    if (ok) matched++; else if (mismatches.length < 12) mismatches.push({ pos: [t.x, t.y, t.z], expect: t.block, actual: b && b.name });
  }
  return { matched, total: TARGETS.length, mismatches };
}

function startWs() {
  wss = new WebSocketServer({ host: '127.0.0.1', port: 0 });
  wss.on('listening', () => {
    const port = wss.address().port;
    fs.writeFileSync(INFO_FILE, JSON.stringify({ port, total: TARGETS.length, size: SIZE, colors: NCOLORS, site: SITE, targetsFile: TARGETS_FILE }));
    console.log('HARNESS_READY ' + JSON.stringify({ port, total: TARGETS.length }));
  });
  wss.on('connection', (ws) => {
    const methodMap = {
      ...printerHandlers.methods,
      send_chat: (p) => { try { bot.chat(p.message || p.text || ''); return { success: true }; } catch (e) { return { success: false, error: e.message }; } },
      get_player_state: (p) => bot ? {
        success: true, location: { x: bot.entity.position.x, y: bot.entity.position.y, z: bot.entity.position.z },
        health: bot.health || 20, food: bot.food || 20,
      } : { success: false },
      get_world_block_at: (p) => pr(p.x, p.y, p.z) ? { success: true, exists: true, name: pr(p.x, p.y, p.z).n } : { success: true, exists: false, name: 'air' },
      scan_region_blocks: (p) => blockHandlersRef ? blockHandlersRef.scan_region_blocks(p) : { success: false, error: 'no blockHandlers' },
      bench_stats: () => ({ success: true, moveCount, moveDist: Number(moveDist.toFixed(1)) }),
      bench_verify: () => { const v = verifyTargets(); return { success: true, ...v, moveCount, moveDist: Number(moveDist.toFixed(1)) }; },
      bench_shutdown: async () => { setTimeout(() => finish({ ok: true, shutdown: true }), 200); return { success: true }; },
    };
    ws.on('message', async (raw) => {
      let msg; try { msg = JSON.parse(raw.toString()); } catch { return; }
      if (msg.type !== 'request') return;
      const { request_id, method, params = {} } = msg;
      const handler = methodMap[method];
      if (!handler) { ws.send(JSON.stringify(createErrorResponse(request_id, `Unknown method: ${method}`))); return; }
      try { ws.send(JSON.stringify(createSuccessResponse(request_id, await handler(params)))); }
      catch (err) { ws.send(JSON.stringify(createErrorResponse(request_id, err && err.message || String(err)))); }
    });
  });
}

let finished = false;
function finish(out) {
  if (finished) return; finished = true;
  if (_monTimer) { try { clearInterval(_monTimer); } catch (e) {} }
  try { fs.writeFileSync(INFO_FILE + '.done', JSON.stringify({ out })); } catch (e) {}
  console.log('HARNESS_DONE ' + JSON.stringify(out));
  setTimeout(async () => { try { if (printerHandlers) await printerHandlers.cleanup(); } catch (e) {} try { bot.quit(); } catch (e) {} process.exit(0); }, 400);
}
setTimeout(() => { log('TIMEOUT_GLOBAL'); finish({ ok: false, error: 'timeout' }); }, 1500000);
