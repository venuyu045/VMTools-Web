#!/usr/bin/env python3
"""verify_printer.py — mf 打印机「一键实机验证」脚本。

三种用法：
  1) 生成一个极小的测试投影（合法 .litematic）:
       python verify_printer.py gen --out /tmp/printer-selftest.litematic
  2) 离线校验一个投影（解析并打印方块数/尺寸）:
       python verify_printer.py validate --file /tmp/printer-selftest.litematic
  3) 走后端 REST 做端到端验证（需已登录 token、目标 bot 在线、printer 插件已启用）:
       python verify_printer.py run --base-url http://127.0.0.1:8080 --token <TOKEN> \
           --bot-id mf-001 --generate-auto --origin 100 64 -200 --use-coordinator

  也可以带已有投影： --litematic /opt/uploads/demo.litematic

设计说明：
  - 仅用 Python 标准库（urllib）发 HTTP，方便在任何机器上跑。
  - 默认生成的测试投影 = 5×3×1 的 stone 墙（15 块）；origin 决定它建在世界哪里，
    **务必对准有权限的测试区**。
  - 判定标准：轮询 /api/printer/status，直到 state=completed 或 remaining=0；
    且 done >= 期望方块数。完成后请到游戏内目视复核（脚本会打印核对清单）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request


# ───────────────────────── 投影生成 / 校验 ─────────────────────────
def generate_projection(path: str, sx: int = 5, sy: int = 3, sz: int = 1,
                        block: str = "minecraft:stone") -> int:
    """生成一个实心长方体投影（默认 5×3×1 stone 墙），返回方块数。"""
    import nbtlib
    from nbtlib import File, Compound, Int, Long, String, List, LongArray

    volume = sx * sy * sz
    if volume <= 0:
        raise ValueError("尺寸必须为正")
    # 调色板 [air, block] → 索引 0/1；bits = max(2, ceil(log2(2))) = 2
    bits = 2
    val = 0
    for i in range(volume):
        val |= (1 << (bits * i))  # 每格索引 = 1（block）
    if val >= (1 << 63):
        val -= (1 << 64)

    palette = List[Compound]([
        Compound({"Name": String("minecraft:air")}),
        Compound({"Name": String(block)}),
    ])
    region = Compound({
        "Position": Compound({"x": Int(0), "y": Int(0), "z": Int(0)}),
        "Size": Compound({"x": Int(sx), "y": Int(sy), "z": Int(sz)}),
        "BlockStatePalette": palette,
        "BlockStates": LongArray([Long(val)]),
        "TileEntities": List[Compound]([]),
        "Entities": List[Compound]([]),
    })
    root = Compound({
        "Version": Int(6),
        "MinecraftDataVersion": Int(3700),
        "Metadata": Compound({
            "Name": String("printer-selftest"),
            "Author": String("VMTools"),
            "Description": String(f"{sx}x{sy}x{sz} {block}"),
            "TotalVolume": Int(volume),
            "TotalBlocks": Int(volume),
        }),
        "Regions": Compound({"Region1": region}),
    })
    File(root).save(path, gzipped=True)
    return volume


def validate_projection(path: str) -> dict:
    """用项目自带解析器解析投影，返回 {blocks,total_size,...}。"""
    import asyncio
    from vmtools_next.adapters.litematica import LitematicaParser

    async def _go():
        parsed = await LitematicaParser.parse_file(path)
        blocks = sum(len(v) for v in parsed.layers.values())
        xs = [b[0] for v in parsed.layers.values() for b in v]
        ys = [b[1] for v in parsed.layers.values() for b in v]
        zs = [b[2] for v in parsed.layers.values() for b in v]
        return {
            "blocks": blocks,
            "size": ((max(xs) - min(xs) + 1) if xs else 0,
                     (max(ys) - min(ys) + 1) if ys else 0,
                     (max(zs) - min(zs) + 1) if zs else 0),
            "name": parsed.name,
        }

    return asyncio.run(_go())


# ───────────────────────── HTTP ─────────────────────────
def http_json(method: str, url: str, token: str | None, body: dict | None = None,
              timeout: float = 30.0) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "ignore")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "ignore")
        try:
            return e.code, json.loads(raw) if raw else {}
        except Exception:
            return e.code, {"raw": raw}


# ───────────────────────── 端到端 run ─────────────────────────
def do_run(args) -> int:
    base = args.base_url.rstrip("/")
    token = args.token
    origin = {"x": args.origin[0], "y": args.origin[1], "z": args.origin[2]}

    litematic_path = args.litematic
    expected = None
    if not litematic_path:
        if not args.generate_auto:
            print("❌ 需要 --litematic <path> 或 --generate-auto", file=sys.stderr)
            return 2
        fd, litematic_path = tempfile.mkstemp(suffix=".litematic", prefix="printer-selftest-")
        os.close(fd)
        vol = generate_projection(litematic_path, args.sx, args.sy, args.sz, args.block)
        print(f"已生成测试投影：{litematic_path}（{vol} 块）")
        expected = vol
    if expected is None:
        info = validate_projection(litematic_path)
        expected = info["blocks"]
        print(f"投影校验：{info['blocks']} 块，尺寸 {info['size']}，名称 {info['name']!r}")

    # 1) 起
    payload = {
        "litematic_path": litematic_path,
        "origin": origin,
        "engine_config": {
            "range": args.range,
            "blocksPerTick": args.blocks_per_tick,
            "verify": True,
            "autoAdvance": False,
        },
    }
    bot_ids = [b.strip() for b in (args.bot_ids or "").split(",") if b.strip()]
    if bot_ids:
        payload["bot_ids"] = bot_ids
        status_bot = bot_ids[0]
    else:
        payload["bot_id"] = args.bot_id
        status_bot = args.bot_id

    print(f"→ 启动打印：bot={status_bot} origin={origin} 期望 {expected} 块 …")
    code, resp = http_json("POST", f"{base}/api/printer/start", token, payload, timeout=120)
    print(f"  start → HTTP {code}: {json.dumps(resp, ensure_ascii=False)[:400]}")
    if code != 200 or not resp.get("success"):
        print("❌ 启动失败", file=sys.stderr)
        return 1

    # 2) 轮询
    t0 = time.time()
    last = None
    while time.time() - t0 < args.timeout:
        code, st = http_json("GET", f"{base}/api/printer/status?bot_id={urllib.parse.quote(status_bot)}", token)
        status = (st or {}).get("status") or {}
        if status:
            last = status
            print(f"  [{int(time.time()-t0):3d}s] state={status.get('state')} done={status.get('done')}/{status.get('total')} "
                  f"remaining={status.get('remaining')} failed={status.get('failed')}")
            if status.get("state") == "completed" or status.get("remaining") == 0:
                break
        time.sleep(args.poll)
    else:
        print("⚠️ 轮询超时", file=sys.stderr)

    if not last:
        print("❌ 未拿到状态", file=sys.stderr)
        return 1

    done = int(last.get("done") or 0)
    remaining = int(last.get("remaining") or -1)
    failed = int(last.get("failed") or 0)
    ok = (last.get("state") == "completed" or remaining == 0) and done >= expected
    print("\n==== 结果 ====")
    print(f"done={done} 期望>={expected} remaining={remaining} failed={failed} state={last.get('state')}")
    if ok:
        print("✅ 自动验证通过。请在游戏内目视复核：")
        print(f"   1) 去 origin {origin} 附近，确认 {expected} 块 stone 墙已出现；")
        print("   2) 观察目标区无残缺/错位；")
        print("   3) MF 终端无 kicked/socketClosed；")
        print("   4) 若用多 bot，确认各分区都已建好。")
        return 0
    else:
        print("❌ 自动验证未通过：检查缺料/无参考/权限/反作弊/位置是否对准。")
        return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="mf 打印机一键验证脚本")
    sub = ap.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("gen", help="生成极小测试投影")
    g.add_argument("--out", required=True)
    g.add_argument("--sx", type=int, default=5)
    g.add_argument("--sy", type=int, default=3)
    g.add_argument("--sz", type=int, default=1)
    g.add_argument("--block", default="minecraft:stone")

    v = sub.add_parser("validate", help="离线校验投影")
    v.add_argument("--file", required=True)

    r = sub.add_parser("run", help="走 REST 端到端验证")
    r.add_argument("--base-url", required=True)
    r.add_argument("--token", default="")
    r.add_argument("--bot-id", default="")
    r.add_argument("--bot-ids", default="", help="多 bot 并行，逗号分隔")
    r.add_argument("--litematic", default="")
    r.add_argument("--generate-auto", action="store_true", help="自动生成 5x3 墙并打印")
    r.add_argument("--origin", type=int, nargs=3, required=True, metavar=("X", "Y", "Z"))
    r.add_argument("--range", type=int, default=4)
    r.add_argument("--blocks-per-tick", type=int, default=8)
    r.add_argument("--use-coordinator", action="store_true")
    r.add_argument("--timeout", type=int, default=120)
    r.add_argument("--poll", type=float, default=1.0)
    r.add_argument("--sx", type=int, default=5)
    r.add_argument("--sy", type=int, default=3)
    r.add_argument("--sz", type=int, default=1)
    r.add_argument("--block", default="minecraft:stone")

    args = ap.parse_args()

    if args.cmd == "gen":
        n = generate_projection(args.out, args.sx, args.sy, args.sz, args.block)
        print(f"已生成 {args.out}（{n} 块）")
        return 0
    if args.cmd == "validate":
        info = validate_projection(args.file)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "run":
        # use_coordinator 通过 engine_config.autoAdvance 间接体现（协调器在插件配置里开）
        if args.use_coordinator:
            print("提示：协调器开关在插件配置 use_coordinator；本脚本 engine_config 固定 autoAdvance=false。")
        return do_run(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
