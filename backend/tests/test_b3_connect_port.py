"""B3 回归单测：mineflayer 重连/连接端口选择（ws_port 优先，而非 mcp_port）。

对应 2026-12-10 任务9 B3（原缺陷：/connect 用 mcp_port=33333 而非 ws_port，
bot 被踢自动重连后无法恢复，只能重启实例）。
"""
from __future__ import annotations

from types import SimpleNamespace

from vmtools_next.api.routers.mcc_bot import _pick_connect_port


def test_mineflayer_uses_ws_port():
    inst = SimpleNamespace(ws_port=44444, mcp_port=33333)
    assert _pick_connect_port(inst, "mineflayer", 25565) == 44444


def test_mineflayer_ws_none_falls_back_to_mcp():
    inst = SimpleNamespace(ws_port=None, mcp_port=33333)
    assert _pick_connect_port(inst, "mineflayer", 25565) == 33333


def test_mcc_uses_mcp_port():
    inst = SimpleNamespace(ws_port=44444, mcp_port=33333)
    assert _pick_connect_port(inst, "mcc", 25565) == 33333


def test_no_instance_uses_fallback():
    assert _pick_connect_port(None, "mineflayer", 25565) == 25565
    assert _pick_connect_port(None, "mcc", 12345) == 12345
