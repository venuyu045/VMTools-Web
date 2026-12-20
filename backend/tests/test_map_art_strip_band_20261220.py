"""2026-12-20 长条带直走（strip_band）规划与打印机优化回归测试。

覆盖：
1. plan_strip_regions：带宽对齐 + 段长切片 + S 型往返顺序 + 严格互斥不漏块不重块；
2. plan_strip_regions_from_db 与 plan_strip_regions 全量规划完全同构；
3. default_engine_config()["range"] 保留浮点 4.5（不再被 _i() 截断为 4）；
4. MapArtSweeperCoordinator 初始化 _region_hold_max > 0（修复自适应驻留死代码）；
5. strip_band 模式下 _load_and_start_strip_region 显式透传 stripBandAxis / stripStartDirection / stripBandCenter；
6. _strip_residual_pass 结束后恢复 _region_pattern 与 move_interval_ms（不污染状态）。
"""
from __future__ import annotations

import asyncio
from collections import Counter

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.core.map_art.region_planner import plan_strip_regions
from vmtools_next.core.map_art.stream_targets import plan_strip_regions_from_db
from vmtools_next.core.map_art_printer_bridge import (
    MapArtSweeperCoordinator,
    default_engine_config,
)
from vmtools_next.data.db import Base
import vmtools_next.data.models.build_map_art as _m  # noqa: F401


def _rect(w: int, h: int, y: int = 64, x0: int = 100, z0: int = 200, color: str = "minecraft:white_concrete"):
    return [
        {"x": x0 + dx, "y": y, "z": z0 + dz, "block": color, "item": color}
        for dx in range(w)
        for dz in range(h)
    ]


class _Task:
    task_id = "t-strip-band"
    total_blocks = 0


class _StripBandFakeClient:
    def __init__(self, targets):
        self.targets = targets
        self.placed: set[tuple[int, int, int]] = set()
        self.pos = (99.0, 65.0, 203.0)
        self.loaded_configs: list[dict] = []
        self._job_targets: list[dict] = []
        self._job_done = 0
        self.moves: list[tuple[int, int, int]] = []

    def is_connected(self):
        return True

    async def get_player_state(self):
        return {
            "success": True,
            "location": {"x": self.pos[0], "y": self.pos[1], "z": self.pos[2]},
            "health": 20, "food": 20, "dimension": "overworld",
        }

    async def get_world_block_at(self, x, y, z):
        if (x, y, z) in self.placed:
            return {"success": True, "exists": True, "name": "white_concrete"}
        return {"success": True, "exists": False, "name": "air"}

    async def scan_region_blocks(self, x_start, x_end, z_start, z_end, y):
        blocks = []
        for x in range(int(x_start), int(x_end) + 1):
            for z in range(int(z_start), int(z_end) + 1):
                nm = "white_concrete" if (x, int(y), z) in self.placed else "air"
                blocks.append({"x": x, "z": z, "block": nm})
        return {"success": True, "count": len(blocks), "blocks": blocks}

    async def move_to(self, x, y, z, max_offset=0, timeout_ms=8000):
        self.pos = (float(x), float(y), float(z))
        self.moves.append((int(x), int(y), int(z)))
        return {"success": True}

    async def send_chat(self, msg):
        return {"success": True}

    async def printer_unload(self):
        self._job_targets = []
        self._job_done = 0
        return {"success": True}

    async def printer_load_job(self, targets=None, name="", begin=True, append=False, commit=True, config=None):
        self._job_targets = list(targets or [])
        self._job_done = 0
        self.loaded_configs.append(dict(config or {}))
        return {"success": True, "status": {"state": "idle", "total": len(self._job_targets), "done": 0}}

    async def printer_start(self, config=None):
        for t in self._job_targets:
            self.placed.add((int(t["x"]), int(t["y"]), int(t["z"])))
        self._job_done = len(self._job_targets)
        return {"success": True}

    async def printer_pause(self):
        return {"success": True}

    async def printer_resume(self):
        return {"success": True}

    async def printer_status(self, drain_placed=False):
        total = len(self._job_targets)
        done = self._job_done
        return {"success": True, "status": {
            "state": "completed" if done >= total else "running",
            "total": total, "done": done, "remaining": max(0, total - done),
        }}


def test_default_engine_config_range_is_float():
    cfg = default_engine_config()
    assert isinstance(cfg["range"], float)
    assert cfg["range"] == pytest.approx(4.5)


