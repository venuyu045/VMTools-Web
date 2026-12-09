/**
 * test_executor_mock.js —— 执行器基础单测（不依赖真实服务器）
 * 仅验证：移动种类归类、PILLAR 转 scaffold、无实体保护。
 * 真实「控制键→位移」行为需在真实 mineflayer 客户端上验证（见交付报告「验证边界」）。
 */
const { executeMovement, moveKind } = require('./executor');

let PASS = 0, FAIL = 0;
function assert(c, m) { if (c) { PASS++; console.log('PASS:', m); } else { FAIL++; console.error('FAIL:', m); } }

assert(moveKind({ name: 'TRAVERSE_E' }) === 'traverse', 'TRAVERSE → traverse');
assert(moveKind({ name: 'DIAGONAL_SE' }) === 'diagonal', 'DIAGONAL → diagonal');
assert(moveKind({ name: 'ASCEND_E' }) === 'ascend', 'ASCEND → ascend');
assert(moveKind({ name: 'PARKOUR2_S' }) === 'parkour', 'PARKOUR → parkour');
assert(moveKind({ name: 'DESCEND_E', dy: -1 }) === 'descend', 'DESCEND → descend');
assert(moveKind({ name: 'FALL', dy: -3 }) === 'descend', 'FALL → descend');
assert(moveKind({ name: 'PILLAR' }) === 'place', 'PILLAR → place');

function makeBot() {
  return {
    entity: { position: { x: 0, y: 69, z: 0 }, onGround: true },
    controlState: {},
    setControlState(k, v) { this.controlState[k] = v; },
    lookAt() { return Promise.resolve(); },
  };
}

(async () => {
  // PILLAR → need_place（交给上层 scaffold 兜底）
  const bot1 = makeBot();
  const r1 = await executeMovement(bot1, { name: 'PILLAR', dy: 1, to: { x: 0, y: 70, z: 0 } }, {});
  assert(r1 && !r1.success && String(r1.reason).startsWith('need_place:'), 'PILLAR 返回 need_place');

  // 无 entity → no_entity
  const bot2 = { entity: null, controlState: {}, setControlState() {}, lookAt() { return Promise.resolve(); } };
  const r2 = await executeMovement(bot2, { name: 'TRAVERSE_E', dy: 0, to: { x: 1, y: 69, z: 0 } }, {});
  assert(r2 && !r2.success && r2.reason === 'no_entity', '无 entity 返回 no_entity');

  console.log(`\n========== 结果: PASS=${PASS} FAIL=${FAIL} ==========`);
  process.exitCode = FAIL ? 1 : 0;
})();
