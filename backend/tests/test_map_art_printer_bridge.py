"""test_map_art_printer_bridge.py — 地图画→打印机承接层（方案B）确定性单测。

覆盖：
  1. build_targets：MapArtBlockState（世界坐标）→ printer targets（坐标不变、state 拆分、跳过 air）。
  2. printer_status_to_build_payload：进度桥接口径（placed=done；rate 扣 done_baseline；
     eta=remaining/本轮速率；elapsed<=0 不产生除零/NaN）。
  3. MapArtSweeperCoordinator：Python 前沿爬行能把单层平地「边放边踩」建完（真实世界由
     FakeClient 模拟「引擎放置范围内目标」）。

不依赖真实 MC 服务器 / Node 引擎（纯 Python 确定性）。
"""
from __future__ import annotations

import asyncio
import math

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.core.map_art_printer_bridge import (
    build_targets,
    printer_status_to_build_payload,
    MapArtSweeperCoordinator,
    default_engine_config,
)


# ───────────────────────── 1) build_targets ─────────────────────────
def test_build_targets_from_db():
    # 独立 sqlite 内存库，只建本次用到的表（FK 不强制）
    from vmtools_next.data.db import Base
    import vmtools_next.data.models.build_map_art as _m  # noqa: F401  (注册表)

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    try:
        rows = [
            {"task_id": "t1", "x": 100, "y": 64, "z": 200, "expected_block": "minecraft:white_wool"},
            {"task_id": "t1", "x": 101, "y": 64, "z": 200,
             "expected_block": "minecraft:oak_stairs[facing=north,half=bottom]"},
            {"task_id": "t1", "x": 102, "y": 64, "z": 200, "expected_block": "minecraft:air"},
        ]
        db.execute(_m.MapArtBlockState.__table__.insert(), rows)
        db.commit()

        targets = build_targets(db, "t1")
        assert len(targets) == 2, "air 应被跳过"
        by_x = {t["x"]: t for t in targets}
        assert by_x[100]["block"] == "minecraft:white_wool"
        assert by_x[100]["y"] == 64 and by_x[100]["z"] == 200
        assert "state" not in by_x[100]
        # 楼梯 state 子集透传
        assert by_x[101]["block"] == "minecraft:oak_stairs"
        assert by_x[101]["state"] == {"facing": "north", "half": "bottom"}
    finally:
        db.close()


# ───────────────────────── 2) 进度桥接 ─────────────────────────
class _Task:
    task_id = "t1"
    total_blocks = 64


def test_payload_baseline_and_eta():
    st = {"state": "running", "total": 64, "done": 20, "remaining": 44, "elapsedSec": 100.0}
    p = printer_status_to_build_payload(_Task(), st, done_baseline=4, bot_id="mf-001", bot_name="MapBot")
    # placed 用真实 done（进度条如实）
    assert p["placed_blocks"] == 20
    assert p["total_blocks"] == 64
    # 速率扣基线：新增 16 块 / (100/60 min) = 9.6 块/分
    assert abs(p["net_rate"] - 9.6) < 0.2, p["net_rate"]
    # eta = remaining / 本轮速率 = 44 / (16/100) = 275s
    assert abs(p["eta_sec"] - 275.0) < 1.0, p["eta_sec"]
    assert p["net_eta"] == p["eta_sec"]
    assert p["build_mode"] == "printer"
    assert p["bots"][0]["placed"] == 20
    assert p["bots"][0]["blocks_placed"] == 20
    # 状态映射：reconciling→running 等
    assert printer_status_to_build_payload(_Task(), {**st, "state": "reconciling"})["status"] == "running"
    assert printer_status_to_build_payload(_Task(), {**st, "state": "stopped"})["status"] == "cancelled"


def test_payload_zero_elapsed_no_nan():
    st = {"state": "running", "total": 64, "done": 0, "remaining": 64, "elapsedSec": 0}
    p = printer_status_to_build_payload(_Task(), st, done_baseline=0)
    assert p["net_rate"] == 0.0
    assert p["eta_sec"] == 0.0
    assert not math.isnan(p["net_rate"]) and not math.isnan(p["eta_sec"])


def test_payload_resume_not_inflated():
    """断点续建：done 含大量基线时，速率不应虚高（C1 修复验证）。"""
    st = {"state": "running", "total": 1000, "done": 900, "remaining": 100, "elapsedSec": 60.0}
    p = printer_status_to_build_payload(_Task(), st, done_baseline=880)  # 本轮仅新增 20
    # 新增 20 / 1min = 20 块/分（而不是 900/分）
    assert abs(p["net_rate"] - 20.0) < 0.5, p["net_rate"]
    assert p["placed_blocks"] == 900  # 进度条仍显示真实 900


