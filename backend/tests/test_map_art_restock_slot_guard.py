"""2026-12-20 背包满无空槽 → 补货空转 → 三振暂停 防复发回归测试。

生产背景：mf-001 主背包 36/36 槽全是任务材料 → ``ShulkerRestocker.restock_material``
的 ``_has_free_slot()`` 为 False 直接 return 0（不写 item_error_details）→
``_do_full_restock`` 连续 3 次「全量补货后仍缺」零收获 → ``_no_gain_cycles>=3`` →
``_restock_exhausted=True`` → 环境守卫暂停。

覆盖：
1. ``_make_room_by_dropping_task_material``：无空槽 → 丢数量最大任务材料的整组 → 有槽；
   食物/工具绝不丢；有足够空槽时直接返回 0。
2. ``ShulkerRestocker.restock_material`` 无空槽分支：item_error_details 写入
   「背包已满（无空槽）未取货」并置 _no_slot_blocked（reset_drained 清零）。
3. ``_do_full_restock`` 零收获原因是「背包无空槽」→ 不累加 _no_gain_cycles、不置耗尽。
4. ``ensure_region_supply`` 槽位预算用真实背包占槽（36-count_free_slots）扣除，防再次撑满 36 槽。
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from vmtools_next.core.map_art_restock import ShulkerRestocker
from vmtools_next.core.map_art.runtime import BotRuntime


def _full_inv(item: str = "white_concrete", count: int = 64):
    """36 个主背包槽全占的背包快照（无空槽）。"""
    return [{"slot": i, "type": item, "count": count} for i in range(36)]


class _FakeInvMcp:
    """带「丢弃后从快照移除」状态的最小 MCP 替身（供腾槽 helper 单测）。"""

    def __init__(self, items):
        self.items = [dict(x) for x in items]
        self.drops: list[tuple] = []

    async def get_inventory_snapshot(self, inventory_id: int = 0):
        return {"data": {"items": [dict(x) for x in self.items]}}

    async def drop_inventory_item(self, item, count, slot_id=None):
        self.drops.append((item, count, slot_id))
        self.items = [x for x in self.items if x.get("slot") != slot_id]
        return {"success": True}


def _make_rt(mcp, region: dict | None = None) -> BotRuntime:
    rt = BotRuntime(
        bot_id="mf-t", bot_name="mf-t", task_id="t-slot-guard",
        block_matrix={}, origin_x=0, origin_y=320, origin_z=0,
        mcp=mcp, enable_death_handler=False,
    )
    rt._region_materials = dict(region or {})
    return rt


def _fast_sleep(monkeypatch):
    async def _noop(*_a, **_k):
        return None
    monkeypatch.setattr(asyncio, "sleep", _noop)


# ── 1) 腾槽 helper ──────────────────────────────────────────────────────────


def test_make_room_drops_largest_task_color_whole_stacks_and_never_food_or_tool():
    items = (
        [{"slot": i, "type": "white_concrete", "count": 64} for i in range(20)]
        + [{"slot": i, "type": "black_concrete", "count": 64} for i in range(20, 34)]
        + [
            {"slot": 34, "type": "diamond_pickaxe", "count": 1},
            {"slot": 35, "type": "cooked_porkchop", "count": 5},
        ]
    )
    mcp = _FakeInvMcp(items)
    rt = _make_rt(mcp, {"white_concrete": 5000, "black_concrete": 5000})

    n = asyncio.run(rt._make_room_by_dropping_task_material(want_slots=4))

    assert n == 4
    # 优先「当前数量最大」的 white_concrete（1280 > 896），整组丢 4 槽
    assert [d[0] for d in mcp.drops] == ["white_concrete"] * 4
    assert [d[1] for d in mcp.drops] == [64] * 4
    assert sorted(d[2] for d in mcp.drops) == [0, 1, 2, 3]
    # 绝不动食物 / 工具
    dropped_items = {d[0] for d in mcp.drops}
    assert "cooked_porkchop" not in dropped_items
    assert "diamond_pickaxe" not in dropped_items
    # 腾槽后确实有空槽（36 满 → 4 空）
    assert asyncio.run(rt.count_free_slots()) == 4
    assert any("丢弃" in e["message"] for e in rt.activity.recent())


def test_make_room_returns_zero_when_free_slots_already_enough():
    mcp = _FakeInvMcp([{"slot": 0, "type": "white_concrete", "count": 64}])
    rt = _make_rt(mcp, {"white_concrete": 5000})

    n = asyncio.run(rt._make_room_by_dropping_task_material(want_slots=4))

    assert n == 0
    assert mcp.drops == []


# ── 2) 无空槽时 item_error_details / 可判定标志 ────────────────────────────


def test_restock_material_no_slot_writes_error_detail_and_flag():
    mcp = AsyncMock()
    mcp.get_inventory_snapshot = AsyncMock(return_value={"data": {"items": _full_inv()}})
    logs: list[tuple[str, str]] = []
    restocker = ShulkerRestocker(
        mcp=mcp,
        check_inventory=AsyncMock(return_value=0),
        move_to_cb=AsyncMock(return_value=True),
        activity_cb=lambda lv, msg: logs.append((lv, msg)),
        log_prefix="mf-test",
    )

    got = asyncio.run(restocker.restock_material("blue_concrete", 64, [(1, 2, 3)]))

    assert got == 0
    assert restocker.item_error_details.get("blue_concrete") == "背包已满（无空槽）未取货"
    assert restocker._no_slot_blocked is True
    assert restocker.no_slot_blocked is True
    mcp.open_container_at.assert_not_called()

    restocker.reset_drained()
    assert restocker._no_slot_blocked is False
    assert restocker.item_error_details == {}


# ── 3) 零收获但原因是背包无空槽 → 不累加 _no_gain_cycles ───────────────────


def test_full_restock_no_slot_does_not_increment_no_gain_cycles(monkeypatch):
    _fast_sleep(monkeypatch)
    mcp = AsyncMock()
    # 36 槽全是「非本区需求」的 white_concrete → 丢任务材料也无从可丢 → 仍无空槽
    mcp.get_inventory_snapshot = AsyncMock(return_value={"data": {"items": _full_inv()}})
    mcp.get_player_state = AsyncMock(return_value={
        "dimension": "the_end", "health": 20,
        "location": {"x": 132, "y": 50, "z": -1},
    })
    mcp.send_command_checked = AsyncMock(return_value={"success": True})
    mcp.send_chat = AsyncMock(return_value={"success": True})
    mcp.drop_inventory_item = AsyncMock(return_value={"success": True})

    rt = BotRuntime(
        bot_id="mf-t", bot_name="mf-t", task_id="t1",
        block_matrix={}, origin_x=0, origin_y=320, origin_z=0,
        mcp=mcp,
        supply_config={
            "go": "/ehomes mdssj", "save": "/esethome dth", "return": "/ehomes dth",
            "use_item_commands": True, "item_commands": {"blue": "/ehomes lanse"},
        },
        supply_boxes={"minecraft:blue_concrete": [(132, 49, -4)]},
        enable_death_handler=False,
    )
    rt._region_materials = {"blue_concrete": 100}
    rt._restock_stacks = 1
    rt._item_teleport_wait_s = 0.0
    rt._no_gain_cycles = 2          # 差 1 次就三振 → 若误累加会被置 _restock_exhausted
    rt._refresh_supply_cfg = AsyncMock()
    rt._ensure_build_dimension_before_restock = AsyncMock(return_value=True)
    rt._verify_warehouse_dimension = AsyncMock(return_value=True)
    rt._in_build_dimension = AsyncMock(return_value=True)

    ok = asyncio.run(rt._do_full_restock("blue_concrete"))

    assert ok is False
    assert rt._no_gain_cycles == 2          # 不累加
    assert rt._restock_exhausted is False   # 不置耗尽
    assert rt._stopped is False
    assert any("背包无空槽" in e["message"] for e in rt.activity.recent())


# ── 4) ensure_region_supply 槽位预算扣除已有 have 占的槽 ────────────────────


def test_ensure_region_supply_budget_accounts_for_real_occupied_slots(monkeypatch):
    """真实背包占 20 槽（used=36-count_free_slots=20，含 norm_need 之色的 have 1280）→
    可补预算 = 30-20=10 槽 → 1720 块需拆 3 批（旧逻辑只按 to_fetch 算 → 1 批撑满）。"""
    _fast_sleep(monkeypatch)

    class _FakeRestocker:
        aborted = False

        def reset_drained(self):
            pass

        async def restock_material(self, item_id, target, boxes):
            return int(target)

    mcp = AsyncMock()
    occupied = [{"slot": i, "type": "blue_concrete", "count": 64} for i in range(20)]
    mcp.get_inventory_snapshot = AsyncMock(return_value={"data": {"items": occupied}})
    mcp.send_command_checked = AsyncMock(return_value={"success": True})
    mcp.send_chat = AsyncMock(return_value={"success": True})

    rt = BotRuntime(
        bot_id="mf-t", bot_name="mf-t", task_id="t-budget",
        block_matrix={}, origin_x=0, origin_y=320, origin_z=0,
        mcp=mcp, enable_death_handler=False,
        supply_boxes={"blue_concrete": [(1, 50, 1)]},
    )
    rt._region_materials = {"blue_concrete": 3000}
    rt._check_inventory_level = AsyncMock(return_value=1280)
    rt._free_slots_if_needed = AsyncMock(return_value=0)
    rt._ensure_build_dimension_before_restock = AsyncMock(return_value=True)
    rt._verify_warehouse_dimension = AsyncMock(return_value=True)
    rt._in_build_dimension = AsyncMock(return_value=True)
    rt._refresh_supply_cfg = AsyncMock()
    rt._get_restocker = lambda: _FakeRestocker()

    stat = asyncio.run(rt.ensure_region_supply({"blue_concrete": 3000}, slot_budget=30))

    # 30 槽预算 - 真实背包占用的 20 槽 = 10 槽/批；1720 块 = 27 槽 → 必须拆成多批
    assert stat.get("batches", 0) >= 3
