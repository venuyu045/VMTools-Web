"""test_projection_build_router.py — /api/projection-build 路由契约冒烟测试。

不连真实 DB / 真 bot：TestClient + 内存 sqlite（dependency override get_db）
+ monkeypatch 掉 LitematicaParser 与 core.projection_build.runner。

覆盖：
  - POST /tasks（200 落库 + 400 解析失败/空投影）
  - GET /tasks（列表 + status 过滤）/ GET /tasks/{id}（200/404）
  - POST start/pause/resume/stop 的生命周期 + 400（缺 bot_id / 无 client / 未连接）
  - DELETE /tasks/{id}（含运行中先 stop）
  - GET /tasks/{id}/status 合成实时 printer_status
  - 403 非 admin / 401 未登录
  - task-5 runner 模块未就位 → 503 合理报错
"""
from __future__ import annotations

import sys
import types
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from vmtools_next.api.deps import get_current_user, get_db, require_admin
from vmtools_next.api.routers import projection_build as pb_router
from vmtools_next.data.db import Base
from vmtools_next.data.models import ProjectionBuildTask

API = "/api/projection-build"


# ──────────────────────────────────────────────
# 测试脚手架：内存 sqlite + TestClient
# ──────────────────────────────────────────────

def _make_engine():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return engine


class Env:
    """一套独立的 app + 内存库（每个测试一份）。"""

    def __init__(self, admin=True):
        self.engine = _make_engine()
        self.Session = sessionmaker(bind=self.engine, autocommit=False, autoflush=False)
        self.app = FastAPI()
        self.app.include_router(pb_router.router)

        def _override_get_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        self.app.dependency_overrides[get_db] = _override_get_db
        if admin:
            self.app.dependency_overrides[require_admin] = lambda: {"id": "u1", "role": "site_admin"}
        self.client = TestClient(self.app)

    def db(self):
        return self.Session()


@pytest.fixture
def env():
    e = Env(admin=True)
    yield e
    e.engine.dispose()


# ──────────────────────────────────────────────
# 假 LitematicaParser / 假 runner / 假 main pool
# ──────────────────────────────────────────────

class FakeParsed:
    def __init__(self, layers=None):
        self.layers = layers if layers is not None else {}
        self.total_blocks = sum(len(v) for v in self.layers.values())


def install_parser(monkeypatch, layers=None, size=(3, 3, 3), fail=False):
    """把 pb_router._litematica_parser 换成假 parser。"""
    parsed = FakeParsed(layers if layers is not None else {})

    class FakeParser:
        @staticmethod
        async def parse_file(path):
            if fail:
                raise FileNotFoundError(f"no such file: {path}")
            return parsed

        @staticmethod
        def bounding_size(p):
            return size

    monkeypatch.setattr(pb_router, "_litematica_parser", lambda: FakeParser)
    return parsed


def sample_layers():
    """两层样例：y=0 两个 stone_bricks；y=1 一个 oak_stairs（带 state）。"""
    return {
        0: [
            (0, 0, 0, "minecraft:stone_bricks"),
            (1, 0, 0, "minecraft:stone_bricks"),
        ],
        1: [
            (0, 1, 0, "minecraft:oak_stairs[facing=north,half=bottom]"),
        ],
    }


class FakeRunner:
    instances: dict = {}

    def __init__(self, task_id=None, targets=None, config=None, client=None):
        self.task_id = task_id
        self.targets = targets or []
        self.config = config or {}
        self.client = client
        self.calls: list[str] = []
        FakeRunner.instances[task_id] = self

    async def start(self):
        self.calls.append("start")
        return {"success": True, "task_id": self.task_id, "started": True}

    async def pause(self):
        self.calls.append("pause")
        return {"success": True}

    async def resume(self):
        self.calls.append("resume")
        return {"success": True}

    async def stop(self):
        self.calls.append("stop")
        return {"success": True}


def install_runner(monkeypatch):
    """把 pb_router._get_runner_module 换成假 runner 模块。"""
    mod = types.ModuleType("vmtools_next.core.projection_build.runner")
    mod.RUNNERS = {}
    mod.ProjectionBuildRunner = FakeRunner
    mod.get_runner = lambda tid: mod.RUNNERS.get(tid)
    mod.drop_runner = lambda tid: mod.RUNNERS.pop(tid, None)
    monkeypatch.setattr(pb_router, "_get_runner_module", lambda: mod)
    FakeRunner.instances = {}
    return mod


class FakeClient:
    def __init__(self, connected=True, status=None):
        self.is_connected = connected
        self._status = status if status is not None else {
            "state": "running", "total": 10, "done": 3, "remaining": 7, "failed": 0,
        }
        self.printer_status_calls = 0

    async def printer_status(self):
        self.printer_status_calls += 1
        return self._status


