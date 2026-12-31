"""Scan Queue Manager — 多仓库扫描队列与资源调度。

设计目标（面向几千万物品的大仓库）：
- 多仓库排队：一个时间点同时最多 ``max_concurrent_scans`` 个扫描在跑，
  其余 pending 排队，前面的完成后自动启动下一个。
- 资源分配：同一 bot 同一时间只跑一个扫描；每个扫描内部仍用
  WarehouseScanner 的 Semaphore(16) 并发读容器（NBT backpressure）。
- 实时进度：scan_progress 事件带 scanned/total/items/speed/eta，
  scan_status 落库 items_scanned。
- 崩溃不丢：扫描完成/取消时落库；结果分批 flush，避免超大事务。
"""
from __future__ import annotations

import asyncio
from collections import deque
import logging
import os
import time
import uuid
from datetime import datetime, timezone

from vmtools_next.data.db import get_session_factory, sio
from vmtools_next.infra.logging import get_logger

logger = get_logger("scan_queue")

# mineflayer scan_nearby_blocks 匹配的容器方块（逗号分隔）
_CONTAINER_MATCHING = (
    "chest,trapped_chest,barrel,hopper,dispenser,dropper,furnace,blast_furnace,"
    "smoker,brewing_stand,ender_chest,shulker_box,white_shulker_box,orange_shulker_box,"
    "magenta_shulker_box,light_blue_shulker_box,yellow_shulker_box,lime_shulker_box,"
    "pink_shulker_box,gray_shulker_box,light_gray_shulker_box,cyan_shulker_box,"
    "purple_shulker_box,blue_shulker_box,brown_shulker_box,green_shulker_box,red_shulker_box,black_shulker_box"
)

# 2026-12-10(T9-M1/L4)：显式 zone 按「子盒」分片逐个 scan_nearby_blocks，每个子盒单元格
# 上限（默认 20 万≈单次 ~0.5~1s，批间 await 让出事件循环；可由 env 覆盖）。分片 + 合并可
# 保证**大 zone 不因单次 max_cells 截断而漏容器**，且避免 Node 侧单次同步循环阻塞数秒。
_ZONE_SUB_BOX_CELLS = int(os.getenv("VMT_SCAN_ZONE_SUB_BOX_CELLS", "200000") or 200000)

# 2026-12-10(T9-M2)：降级前的登录就绪门控超时（秒）；不支持 open 兜底的客户端保留的 Servux
# 长等待（秒）；以及是否在僵死连接时重建一次 mineflayer WS。
_SCAN_LOGIN_READY_TIMEOUT = float(os.getenv("VMT_SCAN_LOGIN_READY_TIMEOUT", "60") or 60)
_SERVUX_LONG_WAIT = float(os.getenv("VMT_SCAN_SERVUX_LONG_WAIT", "180") or 180)
_SCAN_MF_RECONNECT = (os.getenv("VMT_SCAN_MF_RECONNECT", "1") or "1") not in ("0", "false", "False")


def _scheduler_bot_busy(bot_id: str, db) -> bool:
    """统一占用判定（与 TaskScheduler._bot_busy 同口径，2026-12-29 统一调度优化）。

    优先用全局 TaskScheduler（它带有 config 的 dispatch_queue_enabled 开关）；没有则
    用临时 TaskScheduler 的纯模型查询（地图画 assignment / 物流 run / 扫描队列）。
    任何异常都吞掉按「不忙」处理，绝不阻断扫描主流程。
    """
    try:
        from vmtools_next.core.task_scheduler import get_task_scheduler
        sched = get_task_scheduler()
        if sched is not None:
            return bool(sched._bot_busy(bot_id, db))
    except Exception:
        pass
    try:
        from vmtools_next.core.task_scheduler import TaskScheduler
        return bool(TaskScheduler()._bot_busy(bot_id, db))
    except Exception:
        return False


def _iter_sub_boxes(box: dict, max_cells: int) -> list[dict]:
    """把一个 box 拆成若干子盒（每个 ≤ max_cells 格，按 16 格 section 对齐切片）。

    返回 list[dict]，每项结构与 scan_nearby_blocks 的 box 参数一致
    （min_x/max_x/min_y/max_y/min_z/max_z）。
    """
    minx, maxx = int(box["min_x"]), int(box["max_x"])
    miny, maxy = int(box["min_y"]), int(box["max_y"])
    minz, maxz = int(box["min_z"]), int(box["max_z"])
    cap = max(1, int(max_cells))
    out: list[dict] = []
    sx = minx
    while sx <= maxx:
        ex = min(sx + 15, maxx)
        sz = minz
        while sz <= maxz:
            ez = min(sz + 15, maxz)
            dy = maxy - miny + 1
            col_cells = (ex - sx + 1) * dy * (ez - sz + 1)
            if col_cells <= cap:
                out.append({"min_x": sx, "max_x": ex, "min_y": miny, "max_y": maxy,
                            "min_z": sz, "max_z": ez})
            else:
                sy = miny
                while sy <= maxy:
                    ey = min(sy + 15, maxy)
                    out.append({"min_x": sx, "max_x": ex, "min_y": sy, "max_y": ey,
                                "min_z": sz, "max_z": ez})
                    sy = ey + 1
            sz = ez + 1
        sx = ex + 1
    return out


def _decide_discovery_outcome(positions, truncated: bool,
                              scanned_cells=None, total_cells=None,
                              failed_subboxes: int = 0) -> tuple[bool, str | None]:
    """根据容器发现结果判定 (ok, error_msg)。

    - failed_subboxes>0：有子盒扫描失败（掉线/Node 异常）→ 判失败（可能漏扫，T9-R1）。
    - truncated=True：**禁止静默当全成功** → 判失败（可能漏扫）。
    - 无容器：判失败。
    """
    if failed_subboxes and failed_subboxes > 0:
        return False, f"容器发现存在 {failed_subboxes} 个扫描子盒失败（掉线/异常），可能漏扫；请重试"
    if truncated:
        extra = (f"（已扫描 {scanned_cells}/{total_cells} 格）"
                 if scanned_cells is not None else "")
        return False, f"容器发现被单元格上限截断{extra}，可能漏扫；请缩小 zone 或分区扫描"
    if not positions:
        return False, "未发现容器（zone 为空且 scan_nearby_blocks 无结果）"
    return True, None


async def _wait_ready(probe, timeout_s: float, interval_s: float = 2.0) -> bool:
    """轮询 ``probe()``（async callable→bool）直到就绪或超时（T9-M2 登录就绪门控用）。"""
    deadline = time.time() + max(0.0, float(timeout_s))
    while True:
        try:
            if await probe():
                return True
        except Exception:
            pass
        if time.time() >= deadline:
            return False
        await asyncio.sleep(interval_s)


