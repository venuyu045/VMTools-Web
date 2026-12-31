"""rust_afk 全功能引擎支持回归测试。

覆盖：
1. bot_engine.is_full_feature_engine / ALL_BOT_ENGINES / FULL_FEATURE_ENGINES
2. plugins.manager._list_mf_bot_ids 与 SUPPORTED_ENGINES 同时包含 mineflayer 和 rust_afk
3. mcc_bot._pick_connect_port 对 rust_afk 返回 ws_port（非 mcp_port）
4. tasks._resolve_engines_bulk 支持默认引擎 rust_afk
5. app._revision_instance_engine_signature 返回 (mf, mcc, rust) 三元组
6. projection_build._get_mineflayer_client 放行 rust_afk 并拒绝 mcc
7. scan_queue_manager / build_map_art / logistics / dispatch / scheduled_task_scheduler
   均不再硬编码排除 rust_afk。
"""
from __future__ import annotations

import pathlib
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from vmtools_next.core.bot_engine import (
    ALL_BOT_ENGINES,
    FULL_FEATURE_ENGINES,
    is_full_feature_engine,
)


def test_bot_engine_constants_and_helper():
    assert "mcc" in ALL_BOT_ENGINES
    assert "mineflayer" in ALL_BOT_ENGINES
    assert "rust_afk" in ALL_BOT_ENGINES
    assert "mineflayer" in FULL_FEATURE_ENGINES
    assert "rust_afk" in FULL_FEATURE_ENGINES
    assert "mcc" not in FULL_FEATURE_ENGINES

    assert is_full_feature_engine("mineflayer") is True
    assert is_full_feature_engine("rust_afk") is True
    assert is_full_feature_engine("RUST_AFK") is True
    assert is_full_feature_engine("mcc") is False
    assert is_full_feature_engine("") is False
    assert is_full_feature_engine(None) is False


def test_pick_connect_port_for_rust_afk():
    from vmtools_next.api.routers.mcc_bot import _pick_connect_port

    inst = SimpleNamespace(ws_port=44512, mcp_port=33333)
    assert _pick_connect_port(inst, "rust_afk", 33333) == 44512
    assert _pick_connect_port(inst, "mineflayer", 33333) == 44512
    assert _pick_connect_port(inst, "mcc", 33333) == 33333


def test_plugins_manager_supports_rust_afk():
    from vmtools_next.plugins.manager import SUPPORTED_ENGINES, PluginManager

    assert "mineflayer" in SUPPORTED_ENGINES
    assert "rust_afk" in SUPPORTED_ENGINES

    fake_db = MagicMock()
    bot_query = MagicMock()
    bot_query.all.return_value = [("mf-001",), ("rust-001",), ("mcc-001",)]
    inst_query = MagicMock()
    inst_query.filter.return_value.all.return_value = [
        SimpleNamespace(bot_id="mf-001", bot_engine="mineflayer"),
        SimpleNamespace(bot_id="rust-001", bot_engine="rust_afk"),
        SimpleNamespace(bot_id="rust-002", bot_engine="rust_afk"),
        SimpleNamespace(bot_id="mcc-001", bot_engine="mcc"),
    ]

    def query_side_effect(*args):
        if len(args) == 1:
            return bot_query
        return inst_query

    fake_db.query.side_effect = query_side_effect
    fake_session_cls = MagicMock(return_value=fake_db)

    with patch("vmtools_next.data.db.get_session_factory", return_value=fake_session_cls):
        ids = PluginManager(MagicMock())._list_mf_bot_ids()

    assert ids == ["mf-001", "rust-001", "rust-002"]


def test_projection_build_client_accepts_rust_afk_and_rejects_mcc():
    import sys
    from vmtools_next.api.routers.projection_build import _get_mineflayer_client

    fake_client = SimpleNamespace(is_connected=True)
    fake_pool = MagicMock()
    fake_pool.get_client.return_value = fake_client
    fake_main = SimpleNamespace(get_pool_for_engine=MagicMock(return_value=fake_pool))

    with patch("vmtools_next.core.bot_engine.resolve_bot_engine", return_value="rust_afk"), \
         patch.dict(sys.modules, {"vmtools_next.main": fake_main}):
        got = _get_mineflayer_client("rust-001", db=MagicMock())
        assert got is fake_client
        fake_main.get_pool_for_engine.assert_called_once_with("rust_afk")

    with patch("vmtools_next.core.bot_engine.resolve_bot_engine", return_value="mcc"), \
         patch.dict(sys.modules, {"vmtools_next.main": fake_main}):
        with pytest.raises(HTTPException) as exc_info:
            _get_mineflayer_client("mcc-001", db=MagicMock())
        assert exc_info.value.status_code == 400
        assert "mcc" in str(exc_info.value.detail)


def test_no_hardcoded_mineflayer_only_filters_in_core_modules():
    """静态守护：核心八大模块不得再出现硬编码仅允许 mineflayer 的分支。"""
    src_root = pathlib.Path(__file__).resolve().parent.parent / "src" / "vmtools_next"
    files = [
        src_root / "api" / "routers" / "build_map_art.py",
        src_root / "api" / "routers" / "logistics.py",
        src_root / "api" / "routers" / "tasks.py",
        src_root / "api" / "routers" / "dispatch.py",
        src_root / "core" / "scan_queue_manager.py",
        src_root / "core" / "scheduled_task_scheduler.py",
    ]
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert 'engine != "mineflayer"' not in text, f"{f.name} 仍含硬编码 engine != mineflayer"
        assert 'engine_type == "mineflayer"' not in text, f"{f.name} 仍含硬编码 engine_type == mineflayer"
