"""test_map_art_stream_wiring.py — 地图画「流式 targets」改造的**装配级**测试（纯离线）。

覆盖目标（对应任务书 §一.D / 方案 §四、§十）：
  1. 流式模式下构造 ``MapArtSweeperCoordinator(targets=None, task_total=<count_targets>,
     streaming=True, ...)`` 能正常初始化：``self.targets == []``、流式索引为空、
     ``_task_total == count_targets``；构建 strip 区后区数 == ``plan_regions_from_db`` 区数。
  2. ``_ensure_region_loaded(reg)`` 后 ``reg.targets`` 非空且与 ``iter_region_targets`` 一致；
     ``_release_region(reg)`` 后清空。
  3. 流式下 ``_finalize`` 的「部分放置回写」走**批量 UPDATE**（§10.1）：数据库仅对应已放置 key
     被置 placed/verified=True，其余保持 False，且**不触发全表 ``.all()`` 读取**。
  4. ``should_stream`` auto/on/off 与阈值联动下，``start_map_art_task`` 走对应分支
     （流式不再调用 ``build_targets``，改 ``count_targets`` 求 total）。
  5. 非流式（streaming=False，targets 传入）行为不回归：``self.targets`` 与 ``_regions`` 正常。

全部使用自建文件型 SQLite，不连真实 MC / Node 引擎；合理 mock 掉插件管理器与协调器启动。
"""
from __future__ import annotations

import asyncio
import sys
import types

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Query, sessionmaker

from vmtools_next.data.db import Base
import vmtools_next.data.models.build_map_art as _m  # noqa: F401  (注册所有表)
import vmtools_next.core.map_art.stream_targets as st
import vmtools_next.core.map_art_printer_bridge as bridge
from vmtools_next.core.map_art_printer_bridge import (
    MapArtSweeperCoordinator,
    MapArtMultiStripCoordinator,
)

TASK = "wire"
Y = 64
OX, OZ = 1000, 2000
GRID_X, GRID_Z = 4, 3            # 4×3=12 个非空目标，region_size=16 → 1 个小区
TOTAL_TARGETS = GRID_X * GRID_Z  # 12


# ───────────────────────────── 夹具 / 工具 ─────────────────────────────
def _target_key(t: dict):
    return (
        t["x"], t["y"], t["z"], t["block"], t["item"],
        tuple(sorted((t.get("state") or {}).items())),
    )


def _multiset(targets):
    from collections import Counter
    return Counter(_target_key(t) for t in targets)


def _build_db(path):
    """建一个文件型 sqlite（跨线程/跨会话共享），插入任务行与 12 个非空目标 + 2 个 air 行。"""
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    db.add(_m.MapArtTask(
        task_id=TASK, name="wire", projection_file_path="/tmp/wire.litematic",
        total_blocks=TOTAL_TARGETS,
    ))
    rows = []
    for dx in range(GRID_X):
        for dz in range(GRID_Z):
            block = ("minecraft:white_wool" if (dx + dz) % 2 == 0 else "minecraft:black_wool")
            rows.append({"task_id": TASK, "x": OX + dx, "y": Y, "z": OZ + dz,
                         "expected_block": block})
    # air 行（应被 build_targets / stream 过滤，不计入目标，但计入行数）
    rows.append({"task_id": TASK, "x": OX, "y": Y, "z": OZ, "expected_block": "minecraft:air"})
    rows.append({"task_id": TASK, "x": OX + 1, "y": Y, "z": OZ + 1, "expected_block": "minecraft:cave_air"})
    db.execute(_m.MapArtBlockState.__table__.insert(), rows)
    db.commit()
    return engine, Session, db


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """函数级夹具：独立文件库 + 把全局 ``get_session_factory`` 指向本测试库。

    协调器内部（``bounds`` / ``plan_regions_from_db`` / ``RegionTargetLoader``）都通过
    ``vmtools_next.data.db.get_session_factory()`` 取会话，故此处统一替换即可全程命中测试库。
    """
    engine, Session, db = _build_db(tmp_path / "wire.db")
    monkeypatch.setattr("vmtools_next.data.db.get_session_factory", lambda: Session)
    yield {"db": db, "Session": Session, "engine": engine, "task_id": TASK}
    db.close()
    engine.dispose()


def _sweeper(env, *, streaming, targets=None, path_mode="strip_sweep", task_total=None):
    """构造一个单 bot 打印机协调器（client=None：仅 init/计划/终态离线路径用到）。"""
    task = types.SimpleNamespace(task_id=env["task_id"], total_blocks=TOTAL_TARGETS)
    return MapArtSweeperCoordinator(
        task_id=env["task_id"], task=task, targets=targets,
        bot_id="b1", bot_name="B1", client=None,
        path_mode=path_mode, task_total=task_total, streaming=streaming,
        persist=True, sleep=lambda s: asyncio.sleep(0),
    )


