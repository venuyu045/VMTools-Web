"""test_map_art_stream_targets.py — 地图画「流式 targets」模块的确定性单测。

覆盖目标（全部真实跑通，见方案文档实测章节）：
  1. 合成大任务（约 12 万行，跨多小区，含边界/air/重复坐标/多 y 层）建隔离 sqlite；
  2. ``plan_regions_from_db`` 的区数量/顺序/边界/need/slots/batches
     与 ``region_planner.plan_regions(build_targets 全量)`` 完全一致；
  3. 「逐区 iter_region_targets 拼接」与 ``build_targets`` 多重集一致；
  4. ``iter_targets_stream`` 产出与 ``build_targets`` 多重集一致；
  5. ``tracemalloc`` 峰值对比：流式峰值显著小于全量物化（真实数值断言）；
  6. 边界：空任务 / 单行任务 / 负坐标 / 不整除边界 / air 过滤 / 重复坐标 / 多 y。

不依赖真实 MC 服务器 / Node 引擎（纯 Python + sqlite 确定性）。
"""
from __future__ import annotations

import asyncio
import gc
import tracemalloc
from collections import Counter

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.data.db import Base
import vmtools_next.data.models.build_map_art as _m  # noqa: F401  (注册所有表)
from vmtools_next.core.map_art_printer_bridge import build_targets
from vmtools_next.core.map_art.region_planner import plan_regions
import vmtools_next.core.map_art.stream_targets as st

# 大任务参数：400×300=120000 基础行，跨多小区；y=319 单层。
BIG_TASK = "big"
BIG_W, BIG_H = 400, 300
BIG_OX, BIG_OZ = 1000, -200
BIG_Y = 319
# 调色板：含普通方块与带 state 的楼梯，覆盖 state 子集透传。
PALETTE = [
    "minecraft:white_wool",
    "minecraft:black_wool",
    "minecraft:red_wool",
    "minecraft:oak_stairs[facing=north,half=bottom]",
]


def _target_key(t: dict):
    """把 target dict 归一成可哈希 key（用于多重集比较，忽略顺序）。"""
    return (
        t["x"], t["y"], t["z"], t["block"], t["item"],
        tuple(sorted((t.get("state") or {}).items())),
    )


def _multiset(targets):
    return Counter(_target_key(t) for t in targets)


def _new_db(path):
    """新建一个文件型 sqlite（供跨线程/跨会话访问，内存库无法跨连接共享）。"""
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)


def _insert(db, rows):
    """批量插入行（executemany）。"""
    db.execute(_m.MapArtBlockState.__table__.insert(), rows)
    db.commit()


def _populate_big(db):
    """填充大任务：基础网格 + air 行 + 远处 air + 重复坐标 + 多 y 层。"""
    base = []
    for dx in range(BIG_W):
        for dz in range(BIG_H):
            base.append({
                "task_id": BIG_TASK,
                "x": BIG_OX + dx, "y": BIG_Y, "z": BIG_OZ + dz,
                "expected_block": PALETTE[(dx + dz) % len(PALETTE)],
            })
    _insert(db, base)
    extra = []
    # air 行（在网格内，应被过滤，不影响任何统计）
    for k in range(50):
        extra.append({"task_id": BIG_TASK, "x": BIG_OX + k, "y": BIG_Y,
                      "z": BIG_OZ + k, "expected_block": "minecraft:air"})
    # 远处 air 行（不应扩大包围盒）
    extra.append({"task_id": BIG_TASK, "x": 99999, "y": BIG_Y,
                  "z": 99999, "expected_block": "minecraft:air"})
    extra.append({"task_id": BIG_TASK, "x": 99999, "y": BIG_Y,
                  "z": 99999, "expected_block": "minecraft:cave_air"})
    # 重复坐标行（同坐标同方块，应作为独立目标计数两次）
    for k in range(10):
        extra.append({"task_id": BIG_TASK, "x": BIG_OX + k, "y": BIG_Y,
                      "z": BIG_OZ, "expected_block": PALETTE[k % len(PALETTE)]})
    # 多 y 层（同一 (x,z) 的额外 y，区域按 2D 分桶应归同区，全部保留）
    for k in range(100):
        extra.append({"task_id": BIG_TASK, "x": BIG_OX + k, "y": BIG_Y + 1,
                      "z": BIG_OZ + 5, "expected_block": "minecraft:red_wool"})
    _insert(db, extra)


