"""test_printer_plugin_flow.py — printer 插件 start_print 全流程单测。

monkeypatch 掉 .litematic 解析（返回固定 ParsedProjection），用假 client 捕获：
  - 分块 printer_load_job 调用（begin/append/commit）
  - engine_config 是否正确（use_coordinator 时 autoAdvance 必须为 False）
  - printer_start 是否调用
  - 是否启动协调器后台任务
"""
from __future__ import annotations

import asyncio
import types

import pytest

from vmtools_next.plugins.builtin.printer import Plugin, PluginContext
from vmtools_next.adapters.litematica.litematica_parser import LitematicaParser


class FakeParsed:
    def __init__(self):
        # layers: y_rel -> [(x_rel,y_rel,z_rel,block_state)]
        self.layers = {
            0: [
                (0, 0, 0, "minecraft:stone"),
                (1, 0, 0, "minecraft:dirt[mode=compare]"),
            ]
        }
        self.materials = {}


class FakeClient:
    def __init__(self):
        self.is_connected = True
        self.load_calls = []
        self.start_calls = []
        self.placed = set()

    async def printer_load_job(self, targets=None, name="", begin=False, append=False, commit=True, config=None):
        self.load_calls.append({"begin": begin, "append": append, "commit": commit,
                                "count": len(targets or []), "config": config, "targets": targets})
        return {"success": True}

    async def printer_start(self, config=None):
        self.start_calls.append({"config": config})
        return {"success": True, "status": {"state": "running", "total": 2, "remaining": 2, "done": 0}}

    async def printer_status(self):
        return {"success": True, "status": {"state": "completed", "total": 2, "remaining": 0, "done": 2}}

    async def printer_stop(self):
        return {"success": True}

    async def move_to(self, x, y, z, max_offset=0, timeout_ms=8000):
        return {"success": True}

    async def get_world_block_at(self, x, y, z):
        return {"success": True, "exists": False, "name": "air"}

    async def get_player_state(self):
        return {"success": True, "location": {"x": 0, "y": 64, "z": 0}}


class FakePool:
    def __init__(self, client=None):
        self._fixed = client
        self._clients = {}

    def get_client(self, bot_id):
        if self._fixed is not None:
            return self._fixed
        c = self._clients.get(bot_id)
        if c is None:
            c = FakeClient()
            self._clients[bot_id] = c
        return c


@pytest.fixture
def patched_parser(monkeypatch):
    async def fake_parse_file(cls_or_path, file_path=None):
        return FakeParsed()
    # 替换 classmethod：直接赋一个 async 函数（按类调用时不绑定 cls）
    async def _fake(path):
        return FakeParsed()
    monkeypatch.setattr(LitematicaParser, "parse_file", staticmethod(_fake))
    return True


@pytest.mark.asyncio
async def test_start_print_with_coordinator(patched_parser):
    client = FakeClient()
    plugin = Plugin()
    ctx = PluginContext(task_engine=None, pool=FakePool(client))
    await plugin.load(ctx)
    plugin.apply_config({
        "bot_id": "b1", "litematic_path": "/tmp/x.litematic",
        "origin": {"x": 0, "y": 64, "z": 0},
        "range": 4, "blocksPerTick": 8, "use_coordinator": True,
        "chunk_size": 1000,
    })
    res = await plugin.start_print(bot_id="b1", litematic_path="/tmp/x.litematic",
                                   origin={"x": 0, "y": 64, "z": 0})
    assert res["success"] is True, res
    assert res["total"] == 2
    assert res["coordinator"] is True
    # 分块调用：应有一次 begin=True 且 commit=True（小任务一块即可）
    assert len(client.load_calls) >= 1
    first = client.load_calls[0]
    assert first["begin"] is True and first["commit"] is True
    # engine_config：use_coordinator 时 autoAdvance 必须 False
    assert first["config"]["autoAdvance"] is False, first["config"]
    # 目标已经加 origin 转成世界坐标
    xs = sorted(t["x"] for t in first["targets"])
    assert xs == [0, 1]
    # printer_start 已调用
    assert len(client.start_calls) == 1
    assert client.start_calls[0]["config"]["autoAdvance"] is False
    # 协调器任务已创建，等待其结束（假 status 直接 completed）
    task = plugin._coord_tasks.get("b1")
    assert task is not None
    await asyncio.wait_for(task, timeout=5)


