"""B2 回归单测（**fallback 发现路径**）：scan_loaded_containers 在一致 registry 下正确发现容器。

⚠️ 命名澄清（QA 建议）：B2 的**主修复**是 `scan_nearby_blocks` 的 box 分支（改 `bot.blockAt`
逐坐标、绕开 getColumn/palette 预过滤），其真实覆盖在
`test_b2b_blocks_box_shard.py` 与 `test_b2c_discover_multizone.py`。本文件仅锁定
`scan_loaded_containers`（zone 为空时的兜底发现路径）的发现逻辑契约，防回归。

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
JS = os.path.join(BOTS_DIR, "test_blocks_discovery.js")


def test_discovery_finds_container_with_consistent_registry():
    if shutil.which("node") is None:
        pytest.skip("node not available")
    if not os.path.isfile(JS):
        pytest.skip("discovery harness missing")
    out = subprocess.check_output(["node", JS], cwd=BOTS_DIR, timeout=90).decode("utf-8", "replace")
    lines = [ln for ln in out.strip().splitlines() if ln.strip()]
    data = json.loads(lines[-1])
    assert "error" not in data, data
    assert data["count"] == 1, data
    assert data["blocks"] == [{"x": 5, "y": 2, "z": 7}], data
    # 命中 section 说明 palette→名称解析正确（26.3 一致 registry）
    assert data["hitSections"] >= 1, data
