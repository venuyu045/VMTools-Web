'use strict';
/**
 * printer_engine.js — mf 打印机引擎（在 mineflayer bot 进程内运行）
 *
 * 设计来源：拆解 litematica-printer(Hana) 的打印主循环后，抽取其与「纯客户端放置」相关
 * 的核心语义，移植到 mineflayer：
 *   - PrintHandler：在「玩家交互范围」内反复扫描投影缺口 → 逐格放置（本文件的 _tick/扫描/放置）。
 *   - Action.getValidSide：选一个「有碰撞箱、不可替换、尽量非交互」的邻面作为点击参考面
 *     （放在 handlers/blocks.js 的 place_block(face='AUTO') 里实现，本引擎直接复用）。
 *   - PrintPlacementExecutor：单格执行 = 下落方块支撑检查 → 选面 → 备料 → 点击 → 冷却/校验
 *     （本文件的 _placeOne）。
 *   - SortedSchematicTargetQueue：**按材料分组**排序，减少换手（本文件的 _orderCandidates）。
 *   - FallingPlacementTracker / 冷却：放不下的下落方块、失败目标进入冷却，避免死循环。
 *
 * 关键取舍（与 mod 的差异，见文档「盲区」章节）：
 *   1) mod 的「玩家移动」由真人控制；本引擎提供可选的 autoAdvance（启发式寻路靠近最近目标），
 *      但稳健的站位/搭路/死亡恢复仍建议由上层协调器负责（可关掉 autoAdvance 外部驱动）。
 *   2) mod 读取的是 Litematica 的 WorldSchematic（像素级方块状态）；本引擎的投影由上层
 *      （Python LitematicaParser / 地图画矩阵）转成「世界坐标 + 期望方块」后喂入。
 *   3) mod 的材料补给（快捷潜影盒 / VoidWarehouse / ChestTracker）非常庞大，本引擎只内置
 *      「背包/快捷栏切换」，材料不足时通过 onMissingMaterials 回调交给上层补给，并给该材料整组冷却。
 *
 * 该作者：VMTools 打印机插件模块。全程 in-process，避免每格一次 WS 往返。
 */

const { positionKey, normId, isFallingBlockName, isStairBlock, resolvePlacement } = require('./schematic');

/** 默认配置（可被 loadJob/start 传入的 config 覆盖） */
const DEFAULT_OPTIONS = {
  // 放置半径（格，欧氏距离；服务器交互距离约 4.5，默认 4 留余量）
  range: 4.0,
  // 每 tick 最多「有效放置」块数（失败/缺料不计入）
  blocksPerTick: 8,
  // tick 间隔（ms）
  tickIntervalMs: 50,
  // 两次放置之间的额外等待（place_block 内部本身已有约 400ms 等待，默认再加 0）
  placeIntervalMs: 0,
  // 放置后等待再读世界校验（ms）——已废弃，保留仅为旧配置兼容；
  // 现改为「本地世界缓存轮询」：verifyPollMs 间隔读一次，直到匹配或 verifyTimeoutMs 超时。
  verifyDelayMs: 120,
  // 校验轮询间隔（ms）：读的是 mineflayer 本地世界缓存（不产生网络流量），可很小
  verifyPollMs: 8,
  // 校验总超时（ms）：放置请求发出后，等待服务器块同步落地的上限（loopback 下通常 20~60ms）
  verifyTimeoutMs: 300,
  // 校验时连续读取的额外尝试次数（保留兼容，poll 模式不再使用）
  verifyMaxAttempts: 2,
  // 是否启用世界校验（false = 放置返回成功即计入，速度快但可能误计）
  verify: true,
  // 开始时是否把「当前已符合投影」的目标直接视为已完成（断点续建）
  skipExisting: true,
  // 开始前是否对全部目标做一次世界扫描标记已完成（大任务会分段进行）
  reconcileOnStart: true,
  // 对账/扫描时每多少格让出一次事件循环（ms 级别的 sleep）
  reconcileChunk: 4000,
  // 范围内无目标时是否自动寻路靠近最近目标
  autoAdvance: false,
  // 自动寻路超时
  advanceTimeoutMs: 8000,
  // 单格连续失败多少次后进入长冷却
  maxPlaceFailBeforeCooldown: 3,
  // 普通放置失败冷却（ms）
  failCooldownMs: 800,
  // 下落方块无支撑冷却（ms）
  fallingCooldownMs: 1500,
  // 某材料缺失时整组冷却（ms），避免对同一缺料反复空转
  missingCooldownMs: 4000,
  // 补给容器坐标列表 [{x,y,z}]：缺料时依次尝试打开并从这些容器取货（可选）
  supplyContainers: [],
  // 某格「方块名对了但状态不对」连续多少次后判永久失败（防止状态不可控时死循环）
  stateMismatchMax: 4,
  // 是否用玩家朝向(yaw)控制楼梯等方块的朝向；关闭则 face=AUTO、朝向不保证（更快但准确率低，作对照用）
  controlFacing: true,
  // 楼梯朝向策略：'none'（默认，保持旧行为）| 'stand'（站位策略：移到目标朝向的背面同高，
  // 再 lookAt 放置，使放置瞬间 yaw=目标朝向 → stairs facing 正确）。不改旧行为，需显式开启。
  stairFacingMode: 'none',
  // 站位策略下单次移动的超时（ms）
  stairMoveTimeoutMs: 4000,
  // 站位到位后、放置前的稳定等待（ms），等 yaw/位置同步
  stairSettleMs: 120,
  // R2：显式假定移动原语可用（测试/自定义移动用）。默认 false 时按 bot.pathfinder 是否就绪判断。
  assumeMoveAvailable: false,
  // 停滞超时（ms）：任务仍在 running 但「done/skipped/failed 计数」长时间无变化（如只剩
  // bot 自身站位格、或唯一剩余目标长期不可达）时触发收尾，避免永久 running。0 = 关闭。
  stallTimeoutMs: 20000,
  // 停滞时的收尾动作：'fail'（默认，剩余目标判 failed、状态置 failed）| 'skip'（判 skipped、状态 completed）
  stallAction: 'fail',
  // 跳过的方块（名称列表，归一化后比较）：这些目标直接标记 skipped，不放置、不算失败
  // 对应 mod 的 PRINT_SKIP / PRINT_SKIP_LIST
  skipBlocks: [],
  // 是否允许「先挖掉错误方块再放」（对应 mod 的 PRINT_REPLACE）；默认关闭（破坏性，需谨慎）
  allowReplace: false,
  // 挖除后等待服务器生效再放置（ms）
  digDelayMs: 120,
  // 自动靠近失败后该目标冷却（ms），避免卡死在同一个不可达目标
  advanceFailCooldownMs: 3000,
  // 进度事件最小间隔（ms）
  progressIntervalMs: 250,
};

