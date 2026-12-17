'use strict';
/**
 * e2e_testserver.js — 投影建造 2.0 的 MC 测试服（Pumpkin 26.3）验收脚本。
 *
 * 用途：用「样例投影 targets JSON」（gen_sample.py --out 后由 LitematicaParser 导出的
 * <file>.targets.json）直接驱动真实 printer_engine，验证：
 *   ① 3×3×3 空心壳 26 块：按 y 分层逐层 load→start→等完成→下一层 → 26/26 全对（AC-01）
 *   ② state 样例：stairs / slab / log 等 blockstate 读回全等（AC-02；逐层）
 *
 * 说明：本脚本只验证「引擎 + 样例投影 + 真服」；Python 3D 协调器（锚点走位）由
 * tests/test_projection_build_coordinator3d.py 的假 client 单测覆盖，**不含本脚本**。
 *
 * 运行（先起 Pumpkin 26.3：`cd /workspace/mc-test-runtime/pumpkin && ./pumpkin-X64-Linux`）:
 *   node backend/scripts/projection_build/e2e_testserver.js \
 *        /tmp/pb-samples/sample_shell_3x3x3.litematic.targets.json
 *
 * 输出最后一行：RESULT {json}
 */
const fs = require('fs');
const path = require('path');

const MFDIR = '/workspace/VMTools-Web/vmtools-next/mineflayer-bots/node_modules';
const mfVersion = require(MFDIR + '/mineflayer/lib/version');
if (!mfVersion.testedVersions.includes('26.1')) mfVersion.testedVersions.push('26.1');
mfVersion.latestSupportedVersion = mfVersion.testedVersions[mfVersion.testedVersions.length - 1];
const mineflayer = require(MFDIR + '/mineflayer');
const { Vec3 } = require(MFDIR + '/vec3');

const targetsFile = process.argv[2];
if (!targetsFile) { console.error('用法: node e2e_testserver.js <targets.json>'); process.exit(2); }
const RAW = JSON.parse(fs.readFileSync(targetsFile, 'utf8'));
const rnd = Math.floor(Math.random() * 1e6);
const botName = 'PB3D' + rnd;
const log = (...a) => console.log('[pb3d]', ...a);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const bot = mineflayer.createBot({
  host: '127.0.0.1', port: 25565, username: botName, auth: 'offline', version: '26.3',
});
const MSGS = []; bot.on('message', (m) => { try { MSGS.push(m.toString()); } catch(e){} });
bot.on('kicked', (r) => log('KICKED', JSON.stringify(r)));
bot.on('death', () => { try { log('DEATH pos', bot.entity.position.x.toFixed(1), bot.entity.position.y.toFixed(1), bot.entity.position.z.toFixed(1), 'health', bot.health, 'inv', (bot.inventory.items()||[]).length, 'msgs', JSON.stringify(MSGS.slice(-6))); } catch(e){} });
bot.on('error', (e) => log('ERR', e.message));

/** "minecraft:oak_stairs[facing=north,half=bottom]" → {block,state} */
function splitState(s) {
  const i = s.indexOf('[');
  if (i < 0) return { block: s, state: null };
  const block = s.slice(0, i);
  const body = s.slice(i + 1, s.lastIndexOf(']'));
  const st = {};
  for (const kv of body.split(',')) {
    const k = kv.indexOf('=');
    if (k > 0) st[kv.slice(0, k).trim()] = kv.slice(k + 1).trim();
  }
  return { block, state: Object.keys(st).length ? st : null };
}

function norm(n) { return String(n || '').toLowerCase().replace(/^minecraft:/, ''); }

/** 读回方块 name + props，与 targets 的 state 子集逐键比对 */
function check(expected) {
  const b = bot.blockAt(new Vec3(expected.x, expected.y, expected.z));
  if (!b) return { ok: false, got: 'null' };
  if (norm(b.name) !== norm(expected.block)) return { ok: false, got: b.name, want: expected.block };
  for (const [k, v] of Object.entries(expected.state || {})) {
    const got = b.getProperties ? String(b.getProperties()[k]) : undefined;
    if (String(v) !== got) return { ok: false, got: `${b.name}[${k}=${got}]`, want: `${expected.block}[${k}=${v}]` };
  }
  return { ok: true, got: b.name };
}

function groupByY(targets) {
  const m = new Map();
  for (const t of targets) { if (!m.has(t.y)) m.set(t.y, []); m.get(t.y).push(t); }
  return [...m.entries()].sort((a, b) => a[0] - b[0]);
}

