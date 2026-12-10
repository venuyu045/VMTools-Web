"""test_printer_plugin_config.py — printer 插件 apply_config 配置规范化单测。

只测同步的 apply_config：数值字段安全转换 + clamp、布尔字符串稳健解析、
字符串字段归一化。不需要 async。
"""
from __future__ import annotations

import pytest

from vmtools_next.plugins.builtin.printer import DEFAULT_CONFIG, Plugin


def _apply(config) -> dict:
    """实例化插件 → apply_config → 返回规范化后的 _config。"""
    plugin = Plugin()
    plugin.apply_config(config)
    return plugin._config


# ── 1) 正常值原样保留 ──
def test_normal_values_preserved():
    cfg = _apply({"range": 5, "blocksPerTick": 16, "chunk_size": 5000})
    assert cfg["range"] == 5
    assert cfg["blocksPerTick"] == 16
    assert cfg["chunk_size"] == 5000


# ── 2) 越界 clamp 到 schema 边界 ──
@pytest.mark.parametrize(
    "field, value, expected",
    [
        ("range", 99, 6),
        ("range", 0, 1),
        ("blocksPerTick", 999, 64),
        ("blocksPerTick", 0, 1),
        ("chunk_size", 1, 1000),
        ("chunk_size", 99999999, 100000),
    ],
)
def test_out_of_range_clamped(field, value, expected):
    cfg = _apply({field: value})
    assert cfg[field] == expected


# ── 3) 非法类型回退默认值且不抛异常 ──
def test_invalid_types_fallback_to_defaults():
    cfg = _apply({"range": "abc", "blocksPerTick": None, "chunk_size": "x"})
    assert cfg["range"] == DEFAULT_CONFIG["range"] == 4
    assert cfg["blocksPerTick"] == DEFAULT_CONFIG["blocksPerTick"] == 8
    assert cfg["chunk_size"] == DEFAULT_CONFIG["chunk_size"] == 20000


# ── 4) 布尔字符串稳健解析 ──
def test_boolean_strings_parsed():
    cfg = _apply(
        {
            "verify": "false",
            "autoAdvance": "true",
            "allow_replace": "0",
            "use_coordinator": "yes",
            "start_on_bot_ready": "off",
        }
    )
    assert cfg["verify"] is False
    assert cfg["autoAdvance"] is True
    assert cfg["allow_replace"] is False
    assert cfg["use_coordinator"] is True
    assert cfg["start_on_bot_ready"] is False


# ── 5) 空/None 配置不抛异常且得到默认配置 ──
@pytest.mark.parametrize("config", [{}, None])
def test_empty_or_none_config_uses_defaults(config):
    cfg = _apply(config)
    assert cfg["range"] == 4
    assert cfg["blocksPerTick"] == 8
    assert cfg["chunk_size"] == 20000
    assert cfg["verify"] is True
    assert cfg["autoAdvance"] is False
    assert cfg["start_on_bot_ready"] is False
    assert cfg["use_coordinator"] is False
    assert cfg["allow_replace"] is False
    assert cfg["bot_id"] == ""
    assert cfg["litematic_path"] == ""


# ── 6) 字符串字段归一化 ──
def test_string_fields_coerced():
    cfg = _apply({"bot_id": None, "litematic_path": 123})
    assert cfg["bot_id"] == ""
    assert cfg["litematic_path"] == "123"


# ── 7) 版本号 ──
def test_version_bumped():
    assert Plugin.version == "1.1.0"


# ── 8) origin 脏数据健壮性（非数字/非 dict 不抛异常）──
def test_origin_dirty_data_not_crash():
    """origin 里混入非数字字符串或整体不是 dict 时，安全回退为 0 且不抛异常。"""
    cfg = _apply({"origin": {"x": "abc", "y": None, "z": "12"}})
    assert cfg["origin"] == {"x": 0, "y": 0, "z": 12}

    cfg2 = _apply({"origin": "not-a-dict"})
    assert cfg2["origin"] == {"x": 0, "y": 0, "z": 0}

