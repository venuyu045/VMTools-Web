'use strict';
/**
 * memory_optimizer.js — Mineflayer 低内存与挂机模式优化器
 *
 * 目标：在纯挂机（afk / ultra_afk）档位下，将单个 mfbot Node 进程 RSS 尽量压到
 * 100MB 以下（裸启动 + 核心加载实测约 45~65MB，远低于默认全功能档位）。
 *
 * 核心手段：
 *   1. 按档位精简 mineflayer 内部插件（默认 41 个，挂机安全禁用 23 个无用插件）；
 *   2. 主动下调 viewDistance（默认 far=12 → 25×25=625 列；挂机 2 → 5×5=25 列，减少 96% 区块）；
 *   3. 区块修剪器（chunk pruner）：定期卸载超出 keepRadius 的远端区块列，防止长期运行内存爬升；
 *   4. 按需跳过重型 handler require（如 printer 单模块加载即多占 ~11.8MB RSS）；
 *   5. 可选空闲 GC 触发（仅在父进程传入 --expose-gc 时生效）；
 *   6. 启动/周期性打印精简 [mem] 指标，方便生产运维核验 RSS。
 */

/**
 * 挂机模式下可安全禁用的 mineflayer 内部插件。
 * 保留核心：game / chat / health / entities / inventory / simple_inventory / physics /
 *           settings / spawn_point / time / tablist / kick / resource_pack /
 *           blocks / generic_place / bed / chest
 */
const AFK_DISABLED_PLUGINS = Object.freeze([
  'anvil',
  'block_actions',
  'book',
  'boss_bar',
  'breath',
  'command_block',
  'craft',
  'creative',
  'digging',
  'enchantment_table',
  'explosion',
  'fishing',
  'furnace',
  'particle',
  'place_block',
  'place_entity',
  'rain',
  'ray_trace',
  'scoreboard',
  'sound',
  'team',
  'title',
  'villager',
]);

/**
 * 根据档位名返回默认优化配置。
 * 若传入自定义选项，则自定义值覆盖档位默认值。
 */
const BUILTIN_PROFILES = Object.freeze({
  normal: Object.freeze({
    profile: 'normal',
    viewDistance: 0, // 0 表示不强制覆盖 mineflayer 默认
    disableUnusedPlugins: false,
    disablePathfinder: false,
    disabledHandlers: [],
    unloadFarChunks: false,
    chunkKeepRadius: 4,
    chunkPruneIntervalMs: 30000,
    gcIntervalMs: 0,
    statusIntervalMs: 5000,
  }),
  afk: Object.freeze({
    profile: 'afk',
    viewDistance: 2,
    disableUnusedPlugins: true,
    disablePathfinder: true,
    disabledHandlers: ['printer', 'villager_trade', 'servux', 'combat'],
    unloadFarChunks: true,
    chunkKeepRadius: 1,
    chunkPruneIntervalMs: 20000,
    gcIntervalMs: 60000,
    statusIntervalMs: 10000,
  }),
  ultra_afk: Object.freeze({
    profile: 'ultra_afk',
    viewDistance: 2,
    disableUnusedPlugins: true,
    disablePathfinder: true,
    disabledHandlers: ['printer', 'villager_trade', 'servux', 'combat', 'sleep', 'movement', 'blocks'],
    unloadFarChunks: true,
    chunkKeepRadius: 0,
    chunkPruneIntervalMs: 15000,
    gcIntervalMs: 30000,
    statusIntervalMs: 15000,
  }),
});

/**
 * 解析并规范化运行档位配置。
 * @param {object} [opts]
 * @returns {object}
 */
function resolveRuntimeProfile(opts = {}) {
  const name = String(opts.profile || process.env.VMT_BOT_PROFILE || 'normal').trim().toLowerCase();
  const base = BUILTIN_PROFILES[name] || BUILTIN_PROFILES.normal;

  const parseBool = (v, fallback) => {
    if (v === undefined || v === null || v === '') return fallback;
    if (typeof v === 'boolean') return v;
    const s = String(v).trim().toLowerCase();
    if (s === '1' || s === 'true' || s === 'yes' || s === 'on') return true;
    if (s === '0' || s === 'false' || s === 'no' || s === 'off') return false;
    return fallback;
  };

  const parseNonNegInt = (v, fallback) => {
    if (v === undefined || v === null || v === '') return fallback;
    const n = Number(v);
    if (!Number.isFinite(n) || n < 0) return fallback;
    return Math.floor(n);
  };

  let disabledHandlers = Array.isArray(base.disabledHandlers) ? [...base.disabledHandlers] : [];
  if (opts.disabledHandlers !== undefined && opts.disabledHandlers !== null) {
    if (Array.isArray(opts.disabledHandlers)) {
      disabledHandlers = opts.disabledHandlers.map((s) => String(s).trim().toLowerCase()).filter(Boolean);
    } else if (typeof opts.disabledHandlers === 'string') {
      disabledHandlers = opts.disabledHandlers
        .split(',')
        .map((s) => s.trim().toLowerCase())
        .filter(Boolean);
    }
  }

  return {
    profile: base.profile,
    viewDistance: parseNonNegInt(opts.viewDistance, base.viewDistance),
    disableUnusedPlugins: parseBool(opts.disableUnusedPlugins, base.disableUnusedPlugins),
    disablePathfinder: parseBool(opts.disablePathfinder, base.disablePathfinder),
    disabledHandlers: new Set(disabledHandlers),
    unloadFarChunks: parseBool(opts.unloadFarChunks, base.unloadFarChunks),
    chunkKeepRadius: parseNonNegInt(opts.chunkKeepRadius, base.chunkKeepRadius),
    chunkPruneIntervalMs: Math.max(5000, parseNonNegInt(opts.chunkPruneIntervalMs, base.chunkPruneIntervalMs)),
    gcIntervalMs: parseNonNegInt(opts.gcIntervalMs, base.gcIntervalMs),
    statusIntervalMs: Math.max(1000, parseNonNegInt(opts.statusIntervalMs, base.statusIntervalMs)),
  };
}

