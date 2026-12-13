"""Plugin Base — IPlugin abstract base class.

Defines the plugin lifecycle: load → start → stop → reload.
Plugins receive a PluginContext with access to core services.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from vmtools_next.core.task_engine import TaskEngine
    from vmtools_next.adapters.mcc.mcc_session_pool import MccSessionPool
    from vmtools_next.adapters.mineflayer.mineflayer_session_pool import MineflayerSessionPool

# Runtime type alias — both pool types have the same interface (get_client, etc.)
PluginPool = Any


class PluginContext:
    """Context provided to plugins during initialization."""

    def __init__(self, task_engine: TaskEngine, pool: PluginPool):
        self.task_engine = task_engine
        self.pool = pool

    @property
    def warehouse_manager(self):
        return self.task_engine.warehouse_manager

    @property
    def operation_logger(self):
        return self.task_engine.operation_logger


class IPlugin(ABC):
    """Abstract base class for all plugins.

    ``engine`` 标识插件服务的 bot 引擎：当前插件体系仅服务
    ``mineflayer``（MCC 为固定 C# 客户端，不需要额外插件）。
    """

    name: str = "unnamed"
    version: str = "0.0.1"
    engine: str = "mineflayer"
    description: str = ""

    # 插件配置声明（供配置页渲染与 API 校验）
    #   config_schema: 描述插件配置结构的 dict（type/properties/title/description…）
    #   default_config: 默认配置；PluginManager 启动时与持久化配置深合并后注入
    config_schema: dict = {}
    default_config: dict = {}

    @abstractmethod
    async def load(self, context: PluginContext) -> None:
        """Initialize the plugin with context."""
        ...

    @abstractmethod
    async def start(self) -> None:
        """Start the plugin (called after load)."""
        ...

    @abstractmethod
    async def stop(self) -> None:
        """Stop the plugin."""
        ...

    @abstractmethod
    async def reload(self) -> None:
        """Reload the plugin configuration."""
        ...

    def apply_config(self, config: dict) -> None:
        """Apply a (merged) configuration dict to the plugin.

        Called by PluginManager on startup (default+persisted merged) and
        whenever the config is updated via the API. Plugins override this
        to consume their config.
        """
        pass

    async def on_event(self, event_type: str, payload: dict) -> None:
        """Handle an event from the event bus. Override to subscribe."""
        pass

    async def on_bot_toggle(self, bot_id: str, enabled: bool) -> None:
        """per-bot 启用/禁用联动钩子（2026-12-14，默认无操作）。

        有「长生命周期后台循环」的插件（如 ``auto_sleep`` 每 20s 轮询时间的 await 循环）
        必须实现本钩子：``enabled=True`` 时启动该 bot 的后台任务，``enabled=False`` 时停止。
        这样「功能 tab 里对单个 bot 开关插件」能**即时生效**，不必依赖 bot_spawned 事件时序
        （服务重启后 bot 已在线、或插件后启用时，不会再有 bot_spawned → loop 永不启动）。

        无状态/纯事件驱动的插件无需实现（默认 pass）。
        """
        pass
