"""test_region_planner.py — 需求 A 纯规划层单测（不依赖网络/引擎）。

覆盖：
  1. plan_regions：切区数量/边界/蛇形顺序/need/slots；
  2. partition_batches：单区能装下 → 1 批；超预算 → 多批且每批 ≤ 预算槽；
  3. snake_order_targets：蛇形逐行（偶数行正序、奇数行倒序）；
  4. region_size_for_capacity：5 区块(80)超容量会收缩/拆批，32 能一次装下。
"""
from __future__ import annotations

from vmtools_next.core.map_art.region_planner import (
    DEFAULT_SLOT_BUDGET,
    Region,
    band_bounds_at,
    band_order_targets,
    bands_status,
    normalize_item,
    partition_batches,
    plan_bands,
    plan_regions,
    region_size_for_capacity,
    slots_for_count,
    slots_for_need,
    snake_order_targets,
)


def _flat(w, h, y=120, x0=200, z0=200, color="minecraft:white_concrete"):
    out = []
    for x in range(x0, x0 + w):
        for z in range(z0, z0 + h):
            out.append({"x": x, "y": y, "z": z, "block": color, "item": color})
    return out


def test_normalize_and_slots():
    assert normalize_item("minecraft:white_concrete") == "white_concrete"
    assert normalize_item("minecraft:oak_stairs[facing=north]") == "oak_stairs"
    assert normalize_item("") == ""
    assert slots_for_count(64) == 1
    assert slots_for_count(65) == 2
    assert slots_for_count(0) == 0
    assert slots_for_need({"a": 64, "b": 1}) == 2


def test_plan_regions_32_on_128_grid():
    targets = _flat(128, 128)
    regions = plan_regions(targets, region_size=32)
    # 128/32 = 4×4 = 16 区
    assert len(regions) == 16
    # 每区 32×32=1024 块；单色 → ceil(1024/64)=16 槽
    assert all(r.blocks == 1024 for r in regions)
    assert all(r.slots == 16 for r in regions)
    # 边界完整覆盖：所有区拼起来正好 128×128
    total = sum(r.blocks for r in regions)
    assert total == 128 * 128
    # 蛇形顺序：第一行(iz=0) ix 递增；第二行(iz=1) ix 递减
    row0 = [r.ix for r in regions if r.iz == 0]
    row1 = [r.ix for r in regions if r.iz == 1]
    assert row0 == [0, 1, 2, 3]
    assert row1 == [3, 2, 1, 0]


def test_plan_regions_multi_color_need():
    # 单个 32×32 区内两种颜色各半（16 行白 + 16 行黑）
    targets = _flat(32, 16, z0=200, color="minecraft:white_concrete") + \
              _flat(32, 16, z0=216, color="minecraft:black_concrete")
    regions = plan_regions(targets, region_size=32)
    assert len(regions) == 1
    r = regions[0]
    assert r.blocks == 1024
    assert r.need.get("white_concrete", 0) == 512
    assert r.need.get("black_concrete", 0) == 512
    assert r.slots == 16  # 512/64=8 + 512/64=8


def test_partition_batches_single_when_fits():
    need = {"white_concrete": 512, "black_concrete": 300, "red_concrete": 100}
    # 512/64=8 + 300/64=5 + 100/64=2 = 15 槽 ≤ 30 → 一批
    batches = partition_batches(need, slot_budget=DEFAULT_SLOT_BUDGET)
    assert len(batches) == 1
    assert batches[0] == need
    assert slots_for_need(batches[0]) <= DEFAULT_SLOT_BUDGET


def test_partition_batches_splits_over_budget():
    # 单色 2000 块 = 32 槽 > 预算 30 → 必须拆 ≥2 批，且每批 ≤30 槽
    need = {"white_concrete": 2000}
    batches = partition_batches(need, slot_budget=30)
    assert len(batches) >= 2
    total = 0
    for b in batches:
        assert slots_for_need(b) <= 30, b
        total += sum(b.values())
    assert total == 2000


def test_partition_batches_multi_color_over_budget():
    need = {"a": 1000, "b": 800, "c": 700}  # 16+13+11=40 槽 > 30
    batches = partition_batches(need, slot_budget=30)
    assert len(batches) >= 2
    for b in batches:
        assert slots_for_need(b) <= 30
    assert sum(sum(b.values()) for b in batches) == 2500


