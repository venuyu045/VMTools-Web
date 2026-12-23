"""2026-12-23 v0.4.0 地图画启停性能优化测试（22 号 §3 / P-1~P-5）。

跑法：
    cd /workspace/vmtools-app-preview/backend && /tmp/vmtools-venv/bin/python -m pytest tests/test_map_art_control_perf_20261223.py -q

覆盖：
  1. control_task start 快路径：monkeypatch execute_map_art_start 为慢协程 →
     asyncio.wait_for(control_task(...), timeout=0.5) 必须 <0.5s 返回（status=running）。
  2. 等 1.6s 后确认后台确实执行过（flag），_STARTING_TASKS 已清空；重复 start 400。
  3. 后台失败 / 异常：task.status=failed + error_message + _broadcast_task_queue。
  4. get_task 的 _placed_by_mat 30s TTL 缓存：连续两次只触发一次 GROUP BY；
     _placed_by_mat_cache_clear 后再次触发；control 改状态也会清缓存。
"""

from __future__ import annotations

import asyncio
import time

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import vmtools_next.data.models  # noqa: F401  # 注册全部 ORM 表
import vmtools_next.data.db as data_db
from vmtools_next.api.routers import build_map_art
from vmtools_next.data.db import Base
from vmtools_next.data.models.build_map_art import (
    MapArtBlockState,
    MapArtMaterial,
    MapArtTask,
)


def _new_env():
    """一套独立的内存 sqlite 引擎 + Session 工厂（参考 tests/test_app_api.py 的 Env）。"""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    return engine, Session


def _add_task(Session, task_id: str, *, status: str = "draft") -> None:
    """插入一条最小 MapArtTask（control_task 只读 status/started_at 等列）。"""
    with Session() as db:
        db.add(MapArtTask(
            task_id=task_id,
            name="性能测试任务",
            projection_file_path="/tmp/perf.litematic",
            projection_size_x=2,
            projection_size_y=1,
            projection_size_z=1,
            total_blocks=2,
            placed_blocks=0,
            status=status,
        ))
        db.commit()


@pytest.fixture(autouse=True)
def _clean_global_state():
    """每个用例前后清全局缓存 / 重入集合，避免跨用例污染。"""
    build_map_art._placed_by_mat_cache_clear()
    build_map_art._STARTING_TASKS.clear()
    yield
    build_map_art._placed_by_mat_cache_clear()
    build_map_art._STARTING_TASKS.clear()


