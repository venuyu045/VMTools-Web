"""runner.py — 投影建造 2.0 的任务运行器（供 router 使用的统一入口）。

- ``ProjectionBuildRunner``：持有 ``task_id`` / ``targets`` / ``config`` / ``client``；
  ``start()`` 起一个 asyncio.Task 跑 :class:`ProjectionBuildCoordinator3D`，
  ``pause()/resume()/stop()`` 转发给 mineflayer client 的 printer_* 方法。
- ``RUNNERS``：``task_id -> ProjectionBuildRunner`` 的模块级注册表。
  提供 ``get_runner(task_id)`` / ``drop_runner(task_id)``。

注意：**不要在 import 期创建 asyncio task**——只有 ``await runner.start()`` 才建。
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, Callable, Optional

from .coordinator3d import Coordinator3DReport, ProjectionBuildCoordinator3D

logger = logging.getLogger("vmtools.projection_build.runner")

# 模块级注册表：task_id -> ProjectionBuildRunner（供 router 查询/停止）
RUNNERS: dict[str, "ProjectionBuildRunner"] = {}


class ProjectionBuildRunner:
    """单个投影建造任务的运行器（单 bot）。"""

    def __init__(
        self,
        task_id: str,
        targets: Optional[list[dict]] = None,
        config: Optional[dict] = None,
        client: Any = None,
        on_progress: Optional[Callable] = None,
        **kwargs: Any,
    ) -> None:
        self.task_id = str(task_id)
        self.targets = list(targets or [])
        self.config = dict(config or {})
        self.client = client
        self.on_progress = on_progress
        # 运行结果 / 状态
        self.report: Optional[Coordinator3DReport] = None
        self.state: str = "idle"  # idle | running | paused | stopped | completed | failed
        self.last_progress: Optional[dict] = None
        self._task: Optional[asyncio.Task] = None
        self._coordinator: Optional[ProjectionBuildCoordinator3D] = None
        self._stop_requested = False
        self._last_error: str = ""

    # ───────────────────────── 状态查询 ─────────────────────────

    @property
    def task(self) -> Optional[asyncio.Task]:
        """后台 asyncio.Task（未 start 时为 None）。"""
        return self._task

    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    # ───────────────────────── 进度回调 ─────────────────────────

    async def _on_progress_event(self, event: dict) -> None:
        """协调器 on_progress → 记到 self.last_progress，再转给用户回调（可选）。"""
        self.last_progress = event
        if self.on_progress is None:
            return
        try:
            r = self.on_progress(event)
            if inspect.isawaitable(r):
                await r
        except Exception:  # noqa: BLE001 - 回调异常不能影响建造
            logger.debug("runner on_progress 回调异常（忽略）", exc_info=True)

    # ───────────────────────── 执行 ─────────────────────────

    async def run(self) -> Coordinator3DReport:
        """跑完整个 3D 协调流程（通常在 start() 起的后台 task 里跑）。"""
        if self._stop_requested:
            self.state = "stopped"
            rep = Coordinator3DReport(total=len(self.targets), completed=False, note="已停止")
            self.report = rep
            return rep

        self.state = "running"
        try:
            coord = ProjectionBuildCoordinator3D(
                client=self.client,
                targets=self.targets,
                config=self.config,
                on_progress=self._on_progress_event,
            )
            self._coordinator = coord
            rep = await coord.run()
            self.report = rep
            if self._stop_requested:
                self.state = "stopped"
            elif rep.completed:
                self.state = "completed"
            else:
                self.state = "failed"
                self._last_error = rep.note or "未完成"
            return rep
        except asyncio.CancelledError:
            self.state = "stopped"
            raise
        except Exception as exc:  # noqa: BLE001
            self.state = "failed"
            self._last_error = str(exc)
            logger.exception("projection_build runner %s 运行异常: %s", self.task_id, exc)
            rep = Coordinator3DReport(
                total=len(self.targets), completed=False, note=f"运行异常: {exc}")
            self.report = rep
            return rep

    async def start(self) -> dict:
        """启动后台执行（非阻塞）。重复调用不会重复起 task。"""
        if self.is_running():
            return {"success": True, "task_id": self.task_id,
                    "started": False, "already_running": True}
        if self.client is None:
            return {"success": False, "task_id": self.task_id, "error": "没有 client"}
        self._stop_requested = False
        self.state = "running"
        self._task = asyncio.create_task(self.run())
        return {"success": True, "task_id": self.task_id, "started": True}

    # ───────────────────────── 客户端转发 ─────────────────────────

    async def _call_client(self, method_name: str, *args: Any, **kwargs: Any) -> dict:
        """调用 client 上的 printer_pause/resume/stop 等（同步/异步都兼容，异常不抛）。"""
        fn = getattr(self.client, method_name, None)
        if fn is None:
            return {"success": False, "error": f"client 无 {method_name} 方法"}
        try:
            r = fn(*args, **kwargs)
            if inspect.isawaitable(r):
                r = await r
        except Exception as exc:  # noqa: BLE001
            logger.warning("projection_build runner %s 调 %s 失败: %s",
                           self.task_id, method_name, exc)
            return {"success": False, "error": str(exc)}
        if isinstance(r, dict):
            out = dict(r)
            out.setdefault("success", True)
            return out
        return {"success": bool(r)}

    async def pause(self) -> dict:
        res = await self._call_client("printer_pause")
        if res.get("success"):
            self.state = "paused"
        return {"success": bool(res.get("success")), "task_id": self.task_id,
                "state": self.state, "client_result": res}

    async def resume(self) -> dict:
        res = await self._call_client("printer_resume")
        if res.get("success"):
            self.state = "running"
        return {"success": bool(res.get("success")), "task_id": self.task_id,
                "state": self.state, "client_result": res}

    async def stop(self) -> dict:
        """停止：置停止标记 + 调 client.printer_stop() + 取消后台 task（若有）。"""
        self._stop_requested = True
        res = await self._call_client("printer_stop")
        self.state = "stopped"
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        return {"success": bool(res.get("success", True)), "task_id": self.task_id,
                "state": self.state, "client_result": res}


# ────────────────────────────── 注册表 ──────────────────────────────

def get_runner(task_id: str) -> Optional[ProjectionBuildRunner]:
    """按 task_id 取 runner（没有返回 None）。"""
    return RUNNERS.get(str(task_id))


def drop_runner(task_id: str) -> Optional[ProjectionBuildRunner]:
    """从注册表移除并返回旧 runner（没有返回 None，不抛异常）。"""
    return RUNNERS.pop(str(task_id), None)


def register_runner(runner: ProjectionBuildRunner) -> ProjectionBuildRunner:
    """把 runner 放进注册表（返回同一个 runner 方便链式用）。"""
    RUNNERS[runner.task_id] = runner
    return runner


__all__ = [
    "ProjectionBuildRunner",
    "RUNNERS",
    "get_runner",
    "drop_runner",
    "register_runner",
]