# ─────────────────── 1) 流式 init + 分区计划 ───────────────────
def test_streaming_sweeper_init_and_regions(env):
    count = st.count_targets(env["db"], env["task_id"])
    assert count == TOTAL_TARGETS, f"count_targets 应=12，实际 {count}"

    coord = _sweeper(env, streaming=True, task_total=count)
    # 流式 init：不常驻全量 targets、索引退化为空、total 取传入真实计数
    assert coord.targets == [], "流式下 self.targets 必须为空（不常驻）"
    assert coord._streaming is True
    assert coord._task_total == count, f"_task_total 应={count}"
    assert coord._target_keys == set(), "流式下不应构建全量 _target_keys"
    assert coord._target_block_by_key == {}, "流式下不应构建全量 _target_block_by_key"

    # 构建 strip 区（生产上在 start() 用 to_thread 调用）：区数应 == plan_regions_from_db
    coord._build_strip_regions()
    expected = st.plan_regions_from_db(
        env["db"], env["task_id"], region_size=coord._strip_region_size,
        slot_budget=coord._region_slot_budget)
    assert len(coord._regions) == len(expected) >= 1
    assert all(r.targets == [] for r in coord._regions), "流式分区计划的每区 targets 初始必须为空"


# ─────────────────── 2) 懒加载 + 释放 ───────────────────
@pytest.mark.asyncio
async def test_streaming_ensure_and_release_region(env):
    coord = _sweeper(env, streaming=True, task_total=st.count_targets(env["db"], env["task_id"]))
    coord._build_strip_regions()
    assert coord._regions
    reg = coord._regions[0]
    assert reg.targets == []

    await coord._ensure_region_loaded(reg)
    assert reg.targets, "懒加载后本区 targets 应非空"
    direct = st.iter_region_targets(env["db"], env["task_id"], reg)
    assert _multiset(reg.targets) == _multiset(direct), "懒加载结果须与 iter_region_targets 一致"

    coord._release_region(reg)
    assert reg.targets == [], "释放后本区 targets 必须清空"


# ─────────────────── 3) §10.1 流式终态「部分放置回写」批量 UPDATE ───────────────────
@pytest.mark.asyncio
async def test_streaming_finalize_partial_batch_update(env, monkeypatch):
    db = env["db"]
    total = st.count_targets(db, TASK)
    # 取 3 个真实坐标作为「已放置 key」
    done_rows = (
        db.query(_m.MapArtBlockState.x, _m.MapArtBlockState.y, _m.MapArtBlockState.z)
        .filter(_m.MapArtBlockState.task_id == TASK)
        .order_by(_m.MapArtBlockState.id)
        .limit(3).all()
    )
    done_keys = {(int(x), int(y), int(z)) for (x, y, z) in done_rows}
    assert len(done_keys) == 3

    coord = _sweeper(env, streaming=True, task_total=total, path_mode="region")
    coord._done_cache = set(done_keys)
    coord._placed_coords = coord._done_cache

    # 计数对 MapArtBlockState 的「全表实体 .all() 读取」次数（应为 0）
    counter = {"full_reads": 0}
    orig_all = Query.all

    def _counting_all(self):
        try:
            for desc in self.column_descriptions:
                ent = desc.get("entity")
                if getattr(ent, "__name__", "") == "MapArtBlockState":
                    counter["full_reads"] += 1
                    break
        except Exception:
            pass
        return orig_all(self)

    monkeypatch.setattr(Query, "all", _counting_all)

    await coord._finalize(final_status="failed", reason="测试：部分放置回写")

    # 断言：终态写入未触发任何全表 .all() 读取（走批量 UPDATE）
    assert counter["full_reads"] == 0, (
        f"§10.1 要求消除全表 .all()，实际发生 {counter['full_reads']} 次全表读取")

    # 关闭计数补丁再用新会话核对数据库真实落库结果
    monkeypatch.setattr(Query, "all", orig_all)
    db2 = env["Session"]()
    try:
        rows = (
            db2.query(_m.MapArtBlockState.x, _m.MapArtBlockState.y, _m.MapArtBlockState.z,
                      _m.MapArtBlockState.placed, _m.MapArtBlockState.verified)
            .filter(_m.MapArtBlockState.task_id == TASK)
            .all()
        )
    finally:
        db2.close()
    placed_true = {(int(x), int(y), int(z)) for (x, y, z, p, v) in rows if p}
    verified_true = {(int(x), int(y), int(z)) for (x, y, z, p, v) in rows if v}
    assert placed_true == done_keys, f"仅已放置 key 应置 placed=True，实际 {placed_true}"
    assert verified_true == done_keys, f"仅已放置 key 应置 verified=True，实际 {verified_true}"
    # 其余行必须保持未放置（证明没有全表 bulk 置位）
    not_placed = {(int(x), int(y), int(z)) for (x, y, z, p, v) in rows if not p}
    assert len(not_placed) == total - 3