function sleep(ms) {
  return new Promise((r) => setTimeout(r, Math.max(0, ms | 0)));
}

/** 单格放置引擎 */
class PrinterEngine {
  /**
   * @param {object} bot mineflayer bot
   * @param {object} io  注入的原语集合，见 handlers/printer.js：
   *   {
   *     placeBlock({x,y,z,face}) -> {success,error?},
   *     selectItem(itemType) -> {success,error?},
   *     getHeldItemName() -> string|null,
   *     moveTo({x,y,z,max_offset,timeout_ms}) -> {success, ...},
   *     resolveMissing?(itemType) -> Promise<boolean>,   // 可选：上层补给材料
   *     emit?(event, data),
   *   }
   * @param {object} [options] 覆盖 DEFAULT_OPTIONS
   */
  constructor(bot, io, options = {}) {
    this.bot = bot;
    this.io = io || {};
    this.opts = { ...DEFAULT_OPTIONS, ...(options || {}) };

    /** @type {import('./schematic').PrinterJob|null} */
    this.job = null;
    /** @type {Map<string, object>} 尚未完成的目标 key -> target */
    this.remaining = new Map();
    /** @type {Map<string, Set<string>>} 分区索引：'sx,sy,sz' -> Set<key> */
    this._sectionIndex = new Map();
    /** @type {Map<string, number>} 单格冷却 key -> untilMs */
    this._cooldowns = new Map();
    /** @type {Map<string, number>} 材料整组冷却 item -> untilMs */
    this._itemCooldowns = new Map();
    /** @type {Map<string, number>} 单格连续失败次数 */
    this._failCount = new Map();
    /** @type {Map<string, number>} 单格「方块名对但状态错」计数（用于判永久失败防死循环）*/
    this._stateMismatch = new Map();
    /** @type {Map<string, number>} 缺失材料 -> 缺失次 */
    this.missing = new Map();
    /** @type {Map<string, string>} 永久失败（超过重试上限）key -> reason */
    this.failed = new Map();
    /** @type {Map<string, string>} 被跳过（skipBlocks 命中）key -> block */
    this.skipped = new Map();

    this.total = 0;
    this.doneCount = 0;
    /** @type {'idle'|'reconciling'|'running'|'paused'|'stopped'|'completed'|'failed'} */
    this.state = 'idle';
    this.jobId = null;

    this._loopPromise = null;
    this._stopRequested = false;
    this._lastProgressAt = 0;
    this._startedAt = 0;
    this._advanceTarget = null;
    // 停滞超时检测：进度签名（done+skipped+failed）与最后一次变化的时间
    this._stallSig = -1;
    this._stallRefAt = 0;
    this._standFallbackWarned = false;
    // 主循环是否在运行。避免用「Promise 是否 settled」判断（Node 无法直接查），
    // 修复「第一次任务完成后 _loopPromise 未置空 → 第二次 start 不再启动循环 → done 永远 0」。
    this._loopRunning = false;
  }

  // ────────────────────────────── 生命周期 ──────────────────────────────

  /** 载入任务（可重复调用以替换任务） */
  loadJob(job, options = null) {
    if (!job || !job.targets) throw new Error('loadJob: 无效的 job');
    this.job = job;
    if (!job.finalized) job.finalize();
    this.jobId = job.name || `job-${Date.now()}`;
    if (options) this.opts = { ...this.opts, ...options };

    this.remaining.clear();
    this._sectionIndex.clear();
    this._cooldowns.clear();
    this._itemCooldowns.clear();
    this._failCount.clear();
    this._stateMismatch.clear();
    this.missing.clear();
    this.failed.clear();
    this.skipped.clear();
    this.doneCount = 0;
    this._stopRequested = false;
    this._loopRunning = false;
    this._stallSig = -1;
    this._stallRefAt = 0;
    this._standFallbackWarned = false;

    for (const [key, t] of job.targets.entries()) {
      this.remaining.set(key, t);
      this._indexAdd(t);
    }
    this.total = this.remaining.size;
    this.state = 'idle';
    this._emitProgress(true);
    return this.getStatus();
  }

  /** 启动打印（异步跑起来后立即返回状态） */
  async start() {
    if (!this.job || this.remaining.size === 0) {
      if (this.job && this.total === 0) { this.state = 'completed'; }
      return this.getStatus();
    }
    if (this.state === 'running' || this.state === 'reconciling') return this.getStatus();

    this._stopRequested = false;
    this._startedAt = Date.now();

    if (this.opts.reconcileOnStart && this.doneCount === 0) {
      this.state = 'reconciling';
      this._emitProgress(true);
      await this._reconcileAll();
    }
    if (this._stopRequested) { this.state = 'stopped'; return this.getStatus(); }

    this.state = 'running';
    this._emitProgress(true);
    // 用显式的 _loopRunning 判断是否需要启动新循环（旧的已结束则重新启动）。
    if (!this._loopRunning) {
      this._loopRunning = true;
      this._loopPromise = this._runLoop();
    }
    return this.getStatus();
  }

