'use strict';
/**
 * schematic.test.js — 任务模型 + 放置方案解析 的纯逻辑单测（无需 bot/世界）。
 * 运行：node printer/schematic.test.js
 */
const assert = require('assert');
const { PrinterJob, normId, positionKey, isFallingBlockName, isSlabBlock, isStairBlock, isTrapdoorBlock, isFenceGateBlock, directionYaw, resolvePlacement, encodeAccuratePlacementV3 } = require('./schematic');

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
t('resolvePlacement 楼梯 bottom+facing → face UP + yaw', () => {
  const r = resolvePlacement('minecraft:oak_stairs', { facing: 'east', half: 'bottom' });
  assert.strictEqual(r.face, 'UP');
  assert.strictEqual(r.experimental, false);
  assert.strictEqual(r.lookYaw, directionYaw('east'));
  assert.ok(r.lookYaw !== null && r.lookYaw !== undefined);
});
t('resolvePlacement 楼梯 top+facing → face DOWN + yaw', () => {
  const r = resolvePlacement('oak_stairs', { facing: 'north', half: 'top' });
  assert.strictEqual(r.face, 'DOWN');
  assert.strictEqual(r.lookYaw, directionYaw('north'));
});
t('resolvePlacement 楼梯 无facing → face 确定但仍标实验性', () => {
  const r = resolvePlacement('oak_stairs', { half: 'bottom' });
  assert.strictEqual(r.face, 'UP');
  assert.strictEqual(r.experimental, true);
});
t('resolvePlacement double 半砖 passes=2', () => {
  const r = resolvePlacement('oak_slab', { type: 'double' });
  assert.strictEqual(r.face, 'UP');
  assert.strictEqual(r.passes, 2);
});
t('resolvePlacement 其他朝向类（告示）仍 AUTO 实验性', () => {
  const r = resolvePlacement('oak_sign', { rotation: '8' });
  assert.strictEqual(r.face, 'AUTO');
  assert.strictEqual(r.experimental, true);
});
t('isSlabBlock / isStairBlock / directionYaw', () => {
  assert.strictEqual(isSlabBlock('minecraft:oak_slab'), true);
  assert.strictEqual(isSlabBlock('stone'), false);
  assert.strictEqual(isStairBlock('oak_stairs'), true);
  assert.strictEqual(isStairBlock('oak_slab'), false);
  // 2026-12-16 修 K1：mineflayer yaw = π − 原版 yaw → north/south 与原版相反
  assert.strictEqual(directionYaw('north'), 0);
  assert.strictEqual(directionYaw('south'), Math.PI);
  assert.strictEqual(directionYaw('west'), Math.PI / 2);
  assert.strictEqual(directionYaw('east'), -Math.PI / 2);
  assert.strictEqual(directionYaw('unknown'), null);
});
t('resolvePlacement 普通方块→AUTO 非实验', () => {
  const r = resolvePlacement('stone', null);
  assert.strictEqual(r.face, 'AUTO');
  assert.strictEqual(r.experimental, false);
});

