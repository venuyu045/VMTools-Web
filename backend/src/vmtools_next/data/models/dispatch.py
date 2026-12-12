"""调度中心数据模型（2026-12-11 · 契约二）。

5 张新表（字段严格按 docs/dev/调度中心-架构与接口契约-2026-12-11.md §二）：

  - ``dispatch_server_status``   服务器维护状态机单例（id=1）
  - ``dispatch_probe_history``   探活历史（ping/login 两层验证记录）
  - ``dispatch_bot_afk``         Bot 挂机策略（idle/wander/command）
  - ``dispatch_task_queue``      Bot 自定义任务队列（上层排布，TaskScheduler 消费）
  - ``bot_status_snapshot``      Bot 全维度状态快照（区域/背包/血量/饱食/位置）

设计原则：本模块只定义 ORM，读写与业务逻辑分别落在
``core/maintenance_state.py`` / ``core/bot_status_store.py`` / ``api/routers/dispatch.py``。
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, Column, DateTime, Float, Integer, String, Text, Index,
)

from vmtools_next.data.db import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class DispatchServerStatus(Base):
    """服务器维护状态机（单例，固定 id=1）。

    state 取值见 ``dispatch_contract.ServerState``：
      RUNNING / SUSPECTED / MAINTENANCE。
    """

    __tablename__ = "dispatch_server_status"

    id = Column(Integer, primary_key=True)  # 固定 1
    state = Column(String(16), default="RUNNING", nullable=False)
    since = Column(DateTime, default=_now)
    consecutive_failures = Column(Integer, default=0, nullable=False)
    failure_threshold = Column(Integer, default=3, nullable=False)
    probe_bot_id = Column(String(64), default="")
    probe_interval_s = Column(Integer, default=3600, nullable=False)
    next_probe_at = Column(DateTime, nullable=True)
    last_probe_result = Column(Text, default="")
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class DispatchProbeHistory(Base):
    """探活历史：每次探测（ping 或 login）落一行，供「服务器维护」面板曲线/追溯。"""

    __tablename__ = "dispatch_probe_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    ts = Column(DateTime, default=_now, nullable=False)
    state_from = Column(String(16), default="")
    state_to = Column(String(16), default="")
    method = Column(String(16), default="")   # ping | login
    ok = Column(Boolean, default=False)
    detail = Column(Text, default="")

    __table_args__ = (
        Index("idx_dispatch_probe_ts", "ts"),
    )


class DispatchBotAfk(Base):
    """Bot 挂机（AFK）策略配置。"""

    __tablename__ = "dispatch_bot_afk"

    bot_id = Column(String(64), primary_key=True)
    enabled = Column(Boolean, default=False, nullable=False)
    strategy = Column(String(16), default="idle")  # idle | wander | command
    command = Column(Text, default="")
    interval_s = Column(Integer, default=60, nullable=False)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class DispatchTaskQueue(Base):
    """Bot 任务队列（自定义排布，上层；TaskScheduler 消费）。

    status: queued / running / done
    """

    __tablename__ = "dispatch_task_queue"

    id = Column(Integer, primary_key=True, autoincrement=True)
    bot_id = Column(String(64), default="", index=True)
    task_type = Column(String(16), default="map_art")  # map_art | logistics | scan
    task_id = Column(String(64), default="")
    priority = Column(Integer, default=0)
    seq = Column(Integer, default=0)
    status = Column(String(16), default="queued")
    created_at = Column(DateTime, default=_now)

    __table_args__ = (
        Index("idx_dispatch_queue_bot", "bot_id", "status"),
    )


class BotStatusSnapshot(Base):
    """Bot 全维度状态快照（每 bot 一行，最新态覆盖写）。

    由 ``core/bot_status_store.py`` 在收到 Node ``status`` 上报后 upsert；
    ``inventory_json`` 为 ``[{"item":..., "count":...}]``。
    """

    __tablename__ = "bot_status_snapshot"

    bot_id = Column(String(64), primary_key=True)
    online = Column(Boolean, default=False)
    health = Column(Integer, nullable=True)
    food = Column(Integer, nullable=True)
    x = Column(Float, nullable=True)
    y = Column(Float, nullable=True)
    z = Column(Float, nullable=True)
    dimension = Column(String(32), default="")
    region_label = Column(String(16), default="unknown")
    action = Column(String(24), default="")
    inventory_json = Column(Text, default="[]")
    updated_at = Column(DateTime, default=_now, onupdate=_now)
