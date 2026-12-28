"""stream_targets.py — 地图画「流式 targets」数据访问层（47 万块任务内存爆掉专项）。

一、要解决的问题
    ``map_art_printer_bridge.build_targets`` 会 ``db.query(MapArtBlockState).filter(...).all()``
    一次性把整张任务的全部 ``MapArtBlockState`` 读成 ORM 行，再拼成 ``list[dict]``。
    对生产任务 ``b8c16abb67c8``（单层 578×821，约 47 万非空目标块）而言：
      - ORM 行 + identity map 约数百 MB；
      - 拼出的 ``list[dict]`` 约 1GB 级别（每个 dict 6 个键 + Python 对象头）；
      - 协调器随后又把 targets 深拷贝一份，并再建 ``_target_keys``（47 万 tuple 的 set）
        与 ``_target_block_by_key``（47 万 entry 的 dict），三重叠加把 2GB 机器打穿。
    本模块提供「**只按区/分页读取、常驻内存与任务总块数无关**」的替代数据访问原语。

二、设计原则（与既有代码的契约）
   1. **精确等价**：流式产出的 target 多重集必须与 ``build_targets`` 完全一致
      （坐标、``block`` 名、``item``、``state`` 子集、air 过滤规则）。为此本模块
      **不复制**归一化/拆分/过滤逻辑，而是**惰性 import** bridge 的 ``_split_block_state`` /
      ``_norm`` / ``AIR_LIKE`` 与 litematica_parser 的 ``_block_state_to_item_id``，
      保证「单一事实来源」，从结构上杜绝两份实现漂移。
      （选择惰性 import 而非等价重写的理由：① 精确等价是硬要求，重写有漂移风险；
       ② 惰性 import 可避免「bridge 反过来 import 本模块」造成循环导入；
       ③ 首次调用后缓存模块引用，几乎无额外开销。配套有一致性测试兜底。）
   2. **分区规划与全量 ``region_planner.plan_regions`` 完全一致**：
      ``plan_regions_from_db`` 的区数、蛇形顺序、index 编号、每区边界
      (x0/x1/z0/z1)、need/slots/batches 全部与「先 build_targets 再 plan_regions」同构，
      从而断点续建按 index 记录/跳过不会错位。
   3. **常驻内存 O(区数) + O(单区)**，与总块数无关：规划阶段只做「流式扫描 + 计数」，
      运行阶段只加载当前区、用完即释放。
   4. **短会话、不持有 ORM 对象**：所有查询以列元组方式取数并即时转成普通 dict，
      避免 ``DetachedInstanceError``，也避免 ORM identity map 膨胀。
   5. **兼容旧路径**：提供 ``should_stream`` 门槛开关（on/off/auto），小任务仍可走
      ``build_targets`` 全量快速路径，零回归。

三、对外主要 API
   - ``count_rows(db, task_id)``：快速行数（COUNT(*)，供门槛判断，不读数据）。
   - ``count_targets(db, task_id)``：精确非空目标数（与 build_targets 口径一致，供 total）。
   - ``bounds(db, task_id)``：非空目标的三维包围盒 (minx,maxx,miny,maxy,minz,maxz)。
   - ``should_stream(db, task_id)``：依据开关/阈值判断是否走流式。
   - ``plan_regions_from_db(db, task_id, ...)``：轻量 Region 计划（targets 为空）。
   - ``iter_region_targets(db, task_id, reg)``：仅加载单区 targets。
   - ``iter_targets_stream(db, task_id, ...)``：全任务分页流式产出 targets 生成器。
   - ``RegionTargetLoader``：协调器用的「按区懒加载 + 用完释放」门面。

四、内存与性能说明
   - 规划阶段做两趟只读扫描（第一趟求 x/z 极值，第二趟按 (ix,iz) 计数 + need），
     每趟用主键 keyset 分页（``id > last ORDER BY id LIMIT batch``），内存恒定。
   - 运行阶段单区查询走 ``(task_id, x, z)`` 复合索引的 x 范围扫描；单区 16 列宽 →
     每区扫描约「16 列 × 任务 z 跨度」行，通常几毫秒，且分散在整个建造过程中，
     不是一次性启动开销。
   - 若未来要更快，可在数据库层加 ``(task_id, z, x)`` 复合索引或按 z 分桶预切临时表
     （见方案文档「遗留风险与后续优化」）。
"""
from __future__ import annotations

