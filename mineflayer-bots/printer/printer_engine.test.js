'use strict';
/**
 * printer_engine.test.js — 打印机引擎的行为验证（纯 Node，无需真实服务器）
 *
 * 用「假 bot + 假世界 + 假放置」构造确定性场景，验证：
 *   T1 基本打印 + 开始对账跳过已符合的目标
 *   T2 材料分组排序（同材料成批，减少换手）
 *   T3 下落方块无支撑 → 跳过不热重试；有支撑 → 正常放置
 *   T4 缺料 → 记录缺料并整组冷却，不空转、不崩溃
 *   T5 包围盒与完成事件
 *
 * 运行：node printer/printer_engine.test.js
 */

const assert = require('assert');
const { PrinterJob, positionKey } = require('./schematic');
const { PrinterEngine } = require('./printer_engine');

// ── 假世界 / 假 bot / 假 IO ──
function makeWorld(initial = {}) {
  /** @type {Map<string, {name:string, props:object}>} */
  const map = new Map();
  for (const [k, v] of Object.entries(initial)) {
    map.set(k, typeof v === 'string' ? { name: v, props: {} } : v);
  }
  return map;
}

function makeIo(world, inventory, log, stateFn = null) {
  let held = null;
  return {
    _log: log,
    readBlock: (x, y, z) => world.get(positionKey(x, y, z)) || { name: 'air', props: {} },
    getHeldItemName: () => held,
    selectItem: async (itemType) => {
      const n = String(itemType).replace(/^minecraft:/, '');
      if (inventory.has(n)) { held = n; return { success: true, item: n }; }
      return { success: false, error: `Item ${itemType} not found in inventory` };
    },
    placeBlock: async ({ x, y, z, face }) => {
      if (!held) return { success: false, error: 'No item in hand' };
      log.push({ x, y, z, block: held, face });
      // 假放置：把世界该格设为手持方块；props 由 stateFn(face) 决定（用于模拟不同点击面得到不同状态）
      const props = stateFn ? (stateFn(face) || {}) : {};
      world.set(positionKey(x, y, z), { name: held, props });
      return { success: true, block: { x, y, z }, placed_with: held, face };
    },
    digBlock: async ({ x, y, z }) => {
      log.push({ dig: { x, y, z } });
      world.set(positionKey(x, y, z), { name: 'air', props: {} });
      return { success: true };
    },
    moveTo: async () => ({ success: true }),
    emit: (ev, data) => { log.push({ event: ev, data }); },
  };
}

function makeBot(pos) {
  return { entity: { position: { x: pos.x, y: pos.y, z: pos.z } } };
}

async function runUntilComplete(engine, timeoutMs = 5000) {
  await engine.start();
  const t0 = Date.now();
  let s = engine.getStatus();
  while (Date.now() - t0 < timeoutMs) {
    s = engine.getStatus();
    if (s.state === 'completed' || s.state === 'stopped') break;
    await new Promise((r) => setTimeout(r, 20));
  }
  // 无论是否完成都停掉引擎，清理后台定时器（否则 T3 这类永远等待的任务会让进程挂起）
  const finalStatus = engine.getStatus();
  await engine.stop();
  return finalStatus;
}

const results = [];
async function testCase(name, fn) {
  try {
    await fn();
    results.push({ name, ok: true });
    console.log(`  ✅ ${name}`);
  } catch (e) {
    results.push({ name, ok: false, err: e });
    console.log(`  ❌ ${name}\n     ${e && e.message}`);
  }
}

