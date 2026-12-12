"""test_map_art_printer_fixes.py — mfbot 地图画建造修复与性能优化回归测试。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
import _stub_env
_stub_env.install()

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.core.map_art.runtime import BotRuntime
from vmtools_next.core.map_art.store import MapArtStore
from vmtools_next.core.map_art_printer_bridge import (
    MapArtMultiStripCoordinator,
    MapArtSweeperCoordinator,
)


def test_store_preserves_item_commands_and_strip_flags(monkeypatch):
    import vmtools_next.data.db as db_mod
    from vmtools_next.data.db import Base
    from vmtools_next.data.models.build_map_art import MapArtTask

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(db_mod, "get_session_factory", lambda: Session)

    with Session() as db:
        db.add(MapArtTask(
            task_id="t-cmd-1",
            name="t-cmd",
            projection_file_path="/tmp/a.litematic",
            projection_name="a",
            origin_x=0, origin_y=64, origin_z=0,
            build_mode="printer",
            supply_config=json.dumps({
                "go": "/ehomes wh",
                "save": "/esethomes dth",
                "return": "/ehomes dth",
                "return_fixed": "/ehomes map",
                "item_commands": {"white": "/ehomes c_white"},
                "use_item_commands": True,
                "path_mode": "strip_sweep",
                "strip_reset_mode": "tp",
            }),
        ))
        db.commit()

    cfg = MapArtStore("t-cmd-1").load_task_config()
    sc = cfg["supply_config"]
    assert sc["item_commands"] == {"white": "/ehomes c_white"}
    assert sc["use_item_commands"] is True
    assert sc["path_mode"] == "strip_sweep"
    assert sc["strip_reset_mode"] == "tp"


def test_runtime_matches_short_color_and_full_item_id():
    rt = BotRuntime(
        bot_id="b1", bot_name="b1", task_id="t1",
        block_matrix={(0, 0): "minecraft:white_concrete"},
        origin_x=0, origin_y=64, origin_z=0,
        mcp=SimpleNamespace(),
        supply_config={
            "go": "/ehomes wh", "save": "/esethomes dth", "return": "/ehomes dth",
            "item_commands": {"white": "/ehomes c_white", "red_wool": "/ehomes c_red"},
            "item_homes": {"blue": "h_blue"},
            "use_item_commands": True,
        },
    )
    assert rt._item_command_for("minecraft:white_concrete") == "/ehomes c_white"
    assert rt._item_command_for("white_terracotta") == "/ehomes c_white"
    assert rt._item_command_for("minecraft:red_wool") == "/ehomes c_red"
    assert rt._supply_home_for("minecraft:blue_concrete") == "h_blue"


def test_sweeper_drain_placed_prewarm_inventory_and_sleep():
    class FakeClient:
        def __init__(self):
            self.is_connected = True
            self.calls_world = 0
            self.calls_scan = 0
            self.calls_state = 0
            self.paused = 0
            self.resumed = 0

        async def printer_status(self, drain_placed=False, drain_limit=5000):
            cells = [{"x": 0, "y": 64, "z": 0, "block": "stone"}] if drain_placed else []
            return {"success": True, "status": {"state": "running", "total": 2, "done": 1, "remaining": 1, "placed_cells": cells}}

        async def get_player_state(self):
            self.calls_state += 1
            return {"success": True, "location": {"x": 0.5, "y": 64.0, "z": 0.5}, "health": 20, "food": 20, "dimension": "overworld"}

        async def get_inventory_snapshot(self, inventory_id=0):
            return {"success": True, "data": {"items": [{"slot": 0, "type": "stone", "count": 64}]}}

        async def scan_region_blocks(self, x0, x1, z0, z1, y):
            self.calls_scan += 1
            blocks = []
            if y == 64:
                blocks.append({"x": 0, "y": 64, "z": 0, "block": "minecraft:stone"})
                blocks.append({"x": 1, "y": 64, "z": 0, "block": "air"})
            elif y == 63:
                for x in range(x0, x1 + 1):
                    for z in range(z0, z1 + 1):
                        blocks.append({"x": x, "y": 63, "z": z, "block": "minecraft:stone"})
            else:
                for x in range(x0, x1 + 1):
                    for z in range(z0, z1 + 1):
                        blocks.append({"x": x, "y": y, "z": z, "block": "air"})
            return {"success": True, "blocks": blocks}

        async def get_world_block_at(self, x, y, z):
            self.calls_world += 1
            return {"success": True, "exists": True, "name": "stone" if y == 63 else "air"}

        async def printer_pause(self):
            self.paused += 1
            return {"success": True}

        async def printer_resume(self):
            self.resumed += 1
            return {"success": True}

    client = FakeClient()
    targets = [{"x": 0, "y": 64, "z": 0, "block": "minecraft:stone"}, {"x": 1, "y": 64, "z": 0, "block": "minecraft:stone"}]
    coord = MapArtSweeperCoordinator(
        task_id="t-opt", task=SimpleNamespace(total_blocks=2),
        targets=targets, bot_id="b1", bot_name="B1", client=client, persist=False,
    )

    async def _run():
        st = await coord._status()
        assert st["done"] == 1
        assert (0, 64, 0) in coord._done_cache
        assert (0, 64, 0) in coord._placed_coords

        inv = await coord.get_bot_inventory()
        assert len(inv) == 1
        assert inv[0]["total_items"] == 64
        assert inv[0]["items"][0]["name"] == "stone"
        assert inv[0]["empty_slots"] == 35

        # env cache deduplication within 0.45s
        client.calls_state = 0
        await coord._player_env()
        await coord._player_pos()
        await coord._player_env()
        assert client.calls_state == 1

        # region wcache prewarm uses scan_region_blocks (0 get_world_block_at calls)
        reg = SimpleNamespace(index=0, targets=targets)
        coord._region_snake[0] = targets
        stand, tgt = await coord._find_frontier_region(reg, (0.5, 64.0, 0.5))
        assert tgt is not None and (tgt["x"], tgt["z"]) == (1, 0)
        assert client.calls_scan == 5
        assert client.calls_world == 0

        # force_sleep without sleep_point returns clear message rather than stub error
        slp = await coord.force_sleep("b1")
        assert slp["success"] is False and "睡觉床坐标" in slp["error"]

    asyncio.run(_run())


def test_multi_strip_inventory_and_placed():
    class FakeWorkerClient:
        is_connected = True

        async def get_inventory_snapshot(self, inventory_id=0):
            return {"success": True, "items": [{"slot": 1, "type": "white_wool", "count": 32}]}

        async def get_player_state(self):
            return {"success": True, "health": 18, "food": 19}

        async def printer_status(self, drain_placed=False, drain_limit=5000):
            return {"success": True, "status": {
                "state": "running", "done": 1,
                "placed_cells": [{"x": 2, "y": 64, "z": 3, "block": "white_wool"}] if drain_placed else [],
            }}

    wc = FakeWorkerClient()
    mc = MapArtMultiStripCoordinator(
        task_id="t-ms", task=SimpleNamespace(total_blocks=4),
        targets=[{"x": 2, "y": 64, "z": 3, "block": "minecraft:white_wool"}],
        workers=[{"bot_id": "b1", "bot_name": "B1", "client": wc}],
        persist=False,
    )

    async def _run():
        inv = await mc.get_bot_inventory()
        assert len(inv) == 1 and inv[0]["total_items"] == 32
        st = await mc._status(wc)
        assert st["done"] == 1
        assert (2, 64, 3) in mc._placed_coords

    asyncio.run(_run())


def test_router_supply_merge_and_patch_origin():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.pool import StaticPool
    from vmtools_next.api.deps import get_db, require_admin
    from vmtools_next.api.routers.build_map_art import router as mapart_router
    from vmtools_next.data.db import Base
    from vmtools_next.data.models.build_map_art import MapArtBlockState, MapArtTask

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        db.add(MapArtTask(
            task_id="t-api",
            name="old-name",
            projection_file_path="/tmp/x.litematic",
            projection_name="x",
            origin_x=0, origin_y=64, origin_z=0,
            build_mode="printer",
            status="draft",
        ))
        db.add(MapArtBlockState(
            task_id="t-api", x=10, y=64, z=20, expected_block="minecraft:stone",
            placed=True, verified=True,
        ))
        db.commit()

    def _db_override():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()
    app.include_router(mapart_router)
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[require_admin] = lambda: SimpleNamespace(username="admin", role="admin")
    client = TestClient(app)

    # 1) Save path_mode + strip_reset_mode
    r1 = client.put("/api/build/map-art/tasks/t-api/supply-config", json={
        "go": "/ehomes wh", "save": "/esethomes dth", "return": "/ehomes dth",
        "path_mode": "strip_sweep", "strip_reset_mode": "tp",
    })
    assert r1.status_code == 200
    assert r1.json()["supply_config"]["path_mode"] == "strip_sweep"

    # 2) Partial update from SupplyCommandEditor must NOT wipe path_mode / strip_reset_mode
    r2 = client.put("/api/build/map-art/tasks/t-api/supply-config", json={
        "item_commands": {"white": "/ehomes c_white"}, "use_item_commands": True,
    })
    assert r2.status_code == 200
    sc2 = r2.json()["supply_config"]
    assert sc2["path_mode"] == "strip_sweep"
    assert sc2["strip_reset_mode"] == "tp"
    assert sc2["item_commands"] == {"white": "/ehomes c_white"}
    assert sc2["use_item_commands"] is True

    # 3) PATCH /tasks/{id} shifts origin & block_states
    r3 = client.patch("/api/build/map-art/tasks/t-api", json={
        "name": "new-name", "origin_x": 100, "origin_y": 70, "origin_z": -50,
    })
    assert r3.status_code == 200
    assert r3.json()["name"] == "new-name"
    assert r3.json()["shifted"] is True
    with Session() as db:
        blk = db.query(MapArtBlockState).filter(MapArtBlockState.task_id == "t-api").first()
        assert (blk.x, blk.y, blk.z) == (110, 70, -30)
        assert blk.placed is False


def test_sync_db_flush_placed_area_guard_and_food_hook(monkeypatch):
    import vmtools_next.data.db as db_mod
    from vmtools_next.data.db import Base
    from vmtools_next.data.models.build_map_art import MapArtBlockState, MapArtTask

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    monkeypatch.setattr(db_mod, "get_session_factory", lambda: Session)

    with Session() as db:
        db.add(MapArtTask(
            task_id="t-sync-1",
            name="t-sync",
            projection_file_path="/tmp/b.litematic",
            projection_name="b",
            origin_x=0, origin_y=64, origin_z=0,
            build_mode="printer",
            total_blocks=2,
            status="running",
        ))
        db.add(MapArtBlockState(task_id="t-sync-1", x=0, y=64, z=0, expected_block="minecraft:stone"))
        db.add(MapArtBlockState(task_id="t-sync-1", x=1, y=64, z=0, expected_block="minecraft:white_concrete"))
        db.commit()

    class GuardClient:
        def __init__(self):
            self.is_connected = True
            self.chats = []
            self.paused = 0
            self.resumed = 0
            self.pos = (0.5, 10.0, 0.5)  # 跌落建造平台 y=64 -> y=10

        async def get_player_state(self):
            return {
                "success": True,
                "location": {"x": self.pos[0], "y": self.pos[1], "z": self.pos[2]},
                "health": 20, "food": 0, "dimension": "overworld", "is_on_ground": True,
            }

        async def printer_status(self, drain_placed=False, drain_limit=5000):
            return {"success": True, "status": {
                "state": "running", "total": 2, "done": 1, "remaining": 1,
                "placed_cells": [{"x": 0, "y": 64, "z": 0, "block": "stone"}] if drain_placed else [],
            }}

        async def send_chat(self, cmd):
            self.chats.append(cmd)
            if "/ehomes dth" in cmd:
                # 模拟旧 dth 仍在低处无效；随后 /ehomes mapart 才回到建造平台
                self.pos = (0.5, 12.0, 0.5)
            elif "/ehomes mapart" in cmd:
                self.pos = (0.5, 64.0, 0.5)
            return {"success": True}

        async def printer_pause(self):
            self.paused += 1
            return {"success": True}

        async def printer_resume(self):
            self.resumed += 1
            return {"success": True}

    cl = GuardClient()
    targets = [
        {"x": 0, "y": 64, "z": 0, "block": "minecraft:stone"},
        {"x": 1, "y": 64, "z": 0, "block": "minecraft:white_concrete"},
    ]
    coord = MapArtSweeperCoordinator(
        task_id="t-sync-1", task=SimpleNamespace(total_blocks=2),
        targets=targets, bot_id="b1", bot_name="B1", client=cl, persist=True,
        supply_config={"go": "/ehomes wh", "save": "/esethomes dth", "return": "/ehomes dth", "return_fixed": "/ehomes mapart"},
    )

    async def _run():
        # 1) _status + _sync_db 真实批量落库 4 元组与 bot_id，不再 TypeError 静默吞错
        st = await coord._status()
        coord._sync_db(st)
        with Session() as db:
            row0 = db.query(MapArtBlockState).filter(MapArtBlockState.task_id == "t-sync-1", MapArtBlockState.x == 0).first()
            task_row = db.query(MapArtTask).filter(MapArtTask.task_id == "t-sync-1").first()
            assert row0.placed is True
            assert row0.placed_by_bot == "b1"
            assert row0.actual_block == "stone"
            assert task_row.placed_blocks == 1

        # 2) X/Z 在建造区内但 Y 跌落（y=10 vs y=64）→ _is_pos_out_of_area 必检出 + _ensure_in_area 用 /ehomes 复位并校验高度
        coord._region_label = "build"
        out, reason = coord._is_pos_out_of_area((0.5, 10.0, 0.5), {"dim": "overworld"})
        assert out is True and "高度越界" in reason
        ok_area = await coord._ensure_in_area()
        assert ok_area is True
        assert "/ehomes dth" in cl.chats and "/ehomes mapart" in cl.chats
        assert cl.pos[1] == 64.0

        # 3) _runtime 注入真实 _area_bounds + busy 回调能暂停/恢复打印机
        rt = coord._get_runtime()
        assert rt._area_bounds != (0.0, 0.0, 0.0, 0.0)
        await coord._on_runtime_busy_start("food")
        assert coord._restocking is True and cl.paused == 1
        await coord._on_runtime_busy_end("food")
        assert coord._restocking is False and cl.resumed == 1

    asyncio.run(_run())


def test_disconnect_reconnect_switches_client_and_reloads(monkeypatch):
    import sys
    from types import ModuleType
    from vmtools_next.core.map_art.registry import register_coordinator, resolve_coordinator, unregister_coordinator

    class DeadClient:
        is_connected = False
        def off_event(self, fn): pass

    class LiveClient:
        is_connected = True
        def __init__(self):
            self.handlers = []
        def on_event(self, fn):
            if fn not in self.handlers:
                self.handlers.append(fn)
        def off_event(self, fn):
            if fn in self.handlers:
                self.handlers.remove(fn)
        async def get_player_state(self):
            return {"success": True, "location": {"x": 2.5, "y": 64.0, "z": 2.5}, "health": 20, "food": 20, "dimension": "overworld"}

    new_client = LiveClient()
    started_calls = []

    class FakePlugin:
        def bind_task(self, bid, tid): pass
        def unbind_task(self, bid): pass
        async def start_from_targets(self, *, targets, bot_id, engine_config, name):
            started_calls.append((bot_id, len(targets), name))
            return {"success": True}

    fake_pool = SimpleNamespace(get_client=lambda bid: new_client if bid == "b1" else None)
    fake_main = ModuleType("vmtools_next.main")
    fake_main.get_pool_for_engine = lambda eng: fake_pool
    monkeypatch.setitem(sys.modules, "vmtools_next.main", fake_main)

    targets = [{"x": 0, "y": 64, "z": 0, "block": "minecraft:stone"}, {"x": 1, "y": 64, "z": 0, "block": "minecraft:stone"}]
    coord = MapArtSweeperCoordinator(
        task_id="t-reconn", task=SimpleNamespace(total_blocks=2),
        targets=targets, bot_id="b1", bot_name="B1", client=DeadClient(), plugin=FakePlugin(), persist=False,
    )
    coord._done_cache.add((0, 64, 0))
    register_coordinator("t-reconn", coord)

    async def _run():
        ok = await coord._handle_disconnect_reconnect("test drop")
        assert ok is True
        assert coord.client is new_client
        assert len(started_calls) == 1
        assert started_calls[0][1] == 1  # 只重载剩余未完成的 1 格
        # _pause_for_env_guard 必须清掉注册表里的死 coordinator，以便前端点击继续重新拉起
        await coord._pause_for_env_guard("test env pause")
        assert resolve_coordinator("t-reconn") is None

    try:
        asyncio.run(_run())
    finally:
        unregister_coordinator("t-reconn")


