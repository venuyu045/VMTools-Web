"""APP 自更新检查（v0.9.0）——只读、默认无更新、绝不抛错。

prefix: ``/api/app/update``

只有一个只读端点：``GET /api/app/update/check``。
最新版本元数据从环境变量读取（最优先），其次尝试 ``config.app_update`` 配置段；
什么都没配就是「无更新」的安全默认值，不要求数据库、不写任何状态。

环境变量（均可缺省）：
- ``VMT_APP_UPDATE_LATEST_VERSION``       最新版本名，如 ``0.9.0``
- ``VMT_APP_UPDATE_LATEST_VERSION_CODE``  最新 versionCode（整数），如 ``13``
- ``VMT_APP_UPDATE_DOWNLOAD_URL``         APK 下载地址
- ``VMT_APP_UPDATE_SHA256``               APK 的 sha256（可选）
- ``VMT_APP_UPDATE_RELEASE_NOTES``        更新说明（可选）
- ``VMT_APP_UPDATE_FORCE``                ``1/true`` 表示强制更新（可选）
"""
from __future__ import annotations

import os

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(prefix="/api/app/update", tags=["app-update"])


class AppUpdateCheckResponse(BaseModel):
    has_update: bool = False
    latest_version: str = ""
    latest_version_code: int = 0
    download_url: str = ""
    sha256: str = ""
    release_notes: str = ""
    force: bool = False


def _clean_str(raw) -> str:
    if raw is None:
        return ""
    try:
        return str(raw).strip()
    except Exception:
        return ""


def _read_config() -> object | None:
    try:
        from vmtools_next.config import get_config

        return getattr(get_config(), "app_update", None)
    except Exception:
        return None


def _setting(env_name: str, attr_name: str, default: str = "") -> str:
    """优先环境变量，其次 config.app_update.<attr>，最后 default。"""
    value = os.environ.get(env_name)
    if value is not None and str(value).strip() != "":
        return _clean_str(value)
    cfg = _read_config()
    if cfg is not None:
        try:
            return _clean_str(getattr(cfg, attr_name, "")) or default
        except Exception:
            pass
    return default


def _to_int(raw: str, default: int = 0) -> int:
    try:
        return int(str(raw).strip() or default)
    except Exception:
        return default


def _to_bool(raw: str) -> bool:
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def _version_tuple(value: str) -> tuple[int, ...]:
    parts: list[int] = []
    for part in str(value or "").strip().lstrip("vV").split("."):
        try:
            parts.append(int(part))
        except Exception:
            parts.append(0)
    return tuple(parts) or (0,)


def _version_newer(latest: str, current: str) -> bool:
    a = _version_tuple(latest)
    b = _version_tuple(current)
    length = max(len(a), len(b))
    a = a + (0,) * (length - len(a))
    b = b + (0,) * (length - len(b))
    return a > b


@router.get("/check", response_model=AppUpdateCheckResponse)
def check_app_update(current_version: str = "", current_version_code: int = 0):
    """轻量只读的版本检查：永远 200，默认无更新，绝不因配置缺失而报错。"""
    try:
        latest_version = _setting("VMT_APP_UPDATE_LATEST_VERSION", "latest_version")
        latest_code = _to_int(_setting("VMT_APP_UPDATE_LATEST_VERSION_CODE", "latest_version_code", "0"))
        download_url = _setting("VMT_APP_UPDATE_DOWNLOAD_URL", "download_url")
        sha256 = _setting("VMT_APP_UPDATE_SHA256", "sha256").lower()
        release_notes = _setting("VMT_APP_UPDATE_RELEASE_NOTES", "release_notes")
        force = _to_bool(_setting("VMT_APP_UPDATE_FORCE", "force"))

        if not latest_version and latest_code <= 0:
            return AppUpdateCheckResponse(has_update=False)

        has_update = latest_code > int(current_version_code or 0) or _version_newer(
            latest_version, current_version
        )
        return AppUpdateCheckResponse(
            has_update=bool(has_update),
            latest_version=latest_version,
            latest_version_code=latest_code,
            download_url=download_url,
            sha256=sha256,
            release_notes=release_notes,
            force=force,
        )
    except Exception:
        # 任何异常一律降级成「无更新」，绝不能让客户端因为检查更新崩掉
        return AppUpdateCheckResponse(has_update=False)
