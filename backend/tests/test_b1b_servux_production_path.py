"""B1 生产零回归单测：Servux 可用时仍走原 Servux 路径，open-container 兜底仅在
Servux 不可用/读取失败时启用（不改变生产真实服「有 Servux」的行为）。

对应 Lead 补充项 2。
"""
from __future__ import annotations

import asyncio

from vmtools_next.core.warehouse_scanner import WarehouseScanner
from vmtools_next.core.dataclasses import MaterialStack
from vmtools_next.adapters.abstract.minihud import ReadResult


class ServuxOkMinihud:
    """Servux 可用：返回带 source=servux 的成功结果，并统计调用次数。"""

    def __init__(self):
        self.calls = 0

    async def read_container_items(self, x, y, z, timeout_ms=5000):
        self.calls += 1
        return ReadResult.ok(
            [MaterialStack(item_id="minecraft:stone", display_name="Stone", count=64, slot=0)],
            source="servux",
        )


class OpenCapableClient:
    """即便客户端支持 open-container，Servux 可用时也不应被调用。"""

    def __init__(self):
        self.opened = []

    async def open_container_at(self, x, y, z):
        self.opened.append((x, y, z))
        return {"success": True, "container_id": "cid"}

    async def get_container_snapshot(self, container_id):
        return {"items": []}

    async def close_container(self, container_id):
        return {"success": True}

    async def move_to(self, x, y, z, **kw):
        return {"success": True}


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_servux_available_uses_servux_not_open():
    """生产（有 Servux）路径：走 Servux，绝不 open 容器。"""
    mh = ServuxOkMinihud()
    client = OpenCapableClient()
    sc = WarehouseScanner(client, mh, force_open_read=False)
    r = _run(sc._read_container(10, 20, 30))
    assert r.success is True
    assert r.source == "servux"                 # 仍标记为 Servux 来源
    assert mh.calls == 1                        # 用了 Servux
    assert client.opened == []                  # 没有开容器（生产行为不变）


def test_servux_available_mcc_like_client_no_open():
    """MCC 类客户端（无 get_container_snapshot）在 Servux 可用时同样走 Servux。"""
    class NoOpenClient:
        pass

    mh = ServuxOkMinihud()
    sc = WarehouseScanner(NoOpenClient(), mh, force_open_read=False)
    r = _run(sc._read_container(1, 2, 3))
    assert r.success and r.source == "servux"


def test_fallback_only_after_servux_failure():
    """Servux 读取失败后，才启用 open-container 兜底。"""
    class FailServux:
        def __init__(self):
            self.calls = 0

        async def read_container_items(self, x, y, z, timeout_ms=5000):
            self.calls += 1
            return ReadResult.failed("servux down")

    mh = FailServux()
    client = OpenCapableClient()

    async def _snap(cid):
        return {"items": [{"name": "minecraft:diamond", "count": 16, "slot": 0}]}
    client.get_container_snapshot = _snap

    sc = WarehouseScanner(client, mh, force_open_read=False)
    r = _run(sc._read_container(0, 0, 0))
    assert mh.calls == 1                          # 先试 Servux
    assert client.opened == [(0, 0, 0)]           # Servux 失败后才兜底 open
    assert r.success and r.source == "open_container"
