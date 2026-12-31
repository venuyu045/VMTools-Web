"""Warehouse management API routes.

CRUD + materials / aisles / zones / scan-status, all scoped by organization
(site_admin → all, others → same org). Field names match the ORM model
(WarehouseModel) so the frontend contract is consistent.
"""
from __future__ import annotations

import json
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_db, get_current_user, get_optional_user, require_admin
from vmtools_next.core.item_names_zh import get_item_zh, search_zh_keywords
from vmtools_next.data.models.auth import UserModel, WarehouseGroupModel
from vmtools_next.data.models.warehouse import (
    ContainerItemDetailModel,
    MaterialItemModel,
    ScanStatusModel,
    StorageZoneModel,
    WarehouseModel,
    WarehouseScanComparisonModel,
    WarehouseScanSnapshotModel,
)

router = APIRouter(prefix="/api/warehouses", tags=["warehouses"])
materials_router = APIRouter(prefix="/api/materials", tags=["materials"])


# ── Schemas ─────────────────────────────────────────────────────────────

class WarehouseCreate(BaseModel):
    name: str
    teleport_cmd: Optional[str] = None
    logistics_enabled: bool = False
    logistics_teleport_cmd: Optional[str] = None
    aisle_lines: list = Field(default_factory=list)
    group_id: Optional[str] = None


class WarehouseUpdate(BaseModel):
    name: Optional[str] = None
    teleport_cmd: Optional[str] = None
    logistics_enabled: Optional[bool] = None
    aisle_lines: Optional[list] = None
    group_id: Optional[str] = None


class WarehouseResponse(BaseModel):
    warehouse_id: str
    name: str
    last_scan_time: Optional[str] = None
    container_count: int = 0
    total_items: int = 0
    material_count: int = 0  # 物品种类数（管理页简略数据用）
    aisle_lines: list = Field(default_factory=list)
    group_id: Optional[str] = None
    organization_id: Optional[str] = None
    logistics_enabled: bool = False
    logistics_teleport_cmd: Optional[str] = None
    teleport_cmd: Optional[str] = None  # 前往仓库的传送指令（与 logistics_teleport_cmd 同值）


class WarehouseGroupCreate(BaseModel):
    name: str
    description: Optional[str] = ""
    sort_order: int = 0
    organization_id: Optional[str] = None


class WarehouseGroupUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    sort_order: Optional[int] = None


class WarehouseGroupResponse(BaseModel):
    id: str
    name: str
    description: str = ""
    sort_order: int = 0
    organization_id: Optional[str] = None
    warehouse_count: int = 0
    warehouseCount: int = 0  # 兼容 camelCase 约定（与 warehouse_count 同值）
    created_at: Optional[str] = None


class MaterialResponse(BaseModel):
    item_id: str
    display_name: str
    item_name_zh: str = ""
    count: int


class MaterialsPage(BaseModel):
    items: list[MaterialResponse]
    total: int
    page: int
    page_size: int


class ZoneCreate(BaseModel):
    name: str = ""
    range_min_x: int = 0
    range_min_y: int = 0
    range_min_z: int = 0
    range_max_x: int = 0
    range_max_y: int = 0
    range_max_z: int = 0
    aisle_lines: list = Field(default_factory=list)


class ZoneUpdate(BaseModel):
    name: Optional[str] = None
    range_min_x: Optional[int] = None
    range_min_y: Optional[int] = None
    range_min_z: Optional[int] = None
    range_max_x: Optional[int] = None
    range_max_y: Optional[int] = None
    range_max_z: Optional[int] = None
    aisle_lines: Optional[list] = None


class ZoneResponse(BaseModel):
    zone_id: str
    warehouse_fk: str
    name: str
    range_min_x: int
    range_min_y: int
    range_min_z: int
    range_max_x: int
    range_max_y: int
    range_max_z: int
    aisle_lines: list = Field(default_factory=list)
    created_at: Optional[str] = None


class ScanStatusResponse(BaseModel):
    warehouse_id: str
    status: str
    progress: float
    current_pos: Optional[str] = None
    total_containers: int
    scanned_containers: int
    failed_containers: int
    items_scanned: int = 0
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    speed: float = 0.0
    eta_seconds: Optional[float] = None
    elapsed_seconds: Optional[float] = None
    concurrency: Optional[int] = None


class ScanDiffSummary(BaseModel):
    """与上次扫描对比的汇总计数（按物品种类数）。"""
    added: int = 0
    removed: int = 0
    increased: int = 0
    decreased: int = 0
    unchanged: int = 0


class ScanDiffItem(BaseModel):
    """单个有变化的物品：before=上次数量，after=本次数量，delta=after-before。"""
    item_id: str
    display_name: str = ""
    item_name_zh: str = ""
    before: int = 0
    after: int = 0
    delta: int = 0
    change: str = ""  # added | removed | increased | decreased


