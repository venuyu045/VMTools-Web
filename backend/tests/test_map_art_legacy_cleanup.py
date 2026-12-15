"""test_map_art_legacy_cleanup.py — 2026-12-15 地图画遗留清理（可离线部分）回归测试。

本轮 4 个改动（详见 docs/dev/地图画遗留清理-2026-12-15.md）：
  1. §10.2 ``GET /tasks/{id}/blocks`` 大图分支不再一次性 ``fetchall()``：改
     ``(z, x, id)`` keyset 分页 + 跨批延续 run 合并（结果与旧 SQL 合并一致，批大小可变）。
  2. §10.3 ``get_task_progress`` 无协调器回退：改走 ``_db_placed_snapshot`` + 短 TTL
     缓存（与 ``/blocks/placed`` 共用），TTL 内重复轮询不再全表扫。
  3. 轻量迁移：``map_art_block_states`` 新增 ``(task_id, z, x)`` 复合索引
     ``idx_mapart_bs_task_zx``（模型 __table_args__ + ``_create_indexes`` 幂等补）。
  4. 流式下 2D 条带高亮为空（独立审核轻-1）：流式 ``targets=[]`` 时改用 DB 包围盒
     极值（``_band_plan_source``）建 bands。

全部纯离线：自建 SQLite 内存库（或临时文件库），不连 MC / Node 引擎。
"""
from __future__ import annotations

import asyncio
import types

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

from vmtools_next.data.db import Base
from vmtools_next.data import models  # noqa: F401  （注册所有表）
import vmtools_next.data.models.mcc_remote  # noqa: F401  （models/__init__ 未含，init_db 显式 import）
import vmtools_next.data.models.scheduled_task  # noqa: F401
from vmtools_next.data.models.build_map_art import MapArtTask, MapArtBlockState
from vmtools_next.api.routers import build_map_art as bma_router
from vmtools_next.core.dispatch_service import reset_progress_for_tests
import vmtools_next.core.map_art_printer_bridge as bridge
from vmtools_next.core.map_art_printer_bridge import MapArtSweeperCoordinator


class U:
    role = "site_admin"
    id = "u1"
    organization_id = None
    game_id = "admin"


@pytest.fixture(autouse=True)
def _reset_dispatch_state():
    reset_progress_for_tests()
    yield
    reset_progress_for_tests()


def _make_engine_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    return engine, sessionmaker(bind=engine)()


def _mk_task(db, task_id="t-legacy", total=100, placed=0, status="completed"):
    t = MapArtTask(task_id=task_id, name="legacy", projection_file_path="/x.litematic",
                   status=status, total_blocks=total, placed_blocks=placed)
    db.add(t)
    db.commit()
    return t


def _add_rows(db, task_id, rows):
    """rows: list[dict(x,y,z,expected_block,placed)]"""
    payload = [{
        "task_id": task_id,
        "x": int(r["x"]), "y": int(r.get("y", 64)), "z": int(r["z"]),
        "expected_block": r.get("expected_block", "minecraft:white_wool"),
        "actual_block": r.get("actual_block", ""),
        "placed": bool(r.get("placed", False)),
    } for r in rows]
    db.execute(MapArtBlockState.__table__.insert(), payload)
    db.commit()


def _naive_runs(rows):
    """按 (z, x, id) 顺序做与接口一致的 run 合并（测试独立实现，不调被测函数）。"""
    runs = []
    cur = None
    for r in sorted(rows, key=lambda r: (r["z"], r["x"])):
        x, z, block, placed = r["x"], r["z"], r["expected_block"], bool(r.get("placed", False))
        if cur and cur["z"] == z and cur["block"] == block \
                and cur["placed"] == placed and x == cur["x_end"] + 1:
            cur["x_end"] = x
        else:
            cur = {"z": z, "x_start": x, "x_end": x, "block": block, "placed": placed}
            runs.append(cur)
    return runs


# ─────────────────── 1) §10.2 大图 blocks 分页 run 合并 ───────────────────
def test_blocks_big_task_keyset_paging_equals_naive():
    engine, db = _make_engine_session()
    try:
        # total > 50000 才走大图分支；行数很小（24），用于离线断言
        _mk_task(db, "t-big", total=50001, placed=1)
        rows = []
        for z in range(4):
            for x in range(6):
                rows.append({
                    "x": x, "y": 64, "z": z,
                    "expected_block": ("minecraft:white_wool" if (z == 0 or x < 3) else "minecraft:black_wool"),
                    "placed": z == 2,
                })
        _add_rows(db, "t-big", rows)

        out = bma_router.get_task_blocks("t-big", db=db, user=U())
        assert out["is_runs"] is True
        assert out["total"] == len(rows)
        assert out["runs"] == _naive_runs(rows), "分页 run 合并结果必须与逐行合并完全一致"
        # 跨批延续：run 可能横跨批边界（z0 x0..x5 → 一条 run），确认没被批边界截断
        assert any(r["x_start"] == 0 and r["x_end"] == 5 for r in out["runs"])
    finally:
        db.close()
        engine.dispose()


