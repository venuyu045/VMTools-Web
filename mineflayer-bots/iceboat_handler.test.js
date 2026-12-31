'use strict';
/**
 * iceboat_handler.test.js — handlers/iceboat.js 协议与状态机单元测试（无需真实服务器）
 * 运行: node --test mineflayer-bots/iceboat_handler.test.js
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const EventEmitter = require('node:events');
const fs = require('node:fs');
const path = require('node:path');

const { createIceboatHandlers } = require('./handlers/iceboat');

function makeMockBot(worldBlocks = {}) {
  const bot = new EventEmitter();
  bot.entity = { position: { x: 3282.5, y: 64, z: 7727.5, distanceTo: (o) => Math.hypot(3282.5 - o.x, 7727.5 - o.z) } };
  bot.vehicle = { id: 99, name: 'oak_boat', position: { x: 3282.5, y: 64, z: 7727.5 } };
  bot.entities = { 99: bot.vehicle };
  const writes = [];
  const client = new EventEmitter();
  client.state = 'play';
  client.write = (name, payload) => writes.push({ name, payload });
  bot._client = client;
  bot.blockAt = (pos) => {
    const key = `${pos.x},${pos.y},${pos.z}`;
    const name = worldBlocks[key] !== undefined ? worldBlocks[key] : 'air';
    return { name };
  };
  bot.mount = () => {};
  return { bot, writes };
}

test('iceboat handler 加载真实方案并验证 26.3 发包顺序与发车门开闸触发', async () => {
  const planPath = path.join(__dirname, 'iceboat', 'plans', 'robust_demo.json');
  const plan = JSON.parse(fs.readFileSync(planPath, 'utf8'));
  const events = [];
  // 初始发车门关闭（cherry_fence）
  const blocks = { '3281,64,7727': 'cherry_fence' };
  const { bot, writes } = makeMockBot(blocks);
  const h = createIceboatHandlers(bot, {
    broadcast: (ev) => events.push(ev),
    createEvent: (event, data) => ({ event, data }),
  });

  const loadRes = await h.methods.iceboat_load_plan({ plan });
  assert.equal(loadRes.ok, true);
  assert.ok(loadRes.trajectory_len > 500);

  const startRes = await h.methods.iceboat_start({ laps: 1, wait_for_gate: true, mode: 'mpc' });
  assert.equal(startRes.ok, true);
  assert.equal(startRes.status.state, 'STAGING');

  // 推进数个 tick，应完成对齐并进入 WAIT_GATE
  for (let i = 0; i < 6; i++) bot.emit('physicsTick');
  const st1 = (await h.methods.iceboat_status()).status;
  assert.equal(st1.state, 'WAIT_GATE');

  // 模拟开闸（cherry_fence -> air）
  blocks['3281,64,7727'] = 'air';
  writes.length = 0;
  bot.emit('physicsTick'); // 检测开闸切 RACING
  bot.emit('physicsTick'); // 首 tick 竞速发包

  const st2 = (await h.methods.iceboat_status()).status;
  assert.equal(st2.state, 'RACING');
  // 核实单 tick 严格发包序：player_input → steer_boat → vehicle_move（不手动双发 tick_end）
  const names = writes.slice(-3).map((w) => w.name);
  assert.deepEqual(names, ['player_input', 'steer_boat', 'vehicle_move']);
  assert.equal(writes.some((w) => w.name === 'tick_end'), false, 'handler 绝不能双发 tick_end');

  // 模拟服务端 S2C vehicle_move 拉回
  bot._client.emit('vehicle_move', { x: 3284.0, y: 64.0, z: 7729.0, yaw: 90, pitch: 0 });
  const st3 = (await h.methods.iceboat_status()).status;
  assert.equal(st3.pullback_count, 1);

  h.cleanup();
});
