#!/usr/bin/env python3
"""gen_mapart_projections.py — 生成分级测试用地图画（map-art）.litematic 投影。

纯本地离线任务：不联网、不依赖 Pillow、不占用 MC 服务器。

生成真实可解析的 Litematica `.litematic`（gzip → NBT）：
  Regions.<Region>.Position / Size / BlockStatePalette / BlockStates
BlockStates 采用 Minecraft 1.16+ 的 SimpleBitStorage **跨 long 连续位流** 打包
（bitIndex = i*bits；一个值可横跨相邻两个 long），与
`vmtools_next.adapters.litematica.litematica_parser._decode_block_states` 完全互逆。

图案为真实可辨认的合成图：
  * 对角线 16 色渐变色带（背景）
  * 中央 16 色色轮（按极角分配到 16 个 wedge）
  * 底部一排 16 个实心色块（图例，强制覆盖全部 16 种混凝土）
  * 外框棋盘格（黑白相间）
全部 16 种 `*_concrete` 每次生成均被使用。

用法：
  # 生成三档（默认输出到 backend/uploads/build_projections/）
  python scripts/gen_mapart_projections.py

  # 仅生成指定尺寸
  python scripts/gen_mapart_projections.py --preset 128

  # 生成后立即校验（parse_file / get_projection_info / get_material_requirements）
  python scripts/gen_mapart_projections.py --verify

  # 仅校验已存在文件（不重新生成）
  python scripts/gen_mapart_projections.py --verify-only --preset all

  # 仅校验 1024 的头信息 + 抽样若干层（内存受限时使用）
  python scripts/gen_mapart_projections.py --verify-lite <path>
"""
from __future__ import annotations

import argparse
import gzip
import math
import os
import struct
import sys
import zlib
from pathlib import Path

import nbtlib
from nbtlib.tag import Compound, Int, List as NbtList, Long, String

# ---------------------------------------------------------------------------
# 16 种混凝土（任务要求的规范顺序）
# ---------------------------------------------------------------------------
CONCRETE_COLORS = [
    "white", "orange", "magenta", "light_blue", "yellow", "lime", "pink",
    "gray", "light_gray", "cyan", "purple", "blue", "brown", "green", "red",
    "black",
]
CONCRETE_BLOCKS = [f"minecraft:{c}_concrete" for c in CONCRETE_COLORS]

# 色轮 wedge 顺序（色相环 + 中性色），恰好包含全部 16 种
WHEEL_ORDER = [
    "red", "orange", "yellow", "lime", "green", "cyan", "light_blue", "blue",
    "purple", "magenta", "pink", "brown", "white", "light_gray", "gray", "black",
]

# 预览用近似 RGB（仅用于 PNG 缩略图，与真实建造无关）
CONCRETE_RGB = {
    "white": (207, 213, 214), "orange": (224, 97, 0), "magenta": (169, 48, 159),
    "light_blue": (58, 175, 217), "yellow": (240, 175, 21), "lime": (94, 168, 24),
    "pink": (214, 101, 143), "gray": (73, 76, 78), "light_gray": (125, 125, 115),
    "cyan": (21, 137, 145), "purple": (100, 32, 156), "blue": (44, 46, 143),
    "brown": (96, 60, 32), "green": (73, 91, 36), "red": (142, 33, 33),
    "black": (8, 10, 15),
}

# palette = [air(0)] + CONCRETE_BLOCKS(1..16)
PALETTE_BLOCKS = ["minecraft:air"] + CONCRETE_BLOCKS
NAME_TO_PALETTE_IDX = {name: i for i, name in enumerate(PALETTE_BLOCKS)}


def bits_for_palette(palette_size: int) -> int:
    """与 parser 一致：bits = max(2, ceil(log2(palette_size)))。"""
    return max(2, math.ceil(math.log2(max(palette_size, 1))))