async def _scan_zones_for_containers(zone_boxes: list[dict], client, matching: str,
                                     max_positions: int, sub_cap: int, accept=None):
    """按 zone 分别、再按子盒分片扫描并合并去重（T9-M1）。

    返回 ``(positions, truncated, scanned_cells, total_cells, failed_subboxes)``。
    对每个子盒单独调用 scan_nearby_blocks（批间 await 让出事件循环，T9-L4），
    子盒 ≤ sub_cap 故**不会触发单次截断**；任一子盒意外 truncated 则整体 truncated=True。

    2026-12-10(T9-R1)：子盒 `scan_nearby_blocks` 返回 ``success:false``（中途掉线/Node 异常）、
    抛异常或返回非 dict → 计入 ``failed_subboxes``（**不得静默当空结果**），由上层判失败。
    """
    seen: set[tuple[int, int, int]] = set()
    truncated = False
    scanned_total = 0
    total_total = 0
    failed_subboxes = 0
    for zb in zone_boxes:
        for sub in _iter_sub_boxes(zb, sub_cap):
            res = None
            try:
                res = await client.scan_nearby_blocks(
                    radius=48, max_count=max_positions, matching=matching, box=sub, max_cells=sub_cap)
            except TypeError:
                # 兼容旧客户端签名（无 max_cells）
                try:
                    res = await client.scan_nearby_blocks(
                        radius=48, max_count=max_positions, matching=matching, box=sub)
                except Exception as e:
                    logger.warning("zone sub-box scan failed: {}", e)
                    failed_subboxes += 1
                    continue
            except Exception as e:
                logger.warning("zone sub-box scan failed: {}", e)
                failed_subboxes += 1
                continue
            if not isinstance(res, dict):
                logger.warning("zone sub-box scan returned non-dict: {}", type(res))
                failed_subboxes += 1
                continue
            if res.get("success") is False:
                # T9-R1：子盒扫描失败（掉线/Node 异常）→ 计入失败，不得静默
                logger.warning("zone sub-box scan success=false: {}", res.get("error"))
                failed_subboxes += 1
                continue
            if res.get("truncated"):
                truncated = True
            try:
                scanned_total += int(res.get("scanned_cells") or 0)
            except (TypeError, ValueError):
                pass
            try:
                total_total += int(res.get("total_cells") or 0)
            except (TypeError, ValueError):
                pass
            for b in res.get("blocks") or []:
                if not isinstance(b, dict):
                    continue
                x, y, z = b.get("x"), b.get("y"), b.get("z")
                if x is None or y is None or z is None:
                    continue
                if accept is not None and not accept(x, y, z):
                    continue
                seen.add((x, y, z))
    return list(seen), truncated, scanned_total, total_total, failed_subboxes


