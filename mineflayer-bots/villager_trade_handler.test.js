'use strict';
/**
 * villager_trade_handler.test.js — 村民自动交易 Node handler 单测（纯逻辑 + mock bot）
 *
 * 覆盖：
 *   - 纯函数：物品名归一 / target 规整 / trade 筛选择优选价 / 购买数量算术 / 错误归类 / 超时包装
 *   - villager_trade_scan：最近村民（距离、位置、in_vehicle）
 *   - villager_mount_nearest_minecart：已在车 / 找最近 minecart / 忽略 chest_minecart / NO_MINECART / 超时
 *   - villager_trade_burst：成功买满、dry_run、WINDOW_BUSY、NO_VILLAGER、NO_LAPIS_TRADE、SOLD_OUT、
 *     PRICE_TOO_HIGH、EMERALD_SHORT、count_cap、OPEN_TIMEOUT、OPEN_FAILED、BURST_TIMEOUT、
 *     INVENTORY_FULL、WINDOW_CLOSED_EARLY、EXCEPTION、DEDUP_SKIP（离开后解除）
 *   - villager_trade_state / last_result / total_bought
 *
 * 运行：node villager_trade_handler.test.js   （退出码 0 = 全通过）
 */
const assert = require('assert');
const { createVillagerTradeHandlers, _internals } = require('./handlers/villager_trade');

const REG = {
  entitiesByName: {
    villager: { id: 10 },
    minecart: { id: 20 },
    chest_minecart: { id: 21 },
    hopper_minecart: { id: 22 },
  },
  items: { 1: { name: 'emerald' }, 2: { name: 'lapis_lazuli' }, 3: { name: 'diamond' } },
};

/** 一条 mineflayer 映射后的青金石 trade（§3.1：1 Emerald → 1 Lapis，12 次） */
function mkTrade(over = {}) {
  const o = Object.assign({}, over);
  const shorthandPrice = o.price;
  delete o.price;
  const t = Object.assign({
    outputItem: { name: 'lapis_lazuli', count: 1 },
    inputItem1: { name: 'emerald', count: 1 },
    realPrice: 1,
    tradeDisabled: false,
    nbTradeUses: 0,
    maximumNbTradeUses: 12,
  }, o);
  if (shorthandPrice !== undefined) t.realPrice = shorthandPrice;
  return t;
}

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

/** 造一个假 bot + 一只假村民（窗口对象）。 */
function makeEnv(opts = {}) {
  const state = {
    emerald: opts.emerald === undefined ? 64 : opts.emerald,
    lapis: opts.lapis === undefined ? 0 : opts.lapis,
    openCalls: 0,
    tradeCalls: [],
    closed: 0,
    lookCalls: 0,
    mountCalls: 0,
    tossCalls: [],
  };
  const bot = {
    registry: REG,
    entity: { position: { x: 0, y: 64, z: 0 } },
    entities: {},
    currentWindow: null,
    vehicle: null,
    inventory: {
      items: () => {
        const list = [];
        if (state.emerald > 0) list.push({ name: 'emerald', count: state.emerald, type: 1 });
        if (state.lapis > 0) list.push({ name: 'lapis_lazuli', count: state.lapis, type: 2 });
        return list;
      },
    },
    lookAt: async (p, force) => { state.lookCalls++; state.lastLookForce = force; },
    mount: (mc) => { state.mountCalls++; setTimeout(() => { bot.vehicle = mc; }, 10); },
    openVillager: async (v) => { state.openCalls++; bot.currentWindow = v; return v; },
    toss: async (itemType, metadata, count) => {
      state.tossCalls.push({ itemType, metadata, count, windowOpen: bot.currentWindow !== null });
      if (typeof opts.tossImpl === 'function') return opts.tossImpl(itemType, metadata, count, state, bot);
      const name = (REG.items[itemType] || {}).name;
      if (name === 'lapis_lazuli') state.lapis = Math.max(0, state.lapis - count);
    },
  };

  const trades = opts.trades || [mkTrade()];
  const villager = {
    id: opts.villagerId === undefined ? 101 : opts.villagerId,
    entityType: 10,
    position: opts.villagerPos || { x: 0, y: 64, z: 2 },
    trades,
  };
  villager.close = () => {
    state.closed++;
    if (bot.currentWindow === villager) bot.currentWindow = null;
  };
  villager.trade = async (i, n) => {
    state.tradeCalls.push({ i, n });
    if (typeof opts.tradeImpl === 'function') return opts.tradeImpl(i, n, trades, env);
    const t = trades[i];
    t.nbTradeUses += n;
    state.emerald -= (t.realPrice != null ? t.realPrice : (t.inputItem1 && t.inputItem1.count) || 0) * n;
    state.lapis += n;
    if (t.nbTradeUses >= t.maximumNbTradeUses) t.tradeDisabled = true;
  };
  if (opts.withVillager !== false) bot.entities[villager.id] = villager;

  const env = { bot, state, villager, trades };
  return env;
}

