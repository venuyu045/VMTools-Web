"""全量补货（_do_full_restock）逐色传送单元测试（2026-12-14）。

背景（生产现场）：地图画任务配置了「每色自定义补货指令」item_commands
（如 ``light_blue → /ehomes danlanse``），但建造中引擎报缺料触发的全量补货
（``_do_full_restock``）原本只发一次仓库锚点 go（``/ehomes mdssj``），随后对每种
颜色用 ``ShulkerRestocker`` 逐箱 ``move_to`` 寻路取货——用户看到 bot「传过去只拿
一个颜色，之后一路走路去另一个颜色的潜影盒」。修复后：逐色模式对每种颜色分别
发对应传送指令（``_restock_position_for_color``）。

本测试用 FakeAgent + FakeRestocker（无真实服务器 / Node / 容器）。
"""
import sys
from pathlib import Path

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

import _stub_env

_stub_env.install()

import pytest

from fake_agent import FakeAgent
from vmtools_next.core.map_art.runtime import BotRuntime
from vmtools_next.core.map_art.settings import MapArtSettings


class FakeRestocker:
    """取货执行器替身：记录「被要求取货的颜色」，立即"取满"，避免真实开箱/寻路。"""

    def __init__(self):
        self.aborted = False
        self.calls: list[dict] = []

    def reset_drained(self):
        pass

    async def restock_material(self, item_id, target, boxes):
        self.calls.append({
            "item": item_id,
            "target": int(target),
            "boxes": [tuple(b) for b in (boxes or [])],
        })
        return int(target)


async def _verify_ok(timeout_s=8.0):
    return True


def _make_runtime(supply_config=None, region_materials=None, supply_boxes=None):
    client = FakeAgent("b", held="stone")
    rt = BotRuntime(
        bot_id="b", bot_name="B", task_id="t-percolor",
        block_matrix={}, origin_x=0, origin_y=64, origin_z=0,
        mcp=client, settings=MapArtSettings.load(),
        supply_config=supply_config,
        supply_boxes=supply_boxes,
    )
    # 直接预置区域需求，跳过 work_bounds()（printer 桥接也是这么注入的）。
    rt._region_materials = dict(region_materials or {})
    rt._supply_boxes = dict(supply_boxes or {})
    rt._last_restock_at = 0.0
    rt._item_teleport_wait_s = 0.0
    # 维度守卫有专门测试（test_map_art_dimension_guard.py）覆盖；此处桩化为立即通过，
    # 避免 FakeAgent 无 dimension 时 _verify_warehouse_dimension 等满真实超时。
    rt._verify_warehouse_dimension = _verify_ok
    # 避免热加载真的查库（无对应任务 → 空），保留构造时注入的 item_commands。
    rt.store.load_supply_config_only = lambda: {}

    fake = FakeRestocker()
    rt._get_restocker = lambda: fake
    return rt, client, fake


async def _dim_ok(reason=""):
    return True


def _fast_sleep(monkeypatch):
    async def _noop(*_a, **_k):
        return None
    import vmtools_next.core.map_art.runtime as rtmod
    monkeypatch.setattr(rtmod.asyncio, "sleep", _noop)


@pytest.mark.asyncio
async def test_full_restock_per_color_sends_each_color_command(monkeypatch):
    """逐色模式：每种颜色都应发对应 item_command，且不再发仓库锚点 go。"""
    _fast_sleep(monkeypatch)
    sc = {
        "go": "/ehomes mdssj", "save": "/esethome dth",
        "return": "/ehomes dth", "return_fixed": "/ehomes mapart",
        "item_commands": {
            "black": "/ehomes heise",
            "blue": "/ehomes lanse",
            "red": "/ehomes hongse",
        },
        "use_item_commands": True,
    }
    region = {"black_concrete": 64, "blue_concrete": 64, "red_concrete": 64}
    boxes = {c: [(1, 50, 1)] for c in region}
    rt, client, fake = _make_runtime(sc, region, boxes)
    rt._ensure_build_dimension_before_restock = _dim_ok

    await rt._do_full_restock("black_concrete")

    assert "/ehomes heise" in client.chats, f"black 应发逐色指令，实际={client.chats}"
    assert "/ehomes lanse" in client.chats, f"blue 应发逐色指令，实际={client.chats}"
    assert "/ehomes hongse" in client.chats, f"red 应发逐色指令，实际={client.chats}"
    # 逐色模式绝不再发仓库锚点（正是用户抱怨的"传到一个地方再走路"的根源）
    assert "/ehomes mdssj" not in client.chats, f"逐色模式不应发锚点，实际={client.chats}"
    # 三种颜色都被要求取货
    assert {c["item"] for c in fake.calls} == {
        "black_concrete", "blue_concrete", "red_concrete"}


