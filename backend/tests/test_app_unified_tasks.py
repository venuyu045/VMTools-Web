"""test_app_unified_tasks.py — 跨任务类型统一聚合 & 主页 current_task 选取测试。

覆盖：
  - 空库 GET /api/app/tasks/overview 返回 200 且全零骨架
  - 跨类型并发（map_art 历史失败 / projection 运行中 / scan 暂停 / logistics 已完成 /
    auto_trade 运行中 / manual 工作中）→ 主页 current_task 选中最新 running，不再卡在老失败任务
  - 无 running → 主页 current_task 选中上一个刚 completed 的任务（不再被历史 failed 盖住）
  - /api/app/tasks/overview 支持 task_type / status 筛选，不泄露内部 sort_ts
  - /api/app/revision 新增 all_tasks 分片随投影建造变更而更新
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import vmtools_next.data.models  # noqa: F401
from vmtools_next.api.deps import get_db, require_admin
from vmtools_next.api.routers import app as app_module
from vmtools_next.api.routers.app import router as app_router
from vmtools_next.data.db import Base
from vmtools_next.data.models.build_map_art import MapArtTask
from vmtools_next.data.models.logistics import (
    LogisticsTaskRunModel,
    LogisticsTaskTemplateModel,
    MccBotModel,
)
from vmtools_next.data.models.projection_build import ProjectionBuildTask
from vmtools_next.data.models.warehouse import ScanQueueModel, WarehouseModel


class _FakeTask:
    def done(self) -> bool:
        return False


class _Env:
    def __init__(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(bind=self.engine, autocommit=False, autoflush=False)
        self.app = FastAPI()
        self.app.include_router(app_router)

        def _override_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        self.app.dependency_overrides[get_db] = _override_db
        self.app.dependency_overrides[require_admin] = lambda: SimpleNamespace(
            id="u1", username="admin", role="admin"
        )
        self.client = TestClient(self.app)


@pytest.fixture
def env():
    e = _Env()
    yield e
    e.engine.dispose()


def test_tasks_overview_empty_db(env):
    r = env.client.get("/api/app/tasks/overview")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 0
    assert body["tasks"] == []
    assert body["stats"]["running"] == 0
    assert body["stats"]["completed"] == 0


def test_home_and_overview_multi_type_running_priority(env, monkeypatch):
    fake_plugin = SimpleNamespace(
        _tasks={"mf-002": _FakeTask()},
        _total_bought={"mf-002": 128},
        _total_dropped={"mf-002": 64},
        _last_result={"mf-002": {"ts": "2026-12-24T05:00:00+00:00"}},
    )
    monkeypatch.setattr(app_module, "_get_villager_trade_plugin", lambda: fake_plugin)

    db = env.Session()
    try:
        db.add_all([
            MccBotModel(bot_id="mf-001", name="mf-001", status="online"),
            MccBotModel(bot_id="mf-002", name="mf-002", status="online"),
            MccBotModel(
                bot_id="mf-003", name="mf-003", status="online",
                manual_working=True, manual_task_name="手动挖矿",
                last_seen=datetime(2026, 12, 24, 4, 0, tzinfo=timezone.utc),
            ),
            WarehouseModel(warehouse_id="wh-1", name="主仓"),
            LogisticsTaskTemplateModel(
                template_id="tpl-1", name="拉青金石",
                source_waypoint_id="wp-1", drop_point_id="dp-1",
            ),
            MapArtTask(
                task_id="ma-old-fail", name="老王白丝",
                projection_file_path="/tmp/a.litematic", status="failed",
                total_blocks=737452, placed_blocks=736057,
                updated_at=datetime(2026, 12, 20, 15, 37, tzinfo=timezone.utc),
            ),
            ProjectionBuildTask(
                task_id="pb-run", name="城堡主楼",
                litematic_path="/tmp/b.litematic", status="running",
                size_x=40, size_y=32, size_z=40,
                total_blocks=1000, placed_blocks=420, bot_id="mf-001",
                updated_at=datetime(2026, 12, 24, 4, 30, tzinfo=timezone.utc),
            ),
            ScanQueueModel(
                queue_id="sc-paused", warehouse_id="wh-1", bot_id="mf-001",
                status="paused", scanned_containers=10, total_containers=40,
                items_scanned=5000, progress=0.25,
                created_at=datetime(2026, 12, 24, 3, 0, tzinfo=timezone.utc),
            ),
            LogisticsTaskRunModel(
                run_id="lg-done", template_id="tpl-1", bot_id="mf-002",
                status="completed", progress=1.0,
                started_at=datetime(2026, 12, 23, 1, 0, tzinfo=timezone.utc),
                finished_at=datetime(2026, 12, 23, 2, 0, tzinfo=timezone.utc),
            ),
        ])
        db.commit()
    finally:
        db.close()

    home = env.client.get("/api/app/home/summary").json()
    # auto_trade 更新时间 05:00 > projection 04:30 > manual 04:00
    assert home["current_task"]["task_type"] == "auto_trade"
    assert home["current_task"]["status"] == "running"
    assert home["quick"]["projection_running"] == 1
    assert home["quick"]["auto_trade_running"] == 1
    assert home["quick"]["manual_running"] == 1
    assert home["quick"]["map_art_running"] == 0
    assert home["quick"]["total_running"] == 3
    assert home["paused_or_queued_count"] == 1
    assert len(home["active_tasks"]) == 3

    overview = env.client.get("/api/app/tasks/overview").json()
    assert overview["total"] == 6
    assert overview["stats"]["running"] == 3
    assert overview["stats"]["paused"] == 1
    assert overview["stats"]["completed"] == 1
    assert overview["stats"]["failed"] == 1
    assert overview["stats"]["by_type"]["projection"] == 1
    assert overview["stats"]["by_type"]["scan"] == 1
    assert overview["stats"]["by_type"]["logistics"] == 1
    assert all("sort_ts" not in t for t in overview["tasks"])

    proj_only = env.client.get("/api/app/tasks/overview?task_type=projection&status=running").json()
    assert proj_only["total"] == 1
    assert proj_only["tasks"][0]["id"] == "pb-run"


def test_home_current_task_prefers_last_completed_over_older_failed(env):
    db = env.Session()
    try:
        db.add_all([
            MapArtTask(
                task_id="ma-fail", name="老任务失败",
                projection_file_path="/tmp/a.litematic", status="failed",
                total_blocks=100, placed_blocks=90,
                completed_at=datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc),
                updated_at=datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc),  # 模拟非业务触碰
            ),
            ProjectionBuildTask(
                task_id="pb-done", name="刚完成的小屋",
                litematic_path="/tmp/b.litematic", status="completed",
                total_blocks=200, placed_blocks=200,
                completed_at=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
                updated_at=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
            ),
        ])
        db.commit()
    finally:
        db.close()

    home = env.client.get("/api/app/home/summary").json()
    assert home["current_task"]["task_id"] == "pb-done"
    assert home["current_task"]["task_type"] == "projection"
    assert home["current_task"]["status"] == "completed"


def test_revision_contains_all_tasks_part_and_updates_on_projection_change(env):
    rev1 = env.client.get("/api/app/revision").json()
    assert "all_tasks" in rev1["parts"]
    assert isinstance(rev1["parts"]["all_tasks"], str)

    db = env.Session()
    try:
        db.add(ProjectionBuildTask(
            task_id="pb-1", name="新投影",
            litematic_path="/tmp/p.litematic", status="draft",
        ))
        db.commit()
    finally:
        db.close()

    rev2 = env.client.get("/api/app/revision").json()
    assert rev2["parts"]["all_tasks"] != rev1["parts"]["all_tasks"]
    assert rev2["parts"]["home"] != rev1["parts"]["home"]
