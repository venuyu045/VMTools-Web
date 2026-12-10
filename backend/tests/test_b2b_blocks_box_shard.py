"""B2 补充单测：scan_nearby_blocks 的 box 扫描「section 分片 + 单元格上限」保护。

对应 Lead 补充项 1（大 zone 保护）。用 node 假 bot 驱动 mineflayer-bots/handlers/blocks.js。
若本机无 node 则跳过。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
BOTS_DIR = os.path.normpath(os.path.join(HERE, os.pardir, os.pardir, "mineflayer-bots"))
JS = os.path.join(BOTS_DIR, "test_blocks_box_shard.js")


def _run_cases():
    if shutil.which("node") is None:
        pytest.skip("node not available")
    if not os.path.isfile(JS):
        pytest.skip("shard harness missing")
    out = subprocess.check_output(["node", JS], cwd=BOTS_DIR, timeout=120).decode("utf-8", "replace")
    lines = [ln for ln in out.strip().splitlines() if ln.strip()]
    data = json.loads(lines[-1])
    if isinstance(data, dict) and "error" in data:
        pytest.fail(f"node harness error: {data}")
    return {c["case"]: c for c in data}


def test_small_zone_full_scan():
    c = _run_cases()["A_small"]
    assert c["total_cells"] == 98
    assert c["scanned_cells"] == 98
    assert c["blockAt_calls"] == 98
    assert c["sharded"] is False
    assert c["truncated"] is False
    assert [3, 1, 3] in c["blocks"]


def test_big_zone_capped_is_sharded_and_truncated():
    c = _run_cases()["B_big_capped"]
    assert c["total_cells"] == 65536
    assert c["sharded"] is True               # 大 zone → 按 section 分片处理
    assert c["truncated"] is True             # 超 max_cells → 截断
    assert c["max_cells"] == 5000
    # 至少处理一个 16³ 分片(4096)，且不超过上限一个分片余量
    assert 4096 <= c["scanned_cells"] <= 5000 + 4096
    assert c["scanned_cells"] < c["total_cells"]
    assert c["warning"] and "上限" in c["warning"]
    assert c["shards"] >= 1
    # 截断后 blockAt 调用数受控（不应接近 65536）
    assert c["blockAt_calls"] == c["scanned_cells"]


def test_big_zone_default_cap_not_truncated():
    c = _run_cases()["C_big_default"]
    assert c["sharded"] is True
    assert c["truncated"] is False            # 默认上限 1e6 > 65536，全量
    assert c["scanned_cells"] == 65536
    assert c["blockAt_calls"] == 65536
    assert [1, 1, 1] in c["blocks"]
