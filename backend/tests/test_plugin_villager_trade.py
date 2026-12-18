"""villager_trade 插件单元测试（2026-12-15）。

用 FakeClient / FakePool 驱动 ``Plugin._tick``（不必跑真实 ``_loop``），覆盖：
targets 规整/透传（去 minecraft: 前缀）、max_price 透传、count_cap 透传（筛选与算术在 Node 侧）、
config_schema、auto_mount 调用、异常不崩、per-bot toggle 启停、正常 burst 流程的调用参数。
"""
from __future__ import annotations

import asyncio

import pytest

from vmtools_next.plugins.base import PluginContext
from vmtools_next.plugins.builtin.villager_trade import (
    Plugin,
    _is_burst_success,
    _normalize_targets,
)

BOT_ID = "bot-1"


# ── 测试替身 ──────────────────────────────────────────────


class FakeClient:
    """最小 Mineflayer 客户端替身：可配置 scan/burst/mount 返回与异常。"""

    def __init__(self, scan=None, burst=None, mount=None, in_vehicle=False):
        self.is_connected = True
        self.in_vehicle = in_vehicle
        self._scan = scan if scan is not None else {"found": False, "in_vehicle": in_vehicle}
        self._burst = burst if burst is not None else {
            "ok": True, "reason": "OK", "trade_index": None, "price": None, "bought": 0,
            "emerald_before": None, "emerald_after": None,
            "uses_before": None, "uses_after": None,
        }
        self._mount = mount if mount is not None else {"ok": True, "vehicle_id": 1}
        self.scan_calls: list[dict] = []
        self.burst_calls: list[dict] = []
        self.mount_calls: list[dict] = []
        self.state_calls = 0
        self.scan_error = None
        self.burst_error = None
        self.mount_error = None

    async def villager_trade_scan(self, radius=3.0):
        self.scan_calls.append({"radius": radius})
        if self.scan_error is not None:
            raise self.scan_error
        return dict(self._scan)

    async def villager_mount_nearest_minecart(self, radius=3.0):
        self.mount_calls.append({"radius": radius})
        if self.mount_error is not None:
            raise self.mount_error
        return dict(self._mount)

    async def villager_trade_burst(self, targets=None, max_price=None, count_cap=None,
                                   dry_run=False, radius=None, open_timeout_ms=None,
                                   burst_timeout_ms=None, auto_drop=False, timeout=None):
        self.burst_calls.append({
            "targets": targets, "max_price": max_price, "count_cap": count_cap,
            "dry_run": dry_run, "radius": radius, "open_timeout_ms": open_timeout_ms,
            "burst_timeout_ms": burst_timeout_ms, "auto_drop": auto_drop, "timeout": timeout,
        })
        if self.burst_error is not None:
            raise self.burst_error
        return dict(self._burst)

    async def villager_trade_state(self):
        self.state_calls += 1
        return {"ok": True, "in_vehicle": self.in_vehicle,
                "last_result": None, "total_bought": 0, "total_dropped": 0}


class FakePool:
    def __init__(self, client):
        self._client = client

    def get_client(self, bot_id: str):
        return self._client


async def _make_plugin(client, **cfg):
    """构造已 load + apply_config 的插件（未显式给的字段用默认配置）。"""
    plugin = Plugin()
    await plugin.load(PluginContext(task_engine=None, pool=FakePool(client)))
    merged = dict(Plugin.default_config)
    merged.update(cfg)
    plugin.apply_config(merged)
    return plugin


# ── 1) 元数据 / 默认配置 ──────────────────────────────────


def test_plugin_metadata_and_default_config():
    assert Plugin.name == "villager_trade"
    assert Plugin.version == "1.0.0"
    assert Plugin.engine == "mineflayer"
    assert Plugin.description  # 中文描述非空
    assert Plugin.default_enabled is False   # 部署安全：首次加载默认全局关闭

    cfg = Plugin.default_config
    assert cfg["targets"] == [{"item": "minecraft:lapis_lazuli", "max_price": None}]
    assert cfg["scan_radius"] == 3.0
    assert cfg["scan_interval_ms"] == 20   # Phase0：≤20ms 才稳（50ms 会漏）
    assert cfg["auto_mount"] is True
    assert cfg["mount_radius"] == 3.0
    assert cfg["cooldown_ms"] == 200
    assert cfg["count_cap"] is None
    assert cfg["daily_once"] is False
    assert cfg["open_timeout_ms"] == 2500
    assert cfg["burst_timeout_ms"] == 1000
    assert cfg["auto_drop"] is False


# ── 2) targets 规整（去 minecraft: 前缀；筛选/算术在 Node 侧，Python 只透传）──


