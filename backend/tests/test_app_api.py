"""test_app_api.py — /api/app BFF 聚合接口契约测试（安卓 APP 第一版 v0.1.0）。

覆盖（对应 09-安卓APP第一版-实施方案-2026-12-22.md §1.7 验收）：
  - 5 个新端点（含 mcc-instances 共 6 条路径）的 200 形状
  - 未登录 401 / 非管理员 403
  - 空库不 500（返回空值/0）
  - preview 降采样 / runs 合并
  - 字段白名单：不泄露 mcp_auth_token_secret 等敏感字段

测试方式：FastAPI TestClient + 内存 sqlite（dependency override get_db），不连真 DB / 真 bot。
"""
from __future__ import annotations

import base64
import json
import itertools
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import vmtools_next.data.models  # noqa: F401  # 注册全部 ORM 表
from vmtools_next.api.deps import get_current_user, get_db, require_admin
from vmtools_next.api.routers import app as app_module
from vmtools_next.api.routers.app import router as app_router
from vmtools_next.data.db import Base
from vmtools_next.data.models.build_map_art import (
    MapArtBlockState,
    MapArtBotAssignment,
    MapArtMaterial,
    MapArtTask,
)
from vmtools_next.data.models.dispatch import BotStatusSnapshot, DispatchTaskQueue
from vmtools_next.data.models.logistics import MccBotModel
from vmtools_next.data.models.mcc_remote import MccAccountProfileModel, MccInstanceModel
from vmtools_next.data.models.warehouse import WarehouseModel

API = "/api/app"

ALL_PATHS = [
    f"{API}/home/summary",
    f"{API}/mf-bots",
    f"{API}/mcc-instances",
    f"{API}/map-art/tasks",
    f"{API}/map-art/tasks/t1/summary",
    f"{API}/map-art/tasks/t1/preview",
    # v0.2.0 新端点
    f"{API}/map-art/tasks/t1/logs",
    f"{API}/map-art/tasks/t1/bots/inventory",
    f"{API}/mf-bots/i1",
    f"{API}/mcc-instances/i1",
    f"{API}/mf-bots/i1/avatar",
    f"{API}/mcc-instances/i1/avatar",
]


# ──────────────────────────────────────────────
# 测试脚手架：内存 sqlite + FastAPI TestClient
# ──────────────────────────────────────────────

class Env:
    """一套独立的 app + 内存库（每个测试一份）。"""

    def __init__(self, admin: bool = True):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(bind=self.engine, autocommit=False, autoflush=False)
        self.app = FastAPI()
        self.app.include_router(app_router)

        def _override_get_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        self.app.dependency_overrides[get_db] = _override_get_db
        if admin:
            self.app.dependency_overrides[require_admin] = lambda: SimpleNamespace(
                id="u1", username="admin", role="admin"
            )
        self.client = TestClient(self.app)

    def db(self):
        return self.Session()


@pytest.fixture(autouse=True)
def _clear_preview_cache():
    """每个测试前后清空 preview / 头像全局缓存，避免跨测试污染。"""
    app_module.clear_preview_cache()
    app_module.clear_avatar_cache()
    yield
    app_module.clear_preview_cache()
    app_module.clear_avatar_cache()


@pytest.fixture
def env():
    e = Env(admin=True)
    yield e
    e.engine.dispose()


def _task(
    task_id: str = "t1",
    *,
    name: str = "老王白丝",
    status: str = "running",
    size_x: int = 100,
    size_z: int = 50,
    total: int = 1000,
    placed: int = 500,
    verified: int = 0,
    updated_at: datetime | None = None,
    **kwargs,
) -> MapArtTask:
    """构造一个最小 MapArtTask 行（按需覆盖默认）。"""
    return MapArtTask(
        task_id=task_id,
        name=name,
        projection_file_path="/tmp/demo.litematic",
        projection_size_x=size_x,
        projection_size_y=1,
        projection_size_z=size_z,
        total_blocks=total,
        placed_blocks=placed,
        verified_blocks=verified,
        status=status,
        updated_at=updated_at or datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc),
        created_at=updated_at or datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc),
        **kwargs,
    )


_PORT_SEQ = itertools.count(33000)


def _instance(
    instance_id: str,
    slug: str,
    *,
    bot_engine: str = "mineflayer",
    status: str = "running",
    bot_id: str | None = None,
    display_name: str | None = None,
    **kwargs,
) -> MccInstanceModel:
    """构造一个最小 MccInstanceModel 行（mcp_port 必须全局唯一）。"""
    return MccInstanceModel(
        instance_id=instance_id,
        slug=slug,
        display_name=display_name if display_name is not None else slug,
        bot_id=bot_id if bot_id is not None else slug,
        instance_dir=f"/tmp/{slug}",
        mcp_port=next(_PORT_SEQ),
        status=status,
        bot_engine=bot_engine,
        mc_username=slug,
        mc_server_host="mangocraft.cn",
        mc_server_port=25565,
        mc_version="26.3",
        mcp_auth_token_secret="TOP-SECRET-DO-NOT-LEAK",
        **kwargs,
    )


# ──────────────────────────────────────────────
# 1.1 GET /api/app/home/summary
# ──────────────────────────────────────────────

def test_home_summary_empty_db_200(env):
    """空库：不 500，返回零值骨架 / current_task null。"""
    r = env.client.get(f"{API}/home/summary")
    assert r.status_code == 200
    d = r.json()
    assert {
        "generated_at", "stats", "current_task", "active_tasks",
        "paused_or_queued_count", "quick", "recent_activity",
    }.issubset(set(d))
    assert d["stats"] == {
        "online_bots": 0,
        "total_bots": 0,
        "online_players": 0,
        "warehouses": 0,
        "total_items": 0,
    }
    assert d["current_task"] is None
    assert d["active_tasks"] == []
    assert d["paused_or_queued_count"] == 0
    assert d["quick"]["mf_bots"] == {"online": 0, "total": 0}
    assert d["quick"]["mcc_instances"] == {"online": 0, "total": 0}
    assert d["quick"]["dispatch_queue"] == 0
    assert d["quick"]["map_art_running"] == 0
    assert d["quick"]["total_running"] == 0
    assert d["recent_activity"] == []
    assert isinstance(d["generated_at"], str) and d["generated_at"]


