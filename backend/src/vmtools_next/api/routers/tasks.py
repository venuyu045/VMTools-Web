"""任务中心聚合接口（只读）——统一展示地图画建造 + 物流任务。

2026-08-12 新增（实施计划阶段 1）：
- GET /api/tasks/overview：统一任务列表 + 统计 + Bot 执行视角数据
- 只读聚合，登录即可访问（get_current_user）；管理操作仍走各模块原 require_admin 接口
- 前端「任务中心」页（/tasks）数据源
"""
from __future__ import annotations

import json as _json
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_db, get_current_user, get_optional_user, require_admin
from vmtools_next.data.models.build_map_art import MapArtTask, MapArtBotAssignment
from vmtools_next.data.models.logistics import (
    LogisticsTaskRunModel, LogisticsTaskTemplateModel, MccBotModel,
)
from vmtools_next.core.bot_engine import resolve_bot_engine
from vmtools_next.infra.logging import get_logger

logger = get_logger("tasks_api")
router = APIRouter(prefix="/api/tasks", tags=["tasks"])


class ManualWorkUpdate(BaseModel):
    working: bool
    name: str = ""


class ScheduledTaskCreate(BaseModel):
    name: str
    task_type: str            # scan | logistics | map_art
    target_id: str
    bot_ids: list[str]
    schedule_kind: str        # once | daily | weekly
    run_at: Optional[str] = None   # once：ISO 时间
    schedule_time: str = ""        # daily/weekly：HH:MM
    schedule_weekday: int = 0      # weekly：0=周一 ~ 6=周日
    auto_manage: bool = True       # 执行时自动上线 bot、任务完成自动下线（2026-08-13）


class ScheduledTaskUpdate(BaseModel):
    enabled: Optional[bool] = None
    name: Optional[str] = None
    task_type: Optional[str] = None
    target_id: Optional[str] = None
    bot_ids: Optional[list[str]] = None
    schedule_kind: Optional[str] = None
    run_at: Optional[str] = None
    schedule_time: Optional[str] = None
    schedule_weekday: Optional[int] = None
    auto_manage: Optional[bool] = None


def _as_utc_naive(dt) -> Optional[datetime]:
    """统一转为 naive UTC（SQLite 存储的 datetime 无时区，避免 aware/naive 相减报错）。"""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _duration_seconds(started_at, finished_at) -> Optional[int]:
    s = _as_utc_naive(started_at)
    if s is None:
        return None
    # 2026-10-15 审查修复：datetime.utcnow() 在 Python 3.12 已标记弃用，
    # 且语义不如显式 aware→naive 转换清晰，统一改为 now(timezone.utc) 归一化。
    e = _as_utc_naive(finished_at) or datetime.now(timezone.utc).replace(tzinfo=None)
    return max(0, int((e - s).total_seconds()))

# ── 状态文案 ──────────────────────────────────────────────

_MAP_ART_STATUS_LABEL = {
    "draft": "草稿",
    "pending": "排队中",
    "running": "运行中",
    "paused": "已暂停",
    "completed": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
}

_LOGISTICS_STATUS_LABEL = {
    "pending": "排队中",
    "running": "运行中",
    "paused": "已暂停",
    "completed": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
}

_SCAN_STATUS_LABEL = {
    "pending": "排队中",
    "running": "运行中",
    "paused": "已暂停",
    "completed": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
}

_PROJECTION_STATUS_LABEL = {
    "draft": "草稿",
    "pending": "排队中",
    "running": "运行中",
    "paused": "已暂停",
    "completed": "已完成",
    "failed": "失败",
    "stopped": "已停止",
    "cancelled": "已取消",
}


def _iso(dt) -> Optional[str]:
    return dt.isoformat() if dt else None


# ── 地图画任务 → 统一结构 ────────────────────────────────

