"""独立挂机配置文件（afk.yaml）与运行参数解析单元测试。"""
from __future__ import annotations

import pathlib

from vmtools_next.core.afk_config import (
    get_afk_plugin_defaults,
    load_afk_config,
    resolve_bot_runtime_config,
)


def test_default_profile_is_normal_and_safe(tmp_path: pathlib.Path, monkeypatch):
    cfg_file = tmp_path / "afk.yaml"
    cfg_file.write_text("enabled: true\ndefault_profile: normal\n", encoding="utf-8")
    monkeypatch.setenv("VMT_AFK_CONFIG_PATH", str(cfg_file))

    args = resolve_bot_runtime_config(instance_id="inst-1", slug="mf-001", bot_id="mf-001")
    assert args.profile_name == "normal"
    assert args.node_flags == []
    assert "--profile" in args.bot_args
    assert "normal" in args.bot_args
    assert "--utf8-compat" in args.bot_args
    assert "--disabled-handlers" not in args.bot_args


def test_bot_override_selects_afk_and_ultra_afk(tmp_path: pathlib.Path, monkeypatch):
    cfg_file = tmp_path / "afk.yaml"
    cfg_file.write_text(
        """
enabled: true
default_profile: normal
bot_overrides:
  mf-afk-1:
    profile: afk
  mf-afk-2:
    profile: ultra_afk
    max_old_space_size_mb: 40
    view_distance: 2
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("VMT_AFK_CONFIG_PATH", str(cfg_file))

    r1 = resolve_bot_runtime_config(slug="mf-afk-1")
    assert r1.profile_name == "afk"
    assert "--max-old-space-size=64" in r1.node_flags
    assert "--max-semi-space-size=4" in r1.node_flags
    assert "--optimize-for-size" in r1.node_flags
    assert "--expose-gc" in r1.node_flags
    assert "--view-distance" in r1.bot_args
    assert "--disable-unused-plugins" in r1.bot_args
    assert "--disable-pathfinder" in r1.bot_args
    assert "--disabled-handlers" in r1.bot_args
    assert r1.status_interval_ms == 10000

    r2 = resolve_bot_runtime_config(bot_id="mf-afk-2")
    assert r2.profile_name == "ultra_afk"
    assert "--max-old-space-size=40" in r2.node_flags
    assert r2.status_interval_ms == 15000


def test_missing_or_corrupted_file_falls_back_safely(tmp_path: pathlib.Path, monkeypatch):
    missing = tmp_path / "does_not_exist.yaml"
    monkeypatch.setenv("VMT_AFK_CONFIG_PATH", str(missing))
    cfg = load_afk_config(force_reload=True)
    assert cfg.enabled is True
    assert "afk" in cfg.profiles
    assert "ultra_afk" in cfg.profiles

    broken = tmp_path / "broken.yaml"
    broken.write_text(":::invalid: [yaml", encoding="utf-8")
    monkeypatch.setenv("VMT_AFK_CONFIG_PATH", str(broken))
    cfg2 = load_afk_config(force_reload=True)
    assert cfg2.enabled is True
    assert cfg2.default_profile == "normal"


def test_afk_plugin_defaults_and_override_priority(tmp_path: pathlib.Path, monkeypatch):
    cfg_file = tmp_path / "afk.yaml"
    cfg_file.write_text(
        """
enabled: true
auto_afk_plugins:
  auto_afk:
    apply_on_spawn: true
    delay_ms: 9000
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("VMT_AFK_CONFIG_PATH", str(cfg_file))

    defaults = get_afk_plugin_defaults("auto_afk")
    assert defaults["delay_ms"] == 9000

    from vmtools_next.plugins.builtin.auto_afk import Plugin as AutoAfkPlugin
    plugin = AutoAfkPlugin()
    # 未显式传 delay_ms 时继承 afk.yaml
    plugin.apply_config({})
    assert plugin._delay_ms == 9000
    # 数据库显式配置优先级高于 afk.yaml
    plugin.apply_config({"delay_ms": 3000})
    assert plugin._delay_ms == 3000


def test_repo_afk_yaml_is_valid():
    repo_yaml = pathlib.Path(__file__).resolve().parent.parent / "config" / "afk.yaml"
    assert repo_yaml.is_file()
    import os
    old = os.environ.pop("VMT_AFK_CONFIG_PATH", None)
    try:
        cfg = load_afk_config(force_reload=True)
        assert cfg.enabled is True
        assert set(["normal", "afk", "ultra_afk"]).issubset(cfg.profiles.keys())
    finally:
        if old is not None:
            os.environ["VMT_AFK_CONFIG_PATH"] = old


def test_set_bot_runtime_profile_persists_atomically_and_overrides_slug(tmp_path: pathlib.Path, monkeypatch):
    from vmtools_next.core.afk_config import get_bot_runtime_profile_info, set_bot_runtime_profile

    cfg_file = tmp_path / "afk.yaml"
    cfg_file.write_text(
        """
enabled: true
default_profile: normal
bot_overrides:
  mf-001:
    profile: afk
    chunk_keep_radius: 2
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("VMT_AFK_CONFIG_PATH", str(cfg_file))

    updated = set_bot_runtime_profile(
        instance_id="inst-uuid-001",
        slug="mf-001",
        bot_id="mf-001",
        profile_name="ultra_afk",
    )
    assert updated["profile"] == "ultra_afk"
    assert updated["override_source"] == "inst-uuid-001"

    # 再次读取，instance_id 稳定键应优先于旧 slug 键
    info = get_bot_runtime_profile_info(instance_id="inst-uuid-001", slug="mf-001", bot_id="mf-001")
    assert info["profile"] == "ultra_afk"
    assert info["effective"]["max_old_space_size_mb"] == 48

    # 切换回普通模式
    back = set_bot_runtime_profile(instance_id="inst-uuid-001", slug="mf-001", profile_name="normal")
    assert back["profile"] == "normal"
    assert back["effective"]["disable_unused_plugins"] is False


def test_runtime_profile_api_does_not_modify_account_fields(tmp_path: pathlib.Path, monkeypatch):
    """确认 GET/PUT runtime-profile 不会触碰实例的登录账号/密码/服务器配置。"""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    import pytest
    monkeypatch.setenv("VMT_SERVER__SECRET_KEY", "test-secret-key-at-least-32-chars-long-for-pytest")
    from vmtools_next.config import get_config
    get_config.cache_clear()
    from vmtools_next.api.routers import mcc_instances as router_mod

    cfg_file = tmp_path / "afk.yaml"
    cfg_file.write_text("enabled: true\ndefault_profile: normal\n", encoding="utf-8")
    monkeypatch.setenv("VMT_AFK_CONFIG_PATH", str(cfg_file))

    fake_instance = SimpleNamespace(
        instance_id="inst-100",
        slug="mf-100",
        bot_id="mf-100",
        bot_engine="mineflayer",
        status="running",
        account_profile_id="acc-keep-me",
        mc_username="keep_user@example.com",
        mc_server_host="mc.example.com",
        mc_server_port=25565,
    )
    fake_mgr = SimpleNamespace(
        is_running=lambda _id: True,
        stop_instance=AsyncMock(return_value={"status": "stopped"}),
        start_instance=AsyncMock(return_value={"status": "started"}),
    )
    monkeypatch.setattr(router_mod.service, "get_instance", lambda db, user, iid: fake_instance)
    monkeypatch.setattr(router_mod, "_process_manager", lambda engine="mcc": fake_mgr)
    monkeypatch.setattr(router_mod.audit, "log", lambda *args, **kwargs: None)

    fake_db = MagicMock()
    fake_user = SimpleNamespace(id="u1", role="site_admin")

    res_get = router_mod.get_instance_runtime_profile("inst-100", db=fake_db, user=fake_user)
    assert res_get["supported"] is True
    assert res_get["profile"] == "normal"

    import asyncio
    res_put = asyncio.run(
        router_mod.update_instance_runtime_profile(
            "inst-100",
            {"profile": "ultra_afk", "restart": True},
            db=fake_db,
            user=fake_user,
        )
    )
    assert res_put["profile"] == "ultra_afk"
    assert res_put["restarted"] is True
    fake_mgr.stop_instance.assert_awaited_once_with("inst-100", preserve_desired_state=True)
    fake_mgr.start_instance.assert_awaited_once_with("inst-100")

    # 核心保证：账号关联与用户名完全未被修改
    assert fake_instance.account_profile_id == "acc-keep-me"
    assert fake_instance.mc_username == "keep_user@example.com"
    assert fake_instance.mc_server_host == "mc.example.com"
    assert fake_instance.mc_server_port == 25565