class ScanDiffResponse(BaseModel):
    warehouse_id: str
    has_previous: bool = False
    prev_scan_time: Optional[str] = None
    cur_scan_time: Optional[str] = None
    summary: ScanDiffSummary = Field(default_factory=ScanDiffSummary)
    items: list[ScanDiffItem] = Field(default_factory=list)


# ── 物品搜索（仓库状态页） ──

class ItemSearchContainer(BaseModel):
    x: int
    y: int
    z: int
    count: int = 0
    slot: int = -1
    updated_at: Optional[str] = None
    source: str = "scan"


class ContainerReportItem(BaseModel):
    item_id: str
    display_name: str = ""
    count: int = 0


class ContainerReportRequest(BaseModel):
    x: int
    y: int
    z: int
    partner_x: Optional[int] = None
    partner_y: Optional[int] = None
    partner_z: Optional[int] = None
    dimension: str = "minecraft:overworld"
    items: list[ContainerReportItem] = Field(default_factory=list)


class ItemSearchWarehouse(BaseModel):
    warehouse_id: str
    warehouse_name: str
    count: int = 0
    containers: list[ItemSearchContainer] = Field(default_factory=list)


class ItemSearchResult(BaseModel):
    item_id: str
    display_name: str
    item_name_zh: str
    total_count: int = 0
    warehouses: list[ItemSearchWarehouse] = Field(default_factory=list)


class ItemSearchPage(BaseModel):
    items: list[ItemSearchResult]
    total: int


# ── Helpers ─────────────────────────────────────────────────────────────

def _scoped_warehouse_query(db: Session, user: UserModel):
    """Warehouse query — organization isolation removed (all data visible)."""
    return db.query(WarehouseModel)


def _get_scoped_warehouse(db: Session, user: UserModel, warehouse_id: str) -> WarehouseModel:
    wh = _scoped_warehouse_query(db, user).filter(
        WarehouseModel.warehouse_id == warehouse_id).first()
    if not wh:
        raise HTTPException(404, "Warehouse not found")
    return wh


def _parse_aisle_lines(raw: Optional[str]) -> list:
    if not raw:
        return []
    try:
        value = json.loads(raw)
        return value if isinstance(value, list) else []
    except Exception:
        return []


def _material_counts(db: Session, wh_ids: list[str]) -> dict[str, int]:
    """批量统计每个仓库的物品种类数（material_items 行数）。"""
    if not wh_ids:
        return {}
    rows = db.query(
        MaterialItemModel.warehouse_fk,
        func.count(MaterialItemModel.id),
    ).filter(
        MaterialItemModel.warehouse_fk.in_(wh_ids),
    ).group_by(MaterialItemModel.warehouse_fk).all()
    return {wh_fk: int(c) for wh_fk, c in rows}


def _to_response(wh: WarehouseModel, material_count: int | None = None,
                 hide_teleport: bool = False) -> WarehouseResponse:
    """构造仓库响应。

    ⚠️ 2026-10-20 审查修复（中等·访客可读传送指令）：
      列表/详情接口用 get_optional_user（未登录可访问，供访客只读页），
      但原实现把 `logistics_teleport_cmd` / `teleport_cmd`（EssentialsX 传送指令
      原文，如 `/res tp xxx`）一并返回。这是**服务器内可执行指令**，与访客浏览
      库存的需求无关，泄露后可直接用于进入受限区域。
      修复：访客（user is None）时 hide_teleport=True，两个字段置 None；
      登录用户保持原样。
    """
    return WarehouseResponse(
        warehouse_id=wh.warehouse_id,
        name=wh.name,
        last_scan_time=wh.last_scan_time.isoformat() if wh.last_scan_time else None,
        container_count=wh.container_count or 0,
        total_items=wh.total_items or 0,
        material_count=material_count if material_count is not None else 0,
        aisle_lines=_parse_aisle_lines(wh.aisle_lines),
        group_id=wh.group_id,
        organization_id=wh.organization_id,
        logistics_enabled=wh.logistics_enabled,
        logistics_teleport_cmd=None if hide_teleport else wh.logistics_teleport_cmd,
        teleport_cmd=None if hide_teleport else wh.logistics_teleport_cmd,
    )


# ── Warehouse groups（R7）─────────────────────────────────────────────────
# ⚠️ 路由顺序：/groups 系列必须定义在 /{warehouse_id} 之前；否则 "/api/warehouses/groups"
#    会被 /{warehouse_id} 动态路由当作 warehouse_id 吃掉（404 Warehouse not found）。

def _group_response(g: WarehouseGroupModel, warehouse_count: int = 0) -> WarehouseGroupResponse:
    return WarehouseGroupResponse(
        id=g.id,
        name=g.name,
        description=g.description or "",
        sort_order=g.sort_order or 0,
        organization_id=g.organization_id,
        warehouse_count=warehouse_count,
        warehouseCount=warehouse_count,
        created_at=g.created_at.isoformat() if g.created_at else None,
    )


