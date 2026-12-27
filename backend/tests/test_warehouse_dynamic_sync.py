"""Tests for Plan A (incremental container report diff) & Plan B (stale warehouse auto-rescan)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.core.warehouse_auto_rescan import find_stale_warehouse_ids
from vmtools_next.core.warehouse_incremental import report_container_snapshot
from vmtools_next.data.db import Base
from vmtools_next.data.models.warehouse import (
    ContainerItemDetailModel,
    ContainerItemModel,
    MaterialItemModel,
    ScanQueueModel,
    StorageZoneModel,
    WarehouseModel,
)


def _make_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def test_incremental_report_outside_zone_is_ignored():
    db = _make_session()
    db.add(WarehouseModel(warehouse_id="wh1", name="Main", container_count=0, total_items=0))
    db.add(StorageZoneModel(
        zone_id="z1", warehouse_fk="wh1", name="Zone1",
        range_min_x=0, range_min_y=60, range_min_z=0,
        range_max_x=20, range_max_y=80, range_max_z=20,
    ))
    db.commit()

    res = report_container_snapshot(
        db, x=999, y=64, z=999,
        items=[{"item_id": "diamond", "count": 10}],
        dimension="minecraft:overworld",
    )
    assert res["accepted"] is False
    assert res["reason"] == "outside_warehouse_zones"
    assert db.query(MaterialItemModel).count() == 0


def test_incremental_report_non_overworld_is_ignored():
    db = _make_session()
    db.add(WarehouseModel(warehouse_id="wh1", name="Main", container_count=0, total_items=0))
    db.add(StorageZoneModel(
        zone_id="z1", warehouse_fk="wh1", name="Zone1",
        range_min_x=0, range_min_y=60, range_min_z=0,
        range_max_x=20, range_max_y=80, range_max_z=20,
    ))
    db.commit()

    res = report_container_snapshot(
        db, x=5, y=64, z=5,
        items=[{"item_id": "diamond", "count": 10}],
        dimension="minecraft:the_nether",
    )
    assert res["accepted"] is False
    assert res["reason"] == "non_overworld_dimension"


def test_incremental_report_diffs_double_chest_and_updates_totals():
    db = _make_session()
    db.add(WarehouseModel(warehouse_id="wh1", name="Main", container_count=2, total_items=100))
    db.add(StorageZoneModel(
        zone_id="z1", warehouse_fk="wh1", name="Zone1",
        range_min_x=0, range_min_y=60, range_min_z=0,
        range_max_x=20, range_max_y=80, range_max_z=20,
    ))
    # Simulate an older scan that stored two halves separately
    db.add(MaterialItemModel(warehouse_fk="wh1", item_id="minecraft:diamond", display_name="Diamond", count=100))
    db.add(ContainerItemModel(warehouse_fk="wh1", container_x=10, container_y=64, container_z=10, item_id="minecraft:diamond", count=60))
    db.add(ContainerItemModel(warehouse_fk="wh1", container_x=11, container_y=64, container_z=10, item_id="minecraft:diamond", count=40))
    db.add(ContainerItemDetailModel(warehouse_fk="wh1", container_x=10, container_y=64, container_z=10, item_id="minecraft:diamond", count=60, slot=0))
    db.add(ContainerItemDetailModel(warehouse_fk="wh1", container_x=11, container_y=64, container_z=10, item_id="minecraft:diamond", count=40, slot=0))
    db.commit()

    # Player opens double chest and adds 20 diamonds + 64 iron_ingot
    res = report_container_snapshot(
        db,
        x=11, y=64, z=10,
        partner_x=10, partner_y=64, partner_z=10,
        items=[
            {"item_id": "diamond", "display_name": "Diamond", "count": 120},
            {"item_id": "minecraft:iron_ingot", "display_name": "Iron Ingot", "count": 64},
        ],
        reporter="TestPlayer",
    )
    assert res["accepted"] is True
    assert (res["x"], res["y"], res["z"]) == (10, 64, 10)
    assert res["net_delta"] == 84

    wh = db.query(WarehouseModel).filter_by(warehouse_id="wh1").first()
    assert wh.total_items == 184
    assert wh.container_count == 1  # two halves merged cleanly into canonical anchor

    mats = {m.item_id: m.count for m in db.query(MaterialItemModel).filter_by(warehouse_fk="wh1").all()}
    assert mats == {"minecraft:diamond": 120, "minecraft:iron_ingot": 64}

    details = db.query(ContainerItemDetailModel).filter_by(warehouse_fk="wh1").all()
    assert len(details) == 2
    assert all(d.container_x == 10 and d.slot == -1 and d.source == "player" for d in details)

    # Empty the chest -> removes rows and zeroes warehouse total
    res2 = report_container_snapshot(
        db, x=10, y=64, z=10, partner_x=11, partner_y=64, partner_z=10, items=[], reporter="TestPlayer",
    )
    assert res2["accepted"] is True
    assert res2["net_delta"] == -184
    wh2 = db.query(WarehouseModel).filter_by(warehouse_id="wh1").first()
    assert wh2.total_items == 0
    assert wh2.container_count == 0
    assert db.query(MaterialItemModel).count() == 0
    assert db.query(ContainerItemDetailModel).count() == 0


def test_find_stale_warehouse_ids_respects_zones_age_and_queue():
    db = _make_session()
    now = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
    db.add(WarehouseModel(warehouse_id="stale", name="Stale", last_scan_time=now - timedelta(hours=30)))
    db.add(WarehouseModel(warehouse_id="fresh", name="Fresh", last_scan_time=now - timedelta(hours=2)))
    db.add(WarehouseModel(warehouse_id="queued", name="Queued", last_scan_time=now - timedelta(hours=40)))
    db.add(WarehouseModel(warehouse_id="nozone", name="NoZone", last_scan_time=None))
    db.add(StorageZoneModel(zone_id="z1", warehouse_fk="stale", name="z1"))
    db.add(StorageZoneModel(zone_id="z2", warehouse_fk="fresh", name="z2"))
    db.add(StorageZoneModel(zone_id="z3", warehouse_fk="queued", name="z3"))
    db.add(ScanQueueModel(queue_id="q1", warehouse_id="queued", bot_id="bot1", status="pending"))
    db.commit()

    assert find_stale_warehouse_ids(db, stale_hours=24, now=now) == ["stale"]