import asyncio
import os
from collections import Counter
from typing import Iterator, Optional

from vmtools_next.core.map_art.region_planner import (
    DEFAULT_REGION_SIZE,
    DEFAULT_SLOT_BUDGET,
    DEFAULT_STRIP_BAND_WIDTH,
    DEFAULT_STRIP_SEGMENT_LEN,
    STACK_SIZE,
    Region,
    _snake_grid_indices,
    _strip_snake_indices,
    normalize_item,
    partition_batches,
    resolve_strip_axes,
    slots_for_need,
)

# ───────────────────────────── 开关与常量 ─────────────────────────────
STREAM_MODE_ENV = "VMT_MAPART_STREAM_TARGETS"       # on / off / auto（默认 auto）
STREAM_THRESHOLD_ENV = "VMT_MAPART_STREAM_THRESHOLD"  # auto 模式下行数阈值（默认 20000）
STREAM_BATCH_ENV = "VMT_MAPART_STREAM_BATCH"        # 流式分页大小（默认 5000）

DEFAULT_STREAM_MODE = "auto"
# 20000 行：低于此值全量 build_targets 的 list[dict] 常驻内存可控（数 MB 级），
# 保留旧快速路径零回归；超过此值改走流式。经验值：16000 行≈15MB targets，
# 20000 行≈20MB，仍远低于 47 万行的 1GB，取 20000 作安全分界。
DEFAULT_STREAM_THRESHOLD = 20000
DEFAULT_BATCH_SIZE = 5000

# 惰性缓存（避免循环导入）
_BRIDGE = None
_ITEM_FN = None


def _bridge():
    """惰性 import 并缓存 map_art_printer_bridge 模块（避免循环导入）。"""
    global _BRIDGE
    if _BRIDGE is None:
        import vmtools_next.core.map_art_printer_bridge as _b
        _BRIDGE = _b
    return _BRIDGE


def _item_fn():
    """惰性 import 并缓存 ``_block_state_to_item_id``（避免重型模块顶层依赖）。"""
    global _ITEM_FN
    if _ITEM_FN is None:
        from vmtools_next.adapters.litematica.litematica_parser import (
            _block_state_to_item_id,
        )
        _ITEM_FN = _block_state_to_item_id
    return _ITEM_FN


def _model():
    """惰性取得 MapArtBlockState 模型类（不在模块顶层 import 数据层）。"""
    from vmtools_next.data.models.build_map_art import MapArtBlockState
    return MapArtBlockState


# ───────────────────────────── 环境开关读取 ─────────────────────────────
def stream_mode() -> str:
    """返回流式开关模式：``on`` / ``off`` / ``auto``（默认 auto，非法值按 auto）。"""
    raw = str(os.environ.get(STREAM_MODE_ENV, DEFAULT_STREAM_MODE) or "").strip().lower()
    if raw in ("1", "true", "yes", "on", "force", "always"):
        return "on"
    if raw in ("0", "false", "no", "off", "never", "disable", "disabled"):
        return "off"
    return "auto"


def stream_threshold() -> int:
    """auto 模式下的行数阈值（非法/非正数回退默认 20000）。"""
    try:
        v = int(os.environ.get(STREAM_THRESHOLD_ENV, DEFAULT_STREAM_THRESHOLD))
    except (TypeError, ValueError):
        return DEFAULT_STREAM_THRESHOLD
    return v if v > 0 else DEFAULT_STREAM_THRESHOLD


def stream_batch_size() -> int:
    """流式分页大小（非法/非正数回退默认 5000）。"""
    try:
        v = int(os.environ.get(STREAM_BATCH_ENV, DEFAULT_BATCH_SIZE))
    except (TypeError, ValueError):
        return DEFAULT_BATCH_SIZE
    return v if v > 0 else DEFAULT_BATCH_SIZE


