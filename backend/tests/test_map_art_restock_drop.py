"""test_map_art_restock_drop.py — 无 /clear 动态差额补货 + 杂物丢弃（需求 1.2）纯逻辑单测。

覆盖：
  1. differential_need：只取「目标需求 - 当前存量」差额，只含差额 > 0 的色。
  2. is_keep_item：工具/食物/建造材料白名单绝不当杂物。
  3. select_junk_to_drop：仅当空闲槽 < 阈值才动作；逐件判断、绝不丢白名单物品。
"""
from __future__ import annotations

from vmtools_next.core.map_art_restock import (
    differential_need,
    is_keep_item,
    select_junk_to_drop,
)


def test_differential_need_only_positive():
    need = {"white_concrete": 100, "black_concrete": 64, "red_concrete": 10}
    have = {"white_concrete": 40, "black_concrete": 64, "red_concrete": 0}
    diff = differential_need(need, have)
    assert diff == {"white_concrete": 60, "red_concrete": 10}
    # 已满足（zero 差额）不进清单
    assert "black_concrete" not in diff


def test_is_keep_item_whitelist():
    # 工具 / 食物 / 建造材料 / 任务材料
    assert is_keep_item("minecraft:diamond_pickaxe")
    assert is_keep_item("iron_shovel")
    assert is_keep_item("cooked_porkchop")
    assert is_keep_item("minecraft:red_concrete")
    assert is_keep_item("oak_planks")
    assert is_keep_item("glass")
    assert is_keep_item("white_wool")
    assert is_keep_item("task_color_x", keep={"task_color_x"})
    # 典型怪物掉落杂物 → 不保留
    assert not is_keep_item("rotten_flesh")
    assert not is_keep_item("bone")
    assert not is_keep_item("string")
    assert not is_keep_item("gunpowder")
    assert not is_keep_item("spider_eye")


def test_select_junk_no_action_when_plenty_free_slots():
    inv = [
        {"item": "rotten_flesh", "count": 10, "slot": 5},
        {"item": "white_concrete", "count": 64, "slot": 6},
    ]
    # 空闲槽足够 → 不丢任何东西
    assert select_junk_to_drop(inv, keep={"white_concrete"}, free_slots=20, threshold=8) == []


def test_select_junk_drops_only_junk_when_slots_low():
    inv = [
        {"item": "minecraft:rotten_flesh", "count": 12, "slot": 5},
        {"item": "bone", "count": 3, "slot": 6},
        {"item": "diamond_pickaxe", "count": 1, "slot": 7},   # 工具，绝不丢
        {"item": "white_concrete", "count": 64, "slot": 8},   # 建造材料，绝不丢
        {"item": "cooked_porkchop", "count": 5, "slot": 9},   # 食物，绝不丢
    ]
    junk = select_junk_to_drop(inv, keep={"white_concrete"}, free_slots=2, threshold=8)
    names = {j["item"].replace("minecraft:", "") for j in junk}
    assert names == {"rotten_flesh", "bone"}
    # 槽位透传（供精确丢弃）
    assert {j["slot"] for j in junk} == {5, 6}
