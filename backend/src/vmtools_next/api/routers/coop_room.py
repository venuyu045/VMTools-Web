"""合作房间（R3「标记区」）API —— 独立页面 + 单机无上限 / 合作房间绑定与密码。

prefix: ``/api/coop-rooms``

全部接口都用 ``get_ping_principal`` 的 Bearer token 鉴权，并用
``fashion_identity.mc_uuid -> user_id`` 的绑定关系解析网站账号：
未绑定网站账号 → 403 ``account_not_linked``（不允许任何旁路）。

路由一览
--------
- ``POST   /api/coop-rooms``                         创建合作房间（name + password）
- ``GET    /api/coop-rooms``                         我加入 / 创建的房间列表
- ``POST   /api/coop-rooms/join``                    密码加入（已成员免密）
- ``GET    /api/coop-rooms/{room_id}``               房间详情（成员）
- ``GET    /api/coop-rooms/{room_id}/members``       成员列表（成员）
- ``POST   /api/coop-rooms/{room_id}/leave``         退出房间
- ``POST   /api/coop-rooms/{room_id}/kick``          房主踢人
- ``POST   /api/coop-rooms/{room_id}/password``      房主改密
- ``DELETE /api/coop-rooms/{room_id}``               房主解散
- ``GET    /api/coop-rooms/{room_id}/zones``         合作范围列表（成员）
- ``POST   /api/coop-rooms/{room_id}/zones``         创建自己的合作范围（每人每房 1 个 → 409）
- ``GET    /api/coop-rooms/{room_id}/zones/{zone_id}``  单个合作范围（成员）
- ``PUT    /api/coop-rooms/{room_id}/zones/{zone_id}``  改自己的合作范围
- ``DELETE /api/coop-rooms/{room_id}/zones/{zone_id}``  删自己的合作范围
- ``GET    /api/coop-rooms/{room_id}/completed?since=N`` 已完成坐标增量拉取
- ``POST   /api/coop-rooms/{room_id}/completed/ops``     批量标记操作（mark_completed /
  mark_incomplete / clear；baseVersion 冲突 → 409 附 latestVersion）
"""
from __future__ import annotations

import math
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, Optional

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_current_user, get_db, security as _web_bearer
from vmtools_next.api.routers.ping import PingPrincipal, get_ping_principal
from vmtools_next.core.coop_room_access import (
    ACCOUNT_NOT_LINKED_MESSAGE,
    NOT_ROOM_MEMBER_MESSAGE,
)
from vmtools_next.core.ping_relay import PingRelayError, validate_dimension
from vmtools_next.data.models.coop_room import (
    CoopRoomCompletedModel,
    CoopRoomMemberModel,
    CoopRoomModel,
    CoopRoomZoneModel,
)
from vmtools_next.data.models.fashion import FashionIdentityModel

router = APIRouter(prefix="/api/coop-rooms", tags=["coop-room"])

_MAX_COORD_ABS = 30_000_000
_MAX_Y_ABS = 4096


# ── 错误体 / 时间小工具 ────────────────────────────────────────────────

def _error(code: str, message: str, status_code: int = 400, **extra) -> HTTPException:
    detail = {"code": code, "message": message}
    detail.update(extra)
    return HTTPException(status_code=status_code, detail=detail)


def _rate_limited(message: str, retry_after: float) -> HTTPException:
    exc = _error("join_rate_limited", message, 429)
    exc.headers = {"Retry-After": str(max(1, int(math.ceil(retry_after))))}
    return exc


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _coop_settings():
    """读 CoopRoomSettings；读不到（离线测试 / 配置损坏）退化为默认值。"""
    try:
        from vmtools_next.config import get_config

        settings = getattr(get_config(), "coop_room", None)
        if settings is not None:
            return settings
    except Exception:
        pass
    from vmtools_next.config import CoopRoomSettings

    return CoopRoomSettings()


# ── 账号绑定 / 当前操作者 ──────────────────────────────────────────────

@dataclass
class CoopActor:
    """合作房间操作者：网站账号 user_id（来自 fashion_identity 绑定）。"""

    user_id: str
    mc_uuid: str = ""
    mc_name: str = ""


