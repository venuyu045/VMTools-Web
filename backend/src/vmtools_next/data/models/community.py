"""芒果方块链接导航 & 我的 Mod 下载/更新公告 ORM 模型。

表：
- mango_links       芒果方块相关网站链接（标题、URL、分类、简介、标签、排序）
- mod_items         自研 Mod 列表（名称、简介、最新版本、MC 版本、加载器、下载链接、仓库链接、文件大小、排序）
- mod_announcements Mod 更新公告/日志（可选关联 mod_id、标题、版本标签、正文、置顶、发布时间）

风格与现有模型保持一致：String 主键 + UTC DateTime，由 Base.metadata.create_all 自动建表。
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text

from vmtools_next.data.db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MangoLinkModel(Base):
    """芒果方块相关链接条目。"""

    __tablename__ = "mango_links"

    id = Column(String, primary_key=True)
    title = Column(String, nullable=False)
    url = Column(String, nullable=False)
    category = Column(String, nullable=False, default="常用站点")
    description = Column(Text, nullable=False, default="")
    tag = Column(String, nullable=False, default="")
    sort_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class ModItemModel(Base):
    """我的 Mod 展示与下载条目。"""

    __tablename__ = "mod_items"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    summary = Column(Text, nullable=False, default="")
    latest_version = Column(String, nullable=False, default="")
    mc_version = Column(String, nullable=False, default="")
    loader = Column(String, nullable=False, default="Fabric")
    download_url = Column(String, nullable=False, default="")
    repo_url = Column(String, nullable=False, default="")
    file_size = Column(String, nullable=False, default="")
    sort_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)


class ModAnnouncementModel(Base):
    """Mod 更新公告与版本日志。"""

    __tablename__ = "mod_announcements"

    id = Column(String, primary_key=True)
    mod_id = Column(String, nullable=True)  # 可空：通用公告；非空：关联到具体 Mod
    title = Column(String, nullable=False)
    version = Column(String, nullable=False, default="")
    content = Column(Text, nullable=False, default="")
    pinned = Column(Boolean, nullable=False, default=False)
    published_at = Column(DateTime, default=_utcnow, nullable=False)
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)
