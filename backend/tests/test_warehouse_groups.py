"""R7：仓库分组（warehouse_groups）API 与轻量迁移测试。

覆盖：
  - 动态路由不冲突：GET /api/warehouses/groups 不被 /{warehouse_id} 吃掉
  - 访客可读、按 sort_order, name 排序、带 warehouseCount
  - 创建/更新/删除分组（仅 admin）；非 admin 403
  - 删除分组 → 该组仓库 group_id 置 NULL（未分组），绝不删仓库
  - WarehouseCreate / WarehouseUpdate group_id 校验（不存在 400；null/空 → 未分组）
  - warehouse_groups 表轻量重建迁移幂等（organization_id nullable + sort_order/description）
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

_BACKEND_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(_BACKEND_SRC))

from vmtools_next.api.deps import get_current_user, get_db, get_optional_user  # noqa: E402
from vmtools_next.api.routers import warehouse as warehouse_router  # noqa: E402
from vmtools_next.data.db import Base  # noqa: E402
from vmtools_next.data.models import mcc_remote  # noqa: E402,F401
from vmtools_next.data.models.auth import WarehouseGroupModel  # noqa: E402
from vmtools_next.data.models.warehouse import WarehouseModel  # noqa: E402


class Env:
    def __init__(self, client, state, SessionLocal, engine):
        self.client = client
        self.state = state
        self.SessionLocal = SessionLocal
        self.engine = engine

    def as_admin(self):
        self.state["user"] = SimpleNamespace(id="admin-1", role="site_admin", status="approved", organization_id=None)

    def as_user(self):
        self.state["user"] = SimpleNamespace(id="user-1", role="user", status="approved", organization_id=None)

    def as_guest(self):
        self.state["user"] = None


@pytest.fixture()
def env():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    app = FastAPI()
    app.include_router(warehouse_router.router)

    def _override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    state = {"user": None}

    def _current():
        if state["user"] is None:
            raise HTTPException(status_code=401, detail="unauthorized")
        return state["user"]

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _current
    app.dependency_overrides[get_optional_user] = lambda: state["user"]

    client = TestClient(app)
    yield Env(client, state, SessionLocal, engine)
    engine.dispose()


def _add_group(env: Env, gid: str, name: str, sort_order: int = 0, description: str = "") -> None:
    db = env.SessionLocal()
    try:
        db.add(WarehouseGroupModel(id=gid, name=name, sort_order=sort_order, description=description))
        db.commit()
    finally:
        db.close()


def _add_warehouse(env: Env, wid: str, group_id: str | None = None) -> None:
    db = env.SessionLocal()
    try:
        db.add(WarehouseModel(warehouse_id=wid, name=wid, group_id=group_id, logistics_enabled=False))
        db.commit()
    finally:
        db.close()


def test_groups_route_not_eaten_by_warehouse_id_route(env: Env):
    """GET /api/warehouses/groups 必须命中分组列表，不是 /{warehouse_id} 的 404。"""
    _add_group(env, "g-route", "路由组", 0)
    env.as_guest()
    r = env.client.get("/api/warehouses/groups")
    assert r.status_code == 200, r.text
    assert isinstance(r.json(), list)
    assert r.json()[0]["id"] == "g-route"

    # 动态路由仍正常（不存在的 warehouse 依旧 404）
    assert env.client.get("/api/warehouses/no-such-warehouse").status_code == 404


def test_group_list_sorted_and_counts(env: Env):
    _add_group(env, "g-b", "B组", 20)
    _add_group(env, "g-a", "A组", 10)
    _add_group(env, "g-c", "A组2", 10)
    _add_warehouse(env, "w1", "g-a")
    _add_warehouse(env, "w2", "g-a")
    _add_warehouse(env, "w3", "g-b")
    _add_warehouse(env, "w4", None)

    env.as_guest()
    data = env.client.get("/api/warehouses/groups").json()
    assert [g["id"] for g in data] == ["g-a", "g-c", "g-b"]  # sort_order, name
    by_id = {g["id"]: g for g in data}
    assert by_id["g-a"]["warehouse_count"] == 2
    assert by_id["g-a"]["warehouseCount"] == 2
    assert by_id["g-b"]["warehouse_count"] == 1
    assert by_id["g-c"]["warehouse_count"] == 0
    assert set(by_id["g-a"].keys()) >= {"id", "name", "description", "sort_order", "warehouse_count"}


def test_group_crud_requires_admin(env: Env):
    env.as_guest()
    assert env.client.post("/api/warehouses/groups", json={"name": "x"}).status_code == 401
    env.as_user()
    assert env.client.post("/api/warehouses/groups", json={"name": "x"}).status_code == 403
    assert env.client.put("/api/warehouses/groups/x", json={"name": "y"}).status_code == 403
    assert env.client.delete("/api/warehouses/groups/x").status_code == 403

    env.as_admin()
    r = env.client.post("/api/warehouses/groups", json={"name": "新组", "description": "说明", "sort_order": 7})
    assert r.status_code == 200, r.text
    gid = r.json()["id"]
    assert r.json()["sort_order"] == 7 and r.json()["description"] == "说明"

    r = env.client.put(f"/api/warehouses/groups/{gid}", json={"name": "改名组", "sort_order": 1})
    assert r.status_code == 200 and r.json()["name"] == "改名组" and r.json()["sort_order"] == 1

    assert env.client.delete(f"/api/warehouses/groups/{gid}").status_code == 200
    assert all(g["id"] != gid for g in env.client.get("/api/warehouses/groups").json())


def test_delete_group_keeps_warehouses_and_marks_ungrouped(env: Env):
    _add_group(env, "g-del", "待删组", 0)
    _add_warehouse(env, "w-keep1", "g-del")
    _add_warehouse(env, "w-keep2", "g-del")
    env.as_admin()

    r = env.client.delete("/api/warehouses/groups/g-del")
    assert r.status_code == 200
    assert r.json()["affected_warehouses"] == 2

    db = env.SessionLocal()
    try:
        assert db.query(WarehouseGroupModel).filter(WarehouseGroupModel.id == "g-del").first() is None
        wh1 = db.query(WarehouseModel).filter(WarehouseModel.warehouse_id == "w-keep1").first()
        wh2 = db.query(WarehouseModel).filter(WarehouseModel.warehouse_id == "w-keep2").first()
        assert wh1 is not None and wh2 is not None
        assert wh1.group_id is None and wh2.group_id is None
    finally:
        db.close()

    # 未分组筛选：warehouse list 里 group_id 为 null
    env.as_guest()
    whs = env.client.get("/api/warehouses").json()
    assert {w["warehouse_id"] for w in whs} == {"w-keep1", "w-keep2"}
    assert all(w["group_id"] is None for w in whs)


def test_warehouse_group_id_validation(env: Env):
    _add_group(env, "g-ok", "可用组", 0)
    env.as_user()

    # create 不存在分组 → 400
    r = env.client.post("/api/warehouses", json={"name": "w", "group_id": "no-such"})
    assert r.status_code == 400
    # create 合法分组
    r = env.client.post("/api/warehouses", json={"name": "w-valid", "group_id": "g-ok"})
    assert r.status_code == 200
    wid = r.json()["warehouse_id"]
    assert r.json()["group_id"] == "g-ok"

    # update 到不存在的分组 → 400
    env.as_admin()
    assert env.client.put(f"/api/warehouses/{wid}", json={"group_id": "no-such"}).status_code == 400

    # 显式 null 移回未分组
    r = env.client.put(f"/api/warehouses/{wid}", json={"group_id": None})
    assert r.status_code == 200 and r.json()["group_id"] is None
    # 未提供 group_id 不应改动（先设回回来）
    env.client.put(f"/api/warehouses/{wid}", json={"group_id": "g-ok"})
    r = env.client.put(f"/api/warehouses/{wid}", json={"name": "改名"})
    assert r.status_code == 200 and r.json()["group_id"] == "g-ok"
    # 空字符串视同未分组
    r = env.client.put(f"/api/warehouses/{wid}", json={"group_id": ""})
    assert r.status_code == 200 and r.json()["group_id"] is None

    # create 空 group_id → 未分组
    r = env.client.post("/api/warehouses", json={"name": "w-empty", "group_id": ""})
    assert r.status_code == 200 and r.json()["group_id"] is None


def test_lightweight_migration_rebuild_is_idempotent(tmp_path, monkeypatch):
    """旧 warehouse_groups 表（organization_id NOT NULL 无新列）→ 安全重建，重复执行不丢数据。"""
    import vmtools_next.data.db as dbmod

    db_path = tmp_path / "mig.db"
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(bind=engine)

    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE warehouse_groups")
        conn.exec_driver_sql(
            "CREATE TABLE warehouse_groups ("
            " id VARCHAR NOT NULL, name VARCHAR NOT NULL, organization_id VARCHAR NOT NULL,"
            " created_at DATETIME, PRIMARY KEY (id),"
            " FOREIGN KEY(organization_id) REFERENCES organizations (id))"
        )
        conn.exec_driver_sql(
            "INSERT INTO warehouse_groups (id, name, organization_id, created_at) "
            "VALUES ('old-g', '老分组', 'old-org', '2026-01-01 00:00:00')"
        )

    monkeypatch.setattr(dbmod, "_DATABASE_URL", f"sqlite:///{db_path}")
    dbmod._run_lightweight_migrations(engine)

    with engine.connect() as conn:
        cols = {row[1]: row for row in conn.execute(text("PRAGMA table_info(warehouse_groups)")).fetchall()}
        assert "sort_order" in cols and "description" in cols
        assert int(cols["organization_id"][3] or 0) == 0  # nullable
        row = conn.execute(text(
            "SELECT name, organization_id, sort_order FROM warehouse_groups WHERE id='old-g'"
        )).fetchone()
        assert row[0] == "老分组" and row[1] == "old-org" and int(row[2] or 0) == 0
        idx = conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='warehouse_groups'"
        )).fetchall()
        assert any("organization_id" in (r[0] or "") for r in idx)

    # 第二次执行：不报错、数据仍在（幂等）
    dbmod._run_lightweight_migrations(engine)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM warehouse_groups")).scalar() == 1
        cols2 = {row[1] for row in conn.execute(text("PRAGMA table_info(warehouse_groups)")).fetchall()}
        assert {"sort_order", "description"} <= cols2

    engine.dispose()
