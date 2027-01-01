"""安卓 APP 只读 BFF 聚合接口（v0.1.0 起，v0.2.0 增补）。

契约见：_work/android_app_discussion_2026-12-21/09-安卓APP第一版-实施方案-2026-12-22.md §1
        _work/android_app_discussion_2026-12-21/14-安卓APP第二版-需求审视与实施方案-2026-12-22.md §2

设计约束（逐条照做）：
- 全部端点 ``Depends(require_admin)``（admin / site_admin 可访问）。
- 只读薄层：只查询 + 聚合，不写库。
- 空库 / 无协调器 / 协调器异常 → 返回空值或 0，绝不 500。
- 字段严格白名单：不返回任何敏感配置（如 ``mcp_auth_token_secret``）。

端点一览：
- GET /api/app/home/summary                          主页一屏
- GET /api/app/mf-bots                               MF Bot 管理（mineflayer 引擎）
- GET /api/app/mcc-instances                         MCC 管理（mcc 引擎，同结构）
- GET /api/app/mf-bots/{instance_id}                 单实例详情
- GET /api/app/mcc-instances/{instance_id}           单实例详情
- GET /api/app/mf-bots/{instance_id}/avatar          皮肤站头像（64×64 PNG）
- GET /api/app/mcc-instances/{instance_id}/avatar    皮肤站头像（64×64 PNG）
- GET /api/app/map-art/tasks                         地图画任务列表（≤20 条）
- GET /api/app/map-art/tasks/{task_id}/summary       地图画建造屏
- GET /api/app/map-art/tasks/{task_id}/preview       2D 本地预览（降采样 + runs）
- GET /api/app/map-art/tasks/{task_id}/logs          地图画实时日志（最近 N 条）
- GET /api/app/map-art/tasks/{task_id}/bots/inventory 地图画 Bot 背包快照
- GET /api/app/warehouses/overview                   仓库扫描总览（v0.5.0）
- POST /api/app/warehouses/{warehouse_id}/scan-control 仓库扫描控制（v0.5.0）
"""
from __future__ import annotations

import base64
import hashlib
import inspect
import json
import logging
import math
import struct
import threading
import time
import urllib.request
import zlib
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_db, require_admin
from vmtools_next.core.map_art import resolve_build_mode, resolve_coordinator
from vmtools_next.data.models.build_map_art import (
    MapArtBlockState,
    MapArtBotAssignment,
    MapArtMaterial,
    MapArtTask,
)
from vmtools_next.data.models.dispatch import DispatchTaskQueue
from vmtools_next.data.models.logistics import (
    LogisticsTaskRunModel,
    LogisticsTaskTemplateModel,
    MccBotModel,
)
from vmtools_next.data.models.mcc_remote import MccAccountProfileModel, MccInstanceModel
from vmtools_next.data.models.projection_build import ProjectionBuildTask
from vmtools_next.data.models.warehouse import (
    MaterialItemModel,
    ScanQueueModel,
    ScanStatusModel,
    WarehouseModel,
    WarehouseScanComparisonModel,
)

logger = logging.getLogger("vmtools.app_api")

router = APIRouter(prefix="/api/app", tags=["app"])

# 背包格数（Minecraft 玩家标准背包 36 格）
_INVENTORY_TOTAL = 36
# 2D 预览最长边上限（格）
_PREVIEW_MAX_SIDE = 256
# 预览缓存条数上限（简单 dict 缓存，key=task_id）
_PREVIEW_CACHE_LIMIT = 32
_PREVIEW_CACHE: dict[str, tuple[tuple, dict]] = {}
# 2026-12-22 性能修复：summary 的 placed-by-material GROUP BY 在 737k 行生产库上 ~5.8s（首调 9.6s，
# 超过 App 8s 超时）。加 30s TTL 缓存，避免每次 5s 轮询/页面进入都全表聚合。
_MATERIAL_PLACED_CACHE: dict[str, tuple[float, dict[str, int]]] = {}
_MATERIAL_PLACED_CACHE_TTL = 30.0


# ──────────────────────────────────────────────
# Minecraft 方块真实色板 —— 2026-12-22 v0.2.0 从
# frontend/src/components/build/MapProgressCanvas.vue 的
# CONCRETE_COLORS / WOOL_COLORS / TERRACOTTA_COLORS /
# CONCRETE_POWDER_COLORS / COMMON_BLOCK_COLORS 逐项移植。
# 生产 map_art_materials.color_hex 16 行全是空串 → 原本只剩灰度哈希，
# App 预览「黑白」的根因。下面 _block_color_hex() 是 web defaultBlockColor 的 Python 版。
# ──────────────────────────────────────────────

_CONCRETE_COLORS: dict[str, tuple[int, int, int]] = {
    "white": (207, 213, 214), "light_gray": (125, 125, 115), "gray": (54, 57, 61), "black": (8, 10, 15),
    "brown": (96, 59, 31), "red": (142, 32, 32), "orange": (224, 97, 0), "yellow": (240, 175, 21),
    "lime": (94, 168, 24), "green": (73, 91, 36), "cyan": (21, 119, 136), "light_blue": (35, 137, 198),
    "blue": (44, 46, 143), "purple": (100, 31, 156), "magenta": (169, 48, 159), "pink": (213, 101, 142),
}

_WOOL_COLORS: dict[str, tuple[int, int, int]] = {
    "white": (233, 236, 236), "light_gray": (142, 142, 134), "gray": (62, 68, 71), "black": (20, 21, 25),
    "brown": (114, 71, 40), "red": (160, 39, 34), "orange": (240, 118, 19), "yellow": (248, 197, 39),
    "lime": (112, 185, 25), "green": (84, 109, 27), "cyan": (21, 137, 145), "light_blue": (58, 175, 217),
    "blue": (53, 57, 157), "purple": (121, 42, 172), "magenta": (189, 68, 179), "pink": (237, 141, 172),
}

_TERRACOTTA_COLORS: dict[str, tuple[int, int, int]] = {
    "white": (209, 178, 161), "light_gray": (135, 106, 97), "gray": (57, 42, 35), "black": (37, 22, 16),
    "brown": (77, 51, 35), "red": (143, 61, 46), "orange": (161, 83, 37), "yellow": (186, 133, 35),
    "lime": (103, 117, 52), "green": (76, 83, 42), "cyan": (86, 91, 91), "light_blue": (113, 108, 137),
    "blue": (74, 59, 91), "purple": (118, 70, 86), "magenta": (149, 88, 108), "pink": (161, 78, 78),
}

_CONCRETE_POWDER_COLORS: dict[str, tuple[int, int, int]] = {
    "white": (225, 227, 227), "light_gray": (154, 154, 148), "gray": (76, 81, 84), "black": (25, 26, 31),
    "brown": (125, 84, 53), "red": (168, 54, 50), "orange": (227, 131, 31), "yellow": (232, 199, 54),
    "lime": (125, 189, 41), "green": (97, 119, 44), "cyan": (36, 147, 157), "light_blue": (74, 180, 213),
    "blue": (70, 73, 166), "purple": (131, 55, 177), "magenta": (192, 83, 184), "pink": (228, 153, 181),
}

_COMMON_BLOCK_COLORS: dict[str, tuple[int, int, int]] = {
    "stone": (125, 125, 125), "smooth_stone": (158, 158, 158), "cobblestone": (122, 122, 122),
    "mossy_cobblestone": (110, 118, 94), "stone_bricks": (122, 121, 122), "andesite": (136, 136, 136),
    "diorite": (188, 188, 188), "granite": (149, 103, 85), "deepslate": (80, 80, 83),
    "cobbled_deepslate": (77, 77, 80), "blackstone": (42, 35, 40), "polished_blackstone": (53, 48, 56),
    "basalt": (73, 72, 77), "tuff": (108, 109, 102), "calcite": (223, 224, 220), "obsidian": (15, 10, 24),
    "crying_obsidian": (32, 10, 60), "bedrock": (85, 85, 85), "dirt": (134, 96, 67),
    "coarse_dirt": (119, 85, 59), "grass_block": (121, 192, 90), "podzol": (122, 87, 57),
    "mycelium": (111, 98, 101), "mud": (60, 57, 60), "packed_mud": (142, 106, 79), "mud_bricks": (137, 103, 79),
    "sand": (219, 207, 163), "sandstone": (216, 203, 155), "red_sand": (190, 102, 33),
    "red_sandstone": (186, 99, 29), "gravel": (131, 127, 126), "clay": (160, 166, 179),
    "terracotta": (152, 94, 67), "bricks": (150, 97, 83), "netherrack": (97, 38, 38),
    "nether_bricks": (44, 21, 26), "nether_wart_block": (114, 2, 2), "warped_wart_block": (22, 119, 121),
    "soul_sand": (81, 62, 50), "soul_soil": (75, 57, 46), "magma_block": (142, 63, 31),
    "glowstone": (171, 131, 84), "sea_lantern": (172, 199, 190), "end_stone": (219, 222, 158),
    "purpur_block": (169, 125, 169), "quartz_block": (235, 229, 222), "smooth_quartz": (235, 229, 222),
    "snow_block": (249, 254, 254), "snow": (249, 254, 254), "ice": (145, 183, 253),
    "packed_ice": (141, 180, 250), "blue_ice": (116, 167, 253), "glass": (175, 213, 220),
    "iron_block": (220, 220, 220), "gold_block": (246, 208, 61), "diamond_block": (98, 237, 228),
    "emerald_block": (42, 203, 87), "lapis_block": (30, 67, 140), "redstone_block": (175, 24, 5),
    "coal_block": (16, 15, 15), "copper_block": (192, 107, 79), "amethyst_block": (133, 97, 191),
    "prismarine": (99, 156, 151), "prismarine_bricks": (99, 171, 158), "dark_prismarine": (51, 91, 75),
    "slime_block": (111, 192, 91), "honey_block": (251, 185, 52), "sponge": (195, 192, 74),
    "hay_block": (166, 136, 38), "melon": (111, 145, 30), "pumpkin": (198, 118, 24), "moss_block": (89, 109, 45),
    "sculk": (12, 29, 36), "bone_block": (229, 225, 207), "oak_planks": (162, 130, 78),
    "spruce_planks": (114, 84, 48), "birch_planks": (192, 175, 121), "jungle_planks": (160, 115, 80),
    "acacia_planks": (168, 90, 50), "dark_oak_planks": (66, 43, 20), "mangrove_planks": (117, 54, 48),
    "cherry_planks": (226, 178, 172), "bamboo_planks": (193, 173, 80), "crimson_planks": (101, 48, 70),
    "warped_planks": (43, 104, 99), "pale_oak_planks": (227, 217, 212), "ochre_froglight": (250, 245, 206),
    "verdant_froglight": (216, 245, 206), "pearlescent_froglight": (245, 216, 232),
}

# 与前端 MapProgressCanvas.vue 同名导出（便于对照 / 单测引用）
CONCRETE_COLORS = _CONCRETE_COLORS
WOOL_COLORS = _WOOL_COLORS
TERRACOTTA_COLORS = _TERRACOTTA_COLORS
CONCRETE_POWDER_COLORS = _CONCRETE_POWDER_COLORS
COMMON_BLOCK_COLORS = _COMMON_BLOCK_COLORS

# JS defaultBlockColor 的 colorOrder（light_gray / light_blue 必须在 gray / blue 前）
_BLOCK_COLOR_ORDER = (
    "light_gray", "light_blue",
    "white", "gray", "black", "brown", "red", "orange", "yellow",
    "lime", "green", "cyan", "blue", "purple", "magenta", "pink",
)


def _rgb_hex(rgb: tuple[int, int, int]) -> str:
    """(r, g, b) → #RRGGBB 大写（非法 → 空串）。"""
    try:
        return f"#{int(rgb[0]):02X}{int(rgb[1]):02X}{int(rgb[2]):02X}"
    except Exception:
        return ""


def _block_color_hex(item_id: Any) -> str:
    """方块 ID → Minecraft 真实色板 #RRGGBB 大写；未知 → 空串。

    对齐 frontend MapProgressCanvas.vue::defaultBlockColor()：
    - 接受 ``minecraft:`` 前缀（大小写）、``[state]`` 后缀；
    - 先查 COMMON_BLOCK_COLORS，再按 ``<color>_<suffix>`` 匹配 16 色系列。
    """
    try:
        clean = str(item_id or "").split("[")[0].strip().lower()
        if clean.startswith("minecraft:"):
            clean = clean[len("minecraft:"):]
        if not clean:
            return ""
        rgb = _COMMON_BLOCK_COLORS.get(clean)
        if rgb is not None:
            return _rgb_hex(rgb)
        for color in _BLOCK_COLOR_ORDER:
            prefix = color + "_"
            if not clean.startswith(prefix):
                continue
            suffix = clean[len(prefix):]
            if suffix == "concrete":
                rgb = _CONCRETE_COLORS[color]
            elif suffix == "concrete_powder":
                rgb = _CONCRETE_POWDER_COLORS[color]
            elif suffix in ("wool", "carpet"):
                rgb = _WOOL_COLORS[color]
            elif suffix in ("terracotta", "glazed_terracotta"):
                rgb = _TERRACOTTA_COLORS[color]
            elif suffix in ("stained_glass", "stained_glass_pane", "shulker_box", "bed", "candle"):
                rgb = _WOOL_COLORS[color]
            else:
                rgb = _CONCRETE_COLORS[color]
            return _rgb_hex(rgb)
    except Exception:
        pass
    return ""


# ──────────────────────────────────────────────
# 通用小工具（全部防御式，绝不抛异常）
# ──────────────────────────────────────────────

def _iso(value: Any) -> str:
    """datetime → ISO 字符串；None / 异常 → 空串。"""
    if value is None:
        return ""
    try:
        if isinstance(value, datetime):
            if value.tzinfo is None:  # sqlite 读回的 naive datetime 按 UTC 处理
                value = value.replace(tzinfo=timezone.utc)
            return value.isoformat()
        return str(value)
    except Exception:
        return ""


def _as_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except Exception:
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except Exception:
        return default


def _percent(placed: Any, total: Any) -> float:
    """百分比（1 位小数）；total 为 0 时返回 0.0。"""
    try:
        total_i = int(total or 0)
        if total_i <= 0:
            return 0.0
        return round(float(placed or 0) / float(total_i) * 100.0, 1)
    except Exception:
        return 0.0


def _eta_seconds(placed: Any, total: Any, rate: Any) -> int:
    """eta_seconds = int((total - placed) * 60 / rate)。

    2026-12-22 v0.2.0 修复（C2）：``rate`` 的单位是 **块/分钟**（web 与
    ``live_progress()['net_rate']`` 同口径），旧实现 ``remain / rate`` 把
    块/分钟当块/秒，ETA 少算 60 倍 → 改为 ``remain * 60 / rate``。
    """
    try:
        r = float(rate or 0)
        if r <= 0:
            return 0
        remain = max(0, int(total or 0) - int(placed or 0))
        return int(remain * 60 / r)
    except Exception:
        return 0


def _scalar_int(db: Session, query, default: int = 0) -> int:
    try:
        value = query.scalar()
        return int(value or 0)
    except Exception:
        return default


def _live_progress(task_id: str) -> dict:
    """取活跃协调器的 live_progress()（无协调器 / 异常 → {}）。"""
    try:
        coord = resolve_coordinator(task_id)
        if coord is None:
            return {}
        fn = getattr(coord, "live_progress", None)
        if callable(fn):
            data = fn()
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _first_present(mapping: dict, keys: tuple[str, ...]) -> Any:
    """从 dict 里按顺序取第一个非 None 的值。"""
    for key in keys:
        try:
            value = mapping.get(key)
        except Exception:
            continue
        if value is not None:
            return value
    return None


def _live_placed_total(lp: dict, task: MapArtTask) -> tuple[int, int]:
    """从 live_progress 里取 placed / total（兼容两套键名），缺省回退 task 行。"""
    placed = _first_present(lp, ("placed", "placed_blocks"))
    total = _first_present(lp, ("total", "total_blocks"))
    if placed is None:
        placed = task.placed_blocks or 0
    if total is None:
        total = task.total_blocks or 0
    return _as_int(placed, 0), _as_int(total, 0)


def _live_rate(lp: dict) -> float:
    """live_progress 的 rate / net_rate，无则 0。"""
    value = _first_present(lp, ("rate", "net_rate"))
    return _as_float(value, 0.0)


def _eta_seconds_with_live(lp: dict, placed: Any, total: Any, rate: Any) -> int:
    """summary 的 eta_seconds：优先 live_progress 的 ``eta_sec``，否则按块/分钟算。"""
    try:
        raw = lp.get("eta_sec") if isinstance(lp, dict) else None
        if raw is not None:
            return max(0, int(float(raw)))
    except Exception:
        pass
    return _eta_seconds(placed, total, rate)


def _summary_elapsed_seconds(task: Any, lp: dict) -> float:
    """已耗时（秒）：优先 lp['elapsed_sec']；否则 started_at → completed_at/now；无 → 0。"""
    raw = _first_present(lp, ("elapsed_sec", "elapsed_seconds")) if isinstance(lp, dict) else None
    if raw is not None:
        return max(0.0, _as_float(raw, 0.0))
    started = getattr(task, "started_at", None)
    if not isinstance(started, datetime):
        return 0.0
    try:
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        end = getattr(task, "completed_at", None)
        if not isinstance(end, datetime):
            end = datetime.now(timezone.utc)
        elif end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        return round(max(0.0, (end - started).total_seconds()), 1)
    except Exception:
        return 0.0


def _can_restart_status(status: Any, placed: Any, total: Any) -> bool:
    """能否「重新开始」（与 web MapArtBuildView canRestart 同口径）。"""
    s = str(status or "").lower()
    if s in ("failed", "cancelled"):
        return True
    if s == "completed":
        return _as_int(placed) < _as_int(total)
    return False


def _summary_net_eta_seconds(lp: dict, placed: Any, total: Any, avg_rate: Any) -> int:
    """净剩余时间（秒）：优先 lp['net_eta']；否则按 avg_rate 算；无 → 0。"""
    try:
        raw = lp.get("net_eta") if isinstance(lp, dict) else None
        if raw is not None:
            return max(0, int(float(raw)))
    except Exception:
        pass
    return _eta_seconds(placed, total, avg_rate)


def _blank_dicts_guard(value: Any) -> list:
    return value if isinstance(value, (list, tuple)) else []


# 循环内状态 → App 展示态（与 build_map_art._state_to_action 同表）
_STATE_TO_ACTION = {
    "placing": "building", "building": "building",
    "restocking": "restocking", "returning": "returning",
    "moving": "returning", "waiting": "waiting", "idle": "waiting",
    "offline": "offline", "recovering": "recovering", "afk": "afk",
}


def _state_to_action(state: Any) -> str:
    raw = str(state or "").lower()
    return _STATE_TO_ACTION.get(raw, str(state or ""))


# ──────────────────────────────────────────────
# 1.1 GET /api/app/home/summary — 主页一屏
# ──────────────────────────────────────────────

def _online_players_count() -> int:
    """在线玩家数：优先 BlueMap 监控的实时玩家快照；无监控/异常 → 0。"""
    try:
        from vmtools_next.main import get_bluemap_monitor

        monitor = get_bluemap_monitor()
        if monitor is not None:
            snap = monitor.get_players_snapshot()
            if isinstance(snap, (list, tuple)):
                return len(snap)
    except Exception:
        pass
    return 0


def _home_stats(db: Session) -> dict:
    online_bots = _scalar_int(
        db,
        db.query(func.count(MccBotModel.bot_id)).filter(MccBotModel.status == "online"),
    )
    total_bots = _scalar_int(db, db.query(func.count(MccBotModel.bot_id)))
    warehouses = _scalar_int(db, db.query(func.count(WarehouseModel.warehouse_id)))
    total_items = _scalar_int(
        db, db.query(func.coalesce(func.sum(WarehouseModel.total_items), 0))
    )
    return {
        "online_bots": online_bots,
        "total_bots": total_bots,
        "online_players": _online_players_count(),
        "warehouses": warehouses,
        "total_items": total_items,
    }


def _instance_counts(db: Session, engine: str) -> dict:
    """MccInstanceModel 按引擎统计 online/total（deleted_at IS NULL）。"""
    try:
        q = db.query(MccInstanceModel).filter(
            MccInstanceModel.deleted_at.is_(None),
            MccInstanceModel.bot_engine == engine,
        )
        total = q.count()
        online = q.filter(MccInstanceModel.status == "running").count()
        return {"online": int(online), "total": int(total)}
    except Exception:
        return {"online": 0, "total": 0}


# ──────────────────────────────────────────────
# 1.1 统一任务聚合工具（供 /home/summary 与 /tasks/overview 共用）
# ──────────────────────────────────────────────

