'use strict';
/**
 * printer_handler.test.js — WS 适配层 + 引擎的集成验证（纯 Node）
 *
 * 用假的 block/inventory/movement handler + 假世界，走完整流程：
 *   createPrinterHandlers → printer_load_job(begin/chunk/commit) → printer_start
 *   → printer_status 轮询到 completed
 * 验证分块下发、配置校验、放置、事件上报都正常。
 *
 * 运行：node printer/printer_handler.test.js
 */

const assert = require('assert');
const { createPrinterHandlers } = require('../handlers/printer');
const { positionKey, normId } = require('./schematic');

function makeFakeDeps(initialWorld = {}, inventoryItems = [], containers = []) {
  const world = new Map();
  for (const [k, v] of Object.entries(initialWorld)) world.set(k, { name: v, props: {} });
  const events = [];
  const placed = [];
  const inventory = new Set(inventoryItems.map(normId));
  // 容器状态：{id, pos, items:{name:count}}
  const containerStates = containers.map((c, i) => ({
    id: `c${i}`, pos: c.pos, items: { ...(c.items || {}) },
  }));
  let openCid = null;

  const bot = {
    entity: { position: { x: 0, y: 64, z: 0 } },
    heldItem: null,
    look: async () => {},
    lookAt: async () => {},
    blockAt: (v) => {
      const e = world.get(positionKey(v.x, v.y, v.z));
      return e ? { name: e.name, getProperties: () => e.props || {} } : { name: 'air', getProperties: () => ({}) };
    },
  };

  const blockHandlers = {
    async place_block({ x, y, z }) {
      const held = bot.heldItem ? bot.heldItem.name : null;
      if (!held) return { success: false, error: 'No item in hand' };
      world.set(positionKey(x, y, z), { name: held, props: {} });
      placed.push({ x, y, z, block: held });
      return { success: true, block: { x, y, z }, placed_with: held };
    },
  };
  const inventoryHandlers = {
    async select_hotbar_item({ item_type }) {
      const n = normId(item_type);
      if (inventory.has(n)) { bot.heldItem = { name: n, count: 64 }; return { success: true, item: n }; }
      return { success: false, error: `Item ${item_type} not found in inventory` };
    },
    async open_container_at({ x, y, z }) {
      const c = containerStates.find((s) => s.pos && s.pos.x === x && s.pos.y === y && s.pos.z === z);
      if (!c) return { success: false, error: 'No container near' };
      openCid = c.id;
      return { success: true, container_id: c.id };
    },
    async get_container_snapshot({ container_id }) {
      const c = containerStates.find((s) => s.id === container_id);
      if (!c) return { success: false, error: 'not found' };
      const items = Object.entries(c.items).map(([name, count], idx) => ({ slot: idx, name, count }));
      return { success: true, items, container_id };
    },
    async withdraw_container_item({ item_type, count = 64, container_id }) {
      const c = containerStates.find((s) => s.id === container_id);
      const n = normId(item_type);
      if (!c || !c.items[n]) return { success: false, error: `Item ${item_type} not found in container` };
      const take = Math.min(count, c.items[n], 64);
      c.items[n] -= take;
      inventory.add(n);
      return { success: true, item: n, count: take };
    },
    async close_container() { openCid = null; return { success: true }; },
  };
  const movementHandlers = { async move_to() { return { success: true }; } };

  const broadcast = (msg) => { events.push(msg); };
  const createEvent = (event, data) => ({ type: 'event', event, data });

  return { bot, blockHandlers, inventoryHandlers, movementHandlers, broadcast, createEvent, world, events, placed, inventory, containerStates };
}

async function waitStatus(handlers, pred, timeoutMs = 5000) {
  const t0 = Date.now();
  let last = null;
  while (Date.now() - t0 < timeoutMs) {
    const r = await handlers.methods.printer_status({});
    last = r.status;
    if (pred(last)) return last;
    await new Promise((r2) => setTimeout(r2, 20));
  }
  return last;
}

