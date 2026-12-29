"""综合物资中心（ACE-C）API —— prefix ``/api/material-center``。

全部接口 ``Depends(require_admin)``（router-level dependency，admin / site_admin 可访问）。
严格对齐已完成的前端 ``frontend/src/api/materialCenter.ts`` 与
``frontend/src/views/MaterialCenterView.vue`` 的字段与调用形状。

路由一览：
- ``GET    /overview``
- ``GET    /points?point_type=`` / ``POST /points`` / ``PUT /points/{point_id}``
  / ``DELETE /points/{point_id}`` / ``POST /points/sync-warehouse/{warehouse_id}``
- ``POST   /points/{point_id}/containers`` / ``PUT /containers/{container_id}``
  / ``DELETE /containers/{container_id}``
- ``POST   /machines/{point_id}/check-lamp`` / ``toggle`` / ``afk``
- ``GET    /ledger`` / ``POST /ledger/reconcile``
- ``GET    /rules`` / ``POST /rules`` / ``PUT /rules/{rule_id}`` / ``DELETE /rules/{rule_id}``
  / ``POST /rules/evaluate``
- ``GET    /jobs`` / ``POST /jobs`` / ``POST /jobs/{job_id}/cancel``
  / ``POST /jobs/emergency-stop``

**不实现自动合成 / 自动采集**。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_db, require_admin
from vmtools_next.core.material_center import ledger, machine_monitor, transport_engine
from vmtools_next.data.models.material_center import (
    MaterialPointContainerModel,
    MaterialPointModel,
    MaterialTransportJobModel,
    MaterialTransportRuleModel,
    new_container_id,
    new_point_id,
    new_rule_id,
)
from vmtools_next.data.models.warehouse import StorageZoneModel, WarehouseModel

router = APIRouter(
    prefix="/api/material-center",
    tags=["material-center"],
    dependencies=[Depends(require_admin)],
)

POINT_TYPES = ("warehouse", "machine", "other")
CONTAINER_ROLES = ("pickup", "dropoff", "input", "output")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _err(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _get_point_or_404(db: Session, point_id: str) -> MaterialPointModel:
    p = db.query(MaterialPointModel).filter(MaterialPointModel.id == point_id).first()
    if p is None:
        raise _err(404, "point_not_found", f"物流点不存在: {point_id}")
    return p


# =====================================================================
# 序列化
# =====================================================================

def _parse_item_filter(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw if str(x or "").strip()]
    try:
        data = json.loads(raw or "[]")
        if isinstance(data, list):
            return [str(x) for x in data if str(x or "").strip()]
    except Exception:
        pass
    return []


def _dump_item_filter(values: Optional[list[str]]) -> str:
    return json.dumps([str(x).strip() for x in (values or []) if str(x).strip()],
                      ensure_ascii=False)


def _container_dict(c: MaterialPointContainerModel) -> dict[str, Any]:
    return {
        "id": c.id,
        "point_id": c.point_id,
        "role": c.role,
        "x": int(c.x or 0),
        "y": int(c.y or 0),
        "z": int(c.z or 0),
        "item_filter": _parse_item_filter(c.item_filter),
        "priority": int(c.priority or 0),
    }


def _zone_dict(z: StorageZoneModel) -> dict[str, Any]:
    """物流点「范围」直接透出现有 StorageZone（不复制、不双存）。"""
    return {
        "zone_id": z.zone_id,
        "warehouse_fk": z.warehouse_fk,
        "name": z.name or "",
        "range_min_x": z.range_min_x, "range_min_y": z.range_min_y, "range_min_z": z.range_min_z,
        "range_max_x": z.range_max_x, "range_max_y": z.range_max_y, "range_max_z": z.range_max_z,
    }


def _point_dict(db: Session, p: MaterialPointModel) -> dict[str, Any]:
    containers = (
        db.query(MaterialPointContainerModel)
        .filter(MaterialPointContainerModel.point_id == p.id)
        .order_by(MaterialPointContainerModel.priority.desc(),
                  MaterialPointContainerModel.created_at.asc())
        .all()
    )
    zones: list[dict[str, Any]] = []
    if p.warehouse_id:
        zrows = (
            db.query(StorageZoneModel)
            .filter(StorageZoneModel.warehouse_fk == p.warehouse_id)
            .all()
        )
        zones = [_zone_dict(z) for z in zrows]
    return {
        "id": p.id,
        "name": p.name or "",
        "point_type": p.point_type or "other",
        "warehouse_id": p.warehouse_id,
        "dimension": p.dimension or "minecraft:overworld",
        "x": p.x, "y": p.y, "z": p.z,
        "teleport_cmd": p.teleport_cmd or "",
        "switch_x": p.switch_x, "switch_y": p.switch_y, "switch_z": p.switch_z,
        "lamp_x": p.lamp_x, "lamp_y": p.lamp_y, "lamp_z": p.lamp_z,
        "keep_loaded": bool(p.keep_loaded),
        "afk_bot_id": p.afk_bot_id,
        "machine_status": p.machine_status or "off",
        "note": p.note or "",
        "containers": [_container_dict(c) for c in containers],
        "storage_zones": zones,
        "created_at": _iso(p.created_at),
        "updated_at": _iso(p.updated_at),
    }


def _rule_dict(r: MaterialTransportRuleModel) -> dict[str, Any]:
    return {
        "id": r.id,
        "name": r.name or "",
        "enabled": bool(r.enabled),
        "source_point_id": r.source_point_id or "",
        "target_point_id": r.target_point_id or "",
        "item_id": r.item_id or "",
        "threshold": int(r.threshold or 0),
        "transfer_count": int(r.transfer_count or 0),
        "hysteresis_buffer": int(r.hysteresis_buffer or 0),
        "cooldown_s": int(r.cooldown_s or 0),
        "max_per_hour": int(r.max_per_hour or 0),
        "priority": int(r.priority or 0),
        "last_triggered_at": _iso(r.last_triggered_at),
        "last_note": r.last_note or "",
    }


# =====================================================================
# Pydantic 请求体（字段名严格对齐 frontend materialCenter.ts，snake_case）
# =====================================================================

class PointCreate(BaseModel):
    name: str = ""
    point_type: Literal["warehouse", "machine", "other"] = "other"
    warehouse_id: Optional[str] = None
    dimension: str = "minecraft:overworld"
    x: Optional[int] = None
    y: Optional[int] = None
    z: Optional[int] = None
    teleport_cmd: str = ""
    switch_x: Optional[int] = None
    switch_y: Optional[int] = None
    switch_z: Optional[int] = None
    lamp_x: Optional[int] = None
    lamp_y: Optional[int] = None
    lamp_z: Optional[int] = None
    keep_loaded: bool = False
    afk_bot_id: Optional[str] = None
    note: str = ""


class PointUpdate(BaseModel):
    name: Optional[str] = None
    point_type: Optional[Literal["warehouse", "machine", "other"]] = None
    warehouse_id: Optional[str] = None
    dimension: Optional[str] = None
    x: Optional[int] = None
    y: Optional[int] = None
    z: Optional[int] = None
    teleport_cmd: Optional[str] = None
    switch_x: Optional[int] = None
    switch_y: Optional[int] = None
    switch_z: Optional[int] = None
    lamp_x: Optional[int] = None
    lamp_y: Optional[int] = None
    lamp_z: Optional[int] = None
    keep_loaded: Optional[bool] = None
    afk_bot_id: Optional[str] = None
    note: Optional[str] = None


class ContainerCreate(BaseModel):
    role: Literal["pickup", "dropoff", "input", "output"] = "pickup"
    x: int = 0
    y: int = 0
    z: int = 0
    item_filter: list[str] = []
    priority: int = 0


class ContainerUpdate(BaseModel):
    role: Optional[Literal["pickup", "dropoff", "input", "output"]] = None
    x: Optional[int] = None
    y: Optional[int] = None
    z: Optional[int] = None
    item_filter: Optional[list[str]] = None
    priority: Optional[int] = None


class MachineCheckRequest(BaseModel):
    """可选：直接给红石灯读数（方便测试/前端模拟）；不传则走已注入的 read_block。"""

    lit: Optional[bool] = None


class MachineToggleRequest(BaseModel):
    action: str = "toggle"  # on | off | toggle
    bot_id: Optional[str] = None
    dry_run: bool = True


class MachineAfkRequest(BaseModel):
    enable: bool = True
    bot_id: Optional[str] = None
    dry_run: bool = True


class ReconcileRequest(BaseModel):
    point_id: Optional[str] = None


class RuleCreate(BaseModel):
    name: str = ""
    enabled: bool = True
    source_point_id: str = ""
    target_point_id: str = ""
    item_id: str = ""
    threshold: int = 64
    transfer_count: int = 64
    hysteresis_buffer: int = 16
    cooldown_s: int = 60
    max_per_hour: int = 10
    priority: int = 0


class RuleUpdate(BaseModel):
    name: Optional[str] = None
    enabled: Optional[bool] = None
    source_point_id: Optional[str] = None
    target_point_id: Optional[str] = None
    item_id: Optional[str] = None
    threshold: Optional[int] = None
    transfer_count: Optional[int] = None
    hysteresis_buffer: Optional[int] = None
    cooldown_s: Optional[int] = None
    max_per_hour: Optional[int] = None
    priority: Optional[int] = None


class EvaluateRequest(BaseModel):
    dry_run: bool = True


class JobCreate(BaseModel):
    source_point_id: str
    target_point_id: str
    item_id: str
    count: int = 0
    bot_id: Optional[str] = None


class OkResponse(BaseModel):
    ok: bool = True


# =====================================================================
# 总览
# =====================================================================

@router.get("/overview")
def get_overview(db: Session = Depends(get_db)):
    """总览 KPI + 每个 Bot 当前动作文本。"""
    return transport_engine.build_overview(db)


# =====================================================================
# 物流点 / 机器 与 容器
# =====================================================================

@router.get("/points")
def list_points(point_type: Optional[str] = Query(default=None),
                db: Session = Depends(get_db)):
    q = db.query(MaterialPointModel)
    if point_type:
        q = q.filter(MaterialPointModel.point_type == point_type)
    rows = q.order_by(MaterialPointModel.created_at.asc()).all()
    return {"items": [_point_dict(db, p) for p in rows]}


@router.post("/points")
def create_point(payload: PointCreate, db: Session = Depends(get_db)):
    if payload.point_type not in POINT_TYPES:
        raise _err(400, "invalid_point_type", "point_type 必须 warehouse|machine|other")
    if not (payload.name or "").strip():
        raise _err(400, "name_required", "物流点名称不能为空")
    now = _utcnow()
    p = MaterialPointModel(
        id=new_point_id(),
        name=payload.name.strip(),
        point_type=payload.point_type,
        warehouse_id=payload.warehouse_id,
        dimension=payload.dimension or "minecraft:overworld",
        x=payload.x, y=payload.y, z=payload.z,
        teleport_cmd=payload.teleport_cmd or "",
        switch_x=payload.switch_x, switch_y=payload.switch_y, switch_z=payload.switch_z,
        lamp_x=payload.lamp_x, lamp_y=payload.lamp_y, lamp_z=payload.lamp_z,
        keep_loaded=bool(payload.keep_loaded),
        afk_bot_id=payload.afk_bot_id,
        machine_status=("off" if payload.point_type == "machine" else "off"),
        note=payload.note or "",
        created_at=now, updated_at=now,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return _point_dict(db, p)


@router.put("/points/{point_id}")
def update_point(point_id: str, payload: PointUpdate, db: Session = Depends(get_db)):
    p = _get_point_or_404(db, point_id)
    data = payload.model_dump(exclude_unset=True)
    for field, value in data.items():
        if field == "name" and isinstance(value, str):
            value = value.strip()
        setattr(p, field, value)
    p.updated_at = _utcnow()
    db.commit()
    db.refresh(p)
    return _point_dict(db, p)


@router.delete("/points/{point_id}")
def delete_point(point_id: str, db: Session = Depends(get_db)):
    p = _get_point_or_404(db, point_id)
    db.query(MaterialPointContainerModel).filter(
        MaterialPointContainerModel.point_id == point_id
    ).delete(synchronize_session=False)
    db.delete(p)
    db.commit()
    return {"ok": True}


@router.post("/points/sync-warehouse/{warehouse_id}")
def sync_warehouse(warehouse_id: str, db: Session = Depends(get_db)):
    """从现有仓库同步一个物流点：只存 warehouse_id 引用，绝不复制仓库数据。

    1) 已存在同一 warehouse_id 的物流点 → 更新名称/传送到仓库当前值（幂等，不重复建）；
    2) 不存在 → 新建 point_type=warehouse 的物流点（坐标取首个 storage_zone 的几何中心）。
    仓库范围仍由现有 ``storage_zones`` 提供（响应中 ``storage_zones`` 透出，未复制）。
    """
    wh = db.query(WarehouseModel).filter(WarehouseModel.warehouse_id == warehouse_id).first()
    if wh is None:
        raise _err(404, "warehouse_not_found", f"仓库不存在: {warehouse_id}")

    p = (
        db.query(MaterialPointModel)
        .filter(MaterialPointModel.warehouse_id == warehouse_id)
        .first()
    )
    zones = db.query(StorageZoneModel).filter(StorageZoneModel.warehouse_fk == warehouse_id).all()
    center = (0, 0, 0)
    if zones:
        z = zones[0]
        center = (
            (int(z.range_min_x or 0) + int(z.range_max_x or 0)) // 2,
            (int(z.range_min_y or 0) + int(z.range_max_y or 0)) // 2,
            (int(z.range_min_z or 0) + int(z.range_max_z or 0)) // 2,
        )
    now = _utcnow()
    if p is None:
        p = MaterialPointModel(
            id=new_point_id(),
            name=(wh.name or wh.warehouse_id),
            point_type="warehouse",
            warehouse_id=warehouse_id,
            dimension="minecraft:overworld",
            x=center[0], y=center[1], z=center[2],
            teleport_cmd=wh.logistics_teleport_cmd or "",
            keep_loaded=False, afk_bot_id=None,
            machine_status="off",
            note="从现有仓库同步",
            created_at=now, updated_at=now,
        )
        db.add(p)
    else:
        if not p.name:
            p.name = wh.name or wh.warehouse_id
        p.point_type = "warehouse"
        p.teleport_cmd = wh.logistics_teleport_cmd or p.teleport_cmd or ""
        p.updated_at = now
    db.commit()
    db.refresh(p)
    return _point_dict(db, p)


@router.post("/points/{point_id}/containers")
def add_container(point_id: str, payload: ContainerCreate, db: Session = Depends(get_db)):
    _get_point_or_404(db, point_id)
    if payload.role not in CONTAINER_ROLES:
        raise _err(400, "invalid_role", "role 必须 pickup|dropoff|input|output")
    c = MaterialPointContainerModel(
        id=new_container_id(), point_id=point_id, role=payload.role,
        x=int(payload.x), y=int(payload.y), z=int(payload.z),
        item_filter=_dump_item_filter(payload.item_filter),
        priority=int(payload.priority),
        created_at=_utcnow(),
    )
    db.add(c)
    db.commit()
    db.refresh(c)
    return _container_dict(c)


@router.put("/containers/{container_id}")
def update_container(container_id: str, payload: ContainerUpdate, db: Session = Depends(get_db)):
    c = (
        db.query(MaterialPointContainerModel)
        .filter(MaterialPointContainerModel.id == container_id)
        .first()
    )
    if c is None:
        raise _err(404, "container_not_found", f"箱子不存在: {container_id}")
    data = payload.model_dump(exclude_unset=True)
    for field, value in data.items():
        if field == "item_filter":
            c.item_filter = _dump_item_filter(value)
        else:
            setattr(c, field, value)
    db.commit()
    db.refresh(c)
    return _container_dict(c)


@router.delete("/containers/{container_id}")
def delete_container(container_id: str, db: Session = Depends(get_db)):
    c = (
        db.query(MaterialPointContainerModel)
        .filter(MaterialPointContainerModel.id == container_id)
        .first()
    )
    if c is None:
        raise _err(404, "container_not_found", f"箱子不存在: {container_id}")
    db.delete(c)
    db.commit()
    return {"ok": True}


# =====================================================================
# 机器：红石灯 / 拉杆 / 挂假人
# =====================================================================

@router.post("/machines/{point_id}/check-lamp")
def check_lamp(point_id: str, payload: Optional[MachineCheckRequest] = None,
               db: Session = Depends(get_db)):
    p = _get_point_or_404(db, point_id)
    if payload is not None and payload.lit is not None:
        lit = bool(payload.lit)
        res = machine_monitor.check_lamp(p, read_block=lambda *_: {"lit": lit})
    else:
        res = machine_monitor.check_lamp(p)
    p.updated_at = _utcnow()
    db.commit()
    return res


@router.post("/machines/{point_id}/toggle")
def toggle_machine(point_id: str, payload: MachineToggleRequest,
                   db: Session = Depends(get_db)):
    p = _get_point_or_404(db, point_id)
    res = machine_monitor.toggle_switch(
        p, payload.action, bot_id=payload.bot_id, gateway=None, dry_run=payload.dry_run
    )
    p.updated_at = _utcnow()
    db.commit()
    return res


@router.post("/machines/{point_id}/afk")
def machine_afk(point_id: str, payload: MachineAfkRequest, db: Session = Depends(get_db)):
    p = _get_point_or_404(db, point_id)
    res = machine_monitor.request_afk(
        p, payload.enable, bot_id=payload.bot_id, gateway=None, dry_run=payload.dry_run
    )
    p.updated_at = _utcnow()
    db.commit()
    return res


# =====================================================================
# 库存台账 / 对账
# =====================================================================

@router.get("/ledger")
def get_ledger(
    point_id: Optional[str] = Query(default=None),
    item_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    db: Session = Depends(get_db),
):
    rows = ledger.list_movements(
        db, point_id=point_id, item_id=item_id, status=status, limit=limit
    )
    summary = ledger.summarize(db, point_id=point_id, item_id=item_id)
    return {"items": [ledger.movement_to_dict(m) for m in rows], "summary": summary}


@router.post("/ledger/reconcile")
def reconcile_ledger(payload: Optional[ReconcileRequest] = None,
                     db: Session = Depends(get_db)):
    point_id = payload.point_id if payload else None
    return ledger.reconcile(db, point_id=point_id)


# =====================================================================
# 低库存规则
# =====================================================================

@router.get("/rules")
def list_rules(db: Session = Depends(get_db)):
    rows = (
        db.query(MaterialTransportRuleModel)
        .order_by(MaterialTransportRuleModel.priority.desc(),
                  MaterialTransportRuleModel.created_at.asc())
        .all()
    )
    return {"items": [_rule_dict(r) for r in rows]}


@router.post("/rules")
def create_rule(payload: RuleCreate, db: Session = Depends(get_db)):
    if not (payload.name or "").strip():
        raise _err(400, "name_required", "规则名称不能为空")
    if not payload.source_point_id or not payload.target_point_id:
        raise _err(400, "route_required", "来源点/目标点不能为空")
    if not payload.item_id.strip():
        raise _err(400, "item_required", "item_id 不能为空")
    now = _utcnow()
    r = MaterialTransportRuleModel(
        id=new_rule_id(),
        name=payload.name.strip(),
        enabled=bool(payload.enabled),
        source_point_id=payload.source_point_id,
        target_point_id=payload.target_point_id,
        item_id=payload.item_id.strip(),
        threshold=int(payload.threshold),
        transfer_count=int(payload.transfer_count),
        hysteresis_buffer=int(payload.hysteresis_buffer),
        cooldown_s=int(payload.cooldown_s),
        max_per_hour=int(payload.max_per_hour),
        priority=int(payload.priority),
        last_triggered_at=None, last_note="", hysteresis_locked=False,
        created_at=now, updated_at=now,
    )
    db.add(r)
    db.commit()
    db.refresh(r)
    return _rule_dict(r)


@router.put("/rules/{rule_id}")
def update_rule(rule_id: str, payload: RuleUpdate, db: Session = Depends(get_db)):
    r = db.query(MaterialTransportRuleModel).filter(MaterialTransportRuleModel.id == rule_id).first()
    if r is None:
        raise _err(404, "rule_not_found", f"规则不存在: {rule_id}")
    data = payload.model_dump(exclude_unset=True)
    for field, value in data.items():
        setattr(r, field, value)
    r.updated_at = _utcnow()
    db.commit()
    db.refresh(r)
    return _rule_dict(r)


@router.delete("/rules/{rule_id}")
def delete_rule(rule_id: str, db: Session = Depends(get_db)):
    r = db.query(MaterialTransportRuleModel).filter(MaterialTransportRuleModel.id == rule_id).first()
    if r is None:
        raise _err(404, "rule_not_found", f"规则不存在: {rule_id}")
    db.delete(r)
    db.commit()
    return {"ok": True}


@router.post("/rules/evaluate")
def evaluate_rules(payload: Optional[EvaluateRequest] = None, db: Session = Depends(get_db)):
    dry_run = True if payload is None else bool(payload.dry_run)
    result = transport_engine.evaluate_rules(db, dry_run=dry_run)
    if not dry_run:
        db.commit()
    return result


# =====================================================================
# 运输任务
# =====================================================================

@router.get("/jobs")
def list_jobs(status: Optional[str] = Query(default=None),
              limit: int = Query(default=100, ge=1, le=1000),
              db: Session = Depends(get_db)):
    q = db.query(MaterialTransportJobModel)
    if status:
        q = q.filter(MaterialTransportJobModel.status == status)
    rows = (
        q.order_by(MaterialTransportJobModel.created_at.desc(),
                   MaterialTransportJobModel.id.desc())
        .limit(limit)
        .all()
    )
    return {"items": [transport_engine.job_to_dict(j) for j in rows]}


@router.post("/jobs")
def create_job(payload: JobCreate, db: Session = Depends(get_db)):
    try:
        job = transport_engine.create_job(
            db,
            source_point_id=payload.source_point_id,
            target_point_id=payload.target_point_id,
            item_id=payload.item_id,
            count=payload.count,
            bot_id=payload.bot_id,
        )
    except transport_engine.TransportError as exc:
        raise _err(400, "job_invalid", str(exc))
    db.commit()
    db.refresh(job)
    return transport_engine.job_to_dict(job)


@router.post("/jobs/emergency-stop")
def emergency_stop(db: Session = Depends(get_db)):
    result = transport_engine.emergency_stop(db)
    db.commit()
    return result


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, db: Session = Depends(get_db)):
    try:
        job = transport_engine.cancel_job(db, job_id)
    except transport_engine.TransportError as exc:
        raise _err(404, "job_not_found", str(exc))
    db.commit()
    return transport_engine.job_to_dict(job)