# ───────────────────────── 3) 前沿爬行协调器 ─────────────────────────
class FakeClient:
    """模拟 bot + 理想引擎：move_to 后引擎把「交互半径内」的目标变为实体。"""

    def __init__(self, targets, start, rng=4, y_ground=63):
        self.targets = targets
        self.target_keys = {(t["x"], t["y"], t["z"]) for t in targets}
        self.placed: set = set()
        self.pos = list(start)
        self.rng = rng
        self.y_ground = y_ground
        self.moves = []
        xs = [t["x"] for t in targets]; zs = [t["z"] for t in targets]
        self.minx, self.maxx = min(xs), max(xs)
        self.minz, self.maxz = min(zs), max(zs)

    def _world_name(self, x, y, z):
        if (x, y, z) in self.placed:
            return "stone"
        # 北/外侧地面：y==y_ground 覆盖建造区外扩一圈
        if y == self.y_ground and (self.minx - 2) <= x <= (self.maxx + 2) and (self.minz - 2) <= z <= (self.maxz + 2):
            return "stone"
        return "air"

    async def get_world_block_at(self, x, y, z):
        name = self._world_name(x, y, z)
        return {"success": True, "exists": name != "air", "name": name}

    async def get_player_state(self):
        return {"success": True, "location": {"x": self.pos[0], "y": self.pos[1], "z": self.pos[2]}, "health": 20}

    def _place_in_range(self):
        px, py, pz = self.pos
        for t in self.targets:
            if (t["x"], t["y"], t["z"]) in self.placed:
                continue
            d = math.sqrt((px + 0.5 - t["x"] - 0.5) ** 2 + (py + 0.5 - t["y"] - 0.5) ** 2 + (pz + 0.5 - t["z"] - 0.5) ** 2)
            if d <= self.rng and (int(px), int(py), int(pz)) != (t["x"], t["y"], t["z"]):
                self.placed.add((t["x"], t["y"], t["z"]))

    async def move_to(self, x, y, z, max_offset=0, timeout_ms=8000):
        self.moves.append((x, y, z))
        self.pos = [x, y, z]
        self._place_in_range()
        return {"success": True}

    async def send_chat(self, msg):
        return {"success": True}

    async def printer_status(self):
        total = len(self.targets)
        done = len(self.placed)
        return {"success": True, "status": {
            "state": "completed" if done >= total else "running",
            "total": total, "done": done, "remaining": max(0, total - done),
        }}

    async def printer_pause(self):
        return {"success": True}

    async def printer_resume(self):
        return {"success": True}

    async def printer_stop(self):
        return {"success": True}


def _flat_targets(w, h, y=64, x0=0, z0=0):
    out = []
    for x in range(x0, x0 + w):
        for z in range(z0, z0 + h):
            out.append({"x": x, "y": y, "z": z, "block": "stone", "item": "minecraft:stone"})
    return out


@pytest.mark.asyncio
async def test_sweeper_crawls_and_completes_flat_plane():
    targets = _flat_targets(6, 6)
    client = FakeClient(targets, start=(0, 64, -1))
    sleep = lambda s: asyncio.sleep(0)  # 快进
    coord = MapArtSweeperCoordinator(
        task_id="t-flat", task=_Task(), targets=targets,
        bot_id="mf-001", bot_name="MapBot", client=client,
        auto_advance=False, poll_ms=120, move_interval_ms=0, persist=False, sleep=sleep,
        region_mode=False,
    )
    await coord.start({})
    try:
        await asyncio.wait_for(coord._run_task, timeout=10)
    except asyncio.TimeoutError:
        pytest.fail(f"爬行未在超时内完成：placed={len(client.placed)}/{len(targets)}")
    assert len(client.placed) == len(targets), f"应全部建成：{len(client.placed)}/{len(targets)}"
    assert len(client.moves) >= 1
    assert coord._completed is True
    assert coord._final_status == "completed"


@pytest.mark.asyncio
async def test_sweeper_stop():
    targets = _flat_targets(4, 4)
    client = FakeClient(targets, start=(0, 64, -1))
    coord = MapArtSweeperCoordinator(
        task_id="t-stop", task=_Task(), targets=targets,
        bot_id="mf-001", bot_name="MapBot", client=client,
        auto_advance=False, poll_ms=120, move_interval_ms=0, persist=False,
        sleep=lambda s: asyncio.sleep(0), region_mode=False,
    )
    await coord.start({})
    await coord.stop()
    assert coord._completed is True
    assert coord._final_status == "cancelled"


def test_default_engine_config_keys():
    cfg = default_engine_config()
    for k in ("range", "blocksPerTick", "verify", "autoAdvance", "reconcileOnStart"):
        assert k in cfg