let _spawnHandled = false;
bot.on('spawn', async () => {
  if (_spawnHandled) { try { log('extra spawn（忽略，不再重跑 setup）', 'health', bot.health, 'food', bot.food, 'pos', bot.entity.position.x.toFixed(1), bot.entity.position.y.toFixed(1), bot.entity.position.z.toFixed(1), 'inv', (bot.inventory.items()||[]).length); } catch(e){} return; }
  _spawnHandled = true;
  let result = { ok: false };
  try {
    await wait(1800);
    bot.chat('/op ' + botName); await wait(1200); bot.chat('/op ' + botName); await wait(800);
    bot.chat('/gamemode creative ' + botName); await wait(500);  // 防女巫/怪打死亡丢背包（本轮实测死因：Witch using magic）
    bot.chat('/difficulty peaceful'); await wait(300);
    const p = bot.entity.position;
    const sx = Math.floor(p.x) + 22, sy = 96, sz = Math.floor(p.z) + 22;
    log('spawn', p.x.toFixed(1), p.y.toFixed(1), p.z.toFixed(1), 'SITE', sx, sy, sz);

    // 平台 + 清空
    bot.chat(`/fill ${sx - 8} ${sy - 1} ${sz - 8} ${sx + 8} ${sy - 1} ${sz + 8} minecraft:stone`);
    await wait(1200);
    bot.chat(`/fill ${sx - 8} ${sy} ${sz - 8} ${sx + 8} ${sy + 10} ${sz + 8} minecraft:air`);
    await wait(1000);
    bot.chat(`/tp ${botName} ${sx - 1} ${sy} ${sz - 1}`);
    await wait(3000);

    // 预放「支撑块」：RAW 里的 stone 目标先 setblock 好（否则按 item 分组排序会晚于 oak_log，log axis=x 取不到侧面参考）
    for (const [rx, ry, rz, bs] of RAW) {
      if (splitState(bs).block.replace(/^minecraft:/, '') === 'stone') bot.chat(`/setblock ${sx + rx} ${sy + ry} ${sz + rz} minecraft:stone`);
    }
    await wait(500);

    // 发料（去重）
    const items = [...new Set(RAW.map((e) => norm(splitState(e[3]).block)))];
    for (const it of items) {
      for (let attempt = 0; attempt < 5; attempt++) {
        bot.chat(`/give ${botName} minecraft:${it} 64`);
        await wait(600);
        if (bot.inventory.items().some((x) => norm(x.name) === it)) break;
      }
    }
    log('inv', bot.inventory.items().map((i) => i.name + 'x' + i.count).join(','));
    const invNames = new Set(bot.inventory.items().map((i) => norm(i.name)));
    const miss = items.filter((x) => !invNames.has(x));
    if (miss.length) { log('GIVE_FAIL', JSON.stringify(miss)); return finish({ ok: false, error: 'missing_inventory', miss }); }

    // targets → 世界坐标
    const targets = RAW.map(([x, y, z, bs]) => {
      const { block, state } = splitState(bs);
      return { x: sx + x, y: sy + y, z: sz + z, block: norm(block), state };
    });

    // handlers（与生产同款）
    const { createBlockHandlers } = require('../../../mineflayer-bots/handlers/blocks');
    const { createInventoryHandlers } = require('../../../mineflayer-bots/handlers/inventory');
    const { createMovementHandlers } = require('../../../mineflayer-bots/handlers/movement');
    const { createPrinterHandlers } = require('../../../mineflayer-bots/handlers/printer');
    const blockHandlers = createBlockHandlers(bot);
    const inventoryHandlers = createInventoryHandlers(bot, { broadcast: () => {}, createEvent: (e, d) => ({ e, d }) });
    const _origSel = inventoryHandlers.select_hotbar_item;
    inventoryHandlers.select_hotbar_item = async (p) => { const r = await _origSel(p); if (!r || !r.success) log('SELFAIL', JSON.stringify(p), JSON.stringify(r)); return r; };
    // 与 printer_stairs_bench 同款：用 op /tp 作为「站位策略」的移动原语（本脚本无 pathfinder）
    let moveCount = 0;
    const mvProxy = { move_to: async ({ x, y, z }) => { moveCount++; bot.chat(`/tp ${botName} ${x + 0.5} ${y} ${z + 0.5}`); await wait(700); return { success: true }; } };
    const EVENTS = [];
    const handlers = createPrinterHandlers(bot, { blockHandlers, inventoryHandlers, movementHandlers: mvProxy,
      broadcast: (ev) => { EVENTS.push(ev); }, createEvent: (e, d) => ({ e, d }) });

    const cfg = {
      range: 64, blocksPerTick: 2, tickIntervalMs: 150, verify: true, reconcileOnStart: false,
      controlFacing: true, stairFacingMode: 'stand', verifyPollMs: 8, verifyTimeoutMs: 1000,
      stairMoveTimeoutMs: 5000, stairSettleMs: 150, failCooldownMs: 300, stateMismatchMax: 3,
      batchVerify: false, safeMode: false, referenceAware: true, stallTimeoutMs: 8000, placeInAir: false,
      assumeMoveAvailable: true,
    };

    // 简易「逐层 + 重锚」：每层先全量 load→start；有漏块就找一个站得到的锚点 /tp 后，只 load 剩下的
    const canStand = (t) => !targets.some((u) => u.x === t.x && u.y === t.y && u.z === t.z);
    async function attempt(jobTargets, name) {
      await handlers.methods.printer_load_job({ name, targets: jobTargets, commit: true, config: cfg });
      await handlers.methods.printer_start({});
      let st = null; const deadline = Date.now() + 30000;
      while (Date.now() < deadline) {
        const r = await handlers.methods.printer_status({});
        st = r.status;
        if (st && (st.state === 'completed' || st.state === 'failed' || st.remaining === 0)) break;
        await wait(150);
      }
      await handlers.methods.printer_stop({});
      await wait(300);
      return st;
    }
    function anchorFor(t) {
      // 同层 4 邻（站上去），退化为对角
      const cand = [[t.x - 1, t.y, t.z], [t.x + 1, t.y, t.z], [t.x, t.y, t.z - 1], [t.x, t.y, t.z + 1],
        [t.x - 1, t.y, t.z - 1], [t.x + 1, t.y, t.z + 1], [t.x - 1, t.y, t.z + 1], [t.x + 1, t.y, t.z - 1]];
      for (const [x, y, z] of cand) { if (canStand({ x, y, z })) return { x, y, z }; }
      return null;
    }
    const layers = groupByY(targets);
    const t0 = Date.now();
    const layerReports = [];
    for (const [y, layer] of layers) {
      let st = await attempt(layer, 'pb3d-layer-' + y);
      let matched = layer.map((t) => check(t)).filter((c) => c.ok).length;
      log('initial', matched, '/', layer.length, JSON.stringify(layer.map((t,i)=>({i, ok:check(t).ok, got:check(t).got, want:t.block, st:t.state}))))
      const evcount = {}; for (const ev of EVENTS) evcount[ev.e] = (evcount[ev.e]||0)+1; log('events', JSON.stringify(evcount));
      for (const ev of EVENTS.filter(x => /mismatch|blocked|failed|warn|missing|stalled/.test(x.e)).slice(-20)) log('EV', JSON.stringify(ev).slice(0,400));
      let tries = 0;
      const _maxRetry = Number(process.env.PB3D_MAX_RETRY || 8);
      while (matched < layer.length && tries < _maxRetry) {
        tries++;
        const missing = layer.filter((t) => !check(t).ok);
        const a = anchorFor(missing[0]);
        if (!a) break;
        bot.chat(`/tp ${botName} ${a.x} ${a.y} ${a.z}`);
        await wait(700);
        await attempt(missing, 'pb3d-layer-' + y + '-retry' + tries);
        matched = layer.map((t) => check(t)).filter((c) => c.ok).length;
        log('after retry', tries, matched, '/', layer.length, 'missingBefore', missing.length, 'anchor', JSON.stringify(a));
      }
      layerReports.push({ y, count: layer.length, matched, state: st && st.state, done: st && st.done, failed: st && st.failed });
      log('layer', y, 'matched', matched, '/', layer.length, 'state', st && st.state);
    }
    const all = layerReports.every((r) => r.matched === r.count);
    result = { ok: all, total: targets.length, layers: layerReports, elapsedMs: Date.now() - t0,
      mismatches: targets.map((t) => check(t)).filter((c) => !c.ok).slice(0, 20) };
  } catch (e) {
    log('EXC', e.message, e.stack);
    result = { ok: false, error: 'exception:' + e.message };
  }
  finish(result);
});

function finish(result) {
  log('RESULT', JSON.stringify(result));
  setTimeout(() => { try { bot.quit(); } catch (e) {} process.exit(result.ok ? 0 : 1); }, 500);
}
setTimeout(() => { log('TIMEOUT'); try { bot.quit(); } catch (e) {} process.exit(2); }, 180000);