def test_home_summary_with_data_200_shape(env):
    """有数据：stats / current_task / quick / recent_activity 形状正确。"""
    db = env.db()
    try:
        db.add_all([
            MccBotModel(bot_id="b1", name="b1", status="online", current_health=20.0,
                        current_food=18, current_location='{"x": 1, "y": 2, "z": 3}'),
            MccBotModel(bot_id="b2", name="b2", status="online"),
            MccBotModel(bot_id="b3", name="b3", status="offline"),
            MccBotModel(bot_id="b4", name="b4", status="offline"),
            MccBotModel(bot_id="b5", name="b5", status="offline"),
            WarehouseModel(warehouse_id="w1", name="w1", total_items=100),
            WarehouseModel(warehouse_id="w2", name="w2", total_items=50),
            _instance("i1", "mf-001", bot_engine="mineflayer", status="running"),
            _instance("i2", "mf-002", bot_engine="mineflayer", status="running"),
            _instance("i3", "mf-003", bot_engine="mineflayer", status="error"),
            _instance("i4", "mf-004", bot_engine="mineflayer", status="stopped"),
            _instance("i5", "mcc-001", bot_engine="mcc", status="running"),
            DispatchTaskQueue(id=1, bot_id="b1", task_type="map_art", task_id="x", status="queued"),
            DispatchTaskQueue(id=2, bot_id="b1", task_type="map_art", task_id="x", status="queued"),
            DispatchTaskQueue(id=3, bot_id="b1", task_type="map_art", task_id="x", status="queued"),
            DispatchTaskQueue(id=4, bot_id="b1", task_type="map_art", task_id="x", status="done"),
            _task("task-run", name="老王白丝", status="running", size_x=1052, size_z=701,
                  total=737452, placed=466691,
                  updated_at=datetime(2026, 12, 22, 6, 58, tzinfo=timezone.utc)),
            MapArtBotAssignment(task_id="task-run", bot_id="mf-001", bot_name="mf-001",
                                state="building", place_rate=4.8),
        ])
        db.commit()
    finally:
        db.close()

    r = env.client.get(f"{API}/home/summary")
    assert r.status_code == 200
    d = r.json()

    assert d["stats"]["online_bots"] == 2
    assert d["stats"]["total_bots"] == 5
    assert d["stats"]["warehouses"] == 2
    assert d["stats"]["total_items"] == 150
    assert "online_players" in d["stats"]

    ct = d["current_task"]
    assert ct is not None
    assert ct["task_id"] == "task-run"
    assert ct["name"] == "老王白丝"
    assert ct["status"] == "running"
    assert ct["percent"] == 63.3
    assert ct["placed"] == 466691 and ct["total"] == 737452
    assert ct["size_x"] == 1052 and ct["size_z"] == 701
    assert ct["bot_name"] == "mf-001"
    assert {
        "task_id", "name", "status", "percent", "placed", "total",
        "rate", "eta_seconds", "size_x", "size_z", "bot_name",
        "task_type", "type_label", "status_label", "progress_text",
    }.issubset(set(ct))
    assert ct["task_type"] == "map_art"

    assert d["quick"]["mf_bots"] == {"online": 2, "total": 4}
    assert d["quick"]["mcc_instances"] == {"online": 1, "total": 1}
    assert d["quick"]["dispatch_queue"] == 3
    assert d["quick"]["map_art_running"] == 1
    assert d["quick"]["total_running"] == 1

    assert len(d["recent_activity"]) == 1
    act = d["recent_activity"][0]
    assert {"kind", "text", "time", "target_id", "status"}.issubset(set(act))
    assert act["kind"] == "map_art"
    assert act["target_id"] == "task-run"
    assert "老王白丝" in act["text"]
    assert act["time"]


def test_home_summary_current_task_priority(env):
    """current_task：优先 running 的最近 updated；无 running → 最近非 completed；无 → null。"""
    db = env.db()
    try:
        db.add_all([
            _task("older-run", status="running",
                  updated_at=datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)),
            _task("newer-pending", status="pending",
                  updated_at=datetime(2026, 12, 22, 1, 0, tzinfo=timezone.utc)),
        ])
        db.commit()
    finally:
        db.close()

    d = env.client.get(f"{API}/home/summary").json()
    assert d["current_task"]["task_id"] == "older-run"

    # 没有 running：取最近一条非 completed 的
    db = env.db()
    try:
        # 注意：MapArtTask.updated_at 有 onupdate=now，update status 会把 updated_at 刷成当前时间；
        # 显式把 updated_at 写回旧值，避免测试随墙上时钟漂移（2026-12-22 05:41 曾因此失败）。
        db.query(MapArtTask).filter(MapArtTask.task_id == "older-run").update({
            "status": "failed",
            "updated_at": datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc),
        })
        db.commit()
    finally:
        db.close()
    d = env.client.get(f"{API}/home/summary").json()
    assert d["current_task"]["task_id"] == "newer-pending"

    # 全部 completed：取上一个最近完成的任务（2026-12-24 修复：不再排除 completed 导致卡在历史失败任务）
    db = env.db()
    try:
        db.query(MapArtTask).filter(MapArtTask.task_id == "older-run").update({
            "status": "completed",
            "completed_at": datetime(2026, 12, 22, 2, 0, tzinfo=timezone.utc),
            "updated_at": datetime(2026, 12, 22, 2, 0, tzinfo=timezone.utc),
        })
        db.query(MapArtTask).filter(MapArtTask.task_id == "newer-pending").update({
            "status": "completed",
            "completed_at": datetime(2026, 12, 23, 2, 0, tzinfo=timezone.utc),
            "updated_at": datetime(2026, 12, 23, 2, 0, tzinfo=timezone.utc),
        })
        db.commit()
    finally:
        db.close()
    d = env.client.get(f"{API}/home/summary").json()
    assert d["current_task"] is not None
    assert d["current_task"]["task_id"] == "newer-pending"
    assert d["current_task"]["status"] == "completed"


def test_home_summary_uses_live_progress(env, monkeypatch):
    """current_task 的 rate/eta/placed 取协调器 live_progress（无则 0）。"""
    db = env.db()
    try:
        db.add(_task("live-1", status="running", total=1000, placed=100))
        db.commit()
    finally:
        db.close()

    class FakeCoord:
        def live_progress(self):
            return {"placed": 300, "total": 1000, "net_rate": 5.0,
                    "bots": [{"bot_id": "mf-001", "name": "mf-001", "state": "building"}]}

    monkeypatch.setattr(app_module, "resolve_coordinator", lambda tid: FakeCoord())
    d = env.client.get(f"{API}/home/summary").json()
    ct = d["current_task"]
    assert ct["placed"] == 300 and ct["total"] == 1000
    assert ct["percent"] == 30.0
    assert ct["rate"] == 5.0
    # v0.2.0 修复 C2：rate 是块/分钟 → 700 块 × 60 / 5 = 8400 秒
    assert ct["eta_seconds"] == 8400
    assert ct["bot_name"] == "mf-001"


# ──────────────────────────────────────────────
# 1.2 GET /api/app/mf-bots · GET /api/app/mcc-instances
# ──────────────────────────────────────────────

ITEM_KEYS = {
    "instance_id", "slug", "display_name", "bot_engine", "status", "online",
    "mc_username", "server", "mc_version", "task", "inventory_used", "inventory_total",
    "health", "food", "position", "latency_ms",
    # v0.2.0 新增字段
    "auto_reconnect", "action", "dimension", "region_label", "inventory_items",
    "last_started_at", "last_stopped_at", "last_heartbeat_at", "pid",
    # v0.3.0 新增字段
    "bot_id", "mcp_port", "mc_server_host", "mc_server_port",
    "account_profile_id", "binary_mode",
}