  pause() {
    if (this.state === 'running') {
      this.state = 'paused';
      this._emitProgress(true);
    }
    return this.getStatus();
  }

  resume() {
    if (this.state === 'paused') {
      this.state = 'running';
      if (!this._loopPromise || this._isLoopDead()) this._loopPromise = this._runLoop();
      this._emitProgress(true);
    }
    return this.getStatus();
  }

  /** 停止（异步等待循环退出） */
  async stop() {
    this._stopRequested = true;
    if (this.state === 'running' || this.state === 'paused' || this.state === 'reconciling') {
      this.state = 'stopped';
    }
    if (this._loopPromise) {
      try { await this._loopPromise; } catch (e) { /* ignore */ }
      this._loopPromise = null;
    }
    this._emitProgress(true);
    return this.getStatus();
  }

  _isLoopDead() {
    // 简单判断：无 promise 视为死；已 settled 的 Promise 无法直接判断，靠 _loopPromise 置空
    return false;
  }

  getStatus() {
    const now = Date.now();
    const elapsed = this._startedAt ? (now - this._startedAt) / 1000 : 0;
    const rate = elapsed > 0 ? this.doneCount / elapsed : 0;
    return {
      jobId: this.jobId,
      name: this.job ? this.job.name : null,
      state: this.state,
      total: this.total,
      done: this.doneCount,
      remaining: this.remaining.size,
      failed: this.failed.size,
      skipped: this.skipped.size,
      missing: Array.from(this.missing.entries()).map(([item, count]) => ({ item, count })),
      bounds: this.job ? this.job.bounds : null,
      ratePerSec: Number(rate.toFixed(3)),
      elapsedSec: Number(elapsed.toFixed(1)),
      options: this.opts,
    };
  }

  // ────────────────────────────── 主循环 ──────────────────────────────

  async _runLoop() {
    try {
      // 初始化停滞检测基线
      this._stallSig = this._progressSig();
      this._stallRefAt = Date.now();
      while (!this._stopRequested) {
        if (this.state === 'paused') { await sleep(100); continue; }
        if (this.state !== 'running') break;

        let placed = 0;
        try {
          placed = await this._tick();
        } catch (e) {
          // 单 tick 异常不应终止整个任务
          this.io.emit && this.io.emit('printer_error', { jobId: this.jobId, error: String(e && e.message || e) });
        }

        if (this.remaining.size === 0) {
          this.state = 'completed';
          this._emitProgress(true);
          this.io.emit && this.io.emit('printer_completed', this.getStatus());
          return;
        }

        // 停滞超时：done/skipped/failed 计数长时间不变 → 收尾，绝不无限 running。
        const sig = this._progressSig();
        if (sig !== this._stallSig) {
          this._stallSig = sig;
          this._stallRefAt = Date.now();
        } else if (this.opts.stallTimeoutMs > 0 && Date.now() - this._stallRefAt >= this.opts.stallTimeoutMs) {
          this._handleStall();
          if (this.state !== 'running') return; // 已 failed 或 completed
        }

        // 有进展快跑，无进展慢跑
        await sleep(placed > 0 ? Math.max(1, Math.min(this.opts.tickIntervalMs, 20)) : this.opts.tickIntervalMs);
      }
    } finally {
      // 循环退出（完成/停止/异常）后清空运行标志与 Promise，保证下次 start 能重新启动新循环。
      this._loopRunning = false;
      this._loopPromise = null;
    }
  }

  /** 进度签名：done + skipped + failed 的总数（任一变化视为有进展） */
  _progressSig() {
    return this.doneCount + this.skipped.size + this.failed.size;
  }

  /**
   * 停滞收尾（对齐需求 B4）：任务长期无进展时——
   *   1) 先把「bot 自身站立格（脚/头所在格）」这类不可放的剩余目标标 skipped 并上报；
   *   2) 若仍有剩余：按 stallAction（默认 fail）把剩余判 failed / skipped，并结束循环，绝不无限 running。
   */
  _handleStall() {
    for (const [key, t] of Array.from(this.remaining.entries())) {
      if (this._isBotBodyCell(t)) this._markSkipped(key, 'bot_occupied');
    }
    if (this.remaining.size === 0) {
      this.state = 'completed';
      this._emitProgress(true);
      this.io.emit && this.io.emit('printer_completed', this.getStatus());
      return;
    }
    const action = this.opts.stallAction === 'skip' ? 'skip' : 'fail';
    const keys = Array.from(this.remaining.keys());
    if (action === 'skip') {
      for (const k of keys) this._markSkipped(k, 'stalled');
    } else {
      for (const k of keys) {
        const t = this.remaining.get(k);
        if (t) { this.failed.set(k, 'stalled_unreachable'); this.remaining.delete(k); this._indexRemove(t); }
      }
    }
    this.state = this.remaining.size === 0 ? (action === 'skip' ? 'completed' : 'failed') : 'failed';
    this._emitProgress(true);
    this.io.emit && this.io.emit('printer_stalled', {
      jobId: this.jobId, action, remaining: this.remaining.size,
      failed: this.failed.size, skipped: this.skipped.size,
    });
    if (this.state === 'completed') {
      this.io.emit && this.io.emit('printer_completed', this.getStatus());
    }
  }

  /** 目标格是否正好是 bot 当前身体占位格（脚所在格或头所在格）——这类格无法放置 */
  _isBotBodyCell(t) {
    if (!this.bot || !this.bot.entity || !this.bot.entity.position) return false;
    const p = this.bot.entity.position;
    const fx = Math.floor(p.x), fy = Math.floor(p.y), fz = Math.floor(p.z);
    return t.x === fx && t.z === fz && (t.y === fy || t.y === fy + 1);
  }

