"""test_projection_build_coordinator3d.py — 投影建造 2.0 的 3D 分层协调器确定性单测。

用「假 client」模拟世界（地面 + 已放置目标格）与 printer 引擎：
  - 按 y 升序逐层 printer_load_job（begin=True/append=False/commit=True）→ printer_start
  - 层完成后才推进下一层（每次 load 时累计已放置数递增）
  - allow_scaffold=True 时对 unreachable 目标调 client.scaffold_to 后重试
  - allow_scaffold 默认 False 时，把不可达目标如实写进 report.unreachable

不需要 DB / 路由 / 真实服务器。
"""
from __future__ import annotations

import math

import pytest

from vmtools_next.core.projection_build.coordinator3d import (
    Coordinator3DReport,
    ProjectionBuildCoordinator3D,
)
from vmtools_next.core.projection_build.runner import (
    RUNNERS,
    ProjectionBuildRunner,
    drop_runner,
    get_runner,
)


async def _no_sleep(_seconds: float) -> None:
    """测试用：不真的睡。"""
    return None


class FakePrinter3DClient:
    """假 bot：世界 = y=63 的石质地面（可配范围）+ 已放置目标格 + 脚手架支撑块。

    「引擎」行为：move_to 之后把 loaded 的目标中距离 <= rng 的立即放置。
    """

    def __init__(self, targets, rng=4, ground_y=63,
                 ground_x=(-6, 8), ground_z=(-6, 8)):
        self.targets = [dict(t) for t in targets]
        self.rng = rng
        self.ground_y = ground_y
        self.ground_x = ground_x
        self.ground_z = ground_z

        self.placed: set = set()
        self.scaffold_blocks: set = set()
        self.pos = [0, 64, 5]

        self.loaded_targets: list[dict] = []
        self.state = "idle"
        self.done = 0
        self.total = 0

        # 调用记录
        self.load_calls: list[dict] = []
        self.start_calls: list[dict] = []
        self.moves: list[tuple] = []
        self.scaffold_calls: list[tuple] = []
        self.control_calls: list[str] = []
        self.events: list[tuple] = []

    # ── 世界 ──
    def _world_name(self, x, y, z):
        if (x, y, z) in self.placed:
            return "stone"
        if (x, y, z) in self.scaffold_blocks:
            return "stone"
        if (y == self.ground_y
                and self.ground_x[0] <= x <= self.ground_x[1]
                and self.ground_z[0] <= z <= self.ground_z[1]):
            return "stone"
        return "air"

    async def get_world_block_at(self, x, y, z, **_kw):
        name = self._world_name(x, y, z)
        return {"success": True, "exists": name != "air", "name": name}

    # ── printer 协议 ──
    async def printer_load_job(self, targets=None, name=None, begin=False,
                               append=False, commit=True, config=None, **_kw):
        targets = [dict(t) for t in (targets or [])]
        self.load_calls.append({
            "targets": targets, "name": name, "begin": begin,
            "append": append, "commit": commit, "config": config,
            "placed_before": len(self.placed),
        })
        self.events.append(("load", sorted({t["y"] for t in targets})))
        self.loaded_targets = targets
        self.total = len(targets)
        self.done = 0
        self.state = "loaded"
        return {"success": True}

    async def printer_start(self, config=None, **_kw):
        self.start_calls.append({"config": config})
        self.events.append(("start",))
        self.state = "running"
        self._recount()
        return {"success": True}

    def _recount(self):
        self.done = sum(
            1 for t in self.loaded_targets
            if (t["x"], t["y"], t["z"]) in self.placed)
        if self.state in ("running", "loaded") and self.total > 0 \
                and self.done >= self.total:
            self.state = "completed"

    async def printer_status(self):
        self._recount()
        return {"success": True, "status": {
            "state": self.state, "total": self.total,
            "done": self.done, "remaining": max(0, self.total - self.done),
        }}

    def _place_in_range(self):
        px, py, pz = self.pos
        for t in self.loaded_targets:
            k = (t["x"], t["y"], t["z"])
            if k in self.placed:
                continue
            if k == (px, py, pz):
                continue
            if math.dist((px, py, pz), k) <= self.rng:
                self.placed.add(k)
        self._recount()

    async def move_to(self, x, y, z, max_offset=0, timeout_ms=8000, **_kw):
        self.moves.append((x, y, z))
        self.events.append(("move", (x, y, z)))
        self.pos = [x, y, z]
        self._place_in_range()
        return {"success": True}

    async def scaffold_to(self, x, y, z, timeout_ms=30000, **_kw):
        """假脚手架：在脚下补一块支撑（模拟搭路/搭柱）→ bot 挪过去。"""
        self.scaffold_calls.append((x, y, z))
        self.events.append(("scaffold", (x, y, z)))
        self.scaffold_blocks.add((x, y - 1, z))
        self.pos = [x, y, z]
        self._place_in_range()
        return {"success": True}

    # ── 控制 ──
    async def printer_pause(self):
        self.control_calls.append("pause")
        return {"success": True}

    async def printer_resume(self):
        self.control_calls.append("resume")
        return {"success": True}

    async def printer_stop(self):
        self.control_calls.append("stop")
        return {"success": True}