@pytest.mark.asyncio
async def test_find_frontier_skips_near_done_reaches_far():
    """回归：近处大量已完成目标不应遮蔽远处未完成目标（16×16 停机根因）。"""
    # 近处 30 个目标（全部预置为已完成）+ 远处 1 个未完成目标
    near = [{"x": x, "y": 64, "z": 0, "block": "stone", "item": "minecraft:stone"} for x in range(0, 30)]
    far = [{"x": 30, "y": 64, "z": 0, "block": "stone", "item": "minecraft:stone"}]
    targets = near + far
    client = FakeClient(targets, start=(0, 64, -1))
    for t in near:  # 近处全部已完成
        client.placed.add((t["x"], t["y"], t["z"]))
    coord = MapArtSweeperCoordinator(
        task_id="t-frontier", task=_Task(), targets=targets,
        bot_id="mf-001", bot_name="MapBot", client=client,
        auto_advance=False, poll_ms=120, move_interval_ms=0, persist=False,
        sleep=lambda s: asyncio.sleep(0),
    )
    stand, target = await coord._find_frontier((0.0, 64.0, -1.0))
    assert target is not None, "近处全完成时不应误判无前沿"
    assert target["x"] == 30, f"应找到远处未完成目标 (30,64,0)，实际 {target}"
    assert stand is not None
    # 已完成的近处目标应进入 done 缓存
    assert (0, 64, 0) in coord._done_cache


# ───────────────────────── QA 复审修复回归 ─────────────────────────
class _StatusClient(FakeClient):
    """可注入任意 printer_status 的假客户端（用于 S1/M2 场景）。"""
    def __init__(self, targets, start, fixed):
        super().__init__(targets, start)
        self._fixed = fixed

    async def printer_status(self):
        return {"success": True, "status": dict(self._fixed)}


@pytest.mark.asyncio
async def test_S1_no_fake_complete_when_failed():
    """S1：引擎 remaining==0 但有 failed 时，绝不得判 completed，也不得 placed=total。"""
    targets = [{"x": i, "y": 64, "z": 0, "block": "stone", "item": "minecraft:stone"} for i in range(4)]
    # 仅放了 2 块（world 真值），另 2 块被占/失败；引擎报 completed + remaining=0 + failed=1
    fixed = {"state": "completed", "total": 4, "done": 2, "remaining": 0, "failed": 1, "skipped": 0}
    client = _StatusClient(targets, start=(0, 64, -1), fixed=fixed)
    client.placed = {(0, 64, 0), (1, 64, 0)}  # 只有 2 块真实存在
    coord = MapArtSweeperCoordinator(
        task_id="tS1", task=_Task(), targets=targets, bot_id="b", bot_name="b",
        client=client, auto_advance=False, persist=False, sleep=lambda s: asyncio.sleep(0))
    await coord._finalize(final_status="completed", reason="引擎报完成")
    assert coord._final_status == "failed", f"有 failed 不得判 completed，实际 {coord._final_status}"
    p = coord.live_progress()
    assert p["placed_blocks"] == 2, f"placed 必须用真实已放(2)，不得写 total(4)，实际 {p['placed_blocks']}"
    assert p["placed_blocks"] != p["total_blocks"]


@pytest.mark.asyncio
async def test_S1_finalize_complete_only_when_truly_all():
    """S1 正向：真实全部已放且无 failed 时才判 completed、placed=total。"""
    targets = [{"x": i, "y": 64, "z": 0, "block": "stone", "item": "minecraft:stone"} for i in range(4)]
    fixed = {"state": "completed", "total": 4, "done": 4, "remaining": 0, "failed": 0, "skipped": 0}
    client = _StatusClient(targets, start=(0, 64, -1), fixed=fixed)
    client.placed = {(t["x"], 64, 0) for t in targets}
    coord = MapArtSweeperCoordinator(
        task_id="tS1ok", task=_Task(), targets=targets, bot_id="b", bot_name="b",
        client=client, auto_advance=False, persist=False, sleep=lambda s: asyncio.sleep(0))
    await coord._finalize(final_status="completed")
    assert coord._final_status == "completed"
    assert coord.live_progress()["placed_blocks"] == 4


@pytest.mark.asyncio
async def test_M2_stall_timeout_fails():
    """M2：done 长期不增长 → 停滞超时升级 failed，不再无限 running。"""
    targets = [{"x": i, "y": 64, "z": 0, "block": "stone", "item": "minecraft:stone"} for i in range(4)]
    fixed = {"state": "running", "total": 4, "done": 0, "remaining": 4, "failed": 0, "skipped": 0}
    client = _StatusClient(targets, start=(0, 64, -1), fixed=fixed)
    coord = MapArtSweeperCoordinator(
        task_id="tM2", task=_Task(), targets=targets, bot_id="b", bot_name="b",
        client=client, auto_advance=False, persist=False,
        stall_timeout_s=0.05, sleep=lambda s: asyncio.sleep(0))
    await coord.start({})
    try:
        await asyncio.wait_for(coord._run_task, timeout=5)
    except asyncio.TimeoutError:
        pytest.fail("停滞超时未触发，任务仍在 running（M2 未修好）")
    assert coord._final_status == "failed"


