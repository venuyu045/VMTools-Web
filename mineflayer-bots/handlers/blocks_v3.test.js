'use strict';

// blocks.js 轻松放置协议 V3（cursorX → _genericPlace options.delta）接线单测
const assert = require('assert');
const { Vec3 } = require('vec3');
const blocksModule = require('./blocks');

function makeMockBot(worldMap) {
  const calls = [];
  const bot = {
    heldItem: { name: 'oak_stairs', type: 123, count: 16 },
    entity: { position: new Vec3(0, 64, 0), yaw: 0, onGround: true },
    world: { hasChunk: () => true },
    inventory: { items: () => [] },
    blockAt(pos) {
      const key = `${Math.floor(pos.x)},${Math.floor(pos.y)},${Math.floor(pos.z)}`;
      return worldMap[key] || { name: 'air', type: 0, position: pos.clone() };
    },
    async _genericPlace(refBlock, faceVec, options) {
      calls.push({ refBlock, faceVec, options });
    },
    async look() {},
    setBlockStateId() {},
  };
  return { bot, calls };
}

(async () => {
  const createHandlers = blocksModule.createBlockHandlers || blocksModule;
  const world = {
    '10,63,10': { name: 'stone', type: 1, boundingBox: 'block', position: new Vec3(10, 63, 10) },
  };

  // 1) V3 关闭（默认）：不传 delta，保持原行为
  {
    const { bot, calls } = makeMockBot(world);
    const h = createHandlers(bot);
    const res = await h.place_block({ x: 10, y: 64, z: 10, face: 'UP', force_local: false });
    assert.strictEqual(res.success, true, '默认放置应成功');
    assert.strictEqual(res.v3_cursor_x, undefined, '默认不应返回 v3_cursor_x');
    assert.strictEqual(calls.length, 1, '应调用一次 _genericPlace');
    assert.strictEqual(calls[0].options.delta, undefined, '开关关闭不应传 delta');
    assert.strictEqual(calls[0].options.forceLook, undefined, '默认不应强制 ignore look');
  }

  // 2) V3 开启 + 合法 cursorX：写入 delta.x 且强制 forceLook='ignore'
  {
    const { bot, calls } = makeMockBot(world);
    const h = createHandlers(bot);
    const res = await h.place_block({
      x: 10, y: 64, z: 10, face: 'UP', force_local: false,
      cursorX: 28.5, accuratePlacementV3: true,
    });
    assert.strictEqual(res.success, true, 'V3 放置应成功');
    assert.strictEqual(res.v3_cursor_x, 28.5, '应回显 v3_cursor_x');
    assert.strictEqual(calls.length, 1);
    assert.ok(calls[0].options.delta, 'V3 开启应传 options.delta');
    assert.strictEqual(calls[0].options.delta.x, 28.5, 'delta.x 应等于 V3 cursorX');
    assert.strictEqual(calls[0].options.delta.y, 1.0, 'UP 面 delta.y 应为 1.0');
    assert.strictEqual(calls[0].options.delta.z, 0.5, 'UP 面 delta.z 应为 0.5');
    assert.strictEqual(calls[0].options.forceLook, 'ignore', 'V3 必须强制 forceLook=ignore 防止转头望向假坐标');
  }

  // 3) V3 开启但 cursorX 非法（NaN / null / 未传）：安全回退，不传 delta
  for (const bad of [null, undefined, NaN, Infinity, '28.5']) {
    const { bot, calls } = makeMockBot(world);
    const h = createHandlers(bot);
    const res = await h.place_block({
      x: 10, y: 64, z: 10, face: 'UP', force_local: false,
      cursorX: bad, accuratePlacementV3: true,
    });
    assert.strictEqual(res.success, true);
    assert.strictEqual(calls[0].options.delta, undefined, `非法 cursorX=${String(bad)} 应回退不传 delta`);
  }

  // 4) trust_down 分支也支持 V3 cursorX 透传
  {
    const { bot, calls } = makeMockBot({}); // 目标下方无客户端缓存方块，触发 trust_down
    const h = createHandlers(bot);
    const res = await h.place_block({
      x: 10, y: 64, z: 10, face: 'UP', trust_down: true, force_local: false,
      cursorX: 28.5, accuratePlacementV3: true,
    });
    assert.strictEqual(res.success, true, 'trust_down V3 放置应成功');
    assert.strictEqual(res.v3_cursor_x, 28.5);
    assert.ok(calls[0].options.delta && calls[0].options.delta.x === 28.5, 'trust_down 应透传 delta.x');
    assert.strictEqual(calls[0].options.forceLook, 'ignore');
  }

  console.log('blocks_v3.test.js: 4/4 PASSED');
})().catch((err) => {
  console.error('blocks_v3.test.js FAILED:', err);
  process.exit(1);
});
