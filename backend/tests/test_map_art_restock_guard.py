"""ShulkerRestocker 取货「实时环境守卫」+ BotRuntime 死亡处理开关 单元测试（2026-12-13）。

背景（生产现场证据）：bot 死亡后，补货取货循环仍在**主世界**对**末地仓库**箱子坐标
反复 `move_to shulker(112,49,-4)`（日志 reason=bot_dead / timeout），造成
「主世界反复意图寻路末地仓库」死循环。

修复：
  1) ShulkerRestocker 每次逐箱寻路前调用 guard_cb，校验「bot 在世 + 仍在仓库维度」，
     不满足立即置 aborted 并中止整趟取货（不再对后续箱子 move_to、不再直接开箱）；
  2) BotRuntime 允许 enable_death_handler=False，由 MapArtSweeperCoordinator 统一处理死亡，
     消除两套死亡恢复并发冲突。

本测试用轻量 Fake，不依赖真实服务器。
"""
import inspect
import sys
from pathlib import Path
from types import SimpleNamespace

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
import _stub_env
_stub_env.install()

import pytest

from vmtools_next.core.map_art_restock import ShulkerRestocker


class _FakeMCP:
    def __init__(self):
        self.opened = []

    async def get_inventory_snapshot(self, inventory_id=0):
        return {"items": []}  # 全空 -> 有空槽

    async def open_container_at(self, x, y, z, timeout_ms=15000):
        self.opened.append((x, y, z))
        return {"container_id": "cid-1", "slot_count": 27, "block_name": "shulker_box"}

    async def withdraw_container_item(self, item_id, count, container_id):
        return {"success": True}

    async def close_container(self, container_id):
        return {"success": True}


@pytest.mark.asyncio
async def test_restocker_aborts_before_move_when_guard_fails():
    """守卫失败（死亡/维度丢失）→ 不调用 move_to、不开箱，直接中止。"""
    calls = {"move": 0, "open": 0}
    mcp = _FakeMCP()

    async def _move(x, y, z):
        calls["move"] += 1
        return True

    async def _check(i):
        return 0

    async def _guard(where):
        return False

    r = ShulkerRestocker(mcp=mcp, check_inventory=_check, move_to_cb=_move, guard_cb=_guard)
    got = await r.restock_material("white_concrete", 64, [(112, 49, -4)])
    assert got == 0
    assert r.aborted is True
    assert calls["move"] == 0
    assert len(mcp.opened) == 0


@pytest.mark.asyncio
async def test_restocker_proceeds_when_guard_ok():
    """守卫通过 → 正常 move_to 到箱子（守卫不误伤正常补货）。"""
    calls = {"move": 0}

    async def _move(x, y, z):
        calls["move"] += 1
        return True

    async def _check(i):
        return 0

    async def _guard(where):
        return True

    r = ShulkerRestocker(mcp=_FakeMCP(), check_inventory=_check, move_to_cb=_move, guard_cb=_guard)
    await r.restock_material("white_concrete", 64, [(112, 49, -4)])
    assert r.aborted is False
    assert calls["move"] >= 1


@pytest.mark.asyncio
async def test_guard_restock_env_death_and_wrong_dim():
    """_guard_restock_env：在世且仓库维度→True；死亡/维度不符/无位置→False。"""
    from vmtools_next.core.map_art.runtime import BotRuntime

    def make(health, dim, loc=True):
        mcp = SimpleNamespace()

        async def _gps():
            return {
                "success": True,
                "health": health,
                "location": {"x": 0, "y": 64, "z": 0} if loc else None,
                "dimension": dim,
            }

        mcp.get_player_state = _gps
        rt = BotRuntime.__new__(BotRuntime)
        rt.mcp = mcp
        rt._whitelist_dims = {"world_the_end"}
        rt._supply_cfg = {}
        rt._activity = lambda *a, **k: None
        return rt

    assert await BotRuntime._guard_restock_env(make(20, "world_the_end"), "t") is True
    assert await BotRuntime._guard_restock_env(make(0, "world_the_end"), "t") is False      # 死亡
    assert await BotRuntime._guard_restock_env(make(20, "overworld"), "t") is False         # 维度错
    assert await BotRuntime._guard_restock_env(
        make(20, "world_the_end", loc=False), "t") is False                                 # 无位置


def test_botruntime_enable_death_handler_param():
    """BotRuntime 必须提供 enable_death_handler（默认 True，print 模式可传 False 关闭双恢复）。"""
    from vmtools_next.core.map_art.runtime import BotRuntime

    sig = inspect.signature(BotRuntime.__init__)
    assert "enable_death_handler" in sig.parameters
    assert sig.parameters["enable_death_handler"].default is True