  /**
   * 计算楼梯「站位策略」的站位格：目标朝向的背面同高。
   * 要朝东(facing=east)→站目标西侧；朝西→东侧；朝南→北侧；朝北→南侧。
   * @returns {{x:number,y:number,z:number}|null}
   */
  _stairStandCell(t) {
    const f = t && t.state && t.state.facing;
    const DIR = { north: [0, -1], south: [0, 1], east: [1, 0], west: [-1, 0] };
    const d = DIR[f];
    if (!d) return null;
    return { x: t.x - d[0], y: t.y, z: t.z - d[1] };
  }

  /** R2：是否有可用移动原语（生产 = bot.pathfinder 就绪；测试/自定义可用 assumeMoveAvailable 覆盖） */
  _standMoveAvailable() {
    if (this.opts.assumeMoveAvailable) return true;
    if (!this.io || typeof this.io.moveTo !== 'function') return false;
    const pf = this.bot && this.bot.pathfinder;
    return !!(pf && typeof pf.setGoal === 'function');
  }

  /**
   * R1：校验站位格是否可站——脚下实心、脚/头位可穿过(非实心)、且不是其它待放目标格。
   * 不满足则不应进入站位策略（回退为非站位 best-effort，避免移动失败后 20s stall）。
   */
  _stairStandCellValid(stand, target) {
    if (!stand) return false;
    if (target && stand.x === target.x && stand.z === target.z && stand.y === target.y) return false;
    const feet = this._readBlock(stand.x, stand.y, stand.z);
    const head = this._readBlock(stand.x, stand.y + 1, stand.z);
    const ground = this._readBlock(stand.x, stand.y - 1, stand.z);
    if (!this._isPassable(feet.name)) return false;   // 脚位必须可穿过（非实心）
    if (!this._isPassable(head.name)) return false;   // 头位必须可穿过
    if (this._isPassable(ground.name)) return false;  // 脚下必须是实心（非空气/非可穿过）
    // 不落在其它尚未完成的目标格（含本目标自身，已在上面挡掉）
    if (this.remaining.has(positionKey(stand.x, stand.y, stand.z))) return false;
    return true;
  }

  /** 执行一个 tick，返回本 tick 有效放置数 */
  async _tick() {
    if (!this.bot || !this.bot.entity || !this.bot.entity.position) return 0;

    const candidates = this._collectCandidates();
    if (candidates.length === 0) {
      if (this.opts.autoAdvance && this.remaining.size > 0) await this._advance();
      return 0;
    }
    const ordered = this._orderCandidates(candidates);

    let placed = 0;
    for (const cand of ordered) {
      if (this.state !== 'running' || this._stopRequested) break;
      if (placed >= this.opts.blocksPerTick) break;
      const ok = await this._placeOne(cand);
      if (ok) placed++;
      if (this.opts.placeIntervalMs > 0) await sleep(this.opts.placeIntervalMs);
    }
    if (placed > 0) this._emitProgress(false);
    return placed;
  }

  // ────────────────────────────── 候选收集与排序 ──────────────────────────────

  /**
   * 收集「当前可尝试」的候选：在交互范围内、未完成、未冷却、当前世界与投影不符。
   * 使用分区索引只遍历附近分区，避免 O(总目标数)。
   */
  _collectCandidates() {
    const now = Date.now();
    const pos = this.bot.entity.position;
    const px = pos.x, py = pos.y, pz = pos.z;
    const r = this.opts.range;

    // 计算需要遍历的分区范围（半径 r 覆盖的区块段）
    const minSX = Math.floor((px - r) / 16), maxSX = Math.floor((px + r) / 16);
    const minSY = Math.floor((py - r) / 16), maxSY = Math.floor((py + r) / 16);
    const minSZ = Math.floor((pz - r) / 16), maxSZ = Math.floor((pz + r) / 16);

    const out = [];
    for (let sx = minSX; sx <= maxSX; sx++) {
      for (let sy = minSY; sy <= maxSY; sy++) {
        for (let sz = minSZ; sz <= maxSZ; sz++) {
          const set = this._sectionIndex.get(`${sx},${sy},${sz}`);
          if (!set) continue;
          for (const key of Array.from(set)) {
            const t = this.remaining.get(key);
            if (!t) { set.delete(key); continue; }
            // 跳过指定方块（对应 mod PRINT_SKIP）：命中即标记 skipped，不放置、不算失败
            if (this._isSkippedBlock(t.block)) { this._markSkipped(key); continue; }
            // 单格冷却
            const cd = this._cooldowns.get(key);
            if (cd && now < cd) continue;
            // 材料冷却
            const icd = this._itemCooldowns.get(t.item);
            if (icd && now < icd) continue;
            // 距离校验（方块中心）
            const dx = t.x + 0.5 - px, dy = t.y + 0.5 - py, dz = t.z + 0.5 - pz;
            const dist = Math.sqrt(dx * dx + dy * dy + dz * dz);
            if (dist > r) continue;
            // 懒对账：若当前已是目标状态，直接完成
            const rb = this._readBlock(t.x, t.y, t.z);
            if (this._matches(t, rb)) {
              this._markPlaced(key);
              continue;
            }
            out.push({ target: t, dist, item: t.item });
          }
        }
      }
    }
    return out;
  }

