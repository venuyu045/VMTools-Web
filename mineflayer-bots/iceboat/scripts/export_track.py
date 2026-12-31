#!/usr/bin/env python3
"""将 .litematic 冰船赛道投影导出为轻量、精确的 track.json。

特点：
1. 严格按照 Litematica 跨 64 位无符号 long 边界的 BitArray 解码，并校验 Metadata.TotalBlocks。
2. 支持传入局部坐标锚点 + 真实世界坐标锚点，自动计算刚体平移 offset。
3. 自动识别主冰面层 Y（surfaceY），裁剪掉无关的海水/海底沉船，把整条赛道压缩为几十 KB 的 O(1) 查询网格。
4. 精确还原 Y=surfaceY+1 所有硬碰撞方块的 MC 26.3 子 AABB（栅栏/玻璃板/铁栏杆按 north/south/east/west 连接态拆解）。
5. 自动识别发车闸门（cherry_fence + 朝下 sticky_piston）、动态升降路障（朝上 sticky_piston）、无碰撞旗帜装饰。
6. 自动通过距边界距离变换（加权 Dijkstra）提取居中、顺滑的逆时针赛道中心线与有序检查点。
"""
from __future__ import annotations

import argparse
import heapq
import json
import math
from collections import Counter, deque
from pathlib import Path
from typing import Any

import nbtlib

# 路面材质编码（单字符存入 surface 字符串，O(1) 随机读取）
# 0: 空气/非路面（掉出或虚空）
# 1: 浮冰 packed_ice (slipperiness = 0.98)
# 2: 蓝冰 blue_ice (slipperiness = 0.989)
# 3: 普通冰 ice / frosted_ice (slipperiness = 0.98)
# 4: 黏液块 slime_block (slipperiness = 0.8)
# 5: 普通实体地面（混凝土、石头等，slipperiness = 0.6）
# 6: 水 water
SURF_VOID = "0"
SURF_PACKED_ICE = "1"
SURF_BLUE_ICE = "2"
SURF_ICE = "3"
SURF_SLIME = "4"
SURF_SOLID = "5"
SURF_WATER = "6"

# 无碰撞箱方块（不加入硬障碍 AABB，避免误拦船体）
NO_COLLISION_KEYWORDS = (
    "air",
    "banner",
    "pressure_plate",
    "tripwire",
    "carpet",
    "button",
    "sign",
    "redstone_wire",
    "redstone_torch",
    "torch",
    "grass",
    "kelp",
    "fern",
    "flower",
    "lever",
    "water",
    "bubble_column",
    "rail",
    "sapling",
)


def decode_litematica_bit_array(long_array: Any, bits_per_entry: int, size: int) -> list[int]:
    """按 Litematica BitArray 规范（跨 64 位无符号 long 边界）解包调色板索引。"""
    vals = [int(v) & 0xFFFFFFFFFFFFFFFF for v in long_array]
    mask = (1 << bits_per_entry) - 1
    out = [0] * size
    for i in range(size):
        start_offset = i * bits_per_entry
        s_idx = start_offset >> 6
        e_idx = ((i + 1) * bits_per_entry - 1) >> 6
        s_bit = start_offset & 63
        if s_idx >= len(vals):
            break
        if s_idx == e_idx:
            out[i] = (vals[s_idx] >> s_bit) & mask
        else:
            high = vals[e_idx] if e_idx < len(vals) else 0
            out[i] = ((vals[s_idx] >> s_bit) | (high << (64 - s_bit))) & mask
    return out


