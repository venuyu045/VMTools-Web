"""地图画建造「休息区（睡觉点）」距离校验（2026-12-28 夜间任务 R12-5）。

原 12-17 备选④「地图画建造新增休息区，避免建造区离休息区太远」的最小闭环：
复用现有 task 级 ``sleep_x/y/z``（睡觉点）作为休息区，计算
「建造区包围盒 ↔ 睡觉点」的水平距离，超过可配阈值（``map_art_sleep_max_distance``，
默认 128 格，0=关闭）时**只提示、不硬拦截**（返回 warning 文案；睡眠流程本身不改）。

另：睡觉流程在 ``sleep_at`` 前会先发 ``sleep_go_command`` 或 ``return_fixed``
（默认 /ehomes mapart）传送一次 —— 若 `sleep_go_command` 指回远处老家，床在建造区
旁边也会先把 bot 传走。这里给 api 返回一个明确提示（不擅自改运行时语义）。
"""
from __future__ import annotations

import math
from typing import Any

DEFAULT_SLEEP_MAX_DISTANCE = 128

SLEEP_GO_COMMAND_WARNING = (
    "sleep_go_command 非空：睡觉前会先执行该传送指令。若它把你传回远处老家，"
    "即使床就在建造区旁也会先被传走 —— 建议留空（走 return_fixed）或改为床附近"
    "的传送指令（如 /esethome 该点后用 /ehomes）。"
)


def _num(value: Any, default: int = 0) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


def distance_to_build_area(
    sleep_x: int, sleep_y: int, sleep_z: int,
    origin_x: int, origin_y: int, origin_z: int,
    size_x: int, size_z: int,
) -> float:
    """水平（XZ）到建造区包围盒的最近距离（格）；点在盒内 = 0。

    只看 XZ（原版睡觉/寻路是地面语义；y 只影响 1-2 格不做判据）。
    """
    ex = origin_x + max(0, size_x) - 1
    ez = origin_z + max(0, size_z) - 1
    min_x, max_x = min(origin_x, ex), max(origin_x, ex)
    min_z, max_z = min(origin_z, ez), max(origin_z, ez)
    # size 为 0 时：以 origin 为一个点
    if max(0, size_x) == 0:
        min_x = max_x = origin_x
    if max(0, size_z) == 0:
        min_z = max_z = origin_z
    if sleep_x < min_x:
        dx = min_x - sleep_x
    elif sleep_x > max_x:
        dx = sleep_x - max_x
    else:
        dx = 0
    if sleep_z < min_z:
        dz = min_z - sleep_z
    elif sleep_z > max_z:
        dz = sleep_z - max_z
    else:
        dz = 0
    return math.hypot(dx, dz)


def evaluate_sleep_point_distance(
    *,
    sleep_point: tuple[int, int, int] | None,
    origin: tuple[int, int, int] | tuple[int, int] | None,
    size: tuple[int, int] | None,
    max_distance: int = DEFAULT_SLEEP_MAX_DISTANCE,
    sleep_go_command: str = "",
) -> dict:
    """返回 ``{"configured","distance","too_far","warning","sleep_go_command_warning"}``。"""
    out = {
        "configured": bool(sleep_point),
        "distance": None,
        "too_far": False,
        "warning": "",
        "sleep_go_command_warning": SLEEP_GO_COMMAND_WARNING if (sleep_go_command or "").strip() else "",
    }
    if not sleep_point or origin is None:
        return out
    ox = _num(origin[0]) if len(origin) >= 1 else 0
    oz = _num(origin[2]) if len(origin) >= 3 else _num(origin[1]) if len(origin) >= 2 else 0
    sx = _num(size[0]) if size and len(size) >= 1 else 0
    sz = _num(size[1]) if size and len(size) >= 2 else 0
    dist = distance_to_build_area(
        _num(sleep_point[0]), _num(sleep_point[1]), _num(sleep_point[2]),
        ox, 0, oz, sx, sz,
    )
    out["distance"] = round(dist, 1)
    thr = _num(max_distance, DEFAULT_SLEEP_MAX_DISTANCE)
    if thr > 0 and dist > thr:
        out["too_far"] = True
        out["warning"] = (
            f"睡觉点距建造区约 {round(dist, 1)} 格（阈值 {thr} 格）：建议把睡觉点挪近建造区，"
            "否则每晚往返会浪费大量时间（仅提示，未拦截）。"
        )
    return out
