"""R6：网站注册绑定现有组织 & 组织申请审核闭环。

覆盖：
  - GET /api/auth/organizations 公开轻量（只有 id/name）
  - 注册（QQ ticket）后可立即登录：status=approved、organization_id 保持 None、
    requested_organization_id 记录申请
  - 伪造不存在的组织 → 400
  - /api/admin/users?org_pending=true 筛选
  - 只改 role/status 不触发组织申请自动生效
  - org_action=approve 转正并清空申请；reject 仅清空申请，账号仍可登录
  - 管理员改绑/清空 organization_id；不存在 → 400
  - 删除组织不级联删用户 / 仓库 / 分组
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import bcrypt
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

_BACKEND_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(_BACKEND_SRC))

from vmtools_next.api.deps import get_current_user, get_db  # noqa: E402
from vmtools_next.api.routers import admin_organizations  # noqa: E402
from vmtools_next.api.routers import admin_users  # noqa: E402
from vmtools_next.api.routers import auth as auth_router  # noqa: E402
from vmtools_next.data.db import Base  # noqa: E402
from vmtools_next.data.models import auth as auth_models  # noqa: E402,F401
from vmtools_next.data.models.auth import OrganizationModel, UserModel, WarehouseGroupModel  # noqa: E402
from vmtools_next.data.models.warehouse import WarehouseModel  # noqa: E402


class Env:
    def __init__(self, client, state, SessionLocal, engine):
        self.client = client
        self.state = state
        self.SessionLocal = SessionLocal
        self.engine = engine


@pytest.fixture()
def env(monkeypatch):
    import vmtools_next.core.qq_oauth as qq_oauth
    from vmtools_next.api.routers import auth as auth_mod

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    app = FastAPI()
    app.include_router(auth_router.router)
    app.include_router(admin_users.router)
    app.include_router(admin_organizations.router)

    def _override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    state = {"user": SimpleNamespace(id="admin-1", role="site_admin", status="approved", organization_id=None)}

    def _override_user():
        if state["user"] is None:
            raise HTTPException(status_code=401, detail="unauthorized")
        return state["user"]

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user

    # QQ OAuth 桩：ticket 字符串即 openid 唯一标识
    monkeypatch.setattr(qq_oauth, "is_configured", lambda: True)
    monkeypatch.setattr(
        qq_oauth,
        "consume_ticket",
        lambda ticket: {"openid": f"openid-{ticket}", "nickname": "测试用户", "avatar": ""} if ticket else None,
    )
    # _make_token 需要 secret_key（默认配置在测试环境可能未设置）
    fake_cfg = SimpleNamespace(server=SimpleNamespace(secret_key="x" * 32, jwt_algorithm="HS256"))
    monkeypatch.setattr(auth_mod, "get_config", lambda: fake_cfg)

    client = TestClient(app)
    yield Env(client, state, SessionLocal, engine)
    engine.dispose()


def _create_org(env: Env, name: str = "测试组织") -> str:
    r = env.client.post("/api/admin/organizations", json={"name": name, "description": "说明"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _register(env: Env, game_id: str = "player1", organization_id: str | None = None, ticket: str = "t1"):
    return env.client.post("/api/auth/register", json={
        "game_id": game_id,
        "password": "secret123",
        "display_name": game_id,
        "qq_ticket": ticket,
        "organization_id": organization_id,
    })


def _get_user(env: Env, game_id: str) -> UserModel:
    db = env.SessionLocal()
    try:
        return db.query(UserModel).filter(UserModel.game_id == game_id).first()
    finally:
        db.close()


def test_public_organizations_is_lightweight(env: Env):
    """GET /api/auth/organizations 公开、只返回 id/name（不含 description）。"""
    org_id = _create_org(env, "公开组织")

    r = env.client.get("/api/auth/organizations")
    assert r.status_code == 200
    data = r.json()
    assert any(o["id"] == org_id for o in data)
    for item in data:
        assert set(item.keys()) == {"id", "name"}


def test_register_with_org_is_approved_but_only_requested(env: Env):
    org_id = _create_org(env, "组织A")

    r = _register(env, "player1", organization_id=org_id, ticket="t1")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    assert r.json().get("token")

    user = _get_user(env, "player1")
    assert user.status == "approved"
    assert user.role == "user"
    assert user.organization_id is None                 # 绝不直接生效（防越权）
    assert user.requested_organization_id == org_id      # 只记录申请

    # 注册后可直接登录（QQ 认证后免审核）
    login = env.client.post("/api/auth/login", json={"game_id": "player1", "password": "secret123"})
    assert login.status_code == 200
    assert login.json()["token"]


def test_register_with_unknown_organization_400(env: Env):
    r = _register(env, "player2", organization_id="no-such-org", ticket="t2")
    assert r.status_code == 400
    assert _get_user(env, "player2") is None


def test_org_pending_filter(env: Env):
    org_id = _create_org(env, "组织B")
    assert _register(env, "pendingorg-user", organization_id=org_id, ticket="t3").status_code == 200
    assert _register(env, "normal-user", ticket="t4").status_code == 200

    r = env.client.get("/api/admin/users", params={"org_pending": "true"})
    assert r.status_code == 200
    names = [u["game_id"] for u in r.json()]
    assert "pendingorg-user" in names
    assert "normal-user" not in names
    item = next(u for u in r.json() if u["game_id"] == "pendingorg-user")
    assert item["requested_organization_id"] == org_id
    assert item["requested_organization_name"] == "组织B"
    assert item["organization_id"] is None
    assert item["organization_name"] is None

    # false → 非待审（requested IS NULL）
    r2 = env.client.get("/api/admin/users", params={"org_pending": "false"})
    names2 = [u["game_id"] for u in r2.json()]
    assert "normal-user" in names2
    assert "pendingorg-user" not in names2


def test_role_or_status_change_does_not_auto_approve_org(env: Env):
    org_id = _create_org(env, "组织C")
    assert _register(env, "role-only", organization_id=org_id, ticket="t5").status_code == 200
    user = _get_user(env, "role-only")

    r = env.client.patch(f"/api/admin/users/{user.id}", json={"role": "admin"})
    assert r.status_code == 200
    assert r.json()["organization_id"] is None
    assert r.json()["requested_organization_id"] == org_id

    r = env.client.patch(f"/api/admin/users/{user.id}", json={"status": "approved"})
    assert r.status_code == 200
    assert r.json()["organization_id"] is None
    assert r.json()["requested_organization_id"] == org_id

    user2 = _get_user(env, "role-only")
    assert user2.organization_id is None
    assert user2.requested_organization_id == org_id


def test_org_action_approve_then_clear(env: Env):
    org_id = _create_org(env, "组织D")
    assert _register(env, "approve-me", organization_id=org_id, ticket="t6").status_code == 200
    user = _get_user(env, "approve-me")

    r = env.client.patch(f"/api/admin/users/{user.id}", json={"org_action": "approve"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["organization_id"] == org_id
    assert body["organization_name"] == "组织D"
    assert body["requested_organization_id"] is None
    assert body["requested_organization_name"] is None
    assert body["status"] == "approved"

    # 再点一次 approve：没有待审申请 → 400
    assert env.client.patch(f"/api/admin/users/{user.id}", json={"org_action": "approve"}).status_code == 400
    assert env.client.patch(f"/api/admin/users/{user.id}", json={"org_action": "reject"}).status_code == 400


def test_org_action_reject_clears_request_and_can_still_login(env: Env):
    org_id = _create_org(env, "组织E")
    assert _register(env, "reject-me", organization_id=org_id, ticket="t7").status_code == 200
    user = _get_user(env, "reject-me")

    r = env.client.patch(f"/api/admin/users/{user.id}", json={"org_action": "reject"})
    assert r.status_code == 200
    body = r.json()
    assert body["requested_organization_id"] is None
    assert body["organization_id"] is None

    login = env.client.post("/api/auth/login", json={"game_id": "reject-me", "password": "secret123"})
    assert login.status_code == 200


def test_admin_reassign_and_clear_organization(env: Env):
    org1 = _create_org(env, "组织F1")
    org2 = _create_org(env, "组织F2")
    assert _register(env, "reassign-me", ticket="t8").status_code == 200
    user = _get_user(env, "reassign-me")

    r = env.client.patch(f"/api/admin/users/{user.id}", json={"organization_id": org1})
    assert r.status_code == 200
    assert r.json()["organization_id"] == org1
    assert r.json()["organization_name"] == "组织F1"

    # 改绑
    r = env.client.patch(f"/api/admin/users/{user.id}", json={"organization_id": org2})
    assert r.status_code == 200
    assert r.json()["organization_id"] == org2

    # 显式 null 清空
    r = env.client.patch(f"/api/admin/users/{user.id}", json={"organization_id": None})
    assert r.status_code == 200
    assert r.json()["organization_id"] is None
    assert r.json()["organization_name"] is None

    # 空字符串也能清空
    env.client.patch(f"/api/admin/users/{user.id}", json={"organization_id": org1})
    r = env.client.patch(f"/api/admin/users/{user.id}", json={"organization_id": ""})
    assert r.status_code == 200 and r.json()["organization_id"] is None

    # 不存在的组织 → 400
    r = env.client.patch(f"/api/admin/users/{user.id}", json={"organization_id": "nope"})
    assert r.status_code == 400


def test_delete_organization_does_not_cascade_delete(env: Env):
    org_id = _create_org(env, "待删组织")
    db = env.SessionLocal()
    try:
        grp = WarehouseGroupModel(id="grp-%s" % uuid.uuid4().hex[:8], name="分组1", organization_id=org_id, sort_order=1)
        db.add(grp)
        db.flush()
        wh = WarehouseModel(
            warehouse_id="wh-%s" % uuid.uuid4().hex[:8], name="仓库1",
            group_id=grp.id, organization_id=org_id, logistics_enabled=False,
        )
        wh2 = WarehouseModel(warehouse_id="wh-other", name="无关仓库", logistics_enabled=False)
        db.add_all([wh, wh2])
        db.flush()
        user = UserModel(
            id=str(uuid.uuid4()), game_id="org-user", password_hash="x", role="user",
            status="approved", organization_id=org_id, requested_organization_id=org_id,
        )
        db.add(user)
        db.commit()
        wh_id, grp_id, user_id = wh.warehouse_id, grp.id, user.id
    finally:
        db.close()

    r = env.client.delete(f"/api/admin/organizations/{org_id}")
    assert r.status_code == 200
    assert r.json().get("ok") is True

    db = env.SessionLocal()
    try:
        assert db.query(OrganizationModel).filter(OrganizationModel.id == org_id).first() is None
        assert db.query(WarehouseGroupModel).filter(WarehouseGroupModel.id == grp_id).first() is not None
        assert db.query(WarehouseGroupModel).filter(WarehouseGroupModel.id == grp_id).first().organization_id is None
        assert db.query(WarehouseModel).filter(WarehouseModel.warehouse_id == wh_id).first() is not None
        assert db.query(WarehouseModel).filter(WarehouseModel.warehouse_id == wh_id).first().organization_id is None
        assert db.query(WarehouseModel).filter(WarehouseModel.warehouse_id == wh_id).first().group_id == grp_id
        assert db.query(UserModel).filter(UserModel.id == user_id).first() is not None
        assert db.query(UserModel).filter(UserModel.id == user_id).first().organization_id is None
        assert db.query(UserModel).filter(UserModel.id == user_id).first().requested_organization_id is None
    finally:
        db.close()


def test_admin_organizations_crud_and_permission(env: Env):
    # site_admin 可 CRUD
    r = env.client.post("/api/admin/organizations", json={"name": "新组织", "description": "d"})
    assert r.status_code == 200
    oid = r.json()["id"]
    assert env.client.post("/api/admin/organizations", json={"name": "新组织"}).status_code == 400
    assert env.client.post("/api/admin/organizations", json={"name": "  "}).status_code == 400

    r = env.client.put(f"/api/admin/organizations/{oid}", json={"name": "改名组织", "description": "dd"})
    assert r.status_code == 200 and r.json()["name"] == "改名组织"
    assert any(o["id"] == oid for o in env.client.get("/api/admin/organizations").json())

    # 非 site_admin → 403
    env.state["user"] = SimpleNamespace(id="u2", role="user", status="approved", organization_id=None)
    assert env.client.get("/api/admin/organizations").status_code == 403
    assert env.client.post("/api/admin/organizations", json={"name": "越权"}).status_code == 403
    env.state["user"] = SimpleNamespace(id="admin-1", role="site_admin", status="approved", organization_id=None)

    assert env.client.delete(f"/api/admin/organizations/{oid}").status_code == 200
    assert all(o["id"] != oid for o in env.client.get("/api/admin/organizations").json())