# ---------------------------------------------------------------------------
# 图案生成：返回二维矩阵 [z][x] = concrete 颜色名
# ---------------------------------------------------------------------------
def generate_pattern(width: int, height: int) -> list[list[str]]:
    """生成真实可辨认的 16 色合成图案（width×height，height 为 Z 深度）。"""
    w, h = width, height
    grid: list[list[str]] = [["white"] * w for _ in range(h)]

    # 结构尺寸
    t = max(2, min(w, h) // 64)          # 棋盘外框厚度
    strip_h = max(4, h // 10)            # 底部色块条高度
    cx, cz = w / 2.0, h * 0.52           # 色轮圆心
    R = 0.40 * min(w, h)                 # 色轮半径
    diag_den = float(w + h - 2) if (w + h - 2) > 0 else 1.0

    for z in range(h):
        row = grid[z]
        in_strip = z >= h - strip_h
        for x in range(w):
            # 1) 背景：对角线 16 色渐变色带
            band = int((x + z) * 16 / diag_den) % 16
            color = WHEEL_ORDER[band]

            # 2) 中央色轮：按极角分配到 16 个 wedge
            dx = x - cx
            dz = z - cz
            dist = math.hypot(dx, dz)
            if dist <= R:
                ang = math.atan2(dz, dx)
                if ang < 0:
                    ang += 2 * math.pi
                wedge = int(ang / (2 * math.pi) * 16) % 16
                color = WHEEL_ORDER[wedge]
                if dist >= R * 0.92:
                    color = "black"          # 色轮外描边
                elif dist <= R * 0.10:
                    color = "white"          # 圆心亮点

            # 3) 底部 16 色实心色块（图例，强制覆盖全部 16 种）
            if in_strip:
                idx = min(15, x * 16 // w)
                color = CONCRETE_COLORS[idx]
                # 色块之间的 1px 黑分隔线
                if x > 0 and (x * 16 % w) < 16 and (x * 16 // w) != ((x - 1) * 16 // w):
                    color = "black"

            row[x] = color

    # 4) 外框棋盘格（覆盖最外层 t 像素）
    for z in range(h):
        row = grid[z]
        for x in range(w):
            if x < t or x >= w - t or z < t or z >= h - t:
                row[x] = "black" if ((x // t) + (z // t)) % 2 == 0 else "white"

    return grid


# ---------------------------------------------------------------------------
# 编码：indices → 跨 long 连续位流（Minecraft SimpleBitStorage）
# ---------------------------------------------------------------------------
def encode_block_states(indices: list[int], bits: int) -> list[int]:
    """把 block palette 索引打包成 signed int64 列表（跨 long 连续）。"""
    n = len(indices)
    if n == 0:
        return []
    n_longs = (n * bits + 63) // 64
    arr = [0] * n_longs
    mask = (1 << bits) - 1
    for i, val in enumerate(indices):
        bit = i * bits
        li = bit >> 6
        off = bit & 63
        v = val & mask
        arr[li] |= v << off
        if off + bits > 64:                    # 横跨到下一个 long
            arr[li + 1] |= v >> (64 - off)
    # 截断到 64 位并转 signed
    out = []
    for v in arr:
        v &= (1 << 64) - 1
        if v >= (1 << 63):
            v -= (1 << 64)
        out.append(v)
    return out


# ---------------------------------------------------------------------------
# 写 .litematic（gzip → NBT）
# ---------------------------------------------------------------------------
def write_litematic(path: str, width: int, height: int, depth: int,
                    grid: list[list[str]], name: str, description: str,
                    position=(0, 0, 0)) -> dict:
    """把二维图案 grid 写成真实 .litematic 文件，返回编码统计。"""
    palette_size = len(PALETTE_BLOCKS)
    bits = bits_for_palette(palette_size)
    total = width * depth

    # 3D 索引顺序：x 最快、y 次之、z 最慢（与 parser 一致；厚度 height 层）
    indices: list[int] = []
    for z in range(depth):
        row = grid[z]
        for y in range(height):
            for x in range(width):
                cell = row[x]
                indices.append(NAME_TO_PALETTE_IDX[f"minecraft:{cell}_concrete"])

    encoded = encode_block_states(indices, bits)

    # --- NBT ---
    root = Compound()
    metadata = Compound()
    metadata["Name"] = String(name)
    metadata["Author"] = String("VMTools-projection-maker")
    metadata["Description"] = String(description)
    metadata["RegionCount"] = Int(1)
    metadata["TotalBlocks"] = Int(total)
    metadata["TotalVolume"] = Int(width * height * depth)
    metadata["TimeCreated"] = Long(1765000000)
    root["Metadata"] = metadata

    region = Compound()
    pos = Compound()
    pos["x"], pos["y"], pos["z"] = Int(position[0]), Int(position[1]), Int(position[2])
    region["Position"] = pos
    size = Compound()
    size["x"], size["y"], size["z"] = Int(width), Int(height), Int(depth)
    region["Size"] = size

    palette_tags = NbtList[Compound]()
    for bname in PALETTE_BLOCKS:
        tag = Compound()
        tag["Name"] = String(bname)
        palette_tags.append(tag)
    region["BlockStatePalette"] = palette_tags

    states_tags = NbtList[Long]()
    for v in encoded:
        states_tags.append(Long(v))
    region["BlockStates"] = states_tags

    region["TileEntities"] = NbtList[Compound]()
    region["Entities"] = NbtList[Compound]()
    region["PendingBlockTicks"] = NbtList[Compound]()
    region["PendingFluidTicks"] = NbtList[Compound]()

    regions = Compound()
    regions["Main"] = region
    root["Regions"] = regions

    root["Version"] = Int(6)
    root["MinecraftDataVersion"] = Int(3700)

    nbt_file = nbtlib.File(root)
    nbt_file.root_name = ""
    nbt_file.gzipped = True
    nbt_file.save(path)

    return {
        "width": width, "height": height, "depth": depth,
        "palette_size": palette_size, "bits": bits,
        "total_blocks": total, "longs": len(encoded),
        "file_size": os.path.getsize(path),
    }


# ---------------------------------------------------------------------------
# 极简 PNG 写出（纯 Python，无 Pillow）
# ---------------------------------------------------------------------------
def write_png(path: str, width: int, height: int, rgb: bytearray) -> None:
    stride = width * 3
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0
        raw.extend(rgb[y * stride:(y + 1) * stride])

    def chunk(typ: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + typ + data
                + struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", ihdr))
        f.write(chunk(b"IDAT", zlib.compress(bytes(raw), 9)))
        f.write(chunk(b"IEND", b""))


def render_preview(grid: list[list[str]], out_path: str, max_dim: int = 512) -> tuple[int, int]:
    """把图案渲染为 PNG（必要时最近邻下采样到 max_dim 以内）。"""
    h = len(grid)
    w = len(grid[0]) if h else 0
    scale = max(1, math.ceil(max(w, h) / max_dim))
    pw, ph = (w + scale - 1) // scale, (h + scale - 1) // scale
    buf = bytearray(pw * ph * 3)
    i = 0
    for py in range(ph):
        sy = min(h - 1, py * scale)
        row = grid[sy]
        for px in range(pw):
            sx = min(w - 1, px * scale)
            r, g, b = CONCRETE_RGB[row[sx]]
            buf[i] = r; buf[i + 1] = g; buf[i + 2] = b
            i += 3
    write_png(out_path, pw, ph, buf)
    return pw, ph


# ---------------------------------------------------------------------------
# 生成入口
# ---------------------------------------------------------------------------
PRESETS = {
    "128": dict(width=128, depth=128, height=1,
                filename="mapart_128_fullcolor.litematic",
                name="mapart_128_fullcolor",
                description="128x128x1 full-color 16-concrete map art (color wheel + gradient + blocks + checker)"),
    "512": dict(width=512, depth=512, height=1,
                filename="mapart_512_stress.litematic",
                name="mapart_512_stress",
                description="512x512x1 full-color 16-concrete stress projection"),
    "1024": dict(width=1024, depth=1024, height=1,
                 filename="mapart_1024_stress.litematic",
                 name="mapart_1024_stress",
                 description="1024x1024x1 full-color 16-concrete oversized stress projection"),
}


def default_outdir() -> Path:
    # backend/scripts/ -> backend/uploads/build_projections
    return Path(__file__).resolve().parent.parent / "uploads" / "build_projections"


def generate_one(preset: str, outdir: Path, make_preview: bool = True) -> dict:
    cfg = PRESETS[preset]
    w, h, d = cfg["width"], cfg["height"], cfg["depth"]
    print(f"[gen] {preset}: {w}x{h}x{d} 生成图案...", flush=True)
    grid = generate_pattern(w, d)
    out_path = outdir / cfg["filename"]
    print(f"[gen] {preset}: 写 .litematic -> {out_path}", flush=True)
    stats = write_litematic(str(out_path), w, h, d, grid,
                            cfg["name"], cfg["description"])
    stats["path"] = str(out_path)
    if make_preview:
        prev = outdir / (cfg["filename"].replace(".litematic", "_preview.png"))
        pw, ph = render_preview(grid, str(prev))
        stats["preview"] = str(prev)
        stats["preview_size"] = [pw, ph]
        print(f"[gen] {preset}: 预览 {pw}x{ph} -> {prev}", flush=True)
    # 释放大对象
    del grid
    return stats


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
def _concrete_histogram(requirements) -> dict:
    hist = {}
    for r in requirements:
        if r.item_id.startswith("minecraft:") and r.item_id.endswith("_concrete"):
            hist[r.item_id] = r.count
    return hist


async def _verify_full(path: str, expect_w: int, expect_d: int, expect_h: int = 1) -> bool:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
    from vmtools_next.adapters.litematica.litematica_parser import LitematicaParser

    print(f"\n{'='*70}\n[verify] FULL PARSE: {path}", flush=True)
    parsed = await LitematicaParser.parse_file(path)
    info = await LitematicaParser.get_projection_info(path)
    reqs = await LitematicaParser.get_material_requirements(path)

    print(f"  parsed.total_blocks = {parsed.total_blocks}")
    print(f"  parsed.materials 种类 = {len(parsed.materials)}")
    print(f"  parsed.layers 层数 = {len(parsed.layers)}  (层 y key = {sorted(parsed.layers.keys())[:5]})")
    print(f"  info: size_x={info.size_x} size_y={info.size_y} size_z={info.size_z} "
          f"total_blocks={info.total_blocks} total_volume={info.total_volume} "
          f"region_count={info.region_count}")

    hist = _concrete_histogram(reqs)
    total_conc = sum(hist.values())
    print(f"  materials(concrete) 种类 = {len(hist)} / 16, 混凝土方块总数 = {total_conc}")
    missing = [f"minecraft:{c}_concrete" for c in CONCRETE_COLORS
               if f"minecraft:{c}_concrete" not in hist]
    print("  --- 16 色直方图 (item_id: count) ---")
    for c in CONCRETE_COLORS:
        iid = f"minecraft:{c}_concrete"
        print(f"    {iid:38s} {hist.get(iid, 0)}")

    ok = True
    if info.size_x != expect_w:
        print(f"  [FAIL] size_x={info.size_x} != {expect_w}"); ok = False
    if info.size_z != expect_d:
        print(f"  [FAIL] size_z={info.size_z} != {expect_d}"); ok = False
    if info.size_y != expect_h:
        print(f"  [FAIL] size_y={info.size_y} != {expect_h}"); ok = False
    expected_blocks = expect_w * expect_d
    if info.total_blocks != expected_blocks:
        print(f"  [FAIL] total_blocks={info.total_blocks} != w*h={expected_blocks}"); ok = False
    if len(hist) != 16:
        print(f"  [FAIL] 混凝土种类={len(hist)} != 16, missing={missing}"); ok = False
    if total_conc != expected_blocks:
        print(f"  [FAIL] 混凝土总数={total_conc} != {expected_blocks}"); ok = False
    print(f"  RESULT: {'PASS ✅' if ok else 'FAIL ❌'}")
    return ok


def verify_lite(path: str, expect_w: int | None = None, expect_d: int | None = None) -> bool:
    """只读 NBT 头信息 + 抽样解码（用于超大 1024 内存受限时的轻校验）。"""
    print(f"\n{'='*70}\n[verify] LITE (header + sample): {path}", flush=True)
    with gzip.open(path, "rb") as f:
        nbt = nbtlib.File.parse(f)
    md = nbt.get("Metadata", {})
    print(f"  Metadata.Name        = {md.get('Name')}")
    print(f"  Metadata.TotalVolume = {md.get('TotalVolume')}")
    print(f"  Metadata.TotalBlocks = {md.get('TotalBlocks')}")
    print(f"  Version              = {nbt.get('Version')}")
    regions = nbt.get("Regions", {})
    print(f"  Regions 数量          = {len(regions)}")
    ok = True
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
    from vmtools_next.adapters.litematica.litematica_parser import _decode_block_states, _palette_names

    for rn, rd in regions.items():
        size = rd.get("Size", {})
        sx, sy, sz = int(size.get("x", 0)), int(size.get("y", 0)), int(size.get("z", 0))
        pos = rd.get("Position", {})
        names = _palette_names(rd.get("BlockStatePalette", []))
        raw = rd.get("BlockStates", [])
        bits = bits_for_palette(len(names))
        print(f"  Region[{rn}]: Size=({sx},{sy},{sz}) Position=({pos.get('x')},{pos.get('y')},{pos.get('z')})")
        print(f"    palette={len(names)} 种, bits={bits}, BlockStates longs={len(raw)}, "
              f"期望 longs={(sx*sy*sz*bits + 63)//64}")
        if expect_w is not None and sx != expect_w:
            print(f"    [FAIL] size x={sx} != {expect_w}"); ok = False
        if expect_d is not None and sz != expect_d:
            print(f"    [FAIL] size z={sz} != {expect_d}"); ok = False
        # 抽样：解码前 4096 个 inde(前若干行) 与最后 4096 个
        n = sx * sy * sz
        sample_n = min(4096, n)
        head = _decode_block_states([int(x) for x in raw], bits, sample_n)
        used_head = sorted(set(head))
        ratio = sum(1 for v in head if v >= len(names)) / max(1, len(head))
        print(f"    抽样前 {sample_n} 个索引: 取值集合={used_head} (全部 < palette {len(names)}? "
              f"{'是' if ratio == 0 else '否'}), 越界比例={ratio:.4f}")
        if ratio != 0:
            print("    [FAIL] 抽样解码出现越界索引（数据异常）"); ok = False
    print(f"  RESULT: {'PASS ✅' if ok else 'FAIL ❌'} (lite)")
    return ok


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description="生成/校验分级 map-art .litematic 投影")
    ap.add_argument("--preset", choices=["128", "512", "1024", "all"], default="all")
    ap.add_argument("--outdir", default=None)
    ap.add_argument("--no-preview", action="store_true")
    ap.add_argument("--verify", action="store_true", help="生成后立即校验")
    ap.add_argument("--verify-only", action="store_true", help="只校验，不生成")
    ap.add_argument("--verify-lite", default=None, help="对指定文件做轻量校验(头信息+抽样)")
    ap.add_argument("--verify-lite-1024", action="store_true",
                    help="1024 只做轻量校验（内存受限时）")
    args = ap.parse_args(argv)

    if args.verify_lite:
        p = args.verify_lite
        ok = verify_lite(p)
        return 0 if ok else 1

    outdir = Path(args.outdir) if args.outdir else default_outdir()
    outdir.mkdir(parents=True, exist_ok=True)

    presets = list(PRESETS.keys()) if args.preset == "all" else [args.preset]

    stats_list = []
    if not args.verify_only:
        for p in presets:
            stats_list.append(generate_one(p, outdir, make_preview=not args.no_preview))
        print("\n[gen] 完成：")
        for s in stats_list:
            print(f"  {s['path']}  size={s['file_size']}B  "
                  f"bits={s['bits']}  longs={s['longs']}  blocks={s['total_blocks']}")

    if args.verify or args.verify_only:
        import asyncio
        all_ok = True
        for p in presets:
            cfg = PRESETS[p]
            path = str(outdir / cfg["filename"])
            if not os.path.exists(path):
                print(f"[verify] 缺失文件: {path}"); all_ok = False; continue
            if p == "1024" and args.verify_lite_1024:
                all_ok &= verify_lite(path, cfg["width"], cfg["depth"])
            else:
                all_ok &= asyncio.run(_verify_full(path, cfg["width"], cfg["depth"], cfg["height"]))
        print(f"\n[verify] 总体：{'ALL PASS ✅' if all_ok else 'HAS FAILURE ❌'}")
        return 0 if all_ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
