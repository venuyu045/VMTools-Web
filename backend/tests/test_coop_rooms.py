"""合作房间（R3「标记区」）HTTP 级集成测试。

使用真实 SQLite（tmp_path）+ fastapi.testclient.TestClient + 覆盖 get_db 的写法，
对齐 tests/test_fashion_http.py。

覆盖：未绑定拒绝、错密码与加入限流、同房间互见/跨房间不可见、每人每房 1 个范围、
并发标记无丢更新、踢人/退房/改密/解散、旧 container-debug 与 ping/emotes 的
coop 房成员 guard、completed 软上限可配置。
"""
from __future__ import annotations

import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from _stub_env import install, quiet_stub_noise  # noqa: E402

install()
quiet_stub_noise()

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, func, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from vmtools_next.api import deps  # noqa: E402
from vmtools_next.api.routers import coop_room as coop_api  # noqa: E402
from vmtools_next.api.routers import container_debug as container_debug_api  # noqa: E402
from vmtools_next.api.routers import ping as ping_api  # noqa: E402
from vmtools_next.core import fashion_auth  # noqa: E402
from vmtools_next.data.db import Base  # noqa: E402
from vmtools_next.data.models.auth import UserModel  # noqa: E402
from vmtools_next.data.models.coop_room import (  # noqa: E402
    CoopRoomCompletedModel,
    CoopRoomModel,
    CoopRoomZoneModel,
)
from vmtools_next.data.models.fashion import FashionIdentityModel, FashionLoadoutModel  # noqa: E402


def _restore_mapped_columns():
    """其它时装测试会把 FashionIdentityModel.mc_uuid 换 _Expr 桩（全局类属性），
    全量 pytest 时到本文件就 SQLAlchemy filter 报 ArgumentError。进真实 sqlite 前换回。"""
    saved = []
    for model, name in ((FashionIdentityModel, "mc_uuid"), (FashionLoadoutModel, "identity_id")):
        saved.append((model, name, getattr(model, name, None)))
        setattr(model, name, model._sa_class_manager[name])
    return saved


def _put_columns_back(saved):
    for model, name, value in saved:
        setattr(model, name, value)

TEST_SECRET_KEY = "0123456789abcdef" * 4