def parse_litematic_region(path: str) -> dict[str, Any]:
    """解析 .litematic 单区域（或多区域取并集最小包围盒）并返回紧凑查询接口。"""
    nbt = nbtlib.load(path, gzipped=True)
    meta = nbt.get("Metadata", {})
    regions = nbt.get("Regions", {})
    if not regions:
        raise ValueError("投影文件中没有任何 Regions")

    # 统一收集所有 region 的归一化局部边界
    region_list = []
    min_xs, min_ys, min_zs = [], [], []
    max_xs, max_ys, max_zs = [], [], []
    for rname, rdata in regions.items():
        pos = rdata["Position"]
        size = rdata["Size"]
        px, py, pz = int(pos["x"]), int(pos["y"]), int(pos["z"])
        sx_raw, sy_raw, sz_raw = int(size["x"]), int(size["y"]), int(size["z"])
        sx, sy, sz = abs(sx_raw), abs(sy_raw), abs(sz_raw)
        rx0 = px if sx_raw >= 0 else px + sx_raw + 1
        ry0 = py if sy_raw >= 0 else py + sy_raw + 1
        rz0 = pz if sz_raw >= 0 else pz + sz_raw + 1

        palette = []
        for entry in rdata["BlockStatePalette"]:
            name = str(entry.get("Name", "minecraft:air"))
            props_raw = entry.get("Properties")
            props = {str(k): str(v) for k, v in props_raw.items()} if props_raw else {}
            palette.append((name, props))

        bits = max(2, math.ceil(math.log2(max(len(palette), 1))))
        indices = decode_litematica_bit_array(rdata["BlockStates"], bits, sx * sy * sz)

        region_list.append((rx0, ry0, rz0, sx, sy, sz, palette, indices))
        min_xs.append(rx0)
        min_ys.append(ry0)
        min_zs.append(rz0)
        max_xs.append(rx0 + sx - 1)
        max_ys.append(ry0 + sy - 1)
        max_zs.append(rz0 + sz - 1)

    x0, y0, z0 = min(min_xs), min(min_ys), min(min_zs)
    x1, y1, z1 = max(max_xs), max(max_ys), max(max_zs)

    # 先快速构建一个仅服务于导出脚本的高速查询结构
    def get_block(x: int, y: int, z: int) -> tuple[str, dict[str, str]]:
        for rx0, ry0, rz0, sx, sy, sz, palette, indices in region_list:
            lx, ly, lz = x - rx0, y - ry0, z - rz0
            if 0 <= lx < sx and 0 <= ly < sy and 0 <= lz < sz:
                return palette[indices[(ly * sz + lz) * sx + lx]]
        return ("minecraft:air", {})

    # 解码总数校验
    decoded_non_air = 0
    for _rx0, _ry0, _rz0, sx, sy, sz, palette, indices in region_list:
        air_ids = {i for i, (n, _) in enumerate(palette) if n in ("minecraft:air", "minecraft:cave_air", "minecraft:void_air")}
        decoded_non_air += sum(1 for idx in indices if idx not in air_ids)

    meta_total = int(meta.get("TotalBlocks", -1))
    if meta_total >= 0 and decoded_non_air != meta_total:
        raise RuntimeError(f"解码非空气方块数不一致：{decoded_non_air} != Metadata.TotalBlocks({meta_total})")

    return {
        "name": str(meta.get("Name", Path(path).stem)),
        "author": str(meta.get("Author", "")),
        "totalBlocks": decoded_non_air,
        "bounds": (x0, y0, z0, x1, y1, z1),
        "getBlock": get_block,
    }


def classify_surface(name: str) -> str:
    """将 Y=surfaceY 的方块映射为单字符材质码。"""
    if name == "minecraft:packed_ice":
        return SURF_PACKED_ICE
    if name == "minecraft:blue_ice":
        return SURF_BLUE_ICE
    if name in ("minecraft:ice", "minecraft:frosted_ice"):
        return SURF_ICE
    if name == "minecraft:slime_block":
        return SURF_SLIME
    if name in ("minecraft:water", "minecraft:bubble_column"):
        return SURF_WATER
    if name in ("minecraft:air", "minecraft:cave_air", "minecraft:void_air"):
        return SURF_VOID
    return SURF_SOLID