# ───────────────────────────── 行 → target（与 build_targets 精确等价） ─────────────────────────────
def _is_air_expected(expected_block) -> bool:
    """判定某 ``expected_block`` 是否应被 build_targets 过滤（air 语义完全对齐）。

    对齐 ``build_targets`` 的三条件：``not name or _norm(name) in AIR_LIKE or name.endswith("air")``。
    """
    b = _bridge()
    name, _props = b._split_block_state(expected_block)
    if not name:
        return True
    if b._norm(name) in b.AIR_LIKE:
        return True
    if name.endswith("air"):
        return True
    return False


def _row_to_target(x, y, z, expected_block) -> Optional[dict]:
    """把一行 ``MapArtBlockState`` 的列值转成一个 printer target dict；air 行返回 None。

    与 ``build_targets`` 的单行处理**逐字对齐**：
      - ``name, props = _split_block_state(expected_block)``；
      - air 过滤：``not name or _norm(name) in AIR_LIKE or name.endswith("air")``；
      - ``item = _block_state_to_item_id(expected_block)``（异常回退 name）；
      - 生成 ``{"x","y","z","block","item"}``，有 props 时补 ``"state"``。
    """
    b = _bridge()
    name, props = b._split_block_state(expected_block)
    if (not name) or (b._norm(name) in b.AIR_LIKE) or name.endswith("air"):
        return None
    try:
        item = _item_fn()(expected_block)
    except Exception:
        item = name
    t: dict = {
        "x": int(x), "y": int(y), "z": int(z),
        "block": name, "item": item or name,
    }
    if props:
        t["state"] = dict(props)
    return t


def _need_from_targets(targets) -> dict:
    """按 ``region_planner._region_need`` 同口径统计颜色需求（item 归一化，跳过 air）。"""
    c: Counter = Counter()
    for t in targets:
        item = normalize_item(t.get("item") or t.get("block") or "")
        if item and item != "air":
            c[item] += 1
    return dict(c)


# ───────────────────────────── 底层：主键 keyset 分页扫描 ─────────────────────────────
def _scan_rows(db, task_id: str, columns: list, batch_size: int) -> Iterator[tuple]:
    """主键 keyset 分页扫描，逐行 yield ``(id, col1, col2, ...)``；内存恒定。

    用 ``id > last ORDER BY id LIMIT batch`` 而非 OFFSET（大偏移会退化为全表重扫），
    也不使用 ORM 实体对象（只取列元组），避免 identity map 膨胀。
    """
    M = _model()
    last = 0
    bs = max(1, int(batch_size))
    while True:
        rows = (
            db.query(M.id, *columns)
            .filter(M.task_id == task_id, M.id > last)
            .order_by(M.id)
            .limit(bs)
            .all()
        )
        if not rows:
            break
        for r in rows:
            yield r
        last = int(rows[-1][0])


# ───────────────────────────── 统计：行数 / 目标数 / 包围盒 ─────────────────────────────
def count_rows(db, task_id: str) -> int:
    """快速行数 ``COUNT(*)``（走 task_id 索引，毫秒级），供门槛判断，不读取数据。"""
    from sqlalchemy import func

    M = _model()
    try:
        return int(
            db.query(func.count()).select_from(M)
            .filter(M.task_id == task_id).scalar() or 0
        )
    except Exception:
        return 0


def count_targets(db, task_id: str, batch_size: Optional[int] = None) -> int:
    """精确非空目标数（与 ``build_targets`` 过滤口径一致），供 total 口径兜底。

    仅扫描 ``expected_block`` 一列并计数，内存恒定；O(n) 时间。
    """
    M = _model()
    bs = batch_size or stream_batch_size()
    n = 0
    for _id, eb in _scan_rows(db, task_id, [M.expected_block], bs):
        if not _is_air_expected(eb):
            n += 1
    return n


def count_unplaced_need(db, task_id: str) -> dict:
    """剩余需求口径：只统计 ``placed`` 不为 True 的 ``expected_block``，按 item 归一汇总。

    2026-12-28 R12-6 修复：``_region_materials`` 原来是全场【原始】需求（未扣 placed），
    把已经完工的颜色（剩余 0）仍算「缺料」→ 全量补货永远凑不齐 8 色（同一问题在
    2026-12-20 文档里被标为「放大项」）。本函数用 ``GROUP BY expected_block`` 聚合
    （走 task_id 索引，不物化全表），供 ``_get_runtime`` 预置 ``_region_materials``
    时替换原始 need。表/查询异常由调用方吞掉并回退旧口径。
    """
    from sqlalchemy import func as _sa_func

    M = _model()
    c: Counter = Counter()
    rows = (
        db.query(M.expected_block, _sa_func.count())
        .filter(M.task_id == task_id, M.placed.isnot(True))
        .group_by(M.expected_block)
        .all()
    )
    for eb, n in rows:
        if _is_air_expected(eb):
            continue
        try:
            item = _item_fn()(eb)
        except Exception:
            item = eb
        item = normalize_item(item or eb)
        if item and item != "air":
            c[item] += int(n or 0)
    return dict(c)