// ── 活板门 / 栅栏门（§3.6 状态放置增强）──
t('resolvePlacement 活板门 bottom+facing → face UP + yaw', () => {
  const r = resolvePlacement('minecraft:oak_trapdoor', { facing: 'east', half: 'bottom' });
  assert.strictEqual(r.face, 'UP');
  assert.strictEqual(r.experimental, false);
  assert.strictEqual(r.lookYaw, directionYaw('east'));
  assert.strictEqual(r.lookPitch, 0);
});
t('resolvePlacement 活板门 top+facing → face DOWN + yaw', () => {
  const r = resolvePlacement('oak_trapdoor', { facing: 'north', half: 'top' });
  assert.strictEqual(r.face, 'DOWN');
  assert.strictEqual(r.lookYaw, directionYaw('north'));
});
t('resolvePlacement 活板门 四向 facing → 各自 yaw', () => {
  for (const f of ['north', 'east', 'south', 'west']) {
    const r = resolvePlacement('oak_trapdoor', { facing: f, half: 'bottom' });
    assert.strictEqual(r.face, 'UP');
    assert.strictEqual(r.lookYaw, directionYaw(f));
    assert.strictEqual(r.experimental, false);
  }
});
t('resolvePlacement 活板门 无 facing → experimental', () => {
  const r = resolvePlacement('oak_trapdoor', { half: 'bottom' });
  assert.strictEqual(r.face, 'UP');
  assert.strictEqual(r.lookYaw, null);
  assert.strictEqual(r.experimental, true);
});
t('resolvePlacement 栅栏门 facing → lookYaw（无 half 时 face 仍 AUTO）', () => {
  const r = resolvePlacement('minecraft:oak_fence_gate', { facing: 'south' });
  assert.strictEqual(r.lookYaw, directionYaw('south'));
  assert.strictEqual(r.experimental, false);
  assert.strictEqual(r.face, 'AUTO');
});
t('resolvePlacement 栅栏门 half top/bottom → face DOWN/UP + yaw', () => {
  const r1 = resolvePlacement('oak_fence_gate', { facing: 'west', half: 'top' });
  assert.strictEqual(r1.face, 'DOWN');
  assert.strictEqual(r1.lookYaw, directionYaw('west'));
  const r2 = resolvePlacement('oak_fence_gate', { facing: 'west', half: 'bottom' });
  assert.strictEqual(r2.face, 'UP');
  assert.strictEqual(r2.lookYaw, directionYaw('west'));
});
t('resolvePlacement 栅栏门 无 facing → experimental', () => {
  const r = resolvePlacement('oak_fence_gate', { half: 'bottom' });
  assert.strictEqual(r.face, 'UP');
  assert.strictEqual(r.experimental, true);
});
t('isTrapdoorBlock / isFenceGateBlock 判定', () => {
  assert.strictEqual(isTrapdoorBlock('minecraft:oak_trapdoor'), true);
  assert.strictEqual(isTrapdoorBlock('oak_door'), false);
  assert.strictEqual(isFenceGateBlock('oak_fence_gate'), true);
  assert.strictEqual(isFenceGateBlock('oak_fence'), false);
});
t('resolvePlacement 门类不误判为 trapdoor/fence_gate（保持旧行为）', () => {
  const r = resolvePlacement('oak_door', { facing: 'north', half: 'bottom' });
  assert.strictEqual(r.face, 'AUTO');
  assert.strictEqual(r.lookYaw, null);
  assert.strictEqual(r.experimental, true);
});


// ── 轻松放置协议 V3（Accurate Block Placement）编码 ──
t('V3 楼梯 facing=east half=bottom shape=straight → protocolValue=26, cursorX=28.5', () => {
  const v = encodeAccuratePlacementV3('minecraft:oak_stairs', { facing: 'east', half: 'bottom', shape: 'straight' });
  assert.ok(v && v.eligible);
  assert.strictEqual(v.protocolValue, 26);
  assert.strictEqual(v.cursorX, 28.5);
  assert.strictEqual(v.cursorXOffset, 28);
});
t('V3 观察者 facing=east 按 Direction 3D data value 位打包 → 10', () => {
  const v = encodeAccuratePlacementV3('observer', { facing: 'east' });
  assert.strictEqual(v.protocolValue, 10); // east=5, 5<<1
  assert.strictEqual(v.cursorX, 12.5);
});
t('V3 中继器 delay=3 + facing=north → 位打包 36', () => {
  const v = encodeAccuratePlacementV3('repeater', { facing: 'north', delay: '3' });
  assert.strictEqual(v.protocolValue, 36); // north=2<<1 | 2<<4
});
t('V3 活板门 open=true 也编码（白名单 bool）→ 38', () => {
  const v = encodeAccuratePlacementV3('oak_trapdoor', { facing: 'south', half: 'top', open: 'true' });
  assert.strictEqual(v.protocolValue, 38);
});
t('V3 无状态 / 无属性 / 非法方向 → null 安全回退（不抛异常）', () => {
  assert.strictEqual(encodeAccuratePlacementV3('stone', null), null);
  assert.strictEqual(encodeAccuratePlacementV3('stone', {}), null);
  assert.strictEqual(encodeAccuratePlacementV3(null, null), null);
  assert.strictEqual(encodeAccuratePlacementV3('oak_stairs', { facing: 'diagonal' }), null);
});
t('V3 黑名单 waterlogged/powered 不参与位打包', () => {
  const a = encodeAccuratePlacementV3('oak_stairs', { facing: 'east', half: 'bottom', shape: 'straight' });
  const b = encodeAccuratePlacementV3('oak_stairs', { facing: 'east', half: 'bottom', shape: 'straight', waterlogged: 'true', powered: 'true' });
  assert.strictEqual(a.protocolValue, b.protocolValue);
});

const failed = results.filter((x) => !x).length;
console.log(`\n结果：${results.length - failed}/${results.length} 通过`);
process.exit(failed ? 1 : 0);
