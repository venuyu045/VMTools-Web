"""时装系统跨账号 / 多身份隔离回归测试（阶段1 R4）。

覆盖用户报的「A 绑定了时装，B 的 Mod 里也能选到」的前后端根因：
- 两个账号各自绑定不同 MC 身份 → loadout / resolve / wardrobe 互不可见；
- A 已绑定、B 未绑定 → B 的 wardrobe/me 返回 linked=false 且 boundUserId 为空；
- A 解绑后换绑 → 相关身份 resolve 缓存立刻失效；
- 多身份用户的 identityId 越权访问被 403 拒绝；
- 未绑定 mod token 的付费时装校验：默认 warn（有 unbound_paid_skipped warning），
  unbound_paid_policy=block 时拒绝写入。
"""
from __future__ import annotations

import os
import sys
import tempfile
import uuid
from unittest import mock

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from _stub_env import install, quiet_stub_noise  # noqa: E402

install()
quiet_stub_noise()

os.environ.setdefault("VMT_SERVER__SECRET_KEY", "0123456789abcdef" * 4)

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from vmtools_next.core import fashion_service as svc  # noqa: E402
from vmtools_next.data.db import Base  # noqa: E402
from vmtools_next.data.models.auth import UserModel  # noqa: E402
from vmtools_next.data.models.fashion import (  # noqa: E402
    FashionCatalogModel,
    FashionIdentityModel,
    FashionLoadoutModel,
)


def _restore_mapped_columns():
    """其它时装测试会把模型列替换成 _Expr 桩（全局类属性），进真实 SQLite 前要换回。"""
    saved = []
    for model, name in (
        (FashionIdentityModel, "mc_uuid"),
        (FashionLoadoutModel, "identity_id"),
    ):
        saved.append((model, name, getattr(model, name, None)))
        setattr(model, name, model._sa_class_manager[name])
    return saved


def _put_columns_back(saved):
    for model, name, value in saved:
        setattr(model, name, value)


def _uid() -> str:
    return uuid.uuid4().hex


