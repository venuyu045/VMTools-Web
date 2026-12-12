#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
throughput_model.py — 地图画单/多 bot 端到端吞吐「离线标定模型」（纯计算，不连服务器）

标定来源（真机 16×16 / 8 色 mixed / strip_sweep，256 块）：
  - 移动距离 ≈ 0.16 格/块（scripts/bench/strip_move_sim.js：16→45.1格/256、32→167/1024、48→353/2304）
  - 步速 ≈ 4 格/s（direct 直走实测 11 次/44.3 格≈11s）
  - 换料次数 ≈ 0.22 次/块（实测约 56 次/256），单次切换固定 500ms（select_hotbar_item 的 Via 保护延迟）
  - 放置发包 ≈ 0.35ms/块（实测 0.09s/256，可忽略）
  - 引擎其他开销 ≈ 5%
模型对 16×16 base 复算 ≈ 6.4 块/s，与真机 6.08~6.48 吻合。

用法：python3 scripts/bench/throughput_model.py
用途：给出「换料延迟不同档 / 单色 / 多 bot 叠加 / 达 100× 所需 bot 数」的量化（均为模型估算，非真机）。
"""
import math

MOVE_GRID_PER_BLOCK = 0.16
WALK_SPEED = 4.0
SWITCHES_PER_BLOCK = 0.22
PLACE_S_PER_BLOCK = 0.00035
OVERHEAD = 0.05
PER_BLOCK_TARGET = 36.8  # 纯放置上限 stone


def single_rate(blocks, switch_delay_ms, switch_per_block=SWITCHES_PER_BLOCK, extra_move_factor=1.0):
    move_s = blocks * MOVE_GRID_PER_BLOCK * extra_move_factor / WALK_SPEED
    switch_s = blocks * switch_per_block * (switch_delay_ms / 1000.0)
    place_s = blocks * PLACE_S_PER_BLOCK
    other_s = (move_s + switch_s + place_s) * OVERHEAD
    total = move_s + switch_s + place_s + other_s
    return blocks / total, move_s, switch_s, other_s, total


def main():
    print("== 单 bot 端到端模型（16×16=256块；8色 mixed）==")
    print(f"{'场景':32}{'块/s':>8}{'移动s':>7}{'换料s':>7}{'其他s':>7}{'总s':>7}")
    scen = [
        ("现状：切换500ms(0.22次/块)", 256, 500, SWITCHES_PER_BLOCK, 1.0),
        ("切换100ms", 256, 100, SWITCHES_PER_BLOCK, 1.0),
        ("切换50ms", 256, 50, SWITCHES_PER_BLOCK, 1.0),
        ("切换≈0(fast)", 256, 5, SWITCHES_PER_BLOCK, 1.0),
        ("单色(换料=0)", 256, 500, 0.0, 1.0),
        ("逐色分组:换料0.06次/块(切500ms)+游程×1.6", 256, 500, 0.06, 1.6),
    ]
    for name, b, d, spb, mf in scen:
        r, mv, sw, ot, tot = single_rate(b, d, spb, mf)
        print(f"{name:32}{r:>8.2f}{mv:>7.1f}{sw:>7.1f}{ot:>7.1f}{tot:>7.1f}")

    print("\n== 多 bot 叠加模型（干净分区，每 bot 16×16，切换500ms现状）==")
    r1, *_ = single_rate(256, 500)
    print(f"单 bot ≈ {r1:.2f} 块/s；线性叠加：")
    for K in [1, 2, 3, 4, 8]:
        print(f"  K={K:<2} -> 聚合 ≈ {K*r1:5.1f} 块/s   (实际受 1.8G/2C 限制，K≤2~3)")

    print("\n== 达 100× 所需 bot 数（两种基准都列出，避免口径歧义）==")
    print("  基准A：相对『当前端到端 6 块/s』→ 100×=600 块/s（Lead 采用口径）")
    print("  基准B：相对『纯放置上限 36.8 块/s』→ 100×=3680 块/s（最严苛口径）")
    for label, delay, spb, mf in [("现状(500ms)", 500, SWITCHES_PER_BLOCK, 1.0),
                                   ("修复后(切换50ms)", 50, SWITCHES_PER_BLOCK, 1.0),
                                   ("单色上限", 5, 0.0, 1.0)]:
        r, *_ = single_rate(256, delay, spb, mf)
        nA = math.ceil(600 / r)
        nB = math.ceil(3680 / r)
        print(f"  {label:16} 单bot≈{r:5.2f}/s -> 600块/s需 {nA:4d} 个；3680块/s需 {nB:4d} 个")
    print("\n  => 现实判断：即便换料修复到 ~20 块/s，达 100×（相对现状6/s=600/s）仍需 ~30 个 bot；")
    print("     现状口径需 ~100 个 bot；单机 1.8G/2C 仅撑 2~3 个 → 100× 靠 N bot 不可行。")


if __name__ == "__main__":
    main()