def bounds(db, task_id: str, batch_size: Optional[int] = None):
    """非空目标的三维包围盒 ``(minx,maxx,miny,maxy,minz,maxz)``；无目标返回 None。

    与 build_targets 口径一致（air 行不参与）。单趟流式扫描，O(1) 内存。
    """
    M = _model()
    bs = batch_size or stream_batch_size()
    minx = maxx = miny = maxy = minz = maxz = None
    for _id, x, y, z, eb in _scan_rows(
        db, task_id, [M.x, M.y, M.z, M.expected_block], bs
    ):
        if _is_air_expected(eb):
            continue
        xi, yi, zi = int(x), int(y), int(z)
        if minx is None:
            minx = maxx = xi
            miny = maxy = yi
            minz = maxz = zi
        else:
            if xi < minx: minx = xi
            if xi > maxx: maxx = xi
            if yi < miny: miny = yi
            if yi > maxy: maxy = yi
            if zi < minz: minz = zi
            if zi > maxz: maxz = zi
    if minx is None:
        return None
    return (minx, maxx, miny, maxy, minz, maxz)


def should_stream(db, task_id: str) -> bool:
    """依据开关/阈值判断本任务是否应走流式路径。

    - ``off``：恒 False（全量 build_targets）；
    - ``on`` ：恒 True；
    - ``auto``：行数 > 阈值才 True（行数为上界，air 过滤只会让它更小，
      因此「行数 ≤ 阈值 → 一定不必流式」是安全判定，无需精确计数）。
    """
    mode = stream_mode()
    if mode == "off":
        return False
    if mode == "on":
        return True
    return count_rows(db, task_id) > stream_threshold()


# ───────────────────────────── 分区规划（从 DB，不经全量物化） ─────────────────────────────
def plan_regions_from_db(
    db,
    task_id: str,
    region_size: int = DEFAULT_REGION_SIZE,
    slot_budget: int = DEFAULT_SLOT_BUDGET,
    stack: int = STACK_SIZE,
    batch_size: Optional[int] = None,
) -> list:
    """仅凭 DB 计算轻量 Region 计划（targets 留空），与 ``plan_regions(full)`` 完全同构。

    算法（两趟只读扫描，内存恒定）：
      第 1 趟：求非空目标的 minx/maxx/minz/maxz（air 过滤与 build_targets 一致）；
      第 2 趟：按 ``(ix,iz)=((x-minx)//region_size,(z-minz)//region_size)`` 分桶计数，
               同时累计该桶的 need（颜色→块数）；
      收尾：按 ``_snake_grid_indices(nx,nz)`` 蛇形顺序遍历全网格，跳过空桶，
             依次 **以出现顺序重新编号 index**（与 plan_regions 的 ``index=len(regions)`` 一致），
             计算每区闭区间边界与 need/slots/batches（与 plan_regions 同公式）。

    返回 Region 列表，每项 ``targets=[]``、``need/slots/batches`` 已算好。
    """
    region_size = max(1, int(region_size))
    bs = batch_size or stream_batch_size()
    M = _model()

    # ── 第 1 趟：x/z 极值（air 过滤） ──
    minx = maxx = minz = maxz = None
    for _id, x, z, eb in _scan_rows(db, task_id, [M.x, M.z, M.expected_block], bs):
        if _is_air_expected(eb):
            continue
        xi, zi = int(x), int(z)
        if minx is None:
            minx = maxx = xi
            minz = maxz = zi
        else:
            if xi < minx: minx = xi
            if xi > maxx: maxx = xi
            if zi < minz: minz = zi
            if zi > maxz: maxz = zi
    if minx is None:
        return []

    nx = (maxx - minx) // region_size + 1
    nz = (maxz - minz) // region_size + 1

    # ── 第 2 趟：分桶计数 + need ──
    counts: dict = {}
    needs: dict = {}
    for _id, x, z, eb in _scan_rows(db, task_id, [M.x, M.z, M.expected_block], bs):
        if _is_air_expected(eb):
            continue
        xi, zi = int(x), int(z)
        ix = (xi - minx) // region_size
        iz = (zi - minz) // region_size
        key = (ix, iz)
        counts[key] = counts.get(key, 0) + 1
        # need：与 build_targets 同口径（item = _block_state_to_item_id(eb) or name）
        name, _props = _bridge()._split_block_state(eb)
        try:
            item = _item_fn()(eb)
        except Exception:
            item = name
        nk = normalize_item(item or name)
        if nk and nk != "air":
            bucket = needs.get(key)
            if bucket is None:
                bucket = Counter()
                needs[key] = bucket
            bucket[nk] += 1

    # ── 收尾：蛇形顺序 + 重编号 + 边界/need/slots/batches ──
    regions: list = []
    for ix, iz in _snake_grid_indices(nx, nz):
        if (ix, iz) not in counts:
            continue
        x0 = minx + ix * region_size
        x1 = min(maxx, x0 + region_size - 1)
        z0 = minz + iz * region_size
        z1 = min(maxz, z0 + region_size - 1)
        need = dict(needs.get((ix, iz), {}))
        slots = slots_for_need(need, stack)
        batches = partition_batches(need, slot_budget, stack)
        regions.append(Region(
            index=len(regions), ix=ix, iz=iz, x0=x0, x1=x1, z0=z0, z1=z1,
            targets=[], need=need, slots=slots, batches=batches,
        ))
    return regions


