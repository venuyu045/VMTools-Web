"""调度队列 dispatch_task_queue 接入 TaskScheduler 回归测试。

验证目标：
1. 默认开关（关闭）时完全沿用原有按 created_at 派发行为，不消费 dispatch_task_queue。
2. 开关开启时严格按 priority DESC, seq ASC, created_at ASC 消费排队项，并流转 status: queued -> running -> done。
3. 队列指定 bot_id 时自动创建/恢复 MapArtBotAssignment，且 _bot_busy 能识别队列 running 占用。
4. 两个调度器并发抢占同一条队列项时，条件 UPDATE 保证只有一个能认领成功。
5. 对应任务不存在或已终态时自动收口为 done，不阻塞队头。
6. warehouse_incremental.sanitize_reported_items 在满 512 种物品时仍正确合并未带 minecraft: 前缀的同名物品。
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.core import task_scheduler as ts_mod
from vmtools_next.core.task_scheduler import TaskScheduler
from vmtools_next.core.warehouse_incremental import sanitize_reported_items
from vmtools_next.data.db import Base
from vmtools_next.data.models.build_map_art import MapArtBotAssignment, MapArtTask
from vmtools_next.data.models.dispatch import DispatchTaskQueue
from vmtools_next.data.models.logistics import LogisticsTaskRunModel
from vmtools_next.data.models.warehouse import ScanQueueModel, WarehouseModel  # noqa: F401


@pytest.fixture()
def isolated_db(monkeypatch, tmp_path):
    """为每条用例提供独立的 SQLite 文件库（支持跨会话并发 UPDATE 验证）。"""
    db_path = tmp_path / "dispatch_wiring.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    monkeypatch.setattr(ts_mod, "get_session_factory", lambda: factory)
    yield factory
    engine.dispose()


def _make_map_art_task(db, task_id: str, created_at: datetime, status: str = "pending") -> MapArtTask:
    task = MapArtTask(
        task_id=task_id,
        name=f"task-{task_id}",
        projection_file_path=f"/tmp/{task_id}.litematic",
        status=status,
        created_at=created_at,
    )
    db.add(task)
    db.commit()
    return task


def test_disabled_switch_keeps_legacy_created_at_order(isolated_db, monkeypatch):
    """开关关闭时忽略 dispatch_task_queue，仍按 MapArtTask.created_at 最早派发。"""
    monkeypatch.delenv("VMT_DISPATCH_QUEUE_ENABLED", raising=False)
    t0 = datetime(2026, 12, 29, 0, 0, tzinfo=timezone.utc)
    db = isolated_db()
    try:
        _make_map_art_task(db, "old001", t0)
        _make_map_art_task(db, "new002", t0 + timedelta(seconds=10))
        q = DispatchTaskQueue(
            bot_id="bot-a",
            task_type="map_art",
            task_id="new002",
            priority=99,
            seq=0,
            status="queued",
            created_at=t0,
        )
        db.add(q)
        db.commit()

        scheduler = TaskScheduler(max_concurrent_build=1, dispatch_queue_enabled=False)
        picked = scheduler._pick_map_art_candidates_sync()
        assert picked == ["old001"]

        db.expire_all()
        assert db.query(DispatchTaskQueue).first().status == "queued"
        assert scheduler._bot_busy("bot-a", db) is False
    finally:
        db.close()


def test_enabled_switch_respects_priority_and_seq_and_assigns_bot(isolated_db):
    """开关开启时按 priority DESC, seq ASC, created_at ASC 消费并写入 Bot 分配。"""
    t0 = datetime(2026, 12, 29, 1, 0, tzinfo=timezone.utc)
    db = isolated_db()
    try:
        _make_map_art_task(db, "t_low", t0)
        _make_map_art_task(db, "t_hi2", t0 + timedelta(seconds=5))
        _make_map_art_task(db, "t_hi1", t0 + timedelta(seconds=10))
        db.add_all([
            DispatchTaskQueue(bot_id="bot-1", task_type="map_art", task_id="t_low", priority=0, seq=0, status="queued", created_at=t0),
            DispatchTaskQueue(bot_id="bot-2", task_type="map_art", task_id="t_hi2", priority=10, seq=2, status="queued", created_at=t0),
            DispatchTaskQueue(bot_id="bot-3", task_type="map_art", task_id="t_hi1", priority=10, seq=1, status="queued", created_at=t0),
        ])
        db.commit()

        scheduler = TaskScheduler(max_concurrent_build=1, dispatch_queue_enabled=True)
        picked = scheduler._pick_map_art_candidates_sync()
        assert picked == ["t_hi1"]

        db.expire_all()
        q1 = db.query(DispatchTaskQueue).filter_by(task_id="t_hi1").first()
        q2 = db.query(DispatchTaskQueue).filter_by(task_id="t_hi2").first()
        assert q1.status == "running"
        assert q2.status == "queued"
        assert scheduler._bot_busy("bot-3", db) is True
        assign = db.query(MapArtBotAssignment).filter_by(task_id="t_hi1", bot_id="bot-3").first()
        assert assign is not None
        assert assign.state == "idle"
    finally:
        db.close()


def test_sync_dispatch_queue_marks_terminal_tasks_done(isolated_db):
    """地图画、物流、扫描任务进入终态后，对应 running 队列项自动收口为 done。"""
    db = isolated_db()
    try:
        t0 = datetime.now(timezone.utc)
        _make_map_art_task(db, "ma_done", t0, status="completed")
        db.add(LogisticsTaskRunModel(run_id="lg_fail", template_id="tpl-1", bot_id="bot-l", status="failed"))
        db.add(ScanQueueModel(queue_id="sc_done", warehouse_id="wh1", bot_id="bot-s", status="completed"))
        db.add_all([
            DispatchTaskQueue(bot_id="bot-m", task_type="map_art", task_id="ma_done", status="running"),
            DispatchTaskQueue(bot_id="bot-l", task_type="logistics", task_id="lg_fail", status="running"),
            DispatchTaskQueue(bot_id="bot-s", task_type="scan", task_id="sc_done", status="running"),
            DispatchTaskQueue(bot_id="bot-x", task_type="map_art", task_id="missing_task", status="running"),
        ])
        db.commit()

        scheduler = TaskScheduler(dispatch_queue_enabled=True)
        changed = scheduler._sync_dispatch_queue_status_sync()
        assert changed == 4

        db.expire_all()
        statuses = {row.task_id: row.status for row in db.query(DispatchTaskQueue).all()}
        assert statuses == {
            "ma_done": "done",
            "lg_fail": "done",
            "sc_done": "done",
            "missing_task": "done",
        }
    finally:
        db.close()


def test_dead_queue_entry_does_not_block_head_and_no_double_claim(isolated_db):
    """不存在或已完成的队头自动置 done，且重复认领只成功一次。"""
    t0 = datetime.now(timezone.utc)
    db = isolated_db()
    try:
        _make_map_art_task(db, "valid01", t0)
        db.add_all([
            DispatchTaskQueue(bot_id="bot-1", task_type="map_art", task_id="ghost01", priority=100, seq=0, status="queued"),
            DispatchTaskQueue(bot_id="bot-2", task_type="map_art", task_id="valid01", priority=50, seq=1, status="queued"),
        ])
        db.commit()

        s1 = TaskScheduler(max_concurrent_build=1, dispatch_queue_enabled=True)
        s2 = TaskScheduler(max_concurrent_build=1, dispatch_queue_enabled=True)
        assert s1._pick_map_art_candidates_sync() == ["valid01"]
        assert s2._pick_map_art_candidates_sync() == []

        db.expire_all()
        assert db.query(DispatchTaskQueue).filter_by(task_id="ghost01").first().status == "done"
        assert db.query(DispatchTaskQueue).filter_by(task_id="valid01").first().status == "running"
    finally:
        db.close()


def test_env_var_enables_dispatch_queue(isolated_db, monkeypatch):
    """VMT_DISPATCH_QUEUE_ENABLED=1 时自动开启调度队列消费。"""
    monkeypatch.setenv("VMT_DISPATCH_QUEUE_ENABLED", "1")
    scheduler = TaskScheduler()
    assert scheduler._dispatch_queue_enabled is True
    monkeypatch.setenv("VMT_DISPATCH_QUEUE_ENABLED", "0")
    scheduler_off = TaskScheduler()
    assert scheduler_off._dispatch_queue_enabled is False


def test_start_map_art_failure_closes_running_queue_row(isolated_db, monkeypatch):
    """启动失败时，对应 running 队列项即时收口为 done。"""
    from vmtools_next.api.routers import build_map_art as bma

    async def _fake_fail(task_id, db):
        return False, "mock start failure"

    monkeypatch.setattr(bma, "execute_map_art_start", _fake_fail)

    db = isolated_db()
    try:
        t0 = datetime.now(timezone.utc)
        _make_map_art_task(db, "fail001", t0, status="running")
        db.add(DispatchTaskQueue(bot_id="bot-1", task_type="map_art", task_id="fail001", status="running"))
        db.commit()

        scheduler = TaskScheduler(max_concurrent_build=1, dispatch_queue_enabled=True)
        asyncio.run(scheduler._start_map_art("fail001"))

        db.expire_all()
        assert db.query(MapArtTask).filter_by(task_id="fail001").first().status == "failed"
        assert db.query(DispatchTaskQueue).filter_by(task_id="fail001").first().status == "done"
    finally:
        db.close()


def test_sanitize_reported_items_normalizes_before_cap():
    """满 512 种物品后，未带 minecraft: 前缀的同名物品仍能正确累加而非提前 break。"""
    items = [{"item_id": f"minecraft:item_{i}", "count": 1} for i in range(512)]
    items.append({"item_id": "item_0", "count": 7})
    items.append({"item_id": "minecraft:overflow_item", "count": 9})

    agg = sanitize_reported_items(items)
    assert len(agg) == 512
    assert agg["minecraft:item_0"][1] == 8
    assert "minecraft:overflow_item" not in agg
