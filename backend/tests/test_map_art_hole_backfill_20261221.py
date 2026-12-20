"""2026-12-21 地图画「补坑优先」单元测试。

背景：用户反馈建造过的地方有坑（建漏了），后端 block_states 已标 placed=False「未建造」，
但 strip 主循环单程向前，残差 45s 超时后就继续建新区，坑永远不补。

覆盖：
1. _select_hole_region_ids 只选 0 < placed < total 的「已开工缺口区」，不选未开工新区/已完区；
2. _db_unplaced_targets 按 block_states.placed=False 筛出未建造 targets（不依赖世界扫描）；
3. _fill_known_holes 会把缺口区先补完并加入 _db_done_regions，返回补上块数。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from vmtools_next.core.map_art_printer_bridge import (
    MapArtSweeperCoordinator,
    _select_hole_region_ids,
)


def test_select_hole_region_ids():
    stats = {
        0: (512, 512),   # 已完区，不选
        1: (0, 512),     # 未开工区，不选
        2: (508, 512),   # 已开工缺口区 → 选
        3: (451, 512),   # 已开工缺口区 → 选
        4: (0, 0),       # 空区，不选
    }
    assert _select_hole_region_ids(stats) == [2, 3]
    assert _select_hole_region_ids({}) == []
    assert _select_hole_region_ids(None) == []


class _FakeStore:
    def __init__(self, placed_keys):
        self.placed = set(placed_keys)
        self.calls = 0

    def query_cells(self, bounds, placed_only=True):
        self.calls += 1
        x0, x1, z0, z1 = bounds
        out = []
        for (x, y, z) in sorted(self.placed):
            if x0 <= x <= x1 and z0 <= z <= z1:
                out.append((x, y, z, "minecraft:stone", True))
        return out


@pytest.mark.asyncio
async def test_fill_known_holes_fills_gap_region_first():
    targets = [
        {"x": x, "y": 64, "z": 0, "block": "minecraft:stone", "item": "minecraft:stone"}
        for x in range(4)
    ]
    # 4 块里只有 2 块已放置 → 0 < 2 < 4 → 缺口区
    store = _FakeStore({(0, 64, 0), (1, 64, 0)})
    reg = SimpleNamespace(index=0, x0=0, x1=3, z0=0, z1=0, targets=targets)

    coord = MapArtSweeperCoordinator(
        task_id="t-hole", task=SimpleNamespace(total_blocks=4), targets=targets,
        bot_id="mf-001", bot_name="B1",
        client=SimpleNamespace(is_connected=True), persist=True, path_mode="strip_band",
    )
    coord._store = store
    coord._regions = [reg]
    coord._db_done_regions = set()
    coord._supply_boxes = {"stone": "box"}

    called = {}

    async def fake_load(r):
        return True

    async def fake_restock(r, need):
        called["need"] = dict(need)
        return True

    async def fake_reset(r):
        return None

    async def fake_residual(r, unplaced, timeout_s=None):
        called["unplaced"] = len(unplaced)
        called["timeout_s"] = timeout_s
        # 模拟残差补放：把未放的都补上
        for t in unplaced:
            store.placed.add((t["x"], t["y"], t["z"]))

    coord._ensure_region_loaded = fake_load
    coord._ensure_region_restock = fake_restock
    coord._strip_region_reset = fake_reset
    coord._strip_residual_pass = fake_residual

    got = await coord._fill_known_holes({0: (2, 4)})

    assert got == 2
    assert called["unplaced"] == 2
    assert called["timeout_s"] == 120.0
    assert called["need"] == {"stone": 2}
    assert 0 in coord._db_done_regions
    assert coord._db_unplaced_targets(reg) == []