def plan_strip_regions_from_db(
    db,
    task_id: str,
    band_width: int = DEFAULT_STRIP_BAND_WIDTH,
    segment_length: int = DEFAULT_STRIP_SEGMENT_LEN,
    walk_axis: str = "auto",
    slot_budget: int = DEFAULT_SLOT_BUDGET,
    stack: int = STACK_SIZE,
    batch_size: Optional[int] = None,
) -> list:
    """仅凭 DB 生成「长条带切片」轻量 Region 计划（targets 留空），与 plan_strip_regions 同构。"""
    bw = max(1, int(band_width))
    sl = max(1, int(segment_length))
    bs = batch_size or stream_batch_size()
    M = _model()

    # 第 1 趟：求非空目标 x/z 极值
    minx = maxx = minz = maxz = None
    for _id, x, z, eb in _scan_rows(db, task_id, [M.x, M.z, M.expected_block], bs):
        if _is_air_expected(eb):
            continue
        xi, zi = int(x), int(z)
        if minx is None:
            minx = maxx = xi
            minz = maxz = zi
        else:
            if xi < minx: minx = xi
            if xi > maxx: maxx = xi
            if zi < minz: minz = zi
            if zi > maxz: maxz = zi
    if minx is None:
        return []

    b_axis, w_axis = resolve_strip_axes(minx, maxx, minz, maxz, walk_axis)
    b_min, b_max = (minx, maxx) if b_axis == "x" else (minz, maxz)
    w_min, w_max = (minx, maxx) if w_axis == "x" else (minz, maxz)
    n_band = (b_max - b_min) // bw + 1
    n_seg = (w_max - w_min) // sl + 1

    # 第 2 趟：按 (ib, iseg) 分桶统计计数 + need
    counts: dict = {}
    needs: dict = {}
    for _id, x, z, eb in _scan_rows(db, task_id, [M.x, M.z, M.expected_block], bs):
        if _is_air_expected(eb):
            continue
        xi, zi = int(x), int(z)
        bc = xi if b_axis == "x" else zi
        wc = xi if w_axis == "x" else zi
        ib = (bc - b_min) // bw
        iseg = (wc - w_min) // sl
        key = (ib, iseg)
        counts[key] = counts.get(key, 0) + 1
        name, _props = _bridge()._split_block_state(eb)
        try:
            item = _item_fn()(eb)
        except Exception:
            item = name
        nk = normalize_item(item or name)
        if nk and nk != "air":
            bucket = needs.get(key)
            if bucket is None:
                bucket = Counter()
                needs[key] = bucket
            bucket[nk] += 1

    # 收尾：S 型顺序 + 互斥边界 + need/slots/batches
    regions: list = []
    for ib, iseg, direction in _strip_snake_indices(n_band, n_seg):
        if (ib, iseg) not in counts:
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
        need = dict(needs.get((ib, iseg), {}))
        slots = slots_for_need(need, stack)
        batches = partition_batches(need, slot_budget, stack)
        regions.append(Region(
            index=len(regions), ix=ix, iz=iz, x0=x0, x1=x1, z0=z0, z1=z1,
            targets=[], need=need, slots=slots, batches=batches,
            walk_axis=w_axis, band_axis=b_axis, direction=direction, band_center=b_center,
        ))
    return regions


