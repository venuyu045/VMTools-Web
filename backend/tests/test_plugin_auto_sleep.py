"""auto_sleep 插件单元测试。

直接驱动 ``Plugin._tick``（不必跑真实 ``_loop``），用 FakeClient/FakePool 模拟
Mineflayer 侧接口，并 monkeypatch 掉 ``_is_busy`` / ``_get_sleep_point``，
聚焦验证：夜晚睡觉 + 记录回程点、白天/非主世界/忙碌跳过、天亮回程、
以及缺陷1（回程 origin 被误 pop）的回归。
"""
from __future__ import annotations

import pytest

from vmtools_next.plugins.base import PluginContext
from vmtools_next.plugins.builtin.auto_sleep import Plugin

BOT_ID = "bot-1"


# ── 测试替身 ──────────────────────────────────────────────


class FakeClient:
    """最小 Mineflayer 客户端替身：可配置时间状态与操作返回。"""

    def __init__(self, status=None, sleep_result=None, baritone_result=None):
        self.is_connected = True
        self._status = status or {}
        self.sleep_result = sleep_result if sleep_result is not None else {"success": True}
        self.baritone_result = (
            baritone_result if baritone_result is not None else {"success": True}
        )
        self.sleep_calls: list[dict] = []
        self.baritone_calls: list[dict] = []

    async def get_time_status(self):
        # 默认「白天、主世界、未睡、昼夜循环开启、无雨」，再叠加用例自定义字段
        base = {
            "success": True,
            "time_of_day": 1000,
            "dimension": "minecraft:overworld",
            "is_sleeping": False,
            "do_daylight_cycle": True,
            "is_raining": False,
            "thunder_state": 0,
            "position": {"x": 0, "y": 64, "z": 0},
        }
        base.update(self._status)
        return base

    async def sleep_at(self, x, y, z, timeout_ms=45000):
        self.sleep_calls.append({"x": x, "y": y, "z": z, "timeout_ms": timeout_ms})
        return dict(self.sleep_result)

    async def baritone_move(self, x, y, z, max_offset=2, timeout_ms=60000):
        self.baritone_calls.append(
            {"x": x, "y": y, "z": z, "max_offset": max_offset, "timeout_ms": timeout_ms}
        )
        return dict(self.baritone_result)

    async def get_combat_status(self):
        return {"success": True, "active_mode": None}


class FakePool:
    def __init__(self, client: FakeClient):
        self._client = client

    def get_client(self, bot_id: str):
        return self._client


async def _make_plugin(client, monkeypatch, *, busy=False, sleep_point=None):
    """构造已 load 的插件，并 monkeypatch 掉 _is_busy / _get_sleep_point。"""
    plugin = Plugin()
    ctx = PluginContext(task_engine=None, pool=FakePool(client))
    await plugin.load(ctx)

    async def fake_is_busy(bot_id, c):
        return busy

    monkeypatch.setattr(plugin, "_is_busy", fake_is_busy)
    sp = {"x": 1, "y": 64, "z": 1} if sleep_point is None else sleep_point
    monkeypatch.setattr(plugin, "_get_sleep_point", lambda bot_id: dict(sp))
    return plugin


# ── 用例 ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_night_sleep_and_record_origin(monkeypatch):
    """夜晚窗口内空闲 → 调用 sleep_at 一次，成功后记录当前 position 为 origin。"""
    client = FakeClient(
        status={
            "time_of_day": 18000,
            "dimension": "minecraft:overworld",
            "is_sleeping": False,
            "do_daylight_cycle": True,
            "position": {"x": 100, "y": 64, "z": 200},
        },
    )
    plugin = await _make_plugin(client, monkeypatch, busy=False)

    await plugin._tick(BOT_ID)

    assert len(client.sleep_calls) == 1
    assert client.sleep_calls[0]["x"] == 1
    assert client.sleep_calls[0]["y"] == 64
    assert client.sleep_calls[0]["z"] == 1
    assert plugin._origin[BOT_ID] == {"x": 100, "y": 64, "z": 200}


@pytest.mark.asyncio
async def test_daytime_no_sleep(monkeypatch):
    """白天（time_of_day=1000）→ 不睡觉。"""
    client = FakeClient(status={"time_of_day": 1000})
    plugin = await _make_plugin(client, monkeypatch, busy=False)

    await plugin._tick(BOT_ID)

    assert client.sleep_calls == []


@pytest.mark.asyncio
async def test_non_overworld_no_sleep(monkeypatch):
    """非主世界维度 → 不睡觉。"""
    client = FakeClient(
        status={"time_of_day": 18000, "dimension": "minecraft:the_nether"}
    )
    plugin = await _make_plugin(client, monkeypatch, busy=False)

    await plugin._tick(BOT_ID)

    assert client.sleep_calls == []


@pytest.mark.asyncio
async def test_busy_no_sleep(monkeypatch):
    """忙碌（_is_busy 返回 True）→ 不睡觉。"""
    client = FakeClient(status={"time_of_day": 18000})
    plugin = await _make_plugin(client, monkeypatch, busy=True)

    await plugin._tick(BOT_ID)

    assert client.sleep_calls == []


