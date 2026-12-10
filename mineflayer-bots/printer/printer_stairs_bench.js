'use strict';
/**
 * printer_stairs_bench.js — 楼梯 facing 真机对照（站位策略 vs 旧 AUTO）
 * 用法: node printer/printer_stairs_bench.js <old|new> [seed]
 * 输出末行 RESULT {json}：每个楼梯的期望/实际 facing+half、成功率、耗时、moveTo 次数。
 */
const MFDIR = '/workspace/VMTools-Web/vmtools-next/mineflayer-bots/node_modules';
const mfVersion = require(MFDIR + '/mineflayer/lib/version');
if (!mfVersion.testedVersions.includes('26.1')) mfVersion.testedVersions.push('26.1');
mfVersion.latestSupportedVersion = mfVersion.testedVersions[mfVersion.testedVersions.length - 1];
const mineflayer = require(MFDIR + '/mineflayer');
const { Vec3 } = require(MFDIR + '/vec3');
const { normId } = require('./schematic');
const { createBlockHandlers } = require('../handlers/blocks');
const { createInventoryHandlers } = require('../handlers/inventory');
const { createMovementHandlers } = require('../handlers/movement');
const { createPrinterHandlers } = require('../handlers/printer');

const mode = process.argv[2] === 'old' ? 'old' : 'new';
const seed = Number(process.argv[3] || 0);
const log = (...a) => console.log('[st]', ...a);
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const rnd = (seed || (Date.now() % 100000));
const botName = 'SB' + (rnd % 1000000);
const bot = mineflayer.createBot({ host: '127.0.0.1', port: 25566, username: botName, auth: 'offline', version: '26.1' });
const chats = []; bot.on('message', (m) => chats.push(m.toString()));
bot.on('kicked', (r) => log('KICKED', JSON.stringify(r)));
bot.on('error', (e) => log('ERR', e.message));
const pr = (x, y, z) => { const b = bot.blockAt(new Vec3(x, y, z)); return b ? { n: b.name, ...b.getProperties() } : null; };

let finished = false, handlers = null;
function finish(out) { if (finished) return; finished = true; console.log('RESULT ' + JSON.stringify(out)); setTimeout(async () => { try { if (handlers) await handlers.cleanup(); } catch (e) {} try { bot.quit(); } catch (e) {} process.exit(0); }, 400); }

