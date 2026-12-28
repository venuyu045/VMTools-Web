"""test_printer_ws_e2e.py — 打印机「跨语言」端到端集成测试。

拉起 Node 假 bot（printer_ws_test_server.js：真实 createPrinterHandlers + 假世界/假放置），
用生产同款 MineflayerBridgeClient 通过真实 WebSocket 桥：
  printer_load_job → printer_start → 轮询 printer_status 直到 completed，
并断言目标方块被真正“放置”（服务端世界被改造）。

这是最接近“在服务器实现打印”的离线验证：跨了 Python↔Node 的真实 WS 边界。
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from vmtools_next.adapters.mineflayer.mineflayer_client import MineflayerBridgeClient

VMT_ROOT = Path(__file__).resolve().parents[2]           # vmtools-next/
NODE_SCRIPT = VMT_ROOT / "mineflayer-bots" / "printer" / "printer_ws_test_server.js"


def _node_available() -> bool:
    return shutil.which("node") is not None and NODE_SCRIPT.is_file() and (VMT_ROOT / "mineflayer-bots" / "node_modules" / "ws").is_dir()


@pytest.mark.asyncio
async def test_printer_end_to_end_over_websocket():
    if not _node_available():
        pytest.skip("node 或 mineflayer-bots/node_modules/ws 不可用，跳过 E2E")

    proc = subprocess.Popen(
        ["node", str(NODE_SCRIPT)],
        cwd=str(NODE_SCRIPT.parent),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    client = None
    try:
        # 读取端口行（Node listening 后立即打印）
        line = proc.stdout.readline().decode("utf-8", "ignore").strip()
        assert line, f"未读到端口行（node stderr: {proc.stderr.read()[:500] if proc.stderr else b''}）"
        port = int(json.loads(line)["port"])

        client = MineflayerBridgeClient(host="127.0.0.1", port=port)
        ok = await client.connect(timeout=10.0)
        assert ok and client.is_connected, "连接 Node 假 bot 失败"

        # 构造一面小墙：x 0..2 × y 64..65 × z=0（6 块），全部在一点范围内
        targets = []
        for x in range(0, 3):
            for y in range(64, 66):
                targets.append({"x": x, "y": y, "z": 0, "block": "minecraft:stone"})
        total = len(targets)

        r = await client.printer_load_job(
            targets=targets, name="e2e-wall", begin=True, commit=True,
            config={"range": 6, "blocksPerTick": 16, "verify": True, "verifyDelayMs": 20,
                    # 2026-12-28：referenceAware（2026-12-20 加）默认 true：假世界四周全 air、
                    # 邻居全是待放目标 → 全部等「参考就绪」永不开始（假世界没有地面）。
                    # 旧测试夹具没有这个世界前提 → 显式关掉。
                    "referenceAware": False},
        )
        assert r and r.get("success"), f"load_job 失败: {r}"
        assert r["status"]["total"] == total

        s = await client.printer_start()
        assert s and s.get("success"), f"start 失败: {s}"

        # 轮询状态直到完成
        status = None
        for _ in range(200):  # 最多 ~10s
            st = await client.printer_status()
            status = st.get("status") or {}
            if status.get("state") == "completed" or status.get("remaining") == 0:
                break
            await asyncio.sleep(0.05)

        assert status is not None, "无状态返回"
        assert status.get("done") == total, f"应放置 {total} 块，实际 {status}"
        assert status.get("remaining") == 0, f"应无剩余，实际 {status}"

        # 用一次 get_world_block_at 复核其中一块确实被放置
        wb = await client.get_world_block_at(1, 64, 0)
        assert wb and wb.get("success"), f"读方块失败: {wb}"
        # 假世界把放置后的方块名设为 stone
        assert (wb.get("name") or "").replace("minecraft:", "") == "stone", f"方块未被放置: {wb}"
    finally:
        try:
            if client is not None:
                await client.disconnect()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
