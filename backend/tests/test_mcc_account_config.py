"""MCC / Mineflayer 账号配置解析与写入回归测试。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from vmtools_next.api.schemas.mcc_instance import MccAccountConfigUpdate
from vmtools_next.core.mcc_file_service import MccFileService


def _make_instance(root: Path) -> SimpleNamespace:
    return SimpleNamespace(
        instance_id="inst-1",
        instance_dir=str(root),
        mc_username="fallback_user",
        mc_server_host="127.0.0.1",
        mc_server_port=25565,
        mc_version="1.21.1",
        mcp_host="127.0.0.1",
        mcp_port=8123,
        mcp_auth_token_env="MCC_MCP_AUTH_TOKEN",
    )


def test_read_ini_with_percent_password_and_bom(tmp_path: Path):
    """密码含 '%' 且文件带 UTF-8 BOM 时，读取不得抛 InterpolationSyntaxError。"""
    ini = tmp_path / "MinecraftClient.ini"
    ini.write_text(
        "[Main]\n"
        "login = tester@qq.com\n"
        "password = ab%9uRk0%^2qywhoyovS\n"
        "serverip = play.example.com\n"
        "serverport = 25566\n"
        "mcversion = 1.21.4\n\n"
        "[Authentication]\n"
        "type = yggdrasil\n"
        "auth_server_url = https://skin.example.com\n\n"
        "[MCP]\n"
        "port = 9001\n",
        encoding="utf-8-sig",
    )
    svc = MccFileService()
    cfg = svc.read_account_config(_make_instance(tmp_path))
    assert cfg["auth_type"] == "yggdrasil"
    assert cfg["username"] == "tester@qq.com"
    assert cfg["password_set"] is True
    assert cfg["mc_server_host"] == "play.example.com"
    assert cfg["mc_server_port"] == 25566
    assert cfg["mcp_port"] == 9001


def test_read_ini_invalid_port_falls_back_safely(tmp_path: Path):
    """端口为非法字符串时回退默认值，不抛 ValueError HTTP 500。"""
    ini = tmp_path / "MinecraftClient.ini"
    ini.write_text(
        "[Main]\n"
        "login = foo\n"
        "serverport = not_a_number\n\n"
        "[MCP]\n"
        "port = bad\n",
        encoding="utf-8",
    )
    svc = MccFileService()
    cfg = svc.read_account_config(_make_instance(tmp_path))
    assert cfg["mc_server_port"] == 25565
    assert cfg["mcp_port"] == 8123


def test_read_and_protect_new_mcc_toml_format(tmp_path: Path):
    """新版 MCC TOML 格式应支持只读提取，并在表单写入时拒绝覆盖破坏文件。"""
    ini = tmp_path / "MinecraftClient.ini"
    content = (
        '[Main.General]\n'
        'Account = { Login = "toml@qq.com", Password = "p%w^1" }\n'
        'Server = { Host = "mc.example.com", Port = 25577 }\n'
        'AccountType = "microsoft"\n'
        'AuthServerUrl = ""\n\n'
        '[Main.Advanced]\n'
        'MinecraftVersion = "1.21.1"\n\n'
        '[[ChatBot.AutoCraft.Recipes]]\n'
        'Name = "a"\n\n'
        '[[ChatBot.AutoCraft.Recipes]]\n'
        'Name = "b"\n\n'
        '[ChatBot.McpServer.Transport]\n'
        'Port = 9099\n'
    )
    ini.write_text(content, encoding="utf-8")
    svc = MccFileService()
    inst = _make_instance(tmp_path)

    cfg = svc.read_account_config(inst)
    assert cfg["auth_type"] == "microsoft"
    assert cfg["username"] == "toml@qq.com"
    assert cfg["password_set"] is True
    assert cfg["mc_server_host"] == "mc.example.com"
    assert cfg["mc_server_port"] == 25577
    assert cfg["mcp_port"] == 9099

    update = MccAccountConfigUpdate(
        auth_type="offline",
        username="overwrite",
        mc_server_host="bad.local",
        mc_server_port=25565,
        mc_version="1.21.1",
    )
    with pytest.raises(HTTPException) as exc_info:
        svc.update_account_config(None, inst, None, update)
    assert exc_info.value.status_code == 400
    assert "TOML" in str(exc_info.value.detail)
    # 确认原文件未被覆盖破坏
    assert ini.read_text(encoding="utf-8") == content


def test_read_corrupted_ini_raises_400(tmp_path: Path):
    """既非 INI 又非 TOML 的损坏配置应返回 400 而非 500。"""
    ini = tmp_path / "MinecraftClient.ini"
    ini.write_text("[[[broken\nnot valid anywhere", encoding="utf-8")
    svc = MccFileService()
    with pytest.raises(HTTPException) as exc_info:
        svc.read_account_config(_make_instance(tmp_path))
    assert exc_info.value.status_code == 400