class FakePool:
    def __init__(self, clients=None):
        self._clients = clients or {}

    def get_client(self, bot_id):
        return self._clients.get(bot_id)


def install_fake_main(monkeypatch, pool):
    """向 sys.modules 注入假 vmtools_next.main（只需 get_pool_for_engine）。"""
    fake_main = types.ModuleType("vmtools_next.main")
    fake_main.get_pool_for_engine = lambda engine: pool if engine == "mineflayer" else None
    monkeypatch.setitem(sys.modules, "vmtools_next.main", fake_main)
    return fake_main


def create_payload(**over):
    payload = {
        "name": "3x3x3 空心壳",
        "litematic_path": "/tmp/sample_shell_3x3x3.litematic",
        "origin": {"x": 100, "y": 64, "z": -200},
        "bot_id": "mf-001",
        "config": {"range": 5, "blocksPerTick": 16, "allow_scaffold": True},
    }
    payload.update(over)
    return payload


def create_task(env):
    """装好 parser 后经 API 建一个任务，返回 JSON。"""
    r = env.client.post(f"{API}/tasks", json=create_payload())
    assert r.status_code == 200, r.text
    return r.json()


# ──────────────────────────────────────────────
# POST /tasks
# ──────────────────────────────────────────────

def test_create_task_parses_and_persists(monkeypatch, env):
    install_parser(monkeypatch, sample_layers(), size=(3, 3, 3))
    r = env.client.post(f"{API}/tasks", json=create_payload())
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["task_id"]) == 12
    assert body["name"] == "3x3x3 空心壳"
    assert body["status"] == "draft"
    assert body["litematic_path"] == "/tmp/sample_shell_3x3x3.litematic"
    assert (body["origin_x"], body["origin_y"], body["origin_z"]) == (100, 64, -200)
    assert (body["size_x"], body["size_y"], body["size_z"]) == (3, 3, 3)
    assert body["total_blocks"] == 3
    assert body["bot_id"] == "mf-001"
    # 缺省 config 合并：用户传的覆盖，未传的取默认（allow_scaffold 默认 False）
    assert body["config"]["allow_scaffold"] is True
    assert body["config"]["range"] == 5
    assert body["config"]["stair_facing_mode"] == "stand"
    assert body["config"]["verify"] is True
    assert body["created_at"]

    db = env.db()
    try:
        row = db.query(ProjectionBuildTask).filter_by(task_id=body["task_id"]).first()
        assert row is not None
        assert row.status == "draft" and row.total_blocks == 3
    finally:
        db.close()


def test_create_task_parse_error_returns_400(monkeypatch, env):
    install_parser(monkeypatch, fail=True)
    r = env.client.post(f"{API}/tasks", json=create_payload())
    assert r.status_code == 400
    assert "投影解析失败" in r.json()["detail"]


def test_create_task_empty_projection_returns_400(monkeypatch, env):
    install_parser(monkeypatch, layers={}, size=(0, 0, 0))
    r = env.client.post(f"{API}/tasks", json=create_payload())
    assert r.status_code == 400
    assert "0 个方块" in r.json()["detail"]


def test_create_task_blank_name_returns_400(monkeypatch, env):
    install_parser(monkeypatch, sample_layers())
    r = env.client.post(f"{API}/tasks", json=create_payload(name="   "))
    assert r.status_code == 400


# ──────────────────────────────────────────────
# GET /tasks + GET /tasks/{id}
# ──────────────────────────────────────────────

def test_list_filter_and_detail(monkeypatch, env):
    install_parser(monkeypatch, sample_layers())
    a = env.client.post(f"{API}/tasks", json=create_payload(name="A")).json()
    b = env.client.post(f"{API}/tasks", json=create_payload(name="B")).json()

    # 把 A 改成 stopped，验证 ?status= 过滤
    db = env.db()
    try:
        row = db.query(ProjectionBuildTask).filter_by(task_id=a["task_id"]).first()
        row.status = "stopped"
        db.commit()
    finally:
        db.close()

    r = env.client.get(f"{API}/tasks")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    assert {t["task_id"] for t in body["tasks"]} == {a["task_id"], b["task_id"]}

    r = env.client.get(f"{API}/tasks", params={"status": "stopped"})
    assert r.status_code == 200
    assert [t["task_id"] for t in r.json()["tasks"]] == [a["task_id"]]

    r = env.client.get(f"{API}/tasks/{b['task_id']}")
    assert r.status_code == 200
    assert r.json()["name"] == "B"

    r = env.client.get(f"{API}/tasks/does-not-exist")
    assert r.status_code == 404


# ──────────────────────────────────────────────
# start：走 mineflayer pool + fake runner
# ──────────────────────────────────────────────