_TASK_TYPE_LABELS = {
    "map_art": "地图画",
    "projection": "投影建造",
    "scan": "仓库扫描",
    "logistics": "物流任务",
    "auto_trade": "自动交易",
    "manual": "手动工作",
}

_UNIFIED_STATUS_LABELS = {
    "draft": "草稿",
    "pending": "排队中",
    "queued": "排队中",
    "running": "运行中",
    "scanning": "扫描中",
    "paused": "已暂停",
    "completed": "已完成",
    "finished": "已完成",
    "failed": "失败",
    "error": "异常",
    "stopped": "已停止",
    "cancelled": "已取消",
    "canceled": "已取消",
}


def _task_status_bucket(status: str) -> str:
    """将各模块略有不同的状态字符串归一化为统一桶。"""
    s = str(status or "").strip().lower()
    if s in ("running", "scanning"):
        return "running"
    if s in ("paused",):
        return "paused"
    if s in ("pending", "queued"):
        return "queued"
    if s in ("completed", "finished"):
        return "completed"
    if s in ("failed", "error", "stopped", "cancelled", "canceled"):
        return "failed"
    return "draft"


def _task_status_priority(status: str) -> int:
    """统一排序优先级：运行中(0) > 暂停/排队(1) > 已完成/失败/停止(2) > 草稿(3)。"""
    bucket = _task_status_bucket(status)
    if bucket == "running":
        return 0
    if bucket in ("paused", "queued"):
        return 1
    if bucket in ("completed", "failed"):
        return 2
    return 3


def _dt_utc_ts(value: Any) -> float:
    """datetime / ISO 字符串 → UTC 时间戳秒；非法 / None → 0.0。"""
    if value is None:
        return 0.0
    try:
        if isinstance(value, datetime):
            dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
            return float(dt.timestamp())
        text = str(value).strip()
        if not text:
            return 0.0
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return float(dt.timestamp())
    except Exception:
        return 0.0


def _pick_sort_time(
    status: str,
    *,
    started_at: Any = None,
    updated_at: Any = None,
    finished_at: Any = None,
    created_at: Any = None,
) -> tuple[str, float]:
    """根据任务状态选择最能反映业务进展的时间戳（避免老任务被非业务更新顶到最前）。"""
    bucket = _task_status_bucket(status)
    if bucket in ("completed", "failed"):
        chosen = finished_at or updated_at or started_at or created_at
    else:
        chosen = updated_at or started_at or created_at or finished_at
    return _iso(chosen), _dt_utc_ts(chosen)


def _format_task_summary(task_type: str, row: dict) -> str:
    """为统一任务卡片生成一句简洁、可读的进度摘要。"""
    placed = _as_int(row.get("placed"), 0)
    total = _as_int(row.get("total"), 0)
    pct = _as_float(row.get("percent"), 0.0)
    if task_type in ("map_art", "projection"):
        if total > 0:
            return f"{placed:,} / {total:,} 块（{pct:.1f}%）"
        return "待解析或无方块"
    if task_type == "scan":
        items = _as_int(row.get("items_scanned"), 0)
        parts = []
        if total > 0:
            parts.append(f"容器 {placed}/{total}")
        if items > 0:
            parts.append(f"物品 {items:,}")
        return " · ".join(parts) if parts else f"{pct:.1f}%"
    if task_type == "logistics":
        parts = [f"{pct:.1f}%"]
        loops = _as_int(row.get("loop_count"), 0)
        if loops > 0:
            parts.append(f"循环 {loops} 次")
        st = str(row.get("current_state") or "").strip()
        if st and st.upper() != "IDLE":
            parts.append(st)
        return " · ".join(parts)
    if task_type == "auto_trade":
        bought = _as_int(row.get("total_bought"), 0)
        dropped = _as_int(row.get("total_dropped"), 0)
        parts = [f"累计买入 {bought:,}"]
        if dropped > 0:
            parts.append(f"丢出 {dropped:,}")
        return " · ".join(parts)
    if task_type == "manual":
        return "手动标记工作中"
    return f"{pct:.1f}%"


def _get_villager_trade_plugin():
    """获取内存中的 villager_trade 插件实例（未加载 / 异常 → None）。"""
    try:
        import sys

        main = sys.modules.get("vmtools_next.main")
        getter = getattr(main, "get_plugin_manager", None) if main is not None else None
        if not callable(getter):
            return None
        pm = getter()
        plugins = getattr(pm, "plugins", None) if pm is not None else None
        return plugins.get("villager_trade") if hasattr(plugins, "get") else None
    except Exception:
        return None


def _collect_auto_trade_tasks(bot_name_map: dict[str, str]) -> list[dict]:
    """收集内存中正在运行轮询的 villager_trade 自动交易任务。"""
    plugin = _get_villager_trade_plugin()
    if plugin is None:
        return []
    tasks_dict = getattr(plugin, "_tasks", None)
    if not isinstance(tasks_dict, dict):
        return []
    total_bought = getattr(plugin, "_total_bought", None) or {}
    total_dropped = getattr(plugin, "_total_dropped", None) or {}
    last_result = getattr(plugin, "_last_result", None) or {}
    out: list[dict] = []
    for bot_id, asyncio_task in list(tasks_dict.items()):
        try:
            if asyncio_task is None or asyncio_task.done():
                continue
            bid = str(bot_id or "").strip()
            if not bid:
                continue
            bought = _as_int(total_bought.get(bid) if isinstance(total_bought, dict) else 0, 0)
            dropped = _as_int(total_dropped.get(bid) if isinstance(total_dropped, dict) else 0, 0)
            rec = last_result.get(bid) if isinstance(last_result, dict) else None
            ts_raw = rec.get("ts") if isinstance(rec, dict) else None
            sort_iso, sort_ts = _pick_sort_time("running", updated_at=ts_raw)
            bname = bot_name_map.get(bid) or bid
            row = {
                "type": "auto_trade",
                "type_label": _TASK_TYPE_LABELS["auto_trade"],
                "id": bid,
                "name": f"自动交易 · {bname}",
                "status": "running",
                "status_label": "交易中",
                "percent": 0.0,
                "placed": bought,
                "total": 0,
                "rate": 0.0,
                "eta_seconds": 0,
                "size_x": 0,
                "size_y": 0,
                "size_z": 0,
                "bots": [{"bot_id": bid, "bot_name": bname, "state": "running"}],
                "bot_name": bname,
                "total_bought": bought,
                "total_dropped": dropped,
                "error_message": "",
                "pause_reason": None,
                "warehouse_id": "",
                "current_state": "",
                "loop_count": 0,
                "items_scanned": 0,
                "updated_at": sort_iso,
                "finished_at": "",
                "sort_ts": sort_ts,
            }
            row["progress_text"] = _format_task_summary("auto_trade", row)
            out.append(row)
        except Exception:
            continue
    return out


def _collect_unified_tasks(db: Session, per_type_limit: int = 30) -> list[dict]:
    """统一聚合 6 类任务（地图画 / 投影建造 / 仓库扫描 / 物流 / 自动交易 / 手动工作）。

    严格只读 + 批量预取（无 N+1）+ 全防御式（单表异常不影响其他类型）。
    """
    all_tasks: list[dict] = []

    # 预取 Bot 名称映射（单表轻量）
    bot_name_map: dict[str, str] = {}
    manual_bots: list[MccBotModel] = []
    try:
        bots = db.query(MccBotModel).all()
        for b in bots:
            if b.bot_id:
                bot_name_map[str(b.bot_id)] = str(b.name or b.bot_id)
                if getattr(b, "manual_working", False):
                    manual_bots.append(b)
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass

    # 1) 地图画建造（MapArtTask）
    try:
        ma_rows = (
            db.query(MapArtTask)
            .order_by(func.coalesce(MapArtTask.updated_at, MapArtTask.created_at).desc())
            .limit(per_type_limit)
            .all()
        )
        ma_assign_map: dict[str, list[dict]] = {}
        if ma_rows:
            ma_ids = [t.task_id for t in ma_rows]
            for a in (
                db.query(MapArtBotAssignment)
                .filter(MapArtBotAssignment.task_id.in_(ma_ids))
                .order_by(MapArtBotAssignment.id)
                .all()
            ):
                ma_assign_map.setdefault(a.task_id, []).append(
                    {
                        "bot_id": str(a.bot_id or ""),
                        "bot_name": str(a.bot_name or bot_name_map.get(a.bot_id, "") or a.bot_id or ""),
                        "state": str(a.state or ""),
                    }
                )
        for t in ma_rows:
            lp = _live_progress(t.task_id) if str(t.status or "").lower() == "running" else {}
            placed, total = _live_placed_total(lp, t)
            rate = _live_rate(lp)
            eta = _eta_seconds_with_live(lp, placed, total, rate)
            bots_list = ma_assign_map.get(t.task_id, [])
            bname = _first_bot_name_for_task(db, t.task_id, lp) if lp else (
                bots_list[0]["bot_name"] if bots_list else ""
            )
            status_val = str(t.status or "draft").lower()
            sort_iso, sort_ts = _pick_sort_time(
                status_val,
                started_at=t.started_at,
                updated_at=t.updated_at,
                finished_at=t.completed_at,
                created_at=t.created_at,
            )
            row = {
                "type": "map_art",
                "type_label": _TASK_TYPE_LABELS["map_art"],
                "id": str(t.task_id or ""),
                "name": str(t.name or t.task_id or "未命名地图画"),
                "status": status_val,
                "status_label": _UNIFIED_STATUS_LABELS.get(status_val, status_val),
                "percent": _percent(placed, total),
                "placed": placed,
                "total": total,
                "rate": rate,
                "eta_seconds": eta,
                "size_x": _as_int(t.projection_size_x),
                "size_y": 0,
                "size_z": _as_int(t.projection_size_z),
                "bots": bots_list,
                "bot_name": bname,
                "error_message": str(getattr(t, "error_message", "") or ""),
                "pause_reason": getattr(t, "pause_reason", None),
                "warehouse_id": "",
                "current_state": "",
                "loop_count": 0,
                "items_scanned": 0,
                "total_bought": 0,
                "total_dropped": 0,
                "updated_at": sort_iso,
                "finished_at": _iso(t.completed_at),
                "sort_ts": sort_ts,
            }
            row["progress_text"] = _format_task_summary("map_art", row)
            all_tasks.append(row)
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass

    # 2) 投影建造 2.0（ProjectionBuildTask）
    try:
        pb_rows = (
            db.query(ProjectionBuildTask)
            .order_by(func.coalesce(ProjectionBuildTask.updated_at, ProjectionBuildTask.created_at).desc())
            .limit(per_type_limit)
            .all()
        )
        for t in pb_rows:
            status_val = str(t.status or "draft").lower()
            placed = _as_int(t.placed_blocks, 0)
            total = _as_int(t.total_blocks, 0)
            bid = str(t.bot_id or "")
            bname = bot_name_map.get(bid, bid) if bid else ""
            sort_iso, sort_ts = _pick_sort_time(
                status_val,
                started_at=t.started_at,
                updated_at=t.updated_at,
                finished_at=t.completed_at,
                created_at=t.created_at,
            )
            row = {
                "type": "projection",
                "type_label": _TASK_TYPE_LABELS["projection"],
                "id": str(t.task_id or ""),
                "name": str(t.name or t.task_id or "未命名投影建造"),
                "status": status_val,
                "status_label": _UNIFIED_STATUS_LABELS.get(status_val, status_val),
                "percent": _percent(placed, total),
                "placed": placed,
                "total": total,
                "rate": 0.0,
                "eta_seconds": 0,
                "size_x": _as_int(t.size_x),
                "size_y": _as_int(t.size_y),
                "size_z": _as_int(t.size_z),
                "bots": [{"bot_id": bid, "bot_name": bname, "state": status_val}] if bid else [],
                "bot_name": bname,
                "error_message": str(t.error_message or ""),
                "pause_reason": None,
                "warehouse_id": "",
                "current_state": "",
                "loop_count": 0,
                "items_scanned": 0,
                "total_bought": 0,
                "total_dropped": 0,
                "updated_at": sort_iso,
                "finished_at": _iso(t.completed_at),
                "sort_ts": sort_ts,
            }
            row["progress_text"] = _format_task_summary("projection", row)
            all_tasks.append(row)
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass

    # 3) 仓库扫描队列（ScanQueueModel）
    try:
        sc_rows = (
            db.query(ScanQueueModel)
            .order_by(
                func.coalesce(ScanQueueModel.finished_at, ScanQueueModel.started_at, ScanQueueModel.created_at).desc()
            )
            .limit(per_type_limit)
            .all()
        )
        wh_names: dict[str, str] = {}
        if sc_rows:
            wh_ids = {s.warehouse_id for s in sc_rows if s.warehouse_id}
            if wh_ids:
                for w in (
                    db.query(WarehouseModel)
                    .filter(WarehouseModel.warehouse_id.in_(wh_ids))
                    .all()
                ):
                    wh_names[str(w.warehouse_id)] = str(w.name or w.warehouse_id)
        for s in sc_rows:
            status_val = str(s.status or "pending").lower()
            bid = str(s.bot_id or "")
            bname = bot_name_map.get(bid, bid) if bid else ""
            wid = str(s.warehouse_id or "")
            wname = wh_names.get(wid, wid) if wid else "未知仓库"
            placed = _as_int(s.scanned_containers, 0)
            total = _as_int(s.total_containers, 0)
            # ScanQueueModel.progress 与 ScanStatusModel.progress 均直接存百分数 0.0~100.0
            raw_prog = _as_float(s.progress, 0.0)
            pct = round(max(0.0, min(100.0, raw_prog)), 1)
            if total > 0 and pct <= 0.0 and placed > 0:
                pct = _percent(placed, total)
            sort_iso, sort_ts = _pick_sort_time(
                status_val,
                started_at=s.started_at,
                finished_at=s.finished_at,
                created_at=s.created_at,
            )
            row = {
                "type": "scan",
                "type_label": _TASK_TYPE_LABELS["scan"],
                "id": str(s.queue_id or ""),
                "name": f"扫描 · {wname}",
                "status": status_val,
                "status_label": _UNIFIED_STATUS_LABELS.get(status_val, status_val),
                "percent": max(0.0, min(100.0, pct)),
                "placed": placed,
                "total": total,
                "rate": 0.0,
                "eta_seconds": 0,
                "size_x": 0,
                "size_y": 0,
                "size_z": 0,
                "bots": [{"bot_id": bid, "bot_name": bname, "state": status_val}] if bid else [],
                "bot_name": bname,
                "error_message": str(s.error or ""),
                "pause_reason": None,
                "warehouse_id": wid,
                "current_state": "",
                "loop_count": 0,
                "items_scanned": _as_int(s.items_scanned, 0),
                "total_bought": 0,
                "total_dropped": 0,
                "updated_at": sort_iso,
                "finished_at": _iso(s.finished_at),
                "sort_ts": sort_ts,
            }
            row["progress_text"] = _format_task_summary("scan", row)
            all_tasks.append(row)
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass

    # 4) 物流任务运行记录（LogisticsTaskRunModel）
    try:
        lg_rows = (
            db.query(LogisticsTaskRunModel)
            .order_by(
                func.coalesce(LogisticsTaskRunModel.finished_at, LogisticsTaskRunModel.started_at).desc()
            )
            .limit(per_type_limit)
            .all()
        )
        tpl_names: dict[str, str] = {}
        if lg_rows:
            tpl_ids = {r.template_id for r in lg_rows if r.template_id}
            if tpl_ids:
                for tpl in (
                    db.query(LogisticsTaskTemplateModel)
                    .filter(LogisticsTaskTemplateModel.template_id.in_(tpl_ids))
                    .all()
                ):
                    tpl_names[str(tpl.template_id)] = str(tpl.name or tpl.template_id)
        for r in lg_rows:
            status_val = str(r.status or "pending").lower()
            bid = str(r.bot_id or "")
            bname = bot_name_map.get(bid, bid) if bid else ""
            raw_prog = _as_float(r.progress, 0.0)
            pct = round(raw_prog * 100.0 if raw_prog <= 1.0 else raw_prog, 1)
            sort_iso, sort_ts = _pick_sort_time(
                status_val,
                started_at=r.started_at,
                finished_at=r.finished_at,
            )
            row = {
                "type": "logistics",
                "type_label": _TASK_TYPE_LABELS["logistics"],
                "id": str(r.run_id or ""),
                "name": tpl_names.get(str(r.template_id or ""), "") or "未命名物流任务",
                "status": status_val,
                "status_label": _UNIFIED_STATUS_LABELS.get(status_val, status_val),
                "percent": max(0.0, min(100.0, pct)),
                "placed": 0,
                "total": 0,
                "rate": 0.0,
                "eta_seconds": 0,
                "size_x": 0,
                "size_y": 0,
                "size_z": 0,
                "bots": [{"bot_id": bid, "bot_name": bname, "state": str(r.current_state or "")}] if bid else [],
                "bot_name": bname,
                "error_message": str(r.error_message or ""),
                "pause_reason": None,
                "warehouse_id": "",
                "current_state": str(r.current_state or ""),
                "loop_count": _as_int(r.loop_count, 0),
                "items_scanned": 0,
                "total_bought": 0,
                "total_dropped": 0,
                "updated_at": sort_iso,
                "finished_at": _iso(r.finished_at),
                "sort_ts": sort_ts,
            }
            row["progress_text"] = _format_task_summary("logistics", row)
            all_tasks.append(row)
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass

    # 5) 村民自动交易运行中 Bot（纯内存）
    all_tasks.extend(_collect_auto_trade_tasks(bot_name_map))

    # 6) 手动标记「工作中」的 Bot
    for b in manual_bots:
        bid = str(b.bot_id or "")
        bname = bot_name_map.get(bid, bid)
        work_name = str(getattr(b, "manual_task_name", "") or "").strip() or "手动工作"
        sort_iso, sort_ts = _pick_sort_time("running", updated_at=b.last_seen, created_at=b.created_at)
        row = {
            "type": "manual",
            "type_label": _TASK_TYPE_LABELS["manual"],
            "id": f"manual:{bid}",
            "name": work_name,
            "status": "running",
            "status_label": "工作中",
            "percent": 0.0,
            "placed": 0,
            "total": 0,
            "rate": 0.0,
            "eta_seconds": 0,
            "size_x": 0,
            "size_y": 0,
            "size_z": 0,
            "bots": [{"bot_id": bid, "bot_name": bname, "state": "manual"}],
            "bot_name": bname,
            "error_message": "",
            "pause_reason": None,
            "warehouse_id": "",
            "current_state": "",
            "loop_count": 0,
            "items_scanned": 0,
            "total_bought": 0,
            "total_dropped": 0,
            "updated_at": sort_iso,
            "finished_at": "",
            "sort_ts": sort_ts,
        }
        row["progress_text"] = _format_task_summary("manual", row)
        all_tasks.append(row)

    # 统一排序：运行中 > 暂停/排队 > 已完成/失败/停止 > 草稿；同级按活跃/完成时间倒序
    all_tasks.sort(key=lambda r: (_task_status_priority(r["status"]), -_as_float(r.get("sort_ts"), 0.0)))
    return all_tasks


def _unified_task_to_hero(task: dict) -> dict:
    """将统一任务字典转换为 /home/summary 的 current_task 结构（完全向后兼容）。"""
    return {
        "task_id": task.get("id", ""),
        "name": task.get("name", ""),
        "status": task.get("status", ""),
        "percent": _as_float(task.get("percent"), 0.0),
        "placed": _as_int(task.get("placed"), 0),
        "total": _as_int(task.get("total"), 0),
        "rate": _as_float(task.get("rate"), 0.0),
        "eta_seconds": _as_int(task.get("eta_seconds"), 0),
        "size_x": _as_int(task.get("size_x"), 0),
        "size_z": _as_int(task.get("size_z"), 0),
        "bot_name": task.get("bot_name", ""),
        # 尾部追加字段（旧版 APK 忽略未知键，新版用于全类型 Hero 卡渲染与直达跳转）
        "task_type": task.get("type", "map_art"),
        "type_label": task.get("type_label", _TASK_TYPE_LABELS.get(task.get("type", ""), "任务")),
        "status_label": task.get("status_label", ""),
        "size_y": _as_int(task.get("size_y"), 0),
        "progress_text": task.get("progress_text", ""),
        "updated_at": task.get("updated_at", ""),
        "finished_at": task.get("finished_at", ""),
        "warehouse_id": task.get("warehouse_id", ""),
        "error_message": task.get("error_message", ""),
    }