def test_normalize_targets_strips_minecraft_prefix():
    """default_config 的 'minecraft:lapis_lazuli' 归一化成 'lapis_lazuli'。"""
    norm = _normalize_targets([{"item": "minecraft:lapis_lazuli", "max_price": None}])
    assert norm == [{"item": "lapis_lazuli", "max_price": None}]

    # 也支持纯字符串条目 + 大写/空白/命名空间杂写
    norm2 = _normalize_targets(["  Minecraft:LAPIS_LAZULI "])
    assert norm2 == [{"item": "lapis_lazuli", "max_price": None}]

    # 空/非法 targets → 回退默认一条青金石
    assert _normalize_targets(None) == [{"item": "lapis_lazuli", "max_price": None}]
    assert _normalize_targets([{}, "", None]) == [{"item": "lapis_lazuli", "max_price": None}]


def test_normalize_targets_multi_item_interface():
    """多物品接口：一条一个 item，各自可带 max_price。"""
    norm = _normalize_targets([
        {"item": "minecraft:lapis_lazuli", "max_price": 5},
        {"item": "minecraft:diamond", "max_price": None},
    ])
    assert norm == [
        {"item": "lapis_lazuli", "max_price": 5.0},
        {"item": "diamond", "max_price": None},
    ]


# ── 3) L-3：Python 不做本地筛选/算术，只把参数透传给 Node ───────


@pytest.mark.asyncio
async def test_tick_passes_targets_max_price_count_cap_to_node_without_local_filtering():
    """L-3：_tick 只透传 targets/max_price/count_cap；筛选、价格比较、数量算术全在 Node。"""
    client = FakeClient(
        scan={"found": True, "villager": {"id": 42, "distance": 1.0, "position": {}}},
        burst={"ok": False, "reason": "EMERALD_SHORT", "bought": 0},
        in_vehicle=True,
    )
    plugin = await _make_plugin(
        client,
        targets=[{"item": "minecraft:lapis_lazuli", "max_price": 5},
                 {"item": "minecraft:diamond", "max_price": None}],
        max_price=9,
        count_cap=3,
        cooldown_ms=0,
    )
    assert await plugin._tick(BOT_ID) is True
    call = client.burst_calls[0]
    assert call["targets"] == [{"item": "lapis_lazuli", "max_price": 5.0},
                                {"item": "diamond", "max_price": None}]
    assert call["max_price"] == 9
    assert call["count_cap"] == 3
    # Node 返回的 reason/bought 原样记录（Python 不再自算）
    lr = plugin.get_last_result(BOT_ID)
    assert lr["reason"] == "EMERALD_SHORT" and lr["bought"] == 0


# ── 5) 正常 burst 流程的调用参数 ──────────────────────────


@pytest.mark.asyncio
async def test_tick_normal_burst_flow_call_args():
    client = FakeClient(
        scan={"found": True, "villager": {"id": 42, "distance": 2.0, "position": {"x": 1, "y": 64, "z": 1}}},
        burst={
            "ok": True, "reason": "OK", "trade_index": 3, "price": 1, "bought": 5,
            "emerald_before": 20, "emerald_after": 15,
            "uses_before": 0, "uses_after": 5,
        },
        in_vehicle=True,
    )
    plugin = await _make_plugin(
        client,
        targets=[{"item": "minecraft:lapis_lazuli", "max_price": 4}],
        scan_radius=2.5,
        count_cap=7,
        cooldown_ms=0,
    )

    did = await plugin._tick(BOT_ID)
    assert did is True

    # scan 用配置的 scan_radius
    assert client.scan_calls == [{"radius": 2.5}]

    # burst 的调用参数：targets 已去前缀、per-item max_price 保留、count_cap 透传
    assert len(client.burst_calls) == 1
    call = client.burst_calls[0]
    assert call["targets"] == [{"item": "lapis_lazuli", "max_price": 4.0}]
    assert call["max_price"] is None
    assert call["count_cap"] == 7
    assert call["dry_run"] is False
    # radius 必须与 scan_radius 一致（否则 Node burst 用默认 3.0 找不到村民）
    assert call["radius"] == 2.5
    assert call["open_timeout_ms"] == 2500
    assert call["burst_timeout_ms"] == 1000
    assert call["auto_drop"] is False   # 默认关
    # WS 等待超时 = (open + burst)/1000 + 5 = 8.5s（不能比 open 阶段还短）
    assert call["timeout"] == 8.5

    # last_result / total_bought 记录（§4.5 字段）
    lr = plugin.get_last_result(BOT_ID)
    assert lr is not None
    assert lr["reason"] == "OK"
    assert lr["bought"] == 5
    assert lr["villager_id"] == 42
    assert lr["trade_index"] == 3
    assert lr["price"] == 1
    assert lr["emerald_before"] == 20 and lr["emerald_after"] == 15
    assert lr["uses_before"] == 0 and lr["uses_after"] == 5
    assert lr["ts"]
    assert plugin.get_total_bought(BOT_ID) == 5
    state = plugin.get_state(BOT_ID)
    assert state["total_bought"] == 5 and state["last_result"] is lr
    assert state["total_dropped"] == 0
    assert state["running"] is False

    # 再来一轮 → total_bought 累计
    client._burst = dict(client._burst, bought=2)
    await plugin._tick(BOT_ID)
    assert plugin.get_total_bought(BOT_ID) == 7


