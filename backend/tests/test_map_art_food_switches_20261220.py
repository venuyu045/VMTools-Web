"""2026-12-20 食物配置双开关（自动进食 vs 自动补猪排）单元测试。"""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from vmtools_next.api.routers.build_map_art import (
    FoodConfigRequest,
    _parse_food_config,
    put_food_config,
)
from vmtools_next.core.map_art.runtime import BotRuntime
from vmtools_next.core.map_art.settings import MapArtSettings


def _make_runtime(food_cfg: dict, mcp) -> BotRuntime:
    rt = BotRuntime(
        bot_id="mf-test",
        bot_name="TestBot",
        task_id="t-food",
        block_matrix={},
        origin_x=0, origin_y=64, origin_z=0,
        mcp=mcp,
        settings=MapArtSettings(),
        food_config=food_cfg,
        enable_death_handler=False,
    )
    return rt


@pytest.mark.asyncio
async def test_eat_on_restock_off_uses_inventory_and_never_restocks():
    """开启自动进食 + 关闭自动补猪排：背包有猪排会装备；背包没有绝不触发仓库补货。"""
    mcp = AsyncMock()
    # 第 1 次快照：副手空；equip_offhand 成功；第 2 次快照：副手已有 cooked_porkchop
    mcp.get_inventory_snapshot = AsyncMock(side_effect=[
        {"data": {"items": [{"slot": 9, "type": "cooked_porkchop", "count": 10}]}},
        {"data": {"items": [{"slot": 40, "type": "cooked_porkchop", "count": 10}]}},
    ])
    mcp.equip_offhand = AsyncMock(return_value={"success": True})

    rt = _make_runtime({
        "item_id": "minecraft:cooked_porkchop",
        "auto_eat_enabled": True,
        "auto_food_restock_enabled": False,
        "auto_food_enabled": True,
    }, mcp)
    rt._do_food_restock = AsyncMock(return_value=True)

    assert await rt._ensure_food_offhand() is True
    mcp.equip_offhand.assert_awaited_once_with("minecraft:cooked_porkchop")
    rt._do_food_restock.assert_not_awaited()


@pytest.mark.asyncio
async def test_eat_on_restock_off_returns_false_when_no_food_in_inventory():
    mcp = AsyncMock()
    mcp.get_inventory_snapshot = AsyncMock(return_value={"data": {"items": []}})
    mcp.equip_offhand = AsyncMock(return_value={"success": False, "error": "not found"})

    rt = _make_runtime({
        "item_id": "minecraft:cooked_porkchop",
        "auto_eat_enabled": True,
        "auto_food_restock_enabled": False,
        "auto_food_enabled": True,
    }, mcp)
    rt._do_food_restock = AsyncMock(return_value=True)

    assert await rt._ensure_food_offhand() is False
    rt._do_food_restock.assert_not_awaited()
    assert await rt._do_food_restock() or True  # 下面直接测真实方法


@pytest.mark.asyncio
async def test_do_food_restock_blocked_when_switch_off():
    mcp = AsyncMock()
    rt = _make_runtime({
        "item_id": "minecraft:cooked_porkchop",
        "auto_eat_enabled": True,
        "auto_food_restock_enabled": False,
    }, mcp)
    rt._food_boxes = [(1, 2, 3)]
    ok = await rt._do_food_restock()
    assert ok is False
    mcp.send_chat.assert_not_awaited()


def test_legacy_auto_food_enabled_fallback():
    mcp = AsyncMock()
    rt_on = _make_runtime({"auto_food_enabled": True}, mcp)
    assert rt_on._auto_eat_enabled() is True
    assert rt_on._auto_food_restock_enabled() is True

    rt_off = _make_runtime({"auto_food_enabled": False}, mcp)
    assert rt_off._auto_eat_enabled() is False
    assert rt_off._auto_food_restock_enabled() is False


def test_parse_food_config_dual_switches_no_bool_trap():
    parsed = _parse_food_config(json.dumps({
        "auto_food_enabled": True,
        "auto_eat_enabled": True,
        "auto_food_restock_enabled": False,
    }))
    assert parsed["auto_eat_enabled"] is True
    assert parsed["auto_food_restock_enabled"] is False
    assert parsed["auto_food_enabled"] is True

    legacy = _parse_food_config(json.dumps({"auto_food_enabled": False}))
    assert legacy["auto_eat_enabled"] is False
    assert legacy["auto_food_restock_enabled"] is False
    assert legacy["auto_food_enabled"] is False


def test_put_food_config_persists_split_switches(monkeypatch):
    saved = {}
    fake_task = SimpleNamespace(task_id="t1")

    class _FakeQuery:
        def filter(self, *args, **kwargs):
            return self
        def first(self):
            return fake_task

    class _FakeDB:
        def query(self, _model):
            return _FakeQuery()

    monkeypatch.setattr(
        "vmtools_next.api.routers.build_map_art._load_global_food_config",
        lambda _db: {"food_boxes": [{"x": 1, "y": 2, "z": 3}], "auto_food_enabled": True},
    )
    monkeypatch.setattr(
        "vmtools_next.api.routers.build_map_art._save_global_food_config",
        lambda _db, cfg: saved.update(cfg),
    )

    resp = put_food_config(
        "t1",
        FoodConfigRequest(
            item_id="minecraft:cooked_porkchop",
            go_command="/ehomes zhurou",
            wait_after_go_ms=5000,
            auto_eat_enabled=True,
            auto_food_restock_enabled=False,
            eat_threshold_food=15,
            eat_threshold_health=15,
        ),
        db=_FakeDB(),
        user=SimpleNamespace(role="site_admin"),
    )
    assert resp["status"] == "ok"
    assert saved["auto_eat_enabled"] is True
    assert saved["auto_food_restock_enabled"] is False
    assert saved["auto_food_enabled"] is True
    assert saved["food_boxes"] == [{"x": 1, "y": 2, "z": 3}]
