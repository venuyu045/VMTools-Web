"""地图画「休息区（睡觉点）↔建造区」距离校验（2026-12-28 夜间 R12-5）。"""
from __future__ import annotations

import math

from vmtools_next.core.map_art.sleep_distance import (
    distance_to_build_area,
    evaluate_sleep_point_distance,
)


def test_distance_inside_box_is_zero():
    assert distance_to_build_area(110, 64, 110, 100, 64, 100, 20, 20) == 0


def test_distance_edge_and_corner():
    # 右边 10 格
    assert distance_to_build_area(129, 64, 110, 100, 64, 100, 20, 20) == 10
    # x 方向多 4 格、z 在范围内 -> 4
    assert abs(distance_to_build_area(123, 64, 104, 100, 64, 100, 20, 20) - 4.0) < 1e-9


def test_size_zero_uses_origin_point():
    assert distance_to_build_area(3, 0, 4, 0, 0, 0, 0, 0) == 5
    assert distance_to_build_area(0, 0, 0, 0, 0, 0, 0, 0) == 0


def test_evaluate_warn_over_threshold_but_never_block():
    r = evaluate_sleep_point_distance(
        sleep_point=(300, 64, 300), origin=(0, 64, 0), size=(10, 10), max_distance=128
    )
    assert r["configured"] is True
    assert r["too_far"] is True
    assert "128" in r["warning"] and "仅提示" in r["warning"]
    assert r["distance"] > 128


def test_evaluate_within_threshold_no_warning():
    r = evaluate_sleep_point_distance(
        sleep_point=(5, 64, 5), origin=(0, 64, 0), size=(10, 10), max_distance=128
    )
    assert r["too_far"] is False and r["warning"] == "" and r["distance"] == 0.0


def test_threshold_zero_disables_warning():
    r = evaluate_sleep_point_distance(
        sleep_point=(999, 64, 999), origin=(0, 64, 0), size=(10, 10), max_distance=0
    )
    assert r["too_far"] is False and r["warning"] == ""


def test_sleep_go_command_warning_present_only_when_set():
    r1 = evaluate_sleep_point_distance(sleep_point=(1, 0, 1), origin=(0, 0, 0), size=(1, 1), sleep_go_command="")
    assert r1["sleep_go_command_warning"] == ""
    r2 = evaluate_sleep_point_distance(sleep_point=(1, 0, 1), origin=(0, 0, 0), size=(1, 1), sleep_go_command="/ehomes home")
    assert "sleep_go_command" in r2["sleep_go_command_warning"]