@pytest.mark.asyncio
async def test_control_start_fast_path_returns_within_half_second(monkeypatch):
    """P-1：control_task start 快路径 <0.5s 返回，1.6s 后后台确实执行过。"""
    task_id = "t-perf-fast-1"
    engine, Session = _new_env()
    _add_task(Session, task_id)

    called = {"count": 0}

    async def slow_start(_task_id, _db):
        # 模拟 execute_map_art_start 的秒级耗时（不能阻塞 HTTP）
        await asyncio.sleep(1.5)
        called["count"] += 1
        return True, "started"

    monkeypatch.setattr(build_map_art, "execute_map_art_start", slow_start)
    monkeypatch.setattr(data_db, "get_session_factory", lambda: Session)

    db = Session()
    try:
        t0 = time.monotonic()
        result = await asyncio.wait_for(
            build_map_art.control_task(
                task_id,
                build_map_art.TaskControlRequest(action="start"),
                db=db,
                user=None,
            ),
            timeout=0.5,
        )
        elapsed = time.monotonic() - t0

        # wait_for(timeout=0.5) 正常返回（未抛 TimeoutError）即证明 <0.5s 返回；
        # 这里只加一个宽松兜底（宿主机高负载时单调时钟可能抖动）。
        assert elapsed < 1.0, f"control_task start 快路径用了 {elapsed:.3f}s（应 <0.5s）"
        assert result == {
            "task_id": task_id,
            "status": "running",
            "message": "已提交启动，正在准备…",
        }
        assert task_id in build_map_art._STARTING_TASKS

        # 同一 task 后台启动还没结束时再来一次 start → 现有状态校验 400（防重入）
        with pytest.raises(HTTPException) as excinfo:
            await build_map_art.control_task(
                task_id,
                build_map_art.TaskControlRequest(action="start"),
                db=db,
                user=None,
            )
        assert excinfo.value.status_code == 400

        # 等 1.6s：后台慢协程应已执行完毕，flag 置上、集合已清
        await asyncio.sleep(1.6)
        assert called["count"] == 1, "后台 execute_map_art_start 没有执行"
        assert task_id not in build_map_art._STARTING_TASKS

        with Session() as db2:
            row = db2.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
            assert row.status == "running"
            assert row.started_at is not None
    finally:
        db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_control_start_fast_path_background_failure_marks_failed(monkeypatch):
    """P-1 失败回滚：后台 execute_map_art_start 返回 (False,msg) → task 置 failed。"""
    task_id = "t-perf-fail-1"
    engine, Session = _new_env()
    _add_task(Session, task_id)

    async def failing_start(_task_id, _db):
        await asyncio.sleep(0.05)
        return False, "没有可用的 Mineflayer Bot（未连接）"

    broadcast_calls = []

    async def fake_broadcast():
        broadcast_calls.append(1)

    monkeypatch.setattr(build_map_art, "execute_map_art_start", failing_start)
    monkeypatch.setattr(build_map_art, "_broadcast_task_queue", fake_broadcast)
    monkeypatch.setattr(data_db, "get_session_factory", lambda: Session)

    db = Session()
    try:
        result = await asyncio.wait_for(
            build_map_art.control_task(
                task_id,
                build_map_art.TaskControlRequest(action="start"),
                db=db,
                user=None,
            ),
            timeout=0.5,
        )
        assert result["status"] == "running"

        # 等后台失败回滚落库
        status = None
        error_message = None
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            with Session() as db2:
                row = db2.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
                status = row.status
                error_message = row.error_message
            if status == "failed":
                break
            await asyncio.sleep(0.01)

        assert status == "failed"
        assert error_message == "没有可用的 Mineflayer Bot（未连接）"
        assert task_id not in build_map_art._STARTING_TASKS
        assert len(broadcast_calls) >= 2  # 快路径返回前 1 次 + 后台失败 1 次
    finally:
        db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_control_resume_without_coordinator_fast_path(monkeypatch):
    """P-1：无协调器 resume 同走快路径（不 await execute_map_art_start）。"""
    task_id = "t-perf-resume-1"
    engine, Session = _new_env()
    _add_task(Session, task_id, status="paused")

    called = {"count": 0}

    async def slow_start(_task_id, _db):
        await asyncio.sleep(1.5)
        called["count"] += 1
        return True, "started"

    monkeypatch.setattr(build_map_art, "execute_map_art_start", slow_start)
    monkeypatch.setattr(data_db, "get_session_factory", lambda: Session)

    db = Session()
    try:
        t0 = time.monotonic()
        result = await asyncio.wait_for(
            build_map_art.control_task(
                task_id,
                build_map_art.TaskControlRequest(action="resume"),
                db=db,
                user=None,
            ),
            timeout=0.5,
        )
        assert time.monotonic() - t0 < 1.0
        assert result == {
            "task_id": task_id,
            "status": "running",
            "message": "已提交启动，正在准备…",
        }

        await asyncio.sleep(1.6)
        assert called["count"] == 1
        assert task_id not in build_map_art._STARTING_TASKS
    finally:
        db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_control_start_background_exception_marks_failed(monkeypatch):
    """P-1 失败回滚：后台协程抛异常也不能留 running 卡死 → 置 failed。"""
    task_id = "t-perf-exc-1"
    engine, Session = _new_env()
    _add_task(Session, task_id)

    async def boom_start(_task_id, _db):
        await asyncio.sleep(0.01)
        raise RuntimeError("模拟后台启动异常")

    monkeypatch.setattr(build_map_art, "execute_map_art_start", boom_start)
    monkeypatch.setattr(data_db, "get_session_factory", lambda: Session)

    db = Session()
    try:
        result = await asyncio.wait_for(
            build_map_art.control_task(
                task_id,
                build_map_art.TaskControlRequest(action="start"),
                db=db,
                user=None,
            ),
            timeout=0.5,
        )
        assert result["status"] == "running"

        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            with Session() as db2:
                row = db2.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
                if row.status == "failed":
                    break
            await asyncio.sleep(0.01)

        with Session() as db2:
            row = db2.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
            assert row.status == "failed"
            assert "模拟后台启动异常" in (row.error_message or "")
        assert task_id not in build_map_art._STARTING_TASKS
    finally:
        db.close()
        engine.dispose()


def _add_block_state_fixture(Session, task_id: str) -> None:
    """给 get_task 的 _placed_by_mat 聚合准备 2 个方块 + 1 条材料。"""
    with Session() as db:
        db.add_all([
            MapArtBlockState(
                task_id=task_id, x=0, y=64, z=0,
                expected_block="minecraft:white_wool", placed=True,
            ),
            MapArtBlockState(
                task_id=task_id, x=1, y=64, z=0,
                expected_block="minecraft:white_wool", placed=False,
            ),
            MapArtMaterial(
                task_id=task_id, item_id="minecraft:white_wool",
                display_name="白色羊毛", required_count=2,
            ),
        ])
        db.commit()


