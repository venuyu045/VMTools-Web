"""test_printer_verify_script.py — 验证 verify_printer.py 的投影生成/校验可自洽通过。

不连服务器：生成一个极小的 .litematic，再用项目自带解析器读回，断言块数/尺寸一致。
"""
from __future__ import annotations

import importlib.util
import os
import tempfile

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts", "printer", "verify_printer.py")


def _load_mod():
    spec = importlib.util.spec_from_file_location("verify_printer_mod", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_generate_and_validate_roundtrip():
    mod = _load_mod()
    fd, path = tempfile.mkstemp(suffix=".litematic")
    os.close(fd)
    try:
        n = mod.generate_projection(path, sx=5, sy=3, sz=1, block="minecraft:stone")
        assert n == 15
        info = mod.validate_projection(path)
        assert info["blocks"] == 15, info
        assert info["size"] == (5, 3, 1), info
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def test_generate_different_block_and_size():
    mod = _load_mod()
    fd, path = tempfile.mkstemp(suffix=".litematic")
    os.close(fd)
    try:
        n = mod.generate_projection(path, sx=4, sy=2, sz=1, block="minecraft:oak_planks")
        assert n == 8
        info = mod.validate_projection(path)
        assert info["blocks"] == 8
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