@pytest.mark.asyncio
async def test_burst_passes_radius_and_computed_ws_timeout():
    """scan_radius 透传到 burst.radius；WS 超时 = (open_timeout_ms + burst_timeout_ms)/1000 + 5。"""
    client = FakeClient(
        scan={"found": True, "villager": {"id": 5, "distance": 1.0, "position": {}}},
        burst={"ok": True, "reason": "OK", "bought": 0},
        in_vehicle=True,
    )
    plugin = await _make_plugin(
        client, scan_radius=5.0, open_timeout_ms=1000, burst_timeout_ms=1000,
        cooldown_ms=0,
    )
    await plugin._tick(BOT_ID)
    call = client.burst_calls[0]
    assert client.scan_calls[0]["radius"] == 5.0
    assert call["radius"] == 5.0                  # 不再丢 scan_radius → 恒 NO_VILLAGER
    assert call["open_timeout_ms"] == 1000
    assert call["burst_timeout_ms"] == 1000
    assert call["timeout"] == 7.0                 # (1000 + 1000)/1000 + 5
    assert call["timeout"] > call["open_timeout_ms"] / 1000.0   # WS 超时不短于 open 阶段


@pytest.mark.asyncio
async def test_tick_no_villager_does_not_burst():
    client = FakeClient(scan={"found": False}, in_vehicle=True)
    plugin = await _make_plugin(client, cooldown_ms=0)
    assert await plugin._tick(BOT_ID) is False
    assert client.scan_calls and client.burst_calls == []
    assert plugin.get_last_result(BOT_ID) is None


@pytest.mark.asyncio
async def test_tick_already_tried_skips_burst():
    """scan.already_tried=True（Node 侧同村民去重）→ 不再调 burst、不刷 last_result。"""
    client = FakeClient(
        scan={"found": True, "already_tried": True,
              "villager": {"id": 42, "distance": 1.0, "position": {}}},
        in_vehicle=True,
    )
    plugin = await _make_plugin(client, cooldown_ms=0)
    assert await plugin._tick(BOT_ID) is False
    assert client.burst_calls == []
    assert plugin.get_last_result(BOT_ID) is None


@pytest.mark.asyncio
async def test_tick_disconnected_client_returns_without_calls():
    client = FakeClient(scan={"found": True}, in_vehicle=True)
    client.is_connected = False
    plugin = await _make_plugin(client)
    assert await plugin._tick(BOT_ID) is False
    assert client.scan_calls == [] and client.burst_calls == []


# ── 6) auto_mount 调用 ────────────────────────────────────


@pytest.mark.asyncio
async def test_auto_mount_calls_when_not_in_vehicle():
    client = FakeClient(scan={"found": False}, in_vehicle=False)
    plugin = await _make_plugin(client, auto_mount=True, mount_radius=2.5)
    await plugin._tick(BOT_ID)
    assert client.mount_calls == [{"radius": 2.5}]


@pytest.mark.asyncio
async def test_auto_mount_skips_when_already_in_vehicle():
    client = FakeClient(scan={"found": False}, in_vehicle=True)
    plugin = await _make_plugin(client, auto_mount=True)
    await plugin._tick(BOT_ID)
    assert client.mount_calls == []


@pytest.mark.asyncio
async def test_auto_mount_false_never_calls_mount():
    client = FakeClient(scan={"found": False}, in_vehicle=False)
    plugin = await _make_plugin(client, auto_mount=False)
    await plugin._tick(BOT_ID)
    assert client.mount_calls == []


# ── 7) 异常不崩 ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_scan_exception_does_not_raise():
    client = FakeClient(scan={"found": True}, in_vehicle=True)
    client.scan_error = RuntimeError("scan boom")
    plugin = await _make_plugin(client, cooldown_ms=0)
    assert await plugin._tick(BOT_ID) is False   # 不抛异常
    assert client.burst_calls == []


