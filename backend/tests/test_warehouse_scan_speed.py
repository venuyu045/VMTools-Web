"""仓库扫描并发提速与容错单测（2026-12-25）。

覆盖：
  - Servux 模式按 max_concurrent 真并发流水线读取（显著快于串行）；
  - 重复坐标保序去重（防 Servux Duplicate request 误失败）；
  - force_open_read=True 自动降为单 worker 串行读取；
  - 偶发 Servux 失败 → 尾声低并发重试恢复；
  - 重试仍失败且失败数可控 → open-container 兜底恢复；
  - 失败数超过熔断阈值 → 跳过逐箱 open-container 兜底；
  - cancel() 取消后正常退出且无残留任务；
  - persist_scan_results 返回 detail_rows / persist_elapsed_s 且中文名缓存结果一致。
"""
from __future__ import annotations

import asyncio
import time

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.adapters.abstract.minihud import ReadResult
from vmtools_next.core.dataclasses import ContainerSnapshot, MaterialStack
from vmtools_next.core.warehouse_scan_service import persist_scan_results
from vmtools_next.core.warehouse_scanner import ScanState, WarehouseScanner
from vmtools_next.data import models  # noqa: F401
from vmtools_next.data.db import Base
from vmtools_next.data.models.warehouse import (
    ContainerItemDetailModel,
    ContainerItemModel,
    MaterialItemModel,
    WarehouseModel,
)


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class _DelayMinihud:
    def __init__(self, delay: float = 0.03, fail_once: set | None = None,
                 fail_always: set | None = None):
        self.delay = delay
        self.fail_once = set(fail_once or ())
        self.fail_always = set(fail_always or ())
        self.calls: list[tuple[int, int, int]] = []
        self.inflight = 0
        self.max_inflight = 0

    async def read_container_items(self, x, y, z, timeout_ms=5000):
        pos = (x, y, z)
        self.calls.append(pos)
        self.inflight += 1
        if self.inflight > self.max_inflight:
            self.max_inflight = self.inflight
        try:
            await asyncio.sleep(self.delay)
            if pos in self.fail_always:
                return ReadResult.failed("Servux timeout")
            if pos in self.fail_once:
                self.fail_once.discard(pos)
                return ReadResult.failed("transient timeout")
            return ReadResult.ok([
                MaterialStack(item_id="minecraft:stone", display_name="stone", count=10, slot=0)
            ])
        finally:
            self.inflight -= 1


class _FakeMfClient:
    def __init__(self, open_delay: float = 0.01):
        self.open_delay = open_delay
        self.opened: list[tuple[int, int, int]] = []
        self.inflight = 0
        self.max_inflight = 0

    async def open_container_at(self, x, y, z):
        self.opened.append((x, y, z))
        self.inflight += 1
        if self.inflight > self.max_inflight:
            self.max_inflight = self.inflight
        await asyncio.sleep(self.open_delay)
        return {"success": True, "container_id": "cid-1"}

    async def get_container_snapshot(self, cid):
        return {"items": [{"name": "minecraft:diamond", "count": 5, "slot": 0}]}

    async def close_container(self, cid):
        self.inflight -= 1
        return {"success": True}

    async def move_to(self, x, y, z, **kw):
        return {"success": True}


def test_concurrent_servux_scan_is_much_faster_than_serial():
    positions = [(i, 64, 0) for i in range(64)]
    mh = _DelayMinihud(delay=0.03)
    sc = WarehouseScanner(_FakeMfClient(), mh, max_concurrent=16)

    async def _go():
        t0 = time.monotonic()
        assert await sc.start_scan(positions) is True
        await sc._scan_task
        return time.monotonic() - t0

    elapsed = _run(_go())
    assert sc.state == ScanState.COMPLETED
    assert len(sc.results) == 64
    assert mh.max_inflight >= 8, f"实际最大并发仅 {mh.max_inflight}"
    # 串行需要 64 * 0.03 = 1.92s；并发 16 理论上 ~0.12s
    assert elapsed < 0.8, f"并发扫描过慢: {elapsed:.2f}s"
    assert sc.stats["concurrency"] == 16
    assert sc.stats["scanned"] == 64
    assert sc.stats["failed"] == 0
    assert sc.stats["rate_per_sec"] > 50


def test_duplicate_positions_are_deduplicated():
    positions = [(1, 64, 1), (2, 64, 1), (1, 64, 1), (2, 64, 1), (3, 64, 1)]
    mh = _DelayMinihud(delay=0.0)
    sc = WarehouseScanner(_FakeMfClient(), mh, max_concurrent=4)

    async def _go():
        await sc.start_scan(positions)
        await sc._scan_task

    _run(_go())
    assert sc.state == ScanState.COMPLETED
    assert len(mh.calls) == 3
    assert len(sc.results) == 3


