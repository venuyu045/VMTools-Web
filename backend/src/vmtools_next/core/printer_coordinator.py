"""printer_coordinator.py — mf 打印机「连续建造」协调器。

职责分工：
  - Node 侧 printer_engine：负责「站位半径内」的高速扫描+放置+校验（in-process，已实现并测试）。
  - 本协调器（Python）：负责「把 bot 挪到一组锚点」，使每个目标格都至少有一次落入某个锚点的
    放置半径内，从而覆盖整栋/整片建造；在每个锚点等待引擎把它范围内的目标放完，再挪下一个。

重要边界（诚实声明，见方案文档“盲区”）：
  - 本协调器**不做桥接/搭路/边放边踩**，也不做死亡复位。它要求每个目标附近存在「可站立地面/
    邻格」的锚点（例如：建造面是墙/立面、平台边缘、地面上的立体结构、或已有脚手架）。
  - 对「整片实心平面且四周无立足点」的极端情形，规划会把这些目标标为 `unreachable`（需先铺
    连接条/脚手架），此时应由地图画的列式引擎（core/map_art）处理，而不是硬挪。
  - 真实服务器上还要配合服务端交互距离、反作弊、Via 协议等，需实机调参验证。

设计成「依赖注入」的形式（传入一个 duck-typed client），以便用假 bot 做确定性单测：
  client 需提供（async）：
    - move_to(x, y, z, max_offset=?, timeout_ms=?)
    - get_world_block_at(x, y, z) -> {success, exists, name, ...}
    - printer_status() -> {success, status: {state, total, done, remaining, failed, ...}}
    - get_player_state() -> {success, location: {x,y,z}, ...}（可选）
"""
from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger("vmtools.printer_coordinator")

AIR_LIKE = {"air", "void_air", "cave_air", "air_gap"}


def _norm(name: Any) -> str:
    s = str(name or "air").strip().lower()
    if s.startswith("minecraft:"):
        s = s[len("minecraft:"):]
    return s


def _is_air_like(name: Any) -> bool:
    n = _norm(name)
    return (not n) or n in AIR_LIKE


def _is_liquid(name: Any) -> bool:
    n = _norm(name)
    return "water" in n or "lava" in n or n == "bubble_column"


def _is_passable_for_stand(name: Any) -> bool:
    n = _norm(name)
    if _is_air_like(n):
        return True
    # 常见非固体/可穿过方块（站立时视为可站，放置时会被覆盖）
    return n in {
        "short_grass", "tall_grass", "fern", "dead_bush", "snow", "vine",
        "torch", "wall_torch", "fire", "ladder", "seagrass", "kelp",
    } or n.endswith("_carpet")


def _is_solid(name: Any) -> bool:
    n = _norm(name)
    if _is_air_like(n) or _is_liquid(n):
        return False
    return True


@dataclass
class Anchor:
    x: int
    y: int
    z: int
    covers: list = field(default_factory=list)  # 覆盖的目标 index 列表


@dataclass
class CoordinatorReport:
    total: int = 0
    planned_anchors: int = 0
    visited_anchors: int = 0
    unreachable: list = field(default_factory=list)  # 无法被任何锚点覆盖的目标 (x,y,z)
    completed: bool = False
    final_status: dict = field(default_factory=dict)
    note: str = ""