@pytest.mark.asyncio
async def test_A12_total_uses_targets_len():
    """A12：total 口径用真实 targets 数（过滤 air 后），不因 DB parser 计数偏大而到不了 100%。"""
    class _T2:
        task_id = "tA12"; total_blocks = 999  # DB 口径偏大
    targets = [{"x": i, "y": 64, "z": 0, "block": "stone", "item": "minecraft:stone"} for i in range(5)]
    client = FakeClient(targets, start=(0, 64, -1))
    coord = MapArtSweeperCoordinator(
        task_id="tA12", task=_T2(), targets=targets, bot_id="b", bot_name="b",
        client=client, persist=False, sleep=lambda s: asyncio.sleep(0))
    assert coord.total_blocks == 5


def test_M5_rebuild_assignments_printer_full_region():
    """M5：printer 模式重建 assignment 应整图全量（非 strip 分区）。"""
    from vmtools_next.data.db import Base
    import vmtools_next.data.models.build_map_art as _m
    from vmtools_next.api.routers.build_map_art import _rebuild_assignments
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine); db = Session()
    try:
        task = _m.MapArtTask(task_id="tM5", name="x", projection_file_path="p",
                             projection_size_x=16, projection_size_z=16, build_mode="printer",
                             total_blocks=256)
        db.add(task); db.flush()
        db.add(_m.MapArtBotAssignment(task_id="tM5", bot_id="b1", region_x_start=0, region_x_end=3))
        db.add(_m.MapArtBotAssignment(task_id="tM5", bot_id="b2", region_x_start=4, region_x_end=7))
        db.commit()
        _rebuild_assignments(task, db)
        db.commit()
        rows = db.query(_m.MapArtBotAssignment).filter(_m.MapArtBotAssignment.task_id == "tM5").all()
        assert rows, "应有 assignment"
        for r in rows:
            assert r.region_x_start == 0 and r.region_x_end == 15, f"printer 应整图全量，实际 {r.region_x_start}..{r.region_x_end}"
            assert r.region_z_start == 0 and r.region_z_end == 15
            assert r.blocks_total == 256
    finally:
        db.close()


# ───────────────────────── 需求 A/D：分区 + 蛇形覆盖单测 ─────────────────────────
@pytest.mark.asyncio
async def test_sweeper_region_mode_completes_flat_plane():
    """分区模式（Regionsa 蛇形）应把单层平地建完，且 move_to 次数显著少于逐目标。"""
    targets = _flat_targets(10, 10)  # 100 目标，单区（region_size=32）
    client = FakeClient(targets, start=(0, 64, -1), rng=4)
    coord = MapArtSweeperCoordinator(
        task_id="t-region", task=_Task(), targets=targets,
        bot_id="mf-001", bot_name="MapBot", client=client,
        auto_advance=False, poll_ms=100, move_interval_ms=0, persist=False,
        sleep=lambda s: asyncio.sleep(0), region_mode=True, region_size=32,
    )
    await coord.start({})
    import asyncio as _a
    try:
        await _a.wait_for(coord._run_task, timeout=20)
    except _a.TimeoutError:
        pytest.fail(f"分区模式未完成：placed={len(client.placed)}/{len(targets)}")
    assert len(client.placed) == len(targets), f"应全部建成：{len(client.placed)}/{len(targets)}"
    assert coord._completed is True
    # 分区模式应有 move_to 但远少于逐目标 100 次
    assert 0 < len(client.moves) < len(targets), f"move_to 应少于目标数，实际 {len(client.moves)}"


@pytest.mark.asyncio
async def test_find_frontier_region_snake_order():
    """小区内前沿应按蛇形顺序选目标（行 z 升序，偶数行 x 升序）。"""
    targets = _flat_targets(6, 4)  # x 0..5, z 0..3
    client = FakeClient(targets, start=(-1, 64, 0))
    coord = MapArtSweeperCoordinator(
        task_id="t-snake", task=_Task(), targets=targets, bot_id="b", bot_name="b",
        client=client, auto_advance=False, persist=False, sleep=lambda s: asyncio.sleep(0),
        region_mode=True, region_size=32,
    )
    coord._build_regions()
    reg = coord._regions[0]
    # 第一个可放目标应是蛇形首位（z=0 行最左且离起点最近）
    stand, target = await coord._find_frontier_region(reg, (-1.0, 64.0, 0.0))
    assert target is not None
    assert target["z"] == 0, f"蛇形应先走 z=0 行，实际 z={target['z']}"