(async () => {
  const results = [];
  async function scenario(name, fn) {
    try {
      await fn();
      results.push({ name, ok: true });
      console.log(`  ✅ ${name}`);
    } catch (e) {
      results.push({ name, ok: false });
      console.log(`  ❌ ${name}\n     ${e && e.message}`);
      console.log(e && e.stack);
    }
  }

  // 场景一：分块下发 + 启动 + 完成 + 事件
  await scenario('分块下发 + 启动 + 完成 + 事件', async () => {
    const deps = makeFakeDeps({ '0,63,0': 'stone', '1,63,0': 'stone', '2,63,0': 'stone' }, ['stone', 'dirt']);
    const handlers = createPrinterHandlers(deps.bot, deps);

    // 分块下发：第一块 begin，第二块 append+commit
    let r = await handlers.methods.printer_load_job({
      name: 'T-int',
      begin: true,
      append: false,
      commit: false,
      targets: [[0, 64, 0, 'stone'], [1, 64, 0, 'stone']],
      config: { range: 6, blocksPerTick: 8, batchSize: 8, batchVerify: true, tickIntervalMs: 50, verifyPollMs: 8, verifyTimeoutMs: 300, safeMode: false, verify: true, verifyDelayMs: 0, referenceAware: false, fastLook: false },
    });
    assert.ok(r.success && r.staged, '首块应暂存: ' + JSON.stringify(r));
    assert.strictEqual(r.staged_count, 2);

    r = await handlers.methods.printer_load_job({
      name: 'T-int',
      append: true,
      commit: true,
      targets: [{ x: 2, y: 64, z: 0, block: 'minecraft:dirt' }],
    });
    assert.ok(r.success && r.loaded, '末块应载入: ' + JSON.stringify(r));
    assert.strictEqual(r.status.total, 3, '总目标应为 3，实际 ' + r.status.total);

    const sr = await handlers.methods.printer_start({});
    assert.ok(sr.success, '启动应成功: ' + JSON.stringify(sr));

    const st = await waitStatus(handlers, (s) => s && s.state === 'completed', 5000);
    assert.ok(st && st.state === 'completed', '应打印完成，实际 state=' + (st && st.state));
    assert.strictEqual(st.done, 3, 'done 应为 3');
    assert.strictEqual(st.remaining, 0);

    const get = (k) => (deps.world.get(k) || { name: 'air' }).name;
    assert.strictEqual(get('0,64,0'), 'stone');
    assert.strictEqual(get('1,64,0'), 'stone');
    assert.strictEqual(get('2,64,0'), 'dirt');

    const evNames = deps.events.filter((e) => e.type === 'event').map((e) => e.event);
    assert.ok(evNames.includes('printer_progress'), '应有 printer_progress 事件: ' + evNames.join(','));
    assert.ok(evNames.includes('printer_completed'), '应有 printer_completed 事件: ' + evNames.join(','));

    await handlers.cleanup();
  });

  // 场景二：缺料 → 就近容器补给 → 成功放置
  await scenario('缺料时从 supplyContainers 补货并放置', async () => {
    // 背包空；容器里有一组 diamond_block
    const deps = makeFakeDeps({}, [], [{ pos: { x: 5, y: 64, z: 5 }, items: { diamond_block: 64 } }]);
    const handlers = createPrinterHandlers(deps.bot, deps);

    await handlers.methods.printer_load_job({
      begin: true, append: false, commit: true,
      targets: [[0, 64, 0, 'diamond_block']],
      config: {
        range: 8, blocksPerTick: 8, verify: true, verifyDelayMs: 0,
        supplyContainers: [{ x: 5, y: 64, z: 5 }],
      },
    });
    await handlers.methods.printer_start({});
    const st = await waitStatus(handlers, (s) => s && (s.state === 'completed' || (s.missing && s.missing.length > 0 && s.done > 0)), 4000);
    // 应通过补给拿到材料并放上 diamond_block
    const get = (k) => (deps.world.get(k) || { name: 'air' }).name;
    assert.strictEqual(get('0,64,0'), 'diamond_block', '应从容器补货后放上 diamond_block');
    assert.strictEqual(st.done, 1, 'done 应为 1');
    await handlers.cleanup();
  });

  // 场景三：Phase3 新参数白名单 + 范围校验（sanitizeConfig，经 public API 校验）
  await scenario('Phase3 新参数白名单与范围校验', async () => {
    const deps = makeFakeDeps({}, ['stone']);
    const handlers = createPrinterHandlers(deps.bot, deps);
    const lr = await handlers.methods.printer_load_job({
      begin: true, append: false, commit: true,
      targets: [[0, 64, 0, 'stone']],
      config: {
        range: 99, blocksPerTick: 999, batchSize: 999,
        batchVerify: 0, safeMode: 1,
        safeModeMaxPerTick: 300, safeModeMaxBatch: -5, safeModeMaxPacketsPerSec: 9999,
        trustDown: 'yes',
        referenceAware: 1,
        fastLook: 1,
      },
    });
    assert.ok(lr.success && lr.loaded, '应成功载入: ' + JSON.stringify(lr));
    const st = await handlers.methods.printer_status({});
    const o = st.status.options;
    assert.strictEqual(o.range, 6, 'range 应夹到上界 6，实际 ' + o.range);
    assert.strictEqual(o.blocksPerTick, 64, 'blocksPerTick 应夹到上界 64，实际 ' + o.blocksPerTick);
    assert.strictEqual(o.batchSize, 64, 'batchSize 应夹到上界 64，实际 ' + o.batchSize);
    assert.strictEqual(o.batchVerify, false, 'batchVerify 应被规整为布尔 false，实际 ' + o.batchVerify);
    assert.strictEqual(o.safeMode, true, 'safeMode 应被规整为布尔 true，实际 ' + o.safeMode);
    assert.strictEqual(o.safeModeMaxPerTick, 64, 'safeModeMaxPerTick 上界 64，实际 ' + o.safeModeMaxPerTick);
    assert.strictEqual(o.safeModeMaxBatch, 1, 'safeModeMaxBatch 下界 1，实际 ' + o.safeModeMaxBatch);
    assert.strictEqual(o.safeModeMaxPacketsPerSec, 200, 'safeModeMaxPacketsPerSec 上界 200，实际 ' + o.safeModeMaxPacketsPerSec);
    assert.strictEqual(o.trustDown, true, 'trustDown 应被规整为布尔 true，实际 ' + o.trustDown);
    assert.strictEqual(o.referenceAware, true, 'referenceAware 应被规整为布尔 true，实际 ' + o.referenceAware);
    assert.strictEqual(o.fastLook, true, 'fastLook 应被规整为布尔 true，实际 ' + o.fastLook);
    await handlers.cleanup();
  });

  // 场景四：printer_status(drain_placed=true) + printer_clear_missing RPC
  await scenario('printer_status drain_placed 与 clear_missing', async () => {
    const deps = makeFakeDeps({ '0,63,0': 'stone', '1,63,0': 'stone' }, ['stone']);
    const handlers = createPrinterHandlers(deps.bot, deps);
    await handlers.methods.printer_load_job({
      begin: true, append: false, commit: true,
      targets: [[0, 64, 0, 'stone'], [1, 64, 0, 'stone']],
      config: { range: 6, blocksPerTick: 8, safeMode: false, verify: true, verifyTimeoutMs: 20, reconcileOnStart: false },
    });
    await handlers.methods.printer_start({});
    const st = await waitStatus(handlers, (s) => s && s.state === 'completed', 3000);
    assert.strictEqual(st.done, 2, 'done 应为 2');
    const r1 = await handlers.methods.printer_status({ drain_placed: true });
    assert.ok(r1.success && Array.isArray(r1.status.placed_cells), 'drain_placed 应返回 placed_cells 数组');
    assert.strictEqual(r1.status.placed_cells.length, 2, 'placed_cells 应包含 2 个已完成方块');
    const r2 = await handlers.methods.printer_status({ drain_placed: true });
    assert.strictEqual(r2.status.placed_cells.length, 0, '增量排空后二次应为空');
    const cm = await handlers.methods.printer_clear_missing({});
    assert.ok(cm.success, 'printer_clear_missing 应返回 success');
    await handlers.cleanup();
  });

  const failed = results.filter((r) => !r.ok);
  console.log(`\n结果：${results.length - failed.length}/${results.length} 通过`);
  console.log(failed.length ? '存在失败 ❌' : '全部通过 ✅');
  process.exit(failed.length ? 1 : 0);
})();
