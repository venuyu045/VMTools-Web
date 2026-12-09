/**
 * debug_ascend.js —— 诊断 ASCEND_S 从 (-3212,69,5397) 出发的合法性（适配新版 expander API）
 * 用法：node baritone-path/debug_ascend.js
 */
const { World } = require('./world');
const { allMoves } = require('./moves');

const blocks = new Map();
for (let x = -3214; x <= -3210; x++) for (let z = 5395; z <= 5399; z++) {
  blocks.set(`${x},68,${z}`, 'white_concrete');
}
for (let x = -3214; x <= -3210; x++) {
  blocks.set(`${x},69,5398`, 'black_concrete');
}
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

// 检查关键方块
console.log('canWalkOn(-3211,68,5397):', w.canWalkOn(-3211, 68, 5397));
console.log('canWalkThrough(-3211,69,5397):', w.canWalkThrough(-3211, 69, 5397));
console.log('canWalkOn(-3211,69,5398):', w.canWalkOn(-3211, 69, 5398));
console.log('canWalkThrough(-3211,70,5398):', w.canWalkThrough(-3211, 70, 5398));
console.log('canWalkThrough(-3211,71,5398):', w.canWalkThrough(-3211, 71, 5398));
console.log('canWalkThrough(-3211,70,5397):', w.canWalkThrough(-3211, 70, 5397));
console.log('canWalkThrough(-3211,71,5397):', w.canWalkThrough(-3211, 71, 5397));

// 直接用 expander 测移动
const moves = allMoves();
function expandOf(name, x, y, z) {
  const m = moves.find(mm => mm.name === name);
  if (!m) return `(无 ${name})`;
  return m.expand(w, x, y, z);
}
console.log('TRAVERSE_E @(-3212,69,5397):', expandOf('TRAVERSE_E', -3212, 69, 5397));
console.log('ASCEND_S   @(-3212,69,5397):', expandOf('ASCEND_S', -3212, 69, 5397));
console.log('ASCEND_E   @(-3212,69,5397):', expandOf('ASCEND_E', -3212, 69, 5397));
console.log('TRAVERSE_E 后 ASCEND_S @(-3211,69,5397):', expandOf('ASCEND_S', -3211, 69, 5397));