def plan_global_need(regions) -> dict:
    """把一份 Region 计划的各桶 need 汇总成全局 need（颜色→总块数）。

    用途：协调器初始化时预置补货 ``_region_materials``，避免为了统计全局需求
    再遍历全量 targets（流式路径下 targets 常驻为空）。
    """
    total: Counter = Counter()
    for r in regions or []:
        for k, v in (r.need or {}).items():
            total[k] += int(v or 0)
    return dict(total)


# ───────────────────────────── 单区加载 → targets ─────────────────────────────
def iter_region_targets(db, task_id: str, reg, batch_size: Optional[int] = None) -> list:
    """只加载某区（闭区间 [x0,x1]×[z0,z1]，含全部 y 层）的 targets 列表。

    为什么范围查询等价于分桶：区边界由全局 minx/minz 按 region_size 切出且对末尾区
    做了 ``min(maxx/maxz, ...)`` 收敛，因此「x∈[x0,x1] 且 z∈[z0,z1]」的任意行必然落在
    同一 (ix,iz) 桶内，与 ``plan_regions`` 的分桶结果一致（含所有 y 层）。

    2026-12-20 性能修复（实测提速 ~140 倍）：
      原实现带 ``M.id > last ORDER BY M.id``，诱导 SQLite 优化器误选
      ``ix_map_art_block_states_task_id(task_id, rowid)`` 而非复合坐标索引
      ``idx_mapart_bs_task_coord(task_id, x, z)``，每加载 1 个 512 块小段就要扫全表
      73 万行（282ms/区）。改为直接按 ``(task_id, x, z)`` 过滤并用 ``yield_per`` 流式读取，
      SQLite 精确命中复合坐标索引，单区降至 ~2ms。
    """
    M = _model()
    bs = max(1, int(batch_size or stream_batch_size()))
    x0, x1, z0, z1 = int(reg.x0), int(reg.x1), int(reg.z0), int(reg.z1)
    out: list = []
    q = (
        db.query(M.x, M.y, M.z, M.expected_block)
        .filter(
            M.task_id == task_id,
            M.x >= x0, M.x <= x1,
            M.z >= z0, M.z <= z1,
        )
        .yield_per(bs)
    )
    for x, y, z, eb in q:
        t = _row_to_target(x, y, z, eb)
        if t is not None:
            out.append(t)
    return out


def iter_box_block_states(
    db, task_id: str, x0: int, x1: int, z0: int, z1: int,
    batch_size: Optional[int] = None,
) -> Iterator[tuple[int, int, int, str, bool]]:
    """按世界坐标包围盒流式读取 (x, y, z, expected_block, placed)，命中 (task_id, x, z) 复合索引。

    供大范围视野扫描一次性对账视野内所有候选区使用，避免逐区查库与误清 reg.need/reg.batches。
    """
    M = _model()
    bs = max(1, int(batch_size or stream_batch_size()))
    q = (
        db.query(M.x, M.y, M.z, M.expected_block, M.placed)
        .filter(
            M.task_id == task_id,
            M.x >= int(x0), M.x <= int(x1),
            M.z >= int(z0), M.z <= int(z1),
        )
        .yield_per(bs)
    )
    for x, y, z, eb, placed in q:
        yield int(x), int(y), int(z), str(eb or ""), bool(placed)


