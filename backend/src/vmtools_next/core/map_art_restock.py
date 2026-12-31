"""map_art_restock.py — 地图画补货决策与执行模块（2026-08-15 第一批重构）

迁移 playercontrolpp AutoRestockFeature 的 target/have 缺料模型与
ContainerOpener / ItemTransferExecutor 的执行模式，配合现有 BotBuildLoop：

- RestockPlanner：target/have 缺料计算
  target = min(区域所需总量, stacks×64)（stacks = config.map_art_restock_stacks，夹紧 1–16，默认 1）
  have  = 背包散装数量；need ⟺ have < target；缺料 = target - have
  未配置潜影盒坐标的材料：记录但不取（用户确认：提示跳过），由 needs_with_boxes 过滤并带出清单
  取料顺序：满足度（have/target）最低优先（round-robin，防一种材料塞满背包）

2026-10-28 B2 修复：`compute_needs` 曾硬编码 `have = 0`（2026-08-18 防「补货超量」的
临时手段），副作用是 `Need.ratio` 恒 0 → 排序退化成按名字、`stacks_per_item` 完全不参与。
现在恢复 target/have 模型（真实 have 参与 ratio/缺料），同时保留「每种最多 stacks 组」的
上限（默认 1 组 = 64）——既不会像 2026-08-18 之前那样一次搬 4 组 = 256 把背包塞满，
也不会把「部分有货」的材料当成满足（那会导致建造中途反复缺料）。
- ShulkerRestocker：一次"寻路→开箱→取货→关箱→背包确认"的执行器
  dryTicks 取空记忆（本轮已判定无货的坐标跳过，防重复开空盒）
  背包满检查；withdraw 后背包轮询确认（防假成功）

依赖注入（不依赖 BotBuildLoop 内部）：
  mcp            — mineflayer 客户端（move_to/open_container_at/withdraw_container_item/close_container）
  check_inventory— async (clean_id: str) -> int，背包散装量查询（调用方实现）
  move_to_cb     — async (x, y, z) -> bool，仓库内寻路（调用方包装，allow_scaffold=False）
  activity_cb    — (level, message) -> None，活动日志回调
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

logger = logging.getLogger("vmtools.map_art_restock")

# 单次取货量（一组）
STACK_SIZE = 64
# 单坐标单趟最多连续取几组（2026-12-11 小区批量补货；16 组=1024 块，防一次搬空/塞满背包）
MAX_STACKS_PER_TRIP = 16
# withdraw 后背包确认轮询次数/间隔
CONFIRM_ROUNDS = 10
CONFIRM_INTERVAL_S = 0.3


@dataclass
class Need:
    """一种需要补货的材料。"""

    item_id: str                      # 归一化（无 minecraft: 前缀、无 [ 后缀）
    target: int                       # 目标持有量 min(区域所需总量, N组×64)
    have: int                         # 当前背包散装量
    boxes: list = field(default_factory=list)  # 潜影盒坐标列表（空 = 未配置）
    # ── 2026-10-28 B2 新增字段：全部带默认值 → 向后兼容 ──
    # 旧写法 Need(item_id, target, have, boxes) / Need(item_id=..., target=..., have=..., boxes=...)
    # 均不受影响（runtime 侧触发材料的强制 Need 构造就是这样用的）。
    needed_total: int = 0             # 区域该材料所需总量（target 由它按 stacks 派生）
    stacks: int = 1                   # 本次规划使用的组数（stacks_per_item 夹紧后，排障用）

    @property
    def ratio(self) -> float:
        """满足度：越小越缺（补货优先级越高）。have/target，target<=0 视为已满足。"""
        return (self.have / self.target) if self.target > 0 else 1.0

    @property
    def missing(self) -> int:
        """缺料量 = target - have（不小于 0）。"""
        return max(0, self.target - self.have)

    @property
    def is_boxed(self) -> bool:
        """是否已配置潜影盒坐标（False = 无箱，调用方提示后跳过）。"""
        return bool(self.boxes)

    def label(self) -> str:
        """日志用短标签：`white_concrete(12/64)`。"""
        return f"{self.item_id}({self.have}/{self.target})"


class RestockPlanner:
    """target/have 缺料计算（对齐 playercontrolpp readMaterialList + ItemTransferStrategy）。

    决策（用户 2026-08-15 确认）：
    - 每种材料补到 target = min(区域剩余需求, stacks×64)，stacks 默认 4
    - 未配置潜影盒坐标的材料：记录（boxes 空）并提示跳过，不取
    - 取料顺序：满足度最低优先
    """

    def __init__(self, stacks_per_item: int = 4):
        self.stacks_per_item = max(1, min(16, int(stacks_per_item)))

    @staticmethod
    def normalize(item_id: str) -> str:
        """去 minecraft: 前缀 + 去 [ 后缀（与 BotBuildLoop._normalize_item_id 一致）。"""
        if not item_id:
            return ""
        item_id = str(item_id).split("[")[0].strip()
        if item_id.startswith("minecraft:"):
            item_id = item_id[len("minecraft:"):]
        return item_id

    @staticmethod
    def region_material_count(block_matrix: dict, region, origin_x: int, origin_z: int) -> dict:
        """统计本 bot 区域各材料需求块数（归一化 key）。O(区域) 一次，调用方缓存。

        block_matrix: {(x, z) -> block_id}（全图）；region: 带 x_start/x_end/z_start/z_end 的对象。
        注意：block_matrix 的 key 是投影相对坐标（x=0..w-1, z=0..d-1），区域也是相对坐标。
        """
        counts: dict[str, int] = {}
        for (rx, rz), bid in block_matrix.items():
            if not (region.x_start <= rx <= region.x_end and region.z_start <= rz <= region.z_end):
                continue
            clean = RestockPlanner.normalize(bid)
            if clean and clean != "air":
                counts[clean] = counts.get(clean, 0) + 1
        return counts

    @staticmethod
    def plan_target(needed_total: int, stacks_per_item: int = 4, stack_max: int = STACK_SIZE) -> int:
        """目标持有量 = min(所需总量, N组×最大堆叠)；组数夹紧到 [1,16]，结果至少 1。

        2026-10-28 B2：`stacks_per_item` 真正参与（此前 compute_needs 把 target 写死成
        `min(64, 需求)`，config 的 map_art_restock_stacks 形同虚设）。
        - plan_target(1000, stacks=2) == 128   （2 组封顶）
        - plan_target(100,  stacks=4) == 100   （需求不足 4 组 → 按需求）
        - plan_target(5000, stacks=99) == 1024 （组数上限 16）
        - plan_target(0, ...) == 0             （无需补货，不产生 target=1 的假需求）
        """
        try:
            needed_total = int(needed_total)
        except (TypeError, ValueError):
            needed_total = 0
        try:
            stacks = int(stacks_per_item)
        except (TypeError, ValueError):
            stacks = 1
        try:
            stack_max = int(stack_max)
        except (TypeError, ValueError):
            stack_max = STACK_SIZE
        if stack_max <= 0:
            stack_max = STACK_SIZE
        stacks = max(1, min(16, stacks))   # 至少 1 组、最多 16 组
        if needed_total <= 0:
            return 0
        return max(1, min(needed_total, stack_max * stacks))

    def compute_needs(self, region_materials: dict, have_counts: dict,
                      supply_boxes: dict, include_partial: bool = True) -> list[Need]:
        """计算缺料清单（按满足度升序 = 最缺的在前）。

        region_materials: {归一化 item_id: 区域需求块数}（region_material_count 产出）
        have_counts:      {归一化 item_id: 背包散装量}（未归一化的 key 也接受）
        supply_boxes:     {item_id(任意格式): [坐标...]}（任务级+全局仓库合并后）
        include_partial:  True（默认，B2 的 target/have 模型）→ have < target 即缺料；
                          False → 兼容 2026-08-18 旧口径「只补完全没有的材料」（have>0 跳过）。

        决策（用户 2026-08-15 确认 + 2026-10-28 B2 修复）：
        - target = plan_target(区域所需总量, stacks_per_item)，即 min(需求, stacks×64)，
          组数夹紧 1–16（config 默认 1 组 = 64 → 不会一次搬 256 把背包塞满）
        - have 取真实背包散装量；缺料 = target - have；ratio = have/target（越小越缺）
        - have >= target → 已满足，不进清单
        - 未配置潜影盒坐标的材料照样进清单（boxes 为空），由调用方提示后跳过；
          需要「可补/跳过」两份清单时用 `needs_with_boxes`
        """
        # 归一化入参（调用方可能传 minecraft: 前缀 / [ 后缀 / 未归一化 key）
        have_norm: dict[str, int] = {}
        for key, val in (have_counts or {}).items():
            clean_key = self.normalize(key)
            if not clean_key:
                continue
            try:
                count = int(val)
            except (TypeError, ValueError):
                count = 0
            have_norm[clean_key] = have_norm.get(clean_key, 0) + max(0, count)
        # 潜影盒坐标表：首个命中的 key 优先（与原实现一致），空列表视为未配置
        boxes_norm: dict[str, list] = {}
        for key, box_list in (supply_boxes or {}).items():
            clean_key = self.normalize(key)
            if not clean_key or not box_list:
                continue
            boxes_norm.setdefault(clean_key, box_list)

        needs: list[Need] = []
        for raw_id, needed in (region_materials or {}).items():
            item_id = self.normalize(raw_id)
            if not item_id:
                continue
            try:
                needed_total = int(needed)
            except (TypeError, ValueError):
                continue
            if needed_total <= 0:
                continue
            target = self.plan_target(needed_total, self.stacks_per_item)
            have = have_norm.get(item_id, 0)
            if have >= target:
                continue                      # 已满足（ratio >= 1，无需补）
            if not include_partial and have > 0:
                continue                      # 2026-08-18 旧口径（可选，默认关闭）
            needs.append(Need(
                item_id=item_id,
                target=target,
                have=have,
                boxes=list(boxes_norm.get(item_id) or []),
                needed_total=needed_total,
                stacks=self.stacks_per_item,
            ))
        # 满足度最低优先（最缺的在前）；同满足度按名称稳定排序（与 runtime 侧一致）
        needs.sort(key=lambda n: (n.ratio, n.item_id))
        return needs

    def needs_with_boxes(self, needs: list[Need]) -> "NeedsSelection":
        """过滤出已配置潜影盒坐标的缺料；无箱的进返回值的 `.skipped`（调用方提示后跳过）。

        返回值是 `list[Need]` 子类 → 向后兼容（可迭代/索引/len/当 list 传），
        额外带 `.skipped` / `.skipped_ids` / `.summary()` 暴露「无箱跳过」信息（B2 要求）。
        """
        with_boxes: list[Need] = []
        skipped: list[Need] = []
        for need in needs or []:
            if need.is_boxed:
                with_boxes.append(need)
            else:
                skipped.append(need)
        return NeedsSelection(with_boxes, skipped)


class NeedsSelection(list):
    """`RestockPlanner.needs_with_boxes` 的返回值。

    继承 list 保持向后兼容（旧契约 `list[Need]` 全部成立），并携带「无箱跳过」信息：
    - 列表内容 = 已配置潜影盒坐标的缺料（按满足度升序，顺序与入参一致）
    - `.skipped`     = 因未配置潜影盒坐标被跳过的 Need 列表
    - `.skipped_ids` = 上述 item_id 列表（直接拼日志）
    - `.summary()`   = 一行摘要，可直接进活动日志
    """

    def __init__(self, with_boxes=None, skipped=None):
        super().__init__(with_boxes or [])
        self.skipped: list[Need] = list(skipped or [])

    @property
    def with_boxes(self) -> list[Need]:
        """可补材料清单（= 本列表内容的快照）。"""
        return list(self)

    @property
    def skipped_ids(self) -> list[str]:
        """无箱被跳过的 item_id 列表。"""
        return [n.item_id for n in self.skipped]

    def summary(self) -> str:
        """一行摘要：`可补 3 种；无箱跳过 2 种（red_wool，blue_wool）`。"""
        parts = [f"可补 {len(self)} 种"]
        if self.skipped:
            parts.append(f"无箱跳过 {len(self.skipped)} 种（{'，'.join(self.skipped_ids)}）")
        return "；".join(parts)


class ShulkerRestocker:
    """一次"寻路→开箱→取货→关箱→背包确认"的执行器。

    容错（对齐 playercontrolpp ContainerOpener + ItemTransferExecutor）：
    - dryTicks：本轮已判定取空/无货的坐标记入 _drained，后续跳过（防重复开空盒）
    - 开箱失败重试 1 次；withdraw 失败尝试下一坐标
    - 背包满检查：取货前确认有空槽
    - withdraw 后背包轮询确认（最多 3s），未确认视为假成功 → 尝试下一坐标
    """

    def __init__(self, mcp, check_inventory: Callable, move_to_cb: Callable,
                 activity_cb: Optional[Callable] = None, log_prefix: str = "",
                 guard_cb: Optional[Callable] = None):
        self._mcp = mcp
        self._check_inventory = check_inventory      # async (clean_id) -> int
        self._move_to_cb = move_to_cb                # async (x, y, z) -> bool
        self._activity = activity_cb or (lambda lv, msg: None)
        self._prefix = log_prefix
        self._drained: set[tuple[int, int, int]] = set()  # 本轮已判定无货/放错坐标
        # 2026-12-20：区分「确认无货/放错料」原因与每个材料最近一次失败详情（供上层暂停告警展示）
        self._drained_reasons: dict[tuple[int, int, int], str] = {}
        self._item_error_details: dict[str, str] = {}
        # 2026-12-20：本轮是否因「背包无空槽」被拦下（未取货）。上层据此不把零收获计入耗尽轮次。
        self._no_slot_blocked: bool = False
        # 2026-12-13：取货途中的「实时环境守卫」（async (where) -> bool）。
        # 为 None 表示不启用（向后兼容）；启用后每次逐箱寻路前都会校验 bot 是否仍在世
        # 且仍在仓库维度，一旦为 False 立即置 _aborted 并中止整趟取货（防跨维度寻路死循环）。
        self._guard_cb = guard_cb
        self._aborted: bool = False

    def reset_drained(self) -> None:
        """新一次补货旅程开始时清空取空记忆、失败详情与中止标志。"""
        self._drained.clear()
        self._drained_reasons.clear()
        self._item_error_details.clear()
        self._no_slot_blocked = False
        self._aborted = False

    @property
    def item_error_details(self) -> dict[str, str]:
        """返回本轮各材料最近一次取货失败的中文原因详情。"""
        return dict(self._item_error_details)

    @property
    def no_slot_blocked(self) -> bool:
        """本轮是否因背包无空槽被拦下未取货（2026-12-20）。"""
        return self._no_slot_blocked

    @property
    def drained_reasons(self) -> dict[tuple[int, int, int], str]:
        """返回本轮已标记跳过的坐标及其原因。"""
        return dict(self._drained_reasons)

    def has_confirmed_miss(self, boxes: list) -> bool:
        """检查给定坐标列表是否已全部被确认为「空盒/放错物品」。"""
        if not boxes:
            return True
        return all(tuple(b) in self._drained for b in boxes)

    @property
    def aborted(self) -> bool:
        """本趟取货是否因环境守卫失败（死亡/维度丢失）而被中止。"""
        return self._aborted

    async def _guard(self, where: str) -> bool:
        """调用实时环境守卫；失败则置中止标志并返回 False。"""
        if self._guard_cb is None:
            return True
        try:
            ok = await self._guard_cb(where)
        except Exception:
            ok = False
        if not ok:
            self._aborted = True
            self._activity("warn", f"补货环境守卫失败（{where}），中止本趟取货并回建造点")
        return ok

    async def restock_material(self, clean_id: str, target_count: int, boxes: list) -> int:
        """按坐标列表取货直到背包 ≥ target_count（或坐标取尽）。

        2026-12-11 需求 A（小区批量补货）：由「一次只取 1 组(64)就返回」改为
        **按 target_count 连续多组取货**——小区一次要 white 400 时，会在箱内
        连续 withdraw 直到够 400 / 箱空 / 背包无空槽。旧行为对 target≤64 完全等价
        （单组），对 target>64 才真正生效（这是此前「补货永远只补 64、大图反复缺料」的根因）。

        Returns: 背包确认后的实际持有量（>0 表示有收获；可能 < target_count）。
        """
        if not boxes:
            self._activity("warn", f"{clean_id} 任务需要但未配置潜影盒坐标，跳过补货")
            return await self._check_inventory(clean_id)

        target_count = max(0, int(target_count))
        for (bx, by, bz) in boxes:
            # 2026-12-13：一旦环境守卫判定中止（死亡/维度丢失），立即停止后续所有坐标
            if self._aborted:
                break
            key = (bx, by, bz)
            if key in self._drained:
                continue
            # 背包已达标 → 提前结束（后续坐标不用再试）
            have = await self._check_inventory(clean_id)
            if have >= target_count:
                return have
            if not await self._has_free_slot():
                # 2026-12-20：明确写出失败原因（避免上层误报「可能为空盒或坐标错误」），
                # 并置可判定标志——上层据此不把本轮零收获计入 _no_gain_cycles（防三振误暂停）。
                self._item_error_details[clean_id] = "背包已满（无空槽）未取货"
                self._no_slot_blocked = True
                self._activity("warn", "背包已满，暂停补货（请先清理背包空间）")
                return have

            got = await self._restock_from_one(clean_id, target_count, bx, by, bz)
            if self._aborted:
                return got
            if got >= target_count:
                return got
            # 本箱未取够（可能取空/容量不够）→ 继续下一个坐标做余量
            if got > 0:
                self._activity(
                    "info", f"{clean_id} 已达 {got}/{target_count}，继续下一坐标补余量")

        return await self._check_inventory(clean_id)

    # ── 内部 ──

    async def _restock_from_one(self, clean_id: str, target_count: int,
                                bx: int, by: int, bz: int) -> int:
        """单个坐标取货（寻路→开箱→取多组→关箱→确认）。返回背包确认后的持有量。

        2026-12-11 需求 A：开一次箱后，在窗口内**连续 withdraw 多组**直到
        ``have + 已取 >= target_count`` / 无空槽 / 容器取空 / 达到 ``MAX_STACKS_PER_TRIP``。
        服务器每次 withdraw 立即扣箱入包（客户端背包快照在窗口期滞后，故关箱后统一确认）。
        """
        self._activity("info", f"寻路到潜影盒 ({bx},{by},{bz}) 取 {clean_id}（目标 {target_count}）")
        # 2026-12-13：逐箱寻路前先做实时环境守卫（在世 + 仍在仓库维度）。
        # 未通过则立即中止（不回退去「直接开箱」，否则又会在错误维度开末地箱子）。
        if not await self._guard(f"寻路潜影盒({bx},{by},{bz})"):
            return 0
        t0 = time.monotonic()
        moved = await self._move_to_cb(bx, by, bz)
        self._activity("debug",
                       f"寻路到 ({bx},{by},{bz}) {'成功' if moved else '失败'}，耗时 {time.monotonic() - t0:.1f}s")
        if self._aborted:
            return 0
        if not moved:
            self._activity("debug",
                           f"寻路到 ({bx},{by},{bz}) 失败，尝试直接开箱（bot 可能在附近）")
            # move 失败后再确认一次环境：防止 move 过程中 bot 死亡/被传走仍去开箱
            if not await self._guard(f"开箱前({bx},{by},{bz})"):
                return 0
        container_id = await self._open_box(bx, by, bz)
        if not container_id:
            detail = f"({bx},{by},{bz}) 开箱失败"
            self._item_error_details[clean_id] = detail
            return 0

        have_before = await self._check_inventory(clean_id)
        need = max(0, int(target_count) - int(have_before))
        # 需要取几组：受目标缺额与单趟上限约束
        want_stacks = min(
            MAX_STACKS_PER_TRIP,
            int((need + STACK_SIZE - 1) // STACK_SIZE) if need > 0 else 0,
        )
        withdraw_ok_any = False
        taken_stacks = 0
        last_wd_info: dict = {}
        try:
            for _ in range(want_stacks):
                if not await self._has_free_slot():
                    self._no_slot_blocked = True
                    self._activity("warn", "背包无空槽，停止连续取货")
                    logger.warning("[%s] 补货 %s 时背包无空槽，停止连续取货（%d,%d,%d）",
                                   self._prefix, clean_id, bx, by, bz)
                    break
                ok, wd_info = await self._withdraw_once_ex(clean_id, container_id, bx, by, bz)
                if not ok:
                    last_wd_info = wd_info or {}
                    break
                withdraw_ok_any = True
                taken_stacks += 1
        finally:
            await self._close_box(container_id)
        # 关箱后（Via/服务端同步背包）轮询确认：
        # 2026-12-20 修复：旧逻辑 `have > 0` 在原本已有余料时会第 1 轮立刻退出，
        # 导致没等到新取出的物品同步而误判缺料。现在必须等到 `have > have_before`
        # 且达到 expected_min（或超时）。
        await asyncio.sleep(0.8)
        expected_min = min(int(target_count), int(have_before) + taken_stacks * STACK_SIZE)
        have = await self._check_inventory(clean_id)
        if withdraw_ok_any and have < expected_min:
            for _i in range(CONFIRM_ROUNDS):
                await asyncio.sleep(CONFIRM_INTERVAL_S)
                have = await self._check_inventory(clean_id)
                if have >= expected_min:
                    break
                # 已经观察到增量且超过半程仍不再增长，允许提前退出避免无谓等待
                if have > have_before and _i >= 3:
                    break
        if have > have_before:
            self._item_error_details.pop(clean_id, None)
            self._activity(
                "info", f"取到 {clean_id} ×{have}（新增 +{have - have_before}，本次 {taken_stacks} 组，{bx},{by},{bz}）")
            return have
        if withdraw_ok_any:
            # withdraw 指令已返回成功但背包未见增量（可能是高延迟或背包刚满/异常）
            detail = f"({bx},{by},{bz}) 取货指令成功但背包未见增量（前={have_before}，后={have}，{taken_stacks}组）"
            self._item_error_details[clean_id] = detail
            logger.warning("[%s] %s：%s", self._prefix, clean_id, detail)
            self._activity("warn", f"{clean_id} 在 {detail}")
            return have

        # 关箱后确认仍未取到：若是明确「空容器/装错物品」则标记 _drained，并把容器实际物品写入警告日志（落盘 journalctl）
        reason = str(last_wd_info.get("reason") or "")
        c_items = last_wd_info.get("container_items") or []
        if reason == "wrong_item_in_container":
            summary = "，".join(c_items[:10]) if c_items else "未知物品"
            detail = f"({bx},{by},{bz}) 箱子放错物品（实际：{summary}）"
            self._drained.add((bx, by, bz))
            self._drained_reasons[(bx, by, bz)] = detail
        elif reason == "empty_container":
            detail = f"({bx},{by},{bz}) 箱子为空"
            self._drained.add((bx, by, bz))
            self._drained_reasons[(bx, by, bz)] = detail
        else:
            err = str(last_wd_info.get("error") or "未取到")
            detail = f"({bx},{by},{bz}) 取货失败：{err}"
            if c_items:
                detail += f"（实际：{'，'.join(c_items[:10])}）"
            # 非明确空/错盒也保留兼容的 _drained 语义（防止同轮重复开同一坏箱），但记录明确原因
            self._drained.add((bx, by, bz))
            self._drained_reasons[(bx, by, bz)] = detail
        self._item_error_details[clean_id] = detail
        logger.warning("[%s] %s 在 %s，本轮标记跳过", self._prefix, clean_id, detail)
        self._activity("warn", f"{clean_id} 在 {detail}，本轮标记跳过")
        return 0

    async def _open_box(self, bx: int, by: int, bz: int) -> str:
        """开箱（禁用邻近串箱兜底，失败重试 1 次）。返回 container_id（空=失败）。"""
        last_err = ""
        for attempt in range(2):
            try:
                try:
                    open_result = await self._mcp.open_container_at(
                        bx, by, bz, timeout_ms=15000, allow_nearby_fallback=False)
                except TypeError:
                    # 兼容未支持 allow_nearby_fallback 参数的旧客户端/测试 mock
                    open_result = await self._mcp.open_container_at(bx, by, bz, timeout_ms=15000)
            except Exception as e:
                last_err = str(e)
                logger.warning("[%s] open_container_at(%d,%d,%d) 抛异常：%s", self._prefix, bx, by, bz, e)
                self._activity("warn", f"开箱异常（{bx},{by},{bz}）：{e}")
                return ""
            data = open_result.get("data", open_result) if isinstance(open_result, dict) else {}
            cid = (data or {}).get("container_id") or ""
            if cid:
                # 串箱校验：若返回了实际打开坐标且与请求坐标不一致，立即关箱拒用
                pos = (data or {}).get("position")
                fallback_used = bool((data or {}).get("fallback_used"))
                if fallback_used or (
                    isinstance(pos, dict)
                    and ("x" in pos and "y" in pos and "z" in pos)
                    and (int(pos["x"]), int(pos["y"]), int(pos["z"])) != (int(bx), int(by), int(bz))
                ):
                    actual_xyz = (pos.get("x"), pos.get("y"), pos.get("z")) if isinstance(pos, dict) else "?"
                    logger.warning("[%s] 开箱坐标不符：请求(%d,%d,%d)，实际打开%s，拒用防串箱",
                                   self._prefix, bx, by, bz, actual_xyz)
                    self._activity("warn", f"开箱防串箱拦截：请求 ({bx},{by},{bz}) 实际打开 {actual_xyz}")
                    await self._close_box(cid)
                    last_err = f"opened wrong container {actual_xyz}"
                    if attempt == 0:
                        await asyncio.sleep(1.0)
                        continue
                    return ""
                self._activity("debug",
                               f"开箱成功：{data.get('block_name', '?')} container_id={cid[:8]}.. 槽位={data.get('slot_count', '?')}")
                return cid
            last_err = str((data or {}).get("error") or "?")
            if attempt == 0:
                self._activity("debug", f"开箱失败：{last_err}，等 1s 重试")
                await asyncio.sleep(1.0)
        logger.warning("[%s] 开箱失败（潜影盒 %d,%d,%d）：%s", self._prefix, bx, by, bz, last_err)
        self._activity("warn", f"开箱失败（潜影盒 {bx},{by},{bz}）：{last_err}，尝试下一个")
        return ""

    async def _withdraw_once(self, clean_id: str, container_id: str, bx: int, by: int, bz: int) -> bool:
        """取一组；成功返回 True（兼容旧调用签名）。"""
        ok, _info = await self._withdraw_once_ex(clean_id, container_id, bx, by, bz)
        return ok

    async def _withdraw_once_ex(self, clean_id: str, container_id: str, bx: int, by: int, bz: int) -> tuple[bool, dict]:
        """取一组并返回 (成功与否, 诊断详情字典)。"""
        try:
            wd = await self._mcp.withdraw_container_item(clean_id, STACK_SIZE, container_id)
        except Exception as e:
            logger.warning("[%s] withdraw_container_item(%s, %d,%d,%d) 异常：%s",
                           self._prefix, clean_id, bx, by, bz, e)
            self._activity("warn", f"开箱后取货异常：{e}")
            return False, {"reason": "withdraw_error", "error": str(e)}
        if isinstance(wd, dict) and wd.get("success") is False:
            err = wd.get("error", "?")
            c_items = wd.get("container_items") or []
            reason = wd.get("reason") or ("wrong_item_in_container" if c_items else "withdraw_error")
            if c_items:
                preview = "，".join(c_items[:15])
                logger.warning("[%s] 取货失败 %s (%d,%d,%d)：%s；容器内物品(%d种)：%s",
                               self._prefix, clean_id, bx, by, bz, err, wd.get("item_count", len(c_items)), preview)
                self._activity("warn", f"容器({bx},{by},{bz})内物品（{wd.get('item_count', len(c_items))}种）：{preview}")
            else:
                logger.warning("[%s] 取货失败 %s (%d,%d,%d)：%s", self._prefix, clean_id, bx, by, bz, err)
            self._activity("warn", f"取货失败：{err}，尝试下一个坐标")
            return False, {"reason": reason, "error": err, "container_items": c_items}
        return True, wd if isinstance(wd, dict) else {}

    async def _close_box(self, container_id: str) -> None:
        try:
            await self._mcp.close_container(container_id)
        except Exception:
            pass

    async def _has_free_slot(self) -> bool:
        """背包是否有空槽（防 withdraw 因背包满失败）。"""
        try:
            snap = await self._mcp.get_inventory_snapshot(inventory_id=0)
            items = (snap.get("data", snap)).get("items", [])
            # 36 个主背包+快捷栏槽位（0-35）；槽位 36-44 快捷栏已在 0-8 内（归一化后）
            slots = {s.get("slot") for s in items if s.get("count", 0) > 0}
            for i in range(36):
                if i not in slots:
                    return True
            return False
        except Exception:
            return True  # 查询失败不拦截（保持现状行为）


# ──────────────────────────────────────────────────────────────────────────────
# 无 /clear 动态差额补货（需求模块 1.2）——纯逻辑（可单测，不依赖网络）
#   补货前先 scan_inventory 盘点各色存量，只取「目标需求 - 当前存量」差额；
#   背包空闲槽不足阈值时，才逐件丢弃「非本任务材料 且 不在 工具/食物/建造材料白名单」
#   的杂物（苦力怕/骷髅掉落等），绝不丢工具/有效建材。
# ──────────────────────────────────────────────────────────────────────────────
# 工具/装备白名单（按名字后缀/整名匹配；宁可少丢，绝不丢工具）
_TOOL_NAMES = {
    "shears", "flint_and_steel", "shield", "bow", "crossbow", "arrow", "ender_pearl",
    "water_bucket", "lava_bucket", "bucket", "milk_bucket", "compass", "clock",
    "elytra", "totem_of_undying", "firework_rocket", "torch", "oak_torch",
}
_TOOL_SUFFIXES = ("_pickaxe", "_axe", "_shovel", "_hoe", "_sword", "_helmet",
                  "_chestplate", "_leggings", "_boots", "_bucket")
# 食物白名单（按名字片段，涵盖常见猪排/面包等；避免误丢副手食物）
_FOOD_HINTS = ("cooked", "porkchop", "beef", "chicken", "mutton", "rabbit", "cod",
               "salmon", "bread", "carrot", "apple", "potato", "stew", "berries",
               "melon_slice", "cookie", "pumpkin_pie", "beetroot", "dried_kelp",
               "honey_bottle", "golden_apple")
# 建造材料白名单（按名字后缀/片段；地图画/建造常用方块，绝不丢）
_BUILD_HINTS = (
    "_concrete", "_concrete_powder", "_wool", "_terracotta", "_glazed_terracotta",
    "_stained_glass", "_glass", "_planks", "_log", "_wood", "_stone", "_bricks",
    "_block", "_slab", "_stairs", "_wall", "_fence", "_fence_gate", "_carpet",
    "sandstone", "quartz", "prismarine", "deepslate", "blackstone", "calcite",
    "dripstone", "basalt", "tuff", "mud_bricks", "copper", "amethyst", "purpur",
    "netherrack", "end_stone", "obsidian", "bedrock", "gravel", "dirt", "grass_block",
    "podzol", "mycelium", "snow_block", "ice", "packed_ice", "blue_ice", "magma_block",
    "clay", "bricks", "glass", "sand",
)


def _norm_item(name: object) -> str:
    """归一化物品名（去 minecraft: 前缀 / 去 [state] 后缀 / 小写）。"""
    s = str(name or "").strip().lower()
    s = s.split("[", 1)[0].strip()
    if s.startswith("minecraft:"):
        s = s[len("minecraft:"):]
    return s


def is_keep_item(name: object, keep: Optional[set] = None) -> bool:
    """判断物品是否必须保留（工具/食物/建造材料/本任务材料白名单）。

    ``keep``：本任务显式需要保留的归一化物品集合（如区域材料 / 食物 / 手持）。
    只要命中任一白名单即视为「必须保留」，绝不作为杂物丢弃。
    """
    n = _norm_item(name)
    if not n:
        return True
    if keep and n in keep:
        return True
    if n in _TOOL_NAMES or n.endswith(_TOOL_SUFFIXES):
        return True
    if any(h in n for h in _FOOD_HINTS):
        return True
    if any(h in n for h in _BUILD_HINTS):
        return True
    return False


def differential_need(need: Optional[dict], have: Optional[dict]) -> dict:
    """差额补货：返回 ``{color: max(0, need - have)}``（只含差额 > 0 的色）。

    需求模块 1.2：只取「目标需求 - 当前存量」，绝不重复搬已持有材料。
    """
    have_norm: dict[str, int] = {}
    for k, v in (have or {}).items():
        nk = _norm_item(k)
        try:
            have_norm[nk] = have_norm.get(nk, 0) + max(0, int(v))
        except (TypeError, ValueError):
            continue
    out: dict[str, int] = {}
    for k, v in (need or {}).items():
        nk = _norm_item(k)
        if not nk:
            continue
        try:
            iv = int(v)
        except (TypeError, ValueError):
            iv = 0
        diff = iv - have_norm.get(nk, 0)
        if diff > 0:
            out[nk] = out.get(nk, 0) + diff
    return out


def select_junk_to_drop(
    inventory: list[dict],
    keep: Optional[set] = None,
    free_slots: int = 0,
    threshold: int = 8,
    max_drop_kinds: int = 64,
) -> list[dict]:
    """选定要丢弃的杂物（纯函数）。仅当 ``free_slots < threshold`` 才返回非空。

    - ``inventory``：[{item/type, count, slot?}]（物品名任意格式，内部归一化比较）；
    - 逐件判断：命中工具/食物/建造材料/``keep`` 白名单 → 保留；否则作为杂物；
    - 返回 ``[{item, count, slot}]``（item 用原样名字，供 drop_inventory_item 精确丢弃）；
    - 绝不返回空名字/数量<=0/白名单物品；最多 ``max_drop_kinds`` 种，防误伤。
    """
    if int(free_slots) >= int(threshold):
        return []
    # 只需腾出 threshold-free_slots 个空闲槽；绝不因"能丢"就把全部杂物丢光
    needed = max(0, int(threshold) - int(free_slots))
    limit = min(max(0, int(max_drop_kinds)), needed)
    if limit <= 0:
        return []
    out: list[dict] = []
    for it in (inventory or []):
        if len(out) >= limit:
            break
        raw = it.get("item") or it.get("type") or it.get("name") or ""
        n = _norm_item(raw)
        try:
            cnt = int(it.get("count", 0) or 0)
        except (TypeError, ValueError):
            cnt = 0
        if not n or cnt <= 0:
            continue
        # 盔甲(36-39)/副手(40)/合成(41-45) 及越界槽位绝不作为杂物丢弃
        slot = it.get("slot")
        if slot is not None:
            if not isinstance(slot, int) or not (0 <= slot < 36):
                continue
        if is_keep_item(n, keep):
            continue
        rec = {"item": raw if raw else n, "count": cnt}
        if slot is not None:
            rec["slot"] = slot
        out.append(rec)
    return out


def plan_slot_compaction(
    inventory: list[dict],
    default_max_stack: int = STACK_SIZE,
    max_moves: int = 24,
) -> list[tuple[int, int]]:
    """规划背包同类碎片槽位合并（纯函数，不依赖网络）。

    仅操作主背包 + 快捷栏归一化槽位（0..35），绝不碰盔甲(36-39)/副手(40)/合成(41-45)。
    策略：按物品分组，跳过已满堆叠；把数量少的未满槽移向数量多的未满槽（mineflayer 的
    moveSlotItem 会把同类源槽合并进目标槽），用模拟计数避免单轮产生无效/溢出移动。

    Returns: ``[(src_slot, dst_slot), ...]``，最多 ``max_moves`` 步。
    """
    groups: dict[str, list[dict]] = {}
    for it in (inventory or []):
        slot = it.get("slot")
        if not isinstance(slot, int) or not (0 <= slot < 36):
            continue
        raw = it.get("item") or it.get("type") or it.get("name") or ""
        norm = _norm_item(raw)
        if not norm:
            continue
        try:
            cnt = int(it.get("count", 0) or 0)
        except (TypeError, ValueError):
            cnt = 0
        try:
            mx = int(it.get("maxStackSize") or it.get("max_stack_size") or default_max_stack)
        except (TypeError, ValueError):
            mx = default_max_stack
        if mx <= 1 or cnt <= 0 or cnt >= mx:
            continue
        groups.setdefault(norm, []).append({"slot": slot, "count": cnt, "max": mx})

    moves: list[tuple[int, int]] = []
    for norm in sorted(groups.keys()):
        slots = sorted(groups[norm], key=lambda s: (s["count"], s["slot"]))
        if len(slots) < 2:
            continue
        # 双指针：左端最小往右端最大合并（最小化移动次数并尽快释放完整空槽）
        left = 0
        right = len(slots) - 1
        while left < right and len(moves) < max_moves:
            src = slots[left]
            dst = slots[right]
            space = dst["max"] - dst["count"]
            if space <= 0:
                right -= 1
                continue
            if src["count"] <= 0:
                left += 1
                continue
            moves.append((src["slot"], dst["slot"]))
            moved = min(src["count"], space)
            src["count"] -= moved
            dst["count"] += moved
            if src["count"] <= 0:
                left += 1
            if dst["count"] >= dst["max"]:
                right -= 1
    return moves