@pytest.mark.asyncio
async def test_full_restock_batch_mode_sends_anchor_once(monkeypatch):
    """非逐色模式（未配 item_commands）：只发一次仓库锚点 go，不逐色（保持原行为）。"""
    _fast_sleep(monkeypatch)
    sc = {"go": "/ehomes mdssj", "save": "/esethome dth",
          "return": "/ehomes dth", "return_fixed": "/ehomes mapart"}
    region = {"black_concrete": 64, "blue_concrete": 64}
    boxes = {c: [(1, 50, 1)] for c in region}
    rt, client, fake = _make_runtime(sc, region, boxes)
    rt._ensure_build_dimension_before_restock = _dim_ok

    await rt._do_full_restock("black_concrete")

    assert client.chats.count("/ehomes mdssj") == 1, f"锚点应只发一次，实际={client.chats}"
    assert not any(c.startswith("/ehomes heise") for c in client.chats)
    assert {c["item"] for c in fake.calls} == {"black_concrete", "blue_concrete"}


@pytest.mark.asyncio
async def test_full_restock_partial_per_color_falls_back_to_anchor(monkeypatch):
    """部分颜色配了逐色、其余没配：配的发对应指令，没配的回退仓库锚点（每轮仅一次）。"""
    _fast_sleep(monkeypatch)
    sc = {"go": "/ehomes mdssj", "save": "/esethome dth",
          "return": "/ehomes dth", "return_fixed": "/ehomes mapart",
          "item_commands": {"black": "/ehomes heise"}, "use_item_commands": True}
    region = {"black_concrete": 64, "blue_concrete": 64, "red_concrete": 64}
    boxes = {c: [(1, 50, 1)] for c in region}
    rt, client, fake = _make_runtime(sc, region, boxes)
    rt._ensure_build_dimension_before_restock = _dim_ok

    await rt._do_full_restock("black_concrete")

    assert "/ehomes heise" in client.chats          # 配了逐色的发指令
    assert client.chats.count("/ehomes mdssj") == 1  # 没配的回退锚点仅一次
    assert "/ehomes lanse" not in client.chats
    assert {c["item"] for c in fake.calls} == {
        "black_concrete", "blue_concrete", "red_concrete"}


_16_COLORS = (
    "white", "gray", "light_gray", "black", "brown", "red", "orange", "yellow",
    "lime", "green", "cyan", "light_blue", "blue", "purple", "magenta", "pink",
)


def _prep_region_supply_rt(rt):
    """ensure_region_supply 测试桩：背包 0 存量 / 不需腾槽 / 建造维度直接通过。"""
    rt._ensure_build_dimension_before_restock = _dim_ok

    async def _inv(_item):
        return 0

    rt._check_inventory_level = _inv

    async def _free(*a, **k):
        return 0

    rt._free_slots_if_needed = _free
    return rt


@pytest.mark.asyncio
async def test_ensure_region_supply_global_commands_falls_back_to_anchor_for_stone(monkeypatch):
    """M1 回归：全局 16 色 item_commands → use_item_commands=True 时，非 16 色材料
    （stone）在 ensure_region_supply 逐色分支必须回退仓库锚点 go，不能被 skip。"""
    _fast_sleep(monkeypatch)
    sc = {"go": "/ehomes mdssj", "save": "/esethome dth", "return": "/ehomes dth",
          "return_fixed": "/ehomes mapart",
          "item_commands": {c: f"/ehomes {c}" for c in _16_COLORS},
          "use_item_commands": True}
    rt, client, fake = _make_runtime(sc, {"stone": 64}, {"stone": [(1, 50, 1)]})
    _prep_region_supply_rt(rt)

    stat = await rt.ensure_region_supply(
        {"stone": 64}, slot_budget=30, per_color_homes=False)

    assert stat["ok"] is True
    assert stat["fetched"].get("stone", 0) >= 64
    assert "/ehomes mdssj" in client.chats


@pytest.mark.asyncio
async def test_ensure_region_supply_global_commands_mixed_color_and_stone(monkeypatch):
    """M1 回归：有全局 16 色时 white 仍走逐色指令，stone 走锚点回退，两者都能取到。"""
    _fast_sleep(monkeypatch)
    sc = {"go": "/ehomes mdssj", "save": "/esethome dth", "return": "/ehomes dth",
          "return_fixed": "/ehomes mapart",
          "item_commands": {c: f"/ehomes {c}" for c in _16_COLORS},
          "use_item_commands": True}
    need = {"white_concrete": 64, "stone": 64}
    boxes = {c: [(1, 50, 1)] for c in need}
    rt, client, fake = _make_runtime(sc, need, boxes)
    _prep_region_supply_rt(rt)

    stat = await rt.ensure_region_supply(need, slot_budget=30, per_color_homes=False)

    assert stat["ok"] is True
    assert stat["fetched"].get("white_concrete", 0) >= 64
    assert stat["fetched"].get("stone", 0) >= 64
    assert "/ehomes white" in client.chats   # 16 色内：逐色指令
    assert "/ehomes mdssj" in client.chats   # 非 16 色：仓库锚点回退（每批一次）