@pytest.mark.asyncio
async def test_start_print_without_coordinator(patched_parser):
    client = FakeClient()
    plugin = Plugin()
    ctx = PluginContext(task_engine=None, pool=FakePool(client))
    await plugin.load(ctx)
    plugin.apply_config({"bot_id": "b2", "litematic_path": "/tmp/x.litematic",
                         "origin": {"x": 0, "y": 64, "z": 0}, "use_coordinator": False})
    res = await plugin.start_print(bot_id="b2", litematic_path="/tmp/x.litematic")
    assert res["success"] is True
    assert res["coordinator"] is False
    assert plugin._coord_tasks.get("b2") is None
    # autoAdvance 采用配置默认 False
    assert client.load_calls[0]["config"]["autoAdvance"] is False


@pytest.mark.asyncio
async def test_start_print_multi_bot_partition(monkeypatch):
    # 4 个目标沿 z 分布 0..3；分给 2 台 bot → 每台约 2 个，并集为全集
    async def _fake(path):
        p = FakeParsed()
        p.layers = {0: [(0, 0, z, "minecraft:stone") for z in range(4)]}
        return p
    monkeypatch.setattr(LitematicaParser, "parse_file", staticmethod(_fake))

    pool = FakePool()  # 无固定 client → 每 bot 独立
    plugin = Plugin()
    ctx = PluginContext(task_engine=None, pool=pool)
    await plugin.load(ctx)
    plugin.apply_config({"use_coordinator": True, "range": 4, "chunk_size": 1000})

    res = await plugin.start_print(
        bot_ids=["b1", "b2"], litematic_path="/tmp/x.litematic",
        origin={"x": 0, "y": 64, "z": 0},
    )
    assert res["success"] is True, res
    assert res["bot_count"] == 2
    assert len(res["bots"]) == 2
    assert set(pool._clients.keys()) == {"b1", "b2"}

    # 各 bot 各自加载了自己的子集，且并集 = 全部 4 个世界坐标
    all_targets = set()
    for bid, c in pool._clients.items():
        assert len(c.load_calls) >= 1, f"bot {bid} 未下发"
        for call in c.load_calls:
            for t in call["targets"]:
                all_targets.add((t["x"], t["y"], t["z"]))
    assert len(all_targets) == 4, f"分区并集应覆盖全部目标，实际 {sorted(all_targets)}"

    # 两台都启动了协调器：先快照任务（协调器跑得快，await 期间会被 pop），再等其结束
    tasks = {bid: plugin._coord_tasks.get(bid) for bid in ("b1", "b2")}
    for bid, task in tasks.items():
        assert task is not None, f"bot {bid} 未启动协调器"
    for task in tasks.values():
        await asyncio.wait_for(task, timeout=5)


@pytest.mark.asyncio
async def test_printer_event_emits_socketio(monkeypatch):
    """printer_* 事件应实时 emit 到 Socket.IO。"""
    import vmtools_next.data.db as dbmod

    emitted = {}

    class FakeSio:
        async def emit(self, event, payload=None):
            emitted[event] = payload

    monkeypatch.setattr(dbmod, "sio", FakeSio())
    plugin = Plugin()
    await plugin.load(PluginContext(task_engine=None, pool=FakePool()))
    plugin.apply_config({})
    await plugin.on_event("printer_progress", {"bot_id": "b1", "done": 3, "total": 10, "remaining": 7})
    assert "printer_progress" in emitted, "应 emit printer_progress 到 socket"
    assert emitted["printer_progress"]["bot_id"] == "b1"

    await plugin.on_event("printer_completed", {"bot_id": "b1", "state": "completed"})
    assert "printer_completed" in emitted