def _wall_targets() -> list[dict]:
    """3 层 2 列的小墙：y=64/65/66 每层 2 块（x=0,1; z=0）——按 y 升序分层样例。"""
    out = []
    for y in (64, 65, 66):
        for x in (0, 1):
            out.append({"x": x, "y": y, "z": 0, "block": "stone"})
    return out


def _make_coord(client, targets, config=None, **kwargs):
    """默认把 dwell 设 0（不睡）方便确定性快测。"""
    kw = dict(dwell_ms=0, settle_ms=0, max_passes=1, sleep=_no_sleep)
    kw.update(kwargs)
    return ProjectionBuildCoordinator3D(client, targets, range_=4, config=config, **kw)


# ────────────────────────────── 逐层 load → 完成 → 下一层 ──────────────────────────────

@pytest.mark.asyncio
async def test_layers_load_ascending_and_layer_done_advances():
    targets = _wall_targets()
    client = FakePrinter3DClient(targets)
    coord = _make_coord(client, targets, config={"range": 4})
    rep = await coord.run()

    # 报告结构
    assert isinstance(rep, Coordinator3DReport)
    assert rep.total == 6
    assert [l["y"] for l in rep.layers] == [64, 65, 66]
    assert [l["count"] for l in rep.layers] == [2, 2, 2]
    assert all(l["done"] for l in rep.layers)
    assert rep.completed is True
    assert rep.unreachable == []

    # 逐层 printer_load_job：y 升序，且每次都是 begin=True/append=False/commit=True
    ys = [sorted({t["y"] for t in c["targets"]}) for c in client.load_calls]
    assert ys == [[64], [65], [66]]
    for c in client.load_calls:
        assert c["begin"] is True
        assert c["append"] is False
        assert c["commit"] is True
        assert len(c["targets"]) == 2

    # 「层完成才推进下一层」：每次 load 时，累计已放置数 = 0 → 2 → 4
    assert [c["placed_before"] for c in client.load_calls] == [0, 2, 4]
    assert len(client.start_calls) == 3
    assert len(client.placed) == 6

    # 每次 load 之后必须有对应 start（load 与 start 数量一致、顺序上 load 在 start 前）
    assert len(client.start_calls) == len(client.load_calls)
    assert client.events.index(("load", [64])) < client.events.index(("start",))


@pytest.mark.asyncio
async def test_config_passed_to_load_and_start_and_range_from_config():
    targets = _wall_targets()
    client = FakePrinter3DClient(targets)
    cfg = {"range": 4, "allow_scaffold": False, "stair_facing_mode": "stand", "verify": True}
    coord = ProjectionBuildCoordinator3D(
        client, targets, config=cfg, dwell_ms=0, settle_ms=0,
        max_passes=1, sleep=_no_sleep)
    assert coord.range == 4  # range_ 未给 → 读 config["range"]
    rep = await coord.run()
    assert rep.completed is True
    # Lead 补：coordinator 会把 stair_facing_mode 桥接成引擎 camelCase 的 stairFacingMode
    expected_cfg = {**cfg, "stairFacingMode": "stand"}
    assert client.load_calls[0]["config"] == expected_cfg
    assert client.start_calls[0]["config"] == expected_cfg


def test_allow_scaffold_defaults_to_false_and_reads_config():
    client = FakePrinter3DClient([])
    assert ProjectionBuildCoordinator3D(client, []).allow_scaffold is False
    assert ProjectionBuildCoordinator3D(client, [], config={"allow_scaffold": True}).allow_scaffold is True
    assert ProjectionBuildCoordinator3D(client, [], config={"allow_scaffold": False}).allow_scaffold is False


# ────────────────────────────── allow_scaffold 开关 ──────────────────────────────

@pytest.mark.asyncio
async def test_allow_scaffold_triggers_scaffold_to_and_recovers():
    # 悬空目标：周围没有可站立地面 → 无锚点
    targets = [{"x": 100, "y": 90, "z": 100, "block": "stone"}]
    client = FakePrinter3DClient(targets)
    coord = _make_coord(client, targets, config={"allow_scaffold": True, "range": 4})

    rep = await coord.run()

    assert len(client.scaffold_calls) >= 1, "allow_scaffold=True 时应调 scaffold_to"
    assert rep.scaffold_attempts >= 1
    assert rep.scaffold_successes >= 1
    assert rep.completed is True
    assert rep.unreachable == []
    assert len(client.placed) == 1
    assert all(l["done"] for l in rep.layers)


