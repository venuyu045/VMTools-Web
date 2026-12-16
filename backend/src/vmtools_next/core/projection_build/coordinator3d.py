"""coordinator3d.py — 投影建造 2.0 的 3D 分层协调器。

与 ``core/printer_coordinator.PrinterCoordinator`` 的关系：
  - **只读复用**它的 ``Anchor`` / ``plan_anchors()`` / 站立判定（不修改它任何行为）。
  - 本类补上「3D 分层」：按 y 升序，逐层 ``printer_load_job`` → ``printer_start`` →
    锚点走位 → 等该层 ``remaining == 0`` / ``state == 'completed'`` → 下一层。

关键约束（方案 §3.3）：
  - ``printer_load_job`` 逐层**替换**引擎 job（每次 load 会 reset job）。所以每层 load 前
    ``printer_status()`` 反映的是**上一层**状态，不能用它判断全量；本类每层 load 之后才看状态。
  - ``allow_scaffold`` 默认 **False**：无锚点时把目标记入 ``unreachable`` 报告。
  - ``allow_scaffold=True``：对 unreachable 目标找一个「候选站立点」（目标周围 dy∈[0,1]），
    ``await client.scaffold_to(cx, cy, cz, timeout_ms=…)`` 成功后重新 ``plan_anchors()`` 重试该层；
    仍不可达则回落到 unreachable 记录。

duck-typed client 约定（与 printer_coordinator 一致）：
    move_to(x, y, z, max_offset=0, timeout_ms=…)
    get_world_block_at(x, y, z)
    printer_status()
    printer_load_job(targets=…, begin=…, append=…, commit=…, config=…)
    printer_start(config=…)
    scaffold_to(x, y, z, timeout_ms=…)
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from vmtools_next.core.printer_coordinator import PrinterCoordinator

from .planner3d import normalize_targets, split_into_layers

logger = logging.getLogger("vmtools.projection_build.coordinator3d")


# ────────────────────────────── 报告 ──────────────────────────────

@dataclass
class Coordinator3DReport:
    """3D 协调器的执行报告。

    - ``layers``：``[{"y": 层 y, "count": 该层块数, "done": 是否完成}, ...]``（y 升序）
    - ``unreachable``：无法被任何锚点覆盖的目标：``[{"x","y","z"}, ...]``
    - ``completed``：是否所有层都完成
    """
    total: int = 0
    layers: list = field(default_factory=list)
    unreachable: list = field(default_factory=list)
    completed: bool = False
    note: str = ""
    # 附加统计（可选，便于日志/调试）
    visited_anchors: int = 0
    scaffold_attempts: int = 0
    scaffold_successes: int = 0


# ────────────────────────────── 状态解析小工具 ──────────────────────────────

def _unwrap_status(resp: Any) -> dict:
    """兼容 printer_status 的常见返回形状：``{"status": {...}}`` / ``{"data": {...}}`` / 本身。"""
    if not isinstance(resp, dict):
        return {}
    st = resp.get("status")
    if isinstance(st, dict):
        return st
    data = resp.get("data")
    if isinstance(data, dict):
        st = data.get("status")
        if isinstance(st, dict):
            return st
        if "state" in data or "remaining" in data or "total" in data:
            return data
    return resp


def _is_complete(status: dict) -> bool:
    """层完成判定：``state == 'completed'`` 或 ``remaining == 0``（或 done == total）。"""
    if not isinstance(status, dict) or not status:
        return False
    state = str(status.get("state") or "").lower()
    if state in ("completed", "done", "finished"):
        return True
    rem = status.get("remaining")
    if isinstance(rem, (int, float)) and not isinstance(rem, bool) and rem <= 0:
        return True
    total = status.get("total")
    done = status.get("done")
    if isinstance(total, int) and not isinstance(total, bool) and total > 0 and done == total:
        return True
    return False


def _is_success(resp: Any) -> bool:
    """把 scaffold_to 的返回统一判成功（bool 或 {"success": ...}）。"""
    if isinstance(resp, bool):
        return resp
    if isinstance(resp, dict):
        return bool(resp.get("success"))
    return False


# ────────────────────────────── 协调器 ──────────────────────────────

class ProjectionBuildCoordinator3D:
    """投影建造 2.0 的 3D 分层协调器（单 bot）。"""

    def __init__(
        self,
        client: Any,
        targets: list[dict],
        range_: Optional[int] = None,
        config: Optional[dict] = None,
        allow_scaffold: Optional[bool] = None,
        dwell_ms: int = 8000,
        stall_ms: int = 1500,
        poll_ms: int = 250,
        max_passes: int = 3,
        settle_ms: int = 400,
        move_timeout_ms: int = 8000,
        scaffold_timeout_ms: int = 30000,
        max_scaffold_rounds: int = 6,
        sleep: Optional[Callable[[float], Awaitable[None]]] = None,
        on_progress: Optional[Callable] = None,
    ) -> None:
        # 兼容 `ProjectionBuildCoordinator3D(client, targets, config_dict)` 这种写法
        if isinstance(range_, dict) and config is None:
            config = range_
            range_ = None
        self.client = client
        self.config: dict = dict(config or {})
        # 归一化目标（x/y/z int、block 去命名空间、state value 全 str）；不改入参
        self.targets: list[dict] = normalize_targets(targets or [])

        cfg_range = self.config.get("range", 4)
        self.range: int = max(1, int(range_ if range_ is not None else (cfg_range or 4)))
        if allow_scaffold is None:
            allow_scaffold = self.config.get(
                "allow_scaffold", self.config.get("allowScaffold", False))
        self.allow_scaffold: bool = bool(allow_scaffold)

        self.dwell_ms = int(dwell_ms)
        self.stall_ms = int(stall_ms)
        self.poll_ms = max(50, int(poll_ms))
        self.max_passes = max(1, int(max_passes))
        self.settle_ms = int(settle_ms)
        self.move_timeout_ms = int(move_timeout_ms)
        self.scaffold_timeout_ms = int(scaffold_timeout_ms)
        self.max_scaffold_rounds = max(1, int(max_scaffold_rounds))
        self._sleep = sleep or (lambda s: asyncio.sleep(s))
        self._on_progress = on_progress

        # 运行统计
        self.visited_anchors = 0
        self.scaffold_attempts = 0
        self.scaffold_successes = 0

    # ───────────────────────── 状态 / 事件 ─────────────────────────

    async def _status(self) -> dict:
        try:
            r = await self.client.printer_status()
        except Exception as exc:  # noqa: BLE001 - 状态读失败按未知处理
            logger.debug("printer_status 异常: %s", exc)
            return {}
        return _unwrap_status(r)

    async def _emit(self, cb: Optional[Callable], event: dict) -> None:
        """回调 on_progress（同步/异步都可以；回调失败不影响主流程）。"""
        if cb is None:
            return
        try:
            r = cb(event)
            if inspect.isawaitable(r):
                await r
        except Exception:  # noqa: BLE001
            logger.debug("on_progress 回调异常（忽略）", exc_info=True)

    # ───────────────────────── 锚点规划（复用 PrinterCoordinator） ─────────────────────────

    def _make_planner(self, layer: list[dict]) -> PrinterCoordinator:
        """给一层建一个 PrinterCoordinator 实例，只用它的 plan_anchors()。"""
        return PrinterCoordinator(
            self.client,
            [dict(t) for t in layer],
            range_=self.range,
            dwell_ms=self.dwell_ms,
            stall_ms=self.stall_ms,
            poll_ms=self.poll_ms,
            max_passes=self.max_passes,
            settle_ms=self.settle_ms,
            sleep=self._sleep,
        )

    async def _plan(self, layer: list[dict]):
        planner = self._make_planner(layer)
        anchors, unreachable = await planner.plan_anchors()
        return planner, anchors, unreachable

    # ───────────────────────── 脚手架（allow_scaffold） ─────────────────────────

    @staticmethod
    def _candidate_stand_points(target: dict) -> list[tuple[int, int, int]]:
        """给一个 unreachable 目标生成「候选站立点」（目标周围 dy∈[0,1]）。

        顺序：先同层（dy=0）的 4 向/斜角邻格，再上一层（dy=1）的邻格与正上方。
        候选点是不是可站立由 scaffold_to 去搭建；调用方还需排除「目标格本身」。
        """
        tx, ty, tz = target["x"], target["y"], target["z"]
        ring = [(1, 0), (-1, 0), (0, 1), (0, -1),
                (1, 1), (1, -1), (-1, 1), (-1, -1)]
        pts: list[tuple[int, int, int]] = []
        for dy in (0, 1):
            for dx, dz in ring:
                pts.append((tx + dx, ty + dy, tz + dz))
        # 正上方（站在目标格上方）放最后
        pts.append((tx, ty + 1, tz))
        return pts

    async def _try_scaffold(
        self,
        layer: list[dict],
        unreachable: list[dict],
        tried: set,
    ) -> bool:
        """对 unreachable 目标逐个试候选站立点：``scaffold_to`` 成功即返回 True。"""
        target_keys = {(t["x"], t["y"], t["z"]) for t in layer}
        for t in unreachable:
            for cx, cy, cz in self._candidate_stand_points(t):
                key = (cx, cy, cz)
                if key in target_keys or key in tried:
                    continue  # 不能站在要放的目标格里；试过的点不重复试
                tried.add(key)
                self.scaffold_attempts += 1
                try:
                    res = await self.client.scaffold_to(
                        cx, cy, cz, timeout_ms=self.scaffold_timeout_ms)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("scaffold_to(%s,%s,%s) 异常: %s", cx, cy, cz, exc)
                    continue
                if _is_success(res):
                    self.scaffold_successes += 1
                    logger.info("scaffold_to(%s,%s,%s) 成功，重试该层锚点规划", cx, cy, cz)
                    return True
        return False

    # ───────────────────────── 锚点走位 + 等层完成 ─────────────────────────

    async def _dwell(self) -> None:
        """在某锚点驻留：等引擎把范围内目标放完（remaining 不再下降则提前离开）。"""
        if self.dwell_ms <= 0:
            return
        await self._sleep(self.settle_ms / 1000.0)
        elapsed = 0
        last_remaining = None
        stall = 0
        while elapsed < self.dwell_ms:
            st = await self._status()
            if _is_complete(st):
                return
            remaining = st.get("remaining")
            if isinstance(remaining, int) and not isinstance(remaining, bool):
                if last_remaining is not None and remaining >= last_remaining:
                    stall += self.poll_ms
                    if stall >= self.stall_ms:
                        return
                else:
                    stall = 0
                last_remaining = remaining
            await self._sleep(self.poll_ms / 1000.0)
            elapsed += self.poll_ms

    async def _visit_anchors(self, anchors: list) -> bool:
        """依次 move_to 到锚点 → dwell（可用 max_passes 多轮兜底），返回该层是否完成。"""
        for _pass in range(self.max_passes):
            for anchor in anchors:
                st = await self._status()
                if _is_complete(st):
                    return True
                try:
                    await self.client.move_to(
                        anchor.x, anchor.y, anchor.z,
                        max_offset=0, timeout_ms=self.move_timeout_ms)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("move_to 锚点(%s,%s,%s) 失败: %s",
                                 anchor.x, anchor.y, anchor.z, exc)
                self.visited_anchors += 1
                await self._dwell()
                st = await self._status()
                if _is_complete(st):
                    return True
        return _is_complete(await self._status())

    # ───────────────────────── 单层执行 ─────────────────────────

    async def _run_layer(self, y: int, layer: list[dict], report: Coordinator3DReport,
                          cb: Optional[Callable]) -> bool:
        """跑一层：load → start → 规划 → (scaffold) → 锚点走位 → 判完成。"""
        payload = [dict(t) for t in layer]
        cfg = dict(self.config)
        # 任务级 config 用 snake_case（stair_facing_mode），引擎选项用 camelCase（stairFacingMode）。
        # 这里做一次桥接：让「第一版默认 stair_facing_mode=stand」真正传到 printer_engine
        # （不然引擎的 DEFAULT_OPTIONS.stairFacingMode='none'，楼梯朝向不会精确控制）。
        if "stair_facing_mode" in cfg and "stairFacingMode" not in cfg:
            cfg["stairFacingMode"] = cfg["stair_facing_mode"]

        # 1) 逐层替换引擎 job：begin=True 开新 job；commit=True 立即生效
        try:
            load_res = await self.client.printer_load_job(
                targets=payload, begin=True, append=False, commit=True, config=cfg)
        except Exception as exc:  # noqa: BLE001
            report.note = f"第 {y} 层 printer_load_job 异常: {exc}"
            logger.warning("projection_build: 第 %s 层 printer_load_job 异常: %s", y, exc)
            return False
        if isinstance(load_res, dict) and load_res.get("success") is False:
            report.note = f"第 {y} 层 printer_load_job 失败: {load_res}"
            return False

        try:
            start_res = await self.client.printer_start(config=cfg)
        except Exception as exc:  # noqa: BLE001
            report.note = f"第 {y} 层 printer_start 异常: {exc}"
            logger.warning("projection_build: 第 %s 层 printer_start 异常: %s", y, exc)
            return False
        if isinstance(start_res, dict) and start_res.get("success") is False:
            report.note = f"第 {y} 层 printer_start 失败: {start_res}"
            return False

        # 2) 锚点规划（复用 PrinterCoordinator.plan_anchors）
        planner, anchors, unreachable = await self._plan(layer)

        # 3) allow_scaffold=True：对 unreachable 目标 scaffold_to 后重试规划
        if unreachable and self.allow_scaffold:
            tried: set = set()
            for _round in range(self.max_scaffold_rounds):
                if not unreachable:
                    break
                got = await self._try_scaffold(layer, unreachable, tried)
                if not got:
                    break
                planner, anchors, unreachable = await self._plan(layer)

        # 4) 仍未可达 → 记进报告
        for t in unreachable:
            report.unreachable.append({"x": t["x"], "y": t["y"], "z": t["z"]})
        if unreachable:
            logger.warning("projection_build: 第 %s 层有 %s 个目标无法被锚点覆盖",
                           y, len(unreachable))

        # 5) 锚点走位 → 等引擎把这一层放完
        if anchors:
            ok = await self._visit_anchors(anchors)
        else:
            ok = _is_complete(await self._status())
        return bool(ok)

    # ───────────────────────── 主流程 ─────────────────────────

    async def run(self, on_progress: Optional[Callable] = None) -> Coordinator3DReport:
        """按 y 升序逐层执行，返回 Coordinator3DReport。"""
        cb = on_progress if on_progress is not None else self._on_progress
        layers = split_into_layers(self.targets)
        report = Coordinator3DReport(total=len(self.targets))
        report.layers = [{"y": y, "count": len(layer), "done": False} for y, layer in layers]

        if not self.targets:
            report.completed = True
            report.note = "无目标"
            await self._emit(cb, {"type": "completed", "completed": True,
                                  "note": report.note})
            return report

        completed_all = True
        for idx, (y, layer) in enumerate(layers):
            await self._emit(cb, {"type": "layer_start", "index": idx,
                                  "y": y, "count": len(layer)})
            ok = await self._run_layer(y, layer, report, cb)
            report.layers[idx]["done"] = bool(ok)
            await self._emit(cb, {"type": "layer_done", "index": idx, "y": y,
                                  "count": len(layer), "done": bool(ok)})
            if not ok:
                completed_all = False
                if not report.note:
                    report.note = (
                        f"第 {y} 层未完成（unreachable={len(report.unreachable)}）"
                    )
                break

        report.completed = completed_all
        if completed_all:
            report.note = f"全部 {len(layers)} 层完成（共 {len(self.targets)} 块）"
        report.visited_anchors = self.visited_anchors
        report.scaffold_attempts = self.scaffold_attempts
        report.scaffold_successes = self.scaffold_successes
        await self._emit(cb, {"type": "completed", "completed": report.completed,
                              "note": report.note,
                              "unreachable": list(report.unreachable)})
        return report


__all__ = ["ProjectionBuildCoordinator3D", "Coordinator3DReport"]
