"""B1 回归单测：WarehouseScanner 在 Servux 不可用时降级为 open-container 逐容器读取。

对应 2026-12-10 任务9 B1（原缺陷：扫描硬依赖 Servux，Pumpkin 无 Servux 必失败）。
"""
from __future__ import annotations

import asyncio

from vmtools_next.core.warehouse_scanner import WarehouseScanner
from vmtools_next.core.dataclasses import MaterialStack
from vmtools_next.adapters.abstract.minihud import ReadResult


class FakeMinihud:
    """模拟 Servux 适配器：fail=True 时读取失败（servux 不可用）。"""

    def __init__(self, fail: bool = True):
        self.fail = fail
        self.calls = 0

    async def read_container_items(self, x, y, z, timeout_ms=5000):
        self.calls += 1
        if self.fail:
            return ReadResult.failed("Servux handshake timeout")
        return ReadResult.ok([MaterialStack(item_id="minecraft:stone",
                                            display_name="Stone", count=64, slot=0)])


class FakeMfClient:
    """模拟 mineflayer 桥接客户端（支持 open/snapshot/close）。"""

    def __init__(self, items):
        self.items = items
        self.opened = []
        self.closed = []
        self.moved = []

    async def open_container_at(self, x, y, z):
        self.opened.append((x, y, z))
        return {"success": True, "container_id": "cid-1", "block_name": "barrel"}

    async def get_container_snapshot(self, container_id):
        return {"items": self.items}

    async def close_container(self, container_id):
        self.closed.append(container_id)
        return {"success": True}

    async def move_to(self, x, y, z, **kw):
        self.moved.append((x, y, z))
        return {"success": True}


class FakeMccClient:
    """模拟 MCC MCP 客户端：只有 open/close，没有 get_container_snapshot → 不支持兜底。"""

    async def open_container_at(self, x, y, z):
        return {"success": True}

    async def close_container(self, container_id):
        return {}


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_force_open_read_bypasses_servux():
    items = [
        {"name": "minecraft:stone", "count": 64, "slot": 0},
        {"name": "minecraft:diamond", "count": 16, "slot": 1},
    ]
    client = FakeMfClient(items)
    mh = FakeMinihud(fail=True)
    sc = WarehouseScanner(client, mh, force_open_read=True)
    r = _run(sc._read_container(1, 2, 3))
    assert r.success is True
    assert r.source == "open_container"
    assert {i.item_id: i.count for i in r.items} == {"minecraft:stone": 64, "minecraft:diamond": 16}
    # 直接走 open，不应触碰 servux
    assert mh.calls == 0
    assert client.opened == [(1, 2, 3)]
    assert client.closed == ["cid-1"]


def test_servux_fail_then_open_fallback():
    client = FakeMfClient([{"type": "minecraft:coal", "count": 20, "slot": 0}])
    mh = FakeMinihud(fail=True)
    sc = WarehouseScanner(client, mh, force_open_read=False)
    r = _run(sc._read_container(4, 5, 6))
    assert r.success is True
    assert r.source == "open_container"
    assert mh.calls == 1  # 先试了 servux
    assert client.opened == [(4, 5, 6)]


def test_servux_ok_does_not_open():
    client = FakeMfClient([])
    mh = FakeMinihud(fail=False)
    sc = WarehouseScanner(client, mh, force_open_read=False)
    r = _run(sc._read_container(7, 8, 9))
    assert r.success is True
    assert client.opened == []  # 用 servux，不该开容器


def test_mcc_client_without_snapshot_no_open_fallback():
    # MCC 客户端无 get_container_snapshot → 不支持 open 兜底，应保持失败（不崩、不开箱）
    mh = FakeMinihud(fail=True)
    sc = WarehouseScanner(FakeMccClient(), mh, force_open_read=True)
    r = _run(sc._read_container(1, 1, 1))
    assert r.success is False


def test_open_failure_reports_failed():
    class FailClient(FakeMfClient):
        async def open_container_at(self, x, y, z):
            self.opened.append((x, y, z))
            return {"success": False, "error": "BlockOutOfReach"}

    client = FailClient([])
    sc = WarehouseScanner(client, FakeMinihud(), force_open_read=True)
    r = _run(sc._read_container(0, 0, 0))
    assert r.success is False
    assert "open-container" in (r.error or "")
