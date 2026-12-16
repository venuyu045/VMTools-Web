#!/usr/bin/env python3
"""gen_sample.py — 投影建造 2.0 样例投影生成脚本（§3.8）。

生成两份能被 `LitematicaParser.parse_file` 读回的 `.litematic`：

  1. sample_shell_3x3x3.litematic — AC-01：3×3×3 空心壳，26 块 minecraft:stone_bricks
  2. sample_state_8x6x5.litematic  — AC-02：小房子 blockstate 样例
     （oak_stairs facing 四向 × half bottom/top、oak_slab type top/bottom/double、
       oak_log axis x/y/z；另含 trapdoor / fence_gate 状态样例）

用法（在 backend 目录下）：
    .venv/bin/python scripts/projection_build/gen_sample.py --out /tmp/pb-samples --verify

实现要点：
  - 直接 nbtlib 写 .litematic（gzip → NBT），结构参照
    `backend/scripts/printer/verify_printer.py` 的 `generate_projection()`：
    Regions.<name>.{Position, Size, BlockStatePalette, BlockStates}。
  - BlockStates 用 Minecraft 1.16+ SimpleBitStorage 的跨 long 连续位流打包
    （bitIndex = i * bits；一个值可横跨相邻两个 long），与
    `litematica_parser._decode_block_states` 互逆。
  - palette 项支持 Properties：`{"Name": "minecraft:oak_stairs",
    "Properties": {"facing": "north", "half": "bottom"}}`，
    `_palette_names` 会拼成 `minecraft:oak_stairs[facing=north,half=bottom]`。
  - 索引顺序与 parser 一致：x 最快、y 次之、z 最慢（idx = x + sx*y + sx*sy*z）。
"""
from __future__ import annotations

import argparse
import asyncio
import math
import sys
from pathlib import Path

# 允许从任意 cwd 直接跑本脚本（不依赖 editable install 的 sys.path）
_BACKEND_DIR = Path(__file__).resolve().parents[2]
_SRC_DIR = _BACKEND_DIR / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

SHELL_FILENAME = "sample_shell_3x3x3.litematic"
STATE_FILENAME = "sample_state_8x6x5.litematic"


# ───────────────────────── 位打包（与 litematica_parser._decode_block_states 互逆） ─────────────────────────
def encode_block_states(indices: list[int], bits: int) -> list[int]:
    """把 palette 索引列表打包成 signed int64 列表（跨 long 连续位流）。"""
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
        if off + bits > 64:  # 一个值横跨相邻两个 long
            arr[li + 1] |= v >> (64 - off)
    out: list[int] = []
    for v in arr:
        v &= (1 << 64) - 1
        if v >= (1 << 63):
            v -= 1 << 64
        out.append(v)
    return out


def _bits_for_palette(palette_size: int) -> int:
    """与 parser 一致：bits = max(2, ceil(log2(palette_size)))。"""
    return max(2, math.ceil(math.log2(max(palette_size, 1))))


# ───────────────────────── 写 .litematic ─────────────────────────
def write_litematic(path: str | Path, size: tuple[int, int, int],
                    blocks: dict[tuple[int, int, int], tuple[str, dict | None]],
                    name: str, description: str) -> dict:
    """把 {(x,y,z): (block_name, props|None)} 写成 .litematic，返回统计。"""
    import nbtlib
    from nbtlib import Compound, Int, Long, String, List, LongArray

    sx, sy, sz = int(size[0]), int(size[1]), int(size[2])
    volume = sx * sy * sz
    if volume <= 0:
        raise ValueError("尺寸必须为正")

    # 合法性检查 + palette 去重（air 固定 0 号）
    state_keys: list[tuple[str, tuple[tuple[str, str], ...]]] = []
    seen: dict[tuple[str, tuple[tuple[str, str], ...]], int] = {
        ("minecraft:air", ()): 0,
    }
    for (x, y, z), (bname, props) in blocks.items():
        if not (0 <= x < sx and 0 <= y < sy and 0 <= z < sz):
            raise ValueError(f"坐标越界: {(x, y, z)} size={size}")
        key = (str(bname), tuple(sorted((str(k), str(v)) for k, v in (props or {}).items())))
        if key not in seen:
            seen[key] = len(state_keys) + 1
            state_keys.append(key)

    palette_len = len(state_keys) + 1  # + air
    bits = _bits_for_palette(palette_len)
    indices = [0] * volume
    for (x, y, z), (bname, props) in blocks.items():
        key = (str(bname), tuple(sorted((str(k), str(v)) for k, v in (props or {}).items())))
        indices[x + sx * y + sx * sy * z] = seen[key]

    encoded = encode_block_states(indices, bits)

    # --- NBT ---
    palette_tags = List[Compound]()
    air = Compound({"Name": String("minecraft:air")})
    palette_tags.append(air)
    for bname, prop_tuple in state_keys:
        entry = Compound({"Name": String(bname)})
        if prop_tuple:
            entry["Properties"] = Compound({k: String(v) for k, v in prop_tuple})
        palette_tags.append(entry)

    region = Compound({
        "Position": Compound({"x": Int(0), "y": Int(0), "z": Int(0)}),
        "Size": Compound({"x": Int(sx), "y": Int(sy), "z": Int(sz)}),
        "BlockStatePalette": palette_tags,
        "BlockStates": LongArray([Long(v) for v in encoded]),
        "TileEntities": List[Compound]([]),
        "Entities": List[Compound]([]),
    })
    metadata = Compound({
        "Name": String(name),
        "Author": String("VMTools-projection-build-sample"),
        "Description": String(description),
        "TotalVolume": Int(volume),
        "TotalBlocks": Int(len(blocks)),
        "RegionCount": Int(1),
    })
    root = Compound({
        "Version": Int(6),
        "MinecraftDataVersion": Int(3700),
        "Metadata": metadata,
        "Regions": Compound({"Main": region}),
    })
    nbtlib.File(root).save(str(path), gzipped=True)

    return {
        "path": str(path),
        "size": (sx, sy, sz),
        "volume": volume,
        "total_blocks": len(blocks),
        "palette": palette_len,
        "bits": bits,
        "longs": len(encoded),
    }