def get_coop_actor(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_web_bearer),
    db: Session = Depends(get_db),
) -> CoopActor:
    """双通道解析操作者身份：

    1) Mod 客户端 PingAuth / Fashion Bearer token（保持原逻辑不变）；
    2) 网站登录 JWT（避免网页端打开「合作房间」因只认 Mod token 返回 401 掉登录）。

    两种通道均强制要求已绑定 ``fashion_identity``（``mc_uuid <-> user_id``），
    未绑定一律返回 403 ``account_not_linked``，绝不放行未绑定账号或无效 token。
    """
    if not credentials or not (credentials.credentials or "").strip():
        raise _error("missing_token", "请先登录后再使用合作房间", 401)

    # 通道 1：优先按 Mod 的 Ping/Fashion token 校验
    try:
        principal = get_ping_principal(credentials)
    except HTTPException as ping_exc:
        if ping_exc.status_code != 401:
            raise
        # 通道 2：回退按网站登录 JWT 校验（无效/过期仍严格抛 401）
        user = get_current_user(credentials=credentials, db=db)
        user_id = str(user.id)
        row = db.scalars(
            select(FashionIdentityModel)
            .where(FashionIdentityModel.user_id == user_id)
            .order_by(FashionIdentityModel.mc_uuid.asc())
        ).first()
        if row is None:
            raise _error(
                "account_not_linked",
                "当前网站账号尚未绑定 Minecraft 身份，请先绑定后再使用合作房间",
                403,
            )
        return CoopActor(
            user_id=user_id,
            mc_uuid=str(row.mc_uuid or ""),
            mc_name=str(getattr(row, "mc_name", "") or ""),
        )

    row = db.scalars(
        select(FashionIdentityModel).where(FashionIdentityModel.mc_uuid == principal.mc_uuid)
    ).first()
    if row is None or not (row.user_id or "").strip():
        raise _error("account_not_linked", ACCOUNT_NOT_LINKED_MESSAGE, 403)
    return CoopActor(
        user_id=str(row.user_id),
        mc_uuid=principal.mc_uuid,
        mc_name=principal.mc_name,
    )


# ── Pydantic 请求 / 响应模型（对外 camelCase，同 container-debug 风格）────────

class CoopRoomCreateRequest(BaseModel):
    name: str = ""
    password: str = ""


class CoopRoomJoinRequest(BaseModel):
    roomId: str = ""
    password: str = ""


class CoopRoomKickRequest(BaseModel):
    userId: Optional[str] = None
    mcUuid: Optional[str] = None


class CoopRoomPasswordRequest(BaseModel):
    password: str = ""


class CoopRoomSummary(BaseModel):
    roomId: str
    name: str
    role: str
    ownerUserId: str
    memberCount: int = 0
    progressVersion: int = 0
    createdAt: Optional[str] = None
    updatedAt: Optional[str] = None


class CoopRoomListResponse(BaseModel):
    rooms: list[CoopRoomSummary] = Field(default_factory=list)


class CoopRoomJoinResponse(BaseModel):
    roomId: str
    name: str
    role: str
    alreadyMember: bool = False


class CoopRoomMemberOut(BaseModel):
    userId: str
    role: str
    joinedAt: Optional[str] = None


class CoopRoomMembersResponse(BaseModel):
    members: list[CoopRoomMemberOut] = Field(default_factory=list)


class CoopOkResponse(BaseModel):
    ok: bool = True


class CoopZoneCreateRequest(BaseModel):
    dimension: str = "minecraft:overworld"
    name: str = ""
    scopeMode: Literal["RADIUS", "BOX"] = "RADIUS"
    pos1: Optional[str] = None
    pos2: Optional[str] = None
    radius: Optional[int] = None


class CoopZoneUpdateRequest(BaseModel):
    dimension: Optional[str] = None
    name: Optional[str] = None
    scopeMode: Optional[Literal["RADIUS", "BOX"]] = None
    pos1: Optional[str] = None
    pos2: Optional[str] = None
    radius: Optional[int] = None


class CoopZoneOut(BaseModel):
    id: str
    roomId: str
    dimension: str
    ownerUserId: str
    name: str
    scopeMode: str
    pos1: Optional[str] = None
    pos2: Optional[str] = None
    radius: Optional[int] = None
    createdAt: Optional[str] = None
    updatedAt: Optional[str] = None


class CoopZoneListResponse(BaseModel):
    zones: list[CoopZoneOut] = Field(default_factory=list)


class CoopCompletedEntry(BaseModel):
    zoneId: str
    dimension: str
    x: int
    y: int
    z: int
    completedBy: str
    updatedAt: Optional[str] = None


class CoopCompletedListResponse(BaseModel):
    roomId: str
    version: int
    changed: bool
    count: int = 0
    entries: list[CoopCompletedEntry] = Field(default_factory=list)


class CoopCompletedOp(BaseModel):
    op: Literal["mark_completed", "mark_incomplete", "clear"]
    zoneId: Optional[str] = None
    dimension: Optional[str] = None
    coords: list[str] = Field(default_factory=list)


class CoopCompletedOpsRequest(BaseModel):
    """批量操作。标准形态：``{"ops": [...], "baseVersion": N}``。

    也兼容单条扁平形态：``{"op": "mark_completed", "zoneId": ..., "coords": [...]}``。
    """

    ops: Optional[list[CoopCompletedOp]] = None
    op: Optional[Literal["mark_completed", "mark_incomplete", "clear"]] = None
    zoneId: Optional[str] = None
    dimension: Optional[str] = None
    coords: list[str] = Field(default_factory=list)
    baseVersion: Optional[int] = None


