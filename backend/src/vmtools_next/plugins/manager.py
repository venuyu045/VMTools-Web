"""Plugin Manager — manages plugin lifecycle and registry.

Loads plugins from the ``builtin/`` directory. Plugins serve the
mineflayer bot engine only (MCC is a fixed C# client and needs no
plugins). Provides enable/disable/reload functionality plus
per-plugin config persistence (``plugin_states`` table).
"""
from __future__ import annotations

import asyncio
import importlib
import json
import pathlib
from datetime import datetime, timezone
from typing import Optional

from vmtools_next.infra.logging import get_logger
from vmtools_next.plugins.base import IPlugin, PluginContext

logger = get_logger("plugins")

# 插件体系服务全功能引擎（mineflayer / rust_afk）；非该范围的插件一律跳过。
SUPPORTED_ENGINE = "mineflayer"
SUPPORTED_ENGINES = ("mineflayer", "rust_afk")


def _deep_merge(base: dict, overlay: dict) -> dict:
    """Recursively merge overlay into base (overlay wins)."""
    result = dict(base)
    for key, val in overlay.items():
        if key in result and isinstance(result[key], dict) and isinstance(val, dict):
            result[key] = _deep_merge(result[key], val)
        else:
            result[key] = val
    return result


def _persist_plugin_state(name: str, version: str, enabled: bool, config: Optional[dict]) -> None:
    """Upsert plugin state (enabled + config JSON) into the plugin_states table."""
    try:
        from vmtools_next.data.db import get_session_factory
        from vmtools_next.data.models.plugin import PluginStateModel
        db = get_session_factory()()
        try:
            row = db.query(PluginStateModel).filter(PluginStateModel.name == name).first()
            if row is None:
                row = PluginStateModel(name=name, version=version, enabled=enabled,
                                       config=json.dumps(config, ensure_ascii=False) if config is not None else None)
                db.add(row)
            else:
                row.version = version
                row.enabled = enabled
                row.config = json.dumps(config, ensure_ascii=False) if config is not None else row.config
                row.last_reload_at = datetime.now(timezone.utc)
            db.commit()
        finally:
            db.close()
    except Exception as e:
        logger.warning("Failed to persist plugin state {}: {}", name, e)


def _load_persisted_config(name: str) -> Optional[dict]:
    """Read persisted config JSON for a plugin; None if never saved."""
    try:
        from vmtools_next.data.db import get_session_factory
        from vmtools_next.data.models.plugin import PluginStateModel
        db = get_session_factory()()
        try:
            row = db.query(PluginStateModel).filter(PluginStateModel.name == name).first()
            if row is None or not row.config:
                return None
            parsed = json.loads(row.config)
            return parsed if isinstance(parsed, dict) else None
        finally:
            db.close()
    except Exception as e:
        logger.warning("Failed to load plugin config {}: {}", name, e)
        return None


def _load_persisted_enabled(name: str) -> Optional[bool]:
    """Read persisted enabled flag; None if never saved (default enabled)."""
    try:
        from vmtools_next.data.db import get_session_factory
        from vmtools_next.data.models.plugin import PluginStateModel
        db = get_session_factory()()
        try:
            row = db.query(PluginStateModel).filter(PluginStateModel.name == name).first()
            if row is None:
                return None
            return bool(row.enabled)
        finally:
            db.close()
    except Exception as e:
        logger.warning("Failed to load plugin enabled {}: {}", name, e)
        return None