class ScanQueueManager:
    """Manages a persistent scan queue (DB-backed) with a scheduler loop."""

    def __init__(self, max_concurrent_scans: int = 2, poll_interval: float = 2.0):
        self._max_concurrent = max_concurrent_scans
        self._poll_interval = poll_interval
        self._scanners: dict[str, object] = {}   # queue_id -> WarehouseScanner
        self._started_at: dict[str, float] = {}  # queue_id -> wall time
        self._paused_total: dict[str, float] = {}  # queue_id -> 累计暂停秒数
        self._paused_since: dict[str, float] = {}  # queue_id -> 当前暂停起始时间戳
        self._speed_samples: dict[str, deque[tuple[float, int]]] = {}  # queue_id -> 滑动窗口 (ts, scanned)
        self._live_progress: dict[str, dict] = {}  # warehouse_id -> 实时内存进度（供 HTTP 秒级轮询）
        self._scheduler_task: asyncio.Task | None = None
        self._running = False
        # 串行化 _schedule_once（enqueue/control/定时循环都会触发，防并发重复领取）
        self._schedule_lock = asyncio.Lock()

    def get_live_progress(self, warehouse_id: str) -> dict | None:
        """返回指定仓库的实时内存进度快照（浅拷贝，零 DB 开销）。"""
        snap = self._live_progress.get(str(warehouse_id))
        return dict(snap) if snap is not None else None

    def get_all_live_progress(self) -> dict[str, dict]:
        """返回全部仓库的实时内存进度快照副本（零 DB 开销）。"""
        return {k: dict(v) for k, v in self._live_progress.items()}

    def _compute_speed_and_eta(
        self,
        qid: str,
        scanned: int,
        total: int,
        now: float,
    ) -> tuple[float, float | None, float]:
        """计算有效耗时、实时扫描速度（容器/秒）与预计剩余秒数（自动扣除暂停时长）。"""
        started = self._started_at.get(qid, now)
        paused = self._paused_total.get(qid, 0.0)
        if qid in self._paused_since:
            paused += max(0.0, now - self._paused_since[qid])
        elapsed = max(0.05, now - started - paused)

        # 维护约 5 秒滑动窗口以反映实时瞬时速度；避免单帧抖动，窗口过短时回退平均速度
        samples = self._speed_samples.get(qid)
        if samples is None:
            samples = deque(maxlen=64)
            self._speed_samples[qid] = samples
        if not samples or (now - samples[-1][0]) >= 0.2 or scanned >= total:
            samples.append((now, scanned))
        cutoff = now - 5.0
        while len(samples) > 2 and samples[0][0] < cutoff:
            samples.popleft()

        speed = 0.0
        if len(samples) >= 2:
            dt = samples[-1][0] - samples[0][0]
            ds = samples[-1][1] - samples[0][1]
            if dt >= 0.8 and ds >= 0:
                speed = ds / dt
        if speed <= 0.0 and scanned > 0:
            speed = scanned / elapsed

        speed = round(speed, 2) if speed > 0 else 0.0
        eta = round((total - scanned) / speed, 1) if (speed > 0 and total > scanned) else None
        return speed, eta, round(elapsed, 2)

    # ── 生命周期 ──
    async def start(self) -> None:
        self._running = True
        # 清理孤儿任务：上次运行中断（后端重启/崩溃）留下的 running/paused 队列项。
        # 进程已不存在，若不清理：残留 running 占用并发名额、scan_status 残留扫描态
        # → 前端按钮卡在"取消"但后端无活动任务（"未找到活动的扫描任务"）。
        try:
            Session = get_session_factory()
            db = Session()
            try:
                from vmtools_next.data.models.warehouse import ScanQueueModel, ScanStatusModel
                from datetime import datetime, timezone
                orphans = db.query(ScanQueueModel).filter(
                    ScanQueueModel.status.in_(["running", "paused"]),
                ).all()
                if orphans:
                    now = datetime.now(timezone.utc)
                    for o in orphans:
                        o.status = "failed"
                        o.error = "后端重启，扫描任务中断"
                        o.finished_at = now
                    db.commit()
                    for o in orphans:
                        st = db.query(ScanStatusModel).filter(
                            ScanStatusModel.warehouse_fk == o.warehouse_id).first()
                        if st:
                            st.status = "failed"
                            st.finished_at = now
                    db.commit()
                    logger.info("Cleaned {} orphan scan tasks after restart", len(orphans))
            finally:
                db.close()
        except Exception as e:
            logger.warning("Orphan scan cleanup failed: {}", e)
        self._scheduler_task = asyncio.create_task(self._scheduler_loop())
        logger.info("ScanQueueManager started (max_concurrent={})", self._max_concurrent)

    async def stop(self) -> None:
        self._running = False
        if self._scheduler_task:
            self._scheduler_task.cancel()
            try:
                await self._scheduler_task
            except asyncio.CancelledError:
                pass
            self._scheduler_task = None
        logger.info("ScanQueueManager stopped")

    # ── 对外接口 ──
    async def enqueue(self, warehouse_id: str, bot_id: str, priority: int = 0) -> dict:
        """入队一个仓库扫描。校验重复/资源占用后创建 pending 记录。"""
        from vmtools_next.data.models.warehouse import ScanQueueModel, WarehouseModel

        Session = get_session_factory()
        db = Session()
        queue_id = None
        try:
            wh = db.query(WarehouseModel).filter(
                WarehouseModel.warehouse_id == warehouse_id).first()
            if not wh:
                return {"ok": False, "error": "Warehouse not found"}

            active = db.query(ScanQueueModel).filter(
                ScanQueueModel.status.in_(["pending", "running", "paused"])
            ).all()
            for q in active:
                if q.warehouse_id == warehouse_id:
                    return {"ok": False, "error": "该仓库已有扫描任务在排队/进行中"}
                if q.bot_id == bot_id and q.status in ("running", "paused"):
                    return {"ok": False, "error": f"Bot {bot_id} 已有进行中的扫描任务"}
            # 统一 Bot 占用（2026-12-29）：地图画 / 物流 / 调度队列 running 占用都算。
            # 只查本表（running/paused）会漏掉别路占用 → 扫描会反向抢走正在建造或运货的 Bot。
            if _scheduler_bot_busy(bot_id, db):
                return {"ok": False, "error": f"Bot {bot_id} 正被其它任务占用（地图画/物流/调度队列），仓库扫描不能派活给它"}
            # 手动标记「工作中」的 bot 不派活（2026-08-13 任务管理）
            from vmtools_next.core.bot_work import get_manual_work
            mw = get_manual_work(db, bot_id)
            if mw is not None:
                return {"ok": False, "error": f"Bot {bot_id} 已被手动标记为工作中（{mw.get('name')}），仓库扫描不会派活给它，请先在「任务管理」解除标记"}

            q = ScanQueueModel(
                queue_id=str(uuid.uuid4()),
                warehouse_id=warehouse_id,
                bot_id=bot_id,
                priority=priority,
                status="pending",
            )
            db.add(q)
            db.commit()
            db.refresh(q)
            queue_id = q.queue_id
            # scan_status 标记 queued
            try:
                from vmtools_next.core.warehouse_scan_service import mark_scan_queued
                mark_scan_queued(db, warehouse_id)
            except Exception:
                pass
        finally:
            db.close()

        await self._broadcast_queue()
        await self._schedule_once()
        return {"ok": True, "queue_id": queue_id}

    async def control(self, queue_id: str, action: str) -> dict:
        """对队列项执行 pause / resume / cancel。"""
        from vmtools_next.data.models.warehouse import ScanQueueModel, ScanStatusModel

        Session = get_session_factory()
        db = Session()
        try:
            q = db.query(ScanQueueModel).filter(
                ScanQueueModel.queue_id == queue_id).first()
            if not q:
                return {"ok": False, "error": "Scan queue item not found"}
            scanner = self._scanners.get(queue_id)

            def _sync_scan_status(value: str) -> None:
                """v0.5.0 QA P1-1：pause/resume 不只改 queue，还要把 scan_status 同步成同一态。

                此前 pause 只改 ScanQueueModel.status，ScanStatusModel.status 仍是 scanning
                → App 的「继续」按钮永远出不来（网页靠 socket 的 scan_queue_update 覆盖才显示）。
                """
                try:
                    st = db.query(ScanStatusModel).filter(
                        ScanStatusModel.warehouse_fk == q.warehouse_id).first()
                    if st is not None:
                        st.status = value
                        db.commit()
                except Exception:
                    try:
                        db.rollback()
                    except Exception:
                        pass

            if action == "pause":
                if q.status == "running" and scanner is not None:
                    await scanner.pause()
                    q.status = "paused"
                    db.commit()
                    _sync_scan_status("paused")
                    now_p = time.time()
                    self._paused_since.setdefault(queue_id, now_p)
                    live = self._live_progress.get(q.warehouse_id)
                    if live is not None:
                        live["status"] = "paused"
                        live["speed"] = 0.0
                        live["eta_seconds"] = None
                        live["updated_at"] = now_p
                elif q.status == "pending":
                    q.status = "paused"
                    db.commit()
                    _sync_scan_status("paused")
                else:
                    return {"ok": False, "error": "任务不在可暂停状态"}
            elif action == "resume":
                if q.status == "paused":
                    if scanner is not None:
                        await scanner.resume()
                        q.status = "running"
                        _sync_scan_status("scanning")
                        now_r = time.time()
                        ps = self._paused_since.pop(queue_id, None)
                        if ps is not None:
                            self._paused_total[queue_id] = self._paused_total.get(queue_id, 0.0) + max(0.0, now_r - ps)
                        # 清空旧速度样本，避免暂停前样本造成恢复瞬间速度跳变
                        self._speed_samples.pop(queue_id, None)
                        live = self._live_progress.get(q.warehouse_id)
                        if live is not None:
                            live["status"] = "scanning"
                            live["updated_at"] = now_r
                    else:
                        q.status = "pending"
                        _sync_scan_status("queued")
                    db.commit()
                    await self._schedule_once()
                else:
                    return {"ok": False, "error": "任务不在暂停状态"}
            elif action == "cancel":
                if scanner is not None:
                    await scanner.cancel()
                q.status = "cancelled"
                q.finished_at = datetime.now(timezone.utc)
                db.commit()
                self._scanners.pop(queue_id, None)
                self._started_at.pop(queue_id, None)
                self._paused_since.pop(queue_id, None)
                self._paused_total.pop(queue_id, None)
                self._speed_samples.pop(queue_id, None)
                live = self._live_progress.get(q.warehouse_id)
                if live is not None and live.get("queue_id") == queue_id:
                    live["status"] = "cancelled"
                    live["speed"] = 0.0
                    live["eta_seconds"] = None
                    live["updated_at"] = time.time()
                try:
                    st = db.query(ScanStatusModel).filter(
                        ScanStatusModel.warehouse_fk == q.warehouse_id).first()
                    if st:
                        st.status = "cancelled"
                        st.finished_at = datetime.now(timezone.utc)
                        db.commit()
                except Exception:
                    pass
            else:
                return {"ok": False, "error": f"Unknown action: {action}"}
        finally:
            db.close()

        await self._broadcast_queue()
        await self._schedule_once()
        return {"ok": True}

    async def list_queue(self) -> list[dict]:
        """返回队列列表（含近期历史）。"""
        from vmtools_next.data.models.warehouse import ScanQueueModel

        Session = get_session_factory()
        db = Session()
        try:
            rows = db.query(ScanQueueModel).order_by(
                ScanQueueModel.created_at.desc(),
            ).limit(50).all()
            return [self._serialize(q) for q in rows]
        finally:
            db.close()

    @staticmethod
    def _serialize(q) -> dict:
        return {
            "queue_id": q.queue_id,
            "warehouse_id": q.warehouse_id,
            "bot_id": q.bot_id,
            "priority": q.priority,
            "status": q.status,
            "error": q.error,
            "total_containers": q.total_containers or 0,
            "scanned_containers": q.scanned_containers or 0,
            "items_scanned": q.items_scanned or 0,
            "failed_containers": q.failed_containers or 0,
            "progress": q.progress or 0.0,
            "created_at": q.created_at.isoformat() if q.created_at else None,
            "started_at": q.started_at.isoformat() if q.started_at else None,
            "finished_at": q.finished_at.isoformat() if q.finished_at else None,
        }

    @staticmethod
    def _mark_queue_failed(db, q, error: str) -> None:
        """标记队列项失败 + 同步 scan_status=failed。

        修复：失败分支原先只更新 scan_queue，scan_status 残留 queued/scanning
        → 前端按钮卡"取消"但后端无活动任务。
        """
        from datetime import datetime, timezone
        q.status = "failed"
        q.error = error
        q.finished_at = datetime.now(timezone.utc)
        db.commit()
        try:
            from vmtools_next.core.warehouse_scan_service import mark_scan_failed
            mark_scan_failed(db, q.warehouse_id, error)
        except Exception:
            pass

    # ── 调度 ──
    async def _scheduler_loop(self) -> None:
        while self._running:
            try:
                await self._schedule_once()
            except Exception as e:
                logger.warning("Scan scheduler error: {}", e)
            await asyncio.sleep(self._poll_interval)

    async def _schedule_once(self) -> None:
        """启动 pending 队列项，直到达到并发上限（调度锁串行化）。"""
        async with self._schedule_lock:
            await self._schedule_once_unlocked()

    async def _schedule_once_unlocked(self) -> None:
        """启动 pending 队列项，直到达到并发上限。

        ⚠️ 2026-11-01 事故（§六.106）：DB 读写放进 worker 线程。
        """
        from datetime import datetime, timezone

        def _claim() -> list[str]:
            """同步 DB 段：取 pending 并置 running（在 worker 线程里跑）。"""
            from vmtools_next.data.models.warehouse import ScanQueueModel

            Session = get_session_factory()
            db = Session()
            items: list[str] = []
            try:
                running = db.query(ScanQueueModel).filter(
                    ScanQueueModel.status == "running").count()
                if running >= self._max_concurrent:
                    return items
                slot = self._max_concurrent - running
                # 统一调度队列（2026-12-29）：dispatch_queue_enabled 时先按
                # dispatch_task_queue 的 priority DESC, seq ASC, created_at ASC 消费 scan。
                try:
                    from vmtools_next.core.task_scheduler import get_task_scheduler
                    _sched = get_task_scheduler()
                except Exception:
                    _sched = None
                if _sched is not None and getattr(_sched, "_dispatch_queue_enabled", False):
                    try:
                        items.extend(_sched._pop_dispatch_queue_scan_sync(db, slot))
                    except Exception:
                        pass
                    slot = self._max_concurrent - running - len(items)
                    if slot <= 0:
                        return items
                pending = db.query(ScanQueueModel).filter(
                    ScanQueueModel.status == "pending").order_by(
                    ScanQueueModel.priority.desc(),
                    ScanQueueModel.created_at.asc(),
                ).limit(slot).all()
                # 立即置为 running，防止调度器下一轮重复选中同一任务（_start_scan
                # 内部容器发现等耗时阶段会保持 pending，产生竞态导致重复启动）
                # 注意：commit 会 expire 所有 ORM 对象，session 关闭后不能再用这些对象，
                # 因此只把 queue_id 传给 _start_scan，由它在新 session 内重新查询。
                for q in pending:
                    # 派发时也要看统一占用：正在地图画/物流/调度队列里的 Bot 不派扫描
                    if _scheduler_bot_busy(q.bot_id, db):
                        continue
                    q.status = "running"
                    q.started_at = datetime.now(timezone.utc)
                    db.commit()
                    items.append(q.queue_id)
            finally:
                db.close()
            return items

        items = await asyncio.to_thread(_claim)

        for queue_id in items:
            await self._start_scan(queue_id)

    # ── 容器发现 ──
    @staticmethod
    def _supports_open_read(client) -> bool:
        """客户端是否支持 open-container 读取（T9-M2：不支持则保留 Servux 长等待）。"""
        return all(hasattr(client, m) for m in (
            "open_container_at", "get_container_snapshot", "close_container"))

    async def _reconnect_ws(self, pool, bot_id: str, client):
        """重建 mineflayer WS 连接一次（应对 pool 中僵死连接）。失败返回原 client。"""
        try:
            port = None
            try:
                from urllib.parse import urlparse
                port = urlparse(getattr(client, "_ws_url", "") or "").port
            except Exception:
                port = None
            if not port:
                from vmtools_next.main import get_mineflayer_process_manager
                pm = get_mineflayer_process_manager()
                if pm:
                    for iid in list(getattr(pm, "_processes", {}).keys()):
                        if iid == bot_id or iid.startswith(bot_id) or bot_id in iid:
                            port = pm.get_ws_port(iid)
                            break
            if pool and port:
                await pool.disconnect_bot(bot_id)
                await pool.connect_bot(bot_id, port=port)
                return pool.get_client(bot_id)
        except Exception as e:
            logger.warning("reconnect ws failed for {}: {}", bot_id, e)
        return client

    async def _discover_containers(self, db, qid: str, wh_id: str, client, engine_type: str
                                   ) -> tuple[list[tuple[int, int, int]], bool, int, int, int]:
        """发现仓库容器坐标。

        返回 ``(positions, truncated, scanned_cells, total_cells, failed_subboxes)``。
        2026-12-10(T9-M1)：显式 zone **按 zone 分别 + 子盒分片**扫描并合并去重，避免「所有 zone
        合并包围盒」在稀疏/超大场景被单次单元格上限截断而漏容器；truncated/failed_subboxes 向上
        传递（由调用方判失败，禁止静默当全成功）。无 zone 时走半径兜底（保留 max_cells 保护）。
        """
        from vmtools_next.data.models.warehouse import StorageZoneModel

        positions: list[tuple[int, int, int]] = []
        max_positions = 500000
        truncated = False
        scanned_cells = 0
        total_cells = 0
        failed_subboxes = 0

        zones = db.query(StorageZoneModel).filter(
            StorageZoneModel.warehouse_fk == wh_id).all()

        def in_zones(x: int, y: int, z: int) -> bool:
            if not zones:
                return True
            for zz in zones:
                if (zz.range_min_x <= x <= zz.range_max_x and
                        zz.range_min_y <= y <= zz.range_max_y and
                        zz.range_min_z <= z <= zz.range_max_z):
                    return True
            return False

        from vmtools_next.core.bot_engine import is_full_feature_engine
        if is_full_feature_engine(engine_type):
            # 1) 主路径：显式 zone → 按 zone 分别 + 子盒分片扫描（不截断），合并去重。
            try:
                if zones:
                    zone_boxes = [{
                        "min_x": zz.range_min_x, "max_x": zz.range_max_x,
                        "min_y": zz.range_min_y, "max_y": zz.range_max_y,
                        "min_z": zz.range_min_z, "max_z": zz.range_max_z,
                    } for zz in zones]
                    pos, truncated, scanned_cells, total_cells, failed_subboxes = await _scan_zones_for_containers(
                        zone_boxes, client, _CONTAINER_MATCHING, max_positions,
                        _ZONE_SUB_BOX_CELLS, accept=in_zones)
                    positions = list(pos)
                    if positions:
                        logger.info(
                            "Scan queue {} discovered {} containers (per-zone, zone_count={}, sub_box<= {} cells)",
                            qid[:8], len(positions), len(zones), _ZONE_SUB_BOX_CELLS)
                    # zone 路径结果（含失败/截断）直接返回，由调用方判定；不静默回退
                    return positions, truncated, scanned_cells, total_cells, failed_subboxes
                else:
                    scan_res = await client.scan_nearby_blocks(
                        radius=48, max_count=max_positions, matching=_CONTAINER_MATCHING, box=None)
                    if isinstance(scan_res, dict):
                        if scan_res.get("success") is False:
                            failed_subboxes = 1  # T9-R1：半径扫描失败不静默
                        truncated = bool(scan_res.get("truncated"))
                        try:
                            scanned_cells = int(scan_res.get("scanned_cells") or 0)
                            total_cells = int(scan_res.get("total_cells") or 0)
                        except (TypeError, ValueError):
                            pass
                        positions = [(b["x"], b["y"], b["z"])
                                     for b in (scan_res.get("blocks") or [])
                                     if in_zones(b["x"], b["y"], b["z"])]
                    else:
                        failed_subboxes = 1
                    if positions:
                        logger.info("Scan queue {} discovered {} containers (radius fallback)",
                                    qid[:8], len(positions))
                    return positions, truncated, scanned_cells, total_cells, failed_subboxes
            except Exception as e:
                logger.warning("zone/box scan failed: {}", e)

            # 2) 兜底：scan_loaded_containers（遍历已加载区块）
            try:
                scan_res = await client.scan_loaded_containers(max_count=max_positions)
                blocks = (scan_res or {}).get("blocks") or []
                positions = [(b["x"], b["y"], b["z"]) for b in blocks if in_zones(b["x"], b["y"], b["z"])]
                if positions:
                    logger.info("Scan queue {} discovered {} containers in loaded chunks (zone-filtered)",
                                qid[:8], len(positions))
                    return positions, False, scanned_cells, total_cells, 0
            except Exception as e:
                logger.warning("scan_loaded_containers failed: {}", e)

        # 不再做 zone 全坐标枚举兜底：超大 zone 会生成大量非容器假坐标导致空转。
        return positions, truncated, scanned_cells, total_cells, failed_subboxes

    # ── 启动单个扫描 ──
    async def _start_scan(self, queue_id: str) -> None:
        """为队列项启动实际扫描。失败则标记 failed 并继续调度。

        ``queue_id`` 来自调度器；本方法在新 session 内重新查询队列项，
        并把 qid/bot_id/warehouse_id 复制到本地，避免 commit 后 ORM 对象
        expire 导致的 DetachedInstanceError（异步进度回调也用本地值）。
        """
        from vmtools_next.core.warehouse_scan_service import mark_scan_started
        from vmtools_next.data.models.warehouse import ScanQueueModel, WarehouseModel
        from vmtools_next.main import get_pool_for_engine
        from vmtools_next.core.bot_engine import resolve_bot_engine

        Session = get_session_factory()
        db = Session()
        qid = queue_id
        bot_id = ""
        wh_id = ""
        try:
            q = db.query(ScanQueueModel).filter(
                ScanQueueModel.queue_id == queue_id).first()
            if not q:
                return
            bot_id = q.bot_id or ""
            wh_id = q.warehouse_id or ""
            # q 保持绑定 session 用于 DB 写入；bot_id/wh_id/qid 用于跨 session 回调

            engine_type = resolve_bot_engine(bot_id, db)
            pool = get_pool_for_engine(engine_type)
            client = pool.get_client(bot_id) if pool else None
            if not client:
                self._mark_queue_failed(db, q, f"Bot {bot_id} not connected")
                await self._broadcast_queue()
                return

            # minihud 适配器 + Servux 就绪检查
            from vmtools_next.core.bot_engine import is_full_feature_engine
            force_open_read = False
            if is_full_feature_engine(engine_type):
                # rust_afk 若处于 afk/ultra_afk 模式，先发 enable_world 开启区块缓存
                if engine_type == "rust_afk" and hasattr(client, "_send_request"):
                    try:
                        await client._send_request("enable_world", {"enabled": True}, timeout=5.0)
                    except Exception as _ew_exc:
                        logger.warning("rust_afk {} enable_world 失败: {}", bot_id, _ew_exc)
                from vmtools_next.adapters.mineflayer.mf_minihud import MfMiniHudAdapter
                minihud = MfMiniHudAdapter(client)
                open_capable = self._supports_open_read(client)
                # 2026-12-10(T9-M2)：降级前先做 **bot 登录就绪门控**，避免「刚拉起 bot、游戏未
                #   login」时过早降级（open 也需已登录→批量失败）导致空扫。就绪判据：
                #   inventory_snapshot 成功。僵死连接允许重建一次 WS。
                async def _probe_ready():
                    c = pool.get_client(bot_id) if pool else None
                    if c is None:
                        return False
                    try:
                        inv = await c.get_inventory_snapshot(0)
                        return isinstance(inv, dict) and not inv.get("error")
                    except Exception:
                        return False

                ready = await _wait_ready(_probe_ready, _SCAN_LOGIN_READY_TIMEOUT, interval_s=3.0)
                if not ready and _SCAN_MF_RECONNECT:
                    client = await self._reconnect_ws(pool, bot_id, client)
                    if client is not None:
                        minihud = MfMiniHudAdapter(client)
                        open_capable = self._supports_open_read(client)
                        ready = await _wait_ready(_probe_ready, 30.0, interval_s=3.0)
                if not ready:
                    logger.warning("仓库扫描 {}：bot 登录就绪等待超时，扫描中止（避免空扫）", wh_id[:8])
                    self._mark_queue_failed(
                        db, q, "Bot 登录未就绪，扫描中止（请确认 bot 已上线后重试）")
                    await self._broadcast_queue()
                    return

                if open_capable:
                    # 支持 open 兜底 → Servux 短暂尝试后降级（Pumpkin 无 Servux 场景）
                    servux_ok = False
                    for attempt in range(2):
                        try:
                            if await minihud.ensure_servux(timeout_ms=3500):
                                servux_ok = True
                                break
                        except Exception as _e:
                            logger.warning("ensure_servux error: {}", _e)
                        client2 = pool.get_client(bot_id) if pool else None
                        if client2 is not None and client2 is not client:
                            client = client2
                            minihud = MfMiniHudAdapter(client)
                        if attempt < 1:
                            await asyncio.sleep(2)
                    if servux_ok:
                        logger.info("仓库扫描 {}：Servux 就绪，使用 Servux 读取", wh_id[:8])
                    else:
                        force_open_read = True
                        logger.warning(
                            "仓库扫描 {}：Servux 不可用，降级为 open-container 逐容器读取（不判失败）",
                            wh_id[:8])
                else:
                    # 不支持 open 兜底的客户端 → 保留 **长等待(~180s) + 死连接重建**，仍失败则判失败
                    servux_ok = False
                    _deadline = time.time() + _SERVUX_LONG_WAIT
                    _next_reconnect = time.time() + 30.0
                    _reconnected = False
                    while time.time() < _deadline:
                        try:
                            if await minihud.ensure_servux(timeout_ms=4000):
                                servux_ok = True
                                break
                        except Exception as _e:
                            logger.warning("ensure_servux error: {}", _e)
                        if (not _reconnected) and time.time() >= _next_reconnect:
                            client = await self._reconnect_ws(pool, bot_id, client)
                            if client is not None:
                                minihud = MfMiniHudAdapter(client)
                            _reconnected = True
                        await asyncio.sleep(3)
                    if not servux_ok:
                        self._mark_queue_failed(
                            db, q, "Servux 未就绪（客户端无 open 兜底，长等待超时）")
                        await self._broadcast_queue()
                        return
            else:
                from vmtools_next.adapters.mcc.mcc_minihud import MccMiniHudAdapter
                minihud = MccMiniHudAdapter(client)

            # 传送（仓库 teleport_cmd）——必须在容器发现之前执行：
            # 容器发现按 zone box 直扫需要目标区块已加载；若先发现后传送，
            # 远处仓库区块未加载会返回空，导致误判"未发现容器"。
            wh = db.query(WarehouseModel).filter(
                WarehouseModel.warehouse_id == wh_id).first()
            teleport_cmd = (wh.logistics_teleport_cmd or "").strip() if wh else ""
            if teleport_cmd and is_full_feature_engine(engine_type):
                try:
                    await client.run_command(teleport_cmd)
                    await asyncio.sleep(5)  # 等传送完成 + 目标区块加载
                except Exception as e:
                    logger.warning("Teleport to warehouse {} failed: {}", wh_id, e)
                # 传送后复检 Bot 是否仍在线且已进入 Play 状态（防止传送触发踢出后仍空扫报 timeout）
                async def _probe_after_tp() -> bool:
                    c = pool.get_client(bot_id) if pool else None
                    if c is None or not getattr(c, "is_connected", True):
                        return False
                    try:
                        inv = await c.get_inventory_snapshot(0)
                        return isinstance(inv, dict) and not inv.get("error")
                    except Exception:
                        return False

                tp_ready = await _probe_after_tp()
                if not tp_ready:
                    logger.warning("仓库扫描 {}：传送后 Bot {} 未就绪或已断线，等待恢复…", wh_id[:8], bot_id)
                    tp_ready = await _wait_ready(_probe_after_tp, 20.0, interval_s=2.0)
                    if not tp_ready:
                        self._mark_queue_failed(
                            db, q, f"传送后 Bot {bot_id} 掉线或未就绪，扫描中止（请查看终端踢出原因）")
                        await self._broadcast_queue()
                        return
                    client = pool.get_client(bot_id) if pool else client
                    if engine_type == "rust_afk" and client and hasattr(client, "_send_request"):
                        try:
                            await client._send_request("enable_world", {"enabled": True}, timeout=5.0)
                        except Exception as _ew_exc:
                            logger.warning("rust_afk {} 传送重连后 enable_world 失败: {}", bot_id, _ew_exc)
                    if is_full_feature_engine(engine_type):
                        from vmtools_next.adapters.mineflayer.mf_minihud import MfMiniHudAdapter
                        minihud = MfMiniHudAdapter(client)

            # 容器坐标（记录发现耗时）
            t_disc_start = time.monotonic()
            container_positions, disc_truncated, _sc, _tc, _failed = await self._discover_containers(
                db, qid, wh_id, client, engine_type)
            disc_elapsed = time.monotonic() - t_disc_start
            logger.info(
                "仓库扫描 {}：容器发现完成 count={} elapsed={:.2f}s truncated={} failed_subboxes={}",
                wh_id[:8], len(container_positions), disc_elapsed, disc_truncated, _failed,
            )
            ok, disc_err = _decide_discovery_outcome(
                container_positions, disc_truncated, _sc, _tc, _failed)
            if not ok:
                # 2026-12-10(T9-M1)：truncated/无容器 均判失败，禁止静默当全成功
                self._mark_queue_failed(db, q, disc_err or "容器发现失败")
                try:
                    from vmtools_next.core.warehouse_scan_service import mark_scan_failed
                    mark_scan_failed(db, wh_id, disc_err or "容器发现失败")
                except Exception as _e:
                    logger.warning("mark_scan_failed 失败: {}", _e)
                await self._broadcast_queue()
                return

            from vmtools_next.core.warehouse_scanner import WarehouseScanner
            scanner = WarehouseScanner(client, minihud, force_open_read=force_open_read)

            # 标记 running
            q.status = "running"
            q.started_at = datetime.now(timezone.utc)
            q.total_containers = len(container_positions)
            q.scanned_containers = 0
            q.items_scanned = 0
            db.commit()
            mark_scan_started(db, wh_id, len(container_positions))
            now_start = time.time()
            self._scanners[qid] = scanner
            self._started_at[qid] = now_start
            self._paused_total[qid] = 0.0
            self._paused_since.pop(qid, None)
            self._speed_samples[qid] = deque([(now_start, 0)], maxlen=64)
            self._live_progress[wh_id] = {
                "warehouse_id": wh_id,
                "queue_id": qid,
                "status": "scanning",
                "scanned": 0,
                "total": len(container_positions),
                "items_scanned": 0,
                "failed_containers": 0,
                "current_pos": None,
                "progress": 0.0,
                "speed": 0.0,
                "eta_seconds": None,
                "elapsed_seconds": 0.0,
                "concurrency": int(getattr(scanner, "_max_concurrent", 1) or 1),
                "updated_at": now_start,
            }
        except Exception as e:
            # 2026-12-10(T9-R2)：发现/启动阶段未预期异常 → 队列项置 failed 收尾，避免 running 残留。
            logger.error("scan start failed for {}: {}", qid[:8], e)
            try:
                _q = locals().get("q")
                if _q is None and qid:
                    from vmtools_next.data.models.warehouse import ScanQueueModel as _SQM
                    _q = db.query(_SQM).filter(_SQM.queue_id == qid).first()
                if _q is not None:
                    self._mark_queue_failed(db, _q, f"扫描启动异常: {e}")
            except Exception as _ce:
                logger.warning("cleanup after start_scan error failed: {}", _ce)
            try:
                await self._broadcast_queue()
            except Exception:
                pass
            return
        finally:
            db.close()

        # 进度回调：Socket.IO + scan_status 落库 + 队列项计数（只用本地 qid/wh_id/bot_id）
        # 性能优化（2026-12-25）：
        #   - Socket.IO scan_progress 节流到 ≥0.25s 或完成时（2 万容器原发 2 万次包 → 降至 ~100 次）
        #   - DB 进度写入节流到 ≥200 个容器或 ≥2.0s，并移入 asyncio.to_thread（不阻塞事件循环）
        _last_emit_ts = 0.0
        _last_db_scanned = -1
        _last_db_ts = 0.0
        _db_write_inflight = False

        def _persist_progress_sync(wh_id_s: str, qid_s: str, scanned_s: int,
                                   total_s: int, pos_s: tuple[int, int, int], items_s: int) -> None:
            S2 = get_session_factory()
            db2 = S2()
            try:
                from vmtools_next.data.models.warehouse import ScanQueueModel
                from vmtools_next.core.warehouse_scan_service import update_scan_progress
                update_scan_progress(db2, wh_id_s, scanned_s, total_s, pos_s, items_s)
                qq = db2.query(ScanQueueModel).filter(
                    ScanQueueModel.queue_id == qid_s).first()
                if qq:
                    qq.scanned_containers = scanned_s
                    qq.items_scanned = items_s
                    qq.total_containers = total_s
                    qq.progress = round(scanned_s / total_s * 100, 1) if total_s > 0 else 0
                    db2.commit()
            except Exception as _pe:
                logger.warning("update scan progress failed for {}: {}", qid_s[:8], _pe)
            finally:
                db2.close()

        async def on_progress(scanned, total, pos, items):
            nonlocal _last_emit_ts, _last_db_scanned, _last_db_ts, _db_write_inflight
            now = time.time()
            is_final = total > 0 and scanned >= total
            progress_pct = round(scanned / total * 100, 1) if total > 0 else 0.0
            speed, eta, elapsed = self._compute_speed_and_eta(qid, scanned, total, now)
            pos_dict = {"x": pos[0], "y": pos[1], "z": pos[2]} if pos else None
            pos_str = f"{pos[0]},{pos[1]},{pos[2]}" if pos else None
            # 每次回调都实时更新纯内存快照（零 DB 压力，供 App / Web 秒级读取）
            cur_status = "paused" if qid in self._paused_since else "scanning"
            self._live_progress[wh_id] = {
                "warehouse_id": wh_id,
                "queue_id": qid,
                "status": cur_status,
                "scanned": scanned,
                "total": total,
                "items_scanned": items,
                "failed_containers": max(0, getattr(scanner, "_failed_count", 0)),
                "current_pos": pos_str,
                "current_pos_obj": pos_dict,
                "progress": progress_pct,
                "speed": 0.0 if cur_status == "paused" else speed,
                "eta_seconds": None if cur_status == "paused" else eta,
                "elapsed_seconds": elapsed,
                "concurrency": int(getattr(scanner, "_max_concurrent", 1) or 1),
                "updated_at": now,
            }
            if _last_emit_ts == 0.0 or is_final or (now - _last_emit_ts) >= 0.25:
                _last_emit_ts = now
                await sio.emit("scan_progress", {
                    "warehouse_id": wh_id,
                    "queue_id": qid,
                    "scanned": scanned,
                    "total": total,
                    "items_scanned": items,
                    "current_pos": pos_dict,
                    "progress": progress_pct,
                    "speed": 0.0 if cur_status == "paused" else speed,
                    "eta_seconds": None if cur_status == "paused" else eta,
                    "elapsed_seconds": elapsed,
                })
            if _db_write_inflight and not is_final:
                return
            if not is_final and (scanned - _last_db_scanned < 200) and (now - _last_db_ts < 2.0):
                return
            _last_db_scanned = scanned
            _last_db_ts = now
            _db_write_inflight = True
            try:
                await asyncio.to_thread(_persist_progress_sync, wh_id, qid, scanned, total, pos, items)
            finally:
                _db_write_inflight = False

        scanner.set_progress_callback(on_progress)
        success = await scanner.start_scan(container_positions)
        if success:
            asyncio.create_task(self._watch_completion(qid, scanner))
            await self._broadcast_queue()
        else:
            self._scanners.pop(qid, None)
            self._started_at.pop(qid, None)
            self._paused_since.pop(qid, None)
            self._paused_total.pop(qid, None)
            self._speed_samples.pop(qid, None)
            live = self._live_progress.get(wh_id)
            if live is not None and live.get("queue_id") == qid:
                live["status"] = "failed"
                live["speed"] = 0.0
                live["eta_seconds"] = None
                live["updated_at"] = time.time()
            S3 = get_session_factory()
            db3 = S3()
            try:
                from vmtools_next.data.models.warehouse import ScanQueueModel
                qq = db3.query(ScanQueueModel).filter(
                    ScanQueueModel.queue_id == qid).first()
                if qq:
                    self._mark_queue_failed(db3, qq, "Failed to start scan")
            finally:
                db3.close()
            await self._broadcast_queue()

    # ── 完成处理 ──
    async def _watch_completion(self, queue_id: str, scanner) -> None:
        from vmtools_next.core.warehouse_scanner import ScanState
        from vmtools_next.core.warehouse_scan_service import persist_scan_results

        try:
            await scanner._scan_task
        except asyncio.CancelledError:
            return

        total = len(scanner._scan_queue) if scanner._scan_queue else 0
        results = scanner.results
        scanned = len(results)
        failed = max(0, total - scanned)
        items = getattr(scanner, "_scanned_items", 0)
        state = scanner.state
        stats = dict(getattr(scanner, "stats", {}) or {})

        def _persist_completion_sync() -> dict:
            """工作线程独立 Session 落库，避免 11~25s 同步写大表阻塞事件循环。"""
            Session = get_session_factory()
            db = Session()
            try:
                from vmtools_next.data.models.warehouse import ScanQueueModel
                q = db.query(ScanQueueModel).filter(
                    ScanQueueModel.queue_id == queue_id).first()
                if not q:
                    return {"missing": True}
                wh_id_local = q.warehouse_id
                if state == ScanState.COMPLETED:
                    summary = persist_scan_results(
                        db, wh_id_local, results,
                        total_containers=total, scanned_containers=scanned,
                        failed_containers=failed, status="finished")
                    q.status = "completed"
                    q.scanned_containers = scanned
                    q.failed_containers = failed
                    q.items_scanned = items
                    q.progress = 100.0
                    q.finished_at = datetime.now(timezone.utc)
                    db.commit()
                    return {"state": "completed", "warehouse_id": wh_id_local, "summary": summary}
                if state == ScanState.CANCELED:
                    if results:
                        persist_scan_results(db, wh_id_local, results,
                                             total_containers=total, scanned_containers=scanned,
                                             failed_containers=failed, status="cancelled")
                    q.status = "cancelled"
                    q.scanned_containers = scanned
                    q.failed_containers = failed
                    q.items_scanned = items
                    q.finished_at = datetime.now(timezone.utc)
                    db.commit()
                    return {"state": "cancelled", "warehouse_id": wh_id_local}
                if state == ScanState.FAILED:
                    q.status = "failed"
                    q.error = "扫描任务异常"
                    q.finished_at = datetime.now(timezone.utc)
                    db.commit()
                    return {"state": "failed", "warehouse_id": wh_id_local}
                return {"state": "other", "warehouse_id": wh_id_local}
            finally:
                db.close()

        try:
            outcome = await asyncio.to_thread(_persist_completion_sync)
            wh_out = outcome.get("warehouse_id")
            if outcome.get("state") == "completed":
                summary = outcome["summary"]
                final_rate = round(float(stats.get("rate_per_sec") or 0.0), 2)
                final_elapsed = round(float(stats.get("total_elapsed_s") or 0.0), 2)
                if wh_out:
                    self._live_progress[wh_out] = {
                        "warehouse_id": wh_out,
                        "queue_id": queue_id,
                        "status": "finished",
                        "scanned": scanned,
                        "total": total,
                        "items_scanned": items,
                        "failed_containers": failed,
                        "current_pos": None,
                        "progress": 100.0,
                        "speed": final_rate,
                        "eta_seconds": 0.0,
                        "elapsed_seconds": final_elapsed,
                        "concurrency": int(stats.get("concurrency") or getattr(scanner, "_max_concurrent", 1) or 1),
                        "updated_at": time.time(),
                    }
                speed_txt = ""
                if stats.get("total_elapsed_s"):
                    speed_txt = (
                        f"（耗时 {stats['total_elapsed_s']:.1f}s，"
                        f"{stats.get('rate_per_sec', 0):.1f} 箱/s，"
                        f"并发 {stats.get('concurrency', 1)}，"
                        f"落库 {summary.get('persist_elapsed_s', 0):.1f}s）"
                    )
                await sio.emit("scan_alert", {
                    "type": "success",
                    "queue_id": queue_id,
                    "warehouse_id": wh_out,
                    "message": f"扫描完成: {summary['containers']} 容器 / {summary['materials']} 种材料 / {summary['total_items']} 物品{speed_txt}",
                    "stats": stats,
                })
            elif outcome.get("state") == "cancelled":
                if wh_out:
                    self._live_progress[wh_out] = {
                        "warehouse_id": wh_out,
                        "queue_id": queue_id,
                        "status": "cancelled",
                        "scanned": scanned,
                        "total": total,
                        "items_scanned": items,
                        "failed_containers": failed,
                        "current_pos": None,
                        "progress": round(scanned / total * 100, 1) if total > 0 else 0.0,
                        "speed": 0.0,
                        "eta_seconds": None,
                        "elapsed_seconds": round(float(stats.get("total_elapsed_s") or 0.0), 2),
                        "concurrency": int(stats.get("concurrency") or getattr(scanner, "_max_concurrent", 1) or 1),
                        "updated_at": time.time(),
                    }
                await sio.emit("scan_alert", {
                    "type": "info", "queue_id": queue_id,
                    "warehouse_id": wh_out,
                    "message": f"扫描已取消（已保存 {scanned}/{total} 容器）",
                })
            elif outcome.get("state") == "failed":
                if wh_out:
                    self._live_progress[wh_out] = {
                        "warehouse_id": wh_out,
                        "queue_id": queue_id,
                        "status": "failed",
                        "scanned": scanned,
                        "total": total,
                        "items_scanned": items,
                        "failed_containers": failed,
                        "current_pos": None,
                        "progress": round(scanned / total * 100, 1) if total > 0 else 0.0,
                        "speed": 0.0,
                        "eta_seconds": None,
                        "elapsed_seconds": round(float(stats.get("total_elapsed_s") or 0.0), 2),
                        "concurrency": int(stats.get("concurrency") or getattr(scanner, "_max_concurrent", 1) or 1),
                        "updated_at": time.time(),
                    }
                await sio.emit("scan_alert", {
                    "type": "error", "queue_id": queue_id,
                    "warehouse_id": wh_out,
                    "message": "扫描失败",
                })
        except Exception as e:
            logger.error("Persist scan results failed for {}: {}", queue_id, e)
        finally:
            self._scanners.pop(queue_id, None)
            self._started_at.pop(queue_id, None)
            self._paused_since.pop(queue_id, None)
            self._paused_total.pop(queue_id, None)
            self._speed_samples.pop(queue_id, None)

        await self._broadcast_queue()
        await self._schedule_once()

    # ── 广播 ──
    async def _broadcast_queue(self) -> None:
        try:
            items = await self.list_queue()
            await sio.emit("scan_queue_update", {"items": items})
        except Exception as e:
            logger.debug("scan_queue_update emit skipped: {}", e)