class _Env:
    """一套独立的 sqlite + FastAPI TestClient 测试栈。"""

    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setenv("VMT_SERVER__SECRET_KEY", TEST_SECRET_KEY)
        self.monkeypatch = monkeypatch
        from vmtools_next.config import get_config

        get_config.cache_clear()
        coop_api.reset_join_limit_state()
        ping_api.reset_state()
        self._saved_columns = _restore_mapped_columns()

        self.engine = create_engine(
            f"sqlite:///{os.path.join(str(tmp_path), 'coop_test.db')}",
            connect_args={"check_same_thread": False},
            future=True,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)

        self.app = FastAPI()
        self.app.include_router(coop_api.router)
        self.app.include_router(container_debug_api.router)
        self.app.include_router(ping_api.router)

        def _get_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        self.app.dependency_overrides[deps.get_db] = _get_db
        self.client = TestClient(self.app)

    def close(self):
        self.client.close()
        self.engine.dispose()
        coop_api.reset_join_limit_state()
        ping_api.reset_state()
        _put_columns_back(self._saved_columns)
        from vmtools_next.config import get_config

        get_config.cache_clear()

    # ── 账号 / 身份夹具 ────────────────────────────────────────────────
    def new_identity(self, *, linked: bool = True, mc_name: str = "Steve"):
        """新建一个 FashionIdentity（linked=False 时 user_id 为空）+ mod token。"""
        now = datetime.now(timezone.utc)
        uid = f"user-{uuid.uuid4().hex[:12]}" if linked else None
        if linked:
            db = self.Session()
            try:
                db.add(
                    UserModel(
                        id=uid,
                        game_id=uid,
                        password_hash="!",
                        display_name=uid,
                        role="user",
                        status="approved",
                    )
                )
                db.commit()
            finally:
                db.close()
        ident_id = str(uuid.uuid4())
        mc_uuid = str(uuid.uuid4())
        db = self.Session()
        try:
            db.add(
                FashionIdentityModel(
                    id=ident_id,
                    mc_uuid=mc_uuid,
                    mc_name=mc_name,
                    auth_type="mojang",
                    auth_server="",
                    created_at=now,
                    verified_at=now,
                    last_seen_at=now,
                    user_id=uid,
                )
            )
            db.commit()
        finally:
            db.close()
        token, _ttl = fashion_auth.issue_token(ident_id, mc_uuid=mc_uuid, mc_name=mc_name)
        return SimpleNamespace(user_id=uid, mc_uuid=mc_uuid, identity_id=ident_id, token=token)

    @staticmethod
    def headers(identity) -> dict:
        return {"Authorization": f"Bearer {identity.token}"}

    # ── 常用动作 ──────────────────────────────────────────────────────
    def create_room(self, identity, *, name: str = "我的合作房", password: str = "pass1234"):
        return self.client.post(
            "/api/coop-rooms",
            json={"name": name, "password": password},
            headers=self.headers(identity),
        )

    def join_room(self, identity, room_id: str, password: str = "pass1234"):
        return self.client.post(
            "/api/coop-rooms/join",
            json={"roomId": room_id, "password": password},
            headers=self.headers(identity),
        )

    def create_zone(self, identity, room_id: str, **fields):
        payload = {"dimension": "minecraft:overworld", "name": "甲区", "scopeMode": "RADIUS"}
        payload.update(fields)
        return self.client.post(
            f"/api/coop-rooms/{room_id}/zones",
            json=payload,
            headers=self.headers(identity),
        )


@pytest.fixture()
def env(tmp_path, monkeypatch):
    e = _Env(tmp_path, monkeypatch)
    yield e
    e.close()


# ── 1. 未绑定网站账号：创建 / 加入都 403 account_not_linked ─────────────

def test_unlinked_account_rejected_for_create_and_join(env):
    unlinked = env.new_identity(linked=False)
    owner = env.new_identity()
    room = env.create_room(owner)
    assert room.status_code == 201, room.text
    room_id = room.json()["roomId"]

    resp = env.create_room(unlinked)
    assert resp.status_code == 403, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "account_not_linked"
    assert detail["message"]  # 中文 message 必须同时给出
    assert "绑定" in detail["message"]

    resp = env.join_room(unlinked, room_id)
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["code"] == "account_not_linked"

    # 列表等其它入口也走同一鉴权，不能留旁路
    resp = env.client.get("/api/coop-rooms", headers=env.headers(unlinked))
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "account_not_linked"


# ── 2. 错密码拒绝 + 同 user|ip 5 次失败 429（Retry-After）+ 成功清计数 ──

