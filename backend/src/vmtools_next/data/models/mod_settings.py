"""Mod 设置多设备同步（R10）ORM 模型。

``mod_user_settings`` 一个网站账号一条：``settings_json`` 存客户端上报的
完整设置 JSON；``version`` 是乐观锁版本号（每次成功保存 +1）；``schema_version``
是客户端声明的设置结构版本；``updated_by_mc_uuid`` 记录最后写入的 MC 身份 UUID。

新表由 ``Base.metadata.create_all`` 直接创建（create_all 幂等）；无需 ALTER。
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text

from vmtools_next.data.db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ModUserSettingsModel(Base):
    """用户级 Mod 设置（网站账号维度，多设备共享同一份）。"""

    __tablename__ = "mod_user_settings"

    user_id = Column(String, ForeignKey("users.id"), primary_key=True)
    schema_version = Column(Integer, nullable=False, default=0)
    # 乐观锁：保存成功 = version + 1；UPDATE ... WHERE version=baseVersion 守卫并发
    version = Column(Integer, nullable=False, default=0)
    settings_json = Column(Text, nullable=False, default="{}")
    updated_by_mc_uuid = Column(String, nullable=False, default="")
    updated_at = Column(DateTime, nullable=False, default=_utcnow)
