"""Mod 设置多设备同步（R10）HTTP 级测试。

用真实 SQLite + ``fastapi.testclient.TestClient`` 跑完整依赖链（get_principal 读真实
FashionIdentity / users 表，get_db 换成本地临时库），覆盖：

- 未绑定网站账号 → 403 account_not_linked（GET/PUT 都拒绝）
- 账号隔离（A 的设置不会影响 B）
- 正常 GET 默认值 / PUT 保存 / GET 回读
- schemaVersion 更新
- 乐观锁 409 且 detail.latest 带云端最新版本
- 超体积 413 settings_too_large / 请求体过大 413 request_too_large
- 嵌套深度 / 非 dict 结构校验
- 敏感键黑名单（且不误伤 secretary）
- 未知字段保留
- PUT 限流 429 + Retry-After
- 并发冲突：多个线程同 baseVersion 只有一个能成功，其余 409
"""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
import uuid as uuid_lib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.api import deps
from vmtools_next.api.routers import mod_settings as mod_settings_router
from vmtools_next.config import get_config
from vmtools_next.core import fashion_auth
from vmtools_next.data.db import Base
from vmtools_next.data.models.auth import UserModel
from vmtools_next.data.models.fashion import FashionIdentityModel

TEST_SECRET_KEY = "0123456789abcdef" * 4
PATH = "/api/mod/settings"


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = self._tmp.name
        self._env_patcher = mock.patch.dict(
            os.environ, {"VMT_SERVER__SECRET_KEY": TEST_SECRET_KEY}
        )
        self._env_patcher.start()
        get_config.cache_clear()
        mod_settings_router._PUT_HITS.clear()

        self.engine = create_engine(
            f"sqlite:///{os.path.join(self.tmpdir, 'test.db')}",
            connect_args={"check_same_thread": False, "timeout": 30},
            future=True,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)

        self.app = FastAPI()
        self.app.include_router(mod_settings_router.router)

        def _get_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        self.app.dependency_overrides[deps.get_db] = _get_db
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self._env_patcher.stop()
        get_config.cache_clear()
        mod_settings_router._PUT_HITS.clear()
        self._tmp.cleanup()

    # ── 夹具 ────────────────────────────────────────────────────────────
    def _new_user(self, status: str = "approved") -> str:
        uid = str(uuid_lib.uuid4())
        db = self.Session()
        try:
            db.add(
                UserModel(
                    id=uid,
                    game_id=f"user-{uid[:8]}",
                    password_hash="x",
                    display_name=uid[:8],
                    role="user",
                    status=status,
                )
            )
            db.commit()
        finally:
            db.close()
        return uid

    def _new_identity(self, user_id: str | None = None) -> tuple[str, str, str]:
        """建一条 FashionIdentity（可绑定 user_id）并签发 fashion token。"""
        identity_id = str(uuid_lib.uuid4())
        mc_uuid = str(uuid_lib.uuid4())
        now = datetime.now(timezone.utc)
        db = self.Session()
        try:
            db.add(
                FashionIdentityModel(
                    id=identity_id,
                    mc_uuid=mc_uuid,
                    mc_name="Steve",
                    auth_type="mojang",
                    auth_server="",
                    user_id=user_id,
                    created_at=now,
                    verified_at=now,
                    last_seen_at=now,
                )
            )
            db.commit()
        finally:
            db.close()
        token, _ttl = fashion_auth.issue_token(identity_id, mc_uuid=mc_uuid, mc_name="Steve")
        return identity_id, mc_uuid, token

    def _linked(self) -> dict:
        """建一个已绑定网站账号的身份，返回 uid/mc_uuid/token。"""
        uid = self._new_user()
        identity_id, mc_uuid, token = self._new_identity(uid)
        return {"user_id": uid, "identity_id": identity_id, "mc_uuid": mc_uuid, "token": token}

    def _unlinked(self) -> dict:
        identity_id, mc_uuid, token = self._new_identity(None)
        return {"identity_id": identity_id, "mc_uuid": mc_uuid, "token": token}

    def _headers(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}"}

    def _get(self, token: str):
        return self.client.get(PATH, headers=self._headers(token))

    def _put(self, token: str, payload: dict):
        return self.client.put(PATH, json=payload, headers=self._headers(token))