class PluginManager:
    """Manages plugin lifecycle."""

    def __init__(self, context: PluginContext):
        self._context = context
        self._plugins: dict[str, IPlugin] = {}
        self._enabled: dict[str, bool] = {}
        # 按 (插件名, bot_id) 缓存「bot 维度启用状态」（2026-12-10）：
        #   dispatch_event 每个事件对每个插件都会调用 is_enabled_for_bot，
        #   原实现每次调用都新开一次 DB 会话（status 事件每 5s × N bot × M 插件
        #   → 频繁建连/查询 DB）。缓存 Optional[bool]（None=无记录，跟随全局），
        #   仅在 set_bot_enabled 写入时更新，避免热路径反复查库。
        self._bot_enabled_cache: dict[tuple[str, str], Optional[bool]] = {}
        # 单个插件单次事件处理超时（秒）：防止某个慢插件阻塞整条事件分发链路。
        self._event_timeout_s: float = 5.0

    @property
    def plugins(self) -> dict[str, IPlugin]:
        return dict(self._plugins)

    async def load_builtin(self) -> None:
        """Load all builtin plugins (mineflayer engine only).

        Dynamically discovers every ``*.py`` module in the ``builtin/``
        directory, so adding a new MF plugin is just adding a file.
        """
        builtin_dir = pathlib.Path(__file__).resolve().parent / "builtin"
        for module_path in sorted(builtin_dir.glob("*.py")):
            if module_path.name.startswith("_"):
                continue
            module_name = f"vmtools_next.plugins.builtin.{module_path.stem}"
            try:
                module = importlib.import_module(module_name)
                if not hasattr(module, "Plugin"):
                    continue
                plugin_cls = module.Plugin
                plugin = plugin_cls()
                if getattr(plugin, "engine", "mineflayer") not in SUPPORTED_ENGINES:
                    logger.info("Skip plugin {}: engine={} (only {} supported)",
                                getattr(plugin, "name", module_path.stem),
                                getattr(plugin, "engine", "?"), SUPPORTED_ENGINES)
                    continue
                await plugin.load(self._context)
                # 配置注入：默认配置 + 持久化配置深合并 → apply_config
                persisted_cfg = await asyncio.to_thread(_load_persisted_config, plugin.name)
                merged = _deep_merge(
                    dict(getattr(plugin, "default_config", {}) or {}),
                    persisted_cfg or {},
                )
                try:
                    plugin.apply_config(merged)
                except Exception as e:
                    logger.warning("Plugin {} apply_config failed: {}", plugin.name, e)
                # 启用状态持久化：DB 中已禁用则保持禁用（重启不自动恢复启用）。
                # 未持久化时用插件声明的 default_enabled（缺省 True，既有插件行为不变；
                # 如 villager_trade 设 default_enabled=False → 首次加载默认全局关闭，部署安全）。
                persisted_enabled = await asyncio.to_thread(
                    _load_persisted_enabled, plugin.name,
                )
                if persisted_enabled is not None:
                    enabled = persisted_enabled
                else:
                    enabled = getattr(plugin, "default_enabled", True)
                await asyncio.to_thread(
                    _persist_plugin_state, plugin.name, plugin.version, enabled, merged,
                )
                self._plugins[plugin.name] = plugin
                self._enabled[plugin.name] = enabled
                logger.info("Loaded builtin plugin: {} v{} (engine={}, enabled={})",
                            plugin.name, plugin.version, plugin.engine, enabled)
            except Exception as e:
                logger.warning("Failed to load builtin plugin {}: {}", module_path.name, e)

    async def start_all(self) -> None:
        """Start all enabled plugins."""
        for name, plugin in self._plugins.items():
            if self._enabled.get(name, False):
                try:
                    await plugin.start()
                    logger.info("Started plugin: {}", name)
                except Exception as e:
                    logger.error("Failed to start plugin {}: {}", name, e)
        # 2026-12-14：为「全局未启用、但某些 bot 被单独启用」的插件恢复后台循环
        # （如 auto_sleep：服务重启后 per-bot 启用的 bot 也要恢复轮询，否则永不生效；
        #  这类插件全局 disabled 时 start() 不会被调用，需在此按 per-bot 状态补启动）。
        try:
            bot_ids = self._list_mf_bot_ids()
        except Exception:
            bot_ids = []
        if bot_ids:
            for name, plugin in self._plugins.items():
                toggle = getattr(plugin, "on_bot_toggle", None)
                if toggle is None:
                    continue
                for bid in bot_ids:
                    try:
                        if self.is_enabled_for_bot(name, bid):
                            await toggle(bid, True)
                    except Exception as e:
                        logger.debug("restore per-bot loop {}/{} failed: {}", name, bid, e)

    async def stop_all(self) -> None:
        """Stop all plugins."""
        for name, plugin in self._plugins.items():
            try:
                await plugin.stop()
            except Exception as e:
                logger.warning("Error stopping plugin {}: {}", name, e)

    async def enable(self, name: str) -> bool:
        """Enable a plugin."""
        if name not in self._plugins:
            logger.warning("Plugin not found: {}", name)
            return False
        self._enabled[name] = True
        try:
            await self._plugins[name].start()
            await asyncio.to_thread(
                _persist_plugin_state, name, self._plugins[name].version, True, None,
            )
            logger.info("Enabled plugin: {}", name)
            return True
        except Exception as e:
            logger.error("Failed to enable plugin {}: {}", name, e)
            return False

    async def disable(self, name: str) -> bool:
        """Disable a plugin."""
        if name not in self._plugins:
            return False
        self._enabled[name] = False
        try:
            await self._plugins[name].stop()
            await asyncio.to_thread(
                _persist_plugin_state, name, self._plugins[name].version, False, None,
            )
            logger.info("Disabled plugin: {}", name)
            return True
        except Exception as e:
            logger.error("Failed to disable plugin {}: {}", name, e)
            return False

    async def reload(self, name: str) -> bool:
        """Reload a plugin."""
        if name not in self._plugins:
            return False
        try:
            await self._plugins[name].reload()
            logger.info("Reloaded plugin: {}", name)
            return True
        except Exception as e:
            logger.error("Failed to reload plugin {}: {}", name, e)
            return False

    async def reload_all(self) -> None:
        """Reload all plugins."""
        for name in list(self._plugins.keys()):
            try:
                await self._plugins[name].reload()
                logger.info("Reloaded plugin: {}", name)
            except Exception as e:
                logger.error("Failed to reload plugin {}: {}", name, e)

    def is_enabled(self, name: str) -> bool:
        return self._enabled.get(name, False)

    def get_config(self, name: str) -> Optional[dict]:
        """Return the plugin's current (merged) config dict."""
        plugin = self._plugins.get(name)
        if plugin is None:
            return None
        # 优先返回持久化配置（保持与插件实际生效值一致）
        persisted = _load_persisted_config(name)
        if persisted is not None:
            return persisted
        default = dict(getattr(plugin, "default_config", {}) or {})
        return default or {}

    def get_config_schema(self, name: str) -> dict:
        """Return the plugin's config schema (for UI rendering / validation)."""
        plugin = self._plugins.get(name)
        if plugin is None:
            return {}
        return dict(getattr(plugin, "config_schema", {}) or {})

    async def set_config(self, name: str, config: dict) -> bool:
        """Validate & persist a plugin config, then hot-apply it.

        The incoming config is merged over the plugin's defaults so a
        partial update keeps unspecified keys intact. Returns True on success.
        """
        plugin = self._plugins.get(name)
        if plugin is None:
            return False
        if not isinstance(config, dict):
            return False
        persisted = await asyncio.to_thread(_load_persisted_config, name)
        base = _deep_merge(
            dict(getattr(plugin, "default_config", {}) or {}),
            persisted or {},
        )
        # 映射型配置（如 chat_responder.commands）按整值替换，支持删除默认指令键
        if "commands" in config and isinstance(config.get("commands"), dict):
            base["commands"] = dict(config["commands"])
        merged = _deep_merge(base, config)
        try:
            plugin.apply_config(merged)
        except Exception as e:
            logger.error("Plugin {} apply_config failed: {}", name, e)
            return False
        await asyncio.to_thread(
            _persist_plugin_state, name, plugin.version,
            self._enabled.get(name, True), merged,
        )
        logger.info("Plugin {} config updated: {}", name, merged)
        return True

    async def dispatch_event(self, event_type: str, payload: dict) -> None:
        """Dispatch an event to all enabled plugins (per-bot aware, 2026-08-13).

        bot 维度启停：若事件负载带 bot_id，则按该 bot 对该插件的记录
        （plugin_bot_states）判断是否启用；无记录时回退全局 enabled。

        2026-12-10 增强：
          - 每个插件单次 on_event 加超时隔离（_event_timeout_s），避免某个慢插件
            （如含网络往返的 chat_responder）阻塞整条事件分发链路；
          - 配合 is_enabled_for_bot 的进程内缓存，热路径不再每插件每事件查库。
        """
        bot_id = payload.get("bot_id") if isinstance(payload, dict) else None
        for name, plugin in self._plugins.items():
            # 2026-12-14 修复：per-bot 显式启用优先于全局开关。
            # 原实现先 `if not self._enabled.get(name, False): continue` 直接跳过——导致
            # 「全局禁用 + 某 bot 单独启用」时该 bot 的事件永远送不到插件。例：永昼自动
            # 睡觉插件全局 disabled，用户在「功能 tab」给 mf-003 单独启用后仍完全不生效
            # （bot_spawned/status 全被拦 → 插件轮询 loop 永不启动）。现改为：
            #   带 bot_id 的事件 → 按该 bot 实际启用状态（per-bot 记录优先，无记录跟全局）；
            #   不带 bot_id 的系统事件 → 仍按全局开关。
            if bot_id:
                if (name, bot_id) in self._bot_enabled_cache:
                    enabled_for_bot = self.is_enabled_for_bot(name, bot_id)
                else:
                    enabled_for_bot = await asyncio.to_thread(
                        self.is_enabled_for_bot, name, bot_id,
                    )
                if not enabled_for_bot:
                    continue
            elif not self._enabled.get(name, False):
                continue
            try:
                await asyncio.wait_for(
                    plugin.on_event(event_type, payload),
                    timeout=self._event_timeout_s,
                )
            except asyncio.TimeoutError:
                logger.warning("Plugin {} event {} 处理超时(>{}s)，已跳过",
                               name, event_type, self._event_timeout_s)
            except Exception as e:
                logger.warning("Plugin {} event error: {}", name, e)

    # ── 按 bot 维度的插件启停（2026-08-13） ──
    # 场景：不同 MF bot 需要不同插件（如 bot A 自动挂机 AFK、bot B 只做仓库）。
    # 优先级：plugin_bot_states 记录（bot 专属） > plugin_states.enabled（全局）。
    # 无 bot 记录 → 跟随全局；全局禁用 → 该 bot 也收不到事件。

    def _load_bot_enabled(self, name: str, bot_id: str) -> Optional[bool]:
        """Read per-bot enabled override; None if never set (follow global)."""
        try:
            from vmtools_next.data.db import get_session_factory
            from vmtools_next.data.models.plugin import PluginBotStateModel
            db = get_session_factory()()
            try:
                row = db.query(PluginBotStateModel).filter(
                    PluginBotStateModel.bot_id == bot_id,
                    PluginBotStateModel.plugin_name == name,
                ).first()
                return bool(row.enabled) if row is not None else None
            finally:
                db.close()
        except Exception as e:
            logger.warning("Failed to load bot plugin state {}/{}: {}", bot_id, name, e)
            return None

    def is_enabled_for_bot(self, name: str, bot_id: str) -> bool:
        """True if the plugin should run for this bot (bot override > global).

        带进程内缓存（2026-12-10）：见 __init__ 中 _bot_enabled_cache 说明。
        缓存值为 None 表示「该 (插件,bot) 无记录 → 跟随全局」，同样缓存以免反复查库。
        """
        key = (name, bot_id)
        if key in self._bot_enabled_cache:
            bot_enabled = self._bot_enabled_cache[key]
        else:
            bot_enabled = self._load_bot_enabled(name, bot_id)
            self._bot_enabled_cache[key] = bot_enabled
        if bot_enabled is not None:
            return bot_enabled
        return self._enabled.get(name, False)

    async def set_bot_enabled(self, name: str, bot_id: str, enabled: bool) -> bool:
        """Persist a per-bot plugin enable/disable override."""
        if name not in self._plugins:
            return False
        try:
            await asyncio.to_thread(self._persist_bot_enabled, name, bot_id, enabled)
            # 同步进程内缓存，保证热路径读到最新值（避免缓存陈旧）
            self._bot_enabled_cache[(name, bot_id)] = bool(enabled)
            logger.info("Plugin {} set {} for bot {} (enabled={})", name, "enabled" if enabled else "disabled", bot_id, enabled)
            # 2026-12-14：联动插件即时启停该 bot 的后台循环（如 auto_sleep 的轮询 loop），
            # 使「功能 tab」per-bot 开关立即生效，而非等下一次 bot_spawned 事件。
            try:
                plugin = self._plugins.get(name)
                toggle = getattr(plugin, "on_bot_toggle", None)
                if toggle is not None:
                    await toggle(bot_id, bool(enabled))
            except Exception as e:
                logger.warning("Plugin {} on_bot_toggle {}/{} failed: {}", name, bot_id, enabled, e)
            return True
        except Exception as e:
            logger.error("Failed to persist bot plugin state {}/{}: {}", bot_id, name, e)
            return False

    def _persist_bot_enabled(self, name: str, bot_id: str, enabled: bool) -> None:
        from vmtools_next.data.db import get_session_factory
        from vmtools_next.data.models.plugin import PluginBotStateModel
        db = get_session_factory()()
        try:
            row = db.query(PluginBotStateModel).filter(
                PluginBotStateModel.bot_id == bot_id,
                PluginBotStateModel.plugin_name == name,
            ).first()
            if row is None:
                row = PluginBotStateModel(bot_id=bot_id, plugin_name=name, enabled=enabled)
                db.add(row)
            else:
                row.enabled = enabled
            db.commit()
        finally:
            db.close()

    def get_bot_status(self, bot_id: str) -> list[dict]:
        """Return every plugin's global + per-bot enabled state (for the UI)."""
        result = []
        for name, plugin in self._plugins.items():
            result.append({
                "name": name,
                "version": getattr(plugin, "version", "0.0.1"),
                "engine": getattr(plugin, "engine", "mineflayer"),
                "description": getattr(plugin, "description", ""),
                "enabled": self._enabled.get(name, False),
                "bot_enabled": self.is_enabled_for_bot(name, bot_id),
            })
        return result

    def _list_mf_bot_ids(self) -> list[str]:
        """Query all full-feature engine bot ids (mineflayer + rust_afk).

        Engine 判定与 mcc_bot.py overview 一致：优先实例声明的 bot_engine，
        无实例时回退 'mcc'。插件体系（含自动交易/永昼/挂机）同时服务 mineflayer 与 rust_afk。
        """
        try:
            from vmtools_next.core.bot_engine import is_full_feature_engine
            from vmtools_next.data.db import get_session_factory
            from vmtools_next.data.models.logistics import MccBotModel
            from vmtools_next.data.models.mcc_remote import MccInstanceModel
            db = get_session_factory()()
            try:
                bot_rows = db.query(MccBotModel.bot_id).all()
                inst_rows = db.query(MccInstanceModel.bot_id, MccInstanceModel.bot_engine).filter(
                    MccInstanceModel.deleted_at.is_(None),
                    MccInstanceModel.bot_id.isnot(None),
                ).all()
            finally:
                db.close()
            inst_by_bot: dict[str, str] = {i.bot_id: i.bot_engine for i in inst_rows if i.bot_id}
            full_bots = set()
            for (bid,) in bot_rows:
                if is_full_feature_engine(inst_by_bot.get(bid) or "mcc"):
                    full_bots.add(bid)
            # 实例声明 mineflayer / rust_afk 但 mcc_bots 尚无记录（bot 未注册/未拉起）也列出
            for i in inst_rows:
                if i.bot_id and is_full_feature_engine(i.bot_engine or "mcc"):
                    full_bots.add(i.bot_id)
            return sorted(full_bots)
        except Exception as e:
            logger.warning("Failed to list full-feature bot ids: {}", e)
            return []

    def get_plugin_bot_overview(self) -> list[dict]:
        """Global view: every plugin + each MF bot's effective state (for plugin mgmt page).

        Each entry: {name, version, engine, description, enabled(global),
        bots: [{bot_id, bot_enabled}]} where bot_enabled is the effective
        per-bot state (bot override > global).
        """
        bot_ids = self._list_mf_bot_ids()
        result = []
        for name, plugin in self._plugins.items():
            bots = [
                {"bot_id": bid, "bot_enabled": self.is_enabled_for_bot(name, bid)}
                for bid in bot_ids
            ]
            result.append({
                "name": name,
                "version": getattr(plugin, "version", "0.0.1"),
                "engine": getattr(plugin, "engine", "mineflayer"),
                "description": getattr(plugin, "description", ""),
                "enabled": self._enabled.get(name, False),
                "bots": bots,
            })
        return result
