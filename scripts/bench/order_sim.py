#!/usr/bin/env python3
"""order_sim.py — 建造目标「排序策略」离线仿真（不连服务器，纯计算）

背景：真机端到端里，bot 宏移动由引擎 autoAdvance（就近目标）主导，无法直接驱动
coordinator 的 region snake/greedy；而排序策略真正的差异体现在「总位移距离」与
「换料次数」。本脚本用项目真实规划层（region_planner / dispatch_contract.plan_bands）
对同一张多色平面生成不同排序，用统一移动模型估算总位移与换手，给出相对快慢。

测量条件：纯仿真；移动模型 = 放置半径 R=4.5 内不移动、超出则走到距目标 reach 处；
位移按直线累计（不含寻路计算延迟，真机 A* 计算开销见 astar_bench.js）。
输出：Markdown 表所需原始数据（JSON）。

用法：python scripts/bench/order_sim.py [--json out.json]
"""
from __future__ import annotations
import argparse
import json
import math
import os
import sys

# 让 <项目根>/backend/src 可导入
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "backend", "src"))

from vmtools_next.core import dispatch_contract as dc  # noqa: E402

# 直接按文件加载 region_planner，绕过 map_art/__init__（其会拉起 runtime→config→yaml 等重依赖）
# region_planner 自身只依赖 dispatch_contract（纯函数，无 IO），可安全独立加载。
import importlib.util  # noqa: E402

_rp_path = os.path.join(ROOT, "backend", "src", "vmtools_next", "core", "map_art", "region_planner.py")
_spec = importlib.util.spec_from_file_location("region_planner_standalone", _rp_path)
rp = importlib.util.module_from_spec(_spec)
sys.modules["region_planner_standalone"] = rp  # dataclass 需要模块已注册
_spec.loader.exec_module(rp)

RANGE = 4.5          # 放置交互半径（与引擎 range 一致）
REACH = 2.5          # 放置时 bot 站位距目标的水平距离（几何近似）
WALK_SPEED = 4.3     # 步行速度 格/s（不含寻路计算延迟）
PLACE_SEC = 0.05     # 每块有效放置耗时 50ms（由真机纯放置上限 ~20 块/s 标定）

COLORS8 = [
    "white_concrete", "orange_concrete", "magenta_concrete", "light_blue_concrete",
    "yellow_concrete", "lime_concrete", "pink_concrete", "gray_concrete",
]


def make_floor(size: int, ncolors: int, height: int = None):
    """与真机 probe_multicolor_bench 相同的交错伪随机多色图案（世界坐标）。"""
    height = height or size
    ts = []
    for dx in range(size):
        for dz in range(height):
            ci = ((dx * 3 + dz * 7 + ((dx >> 1) * (dz >> 1))) % ncolors + ncolors) % ncolors
            ts.append({"x": dx, "z": dz, "y": 0, "item": COLORS8[ci % len(COLORS8)]})
    return ts


def tour_length(ordered):
    """排序的「连续目标欧氏距离和」——经典路径长度，越低移动越少（与放置半径无关的纯排序指标）。"""
    if len(ordered) < 2:
        return 0.0
    s = 0.0
    for a, b in zip(ordered, ordered[1:]):
        s += math.hypot(a["x"] - b["x"], a["z"] - b["z"])
    return s


def travel_and_switches(ordered):
    """给定排序，返回 (总位移, 换料次数)。移动模型见模块 docstring。"""
    if not ordered:
        return 0.0, 0
    # 起点：建造区西侧外一格
    minx = min(t["x"] for t in ordered)
    maxz = max(t["z"] for t in ordered)
    minz = min(t["z"] for t in ordered)
    pos = (minx - 2.0, (minz + maxz) / 2.0)
    travel = 0.0
    switches = 0
    prev_item = None
    for t in ordered:
        tx, tz = float(t["x"]), float(t["z"])
        d = math.hypot(tx - pos[0], tz - pos[1])
        if d > RANGE:
            move = d - REACH
            if move > 0:
                travel += move
            pos = (tx, tz)
        if prev_item is not None and t["item"] != prev_item:
            switches += 1
        prev_item = t["item"]
    return travel, switches


def greedy_nearest(ts):
    """单目标贪心最近邻（全局最近未放置），近似引擎 autoAdvance 的宏走向。"""
    remaining = list(ts)
    pos = (min(t["x"] for t in ts) - 2.0, 0.0)
    out = []
    while remaining:
        bi, bd = 0, float("inf")
        for i, t in enumerate(remaining):
            d = (t["x"] - pos[0]) ** 2 + (t["z"] - pos[1]) ** 2
            if d < bd:
                bd, bi = d, i
        t = remaining.pop(bi)
        out.append(t)
        pos = (t["x"], t["z"])
    return out


