"""Auto AFK-farm Plugin — 自动保持服务器的「离线挂机保护」(/afkfarm).

2026-08-13 实测服务器行为（sy.server.mangocraft.cn，芒果方块粉丝服）::

    /afkfarm  → 开关「离线挂机保护」：
      开启：断开连接后自动生成挂机羊维持机器运转；羊维持 10 分钟，
            超时未上线羊被清理，**下次进入必须重新输入 /afkfarm**。
      关闭：已关闭离线挂机保护！

因此 bot 每次进入服务器后都应自动输入 /afkfarm 以保持保护开启。
本插件在 bot_spawned 后延迟发送 /afkfarm，并通过监听服务器消息
（bot_message 事件，Node 端 2026-08-13 新增广播）识别响应：
  - 响应「已启用」→ 保持开启，完成
  - 响应「已关闭」→ 说明登录时保护本就开着（挂机羊仍在），
    再补发一次恢复开启，确保最终状态 = 开启

配置（经 plugin_states 持久化）::

    {"apply_on_spawn": true, "delay_ms": 6000, "ensure_enabled": true}
"""
from __future__ import annotations

import asyncio
import re
from typing import Optional

from vmtools_next.infra.logging import get_logger
from vmtools_next.plugins.base import IPlugin, PluginContext

logger = get_logger("plugins.auto_afkfarm")

STRIP_MOTD = re.compile(r"\u00a7.")


def _plain(text: str) -> str:
    """剥离 MC 格式码（§x）。"""
    return STRIP_MOTD.sub("", text or "")


class Plugin(IPlugin):
    """MF 自动保持离线挂机保护插件（/afkfarm）。"""

    name = "auto_afkfarm"
    version = "1.1.0"
    engine = "mineflayer"
    description = "bot 进入服务器后自动输入 /afkfarm 保持离线挂机保护（挂机羊维持 10 分钟，超时需重进重输）"

    default_config = {
        "apply_on_spawn": True,   # bot 进入服务器后自动应用
        "delay_ms": 6000,         # 进入后延迟发送（等服务器加载完）
        "ensure_enabled": True,   # 响应为「已关闭」时补发一次，确保最终=开启
        "max_reenable_attempts": 2,  # 「已关闭」后补发 /afkfarm 的最大重试次数（防止无限刷指令）
    }

    def __init__(self) -> None:
        self._context: Optional[PluginContext] = None
        self._enabled = True
        self._apply_on_spawn = True
        self._delay_ms = 6000
        self._ensure_enabled = True
        self._max_reenable_attempts = 2
        self._tasks: dict[str, asyncio.Task] = {}
        # 记录最近一次为该 bot 发送 /afkfarm 的时间（用于响应归属判断）
        self._pending_bots: set[str] = set()
        # 每个 bot 已因「已关闭」补发的次数（用于限制重试，防止无限循环）
        self._reenable_attempts: dict[str, int] = {}

    async def load(self, context: PluginContext) -> None:
        self._context = context

    def apply_config(self, config: dict) -> None:
        from vmtools_next.core.afk_config import get_afk_plugin_defaults
        defaults = get_afk_plugin_defaults(self.name)
        cfg = {**defaults, **(config or {})}
        self._apply_on_spawn = bool(cfg.get("apply_on_spawn", True))
        self._delay_ms = max(0, int(cfg.get("delay_ms", 6000)))
        self._ensure_enabled = bool(cfg.get("ensure_enabled", True))
        self._max_reenable_attempts = max(0, int(cfg.get("max_reenable_attempts", 2)))
        logger.info("auto_afkfarm config applied (apply_on_spawn={}, delay_ms={}, ensure_enabled={}, max_reenable_attempts={})",
                    self._apply_on_spawn, self._delay_ms, self._ensure_enabled, self._max_reenable_attempts)

    async def start(self) -> None:
        self._enabled = True
        logger.info("auto_afkfarm started")

    async def stop(self) -> None:
        self._enabled = False
        for bot_id, task in list(self._tasks.items()):
            task.cancel()
        self._tasks.clear()
        self._pending_bots.clear()
        self._reenable_attempts.clear()

    async def reload(self) -> None:
        await self.load(self._context)

    async def on_event(self, event_type: str, payload: dict) -> None:
        if not self._enabled:
            return
        bot_id = payload.get("bot_id") or ""
        if not bot_id:
            return
        if event_type == "bot_spawned":
            if self._apply_on_spawn:
                # 新的一次入场，重置该 bot 的补发计数
                self._reenable_attempts[bot_id] = 0
                self._schedule_send(bot_id, "/afkfarm", self._delay_ms, label="spawn")
        elif event_type == "bot_message" and self._ensure_enabled:
            msg = _plain(str(payload.get("message") or ""))
            # 只处理本 bot 刚发过 /afkfarm 之后的响应
            if bot_id not in self._pending_bots:
                return
            if "已启用" in msg:
                self._pending_bots.discard(bot_id)
                logger.info("Bot {} 离线挂机保护已启用", bot_id)
            elif "已关闭" in msg:
                self._pending_bots.discard(bot_id)
                attempts = self._reenable_attempts.get(bot_id, 0)
                if attempts < self._max_reenable_attempts:
                    # 尚未达上限 → 计数 +1 并补发
                    self._reenable_attempts[bot_id] = attempts + 1
                    logger.info("Bot {} 登录时保护已开启（挂机羊仍在），补发 /afkfarm 恢复开启（第 {}/{} 次）",
                                bot_id, attempts + 1, self._max_reenable_attempts)
                    self._schedule_send(bot_id, "/afkfarm", 3000, label="re-enable")
                else:
                    # 已达上限 → 丢弃 pending，停止重试，防止服务器持续返回「已关闭」时无限刷指令
                    logger.warning("Bot {} 连续收到「已关闭」已达补发上限（{} 次），停止重试",
                                   bot_id, self._max_reenable_attempts)

    def _schedule_send(self, bot_id: str, command: str, delay_ms: int, label: str) -> None:
        async def _run() -> None:
            try:
                await asyncio.sleep(delay_ms / 1000.0)
                if not self._enabled:
                    return
                client = self._context.pool.get_client(bot_id) if self._context else None
                if client is None or not client.is_connected:
                    logger.debug("Bot {} not connected, skip afkfarm apply ({})", bot_id, label)
                    return
                await client.send_chat(command)
                self._pending_bots.add(bot_id)
                logger.info("Bot {} sent {} ({})", bot_id, command, label)
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning("Bot {} afkfarm apply failed ({}): {}", bot_id, label, exc)
            finally:
                # 仅当字典中仍是当前任务时才移除，避免旧任务取消时误删新任务（竞态修复）
                if self._tasks.get(bot_id) is asyncio.current_task():
                    self._tasks.pop(bot_id, None)

        old = self._tasks.get(bot_id)
        if old and not old.done():
            old.cancel()
        self._tasks[bot_id] = asyncio.ensure_future(_run())