def test_plan_strip_regions_partition_and_boustrophedon():
    # 128×20 长条图：应沿 X（较长边）行走，沿 Z 分带（带宽 8 → ceil(20/8)=3 带），段长 64 → 2 段/带，共 6 段
    targets = _rect(128, 20, x0=100, z0=200)
    regs = plan_strip_regions(targets, band_width=8, segment_length=64, walk_axis="auto")
    assert len(regs) == 6
    # 严格互斥无重复无遗漏
    all_keys = [(t["x"], t["y"], t["z"]) for r in regs for t in r.targets]
    assert len(all_keys) == len(targets)
    assert len(set(all_keys)) == len(targets)
    # 奇数带正向、偶数带反向（S 型首尾相接）
    assert [r.direction for r in regs] == [1, 1, -1, -1, 1, 1]
    assert regs[0].x0 == 100 and regs[1].x0 == 164
    assert regs[2].x0 == 164 and regs[3].x0 == 100
    assert all(r.walk_axis == "x" and r.band_axis == "z" for r in regs)


def test_plan_strip_regions_from_db_matches_memory(tmp_path):
    db_path = tmp_path / "strip_band.db"
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    try:
        targets = _rect(100, 19, x0=0, z0=-10, color="minecraft:red_concrete")
        rows = [
            {"task_id": "tb", "x": t["x"], "y": t["y"], "z": t["z"], "expected_block": t["block"]}
            for t in targets
        ]
        # 追加 air 行确认过滤口径一致
        rows.append({"task_id": "tb", "x": 500, "y": 64, "z": 500, "expected_block": "minecraft:air"})
        db.execute(_m.MapArtBlockState.__table__.insert(), rows)
        db.commit()

        mem_regs = plan_strip_regions(targets, band_width=8, segment_length=40, walk_axis="auto")
        db_regs = plan_strip_regions_from_db(db, "tb", band_width=8, segment_length=40, walk_axis="auto")
        assert len(db_regs) == len(mem_regs)
        for mr, dr in zip(mem_regs, db_regs):
            assert (dr.index, dr.x0, dr.x1, dr.z0, dr.z1) == (mr.index, mr.x0, mr.x1, mr.z0, mr.z1)
            assert (dr.walk_axis, dr.band_axis, dr.direction, dr.band_center) == (
                mr.walk_axis, mr.band_axis, mr.direction, mr.band_center
            )
            assert Counter(dr.need) == Counter(mr.need)
            assert dr.slots == mr.slots
            assert dr.batches == mr.batches
    finally:
        db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_sweeper_strip_band_mode_passes_direction_and_completes():
    targets = _rect(100, 16, x0=100, z0=200)
    client = _StripBandFakeClient(targets)
    coord = MapArtSweeperCoordinator(
        task_id="t-sb", task=_Task(), targets=targets,
        bot_id="mf-001", bot_name="MapBot", client=client,
        auto_advance=False, poll_ms=80, move_interval_ms=700, persist=False,
        sleep=lambda s: asyncio.sleep(0), path_mode="strip_band",
    )
    coord._strip_band_width = 8
    coord._strip_segment_length = 50
    # 验证自适应驻留不再是 0.0 死代码
    assert coord._region_hold_max > 0.0
    await coord.start({})
    await asyncio.wait_for(coord._run_task, timeout=20)
    assert len(client.placed) == len(targets)
    assert len(coord._regions) == 4  # 2 带 × 2 段
    assert [c["stripStartDirection"] for c in client.loaded_configs] == [1, 1, -1, -1]
    assert all(c["stripBandAxis"] == "z" for c in client.loaded_configs)
    assert coord._final_status == "completed"


@pytest.mark.asyncio
async def test_strip_residual_pass_restores_pattern_and_interval():
    targets = _rect(8, 8, x0=0, z0=0)
    client = _StripBandFakeClient(targets)
    coord = MapArtSweeperCoordinator(
        task_id="t-res-restore", task=_Task(), targets=targets,
        bot_id="mf-001", bot_name="MapBot", client=client,
        auto_advance=False, poll_ms=80, move_interval_ms=900, persist=False,
        sleep=lambda s: asyncio.sleep(0), path_mode="strip_band",
    )
    coord._region_pattern = "greedy"
    coord.move_interval_ms = 900
    coord._build_strip_regions()
    reg = coord._regions[0]
    await coord._strip_residual_pass(reg, [targets[0]])
    assert coord._region_pattern == "greedy"
    assert coord.move_interval_ms == 900
