"""与床交互一次（保存重生点）功能单元测试（2026-12-14）。

覆盖：
  - 协议常量 METHOD_INTERACT_BED = "interact_bed"；
  - MineflayerBridgeClient.interact_bed 正确以 interact_bed 方法 + 坐标/timeout 参数发请求；
  - 后端路由存在 POST /mcc-bots/{bot_id}/sleep/interact-bed。
"""
from __future__ import annotations

import sys
from pathlib import Path

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

import _stub_env

_stub_env.install()

import pytest

from vmtools_next.adapters.mineflayer import protocol
from vmtools_next.adapters.mineflayer.mineflayer_client import MineflayerBridgeClient


def test_protocol_constant():
    assert protocol.METHOD_INTERACT_BED == "interact_bed"


@pytest.mark.asyncio
async def test_client_interact_bed_sends_request(monkeypatch):
    captured: dict = {}

    async def fake_send(self, method, params=None, timeout=None):
        captured["method"] = method
        captured["params"] = params
        captured["timeout"] = timeout
        return {"success": True, "interacted": True, "day_time": True}

    monkeypatch.setattr(MineflayerBridgeClient, "_send_request", fake_send)
    # 用 object.__new__ 绕过依赖 ws 连接的复杂 __init__（interact_bed 仅调用 _send_request）
    client = object.__new__(MineflayerBridgeClient)

    r = await client.interact_bed(10, 64, 20, timeout_ms=5000)

    assert captured["method"] == "interact_bed"
    assert captured["params"] == {"x": 10, "y": 64, "z": 20, "timeout_ms": 5000}
    assert captured["timeout"] == 15.0  # 5000/1000 + 10
    assert r["interacted"] is True


def test_interact_bed_route_registered():
    from vmtools_next.api.routers import mcc_bot

    paths = {getattr(r, "path", "") for r in mcc_bot.router.routes}
    assert any("/sleep/interact-bed" in p for p in paths), paths
