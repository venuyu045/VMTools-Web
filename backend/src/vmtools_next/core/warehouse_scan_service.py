"""Warehouse scan persistence service.

Persists WarehouseScanner results into SQLite:
  - material_items: aggregated {item_id: count} per warehouse (rebuilt on each scan)
  - container_items: one row per container (primary item + total count)
  - scan_status: progress / counters
  - warehouses.container_count / total_items / last_scan_time

Called by the Socket.IO scan_control flow after a scan finishes/cancels/fails.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from vmtools_next.core.dataclasses import ContainerSnapshot
from vmtools_next.core.item_names_zh import get_item_zh
from vmtools_next.data.models.warehouse import (
    ContainerItemDetailModel,
    ContainerItemModel,
    MaterialItemModel,
    ScanStatusModel,
    WarehouseModel,
    WarehouseScanComparisonModel,
    WarehouseScanSnapshotModel,
)

logger = logging.getLogger("vmtools.warehouse_scan_service")


def mark_scan_queued(db: Session, warehouse_id: str) -> None:
    """Set scan_status to queued when a scan task enters the queue."""
    st = db.query(ScanStatusModel).filter(
        ScanStatusModel.warehouse_fk == warehouse_id).first()
    if st is None:
        st = ScanStatusModel(warehouse_fk=warehouse_id)
        db.add(st)
    st.status = "queued"
    st.finished_at = None
    db.commit()


def mark_scan_started(db: Session, warehouse_id: str, total_containers: int) -> None:
    """Set scan_status to scanning before starting a scan."""
    from datetime import datetime, timezone
    st = db.query(ScanStatusModel).filter(
        ScanStatusModel.warehouse_fk == warehouse_id).first()
    if st is None:
        st = ScanStatusModel(warehouse_fk=warehouse_id)
        db.add(st)
    st.status = "scanning"
    st.progress = 0.0
    st.total_containers = total_containers
    st.scanned_containers = 0
    st.failed_containers = 0
    st.items_scanned = 0
    st.current_pos = None
    st.started_at = datetime.now(timezone.utc)
    st.finished_at = None
    db.commit()


def mark_scan_failed(db: Session, warehouse_id: str, error: str = "") -> None:
    """Mark scan_status failed — 与 scan_queue.status=failed 保持一致。

    修复：_start_scan 失败分支（bot 未连接/Servux 未就绪/未发现容器/启动失败）
    原先只更新 scan_queue，scan_status 残留 queued/scanning → 前端显示扫描中
    但后端无活动任务（"未找到活动的扫描任务"）。
    """
    from datetime import datetime, timezone
    st = db.query(ScanStatusModel).filter(
        ScanStatusModel.warehouse_fk == warehouse_id).first()
    if st is None:
        st = ScanStatusModel(warehouse_fk=warehouse_id)
        db.add(st)
    st.status = "failed"
    st.progress = st.progress or 0.0
    st.finished_at = datetime.now(timezone.utc)
    if error:
        st.current_pos = error[:255] if error else st.current_pos
    db.commit()


def update_scan_progress(db: Session, warehouse_id: str,
                         scanned: int, total: int,
                         current_pos: tuple[int, int, int] | None = None,
                         items_scanned: int | None = None) -> None:
    """Update scan_status progress counters (fire-and-forget)."""
    st = db.query(ScanStatusModel).filter(
        ScanStatusModel.warehouse_fk == warehouse_id).first()
    if st is None:
        st = ScanStatusModel(warehouse_fk=warehouse_id)
        db.add(st)
    st.status = "scanning" if scanned < total else st.status
    st.scanned_containers = scanned
    st.total_containers = total
    st.progress = round(scanned / total * 100, 1) if total > 0 else 0.0
    if items_scanned is not None:
        st.items_scanned = items_scanned
    if current_pos is not None:
        st.current_pos = f"{current_pos[0]},{current_pos[1]},{current_pos[2]}"
    db.commit()


def _bulk_insert(db: Session, model, rows: list[dict], batch: int = 10000) -> None:
    """批量插入（executemany），每 batch 行 commit 一次，避免超大事务卡死 SQLite。"""
    if not rows:
        return
    for i in range(0, len(rows), batch):
        chunk = rows[i:i + batch]
        db.bulk_insert_mappings(model, chunk)
        db.commit()


def _empty_diff_summary() -> dict[str, int]:
    """空对比 summary（首次扫描 / 无变化时使用）。"""
    return {"added": 0, "removed": 0, "increased": 0, "decreased": 0, "unchanged": 0}


def _build_scan_diff(prev_rows: list, agg: dict[str, tuple[str, int]]) -> tuple[dict, list]:
    """对比「上一次完整成功扫描快照」与「本次 agg」，返回 (summary, items)。

    change 四类：added（上次没有）、removed（本次没有）、increased（变多）、
    decreased（变少）；items 只列有变化的，按 |delta| 降序。
    """
    prev: dict[str, tuple[str, int]] = {}
    for row in prev_rows:
        if row.item_id:
            prev[row.item_id] = (row.display_name or row.item_id, int(row.count or 0))

    summary = _empty_diff_summary()
    items: list[dict] = []
    for item_id in set(prev) | set(agg):
        before_name, before_count = prev.get(item_id, ("", 0))
        after_name, after_count = agg.get(item_id, ("", 0))
        before = int(before_count or 0)
        after = int(after_count or 0)
        delta = after - before
        if delta == 0:
            summary["unchanged"] += 1
            continue
        if before == 0:
            change = "added"
        elif after == 0:
            change = "removed"
        elif delta > 0:
            change = "increased"
        else:
            change = "decreased"
        summary[change] += 1
        display_name = after_name or before_name or item_id
        items.append({
            "item_id": item_id,
            "display_name": display_name,
            "item_name_zh": get_item_zh(item_id, display_name),
            "before": before,
            "after": after,
            "delta": delta,
            "change": change,
        })
    items.sort(key=lambda it: (-abs(it["delta"]), it["item_id"]))
    return summary, items


def _update_scan_baseline(db: Session, warehouse_id: str,
                          agg: dict[str, tuple[str, int]],
                          now: datetime) -> None:
    """完整成功扫描后：写「与上次扫描对比」记录，并用本次 agg 覆盖基线快照。

    只能在 status == "finished" 且 failed_containers == 0 时调用；
    非完整/非 finished 的扫描不得调用（不能污染基线）。
    """
    prev_rows = db.query(WarehouseScanSnapshotModel).filter(
        WarehouseScanSnapshotModel.warehouse_fk == warehouse_id).all()
    rec = db.query(WarehouseScanComparisonModel).filter(
        WarehouseScanComparisonModel.warehouse_fk == warehouse_id).first()

    prev_times = [r.scanned_at for r in prev_rows if r.scanned_at is not None]
    # 空仓库的「上一次完整扫描」快照没有任何行，用对比记录的 cur_scan_at 兜底判定
    has_previous = bool(prev_rows) or (rec is not None and rec.cur_scan_at is not None)
    if has_previous:
        prev_scan_at = max(prev_times) if prev_times else (rec.cur_scan_at if rec else None)
        summary, items = _build_scan_diff(prev_rows, agg)
    else:
        prev_scan_at = None
        summary, items = _empty_diff_summary(), []

    payload = json.dumps({"summary": summary, "items": items}, ensure_ascii=False)
    if rec is None:
        rec = WarehouseScanComparisonModel(warehouse_fk=warehouse_id)
        db.add(rec)
    rec.prev_scan_at = prev_scan_at
    rec.cur_scan_at = now
    rec.has_previous = has_previous
    rec.payload = payload
    rec.updated_at = now

    # 覆盖快照：旧基线删除后写入本次 agg（只保留「上一次」）
    db.query(WarehouseScanSnapshotModel).filter(
        WarehouseScanSnapshotModel.warehouse_fk == warehouse_id).delete(synchronize_session=False)
    rows = [
        {
            "warehouse_fk": warehouse_id,
            "item_id": item_id,
            "display_name": name or item_id,
            "count": int(count or 0),
            "scanned_at": now,
        }
        for item_id, (name, count) in agg.items()
    ]
    if rows:
        db.bulk_insert_mappings(WarehouseScanSnapshotModel, rows)
    db.commit()


def persist_scan_results(db: Session, warehouse_id: str,
                         results: dict[str, ContainerSnapshot],
                         total_containers: int = 0,
                         scanned_containers: int = 0,
                         failed_containers: int = 0,
                         status: str = "finished") -> dict:
    """Write scan results into the warehouse tables.

    Returns a summary dict {warehouse_id, containers, materials, total_items}.
    """
    wh = db.query(WarehouseModel).filter(
        WarehouseModel.warehouse_id == warehouse_id).first()
    if not wh:
        raise ValueError(f"Warehouse not found: {warehouse_id}")

    # 1. 聚合 material_items：{item_id → (display_name, count)}
    t_start = time.monotonic()
    agg: dict[str, tuple[str, int]] = {}
    # 局部中文名缓存：27 万行明细通常仅含几百~1200 种物品，避免重复 split/查表
    zh_cache: dict[tuple[str, str], str] = {}

    def _zh(item_id: str, fallback: str) -> str:
        ck = (item_id, fallback)
        cached = zh_cache.get(ck)
        if cached is None:
            cached = get_item_zh(item_id, fallback)
            zh_cache[ck] = cached
        return cached
    for snap in results.values():
        for item in snap.items:
            if not item.item_id:
                continue
            if item.item_id in agg:
                agg[item.item_id] = (agg[item.item_id][0], agg[item.item_id][1] + item.count)
            else:
                agg[item.item_id] = (item.display_name or item.item_id, item.count)

    # 2. 与「上一次完整成功扫描」对比并更新基线（仅有 status=="finished" 且
    #    failed_containers==0 的完整成功扫描才做）：非完整 / 非 finished 的扫描
    #    （cancelled、failed_containers>0）不碰 snapshot/comparison，避免污染基线。
    #    必须在清空/覆盖旧数据之前读上一次的 snapshot。
    now = datetime.now(timezone.utc)
    if status == "finished" and failed_containers == 0:
        _update_scan_baseline(db, warehouse_id, agg, now)

    # 3. 清空旧数据（独立事务提交，避免与后续大批量插入混在同一超大事务）
    db.query(MaterialItemModel).filter(
        MaterialItemModel.warehouse_fk == warehouse_id).delete(synchronize_session=False)
    db.query(ContainerItemModel).filter(
        ContainerItemModel.warehouse_fk == warehouse_id).delete(synchronize_session=False)
    db.query(ContainerItemDetailModel).filter(
        ContainerItemDetailModel.warehouse_fk == warehouse_id).delete(synchronize_session=False)
    db.commit()

    _bulk_insert(db, MaterialItemModel, [
        {
            "warehouse_fk": warehouse_id,
            "item_id": item_id,
            "display_name": name,
            "count": count,
        }
        for item_id, (name, count) in agg.items()
    ])

    # 4. container_items（每容器一行）+ container_item_details（每容器每物品一行）
    #    边遍历边攒，攒够一批就批量插入并 commit，避免几十万行挤在内存/一个事务。
    _DETAIL_BATCH = 10000
    cont_rows: list[dict] = []
    detail_rows: list[dict] = []
    detail_count = 0
    for snap in results.values():
        primary = snap.items[0] if snap.items else None
        cont_rows.append({
            "warehouse_fk": warehouse_id,
            "container_x": snap.x,
            "container_y": snap.y,
            "container_z": snap.z,
            "item_id": primary.item_id if primary else "",
            "item_name_zh": _zh(primary.item_id, primary.display_name) if primary else "",
            "count": snap.total_items,
        })
        # 明细聚合：同一容器同一槽位同一物品合并 count。
        # 潜影盒展开后内部物品的 slot 统一标记为「潜影盒所在容器槽位」（servux.js），
        # 同一潜影盒内同物品占多格时会落到同一 (slot, item) → 必须合并，
        # 否则同一容器同一格会出现多行"反复计数"（历史数据 102 万行、重复率 87% 的根因）。
        detail_map: dict[tuple[int, int, int, int, str], tuple[str, int]] = {}
        for item in snap.items:
            if not item.item_id:
                continue
            dkey = (snap.x, snap.y, snap.z,
                    int(item.slot) if item.slot is not None else -1,
                    item.item_id)
            _prev_name, _prev_count = detail_map.get(dkey, (item.display_name or item.item_id, 0))
            detail_map[dkey] = (_prev_name, _prev_count + int(item.count or 0))
        for (dx, dy, dz, dslot, ditem), (dname, dcount) in detail_map.items():
            detail_rows.append({
                "warehouse_fk": warehouse_id,
                "container_x": dx,
                "container_y": dy,
                "container_z": dz,
                "item_id": ditem,
                "item_name_zh": _zh(ditem, dname),
                "count": dcount,
                "slot": dslot,
            })
            detail_count += 1
            if len(detail_rows) >= _DETAIL_BATCH:
                _bulk_insert(db, ContainerItemDetailModel, detail_rows, batch=_DETAIL_BATCH)
                detail_rows.clear()
    _bulk_insert(db, ContainerItemModel, cont_rows, batch=10000)
    _bulk_insert(db, ContainerItemDetailModel, detail_rows, batch=_DETAIL_BATCH)

    # 5. Update warehouse stats
    wh.container_count = len(results)
    wh.total_items = sum(s.total_items for s in results.values())
    wh.last_scan_time = datetime.now(timezone.utc)
    # 6. Update scan_status
    st = db.query(ScanStatusModel).filter(
        ScanStatusModel.warehouse_fk == warehouse_id).first()
    if st is None:
        st = ScanStatusModel(warehouse_fk=warehouse_id)
        db.add(st)
    st.status = status
    st.progress = 100.0 if status == "finished" else st.progress
    st.total_containers = total_containers
    st.scanned_containers = scanned_containers
    st.failed_containers = failed_containers
    st.current_pos = None
    st.items_scanned = sum(s.total_items for s in results.values())
    st.finished_at = datetime.now(timezone.utc)
    db.commit()

    elapsed = round(time.monotonic() - t_start, 2)
    summary = {
        "warehouse_id": warehouse_id,
        "containers": len(results),
        "materials": len(agg),
        "total_items": wh.total_items,
        "detail_rows": detail_count,
        "persist_elapsed_s": elapsed,
    }
    logger.info("Persisted scan results for %s: %s (%.2fs)", warehouse_id, summary, elapsed)
    return summary