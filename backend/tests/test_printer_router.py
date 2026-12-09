"""test_printer_router.py — /api/printer/* 路由契约冒烟测试。

不连真实插件/DB：向 sys.modules 注入一个假的 vmtools_next.main（提供 get_plugin_manager），
覆盖 require_admin 依赖，用 FastAPI TestClient 验证：
  - GET  /api/printer/status 参数透传
  - POST /api/printer/start  bot_id / bot_ids / origin 透传
  - POST stop/pause/resume
  - 插件未启用 → 403；插件未加载 → 404
"""
from __future__ import annotations

import sys
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from vmtools_next.api.routers.printer import router as printer_router
from vmtools_next.api.deps import require_admin


class FakePlugin:
    def __init__(self):
        self.calls = []

    async def printer_status(self, bot_id=None):
        self.calls.append(("status", bot_id))
        return {"success": True, "status": {"state": "running", "total": 10, "done": 3, "remaining": 7, "failed": 0}}

    async def start_print(self, bot_id=None, litematic_path=None, origin=None, engine_config=None, bot_ids=None):
        self.calls.append(("start", bot_id, bot_ids, litematic_path, origin))
        n = len(bot_ids) if bot_ids else 1
        return {"success": True, "total": 10, "bot_count": n, "bots": [{"bot_id": "b"}], "coordinator": True}

    async def stop_print(self, bot_id=None):
        self.calls.append(("stop", bot_id))
        return {"success": True}

    async def pause_print(self, bot_id=None):
        self.calls.append(("pause", bot_id))
        return {"success": True}

    async def resume_print(self, bot_id=None):
        self.calls.append(("resume", bot_id))
        return {"success": True}


class FakePM:
    def __init__(self, plugin, enabled=True):
        self.plugins = {"printer": plugin} if plugin is not None else {}
        self._enabled = enabled

    def is_enabled(self, name):
        return self._enabled


def make_client(monkeypatch, plugin=None, enabled=True, pm_none=False, no_plugin=False):
    fake_main = types.ModuleType("vmtools_next.main")
    if pm_none:
        pm = None
    else:
        plug = None if no_plugin else (plugin if plugin is not None else FakePlugin())
        pm = FakePM(plug, enabled)
    fake_main.get_plugin_manager = lambda: pm
    monkeypatch.setitem(sys.modules, "vmtools_next.main", fake_main)

    app = FastAPI()
    app.include_router(printer_router)
    app.dependency_overrides[require_admin] = lambda: {"role": "site_admin"}
    return TestClient(app), pm


def test_status_passthrough(monkeypatch):
    plugin = FakePlugin()
    client, _ = make_client(monkeypatch, plugin=plugin)
    r = client.get("/api/printer/status", params={"bot_id": "mf-001"})
    assert r.status_code == 200, r.text
    assert r.json()["status"]["done"] == 3
    assert ("status", "mf-001") in plugin.calls


def test_start_single(monkeypatch):
    plugin = FakePlugin()
    client, _ = make_client(monkeypatch, plugin=plugin)
    r = client.post("/api/printer/start", json={
        "bot_id": "mf-001", "litematic_path": "/tmp/a.litematic",
        "origin": {"x": 1, "y": 2, "z": 3},
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["success"] is True and body["bot_count"] == 1
    call = plugin.calls[-1]
    assert call[0] == "start" and call[1] == "mf-001" and call[2] is None
    assert call[3] == "/tmp/a.litematic" and call[4] == {"x": 1, "y": 2, "z": 3}


def test_start_multi_bot(monkeypatch):
    plugin = FakePlugin()
    client, _ = make_client(monkeypatch, plugin=plugin)
    r = client.post("/api/printer/start", json={
        "bot_ids": ["mf-001", "mf-002"],
        "litematic_path": "/tmp/a.litematic",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["bot_count"] == 2
    call = plugin.calls[-1]
    assert call[2] == ["mf-001", "mf-002"]


def test_control_endpoints(monkeypatch):
    plugin = FakePlugin()
    client, _ = make_client(monkeypatch, plugin=plugin)
    assert client.post("/api/printer/stop", json={"bot_id": "b1"}).status_code == 200
    assert client.post("/api/printer/pause", json={"bot_id": "b1"}).status_code == 200
    assert client.post("/api/printer/resume", json={"bot_id": "b1"}).status_code == 200
    kinds = [c[0] for c in plugin.calls]
    assert kinds[-3:] == ["stop", "pause", "resume"]


def test_disabled_returns_403(monkeypatch):
    client, _ = make_client(monkeypatch, enabled=False)
    r = client.get("/api/printer/status")
    assert r.status_code == 403


def test_plugin_missing_returns_404(monkeypatch):
    client, _ = make_client(monkeypatch, no_plugin=True)
    r = client.get("/api/printer/status")
    assert r.status_code == 404


def test_pm_none_returns_503(monkeypatch):
    client, _ = make_client(monkeypatch, pm_none=True)
    r = client.get("/api/printer/status")
    assert r.status_code == 503
