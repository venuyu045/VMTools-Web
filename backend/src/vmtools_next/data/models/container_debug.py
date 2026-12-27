"""容器调试标记（VMTools mod）多端同步持久化模型。

按 ``(room_id, dimension)`` 隔离保存范围模式、Pos1/Pos2 选区与已完成容器坐标集合，
并维护单调递增的 ``version`` 版本号供多客户端增量拉取与冲突避免。
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Index, Integer, String, Text, UniqueConstraint

from vmtools_next.data.db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ContainerDebugStateModel(Base):
    """一个服务器房间 + 一个维度的容器调试共享状态。"""

    __tablename__ = "container_debug_state"

    id = Column(String, primary_key=True)
    room_id = Column(String(64), nullable=False, index=True)
    dimension = Column(String(128), nullable=False, index=True)
    version = Column(Integer, nullable=False, default=0)
    # RADIUS | BOX
    scope_mode = Column(String(16), nullable=False, default="RADIUS")
    # 紧凑整数坐标 "x,y,z"
    pos1 = Column(String(64), nullable=True)
    pos2 = Column(String(64), nullable=True)
    # JSON 数组 ["x,y,z", ...]（上限 4096 条）
    completed_json = Column(Text, nullable=False, default="[]")
    updated_by = Column(String(64), nullable=False, default="")
    updated_at = Column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("room_id", "dimension", name="uq_container_debug_room_dim"),
        Index("ix_container_debug_room_dim", "room_id", "dimension"),
    )