class PrinterCoordinator:
    """把 bot 依次挪到覆盖锚点，驱动 printer_engine 连续建造。"""

    def __init__(
        self,
        client: Any,
        targets: list[dict],
        range_: int = 4,
        dwell_ms: int = 8000,
        stall_ms: int = 1500,
        poll_ms: int = 250,
        max_passes: int = 3,
        settle_ms: int = 400,
        sleep: Optional[Callable[[float], Awaitable[None]]] = None,
    ) -> None:
        self.client = client
        self.targets = [t for t in (targets or []) if isinstance(t, dict) and "x" in t and "y" in t and "z" in t]
        for t in self.targets:
            t["x"] = int(t["x"]); t["y"] = int(t["y"]); t["z"] = int(t["z"])
        self.range = max(1, int(range_))
        self.dwell_ms = int(dwell_ms)
        self.stall_ms = int(stall_ms)
        self.poll_ms = max(50, int(poll_ms))
        self.max_passes = max(1, int(max_passes))
        self.settle_ms = int(settle_ms)
        self._sleep = sleep or (lambda s: asyncio.sleep(s))
        self._world_cache: dict[tuple[int, int, int], str] = {}
        self._target_keys = {(t["x"], t["y"], t["z"]) for t in self.targets}

    # ───────────────────────── 世界读取（带缓存） ─────────────────────────
    async def _world(self, x: int, y: int, z: int) -> str:
        key = (x, y, z)
        if key in self._world_cache:
            return self._world_cache[key]
        name = "air"
        try:
            r = await self.client.get_world_block_at(x, y, z)
            if isinstance(r, dict):
                name = r.get("name") or ("air" if not r.get("exists", True) else "air")
        except Exception:
            name = "air"
        self._world_cache[key] = name
        return name

    async def _standable(self, x: int, y: int, z: int) -> bool:
        """(x,y,z)=脚所在格。要求：脚下实体、脚/头可站、且不是待放目标。"""
        if (x, y, z) in self._target_keys:
            return False  # 别站在要放方块的格上
        below = await self._world(x, y - 1, z)
        feet = await self._world(x, y, z)
        head = await self._world(x, y + 1, z)
        if not _is_solid(below):
            return False
        if not _is_passable_for_stand(feet) or not _is_passable_for_stand(head):
            return False
        return True

    def _dist(self, ax: int, ay: int, az: int, t: dict) -> float:
        return math.sqrt((ax + 0.5 - t["x"] - 0.5) ** 2 + (ay + 0.5 - t["y"] - 0.5) ** 2 + (az + 0.5 - t["z"] - 0.5) ** 2)

    # ───────────────────────── 锚点规划（贪心覆盖） ─────────────────────────
    async def plan_anchors(self) -> tuple[list[Anchor], list[dict]]:
        if not self.targets:
            return [], []
        xs = [t["x"] for t in self.targets]
        zs = [t["z"] for t in self.targets]
        ys = sorted({t["y"] for t in self.targets})
        min_x, max_x = min(xs), max(xs)
        min_z, max_z = min(zs), max(zs)
        step = max(2, self.range)  # 网格步长

        # 候选锚点的“脚所在 y”范围：目标最低层下方 1 格 ~ 最高层上方 1 格
        # （实际锚点会在 _find_stand_near 里 dy∈[-1,1] 内微调，故覆盖到地面层）
        y_levels = list(range(min(ys) - 1, max(ys) + 2))

        # 用 dict 去重：同坐标锚点合并覆盖集合
        cand_map: dict[tuple[int, int, int], set[int]] = {}
        for y in y_levels:
            cx = min_x
            while cx <= max_x:
                cz = min_z
                while cz <= max_z:
                    anchor = await self._find_stand_near(cx, y, cz, search=2)
                    if anchor is not None:
                        ax, ay, az = anchor
                        # 覆盖 = 所有在半径内的目标（不限同层；墙顶/多层也能被地面锚点覆盖）
                        covers = {i for i, t in enumerate(self.targets)
                                  if self._dist(ax, ay, az, t) <= self.range}
                        if covers:
                            cand_map.setdefault((ax, ay, az), set()).update(covers)
                    cz += step
                cx += step

        candidates: list[Anchor] = [Anchor(x, y, z, sorted(cs)) for (x, y, z), cs in cand_map.items()]

        # 贪心：每次选覆盖「未覆盖目标」最多的锚点
        uncovered = set(range(len(self.targets)))
        chosen: list[Anchor] = []
        # 先按封面数降序，提高效率
        candidates.sort(key=lambda a: len(a.covers), reverse=True)
        remaining_candidates = list(candidates)
        while uncovered and remaining_candidates:
            best_idx = -1
            best_gain = 0
            for idx, a in enumerate(remaining_candidates):
                gain = len([i for i in a.covers if i in uncovered])
                if gain > best_gain:
                    best_gain = gain
                    best_idx = idx
            if best_idx < 0:
                break
            chosen_anchor = remaining_candidates.pop(best_idx)
            gained = [i for i in chosen_anchor.covers if i in uncovered]
            for i in gained:
                uncovered.discard(i)
            chosen_anchor.covers = gained
            chosen.append(chosen_anchor)

        # 被选锚点按 (y, z, x) 排序，尽量自下而上、蛇形推进（减少来回）
        chosen.sort(key=lambda a: (a.y, a.z, a.x))
        unreachable = [self.targets[i] for i in uncovered]
        return chosen, unreachable

    async def _find_stand_near(self, cx: int, y: int, cz: int, search: int = 2):
        """在 (cx,y,cz) 附近（dy∈[-1,1]，dx,dz∈[-search,search]）找最近的、非目标的可站立格。"""
        best = None
        best_d = 1e9
        for dy in (0, -1, 1):
            for dx in range(-search, search + 1):
                for dz in range(-search, search + 1):
                    ax, ay, az = cx + dx, y + dy, cz + dz
                    if (ax, ay, az) in self._target_keys:
                        continue
                    if await self._standable(ax, ay, az):
                        d = dx * dx + dz * dz
                        if d < best_d:
                            best_d = d
                            best = (ax, ay, az)
        return best

    # ───────────────────────── 执行 ─────────────────────────
    async def _status(self) -> dict:
        try:
            r = await self.client.printer_status()
            if isinstance(r, dict):
                return r.get("status") or {}
        except Exception:
            pass
        return {}

    async def run(self) -> CoordinatorReport:
        rep = CoordinatorReport(total=len(self.targets))
        if not self.targets:
            rep.note = "无目标"
            rep.completed = True
            return rep

        anchors, unreachable = await self.plan_anchors()
        rep.planned_anchors = len(anchors)
        rep.unreachable = [{"x": t["x"], "y": t["y"], "z": t["z"]} for t in unreachable]
        if unreachable:
            logger.warning("printer_coordinator: %d 个目标无法被任何锚点覆盖（需脚手架/换方案）", len(unreachable))
        if not anchors:
            rep.note = "没有可用锚点（目标附近无可站立地面）"
            rep.completed = False
            rep.final_status = await self._status()
            return rep

        # 是否已完成（可能引擎已放完）
        st = await self._status()
        if st.get("state") == "completed" or (st.get("total") and st.get("remaining") == 0):
            rep.completed = True
            rep.final_status = st
            rep.note = "引擎已报告完成，无需移动"
            return rep

        for _pass in range(self.max_passes):
            for anchor in anchors:
                st = await self._status()
                if st.get("state") in ("completed",) or (st.get("total") and st.get("remaining") == 0):
                    rep.completed = True
                    rep.final_status = st
                    break
                # 挪到锚点
                try:
                    await self.client.move_to(anchor.x, anchor.y, anchor.z, max_offset=0, timeout_ms=8000)
                except Exception as exc:
                    logger.debug("move_to 锚点失败 (%s,%s,%s): %s", anchor.x, anchor.y, anchor.z, exc)
                rep.visited_anchors += 1
                await self._dwell()
            if rep.completed:
                break

        st = await self._status()
        rep.final_status = st
        rep.completed = bool(st.get("state") in ("completed",) or (st.get("total") and st.get("remaining") == 0))
        return rep

    async def _dwell(self) -> None:
        """在某锚点驻留：等引擎把范围内目标放完（remaining 不再下降则提前离开）。"""
        elapsed = 0
        await self._sleep(self.settle_ms / 1000.0)
        last_remaining = None
        stall = 0
        while elapsed < self.dwell_ms:
            st = await self._status()
            remaining = st.get("remaining")
            if st.get("state") == "completed" or (st.get("total") and remaining == 0):
                return
            if isinstance(remaining, int):
                if last_remaining is not None and remaining >= last_remaining:
                    stall += self.poll_ms
                    if stall >= self.stall_ms:
                        return  # 本锚点已无可进展，换下一个
                else:
                    stall = 0
                last_remaining = remaining
            await self._sleep(self.poll_ms / 1000.0)
            elapsed += self.poll_ms


