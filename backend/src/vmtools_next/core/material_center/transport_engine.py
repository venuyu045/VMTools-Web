"""综合物资中心 · 运输规则与任务状态机（transport_engine）。

只做「低库存运输」这一种触发（用户第 8 问：触发条件就是「数量少于一定数量」）。
**不实现自动合成、自动采集**（用户：「C 除了不碰自动合成给他做完」）。

四个防抖（缺一不可）：
1. **严格 `<` 阈值**：目标点可用量 < threshold 才触发（等于不触发）；
2. **迟滞 hysteresis**：触发后锁定，目标可用量回升到 threshold + hysteresis_buffer 才重新武装；
3. **冷却 cooldown_s**：距上次触发不足 cooldown_s 秒不再触发；
4. **在途去重**：同规则（或同线路+同物品）已有活跃任务时不再触发；
5. **每小时限额 max_per_hour**：最近 1 小时该规则已创建任务数 >= max_per_hour 就停手。

任务状态机（与 StockMovementModel 联动）::

    queued ──> moving_pickup ──> picking_up ──> moving_dropoff ──> dropping_off ──> done
       │            │               │                │                  │
       └────────────┴───────────────┴────────────────┴──────────────────┴──> failed / cancelled

- queued = 已经 ledger.reserve（status=reserved，预留）；
- moving_dropoff（「取货后」）时该 job 的流水 -> in_transit；
- done 时 -> done（已完成净入账）；
- failed / cancelled -> returned（失败退账/补偿）。
- ``status_text`` 只放 Bot 当前动作文本（运输中 / 补料中 / 挂机中 / 拉开关中），不放坐标。
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing import Any, Optional

from sqlalchemy.orm import Session

from vmtools_next.core.material_center import ledger
from vmtools_next.data.models.material_center import (
    MaterialPointModel,
    MaterialTransportJobModel,
    MaterialTransportRuleModel,
    new_job_id,
)

# 活跃 / 终态任务状态
ACTIVE_JOB_STATUSES = (
    "queued", "moving_pickup", "picking_up", "moving_dropoff", "dropping_off",
)
TERMINAL_JOB_STATUSES = ("done", "failed", "cancelled")

# 状态 -> 给玩家看的 Bot 当前动作文本（用户第 9 问：只要文本，不要轨迹）
JOB_STATUS_TEXT = {
    "queued": "排队中",
    "moving_pickup": "前往取货点",
    "picking_up": "取货中",
    "moving_dropoff": "运输中",
    "dropping_off": "卸货中",
    "done": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
}

# 合法状态迁移（失败/取消可从任何非终态直接进入）
_NEXT_STATUS = {
    "queued": ("moving_pickup",),
    "moving_pickup": ("picking_up",),
    "picking_up": ("moving_dropoff",),
    "moving_dropoff": ("dropping_off",),
    "dropping_off": ("done",),
}


class TransportError(ValueError):
    """运输引擎的业务错误（路由层转成 400/404）。"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return _as_utc(dt).isoformat()


def _get_point(db: Session, point_id: str) -> Optional[MaterialPointModel]:
    if not point_id:
        return None
    return db.query(MaterialPointModel).filter(MaterialPointModel.id == point_id).first()


def job_to_dict(job: MaterialTransportJobModel) -> dict[str, Any]:
    """序列化为前端 MaterialJob 形状。"""
    return {
        "id": job.id,
        "rule_id": job.rule_id,
        "source_point_id": job.source_point_id,
        "target_point_id": job.target_point_id,
        "item_id": job.item_id,
        "count": int(job.count or 0),
        "bot_id": job.bot_id,
        "status": job.status,
        "status_text": job.status_text or JOB_STATUS_TEXT.get(job.status, ""),
        "error_message": job.error_message or "",
        "started_at": _iso(job.started_at),
        "finished_at": _iso(job.finished_at),
        "created_at": _iso(job.created_at),
    }


# =====================================================================
# 任务创建 / 状态机
# =====================================================================