# ───────────────────────── strip_sweep 逐区接入（方案①）单测 ─────────────────────────
class StripFakeClient(FakeClient):
    """模拟「每次 printer_load_job+printer_start 立即把本区目标全部放好」的引擎。

    用于确定性验证 strip_sweep 逐区协调逻辑：是否按小区切分、逐区下发、进度累计、
    终态以世界真值判定完成——不验证 Node 引擎内部条带几何（那由真机/探针覆盖）。
    """

    def __init__(self, targets, start, rng=4, y_ground=63):
        super().__init__(targets, start, rng=rng, y_ground=y_ground)
        self.jobs = []             # 每次 load 的 target 数（用于断言分区）
        self._job_targets = []
        self._job_done = 0

    async def printer_load_job(self, targets=None, name=None, begin=False,
                               append=False, commit=True, config=None):
        self._job_targets = list(targets or [])
        self._job_done = 0
        self.jobs.append(len(self._job_targets))
        return {"success": True, "loaded": True, "staged": False}

    async def printer_start(self, config=None):
        for t in self._job_targets:
            self.placed.add((t["x"], t["y"], t["z"]))
        self._job_done = len(self._job_targets)
        return {"success": True, "status": {"state": "running"}}

    async def printer_unload(self):
        self._job_targets = []
        self._job_done = 0
        return {"success": True}

    async def printer_status(self):
        total = len(self._job_targets)
        done = self._job_done
        return {"success": True, "status": {
            "state": "completed" if done >= total else "running",
            "total": total, "done": done, "remaining": max(0, total - done),
        }}


def test_default_engine_config_strip_keys():
    cfg = default_engine_config()
    assert cfg["stripSweep"] is False  # 默认关闭，不影响现有行为
    for k in ("stripBandAxis", "stripStandOffset", "stripAdvance", "stripMoveTimeoutMs"):
        assert k in cfg


@pytest.mark.asyncio
async def test_sweeper_strip_mode_splits_regions_and_completes():
    """32×32 在 strip_region_size=16 下应切成 4 个小区，逐区下发并全部建成。"""
    targets = _flat_targets(32, 32)  # 1024 目标
    client = StripFakeClient(targets, start=(0, 64, -1))
    coord = MapArtSweeperCoordinator(
        task_id="t-strip32", task=_Task(), targets=targets,
        bot_id="mf-001", bot_name="MapBot", client=client,
        auto_advance=False, poll_ms=80, move_interval_ms=0, persist=False,
        sleep=lambda s: asyncio.sleep(0), region_mode=True,
        path_mode="strip_sweep",
    )
    # 显式设定小区尺寸，避免依赖环境变量
    coord._strip_region_size = 16
    await coord.start({})
    try:
        await asyncio.wait_for(coord._run_task, timeout=20)
    except asyncio.TimeoutError:
        pytest.fail(f"strip 逐区未完成：placed={len(client.placed)}/{len(targets)}")
    assert len(client.placed) == len(targets), f"应全部建成 {len(client.placed)}/{len(targets)}"
    # 32×32 按 16 切 → 4 个小区，每区 256 块
    assert len(coord._regions) == 4, f"应切成 4 区，实际 {len(coord._regions)}"
    assert sorted(client.jobs) == [256, 256, 256, 256], client.jobs
    assert coord._completed is True
    assert coord._final_status == "completed", coord._final_status


@pytest.mark.asyncio
async def test_sweeper_strip_mode_single_region_small_map():
    """16×16 在 strip_region_size=16 下为单一小区，逐区逻辑同样建成。"""
    targets = _flat_targets(16, 16)
    client = StripFakeClient(targets, start=(0, 64, -1))
    coord = MapArtSweeperCoordinator(
        task_id="t-strip16", task=_Task(), targets=targets,
        bot_id="mf-001", bot_name="MapBot", client=client,
        auto_advance=False, poll_ms=80, move_interval_ms=0, persist=False,
        sleep=lambda s: asyncio.sleep(0), region_mode=True,
        path_mode="strip_sweep",
    )
    coord._strip_region_size = 16
    await coord.start({})
    try:
        await asyncio.wait_for(coord._run_task, timeout=20)
    except asyncio.TimeoutError:
        pytest.fail("strip 单区未完成")
    assert len(client.placed) == len(targets)
    assert len(coord._regions) == 1
    assert coord._final_status == "completed"


# ───────────────────────── 批量世界真值复核（scan_region_blocks）正确性 ─────────────────────────
class ScanFakeClient(FakeClient):
    """在 FakeClient 上增加 scan_region_blocks（模拟一次往返读一片），用于验证批量复核正确性。"""
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.scan_calls = 0

    async def scan_region_blocks(self, x_start, x_end, z_start, z_end, y, max_count=200000):
        self.scan_calls += 1
        blocks = []
        for x in range(min(x_start, x_end), max(x_start, x_end) + 1):
            for z in range(min(z_start, z_end), max(z_start, z_end) + 1):
                blocks.append({"x": x, "z": z, "block": self._world_name(x, y, z)})
        return {"success": True, "count": len(blocks), "blocks": blocks}