(async () => {
  // ── T1：基本打印 + 对账跳过已符合目标 ──
  await testCase('T1 基本打印 + 对账跳过已完成', async () => {
    const world = makeWorld({ '0,64,0': 'stone' }); // 该格已经是目标状态
    const log = [];
    const io = makeIo(world, new Set(['stone', 'dirt']), log);
    const job = new PrinterJob('T1');
    job.addTargets([
      [0, 64, 0, 'minecraft:stone'],
      [1, 64, 0, 'minecraft:stone'],
      [2, 64, 0, 'minecraft:dirt'],
    ]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 1, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, verify: true, verifyDelayMs: 0, reconcileOnStart: true, tickIntervalMs: 5,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine);
    assert.strictEqual(s.remaining, 0, '应全部完成');
    assert.strictEqual(s.done, 3, 'done 应为 3');
    assert.strictEqual(world.get('1,64,0').name, 'stone');
    assert.strictEqual(world.get('2,64,0').name, 'dirt');
    // 只应发生 2 次放置（第 0 格由对账标记，不重复放置）
    const places = log.filter((x) => x.block);
    assert.strictEqual(places.length, 2, '只应放置 2 块，实际 ' + places.length);
  });

  // ── T2：材料分组（同材料成批） ──
  await testCase('T2 材料分组排序', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['stone', 'dirt']), log);
    const job = new PrinterJob('T2');
    // stone 4 个，dirt 2 个，全部在范围内
    job.addTargets([
      [0, 64, 0, 'stone'], [0, 64, 1, 'stone'], [0, 64, 2, 'stone'], [0, 64, 3, 'stone'],
      [2, 64, 0, 'dirt'], [2, 64, 1, 'dirt'],
    ]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 1, y: 64, z: 1 }), io, {
      range: 10, blocksPerTick: 16, verify: true, verifyDelayMs: 0, reconcileOnStart: false, tickIntervalMs: 5,
    });
    engine.loadJob(job);
    await runUntilComplete(engine);
    const seq = log.filter((x) => x.block).map((x) => x.block);
    // 前 4 次应为 stone（材料分组按数量降序），后 2 次为 dirt
    assert.deepStrictEqual(seq.slice(0, 4), ['stone', 'stone', 'stone', 'stone'], '前 4 次应为 stone: ' + seq.join(','));
    assert.deepStrictEqual(seq.slice(4, 6), ['dirt', 'dirt'], '后 2 次应为 dirt: ' + seq.join(','));
  });

  // ── T3：下落方块支撑检查 ──
  await testCase('T3 下落方块无支撑跳过 / 有支撑放置', async () => {
    const world = makeWorld({
      // (5,79,5) 下方是空气 → sand 无支撑，应跳过
      // (6,79,5) 下方是石头 → sand 有支撑，应放置
      '6,79,5': 'stone',
    });
    const log = [];
    const io = makeIo(world, new Set(['sand']), log);
    const job = new PrinterJob('T3');
    job.addTargets([
      [5, 80, 5, 'sand'], // 无支撑
      [6, 80, 5, 'sand'], // 有支撑
    ]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 5, y: 80, z: 5 }), io, {
      range: 10, blocksPerTick: 16, verify: true, verifyDelayMs: 0, reconcileOnStart: false, tickIntervalMs: 5,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine, 1500);
    const get = (k) => (world.get(k) || { name: 'air' }).name;
    // 无支撑那格不应被放置
    assert.notStrictEqual(get('5,80,5'), 'sand', '(5,80,5) 无支撑不应放置');
    // 有支撑那格应被放置
    assert.strictEqual(get('6,80,5'), 'sand', '(6,80,5) 有支撑应放置');
    // 任务未完成（无支撑格永远等待），remaining 至少为 1
    assert.ok(s.remaining >= 1, '无支撑格应保留在 remaining');
  });

  // ── T4：缺料 → 记录缺料、整组冷却、不崩溃 ──
  await testCase('T4 缺料记录与冷却', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set([]), log); // 背包空
    const job = new PrinterJob('T4');
    job.addTargets([[0, 64, 0, 'diamond_block']]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, verify: true, verifyDelayMs: 0, reconcileOnStart: false, tickIntervalMs: 10,
    });
    engine.loadJob(job);
    await engine.start();
    await new Promise((r) => setTimeout(r, 300));
    const s = engine.getStatus();
    await engine.stop();
    assert.strictEqual(s.done, 0, '缺料不应计入完成');
    assert.strictEqual(s.remaining, 1, '缺料目标应保留');
    assert.ok(s.missing.some((m) => m.item === 'diamond_block'), '应记录缺料 diamond_block: ' + JSON.stringify(s.missing));
  });

  // ── T5：包围盒与完成事件 ──
  await testCase('T5 包围盒 + 完成事件', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['stone']), log);
    const job = new PrinterJob('T5');
    job.addTargets([[10, 64, 20, 'stone'], [12, 66, 22, 'stone']]);
    job.finalize();
    assert.deepStrictEqual(job.bounds, { minX: 10, minY: 64, minZ: 20, maxX: 12, maxY: 66, maxZ: 22 }, '包围盒不对');
    const engine = new PrinterEngine(makeBot({ x: 11, y: 65, z: 21 }), io, {
      range: 12, blocksPerTick: 16, verify: true, verifyDelayMs: 0, reconcileOnStart: false, tickIntervalMs: 5,
    });
    engine.loadJob(job);
    await runUntilComplete(engine);
    const completed = log.find((x) => x.event === 'printer_completed');
    assert.ok(completed, '应发出 printer_completed 事件');
  });

  // ── T6：半砖 top → 应用 DOWN 面放置，状态匹配 ──
  await testCase('T6 半砖 top 用 DOWN 面放置', async () => {
    const world = makeWorld({});
    const log = [];
    const stateFn = (face) => (face === 'DOWN' ? { type: 'top' } : { type: 'bottom' });
    const io = makeIo(world, new Set(['stone_slab']), log, stateFn);
    const job = new PrinterJob('T6');
    job.addTargets([[0, 64, 0, 'minecraft:stone_slab', { type: 'top' }]]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, verify: true, verifyDelayMs: 0, verifyMaxAttempts: 1, reconcileOnStart: false, tickIntervalMs: 5,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine);
    const place = log.find((x) => x.block);
    assert.strictEqual(place.face, 'DOWN', '应使用 DOWN 面放 top 半砖，实际 ' + place.face);
    assert.strictEqual((world.get('0,64,0') || {}).props.type, 'top', '世界应为 top 半砖');
    assert.strictEqual(s.done, 1);
  });

  // ── T7：柱状 axis=x → 应用 EAST 面放置，状态匹配 ──
  await testCase('T7 原木 axis=x 用 EAST 面放置', async () => {
    const world = makeWorld({});
    const log = [];
    const stateFn = (face) => (face === 'EAST' ? { axis: 'x' } : { axis: 'y' });
    const io = makeIo(world, new Set(['oak_log']), log, stateFn);
    const job = new PrinterJob('T7');
    job.addTargets([[0, 64, 0, 'minecraft:oak_log', { axis: 'x' }]]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, verify: true, verifyDelayMs: 0, verifyMaxAttempts: 1, reconcileOnStart: false, tickIntervalMs: 5,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine);
    const place = log.find((x) => x.block);
    assert.strictEqual(place.face, 'EAST', '应使用 EAST 面放 axis=x 原木，实际 ' + place.face);
    assert.strictEqual((world.get('0,64,0') || {}).props.axis, 'x');
    assert.strictEqual(s.done, 1);
  });

  // ── T8：状态永远不符 → 达到上限判失败，不死循环 ──
  await testCase('T8 状态不符达上限判失败（防死循环）', async () => {
    const world = makeWorld({});
    const log = [];
    const stateFn = () => ({ type: 'bottom' }); // 无论怎么放都是 bottom，永远满足不了 top
    const io = makeIo(world, new Set(['stone_slab']), log, stateFn);
    const job = new PrinterJob('T8');
    job.addTargets([[0, 64, 0, 'minecraft:stone_slab', { type: 'top' }]]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, verify: true, verifyDelayMs: 0, verifyMaxAttempts: 1,
      reconcileOnStart: false, tickIntervalMs: 5, stateMismatchMax: 3, failCooldownMs: 1,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine, 4000);
    assert.ok(s.failed >= 1, '状态不符应判失败，实际 failed=' + s.failed);
    assert.strictEqual(s.done, 0, '状态不符不应计入完成');
  });

  // ── T9：跳过指定方块（PRINT_SKIP） ──
  await testCase('T9 跳过 skipBlocks 命中目标（不计失败）', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['stone']), log);
    const job = new PrinterJob('T9');
    job.addTargets([
      [0, 64, 0, 'minecraft:stone'],
      [1, 64, 0, 'minecraft:bedrock'], // 应被跳过
    ]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, verify: true, verifyDelayMs: 0, reconcileOnStart: false,
      tickIntervalMs: 5, skipBlocks: ['bedrock'],
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine);
    assert.strictEqual(s.done, 1, '只应放 stone 一块');
    assert.strictEqual(s.skipped, 1, '应跳过 1 个');
    assert.strictEqual(s.failed, 0, '不应有失败');
    assert.strictEqual((world.get('0,64,0') || {}).name, 'stone');
    assert.notStrictEqual((world.get('1,64,0') || { name: 'air' }).name, 'bedrock', 'bedrock 格不应被放置');
  });

  // ── T10：先挖后放（PRINT_REPLACE） ──
  await testCase('T10 allowReplace 时先挖错误方块再放', async () => {
    const world = makeWorld({ '0,64,0': 'dirt' }); // 目标格已有错误实体方块
    const log = [];
    const io = makeIo(world, new Set(['stone']), log);
    const job = new PrinterJob('T10');
    job.addTargets([[0, 64, 0, 'minecraft:stone']]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, verify: true, verifyDelayMs: 0, reconcileOnStart: false,
      tickIntervalMs: 5, allowReplace: true, digDelayMs: 0,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine);
    const dug = log.some((x) => x.dig && x.dig.x === 0 && x.dig.y === 64 && x.dig.z === 0);
    assert.ok(dug, '应先挖掉 (0,64,0) 的 dirt');
    assert.strictEqual((world.get('0,64,0') || {}).name, 'stone', '最终应为 stone');
    assert.strictEqual(s.done, 1);
  });

  // ── 汇总 ──
  const failed = results.filter((r) => !r.ok);
  console.log(`\n结果：${results.length - failed.length}/${results.length} 通过`);
  if (failed.length) {
    console.log('失败用例：', failed.map((f) => f.name).join('; '));
    process.exit(1);
  }
  console.log('全部通过 ✅');
  process.exit(0);
})();