(async () => {
  const results = [];
  async function scenario(name, fn) {
    try {
      await fn();
      results.push({ name, ok: true });
      console.log(`  ✅ ${name}`);
    } catch (e) {
      results.push({ name, ok: false });
      console.log(`  ❌ ${name}\n     ${e && e.message}`);
      console.log(e && e.stack);
    }
  }

  // ───────────────────────── 纯函数 ─────────────────────────
  await scenario('纯函数：物品名/ target 规整', async () => {
    const { normItemName, normalizeTargetSpecs } = _internals;
    assert.strictEqual(normItemName('minecraft:lapis_lazuli'), 'lapis_lazuli');
    assert.strictEqual(normItemName('  MINECRAFT:Lapis_Lazuli '), 'lapis_lazuli');
    assert.strictEqual(normItemName(null), '');
    // §4.3 的对象数组
    assert.deepStrictEqual(
      normalizeTargetSpecs([{ item: 'minecraft:lapis_lazuli', max_price: null }]),
      [{ name: 'lapis_lazuli', max_price: null }],
    );
    // 字符串数组也兼容
    assert.deepStrictEqual(normalizeTargetSpecs(['minecraft:lapis_lazuli']), [{ name: 'lapis_lazuli', max_price: null }]);
    // 空/未传 → 默认 lapis_lazuli
    assert.deepStrictEqual(normalizeTargetSpecs(undefined), [{ name: 'lapis_lazuli', max_price: null }]);
    assert.deepStrictEqual(normalizeTargetSpecs([]), [{ name: 'lapis_lazuli', max_price: null }]);
    // per-item max_price
    assert.deepStrictEqual(normalizeTargetSpecs([{ item: 'lapis_lazuli', max_price: 3 }]), [{ name: 'lapis_lazuli', max_price: 3 }]);
  });

  await scenario('纯函数：pickBestTrade 筛选 / 择优 / 价格上限', async () => {
    const specs = [{ name: 'lapis_lazuli', max_price: null }];
    const { pickBestTrade } = _internals;

    // 多条可用 → 取 realPrice 最小；disabled 的排除；其他物品排除
    const ts = [
      mkTrade({ price: 3 }),
      mkTrade({ price: 1 }),
      mkTrade({ price: 1, tradeDisabled: true }),
      mkTrade({ outputItem: { name: 'diamond', count: 1 }, price: 1 }),
    ];
    let p = pickBestTrade(ts, specs, { maxPrice: null });
    assert.strictEqual(p.ok, true);
    assert.strictEqual(p.index, 1, '应选 price 最小的可用 lapis trade');
    assert.strictEqual(p.price, 1);
    assert.strictEqual(p.remaining, 12);

    // 无匹配物品 → NO_LAPIS_TRADE
    p = pickBestTrade([mkTrade({ outputItem: { name: 'diamond', count: 1 } })], specs, {});
    assert.strictEqual(p.ok, false); assert.strictEqual(p.reason, 'NO_LAPIS_TRADE');

    // 有匹配但都卖完 / 禁用 → SOLD_OUT
    p = pickBestTrade([mkTrade({ nbTradeUses: 12, maximumNbTradeUses: 12 })], specs, {});
    assert.strictEqual(p.reason, 'SOLD_OUT');
    p = pickBestTrade([mkTrade({ tradeDisabled: true })], specs, {});
    assert.strictEqual(p.reason, 'SOLD_OUT');

    // 价格 > max_price → PRICE_TOO_HIGH（顶层 / per-item 都认）
    p = pickBestTrade([mkTrade({ price: 5 })], specs, { maxPrice: 3 });
    assert.strictEqual(p.reason, 'PRICE_TOO_HIGH');
    assert.strictEqual(p.price, 5);
    p = pickBestTrade([mkTrade({ price: 5 })], [{ name: 'lapis_lazuli', max_price: 3 }], {});
    assert.strictEqual(p.reason, 'PRICE_TOO_HIGH');
    p = pickBestTrade([mkTrade({ price: 3 })], specs, { maxPrice: 3 });
    assert.strictEqual(p.ok, true, 'price == max_price 应允许');

    // 没有 realPrice → 用 inputItem1.count 兜底
    const noReal = { outputItem: { name: 'lapis_lazuli' }, inputItem1: { name: 'emerald', count: 3 }, tradeDisabled: false, nbTradeUses: 0, maximumNbTradeUses: 12 };
    p = pickBestTrade([noReal], specs, {});
    assert.strictEqual(p.ok, true); assert.strictEqual(p.price, 3);
  });

  await scenario('纯函数：26.3 原始 trade 形态（itemId/itemCount）可解析', async () => {
    const { pickBestTrade } = _internals;
    // 26.3 packet_trade_list 的 inputItem1 是 container{itemId,itemCount,components}，outputItem 是 Slot
    const raw = {
      inputItem1: { itemId: 1, itemCount: 1, components: {} },
      outputItem: { itemId: 2, itemCount: 1 },
      inputItem2: undefined,
      tradeDisabled: false,
      nbTradeUses: 0,
      maximumNbTradeUses: 12,
      xp: 5, specialPrice: 0, priceMultiplier: 0.05, demand: 0,
    };
    const p = pickBestTrade([raw], [{ name: 'lapis_lazuli', max_price: null }], { bot: { registry: REG } });
    assert.strictEqual(p.ok, true, '原始形态应能按 itemId 用 registry 解析出 lapis_lazuli: ' + JSON.stringify(p));
    assert.strictEqual(p.price, 1);
    assert.strictEqual(p.remaining, 12);
  });

  await scenario('纯函数：describeTrade price 兜底 = gotTrades 公式（L-4）', async () => {
    const { describeTrade } = _internals;
    const base = (input1, extra) => Object.assign({
      outputItem: { name: 'lapis_lazuli', count: 1 },
      inputItem1: input1,
    }, extra || {});
    // realPrice 缺失 → count + specialPrice + floor(count*demand*priceMultiplier)
    assert.strictEqual(describeTrade(base({ name: 'emerald', count: 5, stackSize: 64 }, { specialPrice: -2, demand: 0, priceMultiplier: 0.05 }), null).price, 3);
    assert.strictEqual(describeTrade(base({ name: 'emerald', count: 4, stackSize: 64 }, { specialPrice: 0, demand: 10, priceMultiplier: 0.5 }), null).price, 24);
    // clamp ≥1
    assert.strictEqual(describeTrade(base({ name: 'emerald', count: 1, stackSize: 64 }, { specialPrice: -5 }), null).price, 1);
    // clamp ≤stackSize（默认 64）
    assert.strictEqual(describeTrade(base({ name: 'emerald', count: 60, stackSize: 64 }, { specialPrice: 10 }), null).price, 64);
    assert.strictEqual(describeTrade(base({ name: 'emerald', count: 60 }, { specialPrice: 10 }), null).price, 64);
    // realPrice 有效时优先
    assert.strictEqual(describeTrade(base({ name: 'emerald', count: 5, stackSize: 64 }, { realPrice: 1, specialPrice: -2 }), null).price, 1);

    // L-8：双输入 trade 暴露 hasItem2 / input2Name / input2Count
    const two = describeTrade({
      outputItem: { name: 'lapis_lazuli', count: 1 },
      inputItem1: { name: 'emerald', count: 1 },
      inputItem2: { name: 'diamond', count: 3 },
      realPrice: 1,
    }, null);
    assert.strictEqual(two.hasItem2, true);
    assert.strictEqual(two.input2Name, 'diamond');
    assert.strictEqual(two.input2Count, 3);
    assert.strictEqual(describeTrade(base({ name: 'emerald', count: 1 }, {}), null).hasItem2, false);
  });

  await scenario('纯函数：planBuyCount 算术', async () => {
    const { planBuyCount } = _internals;
    assert.strictEqual(planBuyCount({ remaining: 12, price: 1, emeraldCount: 5 }), 5);
    assert.strictEqual(planBuyCount({ remaining: 12, price: 2, emeraldCount: 5 }), 2);
    assert.strictEqual(planBuyCount({ remaining: 3, price: 1, emeraldCount: 100 }), 3);
    assert.strictEqual(planBuyCount({ remaining: 12, price: 1, emeraldCount: 100, countCap: 4 }), 4);
    assert.strictEqual(planBuyCount({ remaining: 12, price: 1, emeraldCount: 0 }), 0);
    assert.strictEqual(planBuyCount({ remaining: 0, price: 1, emeraldCount: 100 }), 0);
    // L-8：双输入按 inputItem2 库存 clamp
    assert.strictEqual(planBuyCount({ remaining: 12, price: 1, emeraldCount: 100, hasItem2: true, input2Count: 5, input2PerTrade: 2 }), 2);
    assert.strictEqual(planBuyCount({ remaining: 12, price: 1, emeraldCount: 100, hasItem2: true, input2Count: 0, input2PerTrade: 2 }), 0);
    assert.strictEqual(planBuyCount({ remaining: 12, price: 1, emeraldCount: 100 }), 12);
  });

  await scenario('纯函数：computeBought 交叉核对（不单信本地 nbTradeUses）', async () => {
    const { computeBought } = _internals;
    // 三边一致 → 正常
    assert.strictEqual(computeBought({ usesBefore: 0, usesAfter: 10, price: 1, emeraldBefore: 10, emeraldAfter: 0, outputBefore: 0, outputAfter: 10 }), 10);
    // 本地 nbTradeUses 虚高（超时）：绿宝石/青金石都没动 → 0
    assert.strictEqual(computeBought({ usesBefore: 0, usesAfter: 10, price: 1, emeraldBefore: 10, emeraldAfter: 10, outputBefore: 0, outputAfter: 0 }), 0);
    // 没传 output 前后 → 用 min(usesDelta, byEmerald)
    assert.strictEqual(computeBought({ usesBefore: 0, usesAfter: 10, price: 1, emeraldBefore: 10, emeraldAfter: 0 }), 10);
    // 青金石增量只有 4 → 取 4（最可信）
    assert.strictEqual(computeBought({ usesBefore: 0, usesAfter: 10, price: 1, emeraldBefore: 10, emeraldAfter: 0, outputBefore: 0, outputAfter: 4 }), 4);
    // 2026-12-18：windowClose 后本地 nbTradeUses 停更（usesDelta=1）但背包实读 2 笔 → 以背包为准 =2
    assert.strictEqual(computeBought({ usesBefore: 0, usesAfter: 1, price: 1, emeraldBefore: 64, emeraldAfter: 62, outputBefore: 0, outputAfter: 2 }), 2);
  });

  await scenario('纯函数：classifyTradeError 归类', async () => {
    const { classifyTradeError } = _internals;
    assert.strictEqual(classifyTradeError(new Error('Not enough item 1 to trade')), 'EMERALD_SHORT');
    assert.strictEqual(classifyTradeError(new Error('trade blocked')), 'SOLD_OUT');
    assert.strictEqual(classifyTradeError(new Error('destination full')), 'INVENTORY_FULL');
    assert.strictEqual(classifyTradeError(new Error('window closed')), 'WINDOW_CLOSED_EARLY');
    assert.strictEqual(classifyTradeError(new Error('whatever')), 'TRADE_FAILED');
  });

  await scenario('纯函数：withTimeout 超时 / 已拒绝 / 迟到 rejection 不 unhandled', async () => {
    const { withTimeout } = _internals;
    let out = await withTimeout(Promise.resolve(5), 50);
    assert.strictEqual(out.timedOut, false); assert.strictEqual(out.value, 5);

    out = await withTimeout(new Promise(() => {}), 20);
    assert.strictEqual(out.timedOut, true);

    out = await withTimeout(Promise.reject(new Error('x')), 50);
    assert.strictEqual(out.timedOut, false); assert.ok(out.error instanceof Error);

    // 超时之后底层 promise 才 reject → 必须被吞掉（不能 unhandledRejection）
    const unhandled = [];
    const onUnhandled = (r) => unhandled.push(r);
    process.on('unhandledRejection', onUnhandled);
    const lateReject = new Promise((_, reject) => setTimeout(() => reject(new Error('late')), 30));
    out = await withTimeout(lateReject, 10);
    assert.strictEqual(out.timedOut, true);
    await sleep(70);
    process.removeListener('unhandledRejection', onUnhandled);
    assert.strictEqual(unhandled.length, 0, '超时后底层 promise 的 rejection 必须被吞掉');
  });

  // ───────────────────────── scan ─────────────────────────
  await scenario('villager_trade_scan：最近村民 + 无可找', async () => {
    const env = makeEnv();
    env.bot.entities[102] = { id: 102, entityType: 10, position: { x: 0, y: 64, z: 1 } };
    const h = createVillagerTradeHandlers(env.bot, {});
    let r = await h.methods.villager_trade_scan({ radius: 3.0 });
    assert.strictEqual(r.found, true);
    assert.strictEqual(r.villager.id, 102, '应取最近的那个村民');
    assert.ok(Math.abs(r.villager.distance - 1) < 1e-6);
    assert.deepStrictEqual(r.villager.position, { x: 0, y: 64, z: 1 });
    assert.strictEqual(r.in_vehicle, false);

    // 超出半径 → 找不到
    env.bot.entity.position = { x: 0, y: 64, z: 9 };
    r = await h.methods.villager_trade_scan({ radius: 3.0 });
    assert.strictEqual(r.found, false); assert.strictEqual(r.villager, null);

    // 没实体
    const env2 = makeEnv({ withVillager: false });
    const h2 = createVillagerTradeHandlers(env2.bot, {});
    r = await h2.methods.villager_trade_scan({});
    assert.strictEqual(r.found, false); assert.strictEqual(r.villager, null);
  });

  // ───────────────────────── mount ─────────────────────────
  await scenario('villager_mount_nearest_minecart：找 minecart / 忽略 chest_minecart / 超时', async () => {
    const env = makeEnv({ withVillager: false });
    const h = createVillagerTradeHandlers(env.bot, {});

    // 无矿车
    let r = await h.methods.villager_mount_nearest_minecart({ radius: 3 });
    assert.strictEqual(r.ok, false); assert.strictEqual(r.reason, 'NO_MINECART');

    // 只有 chest_minecart / hopper_minecart → 不算
    env.bot.entities[201] = { id: 201, entityType: 21, position: { x: 1, y: 64, z: 0 } };
    env.bot.entities[202] = { id: 202, entityType: 22, position: { x: 0, y: 64, z: 1 } };
    r = await h.methods.villager_mount_nearest_minecart({ radius: 3 });
    assert.strictEqual(r.reason, 'NO_MINECART', '不能用 chest_minecart/hopper_minecart 当矿车');

    // 真 minecart
    const mc = { id: 203, entityType: 20, position: { x: 0, y: 64, z: 1 } };
    env.bot.entities[203] = mc;
    r = await h.methods.villager_mount_nearest_minecart({ radius: 3 });
    assert.strictEqual(r.ok, true);
    assert.strictEqual(r.vehicle_id, 203);
    assert.strictEqual(env.state.lookCalls, 1, 'mount 前应 bot.lookAt');
    assert.strictEqual(env.state.mountCalls, 1, '应调用 bot.mount');

    // 已在 bot.vehicle → 直接 ok，不再 mount
    const env2 = makeEnv({ withVillager: false });
    env2.bot.vehicle = { id: 999 };
    const h2 = createVillagerTradeHandlers(env2.bot, {});
    r = await h2.methods.villager_mount_nearest_minecart({});
    assert.strictEqual(r.ok, true); assert.strictEqual(r.vehicle_id, 999);
    assert.strictEqual(env2.state.mountCalls, 0);

    // mount 无反应 → 超时 MOUNT_TIMEOUT
    const env3 = makeEnv({ withVillager: false });
    env3.bot.entities[301] = { id: 301, entityType: 20, position: { x: 0, y: 64, z: 1 } };
    env3.bot.mount = () => { env3.state.mountCalls++; };
    const h3 = createVillagerTradeHandlers(env3.bot, {});
    r = await h3.methods.villager_mount_nearest_minecart({ radius: 3, mount_timeout_ms: 30 });
    assert.strictEqual(r.ok, false); assert.strictEqual(r.reason, 'MOUNT_TIMEOUT');
  });

  // ───────────────────────── burst: 成功 ─────────────────────────
  await scenario('villager_trade_burst：买满成功 + last_result/total_bought + 关窗', async () => {
    const env = makeEnv({ emerald: 10 }); // 10 绿宝石，1 绿宝石/次，最多 12 次 → 买 10
    const h = createVillagerTradeHandlers(env.bot, {});
    const r = await h.methods.villager_trade_burst({ targets: [{ item: 'minecraft:lapis_lazuli', max_price: null }] });
    assert.strictEqual(r.ok, true);
    assert.strictEqual(r.reason, 'OK');
    assert.strictEqual(r.trade_index, 0);
    assert.strictEqual(r.price, 1);
    assert.strictEqual(r.bought, 10);
    assert.strictEqual(r.emerald_before, 10);
    assert.strictEqual(r.emerald_after, 0);
    assert.strictEqual(r.uses_before, 0);
    assert.strictEqual(r.uses_after, 10);
    assert.deepStrictEqual(env.state.tradeCalls, [{ i: 0, n: 10 }]);
    assert.strictEqual(env.state.closed, 1, '结束时必须关窗');
    assert.strictEqual(env.bot.currentWindow, null);
    assert.strictEqual(env.state.lastLookForce, true, '开窗前应先 force lookAt 对准（骑矿车时 physics tick 不跑）');

    const st = h.methods.villager_trade_state();
    assert.strictEqual(st.total_bought, 10);
    assert.strictEqual(st.last_result.reason, 'OK');
    assert.strictEqual(st.last_result.bought, 10);
    assert.strictEqual(st.last_result.trade_index, 0);
    assert.ok(typeof st.last_result.ts === 'number');
  });

  await scenario('villager_trade_burst：count_cap 生效', async () => {
    const env = makeEnv({ emerald: 64 });
    const h = createVillagerTradeHandlers(env.bot, {});
    const r = await h.methods.villager_trade_burst({ count_cap: 5 });
    assert.strictEqual(r.ok, true); assert.strictEqual(r.bought, 5);
    assert.strictEqual(env.state.tradeCalls[0].n, 5);
  });

  await scenario('villager_trade_burst：L-8 双输入 trade 按 inputItem2 库存 clamp', async () => {
    const env = makeEnv({ emerald: 64, trades: [mkTrade({ inputItem2: { name: 'diamond', count: 2 } })] });
    env.bot.inventory.items = () => {
      const list = [{ name: 'emerald', count: env.state.emerald }];
      if (env.state.lapis > 0) list.push({ name: 'lapis_lazuli', count: env.state.lapis });
      list.push({ name: 'diamond', count: 5 });
      return list;
    };
    const h = createVillagerTradeHandlers(env.bot, {});
    const r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.ok, true, JSON.stringify(r));
    assert.strictEqual(env.state.tradeCalls[0].n, 2, '5 钻石 / 每次 2 个 → 最多 2 次');
    assert.strictEqual(r.bought, 2);

    // 第二输入不够 → MISSING_INPUT2，不调 trade（不再 over-plan 后才知道）
    const env2 = makeEnv({ emerald: 64, trades: [mkTrade({ inputItem2: { name: 'diamond', count: 2 } })] });
    const h2 = createVillagerTradeHandlers(env2.bot, {});
    const r2 = await h2.methods.villager_trade_burst({});
    assert.strictEqual(r2.ok, false);
    assert.strictEqual(r2.reason, 'MISSING_INPUT2');
    assert.strictEqual(env2.state.tradeCalls.length, 0, '第二输入不够时不应调 trade');
  });

  await scenario('villager_trade_burst：L-11 count_cap=0 报 COUNT_CAP 不是 SOLD_OUT', async () => {
    const env = makeEnv({ emerald: 64 });
    const h = createVillagerTradeHandlers(env.bot, {});
    const r = await h.methods.villager_trade_burst({ count_cap: 0 });
    assert.strictEqual(r.ok, false);
    assert.strictEqual(r.reason, 'COUNT_CAP');
    assert.strictEqual(env.state.tradeCalls.length, 0);
  });

  await scenario('villager_trade_burst：dry_run 只算不买', async () => {
    const env = makeEnv({ emerald: 10 });
    const h = createVillagerTradeHandlers(env.bot, {});
    const r = await h.methods.villager_trade_burst({ dry_run: true });
    assert.strictEqual(r.ok, true);
    assert.strictEqual(r.reason, 'DRY_RUN');
    assert.strictEqual(r.would_buy, 10);
    assert.strictEqual(r.bought, 0);
    assert.strictEqual(env.state.tradeCalls.length, 0, 'dry_run 不能真调 trade');
    assert.strictEqual(env.state.closed, 1, 'dry_run 也要关窗');
  });

  // ───────────────────────── burst: 早退分支 ─────────────────────────
  await scenario('villager_trade_burst：WINDOW_BUSY / NO_VILLAGER（不误关别人的窗口）', async () => {
    const env = makeEnv();
    let otherClosed = 0;
    const otherWindow = { close() { otherClosed++; } };
    env.bot.currentWindow = otherWindow;
    let h = createVillagerTradeHandlers(env.bot, {});
    let r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.ok, false); assert.strictEqual(r.reason, 'WINDOW_BUSY');
    assert.strictEqual(env.state.openCalls, 0);
    assert.strictEqual(otherClosed, 0, 'WINDOW_BUSY 绝不能 close 别人的 currentWindow');
    assert.strictEqual(env.bot.currentWindow, otherWindow, 'WINDOW_BUSY 后 currentWindow 应原样保留');
    assert.strictEqual(h.methods.villager_trade_state().last_result, null, 'L-9: WINDOW_BUSY 不写 last_result');

    const env2 = makeEnv({ withVillager: false });
    h = createVillagerTradeHandlers(env2.bot, {});
    r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.reason, 'NO_VILLAGER');
    assert.strictEqual(h.methods.villager_trade_state().last_result, null, 'L-9: NO_VILLAGER 不写 last_result');
  });

  await scenario('villager_trade_burst：NO_LAPIS_TRADE / SOLD_OUT / PRICE_TOO_HIGH / EMERALD_SHORT', async () => {
    // NO_LAPIS_TRADE：只有钻石交易
    let env = makeEnv({ trades: [mkTrade({ outputItem: { name: 'diamond', count: 1 } })] });
    let h = createVillagerTradeHandlers(env.bot, {});
    let r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.ok, false); assert.strictEqual(r.reason, 'NO_LAPIS_TRADE');
    assert.strictEqual(env.state.closed, 1, 'NO_LAPIS_TRADE 也要关窗');

    // SOLD_OUT：卖完
    env = makeEnv({ trades: [mkTrade({ nbTradeUses: 12, maximumNbTradeUses: 12 })] });
    h = createVillagerTradeHandlers(env.bot, {});
    r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.reason, 'SOLD_OUT');

    // PRICE_TOO_HIGH：价格高于 max_price
    env = makeEnv({ trades: [mkTrade({ price: 5 })] });
    h = createVillagerTradeHandlers(env.bot, {});
    r = await h.methods.villager_trade_burst({ max_price: 3 });
    assert.strictEqual(r.reason, 'PRICE_TOO_HIGH');
    assert.strictEqual(r.price, 5);
    assert.strictEqual(env.state.tradeCalls.length, 0);

    // EMERALD_SHORT：绿宝石 0
    env = makeEnv({ emerald: 0 });
    h = createVillagerTradeHandlers(env.bot, {});
    r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.reason, 'EMERALD_SHORT');
    assert.strictEqual(env.state.tradeCalls.length, 0);
  });

  await scenario('villager_trade_burst：OPEN_TIMEOUT / OPEN_FAILED', async () => {
    let env = makeEnv();
    env.bot.openVillager = () => new Promise(() => {});
    let h = createVillagerTradeHandlers(env.bot, {});
    let t0 = Date.now();
    let r = await h.methods.villager_trade_burst({ open_timeout_ms: 30 });
    assert.strictEqual(r.ok, false); assert.strictEqual(r.reason, 'OPEN_TIMEOUT');
    assert.ok(Date.now() - t0 < 500, 'OPEN_TIMEOUT 应及时返回');
    assert.strictEqual(env.bot.currentWindow, null, '超时后不能留窗口');

    env = makeEnv();
    env.bot.openVillager = () => { throw new Error('open boom'); };
    h = createVillagerTradeHandlers(env.bot, {});
    r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.reason, 'OPEN_FAILED');
    assert.ok(String(r.error).includes('open boom'));
  });

  await scenario('villager_trade_burst：BURST_TIMEOUT / 交易抛错归类 / EXCEPTION', async () => {
    // BURST_TIMEOUT：trade 永不返回
    let env = makeEnv();
    env.villager.trade = async () => new Promise(() => {});
    let h = createVillagerTradeHandlers(env.bot, {});
    let r = await h.methods.villager_trade_burst({ burst_timeout_ms: 30 });
    assert.strictEqual(r.ok, false); assert.strictEqual(r.reason, 'BURST_TIMEOUT');
    assert.strictEqual(env.state.closed, 1, 'BURST_TIMEOUT 也要 finally 关窗');

    // BURST_TIMEOUT 且本地 nbTradeUses 虚高（本地 ++ 但服务端未确认）→ bought 按背包差值交叉核对为 0
    env = makeEnv({ emerald: 10 });
    env.villager.trade = async () => { env.trades[0].nbTradeUses += 3; return new Promise(() => {}); };
    h = createVillagerTradeHandlers(env.bot, {});
    r = await h.methods.villager_trade_burst({ burst_timeout_ms: 30 });
    assert.strictEqual(r.reason, 'BURST_TIMEOUT');
    assert.strictEqual(r.uses_after, 0, '早退时 uses_after 以背包实读为准（本地虚高回正为 uses_before+bought）');
    assert.strictEqual(r.bought, 0, '本地 nbTradeUses 虚增不算 bought（背包差值交叉核对）');
    assert.strictEqual(r.ok, false, 'bought=0 仍 ok:false');

    // BURST_TIMEOUT 但确实买到了 2 个（emerald -2 / lapis +2）→ bought 2
    env = makeEnv({ emerald: 10 });
    env.villager.trade = async () => {
      env.trades[0].nbTradeUses += 2; env.state.emerald -= 2; env.state.lapis += 2;
      return new Promise(() => {});
    };
    h = createVillagerTradeHandlers(env.bot, {});
    r = await h.methods.villager_trade_burst({ burst_timeout_ms: 30 });
    assert.strictEqual(r.reason, 'BURST_TIMEOUT');
    assert.strictEqual(r.bought, 2);
    assert.strictEqual(r.ok, true, 'bought>0 → ok:true（M-1 同类）');
    assert.strictEqual(r.partial, true);

    // 交易抛 Not enough item 1 → EMERALD_SHORT
    env = makeEnv();
    env.villager.trade = async () => { throw new Error('Not enough item 1 to trade'); };
    h = createVillagerTradeHandlers(env.bot, {});
    r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.reason, 'EMERALD_SHORT');

    // 交易抛全 → INVENTORY_FULL
    env = makeEnv();
    env.villager.trade = async () => { throw new Error('destination full'); };
    h = createVillagerTradeHandlers(env.bot, {});
    r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.reason, 'INVENTORY_FULL');

    // 窗口被服务端先关（currentWindow 空 + 普通报错）→ WINDOW_CLOSED_EARLY
    env = makeEnv();
    env.villager.trade = async () => {
      env.bot.currentWindow = null;
      throw new Error('unexpected');
    };
    h = createVillagerTradeHandlers(env.bot, {});
    r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.reason, 'WINDOW_CLOSED_EARLY');

    // 其它异常 → EXCEPTION（不抛出）
    env = makeEnv();
    Object.defineProperty(env.bot, 'entities', { get() { throw new Error('entities boom'); }, configurable: true });
    h = createVillagerTradeHandlers(env.bot, {});
    r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.ok, false); assert.strictEqual(r.reason, 'EXCEPTION');
    assert.ok(String(r.error).includes('entities boom'));
  });

  await scenario('D4：早退快照滞后 —— timeout 后在途交易落地，poll 后 bought 应为 2', async () => {
    // 模拟 2026-12-18 测试服实测：race 返回瞬间快照只到 1 笔，~45ms 后那笔在途 click 才落地。
    const env = makeEnv({ emerald: 10 });
    env.villager.trade = async () => {
      setTimeout(() => {
        env.trades[0].nbTradeUses = 2;
        env.state.emerald = 8;
        env.state.lapis = 2;
      }, 45);
      return new Promise(() => {});
    };
    const h = createVillagerTradeHandlers(env.bot, {});
    const r = await h.methods.villager_trade_burst({ burst_timeout_ms: 30 });
    assert.strictEqual(r.reason, 'BURST_TIMEOUT');
    assert.strictEqual(r.bought, 2, 'poll 到稳定后应读到在途落地的第 2 笔（bought=2）');
    assert.strictEqual(r.emerald_after, 8);
    assert.strictEqual(r.uses_after, 2);
  });

  await scenario('villager_trade_burst：lastVillagerId 去重，离开后解除', async () => {
    const env = makeEnv({ emerald: 10 });
    const h = createVillagerTradeHandlers(env.bot, {});
    let r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.ok, true);
    assert.strictEqual(env.state.openCalls, 1);

    // 同村民仍在半径内 → DEDUP_SKIP，不重复开窗
    r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.ok, false); assert.strictEqual(r.reason, 'DEDUP_SKIP');
    assert.strictEqual(env.state.openCalls, 1, '去重命中时不能再次 openVillager');
    assert.strictEqual(env.state.tradeCalls.length, 1);
    assert.strictEqual(h.methods.villager_trade_state().last_result.reason, 'OK', 'L-9: DEDUP_SKIP 不应覆盖 last_result');

    // 走远（> radius+1）→ scan 清掉去重记忆
    env.bot.entity.position = { x: 100, y: 64, z: 0 };
    const sc = await h.methods.villager_trade_scan({ radius: 3 });
    assert.strictEqual(sc.found, false);
    assert.strictEqual(h.methods.villager_trade_state().last_villager_id, null);

    // 走回来 → 可以再次开窗（剩余 2 次，重新有绿宝石）
    env.state.emerald = 10;
    env.bot.entity.position = { x: 0, y: 64, z: 0 };
    r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.ok, true);
    assert.strictEqual(r.bought, 2, '剩余次数只剩 2');
    assert.strictEqual(env.state.openCalls, 2);
    assert.strictEqual(h.methods.villager_trade_state().total_bought, 12);
  });

  await scenario('villager_trade_state：in_vehicle / last_result 初值', async () => {
    const env = makeEnv({ withVillager: false });
    env.bot.vehicle = { id: 7 };
    const h = createVillagerTradeHandlers(env.bot, {});
    const st = h.methods.villager_trade_state();
    assert.strictEqual(st.ok, true);
    assert.strictEqual(st.total_bought, 0);
    assert.strictEqual(st.total_dropped, 0);
    assert.strictEqual(st.last_result, null);
    assert.strictEqual(st.in_vehicle, true);
    const sc = await h.methods.villager_trade_scan({});
    assert.strictEqual(sc.in_vehicle, true);
  });

  await scenario('26.3 实体 id 错位：villager 143 / minecart 86 / openVillager assert pin', async () => {
    const reg263 = JSON.parse(JSON.stringify(REG));
    reg263.version = { minecraftVersion: '26.3' };
    reg263.entitiesByName.villager.id = 139;  // registry 说 139，服务端实际 143（Phase0 实测）
    reg263.entitiesByName.minecart.id = 85;   // registry 说 85，服务端实际 86
    const env = makeEnv({ emerald: 10 });
    env.bot.registry = reg263;
    env.villager.entityType = 143;

    // 模拟 mineflayer openVillager 的 assert：entityType === registry id(139) 才能过
    const origOpen = env.bot.openVillager;
    env.bot.openVillager = async (v) => {
      assert.strictEqual(v.entityType, 139, 'openVillager assert 需要 entityType pin 成 registry id 139');
      return origOpen(v);
    };

    const h = createVillagerTradeHandlers(env.bot, {});
    // L-1：26.3 的旧 data-id 139 是 trident / 85 是 marker —— 不能误判成 villager/minecart
    env.bot.entities[888] = { id: 888, entityType: 139, position: { x: 0, y: 64, z: 0.5 }, name: 'villager' };
    const sc = await h.methods.villager_trade_scan({ radius: 3 });
    assert.strictEqual(sc.found, true, '26.3 应按实测别名 143 找到 villager');
    assert.strictEqual(sc.villager.id, env.villager.id, '旧 id 139 的实体不能当 villager');

    const r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.ok, true, JSON.stringify(r));
    assert.strictEqual(r.bought, 10);
    assert.strictEqual(env.villager.entityType, 143, 'finally 要把临时 pin 的 entityType 还原');

    // minecart 实测 id 86
    env.bot.entities[778] = { id: 778, entityType: 85, position: { x: 0, y: 64, z: 0.5 }, name: 'minecart' };
    env.bot.entities[777] = { id: 777, entityType: 86, position: { x: 0, y: 64, z: 1 } };
    const mr = await h.methods.villager_mount_nearest_minecart({ radius: 3 });
    assert.strictEqual(mr.ok, true, JSON.stringify(mr));
    assert.strictEqual(mr.vehicle_id, 777, '旧 id 85(marker) 不能当 minecart');
  });

  await scenario('26.3 兼容：villager metadata 兜底 / 窗口 slots 计数 / trade_list 重发重读', async () => {
    // ① metadata 兜底识别（entityType 名字都不对时）
    const envMeta = makeEnv();
    envMeta.villager.entityType = 999;
    envMeta.villager.metadata = { 19: { villagerType: 2, villagerProfession: 4, level: 2 } }; // mineflayer 里是普通对象
    const hMeta = createVillagerTradeHandlers(envMeta.bot, {});
    const sm = await hMeta.methods.villager_trade_scan({ radius: 3 });
    assert.strictEqual(sm.found, true, '应能靠 metadata.villagerProfession 认出 villager');

    // ② 窗口打开期间 bot.inventory 是旧快照 → 必须从窗口 slots 计 after
    const env2 = makeEnv({ emerald: 5 });
    env2.villager.slots = [{ name: 'emerald', count: 5 }, null, null];
    env2.villager.trade = async (i, n) => {
      env2.trades[0].nbTradeUses += n;
      env2.villager.slots[0].count -= n;
      env2.villager.slots.push({ name: 'lapis_lazuli', count: n });
    };
    const h2 = createVillagerTradeHandlers(env2.bot, {});
    const r2 = await h2.methods.villager_trade_burst({});
    assert.strictEqual(r2.ok, true, JSON.stringify(r2));
    assert.strictEqual(r2.bought, 5, '应从窗口 slots 读到 emerald 5→0 / lapis 0→5');
    assert.strictEqual(r2.emerald_after, 0);
    assert.strictEqual(r2.uses_after, 5);

    // ③ 交易后服务端重发 trade_list → villager.trades 换成新对象 → uses_after 要重读
    const env3 = makeEnv({ emerald: 10 });
    const oldTrade = env3.trades[0];
    env3.villager.trade = async (i, n) => {
      env3.state.emerald -= n;
      env3.state.lapis += n;
      env3.villager.trades = [Object.assign({}, oldTrade, { nbTradeUses: (oldTrade.nbTradeUses || 0) + n })];
      // 故意不改 oldTrade.nbTradeUses（旧引用是 stale 的）
    };
    const h3 = createVillagerTradeHandlers(env3.bot, {});
    const r3 = await h3.methods.villager_trade_burst({});
    assert.strictEqual(r3.ok, true, JSON.stringify(r3));
    assert.strictEqual(r3.uses_after, 10, 'uses_after 要从新的 villager.trades[tradeIndex] 重读');
    assert.strictEqual(r3.bought, 10);
  });

  await scenario('骑矿车：距离判断用 bot.vehicle.position（bot.entity.position 不更新）', async () => {
    const env = makeEnv({ emerald: 10 });
    env.bot.entity.position = { x: 0, y: 64, z: 100 }; // 假死的旧位置（shouldUsePhysics=false）
    env.bot.vehicle = { id: 55, position: { x: 0, y: 64, z: 1 } };
    const h = createVillagerTradeHandlers(env.bot, {});
    const sc = await h.methods.villager_trade_scan({ radius: 3 });
    assert.strictEqual(sc.found, true, '应用 vehicle.position 找村民（entity.position 在 100 外）');
    assert.ok(Math.abs(sc.villager.distance - 1) < 1e-6);
    const r = await h.methods.villager_trade_burst({});
    assert.strictEqual(r.ok, true, JSON.stringify(r));
    assert.strictEqual(r.bought, 10);
  });

  await scenario('entityMoved 近距缓存（M-3/N-1）：距离≤radius 才 found / 远了 false / TTL / already_tried', async () => {
    // ① 正向：entityMoved 记录后，正常 find 不到（把 entityType 改成 999 绕开 isEntityType）→ 仍可 via entityMoved found
    const env = makeEnv({ emerald: 10 });
    const onMap = {};
    let removedEvt = null; let removedFn = null;
    env.bot.on = (ev, fn) => { onMap[ev] = fn; };
    env.bot.removeListener = (ev, fn) => { removedEvt = ev; removedFn = fn; };
    env.villager.position = { x: 0, y: 64, z: 2.9 };
    const h = createVillagerTradeHandlers(env.bot, {});
    assert.ok(typeof onMap.entityMoved === 'function', '应挂 entityMoved 监听');

    onMap.entityMoved(env.villager); // 距离 2.9 <=3.0 → 记 recentSighting
    env.villager.entityType = 999;   // 让 findNearestEntity 认不出（isEntityType false），只走 sighting 兜底
    const sc = await h.methods.villager_trade_scan({ radius: 3 });
    assert.strictEqual(sc.found, true, '应靠 entityMoved 缓存 found');
    assert.strictEqual(sc.via, 'entityMoved');
    assert.ok(sc.villager.distance <= 3, 'N-1: sighting 必须当前距离 <= radius');
    assert.strictEqual(sc.already_tried, false);

    const r = await h.methods.villager_trade_burst({ radius: 3 });
    assert.strictEqual(r.ok, true, JSON.stringify(r));
    assert.strictEqual(r.bought, 10);

    h.cleanup();
    assert.strictEqual(removedEvt, 'entityMoved');
    assert.strictEqual(typeof removedFn, 'function');

    // ② N-1 回归：成功 burst 后走到 8m、TTL 内旧 sighting → scan 必须 found:false、不产生第二次 burst
    const envN = makeEnv({ emerald: 10 });
    const mapN = {};
    envN.bot.on = (ev, fn) => { mapN[ev] = fn; };
    envN.bot.removeListener = () => {};
    envN.villager.position = { x: 0, y: 64, z: 2.9 };
    const hN = createVillagerTradeHandlers(envN.bot, {});
    mapN.entityMoved(envN.villager);
    const rN1 = await hN.methods.villager_trade_burst({ radius: 3 });
    assert.strictEqual(rN1.ok, true, JSON.stringify(rN1));
    assert.strictEqual(envN.state.openCalls, 1);
    // 模拟「旧 sighting 仍在 TTL 内」：成功后又来一条 <=3.0 的 entityMoved，然后车跳到 8m 外
    envN.villager.position = { x: 0, y: 64, z: 2.9 };
    envN.villager.entityType = 10;
    mapN.entityMoved(envN.villager);
    envN.bot.vehicle = { id: 55, position: { x: 0, y: 64, z: 10.9 } }; // 距村民 8m
    const scN = await hN.methods.villager_trade_scan({ radius: 3 });
    assert.strictEqual(scN.found, false, 'N-1: 8m 外的旧 sighting 不能 found');
    const rN2 = await hN.methods.villager_trade_burst({ radius: 3 });
    assert.strictEqual(rN2.reason, 'NO_VILLAGER');
    assert.strictEqual(envN.state.openCalls, 1, 'N-1: 不能产生第二次 burst/openVillager');

    // ③ TTL 过期（>200ms）→ 不再兜底
    const env2 = makeEnv({ emerald: 10 });
    const map2 = {};
    env2.bot.on = (ev, fn) => { map2[ev] = fn; };
    env2.bot.removeListener = () => {};
    env2.villager.position = { x: 0, y: 64, z: 2.9 };
    const h2 = createVillagerTradeHandlers(env2.bot, {});
    map2.entityMoved(env2.villager);
    env2.villager.entityType = 999;
    const realNow = Date.now;
    Date.now = () => realNow() + 500;
    let sc2;
    try { sc2 = await h2.methods.villager_trade_scan({ radius: 3 }); } finally { Date.now = realNow; }
    assert.strictEqual(sc2.found, false, '>200ms 的 sighting 过期不应 found');

    // ④ sighting id === lastVillagerId → already_tried 要算 true（不被 clearDedupe 提前清掉误判）
    const env3 = makeEnv({ emerald: 10 });
    const map3 = {};
    env3.bot.on = (ev, fn) => { map3[ev] = fn; };
    env3.bot.removeListener = () => {};
    env3.villager.position = { x: 0, y: 64, z: 2.9 };
    const h3 = createVillagerTradeHandlers(env3.bot, {});
    map3.entityMoved(env3.villager);
    const r3 = await h3.methods.villager_trade_burst({ radius: 3 });
    assert.strictEqual(r3.ok, true, JSON.stringify(r3));
    // burst 之后 lastVillagerId===id；制造一条新的同一村民 sighting，再让 find 认不出
    env3.villager.entityType = 10;
    map3.entityMoved(env3.villager);
    env3.villager.entityType = 999;
    const sc3 = await h3.methods.villager_trade_scan({ radius: 3 });
    assert.strictEqual(sc3.found, true);
    assert.strictEqual(sc3.via, 'entityMoved');
    assert.strictEqual(sc3.already_tried, true, 'sighting id === lastVillagerId 要 already_tried:true');
  });

  await scenario('OPEN_TIMEOUT 归属校验：只关 minecraft:merchant 窗，不误关别人的窗口', async () => {
    // ① 等待期间 currentWindow 是别的类型（chest）→ 不能关
    const env = makeEnv();
    let chestClosed = 0;
    const chestWin = { type: 'minecraft:chest', close() { chestClosed++; } };
    env.bot.openVillager = () => { env.bot.currentWindow = chestWin; return new Promise(() => {}); };
    const h = createVillagerTradeHandlers(env.bot, {});
    let r = await h.methods.villager_trade_burst({ open_timeout_ms: 30 });
    assert.strictEqual(r.reason, 'OPEN_TIMEOUT');
    assert.strictEqual(chestClosed, 0, '不能关别家的 chest 窗口');
    assert.strictEqual(env.bot.currentWindow, chestWin);

    // ② 等待期间 currentWindow 是 merchant 窗 → 可以关
    const env2 = makeEnv();
    let merClosed = 0;
    const merWin = { type: 'minecraft:merchant', close() { merClosed++; env2.bot.currentWindow = null; } };
    env2.bot.openVillager = () => { env2.bot.currentWindow = merWin; return new Promise(() => {}); };
    const h2 = createVillagerTradeHandlers(env2.bot, {});
    r = await h2.methods.villager_trade_burst({ open_timeout_ms: 30 });
    assert.strictEqual(r.reason, 'OPEN_TIMEOUT');
    assert.strictEqual(merClosed, 1, '迟到的 merchant 窗可以关');

    // ③ armLateWindowClose 的 windowOpen 监听也只认 merchant
    const env3 = makeEnv();
    let lateCb = null;
    env3.bot.once = (ev, fn) => { if (ev === 'windowOpen') lateCb = fn; };
    env3.bot.removeListener = () => {};
    env3.bot.openVillager = () => new Promise(() => {});
    const h3 = createVillagerTradeHandlers(env3.bot, {});
    r = await h3.methods.villager_trade_burst({ open_timeout_ms: 30 });
    assert.strictEqual(r.reason, 'OPEN_TIMEOUT');
    assert.ok(typeof lateCb === 'function', '应挂了 windowOpen 一次性监听');
    let lateChestClosed = 0; let lateMerClosed = 0;
    lateCb({ type: 'minecraft:chest', close() { lateChestClosed++; } });
    lateCb({ type: 'minecraft:merchant', close() { lateMerClosed++; } });
    assert.strictEqual(lateChestClosed, 0, '迟到的 chest 窗不能关');
    assert.strictEqual(lateMerClosed, 1, '迟到的 merchant 窗应关');
  });

  await scenario('窗口提前关：windowClose 事件提前 break（WINDOW_CLOSED_EARLY，不用等满 timeout）', async () => {
    const env = makeEnv({ emerald: 10 });
    let winCloseCb = null;
    env.bot.once = (ev, fn) => { if (ev === 'windowClose') winCloseCb = fn; };
    env.bot.removeListener = () => {};
    env.villager.trade = async (i, n) => {
      // 抢到 3 笔后窗口被服务端关（模拟 Phase0 的移动窗口 ~540ms）
      env.trades[0].nbTradeUses += 3;
      env.state.emerald -= 3; env.state.lapis += 3;
      setTimeout(() => { if (winCloseCb) winCloseCb(env.villager); }, 20);
      return new Promise(() => {});
    };
    const h = createVillagerTradeHandlers(env.bot, {});
    const t0 = Date.now();
    const r = await h.methods.villager_trade_burst({ burst_timeout_ms: 1000 });
    assert.strictEqual(r.reason, 'WINDOW_CLOSED_EARLY');
    assert.strictEqual(r.bought, 3);
    assert.strictEqual(r.ok, true, 'M-1：bought>0 的 WINDOW_CLOSED_EARLY 要 ok:true');
    assert.strictEqual(r.partial, true);
    assert.ok(Date.now() - t0 < 500, 'windowClose 应提前 break，不等满 burst_timeout');

    // bought=0（窗口在成交前就关）仍 ok:false
    const env0 = makeEnv({ emerald: 10 });
    let winCloseCb0 = null;
    env0.bot.once = (ev, fn) => { if (ev === 'windowClose') winCloseCb0 = fn; };
    env0.bot.removeListener = () => {};
    env0.villager.trade = async () => {
      setTimeout(() => { if (winCloseCb0) winCloseCb0(env0.villager); }, 20);
      return new Promise(() => {});
    };
    const h0 = createVillagerTradeHandlers(env0.bot, {});
    const r0 = await h0.methods.villager_trade_burst({ burst_timeout_ms: 1000 });
    assert.strictEqual(r0.reason, 'WINDOW_CLOSED_EARLY');
    assert.strictEqual(r0.bought, 0);
    assert.strictEqual(r0.ok, false, 'bought=0 的 WINDOW_CLOSED_EARLY 仍 ok:false');
  });

  await scenario('L-12：OPEN_TIMEOUT 摘 gotTrades 监听 + 清迟到残留 merchant 窗', async () => {
    const env = makeEnv();
    env.bot.openVillager = () => new Promise(() => {});
    const gotTrades = function gotTrades() {};
    const other = function other() {};
    const bucket = { trade_list: [gotTrades, other], 'minecraft:trader_list': [], 'MC|TrList': [] };
    env.bot._client = {
      listeners: (evt) => (bucket[evt] || []).slice(),
      removeListener: (evt, fn) => { bucket[evt] = (bucket[evt] || []).filter((x) => x !== fn); },
    };
    const h = createVillagerTradeHandlers(env.bot, {});
    const r = await h.methods.villager_trade_burst({ open_timeout_ms: 30 });
    assert.strictEqual(r.reason, 'OPEN_TIMEOUT');
    assert.ok(!bucket.trade_list.includes(gotTrades), 'gotTrades 监听应在 OPEN_TIMEOUT 后摘掉');
    assert.ok(bucket.trade_list.includes(other), '不能误删别人的 trade_list 监听');

    // 模拟 >1.5s 才迟到、armLateWindowClose 已摘监听的 merchant 窗落在 bot.currentWindow
    let closed = 0;
    env.bot.currentWindow = { type: 'minecraft:merchant', close() { closed++; env.bot.currentWindow = null; } };
    await h.methods.villager_trade_scan({ radius: 3 });
    assert.strictEqual(closed, 1, '下一次 scan 应清掉残留 merchant 窗');
    assert.strictEqual(env.bot.currentWindow, null);
    const r2 = await h.methods.villager_trade_burst({});
    assert.notStrictEqual(r2.reason, 'WINDOW_BUSY', '清掉残留后不应再 WINDOW_BUSY');
  });

  await scenario('中-1：超时后底层 trade 的 putAway/clickWindow/transfer 被中止守卫拒绝（不碰玩家背包）', async () => {
    const env = makeEnv({ emerald: 64 });
    const calls = [];
    env.bot.putAway = async (slot) => { calls.push(['putAway', slot]); };
    env.bot.clickWindow = async (...args) => { calls.push(['clickWindow', ...args]); };
    env.bot.transfer = async () => { calls.push(['transfer']); };
    let abortHits = 0;
    let abortedErr = '';
    env.villager.trade = async () => {
      await sleep(5);
      await env.bot.transfer({}); // 超时前（窗口还开着）：守卫放行
      await sleep(60);            // 超过 burst_timeout=30ms（race 已返回、aborted 已置 true）
      for (const fn of [() => env.bot.transfer({}), () => env.bot.putAway(2), () => env.bot.clickWindow(2, 0, 1)]) {
        try { await fn(); } catch (e) { abortHits++; if (!abortedErr) abortedErr = String(e && e.message); }
      }
    };
    const h = createVillagerTradeHandlers(env.bot, {});
    const r = await h.methods.villager_trade_burst({ burst_timeout_ms: 30 });
    assert.strictEqual(r.reason, 'BURST_TIMEOUT');
    await sleep(120);
    assert.deepStrictEqual(calls, [['transfer']], '超时后不能再打到 putAway/clickWindow/transfer 原函数');
    assert.strictEqual(abortHits, 3, '超时后三个入口都应被守卫 reject');
    assert.ok(abortedErr.includes('TRADE_ABORTED'), '应看到 TRADE_ABORTED: ' + abortedErr);

    // 不在 trade 异步链里的其它调用不受守卫影响（getStore() 为空 → 原样放行）
    calls.length = 0;
    await env.bot.putAway(9);
    assert.deepStrictEqual(calls, [['putAway', 9]], '其它业务调用 putAway 不受影响');
  });

  await scenario('中-1：WINDOW_CLOSED_EARLY 后底层 trade 也被 abort（不再发 window_click）', async () => {
    const env = makeEnv({ emerald: 64 });
    const calls = [];
    env.bot.putAway = async (slot) => { calls.push(slot); };
    let winCloseCb = null;
    env.bot.once = (ev, fn) => { if (ev === 'windowClose') winCloseCb = fn; };
    env.bot.removeListener = () => {};
    let after = 0;
    env.villager.trade = async () => {
      await sleep(5);
      await env.bot.putAway(2); // 窗口还在 → 放行
      await sleep(20);
      if (winCloseCb) winCloseCb(env.villager); // → race 返回 windowClosed → finally 置 aborted
      await sleep(10);
      after++;
      await env.bot.putAway(2); // 应被守卫 reject
    };
    const h = createVillagerTradeHandlers(env.bot, {});
    const r = await h.methods.villager_trade_burst({ burst_timeout_ms: 1000 });
    assert.strictEqual(r.reason, 'WINDOW_CLOSED_EARLY');
    await sleep(60);
    assert.strictEqual(after, 1);
    assert.strictEqual(calls.length, 1, '只有窗口还开时 putAway 一次');
  });

  await scenario('QA Q-1：abort 后在途 transfer 内部 clickWindow 的 window_click 也被拦（_client.write 守卫）', async () => {
    const env = makeEnv({ emerald: 64 });
    const writes = [];
    env.bot._client = { write: (...args) => { writes.push(args[0]); } };
    env.bot.transfer = async () => {
      await sleep(5);
      env.bot._client.write('window_click', { slot: 0 });     // abort 前：照常
      await sleep(60);                                         // 超过 burst_timeout=30ms → aborted=true
      env.bot._client.write('window_click', { slot: 2 });     // abort 后：拦
      env.bot._client.write('transaction', { windowId: 0 });  // abort 后：拦
      env.bot._client.write('keep_alive', {});                 // 非窗口写包：仍放行
    };
    env.villager.trade = async () => { await env.bot.transfer({}); };
    const h = createVillagerTradeHandlers(env.bot, {});
    const r = await h.methods.villager_trade_burst({ burst_timeout_ms: 30 });
    assert.strictEqual(r.reason, 'BURST_TIMEOUT');
    await sleep(120);
    assert.deepStrictEqual(writes, ['window_click', 'keep_alive'],
      'abort 前 window_click 照常；abort 后 window_click/transaction 被 _client.write 守卫拦');
    assert.strictEqual(env.bot._client.write.__vtTradeGuardWrapped, true, 'write wrapper 只装一次');

    // 非 trade 上下文：_client.write 原样放行
    writes.length = 0;
    env.bot._client.write('window_click', { slot: 9 });
    assert.deepStrictEqual(writes, ['window_click']);
  });

  // ───────────────────────── auto_drop（待办 5）─────────────────────────
  await scenario('auto_drop：默认关不丢；开启后先关窗再整批丢出 + dropped/total_dropped/last_result', async () => {
    // 默认 auto_drop 关 → 绝不调 toss
    const offEnv = makeEnv({ emerald: 10 });
    const offH = createVillagerTradeHandlers(offEnv.bot, {});
    const offR = await offH.methods.villager_trade_burst({});
    assert.strictEqual(offR.ok, true);
    assert.strictEqual(offR.dropped, 0);
    assert.strictEqual(offEnv.state.tossCalls.length, 0, 'auto_drop 关 → 绝不调 toss');
    assert.strictEqual(offH.methods.villager_trade_state().total_dropped, 0);

    // 开启：先关窗（toss 时 currentWindow 已为 null）→ bot.toss(2, null, 10) → 背包清零
    const env = makeEnv({ emerald: 10 });
    const h = createVillagerTradeHandlers(env.bot, {});
    const r = await h.methods.villager_trade_burst({ auto_drop: true });
    assert.strictEqual(r.ok, true);
    assert.strictEqual(r.bought, 10);
    assert.strictEqual(r.dropped, 10);
    assert.strictEqual(r.drop_error, undefined, '成功时不能带 drop_error');
    assert.strictEqual(env.state.tossCalls.length, 1);
    assert.deepStrictEqual(env.state.tossCalls[0], { itemType: 2, metadata: null, count: 10, windowOpen: false });
    assert.strictEqual(env.state.lapis, 0, '整批丢出后背包青金石应为 0');
    assert.strictEqual(env.state.closed, 1, 'auto_drop 已提前关窗 → finally 不重复关');
    const st = h.methods.villager_trade_state();
    assert.strictEqual(st.total_dropped, 10);
    assert.strictEqual(st.last_result.dropped, 10);
    assert.strictEqual(st.last_result.drop_error, undefined);

    // 「整批持有量」：背包原有 5 个青金石 → 交易 +10 → 15 全丢（不是只丢 bought）
    const env2 = makeEnv({ emerald: 10, lapis: 5 });
    const h2 = createVillagerTradeHandlers(env2.bot, {});
    const r2 = await h2.methods.villager_trade_burst({ auto_drop: true });
    assert.strictEqual(r2.bought, 10);
    assert.strictEqual(r2.dropped, 15, '应丢出背包里该物品的全部持有量');
    assert.strictEqual(env2.state.tossCalls[0].count, 15);
    assert.strictEqual(env2.state.lapis, 0);
  });

  await scenario('auto_drop：丢出失败只记 drop_error，不把 trade 的 bought 改判失败', async () => {
    const env = makeEnv({ emerald: 10 });
    env.bot.toss = async () => { throw new Error('toss boom'); };
    const h = createVillagerTradeHandlers(env.bot, {});
    const r = await h.methods.villager_trade_burst({ auto_drop: true });
    assert.strictEqual(r.ok, true, '丢出失败不能把 trade 的 ok 改判 false');
    assert.strictEqual(r.bought, 10);
    assert.strictEqual(r.dropped, 0);
    assert.ok(String(r.drop_error).includes('toss boom'));
    const st = h.methods.villager_trade_state();
    assert.strictEqual(st.total_dropped, 0);
    assert.ok(String(st.last_result.drop_error).includes('toss boom'));

    // bot.toss 不存在（老/假 bot）→ guard 兜底成 drop_error，不抛崩
    const env2 = makeEnv({ emerald: 10 });
    delete env2.bot.toss;
    const h2 = createVillagerTradeHandlers(env2.bot, {});
    const r2 = await h2.methods.villager_trade_burst({ auto_drop: true });
    assert.strictEqual(r2.ok, true);
    assert.strictEqual(r2.bought, 10);
    assert.strictEqual(r2.dropped, 0);
    assert.ok(String(r2.drop_error).includes('bot.toss 不可用'));
  });

  await scenario('auto_drop：WINDOW_CLOSED_EARLY 的 bought>0 早退路径也要丢', async () => {
    const env = makeEnv({ emerald: 10 });
    let winCloseCb = null;
    env.bot.once = (ev, fn) => { if (ev === 'windowClose') winCloseCb = fn; };
    env.bot.removeListener = () => {};
    env.villager.trade = async () => {
      env.trades[0].nbTradeUses += 3;
      env.state.emerald -= 3; env.state.lapis += 3;
      setTimeout(() => { if (winCloseCb) winCloseCb(env.villager); }, 20);
      return new Promise(() => {});
    };
    const h = createVillagerTradeHandlers(env.bot, {});
    const r = await h.methods.villager_trade_burst({ burst_timeout_ms: 1000, auto_drop: true });
    assert.strictEqual(r.reason, 'WINDOW_CLOSED_EARLY');
    assert.strictEqual(r.bought, 3);
    assert.strictEqual(r.ok, true);
    assert.strictEqual(r.dropped, 3);
    assert.deepStrictEqual(env.state.tossCalls.map((c) => c.count), [3]);
  });

  await scenario('auto_drop：BURST_TIMEOUT / trade 抛错 的 bought>0 早退路径也要丢', async () => {
    // BURST_TIMEOUT 但确实买到了 2 个
    let env = makeEnv({ emerald: 10 });
    env.villager.trade = async () => {
      env.trades[0].nbTradeUses += 2; env.state.emerald -= 2; env.state.lapis += 2;
      return new Promise(() => {});
    };
    let h = createVillagerTradeHandlers(env.bot, {});
    let r = await h.methods.villager_trade_burst({ burst_timeout_ms: 30, auto_drop: true });
    assert.strictEqual(r.reason, 'BURST_TIMEOUT');
    assert.strictEqual(r.bought, 2);
    assert.strictEqual(r.dropped, 2);

    // trade 抛错但 bought>0（已成交 2）
    env = makeEnv({ emerald: 10 });
    env.villager.trade = async () => {
      env.trades[0].nbTradeUses += 2; env.state.emerald -= 2; env.state.lapis += 2;
      throw new Error('unexpected boom');
    };
    h = createVillagerTradeHandlers(env.bot, {});
    r = await h.methods.villager_trade_burst({ auto_drop: true });
    assert.strictEqual(r.reason, 'TRADE_FAILED');
    assert.strictEqual(r.bought, 2);
    assert.strictEqual(r.dropped, 2);

    // bought=0 → 不丢
    env = makeEnv({ emerald: 10 });
    env.villager.trade = async () => { throw new Error('unexpected boom'); };
    h = createVillagerTradeHandlers(env.bot, {});
    r = await h.methods.villager_trade_burst({ auto_drop: true });
    assert.strictEqual(r.bought, 0);
    assert.strictEqual(r.dropped, 0);
    assert.strictEqual(env.state.tossCalls.length, 0, 'bought=0 不能丢');
  });

  const failed = results.filter((r) => !r.ok);
  console.log(`\n结果：${results.length - failed.length}/${results.length} 通过`);
  console.log(failed.length ? '存在失败 ❌' : '全部通过 ✅');
  process.exit(failed.length ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