def _map_art_to_task(t: MapArtTask, assignments: list[MapArtBotAssignment]) -> dict:
    return {
        "type": "map_art",
        "id": t.task_id,
        "name": t.name or "未命名",
        "status": t.status,
        "status_label": _MAP_ART_STATUS_LABEL.get(t.status, t.status),
        "progress": {
            "placed": t.placed_blocks or 0,
            "total": t.total_blocks or 0,
        },
        "bots": [
            {
                "bot_id": a.bot_id,
                "bot_name": a.bot_name or a.bot_id,
                "state": a.state,
                "blocks_placed": a.blocks_placed or 0,
                "blocks_total": a.blocks_total or 0,
            }
            for a in assignments
        ],
        "engine": "mineflayer",  # 地图画仅支持 MF
        "detail_url": f"/map-art/{t.task_id}",
        # 暂停原因（2026-12-11 契约三.1）：PAUSED_BY_USER / PAUSED_BY_MAINTENANCE /
        # PAUSED_BY_DEATH_LOOP；无则 null。
        "pause_reason": getattr(t, "pause_reason", None),
        "created_at": _iso(t.created_at),
        "started_at": _iso(t.started_at),
        "finished_at": _iso(t.completed_at),
        "duration_seconds": _duration_seconds(t.started_at, t.completed_at),
    }


# ── 物流任务 → 统一结构 ──────────────────────────────────

def _resolve_engine_safe(db: Session, bot_id: str) -> str:
    """解析 bot 引擎，失败兜底 'unknown'（避免 db 缺失/查询异常）。"""
    if not bot_id:
        return "unknown"
    try:
        return resolve_bot_engine(bot_id, db)
    except Exception:
        return "unknown"


def _resolve_engines_bulk(db: Session, bot_ids) -> dict[str, str]:
    """批量解析 bot 引擎（一次查询，语义等价于逐个 ``resolve_bot_engine``）。

    性能：``resolve_bot_engine`` 每次都会查一次 ``mcc_instances``；
    「任务中心」聚合在循环里逐 run / 逐 bot 调用会退化成 N+1。此处一次性
    取回所有实例的 ``bot_engine``，未命中实例的 bot 按配置默认引擎兜底。
    """
    from vmtools_next.data.models.mcc_remote import MccInstanceModel
    from vmtools_next.config import get_config

    ids = {str(b) for b in bot_ids if b}
    found: dict[str, str] = {}
    if ids:
        rows = db.query(
            MccInstanceModel.bot_id, MccInstanceModel.bot_engine,
        ).filter(
            MccInstanceModel.bot_id.in_(ids),
            MccInstanceModel.deleted_at.is_(None),
        ).all()
        for bot_id, engine in rows:
            if bot_id and engine and bot_id not in found:
                found[bot_id] = engine

    from vmtools_next.core.bot_engine import ALL_BOT_ENGINES
    mf_cfg = get_config().mineflayer
    default_engine = getattr(mf_cfg, "default_engine", "mcc") or "mcc"
    if default_engine not in ALL_BOT_ENGINES:
        default_engine = "mcc"
    return {bid: found.get(bid, default_engine) for bid in ids}


def _dt_ts(dt) -> float:
    """把可空 datetime 安全转成时间戳用于排序（None/异常一律 0.0）。"""
    try:
        return dt.timestamp() if dt is not None else 0.0
    except Exception:
        return 0.0