class CoopCompletedOpsResponse(BaseModel):
    roomId: str
    version: int
    changed: bool
    applied: int = 0
    count: int = 0


# ── 校验 / 小工具 ──────────────────────────────────────────────────────

def _validate_room_name(name: str) -> str:
    settings = _coop_settings()
    cleaned = (name or "").strip()
    if len(cleaned) < int(getattr(settings, "room_name_min_length", 1)):
        raise _error("invalid_room_name", "房间名不能为空", 400)
    if len(cleaned) > int(getattr(settings, "room_name_max_length", 32)):
        raise _error(
            "invalid_room_name",
            f"房间名长度不能超过 {settings.room_name_max_length} 个字符",
            400,
        )
    return cleaned


def _validate_password(password: str) -> str:
    settings = _coop_settings()
    if len(password) < int(getattr(settings, "password_min_length", 4)):
        raise _error(
            "invalid_password",
            f"密码长度不能少于 {settings.password_min_length} 位",
            400,
        )
    if len(password) > int(getattr(settings, "password_max_length", 64)):
        raise _error(
            "invalid_password",
            f"密码长度不能超过 {settings.password_max_length} 位",
            400,
        )
    if len(password.encode("utf-8")) > 72:  # bcrypt 只取前 72 字节
        raise _error("invalid_password", "密码 UTF-8 字节长度不能超过 72", 400)
    return password


def _hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def _parse_coord(raw: Optional[str]) -> Optional[str]:
    """把 ``"x,y,z"`` 规范成紧凑字符串；非法 / 越界 → None（同 container-debug）。"""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    parts = s.split(",")
    if len(parts) != 3:
        return None
    try:
        x, y, z = (int(parts[0].strip()), int(parts[1].strip()), int(parts[2].strip()))
    except ValueError:
        return None
    if abs(x) > _MAX_COORD_ABS or abs(z) > _MAX_COORD_ABS or abs(y) > _MAX_Y_ABS:
        return None
    return f"{x},{y},{z}"


def _clean_dimension(raw: str) -> str:
    try:
        value = validate_dimension(raw)
    except PingRelayError as exc:
        raise _error(exc.code, exc.message, 400)
    if value is None:  # pragma: no cover - validate_dimension 非 optional 不返回 None
        raise _error("bad_request", "dimension 不能为空", 400)
    return value


def _clean_optional_coord(raw: Optional[str], field: str) -> Optional[str]:
    if raw is None:
        return None
    if not str(raw).strip():
        return None
    parsed = _parse_coord(raw)
    if parsed is None:
        raise _error("bad_request", f"{field} 坐标格式非法", 400)
    return parsed


def _clean_radius(radius: Optional[int]) -> Optional[int]:
    if radius is None:
        return None
    if radius < 0 or radius > 1_000_000:
        raise _error("bad_request", "radius 必须在 0 到 1000000 之间", 400)
    return int(radius)


def _member_count(db: Session, room_id: str) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(CoopRoomMemberModel)
            .where(CoopRoomMemberModel.room_id == room_id)
        )
        or 0
    )


def _room_summary(db: Session, room: CoopRoomModel, role: str) -> CoopRoomSummary:
    return CoopRoomSummary(
        roomId=room.id,
        name=room.name,
        role=role,
        ownerUserId=room.owner_user_id,
        memberCount=_member_count(db, room.id),
        progressVersion=int(room.progress_version or 0),
        createdAt=_iso(room.created_at),
        updatedAt=_iso(room.updated_at),
    )


def _zone_out(zone: CoopRoomZoneModel) -> CoopZoneOut:
    return CoopZoneOut(
        id=zone.id,
        roomId=zone.room_id,
        dimension=zone.dimension,
        ownerUserId=zone.owner_user_id,
        name=zone.name or "",
        scopeMode=zone.scope_mode or "RADIUS",
        pos1=zone.pos1,
        pos2=zone.pos2,
        radius=zone.radius,
        createdAt=_iso(zone.created_at),
        updatedAt=_iso(zone.updated_at),
    )


# ── 房间 / 成员访问小工具 ──────────────────────────────────────────────

def _get_room_or_404(db: Session, room_id: str) -> CoopRoomModel:
    room = db.scalars(select(CoopRoomModel).where(CoopRoomModel.id == room_id)).first()
    if room is None:
        raise _error("room_not_found", "合作房间不存在", 404)
    return room


