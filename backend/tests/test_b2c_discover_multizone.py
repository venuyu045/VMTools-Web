"""T9-M1 / T9-R1 单测：容器发现「按 zone 分别扫描 + 子盒分片 + 合并去重 + 不截断」，
子盒 success:false → 计失败（不静默），以及 truncated/失败向上传递判失败（禁止静默当成功）。
"""
from __future__ import annotations

import asyncio

from vmtools_next.core.scan_queue_manager import (
    _iter_sub_boxes,
    _scan_zones_for_containers,
    _decide_discovery_outcome,
)


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class FakeClient:
    """按 box 返回落在其内的容器；可配置某些调用返回 truncated / success:false。"""

    def __init__(self, containers, truncate_on=None, fail_on=None):
        self.containers = set(containers)
        self.calls = []
        self.truncate_on = truncate_on or set()
        self.fail_on = fail_on or set()

    async def scan_nearby_blocks(self, radius, max_count, matching, box=None, max_cells=None):
        self.calls.append(dict(box))
        idx = len(self.calls) - 1
        if idx in self.fail_on:
            return {"success": False, "error": "connection lost (simulated)"}
        minx, maxx = box["min_x"], box["max_x"]
        miny, maxy = box["min_y"], box["max_y"]
        minz, maxz = box["min_z"], box["max_z"]
        blocks = [
            {"x": x, "y": y, "z": z, "name": "chest"}
            for (x, y, z) in self.containers
            if minx <= x <= maxx and miny <= y <= maxy and minz <= z <= maxz
        ]
        vol = (maxx - minx + 1) * (maxy - miny + 1) * (maxz - minz + 1)
        return {
            "success": True, "count": len(blocks), "blocks": blocks,
            "truncated": idx in self.truncate_on,
            "scanned_cells": vol, "total_cells": vol, "max_cells": max_cells,
        }


def _box_cells(b):
    return (b["max_x"] - b["min_x"] + 1) * (b["max_y"] - b["min_y"] + 1) * (b["max_z"] - b["min_z"] + 1)


def test_iter_sub_boxes_covers_and_caps():
    box = {"min_x": 0, "max_x": 63, "min_y": 0, "max_y": 15, "min_z": 0, "max_z": 63}
    subs = _iter_sub_boxes(box, 5000)
    assert len(subs) > 1
    assert all(_box_cells(s) <= 5000 for s in subs)
    assert sum(_box_cells(s) for s in subs) == 64 * 16 * 64  # 无重叠、无遗漏


def test_multi_zone_scanned_separately_and_merged():
    z1 = {"min_x": 0, "max_x": 9, "min_y": 0, "max_y": 2, "min_z": 0, "max_z": 9}
    z2 = {"min_x": 20, "max_x": 29, "min_y": 0, "max_y": 2, "min_z": 20, "max_z": 29}
    client = FakeClient([(1, 1, 1), (2, 2, 2), (25, 1, 25)])
    pos, truncated, sc, tc, failed = _run(_scan_zones_for_containers(
        [z1, z2], client, "chest", 500000, 1000))
    assert truncated is False and failed == 0
    assert set(pos) == {(1, 1, 1), (2, 2, 2), (25, 1, 25)}
    assert len(client.calls) == 2  # 每 zone 一次（zone 体积 < cap），不是 union 一次
    assert not any(c["min_x"] == 0 and c["max_x"] == 29 for c in client.calls)


def test_big_zone_split_no_truncation_full_merge():
    z = {"min_x": 0, "max_x": 63, "min_y": 0, "max_y": 15, "min_z": 0, "max_z": 63}
    chests = [(1, 1, 1), (10, 5, 20), (63, 15, 63), (40, 8, 40)]
    client = FakeClient(chests)
    pos, truncated, sc, tc, failed = _run(_scan_zones_for_containers(
        [z], client, "chest", 500000, 5000))
    assert truncated is False and failed == 0  # 分片后不截断、无失败
    assert set(pos) == set(chests)             # 全部容器都发现（无漏扫）
    assert len(client.calls) == 16             # 65536/5000 → 16 个 16³ 子盒
    assert all(_box_cells(c) <= 5000 for c in client.calls)
    assert sc == 65536 and tc == 65536


def test_overlapping_zones_deduped():
    z1 = {"min_x": 0, "max_x": 9, "min_y": 0, "max_y": 2, "min_z": 0, "max_z": 9}
    z2 = {"min_x": 5, "max_x": 14, "min_y": 0, "max_y": 2, "min_z": 5, "max_z": 14}
    client = FakeClient([(7, 1, 7)])
    pos, truncated, sc, tc, failed = _run(_scan_zones_for_containers(
        [z1, z2], client, "chest", 500000, 1000))
    assert pos.count((7, 1, 7)) == 1  # 去重


def test_truncated_propagates_to_failure():
    z = {"min_x": 0, "max_x": 63, "min_y": 0, "max_y": 15, "min_z": 0, "max_z": 63}
    client = FakeClient([(1, 1, 1)], truncate_on={0})
    pos, truncated, sc, tc, failed = _run(_scan_zones_for_containers(
        [z], client, "chest", 500000, 5000))
    assert truncated is True and failed == 0
    ok, err = _decide_discovery_outcome(pos, truncated, sc, tc, failed)
    assert ok is False and "截断" in err


def test_subbox_success_false_counts_failed():
    # T9-R1：子盒返回 success:false（掉线/Node 异常）→ 计失败，不得静默当空/成功
    z = {"min_x": 0, "max_x": 63, "min_y": 0, "max_y": 15, "min_z": 0, "max_z": 63}
    client = FakeClient([(1, 1, 1)], fail_on={0})  # 第一个子盒失败
    pos, truncated, sc, tc, failed = _run(_scan_zones_for_containers(
        [z], client, "chest", 500000, 5000))
    assert failed == 1
    ok, err = _decide_discovery_outcome(pos, truncated, sc, tc, failed)
    assert ok is False and "子盒失败" in err


def test_subbox_partial_failure_still_fails():
    # 多个子盒，其中一个失败、其余成功 → 仍判失败（可能漏扫）
    z = {"min_x": 0, "max_x": 63, "min_y": 0, "max_y": 15, "min_z": 0, "max_z": 63}
    client = FakeClient([(1, 1, 1)], fail_on={5})
    pos, truncated, sc, tc, failed = _run(_scan_zones_for_containers(
        [z], client, "chest", 500000, 5000))
    assert failed == 1 and len(pos) >= 1  # 部分成功但有失败子盒
    ok, err = _decide_discovery_outcome(pos, truncated, sc, tc, failed)
    assert ok is False and "子盒失败" in err


def test_decide_outcome_cases():
    assert _decide_discovery_outcome([(1, 2, 3)], False) == (True, None)
    ok, err = _decide_discovery_outcome([], False)
    assert ok is False and "未发现容器" in err
    ok, err = _decide_discovery_outcome([(1, 2, 3)], True, 100, 200)
    assert ok is False and "截断" in err
    ok, err = _decide_discovery_outcome([(1, 2, 3)], False, 100, 200, 2)
    assert ok is False and "子盒失败" in err