def _batch_current_tasks(db: Session) -> dict[str, dict]:
    """批量计算每个 bot 的“当前系统工作”，语义与
    ``mcc_bot._get_bot_current_task`` 一致（优先级：手动 > 物流 > 地图画 > 仓库扫描）。

    整批一次预取（常量次 SQL），彻底消除「任务管理 / 状态总览」页逐 bot N+1。
    """
    from vmtools_next.data.models.warehouse import ScanQueueModel, WarehouseModel

    task_by_bot: dict[str, dict] = {}

    # 0) 手动标记「工作中」（优先级最高）
    for b in db.query(MccBotModel).filter(MccBotModel.manual_working.is_(True)).all():
        if b.bot_id:
            name = (b.manual_task_name or "").strip() or "手动工作"
            task_by_bot[b.bot_id] = {
                "type": "manual", "name": name, "status": "running", "progress": None,
            }

    # 1) 物流运行：每个 bot 只取最近一条 running/paused（对齐 started_at desc）
    runs = db.query(LogisticsTaskRunModel).filter(
        LogisticsTaskRunModel.status.in_(["running", "paused"]),
    ).all()
    if runs:
        latest_run: dict[str, LogisticsTaskRunModel] = {}
        for r in runs:
            if not r.bot_id:
                continue
            prev = latest_run.get(r.bot_id)
            if prev is None or _dt_ts(r.started_at) > _dt_ts(prev.started_at):
                latest_run[r.bot_id] = r
        tpl_ids = {r.template_id for r in latest_run.values() if r.template_id}
        tpl_names: dict[str, str] = {}
        if tpl_ids:
            for t in db.query(LogisticsTaskTemplateModel).filter(
                LogisticsTaskTemplateModel.template_id.in_(tpl_ids)
            ).all():
                tpl_names[t.template_id] = t.name or t.template_id
        for bot_id, r in latest_run.items():
            if bot_id in task_by_bot:
                continue
            task_by_bot[bot_id] = {
                "type": "logistics",
                "name": f"物流·{tpl_names.get(r.template_id, r.template_id)}",
                "status": r.status,
                "progress": r.progress,
            }

    # 2) 地图画：只取「任务仍在运行 + 分配未释放」的最新一条分配
    assigns = (
        db.query(MapArtBotAssignment)
        .join(MapArtTask, MapArtTask.task_id == MapArtBotAssignment.task_id)
        .filter(
            MapArtTask.status == "running",
            MapArtBotAssignment.state != "released",
        )
        .all()
    )
    if assigns:
        task_ids = {a.task_id for a in assigns}
        running_tasks: dict[str, MapArtTask] = {
            t.task_id: t
            for t in db.query(MapArtTask).filter(MapArtTask.task_id.in_(task_ids)).all()
        }
        latest_assign: dict[str, MapArtBotAssignment] = {}
        for a in assigns:
            if not a.bot_id or a.task_id not in running_tasks:
                continue
            prev = latest_assign.get(a.bot_id)
            if prev is None or (a.id or 0) > (prev.id or 0):
                latest_assign[a.bot_id] = a
        for bot_id, a in latest_assign.items():
            if bot_id in task_by_bot:
                continue
            task = running_tasks[a.task_id]
            progress = None
            if a.blocks_total:
                progress = round(a.blocks_placed / a.blocks_total * 100, 1)
            task_by_bot[bot_id] = {
                "type": "mapart", "name": f"地图画·{task.name}",
                "status": "running", "progress": progress,
            }

    # 2.5) 投影建造 2.0（仅 running/paused，优先级高于仓库扫描）
    try:
        from vmtools_next.data.models.projection_build import ProjectionBuildTask
        proj_tasks = db.query(ProjectionBuildTask).filter(
            ProjectionBuildTask.status.in_(["running", "paused"]),
        ).order_by(ProjectionBuildTask.updated_at.desc()).all()
        for pt in proj_tasks:
            if pt.bot_id and pt.bot_id not in task_by_bot:
                pct = None
                if pt.total_blocks:
                    pct = round((pt.placed_blocks or 0) / pt.total_blocks * 100, 1)
                task_by_bot[pt.bot_id] = {
                    "type": "projection",
                    "name": f"投影·{pt.name}",
                    "status": pt.status,
                    "progress": pct,
                }
    except Exception:
        pass

    # 3) 仓库扫描
    scans = db.query(ScanQueueModel).filter(
        ScanQueueModel.status.in_(["running", "paused"]),
    ).all()
    if scans:
        wh_ids = {s.warehouse_id for s in scans if s.warehouse_id}
        wh_names: dict[str, str] = {}
        if wh_ids:
            for w in db.query(WarehouseModel).filter(
                WarehouseModel.warehouse_id.in_(wh_ids)
            ).all():
                wh_names[w.warehouse_id] = w.name or w.warehouse_id
        for s in scans:
            if s.bot_id and s.bot_id not in task_by_bot:
                task_by_bot[s.bot_id] = {
                    "type": "scan",
                    "name": f"仓库扫描·{wh_names.get(s.warehouse_id, s.warehouse_id)}",
                    "status": s.status,
                    "progress": s.progress,
                }

    return task_by_bot


def _logistics_to_task(r: LogisticsTaskRunModel, template_name: str, engine: str) -> dict:
    return {
        "type": "logistics",
        "id": r.run_id,
        "name": template_name or "未命名物流任务",
        "status": r.status,
        "status_label": _LOGISTICS_STATUS_LABEL.get(r.status, r.status),
        "progress": {
            "percent": round((r.progress or 0.0) * 100, 1),
        },
        "bots": [
            {"bot_id": r.bot_id, "bot_name": r.bot_id, "state": r.current_state or "IDLE"},
        ],
        "engine": engine,
        "detail_url": "/logistics/runs",
        "current_state": r.current_state,
        "loop_count": r.loop_count or 0,
        "error_message": r.error_message,
        # 物流任务无暂停原因字段（契约要求每 task 都有 pause_reason，补 null 对齐前端）
        "pause_reason": None,
        "created_at": _iso(r.started_at),
        "started_at": _iso(r.started_at),
        "finished_at": _iso(r.finished_at),
        "duration_seconds": _duration_seconds(r.started_at, r.finished_at),
    }