def test_mf_bots_200_shape_snapshot_priority(env):
    """mf-bots：只列 mineflayer；快照优先（健康/饱食/位置/背包），summary 四计数。"""
    db = env.db()
    try:
        db.add_all([
            _instance("i1", "mf-001", bot_engine="mineflayer", status="running"),
            _instance("i2", "mf-002", bot_engine="mineflayer", status="error"),
            _instance("i3", "mf-003", bot_engine="mineflayer", status="stopped",
                      deleted_at=datetime(2026, 12, 20, tzinfo=timezone.utc)),
            _instance("i4", "mcc-001", bot_engine="mcc", status="running"),
            MccBotModel(bot_id="mf-001", name="mf-001", status="online",
                        current_health=20.0, current_food=18,
                        current_location='{"x": 100, "y": 64, "z": -20}'),
            MccBotModel(bot_id="mf-002", name="mf-002", status="offline"),
            BotStatusSnapshot(bot_id="mf-001", online=True, health=19, food=17,
                              x=10.5, y=63.0, z=2.5,
                              inventory_json=json.dumps([{"item": "minecraft:stone", "count": 2},
                                                         {"item": "minecraft:dirt", "count": 3}])),
            _task("task-a", name="老王白丝", status="running", total=100, placed=63),
            MapArtBotAssignment(task_id="task-a", bot_id="mf-001", bot_name="mf-001",
                                state="building", place_rate=4.8),
        ])
        db.commit()
    finally:
        db.close()

    r = env.client.get(f"{API}/mf-bots")
    assert r.status_code == 200
    d = r.json()
    assert set(d) == {"summary", "items"}
    assert d["summary"] == {"total": 2, "online": 1, "offline": 0, "error": 1}
    assert len(d["items"]) == 2
    item = next(i for i in d["items"] if i["instance_id"] == "i1")
    assert set(item) == ITEM_KEYS
    assert item["slug"] == "mf-001"
    assert item["display_name"] == "mf-001"
    assert item["bot_engine"] == "mineflayer"
    assert item["status"] == "running"
    assert item["online"] is True
    assert item["mc_username"] == "mf-001"
    assert item["server"] == "mangocraft.cn:25565"
    assert item["mc_version"] == "26.3"
    # 快照优先
    assert item["health"] == 19 and item["food"] == 17
    assert item["position"] == {"x": 10.5, "y": 63.0, "z": 2.5}
    assert item["inventory_used"] == 2 and item["inventory_total"] == 36
    assert item["task"] is not None
    assert item["task"]["task_id"] == "task-a"
    assert item["task"]["name"] == "老王白丝"
    assert item["task"]["progress"] == 63.0
    # 字段白名单：绝不泄露 secret
    assert "TOP-SECRET-DO-NOT-LEAK" not in r.text
    assert "mcp_auth_token_secret" not in r.text
    assert "mcp_auth_token_hash" not in r.text


def test_mf_bots_fallback_without_snapshot(env):
    """无快照：回退 MccBotModel.status / current_health / current_food / current_location。"""
    db = env.db()
    try:
        db.add_all([
            _instance("i1", "mf-001", bot_engine="mineflayer", status="running", bot_id="mf-001"),
            MccBotModel(bot_id="mf-001", name="mf-001", status="online",
                        current_health=20.0, current_food=18,
                        current_location='{"x": 100, "y": 64, "z": -20}'),
        ])
        db.commit()
    finally:
        db.close()

    d = env.client.get(f"{API}/mf-bots").json()
    item = d["items"][0]
    assert item["online"] is True
    assert item["health"] == 20.0
    assert item["food"] == 18
    assert item["position"] == {"x": 100, "y": 64, "z": -20}
    assert item["inventory_used"] is None and item["inventory_total"] is None
    assert item["task"] is None


def test_mcc_instances_only_mcc_engine(env):
    """mcc-instances：只列 bot_engine == mcc，结构同 mf-bots。"""
    db = env.db()
    try:
        db.add_all([
            _instance("i1", "mf-001", bot_engine="mineflayer", status="running"),
            _instance("i2", "mcc-001", bot_engine="mcc", status="running"),
        ])
        db.commit()
    finally:
        db.close()

    d = env.client.get(f"{API}/mcc-instances").json()
    assert d["summary"]["total"] == 1
    assert [i["instance_id"] for i in d["items"]] == ["i2"]
    assert d["items"][0]["bot_engine"] == "mcc"
    assert set(d["items"][0]) == ITEM_KEYS


# ──────────────────────────────────────────────
# 1.3 GET /api/app/map-art/tasks
# ──────────────────────────────────────────────

TASK_LIST_KEYS = {
    "task_id", "name", "status", "percent", "placed", "total",
    "size_x", "size_z", "updated_at",
}


def test_map_art_tasks_list_and_status_filter(env):
    """任务列表：按 updated 倒序，最多 20 条，?status= 过滤。"""
    db = env.db()
    try:
        db.add_all([
            _task("t1", name="任务一", status="running", total=100, placed=50,
                  updated_at=datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)),
            _task("t2", name="任务二", status="completed", total=100, placed=100,
                  updated_at=datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)),
            _task("t3", name="任务三", status="draft", total=100, placed=0,
                  updated_at=datetime(2026, 12, 22, 7, 0, tzinfo=timezone.utc)),
        ])
        db.commit()
    finally:
        db.close()

    r = env.client.get(f"{API}/map-art/tasks")
    assert r.status_code == 200
    d = r.json()
    assert d["total"] == 3
    assert len(d["tasks"]) == 3
    assert [t["task_id"] for t in d["tasks"]] == ["t2", "t1", "t3"]
    assert set(d["tasks"][0]) == TASK_LIST_KEYS
    assert d["tasks"][0]["percent"] == 100.0

    only_running = env.client.get(f"{API}/map-art/tasks?status=running").json()
    assert only_running["total"] == 1
    assert only_running["tasks"][0]["task_id"] == "t1"

    # 最多 20 条
    db = env.db()
    try:
        db.add_all([
            _task(f"many-{i}", status="draft",
                  updated_at=datetime(2026, 12, 1, 0, i, tzinfo=timezone.utc))
            for i in range(20)
        ])
        db.commit()
    finally:
        db.close()
    d2 = env.client.get(f"{API}/map-art/tasks").json()
    assert len(d2["tasks"]) == 20
    assert d2["total"] == 23


# ──────────────────────────────────────────────
# 1.4 GET /api/app/map-art/tasks/{task_id}/summary
# ──────────────────────────────────────────────

SUMMARY_KEYS = {
    "task_id", "name", "status", "build_mode", "pause_reason", "error_message",
    "percent", "placed", "total", "verified", "rate", "eta_seconds",
    "size", "origin", "bots", "bands", "materials", "updated_at",
    # v0.2.0 新增字段
    "rotation", "elapsed_seconds", "avg_rate", "net_rate", "net_eta_seconds",
    "started_at", "completed_at", "can_restart",
}


