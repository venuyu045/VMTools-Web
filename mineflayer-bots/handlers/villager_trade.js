'use strict';
const { AsyncLocalStorage } = require('async_hooks');
/**
 * villager_trade.js — 村民自动交易（买青金石）的 WS 方法适配层
 *
 * 场景：bot 坐在矿车里、轨道自动前进，经过牧师（Cleric）村民时，在 <1 秒的
 * 交互窗口内打开交易窗 → 筛出「青金石」交易 → 尽可能多买 → 关窗继续前进。
 *
 * 方法（供 Python 插件 plugins/builtin/villager_trade.py 调用）：
 *   villager_trade_scan({ radius })          → { found, villager:{id,distance,position}|null }
 *   villager_mount_nearest_minecart({ radius }) → { ok, vehicle_id?, reason? }
 *   villager_trade_burst({ targets?, max_price?, count_cap?, dry_run?, radius?, auto_drop? })
 *        → { ok, reason, trade_index, price, bought, emerald_before, emerald_after,
 *            uses_before, uses_after, dropped, drop_error? }
 *   villager_trade_state()                   → { last_result, total_bought, total_dropped }
 *
 * 设计要点：
 *   - 所有异常都 catch 成 { ok:false, reason:'EXCEPTION', error }，不向上抛（插件循环不能崩）。
 *   - 全程 Promise.race 超时：openVillager 默认 2500ms、trade 默认 1000ms（可参数覆盖；
 *     1000 来自 Phase0 实测：矿车窗口只活 ~500–550ms，trade 全量会挂住，故 race = 800–1200ms）；
 *     超时后必须吞掉底层 promise 的 rejection（避免 unhandledRejection）。
 *   - finally 一定尝试关窗（服务端可能已经先关了）。
 *   - 交易对象字段做兼容读取（mineflayer 映射后的 Item 对象 / 26.3 原始 packet 的
 *     { itemId, itemCount } 形态都能读），筛选与算术全在纯函数里，便于单测。
 *   - lastVillagerId 去重：同村民在 radius+1 内不重复开窗（离开后才允许再开）。
 *
 * 方案：vmtools-next/docs/dev/村民自动交易-方案-2026-12-15.md §4.2 / §4.4 / §4.5
 */

// ── 默认参数 ──
const DEFAULT_RADIUS = 3.0;
const DEFAULT_OPEN_TIMEOUT_MS = 2500;
const DEFAULT_BURST_TIMEOUT_MS = 1000;
const DEFAULT_MOUNT_TIMEOUT_MS = 1000;
const DEFAULT_TARGET_NAME = 'lapis_lazuli';

// ── 纯函数（导出到 _internals 供单测直接验证）──

/** 统一物品名：去 `minecraft:` 前缀、小写、trim。 */
function normItemName(name) {
  let s = String(name == null ? '' : name).trim().toLowerCase();
  if (s.startsWith('minecraft:')) s = s.slice('minecraft:'.length);
  return s;
}

/** 数字化（有限数字才算数）。 */
function toNum(v, dflt) {
  const n = Number(v);
  return Number.isFinite(n) ? n : dflt;
}

/** 正数化（<=0 / 非数字 → 默认值）。 */
function toPositive(v, dflt) {
  const n = Number(v);
  return Number.isFinite(n) && n > 0 ? n : dflt;
}

/** 把 target 配置规整为 [{name, max_price}]。
 *  兼容 §4.3 的 [{"item":"minecraft:lapis_lazuli","max_price":null}] 与纯字符串数组。 */
function normalizeTargetSpecs(targets) {
  const raw = Array.isArray(targets) ? targets : (targets == null ? [] : [targets]);
  const specs = [];
  for (const r of raw) {
    if (r == null) continue;
    if (typeof r === 'string') {
      const name = normItemName(r);
      if (name) specs.push({ name, max_price: null });
    } else if (typeof r === 'object') {
      const name = normItemName(r.item != null ? r.item : (r.name != null ? r.name : r.id));
      if (!name) continue;
      let mp = null;
      if (r.max_price !== undefined && r.max_price !== null && r.max_price !== '') {
        const n = Number(r.max_price);
        if (Number.isFinite(n)) mp = n;
      }
      specs.push({ name, max_price: mp });
    }
  }
  if (!specs.length) specs.push({ name: DEFAULT_TARGET_NAME, max_price: null });
  return specs;
}

/** 从 registry 用数字 id 取物品名（26.3 原始 packet 的 itemId 形态）。 */
function idToItemName(id, bot) {
  if (id === undefined || id === null) return '';
  const reg = bot && bot.registry;
  const items = reg && reg.items;
  if (!items) return '';
  const it = items[id];
  return it && it.name ? normItemName(it.name) : '';
}

/** 取物品名：支持字符串 / Item 对象(.name) / 原始 packet 的 { itemId } / 数字 id。 */
function itemNameOf(item, bot) {
  if (item === undefined || item === null) return '';
  if (typeof item === 'string') return normItemName(item);
  if (typeof item === 'number') return idToItemName(item, bot);
  if (item.name) return normItemName(item.name);
  const id = item.itemId !== undefined ? item.itemId : (item.type !== undefined ? item.type : item.id);
  return idToItemName(id, bot);
}

/** 取物品数量：mineflayer Item 用 .count；26.3 packet 用 .itemCount。 */
function itemCountOf(item) {
  if (item === undefined || item === null) return 0;
  if (typeof item === 'number') return Number.isFinite(item) ? item : 0;
  const raw = item.count !== undefined ? item.count : (item.itemCount !== undefined ? item.itemCount : 0);
  const n = Number(raw);
  return Number.isFinite(n) ? n : 0;
}

/** 读一个 trade 的统一描述（兼容 mineflayer 映射后对象与 26.3 原始字段）。 */
function describeTrade(trade, bot) {
  const t = trade || {};
  const input1 = t.inputItem1 || (Array.isArray(t.inputs) ? t.inputs[0] : null) || null;
  const output = t.outputItem || (Array.isArray(t.outputs) ? t.outputs[0] : null) || null;
  const outputName = itemNameOf(output, bot);
  const count = itemCountOf(input1);
  // 兜底价（L-4）：同 mineflayer gotTrades 的 realPrice 公式
  //   min(max(count + specialPrice + floor(count*demand*priceMultiplier), 1), stackSize)
  //   缺失字段按 0；stackSize 无则 64。
  const specialPrice = toNum(t.specialPrice, 0);
  const demand = toNum(t.demand, 0);
  const priceMultiplier = toNum(t.priceMultiplier, 0);
  const stackSizeRaw = toNum(input1 && input1.stackSize, 64);
  const stackSize = stackSizeRaw > 0 ? stackSizeRaw : 64;
  const demandDiff = Math.max(0, Math.floor(count * demand * priceMultiplier));
  const fallbackPrice = Math.min(Math.max(count + specialPrice + demandDiff, 1), stackSize);
  const rp = Number(t.realPrice);
  const price = Number.isFinite(rp) && rp > 0 ? rp : fallbackPrice;
  const maxUses = toNum(t.maximumNbTradeUses, 0);
  const uses = toNum(t.nbTradeUses, 0);
  const disabled = !!(t.tradeDisabled === true || t.tradeDisabled === 1 || t.disabled === true);
  // L-8：双输入 trade（inputItem2）也要暴露给 planBuyCount 做库存 clamp。
  const input2 = t.inputItem2 || (Array.isArray(t.inputs) ? t.inputs[1] : null) || null;
  const input2Name = itemNameOf(input2, bot);
  const input2Count = itemCountOf(input2);
  const hasItem2 = input2Count > 0 || t.hasItem2 === true;
  return {
    outputName,
    price,
    maxUses,
    uses,
    disabled,
    remaining: Math.max(0, maxUses - uses),
    hasItem2,
    input2Name,
    input2Count,
  };
}