def test_join_wrong_password_and_rate_limit(env):
    # 用例使用「五分钟窗口」（默认 60s 见 CoopRoomSettings，可配）
    env.monkeypatch.setenv("VMT_COOP_ROOM__JOIN_FAIL_WINDOW_SECONDS", "300")
    from vmtools_next.config import get_config

    get_config.cache_clear()
    owner = env.new_identity()
    attacker = env.new_identity()
    other = env.new_identity()
    room_id = env.create_room(owner, password="right-password").json()["roomId"]

    for i in range(4):
        resp = env.join_room(attacker, room_id, "wrong-password")
        assert resp.status_code == 403, (i, resp.text)
        assert resp.json()["detail"]["code"] == "invalid_password"
    # 第 5 次失败触发 429（同 user_id|ip 每分钟 5 次失败）
    fifth = env.join_room(attacker, room_id, "wrong-password")
    assert fifth.status_code == 429, fifth.text
    assert fifth.json()["detail"]["code"] == "join_rate_limited"
    assert int(fifth.headers.get("Retry-After", "0")) >= 1
    # 已被限流：即使密码对了也 429
    blocked = env.join_room(attacker, room_id, "right-password")
    assert blocked.status_code == 429
    # 另一个 user 不受影响（限流键含 user_id）
    assert env.join_room(other, room_id, "wrong-password").status_code == 403

    # 成功要清除失败计数：先错 2 次再成功，之后再错不应立刻被限流
    good = env.new_identity()
    assert env.join_room(good, room_id, "wrong-password").status_code == 403
    assert env.join_room(good, room_id, "wrong-password").status_code == 403
    ok = env.join_room(good, room_id, "right-password")
    assert ok.status_code == 200, ok.text
    assert ok.json()["alreadyMember"] is False
    # 退出后再次输错，说明成功那次已把失败计数清掉（不是被此前 2 次失败卡住）
    assert env.client.post(f"/api/coop-rooms/{room_id}/leave", headers=env.headers(good)).status_code == 200
    assert env.join_room(good, room_id, "wrong-password").status_code == 403


def test_join_already_member_needs_no_password(env):
    owner = env.new_identity()
    member = env.new_identity()
    room_id = env.create_room(owner).json()["roomId"]
    assert env.join_room(member, room_id).status_code == 200
    # 已是成员：不带密码（空）也直接成功，返回已有成员身份
    resp = env.join_room(member, room_id, "")
    assert resp.status_code == 200, resp.text
    assert resp.json()["alreadyMember"] is True
    assert resp.json()["role"] == "member"


# ── 3. 同房间互见、跨房间不可见 ─────────────────────────────────────────

def test_same_room_visible_cross_room_hidden(env):
    owner_a = env.new_identity()
    member_b = env.new_identity()
    outsider_c = env.new_identity()

    room1 = env.create_room(owner_a, name="房间一").json()["roomId"]
    assert env.join_room(member_b, room1).status_code == 200
    room2 = env.create_room(outsider_c, name="房间二").json()["roomId"]

    # 列表：只看到自己加入 / 创建的
    assert [r["roomId"] for r in env.client.get("/api/coop-rooms", headers=env.headers(owner_a)).json()["rooms"]] == [room1]
    assert [r["roomId"] for r in env.client.get("/api/coop-rooms", headers=env.headers(member_b)).json()["rooms"]] == [room1]
    assert [r["roomId"] for r in env.client.get("/api/coop-rooms", headers=env.headers(outsider_c)).json()["rooms"]] == [room2]

    z = env.create_zone(owner_a, room1)
    assert z.status_code == 201, z.text
    # 同房间成员（B）可见所有成员的范围
    seen = env.client.get(f"/api/coop-rooms/{room1}/zones", headers=env.headers(member_b))
    assert seen.status_code == 200 and len(seen.json()["zones"]) == 1
    # 跨房间（C 不是 room1 成员）一律 403，不可见
    for path in (f"/api/coop-rooms/{room1}/zones", f"/api/coop-rooms/{room1}/completed"):
        resp = env.client.get(path, headers=env.headers(outsider_c))
        assert resp.status_code == 403, resp.text
        assert resp.json()["detail"]["code"] == "not_room_member"
    assert env.client.get(f"/api/coop-rooms/{room1}", headers=env.headers(outsider_c)).status_code == 403


# ── 4. 每人每房只能 1 个合作范围（409） ────────────────────────────────

def test_one_zone_per_user_per_room(env):
    owner = env.new_identity()
    member = env.new_identity()
    room_id = env.create_room(owner).json()["roomId"]
    assert env.join_room(member, room_id).status_code == 200

    first = env.create_zone(owner, room_id)
    assert first.status_code == 201, first.text
    dup = env.create_zone(owner, room_id)
    assert dup.status_code == 409, dup.text
    assert dup.json()["detail"]["code"] == "zone_already_exists"

    # 不同账号可以各自创建 1 个
    assert env.create_zone(member, room_id).status_code == 201

    # 删掉自己的那条后可以重建
    zid = first.json()["id"]
    assert env.client.delete(
        f"/api/coop-rooms/{room_id}/zones/{zid}", headers=env.headers(owner)
    ).status_code == 200
    assert env.create_zone(owner, room_id).status_code == 201