@pytest.mark.asyncio
async def test_return_to_origin(monkeypatch):
    """天亮后（time_of_day=1000）且记录过 origin → 调用 baritone_move 目标=origin，
    调用后 origin 被清除。"""
    client = FakeClient(
        status={
            "time_of_day": 1000,
            "is_sleeping": False,
            "position": {"x": 5, "y": 64, "z": 5},
        },
    )
    plugin = await _make_plugin(client, monkeypatch, busy=False)
    plugin._origin[BOT_ID] = {"x": 10, "y": 64, "z": 10}

    await plugin._tick(BOT_ID)

    assert len(client.baritone_calls) == 1
    call = client.baritone_calls[0]
    assert (call["x"], call["y"], call["z"]) == (10, 64, 10)
    # 回程完成后 origin 必须被清除
    assert BOT_ID not in plugin._origin


@pytest.mark.asyncio
async def test_defect1_origin_preserved_when_still_night(monkeypatch):
    """缺陷1回归：未在睡但仍是夜晚窗口（睡觉失败）时，origin 不得被误 pop。"""
    client = FakeClient(
        status={
            "time_of_day": 18000,          # 仍在夜晚窗口（不满足回程条件）
            "is_sleeping": False,
            "do_daylight_cycle": True,
            "position": {"x": 7, "y": 64, "z": 7},
        },
        sleep_result={"success": False, "reason": "x"},
    )
    plugin = await _make_plugin(
        client, monkeypatch, busy=False, sleep_point={"x": 1, "y": 64, "z": 1}
    )
    plugin._origin[BOT_ID] = {"x": 10, "y": 64, "z": 10}

    await plugin._tick(BOT_ID)

    # 尝试过睡觉（失败），但回程点必须保留
    assert len(client.sleep_calls) == 1
    assert BOT_ID in plugin._origin
    assert plugin._origin[BOT_ID] == {"x": 10, "y": 64, "z": 10}


# ── configure 健壮性（缺陷2） ──────────────────────────────


def test_apply_config_valid():
    """合法配置：窗口原样保留，check_interval 下限 5。"""
    plugin = Plugin()
    plugin.apply_config(
        {"check_interval_s": 1, "night_start_tick": 14000, "night_end_tick": 22000}
    )
    assert plugin._check_interval_s == 5
    assert plugin._night_start_tick == 14000
    assert plugin._night_end_tick == 22000


def test_apply_config_reversed_fallback():
    """缺陷2：start>=end 时回退为默认 13000/23000。"""
    plugin = Plugin()
    plugin.apply_config({"night_start_tick": 23000, "night_end_tick": 13000})
    assert plugin._night_start_tick == 13000
    assert plugin._night_end_tick == 23000


# ── 昼夜循环字段语义 ──────────────────────────────────────


@pytest.mark.asyncio
async def test_do_daylight_cycle_false_skips(monkeypatch):
    """doDaylightCycle 明确为 False → 不睡觉（睡了也不会跳时间）。"""
    client = FakeClient(status={"time_of_day": 18000, "do_daylight_cycle": False})
    plugin = await _make_plugin(client, monkeypatch, busy=False)
    await plugin._tick(BOT_ID)
    assert client.sleep_calls == []


@pytest.mark.asyncio
async def test_do_daylight_cycle_unknown_still_sleeps(monkeypatch):
    """doDaylightCycle 未知（None，服务器未上报）→ 不应阻断睡觉（回归保护）。"""
    client = FakeClient(status={"time_of_day": 18000, "do_daylight_cycle": None})
    plugin = await _make_plugin(client, monkeypatch, busy=False)
    await plugin._tick(BOT_ID)
    assert len(client.sleep_calls) == 1


# ── is_sleeping 假阳性回归（2026-12-13）：天亮后 bot.isSleeping 卡 true ──


@pytest.mark.asyncio
async def test_false_is_sleeping_daytime_corrected_and_returns_origin(monkeypatch):
    """白天(is_sleeping 假阳性) + 有 origin → 视为已醒，触发回程（不再永远提前 return）。"""
    client = FakeClient(
        status={
            "time_of_day": 2681,      # 白天、非可睡窗口
            "is_sleeping": True,      # 假阳性：实际没在睡
            "is_day": True,
            "do_daylight_cycle": True,
            "is_raining": True,
            "thunder_state": 0,       # 非雷暴
            "position": {"x": 5, "y": 64, "z": 5},
        },
    )
    plugin = await _make_plugin(client, monkeypatch, busy=False)
    plugin._origin[BOT_ID] = {"x": 10, "y": 64, "z": 10}

    await plugin._tick(BOT_ID)

    # 假阳性被纠正 → 走「睡醒回程」，baritone_move 被调用且 origin 清除
    assert len(client.baritone_calls) == 1
    assert BOT_ID not in plugin._origin


@pytest.mark.asyncio
async def test_true_sleeping_at_night_not_corrected(monkeypatch):
    """夜晚窗口内 is_sleeping=True → 视为真在睡，不纠正、不重复睡、不回程。"""
    client = FakeClient(
        status={
            "time_of_day": 18000,     # 夜晚可睡窗口
            "is_sleeping": True,
            "is_day": False,
            "do_daylight_cycle": True,
            "position": {"x": 5, "y": 64, "z": 5},
        },
    )
    plugin = await _make_plugin(client, monkeypatch, busy=False)
    plugin._origin[BOT_ID] = {"x": 10, "y": 64, "z": 10}

    await plugin._tick(BOT_ID)

    # 真在睡 → step3 提前返回，不睡也不回程
    assert client.sleep_calls == []
    assert client.baritone_calls == []
    assert BOT_ID in plugin._origin

