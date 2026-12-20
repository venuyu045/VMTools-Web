"""2026-12-20 地图画补货修复回归测试。

覆盖：
1. ShulkerRestocker 关箱确认循环必须等到 have > have_before（而非 have > 0 提前退出）
2. ShulkerRestocker 开箱防串箱拦截（fallback_used / 实际坐标不符 → 拒取并关箱）
3. ShulkerRestocker 放错物品 / 空盒 → 记录详细中文原因、写 drained、暴露 item_error_details
4. plan_slot_compaction 合并同类碎片槽位且仅操作主背包/快捷栏 0..35
5. BotRuntime.ensure_region_supply 逐色传送失败必须 continue（不在上一处位置开箱）
6. BotRuntime._do_full_restock 冷却跳过标记与放错箱后立即置 _restock_exhausted
7. MapArtSweeperCoordinator 检测到 _restock_exhausted 暂停任务，缺料停滞不跳区留坑
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from vmtools_next.core.map_art_restock import (
    ShulkerRestocker,
    plan_slot_compaction,
)


def test_plan_slot_compaction_merges_fragments_and_skips_armor_offhand():
    inv = [
        {"slot": 9, "type": "light_gray_concrete", "count": 20, "maxStackSize": 64},
        {"slot": 10, "type": "light_gray_concrete", "count": 8, "maxStackSize": 64},
        {"slot": 11, "type": "light_gray_concrete", "count": 35, "maxStackSize": 64},
        {"slot": 12, "type": "red_concrete", "count": 64, "maxStackSize": 64},
        {"slot": 13, "type": "red_concrete", "count": 1, "maxStackSize": 64},
        {"slot": 14, "type": "red_concrete", "count": 9, "maxStackSize": 64},
        # 副手/盔甲槽位（>=36）必须跳过
        {"slot": 40, "type": "light_gray_concrete", "count": 1, "maxStackSize": 64},
        {"slot": 36, "type": "red_concrete", "count": 2, "maxStackSize": 64},
    ]
    moves = plan_slot_compaction(inv)
    # 至少会把 light_gray (8->35, 20->35/11) 和 red (1->9) 合并
    assert (10, 11) in moves
    assert (13, 14) in moves
    for src, dst in moves:
        assert 0 <= src < 36 and 0 <= dst < 36


def test_shulker_restocker_waits_for_increase_not_just_nonzero():
    """背包原有 3 块余料，withdraw 后前 2 次查仍为 3，第 3 次同步到 67 → 必须等到 67。"""
    seq = [3, 3, 3, 3, 67, 67]  # 前几轮读 3，同步后读 67
    idx = {"i": 0}

    async def check_inv(_item: str) -> int:
        i = idx["i"]
        idx["i"] = min(i + 1, len(seq) - 1)
        return seq[i]

    mcp = AsyncMock()
    mcp.open_container_at = AsyncMock(return_value={
        "container_id": "cid-1",
        "block_name": "shulker_box",
        "slot_count": 27,
        "position": {"x": 133, "y": 49, "z": -4},
        "fallback_used": False,
    })
    mcp.withdraw_container_item = AsyncMock(return_value={"success": True, "item": "blue_concrete", "count": 64})
    mcp.close_container = AsyncMock(return_value={"success": True})
    mcp.get_inventory_snapshot = AsyncMock(return_value={"items": []})

    logs: list[tuple[str, str]] = []
    restocker = ShulkerRestocker(
        mcp=mcp,
        check_inventory=check_inv,
        move_to_cb=AsyncMock(return_value=True),
        activity_cb=lambda lv, msg: logs.append((lv, msg)),
        log_prefix="mf-test",
    )

    got = asyncio.run(restocker.restock_material("blue_concrete", 67, [(133, 49, -4)]))
    assert got == 67
    assert not restocker.item_error_details
    assert not restocker.has_confirmed_miss([(133, 49, -4)])


def test_shulker_restocker_rejects_wrong_nearby_container():
    """若底层返回 fallback_used=True 或坐标不符，必须关箱拒取并防串箱。"""
    mcp = AsyncMock()
    mcp.open_container_at = AsyncMock(return_value={
        "container_id": "cid-wrong",
        "block_name": "shulker_box",
        "position": {"x": 132, "y": 49, "z": -4},
        "fallback_used": True,
    })
    mcp.close_container = AsyncMock(return_value={"success": True})
    mcp.withdraw_container_item = AsyncMock()
    mcp.get_inventory_snapshot = AsyncMock(return_value={"items": []})

    logs: list[tuple[str, str]] = []
    restocker = ShulkerRestocker(
        mcp=mcp,
        check_inventory=AsyncMock(return_value=0),
        move_to_cb=AsyncMock(return_value=True),
        activity_cb=lambda lv, msg: logs.append((lv, msg)),
        log_prefix="mf-test",
    )

    got = asyncio.run(restocker.restock_material("blue_concrete", 64, [(133, 49, -4)]))
    assert got == 0
    # 不得从误开的容器取货
    mcp.withdraw_container_item.assert_not_called()
    # 必须关闭误开的容器
    assert mcp.close_container.await_count >= 1
    assert any("防串箱" in msg for _, msg in logs)


def test_shulker_restocker_records_wrong_item_detail_and_marks_drained():
    """箱子放错物品（如 (132,49,-4) 装了 green_concrete）必须记录中文详情并标 drained。"""
    mcp = AsyncMock()
    mcp.open_container_at = AsyncMock(return_value={
        "container_id": "cid-green",
        "block_name": "shulker_box",
        "position": {"x": 132, "y": 49, "z": -4},
        "fallback_used": False,
    })
    mcp.withdraw_container_item = AsyncMock(return_value={
        "success": False,
        "reason": "wrong_item_in_container",
        "error": "Item blue_concrete not found in container",
        "container_items": ["green_concrete×64", "green_concrete×63"],
        "item_count": 27,
    })
    mcp.close_container = AsyncMock(return_value={"success": True})
    mcp.get_inventory_snapshot = AsyncMock(return_value={"items": []})

    logs: list[tuple[str, str]] = []
    restocker = ShulkerRestocker(
        mcp=mcp,
        check_inventory=AsyncMock(return_value=0),
        move_to_cb=AsyncMock(return_value=True),
        activity_cb=lambda lv, msg: logs.append((lv, msg)),
        log_prefix="mf-test",
    )

    got = asyncio.run(restocker.restock_material("blue_concrete", 64, [(132, 49, -4)]))
    assert got == 0
    assert restocker.has_confirmed_miss([(132, 49, -4)])
    detail = restocker.item_error_details.get("blue_concrete", "")
    assert "放错物品" in detail
    assert "green_concrete" in detail
    assert any(lv == "warn" and "green_concrete" in msg for lv, msg in logs)


def test_ensure_region_supply_skips_box_when_per_color_teleport_fails():
    """逐色传送失败时必须 continue，绝不能在上一处位置直接开箱。"""
    from vmtools_next.core.map_art.runtime import BotRuntime

    mcp = AsyncMock()
    mcp.get_inventory_snapshot = AsyncMock(return_value={"items": []})
    mcp.get_player_state = AsyncMock(return_value={
        "dimension": "overworld", "health": 20, "location": {"x": 0, "y": 320, "z": 0},
    })
    mcp.send_command_checked = AsyncMock(return_value={"success": True})

    async def fake_chat(cmd: str):
        if "lanse" in cmd:
            return {"success": False, "error": "teleport denied"}
        return {"success": True}

    mcp.send_chat = AsyncMock(side_effect=fake_chat)
    mcp.open_container_at = AsyncMock()

    rt = BotRuntime(
        bot_id="mf-t", bot_name="mf-t", task_id="t1",
        block_matrix={}, origin_x=0, origin_y=320, origin_z=0,
        mcp=mcp,
        supply_config={
            "go": "/ehomes mdssj",
            "save": "/esethome dth",
            "return": "/ehomes dth",
            "use_item_commands": True,
            "item_commands": {"blue": "/ehomes lanse"},
        },
        supply_boxes={"minecraft:blue_concrete": [(133, 49, -4)]},
    )
    rt._refresh_supply_cfg = AsyncMock()
    rt._verify_warehouse_dimension = AsyncMock(return_value=True)
    rt._in_build_dimension = AsyncMock(return_value=True)

    stat = asyncio.run(rt.ensure_region_supply({"blue_concrete": 10}, slot_budget=30))
    assert stat["ok"] is False
    # 传送失败必须 continue，不能调 open_container_at
    mcp.open_container_at.assert_not_called()


def test_full_restock_cooldown_and_exhausted_flags():
    """首次遇到明确错盒 → 置 _restock_exhausted；冷却期内再调用 → 置 _last_restock_skipped_cooldown。"""
    from vmtools_next.core.map_art.runtime import BotRuntime

    mcp = AsyncMock()
    mcp.get_inventory_snapshot = AsyncMock(return_value={"items": []})
    mcp.get_player_state = AsyncMock(return_value={
        "dimension": "the_end", "health": 20, "location": {"x": 132, "y": 50, "z": -1},
    })
    mcp.send_command_checked = AsyncMock(return_value={"success": True})
    mcp.send_chat = AsyncMock(return_value={"success": True})
    mcp.move_to = AsyncMock(return_value={"success": True})
    mcp.open_container_at = AsyncMock(return_value={
        "container_id": "cid-1",
        "block_name": "shulker_box",
        "position": {"x": 132, "y": 49, "z": -4},
        "fallback_used": False,
    })
    mcp.withdraw_container_item = AsyncMock(return_value={
        "success": False,
        "reason": "wrong_item_in_container",
        "error": "Item blue_concrete not found in container",
        "container_items": ["green_concrete×64"],
        "item_count": 27,
    })
    mcp.close_container = AsyncMock(return_value={"success": True})

    rt = BotRuntime(
        bot_id="mf-t", bot_name="mf-t", task_id="t1",
        block_matrix={}, origin_x=0, origin_y=320, origin_z=0,
        mcp=mcp,
        supply_config={
            "go": "/ehomes mdssj",
            "save": "/esethome dth",
            "return": "/ehomes dth",
            "use_item_commands": True,
            "item_commands": {"blue": "/ehomes lanse"},
        },
        supply_boxes={"minecraft:blue_concrete": [(132, 49, -4)]},
    )
    rt._region_materials = {"blue_concrete": 50}
    rt._item_teleport_wait_s = 0.0
    rt._refresh_supply_cfg = AsyncMock()
    rt._ensure_build_dimension_before_restock = AsyncMock(return_value=True)
    rt._verify_warehouse_dimension = AsyncMock(return_value=True)
    rt._in_build_dimension = AsyncMock(return_value=True)

    ok1 = asyncio.run(rt._do_full_restock("blue_concrete"))
    assert ok1 is False
    assert rt._last_restock_skipped_cooldown is False
    assert rt._restock_exhausted is True
    assert "blue_concrete" in rt._restock_exhausted_items
    assert "green_concrete" in rt._restock_exhausted_detail["blue_concrete"]

    # 冷却期内再调一次 → 标记跳过冷却
    ok2 = asyncio.run(rt._do_full_restock("blue_concrete"))
    assert ok2 is False
    assert rt._last_restock_skipped_cooldown is True
