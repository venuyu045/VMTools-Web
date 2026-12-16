"""test_projection_build_live_sync.py — Lead 补：`_sync_task_live` 的进度/终态回写测试。

场景：task 状态 running，runner.state='completed' → GET /tasks 会把 DB status 拉成 completed；
runner 未完成时 printer_status 的 done（当前层）→ 换算为全局 placed_blocks。
"""
from __future__ import annotations

import types
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from vmtools_next.api.deps import get_db, require_admin
from vmtools_next.api.routers import projection_build as pb_router
from vmtools_next.data.db import Base
from vmtools_next.data.models import ProjectionBuildTask

API = "/api/projection-build"


def _make_env():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    app = FastAPI()
    app.include_router(pb_router.router)

    def _override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[require_admin] = lambda: {"id": "u1", "role": "site_admin"}
    return engine, Session, TestClient(app)


class _FakeRunner:
    def __init__(self, task_id, state="running", last_progress=None, targets=None):
        self.task_id = task_id
        self.state = state
        self.last_progress = last_progress
        self.targets = targets or []
        self.client = None
        self._last_error = ""


class _FakeClient:
    is_connected = True

    def __init__(self, status=None):
        self._status = status or {
            "success": True,
            "status": {"state": "running", "total": 2, "done": 2, "remaining": 0, "failed": 0},
        }

    async def printer_status(self):
        return self._status


def _install_runner_mod(monkeypatch, runner):
    mod = types.ModuleType("vmtools_next.core.projection_build.runner")
    mod.RUNNERS = {runner.task_id: runner}
    mod.get_runner = lambda tid: mod.RUNNERS.get(tid)
    mod.drop_runner = lambda tid: mod.RUNNERS.pop(tid, None)
    monkeypatch.setattr(pb_router, "_get_runner_module", lambda: mod)
    return mod


def _seed_task(Session, **kw):
    """直接往内存库插一条 task（绕开 parser）。"""
    db = Session()
    try:
        t = ProjectionBuildTask(
            name=kw.get("name", "t"), litematic_path="/tmp/a.litematic",
            origin_x=0, origin_y=0, origin_z=0, size_x=3, size_y=3, size_z=3,
            total_blocks=kw.get("total_blocks", 4), status=kw.get("status", "running"),
            bot_id="mf-001",
        )
        db.add(t)
        db.commit()
        db.refresh(t)
        return t.task_id
    finally:
        db.close()


def test_list_syncs_runner_completed_status(monkeypatch):
    engine, Session, client = _make_env()
    try:
        tid = _seed_task(Session, status="running")
        runner = _FakeRunner(tid, state="completed")
        _install_runner_mod(monkeypatch, runner)

        r = client.get(f"{API}/tasks")
        assert r.status_code == 200, r.text
        row = [x for x in r.json()["tasks"] if x["task_id"] == tid][0]
        assert row["status"] == "completed"
        assert row["completed_at"]
    finally:
        engine.dispose()


def test_status_syncs_progress_cumulative_base_plus_done(monkeypatch):
    engine, Session, client = _make_env()
    try:
        # 两层目标，各 2 块（total 4）。last_progress index=1 → 已完成第 0 层（base=2）。
        targets = [
            {"x": 0, "y": 64, "z": 0}, {"x": 1, "y": 64, "z": 0},
            {"x": 0, "y": 65, "z": 0}, {"x": 1, "y": 65, "z": 0},
        ]
        tid = _seed_task(Session, status="running", total_blocks=4)
        runner = _FakeRunner(tid, state="running", last_progress={"type": "layer_start", "index": 1},
                             targets=targets)
        runner.client = _FakeClient()
        _install_runner_mod(monkeypatch, runner)

        r = client.get(f"{API}/tasks/{tid}/status")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["placed_blocks"] == 2 + 2 == 4
        assert body["verified_blocks"] == 4
    finally:
        engine.dispose()


def test_list_does_not_touch_non_running(monkeypatch):
    engine, Session, client = _make_env()
    try:
        tid = _seed_task(Session, status="draft")
        r = client.get(f"{API}/tasks")
        assert r.status_code == 200
        row = [x for x in r.json()["tasks"] if x["task_id"] == tid][0]
        assert row["status"] == "draft"
    finally:
        engine.dispose()
