"""Site-admin user management API (member management).

Allows the site_admin to list all registered users, approve/reject pending
registration requests, and edit every member's status / role.

Prefix: /api/admin/users  (site_admin only)
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_db, require_site_admin
from vmtools_next.data.models.auth import OrganizationModel, UserModel

router = APIRouter(prefix="/api/admin/users", tags=["admin"])

VALID_STATUS = {"pending", "approved", "rejected", "banned"}
# 权限组重构后：站点管理员 / 管理员 / 用户 / 访客（org_member、org_admin 已废弃）
VALID_ROLES = {"site_admin", "admin", "user", "guest"}


class UserUpdateRequest(BaseModel):
    status: str | None = None
    role: str | None = None
    # R6：显式改绑组织（传 null/"" 清空）。用 model_fields_set 区分「未提供」。
    organization_id: str | None = None
    # R6：组织申请审核动作；只有显式 approve 才把 requested_organization_id 转正
    org_action: Literal["approve", "reject"] | None = None


class UserOut(BaseModel):
    id: str
    game_id: str
    display_name: str
    role: str
    status: str
    organization_id: str | None = None
    organization_name: str | None = None
    requested_organization_id: str | None = None
    requested_organization_name: str | None = None
    created_at: datetime | None = None
    approved_at: datetime | None = None
    last_seen_at: datetime | None = None  # 上次上线时间（最近一次访问网页/登录）


def _serialize(u: UserModel, org_names: dict[str, str] | None = None) -> UserOut:
    names = org_names or {}
    return UserOut(
        id=u.id,
        game_id=u.game_id,
        display_name=u.display_name,
        role=u.role,
        status=u.status,
        organization_id=u.organization_id,
        organization_name=names.get(u.organization_id) if u.organization_id else None,
        requested_organization_id=u.requested_organization_id,
        requested_organization_name=(
            names.get(u.requested_organization_id) if u.requested_organization_id else None
        ),
        created_at=u.created_at,
        approved_at=u.approved_at,
        last_seen_at=u.last_seen_at,
    )


def _org_name_map(db: Session, users: list[UserModel]) -> dict[str, str]:
    """批量查询用户组织/申请组织的名称（避免 N+1）。"""
    ids = {u.organization_id for u in users if u.organization_id}
    ids |= {u.requested_organization_id for u in users if u.requested_organization_id}
    if not ids:
        return {}
    rows = (
        db.query(OrganizationModel.id, OrganizationModel.name)
        .filter(OrganizationModel.id.in_(ids))
        .all()
    )
    return {row[0]: row[1] for row in rows}


@router.get("", response_model=list[UserOut])
def list_users(
    status: str | None = None,
    org_pending: bool | None = None,
    db: Session = Depends(get_db),
    admin: UserModel = Depends(require_site_admin),
):
    """List all registered users, optionally filtered by status."""
    q = db.query(UserModel)
    if status:
        if status not in VALID_STATUS:
            raise HTTPException(400, f"Invalid status filter: {status}")
        q = q.filter(UserModel.status == status)
    # R6：「待审组织」是独立维度（与 status=approved 重合，不能塞进「待审批」）。
    if org_pending is True:
        q = q.filter(UserModel.requested_organization_id.isnot(None))
    elif org_pending is False:
        q = q.filter(UserModel.requested_organization_id.is_(None))
    users = q.order_by(UserModel.created_at.desc()).all()
    names = _org_name_map(db, users)
    return [_serialize(u, names) for u in users]


@router.patch("/{user_id}", response_model=UserOut)
def update_user(
    user_id: str,
    data: UserUpdateRequest,
    db: Session = Depends(get_db),
    admin: UserModel = Depends(require_site_admin),
):
    """Approve/reject a registration, ban a member, or change a role."""
    user = db.query(UserModel).filter(UserModel.id == user_id).first()
    if not user:
        raise HTTPException(404, "User not found")

    fields_set = data.model_fields_set
    if (
        data.status is None
        and data.role is None
        and data.org_action is None
        and "organization_id" not in fields_set
    ):
        raise HTTPException(400, "Nothing to update")

    # R6：组织申请审核——只有显式 org_action=approve 才把申请转正。
    # 仅修改 role/status 的路径绝不触碰 requested_organization_id。
    if data.org_action is not None:
        if not user.requested_organization_id:
            raise HTTPException(400, "该成员没有待审的组织申请")
        if data.org_action == "approve":
            org = (
                db.query(OrganizationModel)
                .filter(OrganizationModel.id == user.requested_organization_id)
                .first()
            )
            if not org:
                raise HTTPException(400, "申请的组织不存在")
            user.organization_id = user.requested_organization_id
            user.requested_organization_id = None
        else:  # reject：只清申请，不影响账号状态（仍可登录）
            user.requested_organization_id = None

    # R6：显式改绑/清空所属组织——model_fields_set 区分「未提供」与显式 null/""。
    if "organization_id" in fields_set:
        raw_org_id = data.organization_id
        new_org_id = (raw_org_id or "").strip() if isinstance(raw_org_id, str) else None
        if new_org_id:
            if not db.query(OrganizationModel).filter(OrganizationModel.id == new_org_id).first():
                raise HTTPException(400, "Organization not found")
            user.organization_id = new_org_id
        else:
            user.organization_id = None

    if data.status is not None:
        if data.status not in VALID_STATUS:
            raise HTTPException(400, f"Invalid status: {data.status}")
        # 禁止管理员封禁/停用自己，以及把最后一个启用中的站点管理员改为非 approved
        if user.id == admin.id and data.status != "approved":
            raise HTTPException(400, "不能修改当前登录管理员账号的启用状态")
        if user.role == "site_admin" and data.status != "approved":
            other_active = (
                db.query(UserModel)
                .filter(
                    UserModel.role == "site_admin",
                    UserModel.status == "approved",
                    UserModel.id != user.id,
                )
                .count()
            )
            if other_active <= 0:
                raise HTTPException(400, "不能禁用最后一个启用中的站点管理员")
        user.status = data.status
        if data.status == "approved" and not user.approved_at:
            user.approved_at = datetime.now(timezone.utc)
            user.approved_by = admin.id
        elif data.status == "pending":
            user.approved_at = None
            user.approved_by = None

    if data.role is not None:
        if data.role not in VALID_ROLES:
            raise HTTPException(400, f"Invalid role: {data.role}")
        # Never demote the last active site_admin（含自我降权）— 否则管理入口会被永久锁死
        if user.id == admin.id and data.role != "site_admin":
            raise HTTPException(400, "不能降级当前登录的站点管理员账号")
        if user.role == "site_admin" and data.role != "site_admin":
            site_admin_count = (
                db.query(UserModel)
                .filter(
                    UserModel.role == "site_admin",
                    UserModel.status == "approved",
                    UserModel.id != user.id,
                )
                .count()
            )
            if site_admin_count <= 0:
                raise HTTPException(400, "Cannot demote the last site admin")
        user.role = data.role

    db.commit()
    db.refresh(user)
    return _serialize(user, _org_name_map(db, [user]))


@router.delete("/{user_id}")
def delete_user(
    user_id: str,
    db: Session = Depends(get_db),
    admin: UserModel = Depends(require_site_admin),
):
    """删除成员（仅 site_admin）。

    保护：不能删除最后一个 site_admin（避免全员锁死）；
    不能删除自己（防止管理员误删当前会话）。
    """
    user = db.query(UserModel).filter(UserModel.id == user_id).first()
    if not user:
        raise HTTPException(404, "User not found")

    if user.id == admin.id:
        raise HTTPException(400, "不能删除当前登录的管理员账号")

    if user.role == "site_admin":
        site_admin_count = (
            db.query(UserModel).filter(UserModel.role == "site_admin").count()
        )
        if site_admin_count <= 1:
            raise HTTPException(400, "不能删除最后一个站点管理员")

    db.delete(user)
    db.commit()
    return {"status": "deleted", "user_id": user_id, "game_id": user.game_id}