  /**
   * 排序（材料分组 = 减少换手；组内自下而上 + 层内最近邻 = 减少走动/重复寻路）。
   * 对应 SortedSchematicTargetQueue 的「稳定材料分组 + 移动窗口」思想：
   *   1) 先按材料分组，组按待放数量降序（先集中放数量最多的材料，减少换手）；
   *   2) 组内按 y 分层，先下后上（保证支撑、且不踩着未完成目标）；
   *   3) 层内用贪心最近邻（从 bot / 上一格位置出发）串联，缩短移动路径、减少来回。
   */
  _orderCandidates(candidates) {
    const groups = new Map(); // item -> cand[]
    for (const c of candidates) {
      let g = groups.get(c.item);
      if (!g) { g = []; groups.set(c.item, g); }
      g.push(c);
    }
    const orderedGroups = Array.from(groups.entries()).sort((a, b) => b[1].length - a[1].length);
    const pos = (this.bot && this.bot.entity && this.bot.entity.position) || null;
    let cx = pos ? pos.x : 0, cy = pos ? pos.y : 0, cz = pos ? pos.z : 0;
    const out = [];
    for (const [, list] of orderedGroups) {
      list.sort((a, b) => a.target.y - b.target.y); // 先下后上
      let i = 0;
      while (i < list.length) {
        const y = list[i].target.y;
        // 收集同一层
        const layer = [];
        while (i < list.length && list[i].target.y === y) { layer.push(list[i]); i++; }
        // 层内贪心最近邻
        let px = cx, py = cy, pz = cz;
        while (layer.length > 0) {
          let bi = 0, bd = Infinity;
          for (let j = 0; j < layer.length; j++) {
            const tt = layer[j].target;
            const d = (tt.x + 0.5 - px) ** 2 + (tt.y + 0.5 - py) ** 2 + (tt.z + 0.5 - pz) ** 2;
            if (d < bd) { bd = d; bi = j; }
          }
          const chosen = layer.splice(bi, 1)[0];
          out.push(chosen);
          px = chosen.target.x + 0.5; py = chosen.target.y + 0.5; pz = chosen.target.z + 0.5;
        }
        cx = px; cy = py; cz = pz;
      }
    }
    return out;
  }

  // ────────────────────────────── 单格放置 ──────────────────────────────