def _pick_current_unified_task(tasks: list[dict]) -> Optional[dict]:
    """选取主页 Hero 主卡任务：
    1. 有 running 任务 → 取最新运行中的一条；
    2. 无 running → 在已完成/已暂停/排队/失败/已停止任务中，按业务时间倒序取最新一条
       （修复旧实现排除 completed 导致始终卡在历史失败任务的 bug）；
    3. 只有草稿 → 返回最新一条草稿。
    """
    if not tasks:
        return None
    running = [t for t in tasks if _task_status_bucket(t.get("status", "")) == "running"]
    if running:
        running.sort(key=lambda r: -_as_float(r.get("sort_ts"), 0.0))
        return running[0]
    non_draft = [t for t in tasks if _task_status_bucket(t.get("status", "")) != "draft"]
    if non_draft:
        non_draft.sort(key=lambda r: -_as_float(r.get("sort_ts"), 0.0))
        return non_draft[0]
    return tasks[0]


def _home_quick(db: Session, tasks: Optional[list[dict]] = None) -> dict:
    task_list = tasks if tasks is not None else []
    map_art_running = sum(
        1 for t in task_list
        if t.get("type") == "map_art" and _task_status_bucket(t.get("status", "")) == "running"
    )
    if tasks is None:
        map_art_running = _scalar_int(
            db,
            db.query(func.count(MapArtTask.task_id)).filter(MapArtTask.status == "running"),
        )
    projection_running = sum(
        1 for t in task_list
        if t.get("type") == "projection" and _task_status_bucket(t.get("status", "")) == "running"
    )
    scan_running = sum(
        1 for t in task_list
        if t.get("type") == "scan" and _task_status_bucket(t.get("status", "")) == "running"
    )
    logistics_running = sum(
        1 for t in task_list
        if t.get("type") == "logistics" and _task_status_bucket(t.get("status", "")) == "running"
    )
    auto_trade_running = sum(
        1 for t in task_list
        if t.get("type") == "auto_trade" and _task_status_bucket(t.get("status", "")) == "running"
    )
    manual_running = sum(
        1 for t in task_list
        if t.get("type") == "manual" and _task_status_bucket(t.get("status", "")) == "running"
    )
    total_running = (
        map_art_running
        + projection_running
        + scan_running
        + logistics_running
        + auto_trade_running
        + manual_running
    )
    return {
        "mf_bots": _instance_counts(db, "mineflayer"),
        "mcc_instances": _instance_counts(db, "mcc"),
        "rust_bots": _instance_counts(db, "rust_afk"),
        "dispatch_queue": _scalar_int(
            db,
            db.query(func.count(DispatchTaskQueue.id)).filter(
                DispatchTaskQueue.status == "queued"
            ),
        ),
        "map_art_running": map_art_running,
        # 尾部追加跨类型运行计数
        "projection_running": projection_running,
        "scan_running": scan_running,
        "logistics_running": logistics_running,
        "auto_trade_running": auto_trade_running,
        "manual_running": manual_running,
        "total_running": total_running,
    }


def _first_bot_name_for_task(db: Session, task_id: str, lp: dict) -> str:
    """当前任务的第一个 bot 名：先看 live_progress 的 bots，再看 DB assignment。"""
    try:
        for b in _blank_dicts_guard(lp.get("bots")):
            if isinstance(b, dict):
                name = b.get("bot_name") or b.get("name") or b.get("bot_id")
                if name:
                    return str(name)
    except Exception:
        pass
    try:
        row = (
            db.query(MapArtBotAssignment)
            .filter(MapArtBotAssignment.task_id == task_id)
            .order_by(MapArtBotAssignment.id)
            .first()
        )
        if row is not None:
            return str(row.bot_name or row.bot_id or "")
    except Exception:
        pass
    return ""


def _pick_current_map_art_task(db: Session) -> Optional[MapArtTask]:
    """保留供单测与兼容引用：优先 running；否则按活跃/完成时间取最新一条（包含 completed）。"""
    try:
        order = (
            func.coalesce(MapArtTask.completed_at, MapArtTask.updated_at, MapArtTask.created_at).desc(),
        )
        task = (
            db.query(MapArtTask)
            .filter(MapArtTask.status == "running")
            .order_by(func.coalesce(MapArtTask.updated_at, MapArtTask.created_at).desc())
            .first()
        )
        if task is not None:
            return task
        return db.query(MapArtTask).order_by(*order).first()
    except Exception:
        return None


def _current_task_payload(db: Session, tasks: Optional[list[dict]] = None) -> Optional[dict]:
    if tasks is not None:
        picked = _pick_current_unified_task(tasks)
        return _unified_task_to_hero(picked) if picked is not None else None
    unified = _collect_unified_tasks(db, per_type_limit=15)
    picked = _pick_current_unified_task(unified)
    return _unified_task_to_hero(picked) if picked is not None else None


def _activity_text(name: str, status: str, bot_name: str, task_type: str = "map_art") -> str:
    """用任务类型 / name / status 拼一条最近动态文案。"""
    status = (status or "").lower()
    prefix = f"{bot_name} " if bot_name else ""
    label = _TASK_TYPE_LABELS.get(task_type, "任务")
    if task_type == "scan":
        # scan 的 name 已经带「扫描 · 仓库名」前缀，避免重复
        title = name if name.startswith("扫描") else f"「{name}」仓库扫描"
    elif task_type == "auto_trade":
        return f"{prefix}{name}运行中"
    elif task_type == "manual":
        return f"{prefix}手动工作：{name}"
    else:
        title = f"「{name}」{label}"

    if status in ("running", "scanning"):
        return f"{prefix}正在执行{title}"
    if status in ("completed", "finished"):
        return f"{title}已完成"
    if status == "failed":
        return f"{title}失败"
    if status in ("cancelled", "canceled"):
        return f"{title}已取消"
    if status == "stopped":
        return f"{title}已停止"
    if status == "paused":
        return f"{title}已暂停"
    if status in ("pending", "queued"):
        return f"{title}排队中"
    if status == "draft":
        return f"{title}已创建"
    return f"{title}状态：{status or '未知'}"


def _recent_activity(db: Session, tasks: Optional[list[dict]] = None) -> list[dict]:
    """最近 10 条跨类型动态（按活跃/完成时间倒序）。"""
    source = tasks if tasks is not None else _collect_unified_tasks(db, per_type_limit=15)
    if not source:
        return []
    ordered = sorted(source, key=lambda r: -_as_float(r.get("sort_ts"), 0.0))[:10]
    out: list[dict] = []
    for t in ordered:
        try:
            task_type = str(t.get("type") or "map_art")
            out.append(
                {
                    "kind": task_type,
                    "text": _activity_text(
                        str(t.get("name") or t.get("id") or ""),
                        str(t.get("status") or ""),
                        str(t.get("bot_name") or ""),
                        task_type,
                    ),
                    "time": str(t.get("updated_at") or ""),
                    # 尾部追加：供 App 点击活动直接跳详情
                    "target_id": str(t.get("warehouse_id") if task_type == "scan" and t.get("warehouse_id") else (t.get("id") or "")),
                    "status": str(t.get("status") or ""),
                }
            )
        except Exception:
            continue
    return out


@router.get("/home/summary")
def get_home_summary(db: Session = Depends(get_db), _user=Depends(require_admin)):
    """主页一屏：stats + current_task（全类型统一选取）+ active_tasks + quick + recent_activity。"""
    try:
        unified_tasks = _collect_unified_tasks(db, per_type_limit=20)
        current_task = _current_task_payload(db, unified_tasks)
        active_tasks = [
            _unified_task_to_hero(t)
            for t in unified_tasks
            if _task_status_bucket(t.get("status", "")) == "running"
        ][:6]
        paused_or_queued = sum(
            1 for t in unified_tasks
            if _task_status_bucket(t.get("status", "")) in ("paused", "queued")
        )
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "stats": _home_stats(db),
            "current_task": current_task,
            "active_tasks": active_tasks,
            "paused_or_queued_count": paused_or_queued,
            "quick": _home_quick(db, unified_tasks),
            "recent_activity": _recent_activity(db, unified_tasks),
        }
    except Exception as exc:  # 兜底：空库 / 缺表也绝不 500
        logger.debug("home summary fallback: %s", exc)
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "stats": {
                "online_bots": 0,
                "total_bots": 0,
                "online_players": 0,
                "warehouses": 0,
                "total_items": 0,
            },
            "current_task": None,
            "active_tasks": [],
            "paused_or_queued_count": 0,
            "quick": {
                "mf_bots": {"online": 0, "total": 0},
                "mcc_instances": {"online": 0, "total": 0},
                "dispatch_queue": 0,
                "map_art_running": 0,
                "projection_running": 0,
                "scan_running": 0,
                "logistics_running": 0,
                "auto_trade_running": 0,
                "manual_running": 0,
                "total_running": 0,
            },
            "recent_activity": [],
        }


@router.get("/tasks/overview")
def get_app_tasks_overview(
    task_type: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 80,
    db: Session = Depends(get_db),
    _user=Depends(require_admin),
):
    """App 统一任务中心只读聚合接口：地图画 + 投影建造 + 仓库扫描 + 物流 + 自动交易 + 手动工作。"""
    try:
        limit_n = max(1, min(200, int(limit)))
    except Exception:
        limit_n = 80
    try:
        tasks = _collect_unified_tasks(db, per_type_limit=40)
    except Exception as exc:
        logger.debug("app tasks overview fallback: %s", exc)
        tasks = []

    by_type: dict[str, int] = {}
    stats = {"total": len(tasks), "running": 0, "paused": 0, "queued": 0, "completed": 0, "failed": 0, "by_type": by_type}
    for t in tasks:
        tp = str(t.get("type") or "")
        by_type[tp] = by_type.get(tp, 0) + 1
        bucket = _task_status_bucket(t.get("status", ""))
        if bucket in stats:
            stats[bucket] += 1

    filtered = tasks
    if task_type and task_type.strip().lower() not in ("", "all"):
        want_type = task_type.strip().lower()
        filtered = [t for t in filtered if str(t.get("type") or "").lower() == want_type]
    if status and status.strip().lower() not in ("", "all"):
        want_status = status.strip().lower()
        filtered = [t for t in filtered if _task_status_bucket(t.get("status", "")) == want_status]

    # 对外输出剔除内部排序辅助字段 sort_ts，保持契约简洁
    public_tasks = []
    for t in filtered[:limit_n]:
        item = {k: v for k, v in t.items() if k != "sort_ts"}
        public_tasks.append(item)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stats": stats,
        "tasks": public_tasks,
        "total": len(filtered),
    }


# ──────────────────────────────────────────────
# 1.2 GET /api/app/mf-bots · GET /api/app/mcc-instances
# ──────────────────────────────────────────────

def _load_snapshot_map(db: Session) -> dict:
    """bot_id → bot_status_store 快照（list_snapshots 的契约形状）；异常 → {}。"""
    try:
        from vmtools_next.core import bot_status_store

        snaps = bot_status_store.list_snapshots(db) or []
        return {str(s.get("bot_id")): s for s in snaps if isinstance(s, dict) and s.get("bot_id")}
    except Exception:
        return {}


def _load_bot_map(db: Session) -> dict:
    """bot_id → MccBotModel 行；异常 → {}。"""
    try:
        return {str(b.bot_id): b for b in db.query(MccBotModel).all()}
    except Exception:
        return {}


def _parse_location(raw: Any) -> Optional[dict]:
    """current_location（JSON 字符串）→ {"x","y","z"}；解析失败 → None。"""
    try:
        if raw is None:
            return None
        data = raw if isinstance(raw, dict) else json.loads(raw)
        if isinstance(data, dict) and any(k in data for k in ("x", "y", "z")):
            return {"x": data.get("x"), "y": data.get("y"), "z": data.get("z")}
    except Exception:
        pass
    return None


def _active_assignment_task_map(db: Session) -> dict[str, dict]:
    """bot_id → 当前地图画 assignment 的 task 摘要 {task_id,name,progress}。"""
    out: dict[str, dict] = {}
    try:
        rows = (
            db.query(MapArtBotAssignment, MapArtTask)
            .join(MapArtTask, MapArtTask.task_id == MapArtBotAssignment.task_id)
            .filter(MapArtTask.status.notin_(["completed", "failed", "cancelled"]))
            .order_by(MapArtTask.updated_at.desc(), MapArtTask.created_at.desc())
            .all()
        )
        for ba, task in rows:
            if ba.bot_id in out:
                continue
            out[ba.bot_id] = {
                "task_id": task.task_id,
                "name": task.name or "",
                "progress": _percent(task.placed_blocks, task.total_blocks),
            }
    except Exception:
        return {}
    return out


def _instance_task_for_bot(task_map: dict, instance: MccInstanceModel) -> Optional[dict]:
    for key in (instance.bot_id, instance.slug, instance.mc_username):
        if key and str(key) in task_map:
            return task_map[str(key)]
    return None


def _snapshot_inventory_items(snapshot: Optional[dict]) -> list[dict]:
    """快照 inventory → 只含 {item,count} 两项的列表（多余字段绝不出）。"""
    if not isinstance(snapshot, dict):
        return []
    raw = snapshot.get("inventory")
    if isinstance(raw, dict):
        raw = [{"item": k, "count": v} for k, v in raw.items()]
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[dict] = []
    for it in raw:
        try:
            if not isinstance(it, dict):
                continue
            name = it.get("item") or it.get("name") or it.get("type") or it.get("id") or ""
            count = _as_int(it.get("count", it.get("amount", 0)), 0)
            if name and count > 0:
                out.append({"item": str(name), "count": count})
        except Exception:
            continue
    return out


def _instance_item(
    instance: MccInstanceModel,
    snapshot: Optional[dict],
    bot: Optional[MccBotModel],
    task: Optional[dict],
) -> dict:
    """单个 MccInstanceModel → App 列表项（严格字段白名单，绝不带 secret）。"""
    # 在线状态：若实例进程本身明确已停止/异常，绝不允许残留快照或跨实例旧记录把它标成在线
    inst_status = str(instance.status or "").lower()
    if inst_status in ("stopped", "error", "crashed"):
        online = False
    elif snapshot is not None:
        online = bool(snapshot.get("online"))
    elif bot is not None:
        online = (bot.status == "online")
    else:
        online = (inst_status == "running")

    health = None
    food = None
    position: Optional[dict] = None
    inventory_used: Optional[int] = None
    inventory_total: Optional[int] = None

    if snapshot is not None:
        health = snapshot.get("health")
        food = snapshot.get("food")
        pos = snapshot.get("position")
        if isinstance(pos, dict):
            position = {"x": pos.get("x"), "y": pos.get("y"), "z": pos.get("z")}
        inv = snapshot.get("inventory")
        if isinstance(inv, list):
            inventory_used = sum(
                1 for it in inv if isinstance(it, dict) and (it.get("count") is None or _as_int(it.get("count")) > 0)
            )
            inventory_total = _INVENTORY_TOTAL
    if health is None and bot is not None:
        health = bot.current_health
    if food is None and bot is not None:
        food = bot.current_food
    if position is None and bot is not None:
        position = _parse_location(bot.current_location)
    if position is None:
        position = {"x": None, "y": None, "z": None}

    host = (instance.mc_server_host or "").strip()
    port = instance.mc_server_port if instance.mc_server_port is not None else 25565
    server = f"{host}:{port}" if host else ""

    snap_dict = snapshot if isinstance(snapshot, dict) else {}
    try:
        pid_val = int(instance.pid) if instance.pid is not None else None
    except Exception:
        pid_val = None

    return {
        "instance_id": instance.instance_id,
        "slug": instance.slug or "",
        "display_name": instance.display_name or instance.slug or "",
        "bot_engine": instance.bot_engine or "mcc",
        "status": instance.status or "",
        "online": bool(online),
        "mc_username": instance.mc_username or "",
        "server": server,
        "mc_version": instance.mc_version or "",
        "task": task,
        "inventory_used": inventory_used,
        "inventory_total": inventory_total,
        "health": health,
        "food": food,
        "position": position,
        "latency_ms": snapshot.get("latency_ms") if isinstance(snapshot, dict) else None,
        # ── v0.2.0 新增（只增不改既有字段） ──
        "auto_reconnect": bool(getattr(instance, "auto_reconnect", False)),
        "action": str(snap_dict.get("action") or ""),
        "dimension": str(snap_dict.get("dimension") or ""),
        "region_label": str(snap_dict.get("region_label") or ""),
        "inventory_items": _snapshot_inventory_items(snapshot),
        "last_started_at": _iso(getattr(instance, "last_started_at", None)),
        "last_stopped_at": _iso(getattr(instance, "last_stopped_at", None)),
        "last_heartbeat_at": _iso(getattr(instance, "last_heartbeat_at", None)),
        "pid": pid_val,
        # ── v0.3.0 新增（只增不改既有字段）：Bot 管理全量移植 ──
        "bot_id": str(instance.bot_id or ""),
        "mcp_port": int(getattr(instance, "mcp_port", 0) or 0),
        "mc_server_host": host,
        "mc_server_port": int(port),
        "account_profile_id": str(instance.account_profile_id or ""),
        "binary_mode": str(instance.binary_mode or ""),
    }


def _instance_summary(items: list[dict]) -> dict:
    """summary 四计数：total = online + offline + error。"""
    total = len(items)
    online = sum(1 for i in items if i.get("online"))
    error = sum(
        1
        for i in items
        if not i.get("online") and str(i.get("status") or "").lower() in ("error", "crashed")
    )
    offline = max(0, total - online - error)
    return {"total": total, "online": online, "offline": offline, "error": error}


def _instance_list_response(db: Session, engine: str) -> dict:
    try:
        instances = (
            db.query(MccInstanceModel)
            .filter(
                MccInstanceModel.deleted_at.is_(None),
                MccInstanceModel.bot_engine == engine,
            )
            .all()
        )
        instances = sorted(
            instances,
            key=lambda i: ((i.display_name or i.slug or ""), (i.slug or "")),
        )
    except Exception:
        instances = []

    snap_map = _load_snapshot_map(db)
    bot_map = _load_bot_map(db)
    task_map = _active_assignment_task_map(db)

    items: list[dict] = []
    for inst in instances:
        try:
            snapshot = snap_map.get(str(inst.bot_id)) if inst.bot_id else None
            bot = bot_map.get(str(inst.bot_id)) if inst.bot_id else None
            # 修复跨引擎同账号状态误串：实例已显式设置 bot_id 时绝不回退按 mc_username 匹配
            # （例如 rust-001 与 mf-001 共用同一邮箱，否则 rust-001 会误显示 mf-001 的在线/血食状态）。
            if bot is None and not inst.bot_id and inst.mc_username:
                bot = next((b for b in bot_map.values() if b.mc_username == inst.mc_username), None)
            task = _instance_task_for_bot(task_map, inst)
            items.append(_instance_item(inst, snapshot, bot, task))
        except Exception:
            continue
    return {"summary": _instance_summary(items), "items": items}


@router.get("/mf-bots")
def get_mf_bots(db: Session = Depends(get_db), _user=Depends(require_admin)):
    """MF Bot 管理：只列 bot_engine == mineflayer 的实例（deleted_at IS NULL）。"""
    return _instance_list_response(db, "mineflayer")


@router.get("/mcc-instances")
def get_mcc_instances(db: Session = Depends(get_db), _user=Depends(require_admin)):
    """MCC 管理：只列 bot_engine == mcc 的实例（与 mf-bots 同结构）。"""
    return _instance_list_response(db, "mcc")


@router.get("/rust-bots")
def get_rust_bots(db: Session = Depends(get_db), _user=Depends(require_admin)):
    """Rust 挂机 Bot 管理：只列 bot_engine == rust_afk 的实例（与 mf-bots 同结构）。"""
    return _instance_list_response(db, "rust_afk")


@router.get("/full-bots")
def get_full_bots(db: Session = Depends(get_db), _user=Depends(require_admin)):
    """全功能 Bot 聚合：同时返回 mineflayer 与 rust_afk 引擎实例，供八大功能模块统一选择。"""
    mf = _instance_list_response(db, "mineflayer").get("items", [])
    rust = _instance_list_response(db, "rust_afk").get("items", [])
    items = sorted(
        [*mf, *rust],
        key=lambda x: (
            0 if str(x.get("bot_engine") or "") == "mineflayer" else 1,
            str(x.get("display_name") or x.get("slug") or x.get("bot_id") or ""),
        ),
    )
    return {"summary": _instance_summary(items), "items": items}


