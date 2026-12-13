"""per-bot 插件启停修复单元测试（2026-12-14）。

背景（生产现场）：永昼「自动睡觉跳过夜晚」插件（auto_sleep）全局 ``enabled=False``，
用户在 bot「功能 tab」对 mf-003 单独启用（``POST /api/plugins/auto_sleep/enable?bot_id=mf-003``
→ ``set_bot_enabled``），但**完全不生效**。根因：

1) ``PluginManager.dispatch_event`` 先按全局开关 ``if not self._enabled.get(name): continue``
   直接跳过 → 全局禁用时该 bot 的事件永远送不到插件 → auto_sleep 轮询 loop 永不启动；
2) auto_sleep 的轮询 loop 仅由 ``bot_spawned`` 启动，``set_bot_enabled`` 不联动启停，
   启用/重启时序下也会失效、per-bot 关闭也停不下来。

修复：dispatch 改为 per-bot 优先；插件新增 ``on_bot_toggle`` 钩子由 ``set_bot_enabled``
调用；``start_all`` 恢复 per-bot 启用的 loop；auto_sleep ``on_event`` 任意事件自愈启动、
``bot_disconnected`` 停止。
"""
from __future__ import annotations

import pytest

from vmtools_next.plugins.base import IPlugin, PluginContext
from vmtools_next.plugins.manager import PluginManager
from vmtools_next.plugins.builtin.auto_sleep import Plugin as AutoSleepPlugin


# ── 替代件 ──────────────────────────────────────────────


class MockPlugin(IPlugin):
    name = "mock"

    def __init__(self, name: str = "mock"):
        self.name = name
        self.started = False
        self.events: list = []
        self.toggles: list = []

    async def load(self, context):
        pass

    async def start(self):
        self.started = True

    async def stop(self):
        self.started = False

    async def reload(self):
        pass

    async def on_event(self, event_type, payload):
        self.events.append((event_type, payload))

    async def on_bot_toggle(self, bot_id, enabled):
        self.toggles.append((bot_id, enabled))


class _FakeQuery:
    def filter(self, *a, **k):
        return self

    def first(self):
        return None


class _FakeDB:
    def query(self, *a, **k):
        return _FakeQuery()

    def add(self, obj):
        pass

    def commit(self):
        pass

    def close(self):
        pass


def _pm():
    return PluginManager(PluginContext(task_engine=None, pool=None))


# ── 1) is_enabled_for_bot：per-bot 记录优先于全局 ──────────


def test_is_enabled_for_bot_per_bot_overrides_global(monkeypatch):
    pm = _pm()
    pm._plugins["p"] = MockPlugin("p")
    pm._enabled["p"] = False   # 全局禁用

    mapping = {"b1": True, "b2": False, "b3": None}
    monkeypatch.setattr(pm, "_load_bot_enabled", lambda name, bid: mapping.get(bid))

    assert pm.is_enabled_for_bot("p", "b1") is True    # per-bot 显式启用 → 覆盖全局禁用
    assert pm.is_enabled_for_bot("p", "b2") is False   # per-bot 显式禁用
    assert pm.is_enabled_for_bot("p", "b3") is False   # 无记录 → 跟随全局(禁用)


# ── 2) dispatch_event：全局禁用时 per-bot 启用仍能收到事件 ──


@pytest.mark.asyncio
async def test_dispatch_event_per_bot_enabled_despite_global_disabled(monkeypatch):
    pm = _pm()
    plugin = MockPlugin("p")
    pm._plugins["p"] = plugin
    pm._enabled["p"] = False  # 全局禁用
    mapping = {"b1": True, "b2": None}
    monkeypatch.setattr(pm, "_load_bot_enabled", lambda name, bid: mapping.get(bid))

    await pm.dispatch_event("status", {"bot_id": "b1", "x": 1})   # b1 单独启用 → 应收到
    await pm.dispatch_event("status", {"bot_id": "b2", "x": 1})   # b2 无记录 → 全局禁用 → 不收到

    assert len(plugin.events) == 1
    assert plugin.events[0][0] == "status"
    assert plugin.events[0][1]["bot_id"] == "b1"


