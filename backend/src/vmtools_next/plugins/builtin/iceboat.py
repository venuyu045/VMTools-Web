"""AI 冰船竞速插件（iceboat）— 加载离线优化方案并驱动 Mineflayer Bot 闭环跑圈。

配合：
  - Node 端：mineflayer-bots/handlers/iceboat.js（MC 26.3 物理 + MPC 闭环纠偏）
  - 控制面：api/routers/iceboat.py（方案包上传/管理/启停/状态监控）
  - 前端页：views/IceboatView.vue（与「投影建造」同级入口 `/iceboat`）
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from vmtools_next.infra.logging import get_logger
from vmtools_next.plugins.base import IPlugin, PluginContext

logger = get_logger("plugins.iceboat")

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "AI 冰船配置",
    "properties": {
        "default_laps": {
            "type": "integer",
            "title": "默认圈数",
            "default": 1,
            "minimum": 1,
            "maximum": 99,
        },
        "default_wait_for_gate": {
            "type": "boolean",
            "title": "默认等待发车门开闸",
            "default": True,
        },
        "default_mode": {
            "type": "string",
            "title": "默认控制模式",
            "enum": ["mpc", "open_loop"],
            "default": "mpc",
        },
        "default_auto_mount": {
            "type": "boolean",
            "title": "默认自动上最近船只",
            "default": True,
        },
        "default_mount_radius": {
            "type": "number",
            "title": "自动找船半径（格）",
            "default": 5.0,
            "minimum": 1.0,
            "maximum": 12.0,
        },
    },
}


class Plugin(IPlugin):
    """AI 冰船内置插件（首次加载默认关闭，由用户按需启用）。"""

    name = "iceboat"
    version = "1.0.0"
    engine = "mineflayer"
    description = "AI 冰船竞速：上传离线优化方案包并驱动 Bot 使用 MPC 闭环跑出最快圈速"
    default_enabled = False
    config_schema = CONFIG_SCHEMA
    default_config = {
        "default_laps": 1,
        "default_wait_for_gate": True,
        "default_mode": "mpc",
        "default_auto_mount": True,
        "default_mount_radius": 5.0,
    }

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self._config: dict[str, Any] = dict(self.default_config)
        # 按 bot_id 缓存最新运行状态与最近事件
        self._bot_states: dict[str, dict[str, Any]] = {}
        self._recent_events: dict[str, list[dict[str, Any]]] = {}

    async def load(self, context: PluginContext) -> None:
        self._ctx = context
        logger.info("iceboat 插件已加载")

    async def start(self) -> None:
        logger.info("iceboat 插件已启动")

    async def stop(self) -> None:
        logger.info("iceboat 插件已停止")

    async def reload(self) -> None:
        logger.info("iceboat 插件配置已重载")

    def apply_config(self, config: dict) -> None:
        merged = dict(self.default_config)
        if isinstance(config, dict):
            merged.update(config)
        try:
            merged["default_laps"] = max(1, min(99, int(merged.get("default_laps", 1))))
        except (TypeError, ValueError):
            merged["default_laps"] = 1
        try:
            merged["default_mount_radius"] = max(1.0, min(12.0, float(merged.get("default_mount_radius", 5.0))))
        except (TypeError, ValueError):
            merged["default_mount_radius"] = 5.0
        merged["default_mode"] = "open_loop" if merged.get("default_mode") == "open_loop" else "mpc"
        merged["default_wait_for_gate"] = bool(merged.get("default_wait_for_gate", True))
        merged["default_auto_mount"] = bool(merged.get("default_auto_mount", True))
        self._config = merged

    def get_config(self) -> dict[str, Any]:
        return dict(self._config)

    def get_bot_state(self, bot_id: str) -> dict[str, Any]:
        return dict(self._bot_states.get(bot_id, {}))

    def get_bot_events(self, bot_id: str) -> list[dict[str, Any]]:
        return list(self._recent_events.get(bot_id, []))

    def get_all_states(self) -> dict[str, dict[str, Any]]:
        return {k: dict(v) for k, v in self._bot_states.items()}

    def _push_event(self, bot_id: str, event_type: str, data: dict[str, Any]) -> None:
        arr = self._recent_events.setdefault(bot_id, [])
        arr.append({
            "time": datetime.now(timezone.utc).isoformat(),
            "event": event_type,
            "data": data,
        })
        if len(arr) > 50:
            del arr[:-50]

    async def on_event(self, event_type: str, payload: dict) -> None:
        if not isinstance(payload, dict):
            return
        bot_id = str(payload.get("bot_id") or "")
        if not bot_id:
            return
        if event_type in ("iceboat_status", "iceboat_finished"):
            self._bot_states[bot_id] = dict(payload)
            if event_type == "iceboat_finished":
                self._push_event(bot_id, event_type, payload)
        elif event_type in ("iceboat_lap_complete", "iceboat_pullback", "iceboat_gate_open", "iceboat_error"):
            self._push_event(bot_id, event_type, payload)
            if event_type == "iceboat_lap_complete":
                st = self._bot_states.setdefault(bot_id, {})
                st["last_lap_sec"] = payload.get("lap_time_sec")
                st["completed_laps"] = payload.get("lap")
        elif event_type == "bot_disconnected":
            st = self._bot_states.get(bot_id)
            if st:
                st["state"] = "DISCONNECTED"
