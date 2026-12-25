"""Warehouse Scanner — scans containers in a warehouse via MCC MCP.

Ported from VMTools-v3 WarehouseScanner.java with superwy patterns:
  - NBT backpressure: Semaphore(16) for concurrent container reads
  - Breakpoint resume: scan_status persists current position
  - Aisle projection: vector projection onto line segments for navigation
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from enum import Enum, auto
from typing import Callable, Optional, Awaitable

from vmtools_next.adapters.mcc.mcc_mcp_client import MccMcpClient
from vmtools_next.adapters.abstract.minihud import AbstractMiniHudAdapter, ReadResult
from vmtools_next.core.dataclasses import MaterialStack, ContainerSnapshot

logger = logging.getLogger("vmtools.warehouse_scanner")


def _get_default_scan_concurrency() -> int:
    """从环境变量读取默认 Servux 并发度（限制在 1..64，默认 16）。"""
    raw = os.getenv("VMT_SCAN_CONCURRENCY", "16") or "16"
    try:
        val = int(raw)
    except (TypeError, ValueError):
        val = 16
    return max(1, min(64, val))


DEFAULT_SCAN_CONCURRENCY = _get_default_scan_concurrency()


class ScanState(Enum):
    IDLE = auto()
    SCANNING = auto()
    PAUSED = auto()
    COMPLETED = auto()
    FAILED = auto()
    CANCELED = auto()


# Progress callback: (scanned_count, total_count, current_container_pos, items_scanned)
ScanProgressCallback = Callable[[int, int, tuple[int, int, int], int], Awaitable[None]]


def _project_point_onto_segment(
    px: float, pz: float,
    ax: float, az: float,
    bx: float, bz: float,
) -> tuple[float, float, float]:
    """Project point (px, pz) onto line segment (ax,az)→(bx,bz).

    Returns (proj_x, proj_z, t) where t is the parameter [0,1].
    """
    dx = bx - ax
    dz = bz - az
    length_sq = dx * dx + dz * dz
    if length_sq < 0.001:
        return ax, az, 0.0
    t = max(0.0, min(1.0, ((px - ax) * dx + (pz - az) * dz) / length_sq))
    return ax + t * dx, az + t * dz, t


def _distance_xz(x1: float, z1: float, x2: float, z2: float) -> float:
    dx = x2 - x1
    dz = z2 - z1
    return math.sqrt(dx * dx + dz * dz)


class WarehouseScanner:
    """Scans containers in a warehouse using MCC MCP."""

    def __init__(self, mcc: MccMcpClient, minihud: AbstractMiniHudAdapter,
                 max_concurrent: int = DEFAULT_SCAN_CONCURRENCY,
                 force_open_read: bool = False):
        self._mcc = mcc
        self._minihud = minihud
        # 2026-12-10(B1)：Servux 不可用时的 open-container 串行锁。容器打开是状态化操作，
        # 同一 bot 同时只能开一个窗口，故兜底读取必须串行化（即使上层并发 16 也不会踩踏）。
        self._open_lock = asyncio.Lock()
        self._force_open_read = force_open_read
        # 限制并发度在 [1, 64]，防止配置过大打挂服务端或触发反作弊限流
        self._max_concurrent = max(1, min(64, int(max_concurrent or DEFAULT_SCAN_CONCURRENCY)))
        self._semaphore = asyncio.Semaphore(self._max_concurrent)
        self._state = ScanState.IDLE
        self._progress_callback: Optional[ScanProgressCallback] = None
        self._pause_event = asyncio.Event()
        self._pause_event.set()  # Not paused initially
        self._cancel_requested = False
        self._scan_results: dict[str, ContainerSnapshot] = {}
        self._scan_queue: list[tuple[int, int, int]] = []
        self._current_index: int = 0
        self._scan_task: Optional[asyncio.Task] = None
        self._scanned_items: int = 0  # 已扫描到的物品总数量（进度展示用）
        # 分阶段耗时与统计（供日志和告警展示真实速度）
        self.stats: dict = {}

    @property
    def state(self) -> ScanState:
        return self._state

    @property
    def results(self) -> dict[str, ContainerSnapshot]:
        return dict(self._scan_results)

    def set_progress_callback(self, callback: ScanProgressCallback) -> None:
        self._progress_callback = callback

    async def pause(self) -> None:
        """Pause the scan."""
        if self._state == ScanState.SCANNING:
            self._state = ScanState.PAUSED
            self._pause_event.clear()
            logger.info("Scan paused at container %d/%d",
                        self._current_index, len(self._scan_queue))

    async def resume(self) -> None:
        """Resume a paused scan."""
        if self._state == ScanState.PAUSED:
            self._state = ScanState.SCANNING
            self._pause_event.set()
            logger.info("Scan resumed from container %d", self._current_index)

    async def cancel(self) -> None:
        """Cancel the scan."""
        self._cancel_requested = True
        self._pause_event.set()  # Unblock if paused
        self._state = ScanState.CANCELED
        if self._scan_task and not self._scan_task.done():
            self._scan_task.cancel()
        logger.info("Scan canceled")

    def build_scan_queue(self, container_positions: list[tuple[int, int, int]],
                          aisle_lines: list[tuple[tuple[int, int, int], tuple[int, int, int]]],
                          ) -> list[tuple[int, int, int]]:
        """Build and sort the scan queue.

        Sort order: aisle_line_index → aisle_t (projection parameter) → y → x → z
        """
        if not aisle_lines:
            return sorted(container_positions, key=lambda p: (p[1], p[0], p[2]))

        # For each container, find nearest aisle point and compute sort key
        entries = []
        for (cx, cy, cz) in container_positions:
            best_aisle_idx = 0
            best_t = 0.0
            best_dist = float("inf")

            for i, ((ax, ay, az), (bx, by, bz)) in enumerate(aisle_lines):
                px, pz, t = _project_point_onto_segment(cx, cz, ax, az, bx, bz)
                dist = _distance_xz(cx, cz, px, pz)
                if dist < best_dist:
                    best_dist = dist
                    best_aisle_idx = i
                    best_t = t

            entries.append((best_aisle_idx, best_t, cy, cx, cz))

        entries.sort()
        self._scan_queue = [(cx, cy, cz) for (_, _, cy, cx, cz) in entries]
        return self._scan_queue

    async def start_scan(self, container_positions: list[tuple[int, int, int]],
                          aisle_lines: Optional[list[tuple[tuple[int, int, int], tuple[int, int, int]]]] = None,
                          start_index: int = 0) -> bool:
        """Start scanning containers.

        Args:
            container_positions: [(x, y, z), ...] of all containers to scan
            aisle_lines: Optional aisle line segments for sorting
            start_index: Resume from this index (for breakpoint resume)
        """
        if self._state == ScanState.SCANNING:
            logger.warning("Scan already in progress")
            return False

        self._cancel_requested = False
        self._scan_results.clear()
        self._current_index = start_index

        # 坐标保序去重：避免重复坐标在 Servux pending Map 触发 Duplicate request 误判失败
        dedup_positions = list(dict.fromkeys(container_positions))
        # Build queue
        # 性能（2026-12-06 审查修复）：build_scan_queue 是 O(容器数 × 巷道数) 的纯 CPU
        # 计算，原在 async start_scan 里同步执行——大仓（数万容器 × 数十巷道）会阻塞
        # 事件循环数百 ms~数秒，拖慢所有 WebSocket 进度推送与心跳。改到线程池执行。
        if aisle_lines:
            self._scan_queue = await asyncio.to_thread(
                self.build_scan_queue, dedup_positions, aisle_lines,
            )
        else:
            self._scan_queue = sorted(dedup_positions, key=lambda p: (p[1], p[0], p[2]))

        if start_index < 0:
            self._current_index = 0
        elif start_index > len(self._scan_queue):
            self._current_index = len(self._scan_queue)

        if not self._scan_queue:
            logger.info("No containers to scan")
            self._state = ScanState.COMPLETED
            return True

        self._state = ScanState.SCANNING
        logger.info("Starting scan: %d containers (from index %d)",
                     len(self._scan_queue), start_index)

        # Run scan in background, store task for exception tracking
        self._scan_task = asyncio.create_task(self._scan_loop())
        self._scan_task.add_done_callback(self._on_scan_done)
        return True

    def _on_scan_done(self, task: asyncio.Task) -> None:
        """Handle scan task completion — log any unhandled exceptions."""
        try:
            exc = task.exception()
            if exc and self._state not in (ScanState.CANCELED, ScanState.COMPLETED):
                logger.error("Scan task failed with unhandled exception: %s", exc)
                self._state = ScanState.FAILED
        except asyncio.CancelledError:
            pass

    async def _scan_loop(self) -> None:
        """并发滑动窗口扫描循环（Servux 无状态多路复用提速 + 失败尾声重试 + 背压保护）。

        - Servux 模式：按 ``self._max_concurrent`` 启动 worker 池并发流水线读取，
          移除原串行循环与每箱 ``sleep(0.01)``（生产实测原 94%~98% 耗时都在此）。
        - open-container 兜底模式（``force_open_read=True`` 且支持 open 读取）：
          自动降为单 worker 串行读取，避免多协程白挤在 ``_open_lock`` 上。
        - 失败容器：主轮不抢开箱锁，统一在尾声低并发 Servux 重试 1 次；
          仅当失败量可控时才允许 open-container 兜底，防止 Servux 掉线时挂死。
        """
        total = len(self._scan_queue)
        start_idx = self._current_index
        remaining = max(0, total - start_idx)
        scanned = 0
        self._scanned_items = 0
        open_ok = self._supports_open_read(self._mcc)
        use_open_only = self._force_open_read and open_ok
        use_servux_pipeline = (not use_open_only)
        worker_count = 1 if use_open_only else min(self._max_concurrent, max(1, remaining))

        failed_positions: list[tuple[int, int, int]] = []
        next_idx = start_idx
        processed = 0
        consecutive_failures = 0
        retried_count = 0
        retry_recovered = 0
        open_fallback_recovered = 0
        backoff_threshold = max(8, worker_count)
        t_read_start = time.monotonic()

        async def _notify_progress(pos: tuple[int, int, int]) -> None:
            if not self._progress_callback:
                return
            try:
                await self._progress_callback(scanned, total, pos, self._scanned_items)
            except Exception as e:
                logger.warning("Progress callback error: %s", e)

        def _record_success(x: int, y: int, z: int, result: ReadResult) -> None:
            nonlocal scanned
            key = f"{x},{y},{z}"
            snapshot = ContainerSnapshot(
                x=x, y=y, z=z,
                items=result.items,
                total_items=sum(item.count for item in result.items),
                scanned_at=time.time(),
            )
            self._scan_results[key] = snapshot
            scanned += 1
            self._scanned_items += snapshot.total_items

        async def _worker() -> None:
            nonlocal next_idx, processed, consecutive_failures
            while not self._cancel_requested:
                await self._pause_event.wait()
                if self._cancel_requested:
                    return
                if next_idx >= total:
                    return
                i = next_idx
                next_idx += 1
                self._current_index = i
                x, y, z = self._scan_queue[i]

                async with self._semaphore:
                    if use_servux_pipeline:
                        result = await self._read_servux_only(x, y, z)
                    else:
                        result = await self._read_container(x, y, z)

                if self._cancel_requested:
                    return

                processed += 1
                if result.success:
                    _record_success(x, y, z, result)
                    consecutive_failures = 0
                else:
                    failed_positions.append((x, y, z))
                    consecutive_failures += 1
                    # 自适应退避：服务端卡顿/掉 TPS 时避免雪崩轰炸
                    if consecutive_failures >= backoff_threshold:
                        delay = min(1.0, 0.2 * (consecutive_failures // backoff_threshold))
                        if consecutive_failures == backoff_threshold:
                            logger.warning(
                                "仓库扫描连续 %d 次读取失败，触发自适应退避 %.1fs（最新坐标 %d,%d,%d: %s）",
                                consecutive_failures, delay, x, y, z, result.error,
                            )
                        await asyncio.sleep(delay)

                await _notify_progress((x, y, z))

                # 极速场景（如本地 mock 或内存缓存命中）每 32 个让出一次事件循环
                if processed % 32 == 0:
                    await asyncio.sleep(0)

        workers: list[asyncio.Task] = []
        try:
            if remaining > 0:
                workers = [asyncio.create_task(_worker()) for _ in range(worker_count)]
                await asyncio.gather(*workers)
        except asyncio.CancelledError:
            self._cancel_requested = True
            raise
        finally:
            for w in workers:
                if not w.done():
                    w.cancel()
            if workers:
                await asyncio.gather(*workers, return_exceptions=True)

        read_elapsed = time.monotonic() - t_read_start

        if self._cancel_requested:
            self._state = ScanState.CANCELED
            return

        # ── 阶段 2：尾声重试（仅对主轮失败的坐标低并发补扫一次） ──
        t_retry_start = time.monotonic()
        still_failed: list[tuple[int, int, int]] = []
        if failed_positions and use_servux_pipeline:
            retried_count = len(failed_positions)
            retry_workers_n = min(4, worker_count, len(failed_positions))
            retry_idx = 0
            logger.info("仓库扫描进入尾声重试：%d 个失败容器（并发=%d）", retried_count, retry_workers_n)

            async def _retry_worker() -> None:
                nonlocal retry_idx, retry_recovered
                while not self._cancel_requested:
                    await self._pause_event.wait()
                    if self._cancel_requested:
                        return
                    if retry_idx >= len(failed_positions):
                        return
                    pos = failed_positions[retry_idx]
                    retry_idx += 1
                    x, y, z = pos
                    await asyncio.sleep(0.05)
                    res = await self._read_servux_only(x, y, z)
                    if self._cancel_requested:
                        return
                    if res.success:
                        _record_success(x, y, z, res)
                        retry_recovered += 1
                        await _notify_progress(pos)
                    else:
                        still_failed.append(pos)

            r_tasks = [asyncio.create_task(_retry_worker()) for _ in range(retry_workers_n)]
            try:
                await asyncio.gather(*r_tasks)
            except asyncio.CancelledError:
                self._cancel_requested = True
                raise
            finally:
                for rt in r_tasks:
                    if not rt.done():
                        rt.cancel()
                await asyncio.gather(*r_tasks, return_exceptions=True)
        elif failed_positions:
            still_failed = list(failed_positions)

        if self._cancel_requested:
            self._state = ScanState.CANCELED
            return

        # 熔断保护的 open-container 兜底：避免 Servux 中途掉线时 2 万箱逐箱开箱挂死
        open_fb_cap = max(50, int(total * 0.05))
        if still_failed and open_ok and use_servux_pipeline:
            if len(still_failed) <= open_fb_cap and (scanned > 0 or len(still_failed) <= 50):
                logger.info("尾声对 %d 个 Servux 仍失败容器尝试 open-container 兜底", len(still_failed))
                for x, y, z in still_failed:
                    if self._cancel_requested:
                        self._state = ScanState.CANCELED
                        return
                    await self._pause_event.wait()
                    fb = await self._read_via_open(x, y, z)
                    if fb.success:
                        _record_success(x, y, z, fb)
                        open_fallback_recovered += 1
                        await _notify_progress((x, y, z))
            else:
                logger.warning(
                    "Servux 失败容器数 %d 超过 open-container 兜底阈值 (%d)，跳过逐箱开箱兜底",
                    len(still_failed), open_fb_cap,
                )

        retry_elapsed = time.monotonic() - t_retry_start
        total_elapsed = max(0.001, read_elapsed + retry_elapsed)
        failed_final = max(0, total - scanned)
        rate = round(scanned / total_elapsed, 1)

        self.stats = {
            "total": total,
            "scanned": scanned,
            "failed": failed_final,
            "retried": retried_count,
            "retry_recovered": retry_recovered,
            "open_fallback_recovered": open_fallback_recovered,
            "concurrency": worker_count,
            "mode": "open_container" if use_open_only else "servux",
            "read_elapsed_s": round(read_elapsed, 2),
            "retry_elapsed_s": round(retry_elapsed, 2),
            "total_elapsed_s": round(total_elapsed, 2),
            "rate_per_sec": rate,
        }
        # 确保进度回调至少收到一次终态通知
        if self._scan_queue:
            await _notify_progress(self._scan_queue[-1])
        self._state = ScanState.COMPLETED
        logger.info(
            "Scan completed: %d/%d containers scanned (failed=%d, retried=%d, recovered=%d, open_fb=%d, mode=%s, concurrency=%d, read=%.2fs, retry=%.2fs, rate=%.1f/s)",
            scanned, total, failed_final, retried_count, retry_recovered,
            open_fallback_recovered, self.stats["mode"], worker_count,
            read_elapsed, retry_elapsed, rate,
        )

    @staticmethod
    def _supports_open_read(client) -> bool:
        """客户端是否支持 open-container 读取（open + snapshot + close 三件套）。

        mineflayer 桥接客户端支持；MCC MCP 客户端只有 open/close（无 get_container_snapshot），
        故返回 False，仍走 Servux，不受影响。
        """
        return all(hasattr(client, m) for m in (
            "open_container_at", "get_container_snapshot", "close_container"))

    async def _read_via_open(self, x: int, y: int, z: int) -> ReadResult:
        """2026-12-10(B1)：open-container 逐容器读取兜底（Servux 不可用时）。

        流程：open_container_at → get_container_snapshot → close_container。
        串行化（_open_lock）以避免并发开箱互相顶掉窗口；距离过远时靠近后重试一次。
        """
        client = self._mcc
        async with self._open_lock:
            try:
                op = await client.open_container_at(x, y, z)
            except Exception as e:
                return ReadResult.failed(f"open-container 失败: {e}")
            if not (isinstance(op, dict) and op.get("success")):
                err = (op or {}).get("error", "打开容器失败") if isinstance(op, dict) else "打开容器失败"
                # 距离过远 → 靠近后重试一次
                try:
                    moved = await client.move_to(x, y, z, max_offset=2, timeout_ms=8000)
                    if isinstance(moved, dict) and moved.get("success"):
                        op = await client.open_container_at(x, y, z)
                except Exception:
                    pass
                if not (isinstance(op, dict) and op.get("success")):
                    return ReadResult.failed(f"open-container 失败: {err}")
            cid = op.get("container_id") if isinstance(op, dict) else None
            if not cid:
                return ReadResult.failed("open-container 未返回 container_id")
            snap = None
            try:
                snap = await client.get_container_snapshot(cid)
            except Exception as e:
                return ReadResult.failed(f"读取容器快照失败: {e}")
            finally:
                try:
                    await client.close_container(cid)
                except Exception:
                    pass

        items_raw = (snap or {}).get("items", []) if isinstance(snap, dict) else []
        items: list[MaterialStack] = []
        for it in items_raw:
            if not isinstance(it, dict):
                continue
            iid = it.get("item_id") or it.get("name") or it.get("type") or ""
            if not iid or iid in ("minecraft:air", "air"):
                continue
            try:
                cnt = int(it.get("count", it.get("amount", 0)) or 0)
            except (TypeError, ValueError):
                cnt = 0
            if cnt <= 0:
                continue
            slot = it.get("slot", -1)
            items.append(MaterialStack(
                item_id=iid,
                display_name=it.get("display_name", "") or "",
                count=cnt,
                slot=int(slot) if slot is not None else -1,
            ))
        return ReadResult.ok(items, source="open_container")

    async def _read_servux_only(self, x: int, y: int, z: int) -> ReadResult:
        """仅走 Servux（minihud）读取容器，不触发 open-container 兜底。

        用于主轮高并发流水线：避免偶发单个容器失败时抢占 ``_open_lock`` 或寻路打断整批吞吐；
        失败坐标统一留到尾声低并发重试 / 受限兜底。
        """
        try:
            return await asyncio.wait_for(
                self._minihud.read_container_items(x, y, z, timeout_ms=5000),
                timeout=8.0,
            )
        except asyncio.TimeoutError:
            return ReadResult.failed(f"Timeout reading container at ({x},{y},{z})")
        except Exception as e:
            return ReadResult.failed(f"Error: {e}")

    async def _read_container(self, x: int, y: int, z: int) -> ReadResult:
        """Read a single container with timeout.

        2026-12-10(B1)：Servux 不可用时降级为 open-container 逐容器读取（兜底），不再整体失败。
          - force_open_read=True：直接走 open-container（跳过 Servux，避免每容器 5s 超时浪费）。
          - 否则先走 minihud(Servux)；失败且客户端支持 open 读取时再兜底一次。
        """
        open_ok = self._supports_open_read(self._mcc)
        if self._force_open_read and open_ok:
            return await self._read_via_open(x, y, z)
        try:
            result = await asyncio.wait_for(
                self._minihud.read_container_items(x, y, z, timeout_ms=5000),
                timeout=8.0,
            )
        except asyncio.TimeoutError:
            result = ReadResult.failed(f"Timeout reading container at ({x},{y},{z})")
        except Exception as e:
            result = ReadResult.failed(f"Error: {e}")
        if not result.success and open_ok:
            fb = await self._read_via_open(x, y, z)
            if fb.success:
                return fb
            result.error = f"{result.error}; fallback: {fb.error}"
        return result

    def get_material_summary(self) -> dict[str, int]:
        """Aggregate all scanned container contents into {item_id: count}."""
        summary: dict[str, int] = {}
        for snapshot in self._scan_results.values():
            for item in snapshot.items:
                summary[item.item_id] = summary.get(item.item_id, 0) + item.count
        return summary