/**
 * 从 trade 列表里选一条最优的「目标物品」交易。
 * 返回 { ok:true, index, trade, price, remaining } 或 { ok:false, reason, trade_index?, price? }。
 *   - 筛 outputItem 名 ∈ targets 且 !tradeDisabled 且 maximumNbTradeUses > nbTradeUses；
 *   - 没匹配物品名 → NO_LAPIS_TRADE；有匹配但都卖完/禁用 → SOLD_OUT；
 *   - 多条可用 → 取 realPrice 最小（同价取 index 小）；
 *   - price > max_price（per-item max_price 优先，其次顶层 max_price）→ PRICE_TOO_HIGH。
 */
function pickBestTrade(trades, specs, opts = {}) {
  const list = Array.isArray(trades) ? trades : [];
  const bot = opts.bot || null;
  const topMaxPrice = (opts.maxPrice === undefined || opts.maxPrice === null || opts.maxPrice === '')
    ? null : Number(opts.maxPrice);

  const matches = [];
  for (let i = 0; i < list.length; i++) {
    const tr = list[i];
    if (!tr) continue;
    const info = describeTrade(tr, bot);
    const spec = specs.find((s) => s.name === info.outputName);
    if (!spec) continue;
    matches.push({ index: i, trade: tr, info, spec });
  }
  if (!matches.length) return { ok: false, reason: 'NO_LAPIS_TRADE' };

  const avail = matches.filter((m) => !m.info.disabled && m.info.remaining > 0);
  if (!avail.length) return { ok: false, reason: 'SOLD_OUT' };

  avail.sort((a, b) => (a.info.price - b.info.price) || (a.index - b.index));
  const best = avail[0];
  const limit = (best.spec && best.spec.max_price != null) ? Number(best.spec.max_price) : topMaxPrice;
  if (limit != null && Number.isFinite(limit) && best.info.price > limit) {
    return { ok: false, reason: 'PRICE_TOO_HIGH', trade_index: best.index, price: best.info.price };
  }
  return { ok: true, index: best.index, trade: best.trade, price: best.info.price, remaining: best.info.remaining, info: best.info };
}

/**
 * 计算本次最多能买多少次：
 *   n = min(maximumNbTradeUses - nbTradeUses, floor(emeraldCount / price), count_cap)
 * 双输入 trade（L-8）：hasItem2=true 时再加一条 clamp：
 *   n = min(n, floor(input2Count / input2PerTrade))（单输入/不传与旧行为完全一致）。
 */
function planBuyCount({ remaining, price, emeraldCount, countCap, hasItem2, input2Count, input2PerTrade } = {}) {
  const p = Number(price);
  const em = Number(emeraldCount) || 0;
  const rem = Math.max(0, Number(remaining) || 0);
  const affordable = p > 0 ? Math.floor(em / p) : 0;
  let n = Math.min(rem, affordable);
  if (countCap !== undefined && countCap !== null) {
    const cap = Math.floor(Number(countCap));
    if (Number.isFinite(cap)) n = Math.min(n, Math.max(0, cap));
  }
  if (hasItem2) {
    const per = Number(input2PerTrade) || 0;
    const have = Number(input2Count) || 0;
    n = per > 0 ? Math.min(n, Math.floor(have / per)) : 0;
  }
  if (!Number.isFinite(n) || n < 0) return 0;
  return Math.floor(n);
}

/**
 * 交叉核对「实际买到多少」：
 *   - usesDelta  = 本地 nbTradeUses 增量（mineflayer 本地自增，超时时可能虚高）
 *   - byEmerald  = floor((emeraldBefore - emeraldAfter) / price)
 *   - byOutput   = 背包里目标物品（青金石）的增量（最可信）
 * 有背包实读（byEmerald + byOutput）时以背包为准——2026-12-18 实测：windowClose 后
 * mineflayer 把 trade_list 监听摘掉，本地 nbTradeUses 会停更（比实际少 1），不能再拿它
 * 做 min 的上界；只有拿不到背包读数时才退回 min(usesDelta, byEmerald)。
 */
function computeBought(parts = {}) {
  const n = (v) => (Number.isFinite(Number(v)) ? Number(v) : 0);
  const usesDelta = Math.max(0, n(parts.usesAfter) - n(parts.usesBefore));
  const emeraldDelta = Math.max(0, n(parts.emeraldBefore) - n(parts.emeraldAfter));
  const price = n(parts.price);
  const byEmerald = price > 0 ? Math.floor(emeraldDelta / price) : 0;
  const hasOutput = parts.outputBefore !== undefined && parts.outputBefore !== null
    && parts.outputAfter !== undefined && parts.outputAfter !== null;
  if (hasOutput) {
    const byOutput = Math.max(0, n(parts.outputAfter) - n(parts.outputBefore));
    return Math.max(0, Math.floor(Math.min(byEmerald, byOutput)));
  }
  return Math.max(0, Math.floor(Math.min(usesDelta, byEmerald)));
}

/** 把交易异常归类成 §4.4 的 reason（识别不了就 TRADE_FAILED）。 */
function classifyTradeError(err) {
  const msg = String((err && err.message) || err || '').toLowerCase();
  if (msg.includes('not enough item 1')) return 'EMERALD_SHORT';
  if (msg.includes('not enough item 2')) return 'MISSING_INPUT2';
  if (msg.includes('trade blocked')) return 'SOLD_OUT';
  if (msg.includes('full')) return 'INVENTORY_FULL';
  if (msg.includes('window') || msg.includes('close')) return 'WINDOW_CLOSED_EARLY';
  return 'TRADE_FAILED';
}

/** Promise.race 超时包装：永不出错，返回 { timedOut } / { value } / { error }。
 *  底层 promise 的 rejection 一定被吞掉（超时后它再 reject 也不会 unhandledRejection）。 */
function withTimeout(promise, ms) {
  let timer = null;
  const guarded = Promise.resolve(promise).then(
    (value) => ({ timedOut: false, value }),
    (error) => ({ timedOut: false, error }),
  );
  const timeout = new Promise((resolve) => {
    timer = setTimeout(() => resolve({ timedOut: true }), Math.max(1, Number(ms) || 1));
  });
  return Promise.race([guarded, timeout]).then((out) => {
    if (timer) { clearTimeout(timer); timer = null; }
    return out;
  });
}

function sleep(ms) {
  return new Promise((resolve) => {
    setTimeout(resolve, Math.max(0, Number(ms) || 0));
  });
}

function errStr(e) {
  return String((e && e.message) || e || 'unknown');
}

function posDist(a, b) {
  if (!a || !b) return Infinity;
  if (typeof a.distanceTo === 'function') {
    try { return a.distanceTo(b); } catch (e) { /* fallthrough */ }
  }
  const ax = Number(a.x), ay = Number(a.y), az = Number(a.z);
  const bx = Number(b.x), by = Number(b.y), bz = Number(b.z);
  if (![ax, ay, az, bx, by, bz].every(Number.isFinite)) return Infinity;
  return Math.sqrt((ax - bx) ** 2 + (ay - by) ** 2 + (az - bz) ** 2);
}