def _validate_group_id(db: Session, value: Optional[str]) -> Optional[str]:
    """group_id 校验：空/null → 未分组（None）；非空但不存在 → 400。"""
    if value is None:
        return None
    gid = str(value).strip()
    if not gid:
        return None
    if not db.query(WarehouseGroupModel).filter(WarehouseGroupModel.id == gid).first():
        raise HTTPException(400, "仓库分组不存在")
    return gid


def _group_counts(db: Session) -> dict[str, int]:
    rows = (
        db.query(WarehouseModel.group_id, func.count(WarehouseModel.warehouse_id))
        .filter(WarehouseModel.group_id.isnot(None))
        .group_by(WarehouseModel.group_id)
        .all()
    )
    return {row[0]: int(row[1]) for row in rows}


@router.get("/groups", response_model=list[WarehouseGroupResponse])
def list_warehouse_groups(db: Session = Depends(get_db), user=Depends(get_optional_user)):
    """仓库分组列表（访客/登录可读），按 sort_order, name 排序，带仓库数量。"""
    groups = (
        db.query(WarehouseGroupModel)
        .order_by(WarehouseGroupModel.sort_order.asc(), WarehouseGroupModel.name.asc())
        .all()
    )
    counts = _group_counts(db)
    return [_group_response(g, counts.get(g.id, 0)) for g in groups]