  /**
   * 尝试放置一个目标格。返回 true 表示本 tick 计为一次有效放置（已完成）。
   */
  async _placeOne(cand) {
    const t = cand.target;
    const key = t.key;

    // 0) R2：站位模式依赖可用的移动原语（生产 = bot.pathfinder）。若不可用 → 自动回退 none 并 warn 一次，
    //    避免「无 pathfinder 时全部楼梯 20s stall→fail」。
    if (this.opts.stairFacingMode === 'stand' && !this._standMoveAvailable()) {
      this.opts.stairFacingMode = 'none';
      if (!this._standFallbackWarned) {
        this._standFallbackWarned = true;
        const msg = 'stairFacingMode=stand 但无可用的移动原语(bot.pathfinder/move)，已自动回退 none';
        try { console.warn('[printer] ' + msg); } catch (e) { /* ignore */ }
        this.io.emit && this.io.emit('printer_warn', { jobId: this.jobId, warn: 'stairFacingFallbackNoMove', message: msg });
      }
    }

    // 1) 下落方块支撑检查（对齐 mod FALLING_CHECK：下方为空气/液体 → 跳过，不热重试）
    if (isFallingBlockName(t.block)) {
      const below = this._readBlock(t.x, t.y - 1, t.z);
      if (this._isAirLike(below.name) || this._isLiquid(below.name)) {
        this._setCooldown(key, this.opts.fallingCooldownMs);
        return false;
      }
    }

    // 2) 备料：确保手持是正确的方块物品
    const held = this.io.getHeldItemName ? this.io.getHeldItemName() : null;
    if (normId(held) !== normId(t.item)) {
      let res = this.io.selectItem ? await this.io.selectItem(t.item) : { success: false, error: 'no selectItem' };
      if (!res || !res.success) {
        // 尝试让上层补给一次
        let resolved = false;
        if (this.io.resolveMissing) {
          try { resolved = await this.io.resolveMissing(t.item); } catch (e) { resolved = false; }
        }
        if (resolved) {
          res = this.io.selectItem ? await this.io.selectItem(t.item) : { success: false };
        }
        if (!res || !res.success) {
          this.missing.set(t.item, (this.missing.get(t.item) || 0) + 1);
          this._itemCooldowns.set(t.item, Date.now() + this.opts.missingCooldownMs);
          this.io.emit && this.io.emit('printer_missing_material', { jobId: this.jobId, item: t.item, count: this.missing.get(t.item) });
          return false;
        }
      }
    }

    // 3) 放置前再确认一次（可能被其它 bot/玩家补上了）
    const cur = this._readBlock(t.x, t.y, t.z);
    if (this._matches(t, cur)) {
      this._markPlaced(key);
      return true;
    }

    // 3.2) 目标被「不可替换的其它实体方块」占用且不允许替换 → 直接判永久失败（不假成功）。
    //   实机验证 2026-12-09：目标格原本是树叶/枯叶等实体方块时，服务器会拒绝在其位置放置，
    //   旧版 place_block 又无条件返回成功并本地伪造成已放，导致 verify 误判完成。这里显式判失败。
    //   改进：草丛/雪层/藤蔓等「可替换」方块不算占用，允许尝试覆盖放置（不误判永久失败）。
    if (cur && !this._isAirLike(cur.name) && !this._isLiquid(cur.name)
        && normId(cur.name) !== normId(t.block) && !this._isReplaceable(cur.name) && !this.opts.allowReplace) {
      this.failed.set(key, `blocked_by(${cur.name})`);
      this.remaining.delete(key);
      this._indexRemove(t);
      this.io.emit && this.io.emit('printer_target_blocked', {
        jobId: this.jobId, x: t.x, y: t.y, z: t.z, expected: t.block, found: cur.name,
      });
      return false;
    }

    // 3.5) 替换：当前是「错误实体方块」且允许替换 → 先挖掉再放（对应 mod PRINT_REPLACE）
    if (this.opts.allowReplace && cur && !this._isAirLike(cur.name) && !this._isLiquid(cur.name)
        && !this._isReplaceable(cur.name) && normId(cur.name) !== normId(t.block)) {
      if (this.io.digBlock) {
        try { await this.io.digBlock({ x: t.x, y: t.y, z: t.z }); } catch (e) { /* ignore */ }
        if (this.opts.digDelayMs > 0) await sleep(this.opts.digDelayMs);
      }
    }

    // 4) 放置：解析点击面 / 朝向(yaw) / 次数（半砖、楼梯、柱状可确定性控制）
    const plan = resolvePlacement(t.block, t.state);
    // 对照/规避开关：关闭 controlFacing 时楼梯退回旧行为（AUTO 选面、不转头、不保证朝向）
    if (this.opts.controlFacing === false && isStairBlock(t.block)) {
      plan.face = 'AUTO'; plan.lookYaw = null; plan.lookPitch = null;
    }
    // 4.1) 楼梯「站位策略」（stairFacingMode='stand'）：楼梯 facing=放置瞬间玩家 yaw；
    //   常规 place_block 会 lookAt(目标) 覆盖 yaw。这里先把 bot 移到「目标朝向的背面同高」
    //   （朝东→站目标西侧…），再让 place_block 的 lookAt 从该侧瞄准目标——此时水平朝向恰为
    //   目标 facing，服务器也因真实瞄准而接受命中；half 仍由点击面控制（bottom→UP / top→DOWN）。
    if (this.opts.stairFacingMode === 'stand' && isStairBlock(t.block) && t.state && t.state.facing) {
      const stand = this._stairStandCell(t);
      // R1：站位格需可站（脚下实心/身位可穿/非其它待放目标）；不满足则回退非站位 best-effort
      if (stand && this._stairStandCellValid(stand, t) && this.bot && this.bot.entity && this.bot.entity.position) {
        const p = this.bot.entity.position;
        const near = Math.abs(p.x - (stand.x + 0.5)) < 0.9
          && Math.abs(p.z - (stand.z + 0.5)) < 0.9
          && Math.abs(p.y - stand.y) < 1.8;
        if (!near) {
          const mv = this.io.moveTo
            ? await this.io.moveTo({ x: stand.x, y: stand.y, z: stand.z, max_offset: 1, timeout_ms: this.opts.stairMoveTimeoutMs || 4000 })
            : { success: false, error: 'no moveTo' };
          if (!mv || !mv.success) { this._setCooldown(key, this.opts.failCooldownMs); return false; }
          await sleep(this.opts.stairSettleMs == null ? 120 : this.opts.stairSettleMs);
        }
        plan.face = (t.state.half === 'top') ? 'DOWN' : 'UP';
        plan.lookYaw = null; plan.lookPitch = null; // 交给 place_block 的 lookAt 决定水平朝向
      }
    }
    // 楼梯等朝向类若解析出 yaw，先转头使放置时玩家朝向决定方块 FACING
    if (plan.lookYaw !== null && plan.lookYaw !== undefined && this.bot && typeof this.bot.look === 'function') {
      try { await this.bot.look(plan.lookYaw, plan.lookPitch === null || plan.lookPitch === undefined ? 0 : plan.lookPitch, true); } catch (e) { /* ignore */ }
    }
    // 需要放置次数：double-slab 视当前状态决定放 1 次（已有单层→合并）还是 2 次（先底后合并）
    let passes = Math.max(1, plan.passes | 0 || 1);
    if (plan.passes === 2) {
      const curIsSlab = normId(cur.name) === normId(t.block) && cur.props && cur.props.type && cur.props.type !== 'double';
      passes = curIsSlab ? 1 : 2;
    }

    for (let pass = 0; pass < passes; pass++) {
      const res = this.io.placeBlock
        ? await this.io.placeBlock({ x: t.x, y: t.y, z: t.z, face: plan.face, lookYaw: plan.lookYaw, lookPitch: plan.lookPitch })
        : { success: false, error: 'no placeBlock' };

      if (!res || !res.success) {
        const err = String((res && res.error) || '');
        const fail = (this._failCount.get(key) || 0) + 1;
        this._failCount.set(key, fail);
        if (/下落方块无支撑/.test(err)) this._setCooldown(key, this.opts.fallingCooldownMs);
        else if (fail >= this.opts.maxPlaceFailBeforeCooldown) this._setCooldown(key, this.opts.failCooldownMs * 3);
        else this._setCooldown(key, this.opts.failCooldownMs);
        if (fail >= 10) {
          // 连续失败过多：判永久失败（人工排查），避免拖死整轮
          this.failed.set(key, err || 'place_failed');
          this.remaining.delete(key);
          this._indexRemove(t);
        }
        return false;
      }

      // 多次放置（double-slab）：第一遍后等目标格出现同名底砖，再放第二遍合并
      if (pass < passes - 1) {
        const ok = await this._waitBlockName(t, t.block, this.opts.verifyTimeoutMs || 300);
        if (!ok) break; // 第一遍没出现底砖，交给最终校验兜底
      }
    }

    // 5) 校验：区分「根本没放上」与「放上了但状态不对」
    if (this.opts.verify) {
      const v = await this._verifyDetail(t);
      if (!v.ok) {
        const nameMatches = v.block && normId(v.block.name) === normId(t.block);
        if (nameMatches) {
          // 方块名对了但状态不符（如朝向/半砖上下错）——累计到上限判永久失败，防死循环
          const mc = (this._stateMismatch.get(key) || 0) + 1;
          this._stateMismatch.set(key, mc);
          if (mc >= (this.opts.stateMismatchMax || 4)) {
            this.failed.set(key, `state_mismatch(${JSON.stringify(t.state||{})})`);
            this.remaining.delete(key);
            this._indexRemove(t);
            this.io.emit && this.io.emit('printer_state_mismatch_failed', { jobId: this.jobId, x: t.x, y: t.y, z: t.z, block: t.block, state: t.state || null });
            return false;
          }
        }
        this._setCooldown(key, this.opts.failCooldownMs);
        const fail = (this._failCount.get(key) || 0) + 1;
        this._failCount.set(key, fail);
        return false;
      }
    }
    this._markPlaced(key);
    return true;
  }

