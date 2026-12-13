/**
 * sleep.js — 睡觉 handler（永昼：夜晚自动睡觉跳过黑夜，2026-08-16）
 *
 * 方法：
 *   get_time_status()                     → 世界时间/天气/维度/是否在睡
 *   find_bed({radius})                    → 找附近最近的床（findBlock）
 *   sleep_at({x, y, z, timeout_ms})       → 走到睡觉点的床旁并睡觉（等 sleep 事件）
 *   wake_up()                             → 手动唤醒
 *
 * 事件（broadcast）：
 *   sleep_state {is_sleeping, time_of_day, dimension, position, event}
 *     — bot 入睡（event=sleep）/ 醒来（event=wake）时推送，供前端/插件实时感知。
 *
 * 说明：
 * - mineflayer 内置 bed.js（node_modules/mineflayer/lib/plugins/bed.js）提供
 *   bot.sleep()/bot.wake()/bot.isABed()，要求：夜晚（timeOfDay 12541~23458）或雷暴、
 *   床 2 格点击范围内、未占用、附近无怪物（creative 除外）、仅主世界。
 * - bot.time 由 time.js 维护（timeOfDay 0~24000 / isDay / day / doDaylightCycle），
 *   「感知世界时间」完全可行。
 */
const { Vec3 } = require('vec3');
const { GoalNear } = require('mineflayer-pathfinder').goals;
const { pathTo } = require('../baritone-path/pathfinder');

/**
 * @param {import('mineflayer').Bot} bot
 * @param {{broadcast?: Function, createEvent?: Function}} ctx
 * @returns {object}
 */