# ───────────────────────── 两个样例的方块布局 ─────────────────────────
def build_shell_3x3x3() -> tuple[tuple[int, int, int], dict]:
    """AC-01：3×3×3 空心壳 = 3³ − 1³ = 26 块 minecraft:stone_bricks。"""
    size = (3, 3, 3)
    blocks: dict[tuple[int, int, int], tuple[str, dict | None]] = {}
    for x in range(3):
        for y in range(3):
            for z in range(3):
                if (x, y, z) != (1, 1, 1):  # 中心留空
                    blocks[(x, y, z)] = ("minecraft:stone_bricks", None)
    assert len(blocks) == 26
    return size, blocks


def _facing_for_ring(x: int, z: int) -> str:
    """屋顶边一圈楼梯的朝向（朝外）：z=1 北 / z=3 南 / x=1 西 / 其余东。"""
    if z == 1:
        return "north"
    if z == 3:
        return "south"
    if x == 1:
        return "west"
    return "east"


def build_state_8x6x5() -> tuple[tuple[int, int, int], dict]:
    """AC-02：8×6×5 小房子状态样例（总量 99 块 ≤ 100）。

    覆盖：
      - oak_stairs：facing north/east/south/west × half bottom/top
      - oak_slab：type top / bottom / double
      - oak_log：axis x / y / z
      - oak_trapdoor / oak_fence_gate（§3.6 的 Node 状态放置增强样例）
    """
    size = (8, 6, 5)  # sx, sy, sz
    blocks: dict[tuple[int, int, int], tuple[str, dict | None]] = {}

    def put(x: int, y: int, z: int, name: str, props: dict | None = None) -> None:
        blocks[(x, y, z)] = (f"minecraft:{name}", props)

    # 地板 y=0：x 1..6 × z 1..3（18 块）
    for x in range(1, 7):
        for z in range(1, 4):
            put(x, 0, z, "oak_planks")

    # 墙 y=1..2：外圈（每层 14 块）；四角用 oak_log[axis=y] 当柱子
    for y in (1, 2):
        for x in range(1, 7):
            for z in range(1, 4):
                if x in (1, 6) or z in (1, 3):
                    if x in (1, 6) and z in (1, 3):
                        put(x, y, z, "oak_log", {"axis": "y"})
                    else:
                        put(x, y, z, "oak_planks")

    # 屋顶檐 y=3（half=bottom）/ y=4（half=top）：一圈 oak_stairs，四向全覆盖
    for y, half in ((3, "bottom"), (4, "top")):
        for x in range(1, 7):
            for z in range(1, 4):
                if x in (1, 6) or z in (1, 3):
                    put(x, y, z, "oak_stairs",
                        {"facing": _facing_for_ring(x, z), "half": half})

    # 屋顶面 y=5：oak_slab[type=top] 铺满（18 块）
    for x in range(1, 7):
        for z in range(1, 4):
            put(x, 5, z, "oak_slab", {"type": "top"})

    # 屋顶面上的横梁：oak_log[axis=x] 4 块 + oak_log[axis=z] 3 块（覆盖 top slab）
    for x in range(2, 6):
        put(x, 5, 2, "oak_log", {"axis": "x"})
    for z in range(1, 4):
        put(6, 5, z, "oak_log", {"axis": "z"})

    # 门口台阶：oak_slab 的 bottom / top / double 三种 type
    put(3, 0, 0, "oak_slab", {"type": "bottom"})
    put(4, 0, 0, "oak_slab", {"type": "top"})
    put(2, 0, 0, "oak_slab", {"type": "double"})

    # §3.6 状态放置增强的样例：trapdoor（half 上/下 + facing）+ fence_gate（facing）
    put(0, 1, 1, "oak_trapdoor", {"facing": "east", "half": "top"})
    put(0, 1, 2, "oak_trapdoor", {"facing": "west", "half": "bottom"})
    put(7, 1, 1, "oak_fence_gate", {"facing": "north"})
    put(7, 1, 2, "oak_fence_gate", {"facing": "south"})

    assert len(blocks) == 99, len(blocks)
    return size, blocks


