#!/usr/bin/env node
/**
 * check_shapes_263.js — 26.3 数据集碰撞盒完整性自测（离线，无需服务端）
 *
 * 背景（2026-12-12 事故复盘）：
 *   UMPK 777 的 block-shape-refs 未收录 26.3 的一批自定义/新增方块
 *   （*_wool_stairs/_slab、*_concrete_stairs/_slab、poplar_* 木系、straw_bed、shrub 等），
 *   导致 data/pc/26.3/blockCollisionShapes.json 缺这些方块的 shapes_ref。
 *   prismarine-block 因此得到 block.shapes = undefined，
 *   mineflayer-pathfinder 的 new Movements() 在 `block.shapes.length` 处抛异常，
 *   pathfinder 插件注入失败 → bot.pathfinder 未定义 → 所有 move_to 报
 *   "Cannot read properties of undefined (reading 'setGoal')" → bot 完全无法移动
 *   （表现为「站在床上迈不上旁边高半格的方块」）。
 *
 * 本测试校验：blocks.json 里每个方块都在 blockCollisionShapes.blocks 有映射，
 * 且映射到的 shape id 都存在于 shapes 中。任何缺失/悬空引用即失败。
 *
 * 用法：node mc-data-26.3/test/check_shapes_263.js
 */
'use strict';
const fs = require('fs');
const path = require('path');

const dir = path.join(__dirname, '..', 'data', 'pc', '26.3');
const blocks = JSON.parse(fs.readFileSync(path.join(dir, 'blocks.json'), 'utf8'));
const bcs = JSON.parse(fs.readFileSync(path.join(dir, 'blockCollisionShapes.json'), 'utf8'));
const shapes = bcs.shapes || {};
const col = bcs.blocks || {};

const missing = [];
const badRefs = [];
for (const b of blocks) {
  const ref = col[b.name];
  if (ref === undefined) { missing.push(b.name); continue; }
  const ids = Array.isArray(ref) ? ref : [ref];
  for (const i of ids) {
    if (!(String(i) in shapes)) { badRefs.push(b.name + ':' + i); break; }
  }
}

console.log('blocks=%d collision_entries=%d missing=%d badRefs=%d',
  blocks.length, Object.keys(col).length, missing.length, badRefs.length);
if (missing.length || badRefs.length) {
  console.error('FAIL 缺碰撞盒方块:', missing.slice(0, 20));
  console.error('FAIL 悬空 shape 引用:', badRefs.slice(0, 20));
  process.exit(1);
}
console.log('PASS 所有方块均有有效碰撞盒（pathfinder new Movements 不会崩溃）');
