"""Chat Responder Plugin — mineflayer bot 聊天指令自动响应.

仅服务 mineflayer 引擎（MCC 不需要额外插件）。
订阅 MF bot 的 ``bot_chat`` 事件（WS 桥接广播玩家聊天），当玩家在游戏内
发送以 ``!`` 开头的指令时，bot 通过 ``send_chat`` 自动回复。

事件负载（由 MineflayerSessionPool 注入 bot_id 后转发）::

    {"bot_id": "xxx", "username": "player", "message": "!pos"}

配置（经 plugin_states 表持久化，前端插件配置页 / API 可编辑）::

    {"commands": {"!ping": "pong! ({username})", ...}}

回复模板支持占位符：``{username}``（玩家名）、``{position}``（bot 坐标）。
"""
from __future__ import annotations

import time
from typing import Any

from vmtools_next.infra.logging import get_logger
from vmtools_next.plugins.base import IPlugin, PluginContext

logger = get_logger("plugins.chat_responder")

DEFAULT_COMMANDS: dict[str, str] = {
    "!ping": "pong! ({username})",
    "!pos": "当前位置 {position}",
    "!help": "可用指令: !ping / !pos / !help",
}

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "bot 聊天指令配置",
    "properties": {
        "commands": {
            "type": "object",
            "title": "聊天指令表",
            "description": "配置 bot 接受的指令与回复内容。指令名可自定义（建议以 ! 开头避免误触发，"
                           "如 !ping；不带 ! 也可，如 ciallo）；回复支持占位符 {username}（玩家名）、{position}（bot 坐标）。",
            "keyTitle": "指令",
            "valueTitle": "回复内容",
            "valueType": "string",
            "additionalProperties": {"type": "string"},
        },
        "cooldown_ms": {
            "type": "integer",
            "title": "防刷屏间隔(毫秒)",
            "description": "同一玩家对同一指令的回复冷却时间（毫秒）。0=不限制，保持默认行为。",
            "default": 0,
            "minimum": 0,
        },
    },
}


class Plugin(IPlugin):
    """MF 聊天指令响应插件（engine=mineflayer）。"""

    name = "chat_responder"
    version = "1.2.0"
    engine = "mineflayer"
    description = "MF bot 聊天指令自动响应（!ping / !pos / !help）"

    config_schema = CONFIG_SCHEMA
    default_config = {"commands": dict(DEFAULT_COMMANDS)}

    def __init__(self) -> None:
        self._context: PluginContext | None = None
        self._enabled = True
        self._commands: dict[str, str] = dict(DEFAULT_COMMANDS)
        # 防刷屏：0 表示不限制；记录每个 (bot_id, username, cmd) 上次回复的单调时钟
        self._cooldown_ms: int = 0
        self._last_reply: dict[tuple, float] = {}

    async def load(self, context: PluginContext) -> None:
        self._context = context

    def apply_config(self, config: dict) -> None:
        """应用（默认+持久化合并后的）配置：指令表 + 防刷屏间隔。

        指令键做 ``strip().lower()`` 归一，与 on_event 的小写匹配保持一致，
        避免配置里写 ``!Ping`` 或带首尾空格时永不匹配（缺陷1）。
        commands 为空（或非 dict）时保持既有默认指令表不变。
        """
        cfg = config or {}
        commands = cfg.get("commands")
        if isinstance(commands, dict) and commands:
            # 过滤空键并归一化大小写/空白
            self._commands = {
                str(k).strip().lower(): str(v)
                for k, v in commands.items()
                if str(k).strip()
            }
        # 防刷屏间隔：非法值退化为 0（不限制），保证零行为变化
        try:
            self._cooldown_ms = max(0, int(cfg.get("cooldown_ms", 0)))
        except (TypeError, ValueError):
            self._cooldown_ms = 0
        logger.info(
            "Chat responder config applied (commands={}, cooldown_ms={})",
            list(self._commands),
            self._cooldown_ms,
        )

    async def start(self) -> None:
        self._enabled = True
        logger.info("Chat responder started (commands={})", list(self._commands))

    async def stop(self) -> None:
        self._enabled = False
        # 清理冷却记录，避免重启用后残留旧时间戳
        self._last_reply.clear()

    async def reload(self) -> None:
        # 重新读取配置
        await self.load(self._context)
        logger.info("Chat responder reloaded")

    async def on_event(self, event_type: str, payload: dict) -> None:
        if not self._enabled:
            return
        if event_type != "bot_chat":
            return

        bot_id = payload.get("bot_id") or ""
        username = str(payload.get("username") or "player")
        message = str(payload.get("message") or "").strip()
        if not bot_id or not message:
            return

        # 指令匹配完全由配置表决定（可带 ! 前缀，也可不带，如 ciallo）
        # 先判空，防止 message 全为特殊空白时 split() 返回空列表导致 IndexError（缺陷2）
        parts = message.split()
        if not parts:
            return
        cmd = parts[0].lower()
        template = self._commands.get(cmd)
        if not template:
            return

        # 防刷屏：cooldown_ms>0 时同一 (bot_id, username, cmd) 在间隔内只回复一次
        if self._cooldown_ms > 0:
            key = (bot_id, username, cmd)
            now = time.monotonic()
            last = self._last_reply.get(key)
            interval = self._cooldown_ms / 1000.0
            if last is not None and (now - last) < interval:
                logger.debug(
                    "Chat responder cooldown hit (bot={}, user={}, cmd={})",
                    bot_id, username, cmd,
                )
                return
            self._last_reply[key] = now

        reply = template
        if "{username}" in reply:
            reply = reply.replace("{username}", username)
        if "{position}" in reply:
            reply = reply.replace("{position}", await self._get_position(bot_id))

        await self._reply(bot_id, reply)

    async def _get_position(self, bot_id: str) -> str:
        """尝试通过 MF 桥接获取 bot 坐标；失败返回占位文本。"""
        try:
            if not self._context or not self._context.pool:
                return "?"
            client = self._context.pool.get_client(bot_id)
            if client is None or not client.is_connected:
                return "?"
            state = await client.get_player_state()
            pos = state.get("position") or state.get("pos")
            if isinstance(pos, dict):
                x = pos.get("x", 0)
                y = pos.get("y", 0)
                z = pos.get("z", 0)
                return f"({x}, {y}, {z})"
            return "?"
        except Exception as exc:
            logger.debug("Get position failed for {}: {}", bot_id, exc)
            return "?"

    async def _reply(self, bot_id: str, text: str) -> None:
        try:
            if not self._context or not self._context.pool:
                return
            client = self._context.pool.get_client(bot_id)
            if client is None or not client.is_connected:
                logger.debug("Bot {} not connected, skip reply", bot_id)
                return
            await client.send_chat(text)
            logger.info("Bot {} replied: {}", bot_id, text)
        except Exception as exc:
            logger.warning("Reply failed for {}: {}", bot_id, exc)
