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

  return { send_chat, run_command };
}

module.exports = { createChatHandlers };