@router.post("/groups", response_model=WarehouseGroupResponse)
def create_warehouse_group(
    data: WarehouseGroupCreate,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    name = (data.name or "").strip()
    if not name:
        raise HTTPException(400, "分组名称不能为空")
    group = WarehouseGroupModel(
        id=str(uuid.uuid4()),
        name=name,
        description=data.description or "",
        sort_order=data.sort_order if data.sort_order is not None else 0,
        organization_id=data.organization_id or None,
    )
    db.add(group)
    db.commit()
    db.refresh(group)
    return _group_response(group, 0)


@router.put("/groups/{group_id}", response_model=WarehouseGroupResponse)
def update_warehouse_group(
    group_id: str,
    data: WarehouseGroupUpdate,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    group = db.query(WarehouseGroupModel).filter(WarehouseGroupModel.id == group_id).first()
    if not group:
        raise HTTPException(404, "Warehouse group not found")
    fields = data.model_fields_set
    if "name" in fields and data.name is not None:
        name = data.name.strip()
        if not name:
            raise HTTPException(400, "分组名称不能为空")
        group.name = name
    if "description" in fields:
        group.description = data.description or ""
    if "sort_order" in fields and data.sort_order is not None:
        group.sort_order = data.sort_order
    db.commit()
    db.refresh(group)
    return _group_response(group, _group_counts(db).get(group.id, 0))


@router.delete("/groups/{group_id}")
def delete_warehouse_group(
    group_id: str,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """删除分组：该组下仓库 group_id 置 NULL（归入「未分组」），绝不删仓库。"""
    group = db.query(WarehouseGroupModel).filter(WarehouseGroupModel.id == group_id).first()
    if not group:
        raise HTTPException(404, "Warehouse group not found")
    affected = (
        db.query(WarehouseModel)
        .filter(WarehouseModel.group_id == group_id)
        .update({WarehouseModel.group_id: None}, synchronize_session=False)
    )
    db.delete(group)
    db.commit()
    return {"ok": True, "id": group_id, "affected_warehouses": affected}


# ── CRUD ────────────────────────────────────────────────────────────────

@router.get("", response_model=list[WarehouseResponse])
def list_warehouses(db: Session = Depends(get_db), user=Depends(get_optional_user)):
    whs = _scoped_warehouse_query(db, user).all()
    counts = _material_counts(db, [w.warehouse_id for w in whs])
    # 访客（user is None）不返回传送指令（见 _to_response 注释）
    hide = user is None
    return [_to_response(w, counts.get(w.warehouse_id, 0), hide_teleport=hide) for w in whs]


@router.post("", response_model=WarehouseResponse)
def create_warehouse(data: WarehouseCreate, db: Session = Depends(get_db),
                     user=Depends(get_current_user)):
    group_id = _validate_group_id(db, data.group_id)
    wh = WarehouseModel(
        warehouse_id=str(uuid.uuid4()),
        name=data.name,
        aisle_lines=json.dumps(data.aisle_lines or [], ensure_ascii=False),
        organization_id=user.organization_id,
        group_id=group_id,
        logistics_enabled=data.logistics_enabled,
        logistics_teleport_cmd=data.teleport_cmd or data.logistics_teleport_cmd,
    )
    db.add(wh)
    db.commit()
    db.refresh(wh)
    return _to_response(wh, 0)


@router.put("/{warehouse_id}", response_model=WarehouseResponse)
def update_warehouse(warehouse_id: str, data: WarehouseUpdate,
                     db: Session = Depends(get_db), user=Depends(require_admin)):
    """Update warehouse metadata (name / teleport_cmd / aisle_lines / logistics)."""
    wh = _get_scoped_warehouse(db, user, warehouse_id)
    if data.name is not None:
        wh.name = data.name
    if data.teleport_cmd is not None:
        wh.logistics_teleport_cmd = data.teleport_cmd
    if data.logistics_enabled is not None:
        wh.logistics_enabled = data.logistics_enabled
    if data.aisle_lines is not None:
        wh.aisle_lines = json.dumps(data.aisle_lines, ensure_ascii=False)
    if "group_id" in data.model_fields_set:
        wh.group_id = _validate_group_id(db, data.group_id)
    db.commit()
    db.refresh(wh)
    counts = _material_counts(db, [wh.warehouse_id])
    return _to_response(wh, counts.get(wh.warehouse_id, 0))


@router.get("/scan-queue")
async def list_scan_queue(db: Session = Depends(get_db),
                          user=Depends(get_current_user)):
    """返回扫描队列列表（由 ScanQueueManager 调度）。注意：须定义在 /{warehouse_id} 之前。"""
    from vmtools_next.main import get_scan_queue_manager
    qm = get_scan_queue_manager()
    if not qm:
        return {"items": []}
    items = await qm.list_queue()
    try:
        live_map = qm.get_all_live_progress() if hasattr(qm, "get_all_live_progress") else {}
        for it in items:
            live = live_map.get(str(it.get("warehouse_id") or ""))
            if live and str(live.get("queue_id") or "") == str(it.get("queue_id") or ""):
                if it.get("status") in ("running", "paused"):
                    it["scanned_containers"] = int(live.get("scanned", it.get("scanned_containers", 0)) or 0)
                    it["total_containers"] = int(live.get("total", it.get("total_containers", 0)) or 0)
                    it["items_scanned"] = int(live.get("items_scanned", it.get("items_scanned", 0)) or 0)
                    it["progress"] = float(live.get("progress", it.get("progress", 0.0)) or 0.0)
                it["speed"] = float(live.get("speed", 0.0) or 0.0)
                it["eta_seconds"] = live.get("eta_seconds")
                it["elapsed_seconds"] = live.get("elapsed_seconds")
                it["concurrency"] = live.get("concurrency")
    except Exception:
        pass
    return {"items": items}


@router.get("/items/search", response_model=ItemSearchPage)
def search_item_details(q: str = "", limit: int = 50,
                        db: Session = Depends(get_db),
                        user=Depends(get_optional_user)):
    """跨仓库搜索物品（中文名/英文名/item id 均可）。

    返回按「总储量降序」排序的物品列表；每个物品下按「仓库储量降序」列出仓库，
    并在有明细数据（重新扫描后）时列出每个仓库中存放该物品的箱子坐标与储量。
    """
    from collections import defaultdict
    q = (q or "").strip()
    limit = max(1, min(limit, 200))
    if not q:
        return ItemSearchPage(items=[], total=0)

    like = f"%{q}%"
    zh_ids = search_zh_keywords(q)  # 中文关键词 → item_id 候选（不带命名空间）
    # 匹配优先级：①精确 item_id（走索引）②item_id 前缀（minecraft: 带/不带，走索引）
    # ③中文关键词精确 in（走索引）④模糊 LIKE 兜底（'%q%' 无法走索引，仅兜底）
    conditions = [
        MaterialItemModel.item_id == q,
        MaterialItemModel.item_id.like(f"{q}%"),
        MaterialItemModel.item_id.like(f"minecraft:{q}%"),
        MaterialItemModel.item_id.like(like),
        MaterialItemModel.display_name.like(like),
    ]
    if zh_ids:
        # 兼容带/不带 minecraft: 前缀（仓库数据为 minecraft:xxx）
        prefixed = [f"minecraft:{k}" for k in zh_ids]
        conditions.append(MaterialItemModel.item_id.in_(set(zh_ids + prefixed)))
    # 性能：命中行按储量降序限量取回，避免大仓库全表物化后再截断（L1）
    rows = (
        db.query(MaterialItemModel).filter(or_(*conditions))
        .order_by(MaterialItemModel.count.desc())
        .limit(limit * 10).all()
    )

    # item_id → 仓库聚合 {warehouse_fk: count} + display_name
    wh_by_item: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    names: dict[str, str] = {}
    for r in rows:
        if not r.item_id:
            continue
        wh_by_item[r.item_id][r.warehouse_fk] += r.count or 0
        names.setdefault(r.item_id, r.display_name or r.item_id)

    if not wh_by_item:
        return ItemSearchPage(items=[], total=0)

    # 仓库名缓存
    whs = {w.warehouse_id: w for w in db.query(WarehouseModel).all()}

    # 有明细数据的 item → 箱子定位（container_item_details）
    # 性能优化：SQL 端按 (容器, 物品) 聚合 SUM(count)——detail 表历史高达 102 万行
    # （潜影盒展开 slot 混淆导致），逐行取回再 Python 组装会返回几十万行；
    # 聚合后每容器每物品仅一行，行数降到容器量级（全物品仓库 2 万容器 ≈ 2 万行）。
    detail_item_ids = list(wh_by_item.keys())
    detail_by_item: dict[str, list[tuple[str, int, int, int, int]]] = defaultdict(list)
    if detail_item_ids:
        from sqlalchemy import func as _f
        detail_rows = db.query(
            ContainerItemDetailModel.warehouse_fk,
            ContainerItemDetailModel.container_x,
            ContainerItemDetailModel.container_y,
            ContainerItemDetailModel.container_z,
            ContainerItemDetailModel.item_id,
            _f.sum(ContainerItemDetailModel.count),
            _f.max(ContainerItemDetailModel.updated_at),
            _f.max(ContainerItemDetailModel.source),
        ).filter(
            ContainerItemDetailModel.item_id.in_(detail_item_ids),
        ).group_by(
            ContainerItemDetailModel.warehouse_fk,
            ContainerItemDetailModel.container_x,
            ContainerItemDetailModel.container_y,
            ContainerItemDetailModel.container_z,
            ContainerItemDetailModel.item_id,
        ).all()
        for wh_fk, cx, cy, cz, ditem, dcount, d_updated, d_source in detail_rows:
            detail_by_item[ditem].append((
                wh_fk, cx, cy, cz, int(dcount or 0),
                d_updated.isoformat() if d_updated else None,
                d_source or "scan",
            ))

    # 组装结果，按总储量降序
    results: list[ItemSearchResult] = []
    for item_id, wh_counts in wh_by_item.items():
        total = sum(wh_counts.values())
        warehouse_list: list[ItemSearchWarehouse] = []
        for wh_fk, count in sorted(wh_counts.items(), key=lambda kv: kv[1], reverse=True):
            w = whs.get(wh_fk)
            containers = []
            # detail 聚合行：tuple (wh_fk, cx, cy, cz, count, updated_at, source)
            for d in sorted(detail_by_item.get(item_id, []),
                            key=lambda d: (d[0] != wh_fk, -d[4])):
                if d[0] == wh_fk:
                    containers.append(ItemSearchContainer(
                        x=d[1], y=d[2], z=d[3],
                        count=d[4], slot=-1,
                        updated_at=d[5],
                        source=d[6] or "scan",
                    ))
            warehouse_list.append(ItemSearchWarehouse(
                warehouse_id=wh_fk,
                warehouse_name=w.name if w else wh_fk[:8],
                count=count,
                containers=containers,
            ))
        results.append(ItemSearchResult(
            item_id=item_id,
            display_name=names[item_id],
            item_name_zh=get_item_zh(item_id, names[item_id]),
            total_count=total,
            warehouses=warehouse_list,
        ))

    results.sort(key=lambda r: r.total_count, reverse=True)
    return ItemSearchPage(items=results[:limit], total=len(results))


# ── 客户端开箱增量上报（Plan A） ──────────────────────────────────────────

import threading as _threading
import time as _time
from fastapi import Header as _Header

_REPORT_RATE_LOCK = _threading.Lock()
_REPORT_HITS: dict[str, list[float]] = {}
_REPORT_WINDOW_S = 60.0
_REPORT_MAX_PER_WINDOW = 120


def _resolve_reporter_identity(authorization: Optional[str], db: Optional[Session] = None) -> str:
    """校验 mod token（fashion/ping）或管理员网页 JWT，返回上报者标识。"""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Missing Bearer token")
    token = authorization[7:].strip()
    if not token:
        raise HTTPException(401, "Empty Bearer token")
    from vmtools_next.core.fashion_auth import (
        AUDIENCE_FASHION,
        AUDIENCE_PING,
        FashionAuthError,
        decode_token_any,
        decode_web_token,
    )
    try:
        claims = decode_token_any(token, audiences=(AUDIENCE_FASHION, AUDIENCE_PING))
        return str(claims.get("mcName") or claims.get("mcUuid") or claims.get("sub") or "mod")
    except FashionAuthError:
        pass
    try:
        web_claims = decode_web_token(token)
        user_id = str(web_claims.get("sub") or "")
        if not user_id or db is None:
            raise HTTPException(401, "Invalid or expired token")
        # 普通网页登录用户不得改写仓库库存：仅管理员可走网页 JWT 上报
        from vmtools_next.data.models.auth import UserModel
        user = db.query(UserModel).filter(UserModel.id == user_id).first()
        if not user or user.status != "approved" or user.role not in ("admin", "site_admin"):
            raise HTTPException(403, "仅 Mod 客户端或管理员可上报容器内容")
        return user_id
    except FashionAuthError:
        raise HTTPException(401, "Invalid or expired token")


def _check_report_rate_limit(reporter: str) -> None:
    now = _time.monotonic()
    with _REPORT_RATE_LOCK:
        hits = [t for t in _REPORT_HITS.get(reporter, []) if now - t < _REPORT_WINDOW_S]
        if len(hits) >= _REPORT_MAX_PER_WINDOW:
            raise HTTPException(429, "Too many container reports")
        hits.append(now)
        _REPORT_HITS[reporter] = hits


@router.post("/containers/report")
def report_container_contents(
    data: ContainerReportRequest,
    authorization: Optional[str] = _Header(default=None),
    db: Session = Depends(get_db),
):
    """接收玩家客户端开/关箱子后的单箱内容快照，做差量更新（Plan A）。"""
    from vmtools_next.core.warehouse_incremental import report_container_snapshot

    reporter = _resolve_reporter_identity(authorization, db)
    _check_report_rate_limit(reporter)
    return report_container_snapshot(
        db,
        x=data.x,
        y=data.y,
        z=data.z,
        partner_x=data.partner_x,
        partner_y=data.partner_y,
        partner_z=data.partner_z,
        dimension=data.dimension,
        items=[it.model_dump() for it in data.items],
        reporter=reporter,
    )


@router.get("/{warehouse_id}", response_model=WarehouseResponse)
def get_warehouse(warehouse_id: str, db: Session = Depends(get_db),
                  user=Depends(get_optional_user)):
    wh = _get_scoped_warehouse(db, user, warehouse_id)
    counts = _material_counts(db, [wh.warehouse_id])
    # 访客（user is None）不返回传送指令（见 _to_response 注释）
    return _to_response(wh, counts.get(wh.warehouse_id, 0), hide_teleport=user is None)


@router.delete("/{warehouse_id}")
def delete_warehouse(warehouse_id: str, db: Session = Depends(get_db),
                     user=Depends(require_admin)):
    wh = _get_scoped_warehouse(db, user, warehouse_id)
    # 一并清掉扫描对比相关两新表里该仓的行（无外键级联，显式删除）
    db.query(WarehouseScanSnapshotModel).filter(
        WarehouseScanSnapshotModel.warehouse_fk == warehouse_id).delete(synchronize_session=False)
    db.query(WarehouseScanComparisonModel).filter(
        WarehouseScanComparisonModel.warehouse_fk == warehouse_id).delete(synchronize_session=False)
    db.delete(wh)
    db.commit()
    return {"status": "deleted"}


# ── Materials ───────────────────────────────────────────────────────────

@router.get("/{warehouse_id}/materials", response_model=MaterialsPage)
def list_materials(warehouse_id: str, page: int = 1, page_size: int = 500,
                   db: Session = Depends(get_db), user=Depends(get_optional_user)):
    """List aggregated materials for a warehouse (paginated)."""
    wh = _get_scoped_warehouse(db, user, warehouse_id)
    page = max(1, page)
    page_size = max(1, min(page_size, 5000))

    q = db.query(MaterialItemModel).filter(MaterialItemModel.warehouse_fk == wh.warehouse_id)
    total = q.count()
    rows = q.order_by(MaterialItemModel.count.desc()).offset((page - 1) * page_size).limit(page_size).all()

    return MaterialsPage(
        items=[MaterialResponse(item_id=r.item_id, display_name=r.display_name or r.item_id,
                                item_name_zh=get_item_zh(r.item_id, r.display_name or r.item_id),
                                count=r.count or 0) for r in rows],
        total=total, page=page, page_size=page_size,
    )


@materials_router.get("/search", response_model=MaterialsPage)
def search_materials(q: str = "", page: int = 1, page_size: int = 100,
                     db: Session = Depends(get_db), user=Depends(get_current_user)):
    """Search materials across warehouses visible to the user."""
    page = max(1, page)
    page_size = max(1, min(page_size, 500))

    wh_ids = [w.warehouse_id for w in _scoped_warehouse_query(db, user).all()]
    query = db.query(MaterialItemModel).filter(
        MaterialItemModel.warehouse_fk.in_(wh_ids)) if wh_ids \
        else db.query(MaterialItemModel).filter(MaterialItemModel.warehouse_fk.is_(None))

    if q:
        like = f"%{q}%"
        query = query.filter(
            MaterialItemModel.item_id.like(like) | MaterialItemModel.display_name.like(like)
        )

    total = query.count()
    rows = query.order_by(MaterialItemModel.count.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return MaterialsPage(
        items=[MaterialResponse(item_id=r.item_id, display_name=r.display_name or r.item_id,
                                item_name_zh=get_item_zh(r.item_id, r.display_name or r.item_id),
                                count=r.count or 0) for r in rows],
        total=total, page=page, page_size=page_size,
    )


# ── Aisles ──────────────────────────────────────────────────────────────

@router.get("/{warehouse_id}/aisles")
def get_aisles(warehouse_id: str, db: Session = Depends(get_db),
               user=Depends(get_current_user)):
    wh = _get_scoped_warehouse(db, user, warehouse_id)
    return {"warehouse_id": wh.warehouse_id, "aisle_lines": _parse_aisle_lines(wh.aisle_lines)}


class AislesUpdate(BaseModel):
    aisle_lines: list = Field(default_factory=list)


@router.put("/{warehouse_id}/aisles")
def update_aisles(warehouse_id: str, data: AislesUpdate,
                  db: Session = Depends(get_db), user=Depends(require_admin)):
    wh = _get_scoped_warehouse(db, user, warehouse_id)
    wh.aisle_lines = json.dumps(data.aisle_lines or [], ensure_ascii=False)
    db.commit()
    return {"warehouse_id": wh.warehouse_id, "aisle_lines": data.aisle_lines or []}


# ── Zones ───────────────────────────────────────────────────────────────

def _zone_response(z: StorageZoneModel) -> ZoneResponse:
    return ZoneResponse(
        zone_id=z.zone_id,
        warehouse_fk=z.warehouse_fk,
        name=z.name,
        range_min_x=z.range_min_x, range_min_y=z.range_min_y, range_min_z=z.range_min_z,
        range_max_x=z.range_max_x, range_max_y=z.range_max_y, range_max_z=z.range_max_z,
        aisle_lines=_parse_aisle_lines(z.aisle_lines),
        created_at=z.created_at.isoformat() if z.created_at else None,
    )


@router.get("/{warehouse_id}/zones", response_model=list[ZoneResponse])
def list_zones(warehouse_id: str, db: Session = Depends(get_db),
               user=Depends(get_current_user)):
    wh = _get_scoped_warehouse(db, user, warehouse_id)
    zones = db.query(StorageZoneModel).filter(
        StorageZoneModel.warehouse_fk == wh.warehouse_id).all()
    return [_zone_response(z) for z in zones]


@router.post("/{warehouse_id}/zones", response_model=ZoneResponse)
def create_zone(warehouse_id: str, data: ZoneCreate,
                db: Session = Depends(get_db), user=Depends(require_admin)):
    wh = _get_scoped_warehouse(db, user, warehouse_id)
    zone = StorageZoneModel(
        zone_id=str(uuid.uuid4()),
        warehouse_fk=wh.warehouse_id,
        name=data.name,
        range_min_x=data.range_min_x, range_min_y=data.range_min_y, range_min_z=data.range_min_z,
        range_max_x=data.range_max_x, range_max_y=data.range_max_y, range_max_z=data.range_max_z,
        aisle_lines=json.dumps(data.aisle_lines or [], ensure_ascii=False),
    )
    db.add(zone)
    db.commit()
    db.refresh(zone)
    return _zone_response(zone)


@router.put("/{warehouse_id}/zones/{zone_id}", response_model=ZoneResponse)
def update_zone(warehouse_id: str, zone_id: str, data: ZoneUpdate,
                db: Session = Depends(get_db), user=Depends(require_admin)):
    wh = _get_scoped_warehouse(db, user, warehouse_id)
    zone = db.query(StorageZoneModel).filter(
        StorageZoneModel.zone_id == zone_id,
        StorageZoneModel.warehouse_fk == wh.warehouse_id).first()
    if not zone:
        raise HTTPException(404, "Zone not found")
    for field_name in ("name", "range_min_x", "range_min_y", "range_min_z",
                       "range_max_x", "range_max_y", "range_max_z"):
        value = getattr(data, field_name)
        if value is not None:
            setattr(zone, field_name, value)
    if data.aisle_lines is not None:
        zone.aisle_lines = json.dumps(data.aisle_lines, ensure_ascii=False)
    db.commit()
    db.refresh(zone)
    return _zone_response(zone)


@router.delete("/{warehouse_id}/zones/{zone_id}")
def delete_zone(warehouse_id: str, zone_id: str,
                db: Session = Depends(get_db), user=Depends(require_admin)):
    wh = _get_scoped_warehouse(db, user, warehouse_id)
    zone = db.query(StorageZoneModel).filter(
        StorageZoneModel.zone_id == zone_id,
        StorageZoneModel.warehouse_fk == wh.warehouse_id).first()
    if not zone:
        raise HTTPException(404, "Zone not found")
    db.delete(zone)
    db.commit()
    return {"status": "deleted"}


# ── Scan status ─────────────────────────────────────────────────────────

@router.get("/{warehouse_id}/scan-status", response_model=ScanStatusResponse)
def get_scan_status(warehouse_id: str, db: Session = Depends(get_db),
                    user=Depends(get_current_user)):
    wh = _get_scoped_warehouse(db, user, warehouse_id)
    st = db.query(ScanStatusModel).filter(
        ScanStatusModel.warehouse_fk == wh.warehouse_id).first()

    # 优先合并 ScanQueueManager 的纯内存实时进度快照（解决 DB 节流导致 App 进度一跳一跳）
    live = None
    try:
        from vmtools_next.main import get_scan_queue_manager
        qm = get_scan_queue_manager()
        if qm is not None and hasattr(qm, "get_live_progress"):
            live = qm.get_live_progress(wh.warehouse_id)
    except Exception:
        live = None

    if not st and not live:
        return ScanStatusResponse(warehouse_id=wh.warehouse_id, status="idle", progress=0.0,
                                  current_pos=None, total_containers=0,
                                  scanned_containers=0, failed_containers=0)

    status = st.status if st else "idle"
    progress = float(st.progress or 0.0) if st else 0.0
    current_pos = st.current_pos if st else None
    total_c = int(st.total_containers or 0) if st else 0
    scanned_c = int(st.scanned_containers or 0) if st else 0
    failed_c = int(st.failed_containers or 0) if st else 0
    items_s = int(st.items_scanned or 0) if st else 0
    started_at = st.started_at.isoformat() if (st and st.started_at) else None
    finished_at = st.finished_at.isoformat() if (st and st.finished_at) else None
    speed = 0.0
    eta_seconds = None
    elapsed_seconds = None
    concurrency = None

    if live:
        live_status = str(live.get("status") or "")
        # 活跃态无条件使用实时内存值；终态保留本次扫描的平均速度/耗时摘要
        if live_status in ("scanning", "paused", "queued"):
            status = live_status
            progress = float(live.get("progress") or 0.0)
            current_pos = live.get("current_pos") or current_pos
            total_c = int(live.get("total") or total_c)
            scanned_c = int(live.get("scanned") if live.get("scanned") is not None else scanned_c)
            failed_c = int(live.get("failed_containers") or failed_c)
            items_s = int(live.get("items_scanned") if live.get("items_scanned") is not None else items_s)
            speed = float(live.get("speed") or 0.0)
            eta_seconds = live.get("eta_seconds")
            elapsed_seconds = live.get("elapsed_seconds")
            concurrency = live.get("concurrency")
        elif live_status in ("finished", "cancelled", "failed") and (status == live_status or not st):
            speed = float(live.get("speed") or 0.0)
            eta_seconds = live.get("eta_seconds")
            elapsed_seconds = live.get("elapsed_seconds")
            concurrency = live.get("concurrency")

    return ScanStatusResponse(
        warehouse_id=wh.warehouse_id,
        status=status,
        progress=progress,
        current_pos=current_pos,
        total_containers=total_c,
        scanned_containers=scanned_c,
        failed_containers=failed_c,
        items_scanned=items_s,
        started_at=started_at,
        finished_at=finished_at,
        speed=speed,
        eta_seconds=eta_seconds,
        elapsed_seconds=elapsed_seconds,
        concurrency=concurrency,
    )


# ── 与上次扫描对比 ──────────────────────────────────────────────────────

@router.get("/{warehouse_id}/scan-diff", response_model=ScanDiffResponse)
def get_scan_diff(warehouse_id: str, db: Session = Depends(get_db),
                  user=Depends(get_optional_user)):
    """返回该仓库「本次完整成功扫描」对比「上一次完整成功扫描」的差异。

    无对比记录时返回 has_previous=false、空 summary / items（不 404）。
    """
    wh = _get_scoped_warehouse(db, user, warehouse_id)
    rec = db.query(WarehouseScanComparisonModel).filter(
        WarehouseScanComparisonModel.warehouse_fk == wh.warehouse_id).first()
    if not rec:
        return ScanDiffResponse(warehouse_id=wh.warehouse_id)

    try:
        payload = json.loads(rec.payload or "{}")
    except Exception:
        payload = {}
    raw_summary = payload.get("summary") or {}
    raw_items = payload.get("items") or []
    summary = ScanDiffSummary(**{
        key: int(raw_summary.get(key, 0) or 0)
        for key in ("added", "removed", "increased", "decreased", "unchanged")
    })
    try:
        items = [ScanDiffItem(**it) for it in raw_items if isinstance(it, dict)]
    except Exception:
        items = []
    return ScanDiffResponse(
        warehouse_id=wh.warehouse_id,
        has_previous=bool(rec.has_previous),
        prev_scan_time=rec.prev_scan_at.isoformat() if rec.prev_scan_at else None,
        cur_scan_time=rec.cur_scan_at.isoformat() if rec.cur_scan_at else None,
        summary=summary,
        items=items,
    )