@pytest.mark.asyncio
async def test_batched_verify_matches_per_block():
    """批量 scan 复核应与逐格读得到一致的「真实已放」集合，且只发起 1 次往返。"""
    targets = _flat_targets(8, 8)
    client = ScanFakeClient(targets, start=(0, 64, -1))
    # 预置一半为已放
    for i, t in enumerate(targets):
        if i % 2 == 0:
            client.placed.add((t["x"], t["y"], t["z"]))
    coord = MapArtSweeperCoordinator(
        task_id="t-batch", task=_Task(), targets=targets, bot_id="b", bot_name="b",
        client=client, auto_advance=False, persist=False, sleep=lambda s: asyncio.sleep(0),
        region_mode=True, region_size=32,
    )
    coord._build_regions()
    reg = coord._regions[0]
    unplaced_batch = await coord._region_unplaced(reg)
    # 逐格复核（绕过批量）
    per_block = []
    coord._done_cache = set()
    for t in reg.targets:
        cur = client._world_name(t["x"], t["y"], t["z"])
        if not coord._matches(t, cur):
            per_block.append((t["x"], t["y"], t["z"]))
    assert {(t["x"], t["y"], t["z"]) for t in unplaced_batch} == set(per_block)
    assert client.scan_calls >= 1, "应调用批量 scan"

    # _scan_world_placed 批量路径
    coord._done_cache = set()
    placed = await coord._scan_world_placed()
    assert placed == set(client.placed), f"批量复核结果应与真实已放一致：{len(placed)} vs {len(client.placed)}"


# ───────────────────────── 多 bot strip 协同（task-10）单测 ─────────────────────────
class MultiFakeClient:
    """多 bot 单测用假客户端：共享同一「服务器世界」world 集合；printer_start 即时把本区目标写入世界。

    fail=True 的 bot 永远放不上（模拟掉线/失败）→ 用于验证「未完成小区重分配」。
    """
    def __init__(self, world, fail=False):
        self.world = world            # 共享 set[(x,y,z)]
        self.fail = fail
        self.is_connected = (not fail)   # fail=True 模拟掉线（连接断开）
        self.job = []

    async def printer_unload(self):
        self.job = []

    async def printer_load_job(self, targets=None, **kw):
        self.job = list(targets or [])
        return {"success": True}

    async def printer_start(self, config=None):
        if not self.fail:
            for t in self.job:
                self.world.add((t["x"], t["y"], t["z"]))
        return {"success": True}

    async def printer_status(self):
        total = len(self.job)
        done = 0 if self.fail else sum(1 for t in self.job if (t["x"], t["y"], t["z"]) in self.world)
        state = "failed" if self.fail else ("completed" if total and done >= total else "running")
        return {"success": True, "status": {"state": state, "total": total, "done": done,
                                            "remaining": max(0, total - done)}}

    async def printer_pause(self): return {"success": True}
    async def printer_resume(self): return {"success": True}
    async def printer_stop(self): return {"success": True}
    async def send_chat(self, m): return {"success": True}

    async def scan_region_blocks(self, x_start, x_end, z_start, z_end, y, max_count=200000):
        blocks = []
        for x in range(min(x_start, x_end), max(x_start, x_end) + 1):
            for z in range(min(z_start, z_end), max(z_start, z_end) + 1):
                blocks.append({"x": x, "z": z, "block": "stone" if (x, y, z) in self.world else "air"})
        return {"success": True, "count": len(blocks), "blocks": blocks}

    async def get_world_block_at(self, x, y, z):
        present = (x, y, z) in self.world
        return {"success": True, "exists": present, "name": "stone" if present else "air"}


def _mb_targets(n):
    from vmtools_next.core.map_art_printer_bridge import MapArtMultiStripCoordinator  # noqa: F401
    return _flat_targets(n, n)


@pytest.mark.asyncio
async def test_multibot_strip_disjoint_and_complete():
    """K=2 分 4 区（32×32）：各区只有一个 bot 建造（互不相交），聚合完成、世界真值 100%。"""
    from vmtools_next.core.map_art_printer_bridge import MapArtMultiStripCoordinator
    targets = _flat_targets(32, 32)
    world = set()
    clients = [MultiFakeClient(world), MultiFakeClient(world)]
    workers = [{"bot_id": f"b{i}", "bot_name": f"b{i}", "client": clients[i]} for i in range(2)]
    coord = MapArtMultiStripCoordinator(
        task_id="t-mb", task=_Task(), targets=targets, workers=workers, region_size=16,
        poll_ms=50, persist=False, sleep=lambda s: asyncio.sleep(0))
    await coord.start({})
    try:
        await asyncio.wait_for(coord._run_task, timeout=30)
    except asyncio.TimeoutError:
        pytest.fail("多bot 未完成")
    assert len(coord._regions) == 4, f"应切 4 区，实际 {len(coord._regions)}"
    assert len(world) == 1024, f"世界应满 1024，实际 {len(world)}"
    # 互不相交：每个区的全部目标只由一个 bot（其世界贡献可归属）——这里校验每区都在 world 中且区域互不重叠
    all_cells = set()
    for reg in coord._regions:
        cells = {(t["x"], t["y"], t["z"]) for t in reg.targets}
        assert not (all_cells & cells), f"区#{reg.index} 与其它区重叠"
        all_cells |= cells
        assert cells <= world, f"区#{reg.index} 未全部建成"
    assert coord._final_status == "completed", coord._final_status


