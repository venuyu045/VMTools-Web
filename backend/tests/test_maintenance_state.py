"""core/maintenance_state.py 单测（契约三/五：三态机 + 两层探测 + 暂停/恢复）。

用内存 SQLite，直接向 MaintenanceStateMachine 传 db，并注入 ping_fn/login_fn
（避免真实网络）。覆盖：
  - 初始 RUNNING / 配置更新
  - 连续失败达阈值 → SUSPECTED
  - ping 不通 → MAINTENANCE 且暂停 running 任务（PAUSED_BY_MAINTENANCE）+ 落历史
  - ping 通 + 登录成功 → RUNNING，仅恢复 PAUSED_BY_MAINTENANCE（绝不恢复 PAUSED_BY_USER）
  - ping 通 + 登录失败 → 个体问题，不判维护
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.data.db import Base
from vmtools_next.data import models  # noqa: F401
from vmtools_next.data.models.build_map_art import MapArtTask
from vmtools_next.core.dispatch_contract import PauseReason, ServerState
from vmtools_next.core.maintenance_state import (
    get_maintenance_state,
    reset_maintenance_state_for_tests,
)


def make_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def mk_task(db, task_id, status, pause_reason=None):
    t = MapArtTask(task_id=task_id, name="t", projection_file_path="/x.litematic",
                   status=status, pause_reason=pause_reason, total_blocks=100,
                   placed_blocks=10)
    db.add(t)
    db.commit()
    return t


@pytest.fixture(autouse=True)
def _reset_singleton():
    reset_maintenance_state_for_tests()
    yield
    reset_maintenance_state_for_tests()


def test_initial_running_and_config_update():
    db = make_session()
    try:
        m = get_maintenance_state()
        st = m.get_status(db)
        assert st["state"] == ServerState.RUNNING
        assert st["consecutive_failures"] == 0
        assert st["failure_threshold"] >= 1

        st2 = m.update_config(db, failure_threshold=5, probe_interval_s=120, probe_bot_id="probe-1")
        assert st2["failure_threshold"] == 5
        assert st2["probe_interval_s"] == 120
        assert st2["probe_bot_id"] == "probe-1"
    finally:
        db.close()


def test_failure_threshold_to_suspected():
    db = make_session()
    try:
        m = get_maintenance_state()
        m.update_config(db, failure_threshold=2)
        m.report_connection_failure("bot-a", "disconnect", db=db)
        assert m.get_status(db)["state"] == ServerState.RUNNING
        m.report_connection_failure("bot-a", "disconnect", db=db)
        st = m.get_status(db)
        assert st["state"] == ServerState.SUSPECTED
        assert st["consecutive_failures"] == 2
    finally:
        db.close()


@pytest.mark.asyncio
async def test_ping_fail_to_maintenance_and_pause_task():
    db = make_session()
    try:
        mk_task(db, "task-run", "running")
        m = get_maintenance_state()

        async def _ping_fail():
            return (False, "端口拒绝连接")

        async def _login_ok():
            return (True, "login ok")

        st = await m.probe(db=db, ping_fn=_ping_fail, login_fn=_login_ok)
        assert st["state"] == ServerState.MAINTENANCE
        st_h = m.get_status(db, include_history=True)
        assert st_h["history"], "应写入 dispatch_probe_history"
        assert st_h["history"][0]["method"] == "ping"
        assert st_h["history"][0]["ok"] is False

        t = db.query(MapArtTask).filter(MapArtTask.task_id == "task-run").first()
        assert t.status == "paused"
        assert t.pause_reason == PauseReason.PAUSED_BY_MAINTENANCE
    finally:
        db.close()


@pytest.mark.asyncio
async def test_recovery_resumes_only_maintenance_paused():
    db = make_session()
    try:
        m = get_maintenance_state()
        mk_task(db, "task-maint", "running")
        # 先进入 MAINTENANCE（暂停 task-maint，标 PAUSED_BY_MAINTENANCE）
        await m.probe(db=db, ping_fn=lambda: (False, "down"), login_fn=lambda: (True, "ok"))
        t_maint = db.query(MapArtTask).filter(MapArtTask.task_id == "task-maint").first()
        assert t_maint.pause_reason == PauseReason.PAUSED_BY_MAINTENANCE

        # 另一个「用户手动暂停」任务
        mk_task(db, "task-user", "paused", pause_reason=PauseReason.PAUSED_BY_USER)

        # 恢复：ping 通 + 登录成功 → RUNNING，仅恢复维护任务
        await m.probe(db=db, ping_fn=lambda: (True, "端口可达"), login_fn=lambda: (True, "登录成功"))
        st = m.get_status(db)
        assert st["state"] == ServerState.RUNNING

        tm = db.query(MapArtTask).filter(MapArtTask.task_id == "task-maint").first()
        tu = db.query(MapArtTask).filter(MapArtTask.task_id == "task-user").first()
        assert tm.status == "pending" and tm.pause_reason is None
        assert tu.status == "paused" and tu.pause_reason == PauseReason.PAUSED_BY_USER
    finally:
        db.close()


@pytest.mark.asyncio
async def test_ping_ok_login_fail_is_individual_not_maintenance():
    db = make_session()
    try:
        m = get_maintenance_state()
        st = await m.probe(db=db, ping_fn=lambda: (True, "端口可达"),
                           login_fn=lambda: (False, "备用bot登录失败"))
        # 端口可达但登录失败 = 个体问题，不判维护
        assert st["state"] == ServerState.RUNNING
        st_h = m.get_status(db, include_history=True)
        assert st_h["history"][0]["method"] == "login"
        assert st_h["history"][0]["ok"] is False
    finally:
        db.close()


@pytest.mark.asyncio
async def test_report_connection_success_resets_suspected():
    db = make_session()
    try:
        m = get_maintenance_state()
        m.update_config(db, failure_threshold=1)
        m.report_connection_failure("bot-b", "kick", db=db)
        assert m.get_status(db)["state"] == ServerState.SUSPECTED
        m.report_connection_success("bot-b", db=db)
        st = m.get_status(db)
        assert st["state"] == ServerState.RUNNING
        assert st["consecutive_failures"] == 0
    finally:
        db.close()