# ── 5. 并发标记无丢更新：两个线程 / 两个 session 各加一个坐标 ───────────

def test_concurrent_mark_completed_no_lost_update(env):
    owner = env.new_identity()
    room_id = env.create_room(owner).json()["roomId"]
    zone_id = env.create_zone(owner, room_id).json()["id"]
    actor = coop_api.CoopActor(user_id=owner.user_id, mc_uuid=owner.mc_uuid, mc_name="Steve")

    def _worker(coord):
        db = env.Session()
        try:
            body = coop_api.CoopCompletedOpsRequest(
                ops=[{"op": "mark_completed", "zoneId": zone_id, "coords": [coord]}]
            )
            return coop_api.apply_completed_ops(db, room_id, actor, body)
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_worker, ["1,2,3", "4,5,6"]))
    assert all(r.changed for r in results)
    assert all(r.count >= 1 for r in results)

    # 两条不同坐标都留存，count 正确
    resp = env.client.get(f"/api/coop-rooms/{room_id}/completed?since=0", headers=env.headers(owner))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["count"] == 2
    assert len(body["entries"]) == 2
    coords = {(e["x"], e["y"], e["z"]) for e in body["entries"]}
    assert coords == {(1, 2, 3), (4, 5, 6)}
    db = env.Session()
    try:
        assert db.scalar(select(func.count()).select_from(CoopRoomCompletedModel)) == 2
    finally:
        db.close()


# ── 6. 踢人 / 退房 / 改密 / 解散 ───────────────────────────────────────

def test_leave_kick_change_password_dissolve(env):
    owner = env.new_identity()
    b = env.new_identity()
    c = env.new_identity()
    d = env.new_identity()
    room_id = env.create_room(owner, password="old-pass-1").json()["roomId"]
    for u in (b, c, d):
        assert env.join_room(u, room_id, "old-pass-1").status_code == 200

    # 退房：本人退出后失去访问
    assert env.client.post(f"/api/coop-rooms/{room_id}/leave", headers=env.headers(b)).status_code == 200
    assert env.client.get(f"/api/coop-rooms/{room_id}/zones", headers=env.headers(b)).status_code == 403
    # 房主不能退
    assert env.client.post(f"/api/coop-rooms/{room_id}/leave", headers=env.headers(owner)).status_code == 400

    # 非房主不能踢人
    assert env.client.post(
        f"/api/coop-rooms/{room_id}/kick", json={"userId": d.user_id}, headers=env.headers(c)
    ).status_code == 403
    # 房主踢人
    assert env.client.post(
        f"/api/coop-rooms/{room_id}/kick", json={"userId": c.user_id}, headers=env.headers(owner)
    ).status_code == 200
    assert env.client.get(f"/api/coop-rooms/{room_id}/zones", headers=env.headers(c)).status_code == 403

    # 改密：房主才能改；改后旧密失效、新密可加入
    assert env.client.post(
        f"/api/coop-rooms/{room_id}/password",
        json={"password": "new-pass-2"},
        headers=env.headers(d),
    ).status_code == 403
    assert env.client.post(
        f"/api/coop-rooms/{room_id}/password",
        json={"password": "new-pass-2"},
        headers=env.headers(owner),
    ).status_code == 200
    newcomer = env.new_identity()
    assert env.join_room(newcomer, room_id, "old-pass-1").status_code == 403
    assert env.join_room(newcomer, room_id, "new-pass-2").status_code == 200

    # 解散：房主才能删；解散后谁都访问不到
    assert env.client.delete(f"/api/coop-rooms/{room_id}", headers=env.headers(newcomer)).status_code == 403
    assert env.client.delete(f"/api/coop-rooms/{room_id}", headers=env.headers(owner)).status_code == 200
    assert env.client.get(f"/api/coop-rooms/{room_id}/zones", headers=env.headers(owner)).status_code == 404
    assert env.client.get("/api/coop-rooms", headers=env.headers(owner)).json()["rooms"] == []
    assert env.client.delete(f"/api/coop-rooms/{room_id}", headers=env.headers(owner)).status_code == 404