@pytest.mark.asyncio
async def test_multibot_strip_drop_reassign():
    """一个 bot 全程失败/掉线 → 其未完成小区重分配给在线 bot，最终仍 100%。"""
    from vmtools_next.core.map_art_printer_bridge import MapArtMultiStripCoordinator
    targets = _flat_targets(32, 32)
    world = set()
    clients = [MultiFakeClient(world, fail=True), MultiFakeClient(world)]
    workers = [{"bot_id": f"b{i}", "bot_name": f"b{i}", "client": clients[i]} for i in range(2)]
    coord = MapArtMultiStripCoordinator(
        task_id="t-mb-drop", task=_Task(), targets=targets, workers=workers, region_size=16,
        poll_ms=50, persist=False, sleep=lambda s: asyncio.sleep(0))
    await coord.start({})
    try:
        await asyncio.wait_for(coord._run_task, timeout=30)
    except asyncio.TimeoutError:
        pytest.fail(f"掉线重分配未完成：{len(world)}/1024")
    assert len(world) == 1024, f"在线 bot 应补全 1024，实际 {len(world)}"
    assert coord._final_status == "completed", coord._final_status


# ───────────────────────── 2026-12-12：单bot R3 开关 + /ehomes 复位（无 /tp） ─────────────────────────
class _RecordingClient(FakeClient):
    """记录 send_chat / move_to 的 FakeClient，用于验证复位指令。"""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.chats = []

    async def send_chat(self, msg):
        self.chats.append(msg)
        return {"success": True}


@pytest.mark.asyncio
async def test_strip_reset_mode_default_ehomes_and_override():
    """默认复位方式=ehomes（芒果无 /tp）；任务级 supply_config.strip_reset_mode 可覆盖。"""
    targets = _flat_targets(8, 8)
    coord = MapArtSweeperCoordinator(
        task_id="t-rm", task=_Task(), targets=targets,
        bot_id="b", bot_name="B", client=_RecordingClient(targets, start=(0, 64, -1)),
        auto_advance=False, poll_ms=80, move_interval_ms=0, persist=False,
        sleep=lambda s: asyncio.sleep(0), region_mode=True,
        path_mode="strip_sweep", supply_config={},
    )
    assert coord._strip_reset_mode == "ehomes"

    coord2 = MapArtSweeperCoordinator(
        task_id="t-rm2", task=_Task(), targets=targets,
        bot_id="b", bot_name="B", client=_RecordingClient(targets, start=(0, 64, -1)),
        auto_advance=False, poll_ms=80, move_interval_ms=0, persist=False,
        sleep=lambda s: asyncio.sleep(0), region_mode=True,
        path_mode="strip_sweep", supply_config={"strip_reset_mode": "tp"},
    )
    assert coord2._strip_reset_mode == "tp"


@pytest.mark.asyncio
async def test_strip_save_anchor_and_region_reset_ehomes():
    """建开始时 /esethomes dth 存锚点；区复位 /ehomes dth 后寻路到本区西缘。"""
    targets = _flat_targets(8, 8)
    client = _RecordingClient(targets, start=(0, 64, -1))
    coord = MapArtSweeperCoordinator(
        task_id="t-anchor", task=_Task(), targets=targets,
        bot_id="b", bot_name="B", client=client,
        auto_advance=False, poll_ms=80, move_interval_ms=0, persist=False,
        sleep=lambda s: asyncio.sleep(0), region_mode=True,
        path_mode="strip_sweep",
        supply_config={"save": "/esethomes dth", "return": "/ehomes dth"},
    )
    coord._strip_region_size = 16
    coord._build_strip_regions()
    assert coord._regions, "应切出至少一个小区"

    await coord._strip_save_anchor()
    assert coord._strip_anchor_saved is True
    assert "/esethomes dth" in client.chats

    reg = coord._regions[0]
    # 2026-12-13：把 bot 放到远离建造区的位置，强制走「传送复位」分支（近距会走直连快路径）
    client.pos = [9999.0, 64.0, 9999.0]
    client.chats.clear()
    client.moves.clear()
    await coord._strip_region_reset(reg)
    assert "/ehomes dth" in client.chats, f"远离建造区时复位应使用 /ehomes dth，实际 {client.chats}"
    assert client.moves, "复位后应发起前往本区西缘的 move_to"
    # 目标西缘 x0-2
    moved_x = client.moves[-1][0]
    assert moved_x == int(getattr(reg, "x0", 0)) - 2


