"""test_plugin_api_villager_trade.py — /api/plugins/villager_trade/status 路由契约测试（2026-12-15）。

不连真实插件/DB：向 sys.modules 注入假的 vmtools_next.main（提供 get_plugin_manager），
用 FastAPI TestClient 验证：
  - GET /api/plugins/villager_trade/status?bot_id=... → {bot_id, running, last_result, total_bought, total_dropped}
  - 不带 bot_id / all=true → dict of bot_id -> state
  - 需要管理员（require_admin）：普通 user → 403，admin → 200
  - 插件未加载 → 404；插件管理器不可用 → 503
"""
from __future__ import annotations

import sys
import types

from fastapi import FastAPI
from fastapi.testclient import TestClient

from vmtools_next.api.deps import get_current_user
from vmtools_next.api.routers.plugin import router as plugin_router


class FakeVillagerTradePlugin:
    """villager_trade 插件状态查询替身：返回固定 state。"""

    def __init__(self):
        self.calls: list[str] = []

    def get_state(self, bot_id: str) -> dict:
        self.calls.append(bot_id)
        if bot_id == "bot-2":
            return {"bot_id": bot_id, "running": False, "last_result": None,
                    "total_bought": 0, "total_dropped": 0}
        return {
            "bot_id": bot_id,
            "running": True,
            "last_result": {
                "ts": "2026-12-15T00:00:00+00:00",
                "bought": 4,
                "reason": "OK",
                "ok": True,
            },
            "total_bought": 12,
            "total_dropped": 12,
        }


class FakePM:
    """PluginManager 替身：只需要 plugins 字典 + _list_mf_bot_ids。"""

    def __init__(self, plugin=None):
        self.plugins = {"villager_trade": plugin} if plugin is not None else {}

    def _list_mf_bot_ids(self):
        return ["bot-1", "bot-2"]


class FakeUser:
    def __init__(self, role: str = "admin"):
        self.role = role


def make_client(monkeypatch, plugin=None, pm_none=False, role="admin", no_plugin=False):
    fake_main = types.ModuleType("vmtools_next.main")
    if pm_none:
        pm = None
    else:
        plug = None if no_plugin else (plugin if plugin is not None else FakeVillagerTradePlugin())
        pm = FakePM(plug)
    fake_main.get_plugin_manager = lambda: pm
    monkeypatch.setitem(sys.modules, "vmtools_next.main", fake_main)

    app = FastAPI()
    app.include_router(plugin_router)
    # 只覆盖 get_current_user：require_admin 的 role 判断走真实代码路径
    app.dependency_overrides[get_current_user] = lambda: FakeUser(role)
    return TestClient(app), pm


def test_status_single_bot(monkeypatch):
    plugin = FakeVillagerTradePlugin()
    client, _ = make_client(monkeypatch, plugin=plugin)
    r = client.get("/api/plugins/villager_trade/status", params={"bot_id": "bot-1"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["bot_id"] == "bot-1"
    assert body["running"] is True
    assert body["total_bought"] == 12
    assert body["total_dropped"] == 12
    assert body["last_result"]["bought"] == 4
    assert set(body.keys()) == {"bot_id", "running", "last_result", "total_bought", "total_dropped"}
    assert plugin.calls == ["bot-1"]


def test_status_all_without_bot_id(monkeypatch):
    plugin = FakeVillagerTradePlugin()
    client, _ = make_client(monkeypatch, plugin=plugin)
    r = client.get("/api/plugins/villager_trade/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body.keys()) == {"bot-1", "bot-2"}
    assert body["bot-1"]["total_bought"] == 12
    assert body["bot-2"]["running"] is False
    assert body["bot-2"]["last_result"] is None


def test_status_all_true_param(monkeypatch):
    plugin = FakeVillagerTradePlugin()
    client, _ = make_client(monkeypatch, plugin=plugin)
    # all=true 时即使带了 bot_id 也返回全量 dict
    r = client.get("/api/plugins/villager_trade/status", params={"bot_id": "bot-1", "all": "true"})
    assert r.status_code == 200, r.text
    assert set(r.json().keys()) == {"bot-1", "bot-2"}


def test_status_requires_admin(monkeypatch):
    client, _ = make_client(monkeypatch, role="user")
    r = client.get("/api/plugins/villager_trade/status", params={"bot_id": "bot-1"})
    assert r.status_code == 403


def test_status_admin_allowed(monkeypatch):
    client, _ = make_client(monkeypatch, role="admin")
    r = client.get("/api/plugins/villager_trade/status", params={"bot_id": "bot-1"})
    assert r.status_code == 200, r.text


def test_status_plugin_missing_returns_404(monkeypatch):
    client, _ = make_client(monkeypatch, no_plugin=True)
    r = client.get("/api/plugins/villager_trade/status")
    assert r.status_code == 404


def test_status_pm_none_returns_503(monkeypatch):
    client, _ = make_client(monkeypatch, pm_none=True)
    r = client.get("/api/plugins/villager_trade/status")
    assert r.status_code == 503


def test_list_villager_trade_bot_ids_includes_total_dropped_only_bot():
    """_list_villager_trade_bot_ids 的 attr 元组含 _total_dropped：只在 _total_dropped 有记录的 bot 也要枚举到。"""
    from vmtools_next.api.routers.plugin import _list_villager_trade_bot_ids

    class _PM:
        def _list_mf_bot_ids(self):
            return ["bot-1"]

    class _Plugin:
        _tasks: dict = {}
        _last_result: dict = {}
        _total_bought: dict = {}
        _total_dropped: dict = {"bot-9": 3}

    assert _list_villager_trade_bot_ids(_PM(), _Plugin()) == ["bot-1", "bot-9"]
