"""2026-12-20 2D 预览「当前扫描带」方向修复回归测试。

问题：strip_band 模式实际按 walk_axis 横着扫（本任务 1052×701 → 沿 X，段 64×8 横条），
但 2D 预览的「当前扫描带」来自旧 ``plan_bands``（固定按 X 分带、全 Z 长的竖条），
且 ``bands()`` 把全图 117 条一起返回 → 整张图被竖条染色，与 Bot 的横向行走方向对不上。

修复：strip_band / strip_sweep 逐区模式的 ``current_band()`` / ``bands()`` 改为返回
当前作业段 ``_strip_cur_region`` 的包围盒（只当前一段）；非逐区路径维持原 ``plan_bands``。
"""
from __future__ import annotations

from vmtools_next.core.map_art_printer_bridge import MapArtSweeperCoordinator


class _Task:
    task_id = "t-band-display"
    total_blocks = 0


def _rect(w: int, h: int, y: int = 64, x0: int = 100, z0: int = 200,
          color: str = "minecraft:white_concrete"):
    return [
        {"x": x0 + dx, "y": y, "z": z0 + dz, "block": color, "item": color}
        for dx in range(w)
        for dz in range(h)
    ]


def _coord(targets, path_mode: str = "strip_band"):
    return MapArtSweeperCoordinator(
        task_id="t-band-display", task=_Task(), targets=targets,
        bot_id="mf-001", bot_name="MapBot", client=None,
        auto_advance=False, poll_ms=80, move_interval_ms=700, persist=False,
        sleep=lambda s: None, path_mode=path_mode,
    )


def test_strip_band_current_band_is_current_region_and_horizontal():
    # 100×16 长条：walk_axis=x（长边），band_axis=z → 每段是 50×8 的横向长条
    targets = _rect(100, 16, x0=100, z0=200)
    coord = _coord(targets, "strip_band")
    coord._strip_band_width = 8
    coord._strip_segment_length = 50
    coord._build_strip_regions()
    assert coord._regions, "应先规划出 strip_band 段"
    reg = coord._regions[0]
    assert reg.walk_axis == "x" and reg.band_axis == "z"

    # 未开始/尚未装载区段时，没有「当前扫描带」（绝不回退为旧 plan_bands 的全图竖带）
    assert coord.current_band() is None
    assert coord.bands() == []

    # 装载当前段后，current_band()/bands() 就是该段的包围盒，且是横向长条
    coord._strip_cur_region = reg
    assert coord.current_band() == (reg.x0, reg.z0, reg.x1, reg.z1)
    assert coord.current_band()[2] - coord.current_band()[0] > coord.current_band()[3] - coord.current_band()[1]
    bs = coord.bands()
    assert len(bs) == 1
    assert (bs[0]["x0"], bs[0]["z0"], bs[0]["x1"], bs[0]["z1"]) == (
        reg.x0, reg.z0, reg.x1, reg.z1)
    assert bs[0]["index"] == reg.index


def test_strip_band_live_progress_band_fields_follow_current_region():
    targets = _rect(100, 16, x0=100, z0=200)
    coord = _coord(targets, "strip_band")
    coord._strip_band_width = 8
    coord._strip_segment_length = 50
    coord._build_strip_regions()
    reg = coord._regions[0]
    coord._strip_cur_region = reg
    lp = coord.live_progress()
    assert lp["bands"] == [{
        "index": reg.index, "x0": reg.x0, "z0": reg.z0,
        "x1": reg.x1, "z1": reg.z1, "direction": reg.direction,
    }]
    assert lp["bots"][0]["band"] == [reg.x0, reg.z0, reg.x1, reg.z1]


def test_non_strip_mode_keeps_legacy_plan_bands_behaviour():
    # 非逐区（region）路径不应被上面的 strip 修复影响：bands() 仍走 bands_status(self._bands)
    targets = _rect(20, 20, x0=0, z0=0)
    coord = _coord(targets, "region")
    assert coord._strip_mode is False
    from vmtools_next.core.dispatch_contract import plan_bands
    coord._bands = plan_bands(targets, radius=4, step=9)
    bs = coord.bands()
    assert len(bs) == len(coord._bands) > 0
    assert set(bs[0].keys()) >= {"x0", "z0", "x1", "z1"}