class TestModSettingsAuth(_Base):
    def test_missing_token_is_401(self):
        self.assertEqual(self.client.get(PATH).status_code, 401)
        self.assertEqual(self.client.put(PATH, json={"baseVersion": 0, "schemaVersion": 0, "settings": {}}).status_code, 401)

    def test_unlinked_account_get_is_403_account_not_linked(self):
        p = self._unlinked()
        r = self._get(p["token"])
        self.assertEqual(r.status_code, 403, r.text)
        detail = r.json()["detail"]
        self.assertEqual(detail["code"], "account_not_linked")
        self.assertIsInstance(detail["message"], str)
        self.assertIn("绑定", detail["message"])

    def test_unlinked_account_put_is_403_account_not_linked(self):
        p = self._unlinked()
        r = self._put(
            p["token"],
            {"baseVersion": 0, "schemaVersion": 0, "settings": {"a": 1}},
        )
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(r.json()["detail"]["code"], "account_not_linked")

    def test_web_jwt_is_accepted(self):
        """get_principal 的网页 JWT 路径也支持（sub = 用户 id，无 aud）。"""
        import jwt

        uid = self._new_user()
        token = jwt.encode(
            {"sub": uid, "exp": int(time.time()) + 300},
            TEST_SECRET_KEY,
            algorithm="HS256",
        )
        r = self._get(token)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["version"], 0)


class TestModSettingsHappyPath(_Base):
    def test_get_without_record_returns_defaults(self):
        p = self._linked()
        r = self._get(p["token"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(
            r.json(),
            {
                "schemaVersion": 0,
                "version": 0,
                "settings": {},
                "updatedAt": None,
                "updatedByMcUuid": "",
            },
        )

    def test_put_then_get_roundtrip(self):
        p = self._linked()
        payload = {"baseVersion": 0, "schemaVersion": 3, "settings": {"ui": {"theme": "dark"}}}
        r = self._put(p["token"], payload)
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["version"], 1)
        self.assertEqual(body["schemaVersion"], 3)
        self.assertEqual(body["settings"], {"ui": {"theme": "dark"}})
        self.assertEqual(body["updatedByMcUuid"], p["mc_uuid"])
        self.assertTrue(body["updatedAt"])
        self.assertEqual(self._get(p["token"]).json(), body)

    def test_unknown_fields_are_preserved(self):
        p = self._linked()
        settings = {
            "x_unknown": "keep",
            "nested": {"x_future_field": [1, 2, {"deep": True}]},
        }
        r = self._put(p["token"], {"baseVersion": 0, "schemaVersion": 1, "settings": settings})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._get(p["token"]).json()["settings"], settings)

    def test_schema_version_updates(self):
        p = self._linked()
        r1 = self._put(p["token"], {"baseVersion": 0, "schemaVersion": 1, "settings": {"a": 1}})
        self.assertEqual(r1.status_code, 200, r1.text)
        self.assertEqual(r1.json()["schemaVersion"], 1)
        r2 = self._put(p["token"], {"baseVersion": 1, "schemaVersion": 2, "settings": {"a": 2}})
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(r2.json()["schemaVersion"], 2)
        self.assertEqual(r2.json()["version"], 2)
        self.assertEqual(self._get(p["token"]).json()["schemaVersion"], 2)

    def test_account_isolation(self):
        a = self._linked()
        b = self._linked()
        self._put(a["token"], {"baseVersion": 0, "schemaVersion": 1, "settings": {"who": "A"}})
        # B 没有记录，不应读到 A 的设置
        self.assertEqual(self._get(b["token"]).json()["settings"], {})
        self.assertEqual(self._get(b["token"]).json()["version"], 0)
        self._put(b["token"], {"baseVersion": 0, "schemaVersion": 1, "settings": {"who": "B"}})
        self.assertEqual(self._get(a["token"]).json()["settings"], {"who": "A"})
        self.assertEqual(self._get(b["token"]).json()["settings"], {"who": "B"})