def create_job(
    db: Session,
    *,
    source_point_id: str,
    target_point_id: str,
    item_id: str,
    count: int,
    bot_id: Optional[str] = None,
    rule_id: Optional[str] = None,
    note: str = "任务创建预留",
    now: Optional[datetime] = None,
) -> MaterialTransportJobModel:
    """手动/规则创建运输任务：立即校验并 **预留库存**（stock_movements=reserved）。"""
    src = _get_point(db, source_point_id)
    dst = _get_point(db, target_point_id)
    if src is None or dst is None:
        raise TransportError("来源点或目标点不存在")
    if source_point_id == target_point_id:
        raise TransportError("来源点与目标点不能相同")
    if not item_id or not str(item_id).strip():
        raise TransportError("item_id 不能为空")
    try:
        count = int(count)
    except (TypeError, ValueError):
        raise TransportError("count 必须为正整数")
    if count <= 0:
        raise TransportError("count 必须大于 0")

    avail = ledger.available(db, source_point_id, item_id)
    if avail < count:
        raise TransportError(f"来源点可用量不足：{avail} < {count}")

    ts = now or _utcnow()
    job = MaterialTransportJobModel(
        id=new_job_id(),
        rule_id=rule_id,
        source_point_id=source_point_id,
        target_point_id=target_point_id,
        item_id=item_id,
        count=count,
        bot_id=bot_id,
        status="queued",
        status_text=JOB_STATUS_TEXT["queued"],
        error_message="",
        created_at=ts,
        updated_at=ts,
    )
    db.add(job)
    db.flush()
    ledger.reserve(
        db,
        source_point_id=source_point_id,
        target_point_id=target_point_id,
        item_id=item_id,
        count=count,
        job_id=job.id,
        bot_id=bot_id,
        note=note,
    )
    return job


def transition_job(
    db: Session,
    job: MaterialTransportJobModel,
    new_status: str,
    *,
    error_message: Optional[str] = None,
    now: Optional[datetime] = None,
) -> MaterialTransportJobModel:
    """按状态机推进一个任务并联动库存流水状态。

    - 进入 moving_dropoff（取货完成）→ 流水 reserved -> in_transit
    - 进入 done → 流水 in_transit -> done（已完成净入账）
    - 进入 failed / cancelled → 流水 -> returned（失败退账/补偿）
    """
    if new_status not in JOB_STATUS_TEXT:
        raise TransportError(f"未知任务状态: {new_status}")
    prev = job.status or "queued"
    if prev == new_status:
        return job
    if prev in TERMINAL_JOB_STATUSES:
        raise TransportError(f"任务已是终态 {prev}，不能改为 {new_status}")
    if new_status not in ("failed", "cancelled"):
        allowed = _NEXT_STATUS.get(prev, ())
        if new_status not in allowed:
            raise TransportError(f"任务状态不能从 {prev} 迁到 {new_status}")

    ts = now or _utcnow()
    if job.started_at is None and new_status in (
        "moving_pickup", "picking_up", "moving_dropoff", "dropping_off", "done",
    ):
        job.started_at = ts

    if new_status == "moving_dropoff":
        ledger.set_movements_status(
            db, job.id, (ledger.STATUS_RESERVED,), ledger.STATUS_IN_TRANSIT
        )
    elif new_status == "done":
        # 正常应该已经是 in_transit —— 兼容直接收尾（queued 直接 done 的测试）
        ledger.set_movements_status(
            db, job.id, (ledger.STATUS_RESERVED, ledger.STATUS_IN_TRANSIT), ledger.STATUS_DONE
        )
    elif new_status in ("failed", "cancelled"):
        ledger.return_movements(
            db, job.id,
            note=(error_message or ("任务失败退账" if new_status == "failed" else "任务取消退账")),
        )

    job.status = new_status
    job.status_text = JOB_STATUS_TEXT.get(new_status, new_status)
    job.updated_at = ts
    if error_message is not None:
        job.error_message = error_message
    if new_status in TERMINAL_JOB_STATUSES:
        job.finished_at = ts
    db.flush()
    return job


def advance_job(db: Session, job_id: str, new_status: str,
                error_message: Optional[str] = None, now: Optional[datetime] = None
                ) -> MaterialTransportJobModel:
    """按 job_id 推进（便捷封装）。"""
    job = db.query(MaterialTransportJobModel).filter(MaterialTransportJobModel.id == job_id).first()
    if job is None:
        raise TransportError(f"任务不存在: {job_id}")
    return transition_job(db, job, new_status, error_message=error_message, now=now)


def cancel_job(db: Session, job_id: str, now: Optional[datetime] = None) -> MaterialTransportJobModel:
    """取消一个任务：终态 → cancelled，并将该 job 的活跃流水退账（returned）。"""
    job = db.query(MaterialTransportJobModel).filter(MaterialTransportJobModel.id == job_id).first()
    if job is None:
        raise TransportError(f"任务不存在: {job_id}")
    if job.status in TERMINAL_JOB_STATUSES:
        return job  # 幂等：已终态不重复改
    return transition_job(db, job, "cancelled", error_message="已取消", now=now)


