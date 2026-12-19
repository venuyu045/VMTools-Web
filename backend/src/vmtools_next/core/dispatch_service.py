"""调度中心实时服务（2026-12-11，交付项4）。

两部分职责：
  1. **2D 进度增量追踪**（:class:`ProgressTracker`，进程内、按 task_id 隔离）：
     - ``version`` 单调递增（有新放置 +1）；
     - ``update(coords)`` 用「已放置世界坐标集合」驱动，返回当前 version 与 reset；
     - ``query(since)`` 返回自 ``since`` 之后的增量坐标（reset=True 表示需全量重绘）。
     供 ``GET /tasks/{id}/blocks/placed?since=`` 与 ``GET /tasks/{id}/progress`` 共用。
  2. **``build_progress_delta`` 广播协程**（:class:`DispatchService`）：
     每 2s 扫描活跃协调器（registry 单表，只读），把新增放置坐标 emit 到
     ``build_{task_id}`` 房间（契约四.1），高频大图只推增量、不推全量。
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Optional

from vmtools_next.core.dispatch_contract import SocketEvent

logger = logging.getLogger("vmtools.dispatch.service")


# ──────────────────────────────────────────────
# 进度版本追踪
# ──────────────────────────────────────────────

class ProgressTracker:
    """单任务 2D 进度版本追踪（线程安全；协调器线程与请求线程共用）。"""

    def __init__(self, task_id: str):
        self.task_id = task_id
        self.version = 0
        self.blocks: dict[tuple[int, int, int], int] = {}   # coord -> 加入时的 version
        self.batches: dict[int, list[tuple[int, int, int]]] = {}
        self._min_kept = 0
        self._lock = threading.Lock()

    def _trim(self, keep: int = 300) -> None:
        if len(self.batches) > keep:
            drop = sorted(self.batches)[: len(self.batches) - keep]
            for v in drop:
                self.batches.pop(v, None)
            self._min_kept = min(self.batches) if self.batches else self.version

    def update(self, coords) -> tuple[int, bool]:
        """用当前已放置坐标集合刷新；返回 (version, reset)。"""
        coord_set = set(coords or [])
        with self._lock:
            # 收缩（DB 重置 / 任务重启）→ 需全量重绘
            if len(coord_set) < len(self.blocks):
                self.version += 1
                self.blocks = {c: self.version for c in coord_set}
                self.batches = {self.version: list(coord_set)}
                self._min_kept = self.version
                return self.version, True
            new = [c for c in coord_set if c not in self.blocks]
            if new:
                self.version += 1
                for c in new:
                    self.blocks[c] = self.version
                self.batches[self.version] = new
                self._trim()
                return self.version, False
            return self.version, False

    def query(self, since: Optional[int]) -> tuple[int, bool, list]:
        """返回 (version, reset, coords)。

        - ``since is None`` → 全量（reset=True）；
        - ``since > version``（客户端版本超前，主进程重启过）→ 全量（reset=True）；
        - ``since`` 太旧（增量批已裁剪）→ 全量（reset=True）；
        - 否则返回自 ``since`` 之后的增量坐标（reset=False）。
        """
        with self._lock:
            version = self.version
            if since is None or since > version:
                return version, True, list(self.blocks.keys())
            if since >= version:
                return version, False, []
            if self.batches and since < self._min_kept - 1:
                return version, True, list(self.blocks.keys())
            out: list = []
            for v in sorted(self.batches):
                if v > since:
                    out.extend(self.batches[v])
            return version, False, out


_TRACKERS: dict[str, ProgressTracker] = {}
_TRACKERS_LOCK = threading.Lock()


def get_progress_tracker(task_id: str) -> ProgressTracker:
    with _TRACKERS_LOCK:
        t = _TRACKERS.get(task_id)
        if t is None:
            t = ProgressTracker(task_id)
            _TRACKERS[task_id] = t
        return t


def update_progress(task_id: str, coords) -> tuple[int, bool]:
    return get_progress_tracker(task_id).update(coords)


def query_progress(task_id: str, since: Optional[int]) -> tuple[int, bool, list]:
    return get_progress_tracker(task_id).query(since)


def reset_progress_for_tests() -> None:
    with _TRACKERS_LOCK:
        _TRACKERS.clear()
    invalidate_db_placed_cache(None)


# ──────────────────────────────────────────────
# DB 回退路径：已放置坐标缓存（短 TTL）
# ──────────────────────────────────────────────
#
# 场景：完成态 / 重启后 / 大图前端纯轮询时无协调器 → `blocks/placed` 走 DB 回退，
# 原实现每次全表扫已放置行（5 万块单次 ≈0.8s）。这里按 task_id 缓存「已放置坐标集
# + 坐标→方块」，短 TTL（默认 2.5s）内重复轮询直接命中缓存、不打 DB；TTL 过期再
# 刷新一次。实时建造（有协调器内存路径）不经过本缓存，行为完全不变。

_DB_CACHE_TTL_S = 2.5
_DB_CACHE: dict[str, dict] = {}
_DB_CACHE_LOCK = threading.Lock()
# 每 task 一个「正在刷新」事件（single-flight，2026-12-19 504 事故修复）：
# cache miss 时只有一个调用者真正跑 refresh_fn，其余等它完成后读缓存。
_DB_CACHE_INFLIGHT: dict[str, threading.Event] = {}


def get_db_placed_cache(task_id: str, refresh_fn, ttl: float = _DB_CACHE_TTL_S):
    """取 task 的 DB 已放置缓存；命中直接返回 (coords, block_map)，否则用 refresh_fn 刷新。

    ``refresh_fn() -> (coords:set[(x,y,z)], block_map:dict[(x,y,z)->block])``。
    命中返回的是缓存对象本身（只读使用；调用方不得原地修改）。

    2026-12-19 504 事故修复：
      - **single-flight**：同一 task 同时只允许一个调用者跑 refresh_fn，其余调用者
        等它完成后直接读缓存（不再各自并发跑一次 O(placed) 的 ``_db_placed_snapshot``
        —— 15 个并发就能把 SQLAlchemy 连接池 5+10 占满 → 全站 504）。
      - **时间戳在 refresh 完成后取**：原实现在 refresh 之前取 now，470k 行的
        ``_db_placed_snapshot`` 要 4~15s，回来时 TTL 2.5s 早已过期 → 每次轮询都 miss。
    """
    while True:
        now = time.monotonic()
        with _DB_CACHE_LOCK:
            ent = _DB_CACHE.get(task_id)
            if ent is not None and (now - ent["ts"]) < ttl:
                return ent["coords"], ent["block_map"]
            waiter = _DB_CACHE_INFLIGHT.get(task_id)
            if waiter is None:
                waiter = threading.Event()
                _DB_CACHE_INFLIGHT[task_id] = waiter
                owner = True
            else:
                owner = False
        if owner:
            try:
                coords, block_map = refresh_fn()
            except BaseException:
                with _DB_CACHE_LOCK:
                    _DB_CACHE_INFLIGHT.pop(task_id, None)
                    waiter.set()
                raise
            with _DB_CACHE_LOCK:
                _DB_CACHE[task_id] = {
                    "coords": coords,
                    "block_map": block_map,
                    # 时间戳必须在 refresh 完成后取（见上方说明）
                    "ts": time.monotonic(),
                }
                _DB_CACHE_INFLIGHT.pop(task_id, None)
                waiter.set()
            return coords, block_map
        # 已有 refresh 在跑：等它结束（事件）后回循环读缓存，不再并发 refresh
        waiter.wait(timeout=30.0)


def invalidate_db_placed_cache(task_id: Optional[str] = None) -> None:
    """清缓存：``task_id=None`` 清全部；否则清指定任务（删除/切换任务时调用）。"""
    with _DB_CACHE_LOCK:
        if task_id is None:
            _DB_CACHE.clear()
        else:
            _DB_CACHE.pop(task_id, None)


# ──────────────────────────────────────────────
# 活跃协调器放置坐标采集（防御式，兼容新旧引擎）
# ──────────────────────────────────────────────

def collect_placed_coords(coord) -> Optional[set]:
    """返回协调器视角已放置世界坐标集合；拿不到返回 None（调用方回退 DB）。"""
    if coord is None:
        return None
    direct = getattr(coord, "_placed_coords", None)
    if direct is not None:
        try:
            return set(direct)
        except Exception:
            pass
    loops = getattr(coord, "loops", None) or getattr(coord, "_loops", None)
    if isinstance(loops, dict):
        merged: set = set()
        for loop in loops.values():
            coords = getattr(loop, "_placed_coords", None)
            if coords:
                try:
                    merged |= set(coords)
                except Exception:
                    pass
        return merged or None
    return None


def _coord_block_at(coord, x: int, y: int, z: int) -> str:
    """按世界坐标反查期望方块（协调器 block_matrix 为相对坐标）。返回缺失时 'placed'。"""
    try:
        matrix = getattr(coord, "block_matrix", None)
        origin = getattr(coord, "origin", None)
        if isinstance(matrix, dict) and origin is not None:
            ox, _oy, oz = origin
            return matrix.get((int(x) - int(ox), int(z) - int(oz))) or "placed"
    except Exception:
        pass
    return "placed"


def _active_coordinators() -> dict:
    """读取 map_art 单注册表（只读）。"""
    try:
        from vmtools_next.core.map_art import registry

        return dict(getattr(registry, "_COORDINATORS", {}) or {})
    except Exception:
        return {}


# ──────────────────────────────────────────────
# build_progress_delta 广播
# ──────────────────────────────────────────────

class DispatchService:
    """后台增量广播器（build_progress_delta）。"""

    def __init__(self, interval: float = 2.0):
        self._interval = interval
        self._task: Optional[asyncio.Task] = None
        self._running = False
        self._emitted: dict[str, int] = {}

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info("DispatchService 增量广播已启动（build_progress_delta）")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while self._running:
            try:
                await self._tick()
            except Exception as e:  # noqa: BLE001
                logger.debug("dispatch delta tick failed: %s", e)
            await asyncio.sleep(self._interval)

    async def _tick(self) -> None:
        coords_map = _active_coordinators()
        active_ids = set(coords_map.keys())
        # 清理已结束任务的 emit 记录
        for tid in list(self._emitted.keys()):
            if tid not in active_ids:
                self._emitted.pop(tid, None)

        for task_id, coord in coords_map.items():
            coords = collect_placed_coords(coord)
            if coords is None:
                continue
            version, reset = update_progress(task_id, coords)
            prev = self._emitted.get(task_id)
            if prev is None:
                # 首帧不推 delta（前端用首帧全量 /progress 或 blocks 初始化）
                self._emitted[task_id] = version
                continue
            if not reset and version == prev:
                continue
            if reset:
                delta_coords = list(coords)
            else:
                _v, _r, delta = query_progress(task_id, prev)
                delta_coords = delta
            if not delta_coords and not reset:
                self._emitted[task_id] = version
                continue
            blocks = [
                {"x": int(c[0]), "y": int(c[1]), "z": int(c[2]),
                 "block": _coord_block_at(coord, c[0], c[1], c[2])}
                for c in delta_coords
            ]
            try:
                from vmtools_next.data.db import sio

                await sio.emit(
                    SocketEvent.BUILD_PROGRESS_DELTA,
                    {"task_id": task_id, "version": version,
                     "blocks": blocks, "reset": bool(reset)},
                    room=f"build_{task_id}",
                )
            except Exception as e:  # noqa: BLE001
                logger.debug("emit build_progress_delta failed: %s", e)
            self._emitted[task_id] = version


_SERVICE: Optional[DispatchService] = None


def get_dispatch_service() -> DispatchService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = DispatchService()
    return _SERVICE