  /**
   * 放置后读取世界校验；返回 {ok, block(最后一次读到的方块)}。
   * 改进（2026-12-09）：由「固定 sleep verifyDelayMs × 次数」改为「本地世界缓存轮询」——
   * 读的是 mineflayer 本地缓存（无网络开销），每 verifyPollMs 读一次直到匹配或 verifyTimeoutMs 超时。
   * loopback 服务器下通常 20~60ms 命中，比原来固定 120ms（且最多 3 次）快数倍；
   * 慢服仍可等满超时，保证「真读服务器」而非伪造。
   */
  async _verifyDetail(t) {
    const pollMs = Math.max(1, (this.opts.verifyPollMs == null ? 8 : this.opts.verifyPollMs) | 0);
    const timeoutMs = Math.max(pollMs, (this.opts.verifyTimeoutMs == null ? 300 : this.opts.verifyTimeoutMs) | 0);
    let waited = 0;
    let last = null;
    // eslint-disable-next-line no-constant-condition
    while (true) {
      const rb = this._readBlock(t.x, t.y, t.z);
      last = rb;
      if (this._matches(t, rb)) return { ok: true, block: rb };
      if (waited >= timeoutMs) break;
      await sleep(pollMs);
      waited += pollMs;
    }
    return { ok: false, block: last };
  }

  /** 轮询等待目标格出现指定方块名（用于 double-slab 第一遍后的合并前确认） */
  async _waitBlockName(t, name, timeoutMs) {
    const pollMs = Math.max(1, (this.opts.verifyPollMs == null ? 8 : this.opts.verifyPollMs) | 0);
    let waited = 0;
    // eslint-disable-next-line no-constant-condition
    while (true) {
      const rb = this._readBlock(t.x, t.y, t.z);
      if (normId(rb.name) === normId(name)) return true;
      if (waited >= timeoutMs) return false;
      await sleep(pollMs);
      waited += pollMs;
    }
  }

  /** 兼容旧调用：只返回是否校验通过 */
  async _verify(t) {
    const v = await this._verifyDetail(t);
    return v.ok;
  }

  // ────────────────────────────── 自动靠近（启发式） ──────────────────────────────

  async _advance() {
    const pos = this.bot.entity.position;
    // 最近（3D 距离）的未完成目标
    let best = null, bestD = Infinity;
    for (const t of this.remaining.values()) {
      const dx = t.x + 0.5 - pos.x, dy = t.y + 0.5 - pos.y, dz = t.z + 0.5 - pos.z;
      const d = dx * dx + dy * dy + dz * dz;
      if (d < bestD) { bestD = d; best = t; }
    }
    if (!best) return;
    if (this._advanceTarget && this._advanceTarget.key === best.key) {
      // 上一 tick 就在靠近同一目标但没成功，避免每 tick 重复寻路
      return;
    }
    this._advanceTarget = best;

    const stands = this._computeStandCandidates(best);
    if (stands.length === 0) {
      this._setCooldown(best.key, this.opts.advanceFailCooldownMs);
      this._advanceTarget = null;
      return;
    }
    // 选择离 bot 最近的站位
    stands.sort((a, b) => {
      const da = (a.x - pos.x) ** 2 + (a.y - pos.y) ** 2 + (a.z - pos.z) ** 2;
      const dbb = (b.x - pos.x) ** 2 + (b.y - pos.y) ** 2 + (b.z - pos.z) ** 2;
      return da - dbb;
    });
    for (const s of stands.slice(0, 6)) {
      const r = this.io.moveTo
        ? await this.io.moveTo({ x: s.x, y: s.y, z: s.z, max_offset: 0, timeout_ms: this.opts.advanceTimeoutMs })
        : { success: false };
      if (r && r.success) { this._advanceTarget = null; return; }
    }
    this._setCooldown(best.key, this.opts.advanceFailCooldownMs);
    this._advanceTarget = null;
  }

  /**
   * 为一个目标生成候选站立点（启发式）：
   * 在目标同层/下一层/上一层 3×3 邻域内挑一个「脚下实心、身位可站、且不是未完成目标」的格子。
   */
  _computeStandCandidates(t) {
    const out = [];
    const dirs = [
      [1, 0], [-1, 0], [0, 1], [0, -1],
      [1, 1], [1, -1], [-1, 1], [-1, -1],
    ];
    for (const dy of [0, -1, 1]) {
      for (const [dx, dz] of dirs) {
        const sx = t.x + dx, sy = t.y + dy, sz = t.z + dz;
        const sk = positionKey(sx, sy, sz);
        // 不能站在「尚未完成的目标」上（否则之后要往脚下放块会冲突）
        if (this.remaining.has(sk)) continue;
        const feet = this._readBlock(sx, sy, sz);
        const head = this._readBlock(sx, sy + 1, sz);
        const ground = this._readBlock(sx, sy - 1, sz);
        if (!this._isPassable(feet.name) || !this._isPassable(head.name)) continue;
        if (this._isAirLike(ground.name) || this._isLiquid(ground.name)) continue;
        // 站立点到目标距离需在交互范围内
        const dd = Math.sqrt((sx + 0.5 - t.x - 0.5) ** 2 + (sy + 0.5 - t.y - 0.5) ** 2 + (sz + 0.5 - t.z - 0.5) ** 2);
        if (dd > this.opts.range + 0.5) continue;
        out.push({ x: sx, y: sy, z: sz });
      }
    }
    return out;
  }

  // ────────────────────────────── 对账 / 世界读取 ──────────────────────────────

  /** 开始时全量对账：把当前已符合投影的目标标记完成（分段让出事件循环） */
  async _reconcileAll() {
    const entries = Array.from(this.remaining.entries());
    let i = 0;
    for (const [key, t] of entries) {
      if (this._stopRequested) return;
      if (!this.remaining.has(key)) continue;
      const rb = this._readBlock(t.x, t.y, t.z);
      if (this._matches(t, rb)) this._markPlaced(key);
      i++;
      if (i % this.opts.reconcileChunk === 0) {
        this._emitProgress(false);
        await sleep(0);
      }
    }
    this._emitProgress(true);
  }

