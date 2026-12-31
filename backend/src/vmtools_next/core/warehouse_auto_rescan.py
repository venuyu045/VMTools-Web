"""Plan B: Stale-warehouse automatic rescan scheduler.

Periodically checks registered warehouses that have at least one StorageZone.
If a warehouse has not been scanned within ``stale_hours`` (default 24h) and is
not already queued/running/paused, enqueues a low-priority background scan on
an idle online bot via the existing ``ScanQueueManager``.

Configured via environment variables:
  - ``VMT_WAREHOUSE_AUTO_RESCAN`` (default ``1``; set ``0`` to disable)
  - ``VMT_WAREHOUSE_STALE_HOURS`` (default ``24``)
  - ``VMT_WAREHOUSE_AUTO_RESCAN_INTERVAL_S`` (default ``600`` = 10 min)
  - ``VMT_WAREHOUSE_RESCAN_BOT`` (optional preferred bot_id)
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from vmtools_next.data.db import get_session_factory
from vmtools_next.infra.logging import get_logger

logger = get_logger("warehouse_auto_rescan")

_ACTIVE_QUEUE_STATUSES = ("pending", "running", "paused")


def find_stale_warehouse_ids(
    db,
    stale_hours: float,
    now: Optional[datetime] = None,
) -> list[str]:
    """Return warehouse_ids that have zones, are stale (or never scanned), and not queued."""
    from vmtools_next.data.models.warehouse import (
        ScanQueueModel,
        StorageZoneModel,
        WarehouseModel,
    )

    ts = now or datetime.now(timezone.utc)
    cutoff = ts - timedelta(hours=max(1.0, float(stale_hours)))

    zone_wh_ids = {
        row[0]
        for row in db.query(StorageZoneModel.warehouse_fk).distinct().all()
        if row[0]
    }
    if not zone_wh_ids:
        return []

    active_wh_ids = {
        row[0]
        for row in db.query(ScanQueueModel.warehouse_id)
        .filter(ScanQueueModel.status.in_(_ACTIVE_QUEUE_STATUSES))
        .all()
        if row[0]
    }

    stale: list[tuple[float, str]] = []
    whs = (
        db.query(WarehouseModel)
        .filter(WarehouseModel.warehouse_id.in_(zone_wh_ids))
        .all()
    )
    for wh in whs:
        if wh.warehouse_id in active_wh_ids:
            continue
        last = wh.last_scan_time
        if last is None:
            stale.append((0.0, wh.warehouse_id))
            continue
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if last <= cutoff:
            stale.append((last.timestamp(), wh.warehouse_id))

    stale.sort(key=lambda item: item[0])
    return [wh_id for _, wh_id in stale]


class WarehouseAutoRescanScheduler:
    """Background low-priority rescan scheduler backed by ScanQueueManager."""

    def __init__(
        self,
        *,
        enabled: bool | None = None,
        stale_hours: float | None = None,
        poll_interval_s: float | None = None,
        preferred_bot: str | None = None,
    ):
        env_enabled = os.getenv("VMT_WAREHOUSE_AUTO_RESCAN", "1").strip().lower()
        self._enabled = (env_enabled not in ("0", "false", "no")) if enabled is None else bool(enabled)
        self._stale_hours = (
            float(os.getenv("VMT_WAREHOUSE_STALE_HOURS", "24") or 24)
            if stale_hours is None
            else float(stale_hours)
        )
        self._poll_interval_s = max(
            60.0,
            float(os.getenv("VMT_WAREHOUSE_AUTO_RESCAN_INTERVAL_S", "600") or 600)
            if poll_interval_s is None
            else float(poll_interval_s),
        )
        self._preferred_bot = (
            os.getenv("VMT_WAREHOUSE_RESCAN_BOT", "").strip()
            if preferred_bot is None
            else preferred_bot.strip()
        )
        self._running = False
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        if not self._enabled:
            logger.info("WarehouseAutoRescanScheduler disabled by config")
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info(
            "WarehouseAutoRescanScheduler started (stale={}h, poll={}s, preferred_bot={})",
            self._stale_hours,
            self._poll_interval_s,
            self._preferred_bot or "auto",
        )

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("WarehouseAutoRescanScheduler stopped")

    async def _loop(self) -> None:
        # Initial grace period so bots finish connecting after startup
        await asyncio.sleep(min(60.0, self._poll_interval_s))
        while self._running:
            try:
                await self.tick_once()
            except Exception as exc:
                logger.warning("Warehouse auto-rescan tick error: {}", exc)
            await asyncio.sleep(self._poll_interval_s)

    def _pick_idle_bot_id(self) -> Optional[str]:
        from vmtools_next.main import get_pool_for_engine
        from vmtools_next.core.bot_work import get_manual_work
        from vmtools_next.data.models.warehouse import ScanQueueModel

        candidates: list[str] = []
        # mineflayer 与 rust_afk 共用同一个 MineflayerSessionPool（见 main.get_pool_for_engine）
        mf_pool = get_pool_for_engine("mineflayer")
        if mf_pool is not None:
            try:
                clients = getattr(mf_pool, "_clients", {}) or {}
                for bid in list(clients.keys()):
                    if bid and mf_pool.is_connected(bid) and bid not in candidates:
                        candidates.append(bid)
            except Exception:
                pass
        mcc_pool = get_pool_for_engine("mcc")
        if mcc_pool is not None:
            try:
                clients = mcc_pool.get_all_clients() if hasattr(mcc_pool, "get_all_clients") else {}
                for bid in list((clients or {}).keys()):
                    if bid and bid not in candidates:
                        candidates.append(bid)
            except Exception:
                pass
        if not candidates:
            return None

        if self._preferred_bot and self._preferred_bot in candidates:
            candidates = [self._preferred_bot] + [b for b in candidates if b != self._preferred_bot]

        Session = get_session_factory()
        db = Session()
        try:
            busy_bots = {
                row[0]
                for row in db.query(ScanQueueModel.bot_id)
                .filter(ScanQueueModel.status.in_(_ACTIVE_QUEUE_STATUSES))
                .all()
                if row[0]
            }
            for bid in candidates:
                if bid in busy_bots:
                    continue
                if get_manual_work(db, bid):
                    continue
                return bid
            return None
        finally:
            db.close()

    async def tick_once(self) -> int:
        """Check stale warehouses and enqueue at most one low-priority rescan per cycle."""
        from vmtools_next.main import get_scan_queue_manager

        mgr = get_scan_queue_manager()
        if not mgr:
            return 0

        def _query_stale() -> list[str]:
            Session = get_session_factory()
            db = Session()
            try:
                return find_stale_warehouse_ids(db, self._stale_hours)
            finally:
                db.close()

        stale_ids = await asyncio.to_thread(_query_stale)
        if not stale_ids:
            return 0

        bot_id = await asyncio.to_thread(self._pick_idle_bot_id)
        if not bot_id:
            logger.debug(
                "Warehouse auto-rescan skipped: {} stale warehouse(s) waiting, no idle bot online",
                len(stale_ids),
            )
            return 0

        target_wh = stale_ids[0]
        res = await mgr.enqueue(target_wh, bot_id, priority=-1)
        if res.get("ok"):
            logger.info(
                "Auto-enqueued stale warehouse rescan wh={} bot={} (remaining_stale={})",
                target_wh,
                bot_id,
                len(stale_ids) - 1,
            )
            return 1
        logger.debug("Auto-rescan enqueue rejected wh={} bot={} err={}", target_wh, bot_id, res.get("error"))
        return 0


_auto_rescan_scheduler: WarehouseAutoRescanScheduler | None = None


def get_warehouse_auto_rescan_scheduler() -> WarehouseAutoRescanScheduler | None:
    return _auto_rescan_scheduler


def set_warehouse_auto_rescan_scheduler(scheduler: WarehouseAutoRescanScheduler | None) -> None:
    global _auto_rescan_scheduler
    _auto_rescan_scheduler = scheduler
