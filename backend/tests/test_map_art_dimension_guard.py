"""维度/位置环境守卫单元测试（2026-12-12）。

覆盖用户反馈的三类漏检：
  1) 补货前未检查 bot 维度（仓库在末地，bot 在主世界反复寻路末地）；
  2) 死亡后未检查位置/状态/维度就继续；
  3) 建造前未检查维度/位置。

本测试针对新增的纯逻辑/守卫方法，用轻量 Fake 客户端，不依赖真实服务器。
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
import _stub_env
_stub_env.install()

import pytest

try:
    from tests.test_map_art_printer_bridge import FakeClient, _Task, _flat_targets
except ImportError:
    from test_map_art_printer_bridge import FakeClient, _Task, _flat_targets
from vmtools_next.core.map_art_printer_bridge import MapArtSweeperCoordinator
from vmtools_next.core.map_art.runtime import BotRuntime


class DimFakeClient(FakeClient):
    """带 dimension 的 Fake 客户端；/ehomes 传送会把维度切回建造维度(overworld)。"""

    def __init__(self, targets, start, rng=4, dimension="overworld"):
        super().__init__(targets, start, rng=rng)
        self.dimension = dimension
        self.chat = []

    async def get_player_state(self):
        return {
            "success": True,
            "location": {"x": self.pos[0], "y": self.pos[1], "z": self.pos[2]},
            "health": 20,
            "dimension": self.dimension,
            "is_on_ground": True,
        }

    async def send_chat(self, msg):
        self.chat.append(msg)
        if "/ehomes" in msg:
            self.dimension = "overworld"
        return {"success": True}


def _make_coord(client):
    targets = _flat_targets(2, 2)
    return MapArtSweeperCoordinator(
        task_id="t-dim", task=_Task(), targets=targets,
        bot_id="mf-001", bot_name="MapBot", client=client,
        auto_advance=False, poll_ms=50, move_interval_ms=0, persist=False,
        sleep=lambda s: asyncio.sleep(0),
    )


def test_norm_dim():
    from vmtools_next.core.map_art_printer_bridge import MapArtSweeperCoordinator as C
    assert C._norm_dim("overworld") == "overworld"
    assert C._norm_dim("minecraft:overworld") == "overworld"
    assert C._norm_dim("world_the_end") == "world_the_end"
    assert C._norm_dim("minecraft:the_end") == "world_the_end"
    assert C._norm_dim("world_nether") == "world_nether"
    assert C._norm_dim(None) is None


@pytest.mark.asyncio
async def test_player_env_reads_dimension():
    client = DimFakeClient(_flat_targets(2, 2), start=(0, 64, -1), dimension="minecraft:world_the_end")
    coord = _make_coord(client)
    env = await coord._player_env()
    assert env["online"] is True
    assert env["dim"] == "world_the_end"
    assert env["health"] == 20


@pytest.mark.asyncio
async def test_ensure_build_dimension_teleports_from_wrong_world():
    """bot 在末地 → 应发 /ehomes 传送回建造维度(overworld) 并返回 True。"""
    client = DimFakeClient(_flat_targets(2, 2), start=(0, 64, -1), dimension="world_the_end")
    coord = _make_coord(client)
    ok = await coord._ensure_build_dimension("测试")
    assert ok is True
    assert client.dimension == "overworld"
    assert any("/ehomes" in c for c in client.chat)


@pytest.mark.asyncio
async def test_ensure_build_dimension_no_dimension_passthrough():
    """维度未知（客户端未上报）时放行，不阻塞（避免旧客户端/测试误伤）。"""
    client = DimFakeClient(_flat_targets(2, 2), start=(0, 64, -1))
    client.dimension = None
    coord = _make_coord(client)
    assert await coord._ensure_build_dimension("测试") is True


@pytest.mark.asyncio
async def test_guard_build_env_pauses_when_offline():
    """读不到位置(离线) → 守卫失败应暂停（置 PAUSED_BY_ENV_GUARD 标志），不再空转。"""
    client = DimFakeClient(_flat_targets(2, 2), start=(0, 64, -1))

    async def _raise():
        raise RuntimeError("offline")
    client.get_player_state = _raise  # 模拟离线：读状态抛错
    coord = _make_coord(client)
    ok = await coord._guard_build_env("建造前")
    assert ok is False
    assert coord._paused_by_env_guard is True
    assert coord._stop.is_set() is True


@pytest.mark.asyncio
async def test_runtime_verify_warehouse_dimension():
    """仓库维度校验：到达末地→True；一直主世界→False；完全无维度数据→保守 False（2026-12-13 修复）。

    旧行为「无维度数据→放行 True」会在死亡/重连瞬间读不到维度时误判「已到仓库」，
    随后在主世界逐箱 move_to 末地坐标 → 跨维度寻路死循环。现改为保守判失败（放弃本次取货）。
    """
    async def run_seq(seq, dim_seen=True):
        it = iter(seq)

        async def _live():
            try:
                return next(it)
            except StopIteration:
                return seq[-1]
        rt = SimpleNamespace(
            _get_live_dimension=_live,
            _warehouse_dims=lambda: {"world_the_end"},
            _activity=lambda *a, **k: None,
            _dim_seen=dim_seen,
        )
        return await BotRuntime._verify_warehouse_dimension(rt, timeout_s=2.5)

    assert await run_seq(["overworld", "world_the_end", "world_the_end"]) is True
    assert await run_seq(["overworld", "overworld", "overworld"]) is False
    # 2026-12-13：会上报维度的客户端读不到维度时，改为保守 False（防跨维度寻路死循环）
    assert await run_seq([None, None, None], dim_seen=True) is False
    # 旧 MCC 从不上报维度（_dim_seen=False）→ 兼容放行 True
    assert await run_seq([None, None, None], dim_seen=False) is True


@pytest.mark.asyncio
async def test_runtime_ensure_build_dimension_before_restock():
    """补货前维度守卫：已在建造维度→True；未知→放行；错误维度→传送后为真则 True。"""
    async def make(inbuild_seq, tele_ok=True):
        seq = list(inbuild_seq)

        async def _in_build():
            if seq:
                return seq.pop(0)
            return True

        async def _try_tp(reason=""):
            return tele_ok
        return SimpleNamespace(
            _in_build_dimension=_in_build,
            _try_teleport_home=_try_tp,
            _activity=lambda *a, **k: None,
        )

    assert await BotRuntime._ensure_build_dimension_before_restock(await make([True]), "x") is True
    assert await BotRuntime._ensure_build_dimension_before_restock(await make([None]), "x") is True
    # 先不在建造维度(False)，传送成功后再查为 True
    assert await BotRuntime._ensure_build_dimension_before_restock(await make([False, True]), "x") is True
    # 传送失败 → False
    assert await BotRuntime._ensure_build_dimension_before_restock(
        await make([False, False], tele_ok=False), "x") is False
