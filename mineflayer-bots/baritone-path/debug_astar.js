/**
 * debug_astar.js —— 打印 A* 结果，定位对角爬升/寻路问题（已适配新版 expander API）
 * 用法：node baritone-path/debug_astar.js
 */
const { World } = require('./world');
const { findPath } = require('./astar');

const blocks = new Map();
for (let x = -3214; x <= -3210; x++) for (let z = 5395; z <= 5399; z++) {
  blocks.set(`${x},68,${z}`, 'white_concrete');
}
for (let x = -3214; x <= -3210; x++) blocks.set(`${x},69,5398`, 'black_concrete');
const mockBot = {
  blockAt(pos) {
    const { x, y, z } = pos;
    if (y <= 67) return { name: 'stone', boundingBox: 'block' };
    const key = `${x},${y},${z}`;
    if (blocks.has(key)) return { name: blocks.get(key), boundingBox: 'block' };
    return { name: 'air', boundingBox: 'empty' };
  },
};
const w = new World(mockBot);
const sx = -3212, sy = 69, sz = 5397;
const goalX = -3211, goalY = 70, goalZ = 5398;

const path = findPath(w, { x: sx, y: sy, z: sz }, goalX, goalY, goalZ, 1);
if (!path) {
  console.log('✗ 未找到路径');
} else {
  console.log(`✓ 路径 ${path.length} 段${path.partial ? '（部分）' : ''}:`);
  for (const m of path) {
    console.log(`  ${m.name} (${m.from.x},${m.from.y},${m.from.z}) -> (${m.to.x},${m.to.y},${m.to.z})`);
  }
}