@router.get("/running-bots")
def get_running_bots(db: Session = Depends(get_db), _user=Depends(require_admin)):
    """跨所有引擎（mineflayer / mcc / rust_afk）聚合，只返回当前正在运行/启动中的 Bot。"""
    try:
        instances = (
            db.query(MccInstanceModel)
            .filter(
                MccInstanceModel.deleted_at.is_(None),
                MccInstanceModel.status.in_(("running", "starting")),
            )
            .all()
        )
        instances = sorted(
            instances,
            key=lambda i: (str(i.bot_engine or ""), (i.display_name or i.slug or ""), (i.slug or "")),
        )
    except Exception:
        instances = []

    snap_map = _load_snapshot_map(db)
    bot_map = _load_bot_map(db)
    task_map = _active_assignment_task_map(db)

    items: list[dict] = []
    for inst in instances:
        try:
            snapshot = snap_map.get(str(inst.bot_id)) if inst.bot_id else None
            bot = bot_map.get(str(inst.bot_id)) if inst.bot_id else None
            # 修复跨引擎同账号状态误串：实例已显式设置 bot_id 时绝不回退按 mc_username 匹配
            # （例如 rust-001 与 mf-001 共用同一邮箱，否则 rust-001 会误显示 mf-001 的在线/血食状态）。
            if bot is None and not inst.bot_id and inst.mc_username:
                bot = next((b for b in bot_map.values() if b.mc_username == inst.mc_username), None)
            task = _instance_task_for_bot(task_map, inst)
            items.append(_instance_item(inst, snapshot, bot, task))
        except Exception:
            continue
    return {"summary": _instance_summary(items), "items": items}


def _instance_detail_response(db: Session, engine: str, instance_id: str) -> dict:
    """单实例详情：复用列表响应后按 instance_id 过滤；找不到 → 404。"""
    data = _instance_list_response(db, engine)
    for item in data.get("items", []):
        try:
            if str(item.get("instance_id") or "") == str(instance_id):
                return item
        except Exception:
            continue
    raise HTTPException(status_code=404, detail="实例不存在")


@router.get("/mf-bots/{instance_id}")
def get_mf_bot_detail(
    instance_id: str, db: Session = Depends(get_db), _user=Depends(require_admin)
):
    """MF Bot 单实例详情（结构同列表 item）。"""
    return _instance_detail_response(db, "mineflayer", instance_id)


@router.get("/mcc-instances/{instance_id}")
def get_mcc_instance_detail(
    instance_id: str, db: Session = Depends(get_db), _user=Depends(require_admin)
):
    """MCC 单实例详情（结构同列表 item）。"""
    return _instance_detail_response(db, "mcc", instance_id)


@router.get("/rust-bots/{instance_id}")
def get_rust_bot_detail(
    instance_id: str, db: Session = Depends(get_db), _user=Depends(require_admin)
):
    """Rust 挂机 Bot 单实例详情（结构同列表 item）。"""
    return _instance_detail_response(db, "rust_afk", instance_id)


# ──────────────────────────────────────────────
# 1.2b GET /api/app/{mf-bots|mcc-instances}/{instance_id}/avatar — 皮肤站头像（v0.2.0）
# ──────────────────────────────────────────────

_AVATAR_CACHE: dict[str, tuple[float, Optional[bytes]]] = {}
_AVATAR_CACHE_TTL = 3600.0
_AVATAR_NEGATIVE_TTL = 60.0
_AVATAR_LOCK = threading.Lock()
_AVATAR_TIMEOUT = 10.0
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_AVATAR_USER_AGENT = "Mozilla/5.0"


def clear_avatar_cache() -> None:
    """清空头像缓存（测试用）。"""
    try:
        with _AVATAR_LOCK:
            _AVATAR_CACHE.clear()
    except Exception:
        pass


def _avatar_cache_get(instance_id: str) -> tuple[bool, Optional[bytes]]:
    """→ (是否命中, 命中值)；命中值 None 表示负缓存命中（失败尚未过期）。"""
    now = time.time()
    try:
        with _AVATAR_LOCK:
            hit = _AVATAR_CACHE.get(str(instance_id))
            if hit is None:
                return False, None
            if hit[0] > now:
                return True, hit[1]
            _AVATAR_CACHE.pop(str(instance_id), None)
    except Exception:
        pass
    return False, None


def _avatar_cache_set(instance_id: str, data: Optional[bytes]) -> None:
    ttl = _AVATAR_CACHE_TTL if data else _AVATAR_NEGATIVE_TTL
    try:
        with _AVATAR_LOCK:
            _AVATAR_CACHE[str(instance_id)] = (time.time() + ttl, data)
    except Exception:
        pass


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    )