def emergency_stop(db: Session, now: Optional[datetime] = None) -> dict[str, Any]:
    """急停：所有活跃运输任务 → cancelled，活跃流水全部 returned 退账。"""
    ts = now or _utcnow()
    jobs = (
        db.query(MaterialTransportJobModel)
        .filter(MaterialTransportJobModel.status.in_(list(ACTIVE_JOB_STATUSES)))
        .all()
    )
    stopped = 0
    for job in jobs:
        job.status = "cancelled"
        job.status_text = "已急停"
        job.error_message = "紧急停止"
        job.finished_at = ts
        job.updated_at = ts
        ledger.return_movements(db, job.id, note="紧急停止退账")
        stopped += 1
    if stopped:
        db.flush()
    return {"stopped": stopped, "job_ids": [j.id for j in jobs]}


# =====================================================================
# 低库存规则评估
# =====================================================================

def _rule_matches_active_job(db: Session, rule: MaterialTransportRuleModel) -> bool:
    """在途去重：同规则已有活跃任务，或同线路+同物品已有活跃任务 → 跳过。"""
    jobs = (
        db.query(MaterialTransportJobModel)
        .filter(MaterialTransportJobModel.status.in_(list(ACTIVE_JOB_STATUSES)))
        .all()
    )
    for j in jobs:
        if rule.id and j.rule_id == rule.id:
            return True
        if (j.source_point_id == rule.source_point_id
                and j.target_point_id == rule.target_point_id
                and j.item_id == rule.item_id):
            return True
    return False


def _rule_recent_jobs(db: Session, rule: MaterialTransportRuleModel,
                      now: datetime) -> int:
    """最近 1 小时该规则创建的任务数（不限是否取消 —— 已消耗的限额仍算）。"""
    cutoff = now - timedelta(hours=1)
    rows = (
        db.query(MaterialTransportJobModel)
        .filter(MaterialTransportJobModel.rule_id == rule.id)
        .all()
    )
    cnt = 0
    for j in rows:
        ct = _as_utc(j.created_at)
        if ct is not None and ct >= cutoff:
            cnt += 1
    return cnt


def evaluate_rules(db: Session, *, dry_run: bool = True,
                   now: Optional[datetime] = None) -> dict[str, Any]:
    """逐条评估启用的低库存规则；返回 {evaluated, triggered, dry_run, details}。

    ``dry_run=True``（默认）只报将要触发什么，**不建任务、不改状态**；
    非 dry_run 时才真正创建 queued 任务并 ledger.reserve。
    """
    ts = now or _utcnow()
    rules = (
        db.query(MaterialTransportRuleModel)
        .filter(MaterialTransportRuleModel.enabled == True)  # noqa: E712
        .order_by(MaterialTransportRuleModel.priority.desc(),
                  MaterialTransportRuleModel.id.asc())
        .all()
    )
    details: list[dict[str, Any]] = []
    triggered = 0

    for rule in rules:
        reason = ""
        triggered_this = False
        job: Optional[MaterialTransportJobModel] = None

        if not rule.source_point_id or not rule.target_point_id or not rule.item_id:
            reason = "配置不完整"
        elif rule.source_point_id == rule.target_point_id:
            reason = "来源点=目标点"
        elif _rule_matches_active_job(db, rule):
            reason = "在途去重（已有活跃任务）"
        else:
            row = ledger.row_for(db, rule.target_point_id, rule.item_id)
            target_avail = int(row["available"]) if row else 0
            threshold = int(rule.threshold or 0)
            hyst = int(rule.hysteresis_buffer or 0)

            # 迟滞：触发后会锁住，直到回 stock >= threshold + buffer 才重新武装
            if bool(rule.hysteresis_locked):
                if target_avail >= threshold + hyst:
                    rule.hysteresis_locked = False
                else:
                    reason = "迟滞锁定（等待回升到阈值+缓冲）"

            if not reason and target_avail >= threshold:
                reason = "未低于阈值"
            if not reason and rule.last_triggered_at is not None:
                last = _as_utc(rule.last_triggered_at)
                cooldown = int(rule.cooldown_s or 0)
                if last is not None and (ts - last).total_seconds() < cooldown:
                    reason = "冷却中"
            if not reason:
                max_per_hour = int(rule.max_per_hour or 0)
                if max_per_hour > 0 and _rule_recent_jobs(db, rule, ts) >= max_per_hour:
                    reason = "每小时限额"
            if not reason:
                source_avail = ledger.available(db, rule.source_point_id, rule.item_id)
                if source_avail <= 0:
                    reason = "来源点无可用库存"
                else:
                    count = min(int(rule.transfer_count or 0), source_avail)
                    if count <= 0:
                        reason = "transfer_count 无效"
                    else:
                        triggered_this = True
                        triggered += 1
                        if not dry_run:
                            job = create_job(
                                db,
                                source_point_id=rule.source_point_id,
                                target_point_id=rule.target_point_id,
                                item_id=rule.item_id,
                                count=count,
                                bot_id=None,
                                rule_id=rule.id,
                                note=f"低库存规则触发（阈值 {threshold}）",
                                now=ts,
                            )
                            rule.last_triggered_at = ts
                            rule.hysteresis_locked = True
                            rule.last_note = f"已触发：任务 {job.id}，{count} 个 {rule.item_id}"
                            rule.updated_at = ts

        details.append({
            "rule_id": rule.id,
            "rule_name": rule.name,
            "triggered": triggered_this,
            "reason": reason,
            "job_id": job.id if job else None,
        })

    if not dry_run:
        db.flush()
    return {"evaluated": len(rules), "triggered": triggered,
            "dry_run": bool(dry_run), "details": details}