def test_map_art_task_summary_shape(env):
    """summary 200 形状：task 行 + 材料 + assignment + DB 回退（无协调器）。"""
    db = env.db()
    try:
        db.add(_task(
            "sum1", name="老王白丝", status="running", size_x=1052, size_z=701,
            total=1000, placed=500, verified=450, build_mode="printer",
            error_message="", updated_at=datetime(2026, 12, 22, 7, 0, tzinfo=timezone.utc),
        ))
        db.add_all([
            MapArtMaterial(task_id="sum1", item_id="minecraft:white_concrete",
                           display_name="白色混凝土", required_count=1000,
                           placed_count=999, color_hex="#FFFFFF"),
            MapArtBotAssignment(task_id="sum1", bot_id="mf-001", bot_name="mf-001",
                                state="building",
                                region_x_start=0, region_x_end=9,
                                region_z_start=0, region_z_end=4,
                                place_rate=4.8),
            # 2 条 placed=True 的 block state：材料 placed 以 block_states 聚合为准 → 2
            MapArtBlockState(task_id="sum1", x=0, y=64, z=0,
                             expected_block="minecraft:white_concrete", placed=True),
            MapArtBlockState(task_id="sum1", x=1, y=64, z=0,
                             expected_block="minecraft:white_concrete", placed=True),
            MapArtBlockState(task_id="sum1", x=2, y=64, z=0,
                             expected_block="minecraft:white_concrete", placed=False),
        ])
        db.commit()
    finally:
        db.close()

    r = env.client.get(f"{API}/map-art/tasks/sum1/summary")
    assert r.status_code == 200
    d = r.json()
    assert set(d) == SUMMARY_KEYS
    assert d["task_id"] == "sum1" and d["name"] == "老王白丝"
    assert d["status"] == "running"
    assert d["build_mode"] == "printer"
    assert d["pause_reason"] is None
    assert d["error_message"] == ""
    assert d["percent"] == 50.0
    assert d["placed"] == 500 and d["total"] == 1000 and d["verified"] == 450
    assert d["rate"] == 0.0 and d["eta_seconds"] == 0
    assert d["size"] == {"x": 1052, "z": 701}
    assert d["origin"] == {"x": 0, "y": 0, "z": 0}
    assert len(d["bots"]) == 1
    b = d["bots"][0]
    assert set(b) == {"bot_id", "bot_name", "state", "x", "y", "z", "band", "rate"}
    assert b["bot_id"] == "mf-001" and b["bot_name"] == "mf-001"
    assert b["state"] == "building"  # placing → building 归一
    assert b["rate"] == 4.8
    assert len(d["bands"]) == 1 and set(d["bands"][0]) == {"x0", "z0", "x1", "z1"}
    assert d["bands"][0] == {"x0": 0, "z0": 0, "x1": 9, "z1": 4}
    assert len(d["materials"]) == 1
    m = d["materials"][0]
    assert set(m) == {"item_id", "display_name", "required", "placed", "color_hex"}
    assert m["item_id"] == "minecraft:white_concrete"
    assert m["display_name"] == "白色混凝土"
    assert m["required"] == 1000
    assert m["placed"] == 2  # block_states 聚合，不是 stale 的 placed_count 999
    assert m["color_hex"] == "#FFFFFF"
    assert d["updated_at"]


def test_map_art_task_summary_with_live_coordinator(env, monkeypatch):
    """summary：协调器 live_progress / bands 存在时覆盖 DB 快照；eta 按公式。"""
    db = env.db()
    try:
        db.add(_task("sum2", status="running", total=1000, placed=10, verified=5))
        db.add(MapArtBotAssignment(task_id="sum2", bot_id="mf-001", bot_name="",
                                   state="idle", place_rate=1.0))
        db.commit()
    finally:
        db.close()

    class FakeCoord:
        def live_progress(self):
            return {
                "status": "running", "placed": 750, "total": 1000,
                "net_rate": 5.0, "verified": 600,
                "bots": [{"bot_id": "mf-001", "name": "mf-001", "state": "placing",
                          "x": 1, "y": 2, "z": 3, "band": [10, 20, 30, 40], "rate": 5.0}],
            }

        def bands(self):
            return [{"x0": 10, "z0": 20, "x1": 30, "z1": 40}]

    monkeypatch.setattr(app_module, "resolve_coordinator", lambda tid: FakeCoord())
    d = env.client.get(f"{API}/map-art/tasks/sum2/summary").json()
    assert d["placed"] == 750 and d["total"] == 1000
    assert d["percent"] == 75.0
    assert d["verified"] == 600
    assert d["rate"] == 5.0
    # v0.2.0 修复 C2：rate 块/分钟 → (1000-750)*60/5 = 3000 秒
    assert d["eta_seconds"] == 3000
    assert d["bots"][0]["state"] == "building"
    assert d["bots"][0]["band"] == [10, 20, 30, 40]
    assert d["bands"] == [{"x0": 10, "z0": 20, "x1": 30, "z1": 40}]


def test_map_art_task_summary_404(env):
    r = env.client.get(f"{API}/map-art/tasks/no-such/summary")
    assert r.status_code == 404


# ──────────────────────────────────────────────
# 1.5 GET /api/app/map-art/tasks/{task_id}/preview
# ──────────────────────────────────────────────

def test_preview_small_runs_merge(env):
    """preview 小样例：4x3、2 色、行内同色合并 runs。"""
    db = env.db()
    try:
        db.add(_task("pv1", size_x=4, size_z=3, total=12, placed=0))
        db.add_all([
            MapArtMaterial(task_id="pv1", item_id="minecraft:white_concrete",
                           color_hex="#FFFFFF"),
            MapArtMaterial(task_id="pv1", item_id="minecraft:gray_concrete",
                           color_hex="#8B8B8B"),
        ])
        # z=0: 白白灰灰；z=1: 白白白白；z=2: 白白白白
        blocks = [
            (0, 0, "minecraft:white_concrete"), (1, 0, "minecraft:white_concrete"),
            (2, 0, "minecraft:gray_concrete"), (3, 0, "minecraft:gray_concrete"),
        ]
        for x in range(4):
            blocks.append((x, 1, "minecraft:white_concrete"))
            blocks.append((x, 2, "minecraft:white_concrete"))
        for x, z, exp in blocks:
            db.add(MapArtBlockState(task_id="pv1", x=x, y=64, z=z, expected_block=exp))
        db.commit()
    finally:
        db.close()

    r = env.client.get(f"{API}/map-art/tasks/pv1/preview")
    assert r.status_code == 200
    d = r.json()
    assert set(d) == {"task_id", "width", "height", "grid_w", "grid_h", "scale",
                      "palette", "runs", "version"}
    assert (d["width"], d["height"]) == (4, 3)
    assert (d["grid_w"], d["grid_h"], d["scale"]) == (4, 3, 1)
    assert d["palette"] == ["#FFFFFF", "#8B8B8B"]
    assert d["runs"] == [
        [0, 0, 1, 0], [0, 2, 3, 1],
        [1, 0, 3, 0],
        [2, 0, 3, 0],
    ]
    assert isinstance(d["version"], int)


