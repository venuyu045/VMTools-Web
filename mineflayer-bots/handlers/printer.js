'use strict';
/**
 * printer.js — 打印机 WS 方法适配层
 *
 * 把 printer_engine 包装成 mineflayer bot 的 WS 方法，供 Python 后端驱动：
 *   printer_load_job({ name?, targets?, begin?, append?, commit?, config? })
 *   printer_start({ config? })      → 启动打印
 *   printer_pause({})               → 暂停
 *   printer_resume({})              → 继续
 *   printer_stop({})                → 停止
 *   printer_status({})              → 查询进度/状态
 *   printer_config({ config })      → 运行时更新配置（未启动时生效/运行时部分生效）
 *   printer_unload({})              → 清空当前任务
 *
 * 设计要点：
 *   - 引擎 in-process 运行，直接复用 handlers/blocks.js 的 place_block（AUTO 选面/垫块）、
 *     handlers/inventory.js 的 select_hotbar_item、handlers/movement.js 的 move_to，避免每格 WS 往返。
 *   - 进度/事件通过 broadcast(createEvent(...)) 推给 Python 端（session pool 注入 bot_id 后进插件总线）。
 */

const { PrinterJob, normId } = require('../printer/schematic');
const { PrinterEngine } = require('../printer/printer_engine');

/**
 * @param {import('mineflayer').Bot} bot
 * @param {object} deps
 *   blockHandlers, inventoryHandlers, movementHandlers  —— 已创建的 handler 对象
 *   broadcast, createEvent                             —— WS 广播能力
 */
