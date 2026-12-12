#!/usr/bin/env python
"""strip_prod_verify.py — 走「真实地图画建造主链路」的真机验证驱动（Python 侧）。

配合 strip_prod_harness.js：Node 侧准备世界/物料并暴露真实 bot + 真实 printer 引擎 WS；
本脚本用生产 MineflayerBridgeClient + MapArtSweeperCoordinator（path_mode=strip_sweep）
逐区下发 strip 作业并驱动，最后经 WS 调 bench_verify 做【独立 blockAt 复核】服务器真实方块。

用法：
  python scripts/bench/strip_prod_verify.py <infoFile> [label]
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from types import SimpleNamespace

from vmtools_next.adapters.mineflayer.mineflayer_client import MineflayerBridgeClient
from vmtools_next.core.map_art_printer_bridge import (
    MapArtSweeperCoordinator, default_engine_config,
)


async def main() -> int:
    info_file = sys.argv[1]
    label = sys.argv[2] if len(sys.argv) > 2 else "strip_prod"
    with open(info_file) as f:
        info = json.load(f)
    port = int(info["port"])
    with open(info["targetsFile"]) as f:
        targets = json.load(f)
    total = len(targets)
    print(f"[verify] {label}: port={port} total={total} size={info.get('size')} colors={info.get('colors')}")

    client = MineflayerBridgeClient(host="127.0.0.1", port=port)
    ok = await client.connect(timeout=15.0)
    if not ok or not client.is_connected:
        print("[verify] 连接 Node harness 失败")
        return 2

    task = SimpleNamespace(task_id=label, total_blocks=total)
    engine_config = default_engine_config()
    engine_config["stripSweep"] = True

    coord = MapArtSweeperCoordinator(
        task_id=label, task=task, targets=targets,
        bot_id="harness", bot_name="HarnessBot", client=client,
        plugin=None, persist=False, settings=None,
        auto_advance=False, poll_ms=300, move_interval_ms=1200,
        region_mode=True, path_mode="strip_sweep",
        strip_engine_config=engine_config,
    )
    # 允许环境变量覆盖小区尺寸（默认 16）
    try:
        coord._strip_region_size = int(os.environ.get("VMT_MAPART_STRIP_REGION_SIZE", "16"))
    except Exception:
        pass

    t0 = time.monotonic()
    await coord.start({})
    timed_out = False
    try:
        await asyncio.wait_for(coord._run_task, timeout=float(os.environ.get("VMT_STRIP_PROD_TIMEOUT", "1200")))
    except asyncio.TimeoutError:
        timed_out = True
        print("[verify] 超时，尝试停止")
        try:
            await coord.stop()
        except Exception:
            pass

    elapsed = time.monotonic() - t0

    # 独立复核（Node 侧 bot.blockAt 读服务器真实方块）
    try:
        ver = await client._send_request("bench_verify", {}, timeout=120.0)
    except Exception as exc:
        ver = {"success": False, "error": str(exc)}
    try:
        stats = await client._send_request("bench_stats", {}, timeout=30.0)
    except Exception:
        stats = {}

    matched = int(ver.get("matched", 0)) if isinstance(ver, dict) else 0
    vtotal = int(ver.get("total", total)) if isinstance(ver, dict) else total
    rate = (matched / elapsed) if elapsed > 0 else 0.0
    region_stats = list(getattr(coord, "_strip_region_stats", []) or [])
    out = {
        "label": label, "size": info.get("size"), "colors": info.get("colors"),
        "total": total, "verified_matched": matched, "verified_total": vtotal,
        "success_rate": round(matched / vtotal, 4) if vtotal else 0.0,
        "elapsed_s": round(elapsed, 1), "rate_per_s": round(rate, 3),
        "final_status": getattr(coord, "_final_status", None),
        "regions": len(getattr(coord, "_regions", []) or []),
        "region_stats": region_stats,
        "move_count": (stats or {}).get("moveCount"),
        "move_dist": (stats or {}).get("moveDist"),
        "timed_out": timed_out,
        "mismatches": (ver or {}).get("mismatches", [])[:12] if isinstance(ver, dict) else [],
    }
    print("VERIFY_RESULT " + json.dumps(out, ensure_ascii=False))

    try:
        await client._send_request("bench_shutdown", {}, timeout=5.0)
    except Exception:
        pass
    try:
        await client.disconnect()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