class TestModSettingsVersionConflict(_Base):
    def test_stale_base_version_returns_409_with_latest(self):
        p = self._linked()
        old = {"baseVersion": 0, "schemaVersion": 2, "settings": {"theme": "dark"}}
        first = self._put(p["token"], old)
        self.assertEqual(first.status_code, 200, first.text)

        conflict = self._put(
            p["token"], {"baseVersion": 0, "schemaVersion": 9, "settings": {"theme": "light"}}
        )
        self.assertEqual(conflict.status_code, 409, conflict.text)
        detail = conflict.json()["detail"]
        self.assertEqual(detail["code"], "version_conflict")
        latest = detail["latest"]
        self.assertEqual(latest["version"], 1)
        self.assertEqual(latest["schemaVersion"], 2)
        self.assertEqual(latest["settings"], {"theme": "dark"})
        self.assertEqual(latest["updatedAt"], first.json()["updatedAt"])
        self.assertEqual(latest["updatedByMcUuid"], p["mc_uuid"])
        # 冲突不能覆盖原数据
        self.assertEqual(self._get(p["token"]).json()["settings"], {"theme": "dark"})

        # 用最新版本重试成功 → version 2
        retry = self._put(
            p["token"], {"baseVersion": 1, "schemaVersion": 9, "settings": {"theme": "light"}}
        )
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertEqual(retry.json()["version"], 2)

    def test_base_version_ahead_is_also_conflict(self):
        p = self._linked()
        r = self._put(p["token"], {"baseVersion": 5, "schemaVersion": 0, "settings": {}})
        self.assertIn(r.status_code, (409, 400), r.text)
        self.assertEqual(r.json()["detail"]["code"], "version_conflict")
        self.assertEqual(r.json()["detail"]["latest"]["version"], 0)

    def test_concurrent_put_only_one_succeeds(self):
        """多个线程用同一 baseVersion 并发 PUT：只能有一个成功，其余 409。"""
        p = self._linked()
        n = 8
        barrier = threading.Barrier(n)

        def worker(i: int) -> int:
            barrier.wait(timeout=10)
            with TestClient(self.app, raise_server_exceptions=False) as client:
                r = client.put(
                    PATH,
                    json={
                        "baseVersion": 0,
                        "schemaVersion": 1,
                        "settings": {"winner": i},
                    },
                    headers=self._headers(p["token"]),
                )
                return r.status_code

        with ThreadPoolExecutor(max_workers=n) as ex:
            statuses = list(ex.map(worker, range(n)))
        self.assertEqual(statuses.count(200), 1, statuses)
        self.assertEqual(statuses.count(409), n - 1, statuses)
        body = self._get(p["token"]).json()
        self.assertEqual(body["version"], 1)
        self.assertIn("winner", body["settings"])

        # 已有记录（version=1）时再并发一轮 baseVersion=1 → 条件 UPDATE 仍只有一个成功
        barrier2 = threading.Barrier(n)

        def worker2(i: int) -> int:
            barrier2.wait(timeout=10)
            with TestClient(self.app, raise_server_exceptions=False) as client:
                r = client.put(
                    PATH,
                    json={
                        "baseVersion": 1,
                        "schemaVersion": 1,
                        "settings": {"winner2": i},
                    },
                    headers=self._headers(p["token"]),
                )
                return r.status_code

        with ThreadPoolExecutor(max_workers=n) as ex:
            statuses2 = list(ex.map(worker2, range(n)))
        self.assertEqual(statuses2.count(200), 1, statuses2)
        self.assertEqual(statuses2.count(409), n - 1, statuses2)
        self.assertEqual(self._get(p["token"]).json()["version"], 2)