# ───────────────────────── 生成 / 校验 ─────────────────────────
def generate_all(out_dir: str | Path) -> list[dict]:
    """生成两份样例投影，返回统计列表。"""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    stats: list[dict] = []
    size, blocks = build_shell_3x3x3()
    stats.append(write_litematic(
        out / SHELL_FILENAME, size, blocks,
        name="projection-build-sample-shell-3x3x3",
        description="投影建造2.0 样例 AC-01：3x3x3 空心壳 26 块 stone_bricks",
    ))
    size2, blocks2 = build_state_8x6x5()
    stats.append(write_litematic(
        out / STATE_FILENAME, size2, blocks2,
        name="projection-build-sample-state-8x6x5",
        description="投影建造2.0 样例 AC-02：blockstate 小房子样例（stairs/slab/log/trapdoor/fence_gate）",
    ))
    return stats


def _state_strings(parsed) -> list[str]:
    return [bs for blocks in (parsed.layers or {}).values() for (_x, _y, _z, bs) in blocks]


def _has(states: list[str], block: str, tokens: list[str]) -> bool:
    prefix = f"minecraft:{block}["
    return any(s.startswith(prefix) and all(tok in s for tok in tokens) for s in states)


def verify_samples(out_dir: str | Path) -> bool:
    """用 LitematicaParser.parse_file 读回两份样例并断言。"""
    from vmtools_next.adapters.litematica import LitematicaParser

    out = Path(out_dir)
    ok = True

    shell_path = out / SHELL_FILENAME
    parsed = asyncio.run(LitematicaParser.parse_file(str(shell_path)))
    shell_total = sum(len(v) for v in parsed.layers.values())
    shell_size = LitematicaParser.bounding_size(parsed)
    print(f"[verify] {SHELL_FILENAME}: total={shell_total} size={shell_size[0]}x{shell_size[1]}x{shell_size[2]}")
    if shell_total != 26:
        print(f"  ❌ 期望 total=26，实际 {shell_total}")
        ok = False
    if tuple(shell_size) != (3, 3, 3):
        print(f"  ❌ 期望 size=3x3x3，实际 {shell_size}")
        ok = False
    center_occupied = any(
        (x, y, z) == (1, 1, 1)
        for y, blocks in parsed.layers.items()
        for (x, _y, z, _bs) in blocks
    )
    if center_occupied:
        print("  ❌ 中心 (1,1,1) 不为空，不是空心壳")
        ok = False

    state_path = out / STATE_FILENAME
    parsed2 = asyncio.run(LitematicaParser.parse_file(str(state_path)))
    state_total = sum(len(v) for v in parsed2.layers.values())
    state_size = LitematicaParser.bounding_size(parsed2)
    print(f"[verify] {STATE_FILENAME}: total={state_total} size={state_size[0]}x{state_size[1]}x{state_size[2]}")
    if state_total > 100:
        print(f"  ❌ 期望 total<=100，实际 {state_total}")
        ok = False
    if tuple(state_size) != (8, 6, 5):
        print(f"  ❌ 期望 size=8x6x5，实际 {state_size}")
        ok = False

    states = _state_strings(parsed2)
    required = []
    for facing in ("north", "east", "south", "west"):
        for half in ("bottom", "top"):
            required.append(("oak_stairs", [f"facing={facing}", f"half={half}"]))
    for t in ("top", "bottom", "double"):
        required.append(("oak_slab", [f"type={t}"]))
    for axis in ("x", "y", "z"):
        required.append(("oak_log", [f"axis={axis}"]))
    missing = [f"{b} {tokens}" for b, tokens in required if not _has(states, b, tokens)]
    if missing:
        print(f"  ❌ state 覆盖缺失: {missing}")
        ok = False
    else:
        print(f"  state 覆盖: stairs 4向×2half / slab 3type / log 3axis 全齐")

    print("✅ 校验通过：样例投影可被 LitematicaParser.parse_file 读回" if ok else "❌ 校验失败")
    return ok


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="投影建造 2.0 样例投影生成脚本")
    ap.add_argument("--out", required=True, help="输出目录（生成两个 .litematic）")
    ap.add_argument("--verify", action="store_true", help="生成后调 LitematicaParser.parse_file 读回校验")
    args = ap.parse_args(argv)

    stats = generate_all(args.out)
    for s in stats:
        print(f"已生成 {s['path']}  size={s['size'][0]}x{s['size'][1]}x{s['size'][2]} "
              f"total={s['total_blocks']} palette={s['palette']} bits={s['bits']}")

    if args.verify:
        return 0 if verify_samples(args.out) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