def test_preview_downsample_scale(env):
    """preview 降采样：512x256 → scale=2, grid 256x128，每格取中心块颜色。"""
    db = env.db()
    try:
        db.add(_task("pv2", size_x=512, size_z=256, total=0, placed=0))
        db.add(MapArtMaterial(task_id="pv2", item_id="minecraft:white_concrete",
                              color_hex="#FFFFFF"))
        # 只在 z=1 的每格中心 x=2gx+1 放白块 → 第 0 行整行同色一条 run
        for gx in range(256):
            db.add(MapArtBlockState(task_id="pv2", x=gx * 2 + 1, y=64, z=1,
                                    expected_block="minecraft:white_concrete"))
        # 非中心块（x=0）放灰块，不应被取到
        db.add(MapArtMaterial(task_id="pv2", item_id="minecraft:gray_concrete",
                              color_hex="#8B8B8B"))
        db.add(MapArtBlockState(task_id="pv2", x=0, y=64, z=0,
                                expected_block="minecraft:gray_concrete"))
        db.commit()
    finally:
        db.close()

    d = env.client.get(f"{API}/map-art/tasks/pv2/preview").json()
    assert d["width"] == 512 and d["height"] == 256
    assert d["scale"] == 2
    assert d["grid_w"] == 256 and d["grid_h"] == 128
    assert d["palette"] == ["#FFFFFF"]
    assert d["runs"] == [[0, 0, 255, 0]]


def test_preview_empty_task_returns_empty_runs(env):
    """空任务（无 block state）→ 200 + 空 runs，不 500。"""
    db = env.db()
    try:
        db.add(_task("pv3", size_x=10, size_z=10, total=0, placed=0))
        db.commit()
    finally:
        db.close()

    r = env.client.get(f"{API}/map-art/tasks/pv3/preview")
    assert r.status_code == 200
    d = r.json()
    assert d["runs"] == [] and d["palette"] == []
    assert d["grid_w"] == 10 and d["grid_h"] == 10 and d["scale"] == 1


def test_preview_404(env):
    assert env.client.get(f"{API}/map-art/tasks/no-such/preview").status_code == 404


def test_preview_cache_reuses_and_invalidates(env):
    """同 task 第二次命中缓存；block 数变化后签名变了会重算。"""
    db = env.db()
    try:
        db.add(_task("pv4", size_x=2, size_z=1, total=2, placed=0))
        db.add(MapArtMaterial(task_id="pv4", item_id="minecraft:white_concrete",
                              color_hex="#FFFFFF"))
        db.add(MapArtBlockState(task_id="pv4", x=0, y=64, z=0,
                                expected_block="minecraft:white_concrete"))
        db.commit()
    finally:
        db.close()
    first = env.client.get(f"{API}/map-art/tasks/pv4/preview").json()
    again = env.client.get(f"{API}/map-art/tasks/pv4/preview").json()
    assert first == again

    db = env.db()
    try:
        db.add(MapArtBlockState(task_id="pv4", x=1, y=64, z=0,
                                expected_block="minecraft:white_concrete"))
        db.commit()
    finally:
        db.close()
    after = env.client.get(f"{API}/map-art/tasks/pv4/preview").json()
    assert after["runs"] == [[0, 0, 1, 0]]


# ──────────────────────────────────────────────
# 401 / 403 / 权限
# ──────────────────────────────────────────────

def test_all_endpoints_require_auth_401():
    """未带 token → 全部 401（全部 Depends(require_admin)）。"""
    e = Env(admin=False)
    try:
        for path in ALL_PATHS:
            r = e.client.get(path)
            assert r.status_code == 401, (path, r.status_code)
    finally:
        e.engine.dispose()


def test_all_endpoints_forbidden_for_non_admin_403():
    """普通用户（role=user）→ 全部 403。"""
    e = Env(admin=False)
    try:
        e.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id="u2", username="user", role="user"
        )
        for path in ALL_PATHS:
            r = e.client.get(path)
            assert r.status_code == 403, (path, r.status_code)
    finally:
        e.engine.dispose()


def test_site_admin_can_access(env):
    """site_admin 也能通过 require_admin。"""
    env.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id="u3", username="site", role="site_admin"
    )
    # require_admin 被 Env(admin=True) 直接 override 了，这里要移除它才会走真 require_admin
    env.app.dependency_overrides.pop(require_admin, None)
    r = env.client.get(f"{API}/home/summary")
    assert r.status_code == 200


# ──────────────────────────────────────────────
# 路由注册 / 说明
# ──────────────────────────────────────────────

def test_router_prefix_and_routes():
    assert app_router.prefix == "/api/app"
    assert "app" in app_router.tags
    paths = {getattr(r, "path", "") for r in app_router.routes}
    for p in (
        "/api/app/home/summary",
        "/api/app/mf-bots",
        "/api/app/mcc-instances",
        "/api/app/map-art/tasks",
        "/api/app/map-art/tasks/{task_id}/summary",
        "/api/app/map-art/tasks/{task_id}/preview",
        "/api/app/map-art/tasks/{task_id}/logs",
        "/api/app/map-art/tasks/{task_id}/bots/inventory",
        "/api/app/mf-bots/{instance_id}",
        "/api/app/mcc-instances/{instance_id}",
        "/api/app/mf-bots/{instance_id}/avatar",
        "/api/app/mcc-instances/{instance_id}/avatar",
    ):
        assert p in paths, p


def test_main_module_registers_app_router():
    """main.py 已 import 并 include_router(app_router)（静态断言，避免触发 main 的配置加载）。"""
    from pathlib import Path

    main_py = Path(__file__).resolve().parents[1] / "src" / "vmtools_next" / "main.py"
    src = main_py.read_text(encoding="utf-8")
    assert "from vmtools_next.api.routers.app import router as app_router" in src
    assert "app.include_router(app_router)" in src


# ──────────────────────────────────────────────
# v0.2.0 新增：summary 新字段 / 色板 / logs / inventory / 单实例 / 头像
# ──────────────────────────────────────────────

def test_summary_v020_new_fields_present(env):
    """summary v0.2.0 新字段齐全、类型正确（无协调器也可用）。"""
    db = env.db()
    try:
        db.add(_task(
            "sumv2", status="running", total=1000, placed=500, rotation=2,
            started_at=datetime.now(timezone.utc) - timedelta(seconds=120),
        ))
        db.commit()
    finally:
        db.close()

    d = env.client.get(f"{API}/map-art/tasks/sumv2/summary").json()
    assert d["rotation"] == 2
    assert isinstance(d["elapsed_seconds"], (int, float)) and d["elapsed_seconds"] > 0
    assert isinstance(d["avg_rate"], (int, float)) and d["avg_rate"] > 0
    assert d["net_rate"] == 0.0
    assert isinstance(d["net_eta_seconds"], int) and d["net_eta_seconds"] >= 0
    assert isinstance(d["started_at"], str) and d["started_at"].startswith("20")
    assert d["completed_at"] == ""
    assert d["can_restart"] is False


def test_summary_v020_metrics_from_live_progress(env, monkeypatch):
    """summary 新字段：elapsed_sec / avg_rate / net_rate / net_eta / eta_sec 优先 live 值。"""
    db = env.db()
    try:
        db.add(_task("sumv3", status="running", total=1000, placed=0))
        db.commit()
    finally:
        db.close()

    class FakeCoord:
        def live_progress(self):
            return {
                "status": "running", "placed": 500, "total": 1000,
                "net_rate": 30.0, "elapsed_sec": 100.0,
                "net_eta": 200, "eta_sec": 300,
            }

    monkeypatch.setattr(app_module, "resolve_coordinator", lambda tid: FakeCoord())
    d = env.client.get(f"{API}/map-art/tasks/sumv3/summary").json()
    assert d["elapsed_seconds"] == 100.0
    assert d["avg_rate"] == 300.0  # 500 块 / (100s/60) = 300 块/分钟
    assert d["net_rate"] == 30.0
    assert d["net_eta_seconds"] == 200
    assert d["eta_seconds"] == 300  # 优先 lp['eta_sec']


