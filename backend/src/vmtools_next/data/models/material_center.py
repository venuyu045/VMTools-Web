"""综合物资中心（ACE-C）ORM 模型。

五张表（2026-12-29 新增；不触碰既有 warehouse / logistics 表，只通过 ``warehouse_id``
外键引用现有 ``warehouses.warehouse_id``，仓库范围仍复用 ``storage_zones`` 三维框）：

- ``material_points``            物流点 / 机器档案（一个可自定义的名字，不是固定类型库）
- ``material_point_containers`` 物流点的箱子（pickup / dropoff / input / output）
- ``stock_movements``            库存流水（预留 / 在途 / 完成 / 失败 / 退回）
- ``material_transport_rules``  低库存运输规则（数量 < 阈值触发）
- ``material_transport_jobs``   运输任务（状态机 + 只要 Bot 当前动作文本）

设计要点（严格对齐 2026-12-24 用户口述 §五 的 13 问口径）：
- 「机器」= 一个自定义名字/代称，一台机器档案 = 名字 + 坐标 + 传送指令 + 输入箱[] + 输出箱[] + 开关坐标；
- 机器是否开机 = 自定义坐标的红石灯亮/灭（亮 = 开机，灭 = 关机）；
- 「主仓库 / 副仓库」只是名字，机器也算物流点 —— 不设硬编码角色字段；
- 物流点「范围」复用现有 ``StorageZoneModel``，**不双存仓库数据**；``warehouse_id`` 只存引用；
- 不实现自动合成 / 自动采集（用户：「C 除了不碰自动合成给他做完」）。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from vmtools_next.data.db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _new_id(prefix: str) -> str:
    """短随机 ID：与既有 dispatch/coop_room 的 string id 风格一致。"""
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def new_point_id() -> str:
    return _new_id("mp")


def new_container_id() -> str:
    return _new_id("mc")


def new_movement_id() -> str:
    return _new_id("mv")


def new_rule_id() -> str:
    return _new_id("mr")


def new_job_id() -> str:
    return _new_id("mj")


# =====================================================================
# 1) 物流点 / 机器档案
# =====================================================================

class MaterialPointModel(Base):
    """一个物流点（仓库 / 机器 / 其他）—— 名字纯自定义（如主仓库/副仓库/刷石机）。

    ``point_type``：warehouse | machine | other。
    ``warehouse_id``：可选引用现有 ``warehouses.warehouse_id`` —— 只为「同步现有仓库」
    与库存台账基准读取用，**绝不复制仓库数据**；范围直接用现有 ``storage_zones``。
    ``machine_status``：off | running | low_input | full_output | error（机器专用）。
    ``lamp_x/y/z``：红石灯坐标（亮 = 开机，灭 = 关机）；``switch_x/y/z``：拉杆坐标；
    ``keep_loaded``：是否让空闲 Bot 上线并 TPA 过来挂假人；``afk_bot_id``：挂机 Bot。
    """

    __tablename__ = "material_points"

    id = Column(String(64), primary_key=True, default=new_point_id)
    name = Column(String(128), nullable=False, default="")
    # warehouse | machine | other
    point_type = Column(String(16), nullable=False, default="other")
    warehouse_id = Column(
        String(64), ForeignKey("warehouses.warehouse_id"), nullable=True, index=True
    )
    dimension = Column(String(128), nullable=False, default="minecraft:overworld")
    x = Column(Integer, nullable=True)
    y = Column(Integer, nullable=True)
    z = Column(Integer, nullable=True)
    teleport_cmd = Column(String(512), nullable=False, default="")
    # 拉杆坐标（机器开关）
    switch_x = Column(Integer, nullable=True)
    switch_y = Column(Integer, nullable=True)
    switch_z = Column(Integer, nullable=True)
    # 红石灯坐标（亮=running，灭=off）
    lamp_x = Column(Integer, nullable=True)
    lamp_y = Column(Integer, nullable=True)
    lamp_z = Column(Integer, nullable=True)
    # TPA 挂假人开关 + 挂机 Bot
    keep_loaded = Column(Boolean, nullable=False, default=False)
    afk_bot_id = Column(String(64), nullable=True)
    # off | running | low_input | full_output | error
    machine_status = Column(String(16), nullable=False, default="off")
    note = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)

    __table_args__ = (
        Index("idx_material_points_type", "point_type"),
        Index("idx_material_points_warehouse", "warehouse_id"),
    )


class MaterialPointContainerModel(Base):
    """物流点绑定的箱子。

    role：pickup | dropoff | input | output。
    ``item_filter``：JSON 数组字符串（如 ``["minecraft:cobblestone"]``，空数组=全部）。
    ``priority``：同角色多箱时的优先级（大者先）。
    """

    __tablename__ = "material_point_containers"

    id = Column(String(64), primary_key=True, default=new_container_id)
    point_id = Column(
        String(64), ForeignKey("material_points.id"), nullable=False, index=True
    )
    # pickup | dropoff | input | output
    role = Column(String(16), nullable=False, default="pickup")
    x = Column(Integer, nullable=False, default=0)
    y = Column(Integer, nullable=False, default=0)
    z = Column(Integer, nullable=False, default=0)
    # JSON array string（数组元素：物品 ID）
    item_filter = Column(Text, nullable=False, default="[]")
    priority = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=_utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("point_id", "role", "x", "y", "z",
                         name="uq_material_point_container_pos_role"),
        Index("idx_material_containers_point", "point_id"),
    )


# =====================================================================
# 2) 库存流水（台账）
# =====================================================================

class StockMovementModel(Base):
    """库存流水 / 预留台账（ledger 的核心）。

    状态机：reserved（任务创建即预留）→ in_transit（取货后）→ done（卸货完成）；
    失败/取消 → returned（退账/补偿）。可用量 = 基准 + 已完成净入账 - 预留 - 在途。
    """

    __tablename__ = "stock_movements"

    id = Column(String(64), primary_key=True, default=new_movement_id)
    source_point_id = Column(String(64), nullable=True, index=True)
    target_point_id = Column(String(64), nullable=True, index=True)
    item_id = Column(String(128), nullable=False, default="", index=True)
    count = Column(Integer, nullable=False, default=0)
    job_id = Column(String(64), nullable=True, index=True)
    bot_id = Column(String(64), nullable=True)
    # reserved | in_transit | done | failed | returned
    status = Column(String(16), nullable=False, default="reserved", index=True)
    note = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)

    __table_args__ = (
        Index("idx_stock_movements_source_status", "source_point_id", "status"),
        Index("idx_stock_movements_target_status", "target_point_id", "status"),
        Index("idx_stock_movements_job", "job_id"),
        Index("idx_stock_movements_item", "item_id"),
    )


# =====================================================================
# 3) 低库存运输规则
# =====================================================================

class MaterialTransportRuleModel(Base):
    """低库存触发运输规则。

    触发条件只有一种（用户第 8 问）：「数量少于一定数量」= 目标点可用量 < threshold。
    防抖：hysteresis_buffer（迟滞，回升到 threshold+buffer 才重新武装）、cooldown_s（冷却）、
    max_per_hour（每小时限额，防搬空）、在途去重（同规则/同线路已有活跃任务不再触发）。
    """

    __tablename__ = "material_transport_rules"

    id = Column(String(64), primary_key=True, default=new_rule_id)
    name = Column(String(128), nullable=False, default="")
    enabled = Column(Boolean, nullable=False, default=True)
    source_point_id = Column(String(64), nullable=False, default="", index=True)
    target_point_id = Column(String(64), nullable=False, default="", index=True)
    item_id = Column(String(128), nullable=False, default="", index=True)
    # 低库存触发阈值：目标点可用量 < threshold 才触发（严格小于）
    threshold = Column(Integer, nullable=False, default=64)
    # 单次运输量
    transfer_count = Column(Integer, nullable=False, default=64)
    # 迟滞缓冲：触发后需要回升到 threshold + hysteresis_buffer 才重新武装
    hysteresis_buffer = Column(Integer, nullable=False, default=16)
    cooldown_s = Column(Integer, nullable=False, default=60)
    max_per_hour = Column(Integer, nullable=False, default=10)
    priority = Column(Integer, nullable=False, default=0)
    last_triggered_at = Column(DateTime, nullable=True)
    last_note = Column(Text, nullable=False, default="")
    # 迟滞防抖的辅助状态（内部用）：是否处于「已触发、等待回升」的锁定状态
    hysteresis_locked = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)

    __table_args__ = (
        Index("idx_material_rules_enabled", "enabled"),
        Index("idx_material_rules_route", "source_point_id", "target_point_id", "item_id"),
    )


# =====================================================================
# 4) 运输任务（状态机）
# =====================================================================

class MaterialTransportJobModel(Base):
    """一次运输任务。

    status：queued | moving_pickup | picking_up | moving_dropoff | dropping_off |
    done | failed | cancelled。
    ``status_text`` **只放 Bot 当前动作文本**（「运输中」「补料中」「挂机中」「拉开关中」），
    绝不放坐标轨迹（用户第 9 问：只想知道 Bot 现在在做什么）。
    """

    __tablename__ = "material_transport_jobs"

    id = Column(String(64), primary_key=True, default=new_job_id)
    rule_id = Column(String(64), nullable=True, index=True)
    source_point_id = Column(String(64), nullable=False, default="", index=True)
    target_point_id = Column(String(64), nullable=False, default="", index=True)
    item_id = Column(String(128), nullable=False, default="", index=True)
    count = Column(Integer, nullable=False, default=0)
    bot_id = Column(String(64), nullable=True)
    # queued | moving_pickup | picking_up | moving_dropoff | dropping_off | done | failed | cancelled
    status = Column(String(24), nullable=False, default="queued", index=True)
    status_text = Column(String(64), nullable=False, default="排队中")
    error_message = Column(Text, nullable=False, default="")
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)

    __table_args__ = (
        Index("idx_material_jobs_status", "status"),
        Index("idx_material_jobs_rule", "rule_id"),
    )
