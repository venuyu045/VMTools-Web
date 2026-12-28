"""Mod 设置多设备同步 API（R10）。

客户端 mod 在任意设备上修改的设置，以**网站账号**为归属同步到其它设备：
``mod_user_settings`` 每个 user 一行，``version`` 为乐观锁（每次成功保存 +1）。

路由（prefix ``/api/mod/settings``）::

    GET  /api/mod/settings   读当前账号云端设置；无记录 → version=0/schemaVersion=0/settings={}
    PUT  /api/mod/settings   以 ``baseVersion`` 为基准全量保存；成功 version+1

鉴权：复用 ``vmtools_next.api.routers.fashion.get_principal``（fashion token 或网页
JWT 都接受）。本功能是账号级数据，**必须已绑定网站账号**（principal.user_id
非空），否则 403 ``account_not_linked``。

PUT 的错误码：

- 409 ``version_conflict``：baseVersion 与云端版本不一致（含 ``latest`` 最新数据）
- 413 ``settings_too_large``：settings 序列化后的 UTF-8 字节数 > 256KB
- 413 ``request_too_large``：整个请求体超过上限
- 400 ``forbidden_setting_key``：递归扫到敏感/设备强相关的键
- 400 ``settings_too_deep``：嵌套深度超过 8
- 400 ``invalid_settings``：settings 不是 JSON object 或无法序列化
- 429 ``rate_limited``：同一 user 的 PUT 超过滑动窗口限流（带 Retry-After）
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_db
from vmtools_next.api.routers.fashion import FashionPrincipal, get_principal
from vmtools_next.data.models.mod_settings import ModUserSettingsModel

router = APIRouter(prefix="/api/mod/settings", tags=["mod-settings"])

# settings_json 硬上限：256KB（UTF-8 序列化后的字节数）
MAX_SETTINGS_BYTES = 262144
MAX_SETTINGS_DEPTH = 8
# 整个请求体的硬上限（给 JSON 外壳留余量；防止超大请求体打满内存）
MAX_REQUEST_BYTES = 1024 * 1024
# 每 user 的 PUT 滑动窗口限流默认值（可由 VMT_MOD_SETTINGS__* 覆盖）
PUT_RATE_LIMIT = 60
PUT_RATE_WINDOW_SECONDS = 60.0


class ModSettingsPutRequest(BaseModel):
    """PUT /api/mod/settings 请求体。"""

    baseVersion: int = Field(ge=0)
    schemaVersion: int = Field(ge=0)
    # 刻意用 Any：在路由里统一转成 400 {"code": "invalid_settings"}，
    # 而不是 Pydantic 的 422 列表（客户端需要稳定的 code 判定）。
    settings: Any


class ModSettingsResponse(BaseModel):
    """GET/PUT 统一响应形状（camelCase，与 mod 客户端约定一致）。"""

    schemaVersion: int = 0
    version: int = 0
    settings: dict[str, Any] = Field(default_factory=dict)
    updatedAt: Optional[str] = None
    updatedByMcUuid: str = ""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _get_cfg_int(name: str, default: int) -> int:
    """读 VMT_MOD_SETTINGS__* 配置；配置缺失/配置加载异常时回退默认值。"""
    try:
        from vmtools_next.config import get_config

        value = getattr(getattr(get_config(), "mod_settings", None), name, None)
        if value is not None:
            return int(value)
    except Exception:
        pass
    return default


def _get_cfg_float(name: str, default: float) -> float:
    try:
        from vmtools_next.config import get_config

        value = getattr(getattr(get_config(), "mod_settings", None), name, None)
        if value is not None:
            return float(value)
    except Exception:
        pass
    return default


# ── 限流：每 user 的 PUT 滑动窗口（进程内；threading.Lock 保证读改写原子） ──

_PUT_HITS: dict[str, list[float]] = {}
_PUT_RATE_LOCK = threading.Lock()


def _check_put_rate(user_id: str) -> None:
    limit = max(1, _get_cfg_int("put_rate_limit", PUT_RATE_LIMIT))
    window = max(0.001, _get_cfg_float("put_rate_window_seconds", PUT_RATE_WINDOW_SECONDS))
    now = time.monotonic()
    with _PUT_RATE_LOCK:
        hits = [t for t in _PUT_HITS.get(user_id, []) if now - t < window]
        if len(hits) >= limit:
            retry_after = max(1, int(window - (now - hits[0]) + 0.999))
            raise HTTPException(
                status_code=429,
                detail={"code": "rate_limited", "message": "设置保存过于频繁，请稍后再试"},
                headers={"Retry-After": str(retry_after)},
            )
        hits.append(now)
        _PUT_HITS[user_id] = hits
        if len(_PUT_HITS) > 5000:  # 防内存膨胀：清掉窗口已过期的 key
            for k in [k for k, v in _PUT_HITS.items() if not v or now - v[-1] > window]:
                _PUT_HITS.pop(k, None)


def _check_request_size(request: Request) -> None:
    """请求体总大小上限（Content-Length 快速判断；超限 413）。"""
    try:
        content_length = int(request.headers.get("content-length") or 0)
    except (TypeError, ValueError):
        return
    if content_length > _get_cfg_int("max_request_bytes", MAX_REQUEST_BYTES):
        raise HTTPException(
            status_code=413,
            detail={"code": "request_too_large", "message": "请求体过大（上限 1MB）"},
        )


# ── settings 结构校验 ────────────────────────────────────────────────────

_FORBIDDEN_SINGLE_TOKENS = frozenset(
    {
        "token",
        "tokens",
        "secret",
        "secrets",
        "password",
        "passwords",
        "passwd",
        "fps",
        "window",
    }
)
_FORBIDDEN_COMPOSITES = (
    "api_base",
    "apibase",
    "api_url",
    "apiurl",
    "api_key",
    "apikey",
    "device_code",
    "devicecode",
    "cache_path",
    "cachepath",
    "render_distance",
    "renderdistance",
    "access_key",
    "accesskey",
    "private_key",
    "privatekey",
)
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _key_tokens(key: str) -> list[str]:
    """把 key 拆成小写 token：兼容 snake_case / camelCase / 连字符。"""
    return [p for p in re.split(r"[^a-z0-9]+", _CAMEL_BOUNDARY.sub("_", key).lower()) if p]


def _is_forbidden_key(key: str) -> bool:
    """是否命中敏感/设备强相关键黑名单。

    按 token 边界匹配，避免把 ``secretary`` 这类正常词误伤（它是 secretary，
    不是 secret）。``accessToken`` / ``api_base`` / ``renderDistance`` 都能命中。
    """
    tokens = _key_tokens(key)
    if not tokens:
        return False
    if any(t in _FORBIDDEN_SINGLE_TOKENS for t in tokens):
        return True
    joined = "_".join(tokens)
    compact = "".join(tokens)
    for term in _FORBIDDEN_COMPOSITES:
        if term in joined or term in compact:
            return True
    # 复合词：accessToken 已由 token 命中；mysecret 这类连写也拦（secretary 不会中）
    for t in tokens:
        for single in _FORBIDDEN_SINGLE_TOKENS:
            if len(single) >= 5 and t.endswith(single):
                return True
    return False


def _settings_depth(value: Any) -> int:
    """容器层数：根 dict 算第 1 层；标量 0 层。"""
    max_depth = 0
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        current, depth = stack.pop()
        if isinstance(current, dict):
            max_depth = max(max_depth, depth)
            stack.extend((v, depth + 1) for v in current.values())
        elif isinstance(current, list):
            max_depth = max(max_depth, depth)
            stack.extend((v, depth + 1) for v in current)
    return max_depth


def _find_forbidden_key(value: Any) -> Optional[str]:
    """递归扫描 dict/list 里的 key 名，返回第一个命中的 key。"""
    stack: list[Any] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            for k, v in current.items():
                if isinstance(k, str) and _is_forbidden_key(k):
                    return k
                stack.append(v)
        elif isinstance(current, list):
            stack.extend(current)
    return None


def _validate_settings(settings: Any) -> str:
    """校验并返回要落库的 JSON 字符串（compact UTF-8）。任何非法都抛 HTTPException。"""
    if not isinstance(settings, dict):
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_settings", "message": "settings 必须是 JSON 对象（dict）"},
        )
    try:
        serialized = json.dumps(
            settings, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_settings", "message": "settings 包含非 JSON 值"},
        )
    if len(serialized.encode("utf-8")) > _get_cfg_int("max_settings_bytes", MAX_SETTINGS_BYTES):
        raise HTTPException(
            status_code=413,
            detail={
                "code": "settings_too_large",
                "message": "settings 序列化后超过 256KB 上限",
            },
        )
    if _settings_depth(settings) > _get_cfg_int("max_depth", MAX_SETTINGS_DEPTH):
        raise HTTPException(
            status_code=400,
            detail={"code": "settings_too_deep", "message": "settings 嵌套深度超过 8 层"},
        )
    forbidden = _find_forbidden_key(settings)
    if forbidden is not None:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "forbidden_setting_key",
                "message": f"settings 含有禁止同步的敏感/设备相关键: {forbidden}",
                "key": forbidden,
            },
        )
    return serialized


# ── 响应 / 错误辅助 ────────────────────────────────────────────────────

def _load_settings_json(raw: Optional[str]) -> dict[str, Any]:
    try:
        data = json.loads(raw or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _to_response(row: Optional[ModUserSettingsModel]) -> ModSettingsResponse:
    """行 → 统一响应；无记录 → 默认（version=0, schemaVersion=0, settings={}）。"""
    if row is None:
        return ModSettingsResponse(
            schemaVersion=0,
            version=0,
            settings={},
            updatedAt=None,
            updatedByMcUuid="",
        )
    return ModSettingsResponse(
        schemaVersion=int(row.schema_version or 0),
        version=int(row.version or 0),
        settings=_load_settings_json(row.settings_json),
        updatedAt=_iso(row.updated_at),
        updatedByMcUuid=row.updated_by_mc_uuid or "",
    )


def _version_conflict(row: Optional[ModUserSettingsModel], message: str) -> HTTPException:
    """409 version_conflict，detail.latest 带云端最新整份数据（供客户端合并/选择）。"""
    latest = _to_response(row).model_dump()
    return HTTPException(
        status_code=409,
        detail={"code": "version_conflict", "message": message, "latest": latest},
    )


def _require_linked_user(principal: FashionPrincipal) -> str:
    """本功能必须已绑定网站账号：user_id 为空 → 403 account_not_linked。"""
    user_id = getattr(principal, "user_id", None)
    if not user_id or not str(user_id).strip():
        raise HTTPException(
            status_code=403,
            detail={
                "code": "account_not_linked",
                "message": "请先绑定网站账号后再使用 Mod 设置同步",
            },
        )
    return str(user_id)


# ── 路由 ────────────────────────────────────────────────────────────────

@router.get("", response_model=ModSettingsResponse)
def get_mod_settings(
    principal: FashionPrincipal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> ModSettingsResponse:
    """读当前网站账号的云端设置（无记录 → 默认空设置）。"""
    user_id = _require_linked_user(principal)
    row = db.get(ModUserSettingsModel, user_id)
    return _to_response(row)


@router.put("", response_model=ModSettingsResponse)
def put_mod_settings(
    body: ModSettingsPutRequest,
    request: Request,
    principal: FashionPrincipal = Depends(get_principal),
    db: Session = Depends(get_db),
) -> ModSettingsResponse:
    """全量保存设置（乐观锁）。

    ``baseVersion == 当前 version`` 才保存：version=current+1，记录
    updated_by_mc_uuid=principal.mc_uuid。``baseVersion != 当前 version`` → 409
    ``version_conflict``（detail.latest 带云端最新数据）。
    """
    user_id = _require_linked_user(principal)
    _check_put_rate(user_id)
    _check_request_size(request)
    settings_json = _validate_settings(body.settings)

    now = _utcnow()
    row = db.get(ModUserSettingsModel, user_id)
    current = int(row.version or 0) if row is not None else 0

    if body.baseVersion < current:
        raise _version_conflict(row, "设置已被其他设备更新，请刷新后重试")
    if body.baseVersion > current:
        raise _version_conflict(row, "baseVersion 高于云端当前版本，请刷新后重试")

    if row is None:
        # 首次保存：并发下靠主键唯一约束兜底（只有一个 INSERT 能成功）
        new_row = ModUserSettingsModel(
            user_id=user_id,
            schema_version=int(body.schemaVersion),
            version=1,
            settings_json=settings_json,
            updated_by_mc_uuid=principal.mc_uuid or "",
            updated_at=now,
        )
        db.add(new_row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            latest = db.get(ModUserSettingsModel, user_id)
            raise _version_conflict(latest, "设置已被其他设备更新，请刷新后重试")
        db.refresh(new_row)
        return _to_response(new_row)

    # 条件更新：WHERE user_id=? AND version=baseVersion —— 并发下只有一个能改到 1 行
    result = db.execute(
        update(ModUserSettingsModel)
        .where(
            ModUserSettingsModel.user_id == user_id,
            ModUserSettingsModel.version == int(body.baseVersion),
        )
        .values(
            schema_version=int(body.schemaVersion),
            version=ModUserSettingsModel.version + 1,
            settings_json=settings_json,
            updated_by_mc_uuid=principal.mc_uuid or "",
            updated_at=now,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        latest = db.get(ModUserSettingsModel, user_id)
        raise _version_conflict(latest, "设置已被其他设备更新，请刷新后重试")
    db.commit()
    db.expire_all()
    return _to_response(db.get(ModUserSettingsModel, user_id))