def test_start_success_uses_pool_client_and_builds_targets(monkeypatch, env):
    install_parser(monkeypatch, sample_layers(), size=(3, 3, 3))
    install_runner(monkeypatch)
    client = FakeClient(connected=True)
    install_fake_main(monkeypatch, FakePool({"mf-001": client}))

    task = create_task(env)
    r = env.client.post(f"{API}/tasks/{task['task_id']}/start", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["success"] is True
    assert body["task_id"] == task["task_id"]
    assert body["status"] == "running"

    runner = FakeRunner.instances[task["task_id"]]
    assert runner.calls == ["start"]
    assert runner.client is client
    # targets 换算：origin(100,64,-200) + 相对坐标；state 从 blockstate 字符串拆出
    got = {(t["x"], t["y"], t["z"], t["block"], tuple(sorted((t["state"] or {}).items())))
           for t in runner.targets}
    assert (100, 64, -200, "stone_bricks", ()) in got
    assert (101, 64, -200, "stone_bricks", ()) in got
    assert (100, 65, -200, "oak_stairs", (("facing", "north"), ("half", "bottom"))) in got

    db = env.db()
    try:
        row = db.query(ProjectionBuildTask).filter_by(task_id=task["task_id"]).first()
        assert row.status == "running"
        assert row.started_at is not None
    finally:
        db.close()


def test_start_without_bot_id_returns_400(monkeypatch, env):
    install_parser(monkeypatch, sample_layers())
    payload = create_payload()
    payload.pop("bot_id")
    r = env.client.post(f"{API}/tasks", json=payload)
    assert r.status_code == 200
    tid = r.json()["task_id"]
    r = env.client.post(f"{API}/tasks/{tid}/start", json={})
    assert r.status_code == 400
    assert "bot_id" in r.json()["detail"]


def test_start_no_client_returns_400(monkeypatch, env):
    install_parser(monkeypatch, sample_layers())
    task = create_task(env)
    install_fake_main(monkeypatch, FakePool({}))  # pool 里没有这个 bot
    r = env.client.post(f"{API}/tasks/{task['task_id']}/start", json={})
    assert r.status_code == 400


def test_start_disconnected_client_returns_400(monkeypatch, env):
    install_parser(monkeypatch, sample_layers())
    task = create_task(env)
    install_fake_main(monkeypatch, FakePool({"mf-001": FakeClient(connected=False)}))
    r = env.client.post(f"{API}/tasks/{task['task_id']}/start", json={})
    assert r.status_code == 400
    assert "未连接" in r.json()["detail"]


def test_start_with_body_bot_id_override(monkeypatch, env):
    install_parser(monkeypatch, sample_layers())
    install_runner(monkeypatch)
    client2 = FakeClient(connected=True)
    install_fake_main(monkeypatch, FakePool({"mf-002": client2}))
    task = create_task(env)  # bot_id=mf-001 不在 pool
    r = env.client.post(f"{API}/tasks/{task['task_id']}/start", json={"bot_id": "mf-002"})
    assert r.status_code == 200, r.text
    assert FakeRunner.instances[task["task_id"]].client is client2
    db = env.db()
    try:
        assert db.query(ProjectionBuildTask).filter_by(task_id=task["task_id"]).first().bot_id == "mf-002"
    finally:
        db.close()


def test_start_runner_module_missing_returns_503(monkeypatch, env):
    install_parser(monkeypatch, sample_layers())
    install_fake_main(monkeypatch, FakePool({"mf-001": FakeClient(connected=True)}))
    task = create_task(env)

    def _raise_503():
        raise HTTPException(status_code=503, detail="投影建造核心模块未就绪")

    monkeypatch.setattr(pb_router, "_get_runner_module", _raise_503)
    r = env.client.post(f"{API}/tasks/{task['task_id']}/start", json={})
    assert r.status_code == 503
    db = env.db()
    try:
        assert db.query(ProjectionBuildTask).filter_by(task_id=task["task_id"]).first().status == "draft"
    finally:
        db.close()


# ──────────────────────────────────────────────
# pause / resume / stop 生命周期
# ──────────────────────────────────────────────

def test_pause_resume_stop_lifecycle(monkeypatch, env):
    install_parser(monkeypatch, sample_layers())
    install_runner(monkeypatch)
    install_fake_main(monkeypatch, FakePool({"mf-001": FakeClient(connected=True)}))
    task = create_task(env)
    tid = task["task_id"]
    assert env.client.post(f"{API}/tasks/{tid}/start", json={}).status_code == 200

    r = env.client.post(f"{API}/tasks/{tid}/pause")
    assert r.status_code == 200 and r.json()["status"] == "paused"
    assert FakeRunner.instances[tid].calls[-1] == "pause"

    r = env.client.post(f"{API}/tasks/{tid}/resume")
    assert r.status_code == 200 and r.json()["status"] == "running"
    assert FakeRunner.instances[tid].calls[-1] == "resume"

    r = env.client.post(f"{API}/tasks/{tid}/stop")
    assert r.status_code == 200 and r.json()["status"] == "stopped"
    assert FakeRunner.instances[tid].calls[-1] == "stop"

    db = env.db()
    try:
        assert db.query(ProjectionBuildTask).filter_by(task_id=tid).first().status == "stopped"
    finally:
        db.close()


def test_pause_requires_running(monkeypatch, env):
    install_parser(monkeypatch, sample_layers())
    task = create_task(env)
    r = env.client.post(f"{API}/tasks/{task['task_id']}/pause")
    assert r.status_code == 400


def test_control_unknown_task_404(env):
    for suffix in ("pause", "resume", "stop"):
        r = env.client.post(f"{API}/tasks/nope/{suffix}")
        assert r.status_code == 404
    assert env.client.get(f"{API}/tasks/nope/status").status_code == 404


# ──────────────────────────────────────────────
# DELETE
# ──────────────────────────────────────────────

def test_delete_task_and_running_delete_stops_runner(monkeypatch, env):
    install_parser(monkeypatch, sample_layers())
    install_runner(monkeypatch)
    install_fake_main(monkeypatch, FakePool({"mf-001": FakeClient(connected=True)}))

    draft = create_task(env)
    r = env.client.delete(f"{API}/tasks/{draft['task_id']}")
    assert r.status_code == 200 and r.json()["success"] is True
    assert env.client.get(f"{API}/tasks/{draft['task_id']}").status_code == 404

    running = create_task(env)
    tid = running["task_id"]
    assert env.client.post(f"{API}/tasks/{tid}/start", json={}).status_code == 200
    r = env.client.delete(f"{API}/tasks/{tid}")
    assert r.status_code == 200
    assert "stop" in FakeRunner.instances[tid].calls
    assert env.client.get(f"{API}/tasks/{tid}").status_code == 404

    assert env.client.delete(f"{API}/tasks/{draft['task_id']}").status_code == 404


# ──────────────────────────────────────────────
# GET /tasks/{id}/status — 合成实时 printer_status
# ──────────────────────────────────────────────

def test_status_merges_live_printer_status(monkeypatch, env):
    install_parser(monkeypatch, sample_layers())
    task = create_task(env)

    live = {"state": "running", "total": 10, "done": 3, "remaining": 7, "failed": 0}
    client = FakeClient(connected=True, status=live)
    install_fake_main(monkeypatch, FakePool({"mf-001": client}))

    r = env.client.get(f"{API}/tasks/{task['task_id']}/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["task_id"] == task["task_id"]
    assert body["status"] == "draft"
    assert body["printer_status"] == live
    assert client.printer_status_calls == 1


def test_status_without_client_returns_null_printer_status(monkeypatch, env):
    install_parser(monkeypatch, sample_layers())
    task = create_task(env)
    install_fake_main(monkeypatch, FakePool({}))
    r = env.client.get(f"{API}/tasks/{task['task_id']}/status")
    assert r.status_code == 200
    assert r.json()["printer_status"] is None


# ──────────────────────────────────────────────
# 鉴权：403 非 admin / 401 未登录
# ──────────────────────────────────────────────

def test_requires_admin_403(monkeypatch):
    e = Env(admin=False)
    try:
        e.app.dependency_overrides[get_current_user] = (
            lambda: SimpleNamespace(id="u2", role="user", status="approved")
        )
        r = e.client.get(f"{API}/tasks")
        assert r.status_code == 403
    finally:
        e.engine.dispose()


def test_all_endpoints_require_admin_403():
    """9 个接口全部 Depends(require_admin)：非 admin 一律 403。"""
    e = Env(admin=False)
    try:
        e.app.dependency_overrides[get_current_user] = (
            lambda: SimpleNamespace(id="u2", role="user", status="approved")
        )
        targets = [
            ("POST", f"{API}/tasks"),
            ("GET", f"{API}/tasks"),
            ("GET", f"{API}/tasks/nope"),
            ("POST", f"{API}/tasks/nope/start"),
            ("POST", f"{API}/tasks/nope/pause"),
            ("POST", f"{API}/tasks/nope/resume"),
            ("POST", f"{API}/tasks/nope/stop"),
            ("DELETE", f"{API}/tasks/nope"),
            ("GET", f"{API}/tasks/nope/status"),
        ]
        for method, url in targets:
            r = e.client.request(method, url)
            assert r.status_code == 403, f"{method} {url} → {r.status_code}"
    finally:
        e.engine.dispose()


def test_unauthenticated_401(monkeypatch):
    e = Env(admin=False)
    try:
        r = e.client.get(f"{API}/tasks")
        assert r.status_code == 401
    finally:
        e.engine.dispose()