# ── 7. 旧 container-debug 的 coop 房成员 guard + 旧公开房兼容 ──────────

def test_legacy_container_debug_guard(env):
    owner = env.new_identity()
    nonmember = env.new_identity()
    room_id = env.create_room(owner).json()["roomId"]

    path = f"/api/ping/rooms/{room_id}/container-debug"
    resp = env.client.get(
        path, params={"dimension": "minecraft:overworld"}, headers=env.headers(nonmember)
    )
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["code"] == "not_room_member"
    resp = env.client.post(
        f"{path}/ops",
        json={"dimension": "minecraft:overworld", "op": "set_scope_mode", "scopeMode": "RADIUS"},
        headers=env.headers(nonmember),
    )
    assert resp.status_code == 403

    # 成员可以正常访问
    assert env.client.get(
        path, params={"dimension": "minecraft:overworld"}, headers=env.headers(owner)
    ).status_code == 200

    # 不在 coop_rooms 表里的旧公开 room：保持原行为 200
    legacy_id = "abcdef0123456789"
    resp = env.client.get(
        f"/api/ping/rooms/{legacy_id}/container-debug",
        params={"dimension": "minecraft:overworld"},
        headers=env.headers(nonmember),
    )
    assert resp.status_code == 200, resp.text
    resp = env.client.post(
        f"/api/ping/rooms/{legacy_id}/container-debug/ops",
        json={"dimension": "minecraft:overworld", "op": "mark_completed", "coords": ["1,2,3"]},
        headers=env.headers(nonmember),
    )
    assert resp.status_code == 200, resp.text


# ── 8. ping / emotes 对 coop 房非成员被拒 ──────────────────────────────

def test_ping_and_emote_guard(env):
    owner = env.new_identity()
    nonmember = env.new_identity()
    room_id = env.create_room(owner).json()["roomId"]

    ping_body = {"dimension": "minecraft:overworld", "x": 1.0, "y": 64.0, "z": 2.0}
    emote_body = {"dimension": "minecraft:overworld", "emoteId": "wave", "durationMs": 1000}

    for method, path, kwargs in (
        ("GET", f"/api/ping/rooms/{room_id}/pings?since=0&timeout=0", {}),
        ("POST", f"/api/ping/rooms/{room_id}/pings", {"json": ping_body}),
        ("GET", f"/api/ping/rooms/{room_id}/emotes?since=0&timeout=0", {}),
        ("POST", f"/api/ping/rooms/{room_id}/emotes", {"json": emote_body}),
    ):
        resp = env.client.request(method, path, headers=env.headers(nonmember), **kwargs)
        assert resp.status_code == 403, (method, path, resp.text)
        assert resp.json()["detail"]["code"] == "not_room_member"

    # 成员（房主）可以正常使用
    assert env.client.get(
        f"/api/ping/rooms/{room_id}/pings?since=0&timeout=0", headers=env.headers(owner)
    ).status_code == 200
    assert env.client.post(
        f"/api/ping/rooms/{room_id}/pings", json=ping_body, headers=env.headers(owner)
    ).status_code == 201
    assert env.client.post(
        f"/api/ping/rooms/{room_id}/emotes", json=emote_body, headers=env.headers(owner)
    ).status_code == 201

    # 旧公开 room（不在 coop_rooms）仍放行
    legacy_id = "abcdef0123456789"
    assert env.client.get(
        f"/api/ping/rooms/{legacy_id}/pings?since=0&timeout=0", headers=env.headers(nonmember)
    ).status_code == 200


