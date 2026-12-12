'use strict';
/**
 * strip_multibot_harness.js — 多 bot「共享一张图」strip 协同真机验证 harness（单 Node 进程 K 个 bot）。
 *
 * 与 H 的 probe_multibot（K 个独立平面）不同：本 harness 让 K 个 bot 协作**同一张 32×32 图**——
 *   由 bot0 建一块共享平台，K 个 bot 各连一个 WS 服务暴露真实 printer 引擎；Python 生产侧
 *   MapArtMultiStripCoordinator 把图切 16×16 小区分配给 K 个 bot 互不相交并行 strip。
 *
 * 用法：node scripts/bench/strip_multibot_harness.js <K> <size> <colors> <targetsFile> <infoFile>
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

const K = Math.max(1, parseInt(process.argv[2] || '2', 10));
const SIZE = Math.max(4, parseInt(process.argv[3] || '32', 10));
const NCOLORS = Math.max(1, parseInt(process.argv[4] || '8', 10));
const TARGETS_FILE = process.argv[5] || '/workspace/mc-test-runtime/run/mb_targets.json';
const INFO_FILE = process.argv[6] || '/workspace/mc-test-runtime/run/mb_info.json';

const log = (...a) => console.log('[mbh]', ...a);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const rnd = Math.floor(Math.random() * 1e6);
const PALETTE = ['white_concrete','orange_concrete','magenta_concrete','light_blue_concrete',
  'yellow_concrete','lime_concrete','pink_concrete','gray_concrete','red_concrete','green_concrete','blue_concrete','black_concrete'];

const bots = [];
const refs = [];      // per bot: {blockHandlers, printerHandlers, wss, moveCount, ...}
let SITE = null, PLAT = null, TARGETS = null, WORLD = null;
let finished = false;

function mkBot(i) {
  const name = 'MG' + rnd + '_' + i;
  const bot = mineflayer.createBot({ host: '127.0.0.1', port: 25566, username: name, auth: 'offline', version: '26.1' });
  bot.once('inject_allowed', () => {
    try { const pf = require(MFDIR + '/mineflayer-pathfinder'); if (!bot.pathfinder) bot.loadPlugin(pf.pathfinder); }
    catch (e) { log('pf err', i, e.message); }
  });
  bot.on('kicked', (r) => log('KICKED', i, JSON.stringify(r)));
  bot.on('error', (e) => log('ERR', i, e.message));
  return bot;
}
const pr = (bot, x, y, z) => { const b = bot.blockAt(new Vec3(x, y, z)); return b ? { n: b.name } : null; };

async function main() {
  for (let i = 0; i < K; i++) { bots.push(mkBot(i)); refs.push({ moveCount: 0, moveDist: 0, wss: null, printerHandlers: null, blockHandlers: null }); }
  // 等所有 spawn
  await Promise.all(bots.map((b) => new Promise((res) => { if (b.entity) return res(); b.once('spawn', res); })));
  await wait(1500);
  // op 全部
  for (const b of bots) { b.chat('/op ' + b.username); await wait(600); b.chat('/op ' + b.username); await wait(400); }
  await wait(800);

  // 站点：固定低空（spawn+40），pad10 每次覆盖清理同一处，确定性清静
  const b0 = bots[0];
  const spx = Math.floor(b0.entity.position.x), spy = Math.floor(b0.entity.position.y), spz = Math.floor(b0.entity.position.z);
  const pad = 10, sy = spy + 1, sx = spx + 40, sz = spz + 40;
  const h = Math.floor(SIZE / 2), x0 = sx - h, x1 = sx - h + SIZE - 1, z0 = sz - h, z1 = sz - h + SIZE - 1;
  SITE = { sx, sy, sz, size: SIZE, x0, x1, z0, z1 };
  log('SITE', JSON.stringify(SITE));
  // bot0 建共享平台
  b0.chat(`/fill ${x0 - pad} ${sy - 1} ${z0 - pad} ${x1 + pad} ${sy - 1} ${z1 + pad} minecraft:stone`); await wait(1800);
  b0.chat(`/fill ${x0 - pad} ${sy} ${z0 - pad} ${x1 + pad} ${sy + 6} ${z1 + pad} minecraft:air`); await wait(1800);
  PLAT = { xmin: x0 - pad + 1, xmax: x1 + pad - 1, zmin: z0 - pad + 1, zmax: z1 + pad - 1 };
  let chk = pr(b0, sx, sy - 1, sz);
  if (!chk || chk.n !== 'stone') { log('SETUP_FAIL platform', JSON.stringify(chk)); return finish({ ok: false, error: 'platform_unreadable' }); }

  // 每 bot tp 到平台中心附近（对应初始分区由协调器再 tp）；先把它们放到平台上各自不同角
  const corners = [[x0 + 2, z0 + 2],[x1 - 2, z0 + 2],[x1 - 2, z1 - 2],[x0 + 2, z1 - 2]];
  for (let i = 0; i < K; i++) {
    const c = corners[i % corners.length];
    bots[i].chat(`/tp ${bots[i].username} ${c[0] + 0.5} ${sy} ${c[1] + 0.5}`);
    await wait(1400);
  }

  // 发料：每 bot 每色给足（32×32 8 色，每 bot 最多 2 区≈512 块 → 3 组/色 192 余量充足）
  const colors = PALETTE.slice(0, NCOLORS);
  const perColorStacks = Math.ceil((SIZE * SIZE) / Math.max(1, NCOLORS) / 64 / K) + 2;
  for (let i = 0; i < K; i++) {
    const b = bots[i];
    b.chat(`/clear ${b.username}`); await wait(700);
    for (const c of colors) {
      for (let a = 0; a < perColorStacks; a++) { b.chat(`/give ${b.username} minecraft:${c} 64`); await wait(260); }
    }
    await wait(400);
    const inv = new Set(b.inventory.items().map((x) => x.name));
    const miss = colors.filter((n) => !inv.has(n));
    if (miss.length) { log('GIVE_WARN', i, JSON.stringify(miss)); }
    log('inv', i, b.inventory.items().length, 'stacks');
  }

  // 目标（32×32 多色交错，世界坐标）
  TARGETS = [];
  for (let dx = 0; dx < SIZE; dx++) for (let dz = 0; dz < SIZE; dz++) {
    const ci = ((dx * 3 + dz * 7 + ((dx >> 1) * (dz >> 1))) % NCOLORS + NCOLORS) % NCOLORS;
    TARGETS.push({ x: x0 + dx, y: sy, z: z0 + dz, block: 'minecraft:' + colors[ci], item: 'minecraft:' + colors[ci] });
  }
  fs.writeFileSync(TARGETS_FILE, JSON.stringify(TARGETS));
  log('targets', TARGETS.length, 'colors', NCOLORS, `${SIZE}x${SIZE}`);

  // 各 bot 建 handlers + WS 服务
  const ports = [];
  for (let i = 0; i < K; i++) {
    const b = bots[i];
    const blockHandlers = createBlockHandlers(b);
    const inventoryHandlers = createInventoryHandlers(b, { broadcast: () => {}, createEvent: (e, d) => ({ e, d }) });
    const rawMovement = createMovementHandlers(b);
    const movementHandlers = { ...rawMovement, move_to: async (p) => { refs[i].moveCount++; return await rawMovement.move_to(p); } };
    const printerHandlers = createPrinterHandlers(b, { blockHandlers, inventoryHandlers, movementHandlers, broadcast: (m) => broadcast(i, m), createEvent });
    refs[i].blockHandlers = blockHandlers; refs[i].printerHandlers = printerHandlers;
    refs[i].bot = b;
    // 移动距离采样
    refs[i]._last = { x: b.entity.position.x, z: b.entity.position.z };
    refs[i]._timer = setInterval(() => {
      try { const q = b.entity.position; refs[i].moveDist += Math.hypot(q.x - refs[i]._last.x, q.z - refs[i]._last.z); refs[i]._last = { x: q.x, z: q.z }; } catch (e) {}
    }, 100);
    const port = await startWs(i);
    ports.push(port);
  }
  fs.writeFileSync(INFO_FILE, JSON.stringify({ ports, total: TARGETS.length, size: SIZE, colors: NCOLORS, site: SITE, targetsFile: TARGETS_FILE, y: sy }));
  console.log('MBH_READY ' + JSON.stringify({ ports, total: TARGETS.length }));
}

function broadcast(i, msg) {
  const wss = refs[i] && refs[i].wss; if (!wss) return;
  const json = JSON.stringify(msg);
  for (const ws of wss.clients) if (ws.readyState === 1) ws.send(json);
}

function verifyAll() {
  // 任一 bot 读共享世界即可（同一服务器世界）。这里用 bot0。
  let matched = 0; const mism = [];
  const b = bots[0];
  for (const t of TARGETS) {
    const r = pr(b, t.x, t.y, t.z);
    const ok = r && normId(r.n) === normId(t.block);
    if (ok) matched++; else if (mism.length < 12) mism.push({ pos: [t.x, t.y, t.z], expect: t.block, actual: r && r.n });
  }
  return { matched, total: TARGETS.length, mismatches: mism };
}

function startWs(i) {
  return new Promise((resolve) => {
    const wss = new WebSocketServer({ host: '127.0.0.1', port: 0 });
    refs[i].wss = wss;
    const b = bots[i];
    wss.on('listening', () => resolve(wss.address().port));
    wss.on('connection', (ws) => {
      const methodMap = {
        ...refs[i].printerHandlers.methods,
        send_chat: (p) => { try { b.chat(p.message || p.text || ''); return { success: true }; } catch (e) { return { success: false, error: e.message }; } },
        get_player_state: () => ({ success: true, location: { x: b.entity.position.x, y: b.entity.position.y, z: b.entity.position.z }, health: b.health || 20, food: b.food || 20 }),
        get_world_block_at: (p) => pr(b, p.x, p.y, p.z) ? { success: true, exists: true, name: pr(b, p.x, p.y, p.z).n } : { success: true, exists: false, name: 'air' },
        scan_region_blocks: (p) => refs[i].blockHandlers.scan_region_blocks(p),
        bench_verify: () => ({ success: true, ...verifyAll() }),
        bench_stats: () => ({ success: true, moveCount: refs[i].moveCount, moveDist: Number(refs[i].moveDist.toFixed(1)), bot: i }),
        bench_shutdown: async () => { setTimeout(() => finish({ ok: true, shutdown: true }), 200); return { success: true }; },
      };
      ws.on('message', async (raw) => {
        let msg; try { msg = JSON.parse(raw.toString()); } catch { return; }
        if (msg.type !== 'request') return;
        const { request_id, method, params = {} } = msg;
        const hd = methodMap[method];
        if (!hd) { ws.send(JSON.stringify(createErrorResponse(request_id, `Unknown method: ${method}`))); return; }
        try { ws.send(JSON.stringify(createSuccessResponse(request_id, await hd(params)))); }
        catch (err) { ws.send(JSON.stringify(createErrorResponse(request_id, err && err.message || String(err)))); }
      });
    });
  });
}

function finish(out) {
  if (finished) return; finished = true;
  for (const r of refs) { if (r._timer) { try { clearInterval(r._timer); } catch (e) {} } }
  try { fs.writeFileSync(INFO_FILE + '.done', JSON.stringify({ out })); } catch (e) {}
  console.log('MBH_DONE ' + JSON.stringify(out));
  setTimeout(async () => {
    for (const r of refs) { try { if (r.printerHandlers) await r.printerHandlers.cleanup(); } catch (e) {} }
    for (const b of bots) { try { b.quit(); } catch (e) {} }
    process.exit(0);
  }, 400);
}

main().catch((e) => { log('MAIN_EXC', e.message, e.stack); finish({ ok: false, error: e.message }); });
setTimeout(() => { log('TIMEOUT_GLOBAL'); finish({ ok: false, error: 'timeout' }); }, 1500000);