def test_blocks_big_task_paging_small_batches_still_equal(monkeypatch):
    """批大小=2 时（多次跨批）结果不变，且 SQL 查询确实被分成多批（不再一次性 fetchall）。"""
    engine, db = _make_engine_session()
    try:
        _mk_task(db, "t-big2", total=50001, placed=0)
        rows = [{"x": x, "y": 64, "z": z,
                 "expected_block": ("minecraft:white_wool" if (x % 2 == 0) else "minecraft:black_wool"),
                 "placed": (x == 1)} for z in range(3) for x in range(6)]
        _add_rows(db, "t-big2", rows)

        stmts: list[str] = []

        def _cap(conn, cursor, statement, parameters, context, executemany):
            if "map_art_block_states" in statement and "select" in statement.lower():
                stmts.append(statement)

        event.listen(engine, "before_cursor_execute", _cap)
        monkeypatch.setattr(bma_router, "MAPART_BLOCKS_PAGE_SIZE", 2)
        out = bma_router.get_task_blocks("t-big2", db=db, user=U())
        event.remove(engine, "before_cursor_execute", _cap)

        assert out["runs"] == _naive_runs(rows)
        assert len(stmts) >= 3, f"批大小=2 → 18 行应至少 9 条分页 SELECT，实际 {len(stmts)}"
        assert all("limit" in s.lower() for s in stmts), "每条查询都应带 LIMIT 分页"
    finally:
        db.close()
        engine.dispose()


def test_iter_mapart_block_rows_orders_and_covers_all():
    """keyset 分页器：覆盖全部行、不丢不重、按 (z,x,id) 升序。"""
    engine, db = _make_engine_session()
    try:
        _mk_task(db, "t-iter", total=50001, placed=0)
        rows = [{"x": x, "y": 60 + (x % 2), "z": z, "expected_block": "minecraft:white_wool",
                 "placed": False} for z in range(3) for x in range(5)]
        _add_rows(db, "t-iter", rows)

        got = list(bma_router._iter_mapart_block_rows(db, "t-iter", batch_size=2))
        assert len(got) == len(rows), "分页不得丢行/重复"
        keys = [(int(r[2]), int(r[1]), int(r[0])) for r in got]  # (z, x, id)
        assert keys == sorted(keys), "必须按 (z,x,id) 升序返回"
        assert len({k[2] for k in keys}) == len(rows), "id 唯一覆盖全部行"
    finally:
        db.close()
        engine.dispose()


# ─────────────────── 2) §10.3 get_task_progress 无协调器回退走共享缓存 ───────────────────
def test_progress_fallback_uses_shared_db_cache(monkeypatch):
    engine, db = _make_engine_session()
    try:
        _mk_task(db, "t-pr", total=10, placed=2)
        _add_rows(db, "t-pr", [
            {"x": 1, "y": 64, "z": 1, "expected_block": "minecraft:white_wool",
             "actual_block": "minecraft:white_wool", "placed": True},
            {"x": 2, "y": 64, "z": 2, "expected_block": "minecraft:white_wool",
             "actual_block": "", "placed": True},
        ])

        calls = {"n": 0}
        orig = bma_router._db_placed_snapshot

        def _counting(db_, tid):
            calls["n"] += 1
            return orig(db_, tid)

        monkeypatch.setattr(bma_router, "_db_placed_snapshot", _counting)

        out1 = bma_router.get_task_progress("t-pr", db=db, user=U())
        assert out1["placed"] == 2 and out1["total"] == 10
        assert out1["percent"] == 20.0
        out2 = bma_router.get_task_progress("t-pr", db=db, user=U())
        assert calls["n"] == 1, "TTL 内第二次轮询必须命中共享缓存（不再全表扫）"

        # 与 /blocks/placed 共用同一缓存：TTL 内出中不重复刷新快照
        bp = bma_router.get_task_placed_blocks("t-pr", since=None, db=db, user=U())
        assert bp["placed"] == 2 and calls["n"] == 1
        # 方块名取 actual_block or expected_block（与旧实现同口径）
        by_coord = {(b["x"], b["y"], b["z"]): b["block"] for b in bp["blocks"]}
        assert by_coord[(1, 64, 1)] == "minecraft:white_wool"

        # invalidate 后重新刷新
        from vmtools_next.core.dispatch_service import invalidate_db_placed_cache
        invalidate_db_placed_cache("t-pr")
        out3 = bma_router.get_task_progress("t-pr", db=db, user=U())
        assert calls["n"] == 2
        assert out3["version"] >= out1["version"]
    finally:
        db.close()
        engine.dispose()


