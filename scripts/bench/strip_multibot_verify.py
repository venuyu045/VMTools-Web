#!/usr/bin/env python
"""strip_multibot_verify.py — 多 bot strip 协同真机验证驱动（生产链路：MapArtMultiStripCoordinator）。

读 strip_multibot_harness.js 写出的 info（K 个 WS 端口 + 目标），连接 K 个生产 MineflayerBridgeClient，
构造多 bot 协调器把 32×32 切 16×16 小区分配给 K 个 bot 并行 strip，最后经 WS bench_verify 独立复核。

用法：python scripts/bench/strip_multibot_verify.py <infoFile> <label>
"""
from __future__ import annotations
import asyncio, json, os, sys, time
from types import SimpleNamespace

from vmtools_next.adapters.mineflayer.mineflayer_client import MineflayerBridgeClient
from vmtools_next.core.map_art_printer_bridge import (
    MapArtMultiStripCoordinator, default_engine_config,
)


def build_strip_cfg():
    cfg = default_engine_config()
    cfg.update({
        "stripSweep": True, "autoAdvance": False,
        "bandRadius": int(os.environ.get("VMT_MAPART_STRIP_BAND_RADIUS", "3")),
        "bandStep": (int(os.environ.get("VMT_MAPART_STRIP_BAND_STEP", "6")) or None),
        "stripBandAxis": os.environ.get("VMT_MAPART_STRIP_BAND_AXIS", "auto"),
        "stripAdvance": int(os.environ.get("VMT_MAPART_STRIP_ADVANCE", "2")),
        "stripStandOffset": int(os.environ.get("VMT_MAPART_STRIP_STAND_OFFSET", "1")),
        "stripMoveMaxOffset": int(os.environ.get("VMT_MAPART_STRIP_MOVE_MAX_OFFSET", "0")),
        "stripMoveTimeoutMs": int(os.environ.get("VMT_MAPART_STRIP_MOVE_TIMEOUT_MS", "10000")),
    })
    return cfg


async def main():
    # 支持传单个 info（内含多端口）或逗号分隔的多个单端口 info（每个 = 一个独立 node 进程的 bot）
    info_arg = sys.argv[1]
    label = sys.argv[2] if len(sys.argv) > 2 else "mb"
    info_files = [p for p in info_arg.split(",") if p.strip()]
    infos = []
    for p in info_files:
        with open(p) as f:
            infos.append(json.load(f))
    info = infos[0]
    ports = []
    for it in infos:
        if it.get("ports"):
            ports.extend(it.get("ports") or [])
        elif it.get("port") is not None:
            ports.append(it.get("port"))
    K = len(ports)
    with open(info["targetsFile"]) as f:
        targets = json.load(f)
    total = len(targets)
    region_size = int(os.environ.get("VMT_MAPART_STRIP_REGION_SIZE", "16"))
    print(f"[mbverify] {label}: K={K} total={total} size={info.get('size')} colors={info.get('colors')} region={region_size} ports={ports}")

    clients = []
    for i, port in enumerate(ports):
        c = MineflayerBridgeClient(host="127.0.0.1", port=int(port))
        ok = await c.connect(timeout=15.0)
        if not ok or not c.is_connected:
            print(f"[mbverify] 连接 bot{i} 失败 port={port}")
            return 2
        clients.append(c)

    workers = [{"bot_id": f"mb{i}", "bot_name": f"mb{i}", "client": clients[i]} for i in range(K)]
    task = SimpleNamespace(task_id=label, total_blocks=total)
    coord = MapArtMultiStripCoordinator(
        task_id=label, task=task, targets=targets, workers=workers,
        region_size=region_size, strip_engine_config=build_strip_cfg(),
        poll_ms=300, persist=False, settings=None, stall_timeout_s=120.0,
    )
    t0 = time.monotonic()
    await coord.start({})
    timed_out = False
    try:
        await asyncio.wait_for(coord._run_task, timeout=float(os.environ.get("VMT_MB_TIMEOUT", "1500")))
    except asyncio.TimeoutError:
        timed_out = True
        try:
            await coord.stop()
        except Exception:
            pass
    elapsed = time.monotonic() - t0

    # 独立复核（任一 bot 读共享服务器世界）
    ver = {}
    try:
        ver = await clients[0]._send_request("bench_verify", {}, timeout=120.0)
    except Exception as exc:
        ver = {"success": False, "error": str(exc)}
    matched = int(ver.get("matched", 0)) if isinstance(ver, dict) else 0
    vtot = int(ver.get("total", total)) if isinstance(ver, dict) else total
    agg = (matched / elapsed) if elapsed > 0 else 0.0

    # per-bot 贡献
    per_bot = {}
    for idx, blocks in coord._region_blocks.items():
        live = coord._region_live.get(idx, {})
        bot = live.get("bot", "?")
        done = blocks if idx in coord._region_final else int(live.get("done") or 0)
        per_bot[bot] = per_bot.get(bot, 0) + done
    per_bot_rate = {b: round((d / elapsed) if elapsed > 0 else 0.0, 3) for b, d in per_bot.items()}

    out = {
        "label": label, "K": K, "size": info.get("size"), "colors": info.get("colors"),
        "total": total, "verified": matched, "verified_total": vtot,
        "success_rate": round(matched / vtot, 4) if vtot else 0.0,
        "elapsed_s": round(elapsed, 1), "agg_blocks_per_s": round(agg, 3),
        "per_bot_blocks_per_s": per_bot_rate,
        "per_bot_placed": per_bot,
        "regions": len(coord._regions), "region_final": len(coord._region_final),
        "final_status": getattr(coord, "_final_status", None), "timed_out": timed_out,
        "mismatches": (ver or {}).get("mismatches", [])[:12] if isinstance(ver, dict) else [],
    }
    print("MB_VERIFY_RESULT " + json.dumps(out, ensure_ascii=False))
    for c in clients:
        try:
            await c._send_request("bench_shutdown", {}, timeout=5.0)
        except Exception:
            pass
    for c in clients:
        try:
            await c.disconnect()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
