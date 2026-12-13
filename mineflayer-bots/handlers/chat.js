/**
 * chat.js — 聊天/命令 handler
 *
 * 方法：
 *   send_chat(message)       → 发送聊天消息
 *   run_command(command)     → 运行 /command
 *
 * Essentials 兼容传送 shim（2026-12-10）：
 *   当 process.env.VMT_ESS_EMULATE 为 '1'/'true' 时启用（默认关闭）。
 *   启用后，命中 `/esethome(s)` `/ehome(s)` `/eback` `/back` `/res tp` 的文本由
 *   ess_shim 在 bot 层翻译为 `/tp` 并返回 { success }；其余文本原样透传给 bot.chat。
 *   未启用时，行为与改造前 100% 一致（生产零影响）。
 */

const { createEssShim } = require('./ess_shim');

/** @param {import('mineflayer').Bot} bot */
function createChatHandlers(bot) {
  const essShim = createEssShim(bot);

  function send_chat({ message } = {}) {
    try {
      // shim 启用且命中 ess 指令 → 在 bot 层处理（不做原样发送）
      if (essShim.enabled) {
        const r = essShim.handle(message);
        if (r) return r;
      }
      bot.chat(message);
      return { success: true };
    } catch (err) {
      return { success: false, error: err.message };
    }
  }

  function run_command({ command } = {}) {
    try {
      // shim 启用且命中 ess 指令 → 在 bot 层处理
      if (essShim.enabled) {
        const r = essShim.handle('/' + String(command == null ? '' : command).replace(/^\//, ''));
        if (r) return r;
      }
      bot.chat('/' + command.replace(/^\//, ''));
      return { success: true, command };
    } catch (err) {
      return { success: false, error: err.message };
    }
  }

  // ── 发送命令并校验服务端回显（2026-12-13）──
  // 背景：真实服对「未知命令」只在聊天里回 "Unknown or incomplete command"，
  // bot.chat 已成功发出 → send_chat 返回 success:true，调用方被静默欺骗
  // （历史事故：暂存指令误写成 /esethomes 复数 → 位置从未保存 → 补货后 /ehomes dth 传回旧点）。
  // 本方法发送后监听 message 事件 ~window_ms，识别到未知命令则返回 success:false。
  const UNKNOWN_CMD_RE = /unknown or incomplete command|unknown command|unknown or incomplete|未知.{0,6}命令|命令不存在|不完整的命令/i;

  function send_command_checked({ message, window_ms } = {}) {
    return new Promise((resolve) => {
      const text = String(message == null ? '' : message);
      if (!text.trim()) return resolve({ success: false, error: 'empty_command' });
      // shim 启用且命中 ess 指令 → 直接用 shim 的判定
      if (essShim.enabled) {
        const r = essShim.handle(text);
        if (r) return resolve(r);
      }
      if (!text.startsWith('/')) {
        try { bot.chat(text); return resolve({ success: true }); }
        catch (err) { return resolve({ success: false, error: err.message }); }
      }
      let done = false;
      let timer = null;
      const captured = [];
      const finish = (res) => {
        if (done) return;
        done = true;
        try { bot.removeListener('message', onMsg); } catch (e) { /* ignore */ }
        if (timer) { clearTimeout(timer); timer = null; }
        resolve(res);
      };
      const onMsg = (jsonMsg) => {
        try {
          const t = (jsonMsg && typeof jsonMsg.toMotd === 'function')
            ? jsonMsg.toMotd()
            : (typeof jsonMsg.toString === 'function' ? jsonMsg.toString() : String(jsonMsg));
          if (!t) return;
          captured.push(t);
          if (UNKNOWN_CMD_RE.test(t)) {
            finish({ success: false, error: 'unknown_command', reply: captured.join(' | ') });
          }
        } catch (e) { /* ignore */ }
      };
      const ms = Math.max(200, Math.min(Number(window_ms) || 800, 5000));
      timer = setTimeout(() => finish({ success: true }), ms);
      try { bot.on('message', onMsg); } catch (e) { /* ignore */ }
      try { bot.chat(text); } catch (err) { finish({ success: false, error: err.message }); }
    });
  }

  return { send_chat, run_command, send_command_checked };
}

module.exports = { createChatHandlers };