def test_eta_seconds_uses_blocks_per_minute(env, monkeypatch):
    """C2：rate 单位块/分钟 → 剩 60 块、60 块/分钟 = 60 秒（不是 1 秒）。"""
    assert app_module._eta_seconds(0, 60, 60) == 60

    db = env.db()
    try:
        db.add(_task("etav2", status="running", total=1000, placed=940))
        db.commit()
    finally:
        db.close()

    class FakeCoord:
        def live_progress(self):
            return {"status": "running", "placed": 940, "total": 1000, "net_rate": 60.0}

    monkeypatch.setattr(app_module, "resolve_coordinator", lambda tid: FakeCoord())
    d = env.client.get(f"{API}/map-art/tasks/etav2/summary").json()
    assert d["eta_seconds"] == 60


def test_summary_can_restart_rules(env):
    """can_restart：failed/cancelled → True；completed 且未满 → True；其余 False。"""
    cases = [
        ("cr1", "failed", 10, 100, True),
        ("cr2", "cancelled", 100, 100, True),
        ("cr3", "completed", 10, 100, True),
        ("cr4", "completed", 100, 100, False),
        ("cr5", "running", 10, 100, False),
        ("cr6", "pending", 10, 100, False),
    ]
    db = env.db()
    try:
        for tid, status, placed, total, _exp in cases:
            db.add(_task(tid, status=status, total=total, placed=placed))
        db.commit()
    finally:
        db.close()
    for tid, _status, _placed, _total, expected in cases:
        d = env.client.get(f"{API}/map-art/tasks/{tid}/summary").json()
        assert d["can_restart"] is expected, tid


def test_block_color_hex_concrete_16_exact_and_non_gray():
    """_block_color_hex：16 色混凝土精确匹配 web 色板、互不相同、非灰。"""
    colors = ["white", "light_gray", "gray", "black", "brown", "red", "orange", "yellow",
              "lime", "green", "cyan", "light_blue", "blue", "purple", "magenta", "pink"]
    values = [app_module._block_color_hex(f"minecraft:{c}_concrete") for c in colors]
    assert values[2] == "#36393D"  # web CONCRETE_COLORS.gray = [54,57,61]
    assert len(set(values)) == 16
    for v in values:
        assert len(v) == 7 and v.startswith("#")
        r, g, b = int(v[1:3], 16), int(v[3:5], 16), int(v[5:7], 16)
        assert not (r == g == b), v


def test_block_color_hex_normalization_and_unknown():
    """_block_color_hex：大小写 / minecraft: 前缀 / [state] 后缀兼容；未知 → 空串。"""
    assert app_module._block_color_hex("GRAY_CONCRETE") == "#36393D"
    assert app_module._block_color_hex("minecraft:gray_concrete[axis=y]") == "#36393D"
    assert app_module._block_color_hex("minecraft:white_wool") == "#E9ECEC"
    assert app_module._block_color_hex("minecraft:stone") == "#7D7D7D"
    assert app_module._block_color_hex("minecraft:no_such_block") == ""
    assert app_module._block_color_hex(None) == ""


def test_preview_palette_uses_block_palette_not_gray(env):
    """preview 无 color_hex 时走 _block_color_hex 色板 → palette 彩色（不是灰度哈希）。"""
    db = env.db()
    try:
        db.add(_task("pvcol", size_x=3, size_z=1, total=3, placed=0))
        for x, block in enumerate(
            ["minecraft:gray_concrete", "minecraft:red_concrete", "minecraft:white_concrete"]
        ):
            db.add(MapArtBlockState(task_id="pvcol", x=x, y=64, z=0, expected_block=block))
        db.commit()
    finally:
        db.close()

    d = env.client.get(f"{API}/map-art/tasks/pvcol/preview").json()
    assert d["palette"] == ["#36393D", "#8E2020", "#CFD5D6"]
    assert len(set(d["palette"])) == 3


def test_materials_color_hex_fallback_to_block_palette(env):
    """materials[].color_hex 为空 → 用 _block_color_hex(item_id) 回退非空。"""
    db = env.db()
    try:
        db.add(_task("mcol", size_x=1, size_z=1, total=1, placed=0))
        db.add(MapArtMaterial(task_id="mcol", item_id="minecraft:gray_concrete",
                              display_name="灰色混凝土", required_count=1, color_hex=""))
        db.commit()
    finally:
        db.close()

    d = env.client.get(f"{API}/map-art/tasks/mcol/summary").json()
    assert d["materials"][0]["color_hex"] == "#36393D"


def test_map_art_task_logs_no_coordinator_empty(env):
    """logs：无协调器 → 200 {"logs":[],"count":0}（不 500）。"""
    r = env.client.get(f"{API}/map-art/tasks/no-such/logs")
    assert r.status_code == 200
    assert r.json() == {"logs": [], "count": 0}


def test_map_art_task_logs_filters_fields_and_clamps_limit(env, monkeypatch):
    """logs：只白名单 4 字段；limit clamp 1..500 并传给 activity.recent。"""
    calls = []
    rows = [
        {"task_id": "t", "bot_id": "b1", "bot_name": "mf-001", "level": "info",
         "message": "hello", "ts": "2026-12-22T01:02:03+00:00", "secret": "X"},
        {"task_id": "t", "bot_id": "b2", "bot_name": "mf-002", "level": "warn",
         "message": "world", "ts": "2026-12-22T01:02:04+00:00"},
        {"task_id": "t", "bot_id": "b3", "bot_name": "mf-003", "level": "error",
         "message": "boom", "ts": "2026-12-22T01:02:05+00:00"},
    ]

    class FakeActivity:
        def recent(self, limit=100):
            calls.append(limit)
            return rows[-limit:]

    class FakeCoord:
        activity = FakeActivity()

    monkeypatch.setattr(app_module, "resolve_coordinator", lambda tid: FakeCoord())
    r = env.client.get(f"{API}/map-art/tasks/t/logs?limit=2")
    assert r.status_code == 200
    d = r.json()
    assert d["count"] == 2 and len(d["logs"]) == 2
    assert set(d["logs"][0]) == {"bot_name", "level", "message", "ts"}
    assert "secret" not in d["logs"][0]
    assert calls[-1] == 2
    _ = env.client.get(f"{API}/map-art/tasks/t/logs?limit=99999")
    assert calls[-1] == 500


def test_map_art_task_bots_inventory_no_coordinator(env):
    """/bots/inventory：无协调器 → 200 {"bots":[]}。"""
    r = env.client.get(f"{API}/map-art/tasks/no-such/bots/inventory")
    assert r.status_code == 200
    assert r.json() == {"bots": []}


