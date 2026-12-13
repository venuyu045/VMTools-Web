'use strict';
/**
 * chat_handler.test.js — send_command_checked 回显校验单测（2026-12-13）
 *
 * 验证：真实服对未知命令返回 "Unknown or incomplete command" 时，
 * send_command_checked 返回 success:false（普通 send_chat 会误报成功）。
 *
 * 运行：node chat_handler.test.js
 */
const assert = require('assert');
const EventEmitter = require('events');
const { createChatHandlers } = require('./handlers/chat');

class FakeBot extends EventEmitter {
  constructor(replyFn) {
    super();
    this.chats = [];
    this._replyFn = replyFn;
  }
  chat(msg) {
    this.chats.push(msg);
    if (this._replyFn) {
      setTimeout(() => {
        const t = this._replyFn(msg);
        if (t !== undefined && t !== null) {
          this.emit('message', { toMotd: () => t });
        }
      }, 5);
    }
  }
}

(async () => {
  // 1) 未知命令回显 → success:false / unknown_command
  const botBad = new FakeBot(() => '§c§cUnknown or incomplete command. See below for error§c\n§7§c§nesethomes dth§c§o<--[HERE]');
  const hBad = createChatHandlers(botBad);
  const rBad = await hBad.send_command_checked({ message: '/esethomes dth', window_ms: 300 });
  assert.strictEqual(rBad.success, false, '未知命令应返回 success:false');
  assert.strictEqual(rBad.error, 'unknown_command');

  // 2) 正常命令（成功回显，非未知）→ success:true
  const botOk = new FakeBot(() => '§6已设置家 dth');
  const hOk = createChatHandlers(botOk);
  const rOk = await hOk.send_command_checked({ message: '/esethome dth', window_ms: 200 });
  assert.strictEqual(rOk.success, true, '正常命令应返回 success:true');

  // 3) 非命令消息 → 直接 success（不监听）
  const rMsg = await hOk.send_command_checked({ message: 'hello world', window_ms: 200 });
  assert.strictEqual(rMsg.success, true);

  // 4) 空命令 → success:false
  const rEmpty = await hOk.send_command_checked({ message: '   ', window_ms: 200 });
  assert.strictEqual(rEmpty.success, false);

  console.log('chat_handler.test OK (4 cases)');
})().catch((e) => { console.error(e); process.exit(1); });