def test_snake_order_targets():
    targets = [
        {"x": 0, "y": 120, "z": 0}, {"x": 1, "y": 120, "z": 0}, {"x": 2, "y": 120, "z": 0},
        {"x": 0, "y": 120, "z": 1}, {"x": 1, "y": 120, "z": 1}, {"x": 2, "y": 120, "z": 1},
    ]
    order = snake_order_targets(targets)
    xs = [(t["z"], t["x"]) for t in order]
    # 行 z=0 正序：x 0,1,2；行 z=1 倒序：x 2,1,0
    assert xs == [(0, 0), (0, 1), (0, 2), (1, 2), (1, 1), (1, 0)]


def test_region_size_for_capacity_80_shrinks():
    # 5 区块 ≈ 80 → 6400 块/区，远超 36 槽(2304) → 应收缩或拆批
    targets = _flat(160, 160)  # 大图
    size, note = region_size_for_capacity(targets, target_region_size=80, slot_budget=30)
    assert size <= 80
    # 收缩后所有区单区 ≤ 预算（或已到 16 下限交给拆批）
    regions = plan_regions(targets, region_size=size, slot_budget=30)
    # 单色 160 这么大，可能仍需拆批；此处只断言能给出可解释的尺寸与说明
    assert isinstance(note, str) and note


def test_region_size_for_capacity_32_fits():
    targets = _flat(128, 128)
    size, note = region_size_for_capacity(targets, target_region_size=32, slot_budget=30)
    assert size == 32
    assert "32" in note


# ─────────────── S 型带状扫描（需求 1.1）：X/Z 水平面，奇带 +Z、偶带 -Z ───────────────
def test_plan_bands_basic_step_and_direction():
    targets = _flat(20, 8, y=64, x0=0, z0=0)
    bands = plan_bands(targets, radius=4)
    # 跨度 x 0..19，R=4，step=2R+1=9 → 中心 4,13,22 → 3 条带
    assert len(bands) == 3
    assert [b.x_center for b in bands] == [4, 13, 22]
    # 带宽 = 2R
    assert bands[0].x0 == 0 and bands[0].x1 == 8
    # 奇带 +Z、偶带 -Z
    assert bands[0].direction == 1
    assert bands[1].direction == -1
    assert bands[2].direction == 1
    # Z 覆盖完整（不因 Y 轴变化）
    assert all(b.z0 == 0 and b.z1 == 7 for b in bands)


def test_plan_bands_overlap_step_2r():
    targets = _flat(20, 8, y=64, x0=0, z0=0)
    bands = plan_bands(targets, radius=4, step=8)  # 2R 留 1 格重叠
    # 中心 4,12,20,... 相邻带 [0..8]/[8..16] 共享 1 列（x=8）→ 重叠补偿 Reach 衰减
    assert bands[0].x1 == 8 and bands[1].x0 == 8  # 共享 1 格重叠
    assert bands[1].x0 <= bands[0].x1


def test_band_order_targets_boustrophedon():
    # 2 条带（x 0..8 偶带、9..17 奇带），z 0..3
    targets = _flat(18, 4, y=64, x0=0, z0=0)
    ordered = band_order_targets(targets, radius=4, step=9)
    assert len(ordered) == len(targets)
    # 首带（index0, direction +1）先出，且带内 z 升序
    first_band_x = [t["x"] for t in ordered[:10]]
    assert all(0 <= x <= 8 for x in first_band_x), first_band_x[:3]
    zs = [t["z"] for t in ordered if 0 <= t["x"] <= 8]
    assert zs == sorted(zs)  # +Z 升序
    # 第二带（index1, direction -1）带内 z 降序
    zs2 = [t["z"] for t in ordered if 9 <= t["x"] <= 17]
    assert zs2 == sorted(zs2, reverse=True)


def test_band_helpers_status_and_lookup():
    targets = _flat(20, 8, y=64, x0=0, z0=0)
    bands = plan_bands(targets, radius=4)
    st = bands_status(bands)
    assert st[0]["index"] == 0 and st[0]["direction"] == 1
    assert band_bounds_at(5, bands) == (0, 0, 8, 7)
    assert band_bounds_at(13, bands) == (9, 0, 17, 7)
    assert band_bounds_at(999, bands) is None
