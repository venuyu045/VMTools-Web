"""test_plugins_afk.py — 三个 Mineflayer AFK 插件的单元测试。

覆盖点：
  - auto_afk：bot_spawned 后发送 /afk；断线时跳过
  - auto_afk_super：首发 /afk super + 「进入确认」补发第二次；「已启用」不补发
  - auto_afkfarm：「已启用」不补发；「已关闭」补发；连续「已关闭」有补发上限
  - 竞态回归：连续 _schedule_send 两次，旧任务取消时不误删新任务

用 FakePool / FakeClient 模拟客户端（参考 test_printer_plugin_flow.py）。
"""
from __future__ import annotations

import asyncio

import pytest

from vmtools_next.plugins.base import PluginContext
from vmtools_next.plugins.builtin import auto_afk
from vmtools_next.plugins.builtin import auto_afk_super
from vmtools_next.plugins.builtin import auto_afkfarm


class FakeClient:
    """假的 mineflayer 客户端：记录 send_chat 调用。"""

    def __init__(self):
        self.is_connected = True
        self.chat_calls: list[str] = []

    async def send_chat(self, cmd):
        self.chat_calls.append(cmd)
        return {"success": True}


class FakePool:
    """固定返回同一个 client 的会话池。"""

    def __init__(self, client=None):
        self._fixed = client

    def get_client(self, bot_id):
        return self._fixed


def _make_ctx(client):
    return PluginContext(task_engine=None, pool=FakePool(client))


def _cap_reenable_delay(plugin):
    """仅把本插件 _schedule_send 的延时压到很小。

    「已关闭」补发分支里写死 3000ms，这里包一层把每次延时钳到 5ms，
    避免测试真的等 3 秒；不影响插件内部其它逻辑与其它测试。
    """
    orig_schedule = plugin._schedule_send

    def _cap(bot_id, command, delay_ms, label):
        return orig_schedule(bot_id, command, min(delay_ms, 5), label)

    plugin._schedule_send = _cap
    return plugin


# --------------------------------------------------------------------------- #
# auto_afk
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_auto_afk_sends_afk_on_spawn():
    client = FakeClient()
    plugin = auto_afk.Plugin()
    await plugin.load(_make_ctx(client))
    plugin.apply_config({"delay_ms": 5})

    await plugin.on_event("bot_spawned", {"bot_id": "b1"})
    await asyncio.sleep(0.05)

    assert client.chat_calls == ["/afk"], client.chat_calls
    # 任务跑完后应已从字典移除
    assert plugin._tasks.get("b1") is None


@pytest.mark.asyncio
async def test_auto_afk_skips_when_disconnected():
    client = FakeClient()
    client.is_connected = False
    plugin = auto_afk.Plugin()
    await plugin.load(_make_ctx(client))
    plugin.apply_config({"delay_ms": 5})

    await plugin.on_event("bot_spawned", {"bot_id": "b1"})
    await asyncio.sleep(0.05)

    assert client.chat_calls == [], client.chat_calls


# --------------------------------------------------------------------------- #
# auto_afk_super
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_auto_afk_super_spawn_then_confirm():
    client = FakeClient()
    plugin = auto_afk_super.Plugin()
    await plugin.load(_make_ctx(client))
    plugin.apply_config({"delay_ms": 5, "confirm_delay_ms": 5})

    # 第一次：bot_spawned → /afk super
    await plugin.on_event("bot_spawned", {"bot_id": "b1"})
    await asyncio.sleep(0.05)
    assert client.chat_calls == ["/afk super"], client.chat_calls

    # 收到「进入确认」→ 补发第二次
    await plugin.on_event("bot_message", {"bot_id": "b1", "message": "§e[进入确认] 请再次输入"})
    await asyncio.sleep(0.05)
    assert client.chat_calls == ["/afk super", "/afk super"], client.chat_calls


