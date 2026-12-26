"""test_app_v050_api.py — VMTools 安卓 APP 第五版 v0.5.0 后端契约测试。

对应 26-安卓APP第五版-需求审视与实施方案-2026-12-23.md §1.4 H1-H5 / §2.1-§2.3：
  - GET /api/app/revision 新增 projection_build / warehouse / auto_trade 三个 part；
    旧 key 一个不少；对应数据变化 → revision 变化；空库 200；无敏感字段
  - GET /api/app/warehouses/overview 形状 / 空库 200 / 扫描状态合并 / 队列位置 / 无 N+1
  - POST /api/app/warehouses/{warehouse_id}/scan-control 权限 401/403、非法 action、
    缺 bot_id、start 成功（monkeypatch qm）、pause 自动解析 active queue、无 queue
    message、异常干净 500

复用 tests/test_app_api.py 的 Env 夹具（内存 sqlite + FastAPI TestClient）。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import types
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from vmtools_next.api.deps import get_current_user
from vmtools_next.api.routers import app as app_module
from vmtools_next.core import dispatch_service
from vmtools_next.data.db import Base
from vmtools_next.data.models.projection_build import ProjectionBuildTask
from vmtools_next.data.models.warehouse import (
    MaterialItemModel,
    ScanQueueModel,
    ScanStatusModel,
    WarehouseModel,
    WarehouseScanComparisonModel,
)
from tests.test_app_api import Env, _instance

REVISION_API = "/api/app/revision"
OVERVIEW_API = "/api/app/warehouses/overview"
SCAN_CONTROL_API = "/api/app/warehouses/{warehouse_id}/scan-control"
_HEX16 = re.compile(r"^[0-9a-f]{16}$")

_OVERVIEW_ITEM_KEYS = {
    "warehouse_id",
    "name",
    "container_count",
    "total_items",
    "material_count",
    "last_scan_time",
    "scan_status",
    "scan_progress",
    "scan_scanned",
    "scan_total",
    "scan_items",
    "scan_speed",
    "scan_eta_seconds",
    "queue_position",
}


@pytest.fixture(autouse=True)
def _reset_trackers():
    """ProgressTracker 是进程内全局态：每个用例前后清空，避免跨用例污染。"""
    dispatch_service.reset_progress_for_tests()
    yield
    dispatch_service.reset_progress_for_tests()


@pytest.fixture
def env():
    e = Env(admin=True)
    yield e
    e.engine.dispose()


def _get_revision(client) -> dict:
    resp = client.get(REVISION_API)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _expected_revision(parts: dict) -> str:
    raw = json.dumps(parts, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _make_projection_task(task_id: str = "pb1", **kwargs) -> ProjectionBuildTask:
    return ProjectionBuildTask(
        task_id=task_id,
        name=kwargs.pop("name", "投影任务"),
        litematic_path=kwargs.pop("litematic_path", "/tmp/pb.litematic"),
        **kwargs,
    )


def _install_fake_main(monkeypatch, qm=None, pm=None):
    """注入假的 vmtools_next.main（避免真 import 触发 SECRET_KEY 启动校验）。"""
    fake_main = types.ModuleType("vmtools_next.main")
    fake_main.get_scan_queue_manager = lambda: qm
    fake_main.get_plugin_manager = lambda: pm
    monkeypatch.setitem(sys.modules, "vmtools_next.main", fake_main)
    return fake_main


class FakeQueueManager:
    """ScanQueueManager 替身：记录调用 + 可配置返回值/异常。"""

    def __init__(self, enqueue_result=None, control_result=None, queue_list=None):
        self.enqueue_result = enqueue_result or {"ok": True, "queue_id": "queue-12345678"}
        self.control_result = control_result or {"ok": True}
        self.queue_list = queue_list or []
        self.enqueue_calls: list[tuple] = []
        self.control_calls: list[tuple] = []
        self.enqueue_exc: Exception | None = None
        self.control_exc: Exception | None = None

    async def enqueue(self, warehouse_id, bot_id, priority=0):
        self.enqueue_calls.append((warehouse_id, bot_id))
        if self.enqueue_exc is not None:
            raise self.enqueue_exc
        return self.enqueue_result

    async def control(self, queue_id, action):
        self.control_calls.append((queue_id, action))
        if self.control_exc is not None:
            raise self.control_exc
        return self.control_result

    async def list_queue(self):
        return self.queue_list


# ──────────────────────────────────────────────
# 1) GET /api/app/revision — 新 part（H1/H2）
# ──────────────────────────────────────────────


def test_revision_v050_new_parts_exist_and_old_keys_kept(env):
    """新 part 三个都在；旧 5 个 key 一个不少；revision 仍由 parts 的 sha1 得出。"""
    body = _get_revision(env.client)
    parts = body["parts"]

    for key in ("home", "mf_bots", "mcc_instances", "map_art"):
        assert key in parts and isinstance(parts[key], str)
    assert isinstance(parts.get("tasks"), dict)
    for key in ("projection_build", "warehouse", "auto_trade"):
        assert key in parts and isinstance(parts[key], str)

    assert set(body) == {"revision", "parts"}
    assert _HEX16.fullmatch(body["revision"])
    assert body["revision"] == _expected_revision(parts)
    # 同一状态重复调用稳定
    assert _get_revision(env.client) == body


def test_revision_v050_empty_db_200(env):
    """空库：200，revision 合法，新 part 也有值（不因缺表 500）。"""
    body = _get_revision(env.client)
    assert _HEX16.fullmatch(body["revision"])
    assert body["parts"]["projection_build"] == "|0"
    assert body["parts"]["warehouse"] == "0|0||0|0|0.000|0|0|"


def test_revision_v050_changes_when_projection_build_task_created(env):
    """新增 ProjectionBuildTask → projection_build part 变、revision 变；旧 part 不变。"""
    before = _get_revision(env.client)
    assert before["parts"]["projection_build"] == "|0"

    db = env.db()
    try:
        db.add(_make_projection_task(
            "pb1", updated_at=datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)))
        db.commit()
    finally:
        db.close()

    after = _get_revision(env.client)
    assert after["parts"]["projection_build"] != before["parts"]["projection_build"]
    assert after["parts"]["projection_build"].endswith("|1")
    assert after["revision"] != before["revision"]
    # 旧 key 中 mf_bots / mcc_instances / map_art / tasks 不受新模型影响（home 自 v0.6.0 起已纳入 pb 签名）
    for key in ("mf_bots", "mcc_instances", "map_art", "tasks"):
        assert after["parts"][key] == before["parts"][key]


def test_revision_v050_changes_when_projection_build_task_updated(env):
    """ProjectionBuildTask.updated_at 变 → projection_build part 变、revision 变。"""
    db = env.db()
    try:
        db.add(_make_projection_task("pb1"))
        db.commit()
    finally:
        db.close()
    before = _get_revision(env.client)

    db = env.db()
    try:
        row = db.query(ProjectionBuildTask).filter(ProjectionBuildTask.task_id == "pb1").one()
        row.status = "running"
        row.updated_at = datetime(2026, 12, 24, 1, 2, 3, tzinfo=timezone.utc)
        db.commit()
    finally:
        db.close()

    after = _get_revision(env.client)
    assert after["revision"] != before["revision"]
    assert after["parts"]["projection_build"] != before["parts"]["projection_build"]


def test_revision_v050_changes_when_warehouse_changes(env):
    """WarehouseModel count+sum(total_items) 变 → warehouse part 变（含 split 4 段）。"""
    before = _get_revision(env.client)
    assert before["parts"]["warehouse"] == "0|0||0|0|0.000|0|0|"

    db = env.db()
    try:
        db.add(WarehouseModel(warehouse_id="w1", name="一号仓", total_items=321))
        db.commit()
    finally:
        db.close()

    after = _get_revision(env.client)
    fields = after["parts"]["warehouse"].split("|")
    assert len(fields) == 9
    assert fields[0] == "1" and fields[1] == "321"
    assert after["revision"] != before["revision"]


def test_revision_v050_changes_when_scan_comparison_changes(env):
    """WarehouseScanComparisonModel.updated_at 变 → warehouse part 的第三段变。"""
    before = _get_revision(env.client)
    db = env.db()
    try:
        db.add(WarehouseScanComparisonModel(
            warehouse_fk="w1",
            updated_at=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc),
        ))
        db.commit()
    finally:
        db.close()

    after = _get_revision(env.client)
    assert after["parts"]["warehouse"].split("|")[2] != ""
    assert after["revision"] != before["revision"]


def test_revision_v050_changes_when_scan_queue_count_changes(env):
    """ScanQueueModel count 变 → warehouse part 第四段变、revision 变。"""
    before = _get_revision(env.client)
    db = env.db()
    try:
        db.add(ScanQueueModel(queue_id="q1", warehouse_id="w1", bot_id="b1", status="pending"))
        db.commit()
    finally:
        db.close()

    after = _get_revision(env.client)
    assert after["parts"]["warehouse"].split("|")[3] == "1"
    assert after["revision"] != before["revision"]


def test_revision_v050_changes_when_scan_status_progress_changes(env):
    """QA P1-2 回归：ScanStatusModel.progress 变 → warehouse part 变 → revision 变。"""
    db = env.db()
    try:
        db.add(ScanStatusModel(
            warehouse_fk="w1", status="scanning", progress=10.0,
            scanned_containers=1, total_containers=10, items_scanned=5,
        ))
        db.commit()
    finally:
        db.close()
    before = _get_revision(env.client)
    assert before["parts"]["warehouse"].split("|")[5] == "10.000"

    db = env.db()
    try:
        row = db.query(ScanStatusModel).filter(ScanStatusModel.warehouse_fk == "w1").one()
        row.progress = 55.5
        row.scanned_containers = 6
        row.items_scanned = 99
        db.commit()
    finally:
        db.close()
    after = _get_revision(env.client)
    fields = after["parts"]["warehouse"].split("|")
    assert fields[5] == "55.500" and fields[6] == "6" and fields[7] == "99"
    assert after["revision"] != before["revision"]


def test_revision_v050_changes_when_scan_status_text_changes(env):
    """ ScanStatusModel.status 状态词（queued→scanning）也要被 warehouse part 感知。"""
    db = env.db()
    try:
        db.add(ScanStatusModel(warehouse_fk="w1", status="queued", progress=0.0))
        db.commit()
    finally:
        db.close()
    before = _get_revision(env.client)
    assert "queued" in before["parts"]["warehouse"].split("|")[8]
    db = env.db()
    try:
        row = db.query(ScanStatusModel).filter(ScanStatusModel.warehouse_fk == "w1").one()
        row.status = "scanning"
        db.commit()
    finally:
        db.close()
    after = _get_revision(env.client)
    assert "scanning" in after["parts"]["warehouse"].split("|")[8]
    assert after["revision"] != before["revision"]


def test_revision_v050_auto_trade_part_reflects_plugin_state(env, monkeypatch):
    """villager_trade 插件内存状态（total_bought/total_dropped/running/last_result ts）→ auto_trade part。"""

    class _RunningTask:
        def done(self):
            return False

    class _DoneTask:
        def done(self):
            return True

    plugin = SimpleNamespace(
        _total_bought={"b1": 5, "b2": 2},
        _total_dropped={"b1": 1},
        _tasks={"b1": _RunningTask(), "b2": _DoneTask()},
        _last_result={"b1": {"ts": "2026-12-23T10:00:00+00:00"}},
    )
    pm = SimpleNamespace(plugins={"villager_trade": plugin})
    _install_fake_main(monkeypatch, qm=None, pm=pm)

    body = _get_revision(env.client)
    assert body["parts"]["auto_trade"] == "7|1|1|2026-12-23T10:00:00+00:00"

    plugin._total_bought["b1"] = 99
    changed = _get_revision(env.client)
    assert changed["parts"]["auto_trade"] == "101|1|1|2026-12-23T10:00:00+00:00"
    assert changed["revision"] != body["revision"]


def test_revision_v050_auto_trade_absent_does_not_500(env):
    """没有 villager_trade 插件 / 没有 main 模块 → auto_trade 为空串、200 不 500。"""
    body = _get_revision(env.client)
    assert isinstance(body["parts"]["auto_trade"], str)
    assert isinstance(body.get("revision"), str) and isinstance(body.get("parts"), dict)


def test_revision_v050_missing_tables_still_200(env):
    """所有表都不存在 → 仍 200，新 key 也在（逐 part 兜底）。"""
    Base.metadata.drop_all(bind=env.engine)
    body = _get_revision(env.client)
    assert _HEX16.fullmatch(body["revision"])
    for key in ("projection_build", "warehouse", "auto_trade"):
        assert key in body["parts"]
    assert body["revision"] == _expected_revision(body["parts"])


def test_revision_v050_exception_fallback_has_new_keys(env, monkeypatch):
    """_app_revision_parts 抛异常 → get_app_revision 的兜底 parts 也包含新 key。"""
    def _boom(db):
        raise RuntimeError("boom")

    monkeypatch.setattr(app_module, "_app_revision_parts", _boom)
    body = _get_revision(env.client)
    assert body["parts"]["projection_build"] == ""
    assert body["parts"]["warehouse"] == ""
    assert body["parts"]["auto_trade"] == ""
    assert body["revision"] == _expected_revision(body["parts"])


def test_revision_v050_has_no_sensitive_fields(env):
    """新 part 也不泄漏敏感字段：顶层只有 revision/parts，无 token/password。"""
    db = env.db()
    try:
        db.add(_instance("i1", "mf-001", bot_engine="mineflayer"))
        db.add(WarehouseModel(warehouse_id="w1", name="w1", total_items=10))
        db.commit()
    finally:
        db.close()

    resp = env.client.get(REVISION_API)
    assert resp.status_code == 200
    text = resp.text
    assert "TOP-SECRET-DO-NOT-LEAK" not in text
    assert "mcp_auth_token" not in text
    assert "password" not in text.lower()
    assert set(resp.json()) == {"revision", "parts"}


# ──────────────────────────────────────────────
# 2) GET /api/app/warehouses/overview（H4）
# ──────────────────────────────────────────────


def test_warehouse_overview_empty_db_200(env):
    """空库 → 200，严格 {"items": [], "total": 0}（不 500）。"""
    resp = env.client.get(OVERVIEW_API)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"items": [], "total": 0}


def test_warehouse_overview_missing_tables_still_200(env):
    """表都不存在 → 仍 200 空列表（任何异常不 500）。"""
    Base.metadata.drop_all(bind=env.engine)
    resp = env.client.get(OVERVIEW_API)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"items": [], "total": 0}


def test_warehouse_overview_shape_and_scan_status_merge(env):
    """有数据：一请求返回全部仓 + 扫描状态合并 + material_count，字段白名单齐全。"""
    db = env.db()
    try:
        db.add_all([
            WarehouseModel(
                warehouse_id="w1", name="一号仓", container_count=12, total_items=345,
                last_scan_time=datetime(2026, 12, 23, 8, 30, tzinfo=timezone.utc),
            ),
            WarehouseModel(warehouse_id="w2", name="二号仓", container_count=3, total_items=20),
            MaterialItemModel(warehouse_fk="w1", item_id="minecraft:stone", display_name="石头", count=100),
            MaterialItemModel(warehouse_fk="w1", item_id="minecraft:dirt", display_name="泥土", count=50),
            MaterialItemModel(warehouse_fk="w2", item_id="minecraft:sand", display_name="沙子", count=7),
            ScanStatusModel(
                warehouse_fk="w1", status="scanning", progress=42.5,
                total_containers=40, scanned_containers=17, items_scanned=777,
            ),
        ])
        db.commit()
    finally:
        db.close()

    resp = env.client.get(OVERVIEW_API)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 2 and len(body["items"]) == 2
    by_id = {it["warehouse_id"]: it for it in body["items"]}

    assert set(by_id["w1"]) == _OVERVIEW_ITEM_KEYS
    assert by_id["w1"]["name"] == "一号仓"
    assert by_id["w1"]["container_count"] == 12
    assert by_id["w1"]["total_items"] == 345
    assert by_id["w1"]["material_count"] == 2
    assert by_id["w1"]["last_scan_time"].startswith("2026-12-23")
    assert by_id["w1"]["scan_status"] == "scanning"
    assert by_id["w1"]["scan_progress"] == 42.5
    assert by_id["w1"]["scan_scanned"] == 17
    assert by_id["w1"]["scan_total"] == 40
    assert by_id["w1"]["scan_items"] == 777
    assert by_id["w1"]["queue_position"] is None
    # w2 没有 ScanStatus 行 → 合理缺省
    assert by_id["w2"]["scan_status"] == "idle"
    assert by_id["w2"]["scan_progress"] == 0.0
    assert by_id["w2"]["scan_scanned"] == 0
    assert by_id["w2"]["scan_total"] == 0
    assert by_id["w2"]["scan_items"] == 0
    assert by_id["w2"]["material_count"] == 1


def test_warehouse_overview_scan_status_missing_defaults(env):
    """无 scan_status 行 → scan_status=idle、零值，不 500。"""
    db = env.db()
    try:
        db.add(WarehouseModel(warehouse_id="w1", name="空状态仓"))
        db.commit()
    finally:
        db.close()
    item = env.client.get(OVERVIEW_API).json()["items"][0]
    assert item["scan_status"] == "idle"
    assert (item["scan_progress"], item["scan_scanned"], item["scan_total"], item["scan_items"]) == (0.0, 0, 0, 0)


def test_warehouse_overview_queue_position(env, monkeypatch):
    """list_queue() 的 pending 项按 created_at 升序给 1-based 排队位置；无 queue → None。"""
    db = env.db()
    try:
        db.add_all([
            WarehouseModel(warehouse_id="w1", name="w1"),
            WarehouseModel(warehouse_id="w2", name="w2"),
        ])
        db.commit()
    finally:
        db.close()

    qm = FakeQueueManager(queue_list=[
        {"queue_id": "q-old", "warehouse_id": "w0", "status": "pending",
         "created_at": "2026-12-23T09:00:00+00:00"},
        {"queue_id": "q-mid", "warehouse_id": "w1", "status": "pending",
         "created_at": "2026-12-23T09:01:00+00:00"},
        {"queue_id": "q-new", "warehouse_id": "w2", "status": "pending",
         "created_at": "2026-12-23T09:02:00+00:00"},
        {"queue_id": "q-run", "warehouse_id": "w1", "status": "running",
         "created_at": "2026-12-23T09:03:00+00:00"},
    ])
    _install_fake_main(monkeypatch, qm=qm)

    by_id = {it["warehouse_id"]: it for it in env.client.get(OVERVIEW_API).json()["items"]}
    assert by_id["w1"]["queue_position"] == 2
    assert by_id["w2"]["queue_position"] == 3


def test_warehouse_overview_queue_manager_none_still_200(env):
    """get_scan_queue_manager() 为 None（默认测试环境）→ 200，queue_position null。"""
    db = env.db()
    try:
        db.add(WarehouseModel(warehouse_id="w1", name="w1"))
        db.commit()
    finally:
        db.close()
    resp = env.client.get(OVERVIEW_API)
    assert resp.status_code == 200
    assert resp.json()["items"][0]["queue_position"] is None


def test_warehouse_overview_list_queue_exception_still_200(env, monkeypatch):
    """list_queue 抛异常 → 不 500，仍返回仓库列表。"""
    class BrokenQM:
        async def list_queue(self):
            raise RuntimeError("queue boom")

    _install_fake_main(monkeypatch, qm=BrokenQM())
    db = env.db()
    try:
        db.add(WarehouseModel(warehouse_id="w1", name="w1"))
        db.commit()
    finally:
        db.close()
    resp = env.client.get(OVERVIEW_API)
    assert resp.status_code == 200
    assert resp.json()["total"] == 1


def test_warehouse_overview_requires_auth_401():
    """未登录 → 401。"""
    e = Env(admin=False)
    try:
        assert e.client.get(OVERVIEW_API).status_code == 401
    finally:
        e.engine.dispose()


def test_warehouse_overview_forbidden_non_admin_403():
    """普通用户（role=user）→ 403。"""
    e = Env(admin=False)
    try:
        e.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id="u2", username="user", role="user"
        )
        assert e.client.get(OVERVIEW_API).status_code == 403
    finally:
        e.engine.dispose()


def test_warehouse_overview_no_n_plus_one(env):
    """仓库数量 1 → 5，SQL 语句数不随仓库数增长（无 N+1）。"""
    from sqlalchemy import event

    def _count_statements(n_wh: int, prefix: str) -> int:
        db = env.db()
        try:
            for i in range(n_wh):
                db.add(WarehouseModel(warehouse_id=f"{prefix}{i}", name=f"{prefix}{i}", total_items=i))
            db.commit()
        finally:
            db.close()
        stmts = []

        def _before(conn, cursor, statement, parameters, context, executemany):
            stmts.append(statement)

        event.listen(env.engine, "before_cursor_execute", _before)
        try:
            assert env.client.get(OVERVIEW_API).status_code == 200
        finally:
            event.remove(env.engine, "before_cursor_execute", _before)
        return len(stmts)

    one = _count_statements(1, "one-")
    many = _count_statements(4, "many-")
    assert many == one, f"疑似 N+1：1 仓 {one} 条 SQL vs 4 仓 {many} 条"


# ──────────────────────────────────────────────
# 3) POST /api/app/warehouses/{warehouse_id}/scan-control（H3）
# ──────────────────────────────────────────────


def _post_control(client, warehouse_id="w1", **body):
    return client.post(SCAN_CONTROL_API.format(warehouse_id=warehouse_id), json=body)


def test_scan_control_requires_auth_401():
    """未登录 → 401。"""
    e = Env(admin=False)
    try:
        r = _post_control(e.client, action="start", bot_id="b1")
        assert r.status_code == 401
    finally:
        e.engine.dispose()


def test_scan_control_forbidden_non_admin_403():
    """普通用户（role=user）→ 403。"""
    e = Env(admin=False)
    try:
        e.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id="u2", username="user", role="user"
        )
        r = _post_control(e.client, action="start", bot_id="b1")
        assert r.status_code == 403
    finally:
        e.engine.dispose()


def test_scan_control_invalid_action_400(env):
    """非法 action → 400（在任何 qm 调用之前）。"""
    r = _post_control(env.client, action="explode")
    assert r.status_code == 400
    assert "action" in r.json()["detail"].lower() or "非法" in r.json()["detail"]


def test_scan_control_start_missing_bot_id_400(env):
    """action=start 缺 bot_id → 400。"""
    r = _post_control(env.client, action="start")
    assert r.status_code == 400
    assert "bot_id" in r.json()["detail"]


def test_scan_control_start_success_calls_enqueue(env, monkeypatch):
    """start 成功：await qm.enqueue(warehouse_id, bot_id) → {ok, message, queue_id}。"""
    qm = FakeQueueManager(enqueue_result={"ok": True, "queue_id": "queue-12345678"})
    _install_fake_main(monkeypatch, qm=qm)

    r = _post_control(env.client, warehouse_id="w1", action="start", bot_id="bot-1")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["queue_id"] == "queue-12345678"
    assert "已加入扫描队列" in body["message"]
    assert qm.enqueue_calls == [("w1", "bot-1")]


def test_scan_control_start_failure_uses_error_message(env, monkeypatch):
    """enqueue 返回 ok=False → {ok:false, message: error}，仍 200。"""
    qm = FakeQueueManager(enqueue_result={"ok": False, "error": "该仓库已有扫描任务在排队/进行中"})
    _install_fake_main(monkeypatch, qm=qm)

    r = _post_control(env.client, action="start", bot_id="bot-1")
    assert r.status_code == 200
    assert r.json() == {"ok": False, "message": "该仓库已有扫描任务在排队/进行中"}


def test_scan_control_pause_resolves_active_queue(env, monkeypatch):
    """无 queue_id → 按 warehouse_id 找 status in pending/running/paused 的 created_at 最新一条。"""
    db = env.db()
    try:
        db.add_all([
            ScanQueueModel(queue_id="q-old", warehouse_id="w1", bot_id="b1",
                           status="pending", created_at=datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)),
            ScanQueueModel(queue_id="q-new", warehouse_id="w1", bot_id="b1",
                           status="paused", created_at=datetime(2026, 12, 23, 11, 0, tzinfo=timezone.utc)),
            ScanQueueModel(queue_id="q-done", warehouse_id="w1", bot_id="b1",
                           status="completed", created_at=datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)),
            ScanQueueModel(queue_id="q-other", warehouse_id="w2", bot_id="b1",
                           status="pending", created_at=datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc)),
        ])
        db.commit()
    finally:
        db.close()

    qm = FakeQueueManager(control_result={"ok": True})
    _install_fake_main(monkeypatch, qm=qm)

    r = _post_control(env.client, warehouse_id="w1", action="pause")
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "message": "扫描已暂停"}
    assert qm.control_calls == [("q-new", "pause")]


def test_scan_control_resume_with_explicit_queue_id(env, monkeypatch):
    """显式 queue_id → 直接 qm.control(queue_id, action)，不做 active 查找。"""
    qm = FakeQueueManager(control_result={"ok": True})
    _install_fake_main(monkeypatch, qm=qm)

    r = _post_control(env.client, action="resume", queue_id="q-explicit")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "message": "扫描已继续"}
    assert qm.control_calls == [("q-explicit", "resume")]


def test_scan_control_cancel_no_active_queue_message(env, monkeypatch):
    """找不到 active queue → 200，{ok:false, message:"未找到活动的扫描任务"}，不 500。"""
    qm = FakeQueueManager()
    _install_fake_main(monkeypatch, qm=qm)

    r = _post_control(env.client, warehouse_id="w1", action="cancel")
    assert r.status_code == 200
    assert r.json() == {"ok": False, "message": "未找到活动的扫描任务"}
    assert qm.control_calls == []


def test_scan_control_control_failure_uses_error_message(env, monkeypatch):
    """qm.control 返回 ok=False → message 用 result.error。"""
    qm = FakeQueueManager(control_result={"ok": False, "error": "任务不在可暂停状态"})
    _install_fake_main(monkeypatch, qm=qm)

    r = _post_control(env.client, action="pause", queue_id="q1")
    assert r.status_code == 200
    assert r.json() == {"ok": False, "message": "任务不在可暂停状态"}


def test_scan_control_manager_none_503(env, monkeypatch):
    """get_scan_queue_manager() 返回 None → 503。"""
    _install_fake_main(monkeypatch, qm=None)
    r = _post_control(env.client, action="pause", queue_id="q1")
    assert r.status_code == 503
    assert "队列" in r.json()["detail"]


def test_scan_control_exception_returns_clean_500(env, monkeypatch):
    """qm.enqueue 抛异常 → 500，detail 干净（不泄漏异常文本/栈）。"""
    qm = FakeQueueManager()
    qm.enqueue_exc = RuntimeError("SECRET-STACK-DETAIL-BOOM")
    _install_fake_main(monkeypatch, qm=qm)

    r = _post_control(env.client, action="start", bot_id="bot-1")
    assert r.status_code == 500
    assert "SECRET-STACK-DETAIL-BOOM" not in r.text
    assert r.json()["detail"] == "扫描控制失败"


def test_scan_control_control_exception_returns_clean_500(env, monkeypatch):
    """qm.control 抛异常 → 500，detail 干净。"""
    qm = FakeQueueManager()
    qm.control_exc = RuntimeError("SECRET-CONTROL-BOOM")
    _install_fake_main(monkeypatch, qm=qm)

    r = _post_control(env.client, action="pause", queue_id="q1")
    assert r.status_code == 500
    assert "SECRET-CONTROL-BOOM" not in r.text
    assert r.json()["detail"] == "扫描控制失败"


def test_scan_queue_manager_control_pause_resume_sync_scan_status(env, monkeypatch):
    """QA P1-1 回归：ScanQueueManager.control 的 pause/resume 同步 ScanStatusModel.status。"""
    import asyncio
    from vmtools_next.core import scan_queue_manager as sqm_mod

    db = env.db()
    try:
        db.add(ScanStatusModel(warehouse_fk="w1", status="scanning", progress=10.0))
        db.add(ScanQueueModel(queue_id="q1", warehouse_id="w1", bot_id="b1", status="running"))
        db.commit()
    finally:
        db.close()

    class _Scanner:
        async def pause(self):
            return None

        async def resume(self):
            return None

    mgr = sqm_mod.ScanQueueManager()
    mgr._scanners["q1"] = _Scanner()

    async def _noop():
        return None

    mgr._broadcast_queue = _noop
    mgr._schedule_once = _noop
    monkeypatch.setattr(sqm_mod, "get_session_factory", lambda: env.Session)

    async def _run():
        return await mgr.control("q1", "pause")

    assert asyncio.run(_run())["ok"] is True
    db = env.db()
    try:
        assert db.query(ScanQueueModel).filter(ScanQueueModel.queue_id == "q1").one().status == "paused"
        assert db.query(ScanStatusModel).filter(ScanStatusModel.warehouse_fk == "w1").one().status == "paused"
    finally:
        db.close()

    # resume → queue running + scan_status 回 scanning
    assert asyncio.run(mgr.control("q1", "resume"))["ok"] is True
    db = env.db()
    try:
        assert db.query(ScanQueueModel).filter(ScanQueueModel.queue_id == "q1").one().status == "running"
        assert db.query(ScanStatusModel).filter(ScanStatusModel.warehouse_fk == "w1").one().status == "scanning"
    finally:
        db.close()