@router.get("/overview")
def tasks_overview(
    db: Session = Depends(get_db),
    user=Depends(get_optional_user),
):
    """任务中心聚合：地图画 + 物流 + 仓库扫描统一列表、统计、Bot 执行视角。"""
    # 地图画任务（含 bot 分配，取最近 100 条）
    map_art_tasks = db.query(MapArtTask).order_by(
        MapArtTask.created_at.desc()
    ).limit(100).all()
    assignments_by_task: dict[str, list[MapArtBotAssignment]] = {}
    if map_art_tasks:
        task_ids = [t.task_id for t in map_art_tasks]
        rows = db.query(MapArtBotAssignment).filter(
            MapArtBotAssignment.task_id.in_(task_ids)
        ).all()
        for a in rows:
            assignments_by_task.setdefault(a.task_id, []).append(a)

    # 物流任务（含模板名，取最近 100 条）
    logistics_runs = db.query(LogisticsTaskRunModel).order_by(
        LogisticsTaskRunModel.started_at.desc()
    ).limit(100).all()
    template_name_map: dict[str, str] = {}
    if logistics_runs:
        tpl_ids = {r.template_id for r in logistics_runs}
        tpls = db.query(LogisticsTaskTemplateModel).filter(
            LogisticsTaskTemplateModel.template_id.in_(tpl_ids)
        ).all()
        template_name_map = {t.template_id: t.name for t in tpls}

    # 仓库扫描任务（2026-08-13 补：任务中心此前漏掉扫描，扫描中 bot 显示空闲）
    from vmtools_next.data.models.warehouse import ScanQueueModel, WarehouseModel
    scan_runs = db.query(ScanQueueModel).order_by(
        ScanQueueModel.created_at.desc()
    ).limit(100).all()
    wh_name_map: dict[str, str] = {}
    if scan_runs:
        wh_ids = {s.warehouse_id for s in scan_runs}
        for w in db.query(WarehouseModel).filter(
                WarehouseModel.warehouse_id.in_(wh_ids)).all():
            wh_name_map[w.warehouse_id] = w.name or w.warehouse_id

    # 投影建造 2.0 任务（2026-12-24 补：此前任务中心漏掉投影建造与自动交易）
    proj_tasks = []
    try:
        from vmtools_next.data.models.projection_build import ProjectionBuildTask
        proj_tasks = db.query(ProjectionBuildTask).order_by(
            ProjectionBuildTask.created_at.desc()
        ).limit(100).all()
    except Exception as e:
        logger.debug("overview projection_build query failed: {}", e)
        proj_tasks = []

    tasks: list[dict] = []
    for t in map_art_tasks:
        tasks.append(_map_art_to_task(t, assignments_by_task.get(t.task_id, [])))
    for pt in proj_tasks:
        bid = str(pt.bot_id or "").strip()
        tasks.append({
            "type": "projection",
            "id": pt.task_id,
            "name": pt.name or "未命名投影建造",
            "status": pt.status,
            "status_label": _PROJECTION_STATUS_LABEL.get(pt.status, pt.status),
            "progress": {
                "placed": pt.placed_blocks or 0,
                "total": pt.total_blocks or 0,
            },
            "bots": [{"bot_id": bid, "bot_name": bid, "state": pt.status}] if bid else [],
            "engine": "mineflayer",
            "detail_url": "/projection-build",
            "pause_reason": None,
            "error_message": pt.error_message or None,
            "created_at": _iso(pt.created_at),
            "started_at": _iso(pt.started_at),
            "finished_at": _iso(pt.completed_at),
            "duration_seconds": _duration_seconds(pt.started_at, pt.completed_at),
        })
    # 内存中运行中的村民自动交易（villager_trade）
    try:
        from vmtools_next.api.routers.app import _get_villager_trade_plugin
        vt_plugin = _get_villager_trade_plugin()
        vt_tasks = getattr(vt_plugin, "_tasks", None) if vt_plugin is not None else None
        if isinstance(vt_tasks, dict):
            vt_bought = getattr(vt_plugin, "_total_bought", None) or {}
            vt_dropped = getattr(vt_plugin, "_total_dropped", None) or {}
            for bid, t_obj in list(vt_tasks.items()):
                if t_obj is None or t_obj.done() or not bid:
                    continue
                bought = int(vt_bought.get(bid) or 0) if isinstance(vt_bought, dict) else 0
                dropped = int(vt_dropped.get(bid) or 0) if isinstance(vt_dropped, dict) else 0
                tasks.append({
                    "type": "auto_trade",
                    "id": str(bid),
                    "name": f"自动交易·{bid}",
                    "status": "running",
                    "status_label": "交易中",
                    "progress": {"percent": 0},
                    "bots": [{"bot_id": str(bid), "bot_name": str(bid), "state": "running"}],
                    "engine": "mineflayer",
                    "detail_url": "/auto-trade",
                    "pause_reason": None,
                    "total_bought": bought,
                    "total_dropped": dropped,
                    "created_at": None,
                    "started_at": None,
                    "finished_at": None,
                    "duration_seconds": None,
                })
    except Exception as e:
        logger.debug("overview auto_trade query failed: {}", e)
    # 性能（2026-12-06 审查修复）：物流任务的引擎此前逐条 ``_resolve_engine_safe``
    # 查询 DB（每次一条 SQL）→ 100 条 run 即 100 次。改为一次性批量解析。
    logistics_engine_map = _resolve_engines_bulk(db, [r.bot_id for r in logistics_runs])
    for r in logistics_runs:
        tasks.append(_logistics_to_task(
            r,
            template_name_map.get(r.template_id, ""),
            logistics_engine_map.get(r.bot_id, "unknown"),
        ))
    for s in scan_runs:
        tasks.append({
            "type": "scan",
            "id": s.queue_id,
            "name": f"仓库扫描·{wh_name_map.get(s.warehouse_id, s.warehouse_id)}",
            "status": s.status,
            "status_label": _SCAN_STATUS_LABEL.get(s.status, s.status),
            # ScanQueueModel.progress 本身已是 0~100 百分数（见 scan_queue_manager.py）
            "progress": {"percent": round(max(0.0, min(100.0, s.progress or 0.0)), 1)},
            "bots": [{"bot_id": s.bot_id, "bot_name": s.bot_id}],
            "engine": "mineflayer",
            "detail_url": "/warehouses",
            "pause_reason": None,
            "created_at": _iso(s.created_at),
            "started_at": _iso(s.started_at),
            "finished_at": _iso(s.finished_at),
            "duration_seconds": _duration_seconds(s.started_at, s.finished_at),
            # 扫描细节（任务中心「进度」列展示，2026-08-13）
            "items_scanned": s.items_scanned or 0,
            "scanned_containers": s.scanned_containers or 0,
            "total_containers": s.total_containers or 0,
            "failed_containers": s.failed_containers or 0,
            "error_message": s.error,
        })

    # Bot 列表（2026-08-13 任务中心仅服务 MF：只返回 mineflayer 引擎的 bot）
    # 性能（2026-12-06 审查修复）：原先逐 bot 调 resolve_bot_engine（查 DB）与
    # get_manual_work（查 DB）→ 2N 次 SQL。改为一次性批量解析引擎 + 从已加载
    # 的 bots 行直接读取手动标记，零额外查询。
    bots = db.query(MccBotModel).all()
    bot_engine_map = _resolve_engines_bulk(db, [b.bot_id for b in bots])
    manual_map = {
        b.bot_id: {"working": True, "name": (getattr(b, "manual_task_name", "") or "").strip() or "手动工作"}
        for b in bots
        if getattr(b, "manual_working", False) and b.bot_id
    }
    bot_list = []
    running_bot_ids: set[str] = set()
    for tk in tasks:
        if tk["status"] == "running":
            for b in tk["bots"]:
                running_bot_ids.add(b["bot_id"])
    from vmtools_next.core.bot_engine import is_full_feature_engine
    for b in bots:
        engine = bot_engine_map.get(b.bot_id, "unknown")
        if not is_full_feature_engine(engine):
            continue
        manual = manual_map.get(b.bot_id)
        bot_list.append({
            "bot_id": b.bot_id,
            "name": b.name or b.bot_id,
            "status": b.status,
            "engine": engine,
            "busy": b.bot_id in running_bot_ids or manual is not None,
            "manual": manual,  # 手动标记「工作中」（任务中心 Bot 卡片展示）
        })

    # ── 调度中心聚合（2026-12-11 契约三.1）──
    # 顶层 server：服务器维护状态机精简视图（无 history）；
    # 顶层 bot_status：全 bot 状态快照（含 afk）。
    server_view: dict = {}
    try:
        from vmtools_next.core.maintenance_state import get_maintenance_state

        server_view = get_maintenance_state().get_status(db, include_history=False)
    except Exception as e:
        logger.debug("overview server status failed: %s", e)
        server_view = {}
    bot_status_list: list[dict] = []
    try:
        from vmtools_next.core import bot_status_store

        bot_status_list = bot_status_store.list_snapshots(db)
    except Exception as e:
        logger.debug("overview bot_status failed: %s", e)
        bot_status_list = []

    # run#3 口径统一：在线以 bot_status_snapshot.online 为准，快照缺失回退 DB mcc_bots.status。
    # （DB mcc_bots.status 常因事件漏更新而停留在 offline，与 Bot 卡片显示矛盾）
    snap_online = {
        s.get("bot_id"): bool(s.get("online"))
        for s in bot_status_list if s.get("bot_id")
    }
    for b in bot_list:
        b["online"] = snap_online.get(b["bot_id"], b["status"] == "online")

    # 统计
    stats = {
        "running": sum(1 for t in tasks if t["status"] == "running"),
        "queued": sum(1 for t in tasks if t["status"] == "pending"),
        "completed": sum(1 for t in tasks if t["status"] == "completed"),
        "failed": sum(1 for t in tasks if t["status"] in ("failed", "cancelled")),
        "bot_total": len(bot_list),
        "bot_online": sum(1 for b in bot_list if b.get("online")),
        "bot_idle": sum(1 for b in bot_list if b.get("online") and not b["busy"]),
    }

    # ⚠️ 2026-10-19 审查修复（中等）：访客可见此接口后，error_message 会泄露内部实现细节
    #   （如 "未发现容器（zone 为空且 scan_nearby_blocks 无结果）" 暴露扫描器内部逻辑、
    #   路径、配置项名）。访客统一抹掉错误详情，登录用户保持原样。
    if user is None:
        for tk in tasks:
            if "error_message" in tk:
                tk["error_message"] = None

    return {
        "tasks": tasks,
        "stats": stats,
        "bots": bot_list,
        "server": server_view,
        "bot_status": bot_status_list,
    }