@pytest.mark.asyncio
async def test_strip_region_reset_direct_move_when_near():
    """2026-12-13 提速：bot 已在建造区且距本区起点很近时，直接寻路、跳过 /ehomes 传送复位。"""
    targets = _flat_targets(8, 8)
    client = _RecordingClient(targets, start=(0, 64, -1))
    coord = MapArtSweeperCoordinator(
        task_id="t-near", task=_Task(), targets=targets,
        bot_id="b", bot_name="B", client=client,
        auto_advance=False, poll_ms=80, move_interval_ms=0, persist=False,
        sleep=lambda s: asyncio.sleep(0), region_mode=True,
        path_mode="strip_sweep",
        supply_config={"save": "/esethomes dth", "return": "/ehomes dth"},
    )
    coord._strip_region_size = 16
    coord._build_strip_regions()
    await coord._strip_save_anchor()
    reg = coord._regions[0]
    # 锚点保存后 bot 已在建造区西侧暂存点，距本区起点很近 → 应走直连快路径（不传回 dth）
    client.chats.clear()
    client.moves.clear()
    await coord._strip_region_reset(reg)
    assert client.moves, "近距复位应直接发起 move_to"
    assert client.moves[-1][0] == int(getattr(reg, "x0", 0)) - 2


def test_parse_supply_config_carries_path_mode():
    """任务级 supply_config 的 path_mode / strip_reset_mode 应被解析保留。"""
    try:
        from vmtools_next.api.routers.build_map_art import _parse_supply_config
    except Exception as exc:  # 依赖较重时跳过（不阻断核心单测）
        pytest.skip(f"router import 不可用：{exc}")
    import json as _json
    cfg = _parse_supply_config(_json.dumps({"path_mode": "strip_sweep", "strip_reset_mode": "ehomes"}))
    assert cfg["path_mode"] == "strip_sweep"
    assert cfg["strip_reset_mode"] == "ehomes"
    # 缺省回退空串（= 跟随全局默认 region）
    cfg2 = _parse_supply_config(_json.dumps({}))
    assert cfg2["path_mode"] == ""
    assert cfg2["strip_reset_mode"] == ""


@pytest.mark.asyncio
async def test_return_to_work_position_uses_ehomes_dth_after_death():
    """2026-12-13：死亡重生后用「返回工作位置」指令 /ehomes dth 复位并校验到位。"""
    targets = _flat_targets(8, 8)
    client = _RecordingClient(targets, start=(9999.0, 64.0, 9999.0))

    async def _send(msg):
        client.chats.append(msg)
        if str(msg).strip() == "/ehomes dth":
            client.pos = [3.5, 64.0, 3.5]   # 传送后落到建造区内
        return {"success": True}

    client.send_chat = _send
    coord = MapArtSweeperCoordinator(
        task_id="t-return", task=_Task(), targets=targets,
        bot_id="b", bot_name="B", client=client, auto_advance=False, poll_ms=80,
        move_interval_ms=0, persist=False, sleep=lambda s: asyncio.sleep(0),
        region_mode=False, supply_config={"return": "/ehomes dth"},
    )

    async def _noop():
        return None

    coord._refresh_supply_config = _noop
    ok = await coord._return_to_work_position("死亡重生后")
    assert ok is True
    assert "/ehomes dth" in client.chats, f"应发送 /ehomes dth，实际 {client.chats}"


@pytest.mark.asyncio
async def test_recover_after_death_calls_return_to_work_position_first():
    """2026-12-13：死亡恢复流程必须先调用 _return_to_work_position（/ehomes dth 复位）。"""
    targets = _flat_targets(4, 4)
    client = _RecordingClient(targets, start=(5.0, 64.0, 5.0))
    coord = MapArtSweeperCoordinator(
        task_id="t-rec", task=_Task(), targets=targets,
        bot_id="b", bot_name="B", client=client, auto_advance=False, poll_ms=80,
        move_interval_ms=0, persist=False, sleep=lambda s: asyncio.sleep(0),
        region_mode=False, supply_config={"return": "/ehomes dth"},
    )
    calls = []

    async def _wr(timeout_s=60.0):
        return {"online": True, "dim": None, "pos": (5.0, 64.0, 5.0), "health": 20}

    async def _ret(reason=""):
        calls.append(reason)
        return True

    async def _dim(reason=""):
        return True

    async def _area():
        return True

    coord._wait_respawn = _wr
    coord._return_to_work_position = _ret
    coord._ensure_build_dimension = _dim
    coord._ensure_in_area = _area
    await coord._recover_after_death()
    assert calls, "死亡重生后应先调用 _return_to_work_position（/ehomes dth 复位）"
    assert not coord._paused_by_env_guard