def _require_member(db: Session, room_id: str, actor: CoopActor) -> tuple[CoopRoomModel, CoopRoomMemberModel]:
    room = _get_room_or_404(db, room_id)
    member = db.scalars(
        select(CoopRoomMemberModel).where(
            CoopRoomMemberModel.room_id == room_id,
            CoopRoomMemberModel.user_id == actor.user_id,
        )
    ).first()
    if member is None:
        raise _error("not_room_member", NOT_ROOM_MEMBER_MESSAGE, 403)
    return room, member


def _require_owner(room: CoopRoomModel, actor: CoopActor) -> None:
    if room.owner_user_id != actor.user_id:
        raise _error("owner_only", "只有房主可以执行该操作", 403)


def _purge_member_zones(db: Session, room: CoopRoomModel, user_id: str) -> bool:
    """删除某成员在该房间的合作范围及其 completed 行。返回是否删了东西。"""
    zones = list(
        db.scalars(
            select(CoopRoomZoneModel).where(
                CoopRoomZoneModel.room_id == room.id,
                CoopRoomZoneModel.owner_user_id == user_id,
            )
        ).all()
    )
    if not zones:
        return False
    for zone in zones:
        db.execute(
            delete(CoopRoomCompletedModel).where(CoopRoomCompletedModel.zone_id == zone.id)
        )
        db.delete(zone)
    return True


# ── 加入失败限流（同 user_id|ip，滑动窗口）──────────────────────────────

_join_fail_lock = threading.Lock()
_join_failures: dict[str, list[float]] = {}


def _join_rate_key(user_id: str, request: Request) -> str:
    client = getattr(request, "client", None)
    host = str(getattr(client, "host", "") or "")
    return f"{user_id}|{host}"


def _prune_failures_locked(key: str, now: float, window: float) -> list[float]:
    items = [t for t in _join_failures.get(key, []) if now - t < window]
    if items:
        _join_failures[key] = items
    else:
        _join_failures.pop(key, None)
    return items


def _join_block_seconds(key: str) -> float:
    """已触发限流 → 返回还需等待的秒数（>=1），未触发 → 0。"""
    settings = _coop_settings()
    limit = int(getattr(settings, "join_fail_limit", 5))
    window = float(getattr(settings, "join_fail_window_seconds", 60))
    now = time.monotonic()
    with _join_fail_lock:
        items = _prune_failures_locked(key, now, window)
        if len(items) < limit:
            return 0.0
        oldest = min(items)
        return max(1.0, window - (now - oldest))


def _record_join_failure(key: str) -> int:
    """记一次失败，返回窗口内失败次数。"""
    settings = _coop_settings()
    window = float(getattr(settings, "join_fail_window_seconds", 60))
    now = time.monotonic()
    with _join_fail_lock:
        items = _prune_failures_locked(key, now, window)
        items.append(now)
        _join_failures[key] = items
        return len(items)


def _clear_join_failures(key: str) -> None:
    with _join_fail_lock:
        _join_failures.pop(key, None)


def reset_join_limit_state() -> None:
    """清空加入限流状态（单测用）。"""
    with _join_fail_lock:
        _join_failures.clear()


# ── 房间生命周期 ────────────────────────────────────────────────────────