class TestModSettingsValidation(_Base):
    def test_settings_too_large_is_413(self):
        p = self._linked()
        big = {"blob": "x" * 262144}
        r = self._put(p["token"], {"baseVersion": 0, "schemaVersion": 0, "settings": big})
        self.assertEqual(r.status_code, 413, r.text)
        self.assertEqual(r.json()["detail"]["code"], "settings_too_large")
        self.assertEqual(self._get(p["token"]).json()["version"], 0)

    def test_request_body_too_large_is_413(self):
        p = self._linked()
        huge = {"blob": "x" * (1024 * 1024 + 10)}
        r = self._put(p["token"], {"baseVersion": 0, "schemaVersion": 0, "settings": huge})
        self.assertEqual(r.status_code, 413, r.text)
        self.assertIn(r.json()["detail"]["code"], ("request_too_large", "settings_too_large"))

    def test_settings_must_be_dict(self):
        p = self._linked()
        r = self._put(p["token"], {"baseVersion": 0, "schemaVersion": 0, "settings": [1, 2]})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(r.json()["detail"]["code"], "invalid_settings")

    def test_settings_depth_limit(self):
        p = self._linked()
        nested: dict = {}
        cur = nested
        for _ in range(8):  # 根 dict=1 层 → 共 9 层
            cur["a"] = {}
            cur = cur["a"]
        r = self._put(p["token"], {"baseVersion": 0, "schemaVersion": 0, "settings": nested})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(r.json()["detail"]["code"], "settings_too_deep")

    def test_forbidden_setting_keys_rejected(self):
        p = self._linked()
        for key in (
            "token",
            "access_token",
            "accessToken",
            "secret",
            "password",
            "api_base",
            "apiBase",
            "api_url",
            "device_code",
            "deviceCode",
            "cache_path",
            "cachePath",
            "render_distance",
            "renderDistance",
            "fps",
            "window",
        ):
            with self.subTest(key=key):
                r = self._put(
                    p["token"], {"baseVersion": 0, "schemaVersion": 0, "settings": {key: "x"}}
                )
                self.assertEqual(r.status_code, 400, r.text)
                self.assertEqual(r.json()["detail"]["code"], "forbidden_setting_key")
        # 未写入任何一条
        self.assertEqual(self._get(p["token"]).json()["version"], 0)

    def test_secretary_is_not_a_false_positive(self):
        p = self._linked()
        r = self._put(
            p["token"],
            {"baseVersion": 0, "schemaVersion": 0, "settings": {"secretary": {"name": "小王"}}},
        )
        self.assertEqual(r.status_code, 200, r.text)

    def test_rate_limit_returns_429_with_retry_after(self):
        p = self._linked()
        with mock.patch.dict(
            os.environ, {"VMT_MOD_SETTINGS__PUT_RATE_LIMIT": "2"}
        ):
            get_config.cache_clear()
            r1 = self._put(p["token"], {"baseVersion": 0, "schemaVersion": 0, "settings": {"n": 1}})
            self.assertEqual(r1.status_code, 200, r1.text)
            r2 = self._put(p["token"], {"baseVersion": 1, "schemaVersion": 0, "settings": {"n": 2}})
            self.assertEqual(r2.status_code, 200, r2.text)
            r3 = self._put(p["token"], {"baseVersion": 2, "schemaVersion": 0, "settings": {"n": 3}})
            self.assertEqual(r3.status_code, 429, r3.text)
            self.assertEqual(r3.json()["detail"]["code"], "rate_limited")
            self.assertIn("retry-after", {k.lower() for k in r3.headers})
            self.assertGreater(int(r3.headers["retry-after"]), 0)
        get_config.cache_clear()


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
