"""APP 自更新检查（v0.9.0）路由测试：零数据库、零副作用。

覆盖：
- 未配置任何元数据 → 200 且 has_update=false（安全默认，不报错）
- 配置最新版本 > 当前 → has_update=true，字段原样返回
- current_version_code 相等时 has_update=false
- 坏环境变量（版本号非数字）不抛异常，降级无更新
- 读取配置来源（mock config.app_update）
"""
from __future__ import annotations

import os
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from vmtools_next.api.routers import app_update as app_update_module

ENV_KEYS = [
    "VMT_APP_UPDATE_LATEST_VERSION",
    "VMT_APP_UPDATE_LATEST_VERSION_CODE",
    "VMT_APP_UPDATE_DOWNLOAD_URL",
    "VMT_APP_UPDATE_SHA256",
    "VMT_APP_UPDATE_RELEASE_NOTES",
    "VMT_APP_UPDATE_FORCE",
]


class AppUpdateCheckTest(unittest.TestCase):
    def setUp(self):
        self._saved_env = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        self._cfg_patch = mock.patch.object(app_update_module, "_read_config", return_value=None)
        self._cfg_patch.start()
        self.app = FastAPI()
        self.app.include_router(app_update_module.router)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self._cfg_patch.stop()
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_default_is_no_update(self):
        r = self.client.get("/api/app/update/check", params={"current_version": "0.8.0", "current_version_code": 12})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertFalse(body["has_update"])
        self.assertEqual(body["latest_version"], "")

    def test_configured_newer_version_is_update(self):
        os.environ["VMT_APP_UPDATE_LATEST_VERSION"] = "0.9.0"
        os.environ["VMT_APP_UPDATE_LATEST_VERSION_CODE"] = "13"
        os.environ["VMT_APP_UPDATE_DOWNLOAD_URL"] = "https://example.com/vmtools-0.9.0.apk"
        os.environ["VMT_APP_UPDATE_SHA256"] = "A" * 64
        os.environ["VMT_APP_UPDATE_RELEASE_NOTES"] = "系统监控 + 仓库 CRUD"
        os.environ["VMT_APP_UPDATE_FORCE"] = "1"
        r = self.client.get("/api/app/update/check", params={"current_version": "0.8.0", "current_version_code": 12})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["has_update"])
        self.assertEqual(body["latest_version"], "0.9.0")
        self.assertEqual(body["latest_version_code"], 13)
        self.assertEqual(body["download_url"], "https://example.com/vmtools-0.9.0.apk")
        self.assertEqual(body["sha256"], "a" * 64)
        self.assertEqual(body["release_notes"], "系统监控 + 仓库 CRUD")
        self.assertTrue(body["force"])

    def test_same_version_not_update(self):
        os.environ["VMT_APP_UPDATE_LATEST_VERSION"] = "0.8.0"
        os.environ["VMT_APP_UPDATE_LATEST_VERSION_CODE"] = "12"
        r = self.client.get("/api/app/update/check", params={"current_version": "0.8.0", "current_version_code": 12})
        body = r.json()
        self.assertFalse(body["has_update"])

    def test_bad_env_does_not_raise(self):
        os.environ["VMT_APP_UPDATE_LATEST_VERSION"] = "not-a-version"
        os.environ["VMT_APP_UPDATE_LATEST_VERSION_CODE"] = "abc"
        r = self.client.get("/api/app/update/check")
        self.assertEqual(r.status_code, 200)
        self.assertIn("has_update", r.json())

    def test_reads_config_app_update_section(self):
        class _Cfg:
            latest_version = "0.9.0"
            latest_version_code = "13"
            download_url = "https://example.com/a.apk"
            sha256 = ""
            release_notes = ""
            force = "0"

        self._cfg_patch.stop()
        with mock.patch.object(app_update_module, "_read_config", return_value=_Cfg()):
            r = self.client.get("/api/app/update/check", params={"current_version": "0.8.0", "current_version_code": 12})
            self.assertTrue(r.json()["has_update"])
            self.assertEqual(r.json()["latest_version"], "0.9.0")
        self._cfg_patch.start()


if __name__ == "__main__":
    unittest.main()
