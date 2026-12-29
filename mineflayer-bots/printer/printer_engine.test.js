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
    placeBlock: async ({ x, y, z, face, trust_down, force_look_ignore }) => {
      if (!held) return { success: false, error: 'No item in hand' };
      log.push({ x, y, z, block: held, face, trust_down, force_look_ignore });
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
    if (s.state === 'completed' || s.state === 'stopped' || s.state === 'failed') break;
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
      range: 10, blocksPerTick: 16, verify: true, verifyDelayMs: 0, reconcileOnStart: false, tickIntervalMs: 5, referenceAware: false,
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
      range: 10, blocksPerTick: 16, verify: true, verifyDelayMs: 0, reconcileOnStart: false, tickIntervalMs: 5, referenceAware: false,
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

  // ── T11：楼梯 facing 通过 bot.look(yaw) 控制（朝向准确率） ──
  await testCase('T11 楼梯 facing 由 bot.look 控制', async () => {
    const world = makeWorld({});
    const log = [];
    const lookRef = { yaw: null };
    const yawToFacing = (y) => {
      const PI = Math.PI;
      if (y === null || y === undefined) return 'north';
      if (Math.abs(y) < 1e-6) return 'south';
      if (Math.abs(y - PI / 2) < 1e-6) return 'west';
      if (Math.abs(Math.abs(y) - PI) < 1e-6) return 'north';
      if (Math.abs(y + PI / 2) < 1e-6) return 'east';
      return 'north';
    };
    const stateFn = (face) => ({ half: face === 'DOWN' ? 'top' : 'bottom', facing: yawToFacing(lookRef.yaw) });
    const io = makeIo(world, new Set(['oak_stairs']), log, stateFn);
    const bot = { entity: { position: { x: 0, y: 64, z: 0 } }, look: async (yaw) => { lookRef.yaw = yaw; } };
    const job = new PrinterJob('T11');
    job.addTargets([[0, 64, 0, 'minecraft:oak_stairs', { facing: 'east', half: 'bottom' }]]);
    job.finalize();
    const engine = new PrinterEngine(bot, io, {
      range: 8, blocksPerTick: 16, verify: true, verifyPollMs: 1, verifyTimeoutMs: 20,
      reconcileOnStart: false, tickIntervalMs: 5, stateMismatchMax: 3, failCooldownMs: 1,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine, 3000);
    const place = log.find((x) => x.block);
    assert.strictEqual(place.face, 'UP', 'bottom 楼梯应点 UP 面，实际 ' + place.face);
    assert.strictEqual((world.get('0,64,0') || {}).props.facing, 'east', '朝向应为 east');
    assert.strictEqual(s.done, 1);
  });

  // ── T12：double 半砖 → 放两次合并为双层 ──
  await testCase('T12 double 半砖放两次合并', async () => {
    const world = makeWorld({});
    const log = [];
    const stateFn = (face) => {
      const cur = world.get('0,64,0');
      if (cur && cur.name === 'oak_slab' && cur.props && cur.props.type === 'bottom') return { type: 'double' };
      return { type: 'bottom' };
    };
    const io = makeIo(world, new Set(['oak_slab']), log, stateFn);
    const job = new PrinterJob('T12');
    job.addTargets([[0, 64, 0, 'minecraft:oak_slab', { type: 'double' }]]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, verify: true, verifyPollMs: 1, verifyTimeoutMs: 20,
      reconcileOnStart: false, tickIntervalMs: 5,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine, 3000);
    const places = log.filter((x) => x.block);
    assert.strictEqual(places.length, 2, 'double 半砖应放 2 次，实际 ' + places.length);
    assert.strictEqual((world.get('0,64,0') || {}).props.type, 'double');
    assert.strictEqual(s.done, 1);
  });

  // ── T13：可替换方块（草丛）不判永久失败，可覆盖放置 ──
  await testCase('T13 可替换方块(草丛)覆盖放置不误判失败', async () => {
    const world = makeWorld({ '0,64,0': 'short_grass' });
    const log = [];
    const io = makeIo(world, new Set(['stone']), log);
    const job = new PrinterJob('T13');
    job.addTargets([[0, 64, 0, 'minecraft:stone']]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, verify: true, verifyPollMs: 1, verifyTimeoutMs: 20,
      reconcileOnStart: false, tickIntervalMs: 5,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine, 3000);
    assert.strictEqual(s.done, 1, '应覆盖草丛放上 stone');
    assert.strictEqual(s.failed, 0, '不应判失败');
    assert.strictEqual((world.get('0,64,0') || {}).name, 'stone');
  });

  // ── T14：仅剩 bot 自身站立格 → 停滞超时后标 skipped 并结束（不无限 running） ──
  await testCase('T14 仅剩 bot 站立格→停滞超时跳过并结束', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['stone']), log);
    const origPlace = io.placeBlock;
    // 模拟服务器拒绝在 bot 身体所在格放置
    io.placeBlock = async ({ x, y, z, face }) => {
      if (x === 0 && y === 64 && z === 0) return { success: false, error: 'occupied_by_player' };
      return origPlace({ x, y, z, face });
    };
    const job = new PrinterJob('T14');
    job.addTargets([[0, 64, 0, 'minecraft:stone']]); // 正好是 bot 脚所在格
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, verify: true, verifyPollMs: 1, verifyTimeoutMs: 10,
      reconcileOnStart: false, tickIntervalMs: 10, stallTimeoutMs: 30, referenceAware: false, stallAction: 'fail', failCooldownMs: 1,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine, 3000);
    assert.strictEqual(s.state, 'completed', '只剩 bot 站位格应停滞超时后结束为 completed，实际 ' + s.state);
    assert.strictEqual(s.remaining, 0, 'remaining 应归零');
    assert.strictEqual(s.skipped, 1, 'bot 站位格应计 skipped');
    assert.strictEqual(s.done, 0, '不应误计完成');
  });

  // ── T15：唯一剩余目标长期不可达（超出范围）→ 停滞超时判 failed ──
  await testCase('T15 不可达目标停滞超时判 failed', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['stone']), log);
    const job = new PrinterJob('T15');
    job.addTargets([[50, 64, 0, 'minecraft:stone']]); // 远超 range，永不成为候选
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, verify: true, verifyPollMs: 1, verifyTimeoutMs: 10,
      reconcileOnStart: false, tickIntervalMs: 10, stallTimeoutMs: 30, referenceAware: false, stallAction: 'fail',
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine, 3000);
    assert.strictEqual(s.state, 'failed', '不可达目标应停滞超时判 failed，实际 ' + s.state);
    assert.strictEqual(s.remaining, 0, 'remaining 应归零（判 failed 后）');
    assert.ok(s.failed >= 1, '应有 failed 计数');
  });

  // ── T16：正常目标 + bot 站位格混合 → 正常放完、站位格跳过、整体结束 ──
  await testCase('T16 正常目标+bot站位格混合不影响正常放置', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['stone']), log);
    const origPlace = io.placeBlock;
    io.placeBlock = async ({ x, y, z, face }) => {
      if (x === 0 && y === 64 && z === 0) return { success: false, error: 'occupied_by_player' };
      return origPlace({ x, y, z, face });
    };
    const job = new PrinterJob('T16');
    job.addTargets([
      [1, 64, 0, 'minecraft:stone'], // 正常可放
      [0, 64, 0, 'minecraft:stone'], // bot 站位格
    ]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, verify: true, verifyPollMs: 1, verifyTimeoutMs: 10,
      reconcileOnStart: false, tickIntervalMs: 10, stallTimeoutMs: 30, referenceAware: false, stallAction: 'fail', failCooldownMs: 1,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine, 4000);
    assert.strictEqual(s.state, 'completed', '混合场景应最终结束，实际 ' + s.state);
    assert.strictEqual(s.done, 1, '正常格应放上 1 块');
    assert.strictEqual(s.skipped, 1, 'bot 站位格应 skipped');
    assert.strictEqual((world.get('1,64,0') || {}).name, 'stone', '正常格应已放置');
  });

  // ── T17：站位策略控制楼梯 facing（东西南北四朝向） ──
  await testCase('T17 站位策略控制楼梯 facing（四朝向）', async () => {
    const cases = [
      { facing: 'east', stand: { x: -1, y: 64, z: 0 } },
      { facing: 'west', stand: { x: 1, y: 64, z: 0 } },
      { facing: 'south', stand: { x: 0, y: 64, z: -1 } },
      { facing: 'north', stand: { x: 0, y: 64, z: 1 } },
    ];
    for (const c of cases) {
      const world = makeWorld({});
      // R1：站位格脚下需实心——为每个 case 的站位格下方放石头
      world.set(`${c.stand.x},${c.stand.y - 1},${c.stand.z}`, { name: 'stone', props: {} });
      const log = [];
      const target = { x: 0, y: 64, z: 0 };
      const botPos = { x: 5, y: 64, z: 0 };
      const dirToFacing = (dx, dz) => {
        if (Math.abs(dx) >= Math.abs(dz)) return dx > 0 ? 'east' : 'west';
        return dz > 0 ? 'south' : 'north';
      };
      const stateFn = (face) => {
        // 用格坐标（feet 中心=格+0.5）计算从 bot 指向目标的水平方向
        const dx = target.x - botPos.x;
        const dz = target.z - botPos.z;
        return { half: face === 'DOWN' ? 'top' : 'bottom', facing: dirToFacing(dx, dz) };
      };
      const io = makeIo(world, new Set(['oak_stairs']), log, stateFn);
      io.moveTo = async ({ x, y, z }) => { botPos.x = x; botPos.y = y; botPos.z = z; log.push({ move: { x, y, z } }); return { success: true }; };
      const bot = { entity: { position: botPos } };
      const job = new PrinterJob('T17-' + c.facing);
      job.addTargets([[0, 64, 0, 'minecraft:oak_stairs', { facing: c.facing, half: 'bottom' }]]);
      job.finalize();
      const engine = new PrinterEngine(bot, io, {
        range: 8, blocksPerTick: 16, verify: true, verifyPollMs: 1, verifyTimeoutMs: 20,
        reconcileOnStart: false, tickIntervalMs: 5, stairFacingMode: 'stand', stairSettleMs: 0,
        assumeMoveAvailable: true,
      });
      engine.loadJob(job);
      const s = await runUntilComplete(engine, 3000);
      const place = log.find((x) => x.block);
      const mv = log.find((x) => x.move);
      assert.ok(mv, `[${c.facing}] 应发生站位移动`);
      assert.deepStrictEqual(mv.move, c.stand, `[${c.facing}] 站位应为背面同高 ${JSON.stringify(c.stand)}，实际 ${JSON.stringify(mv.move)}`);
      assert.strictEqual(place.face, 'UP', `[${c.facing}] bottom 楼梯点 UP`);
      assert.strictEqual((world.get('0,64,0') || {}).props.facing, c.facing, `[${c.facing}] 实际 facing`);
      assert.strictEqual(s.done, 1, `[${c.facing}] 应完成`);
    }
  });

  // ── T18：站位策略控制楼梯 facing（half=top，face=DOWN，四朝向） ──
  await testCase('T18 站位策略控制楼梯 facing（top 四朝向）', async () => {
    const cases = [
      { facing: 'east', stand: { x: -1, y: 65, z: 0 } },
      { facing: 'west', stand: { x: 1, y: 65, z: 0 } },
      { facing: 'south', stand: { x: 0, y: 65, z: -1 } },
      { facing: 'north', stand: { x: 0, y: 65, z: 1 } },
    ];
    for (const c of cases) {
      const world = makeWorld({});
      world.set(`${c.stand.x},${c.stand.y - 1},${c.stand.z}`, { name: 'stone', props: {} }); // 站位脚下实心
      const log = [];
      const target = { x: 0, y: 65, z: 0 };
      const botPos = { x: 5, y: 65, z: 0 };
      const dirToFacing = (dx, dz) => {
        if (Math.abs(dx) >= Math.abs(dz)) return dx > 0 ? 'east' : 'west';
        return dz > 0 ? 'south' : 'north';
      };
      const stateFn = (face) => {
        const dx = target.x - botPos.x;
        const dz = target.z - botPos.z;
        return { half: face === 'DOWN' ? 'top' : 'bottom', facing: dirToFacing(dx, dz) };
      };
      const io = makeIo(world, new Set(['oak_stairs']), log, stateFn);
      io.moveTo = async ({ x, y, z }) => { botPos.x = x; botPos.y = y; botPos.z = z; log.push({ move: { x, y, z } }); return { success: true }; };
      const bot = { entity: { position: botPos } };
      const job = new PrinterJob('T18-' + c.facing);
      job.addTargets([[0, 65, 0, 'minecraft:oak_stairs', { facing: c.facing, half: 'top' }]]);
      job.finalize();
      const engine = new PrinterEngine(bot, io, {
        range: 8, blocksPerTick: 16, verify: true, verifyPollMs: 1, verifyTimeoutMs: 20,
        reconcileOnStart: false, tickIntervalMs: 5, stairFacingMode: 'stand', stairSettleMs: 0,
        assumeMoveAvailable: true,
      });
      engine.loadJob(job);
      const s = await runUntilComplete(engine, 3000);
      const place = log.find((x) => x.block);
      const mv = log.find((x) => x.move);
      assert.ok(mv, `[${c.facing}] top 应发生站位移动`);
      assert.deepStrictEqual(mv.move, c.stand, `[${c.facing}] top 站位 ${JSON.stringify(c.stand)}，实际 ${JSON.stringify(mv.move)}`);
      assert.strictEqual(place.face, 'DOWN', `[${c.facing}] top 楼梯点 DOWN`);
      assert.strictEqual((world.get('0,65,0') || {}).props.half, 'top', `[${c.facing}] half 应为 top`);
      assert.strictEqual((world.get('0,65,0') || {}).props.facing, c.facing, `[${c.facing}] facing`);
      assert.strictEqual(s.done, 1, `[${c.facing}] 应完成`);
    }
  });

  // ── T19：R2 无移动原语时自动回退 stairFacingMode=none 并 warn 一次（不卡死/不误 fail） ──
  await testCase('T19 无 pathfinder → 自动回退 none 并 warn 一次', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['oak_stairs']), log); // 有 moveTo 原语但 bot 无 pathfinder
    const bot = { entity: { position: { x: 5, y: 64, z: 0 } } }; // 无 pathfinder
    const job = new PrinterJob('T19');
    job.addTargets([[0, 64, 0, 'minecraft:oak_stairs']]); // 无 state，回退后 AUTO 即可放上
    job.finalize();
    const engine = new PrinterEngine(bot, io, {
      range: 8, blocksPerTick: 16, verify: true, verifyPollMs: 1, verifyTimeoutMs: 20,
      reconcileOnStart: false, tickIntervalMs: 5, stairFacingMode: 'stand', assumeMoveAvailable: false,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine, 3000);
    assert.strictEqual(s.done, 1, '回退 none 后应正常放上（不误 fail）');
    assert.strictEqual(s.state, 'completed', '应完成，实际 ' + s.state);
    assert.strictEqual(engine.opts.stairFacingMode, 'none', '应已回退为 none');
    const warns = log.filter((e) => e && e.event === 'printer_warn');
    assert.strictEqual(warns.length, 1, '应只 warn 一次，实际 ' + warns.length);
  });

  // ── T20：批量流水线——一次连发多块 → 批量校验，计数正确 ──
  await testCase('T20 批量流水线：连发多块+批量校验计数正确', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['stone']), log);
    const job = new PrinterJob('T20');
    const targets = [];
    for (let i = 0; i < 6; i++) targets.push([i, 64, 0, 'minecraft:stone']);
    job.addTargets(targets);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, batchSize: 6, batchVerify: true, safeMode: false, referenceAware: false,
      verify: true, verifyPollMs: 1, verifyTimeoutMs: 30, reconcileOnStart: false, tickIntervalMs: 5,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine, 3000);
    assert.strictEqual(s.done, 6, '应完成 6 块，实际 ' + s.done);
    assert.strictEqual(s.remaining, 0);
    const places = log.filter((x) => x.block);
    assert.strictEqual(places.length, 6, '应发 6 次放置，实际 ' + places.length);
    // 批量证据：同一批内一次 sent 了多块，且批量校验轮次 > 0
    assert.ok(engine._stats.maxBatch >= 4, '应一次连发多块(maxBatch>=4)，实际 ' + engine._stats.maxBatch);
    assert.strictEqual(engine._stats.packetsSent, 6, '发包数应为 6，实际 ' + engine._stats.packetsSent);
    assert.ok(engine._stats.verifiedBatches >= 1, '应发生过批量校验');
  });

  // ── T21：批量校验未确认（服务器未落地）→ 绝不计入 done ──
  await testCase('T21 批量校验未确认不计 done（不假成功）', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['stone']), log);
    // 覆盖 placeBlock：返回成功但「服务器不落地」（世界不更新），模拟发包被吞/未同步
    io.placeBlock = async ({ x, y, z }) => { log.push({ x, y, z, block: 'stone', ghost: true }); return { success: true }; };
    const job = new PrinterJob('T21');
    job.addTargets([[0, 64, 0, 'stone'], [1, 64, 0, 'stone'], [2, 64, 0, 'stone'], [3, 64, 0, 'stone']]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 1, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, batchSize: 8, batchVerify: true, safeMode: false,
      verify: true, verifyPollMs: 1, verifyTimeoutMs: 30, reconcileOnStart: false,
      tickIntervalMs: 5, failCooldownMs: 500, referenceAware: false,
    });
    engine.loadJob(job);
    await engine.start();
    await new Promise((r) => setTimeout(r, 250));
    const s = engine.getStatus();
    await engine.stop();
    assert.strictEqual(s.done, 0, '未落地不应计入 done，实际 ' + s.done);
    assert.strictEqual(s.remaining, 4, '未确认目标应保留在 remaining，实际 ' + s.remaining);
    assert.ok(engine._stats.packetsSent >= 1, '应尝试过发包');
  });

  // ── T22：safeMode 生效上限 + 发包节流；高速档不受限 ──
  await testCase('T22 safeMode 生效上限与发包节流', async () => {
    const mk = (opts) => new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), makeIo(makeWorld({}), new Set(['stone']), []), opts);
    const eSafe = mk({ safeMode: true, blocksPerTick: 32, batchSize: 16, safeModeMaxPerTick: 2, safeModeMaxBatch: 3 });
    assert.strictEqual(eSafe._effectiveBlocksPerTick(), 2, 'safeMode 应把每 tick 上限压到 2');
    assert.strictEqual(eSafe._effectiveBatchSize(), 3, 'safeMode 应把批量上限压到 3');
    const eFast = mk({ safeMode: false, blocksPerTick: 32, batchSize: 16 });
    assert.strictEqual(eFast._effectiveBlocksPerTick(), 32, '高速档每 tick 上限=blocksPerTick');
    assert.strictEqual(eFast._effectiveBatchSize(), 16, '高速档批量=batchSize');
    // 发包节流计时：maxPerSec=100 → 间隔 10ms；连续 5 次至少约 40ms
    const eRate = mk({ safeMode: true, safeModeMaxPacketsPerSec: 100 });
    const t0 = Date.now();
    for (let i = 0; i < 5; i++) await eRate._awaitPacketSlot();
    const dt = Date.now() - t0;
    assert.ok(dt >= 30, 'safeMode 连续 5 次发包应被节流(>=30ms)，实际 ' + dt + 'ms');
    // 高速档不节流（立即返回）
    const eNo = mk({ safeMode: false, safeModeMaxPacketsPerSec: 1 });
    const t1 = Date.now();
    for (let i = 0; i < 5; i++) await eNo._awaitPacketSlot();
    assert.ok(Date.now() - t1 < 30, 'safeMode=false 不应节流');
  });

  // ── T23：batchVerify=false 回到逐块校验（对照/回滚路径） ──
  await testCase('T23 batchVerify=false 回逐块校验（对照/回滚）', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['stone']), log);
    const job = new PrinterJob('T23');
    job.addTargets([[0, 64, 0, 'stone'], [1, 64, 0, 'stone'], [2, 64, 0, 'stone'], [3, 64, 0, 'stone']]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 1, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 16, batchSize: 8, batchVerify: false, safeMode: false,
      verify: true, verifyPollMs: 1, verifyTimeoutMs: 20, reconcileOnStart: false, tickIntervalMs: 5,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine, 3000);
    assert.strictEqual(s.done, 4, '逐块校验也应完成 4 块，实际 ' + s.done);
    assert.strictEqual(engine._stats.batches, 0, 'batchVerify=false 不应使用批量校验');
    const places = log.filter((x) => x.block);
    assert.strictEqual(places.length, 4, '应放 4 次，实际 ' + places.length);
  });

  // ── T24：trustDown 开关透传到 placeBlock（平坦地图画快路径） ──
  await testCase('T24 trustDown 透传到 placeBlock（平坦快路径开关）', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['stone']), log);
    const job = new PrinterJob('T24');
    job.addTargets([[0, 64, 0, 'stone']]);
    job.finalize();
    const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
      range: 8, blocksPerTick: 8, batchSize: 8, batchVerify: true, safeMode: false,
      trustDown: true, verify: true, verifyPollMs: 1, verifyTimeoutMs: 20,
      reconcileOnStart: false, tickIntervalMs: 5,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine, 3000);
    assert.strictEqual(s.done, 1, '应完成 1 块');
    const place = log.find((x) => x.block);
    assert.strictEqual(place.trust_down, true, 'trustDown=true 应透传 trust_down 给 placeBlock');
  });

  // ── T25：referenceAware 分层推进（依赖块延后，不误触发垫块） ──
  await testCase('T25 referenceAware 分层推进（依赖块延后）', async () => {
    // 平台在 (0,63,0)；目标 (0,64,0) 底层 + (0,65,0) 顶层（顶层依赖底层先放）
    const run = async (referenceAware) => {
      const world = makeWorld({ '0,63,0': 'stone' });
      const log = [];
      const io = makeIo(world, new Set(['stone']), log);
      const job = new PrinterJob('T25');
      job.addTargets([[0, 64, 0, 'minecraft:stone'], [0, 65, 0, 'minecraft:stone']]);
      job.finalize();
      const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
        range: 8, blocksPerTick: 8, batchSize: 8, batchVerify: true, safeMode: false,
        referenceAware, verify: true, verifyPollMs: 1, verifyTimeoutMs: 20,
        reconcileOnStart: false, tickIntervalMs: 5,
      });
      engine.loadJob(job);
      const s = await runUntilComplete(engine, 3000);
      const seq = log.filter((x) => x.block).map((x) => [x.x, x.y, x.z].join(','));
      return { s, seq, stats: engine._stats };
    };
    // 开启：底层先放、顶层后放（不同批），最终都完成
    const on = await run(true);
    assert.strictEqual(on.s.done, 2, 'referenceAware 应最终完成 2 块，实际 ' + on.s.done);
    assert.deepStrictEqual(on.seq, ['0,64,0', '0,65,0'], '应先放下层再放上层，实际 ' + JSON.stringify(on.seq));
    assert.ok(on.stats.maxBatch <= 1, '依赖块不应同批发送，实际 maxBatch=' + on.stats.maxBatch);
    // 关闭：fake 无需真实参考，两块可同批发送
    const off = await run(false);
    assert.strictEqual(off.s.done, 2, '关闭时也应完成 2 块，实际 ' + off.s.done);
    assert.ok(off.stats.maxBatch >= 2, '关闭时两块应同批发送，实际 maxBatch=' + off.stats.maxBatch);
  });

  // ── T26：fastLook 非朝向类跳过逐块 lookAt（force_look_ignore），楼梯不受影响 ──
  await testCase('T26 fastLook 非朝向类用 force_look_ignore', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['stone', 'oak_stairs']), log);
    let lookAtCalls = 0;
    const bot = { entity: { position: { x: 0, y: 64, z: 0 } }, look: async () => {}, lookAt: async () => { lookAtCalls++; } };
    const job = new PrinterJob('T26');
    job.addTargets([[0, 64, 0, 'minecraft:stone'], [1, 64, 0, 'minecraft:stone']]);
    job.finalize();
    const engine = new PrinterEngine(bot, io, {
      range: 8, blocksPerTick: 8, batchSize: 8, batchVerify: true, safeMode: false, fastLook: true, placeInAir: false, referenceAware: false,
      verify: true, verifyPollMs: 1, verifyTimeoutMs: 20, reconcileOnStart: false, tickIntervalMs: 5,
    });
    engine.loadJob(job);
    const s = await runUntilComplete(engine, 3000);
    assert.strictEqual(s.done, 2, '应完成 2 块');
    const places = log.filter((x) => x.block);
    assert.ok(places.every((p) => p.force_look_ignore === true), '非朝向类应 force_look_ignore=true，实际 ' + JSON.stringify(places.map((p) => p.force_look_ignore)));
    assert.ok(lookAtCalls >= 1, '每批应调用一次 bot.lookAt(force)');

    // 楼梯：即使 fastLook=true 也不得用 ignore（保留真实 lookAt 决定朝向）
    const world2 = makeWorld({});
    const log2 = [];
    const io2 = makeIo(world2, new Set(['oak_stairs']), log2);
    const bot2 = { entity: { position: { x: 0, y: 64, z: 0 } }, look: async () => {}, lookAt: async () => {} };
    const job2 = new PrinterJob('T26b');
    job2.addTargets([[0, 64, 0, 'minecraft:oak_stairs', { facing: 'east', half: 'bottom' }]]);
    job2.finalize();
    const engine2 = new PrinterEngine(bot2, io2, {
      range: 8, blocksPerTick: 8, batchSize: 8, batchVerify: true, safeMode: false, fastLook: true, referenceAware: false,
      verify: true, verifyPollMs: 1, verifyTimeoutMs: 20, reconcileOnStart: false, tickIntervalMs: 5,
      stateMismatchMax: 3, failCooldownMs: 1,
    });
    engine2.loadJob(job2);
    await runUntilComplete(engine2, 2000);
    const p2 = log2.find((x) => x.block);
    assert.ok(p2 && p2.force_look_ignore === false, '楼梯不应 force_look_ignore');
  });

  // ── T27：drainPlaced 增量队列 + clearMissing 清冷却 + stripSweep resume/分区索引 ──
  await testCase('T27 drainPlaced / clearMissing / stripSweep resume', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['stone']), log);
    let movedTo = [];
    io.moveTo = async (p) => {
      movedTo.push(p);
      bot.entity.position = { x: p.x + 0.5, y: p.y, z: p.z + 0.5 };
      return { success: true };
    };
    const bot = { entity: { position: { x: 0.5, y: 65, z: 0.5 } }, look: async () => {}, lookAt: async () => {} };
    const job = new PrinterJob('T27');
    job.addTargets([[0, 64, 0, 'minecraft:stone'], [1, 64, 0, 'minecraft:stone'], [2, 64, 0, 'minecraft:stone']]);
    job.finalize();
    const engine = new PrinterEngine(bot, io, {
      range: 6, blocksPerTick: 8, batchSize: 8, batchVerify: true, safeMode: false,
      stripSweep: true, bandRadius: 3, verify: true, verifyPollMs: 1, verifyTimeoutMs: 20,
      reconcileOnStart: false, tickIntervalMs: 5,
    });
    engine.loadJob(job);
    engine.missing.set('minecraft:oak_planks', 2);
    engine._itemCooldowns.set('minecraft:oak_planks', Date.now() + 60000);
    engine.clearMissing(['oak_planks']);
    assert.strictEqual(engine.missing.size, 0, 'clearMissing 应清掉缺失记录');
    assert.strictEqual(engine._itemCooldowns.size, 0, 'clearMissing 应清掉冷却');

    const s = await runUntilComplete(engine, 3000);
    assert.strictEqual(s.done, 3, 'stripSweep 应完成 3 块，实际 ' + s.done);
    const drained = engine.drainPlaced(10);
    assert.strictEqual(drained.length, 3, 'drainPlaced 应排出 3 个已放置坐标');
    assert.strictEqual(engine.drainPlaced(10).length, 0, '二次 drainPlaced 应为空');
    assert.ok(movedTo.length >= 1, 'stripSweep 应走 StripLoop');
  });

  // ── T28：pause/resume 不误扣停滞时间 + ws_protocol 0血/0饱食不被 || 20 吞掉 ──
  await testCase('T28 pause/resume stall guard & zero health/food preservation', async () => {
    const world = makeWorld({});
    const log = [];
    const io = makeIo(world, new Set(['stone']), log);
    const bot = { entity: { position: { x: 0.5, y: 64, z: 0.5 } }, look: async () => {}, lookAt: async () => {} };
    const job = new PrinterJob('T28');
    job.addTargets([[0, 64, 0, 'minecraft:stone'], [1, 64, 0, 'minecraft:stone']]);
    job.finalize();
    const engine = new PrinterEngine(bot, io, {
      range: 6, blocksPerTick: 8, batchSize: 8, batchVerify: true, safeMode: false,
      verify: true, verifyPollMs: 1, verifyTimeoutMs: 20, reconcileOnStart: false,
      tickIntervalMs: 5, stallTimeoutMs: 40, stallAction: 'fail',
    });
    engine.loadJob(job);
    engine.state = 'running';
    engine._stallRefAt = Date.now() - 10;
    engine.pause();
    await new Promise((r) => setTimeout(r, 60)); // 暂停时长超过 stallTimeoutMs=40
    engine.resume();
    assert.ok(Date.now() - engine._stallRefAt < 35, 'resume 应扣除暂停时间，不得瞬间触发 stallTimeoutMs');
    await engine.stop();

    const { createStatusUpdate } = require('../ws_protocol');
    const stZero = createStatusUpdate({
      entity: { position: { x: 1, y: 64, z: 2 }, yaw: 0, pitch: 0 },
      health: 0,
      food: 0,
      username: 'TestBot',
    });
    assert.strictEqual(stZero.bot_status.health, 0, 'health=0 不得被 || 20 变成 20');
    assert.strictEqual(stZero.bot_status.food, 0, 'food=0 不得被 || 20 变成 20');
  });

  // ── T-PlaceInAir：凭空放置开关透传 ──
  await testCase('T-PlaceInAir 凭空放置开关透传（true/false）', async () => {
    const { positionKey } = require('./schematic');
    const mk = () => {
      const world = new Map();
      const captured = [];
      let held = null;
      const io = {
        readBlock: (x, y, z) => world.get(positionKey(x, y, z)) || { name: 'air', props: {} },
        getHeldItemName: () => held,
        selectItem: async (it) => { held = String(it).replace(/^minecraft:/, ''); return { success: true, item: held }; },
        placeBlock: async (p) => {
          captured.push(p);
          world.set(positionKey(p.x, p.y, p.z), { name: held, props: {} });
          return { success: true, block: { x: p.x, y: p.y, z: p.z }, placed_with: held, face: p.face };
        },
        digBlock: async () => ({ success: true }),
        moveTo: async () => ({ success: true }),
        emit: () => {},
      };
      return { world, captured, io };
    };
    // placeInAir=true → place_in_air 应为 true
    {
      const { captured, io } = mk();
      const job = new PrinterJob('TPA');
      job.addTargets([[0, 64, 0, 'stone'], [1, 64, 0, 'stone']]);
      job.finalize();
      const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
        range: 8, blocksPerTick: 16, verify: true, verifyDelayMs: 0,
        reconcileOnStart: false, referenceAware: false, tickIntervalMs: 5, placeInAir: true,
      });
      engine.loadJob(job);
      await runUntilComplete(engine);
      assert.ok(captured.length >= 2, '应有放置调用');
      assert.ok(captured.every((p) => p.place_in_air === true), 'placeInAir=true 应透传 place_in_air=true');
    }
    // 默认（2026-12-13 起 DEFAULT placeInAir=true）→ 不传也应透传 place_in_air=true
    {
      const { captured, io } = mk();
      const job = new PrinterJob('TPA2');
      job.addTargets([[0, 64, 0, 'stone']]);
      job.finalize();
      const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
        range: 8, blocksPerTick: 16, verify: true, verifyDelayMs: 0,
        reconcileOnStart: false, referenceAware: false, tickIntervalMs: 5,
      });
      engine.loadJob(job);
      await runUntilComplete(engine);
      assert.ok(captured.length >= 1, '默认应有放置调用');
      assert.ok(captured.every((p) => p.place_in_air === true), '默认应透传 place_in_air=true（默认开启）');
    }
    // 显式 placeInAir=false → 应透传 false（用于严格服回退）
    {
      const { captured, io } = mk();
      const job = new PrinterJob('TPA3');
      job.addTargets([[0, 64, 0, 'stone']]);
      job.finalize();
      const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
        range: 8, blocksPerTick: 16, verify: true, verifyDelayMs: 0,
        reconcileOnStart: false, referenceAware: false, tickIntervalMs: 5, placeInAir: false,
      });
      engine.loadJob(job);
      await runUntilComplete(engine);
      assert.ok(captured.length >= 1, '应有放置调用');
      assert.ok(captured.every((p) => p.place_in_air === false), 'placeInAir=false 应透传 place_in_air=false');
    }
  });

  // ── T-V3：轻松放置协议 V3 开关（accuratePlacementV3）──
  await testCase('T-V3 accuratePlacementV3 开关：关=原行为，开=传 cursorX 位打包编码', async () => {
    const { positionKey } = require('./schematic');
    const mk = () => {
      const world = new Map();
      const captured = [];
      let held = null;
      const io = {
        readBlock: (x, y, z) => world.get(positionKey(x, y, z)) || { name: 'air', props: {} },
        getHeldItemName: () => held,
        selectItem: async (it) => { held = String(it).replace(/^minecraft:/, ''); return { success: true, item: held }; },
        placeBlock: async (p) => {
          captured.push(p);
          // 假放置：按目标 state 设置方块属性，让校验通过
          world.set(positionKey(p.x, p.y, p.z), { name: held, props: { facing: 'east', half: 'bottom', shape: 'straight' } });
          return { success: true, block: { x: p.x, y: p.y, z: p.z }, placed_with: held, face: p.face };
        },
        digBlock: async () => ({ success: true }),
        moveTo: async () => ({ success: true }),
        emit: () => {},
      };
      return { captured, io };
    };
    const state = { facing: 'east', half: 'bottom', shape: 'straight' };
    // 开关关（默认）：不传 V3 的 cursorX 字段，行为与原实现完全一致
    {
      const { captured, io } = mk();
      const job = new PrinterJob('TV3-off');
      job.addTargets([[0, 64, 0, 'minecraft:oak_stairs', state]]);
      job.finalize();
      const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
        range: 8, blocksPerTick: 1, verify: true, verifyPollMs: 1, verifyTimeoutMs: 20,
        reconcileOnStart: false, referenceAware: false, tickIntervalMs: 5, placeInAir: false,
      });
      engine.loadJob(job);
      await runUntilComplete(engine, 2000);
      assert.ok(captured.length >= 1, '开关关应有放置调用');
      assert.ok(captured.every((p) => p.cursorX === undefined), '开关关不得带 V3 cursorX 字段');
      assert.ok(captured.every((p) => p.accuratePlacementV3 === undefined), '开关关不得带 accuratePlacementV3 字段');
    }
    // 开关开：楼梯 facing=east/half=bottom/shape=straight → protocolValue=26，cursorX=28.5
    {
      const { captured, io } = mk();
      const job = new PrinterJob('TV3-on');
      job.addTargets([[0, 64, 0, 'minecraft:oak_stairs', state]]);
      job.finalize();
      const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
        range: 8, blocksPerTick: 1, verify: true, verifyPollMs: 1, verifyTimeoutMs: 20,
        reconcileOnStart: false, referenceAware: false, tickIntervalMs: 5, placeInAir: false,
        accuratePlacementV3: true,
      });
      engine.loadJob(job);
      await runUntilComplete(engine, 2000);
      assert.ok(captured.length >= 1, '开关开应有放置调用');
      const p = captured[0];
      assert.strictEqual(p.accuratePlacementV3, true, '应标记 accuratePlacementV3');
      assert.strictEqual(p.protocolValue, 26, 'V3 位打包 protocolValue 应为 26');
      assert.strictEqual(p.cursorX, 28.5, 'cursorX 应为 2.5 + 26 = 28.5');
    }
    // 开关开 + 无可编码状态（普通石头）：安全回退，不传 cursorX 字段
    {
      const { captured, io } = mk();
      const job = new PrinterJob('TV3-fallback');
      job.addTargets([[0, 64, 0, 'minecraft:stone']]);
      job.finalize();
      const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), io, {
        range: 8, blocksPerTick: 1, verify: true, verifyPollMs: 1, verifyTimeoutMs: 20,
        reconcileOnStart: false, referenceAware: false, tickIntervalMs: 5, placeInAir: true,
        accuratePlacementV3: true,
      });
      engine.loadJob(job);
      await runUntilComplete(engine, 2000);
      assert.ok(captured.length >= 1, '应有放置调用');
      assert.ok(captured.every((p) => p.cursorX === undefined), '无可编码状态应回退（不传 cursorX）');
    }
  });

  // ── T29：2026-12-20 性能优化回归（placeInAir 跳过批前 lookAt / 手持粘性 / 显式条带方向 / 批量校验提前收敛）──
  await testCase('T29 placeInAir 跳过 lookAt + 手持粘性 + 显式条带方向 + 批量校验提前收敛', async () => {
    // 1) placeInAir=true + 简单整块：跳过批前 lookAt
    {
      const world = makeWorld({});
      const log = [];
      const io = makeIo(world, new Set(['stone']), log);
      let lookAtCalls = 0;
      const bot = { entity: { position: { x: 0, y: 64, z: 0 } }, look: async () => {}, lookAt: async () => { lookAtCalls++; } };
      const job = new PrinterJob('T29a');
      job.addTargets([[0, 64, 0, 'minecraft:stone'], [1, 64, 0, 'minecraft:stone']]);
      job.finalize();
      const engine = new PrinterEngine(bot, io, {
        range: 8, blocksPerTick: 8, batchSize: 8, batchVerify: true, safeMode: false,
        fastLook: true, placeInAir: true, referenceAware: false,
        verify: true, verifyPollMs: 1, verifyTimeoutMs: 20, reconcileOnStart: false, tickIntervalMs: 5,
      });
      engine.loadJob(job);
      const s = await runUntilComplete(engine, 2000);
      assert.strictEqual(s.done, 2, '应完成 2 块');
      assert.strictEqual(lookAtCalls, 0, 'placeInAir=true 简单整块应跳过批前 lookAt');
    }
    // 2) 手持粘性：当前手持红方块(1个)优先于白方块(3个)先放
    {
      const world = makeWorld({});
      const io = makeIo(world, new Set(['red_concrete', 'white_concrete']), []);
      io.getHeldItemName = () => 'red_concrete';
      const bot = { entity: { position: { x: 0, y: 64, z: 0 } } };
      const engine = new PrinterEngine(bot, io, { bandScan: false });
      const ordered = engine._orderWithinBatch([
        { target: { x: 0, y: 64, z: 0 }, item: 'white_concrete' },
        { target: { x: 1, y: 64, z: 0 }, item: 'white_concrete' },
        { target: { x: 2, y: 64, z: 0 }, item: 'white_concrete' },
        { target: { x: 3, y: 64, z: 0 }, item: 'red_concrete' },
      ], 1);
      assert.strictEqual(ordered[0].item, 'red_concrete', '应优先放置当前手持材料减少换手');
    }
    // 3) 显式 stripStartDirection=-1 + stripBandCenter 保留条带方向与中线
    {
      const bot = { entity: { position: { x: 10, y: 65, z: 5 } } };
      const engine = new PrinterEngine(bot, makeIo(makeWorld({}), new Set(['stone']), []), {
        stripSweep: true, stripBandAxis: 'z', stripStartDirection: -1, stripBandCenter: 4,
      });
      const job = new PrinterJob('T29c');
      job.addTargets([[0, 64, 1, 'stone'], [10, 64, 7, 'stone']]);
      job.finalize();
      engine.loadJob(job);
      assert.strictEqual(engine.strips.length, 1, '显式单段应生成 1 条带');
      assert.strictEqual(engine.strips[0].direction, -1, '应保持显式方向 -1');
      assert.strictEqual(engine.strips[0].center, 4, '应保持显式带中线 4');
    }
    // 4) _batchVerify 提前收敛：第 1 块立即确认，第 2 块永不确认 → 不等满 600ms 超时
    {
      const world = makeWorld({});
      const engine = new PrinterEngine(makeBot({ x: 0, y: 64, z: 0 }), {
        readBlock: (x) => (x === 0 ? { name: 'stone', props: {} } : { name: 'air', props: {} }),
        emit: () => {},
      }, { verifyPollMs: 10, verifyTimeoutMs: 600, verifyEarlyExitMs: 80 });
      const t1 = { key: '0,64,0', x: 0, y: 64, z: 0, block: 'stone', item: 'stone' };
      const t2 = { key: '1,64,0', x: 1, y: 64, z: 0, block: 'stone', item: 'stone' };
      engine.remaining.set(t1.key, t1);
      engine.remaining.set(t2.key, t2);
      const t0 = Date.now();
      const okCount = await engine._batchVerify([{ cand: { target: t1 }, target: t1 }, { cand: { target: t2 }, target: t2 }]);
      const elapsed = Date.now() - t0;
      assert.strictEqual(okCount, 1, '应确认 1 块');
      assert.ok(elapsed < 400, `应提前收敛而非等满 600ms，实际 ${elapsed}ms`);
    }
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
