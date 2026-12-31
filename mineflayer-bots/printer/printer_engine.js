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

const { positionKey, normId, isFallingBlockName, isStairBlock, resolvePlacement, encodeAccuratePlacementV3 } = require('./schematic');

// 安全 Vec3 构造：测试/无 node_modules 环境下优雅退化为普通 {x, y, z}，避免热路径反复 require('vec3')
let _Vec3 = null;
try { _Vec3 = require('vec3').Vec3 || require('vec3'); } catch (e) { _Vec3 = null; }
function makeVec3(x, y, z) {
  return _Vec3 ? new _Vec3(x, y, z) : { x, y, z };
}

/** 默认配置（可被 loadJob/start 传入的 config 覆盖） */
const DEFAULT_OPTIONS = {
  // 放置半径（格，欧氏距离；服务器交互距离约 4.5，默认 4.5 用满可达范围）
  range: 4.5,
  // ── S 型带状扫描（需求模块 1.1）：X/Z 水平面，奇带 +Z、偶带 -Z 往返 ──
  //   bandScan=true 时按「带」组织候选顺序（带内仍保留材料分组，减少换手）；
  //   bandRadius=R（默认 4）；bandStep=null → 2R+1，可传 2R 留 1 格重叠；bandMargin 为 Z 两侧外扩。
  bandScan: true,
  bandRadius: 4,
  bandStep: null,
  bandMargin: 0,
  // ── 条带扫掠 S 型（strip_sweep，需求：沿中线边走边铺整条 9 格宽带）──
  //   true 时走独立主循环（不依赖 autoAdvance 就近爬行）：分带 → bot 站到带中线 →
  //   沿「行走轴」从头直走到尾 → 每到一个位置把「水平半径 R 内所有未放置目标」批量放掉 →
  //   相邻带反向（S 型折返）。默认 false，完全不影响 greedy/band 既有行为与单测。
  //   参数 R 复用 bandRadius（默认 4）、带间距复用 bandStep（默认 2R+1=9，可配 2R 留重叠）。
  stripSweep: false,
  // 分带轴：'auto'（默认，较长边作行走轴、较短边作分带轴 → 条带数最少）| 'x' | 'z'
  stripBandAxis: 'auto',
  // 上层条带段显式指定起始行走方向（1 / -1 / 0=自动奇正偶反）与带中线（null=自动）
  stripStartDirection: 0,
  stripBandCenter: null,
  // 站立面：bot 脚 y = buildY + stripStandOffset。1=站在画层顶（脚在画层上方 1 格，生产推荐）；
  //   0=站在画层同层（画层正下方有实心平台的平坦场景）。
  stripStandOffset: 1,
  // 每次沿行走轴前进的格数；<=0 用默认 min(R,3)（≤R 保证下一落脚点已在上一窗口内铺好）
  stripAdvance: 0,
  // 带内/补放 move_to 的位置容差：默认 1（探针直走场景）。生产「站在画层顶行走」建议 0，
  //   强制精确站到 buildY+1（配合 advance≤R 保证下一落脚点已在上一窗口铺好，可稳定爬到画层顶）。
  stripMoveMaxOffset: 1,
  // 带末/区间漏块复核时单次 move_to 的阶段超时（ms）
  stripMoveTimeoutMs: 10000,
  // 每 tick 最多「有效放置」块数（失败/缺料不计入）
  blocksPerTick: 32,
  // tick 间隔（ms）
  tickIntervalMs: 10,
  // 两次放置之间的额外等待（place_block 内部本身已有约 400ms 等待，默认再加 0）
  placeIntervalMs: 0,
  // ── 批量流水线 / 安全限速（Phase3 高速打印）──
  // 每批「先连续发多块 → 再批量校验」的放置块数上限（batchVerify=true 时生效）
  batchSize: 16,
  // 批量校验开关：true=流水线（连发多块→后置批量校验，吞吐高）；false=逐块校验（兼容/回滚/对照）
  batchVerify: true,
  // 安全限速档（真实服防吞包/反作弊）：2026-12-11 起默认 false（原生高速，真机默认 ≥20 块/s）；
  //   真实服防吞包/反作弊时置 true 或调高下面三项 caps（maxPPS≥30 / maxPerTick、maxBatch≥16 仍可达 ≥20）。
  safeMode: false,
  // safeMode 下每 tick 最多有效放置数上限
  safeModeMaxPerTick: 16,
  // safeMode 下每批最多放置数上限
  safeModeMaxBatch: 16,
  // safeMode 下每秒最多发包数（推导最小发包间隔 = ceil(1000/该值) ms）；默认放宽到 40 以仍可达 ≥20 块/s
  safeModeMaxPacketsPerSec: 40,
  // 平坦场景（如地图画，目标正下方即平台）信任服务器下方有参考块：跳过「参考不可读→垫块」的
  // 300~400ms/1.5s 兜底等待，直接以目标下方为参考发包（服务器判定成败，最终仍由 verify 读真实状态确认）。
  // 默认 false（保持既有行为）；平坦地面批量打印可开启以进一步提速。仅当目标正下方确有实心平台时使用。
  trustDown: false,
  // 凭空放置（2026-12-13，对齐 litematica-printer `Configs.Print.PLACE_IN_AIR`）：
  //   true 时把 use_item_on 包 location 指向目标格本身（不依赖相邻参考块、不垫块、不转头），
  //   由服务器判定落位；引擎仍 verify 读真实状态，绝不本地伪造。2026-12-13 起【默认开启】；
  //   后端会显式下发 placeInAir（env/任务级可关），此默认仅作引擎单独运行时的兜底。
  //   ⚠️ 依赖服务端接受「对空气格 use_item_on」的放置（多数原版/宽松服接受，严格反作弊服可能拒绝）。
  placeInAir: true,
  // 参考就绪感知（多分层/3D 结构）：流水线批内只发放「参考面已在客户端世界就绪」的块，
  //   若某块的参考邻居是「尚未放置的其它目标」则本 tick 延后，避免误触发垫块兜底（可能垫错/拖慢）。
  //   平坦单层（地图画）不受影响（下方为平台非目标）。2026-12-11 起默认 true。
  referenceAware: true,
  // 高速发 look 包优化：true 时，批量流水线对本批「非朝向类」方块跳过逐块 lookAt（forceLook:'ignore'），
  //   改为每批先对区域中心 force look 一次。单块放置 ~80ms→~1ms（服务器按覆盖范围接受）。2026-12-11 起默认 true（原生高速）。
  //   楼梯/朝向类方块（plan.lookYaw 非空或 stairs）始终走正常 lookAt，不受此开关影响。
  fastLook: true,
  // 放置后等待再读世界校验（ms）——已废弃，保留仅为旧配置兼容；
  // 现改为「本地世界缓存轮询」：verifyPollMs 间隔读一次，直到匹配或 verifyTimeoutMs 超时。
  verifyDelayMs: 120,
  // 校验轮询间隔（ms）：读的是 mineflayer 本地世界缓存（不产生网络流量），可很小
  verifyPollMs: 8,
  // 校验总超时（ms）：放置请求发出后，等待服务器块同步落地的上限（loopback 下通常 20~60ms）
  verifyTimeoutMs: 400,
  // 批量校验提前收敛（ms）：已部分确认且距离上次新确认超过该值时提前结束本批，防单格慢包阻塞整批流水线
  verifyEarlyExitMs: 180,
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
  // 轻松放置协议 V3（Accurate Block Placement / Litemoretica，2026-12-29）：
  //   true 时对楼梯/半砖/活板门/观察者/中继器/比较器/活塞等朝向类方块，把状态用 V3 位打包
  //   成 cursorX 偏移传给 placeBlock（见 schematic.encodeAccuratePlacementV3）。
  //   默认 false = 完全保持现有行为，可随时回退。
  accuratePlacementV3: false,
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

// ────────────────────────────── S 型带状扫描（需求 1.1）──────────────────────────────
// X/Z 水平面，严禁用 Y。带中心 = minX + R, minX + R + step, …（step 默认 2R+1，可配 2R 留重叠）；
// 奇带沿 +Z、偶带沿 -Z 往返（boustrophedon），最大化复用打印半径、减少折返空跑。
function effectiveBandStep(radius, step) {
  const r = Math.max(1, radius | 0 || 4);
  if (step == null || (step | 0) < 1) return 2 * r + 1;
  return step | 0;
}

function computeBandCenters(minX, maxX, radius, step) {
  const r = Math.max(1, radius | 0 || 4);
  const st = effectiveBandStep(r, step);
  const centers = [];
  let c = (minX | 0) + r;
  const span = Math.max(0, (maxX | 0) - (minX | 0));
  let guard = Math.floor(span / Math.max(1, st)) + 3;
  while (c - r <= (maxX | 0) && guard > 0) {
    centers.push(c);
    c += st;
    guard--;
  }
  if (centers.length === 0) centers.push((minX | 0) + r);
  return centers;
}

/** 由 targets 数组（含 x/z）规划 S 型带。返回 [{index,x_center,x0,x1,z0,z1,direction}] */
function planBands(targets, radius, step, margin) {
  const ts = (targets || []).filter((t) => t && t.x != null && t.z != null);
  if (!ts.length) return [];
  const xs = ts.map((t) => Math.floor(t.x));
  const zs = ts.map((t) => Math.floor(t.z));
  const minX = Math.min(...xs), maxX = Math.max(...xs);
  const minZ = Math.min(...zs) - (margin | 0), maxZ = Math.max(...zs) + (margin | 0);
  const r = Math.max(1, radius | 0 || 4);
  const centers = computeBandCenters(minX, maxX, r, step);
  return centers.map((c, i) => ({
    index: i, x_center: c, x0: c - r, x1: c + r,
    z0: minZ, z1: maxZ, direction: i % 2 === 0 ? 1 : -1,
  }));
}

function bandBoundsOf(band) {
  return band ? [band.x0, band.z0, band.x1, band.z1] : null;
}

/**
 * 条带扫掠 S 型的「分带」规划（与 dispatch_contract.plan_bands 同口径，但支持任意分带轴）。
 * 水平面 X/Z；Y 仅用于确定 buildY（放置层），绝不参与分带/穿行。
 *   分带轴 = 条带沿其排布的轴（间隔 step）；行走轴 = bot 沿其从头走到尾的轴。
 *   默认「较长边作行走轴、较短边作分带轴」→ 条带数最少、折返最少。
 * 返回 { bands:[{index,bandAxis,walkAxis,center,bandLo,bandHi,walkLo,walkHi,direction}],
 *        buildY, bandAxis, walkAxis }
 */
function computeStripBands(targets, radius, step, bandAxisOpt) {
  const ts = (targets || []).filter((t) => t && t.x != null && t.z != null);
  if (!ts.length) return { bands: [], buildY: 0, bandAxis: 'z', walkAxis: 'x' };
  const xs = ts.map((t) => Math.floor(t.x));
  const zs = ts.map((t) => Math.floor(t.z));
  const minX = Math.min(...xs), maxX = Math.max(...xs);
  const minZ = Math.min(...zs), maxZ = Math.max(...zs);
  // buildY = 目标里出现最多的 Y（单层平面即该层）
  const ycount = new Map();
  for (const t of ts) { const y = Math.floor(t.y); ycount.set(y, (ycount.get(y) || 0) + 1); }
  let buildY = 0, best = -1;
  for (const [y, c] of ycount) { if (c > best) { best = c; buildY = y; } }
  const r = Math.max(1, radius | 0 || 4);
  let bandAxis = bandAxisOpt;
  if (bandAxis !== 'x' && bandAxis !== 'z') {
    const spanX = maxX - minX, spanZ = maxZ - minZ;
    // 行走轴 = 较长边；分带轴 = 较短边。相等（正方形）默认分带沿 Z、行走沿 X。
    bandAxis = (spanX > spanZ) ? 'z' : (spanZ > spanX ? 'x' : 'z');
  }
  const walkAxis = bandAxis === 'x' ? 'z' : 'x';
  const lo = bandAxis === 'x' ? minX : minZ;
  const hi = bandAxis === 'x' ? maxX : maxZ;
  const wLo = walkAxis === 'x' ? minX : minZ;
  const wHi = walkAxis === 'x' ? maxX : maxZ;
  const centers = computeBandCenters(lo, hi, r, step);
  const bands = centers.map((c, i) => ({
    index: i, bandAxis, walkAxis, center: c,
    bandLo: c - r, bandHi: c + r,
    walkLo: wLo, walkHi: wHi,
    direction: i % 2 === 0 ? 1 : -1,
  }));
  return { bands, buildY, bandAxis, walkAxis };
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
    /** @type {Set<number>} 已存在的区块段 Y（y >> 4），加速条带分块查询 */
    this._activeSectionYs = new Set();
    /** @type {Array<{x:number,y:number,z:number,block:string}>} 最近已完成放置队列（供 Python 增量同步画布/DB） */
    this._placedQueue = [];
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
    this._pausedAt = 0;
    this._tickCount = 0;
    this._standFallbackWarned = false;
    // 主循环是否在运行。避免用「Promise 是否 settled」判断（Node 无法直接查），
    // 修复「第一次任务完成后 _loopPromise 未置空 → 第二次 start 不再启动循环 → done 永远 0」。
    this._loopRunning = false;
    // 批量流水线 / 安全限速内部状态
    this._nextPacketAt = 0; // safeMode 下下个可发包时间戳（ms）
    this._stats = { packetsSent: 0, batches: 0, maxBatch: 0, verifiedBatches: 0 };
    // S 型带状扫描：带规划 + 已完成带集合
    this.bands = [];
    this.bandDone = new Set();
    // 条带扫掠 S 型（strip_sweep）：分带规划 + 已完成条带集合 + 放置层/轴信息
    this.strips = [];
    this.stripDone = new Set();
    this._stripBuildY = 0;
    this._stripAxis = null;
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
    this._activeSectionYs.clear();
    this._placedQueue = [];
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
    this._nextPacketAt = 0;
    this._stats = { packetsSent: 0, batches: 0, maxBatch: 0, verifiedBatches: 0 };

    for (const [key, t] of job.targets.entries()) {
      this.remaining.set(key, t);
      this._indexAdd(t);
    }
    this.total = this.remaining.size;
    // S 型带状扫描：把任务目标按 X 分带（X/Z 水平面，奇带 +Z、偶带 -Z）
    this._recomputeBands();
    // 条带扫掠 S 型：按分带轴规划条带（stripSweep=true 时生效）
    this._recomputeStrips();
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
    // 条带扫掠：由引擎自主推进移动，禁用「就近爬行」的 autoAdvance，避免两套推进打架
    if (this.opts.stripSweep) this.opts.autoAdvance = false;
    // 用显式的 _loopRunning 判断是否需要启动新循环（旧的已结束则重新启动）。
    if (!this._loopRunning) {
      this._loopRunning = true;
      this._loopPromise = this.opts.stripSweep ? this._runStripLoop() : this._runLoop();
    }
    return this.getStatus();
  }

  pause() {
    if (this.state === 'running') {
      this.state = 'paused';
      this._pausedAt = Date.now();
      try {
        if (this.bot && this.bot.pathfinder && typeof this.bot.pathfinder.stop === 'function') {
          this.bot.pathfinder.stop();
        }
      } catch (e) { /* ignore */ }
      this._emitProgress(true);
    }
    return this.getStatus();
  }

  resume() {
    if (this.state === 'paused') {
      const now = Date.now();
      this.state = 'running';
      // 暂停期间（补货/睡觉/死亡恢复）不计入停滞超时；若已进入恢复，重置停滞基准防瞬间误判 failed
      if (this._pausedAt > 0) {
        const pausedDur = Math.max(0, now - this._pausedAt);
        this._stallRefAt = Math.min(now, (this._stallRefAt || now) + pausedDur);
        this._pausedAt = 0;
      } else {
        this._stallRefAt = now;
      }
      if (!this._loopRunning) {
        this._loopRunning = true;
        this._loopPromise = this.opts.stripSweep ? this._runStripLoop() : this._runLoop();
      }
      this._emitProgress(true);
    }
    return this.getStatus();
  }

  /** 取出并清空最近已确认放置的格子增量队列（O(delta)，供上层实时同步 2D 画布与 DB） */
  drainPlaced(limit = 5000) {
    if (!this._placedQueue.length) return [];
    const n = Math.max(1, Number(limit) || 5000);
    if (this._placedQueue.length <= n) {
      const out = this._placedQueue;
      this._placedQueue = [];
      return out;
    }
    return this._placedQueue.splice(0, n);
  }

  /** 清除缺失材料缓存与冷却（上层补货完成后调用，立即恢复尝试该材料） */
  clearMissing(items = null) {
    if (!items || !Array.isArray(items) || !items.length) {
      this.missing.clear();
      this._itemCooldowns.clear();
      return;
    }
    for (const raw of items) {
      const k = normId(raw);
      for (const mk of Array.from(this.missing.keys())) {
        if (normId(mk) === k) this.missing.delete(mk);
      }
      for (const ck of Array.from(this._itemCooldowns.keys())) {
        if (normId(ck) === k) this._itemCooldowns.delete(ck);
      }
    }
  }

  /** 停止（异步等待循环退出） */
  async stop() {
    this._stopRequested = true;
    if (this.state === 'running' || this.state === 'paused' || this.state === 'reconciling') {
      this.state = 'stopped';
    }
    try {
      if (this.bot && this.bot.pathfinder && typeof this.bot.pathfinder.stop === 'function') {
        this.bot.pathfinder.stop();
      }
    } catch (e) { /* ignore */ }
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
    const pos = (this.bot && this.bot.entity && this.bot.entity.position) || null;
    const curBand = pos ? this._currentBand() : null;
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
      // 需求 1.8：printer_status 增加 current_band / position / action（additive）
      current_band: curBand,
      position: pos ? {
        x: Number(pos.x.toFixed ? pos.x.toFixed(2) : pos.x),
        y: Number(pos.y.toFixed ? pos.y.toFixed(2) : pos.y),
        z: Number(pos.z.toFixed ? pos.z.toFixed(2) : pos.z),
      } : null,
      action: this._actionLabel(),
      bands_total: this.bands.length,
      bands_done: this.bandDone.size,
      // 条带扫掠 S 型诊断（additive）
      strip_mode: !!this.opts.stripSweep,
      strips_total: this.strips ? this.strips.length : 0,
      strips_done: this.stripDone ? this.stripDone.size : 0,
      // Phase3 诊断：发包/批量统计（additive，不影响既有字段契约）
      stats: { ...this._stats },
      options: this.opts,
    };
  }

  /** 依据当前状态/缺料给出动作标签（building/restocking/waiting/offline）。 */
  _actionLabel() {
    if (this.state === 'running' || this.state === 'reconciling') {
      return this.missing.size > 0 ? 'restocking' : 'building';
    }
    if (this.state === 'paused' || this.state === 'idle') return 'waiting';
    if (this.state === 'stopped' || this.state === 'failed') return 'offline';
    if (this.state === 'completed') return 'waiting';
    return 'building';
  }

  /** 重新计算 S 型扫描带（任务装载时调用；X/Z 水平面）。 */
  _recomputeBands() {
    try {
      if (!this.opts || this.opts.bandScan === false || !this.job) {
        this.bands = []; this.bandDone = new Set();
        this._keyBand = new Map(); this._bandRemaining = [];
        return;
      }
      const arr = [];
      for (const t of this.job.targets.values()) arr.push(t);
      this.bands = planBands(arr, this.opts.bandRadius, this.opts.bandStep, this.opts.bandMargin);
      this.bandDone = new Set();
      // 每带剩余目标计数（用于「每条带结束做漏块校验」——带内全部完成即标记 bandDone）
      this._keyBand = new Map();
      this._bandRemaining = new Array(this.bands.length).fill(0);
      if (this.bands.length) {
        for (const [key, t] of this.job.targets.entries()) {
          const b = this._bandForX(t.x);
          if (!b) continue;
          this._keyBand.set(key, b.index);
          this._bandRemaining[b.index]++;
        }
      }
    } catch (e) {
      this.bands = [];
      this._keyBand = new Map();
      this._bandRemaining = [];
    }
  }

  /** 记录某目标格完成/跳过，递减其所属带剩余量；带内清零 → 标记该带完成并广播。 */
  _noteBandKey(key) {
    try {
      if (!this._keyBand || !this._keyBand.has(key)) return;
      const idx = this._keyBand.get(key);
      this._keyBand.delete(key);
      if (this._bandRemaining && this._bandRemaining[idx] > 0) {
        this._bandRemaining[idx]--;
        if (this._bandRemaining[idx] === 0 && !this.bandDone.has(idx)) {
          this.bandDone.add(idx);
          this.io.emit && this.io.emit('printer_band_complete', {
            jobId: this.jobId, band: idx, bands_done: this.bandDone.size, bands_total: this.bands.length,
          });
        }
      }
    } catch (e) { /* ignore */ }
  }

  /** 给定世界 x，返回所属扫描带（无则 null）。 */
  _bandForX(x) {
    if (!this.bands || !this.bands.length) return null;
    const xi = Math.floor(x);
    for (const b of this.bands) if (b.x0 <= xi && xi <= b.x1) return b;
    return null;
  }

  /** 当前 bot 所在扫描带包围盒 [x0,z0,x1,z1]（无 bot 位置/无带 → null）。 */
  _currentBand() {
    const p = this.bot && this.bot.entity && this.bot.entity.position;
    if (!p) return null;
    const b = this._bandForX(p.x);
    return bandBoundsOf(b);
  }

  // ──────────────────── 条带扫掠 S 型（strip_sweep，需求：沿中线边走边铺） ────────────────────
  _stripRadius() { return Math.max(1, (this.opts.bandRadius | 0) || 4); }
  _stripStandOffset() { const v = Number(this.opts.stripStandOffset); return (v === 0 || v === 1) ? v : 1; }
  _stripAdvanceStep() {
    const R = this._stripRadius();
    // 前进上限：不超过水平可达距离（range² - dy² 开方，约 4），保证下一落脚点已在上一窗口铺好
    const reach = Math.sqrt(Math.max(1, (this.opts.range || 4.5) * (this.opts.range || 4.5) - 0.25));
    const cap = Math.max(1, Math.min(R, Math.floor(reach)));
    const v = this.opts.stripAdvance | 0;
    if (v > 0) return Math.min(v, cap);
    return cap;                                   // 默认 = min(R, floor(reach))（R=4→4）
  }

  /** 规划条带（stripSweep=true 时；否则清空）。 */
  _recomputeStrips() {
    this.strips = [];
    this.stripDone = new Set();
    this._stripBuildY = 0;
    this._stripAxis = null;
    if (!this.opts || !this.opts.stripSweep || !this.job) return;
    try {
      const arr = [];
      for (const t of this.job.targets.values()) arr.push(t);
      const explicitDir = Number(this.opts.stripStartDirection) || 0;
      const explicitCenter = this.opts.stripBandCenter;
      if (arr.length && (explicitDir === 1 || explicitDir === -1) && explicitCenter !== null && explicitCenter !== undefined) {
        // 2026-12-20：上层 strip_band 长条带切片显式指定单段中线与方向，保证相邻段首尾无缝 S 型直走
        const xs = arr.map((t) => Math.floor(t.x));
        const zs = arr.map((t) => Math.floor(t.z));
        const ycount = new Map();
        for (const t of arr) { const y = Math.floor(t.y); ycount.set(y, (ycount.get(y) || 0) + 1); }
        let buildY = 0, best = -1;
        for (const [y, c] of ycount) { if (c > best) { best = c; buildY = y; } }
        const bandAxis = (this.opts.stripBandAxis === 'x' || this.opts.stripBandAxis === 'z')
          ? this.opts.stripBandAxis
          : 'z';
        const walkAxis = bandAxis === 'x' ? 'z' : 'x';
        const bLo = bandAxis === 'x' ? Math.min(...xs) : Math.min(...zs);
        const bHi = bandAxis === 'x' ? Math.max(...xs) : Math.max(...zs);
        const wLo = walkAxis === 'x' ? Math.min(...xs) : Math.min(...zs);
        const wHi = walkAxis === 'x' ? Math.max(...xs) : Math.max(...zs);
        this.strips = [{
          index: 0, bandAxis, walkAxis,
          center: Math.round(Number(explicitCenter)),
          bandLo: bLo, bandHi: bHi, walkLo: wLo, walkHi: wHi,
          direction: explicitDir,
        }];
        this._stripBuildY = buildY;
        this._stripAxis = { bandAxis, walkAxis };
        return;
      }
      const res = computeStripBands(arr, this._stripRadius(), this.opts.bandStep, this.opts.stripBandAxis);
      this.strips = res.bands;
      this._stripBuildY = res.buildY;
      this._stripAxis = { bandAxis: res.bandAxis, walkAxis: res.walkAxis };
    } catch (e) {
      this.strips = [];
    }
  }

  _stripWorld(band, bandCoord, walkCoord, y) {
    return band.bandAxis === 'x'
      ? { x: bandCoord, y, z: walkCoord }
      : { x: walkCoord, y, z: bandCoord };
  }

  /** 本带内尚未放置的目标（用 _sectionIndex 按区块区间筛选，避免 O(总图) 全表扫描）。 */
  _stripTargetsInBand(band) {
    const out = [];
    const xLo = band.bandAxis === 'x' ? band.bandLo : band.walkLo;
    const xHi = band.bandAxis === 'x' ? band.bandHi : band.walkHi;
    const zLo = band.bandAxis === 'z' ? band.bandLo : band.walkLo;
    const zHi = band.bandAxis === 'z' ? band.bandHi : band.walkHi;
    const sx0 = xLo >> 4, sx1 = xHi >> 4;
    const sz0 = zLo >> 4, sz1 = zHi >> 4;
    for (const sy of this._activeSectionYs) {
      for (let sx = sx0; sx <= sx1; sx++) {
        for (let sz = sz0; sz <= sz1; sz++) {
          const set = this._sectionIndex.get(`${sx},${sy},${sz}`);
          if (!set || !set.size) continue;
          for (const key of set) {
            const t = this.remaining.get(key);
            if (!t) continue;
            const bc = band.bandAxis === 'x' ? Math.floor(t.x) : Math.floor(t.z);
            const wc = band.walkAxis === 'x' ? Math.floor(t.x) : Math.floor(t.z);
            if (bc >= band.bandLo && bc <= band.bandHi && wc >= band.walkLo && wc <= band.walkHi) out.push(t);
          }
        }
      }
    }
    return out;
  }

  /** 本带内剩余目标计数（零数组分配，供主扫掠循环快速判空）。 */
  _stripCountInBand(band) {
    let count = 0;
    const xLo = band.bandAxis === 'x' ? band.bandLo : band.walkLo;
    const xHi = band.bandAxis === 'x' ? band.bandHi : band.walkHi;
    const zLo = band.bandAxis === 'z' ? band.bandLo : band.walkLo;
    const zHi = band.bandAxis === 'z' ? band.bandHi : band.walkHi;
    const sx0 = xLo >> 4, sx1 = xHi >> 4;
    const sz0 = zLo >> 4, sz1 = zHi >> 4;
    for (const sy of this._activeSectionYs) {
      for (let sx = sx0; sx <= sx1; sx++) {
        for (let sz = sz0; sz <= sz1; sz++) {
          const set = this._sectionIndex.get(`${sx},${sy},${sz}`);
          if (!set || !set.size) continue;
          for (const key of set) {
            const t = this.remaining.get(key);
            if (!t) continue;
            const bc = band.bandAxis === 'x' ? Math.floor(t.x) : Math.floor(t.z);
            const wc = band.walkAxis === 'x' ? Math.floor(t.x) : Math.floor(t.z);
            if (bc >= band.bandLo && bc <= band.bandHi && wc >= band.walkLo && wc <= band.walkHi) count++;
          }
        }
      }
    }
    return count;
  }

  /** 查找当前交互范围内、未缺料、正处于短冷却中的剩余目标的最小等待 ms（无则返回 0）。 */
  _minLocalCooldownWaitMs(maxWaitMs = 450) {
    const pos = this.bot && this.bot.entity && this.bot.entity.position;
    if (!pos || !this._cooldowns.size) return 0;
    const now = Date.now();
    const r = this.opts.range || 4.5;
    let minWait = Infinity;
    for (const [key, until] of this._cooldowns) {
      const wait = until - now;
      if (wait <= 0 || wait > maxWaitMs) continue;
      const t = this.remaining.get(key);
      if (!t) continue;
      if (this._itemCooldowns.get(t.item) > now) continue;
      const dx = t.x + 0.5 - pos.x, dy = t.y + 0.5 - pos.y, dz = t.z + 0.5 - pos.z;
      if (dx * dx + dy * dy + dz * dz <= r * r) {
        if (wait < minWait) minWait = wait;
      }
    }
    return Number.isFinite(minWait) ? minWait : 0;
  }

  /**
   * 在当前位置把「水平半径 R 内所有未放置目标」批量放掉：
   * 直接复用 _tick（内含候选收集/材料分组/批量流水线/校验），连跑到候选清空为止。
   * 2026-12-20 优化：若原地刚有 1~2 格进入短冷却（≤450ms），先短暂等完原地补掉，
   * 避免立刻迈步走开导致带末漏块再折返补放。
   */
  async _stripPlaceWindow() {
    let total = 0, guard = 0, waitedCd = 0;
    while (!this._stopRequested && this.state === 'running' && guard++ < 400) {
      let n = 0;
      try { n = await this._tick(); } catch (e) { n = 0; }
      if (n <= 0) {
        if (waitedCd < 2 && this.missing.size === 0) {
          const waitMs = this._minLocalCooldownWaitMs(450);
          if (waitMs > 0) {
            waitedCd++;
            await sleep(waitMs + 15);
            continue;
          }
        }
        break;
      }
      total += n;
    }
    return total;
  }

  async _stripMoveTo(p, timeout) {
    if (!this.io || typeof this.io.moveTo !== 'function') return false;
    const mo = (this.opts.stripMoveMaxOffset == null) ? 1 : Math.max(0, Math.min(3, this.opts.stripMoveMaxOffset | 0));
    try {
      const r = await this.io.moveTo({
        x: p.x, y: p.y, z: p.z, max_offset: mo,
        timeout_ms: timeout || this.opts.stripMoveTimeoutMs || 10000,
      });
      return !!(r && r.success);
    } catch (e) { return false; }
  }

  /**
   * 扫掠单条带：站在带中线上，沿行走轴从头走到尾；每到一个位置批量放掉半径 R 内目标；
   * 到带末做漏块复核补放。direction=+1 沿行走轴正向、-1 反向（S 型折返）。
   */
  async _stripSweepBand(band) {
    const standY = this._stripBuildY + this._stripStandOffset();
    const dir = band.direction;
    const step = this._stripAdvanceStep();
    const startWalk = dir > 0 ? band.walkLo - 1 : band.walkHi + 1;
    // 摆到带中线起点（带外一格，避免起始即站在待放格上）；若起点不可达则尝试带内首个目标对应行走坐标
    let entered = await this._stripMoveTo(this._stripWorld(band, band.center, startWalk, standY), this.opts.stripMoveTimeoutMs);
    if (!entered) {
      const firstList = this._stripTargetsInBand(band);
      if (firstList.length) {
        const ft = firstList[0];
        const fw = band.walkAxis === 'x' ? Math.floor(ft.x) : Math.floor(ft.z);
        entered = await this._stripMoveTo(this._stripWorld(band, band.center, fw, standY), this.opts.stripMoveTimeoutMs);
      }
    }
    const posInit = this.bot && this.bot.entity && this.bot.entity.position;
    let curWalk = posInit
      ? (band.walkAxis === 'x' ? Math.round(posInit.x) : Math.round(posInit.z))
      : startWalk;
    if (!entered && posInit) {
      // 如果起跳移动失败但 bot 离起点很远，仍保留期望基准以便推进步测距
      const wDist = Math.abs(curWalk - startWalk);
      if (wDist > 64) curWalk = startWalk;
    }
    let stagnant = 0;
    let iter = 0;
    while (!this._stopRequested) {
      if (this.state === 'paused') { await sleep(100); continue; }
      if (this.state !== 'running') break;
      if (iter++ > 800) break;

      const placed = await this._stripPlaceWindow();
      const rem = this._stripCountInBand(band);
      if (rem === 0) break;

      const atEnd = dir > 0 ? (curWalk >= band.walkHi) : (curWalk <= band.walkLo);
      if (atEnd) { if (placed === 0) break; else continue; }   // 已到带末：还能放就继续放，否则收尾

      if (!this.io || typeof this.io.moveTo !== 'function') break; // 无移动原语：仅单窗口

      let nextWalk = curWalk + dir * step;
      if (dir > 0) nextWalk = Math.min(nextWalk, band.walkHi);
      else nextWalk = Math.max(nextWalk, band.walkLo);
      const wp = this._stripWorld(band, band.center, nextWalk, standY);
      const beforePos = this.bot && this.bot.entity && this.bot.entity.position;
      if (!beforePos) { await sleep(150); continue; }
      const before = { x: beforePos.x, z: beforePos.z };
      const ok = await this._stripMoveTo(wp, this.opts.stripMoveTimeoutMs);
      const after = this.bot && this.bot.entity && this.bot.entity.position;
      if (!after) { await sleep(150); continue; }
      curWalk = band.walkAxis === 'x' ? Math.round(after.x) : Math.round(after.z);
      const moved = Math.hypot(after.x - before.x, after.z - before.z);
      if (!ok && moved < 0.5) { if (stagnant++ >= 1) break; } else stagnant = 0;
    }
    // 带末漏块复核补放
    await this._stripBandLeakCheck(band, standY);
    if (!this.stripDone.has(band.index)) {
      this.stripDone.add(band.index);
      this.io.emit && this.io.emit('printer_band_complete', {
        jobId: this.jobId, band: band.index,
        bands_done: this.stripDone.size, bands_total: this.strips.length,
      });
    }
  }

  /** 带末漏块复核：按距当前位置从近到远排序，每次到位顺手清空半径内所有漏块（告别无序来回乱跑）。 */
  async _stripBandLeakCheck(band, standY) {
    let left = this._stripTargetsInBand(band);
    if (!left.length) return;
    await this._stripPlaceWindow();
    left = this._stripTargetsInBand(band);
    if (!left.length) return;
    const p0 = this.bot && this.bot.entity && this.bot.entity.position;
    if (p0) {
      const curW = band.walkAxis === 'x' ? p0.x : p0.z;
      const curB = band.bandAxis === 'x' ? p0.x : p0.z;
      left.sort((a, b) => {
        const aw = band.walkAxis === 'x' ? a.x : a.z;
        const bw = band.walkAxis === 'x' ? b.x : b.z;
        const dw = Math.abs(aw - curW) - Math.abs(bw - curW);
        if (Math.abs(dw) > 0.5) return dw;
        const ab = band.bandAxis === 'x' ? a.x : a.z;
        const bb = band.bandAxis === 'x' ? b.x : b.z;
        return Math.abs(ab - curB) - Math.abs(bb - curB);
      });
    }
    let moveBudget = Math.min(24, Math.max(12, left.length));
    for (const t of left) {
      if (this._stopRequested || this.state !== 'running') break;
      if (!this.remaining.has(t.key)) continue;
      const p = this.bot && this.bot.entity && this.bot.entity.position;
      if (!p) break;
      const dx = t.x + 0.5 - p.x, dy = t.y + 0.5 - p.y, dz = t.z + 0.5 - p.z;
      if (Math.sqrt(dx * dx + dy * dy + dz * dz) > (this.opts.range || 4.5)) {
        if (moveBudget-- <= 0) break;
        const wc = band.walkAxis === 'x' ? Math.floor(t.x) : Math.floor(t.z);
        const ok = await this._stripMoveTo(this._stripWorld(band, band.center, wc, standY), this.opts.stripMoveTimeoutMs);
        if (!ok) continue;
        await sleep(this.opts.stripSettleMs == null ? 30 : this.opts.stripSettleMs);
        // 到位后顺手扫清半径内所有漏块，避免相邻漏块多次往返
        await this._stripPlaceWindow();
        if (!this.remaining.has(t.key)) continue;
      }
      try { await this._placeOne({ target: t, dist: 0, item: t.item }); } catch (e) { /* ignore */ }
    }
  }

  /** 条带扫掠主循环：逐带扫掠，全部带扫完对残差做最近邻兜底补放。 */
  async _runStripLoop() {
    try {
      this._stallSig = this._progressSig();
      this._stallRefAt = Date.now();
      if (!this.strips || !this.strips.length) this._recomputeStrips();
      for (const band of this.strips) {
        if (this._stopRequested) break;
        while ((this.state === 'paused' || !this.bot || !this.bot.entity) && !this._stopRequested) {
          this._stallRefAt = Date.now();
          await sleep(100);
        }
        if (this.state !== 'running') break;
        await this._stripSweepBand(band);
        this._emitProgress(true);
      }
      // 残差补放：所有带扫完后仍剩的目标，用最近邻爬行兜底（有移动原语时）
      this._stallRefAt = Date.now();
      let guard = 0;
      while (!this._stopRequested && this.state === 'running' && this.remaining.size > 0 && guard++ < 1200) {
        const n = await this._tick();
        if (n > 0) { this._stallRefAt = Date.now(); continue; }
        if (!this.io || typeof this.io.moveTo !== 'function') break;
        const before = this.remaining.size;
        await this._advance();
        await sleep(this.opts.tickIntervalMs || 20);
        if (this.remaining.size === before) {
          if (Date.now() - this._stallRefAt >= (this.opts.stallTimeoutMs || 20000)) break;
        } else this._stallRefAt = Date.now();
      }
      if (this.remaining.size === 0) {
        this.state = 'completed';
        this._emitProgress(true);
        this.io.emit && this.io.emit('printer_completed', this.getStatus());
      } else if (!this._stopRequested && this.state === 'running') {
        this._handleStall();
      }
    } finally {
      this._loopRunning = false;
      this._loopPromise = null;
    }
  }

  // ────────────────────────────── 主循环 ──────────────────────────────

  async _runLoop() {
    try {
      // 初始化停滞检测基线
      this._stallSig = this._progressSig();
      this._stallRefAt = Date.now();
      while (!this._stopRequested) {
        if (this.state === 'paused' || !this.bot || !this.bot.entity) {
          this._stallRefAt = Date.now();
          await sleep(100);
          continue;
        }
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

    // 批量流水线：batchVerify 且有效批量>1 时，连发多块→批量校验；否则逐块串行校验（兼容/回滚）。
    const usePipeline = !!this.opts.batchVerify && this._effectiveBatchSize() > 1;
    let placed = 0;
    if (usePipeline) {
      placed = await this._tickPipelined(ordered);
    } else {
      const perTick = this._effectiveBlocksPerTick();
      for (const cand of ordered) {
        if (this.state !== 'running' || this._stopRequested) break;
        if (placed >= perTick) break;
        const ok = await this._placeOne(cand);
        if (ok) placed++;
        if (this.opts.placeIntervalMs > 0) await sleep(this.opts.placeIntervalMs);
      }
    }
    if (placed > 0) this._emitProgress(false);
    return placed;
  }

  /** safeMode 生效后的每 tick 有效放置上限（safeMode 关闭时 = blocksPerTick） */
  _effectiveBlocksPerTick() {
    const base = Math.max(1, (this.opts.blocksPerTick | 0) || 8);
    if (!this.opts.safeMode) return base;
    const cap = Math.max(1, (this.opts.safeModeMaxPerTick | 0) || base);
    return Math.min(base, cap);
  }

  /** safeMode 生效后的每批有效批量（safeMode 关闭时 = batchSize） */
  _effectiveBatchSize() {
    const base = Math.max(1, (this.opts.batchSize | 0) || 8);
    if (!this.opts.safeMode) return base;
    const cap = Math.max(1, (this.opts.safeModeMaxBatch | 0) || base);
    return Math.min(base, cap);
  }

  /**
   * safeMode 发包节流：保证相邻两次 placeBlock 至少间隔 ceil(1000/maxPerSec) ms。
   * safeMode 关闭时立即返回（高速档）。真实服防吞包/反作弊用，避免瞬间刷包被踢。
   */
  async _awaitPacketSlot() {
    if (!this.opts.safeMode) return;
    const maxPerSec = Math.max(1, (this.opts.safeModeMaxPacketsPerSec | 0) || 20);
    const interval = Math.ceil(1000 / maxPerSec);
    const now = Date.now();
    if (this._nextPacketAt && now < this._nextPacketAt) {
      await sleep(this._nextPacketAt - now);
    }
    const base = Math.max(Date.now(), this._nextPacketAt || 0);
    this._nextPacketAt = base + interval;
  }

  /**
   * 批量流水线 tick：对有序候选取一批（min(有效批量, 有效每tick上限)），
   * 逐块「准备+发送放置包」（不校验），随后对这批统一批量校验（读服务器真实状态）。
   * 未确认的块不计入 done（进入冷却/失败计数的既有路径）。
   */
  async _tickPipelined(ordered) {
    const perTick = this._effectiveBlocksPerTick();
    const batchMax = this._effectiveBatchSize();
    const cap = Math.min(batchMax, perTick);
    // 参考就绪感知（referenceAware）：只把「参考邻居已在客户端世界就绪或非依赖目标」的块纳入本批，
    // 其余（参考邻居是尚未放置的目标）留待后续 tick——保证「先下后上」分层推进、不误触垫块兜底。
    const chunk = [];
    for (const cand of ordered) {
      if (chunk.length >= cap) break;
      if (this.state !== 'running' || this._stopRequested) break;
      if (this.opts.referenceAware && !this._placementReady(cand.target)) continue;
      chunk.push(cand);
    }
    // 浮空相邻目标会互相依赖（六邻域全是 pending 目标）导致整批为空、最终停滞失败；
    // 若所有候选都被 referenceAware 拦住，强制放行第一个候选打破依赖环（由 placeInAir/垫块兜底）。
    if (chunk.length === 0 && ordered.length && this.state === 'running' && !this._stopRequested) {
      chunk.push(ordered[0]);
    }
    let placed = 0;
    const recs = [];
    // 高速档：本批先对区域中心 force look 一次（instant），使服务器收到合理朝向；随后本批非朝向类方块用
    // forceLook:'ignore' 发包（见 _beginPlace）。
    // 2026-12-20 优化：当 placeInAir=true 且整批都是简单整块时，blocks.js 直接忽略朝向，
    // 跳过无效的批前 lookAt + sleep(15)，消除每批白白卡顿。
    const skipLookForAirPlace = !!this.opts.placeInAir
      && chunk.length > 0
      && chunk.every((c) => this._isAirPlaceableSimpleBlock(c.target.block));
    if (!skipLookForAirPlace && this.opts.fastLook && chunk.length && this.bot && typeof this.bot.lookAt === 'function'
        && chunk.every((c) => !isStairBlock(c.target.block))) {
      try {
        let cx = 0, cy = 0, cz = 0;
        for (const c of chunk) { cx += c.target.x + 0.5; cy += c.target.y + 0.5; cz += c.target.z + 0.5; }
        await this.bot.lookAt(makeVec3(cx / chunk.length, cy / chunk.length, cz / chunk.length), true);
        // 让 force look 的旋转包先 flush 一帧再发包；fastLookSettleMs 默认 15ms（旧 40ms），减少批间空等
        const settleMs = this.opts.fastLookSettleMs == null ? 15 : Math.max(0, this.opts.fastLookSettleMs | 0);
        if (settleMs > 0) await sleep(settleMs);
      } catch (e) { /* ignore */ }
    }
    for (const cand of chunk) {
      if (this.state !== 'running' || this._stopRequested) break;
      const began = await this._beginPlace(cand);
      if (began.status === 'done') {
        placed++;
      } else if (began.status === 'sent') {
        if (!this.opts.verify) { this._markPlaced(cand.target.key); placed++; }
        else recs.push({ cand, target: cand.target });
      }
      if (this.opts.placeIntervalMs > 0) await sleep(this.opts.placeIntervalMs);
    }
    if (recs.length) {
      this._stats.batches++;
      if (recs.length > this._stats.maxBatch) this._stats.maxBatch = recs.length;
      placed += await this._batchVerify(recs);
    }
    return placed;
  }

  /**
   * 参考就绪判定（仅 referenceAware=true 用于批内延迟依赖块）：
   *   - trustDown 开启 → 信任服务器下方有参考，直接视为就绪（平坦地图画快路径）；
   *   - 6 邻域里已有「非空气/非液体」真实方块（客户端世界）→ 就绪（place_block 可找到参考）；
   *   - 否则若某邻居是「尚未放置的其它目标」→ 未就绪（依赖未落地，延后到后续 tick）；
   *   - 否则（四面皆空、无依赖）→ 就绪（交给既有垫块兜底，不无限延迟）。
   */
  _placementReady(t) {
    if (this.opts.trustDown) return true;
    const dirs = [[0, -1, 0], [0, 1, 0], [0, 0, -1], [0, 0, 1], [-1, 0, 0], [1, 0, 0]];
    let hasPending = false;
    for (const d of dirs) {
      const nx = t.x + d[0], ny = t.y + d[1], nz = t.z + d[2];
      const rb = this._readBlock(nx, ny, nz);
      if (!this._isAirLike(rb.name) && !this._isLiquid(rb.name)) return true;
      if (this.remaining.has(positionKey(nx, ny, nz))) hasPending = true;
    }
    if (hasPending) return false;
    return true;
  }

  /**
   * 批量校验：对一批刚发出的块统一轮询「mineflayer 本地缓存里的服务器真实方块」，
   * 直到全部匹配或 verifyTimeoutMs 超时；然后逐块调用 _finalizeVerify 落地。
   * 2026-12-20 优化：
   *   - 每确认 1 块立刻更新 lastConfirmAt；
   *   - 多块批中若已部分确认且超过 verifyEarlyExitMs（默认 180ms）无新确认，提前收口，
   *     避免 1 个丢包/慢同步格阻塞整批后续放置（未确认格进冷却，下次读到即懒对账完成不耗材）。
   * @returns {number} 本批确认通过（计入 done）的块数
   */
  async _batchVerify(recs) {
    if (!recs.length) return 0;
    const pollMs = Math.max(1, (this.opts.verifyPollMs == null ? 8 : this.opts.verifyPollMs) | 0);
    const timeoutMs = Math.max(pollMs, (this.opts.verifyTimeoutMs == null ? 300 : this.opts.verifyTimeoutMs) | 0);
    const earlyExitMs = Math.max(0, (this.opts.verifyEarlyExitMs == null ? 180 : this.opts.verifyEarlyExitMs) | 0);
    const pend = recs.map((r) => ({ cand: r.cand, target: r.target, ok: false, last: null }));
    let waited = 0;
    let confirmed = 0;
    let lastConfirmWaited = 0;
    // eslint-disable-next-line no-constant-condition
    while (true) {
      let all = true;
      for (const p of pend) {
        if (p.ok) continue;
        const rb = this._readBlock(p.target.x, p.target.y, p.target.z);
        p.last = rb;
        if (this._matches(p.target, rb)) {
          p.ok = true;
          confirmed++;
          lastConfirmWaited = waited;
        } else all = false;
      }
      if (all) break;
      if (waited >= timeoutMs) break;
      if (recs.length > 1 && timeoutMs > 200 && earlyExitMs > 0
          && confirmed > 0 && (waited - lastConfirmWaited) >= earlyExitMs) {
        break;
      }
      await sleep(pollMs);
      waited += pollMs;
    }
    this._stats.verifiedBatches++;
    let done = 0;
    for (const p of pend) {
      if (this._finalizeVerify(p.cand, { ok: p.ok, block: p.last })) done++;
    }
    return done;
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

    // 定期清理已过期的单格/材料冷却，防长跑数小时 Map 体积无界膨胀
    if ((++this._tickCount % 500) === 0) {
      for (const [ck, until] of this._cooldowns) { if (until <= now) this._cooldowns.delete(ck); }
      for (const [ik, until] of this._itemCooldowns) { if (until <= now) this._itemCooldowns.delete(ik); }
    }

    const out = [];
    for (let sx = minSX; sx <= maxSX; sx++) {
      for (let sy = minSY; sy <= maxSY; sy++) {
        for (let sz = minSZ; sz <= maxSZ; sz++) {
          const set = this._sectionIndex.get(`${sx},${sy},${sz}`);
          if (!set || set.size === 0) continue;
          let stale = null;
          for (const key of set) {
            const t = this.remaining.get(key);
            if (!t) { (stale || (stale = [])).push(key); continue; }
            // 跳过指定方块（对应 mod PRINT_SKIP）：命中即标记 skipped，不放置、不算失败
            if (this._isSkippedBlock(t.block)) { (stale || (stale = [])).push(key); this._markSkipped(key); continue; }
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
          if (stale) for (const k of stale) set.delete(k);
        }
      }
    }
    return out;
  }

  /**
   * 排序入口：bandScan=true 时先按 S 型扫描带分组（带间按 index，奇带 +Z、偶带 -Z），
   * 带内再走「材料分组 + 层内最近邻」（减少换手/走动）。bandScan=false 则等价旧行为。
   * 对应 SortedSchematicTargetQueue 的「稳定材料分组 + 移动窗口」思想。
   */
  _orderCandidates(candidates) {
    if (!this.opts || this.opts.bandScan === false || !this.bands || this.bands.length <= 1) {
      return this._orderWithinBatch(candidates, 1);
    }
    const buckets = new Map(); // bandIndex -> cand[]
    const leftover = [];
    for (const c of candidates) {
      const b = this._bandForX(c.target.x);
      if (!b) { leftover.push(c); continue; }
      let arr = buckets.get(b.index);
      if (!arr) { arr = []; buckets.set(b.index, arr); }
      arr.push(c);
    }
    const idxs = Array.from(buckets.keys()).sort((a, b) => a - b);
    const out = [];
    for (const idx of idxs) {
      const dir = (this.bands[idx] && this.bands[idx].direction) || 1;
      out.push(...this._orderWithinBatch(buckets.get(idx), dir));
    }
    out.push(...this._orderWithinBatch(leftover, 1));
    return out;
  }

  /**
   * 单带内排序（材料分组 = 减少换手；组内自下而上 + 层内沿带方向往返 = 减少走动）。
   * @param {number} direction +1 沿 Z 正向、-1 沿 Z 反向（S 型带往返方向）
   */
  _orderWithinBatch(candidates, direction = 1) {
    const groups = new Map(); // item -> cand[]
    for (const c of candidates) {
      let g = groups.get(c.item);
      if (!g) { g = []; groups.set(c.item, g); }
      g.push(c);
    }
    const heldNorm = normId(this.io && this.io.getHeldItemName ? this.io.getHeldItemName() : null);
    // 2026-12-20 优化：手持物品粘性优先（Sticky Held Item）——若当前手里拿着的颜色在候选里还有，
    // 先把它全放光再切下一种，大幅减少多色地图画跨窗口反复 equip / 切快捷栏导致的服务器卡顿。
    const orderedGroups = Array.from(groups.entries()).sort((a, b) => {
      if (heldNorm) {
        const ha = normId(a[0]) === heldNorm ? 1 : 0;
        const hb = normId(b[0]) === heldNorm ? 1 : 0;
        if (ha !== hb) return hb - ha;
      }
      return b[1].length - a[1].length;
    });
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
        // 沿带方向排布（奇带 +Z / 偶带 -Z），同向按 x；再由最近邻串联
        layer.sort((a, b) => ((a.target.z - b.target.z) * direction) || (a.target.x - b.target.x));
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
   * 放置前准备 + 发送放置包（不含校验）。返回状态对象：
   *   {status:'done'} —— 目标已是期望状态（已 _markPlaced）——本格即完成；
   *   {status:'skip'} —— 本格本 tick 未放上（缺料/无支撑/被占用/发包失败），已按既有路径设冷却/失败计数；
   *   {status:'sent'} —— 放置包已发出，等待真实服务器状态校验（由串行 _verifyDetail 或批量 _batchVerify 确认）。
   * 串行路径（_placeOne）与流水线（_tickPipelined）共用，保证校验语义完全一致。
   */
  async _beginPlace(cand) {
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
        return { status: 'skip' };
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
          return { status: 'skip' };
        }
      }
    }

    // 3) 放置前再确认一次（可能被其它 bot/玩家补上了）
    const cur = this._readBlock(t.x, t.y, t.z);
    if (this._matches(t, cur)) {
      this._markPlaced(key);
      return { status: 'done' };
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
      return { status: 'skip' };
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
          if (!mv || !mv.success) { this._setCooldown(key, this.opts.failCooldownMs); return { status: 'skip' }; }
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

    // 高速档：非朝向类方块（无 lookYaw 且非楼梯）跳过逐块 lookAt，改由批前列队 look（见 _tickPipelined）
    const ignoreLook = !!this.opts.fastLook && (plan.lookYaw === null || plan.lookYaw === undefined) && !isStairBlock(t.block);
    // 4.2) 轻松放置协议 V3（可选，默认 false）：把状态编码成 cursorX 偏移（Litemoretica V3 位打包）。
    //      只在开关开且该方块有可编码属性时启用；encode 返回 null → 自动回退原行为。
    let accurateV3 = null;
    if (this.opts.accuratePlacementV3) {
      try { accurateV3 = encodeAccuratePlacementV3(t.block, t.state); } catch (e) { accurateV3 = null; }
    }
    for (let pass = 0; pass < passes; pass++) {
      // 安全限速：真实服按每秒包数节流（safeMode 关闭时不生效，跑高速档）
      await this._awaitPacketSlot();
      const placeArgs = { x: t.x, y: t.y, z: t.z, face: plan.face, lookYaw: plan.lookYaw, lookPitch: plan.lookPitch, trust_down: !!this.opts.trustDown, force_look_ignore: ignoreLook, place_in_air: !!this.opts.placeInAir, ref_self: (plan.passes === 2 && pass > 0) };
      if (accurateV3 && accurateV3.eligible) {
        // V3 的 cursorX 是「相对方块坐标」的绝对偏移（2.5 + protocolValue），不是原版 0~1 的光标位置；
        // 上层 placeBlock 适配层把它写进 use_item_on 包的 cursorX 字段即可（不改原行为时默认不传）。
        placeArgs.cursorX = accurateV3.cursorX;
        placeArgs.cursorXOffset = accurateV3.cursorXOffset;
        placeArgs.protocolValue = accurateV3.protocolValue;
        placeArgs.accuratePlacementV3 = true;
      }
      const res = this.io.placeBlock
        ? await this.io.placeBlock(placeArgs)
        : { success: false, error: 'no placeBlock' };
      this._stats.packetsSent++;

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
        return { status: 'skip' };
      }

      // 多次放置（double-slab）：第一遍后等目标格出现同名底砖，再放第二遍合并
      if (pass < passes - 1) {
        const ok = await this._waitBlockName(t, t.block, this.opts.verifyTimeoutMs || 300);
        if (!ok) break; // 第一遍没出现底砖，交给最终校验兜底
      }
    }

    return { status: 'sent' };
  }

  /**
   * 校验结果落地（串行/批量共用）：匹配 → 计入完成；不匹配 → 区分「名称不符/状态不符」分别冷却/计数，
   * 状态不符累计到 stateMismatchMax 判永久失败（防死循环）。绝不把未确认的块计入 done。
   * @returns {boolean} 是否计入完成
   */
  _finalizeVerify(cand, v) {
    const t = cand.target;
    const key = t.key;
    if (!v || !v.ok) {
      const block = v && v.block;
      const nameMatches = block && normId(block.name) === normId(t.block);
      if (nameMatches) {
        // 方块名对了但状态不符（如朝向/半砖上下错）——累计到上限判永久失败，防死循环
        const mc = (this._stateMismatch.get(key) || 0) + 1;
        this._stateMismatch.set(key, mc);
        if (mc >= (this.opts.stateMismatchMax || 4)) {
          this.failed.set(key, `state_mismatch(${JSON.stringify(t.state || {})})`);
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
    this._markPlaced(key);
    return true;
  }

  /**
   * 单格串行放置（batchVerify=false 或有效批量<=1 时使用）：发一块→立即校验（等价旧行为）。
   * 返回 true 表示本 tick 计为一次有效放置（已完成）。
   */
  async _placeOne(cand) {
    const began = await this._beginPlace(cand);
    if (began.status === 'done') return true;
    if (began.status === 'skip') return false;
    if (!this.opts.verify) { this._markPlaced(cand.target.key); return true; }
    const v = await this._verifyDetail(cand.target);
    return this._finalizeVerify(cand, v);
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
    const pos = this.bot && this.bot.entity && this.bot.entity.position;
    if (!pos) return;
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
      // 2026-12-13 修复（审查项5）：启动对账命中的格子本就「已符合」，不进入增量落库队列，
      // 否则续建时会把上一轮 verified=True 的行回写成 verified=False（verified_blocks 统计回退）。
      if (this._matches(t, rb)) this._markPlaced(key, false);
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
        blk = this.bot.blockAt(makeVec3(x, y, z));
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

  /** 简单整块可否走 placeInAir 路径（与 handlers/blocks.js 对齐，用于跳过无效批前 lookAt）。 */
  _isAirPlaceableSimpleBlock(name) {
    if (!name) return false;
    const n = normId(name);
    if (isFallingBlockName(n)) return false;
    const AIR_PLACE_EXCLUDE = /stairs|_slab|_wall$|fence|_door|_trapdoor|_pane$|_plate$|_carpet|_bed$|piston|observer|_torch|_sign$|banner|_button$|lever|_rail|_snow$|_layer$|_candle|_anvil|_grindstone|_hopper|_furnace|_chest$|_barrel|_dispenser|_dropper|_brewing|_beacon|_conduit|_campfire|_lectern|_composter|_stonecutter|_smithing|_loom|_cartography|_bell$|_cauldron|_jukebox|_note_block|_tnt$|_spawner|_head$|_skull$/i;
    return !AIR_PLACE_EXCLUDE.test(n);
  }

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
    const sy = t.y >> 4;
    this._activeSectionYs.add(sy);
    const sk = `${t.x >> 4},${sy},${t.z >> 4}`;
    let set = this._sectionIndex.get(sk);
    if (!set) { set = new Set(); this._sectionIndex.set(sk, set); }
    set.add(t.key);
  }

  _indexRemove(t) {
    const sk = this._sectionKey(t.x, t.y, t.z);
    const set = this._sectionIndex.get(sk);
    if (set) set.delete(t.key);
  }

  _markPlaced(key, record = true) {
    if (!this.remaining.has(key)) return;
    const t = this.remaining.get(key);
    this.remaining.delete(key);
    this._indexRemove(t);
    this._failCount.delete(key);
    this._cooldowns.delete(key);
    this._stateMismatch.delete(key);
    this.doneCount++;
    if (record && this._placedQueue.length < 100000) {
      this._placedQueue.push({ x: t.x, y: t.y, z: t.z, block: t.block });
    }
    this._noteBandKey(key);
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
    this._noteBandKey(key);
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
      const pos = (this.bot && this.bot.entity && this.bot.entity.position) || null;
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
        // 需求 1.8：printer_progress 增加当前带/位置/动作（additive）
        current_band: pos ? this._currentBand() : null,
        position: pos ? { x: pos.x, y: pos.y, z: pos.z } : null,
        action: this._actionLabel(),
        bands_done: this.bandDone.size,
        bands_total: this.bands.length,
      });
    }
  }
}

module.exports = { PrinterEngine, DEFAULT_OPTIONS, sleep, planBands, computeBandCenters, computeStripBands };