@pytest.mark.asyncio
async def test_get_task_placed_by_mat_cache_30s_ttl(monkeypatch):
    """P-2/P-3：连续两次 get_task 只触发一次 expected_block 聚合；clear 后再触发。"""
    task_id = "t-perf-cache-1"
    engine, Session = _new_env()
    _add_task(Session, task_id, status="running")
    _add_block_state_fixture(Session, task_id)

    agg_sql: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _count_groupby(conn, cursor, statement, parameters, context, executemany):
        # 只数 _placed_by_mat 的全表聚合 SQL（map_art_block_states + GROUP BY）
        if "MAP_ART_BLOCK_STATES" in statement.upper() and "GROUP BY" in statement.upper():
            agg_sql.append(statement)

    try:
        with Session() as db:
            first = build_map_art.get_task(task_id, db=db, user=None)
            assert len(agg_sql) == 1, "第一次 get_task 应触发一次 _placed_by_mat 聚合"
            assert first["materials"][0]["placed"] == 1

            # 第二次命中 30s TTL 缓存 → 不再跑 GROUP BY
            second = build_map_art.get_task(task_id, db=db, user=None)
            assert len(agg_sql) == 1, "第二次 get_task 不应再查询（应命中缓存）"
            assert second["materials"][0]["placed"] == 1

            # 手动 clear → 再查一次才重新聚合
            build_map_art._placed_by_mat_cache_clear(task_id)
            assert build_map_art._placed_by_mat_cache_get(task_id) is None
            build_map_art.get_task(task_id, db=db, user=None)
            assert len(agg_sql) == 2

            # v0.4.0 QA P0-1：control 只改 task 状态、不改 placed → 不应清缓存
            #（清了的话 control 后第一发 fetchTask 又要跑 5.8s 全表 GROUP BY）。
            await build_map_art.control_task(
                task_id,
                build_map_art.TaskControlRequest(action="pause"),
                db=db,
                user=None,
            )
            assert build_map_art._placed_by_mat_cache_get(task_id) is not None
            build_map_art.get_task(task_id, db=db, user=None)
            assert len(agg_sql) == 2, "control 后 get_task 应继续命中缓存，不得重新聚合"
    finally:
        engine.dispose()


def test_placed_by_mat_cache_ttl_expires_after_30s():
    """P-2：缓存超过 30s TTL 视为未命中（纯缓存函数级测试）。"""
    build_map_art._placed_by_mat_cache_set("t-perf-ttl", {"minecraft:white_wool": 3}, now=100.0)
    assert build_map_art._placed_by_mat_cache_get("t-perf-ttl", now=129.9) == {
        "minecraft:white_wool": 3,
    }
    assert build_map_art._placed_by_mat_cache_get("t-perf-ttl", now=130.0) is None


@pytest.mark.asyncio
async def test_start_map_art_task_heavy_build_targets_does_not_block_event_loop(monkeypatch):
    """v0.4.0 QA P0-2：start_map_art_task 的同步全表段（build_targets）必须走 asyncio.to_thread。

    构造一个 0.5s 的同步 build_targets（time.sleep 模拟 .all() 全表）→ 同时 0.05s 的
    asyncio.sleep 心跳必须按时恢复（<0.25s）；若不 to_thread，整个事件循环会被冻 0.5s。
    """
    from types import SimpleNamespace
    from vmtools_next.core import map_art_printer_bridge as bridge
    from vmtools_next.core.map_art import settings as settings_mod
    from vmtools_next.core.map_art import stream_targets as st_mod

    task_id = "t-perf-heartbeat-1"
    engine, Session = _new_env()
    _add_task(Session, task_id)

    class _FakeStore:
        def __init__(self, _task_id):
            self._task_id = _task_id

        def load_task_config(self):
            return {}

    def _slow_build_targets(_db, _task_id):
        time.sleep(0.5)
        return []

    monkeypatch.setattr(bridge, "build_targets", _slow_build_targets)
    monkeypatch.setattr(st_mod, "should_stream", lambda _db, _tid: False)
    monkeypatch.setattr(settings_mod.MapArtSettings, "load", classmethod(lambda cls: settings_mod.MapArtSettings()))
    monkeypatch.setattr("vmtools_next.core.map_art.store.MapArtStore", _FakeStore)
    import sys
    import types

    fake_main = types.ModuleType("vmtools_next.main")
    fake_main.get_plugin_manager = lambda: SimpleNamespace(plugins={"printer": object()})
    monkeypatch.setitem(sys.modules, "vmtools_next.main", fake_main)

    db = Session()
    try:
        t0 = time.monotonic()
        task = asyncio.create_task(bridge.start_map_art_task(task_id, db, {"bot-x": ("X", object())}))
        await asyncio.sleep(0.05)
        lag = time.monotonic() - t0
        assert lag < 0.25, f"事件循环被同步 build_targets 冻了 {lag:.2f}s（应 to_thread）"
        ok, _msg = await task
        assert ok is False  # build_targets 返回 [] → 无方块数据（走到这里说明没被冻）
    finally:
        db.close()
        engine.dispose()