def material_grouped_greedy(ts):
    """按材料分组（块数从多到少），组内最近邻 —— 近似引擎 _orderWithinBatch 材料分组思想。"""
    from collections import defaultdict
    groups = defaultdict(list)
    for t in ts:
        groups[t["item"]].append(t)
    order = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    pos = (min(t["x"] for t in ts) - 2.0, 0.0)
    out = []
    for _, lst in order:
        rem = list(lst)
        while rem:
            bi, bd = 0, float("inf")
            for i, t in enumerate(rem):
                d = (t["x"] - pos[0]) ** 2 + (t["z"] - pos[1]) ** 2
                if d < bd:
                    bd, bi = d, i
            t = rem.pop(bi)
            out.append(t)
            pos = (t["x"], t["z"])
    return out


def order_map(system, radius, step, margin=0):
    """把 targets 归一成带 index 的 dict，供 band_order_targets / snake_order_targets 使用。"""
    ts = [{"x": t["x"], "z": t["z"], "y": t.get("y", 0), "item": t["item"]} for t in system]
    return ts


def band_sscan(ts, radius=4, step=None):
    """printer band S 扫描排序（dispatch_contract.plan_bands + 带内蛇形 Z 往返）。"""
    ordered = rp.band_order_targets(ts, radius=radius, step=step)
    return ordered


def region_snake(ts, region_size=32):
    """region_planner：小区蛇形覆盖，区内 boustrophedon（snake_order_targets）。"""
    regions = rp.plan_regions(ts, region_size=region_size)
    out = []
    for reg in regions:
        out.extend(rp.snake_order_targets(reg.targets))
    return out


def region_greedy(ts, region_size=32):
    """region_planner：小区蛇形排列，区内最近邻（greedy）。"""
    regions = rp.plan_regions(ts, region_size=region_size)
    out = []
    for reg in regions:
        rem = list(reg.targets)
        pos = (reg.x0 - 2.0, (reg.z0 + reg.z1) / 2.0)
        while rem:
            bi, bd = 0, float("inf")
            for i, t in enumerate(rem):
                d = (t["x"] - pos[0]) ** 2 + (t["z"] - pos[1]) ** 2
                if d < bd:
                    bd, bi = d, i
            t = rem.pop(bi)
            out.append(t)
            pos = (t["x"], t["z"])
    return out


def summarize(name, ordered, n):
    travel, switches = travel_and_switches(ordered)
    tour = tour_length(ordered)
    place_s = n * PLACE_SEC
    move_s = travel / WALK_SPEED
    est_total = place_s + move_s
    rate = n / est_total if est_total > 0 else 0
    return {
        "strategy": name,
        "blocks": n,
        "tour_len": round(tour, 1),
        "travel_blocks": round(travel, 1),
        "item_switches": switches,
        "place_s": round(place_s, 1),
        "move_s_model": round(move_s, 1),
        "est_total_s": round(est_total, 1),
        "est_rate_blocks_s": round(rate, 2),
    }


def run_case(size, ncolors, height=None):
    ts = make_floor(size, ncolors, height)
    n = len(ts)
    # band 场景：真实 16/32 用 band；region_size 用 16 让 16/32 都切多区
    rs = 16 if size >= 16 else 8
    rows = []
    rows.append(summarize("greedy_nearest", greedy_nearest(ts), n))
    rows.append(summarize("material_grouped_greedy", material_grouped_greedy(ts), n))
    rows.append(summarize("band_Sscan_r4_s9", band_sscan(ts, 4, None), n))
    rows.append(summarize("band_Sscan_r4_s8ov", band_sscan(ts, 4, 8), n))
    rows.append(summarize("region_snake", region_snake(ts, rs), n))
    rows.append(summarize("region_greedy", region_greedy(ts, rs), n))
    return {"size": size, "height": height or size, "colors": ncolors, "rows": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default=None)
    args = ap.parse_args()
    cases = []
    # 16x16=256、32x32=1024 主表；16x8=128 用于与历史 §5 交叉校验
    cases.append(run_case(16, 8, 8))    # 16x8=128，交叉校验历史 §5
    cases.append(run_case(16, 8))       # 16x16=256
    cases.append(run_case(32, 8))       # 32x32=1024
    print("== order_sim (离线仿真，移动模型见 docstring) ==")
    for c in cases:
        print(f"\n-- {c['size']}x{c['height']} ({c['colors']}色, {c['size']*c['height']}块) --")
        print(f"{'strategy':26s} {'blocks':>6s} {'tour':>7s} {'cover':>7s} {'switch':>6s} {'place_s':>7s} {'move_s':>7s} {'est_s':>7s} {'rate':>6s}")
        for r in c["rows"]:
            print(f"{r['strategy']:26s} {r['blocks']:6d} {r['tour_len']:7.1f} {r['travel_blocks']:7.1f} {r['item_switches']:6d} {r['place_s']:7.1f} {r['move_s_model']:7.1f} {r['est_total_s']:7.1f} {r['est_rate_blocks_s']:6.2f}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"cases": cases, "model": {"RANGE": RANGE, "REACH": REACH, "WALK_SPEED": WALK_SPEED, "PLACE_SEC": PLACE_SEC}}, f, ensure_ascii=False, indent=2)
        print("\nsaved:", args.json)


if __name__ == "__main__":
    main()
