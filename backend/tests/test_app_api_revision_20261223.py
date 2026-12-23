"""test_app_api_revision_20261223.py — GET /api/app/revision 契约测试（安卓 APP 第四版 v0.4.0）。

对应 22-安卓APP第四版-需求审视与实施方案-2026-12-23.md §1.3 A / §2.1：
  - 空库 200 + 字段形状（revision 16 位 hex；parts 含 home/mf_bots/mcc_instances/map_art/tasks）
  - 改数据后 revision 变化（mcc_instance、bot_status_snapshot、map_art_task、
    dispatch_task_queue、mcc_bots、ProgressTracker version）
  - 401 未登录 / 403 非管理员
  - 不泄漏敏感字段
  - 缺表兜底仍 200、耗时 <100ms 量级

复用 test_app_api.py 的 Env（内存 sqlite + FastAPI TestClient）与构造 helper。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from vmtools_next.api.deps import get_current_user
from vmtools_next.core import dispatch_service
from vmtools_next.data.db import Base
from vmtools_next.data.models.build_map_art import MapArtTask
from vmtools_next.data.models.dispatch import BotStatusSnapshot, DispatchTaskQueue
from vmtools_next.data.models.logistics import MccBotModel
from vmtools_next.data.models.mcc_remote import MccInstanceModel
from vmtools_next.data.models.warehouse import WarehouseModel

from tests.test_app_api import Env, _instance, _task

REVISION_API = "/api/app/revision"
_HEX16 = re.compile(r"^[0-9a-f]{16}$")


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
    assert resp.status_code == 200
    return resp.json()


def _expected_revision(parts: dict) -> str:
    raw = json.dumps(parts, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


# ──────────────────────────────────────────────
# 1) 空库 200 + 字段形状
# ──────────────────────────────────────────────

def test_revision_empty_db_200_shape(env):
    """空库：200，revision 是 16 位 hex，parts 四个字符串 + tasks 字典。"""
    body = _get_revision(env.client)

    assert set(body) == {"revision", "parts"}
    assert _HEX16.fullmatch(body["revision"])
    parts = body["parts"]
    assert isinstance(parts, dict)
    for key in ("home", "mf_bots", "mcc_instances", "map_art"):
        assert key in parts and isinstance(parts[key], str)
    assert isinstance(parts.get("tasks"), dict)

    # revision 必须由 parts 的规范化 JSON 算出
    assert body["revision"] == _expected_revision(parts)
    # 同一状态重复调用稳定（无随机、无时间戳混入）
    assert _get_revision(env.client) == body


def test_revision_has_no_sensitive_fields(env):
    """响应 JSON 只含版本信息：不出现 secret / token / password 等敏感内容。"""
    db = env.db()
    try:
        db.add(_instance("i1", "mf-001", bot_engine="mineflayer"))
        db.commit()
    finally:
        db.close()

    resp = env.client.get(REVISION_API)
    assert resp.status_code == 200
    text = resp.text
    assert "TOP-SECRET-DO-NOT-LEAK" not in text
    assert "mcp_auth_token" not in text
    assert "password" not in text.lower()
    # 值白名单：顶层只有 revision/parts，part 值只有聚合标量
    assert set(resp.json()) == {"revision", "parts"}


# ──────────────────────────────────────────────
# 2) 改数据 → revision 变化
# ──────────────────────────────────────────────

def test_revision_changes_when_mcc_instance_status_changes(env):
    """MccInstanceModel 改 status（ORM onupdate 会带 updated_at）→ revision 变。"""
    db = env.db()
    try:
        db.add(_instance("i1", "mf-001", bot_engine="mineflayer", status="stopped"))
        db.commit()
    finally:
        db.close()
    before = _get_revision(env.client)["revision"]

    db = env.db()
    try:
        row = db.query(MccInstanceModel).filter(MccInstanceModel.instance_id == "i1").one()
        row.status = "running"
        db.commit()
    finally:
        db.close()

    after = _get_revision(env.client)["revision"]
    assert after != before


def test_revision_changes_when_mcc_instance_updated_at_changes(env):
    """显式改 MccInstanceModel.updated_at → revision 变。"""
    db = env.db()
    try:
        db.add(_instance("i1", "mf-001", bot_engine="mineflayer"))
        db.commit()
    finally:
        db.close()
    before = _get_revision(env.client)["revision"]

    db = env.db()
    try:
        row = db.query(MccInstanceModel).filter(MccInstanceModel.instance_id == "i1").one()
        row.updated_at = datetime(2026, 12, 23, 16, 0, tzinfo=timezone.utc)
        db.commit()
    finally:
        db.close()

    assert _get_revision(env.client)["revision"] != before


def test_revision_changes_when_bot_status_snapshot_changes(env):
    """bot_status_snapshot 更新 → revision 变（快照 updated_at）。"""
    db = env.db()
    try:
        db.add(BotStatusSnapshot(bot_id="b1", online=False,
                                 updated_at=datetime(2026, 12, 23, 15, 0, tzinfo=timezone.utc)))
        db.commit()
    finally:
        db.close()
    before = _get_revision(env.client)["revision"]

    db = env.db()
    try:
        row = db.query(BotStatusSnapshot).filter(BotStatusSnapshot.bot_id == "b1").one()
        row.online = True
        db.commit()
    finally:
        db.close()

    assert _get_revision(env.client)["revision"] != before


def test_revision_changes_when_map_art_task_changes(env):
    """map_art_task 更新 → revision 变。"""
    db = env.db()
    try:
        db.add(_task("rt1", updated_at=datetime(2026, 12, 23, 15, 0, tzinfo=timezone.utc)))
        db.commit()
    finally:
        db.close()
    before = _get_revision(env.client)["revision"]

    db = env.db()
    try:
        row = db.query(MapArtTask).filter(MapArtTask.task_id == "rt1").one()
        row.status = "paused"
        db.commit()
    finally:
        db.close()

    assert _get_revision(env.client)["revision"] != before


def test_revision_changes_when_dispatch_queue_queued_count_changes(env):
    """dispatch_task_queue 的 queued 数量变 → revision 变。"""
    db = env.db()
    try:
        db.add(DispatchTaskQueue(bot_id="b1", task_type="map_art", task_id="rt1",
                                 status="queued"))
        db.commit()
    finally:
        db.close()
    before = _get_revision(env.client)["revision"]

    db = env.db()
    try:
        row = db.query(DispatchTaskQueue).one()
        row.status = "done"
        db.commit()
    finally:
        db.close()

    assert _get_revision(env.client)["revision"] != before


def test_revision_changes_when_mcc_bots_count_changes(env):
    """mcc_bots count 变 → revision 变。"""
    before = _get_revision(env.client)["revision"]
    db = env.db()
    try:
        db.add(MccBotModel(bot_id="mb1", name="mb1"))
        db.commit()
    finally:
        db.close()
    assert _get_revision(env.client)["revision"] != before


def test_revision_changes_when_warehouse_changes(env):
    """home 的仓库统计（warehouses / total_items）变 → revision 变。"""
    before = _get_revision(env.client)["revision"]
    db = env.db()
    try:
        db.add(WarehouseModel(warehouse_id="w1", name="w1", total_items=100))
        db.commit()
    finally:
        db.close()
    assert _get_revision(env.client)["revision"] != before


def test_revision_changes_when_progress_tracker_version_changes(env):
    """dispatch_service._TRACKERS 的 ProgressTracker version 变 → tasks dict 与 revision 变。"""
    before = _get_revision(env.client)
    assert before["parts"]["tasks"] == {}

    tracker = dispatch_service.get_progress_tracker("t-rev")
    tracker.version = 1
    after = _get_revision(env.client)
    assert after["parts"]["tasks"] == {"t-rev": 1}
    assert after["revision"] != before["revision"]

    tracker.version = 2
    third = _get_revision(env.client)
    assert third["parts"]["tasks"] == {"t-rev": 2}
    assert third["revision"] != after["revision"]


# ──────────────────────────────────────────────
# 3) 401 未登录 / 403 非管理员
# ──────────────────────────────────────────────

def test_revision_requires_auth_401():
    """未带 token → 401（Depends(require_admin) 同其它 /api/app 端点）。"""
    e = Env(admin=False)
    try:
        assert e.client.get(REVISION_API).status_code == 401
    finally:
        e.engine.dispose()


def test_revision_forbidden_for_non_admin_403():
    """普通用户（role=user）→ 403。"""
    e = Env(admin=False)
    try:
        e.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id="u2", username="user", role="user"
        )
        assert e.client.get(REVISION_API).status_code == 403
    finally:
        e.engine.dispose()


# ──────────────────────────────────────────────
# 4) 兜底：缺表 / 异常仍 200；速度
# ──────────────────────────────────────────────

def test_revision_missing_tables_still_200(env):
    """所有表都不存在 → 仍 200，revision 仍是合法 16 位 hex，不 500。"""
    Base.metadata.drop_all(bind=env.engine)
    body = _get_revision(env.client)
    assert _HEX16.fullmatch(body["revision"])
    assert isinstance(body["parts"], dict)
    assert body["revision"] == _expected_revision(body["parts"])


def test_revision_fast_under_100ms(env):
    """空库 + 少量数据下重复调用，响应应远小于 100ms（先预热再量 3 次取最小）。"""
    db = env.db()
    try:
        db.add(_instance("i1", "mf-001", bot_engine="mineflayer"))
        db.add(_task("rt1"))
        db.commit()
    finally:
        db.close()

    env.client.get(REVISION_API)  # 预热（TestClient 首次请求有启动开销）
    times = []
    for _ in range(3):
        t0 = time.perf_counter()
        resp = env.client.get(REVISION_API)
        times.append(time.perf_counter() - t0)
        assert resp.status_code == 200
    assert min(times) < 0.1
