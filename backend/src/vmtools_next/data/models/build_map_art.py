"""Map Art build task ORM models.

Tables: map_art_tasks, map_art_materials, map_art_bot_assignments, map_art_block_states

Designed per implementation-plan.md Section 4 (Data Model Design).
These are separate from build.py (3D building state machine).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Column, String, Integer, Float, Boolean, DateTime,
    Text, ForeignKey, Index,
)
from sqlalchemy.orm import relationship

from vmtools_next.data.db import Base


def _gen_id() -> str:
    return uuid.uuid4().hex[:12]


class MapArtTask(Base):
    """Map art build task — 2D single-layer projection construction.

    Unlike BuildTaskModel (18-state 3D building), map art tasks use a
    simpler BuildCoordinator + N×BotBuildLoop model.
    """

    __tablename__ = "map_art_tasks"

    task_id = Column(String(12), primary_key=True, default=_gen_id)
    name = Column(String(128), nullable=False)
    description = Column(Text, default="")

    # Projection metadata
    projection_file_path = Column(String(512), nullable=False)
    projection_name = Column(String(256), default="")
    projection_author = Column(String(128), default="")
    projection_size_x = Column(Integer, default=0)
    projection_size_y = Column(Integer, default=0)
    projection_size_z = Column(Integer, default=0)
    projection_total_blocks = Column(Integer, default=0)

    # Build origin (world coordinates)
    origin_x = Column(Integer, default=0)
    origin_y = Column(Integer, default=0)
    origin_z = Column(Integer, default=0)

    # 投影朝向（2026-08-14）：绕 Y 轴顺时针旋转次数（0/1/2/3 = 0°/90°/180°/270°）。
    # 解析时对投影局部坐标统一旋转后落库，前端预览/建造均使用旋转后坐标。
    rotation = Column(Integer, default=0)

    # Status lifecycle: draft → pending → running → completed/failed/cancelled
    status = Column(String(20), default="draft")
    error_message = Column(Text, default="")

    # 暂停原因（2026-12-11 契约二.1）：取值见 dispatch_contract.PauseReason
    # （PAUSED_BY_USER / PAUSED_BY_MAINTENANCE / PAUSED_BY_DEATH_LOOP）。
    # 服务器维护自动暂停 → PAUSED_BY_MAINTENANCE（恢复后自动续建）；
    # 用户手动暂停 → PAUSED_BY_USER（恢复时绝不自动重启）。
    pause_reason = Column(Text, nullable=True)

    # Aggregate progress
    total_blocks = Column(Integer, default=0)
    placed_blocks = Column(Integer, default=0)
    verified_blocks = Column(Integer, default=0)

    # Timestamps
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                         onupdate=lambda: datetime.now(timezone.utc))

    # Org / user
    organization_id = Column(String(36), nullable=True, index=True)
    created_by = Column(String(64), default="")

    # 补货配置（2026-08-14）：JSON 字符串，形如
    # {"go":"/ehomes mdssj","save":"/esethomes dth","return":"/ehomes dth"}
    # go=前往补给点指令 / save=暂存当前位置指令 / return=返回工作位置指令（均可自定义）
    supply_config = Column(Text, default="")
    # 食物配置（2026-08-14 模块A）：JSON，形如
    # {"item_id":"minecraft:cooked_porkchop","go_command":"/res tp lixiangxiang.qwp",
    #  "wait_after_go_ms":5000,"eat_threshold_food":15,"eat_threshold_health":15}
    food_config = Column(Text, default="")

    # 睡觉点（2026-08-16，用户需求：夜晚自动睡觉防怪物/幻翼）：床的方块坐标
    # （世界坐标）。建造循环检测到夜晚可睡窗口 → 暂停建造 → 寻路到该床睡觉 →
    # 天亮醒来传回建造点。未配置（三个均为 NULL）→ 自动睡觉功能跳过。
    sleep_x = Column(Integer, nullable=True)
    sleep_y = Column(Integer, nullable=True)
    sleep_z = Column(Integer, nullable=True)

    # 建造模式（2026-08-19）：strip=旧分区独立模式（Z轴分区），column=新列式协作模式
    # 2026-12-09 方案B：新增 printer=打印机引擎承接（core/map_art_printer_bridge，
    #   单 Bot，Node 引擎放置 + Python 前沿爬行；弃多 bot 协作）。
    # ⚠️ 2026-10-28 B12 修复：全链路默认值统一为 column（此前模型默认 strip、
    #   API 创建强制 column、getattr 兜底 strip → 三处不一致，旧任务/异常行按 strip 跑）。
    #   唯一默认值来源：本列默认 + api/routers/build_map_art.py 的 DEFAULT_BUILD_MODE
    #   （resolve_build_mode()）；调度器（task_scheduler / scheduled_task_scheduler）
    #   不自行判定，一律经 execute_map_art_start 走同一函数。
    #   显式写入 "strip" 的旧任务仍按 strip 跑（兼容，不回改历史数据）。
    build_mode = Column(String(16), default="column")


    # Relationships
    materials = relationship(
        "MapArtMaterial", back_populates="task",
        cascade="all, delete-orphan",
    )
    bot_assignments = relationship(
        "MapArtBotAssignment", back_populates="task",
        cascade="all, delete-orphan",
    )
    block_states = relationship(
        "MapArtBlockState", back_populates="task",
        cascade="all, delete-orphan",
    )
    food_boxes = relationship(
        "MapArtFoodBox", back_populates="task",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        Index("idx_mapart_status", "status"),
        Index("idx_mapart_org", "organization_id"),
    )


class MapArtMaterial(Base):
    """Material requirements for a map art task."""

    __tablename__ = "map_art_materials"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String(12), ForeignKey("map_art_tasks.task_id", ondelete="CASCADE"), nullable=False, index=True)

    item_id = Column(String(128), nullable=False)       # e.g. "minecraft:white_wool"
    display_name = Column(String(256), default="")       # "White Wool"
    required_count = Column(Integer, default=0)
    placed_count = Column(Integer, default=0)
    color_hex = Column(String(7), default="")            # "#FFFFFF"

    task = relationship("MapArtTask", back_populates="materials")


class MapArtBotAssignment(Base):
    """Bot assigned to a region of the map art build task."""

    __tablename__ = "map_art_bot_assignments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String(12), ForeignKey("map_art_tasks.task_id", ondelete="CASCADE"), nullable=False, index=True)
    bot_id = Column(String(64), nullable=False, index=True)
    bot_name = Column(String(128), default="")

    # Region: (x_start, x_end) × (z_start, z_end) — inclusive
    region_x_start = Column(Integer, default=0)
    region_x_end = Column(Integer, default=0)
    region_z_start = Column(Integer, default=0)
    region_z_end = Column(Integer, default=0)

    # Progress within region
    state = Column(String(20), default="idle")  # idle|moving|placing|restocking|waiting|offline|completed
    blocks_placed = Column(Integer, default=0)
    blocks_total = Column(Integer, default=0)
    current_row = Column(Integer, default=-1)            # current Z-row being built
    last_completed_x = Column(Integer, default=-1)       # checkpoint for resume

    # 2026-08-19 列式协作模式：单列分配
    column_index = Column(Integer, nullable=True)         # 分配的列号（自定义x坐标）
    row_direction = Column(Integer, default=1)            # 当前排方向：1=y+ | -1=y-

    # Supply box location
    supply_box_x = Column(Integer, nullable=True)
    supply_box_y = Column(Integer, nullable=True)
    supply_box_z = Column(Integer, nullable=True)

    # Performance
    place_rate = Column(Float, default=0.0)              # blocks/min
    last_update_at = Column(DateTime, nullable=True)

    task = relationship("MapArtTask", back_populates="bot_assignments")

    __table_args__ = (
        Index("idx_mapart_ba_task", "task_id"),
        Index("idx_mapart_ba_bot", "bot_id"),
    )


class MapArtSupplyBox(Base):
    """补货潜影盒配置（2026-08-14）：每种材料对应 1~N 个潜影盒坐标。

    bot 补货时按 sort_order 顺序取货：寻路/传送至坐标附近 → 打开 → 取一组(64) →
    取空则尝试下一个坐标。坐标填世界坐标（玩家站在该坐标附近可交互）。
    """

    __tablename__ = "map_art_supply_boxes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String(12), ForeignKey("map_art_tasks.task_id", ondelete="CASCADE"), nullable=False, index=True)
    item_id = Column(String(128), nullable=False)  # "minecraft:white_wool"
    x = Column(Integer, nullable=False)
    y = Column(Integer, nullable=False)
    z = Column(Integer, nullable=False)
    sort_order = Column(Integer, default=0)  # 同一材料多个潜影盒的取货顺序

    __table_args__ = (
        Index("idx_mapart_sb_task_item", "task_id", "item_id"),
    )


class MapArtSupplyTemplate(Base):
    """补货潜影盒模板（2026-08-14 二期）：可复用的材料↔潜影盒坐标配置。

    用户为一批同类地图画（如纯混凝土系列）配好一套潜影盒坐标后存为模板，
    新任务可一键导入（apply 时按任务实际材料交集过滤）。
    """

    __tablename__ = "map_art_supply_templates"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(128), nullable=False, index=True)
    # JSON：[{"item_id":"minecraft:white_concrete","boxes":[{"x":..,"y":..,"z":..},...]}, ...]
    items_json = Column(Text, default="[]")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                         onupdate=lambda: datetime.now(timezone.utc))


class MapArtSupplyWarehouse(Base):
    """全局补货仓库（2026-08-14 三期）：材料 → 潜影盒坐标映射（全局一份）。

    用户直接设定"某种材料放在哪个潜影盒"，任何地图画任务建造补货时
    自动按材料复用（coordinator 加载任务级配置后合并全局仓库）。
    """

    __tablename__ = "map_art_supply_warehouse"

    id = Column(Integer, primary_key=True, autoincrement=True)
    item_id = Column(String(128), nullable=False, unique=True, index=True)  # "minecraft:white_concrete"
    # JSON：[{"x":..,"y":..,"z":..}, ...]
    boxes_json = Column(Text, default="[]")
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                         onupdate=lambda: datetime.now(timezone.utc))


class MapArtFoodBox(Base):
    """食物潜影盒配置（2026-08-14 模块A）：猪排仓库潜影盒坐标。

    与材料潜影盒分离：食物仓库指令不同（/res tp lixiangxiang.qwp），
    且需等待 5s 才能寻路（指令自带 3s 延迟）。
    """

    __tablename__ = "map_art_food_boxes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String(12), ForeignKey("map_art_tasks.task_id", ondelete="CASCADE"), nullable=False, index=True)
    item_id = Column(String(128), nullable=False, default="minecraft:cooked_porkchop")
    x = Column(Integer, nullable=False)
    y = Column(Integer, nullable=False)
    z = Column(Integer, nullable=False)
    sort_order = Column(Integer, default=0)

    task = relationship("MapArtTask", back_populates="food_boxes")

    __table_args__ = (
        Index("idx_mapart_fb_task_item", "task_id", "item_id"),
    )


class MapArtGlobalConfig(Base):
    """地图画全局配置（2026-08-18）：单行 id=1，存全局共享配置。

    当前承载【食物补货配置】（用户需求：一个任务里改了，其他任务同步生效）：
    config_json = JSON 字符串，如
    {"item_id":"minecraft:cooked_porkchop","go_command":"/res tp lixiangxiang.qwp",
     "wait_after_go_ms":5000,"eat_threshold_food":15,"eat_threshold_health":15}
    未来可扩展其它全局项（key 分区：{"food":{...}, "xxx":{...}}）。
    """

    __tablename__ = "map_art_global_config"

    id = Column(Integer, primary_key=True, default=1)  # 固定单行 id=1
    config_json = Column(Text, default="{}")
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                         onupdate=lambda: datetime.now(timezone.utc))


class MapArtBlockState(Base):
    """Per-block state in the map art build area.

    One row per non-air block in the projection.
    128×128 map art = up to 16384 rows.
    """

    __tablename__ = "map_art_block_states"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String(12), ForeignKey("map_art_tasks.task_id", ondelete="CASCADE"), nullable=False, index=True)

    # World coordinates
    x = Column(Integer, nullable=False)
    y = Column(Integer, nullable=False)
    z = Column(Integer, nullable=False)

    # Block info
    expected_block = Column(String(128), nullable=False)  # e.g. "minecraft:white_wool"
    actual_block = Column(String(128), default="")         # filled after placement verification
    placed = Column(Boolean, default=False)
    verified = Column(Boolean, default=False)

    # Who placed it
    placed_by_bot = Column(String(64), default="")
    placed_at = Column(DateTime, nullable=True)
    verified_at = Column(DateTime, nullable=True)

    task = relationship("MapArtTask", back_populates="block_states")

    __table_args__ = (
        Index("idx_mapart_bs_task_coord", "task_id", "x", "z"),
        # 2026-12-15 遗留清理：流式按区查询是 task_id + z 范围 + x 范围（x0..x1 全 y）；
        # 原 (task_id, x, z) 索引对「按 z 过滤」不友好。补 (task_id, z, x) 复合索引（轻量迁移）。
        Index("idx_mapart_bs_task_zx", "task_id", "z", "x"),
        {"sqlite_autoincrement": True},
    )


class MapArtTaskProgress(Base):
    """任务进度持久化表（2026-08-19 列式协作模式）。

    定期落盘（每 30s，见 `map_art_checkpoint_interval_s`），崩溃/重启后加载断点续建。

    progress_json 结构（2026-10-28 B8 修复：与 `MultiBotCoordinator._persist_progress`
    实际写入 / `load_progress` 实际读取的 key 完全对齐）::

        {
          "squad_index": 1,                     # 当前排号（1-based，仅展示用）
          "direction": 1,                       # 当前排蛇形方向：1=z+ / -1=z-
          "active_bots": ["mf-001", "mf-002"],  # 本排参战 bot
          "offline_bots": [],                   # 减员/离线 bot
          "bot_columns": {"mf-001": 0, ...},    # bot_id → 列号（0-based；世界 X = origin_x + 列号）
          "total_columns": 128,                 # 地图画总列数（size_x）
          "total_rows": 128,                    # 地图画总行数（size_z）
          "placed_total": 2500                  # 全局已放置数（放置成功计数）
        }

    ⚠️ 旧 docstring 写的 `columns` / `total_placed` 是笔误：实际 payload 没有这两个
    key，只有 `bot_columns` / `placed_total` / `total_columns` / `total_rows`。
    """

    __tablename__ = "map_art_task_progress"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String(12), ForeignKey("map_art_tasks.task_id", ondelete="CASCADE"),
                     nullable=False, unique=True, index=True)
    progress_json = Column(Text, default="{}")
    checkpoint_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        {"sqlite_autoincrement": True},
    )
