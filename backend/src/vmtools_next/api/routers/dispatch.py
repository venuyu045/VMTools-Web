"""调度中心 API（2026-12-11 契约三.1，交付项2）。

前缀 ``/api`` 下的 ``/dispatch``：
  - GET/PUT  /api/dispatch/server[/config]
  - POST     /api/dispatch/server/probe                立即两层探测
  - GET      /api/dispatch/bots                        Bot 状态 + AFK + 队列
  - PUT      /api/dispatch/bots/{bot_id}/afk
  - GET      /api/dispatch/bots/{bot_id}/status        单 bot 完整快照
  - POST     /api/dispatch/bots/{bot_id}/status        内部写入（供引擎上报/联调）
  - POST     /api/dispatch/queue                       入队并触发调度
  - PUT      /api/dispatch/queue/{id}
  - DELETE   /api/dispatch/queue/{id}

字段严格按契约；新增字段只在尾部追加。
"""
from __future__ import annotations

import json
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_db, require_admin
from vmtools_next.core import bot_status_store
from vmtools_next.core.maintenance_state import get_maintenance_state

logger = logging.getLogger("vmtools.dispatch.api")
router = APIRouter(prefix="/api/dispatch", tags=["dispatch"])


# ──────────────────────────────────────────────
# Schemas
# ──────────────────────────────────────────────

class ServerConfigBody(BaseModel):
    failure_threshold: Optional[int] = None
    probe_interval_s: Optional[int] = None
    probe_bot_id: Optional[str] = None


class AfkBody(BaseModel):
    enabled: bool = True
    strategy: Optional[str] = None
    command: Optional[str] = None
    interval_s: Optional[int] = None


class QueueCreate(BaseModel):
    bot_id: str
    task_type: str  # map_art | logistics | scan
    task_id: str
    priority: int = 0


class QueueUpdate(BaseModel):
    priority: Optional[int] = None
    seq: Optional[int] = None
    bot_id: Optional[str] = None


class QueueReorderBody(BaseModel):
    queue_ids: list[int]


class BotStatusBody(BaseModel):
    model_config = ConfigDict(extra="allow")
    connected: Optional[bool] = None
    health: Optional[float] = None
    food: Optional[int] = None
    position: Optional[dict] = None
    dimension: Optional[str] = None
    region_label: Optional[str] = None
    action: Optional[str] = None
    inventory: Optional[list] = None


# ──────────────────────────────────────────────
# 服务器维护状态机
# ──────────────────────────────────────────────

@router.get("/server")
def get_server(db: Session = Depends(get_db), user=Depends(require_admin)):
    machine = get_maintenance_state()
    return machine.get_status(db, include_history=True)


@router.put("/server/config")
def put_server_config(data: ServerConfigBody, db: Session = Depends(get_db),
                      user=Depends(require_admin)):
    machine = get_maintenance_state()
    return machine.update_config(
        db,
        failure_threshold=data.failure_threshold,
        probe_interval_s=data.probe_interval_s,
        probe_bot_id=data.probe_bot_id,
    )


@router.post("/server/probe")
async def probe_server(db: Session = Depends(get_db), user=Depends(require_admin)):
    machine = get_maintenance_state()
    return await machine.probe(db=db, manual=True)


# ──────────────────────────────────────────────
# Bot 状态 / AFK
# ──────────────────────────────────────────────

def _engine_map(db: Session, bot_ids) -> dict[str, str]:
    try:
        from vmtools_next.api.routers.tasks import _resolve_engines_bulk

        return _resolve_engines_bulk(db, bot_ids)
    except Exception:
        return {bid: "mineflayer" for bid in bot_ids}


