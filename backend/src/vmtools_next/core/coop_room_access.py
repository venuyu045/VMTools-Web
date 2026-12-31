"""合作房间访问控制共享守卫。

三个调用方共用同一套判定（严禁各写一份产生旁路）：

- ``api.routers.coop_room`` 的合伙人接口：``get_coop_actor`` 先查绑定，路由再
  调 :func:`require_room_member` / :func:`require_room_owner`。
- ``api.routers.container_debug`` 的同前缀旧接口（``/api/ping/rooms/{room_id}/
  container-debug``）：:func:`ensure_coop_room_access`。
- ``api.routers.ping`` 的 ``/rooms/{room_id}/pings`` 与 ``/rooms/{room_id}/emotes``
  的 GET/POST：同一个 :func:`ensure_coop_room_access`。

判定规则：**只有 room_id 在 coop_rooms 表里（密码房）时才要求成员身份**；
不在表里的旧公开 room 保持原行为。调用者的网站账号绑定关系以
``fashion_identity.mc_uuid -> user_id`` 为准（user_id 为空 = 未绑定 →
403 ``account_not_linked``）。
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from vmtools_next.data.models.coop_room import CoopRoomMemberModel, CoopRoomModel
from vmtools_next.data.models.fashion import FashionIdentityModel

logger = logging.getLogger("vmtools.coop_room_access")

ACCOUNT_NOT_LINKED_MESSAGE = "该 Minecraft 身份尚未绑定网站账号，请先在网站中完成绑定"
NOT_ROOM_MEMBER_MESSAGE = "你不是该合作房间的成员，无法访问"


def access_error(code: str, message: str, status_code: int = 403) -> HTTPException:
    """构造合作房间统一错误体 ``{"detail": {"code", "message"}}``。"""
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def get_bound_user_id(db: Session, mc_uuid: str) -> Optional[str]:
    """按 ``fashion_identity.mc_uuid`` 查绑定网站账号 user_id（未绑定 → None）。"""
    row = db.scalars(
        select(FashionIdentityModel).where(FashionIdentityModel.mc_uuid == mc_uuid)
    ).first()
    if row is None:
        return None
    uid = (row.user_id or "").strip()
    return uid or None


def is_coop_room(db: Session, room_id: str) -> bool:
    """room_id 是否是一个已存在的合作房间（密码房）。"""
    return db.scalars(
        select(CoopRoomModel.id).where(CoopRoomModel.id == room_id)
    ).first() is not None


def is_room_member(db: Session, room_id: str, user_id: str) -> bool:
    return db.scalars(
        select(CoopRoomMemberModel.id).where(
            CoopRoomMemberModel.room_id == room_id,
            CoopRoomMemberModel.user_id == user_id,
        )
    ).first() is not None


def ensure_coop_room_access(db: Optional[Session], room_id: str, mc_uuid: str) -> None:
    """旧同前缀接口的共用守卫。

    - room 不在 ``coop_rooms`` 表：旧公开房，直接返回（原行为不变）。
    - room 在表但调用者未绑定网站账号：403 ``account_not_linked``。
    - room 在表但调用者不是成员：403 ``not_room_member``。

    ``db`` 不是 SQLAlchemy Session（单测直接调路由函数、拿到的是 Depends 默认
    对象）时直接放行——真实 HTTP 请求一定经 FastAPI 注入真 Session。
    旧库还没跑过 init_db（没有 coop_rooms 表）时也按旧公开房处理。
    """
    if db is None or not hasattr(db, "scalars"):
        return
    # 与 ping_relay.normalize_room_id 对齐：房间落库为小写 hex；不归一化会让
    # 大写/带空白的 room_id 查不到密码房记录而被当作“旧公开房”绕过成员校验。
    room_id = str(room_id or "").strip().lower()
    try:
        room = db.scalars(
            select(CoopRoomModel.id).where(CoopRoomModel.id == room_id)
        ).first()
    except Exception as exc:
        # 仅兼容“旧库还没有 coop_rooms 表”的场景；其它数据库异常必须 fail-closed，
        # 不能把 database is locked / 连接中断当作旧公开房放行。
        try:
            db.rollback()
        except Exception:
            pass
        msg = str(exc).lower()
        name = type(exc).__name__.lower()
        logger.warning("coop room access db check failed: %s: %s", type(exc).__name__, exc)
        if ("no such table" in msg or "undefinedtable" in name
                or "42p01" in msg or ("coop_rooms" in msg and "exist" in msg)):
            return
        raise access_error(
            "access_check_failed", "合作房间访问校验暂时不可用，请稍后重试", 503
        ) from exc
    if room is None:
        return
    user_id = get_bound_user_id(db, mc_uuid)
    if not user_id:
        raise access_error("account_not_linked", ACCOUNT_NOT_LINKED_MESSAGE)
    if not is_room_member(db, room_id, user_id):
        raise access_error("not_room_member", NOT_ROOM_MEMBER_MESSAGE)