def test_map_art_task_bots_inventory_normalizes_shape(env, monkeypatch):
    """/bots/inventory：coord.get_bot_inventory() 结果按契约字段白名单裁剪。"""

    class FakeCoord:
        async def get_bot_inventory(self):
            return [{
                "bot_id": "mf-001", "bot_name": "mf-001",
                "items": [{"slot": 0, "name": "minecraft:white_concrete", "count": 64, "type": "x"}],
                "total_items": 64, "empty_slots": 30, "total_slots": 36,
                "health": 20, "food": 20, "extra": "drop-me",
            }]

    monkeypatch.setattr(app_module, "resolve_coordinator", lambda tid: FakeCoord())
    d = env.client.get(f"{API}/map-art/tasks/t/bots/inventory").json()
    assert len(d["bots"]) == 1
    b = d["bots"][0]
    assert set(b) == {"bot_id", "bot_name", "items", "total_items", "empty_slots",
                     "total_slots", "health", "food"}
    assert b["items"] == [{"slot": 0, "name": "minecraft:white_concrete", "count": 64}]
    assert "extra" not in b


def test_mf_bots_item_new_fields_from_snapshot(env):
    """mf-bots item：auto_reconnect / action / dimension / region_label / inventory_items / 时间 / pid。"""
    db = env.db()
    try:
        db.add(_instance(
            "ni1", "mf-001", bot_engine="mineflayer", status="running",
            bot_id="mf-001", auto_reconnect=True, pid=1234,
            last_started_at=datetime(2026, 12, 21, 8, 0, tzinfo=timezone.utc),
            last_stopped_at=None,
            last_heartbeat_at=datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc),
        ))
        db.add(BotStatusSnapshot(
            bot_id="mf-001", online=True, health=20, food=18,
            dimension="overworld", region_label="base",
            action="afk",
            inventory_json=json.dumps([
                {"item": "rotten_flesh", "count": 188, "slot": 4, "type": "x"},
                {"item": "minecraft:stone", "count": 2},
            ]),
        ))
        db.commit()
    finally:
        db.close()

    item = env.client.get(f"{API}/mf-bots").json()["items"][0]
    assert item["auto_reconnect"] is True
    assert item["action"] == "afk"
    assert item["dimension"] == "overworld"
    assert item["region_label"] == "base"
    assert item["inventory_items"] == [
        {"item": "rotten_flesh", "count": 188},
        {"item": "minecraft:stone", "count": 2},
    ]
    assert item["last_started_at"].startswith("2026-12-21")
    assert item["last_stopped_at"] == ""
    assert item["last_heartbeat_at"].startswith("2026-12-22")
    assert item["pid"] == 1234


def test_mf_bot_detail_200_and_404(env):
    """单实例 GET：存在返回同结构 item；不存在 404；引擎不匹配 404。"""
    db = env.db()
    try:
        db.add(_instance("di1", "mf-001", bot_engine="mineflayer", status="running"))
        db.add(_instance("di2", "mcc-001", bot_engine="mcc", status="running"))
        db.commit()
    finally:
        db.close()

    r = env.client.get(f"{API}/mf-bots/di1")
    assert r.status_code == 200
    assert r.json()["instance_id"] == "di1"
    assert set(r.json()) == ITEM_KEYS
    assert env.client.get(f"{API}/mf-bots/no-such").status_code == 404
    assert env.client.get(f"{API}/mf-bots/di2").status_code == 404  # mcc 引擎不在 mf-bots
    assert env.client.get(f"{API}/mcc-instances/di2").status_code == 200


def test_avatar_endpoint_200_png_mocked(env, monkeypatch):
    """头像端点：mock _avatar_for_instance → 200 image/png。"""
    db = env.db()
    try:
        db.add(_instance("av1", "mf-avatar", bot_engine="mineflayer"))
        db.commit()
    finally:
        db.close()
    png = app_module._encode_png_rgba(64, 64, bytes([255, 0, 0, 255]) * (64 * 64))
    monkeypatch.setattr(app_module, "_avatar_for_instance", lambda instance_id: png)

    r = env.client.get(f"{API}/mf-bots/av1/avatar")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/png")
    assert r.content == png


def test_avatar_endpoint_404_cases(env, monkeypatch):
    """头像端点：不存在 404；有实例但无头像 → 404 JSON detail。"""
    db = env.db()
    try:
        db.add(_instance("av2", "mf-avatar2", bot_engine="mineflayer"))
        db.commit()
    finally:
        db.close()
    assert env.client.get(f"{API}/mf-bots/no-such/avatar").status_code == 404
    monkeypatch.setattr(app_module, "_avatar_for_instance", lambda instance_id: None)
    r = env.client.get(f"{API}/mf-bots/av2/avatar")
    assert r.status_code == 404
    assert "detail" in r.json()


def test_avatar_png_crop_head_8x8_to_64(env):
    """_avatar_from_skin_png：裁 (8,8)-(15,15) 头部正面并放大 8 倍 → 64×64。"""
    w = h = 16
    pixels = bytearray(w * h * 4)
    for i in range(w * h):
        pixels[i * 4 + 3] = 255
    # 头部正面左上角 (8,8) 涂红、右下角 (15,15) 涂蓝
    pixels[(8 * w + 8) * 4:(8 * w + 8) * 4 + 4] = bytes([255, 0, 0, 255])
    pixels[(15 * w + 15) * 4:(15 * w + 15) * 4 + 4] = bytes([0, 0, 255, 255])
    skin = app_module._encode_png_rgba(w, h, pixels)

    out = app_module._avatar_from_skin_png(skin)
    ow, oh, op = app_module._decode_png_rgba(out)
    assert (ow, oh) == (64, 64)
    assert op[0:4] == bytes([255, 0, 0, 255])  # 放大后左上角 = 源 (8,8)
    assert op[(63 * 64 + 63) * 4:(63 * 64 + 63) * 4 + 4] == bytes([0, 0, 255, 255])


