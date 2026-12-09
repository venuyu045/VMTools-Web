"""test_printer_coordinator.py — 连续建造协调器的确定性单测。

用「假 client」模拟：世界（地面）、bot 移动（瞬移）、printer_engine（落位后立即放置范围内目标）。
验证协调器能规划覆盖锚点、驱动移动、并判定完成；以及识别“无法被任何锚点覆盖”的目标。
"""
from __future__ import annotations

import math
import pytest

from vmtools_next.core.printer_coordinator import PrinterCoordinator


class FakeClient:
    """模拟一个 bot 客户端 + 一个“理想”打印机引擎。"""

    def __init__(self, targets, start=(0, 64, 5), rng=4):
        self.targets = targets
        self.target_keys = {(t["x"], t["y"], t["z"]) for t in targets}
        self.placed = set()
        self.pos = list(start)
        self.rng = rng
        self.moves = []

    def _world_name(self, x, y, z):
        # 地面：y==63 且 x∈[-5,20], z∈[-5,12] → 实体；被放置的目标格也算实体
        if (x, y, z) in self.placed:
            return "stone"
        if y == 63 and -5 <= x <= 20 and -5 <= z <= 12:
            return "stone"
        return "air"

    async def get_world_block_at(self, x, y, z):
        name = self._world_name(x, y, z)
        return {"success": True, "exists": name != "air", "name": name}

    async def get_player_state(self):
        return {"success": True, "location": {"x": self.pos[0], "y": self.pos[1], "z": self.pos[2]}}

    def _place_in_range(self):
        px, py, pz = self.pos
        for t in self.targets:
            if (t["x"], t["y"], t["z"]) in self.placed:
                continue
            d = math.sqrt((px + 0.5 - t["x"] - 0.5) ** 2 + (py + 0.5 - t["y"] - 0.5) ** 2 + (pz + 0.5 - t["z"] - 0.5) ** 2)
            if d <= self.rng and (t["x"], t["y"], t["z"]) != (px, py, pz):
                self.placed.add((t["x"], t["y"], t["z"]))

    async def move_to(self, x, y, z, max_offset=0, timeout_ms=8000):
        self.moves.append((x, y, z))
        self.pos = [x, y, z]
        self._place_in_range()
        return {"success": True}

    async def printer_status(self):
        total = len(self.targets)
        done = len(self.placed)
        return {
            "success": True,
            "status": {
                "state": "completed" if done >= total else "running",
                "total": total,
                "done": done,
                "remaining": max(0, total - done),
            },
        }


def _wall_targets():
    # 一面墙：x 0..5, y 64..66, z=0
    out = []
    for x in range(0, 6):
        for y in range(64, 67):
            out.append({"x": x, "y": y, "z": 0, "block": "stone"})
    return out


@pytest.mark.asyncio
async def test_coordinator_covers_wall_and_completes():
    targets = _wall_targets()
    client = FakeClient(targets, start=(0, 64, 5), rng=4)
    sleep = lambda s: __import__("asyncio").sleep(0)
    coord = PrinterCoordinator(client, targets, range_=4, dwell_ms=2000, stall_ms=500, poll_ms=50, max_passes=2, sleep=sleep)
    rep = await coord.run()
    assert rep.total == len(targets)
    assert rep.unreachable == [], f"不应有不可达目标: {rep.unreachable}"
    assert rep.planned_anchors >= 1
    assert len(client.placed) == len(targets), f"应全部放置，实际 {len(client.placed)}/{len(targets)}"
    assert rep.completed is True, f"应完成，状态={rep.final_status}"
    assert len(client.moves) >= 1


@pytest.mark.asyncio
async def test_coordinator_reports_unreachable_floating():
    # 一个悬空目标（下方无地面/无立足点附近）→ 应被标为 unreachable
    targets = [{"x": 100, "y": 90, "z": 100, "block": "stone"}]
    client = FakeClient(targets, start=(0, 64, 5), rng=4)
    sleep = lambda s: __import__("asyncio").sleep(0)
    coord = PrinterCoordinator(client, targets, range_=4, dwell_ms=500, stall_ms=200, poll_ms=50, max_passes=1, sleep=sleep)
    rep = await coord.run()
    assert len(rep.unreachable) == 1, f"悬空目标应不可达: {rep.unreachable}"
    assert rep.completed is False


@pytest.mark.asyncio
async def test_coordinator_no_targets():
    client = FakeClient([], start=(0, 64, 5), rng=4)
    coord = PrinterCoordinator(client, [], range_=4, sleep=lambda s: __import__("asyncio").sleep(0))
    rep = await coord.run()
    assert rep.completed is True
    assert rep.total == 0


def test_partition_targets_rectangular():
    from vmtools_next.core.printer_coordinator import partition_targets_rectangular
    targets = [{"x": i, "y": 64, "z": 0, "block": "stone"} for i in range(10)]
    buckets = partition_targets_rectangular(targets, 2, axis="x")
    assert len(buckets) == 2
    assert sum(len(b) for b in buckets) == 10
    # 两段不重叠、并集等于原集合
    xs0 = {t["x"] for t in buckets[0]}
    xs1 = {t["x"] for t in buckets[1]}
    assert xs0.isdisjoint(xs1)
    assert xs0 | xs1 == set(range(10))
    # 单 worker 原样返回
    assert partition_targets_rectangular(targets, 1) == [targets]
    # 空目标
    empt = partition_targets_rectangular([], 3)
    assert len(empt) == 3 and all(len(b) == 0 for b in empt)