@pytest.fixture(scope="module")
def big_env(tmp_path_factory):
    """模块级大任务夹具：建库一次，供多个测试复用（省时）。"""
    path = tmp_path_factory.mktemp("streamdb") / "big.db"
    engine, Session = _new_db(path)
    db = Session()
    _populate_big(db)
    yield {"db": db, "engine": engine, "Session": Session, "path": path,
           "task_id": BIG_TASK}
    db.close()
    engine.dispose()


# ───────────────────── 1) 分区规划与 plan_regions 完全一致 ─────────────────────
@pytest.mark.parametrize("region_size", [16, 32])
def test_plan_regions_from_db_matches_plan_regions(big_env, region_size):
    db, task = big_env["db"], big_env["task_id"]
    full = build_targets(db, task)
    assert len(full) >= 120000, "大任务应 ≥12 万目标"

    regs_full = plan_regions(full, region_size=region_size)
    regs_db = st.plan_regions_from_db(db, task, region_size=region_size)

    # 区数量 / 顺序 / 编号 / 边界 / need / slots / batches 逐项相等
    assert len(regs_db) == len(regs_full)
    for a, b in zip(regs_full, regs_db):
        assert (a.index, a.ix, a.iz, a.x0, a.x1, a.z0, a.z1) == \
               (b.index, b.ix, b.iz, b.x0, b.x1, b.z0, b.z1)
        assert a.need == b.need
        assert a.slots == b.slots
        assert a.batches == b.batches
        # 流式计划的 targets 初始必须为空（懒加载）
        assert b.targets == []


# ───────────────────── 2) 逐区 load 拼接 == build_targets（多重集） ─────────────────────
def test_region_concat_equals_build_targets(big_env):
    db, task = big_env["db"], big_env["task_id"]
    full = build_targets(db, task)
    regs_db = st.plan_regions_from_db(db, task, region_size=16)

    concat = []
    for r in regs_db:
        part = st.iter_region_targets(db, task, r)
        assert isinstance(part, list)
        concat.extend(part)

    assert _multiset(concat) == _multiset(full)


# ───────────────────── 3) iter_targets_stream == build_targets（多重集） ─────────────────────
def test_iter_targets_stream_equals_build_targets(big_env):
    db, task = big_env["db"], big_env["task_id"]
    full = build_targets(db, task)
    streamed = list(st.iter_targets_stream(db, task, batch_size=4000))
    assert _multiset(streamed) == _multiset(full)


# ───────────────────── 4) tracemalloc 峰值：流式远小于全量 ─────────────────────
def test_stream_memory_far_less_than_full(big_env):
    db, task = big_env["db"], big_env["task_id"]

    # 全量物化峰值（build_targets 一次性 .all() + list[dict]）
    gc.collect()
    tracemalloc.start()
    full = build_targets(db, task)
    _cur_full, peak_full = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    n_full = len(full)
    del full
    gc.collect()

    # 流式峰值（分页产出，边产边丢）
    gc.collect()
    tracemalloc.start()
    n_stream = 0
    for _t in st.iter_targets_stream(db, task, batch_size=5000):
        n_stream += 1
    _cur_stream, peak_stream = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert n_stream == n_full >= 120000
    # 真实数值断言（有裕量，仍然能稳定通过）：流式峰值不到全量的 15%，且绝对值 < 40MB。
    assert peak_full > 80 * 1024 * 1024, f"全量峰值应 >80MB，实际 {peak_full/1e6:.1f}MB"
    assert peak_stream < 40 * 1024 * 1024, f"流式峰值应 <40MB，实际 {peak_stream/1e6:.1f}MB"
    assert peak_stream < peak_full * 0.15, (
        f"流式峰值应 < 全量的 15%：{peak_stream/1e6:.1f}MB vs {peak_full/1e6:.1f}MB"
    )


# ───────────────────── 5) RegionTargetLoader：懒加载 + 释放 ─────────────────────
def test_region_target_loader_load_release(big_env):
    db, task = big_env["db"], big_env["task_id"]
    regs_db = st.plan_regions_from_db(db, task, region_size=16)
    assert regs_db
    reg0 = regs_db[0]

    loader = st.RegionTargetLoader(task, session_factory=big_env["Session"])
    loaded = loader.load(reg0)
    assert loaded is reg0
    assert len(reg0.targets) > 0
    assert reg0.need and reg0.slots > 0 and reg0.batches

    # 与直接查该区（当前会话）一致
    direct = st.iter_region_targets(db, task, reg0)
    assert _multiset(reg0.targets) == _multiset(direct)

    # 释放后 targets/need/batches 清空
    st.RegionTargetLoader.release(reg0)
    assert reg0.targets == [] and reg0.need == {} and reg0.batches == []


