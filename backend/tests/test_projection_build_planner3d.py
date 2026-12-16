"""test_projection_build_planner3d.py — 投影建造 2.0 的 3D 分层纯函数单测。

覆盖：按 y 升序分层、同层稳定、summarize、blockstate 拆分、normalize_target 归一化。
纯函数，不需要 DB / 路由 / 服务器。
"""
from __future__ import annotations

import pytest

from vmtools_next.core.projection_build.planner3d import (
    group_by_layer,
    layer_order,
    normalize_target,
    normalize_targets,
    split_into_layers,
    split_state,
    summarize_layers,
)


# ────────────────────────────── 分层 ──────────────────────────────

def test_group_by_layer_keeps_input_order_within_layer():
    targets = [
        {"x": 0, "y": 65, "z": 0, "block": "stone"},
        {"x": 1, "y": 64, "z": 0, "block": "stone"},
        {"x": 2, "y": 65, "z": 0, "block": "stone"},
        {"x": 3, "y": 64, "z": 0, "block": "stone"},
    ]
    g = group_by_layer(targets)
    assert set(g.keys()) == {64, 65}
    # 同层内保持输入顺序（不是排序）
    assert [t["x"] for t in g[65]] == [0, 2]
    assert [t["x"] for t in g[64]] == [1, 3]


def test_layer_order_is_ascending():
    targets = [
        {"x": 0, "y": 70, "z": 0},
        {"x": 0, "y": 64, "z": 0},
        {"x": 0, "y": 66, "z": 0},
    ]
    assert layer_order(targets) == [64, 66, 70]


def test_split_into_layers_returns_ascending_pairs():
    targets = [
        {"x": 0, "y": 66, "z": 0, "block": "stone"},
        {"x": 1, "y": 64, "z": 0, "block": "stone"},
        {"x": 2, "y": 66, "z": 0, "block": "stone"},
    ]
    layers = split_into_layers(targets)
    assert [y for y, _ in layers] == [64, 66]
    assert [len(blocks) for _, blocks in layers] == [1, 2]
    # 不丢块：所有 y=66 的两块都在
    assert {t["x"] for t in layers[1][1]} == {0, 2}


def test_summarize_layers():
    targets = [
        {"x": 0, "y": 64, "z": 0},
        {"x": 1, "y": 64, "z": 0},
        {"x": 0, "y": 65, "z": 0},
    ]
    assert summarize_layers(targets) == [
        {"y": 64, "count": 2},
        {"y": 65, "count": 1},
    ]


def test_empty_targets():
    assert group_by_layer([]) == {}
    assert layer_order([]) == []
    assert split_into_layers([]) == []
    assert summarize_layers([]) == []


def test_y_is_coerced_to_int():
    # y 是字符串 "64" 也要能分层（来自 JSON 的常见情况）
    assert layer_order([{"y": "64"}, {"y": "63"}]) == [63, 64]
    assert summarize_layers([{"y": "64"}]) == [{"y": 64, "count": 1}]


# ────────────────────────────── blockstate ──────────────────────────────

def test_split_state_with_props():
    name, props = split_state("minecraft:oak_stairs[facing=north,half=bottom]")
    assert name == "minecraft:oak_stairs"
    assert props == {"facing": "north", "half": "bottom"}


def test_split_state_without_props():
    assert split_state("minecraft:stone") == ("minecraft:stone", None)


def test_split_state_edge_cases():
    assert split_state("") == ("", None)
    assert split_state(None) == ("", None)
    # 多余空格也能剥
    name, props = split_state(" minecraft:oak_slab[type=top] ")
    assert name == "minecraft:oak_slab"
    assert props == {"type": "top"}
    # 没带命名空间也原样返回 name
    assert split_state("oak_log[axis=y]") == ("oak_log", {"axis": "y"})


# ────────────────────────────── normalize_target ──────────────────────────────

def test_normalize_target_coerces_types_and_strips_namespace():
    raw = {"x": "1", "y": 64.0, "z": "3", "block": "minecraft:stone_bricks"}
    t = normalize_target(raw)
    assert t["x"] == 1 and isinstance(t["x"], int)
    assert t["y"] == 64 and isinstance(t["y"], int)
    assert t["z"] == 3 and isinstance(t["z"], int)
    assert t["block"] == "stone_bricks"
    assert t["state"] is None


def test_normalize_target_parses_inline_state_from_block():
    raw = {"x": 1, "y": 2, "z": 3,
           "block": "minecraft:oak_stairs[facing=north,half=bottom]"}
    t = normalize_target(raw)
    assert t["block"] == "oak_stairs"
    assert t["state"] == {"facing": "north", "half": "bottom"}


def test_normalize_target_state_values_all_str():
    raw = {"x": 1, "y": 2, "z": 3, "block": "minecraft:oak_slab",
           "state": {"type": "top", "waterlogged": False, "level": 2}}
    t = normalize_target(raw)
    assert t["state"]["type"] == "top"
    assert t["state"]["waterlogged"] == "false"  # bool 按 MC 习惯转小写 str
    assert t["state"]["level"] == "2"
    assert all(isinstance(v, str) for v in t["state"].values())


def test_normalize_target_accepts_state_string_and_block_state_alias():
    t = normalize_target({"x": 0, "y": 0, "z": 0,
                          "block_state": "minecraft:oak_log[axis=x]"})
    assert t["block"] == "oak_log"
    assert t["state"] == {"axis": "x"}
    t2 = normalize_target({"x": 0, "y": 0, "z": 0, "block": "oak_stairs",
                           "state": "facing=west,half=top"})
    assert t2["state"] == {"facing": "west", "half": "top"}


def test_normalize_target_does_not_mutate_input_and_keeps_extra_fields():
    raw = {"x": "1", "y": "2", "z": "3", "block": "minecraft:stone",
           "item": "stone", "note": "hi"}
    snapshot = dict(raw)
    t = normalize_target(raw)
    assert raw == snapshot  # 未改入参
    assert t is not raw
    assert t["item"] == "stone" and t["note"] == "hi"


def test_normalize_targets_filters_non_dict():
    out = normalize_targets([{"x": 1, "y": 2, "z": 3, "block": "stone"}, "bad", None])
    assert len(out) == 1
    assert out[0]["block"] == "stone"