def test_force_open_read_runs_serially():
    positions = [(i, 64, 0) for i in range(6)]
    client = _FakeMfClient(open_delay=0.01)
    mh = _DelayMinihud(delay=0.0)
    sc = WarehouseScanner(client, mh, max_concurrent=16, force_open_read=True)

    async def _go():
        await sc.start_scan(positions)
        await sc._scan_task

    _run(_go())
    assert sc.state == ScanState.COMPLETED
    assert len(sc.results) == 6
    assert mh.calls == []
    assert client.max_inflight == 1
    assert sc.stats["concurrency"] == 1
    assert sc.stats["mode"] == "open_container"


def test_transient_servux_failure_recovered_by_retry():
    positions = [(i, 64, 0) for i in range(10)]
    fail_once = {(2, 64, 0), (7, 64, 0)}
    mh = _DelayMinihud(delay=0.005, fail_once=fail_once)
    client = _FakeMfClient()
    sc = WarehouseScanner(client, mh, max_concurrent=8)

    async def _go():
        await sc.start_scan(positions)
        await sc._scan_task

    _run(_go())
    assert sc.state == ScanState.COMPLETED
    assert len(sc.results) == 10
    assert sc.stats["retried"] == 2
    assert sc.stats["retry_recovered"] == 2
    assert sc.stats["open_fallback_recovered"] == 0
    assert client.opened == []


def test_small_persistent_failure_uses_open_fallback():
    positions = [(i, 64, 0) for i in range(20)]
    fail_always = {(5, 64, 0)}
    mh = _DelayMinihud(delay=0.005, fail_always=fail_always)
    client = _FakeMfClient(open_delay=0.001)
    sc = WarehouseScanner(client, mh, max_concurrent=8)

    async def _go():
        await sc.start_scan(positions)
        await sc._scan_task

    _run(_go())
    assert sc.state == ScanState.COMPLETED
    assert len(sc.results) == 20
    assert sc.stats["open_fallback_recovered"] == 1
    assert client.opened == [(5, 64, 0)]


def test_massive_failure_skips_open_fallback_circuit_breaker():
    positions = [(i, 64, 0) for i in range(80)]
    fail_always = set(positions)
    mh = _DelayMinihud(delay=0.001, fail_always=fail_always)
    client = _FakeMfClient(open_delay=0.001)
    sc = WarehouseScanner(client, mh, max_concurrent=16)

    async def _go():
        await sc.start_scan(positions)
        await sc._scan_task

    _run(_go())
    assert sc.state == ScanState.COMPLETED
    assert len(sc.results) == 0
    assert client.opened == []


def test_cancel_stops_concurrent_scan_cleanly():
    positions = [(i, 64, 0) for i in range(100)]
    mh = _DelayMinihud(delay=0.05)
    sc = WarehouseScanner(_FakeMfClient(), mh, max_concurrent=8)

    async def _go():
        await sc.start_scan(positions)
        await asyncio.sleep(0.03)
        await sc.cancel()
        try:
            await sc._scan_task
        except asyncio.CancelledError:
            pass

    _run(_go())
    assert sc.state == ScanState.CANCELED
    assert len(sc.results) < 100


def test_persist_scan_results_zh_cache_and_stats():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    db.add(WarehouseModel(warehouse_id="wh-speed", name="速度测试仓"))
    db.commit()

    results = {}
    for i in range(50):
        items = [
            MaterialStack(item_id="minecraft:diamond", display_name="diamond", count=64, slot=0),
            MaterialStack(item_id="minecraft:stone", display_name="stone", count=32, slot=1),
        ]
        results[f"{i},64,0"] = ContainerSnapshot(
            x=i, y=64, z=0, container_type="chest", items=items, total_items=96,
        )

    summary = persist_scan_results(
        db, "wh-speed", results, total_containers=50, scanned_containers=50,
        failed_containers=0, status="finished",
    )
    assert summary["containers"] == 50
    assert summary["materials"] == 2
    assert summary["total_items"] == 4800
    assert summary["detail_rows"] == 100
    assert summary["persist_elapsed_s"] >= 0.0
    assert db.query(MaterialItemModel).count() == 2
    assert db.query(ContainerItemModel).count() == 50
    assert db.query(ContainerItemDetailModel).count() == 100
    d = db.query(ContainerItemDetailModel).filter_by(item_id="minecraft:diamond").first()
    assert d.item_name_zh == "钻石"