@pytest.mark.asyncio
async def test_no_scaffold_reports_unreachable_without_calling_scaffold():
    targets = [{"x": 100, "y": 90, "z": 100, "block": "stone"}]
    client = FakePrinter3DClient(targets)
    # 不给 allow_scaffold（默认 False）
    coord = _make_coord(client, targets)

    rep = await coord.run()

    assert rep.completed is False
    assert rep.unreachable == [{"x": 100, "y": 90, "z": 100}]
    assert client.scaffold_calls == []
    assert rep.scaffold_attempts == 0
    assert rep.layers[0]["done"] is False
    assert len(client.load_calls) == 1  # 没完成 → 不推进下一层
    assert "未完成" in rep.note or "unreachable" in rep.note


@pytest.mark.asyncio
async def test_allow_scaffold_false_in_config_does_not_call_scaffold():
    targets = [{"x": 100, "y": 90, "z": 100, "block": "stone"}]
    client = FakePrinter3DClient(targets)
    coord = _make_coord(client, targets, config={"allow_scaffold": False})
    rep = await coord.run()
    assert rep.completed is False
    assert client.scaffold_calls == []
    assert len(rep.unreachable) == 1


# ────────────────────────────── 边界 / 回调 ──────────────────────────────

@pytest.mark.asyncio
async def test_empty_targets_completed():
    client = FakePrinter3DClient([])
    coord = _make_coord(client, [], config={})
    rep = await coord.run()
    assert rep.completed is True
    assert rep.total == 0
    assert rep.layers == []
    assert client.load_calls == []


@pytest.mark.asyncio
async def test_on_progress_events_order():
    targets = _wall_targets()
    client = FakePrinter3DClient(targets)
    events: list[dict] = []
    coord = _make_coord(client, targets)
    rep = await coord.run(on_progress=events.append)
    assert rep.completed is True
    types = [e["type"] for e in events]
    assert types.count("layer_start") == 3
    assert types.count("layer_done") == 3
    assert types[-1] == "completed"
    # 层事件按 y 升序
    assert [e["y"] for e in events if e["type"] == "layer_start"] == [64, 65, 66]


# ────────────────────────────── runner（供 router 用） ──────────────────────────────

@pytest.mark.asyncio
async def test_runner_start_runs_coordinator_and_registry():
    targets = _wall_targets()
    client = FakePrinter3DClient(targets)
    runner = ProjectionBuildRunner(
        task_id="task-pb-test-1", targets=targets, config={"range": 4}, client=client)

    res = await runner.start()
    assert res["success"] is True and res["started"] is True

    rep = await runner.task  # 等后台 task 结束
    assert rep.completed is True
    assert runner.state == "completed"
    assert runner.report is rep

    # 注册表：get_runner / drop_runner
    RUNNERS[runner.task_id] = runner
    try:
        assert get_runner("task-pb-test-1") is runner
        assert drop_runner("task-pb-test-1") is runner
        assert get_runner("task-pb-test-1") is None
    finally:
        drop_runner("task-pb-test-1")


@pytest.mark.asyncio
async def test_runner_pause_resume_stop_forward_to_client():
    client = FakePrinter3DClient([])
    runner = ProjectionBuildRunner("task-pb-test-2", [], {}, client)

    assert (await runner.pause())["success"] is True
    assert (await runner.resume())["success"] is True
    assert (await runner.stop())["success"] is True
    assert client.control_calls == ["pause", "resume", "stop"]
    assert runner.state == "stopped"


# ────────────────────────────── Lead 补：stair_facing_mode → stairFacingMode 桥接 ──────────────────────────────

@pytest.mark.asyncio
async def test_snake_case_stair_facing_mode_is_bridged_to_engine_camel_case():
    """任务级 config 的 stair_facing_mode（snake）必须转成引擎选项 stairFacingMode（camel）。

    否则 printer_engine 的 DEFAULT_OPTIONS.stairFacingMode='none' → 楼梯 facing 不精控。
    """
    targets = _wall_targets()
    client = FakePrinter3DClient(targets)
    coord = _make_coord(client, targets, config={
        "range": 4, "stair_facing_mode": "stand", "allow_scaffold": False,
    })
    rep = await coord.run()
    assert rep.completed is True
    assert client.load_calls, "应至少有一次 printer_load_job"
    cfg0 = client.load_calls[0]["config"]
    assert cfg0.get("stairFacingMode") == "stand"
    assert cfg0.get("stair_facing_mode") == "stand"  # 原样保留（无害）

