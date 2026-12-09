'use strict';
/**
 * printer_ws_test_server.js — 打印机「跨语言 WS 端到端」测试用的假 bot 服务。
 *
 * 不连接真实 MC 服务器，而是：
 *   - 用「假 mineflayer bot + 假世界 + 假 block/inventory/movement handler」创建真实的
 *     createPrinterHandlers（即生产同一套 printer_* WS 方法 + 打印引擎）；
 *   - 起一个 WebSocket 服务器，按 ws_protocol 协议处理 request/response、广播 event；
 *   - 打印一行 JSON {"port": 端口} 供 Python 端读取。
 *
 * 目的：验证 Python(MineflayerBridgeClient) ↔ Node(printer 引擎) 走真实 WebSocket 桥的链路。
 * 由 backend/tests/test_printer_ws_e2e.py 拉起。
 */

const { WebSocketServer } = require('ws');
const { createPrinterHandlers } = require('../handlers/printer');
const { createSuccessResponse, createErrorResponse, createEvent } = require('../ws_protocol');
const { positionKey, normId } = require('./schematic');

// ── 假世界 / 假 bot / 假 handlers ──
const world = new Map(); // key -> {name}
const events = [];
const inventory = new Set(['stone', 'dirt', 'diamond_block']);
let held = null;

const bot = {
  entity: { position: { x: 0, y: 64, z: 0 } },
  heldItem: null,
  blockAt: (v) => {
    const e = world.get(positionKey(v.x, v.y, v.z));
    return e ? { name: e.name, getProperties: () => ({}) } : { name: 'air', getProperties: () => ({}) };
  },
};

const blockHandlers = {
  async place_block({ x, y, z }) {
    if (!held) return { success: false, error: 'No item in hand' };
    world.set(positionKey(x, y, z), { name: held });
    return { success: true, block: { x, y, z }, placed_with: held };
  },
  async get_world_block_at({ x, y, z }) {
    const e = world.get(positionKey(x, y, z));
    return { success: true, exists: !!e, name: e ? e.name : 'air' };
  },
};
const inventoryHandlers = {
  async select_hotbar_item({ item_type }) {
    const n = normId(item_type);
    if (inventory.has(n)) { held = n; bot.heldItem = { name: n, count: 64 }; return { success: true, item: n }; }
    return { success: false, error: `Item ${item_type} not found` };
  },
};
const movementHandlers = { async move_to() { return { success: true }; } };

const wss = new WebSocketServer({ host: '127.0.0.1', port: 0 });
let printerHandlers = null;

function broadcast(msg) {
  const json = JSON.stringify(msg);
  for (const ws of wss.clients) {
    if (ws.readyState === 1) ws.send(json);
  }
}

wss.on('listening', () => {
  const port = wss.address().port;
  // 只打印这一行 JSON，供 Python 读取端口
  process.stdout.write(JSON.stringify({ port }) + '\n');
});

wss.on('connection', (ws) => {
  printerHandlers = createPrinterHandlers(bot, {
    blockHandlers, inventoryHandlers, movementHandlers,
    broadcast, createEvent,
  });
  const methodMap = { ...printerHandlers.methods, get_world_block_at: blockHandlers.get_world_block_at };

  ws.on('message', async (raw) => {
    let msg;
    try { msg = JSON.parse(raw.toString()); } catch { return; }
    if (msg.type !== 'request') return;
    const { request_id, method, params = {} } = msg;
    const handler = methodMap[method];
    if (!handler) { ws.send(JSON.stringify(createErrorResponse(request_id, `Unknown method: ${method}`))); return; }
    try {
      const result = await handler(params);
      ws.send(JSON.stringify(createSuccessResponse(request_id, result)));
    } catch (err) {
      ws.send(JSON.stringify(createErrorResponse(request_id, err && err.message || String(err))));
    }
  });
});