# ── 3) dispatch_event：无 bot_id 的系统事件仍按全局开关 ──────


@pytest.mark.asyncio
async def test_dispatch_event_no_bot_id_uses_global():
    pm = _pm()
    p_on, p_off = MockPlugin("on"), MockPlugin("off")
    pm._plugins["on"] = p_on
    pm._plugins["off"] = p_off
    pm._enabled["on"] = True
    pm._enabled["off"] = False

    await pm.dispatch_event("system_event", {"key": "v"})

    assert len(p_on.events) == 1
    assert len(p_off.events) == 0


# ── 4) set_bot_enabled 联动 on_bot_toggle ────────────────


@pytest.mark.asyncio
async def test_set_bot_enabled_calls_on_bot_toggle(monkeypatch):
    import vmtools_next.data.db as dbmod

    monkeypatch.setattr(dbmod, "get_session_factory", lambda: (lambda: _FakeDB()))
    pm = _pm()
    plugin = MockPlugin("p")
    pm._plugins["p"] = plugin

    ok = await pm.set_bot_enabled("p", "b1", True)
    assert ok is True
    assert ("b1", True) in plugin.toggles

    ok2 = await pm.set_bot_enabled("p", "b1", False)
    assert ok2 is True
    assert ("b1", False) in plugin.toggles


# ── 5) start_all 恢复 per-bot 启用的后台循环 ─────────────


@pytest.mark.asyncio
async def test_start_all_restores_per_bot_loop(monkeypatch):
    pm = _pm()
    plugin = MockPlugin("p")
    pm._plugins["p"] = plugin
    pm._enabled["p"] = False  # 全局禁用，不进 start() 分支
    monkeypatch.setattr(pm, "_list_mf_bot_ids", lambda: ["b1", "b2"])
    mapping = {"b1": True, "b2": None}
    monkeypatch.setattr(pm, "_load_bot_enabled", lambda name, bid: mapping.get(bid))

    await pm.start_all()

    assert ("b1", True) in plugin.toggles, "per-bot 启用的 b1 应在启动时恢复 loop"
    assert ("b2", True) not in plugin.toggles, "b2 无记录且全局禁用，不应恢复"


# ── 6) auto_sleep.on_bot_toggle 启停 loop ────────────────


@pytest.mark.asyncio
async def test_auto_sleep_on_bot_toggle_starts_and_stops_loop(monkeypatch):
    plugin = AutoSleepPlugin()
    await plugin.load(PluginContext(task_engine=None, pool=None))
    calls: list = []
    monkeypatch.setattr(plugin, "_ensure_loop", lambda bid: calls.append(("ensure", bid)))
    monkeypatch.setattr(plugin, "_stop_loop", lambda bid: calls.append(("stop", bid)))

    await plugin.on_bot_toggle("b1", True)
    assert ("ensure", "b1") in calls
    assert plugin._enabled is True  # per-bot 启用允许 loop 运行

    await plugin.on_bot_toggle("b1", False)
    assert ("stop", "b1") in calls


# ── 7) auto_sleep.on_event 自愈启动 / 断开停止 ────────────


@pytest.mark.asyncio
async def test_auto_sleep_on_event_self_heal_and_disconnect(monkeypatch):
    plugin = AutoSleepPlugin()
    await plugin.load(PluginContext(task_engine=None, pool=None))
    calls: list = []
    monkeypatch.setattr(plugin, "_ensure_loop", lambda bid: calls.append(("ensure", bid)))
    monkeypatch.setattr(plugin, "_stop_loop", lambda bid: calls.append(("stop", bid)))

    # 任意事件（如每 5s 的 status）都应确保 loop 在跑（不再仅依赖 bot_spawned）
    await plugin.on_event("status", {"bot_id": "b1"})
    await plugin.on_event("bot_spawned", {"bot_id": "b1"})
    assert ("ensure", "b1") in calls
    assert calls.count(("ensure", "b1")) == 2

    await plugin.on_event("bot_disconnected", {"bot_id": "b1"})
    assert ("stop", "b1") in calls