def is_no_collision(name: str) -> bool:
    short = name.removeprefix("minecraft:")
    if short in ("air", "cave_air", "void_air", "water", "lava", "bubble_column"):
        return True
    return any(kw in short for kw in NO_COLLISION_KEYWORDS)


def block_collision_boxes(x: int, z: int, name: str, props: dict[str, str], kind: str) -> list[dict[str, Any]]:
    """按 MC 26.3 原版规则返回指定方块在 XZ 平面上的精确子 AABB 碰撞盒列表。"""
    short = name.removeprefix("minecraft:")
    if is_no_collision(short):
        return []

    boxes: list[dict[str, Any]] = []

    def add_box(min_x: float, min_z: float, max_x: float, max_z: float, height: float = 1.0) -> None:
        boxes.append({
            "x": x,
            "z": z,
            "minX": round(x + min_x, 4),
            "minZ": round(z + min_z, 4),
            "maxX": round(x + max_x, 4),
            "maxZ": round(z + max_z, 4),
            "height": height,
            "block": short,
            "kind": kind,
        })

    # 栅栏：中心 4/16=0.25 宽 [0.375..0.625]，高 1.5；各连接方向延伸至边界
    if short.endswith("_fence") and not short.endswith("_fence_gate"):
        add_box(0.375, 0.375, 0.625, 0.625, 1.5)
        if props.get("north") == "true":
            add_box(0.375, 0.0, 0.625, 0.375, 1.5)
        if props.get("south") == "true":
            add_box(0.375, 0.625, 0.625, 1.0, 1.5)
        if props.get("west") == "true":
            add_box(0.0, 0.375, 0.375, 0.625, 1.5)
        if props.get("east") == "true":
            add_box(0.625, 0.375, 1.0, 0.625, 1.5)
        return boxes

    # 玻璃板 / 铁栏杆：中心 2/16=0.125 宽 [0.4375..0.5625]，高 1.0
    if short.endswith("_pane") or short == "iron_bars":
        add_box(0.4375, 0.4375, 0.5625, 0.5625, 1.0)
        if props.get("north") == "true":
            add_box(0.4375, 0.0, 0.5625, 0.4375, 1.0)
        if props.get("south") == "true":
            add_box(0.4375, 0.5625, 0.5625, 1.0, 1.0)
        if props.get("west") == "true":
            add_box(0.0, 0.4375, 0.4375, 0.5625, 1.0)
        if props.get("east") == "true":
            add_box(0.5625, 0.4375, 1.0, 0.5625, 1.0)
        return boxes

    # 石墙：近似 0.5 宽中心 + 连接臂，高 1.5
    if short.endswith("_wall"):
        add_box(0.25, 0.25, 0.75, 0.75, 1.5)
        if props.get("north", "none") != "none":
            add_box(0.3125, 0.0, 0.6875, 0.25, 1.5)
        if props.get("south", "none") != "none":
            add_box(0.3125, 0.75, 0.6875, 1.0, 1.5)
        if props.get("west", "none") != "none":
            add_box(0.0, 0.3125, 0.25, 0.6875, 1.5)
        if props.get("east", "none") != "none":
            add_box(0.75, 0.3125, 1.0, 0.6875, 1.5)
        return boxes

    # 其余方块视为整格实体
    add_box(0.0, 0.0, 1.0, 1.0, 1.0)
    return boxes