# 兼容可能被叫的名字
evaluate_low_stock_rules = evaluate_rules


# =====================================================================
# 总览 / bot 当前动作文本
# =====================================================================

def collect_bot_states(db: Session) -> list[dict[str, Any]]:
    """Bot 当前在做什么（用户第 9 问：只要动作文本，不要精确坐标/轨迹）。

    ① 活跃运输任务：用 job.bot_id + status_text；
    ② 挂假人的机器：point.afk_bot_id → 「挂机中」；
    没有 bot 的活跃任务跳过（等调度分配）。
    """
    point_name = {p.id: (p.name or p.id) for p in db.query(MaterialPointModel).all()}
    states: dict[str, dict[str, Any]] = {}

    jobs = (
        db.query(MaterialTransportJobModel)
        .filter(MaterialTransportJobModel.status.in_(list(ACTIVE_JOB_STATUSES)))
        .order_by(MaterialTransportJobModel.updated_at.desc())
        .all()
    )
    for j in jobs:
        if not j.bot_id:
            continue
        states[j.bot_id] = {
            "bot_id": j.bot_id,
            "status_text": j.status_text or JOB_STATUS_TEXT.get(j.status, ""),
            "job_id": j.id,
            "point_name": point_name.get(j.target_point_id) or point_name.get(j.source_point_id),
            "updated_at": _iso(j.updated_at or j.created_at),
        }

    for p in db.query(MaterialPointModel).all():
        if p.keep_loaded and p.afk_bot_id and p.afk_bot_id not in states:
            states[p.afk_bot_id] = {
                "bot_id": p.afk_bot_id,
                "status_text": "挂机中",
                "job_id": None,
                "point_name": p.name or p.id,
                "updated_at": _iso(p.updated_at),
            }

    return sorted(states.values(), key=lambda x: x["bot_id"])


def build_overview(db: Session) -> dict[str, Any]:
    """GET /overview 的完整返回（严格字段名 = 前端 MaterialCenterOverview）。"""
    from vmtools_next.data.models.material_center import (
        MaterialPointModel, MaterialTransportJobModel, MaterialTransportRuleModel,
    )

    points = db.query(MaterialPointModel).all()
    machines = [p for p in points if p.point_type == "machine"]
    active_jobs = (
        db.query(MaterialTransportJobModel)
        .filter(MaterialTransportJobModel.status.in_(list(ACTIVE_JOB_STATUSES)))
        .count()
    )
    active_rules = (
        db.query(MaterialTransportRuleModel)
        .filter(MaterialTransportRuleModel.enabled == True)  # noqa: E712
        .count()
    )
    return {
        "points_count": len(points),
        "machines_count": len(machines),
        "running_machines": sum(1 for p in machines if p.machine_status == "running"),
        "active_jobs": int(active_jobs or 0),
        "active_rules": int(active_rules or 0),
        "discrepancy_count": ledger.count_discrepancies(db),
        "bot_states": collect_bot_states(db),
    }