def iter_targets_stream(
    db, task_id: str, batch_size: Optional[int] = None
) -> Iterator[dict]:
    """全任务分页流式产出 targets（生成器），供非 strip 路径 / 预览 / 校验使用。

    以主键 keyset 分页（每批只物化 batch_size 行）产出与 ``build_targets`` 完全一致的
    target dict，避免一次性 ``.all()`` 的瞬时峰值。注意：调用方若 ``list(...)`` 收集，
    仍会回到全量物化的内存量级——流式的收益来自「边产边消费、不落全量」。
    """
    M = _model()
    bs = batch_size or stream_batch_size()
    last = 0
    while True:
        rows = (
            db.query(M.id, M.x, M.y, M.z, M.expected_block)
            .filter(M.task_id == task_id, M.id > last)
            .order_by(M.id)
            .limit(bs)
            .all()
        )
        if not rows:
            break
        for r in rows:
            t = _row_to_target(r[1], r[2], r[3], r[4])
            if t is not None:
                yield t
        last = int(rows[-1][0])


# ───────────────────────────── 协调器门面：按区懒加载 + 用完释放 ─────────────────────────────
class RegionTargetLoader:
    """按区懒加载器：协调器逐区执行前 ``load(reg)``，区末 ``release(reg)`` 释放。

    设计要点：
      - 每次 ``load`` 用**独立短会话**（默认从 ``data.db.get_session_factory`` 取），
        查询完即关闭，不持有 ORM 对象，避免 DetachedInstanceError 与长事务；
      - 加载后回填 ``reg.targets`` 并重算 ``need/slots/batches``（与 plan_regions 同口径），
        使协调器沿用原有 ``reg.batches`` / ``reg.need`` 逻辑无需改动；
      - ``aload`` 用 ``asyncio.to_thread`` 包装同步 DB 访问，避免阻塞事件循环；
      - ``release`` 清空 ``reg.targets`` 等，令单区内存及时归还。
    """

    def __init__(
        self,
        task_id: str,
        session_factory=None,
        *,
        slot_budget: int = DEFAULT_SLOT_BUDGET,
        stack: int = STACK_SIZE,
        batch_size: Optional[int] = None,
    ) -> None:
        self.task_id = task_id
        self._session_factory = session_factory
        self._slot_budget = int(slot_budget)
        self._stack = int(stack)
        self._batch_size = batch_size or stream_batch_size()

    def _open_session(self):
        """打开一个短会话；未注入工厂时回退到全局 session factory。"""
        if self._session_factory is not None:
            return self._session_factory()
        from vmtools_next.data.db import get_session_factory
        return get_session_factory()()

    def load(self, reg):
        """加载单区 targets 并回填 need/slots/batches，返回同一个 reg（供链式使用）。"""
        db = self._open_session()
        try:
            targets = iter_region_targets(
                db, self.task_id, reg, batch_size=self._batch_size
            )
        finally:
            try:
                db.close()
            except Exception:
                pass
        reg.targets = targets
        need = _need_from_targets(targets)
        reg.need = need
        reg.slots = slots_for_need(need, self._stack)
        reg.batches = partition_batches(need, self._slot_budget, self._stack)
        return reg

    async def aload(self, reg):
        """异步版加载（在线程池执行，避免阻塞 asyncio 事件循环）。"""
        return await asyncio.to_thread(self.load, reg)

    @staticmethod
    def release(reg) -> None:
        """释放单区常驻内存（区末调用）。"""
        try:
            reg.targets = []
            reg.need = {}
            reg.slots = 0
            reg.batches = []
        except Exception:
            pass


__all__ = [
    "STREAM_MODE_ENV",
    "STREAM_THRESHOLD_ENV",
    "STREAM_BATCH_ENV",
    "DEFAULT_STREAM_MODE",
    "DEFAULT_STREAM_THRESHOLD",
    "DEFAULT_BATCH_SIZE",
    "stream_mode",
    "stream_threshold",
    "stream_batch_size",
    "count_rows",
    "count_targets",
    "bounds",
    "should_stream",
    "plan_regions_from_db",
    "plan_strip_regions_from_db",
    "plan_global_need",
    "iter_region_targets",
    "iter_box_block_states",
    "iter_targets_stream",
    "RegionTargetLoader",
]
