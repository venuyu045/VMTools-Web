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

import json
import itertools
from datetime import datetime, timezone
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
from vmtools_next.data.models.mcc_remote import MccInstanceModel
from vmtools_next.data.models.warehouse import WarehouseModel

API = "/api/app"

ALL_PATHS = [
    f"{API}/home/summary",
    f"{API}/mf-bots",
    f"{API}/mcc-instances",
    f"{API}/map-art/tasks",
    f"{API}/map-art/tasks/t1/summary",
    f"{API}/map-art/tasks/t1/preview",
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
    """每个测试前后清空 preview 全局缓存，避免跨测试污染。"""
    app_module.clear_preview_cache()
    yield
    app_module.clear_preview_cache()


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
    assert set(d) == {"generated_at", "stats", "current_task", "quick", "recent_activity"}
    assert d["stats"] == {
        "online_bots": 0,
        "total_bots": 0,
        "online_players": 0,
        "warehouses": 0,
        "total_items": 0,
    }
    assert d["current_task"] is None
    assert d["quick"] == {
        "mf_bots": {"online": 0, "total": 0},
        "mcc_instances": {"online": 0, "total": 0},
        "dispatch_queue": 0,
        "map_art_running": 0,
    }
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
    assert set(ct) == {
        "task_id", "name", "status", "percent", "placed", "total",
        "rate", "eta_seconds", "size_x", "size_z", "bot_name",
    }

    assert d["quick"]["mf_bots"] == {"online": 2, "total": 4}
    assert d["quick"]["mcc_instances"] == {"online": 1, "total": 1}
    assert d["quick"]["dispatch_queue"] == 3
    assert d["quick"]["map_art_running"] == 1

    assert len(d["recent_activity"]) == 1
    act = d["recent_activity"][0]
    assert set(act) == {"kind", "text", "time"}
    assert act["kind"] == "map_art"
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

    # 全部 completed：current_task → null
    db = env.db()
    try:
        db.query(MapArtTask).update({"status": "completed"})
        db.commit()
    finally:
        db.close()
    d = env.client.get(f"{API}/home/summary").json()
    assert d["current_task"] is None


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
    assert ct["eta_seconds"] == 140
    assert ct["bot_name"] == "mf-001"


# ──────────────────────────────────────────────
# 1.2 GET /api/app/mf-bots · GET /api/app/mcc-instances
# ──────────────────────────────────────────────

ITEM_KEYS = {
    "instance_id", "slug", "display_name", "bot_engine", "status", "online",
    "mc_username", "server", "mc_version", "task", "inventory_used", "inventory_total",
    "health", "food", "position", "latency_ms",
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
    assert d["eta_seconds"] == 50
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
    ):
        assert p in paths, p


def test_main_module_registers_app_router():
    """main.py 已 import 并 include_router(app_router)（静态断言，避免触发 main 的配置加载）。"""
    from pathlib import Path

    main_py = Path(__file__).resolve().parents[1] / "src" / "vmtools_next" / "main.py"
    src = main_py.read_text(encoding="utf-8")
    assert "from vmtools_next.api.routers.app import router as app_router" in src
    assert "app.include_router(app_router)" in src