# ─────────────────── 3) 轻量迁移：idx_mapart_bs_task_zx 索引 ───────────────────
def _index_names(conn):
    rows = conn.execute(text("PRAGMA index_list('map_art_block_states')")).fetchall()
    return {r[1] for r in rows}


def _index_cols(conn, name):
    rows = conn.execute(text(f"PRAGMA index_info('{name}')")).fetchall()
    return [r[2] for r in rows]


def test_mapart_block_state_task_zx_index_on_create_and_migration():
    from vmtools_next.data import db as db_mod

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    try:
        with engine.connect() as conn:
            # 新库：模型 __table_args__ 的 Index 让 create_all 就带上
            assert "idx_mapart_bs_task_zx" in _index_names(conn)
            assert _index_cols(conn, "idx_mapart_bs_task_zx") == ["task_id", "z", "x"]

            # 老库（无该索引）兜底：_create_indexes 的幂等 CREATE INDEX IF NOT EXISTS 补上
            conn.execute(text("DROP INDEX idx_mapart_bs_task_zx"))
            conn.commit()
            assert "idx_mapart_bs_task_zx" not in _index_names(conn)
            db_mod._create_indexes(engine)
            assert "idx_mapart_bs_task_zx" in _index_names(conn)
            assert _index_cols(conn, "idx_mapart_bs_task_zx") == ["task_id", "z", "x"]
            # 幂等：重复调用不报错
            db_mod._create_indexes(engine)
    finally:
        engine.dispose()


# ─────────────────── 4) 流式下 2D 条带高亮（轻-1） ───────────────────
def _build_stream_env(tmp_path):
    """同 test_map_art_stream_wiring 的最小文件库：4×3 目标 + 2 个 air 行。"""
    path = tmp_path / "legacy_bands.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    db.add(MapArtTask(task_id="t-band", name="band",
                      projection_file_path="/tmp/band.litematic",
                      total_blocks=12))
    rows = []
    for dx in range(4):
        for dz in range(3):
            rows.append({"task_id": "t-band", "x": 1000 + dx, "y": 64, "z": 2000 + dz,
                         "expected_block": "minecraft:white_wool"})
    db.execute(MapArtBlockState.__table__.insert(), rows)
    db.commit()
    return engine, Session, db


def _stream_sweeper(db):
    task = types.SimpleNamespace(task_id="t-band", total_blocks=12)
    return MapArtSweeperCoordinator(
        task_id="t-band", task=task, targets=None,
        bot_id="b1", bot_name="B1", client=None,
        path_mode="strip_sweep", task_total=12, streaming=True,
        persist=False, sleep=lambda s: asyncio.sleep(0),
    )


@pytest.mark.asyncio
async def test_streaming_band_plan_source_uses_bounds(tmp_path, monkeypatch):
    engine, Session, db = _build_stream_env(tmp_path)
    try:
        monkeypatch.setattr("vmtools_next.data.db.get_session_factory", lambda: Session)
        coord = _stream_sweeper(db)

        from vmtools_next.core.map_art.region_planner import plan_bands
        # 未初始化时 _bands 为空 → 旧行为下 2D 条带高亮为空
        assert coord._bands == []

        # 流式：targets 常驻为空；_band_plan_source 用 DB 包围盒极值给出 2 个角点样本
        assert coord.targets == []
        src = coord._band_plan_source()
        assert src == [{"x": 1000, "z": 2000}, {"x": 1003, "z": 2002}]
        expected = plan_bands(
            bridge.build_targets(db, "t-band"),
            radius=coord._band_radius, step=coord._band_step, margin=coord._band_margin)
        actual = plan_bands(src, radius=coord._band_radius,
                            step=coord._band_step, margin=coord._band_margin)
        assert [(b.x0, b.x1, b.z0, b.z1, b.direction) for b in actual] == \
               [(b.x0, b.x1, b.z0, b.z1, b.direction) for b in expected]
        assert len(actual) > 0
    finally:
        db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_streaming_start_populates_bands(tmp_path, monkeypatch):
    """start() 里改为传 _band_plan_source() → 流式下 _bands 非空（2D 高亮恢复）。"""
    engine, Session, db = _build_stream_env(tmp_path)
    try:
        monkeypatch.setattr("vmtools_next.data.db.get_session_factory", lambda: Session)
        coord = _stream_sweeper(db)

        async def _noop():
            return None

        monkeypatch.setattr(coord, "_run_strip_regions", _noop)
        monkeypatch.setattr(coord, "_start_food_monitor", lambda: None)

        await coord.start()
        assert len(coord._bands) > 0, "流式 start() 后 _bands 不得为空"
        band_list = coord.bands()
        assert band_list and {"index", "x0", "x1", "z0", "z1", "direction"} <= set(band_list[0])
        if coord._run_task is not None:
            await asyncio.sleep(0)
            coord._run_task.cancel()
    finally:
        db.close()
        engine.dispose()
