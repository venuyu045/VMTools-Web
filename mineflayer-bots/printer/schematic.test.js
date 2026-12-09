'use strict';
/**
 * schematic.test.js — 任务模型 + 放置方案解析 的纯逻辑单测（无需 bot/世界）。
 * 运行：node printer/schematic.test.js
 */
const assert = require('assert');
const { PrinterJob, normId, positionKey, isFallingBlockName, resolvePlacement } = require('./schematic');

const results = [];
function t(name, fn) {
  try { fn(); results.push(true); console.log('  ✅ ' + name); }
  catch (e) { results.push(false); console.log('  ❌ ' + name + '\n     ' + e.message); }
}

// ── 归一化 / 键 / 下落方块 ──
t('normId 去命名空间小写', () => {
  assert.strictEqual(normId('minecraft:Smooth_Stone'), 'smooth_stone');
  assert.strictEqual(normId('STONE'), 'stone');
  assert.strictEqual(normId(null), '');
});
t('positionKey 生成', () => {
  assert.strictEqual(positionKey(1, 2, 3), '1,2,3');
  assert.strictEqual(positionKey(1.9, -2, 3), '1,-2,3');
});
t('isFallingBlockName 判定', () => {
  assert.strictEqual(isFallingBlockName('sand'), true);
  assert.strictEqual(isFallingBlockName('minecraft:red_sand'), true);
  assert.strictEqual(isFallingBlockName('gravel'), true);
  assert.strictEqual(isFallingBlockName('white_concrete_powder'), true);
  assert.strictEqual(isFallingBlockName('stone'), false);
});

// ── 任务模型 ──
t('PrinterJob 添加/覆盖/包围盒', () => {
  const job = new PrinterJob('x');
  job.addTargets([[0, 64, 0, 'minecraft:stone'], { x: 4, y: 66, z: -2, block: 'minecraft:dirt' }]);
  assert.strictEqual(job.size, 2);
  // 同坐标覆盖
  job.addTarget(0, 64, 0, 'minecraft:oak_planks');
  assert.strictEqual(job.size, 2);
  job.finalize();
  assert.deepStrictEqual(job.bounds, { minX: 0, minY: 64, minZ: -2, maxX: 4, maxY: 66, maxZ: 0 });
  // 覆盖后 block 更新 + item 默认=block
  const t0 = job.targets.get(positionKey(0, 64, 0));
  assert.strictEqual(t0.block, 'oak_planks');
  assert.strictEqual(t0.item, 'oak_planks');
});

// ── 放置方案解析 ──
t('resolvePlacement 半砖 bottom→UP', () => {
  assert.strictEqual(resolvePlacement('oak_slab', { type: 'bottom' }).face, 'UP');
});
t('resolvePlacement 半砖 top→DOWN', () => {
  assert.strictEqual(resolvePlacement('minecraft:stone_slab', { type: 'top' }).face, 'DOWN');
});
t('resolvePlacement 半砖 double→UP(标注)', () => {
  const r = resolvePlacement('stone_slab', { type: 'double' });
  assert.strictEqual(r.face, 'UP');
  assert.ok(r.note && r.note.includes('double'));
});
t('resolvePlacement 柱状 axis', () => {
  assert.strictEqual(resolvePlacement('oak_log', { axis: 'y' }).face, 'UP');
  assert.strictEqual(resolvePlacement('oak_log', { axis: 'x' }).face, 'EAST');
  assert.strictEqual(resolvePlacement('oak_log', { axis: 'z' }).face, 'SOUTH');
});
t('resolvePlacement 朝向类→AUTO 且标实验性', () => {
  const r = resolvePlacement('oak_stairs', { facing: 'east', half: 'bottom' });
  assert.strictEqual(r.face, 'AUTO');
  assert.strictEqual(r.experimental, true);
  assert.ok(r.note);
});
t('resolvePlacement 普通方块→AUTO 非实验', () => {
  const r = resolvePlacement('stone', null);
  assert.strictEqual(r.face, 'AUTO');
  assert.strictEqual(r.experimental, false);
});

const failed = results.filter((x) => !x).length;
console.log(`\n结果：${results.length - failed}/${results.length} 通过`);
process.exit(failed ? 1 : 0);
