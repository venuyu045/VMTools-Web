"""Map Art Build Task API routes.

Per implementation-plan.md Section 5 (API Design).
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_db, get_current_user, require_admin
from vmtools_next.data.models.build_map_art import (
    MapArtTask, MapArtMaterial, MapArtBotAssignment, MapArtBlockState, MapArtSupplyBox, MapArtSupplyTemplate,
    MapArtSupplyWarehouse, MapArtFoodBox, MapArtGlobalConfig, MapArtTaskProgress,
)
from vmtools_next.adapters.litematica.litematica_parser import LitematicaParser
# 2026-10-28 架构重构：引擎唯一实现在 core.map_art（旧 map_art_coordinator /
# multi_bot_coordinator 已退化为 re-export shim）。API 只依赖这几个公共入口：
#   create_coordinator / register_coordinator / unregister_coordinator
#   resolve_coordinator（不分模式取活跃协调器）/ resolve_build_mode（build_mode 唯一默认值）
from vmtools_next.core.map_art import (
    create_coordinator,
    partition_rectangular,
    register_coordinator,
    resolve_build_mode,
    resolve_coordinator,
    unregister_coordinator,
)
from vmtools_next.core.map_art.color_keys import color_key_from_item_id

logger = logging.getLogger("vmtools.map_art_api")
router = APIRouter(prefix="/api/build/map-art", tags=["map-art"])


# ──────────────────────────────────────────────
# build_mode 默认值 / 协调器定位（2026-10-28 重构后为单一来源）
# ──────────────────────────────────────────────
#
# B12（三处默认值不一致）与 P4（列式任务取不到协调器）在本文件的修法：
#
#   · build_mode 默认值 **不再在本文件定义** —— 唯一来源是
#     `core/map_art/registry.py: resolve_build_mode()`（默认 ``column``，
#     非法值/空值/NULL 一律回退 column）。模型列默认（data/models/build_map_art.py）、
#     API 创建、``execute_map_art_start`` 兜底、两个调度器全部走它；
#     历史显式存 ``strip`` 的任务仍按 strip 跑（兼容，不回改历史数据）。
#
#   · 协调器注册表也 **只剩一张**（`core/map_art/registry.py`）——旧版 strip 与
#     column 各一张表，本文件只查 strip 表 → 列式任务（默认模式）的
#     pause/resume/stop、bot 背包、日志、运行中增删 Bot 全部拿不到协调器。
#     现在统一 `resolve_coordinator(task_id)` / `unregister_coordinator(task_id)`。
#
# 本文件只保留两个「读协调器内存」的兼容小工具（新旧引擎字段名不同）。


def _coord_logs(coord, limit: int = 300) -> list[dict]:
    """读协调器内存活动日志（新旧引擎双兼容）。

    - 新引擎：``coord.activity`` 是 ``ActivityLog``（环形缓冲，``recent(limit)``）
    - 旧协调器（shim 前）：``coord._activity_log`` 是 deque
    """
    act = getattr(coord, "activity", None)
    if act is not None and hasattr(act, "recent"):
        try:
            return list(act.recent(limit))
        except Exception:
            pass
    legacy = getattr(coord, "_activity_log", None)
    if legacy is not None:
        try:
            return list(legacy)[-limit:]
        except Exception:
            pass
    return []


def _coord_placed_coords(coord) -> Optional[set]:
    """运行中已放置坐标集合（协调器级优先，其次聚合各 bot loop）。

    ``_placed_coords`` 在新引擎里挂在每个 ``BotRuntime``（``coord.loops[*]``）上，
    协调器本身没有 → 聚合后返回；全部为空则返回 None，让调用方回退读 DB
    （空集合 ≠ 没有放置，不能拿空集合短路 DB 查询）。
    """
    direct = getattr(coord, "_placed_coords", None)
    if direct is not None:
        return set(direct)
    loops = getattr(coord, "loops", None) or getattr(coord, "_loops", None)
    if not isinstance(loops, dict):
        return None
    merged: set = set()
    for loop in loops.values():
        coords = getattr(loop, "_placed_coords", None)
        if coords:
            merged |= set(coords)
    return merged or None


def _coord_total_blocks(coord) -> int:
    """协调器视角的任务总块数（新引擎 ``_total_blocks`` / 旧 ``total_blocks``）。"""
    for attr in ("total_blocks", "_total_blocks", "_task_total"):
        val = getattr(coord, attr, None)
        if isinstance(val, int) and val > 0:
            return val
    return 0


def _loop_bounds(obj) -> Optional[tuple[int, int, int, int]]:
    """从 loop / Region / ColumnRegion 上取区域边界 ``(x0, x1, z0, z1)``（相对坐标）。

    三种形态都有 ``bounds()``（``Region`` / ``ColumnRegion`` / 两种 loop 各自实现），
    统一用它，避免 API 依赖具体引擎类的字段名（列式是 ``column_region``、
    strip 是 ``region``，重构期还会变）。
    """
    if obj is None:
        return None
    fn = getattr(obj, "bounds", None)
    if callable(fn):
        try:
            b = fn()
            if isinstance(b, (tuple, list)) and len(b) == 4:
                return tuple(int(v) for v in b)  # type: ignore[return-value]
        except Exception:
            pass
    for attr in ("region", "column_region"):
        inner = getattr(obj, attr, None)
        if inner is not None and inner is not obj:
            got = _loop_bounds(inner)
            if got is not None:
                return got
    return None


def _region_world(ba, task) -> dict:
    """bot 分配区域（DB 存投影相对坐标）→ 世界坐标。

    2026-10-28 B7 修复：``get_task`` 早已把 region 转世界坐标，但
    ``/tasks/{id}/blocks`` 两个分支仍原样返回相对坐标 → 同一份数据两套语义
    （前端按世界坐标渲染 blocks，区域框却按相对坐标画 → 整框偏移 origin）。
    全 API 统一：region 一律世界坐标。
    """
    ox = task.origin_x or 0
    oz = task.origin_z or 0
    return {
        "x_start": (ba.region_x_start or 0) + ox,
        "x_end": (ba.region_x_end or 0) + ox,
        "z_start": (ba.region_z_start or 0) + oz,
        "z_end": (ba.region_z_end or 0) + oz,
    }


# ──────────────────────────────────────────────
# 公共启动函数（2026-08-12，实施计划阶段 2）
# API 手动启动与任务调度器共用；调用方负责状态管理（置 running/pending/failed）
# ──────────────────────────────────────────────

async def execute_map_art_start(task_id: str, db: Session) -> tuple[bool, str]:
    """实际启动一个地图画任务（重建 layers → 建 coordinator → 收集 MF bots → start）。

    不检查/不修改 task.status（由调用方管理状态，调度器防竞态需要先置 running）。
    返回 (success, message)。
    """
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        return False, "任务不存在"
    if task.status != "running" and not _map_art_task_still_running(db, task_id):
        return False, f"任务状态已变为 {task.status}，已取消启动"

    # 2026-08-19：按 build_mode 选择协调器（column=列式协作 / strip=旧分区独立）
    # ⚠️ 流式改造（2026-12-14）：原此处会 db.query(...).all() 一次性读全表约 47 万行重建 _layers，
    #   对 printer 模式既无必要、又会在「启动/恢复」瞬间把整表读入内存（真实恢复 OOM 复发根因之一）。
    #   现已下沉到「非 printer」分支（见下方），printer 走 start_map_art_task 的分区懒加载。
    # 2026-12-09 方案B：新增 printer=打印机引擎承接（core/map_art_printer_bridge）。
    #   API 手动启动 / TaskScheduler 队列 / 定时任务三路共用本函数 → 完全同源。
    build_mode = resolve_build_mode(task)

    # 地图画建造支持 mineflayer / rust_afk 全功能引擎
    from vmtools_next.main import get_pool_for_engine
    from vmtools_next.core.bot_engine import is_full_feature_engine, resolve_bot_engine
    bot_mcps = {}
    assignments = db.query(MapArtBotAssignment).filter(
        MapArtBotAssignment.task_id == task_id,
        MapArtBotAssignment.state != "released",
    ).all()
    for ba in assignments:
        engine = resolve_bot_engine(ba.bot_id, db)
        if not is_full_feature_engine(engine):
            return False, f"地图画建造仅支持 Mineflayer / Rust Bot：{ba.bot_id} 的引擎为 {engine}"
        # 手动标记「工作中」的 bot 不派活（2026-08-13 任务管理）
        from vmtools_next.core.bot_work import ensure_available_for_work
        err = ensure_available_for_work(db, ba.bot_id, "地图画")
        if err:
            return False, err
        pool = get_pool_for_engine(engine)
        client = pool.get_client(ba.bot_id) if pool else None
        if client:
            if engine == "rust_afk" and hasattr(client, "_send_request"):
                try:
                    await client._send_request("enable_world", {"enabled": True}, timeout=5.0)
                except Exception as _ew_exc:
                    logger.warning("[%s] rust_afk %s enable_world 失败: %s", task_id, ba.bot_id, _ew_exc)
            bot_mcps[ba.bot_id] = (ba.bot_name or ba.bot_id, client)

    if not bot_mcps:
        return False, "没有可用的 Mineflayer / Rust Bot（未连接）"

    # ── 方案B：打印机引擎承接（build_mode="printer"）──
    if build_mode == "printer":
        from vmtools_next.core.map_art_printer_bridge import start_map_art_task
        try:
            ok, msg = await start_map_art_task(task_id, db, bot_mcps)
        except Exception as e:  # noqa: BLE001
            logger.exception("[%s] printer 承接启动失败", task_id)
            return False, f"启动失败：{e}"
        if ok and not _map_art_task_still_running(db, task_id):
            coord = resolve_coordinator(task_id)
            if coord is not None:
                try:
                    await coord.stop()
                finally:
                    unregister_coordinator(task_id)
            return False, "任务在启动期间已暂停/停止/删除，已取消启动"
        return ok, msg

    # 非 printer 模式（column/strip）仍需全量 layers 重建供旧协调器使用；仅在此时才读全表。
    # 2026-12-23 v0.4.0 QA P0-2a：默认 column 任务也走这里 → 原 db.query(_MABS).all() + _layers 循环
    # + create_coordinator 的 _build_2d_matrix 全是同步全表（470k 行秒级）→ 全部 asyncio.to_thread。
    def _load_nonprinter_layers_sync():
        from vmtools_next.data.models.build_map_art import MapArtBlockState as _MABS
        _rows = db.query(_MABS).filter(_MABS.task_id == task_id).all()
        layers: dict[int, list[tuple[int, int, int, str]]] = {}
        ox_, oy_, oz_ = task.origin_x or 0, task.origin_y or 0, task.origin_z or 0
        for _r in _rows:
            layers.setdefault(_r.y - oy_, []).append(
                (_r.x - ox_, _r.y - oy_, _r.z - oz_, _r.expected_block))
        return layers

    _layers = await asyncio.to_thread(_load_nonprinter_layers_sync)
    if not _layers:
        return False, "任务无方块数据（投影解析结果缺失），无法启动"
    if not _map_art_task_still_running(db, task_id):
        return False, "任务在准备期间已暂停/停止/删除，已取消启动"

    coord = await asyncio.to_thread(
        lambda: create_coordinator(
            task_id=task_id,
            projection_data={
                "layers": _layers,
                "regions": {"Main": {
                    "size": {"x": task.projection_size_x, "z": task.projection_size_z},
                }},
            },
            origin_x=task.origin_x,
            origin_y=task.origin_y,
            origin_z=task.origin_z,
            build_mode=build_mode,
        )
    )

    try:
        if not _map_art_task_still_running(db, task_id):
            return False, "任务在启动前已暂停/停止/删除，已取消启动"
        await coord.start(bot_mcps)
        # 单注册表（column/strip 同一张，resolve_coordinator 不再需要 or 两次）
        register_coordinator(task_id, coord)
        if not _map_art_task_still_running(db, task_id):
            try:
                await coord.stop()
            finally:
                unregister_coordinator(task_id)
            return False, "任务在启动期间已暂停/停止/删除，已取消启动"
    except Exception as e:
        # 2026-08-14 审查修复：coord.start（连接 bot/初始化 loop）抛异常时
        # 会直接 500 且任务停留在 running（调用方已先置 running 落库）→
        # 捕获并返回失败，由调用方置 failed + 写 error_message。
        logger.exception("[%s] Map art start failed", task_id)
        return False, f"启动失败：{e}"
    return True, "started"


async def _broadcast_task_queue() -> None:
    """广播任务队列变化（任务中心实时刷新）。"""
    try:
        from vmtools_next.data.db import sio
        await sio.emit("task_queue_update", {"ts": datetime.now(timezone.utc).isoformat()})
    except Exception:
        pass


# ──────────────────────────────────────────────
# 2026-12-23 v0.4.0 P-1：地图画启停快路径
# ──────────────────────────────────────────────
# control_task 是 async 路由，execute_map_art_start 里的全表 count / build_targets
# 都在主事件循环上同步跑（秒级）→ 所有 HTTP 排队 15s+。改为：先把 status=running
# 落库，再把 execute_map_art_start 丢到 asyncio 后台任务（独立 Session）执行，
# HTTP 立刻返回。
_STARTING_TASKS: set[str] = set()
# 持有后台 Task 的强引用，避免 asyncio 只弱引用导致任务中途被 GC（完成后回调移除）
_BACKGROUND_START_TASKS: set[asyncio.Task] = set()

def _map_art_task_still_running(db: Session, task_id: str) -> bool:
    """后台启动期间重新读取任务状态：被暂停/停止/删除后必须中止启动。

    control_task 是 async，execute_map_art_start 在后台可耗时数秒~数十秒；
    期间用户 stop/pause/delete 时协调器尚未注册，只能靠状态复核发现取消意图。
    """
    try:
        db.expire_all()
        fresh = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
        return fresh is not None and fresh.status == "running"
    except Exception as exc:
        logger.warning("[%s] 复核地图画任务状态失败: %s", task_id, exc)
        return False


async def _run_map_art_start_background(task_id: str) -> None:
    """后台执行 execute_map_art_start（用独立 Session —— 请求的 db Session 已 close）。

    成功：什么都不用做（execute_map_art_start 自己注册 coordinator）。
    失败：task.status=failed + error_message + commit + _broadcast_task_queue()。
    无论成败 finally 把 task_id 从 _STARTING_TASKS 移除（允许后续重试）。
    """
    try:
        from vmtools_next.data.db import get_session_factory

        db = get_session_factory()()
        try:
            try:
                ok, msg = await execute_map_art_start(task_id, db)
            except Exception as e:  # noqa: BLE001
                logger.exception("[%s] 地图画任务后台启动异常", task_id)
                ok, msg = False, f"启动失败：{e}"
            if not ok:
                try:
                    # QA P1-4：execute_map_art_start 的异常可能把 Session 弄成 PendingRollback →
                    # 先 rollback 再查（否则 db.query 再抛，task 永远卡 running）。
                    try:
                        db.rollback()
                    except Exception:
                        pass
                    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
                    if task is not None and task.status == "running":
                        task.status = "failed"
                        task.error_message = msg
                        db.commit()
                except Exception:
                    logger.exception("[%s] 地图画任务后台启动失败后写 failed 状态异常", task_id)
                await _broadcast_task_queue()
            else:
                # 启动成功不代表用户没有在准备期间暂停/停止/删除：再次复核状态并清理协调器
                try:
                    if not _map_art_task_still_running(db, task_id):
                        coord = resolve_coordinator(task_id)
                        if coord is not None:
                            try:
                                await coord.stop()
                            finally:
                                unregister_coordinator(task_id)
                        logger.info("[%s] 地图画任务在后台启动期间已停止/删除，已撤销协调器", task_id)
                except Exception:
                    logger.exception("[%s] 地图画任务后台启动状态复核失败", task_id)
        finally:
            try:
                db.close()
            except Exception:
                pass
    except Exception:
        logger.exception("[%s] 地图画任务后台启动流程异常", task_id)
    finally:
        _STARTING_TASKS.discard(task_id)


def _spawn_map_art_start_background(task_id: str) -> bool:
    """把 execute_map_art_start 丢到后台（调用前必须已把 task.status=running 落库）。

    回 True=已起后台；False=该 task 已有一个启动在跑（QA P1-5：调用方必须据此回 400，
    不能静默当作成功返回 200）。
    """
    if task_id in _STARTING_TASKS:
        return False
    _STARTING_TASKS.add(task_id)
    try:
        _t = asyncio.create_task(_run_map_art_start_background(task_id))
    except Exception:
        _STARTING_TASKS.discard(task_id)
        raise
    _BACKGROUND_START_TASKS.add(_t)
    _t.add_done_callback(_BACKGROUND_START_TASKS.discard)
    return True


# ──────────────────────────────────────────────
# Pydantic schemas
# ──────────────────────────────────────────────

class MapArtTaskCreate(BaseModel):
    name: str
    projection_file_path: str
    origin_x: int = 0
    origin_y: int = 64
    origin_z: int = 0
    bot_ids: list[str] = []
    organization_id: Optional[str] = None
    # 投影朝向（2026-08-14）：绕 Y 轴顺时针旋转次数 0/1/2/3 = 0°/90°/180°/270°
    rotation: int = 0
    # 建造模式（2026-08-19）：column=新列式协作（默认）/ strip=旧分区独立
    build_mode: str = "column"


class MapArtTaskResponse(BaseModel):
    task_id: str
    name: str
    status: str
    projection_name: str
    projection_author: str
    projection_size_x: int
    projection_size_z: int
    total_blocks: int
    placed_blocks: int
    created_at: str
    # 投影朝向（2026-08-14）：0/1/2/3 = 0°/90°/180°/270°
    rotation: int = 0


class TaskControlRequest(BaseModel):
    action: str  # start | pause | resume | stop


class TaskUpdateRequest(BaseModel):
    """允许在非运行状态下调整任务名称、建造原点或模式，免删重传投影。"""
    name: Optional[str] = None
    origin_x: Optional[int] = None
    origin_y: Optional[int] = None
    origin_z: Optional[int] = None
    build_mode: Optional[str] = None


# 控制动作中文标签（2026-08-13 汉化）
_ACTION_LABELS = {
    "start": "启动",
    "pause": "暂停",
    "resume": "继续",
    "stop": "停止",
}


class BotManageRequest(BaseModel):
    action: str  # add | remove
    bot_id: str


class SupplyConfigRequest(BaseModel):
    """补货传送指令（2026-08-14）：三个指令均可自定义 + 固定返回兜底指令。"""
    go: str = ""       # 前往补给点指令（如 "/ehomes mdssj"）
    save: str = ""     # 暂存当前位置指令（如 "/esethome dth"）
    # 前端 JSON 字段名为 "return"（Python 关键字不能做字段名），用 alias 映射到 return_
    return_: str = Field(default="", alias="return")
    # 2026-08-14：固定返回指令（死亡/意外导致临时点不在地图画区域时的兜底传送）
    return_fixed: str = ""
    # 需求 B（2026-12-11）：每材料/每色自带传送 home，如 {"white_concrete": "c_white"}。
    # 缺某色 → /ehomes c_<color> 到该色箱取够 → /ehomes dth 返回续建。
    item_homes: dict[str, str] = {}
    # 批量补货是否逐色直传 home（默认 False=仓库锚点 + 相邻箱走位；单色/演示可 True）
    use_item_homes: bool = False
    # 仓库锚点 home 名（默认沿用 go 指令里的 home，如 mdssj/wh16）
    warehouse_anchor: str = ""
    # 2026-12-11 契约三.3：每「颜色 → 自定义传送指令」映射（如 {"white": "/ehomes c_white"}）
    item_commands: dict[str, str] = {}
    # 是否启用逐色自定义指令（True=引擎按 color 取 item_commands 传送）
    use_item_commands: bool = False
    # 2026-12-12：建造推进模式（任务级）。""/"region"=默认区域前沿爬行（稳）；
    #   "strip_sweep"=条带扫掠单 Bot R3（快，用 /ehomes 复位，无 /tp 亦可）。
    path_mode: str = ""
    # 2026-12-12：strip 每区开工复位方式：""(跟随全局/默认 ehomes) | ehomes | tp | off
    strip_reset_mode: str = ""


class SupplyBoxCoord(BaseModel):
    x: int
    y: int
    z: int


class SupplyBoxItem(BaseModel):
    """一种材料对应的潜影盒坐标列表。"""
    item_id: str
    boxes: list[SupplyBoxCoord] = []


class SupplyBoxesRequest(BaseModel):
    items: list[SupplyBoxItem] = []


class SupplyCommandsRequest(BaseModel):
    """全局「颜色→自定义传送指令」保存请求（2026-12-19）。

    item_commands 形如 ``{"white": "/ehomes baise", "light_blue": "/ehomes danlanse"}``，
    颜色键与 get_supply_config 的 colors[].color 同一套推导（color_key_from_item_id）。
    """
    item_commands: dict[str, str] = {}


class FoodConfigRequest(BaseModel):
    """食物补货配置（2026-08-14 模块A）：猪排仓库 + 进食阈值。"""
    item_id: str = "minecraft:cooked_porkchop"
    go_command: str = "/res tp lixiangxiang.qwp"
    wait_after_go_ms: int = 5000
    # 2026-12-20：拆分为两个独立开关（兼容旧字段 auto_food_enabled）
    # auto_eat_enabled：低于阈值时吃副手/背包里的食物
    # auto_food_restock_enabled：副手与背包都没有食物时去猪排仓库补货
    auto_food_enabled: Optional[bool] = None
    auto_eat_enabled: Optional[bool] = None
    auto_food_restock_enabled: Optional[bool] = None
    eat_threshold_food: int = 15
    eat_threshold_health: int = 15


class SupplyTemplateCreate(BaseModel):
    """补货潜影盒模板（2026-08-14 二期）：可复用配置。"""
    name: str
    items: list[SupplyBoxItem] = []


class SupplyTemplateApply(BaseModel):
    task_id: str


class SleepPointRequest(BaseModel):
    """地图画建造睡觉点（2026-08-16）：床的方块坐标（世界坐标）。

    未配置（x/y/z 任意为 0）→ 清空睡觉点（建造循环跳过自动睡觉）。
    """
    x: int = 0
    y: int = 0
    z: int = 0


# 2026-10-28 B5：此处原有 `_load_global_warehouse(db)`（读 map_art_supply_warehouse
# 拼 {item_id: [(x,y,z)]}），全仓无任何调用点 —— 属死代码，已删除。
# 「全局仓库合并进任务补货配置」这件事在协调器内实现：
#   `MapArtCoordinator._load_supply_data()`（core/map_art_coordinator.py）自己查
#   `MapArtSupplyBox`（任务级）+ `MapArtSupplyWarehouse`（全局），任务级优先合并后
#   传给每个 BotBuildLoop；API 层不需要也不应该再算一遍。
# 全局仓库的读/写仍由本文件的 GET/PUT `/supply-warehouse` 两个端点负责。


def _default_supply_config() -> dict:
    """任务级补货指令默认值（config 可配，见 config.py map_art_supply_*_command）。"""
    from vmtools_next.config import get_config as _cfg
    try:
        mf = _cfg().mineflayer
        return {
            "go": getattr(mf, "map_art_supply_go_command", "/ehomes mdssj") or "/ehomes mdssj",
            "save": getattr(mf, "map_art_supply_save_command", "/esethome dth") or "/esethome dth",
            "return": getattr(mf, "map_art_supply_return_command", "/ehomes dth") or "/ehomes dth",
            "return_fixed": getattr(mf, "map_art_supply_fixed_return_command", "/ehomes mapart") or "/ehomes mapart",
            "path_mode": "",
            "strip_reset_mode": "",
        }
    except Exception:
        return {"go": "/ehomes mdssj", "save": "/esethome dth", "return": "/ehomes dth",
                "return_fixed": "/ehomes mapart", "path_mode": "", "strip_reset_mode": ""}


def _parse_supply_config(raw: Optional[str]) -> dict:
    """解析任务级 supply_config（JSON），缺省回退默认。"""
    default = _default_supply_config()
    if not raw:
        return default
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return default
        cfg = {
            "go": str(data.get("go") or default["go"]),
            "save": str(data.get("save") or default["save"]),
            "return": str(data.get("return") or default["return"]),
            "return_fixed": str(data.get("return_fixed") or default["return_fixed"]),
            "item_homes": {
                str(k): str(v) for k, v in (data.get("item_homes") or {}).items() if v
            } if isinstance(data.get("item_homes"), dict) else {},
            "use_item_homes": bool(data.get("use_item_homes", False)),
            "warehouse_anchor": str(data.get("warehouse_anchor") or ""),
            # 2026-12-11 契约三.3：逐色自定义指令（原样透传，供 runtime 消费）
            "item_commands": {
                str(k): str(v) for k, v in (data.get("item_commands") or {}).items()
            } if isinstance(data.get("item_commands"), dict) else {},
            "use_item_commands": bool(data.get("use_item_commands", False)),
            # 2026-12-12：任务级建造推进模式（""/region/strip_sweep）与 strip 复位方式
            "path_mode": str(data.get("path_mode") or ""),
            "strip_reset_mode": str(data.get("strip_reset_mode") or ""),
        }
        # 2026-12-13：凭空放置开关——仅在显式给出时透传（缺省不写入，避免覆盖 env 默认）
        if "place_in_air" in data:
            cfg["place_in_air"] = bool(data.get("place_in_air"))
        return cfg
    except Exception:
        return default


def _default_food_config() -> dict:
    """食物配置默认值（2026-08-14 模块A）。"""
    from vmtools_next.config import get_config as _cfg
    try:
        mf = _cfg().mineflayer
        af = bool(getattr(mf, "map_art_auto_food_enabled", False))
        return {
            "item_id": getattr(mf, "map_art_food_item", "minecraft:cooked_porkchop"),
            "go_command": getattr(mf, "map_art_food_go_command", "/res tp lixiangxiang.qwp"),
            "wait_after_go_ms": int(getattr(mf, "map_art_food_wait_after_go_ms", 5000)),
            "auto_food_enabled": af,
            "auto_eat_enabled": bool(getattr(mf, "map_art_auto_eat_enabled", af)),
            "auto_food_restock_enabled": bool(getattr(mf, "map_art_auto_food_restock_enabled", af)),
            "eat_threshold_food": int(getattr(mf, "map_art_eat_threshold_food", 15)),
            "eat_threshold_health": int(getattr(mf, "map_art_eat_threshold_health", 15)),
        }
    except Exception:
        return {
            "item_id": "minecraft:cooked_porkchop",
            "go_command": "/res tp lixiangxiang.qwp",
            "wait_after_go_ms": 5000,
            "auto_food_enabled": False,
            "auto_eat_enabled": False,
            "auto_food_restock_enabled": False,
            "eat_threshold_food": 15,
            "eat_threshold_health": 15,
        }


def _parse_food_config(raw: Optional[str]) -> dict:
    """解析任务级 food_config（JSON），缺省回退默认。"""
    default = _default_food_config()
    if not raw:
        return default
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            return default
        # ⚠️ bool 陷阱：不能用 `data.get('auto_food_enabled') or default`——
        # False 会被 `or` 吃成 True（关闭开关失效）。必须显式判键存在与否。
        _af = bool(data["auto_food_enabled"] if "auto_food_enabled" in data else default["auto_food_enabled"])
        _eat = bool(data["auto_eat_enabled"] if "auto_eat_enabled" in data else _af)
        _restock = bool(data["auto_food_restock_enabled"] if "auto_food_restock_enabled" in data else _af)
        return {
            "item_id": str(data.get("item_id") or default["item_id"]),
            "go_command": str(data.get("go_command") or default["go_command"]),
            "wait_after_go_ms": int(data.get("wait_after_go_ms") or default["wait_after_go_ms"]),
            "auto_food_enabled": bool(_eat or _restock),
            "auto_eat_enabled": _eat,
            "auto_food_restock_enabled": _restock,
            "eat_threshold_food": int(data.get("eat_threshold_food") or default["eat_threshold_food"]),
            "eat_threshold_health": int(data.get("eat_threshold_health") or default["eat_threshold_health"]),
        }
    except Exception:
        return default


# ──────────────────────────────────────────────
# Routes
# ──────────────────────────────────────────────

@router.post("/tasks", response_model=MapArtTaskResponse)
async def create_task(
    data: MapArtTaskCreate,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """Create a new map art build task from a Litematica projection file."""
    # 地图画建造仅支持 mineflayer 引擎（投影解析/建造执行均为 MF 专属）
    # 必须至少选 1 个 MF bot：空列表会创建 "unassigned" 分配 → 启动时被 MF-only
    # 校验拒绝 → 任务永远无法启动（P1 修复：创建时即强校验）。
    if not data.bot_ids:
        raise HTTPException(status_code=400, detail="请至少选择 1 个 Mineflayer Bot")
    # 去重保持顺序：重复 bot_id 会生成重复分配并把区域拆成多份
    data.bot_ids = list(dict.fromkeys(bid for bid in data.bot_ids if str(bid).strip()))
    if not data.bot_ids:
        raise HTTPException(status_code=400, detail="请至少选择 1 个 Mineflayer Bot")
    # M5（2026-12-10 QA）：printer 承接为单 Bot 全量，创建端强制只取第 1 个（避免多选白占/进度串行覆盖）。
    if resolve_build_mode(data.build_mode) == "printer" and len(data.bot_ids) > 1:
        logger.warning("[map-art] printer 模式仅支持单 Bot，忽略其余 %d 个：%s",
                       len(data.bot_ids) - 1, data.bot_ids[1:])
        data.bot_ids = data.bot_ids[:1]
    from vmtools_next.core.bot_engine import is_full_feature_engine, resolve_bot_engine
    for bid in data.bot_ids:
        engine = resolve_bot_engine(bid, db)
        if not is_full_feature_engine(engine):
            raise HTTPException(
                status_code=400,
                detail=f"地图画建造仅支持 Mineflayer / Rust Bot：{bid} 的引擎为 {engine}",
            )
        # 手动标记「工作中」的 bot 不派活（2026-08-13 任务管理）
        from vmtools_next.core.bot_work import ensure_available_for_work
        err = ensure_available_for_work(db, bid, "地图画")
        if err:
            raise HTTPException(status_code=400, detail=err)

    # 路径安全：只允许解析已上传目录内的投影文件（防任意路径文件读取）
    from pathlib import Path as _Path
    _upload_dir = (_Path(__file__).resolve().parent.parent.parent.parent.parent
                   / "uploads" / "build_projections").resolve()
    _proj_path = _Path(data.projection_file_path).resolve()
    # 2026-08-14 审查修复：原用 str.startswith 前缀匹配，存在目录前缀边界绕过
    # （如 /uploads/build_projections_evil/x.litematic 可通过校验）→ 改用 is_relative_to
    try:
        _inside_upload = _proj_path.is_relative_to(_upload_dir)
    except Exception:
        _inside_upload = False
    if not _inside_upload or not _proj_path.is_file():
        raise HTTPException(status_code=400, detail="projection_file_path 必须位于上传目录内")
    # Parse projection to get metadata and materials
    try:
        parsed = await LitematicaParser.parse_file(data.projection_file_path)
        info = await LitematicaParser.get_projection_info(
            data.projection_file_path,
            origin_x=data.origin_x,
            origin_y=data.origin_y,
            origin_z=data.origin_z,
        )
        reqs = await LitematicaParser.get_material_requirements(data.projection_file_path)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"投影解析失败：{e}")
    # 2026-08-18：解析结果为空（投影无方块数据/解析失败静默返回空）→ 明确报错，
    # 避免创建 total_blocks=0 的空任务（前端预览/材料需求不显示的根因之一）。
    if (info.total_blocks or 0) <= 0 or not parsed.layers:
        raise HTTPException(
            status_code=400,
            detail="投影解析结果为空（0 个方块）：请检查投影文件是否包含方块数据，"
                   "或重新在 Litematica 中导出（确保有实际放置的方块）",
        )

    # P2-12（2026-10-28 放宽）：原实现直接 400 拒绝任何 region Position≠0 的投影。
    # B9 修复后解析层已把 `layers` 归一化成 **0-based 相对坐标**（相对全局原点 =
    # 各 region Position 逐轴最小值，见 litematica_parser._build_parsed_from_regions），
    # 落库时再 origin + 相对 → 带偏移/多 region 的投影现在能正确建造。
    # 因此这里从「拒绝」降级为「告警」，只在日志里留痕便于排障。
    _offset_regions = [
        (rname, rinfo.get("position") or {})
        for rname, rinfo in (parsed.regions or {}).items()
        if (rinfo.get("position") or {}).get("x") != 0
        or (rinfo.get("position") or {}).get("y") != 0
        or (rinfo.get("position") or {}).get("z") != 0
    ]
    if _offset_regions:
        logger.info(
            "[map-art] 投影 %s 含 %d 个带偏移/多 region（%s），已按全局原点归一化为 0-based 相对坐标",
            data.projection_file_path, len(_offset_regions),
            ", ".join(f"{n}:({p.get('x')},{p.get('y')},{p.get('z')})" for n, p in _offset_regions[:3]))

    # 朝向旋转（2026-08-14）：解析结果统一按 rotation 旋转后落库，
    # 前端预览 / Bot 建造 / 断点续建全部使用旋转后坐标（DB 即旋转后的最终数据）。
    rotation = int(data.rotation or 0) % 4
    if rotation:
        import copy as _copy

        from vmtools_next.adapters.litematica.litematica_parser import rotate_layers
        # ⚠️ parse_file 带 TTLCache：`parsed` 是**缓存对象**，直接改它的 layers 会让
        # 同一文件第二次带旋转建任务时二次旋转（整幅画错位）。先浅拷贝再换 layers。
        parsed = _copy.copy(parsed)
        parsed.layers = rotate_layers(parsed.layers, rotation, info.size_x, info.size_z)
        # 90°/270° 时宽深互换（投影局部坐标已旋转，尺寸随之互换）
        if rotation in (1, 3):
            info.size_x, info.size_z = info.size_z, info.size_x

    # Create task
    task = MapArtTask(
        name=data.name,
        projection_file_path=data.projection_file_path,
        projection_name=info.name,
        projection_author=info.author,
        projection_size_x=info.size_x,
        projection_size_y=info.size_y,
        projection_size_z=info.size_z,
        projection_total_blocks=info.total_blocks,
        origin_x=data.origin_x,
        origin_y=data.origin_y,
        origin_z=data.origin_z,
        total_blocks=info.total_blocks,
        organization_id=data.organization_id or getattr(user, "organization_id", None),
        created_by=getattr(user, "game_id", str(user)),
        supply_config=json.dumps(_default_supply_config(), ensure_ascii=False),
        food_config=json.dumps(_default_food_config(), ensure_ascii=False),
        rotation=rotation,
        # 2026-08-19：新任务默认列式协作模式（多Bot排级蛇形）
        # 2026-10-28 B12：默认值与模型列默认 / getattr 兜底统一走 resolve_build_mode()
        # （= "column"）；传了非法值也回退 column，不再把脏值写进库。
        build_mode=resolve_build_mode(data.build_mode),
    )
    db.add(task)
    db.flush()

    # Material requirements（2026-08-14：display_name 存中文权威名，前端直接显示中文）
    from vmtools_next.core.item_names_zh import get_item_zh as _item_zh
    for req in reqs:
        mat = MapArtMaterial(
            task_id=task.task_id,
            item_id=req.item_id,
            display_name=_item_zh(req.item_id),
            required_count=req.count,
        )
        db.add(mat)

    # Initial bot assignments (regions)
    n_bots = max(len(data.bot_ids), 1)
    regions = partition_rectangular(info.size_x, info.size_z, n_bots)
    for i, bot_id in enumerate(data.bot_ids or ["unassigned"]):
        r = regions[i]
        ba = MapArtBotAssignment(
            task_id=task.task_id,
            bot_id=bot_id,
            region_x_start=r.x_start,
            region_x_end=r.x_end,
            region_z_start=r.z_start,
            region_z_end=r.z_end,
            blocks_total=r.block_count,
        )
        db.add(ba)

    # Block states（P2-19：bulk insert 分批提交，避免 16384+ 条单 commit 过慢）
    # ⚠️ 2026-08-13 修复：此前误写 `layers`（未定义变量）→ NameError 500；
    # 方块数据来自 parse_file 返回的 parsed.layers（y_offset → [(x,y,z,block)]，
    # 投影 Position=(0,0,0) 校验后为相对坐标 0..size-1）。
    # 2026-08-16 P0-5/B4：落库统一转【世界坐标】（origin + 相对），与运行中
    # _flush_db / _restore_progress / get_task_blocks 的世界坐标语义一致。
    _ox, _oy, _oz = data.origin_x or 0, data.origin_y or 0, data.origin_z or 0
    _payload = [
        {"task_id": task.task_id, "x": wx + _ox, "y": wy + _oy, "z": wz + _oz,
         "expected_block": block_id}
        for y_offset, blocks in parsed.layers.items()
        for wx, wy, wz, block_id in blocks
    ]
    for i in range(0, len(_payload), 1000):
        db.execute(MapArtBlockState.__table__.insert(), _payload[i:i + 1000])

    db.commit()

    return MapArtTaskResponse(
        task_id=task.task_id,
        name=task.name,
        status=task.status,
        projection_name=task.projection_name,
        projection_author=task.projection_author or "",
        projection_size_x=task.projection_size_x,
        projection_size_z=task.projection_size_z,
        total_blocks=task.total_blocks,
        placed_blocks=task.placed_blocks,
        created_at=task.created_at.isoformat() if task.created_at else "",
        rotation=task.rotation or 0,
    )


@router.get("/tasks")
def list_tasks(
    status: Optional[str] = None,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """List map art build tasks, optionally filtered by status."""
    q = db.query(MapArtTask)
    if status:
        q = q.filter(MapArtTask.status == status)
    tasks = q.order_by(MapArtTask.created_at.desc()).limit(50).all()
    return {
        "tasks": [
            {
                "task_id": t.task_id,
                "name": t.name,
                "status": t.status,
                "projection_name": t.projection_name,
                "total_blocks": t.total_blocks,
                "placed_blocks": t.placed_blocks,
                "projection_size_x": t.projection_size_x,
                "projection_size_z": t.projection_size_z,
                "created_at": t.created_at.isoformat() if t.created_at else "",
                "error_message": t.error_message or "",
                "pause_reason": getattr(t, "pause_reason", None),
                # 2026-10-28：列表页要展示建造模式（前端缺失时降级为 '-'）
                "build_mode": resolve_build_mode(t),
            }
            for t in tasks
        ],
        "total": len(tasks),
    }


# ──────────────────────────────────────────────
# 2026-12-23 v0.4.0 P-2/P-3：get_task 的 _placed_by_mat 30s TTL 缓存
# ──────────────────────────────────────────────
# get_task 原来每次都跑 map_art_block_states 全表 GROUP BY expected_block
# （737k 行实测 ~5.8s）→ 30s TTL 内存缓存（key=task_id），命中 0 次 DB。
# 同 app.py::_material_placed_map 的 30s 经验（不 import app.py）。
_PLACED_BY_MAT_CACHE: dict[str, tuple[float, dict[str, int]]] = {}
_PLACED_BY_MAT_CACHE_TTL = 30.0
_PLACED_BY_MAT_CACHE_LOCK = threading.Lock()
# 同一 task 的并发首次加载只放一个线程去查（single-flight），其余等它的结果
_PLACED_BY_MAT_INFLIGHT: dict[str, threading.Event] = {}


def _placed_by_mat_cache_get(task_id: str, now: Optional[float] = None) -> Optional[dict[str, int]]:
    """读 _placed_by_mat 的 30s TTL 缓存；未命中/已过期返回 None（供测试/内部用）。"""
    with _PLACED_BY_MAT_CACHE_LOCK:
        hit = _PLACED_BY_MAT_CACHE.get(task_id)
        if hit is None:
            return None
        ts, val = hit
        if (time.time() if now is None else now) - ts >= _PLACED_BY_MAT_CACHE_TTL:
            _PLACED_BY_MAT_CACHE.pop(task_id, None)
            return None
        return dict(val)


def _placed_by_mat_cache_set(task_id: str, val: dict[str, int],
                             now: Optional[float] = None) -> None:
    """写 _placed_by_mat 缓存（记录写入时刻，TTL 30s）。"""
    with _PLACED_BY_MAT_CACHE_LOCK:
        _PLACED_BY_MAT_CACHE[task_id] = (time.time() if now is None else now, dict(val))


def _placed_by_mat_cache_clear(task_id: Optional[str] = None) -> None:
    """清 _placed_by_mat 缓存：task_id=None 全清；否则只清该任务（供测试/control 后用）。"""
    with _PLACED_BY_MAT_CACHE_LOCK:
        if task_id is None:
            _PLACED_BY_MAT_CACHE.clear()
        else:
            _PLACED_BY_MAT_CACHE.pop(task_id, None)


def _evict_material_placed_cache(task_id: str) -> None:
    """2026-12-23 v0.4.0 P-5：control 改状态后清该任务的 _placed_by_mat 缓存，防陈旧。"""
    _placed_by_mat_cache_clear(task_id)


def _placed_by_mat_query(db: Session, task_id: str) -> dict[str, int]:
    """按 expected_block 聚合 placed=True 的行数（原 get_task 内联查询，SQL 不动）。"""
    from sqlalchemy import func as _func

    out: dict[str, int] = {}
    try:
        _agg_rows = db.query(
            MapArtBlockState.expected_block, _func.count(),
        ).filter(
            MapArtBlockState.task_id == task_id,
            MapArtBlockState.placed.is_(True),
        ).group_by(MapArtBlockState.expected_block).all()
        for _eb, _cnt in _agg_rows:
            _key = str(_eb or "").split("[")[0]
            out[_key] = _cnt
    except Exception:
        pass  # 聚合失败回退原 placed_count（保持接口可用）
    return out


def _placed_by_mat_get(db: Session, task_id: str) -> dict[str, int]:
    """get_task 的 _placed_by_mat：30s TTL 缓存 + single-flight（锁只护缓存，不跨查询持有）。"""
    hit = _placed_by_mat_cache_get(task_id)
    if hit is not None:
        return hit

    # single-flight：只有第一个线程查 DB，其余等同 key 的 Event 结果，避免并发重复 GROUP BY。
    with _PLACED_BY_MAT_CACHE_LOCK:
        # 进锁后再看一次：可能在上面的 get 与进锁之间，别的线程已把缓存填好
        hit = _PLACED_BY_MAT_CACHE.get(task_id)
        if hit is not None and (time.time() - hit[0]) < _PLACED_BY_MAT_CACHE_TTL:
            return dict(hit[1])
        ev = _PLACED_BY_MAT_INFLIGHT.get(task_id)
        if ev is None:
            ev = threading.Event()
            _PLACED_BY_MAT_INFLIGHT[task_id] = ev
            leader = True
        else:
            leader = False

    if not leader:
        ev.wait(timeout=30.0)
        hit = _placed_by_mat_cache_get(task_id)
        return hit if hit is not None else {}

    try:
        out = _placed_by_mat_query(db, task_id)
        _placed_by_mat_cache_set(task_id, out)
        return dict(out)
    finally:
        with _PLACED_BY_MAT_CACHE_LOCK:
            _PLACED_BY_MAT_INFLIGHT.pop(task_id, None)
        ev.set()


@router.get("/tasks/{task_id}")
def get_task(task_id: str, db: Session = Depends(get_db), user=Depends(require_admin)):
    """Get full task details including materials and bot assignments."""
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    materials = db.query(MapArtMaterial).filter(
        MapArtMaterial.task_id == task_id
    ).all()
    bots = db.query(MapArtBotAssignment).filter(
        MapArtBotAssignment.task_id == task_id
    ).all()

    # 2026-10-28：运行中任务的「列号/排号/状态」用协调器实时值覆盖 DB 快照
    # （DB 里的 column_index 是启动时写的，列式排级推进后会过期）。
    _live: dict[str, dict] = {}
    try:
        _coord = resolve_coordinator(task_id)
        for _bid, _lp in (getattr(_coord, "loops", None) or {}).items():
            try:
                _live[_bid] = {
                    "state": _lp.progress.state,
                    **( _lp.status_extra() or {} ),
                }
            except Exception:
                continue
    except Exception:
        pass

    # 2026-08-16 审查修复：MapArtMaterial.placed_count 无更新路径 → 材料面板进度恒 0。
    # 以实际方块状态为准聚合：按 expected_block 分组统计 placed=True 的行数
    # （16384 行 × 一次 GROUP BY，索引友好；去 [ 后缀兼容组件数据）。
    # 2026-12-23 v0.4.0 P-2/P-3：该全表 GROUP BY 实测 ~5.8s → 30s TTL 缓存
    # （_placed_by_mat_get），命中 0 次 DB；聚合 SQL 本身不变。
    _placed_by_mat: dict[str, int] = _placed_by_mat_get(db, task_id)

    # 方案B：printer 承接 —— REST 用 sweeper/multi-strip 实时 done 按 bot_id 回填
    _plive: dict = {}
    _pb_by_id: dict[str, dict] = {}
    _pb0: dict = {}
    try:
        _coord2 = resolve_coordinator(task_id)
        if (_coord2 is not None and getattr(_coord2, "build_mode", None) == "printer"
                and hasattr(_coord2, "live_progress")):
            _plive = _coord2.live_progress() or {}
            for _pb in (_plive.get("bots") or []):
                if isinstance(_pb, dict) and _pb.get("bot_id"):
                    _pb_by_id[str(_pb["bot_id"])] = _pb
            _pb0 = (_plive.get("bots") or [{}])[0] if (_plive.get("bots")) else {}
    except Exception:
        _plive = {}
        _pb_by_id = {}
        _pb0 = {}

    def _pbot(bid: str) -> dict:
        if bid in _pb_by_id:
            return _pb_by_id[bid]
        return _pb0 if (_plive and len(bots) == 1) else {}

    return {
        "task_id": task.task_id,
        "name": task.name,
        "description": task.description,
        "status": task.status,
        "error_message": task.error_message,
        "pause_reason": getattr(task, "pause_reason", None),
        "supply_config": _parse_supply_config(task.supply_config),
        "food_config": _parse_food_config(task.food_config),
        "sleep_point": {
            "x": task.sleep_x, "y": task.sleep_y, "z": task.sleep_z,
        } if (task.sleep_x is not None and task.sleep_y is not None and task.sleep_z is not None) else None,
        "rotation": task.rotation or 0,
        # 2026-08-19：建造模式（column=多Bot列式协作 / strip=旧分区独立）
        # 2026-10-28 B12：统一走 resolve_build_mode()（默认 column，不再 `or "strip"`）
        "build_mode": resolve_build_mode(task),
        "projection": {
            "file_path": task.projection_file_path,
            "name": task.projection_name,
            "author": task.projection_author,
            "size_x": task.projection_size_x,
            "size_y": task.projection_size_y,
            "size_z": task.projection_size_z,
            "total_blocks": task.projection_total_blocks,
        },
        "origin": {"x": task.origin_x, "y": task.origin_y, "z": task.origin_z},
        "progress": {
            "total_blocks": int(_plive["total_blocks"] if _plive.get("total_blocks") is not None else (task.total_blocks or 0)),
            "placed_blocks": int(_plive["placed_blocks"] if _plive.get("placed_blocks") is not None else (task.placed_blocks or 0)),
            "verified_blocks": task.verified_blocks,
        },
        "materials": [
            {
                "item_id": m.item_id,
                "display_name": m.display_name,
                "required": m.required_count,
                # 2026-08-16 审查修复：placed 以 block_states 聚合为准（原 placed_count 恒 0）
                "placed": _placed_by_mat.get((m.item_id or "").split("[")[0], m.placed_count or 0),
                "color_hex": m.color_hex,
            }
            for m in materials
        ],
        "bots": [
            {
                "bot_id": b.bot_id,
                "bot_name": b.bot_name,
                "state": (_pbot(b.bot_id).get("state") or (_live.get(b.bot_id) or {}).get("state") or b.state),
                # 2026-08-19：列式协作模式扩展（旧任务无该字段，前端回退 0/1）
                "column": (_live.get(b.bot_id) or {}).get("column", b.column_index or 0),
                # 2026-10-28：排号取协调器实时值（列式排级推进后 DB 快照过期）
                "squad_index": (_pbot(b.bot_id).get("squad_index") if _pbot(b.bot_id) else (_live.get(b.bot_id) or {}).get("squad_index", 1)),
                # 2026-08-16 审查修复：region 为投影相对坐标，前端画布按世界坐标渲染
                # （blocks 已是世界坐标）——统一转世界坐标（origin + 相对），防区域框错位。
                "region": _region_world(b, task),
                # 权威字段（与 WS `build_bot_status` 一致）；printer 承接用 sweeper 实时值
                "blocks_placed": _pbot(b.bot_id).get("blocks_placed", b.blocks_placed),
                "blocks_total": _pbot(b.bot_id).get("blocks_total", b.blocks_total),
                "current_row": b.current_row,
                "place_rate": _pbot(b.bot_id).get("place_rate", b.place_rate),
                "placed": _pbot(b.bot_id).get("placed", b.blocks_placed or 0),
                "total": _pbot(b.bot_id).get("total", b.blocks_total or 0),
                "rate": _pbot(b.bot_id).get("rate", b.place_rate or 0.0),
            }
            for b in bots
        ],
        "created_at": task.created_at.isoformat() if task.created_at else "",
        "started_at": task.started_at.isoformat() if task.started_at else None,
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
    }


@router.patch("/tasks/{task_id}")
def update_task(task_id: str, data: TaskUpdateRequest,
                db: Session = Depends(get_db), user=Depends(require_admin)):
    """非运行状态更新任务名称、原点坐标（同步平移 block_states）或建造模式。"""
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status in ("running", "completed"):
        raise HTTPException(status_code=400, detail="任务运行中或已完成，不允许修改原点/基础信息")
    existing_coord = resolve_coordinator(task_id)
    if existing_coord is not None:
        rt = getattr(existing_coord, "_run_task", None)
        if rt is not None and hasattr(rt, "done") and not rt.done():
            raise HTTPException(status_code=400, detail="任务运行中，不允许修改原点/基础信息")
        unregister_coordinator(task_id)

    if data.name is not None and data.name.strip():
        task.name = data.name.strip()
    if data.build_mode is not None and data.build_mode.strip():
        bm = data.build_mode.strip().lower()
        if bm not in ("printer", "column", "strip"):
            raise HTTPException(status_code=400, detail=f"无效建造模式：{bm}")
        task.build_mode = bm

    old_ox, old_oy, old_oz = int(task.origin_x or 0), int(task.origin_y or 0), int(task.origin_z or 0)
    new_ox = old_ox if data.origin_x is None else int(data.origin_x)
    new_oy = old_oy if data.origin_y is None else int(data.origin_y)
    new_oz = old_oz if data.origin_z is None else int(data.origin_z)
    dx, dy, dz = new_ox - old_ox, new_oy - old_oy, new_oz - old_oz
    if dx or dy or dz:
        task.origin_x, task.origin_y, task.origin_z = new_ox, new_oy, new_oz
        db.query(MapArtBlockState).filter(MapArtBlockState.task_id == task_id).update(
            {
                MapArtBlockState.x: MapArtBlockState.x + dx,
                MapArtBlockState.y: MapArtBlockState.y + dy,
                MapArtBlockState.z: MapArtBlockState.z + dz,
                MapArtBlockState.placed: False,
                MapArtBlockState.verified: False,
            },
            synchronize_session=False,
        )
        task.placed_blocks = 0
        task.verified_blocks = 0
        try:
            from vmtools_next.core.dispatch_service import invalidate_db_placed_cache
            invalidate_db_placed_cache(task_id)
        except Exception:
            pass
        # 2026-12-23 v0.4.0 P-5：原点平移把 placed 全清 → 同步清 _placed_by_mat 缓存
        _placed_by_mat_cache_clear(task_id)
    db.commit()
    return {
        "task_id": task_id,
        "name": task.name,
        "build_mode": resolve_build_mode(task),
        "origin": {"x": task.origin_x, "y": task.origin_y, "z": task.origin_z},
        "shifted": bool(dx or dy or dz),
    }


@router.post("/tasks/{task_id}/control")
async def control_task(
    task_id: str,
    data: TaskControlRequest,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """Control a build task: start, pause, resume, stop."""
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    # 2026-10-28 P4/A3：column/strip 双模式统一取协调器（列式任务此前取不到 → 暂停/停止静默失效）
    coordinator = resolve_coordinator(task_id)

    # 2026-12-23 v0.4.0 P-1：同一 task 的后台启动还在准备中 → 防重入（再收到 start/resume 400）
    if data.action in ("start", "resume") and task_id in _STARTING_TASKS:
        raise HTTPException(status_code=400, detail=f"任务当前状态（{task.status}）无法启动")

    if data.action == "start":
        # 2026-08-14：支持从 failed /「未完成的 completed」/ cancelled 回退重启（断点续建）。
        # 允许状态：draft/pending（新建待启）+ failed（失败重试）
        #          + cancelled（手动停止后可重启）
        #          + completed 且 placed<total（被误判/中断的"完成"任务回退）
        startable = task.status in ("draft", "pending", "failed", "cancelled") or (
            task.status == "completed"
            and (task.placed_blocks or 0) < (task.total_blocks or 0)
        )
        if not startable:
            raise HTTPException(status_code=400, detail=f"任务当前状态（{task.status}）无法启动")
        # 2026-12-11：手动启动清除暂停原因（不再属于任何维护/用户暂停）
        task.pause_reason = None
        # 终态重试前：清理残留 coordinator（防旧 progress 推送与新任务并存）
        if coordinator is not None:
            try:
                await coordinator.stop()
            except Exception:
                pass
            unregister_coordinator(task_id)
        # 2026-12-11：启动前清理 DB 已放置缓存（任务切换，防陈旧快照干扰首帧）
        try:
            from vmtools_next.core.dispatch_service import invalidate_db_placed_cache

            invalidate_db_placed_cache(task_id)
        except Exception:
            pass
        # 清终态标记（保留 placed 进度——断点续建由 _verify_block 对世界状态兜底）
        if task.status in ("failed", "completed"):
            task.error_message = ""
            task.completed_at = None
        # 2026-08-12（实施计划阶段 2）：多任务并发由 TaskScheduler 统一调度——
        # 有 running 任务时不再 400 拒绝，而是置 pending 入队，当前任务完成后自动开始。
        running = db.query(MapArtTask).filter(
            MapArtTask.status == "running",
            MapArtTask.task_id != task_id,
        ).first()
        if running:
            task.status = "pending"
            db.commit()
            await _broadcast_task_queue()
            return {"task_id": task_id, "status": "pending",
                    "message": f"已有运行中的任务（{running.name}），已加入队列，完成后自动开始"}

        # 无 running：直接启动（先置 running 落库，防调度器/并发重复启动）
        task.status = "running"
        task.started_at = datetime.now(timezone.utc)
        db.commit()
        # 2026-12-23 v0.4.0 P-1：快路径 —— execute_map_art_start 的全表 count/build_targets
        # 会在主事件循环上阻塞秒级 → 改为后台独立 Session 执行，HTTP 立即返回。
        if not _spawn_map_art_start_background(task_id):
            raise HTTPException(status_code=400, detail="任务正在启动中，请稍候")
        await _broadcast_task_queue()
        return {"task_id": task_id, "status": "running", "message": "已提交启动，正在准备…"}

    elif data.action == "pause":
        if coordinator:
            await coordinator.pause()
        task.status = "paused"
        # 2026-12-11 契约二.1：用户手动暂停标 PAUSED_BY_USER（维护恢复时绝不自动重启）
        from vmtools_next.core.dispatch_contract import PauseReason as _PR
        task.pause_reason = _PR.PAUSED_BY_USER
        db.commit()
        await _broadcast_task_queue()

    elif data.action == "resume":
        coord_alive = False
        if coordinator:
            rt = getattr(coordinator, "_run_task", None)
            if rt is None or (hasattr(rt, "done") and not rt.done()):
                coord_alive = True
            else:
                try:
                    await coordinator.stop()
                except Exception:
                    pass
                unregister_coordinator(task_id)
                coordinator = None
        if coord_alive and coordinator:
            await coordinator.resume()
            task.status = "running"
            task.pause_reason = None
            db.commit()
            await _broadcast_task_queue()
        else:
            # 后端重启或守卫/死亡保护退出后无活动协调器 → 用断点续建重新拉起
            task.status = "running"
            task.pause_reason = None
            task.error_message = ""
            if not task.started_at:
                task.started_at = datetime.now(timezone.utc)
            db.commit()
            # 2026-12-23 v0.4.0 P-1：无协调器 resume 同走快路径（后台独立 Session 执行）
            if not _spawn_map_art_start_background(task_id):
                raise HTTPException(status_code=400, detail="任务正在启动中，请稍候")
            await _broadcast_task_queue()
            return {"task_id": task_id, "status": "running", "message": "已提交启动，正在准备…"}

    elif data.action == "stop":
        if coordinator:
            await coordinator.stop()
            unregister_coordinator(task_id)
        task.status = "cancelled"
        task.pause_reason = None
        task.completed_at = datetime.now(timezone.utc)
        db.commit()
        # 2026-12-11：停止后清理 DB 已放置缓存（下次轮询重新落全量入缓存）
        try:
            from vmtools_next.core.dispatch_service import invalidate_db_placed_cache

            invalidate_db_placed_cache(task_id)
        except Exception:
            pass
        await _broadcast_task_queue()
        # 停止后立即尝试启动下一个排队任务（调度器联动）
        from vmtools_next.core.task_scheduler import get_task_scheduler
        _sched = get_task_scheduler()
        if _sched:
            await _sched.schedule_once()

    else:
        raise HTTPException(status_code=400, detail=f"未知操作：{data.action}")

    db.commit()
    return {"task_id": task_id, "status": task.status, "message": f"任务已{_ACTION_LABELS.get(data.action, data.action)}"}


@router.post("/tasks/{task_id}/bots/{bot_id}/sleep")
async def force_bot_sleep(task_id: str, bot_id: str,
                          db: Session = Depends(get_db),
                          user=Depends(require_admin)):
    """手动触发任务内指定 bot 睡觉（2026-08-18 前端「睡觉按钮」）。

    bot 在任务运行中 → coordinator.force_sleep（复用夜晚排队机制：暂停建造 →
    传床边 → 睡 → 天亮 → 传回 → 恢复）；bot 不在任务 → 走 mcc_bots 通用睡觉。
    """
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    # 2026-10-28：双模式统一取协调器（列式任务此前取不到 → 睡觉按钮 409）
    coordinator = resolve_coordinator(task_id)
    if coordinator is None:
        raise HTTPException(status_code=409, detail="任务未在运行中（无 coordinator），请在 bot 管理页触发睡觉")
    try:
        result = await coordinator.force_sleep(bot_id)
        return {"task_id": task_id, "bot_id": bot_id, **result}
    except Exception as e:
        logger.warning("[%s] Force sleep %s error: %s", task_id, bot_id, e)
        raise HTTPException(status_code=500, detail=f"强制睡觉失败：{e}")


def _rebuild_assignments(task, db: Session) -> None:
    """未运行任务重新分配 bot 区域（2026-08-19 统一 add/remove 的 draft 分支）。

    - strip 模式：按 Z 轴重新分区（全 X 条带，region 字段更新）
    - column 模式：按顺序分配 column_index（**0-based**，启动时协调器统一用）
    仅更新非 released 的 assignment 记录。

    ⚠️ 2026-10-28 坐标铁律（重构方案 §三）：内存/DB/API 的相对坐标与列号一律
    **0-based**（世界 X = origin_x + column_index）。旧实现此处写 1-based
    （col=i+1、z 1..size_z）→ 与 `geometry.partition_rectangular` /
    `plan_squad`（均 0-based）不一致，前端区域框整体 +1 偏移。
    """
    try:
        survivors = db.query(MapArtBotAssignment).filter(
            MapArtBotAssignment.task_id == task.task_id,
            MapArtBotAssignment.state != "released",
        ).order_by(MapArtBotAssignment.id).all()
        if not survivors:
            return
        # 2026-10-28 B12：统一走 resolve_build_mode()（默认 column，不再 `or "strip"`）
        build_mode = resolve_build_mode(task)
        size_x = task.projection_size_x or 128
        size_z = task.projection_size_z or 128
        if build_mode == "printer":
            # M5：printer 承接=单 Bot 全量区域（不是 strip 分区），只保留 1 条 assignment 覆盖整张图。
            for s in survivors:
                s.column_index = None
                s.region_x_start = 0
                s.region_x_end = max(0, size_x - 1)
                s.region_z_start = 0
                s.region_z_end = max(0, size_z - 1)
                s.blocks_total = size_x * size_z
                s.blocks_placed = 0
                s.current_row = -1
        elif build_mode == "column":
            # 列式：按顺序分配列号（0-based，第 i 个 bot → 列 i），
            # region 字段置「整列」虚拟范围 [col, col] × [0, size_z-1]（0-based）。
            for i, s in enumerate(survivors):
                col = i
                s.column_index = col
                s.region_x_start = col
                s.region_x_end = col
                s.region_z_start = 0
                s.region_z_end = max(0, size_z - 1)
                s.blocks_total = size_z
                s.blocks_placed = 0
                s.current_row = -1
        else:
            regions = partition_rectangular(size_x, size_z, len(survivors))
            for i, s in enumerate(survivors):
                r = regions[i]
                s.region_x_start = r.x_start
                s.region_x_end = r.x_end
                s.region_z_start = r.z_start
                s.region_z_end = r.z_end
                s.blocks_total = r.block_count
                s.blocks_placed = 0
                s.current_row = -1
    except Exception as _e:
        logger.warning("[%s] Rebuild assignments failed: %s", task.task_id, _e)


@router.post("/tasks/{task_id}/bots")
async def manage_task_bot(
    task_id: str,
    data: BotManageRequest,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """P2-27：动态 bot 分配——add/remove bot。

    - add：仅运行中任务（把 remove_bot 释放的未完成区域分配给新 bot）
    - remove：
      · draft/pending（无 coordinator）：直接删除该 bot 的 assignment 记录，
        并按剩余 bot 数**重新分区**（剩余区域自动重新划分，不产生空洞）——2026-08-14 二期
      · running：停止 bot 并释放其未完成区域，等待后续 add 接管
    - 至少保留 1 个 bot；completed/cancelled/failed 不允许操作
    """
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    # 2026-08-19：仅 completed 终态禁止操作 bot（failed/cancelled 可重新开始续建，
    # 用户需能调整 bot 后再重启；未运行任务直接改 assignment，运行中走 coordinator）
    if task.status == "completed":
        raise HTTPException(status_code=400, detail="任务已完成，不允许操作 Bot")

    coordinator = resolve_coordinator(task_id)
    # 方案B：运行中的 printer 协调器不支持动态热增删；非运行状态允许自由调整 Bot 列表（切换单 bot 或配置多 bot strip_sweep）
    if resolve_build_mode(task) == "printer" and coordinator is not None:
        raise HTTPException(status_code=400, detail="运行中的 printer 任务不支持增删 Bot，请先停止后再调整")
    from vmtools_next.core.bot_engine import is_full_feature_engine, resolve_bot_engine
    from vmtools_next.main import get_pool_for_engine

    if data.action == "add":
        engine = resolve_bot_engine(data.bot_id, db)
        if not is_full_feature_engine(engine):
            raise HTTPException(status_code=400,
                                detail=f"地图画建造仅支持 Mineflayer / Rust Bot：{data.bot_id} 的引擎为 {engine}")
        # 手动标记「工作中」的 bot 不派活（2026-08-13 任务管理）
        from vmtools_next.core.bot_work import ensure_available_for_work
        err = ensure_available_for_work(db, data.bot_id, "地图画")
        if err:
            raise HTTPException(status_code=400, detail=err)

        if coordinator:
            # ── 运行中增 Bot（2026-10-28 P4 修复：移除 400 拦截，直接调协调器）──
            # 历史：2026-10-20 曾用 `hasattr(coordinator, "add_bot")` 探测 + 400 拒绝，
            #   因为列式协调器（MultiBotCoordinator，新任务默认 build_mode="column"）
            #   当时确实没有 add_bot/remove_bot → 运行中增删 Bot 必然 500，只能硬拦。
            # 现在：引擎侧（重构方案 §四）为列式协调器实现同名方法，语义为
            #   「未建的列重新编排、已建的列不动」，签名与旧 strip 协调器一致：
            #     add_bot(bot_id, bot_name, agent) -> bool
            #     remove_bot(bot_id) -> bool
            #   因此 API 不再做模式判断（那是引擎的职责），直接调用即可。
            pool = get_pool_for_engine("mineflayer")
            client = pool.get_client(data.bot_id) if pool else None
            if not client:
                raise HTTPException(status_code=400, detail=f"Bot {data.bot_id} 未连接")

            result = await coordinator.add_bot(data.bot_id, data.bot_id, client)
            # 兼容两种返回契约（引擎重构后两者并存）：
            #   · 列式（新契约）：bool —— True=已加入编队（下一排参与）/ False=无列可分配
            #   · strip（旧契约）：Region|None —— None=无待接管区域
            if isinstance(result, bool):
                ok, region = result, None
            else:
                ok, region = result is not None, result
            if not ok:
                raise HTTPException(
                    status_code=400,
                    detail="无法加入该运行任务：无待接管区域（均已分配/完成），"
                           "或该 Bot 已在任务中",
                )

            # DB：新增/复用 assignment 记录（同 bot 可能有 released 历史行 → 复用，防重复行）
            ba = db.query(MapArtBotAssignment).filter(
                MapArtBotAssignment.task_id == task_id,
                MapArtBotAssignment.bot_id == data.bot_id,
            ).order_by(MapArtBotAssignment.id.desc()).first()
            if ba is None:
                ba = MapArtBotAssignment(
                    task_id=task_id,
                    bot_id=data.bot_id,
                    bot_name=data.bot_id,
                )
                db.add(ba)
            ba.state = "running"
            # 区域写回 DB：列式 add_bot 只回 bool（不回区域）→ 从协调器该 bot 的 loop
            # 反查实际分配到的区域（Region / ColumnRegion 都有 bounds()）。
            region_payload = None
            bounds = _loop_bounds(region) or _loop_bounds(
                (getattr(coordinator, "loops", None) or {}).get(data.bot_id))
            if bounds is not None:
                x0, x1, z0, z1 = bounds
                ba.region_x_start, ba.region_x_end = x0, x1
                ba.region_z_start, ba.region_z_end = z0, z1
                # 列式：1 列 × 行数（与 _rebuild_assignments 的口径一致）
                ba.blocks_total = max(0, (x1 - x0 + 1) * (z1 - z0 + 1))
                ba.blocks_placed = 0
                ba.current_row = -1
                region_payload = {
                    "x_start": x0, "x_end": x1, "z_start": z0, "z_end": z1,
                }
            db.commit()
            return {
                "task_id": task_id, "bot_id": data.bot_id, "action": "add",
                "region": region_payload,
                "message": "Bot 已加入运行中任务（列式模式：未建列重新编排，已建列不动）",
            }

        # ── 未运行（draft/pending）：直接写入 assignment（2026-08-19 放开限制）──
        # 任务未启动时随时可添加 bot；启动时协调器统一分配列/区域。
        existing = db.query(MapArtBotAssignment).filter(
            MapArtBotAssignment.task_id == task_id,
            MapArtBotAssignment.bot_id == data.bot_id,
            MapArtBotAssignment.state != "released",
        ).first()
        if existing:
            raise HTTPException(status_code=400, detail=f"Bot {data.bot_id} 已在此任务中")
        ba = MapArtBotAssignment(
            task_id=task_id,
            bot_id=data.bot_id,
            bot_name=data.bot_id,
            state="idle",
            blocks_total=0,
        )
        db.add(ba)
        db.flush()
        # 重新分配（strip=分区 / column=列号），保持分配连续不产生空洞
        _rebuild_assignments(task, db)
        db.commit()
        return {"task_id": task_id, "bot_id": data.bot_id,
                "action": "add", "region": None,
                "message": "Bot 已加入任务（启动时统一分配列/区域）"}

    if data.action == "remove":
        # 至少保留 1 个 bot
        remaining = db.query(MapArtBotAssignment).filter(
            MapArtBotAssignment.task_id == task_id,
            MapArtBotAssignment.state != "released",
        ).count()
        if remaining <= 1:
            raise HTTPException(status_code=400, detail="至少保留 1 个 Bot")

        if coordinator:
            # ── 运行中减 Bot（2026-10-28 P4 修复：移除 400 拦截，直接调协调器）──
            # 与上面 add 分支同因：列式协调器已由引擎侧实现同名 remove_bot，
            # 语义为「停该 bot + 其未建列交回编队（已建列不动）」，返回 bool。
            ok = await coordinator.remove_bot(data.bot_id)
            if not ok:
                raise HTTPException(status_code=400,
                                    detail=f"Bot {data.bot_id} 不在该运行任务中")
            ba = db.query(MapArtBotAssignment).filter(
                MapArtBotAssignment.task_id == task_id,
                MapArtBotAssignment.bot_id == data.bot_id,
            ).order_by(MapArtBotAssignment.id.desc()).first()
            if ba:
                ba.state = "released"
            db.commit()
            return {"task_id": task_id, "bot_id": data.bot_id, "action": "remove",
                    "message": "Bot 已移出运行中任务（未建列交回编队，已建列保留）"}

        # draft/pending：直接删除 assignment + 按剩余 bot 重新分配（2026-08-14 二期；
        # 2026-08-19 统一走 _rebuild_assignments 支持 column 列号重排）
        ba = db.query(MapArtBotAssignment).filter(
            MapArtBotAssignment.task_id == task_id,
            MapArtBotAssignment.bot_id == data.bot_id,
        ).first()
        if not ba:
            raise HTTPException(status_code=404, detail=f"Bot {data.bot_id} 不在任务中")
        db.delete(ba)
        db.flush()
        _rebuild_assignments(task, db)
        survivors = db.query(MapArtBotAssignment).filter(
            MapArtBotAssignment.task_id == task_id,
            MapArtBotAssignment.state != "released",
        ).count()
        db.commit()
        return {"task_id": task_id, "bot_id": data.bot_id, "action": "remove",
                "repartitioned": survivors}

    raise HTTPException(status_code=400, detail=f"未知操作：{data.action}")


@router.get("/tasks/{task_id}/supply-config")
def get_supply_config(task_id: str, db: Session = Depends(get_db), user=Depends(require_admin)):
    """读取任务级补货传送指令（三指令 + 逐色 home/指令；契约三.3 扩展）。"""
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    cfg = _parse_supply_config(task.supply_config)
    # colors[]：按任务实际材料生成可选颜色清单（前端映射表单渲染用）
    try:
        from vmtools_next.core.item_names_zh import get_item_zh

        item_commands = cfg.get("item_commands") or {}
        item_homes = cfg.get("item_homes") or {}
        colors = []
        seen = set()
        for m in db.query(MapArtMaterial).filter(MapArtMaterial.task_id == task_id).all():
            item_id = (m.item_id or "").split("[")[0]
            short = item_id.split(":")[-1] if item_id else ""
            # color key：短名去常见后缀（white_wool→white）；item_commands 也兼容短名/全名
            # 推导逻辑统一走 core.map_art.color_keys.color_key_from_item_id
            color = color_key_from_item_id(item_id)
            if color in seen:
                continue
            seen.add(color)
            colors.append({
                "color": color,
                "display_name": get_item_zh(item_id) or m.display_name or short,
                "material_item": item_id,
                "command": item_commands.get(color) or item_commands.get(short)
                            or item_commands.get(item_id) or "",
                "home": item_homes.get(item_id) or item_homes.get(color) or "",
            })
        cfg["colors"] = colors
    except Exception as _e:
        logger.debug("[%s] build supply colors failed: %s", task_id, _e)
        cfg.setdefault("colors", [])
    return cfg


@router.put("/tasks/{task_id}/supply-config")
def put_supply_config(task_id: str, data: SupplyConfigRequest, db: Session = Depends(get_db),
                      user=Depends(require_admin)):
    """保存任务级补货传送指令（go=前往补给点 / save=暂存位置 / return=返回工作位置）。"""
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    # 2026-08-14 审查修复：空值回退 config 默认（_default_supply_config），
    # 此前硬编码 "/ehomes mdssj" 等，与 config.py 可配置项不一致
    _default = _default_supply_config()
    existing = _parse_supply_config(task.supply_config)
    fset = getattr(data, "model_fields_set", None)

    def _has(name: str) -> bool:
        return True if fset is None else (name in fset)

    # 仅更新请求显式提供的扩展字段；部分保存面板（如仅编辑逐色指令或仅编辑全局推进模式）
    # 不会把另一面板配置字段静默清空。
    cfg = {
        "go": (data.go.strip() or _default["go"]) if _has("go") else (existing.get("go") or _default["go"]),
        "save": (data.save.strip() or _default["save"]) if _has("save") else (existing.get("save") or _default["save"]),
        "return": (data.return_.strip() or _default["return"]) if _has("return_") else (existing.get("return") or _default["return"]),
        "return_fixed": (data.return_fixed.strip() or _default["return_fixed"]) if _has("return_fixed") else (existing.get("return_fixed") or _default["return_fixed"]),
        "item_homes": (
            {str(k): str(v) for k, v in (data.item_homes or {}).items() if v}
            if _has("item_homes") else dict(existing.get("item_homes") or {})
        ),
        "use_item_homes": bool(data.use_item_homes) if _has("use_item_homes") else bool(existing.get("use_item_homes", False)),
        "warehouse_anchor": data.warehouse_anchor.strip() if _has("warehouse_anchor") else str(existing.get("warehouse_anchor") or ""),
        "item_commands": (
            {str(k): str(v).strip() for k, v in (data.item_commands or {}).items() if v is not None and str(v).strip()}
            if _has("item_commands") else dict(existing.get("item_commands") or {})
        ),
        "use_item_commands": bool(data.use_item_commands) if _has("use_item_commands") else bool(existing.get("use_item_commands", False)),
        "path_mode": (data.path_mode or "").strip().lower() if _has("path_mode") else str(existing.get("path_mode") or ""),
        "strip_reset_mode": (data.strip_reset_mode or "").strip().lower() if _has("strip_reset_mode") else str(existing.get("strip_reset_mode") or ""),
    }
    task.supply_config = json.dumps(cfg, ensure_ascii=False)
    db.commit()
    return {"status": "ok", "supply_config": cfg}


class SupplyValidateRequest(BaseModel):
    item_commands: dict[str, str] = {}


def _validate_item_command(cmd: str) -> Optional[str]:
    """校验单条补货传送指令格式，返回错误原因（None=合法）。"""
    if cmd is None:
        return "指令为空"
    s = str(cmd).strip()
    if not s:
        return "指令为空"
    if "\n" in str(cmd) or "\r" in str(cmd):
        return "指令不能包含换行"
    if not s.startswith("/"):
        return "指令必须以 / 开头"
    if len(s) > 256:
        return "指令过长（上限 256 字符）"
    return None


@router.post("/tasks/{task_id}/supply-config/validate")
def validate_supply_config(task_id: str, data: SupplyValidateRequest,
                           db: Session = Depends(get_db), user=Depends(require_admin)):
    """校验逐色补货指令格式（仅格式校验，不实际执行）。契约三.3。"""
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    errors: list[dict] = []
    normalized: dict[str, str] = {}
    for color, cmd in (data.item_commands or {}).items():
        reason = _validate_item_command(cmd)
        if reason:
            errors.append({"color": str(color), "reason": reason})
        else:
            normalized[str(color)] = str(cmd).strip()
    return {"ok": len(errors) == 0, "errors": errors, "normalized": normalized}


@router.get("/tasks/{task_id}/supply-boxes")
def get_supply_boxes(task_id: str, db: Session = Depends(get_db), user=Depends(require_admin)):
    """读取任务全部材料的补货潜影盒坐标（按材料分组；含中文名）。"""
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    rows = db.query(MapArtSupplyBox).filter(MapArtSupplyBox.task_id == task_id).order_by(
        MapArtSupplyBox.sort_order).all()
    materials = db.query(MapArtMaterial).filter(MapArtMaterial.task_id == task_id).all()
    from vmtools_next.core.item_names_zh import get_item_zh
    items = []
    for m in materials:
        boxes = [{"x": r.x, "y": r.y, "z": r.z} for r in rows if r.item_id == m.item_id]
        items.append({
            "item_id": m.item_id,
            # 中文名优先（权威映射），兼容旧任务英文 display_name
            "display_name": get_item_zh(m.item_id) or m.display_name or "",
            "boxes": boxes,
        })
    return {"items": items}


@router.put("/tasks/{task_id}/supply-boxes")
def put_supply_boxes(task_id: str, data: SupplyBoxesRequest, db: Session = Depends(get_db),
                     user=Depends(require_admin)):
    """批量保存任务补货潜影盒坐标（整体替换：先删旧再插新；1 材料可配多坐标）。"""
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    # 整体替换
    db.query(MapArtSupplyBox).filter(MapArtSupplyBox.task_id == task_id).delete()
    saved = 0
    for item in data.items:
        clean_item = item.item_id.split("[")[0]
        kept = [b for b in item.boxes if not (b.x == 0 and b.y == 0 and b.z == 0)]
        for i, box in enumerate(kept):
            db.add(MapArtSupplyBox(
                task_id=task_id,
                item_id=clean_item,
                x=box.x, y=box.y, z=box.z,
                sort_order=i,
            ))
            saved += 1
    db.commit()
    return {"status": "ok", "saved": saved}


@router.get("/supply-templates")
def list_supply_templates(db: Session = Depends(get_db), user=Depends(require_admin)):
    """补货潜影盒模板列表（2026-08-14 二期：可复用配置）。"""
    rows = db.query(MapArtSupplyTemplate).order_by(MapArtSupplyTemplate.id.desc()).all()
    result = []
    for t in rows:
        try:
            items = json.loads(t.items_json or "[]")
        except Exception:
            items = []
        result.append({
            "id": t.id,
            "name": t.name,
            "material_count": len(items),
            "items": items,
            "created_at": t.created_at.isoformat() if t.created_at else "",
        })
    return {"templates": result}


@router.post("/supply-templates")
def create_supply_template(data: SupplyTemplateCreate, db: Session = Depends(get_db),
                           user=Depends(require_admin)):
    """创建补货潜影盒模板（name + items）。"""
    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="模板名称不能为空")
    # 清洗 items（去空坐标、去前缀）
    items = []
    for it in data.items:
        boxes = [{"x": b.x, "y": b.y, "z": b.z} for b in it.boxes
                 if not (b.x == 0 and b.y == 0 and b.z == 0)]
        if boxes:
            items.append({"item_id": it.item_id.split("[")[0], "boxes": boxes})
    t = MapArtSupplyTemplate(name=name, items_json=json.dumps(items, ensure_ascii=False))
    db.add(t)
    db.commit()
    return {"status": "ok", "id": t.id}


@router.put("/supply-templates/{tpl_id}")
def update_supply_template(tpl_id: int, data: SupplyTemplateCreate, db: Session = Depends(get_db),
                           user=Depends(require_admin)):
    """更新补货潜影盒模板（改名/改坐标）。"""
    t = db.query(MapArtSupplyTemplate).filter(MapArtSupplyTemplate.id == tpl_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="模板不存在")
    if data.name.strip():
        t.name = data.name.strip()
    items = []
    for it in data.items:
        boxes = [{"x": b.x, "y": b.y, "z": b.z} for b in it.boxes
                 if not (b.x == 0 and b.y == 0 and b.z == 0)]
        if boxes:
            items.append({"item_id": it.item_id.split("[")[0], "boxes": boxes})
    t.items_json = json.dumps(items, ensure_ascii=False)
    db.commit()
    return {"status": "ok", "id": t.id}


@router.delete("/supply-templates/{tpl_id}")
def delete_supply_template(tpl_id: int, db: Session = Depends(get_db), user=Depends(require_admin)):
    """删除补货潜影盒模板。"""
    t = db.query(MapArtSupplyTemplate).filter(MapArtSupplyTemplate.id == tpl_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="模板不存在")
    db.delete(t)
    db.commit()
    return {"deleted": tpl_id}


@router.post("/supply-templates/{tpl_id}/apply")
def apply_supply_template(tpl_id: int, data: SupplyTemplateApply, db: Session = Depends(get_db),
                          user=Depends(require_admin)):
    """把模板应用到任务（2026-08-14 二期：按任务实际材料交集过滤，整体覆盖任务配置）。"""
    t = db.query(MapArtSupplyTemplate).filter(MapArtSupplyTemplate.id == tpl_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="模板不存在")
    task = db.query(MapArtTask).filter(MapArtTask.task_id == data.task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    # 任务实际材料集合（交集过滤）
    task_materials = {m.item_id.split("[")[0] for m in db.query(MapArtMaterial).filter(
        MapArtMaterial.task_id == task.task_id).all()}
    try:
        tpl_items = json.loads(t.items_json or "[]")
    except Exception:
        tpl_items = []

    # 整体替换任务潜影盒配置
    db.query(MapArtSupplyBox).filter(MapArtSupplyBox.task_id == task.task_id).delete()
    saved = 0
    for it in tpl_items:
        item_id = (it.get("item_id") or "").split("[")[0]
        if not item_id or item_id not in task_materials:
            continue  # 只导入任务存在的材料
        for i, box in enumerate(it.get("boxes") or []):
            db.add(MapArtSupplyBox(
                task_id=task.task_id,
                item_id=item_id,
                x=int(box["x"]), y=int(box["y"]), z=int(box["z"]),
                sort_order=i,
            ))
            saved += 1
    db.commit()
    return {"status": "ok", "applied_materials": saved > 0, "saved": saved}


@router.get("/supply-warehouse")
def get_supply_warehouse(db: Session = Depends(get_db), user=Depends(require_admin)):
    """读取全局补货仓库（2026-08-14 三期）：全部材料 → 潜影盒坐标映射。"""
    rows = db.query(MapArtSupplyWarehouse).order_by(MapArtSupplyWarehouse.item_id).all()
    items = []
    for r in rows:
        try:
            boxes = json.loads(r.boxes_json or "[]")
        except Exception:
            boxes = []
        items.append({"item_id": r.item_id, "boxes": boxes})
    return {"items": items}


@router.put("/supply-warehouse")
def put_supply_warehouse(data: SupplyBoxesRequest, db: Session = Depends(get_db),
                         user=Depends(require_admin)):
    """整体保存全局补货仓库（2026-08-14 三期）：`[{item_id, boxes:[{x,y,z}]}]`。

    整体替换：先删旧再插新。任务补货时会自动合并全局仓库（任务级优先）。
    """
    # 清洗：去空坐标、去前缀、去空材料
    cleaned = []
    for it in data.items:
        item_id = it.item_id.split("[")[0]
        boxes = [{"x": b.x, "y": b.y, "z": b.z} for b in it.boxes
                 if not (b.x == 0 and b.y == 0 and b.z == 0)]
        if item_id and boxes:
            cleaned.append((item_id, boxes))
    # 整体替换
    db.query(MapArtSupplyWarehouse).delete()
    for item_id, boxes in cleaned:
        db.add(MapArtSupplyWarehouse(item_id=item_id, boxes_json=json.dumps(boxes, ensure_ascii=False)))
    db.commit()
    return {"status": "ok", "materials": len(cleaned)}


# ── 全局「颜色→自定义传送指令」（2026-12-19）──────────────────────────────
# 存 map_art_global_config(id=1).config_json 的顶层 item_commands 字段
# （与全局食物配置同行；读写都必须保留其它顶层字段，避免相互覆盖）。


def _load_global_item_commands(db: Session) -> dict[str, str]:
    """读取全局「颜色→自定义传送指令」映射（map_art_global_config.item_commands）。"""
    row = db.query(MapArtGlobalConfig).filter(MapArtGlobalConfig.id == 1).first()
    if not row or not row.config_json:
        return {}
    try:
        data = json.loads(row.config_json)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    ic = data.get("item_commands")
    if not isinstance(ic, dict):
        return {}
    return {
        str(k): str(v).strip()
        for k, v in ic.items()
        if v is not None and str(v).strip()
    }


def _save_global_item_commands(db: Session, item_commands: dict[str, str]) -> None:
    """写入全局「颜色→自定义传送指令」：只改 item_commands，保留同行其它顶层字段。"""
    row = db.query(MapArtGlobalConfig).filter(MapArtGlobalConfig.id == 1).first()
    if row is None:
        row = MapArtGlobalConfig(id=1, config_json="{}")
        db.add(row)
    try:
        data = json.loads(row.config_json or "{}")
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    data["item_commands"] = dict(item_commands or {})
    row.config_json = json.dumps(data, ensure_ascii=False)
    db.commit()


@router.get("/supply-commands")
def get_supply_commands(db: Session = Depends(get_db), user=Depends(require_admin)):
    """读取全局「颜色→自定义传送指令」映射。"""
    return {"item_commands": _load_global_item_commands(db)}


@router.put("/supply-commands")
def put_supply_commands(data: SupplyCommandsRequest, db: Session = Depends(get_db),
                        user=Depends(require_admin)):
    """保存全局「颜色→自定义传送指令」映射（逐条 _validate_item_command 校验，非法 400）。

    颜色 key 先 strip 归一再落库；strip 后为空 → 400（避免脏 key 落库误亮开关）。
    """
    normalized: dict[str, str] = {}
    for color, cmd in (data.item_commands or {}).items():
        key = str(color).strip()
        if not key:
            raise HTTPException(status_code=400, detail="颜色键不能为空")
        reason = _validate_item_command(cmd)
        if reason:
            raise HTTPException(status_code=400, detail=f"指令格式非法（{key}）：{reason}")
        normalized[key] = str(cmd).strip()
    _save_global_item_commands(db, normalized)
    return {"status": "ok", "item_commands": normalized}


# ── 食物补货配置（2026-08-14 模块A；2026-08-18 全局同步）──────────────────

def _load_global_food_config(db: Session) -> dict:
    """读取【全局】食物配置（map_art_global_config 单行 id=1，含食物潜影盒坐标）。

    2026-08-18 用户需求：一个任务里改了，其他任务同步生效——食物配置
    （含食物潜影盒坐标 food_boxes）改为全局一份。首次无记录 → 默认值；
    兼容旧任务级 food_config / MapArtFoodBox 作为迁移源。
    """
    _default = _default_food_config()
    result = {
        **_default,
        "food_boxes": [],
    }
    row = db.query(MapArtGlobalConfig).filter(MapArtGlobalConfig.id == 1).first()
    if row and row.config_json:
        try:
            data = json.loads(row.config_json)
            if isinstance(data, dict):
                _af = bool(data["auto_food_enabled"] if "auto_food_enabled" in data else _default["auto_food_enabled"])
                _eat = bool(data["auto_eat_enabled"] if "auto_eat_enabled" in data else _af)
                _restock = bool(data["auto_food_restock_enabled"] if "auto_food_restock_enabled" in data else _af)
                result = {
                    "item_id": str(data.get("item_id") or _default["item_id"]),
                    "go_command": str(data.get("go_command") or _default["go_command"]),
                    "wait_after_go_ms": int(data.get("wait_after_go_ms") or _default["wait_after_go_ms"]),
                    "auto_food_enabled": bool(_eat or _restock),
                    "auto_eat_enabled": _eat,
                    "auto_food_restock_enabled": _restock,
                    "eat_threshold_food": int(data.get("eat_threshold_food") or _default["eat_threshold_food"]),
                    "eat_threshold_health": int(data.get("eat_threshold_health") or _default["eat_threshold_health"]),
                    "food_boxes": [
                        {"x": int(b["x"]), "y": int(b["y"]), "z": int(b["z"])}
                        for b in (data.get("food_boxes") or []) if isinstance(b, dict) and "x" in b
                    ],
                }
                return result
        except Exception:
            pass
    # 2026-08-18：全局有记录但 food_boxes 为空时，从旧任务表 MapArtFoodBox 补齐
    # （防止旧任务已配坐标、全局因历史写入空列表而丢失）
    if row and row.config_json and not result.get("food_boxes"):
        try:
            legacy = db.query(MapArtFoodBox).order_by(MapArtFoodBox.sort_order).all()
            if legacy:
                result["food_boxes"] = [{"x": r.x, "y": r.y, "z": r.z} for r in legacy]
        except Exception:
            pass
    # 兼容迁移：旧任务级 food_config 有自定义 → 提升为全局（一次性）
    try:
        custom = db.query(MapArtTask.food_config).filter(
            MapArtTask.food_config.isnot(None),
            MapArtTask.food_config != "",
        ).first()
        if custom and custom[0]:
            cfg = _parse_food_config(custom[0])
            if cfg != _default:
                result.update(cfg)
    except Exception:
        pass
    # 兼容迁移：旧任务级 MapArtFoodBox 有坐标 → 提升为全局（一次性）
    try:
        legacy_boxes = db.query(MapArtFoodBox).filter(
            MapArtFoodBox.item_id == "minecraft:cooked_porkchop",
        ).order_by(MapArtFoodBox.sort_order).first()
        if legacy_boxes is not None:
            old_rows = db.query(MapArtFoodBox).order_by(MapArtFoodBox.sort_order).all()
            if old_rows:
                result["food_boxes"] = [{"x": r.x, "y": r.y, "z": r.z} for r in old_rows]
                _save_global_food_config(db, result)
    except Exception:
        pass
    return result


def _save_global_food_config(db: Session, cfg: dict) -> None:
    """写入【全局】食物配置（单行 id=1）。

    ⚠️ 同一行 config_json 还存其它顶层字段（如 item_commands）——必须 read-modify-write
    合并，不能整份覆盖，否则保存食物配置会把全局「颜色→自定义传送指令」清空。
    """
    row = db.query(MapArtGlobalConfig).filter(MapArtGlobalConfig.id == 1).first()
    if row is None:
        row = MapArtGlobalConfig(id=1, config_json="{}")
        db.add(row)
    try:
        data = json.loads(row.config_json or "{}")
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    data.update(cfg or {})
    row.config_json = json.dumps(data, ensure_ascii=False)
    db.commit()


@router.get("/tasks/{task_id}/food-config")
def get_food_config(task_id: str, db: Session = Depends(get_db), user=Depends(require_admin)):
    """读取食物配置（2026-08-18 起为【全局共享】：所有任务同一份，一个任务改处处生效）。"""
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    return _load_global_food_config(db)


@router.put("/tasks/{task_id}/food-config")
def put_food_config(task_id: str, data: FoodConfigRequest, db: Session = Depends(get_db),
                    user=Depends(require_admin)):
    """保存食物配置（2026-08-18 起为【全局共享】：写全局，所有任务同步）。"""
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    _default = _default_food_config()
    _cur = _load_global_food_config(db)  # 保留现有 food_boxes
    # 双开关解析（兼容只传旧字段 auto_food_enabled 的旧客户端）
    # ⚠️ 不能写 `data.x or _cur[...]`——False 会被 or 吃成 True。
    _cur_af = bool(_cur.get("auto_food_enabled", _default["auto_food_enabled"]))
    if data.auto_eat_enabled is not None:
        _auto_eat = bool(data.auto_eat_enabled)
    elif data.auto_food_enabled is not None:
        _auto_eat = bool(data.auto_food_enabled)
    else:
        _auto_eat = bool(_cur.get("auto_eat_enabled", _cur_af))
    if data.auto_food_restock_enabled is not None:
        _auto_restock = bool(data.auto_food_restock_enabled)
    elif data.auto_food_enabled is not None:
        _auto_restock = bool(data.auto_food_enabled)
    else:
        _auto_restock = bool(_cur.get("auto_food_restock_enabled", _cur_af))
    cfg = {
        "item_id": (data.item_id or "").strip() or _default["item_id"],
        "go_command": (data.go_command or "").strip() or _default["go_command"],
        "wait_after_go_ms": data.wait_after_go_ms or _default["wait_after_go_ms"],
        "auto_food_enabled": bool(_auto_eat or _auto_restock),
        "auto_eat_enabled": _auto_eat,
        "auto_food_restock_enabled": _auto_restock,
        "eat_threshold_food": data.eat_threshold_food or _default["eat_threshold_food"],
        "eat_threshold_health": data.eat_threshold_health or _default["eat_threshold_health"],
        "food_boxes": _cur.get("food_boxes") or [],
    }
    _save_global_food_config(db, cfg)
    return {"status": "ok", "food_config": cfg, "global": True}


@router.get("/tasks/{task_id}/food-boxes")
def get_food_boxes(task_id: str, db: Session = Depends(get_db), user=Depends(require_admin)):
    """读取食物潜影盒坐标（2026-08-18 起为【全局共享】：所有任务同一份）。

    ⚠️ 修复：此前漏改仍读任务表（put 写全局、get 读任务表 → 保存后读不到
    「无法保存」、A 任务配置 B 任务不显示「没同步」）。
    """
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    cfg = _load_global_food_config(db)
    return {
        "item_id": cfg.get("item_id", "minecraft:cooked_porkchop"),
        "boxes": cfg.get("food_boxes") or [],
    }


@router.put("/tasks/{task_id}/food-boxes")
def put_food_boxes(task_id: str, data: SupplyBoxesRequest, db: Session = Depends(get_db),
                   user=Depends(require_admin)):
    """批量保存食物潜影盒坐标（2026-08-18 起为【全局共享】：写全局，所有任务同步）。"""
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    cfg = _load_global_food_config(db)  # 保留现有食物配置
    boxes: list[dict] = []
    for item in data.items:
        for b in item.boxes:
            boxes.append({"x": int(b.x), "y": int(b.y), "z": int(b.z)})
    cfg["food_boxes"] = boxes
    _save_global_food_config(db, cfg)
    return {"status": "ok", "boxes": boxes, "global": True}


def _sleep_distance_extra(task) -> dict:
    """睡觉点↔建造区距离校验（2026-12-28 R12-5）：只提示不硬拦截。"""
    try:
        from vmtools_next.core.map_art.sleep_distance import evaluate_sleep_point_distance
        from vmtools_next.core.map_art.settings import MapArtSettings

        st = MapArtSettings.load()
        sp = None
        if (task.sleep_x is not None and task.sleep_y is not None
                and task.sleep_z is not None):
            sp = (int(task.sleep_x), int(task.sleep_y), int(task.sleep_z))
        return evaluate_sleep_point_distance(
            sleep_point=sp,
            origin=(task.origin_x or 0, task.origin_y or 0, task.origin_z or 0),
            size=(task.projection_size_x or 0, task.projection_size_z or 0),
            max_distance=int(getattr(st, "sleep_max_distance", 128) or 0),
            sleep_go_command=str(getattr(st, "sleep_go_command", "") or ""),
        )
    except Exception:
        return {"configured": False, "distance": None, "too_far": False,
                "warning": "", "sleep_go_command_warning": ""}


@router.get("/tasks/{task_id}/sleep-point")
def get_sleep_point(task_id: str, db: Session = Depends(get_db), user=Depends(require_admin)):
    """读取任务睡觉点（2026-08-16）：床的方块坐标；未配置返回 None。

    2026-12-28 R12-5：附 ``distance`` / ``too_far`` / ``warning`` /
    ``sleep_go_command_warning``（睡觉点↔建造区距离校验，只提示不拦截）。
    """
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.sleep_x is None or task.sleep_y is None or task.sleep_z is None:
        return {"x": None, "y": None, "z": None, **_sleep_distance_extra(task)}
    return {"x": task.sleep_x, "y": task.sleep_y, "z": task.sleep_z, **_sleep_distance_extra(task)}


@router.put("/tasks/{task_id}/sleep-point")
def put_sleep_point(task_id: str, data: SleepPointRequest, db: Session = Depends(get_db),
                    user=Depends(require_admin)):
    """保存任务睡觉点（床的方块坐标，世界坐标）；全 0 → 清空（跳过自动睡觉）。

    2026-12-28 R12-5：保存后立刻返回距离告警（``warning``/``too_far``）——只是提示，
    不拒绝保存（阈值 ``map_art_sleep_max_distance`` 默认 128，0=关闭）。
    """
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if data.x == 0 and data.y == 0 and data.z == 0:
        task.sleep_x = task.sleep_y = task.sleep_z = None
    else:
        task.sleep_x, task.sleep_y, task.sleep_z = int(data.x), int(data.y), int(data.z)
    db.commit()
    return {"status": "ok",
            "sleep_point": {"x": task.sleep_x, "y": task.sleep_y, "z": task.sleep_z},
            **_sleep_distance_extra(task)}


@router.get("/tasks/{task_id}/logs")
def get_task_logs(task_id: str, db: Session = Depends(get_db), user=Depends(require_admin)):
    """读取任务活动日志（2026-08-14 终端 REST 轮询兜底）。

    前端 BuildLogPanel 除 socket 实时推送外，每 3s 轮询此接口增量拉取，
    避免 socket 事件丢失/缓存导致终端空白。
    """
    # 2026-10-28：单注册表取协调器（列式任务此前恒返回空日志）
    coord = resolve_coordinator(task_id)
    if not coord:
        return {"logs": []}
    return {"logs": _coord_logs(coord)}


@router.get("/tasks/{task_id}/bots/inventory")
async def get_task_bots_inventory(task_id: str, db: Session = Depends(get_db),
                                  user=Depends(require_admin)):
    """正在工作的 bot 的背包快照（2026-08-14：实时终端下方 bot 背包面板轮询）。"""
    # 2026-10-28：双模式统一取协调器（列式任务此前恒返回空背包）
    coord = resolve_coordinator(task_id)
    if not coord:
        return {"bots": []}
    _fn = getattr(coord, "get_bot_inventory", None)
    if _fn is None:
        # 方案B printer 承接：sweeper 不提供背包聚合 → 返回空（前端判空跳过）
        return {"bots": []}
    return {"bots": await _fn()}


def _coord_block_map(coord) -> dict:
    """协调器视角 (x,y,z)→期望方块（相对 block_matrix + origin 换算），缺失 'placed'。"""
    out: dict = {}
    try:
        matrix = getattr(coord, "block_matrix", None)
        origin = getattr(coord, "origin", None)
        if isinstance(matrix, dict) and origin is not None:
            ox, oy, oz = origin
            for (rx, rz), bid in matrix.items():
                out[(int(ox) + int(rx), int(oy), int(oz) + int(rz))] = bid or "placed"
    except Exception:
        pass
    if not out:
        try:
            tb = getattr(coord, "_target_block_by_key", None)
            if isinstance(tb, dict) and tb:
                return dict(tb)
            ts = getattr(coord, "targets", None)
            if isinstance(ts, list):
                for t in ts:
                    if isinstance(t, dict) and "x" in t and "y" in t and "z" in t:
                        out[(int(t["x"]), int(t["y"]), int(t["z"]))] = str(t.get("block") or "placed")
        except Exception:
            pass
    return out


def _norm_band(band) -> Optional[list]:
    """扫描带包围盒归一化为 [x0,z0,x1,z1]；无效返回 None。

    兼容：``Band`` dataclass（含 x0/z0/x1/z1 属性）、dict、4 元 tuple/list。
    """
    if band is None:
        return None
    try:
        if isinstance(band, dict):
            if all(k in band for k in ("x0", "z0", "x1", "z1")):
                return [int(band["x0"]), int(band["z0"]), int(band["x1"]), int(band["z1"])]
            return None
        if isinstance(band, (tuple, list)) and len(band) == 4:
            return [int(v) for v in band]
        # dataclass / 对象：读属性
        if all(hasattr(band, k) for k in ("x0", "z0", "x1", "z1")):
            return [int(getattr(band, "x0")), int(getattr(band, "z0")),
                    int(getattr(band, "x1")), int(getattr(band, "z1"))]
    except Exception:
        return None
    return None


_STATE_TO_ACTION = {
    "placing": "building", "building": "building",
    "restocking": "restocking", "returning": "returning",
    "moving": "returning", "waiting": "waiting", "idle": "waiting",
    "offline": "offline", "recovering": "recovering", "afk": "afk",
}


def _state_to_action(state: Optional[str]) -> str:
    return _STATE_TO_ACTION.get(str(state or "").lower(), str(state or ""))


# ──────────────────────────────────────────────
# 2026-12-15 地图画遗留清理：大图 /blocks 分页读（§10.2）+ DB 已放置快照共用（§10.3）
# ──────────────────────────────────────────────
MAPART_BLOCKS_PAGE_SIZE = 5000


def _db_placed_snapshot(db: Session, task_id: str) -> tuple[set, dict]:
    """DB 回退快照：已放置坐标集合 + 坐标→方块 映射（blocks/placed 与 progress 共用，配短 TTL 缓存）。

    与原两处内联查询同口径：``placed IS TRUE`` 的行，方块展示取 ``actual_block or expected_block``。
    """
    rows = db.query(
        MapArtBlockState.x, MapArtBlockState.y, MapArtBlockState.z,
        MapArtBlockState.expected_block, MapArtBlockState.actual_block,
    ).filter(
        MapArtBlockState.task_id == task_id,
        MapArtBlockState.placed.is_(True),
    ).all()
    block_map = {(r[0], r[1], r[2]): (r[4] or r[3]) for r in rows}
    return set(block_map.keys()), block_map


def _has_task_zx_index(db: Session) -> bool:
    """检查 map_art_block_states 是否存在 idx_mapart_bs_task_zx 复合索引。

    仅在 SQLite 上执行轻量 PRAGMA 检查；其它数据库（如 PostgreSQL）默认返回 True
    沿用 keyset 分页路径。检查异常时保守返回 False，避免退化为多次临时排序。
    """
    try:
        bind = db.get_bind()
        if bind is None or bind.dialect.name != "sqlite":
            return True
        from sqlalchemy import text as _sql
        rows = db.execute(_sql("PRAGMA index_list('map_art_block_states')")).fetchall()
        for r in rows:
            # PRAGMA index_list 列序：seq, name, unique, origin, partial
            if len(r) >= 2 and r[1] == "idx_mapart_bs_task_zx":
                return True
        return False
    except Exception as e:
        logger.debug("检查 idx_mapart_bs_task_zx 索引失败，回退单次游标扫描: %s", e)
        return False


def _iter_mapart_block_rows(db: Session, task_id: str,
                            batch_size: Optional[int] = None):
    """大图 blocks 的分页读取（§10.2）：按 (z, x, id) 升序，每批 ≤ batch_size 行。

    - 若存在 ``idx_mapart_bs_task_zx (task_id, z, x)`` 索引：走 keyset 分页
      （``tuple_(z, x, id) > last`` + ``LIMIT``），无需 OFFSET、无临时排序。
    - 若旧库尚未建立该索引（例如未重启触发 ``_create_indexes``）：回退为单次
      ``yield_per(batch_size)`` 游标扫描，避免退化为「每批一次全量 temp B-tree 排序」
      导致数十秒超时（47 万行无索引实测：95 页 keyset ≈ 32.8s）。
    为什么带 id：同一 (z,x) 可能有多个 y 层，(z,x) 不唯一；加自增主键 id 作 tiebreaker
    才能跨批稳定推进、不丢不重。
    """
    from sqlalchemy import tuple_

    bs = int(batch_size or MAPART_BLOCKS_PAGE_SIZE)
    base_q = db.query(
        MapArtBlockState.id, MapArtBlockState.x, MapArtBlockState.z,
        MapArtBlockState.expected_block, MapArtBlockState.placed,
    ).filter(MapArtBlockState.task_id == task_id)

    if not _has_task_zx_index(db):
        logger.warning(
            "[%s] 检测到 map_art_block_states 缺少索引 idx_mapart_bs_task_zx，"
            "回退单次游标扫描以避免多次临时排序；请重启服务执行 _create_indexes 或手动建索引",
            task_id,
        )
        ordered = base_q.order_by(
            MapArtBlockState.z, MapArtBlockState.x, MapArtBlockState.id
        )
        for r in ordered.yield_per(bs):
            yield r
        return

    last = None
    while True:
        q = base_q
        if last is not None:
            q = q.filter(tuple_(
                MapArtBlockState.z, MapArtBlockState.x, MapArtBlockState.id
            ) > last)
        rows = q.order_by(
            MapArtBlockState.z, MapArtBlockState.x, MapArtBlockState.id
        ).limit(bs).all()
        if not rows:
            break
        for r in rows:
            yield r
        last = (int(rows[-1][2]), int(rows[-1][1]), int(rows[-1][0]))


@router.get("/tasks/{task_id}/blocks/placed")
def get_task_placed_blocks(task_id: str, since: Optional[int] = None,
                           db: Session = Depends(get_db),
                           user=Depends(require_admin)):
    """轻量增量接口——只返回已放置方块（契约三.2，2026-12-11 增量改造）。

    - ``version`` 单调递增；传 ``since=<上次version>`` 只回增量；
    - ``reset=true`` 表示需全量重绘（如重启/版本超前）；
    - **不传 ``since`` → 全量（兼容旧前端）**。

    运行中优先读协调器内存已放置坐标（实时），无协调器回退读 DB。
    """
    from vmtools_next.core.dispatch_service import (
        get_db_placed_cache, query_progress, update_progress,
    )

    coord = resolve_coordinator(task_id)
    coords: Optional[set] = None
    total = 0
    block_map: dict = {}
    if coord is not None:
        coords = _coord_placed_coords(coord)
        total = _coord_total_blocks(coord)
        if coords is not None:
            block_map = _coord_block_map(coord)

    if coords is None:
        # ── 无协调器：DB 回退路径（run#2 性能优化）──
        # 首次/缓存过期才全表扫已放置行；短 TTL 内重复轮询直接命中缓存，不再 O(n) 全扫。
        task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        total = task.total_blocks or 0

        # 2026-12-19 504 事故补丁（复核）：上面的 SELECT 已让本 Session 进入事务并
        # checkout 一条连接；get_db_placed_cache 的 single-flight 等待（可达 4~15s）
        # 期间，等着的每个请求若各攥一条连接，池 5+10 仍会被打满。先 rollback 还连接
        # 再等（rollback 会 expire task，之后只用已取出的标量 total）。
        try:
            db.rollback()
        except Exception:
            pass

        coords, block_map = get_db_placed_cache(
            task_id, lambda: _db_placed_snapshot(db, task_id))

    # 刷新版本并取增量
    update_progress(task_id, coords)
    version, need_reset, delta_coords = query_progress(task_id, since)
    blocks = [
        {"x": int(c[0]), "y": int(c[1]), "z": int(c[2]),
         "block": block_map.get((int(c[0]), int(c[1]), int(c[2])), "placed")}
        for c in delta_coords
    ]
    return {
        "task_id": task_id,
        "placed": len(coords),
        "total": total,
        "version": version,
        "reset": bool(need_reset),
        "blocks": blocks,
    }


@router.get("/tasks/{task_id}/progress")
def get_task_progress(task_id: str, db: Session = Depends(get_db),
                      user=Depends(require_admin)):
    """2D 实时进度快照（契约三.2，2026-12-11）。

    数据源取 A 的 runtime/coordinator 内存（``live_progress()`` /
    ``current_band(bot_id)`` / ``progress_version``）——防御式 getattr，A 未就绪时
    回退 DB 聚合，绝不 500。
    """
    from vmtools_next.core.dispatch_service import get_db_placed_cache, update_progress

    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    coord = resolve_coordinator(task_id)
    lp: dict = {}
    if coord is not None:
        fn = getattr(coord, "live_progress", None)
        if callable(fn):
            try:
                lp = fn() or {}
            except Exception:
                lp = {}

    placed = int(lp.get("placed") if lp.get("placed") is not None else (task.placed_blocks or 0))
    total = int(lp.get("total") if lp.get("total") is not None else (task.total_blocks or 0))
    status = lp.get("status") or task.status
    rate = float(lp.get("rate") or lp.get("net_rate") or 0.0)
    percent = round((placed / total) * 100.0, 1) if total else 0.0

    # 2026-12-19 504 事故补丁（复核）：标量已取完，先 rollback 归还连接，
    # 否则 get_db_placed_cache single-flight 等待期间每请求仍占一条连接（池 5+10）。
    try:
        db.rollback()
    except Exception:
        pass

    # ── bots ──
    bots: list[dict] = []
    if coord is not None:
        lp_bots = lp.get("bots") if isinstance(lp.get("bots"), list) else None
        if lp_bots:
            for b in lp_bots:
                if not isinstance(b, dict):
                    continue
                st = b.get("state")
                bots.append({
                    "bot_id": b.get("bot_id"),
                    "x": b.get("x"), "y": b.get("y"), "z": b.get("z"),
                    "band": _norm_band(b.get("band")),
                    "state": st,
                    "action": b.get("action") or _state_to_action(st),
                    "placed": b.get("placed"), "total": b.get("total"),
                    "rate": b.get("rate"),
                })
        else:
            loops = getattr(coord, "loops", None) or getattr(coord, "_loops", None) or {}
            band_fn = getattr(coord, "current_band", None)
            for bid, loop in loops.items():
                try:
                    st = loop.bot_status() if hasattr(loop, "bot_status") else {}
                except Exception:
                    st = {}
                pos = st.get("position") or {}
                band = None
                if callable(band_fn):
                    try:
                        band = band_fn(bid)
                    except Exception:
                        band = None
                bots.append({
                    "bot_id": bid,
                    "x": pos.get("x"), "y": pos.get("y"), "z": pos.get("z"),
                    "band": _norm_band(band),
                    "state": st.get("state"),
                    "action": _state_to_action(st.get("state")),
                    "placed": st.get("blocks_placed", st.get("placed")),
                    "total": st.get("blocks_total", st.get("total")),
                    "rate": st.get("place_rate", st.get("rate")),
                })

    # ── bands ──
    bands: list[dict] = []
    try:
        raw_bands = None
        bands_attr = getattr(coord, "bands", None) if coord is not None else None
        if callable(bands_attr):
            raw_bands = bands_attr()
        elif isinstance(bands_attr, (list, tuple)):
            raw_bands = bands_attr
        elif isinstance(lp.get("bands"), (list, tuple)):
            raw_bands = lp.get("bands")
        for b in (raw_bands or []):
            nb = _norm_band(b if not isinstance(b, dict) or "x0" in b else b.get("bounds"))
            if isinstance(b, dict) and "x0" in b:
                nb = [int(b["x0"]), int(b["z0"]), int(b["x1"]), int(b["z1"])]
            if nb:
                bands.append({"x0": nb[0], "z0": nb[1], "x1": nb[2], "z1": nb[3]})
    except Exception:
        bands = []

    # ── version（与 blocks/placed 共用一个追踪器，保证单调一致）──
    coords = _coord_placed_coords(coord) if coord is not None else None
    if coords is None:
        # §10.3（2026-12-15）：无协调器回退不再每次 `.all()` 全量读已放置坐标；
        # 与 /blocks/placed 共用同一个 _db_placed_snapshot + 短 TTL 缓存（2.5s），
        # 重复轮询直接命中缓存，首次仍只扫一次。
        coords, _bm = get_db_placed_cache(
            task_id, lambda: _db_placed_snapshot(db, task_id))
    version, _reset = update_progress(task_id, coords)

    return {
        "task_id": task_id,
        "status": status,
        "placed": placed,
        "total": total,
        "percent": percent,
        "rate": rate,
        "version": version,
        "bots": bots,
        "bands": bands,
    }


@router.delete("/tasks/{task_id}")
def delete_task(task_id: str, db: Session = Depends(get_db), user=Depends(require_admin)):
    """Delete a task (only draft/cancelled/completed)."""
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status not in ("draft", "cancelled", "completed"):
        raise HTTPException(status_code=400, detail=f"任务当前状态（{task.status}）不允许删除")
    # 2026-10-28：双注册表都摘（列式任务此前删完仍留幽灵协调器）
    unregister_coordinator(task_id)
    # 2026-12-11：清理该任务的已放置缓存（防删除后仍被轮询命中陈旧数据）
    try:
        from vmtools_next.core.dispatch_service import invalidate_db_placed_cache

        invalidate_db_placed_cache(task_id)
    except Exception:
        pass
    # 2026-12-23 v0.4.0 P-5：删除任务后清 _placed_by_mat 缓存，防同 id 陈旧数据
    _placed_by_mat_cache_clear(task_id)
    # 2026-08-14 审查修复：MapArtSupplyBox 未挂在 MapArtTask 的 relationship 上
    # （无级联），且 SQLite 默认未启用 foreign_keys（ondelete=CASCADE 不生效）→
    # 手动删除任务级补货潜影盒配置，防孤儿数据残留。
    db.query(MapArtSupplyBox).filter(
        MapArtSupplyBox.task_id == task_id).delete(synchronize_session=False)
    # 2026-08-14 模块A：清理食物潜影盒配置（无级联，防孤儿数据）
    db.query(MapArtFoodBox).filter(
        MapArtFoodBox.task_id == task_id).delete(synchronize_session=False)
    # 进度表同样无级联且 SQLite 未启用外键：手动清理防孤儿行（task_id 唯一，残留会冲突）
    db.query(MapArtTaskProgress).filter(
        MapArtTaskProgress.task_id == task_id).delete(synchronize_session=False)
    db.delete(task)
    db.commit()
    return {"deleted": task_id}


@router.get("/tasks/{task_id}/blocks")
def get_task_blocks(
    task_id: str,
    compact: bool = False,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """Return all block states for a task (for 2D/3D frontend initialization).

    ⚠️ 2026-08-18 大图优化：> 5 万块时返回【行内同色 run-length】（runs）而非逐格
    blocks——47 万块投影逐格 JSON ≈25MB 下载+解析卡死/占满带宽；runs 按行内
    连续同色合并（{z, x_start, x_end, block, placed}）数据量降 1~2 个数量级，
    前端直接按 run 绘制。小图（≤5 万）保持逐格 blocks 兼容旧逻辑。

    ⚠️ 2026-12-20 生产实测优化（compact=1）：
      线上任务 4d66828fc4e7（1052×701 = 737,452 块）合并后仍有 416,659 条 runs，
      默认字典格式 JSON 高达 36.38 MB（gzip 后 3.19 MB），且 FastAPI 在**主事件循环**
      执行 jsonable_encoder() 实测阻塞 5.70s + json.dumps 0.70s，叠加网络传输直接
      触发 Axios 15s 超时（OpenResty 记录 17 次 499 / 15 次 200）。
      传 compact=1 时在工作线程内直接序列化紧凑数组（palette + [z,x0,x1,pid,placed]）
      并返回 Starlette Response，彻底绕过主事件循环 jsonable_encoder 阻塞，
      同时将未压缩 JSON 从 36.38 MB 降至 9.15 MB（gzip 2.29 MB）。

    ── 坐标口径（2026-10-28 B7 修复）──
    本接口**一律返回世界坐标**，与 `GET /tasks/{id}` 声明一致：
      · `blocks[].x/y/z` / `runs[].z,x_start,x_end`：DB 自 2026-08-16 起统一存世界
        坐标（`data/db.py` PRAGMA user_version=1 迁移过历史相对坐标行）；
      · `bots[].region`：DB 存的是**投影相对坐标** → 此处 + origin 转世界坐标
        （此前两个分支原样返回相对坐标，与 get_task 的世界坐标区域框语义冲突）；
      · `origin` / `size` 仍照旧返回，供前端自行换算（相对 = 世界 - origin）。
    新增 `"coords": "world"` 显式标记，防调用方再猜。
    """
    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    from sqlalchemy import func as _func
    from starlette.responses import Response as _RawResponse
    from vmtools_next.core.dispatch_service import get_progress_tracker

    total = int(task.total_blocks or 0)
    # 兜底：若任务元数据 total_blocks 过期或为 0，用真实行数判断是否走大图 runs 分支，
    # 避免误走全量 ORM .all() 导致内存飙升或超时。
    if total <= 50000:
        actual_count = int(db.query(_func.count(MapArtBlockState.id)).filter(
            MapArtBlockState.task_id == task_id
        ).scalar() or 0)
        if actual_count > total:
            total = actual_count

    # 只读获取当前进度追踪器版本号（不触发 DB 快照扫描），供前端首帧对齐增量游标，
    # 防止首帧 version=0 与后端 version 失配而触发 reset 全量重载循环。
    current_version = 0
    try:
        current_version = int(get_progress_tracker(task_id).version)
    except Exception:
        current_version = 0

    # Get bot assignments for region outlines
    bots = db.query(MapArtBotAssignment).filter(
        MapArtBotAssignment.task_id == task_id
    ).all()
    bots_payload = [
        {"bot_id": ba.bot_id, "bot_name": ba.bot_name, "state": ba.state,
         "region": _region_world(ba, task)}
        for ba in bots
    ]
    origin_payload = {"x": task.origin_x, "y": task.origin_y, "z": task.origin_z}
    size_payload = {"x": task.projection_size_x, "z": task.projection_size_z}

    if total > 50000:
        # ── 大图：分页/游标读 (x,z,expected,placed)（§10.2，2026-12-15 遗留清理）──
        # 原实现一次 `.fetchall()` 把 47 万行全读成元组 → 暂停态打开详情即内存/超时尖峰。
        # 改 _iter_mapart_block_rows 按 (z,x,id) 每批 ≤ MAPART_BLOCKS_PAGE_SIZE 行流式读，
        # 跨批延续 cur run 合并，峰值与总行数解耦（不再一次性物化）。
        if compact:
            palette: list[str] = []
            palette_map: dict[str, int] = {}
            compact_runs: list[list[int]] = []
            cur_c: Optional[list[int]] = None
            row_count = 0
            for _id, _x, _z, _exp, _placed in _iter_mapart_block_rows(db, task_id):
                row_count += 1
                _xi = int(_x)
                _zi = int(_z)
                _exp_s = str(_exp or "")
                _p = 1 if _placed else 0
                pid = palette_map.get(_exp_s)
                if pid is None:
                    pid = len(palette)
                    palette_map[_exp_s] = pid
                    palette.append(_exp_s)
                if cur_c is not None and cur_c[0] == _zi and cur_c[3] == pid \
                        and cur_c[4] == _p and _xi == cur_c[2] + 1:
                    cur_c[2] = _xi
                else:
                    cur_c = [_zi, _xi, _xi, pid, _p]
                    compact_runs.append(cur_c)
            payload_obj = {
                "task_id": task_id,
                "is_compact": True,
                "is_runs": True,
                "palette": palette,
                "runs": compact_runs,
                "coords": "world",
                "version": current_version,
                "total": row_count,
                "placed": task.placed_blocks or 0,
                "bots": bots_payload,
                "origin": origin_payload,
                "size": size_payload,
            }
            # 在工作线程内完成 JSON 序列化，返回 RawResponse 跳过主事件循环 jsonable_encoder
            raw_json = json.dumps(payload_obj, ensure_ascii=False, separators=(",", ":"))
            return _RawResponse(content=raw_json, media_type="application/json")

        runs: list[dict] = []
        cur: Optional[dict] = None
        row_count = 0
        for _id, _x, _z, _exp, _placed in _iter_mapart_block_rows(db, task_id):
            row_count += 1
            _xi = int(_x)
            _zi = int(_z)
            _exp_s = str(_exp or "")
            _p = bool(_placed)
            if cur and cur["z"] == _zi and cur["block"] == _exp_s \
                    and cur["placed"] == _p and _xi == cur["x_end"] + 1:
                cur["x_end"] = _xi
            else:
                cur = {"z": _zi, "x_start": _xi, "x_end": _xi,
                       "block": _exp_s, "placed": _p}
                runs.append(cur)
        return {
            "task_id": task_id,
            "runs": runs,
            "is_runs": True,
            "coords": "world",
            "version": current_version,
            "total": row_count,
            "placed": task.placed_blocks or 0,
            # 2026-10-28 B7：region 转世界坐标（与 get_task 一致）
            "bots": bots_payload,
            "origin": origin_payload,
            "size": size_payload,
        }

    blocks = db.query(MapArtBlockState).filter(
        MapArtBlockState.task_id == task_id
    ).all()

    result = {
        "task_id": task_id,
        "blocks": [
            {"x": b.x, "y": b.y, "z": b.z,
             "expected": b.expected_block, "actual": b.actual_block,
             "placed": b.placed, "verified": b.verified}
            for b in blocks
        ],
        "coords": "world",
        "version": current_version,
        # 2026-10-28 B7：region 转世界坐标（与 get_task 一致）
        "bots": bots_payload,
        "origin": origin_payload,
        "size": size_payload,
        "total": len(blocks),
        "placed": task.placed_blocks or 0,
    }
    if compact:
        raw_json = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        return _RawResponse(content=raw_json, media_type="application/json")
    return result


# ──────────────────────────────────────────────
# Projection upload
# ──────────────────────────────────────────────

@router.post("/projections/upload")
async def upload_projection(
    file: UploadFile = File(...),
    user=Depends(require_admin),
):
    """Upload a .litematic file and return its metadata + material requirements.

    File is saved to a configured upload directory.
    """
    from pathlib import Path, PurePosixPath

    if not file.filename or not file.filename.lower().endswith(".litematic"):
        raise HTTPException(400, "仅支持 .litematic 投影文件")
    content = await file.read()
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(400, "文件过大（上限 50MB）")

    # Save to uploads directory (absolute path)；文件名只取 basename，杜绝 ../ 穿越
    BASE = Path(__file__).resolve().parent.parent.parent.parent.parent  # backend/
    upload_dir = BASE / "uploads" / "build_projections"
    upload_dir.mkdir(parents=True, exist_ok=True)
    safe_name = PurePosixPath(file.filename.replace("\\", "/")).name
    file_path = upload_dir / safe_name
    with open(file_path, "wb") as f:
        f.write(content)

    # Return absolute path
    abs_path = str(file_path.resolve())

    # Parse and return metadata
    parsed = await LitematicaParser.parse_file(abs_path)
    info = await LitematicaParser.get_projection_info(abs_path)
    reqs = await LitematicaParser.get_material_requirements(abs_path)

    return {
        "file_path": abs_path,
        "projection_info": {
            "name": info.name,
            "author": info.author,
            "total_blocks": info.total_blocks,
            "size": {"x": info.size_x, "y": info.size_y, "z": info.size_z},
        },
        "material_requirements": [
            {
                "item_id": r.item_id,
                "display_name": r.display_name,
                "count": r.count,
            }
            for r in reqs
        ],
    }