def _resolve_queue_names_map(db: Session, rows) -> dict[tuple[str, str], str]:
    """批量解析队列项展示名（支持 map_art / scan / logistics）。"""
    name_map: dict[tuple[str, str], str] = {}
    map_task_ids = {r.task_id for r in rows if r.task_type == "map_art" and r.task_id}
    scan_ids = {r.task_id for r in rows if r.task_type == "scan" and r.task_id}
    logistics_ids = {r.task_id for r in rows if r.task_type == "logistics" and r.task_id}

    if map_task_ids:
        try:
            from vmtools_next.data.models.build_map_art import MapArtTask
            for tid, tname in db.query(MapArtTask.task_id, MapArtTask.name).filter(
                    MapArtTask.task_id.in_(map_task_ids)).all():
                if tid and tname:
                    name_map[("map_art", tid)] = tname
        except Exception:
            pass

    if scan_ids:
        try:
            from vmtools_next.data.models.warehouse import ScanQueueModel, WarehouseModel
            wh_rows = db.query(WarehouseModel.warehouse_id, WarehouseModel.name).filter(
                WarehouseModel.warehouse_id.in_(scan_ids)).all()
            wh_names = {wid: wname for wid, wname in wh_rows if wid and wname}
            for wid, wname in wh_names.items():
                name_map[("scan", wid)] = wname
            # 兼容 task_id 存的是 ScanQueueModel.queue_id 的情况
            missing = scan_ids - set(wh_names.keys())
            if missing:
                q_rows = db.query(ScanQueueModel.queue_id, ScanQueueModel.warehouse_id).filter(
                    ScanQueueModel.queue_id.in_(missing)).all()
                extra_wh_ids = {wr[1] for wr in q_rows if wr[1]}
                extra_names = {}
                if extra_wh_ids:
                    for wid, wname in db.query(WarehouseModel.warehouse_id, WarehouseModel.name).filter(
                            WarehouseModel.warehouse_id.in_(extra_wh_ids)).all():
                        if wid and wname:
                            extra_names[wid] = wname
                for qid, wid in q_rows:
                    if qid and wid in extra_names:
                        name_map[("scan", qid)] = extra_names[wid]
        except Exception:
            pass

    if logistics_ids:
        try:
            from vmtools_next.data.models.logistics import (
                LogisticsTaskRunModel,
                LogisticsTaskTemplateModel,
            )
            tpl_rows = db.query(
                LogisticsTaskTemplateModel.template_id,
                LogisticsTaskTemplateModel.name,
            ).filter(LogisticsTaskTemplateModel.template_id.in_(logistics_ids)).all()
            tpl_names = {tid: tname for tid, tname in tpl_rows if tid and tname}
            for tid, tname in tpl_names.items():
                name_map[("logistics", tid)] = tname
            missing = logistics_ids - set(tpl_names.keys())
            if missing:
                r_rows = db.query(
                    LogisticsTaskRunModel.run_id,
                    LogisticsTaskRunModel.template_id,
                ).filter(LogisticsTaskRunModel.run_id.in_(missing)).all()
                extra_tpl_ids = {rr[1] for rr in r_rows if rr[1]}
                extra_names = {}
                if extra_tpl_ids:
                    for tid, tname in db.query(
                        LogisticsTaskTemplateModel.template_id,
                        LogisticsTaskTemplateModel.name,
                    ).filter(LogisticsTaskTemplateModel.template_id.in_(extra_tpl_ids)).all():
                        if tid and tname:
                            extra_names[tid] = tname
                for rid, tid in r_rows:
                    if rid and tid in extra_names:
                        name_map[("logistics", rid)] = extra_names[tid]
        except Exception:
            pass

    return name_map


def _queue_items_by_bot(db: Session, bot_ids) -> dict[str, list[dict]]:
    """批量取每个 bot 的队列项（含 task name）。"""
    from vmtools_next.data.models.dispatch import DispatchTaskQueue

    out: dict[str, list[dict]] = {bid: [] for bid in bot_ids}
    if not bot_ids:
        return out
    rows = db.query(DispatchTaskQueue).filter(
        DispatchTaskQueue.bot_id.in_(list(bot_ids)),
    ).order_by(DispatchTaskQueue.seq.asc(), DispatchTaskQueue.id.asc()).all()
    name_map = _resolve_queue_names_map(db, rows)
    for r in rows:
        out.setdefault(r.bot_id, []).append({
            "id": r.id,
            "task_type": r.task_type,
            "task_id": r.task_id,
            "name": name_map.get((r.task_type, r.task_id), r.task_id),
            "priority": int(r.priority or 0),
            "seq": int(r.seq or 0),
            "status": r.status,
        })
    return out


