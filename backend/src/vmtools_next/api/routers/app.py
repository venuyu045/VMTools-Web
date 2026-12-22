"""安卓 APP 第一版（v0.1.0）只读 BFF 聚合接口。

契约见：_work/android_app_discussion_2026-12-21/09-安卓APP第一版-实施方案-2026-12-22.md §1

设计约束（逐条照做）：
- 全部端点 ``Depends(require_admin)``（admin / site_admin 可访问）。
- 只读薄层：只查询 + 聚合，不写库。
- 空库 / 无协调器 / 协调器异常 → 返回空值或 0，绝不 500。
- 字段严格白名单：不返回任何敏感配置（如 ``mcp_auth_token_secret``）。

端点一览：
- GET /api/app/home/summary                          主页一屏
- GET /api/app/mf-bots                               MF Bot 管理（mineflayer 引擎）
- GET /api/app/mcc-instances                         MCC 管理（mcc 引擎，同结构）
- GET /api/app/map-art/tasks                         地图画任务列表（≤20 条）
- GET /api/app/map-art/tasks/{task_id}/summary       地图画建造屏
- GET /api/app/map-art/tasks/{task_id}/preview       2D 本地预览（降采样 + runs）
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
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
from vmtools_next.data.models.logistics import MccBotModel
from vmtools_next.data.models.mcc_remote import MccInstanceModel
from vmtools_next.data.models.warehouse import WarehouseModel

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
    """eta_seconds = int((total - placed) / rate)，rate>0 时才算；否则 0。"""
    try:
        r = float(rate or 0)
        if r <= 0:
            return 0
        remain = max(0, int(total or 0) - int(placed or 0))
        return int(remain / r)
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


def _home_quick(db: Session) -> dict:
    return {
        "mf_bots": _instance_counts(db, "mineflayer"),
        "mcc_instances": _instance_counts(db, "mcc"),
        "dispatch_queue": _scalar_int(
            db,
            db.query(func.count(DispatchTaskQueue.id)).filter(
                DispatchTaskQueue.status == "queued"
            ),
        ),
        "map_art_running": _scalar_int(
            db,
            db.query(func.count(MapArtTask.task_id)).filter(MapArtTask.status == "running"),
        ),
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
    """current_task 选取：优先 status==running 的最近 updated 一条；否则最近一条非 completed 的。"""
    try:
        order = (func.coalesce(MapArtTask.updated_at, MapArtTask.created_at).desc(),)
        task = (
            db.query(MapArtTask)
            .filter(MapArtTask.status == "running")
            .order_by(*order)
            .first()
        )
        if task is not None:
            return task
        return (
            db.query(MapArtTask)
            .filter(MapArtTask.status != "completed")
            .order_by(*order)
            .first()
        )
    except Exception:
        return None


def _current_task_payload(db: Session) -> Optional[dict]:
    task = _pick_current_map_art_task(db)
    if task is None:
        return None
    try:
        lp = _live_progress(task.task_id)
        placed, total = _live_placed_total(lp, task)
        rate = _live_rate(lp)
        return {
            "task_id": task.task_id,
            "name": task.name or "",
            "status": task.status or "",
            "percent": _percent(placed, total),
            "placed": placed,
            "total": total,
            "rate": rate,
            "eta_seconds": _eta_seconds(placed, total, rate),
            "size_x": _as_int(task.projection_size_x),
            "size_z": _as_int(task.projection_size_z),
            "bot_name": _first_bot_name_for_task(db, task.task_id, lp),
        }
    except Exception:
        # 任何字段异常都不让主页 500：退回只有标识的骨架
        return {
            "task_id": getattr(task, "task_id", ""),
            "name": getattr(task, "name", "") or "",
            "status": getattr(task, "status", "") or "",
            "percent": 0.0,
            "placed": 0,
            "total": 0,
            "rate": 0.0,
            "eta_seconds": 0,
            "size_x": 0,
            "size_z": 0,
            "bot_name": "",
        }


def _activity_text(name: str, status: str, bot_name: str) -> str:
    """用任务 name/status 拼一条最近动态文案（无专用日志表时的回退）。"""
    status = (status or "").lower()
    prefix = f"{bot_name} " if bot_name else ""
    if status == "running":
        return f"{prefix}开始「{name}」地图画建造"
    if status == "completed":
        return f"「{name}」地图画建造完成"
    if status == "failed":
        return f"「{name}」地图画建造失败"
    if status == "cancelled":
        return f"「{name}」地图画建造已取消"
    if status == "paused":
        return f"「{name}」地图画建造已暂停"
    if status == "pending":
        return f"「{name}」地图画建造排队中"
    if status == "draft":
        return f"「{name}」地图画已创建"
    return f"「{name}」地图画状态：{status or '未知'}"


def _recent_activity(db: Session) -> list[dict]:
    """最近 10 条动态：用最近的 MapArtTask updated_at + name/status 拼。"""
    try:
        tasks = (
            db.query(MapArtTask)
            .order_by(func.coalesce(MapArtTask.updated_at, MapArtTask.created_at).desc())
            .limit(10)
            .all()
        )
    except Exception:
        return []
    if not tasks:
        return []

    # 批量取每个任务第一个 bot_name（一次性查询，避免 N+1）
    bot_names: dict[str, str] = {}
    try:
        ids = [t.task_id for t in tasks]
        rows = (
            db.query(MapArtBotAssignment)
            .filter(MapArtBotAssignment.task_id.in_(ids))
            .order_by(MapArtBotAssignment.id)
            .all()
        )
        for row in rows:
            bot_names.setdefault(row.task_id, row.bot_name or row.bot_id or "")
    except Exception:
        bot_names = {}

    out: list[dict] = []
    for t in tasks:
        try:
            out.append(
                {
                    "kind": "map_art",
                    "text": _activity_text(
                        t.name or t.task_id or "",
                        t.status or "",
                        bot_names.get(t.task_id, ""),
                    ),
                    "time": _iso(t.updated_at or t.created_at),
                }
            )
        except Exception:
            continue
    return out


@router.get("/home/summary")
def get_home_summary(db: Session = Depends(get_db), _user=Depends(require_admin)):
    """主页一屏：stats + current_task + quick + recent_activity（全部防御式）。"""
    try:
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "stats": _home_stats(db),
            "current_task": _current_task_payload(db),
            "quick": _home_quick(db),
            "recent_activity": _recent_activity(db),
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
            "quick": {
                "mf_bots": {"online": 0, "total": 0},
                "mcc_instances": {"online": 0, "total": 0},
                "dispatch_queue": 0,
                "map_art_running": 0,
            },
            "recent_activity": [],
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


def _instance_item(
    instance: MccInstanceModel,
    snapshot: Optional[dict],
    bot: Optional[MccBotModel],
    task: Optional[dict],
) -> dict:
    """单个 MccInstanceModel → App 列表项（严格字段白名单，绝不带 secret）。"""
    # 在线状态：快照优先，无快照回退 MccBotModel.status == "online"
    if snapshot is not None:
        online = bool(snapshot.get("online"))
    elif bot is not None:
        online = (bot.status == "online")
    else:
        online = (instance.status == "running")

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
            if bot is None and inst.mc_username:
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
                "color_hex": m.color_hex or "",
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

        return {
            "task_id": task.task_id,
            "name": task.name or "",
            "status": lp.get("status") or task.status or "",
            "build_mode": resolve_build_mode(task),
            "pause_reason": getattr(task, "pause_reason", None),
            "error_message": task.error_message or lp.get("error_message") or "",
            "percent": _percent(placed, total),
            "placed": placed,
            "total": total,
            "verified": _as_int(verified),
            "rate": rate,
            "eta_seconds": _eta_seconds(placed, total, rate),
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
        color = color_map.get(block_key) or _gray_hash_color(block_key)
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