@pytest.mark.asyncio
async def test_auto_afk_super_enabled_no_resend():
    client = FakeClient()
    plugin = auto_afk_super.Plugin()
    await plugin.load(_make_ctx(client))
    plugin.apply_config({"delay_ms": 5, "confirm_delay_ms": 5})

    await plugin.on_event("bot_spawned", {"bot_id": "b1"})
    await asyncio.sleep(0.05)
    # 收到「已启用」→ 不再补发
    await plugin.on_event("bot_message", {"bot_id": "b1", "message": "§a[超级省流模式已启用]"})
    await asyncio.sleep(0.05)

    assert client.chat_calls == ["/afk super"], client.chat_calls


# --------------------------------------------------------------------------- #
# auto_afkfarm
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_auto_afkfarm_enabled_no_resend():
    client = FakeClient()
    plugin = auto_afkfarm.Plugin()
    await plugin.load(_make_ctx(client))
    plugin.apply_config({"delay_ms": 5})

    await plugin.on_event("bot_spawned", {"bot_id": "b1"})
    await asyncio.sleep(0.05)
    # 「已启用」→ 不补发
    await plugin.on_event("bot_message", {"bot_id": "b1", "message": "已启用离线挂机保护"})
    await asyncio.sleep(0.05)

    assert client.chat_calls == ["/afkfarm"], client.chat_calls


@pytest.mark.asyncio
async def test_auto_afkfarm_closed_triggers_one_reenable():
    client = FakeClient()
    plugin = _cap_reenable_delay(auto_afkfarm.Plugin())
    await plugin.load(_make_ctx(client))
    plugin.apply_config({"delay_ms": 5, "max_reenable_attempts": 2})

    await plugin.on_event("bot_spawned", {"bot_id": "b1"})
    await asyncio.sleep(0.05)
    # 「已关闭」→ 补发一次
    await plugin.on_event("bot_message", {"bot_id": "b1", "message": "已关闭离线挂机保护！"})
    await asyncio.sleep(0.05)

    assert client.chat_calls == ["/afkfarm", "/afkfarm"], client.chat_calls


@pytest.mark.asyncio
async def test_auto_afkfarm_reenable_has_upper_bound():
    """连续「已关闭」时补发次数受 max_reenable_attempts 限制，不会无限刷指令。"""
    client = FakeClient()
    plugin = _cap_reenable_delay(auto_afkfarm.Plugin())
    await plugin.load(_make_ctx(client))
    plugin.apply_config({"delay_ms": 5, "max_reenable_attempts": 2})

    # 首发给 1 次
    await plugin.on_event("bot_spawned", {"bot_id": "b1"})
    await asyncio.sleep(0.05)
    assert len(client.chat_calls) == 1

    # 连续触发多次「已关闭」（每次等待补发任务完成，使其重新进入 pending）
    for _ in range(5):
        await plugin.on_event("bot_message", {"bot_id": "b1", "message": "已关闭离线挂机保护！"})
        await asyncio.sleep(0.05)

    # 首发 1 次 + 最多 2 次补发 = 至多 3 次
    assert len(client.chat_calls) <= 3, client.chat_calls
    assert len(client.chat_calls) >= 2, client.chat_calls


# --------------------------------------------------------------------------- #
# 竞态回归：旧任务取消时不应误删字典中的新任务
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_schedule_send_race_does_not_drop_new_task():
    client = FakeClient()
    plugin = auto_afk.Plugin()
    await plugin.load(_make_ctx(client))

    # 用稍长的延时，保证第二次调度时第一次任务仍在 sleep，可观察竞态
    plugin._schedule_send("b1", "/afk", 50)
    first = plugin._tasks.get("b1")
    assert first is not None

    # 第二次调度会 cancel 第一次并写入新任务
    plugin._schedule_send("b1", "/afk", 50)
    second = plugin._tasks.get("b1")
    assert second is not None and second is not first

    # 让旧任务的 finally 有机会执行：若存在竞态，旧任务会把 second 从字典误删
    await asyncio.sleep(0.02)
    assert plugin._tasks.get("b1") is second, "旧任务 cancel 后不应误删新任务"

    # 等新任务自然结束，字典应清空
    await asyncio.sleep(0.1)
    assert plugin._tasks.get("b1") is None
    # 仅新任务发送一次（旧任务被取消不再发送）
    assert client.chat_calls == ["/afk"], client.chat_calls

    # stop() 不应抛异常
    await plugin.stop()