# ── 任务管理：手动标记「工作中」（2026-08-13） ──────────────────
# 管理栏「任务管理」页数据源与写入接口。手动标记跨上下线保持；
# 被标记 bot 不会被自动调度派活（地图画/物流/扫描入口统一拦截）。


@router.get("/manual-work")
def list_manual_work(
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """任务管理页：所有 MF bot + 手动工作标记 + 当前系统工作。

    性能（2026-12-06 审查修复）：原实现对每个 bot 分别调 ``get_manual_work``
    与 ``_get_bot_current_task``（后者内部最多 7 次 SQL）→ 单请求约 2N~8N 次
    查询（20 bot ≈ 40~160 次）。改为 ``_batch_current_tasks`` 一次性预取。
    响应字段（``manual`` 的 working/name、``system_task`` 的 type/name/status/
    progress）与修复前完全一致。
    """
    from vmtools_next.data.models.mcc_remote import MccInstanceModel

    bots = db.query(MccBotModel).all()
    instances = db.query(MccInstanceModel).filter(
        MccInstanceModel.deleted_at.is_(None),
    ).all()
    inst_by_bot = {i.bot_id: i for i in instances if i.bot_id}

    task_by_bot = _batch_current_tasks(db)

    from vmtools_next.core.bot_engine import is_full_feature_engine
    result = []
    for b in bots:
        inst = inst_by_bot.get(b.bot_id)
        engine = (getattr(inst, "bot_engine", None) or "mcc") if inst else "mcc"
        if not is_full_feature_engine(engine):
            continue
        sys_task = task_by_bot.get(b.bot_id)
        manual = (
            {"working": True, "name": sys_task.get("name") or "手动工作"}
            if (sys_task and sys_task.get("type") == "manual") else None
        )
        result.append({
            "bot_id": b.bot_id,
            "name": b.name or b.bot_id,
            "engine": engine,
            "status": b.status,  # online/offline/connecting/error
            "manual": manual,
            "system_task": sys_task,
        })
    return {"bots": result}


@router.put("/manual-work/{bot_id}")
def update_manual_work(
    bot_id: str,
    data: ManualWorkUpdate,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """设置 bot 的手动工作标记。working=True 时 name 必填。"""
    from vmtools_next.core.bot_work import set_manual_work
    try:
        saved = set_manual_work(db, bot_id, data.working, data.name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return saved


# ── 定时任务（2026-08-13 任务管理页） ──────────────────────────
# 自定义何时、哪些 bot、做什么任务（仓库扫描/物流/地图画启动），
# 到点由 ScheduledTaskScheduler 自动调度执行；被手动标记「工作中」的 bot 自动跳过。

_WEEKDAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _scheduled_to_dict(t) -> dict:
    return {
        "id": t.id,
        "name": t.name,
        "task_type": t.task_type,
        "target_id": t.target_id,
        "target_name": t.target_name,
        "bot_ids": _json.loads(t.bot_ids or "[]"),
        "schedule_kind": t.schedule_kind,
        "run_at": _iso(t.run_at),
        "schedule_time": t.schedule_time,
        "schedule_weekday": t.schedule_weekday,
        "schedule_text": _schedule_text(t),
        "enabled": t.enabled,
        "auto_manage": bool(getattr(t, "auto_manage", True)),
        "last_run_at": _iso(t.last_run_at),
        "created_at": _iso(t.created_at),
    }


def _schedule_text(t) -> str:
    if t.schedule_kind == "once":
        return f"一次性 · {_iso(t.run_at) or '?'}"
    if t.schedule_kind == "weekly":
        return f"每周{_WEEKDAY_NAMES[t.schedule_weekday or 0] if 0 <= (t.schedule_weekday or 0) < 7 else '?'} {t.schedule_time}"
    return f"每天 {t.schedule_time}"


def _resolve_target_name(db: Session, task_type: str, target_id: str) -> str:
    try:
        if task_type == "scan":
            from vmtools_next.data.models.warehouse import WarehouseModel
            w = db.query(WarehouseModel).filter(
                WarehouseModel.warehouse_id == target_id).first()
            return (w.name or w.warehouse_id) if w else target_id
        if task_type == "logistics":
            t = db.query(LogisticsTaskTemplateModel).filter(
                LogisticsTaskTemplateModel.template_id == target_id).first()
            return t.name if t else target_id
        if task_type == "map_art":
            t = db.query(MapArtTask).filter(MapArtTask.task_id == target_id).first()
            return (t.name or target_id) if t else target_id
    except Exception:
        pass
    return target_id


@router.get("/scheduled")
def list_scheduled_tasks(
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """定时任务列表（任务管理页）。"""
    from vmtools_next.data.models.scheduled_task import ScheduledTaskModel
    rows = db.query(ScheduledTaskModel).order_by(
        ScheduledTaskModel.created_at.desc()).all()
    return {"tasks": [_scheduled_to_dict(t) for t in rows]}


def _validate_schedule_params(
    name: str,
    task_type: str,
    target_id: str,
    bot_ids: list[str],
    schedule_kind: str,
    run_at_raw: Optional[str],
    schedule_time: str,
    schedule_weekday: int,
):
    """校验并规范化定时任务参数（create / update 共用）。"""
    from datetime import datetime as _dt

    n = (name or "").strip()
    if not n:
        raise HTTPException(status_code=400, detail="任务名称不能为空")
    if task_type not in ("scan", "logistics", "map_art"):
        raise HTTPException(status_code=400, detail="不支持的任务类型")
    tid = (target_id or "").strip()
    if not tid:
        raise HTTPException(status_code=400, detail="请选择任务目标")
    clean_bots = [str(b).strip() for b in (bot_ids or []) if str(b).strip()]
    if not clean_bots:
        raise HTTPException(status_code=400, detail="请至少选择一个 bot")
    if schedule_kind not in ("once", "daily", "weekly"):
        raise HTTPException(status_code=400, detail="不支持的调度方式")

    parsed_run_at = None
    clean_time = (schedule_time or "").strip()
    clean_weekday = int(schedule_weekday or 0)
    if schedule_kind == "once":
        if not run_at_raw:
            raise HTTPException(status_code=400, detail="一次性任务必须指定执行时间")
        try:
            parsed_run_at = _dt.fromisoformat(str(run_at_raw).strip().replace("Z", "+00:00"))
        except ValueError as e:
            raise HTTPException(status_code=400, detail="执行时间格式不正确") from e
        clean_time = ""
    else:
        if len(clean_time) != 5 or clean_time[2] != ":":
            raise HTTPException(status_code=400, detail="请选择执行时间（HH:MM）")
        try:
            hh, mm = clean_time.split(":")
            if not (0 <= int(hh) <= 23 and 0 <= int(mm) <= 59):
                raise ValueError
        except Exception as e:
            raise HTTPException(status_code=400, detail="执行时间格式不正确") from e
        if schedule_kind == "weekly" and not (0 <= clean_weekday <= 6):
            raise HTTPException(status_code=400, detail="星期取值 0~6（周一到周日）")
    return n, tid, clean_bots, parsed_run_at, clean_time, clean_weekday


@router.post("/scheduled")
def create_scheduled_task(
    data: ScheduledTaskCreate,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """创建定时任务。校验调度参数合法性。"""
    from vmtools_next.data.models.scheduled_task import ScheduledTaskModel

    name, target_id, bot_ids, run_at, schedule_time, schedule_weekday = _validate_schedule_params(
        data.name,
        data.task_type,
        data.target_id,
        data.bot_ids,
        data.schedule_kind,
        data.run_at,
        data.schedule_time,
        data.schedule_weekday,
    )

    target_name = _resolve_target_name(db, data.task_type, target_id)
    task = ScheduledTaskModel(
        name=name,
        task_type=data.task_type,
        target_id=target_id,
        target_name=target_name,
        bot_ids=_json.dumps(bot_ids, ensure_ascii=False),
        schedule_kind=data.schedule_kind,
        run_at=run_at,
        schedule_time=schedule_time,
        schedule_weekday=schedule_weekday,
        enabled=True,
        auto_manage=data.auto_manage,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    logger.info("Scheduled task created: {} ({}, {})", task.id[:8], name, data.task_type)
    return _scheduled_to_dict(task)


@router.put("/scheduled/{task_id}")
def update_scheduled_task(
    task_id: str,
    data: ScheduledTaskUpdate,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """启用/停用、改名或完整编辑定时任务（类型/目标/Bot/调度时间/自动上下线）。"""
    from vmtools_next.data.models.scheduled_task import ScheduledTaskModel
    t = db.query(ScheduledTaskModel).filter(ScheduledTaskModel.id == task_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="定时任务不存在")

    # 判断是否包含结构性字段编辑；仅改 enabled/auto_manage/name 时保留局部快速更新语义
    has_struct_edit = any(
        getattr(data, f) is not None
        for f in ("task_type", "target_id", "bot_ids", "schedule_kind", "run_at", "schedule_time", "schedule_weekday")
    )
    if has_struct_edit:
        merged_name = data.name if data.name is not None else t.name
        merged_type = data.task_type if data.task_type is not None else t.task_type
        merged_target = data.target_id if data.target_id is not None else t.target_id
        merged_bots = data.bot_ids if data.bot_ids is not None else _json.loads(t.bot_ids or "[]")
        merged_kind = data.schedule_kind if data.schedule_kind is not None else t.schedule_kind
        merged_run_at = data.run_at if data.run_at is not None else (_iso(t.run_at) if merged_kind == "once" else None)
        merged_time = data.schedule_time if data.schedule_time is not None else (t.schedule_time or "")
        merged_weekday = data.schedule_weekday if data.schedule_weekday is not None else (t.schedule_weekday or 0)

        name, target_id, bot_ids, run_at, schedule_time, schedule_weekday = _validate_schedule_params(
            merged_name,
            merged_type,
            merged_target,
            merged_bots,
            merged_kind,
            merged_run_at,
            merged_time,
            merged_weekday,
        )
        t.name = name
        t.task_type = merged_type
        t.target_id = target_id
        t.target_name = _resolve_target_name(db, merged_type, target_id)
        t.bot_ids = _json.dumps(bot_ids, ensure_ascii=False)
        t.schedule_kind = merged_kind
        t.run_at = run_at
        t.schedule_time = schedule_time
        t.schedule_weekday = schedule_weekday
    elif data.name is not None:
        n = data.name.strip()
        if not n:
            raise HTTPException(status_code=400, detail="任务名称不能为空")
        t.name = n

    if data.enabled is not None:
        t.enabled = data.enabled
    if data.auto_manage is not None:
        t.auto_manage = data.auto_manage
    db.commit()
    db.refresh(t)
    return _scheduled_to_dict(t)


@router.delete("/scheduled/{task_id}")
def delete_scheduled_task(
    task_id: str,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    from vmtools_next.data.models.scheduled_task import ScheduledTaskModel
    t = db.query(ScheduledTaskModel).filter(ScheduledTaskModel.id == task_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="定时任务不存在")
    db.delete(t)
    db.commit()
    return {"ok": True}
