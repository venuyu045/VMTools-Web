"""Unit tests for Mango links & Mods/Announcements community API."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

_BACKEND_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(_BACKEND_SRC))

from vmtools_next.api.deps import get_current_user, get_db  # noqa: E402
from vmtools_next.api.routers import community as community_router_mod  # noqa: E402
from vmtools_next.data.db import Base  # noqa: E402
from vmtools_next.data.models import community as _community_models  # noqa: E402,F401


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    monkeypatch.setattr(community_router_mod, "_MODS_UPLOAD_DIR", tmp_path / "mods")
    community_router_mod._MOD_DL_HISTORY.clear()

    state = {"user": None}

    app = FastAPI()
    app.include_router(community_router_mod.router)

    def _override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    def _override_user():
        from fastapi import HTTPException
        if state["user"] is None:
            raise HTTPException(status_code=401, detail="unauthorized")
        return state["user"]

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user

    client = TestClient(app)
    yield client, state
    engine.dispose()


def _as(state, role: str | None):
    state["user"] = None if role is None else SimpleNamespace(id="u1", role=role, status="approved")


def test_public_reads_and_permission_guards(env):
    client, state = env

    # 访客可读
    _as(state, None)
    assert client.get("/api/community/mango-links").json() == {"items": []}
    assert client.get("/api/community/mods").json() == {"items": []}
    assert client.get("/api/community/mod-announcements").json() == {"items": []}

    # 访客写操作 401
    assert client.post("/api/community/mango-links", json={"title": "官网", "url": "https://example.com"}).status_code == 401
    assert client.post("/api/community/mods", json={"name": "VMTools"}).status_code == 401
    assert client.post("/api/community/mod-announcements", json={"title": "公告"}).status_code == 401

    # 普通用户写操作 403
    _as(state, "user")
    assert client.post("/api/community/mango-links", json={"title": "官网", "url": "https://example.com"}).status_code == 403
    assert client.post("/api/community/mods", json={"name": "VMTools"}).status_code == 403
    assert client.post("/api/community/mod-announcements", json={"title": "公告"}).status_code == 403


def test_mango_links_crud_and_url_validation(env):
    client, state = env
    _as(state, "admin")

    # 拒绝危险协议
    for bad in ("javascript:alert(1)", "data:text/html,hi", "//evil.com", "ftp://example.com"):
        r = client.post("/api/community/mango-links", json={"title": "Bad", "url": bad})
        assert r.status_code == 400, bad

    a = client.post("/api/community/mango-links", json={
        "title": "文档", "url": "https://example.com/docs", "category": "百科", "tag": "官方", "sort_order": 20,
    }).json()
    b = client.post("/api/community/mango-links", json={
        "title": "官网", "url": "https://example.com", "category": "常用站点", "sort_order": 10,
    }).json()

    items = client.get("/api/community/mango-links").json()["items"]
    assert [i["title"] for i in items] == ["官网", "文档"]

    updated = client.put(f"/api/community/mango-links/{a['id']}", json={"title": "百科全书", "sort_order": 1})
    assert updated.status_code == 200
    assert updated.json()["title"] == "百科全书"

    items = client.get("/api/community/mango-links").json()["items"]
    assert [i["title"] for i in items] == ["百科全书", "官网"]

    assert client.delete(f"/api/community/mango-links/{b['id']}").status_code == 200
    assert len(client.get("/api/community/mango-links").json()["items"]) == 1


def test_mods_upload_and_announcements_lifecycle(env):
    client, state = env
    _as(state, "site_admin")

    # 上传只允许 .jar / .zip
    bad_up = client.post(
        "/api/community/mods/upload",
        files={"file": ("evil.svg", b"<svg/>", "image/svg+xml")},
    )
    assert bad_up.status_code == 400

    ok_up = client.post(
        "/api/community/mods/upload",
        files={"file": ("vmtools-mc26.3-5.21.0.jar", b"PK\x03\x04dummy", "application/java-archive")},
    )
    assert ok_up.status_code == 200
    dl_url = ok_up.json()["url"]
    assert dl_url.startswith("/api/community/mods/download/") and dl_url.endswith(".jar")

    # 拒绝路径穿越 download_url
    assert client.post("/api/community/mods", json={
        "name": "Bad", "download_url": "/api/community/mods/download/../secret.db"
    }).status_code == 400
    assert client.post("/api/community/mods", json={
        "name": "Bad2", "download_url": "/static/mods/evil.jar"
    }).status_code == 400

    mod = client.post("/api/community/mods", json={
        "name": "VMTools",
        "latest_version": "5.21.0",
        "mc_version": "26.3",
        "loader": "Fabric",
        "download_url": dl_url,
        "repo_url": "https://github.com/example/vmtools",
        "file_size": ok_up.json()["size_label"],
    }).json()

    a1 = client.post("/api/community/mod-announcements", json={
        "mod_id": mod["id"], "title": "普通公告", "version": "5.20.0", "content": "修复若干问题", "pinned": False,
    }).json()
    a2 = client.post("/api/community/mod-announcements", json={
        "mod_id": mod["id"], "title": "置顶公告", "version": "5.21.0", "content": "新增禁用灵魂沙减速", "pinned": True,
    }).json()

    anns = client.get("/api/community/mod-announcements", params={"mod_id": mod["id"]}).json()["items"]
    assert [a["id"] for a in anns] == [a2["id"], a1["id"]]

    # 删除 Mod 时保留历史公告，仅清空 mod_id
    assert client.delete(f"/api/community/mods/{mod['id']}").status_code == 200
    anns_after = client.get("/api/community/mod-announcements").json()["items"]
    assert len(anns_after) == 2
    assert all(a["mod_id"] is None for a in anns_after)

    # 编辑并删除公告
    upd = client.put(f"/api/community/mod-announcements/{a2['id']}", json={"pinned": False, "title": "已更新"})
    assert upd.status_code == 200
    assert upd.json()["title"] == "已更新"
    assert upd.json()["pinned"] is False
    assert client.delete(f"/api/community/mod-announcements/{a1['id']}").status_code == 200
    assert len(client.get("/api/community/mod-announcements").json()["items"]) == 1


def test_mod_download_rate_limit(env, monkeypatch: pytest.MonkeyPatch):
    client, state = env
    _as(state, "admin")

    up = client.post(
        "/api/community/mods/upload",
        files={"file": ("demo.jar", b"PK\x03\x04hello", "application/java-archive")},
    )
    assert up.status_code == 200
    dl_url = up.json()["url"]

    # 未登录访问站内直链（GET / HEAD）一律 401，且不消耗配额
    _as(state, None)
    assert client.get(dl_url).status_code == 401
    assert client.head(dl_url).status_code == 401

    # 普通已登录用户可正常下载
    _as(state, "user")

    # HEAD 不计次
    assert client.head(dl_url).status_code == 200
    assert client.head(dl_url).status_code == 200
    assert client.head(dl_url).status_code == 200

    # 前 3 次 GET 正常
    for _ in range(3):
        r = client.get(dl_url)
        assert r.status_code == 200
        assert r.content == b"PK\x03\x04hello"
        assert r.headers.get("x-content-type-options") == "nosniff"

    # 第 4 次触发每小时限制 429
    r4 = client.get(dl_url)
    assert r4.status_code == 429
    assert int(r4.headers["retry-after"]) > 0

    # 模拟时间前进 61 分钟，应可再下载 3 次（累计 6 次达 24h 上限）
    orig_monotonic = community_router_mod.time.monotonic
    t0 = orig_monotonic()
    monkeypatch.setattr(community_router_mod.time, "monotonic", lambda: t0 + 3660.0)
    for _ in range(3):
        assert client.get(dl_url).status_code == 200

    # 第 7 次触发每 24 小时限制 429
    r7 = client.get(dl_url)
    assert r7.status_code == 429
    assert "24 小时" in r7.json()["detail"]

    # 路径穿越被拒
    assert client.get("/api/community/mods/download/..%2Fsecret.jar").status_code in (400, 404)