# ─────────────────── 4) start_map_art_task 分支判定（should_stream 联动） ───────────────────
def _install_fake_main(monkeypatch, plugin):
    """注入假的 ``vmtools_next.main``（避免真实 app 需要生产配置），返回指定 printer 插件。"""
    mod = types.ModuleType("vmtools_next.main")
    pm = types.SimpleNamespace(plugins={"printer": plugin})
    mod.get_plugin_manager = lambda: pm
    monkeypatch.setitem(sys.modules, "vmtools_next.main", mod)


class _FakePlugin:
    def __init__(self):
        self.started = []

    async def start_from_targets(self, **kw):
        self.started.append(kw)
        return {"success": True}

    def bind_task(self, *a, **k):
        pass

    def unbind_task(self, *a, **k):
        pass


class _FakeClient:
    async def printer_status(self, *a, **k):
        return {"success": True, "status": {}}


def _capture_coordinator(monkeypatch):
    """把两个协调器替换为记录 init kwargs 的桩（不真正启动后台任务）。"""
    captured = {}

    class _StubCoord:
        def __init__(self, **kw):
            captured.clear()
            captured.update(kw)
            self._regions = []

        async def start(self, bot_mcps=None):
            return None

    monkeypatch.setattr(bridge, "MapArtSweeperCoordinator", _StubCoord)
    monkeypatch.setattr(bridge, "MapArtMultiStripCoordinator", _StubCoord)

    import vmtools_next.core.map_art.registry as _reg
    monkeypatch.setattr(_reg, "register_coordinator", lambda *a, **k: None)

    from vmtools_next.core.map_art.settings import MapArtSettings
    from vmtools_next.core.map_art.store import MapArtStore
    monkeypatch.setattr(MapArtSettings, "load", classmethod(lambda cls: None))
    monkeypatch.setattr(MapArtStore, "load_task_config", lambda self: {})
    return captured


async def _run_start(env, monkeypatch, *, mode, threshold):
    plugin = _FakePlugin()
    _install_fake_main(monkeypatch, plugin)
    captured = _capture_coordinator(monkeypatch)
    monkeypatch.setenv("VMT_MAPART_PATH_MODE", "strip_sweep")
    monkeypatch.setenv("VMT_MAPART_STRIP_WORKERS", "1")   # 强制单 bot 路径
    monkeypatch.setenv(st.STREAM_MODE_ENV, mode)
    monkeypatch.setenv(st.STREAM_THRESHOLD_ENV, str(threshold))
    ok, msg = await bridge.start_map_art_task(
        env["task_id"], env["db"], {"b1": ("B1", _FakeClient())})
    return ok, msg, captured, plugin


@pytest.mark.asyncio
async def test_start_stream_branch_uses_count_targets(env, monkeypatch):
    # on：强制流式 —— 不再调用 build_targets，改 count_targets 求 total
    def _boom(*a, **k):
        raise AssertionError("流式分支不应调用 build_targets")

    monkeypatch.setattr(bridge, "build_targets", _boom)
    ok, msg, captured, plugin = await _run_start(env, monkeypatch, mode="on", threshold=20000)
    assert ok, msg
    assert captured.get("streaming") is True, "on 模式应走流式分支"
    assert captured.get("task_total") == TOTAL_TARGETS, f"task_total 应为 count_targets={TOTAL_TARGETS}"
    assert captured.get("targets") is None, "流式下传给协调器的 targets 必须为 None"
    # strip 模式下不应向引擎整幅下发单作业
    assert plugin.started == [], "strip_sweep 分支不应调用 start_from_targets"


@pytest.mark.asyncio
async def test_start_off_branch_uses_build_targets(env, monkeypatch):
    # off：强制旧全量 —— build_targets 被调用，streaming=False，total=len(targets)
    calls = {"n": 0}
    orig_build = bridge.build_targets

    def _counting_build(db, task_id):
        calls["n"] += 1
        return orig_build(db, task_id)

    monkeypatch.setattr(bridge, "build_targets", _counting_build)
    ok, msg, captured, plugin = await _run_start(env, monkeypatch, mode="off", threshold=20000)
    assert ok, msg
    assert calls["n"] == 1, "off 模式应调用一次 build_targets"
    assert captured.get("streaming") is False, "off 模式应走旧全量路径"
    assert captured.get("task_total") == TOTAL_TARGETS
    assert isinstance(captured.get("targets"), list) and len(captured["targets"]) == TOTAL_TARGETS


