"""2026-12-20 断点秒跳 + 大范围视野扫描 + 防倒退落库单元测试。

覆盖：
1. store.count_placed_by_region 按世界坐标区间聚合 (placed, total)，过滤 air，切换分区尺寸/模式不错位；
2. store.sync_task_placed_from_db 权威校准 MapArtTask.placed_blocks；
3. _wide_scan_sync_regions 使用 skip_unloaded=True 一次扫完视野内已建区并落库；
4. _run_strip_regions 启动时通过 DB 断点快跳直接跳过已建区（不加载目标、不重置、不重复走）；
5. _sync_db 不会把 MapArtTask.placed_blocks 从高值覆写倒退到低值。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.core.map_art.region_planner import plan_regions, plan_strip_regions
from vmtools_next.core.map_art.store import MapArtStore
from vmtools_next.core.map_art_printer_bridge import MapArtSweeperCoordinator
from vmtools_next.data.db import Base
import vmtools_next.data.models.build_map_art as _m  # noqa: F401


def _make_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'resume.db'}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    return engine, Session


def test_count_placed_by_region_survives_mode_change(tmp_path, monkeypatch):
    engine, Session = _make_db(tmp_path)
    try:
        db = Session()
        db.add(_m.MapArtTask(
            task_id="t-resume", name="r", projection_file_path="x",
            total_blocks=256, placed_blocks=0,
        ))
        rows = []
        targets = []
        for x in range(16):
            for z in range(16):
                # 前半 x=0..7 全部已放，后半 x=8..15 未放
                placed = x < 8
                rows.append({
                    "task_id": "t-resume", "x": x, "y": 64, "z": z,
                    "expected_block": "minecraft:stone", "placed": placed,
                })
                targets.append({"x": x, "y": 64, "z": z, "block": "minecraft:stone", "item": "minecraft:stone"})
        rows.append({
            "task_id": "t-resume", "x": 100, "y": 64, "z": 100,
            "expected_block": "minecraft:air", "placed": False,
        })
        db.execute(_m.MapArtBlockState.__table__.insert(), rows)
        db.commit()
        db.close()

        monkeypatch.setattr("vmtools_next.core.map_art.store._session", lambda: Session())
        store = MapArtStore("t-resume")

        # 用「带宽 8 × 段长 16」切分：第 0 段 x=0..7 全建完(128/128)，第 1 段 x=8..15 未建(0/128)
        strip_regs = plan_strip_regions(targets, band_width=8, segment_length=16, walk_axis="z")
        stats = store.count_placed_by_region(strip_regs)
        assert stats[0] == (128, 128)
        assert stats[1] == (0, 128)

        # 切换到「正方形 16×16」：同一个坐标集合精确统计为 (128, 256)
        sq_regs = plan_regions(targets, region_size=16)
        stats_sq = store.count_placed_by_region(sq_regs)
        assert stats_sq[0] == (128, 256)

        # 校准聚合计数
        assert store.sync_task_placed_from_db() == 128
        db2 = Session()
        assert db2.query(_m.MapArtTask).filter(_m.MapArtTask.task_id == "t-resume").first().placed_blocks == 128
        db2.close()
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_wide_scan_skips_completed_and_persists():
    targets = [
        {"x": x, "y": 64, "z": z, "block": "minecraft:stone", "item": "minecraft:stone"}
        for x in range(16)
        for z in range(16)
    ]
    regs = plan_strip_regions(targets, band_width=8, segment_length=16, walk_axis="z")
    flushed = []

    class _FakeStore:
        def count_placed_by_region(self, _regs):
            # 假设 DB 还没记录任何完成
            return {r.index: (0, len(r.targets)) for r in _regs}

        def flush_placed(self, rows, bot_id):
            flushed.extend(rows)
            return len(rows)

    class _FakeClient:
        def __init__(self):
            self.scan_calls = []
            self.loaded_jobs = []

        def is_connected(self):
            return True

        async def get_player_state(self):
            return {
                "success": True,
                "location": {"x": 8.0, "y": 65.0, "z": 8.0},
                "health": 20, "food": 20, "dimension": "overworld",
            }

        async def scan_region_blocks(self, x_start, x_end, z_start, z_end, y, max_count=200000, skip_unloaded=False):
            self.scan_calls.append((x_start, x_end, z_start, z_end, y, skip_unloaded))
            blocks = []
            for x in range(int(x_start), int(x_end) + 1):
                for z in range(int(z_start), int(z_end) + 1):
                    # 前半 x=0..7 世界真值已建好，后半 x=8..15 还是空气
                    nm = "stone" if x < 8 else "air"
                    blocks.append({"x": x, "z": z, "block": nm})
            return {"success": True, "count": len(blocks), "blocks": blocks}

    client = _FakeClient()
    coord = MapArtSweeperCoordinator(
        task_id="t-wide", task=SimpleNamespace(total_blocks=256),
        targets=targets, bot_id="mf-001", bot_name="B1", client=client,
        persist=True, path_mode="strip_band",
    )
    coord._store = _FakeStore()
    coord._regions = regs

    skipped_regs, skipped_blocks, newly = await coord._wide_scan_sync_regions(regs, force=True)
    assert skipped_regs == 1
    assert skipped_blocks == 128
    assert newly == 128
    assert 0 in coord._db_done_regions
    assert 1 not in coord._db_done_regions
    assert len(flushed) == 128
    # 确认使用了 skip_unloaded=True 大范围扫描
    assert any(c[5] is True for c in client.scan_calls)


@pytest.mark.asyncio
async def test_run_strip_regions_db_fast_skip_never_revisits_built_region():
    targets = [
        {"x": x, "y": 64, "z": z, "block": "minecraft:stone", "item": "minecraft:stone"}
        for x in range(16)
        for z in range(16)
    ]
    regs = plan_strip_regions(targets, band_width=8, segment_length=16, walk_axis="z")

    class _FakeStore:
        def count_placed_by_region(self, _regs):
            # 第 0 段 DB 已 100% 完成，第 1 段未完成
            return {0: (128, 128), 1: (0, 128)}

        def flush_placed(self, rows, bot_id):
            return len(rows)

    class _FakeClient:
        def __init__(self):
            self.placed = {(x, 64, z) for x in range(8) for z in range(16)}
            self.jobs_loaded = []
            self._job_targets = []
            self._job_done = 0

        def is_connected(self):
            return True

        async def get_player_state(self):
            return {"success": True, "location": {"x": 8.0, "y": 65.0, "z": 0.0},
                    "health": 20, "food": 20, "dimension": "overworld"}

        async def scan_region_blocks(self, x_start, x_end, z_start, z_end, y, max_count=200000, skip_unloaded=False):
            return {"success": True, "count": 0, "blocks": [
                {"x": x, "z": z, "block": "stone" if (x, int(y), z) in self.placed else "air"}
                for x in range(int(x_start), int(x_end) + 1)
                for z in range(int(z_start), int(z_end) + 1)
            ]}

        async def move_to(self, x, y, z, max_offset=0, timeout_ms=8000):
            return {"success": True}

        async def send_chat(self, msg):
            return {"success": True}

        async def printer_unload(self):
            return {"success": True}

        async def printer_load_job(self, targets=None, name="", begin=True, append=False, commit=True, config=None):
            self.jobs_loaded.append(name)
            self._job_targets = list(targets or [])
            for t in self._job_targets:
                self.placed.add((int(t["x"]), int(t["y"]), int(t["z"])))
            self._job_done = len(self._job_targets)
            return {"success": True, "status": {"state": "idle", "total": len(self._job_targets), "done": 0}}

        async def printer_start(self, config=None):
            return {"success": True}

        async def printer_status(self, drain_placed=False):
            return {"success": True, "status": {
                "state": "completed", "total": len(self._job_targets),
                "done": self._job_done, "remaining": 0,
            }}

    client = _FakeClient()
    coord = MapArtSweeperCoordinator(
        task_id="t-fast-skip", task=SimpleNamespace(total_blocks=256),
        targets=targets, bot_id="mf-001", bot_name="B1", client=client,
        persist=True, path_mode="strip_band", poll_ms=80, sleep=lambda s: asyncio.sleep(0),
    )
    coord._store = _FakeStore()
    coord._strip_band_width = 8
    coord._strip_segment_length = 16
    coord._strip_band_axis = "z"
    await coord.start({})
    await asyncio.wait_for(coord._run_task, timeout=10)

    # 关键断言：第 0 段已被 DB 秒跳，只装载了第 1 段 r1！
    assert client.jobs_loaded == ["mapart:t-fast-skip:r1"]
    assert coord._done_baseline == 128
    assert coord._final_status == "completed"


def test_sync_db_never_regresses_placed_blocks(tmp_path, monkeypatch):
    engine, Session = _make_db(tmp_path)
    try:
        db = Session()
        db.add(_m.MapArtTask(
            task_id="t-mono", name="m", projection_file_path="x",
            total_blocks=1000, placed_blocks=500,
        ))
        db.commit()
        db.close()

        monkeypatch.setattr("vmtools_next.data.db.get_session_factory", lambda: Session)
        coord = MapArtSweeperCoordinator(
            task_id="t-mono", task=SimpleNamespace(total_blocks=1000),
            targets=[], bot_id="mf-001", bot_name="B1", client=SimpleNamespace(is_connected=True),
            persist=True,
        )
        coord._placed_dirty = []
        coord._sync_db({"done": 120})  # 模拟重启后会话刚数到 120

        db2 = Session()
        assert db2.query(_m.MapArtTask).filter(_m.MapArtTask.task_id == "t-mono").first().placed_blocks == 500
        db2.close()
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_wide_scan_streaming_batch_preserves_need(tmp_path, monkeypatch):
    """流式大范围扫描必须用单次 SQL 对账且不得清空未完成区的 need/batches。"""
    from vmtools_next.core.map_art.stream_targets import plan_strip_regions_from_db

    engine, Session = _make_db(tmp_path)
    try:
        db = Session()
        db.add(_m.MapArtTask(
            task_id="t-stream-wide", name="sw", projection_file_path="x",
            total_blocks=256, placed_blocks=0,
        ))
        rows = [
            {
                "task_id": "t-stream-wide", "x": x, "y": 64, "z": z,
                "expected_block": "minecraft:stone", "placed": False,
            }
            for x in range(16)
            for z in range(16)
        ]
        db.execute(_m.MapArtBlockState.__table__.insert(), rows)
        db.commit()
        regs = plan_strip_regions_from_db(
            db, "t-stream-wide", band_width=8, segment_length=16, walk_axis="z"
        )
        db.close()
        assert regs[1].need  # 预先算好的未完成区材料需求

        flushed = []

        class _FakeStore:
            def flush_placed(self, batch, bot_id):
                flushed.extend(batch)
                return len(batch)

        class _FakeClient:
            def is_connected(self):
                return True

            async def get_player_state(self):
                return {
                    "success": True,
                    "location": {"x": 8.0, "y": 65.0, "z": 8.0},
                    "health": 20, "food": 20, "dimension": "overworld",
                }

            async def scan_region_blocks(self, x_start, x_end, z_start, z_end, y, max_count=200000, skip_unloaded=False):
                return {
                    "success": True,
                    "blocks": [
                        {"x": x, "z": z, "block": "stone" if x < 8 else "air"}
                        for x in range(int(x_start), int(x_end) + 1)
                        for z in range(int(z_start), int(z_end) + 1)
                    ],
                }

        monkeypatch.setattr("vmtools_next.data.db.get_session_factory", lambda: Session)
        coord = MapArtSweeperCoordinator(
            task_id="t-stream-wide", task=SimpleNamespace(total_blocks=256),
            targets=[], bot_id="mf-001", bot_name="B1", client=_FakeClient(),
            persist=True, path_mode="strip_band",
        )
        coord._streaming = True
        coord._bounds = (0, 15, 64, 64, 0, 15)
        coord._store = _FakeStore()
        coord._regions = regs

        # 确认流式路径绝不会触发逐区 aload/release
        async def _forbid_aload(_reg):
            raise AssertionError("streaming wide scan must not call _ensure_region_loaded per region")

        coord._ensure_region_loaded = _forbid_aload
        skipped_regs, skipped_blocks, newly = await coord._wide_scan_sync_regions(regs, force=True)
        assert skipped_regs == 1
        assert skipped_blocks == 128
        assert newly == 128
        assert 0 in coord._db_done_regions
        assert 1 not in coord._db_done_regions
        assert len(flushed) == 128
        # 关键回归：未完成区 reg[1] 的 need 与 batches 不得被清空
        assert regs[1].need == {"stone": 128}
        assert regs[1].batches
    finally:
        engine.dispose()


def test_iter_region_targets_hits_coord_index(tmp_path):
    """iter_region_targets 必须命中 (task_id, x, z) 复合索引，不得退化扫 task_id+rowid。"""
    from sqlalchemy import Index, text
    from vmtools_next.core.map_art.stream_targets import iter_region_targets

    engine, Session = _make_db(tmp_path)
    try:
        tbl = _m.MapArtBlockState.__table__
        idx_names = {i.name for i in tbl.indexes}
        if "idx_mapart_bs_task_coord" not in idx_names:
            Index("idx_mapart_bs_task_coord", tbl.c.task_id, tbl.c.x, tbl.c.z).create(engine)
        db = Session()
        try:
            plan = db.execute(text(
                "EXPLAIN QUERY PLAN SELECT x, y, z, expected_block FROM map_art_block_states "
                "WHERE task_id='t1' AND x >= 0 AND x <= 63 AND z >= 0 AND z <= 7"
            )).fetchall()
            plan_text = " ".join(str(r) for r in plan)
            assert (
                "idx_mapart_bs_task_coord" in plan_text
                or "idx_mapart_bs_task_zx" in plan_text
            ), plan_text
            assert "ix_map_art_block_states_task_id" not in plan_text, plan_text
            # 确认函数可正常运行
            reg = SimpleNamespace(x0=0, x1=15, z0=0, z1=15)
            assert iter_region_targets(db, "t1", reg) == []
        finally:
            db.close()
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_pause_and_stop_abort_active_restock_and_pathing():
    """暂停/取消必须立即中止补货守卫、取消 pathfinder 寻路，且 stop() 取消主协程。"""
    from vmtools_next.core.map_art.runtime import BotRuntime

    calls = []

    class _FakeClient:
        is_connected = True

        async def printer_pause(self):
            calls.append("printer_pause")

        async def printer_resume(self):
            calls.append("printer_resume")

        async def printer_stop(self):
            calls.append("printer_stop")

        async def cancel_pathing(self):
            calls.append("cancel_pathing")

        async def get_player_state(self):
            calls.append("get_player_state")
            return {
                "success": True,
                "location": {"x": 0.0, "y": 65.0, "z": 0.0},
                "health": 20, "food": 20, "dimension": "world_the_end",
            }

        async def printer_status(self, drain_placed=False):
            return {"success": True, "status": {"state": "stopped", "total": 10, "done": 0}}

        def off_event(self, fn):
            pass

    client = _FakeClient()
    coord = MapArtSweeperCoordinator(
        task_id="t-abort", task=SimpleNamespace(total_blocks=10),
        targets=[], bot_id="mf-001", bot_name="B1", client=client,
        persist=False,
    )
    rt = BotRuntime(
        bot_id="mf-001", bot_name="B1", task_id="t-abort",
        block_matrix={}, origin_x=0, origin_y=64, origin_z=0,
        mcp=client, enable_death_handler=False,
    )
    restocker = SimpleNamespace(_aborted=False)
    rt._restocker = restocker
    coord._runtime = rt

    # 模拟主协程卡在补货 sleep 中
    cancelled_flag = {"hit": False}

    async def _stuck_restock():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled_flag["hit"] = True
            raise

    coord._run_task = asyncio.create_task(_stuck_restock())
    await asyncio.sleep(0)

    # 1) pause：立刻置暂停标志、设 restocker._aborted=True、调 cancel_pathing，且不杀主协程
    await coord.pause()
    assert not rt._paused.is_set()
    assert restocker._aborted is True
    assert "cancel_pathing" in calls
    assert not coord._run_task.done()
    # 守卫必须瞬间返回 False（不再读取玩家状态）
    assert await rt._guard_restock_env("paused_check") is False
    assert "get_player_state" not in calls

    # 2) resume：恢复暂停与 aborted 标志
    await coord.resume()
    assert rt._paused.is_set()
    assert restocker._aborted is False

    # 3) stop：置 _stopped、中止 restocker、cancel_pathing 并立即取消主协程
    await coord.stop()
    assert rt._stopped is True
    assert restocker._aborted is True
    assert cancelled_flag["hit"] is True
    assert coord._run_task.done()
    assert await rt._guard_restock_env("stopped_check") is False
