"""合作房间（R3「标记区」）ORM 模型。

四张表（全部是 2026-12-28 新增，旧 ``container_debug_state`` 表保持原样兼容）：

- ``coop_rooms``          合作房间主表（id = 不可枚举的随机短码，password_hash = bcrypt）
- ``coop_room_members``   房间成员（(room_id, user_id) 唯一；role = owner | member）
- ``coop_room_zones``     合作范围（每人每房最多 1 个，见唯一约束）
- ``coop_room_completed`` 逐条完成的容器坐标（替代单个巨大 completed_json）

为什么 ``coop_room_completed`` 要逐条行存储
-------------------------------------------
旧 ``container_debug_state.completed_json`` 是一个大 JSON 数组：两个客户端同时
「读整串 → 改 → 写回」时，后提交的会覆盖先提交的（经典 Lost Update）。拆成
逐条行 + 唯一约束后，两个并发新增不同坐标各插一行互不影响；重复标同一格则被
唯一约束挡住（幂等）。``coop_rooms.progress_version`` 是全房间单调递增的版本号，
供 ``GET .../completed?since=<version>`` 做增量拉取。

``coop_room_zones`` 的唯一约束 ``(room_id, owner_user_id)`` 保证「每个已绑定
网站账号在同一合作房间内最多创建 1 个合作范围」；并发双击也由数据库兜底。
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)

from vmtools_next.data.db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class CoopRoomModel(Base):
    """一个合作房间（密码房）。

    ``id`` 由 ``secrets.token_hex(8)`` 生成（16 位小写十六进制随机短码）：既满足
    「不可枚举」，又与 ping 的 ``normalize_room_id``（16 位 hex）兼容，使旧
    ``/api/ping/rooms/{room_id}/container-debug`` 同前缀接口的成员守卫能覆盖它。
    """

    __tablename__ = "coop_rooms"

    id = Column(String(32), primary_key=True)
    name = Column(String(64), nullable=False, default="")
    owner_user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    # bcrypt hash（60 字符）；绝不明文存密码
    password_hash = Column(String(128), nullable=False, default="")
    # 全房间「已完成」版本号（每次 completed 变更 +1，供增量拉取）
    progress_version = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, nullable=False)


class CoopRoomMemberModel(Base):
    """合作房间成员（加入后持久化，下次免密）。"""

    __tablename__ = "coop_room_members"

    id = Column(String, primary_key=True)
    room_id = Column(String(32), ForeignKey("coop_rooms.id"), nullable=False, index=True)
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    # owner | member
    role = Column(String(16), nullable=False, default="member")
    joined_at = Column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("room_id", "user_id", name="uq_coop_room_members_room_user"),
        Index("ix_coop_room_members_room_user", "room_id", "user_id"),
        Index("ix_coop_room_members_user", "user_id"),
    )


class CoopRoomZoneModel(Base):
    """合作范围（一个账号在一个合作房间里最多创建 1 个）。"""

    __tablename__ = "coop_room_zones"

    id = Column(String, primary_key=True)
    room_id = Column(String(32), ForeignKey("coop_rooms.id"), nullable=False, index=True)
    dimension = Column(String(128), nullable=False, default="minecraft:overworld")
    owner_user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    name = Column(String(64), nullable=False, default="")
    # RADIUS | BOX
    scope_mode = Column(String(16), nullable=False, default="RADIUS")
    # 紧凑整数坐标 "x,y,z"
    pos1 = Column(String(64), nullable=True)
    pos2 = Column(String(64), nullable=True)
    radius = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (
        # 硬约束：每个已绑定网站账号在同一合作房间内最多 1 个合作范围
        UniqueConstraint("room_id", "owner_user_id", name="uq_coop_room_zones_room_owner"),
        Index("ix_coop_room_zones_room_dim", "room_id", "dimension"),
    )


class CoopRoomCompletedModel(Base):
    """一个已完成容器坐标（逐条行存储，解决并发 Lost Update）。"""

    __tablename__ = "coop_room_completed"

    id = Column(String, primary_key=True)
    room_id = Column(String(32), ForeignKey("coop_rooms.id"), nullable=False, index=True)
    zone_id = Column(String, ForeignKey("coop_room_zones.id"), nullable=False, index=True)
    dimension = Column(String(128), nullable=False, default="minecraft:overworld")
    x = Column(Integer, nullable=False)
    y = Column(Integer, nullable=False)
    z = Column(Integer, nullable=False)
    # 标记人（网站账号 user_id）
    completed_by = Column(String, ForeignKey("users.id"), nullable=False)
    # 写入时的房间 progress_version（增量/审计用）
    version = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "room_id", "zone_id", "dimension", "x", "y", "z",
            name="uq_coop_room_completed_cell",
        ),
        Index("ix_coop_room_completed_room_version", "room_id", "version"),
        Index("ix_coop_room_completed_zone", "zone_id"),
    )