def test_region_target_loader_aload(big_env):
    db, task = big_env["db"], big_env["task_id"]
    regs_db = st.plan_regions_from_db(db, task, region_size=16)
    reg0 = regs_db[1]
    loader = st.RegionTargetLoader(task, session_factory=big_env["Session"])

    loaded = asyncio.run(loader.aload(reg0))
    direct = st.iter_region_targets(db, task, reg0)
    assert _multiset(loaded.targets) == _multiset(direct)


# ───────────────────── 6) count_targets / bounds / plan_global_need ─────────────────────
def test_count_targets_and_bounds(big_env):
    db, task = big_env["db"], big_env["task_id"]
    full = build_targets(db, task)

    assert st.count_targets(db, task) == len(full)
    # count_rows 应 ≥ count_targets（air 行使其更大）
    assert st.count_rows(db, task) >= st.count_targets(db, task)

    b = st.bounds(db, task)
    xs = [t["x"] for t in full]
    ys = [t["y"] for t in full]
    zs = [t["z"] for t in full]
    assert b == (min(xs), max(xs), min(ys), max(ys), min(zs), max(zs))
    # 远处 air 行（x=z=99999）不得扩大包围盒
    assert b[1] == BIG_OX + BIG_W - 1
    assert b[5] == BIG_OZ + BIG_H - 1

    regs_db = st.plan_regions_from_db(db, task, region_size=16)
    gneed = st.plan_global_need(regs_db)
    assert sum(gneed.values()) == len(full)


# ───────────────────── 7) 开关判定 should_stream ─────────────────────
def test_should_stream_modes(monkeypatch, big_env):
    db, task = big_env["db"], big_env["task_id"]

    monkeypatch.setenv(st.STREAM_MODE_ENV, "on")
    assert st.should_stream(db, task) is True

    monkeypatch.setenv(st.STREAM_MODE_ENV, "off")
    assert st.should_stream(db, task) is False

    monkeypatch.setenv(st.STREAM_MODE_ENV, "auto")
    monkeypatch.setenv(st.STREAM_THRESHOLD_ENV, "100")
    assert st.should_stream(db, task) is True

    monkeypatch.setenv(st.STREAM_THRESHOLD_ENV, "100000000")
    assert st.should_stream(db, task) is False


# ───────────────────── 8) 负坐标 / 不整除边界 ─────────────────────
def _populate_neg(db):
    rows = []
    for x in range(-50, -10):          # -50..-11，跨度 39（不被 16 整除）
        for z in range(-37, -2):        # -37..-3，跨度 34（不被 16 整除）
            rows.append({"task_id": "neg", "x": x, "y": 64, "z": z,
                         "expected_block": PALETTE[(x + z) % len(PALETTE)]})
    _insert(db, rows)


def test_negative_coords_and_boundaries(tmp_path):
    engine, Session = _new_db(tmp_path / "neg.db")
    db = Session()
    try:
        _populate_neg(db)
        full = build_targets(db, "neg")
        assert full
        regs_full = plan_regions(full, region_size=16)
        regs_db = st.plan_regions_from_db(db, "neg", region_size=16)
        assert len(regs_db) == len(regs_full)
        for a, b in zip(regs_full, regs_db):
            assert (a.index, a.ix, a.iz, a.x0, a.x1, a.z0, a.z1, a.need) == \
                   (b.index, b.ix, b.iz, b.x0, b.x1, b.z0, b.z1, b.need)

        concat = []
        for r in regs_db:
            concat.extend(st.iter_region_targets(db, "neg", r))
        assert _multiset(concat) == _multiset(full)

        # 负坐标包围盒正确
        b = st.bounds(db, "neg")
        assert b == (min(t["x"] for t in full), max(t["x"] for t in full),
                     min(t["y"] for t in full), max(t["y"] for t in full),
                     min(t["z"] for t in full), max(t["z"] for t in full))
    finally:
        db.close()
        engine.dispose()


