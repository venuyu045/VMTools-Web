"""Site-admin organization management API.

站点管理员维护组织（organization）的 CRUD。组织是仓库分组的可选项；
删除组织时只解除引用，**绝不**删除用户、仓库或仓库分组。

Prefix: /api/admin/organizations  (site_admin only)
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_db, require_site_admin
from vmtools_next.data.models.auth import OrganizationModel, UserModel, WarehouseGroupModel
from vmtools_next.data.models.warehouse import WarehouseModel

router = APIRouter(prefix="/api/admin/organizations", tags=["admin"])


class OrganizationCreate(BaseModel):
    name: str
    description: str = ""


class OrganizationUpdate(BaseModel):
    name: str | None = None
    description: str | None = None


class OrganizationOut(BaseModel):
    id: str
    name: str
    description: str = ""
    created_at: str | None = None
    created_by: str | None = None


def _serialize(org: OrganizationModel) -> OrganizationOut:
    return OrganizationOut(
        id=org.id,
        name=org.name,
        description=org.description or "",
        created_at=org.created_at.isoformat() if org.created_at else None,
        created_by=org.created_by,
    )


def _get_org(db: Session, org_id: str) -> OrganizationModel:
    org = db.query(OrganizationModel).filter(OrganizationModel.id == org_id).first()
    if not org:
        raise HTTPException(404, "Organization not found")
    return org


@router.get("", response_model=list[OrganizationOut])
def list_organizations(
    db: Session = Depends(get_db),
    admin: UserModel = Depends(require_site_admin),
):
    orgs = db.query(OrganizationModel).order_by(OrganizationModel.name.asc()).all()
    return [_serialize(o) for o in orgs]


@router.post("", response_model=OrganizationOut)
def create_organization(
    data: OrganizationCreate,
    db: Session = Depends(get_db),
    admin: UserModel = Depends(require_site_admin),
):
    name = (data.name or "").strip()
    if not name:
        raise HTTPException(400, "组织名称不能为空")
    if db.query(OrganizationModel).filter(OrganizationModel.name == name).first():
        raise HTTPException(400, "组织名称已存在")

    org = OrganizationModel(
        id=str(uuid.uuid4()),
        name=name,
        description=data.description or "",
        created_by=admin.id,
        created_at=datetime.now(timezone.utc),
    )
    db.add(org)
    db.commit()
    db.refresh(org)
    return _serialize(org)


@router.put("/{organization_id}", response_model=OrganizationOut)
def update_organization(
    organization_id: str,
    data: OrganizationUpdate,
    db: Session = Depends(get_db),
    admin: UserModel = Depends(require_site_admin),
):
    org = _get_org(db, organization_id)
    fields = data.model_fields_set
    if "name" in fields and data.name is not None:
        name = data.name.strip()
        if not name:
            raise HTTPException(400, "组织名称不能为空")
        dup = (
            db.query(OrganizationModel)
            .filter(OrganizationModel.name == name, OrganizationModel.id != org.id)
            .first()
        )
        if dup:
            raise HTTPException(400, "组织名称已存在")
        org.name = name
    if "description" in fields:
        org.description = data.description or ""
    db.commit()
    db.refresh(org)
    return _serialize(org)


@router.delete("/{organization_id}")
def delete_organization(
    organization_id: str,
    db: Session = Depends(get_db),
    admin: UserModel = Depends(require_site_admin),
):
    """删除组织：先显式解除所有引用，再删组织。

    ⚠️ 绝不能级联删除：warehouse_groups / warehouses / users 都保留，
    仅把引用该组织的字段置 NULL。OrganizationModel.groups 的
    delete-orphan cascade 也已在模型层移除（双保险）。
    """
    org = _get_org(db, organization_id)

    # 先显式解除引用（bulk update 不经过 ORM 关系级联）
    db.query(WarehouseGroupModel).filter(
        WarehouseGroupModel.organization_id == org.id
    ).update({WarehouseGroupModel.organization_id: None}, synchronize_session=False)
    db.query(WarehouseModel).filter(
        WarehouseModel.organization_id == org.id
    ).update({WarehouseModel.organization_id: None}, synchronize_session=False)
    db.query(UserModel).filter(
        UserModel.organization_id == org.id
    ).update({UserModel.organization_id: None}, synchronize_session=False)
    db.query(UserModel).filter(
        UserModel.requested_organization_id == org.id
    ).update({UserModel.requested_organization_id: None}, synchronize_session=False)

    db.delete(org)
    db.commit()
    return {"ok": True, "id": organization_id}