function createPrinterHandlers(bot, deps = {}) {
  const { blockHandlers, inventoryHandlers, movementHandlers, broadcast, createEvent } = deps;

  // 当前引擎（惰性创建）与「正在加载」的任务
  let engine = null;
  let loadingJob = null;

  function emit(event, data) {
    try {
      if (typeof broadcast === 'function' && typeof createEvent === 'function') {
        broadcast(createEvent(event, data || {}));
      }
    } catch (e) { /* 广播失败忽略，不影响打印 */ }
  }

  function clampInt(v, lo, hi, dflt) {
    const n = Number(v);
    if (!Number.isFinite(n)) return dflt;
    return Math.max(lo, Math.min(hi, Math.round(n)));
  }

  function clampFloat(v, lo, hi, dflt) {
    const n = Number(v);
    if (!Number.isFinite(n)) return dflt;
    return Math.max(lo, Math.min(hi, n));
  }

  /** 规整化外部传入的 config（防止非法值把引擎搞崩） */
  function sanitizeConfig(config) {
    const c = config && typeof config === 'object' ? { ...config } : {};
    // 2026-12-20 修复：range 支持浮点（如 4.5 格），不再强转整数 4 导致 9 格宽最外列漏放
    if ('range' in c) c.range = clampFloat(c.range, 1, 6, 4.5);
    // S 型带状扫描参数（需求 1.1）
    if ('bandScan' in c) c.bandScan = !!c.bandScan;
    if ('bandRadius' in c) c.bandRadius = clampInt(c.bandRadius, 1, 6, 4);
    if ('bandStep' in c) {
      if (c.bandStep === null || c.bandStep === undefined || c.bandStep === '') c.bandStep = null;
      else c.bandStep = clampInt(c.bandStep, 1, 32, 2 * (clampInt(c.bandRadius, 1, 6, 4)) );
    }
    if ('bandMargin' in c) c.bandMargin = clampInt(c.bandMargin, 0, 64, 0);
    // 条带扫掠 S 型（strip_sweep / strip_band）
    if ('stripSweep' in c) c.stripSweep = !!c.stripSweep;
    if ('stripBandAxis' in c) c.stripBandAxis = (c.stripBandAxis === 'x' || c.stripBandAxis === 'z') ? c.stripBandAxis : 'auto';
    if ('stripStartDirection' in c) {
      const sd = Number(c.stripStartDirection);
      c.stripStartDirection = sd > 0 ? 1 : (sd < 0 ? -1 : 0);
    }
    if ('stripBandCenter' in c) {
      if (c.stripBandCenter === null || c.stripBandCenter === undefined || c.stripBandCenter === '') c.stripBandCenter = null;
      else {
        const bc = Number(c.stripBandCenter);
        c.stripBandCenter = Number.isFinite(bc) ? Math.round(bc) : null;
      }
    }
    if ('stripStandOffset' in c) c.stripStandOffset = clampInt(c.stripStandOffset, 0, 2, 1);
    if ('stripAdvance' in c) c.stripAdvance = clampInt(c.stripAdvance, 0, 64, 0);
    if ('stripMoveMaxOffset' in c) c.stripMoveMaxOffset = clampInt(c.stripMoveMaxOffset, 0, 3, 1);
    if ('stripMoveTimeoutMs' in c) c.stripMoveTimeoutMs = clampInt(c.stripMoveTimeoutMs, 100, 120000, 10000);
    if ('stripSettleMs' in c) c.stripSettleMs = clampInt(c.stripSettleMs, 0, 5000, 30);
    if ('verifyEarlyExitMs' in c) c.verifyEarlyExitMs = clampInt(c.verifyEarlyExitMs, 0, 5000, 180);
    if ('blocksPerTick' in c) c.blocksPerTick = clampInt(c.blocksPerTick, 1, 64, 8);
    if ('placeIntervalMs' in c) c.placeIntervalMs = clampInt(c.placeIntervalMs, 0, 2000, 0);
    // Phase3 批量流水线 / 安全限速参数
    if ('batchSize' in c) c.batchSize = clampInt(c.batchSize, 1, 64, 8);
    if ('batchVerify' in c) c.batchVerify = !!c.batchVerify;
    if ('safeMode' in c) c.safeMode = !!c.safeMode;
    if ('safeModeMaxPerTick' in c) c.safeModeMaxPerTick = clampInt(c.safeModeMaxPerTick, 1, 64, 8);
    if ('safeModeMaxBatch' in c) c.safeModeMaxBatch = clampInt(c.safeModeMaxBatch, 1, 64, 8);
    if ('safeModeMaxPacketsPerSec' in c) c.safeModeMaxPacketsPerSec = clampInt(c.safeModeMaxPacketsPerSec, 1, 200, 20);
    if ('trustDown' in c) c.trustDown = !!c.trustDown;
    // 2026-12-13：凭空放置开关（对齐 litematica-printer PLACE_IN_AIR）
    if ('placeInAir' in c) c.placeInAir = !!c.placeInAir;
    if ('referenceAware' in c) c.referenceAware = !!c.referenceAware;
    if ('fastLook' in c) c.fastLook = !!c.fastLook;
    if ('verifyDelayMs' in c) c.verifyDelayMs = clampInt(c.verifyDelayMs, 0, 5000, 120);
    if ('tickIntervalMs' in c) c.tickIntervalMs = clampInt(c.tickIntervalMs, 5, 5000, 50);
    if ('verify' in c) c.verify = !!c.verify;
    if ('skipExisting' in c) c.skipExisting = !!c.skipExisting;
    if ('controlFacing' in c) c.controlFacing = !!c.controlFacing;
    if ('verifyPollMs' in c) c.verifyPollMs = clampInt(c.verifyPollMs, 1, 1000, 8);
    if ('verifyTimeoutMs' in c) c.verifyTimeoutMs = clampInt(c.verifyTimeoutMs, 1, 5000, 300);
    if ('stallTimeoutMs' in c) c.stallTimeoutMs = clampInt(c.stallTimeoutMs, 0, 600000, 20000);
    if ('stallAction' in c) c.stallAction = (c.stallAction === 'skip' ? 'skip' : 'fail');
    if ('stairFacingMode' in c) c.stairFacingMode = (c.stairFacingMode === 'stand' ? 'stand' : 'none');
    if ('stairMoveTimeoutMs' in c) c.stairMoveTimeoutMs = clampInt(c.stairMoveTimeoutMs, 100, 60000, 4000);
    if ('stairSettleMs' in c) c.stairSettleMs = clampInt(c.stairSettleMs, 0, 5000, 120);
    if ('assumeMoveAvailable' in c) c.assumeMoveAvailable = !!c.assumeMoveAvailable;
    if ('reconcileOnStart' in c) c.reconcileOnStart = !!c.reconcileOnStart;
    if ('autoAdvance' in c) c.autoAdvance = !!c.autoAdvance;
    if ('allowReplace' in c) c.allowReplace = !!c.allowReplace;
    if ('digDelayMs' in c) c.digDelayMs = clampInt(c.digDelayMs, 0, 5000, 120);
    if ('stateMismatchMax' in c) c.stateMismatchMax = clampInt(c.stateMismatchMax, 1, 100, 4);
    if ('skipBlocks' in c) {
      if (Array.isArray(c.skipBlocks)) c.skipBlocks = c.skipBlocks.map((s) => String(s)).filter(Boolean);
      else delete c.skipBlocks;
    }
    if ('supplyContainers' in c) {
      if (Array.isArray(c.supplyContainers)) {
        c.supplyContainers = c.supplyContainers
          .map((p) => ({ x: Math.round(Number(p && p.x)), y: Math.round(Number(p && p.y)), z: Math.round(Number(p && p.z)) }))
          .filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y) && Number.isFinite(p.z));
      } else {
        delete c.supplyContainers;
      }
    }
    return c;
  }

  /** 构造引擎的 IO（复用现有 handler） */
  function buildIO(config) {
    return {
      placeBlock: async (params) => {
        if (!blockHandlers || !blockHandlers.place_block) return { success: false, error: 'place_block 不可用' };
        // 打印机：禁止本地伪造方块（force_local=false），跳过已加载区块的 1.5s 参考重等（retry_wait_ms=0）。
        return await blockHandlers.place_block({ retry_wait_ms: 0, ...params, force_local: false });
      },
      digBlock: async (params) => {
        if (!blockHandlers || !blockHandlers.dig_block) return { success: false, error: 'dig_block 不可用' };
        return await blockHandlers.dig_block(params);
      },
      selectItem: async (itemType) => {
        if (!inventoryHandlers || !inventoryHandlers.select_hotbar_item) return { success: false, error: 'select_hotbar_item 不可用' };
        return await inventoryHandlers.select_hotbar_item({ item_type: itemType, fast_fail: true });
      },
      getHeldItemName: () => (bot.heldItem ? bot.heldItem.name : null),
      moveTo: async (params) => {
        if (!movementHandlers || !movementHandlers.move_to) return { success: false, error: 'move_to 不可用' };
        return await movementHandlers.move_to(params);
      },
      emit,
      // 材料补给：缺料时依次尝试打开 supplyContainers 里的容器，找物品→取货→关闭。
      // 这是「就近容器补给」的最小实现；更复杂的仓库/潜影盒补给由上层扩展。
      resolveMissing: async (itemType) => {
        const containers = (engine && engine.opts && engine.opts.supplyContainers) || [];
        if (!containers.length) return false;
        for (const c of containers) {
          let cid = null;
          try {
            if (!inventoryHandlers || !inventoryHandlers.open_container_at) break;
            const opened = await inventoryHandlers.open_container_at({ x: c.x, y: c.y, z: c.z });
            if (!opened || !opened.success) continue;
            cid = opened.container_id || opened.containerId || opened.id || null;
            if (!cid) continue;
            const snap = await inventoryHandlers.get_container_snapshot({ container_id: cid });
            const items = (snap && snap.items) || [];
            const has = items.some((it) => it && normId(it.name) === normId(itemType) && (it.count || 0) > 0);
            if (has) {
              const wd = await inventoryHandlers.withdraw_container_item({ item_type: itemType, count: 64, container_id: cid });
              try { await inventoryHandlers.close_container({ container_id: cid }); } catch (e) { /* ignore */ }
              if (wd && wd.success) {
                emit('printer_restocked', { item: itemType, from: { x: c.x, y: c.y, z: c.z }, count: wd.count });
                return true;
              }
            } else {
              try { await inventoryHandlers.close_container({ container_id: cid }); } catch (e) { /* ignore */ }
            }
          } catch (e) {
            if (cid && inventoryHandlers && inventoryHandlers.close_container) {
              try { await inventoryHandlers.close_container({ container_id: cid }); } catch (e2) { /* ignore */ }
            }
          }
        }
        return false;
      },
    };
  }

  function ensureEngine(config) {
    if (!engine) {
      engine = new PrinterEngine(bot, buildIO(config), sanitizeConfig(config || {}));
      // 供 ws_protocol.createStatusUpdate 推导 region_label/action（需求 1.8）
      try { bot.__printerEngine = engine; } catch (e) { /* ignore */ }
    }
    return engine;
  }

  // ── 载入任务（支持分块 append / commit） ──
  async function printer_load_job(params = {}) {
    try {
      const { name = 'printer-job', targets = null, begin = false, append = false, commit = false, config = null } = params;

      if (begin || (!loadingJob && !append && !engine)) {
        loadingJob = new PrinterJob(name);
      }
      if (!loadingJob) loadingJob = new PrinterJob(name);

      let added = 0;
      if (Array.isArray(targets) && targets.length) {
        added = loadingJob.addTargets(targets);
      }

      // 未 commit：返回「已累积」状态，继续等后续分块
      if (!commit) {
        return {
          success: true,
          staged: true,
          staged_count: loadingJob.targets.size,
          added,
          message: '已暂存，等待 commit=true 后才生效',
        };
      }

      // commit：冻结并装载进引擎
      loadingJob.finalize();
      const cfg = sanitizeConfig(config || {});
      const eng = ensureEngine(cfg);
      // 运行中直接重载任务有风险，先要求 stop
      if (eng.state === 'running' || eng.state === 'paused' || eng.state === 'reconciling') {
        return { success: false, error: `当前引擎正在 ${eng.state}，请先 printer_stop 再重新载入` };
      }
      const status = eng.loadJob(loadingJob, cfg);
      loadingJob = null;
      emit('printer_loaded', { jobId: status.jobId, total: status.total, bounds: status.bounds });
      return { success: true, staged: false, loaded: true, status };
    } catch (e) {
      return { success: false, error: String(e && e.message || e) };
    }
  }

  async function printer_start(params = {}) {
    try {
      const cfg = sanitizeConfig(params.config || {});
      const eng = ensureEngine(cfg);
      if (params.config) eng.opts = { ...eng.opts, ...cfg };
      if (!eng.job || eng.total === 0) {
        return { success: false, error: '尚未载入任务（printer_load_job commit=true）或任务为空' };
      }
      // start 内含异步对账；为保证 WS 响应及时，这里不对账阻塞太久——
      // 对账在引擎内部按 reconcileChunk 分段让出，await 它会等到对账完成，
      // 大任务可能较慢。此处置为「后台启动」，立即返回 running/reconciling 状态。
      eng.start().catch((e) => emit('printer_error', { jobId: eng.jobId, error: String(e && e.message || e) }));
      return { success: true, status: eng.getStatus() };
    } catch (e) {
      return { success: false, error: String(e && e.message || e) };
    }
  }

  async function printer_pause() {
    if (!engine) return { success: false, error: '无活动引擎' };
    return { success: true, status: engine.pause() };
  }

  async function printer_resume() {
    if (!engine) return { success: false, error: '无活动引擎' };
    return { success: true, status: engine.resume() };
  }

  async function printer_stop() {
    if (!engine) return { success: true, status: null };
    const status = await engine.stop();
    return { success: true, status };
  }

  function printer_status(params = {}) {
    if (!engine) return { success: true, status: null };
    const status = engine.getStatus();
    if (params && params.drain_placed) {
      status.placed_cells = engine.drainPlaced(params.drain_limit || 5000);
    }
    return { success: true, status };
  }

  function printer_drain_placed(params = {}) {
    if (!engine) return { success: true, placed: [] };
    return { success: true, placed: engine.drainPlaced(params.limit || 5000) };
  }

  function printer_clear_missing(params = {}) {
    if (!engine) return { success: false, error: '无活动引擎' };
    engine.clearMissing(params.items || null);
    return { success: true, status: engine.getStatus() };
  }

  async function printer_config(params = {}) {
    if (!engine) return { success: false, error: '无活动引擎（先载入任务）' };
    const cfg = sanitizeConfig(params.config || {});
    engine.opts = { ...engine.opts, ...cfg };
    return { success: true, status: engine.getStatus() };
  }

  async function printer_unload() {
    if (engine) {
      await engine.stop();
      engine = null;
    }
    loadingJob = null;
    try { bot.__printerEngine = null; } catch (e) { /* ignore */ }
    return { success: true };
  }

  /** bot 断线/进程停止时清理引擎（由 mineflayer_bot.js 调用） */
  async function cleanup() {
    try { if (engine) await engine.stop(); } catch (e) { /* ignore */ }
    engine = null;
    loadingJob = null;
    try { bot.__printerEngine = null; } catch (e) { /* ignore */ }
  }

  return {
    methods: {
      printer_load_job,
      printer_start,
      printer_pause,
      printer_resume,
      printer_stop,
      printer_status,
      printer_drain_placed,
      printer_clear_missing,
      printer_config,
      printer_unload,
    },
    cleanup,
  };
}

module.exports = { createPrinterHandlers };
