"""Warehouse-related ORM models (migrated from vmtools-backend).

Tables: warehouses, material_items, container_items, scan_status, storage_zones
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Column, String, Integer, BigInteger, Float, DateTime, ForeignKey,
    UniqueConstraint, Text, Boolean, Index,
)
from sqlalchemy.orm import relationship

from vmtools_next.data.db import Base


class WarehouseModel(Base):
    """A registered warehouse (scanned region)."""

    __tablename__ = "warehouses"

    warehouse_id = Column(String, primary_key=True)
    name = Column(String, default="")
    last_scan_time = Column(DateTime, nullable=True)
    container_count = Column(BigInteger, default=0)
    total_items = Column(BigInteger, default=0)
    aisle_lines = Column(Text, default="[]")
    group_id = Column(String, ForeignKey("warehouse_groups.id"), nullable=True, index=True)
    organization_id = Column(String, ForeignKey("organizations.id"), nullable=True, index=True)
    logistics_enabled = Column(Boolean, default=False, nullable=False)
    logistics_teleport_cmd = Column(String, nullable=True)

    materials = relationship("MaterialItemModel", back_populates="warehouse", cascade="all, delete-orphan")
    containers = relationship("ContainerItemModel", back_populates="warehouse", cascade="all, delete-orphan")
    scan_status = relationship("ScanStatusModel", back_populates="warehouse", uselist=False, cascade="all, delete-orphan")
    zones = relationship("StorageZoneModel", back_populates="warehouse", cascade="all, delete-orphan", order_by="StorageZoneModel.created_at")


class MaterialItemModel(Base):
    """Aggregated material totals for a warehouse."""

    __tablename__ = "material_items"

    id = Column(Integer, primary_key=True, autoincrement=True)
    warehouse_fk = Column(String, ForeignKey("warehouses.warehouse_id"), index=True)
    item_id = Column(String, index=True)
    display_name = Column(String)
    count = Column(BigInteger)
    nbt_hash = Column(String, nullable=True)

    __table_args__ = (
        Index("idx_material_items_wh_item", "warehouse_fk", "item_id"),
    )

    warehouse = relationship("WarehouseModel", back_populates="materials")


class ContainerItemModel(Base):
    """Per-container snapshot — one row per container position."""

    __tablename__ = "container_items"

    id = Column(Integer, primary_key=True, autoincrement=True)
    warehouse_fk = Column(String, ForeignKey("warehouses.warehouse_id"), index=True)
    container_x = Column(Integer, nullable=False)
    container_y = Column(Integer, nullable=False)
    container_z = Column(Integer, nullable=False)
    item_id = Column(String, index=True)
    item_name_zh = Column(String)
    count = Column(BigInteger, default=0)
    updated_at = Column(DateTime, nullable=True)
    source = Column(String, default="scan")

    __table_args__ = (
        UniqueConstraint("warehouse_fk", "container_x", "container_y", "container_z", name="uq_container_pos"),
        Index("idx_container_items_wh_y_z", "warehouse_fk", "container_y", "container_z"),
        Index("idx_container_items_wh_item", "warehouse_fk", "item_id"),
    )

    warehouse = relationship("WarehouseModel", back_populates="containers")


class ContainerItemDetailModel(Base):
    """Per-item-per-container detail — one row per (container, item).

    支持「物品 → 仓库 → 箱子」检索：知道某物品具体存在哪个仓库的哪个箱子、
    每个箱子存了多少。扫描落库时对每个容器的每个物品各写一行。
    """

    __tablename__ = "container_item_details"

    id = Column(Integer, primary_key=True, autoincrement=True)
    warehouse_fk = Column(String, ForeignKey("warehouses.warehouse_id"), index=True)
    container_x = Column(Integer, nullable=False)
    container_y = Column(Integer, nullable=False)
    container_z = Column(Integer, nullable=False)
    item_id = Column(String, index=True)
    item_name_zh = Column(String)
    count = Column(BigInteger, default=0)
    updated_at = Column(DateTime, nullable=True)
    source = Column(String, default="scan")
    slot = Column(Integer, default=-1)
    updated_at = Column(DateTime, nullable=True)
    source = Column(String, default="scan")

    __table_args__ = (
        Index("idx_detail_wh_item", "warehouse_fk", "item_id"),
        Index("idx_detail_item", "item_id"),
        Index("idx_detail_wh_pos", "warehouse_fk", "container_x", "container_y", "container_z"),
    )

    warehouse = relationship("WarehouseModel")


class ScanStatusModel(Base):
    """Live scan progress for a warehouse."""
    __tablename__ = "scan_status"
    warehouse_fk = Column(String, ForeignKey("warehouses.warehouse_id"), primary_key=True)
    status = Column(String, default="idle")  # idle|scanning|paused|finished|cancelled|queued
    progress = Column(Float, default=0.0)
    current_pos = Column(String, nullable=True)
    total_containers = Column(BigInteger, default=0)
    scanned_containers = Column(BigInteger, default=0)
    failed_containers = Column(BigInteger, default=0)
    items_scanned = Column(BigInteger, default=0)   # 已扫描到的物品总数量
    started_at = Column(DateTime, nullable=True)   # 本次扫描开始时间
    finished_at = Column(DateTime, nullable=True)  # 本次扫描结束时间
    warehouse = relationship("WarehouseModel", back_populates="scan_status")


class ScanQueueModel(Base):
    """Scan queue — warehouses waiting to be scanned, managed by ScanQueueManager.

    status: pending | running | paused | completed | failed | cancelled
    """
    __tablename__ = "scan_queue"
    queue_id = Column(String, primary_key=True)
    warehouse_id = Column(String, ForeignKey("warehouses.warehouse_id"), index=True)
    bot_id = Column(String, index=True)
    priority = Column(Integer, default=0)
    status = Column(String, default="pending", index=True)
    error = Column(Text, nullable=True)
    total_containers = Column(BigInteger, default=0)
    scanned_containers = Column(BigInteger, default=0)
    items_scanned = Column(BigInteger, default=0)
    failed_containers = Column(BigInteger, default=0)
    progress = Column(Float, default=0.0)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    warehouse = relationship("WarehouseModel")


class StorageZoneModel(Base):
    """A storage zone within a warehouse, with its own range and aisle lines."""

    __tablename__ = "storage_zones"

    zone_id = Column(String, primary_key=True)
    warehouse_fk = Column(String, ForeignKey("warehouses.warehouse_id"), index=True)
    name = Column(String, default="")
    range_min_x = Column(Integer, default=0)
    range_min_y = Column(Integer, default=0)
    range_min_z = Column(Integer, default=0)
    range_max_x = Column(Integer, default=0)
    range_max_y = Column(Integer, default=0)
    range_max_z = Column(Integer, default=0)
    aisle_lines = Column(Text, default="[]")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    warehouse = relationship("WarehouseModel", back_populates="zones")


class WarehouseScanSnapshotModel(Base):
    """「上一次完整成功扫描」的聚合快照（下一次扫描对比的基线）。

    每次完整成功扫描结束后整体覆盖（先删后插），只保留「上一次」一份，
    不保留多期历史。失败/不完整的扫描不会触碰本表（避免污染基线）。
    """

    __tablename__ = "warehouse_scan_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    warehouse_fk = Column(String, ForeignKey("warehouses.warehouse_id"), index=True)
    item_id = Column(String, index=True)
    display_name = Column(String, default="")
    count = Column(BigInteger, default=0)
    updated_at = Column(DateTime, nullable=True)
    source = Column(String, default="scan")
    scanned_at = Column(DateTime, nullable=True)

    __table_args__ = (
        Index("idx_scan_snapshot_wh_item", "warehouse_fk", "item_id"),
    )


class WarehouseScanComparisonModel(Base):
    """最近一次完整成功扫描算出的「与上次扫描对比」结果（每仓一行，覆盖更新）。

    payload 为 JSON 文本：{summary: {...}, items: [...]}。
    """

    __tablename__ = "warehouse_scan_comparisons"

    warehouse_fk = Column(String, ForeignKey("warehouses.warehouse_id"), primary_key=True)
    prev_scan_at = Column(DateTime, nullable=True)
    cur_scan_at = Column(DateTime, nullable=True)
    has_previous = Column(Boolean, default=False, nullable=False)
    payload = Column(Text, default="{}")
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
