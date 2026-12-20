"""region_planner.py — 地图画「按区块小区分批建造 + 每区批量补货」的纯规划层。

背景（需求 A）：
  单 bot 生存建大地图画时，旧路径是「最近单目标贪心爬行 + 每色见底即往返补货」。
  16 色同时消耗时，任一色见底就触发一次完整补货往返（save→仓库→开箱→return），
  一趟只取 1 组(64)，导致补货次数爆炸、有效速率掉到 0.6~2.4 块/s。

本模块只做「纯计算」，不碰网络/引擎，便于单测：
  - ``plan_regions``：把世界坐标 targets 切成 ``region_size×region_size`` 的小区，
    按蛇形顺序（相邻区共享边，减少跨区移动）排列；每个小区预算 ``need={颜色: 块数}``。
  - ``partition_batches``：把一个小区的 need 按「背包槽位预算」拆成若干批
    （每色至少占 1 槽，1 槽=1 组=64 块）。默认 S=32 时一区 ≤23 槽（≤36 槽背包），
    单批即可；若用户把小区调到 5 区块≈80（6400 块/区），自动拆成 2~3 批分别取，绝不硬塞。
  - ``snake_order_targets``：小区内目标的 boustrophedon（蛇形/逐行）顺序，
    供协调器按行推进「边走边放」，替代最近单目标跳来跳去。

坐标口径：targets 里的 x/y/z 是**世界坐标**（bridge.build_targets 已是世界坐标）；
小区切分也按世界坐标切（相邻区天然拼接，不依赖投影相对坐标/原点）。
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Optional

from vmtools_next.core import dispatch_contract as _dc
from vmtools_next.core.dispatch_contract import Band

STACK_SIZE = 64
# 背包主背包可用槽位（36×64）；留 4~6 槽给手持/工具/食物等非方块物品。
DEFAULT_SLOT_BUDGET = 30
DEFAULT_REGION_SIZE = 32


def normalize_item(item_id: object) -> str:
    """去 minecraft: 前缀 + 去 [state] 后缀（与 RestockPlanner.normalize 一致）。"""
    s = str(item_id or "").strip()
    s = s.split("[", 1)[0].strip()
    if s.startswith("minecraft:"):
        s = s[len("minecraft:"):]
    return s


def slots_for_count(count: int, stack: int = STACK_SIZE) -> int:
    """一个颜色 ``count`` 块占多少槽（每槽 stack 块，至少 1 槽）。"""
    try:
        count = int(count)
    except (TypeError, ValueError):
        count = 0
    if count <= 0:
        return 0
    stack = max(1, int(stack))
    return int(math.ceil(count / stack))


def slots_for_need(need: dict, stack: int = STACK_SIZE) -> int:
    """一个 need 字典（颜色→块数）总共占多少槽。"""
    return sum(slots_for_count(v, stack) for v in (need or {}).values() if int(v or 0) > 0)


@dataclass
class Region:
    """一个建造小区（世界坐标闭区间 [x0,x1]×[z0,z1]）。"""

    index: int
    ix: int
    iz: int
    x0: int
    x1: int
    z0: int
    z1: int
    targets: list = field(default_factory=list)
    need: dict = field(default_factory=dict)          # 归一化颜色 -> 块数
    slots: int = 0                                     # need 占用的背包槽数
    batches: list = field(default_factory=list)        # 按槽位预算拆分后的 [{颜色:块数}]
    # 条带切片规划可选元数据（正方形分区保持默认值，零影响）
    walk_axis: str = ""                                # "x" / "z" / ""
    band_axis: str = ""                                # "z" / "x" / ""
    direction: int = 1                                 # +1 沿行走轴正向，-1 反向
    band_center: Optional[int] = None                  # 条带中线坐标（沿 band_axis）

    @property
    def blocks(self) -> int:
        return len(self.targets)

    def label(self) -> str:
        if self.walk_axis in ("x", "z"):
            arrow = "+" if self.direction >= 0 else "-"
            return (f"带#{self.index}({self.ix},{self.iz},沿{self.walk_axis}{arrow}) "
                    f"x{self.x0}-{self.x1} z{self.z0}-{self.z1} {self.blocks}块/{self.slots}槽")
        return f"区#{self.index}({self.ix},{self.iz}) x{self.x0}-{self.x1} z{self.z0}-{self.z1} {self.blocks}块/{self.slots}槽"


def _region_need(targets: Iterable[dict]) -> dict:
    c: Counter = Counter()
    for t in targets:
        item = normalize_item(t.get("item") or t.get("block") or "")
        if item and item != "air":
            c[item] += 1
    return dict(c)


def partition_batches(need: dict, slot_budget: int = DEFAULT_SLOT_BUDGET,
                      stack: int = STACK_SIZE) -> list[dict]:
    """把 need（颜色→块数）按背包槽位预算拆成若干批（每批本身可一次装下）。

    规则：
      - 单色超过 ``slot_budget`` 槽 → 跨批拆分（先填满当前批的剩余预算，剩余进下一批）；
      - 其余按块数从大到小贪心装批，装不下就开新批；
      - 返回顺序对「先取大色」友好（大色优先，减少后续缺料等待）。
    边界：need 为空 → 返回 []（无需补货）。
    """
    slot_budget = max(1, int(slot_budget))
    stack = max(1, int(stack))
    items = [(k, int(v)) for k, v in (need or {}).items() if int(v or 0) > 0]
    items.sort(key=lambda kv: (-kv[1], kv[0]))
    batches: list[dict] = []
    cur: dict = {}
    cur_slots = 0

    def _close():
        nonlocal cur, cur_slots
        if cur:
            batches.append(cur)
        cur = {}
        cur_slots = 0

    for color, count in items:
        remaining = count
        while remaining > 0:
            free_slots = slot_budget - cur_slots
            if free_slots <= 0:
                _close()
                free_slots = slot_budget
            # 本批最多还能装多少块（受剩余预算槽位限制）
            can_take = free_slots * stack
            take = min(remaining, can_take)
            cur[color] = cur.get(color, 0) + take
            cur_slots += slots_for_count(take, stack)
            remaining -= take
            if cur_slots >= slot_budget:
                _close()
    _close()
    return batches


def _snake_grid_indices(nx: int, nz: int) -> list[tuple[int, int]]:
    """小区网格的蛇形顺序（行 iz 递增，偶数行 ix 正序、奇数行倒序）。"""
    out: list[tuple[int, int]] = []
    for iz in range(nz):
        xs = range(nx) if iz % 2 == 0 else range(nx - 1, -1, -1)
        for ix in xs:
            out.append((ix, iz))
    return out


def snake_order_targets(targets: Iterable[dict]) -> list[dict]:
    """小区内 boustrophedon 顺序：按 z 分行，偶数行 x 升序、奇数行 x 降序。

    这样 bot 沿一行推进到行末后，下一行从同侧折返（蛇形），减少来回空驶。
    同行内再按 x 稳定排序；同一 (x,z) 保持稳定。
    """
    rows: dict = {}
    for t in targets:
        rows.setdefault(int(t["z"]), []).append(t)
    out: list[dict] = []
    for ri, z in enumerate(sorted(rows.keys())):
        row = sorted(rows[z], key=lambda t: int(t["x"]), reverse=(ri % 2 == 1))
        out.extend(row)
    return out


def plan_regions(
    targets: list[dict],
    region_size: int = DEFAULT_REGION_SIZE,
    slot_budget: int = DEFAULT_SLOT_BUDGET,
    stack: int = STACK_SIZE,
) -> list[Region]:
    """把世界坐标 targets 切成小区，返回蛇形顺序的 Region 列表。

    - ``region_size`` 是小区每边跨度（世界方块数），默认 32（一区≤1024 块，单趟可装）；
    - 每个 Region 预先算好 ``need`` / ``slots`` / ``batches``；
    - 空小区（无目标）跳过。
    """
    ts = [t for t in (targets or []) if "x" in t and "z" in t]
    if not ts:
        return []
    region_size = max(1, int(region_size))
    xs = [int(t["x"]) for t in ts]
    zs = [int(t["z"]) for t in ts]
    minx, maxx = min(xs), max(xs)
    minz, maxz = min(zs), max(zs)
    nx = (maxx - minx) // region_size + 1
    nz = (maxz - minz) // region_size + 1

    # 先按小区分桶
    buckets: dict[tuple[int, int], list] = {}
    for t in ts:
        ix = (int(t["x"]) - minx) // region_size
        iz = (int(t["z"]) - minz) // region_size
        buckets.setdefault((ix, iz), []).append(t)

    regions: list[Region] = []
    for index, (ix, iz) in enumerate(_snake_grid_indices(nx, nz)):
        bucket = buckets.get((ix, iz))
        if not bucket:
            continue
        x0 = minx + ix * region_size
        x1 = min(maxx, x0 + region_size - 1)
        z0 = minz + iz * region_size
        z1 = min(maxz, z0 + region_size - 1)
        need = _region_need(bucket)
        slots = slots_for_need(need, stack)
        batches = partition_batches(need, slot_budget, stack)
        regions.append(Region(
            index=len(regions), ix=ix, iz=iz, x0=x0, x1=x1, z0=z0, z1=z1,
            targets=list(bucket), need=need, slots=slots, batches=batches,
        ))
    return regions


def region_size_for_capacity(
    targets: list[dict],
    target_region_size: int = DEFAULT_REGION_SIZE,
    slot_budget: int = DEFAULT_SLOT_BUDGET,
    stack: int = STACK_SIZE,
) -> tuple[int, str]:
    """按「单区 need 能一次装下」自适应选小区尺寸。

    从 ``target_region_size`` 起，若按该尺寸切出的任一区 ``slots > slot_budget``，
    则逐步缩小小区（32→28→24→20→16），直到所有区都能一次装下或到下限 16。
    返回 (实际尺寸, 说明文案)。用于报告「为何 32 而非 5 区块(=80)」的解释。

    说明：5 个区块≈80 方块/区 → 6400 块/区，远超 36 槽×64=2304 块单趟上限，
    必然拆多批；本函数会据实收缩或交由 partition_batches 拆批。
    """
    ts = [t for t in (targets or []) if "x" in t and "z" in t]
    if not ts:
        return max(16, int(target_region_size)), "无目标，沿用目标尺寸"
    requested = max(16, int(target_region_size))
    for size in (requested, 28, 24, 20, 16):
        if size > requested:
            continue
        regions = plan_regions(ts, region_size=size, slot_budget=slot_budget, stack=stack)
        worst = max((r.slots for r in regions), default=0)
        if worst <= slot_budget:
            if size == requested:
                return size, f"S={size}: 最大单区 {worst} 槽 ≤ 预算 {slot_budget}，一区一趟可装下"
            return size, f"目标 S={requested} 单区最多超预算，收缩到 S={size}（最大 {worst} 槽 ≤ {slot_budget}）"
    # 到 16 仍超预算（极端密集多色）→ 交给 partition_batches 拆批
    regions = plan_regions(ts, region_size=16, slot_budget=slot_budget, stack=stack)
    worst = max((r.slots for r in regions), default=0)
    return 16, f"S=16 仍有区 {worst} 槽 > {slot_budget}，将按 partition_batches 分多批取"


# ──────────────────────────────────────────────────────────────────────────
# S 型带状扫描（需求模块 1.1）：X/Z 水平面，严禁用 Y 轴
#   带中心 = minX+R, minX+R+step, …（step 默认 2R+1，可配 2R 留 1 格重叠）
#   奇带沿 +Z、偶带沿 -Z 往返（boustrophedon），最大化复用打印半径、减少折返。
# 实现委托给 dispatch_contract（唯一契约），本模块只做便捷封装 + 供引擎/协调器复用。
# ──────────────────────────────────────────────────────────────────────────
def plan_bands(
    targets: Iterable[dict],
    radius: int = _dc.DEFAULT_PRINT_RADIUS,
    step: Optional[int] = None,
    margin: int = 0,
) -> list[Band]:
    """把世界坐标 targets 规划成 S 型扫描带（薄封装 dispatch_contract.plan_bands）。

    默认 ``radius=4``（打印机有效半径 R）、``step=None`` → ``2R+1``。
    显式传 ``step=2R`` 可留 1 格重叠，补偿垂直眼高带来的 Reach 衰减。
    """
    return _dc.plan_bands(targets, radius=radius, step=step, margin=margin)


def band_order_targets(
    targets: Iterable[dict],
    radius: int = _dc.DEFAULT_PRINT_RADIUS,
    step: Optional[int] = None,
    margin: int = 0,
) -> list[dict]:
    """按 S 型带对 targets 排序（带间按 index 升序；奇带 z 升序、偶带 z 降序）。

    - 仅用 X/Z 水平面坐标，**绝不使用 Y 轴**做分区/穿行；
    - 一条带 = X 方向 [x_center-R, x_center+R]；带内沿 Z 往返；
    - 不属于任何带（理论上不会发生）的残留目标追加在末尾，保证不丢目标。
    """
    ts = [t for t in (targets or []) if "x" in t and "z" in t]
    if not ts:
        return []
    bands = plan_bands(ts, radius=radius, step=step, margin=margin)
    if not bands:
        return list(ts)
    buckets: dict[int, list[dict]] = {b.index: [] for b in bands}
    leftover: list[dict] = []
    for t in ts:
        b = _dc.band_for_x(int(t["x"]), bands)
        if b is None:
            leftover.append(t)
        else:
            buckets[b.index].append(t)
    out: list[dict] = []
    for b in bands:
        lst = buckets.get(b.index) or []
        # 带内：奇带(z 升序) / 偶带(z 降序) 往返，同 z 按 x 升序
        lst.sort(key=lambda t: (int(t["z"]) * b.direction, int(t["x"])))
        out.extend(lst)
    out.extend(leftover)
    return out


def bands_status(bands: list[Band]) -> list[dict]:
    """把 Band 列表转成可 JSON 序列化的状态（供 live_progress / 前端 2D 高亮）。"""
    return [
        {"index": b.index, "x0": b.x0, "x1": b.x1, "z0": b.z0, "z1": b.z1,
         "direction": b.direction}
        for b in (bands or [])
    ]


def band_bounds_at(x: float, bands: list[Band]) -> Optional[tuple[int, int, int, int]]:
    """返回给定世界 x 所属扫描带的包围盒 (x0,z0,x1,z1)；不在任何带内 → None。"""
    b = _dc.band_for_x(int(round(float(x))), bands or [])
    return b.bounds() if b is not None else None


# ──────────────────────────────────────────────────────────────────────────
# 长条带切片规划（宽度对齐打印机覆盖宽 + 长度按背包容量切段 + S 型往返）
#   解决 16×16/32×32 正方形小区「带宽不对齐、区内兜圈、频繁复位切换」的效率问题：
#     - 短轴按 band_width（如 R=4 取 8 留物理半格重叠，或取 9 满宽）严格互斥分带；
#     - 长轴按 segment_length（默认 64，一趟背包通常刚好一次装下）分段；
#     - 偶数带沿行走轴正向推进、奇数带从末端直接反向折返（零跨图空跑）。
# ──────────────────────────────────────────────────────────────────────────
DEFAULT_STRIP_BAND_WIDTH = 8      # R=4（物理 9 格）时逻辑带宽 8 格，兼顾覆盖与防边角漏块
DEFAULT_STRIP_SEGMENT_LEN = 64    # 默认段长 64 格（8×64=512 块，通常一趟背包轻松装下）


def resolve_strip_axes(min_x: int, max_x: int, min_z: int, max_z: int,
                       walk_axis: str = "auto") -> tuple[str, str]:
    """决定 (band_axis, walk_axis)：默认选较长边作行走轴，转弯/折返最少。"""
    wa = str(walk_axis or "auto").strip().lower()
    if wa == "x":
        return "z", "x"
    if wa == "z":
        return "x", "z"
    span_x = int(max_x) - int(min_x)
    span_z = int(max_z) - int(min_z)
    # 较长边作为行走轴；相等时默认沿 X 行走、沿 Z 分带
    return ("z", "x") if span_x >= span_z else ("x", "z")


def _strip_snake_indices(n_band: int, n_seg: int) -> list[tuple[int, int, int]]:
    """条带网格的 S 型顺序：返回 [(band_idx, seg_idx, direction)]。"""
    out: list[tuple[int, int, int]] = []
    for ib in range(n_band):
        direction = 1 if ib % 2 == 0 else -1
        segs = range(n_seg) if direction > 0 else range(n_seg - 1, -1, -1)
        for iseg in segs:
            out.append((ib, iseg, direction))
    return out


def plan_strip_regions(
    targets: list[dict],
    band_width: int = DEFAULT_STRIP_BAND_WIDTH,
    segment_length: int = DEFAULT_STRIP_SEGMENT_LEN,
    walk_axis: str = "auto",
    slot_budget: int = DEFAULT_SLOT_BUDGET,
    stack: int = STACK_SIZE,
) -> list[Region]:
    """把世界坐标 targets 切成「宽度=band_width × 长度=segment_length」的 S 型长条带段。

    保证：
      - 严格互斥划分：每个 target 只归属唯一一个 Region（sum(blocks) == len(targets)）；
      - 偶数条带正向、奇数条带反向，相邻段首尾相接，bot 沿中线直走不转圈；
      - 每段预计算 need / slots / batches，供补货按段批量取料；
      - 若 band_width=8 且打印机半径 R=4（物理覆盖 9 格），每条带两侧天然有余量，大幅降低漏边角。
    """
    ts = [t for t in (targets or []) if "x" in t and "z" in t]
    if not ts:
        return []
    bw = max(1, int(band_width))
    sl = max(1, int(segment_length))
    xs = [int(t["x"]) for t in ts]
    zs = [int(t["z"]) for t in ts]
    minx, maxx = min(xs), max(xs)
    minz, maxz = min(zs), max(zs)
    b_axis, w_axis = resolve_strip_axes(minx, maxx, minz, maxz, walk_axis)

    b_min, b_max = (minx, maxx) if b_axis == "x" else (minz, maxz)
    w_min, w_max = (minx, maxx) if w_axis == "x" else (minz, maxz)
    n_band = (b_max - b_min) // bw + 1
    n_seg = (w_max - w_min) // sl + 1

    buckets: dict[tuple[int, int], list] = {}
    for t in ts:
        bc = int(t["x"]) if b_axis == "x" else int(t["z"])
        wc = int(t["x"]) if w_axis == "x" else int(t["z"])
        ib = (bc - b_min) // bw
        iseg = (wc - w_min) // sl
        buckets.setdefault((ib, iseg), []).append(t)

    regions: list[Region] = []
    for ib, iseg, direction in _strip_snake_indices(n_band, n_seg):
        bucket = buckets.get((ib, iseg))
        if not bucket:
            continue
        b0 = b_min + ib * bw
        b1 = min(b_max, b0 + bw - 1)
        w0 = w_min + iseg * sl
        w1 = min(w_max, w0 + sl - 1)
        if b_axis == "x":
            x0, x1, z0, z1 = b0, b1, w0, w1
            ix, iz = ib, iseg
        else:
            x0, x1, z0, z1 = w0, w1, b0, b1
            ix, iz = iseg, ib
        b_center = (b0 + b1) // 2
        need = _region_need(bucket)
        slots = slots_for_need(need, stack)
        batches = partition_batches(need, slot_budget, stack)
        regions.append(Region(
            index=len(regions), ix=ix, iz=iz, x0=x0, x1=x1, z0=z0, z1=z1,
            targets=list(bucket), need=need, slots=slots, batches=batches,
            walk_axis=w_axis, band_axis=b_axis, direction=direction, band_center=b_center,
        ))
    return regions