def partition_targets_rectangular(targets: list[dict], n_workers: int, axis: str = "z") -> list[list[dict]]:
    """把目标按某个水平轴（默认 z）均分成 n 段，用于多 bot 分区并行建造。

    - 坐标不变（仍是世界坐标），只是切成 n 份子集；
    - 每段要喂给一个 bot 的 printer_load_job，各 bot 再各自跑协调器；
    - 返回长度恰好为 n 的列表（可能含空段，调用方跳过空段即可）。

    注意：多 bot 并行时务必让每个 bot 只负责自己那一段，且相邻段之间预留 1 格间隙
    （否则两个 bot 会在边界重复/争抢放置同一格）。这里只做“连续均分”，间隙由调用方
    通过先在目标集合上留白或按段扩边控制。
    """
    ts = [dict(t) for t in (targets or [])]
    n = max(1, int(n_workers))
    if n <= 1:
        return [ts]
    if not ts:
        return [[] for _ in range(n)]
    coords = [int(t[axis]) for t in ts]
    lo, hi = min(coords), max(coords)
    span = max(1, hi - lo + 1)
    buckets: list[list[dict]] = [[] for _ in range(n)]
    for t in ts:
        idx = int((int(t[axis]) - lo) * n / span)
        if idx >= n:
            idx = n - 1
        if idx < 0:
            idx = 0
        buckets[idx].append(t)
    return buckets

