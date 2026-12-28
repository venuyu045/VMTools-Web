"""Incremental container snapshot reporting (Plan A).

Updates a single container inside an already-registered StorageZone without
rewriting the whole warehouse:
  1. Match ``(x, y, z)`` against ``storage_zones`` (overworld only; ignores wild chests).
  2. Normalize optional double-chest partner coordinates so both halves never double-count.
  3. Compute per-item delta against the container's previous rows in
     ``container_item_details``, replace those rows with aggregated ``slot=-1`` rows,
     and apply the delta to ``material_items``, ``container_items``, and
     ``warehouses.total_items`` inside a single DB transaction guarded by a
     per-warehouse lock.
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from datetime import datetime, timezone
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from vmtools_next.core.item_names_zh import get_item_zh
from vmtools_next.data.models.warehouse import (
    ContainerItemDetailModel,
    ContainerItemModel,
    MaterialItemModel,
    StorageZoneModel,
    WarehouseModel,
)

logger = logging.getLogger("vmtools.warehouse_incremental")

_MAX_ITEM_COUNT = 1_000_000
_MAX_ITEMS_PER_CONTAINER = 512

_WH_LOCKS_GUARD = threading.Lock()
_WH_LOCKS: dict[str, threading.Lock] = {}


def _warehouse_lock(warehouse_id: str) -> threading.Lock:
    with _WH_LOCKS_GUARD:
        lock = _WH_LOCKS.get(warehouse_id)
        if lock is None:
            lock = threading.Lock()
            _WH_LOCKS[warehouse_id] = lock
        return lock


def normalize_item_id(raw: str) -> str:
    s = (raw or "").strip().lower()
    if not s:
        return ""
    if ":" not in s:
        return f"minecraft:{s}"
    return s


def is_overworld_dimension(dimension: Optional[str]) -> bool:
    dim = (dimension or "").strip().lower()
    if not dim:
        return True
    return dim in ("minecraft:overworld", "overworld")


def find_matching_zone(
    db: Session,
    x: int,
    y: int,
    z: int,
) -> Optional[StorageZoneModel]:
    """Return the smallest-volume StorageZone containing ``(x, y, z)``, or None."""
    zones = db.query(StorageZoneModel).all()
    best: Optional[StorageZoneModel] = None
    best_vol: Optional[int] = None
    for zone in zones:
        min_x = min(int(zone.range_min_x or 0), int(zone.range_max_x or 0))
        max_x = max(int(zone.range_min_x or 0), int(zone.range_max_x or 0))
        min_y = min(int(zone.range_min_y or 0), int(zone.range_max_y or 0))
        max_y = max(int(zone.range_min_y or 0), int(zone.range_max_y or 0))
        min_z = min(int(zone.range_min_z or 0), int(zone.range_max_z or 0))
        max_z = max(int(zone.range_min_z or 0), int(zone.range_max_z or 0))
        if min_x <= x <= max_x and min_y <= y <= max_y and min_z <= z <= max_z:
            vol = (max_x - min_x + 1) * (max_y - min_y + 1) * (max_z - min_z + 1)
            if best is None or vol < best_vol:
                best = zone
                best_vol = vol
    return best


def sanitize_reported_items(items: Iterable[dict]) -> dict[str, tuple[str, int]]:
    """Aggregate & sanitize reported container items into ``{item_id: (display_name, count)}``."""
    agg: dict[str, tuple[str, int]] = {}
    for entry in items:
        if len(agg) >= _MAX_ITEMS_PER_CONTAINER and entry.get("item_id") not in agg:
            break
        raw_id = str(entry.get("item_id") or "")
        item_id = normalize_item_id(raw_id)
        if not item_id:
            continue
        try:
            count = int(entry.get("count") or 0)
        except (TypeError, ValueError):
            continue
        if count <= 0:
            continue
        count = min(count, _MAX_ITEM_COUNT)
        display_name = str(entry.get("display_name") or "").strip()[:120]
        if item_id in agg:
            prev_name, prev_count = agg[item_id]
            agg[item_id] = (prev_name or display_name, min(_MAX_ITEM_COUNT, prev_count + count))
        else:
            agg[item_id] = (display_name, count)
    return agg


def report_container_snapshot(
    db: Session,
    *,
    x: int,
    y: int,
    z: int,
    items: list[dict],
    dimension: str = "minecraft:overworld",
    partner_x: Optional[int] = None,
    partner_y: Optional[int] = None,
    partner_z: Optional[int] = None,
    reporter: str = "",
    now: Optional[datetime] = None,
) -> dict:
    """Apply a single-container snapshot diff if ``(x, y, z)`` falls inside a warehouse zone."""
    if not is_overworld_dimension(dimension):
        return {"accepted": False, "reason": "non_overworld_dimension"}

    # Canonicalize double-chest anchor if partner is provided
    positions: list[tuple[int, int, int]] = [(int(x), int(y), int(z))]
    if partner_x is not None and partner_y is not None and partner_z is not None:
        p = (int(partner_x), int(partner_y), int(partner_z))
        if p != positions[0]:
            positions = sorted([positions[0], p])
    anchor_x, anchor_y, anchor_z = positions[0]
    partner_pos = positions[1] if len(positions) > 1 else None

    zone = find_matching_zone(db, anchor_x, anchor_y, anchor_z)
    if zone is None and partner_pos is not None:
        zone = find_matching_zone(db, partner_pos[0], partner_pos[1], partner_pos[2])
    if zone is None:
        return {"accepted": False, "reason": "outside_warehouse_zones"}

    warehouse_id = zone.warehouse_fk
    new_agg = sanitize_reported_items(items)
    ts = now or datetime.now(timezone.utc)

    with _warehouse_lock(warehouse_id):
        wh = db.query(WarehouseModel).filter(
            WarehouseModel.warehouse_id == warehouse_id).first()
        if wh is None:
            return {"accepted": False, "reason": "warehouse_not_found"}

        # Load previous rows for anchor (and partner half, if previously scanned separately)
        old_counts: dict[str, int] = defaultdict(int)
        pos_list = [positions[0]]
        if partner_pos is not None:
            pos_list.append(partner_pos)

        had_existing_container = 0
        removed_containers = 0
        for px, py, pz in pos_list:
            old_details = db.query(ContainerItemDetailModel).filter(
                ContainerItemDetailModel.warehouse_fk == warehouse_id,
                ContainerItemDetailModel.container_x == px,
                ContainerItemDetailModel.container_y == py,
                ContainerItemDetailModel.container_z == pz,
            ).all()
            for row in old_details:
                if row.item_id:
                    old_counts[row.item_id] += int(row.count or 0)

            old_cont = db.query(ContainerItemModel).filter(
                ContainerItemModel.warehouse_fk == warehouse_id,
                ContainerItemModel.container_x == px,
                ContainerItemModel.container_y == py,
                ContainerItemModel.container_z == pz,
            ).first()
            if old_cont is not None:
                had_existing_container += 1
                if (px, py, pz) != (anchor_x, anchor_y, anchor_z):
                    db.delete(old_cont)
                    removed_containers += 1

            # Delete old detail rows for this half
            db.query(ContainerItemDetailModel).filter(
                ContainerItemDetailModel.warehouse_fk == warehouse_id,
                ContainerItemDetailModel.container_x == px,
                ContainerItemDetailModel.container_y == py,
                ContainerItemDetailModel.container_z == pz,
            ).delete(synchronize_session="fetch")

        with db.no_autoflush:
            # Insert new aggregated detail rows at canonical anchor (slot=-1 prevents row bloat)
            new_total = 0
            primary_item_id = ""
            primary_display_name = ""
            primary_count = -1
            for item_id, (display_name, count) in new_agg.items():
                new_total += count
                if count > primary_count:
                    primary_count = count
                    primary_item_id = item_id
                    primary_display_name = display_name or item_id
                db.add(ContainerItemDetailModel(
                    warehouse_fk=warehouse_id,
                    container_x=anchor_x,
                    container_y=anchor_y,
                    container_z=anchor_z,
                    item_id=item_id,
                    item_name_zh=get_item_zh(item_id, display_name or item_id),
                    count=count,
                    slot=-1,
                    updated_at=ts,
                    source="player",
                ))

            # Update container summary row at canonical anchor
            anchor_cont = db.query(ContainerItemModel).filter(
                ContainerItemModel.warehouse_fk == warehouse_id,
                ContainerItemModel.container_x == anchor_x,
                ContainerItemModel.container_y == anchor_y,
                ContainerItemModel.container_z == anchor_z,
            ).first()
            added_container = 0
            if new_total > 0:
                if anchor_cont is None:
                    anchor_cont = ContainerItemModel(
                        warehouse_fk=warehouse_id,
                        container_x=anchor_x,
                        container_y=anchor_y,
                        container_z=anchor_z,
                    )
                    db.add(anchor_cont)
                    added_container = 1
                anchor_cont.item_id = primary_item_id
                anchor_cont.item_name_zh = get_item_zh(primary_item_id, primary_display_name)
                anchor_cont.count = new_total
                anchor_cont.updated_at = ts
                anchor_cont.source = "player"
            elif anchor_cont is not None:
                db.delete(anchor_cont)
                removed_containers += 1

            # Apply item-level diffs to material_items
            all_item_ids = set(old_counts.keys()) | set(new_agg.keys())
            net_delta = 0
            changed_items = 0
            for item_id in all_item_ids:
                old_c = int(old_counts.get(item_id, 0))
                new_name, new_c = new_agg.get(item_id, ("", 0))
                delta = int(new_c) - old_c
                if delta == 0:
                    continue
                changed_items += 1
                net_delta += delta

                mat_rows = db.query(MaterialItemModel).filter(
                    MaterialItemModel.warehouse_fk == warehouse_id,
                    MaterialItemModel.item_id == item_id,
                ).all()
                if mat_rows:
                    first = mat_rows[0]
                    current_sum = sum(int(r.count or 0) for r in mat_rows)
                    # Collapse rare duplicate rows if present
                    for dup in mat_rows[1:]:
                        db.delete(dup)
                    updated_sum = current_sum + delta
                    if updated_sum <= 0:
                        db.delete(first)
                    else:
                        first.count = updated_sum
                        if new_name and not first.display_name:
                            first.display_name = new_name
                elif delta > 0:
                    db.add(MaterialItemModel(
                        warehouse_fk=warehouse_id,
                        item_id=item_id,
                        display_name=new_name or item_id,
                        count=delta,
                    ))

            # Update warehouse aggregate stats
            wh.total_items = max(0, int(wh.total_items or 0) + net_delta)
            if added_container or removed_containers:
                wh.container_count = max(
                    0,
                    int(wh.container_count or 0) + added_container - removed_containers,
                )
            db.commit()

    logger.debug(
        "Incremental container report applied wh=%s pos=(%d,%d,%d) changed=%d net_delta=%d by=%s",
        warehouse_id, anchor_x, anchor_y, anchor_z, changed_items, net_delta, reporter,
    )
    return {
        "accepted": True,
        "warehouse_id": warehouse_id,
        "warehouse_name": wh.name or "",
        "x": anchor_x,
        "y": anchor_y,
        "z": anchor_z,
        "changed_items": changed_items,
        "net_delta": net_delta,
        "updated_at": ts.isoformat(),
    }
