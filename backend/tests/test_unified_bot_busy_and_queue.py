"""统一 Bot 占用与全类型调度队列 回归测试（2026-12-29 · t8x3df）。

验证目标：
1. TaskScheduler._bot_busy 把 ScanQueueModel(status in running/paused) 算作占用
   （扫描 ↔ 地图画/物流 双向防抢 Bot）。
2. ScanQueueManager.enqueue 在 Bot 被地图画 / 物流占用时拒绝入队。
3. ScanQueueManager._schedule_once/_claim 派发时也会检查 TaskScheduler._bot_busy。
4. dispatch_queue_enabled 时，logistics 走 dispatch_task_queue 的
   priority DESC, seq ASC, created_at ASC 原子消费；scan 同样可按此顺序消费。
5. 开关关闭时不消费 dispatch_task_queue（旧行为不变）。
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.core import task_scheduler as ts_mod
from vmtools_next.core import scan_queue_manager as sqm_mod
from vmtools_next.core.scan_queue_manager import ScanQueueManager
from vmtools_next.core.task_scheduler import TaskScheduler
from vmtools_next.data.db import Base
from vmtools_next.data.models.build_map_art import MapArtBotAssignment, MapArtTask
from vmtools_next.data.models.dispatch import DispatchTaskQueue
from vmtools_next.data.models.logistics import LogisticsTaskRunModel
from vmtools_next.data.models.warehouse import ScanQueueModel, WarehouseModel


@pytest.fixture()
def isolated_db(monkeypatch, tmp_path):
    """独立 SQLite 文件库：TaskScheduler / ScanQueueManager 的 get_session_factory 都指过来。"""
    db_path = tmp_path / "unified_bot_busy.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    monkeypatch.setattr(ts_mod, "get_session_factory", lambda: factory)
    monkeypatch.setattr(sqm_mod, "get_session_factory", lambda: factory)
    yield factory
    engine.dispose()


def _mapart_running(db, task_id: str = "ma-1", bot_id: str = "bot-m") -> None:
    """造一条 running 地图画任务 + 未释放的 Bot 分配。"""
    db.add(MapArtTask(task_id=task_id, name="t", projection_file_path="/tmp/x.litematic", status="running"))
    db.add(MapArtBotAssignment(task_id=task_id, bot_id=bot_id, state="placing"))
    db.commit()


def test_bot_busy_includes_scan_queue_running_and_paused(isolated_db):
    """_bot_busy 必须把扫描队列 running/paused 当成占用 → 地图画/物流不会再抢同一 Bot。"""
    db = isolated_db()
    try:
        sched = TaskScheduler(dispatch_queue_enabled=False)
        db.add(ScanQueueModel(queue_id="sq-run", warehouse_id="wh1", bot_id="bot-s", status="running"))
        db.commit()
        assert sched._bot_busy("bot-s", db) is True
        db.query(ScanQueueModel).filter_by(queue_id="sq-run").first().status = "paused"
        db.commit()
        assert sched._bot_busy("bot-s", db) is True
        db.query(ScanQueueModel).filter_by(queue_id="sq-run").first().status = "completed"
        db.commit()
        assert sched._bot_busy("bot-s", db) is False
    finally:
        db.close()


def test_scan_enqueue_rejects_bot_occupied_by_mapart_or_logistics(isolated_db, monkeypatch):
    """ScanQueueManager.enqueue：Bot 正被地图画/物流占用 → 拒绝入队（扫描不得反向抢 Bot）。"""
    db = isolated_db()
    try:
        db.add(WarehouseModel(warehouse_id="wh1", name="仓库一"))
        db.commit()
        _mapart_running(db, "ma-1", "bot-m")
        db.add(LogisticsTaskRunModel(run_id="lg-1", template_id="tpl-1", bot_id="bot-l", status="running"))
        db.commit()

        mgr = ScanQueueManager(max_concurrent_scans=1)

        async def _noop():
            return None

        monkeypatch.setattr(mgr, "_broadcast_queue", _noop)

        r1 = asyncio.run(mgr.enqueue("wh1", "bot-m"))
        assert r1["ok"] is False and "占用" in r1.get("error", "")
        r2 = asyncio.run(mgr.enqueue("wh1", "bot-l"))
        assert r2["ok"] is False and "占用" in r2.get("error", "")

        db.expire_all()
        assert db.query(ScanQueueModel).count() == 0, "被拒绝的入队不得写 scan_queue 行"
    finally:
        db.close()


def test_scan_schedule_once_skips_bot_busy_mapart(isolated_db, monkeypatch):
    """ScanQueueManager._schedule_once 的 _claim 要查统一占用：地图画在跑的 Bot 不派扫描。"""
    db = isolated_db()
    try:
        db.add(WarehouseModel(warehouse_id="wh1", name="仓库一"))
        db.add(ScanQueueModel(queue_id="sq-1", warehouse_id="wh1", bot_id="bot-m", status="pending"))
        db.commit()
        _mapart_running(db, "ma-1", "bot-m")

        mgr = ScanQueueManager(max_concurrent_scans=1)

        async def _noop():
            return None

        monkeypatch.setattr(mgr, "_broadcast_queue", _noop)
        asyncio.run(mgr._schedule_once())

        db.expire_all()
        assert db.query(ScanQueueModel).filter_by(queue_id="sq-1").first().status == "pending"
    finally:
        db.close()


def test_pick_logistics_skips_bot_busy_by_scan(isolated_db):
    """反方向：扫描 running 占用的 Bot，物流候选也必须跳过（ScanQueue → TaskScheduler）。"""
    db = isolated_db()
    try:
        db.add(ScanQueueModel(queue_id="sq-1", warehouse_id="wh1", bot_id="bot-x", status="running"))
        db.add(LogisticsTaskRunModel(run_id="lg-1", template_id="tpl-1", bot_id="bot-x", status="pending"))
        db.commit()
        sched = TaskScheduler(max_concurrent_logistics=1, dispatch_queue_enabled=False)
        assert sched._pick_logistics_candidates_sync() == []
    finally:
        db.close()


def test_logistics_dispatch_queue_priority_and_atomic_claim(isolated_db):
    """dispatch 开启：logistics 按 priority DESC / seq ASC / created_at ASC 消费并原子置 running。"""
    db = isolated_db()
    try:
        t0 = datetime(2026, 12, 29, 1, 0, tzinfo=timezone.utc)
        for rid, bot in [("lg-low", "bot-1"), ("lg-hi2", "bot-2"), ("lg-hi1", "bot-3")]:
            db.add(LogisticsTaskRunModel(run_id=rid, template_id="tpl", bot_id=bot, status="pending"))
        db.add_all([
            DispatchTaskQueue(bot_id="bot-1", task_type="logistics", task_id="lg-low", priority=0,
                              seq=0, status="queued", created_at=t0),
            DispatchTaskQueue(bot_id="bot-2", task_type="logistics", task_id="lg-hi2", priority=10,
                              seq=2, status="queued", created_at=t0),
            DispatchTaskQueue(bot_id="bot-3", task_type="logistics", task_id="lg-hi1", priority=10,
                              seq=1, status="queued", created_at=t0),
        ])
        db.commit()
        sched = TaskScheduler(max_concurrent_logistics=1, dispatch_queue_enabled=True)
        picked = sched._pick_logistics_candidates_sync()
        assert picked == ["lg-hi1"]
        db.expire_all()
        assert db.query(DispatchTaskQueue).filter_by(task_id="lg-hi1").first().status == "running"
        assert db.query(DispatchTaskQueue).filter_by(task_id="lg-hi2").first().status == "queued"
        assert db.query(LogisticsTaskRunModel).filter_by(run_id="lg-hi1").first().status == "running"
    finally:
        db.close()


def test_scan_dispatch_queue_is_consumed_by_scan_manager(isolated_db, monkeypatch):
    """dispatch 开启：ScanQueueManager._schedule_once 先按 dispatch_task_queue 消费 scan（优先级序）。"""
    db = isolated_db()
    try:
        db.add(WarehouseModel(warehouse_id="wh1", name="仓库一"))
        db.add_all([
            ScanQueueModel(queue_id="sq-low", warehouse_id="wh1", bot_id="bot-1", status="pending"),
            ScanQueueModel(queue_id="sq-hi", warehouse_id="wh1", bot_id="bot-2", status="pending"),
        ])
        db.add_all([
            DispatchTaskQueue(bot_id="bot-1", task_type="scan", task_id="sq-low", priority=0,
                              seq=0, status="queued"),
            DispatchTaskQueue(bot_id="bot-2", task_type="scan", task_id="sq-hi", priority=99,
                              seq=0, status="queued"),
        ])
        db.commit()
        sched = TaskScheduler(max_concurrent_build=1, dispatch_queue_enabled=True)
        monkeypatch.setattr(ts_mod, "get_task_scheduler", lambda: sched)

        mgr = ScanQueueManager(max_concurrent_scans=1)
        started = []

        async def _fake_start(queue_id):
            started.append(queue_id)

        monkeypatch.setattr(mgr, "_start_scan", _fake_start)

        async def _noop():
            return None

        monkeypatch.setattr(mgr, "_broadcast_queue", _noop)
        asyncio.run(mgr._schedule_once())
        assert started == ["sq-hi"], "应按 dispatch 队列 priority 先消费 sq-hi"
        db.expire_all()
        assert db.query(ScanQueueModel).filter_by(queue_id="sq-hi").first().status == "running"
        assert db.query(ScanQueueModel).filter_by(queue_id="sq-low").first().status == "pending"
        assert db.query(DispatchTaskQueue).filter_by(task_id="sq-hi").first().status == "running"
    finally:
        db.close()


def test_dispatch_queue_disabled_keeps_legacy_scan_order(isolated_db, monkeypatch):
    """开关关闭：ScanQueueManager 不消费 dispatch_task_queue，仍按 created_at 派发。"""
    db = isolated_db()
    try:
        db.add(WarehouseModel(warehouse_id="wh1", name="仓库一"))
        t0 = datetime(2026, 12, 29, 0, 0, tzinfo=timezone.utc)
        db.add_all([
            ScanQueueModel(queue_id="sq-old", warehouse_id="wh1", bot_id="bot-a", status="pending", created_at=t0),
            ScanQueueModel(queue_id="sq-new", warehouse_id="wh1", bot_id="bot-b", status="pending",
                           created_at=t0 + timedelta(seconds=10)),
            DispatchTaskQueue(bot_id="bot-b", task_type="scan", task_id="sq-new", priority=99,
                              status="queued", created_at=t0),
        ])
        db.commit()
        sched = TaskScheduler(dispatch_queue_enabled=False)
        monkeypatch.setattr(ts_mod, "get_task_scheduler", lambda: sched)
        mgr = ScanQueueManager(max_concurrent_scans=1)
        started = []

        async def _fake_start(queue_id):
            started.append(queue_id)

        monkeypatch.setattr(mgr, "_start_scan", _fake_start)
        asyncio.run(mgr._schedule_once())
        assert started == ["sq-old"], "开关关闭应按旧的 created_at 顺序派发"
        db.expire_all()
        assert db.query(DispatchTaskQueue).first().status == "queued"
    finally:
        db.close()
