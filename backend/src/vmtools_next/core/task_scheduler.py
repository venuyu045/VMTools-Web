"""Task Scheduler — 统一任务调度器（2026-08-12，实施计划阶段 2）。

设计（参考 scan_queue_manager 的 DB 队列 + 调度循环模式）：
- 地图画任务：`MapArtTask.status == "pending"` = 排队中；`"running"` = 执行中；
  并发上限 `task_max_concurrent_build`（默认 1）；running 完成后自动启动最早 pending。
- 防竞态：调度器取出 pending 后**立即置 running 落库**再执行启动（避免轮询间隔内
  下一轮重复选中同一任务）。
- 孤儿清理：后端重启/崩溃残留的 running（coordinator 已不在内存）→ 置 failed。
- 实时广播：任务状态变化统一 emit `task_queue_update`（任务中心实时刷新）。
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone

from sqlalchemy import update

from vmtools_next.data.db import get_session_factory, sio
from vmtools_next.infra.logging import get_logger

logger = get_logger("task_scheduler")

_TRUTHY_ENV = {"1", "true", "yes", "on"}
_TERMINAL_TASK_STATUSES = ("completed", "failed", "cancelled")


def _read_dispatch_queue_env() -> bool:
    """读取 VMT_DISPATCH_QUEUE_ENABLED 环境变量（默认关闭）。"""
    raw = os.environ.get("VMT_DISPATCH_QUEUE_ENABLED", "").strip().lower()
    return raw in _TRUTHY_ENV


DEFAULT_LOGISTICS_ITEM_COUNT = 64


def _resolve_logistics_item_count(tpl, wp) -> int:
    """2026-12-10(B5)：物流取货量不再硬编码 64，按模板/参数取值。

    优先级：
      1) template.item_count（若模型后续新增该字段，forward-compat）
      2) waypoint.item_count（同上）
      3) waypoint.transfer_slots 若为 JSON 对象且含正整数 "count"
      4) 默认 DEFAULT_LOGISTICS_ITEM_COUNT(64)
    """
    for src in (tpl, wp):
        if src is None:
            continue
        v = getattr(src, "item_count", None)
        if isinstance(v, int) and v > 0:
            return v
    raw = getattr(wp, "transfer_slots", None) if wp is not None else None
    if raw:
        try:
            import json as _json
            parsed = _json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(parsed, dict):
                v = parsed.get("count")
                if isinstance(v, int) and v > 0:
                    return v
        except Exception:
            pass
    return DEFAULT_LOGISTICS_ITEM_COUNT


class TaskScheduler:
    """Manages the auto-scheduling queue for build / logistics tasks."""

    def __init__(self, max_concurrent_build: int = 1, poll_interval: float = 2.0,
                 max_concurrent_logistics: int = 1,
                 dispatch_queue_enabled: bool | None = None):
        self._max_concurrent_build = max_concurrent_build
        self._max_concurrent_logistics = max_concurrent_logistics
        self._poll_interval = poll_interval
        # 默认关闭，保持与现行调度语义 100% 兼容；可通过参数或 VMT_DISPATCH_QUEUE_ENABLED=1 开启
        self._dispatch_queue_enabled = (
            _read_dispatch_queue_env()
            if dispatch_queue_enabled is None
            else bool(dispatch_queue_enabled)
        )
        self._scheduler_task: asyncio.Task | None = None
        self._running = False
        self._logistics_runners: dict[str, object] = {}  # run_id -> MfLogisticsRunner

    # ── 生命周期 ──

    async def start(self) -> None:
        self._running = True
        # 孤儿清理：后端重启后内存 coordinator 已不存在。
        # ⚠️ 2026-12-11（契约五.3 / Lead 补充）：**不能一律置 failed**——跨重启/维护
        #   恢复要求「有断点的任务自动续建」。改为按断点判定：
        #     · 有 MapArtTaskProgress 断点（或已标 PAUSED_BY_MAINTENANCE）→ 置 pending，
        #       交调度循环重新启动（启动时 startup_sequence(reconcile=True) 以世界状态
        #       对账续建）；
        #     · 无任何断点的裸 running（崩溃时尚未落盘）→ 仍置 failed（无法可靠续建）。
        try:
            from vmtools_next.data.models.build_map_art import MapArtTask, MapArtTaskProgress
            Session = get_session_factory()
            db = Session()
            try:
                orphans = db.query(MapArtTask).filter(
                    MapArtTask.status == "running",
                ).all()
                if orphans:
                    now = datetime.now(timezone.utc)
                    resumed = failed = 0
                    for t in orphans:
                        has_ckpt = db.query(MapArtTaskProgress.id).filter(
                            MapArtTaskProgress.task_id == t.task_id,
                        ).first() is not None
                        if has_ckpt or getattr(t, "pause_reason", None) == "PAUSED_BY_MAINTENANCE":
                            t.status = "pending"
                            t.completed_at = None
                            t.error_message = "后端重启，任务已转入待恢复队列（断点续建）"
                            resumed += 1
                        else:
                            t.status = "failed"
                            t.error_message = "后端重启，任务中断（无可恢复断点）"
                            t.completed_at = now
                            failed += 1
                    db.commit()
                    logger.info(
                        "TaskScheduler 启动恢复：{} 个有断点任务转待恢复(pending)，{} 个无断点置 failed",
                        resumed, failed,
                    )
            finally:
                db.close()
        except Exception as e:
            logger.warning("Orphan task cleanup failed: {}", e)

        # ⚠️ 2026-10-20 审查修复（严重·物流 run 永久 running）：
        #   上面的孤儿清理只覆盖 MapArtTask；ScanQueueManager.start() 另清 scan_queue。
        #   但 `logistics_task_runs` **没有任何清理** → 物流 run 运行中重启后端（或容器
        #   OOM 重启）后，该行永远停在 running：
        #     ① `_pick_logistics_candidates` 用 `status=="running"` 计数并发，
        #        默认 max_concurrent=1 → **之后所有物流任务永不启动**；
        #     ② `_bot_busy` 见该 bot 有 running run → **该 Bot 永不派物流**；
        #     ③ main._periodic_broadcast 每 5s 把这条幽灵任务推给前端，显示永远不动。
        #   修复：与地图画同样口径，重启时把 running/paused 的 run 标记为 failed。
        try:
            from vmtools_next.data.models.logistics import LogisticsTaskRunModel
            Session = get_session_factory()
            db = Session()
            try:
                orphan_runs = db.query(LogisticsTaskRunModel).filter(
                    LogisticsTaskRunModel.status.in_(["running", "paused"]),
                ).all()
                if orphan_runs:
                    now = datetime.now(timezone.utc)
                    for run in orphan_runs:
                        run.status = "failed"
                        run.error_message = "后端重启，物流任务中断（调度器孤儿清理）"
                        run.finished_at = now
                    db.commit()
                    logger.info("TaskScheduler cleaned {} orphan logistics runs", len(orphan_runs))
            finally:
                db.close()
        except Exception as e:
            logger.warning("Orphan logistics run cleanup failed: {}", e)

        self._scheduler_task = asyncio.create_task(self._scheduler_loop())
        logger.info(
            "TaskScheduler started (max_concurrent_build={}, dispatch_queue_enabled={})",
            self._max_concurrent_build, self._dispatch_queue_enabled,
        )

    async def stop(self) -> None:
        self._running = False
        if self._scheduler_task:
            self._scheduler_task.cancel()
            try:
                await self._scheduler_task
            except asyncio.CancelledError:
                pass
            self._scheduler_task = None
        logger.info("TaskScheduler stopped")

    # ── 调度循环 ──

    async def _scheduler_loop(self) -> None:
        while self._running:
            try:
                await self.schedule_once()
            except Exception as e:
                logger.warning("Task scheduler error: {}", e)
            await asyncio.sleep(self._poll_interval)

    async def schedule_once(self) -> None:
        """启动排队中的地图画/物流任务，直到达到各自并发上限。"""
        # ── 调度队列状态回写（仅当 VMT_DISPATCH_QUEUE_ENABLED 开启）──
        if self._dispatch_queue_enabled:
            await asyncio.to_thread(self._sync_dispatch_queue_status_sync)

        # ── 地图画调度 ──
        map_art_candidates = await self._pick_map_art_candidates()
        for task_id in map_art_candidates:
            await self._start_map_art(task_id)

        # ── 物流调度 ──
        # 2026-10-15 审查修复：物流为长任务（可达数十分钟），且 _start_logistics 内部
        # 会 `await runner._task` 直到整条物流链结束。若在此处 await，schedule_once 会
        # 被阻塞整个物流时长 → 排队中的地图画任务（max_concurrent_build）无法被调度。
        # 改为后台任务执行；并发上限由 DB status=running 计数保证（见 _pick_logistics_candidates）。
        logistics_candidates = await self._pick_logistics_candidates()
        for run_id in logistics_candidates:
            # 后台执行 + 异常兜底（原为 await，异常会被 _scheduler_loop 捕获记录；
            # 改为后台任务后需自行兜底，避免 "Task exception was never retrieved"）
            asyncio.create_task(self._spawn_logistics(run_id))

    async def _spawn_logistics(self, run_id: str) -> None:
        """物流执行包装：后台任务内吞掉异常并记录（保持原有日志行为）。"""
        try:
            await self._start_logistics(run_id)
        except Exception as e:  # noqa: BLE001 — 与 _scheduler_loop 的兜底口径一致
            logger.warning("Logistics runner error {}: {}", run_id[:8], e)

    # ── 地图画 ──

    async def _pick_map_art_candidates(self) -> list[str]:
        """取最早 pending 地图画任务（立即置 running 防竞态）。

        ⚠️ 2026-11-01 事故（§六.106）：同步 DB 操作**必须**放进 worker 线程。
        原实现在事件循环里直接 `db.query(...)`，连接池耗尽时 `checkout()`
        同步阻塞 30 秒 → 整个 asyncio 事件循环冻死 → 全站 504。
        py-spy 抓到的现场就是本函数卡在 `sqlalchemy/pool/base.py:712 checkout`。
        """
        return await asyncio.to_thread(self._pick_map_art_candidates_sync)

    def _sync_dispatch_queue_status_sync(self) -> int:
        """同步 dispatch_task_queue 中 running 行的终态（收口为 done）。"""
        from vmtools_next.data.models.dispatch import DispatchTaskQueue
        from vmtools_next.data.models.build_map_art import MapArtTask
        from vmtools_next.data.models.logistics import LogisticsTaskRunModel
        from vmtools_next.data.models.warehouse import ScanQueueModel

        Session = get_session_factory()
        db = Session()
        updated = 0
        try:
            running_rows = db.query(DispatchTaskQueue).filter(
                DispatchTaskQueue.status == "running",
            ).all()
            if not running_rows:
                return 0
            for q in running_rows:
                terminal = False
                if q.task_type == "map_art":
                    t = db.query(MapArtTask.status).filter(MapArtTask.task_id == q.task_id).first()
                    terminal = (t is None) or (t[0] in _TERMINAL_TASK_STATUSES)
                elif q.task_type == "logistics":
                    r = db.query(LogisticsTaskRunModel.status).filter(
                        LogisticsTaskRunModel.run_id == q.task_id
                    ).first()
                    terminal = (r is None) or (r[0] in _TERMINAL_TASK_STATUSES)
                elif q.task_type == "scan":
                    s = db.query(ScanQueueModel.status).filter(
                        ScanQueueModel.queue_id == q.task_id
                    ).first()
                    terminal = (s is None) or (s[0] in _TERMINAL_TASK_STATUSES)
                if terminal:
                    q.status = "done"
                    updated += 1
            if updated:
                db.commit()
        except Exception as e:
            db.rollback()
            logger.warning("同步 dispatch_task_queue 状态失败: {}", e)
        finally:
            db.close()
        return updated

    def _pop_dispatch_queue_map_art_sync(self, db, slot: int) -> list[str]:
        """按 priority DESC, seq ASC, created_at ASC 消费 dispatch_task_queue 中的地图画任务。

        使用条件 UPDATE 原子抢占（WHERE id=? AND status='queued'），避免多调度器双认领。
        """
        from vmtools_next.data.models.dispatch import DispatchTaskQueue
        from vmtools_next.data.models.build_map_art import MapArtTask, MapArtBotAssignment

        claimed: list[str] = []
        if slot <= 0:
            return claimed

        rows = db.query(DispatchTaskQueue).filter(
            DispatchTaskQueue.task_type == "map_art",
            DispatchTaskQueue.status == "queued",
        ).order_by(
            DispatchTaskQueue.priority.desc(),
            DispatchTaskQueue.seq.asc(),
            DispatchTaskQueue.created_at.asc(),
        ).limit(max(slot * 4, 8)).all()

        for q in rows:
            if len(claimed) >= slot:
                break
            task = db.query(MapArtTask).filter(MapArtTask.task_id == q.task_id).first()
            if task is None or task.status in _TERMINAL_TASK_STATUSES:
                # 对应任务不存在或已终态：收口 queue 行避免队头阻塞
                db.execute(
                    update(DispatchTaskQueue)
                    .where(DispatchTaskQueue.id == q.id, DispatchTaskQueue.status == "queued")
                    .values(status="done")
                )
                db.commit()
                continue
            if task.status == "running":
                # 任务已被外部启动：同步队列行状态为 running，避免重复拉起
                db.execute(
                    update(DispatchTaskQueue)
                    .where(DispatchTaskQueue.id == q.id, DispatchTaskQueue.status == "queued")
                    .values(status="running")
                )
                db.commit()
                continue
            if task.status != "pending":
                # paused / draft 等非 pending 状态暂不消费，留待后续轮询
                continue
            if q.bot_id and self._bot_busy(q.bot_id, db):
                # 指定 Bot 正忙，跳过等待空闲
                continue

            # 原子抢占队列行
            res_q = db.execute(
                update(DispatchTaskQueue)
                .where(DispatchTaskQueue.id == q.id, DispatchTaskQueue.status == "queued")
                .values(status="running")
            )
            if res_q.rowcount != 1:
                db.rollback()
                continue

            # 原子抢占地图画任务本身
            now = datetime.now(timezone.utc)
            res_t = db.execute(
                update(MapArtTask)
                .where(MapArtTask.task_id == task.task_id, MapArtTask.status == "pending")
                .values(status="running", started_at=now)
            )
            if res_t.rowcount != 1:
                # 抢占任务失败（可能已被另一调度器启动）：回滚本轮抢占
                db.rollback()
                continue

            # 如队列指定了 Bot，确保该任务存在活跃的 Bot 分配记录
            if q.bot_id:
                existing = db.query(MapArtBotAssignment).filter(
                    MapArtBotAssignment.task_id == task.task_id,
                    MapArtBotAssignment.bot_id == q.bot_id,
                ).first()
                if existing is None:
                    db.add(MapArtBotAssignment(
                        task_id=task.task_id,
                        bot_id=q.bot_id,
                        state="idle",
                    ))
                elif existing.state == "released":
                    existing.state = "idle"

            db.commit()
            claimed.append(task.task_id)
        return claimed

    def _pop_dispatch_queue_logistics_sync(self, db, slot: int) -> list[str]:
        """按 priority DESC, seq ASC, created_at ASC 消费 dispatch_task_queue 中的物流任务（R9 统一调度）。

        与地图画版同口径：条件 UPDATE 原子抢占，避免多调度器双认领。
        """
        from vmtools_next.data.models.dispatch import DispatchTaskQueue
        from vmtools_next.data.models.logistics import LogisticsTaskRunModel

        claimed: list[str] = []
        if slot <= 0:
            return claimed

        rows = db.query(DispatchTaskQueue).filter(
            DispatchTaskQueue.task_type == "logistics",
            DispatchTaskQueue.status == "queued",
        ).order_by(
            DispatchTaskQueue.priority.desc(),
            DispatchTaskQueue.seq.asc(),
            DispatchTaskQueue.created_at.asc(),
        ).limit(max(slot * 4, 8)).all()

        for q in rows:
            if len(claimed) >= slot:
                break
            run = db.query(LogisticsTaskRunModel).filter(
                LogisticsTaskRunModel.run_id == q.task_id).first()
            if run is None or run.status in _TERMINAL_TASK_STATUSES:
                # 对应任务不存在或已终态：收口 queue 行避免队头阻塞
                db.execute(
                    update(DispatchTaskQueue)
                    .where(DispatchTaskQueue.id == q.id, DispatchTaskQueue.status == "queued")
                    .values(status="done")
                )
                db.commit()
                continue
            if run.status == "running":
                # 任务已被外部启动：同步队列行状态为 running，避免重复拉起
                db.execute(
                    update(DispatchTaskQueue)
                    .where(DispatchTaskQueue.id == q.id, DispatchTaskQueue.status == "queued")
                    .values(status="running")
                )
                db.commit()
                continue
            if run.status != "pending":
                # paused 等非 pending 状态暂不消费，留待后续轮询
                continue
            if (q.bot_id or run.bot_id) and self._bot_busy(q.bot_id or run.bot_id, db):
                continue

            # 原子抢占队列行
            res_q = db.execute(
                update(DispatchTaskQueue)
                .where(DispatchTaskQueue.id == q.id, DispatchTaskQueue.status == "queued")
                .values(status="running")
            )
            if res_q.rowcount != 1:
                db.rollback()
                continue

            # 原子抢占物流 run 本身
            res_t = db.execute(
                update(LogisticsTaskRunModel)
                .where(LogisticsTaskRunModel.run_id == run.run_id,
                       LogisticsTaskRunModel.status == "pending")
                .values(status="running")
            )
            if res_t.rowcount != 1:
                db.rollback()
                continue

            db.commit()
            claimed.append(run.run_id)
        return claimed

    def _pop_dispatch_queue_scan_sync(self, db, slot: int) -> list[str]:
        """按 priority DESC, seq ASC, created_at ASC 消费 dispatch_task_queue 中的扫描任务（R9 统一调度）。

        扫描队列（ScanQueueManager）在 dispatch_queue_enabled 时先来这里按调度队列顺序取；
        原子 UPDATE 抢占，避免与 ScanQueueManager 自己的 pending 查询重复认领。
        """
        from vmtools_next.data.models.dispatch import DispatchTaskQueue
        from vmtools_next.data.models.warehouse import ScanQueueModel

        claimed: list[str] = []
        if slot <= 0:
            return claimed

        rows = db.query(DispatchTaskQueue).filter(
            DispatchTaskQueue.task_type == "scan",
            DispatchTaskQueue.status == "queued",
        ).order_by(
            DispatchTaskQueue.priority.desc(),
            DispatchTaskQueue.seq.asc(),
            DispatchTaskQueue.created_at.asc(),
        ).limit(max(slot * 4, 8)).all()

        for q in rows:
            if len(claimed) >= slot:
                break
            scan = db.query(ScanQueueModel).filter(
                ScanQueueModel.queue_id == q.task_id).first()
            if scan is None or scan.status in _TERMINAL_TASK_STATUSES:
                db.execute(
                    update(DispatchTaskQueue)
                    .where(DispatchTaskQueue.id == q.id, DispatchTaskQueue.status == "queued")
                    .values(status="done")
                )
                db.commit()
                continue
            if scan.status == "running":
                db.execute(
                    update(DispatchTaskQueue)
                    .where(DispatchTaskQueue.id == q.id, DispatchTaskQueue.status == "queued")
                    .values(status="running")
                )
                db.commit()
                continue
            if scan.status != "pending":
                continue
            if (q.bot_id or scan.bot_id) and self._bot_busy(q.bot_id or scan.bot_id, db):
                continue

            res_q = db.execute(
                update(DispatchTaskQueue)
                .where(DispatchTaskQueue.id == q.id, DispatchTaskQueue.status == "queued")
                .values(status="running")
            )
            if res_q.rowcount != 1:
                db.rollback()
                continue

            res_t = db.execute(
                update(ScanQueueModel)
                .where(ScanQueueModel.queue_id == scan.queue_id,
                       ScanQueueModel.status == "pending")
                .values(status="running", started_at=datetime.now(timezone.utc))
            )
            if res_t.rowcount != 1:
                db.rollback()
                continue

            db.commit()
            claimed.append(scan.queue_id)
        return claimed

    def _pick_map_art_candidates_sync(self) -> list[str]:
        """同步实现体（由 _pick_map_art_candidates 在 worker 线程中调用）。"""
        from vmtools_next.data.models.build_map_art import MapArtTask

        Session = get_session_factory()
        db = Session()
        candidates: list[str] = []
        try:
            running = db.query(MapArtTask).filter(
                MapArtTask.status == "running",
            ).count()
            if running >= self._max_concurrent_build:
                return candidates
            slot = self._max_concurrent_build - running

            # 开启开关时优先按 dispatch_task_queue 顺序消费
            if self._dispatch_queue_enabled:
                candidates.extend(self._pop_dispatch_queue_map_art_sync(db, slot))
                slot = self._max_concurrent_build - running - len(candidates)
                if slot <= 0:
                    return candidates

            query = db.query(MapArtTask).filter(MapArtTask.status == "pending")
            if candidates:
                query = query.filter(~MapArtTask.task_id.in_(candidates))
            pending = query.order_by(
                MapArtTask.created_at.asc(),
            ).limit(slot).all()
            for t in pending:
                res = db.execute(
                    update(MapArtTask)
                    .where(MapArtTask.task_id == t.task_id, MapArtTask.status == "pending")
                    .values(status="running", started_at=datetime.now(timezone.utc))
                )
                if res.rowcount == 1:
                    db.commit()
                    candidates.append(t.task_id)
                else:
                    db.rollback()
        finally:
            db.close()
        return candidates

    async def _start_map_art(self, task_id: str) -> None:
        """启动单个地图画任务；失败置 failed 并继续调度下一个。

        2026-10-28 B12（build_mode 三处默认值统一）：本调度器**不读 build_mode**，
        也不自行选择协调器——column/strip 的判定与默认值统一在
        ``execute_map_art_start()`` → ``resolve_build_mode()`` 里（默认 column）。
        调度路径与 API 手动启动因此天然同源，不要在调度器里再写默认值。
        """
        from vmtools_next.data.models.build_map_art import MapArtTask
        from vmtools_next.api.routers.build_map_art import execute_map_art_start

        Session = get_session_factory()
        db = Session()
        try:
            ok, msg = await execute_map_art_start(task_id, db)
            if not ok:
                t = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
                if t:
                    t.status = "failed"
                    t.error_message = msg
                    t.completed_at = datetime.now(timezone.utc)
                    if self._dispatch_queue_enabled:
                        from vmtools_next.data.models.dispatch import DispatchTaskQueue
                        db.execute(
                            update(DispatchTaskQueue)
                            .where(
                                DispatchTaskQueue.task_type == "map_art",
                                DispatchTaskQueue.task_id == task_id,
                                DispatchTaskQueue.status == "running",
                            )
                            .values(status="done")
                        )
                    db.commit()
                    logger.warning("Task {} auto-start failed: {}", task_id, msg)
        finally:
            db.close()

        await self.broadcast_queue()
        # 失败后立即尝试启动下一个排队任务（若本任务成功，running 已占满无需再取）
        await self.schedule_once()

    # ── 物流（MF，2026-08-12 阶段 3） ──

    async def _pick_logistics_candidates(self) -> list[str]:
        """取最早 pending 物流 run（立即置 running 防竞态；跳过 bot 被占用的）。

        ⚠️ 2026-11-01 事故（§六.106）：同步 DB 操作放进 worker 线程。
        """
        return await asyncio.to_thread(self._pick_logistics_candidates_sync)

    def _pick_logistics_candidates_sync(self) -> list[str]:
        """同步实现体（由 _pick_logistics_candidates 在 worker 线程中调用）。"""
        from vmtools_next.data.models.logistics import LogisticsTaskRunModel

        Session = get_session_factory()
        db = Session()
        candidates: list[str] = []
        try:
            # 2026-10-15 审查修复：并发数改按 DB 中 status=running 的物流 run 计数。
            # 原用 len(self._logistics_runners)（内存字典）计数，而 runner 是在
            # _start_logistics（await 执行整条物流链）内部才登记的 → schedule_once
            # 一旦 await，整个调度循环被物流任务阻塞（数以分钟计），期间排队中的
            # 地图画/其它物流都无法被调度。改为 DB 计数后，schedule_once 可把
            # 物流执行放到后台任务，不再阻塞调度循环。
            running = db.query(LogisticsTaskRunModel).filter(
                LogisticsTaskRunModel.status == "running").count()
            if running >= self._max_concurrent_logistics:
                return candidates
            slot = self._max_concurrent_logistics - running
            # 统一调度队列：开关开启时优先按 dispatch_task_queue 的 priority/seq 顺序消费
            if self._dispatch_queue_enabled:
                candidates.extend(self._pop_dispatch_queue_logistics_sync(db, slot))
                slot = self._max_concurrent_logistics - running - len(candidates)
                if slot <= 0:
                    return candidates
            pending_query = db.query(LogisticsTaskRunModel).filter(
                LogisticsTaskRunModel.status == "pending",
            )
            if candidates:
                pending_query = pending_query.filter(~LogisticsTaskRunModel.run_id.in_(candidates))
            pending = pending_query.order_by(
                LogisticsTaskRunModel.started_at.asc(),
            ).limit(slot * 3).all()  # 多取几个，过滤掉 bot 被占用的
            for r in pending:
                if len(candidates) >= slot:
                    break
                if self._bot_busy(r.bot_id, db):
                    continue
                # 原子抢占：UPDATE ... WHERE status='pending'，rowcount=1 才算领取成功，
                # 防止并发 schedule_once 重复领取同一 run 并双跑（与地图画领取逻辑一致）。
                res = db.execute(
                    update(LogisticsTaskRunModel)
                    .where(
                        LogisticsTaskRunModel.run_id == r.run_id,
                        LogisticsTaskRunModel.status == "pending",
                    )
                    .values(status="running", started_at=datetime.now(timezone.utc))
                )
                if res.rowcount != 1:
                    db.rollback()
                    continue
                db.commit()
                candidates.append(r.run_id)
        finally:
            db.close()
        return candidates

    def _bot_busy(self, bot_id: str, db) -> bool:
        """该 bot 是否已在运行中的地图画任务（assignment）、物流任务中，或手动标记「工作中」。"""
        try:
            # 手动标记「工作中」（2026-08-13 任务管理）：调度器不派活
            from vmtools_next.core.bot_work import get_manual_work
            if get_manual_work(db, bot_id) is not None:
                return True
            from vmtools_next.data.models.build_map_art import MapArtTask, MapArtBotAssignment
            from vmtools_next.data.models.logistics import LogisticsTaskRunModel
            running_tasks = db.query(MapArtTask.task_id).filter(
                MapArtTask.status == "running").all()
            if running_tasks:
                tids = [t[0] for t in running_tasks]
                if tids:
                    # ⚠️ 2026-10-20 审查修复（中等·移除的 Bot 永不派物流）：
                    #   原查询未过滤 state。而 manage_task_bot 移除 Bot 时只把
                    #   assignment 置 state="released"（不删行）→ 被移除的 Bot 仍被
                    #   判为"被任务占用"，只要该任务还在 running，这个 Bot 的物流 run
                    #   就一直留在 pending（不失败、不派活、无提示），重新加入也无济于事。
                    #   修复：与 manage_task_bot / _rebuild_assignments 口径一致，
                    #   排除已 released 的分配。
                    hit = db.query(MapArtBotAssignment).filter(
                        MapArtBotAssignment.task_id.in_(tids),
                        MapArtBotAssignment.bot_id == bot_id,
                        MapArtBotAssignment.state != "released",
                    ).first()
                    if hit:
                        return True
            hit2 = db.query(LogisticsTaskRunModel).filter(
                LogisticsTaskRunModel.bot_id == bot_id,
                LogisticsTaskRunModel.status.in_(["running", "paused"]),
            ).first()
            if hit2 is not None:
                return True
            # 2026-12-29 统一占用：扫描任务（running/paused）同样占用 Bot。
            # 此前漏了这一路 → 扫描与地图画/物流可抢同一 Bot；与 scan_queue_manager 双向互斥。
            from vmtools_next.data.models.warehouse import ScanQueueModel
            hit_scan = db.query(ScanQueueModel.queue_id).filter(
                ScanQueueModel.bot_id == bot_id,
                ScanQueueModel.status.in_(["running", "paused"]),
            ).first()
            if hit_scan is not None:
                return True
            if self._dispatch_queue_enabled:
                from vmtools_next.data.models.dispatch import DispatchTaskQueue
                hit3 = db.query(DispatchTaskQueue.id).filter(
                    DispatchTaskQueue.bot_id == bot_id,
                    DispatchTaskQueue.status == "running",
                ).first()
                if hit3 is not None:
                    return True
            return False
        except Exception:
            return False

    async def _start_logistics(self, run_id: str) -> None:
        """启动单个 MF 物流任务；失败置 failed 并继续调度下一个。"""
        from vmtools_next.data.models.logistics import (
            LogisticsTaskRunModel, LogisticsTaskTemplateModel,
            LogisticsWaypointModel, LogisticsDropPointModel,
        )
        from vmtools_next.core.mf_logistics_runner import MfLogisticsRunner
        from vmtools_next.main import get_pool_for_engine

        Session = get_session_factory()
        db = Session()
        try:
            run = db.query(LogisticsTaskRunModel).filter(
                LogisticsTaskRunModel.run_id == run_id).first()
            if not run:
                return
            tpl = db.query(LogisticsTaskTemplateModel).filter(
                LogisticsTaskTemplateModel.template_id == run.template_id).first()
            wp = db.query(LogisticsWaypointModel).filter(
                LogisticsWaypointModel.waypoint_id == (tpl.source_waypoint_id if tpl else None)).first()
            dp = db.query(LogisticsDropPointModel).filter(
                LogisticsDropPointModel.drop_point_id == (tpl.drop_point_id if tpl else None)).first()

            pool = get_pool_for_engine("mineflayer")
            client = pool.get_client(run.bot_id) if pool else None
            if not client:
                run.status = "failed"
                run.error_message = "Bot 未连接，无法启动物流任务"
                run.finished_at = datetime.now(timezone.utc)
                db.commit()
                logger.warning("Logistics run {} failed: bot {} not connected",
                               run_id[:8], run.bot_id)
                return

            runner = MfLogisticsRunner(
                run_id=run_id,
                bot_id=run.bot_id,
                client=client,
                source_teleport_cmd=(wp.teleport_command if wp else ""),
                container_x=(wp.container_x if wp else 0),
                container_y=(wp.container_y if wp else 0),
                container_z=(wp.container_z if wp else 0),
                item_type=(wp.item_id if wp and wp.item_id else (wp.item_name if wp else "")),
                item_count=_resolve_logistics_item_count(tpl, wp),
                drop_teleport_cmd=(dp.teleport_command if dp else ""),
                drop_x=(dp.drop_x or 0) if dp else 0,
                drop_y=(dp.drop_y or 0) if dp else 0,
                drop_z=(dp.drop_z or 0) if dp else 0,
                drop_method=(dp.drop_method if dp else "drop"),
                drop_container_xyz=(
                    (dp.container_x, dp.container_y, dp.container_z)
                    if dp and dp.drop_method == "container" and dp.container_x is not None else None
                ),
                wait_after_teleport=(wp.wait_after_teleport if wp and wp.wait_after_teleport else 5),
                loop_mode=(tpl.loop_mode if tpl else "once"),
            )
            self._logistics_runners[run_id] = runner
        finally:
            db.close()

        await runner.start()
        # 等待执行完成（watch 模式，完成后清理并继续调度）
        try:
            await runner._task
        except asyncio.CancelledError:
            pass
        finally:
            self._logistics_runners.pop(run_id, None)
            await self.broadcast_queue()
            await self.schedule_once()

    # ── 运行中 runner 访问器（供 API 层暂停/恢复/停止） ──

    def get_logistics_runner(self, run_id: str):
        """返回正在执行的物流 runner（不存在时 None）。

        ⚠️ 2026-10-20 审查修复（严重·暂停/停止接口不作用于执行器）：
          `_logistics_runners` 是 runner 的唯一持有者，但此前**没有任何对外访问器**
          （api/ 下全仓无 runner 引用）。于是 POST /api/logistics/tasks/{id}/pause
          和 /stop 只改 DB 一行，runner 仍在全速跑：
            · pause → runner 下一次 _set_state 把 status 覆写回 "running"，暂停失效；
            · stop  → runner 跑完本趟后 _complete("completed") 覆盖掉 "cancelled"。
          本方法把 runner 暴露给 API 层，让控制指令真正下达到执行器。
        """
        return self._logistics_runners.get(run_id)

    # ── 广播 ──

    async def broadcast_queue(self) -> None:
        """广播任务队列变化（任务中心 /tasks 实时刷新）。"""
        try:
            await sio.emit("task_queue_update", {
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            logger.debug("task_queue_update emit skipped: {}", e)


# 全局单例（main.py lifespan 初始化）
_task_scheduler: TaskScheduler | None = None


def get_task_scheduler() -> TaskScheduler | None:
    """返回全局任务调度器（未初始化时为 None）。"""
    return _task_scheduler


def set_task_scheduler(scheduler: TaskScheduler) -> None:
    global _task_scheduler
    _task_scheduler = scheduler