@pytest.mark.asyncio
async def test_burst_exception_records_exception_reason_without_raising():
    client = FakeClient(
        scan={"found": True, "villager": {"id": 7, "distance": 1.0, "position": {}}},
        in_vehicle=True,
    )
    client.burst_error = RuntimeError("burst boom")
    plugin = await _make_plugin(client, cooldown_ms=0)

    assert await plugin._tick(BOT_ID) is True   # 视为已尝试 burst
    lr = plugin.get_last_result(BOT_ID)
    assert lr["reason"] == "EXCEPTION" and "burst boom" in lr["error"]
    assert lr["bought"] == 0 and plugin.get_total_bought(BOT_ID) == 0


@pytest.mark.asyncio
async def test_mount_exception_does_not_block_scan():
    client = FakeClient(
        scan={"found": True, "villager": {"id": 7, "distance": 1.0, "position": {}}},
        in_vehicle=False,
    )
    client.mount_error = RuntimeError("mount boom")
    plugin = await _make_plugin(client, cooldown_ms=0)
    assert await plugin._tick(BOT_ID) is True
    assert len(client.scan_calls) == 1 and len(client.burst_calls) == 1


@pytest.mark.asyncio
async def test_loop_survives_tick_exception(monkeypatch):
    """_loop 内单轮抛异常也不退出（兜底 catch）。"""
    client = FakeClient(scan={"found": False}, in_vehicle=True)
    plugin = await _make_plugin(client, scan_interval_ms=10, auto_mount=False)

    calls = {"n": 0}

    async def boom_tick(bot_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("tick boom")
        return False

    monkeypatch.setattr(plugin, "_tick", boom_tick)
    task = asyncio.ensure_future(plugin._loop(BOT_ID))
    try:
        await asyncio.sleep(0.05)
        assert not task.done()       # loop 没因异常退出
        assert calls["n"] >= 2
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


# ── 8) per-bot toggle 启停 ───────────────────────────────


@pytest.mark.asyncio
async def test_on_bot_toggle_starts_and_stops_loop(monkeypatch):
    plugin = Plugin()
    await plugin.load(PluginContext(task_engine=None, pool=None))
    calls: list = []
    monkeypatch.setattr(plugin, "_ensure_loop", lambda bid: calls.append(("ensure", bid)))
    monkeypatch.setattr(plugin, "_stop_loop", lambda bid: calls.append(("stop", bid)))

    await plugin.on_bot_toggle("b1", True)
    assert ("ensure", "b1") in calls
    assert plugin._enabled is True

    await plugin.on_bot_toggle("b1", False)
    assert ("stop", "b1") in calls

    await plugin.on_bot_toggle("", True)   # 空 bot_id 直接忽略
    assert calls.count(("ensure", "")) == 0


@pytest.mark.asyncio
async def test_on_event_self_heal_and_disconnect(monkeypatch):
    client = FakeClient(scan={"found": False}, in_vehicle=True)
    plugin = Plugin()
    await plugin.load(PluginContext(task_engine=None, pool=FakePool(client)))
    calls: list = []
    monkeypatch.setattr(plugin, "_ensure_loop", lambda bid: calls.append(("ensure", bid)))
    monkeypatch.setattr(plugin, "_stop_loop", lambda bid: calls.append(("stop", bid)))

    # 任意事件（如每 5s 的 status）都应确保 loop 在跑（自愈，不只 bot_spawned）
    await plugin.on_event("status", {"bot_id": "b1"})
    await plugin.on_event("bot_spawned", {"bot_id": "b1"})
    assert calls.count(("ensure", "b1")) == 2

    await plugin.on_event("bot_disconnected", {"bot_id": "b1"})
    assert ("stop", "b1") in calls


@pytest.mark.asyncio
async def test_ensure_loop_creates_task_and_stop_cancels_it():
    client = FakeClient(scan={"found": False}, in_vehicle=True)
    plugin = await _make_plugin(client, scan_interval_ms=10, auto_mount=False)

    await plugin.on_bot_toggle(BOT_ID, True)
    await asyncio.sleep(0.03)
    assert BOT_ID in plugin._tasks and not plugin._tasks[BOT_ID].done()
    assert len(client.scan_calls) >= 1

    await plugin.on_bot_toggle(BOT_ID, False)
    await asyncio.sleep(0)
    assert BOT_ID not in plugin._tasks


@pytest.mark.asyncio
async def test_loop_finally_does_not_pop_new_task_after_fast_cancel_ensure():
    """M-2 回归：_stop_loop 已 pop 旧 task，随后 _ensure_loop 建新 task 时，
    旧 task 的 finally 不得把新 task 从 _tasks 删掉（按 asyncio.current_task 身份校验）。"""
    client = FakeClient(scan={"found": False}, in_vehicle=True)
    plugin = await _make_plugin(client, scan_interval_ms=10, auto_mount=False)

    plugin._ensure_loop(BOT_ID)
    old_task = plugin._tasks[BOT_ID]
    await asyncio.sleep(0)            # 让旧 task 真正跑起来
    plugin._stop_loop(BOT_ID)          # 先 pop 再 cancel（cancel 下一步才生效）
    plugin._ensure_loop(BOT_ID)        # 立刻建新 task 写回 _tasks
    new_task = plugin._tasks[BOT_ID]
    assert new_task is not old_task

    try:
        await asyncio.sleep(0.02)      # 旧 task 的 finally 已跑
        assert old_task.done()
        assert plugin._tasks.get(BOT_ID) is new_task   # 新 task 没被旧 finally 删掉
        assert not new_task.done()
        assert plugin.get_state(BOT_ID)["running"] is True
    finally:
        plugin._stop_loop(BOT_ID)
        await asyncio.sleep(0)
        assert BOT_ID not in plugin._tasks


# ── 9) apply_config 健壮性 ────────────────────────────────


def test_apply_config_defaults_and_clamps():
    p = Plugin()
    p.apply_config({})
    assert p._scan_radius == 3.0
    assert p._scan_interval_ms == 20
    assert p._auto_mount is True
    assert p._count_cap is None
    assert p._daily_once is False
    assert p._open_timeout_ms == 2500
    assert p._burst_timeout_ms == 1000
    assert p._auto_drop is False

    p.apply_config({
        "auto_mount": "false", "scan_radius": 99, "scan_interval_ms": 1,
        "count_cap": "5", "daily_once": "yes",
        "open_timeout_ms": 800, "burst_timeout_ms": 1200,
        "auto_drop": "yes",
    })
    assert p._auto_mount is False           # 字符串 "false" 要判 False
    assert p._scan_radius == 8.0            # clamp 上限
    assert p._scan_interval_ms == 10        # clamp 下限
    assert p._count_cap == 5
    assert p._daily_once is True
    assert p._open_timeout_ms == 800
    assert p._burst_timeout_ms == 1200
    assert p._auto_drop is True

    p.apply_config({"count_cap": "abc"})
    assert p._count_cap is None


# ── 10) daily_once（默认关；开了就同一村民当天只交易一次）────


@pytest.mark.asyncio
async def test_daily_once_skips_same_villager_again():
    client = FakeClient(
        scan={"found": True, "villager": {"id": 9, "distance": 1.0, "position": {}}},
        burst={"ok": True, "reason": "OK", "bought": 1},
        in_vehicle=True,
    )
    plugin = await _make_plugin(client, daily_once=True, cooldown_ms=0)
    await plugin._tick(BOT_ID)
    await plugin._tick(BOT_ID)
    assert len(client.burst_calls) == 1    # 第二次同村民被 daily_once 跳过


@pytest.mark.asyncio
async def test_daily_once_counts_partial_window_closed_early_as_success():
    """M-1：正常矿车窗口的 {ok:false, reason:'WINDOW_CLOSED_EARLY', bought:8} 也算成功。"""
    client = FakeClient(
        scan={"found": True, "villager": {"id": 9, "distance": 1.0, "position": {}}},
        burst={"ok": False, "reason": "WINDOW_CLOSED_EARLY", "bought": 8},
        in_vehicle=True,
    )
    plugin = await _make_plugin(client, daily_once=True, cooldown_ms=0)
    await plugin._tick(BOT_ID)
    assert plugin.get_last_result(BOT_ID)["ok"] is True   # 部分成功也算 ok
    await plugin._tick(BOT_ID)
    assert len(client.burst_calls) == 1    # 第二次同村民被 daily_once 跳过（M-1 修复生效）


def test_is_burst_success_partial_window_closed_early():
    """_is_burst_success：ok=True 或 bought>0 都算成功。"""
    assert _is_burst_success({"ok": False, "reason": "WINDOW_CLOSED_EARLY", "bought": 8}) is True
    assert _is_burst_success({"ok": True, "bought": 0}) is True
    assert _is_burst_success({"ok": False, "bought": 0}) is False
    assert _is_burst_success({"ok": False}) is False


# ── 11) mineflayer_client 的 4 个 WS 包装 + 常量 ────────────


@pytest.mark.asyncio
async def test_mineflayer_client_villager_wrappers():
    from vmtools_next.adapters.mineflayer.mineflayer_client import MineflayerBridgeClient
    from vmtools_next.adapters.mineflayer import protocol

    assert protocol.METHOD_VILLAGER_TRADE_SCAN == "villager_trade_scan"
    assert protocol.METHOD_VILLAGER_MOUNT_NEAREST_MINECART == "villager_mount_nearest_minecart"
    assert protocol.METHOD_VILLAGER_TRADE_BURST == "villager_trade_burst"
    assert protocol.METHOD_VILLAGER_TRADE_STATE == "villager_trade_state"

    c = MineflayerBridgeClient(host="127.0.0.1", port=1)
    calls = []

    async def fake_send(method, params=None, timeout=None):
        calls.append((method, params, timeout))
        return {"ok": True}

    c._send_request = fake_send

    await c.villager_trade_scan(radius=2.5)
    await c.villager_mount_nearest_minecart(radius=1.5)
    await c.villager_trade_burst(
        targets=[{"item": "lapis_lazuli", "max_price": 4}],
        max_price=5, count_cap=3, dry_run=True,
        radius=2.5, open_timeout_ms=2500, burst_timeout_ms=3000,
        auto_drop=True,
    )
    await c.villager_trade_state()

    assert calls[0][0] == "villager_trade_scan" and calls[0][1] == {"radius": 2.5}
    assert calls[1][0] == "villager_mount_nearest_minecart" and calls[1][1] == {"radius": 1.5}
    assert calls[2][0] == "villager_trade_burst"
    assert calls[2][1] == {
        "targets": [{"item": "lapis_lazuli", "max_price": 4}],
        "max_price": 5, "count_cap": 3, "dry_run": True,
        "radius": 2.5, "open_timeout_ms": 2500, "burst_timeout_ms": 3000,
        "auto_drop": True,
    }
    assert calls[3][0] == "villager_trade_state" and calls[3][1] == {}

    # 可选 kwargs 不传 → 不进 params（保持旧行为；auto_drop 默认 False 不发送）
    await c.villager_trade_burst()
    assert calls[4][1] == {}


# ── 12) L-5 日志 / L-6 config_schema ─────────────────────────


def test_config_schema_covers_default_config_and_clamp_bounds():
    """L-6：config_schema 覆盖 default_config 全部字段并带 clamp 边界。"""
    schema = Plugin.config_schema
    assert schema.get("type") == "object"
    props = schema.get("properties", {})
    assert set(props) == set(Plugin.default_config)
    for key, prop in props.items():
        assert prop.get("title"), f"{key} 缺 title"
    assert (props["scan_radius"]["minimum"], props["scan_radius"]["maximum"]) == (0.5, 8.0)
    assert (props["scan_interval_ms"]["minimum"], props["scan_interval_ms"]["maximum"]) == (10, 5000)
    assert (props["mount_radius"]["minimum"], props["mount_radius"]["maximum"]) == (0.5, 8.0)
    assert (props["cooldown_ms"]["minimum"], props["cooldown_ms"]["maximum"]) == (0, 60000)
    assert (props["open_timeout_ms"]["minimum"], props["open_timeout_ms"]["maximum"]) == (100, 60000)
    assert (props["burst_timeout_ms"]["minimum"], props["burst_timeout_ms"]["maximum"]) == (100, 60000)
    assert props["auto_mount"]["type"] == "boolean"
    assert props["daily_once"]["type"] == "boolean"
    assert props["auto_drop"]["type"] == "boolean"
    assert props["auto_drop"]["title"] == "交易后自动丢出青金石"
    assert "targets" in props and props["targets"]["type"] == "array"


def test_record_result_logs_error_text_at_info(monkeypatch):
    """L-5：失败（含 error 文本）默认 INFO 打出来，不再只 debug。"""
    import vmtools_next.plugins.builtin.villager_trade as vt_mod

    calls = []

    class _FakeLog:
        def info(self, msg, *args):
            calls.append(("info", str(msg).format(*args)))

        def debug(self, msg, *args):
            calls.append(("debug", str(msg).format(*args)))

    monkeypatch.setattr(vt_mod, "logger", _FakeLog())
    p = Plugin()
    p._record_result("b1", {"ok": False, "reason": "EXCEPTION", "error": "boom-xyz"}, 1)
    assert any(level == "info" and "boom-xyz" in text for level, text in calls), calls
    assert any("EXCEPTION" in text for _, text in calls)
    calls.clear()
    p._record_result("b1", {"ok": False, "reason": "EMERALD_SHORT", "bought": 0}, 1)
    assert any(level == "info" and "EMERALD_SHORT" in text for level, text in calls), calls


# ── 13) 二次审查低 1–5（task-6）─────────────────────────────


def test_config_parsers_reject_nan_inf_and_overflow():
    """低-1：max_price/scan_interval_ms/count_cap 的 nan/inf 不能再进入配置或抛异常。"""
    from vmtools_next.plugins.builtin.villager_trade import (
        _as_int, _as_optional_float, _as_optional_int,
    )

    assert _as_optional_float("nan") is None
    assert _as_optional_float("inf") is None
    assert _as_optional_float("-inf") is None
    assert _as_optional_float("2.5") == 2.5
    assert _as_int("inf", 20, 10, 5000) == 20
    assert _as_int("nan", 20, 10, 5000) == 20
    assert _as_optional_int("inf") is None
    assert _as_optional_int("nan") is None
    assert _as_optional_int("5") == 5

    p = Plugin()
    p.apply_config({"max_price": "nan", "scan_interval_ms": "inf", "count_cap": "inf",
                    "targets": [{"item": "minecraft:lapis_lazuli", "max_price": "inf"}]})
    assert p._max_price is None
    assert p._scan_interval_ms == 20
    assert p._count_cap is None
    assert p._targets[0]["max_price"] is None


@pytest.mark.asyncio
async def test_tick_non_terminal_reasons_do_not_overwrite_last_result():
    """低-2：WINDOW_BUSY / NO_VILLAGER / DEDUP_SKIP 不写 last_result（不盖上一笔成功）。"""
    client = FakeClient(
        scan={"found": True, "villager": {"id": 42, "distance": 1.0, "position": {}}},
        burst={"ok": True, "reason": "OK", "bought": 5, "trade_index": 0, "price": 1},
        in_vehicle=True,
    )
    plugin = await _make_plugin(client, cooldown_ms=0)
    await plugin._tick(BOT_ID)
    ok = plugin.get_last_result(BOT_ID)
    assert ok["reason"] == "OK" and ok["bought"] == 5

    for reason in ("WINDOW_BUSY", "NO_VILLAGER", "DEDUP_SKIP"):
        client._burst = {"ok": False, "reason": reason, "bought": 0}
        await plugin._tick(BOT_ID)
        lr = plugin.get_last_result(BOT_ID)
        assert lr["reason"] == "OK" and lr["bought"] == 5, f"{reason} 不应覆盖 last_result"
    assert plugin.get_total_bought(BOT_ID) == 5


@pytest.mark.asyncio
async def test_global_disable_does_not_kill_per_bot_loop():
    """低-3：全局 disable 后 per-bot 仍启用的 bot 不能被 _enabled=False 卡死（空转即退）。"""
    client = FakeClient(scan={"found": False}, in_vehicle=True)
    plugin = await _make_plugin(client, scan_interval_ms=10, auto_mount=False)

    await plugin.on_bot_toggle(BOT_ID, True)
    await asyncio.sleep(0.03)
    assert BOT_ID in plugin._tasks and not plugin._tasks[BOT_ID].done()

    await plugin.stop()   # 模拟 manager.disable() -> plugin.stop()
    assert plugin._enabled is False
    assert BOT_ID not in plugin._tasks

    # 全局 disable 后 per-bot 仍启用（manager is_enabled_for_bot=True） -> 事件仍派发 -> loop 应能跑
    await plugin.on_event("status", {"bot_id": BOT_ID})
    await asyncio.sleep(0.03)
    assert BOT_ID in plugin._tasks and not plugin._tasks[BOT_ID].done()
    assert len(client.scan_calls) >= 1
    plugin._stop_loop(BOT_ID)
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_on_event_skips_ensure_loop_when_client_disconnected(monkeypatch):
    """低-4：is_connected=False 时 on_event 不能 _ensure_loop（避免 disconnected 后 50Hz 空转）。"""
    client = FakeClient(scan={"found": False}, in_vehicle=True)
    client.is_connected = False
    plugin = await _make_plugin(client)
    calls = []
    monkeypatch.setattr(plugin, "_ensure_loop", lambda bid: calls.append(bid))
    await plugin.on_event("status", {"bot_id": BOT_ID})
    await plugin.on_event("bot_spawned", {"bot_id": BOT_ID})
    assert calls == []


def test_daily_traded_set_uses_utc_date(monkeypatch):
    """低-5：daily_once 的日期用 UTC，不用本地时区。"""
    import vmtools_next.plugins.builtin.villager_trade as vt_mod
    from datetime import datetime as _real_dt, timezone as _tz

    class _FakeDT:
        @staticmethod
        def now(tz=None):
            assert tz is _tz.utc
            return _real_dt(2026, 12, 15, 23, 59, tzinfo=_tz.utc)

    monkeypatch.setattr(vt_mod, "datetime", _FakeDT)
    p = Plugin()
    s = p._daily_traded_set("b1")
    assert isinstance(s, set)
    assert p._daily_day["b1"] == "2026-12-15"


# ── 14) auto_drop（待办 5：交易后自动丢出青金石）─────────────────


def test_auto_drop_config_schema_and_apply_config():
    """auto_drop 配置：默认 False；schema title 固定；_truthy 字符串解析。"""
    assert Plugin.default_config["auto_drop"] is False
    prop = Plugin.config_schema["properties"]["auto_drop"]
    assert prop["type"] == "boolean"
    assert prop["title"] == "交易后自动丢出青金石"
    p = Plugin()
    p.apply_config({})
    assert p._auto_drop is False
    p.apply_config({"auto_drop": "true"})
    assert p._auto_drop is True
    p.apply_config({"auto_drop": "false"})
    assert p._auto_drop is False


@pytest.mark.asyncio
async def test_tick_passes_auto_drop_to_node_and_records_dropped():
    """auto_drop=True 要透传给 client.villager_trade_burst，并记 last_result.dropped / total_dropped。"""
    client = FakeClient(
        scan={"found": True, "villager": {"id": 42, "distance": 1.0, "position": {}}},
        burst={"ok": True, "reason": "OK", "bought": 5, "dropped": 5},
        in_vehicle=True,
    )
    plugin = await _make_plugin(client, auto_drop=True, cooldown_ms=0)
    await plugin._tick(BOT_ID)
    assert client.burst_calls[0]["auto_drop"] is True
    lr = plugin.get_last_result(BOT_ID)
    assert lr["dropped"] == 5
    assert plugin.get_total_dropped(BOT_ID) == 5
    assert plugin.get_state(BOT_ID)["total_dropped"] == 5


def test_record_result_records_dropped_and_drop_error():
    p = Plugin()
    p._record_result("b1", {"ok": True, "reason": "OK", "bought": 5, "dropped": 5}, 1)
    rec = p.get_last_result("b1")
    assert rec["dropped"] == 5
    assert "drop_error" not in rec
    assert p.get_total_dropped("b1") == 5
    assert p.get_state("b1")["total_dropped"] == 5

    p._record_result("b1", {"ok": True, "reason": "OK", "bought": 2, "dropped": 0,
                            "drop_error": "toss boom"}, 1)
    rec = p.get_last_result("b1")
    assert rec["dropped"] == 0
    assert rec["drop_error"] == "toss boom"
    assert p.get_total_dropped("b1") == 5   # dropped=0 不累计

    # 没传 dropped 的旧结果 → 默认 0
    p._record_result("b2", {"ok": True, "reason": "OK", "bought": 3}, 1)
    assert p.get_last_result("b2")["dropped"] == 0
    assert p.get_state("b2")["total_dropped"] == 0


# ── F-1（2026-12-18 测试服）：disable 时 cancel 在途 burst → 晚到结果仍要记账 ──


@pytest.mark.asyncio
async def test_cancel_during_burst_records_late_result():
    """F-1 回归：per-bot disable 的 task.cancel 正好落在 burst 在途 → 晚到的 result 仍要记账。

    修复前：asyncio.CancelledError 直接丢掉 result → Node 已成交 12 但 Python total_bought 少 12。
    修复后：asyncio.shield 保住底层请求，done 回调里 _record_result。
    """

    class SlowBurstClient(FakeClient):
        def __init__(self):
            super().__init__(scan={"found": True, "villager": {"id": 42, "distance": 1.0, "position": {}}},
                             in_vehicle=True)
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def villager_trade_burst(self, **kwargs):
            self.burst_calls.append(kwargs)
            self.started.set()
            await self.release.wait()
            return {"ok": True, "reason": "OK", "bought": 12, "price": 1,
                    "emerald_before": 64, "emerald_after": 52,
                    "uses_before": 0, "uses_after": 12, "dropped": 0}

    client = SlowBurstClient()
    plugin = await _make_plugin(client, cooldown_ms=0)
    plugin._ensure_loop(BOT_ID)
    task = plugin._tasks[BOT_ID]
    await asyncio.wait_for(client.started.wait(), 1.0)

    plugin._stop_loop(BOT_ID)            # 模拟 per-bot disable：pop 后 task.cancel()
    await asyncio.sleep(0.02)
    assert task.done()                  # 循环任务已被取消
    assert plugin.get_total_bought(BOT_ID) == 0   # 此刻结果还没回来

    client.release.set()                 # 在途的 WS 响应迟到了
    await asyncio.sleep(0.05)
    assert plugin.get_total_bought(BOT_ID) == 12, "cancel 后在途返回的 burst 结果仍要记入 total_bought"
    lr = plugin.get_last_result(BOT_ID)
    assert lr is not None and lr["reason"] == "OK" and lr["bought"] == 12
    assert plugin.get_state(BOT_ID)["total_bought"] == 12