@router.get("/bots")
def list_dispatch_bots(db: Session = Depends(get_db), user=Depends(require_admin)):
    from vmtools_next.data.models.logistics import MccBotModel

    bots = db.query(MccBotModel).all()
    bot_ids = [b.bot_id for b in bots if b.bot_id]
    engine_map = _engine_map(db, bot_ids)
    snap_map = {s["bot_id"]: s for s in bot_status_store.list_snapshots(db)}
    queue_map = _queue_items_by_bot(db, bot_ids)

    result = []
    seen = set()
    from vmtools_next.core.bot_engine import is_full_feature_engine
    for b in bots:
        if not b.bot_id:
            continue
        engine = engine_map.get(b.bot_id, "mineflayer")
        snap = snap_map.get(b.bot_id)
        # 展示 mineflayer / rust_afk 全功能引擎 bot，或已有状态快照的 bot（避免纯 MCC 混入）
        if not is_full_feature_engine(engine) and snap is None:
            continue
        seen.add(b.bot_id)
        status = _snapshot_to_status(snap)
        result.append({
            "bot_id": b.bot_id,
            "name": b.name or b.bot_id,
            "engine": engine,
            "online": bool(status.get("online")) if snap else (b.status == "online"),
            "status": status,
            "afk": (snap or {}).get("afk") or bot_status_store.get_afk(db, b.bot_id),
            "queue": queue_map.get(b.bot_id, []),
        })
    # 追加仅有快照、无 MccBotModel 行的 bot（极端/联调场景）
    for bid, snap in snap_map.items():
        if bid in seen:
            continue
        result.append({
            "bot_id": bid,
            "name": bid,
            "engine": engine_map.get(bid, "mineflayer"),
            "online": bool(snap.get("online")),
            "status": _snapshot_to_status(snap),
            "afk": snap.get("afk") or bot_status_store.get_afk(db, bid),
            "queue": queue_map.get(bid, []),
        })
    return result


def _snapshot_to_status(snap: Optional[dict]) -> dict:
    if not snap:
        return {
            "health": None, "food": None,
            "position": {"x": None, "y": None, "z": None},
            "dimension": "", "region_label": "unknown",
            "action": "offline", "inventory": [],
            "online": False, "updated_at": None,
        }
    return {
        "health": snap.get("health"),
        "food": snap.get("food"),
        "position": snap.get("position") or {"x": None, "y": None, "z": None},
        "dimension": snap.get("dimension", ""),
        "region_label": snap.get("region_label", "unknown"),
        "action": snap.get("action", ""),
        "inventory": snap.get("inventory") or [],
        "online": bool(snap.get("online")),
        "updated_at": snap.get("updated_at"),
    }


@router.put("/bots/{bot_id}/afk")
def put_bot_afk(bot_id: str, data: AfkBody, db: Session = Depends(get_db),
                user=Depends(require_admin)):
    afk = bot_status_store.set_afk(
        db, bot_id, enabled=data.enabled, strategy=data.strategy,
        command=data.command, interval_s=data.interval_s,
    )
    return {"ok": True, "afk": afk}


@router.get("/bots/{bot_id}/status")
def get_bot_status(bot_id: str, db: Session = Depends(get_db),
                   user=Depends(require_admin)):
    snap = bot_status_store.get_snapshot(bot_id, db=db)
    if snap is None:
        # 尚未有上报：返回离线空态（不 404，前端防御式渲染）
        return {
            "bot_id": bot_id, "online": False, "health": None, "food": None,
            "position": {"x": None, "y": None, "z": None},
            "dimension": "", "region_label": "unknown", "action": "offline",
            "inventory": [], "afk": bot_status_store.get_afk(db, bot_id),
            "updated_at": None,
        }
    return snap


@router.post("/bots/{bot_id}/status")
async def post_bot_status(bot_id: str, data: BotStatusBody,
                          db: Session = Depends(get_db), user=Depends(require_admin)):
    """内部写入入口：接收引擎/联调的 bot 状态，落快照并广播。"""
    payload = bot_status_store.record_status(bot_id, data.model_dump(exclude_none=True), db=db)
    await bot_status_store.emit_bot_status(payload)
    return payload


# ──────────────────────────────────────────────
# 自定义任务队列
# ──────────────────────────────────────────────

def _queue_to_dict(db: Session, row) -> dict:
    name_map = _resolve_queue_names_map(db, [row])
    name = name_map.get((row.task_type, row.task_id), row.task_id)
    return {
        "id": row.id,
        "bot_id": row.bot_id,
        "task_type": row.task_type,
        "task_id": row.task_id,
        "name": name,
        "priority": int(row.priority or 0),
        "seq": int(row.seq or 0),
        "status": row.status,
    }