// ── handler 工厂 ──

/**
 * @param {import('mineflayer').Bot} bot
 * @param {object} deps  { broadcast, createEvent }
 */
function createVillagerTradeHandlers(bot, deps = {}) {
  const { broadcast, createEvent } = deps || {};

  // ── 中-1：超时后底层 trade 异步循环的「中止守卫」 ──
  // withTimeout 只是 Promise.race，不会取消 villager.trade() 的 async 循环。
  // 超时/windowClose 后 handler 会 closeWindows() → bot.currentWindow=null → mineflayer 的
  // putAway/clickWindow 用 `bot.currentWindow || bot.inventory` 退化成往玩家背包发 window_click。
  // 用 AsyncLocalStorage 只给「本次 trade 的异步链」挂 abort 状态：getStore() 为空（其它业务/
  // 其它 handler）时原样放行；aborted 或 bot.currentWindow !== 本次 villager 时返回 rejected
  // promise → 底层循环在下一个 await 抛错退出（rejection 由 withTimeout 的 guarded promise 吞掉）。
  const tradeGuardAls = new AsyncLocalStorage();
  for (const name of ['putAway', 'clickWindow', 'transfer']) {
    try {
      const orig = bot && bot[name];
      if (typeof orig !== 'function') continue;
      bot[name] = function (...args) {
        const st = tradeGuardAls.getStore();
        if (st && (st.aborted || bot.currentWindow !== st.villager)) {
          return Promise.reject(new Error('TRADE_ABORTED'));
        }
        return orig.apply(bot, args);
      };
    } catch (e) { /* ignore */ }
  }

  // ── QA Q-1 加固：abort 时若底层 trade 已进入在途的 `await bot.transfer(...)` / putAway 内部，
  //    它用的是 mineflayer inventory.js 的闭包局部 clickWindow（不经过 bot.clickWindow 上层 wrapper）
  //    → 仍可能向 bot.currentWindow||bot.inventory 发 window_click。再包一层 bot._client.write：
  //    仅当本 AsyncLocalStorage 上下文存在且 st.aborted 时，拦 window_click / transaction 两种写包；
  //    其它时间/其它上下文原样放行。只 install 一次（_client 不存在时安全跳过）。
  try {
    const client = bot && bot._client;
    if (client && typeof client.write === 'function' && !client.write.__vtTradeGuardWrapped) {
      const origWrite = client.write;
      const guardedWrite = function (...args) {
        const st = tradeGuardAls.getStore();
        if (st && st.aborted && (args[0] === 'window_click' || args[0] === 'transaction')) return;
        return origWrite.apply(this, args);
      };
      guardedWrite.__vtTradeGuardWrapped = true;
      client.write = guardedWrite;
    }
  } catch (e) { /* ignore */ }

  // ── 状态 ──
  let lastResult = null;       // §4.5 最近一次结果
  let totalBought = 0;         // 累计买到（青金石）数量
  let totalDropped = 0;        // 累计丢出（青金石）数量（auto_drop）
  let lastVillagerId = null;   // 去重：上一个尝试过的村民 id
  let lastVillagerPos = null;  // 去重：上一个尝试过的村民位置
  let burstInFlight = false;   // 防重入（同一时刻只跑一个 burst）
  let openTimeoutPending = false; // L-12：上次 OPEN_TIMEOUT 可能有迟到 merchant 窗残留

  // ── entityMoved 近距缓存（Phase0 §6.5 / QA M-3）──
  // 矿车位置包一步 2–5 格大跳，20ms sleep 轮询容易擦边；entityMoved 事件同步触发，
  // 当 villager 距离 ≤3.0 时先记下「最近目击」，scan 正常 find 不到时用它兜底（~200ms TTL；N-1 从 600 缩）。
  const RECENT_SIGHTING_TTL_MS = 200;
  const ENTITY_MOVED_NEAR_RADIUS = 3.0;
  let recentSighting = null;   // { id, at, entity }  由 entityMoved 写入
  let scanSighting = null;     // scan 消费 recentSighting 后留给紧随其后的 burst
  let entityMovedHandler = null;

  function emit(event, data) {
    try {
      if (typeof broadcast === 'function' && typeof createEvent === 'function') {
        broadcast(createEvent(event, data || {}));
      }
    } catch (e) { /* 广播失败不影响交易 */ }
  }

  function emptyResult(reason, extra) {
    return Object.assign({
      ok: false,
      reason,
      trade_index: null,
      price: null,
      bought: 0,
      emerald_before: null,
      emerald_after: null,
      uses_before: null,
      uses_after: null,
      dropped: 0,
    }, extra || {});
  }

  /** 记录 + 广播一次 burst 的结果。
   *  QA L-9：DEDUP_SKIP / WINDOW_BUSY / NO_VILLAGER 不是「真的尝试」→ 不覆盖 last_result（也不广播）。 */
  function record(result) {
    const reason = result.reason || null;
    if (reason === 'DEDUP_SKIP' || reason === 'WINDOW_BUSY' || reason === 'NO_VILLAGER') {
      return result;
    }
    const row = {
      ts: Date.now(),
      villager_id: result.villager_id !== undefined ? result.villager_id : null,
      trade_index: result.trade_index !== undefined ? result.trade_index : null,
      price: result.price !== undefined ? result.price : null,
      bought: result.bought !== undefined ? result.bought : 0,
      dropped: result.dropped !== undefined ? result.dropped : 0,
      emerald_before: result.emerald_before !== undefined ? result.emerald_before : null,
      emerald_after: result.emerald_after !== undefined ? result.emerald_after : null,
      uses_before: result.uses_before !== undefined ? result.uses_before : null,
      uses_after: result.uses_after !== undefined ? result.uses_after : null,
      reason: reason,
    };
    if (result.drop_error !== undefined && result.drop_error !== null) row.drop_error = result.drop_error;
    lastResult = row;
    if (row.bought > 0) totalBought += row.bought;
    if (row.dropped > 0) totalDropped += row.dropped;
    emit('villager_trade_result', row);
    return result;
  }

  // ── 实体/背包工具 ──

  function entityTypeId(name) {
    const eb = bot && bot.registry && bot.registry.entitiesByName;
    const ent = eb && eb[name];
    return ent && ent.id !== undefined ? ent.id : null;
  }

  /** 26.3 的 minecraft-data entities.json 沿用 26.1（没更新）→ 实体 id 对不上（Phase0 实测）：
   *   villager: registry entitiesByName.villager.id=139，但服务端 spawn_entity.type=143；
   *   minecart: registry entitiesByName.minecart.id=85，但服务端实际=86。
   *   只在 registry 版本为 26.3 时启用这组实测别名。 */
  function entityTypeAliases(name) {
    let ver = '';
    try { ver = bot && bot.registry && bot.registry.version && bot.registry.version.minecraftVersion; } catch (e) { /* ignore */ }
    if (!ver && bot) ver = bot.version;
    if (String(ver) !== '26.3') return [];
    if (name === 'villager') return [143];
    if (name === 'minecart') return [86];
    return [];
  }

  /** 26.3 的 villager 实体 name 也是错的（143 被映射成 wind_charge），只能靠 metadata 兜底识别。 */
  function looksLikeVillagerByMetadata(e) {
    try {
      const md = e && e.metadata;
      if (!md || typeof md !== 'object') return false;
      // mineflayer 的 e.metadata 是普通对象（数字键变字符串，如 md[19]），不是数组
      const vals = Array.isArray(md) ? md : Object.values(md);
      for (const m of vals) {
        if (m && typeof m === 'object' && (m.villagerProfession !== undefined || m.villagerType !== undefined)) return true;
      }
    } catch (err) { /* ignore */ }
    return false;
  }

  function isEntityType(e, name) {
    if (!e) return false;
    const aliases = entityTypeAliases(name);
    if (aliases.length > 0) {
      // 26.3：minecraft-data 的旧 id 是错的（139=trident、85=marker，会把三叉戟/marker 误判）→
      // 跳过旧 id 分支，只认实测 alias（143/86）+ metadata 兜底（L-1）。
      if (aliases.includes(e.entityType)) return true;
      if (name === 'villager' && looksLikeVillagerByMetadata(e)) return true;
      return false;
    }
    const id = entityTypeId(name);
    if (id !== null && e.entityType === id) return true;
    if (name === 'villager' && looksLikeVillagerByMetadata(e)) return true;
    return e.name === name || e.entityType === name;
  }

  // ── entityMoved 近距缓存 helper（QA M-3）──
  function onEntityMoved(entity) {
    try {
      if (!entity || !entity.position) return;
      if (entity === bot.entity) return;
      if (!isEntityType(entity, 'villager')) return;
      const myPos = currentPosition();
      if (!myPos) return;
      if (posDist(myPos, entity.position) <= ENTITY_MOVED_NEAR_RADIUS) {
        recentSighting = { id: entity.id, at: Date.now(), entity };
      }
    } catch (e) { /* ignore */ }
  }

  /** 校验 sighting 是否仍有效：TTL 内 + 实体还在 + **当前距离 ≤ radius**（N-1：不做这个就会 8.8m 外假 burst）。 */
  function normalizeSighting(s, radius) {
    if (!s) return null;
    if (Date.now() - s.at > RECENT_SIGHTING_TTL_MS) return null;
    const ent = (bot && bot.entities && bot.entities[s.id]) || null;
    if (!ent || !ent.position) return null;
    const myPos = currentPosition();
    if (!myPos) return null;
    const d = posDist(myPos, ent.position);
    if (d > radius) return null;
    return {
      entity: ent,
      id: (ent.id !== undefined && ent.id !== null) ? ent.id : s.id,
      distance: d,
      position: ent.position,
    };
  }

  /** 清掉 entityMoved 近距缓存（成功/尝试过 burst 后调用，N-1）。 */
  function clearSightings() {
    recentSighting = null;
    scanSighting = null;
  }

  /** scan 正常 find 不到时的兜底：消费 recentSighting（→ scanSighting 留给紧随的 burst）。 */
  function takeSightingForScan(radius) {
    const hit = normalizeSighting(recentSighting, radius);
    recentSighting = null;
    if (!hit) return null;
    scanSighting = { id: hit.id, at: Date.now(), entity: hit.entity };
    return hit;
  }

  /** burst 正常 find 不到时的兜底：recentSighting 或 scan 刚消费的 scanSighting。 */
  function takeSightingForBurst(radius) {
    let hit = normalizeSighting(recentSighting, radius);
    if (!hit) hit = normalizeSighting(scanSighting, radius);
    recentSighting = null;
    scanSighting = null;
    return hit;
  }

  try {
    if (bot && typeof bot.on === 'function') {
      entityMovedHandler = (entity) => onEntityMoved(entity);
      bot.on('entityMoved', entityMovedHandler);
    }
  } catch (e) { /* mock bot 可能没有 on(): 忽略 */ }

  /**
   * Phase0 实测：骑矿车时 mineflayer 的 physics tick 可能不跑 → bot.openVillager 里
   * activateEntity 的 `await bot.lookAt(..., false)` 会永远等不到 tick 而 HANG。
   * 先用 force=true 的 lookAt（只设 yaw/pitch，不等 tick）把朝向精确对准；
   * 随后 activateEntity 里那次 lookAt 算出的 yaw/pitch 无变化 → bot.look 直接 return（不 await）。
   * 注意：这里只调用、不能 await。
   */
  function preAimVillager(v) {
    try {
      if (!v || !v.position || typeof bot.lookAt !== 'function') return;
      let point = { x: v.position.x, y: v.position.y + 1, z: v.position.z };
      try { if (typeof v.position.offset === 'function') point = v.position.offset(0, 1, 0); } catch (e) { /* ignore */ }
      const p = bot.lookAt(point, true);
      if (p && typeof p.catch === 'function') p.catch(() => {});
    } catch (e) { /* ignore */ }
  }

  /** 26.3 下临时把 e.entityType 改成 registry id 过 bot.openVillager 的 assert；返回 restore 函数。 */
  function pinVillagerEntityType(v) {
    try {
      const id = entityTypeId('villager');
      if (id !== null && v.entityType !== id) {
        const old = v.entityType;
        v.entityType = id;
        return () => { try { v.entityType = old; } catch (e) { /* ignore */ } };
      }
    } catch (e) { /* ignore */ }
    return null;
  }

  /**
   * 当前「站位」：骑矿车时 mineflayer 的 shouldUsePhysics=false → physicsTick 不跑、
   * bot.entity.position 不更新（Phase0 实测：一直停在旧点，bot.vehicle.position 才是真的）。
   * 所有距离判断/去重都用这个。
   */
  function currentPosition() {
    try {
      if (bot && bot.vehicle && bot.vehicle.position) return bot.vehicle.position;
      return (bot && bot.entity && bot.entity.position) || null;
    } catch (e) { return null; }
  }

  /** 找半径内最近的某类实体（默认 villager）。 */
  function findNearestEntity(name, radius) {
    const myPos = currentPosition();
    if (!myPos) return null;
    const ents = bot.entities ? Object.values(bot.entities) : [];
    let best = null;
    for (const e of ents) {
      if (!e || e === bot.entity || !e.position) continue;
      if (!isEntityType(e, name)) continue;
      const d = posDist(myPos, e.position);
      if (!(d <= radius)) continue;
      if (!best || d < best.distance) best = { entity: e, id: e.id, distance: d, position: e.position };
    }
    return best;
  }

  /** 背包里某物品（归一后名字）的总数。 */
  function countInventoryItemByName(name) {
    try {
      if (!bot || !bot.inventory || typeof bot.inventory.items !== 'function') return 0;
      const items = bot.inventory.items() || [];
      let total = 0;
      for (const it of items) {
        if (itemNameOf(it, bot) === name) total += itemCountOf(it);
      }
      return total;
    } catch (e) { return 0; }
  }

  /** 背包里某物品（归一后名字）的物品栈列表（auto_drop 用）。 */
  function listInventoryItemsByName(name) {
    try {
      if (!bot || !bot.inventory || typeof bot.inventory.items !== 'function') return [];
      const items = bot.inventory.items() || [];
      const out = [];
      for (const it of items) {
        if (it && itemNameOf(it, bot) === name) out.push(it);
      }
      return out;
    } catch (e) { return []; }
  }

  /**
   * auto_drop：把该次 outputName 的背包持有量整批丢出。
   *   1) 先关商人窗口 → mineflayer 的 closeWindow 里 copyInventory 才会把窗口 slots 同步回 bot.inventory；
   *   2) 再按 bot.inventory 里该物品的全部数量用 bot.toss(item.type, null, count) 丢出
   *      （不依赖 bot.entity.position，也不做 lookAt / 拾取）；
   *   3) 丢出失败只回 drop_error，绝不把 trade 的 bought 改判失败。
   *   4) QA-L2：toss 包 withTimeout（防卡死拖垮 burst）+ 丢后回读背包，dropped 取「实际减少量」。
   * 返回 { dropped, drop_error? }。
   */
  async function autoDropAfterTrade(targetVillager, itemName) {
    try {
      try { closeWindows(targetVillager); } catch (e) { /* ignore */ }
      const name = normItemName(itemName || DEFAULT_TARGET_NAME);
      const before = countInventoryItemByName(name);
      if (before <= 0) return { dropped: 0 };
      const items = listInventoryItemsByName(name);
      const itemType = items[0] && items[0].type;
      if (typeof bot.toss === 'function' && itemType !== undefined && itemType !== null) {
        const out = await withTimeout(bot.toss(itemType, null, before), 2000);
        if (out && out.timedOut) throw new Error('bot.toss 超时');
        if (out && out.error) throw out.error;
      } else if (typeof bot.tossStack === 'function') {
        for (const it of items) {
          const out = await withTimeout(bot.tossStack(it), 2000);
          if (out && out.timedOut) throw new Error('bot.tossStack 超时');
          if (out && out.error) throw out.error;
        }
      } else {
        throw new Error('bot.toss 不可用');
      }
      const after = countInventoryItemByName(name);
      return { dropped: Math.max(0, before - after) };
    } catch (e) {
      return { dropped: 0, drop_error: errStr(e) };
    }
  }

  function countEmeralds() {
    return countInventoryItemByName('emerald');
  }

  /** 从打开的窗口 slots 里数物品（Phase0 实测：窗口打开期间 bot.inventory 是旧的，
   *  copyInventory 要关窗才发生 —— 所以交易后的「背包差值」必须从 villager.slots 数）。 */
  function countWindowItem(villager, name) {
    try {
      if (!villager || !Array.isArray(villager.slots)) return null;
      let total = 0;
      for (const it of villager.slots) {
        if (it && itemNameOf(it, bot) === name) total += itemCountOf(it);
      }
      return total;
    } catch (e) { return null; }
  }

  /** 离开上一个村民 radius+1 之后才清除去重记忆（§4.2 去重）。 */
  function clearDedupeIfOutOfRange(radius) {
    if (lastVillagerId === null) return;
    const myPos = currentPosition();
    if (lastVillagerPos && myPos) {
      if (posDist(myPos, lastVillagerPos) > radius + 1) {
        lastVillagerId = null;
        lastVillagerPos = null;
      }
    }
  }

  /** 只关「我们打开的那个窗口」：villager 非空且就是当前 window 才兜底 close（绝不误关别家的窗口）。 */
  function closeWindows(villager) {
    // 2026-12-18 实测：windowClose 早退时服务端已把 currentWindow 置 null（窗口已关），此时再调
    // villager.close() → closeWindow→copyInventory(window) 会用过期窗口槽覆盖 bot.inventory（背包读 0）。
    // → 只在「这个 window 现在还是当前窗」才 close。
    try { if (villager && bot && bot.currentWindow === villager && typeof villager.close === 'function') villager.close(); } catch (e) { /* 服务端可能已关 */ }
    try {
      if (villager && bot && bot.currentWindow === villager && typeof bot.currentWindow.close === 'function') {
        bot.currentWindow.close();
      }
    } catch (e) { /* ignore */ }
  }

  /** 只认村民交易窗（26.3 实测 window.type === 'minecraft:merchant'）。 */
  function isMerchantWindow(win) {
    return !!(win && win.type === 'minecraft:merchant');
  }

  /** 仅用于「我们已经发起 openVillager、窗口可能迟到」的分支。
   *  ⚠️ 等待期间别的 handler 也可能开窗 → 只关 minecraft:merchant 型的（绝不误关别人的容器窗）。 */
  function closeCurrentWindowOnly() {
    try {
      const w = bot && bot.currentWindow;
      if (w && isMerchantWindow(w) && typeof w.close === 'function') w.close();
    } catch (e) { /* ignore */ }
  }

  /** OPEN_TIMEOUT 之后窗口可能迟到：挂一个一次性监听，到了就立刻关掉（只认 merchant 窗）。 */
  function armLateWindowClose(ms = 1500) {
    try {
      if (typeof bot.once !== 'function') return;
      const onWin = (win) => {
        try {
          if (isMerchantWindow(win) && typeof win.close === 'function') { win.close(); openTimeoutPending = false; }
        } catch (e) { /* ignore */ }
      };
      bot.once('windowOpen', onWin);
      const t = setTimeout(() => {
        try { if (typeof bot.removeListener === 'function') bot.removeListener('windowOpen', onWin); } catch (e) { /* ignore */ }
      }, ms);
      if (t && typeof t.unref === 'function') t.unref();
    } catch (e) { /* ignore */ }
  }

  /** L-12：openVillager 里 `bot._client.on('trade_list', gotTrades)` 只在 villager close 时才摘；
   *  OPEN_TIMEOUT 时 villager 还没返回 → 监听会一直留在 _client 上、反复超时累加。
   *  只摘 mineflayer villager.js 的 gotTrades（按函数名），不动别的 listener。 */
  function dropStaleTradeListListeners() {
    try {
      const c = bot && bot._client;
      if (!c || typeof c.listeners !== 'function' || typeof c.removeListener !== 'function') return 0;
      let removed = 0;
      for (const evt of ['trade_list', 'minecraft:trader_list', 'MC|TrList']) {
        let ls = [];
        try { ls = c.listeners(evt) || []; } catch (e) { ls = []; }
        for (const fn of ls) {
          if (fn && fn.name === 'gotTrades') {
            try { c.removeListener(evt, fn); removed++; } catch (e) { /* ignore */ }
          }
        }
      }
      return removed;
    } catch (e) { return 0; }
  }

  /** L-12：OPEN_TIMEOUT 后迟到的 merchant 窗若落在 armLateWindowClose 的 1.5s 之外，
   *  会留在 bot.currentWindow → 之后永远 WINDOW_BUSY。scan/burst 入口把它清掉。 */
  function closeStaleMerchantWindow() {
    if (!openTimeoutPending) return false;
    try {
      const w = bot && bot.currentWindow;
      if (w && isMerchantWindow(w) && typeof w.close === 'function') {
        w.close();
        openTimeoutPending = false;
        return true;
      }
    } catch (e) { /* ignore */ }
    return false;
  }

  /**
   * 监听窗口关闭：Phase0 实测窗口只活 ~540ms，trade 的 promise 会永远挂起。
   * 挂 windowClose 事件即可提前结束等待（比等满 burst_timeout 快）。
   * 返回 { promise, cancel }。
   */
  function armWindowCloseWatch(villager) {
    let done = false;
    let resolveFn = null;
    const promise = new Promise((resolve) => { resolveFn = resolve; });
    const fire = () => { if (!done) { done = true; try { resolveFn('closed'); } catch (e) { /* ignore */ } } };
    const onVillagerClose = () => fire();
    const onBotWindowClose = (w) => { if (!w || w === villager) fire(); };
    try { if (villager && typeof villager.once === 'function') villager.once('close', onVillagerClose); } catch (e) { /* ignore */ }
    try { if (typeof bot.once === 'function') bot.once('windowClose', onBotWindowClose); } catch (e) { /* ignore */ }
    const cancel = () => {
      try { if (villager && typeof villager.removeListener === 'function') villager.removeListener('close', onVillagerClose); } catch (e) { /* ignore */ }
      try { if (typeof bot.removeListener === 'function') bot.removeListener('windowClose', onBotWindowClose); } catch (e) { /* ignore */ }
    };
    return { promise, cancel };
  }

  // ── 方法 1：扫描最近村民 ──

  async function villager_trade_scan(params = {}) {
    try {
      const radius = toPositive(params.radius, DEFAULT_RADIUS);
      closeStaleMerchantWindow(); // L-12: 清上一次 OPEN_TIMEOUT 迟到的残留 merchant 窗
      const prevLastVillagerId = lastVillagerId; // clearDedupe 可能先把 lastVillagerId 清掉 → sighting 判定 already_tried 要留底
      clearDedupeIfOutOfRange(radius);
      let hit = findNearestEntity('villager', radius);
      let via = null;
      if (!hit) {
        // 正常 find 不到 → 看 entityMoved 的近距缓存（QA M-3；TTL 200ms + 当前距离 ≤ radius，N-1）
        hit = takeSightingForScan(radius);
        if (hit) via = 'entityMoved';
      }
      if (!hit) {
        // 视野内没有村民 → 已离开上一个村民，清去重记忆（下次可以再交易）
        if (lastVillagerId !== null) {
          const myPos = currentPosition();
          if (!lastVillagerPos || !myPos || posDist(myPos, lastVillagerPos) > radius + 1) {
            lastVillagerId = null;
            lastVillagerPos = null;
          }
        }
        return { found: false, villager: null, in_vehicle: !!(bot && bot.vehicle) };
      }
      const p = hit.position;
      const out = {
        found: true,
        villager: {
          id: hit.id,
          distance: Math.round(hit.distance * 100) / 100,
          position: { x: p.x, y: p.y, z: p.z },
        },
        already_tried: lastVillagerId === hit.id || prevLastVillagerId === hit.id,
        in_vehicle: !!(bot && bot.vehicle),
      };
      if (via) out.via = via;
      return out;
    } catch (e) {
      return { found: false, villager: null, reason: 'EXCEPTION', error: errStr(e) };
    }
  }

  // ── 方法 2：上最近矿车 ──

  async function villager_mount_nearest_minecart(params = {}) {
    try {
      const radius = toPositive(params.radius, DEFAULT_RADIUS);
      const timeoutMs = toPositive(params.mount_timeout_ms, DEFAULT_MOUNT_TIMEOUT_MS);

      if (bot.vehicle) return { ok: true, vehicle_id: bot.vehicle.id };

      const hit = findNearestEntity('minecart', radius);
      if (!hit) return { ok: false, reason: 'NO_MINECART' };
      const mc = hit.entity;

      // bot.mount 只发 use_entity，不做 lookAt → 先自己看过去（拿不到 offset 的假对象就手算 y+0.5）
      try {
        if (typeof bot.lookAt === 'function') {
          let target = mc.position;
          if (typeof mc.position.offset === 'function') target = mc.position.offset(0, 0.5, 0);
          else target = { x: mc.position.x, y: mc.position.y + 0.5, z: mc.position.z };
          const lookOut = await withTimeout(Promise.resolve().then(() => bot.lookAt(target)), 500);
          if (lookOut && lookOut.error) { /* lookAt 失败不致命，继续 mount */ }
        }
      } catch (e) { /* ignore */ }

      try {
        if (typeof bot.mount !== 'function') return { ok: false, reason: 'MOUNT_FAILED', error: 'bot.mount 不可用' };
        bot.mount(mc);
      } catch (e) {
        return { ok: false, reason: 'MOUNT_FAILED', error: errStr(e) };
      }

      // 等 bot.vehicle 非空（轮询，25ms 一次）
      const start = Date.now();
      while (Date.now() - start <= timeoutMs) {
        if (bot.vehicle) return { ok: true, vehicle_id: bot.vehicle.id };
        await sleep(Math.min(25, Math.max(1, timeoutMs - (Date.now() - start))));
      }
      if (bot.vehicle) return { ok: true, vehicle_id: bot.vehicle.id };
      return { ok: false, reason: 'MOUNT_TIMEOUT' };
    } catch (e) {
      return { ok: false, reason: 'EXCEPTION', error: errStr(e) };
    }
  }

  // ── 方法 3：一次 burst 交易 ──

  async function villager_trade_burst(params = {}) {
    const p = params || {};
    const radius = toPositive(p.radius, DEFAULT_RADIUS);
    const openTimeoutMs = toPositive(p.open_timeout_ms, DEFAULT_OPEN_TIMEOUT_MS);
    const burstTimeoutMs = toPositive(p.burst_timeout_ms, DEFAULT_BURST_TIMEOUT_MS);
    const dryRun = !!p.dry_run;
    const autoDrop = !!p.auto_drop; // 交易后自动丢出青金石（默认关）
    const specTargets = normalizeTargetSpecs(p.targets);
    const maxPrice = (p.max_price === undefined || p.max_price === null || p.max_price === '') ? null : Number(p.max_price);
    let countCap = null;
    if (p.count_cap !== undefined && p.count_cap !== null && p.count_cap !== '') {
      const c = Math.floor(Number(p.count_cap));
      countCap = Number.isFinite(c) ? Math.max(0, c) : null;
    }

    let villager = null;
    let tradeIndex = null;
    let price = null;
    let usesBefore = null;
    let emeraldBefore = null;
    let currentVillagerId = null;
    let acquiredBurst = false;
    let openedByUs = false; // 只有拿到 openVillager 返回的窗口才允许 finally 关窗
    let outputName = null;
    let outputBefore = null;
    let restoreEntityType = null;
    let windowClosedByDrop = false; // auto_drop 已在丢出前关过窗 → finally 不再重复关

    try {
      if (burstInFlight) return record(emptyResult('WINDOW_BUSY'));
      closeStaleMerchantWindow(); // L-12: 清上一次 OPEN_TIMEOUT 迟到的残留 merchant 窗（否则永远 WINDOW_BUSY）
      if (bot.currentWindow) return record(emptyResult('WINDOW_BUSY'));
      burstInFlight = true;
      acquiredBurst = true;

      clearDedupeIfOutOfRange(radius);
      let hit = findNearestEntity('villager', radius);
      if (!hit) hit = takeSightingForBurst(radius); // QA M-3: scan 已消费的 entityMoved 近距缓存
      if (!hit) return record(emptyResult('NO_VILLAGER'));
      clearSightings(); // N-1: 一旦要尝试 burst 就消费掉近距缓存（成功/失败都不让旧 sighting 再误触发）
      const v = hit.entity;
      const vid = v.id;
      currentVillagerId = vid;

      // 去重：同一村民（radius+1 内）已经试过 → 不重复开窗
      if (lastVillagerId === vid) {
        return record(emptyResult('DEDUP_SKIP', { villager_id: vid }));
      }
      lastVillagerId = vid;
      lastVillagerPos = { x: v.position.x, y: v.position.y, z: v.position.z };

      emeraldBefore = countEmeralds();

      // 26.3 两个数据坑的应对（Phase0 实测）：
      // 1) 骑矿车时 physics tick 可能不跑 → 先 force=true 的 lookAt 对准（不 await），
      //    否则 openVillager 里 activateEntity 的 await lookAt(...,false) 会 hang；
      // 2) minecraft-data 26.3 的 villager id(139) 与服务端实际 entityType(143) 对不上 →
      //    临时把 v.entityType 改成 registry id 过 openVillager 的 assert（finally 还原）。
      preAimVillager(v);
      restoreEntityType = pinVillagerEntityType(v);

      // ── 开窗：openVillager + 2.5s 超时 ──
      let openOut;
      try {
        const openPromise = Promise.resolve().then(() => bot.openVillager(v));
        openOut = await withTimeout(openPromise, openTimeoutMs);
      } catch (e) {
        closeCurrentWindowOnly(); // 已发起 openVillager 才走到这（调用前 currentWindow 为空）
        dropStaleTradeListListeners(); // L-12: openVillager 中途抛错也会留下 gotTrades 监听
        return record(emptyResult('OPEN_FAILED', { villager_id: vid, emerald_before: emeraldBefore, error: errStr(e) }));
      }
      if (openOut && openOut.timedOut) {
        // 超时：可能窗口晚到 → 尽力关掉，并挂一次性监听
        closeCurrentWindowOnly();
        armLateWindowClose(1500);
        openTimeoutPending = true;        // L-12: 下一次 scan/burst 入口清残留（晚于 1.5s 的迟到窗）
        dropStaleTradeListListeners();    // L-12: 摘掉 mineflayer 的 gotTrades 监听，避免反复超时累加
        return record(emptyResult('OPEN_TIMEOUT', { villager_id: vid, emerald_before: emeraldBefore }));
      }
      if (openOut && openOut.error) {
        closeCurrentWindowOnly();
        dropStaleTradeListListeners(); // L-12
        return record(emptyResult('OPEN_FAILED', { villager_id: vid, emerald_before: emeraldBefore, error: errStr(openOut.error) }));
      }
      villager = openOut && openOut.value;
      if (!villager) {
        dropStaleTradeListListeners(); // L-12
        return record(emptyResult('OPEN_FAILED', { villager_id: vid, emerald_before: emeraldBefore, error: 'openVillager 返回空' }));
      }
      openedByUs = true;
      openTimeoutPending = false; // L-12: 正常拿到窗 → 清掉上次超时的残留标记

      // ── 读 trades 并筛出最优候选 ──
      const trades = Array.isArray(villager.trades) ? villager.trades : [];
      if (!trades.length) {
        return record(emptyResult('NO_LAPIS_TRADE', { villager_id: vid, emerald_before: emeraldBefore }));
      }
      const pick = pickBestTrade(trades, specTargets, { bot, maxPrice });
      if (!pick.ok) {
        return record(emptyResult(pick.reason, {
          villager_id: vid,
          trade_index: pick.trade_index !== undefined ? pick.trade_index : null,
          price: pick.price !== undefined ? pick.price : null,
          emerald_before: emeraldBefore,
        }));
      }
      tradeIndex = pick.index;
      price = pick.price;
      const trade = pick.trade;
      outputName = pick.info ? pick.info.outputName : null;
      outputBefore = outputName ? countInventoryItemByName(outputName) : null;
      // 窗口打开期间 bot.inventory 是旧快照 → 用窗口 slots 的口径再校准 before 基线
      const emeraldBeforeWin = countWindowItem(villager, 'emerald');
      if (emeraldBeforeWin !== null) emeraldBefore = emeraldBeforeWin;
      const outputBeforeWin = outputName ? countWindowItem(villager, outputName) : null;
      if (outputBeforeWin !== null) outputBefore = outputBeforeWin;
      usesBefore = toNum(trade.nbTradeUses, 0);
      const remaining = pick.remaining;

      // ── 算能买多少 ──
      const hasItem2 = !!(pick.info && pick.info.hasItem2);
      let input2Count = 0;
      let input2PerTrade = 0;
      if (hasItem2) {
        input2PerTrade = Number(pick.info.input2Count) || 0;
        const input2Name = pick.info.input2Name || '';
        const input2Win = input2Name ? countWindowItem(villager, input2Name) : null;
        input2Count = input2Win !== null ? input2Win
          : (input2Name ? countInventoryItemByName(input2Name) : 0);
      }
      const n = planBuyCount({
        remaining, price, emeraldCount: emeraldBefore, countCap,
        hasItem2, input2Count, input2PerTrade,
      });
      if (n <= 0) {
        const affordable = price > 0 ? Math.floor(emeraldBefore / price) : 0;
        // L-11：count_cap=0 不能再报 SOLD_OUT（那是「卖完」）；L-8：双输入不够要报 MISSING_INPUT2
        let reason = affordable < 1 ? 'EMERALD_SHORT' : 'SOLD_OUT';
        if (countCap !== null && countCap <= 0) reason = 'COUNT_CAP';
        else if (hasItem2 && input2PerTrade > 0 && input2Count < input2PerTrade) reason = 'MISSING_INPUT2';
        return record(emptyResult(reason, {
          villager_id: vid, trade_index: tradeIndex, price,
          emerald_before: emeraldBefore, uses_before: usesBefore,
        }));
      }

      if (dryRun) {
        return record({
          ok: true,
          reason: 'DRY_RUN',
          villager_id: vid,
          trade_index: tradeIndex,
          price,
          bought: 0,
          dropped: 0,
          emerald_before: emeraldBefore,
          emerald_after: emeraldBefore,
          uses_before: usesBefore,
          uses_after: usesBefore,
          would_buy: n,
        });
      }

      // ── 真买：villager.trade(index, n) + 超时 + windowClose 提前 break ──
      let tradeOut;
      let closeWatch = null;
      const tradeGuardState = { aborted: false, villager };
      try {
        const tradePromise = tradeGuardAls.run(tradeGuardState, () =>
          Promise.resolve().then(() => villager.trade(tradeIndex, n)));
        closeWatch = armWindowCloseWatch(villager);
        tradeOut = await Promise.race([
          withTimeout(tradePromise, burstTimeoutMs),
          closeWatch.promise.then(() => ({ timedOut: true, windowClosed: true })),
        ]);
      } catch (e) {
        tradeOut = { timedOut: false, error: e };
      } finally {
        // 中-1：Promise.race 一返回（超时/windowClose/正常）就置 abort —— 底层 trade 循环
        // 下一次调 putAway/clickWindow/transfer 会被守卫 reject，不会再打到玩家背包。
        tradeGuardState.aborted = true;
        if (closeWatch) { try { closeWatch.cancel(); } catch (e) { /* ignore */ } }
      }

      // 交易后服务端会重发 trade_list → gotTrades 会把 villager.trades 换成新数组/新对象；
      // 所以 usesAfter 要重新从 villager.trades[tradeIndex] 取，别用旧 trade 引用。
      //
      // D4 / F-2 修复（2026-12-18 测试服实测）：timeout / windowClose 早退的瞬间，上一笔已发出去
      // 的 clickWindow 还可能在途 → 此刻 trade_list / 窗口 slots 的客户端快照是旧的
      // （实测：返回瞬间只读到 1 笔，50ms 后才变 2 笔）。所以早退分支读完后再 poll 到
      // 「连续两次读数同值」（<=300ms 上限）再定稿；否则 bought 少 1、emerald_after/uses_after
      // 留旧值（下一条 last_result 的 emerald_before 对不上 = F-2）。
      function readAfterState() {
        let ta = null;
        try { if (Array.isArray(villager.trades) && villager.trades[tradeIndex]) ta = villager.trades[tradeIndex]; } catch (e) { /* ignore */ }
        const u = toNum(ta ? ta.nbTradeUses : trade.nbTradeUses, usesBefore);
        // 窗口已关（windowClose 早退）→ 窗口 slots 不再更新，改读 bot.inventory（closeWindow 已 copyInventory）
        const winOpen = !!(bot && bot.currentWindow === villager);
        const ew = winOpen ? countWindowItem(villager, 'emerald') : null;
        const e = ew !== null ? ew : countEmeralds();
        const ow = winOpen && outputName ? countWindowItem(villager, outputName) : null;
        const o = ow !== null ? ow : (outputName ? countInventoryItemByName(outputName) : null);
        return { usesAfter: u, emeraldAfter: e, outputAfter: o };
      }
      let snap = readAfterState();
      let usesAfter = snap.usesAfter;
      let emeraldAfter = snap.emeraldAfter;
      let outputAfter = snap.outputAfter;
      if (tradeOut && (tradeOut.timedOut || tradeOut.error)) {
        await sleep(50); // 先让在途的 set_slot / trade_list 包落地（实测 <50ms）
        let prevKey = null;
        const settleDeadline = Date.now() + 400;
        while (Date.now() < settleDeadline) {
          snap = readAfterState();
          const key = `${snap.usesAfter}|${snap.emeraldAfter}|${snap.outputAfter}`;
          usesAfter = snap.usesAfter;
          emeraldAfter = snap.emeraldAfter;
          outputAfter = snap.outputAfter;
          if (key === prevKey) break;
          prevKey = key;
          await sleep(25);
        }
      }
      // 取数口径：不单信本地 nbTradeUses（超时可能虚高）；与背包青金石增量、绿宝石扣减交叉核对取 min
      const bought = computeBought({
        usesBefore, usesAfter, price, emeraldBefore, emeraldAfter,
        outputBefore, outputAfter,
      });
      // 早退分支的本地 uses 快照也可能停更/虚高（windowClose 后 trade_list 监听被摘）→ 用背包实读的
      // bought 把 uses_after 对齐（0→2 这种，别再留 0→1 的旧值；本地虚高 3 也回正）。
      if (tradeOut && (tradeOut.timedOut || tradeOut.error)) usesAfter = usesBefore + bought;

      // auto_drop 会提前关窗 → 先把「交易后窗口是否还开着」留底（下方 reason 归类要用）
      const windowOpenAfterTrade = !!(bot && bot.currentWindow);

      // auto_drop：bought>0 且开关打开 → 先关商人窗口让 bot.inventory 同步，再整批丢出该次 outputName。
      // 丢出失败只记 drop_error，不把 trade 的 bought 改判失败。
      let dropOut = { dropped: 0 };
      if (autoDrop && bought > 0) {
        dropOut = await autoDropAfterTrade(villager, outputName);
        // QA-L1：按「实际是否还开着窗」判定（不是调用前就置位）——若 closeWindows 静默失败，
        // finally 仍会兜底再关，窗口不会残留成下一轮 WINDOW_BUSY。
        windowClosedByDrop = !(bot && bot.currentWindow === villager);
      }
      const dropFields = { dropped: dropOut.dropped };
      if (dropOut.drop_error) dropFields.drop_error = dropOut.drop_error;

      if (tradeOut && tradeOut.timedOut) {
        // windowClose 提前触发的 → WINDOW_CLOSED_EARLY（窗口只活 ~540ms，常见）；否则 BURST_TIMEOUT
        const reason = tradeOut.windowClosed ? 'WINDOW_CLOSED_EARLY' : 'BURST_TIMEOUT';
        // QA M-1：正常矿车窗口就是 WINDOW_CLOSED_EARLY；bought>0 视为成功（ok:true, partial:true），
        // 否则 Python `daily_once` 的 result.get("ok") 永远 false。bought=0 仍 ok:false。
        return record(emptyResult(reason, Object.assign({
          ok: bought > 0,
          partial: bought > 0,
          villager_id: vid, trade_index: tradeIndex, price, bought,
          emerald_before: emeraldBefore, emerald_after: emeraldAfter,
          uses_before: usesBefore, uses_after: usesAfter,
        }, dropFields)));
      }
      if (tradeOut && tradeOut.error) {
        let reason = classifyTradeError(tradeOut.error);
        if (reason === 'TRADE_FAILED' && !windowOpenAfterTrade) reason = 'WINDOW_CLOSED_EARLY';
        return record(emptyResult(reason, Object.assign({
          villager_id: vid, trade_index: tradeIndex, price, bought,
          emerald_before: emeraldBefore, emerald_after: emeraldAfter,
          uses_before: usesBefore, uses_after: usesAfter,
          error: errStr(tradeOut.error),
        }, dropFields)));
      }

      return record(Object.assign({
        ok: true,
        reason: 'OK',
        villager_id: vid,
        trade_index: tradeIndex,
        price,
        bought,
        emerald_before: emeraldBefore,
        emerald_after: emeraldAfter,
        uses_before: usesBefore,
        uses_after: usesAfter,
      }, dropFields));
    } catch (e) {
      return record(emptyResult('EXCEPTION', {
        villager_id: currentVillagerId,
        emerald_before: emeraldBefore,
        error: errStr(e),
      }));
    } finally {
      // 还原临时 pin 的 entityType
      if (restoreEntityType) { try { restoreEntityType(); } catch (e) { /* ignore */ } }
      // 只有我们真的开出了窗口（openedByUs）才关；WINDOW_BUSY 等早退分支绝不能碰 bot.currentWindow
      if (openedByUs && !windowClosedByDrop) { try { closeWindows(villager); } catch (e) { /* ignore */ } }
      clearSightings(); // N-1: burst 结束（成功或失败）都清掉 entityMoved 近距缓存
      if (acquiredBurst) burstInFlight = false;
    }
  }

  // ── 方法 4：状态 ──

  function villager_trade_state() {
    return {
      ok: true,
      last_result: lastResult ? Object.assign({}, lastResult) : null,
      total_bought: totalBought,
      total_dropped: totalDropped,
      last_villager_id: lastVillagerId,
      in_vehicle: !!(bot && bot.vehicle),
    };
  }

  /** bot 断线/停止时清理：清去重状态 + 摘 entityMoved 监听（窗口由 burst 的 finally 负责关）。 */
  function cleanup() {
    lastVillagerId = null;
    lastVillagerPos = null;
    burstInFlight = false;
    openTimeoutPending = false;
    recentSighting = null;
    scanSighting = null;
    try {
      if (entityMovedHandler && bot && typeof bot.removeListener === 'function') {
        bot.removeListener('entityMoved', entityMovedHandler);
      }
    } catch (e) { /* ignore */ }
    entityMovedHandler = null;
  }

  return {
    methods: {
      villager_trade_scan,
      villager_mount_nearest_minecart,
      villager_trade_burst,
      villager_trade_state,
    },
    cleanup,
  };
}

module.exports = {
  createVillagerTradeHandlers,
  // 供单测直接验证的纯逻辑（不影响正常 require）
  _internals: {
    normItemName,
    normalizeTargetSpecs,
    describeTrade,
    pickBestTrade,
    planBuyCount,
    computeBought,
    classifyTradeError,
    withTimeout,
  },
};