@router.post("", response_model=CoopRoomSummary, status_code=201)
def create_coop_room(
    body: CoopRoomCreateRequest,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopRoomSummary:
    """创建合作房间：房主自动成为 owner 成员；返回房间摘要。"""
    name = _validate_room_name(body.name)
    password = _validate_password(body.password)
    now = _utcnow()
    room_id = ""
    for _ in range(20):
        candidate = secrets.token_hex(8)  # 16 位小写 hex 随机短码（与 ping roomId 兼容）
        if db.scalars(select(CoopRoomModel.id).where(CoopRoomModel.id == candidate)).first() is None:
            room_id = candidate
            break
    if not room_id:
        raise _error("server_error", "创建房间失败：房间号生成冲突", 500)
    room = CoopRoomModel(
        id=room_id,
        name=name,
        owner_user_id=actor.user_id,
        password_hash=_hash_password(password),
        progress_version=0,
        created_at=now,
        updated_at=now,
    )
    db.add(room)
    db.flush()
    db.add(
        CoopRoomMemberModel(
            id=uuid.uuid4().hex,
            room_id=room_id,
            user_id=actor.user_id,
            role="owner",
            joined_at=now,
        )
    )
    db.commit()
    db.refresh(room)
    return _room_summary(db, room, "owner")


@router.get("", response_model=CoopRoomListResponse)
def list_coop_rooms(
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopRoomListResponse:
    """我加入 / 创建的合作房间列表（按加入时间倒序）。"""
    rows = db.execute(
        select(CoopRoomModel, CoopRoomMemberModel.role)
        .join(CoopRoomMemberModel, CoopRoomMemberModel.room_id == CoopRoomModel.id)
        .where(CoopRoomMemberModel.user_id == actor.user_id)
        .order_by(CoopRoomMemberModel.joined_at.desc())
    ).all()
    return CoopRoomListResponse(
        rooms=[_room_summary(db, room, role) for room, role in rows]
    )


@router.post("/join", response_model=CoopRoomJoinResponse)
def join_coop_room(
    body: CoopRoomJoinRequest,
    request: Request,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopRoomJoinResponse:
    """密码加入合作房间（已成员 → 免密直接成功）。失败有 user_id|ip 限流。"""
    room_id = (body.roomId or "").strip()
    key = _join_rate_key(actor.user_id, request)
    room = db.scalars(select(CoopRoomModel).where(CoopRoomModel.id == room_id)).first()

    if room is not None:
        existing = db.scalars(
            select(CoopRoomMemberModel).where(
                CoopRoomMemberModel.room_id == room.id,
                CoopRoomMemberModel.user_id == actor.user_id,
            )
        ).first()
        if existing is not None:
            # 已是成员：免密直接成功（也清掉此前失败计数）
            _clear_join_failures(key)
            return CoopRoomJoinResponse(
                roomId=room.id, name=room.name, role=existing.role, alreadyMember=True
            )

    block = _join_block_seconds(key)
    if block > 0:
        raise _rate_limited("加入尝试过于频繁，请稍后再试", block)

    if room is None:
        count = _record_join_failure(key)
        if count >= int(getattr(_coop_settings(), "join_fail_limit", 5)):
            raise _rate_limited("加入尝试过于频繁，请稍后再试", _join_block_seconds(key))
        raise _error("room_not_found", "合作房间不存在", 404)

    if not _verify_password(body.password or "", room.password_hash or ""):
        count = _record_join_failure(key)
        if count >= int(getattr(_coop_settings(), "join_fail_limit", 5)):
            raise _rate_limited("加入尝试过于频繁，请稍后再试", _join_block_seconds(key))
        raise _error("invalid_password", "房间密码错误", 403)

    now = _utcnow()
    db.add(
        CoopRoomMemberModel(
            id=uuid.uuid4().hex,
            room_id=room.id,
            user_id=actor.user_id,
            role="member",
            joined_at=now,
        )
    )
    try:
        db.commit()
    except IntegrityError:
        # 并发双击 / 重试：当作已是成员
        db.rollback()
    _clear_join_failures(key)
    return CoopRoomJoinResponse(
        roomId=room.id, name=room.name, role="member", alreadyMember=False
    )


@router.get("/{room_id}", response_model=CoopRoomSummary)
def get_coop_room(
    room_id: str,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopRoomSummary:
    room, member = _require_member(db, room_id, actor)
    return _room_summary(db, room, member.role)


@router.get("/{room_id}/members", response_model=CoopRoomMembersResponse)
def list_coop_room_members(
    room_id: str,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopRoomMembersResponse:
    _require_member(db, room_id, actor)
    rows = db.scalars(
        select(CoopRoomMemberModel)
        .where(CoopRoomMemberModel.room_id == room_id)
        .order_by(CoopRoomMemberModel.joined_at.asc())
    ).all()
    return CoopRoomMembersResponse(
        members=[
            CoopRoomMemberOut(userId=m.user_id, role=m.role, joinedAt=_iso(m.joined_at))
            for m in rows
        ]
    )


@router.post("/{room_id}/leave", response_model=CoopOkResponse)
def leave_coop_room(
    room_id: str,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopOkResponse:
    """退出合作房间（房主不能直接退，须解散）。"""
    room, member = _require_member(db, room_id, actor)
    if room.owner_user_id == actor.user_id:
        raise _error("owner_cannot_leave", "房主不能退出合作房间，请解散房间", 400)
    purged = _purge_member_zones(db, room, actor.user_id)
    db.delete(member)
    if purged:
        room.progress_version = int(room.progress_version or 0) + 1
        room.updated_at = _utcnow()
    db.commit()
    return CoopOkResponse()


@router.post("/{room_id}/kick", response_model=CoopOkResponse)
def kick_coop_room_member(
    room_id: str,
    body: CoopRoomKickRequest,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopOkResponse:
    """房主踢人：只能踢成员，不能踢自己；被踢者同时失去其合作范围。"""
    room, _member = _require_member(db, room_id, actor)
    _require_owner(room, actor)
    target_user_id = (body.userId or "").strip()
    if not target_user_id and body.mcUuid:
        ident = db.scalars(
            select(FashionIdentityModel).where(FashionIdentityModel.mc_uuid == body.mcUuid)
        ).first()
        target_user_id = (ident.user_id or "").strip() if ident else ""
    if not target_user_id:
        raise _error("bad_request", "缺少要踢出的 userId", 400)
    if target_user_id == room.owner_user_id:
        raise _error("cannot_kick_owner", "不能踢出房主", 400)
    target = db.scalars(
        select(CoopRoomMemberModel).where(
            CoopRoomMemberModel.room_id == room_id,
            CoopRoomMemberModel.user_id == target_user_id,
        )
    ).first()
    if target is None:
        raise _error("member_not_found", "该用户不是此合作房间的成员", 404)
    purged = _purge_member_zones(db, room, target_user_id)
    db.delete(target)
    if purged:
        room.progress_version = int(room.progress_version or 0) + 1
        room.updated_at = _utcnow()
    db.commit()
    return CoopOkResponse()


@router.post("/{room_id}/password", response_model=CoopOkResponse)
def change_coop_room_password(
    room_id: str,
    body: CoopRoomPasswordRequest,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopOkResponse:
    """房主改密（bcrypt 重新哈希；现有成员保持成员身份）。"""
    room, _member = _require_member(db, room_id, actor)
    _require_owner(room, actor)
    password = _validate_password(body.password)
    room.password_hash = _hash_password(password)
    room.updated_at = _utcnow()
    db.commit()
    return CoopOkResponse()


@router.delete("/{room_id}", response_model=CoopOkResponse)
def dissolve_coop_room(
    room_id: str,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopOkResponse:
    """房主解散合作房间：房间、成员、范围、完成记录全部删除。"""
    room, _member = _require_member(db, room_id, actor)
    _require_owner(room, actor)
    db.execute(delete(CoopRoomCompletedModel).where(CoopRoomCompletedModel.room_id == room_id))
    db.execute(delete(CoopRoomZoneModel).where(CoopRoomZoneModel.room_id == room_id))
    db.execute(delete(CoopRoomMemberModel).where(CoopRoomMemberModel.room_id == room_id))
    # 同步清理 container-debug 残留：否则 room_id 从 coop_rooms 消失后会按“旧公开房”放行
    try:
        from vmtools_next.data.models.container_debug import ContainerDebugStateModel
        db.execute(delete(ContainerDebugStateModel).where(
            ContainerDebugStateModel.room_id == room_id))
    except Exception:
        pass
    db.delete(room)
    db.commit()
    return CoopOkResponse()


# ── 合作范围（zones）───────────────────────────────────────────────────

@router.get("/{room_id}/zones", response_model=CoopZoneListResponse)
def list_coop_zones(
    room_id: str,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopZoneListResponse:
    """房间内全部合作范围（所有成员可见，只读他人的）。"""
    _require_member(db, room_id, actor)
    rows = db.scalars(
        select(CoopRoomZoneModel)
        .where(CoopRoomZoneModel.room_id == room_id)
        .order_by(CoopRoomZoneModel.created_at.asc())
    ).all()
    return CoopZoneListResponse(zones=[_zone_out(z) for z in rows])


@router.post("/{room_id}/zones", response_model=CoopZoneOut, status_code=201)
def create_coop_zone(
    room_id: str,
    body: CoopZoneCreateRequest,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopZoneOut:
    """创建自己的合作范围 —— 每个账号在同一房间最多 1 个（重复 409）。"""
    _require_member(db, room_id, actor)
    existing = db.scalars(
        select(CoopRoomZoneModel).where(
            CoopRoomZoneModel.room_id == room_id,
            CoopRoomZoneModel.owner_user_id == actor.user_id,
        )
    ).first()
    if existing is not None:
        raise _error("zone_already_exists", "每个账号在同一合作房间只能创建 1 个合作范围", 409)
    settings = _coop_settings()
    total = int(
        db.scalar(
            select(func.count())
            .select_from(CoopRoomZoneModel)
            .where(CoopRoomZoneModel.room_id == room_id)
        )
        or 0
    )
    if total >= int(getattr(settings, "max_zones_per_room", 200)):
        raise _error("zone_limit_reached", "该合作房间的合作范围数量已达上限", 400)
    dimension = _clean_dimension(body.dimension)
    pos1 = _clean_optional_coord(body.pos1, "pos1")
    pos2 = _clean_optional_coord(body.pos2, "pos2")
    radius = _clean_radius(body.radius)
    now = _utcnow()
    zone = CoopRoomZoneModel(
        id=uuid.uuid4().hex,
        room_id=room_id,
        dimension=dimension,
        owner_user_id=actor.user_id,
        name=(body.name or "")[:64],
        scope_mode=body.scopeMode,
        pos1=pos1,
        pos2=pos2,
        radius=radius,
        created_at=now,
        updated_at=now,
    )
    db.add(zone)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise _error("zone_already_exists", "每个账号在同一合作房间只能创建 1 个合作范围", 409)
    db.refresh(zone)
    return _zone_out(zone)


@router.get("/{room_id}/zones/{zone_id}", response_model=CoopZoneOut)
def get_coop_zone(
    room_id: str,
    zone_id: str,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopZoneOut:
    _require_member(db, room_id, actor)
    zone = db.scalars(
        select(CoopRoomZoneModel).where(
            CoopRoomZoneModel.id == zone_id,
            CoopRoomZoneModel.room_id == room_id,
        )
    ).first()
    if zone is None:
        raise _error("zone_not_found", "合作范围不存在", 404)
    return _zone_out(zone)


@router.put("/{room_id}/zones/{zone_id}", response_model=CoopZoneOut)
def update_coop_zone(
    room_id: str,
    zone_id: str,
    body: CoopZoneUpdateRequest,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopZoneOut:
    """编辑自己的合作范围（他人范围只读 → 403）。"""
    _require_member(db, room_id, actor)
    zone = db.scalars(
        select(CoopRoomZoneModel).where(
            CoopRoomZoneModel.id == zone_id,
            CoopRoomZoneModel.room_id == room_id,
        )
    ).first()
    if zone is None:
        raise _error("zone_not_found", "合作范围不存在", 404)
    if zone.owner_user_id != actor.user_id:
        raise _error("zone_not_owned", "只能编辑自己创建的合作范围", 403)
    data = body.model_dump(exclude_unset=True)
    if "dimension" in data and data["dimension"] is not None:
        zone.dimension = _clean_dimension(data["dimension"])
    if "name" in data and data["name"] is not None:
        zone.name = str(data["name"])[:64]
    if "scopeMode" in data and data["scopeMode"] is not None:
        zone.scope_mode = data["scopeMode"]
    if "pos1" in data:
        zone.pos1 = _clean_optional_coord(data.get("pos1"), "pos1")
    if "pos2" in data:
        zone.pos2 = _clean_optional_coord(data.get("pos2"), "pos2")
    if "radius" in data:
        zone.radius = _clean_radius(data.get("radius"))
    zone.updated_at = _utcnow()
    db.commit()
    db.refresh(zone)
    return _zone_out(zone)


@router.delete("/{room_id}/zones/{zone_id}", response_model=CoopOkResponse)
def delete_coop_zone(
    room_id: str,
    zone_id: str,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopOkResponse:
    """删除自己的合作范围（连同它的完成记录）。"""
    room, _member = _require_member(db, room_id, actor)
    zone = db.scalars(
        select(CoopRoomZoneModel).where(
            CoopRoomZoneModel.id == zone_id,
            CoopRoomZoneModel.room_id == room_id,
        )
    ).first()
    if zone is None:
        raise _error("zone_not_found", "合作范围不存在", 404)
    if zone.owner_user_id != actor.user_id:
        raise _error("zone_not_owned", "只能删除自己创建的合作范围", 403)
    db.execute(delete(CoopRoomCompletedModel).where(CoopRoomCompletedModel.zone_id == zone_id))
    db.delete(zone)
    room.progress_version = int(room.progress_version or 0) + 1
    room.updated_at = _utcnow()
    db.commit()
    return CoopOkResponse()


# ── 已完成坐标（逐条行存储）──────────────────────────────────────────

def _completed_count(db: Session, room_id: str) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(CoopRoomCompletedModel)
            .where(CoopRoomCompletedModel.room_id == room_id)
        )
        or 0
    )


def _completed_entry(row: CoopRoomCompletedModel) -> CoopCompletedEntry:
    return CoopCompletedEntry(
        zoneId=row.zone_id,
        dimension=row.dimension,
        x=int(row.x),
        y=int(row.y),
        z=int(row.z),
        completedBy=row.completed_by,
        updatedAt=_iso(row.updated_at),
    )


@router.get("/{room_id}/completed", response_model=CoopCompletedListResponse)
def get_completed(
    room_id: str,
    since: int = Query(default=0, ge=0),
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopCompletedListResponse:
    """增量拉取：``since >= version`` → changed=false（空）；否则返回全量快照。"""
    room, _member = _require_member(db, room_id, actor)
    version = int(room.progress_version or 0)
    changed = since < version
    count = _completed_count(db, room_id)
    entries: list[CoopCompletedEntry] = []
    if changed:
        rows = db.scalars(
            select(CoopRoomCompletedModel)
            .where(CoopRoomCompletedModel.room_id == room_id)
            .order_by(
                CoopRoomCompletedModel.zone_id,
                CoopRoomCompletedModel.dimension,
                CoopRoomCompletedModel.x,
                CoopRoomCompletedModel.y,
                CoopRoomCompletedModel.z,
            )
        ).all()
        entries = [_completed_entry(r) for r in rows]
    return CoopCompletedListResponse(
        roomId=room_id, version=version, changed=changed, count=count, entries=entries
    )


_completed_write_lock = threading.Lock()


def _normalize_ops(body: CoopCompletedOpsRequest) -> list[CoopCompletedOp]:
    """把两种输入形态（ops 数组 / 单条扁平）归一成数组。"""
    if body.ops is not None:
        return list(body.ops)
    if body.op is not None:
        return [
            CoopCompletedOp(
                op=body.op,
                zoneId=body.zoneId,
                dimension=body.dimension,
                coords=list(body.coords or []),
            )
        ]
    return []


def apply_completed_ops(
    db: Session,
    room_id: str,
    actor: CoopActor,
    body: CoopCompletedOpsRequest,
) -> CoopCompletedOpsResponse:
    """批量应用 completed 操作（路由与并发测试共用的核心实现）。

    并发安全：进程内写锁串行化 + 逐条行存储 + 唯一约束 → 两个并发的新增坐标
    都会留存，不会出现旧 completed_json 那种「后写覆盖先写」的 Lost Update。
    """
    with _completed_write_lock:
        room, _member = _require_member(db, room_id, actor)
        ops = _normalize_ops(body)
        settings = _coop_settings()
        max_ops = int(getattr(settings, "max_completed_ops_per_request", 2048))
        if len(ops) > max_ops:
            raise _error("bad_request", f"单次操作数不能超过 {max_ops}", 400)

        current_version = int(room.progress_version or 0)
        if body.baseVersion is not None and int(body.baseVersion) != current_version:
            raise _error(
                "version_conflict",
                f"版本冲突：当前版本为 {current_version}，请刷新后重试",
                409,
                latestVersion=current_version,
            )

        zones = {
            z.id: z
            for z in db.scalars(
                select(CoopRoomZoneModel).where(CoopRoomZoneModel.room_id == room_id)
            ).all()
        }

        rows = list(
            db.scalars(
                select(CoopRoomCompletedModel).where(CoopRoomCompletedModel.room_id == room_id)
            ).all()
        )
        original: dict[tuple[str, int, int, int], CoopRoomCompletedModel] = {
            (r.zone_id, int(r.x), int(r.y), int(r.z)): r for r in rows
        }
        # state: key -> (dimension, completed_by) 占位（None 表示沿用原行）
        state: dict[tuple[str, int, int, int], Optional[str]] = {
            k: None for k in original
        }

        for op in ops:
            zone_id = (op.zoneId or "").strip()
            if op.op == "clear":
                if zone_id:
                    if zone_id not in zones:
                        raise _error("zone_not_found", "合作范围不存在", 404)
                    for key in [k for k in state if k[0] == zone_id]:
                        state.pop(key, None)
                else:
                    state.clear()
                continue
            if not zone_id:
                raise _error("bad_request", "mark 操作必须提供 zoneId", 400)
            zone = zones.get(zone_id)
            if zone is None:
                raise _error("zone_not_found", "合作范围不存在", 404)
            dim = _clean_dimension(op.dimension) if op.dimension else zone.dimension
            for raw in op.coords:
                parsed = _parse_coord(raw)
                if parsed is None:
                    continue
                x, y, z = (int(v) for v in parsed.split(","))
                key = (zone_id, x, y, z)
                if op.op == "mark_completed":
                    if key not in state:
                        state[key] = dim
                else:  # mark_incomplete
                    state.pop(key, None)

        added_keys = [k for k in state if k not in original]
        removed_keys = [k for k in original if k not in state]

        limit = int(getattr(settings, "max_completed_per_room", 20000))
        if len(state) > limit:
            raise _error(
                "completed_limit_exceeded",
                f"该合作房间的已完成标记数量已达上限（{limit}），无法继续新增",
                413,
            )

        changed = bool(added_keys or removed_keys)
        new_version = current_version
        if changed:
            new_version = current_version + 1
            now = _utcnow()
            for key in removed_keys:
                db.delete(original[key])
            for key in added_keys:
                zone_id, x, y, z = key
                dim = state[key] or zones[zone_id].dimension
                db.add(
                    CoopRoomCompletedModel(
                        id=uuid.uuid4().hex,
                        room_id=room_id,
                        zone_id=zone_id,
                        dimension=dim,
                        x=x,
                        y=y,
                        z=z,
                        completed_by=actor.user_id,
                        version=new_version,
                        updated_at=now,
                    )
                )
            room.progress_version = new_version
            room.updated_at = now
            db.commit()
        else:
            db.rollback()

        return CoopCompletedOpsResponse(
            roomId=room_id,
            version=new_version,
            changed=changed,
            applied=len(added_keys) + len(removed_keys),
            count=len(state),
        )


@router.post("/{room_id}/completed/ops", response_model=CoopCompletedOpsResponse)
def apply_completed_ops_route(
    room_id: str,
    body: CoopCompletedOpsRequest,
    actor: CoopActor = Depends(get_coop_actor),
    db: Session = Depends(get_db),
) -> CoopCompletedOpsResponse:
    """批量 mark_completed / mark_incomplete / clear；baseVersion 冲突 409。"""
    return apply_completed_ops(db, room_id, actor, body)