@router.post("/queue")
async def add_queue(data: QueueCreate, db: Session = Depends(get_db),
                    user=Depends(require_admin)):
    from vmtools_next.data.models.dispatch import DispatchTaskQueue
    if data.task_type not in ("map_art", "logistics", "scan"):
        raise HTTPException(status_code=400, detail="不支持的任务类型")
    # seq = 该 bot 现有最大 seq + 1
    mx = db.query(DispatchTaskQueue).filter(
        DispatchTaskQueue.bot_id == data.bot_id).order_by(
        DispatchTaskQueue.seq.desc()).first()
    seq = int(mx.seq or 0) + 1 if mx else 1
    row = DispatchTaskQueue(
        bot_id=data.bot_id, task_type=data.task_type, task_id=data.task_id,
        priority=int(data.priority or 0), seq=seq, status="queued",
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    # 触发调度：map_art 任务若尚未排队 → 置 pending 供 TaskScheduler 消费
    try:
        if data.task_type == "map_art":
            from vmtools_next.data.models.build_map_art import MapArtTask

            t = db.query(MapArtTask).filter(
                MapArtTask.task_id == data.task_id).first()
            if t is not None and t.status in ("draft",):
                t.status = "pending"
                db.commit()
    except Exception as e:  # noqa: BLE001
        logger.debug("queue trigger map_art status update failed: %s", e)
    await _trigger_scheduler()

    try:
        from vmtools_next.data.db import sio
        from vmtools_next.core.dispatch_contract import SocketEvent

        await sio.emit(SocketEvent.DISPATCH_QUEUE_UPDATE,
                       {"bot_id": data.bot_id,
                        "queue": _queue_items_by_bot(db, [data.bot_id]).get(data.bot_id, [])})
    except Exception:
        pass
    return _queue_to_dict(db, row)


@router.put("/queue/{queue_id}")
async def update_queue(queue_id: int, data: QueueUpdate, db: Session = Depends(get_db),
                       user=Depends(require_admin)):
    from vmtools_next.data.models.dispatch import DispatchTaskQueue
    row = db.query(DispatchTaskQueue).filter(DispatchTaskQueue.id == queue_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="队列项不存在")
    if data.priority is not None:
        row.priority = int(data.priority)
    if data.seq is not None:
        row.seq = int(data.seq)
    if data.bot_id is not None:
        row.bot_id = data.bot_id
    db.commit()
    await _trigger_scheduler()
    return {"ok": True}


@router.put("/bots/{bot_id}/queue/reorder")
async def reorder_bot_queue(bot_id: str, data: QueueReorderBody, db: Session = Depends(get_db),
                            user=Depends(require_admin)):
    """单事务原子重排指定 Bot 的任务队列顺序（避免并发 PUT 交换 seq 冲突）。"""
    from vmtools_next.data.models.dispatch import DispatchTaskQueue

    rows = db.query(DispatchTaskQueue).filter(
        DispatchTaskQueue.bot_id == bot_id,
    ).order_by(DispatchTaskQueue.seq.asc(), DispatchTaskQueue.id.asc()).all()
    row_by_id = {r.id: r for r in rows}
    ordered = [int(qid) for qid in (data.queue_ids or []) if int(qid) in row_by_id]
    # 保留未出现在请求列表中的尾部项（防止并发新增项被遗漏）
    seen = set(ordered)
    for r in rows:
        if r.id not in seen:
            ordered.append(r.id)
    for idx, qid in enumerate(ordered):
        row_by_id[qid].seq = idx
    db.commit()
    await _trigger_scheduler()
    try:
        from vmtools_next.data.db import sio
        from vmtools_next.core.dispatch_contract import SocketEvent

        await sio.emit(SocketEvent.DISPATCH_QUEUE_UPDATE,
                       {"bot_id": bot_id,
                        "queue": _queue_items_by_bot(db, [bot_id]).get(bot_id, [])})
    except Exception:
        pass
    return {"ok": True, "queue": _queue_items_by_bot(db, [bot_id]).get(bot_id, [])}


@router.delete("/queue/{queue_id}")
async def delete_queue(queue_id: int, db: Session = Depends(get_db),
                       user=Depends(require_admin)):
    from vmtools_next.data.models.dispatch import DispatchTaskQueue
    row = db.query(DispatchTaskQueue).filter(DispatchTaskQueue.id == queue_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="队列项不存在")
    db.delete(row)
    db.commit()
    return {"deleted": queue_id}


async def _trigger_scheduler() -> None:
    try:
        from vmtools_next.core.task_scheduler import get_task_scheduler

        sched = get_task_scheduler()
        if sched:
            await sched.schedule_once()
    except Exception as e:  # noqa: BLE001
        logger.debug("trigger scheduler failed: %s", e)