bot.on('spawn', async () => {
  try {
    await wait(1600);
    bot.chat('/op ' + botName); await wait(1000);
    const p = bot.entity.position;
    const jx = (rnd % 4) * 4, jz = ((rnd >> 2) % 3) * 4;
    const sy = 96, sx = Math.floor(p.x) + 24 + jx, sz = Math.floor(p.z) + 24 + jz;
    log('site', sx, sy, sz, 'mode', mode);
    // 平台（y=sy-1）+ 清空
    bot.chat(`/fill ${sx - 9} ${sy - 1} ${sz - 9} ${sx + 9} ${sy - 1} ${sz + 9} minecraft:stone`); await wait(1500);
    bot.chat(`/fill ${sx - 9} ${sy} ${sz - 9} ${sx + 9} ${sy + 6} ${sz + 9} minecraft:air`); await wait(1200);
    // 等客户端读到平台
    let ok = false;
    for (let i = 0; i < 20; i++) { const b = pr(sx, sy - 1, sz); if (b && b.n === 'stone') { ok = true; break; } await wait(300); }
    if (!ok) { log('SETUP_FAIL platform unreadable'); return finish({ ok: false, error: 'platform_unreadable' }); }
    // 站到平台上
    bot.chat(`/tp ${botName} ${sx} ${sy} ${sz - 5}`); await wait(2500);
    if (Math.abs(bot.entity.position.y - sy) > 1.6) { bot.chat(`/tp ${botName} ${sx} ${sy} ${sz - 5}`); await wait(2500); }
    if (Math.abs(bot.entity.position.y - sy) > 1.6) { log('SETUP_FAIL fell'); return finish({ ok: false, error: 'fell' }); }
    bot.chat(`/give ${botName} minecraft:oak_stairs 64`); await wait(1200);

    // 6 块：4 底（四朝向，间隔 2 防连角）+ 2 顶（带上方参考）
    const targets = [];
    const bottom = [
      { x: sx - 4, facing: 'north' },
      { x: sx - 2, facing: 'east' },
      { x: sx, facing: 'south' },
      { x: sx + 2, facing: 'west' },
    ];
    for (const b of bottom) targets.push({ x: b.x, y: sy, z: sz, block: 'minecraft:oak_stairs', state: { facing: b.facing, half: 'bottom' } });
    const top = [
      { x: sx + 4, facing: 'south' },
      { x: sx + 6, facing: 'east' },
    ];
    for (const t of top) { bot.chat(`/setblock ${t.x} ${sy + 2} ${sz} minecraft:stone`); targets.push({ x: t.x, y: sy + 1, z: sz, block: 'minecraft:oak_stairs', state: { facing: t.facing, half: 'top' } }); }
    await wait(900);

    const blockHandlers = createBlockHandlers(bot);
    const inventoryHandlers = createInventoryHandlers(bot, { broadcast: () => {}, createEvent: (e, d) => ({ e, d }) });
    // 站位移动：这里用 op /tp 直达站位格（确定性验证「站位→lookAt」策略本身；
    // 生产环境由 pathfinder move_to 承担，需在实例里 setupPathfinder，本文档单列说明）。
    let moveCount = 0;
    const mvProxy = {
      move_to: async ({ x, y, z }) => {
        moveCount++;
        bot.chat(`/tp ${botName} ${x + 0.5} ${y} ${z + 0.5}`);
        await wait(900);
        return { success: true };
      },
    };
    handlers = createPrinterHandlers(bot, { blockHandlers, inventoryHandlers, movementHandlers: mvProxy, broadcast: () => {}, createEvent: (e, d) => ({ e, d }) });

    const isNew = mode === 'new';
    const cfg = {
      range: 64, blocksPerTick: 2, tickIntervalMs: 150, verify: true, reconcileOnStart: false,
      controlFacing: isNew, stairFacingMode: isNew ? 'stand' : 'none',
      verifyPollMs: isNew ? 8 : 120, verifyTimeoutMs: isNew ? 1000 : 360,
      stairMoveTimeoutMs: 5000, stairSettleMs: 150, failCooldownMs: 300, stateMismatchMax: 3,
      // 本脚本用 op /tp 作为移动原语（替代 pathfinder），显式声明可用以免 R2 自动回退
      assumeMoveAvailable: true,
    };
    const arr = targets.map((t) => ({ ...t, key: `${t.x},${t.y},${t.z}`, item: 'minecraft:oak_stairs' }));
    const jobArr = targets.map((t) => [t.x, t.y, t.z, t.block, t.state]);
    const lr = await handlers.methods.printer_load_job({ name: 'stair-' + mode, targets: jobArr, commit: true, config: cfg });
    if (!lr || !lr.success) { log('LOAD_FAIL', JSON.stringify(lr)); return finish({ ok: false, error: 'load_fail', lr }); }
    const t0 = Date.now();
    await handlers.methods.printer_start({});
    let st = null; const deadline = Date.now() + 90000;
    while (Date.now() < deadline) {
      const r = await handlers.methods.printer_status({}); st = r.status;
      if (st && (st.state === 'completed' || st.state === 'stopped' || st.state === 'failed')) break;
      await wait(300);
    }
    const elapsedMs = Date.now() - t0;
    await handlers.methods.printer_stop({});
    await wait(800);
    // 复核
    const detail = []; let okCount = 0;
    for (const t of targets) {
      const a = pr(t.x, t.y, t.z);
      const facingOk = a && a.n === 'oak_stairs' && String(a.facing) === t.state.facing;
      const halfOk = a && a.n === 'oak_stairs' && String(a.half) === t.state.half;
      if (facingOk && halfOk) okCount++;
      detail.push({ pos: [t.x, t.y, t.z], expect: t.state, actual: a ? { n: a.n, facing: a.facing, half: a.half, shape: a.shape } : null, facingOk, halfOk });
    }
    const out = { ok: true, mode, total: targets.length, matched: okCount, elapsedMs, engine: { state: st && st.state, done: st && st.done, failed: st && st.failed }, moveCount, detail };
    log('DETAIL', JSON.stringify(detail));
    finish(out);
  } catch (e) { log('EXC', e.message, e.stack); finish({ ok: false, error: 'exception:' + e.message }); }
});
setTimeout(() => { log('TIMEOUT_GLOBAL'); finish({ ok: false, error: 'timeout' }); }, 150000);
