"""Projection Build 2.0 — 投影建造任务 ORM 模型。

表 ``projection_build_tasks``：3D 多层投影建造（blockstate 精确）任务。

与 map_art 1.x（``map_art_tasks`` 表 / build_map_art 路由）完全独立：
  不共用表、不共用 router、不改旧行为。
字段契约见 ``docs/dev/投影建造2.0-需求确认与实施方案-2026-12-16.md`` §3.1。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Integer, String, Text

from vmtools_next.data.db import Base


def _gen_id() -> str:
    """任务 id：uuid4 十六进制前 12 位（与 MapArtTask 的 id 风格一致）。"""
    return uuid.uuid4().hex[:12]


def _utcnow() -> datetime:
    """UTC now（时间戳统一 UTC，前端自行本地化）。"""
    return datetime.now(timezone.utc)


class ProjectionBuildTask(Base):
    """投影建造 2.0 任务（3D 多层 + blockstate）。

    状态机：``draft``（初建）→ ``running`` → ``paused`` →
    ``completed`` / ``failed`` / ``stopped``。

    ``config_json`` 是 JSON 字符串，字段：
    ``range`` / ``blocksPerTick`` / ``allow_scaffold`` /
    ``stair_facing_mode`` / ``verify``。
    """

    __tablename__ = "projection_build_tasks"

    # 主键：12 位 hex（默认 uuid4().hex[:12]）
    task_id = Column(String(12), primary_key=True, default=_gen_id)

    # 基本信息
    name = Column(String(128), nullable=False)
    description = Column(Text, default="")

    # 投影文件与建造原点（世界坐标）
    litematic_path = Column(String(512), nullable=False)
    origin_x = Column(Integer, default=0)
    origin_y = Column(Integer, default=0)
    origin_z = Column(Integer, default=0)

    # 投影尺寸 / 方块总数（创建时由 LitematicaParser 解析得出）
    size_x = Column(Integer, default=0)
    size_y = Column(Integer, default=0)
    size_z = Column(Integer, default=0)
    total_blocks = Column(Integer, default=0)

    # 状态：draft → running → paused → completed / failed / stopped
    status = Column(String(20), default="draft", index=True)

    # 进度计数
    placed_blocks = Column(Integer, default=0)
    verified_blocks = Column(Integer, default=0)
    failed_blocks = Column(Integer, default=0)
    skipped_blocks = Column(Integer, default=0)

    # 执行该任务的 bot（nullable）
    bot_id = Column(String(64), nullable=True)

    # 任务级配置 JSON（range / blocksPerTick / allow_scaffold /
    # stair_facing_mode / verify），默认 "{}"
    config_json = Column(Text, default="{}")

    # 错误信息（失败/不可达时）
    error_message = Column(Text, default="")

    # 时间戳
    created_at = Column(DateTime, default=_utcnow)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)
