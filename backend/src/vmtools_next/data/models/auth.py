"""Auth & organization ORM models (migrated from vmtools-backend).

Tables: users, organizations, warehouse_groups
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Column, String, Text, DateTime, ForeignKey, Index, Integer
from sqlalchemy.orm import relationship

from vmtools_next.data.db import Base


class OrganizationModel(Base):
    """An organization that owns warehouses and groups."""

    __tablename__ = "organizations"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False, unique=True)
    description = Column(Text, default="")
    created_by = Column(String, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    # ⚠️ 不要对 groups 使用 cascade="all, delete-orphan"：删除组织时绝不能把
    # warehouse_groups（以及其下 warehouse）连带删掉。组织删除由 admin_organizations
    # 路由显式把 group.organization_id / user.organization_id / warehouse.organization_id
    # 置 NULL 后再删组织。
    groups = relationship("WarehouseGroupModel", back_populates="organization")
    # users 表有两个指向 organizations 的 FK（organization_id / requested_organization_id），
    # 必须显式指定 foreign_keys，否则 SQLAlchemy 无法确定 join 条件（AmbiguousForeignKeysError）。
    members = relationship("UserModel", back_populates="organization", foreign_keys="UserModel.organization_id")
    warehouses = relationship("WarehouseModel", backref="organization")


class WarehouseGroupModel(Base):
    """A named group of warehouses within an organization."""

    __tablename__ = "warehouse_groups"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    # R7：分组不再强制隶属组织（历史表 organization_id NOT NULL 由 db.py 的轻量迁移重建为 nullable）
    organization_id = Column(String, ForeignKey("organizations.id"), nullable=True, index=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    # R7：分组排序（升序）与可选说明
    sort_order = Column(Integer, default=0, nullable=False)
    description = Column(Text, nullable=True)

    organization = relationship("OrganizationModel", back_populates="groups")
    warehouses = relationship("WarehouseModel", backref="group")


class UserModel(Base):
    """A registered user account.

    Roles: site_admin, admin, user, guest
    Status: pending, approved, rejected, banned
    """

    __tablename__ = "users"

    id = Column(String, primary_key=True)
    game_id = Column(String, nullable=False, unique=True, index=True)
    password_hash = Column(String, nullable=False)
    display_name = Column(String, default="")
    role = Column(String, default="guest", nullable=False)
    organization_id = Column(String, ForeignKey("organizations.id"), nullable=True, index=True)
    # R6：注册时选择的「申请加入」组织，仅管理员 org_action=approve 后才转正为 organization_id
    requested_organization_id = Column(String, ForeignKey("organizations.id"), nullable=True, index=True)
    status = Column(String, default="pending", nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    approved_at = Column(DateTime, nullable=True)
    approved_by = Column(String, nullable=True)
    # QQ 互联绑定：qq_openid 唯一（一个 QQ 只能注册一个账号）；qq_nickname 供展示
    qq_openid = Column(String, nullable=True, unique=True, index=True)
    qq_nickname = Column(String, nullable=True)
    # 上次上线时间 = 最近一次访问网页/登录的时间（成员管理「上次上线」列）
    last_seen_at = Column(DateTime, nullable=True)

    organization = relationship("OrganizationModel", back_populates="members", foreign_keys=[organization_id])