  /** 读世界方块：返回 {name(已归一化), props} */
  _readBlock(x, y, z) {
    try {
      let blk = null;
      if (this.io.readBlock) {
        blk = this.io.readBlock(x, y, z);
      } else if (this.bot && typeof this.bot.blockAt === 'function') {
        const Vec3 = require('vec3');
        blk = this.bot.blockAt(new Vec3(x, y, z));
      }
      if (!blk) return { name: 'air', props: {} };
      let props = {};
      try {
        if (typeof blk.getProperties === 'function') props = blk.getProperties() || {};
        else if (blk.properties) props = blk.properties;
        else if (blk.props) props = blk.props; // 兼容自注入 readBlock 返回 {name, props}
      } catch (e) { props = {}; }
      return { name: normId(blk.name), props };
    } catch (e) {
      return { name: 'air', props: {} };
    }
  }

  /** 当前世界是否匹配投影目标（方块名 + 可选状态子集） */
  _matches(t, rb) {
    if (!rb || normId(rb.name) !== normId(t.block)) return false;
    if (t.state && typeof t.state === 'object') {
      for (const k of Object.keys(t.state)) {
        const want = String(t.state[k]);
        const got = rb.props && rb.props[k] !== undefined ? String(rb.props[k]) : undefined;
        if (got !== want) return false;
      }
    }
    return true;
  }

  // ────────────────────────────── 工具 ──────────────────────────────

  _isAirLike(name) {
    const n = normId(name);
    return !n || n === 'air' || n === 'void_air' || n === 'cave_air';
  }

  _isLiquid(name) {
    const n = normId(name);
    return n.includes('water') || n.includes('lava') || n === 'bubble_column';
  }

  _isPassable(name) {
    const n = normId(name);
    if (this._isAirLike(n)) return true;
    // 可替换/可穿过的常见方块（放置时会被覆盖，站立时视为可站）
    return (
      n === 'short_grass' || n === 'tall_grass' || n === 'fern' || n === 'dead_bush' ||
      n === 'snow' || n === 'vine' || n === 'torch' || n === 'wall_torch' ||
      n.endsWith('_carpet') || n === 'fire' || n === 'ladder'
    );
  }

  /**
   * 是否「可替换」方块（对齐 mod BlockUtils.isReplaceable 的常见集）：
   * 这些方块占着目标格时不算「被占用」，可直接覆盖放置，不应判永久失败。
   */
  _isReplaceable(name) {
    const n = normId(name);
    if (this._isAirLike(n) || this._isLiquid(n)) return true;
    if (n.endsWith('_carpet')) return true;
    const REPLACEABLE = new Set([
      'short_grass', 'tall_grass', 'fern', 'large_fern', 'dead_bush', 'snow', 'vine',
      'torch', 'wall_torch', 'soul_torch', 'soul_wall_torch', 'fire', 'soul_fire',
      'ladder', 'hanging_roots', 'glow_lichen', 'moss_carpet', 'pale_moss_carpet',
      'crimson_roots', 'warped_roots', 'nether_sprouts', 'seagrass', 'tall_seagrass',
      'kelp', 'kelp_plant', 'sugar_cane', 'brown_mushroom', 'red_mushroom',
      'dandelion', 'poppy', 'oxeye_daisy', 'cornflower', 'azure_bluet',
      'wheat', 'carrots', 'potatoes', 'beetroots', 'sweet_berry_bush',
      'lever', 'tripwire', 'tripwire_hook', 'redstone_wire', 'rail',
    ]);
    return REPLACEABLE.has(n);
  }

  _sectionKey(x, y, z) {
    return `${x >> 4},${y >> 4},${z >> 4}`;
  }

  _indexAdd(t) {
    const sk = this._sectionKey(t.x, t.y, t.z);
    let set = this._sectionIndex.get(sk);
    if (!set) { set = new Set(); this._sectionIndex.set(sk, set); }
    set.add(t.key);
  }

  _indexRemove(t) {
    const sk = this._sectionKey(t.x, t.y, t.z);
    const set = this._sectionIndex.get(sk);
    if (set) set.delete(t.key);
  }

  _markPlaced(key) {
    if (!this.remaining.has(key)) return;
    const t = this.remaining.get(key);
    this.remaining.delete(key);
    this._indexRemove(t);
    this._failCount.delete(key);
    this._cooldowns.delete(key);
    this._stateMismatch.delete(key);
    this.doneCount++;
  }

  /** 该方块是否在 skipBlocks 里（归一化比较） */
  _isSkippedBlock(blockName) {
    const list = this.opts.skipBlocks;
    if (!Array.isArray(list) || list.length === 0) return false;
    const n = normId(blockName);
    for (const s of list) {
      if (normId(s) === n) return true;
    }
    return false;
  }

  /** 标记跳过（移出 remaining，计入 skipped，不算失败）。reason 可选：bot_occupied/stalled 等 */
  _markSkipped(key, reason) {
    if (!this.remaining.has(key)) return;
    const t = this.remaining.get(key);
    this.remaining.delete(key);
    this._indexRemove(t);
    this.skipped.set(key, reason ? `${t.block}(${reason})` : t.block);
    this._failCount.delete(key);
    this._cooldowns.delete(key);
    this.io.emit && this.io.emit('printer_target_skipped', { jobId: this.jobId, x: t.x, y: t.y, z: t.z, block: t.block, reason: reason || null });
  }

  _setCooldown(key, ms) {
    this._cooldowns.set(key, Date.now() + Math.max(0, ms | 0));
  }

  _emitProgress(force) {
    const now = Date.now();
    if (!force && now - this._lastProgressAt < this.opts.progressIntervalMs) return;
    this._lastProgressAt = now;
    if (this.io.emit) {
      this.io.emit('printer_progress', {
        jobId: this.jobId,
        state: this.state,
        total: this.total,
        done: this.doneCount,
        remaining: this.remaining.size,
        failed: this.failed.size,
        skipped: this.skipped.size,
        missing: Array.from(this.missing.keys()),
        bounds: this.job ? this.job.bounds : null,
      });
    }
  }
}

module.exports = { PrinterEngine, DEFAULT_OPTIONS, sleep };