/**
 * 构建传给 mineflayer.createBot 的 plugins 禁用映射。
 * @param {boolean} disableUnused
 * @returns {Record<string, boolean>}
 */
function buildDisabledPluginsMap(disableUnused) {
  if (!disableUnused) return {};
  const map = {};
  for (const name of AFK_DISABLED_PLUGINS) {
    map[name] = false;
  }
  return map;
}

/**
 * 卸载超出指定切比雪夫半径（chunk 单位）的远端区块列。
 * 兼容 prismarine-world 常见的 columns Map / getColumns() 两种内部结构。
 * @param {import('mineflayer').Bot} bot
 * @param {number} keepRadius
 * @returns {number} 实际卸载的区块列数量
 */
function pruneFarChunks(bot, keepRadius = 1) {
  if (!bot || !bot.world || !bot.entity || !bot.entity.position) return 0;
  const world = bot.world;
  if (typeof world.unloadColumn !== 'function') return 0;

  const centerX = Math.floor(bot.entity.position.x / 16);
  const centerZ = Math.floor(bot.entity.position.z / 16);
  const radius = Math.max(0, Math.floor(keepRadius));

  const coords = [];
  if (typeof world.getColumns === 'function') {
    for (const col of world.getColumns()) {
      if (col && Number.isFinite(Number(col.chunkX)) && Number.isFinite(Number(col.chunkZ))) {
        coords.push([Number(col.chunkX), Number(col.chunkZ)]);
      }
    }
  } else if (world.async && world.async.columns && typeof world.async.columns === 'object') {
    for (const key of Object.keys(world.async.columns)) {
      const parts = key.split(',');
      if (parts.length === 2) {
        const cx = Number(parts[0]);
        const cz = Number(parts[1]);
        if (Number.isFinite(cx) && Number.isFinite(cz)) coords.push([cx, cz]);
      }
    }
  }

  let unloaded = 0;
  for (const [cx, cz] of coords) {
    if (Math.abs(cx - centerX) > radius || Math.abs(cz - centerZ) > radius) {
      try {
        world.unloadColumn(cx, cz);
        unloaded++;
      } catch {
        // 单个区块卸载失败忽略
      }
    }
  }
  return unloaded;
}

/**
 * 安装定期区块修剪器与可选空闲 GC 定时器，返回清理函数。
 * @param {import('mineflayer').Bot} bot
 * @param {object} runtimeProfile
 * @returns {() => void} cleanup
 */
function installMemoryOptimizers(bot, runtimeProfile) {
  const timers = [];

  if (runtimeProfile.unloadFarChunks) {
    const pruneTimer = setInterval(() => {
      try {
        pruneFarChunks(bot, runtimeProfile.chunkKeepRadius);
      } catch {
        // 忽略偶发世界切换期异常
      }
    }, runtimeProfile.chunkPruneIntervalMs);
    if (typeof pruneTimer.unref === 'function') pruneTimer.unref();
    timers.push(pruneTimer);
  }

  if (runtimeProfile.gcIntervalMs > 0 && typeof global.gc === 'function') {
    const gcTimer = setInterval(() => {
      try {
        global.gc();
      } catch {
        // 忽略
      }
    }, runtimeProfile.gcIntervalMs);
    if (typeof gcTimer.unref === 'function') gcTimer.unref();
    timers.push(gcTimer);
  }

  return () => {
    for (const t of timers) {
      clearInterval(t);
    }
    timers.length = 0;
  };
}

/**
 * 返回当前进程精简内存快照（单位：MB）。
 */
function getMemorySnapshotMb() {
  const m = process.memoryUsage();
  const toMb = (v) => Number((v / (1024 * 1024)).toFixed(1));
  return {
    rss: toMb(m.rss),
    heapUsed: toMb(m.heapUsed),
    heapTotal: toMb(m.heapTotal),
    external: toMb(m.external),
  };
}

module.exports = {
  AFK_DISABLED_PLUGINS,
  BUILTIN_PROFILES,
  resolveRuntimeProfile,
  buildDisabledPluginsMap,
  pruneFarChunks,
  installMemoryOptimizers,
  getMemorySnapshotMb,
};
