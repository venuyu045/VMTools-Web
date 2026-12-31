'use strict';
/**
 * memory_optimizer.test.js — 低内存优化器与档位解析单元测试
 * 运行方式：node memory_optimizer.test.js
 */

const assert = require('assert');
const {
  AFK_DISABLED_PLUGINS,
  resolveRuntimeProfile,
  buildDisabledPluginsMap,
  pruneFarChunks,
  installMemoryOptimizers,
  getMemorySnapshotMb,
} = require('./handlers/memory_optimizer');

let passed = 0;
function test(name, fn) {
  fn();
  passed++;
  console.log(`  PASS: ${name}`);
}

console.log('[memory_optimizer.test]');

test('默认 normal 档位不禁用插件、不强制覆盖视距', () => {
  const p = resolveRuntimeProfile({});
  assert.strictEqual(p.profile, 'normal');
  assert.strictEqual(p.viewDistance, 0);
  assert.strictEqual(p.disableUnusedPlugins, false);
  assert.strictEqual(p.disablePathfinder, false);
  assert.strictEqual(p.disabledHandlers.size, 0);
  assert.strictEqual(p.unloadFarChunks, false);
});

test('afk 档位启用低视距、禁用 printer/servux/combat/villager_trade 与无用插件', () => {
  const p = resolveRuntimeProfile({ profile: 'afk' });
  assert.strictEqual(p.profile, 'afk');
  assert.strictEqual(p.viewDistance, 2);
  assert.strictEqual(p.disableUnusedPlugins, true);
  assert.strictEqual(p.disablePathfinder, true);
  assert.ok(p.disabledHandlers.has('printer'));
  assert.ok(p.disabledHandlers.has('villager_trade'));
  assert.ok(p.disabledHandlers.has('servux'));
  assert.ok(p.disabledHandlers.has('combat'));
  assert.strictEqual(p.unloadFarChunks, true);
  assert.strictEqual(p.chunkKeepRadius, 1);
  assert.strictEqual(p.statusIntervalMs, 10000);
});

test('ultra_afk 档位额外禁用 sleep/movement/blocks 并设置 chunkKeepRadius=0', () => {
  const p = resolveRuntimeProfile({ profile: 'ultra_afk' });
  assert.strictEqual(p.profile, 'ultra_afk');
  assert.strictEqual(p.chunkKeepRadius, 0);
  assert.ok(p.disabledHandlers.has('sleep'));
  assert.ok(p.disabledHandlers.has('movement'));
  assert.ok(p.disabledHandlers.has('blocks'));
});

test('自定义参数覆盖档位默认值（含逗号分隔 disabledHandlers）', () => {
  const p = resolveRuntimeProfile({
    profile: 'afk',
    viewDistance: 3,
    disabledHandlers: 'printer, combat',
    disablePathfinder: false,
  });
  assert.strictEqual(p.viewDistance, 3);
  assert.strictEqual(p.disablePathfinder, false);
  assert.strictEqual(p.disabledHandlers.size, 2);
  assert.ok(p.disabledHandlers.has('printer'));
  assert.ok(p.disabledHandlers.has('combat'));
  assert.ok(!p.disabledHandlers.has('servux'));
});

test('buildDisabledPluginsMap 不禁用核心必须插件（chat/game/health/entities/inventory）', () => {
  const map = buildDisabledPluginsMap(true);
  assert.strictEqual(Object.keys(map).length, AFK_DISABLED_PLUGINS.length);
  for (const core of ['game', 'chat', 'health', 'entities', 'inventory', 'physics', 'settings']) {
    assert.strictEqual(map[core], undefined, `核心插件 ${core} 不应被禁用`);
  }
  assert.strictEqual(map.craft, false);
  assert.strictEqual(map.scoreboard, false);
  assert.deepStrictEqual(buildDisabledPluginsMap(false), {});
});

test('pruneFarChunks 仅卸载超出切比雪夫半径的区块列', () => {
  const unloaded = [];
  const bot = {
    entity: { position: { x: 16, y: 64, z: 32 } }, // chunk (1, 2)
    world: {
      getColumns: () => [
        { chunkX: 1, chunkZ: 2 }, // 距离 0（保留）
        { chunkX: 2, chunkZ: 3 }, // 距离 1（保留）
        { chunkX: 3, chunkZ: 2 }, // 距离 2（卸载）
        { chunkX: -1, chunkZ: 2 }, // 距离 2（卸载）
      ],
      unloadColumn: (x, z) => unloaded.push(`${x},${z}`),
    },
  };
  const count = pruneFarChunks(bot, 1);
  assert.strictEqual(count, 2);
  assert.deepStrictEqual(unloaded, ['3,2', '-1,2']);
});

test('installMemoryOptimizers 返回可调用清理函数且 getMemorySnapshotMb 返回数值', () => {
  const cleanup = installMemoryOptimizers({}, resolveRuntimeProfile({ profile: 'afk', gcIntervalMs: 0 }));
  assert.strictEqual(typeof cleanup, 'function');
  cleanup();
  const snap = getMemorySnapshotMb();
  assert.ok(snap.rss > 0 && snap.heapUsed > 0);
});

console.log(`\n全部 ${passed} 项测试通过。`);