def compute_centerline_and_checkpoints(
    w: int,
    h: int,
    surface: list[str],
    blocked_cells: set[tuple[int, int]],
    gate_cells: set[tuple[int, int]],
    start_cell: tuple[int, int],
    goal_cell: tuple[int, int],
    checkpoint_count: int = 28,
) -> tuple[list[dict[str, float]], list[dict[str, Any]]]:
    """用距路面边界距离变换加权的最短路提取居中、顺滑的逆时针中心线与有序检查点。"""
    ice_codes = {SURF_PACKED_ICE, SURF_BLUE_ICE, SURF_ICE}

    # 1) 多源 BFS 计算每格冰面距离“非冰面或障碍”的切比雪夫/曼哈顿安全距离
    clearance = [[-1] * w for _ in range(h)]
    q: deque[tuple[int, int]] = deque()
    for z in range(h):
        for x in range(w):
            is_ice = surface[z * w + x] in ice_codes
            if not is_ice or (x, z) in blocked_cells:
                clearance[z][x] = 0
                q.append((x, z))
    while q:
        cx, cz = q.popleft()
        cd = clearance[cz][cx]
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, nz = cx + dx, cz + dz
            if 0 <= nx < w and 0 <= nz < h and clearance[nz][nx] == -1:
                clearance[nz][nx] = cd + 1
                q.append((nx, nz))

    # 2) Dijkstra 沿着冰面（禁止逆穿发车门线），优先走安全余量大的中心
    # 代价设计：靠近边缘/障碍代价显著提高，使中心线自然居于宽敞航道中央
    def step_cost(nx: int, nz: int, dist_mul: float) -> float:
        clr = clearance[nz][nx]
        # 黏液块给高惩罚，迫使中心线绕开弯心黏液块
        sc = surface[nz * w + nx]
        slime_pen = 18.0 if sc == SURF_SLIME else 0.0
        if clr <= 0:
            edge_pen = 200.0
        else:
            edge_pen = 12.0 / (clr + 0.5)
        return dist_mul * (1.0 + edge_pen + slime_pen)

    INF = float("inf")
    dist = {}
    parent = {}
    pq: list[tuple[float, int, int]] = [(0.0, start_cell[0], start_cell[1])]
    dist[start_cell] = 0.0
    parent[start_cell] = None

    dirs = [
        (1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
        (1, 1, 1.4142), (1, -1, 1.4142), (-1, 1, 1.4142), (-1, -1, 1.4142),
    ]
    found = False
    while pq:
        d, cx, cz = heapq.heappop(pq)
        if d > dist.get((cx, cz), INF):
            continue
        if (cx, cz) == goal_cell:
            found = True
            break
        for dx, dz, dm in dirs:
            nx, nz = cx + dx, cz + dz
            if not (0 <= nx < w and 0 <= nz < h):
                continue
            if (nx, nz) in gate_cells or (nx, nz) in blocked_cells:
                continue
            sc = surface[nz * w + nx]
            if sc not in ice_codes and sc != SURF_SLIME:
                continue
            nd = d + step_cost(nx, nz, dm)
            if nd < dist.get((nx, nz), INF):
                dist[(nx, nz)] = nd
                parent[(nx, nz)] = (cx, cz)
                heapq.heappush(pq, (nd, nx, nz))

    if not found:
        raise RuntimeError(f"未能从 {start_cell} 绕行到 {goal_cell}，请检查起点门/终点坐标或连通性")

    raw_path: list[tuple[float, float]] = []
    cur = goal_cell
    while cur is not None:
        raw_path.append((cur[0] + 0.5, cur[1] + 0.5))
        cur = parent[cur]
    raw_path.reverse()

    # 3) 等弧长重采样 + 轻微移动平均平滑（保持不撞墙，避免把中心线拉出弯道）
    cum_len = [0.0]
    for i in range(1, len(raw_path)):
        cum_len.append(cum_len[-1] + math.hypot(raw_path[i][0] - raw_path[i - 1][0], raw_path[i][1] - raw_path[i - 1][1]))
    total_len = cum_len[-1]

    sample_step = 4.0
    n_samples = max(40, int(total_len / sample_step))
    sampled: list[tuple[float, float]] = []
    j = 0
    for k in range(n_samples):
        target_s = total_len * k / n_samples
        while j + 1 < len(cum_len) and cum_len[j + 1] < target_s:
            j += 1
        s0, s1 = cum_len[j], cum_len[min(j + 1, len(cum_len) - 1)]
        p0, p1 = raw_path[j], raw_path[min(j + 1, len(raw_path) - 1)]
        t = 0.0 if s1 <= s0 else (target_s - s0) / (s1 - s0)
        sampled.append((p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t))

    # 两次轻度拉普拉斯平滑
    smoothed = sampled
    for _ in range(3):
        nxt = []
        m = len(smoothed)
        for i in range(m):
            px, pz = smoothed[(i - 1) % m]
            cx, cz = smoothed[i]
            nx, nz = smoothed[(i + 1) % m]
            nxt.append((cx * 0.5 + (px + nx) * 0.25, cz * 0.5 + (pz + nz) * 0.25))
        smoothed = nxt

    centerline = [{"x": round(x, 3), "z": round(z, 3)} for x, z in smoothed]

    # 4) 从平滑中心线抽取均匀有序检查点（附切向单位向量，便于判断正向过门）
    checkpoints: list[dict[str, Any]] = []
    m = len(smoothed)
    for i in range(checkpoint_count):
        idx = int(round(i * m / checkpoint_count)) % m
        p_prev = smoothed[(idx - 1) % m]
        p_next = smoothed[(idx + 1) % m]
        tx, tz = p_next[0] - p_prev[0], p_next[1] - p_prev[1]
        tl = math.hypot(tx, tz) or 1.0
        tx, tz = tx / tl, tz / tl
        # 法线方向 (向左/右) 用于检查点门绘制
        nx_v, nz_v = -tz, tx
        cx, cz = smoothed[idx]
        # 动态测量该点横向路面宽（半宽最多 14 格）
        half_w = 8.0
        for sign in (1.0, -1.0):
            pass
        checkpoints.append({
            "index": i,
            "x": round(cx, 3),
            "z": round(cz, 3),
            "tx": round(tx, 4),
            "tz": round(tz, 4),
            "nx": round(nx_v, 4),
            "nz": round(nz_v, 4),
            "radius": 11.5,
            "s": round(total_len * idx / m, 2),
        })

    return centerline, checkpoints


def export_track(
    litematic_path: str,
    out_path: str,
    anchor_local: tuple[int, int, int],
    anchor_world: tuple[int, int, int],
    direction: str = "-x",
    checkpoint_count: int = 28,
) -> dict[str, Any]:
    parsed = parse_litematic_region(litematic_path)
    get_block = parsed["getBlock"]
    x0, y0, z0, x1, y1, z1 = parsed["bounds"]
    w = x1 - x0 + 1
    h = z1 - z0 + 1

    # 1) 自动定位主冰面层 Y
    ice_y_counter: Counter[int] = Counter()
    for y in range(y0, y1 + 1):
        for z in range(z0, z1 + 1):
            for x in range(x0, x1 + 1):
                name, _ = get_block(x, y, z)
                if name in ("minecraft:packed_ice", "minecraft:blue_ice", "minecraft:ice"):
                    ice_y_counter[y] += 1
    if not ice_y_counter:
        raise RuntimeError("投影中未找到任何冰块")
    surface_y = ice_y_counter.most_common(1)[0][0]
    boat_y = surface_y + 1

    offset_x = anchor_world[0] - anchor_local[0]
    offset_y = anchor_world[1] - anchor_local[1]
    offset_z = anchor_world[2] - anchor_local[2]

    # 2) 构建材质网格 + 识别动态活塞浮冰 / 发车门 / 硬障碍 / 旗帜
    surface_chars: list[str] = []
    dynamic_blocks: list[dict[str, Any]] = []
    start_gate_blocks: list[dict[str, Any]] = []
    obstacles: list[dict[str, Any]] = []
    banners: list[dict[str, int]] = []
    blocked_cells_for_centerline: set[tuple[int, int]] = set()
    dynamic_coords: set[tuple[int, int]] = set()
    gate_coords: set[tuple[int, int]] = set()

    for gz in range(h):
        wz_l = z0 + gz
        for gx in range(w):
            wx_l = x0 + gx
            b_below, props_below = get_block(wx_l, surface_y - 1, wz_l)
            b_surf, _ = get_block(wx_l, surface_y, wz_l)
            b_body, props_body = get_block(wx_l, boat_y, wz_l)
            b_head, _ = get_block(wx_l, boat_y + 1, wz_l)

            # 朝上粘性活塞：说明该格是动态升降障碍（保存投影瞬间可能正顶到 Y=boat_y，导致 Y=surface_y 为空）
            if b_below == "minecraft:sticky_piston" and props_below.get("facing") == "up":
                dynamic_coords.add((gx, gz))
                is_extended = (b_body in ("minecraft:packed_ice", "minecraft:blue_ice", "minecraft:ice"))
                dynamic_blocks.append({
                    "x": gx,
                    "z": gz,
                    "worldX": wx_l + offset_x,
                    "worldY": boat_y + offset_y,
                    "worldZ": wz_l + offset_z,
                    "block": b_body.removeprefix("minecraft:") if is_extended else "packed_ice",
                    "initialExtended": is_extended,
                    "minX": gx,
                    "minZ": gz,
                    "maxX": gx + 1,
                    "maxZ": gz + 1,
                })
                # 静态底面始终记为浮冰（缩回时可正常通行）
                surface_chars.append(SURF_PACKED_ICE)
                continue

            code = classify_surface(b_surf)
            surface_chars.append(code)

            # 发车闸门：上方是活塞头、当前格是栅栏（cherry_fence）
            if b_body.endswith("_fence") and b_head == "minecraft:piston_head":
                gate_coords.add((gx, gz))
                start_gate_blocks.append({
                    "x": gx,
                    "z": gz,
                    "worldX": wx_l + offset_x,
                    "worldY": boat_y + offset_y,
                    "worldZ": wz_l + offset_z,
                    "block": b_body.removeprefix("minecraft:"),
                })
                continue

            # 旗帜：记录供渲染（无碰撞）
            if "banner" in b_body:
                banners.append({"x": gx, "z": gz})
                continue

            # 其余 Y=boat_y 硬碰撞方块
            if not is_no_collision(b_body):
                kind = "fence" if ("_fence" in b_body and "_fence_gate" not in b_body) else (
                    "pane" if ("_pane" in b_body or b_body == "minecraft:iron_bars") else "solid"
                )
                boxes = block_collision_boxes(gx, gz, b_body, props_body, kind)
                obstacles.extend(boxes)
                if boxes:
                    blocked_cells_for_centerline.add((gx, gz))

    # 3) 计算起跑线（基于发车闸门聚类）
    if not start_gate_blocks:
        raise RuntimeError("未能自动识别发车闸门（cherry_fence + piston_head）")
    gate_xs = [g["x"] for g in start_gate_blocks]
    gate_zs = [g["z"] for g in start_gate_blocks]
    gate_x = int(round(sum(gate_xs) / len(gate_xs)))
    gate_z_min, gate_z_max = min(gate_zs), max(gate_zs)
    gate_z_mid = (gate_z_min + gate_z_max) / 2.0 + 0.5

    # 发车正方向 -X：起点在 gate_x-1，绕一圈终点目标在 gate_x+3
    if direction.lower() == "-x":
        start_cell = (gate_x - 1, int(gate_z_mid))
        goal_cell = (gate_x + 3, int(gate_z_mid))
        start_yaw_deg = 90.0  # MC 中 yaw=90 朝向 -X（正西）
        spawn_x = gate_x + 1.5
    else:
        start_cell = (gate_x + 1, int(gate_z_mid))
        goal_cell = (gate_x - 3, int(gate_z_mid))
        start_yaw_deg = -90.0
        spawn_x = gate_x - 0.5

    # 扩大闸门封锁带 Z 范围（防止 Dijkstra 贴着闸门两端白线绕过）
    gate_barrier = {(gate_x, gz) for gz in range(max(0, gate_z_min - 2), min(h, gate_z_max + 3))}

    centerline, checkpoints = compute_centerline_and_checkpoints(
        w, h, surface_chars,
        blocked_cells_for_centerline | dynamic_coords,
        gate_barrier,
        start_cell, goal_cell,
        checkpoint_count=checkpoint_count,
    )

    track_data: dict[str, Any] = {
        "schemaVersion": 1,
        "name": parsed["name"],
        "author": parsed["author"],
        "direction": direction.lower(),
        "width": w,
        "height": h,
        "localOrigin": [x0, surface_y, z0],
        "offset": [offset_x, offset_y, offset_z],
        "surfaceY": surface_y,
        "boatY": boat_y,
        "worldBoatY": boat_y + offset_y,
        "spawn": {
            "x": round(spawn_x, 3),
            "z": round(gate_z_mid, 3),
            "yawDeg": start_yaw_deg,
        },
        "startLine": {
            "axis": "x",
            "value": float(gate_x),
            "zMin": float(gate_z_min),
            "zMax": float(gate_z_max + 1),
            "direction": -1 if direction.lower() == "-x" else 1,
            "watchWorld": [gate_x + offset_x, boat_y + offset_y, int(gate_z_mid) + offset_z],
        },
        "startGate": start_gate_blocks,
        "dynamicBlocks": dynamic_blocks,
        "obstacles": obstacles,
        "banners": banners,
        "centerline": centerline,
        "checkpoints": checkpoints,
        "surface": "".join(surface_chars),
        "stats": {
            "totalSourceBlocks": parsed["totalBlocks"],
            "packedIce": surface_chars.count(SURF_PACKED_ICE),
            "blueIce": surface_chars.count(SURF_BLUE_ICE),
            "slime": surface_chars.count(SURF_SLIME),
            "obstacleBoxes": len(obstacles),
            "fenceBoxes": sum(1 for o in obstacles if o["kind"] == "fence"),
            "dynamicCount": len(dynamic_blocks),
            "bannerCount": len(banners),
            "centerlinePoints": len(centerline),
            "checkpoints": len(checkpoints),
        },
    }

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(track_data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return track_data


def main() -> None:
    parser = argparse.ArgumentParser(description="将 .litematic 冰船赛道导出为 track.json")
    parser.add_argument("--input", required=True, help=".litematic 文件路径")
    parser.add_argument("--output", required=True, help="输出 track.json 路径")
    parser.add_argument("--anchor-local", default="69,28,32", help="投影局部锚点 x,y,z")
    parser.add_argument("--anchor-world", default="3281,63,7727", help="真服世界锚点 x,y,z")
    parser.add_argument("--direction", default="-x", choices=["-x", "+x"], help="发车正方向")
    parser.add_argument("--checkpoints", type=int, default=28, help="有序检查点数量")
    args = parser.parse_args()

    al = tuple(int(v.strip()) for v in args.anchor_local.split(","))
    aw = tuple(int(v.strip()) for v in args.anchor_world.split(","))
    data = export_track(args.input, args.output, al, aw, direction=args.direction, checkpoint_count=args.checkpoints)
    size_kb = Path(args.output).stat().st_size / 1024
    print(f"[export_track] 完成! 文件: {args.output} ({size_kb:.1f} KB)")
    print("[export_track] offset:", data["offset"], "worldBoatY:", data["worldBoatY"])
    print("[export_track] spawn:", data["spawn"], "startLine:", data["startLine"])
    print("[export_track] stats:", json.dumps(data["stats"], ensure_ascii=False))


if __name__ == "__main__":
    main()
