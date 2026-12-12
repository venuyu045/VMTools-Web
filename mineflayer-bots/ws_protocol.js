/**
 * ws_protocol.js — WebSocket 消息协议定义和工具
 *
 * 消息格式：
 *   请求 (Python → Node):  { type: "request",  request_id: "uuid", method: "xxx", params: {...} }
 *   响应 (Node → Python):  { type: "response", request_id: "uuid", success: bool, result: {...} }
 *   事件 (Node → Python):  { type: "event",    event: "xxx",       data: {...} }
 *   状态 (Node → Python):  { type: "status",   bot_status: {...} }
 */

// ── 请求-响应协议 ────────────────────────────────────────────

let requestIdCounter = 0;

/** 生成递增 request_id */
function nextRequestId() {
  return `req_${++requestIdCounter}_${Date.now()}`;
}

/** 创建一个请求消息 */
function createRequest(method, params = {}) {
  return {
    type: 'request',
    request_id: nextRequestId(),
    method,
    params,
  };
}

/** 创建一个成功响应 */
function createSuccessResponse(request_id, result = {}) {
  return { type: 'response', request_id, success: true, result };
}

/** 创建一个失败响应 */
function createErrorResponse(request_id, error) {
  return { type: 'response', request_id, success: false, error: String(error) };
}

// ── 事件推送 ────────────────────────────────────────────────────

/** 创建一个事件推送消息 */
function createEvent(eventName, data = {}) {
  return { type: 'event', event: eventName, data };
}

// 背包聚合缓存：status 默认 5s 一次，但允许被调到 <1s；强制背包采集 ≤1s/次，避免刷屏放大带宽。
const _invCache = new WeakMap(); // bot -> {at, inventory}

function _normName(name) {
  let s = String(name || '').trim().toLowerCase();
  if (s.startsWith('minecraft:')) s = s.slice('minecraft:'.length);
  return s;
}

/** 采集背包聚合 [{item,count}]，限频 ≤1/s（缓存复用）。 */
function _collectInventory(bot, now) {
  try {
    const cache = _invCache.get(bot);
    if (cache && now - cache.at < 1000) return cache.inventory;
    let inventory = [];
    if (bot && bot.inventory && typeof bot.inventory.items === 'function') {
      const agg = {};
      for (const it of bot.inventory.items()) {
        if (!it || !it.name) continue;
        const n = _normName(it.name);
        agg[n] = (agg[n] || 0) + (it.count || 0);
      }
      inventory = Object.keys(agg).map((item) => ({ item, count: agg[item] }));
    }
    _invCache.set(bot, { at: now, inventory });
    return inventory;
  } catch (e) {
    return [];
  }
}

/** 推导区域标签与动作（优先取打印机引擎上下文，其次 afk/unknown）。 */
function _deriveRegionAction(bot) {
  let region_label = 'unknown';
  let action = 'afk';
  try {
    const eng = bot.__printerEngine;
    const p = bot.entity && bot.entity.position;
    if (eng && typeof eng === 'object') {
      if (typeof eng._actionLabel === 'function') action = eng._actionLabel();
      const bd = eng.job && eng.job.bounds;
      if (p && bd) {
        const inBuild = p.x >= bd.minX - 5 && p.x <= bd.maxX + 5
          && p.z >= bd.minZ - 5 && p.z <= bd.maxZ + 5;
        region_label = inBuild ? 'build' : 'unknown';
      } else if (eng.job) {
        region_label = 'build';
      }
    }
  } catch (e) { /* ignore */ }
  return { region_label, action };
}

/** 创建 bot 状态更新（扩展 region_label/action/inventory，限频≤1/s） */
function createStatusUpdate(bot) {
  if (!bot || !bot.entity) {
    return { type: 'status', bot_status: { connected: false } };
  }
  const now = Date.now();
  const { region_label, action } = _deriveRegionAction(bot);
  return {
    type: 'status',
    bot_status: {
      connected: true,
      position: {
        x: bot.entity.position.x,
        y: bot.entity.position.y,
        z: bot.entity.position.z,
      },
      yaw: bot.entity.yaw,
      pitch: bot.entity.pitch,
      health: bot.health != null ? bot.health : 20,
      food: bot.food != null ? bot.food : 20,
      dimension: bot.game?.dimension || 'unknown',
      game_mode: bot.game?.gameMode || 'unknown',
      logged_in: true,  // 状态推送只会在 login 事件后启动，true = 已通过登录认证
      username: bot.username,
      ping: bot.player?.ping ?? -1,
      // 需求 1.8：区域标签 / 动作 / 背包（背包限频 ≤1/s）
      region_label,
      action,
      inventory: _collectInventory(bot, now),
    },
  };
}

module.exports = {
  nextRequestId,
  createRequest,
  createSuccessResponse,
  createErrorResponse,
  createEvent,
  createStatusUpdate,
};
