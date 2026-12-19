"""api/routers/dispatch.py 与 build_map_art 增量/校验端点 单测。

直接调用路由函数（传 db / user），覆盖：
  - 服务器维护状态 GET/PUT config/POST probe（probe 用 monkeypatch）
  - Bot 状态快照列表 / AFK / 单 bot 状态 / 内部写入
  - 自定义队列 add/update/delete
  - GET supply-config 的 colors/item_commands + POST validate
  - GET tasks/{id}/progress 与 blocks/placed?since 增量
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.data.db import Base
from vmtools_next.data import models  # noqa: F401
from vmtools_next.data.models.build_map_art import (
    MapArtTask, MapArtMaterial, MapArtBlockState,
)
from vmtools_next.core import bot_status_store
from vmtools_next.core.maintenance_state import reset_maintenance_state_for_tests
from vmtools_next.core.dispatch_service import reset_progress_for_tests

from vmtools_next.api.routers import dispatch as dispatch_router
from vmtools_next.api.routers import build_map_art as bma_router


class U:
    role = "site_admin"
    id = "u1"
    organization_id = None
    game_id = "admin"


def make_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


@pytest.fixture(autouse=True)
def _reset():
    reset_maintenance_state_for_tests()
    reset_progress_for_tests()
    yield
    reset_maintenance_state_for_tests()
    reset_progress_for_tests()


def mk_map_task(db, task_id="task-1", status="draft", supply_config=None,
                placed=0, total=100):
    t = MapArtTask(task_id=task_id, name="地图画A", projection_file_path="/x.litematic",
                   status=status, total_blocks=total, placed_blocks=placed,
                   supply_config=supply_config or "")
    db.add(t)
    db.commit()
    return t


# ─────────────── dispatch server ───────────────

def test_dispatch_server_get_and_config():
    db = make_session()
    try:
        st = dispatch_router.get_server(db=db, user=U())
        assert st["state"] == "RUNNING"
        st2 = dispatch_router.put_server_config(
            dispatch_router.ServerConfigBody(failure_threshold=4, probe_interval_s=60,
                                             probe_bot_id="pb"), db=db, user=U())
        assert st2["failure_threshold"] == 4
        assert st2["probe_interval_s"] == 60
        assert st2["probe_bot_id"] == "pb"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_dispatch_probe_endpoint(monkeypatch):
    db = make_session()
    try:
        from vmtools_next.core.maintenance_state import get_maintenance_state

        m = get_maintenance_state()

        async def _fake_probe(db=None, manual=False, **kw):
            return m.get_status(db)

        monkeypatch.setattr(m, "probe", _fake_probe)
        out = await dispatch_router.probe_server(db=db, user=U())
        assert out["state"] == "RUNNING"
    finally:
        db.close()


# ─────────────── bots / afk / status ───────────────

def test_dispatch_bots_and_afk_and_status():
    db = make_session()
    try:
        bot_status_store.record_status("bot-1", {
            "connected": True, "health": 15, "food": 10,
            "position": {"x": 1, "y": 2, "z": 3}, "dimension": "overworld",
            "region_label": "build", "action": "building",
            "inventory": [{"item": "minecraft:stone", "count": 5}],
        }, db=db)

        bots = dispatch_router.list_dispatch_bots(db=db, user=U())
        ids = {b["bot_id"] for b in bots}
        assert "bot-1" in ids
        b1 = next(b for b in bots if b["bot_id"] == "bot-1")
        assert b1["status"]["region_label"] == "build"
        assert b1["status"]["inventory"] == [{"item": "minecraft:stone", "count": 5}]

        afk = dispatch_router.put_bot_afk(
            "bot-1", dispatch_router.AfkBody(enabled=True, strategy="idle", interval_s=20),
            db=db, user=U())
        assert afk["ok"] is True and afk["afk"]["enabled"] is True

        snap = dispatch_router.get_bot_status("bot-1", db=db, user=U())
        assert snap["online"] is True and snap["health"] == 15

        # 未知 bot → 离线空态（不 404）
        empty = dispatch_router.get_bot_status("ghost", db=db, user=U())
        assert empty["online"] is False
    finally:
        db.close()


@pytest.mark.asyncio
async def test_post_bot_status_internal_write():
    db = make_session()
    try:
        payload = await dispatch_router.post_bot_status(
            "bot-2", dispatch_router.BotStatusBody(
                connected=True, health=20, food=18,
                position={"x": 5, "y": 64, "z": 5},
                region_label="supply", action="restocking",
                inventory=[{"item": "minecraft:white_wool", "count": 64}],
            ), db=db, user=U())
        assert payload["bot_id"] == "bot-2"
        assert payload["region_label"] == "supply"
        assert payload["inventory"][0]["count"] == 64
    finally:
        db.close()


# ─────────────── queue ───────────────

@pytest.mark.asyncio
async def test_queue_crud():
    db = make_session()
    try:
        mk_map_task(db, "task-q", status="draft")
        item = await dispatch_router.add_queue(
            dispatch_router.QueueCreate(bot_id="bot-1", task_type="map_art",
                                        task_id="task-q", priority=5),
            db=db, user=U())
        assert item["id"] and item["status"] == "queued"
        assert item["name"] == "地图画A"

        ok = await dispatch_router.update_queue(
            item["id"], dispatch_router.QueueUpdate(priority=9, seq=2), db=db, user=U())
        assert ok["ok"] is True

        deleted = await dispatch_router.delete_queue(item["id"], db=db, user=U())
        assert deleted["deleted"] == item["id"]
    finally:
        db.close()


# ─────────────── supply config validate / colors ───────────────

def test_supply_validate():
    db = make_session()
    try:
        mk_map_task(db, "task-s", status="draft")
        res = bma_router.validate_supply_config(
            "task-s",
            bma_router.SupplyValidateRequest(item_commands={
                "white": "/ehomes c_white",
                "red": "ehomes bad",          # 不以 / 开头
                "blue": "",                   # 空
                "green": "/ehomes g\nsecond",  # 含换行
            }),
            db=db, user=U())
        assert res["ok"] is False
        colors = {e["color"] for e in res["errors"]}
        assert {"red", "blue", "green"} <= colors
        assert res["normalized"] == {"white": "/ehomes c_white"}
    finally:
        db.close()


def test_supply_get_colors_and_item_commands():
    db = make_session()
    try:
        cfg = json.dumps({
            "go": "/ehomes mdssj", "save": "/esethomes dth", "return": "/ehomes dth",
            "item_commands": {"white": "/ehomes c_white"}, "use_item_commands": True,
            "item_homes": {"minecraft:white_wool": "c_white"},
        })
        mk_map_task(db, "task-c", status="draft", supply_config=cfg)
        db.add(MapArtMaterial(task_id="task-c", item_id="minecraft:white_wool",
                              display_name="白色羊毛", required_count=64))
        db.commit()

        out = bma_router.get_supply_config("task-c", db=db, user=U())
        assert out["item_commands"] == {"white": "/ehomes c_white"}
        assert out["use_item_commands"] is True
        assert out["colors"], "应返回 colors[]"
        white = next(c for c in out["colors"] if c["color"] == "white")
        assert white["material_item"] == "minecraft:white_wool"
        assert white["command"] == "/ehomes c_white"
        assert white["home"] == "c_white"
    finally:
        db.close()


# ─────────────── progress / blocks placed 增量 ───────────────

def _add_placed_rows(db, task_id, coords):
    for (x, y, z) in coords:
        db.add(MapArtBlockState(task_id=task_id, x=x, y=y, z=z,
                                expected_block="minecraft:white_wool", placed=True))
    db.commit()


def test_blocks_placed_incremental():
    db = make_session()
    try:
        mk_map_task(db, "task-p", status="completed", placed=2, total=10)
        _add_placed_rows(db, "task-p", [(1, 64, 1), (2, 64, 2)])

        # 不传 since → 全量
        full = bma_router.get_task_placed_blocks("task-p", since=None, db=db, user=U())
        assert full["reset"] is True
        assert full["placed"] == 2
        assert len(full["blocks"]) == 2
        v = full["version"]

        # since=当前 version → 无增量
        delta0 = bma_router.get_task_placed_blocks("task-p", since=v, db=db, user=U())
        assert delta0["reset"] is False
        assert delta0["blocks"] == []

        # 再放 1 块 → 增量只回 1 块（清缓存模拟 TTL 过期；TTL 内为性能缓存的预期陈旧）
        _add_placed_rows(db, "task-p", [(3, 64, 3)])
        from vmtools_next.core.dispatch_service import invalidate_db_placed_cache
        invalidate_db_placed_cache("task-p")
        delta1 = bma_router.get_task_placed_blocks("task-p", since=v, db=db, user=U())
        assert delta1["reset"] is False
        assert len(delta1["blocks"]) == 1
        assert delta1["blocks"][0]["x"] == 3
        assert delta1["version"] > v
    finally:
        db.close()


def test_progress_endpoint_db_fallback():
    db = make_session()
    try:
        mk_map_task(db, "task-pr", status="completed", placed=3, total=50)
        _add_placed_rows(db, "task-pr", [(1, 64, 1), (2, 64, 2), (3, 64, 3)])
        out = bma_router.get_task_progress("task-pr", db=db, user=U())
        assert out["task_id"] == "task-pr"
        assert out["placed"] == 3
        assert out["total"] == 50
        assert out["percent"] == 6.0
        assert isinstance(out["version"], int)
        assert "bots" in out and "bands" in out
    finally:
        db.close()


# ─────────────── run#2：DB 回退已放置缓存 ───────────────

def test_db_placed_cache_hit_and_ttl():
    from vmtools_next.core import dispatch_service as ds

    ds.invalidate_db_placed_cache()
    calls = {"n": 0}

    def _refresh():
        calls["n"] += 1
        return {(1, 64, 1), (2, 64, 2)}, {(1, 64, 1): "minecraft:white_wool",
                                          (2, 64, 2): "minecraft:white_wool"}

    c1, bm1 = ds.get_db_placed_cache("task-cache", _refresh, ttl=60)
    assert calls["n"] == 1
    c2, bm2 = ds.get_db_placed_cache("task-cache", _refresh, ttl=60)
    assert calls["n"] == 1, "TTL 内应命中缓存，不重复刷新"
    assert c1 == c2

    ds.invalidate_db_placed_cache("task-cache")
    ds.get_db_placed_cache("task-cache", _refresh, ttl=60)
    assert calls["n"] == 2, "invalidate 后应重新刷新"

    # ttl=0 → 每次都刷新
    ds.get_db_placed_cache("task-cache", _refresh, ttl=0)
    before = calls["n"]
    ds.get_db_placed_cache("task-cache", _refresh, ttl=0)
    assert calls["n"] == before + 1


def test_db_placed_cache_single_flight():
    """2026-12-19 504 事故回归：并发 cache miss 只能有一次 refresh。"""
    import threading
    import time

    from vmtools_next.core import dispatch_service as ds

    ds.invalidate_db_placed_cache("task-sf")
    started = threading.Event()
    release = threading.Event()
    calls = {"n": 0}

    def _refresh():
        calls["n"] += 1
        started.set()
        release.wait(5)
        return {(1, 64, 1)}, {(1, 64, 1): "minecraft:stone"}

    results = {}

    def _call(key):
        results[key] = ds.get_db_placed_cache("task-sf", _refresh, ttl=60)

    t1 = threading.Thread(target=_call, args=("a",))
    t1.start()
    assert started.wait(2), "首个调用应进入 refresh"
    t2 = threading.Thread(target=_call, args=("b",))
    t2.start()
    time.sleep(0.1)
    assert calls["n"] == 1, "并发调用只能有 1 次 refresh（single-flight）"
    release.set()
    t1.join(5)
    t2.join(5)
    assert calls["n"] == 1
    assert results["a"][0] == results["b"][0] == {(1, 64, 1)}
    ds.invalidate_db_placed_cache("task-sf")


def test_db_placed_cache_timestamp_after_refresh():
    """刷新耗时长于 TTL 时，回来后的缓存应仍命中（时间戳取 refresh 完成后）。"""
    import time

    from vmtools_next.core import dispatch_service as ds

    ds.invalidate_db_placed_cache("task-ts")
    calls = {"n": 0}

    def _refresh():
        calls["n"] += 1
        time.sleep(0.15)
        return {(1, 64, 1)}, {(1, 64, 1): "minecraft:stone"}

    ds.get_db_placed_cache("task-ts", _refresh, ttl=0.1)
    ds.get_db_placed_cache("task-ts", _refresh, ttl=0.1)
    assert calls["n"] == 1, "时间戳应在 refresh 完成后取，不能在 refresh 前"
    ds.invalidate_db_placed_cache("task-ts")


def test_progress_rolls_back_before_db_placed_cache(monkeypatch):
    """2026-12-19 504 复核补丁：等 single-flight 之前应已 rollback 还回 DB 连接。"""
    from vmtools_next.core import dispatch_service as ds

    db = make_session()
    try:
        mk_map_task(db, "task-rb", status="completed", placed=1, total=10)
        _add_placed_rows(db, "task-rb", [(1, 64, 1)])
        seen = {}
        orig = ds.get_db_placed_cache

        def _spy(task_id, refresh_fn, ttl=2.5):
            seen["in_tx"] = db.in_transaction()
            return orig(task_id, refresh_fn, ttl)

        monkeypatch.setattr(ds, "get_db_placed_cache", _spy)
        bma_router.get_task_progress("task-rb", db=db, user=U())
        assert seen.get("in_tx") is False, "调用 get_db_placed_cache 前应已 rollback（连接还池）"
    finally:
        db.close()


def test_blocks_placed_rolls_back_before_db_placed_cache(monkeypatch):
    """2026-12-19 504 复核补丁：/blocks/placed 同一路径也要先 rollback 再等。"""
    from vmtools_next.core import dispatch_service as ds

    db = make_session()
    try:
        mk_map_task(db, "task-rb2", status="completed", placed=1, total=10)
        _add_placed_rows(db, "task-rb2", [(1, 64, 1)])
        seen = {}
        orig = ds.get_db_placed_cache

        def _spy(task_id, refresh_fn, ttl=2.5):
            seen["in_tx"] = db.in_transaction()
            return orig(task_id, refresh_fn, ttl)

        monkeypatch.setattr(ds, "get_db_placed_cache", _spy)
        bma_router.get_task_placed_blocks("task-rb2", since=None, db=db, user=U())
        assert seen.get("in_tx") is False, "调用 get_db_placed_cache 前应已 rollback（连接还池）"
    finally:
        db.close()


# ─────────────── run#3：overview 在线口径统一 ───────────────

def test_overview_stats_online_from_snapshot(monkeypatch):
    from vmtools_next.api.routers import tasks as tasks_router
    from vmtools_next.data.models.logistics import MccBotModel

    db = make_session()
    try:
        # DB 状态仍是 offline（陈旧），但快照在线
        db.add(MccBotModel(bot_id="bot-on", name="在线bot", status="offline"))
        db.commit()
        bot_status_store.record_status("bot-on", {"connected": True, "health": 20}, db=db)

        monkeypatch.setattr(tasks_router, "_resolve_engines_bulk",
                            lambda _db, ids: {b: "mineflayer" for b in ids})
        out = tasks_router.tasks_overview(db=db, user=U())
        assert out["stats"]["bot_total"] == 1
        assert out["stats"]["bot_online"] == 1, "应以快照 online 为准，而非 DB status=offline"
        assert out["stats"]["bot_idle"] == 1
        # bot_list 内 online 字段与快照一致
        assert out["bots"][0]["online"] is True
    finally:
        db.close()