def test_avatar_for_instance_full_flow_and_cache(env, monkeypatch):
    """_avatar_for_instance 完整链路（mock 网络）+ 成功缓存 1h / 失败负缓存 60s。"""
    import vmtools_next.data.db as data_db_module

    db = env.db()
    try:
        db.add(_instance(
            "avfull", "mf-avfull", bot_engine="mineflayer", account_profile_id="ap-full",
            # v0.2.0 热修：authserver/authenticate 只允许非 running（在线会顶掉 accessToken 踢 bot）
            status="stopped",
        ))
        db.add(MccAccountProfileModel(
            profile_id="ap-full", name="ap-full", auth_type="yggdrasil",
            username="user@example.com", password_secret="pw-SECRET-123",
            auth_server_url="https://skin.example", auth_api_path="/api/yggdrasil",
        ))
        db.commit()
    finally:
        db.close()
    monkeypatch.setattr(data_db_module, "get_session_factory", lambda: env.Session)
    app_module.clear_avatar_cache()

    calls = []

    def fake_http(url, payload=None):
        calls.append((url, payload))
        if url.endswith("/authserver/authenticate"):
            assert payload["username"] == "user@example.com"
            assert payload["password"] == "pw-SECRET-123"
            assert payload["requestUser"] is True
            assert payload["agent"] == {"name": "Minecraft", "version": 1}
            return {"selectedProfile": {"id": "abc123", "name": "Player"}}
        assert "/sessionserver/session/minecraft/profile/abc123" in url
        value = base64.b64encode(json.dumps(
            {"textures": {"SKIN": {"url": "https://cdn.example/skin.png"}}}
        ).encode()).decode()
        return {"properties": [{"name": "textures", "value": value}]}

    skin = app_module._encode_png_rgba(16, 16, bytes([9, 8, 7, 255]) * (16 * 16))

    class _Resp:
        def read(self):
            return skin

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(app_module, "_avatar_http_json", fake_http)
    monkeypatch.setattr(app_module.urllib.request, "urlopen", lambda *a, **k: _Resp())

    out = app_module._avatar_for_instance("avfull")
    assert out is not None and out[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(calls) == 2
    # 第二次命中缓存（不再发网络请求）
    assert app_module._avatar_for_instance("avfull") == out
    assert len(calls) == 2
    # 缓存 TTL 约 3600s
    import time as _time
    exp, val = app_module._AVATAR_CACHE["avfull"]
    assert val == out and exp - _time.time() > 3000

    # 无档案实例 → None → 负缓存 60s
    assert app_module._avatar_for_instance("no-such-instance") is None
    exp2, val2 = app_module._AVATAR_CACHE["no-such-instance"]
    assert val2 is None and exp2 - _time.time() <= 61


def test_avatar_http_json_sends_mozilla_user_agent(monkeypatch):
    """_avatar_http_json 必须带 User-Agent: Mozilla/5.0（皮肤站无 UA 会 403）。"""
    captured = {}

    class _Resp:
        def read(self):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        captured["ua"] = req.get_header("User-agent")
        captured["url"] = req.full_url
        return _Resp()

    monkeypatch.setattr(app_module.urllib.request, "urlopen", fake_urlopen)
    assert app_module._avatar_http_json("https://skin.example/x", {"a": 1}) == {"ok": True}
    assert captured["ua"] == "Mozilla/5.0"
    assert captured["url"] == "https://skin.example/x"


def test_avatar_online_instance_never_authenticates(env, monkeypatch):
    """v0.2.0 热修回归：status=running 且无 live username 时，绝不能走 authserver/authenticate。

    实测事故：mf-001 在线时调头像 → authserver/authenticate 顶掉旧 accessToken →
    health check 报「Bot mf-001 disconnected during health check」→ 实例 stopped。
    """
    import vmtools_next.data.db as data_db_module

    db = env.db()
    try:
        db.add(_instance("avonline", "mf-avonline", bot_engine="mineflayer",
                         account_profile_id="ap-online", status="running"))
        db.add(MccAccountProfileModel(
            profile_id="ap-online", name="ap-online", auth_type="yggdrasil",
            username="user@example.com", password_secret="pw-SECRET-123",
            auth_server_url="https://skin.example", auth_api_path="/api/yggdrasil",
        ))
        db.commit()
    finally:
        db.close()
    monkeypatch.setattr(data_db_module, "get_session_factory", lambda: env.Session)
    app_module.clear_avatar_cache()
    monkeypatch.setattr(app_module, "_mineflayer_live_username", lambda inst: "")
    calls = []
    monkeypatch.setattr(app_module, "_avatar_http_json", lambda *a, **k: calls.append(a) or {})

    assert app_module._avatar_for_instance("avonline") is None
    assert calls == []  # 没有发出任何 auth 请求


# ──────────────────────────────────────────────
# v0.3.0 · /api/app 实例 item 新增 6 字段（18 号 §1.3-J / §2.1）
# ──────────────────────────────────────────────

def test_instance_item_v030_new_fields_list_and_detail(env):
    """v0.3.0 J1：列表与详情 item 都带 6 个新字段，值与实例行一致。"""
    db = env.db()
    try:
        mf = _instance(
            "v3i1", "mf-v3-001", bot_engine="mineflayer", status="running",
            bot_id="mf-bot-v3-001", account_profile_id="ap-v3-001", binary_mode="copy",
        )
        mf.mcp_port = 33101
        mf.mc_server_host = "play.example.com"
        mf.mc_server_port = 25566
        mcc = _instance(
            "v3i2", "mcc-v3-001", bot_engine="mcc", status="stopped",
            bot_id="mcc-bot-v3-001",
        )
        mcc.mcp_port = 33102
        db.add_all([mf, mcc])
        db.commit()
    finally:
        db.close()

    mf_list = env.client.get(f"{API}/mf-bots").json()["items"][0]
    mf_detail = env.client.get(f"{API}/mf-bots/v3i1").json()
    for item in (mf_list, mf_detail):
        assert set(item) == ITEM_KEYS
        assert item["bot_id"] == "mf-bot-v3-001"
        assert item["mcp_port"] == 33101
        assert item["mc_server_host"] == "play.example.com"
        assert item["mc_server_port"] == 25566
        assert item["account_profile_id"] == "ap-v3-001"
        assert item["binary_mode"] == "copy"

    mcc_list = env.client.get(f"{API}/mcc-instances").json()["items"][0]
    mcc_detail = env.client.get(f"{API}/mcc-instances/v3i2").json()
    for item in (mcc_list, mcc_detail):
        assert set(item) == ITEM_KEYS
        assert item["bot_id"] == "mcc-bot-v3-001"
        assert item["mcp_port"] == 33102
        assert item["mc_server_host"] == "mangocraft.cn"
        assert item["mc_server_port"] == 25565
        assert item["account_profile_id"] == ""  # None 兜底 → ""
        assert item["binary_mode"] == "symlink"


def test_instance_item_v030_new_fields_null_fallback(env):
    """v0.3.0 J1：新字段空值容错，None → "" / 0 不抛异常。"""
    inst = _instance("v3null", "v3-null", bot_engine="mineflayer")
    inst.bot_id = None
    inst.mcp_port = None
    inst.mc_server_host = None
    inst.mc_server_port = None
    inst.account_profile_id = None
    inst.binary_mode = None

    item = app_module._instance_item(inst, None, None, None)
    assert item["bot_id"] == ""
    assert item["mcp_port"] == 0
    assert item["mc_server_host"] == ""
    assert item["account_profile_id"] == ""
    assert item["binary_mode"] == ""
    assert isinstance(item["mc_server_port"], int)


def test_instance_item_v030_new_fields_no_secret_leak(env):
    """v0.3.0 J3：新字段严格白名单，不新增 token/password 类字段，也不回显 secret 值。"""
    db = env.db()
    try:
        db.add(_instance(
            "v3s1", "mf-v3-secret", bot_engine="mineflayer",
            account_profile_id="ap-v3-secret", binary_mode="symlink",
        ))
        db.commit()
    finally:
        db.close()

    for r in (env.client.get(f"{API}/mf-bots"), env.client.get(f"{API}/mf-bots/v3s1")):
        assert r.status_code == 200
        assert "TOP-SECRET-DO-NOT-LEAK" not in r.text
        assert "mcp_auth_token_secret" not in r.text
        assert "mcp_auth_token_hash" not in r.text
        assert "password_secret" not in r.text
        items = r.json().get("items") or [r.json()]
        for item in items:
            assert set(item) == ITEM_KEYS
            assert not any(
                ("secret" in k.lower() or "token" in k.lower() or "password" in k.lower())
                for k in item
            )
