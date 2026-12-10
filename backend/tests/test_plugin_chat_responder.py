"""chat_responder 插件单元测试。

覆盖：基础指令回复、坐标占位符、非指令/未知指令静默、
指令键大小写归一（缺陷1）、空白边界（缺陷2）、
可选防刷屏（增强3）、以及 .replace 模板注入安全。
"""
from __future__ import annotations

import pytest

from vmtools_next.plugins.base import PluginContext
from vmtools_next.plugins.builtin.chat_responder import Plugin


class FakeClient:
    """伪造的 mineflayer 客户端，记录 send_chat 调用。"""

    def __init__(self, *, connected: bool = True, position: dict | None = None,
                 state_error: Exception | None = None):
        self.is_connected = connected
        self.sent_chat: list[str] = []
        self._position = position or {"x": 1, "y": 2, "z": 3}
        self._state_error = state_error

    async def send_chat(self, text: str) -> dict:
        self.sent_chat.append(text)
        return {"success": True}

    async def get_player_state(self) -> dict:
        if self._state_error is not None:
            raise self._state_error
        return {"success": True, "position": dict(self._position)}


class FakePool:
    """伪造的会话池，任意 bot_id 都返回同一 client。"""

    def __init__(self, client: FakeClient):
        self._client = client

    def get_client(self, bot_id: str):
        return self._client


def make_plugin(client: FakeClient, config: dict | None = None) -> Plugin:
    """构造已注入 context 的插件实例。"""
    plugin = Plugin()
    plugin._context = PluginContext(task_engine=None, pool=FakePool(client))
    if config is not None:
        plugin.apply_config(config)
    return plugin


def _chat(message: str, username: str = "Alice", bot_id: str = "bot-1") -> dict:
    return {"bot_id": bot_id, "username": username, "message": message}


@pytest.mark.asyncio
async def test_ping_replies_with_username():
    """!ping 应回复 pong! (Alice)。"""
    client = FakeClient()
    plugin = make_plugin(client)

    await plugin.on_event("bot_chat", _chat("!ping"))

    assert client.sent_chat == ["pong! (Alice)"]


@pytest.mark.asyncio
async def test_pos_replies_with_position():
    """!pos 应通过 get_player_state 回复坐标。"""
    client = FakeClient(position={"x": 1, "y": 2, "z": 3})
    plugin = make_plugin(client)

    await plugin.on_event("bot_chat", _chat("!pos"))

    assert len(client.sent_chat) == 1
    assert "(1, 2, 3)" in client.sent_chat[0]


@pytest.mark.asyncio
async def test_non_command_message_ignored():
    """普通聊天（非指令）不回复。"""
    client = FakeClient()
    plugin = make_plugin(client)

    await plugin.on_event("bot_chat", _chat("hello"))

    assert client.sent_chat == []


@pytest.mark.asyncio
async def test_command_key_case_insensitive():
    """apply_config 归一化指令键大小写后，!ping 能命中配置的 !PING。"""
    client = FakeClient()
    plugin = make_plugin(client, {"commands": {"!PING": "hi {username}"}})

    await plugin.on_event("bot_chat", _chat("!ping", username="Bob"))

    assert client.sent_chat == ["hi Bob"]


@pytest.mark.asyncio
async def test_command_key_whitespace_normalized():
    """apply_config 归一化指令键首尾空白后仍能命中。"""
    client = FakeClient()
    plugin = make_plugin(client, {"commands": {"  !Ping  ": "ok {username}"}})

    await plugin.on_event("bot_chat", _chat("!ping", username="Bob"))

    assert client.sent_chat == ["ok Bob"]


@pytest.mark.asyncio
async def test_blank_message_no_exception_no_reply():
    """全空白 message 不应抛异常、不应回复。"""
    client = FakeClient()
    plugin = make_plugin(client)

    await plugin.on_event("bot_chat", _chat("   "))

    assert client.sent_chat == []


@pytest.mark.asyncio
async def test_unknown_command_ignored():
    """未配置的指令不回复。"""
    client = FakeClient()
    plugin = make_plugin(client)

    await plugin.on_event("bot_chat", _chat("!unknown"))

    assert client.sent_chat == []


@pytest.mark.asyncio
async def test_cooldown_limits_repeated_reply():
    """cooldown_ms>0 时，同一 (bot,user,cmd) 连续两次只回复一次。"""
    client = FakeClient()
    plugin = make_plugin(client, {"cooldown_ms": 60000})
    payload = _chat("!ping", username="Alice")

    await plugin.on_event("bot_chat", payload)
    await plugin.on_event("bot_chat", payload)

    assert len(client.sent_chat) == 1


@pytest.mark.asyncio
async def test_cooldown_zero_replies_each_time():
    """cooldown_ms=0 时不限制，连续两次都回复。"""
    client = FakeClient()
    plugin = make_plugin(client, {"cooldown_ms": 0})
    payload = _chat("!ping", username="Alice")

    await plugin.on_event("bot_chat", payload)
    await plugin.on_event("bot_chat", payload)

    assert len(client.sent_chat) == 2


@pytest.mark.asyncio
async def test_template_injection_safe_when_get_position_fails():
    """回复含 {position} 且取坐标抛错时，占位符替换为 ? 且不抛异常。"""
    client = FakeClient(state_error=RuntimeError("bot offline"))
    plugin = make_plugin(client, {"commands": {"!where": "pos={position}"}})

    await plugin.on_event("bot_chat", _chat("!where"))

    assert client.sent_chat == ["pos=?"]


@pytest.mark.asyncio
async def test_unknown_placeholder_not_format_expanded():
    """回复中未定义的占位符保持原样，不因 .format 触发 KeyError。"""
    client = FakeClient()
    plugin = make_plugin(client, {"commands": {"!x": "literal {unknown} {username}"}})

    await plugin.on_event("bot_chat", _chat("!x", username="Zoe"))

    assert client.sent_chat == ["literal {unknown} Zoe"]