# ── 9. completed 软上限可配置（不是硬编码 4096） ─────────────────────────

def test_completed_soft_limit_is_configurable(env):
    from vmtools_next.config import CoopRoomSettings, get_config

    assert CoopRoomSettings().max_completed_per_room == 20000
    assert CoopRoomSettings().max_completed_per_room != 4096
    assert CoopRoomSettings().join_fail_limit == 5
    assert CoopRoomSettings().join_fail_window_seconds == 60

    env.monkeypatch.setenv("VMT_COOP_ROOM__MAX_COMPLETED_PER_ROOM", "5")
    get_config.cache_clear()
    owner = env.new_identity()
    room_id = env.create_room(owner).json()["roomId"]
    zone_id = env.create_zone(owner, room_id).json()["id"]

    coords = [f"{i},0,0" for i in range(5)]
    resp = env.client.post(
        f"/api/coop-rooms/{room_id}/completed/ops",
        json={"ops": [{"op": "mark_completed", "zoneId": zone_id, "coords": coords}]},
        headers=env.headers(owner),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["count"] == 5

    resp = env.client.post(
        f"/api/coop-rooms/{room_id}/completed/ops",
        json={"ops": [{"op": "mark_completed", "zoneId": zone_id, "coords": ["9,0,0"]}]},
        headers=env.headers(owner),
    )
    assert resp.status_code == 413, resp.text
    assert resp.json()["detail"]["code"] == "completed_limit_exceeded"
    assert "5" in resp.json()["detail"]["message"]


# ── 10. baseVersion 冲突 409 附 latestVersion / since 增量 ───────────────

def test_completed_base_version_conflict_and_since(env):
    owner = env.new_identity()
    room_id = env.create_room(owner).json()["roomId"]
    zone_id = env.create_zone(owner, room_id).json()["id"]
    url = f"/api/coop-rooms/{room_id}/completed/ops"

    ok = env.client.post(
        url,
        json={"ops": [{"op": "mark_completed", "zoneId": zone_id, "coords": ["1,1,1"]}], "baseVersion": 0},
        headers=env.headers(owner),
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["version"] == 1

    conflict = env.client.post(
        url,
        json={"ops": [{"op": "mark_completed", "zoneId": zone_id, "coords": ["2,2,2"]}], "baseVersion": 0},
        headers=env.headers(owner),
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["code"] == "version_conflict"
    assert conflict.json()["detail"]["latestVersion"] == 1

    # since == version → changed false；since < version → 全量快照
    same = env.client.get(f"/api/coop-rooms/{room_id}/completed?since=1", headers=env.headers(owner))
    assert same.json()["changed"] is False and same.json()["entries"] == []
    full = env.client.get(f"/api/coop-rooms/{room_id}/completed?since=0", headers=env.headers(owner))
    assert full.json()["changed"] is True and full.json()["count"] == 1


# ── 11. 密码只存 bcrypt hash，不存明文 ───────────────────────────────────

def test_password_stored_as_bcrypt_hash(env):
    owner = env.new_identity()
    room_id = env.create_room(owner, password="plain-password-123").json()["roomId"]
    db = env.Session()
    try:
        row = db.get(CoopRoomModel, room_id)
        assert row.password_hash != "plain-password-123"
        assert row.password_hash.startswith("$2")
        assert "plain-password-123" not in (row.password_hash or "")
        # 房间 id 是 16 位随机 hex 短码（不可枚举）
        assert len(room_id) == 16 and all(c in "0123456789abcdef" for c in room_id)
    finally:
        db.close()
    # 响应里绝不回传 password_hash
    listed = env.client.get("/api/coop-rooms", headers=env.headers(owner)).json()
    assert "password_hash" not in str(listed).lower()