function createSleepHandlers(bot, ctx = {}) {
  const { broadcast = null, createEvent = null } = ctx;

  // ── 2026-08-18 根治：修正 bot.time.timeOfDay 本身 ──
  // mineflayer time 插件在 'time' 事件里 `timeOfDay % 24000` 不做负数归一化 →
  // 服务器 timeOfDay(long) 溢出为负时 bot.time.timeOfDay 为负（实测 -4060）→
  // mineflayer bed.js 的 bot.sleep() 内部检查 `timeOfDay 12541~23458` 恒 False
  // → 「sleep_error: it's not night and it's not a thunderstorm」睡觉失败。
  // 这里注册监听覆盖为归一化值（mineflayer 先注册先更新，我们后注册覆盖）。
  // ⚠️ 2026-08-18 二次修复：26.1 协议 timeOfDay 是 BigInt（long）——
  // `typeof pkt.timeOfDay === 'number'` 恒 False → 修正从未生效！
  // 用 Number() 统一转 number 再归一化。
  // ⚠️ 2026-08-19 三次修复：26.1 协议 packet_update_time 包已改为
  // { age:i64, clockUpdates:[{id,totalTicks(varlong),partialTick(f32),rate(f32)}] }
  // ——**没有 time/tickDayTime 字段**！mineflayer time.js 读 packet.time 为
  // undefined → 解析崩溃/错误 → bot.time 时间与实际服务器不符（实测 day=-77952）。
  // 修复：监听 'update_time'（26.1 真实事件名，此前监听 'time' 永不触发），
  // 从 clockUpdates 提取世界时钟（id=0）的 totalTicks 计算 timeOfDay。
  try {
    if (bot._client && typeof bot._client.on === 'function') {
      // 26.1：clockUpdates 数组（新格式）
      bot._client.on('update_time', (pkt) => {
        try {
          if (pkt && Array.isArray(pkt.clockUpdates) && bot.time) {
            // 2026-12-10：移除逐包诊断日志（服务器 update_time 高频下发会刷屏）；时间修正逻辑保留
            // 世界时钟：优先 id=0，否则第一个
            const clock = pkt.clockUpdates.find(c => c.id === 0) || pkt.clockUpdates[0];
            if (clock && clock.totalTicks != null) {
              let tt;
              try {
                tt = typeof clock.totalTicks === 'bigint' ? clock.totalTicks : BigInt(clock.totalTicks);
              } catch (e) { tt = 0n; }
              let tod = Number(tt % 24000n);
              if (tod < 0) tod += 24000;
              if (bot.time.timeOfDay !== tod) {
                bot.time.timeOfDay = tod;
                bot.time.bigTime = tt;
                bot.time.time = Number(tt);
                bot.time.day = Number(tt / 24000n);
                bot.time.isDay = tod < 13000;
                bot.time.moonPhase = Number((tt / 24000n) % 8n);
                bot.time.doDaylightCycle = true;
              }
            }
          }
        } catch (e) { console.log(`[update_time] parse err: ${e.message}`); }
      });
      // 兼容老协议（1.21.x）：保留 'time' 事件监听（timeOfDay 字段）
      bot._client.on('time', (pkt) => {
        try {
          if (pkt && pkt.timeOfDay != null && bot.time) {
            const raw = typeof pkt.timeOfDay === 'bigint' ? Number(pkt.timeOfDay) : pkt.timeOfDay;
            if (typeof raw === 'number' && isFinite(raw)) {
              let v = raw % 24000;
              if (v < 0) v += 24000;
              if (bot.time.timeOfDay !== v) bot.time.timeOfDay = v;
            }
          }
        } catch (e) { /* 忽略单次修正失败 */ }
      });
    }
  } catch (e) { /* time 修正注册失败不影响其余功能 */ }

  // ── 入睡/醒来事件 → 广播（Python 插件决策 + 前端实时状态） ──
  function emitSleepState(extra = {}) {
    if (!broadcast || !createEvent) return;
    broadcast(createEvent('sleep_state', {
      is_sleeping: !!bot.isSleeping,
      time_of_day: bot.time ? bot.time.timeOfDay : null,
      dimension: bot.game?.dimension || 'unknown',
      position: bot.entity ? {
        x: Math.round(bot.entity.position.x * 100) / 100,
        y: Math.round(bot.entity.position.y * 100) / 100,
        z: Math.round(bot.entity.position.z * 100) / 100,
      } : null,
      ...extra,
    }));
  }
  bot.on('sleep', () => emitSleepState({ event: 'sleep' }));
  bot.on('wake', () => emitSleepState({ event: 'wake' }));

  // ── 世界时间/状态 ──
  // ⚠️ 2026-08-18 根因修复：服务器运行时间长，Time Update 包 timeOfDay(long)
  // 溢出为负数 → mineflayer `timeOfDay % 24000` 得到负值（实测 -4060）→
  // 夜晚判断（12542~23458）恒 False → 「晚上不睡觉」根因。归一化：
  //   tod = tod % 24000; if (tod < 0) tod += 24000
  // 真实值：-4060 → 19940（夜晚 19:53）。
  function normalizeTimeOfDay(tod) {
    // ⚠️ 2026-08-18：兼容 BigInt（26.1 协议 timeOfDay 为 long）
    if (typeof tod === 'bigint') tod = Number(tod);
    if (typeof tod !== 'number' || isNaN(tod)) return null;
    let v = tod % 24000;
    if (v < 0) v += 24000;
    return v;
  }

  // 2026-12-13 修复：bot.isSleeping 假阳性。
  // mineflayer 的 bot.isSleeping 仅由 entitySleep/entityWake 事件维护；天亮/服务器跳夜后
  // entityWake 事件可能丢失 → bot.isSleeping 卡在 true。随后 get_time_status 报
  // is_sleeping=true → auto_sleep 认为「已在睡」永远提前返回（且 sleep_at 直接 already_sleeping），
  // 导致「没在睡却显示睡觉中、永不自动睡觉」。
  // 交叉校验：只有「夜晚窗口内或雷暴」且「身边确实有床」才算真在睡；否则复位为 false。
  function correctSleepingState() {
    if (!bot.isSleeping) return false;
    const tod = normalizeTimeOfDay(bot.time ? bot.time.timeOfDay : null);
    const thunderstorm = bot.isRaining && (bot.thunderState > 0);
    const nightOk = thunderstorm || (tod !== null && tod >= 12541 && tod <= 23458);
    let bedNear = true;
    try {
      bedNear = !!bot.findBlock({ matching: (b) => bot.isABed(b), maxDistance: 4 });
    } catch (e) { bedNear = true; }
    if (!nightOk || !bedNear) {
      bot.isSleeping = false;   // 判定为已醒（假阳性），复位
      return true;
    }
    return false;
  }

  function get_time_status({} = {}) {
    correctSleepingState();  // 2026-12-13：返回前先校正 isSleeping 假阳性
    const t = bot.time || {};
    const tod = normalizeTimeOfDay(t.timeOfDay);
    return {
      success: true,
      time_of_day: tod,                        // 0~24000（0=6:00 日出）
      is_day: tod !== null ? (tod < 13000) : (t.isDay ?? null), // 修正后重算（原 t.isDay 可能基于负值错误）
      day: t.day ?? null,
      do_daylight_cycle: t.doDaylightCycle ?? null, // false=服务器锁时间，睡觉不会跳
      is_raining: !!bot.isRaining,
      thunder_state: bot.thunderState ?? 0,    // >0 且 isRaining = 雷暴（也可睡）
      dimension: bot.game?.dimension || 'unknown',
      is_sleeping: !!bot.isSleeping,
      position: bot.entity ? {
        x: Math.round(bot.entity.position.x * 100) / 100,
        y: Math.round(bot.entity.position.y * 100) / 100,
        z: Math.round(bot.entity.position.z * 100) / 100,
      } : null,
    };
  }

  // ── 找附近最近的床 ──
  function find_bed({ radius = 64 } = {}) {
    if (!bot.entity) return { success: false, reason: 'no_entity' };
    const r = Number(radius) || 64;
    let bed = null;
    try {
      bed = bot.findBlock({
        matching: (b) => bot.isABed(b),
        maxDistance: r,
      });
    } catch (err) {
      return { success: false, reason: 'find_block_error:' + err.message };
    }
    if (!bed) {
      return { success: true, found: false, radius: r };
    }
    const dist = bed.position.distanceTo(bot.entity.position);
    return {
      success: true,
      found: true,
      block: {
        x: bed.position.x,
        y: bed.position.y,
        z: bed.position.z,
        name: bed.name,
      },
      distance: Math.round(dist * 100) / 100,
    };
  }

  /**
   * 到睡觉点睡觉：睡觉点坐标 = 床的方块坐标。
   * 1) 在睡觉点附近（8 格）找床，找不到 → 明确失败（床未放置/被拆）
   * 2) 距离 >2.5 格先寻路（远用 baritone，近用 pathfinder GoalNear 2 格）
   * 3) bot.sleep(bed) 并等待 sleep 事件（内部 3s 超时）
   */
  async function sleep_at({ x, y, z, timeout_ms = 30000 } = {}) {
    if (!bot.entity) return { success: false, reason: 'no_entity' };
    correctSleepingState();  // 2026-12-13：先校正 isSleeping 假阳性，否则真入睡会被 already_sleeping 拦下
    if (bot.isSleeping) return { success: false, reason: 'already_sleeping' };

    // 1. 可睡条件预检（提前返回友好原因；bot.sleep 内部也会再查一次）
    // ⚠️ 2026-08-18：tod 用 normalizeTimeOfDay 归一化（服务器 long 溢出为负时
    // 负值判断恒 not_night → 睡觉永远失败；实测 -4060 → 19940 夜晚）。
    const thunderstorm = bot.isRaining && (bot.thunderState > 0);
    const tod = normalizeTimeOfDay(bot.time ? bot.time.timeOfDay : null);
    // ⚠️ 2026-08-18 二次修复：强制把 bot.time.timeOfDay 写为归一化正值——
    // mineflayer bed.js 内部用 bot.time.timeOfDay（可能 BigInt/负值）判断
    // isDay（<13000=白天）→ 负值/BigInt 会被误判为白天 → 睡觉永远失败。
    if (tod !== null && bot.time) bot.time.timeOfDay = tod;
    if (!thunderstorm && (tod === null || !(tod >= 12541 && tod <= 23458))) {
      return { success: false, reason: 'not_night', time_of_day: tod };
    }

    // 2. 睡觉点附近找床
    const point = new Vec3(Math.floor(Number(x) || 0), Math.floor(Number(y) || 0), Math.floor(Number(z) || 0));
    let bed = null;
    try {
      bed = bot.findBlock({
        matching: (b) => bot.isABed(b),
        maxDistance: 8,
        point,
      });
    } catch (err) {
      return { success: false, reason: 'find_block_error:' + err.message };
    }
    if (!bed) {
      return {
        success: false,
        reason: 'bed_not_found_at_point',
        point: { x: point.x, y: point.y, z: point.z },
      };
    }

    // 3. 走到床边（2 格内可点击；bed.js 点击范围 x/z ±2、y ±2）
    // 2026-08-18：寻路失败【重试一次】（Via 数据旧/首次规划不准，重试常成功）；
    // 近距离（≤32）优先 pathfinder GoalNear（baritone 在近距离反而易 timeout）。
    const dist = bot.entity.position.distanceTo(bed.position);
    if (dist > 2.5) {
      let moved = false;
      try {
        const tryMove = async () => {
          if (dist > 32) {
            // 远距离：baritone 移植寻路（支持爬升/跳跃/下降）
            const r = await pathTo(bot, bed.position.x, bed.position.y, bed.position.z, {
              maxOffset: 2,
              timeoutMs: Math.min(timeout_ms, 30000),
              onLog: (m) => console.log(`[sleep][baritone] ${m}`),
            });
            return !!r.success;
          }
          // 近距离：pathfinder GoalNear（2 格容差）
          return await new Promise((resolve) => {
            let done = false;
            let timer = null;
            const cleanup = () => {
              bot.removeListener('goal_reached', onGoal);
              bot.removeListener('path_stop', onStop);
              bot.removeListener('path_timeout', onTimeout);
              if (timer) clearTimeout(timer);
            };
            const finish = (ok) => {
              if (done) return;
              done = true;
              cleanup();
              resolve(ok);
            };
            const onGoal = () => finish(true);
            const onStop = () => finish(false);
            const onTimeout = () => finish(false);
            bot.once('goal_reached', onGoal);
            bot.once('path_stop', onStop);
            bot.once('path_timeout', onTimeout);
            timer = setTimeout(() => {
              try { bot.pathfinder.stop(); } catch (e) { /* ignore */ }
              finish(false);
            }, Math.min(timeout_ms, 15000));
            try {
              bot.pathfinder.setGoal(new GoalNear(bed.position.x, bed.position.y, bed.position.z, 2));
            } catch (e) {
              finish(false);
            }
          });
        };
        moved = await tryMove();
        if (!moved) {
          // 2026-08-18：首次失败重试一次（Via 数据旧/卡住自愈）
          moved = await tryMove();
        }
      } catch (err) {
        return { success: false, reason: 'path_error:' + err.message };
      }
      if (!moved) {
        return { success: false, reason: 'path_failed', target: { x: bed.position.x, y: bed.position.y, z: bed.position.z } };
      }
    }

    // 4. 睡觉：优先 activateBlock 右键床（绕过 mineflayer bed.js 的
    //    「it's not night」时间检查——bed.js 内部用 bot.time.timeOfDay 原始值，
    //    即使我们预检通过它也可能拒绝），再等 sleep 事件；失败回退 bot.sleep()。
    //    2026-08-18 修复：实测 19:06 出现 sleep_error: it's not night。
    const sleepByActivate = () => new Promise((resolve) => {
      let done = false;
      const finish = (ok, extra) => {
        if (done) return;
        done = true;
        bot.removeListener('sleep', onSleep);
        if (timer) clearTimeout(timer);
        resolve(ok ? { success: true, ...extra } : { success: false, ...extra });
      };
      const onSleep = () => finish(true, { reason: 'sleeping' });
      const timer = setTimeout(() => finish(false, { reason: 'sleep_timeout' }), 4000);
      bot.once('sleep', onSleep);
      bot.activateBlock(bed).catch(() => finish(false, { reason: 'activate_failed' }));
    });
    try {
      const rAct = await sleepByActivate();
      if (rAct.success) {
        return { success: true, reason: 'sleeping', method: 'activate',
                bed: { x: bed.position.x, y: bed.position.y, z: bed.position.z } };
      }
      // activateBlock 未入睡（可能已修正时间）→ 回退 bot.sleep()（含时间/怪物检查）
      try {
        await bot.sleep(bed);
        return { success: true, reason: 'sleeping', method: 'bot.sleep',
                bed: { x: bed.position.x, y: bed.position.y, z: bed.position.z } };
      } catch (err2) {
        return { success: false, reason: 'sleep_error:' + err2.message, method: 'bot.sleep' };
      }
    } catch (err) {
      // 常见失败：床被占用 / 附近有怪物 / 点击太远 / 点击被拒
      return { success: false, reason: 'sleep_error:' + err.message };
    }
  }

  // ── 与床交互一次（保存重生点；不检查昼夜，供白天手动触发，2026-12-14）──
  // 说明：原版服务器只有「夜晚成功入睡」才会写重生点；白天右键床通常只提示
  // "你现在不能休息"，并不会保存重生点。本方法只负责「走到床旁右键一次」，并如实
  // 返回当前是否白天（day_time），由调用方/用户判断服务器是否真的保存了重生点。
  async function interact_bed({ x, y, z, timeout_ms = 20000 } = {}) {
    if (!bot.entity) return { success: false, reason: 'no_entity' };
    const point = new Vec3(Math.floor(Number(x) || 0), Math.floor(Number(y) || 0), Math.floor(Number(z) || 0));
    let bed = null;
    try {
      bed = bot.findBlock({ matching: (b) => bot.isABed(b), maxDistance: 8, point });
    } catch (err) {
      return { success: false, reason: 'find_block_error:' + err.message };
    }
    if (!bed) {
      return {
        success: false, reason: 'bed_not_found_at_point',
        point: { x: point.x, y: point.y, z: point.z },
      };
    }
    // 走到床旁（2.5 格内可右键）
    const dist = bot.entity.position.distanceTo(bed.position);
    if (dist > 2.5) {
      let moved = false;
      try {
        if (dist > 32) {
          const r = await pathTo(bot, bed.position.x, bed.position.y, bed.position.z, {
            maxOffset: 2,
            timeoutMs: Math.min(timeout_ms, 30000),
            onLog: (m) => console.log(`[interact_bed][baritone] ${m}`),
          });
          moved = !!r.success;
        } else {
          moved = await new Promise((resolve) => {
            let done = false;
            let timer = null;
            const cleanup = () => {
              bot.removeListener('goal_reached', onGoal);
              bot.removeListener('path_stop', onStop);
              if (timer) clearTimeout(timer);
            };
            const finish = (ok) => { if (done) return; done = true; cleanup(); resolve(ok); };
            const onGoal = () => finish(true);
            const onStop = () => finish(false);
            bot.once('goal_reached', onGoal);
            bot.once('path_stop', onStop);
            timer = setTimeout(() => {
              try { bot.pathfinder.stop(); } catch (e) { /* ignore */ }
              finish(false);
            }, Math.min(timeout_ms, 15000));
            try {
              bot.pathfinder.setGoal(new GoalNear(bed.position.x, bed.position.y, bed.position.z, 2));
            } catch (e) { finish(false); }
          });
        }
      } catch (err) {
        return { success: false, reason: 'path_error:' + err.message };
      }
      if (!moved) {
        return {
          success: false, reason: 'path_failed',
          target: { x: bed.position.x, y: bed.position.y, z: bed.position.z },
        };
      }
    }
    // 右键床（activateBlock 直接发 use block，不触发 mineflayer 的夜晚预检）
    try {
      await bot.activateBlock(bed);
    } catch (err) {
      return {
        success: false, reason: 'interact_failed:' + err.message,
        bed: { x: bed.position.x, y: bed.position.y, z: bed.position.z },
      };
    }
    const tod = normalizeTimeOfDay(bot.time ? bot.time.timeOfDay : null);
    const thunderstorm = bot.isRaining && (bot.thunderState > 0);
    const dayTime = tod !== null && tod >= 0 && tod < 13000 && !thunderstorm;
    return {
      success: true,
      interacted: true,
      bed: { x: bed.position.x, y: bed.position.y, z: bed.position.z },
      time_of_day: tod,
      day_time: dayTime,
      // 诚实提示：原版白天右键床不会写重生点
      hint: dayTime
        ? '已与床交互；当前为白天，原版服务器不会保存重生点（需夜晚入睡，或用 /spawnpoint 命令）'
        : '已与床交互',
    };
  }

  // ── 手动唤醒 ──
  async function wake_up({} = {}) {
    if (!bot.isSleeping) return { success: false, reason: 'already_awake' };
    try {
      await bot.wake();
      return { success: true };
    } catch (err) {
      return { success: false, reason: err.message };
    }
  }

  return { get_time_status, find_bed, sleep_at, interact_bed, wake_up };
}

module.exports = { createSleepHandlers };