def _encode_png_rgba(width: int, height: int, rgbs: bytes | bytearray) -> bytes:
    """RGBA 像素（width*height*4）→ 标准 PNG 字节（filter 0，zlib 压缩）。"""
    w = int(width)
    h = int(height)
    raw = bytearray()
    stride = w * 4
    for y in range(h):
        raw.append(0)  # filter type 0 (None)
        raw.extend(rgbs[y * stride:(y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return (
        _PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _png_chunk(b"IEND", b"")
    )


def _paeth(a: int, b: int, c: int) -> int:
    """PNG Paeth 预测（RFC 2083）。"""
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _decode_png_rgba(png: bytes) -> tuple[int, int, bytes]:
    """纯标准库解 PNG（8bit、非隔行的 0/2/3/4/6 色彩类型）→ (w, h, RGBA bytes)。

    只用于头像裁剪，不做完整校验；任何不支持/损坏的输入直接抛 ValueError。
    """
    if not isinstance(png, (bytes, bytearray)) or png[:8] != _PNG_SIGNATURE:
        raise ValueError("不是 PNG")
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    idat = bytearray()
    palette = b""
    trns = b""
    while pos + 8 <= len(png):
        length = struct.unpack(">I", png[pos:pos + 4])[0]
        ctype = png[pos + 4:pos + 8]
        cdata = png[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            if len(cdata) < 13:
                raise ValueError("IHDR 太短")
            width, height, bit_depth, color_type, _comp, _flt, interlace = struct.unpack(
                ">IIBBBBB", cdata[:13]
            )
        elif ctype == b"IDAT":
            idat.extend(cdata)
        elif ctype == b"PLTE":
            palette = cdata
        elif ctype == b"tRNS":
            trns = cdata
        elif ctype == b"IEND":
            break
    if not width or not height or color_type is None or bit_depth is None:
        raise ValueError("缺 IHDR")
    if width > 256 or height > 256:
        raise ValueError("PNG 尺寸过大")
    if bit_depth != 8 or interlace != 0:
        raise ValueError("仅支持 8bit 非隔行 PNG")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
    if channels is None:
        raise ValueError("不支持的色彩类型")
    stride = width * channels
    expected_raw = (stride + 1) * height
    decomp = zlib.decompressobj()
    raw = decomp.decompress(bytes(idat), expected_raw + 1)
    if len(raw) > expected_raw or len(raw) < expected_raw:
        raise ValueError("IDAT 长度异常或解压超限")

    rows: list[bytearray] = []
    prev = bytearray(stride)
    off = 0
    for _y in range(height):
        ft = raw[off]
        off += 1
        cur = bytearray(raw[off:off + stride])
        off += stride
        if ft == 1:
            for x in range(channels, stride):
                cur[x] = (cur[x] + cur[x - channels]) & 0xFF
        elif ft == 2:
            for x in range(stride):
                cur[x] = (cur[x] + prev[x]) & 0xFF
        elif ft == 3:
            for x in range(stride):
                left = cur[x - channels] if x >= channels else 0
                cur[x] = (cur[x] + ((left + prev[x]) >> 1)) & 0xFF
        elif ft == 4:
            for x in range(stride):
                left = cur[x - channels] if x >= channels else 0
                up = prev[x]
                ul = prev[x - channels] if x >= channels else 0
                cur[x] = (cur[x] + _paeth(left, up, ul)) & 0xFF
        elif ft != 0:
            raise ValueError("未知 PNG filter")
        rows.append(cur)
        prev = cur

    out = bytearray(width * height * 4)
    for y in range(height):
        row = rows[y]
        for x in range(width):
            di = (y * width + x) * 4
            if color_type == 6:
                out[di:di + 4] = row[x * 4:x * 4 + 4]
            elif color_type == 2:
                out[di] = row[x * 3]
                out[di + 1] = row[x * 3 + 1]
                out[di + 2] = row[x * 3 + 2]
                out[di + 3] = 255
            elif color_type == 0:
                v = row[x]
                out[di] = out[di + 1] = out[di + 2] = v
                out[di + 3] = 255
            elif color_type == 4:
                v = row[x * 2]
                out[di] = out[di + 1] = out[di + 2] = v
                out[di + 3] = row[x * 2 + 1]
            elif color_type == 3:
                idx = row[x] * 3
                out[di] = palette[idx] if idx + 2 < len(palette) else 0
                out[di + 1] = palette[idx + 1] if idx + 1 < len(palette) else 0
                out[di + 2] = palette[idx + 2] if idx + 2 < len(palette) else 0
                out[di + 3] = trns[row[x]] if row[x] < len(trns) else 255
    return width, height, bytes(out)


def _avatar_from_skin_png(skin_png: bytes) -> bytes:
    """皮肤 PNG → 头部正面 8×8 (x=8..15, y=8..15) 裁出并放大 8 倍到 64×64 PNG。"""
    w, h, pixels = _decode_png_rgba(skin_png)
    if w < 16 or h < 16:
        raise ValueError("皮肤图太小")
    out = bytearray(64 * 64 * 4)
    for dy in range(64):
        sy = 8 + dy // 8
        for dx in range(64):
            sx = 8 + dx // 8
            si = (sy * w + sx) * 4
            di = (dy * 64 + dx) * 4
            out[di:di + 4] = pixels[si:si + 4]
    return _encode_png_rgba(64, 64, out)


def _avatar_auth_base(profile: MccAccountProfileModel) -> str:
    """拼 Yggdrasil API base：auth_server_url + auth_api_path（与 mineflayer 启动逻辑一致）。"""
    try:
        base = str(getattr(profile, "auth_server_url", "") or "").strip().rstrip("/")
        api_path = str(getattr(profile, "auth_api_path", "") or "").strip()
        if api_path and base and not base.endswith(api_path.rstrip("/")):
            base = base + "/" + api_path.strip("/")
        if not base:
            try:
                from vmtools_next.config import get_config

                base = str(getattr(get_config().mineflayer, "yggdrasil_auth_server_url", "") or "").strip().rstrip("/")
            except Exception:
                base = ""
        return base.rstrip("/")
    except Exception:
        return ""


_AVATAR_MAX_REMOTE_BYTES = 2 * 1024 * 1024  # 头像/皮肤远程响应上限 2MB


def _avatar_safe_remote_url(url: str) -> bool:
    """仅允许公网 http(s) URL，阻止 file://、userinfo、localhost 与私网字面 IP。"""
    try:
        from urllib.parse import urlsplit
        import ipaddress
        u = urlsplit(str(url or "").strip())
        if u.scheme.lower() not in ("http", "https") or u.username or u.password:
            return False
        host = (u.hostname or "").strip().lower()
        if not host or host == "localhost" or host.endswith(".localhost"):
            return False
        try:
            ip = ipaddress.ip_address(host)
            if not ip.is_global:
                return False
        except ValueError:
            pass
        return True
    except Exception:
        return False


def _avatar_read_limited(resp, limit: int = _AVATAR_MAX_REMOTE_BYTES) -> bytes:
    try:
        data = resp.read(limit + 1)
    except TypeError:
        # 兼容测试替身/旧实现的无参 read
        data = resp.read()
    if len(data) > limit:
        raise ValueError("avatar remote response too large")
    return data


def _avatar_http_json(url: str, payload: Optional[dict] = None) -> dict:
    """带 User-Agent: Mozilla/5.0 的 JSON 请求（皮肤站无 UA 会被 403）。"""
    if not _avatar_safe_remote_url(url):
        raise ValueError("unsafe avatar URL")
    headers = {
        "User-Agent": _AVATAR_USER_AGENT,
        "Accept": "application/json",
    }
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    else:
        req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=_AVATAR_TIMEOUT) as resp:
        return json.loads(_avatar_read_limited(resp).decode("utf-8"))


def _avatar_fetch_by_profile_id(base: str, prof_id: str) -> Optional[bytes]:
    """Yggdrasil profile uuid → sessionserver 的 textures.SKIN.url → 下载皮肤 → 裁头像。

    2026-12-22 修复（v0.2.0 热修）：原 `_avatar_fetch_for_profile` 用账号密码
    **authserver/authenticate**，会把在线 mineflayer bot 的旧 accessToken 顶掉 →
    实测 mf-001 在 health check 被断开。现改为：在线 bot 的玩家名直接读
    `MineflayerBridgeClient.username`（bot_ready 事件带 `username`）→
    `POST {base}/api/profiles/minecraft [name]`（公开、**无登录**）→ uuid → 本函数取皮肤。
    """
    try:
        session = _avatar_http_json(f"{base}/sessionserver/session/minecraft/profile/{prof_id}")
        props = session.get("properties") if isinstance(session, dict) else None
        skin_url = ""
        if isinstance(props, list):
            for p in props:
                try:
                    if not isinstance(p, dict) or str(p.get("name") or "") != "textures":
                        continue
                    value = str(p.get("value") or "")
                    if not value:
                        continue
                    value += "=" * (-len(value) % 4)
                    decoded = json.loads(base64.b64decode(value).decode("utf-8"))
                    skin_url = str(
                        ((decoded.get("textures") or {}).get("SKIN") or {}).get("url") or ""
                    )
                    if skin_url:
                        break
                except Exception:
                    continue
        if not skin_url:
            return None
        if not _avatar_safe_remote_url(skin_url):
            return None
        req = urllib.request.Request(skin_url, headers={"User-Agent": _AVATAR_USER_AGENT})
        with urllib.request.urlopen(req, timeout=_AVATAR_TIMEOUT) as resp:
            skin_png = _avatar_read_limited(resp)
        return _avatar_from_skin_png(skin_png)
    except Exception:
        return None


def _avatar_fetch_by_name(name: str, base: str) -> Optional[bytes]:
    """玩家名 → 公开的 profiles/minecraft 查询 uuid（**不发账号密码，不冲突在线会话**）→ 头像。"""
    try:
        name = str(name or "").strip()
        if not name or not base:
            return None
        arr = _avatar_http_json(f"{base}/api/profiles/minecraft", [name])
        if not isinstance(arr, list) or not arr:
            return None
        first = arr[0] if isinstance(arr[0], dict) else {}
        prof_id = str(first.get("id") or "").strip()
        if not prof_id:
            return None
        return _avatar_fetch_by_profile_id(base, prof_id)
    except Exception:
        return None


def _mineflayer_live_username(instance: Any) -> str:
    """在线 mineflayer 的玩家名（MineflayerBridgeClient.username，bot_ready 事件写入）。

    2026-12-22 修复：**只要该实例的 WS client 在线，就必须走这个名字走公开查询**，
    绝不能走 authserver/authenticate（会顶掉在线 bot 的 accessToken → 踢下线）。
    """
    try:
        if str(getattr(instance, "bot_engine", "") or "").lower() != "mineflayer":
            return ""
        from vmtools_next.main import get_pool_for_engine

        pool = get_pool_for_engine("mineflayer")
        if pool is None:
            return ""
        for key in (getattr(instance, "bot_id", None), getattr(instance, "slug", None)):
            if not key:
                continue
            client = pool.get_client(str(key))
            if client is not None and getattr(client, "is_connected", False):
                name = getattr(client, "username", None)
                if name:
                    return str(name)
    except Exception:
        pass
    return ""


def _avatar_fetch_for_profile(profile: MccAccountProfileModel, instance_id: str) -> Optional[bytes]:
    """按 Yggdrasil 流程取皮肤并裁头像；任何失败 → None（不抛、不打印敏感信息）。

    ⚠️ 只在实例**未运行**（无在线会话）时调用——authserver/authenticate 会发新
    accessToken 并顶掉在线 bot 的旧 token（实测 mf-001 health check 被断开）。
    在线实例走 `_mineflayer_live_username` + `_avatar_fetch_by_name` 的公开路径。
    """
    try:
        username = str(getattr(profile, "username", "") or "").strip()
        secret = getattr(profile, "password_secret", None)
        if not username or not secret:
            return None
        if str(getattr(profile, "auth_type", "") or "").lower() != "yggdrasil":
            return None
        from vmtools_next.core.mcc_security import reveal_secret

        password = reveal_secret(secret) or ""
        if not password:
            return None
        base = _avatar_auth_base(profile)
        if not base:
            return None
        body = {
            "username": username,
            "password": password,
            "clientToken": hashlib.sha1(f"vmtools-avatar:{instance_id}".encode("utf-8")).hexdigest(),
            "requestUser": True,
            "agent": {"name": "Minecraft", "version": 1},
        }
        auth = _avatar_http_json(f"{base}/authserver/authenticate", body)
        selected = auth.get("selectedProfile") if isinstance(auth, dict) else None
        if not isinstance(selected, dict):
            return None
        prof_id = str(selected.get("id") or "").strip()
        if not prof_id:
            return None
        return _avatar_fetch_by_profile_id(base, prof_id)
    except Exception as exc:
        logger.debug("avatar fetch failed for %s: %s", instance_id, type(exc).__name__)
        return None


def _avatar_profile_in_active_use(db, profile: MccAccountProfileModel, exclude_instance_id: str) -> bool:
    """同一账号档案（或同 username 的档案）是否仍有活跃/过渡态实例。

    Yggdrasil authserver/authenticate 会重新签发 accessToken 并顶掉旧 token（账号级），
    因此只要任一共享账号实例处于 running/starting/stopping 或 desired_state=running，
    就不能用该档案认证取头像。
    """
    try:
        active = ("running", "starting", "stopping")
        username = str(getattr(profile, "username", "") or "").strip().lower()
        profile_ids = {profile.profile_id}
        if username:
            rows = (
                db.query(MccAccountProfileModel.profile_id)
                .filter(func.lower(MccAccountProfileModel.username) == username)
                .all()
            )
            profile_ids.update(r[0] for r in rows if r and r[0])
        peer = (
            db.query(MccInstanceModel)
            .filter(
                MccInstanceModel.deleted_at.is_(None),
                MccInstanceModel.instance_id != exclude_instance_id,
                MccInstanceModel.account_profile_id.in_(list(profile_ids)),
                or_(
                    MccInstanceModel.status.in_(active),
                    MccInstanceModel.desired_state == "running",
                ),
            )
            .first()
        )
        return peer is not None
    except Exception:
        # 查询异常时保守禁止认证（宁可头像 404，也不顶掉在线 bot）
        return True


def _avatar_for_instance(instance_id: str) -> Optional[bytes]:
    """实例 → 64×64 头像 PNG（进程内缓存 TTL 1h；失败负缓存 60s）。失败 → None。"""
    hit, data = _avatar_cache_get(instance_id)
    if hit:
        return data
    data = None
    try:
        from vmtools_next.data.db import get_session_factory

        SessionLocal = get_session_factory()
        db = SessionLocal()
        try:
            inst = (
                db.query(MccInstanceModel)
                .filter(MccInstanceModel.instance_id == instance_id)
                .first()
            )
            if inst is not None:
                # 1) 在线 mineflayer：从 WS client 的 username 拿玩家名 → 公开 profiles 查询 → 皮肤（绝不再 authenticate）。
                live_name = _mineflayer_live_username(inst)
                if live_name:
                    base = ""
                    if getattr(inst, "account_profile_id", None):
                        prof = (
                            db.query(MccAccountProfileModel)
                            .filter(MccAccountProfileModel.profile_id == inst.account_profile_id)
                            .first()
                        )
                        if prof is not None:
                            base = _avatar_auth_base(prof)
                    if not base:
                        try:
                            from vmtools_next.config import get_config
                            base = str(getattr(get_config().mineflayer, "yggdrasil_auth_server_url", "") or "")
                        except Exception:
                            base = ""
                    data = _avatar_fetch_by_name(live_name, base)
                # 2) 离线实例：可用 last_login_name 公开查（不登录）；没有则 auth 拿 profile name。
                if data is None and getattr(inst, "account_profile_id", None):
                    profile = (
                        db.query(MccAccountProfileModel)
                        .filter(MccAccountProfileModel.profile_id == inst.account_profile_id)
                        .first()
                    )
                    if profile is not None:
                        saved_name = str(getattr(profile, "last_login_name", "") or "").strip()
                        base = _avatar_auth_base(profile)
                        if saved_name:
                            data = _avatar_fetch_by_name(saved_name, base)
                        # 只有当前实例未运行、无在线 WS client，且共享同一账号的其它实例也不活跃时
                        # 才允许 auth（Yggdrasil authenticate 会顶掉账号级 accessToken）。
                        if (
                            data is None
                            and not live_name
                            and str(getattr(inst, "status", "") or "").lower()
                            not in ("running", "starting", "stopping")
                            and not _avatar_profile_in_active_use(db, profile, instance_id)
                        ):
                            data = _avatar_fetch_for_profile(profile, instance_id)
                # 3) mcc 实例（无账号档案）：用 mc_username 当玩家名公开查（不登录，安全）。
                if data is None and not getattr(inst, "account_profile_id", None):
                    mc_name = str(getattr(inst, "mc_username", "") or "").strip()
                    if mc_name and "@" not in mc_name:
                        base = ""
                        try:
                            from vmtools_next.config import get_config
                            base = str(getattr(get_config().mineflayer, "yggdrasil_auth_server_url", "") or "")
                        except Exception:
                            base = ""
                        if not base:
                            # 生产 config.mineflayer.yggdrasil_auth_server_url 为空串 → 从任一账号档案的
                            # auth_server_url + auth_api_path 借 base（同一皮肤站）。
                            try:
                                any_prof = (
                                    db.query(MccAccountProfileModel)
                                    .filter(MccAccountProfileModel.auth_server_url != "")
                                    .first()
                                )
                                if any_prof is not None:
                                    base = _avatar_auth_base(any_prof)
                            except Exception:
                                base = ""
                        data = _avatar_fetch_by_name(mc_name, base)
        finally:
            db.close()
    except Exception as exc:
        logger.debug("avatar lookup failed for %s: %s", instance_id, type(exc).__name__)
        data = None
    _avatar_cache_set(instance_id, data)
    return data


def _etag_matches(if_none_match: Optional[str], current_etag: str) -> bool:
    """判断请求头 If-None-Match 是否匹配当前 ETag（兼容多值 / 引号 / W/ 前缀）。"""
    if not if_none_match:
        return False
    target = current_etag.strip().strip('"')
    for token in if_none_match.split(","):
        cand = token.strip()
        if cand == "*":
            return True
        if cand.startswith("W/"):
            cand = cand[2:].strip()
        if cand.strip('"') == target:
            return True
    return False


def _avatar_response(
    db: Session,
    engine: str,
    instance_id: str,
    if_none_match: Optional[str] = None,
):
    """头像端点公共实现：实例存在性 → 取头像 → ETag/304 协商缓存 → 200 image/png / 404 JSON。"""
    try:
        exists = (
            db.query(MccInstanceModel)
            .filter(
                MccInstanceModel.instance_id == instance_id,
                MccInstanceModel.deleted_at.is_(None),
                MccInstanceModel.bot_engine == engine,
            )
            .first()
        )
    except Exception:
        exists = None
    if exists is None:
        raise HTTPException(status_code=404, detail="实例不存在")
    try:
        data = _avatar_for_instance(instance_id)
    except Exception:
        data = None
    if not data:
        raise HTTPException(status_code=404, detail="头像不可用")
    etag_val = hashlib.sha256(data).hexdigest()[:16]
    etag_hdr = f'"{etag_val}"'
    headers = {
        "ETag": etag_hdr,
        "Cache-Control": "private, max-age=3600",
    }
    if _etag_matches(if_none_match, etag_val):
        return Response(status_code=304, headers=headers)
    return Response(content=data, media_type="image/png", headers=headers)


@router.get("/mf-bots/{instance_id}/avatar")
def get_mf_bot_avatar(
    instance_id: str,
    if_none_match: Optional[str] = Header(default=None, alias="If-None-Match"),
    db: Session = Depends(get_db),
    _user=Depends(require_admin),
):
    """MF Bot 皮肤站头像（64×64 PNG；支持 ETag/304 协商缓存；失败 404，前端回退首字母）。"""
    return _avatar_response(db, "mineflayer", instance_id, if_none_match=if_none_match)


@router.get("/mcc-instances/{instance_id}/avatar")
def get_mcc_instance_avatar(
    instance_id: str,
    if_none_match: Optional[str] = Header(default=None, alias="If-None-Match"),
    db: Session = Depends(get_db),
    _user=Depends(require_admin),
):
    """MCC 实例皮肤站头像（64×64 PNG；支持 ETag/304 协商缓存；失败 404，前端回退首字母）。"""
    return _avatar_response(db, "mcc", instance_id, if_none_match=if_none_match)


@router.get("/rust-bots/{instance_id}/avatar")
def get_rust_bot_avatar(
    instance_id: str,
    if_none_match: Optional[str] = Header(default=None, alias="If-None-Match"),
    db: Session = Depends(get_db),
    _user=Depends(require_admin),
):
    """Rust 挂机 Bot 皮肤站头像（64×64 PNG；支持 ETag/304 协商缓存；失败 404，前端回退首字母）。"""
    return _avatar_response(db, "rust_afk", instance_id, if_none_match=if_none_match)


# ──────────────────────────────────────────────
# 1.3 GET /api/app/map-art/tasks — 任务列表
# ──────────────────────────────────────────────

@router.get("/map-art/tasks")
def get_map_art_task_list(
    status: Optional[str] = None,
    db: Session = Depends(get_db),
    _user=Depends(require_admin),
):
    """地图画任务列表（最多 20 条；可 ?status= 筛选）。"""
    try:
        q = db.query(MapArtTask)
        if status:
            q = q.filter(MapArtTask.status == status)
        total = int(q.count() or 0)
        tasks = (
            q.order_by(func.coalesce(MapArtTask.updated_at, MapArtTask.created_at).desc())
            .limit(20)
            .all()
        )
    except Exception:
        return {"tasks": [], "total": 0}

    out: list[dict] = []
    for t in tasks:
        try:
            placed = _as_int(t.placed_blocks)
            total_blocks = _as_int(t.total_blocks)
            out.append(
                {
                    "task_id": t.task_id,
                    "name": t.name or "",
                    "status": t.status or "",
                    "percent": _percent(placed, total_blocks),
                    "placed": placed,
                    "total": total_blocks,
                    "size_x": _as_int(t.projection_size_x),
                    "size_z": _as_int(t.projection_size_z),
                    "updated_at": _iso(t.updated_at),
                }
            )
        except Exception:
            continue
    return {"tasks": out, "total": total}


# ──────────────────────────────────────────────
# 1.4 GET /api/app/map-art/tasks/{task_id}/summary — 地图画建造屏
# ──────────────────────────────────────────────

def _norm_band_dict(band: Any) -> Optional[dict]:
    """把各种扫描带形态统一成 {x0,z0,x1,z1}（复用 build_map_art._norm_band 的归一规则）。"""
    try:
        from vmtools_next.api.routers.build_map_art import _norm_band

        if isinstance(band, dict) and "x0" not in band and "bounds" in band:
            band = band.get("bounds")
        norm = _norm_band(band)
        if isinstance(norm, list) and len(norm) == 4:
            return {"x0": norm[0], "z0": norm[1], "x1": norm[2], "z1": norm[3]}
    except Exception:
        pass
    return None


def _collect_summary_bands(db: Session, task: MapArtTask, coord: Any, lp: dict) -> list[dict]:
    """扫描带：优先协调器 bands()/live_progress 的 bands，无则用 assignment 区域回退。"""
    raw_bands: Any = None
    try:
        if coord is not None:
            bands_attr = getattr(coord, "bands", None)
            if callable(bands_attr):
                raw_bands = bands_attr()
            elif isinstance(bands_attr, (list, tuple)):
                raw_bands = bands_attr
        if not raw_bands:
            raw_bands = lp.get("bands")
    except Exception:
        raw_bands = None

    out: list[dict] = []
    for b in _blank_dicts_guard(raw_bands):
        nb = _norm_band_dict(b)
        if nb is not None:
            out.append(nb)
    if out:
        return out

    # DB 回退：用 MapArtBotAssignment 的 region（投影相对 → 世界坐标，与 /get_task 同口径）
    try:
        ox = _as_int(task.origin_x)
        oz = _as_int(task.origin_z)
        rows = (
            db.query(MapArtBotAssignment)
            .filter(MapArtBotAssignment.task_id == task.task_id)
            .order_by(MapArtBotAssignment.id)
            .all()
        )
        for row in rows:
            x0 = _as_int(row.region_x_start) + ox
            x1 = _as_int(row.region_x_end) + ox
            z0 = _as_int(row.region_z_start) + oz
            z1 = _as_int(row.region_z_end) + oz
            if x1 >= x0 and z1 >= z0:
                out.append({"x0": x0, "z0": z0, "x1": x1, "z1": z1})
    except Exception:
        pass
    return out


def _live_bot_rows(coord: Any, lp: dict) -> dict[str, dict]:
    """把 live_progress()/loops 里的 bot 实时字段整理成 bot_id → dict。"""
    out: dict[str, dict] = {}
    for b in _blank_dicts_guard(lp.get("bots")):
        if not isinstance(b, dict):
            continue
        bid = b.get("bot_id")
        if not bid:
            continue
        out[str(bid)] = b
    if out:
        return out
    # 兼容：live_progress 无 bots 时，读协调器 loops（与 get_task_progress 同款防御）
    try:
        loops = getattr(coord, "loops", None) or getattr(coord, "_loops", None) or {}
        if isinstance(loops, dict):
            band_fn = getattr(coord, "current_band", None)
            for bid, loop in loops.items():
                st = {}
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
                out[str(bid)] = {
                    "bot_id": str(bid),
                    "state": st.get("state"),
                    "x": pos.get("x"), "y": pos.get("y"), "z": pos.get("z"),
                    "band": band,
                    "rate": st.get("place_rate", st.get("rate")),
                }
    except Exception:
        pass
    return out


def _collect_summary_bots(db: Session, task: MapArtTask, coord: Any, lp: dict) -> list[dict]:
    """bots：MapArtBotAssignment 为骨架 + live 实时状态覆盖（defensive）。"""
    try:
        assignments = (
            db.query(MapArtBotAssignment)
            .filter(MapArtBotAssignment.task_id == task.task_id)
            .order_by(MapArtBotAssignment.id)
            .all()
        )
    except Exception:
        assignments = []

    live = _live_bot_rows(coord, lp)
    out: list[dict] = []
    seen: set[str] = set()
    for ba in assignments:
        bid = str(ba.bot_id or "")
        seen.add(bid)
        lv = live.get(bid) or {}
        band = _norm_band_dict(lv.get("band")) if lv else None
        if band is None and coord is not None:
            try:
                fn = getattr(coord, "current_band", None)
                if callable(fn):
                    band = _norm_band_dict(fn(bid))
            except Exception:
                band = None
        out.append(
            {
                "bot_id": bid,
                "bot_name": str(lv.get("bot_name") or lv.get("name") or ba.bot_name or bid),
                "state": _state_to_action(lv.get("state") or lv.get("action") or ba.state or "idle"),
                "x": lv.get("x"),
                "y": lv.get("y"),
                "z": lv.get("z"),
                "band": (
                    [band["x0"], band["z0"], band["x1"], band["z1"]] if band else None
                ),
                "rate": _as_float(
                    lv.get("rate", lv.get("place_rate", ba.place_rate or 0.0))
                ),
            }
        )
    # live 里出现但 DB 没有 assignment 的 bot 也补上（防运行中新增 bot 漏）
    for bid, lv in live.items():
        if bid in seen:
            continue
        band = _norm_band_dict(lv.get("band")) if lv else None
        if band is None and coord is not None:
            try:
                fn = getattr(coord, "current_band", None)
                if callable(fn):
                    band = _norm_band_dict(fn(bid))
            except Exception:
                band = None
        out.append(
            {
                "bot_id": bid,
                "bot_name": str(lv.get("bot_name") or lv.get("name") or bid),
                "state": _state_to_action(lv.get("state") or lv.get("action") or "idle"),
                "x": lv.get("x"),
                "y": lv.get("y"),
                "z": lv.get("z"),
                "band": (
                    [band["x0"], band["z0"], band["x1"], band["z1"]] if band else None
                ),
                "rate": _as_float(lv.get("rate", lv.get("place_rate", 0.0))),
            }
        )
    return out


def _material_placed_map(db: Session, task_id: str) -> dict[str, int]:
    """按 expected_block 聚合 placed=True 的行数（MapArtMaterial.placed_count 无更新路径）。

    2026-12-22 性能修复：737k 行 GROUP BY 实测 ~5.8s（首调 9.6s > App 8s 超时）→ 30s TTL 缓存。
    """
    now = time.time()
    hit = _MATERIAL_PLACED_CACHE.get(task_id)
    if hit is not None and now - hit[0] < _MATERIAL_PLACED_CACHE_TTL:
        return dict(hit[1])
    out: dict[str, int] = {}
    try:
        rows = (
            db.query(MapArtBlockState.expected_block, func.count())
            .filter(MapArtBlockState.task_id == task_id, MapArtBlockState.placed.is_(True))
            .group_by(MapArtBlockState.expected_block)
            .all()
        )
        for expected, cnt in rows:
            out[str(expected or "").split("[")[0]] = int(cnt or 0)
    except Exception:
        pass
    _MATERIAL_PLACED_CACHE[task_id] = (now, dict(out))
    return out


def _collect_summary_materials(db: Session, task_id: str) -> list[dict]:
    try:
        materials = (
            db.query(MapArtMaterial)
            .filter(MapArtMaterial.task_id == task_id)
            .order_by(MapArtMaterial.id)
            .all()
        )
    except Exception:
        return []
    placed_map = _material_placed_map(db, task_id)
    out: list[dict] = []
    for m in materials:
        item_id = m.item_id or ""
        base = item_id.split("[")[0]
        out.append(
            {
                "item_id": item_id,
                "display_name": m.display_name or item_id,
                "required": _as_int(m.required_count),
                "placed": int(placed_map.get(base, m.placed_count or 0)),
                "color_hex": _normalize_hex_color(m.color_hex) or _block_color_hex(item_id),
            }
        )
    return out


@router.get("/map-art/tasks/{task_id}/summary")
def get_map_art_task_summary(
    task_id: str, db: Session = Depends(get_db), _user=Depends(require_admin)
):
    """地图画建造屏：任务行 + 材料 + bot assignment + 协调器 live_progress。"""
    try:
        task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    except Exception:
        task = None
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")

    try:
        try:
            coord = resolve_coordinator(task_id)
        except Exception:
            coord = None
        lp = _live_progress(task_id)

        placed, total = _live_placed_total(lp, task)
        rate = _live_rate(lp)
        verified = _first_present(lp, ("verified", "verified_blocks"))
        if verified is None:
            verified = task.verified_blocks or 0

        status_value = lp.get("status") or task.status or ""
        elapsed_seconds = _summary_elapsed_seconds(task, lp)
        avg_rate = round(placed / (elapsed_seconds / 60.0), 1) if elapsed_seconds > 0 else 0.0
        net_rate = _live_rate(lp)
        net_eta_seconds = _summary_net_eta_seconds(lp, placed, total, avg_rate)

        return {
            "task_id": task.task_id,
            "name": task.name or "",
            "status": status_value,
            "build_mode": resolve_build_mode(task),
            "pause_reason": getattr(task, "pause_reason", None),
            "error_message": task.error_message or lp.get("error_message") or "",
            "percent": _percent(placed, total),
            "placed": placed,
            "total": total,
            "verified": _as_int(verified),
            "rate": rate,
            "eta_seconds": _eta_seconds_with_live(lp, placed, total, rate),
            "rotation": _as_int(getattr(task, "rotation", 0)),
            "elapsed_seconds": elapsed_seconds,
            "avg_rate": avg_rate,
            "net_rate": net_rate,
            "net_eta_seconds": net_eta_seconds,
            "started_at": _iso(getattr(task, "started_at", None)),
            "completed_at": _iso(getattr(task, "completed_at", None)),
            "can_restart": _can_restart_status(status_value, placed, total),
            "size": {
                "x": _as_int(task.projection_size_x),
                "z": _as_int(task.projection_size_z),
            },
            "origin": {
                "x": _as_int(task.origin_x),
                "y": _as_int(task.origin_y),
                "z": _as_int(task.origin_z),
            },
            "bots": _collect_summary_bots(db, task, coord, lp),
            "bands": _collect_summary_bands(db, task, coord, lp),
            "materials": _collect_summary_materials(db, task_id),
            "updated_at": _iso(task.updated_at),
        }
    except Exception as exc:  # 兜底：任何脏数据都不 500
        logger.debug("map art summary fallback for %s: %s", task_id, exc)
        return {
            "task_id": task.task_id,
            "name": task.name or "",
            "status": task.status or "",
            "build_mode": "column",
            "pause_reason": None,
            "error_message": "",
            "percent": 0.0,
            "placed": 0,
            "total": _as_int(task.total_blocks),
            "verified": _as_int(task.verified_blocks),
            "rate": 0.0,
            "eta_seconds": 0,
            "rotation": _as_int(getattr(task, "rotation", 0)),
            "elapsed_seconds": 0.0,
            "avg_rate": 0.0,
            "net_rate": 0.0,
            "net_eta_seconds": 0,
            "started_at": _iso(getattr(task, "started_at", None)),
            "completed_at": _iso(getattr(task, "completed_at", None)),
            "can_restart": _can_restart_status(
                task.status or "", _as_int(task.placed_blocks), _as_int(task.total_blocks)
            ),
            "size": {
                "x": _as_int(task.projection_size_x),
                "z": _as_int(task.projection_size_z),
            },
            "origin": {
                "x": _as_int(task.origin_x),
                "y": _as_int(task.origin_y),
                "z": _as_int(task.origin_z),
            },
            "bots": [],
            "bands": [],
            "materials": [],
            "updated_at": _iso(task.updated_at),
        }


# ──────────────────────────────────────────────
# 1.5 GET /api/app/map-art/tasks/{task_id}/preview — 2D 本地预览
# ──────────────────────────────────────────────

def _normalize_hex_color(raw: Any) -> str:
    """合法 #RRGGBB 原样返回（去空白），否则空串。"""
    try:
        s = str(raw or "").strip()
        if len(s) == 7 and s.startswith("#"):
            int(s[1:], 16)
            return s
        if len(s) == 4 and s.startswith("#"):
            return "#" + "".join(ch * 2 for ch in s[1:])
    except Exception:
        pass
    return ""


def _gray_hash_color(item_key: str) -> str:
    """无 color_hex 映射的 expected_block → 灰度哈希色（r=g=b，确定性）。"""
    try:
        digest = hashlib.sha1(str(item_key or "").encode("utf-8")).digest()
        v = 64 + (digest[0] % 160)  # 64..223
        return f"#{v:02X}{v:02X}{v:02X}"
    except Exception:
        return "#808080"


def _preview_signature(db: Session, task: MapArtTask) -> tuple:
    """缓存签名：尺寸、状态、updated_at、块行数（数据变了就重算）。"""
    try:
        count = int(
            db.query(func.count(MapArtBlockState.id))
            .filter(MapArtBlockState.task_id == task.task_id)
            .scalar()
            or 0
        )
    except Exception:
        count = -1
    return (
        _as_int(task.projection_size_x),
        _as_int(task.projection_size_z),
        _iso(task.updated_at),
        count,
        id(db.get_bind()) if hasattr(db, "get_bind") else 0,
    )


def clear_preview_cache() -> None:
    """清空预览缓存（测试用；生产无需调用）。"""
    _PREVIEW_CACHE.clear()
    _MATERIAL_PLACED_CACHE.clear()


def _build_preview_payload(db: Session, task: MapArtTask) -> dict:
    """按 MapArtBlockState.expected_block 聚合颜色 + 降采样 + 行内同色 runs。"""
    size_x = _as_int(task.projection_size_x)
    size_z = _as_int(task.projection_size_z)
    origin_x = _as_int(task.origin_x)
    origin_z = _as_int(task.origin_z)

    try:
        rows = (
            db.query(MapArtBlockState.x, MapArtBlockState.z, MapArtBlockState.expected_block)
            .filter(MapArtBlockState.task_id == task.task_id)
            .all()
        )
    except Exception:
        rows = []

    # 颜色映射：MapArtMaterial.color_hex → item_id（去 [state] 后缀）
    color_map: dict[str, str] = {}
    try:
        for m in db.query(MapArtMaterial).filter(MapArtMaterial.task_id == task.task_id).all():
            key = str(m.item_id or "").split("[")[0].strip()
            col = _normalize_hex_color(m.color_hex)
            if key and col:
                color_map[key] = col
    except Exception:
        color_map = {}

    # 世界坐标 → 投影相对坐标（0-based）的 expected_block 网格
    cells: dict[tuple[int, int], str] = {}
    for r in rows:
        try:
            rx = _as_int(r[0]) - origin_x
            rz = _as_int(r[1]) - origin_z
            exp = str(r[2] or "")
            if size_x <= 0 or size_z <= 0 or 0 <= rx < size_x and 0 <= rz < size_z:
                cells[(rz, rx)] = exp
        except Exception:
            continue

    # 尺寸缺失时用数据范围兜底
    if size_x <= 0 or size_z <= 0:
        if cells:
            size_x = max(size_x, max(k[1] for k in cells) + 1)
            size_z = max(size_z, max(k[0] for k in cells) + 1)
        else:
            size_x = max(0, size_x)
            size_z = max(0, size_z)

    scale = max(1, math.ceil(max(size_x, size_z) / _PREVIEW_MAX_SIDE)) if (size_x or size_z) else 1
    grid_w = math.ceil(size_x / scale) if size_x else 0
    grid_h = math.ceil(size_z / scale) if size_z else 0

    palette: list[str] = []
    palette_map: dict[str, int] = {}

    def _pid_for(block_key: str) -> int:
        color = color_map.get(block_key) or _block_color_hex(block_key) or _gray_hash_color(block_key)
        pid = palette_map.get(color)
        if pid is None:
            pid = len(palette)
            palette_map[color] = pid
            palette.append(color)
        return pid

    # 每格取该格中心块的 expected_block 色
    grid: list[list[int]] = [[-1] * grid_w for _ in range(grid_h)]
    for gz in range(grid_h):
        for gx in range(grid_w):
            cx = min(size_x - 1, gx * scale + scale // 2)
            cz = min(size_z - 1, gz * scale + scale // 2)
            block = cells.get((cz, cx))
            if block is not None:
                grid[gz][gx] = _pid_for(block.split("[")[0].strip())

    # 同行连续同色 → [z, x0, x1, palette_index]（x0/x1 均为含端点）
    runs: list[list[int]] = []
    for gz in range(grid_h):
        gx = 0
        row = grid[gz]
        while gx < grid_w:
            pid = row[gx]
            if pid < 0:
                gx += 1
                continue
            end = gx
            while end + 1 < grid_w and row[end + 1] == pid:
                end += 1
            runs.append([gz, gx, end, pid])
            gx = end + 1

    return {
        "task_id": task.task_id,
        "width": size_x,
        "height": size_z,
        "grid_w": grid_w,
        "grid_h": grid_h,
        "scale": scale,
        "palette": palette,
        "runs": runs,
        "version": 1,
    }


@router.get("/map-art/tasks/{task_id}/preview")
def get_map_art_task_preview(
    task_id: str, db: Session = Depends(get_db), _user=Depends(require_admin)
):
    """2D 本地预览数据（降采样到最长边 ≤256 格，runs 行内同色合并，可缓存）。"""
    try:
        task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    except Exception:
        task = None
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")

    try:
        sig = _preview_signature(db, task)
        hit = _PREVIEW_CACHE.get(task_id)
        if hit is not None and hit[0] == sig:
            return hit[1]
    except Exception:
        sig = None

    try:
        payload = _build_preview_payload(db, task)
    except Exception as exc:  # 空任务 / 脏数据也不 500
        logger.debug("preview fallback for %s: %s", task_id, exc)
        payload = {
            "task_id": task_id,
            "width": _as_int(task.projection_size_x),
            "height": _as_int(task.projection_size_z),
            "grid_w": 0,
            "grid_h": 0,
            "scale": 1,
            "palette": [],
            "runs": [],
            "version": 1,
        }

    try:
        if len(_PREVIEW_CACHE) >= _PREVIEW_CACHE_LIMIT:
            _PREVIEW_CACHE.pop(next(iter(_PREVIEW_CACHE)))
        _PREVIEW_CACHE[task_id] = (sig, payload)
    except Exception:
        pass
    return payload


# ──────────────────────────────────────────────
# 1.6 GET /api/app/map-art/tasks/{task_id}/logs — 地图画实时日志（v0.2.0）
# ──────────────────────────────────────────────

@router.get("/map-art/tasks/{task_id}/logs")
def get_map_art_task_logs(
    task_id: str, limit: int = 200, _user=Depends(require_admin)
):
    """任务活动日志（只读，最近 limit 条；无协调器 → 空数组，绝不 500）。

    复用 build_map_art._coord_logs（新引擎 coord.activity.recent / 旧 _activity_log）。
    字段严格白名单：bot_name / level / message / ts。
    """
    try:
        limit_n = max(1, min(500, int(limit)))
    except Exception:
        limit_n = 200
    try:
        coord = resolve_coordinator(task_id)
    except Exception:
        coord = None
    if coord is None:
        return {"logs": [], "count": 0}
    try:
        from vmtools_next.api.routers.build_map_art import _coord_logs

        raw = _coord_logs(coord, limit_n) or []
        raw = list(raw)[-limit_n:]
    except Exception:
        raw = []
    logs: list[dict] = []
    for entry in raw:
        try:
            if not isinstance(entry, dict):
                continue
            logs.append(
                {
                    "bot_name": str(entry.get("bot_name") or entry.get("bot_id") or ""),
                    "level": str(entry.get("level") or ""),
                    "message": str(entry.get("message") or ""),
                    "ts": str(entry.get("ts") or ""),
                }
            )
        except Exception:
            continue
    return {"logs": logs, "count": len(logs)}


# ──────────────────────────────────────────────
# 1.7 GET /api/app/map-art/tasks/{task_id}/bots/inventory — Bot 背包快照（v0.2.0）
# ──────────────────────────────────────────────

def _normalize_inventory_bot(raw: Any) -> Optional[dict]:
    """coord.get_bot_inventory() 单条 → 契约结构（字段白名单，缺省补 0/None）。"""
    if not isinstance(raw, dict):
        return None
    bot_id = str(raw.get("bot_id") or "")
    if not bot_id:
        return None
    raw_items = raw.get("items")
    items: list[dict] = []
    used_slots: set[int] = set()
    if isinstance(raw_items, (list, tuple)):
        for it in raw_items:
            try:
                if not isinstance(it, dict):
                    continue
                name = str(it.get("name") or it.get("type") or it.get("item") or "")
                count = _as_int(it.get("count"), 0)
                if not name or count <= 0:
                    continue
                slot_raw = it.get("slot")
                slot = None
                if slot_raw is not None:
                    try:
                        slot = int(slot_raw)
                    except Exception:
                        slot = None
                if slot is not None and slot >= 0:
                    used_slots.add(slot)
                items.append({"slot": slot, "name": name, "count": count})
            except Exception:
                continue
    total_items = _as_int(raw.get("total_items"), sum(i["count"] for i in items))
    total_slots = _as_int(raw.get("total_slots"), _INVENTORY_TOTAL)
    if total_slots <= 0:
        total_slots = _INVENTORY_TOTAL
    empty_slots_raw = raw.get("empty_slots")
    if empty_slots_raw is None:
        empty_slots = max(0, total_slots - (len(used_slots) if used_slots else min(len(items), total_slots)))
    else:
        empty_slots = _as_int(empty_slots_raw, 0)
    return {
        "bot_id": bot_id,
        "bot_name": str(raw.get("bot_name") or bot_id),
        "items": items,
        "total_items": total_items,
        "empty_slots": empty_slots,
        "total_slots": total_slots,
        "health": raw.get("health"),
        "food": raw.get("food"),
    }


@router.get("/map-art/tasks/{task_id}/bots/inventory")
async def get_map_art_task_bots_inventory(
    task_id: str, _user=Depends(require_admin)
):
    """正在工作的 bot 背包快照（coord.get_bot_inventory()，缺方法/异常 → 空数组）。"""
    try:
        coord = resolve_coordinator(task_id)
    except Exception:
        coord = None
    if coord is None:
        return {"bots": []}
    try:
        fn = getattr(coord, "get_bot_inventory", None)
        if not callable(fn):
            return {"bots": []}
        raw = fn()
        if inspect.isawaitable(raw):
            raw = await raw
        if isinstance(raw, dict):
            raw = raw.get("bots") or []
        if not isinstance(raw, (list, tuple)):
            return {"bots": []}
        bots: list[dict] = []
        for b in raw:
            nb = _normalize_inventory_bot(b)
            if nb is not None:
                bots.append(nb)
        return {"bots": bots}
    except Exception:
        return {"bots": []}


# ──────────────────────────────────────────────
# 1.8 GET /api/app/revision — 全站数据版本号（v0.4.0 实时快速内容刷新）
# ──────────────────────────────────────────────
#
# App 前台每 1.5s 只调这一个极轻端点：revision 没变 → 不拉当前屏的大 JSON；
# 变了 → 当前屏 reload。parts 全部来自单表 max(updated_at)+count 级的便宜查询，
# 不做 MapArtBlockState 全表 count（贵，见 22 号 §2.1）。
# 不加 TTL 缓存：每次 4~6 条轻查询已足够快，而缓存会延迟「数据刚变」的感知；
# 「改数据 → revision 必须变」的正确性优先（宁可多几条索引聚合）。

from vmtools_next.data.models.dispatch import BotStatusSnapshot  # noqa: E402


def _revision_ts_text(value: Any) -> str:
    """聚合出的 updated_at → 稳定字符串（datetime / sqlite 返回的 str / None 都兼容）。"""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _revision_max_count(db: Session, model: Any, *criteria: Any) -> str:
    """单表 max(updated_at)+count 的标量串（'<max>|<count>'）；缺表/异常 → ''。"""
    try:
        query = db.query(func.max(model.updated_at), func.count()).select_from(model)
        if criteria:
            query = query.filter(*criteria)
        max_updated, count = query.one()
        return f"{_revision_ts_text(max_updated)}|{int(count or 0)}"
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        return ""


def _revision_count(db: Session, query: Any) -> int:
    """标量 COUNT 查询 → int；异常 → 0（回滚 session，避免后续查询连锁失败）。"""
    try:
        return int(query.scalar() or 0)
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        return 0


def _revision_instance_engine_signature(db: Session) -> tuple[str, str, str]:
    """mcc_instances 按 bot_engine 分组：各自 max(updated_at)+count → (mf, mcc, rust)。"""
    try:
        rows = (
            db.query(
                MccInstanceModel.bot_engine,
                func.max(MccInstanceModel.updated_at),
                func.count(),
            )
            .filter(MccInstanceModel.deleted_at.is_(None))
            .group_by(MccInstanceModel.bot_engine)
            .all()
        )
        by_engine = {
            str(row[0] or ""): f"{_revision_ts_text(row[1])}|{int(row[2] or 0)}"
            for row in rows
        }
        return by_engine.get("mineflayer", ""), by_engine.get("mcc", ""), by_engine.get("rust_afk", "")
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        return "", "", ""


def _revision_tracker_versions() -> dict[str, int]:
    """dispatch_service._TRACKERS 的 {task_id: version} 快照（纯内存，无 DB）。"""
    try:
        from vmtools_next.core import dispatch_service

        trackers = getattr(dispatch_service, "_TRACKERS", None) or {}
        lock = getattr(dispatch_service, "_TRACKERS_LOCK", None)
        if lock is not None:
            with lock:
                items = list(trackers.items())
        else:
            items = list(trackers.items())
        out: dict[str, int] = {}
        for task_id, tracker in items:
            try:
                out[str(task_id)] = int(getattr(tracker, "version", 0) or 0)
            except Exception:
                continue
        return out
    except Exception:
        return {}


def _revision_warehouse_part(db: Session) -> str:
    """warehouse part：<count>|<sum(total_items)>|<max_scan_comparison_updated_at>|<scan_queue_count>
    |<scan_status_count>|<scan_progress_sum>|<scan_scanned_sum>|<scan_items_sum>|<scan_status_sig>。

    前三张表各一条聚合（WarehouseModel / WarehouseScanComparisonModel / ScanQueueModel）；
    后五段是 ScanStatusModel 的轻量聚合（每仓一行；v0.5.0 QA P1-2：扫描进度必须能被
    revision 感知，否则扫描中页面不刷新）。缺表/异常 → ""（不 500）。
    """
    try:
        wh_count, wh_items = db.query(
            func.count(WarehouseModel.warehouse_id),
            func.coalesce(func.sum(WarehouseModel.total_items), 0),
        ).one()
        cmp_updated = db.query(func.max(WarehouseScanComparisonModel.updated_at)).scalar()
        queue_count = db.query(func.count(ScanQueueModel.queue_id)).scalar()
        sc_count, sc_progress, sc_scanned, sc_items = db.query(
            func.count(ScanStatusModel.warehouse_fk),
            func.coalesce(func.sum(ScanStatusModel.progress), 0.0),
            func.coalesce(func.sum(ScanStatusModel.scanned_containers), 0),
            func.coalesce(func.sum(ScanStatusModel.items_scanned), 0),
        ).one()
        # 状态字符串聚合：只读每仓一行的小表（不是大表），用于感知 queued→scanning→paused
        # 这类「数字没变也得算变化」的状态迁移。
        status_rows = db.query(ScanStatusModel.status).all()
        status_sig = ",".join(sorted(str(r[0] or "") for r in status_rows))
        return (
            f"{int(wh_count or 0)}|{int(wh_items or 0)}|"
            f"{_revision_ts_text(cmp_updated)}|{int(queue_count or 0)}|"
            f"{int(sc_count or 0)}|{float(sc_progress or 0):.3f}|"
            f"{int(sc_scanned or 0)}|{int(sc_items or 0)}|{status_sig}"
        )
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        return ""


def _revision_auto_trade_part() -> str:
    """auto_trade part：villager_trade 插件内存状态签名。

    格式：<sum(total_bought)>|<sum(total_dropped)>|<running_count>|<last_result_ts_max>。
    纯内存只读（不查库）；插件未加载 / 任何异常 → ""。
    """
    try:
        import sys

        main = sys.modules.get("vmtools_next.main")
        getter = getattr(main, "get_plugin_manager", None) if main is not None else None
        if not callable(getter):
            return ""
        pm = getter()
        plugins = getattr(pm, "plugins", None) if pm is not None else None
        plugin = plugins.get("villager_trade") if hasattr(plugins, "get") else None
        if plugin is None:
            return ""

        def _sum_dict(name: str) -> int:
            state = getattr(plugin, name, None)
            total = 0
            if isinstance(state, dict):
                for value in state.values():
                    try:
                        total += int(value or 0)
                    except Exception:
                        continue
            return total

        running = 0
        tasks = getattr(plugin, "_tasks", None)
        if isinstance(tasks, dict):
            for task in tasks.values():
                try:
                    if task is not None and not task.done():
                        running += 1
                except Exception:
                    continue

        last_ts = ""
        last_result = getattr(plugin, "_last_result", None)
        if isinstance(last_result, dict):
            for rec in last_result.values():
                try:
                    ts = rec.get("ts") if isinstance(rec, dict) else None
                    if ts and str(ts) > last_ts:
                        last_ts = str(ts)
                except Exception:
                    continue

        return (
            f"{_sum_dict('_total_bought')}|{_sum_dict('_total_dropped')}|"
            f"{running}|{last_ts}"
        )
    except Exception:
        return ""


def _revision_logistics_part(db: Session) -> str:
    """物流任务运行表轻量签名（数量 + 最近 started_at/finished_at + 状态分布）。"""
    try:
        cnt, max_start, max_fin = db.query(
            func.count(LogisticsTaskRunModel.run_id),
            func.max(LogisticsTaskRunModel.started_at),
            func.max(LogisticsTaskRunModel.finished_at),
        ).one()
        active_cnt = db.query(func.count(LogisticsTaskRunModel.run_id)).filter(
            LogisticsTaskRunModel.status.in_(["running", "paused", "pending"])
        ).scalar()
        return f"{int(cnt or 0)}|{int(active_cnt or 0)}|{_revision_ts_text(max_start)}|{_revision_ts_text(max_fin)}"
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        return ""


def _revision_manual_part(db: Session) -> str:
    """手动标记「工作中」的 Bot 轻量签名。"""
    try:
        rows = (
            db.query(MccBotModel.bot_id, MccBotModel.manual_task_name)
            .filter(MccBotModel.manual_working.is_(True))
            .order_by(MccBotModel.bot_id.asc())
            .all()
        )
        return ";".join(f"{r[0]}:{r[1] or ''}" for r in rows)
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        return ""


def _revision_scheduled_part(db: Session) -> str:
    """定时任务轻量签名（数量 + 启用/自动上下线/时间/上次执行）。"""
    try:
        from vmtools_next.data.models.scheduled_task import ScheduledTaskModel

        rows = (
            db.query(
                ScheduledTaskModel.id,
                ScheduledTaskModel.name,
                ScheduledTaskModel.enabled,
                ScheduledTaskModel.auto_manage,
                ScheduledTaskModel.schedule_kind,
                ScheduledTaskModel.schedule_time,
                ScheduledTaskModel.schedule_weekday,
                ScheduledTaskModel.run_at,
                ScheduledTaskModel.last_run_at,
            )
            .order_by(ScheduledTaskModel.id.asc())
            .all()
        )
        return ";".join(
            f"{r[0]}:{r[1]}:{int(bool(r[2]))}{int(bool(r[3]))}:{r[4]}:{r[5]}:{r[6]}:{_revision_ts_text(r[7])}:{_revision_ts_text(r[8])}"
            for r in rows
        )
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        return ""


def _revision_dispatch_part(db: Session) -> str:
    """调度中心轻量签名（队列数量/顺序/优先级 + 服务器维护状态机）。"""
    try:
        q_rows = (
            db.query(
                DispatchTaskQueue.id,
                DispatchTaskQueue.bot_id,
                DispatchTaskQueue.seq,
                DispatchTaskQueue.priority,
                DispatchTaskQueue.status,
            )
            .order_by(DispatchTaskQueue.id.asc())
            .all()
        )
        q_sig = ",".join(f"{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}" for r in q_rows)
        srv_sig = ""
        try:
            from vmtools_next.core.maintenance_state import get_maintenance_state

            srv = get_maintenance_state().get_status(db, include_history=False) or {}
            srv_sig = (
                f"{srv.get('state','')}|{srv.get('consecutive_failures',0)}|"
                f"{srv.get('failure_threshold',0)}|{srv.get('probe_interval_s',0)}|"
                f"{srv.get('probe_bot_id','')}|{srv.get('last_probe_result','')}|"
                f"{srv.get('next_probe_at','')}"
            )
        except Exception:
            srv_sig = ""
        return f"q={q_sig};srv={srv_sig}"
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        return ""


def _app_revision_parts(db: Session) -> dict:
    """组装 /api/app/revision 的 parts（每个 part 都是便宜聚合的标量串）。"""
    snapshot = _revision_max_count(db, BotStatusSnapshot)
    inst_mf, inst_mcc, inst_rust = _revision_instance_engine_signature(db)
    map_art_task = _revision_max_count(db, MapArtTask)
    queued = _revision_count(
        db,
        db.query(func.count(DispatchTaskQueue.id)).filter(
            DispatchTaskQueue.status == "queued"
        ),
    )
    mcc_bots = _revision_count(db, db.query(func.count(MccBotModel.bot_id)))
    try:
        wh_count, wh_items = db.query(
            func.count(WarehouseModel.warehouse_id),
            func.coalesce(func.sum(WarehouseModel.total_items), 0),
        ).one()
        warehouse = f"{int(wh_count or 0)}|{int(wh_items or 0)}"
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        warehouse = ""

    tasks = _revision_tracker_versions()
    tracker_sum = sum(tasks.values())
    projection_build = _revision_max_count(db, ProjectionBuildTask)
    warehouse_part = _revision_warehouse_part(db)
    auto_trade = _revision_auto_trade_part()
    logistics_part = _revision_logistics_part(db)
    manual_part = _revision_manual_part(db)
    scheduled_part = _revision_scheduled_part(db)
    dispatch_part = _revision_dispatch_part(db)
    all_tasks = (
        f"ma={map_art_task};ts={tracker_sum};pb={projection_build};"
        f"wh={warehouse_part};lg={logistics_part};at={auto_trade};mn={manual_part}"
    )

    return {
        "home": (
            f"snapshot={snapshot};instances={inst_mf}+{inst_mcc}+{inst_rust};"
            f"map_art={map_art_task};queue={queued};mcc_bots={mcc_bots};"
            f"warehouse={warehouse};pb={projection_build};sc={warehouse_part};"
            f"lg={logistics_part};at={auto_trade};mn={manual_part}"
        ),
        "mf_bots": f"snapshot={snapshot};instances={inst_mf}",
        "mcc_instances": f"snapshot={snapshot};instances={inst_mcc}",
        "rust_bots": f"snapshot={snapshot};instances={inst_rust}",
        "map_art": f"map_art={map_art_task};tracker_sum={tracker_sum}",
        "tasks": tasks,
        "projection_build": projection_build,
        "warehouse": warehouse_part,
        "auto_trade": auto_trade,
        "all_tasks": all_tasks,
        "scheduled": f"mn={manual_part};sc={scheduled_part}",
        "dispatch": f"dp={dispatch_part};snap={snapshot}",
    }


@router.get("/revision")
def get_app_revision(db: Session = Depends(get_db), _user=Depends(require_admin)):
    """全站数据版本号：{"revision": "<16位hex>", "parts": {...}}（只读、绝不 500）。

    revision = sha1(json.dumps(parts, sort_keys=True, ensure_ascii=False)) 前 16 位。
    任一部分查询异常 → 该 part 退化为 ""/0，仍返回 200。
    """
    try:
        parts = _app_revision_parts(db)
        revision = hashlib.sha1(
            json.dumps(parts, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]
        return {"revision": revision, "parts": parts}
    except Exception as exc:  # 最后一道兜底：绝不 500
        logger.debug("app revision fallback: %s", exc)
        parts = {
            "home": "",
            "mf_bots": "",
            "mcc_instances": "",
            "map_art": "",
            "tasks": {},
            "projection_build": "",
            "warehouse": "",
            "auto_trade": "",
            "all_tasks": "",
        }
        revision = hashlib.sha1(
            json.dumps(parts, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]
        return {"revision": revision, "parts": parts}


# ──────────────────────────────────────────────
# 1.9 GET /api/app/warehouses/overview — 仓库扫描总览（v0.5.0）
# ──────────────────────────────────────────────


def _app_scan_queue_manager():
    """取全局 ScanQueueManager（main 已加载时可用）；未初始化/异常 → None（不抛）。"""
    try:
        import sys

        main = sys.modules.get("vmtools_next.main")
        getter = getattr(main, "get_scan_queue_manager", None) if main is not None else None
        if not callable(getter):
            return None
        return getter()
    except Exception:
        return None


def _warehouse_queue_positions(queue_items: Any) -> dict[str, int]:
    """list_queue() 结果 → {warehouse_id: 1-based 排队位置}（只看 pending，1=队首）。"""
    try:
        pending = [
            q for q in (queue_items or [])
            if isinstance(q, dict) and q.get("status") == "pending"
        ]
        pending.sort(
            key=lambda q: (str(q.get("created_at") or ""), str(q.get("queue_id") or ""))
        )
        positions: dict[str, int] = {}
        for idx, q in enumerate(pending, 1):
            wid = str(q.get("warehouse_id") or "")
            if wid and wid not in positions:
                positions[wid] = idx
        return positions
    except Exception:
        return {}


@router.get("/warehouses/overview")
async def get_app_warehouse_overview(
    db: Session = Depends(get_db), _user=Depends(require_admin)
):
    """仓库扫描总览：一请求返回全部仓库 + 扫描状态 + 队列位置（v0.5.0）。

    预取 warehouse / scan_status / material 聚合三份 + 一次 list_queue()，无 N+1。
    空库 → {"items": [], "total": 0}；任何异常不 500。
    """
    items: list[dict] = []
    try:
        warehouses = (
            db.query(WarehouseModel).order_by(WarehouseModel.warehouse_id.asc()).all()
        )
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        warehouses = []

    material_counts: dict[str, int] = {}
    try:
        rows = (
            db.query(MaterialItemModel.warehouse_fk, func.count(MaterialItemModel.id))
            .group_by(MaterialItemModel.warehouse_fk)
            .all()
        )
        material_counts = {str(wh_fk): int(cnt or 0) for wh_fk, cnt in rows}
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        material_counts = {}

    scan_map: dict[str, Any] = {}
    try:
        for st in db.query(ScanStatusModel).all():
            scan_map[str(st.warehouse_fk)] = st
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
        scan_map = {}

    queue_positions: dict[str, int] = {}
    live_map: dict[str, dict] = {}
    try:
        qm = _app_scan_queue_manager()
        if qm is not None:
            queue_positions = _warehouse_queue_positions(await qm.list_queue())
            if hasattr(qm, "get_all_live_progress"):
                live_map = qm.get_all_live_progress() or {}
    except Exception:
        queue_positions = {}
        live_map = {}

    for wh in warehouses:
        try:
            wid = str(wh.warehouse_id or "")
            st = scan_map.get(wid)
            scan_status = str(getattr(st, "status", None) or "idle") if st else "idle"
            scan_progress = _as_float(getattr(st, "progress", 0.0), 0.0) if st else 0.0
            scan_scanned = _as_int(getattr(st, "scanned_containers", 0), 0) if st else 0
            scan_total = _as_int(getattr(st, "total_containers", 0), 0) if st else 0
            scan_items = _as_int(getattr(st, "items_scanned", 0), 0) if st else 0
            scan_speed = 0.0
            scan_eta: Optional[float] = None
            live = live_map.get(wid)
            if isinstance(live, dict):
                live_status = str(live.get("status") or "")
                if live_status in ("scanning", "paused", "queued"):
                    scan_status = live_status
                    scan_progress = _as_float(live.get("progress"), scan_progress)
                    scan_scanned = _as_int(live.get("scanned"), scan_scanned)
                    scan_total = _as_int(live.get("total"), scan_total)
                    scan_items = _as_int(live.get("items_scanned"), scan_items)
                    scan_speed = _as_float(live.get("speed"), 0.0)
                    raw_eta = live.get("eta_seconds")
                    scan_eta = _as_float(raw_eta, -1.0) if raw_eta is not None else None
                    if scan_eta is not None and scan_eta < 0:
                        scan_eta = None
                elif live_status in ("finished", "cancelled", "failed") and (scan_status == live_status or not st):
                    scan_speed = _as_float(live.get("speed"), 0.0)
                    raw_eta = live.get("eta_seconds")
                    scan_eta = _as_float(raw_eta, -1.0) if raw_eta is not None else None
                    if scan_eta is not None and scan_eta < 0:
                        scan_eta = None
            items.append(
                {
                    "warehouse_id": wid,
                    "name": str(wh.name or ""),
                    "container_count": _as_int(wh.container_count, 0),
                    "total_items": _as_int(wh.total_items, 0),
                    "material_count": material_counts.get(wid, 0),
                    "last_scan_time": _iso(wh.last_scan_time) or None,
                    "scan_status": scan_status,
                    "scan_progress": scan_progress,
                    "scan_scanned": scan_scanned,
                    "scan_total": scan_total,
                    "scan_items": scan_items,
                    "scan_speed": scan_speed,
                    "scan_eta_seconds": scan_eta,
                    "queue_position": queue_positions.get(wid),
                }
            )
        except Exception:
            continue

    return {"items": items, "total": len(items)}


# ──────────────────────────────────────────────
# 1.10 POST /api/app/warehouses/{warehouse_id}/scan-control — 仓库扫描控制（v0.5.0）
# ──────────────────────────────────────────────


class AppScanControlRequest(BaseModel):
    """scan-control 请求体：action 必填；start 需 bot_id；pause/resume/cancel 可带 queue_id。"""

    action: str = ""
    bot_id: Optional[str] = None
    queue_id: Optional[str] = None


_SCAN_CONTROL_SUCCESS_MESSAGE = {
    "pause": "扫描已暂停",
    "resume": "扫描已继续",
    "cancel": "扫描已取消",
}


@router.post("/warehouses/{warehouse_id}/scan-control")
async def post_app_warehouse_scan_control(
    warehouse_id: str,
    body: AppScanControlRequest,
    db: Session = Depends(get_db),
    _user=Depends(require_admin),
):
    """仓库扫描控制（v0.5.0）：语义照 socketio_handlers.scan_control。

    start → ScanQueueManager.enqueue(warehouse_id, bot_id)；
    pause/resume/cancel → 有 queue_id 用 queue_id，否则按 warehouse_id 找 active queue，
    再调 ScanQueueManager.control(queue_id, action)。
    """
    action = str(body.action or "").strip().lower()
    if action not in ("start", "pause", "resume", "cancel"):
        raise HTTPException(status_code=400, detail=f"非法扫描操作: {body.action}")

    bot_id = str(body.bot_id or "").strip()
    if action == "start" and not bot_id:
        raise HTTPException(status_code=400, detail="start 需要提供 bot_id")

    qm = _app_scan_queue_manager()
    if qm is None:
        raise HTTPException(status_code=503, detail="扫描队列管理器未初始化")

    try:
        if action == "start":
            result = await qm.enqueue(warehouse_id, bot_id)
            if not isinstance(result, dict):
                result = {}
            if result.get("ok"):
                queue_id = str(result.get("queue_id") or "")
                message = (
                    f"已加入扫描队列（queue={queue_id[:8]}）" if queue_id else "已加入扫描队列"
                )
                response = {"ok": True, "message": message}
                if queue_id:
                    response["queue_id"] = queue_id
                return response
            return {"ok": False, "message": result.get("error") or "入队失败"}

        queue_id = str(body.queue_id or "").strip()
        if not queue_id:
            try:
                q = (
                    db.query(ScanQueueModel)
                    .filter(
                        ScanQueueModel.warehouse_id == warehouse_id,
                        ScanQueueModel.status.in_(["pending", "running", "paused"]),
                    )
                    .order_by(ScanQueueModel.created_at.desc())
                    .first()
                )
                if q is not None:
                    queue_id = str(q.queue_id or "")
            except Exception:
                try:
                    db.rollback()
                except Exception:
                    pass

        if not queue_id:
            return {"ok": False, "message": "未找到活动的扫描任务"}

        result = await qm.control(queue_id, action)
        if not isinstance(result, dict):
            result = {}
        if result.get("ok"):
            return {
                "ok": True,
                "message": _SCAN_CONTROL_SUCCESS_MESSAGE.get(action, action),
            }
        return {"ok": False, "message": result.get("error") or "操作失败"}
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("app scan-control 失败: %s", exc)
        raise HTTPException(status_code=500, detail="扫描控制失败")


# ──────────────────────────────────────────────
# 通用 Bot RPC 代理（支持 mineflayer 与 rust_afk 全部功能方法）
# ──────────────────────────────────────────────
_APP_BOT_RPC_ALLOWLIST: set[str] = {
    # 基础 / 聊天 / 信息 / 集群
    "get_status", "get_position", "get_server_info", "get_memory",
    "swarm_list", "swarm_add", "swarm_remove",
    "send_chat", "run_command", "send_command_checked",
    # 插件与挂机热控
    "plugin_status", "plugin_configure",
    # 自动进食（副手 / 快捷栏 / 主背包）
    "auto_eat_status", "auto_eat_configure", "auto_eat_start", "auto_eat_stop", "eat_now",
    # 战斗 / 实体
    "get_nearby_entities", "attack", "attack_entity",
    "set_auto_attack", "combat_start", "set_combat_mode",
    "set_guard", "get_combat_status", "combat_status",
    "stop_combat", "combat_stop",
    # 自动追随玩家并坐到头上（Rust Bot；兼容 follow_* 别名）
    "follow_player_start", "follow_start",
    "follow_player_stop", "follow_stop",
    "follow_player_status", "follow_status",
    "follow_player_update", "follow_update",
    "follow_player_config", "follow_config",
    # 背包 / 容器 / 窗口
    "get_inventory", "get_inventory_snapshot", "select_hotbar_slot",
    "select_hotbar_item", "set_quick_bar_slot", "drop_held_item",
    "drop_item", "swap_hands", "click_slot", "click_window",
    "close_window", "open_container_at", "close_container",
    "get_container_snapshot", "withdraw_container_item",
    "deposit_container_item", "move_item", "use_item",
    "activate_item", "activate_block", "get_current_window",
    "equip_offhand", "consume_offhand", "ensure_standable", "scaffold_to",
    # 世界 / 方块 / 扫描
    "get_world_block_at", "place_block", "dig_block",
    "scan_nearby_blocks", "scan_loaded_containers", "scan_containers",
    "scan_region_blocks", "find_blocks", "enable_world",
    # 移动 / 寻路
    "move_to", "baritone_move", "walk_toward", "look_at",
    "get_player_state", "cancel_pathing", "cancel_move", "is_player_nearby",
    "set_control_state", "set_control", "look", "jump", "sneak",
    # 打印机引擎
    "printer_load_job", "printer_start", "printer_pause",
    "printer_resume", "printer_stop", "printer_status",
    "printer_drain_placed", "printer_clear_missing",
    "printer_config", "printer_unload",
    # 村民自动交易
    "villager_trade_scan", "villager_mount_nearest_minecart",
    "villager_trade_burst", "villager_trade_state",
    "villager_trade_cleanup",
    # 船只识别与上下船
    "scan_nearby_boats", "mount_boat", "dismount_vehicle", "dismount_boat",
    # Servux / 睡眠 / 时间
    "servux_handshake", "preview_container_at",
    "servux_entity_request", "preview_entity_at",
    "get_time_status", "find_bed", "sleep_at", "interact_bed", "wake_up",
    # 冰船竞速（兼容扩展）
    "iceboat_load_plan", "iceboat_start", "iceboat_stop",
    "iceboat_status", "iceboat_unload",
    # 挂机内置插件开关（auto_afk / auto_afkfarm / auto_afk_super / auto_respawn，默认关闭）
    "plugin_status", "plugin_configure",
}


class AppBotRpcRequest(BaseModel):
    method: str
    params: dict = Field(default_factory=dict)
    timeout: float = Field(default=15.0, ge=1.0, le=60.0)


_FOLLOW_START_METHODS = {"follow_player_start", "follow_start"}
_FOLLOW_STOP_METHODS = {"follow_player_stop", "follow_stop"}
_FOLLOW_STATUS_METHODS = {"follow_player_status", "follow_status"}
_FOLLOW_METHODS = (
    _FOLLOW_START_METHODS
    | _FOLLOW_STOP_METHODS
    | _FOLLOW_STATUS_METHODS
    | {"follow_player_update", "follow_update", "follow_player_config", "follow_config"}
)
_BOAT_METHODS = {"scan_nearby_boats", "mount_boat", "dismount_vehicle", "dismount_boat"}


def _lookup_online_player_position(player: str) -> Optional[dict]:
    """读取 BlueMap 监控缓存的在线玩家位置；不可用时返回 None（调用方继续用 Bot 实体追踪）。"""
    try:
        from vmtools_next.main import get_bluemap_monitor

        monitor = get_bluemap_monitor()
        if monitor is not None and hasattr(monitor, "get_player_position"):
            pos = monitor.get_player_position(player)
            if isinstance(pos, dict):
                return pos
    except Exception as exc:
        logger.debug("lookup online player position failed: %s", exc)
    return None


def _update_follow_feeder(
    instance_id: str,
    bot_id: str,
    pool: Any,
    method: str,
    params: dict,
    resp: Any,
) -> None:
    """按追随 RPC 结果启动/停止 BlueMap 坐标喂送任务（仅 Rust Bot 支持 follow_* 方法）。"""
    try:
        from vmtools_next.core.follow_player_feeder import get_follow_feeder

        feeder = get_follow_feeder()
        if method in _FOLLOW_STOP_METHODS:
            feeder.stop(instance_id)
            return
        is_start = method in _FOLLOW_START_METHODS
        is_status = method in _FOLLOW_STATUS_METHODS
        if not (is_start or is_status):
            return
        if not isinstance(resp, dict) or resp.get("success") is False or not resp.get("enabled"):
            if feeder.is_running(instance_id):
                feeder.stop(instance_id)
            return
        # 仅在显式开启外部 BlueMap 坐标引导时才喂送地图网站坐标，避免延迟导致在旧位置打转
        use_external = bool(
            resp.get("use_external_pos")
            if "use_external_pos" in resp
            else params.get("use_external_pos", False)
        )
        if not use_external:
            if feeder.is_running(instance_id):
                feeder.stop(instance_id)
            return
        player = str(
            resp.get("player")
            or params.get("player")
            or params.get("name")
            or params.get("target")
            or ""
        ).strip()
        if not player or not bot_id:
            if is_start:
                feeder.stop(instance_id)
            return
        # 状态轮询不重置已有同目标喂送任务的周期
        if (
            is_status
            and feeder.is_running(instance_id)
            and (feeder.target_of(instance_id) or "").strip().lower() == player.lower()
        ):
            return
        feeder.start(
            instance_id,
            bot_id=bot_id,
            player=player,
            get_client=lambda: pool.get_client(bot_id),
            get_position=_lookup_online_player_position,
        )
    except Exception as exc:
        logger.debug("update follow feeder failed: %s", exc)


@router.post("/bots/{instance_id}/rpc")
async def app_bot_rpc(
    instance_id: str,
    body: AppBotRpcRequest,
    db: Session = Depends(get_db),
    _user=Depends(require_admin),
):
    """统一 Bot RPC 代理（管理员）：透明转发至对应 mineflayer / rust_afk 实例 WS。"""
    method = str(body.method or "").strip()
    if method not in _APP_BOT_RPC_ALLOWLIST:
        raise HTTPException(status_code=400, detail=f"不支持的 RPC 方法: {method}")

    inst = (
        db.query(MccInstanceModel)
        .filter(
            MccInstanceModel.instance_id == instance_id,
            MccInstanceModel.deleted_at.is_(None),
        )
        .first()
    )
    if inst is None:
        raise HTTPException(status_code=404, detail="Bot 实例不存在")

    engine = str(inst.bot_engine or "")
    if engine not in ("mineflayer", "rust_afk"):
        raise HTTPException(status_code=400, detail=f"当前引擎 {engine} 不支持 Bot RPC")

    bot_id = str(inst.bot_id or inst.slug or inst.instance_id)
    from vmtools_next.main import get_pool_for_engine

    pool = get_pool_for_engine(engine)
    client = pool.get_client(bot_id) if pool is not None else None
    if client is None or not getattr(client, "is_connected", False):
        raise HTTPException(status_code=503, detail="Bot 当前未连接 WS，请先启动实例")

    try:
        params = dict(body.params or {})
        if method in _FOLLOW_METHODS and bot_id:
            params.setdefault("bot_id", bot_id)
        if method in _BOAT_METHODS and bot_id:
            params.setdefault("bot_id", bot_id)
        if method in _FOLLOW_START_METHODS:
            want_external = bool(
                params.get("use_external_pos")
                if "use_external_pos" in params
                else params.get("external_pos", False)
            )
            player_name = str(
                params.get("player") or params.get("name") or params.get("target") or ""
            ).strip()
            if want_external and player_name and not all(k in params for k in ("x", "y", "z")):
                pos = _lookup_online_player_position(player_name)
                if pos:
                    params["x"] = pos["x"]
                    params["y"] = pos["y"]
                    params["z"] = pos["z"]
                    params.setdefault("world", pos.get("world") or "")
        resp = await client._send_request(method, params, timeout=float(body.timeout))
        if method in _FOLLOW_METHODS:
            _update_follow_feeder(instance_id, bot_id, pool, method, params, resp)
            try:
                from vmtools_next.core.follow_coordinator import get_follow_coordinator

                coord = get_follow_coordinator()
                ok_resp = isinstance(resp, dict) and resp.get("success", True) is not False
                if ok_resp and method in _FOLLOW_START_METHODS:
                    target_p = str(resp.get("player") or params.get("player") or params.get("name") or params.get("target") or "").strip()
                    if target_p:
                        coord.history.record_follow(
                            target_p,
                            formation=str(resp.get("formation") or params.get("formation") or "stack"),
                            formation_spacing=resp.get("formation_spacing") or params.get("formation_spacing"),
                            distance=resp.get("stop_distance") or params.get("distance"),
                            use_tpask=bool(resp.get("use_tpask", params.get("tpask", True))),
                            use_external_pos=bool(resp.get("use_external_pos", params.get("use_external_pos", False))),
                            bot_ids=[instance_id],
                            merge_bots=True,
                        )
                    await coord.sync_now()
                elif ok_resp and method in _FOLLOW_STOP_METHODS:
                    await coord.sync_now()
                elif ok_resp and method in ("follow_player_config", "follow_config"):
                    target_p = str(resp.get("player") or "").strip()
                    if target_p and params.get("formation"):
                        coord.set_target_config(
                            target_p,
                            formation=str(params.get("formation")),
                            formation_spacing=params.get("formation_spacing"),
                        )
                        coord.history.update_formation(
                            target_p,
                            str(params.get("formation")),
                            params.get("formation_spacing"),
                        )
            except Exception as coord_exc:
                logger.debug("follow coordinator rpc hook failed: %s", coord_exc)
        return {
            "ok": True,
            "success": True,
            "engine": engine,
            "bot_id": bot_id,
            "method": method,
            "result": resp,
            "data": resp,
        }
    except Exception as exc:
        logger.warning("app_bot_rpc failed bot=%s method=%s err=%s", bot_id, method, exc)
        return {
            "ok": False,
            "success": False,
            "engine": engine,
            "bot_id": bot_id,
            "method": method,
            "error": str(exc),
        }


# ─────────────────────── 自动追随玩家统一管理 ───────────────────────

_VALID_FOLLOW_FORMATIONS = {"stack", "trail", "crowd", "line", "v_shape"}


class AppFollowBatchStartRequest(BaseModel):
    player: str = Field(..., min_length=1, max_length=32)
    instance_ids: list[str] = Field(..., min_length=1, max_length=32)
    distance: float = Field(default=2.0, ge=1.0, le=6.0)
    use_tpask: bool = True
    use_external_pos: bool = False
    formation: str = Field(default="stack", max_length=24)
    formation_spacing: float = Field(default=1.8, ge=0.8, le=6.0)


class AppFollowFormationRequest(BaseModel):
    formation: str = Field(..., min_length=1, max_length=24)
    player: Optional[str] = Field(default=None, max_length=32)
    instance_ids: list[str] = Field(default_factory=list, max_length=64)
    formation_spacing: Optional[float] = Field(default=None, ge=0.8, le=6.0)


class AppFollowBatchStopRequest(BaseModel):
    instance_ids: list[str] = Field(default_factory=list, max_length=64)
    player: Optional[str] = Field(default=None, max_length=32)


def _lookup_bluemap_online_names() -> list[str]:
    """读取 BlueMap 监控缓存的在线玩家名（不可用时返回空列表）。"""
    try:
        from vmtools_next.main import get_bluemap_monitor

        monitor = get_bluemap_monitor()
        if monitor is not None and isinstance(getattr(monitor, "_previous_players", None), dict):
            return [
                str(p.get("name") or k).strip()
                for k, p in monitor._previous_players.items()
                if isinstance(p, dict) and str(p.get("name") or k).strip()
            ]
    except Exception:
        pass
    return []


def _summarize_follow_overview(
    bots: list[dict],
    extra_online_players: Optional[list[str]] = None,
) -> dict:
    """将多个 Rust Bot 的追随状态聚合成被追随者分组、在线玩家与统计摘要。"""
    online_by_lower: dict[str, str] = {}
    for name in (extra_online_players or []):
        clean = str(name or "").strip()
        if clean:
            online_by_lower.setdefault(clean.lower(), clean)

    target_buckets: dict[str, dict] = {}
    connected_bots = 0
    following_bots = 0
    riding_bots = 0
    sneaking_bots = 0

    for item in bots:
        if item.get("ws_connected"):
            connected_bots += 1
        st = item.get("follow") or {}
        if not isinstance(st, dict):
            st = {}
        for name in (st.get("online_players") or []):
            clean = str(name or "").strip()
            if clean:
                online_by_lower.setdefault(clean.lower(), clean)
        if not st.get("enabled"):
            continue
        following_bots += 1
        state = str(st.get("state") or "").strip().lower()
        is_riding = bool(st.get("riding_target"))
        is_sneaking = bool(st.get("sneaking_to_unmount")) or state in ("unmounting_sneak", "unmounting_stand")
        if is_riding:
            riding_bots += 1
        if is_sneaking:
            sneaking_bots += 1
        target_name = str(st.get("player") or "").strip()
        if not target_name:
            continue
        key = target_name.lower()
        bucket = target_buckets.get(key)
        if bucket is None:
            bucket = {
                "player": target_name,
                "online": key in online_by_lower,
                "bot_count": 0,
                "riding_count": 0,
                "pathing_count": 0,
                "sneaking_count": 0,
                "tpask_count": 0,
                "formation": str(st.get("formation") or "stack"),
                "formation_spacing": float(st.get("formation_spacing") or 1.8),
                "bots": [],
            }
            target_buckets[key] = bucket
        bucket["bot_count"] += 1
        if is_riding:
            bucket["riding_count"] += 1
        elif is_sneaking:
            bucket["sneaking_count"] += 1
        elif state in ("pathing", "pathing_partial", "path_waiting", "in_range_waiting", "in_formation", "interacting", "switching_hand", "clearing_hand"):
            bucket["pathing_count"] += 1
        elif state == "tpask_requested":
            bucket["tpask_count"] += 1
        bucket["bots"].append({
            "instance_id": item.get("instance_id"),
            "bot_id": item.get("bot_id"),
            "display_name": item.get("display_name") or item.get("slug") or item.get("bot_id"),
            "state": state,
            "riding_target": is_riding,
            "sneaking_to_unmount": is_sneaking,
            "sprinting": bool(st.get("sprinting")),
            "formation": str(st.get("formation") or "stack"),
            "formation_index": int(st.get("formation_index") or 0),
            "formation_total": int(st.get("formation_total") or 1),
            "formation_spacing": float(st.get("formation_spacing") or 1.8),
            "trail_points": int(st.get("trail_points") or 0),
            "target_source": str(st.get("target_source") or "none"),
            "target_entity_visible": bool(st.get("target_entity_visible")),
            "distance": st.get("distance"),
            "mount_count": int(st.get("mount_count") or 0),
            "dismount_count": int(st.get("dismount_count") or 0),
            "unmount_sneak_count": int(st.get("unmount_sneak_count") or 0),
            "tpask_attempts": int(st.get("tpask_attempts") or 0),
            "last_error": str(st.get("last_error") or ""),
        })

    for key, bucket in target_buckets.items():
        bucket["online"] = key in online_by_lower
        bucket["bots"].sort(key=lambda b: (int(b.get("formation_index") or 0), str(b.get("display_name") or "").lower()))

    targets = sorted(
        target_buckets.values(),
        key=lambda t: (-int(t["bot_count"]), str(t["player"]).lower()),
    )
    online_players = sorted(online_by_lower.values(), key=lambda s: s.lower())
    return {
        "summary": {
            "total_bots": len(bots),
            "connected_bots": connected_bots,
            "following_bots": following_bots,
            "riding_bots": riding_bots,
            "sneaking_bots": sneaking_bots,
            "target_count": len(targets),
        },
        "bots": bots,
        "targets": targets,
        "online_players": online_players,
    }


def _load_rust_instances(db: Session) -> list[MccInstanceModel]:
    rows = (
        db.query(MccInstanceModel)
        .filter(
            MccInstanceModel.deleted_at.is_(None),
            MccInstanceModel.bot_engine == "rust_afk",
        )
        .all()
    )
    return sorted(
        rows,
        key=lambda i: (str(i.display_name or i.slug or i.bot_id or "").lower(), str(i.instance_id)),
    )


@router.get("/follow/overview")
async def app_follow_overview(
    force: bool = False,
    _user=Depends(require_admin),
):
    """聚合全部 Rust Bot 的自动追随状态、被追随玩家分组、追随历史与在线玩家列表（优先秒回协调器实时快照）。"""
    from vmtools_next.core.follow_coordinator import get_follow_coordinator

    coord = get_follow_coordinator()
    bots, snapshot_age_ms = await coord.get_snapshot(max_age_s=0.0 if force else 1.2)
    data = _summarize_follow_overview(bots, extra_online_players=_lookup_bluemap_online_names())
    history = coord.history.list_history()
    last_followed = history[0] if history else None
    return {
        "ok": True,
        "success": True,
        "snapshot_age_ms": snapshot_age_ms,
        "last_followed": last_followed,
        "history": history,
        **data,
    }


@router.get("/follow/history")
async def app_follow_history(_user=Depends(require_admin)):
    """查询追随历史（按最近时间倒序，第 1 条即上一个追随过的玩家）。"""
    from vmtools_next.core.follow_coordinator import get_follow_coordinator

    history = get_follow_coordinator().history.list_history()
    return {
        "ok": True,
        "success": True,
        "last_followed": history[0] if history else None,
        "history": history,
    }


@router.delete("/follow/history")
async def app_follow_history_delete(
    player: Optional[str] = None,
    _user=Depends(require_admin),
):
    """删除单条追随历史（指定 player）或清空全部历史。"""
    from vmtools_next.core.follow_coordinator import get_follow_coordinator

    store = get_follow_coordinator().history
    if player and str(player).strip():
        removed = store.remove(str(player).strip())
        return {"ok": True, "success": True, "removed": 1 if removed else 0, "history": store.list_history()}
    removed = store.clear()
    return {"ok": True, "success": True, "removed": removed, "history": store.list_history()}


@router.post("/follow/resume-last")
async def app_follow_resume_last(
    db: Session = Depends(get_db),
    _user=Depends(require_admin),
):
    """一键恢复追随上一个追随过的玩家（自动沿用上次队形、间距、距离与仍在线的 Bot）。"""
    from vmtools_next.core.follow_coordinator import get_follow_coordinator
    from vmtools_next.main import get_pool_for_engine

    coord = get_follow_coordinator()
    last = coord.history.get_last()
    if not last:
        return {"ok": False, "success": False, "error": "暂无追随历史记录", "started": 0, "failed": 0, "results": []}

    pool = get_pool_for_engine("rust_afk")
    instances = _load_rust_instances(db)
    online_ids: list[str] = []
    for inst in instances:
        bot_id = str(inst.bot_id or inst.slug or inst.instance_id)
        client = pool.get_client(bot_id) if pool is not None else None
        if client is not None and getattr(client, "is_connected", False):
            online_ids.append(inst.instance_id)

    prev_ids = [iid for iid in (last.get("bot_ids") or []) if iid in online_ids]
    target_ids = prev_ids if prev_ids else online_ids[:1]
    if not target_ids:
        return {"ok": False, "success": False, "error": "当前没有在线的 Rust Bot", "started": 0, "failed": 0, "results": []}

    req = AppFollowBatchStartRequest(
        player=str(last["player"]),
        instance_ids=target_ids,
        distance=float(last.get("distance") or 2.0),
        use_tpask=bool(last.get("use_tpask", True)),
        use_external_pos=bool(last.get("use_external_pos", False)),
        formation=str(last.get("formation") or "stack"),
        formation_spacing=float(last.get("formation_spacing") or 1.8),
    )
    return await app_follow_batch_start(req, db=db, _user=_user)


@router.post("/follow/batch-start")
async def app_follow_batch_start(
    body: AppFollowBatchStartRequest,
    db: Session = Depends(get_db),
    _user=Depends(require_admin),
):
    """批量指派/增派多个 Rust Bot 追随同一位玩家，完成后立即经协调器统一重排全组槽位。"""
    import asyncio

    player = str(body.player or "").strip()
    if not player or any(ch.isspace() or ord(ch) < 32 for ch in player):
        raise HTTPException(status_code=400, detail="目标玩家名非法")

    want_ids = list(dict.fromkeys(str(i).strip() for i in body.instance_ids if str(i).strip()))
    if not want_ids:
        raise HTTPException(status_code=400, detail="请至少选择一个 Bot")
    formation = str(body.formation or "stack").strip().lower()
    if formation not in _VALID_FOLLOW_FORMATIONS:
        raise HTTPException(status_code=400, detail=f"不支持的队形: {formation}")
    spacing = max(0.8, min(6.0, float(body.formation_spacing)))

    from vmtools_next.core.follow_coordinator import get_follow_coordinator
    from vmtools_next.main import get_pool_for_engine

    coord = get_follow_coordinator()
    coord.set_target_config(player, formation=formation, formation_spacing=spacing)

    pool = get_pool_for_engine("rust_afk")
    inst_map = {i.instance_id: i for i in _load_rust_instances(db)}

    # 合并组内已在追随同一玩家的 Bot，避免增派时新 Bot 抢占 0 号位
    snap_bots, _ = await coord.get_snapshot(max_age_s=2.0)
    existing_ids = [
        str(b.get("instance_id") or "")
        for b in snap_bots
        if b.get("ws_connected")
        and isinstance(b.get("follow"), dict)
        and b["follow"].get("enabled")
        and str(b["follow"].get("player") or "").strip().lower() == player.lower()
    ]
    merged_ids = list(dict.fromkeys(existing_ids + want_ids))
    merged_ids.sort(
        key=lambda iid: (
            str(inst_map[iid].display_name or inst_map[iid].slug or iid).lower()
            if iid in inst_map
            else iid.lower(),
            iid,
        )
    )
    slot_map = {iid: idx for idx, iid in enumerate(merged_ids)}
    total_count = len(merged_ids)

    async def _start_one(iid: str) -> dict:
        inst = inst_map.get(iid)
        if inst is None:
            return {"instance_id": iid, "ok": False, "error": "实例不存在或不是 Rust Bot"}
        bot_id = str(inst.bot_id or inst.slug or inst.instance_id)
        client = pool.get_client(bot_id) if pool is not None else None
        if client is None or not getattr(client, "is_connected", False):
            return {"instance_id": iid, "bot_id": bot_id, "ok": False, "error": "Bot 当前未连接 WS"}
        params: dict[str, Any] = {
            "bot_id": bot_id,
            "player": player,
            "distance": max(1.0, min(6.0, float(body.distance))),
            "tpask": bool(body.use_tpask),
            "use_external_pos": bool(body.use_external_pos),
            "formation": formation,
            "formation_index": slot_map.get(iid, 0),
            "formation_total": total_count,
            "formation_spacing": spacing,
        }
        if body.use_external_pos:
            pos = _lookup_online_player_position(player)
            if pos:
                params["x"] = pos["x"]
                params["y"] = pos["y"]
                params["z"] = pos["z"]
                params["world"] = pos.get("world") or ""
        try:
            resp = await client._send_request("follow_player_start", params, timeout=8.0)
            ok = isinstance(resp, dict) and resp.get("success", True) is not False
            if ok:
                _update_follow_feeder(iid, bot_id, pool, "follow_player_start", params, resp)
            err = "" if ok else str((resp or {}).get("error") or (resp or {}).get("reason") or "开启失败")
            return {"instance_id": iid, "bot_id": bot_id, "ok": ok, "error": err, "follow": resp if ok else None}
        except Exception as exc:
            return {"instance_id": iid, "bot_id": bot_id, "ok": False, "error": str(exc)}

    results = list(await asyncio.gather(*(_start_one(iid) for iid in want_ids)))
    started_ids = [r["instance_id"] for r in results if r["ok"]]
    started = len(started_ids)
    failed = len(results) - started
    if started > 0:
        coord.history.record_follow(
            player,
            formation=formation,
            formation_spacing=spacing,
            distance=float(body.distance),
            use_tpask=bool(body.use_tpask),
            use_external_pos=bool(body.use_external_pos),
            bot_ids=list(dict.fromkeys(existing_ids + started_ids)),
            merge_bots=False,
        )
        await coord.sync_now()
    return {
        "ok": started > 0 or failed == 0,
        "success": started > 0 or failed == 0,
        "player": player,
        "formation": formation,
        "formation_spacing": spacing,
        "started": started,
        "failed": failed,
        "results": results,
    }


@router.post("/follow/formation")
async def app_follow_set_formation(
    body: AppFollowFormationRequest,
    db: Session = Depends(get_db),
    _user=Depends(require_admin),
):
    """实时切换多 Bot 追随队形与间距（无需停止/重启追随），自动按顺序分配槽位并同步历史默认队形。"""
    import asyncio

    formation = str(body.formation or "").strip().lower()
    if formation not in _VALID_FOLLOW_FORMATIONS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的队形: {formation}（可选 stack / trail / crowd / line / v_shape）",
        )

    from vmtools_next.core.follow_coordinator import get_follow_coordinator
    from vmtools_next.main import get_pool_for_engine

    coord = get_follow_coordinator()
    if body.player and str(body.player).strip():
        coord.set_target_config(
            str(body.player).strip(),
            formation=formation,
            formation_spacing=body.formation_spacing,
        )
        coord.history.update_formation(
            str(body.player).strip(),
            formation,
            body.formation_spacing,
        )

    pool = get_pool_for_engine("rust_afk")
    instances = _load_rust_instances(db)
    inst_map = {i.instance_id: i for i in instances}

    want_ids = list(dict.fromkeys(str(i).strip() for i in (body.instance_ids or []) if str(i).strip()))
    filter_player = str(body.player or "").strip().lower()

    if want_ids:
        target_ids = [iid for iid in want_ids if iid in inst_map]
    else:
        async def _match_one(inst: MccInstanceModel) -> Optional[str]:
            bot_id = str(inst.bot_id or inst.slug or inst.instance_id)
            client = pool.get_client(bot_id) if pool is not None else None
            if client is None or not getattr(client, "is_connected", False):
                return None
            try:
                resp = await client._send_request("follow_player_status", {"bot_id": bot_id}, timeout=2.0)
                if not isinstance(resp, dict) or not resp.get("enabled"):
                    return None
                if filter_player and str(resp.get("player") or "").strip().lower() != filter_player:
                    return None
                return inst.instance_id
            except Exception:
                return None

        found = await asyncio.gather(*(_match_one(i) for i in instances)) if instances else []
        target_ids = [iid for iid in found if iid]

    # 按实例展示名稳定排序，保证每次切换队形时槽位顺序清晰一致
    target_ids.sort(key=lambda iid: (str(inst_map[iid].display_name or inst_map[iid].slug or iid).lower(), iid))
    total = len(target_ids)
    if total == 0:
        return {
            "ok": False,
            "success": False,
            "formation": formation,
            "updated": 0,
            "failed": 0,
            "error": "未找到匹配的追随中 Bot",
            "results": [],
        }

    async def _apply_one(idx: int, iid: str) -> dict:
        inst = inst_map[iid]
        bot_id = str(inst.bot_id or inst.slug or inst.instance_id)
        client = pool.get_client(bot_id) if pool is not None else None
        if client is None or not getattr(client, "is_connected", False):
            return {"instance_id": iid, "bot_id": bot_id, "ok": False, "error": "Bot 当前未连接 WS"}
        params: dict[str, Any] = {
            "bot_id": bot_id,
            "formation": formation,
            "formation_index": idx,
            "formation_total": total,
        }
        if body.formation_spacing is not None:
            params["formation_spacing"] = max(0.8, min(6.0, float(body.formation_spacing)))
        try:
            resp = await client._send_request("follow_player_config", params, timeout=5.0)
            ok = isinstance(resp, dict) and resp.get("success", True) is not False
            err = "" if ok else str((resp or {}).get("error") or (resp or {}).get("reason") or "切换队形失败")
            return {"instance_id": iid, "bot_id": bot_id, "ok": ok, "error": err, "slot": idx, "total": total}
        except Exception as exc:
            return {"instance_id": iid, "bot_id": bot_id, "ok": False, "error": str(exc)}

    results = list(await asyncio.gather(*(_apply_one(idx, iid) for idx, iid in enumerate(target_ids))))
    updated = sum(1 for r in results if r["ok"])
    failed = len(results) - updated
    await coord.sync_now()
    return {
        "ok": updated > 0 or failed == 0,
        "success": updated > 0 or failed == 0,
        "formation": formation,
        "formation_spacing": body.formation_spacing,
        "updated": updated,
        "failed": failed,
        "results": results,
    }


@router.post("/follow/batch-stop")
async def app_follow_batch_stop(
    body: AppFollowBatchStopRequest,
    db: Session = Depends(get_db),
    _user=Depends(require_admin),
):
    """批量停止追随：完成后立即触发协调器让组内剩余 Bot 自动补位重排。"""
    import asyncio

    from vmtools_next.core.follow_coordinator import get_follow_coordinator
    from vmtools_next.main import get_pool_for_engine

    coord = get_follow_coordinator()
    pool = get_pool_for_engine("rust_afk")
    instances = _load_rust_instances(db)
    inst_map = {i.instance_id: i for i in instances}

    want_ids = list(dict.fromkeys(str(i).strip() for i in (body.instance_ids or []) if str(i).strip()))
    filter_player = str(body.player or "").strip().lower()

    target_ids: list[str]
    if want_ids:
        target_ids = want_ids
    else:
        async def _check_one(inst: MccInstanceModel) -> Optional[str]:
            bot_id = str(inst.bot_id or inst.slug or inst.instance_id)
            client = pool.get_client(bot_id) if pool is not None else None
            if client is None or not getattr(client, "is_connected", False):
                return None
            try:
                resp = await client._send_request("follow_player_status", {"bot_id": bot_id}, timeout=2.0)
                if not isinstance(resp, dict) or not resp.get("enabled"):
                    return None
                if filter_player and str(resp.get("player") or "").strip().lower() != filter_player:
                    return None
                return inst.instance_id
            except Exception:
                return None

        found = await asyncio.gather(*(_check_one(i) for i in instances)) if instances else []
        target_ids = [iid for iid in found if iid]

    async def _stop_one(iid: str) -> dict:
        inst = inst_map.get(iid)
        if inst is None:
            return {"instance_id": iid, "ok": False, "error": "实例不存在或不是 Rust Bot"}
        bot_id = str(inst.bot_id or inst.slug or inst.instance_id)
        client = pool.get_client(bot_id) if pool is not None else None
        if client is None or not getattr(client, "is_connected", False):
            return {"instance_id": iid, "bot_id": bot_id, "ok": False, "error": "Bot 当前未连接 WS"}
        try:
            resp = await client._send_request("follow_player_stop", {"bot_id": bot_id}, timeout=6.0)
            _update_follow_feeder(iid, bot_id, pool, "follow_player_stop", {}, resp)
            ok = isinstance(resp, dict) and resp.get("success", True) is not False
            err = "" if ok else str((resp or {}).get("error") or "停止失败")
            return {"instance_id": iid, "bot_id": bot_id, "ok": ok, "error": err}
        except Exception as exc:
            return {"instance_id": iid, "bot_id": bot_id, "ok": False, "error": str(exc)}

    results = list(await asyncio.gather(*(_stop_one(iid) for iid in target_ids))) if target_ids else []
    stopped = sum(1 for r in results if r["ok"])
    failed = len(results) - stopped
    await coord.sync_now()
    return {
        "ok": True,
        "success": True,
        "stopped": stopped,
        "failed": failed,
        "results": results,
    }