# ───────────────────── 9) 空任务 / 单行任务 ─────────────────────
def test_empty_and_single_row(tmp_path):
    engine, Session = _new_db(tmp_path / "edge.db")
    db = Session()
    try:
        # 空任务：只插入一条其它任务的行，验证按 task_id 隔离
        _insert(db, [{"task_id": "other", "x": 0, "y": 0, "z": 0,
                      "expected_block": "minecraft:white_wool"}])

        assert st.count_rows(db, "empty") == 0
        assert st.count_targets(db, "empty") == 0
        assert st.bounds(db, "empty") is None
        assert st.plan_regions_from_db(db, "empty") == []
        assert list(st.iter_targets_stream(db, "empty")) == []
        assert build_targets(db, "empty") == []

        # 单行任务
        _insert(db, [{"task_id": "single", "x": 7, "y": 12, "z": -3,
                      "expected_block": "minecraft:oak_stairs[facing=east,half=top]"}])
        full = build_targets(db, "single")
        assert len(full) == 1
        assert full[0]["state"] == {"facing": "east", "half": "top"}
        assert st.count_targets(db, "single") == 1
        assert st.bounds(db, "single") == (7, 7, 12, 12, -3, -3)
        regs_db = st.plan_regions_from_db(db, "single")
        assert len(regs_db) == 1
        r = regs_db[0]
        assert (r.x0, r.x1, r.z0, r.z1) == (7, 7, -3, -3)
        got = st.iter_region_targets(db, "single", r)
        assert _multiset(got) == _multiset(full)
        streamed = list(st.iter_targets_stream(db, "single"))
        assert _multiset(streamed) == _multiset(full)
    finally:
        db.close()
        engine.dispose()


# ───────────────────── 10) 单行精确转换：air 过滤 / 状态透传 ─────────────────────
def test_row_conversion_exact(tmp_path):
    engine, Session = _new_db(tmp_path / "conv.db")
    db = Session()
    try:
        rows = [
            {"task_id": "c", "x": 1, "y": 2, "z": 3, "expected_block": "minecraft:air"},
            {"task_id": "c", "x": 1, "y": 2, "z": 4, "expected_block": "minecraft:cave_air"},
            {"task_id": "c", "x": 1, "y": 2, "z": 5, "expected_block": ""},
            {"task_id": "c", "x": 2, "y": 2, "z": 3,
             "expected_block": "minecraft:oak_stairs[facing=north,half=bottom]"},
            {"task_id": "c", "x": 3, "y": 2, "z": 3, "expected_block": "minecraft:white_wool"},
        ]
        _insert(db, rows)
        full = build_targets(db, "c")
        # air / 空串被过滤，仅剩 2 条
        assert len(full) == 2
        streamed = list(st.iter_targets_stream(db, "c"))
        assert _multiset(streamed) == _multiset(full)
        stairs = [t for t in full if t["x"] == 2][0]
        assert stairs["block"] == "minecraft:oak_stairs"
        assert stairs["state"] == {"facing": "north", "half": "bottom"}
    finally:
        db.close()
        engine.dispose()


# ───────────────────── 9) 剩余需求：count_unplaced_need 扣 placed（R12-6） ─────────────────────
def test_count_unplaced_need_deducts_placed(tmp_path):
    engine, Session = _new_db(tmp_path / "rem.db")
    db = Session()
    rows = [
        {"task_id": "rem", "x": 0, "y": 64, "z": 0,
         "expected_block": "minecraft:white_wool", "placed": True},
        {"task_id": "rem", "x": 1, "y": 64, "z": 0,
         "expected_block": "minecraft:white_wool", "placed": False},
        {"task_id": "rem", "x": 2, "y": 64, "z": 0,
         "expected_block": "minecraft:black_wool", "placed": False},
        {"task_id": "rem", "x": 3, "y": 64, "z": 0,
         "expected_block": "minecraft:air", "placed": False},
    ]
    _insert(db, rows)
    rem = st.count_unplaced_need(db, "rem")
    assert sum(rem.values()) == 2
    assert rem.get("white_wool", 0) == 1
    assert rem.get("black_wool", 0) == 1
    # 原始 plan_global_need（未扣 placed）是 3 个非空 —— 证明确实扣了 placed
    total = sum(1 for r in rows if r["expected_block"] != "minecraft:air")
    assert total == 3 and sum(rem.values()) == total - 1
    db.close()
    engine.dispose()