@pytest.mark.asyncio
async def test_start_auto_threshold_switches(env, monkeypatch):
    # auto + 阈值低于行数 → 流式
    ok, msg, captured, _ = await _run_start(env, monkeypatch, mode="auto", threshold=5)
    assert ok and captured.get("streaming") is True
    # auto + 阈值高于行数（行数=14 含 air） → 旧全量
    env2 = env
    ok2, msg2, captured2, _ = await _run_start(env2, monkeypatch, mode="auto", threshold=100000)
    assert ok2 and captured2.get("streaming") is False


def test_should_stream_modes_and_threshold(env):
    db, task = env["db"], env["task_id"]

    def _set(monkeypatch, mode, thr):
        monkeypatch.setenv(st.STREAM_MODE_ENV, mode)
        monkeypatch.setenv(st.STREAM_THRESHOLD_ENV, str(thr))

    mp = pytest.MonkeyPatch()
    try:
        _set(mp, "off", 0)
        assert st.should_stream(db, task) is False
        _set(mp, "on", 10 ** 9)
        assert st.should_stream(db, task) is True
        _set(mp, "auto", 5)          # 阈值 5，行数 14 > 5 → True
        assert st.should_stream(db, task) is True
        _set(mp, "auto", 10 ** 9)    # 阈值极大 → False
        assert st.should_stream(db, task) is False
    finally:
        mp.undo()


@pytest.mark.asyncio
async def test_nonstrip_big_task_warns(env, monkeypatch, caplog):
    """中-1 锁定：非 strip 大任务（行数超阈值）必须真正告警（原 `if stream:` 为死代码）。"""
    import logging

    plugin = _FakePlugin()
    _install_fake_main(monkeypatch, plugin)
    _capture_coordinator(monkeypatch)
    monkeypatch.setenv("VMT_MAPART_PATH_MODE", "region")   # 非 strip
    monkeypatch.delenv("VMT_MAPART_STRIP_WORKERS", raising=False)
    monkeypatch.setenv(st.STREAM_THRESHOLD_ENV, "5")        # 14 行 > 5 → 大任务
    with caplog.at_level(logging.WARNING):
        ok, msg = await bridge.start_map_art_task(
            env["task_id"], env["db"], {"b1": ("B1", _FakeClient())})
    assert ok, msg
    assert any("非 strip 大任务" in rec.message for rec in caplog.records), \
        "非 strip 大任务应真告警（修复后）"
    assert plugin.started, "非 strip 应调用 start_from_targets 整幅下发"


# ─────────────────── 4.1) 流式加载失败不得被误判「已完成」（§4.5 加固） ───────────────────
@pytest.mark.asyncio
async def test_streaming_load_failure_not_complete(env):
    coord = _sweeper(env, streaming=True, task_total=st.count_targets(env["db"], TASK))
    coord._build_strip_regions()
    assert coord._regions
    reg = coord._regions[0]

    class _BadLoader:
        async def aload(self, r):
            raise RuntimeError("模拟 DB 加载失败")

        def release(self, r):
            pass

    coord._loader = _BadLoader()
    ok = await coord._ensure_region_loaded(reg)
    assert ok is False, "加载失败时 _ensure_region_loaded 必须返回 False"
    assert reg.targets == []
    # 空 targets 绝不能被判为「已完成」（否则整区静默漏建）
    assert await coord._region_complete(reg) is False, "空 targets 不得判完成"


# ─────────────────── 5) 非流式不回归 ───────────────────
def test_non_streaming_sweeper_unchanged(env):
    db, task = env["db"], env["task_id"]
    targets = bridge.build_targets(db, task)
    assert len(targets) == TOTAL_TARGETS

    coord = _sweeper(env, streaming=False, targets=targets, path_mode="strip_sweep")
    assert coord._streaming is False
    assert len(coord.targets) == TOTAL_TARGETS, "非流式 self.targets 必须保留全量"
    assert coord._task_total == TOTAL_TARGETS
    assert len(coord._target_keys) == TOTAL_TARGETS, "非流式应构建全量 _target_keys"
    assert len(coord._target_block_by_key) == TOTAL_TARGETS

    coord._build_strip_regions()
    assert len(coord._regions) >= 1
    # 非流式 plan_regions 的每区 targets 非空（来自全量 targets）
    assert all(len(r.targets) > 0 for r in coord._regions)