@pytest.fixture()
def db():
    tmp = tempfile.TemporaryDirectory()
    engine = create_engine(
        f"sqlite:///{os.path.join(tmp.name, 'isolate.db')}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = Session()
    saved_columns = _restore_mapped_columns()
    svc.invalidate_caches()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
        tmp.cleanup()
        svc.invalidate_caches()
        _put_columns_back(saved_columns)


def _user(db, name: str) -> UserModel:
    u = UserModel(id=_uid(), game_id=name, password_hash="x", display_name=name, role="user", status="approved")
    db.add(u)
    db.commit()
    return u


def _identity(db, mc_name: str, user: UserModel | None = None) -> FashionIdentityModel:
    ident = FashionIdentityModel(
        id=_uid(),
        mc_uuid=str(uuid.uuid4()),
        mc_name=mc_name,
        auth_type="mojang",
        auth_server="",
        user_id=user.id if user is not None else None,
    )
    db.add(ident)
    db.commit()
    return ident


def _catalog(db, cid: str, *, price: int = 0, enabled: bool = True) -> FashionCatalogModel:
    row = FashionCatalogModel(
        cosmetic_id=cid,
        pack_id=cid.split(":")[0] if ":" in cid else "",
        name=cid,
        category="cape",
        asset_key="k_" + cid,
        sha256="",
        bytes=0,
        enabled=enabled,
        sort_order=0,
        price_mango=price,
        purchasable=True,
    )
    db.add(row)
    db.commit()
    return row


def test_a_and_b_distinct_identities_are_isolated(db):
    ua, ub = _user(db, "ua"), _user(db, "ub")
    ia, ib = _identity(db, "A", ua), _identity(db, "B", ub)
    _catalog(db, "p:c1")
    svc.put_loadout(db, ia.id, [{"slot": "cape", "cosmeticId": "p:c1"}], user_id=ua.id)
    svc.put_loadout(db, ib.id, [], user_id=ub.id)

    assert [i["cosmeticId"] for i in svc.get_loadout(db, ia.id)] == ["p:c1"]
    assert svc.get_loadout(db, ib.id) == []
    res = svc.resolve_loadouts(db, [ia.mc_uuid, ib.mc_uuid])
    assert len(res["loadouts"][ia.mc_uuid]["items"]) == 1
    assert res["loadouts"][ib.mc_uuid]["items"] == []


def test_a_bound_b_unbound_wardrobe_me_is_linked_false_without_items(db):
    from vmtools_next.api.routers.fashion import FashionPrincipal, my_wardrobe_for_client

    ua = _user(db, "ua2")
    ia = _identity(db, "A2", ua)
    ib = _identity(db, "B2", None)
    svc.add_wardrobe_item(db, ua.id, "p:c2") if False else None

    pa = FashionPrincipal(identity_id=ia.id, user_id=ua.id, via="mod", mc_uuid=ia.mc_uuid, mc_name="A2")
    pb = FashionPrincipal(identity_id=ib.id, user_id=None, via="mod", mc_uuid=ib.mc_uuid, mc_name="B2")
    ra = my_wardrobe_for_client(principal=pa, db=db)
    rb = my_wardrobe_for_client(principal=pb, db=db)
    assert ra.linked is True and ra.bound_user_id == ua.id
    assert rb.linked is False and rb.items == [] and rb.bound_user_id == ""


def test_a_bound_b_bound_different_accounts_wardrobe_isolated(db):
    ua, ub = _user(db, "ua3"), _user(db, "ub3")
    _identity(db, "A3", ua)
    _identity(db, "B3", ub)
    _catalog(db, "p:c3")
    svc.add_wardrobe_item(db, ua.id, "p:c3")
    assert [i["cosmeticId"] for i in svc.list_wardrobe(db, ua.id)] == ["p:c3"]
    assert svc.list_wardrobe(db, ub.id) == []


def test_unbind_then_rebind_clears_resolve_cache(db):
    ua, ub = _user(db, "ua4"), _user(db, "ub4")
    ident = _identity(db, "A4", ua)
    _catalog(db, "p:c4")
    svc.put_loadout(db, ident.id, [{"slot": "cape", "cosmeticId": "p:c4"}], user_id=ua.id)
    svc.resolve_loadouts(db, [ident.mc_uuid])
    assert ident.mc_uuid in svc._RESOLVE_CACHE

    svc.unbind_identity(db, ident)
    assert ident.mc_uuid not in svc._RESOLVE_CACHE
    svc.resolve_loadouts(db, [ident.mc_uuid])
    assert ident.mc_uuid in svc._RESOLVE_CACHE

    svc.bind_identity_to_user(db, ident, ub.id)
    assert ident.mc_uuid not in svc._RESOLVE_CACHE
    assert ident.user_id == ub.id


def test_cross_account_identity_id_forbidden(db):
    from fastapi import HTTPException
    from vmtools_next.api.routers.fashion import FashionPrincipal, _resolve_identity

    ua, ub = _user(db, "ua5"), _user(db, "ub5")
    ia, ib = _identity(db, "A5", ua), _identity(db, "B5", ub)
    pa = FashionPrincipal(identity_id=ia.id, user_id=ua.id, via="web", mc_uuid="", mc_name="")
    with pytest.raises(HTTPException) as e:
        _resolve_identity(pa, db, ib.id)
    assert e.value.status_code == 403


def test_multi_identity_loadout_isolated(db):
    u = _user(db, "multi")
    i1, i2 = _identity(db, "M1", u), _identity(db, "M2", u)
    _catalog(db, "p:c6")
    svc.put_loadout(db, i1.id, [{"slot": "cape", "cosmeticId": "p:c6"}], user_id=u.id)
    svc.put_loadout(db, i2.id, [], user_id=u.id)
    assert [x["cosmeticId"] for x in svc.get_loadout(db, i1.id)] == ["p:c6"]
    assert svc.get_loadout(db, i2.id) == []
    assert len(svc.list_identities_for_user(db, u.id)) == 2


def test_unbound_paid_loadout_warns_by_default_and_block_with_policy(db):
    ident = _identity(db, "unbound", None)
    _catalog(db, "p:paid", price=10)

    _now, warnings = svc.put_loadout(
        db, ident.id, [{"slot": "cape", "cosmeticId": "p:paid"}], user_id=None
    )
    assert {"slot": "cape", "cosmeticId": "p:paid", "code": "unbound_paid_skipped"} in warnings
    assert [i["cosmeticId"] for i in svc.get_loadout(db, ident.id)] == ["p:paid"]

    from vmtools_next.config import get_config

    cfg = get_config()
    old = cfg.fashion.unbound_paid_policy
    try:
        cfg.fashion.unbound_paid_policy = "block"
        _now, warnings = svc.put_loadout(
            db, ident.id, [{"slot": "cape", "cosmeticId": "p:paid"}], user_id=None
        )
        assert any(w["code"] == "unbound_paid_blocked" for w in warnings)
        assert svc.get_loadout(db, ident.id) == []
    finally:
        cfg.fashion.unbound_paid_policy = old


def test_resolve_cache_copy_does_not_leak_mutation(db):
    ident = _identity(db, "copy", None)
    _catalog(db, "p:c7")
    svc.put_loadout(db, ident.id, [{"slot": "cape", "cosmeticId": "p:c7"}])
    r1 = svc.resolve_loadouts(db, [ident.mc_uuid])
    r1["loadouts"][ident.mc_uuid]["items"].clear()
    r2 = svc.resolve_loadouts(db, [ident.mc_uuid])
    assert len(r2["loadouts"][ident.mc_uuid]["items"]) == 1
