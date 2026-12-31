"""综合物资中心 · 库存台账（ledger）。

核心公式（用户 2026-12-24 §五 第 7 问确认接受「库存台账 + 预留 + 扫描对账」方案）::

    可用量 = 基准 + 已完成净入账 - 预留 - 在途

- **基准**：现有仓库管理最后一次扫描到的 ``material_items`` 聚合快照（``warehouse_id`` 关联）；
  不另存一份仓库数据，不复制仓库。
- **已完成净入账**：``stock_movements`` 中 status=done 的净变化（目标点 +count，来源点 -count）。
- **预留**：status=reserved 的尚未取货的数量（从来源点的可用量里扣）。
- **在途**：status=in_transit 的已经取走、尚未卸货的数量（来源点扣）。
- **失败退账 / 补偿**：把 ``reserved`` / ``in_transit`` 的流水置 returned（不再占可用量）。

**对账**：``reconcile(db)`` 拿「台账预期（基准 + 已完成净入账）」与「扫描实测（最新
material_items 快照）」相比，返回 discrepancies = [{point_id, point_name, item_id,
expected, scanned, diff}]。仓储扫描尚未把已完成的搬运反映进去时会出现差异，
提示玩家重新扫描；重新扫描后（基准变了）差异自动消失。

本模块**只做账**，不开机器、不做自动合成。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from vmtools_next.data.models.material_center import (
    MaterialPointModel,
    StockMovementModel,
    new_movement_id,
)
from vmtools_next.data.models.warehouse import MaterialItemModel, WarehouseModel

# 库存流水状态全集（与前端 StockMovement['status'] 一致）
STATUS_RESERVED = "reserved"
STATUS_IN_TRANSIT = "in_transit"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_RETURNED = "returned"
MOVEMENT_STATUSES = (
    STATUS_RESERVED, STATUS_IN_TRANSIT, STATUS_DONE, STATUS_FAILED, STATUS_RETURNED,
)
# 仍占「预留 / 在途」这两个扣减项的状态
ACTIVE_MOVEMENT_STATUSES = (STATUS_RESERVED, STATUS_IN_TRANSIT)
TERMINAL_MOVEMENT_STATUSES = (STATUS_DONE, STATUS_FAILED, STATUS_RETURNED)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def utcnow() -> datetime:
    return _utcnow()


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _status(value: str) -> str:
    return (value or "").strip().lower()


def available_count(base_count: int, delta_done: int, reserved: int, in_transit: int) -> int:
    """纯函数：可用量 = 基准 + 已完成净入账 - 预留 - 在途。"""
    return int(base_count) + int(delta_done) - int(reserved) - int(in_transit)


def _baseline_by_warehouse(db: Session, warehouse_ids: list[str]) -> dict[str, dict[str, int]]:
    """读现有 warehouse 快照（material_items）的「基准」：warehouse_id -> item -> count。"""
    out: dict[str, dict[str, int]] = {}
    ids = [w for w in warehouse_ids if w]
    if not ids:
        return out
    rows = (
        db.query(MaterialItemModel.warehouse_fk, MaterialItemModel.item_id, MaterialItemModel.count)
        .filter(MaterialItemModel.warehouse_fk.in_(ids))
        .all()
    )
    for wh, item, cnt in rows:
        if not item:
            continue
        bucket = out.setdefault(str(wh), {})
        bucket[str(item)] = bucket.get(str(item), 0) + int(cnt or 0)
    return out


def _last_scan_by_warehouse(db: Session, warehouse_ids: list[str]) -> dict[str, Optional[datetime]]:
    """仓库上次扫描时间：扫描已反映的 done 流水不能再重复算「已完成净入账」。"""
    ids = [w for w in warehouse_ids if w]
    if not ids:
        return {}
    out: dict[str, Optional[datetime]] = {}
    for wh, last in (
        db.query(WarehouseModel.warehouse_id, WarehouseModel.last_scan_time)
        .filter(WarehouseModel.warehouse_id.in_(ids))
        .all()
    ):
        out[str(wh)] = last
    return out


def _after_scan(dt: Optional[datetime], cutoff: Optional[datetime]) -> bool:
    """该流水是否发生在最新扫描之后（= 扫描快照还没含它）。"""
    if cutoff is None:
        return True
    if dt is None:
        return True
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if cutoff.tzinfo is None:
        cutoff = cutoff.replace(tzinfo=timezone.utc)
    return dt > cutoff


def summarize(db: Session, point_id: Optional[str] = None,
              item_id: Optional[str] = None) -> list[dict[str, Any]]:
    """实时可用量汇总（前端 ledgerSummary 的逐行结构）。

    行：{point_id, point_name, item_id, base_count, delta_done, reserved,
    in_transit, available}。
    """
    query = db.query(MaterialPointModel)
    if point_id:
        query = query.filter(MaterialPointModel.id == point_id)
    points = query.all()
    if not points:
        return []

    point_by_id = {p.id: p for p in points}
    name_by_id = {p.id: (p.name or p.id) for p in points}
    wh_ids = [p.warehouse_id for p in points if p.warehouse_id]
    base_by_wh = _baseline_by_warehouse(db, list(set(wh_ids)))
    last_scan_by_wh = _last_scan_by_warehouse(db, list(set(wh_ids)))

    rows: dict[tuple[str, str], dict[str, Any]] = {}

    def ensure(pid: str, iid: str) -> dict[str, Any]:
        key = (pid, iid)
        if key not in rows:
            rows[key] = {
                "point_id": pid,
                "point_name": name_by_id.get(pid, pid),
                "item_id": iid,
                "base_count": 0,
                "delta_done": 0,
                "reserved": 0,
                "in_transit": 0,
                "available": 0,
            }
        return rows[key]

    for p in points:
        for iid, cnt in (base_by_wh.get(p.warehouse_id or "", {}) or {}).items():
            r = ensure(p.id, iid)
            r["base_count"] += int(cnt)

    q = db.query(StockMovementModel)
    if item_id:
        q = q.filter(StockMovementModel.item_id == item_id)
    for m in q.all():
        iid = m.item_id or ""
        cnt = int(m.count or 0)
        st = _status(m.status)
        m_updated = getattr(m, "updated_at", None) or getattr(m, "created_at", None)
        if m.source_point_id in point_by_id:
            r = ensure(m.source_point_id, iid)
            if st == STATUS_DONE and _after_scan(
                    m_updated, last_scan_by_wh.get(point_by_id[m.source_point_id].warehouse_id)
            ):
                r["delta_done"] -= cnt
            elif st == STATUS_RESERVED:
                r["reserved"] += cnt
            elif st == STATUS_IN_TRANSIT:
                r["in_transit"] += cnt
        if m.target_point_id in point_by_id:
            r = ensure(m.target_point_id, iid)
            if st == STATUS_DONE and _after_scan(
                    m_updated, last_scan_by_wh.get(point_by_id[m.target_point_id].warehouse_id)
            ):
                r["delta_done"] += cnt

    for r in rows.values():
        r["available"] = available_count(
            r["base_count"], r["delta_done"], r["reserved"], r["in_transit"]
        )

    result = list(rows.values())
    if item_id:
        result = [r for r in result if r["item_id"] == item_id]
    result.sort(key=lambda r: (r["point_name"], r["item_id"], r["point_id"]))
    return result


# 兼容旧命名 / 更直观的别名
list_summary = summarize


def row_for(db: Session, point_id: str, item_id: str) -> Optional[dict[str, Any]]:
    for r in summarize(db, point_id=point_id, item_id=item_id):
        if r["point_id"] == point_id and r["item_id"] == item_id:
            return r
    return None


def available(db: Session, point_id: str, item_id: str) -> int:
    """某点某物品的可用量（无记录=0）。"""
    r = row_for(db, point_id, item_id)
    return int(r["available"]) if r else 0


def discrepancies(db: Session, point_id: Optional[str] = None) -> list[dict[str, Any]]:
    """盘点差异：台账预期 vs 最新扫描快照实测。

    预期 = 基准 + 已完成净入账（不含预留、在途 —— 那些是台账已占的份额，不是实物差）。
    实测 = 最新 ``material_items`` 扫描快照的基准值。
    返回 [{point_id, point_name, item_id, expected, scanned, diff}]（diff = expected - scanned）。
    """
    out: list[dict[str, Any]] = []
    for r in summarize(db, point_id=point_id):
        expected = int(r["base_count"]) + int(r["delta_done"])
        scanned = int(r["base_count"])
        diff = expected - scanned
        if diff == 0:
            continue
        out.append({
            "point_id": r["point_id"],
            "point_name": r["point_name"],
            "item_id": r["item_id"],
            "expected": expected,
            "scanned": scanned,
            "diff": diff,
        })
    return out


def count_discrepancies(db: Session, point_id: Optional[str] = None) -> int:
    return len(discrepancies(db, point_id=point_id))


def reconcile(db: Session, point_id: Optional[str] = None) -> dict[str, Any]:
    """执行一次对账，返回 {checked_at, discrepancies}（API 兼容形状）。"""
    return {
        "checked_at": _iso(_utcnow()),
        "discrepancies": discrepancies(db, point_id=point_id),
    }


# =====================================================================
# 库存流水写入 / 流转 / 退账
# =====================================================================

def record_movement(
    db: Session,
    *,
    source_point_id: Optional[str],
    target_point_id: Optional[str],
    item_id: str,
    count: int,
    status: str = STATUS_RESERVED,
    job_id: Optional[str] = None,
    bot_id: Optional[str] = None,
    note: str = "",
    now: Optional[datetime] = None,
) -> StockMovementModel:
    """新增一条库存流水（默认 reserved 预留）。"""
    st = _status(status)
    if st not in MOVEMENT_STATUSES:
        raise ValueError(f"未知库存流水状态: {status}")
    row = StockMovementModel(
        id=new_movement_id(),
        source_point_id=source_point_id,
        target_point_id=target_point_id,
        item_id=item_id or "",
        count=int(count or 0),
        job_id=job_id,
        bot_id=bot_id,
        status=st,
        note=note or "",
        created_at=now or _utcnow(),
        updated_at=now or _utcnow(),
    )
    db.add(row)
    db.flush()
    return row


def reserve(
    db: Session,
    *,
    source_point_id: str,
    target_point_id: str,
    item_id: str,
    count: int,
    job_id: str,
    bot_id: Optional[str] = None,
    note: str = "任务创建预留",
) -> StockMovementModel:
    """任务创建时预留（status=reserved）。"""
    return record_movement(
        db, source_point_id=source_point_id, target_point_id=target_point_id,
        item_id=item_id, count=count, status=STATUS_RESERVED,
        job_id=job_id, bot_id=bot_id, note=note,
    )


def set_movement_status(
    row: StockMovementModel, status: str, note: Optional[str] = None,
    now: Optional[datetime] = None,
) -> StockMovementModel:
    st = _status(status)
    if st not in MOVEMENT_STATUSES:
        raise ValueError(f"未知库存流水状态: {status}")
    row.status = st
    if note is not None:
        row.note = note
    row.updated_at = now or _utcnow()
    return row


def set_movements_status(
    db: Session, job_id: str, from_statuses: tuple[str, ...], to_status: str,
    note: Optional[str] = None,
) -> int:
    """把某个 job 的指定状态流水改成 to_status。返回受影响条数。"""
    rows = (
        db.query(StockMovementModel)
        .filter(StockMovementModel.job_id == job_id,
                StockMovementModel.status.in_(list(from_statuses)))
        .all()
    )
    for row in rows:
        set_movement_status(row, to_status, note=note)
    if rows:
        db.flush()
    return len(rows)


def mark_in_transit(db: Session, job_id: str) -> int:
    """取货后：该 job 的 reserved 流水 -> in_transit。"""
    return set_movements_status(db, job_id, (STATUS_RESERVED,), STATUS_IN_TRANSIT)


def mark_done(db: Session, job_id: str) -> int:
    """卸货后：该 job 的 in_transit 流水 -> done（已完成净入账）。"""
    return set_movements_status(db, job_id, (STATUS_IN_TRANSIT,), STATUS_DONE)


def return_movements(db: Session, job_id: str, note: str = "失败退账/补偿") -> int:
    """失败退账 / 补偿：把该 job 仍活跃（reserved/in_transit）的流水 -> returned。"""
    return set_movements_status(db, job_id, ACTIVE_MOVEMENT_STATUSES, STATUS_RETURNED, note=note)


# 别名字段（方便调用方按语义找）
compensate_job = return_movements


def movement_to_dict(row: StockMovementModel) -> dict[str, Any]:
    """序列化为前端 StockMovement 形状。"""
    return {
        "id": row.id,
        "source_point_id": row.source_point_id,
        "target_point_id": row.target_point_id,
        "item_id": row.item_id,
        "count": int(row.count or 0),
        "job_id": row.job_id,
        "bot_id": row.bot_id,
        "status": row.status,
        "note": row.note or "",
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def list_movements(
    db: Session,
    *,
    point_id: Optional[str] = None,
    item_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 100,
) -> list[StockMovementModel]:
    """GET /ledger 的查询：可按 point（来源或目标）、item、status、limit 过滤。"""
    q = db.query(StockMovementModel)
    if point_id:
        q = q.filter(
            (StockMovementModel.source_point_id == point_id)
            | (StockMovementModel.target_point_id == point_id)
        )
    if item_id:
        q = q.filter(StockMovementModel.item_id == item_id)
    if status:
        q = q.filter(StockMovementModel.status == _status(status))
    q = q.order_by(StockMovementModel.created_at.desc(), StockMovementModel.id.desc())
    return q.limit(max(1, min(int(limit or 100), 1000))).all()
