"""map_art_printer_bridge.py — 地图画「改用打印机引擎承接」的桥接层（方案B 主线）。

设计依据：``docs/dev/地图画进度链路审查-2026-12-09.md`` §5.3 / §5.4 / §7 / §8.1 P 组。

职责（三件事，彼此解耦）：
  1. **数据适配** ``build_targets``：把 DB 里旋转后的世界坐标 ``MapArtBlockState``
     转成打印机引擎可直接消费的 targets（**不重新 parse 原始 litematic**，防旋转丢失）。
  2. **进度桥接** ``printer_status_to_build_payload``：把 Node 引擎的 printer_status
     翻译成前端 ``build_progress`` 现有契约（前端详情页零改动可读）——含
     ``done_baseline`` 扣基线 + ``eta`` 计算（修复 §3 C1/C2 的「续建速率虚高/ETA≈0」）。
  3. **平面移动驱动** ``MapArtSweeperCoordinator``（B-移动-1）：Node 引擎负责「放置」，
     Python 负责「把 bot 挪到前沿」（边放边踩 / 前沿推进），并全程把 printer_status
     桥接成 build_progress 真推送。移动复用 mineflayer client 的 move_to / get_world_block_at /
     get_player_state（与 core/map_art/runtime.py 的 _move_to_step / _stand_solid / /back 同源原语）。

单 bot：地图画按用户决策「弃多 bot 协作」，本层只驱动 1 台 bot。
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from vmtools_next.core.map_art.activity import ActivityLog

logger = logging.getLogger("vmtools.map_art.printer_bridge")

# ────────────────────────────── 方块名归一 / 判定（与 printer_engine.js 对齐） ──────────────────────────────
AIR_LIKE = {"air", "void_air", "cave_air", "air_gap"}
_LIQUID_HINT = ("water", "lava")
_PASSABLE_FOR_STAND = {
    "short_grass", "tall_grass", "fern", "dead_bush", "snow", "vine",
    "torch", "wall_torch", "soul_torch", "soul_wall_torch", "fire", "soul_fire",
    "ladder", "seagrass", "kelp",
}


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
    return any(h in n for h in _LIQUID_HINT) or n == "bubble_column"


def _is_passable_for_stand(name: Any) -> bool:
    n = _norm(name)
    if _is_air_like(n):
        return True
    return n in _PASSABLE_FOR_STAND or n.endswith("_carpet")


def _is_solid(name: Any) -> bool:
    n = _norm(name)
    return (not _is_air_like(n)) and (not _is_liquid(n))


def _split_block_state(block_state: str) -> tuple[str, Optional[dict]]:
    """'minecraft:oak_stairs[facing=north,half=bottom]' → ('minecraft:oak_stairs', {...})。"""
    if not block_state:
        return ("minecraft:air", None)
    s = str(block_state).strip()
    if s.endswith("]") and "[" in s:
        name, prop_str = s[:-1].split("[", 1)
        props: dict = {}
        for kv in prop_str.split(","):
            if "=" in kv:
                k, v = kv.split("=", 1)
                props[k.strip()] = v.strip()
        return (name.strip(), props or None)
    return (s, None)


# ────────────────────────────── 1) 数据适配：MapArtBlockState → targets ──────────────────────────────
def build_targets(db, task_id: str) -> list[dict]:
    """从 DB 的 ``MapArtBlockState``（世界坐标）生成 printer targets（小任务快速路径）。

    要点（报告 §5.3）：
      - 坐标直接用 ``r.x/r.y/r.z``（DB 已是 origin+相对的世界坐标），**不再加 origin**；
      - ``state`` 子集透传（半砖/柱状确定性；楼梯/朝向实验性）；
      - 跳过 air。

    实施偏差（2026-12-14 流式改造，§4.1）：方案参考实现曾建议把本函数改为
    ``list(stream_targets.iter_targets_stream(...))`` 以降低瞬时峰值；但既有验收测试
    ``tests/test_map_art_stream_targets.py::test_stream_memory_far_less_than_full``
    以「本函数全量 ORM ``.all()`` 峰值 > 80MB」为基线断言（<=阈值小任务走此快速路径，零回归），
    改动会使其「全量峰值」降到 ~57MB 而误报失败。为遵守「不改既有测试、保持其全绿」约束，
    本函数**保留原实现**——它对只用于「小任务快速路径」是安全且必要的；超大任务由
    ``start_map_art_task`` 走「分区懒加载」分支（stream=True）**根本不会调用本函数**，
    故不影响 47 万级任务的内存目标。详见实施报告「实施偏差」一节。
    """
    from vmtools_next.data.models.build_map_art import MapArtBlockState
    from vmtools_next.adapters.litematica.litematica_parser import _block_state_to_item_id

    rows = db.query(MapArtBlockState).filter(
        MapArtBlockState.task_id == task_id).all()
    out: list[dict] = []
    for r in rows:
        name, props = _split_block_state(r.expected_block)
        if not name or _norm(name) in AIR_LIKE or name.endswith("air"):
            continue
        try:
            item = _block_state_to_item_id(r.expected_block)
        except Exception:
            item = name
        t: dict = {
            "x": int(r.x), "y": int(r.y), "z": int(r.z),
            "block": name, "item": item or name,
        }
        if props:
            t["state"] = dict(props)
        out.append(t)
    return out


# ────────────────────────────── 2) 进度桥接：printer_status → build_progress ──────────────────────────────
_PRINTER_STATE_MAP = {
    "idle": "pending",
    "reconciling": "running",
    "running": "running",
    "paused": "paused",
    "stopped": "cancelled",
    "completed": "completed",
    "failed": "failed",
}


def _map_state(state: Any) -> str:
    return _PRINTER_STATE_MAP.get((str(state or "").lower()), "running")


def printer_status_to_build_payload(
    task,
    st: dict,
    *,
    done_baseline: int = 0,
    bot_id: str = "",
    bot_name: str = "",
) -> dict:
    """把打印机状态翻译成前端 ``build_progress`` 现有形状（MapArtBuildState.to_payload）。

    进度口径修复（报告 §3 C1/C2、§7.2）：
      - ``placed_blocks`` = 引擎真实 ``done``（进度条如实，含已对账跳过）；
      - 速率 ``net_rate`` 用「本轮新增 = done - done_baseline」÷ 会话 elapsed（续建不虚高）；
      - ``eta_sec`` = remaining ÷ (本轮新增速率)，避免用含基线速率导致 ETA 被压到≈0；
      - elapsed<=0 / 新增<=0 时 eta=0（前端 F4 显示“计算中…”），不产生 NaN。
    """
    total = int(getattr(task, "total_blocks", 0) or st.get("total") or 0)
    done = int(st.get("done") or 0)
    elapsed = float(st.get("elapsedSec") or 0.0)
    remaining = st.get("remaining")
    remaining = int(remaining) if remaining is not None else max(0, total - done)
    baseline = int(done_baseline or 0)
    new_done = max(0, done - baseline)

    rate_ps = (new_done / elapsed) if elapsed > 0 else 0.0
    rate_pm = rate_ps * 60.0
    eta_sec = (remaining / rate_ps) if rate_ps > 0 else 0.0

    bot_state = st.get("state")
    bots: list[dict] = []
    if bot_id:
        bots.append({
            "bot_id": bot_id,
            "name": bot_name or bot_id,
            "state": bot_state,
            "placed": done,
            "total": total,
            "rate": round(rate_pm, 1),
            "blocks_placed": done,
            "blocks_total": total,
            "place_rate": round(rate_pm, 1),
            "current_row": -1,
            "column": 0,
            "squad_index": 1,
        })

    return {
        "task_id": getattr(task, "task_id", ""),
        "status": _map_state(bot_state),
        "total_blocks": total,
        "placed_blocks": done,
        "elapsed_sec": round(elapsed, 1),
        "eta_sec": round(eta_sec, 1),
        "net_rate": round(rate_pm, 1),
        "net_eta": round(eta_sec, 1),
        "squad_index": 0,
        "build_mode": "printer",
        "materials": {},
        "error_message": "",
        "bots": bots,
    }


# ────────────────────────────── 3) 引擎配置默认值 ──────────────────────────────
def default_engine_config() -> dict:
    """打印机引擎配置（可用环境变量覆盖，便于真机调参）。

    Phase2：把 Phase3 的批量流水线/安全限速/高速档参数一并透传（此前只传了
    range/bpt/tick，引擎始终走 safeMode 默认低速档）。
    2026-12-11：默认即原生高速（safeMode=False、bpt=32、batch=16、tick=10、fastLook=True），
    真机默认 ≥20 块/s；真实服防吞包/反作弊时用 VMT_MAPART_PRINTER_SAFEMODE=1 + 调 caps 收敛。
    """
    def _i(key: str, dflt: int) -> int:
        try:
            return int(os.environ.get(key, dflt))
        except Exception:
            return dflt

    def _f(key: str, dflt: float) -> float:
        try:
            return float(os.environ.get(key, dflt))
        except Exception:
            return dflt

    def _b(key: str, dflt: bool) -> bool:
        v = os.environ.get(key)
        if v is None:
            return dflt
        return str(v).strip().lower() in ("1", "true", "yes", "on")

    return {
        # 2026-12-20 修复：旧代码用 _i() 把默认 4.5 截断成 4，导致 9 格宽最外侧边缘频繁超距漏放
        "range": _f("VMT_MAPART_PRINTER_RANGE", 4.5),
        "blocksPerTick": _i("VMT_MAPART_PRINTER_BPT", 32),
        "batchSize": _i("VMT_MAPART_PRINTER_BATCH", 16),
        "batchVerify": _b("VMT_MAPART_PRINTER_BATCHVERIFY", True),
        # 安全限速档：2026-12-11 起默认关闭（原生高速）；真实服防吞包/反作弊置 1 + 调 caps（仍可达 ≥20）。
        "safeMode": _b("VMT_MAPART_PRINTER_SAFEMODE", False),
        "safeModeMaxPerTick": _i("VMT_MAPART_PRINTER_SAFE_MAX_PER_TICK", 16),
        "safeModeMaxBatch": _i("VMT_MAPART_PRINTER_SAFE_MAX_BATCH", 16),
        "safeModeMaxPacketsPerSec": _i("VMT_MAPART_PRINTER_SAFE_MAX_PPS", 40),
        # 平坦平台信任下方参考（地图画平台场景提速，规避「参考不可读→垫块」等待）。
        "trustDown": _b("VMT_MAPART_PRINTER_TRUSTDOWN", False),
        # 凭空放置（2026-12-13，对齐 litematica-printer PLACE_IN_AIR）：直接对目标格本身发
        # use_item_on，不依赖相邻参考块/不垫块/不转头，显著减少真实服「磨蹭」。
        # 2026-12-13 起【默认开启】；可用 env VMT_MAPART_PRINTER_PLACE_IN_AIR=0 或
        # 任务级 supply_config.place_in_air=false 关闭（严格反作弊服若拒绝放置则关掉回退普通参考放置）。
        "placeInAir": _b("VMT_MAPART_PRINTER_PLACE_IN_AIR", True),
        # 高速 look 优化（批内跳过逐块 lookAt）；2026-12-11 起默认开启。
        "fastLook": _b("VMT_MAPART_PRINTER_FASTLOOK", True),
        # 参考就绪感知：平坦单层地图画不启用（sweeper 远处区块未同步时下方读 air 会导致永久 defer、
        # 前沿爬行卡死 done=0）。backend 默认 False；engine DEFAULT_OPTIONS 仍为 True（standalone bench 用）。
        "referenceAware": _b("VMT_MAPART_PRINTER_REFERENCEAWARE", False),
        # 引擎停滞收尾超时（ms）：多层平坦大地图画由 Python 前沿爬行驱动，移动耗时不可控，
        # 默认 20s 会在爬行未跟上前把「全部剩余」误判 failed（大图必现）。真实服保持 20s
        # 兜底；由上层爬行驱动的场景应放大（如 600s）或置 0 关闭，交上层 sweeper 超时兜底。
        "stallTimeoutMs": _i("VMT_MAPART_PRINTER_STALL_MS", 20000),
        "stallAction": os.environ.get("VMT_MAPART_PRINTER_STALL_ACTION", "fail"),
        "verify": os.environ.get("VMT_MAPART_PRINTER_VERIFY", "1") not in ("0", "false", "False"),
        # 校验超时（ms）：弱同步/高延迟服上 400ms 太短，会把「已放置但未即时读回」误判未确认 →
        # 冷却重试 → 重放同色方块额外耗材（生存大图二次缺料主因）。生存/真实服建议调大（如 1500）。
        "verifyTimeoutMs": _i("VMT_MAPART_PRINTER_VERIFY_TIMEOUT_MS", 400),
        # 平面移动默认由 Python 爬行驱动（autoAdvance=False）；置 1 则改由引擎启发式自驱，作对照/兜底。
        "autoAdvance": os.environ.get("VMT_MAPART_PRINTER_AUTOADVANCE", "0") in ("1", "true", "True"),
        "skipExisting": True,
        "reconcileOnStart": True,
        "tickIntervalMs": _i("VMT_MAPART_PRINTER_TICK_MS", 10),
        "placeIntervalMs": _i("VMT_MAPART_PRINTER_PLACE_MS", 0),
        # 需求 1.1：S 型带状扫描（Node 引擎按带组织候选；X/Z 水平面，奇带 +Z、偶带 -Z）
        "bandScan": _b("VMT_MAPART_BAND_SCAN", True),
        "bandRadius": _i("VMT_MAPART_BAND_RADIUS", 4),
        "bandStep": _i("VMT_MAPART_BAND_STEP", 0) or None,  # 0 → null → 2R+1；显式 2R 可留 1 格重叠
        "bandMargin": _i("VMT_MAPART_BAND_MARGIN", 0),
        # ── 条带扫掠 S 型（strip_sweep，2026-12-12 接入生产）──
        #   默认 stripSweep=False（不影响现有 region/greedy 行为）；strip_sweep 路径模式下由
        #   协调器逐区下发作业时强制置 True，并透传以下参数。参数与引擎 DEFAULT_OPTIONS 同名。
        "stripSweep": _b("VMT_MAPART_STRIP_SWEEP", False),
        "stripBandAxis": os.environ.get("VMT_MAPART_STRIP_BAND_AXIS", "auto"),
        "stripStandOffset": _i("VMT_MAPART_STRIP_STAND_OFFSET", 1),
        "stripAdvance": _i("VMT_MAPART_STRIP_ADVANCE", 0),
        "stripMoveTimeoutMs": _i("VMT_MAPART_STRIP_MOVE_TIMEOUT_MS", 10000),
    }


async def _fetch_bot_inventory(client, bot_id: str, bot_name: str = "") -> Optional[dict]:
    """统一读取单个 mineflayer bot 背包与血量/饥饿快照（供前端 BotInventoryPanel 使用）。"""
    if client is None:
        return None
    try:
        fn = getattr(client, "get_inventory_snapshot", None)
        if fn is None:
            return None
        snap = await fn(inventory_id=0)
        d = (snap.get("data", snap) if isinstance(snap, dict) else {}) or {}
        raw_items = d.get("items") or []
        items = []
        used_main = set()
        total_items = 0
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            slot = it.get("slot")
            cnt = int(it.get("count") or 0)
            nm = str(it.get("type") or it.get("name") or "")
            if cnt <= 0 or not nm:
                continue
            if isinstance(slot, int) and 0 <= slot < 36:
                used_main.add(slot)
            total_items += cnt
            items.append({"slot": slot, "name": nm, "type": nm, "count": cnt})
        health = None
        food = None
        try:
            ps = getattr(client, "get_player_state", None)
            if ps is not None:
                st = await ps()
                pd = (st.get("data", st) if isinstance(st, dict) else {}) or {}
                health = pd.get("health")
                food = pd.get("food")
        except Exception:
            pass
        return {
            "bot_id": bot_id,
            "bot_name": bot_name or bot_id,
            "items": items,
            "total_items": total_items,
            "empty_slots": max(0, 36 - len(used_main)),
            "total_slots": 36,
            "health": health,
            "food": food,
        }
    except Exception:
        return None


# ────────────────────────────── 4) 平面移动驱动协调器（B-移动-1） ──────────────────────────────


def _select_hole_region_ids(db_stats: dict) -> list:
    """2026-12-21 补坑优先：从 count_placed_by_region 统计选出「已开工但有缺口」的区号。

    0 < placed < total → 该区建过（不是未开工的新区）但还有 placed=False 的未建造格。
    只选这些区做补坑优先，未开工区（placed=0）不选。
    """
    try:
        return sorted(
            int(i) for i, (p, t) in (db_stats or {}).items()
            if int(t or 0) > 0 and 0 < int(p or 0) < int(t)
        )
    except Exception:
        return []


class MapArtSweeperCoordinator:
    """单 bot 打印机承接协调器：引擎放置 + Python 前沿爬行 + 进度桥接。

    对外接口与 core/map_art 协调器保持最小兼容（供 API 复用）：
      - ``await start(bot_mcps)`` / ``await pause()`` / ``await resume()`` / ``await stop()``
      - ``activity``（ActivityLog，供 ``_coord_logs`` 读取）
      - ``build_mode == "printer"``
      - ``live_progress()``（供 get_task 回填实时 placed）
    """

    build_mode = "printer"

    def __init__(
        self,
        *,
        task_id: str,
        task,
        targets: Optional[list[dict]] = None,
        bot_id: str,
        bot_name: str,
        client,
        plugin=None,
        auto_advance: Optional[bool] = None,
        poll_ms: int = 500,
        move_interval_ms: int = 1200,
        persist: bool = True,
        stall_timeout_s: Optional[float] = None,
        missing_timeout_s: Optional[float] = None,
        sleep: Optional[Callable[[float], Awaitable[None]]] = None,
        settings=None,
        supply_config: Optional[dict] = None,
        supply_boxes: Optional[dict] = None,
        food_config: Optional[dict] = None,
        food_boxes: Optional[list] = None,
        region_mode: Optional[bool] = None,
        region_size: Optional[int] = None,
        path_mode: Optional[str] = None,
        strip_engine_config: Optional[dict] = None,
        sleep_point: Optional[tuple[int, int, int]] = None,
        task_total: Optional[int] = None,
        streaming: bool = False,
    ) -> None:
        self.task_id = task_id
        # ⚠️ 不能持有请求 session 的 ORM 对象（control 里 commit 后属性过期 →
        #   后台访问触发 DetachedInstanceError，导致 build_progress 每次静默失败）。
        #    在 init 时快照成普通值。
        self.task = None
        self._streaming = bool(streaming)
        self._task_total = int(
            task_total if task_total is not None
            else (getattr(task, "total_blocks", 0) or 0)
        )
        self._loader = None
        if self._streaming:
            # 流式：不常驻全量 targets；逐区懒加载由 loader 负责。
            from vmtools_next.core.map_art.stream_targets import RegionTargetLoader
            self.targets = []
            self._loader = RegionTargetLoader(task_id)
        else:
            # A12：统一 total 口径为「真实目标数」（build_targets 已过滤 air_like，
            # 可能与 DB 的 parser total_blocks 略有差异），避免进度永远到不了 100%。
            self.targets = [dict(t) for t in (targets or []) if "x" in t and "y" in t and "z" in t]
            for t in self.targets:
                t["x"] = int(t["x"]); t["y"] = int(t["y"]); t["z"] = int(t["z"])
            if self.targets:
                self._task_total = len(self.targets)
        self.bot_id = bot_id
        self.bot_name = bot_name or bot_id
        self.client = client
        self.plugin = plugin
        self._auto_advance = (default_engine_config()["autoAdvance"]
                              if auto_advance is None else bool(auto_advance))
        self.poll_ms = max(120, int(poll_ms))
        self.move_interval_ms = max(200, int(move_interval_ms))
        self._persist = bool(persist)
        self._sleep = sleep or (lambda s: asyncio.sleep(s))

        self.activity = ActivityLog(task_id)
        self._paused = asyncio.Event()
        self._paused.set()
        self._stop = asyncio.Event()
        self._run_task: Optional[asyncio.Task] = None
        self._paused_by_user = False
        self._completed = False
        self._final_status: Optional[str] = None
        self._last_status: dict = {}
        self._last_payload: dict = {}

        self._done_baseline: Optional[int] = None
        self._started_at = 0.0
        self._last_move_ts = 0.0
        self._last_db_sync_ts = 0.0
        self._stall = 0
        self._fix_count = 0

        # M2：停滞/缺料超时升级（可配置）。
        def _f(env_key: str, dflt: float, override: Optional[float]) -> float:
            if override is not None:
                return float(override)
            try:
                return float(os.environ.get(env_key, dflt))
            except Exception:
                return dflt
        self._stall_timeout_s = _f("VMT_MAPART_PRINTER_STALL_TIMEOUT", 180.0, stall_timeout_s)
        self._missing_timeout_s = _f("VMT_MAPART_PRINTER_MISSING_TIMEOUT", 120.0, missing_timeout_s)
        self._last_done = 0
        self._last_progress_ts = 0.0
        self._missing_since: Optional[float] = None
        self._recover_fail = 0

        # 流式下三份全量索引退化为空容器（仅冷路径兜底/展示用），避免 47 万级再物化。
        if self._streaming:
            self._target_keys = set()
            self._target_block_by_key = {}
        else:
            self._target_keys = {(t["x"], t["y"], t["z"]) for t in self.targets}
            self._target_block_by_key = {
                (t["x"], t["y"], t["z"]): str(t.get("block") or "placed")
                for t in self.targets
            }
        self._bounds = self._compute_bounds()
        # 滚动前沿：已确认为已完成的目标 key 缓存，扫描时直接跳过（不再读世界），
        # 避免「近处已完成目标遮蔽远处未完成目标」导致误判无前沿（16×16 中段停滞根因）。
        self._done_cache: set = set()
        # M3：运行中已放坐标集合（供 /blocks/placed 高亮），与 _done_cache 同步。
        self._placed_coords = self._done_cache
        # 2026-12-13：增量已放置坐标待落库队列 + player_state 短缓存（去重每轮 3x WS 调用）
        self._placed_dirty: list = []
        self._cached_env: dict = {}
        self._cached_env_ts: float = 0.0
        self._sleep_point: Optional[tuple[int, int, int]] = sleep_point
        self._sleeping: bool = False
        self._recovering: bool = False
        self._reconnecting: bool = False
        self._recover_lock = asyncio.Lock()
        self._busy_depth: int = 0
        # 2026-12-13 修复（审查项1/4）：busy 事件独立计数与标志归属，避免与补货/死亡恢复业务标志互相踩踏；
        # _out_of_area_fail 用于越界恢复连续失败升级为环境守卫暂停。
        self._busy_food: int = 0
        self._busy_rescue: int = 0
        self._restock_busy_owned: bool = False
        self._recover_busy_owned: bool = False
        self._out_of_area_fail: int = 0
        self._sleep_task: Optional[asyncio.Task] = None
        self._ev_clients: list = []
        # 单次前沿扫描对「未知目标」的世界读取预算（done 目标走缓存不计入）。
        self._scan_budget = 96
        # L8：单趟前沿扫描内的世界读取短期缓存（同坐标复用，降低 WS 往返）。
        self._wcache: dict = {}
        # 卡死前沿跳过（2026-12-10 Phase2 边界#1）：若某个前沿目标连续多轮「已走到站位但
        # done 不增长」，判为当前方案不可放（如被站位格/参考面限制），临时拉黑一段时间，
        # 改找下一个前沿目标——防止死盯一个不可达目标无限循环、进度误算。
        self._last_frontier_key = None
        self._frontier_no_gain = 0
        self._last_done_seen = -1
        self._blacklist: dict = {}          # (x,y,z) -> 解禁时间(monotonic)
        # 确定性补放（Bug#8）：常规前沿爬行对少数「边缘/角落」死角（站位/参考面受限）放不上，
        # 当无前沿且停滞时，逐个 /tp 到「合法站位（含临时站进未放置的 air 目标格）」补放，
        # 保证满铺平面可 100% 覆盖（op 环境；真实服受限于无 op 则退化为跳过）。
        self._last_emergency_ts = 0.0

        # ── 补货 / 食物（复用 BotRuntime 的补货+食物实现）──
        # printer 引擎负责放置；缺料（引擎 status.missing 非空）时暂停引擎 →
        # 复用已通过 Phase1 验证的 BotRuntime._do_full_restock（save/go→取货→return）
        # 与 _food_monitor_loop（饱食/血量低→副手吃猪排，auto_food_enabled 守卫）。
        self._settings = settings
        self._supply_config = supply_config or {}
        self._supply_boxes = supply_boxes or {}
        self._food_config = food_config or {}
        self._food_boxes = food_boxes or []
        self._runtime = None
        self._restocking = False
        self._last_missing_check_ts = 0.0
        self._food_task: Optional[asyncio.Task] = None

        # ── 需求 A/D：按区块小区分批建造 + 蛇形覆盖寻路 ──
        def _envb(key: str, dflt: bool) -> bool:
            v = os.environ.get(key)
            if v is None:
                return dflt
            return str(v).strip().lower() in ("1", "true", "yes", "on")
        def _envi(key: str, dflt: int) -> int:
            try:
                return int(os.environ.get(key, dflt))
            except Exception:
                return dflt
        # 默认开启分区模式（需求 A/D）；置 0 回退旧「最近单目标贪心爬行」作对照
        self._region_mode = _envb("VMT_MAPART_REGION_MODE", True) if region_mode is None else bool(region_mode)
        self._region_size = (_envi("VMT_MAPART_REGION_SIZE", 32) if region_size is None else int(region_size))
        self._region_slot_budget = _envi("VMT_MAPART_REGION_SLOT_BUDGET", 30)
        # 小区内移动模式：snake（蛇形覆盖，需求 D）/ greedy（区内最近目标，吞吐更快）
        self._region_pattern = (os.environ.get("VMT_MAPART_REGION_PATTERN", "snake") or "snake").strip().lower()
        if self._region_pattern not in ("snake", "greedy"):
            self._region_pattern = "snake"
        # 2026-12-20 修复：原 _region_sweep 读取 _region_hold_max 但从未初始化（恒为 0.0），
        # 导致「自适应驻留」完全失效，引擎还在放块时 bot 就被 move_to 强行拖走兜圈。
        try:
            self._region_hold_max = max(0.0, float(os.environ.get("VMT_MAPART_REGION_HOLD_MAX_S", "4.0")))
        except Exception:
            self._region_hold_max = 4.0
        self._region_settle_done = 0
        self._region_settle_at = 0.0
        self._wcache_ts = 0.0
        self._wcache_sig = None
        # 每色直传 home 开关（默认取 supply_config.use_item_homes / 环境变量）
        self._use_item_homes = _envb(
            "VMT_MAPART_USE_ITEM_HOMES",
            bool(self._supply_config.get("use_item_homes", False)))
        self._regions: list = []
        self._region_snake: dict = {}       # region.index -> 蛇形 target 列表
        self._region_idx = 0
        self._region_batch_idx: dict = {}    # region.index -> 当前处理到第几批
        self._region_cursor: dict = {}       # region.index -> 蛇形游标（单调推进，防重扫）
        self._region_restock_done: set = set()  # (region.index, batch_idx) 已补货
        self._region_done: set = set()
        self._region_idle = 0
        self._region_last_key: Optional[int] = None
        self._region_emergency: set = set()
        self._region_entry_checked: set = set()   # 区入口「世界真值已完成」只判一次
        self._region_topups = 0          # 本区建造中 top-up 补货次数（防死循环）
        # 统计：补货次数/耗时、move_to 次数（旧 vs 新对比的硬数据来源）
        self._restock_trips = 0
        self._restock_elapsed_s = 0.0
        self._restock_log: list = []         # 每次补货台账（报告用）
        self._move_count = 0
        self._region_move_count = 0
        self._build_started_ts = 0.0
        self._region_plan_note = ""

        # ── 寻路推进模式（2026-12-12）：region（默认，现有前沿爬行）/ strip_sweep（逐区 strip 作业）──
        def _strip_setting(name: str, env_key: str, default):
            """settings 优先（已带类型/夹取）→ 环境变量 → 默认值。"""
            if self._settings is not None:
                v = getattr(self._settings, name, None)
                if v is not None:
                    return v
            return os.environ.get(env_key, default)

        def _sint(name: str, env_key: str, default: int, lo: int, hi: int) -> int:
            try:
                v = int(_strip_setting(name, env_key, default))
            except Exception:
                v = default
            return max(lo, min(hi, v))

        _pm = path_mode if path_mode is not None else _strip_setting("path_mode", "VMT_MAPART_PATH_MODE", "region")
        self._path_mode = str(_pm or "region").strip().lower()
        if self._path_mode == "strip":
            self._path_mode = "strip_sweep"
        if self._path_mode not in ("region", "strip_sweep", "strip_band"):
            self._path_mode = "region"
        self._strip_band_mode = (self._path_mode == "strip_band")
        self._strip_mode = (self._path_mode in ("strip_sweep", "strip_band"))
        self._strip_region_size = _sint("strip_region_size", "VMT_MAPART_STRIP_REGION_SIZE", 16, 8, 32)
        self._strip_band_width = _sint("strip_band_width", "VMT_MAPART_STRIP_BAND_WIDTH", 8, 3, 12)
        self._strip_segment_length = _sint("strip_segment_length", "VMT_MAPART_STRIP_SEGMENT_LEN", 64, 16, 256)
        _default_r = 4 if self._strip_band_mode else 3
        _default_step = self._strip_band_width if self._strip_band_mode else 6
        self._strip_band_radius = _sint("strip_band_radius", "VMT_MAPART_STRIP_BAND_RADIUS", _default_r, 1, 6)
        self._strip_band_step = _sint("strip_band_step", "VMT_MAPART_STRIP_BAND_STEP", _default_step, 0, 16)
        _axis = str(_strip_setting("strip_band_axis", "VMT_MAPART_STRIP_BAND_AXIS", "auto") or "auto").strip().lower()
        self._strip_band_axis = _axis if _axis in ("x", "z", "auto") else "auto"
        self._strip_advance = _sint("strip_advance", "VMT_MAPART_STRIP_ADVANCE", 3, 0, 64)
        self._strip_stand_offset = _sint("strip_stand_offset", "VMT_MAPART_STRIP_STAND_OFFSET", 1, 0, 2)
        self._strip_move_timeout_ms = _sint("strip_move_timeout_ms", "VMT_MAPART_STRIP_MOVE_TIMEOUT_MS", 10000, 100, 120000)
        # 逐区下发给 Node 的引擎配置：default_engine_config + 强制 stripSweep=true 并覆盖 strip 参数
        if strip_engine_config is not None:
            self._strip_engine_config = dict(strip_engine_config)
        else:
            self._strip_engine_config = default_engine_config()
        self._strip_engine_config.update({
            "stripSweep": True,
            "bandRadius": self._strip_band_radius,
            "bandStep": (self._strip_band_step or None),
            "stripBandAxis": self._strip_band_axis,
            "stripAdvance": self._strip_advance,
            "stripStandOffset": self._strip_stand_offset,
            "stripMoveMaxOffset": _sint("strip_move_max_offset", "VMT_MAPART_STRIP_MOVE_MAX_OFFSET", 0, 0, 3),
            "stripMoveTimeoutMs": self._strip_move_timeout_ms,
            "autoAdvance": False,
        })
        # 2026-12-13：任务级 supply_config.place_in_air 可覆盖「凭空放置」开关（无需改环境变量/重启）
        try:
            _pa = (self._supply_config or {}).get("place_in_air")
            if _pa is not None:
                self._strip_engine_config["placeInAir"] = bool(_pa)
        except Exception:
            pass
        self._strip_base_done = 0            # 已完成区累计真实放置数（跨区进度基线）
        self._strip_cur_region = None
        self._strip_region_stats: list = []  # 每区 {index, blocks, done, elapsed_s}
        self._strip_region_moves = 0
        # 2026-12-20：坐标级 DB 秒跳 + 大范围视野扫描缓存（避免重启后把已建区域从头跑一遍）
        self._db_done_regions: set = set()
        self._wide_scan_map: dict = {}
        self._wide_scan_ts: float = 0.0
        self._wide_scan_radius: int = max(32, min(512, int(os.environ.get("VMT_MAPART_WIDE_SCAN_RADIUS", "160") or 160)))
        self._wide_scan_y: Optional[int] = None

        # 2026-12-12：strip 每区开工复位方式。芒果生产无 /tp 权限 → 默认 ehomes：
        #   建开始时 /esethome dth 存动态锚点，区切换时 /ehomes dth 传回锚点再寻路到本区起点。
        #   可选 tp（需 op）/ off（不复位，纯寻路）。任务级 supply_config.strip_reset_mode 优先，
        #   其次环境变量 VMT_MAPART_STRIP_RESET（默认 ehomes）。
        try:
            _reset_cfg = (self._supply_config or {}).get("strip_reset_mode") or ""
        except Exception:
            _reset_cfg = ""
        self._strip_reset_mode = str(_reset_cfg or os.environ.get("VMT_MAPART_STRIP_RESET", "ehomes")).strip().lower()
        if self._strip_reset_mode == "auto":
            self._strip_reset_mode = (
                "tp" if os.environ.get("VMT_MAPART_STRIP_REGION_TP", "0") in ("1", "true", "True") else "ehomes")
        if self._strip_reset_mode not in ("tp", "ehomes", "off"):
            self._strip_reset_mode = "ehomes"
        self._strip_anchor_saved = False

        # ══════════════════════════════════════════════════════════════
        # 需求 1.1：S 型带状扫描（X/Z 水平面，严禁用 Y）
        #   bands = plan_bands(targets, radius=R 默认 4, step=2R+1 或 2R 重叠)
        #   暴露 current_band()/progress_version 供 B/C 的 2D 同步与 live_progress 使用。
        # ══════════════════════════════════════════════════════════════
        def _env_band_radius() -> int:
            try:
                return max(1, int(os.environ.get("VMT_MAPART_BAND_RADIUS", "4")))
            except Exception:
                return 4
        def _env_band_step():
            v = os.environ.get("VMT_MAPART_BAND_STEP")
            if v is None or str(v).strip() == "":
                return None
            try:
                return max(1, int(v))
            except Exception:
                return None
        self._band_radius: int = _env_band_radius()
        self._band_step = _env_band_step()
        self._band_margin: int = int(os.environ.get("VMT_MAPART_BAND_MARGIN", "0") or 0)
        self._bands: list = []
        self._last_xyz: Optional[tuple[float, float, float]] = None
        self._prev_pos: Optional[tuple[float, float, float]] = None
        self._last_band: Optional[tuple[int, int, int, int]] = None
        self._region_label: str = "unknown"
        self._action: str = "waiting"
        self._progress_version: int = 0
        self._version_done: int = -1
        # 建造区越界监测（需求 2.2）：投影包围盒 + margin 外扩的合法作业边界
        self._build_bounds = None
        try:
            if self._streaming:
                # 流式（§4.10.4 + 去重）：复用 __init__ 已算好的 self._bounds，
                # 避免重复一次全表 bounds 扫描（47 万各约 1.5–2.5s，且同步阻塞事件循环）。
                _b = self._bounds
                if _b:
                    from vmtools_next.core.dispatch_contract import (
                        BuildBounds, DEFAULT_BUILD_MARGIN,
                    )
                    _m = int(os.environ.get("VMT_MAPART_BUILD_MARGIN", str(DEFAULT_BUILD_MARGIN)))
                    self._build_bounds = BuildBounds.from_projection(
                        _b[0], _b[4], (_b[1] - _b[0] + 1), (_b[5] - _b[4] + 1), margin=_m)
            elif self.targets:
                xs = [t["x"] for t in self.targets]; zs = [t["z"] for t in self.targets]
                from vmtools_next.core.dispatch_contract import (
                    BuildBounds, DEFAULT_BUILD_MARGIN,
                )
                m = int(os.environ.get("VMT_MAPART_BUILD_MARGIN", str(DEFAULT_BUILD_MARGIN)))
                self._build_bounds = BuildBounds.from_projection(
                    min(xs), min(zs), (max(xs) - min(xs) + 1), (max(zs) - min(zs) + 1), margin=m)
        except Exception:
            self._build_bounds = None

        # ── 需求 1.4：CLI 结构化定时汇报（默认 12s，可配 10~15s）──
        try:
            self._log_interval_s: float = float(os.environ.get("VMT_MAPART_LOG_INTERVAL_S", "12"))
        except Exception:
            self._log_interval_s = 12.0
        self._last_report_ts: float = 0.0
        self._report_retries: int = 0

        # ── 需求 2.3：击退/死亡/断点 ──
        self._last_health: Optional[float] = None
        self._death_times: list = []           # 死亡事件时间戳（monotonic），用于死亡循环保护
        self._death_window_s: float = float(os.environ.get("VMT_MAPART_DEATH_WINDOW_S", "120"))
        self._death_threshold: int = int(os.environ.get("VMT_MAPART_DEATH_THRESHOLD", "3"))
        self._paused_by_death_loop: bool = False
        # 2026-12-12：环境/维度守卫失败暂停标志（与死亡循环分开，语义不同）
        self._paused_by_env_guard: bool = False
        self._recover_events: int = 0
        self._checkpoint_interval_s: float = 0.0
        try:
            if settings is not None:
                self._checkpoint_interval_s = float(getattr(settings, "checkpoint_interval_s", 30.0))
        except Exception:
            self._checkpoint_interval_s = 30.0
        if self._checkpoint_interval_s <= 0:
            self._checkpoint_interval_s = 30.0
        self._last_checkpoint_ts: float = 0.0
        self._store = None
        try:
            from vmtools_next.core.map_art.store import MapArtStore
            self._store = MapArtStore(task_id)
        except Exception:
            self._store = None

    # 供 API 兼容：`_coord_total_blocks` 读 total_blocks / _total_blocks
    @property
    def total_blocks(self) -> int:
        return int(self._task_total or 0)

    @property
    def loops(self) -> dict:
        return {}

    def _compute_bounds(self):
        """投影包围盒 (minx,maxx,miny,maxy,minz,maxz)。

        流式改造（§4.6）：流式下 ``self.targets`` 常驻为空，包围盒改由
        ``stream_targets.bounds(db)`` 从 DB 计算（与 build_targets 口径一致）。
        """
        if getattr(self, "_streaming", False):
            try:
                from vmtools_next.core.map_art.stream_targets import bounds as _bounds
                from vmtools_next.data.db import get_session_factory
                db = get_session_factory()()
                try:
                    return _bounds(db, self.task_id)
                finally:
                    db.close()
            except Exception as exc:
                logger.debug("[%s] streaming _compute_bounds failed: %s", self.task_id, exc)
                return None
        if not self.targets:
            return None
        xs = [t["x"] for t in self.targets]
        ys = [t["y"] for t in self.targets]
        zs = [t["z"] for t in self.targets]
        return (min(xs), max(xs), min(ys), max(ys), min(zs), max(zs))

    # ── 补货 / 食物（复用 BotRuntime）──
    def _get_runtime(self):
        """惰性构造一个 BotRuntime 仅用于补货/食物（printer 引擎负责放置）。

        - block_matrix 传空：补货前会预先设置 ``_region_materials``，故不会触发
          ``work_bounds()``（基类会 raise NotImplementedError）。
        - 注入真实 ``_area_bounds``（来自 self._bounds）与 ``_busy`` 回调，
          防止食物监控与打印引擎冲突、防止空区域判定误放行。
        """
        if self._runtime is not None:
            return self._runtime
        from vmtools_next.core.map_art.runtime import BotRuntime
        b = self._bounds or (0, 0, 0, 0, 0, 0)
        origin = (b[0], b[2], b[4])  # (minx, miny, minz)
        try:
            settings = self._settings
            rt = BotRuntime(
                bot_id=self.bot_id, bot_name=self.bot_name, task_id=self.task_id,
                block_matrix={}, origin_x=origin[0], origin_y=origin[1], origin_z=origin[2],
                mcp=self.client, settings=settings,
                activity=self.activity,
                supply_config=self._supply_config or None,
                supply_boxes=self._supply_boxes or None,
                food_config=self._food_config or None,
                food_boxes=self._food_boxes or None,
                sleep_point=self._sleep_point,
                on_busy_start=self._on_runtime_busy_start,
                on_busy_end=self._on_runtime_busy_end,
                # 2026-12-13 修复（双重死亡恢复冲突）：printer 模式下 deaths 由本协调器
                # _recover_after_death 统一处理，关闭 BotRuntime 自带的 handle_death，
                # 避免 /back + 降级链与协调器抢发传送/移动，导致复位不可靠、反复乱走。
                enable_death_handler=False,
            )
        except Exception as exc:
            logger.warning("[%s] 构造补货 runtime 失败：%s", self.task_id, exc)
            self._runtime = None
            return None
        # 把真实投影包围盒注入 rt._area_bounds，避免 block_matrix={} 导致 _near_build_area 对任意坐标返回 True
        if self._bounds is not None:
            x0, x1, _y0, _y1, z0, z1 = self._bounds
            w = float(max(0, x1 - x0))
            h = float(max(0, z1 - z0))
            margin = max(40.0, min(w, h) * 0.10)
            rt._area_bounds = ((x0 + x1) / 2.0, (z0 + z1) / 2.0, w / 2.0 + margin, h / 2.0 + margin)
        # 预置区域材料需求（归一化 item → 需求块数），使 _do_full_restock 跳过 work_bounds()。
        from vmtools_next.core.map_art_restock import RestockPlanner
        counts: dict[str, int] = {}
        if getattr(self, "_streaming", False):
            # 流式（§4.10.1）：用轻量 region 计划的 need 汇总，避免遍历全量 targets。
            from vmtools_next.core.map_art.stream_targets import plan_global_need
            counts = dict(plan_global_need(self._regions))
        else:
            for t in self.targets:
                item = RestockPlanner.normalize(t.get("item") or t.get("block") or "")
                if item:
                    counts[item] = counts.get(item, 0) + 1
        # 2026-12-28 R12-6：「剩余需求」口径 —— 扣掉已 placed 的方块（原 `_region_materials`
        # 是全场原始需求，把已完工颜色也算缺料 → 全量补货永远凑不齐）。查询失败回退旧口径，
        # 不阻断 runtime 构造。
        try:
            from vmtools_next.core.map_art.stream_targets import count_unplaced_need
            from vmtools_next.data.db import get_session_factory
            _sess = get_session_factory()()
            try:
                _rem = count_unplaced_need(_sess, self.task_id)
            finally:
                _sess.close()
            counts = _rem
        except Exception as _rem_err:
            logger.debug("[%s] count_unplaced_need 失败，回退原始需求: %s", self.task_id, _rem_err)
        rt._region_materials = counts
        self._runtime = rt
        return rt

    async def _on_runtime_busy_start(self, kind: str) -> None:
        """食物补给/进食/危机传送前暂停打印机，防止与引擎移动/发包冲突。

        2026-12-13 修复（审查项1）：busy 事件与协调器自身的补货(_maybe_restock)/死亡恢复
        (_recover_after_death) 复用 _restocking/_recovering 业务标志会相互踩踏。这里改用
        独立计数 _busy_food/_busy_rescue，并仅在本 busy 事件「首次」置起某标志时记归属，
        busy_end 只清理自己拥有的标志，避免清掉他人正在持有的状态。
        """
        self._busy_depth += 1
        if kind == "food":
            self._busy_food += 1
            if not self._restocking:
                self._restocking = True
                self._restock_busy_owned = True
        elif kind == "rescue":
            self._busy_rescue += 1
            if not self._recovering:
                self._recovering = True
                self._recover_busy_owned = True
        if self._busy_depth == 1:
            try:
                await self.client.printer_pause()
            except Exception:
                pass

    async def _on_runtime_busy_end(self, kind: str) -> None:
        self._busy_depth = max(0, self._busy_depth - 1)
        if kind == "food":
            self._busy_food = max(0, self._busy_food - 1)
            if self._busy_food == 0 and self._restock_busy_owned:
                self._restocking = False
                self._restock_busy_owned = False
        elif kind == "rescue":
            self._busy_rescue = max(0, self._busy_rescue - 1)
            if self._busy_rescue == 0 and self._recover_busy_owned:
                self._recovering = False
                self._recover_busy_owned = False
        self._last_progress_ts = time.monotonic()
        # 2026-12-13 修复（审查项1）：仅在确无睡觉/死亡恢复/重连/补货进行时才恢复引擎，
        # 防止「边睡/边传送/边恢复时仍放块」；只清理本 busy 事件拥有的标志。
        if self._busy_depth == 0 and not self._paused_by_user and not self._stop.is_set() \
                and not self._paused_by_env_guard and not self._paused_by_death_loop \
                and not self._sleeping and not self._recovering \
                and not self._reconnecting and not self._restocking:
            try:
                await self.client.printer_resume()
            except Exception:
                pass

    async def _compute_restock_needs(self) -> list:
        """按当前背包 vs 区域需求计算缺料（仅返回已配置潜影盒坐标的项）。"""
        rt = self._get_runtime()
        if rt is None:
            return []
        from vmtools_next.core.map_art_restock import RestockPlanner
        have: dict[str, int] = {}
        for mat in rt._region_materials or {}:
            try:
                have[mat] = await rt._check_inventory_level(mat)
            except Exception:
                have[mat] = 0
        planner = RestockPlanner(stacks_per_item=rt._restock_stacks)
        try:
            needs = planner.compute_needs(rt._region_materials or {}, have, rt._supply_boxes or {})
        except Exception as exc:
            logger.debug("[%s] compute_needs 失败：%s", self.task_id, exc)
            return []
        return [n for n in needs if n.boxes]

    async def _pause_if_restock_exhausted(self, rt, context: str = "补货") -> bool:
        """若补货 runtime 已判定「箱子确认空/放错料或连续 3 轮零收获」，暂停任务并推送清晰告警。"""
        if rt is None or not getattr(rt, "_restock_exhausted", False):
            return False
        items = list(getattr(rt, "_restock_exhausted_items", None) or [])
        detail = dict(getattr(rt, "_restock_exhausted_detail", None) or {})
        parts = [f"{it}: {detail[it]}" if it in detail else it for it in items]
        summary = "；".join(parts) if parts else "连续多轮补货无收获"
        reason = f"{context}失败已暂停（{summary}）"
        logger.error("[%s] %s", self.task_id, reason)
        self.activity.push("error", reason)
        await self._pause_for_env_guard(reason)
        return True

    async def _maybe_restock(self, st: dict) -> None:
        """引擎报告缺料时触发一次补货：暂停引擎 → 复用 _do_full_restock → 恢复引擎。"""
        if self._restocking or self._paused_by_user or getattr(self, "_paused_by_env_guard", False):
            return
        # 2026-12-13：补货前热加载最新补货配置（运行中改暂存/前往/返回指令即时生效）
        await self._refresh_supply_config()
        # 2026-12-12：补货前确保在建造维度（避免 save dth 存到错误世界 + 补货后回不来）
        if not await self._ensure_build_dimension("建造中缺料补货前"):
            self.activity.push("error", "缺料补货前无法回到建造维度，暂停任务")
            await self._pause_for_env_guard("缺料补货前维度复位失败")
            return
        missing = st.get("missing") or []
        if not missing:
            return
        now = time.monotonic()
        if now - self._last_missing_check_ts < 5.0:
            return
        self._last_missing_check_ts = now
        needs = await self._compute_restock_needs()
        if not needs:
            # 背包其实不缺（引擎 missing 缓存未清）→ 不需往返补货
            return
        rt = self._get_runtime()
        if rt is None:
            return
        self._restocking = True
        self.activity.push(
            "warn",
            f"引擎缺料（{len(needs)} 种，如 {'，'.join(n.item_id for n in needs[:4])}），暂停引擎去补货",
        )
        t0 = time.monotonic()
        try:
            try:
                await self.client.printer_pause()
            except Exception as exc:
                logger.debug("printer_pause(before restock) failed: %s", exc)
            trigger = needs[0].item_id
            ok = False
            try:
                ok = await rt._do_full_restock(trigger)
            except Exception as exc:
                logger.warning("[%s] 补货异常：%s", self.task_id, exc)
                self.activity.push("warn", f"补货异常：{exc}")
            skipped_cd = bool(getattr(rt, "_last_restock_skipped_cooldown", False))
            if not skipped_cd:
                el = time.monotonic() - t0
                self._restock_trips += 1
                self._restock_elapsed_s += el
                self._restock_log.append({
                    "trigger": trigger, "ok": bool(ok),
                    "exhausted": bool(getattr(rt, "_restock_exhausted", False)),
                    "elapsed_s": round(el, 1),
                })
            # 2026-12-20：若确认箱子空/放错或连续零收获 → 立即暂停任务（不再 resume 空转跳区）
            if await self._pause_if_restock_exhausted(rt, "缺料补货"):
                return
            # 补货后通知引擎清除缺失材料缓存与冷却，立即重新尝试放置
            try:
                cm = getattr(self.client, "printer_clear_missing", None)
                if cm is not None:
                    await cm()
            except Exception:
                pass
            # 补货后引擎仍需继续：恢复引擎（引擎会重试之前失败的目标）
            try:
                await self.client.printer_resume()
            except Exception as exc:
                logger.debug("printer_resume(after restock) failed: %s", exc)
            if skipped_cd:
                self.activity.push("debug", "补货处于冷却期内，稍后重试（不视为真缺料）")
            else:
                self.activity.push("info", "补货完成，已恢复引擎继续建造" if ok else "补货未完全成功，恢复引擎继续")
            # 引擎的 missing 缓存已清空，若本轮有收获则重置缺料超时计时（防止 90s 冷却撞上 120s 缺料超时）
            self._last_missing_check_ts = time.monotonic()
            if ok:
                self._missing_since = None
            elif not skipped_cd and self._missing_since is not None:
                self._missing_since = time.monotonic()
        finally:
            self._restocking = False

    def _start_food_monitor(self) -> None:
        """启动食物监控与夜晚自动睡觉协程（长跑几小时防饿死、防幻翼）。"""
        rt = self._get_runtime()
        if rt is None:
            return
        if self._food_task is None:
            try:
                self._food_task = asyncio.create_task(rt._food_monitor_loop())
            except Exception as exc:
                logger.debug("[%s] start food monitor failed: %s", self.task_id, exc)
        if self._sleep_point and self._sleep_task is None:
            try:
                self._sleep_task = asyncio.create_task(self._sleep_monitor_loop())
            except Exception as exc:
                logger.debug("[%s] start sleep monitor failed: %s", self.task_id, exc)

    async def _sleep_monitor_loop(self) -> None:
        """printer 模式夜晚/雷暴自动睡觉协程，与补货/恢复串行，避开幻翼与怪物。"""
        rt = self._get_runtime()
        if rt is None or not self._sleep_point:
            return
        slept_this_night = False
        interval = float(getattr(rt, "_sleep_check_interval", 10.0) or 10.0)
        n_start = int(getattr(rt, "_sleep_night_start", 12542) or 12542)
        n_end = int(getattr(rt, "_sleep_night_end", 23458) or 23458)
        try:
            while not self._stop.is_set():
                await self._sleep(interval)
                if self._stop.is_set():
                    break
                if self._paused_by_user or self._restocking or self._recovering \
                        or self._sleeping or self._reconnecting or not self._is_client_connected():
                    continue
                try:
                    st = await self.client.get_time_status()
                except Exception:
                    continue
                if not isinstance(st, dict) or not st.get("success"):
                    continue
                tod = st.get("time_of_day")
                if tod is None:
                    continue
                if self._norm_dim(st.get("dimension")) != "overworld":
                    slept_this_night = True
                    continue
                if st.get("is_sleeping"):
                    continue
                in_win = n_start <= tod <= n_end
                thunder = bool(st.get("is_raining")) and int(st.get("thunder_state") or 0) > 0
                if not in_win and not thunder:
                    slept_this_night = False
                    continue
                if slept_this_night:
                    continue
                slept_this_night = True
                self.activity.push("info", f"检测到夜晚（timeOfDay={tod}），暂停打印去睡觉以防幻翼/怪物")
                res = await self.force_sleep(self.bot_id)
                if not res.get("success"):
                    # 仅在确实未能入睡（非时间锁即时唤醒）且不在冷却时允许下轮再尝试一次
                    reason = str(res.get("reason") or res.get("error") or "")
                    if "not_night" not in reason and "bed_not_found" not in reason:
                        slept_this_night = False
        except asyncio.CancelledError:
            pass

    def _stop_monitors(self) -> None:
        try:
            if self._runtime is not None:
                self._runtime._stopped = True
        except Exception:
            pass
        for attr in ("_food_task", "_sleep_task"):
            task = getattr(self, attr, None)
            if task is not None:
                try:
                    task.cancel()
                except Exception:
                    pass
                setattr(self, attr, None)
        for cl, fn in list(self._ev_clients):
            try:
                off = getattr(cl, "off_event", None)
                if callable(off):
                    off(fn)
            except Exception:
                pass
        self._ev_clients.clear()

    # ══════════════════════════════════════════════════════════════
    # 需求 A（小区分批 + 每区批量补货）+ D（小区蛇形覆盖寻路）
    # ══════════════════════════════════════════════════════════════
    def _build_regions(self) -> None:
        """按「单区能一次装下」自适应小区尺寸切区（默认 32；5 区块≈80 会自动收缩/拆批）。"""
        if not self._region_mode or not self.targets:
            return
        try:
            from vmtools_next.core.map_art.region_planner import (
                plan_regions, region_size_for_capacity, snake_order_targets, band_order_targets,
            )
            size, note = region_size_for_capacity(
                self.targets, target_region_size=self._region_size,
                slot_budget=self._region_slot_budget)
            self._region_size = size
            self._region_plan_note = note
            self._regions = plan_regions(self.targets, region_size=size,
                                         slot_budget=self._region_slot_budget)
            # 需求 1.1：小区内按 S 型带顺序推进（X/Z 水平面，奇带 +Z、偶带 -Z 往返）；
            # band_order_targets 在单带内退化为按 z 行蛇形，与旧 snake_order 行为兼容。
            from vmtools_next.core.map_art.region_planner import plan_bands as _pb
            for r in self._regions:
                try:
                    self._region_snake[r.index] = band_order_targets(
                        r.targets, radius=self._band_radius, step=self._band_step,
                        margin=self._band_margin)
                    # 记录本区扫描带数量，便于状态/2D 高亮与漏块校验定位
                    if hasattr(r, "bands"):
                        r.bands = _pb(r.targets, radius=self._band_radius,
                                      step=self._band_step, margin=self._band_margin)
                except Exception:
                    self._region_snake[r.index] = snake_order_targets(r.targets)
            self.activity.push(
                "info",
                f"分区模式：{len(self._regions)} 个小区（{note}；每区 S 型带扫描覆盖，"
                f"每区开工前批量补货）")
        except Exception as exc:
            logger.warning("[%s] 构建小区失败，回退旧爬行：%s", self.task_id, exc)
            self._region_mode = False
            self._regions = []

    def _current_region(self):
        while self._region_idx < len(self._regions) and \
                self._regions[self._region_idx].index in self._region_done:
            self._region_idx += 1
        if self._region_idx >= len(self._regions):
            return None
        return self._regions[self._region_idx]

    def _advance_region(self, reg, residual: bool = False) -> None:
        self._region_done.add(reg.index)
        self._region_idx += 1
        self._region_idle = 0
        self._region_topups = 0
        self.activity.push(
            "info",
            f"小区#{reg.index} {'残差跳过' if residual else '完成'}（{reg.label()}）"
            f"——已推进到下一小区")

    async def _prewarm_region_wcache(self, targets: list) -> None:
        """用一次 scan_region_blocks 预填充 _wcache（带短 TTL 复用，避免每 450ms 狂扫 5 层）。"""
        if not targets or getattr(self.client, "scan_region_blocks", None) is None:
            self._wcache = {}
            return
        ys = {int(t["y"]) for t in targets}
        if len(ys) != 1:
            self._wcache = {}
            return
        y = next(iter(ys))
        xs = [int(t["x"]) for t in targets]
        zs = [int(t["z"]) for t in targets]
        x0, x1 = min(xs) - 2, max(xs) + 2
        z0, z1 = min(zs) - 2, max(zs) + 2
        if (x1 - x0 + 1) * (z1 - z0 + 1) > 8192:
            self._wcache = {}
            return
        sig = (x0, x1, z0, z1, y)
        now = time.monotonic()
        # 2026-12-20 优化：同区域 2s 内复用缓存（避免每 450ms 重复扫）；
        # 仍覆盖 (y-2..y+2) 5 层以完整匹配 _stand_candidates 的 dy∈(-1,0,1) 及 ground/head，避免回退逐格 WS 查询。
        if self._wcache and self._wcache_sig == sig and (now - self._wcache_ts) < 2.0:
            return
        self._wcache = {}
        for sy in (y - 2, y - 1, y, y + 1, y + 2):
            scan = await self._scan_region_world(x0, x1, z0, z1, sy)
            if scan is None:
                return
            for wx in range(x0, x1 + 1):
                for wz in range(z0, z1 + 1):
                    nm = scan.get((wx, wz))
                    self._wcache[(wx, sy, wz)] = _norm(nm) if nm is not None else "air"
        self._wcache_sig = sig
        self._wcache_ts = now

    async def _find_frontier_region(self, reg, pos, skip: Optional[set] = None):
        """小区内按**蛇形顺序**找下一个可放（未完成且有合法站位）目标。

        与全局 `_find_frontier`（最近距离）不同：这里严格按 boustrophedon 顺序推进。
        关键优化（2026-12-11）：维护**单调游标** ``_region_cursor``，只向前推进，
        避免每次轮询都从蛇形首目标重扫（否则 O(轮询×已放) 次世界读取，大图极慢）。
        游标推到小区末尾仍无可放 → 返回 None（由 _region_step 触发完成判定/残差补放）。
        """
        if pos is None:
            return None, None
        skip = skip or set()
        ordered = self._region_snake.get(reg.index) or reg.targets
        await self._prewarm_region_wcache(ordered)
        px, py, pz = pos[0], pos[1], pos[2]
        i = int(self._region_cursor.get(reg.index, 0))
        n = len(ordered)
        while i < n:
            t = ordered[i]
            key = (t["x"], t["y"], t["z"])
            if key in self._done_cache or key in skip:
                i += 1
                continue
            cur = await self._world(t["x"], t["y"], t["z"])
            if self._matches(t, cur):
                self._done_cache.add(key)
                i += 1
                continue
            stands = await self._stand_candidates(t)
            if not stands:
                i += 1       # 当前无合法站位（可能被未放置邻格限制）→ 先跳过，残差补放兜底
                continue
            stand = min(
                stands,
                key=lambda s: (s[0] + 0.5 - px) ** 2 + (s[1] + 0.5 - py) ** 2 + (s[2] + 0.5 - pz) ** 2,
            )
            self._region_cursor[reg.index] = i
            return stand, t
        self._region_cursor[reg.index] = n
        return None, None

    async def _region_unplaced(self, reg) -> list:
        """小区内「世界真值未放置」的目标。

        2026-12-12 优化：单层小区用 `scan_region_blocks` 一次批量读整片（1 次往返），
        替代逐格 get_world_block_at（每格一次往返）；多层/不支持批量时回退逐格读。
        """
        self._wcache = {}
        ordered = self._region_snake.get(reg.index) or reg.targets
        ys = {int(t["y"]) for t in ordered}
        if len(ys) == 1:
            y = next(iter(ys))
            xs = [int(t["x"]) for t in ordered]
            zs = [int(t["z"]) for t in ordered]
            scan = await self._scan_region_world(min(xs), max(xs), min(zs), max(zs), y)
            if scan is not None:
                out = []
                for t in ordered:
                    key = (t["x"], t["y"], t["z"])
                    if key in self._done_cache:
                        continue
                    nm = scan.get((int(t["x"]), int(t["z"])))
                    if nm is not None and self._matches(t, nm):
                        if key not in self._done_cache:
                            self._done_cache.add(key)
                            self._record_placed(key, t.get("block"))
                        continue
                    out.append(t)
                return out
        # 回退：逐格读（多层或客户端不支持批量扫描）
        out = []
        for t in ordered:
            key = (t["x"], t["y"], t["z"])
            if key in self._done_cache:
                continue
            cur = await self._world(*key)
            if self._matches(t, cur):
                self._done_cache.add(key)
                continue
            out.append(t)
        return out

    async def _region_complete(self, reg) -> bool:
        # 流式（§4.5 加固）：若本区 targets 尚未加载（空），绝不能判为「已完成」，
        # 否则加载失败/竞态会导致整区被静默跳过漏建。空 targets → 视为未完成。
        if getattr(self, "_streaming", False) and not getattr(reg, "targets", None):
            return False
        return not await self._region_unplaced(reg)

    async def _emergency_fill_region(self, reg) -> None:
        """小区内死角残差：逐个 /tp 到合法站位（含站进未放置 air 目标格）让引擎补放。"""
        if os.environ.get("VMT_MAPART_PRINTER_TP_FALLBACK", "0") not in ("1", "true", "True"):
            return
        rem = await self._region_unplaced(reg)
        if not rem:
            return
        cap = int(os.environ.get("VMT_MAPART_PRINTER_EMERGENCY_MAX", "64"))
        rem = rem[:cap]
        self.activity.push("warn", f"小区#{reg.index} 残差补放：{len(rem)} 个死角目标逐个 /tp 补放")
        for t in rem:
            stands = await self._emergency_stands(t)
            if not stands:
                continue
            stands.sort(key=lambda s: (0 if s[1] == t["y"] else 1))
            s = stands[0]
            try:
                await self.client.send_chat(f"/tp @s {s[0] + 0.5} {s[1]} {s[2] + 0.5}")
            except Exception as exc:
                logger.debug("region emergency tp failed %s: %s", s, exc)
            await self._sleep(0.7)
        self._last_emergency_ts = time.monotonic()

    async def _ensure_region_restock(self, reg, need: dict) -> bool:
        """小区开工前批量补货（暂停引擎 → BotRuntime.ensure_region_supply → 恢复引擎）。"""
        # 2026-12-13：补货前热加载最新补货配置（运行中改暂存/前往/返回/逐色指令即时生效）
        await self._refresh_supply_config()
        # 2026-12-12：补货前确保在建造维度（补货会 save dth / 传送仓库，错误维度会全跑偏）
        if not await self._ensure_build_dimension(f"区#{reg.index} 补货前"):
            self.activity.push("error", f"区#{reg.index} 补货前无法回到建造维度")
            await self._pause_for_env_guard(f"区#{reg.index} 补货前维度复位失败")
            return False
        rt = self._get_runtime()
        if rt is None:
            self.activity.push("warn", "补货 runtime 不可用，跳过本区补货")
            return False
        try:
            await self.client.printer_pause()
        except Exception as exc:
            logger.debug("printer_pause(before region restock) failed: %s", exc)
        # 需求 1.2：删除 `/clear @s`（生存服常被权限拒绝且触发反作弊）。改为——
        # 补货前 runtime.ensure_region_supply 已按 need-have 计算差额；此处仅在空闲槽
        # 不足阈值时丢弃「非本任务材料且不在工具/食物/建造材料白名单」的杂物，绝不清空背包。
        try:
            dropped = await rt._free_slots_if_needed()
            if dropped:
                self.activity.push(
                    "info", f"小区#{reg.index} 补货前清理杂物 {dropped} 种（背包空槽不足阈值）")
        except Exception as exc:
            logger.debug("free slots before region restock failed: %s", exc)
        _mode_label = (
            "逐色指令" if (getattr(rt, "_use_item_commands", False) and getattr(rt, "_item_commands", None))
            else ("逐色home" if self._use_item_homes else "锚点+走位")
        )
        self.activity.push(
            "warn",
            f"小区#{reg.index} 开工批量补货：{len(need)} 色 / {sum(int(v) for v in need.values())} 块"
            f"（{_mode_label}）")
        t0 = time.monotonic()
        stat: dict = {"ok": False}
        try:
            stat = await rt.ensure_region_supply(
                need, slot_budget=self._region_slot_budget,
                per_color_homes=bool(self._use_item_homes))
        except Exception as exc:
            logger.warning("[%s] 小区补货异常：%s", self.task_id, exc)
            self.activity.push("warn", f"小区补货异常：{exc}")
        el = time.monotonic() - t0
        self._restock_trips += 1
        self._restock_elapsed_s += el
        self._restock_log.append({
            "region": reg.index, "need": dict(need), "ok": bool(stat.get("ok")),
            "fetched": stat.get("fetched"), "homes": stat.get("used_homes"),
            "short": stat.get("short"), "exhausted": bool(stat.get("exhausted")),
            "elapsed_s": round(el, 1),
        })
        self.activity.push(
            "info" if stat.get("ok") else "warn",
            f"小区#{reg.index} 补货{'完成' if stat.get('ok') else '未完全'}"
            f"（取到 {sum((stat.get('fetched') or {}).values())} 块，{el:.1f}s）")
        if stat.get("exhausted") and not getattr(rt, "_restock_exhausted", False):
            rt._restock_exhausted = True
            rt._restock_exhausted_items = list((stat.get("exhausted_detail") or {}).keys())
            rt._restock_exhausted_detail = dict(stat.get("exhausted_detail") or {})
        if await self._pause_if_restock_exhausted(rt, f"区#{reg.index} 开工补货"):
            return False
        try:
            await self.client.printer_resume()
        except Exception as exc:
            logger.debug("printer_resume(after region restock) failed: %s", exc)
        return bool(stat.get("ok"))

    async def _maybe_region_topup(self, st: dict) -> None:
        """小区建造途中缺料 → 做一次区内 top-up 补货（补齐后再续建），避免 120s 缺料超时判失败。

        背景：小区开工「一次批量补货」可能因取整/放置重试/边界略欠而中途缺某色（如 lime 差 2）。
        直接在建造中按当前引擎 missing 补齐对应颜色（通常 1 次即可），而不是整区重建或超时失败。
        有次数上限（每区 ≤6 次），防仓库真空/坐标错误时死循环（仍由缺料超时兜底）。
        """
        if self._restocking or not self._region_mode:
            return
        missing = st.get("missing") or []
        if not missing:
            return
        # 2026-12-13：top-up 补货前热加载最新补货配置
        await self._refresh_supply_config()
        reg = self._current_region()
        if reg is None:
            return
        # 2026-12-12：top-up 补货前确保在建造维度
        if not await self._ensure_build_dimension(f"区#{reg.index} top-up 补货前"):
            self.activity.push("error", f"区#{reg.index} top-up 补货前无法回到建造维度")
            await self._pause_for_env_guard(f"区#{reg.index} top-up 补货前维度复位失败")
            return
        if getattr(self, "_region_topups", 0) >= 100:
            return
        now = time.monotonic()
        if now - self._last_missing_check_ts < 12.0:
            return
        self._last_missing_check_ts = now
        # 以「小区世界真值剩余目标」为准，按色统计剩余需求；清空背包后按剩余整体重取，
        # 彻底避免「背包被本区其它色占满 → 取不到少数色 → top-up 死循环」。
        from vmtools_next.core.map_art_restock import RestockPlanner
        from collections import Counter as _Counter
        rem = await self._region_unplaced(reg)
        if not rem:
            self._advance_region(reg)
            return
        cc: _Counter = _Counter()
        for t in rem:
            nk = RestockPlanner.normalize(t.get("item") or t.get("block") or "")
            if nk and nk != "air":
                cc[nk] += 1
        colors = {k: int(v) + 64 for k, v in cc.items() if v > 0}  # +64/色 缓冲
        if not colors:
            return
        rt = self._get_runtime()
        if rt is None:
            return
        self._restocking = True
        try:
            try:
                await self.client.printer_pause()
            except Exception:
                pass
            # 需求 1.2：删除 `/clear @s`。top-up 只补差额；必要时（空闲槽不足）丢非白名单杂物腾空间。
            try:
                dropped = await rt.drop_junk_items()
                if dropped:
                    self.activity.push(
                        "info", f"小区#{reg.index} top-up 前清理杂物 {dropped} 种（背包空槽不足）")
            except Exception as exc:
                logger.debug("free slots before topup failed: %s", exc)
            self.activity.push(
                "warn",
                f"小区#{reg.index} 建造中缺料（{'，'.join(colors)}），做一次区内 top-up 补货")
            stat = await rt.ensure_region_supply(
                colors, slot_budget=self._region_slot_budget,
                per_color_homes=bool(self._use_item_homes))
            self._restock_trips += 1
            self._region_topups = getattr(self, "_region_topups", 0) + 1
            self._restock_log.append({
                "region": reg.index, "topup": True, "need": colors,
                "ok": bool(stat.get("ok")), "fetched": stat.get("fetched"),
                "homes": stat.get("used_homes"),
                "exhausted": bool(stat.get("exhausted")),
            })
            self.activity.push(
                "info" if stat.get("ok") else "warn",
                f"小区#{reg.index} top-up {'完成' if stat.get('ok') else '未完全'}"
                f"（取到 {sum((stat.get('fetched') or {}).values())} 块）")
            if stat.get("exhausted") and not getattr(rt, "_restock_exhausted", False):
                rt._restock_exhausted = True
                rt._restock_exhausted_items = list((stat.get("exhausted_detail") or {}).keys())
                rt._restock_exhausted_detail = dict(stat.get("exhausted_detail") or {})
            if await self._pause_if_restock_exhausted(rt, f"区#{reg.index} top-up 补货"):
                return
            try:
                cm = getattr(self.client, "printer_clear_missing", None)
                if cm is not None:
                    await cm()
            except Exception:
                pass
            try:
                await self.client.printer_resume()
            except Exception:
                pass
            # 重置缺料超时计时，top-up 后给引擎重试时间
            self._missing_since = time.monotonic()
        except Exception as exc:
            logger.warning("[%s] region topup failed: %s", self.task_id, exc)
            try:
                await self.client.printer_resume()
            except Exception:
                pass
        finally:
            self._restocking = False

    async def _region_sweep(self, reg, st: dict) -> str:
        """小区内一次蛇形推进。返回 moved / waiting / none。"""
        now = time.monotonic()
        # 过期黑名单清理（防死盯不可达目标）
        if self._blacklist:
            for k in [k for k, t in self._blacklist.items() if t <= now]:
                self._blacklist.pop(k, None)
        if now - self._last_move_ts < self.move_interval_ms / 1000.0:
            return "waiting"
        done_now = int(st.get("done") or 0)
        # 自适应驻留：引擎仍在放置则原地等（不急着 move）→ 显著减少 move_to 次数
        settle_done = getattr(self, "_region_settle_done", 0)
        settle_at = getattr(self, "_region_settle_at", 0.0)
        hold_max = getattr(self, "_region_hold_max", 0.0)
        if done_now > settle_done and (now - settle_at) < hold_max:
            self._region_settle_done = done_now
            self._region_settle_at = now
            return "waiting"
        pos = await self._player_pos()
        if pos is None:
            return "waiting"
        await self._ensure_in_area()
        skip = set(self._blacklist.keys())
        stand, target = await self._find_frontier_region(reg, pos, skip=skip)
        if stand is None:
            return "none"
        self._last_move_ts = now
        self._last_region_target = (target["x"], target["y"], target["z"])
        moved = False
        try:
            res = await self.client.move_to(stand[0], stand[1], stand[2], max_offset=0, timeout_ms=8000)
            moved = bool(res and res.get("success"))
        except Exception as exc:
            logger.debug("region move_to failed (%s): %s", stand, exc)
        self._move_count += 1
        self._region_move_count += 1
        self._region_settle_done = done_now
        self._region_settle_at = now
        if moved:
            return "moved"
        # 寻路失败 → /tp 兜底（仅显式开启）
        if os.environ.get("VMT_MAPART_PRINTER_TP_FALLBACK", "0") in ("1", "true", "True"):
            try:
                await self.client.send_chat(
                    f"/tp @s {stand[0] + 0.5} {stand[1]} {stand[2] + 0.5}")
                await self._sleep(0.8)
            except Exception as exc:
                logger.debug("region tp fallback failed: %s", exc)
        return "moved"

    async def _find_nearest_in_region(self, reg, pos, skip: Optional[set] = None):
        """区内「最近目标」前沿（greedy 模式）：按到 bot 距离排序，取最近可站未完成目标。

        与旧全局贪心同策略，但**限定在当前小区**——既能像旧贪心一样高速吞吐（bot 始终
        在稠密未放区），又保证不会跑到别的小区（每区批量补货的前提）。作为 snake 的
        高速对照/大图加速选项（VMT_MAPART_REGION_PATTERN=greedy）。
        """
        if pos is None:
            return None, None
        skip = skip or set()
        await self._prewarm_region_wcache(reg.targets)
        px, py, pz = pos[0], pos[1], pos[2]
        ordered = sorted(
            reg.targets,
            key=lambda t: (t["x"] - px) ** 2 + (t["z"] - pz) ** 2,
        )
        for t in ordered:
            key = (t["x"], t["y"], t["z"])
            if key in self._done_cache or key in skip:
                continue
            cur = await self._world(t["x"], t["y"], t["z"])
            if self._matches(t, cur):
                self._done_cache.add(key)
                continue
            stands = await self._stand_candidates(t)
            if not stands:
                continue
            stand = min(
                stands,
                key=lambda s: (s[0] + 0.5 - px) ** 2 + (s[1] + 0.5 - py) ** 2 + (s[2] + 0.5 - pz) ** 2,
            )
            return stand, t
        return None, None

    async def _region_sweep_nearest(self, reg, st: dict) -> str:
        """greedy 模式的小区推进：移动到区内最近可站未完成目标。返回 moved/waiting/none。"""
        now = time.monotonic()
        if self._blacklist:
            for k in [k for k, t in self._blacklist.items() if t <= now]:
                self._blacklist.pop(k, None)
        if now - self._last_move_ts < self.move_interval_ms / 1000.0:
            return "waiting"
        pos = await self._player_pos()
        if pos is None:
            return "waiting"
        await self._ensure_in_area()
        stand, target = await self._find_nearest_in_region(reg, pos, skip=set(self._blacklist.keys()))
        if stand is None:
            return "none"
        self._last_move_ts = now
        self._last_region_target = (target["x"], target["y"], target["z"])
        moved = False
        try:
            res = await self.client.move_to(stand[0], stand[1], stand[2], max_offset=0, timeout_ms=8000)
            moved = bool(res and res.get("success"))
        except Exception as exc:
            logger.debug("region nearest move_to failed (%s): %s", stand, exc)
        self._move_count += 1
        self._region_move_count += 1
        if moved:
            return "moved"
        if os.environ.get("VMT_MAPART_PRINTER_TP_FALLBACK", "0") in ("1", "true", "True"):
            try:
                await self.client.send_chat(f"/tp @s {stand[0] + 0.5} {stand[1]} {stand[2] + 0.5}")
                await self._sleep(0.6)
            except Exception:
                pass
        return "moved"

    async def _region_step(self, st: dict) -> None:
        """分区模式主步：确保本区本批已补货 → 蛇形推进 → 区完成则进下一区。"""
        if not self._regions:
            return
        reg = self._current_region()
        if reg is None:
            return
        # 断点续建/重启 resume：本区若已在世界真值完成（引擎 reconcile 已放好），跳过不重复补货/覆盖。
        # 每区只判一次（避免每轮全量世界扫描）。
        if reg.index not in self._region_entry_checked:
            self._region_entry_checked.add(reg.index)
            if await self._region_complete(reg):
                self.activity.push("info", f"小区#{reg.index} 世界真值已完成，跳过（断点续建）")
                self._advance_region(reg)
                return
        batches = reg.batches or ([dict(reg.need)] if reg.need else [{}])
        bi = self._region_batch_idx.get(reg.index, 0)
        if bi >= len(batches):
            # 所有批次已建：以世界真值判定完成，否则做残差补放
            if await self._region_complete(reg):
                self._advance_region(reg)
                return
            if reg.index not in self._region_emergency:
                self._region_emergency.add(reg.index)
                await self._emergency_fill_region(reg)
                if await self._region_complete(reg):
                    self._advance_region(reg)
            else:
                # 残差补放后仍不齐 → 记录并推进（最终 _finalize 世界扫描兜底）
                self._advance_region(reg, residual=True)
            return
        # 本批补货（每区每批一次）
        if (reg.index, bi) not in self._region_restock_done:
            await self._ensure_region_restock(reg, batches[bi])
            self._region_restock_done.add((reg.index, bi))
        res = await (self._region_sweep_nearest(reg, st)
                     if self._region_pattern == "greedy" else self._region_sweep(reg, st))
        if res == "moved":
            self._region_idle = 0
            # 卡死前沿检测：同一目标连续多轮（引擎 done 不增长）→ 临时拉黑换下一个，
            # 之后由「none → 残差补放」兜底，绝不无限死盯一个不可达目标。
            done_now = int(st.get("done") or 0)
            tkey = getattr(self, "_last_region_target", None)
            if tkey is not None and tkey == getattr(self, "_region_last_key", None) \
                    and done_now <= getattr(self, "_region_last_done", -1):
                self._region_no_gain = getattr(self, "_region_no_gain", 0) + 1
            else:
                self._region_no_gain = 0
            self._region_last_key = tkey
            self._region_last_done = done_now
            if self._region_no_gain >= 4:
                self._blacklist[tkey] = time.monotonic() + 30.0
                self.activity.push(
                    "warn",
                    f"小区#{reg.index} 目标{tkey} 连续 {self._region_no_gain} 轮无进展，"
                    f"临时拉黑换下一个（防死循环）")
                self._region_no_gain = 0
                self._region_last_key = None
        elif res == "none":
            self._region_idle += 1
            if self._region_idle >= 2:
                self._region_idle = 0
                if await self._region_complete(reg):
                    self._advance_region(reg)
                    return
                if bi + 1 < len(batches):
                    # 本批材料已铺完（其余颜色在下一批）→ 进下一批取货
                    self._region_batch_idx[reg.index] = bi + 1
                    self._region_emergency.discard(reg.index)
                else:
                    # 最后一批仍不齐 → 残差补放
                    if reg.index not in self._region_emergency:
                        self._region_emergency.add(reg.index)
                        await self._emergency_fill_region(reg)
                        if await self._region_complete(reg):
                            self._advance_region(reg)

    # ── 生命周期接口 ──
    async def start(self, bot_mcps: Optional[dict] = None) -> None:
        if self._run_task is not None and not self._run_task.done():
            return
        self._started_at = time.monotonic()
        self._build_started_ts = self._started_at
        if self._strip_mode:
            # 条带扫掠模式：按小区切分大图，本协调器逐区装载 strip 作业并推进（不走 Python 前沿爬行）
            if getattr(self, "_streaming", False):
                # §10.4：plan_regions_from_db 是同步 DB 双趟扫描（47 万约 4s），放线程池避免阻塞事件循环。
                await asyncio.to_thread(self._build_strip_regions)
            else:
                self._build_strip_regions()
        else:
            self._build_regions()
        # 2026-12-20：strip 模式先给「当前扫描带」一个正确初始值（第一段），
        # 避免 start() 到首段装载之间 bands() 为空/回退旧竖带。
        if self._strip_mode and self._strip_cur_region is None and self._regions:
            self._strip_cur_region = self._regions[0]
        # 需求 1.1：构建 S 型扫描带（X/Z 水平面，奇带 +Z、偶带 -Z 往返）
        try:
            from vmtools_next.core.map_art.region_planner import plan_bands, bands_status
            # 2026-12-15 轻-1：流式用 DB 包围盒极值（_band_plan_source），否则 targets=[] → 0 条带
            self._bands = plan_bands(
                self._band_plan_source(), radius=self._band_radius, step=self._band_step,
                margin=self._band_margin)
            if self._bands:
                first, last = self._bands[0], self._bands[-1]
                self.activity.push(
                    "info",
                    f"S 型带状扫描：{len(self._bands)} 条带（R={self._band_radius}，"
                    f"步进={self._band_step or (2 * self._band_radius + 1)}，"
                    f"X 覆盖 [{first.x0}..{last.x1}]，奇带 +Z / 偶带 -Z）")
        except Exception as exc:
            logger.warning("[%s] 构建扫描带失败：%s", self.task_id, exc)
            self._bands = []
        # 需求 2.3：监听 Node 死亡/重连事件 → 暂停打印 + 等待恢复 + 回建造区 + 断点续建
        self._bind_client_events(self.client)
        if self._strip_mode:
            mode_label = (
                f"长条带直走（带宽 {self._strip_band_width}×段长 {self._strip_segment_length}）"
                if self._strip_band_mode
                else f"每区边长 {self._strip_region_size}"
            )
            self.activity.push(
                "info",
                f"打印机承接启动（{self._path_mode}）：{self._task_total} 目标 / bot={self.bot_id} / "
                f"{len(self._regions)} 个{'条带段' if self._strip_band_mode else '小区'}（{mode_label}，"
                f"R={self._strip_band_radius} standOffset={self._strip_stand_offset}）")
            self._run_task = asyncio.create_task(self._run_strip_regions())
        else:
            self.activity.push(
                "info",
                f"打印机承接启动：{self._task_total} 目标 / bot={self.bot_id} / "
                f"移动={'引擎autoAdvance' if self._auto_advance else (('小区'+getattr(self,'_region_pattern','snake')+'覆盖') if self._region_mode else 'Python最近目标爬行')}（方案B）",
            )
            self._run_task = asyncio.create_task(self._run())
        self._start_food_monitor()

    # ══════════════════════════════════════════════════════════════
    # 需求 1.1 / 1.9：向 B/C 暴露的带状扫描与进度接口（getattr 防御式调用）
    # ══════════════════════════════════════════════════════════════
    def current_band(self, bot_id: Optional[str] = None) -> Optional[tuple[int, int, int, int]]:
        """返回 Bot 当前所在扫描带的包围盒 (x0,z0,x1,z1)；无则 None（单 bot 忽略 bot_id）。

        2026-12-20 修复：strip_band / strip_sweep 逐区模式下，「当前扫描带」= 当前作业段
        （``_strip_cur_region``）的包围盒。旧逻辑走 ``plan_bands``（固定按 X 分带 → 永远是
        竖向长条），与 strip_band 的 ``walk_axis``（按长边自动选，本任务 1052×701 沿 X 横着
        扫、段为 64×8 横条）对不上；旧 ``_bands`` 还是全图 117 条一起返回，2D 预览会把
        整张图染上竖条。
        """
        if self._strip_mode:
            reg = getattr(self, "_strip_cur_region", None)
            if reg is None:
                return None
            try:
                return (int(reg.x0), int(reg.z0), int(reg.x1), int(reg.z1))
            except Exception:
                return None
        if self._last_band is not None:
            return self._last_band
        if self._last_xyz is not None and self._bands:
            try:
                from vmtools_next.core.map_art.region_planner import band_bounds_at
                return band_bounds_at(self._last_xyz[0], self._bands)
            except Exception:
                return None
        return None

    @property
    def progress_version(self) -> int:
        """进度版本号：每次新放置 +1（供 B/C 增量 diff）。"""
        return int(self._progress_version)

    def bands(self) -> list:
        """返回扫描带状态列表（供 2D 高亮）。

        2026-12-20 修复：逐区（strip_band / strip_sweep）只返回当前作业段，不再返回旧
        ``plan_bands`` 的全图 117 条竖带 —— 旧逻辑下 2D 预览的「当前扫描带」是竖向的，
        而 strip_band 实际按 ``walk_axis`` 横着扫（本任务 1052×701 → 沿 X，段为 64×8 横条）。
        非逐区模式（region / autoAdvance）维持原 ``bands_status(self._bands)`` 不变。
        """
        if self._strip_mode:
            reg = getattr(self, "_strip_cur_region", None)
            if reg is None:
                return []
            try:
                return [{
                    "index": int(getattr(reg, "index", 0) or 0),
                    "x0": int(reg.x0), "z0": int(reg.z0),
                    "x1": int(reg.x1), "z1": int(reg.z1),
                    "direction": int(getattr(reg, "direction", 1) or 1),
                }]
            except Exception:
                return []
        try:
            from vmtools_next.core.map_art.region_planner import bands_status
            return bands_status(self._bands)
        except Exception:
            return []

    def _band_plan_source(self) -> list:
        """给 ``plan_bands`` 的 x/z 极值样本。

        流式下 ``self.targets`` 常驻为空（§4.10.7）→ 直接传 ``plan_bands(self.targets)`` 得 0 条带
        → 2D 条带高亮为空（独立审核轻-1，2026-12-15 遗留清理）。流式改为用 DB 包围盒
        ``self._bounds`` 的 x/z 极值构造两个角点样本：``plan_bands`` 只取 x/z 的 min/max，
        与全量 targets 的带计划同口径，不物化任何 targets。
        """
        if getattr(self, "_streaming", False) and not self.targets:
            b = self._bounds
            if b is None:
                return []
            try:
                return [{"x": int(b[0]), "z": int(b[4])},
                        {"x": int(b[1]), "z": int(b[5])}]
            except Exception:
                return []
        return self.targets

    def _bump_progress_version(self, done: int) -> int:
        """按 new done 增加版本号（每次新放置 +1）。"""
        d = int(done or 0)
        if self._version_done < 0:
            self._version_done = d
        elif d > self._version_done:
            self._progress_version += (d - self._version_done)
            self._version_done = d
        return self._progress_version

    def _bind_client_events(self, client) -> None:
        if client is None or not hasattr(client, "on_event"):
            return
        try:
            client.on_event(self._on_bot_event_sweeper)
            self._ev_clients.append((client, self._on_bot_event_sweeper))
        except Exception as exc:
            logger.debug("[%s] register client event failed: %s", self.task_id, exc)

    def _is_client_connected(self) -> bool:
        if self.client is None:
            return False
        try:
            return bool(getattr(self.client, "is_connected", True))
        except Exception:
            return False

    def _record_placed(self, key: tuple[int, int, int], block_name: Optional[str] = None) -> None:
        bn = str(block_name or self._target_block_by_key.get(key) or "placed").split("[")[0]
        self._placed_dirty.append((int(key[0]), int(key[1]), int(key[2]), bn))

    def _action_for_state(self, state: str) -> str:
        """把引擎/协调器状态映射为 BotAction（building/restocking/returning/waiting/recovering/offline）。"""
        s = str(state or "").lower()
        if self._reconnecting or not self._is_client_connected():
            return "offline"
        if self._recovering or s in ("recovering", "paused_death"):
            return "recovering"
        if self._restocking or s in ("restocking",):
            return "restocking"
        if self._sleeping:
            return "waiting"
        if s in ("returning",):
            return "returning"
        if s in ("paused", "idle", "waiting", "pending"):
            return "waiting"
        if s in ("stopped", "cancelled"):
            return "offline"
        return "building"

    def _compute_region_label(self, pos: Optional[tuple[float, float, float]]) -> str:
        """按建造区边界 + 补货点判定 Bot 区域标签（build/supply/spawn/unknown）。"""
        if pos is None:
            return "unknown"
        try:
            from vmtools_next.core.dispatch_contract import region_label_for
            supply_points = []
            for boxes in (self._supply_boxes or {}).values():
                for b in (boxes or []):
                    supply_points.append((float(b[0]), float(b[2])))
            return region_label_for(
                float(pos[0]), float(pos[2]), self._build_bounds,
                supply_points=supply_points or None)
        except Exception:
            return "unknown"

    def _on_bot_event_sweeper(self, event_name: str, data: dict) -> None:
        """Node 事件回调：死亡/重连/断线 → 记录 + 触发恢复协程。"""
        try:
            if self._stop.is_set():
                return
            if event_name in ("bot_disconnected", "bot_kicked"):
                if not self._reconnecting and not self._paused_by_user:
                    asyncio.create_task(self._handle_disconnect_reconnect(
                        f"{event_name}: {(data or {}).get('reason', '')}"
                    ))
                return
            if event_name not in ("bot_death", "death"):
                return
            now = time.monotonic()
            self._death_times.append(now)
            # 仅保留窗口内的死亡记录
            self._death_times = [t for t in self._death_times if now - t <= self._death_window_s]
            self.activity.push(
                "warn", f"检测到 bot 死亡（{self._death_window_s:.0f}s 内第 {len(self._death_times)} 次）")
            if len(self._death_times) >= self._death_threshold:
                # 需求 2.3：短时间连续死亡达阈值 → 死亡循环保护，暂停告警记录原因
                asyncio.create_task(self._pause_for_death_loop())
                return
            if not self._recovering:
                asyncio.create_task(self._recover_after_death())
        except Exception as exc:
            logger.warning("[%s] sweeper death event error: %s", self.task_id, exc)

    async def _recover_after_death(self) -> None:
        """等待复活（校验位置/血量/维度）→ 回建造维度与建造区 → 恢复引擎断点续建。"""
        if self._recovering or self._stop.is_set():
            return
        async with self._recover_lock:
            if self._recovering or self._stop.is_set():
                return
            self._recovering = True
            try:
                try:
                    await self.client.printer_pause()
                except Exception:
                    pass
                self.activity.push("warn", "bot 死亡：已暂停放置，等待复活（校验位置/血量/维度）")
                self._recover_events += 1
                self._report_retries = self._recover_events
                env = await self._wait_respawn(60.0)
                if self._stop.is_set():
                    return
                if not env.get("online"):
                    self.activity.push("error", "死亡后 60s 未检测到复活（或无法读取位置），暂停等待人工处理")
                    await self._pause_for_env_guard("死亡后未复活/位置未知")
                    return
                self.activity.push(
                    "info", f"已复活：维度={env.get('dim')} 位置={env.get('pos')} 血量={env.get('health')}")
                # 2026-12-13（用户要求）：死亡重生后，先用「返回工作位置」指令（默认 /ehomes dth）复位
                # 到建造点；到位则跳过后续寻路启发式，未到位再走维度/区域兜底。
                if await self._return_to_work_position("死亡重生后"):
                    self.activity.push("info", "死亡重生后已用返回工作位置指令复位回建造点")
                else:
                    self.activity.push("warn", "死亡重生后用返回工作位置指令未确认到位，继续按维度/区域复位兜底")
                # 1) 若不在建造维度 → 跨维度传送回建造点
                if not await self._ensure_build_dimension("死亡复活后"):
                    self.activity.push("error", "死亡复活后无法回到建造维度，暂停等待人工处理")
                    await self._pause_for_env_guard("死亡复活后维度复位失败")
                    return
                # 2) 回建造区（_ensure_in_area 内含维度守卫 + 寻路/ehomes 坐标复位）
                moved = False
                for _ in range(3):
                    if await self._ensure_in_area():
                        moved = True
                        break
                    await self._sleep(1.0)
                if not moved:
                    self.activity.push("error", "死亡复活后多次仍无法回建造区，暂停等待人工处理")
                    await self._pause_for_env_guard("死亡复活后回建造区失败")
                    return
                # 3) 恢复前再确认维度正确，防传送抖动，并清理缺料缓存（死亡可能清空了背包）
                if not await self._ensure_build_dimension("死亡恢复复位后"):
                    await self._pause_for_env_guard("死亡恢复后维度校验失败")
                    return
                self._last_health = env.get("health")
                self._prev_pos = None
                self._last_progress_ts = time.monotonic()
                try:
                    cm = getattr(self.client, "printer_clear_missing", None)
                    if cm is not None:
                        await cm()
                except Exception:
                    pass
                if not self._paused_by_user and not self._stop.is_set():
                    try:
                        await self.client.printer_resume()
                    except Exception:
                        pass
                self.activity.push("info", "死亡恢复完成，已回到建造区并从断点续建")
            except Exception as exc:
                logger.warning("[%s] recover_after_death error: %s", self.task_id, exc)
                await self._pause_for_env_guard(f"死亡恢复异常：{exc}")
            finally:
                self._recovering = False

    async def _handle_disconnect_reconnect(self, reason: str = "") -> bool:
        """长跑容错：bot 断线/重启后自动等待会话池新 client，重新下发未完成目标并断点续建。"""
        if self._reconnecting or self._stop.is_set():
            return False
        self._reconnecting = True
        self._action = "offline"
        try:
            self.activity.push("warn", f"检测到 bot 断线（{reason or '连接关闭'}），等待自动重连并从断点续建…")
            try:
                from vmtools_next.main import get_pool_for_engine
                pool = get_pool_for_engine("mineflayer")
            except Exception:
                pool = None
            if pool is None:
                # 单元测试/无会话池环境：短暂等待后交上层环境守卫处理
                await self._sleep(0.5)
                if self._is_client_connected():
                    return True
                await self._pause_for_env_guard(f"bot 断线且无法重连（{reason}）")
                return False

            wait_s = float(os.environ.get("VMT_MAPART_RECONNECT_WAIT_S", "300"))
            deadline = time.monotonic() + max(5.0, wait_s)
            new_client = None
            while time.monotonic() < deadline and not self._stop.is_set():
                c = pool.get_client(self.bot_id)
                if c is not None and getattr(c, "is_connected", False):
                    try:
                        st = await c.get_player_state()
                        d = (st.get("data", st) if isinstance(st, dict) else {}) or {}
                        h = d.get("health")
                        if d.get("location") is not None and (h is None or h > 0):
                            new_client = c
                            break
                    except Exception:
                        pass
                await self._sleep(2.0)

            if self._stop.is_set():
                return False
            if new_client is None:
                await self._pause_for_env_guard(f"bot 断线超过 {int(wait_s)}s 未重连（{reason}）")
                return False

            # 切换为新连接并同步运行时
            if new_client is not self.client:
                self.client = new_client
                self._bind_client_events(new_client)
            if self._runtime is not None:
                self._runtime.mcp = new_client
            if self.plugin is not None and hasattr(self.plugin, "bind_task"):
                try:
                    self.plugin.bind_task(self.bot_id, self.task_id)
                except Exception:
                    pass
            self._wcache = {}
            self._prev_pos = None
            self._cached_env = {}
            self._cached_env_ts = 0.0

            # 校验重连后的维度与建造位置
            if not await self._ensure_build_dimension("重连恢复"):
                await self._pause_for_env_guard("bot 重连后无法回到建造维度")
                return False
            await self._ensure_in_area()

            # 对非 strip 模式：向新进程重载「剩余未完成目标」并继续；
            # strip 模式会在当前区退出后由外层重跑，或立即恢复当前区
            if not self._strip_mode:
                rem_targets = [
                    dict(t) for t in self.targets
                    if (t["x"], t["y"], t["z"]) not in self._done_cache
                ]
                if rem_targets and self.plugin is not None:
                    cfg = default_engine_config()
                    await self.plugin.start_from_targets(
                        targets=rem_targets, bot_id=self.bot_id,
                        engine_config=cfg, name=f"mapart:{self.task_id}:resume",
                    )
            self._last_progress_ts = time.monotonic()
            self._missing_since = None
            self._recover_events += 1
            self._report_retries = self._recover_events
            self.activity.push("info", f"bot 重连就绪（已切换新连接并复位建造区，续建剩余目标）")
            return True
        except Exception as exc:
            logger.warning("[%s] disconnect reconnect handler failed: %s", self.task_id, exc)
            await self._pause_for_env_guard(f"断线恢复异常：{exc}")
            return False
        finally:
            self._reconnecting = False

    async def _pause_for_death_loop(self) -> None:
        """死亡循环保护：置 PauseReason.PAUSED_BY_DEATH_LOOP 暂停告警，落库 pause_reason。"""
        if self._paused_by_death_loop:
            return
        self._paused_by_death_loop = True
        try:
            from vmtools_next.core.dispatch_contract import PauseReason
            reason = PauseReason.PAUSED_BY_DEATH_LOOP
        except Exception:
            reason = "PAUSED_BY_DEATH_LOOP"
        self._pause_reason = reason
        try:
            await self.client.printer_pause()
        except Exception:
            pass
        self.activity.push(
            "error",
            f"死亡循环保护：{self._death_window_s:.0f}s 内连续死亡 "
            f"{len(self._death_times)} 次（阈值 {self._death_threshold}），已暂停并记录 {reason}")
        # 落库 pause_reason（列由 B 迁移；缺失表/列时静默）
        if self._persist:
            try:
                from vmtools_next.data.db import get_session_factory
                from vmtools_next.data.models.build_map_art import MapArtTask
                Session = get_session_factory()
                s = Session()
                try:
                    t = s.query(MapArtTask).filter(MapArtTask.task_id == self.task_id).first()
                    if t is not None:
                        t.status = "paused"
                        if hasattr(t, "pause_reason"):
                            t.pause_reason = reason
                        t.error_message = f"死亡循环保护：{reason}"
                        s.commit()
                finally:
                    s.close()
            except Exception as exc:
                logger.warning("[%s] 写 pause_reason 失败：%s", self.task_id, exc)
        # 结束运行循环（不判 failed，保留为暂停，等待人工确认后重启）
        self._stop.set()
        self._paused.set()
        self._stop_monitors()
        try:
            if self.plugin is not None and hasattr(self.plugin, "unbind_task"):
                self.plugin.unbind_task(self.bot_id)
        except Exception:
            pass
        try:
            from vmtools_next.core.map_art.registry import resolve_coordinator, unregister_coordinator
            if resolve_coordinator(self.task_id) is self:
                unregister_coordinator(self.task_id)
        except Exception:
            pass

    async def _write_checkpoint(self) -> None:
        """需求 2.3：checkpoint 定期落盘（已完成方块/区块索引/材料消耗/当前状态）。

        流式改造（§4.7）：material_consumed 改为一条 DB 聚合（GROUP BY expected_block WHERE placed=1），
        不再遍历全量 self.targets（流式下 targets 常驻为空），且台账更准（真实已放按颜色计数）。
        """
        try:
            st = self._last_status or {}
            done = int(st.get("done") or 0)
            material_consumed: dict = {}
            try:
                from sqlalchemy import func
                from vmtools_next.data.models.build_map_art import MapArtBlockState
                from vmtools_next.data.db import get_session_factory
                from vmtools_next.core.map_art_restock import RestockPlanner
                db = get_session_factory()()
                try:
                    rows = (
                        db.query(MapArtBlockState.expected_block, func.count())
                        .filter(
                            MapArtBlockState.task_id == self.task_id,
                            MapArtBlockState.placed.is_(True),
                        )
                        .group_by(MapArtBlockState.expected_block)
                        .all()
                    )
                finally:
                    db.close()
                cnt: dict = {}
                for eb, c in rows:
                    nk = RestockPlanner.normalize(str(eb or "").split("[")[0])
                    if nk and nk != "air":
                        cnt[nk] = cnt.get(nk, 0) + int(c or 0)
                material_consumed = cnt
            except Exception:
                material_consumed = {}
            payload = {
                "build_mode": "printer",
                "placed_total": done,
                "current_region": getattr(self._current_region(), "index", None) if self._regions else None,
                "current_band": self.current_band(),
                "region_label": self._region_label,
                "action": self._action,
                "progress_version": self._progress_version,
                "restock_trips": self._restock_trips,
                "recover_events": self._recover_events,
                "material_consumed": material_consumed,
                "status": self._last_status.get("state") if isinstance(self._last_status, dict) else None,
            }
            if self._store is not None:
                self._store.save_progress(payload)
        except Exception as exc:
            logger.debug("[%s] write checkpoint failed: %s", self.task_id, exc)

    async def _abort_active_io(self, *, stop_permanent: bool = False) -> None:
        """立即中止正在进行中的补货开箱、寻路与主循环（避免暂停/取消后 bot 仍继续动作）。"""
        rt = self._runtime
        if rt is not None:
            try:
                if stop_permanent:
                    rt._stopped = True
                    ev = getattr(rt, "_stop_requested", None)
                    if ev is not None:
                        ev.set()
                else:
                    pev = getattr(rt, "_paused", None)
                    if pev is not None:
                        pev.clear()
                restocker = getattr(rt, "_restocker", None)
                if restocker is not None:
                    restocker._aborted = True
            except Exception as exc:
                logger.debug("[%s] abort runtime flags failed: %s", self.task_id, exc)
        # 取消正在执行的 pathfinder 寻路（若 bot 正在 move_to，立即原地停下）
        cancel_fn = getattr(self.client, "cancel_pathing", None)
        if callable(cancel_fn):
            try:
                await cancel_fn()
            except Exception as exc:
                logger.debug("cancel_pathing failed: %s", exc)
        # 停止时直接取消主协程，立即打断仍在 await 开箱/传送/等待的补货流程
        if stop_permanent and self._run_task is not None and not self._run_task.done():
            cur = asyncio.current_task()
            if self._run_task is not cur:
                self._run_task.cancel()
                try:
                    await asyncio.wait_for(asyncio.shield(self._run_task), timeout=2.0)
                except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                    pass

    async def pause(self) -> None:
        self._paused_by_user = True
        self._paused.clear()
        try:
            await self.client.printer_pause()
        except Exception as exc:
            logger.debug("printer_pause failed: %s", exc)
        await self._abort_active_io(stop_permanent=False)
        self.activity.push("info", "已暂停打印（并中止当前寻路/补货）")

    async def resume(self) -> None:
        self._paused_by_user = False
        self._last_progress_ts = time.monotonic()
        rt = self._runtime
        if rt is not None:
            try:
                pev = getattr(rt, "_paused", None)
                if pev is not None:
                    pev.set()
                restocker = getattr(rt, "_restocker", None)
                if restocker is not None:
                    restocker._aborted = False
            except Exception:
                pass
        self._paused.set()
        try:
            await self.client.printer_resume()
        except Exception as exc:
            logger.debug("printer_resume failed: %s", exc)
        self.activity.push("info", "已继续打印")

    async def stop(self) -> None:
        self._stop.set()
        self._paused.set()
        self._stop_monitors()
        try:
            await self.client.printer_stop()
        except Exception as exc:
            logger.debug("printer_stop failed: %s", exc)
        await self._abort_active_io(stop_permanent=True)
        await self._finalize(final_status="cancelled", reason="用户手动停止")

    async def force_sleep(self, bot_id: str) -> dict:
        """手动或定时触发睡觉：校验建造维度与位置 → 暂停打印引擎 → 睡觉往返 → 恢复引擎。"""
        if bot_id and bot_id != self.bot_id:
            return {"success": False, "error": f"Bot {bot_id} 不在该单 Bot 任务中"}
        rt = self._get_runtime()
        if rt is None:
            return {"success": False, "error": "补货/睡眠 runtime 不可用"}
        if not rt._sleep_point:
            return {"success": False, "error": "未配置睡觉床坐标（请先在设置面板保存睡觉点）"}
        if self._sleeping or rt._sleeping:
            return {"success": False, "reason": "bot 已在睡觉中"}
        if self._restocking or self._recovering or self._reconnecting:
            return {"success": False, "reason": "bot 正在补货/恢复中，稍后再睡"}
        if not await self._ensure_build_dimension("睡觉前"):
            return {"success": False, "error": "睡觉前不在建造维度且复位失败"}
        await self._ensure_in_area()
        self._sleeping = True
        try:
            await self.client.printer_pause()
        except Exception:
            pass
        try:
            await rt._do_sleep_cycle()
            await self._ensure_build_dimension("睡醒后")
            await self._ensure_in_area()
            self._last_progress_ts = time.monotonic()
            return {"success": True, "reason": "睡觉往返完成"}
        except Exception as exc:
            return {"success": False, "error": f"睡觉执行异常：{exc}"}
        finally:
            self._sleeping = False
            if not self._paused_by_user and not self._stop.is_set() \
                    and not self._paused_by_env_guard and not self._paused_by_death_loop:
                try:
                    await self.client.printer_resume()
                except Exception:
                    pass

    async def get_bot_inventory(self) -> list:
        """返回运行中 Bot 的背包/血量/饱食度快照（供 BotInventoryPanel 展示）。"""
        rec = await _fetch_bot_inventory(self.client, self.bot_id, self.bot_name)
        return [rec] if rec else []

    def live_progress(self) -> dict:
        """实时进度（供 B 的 /tasks/{id}/progress、2D 增量 diff 数据源）。

        已扩展含 ``version`` / ``bands`` / ``bots[].x/y/z/band/action`` / ``region_label``。
        """
        p = dict(self._last_payload or {})
        p.setdefault("version", int(self._progress_version))
        p.setdefault("bands", self.bands())
        p.setdefault("region_label", self._region_label)
        if not p.get("bots"):
            band = self.current_band()
            xyz = self._last_xyz or (None, None, None)
            p["bots"] = [{
                "bot_id": self.bot_id, "name": self.bot_name, "state": "waiting",
                "x": None if xyz[0] is None else round(float(xyz[0]), 2),
                "y": None if xyz[1] is None else round(float(xyz[1]), 2),
                "z": None if xyz[2] is None else round(float(xyz[2]), 2),
                "band": list(band) if band else None,
                "action": self._action, "region_label": self._region_label,
            }]
        return p

    def _task_view(self):
        from types import SimpleNamespace
        return SimpleNamespace(task_id=self.task_id, total_blocks=self._task_total)

    def emit_log_history(self, to_room: Optional[str] = None) -> None:
        """兼容 build_map_join 的回放调用（前端 join 房间时回放终端历史）。"""
        try:
            self.activity.emit_history(to_room)
        except Exception:
            pass

    # ── 世界读取 / 匹配 ──
    async def _world(self, x: int, y: int, z: int) -> str:
        key = (int(x), int(y), int(z))
        if key in self._wcache:
            return self._wcache[key]
        name = "air"
        try:
            r = await self.client.get_world_block_at(key[0], key[1], key[2])
            if isinstance(r, dict):
                if r.get("exists") is False:
                    name = "air"
                else:
                    name = _norm(r.get("name") or "air")
        except Exception:
            name = "air"
        self._wcache[key] = name
        return name

    def _matches(self, t: dict, world_name: str) -> bool:
        return _norm(world_name) == _norm(t.get("block"))

    async def _scan_region_world(self, x0: int, x1: int, z0: int, z1: int, y: int,
                                 *, skip_unloaded: bool = False, max_count: int = 200000):
        """批量读一片世界的 y 层方块（一次 WS 往返），返回 {(x,z): name}。

        用 client.scan_region_blocks（Node 侧一次遍历该片返回）替代逐格 get_world_block_at，
        大幅降低区末/残差/终态复核的 WS 往返开销（实测 32×32 复核从数百次往返降到每区 1 次）。
        skip_unloaded=True 时 Node 按 chunk 整块跳过未加载区块，适合大范围视野扫描。
        未加载 chunk 的格 block=None → 不计入（视为「未知」，由调用方按未确认处理，绝不误判完成）。
        客户端不支持（如单测 FakeClient）时返回 None，调用方回退逐格读。
        """
        fn = getattr(self.client, "scan_region_blocks", None)
        if fn is None:
            return None
        try:
            if skip_unloaded:
                r = await fn(int(x0), int(x1), int(z0), int(z1), int(y),
                             max_count=int(max_count), skip_unloaded=True)
            else:
                r = await fn(int(x0), int(x1), int(z0), int(z1), int(y))
        except TypeError:
            try:
                r = await fn(x_start=int(x0), x_end=int(x1), z_start=int(z0), z_end=int(z1), y=int(y))
            except Exception:
                return None
        except Exception:
            return None
        if not isinstance(r, dict) or not r.get("success"):
            return None
        out: dict = {}
        for b in (r.get("blocks") or []):
            try:
                nm = b.get("block")
                if nm is None:
                    continue
                out[(int(b["x"]), int(b["z"]))] = nm
            except Exception:
                continue
        return out

    def _flush_placed_now(self) -> int:
        """同步把 _placed_dirty 批量落库（供区完成/大范围扫描后立刻固化断点）。"""
        if not self._persist or not self._placed_dirty or self._store is None:
            return 0
        dirty = list(self._placed_dirty)
        try:
            norm_dirty = [
                (int(item[0]), int(item[1]), int(item[2]),
                 str(item[3]) if len(item) > 3 else self._target_block_by_key.get((int(item[0]), int(item[1]), int(item[2])), "placed"))
                for item in dirty
            ]
            n = self._store.flush_placed(norm_dirty, self.bot_id)
            if n and n > 0:
                del self._placed_dirty[:len(dirty)]
                return int(n)
        except Exception as exc:
            logger.debug("[%s] _flush_placed_now failed: %s", self.task_id, exc)
        return 0

    async def _wide_scan_sync_regions(self, pending_regions: list, *, force: bool = False) -> tuple[int, int, int]:
        """大范围视野扫描对账：一次扫完 Bot 当前已加载的全部区块，把已建好的方块立刻落库并跳过对应区。

        返回 (新跳过区数, 新跳过区总块数, 新落库方块数)。仅在单层地图画且客户端支持 scan_region_blocks 时生效。
        """
        if not pending_regions or self._bounds is None:
            return 0, 0, 0
        x0_all, x1_all, y0_all, y1_all, z0_all, z1_all = self._bounds
        if int(y0_all) != int(y1_all):
            return 0, 0, 0  # 多层结构不做单平面大范围跳过
        now = time.monotonic()
        if not force and self._wide_scan_map and (now - self._wide_scan_ts) < 15.0:
            return 0, 0, 0
        env = await self._player_env(fresh=True)
        pos = env.get("pos")
        if pos is None:
            return 0, 0, 0
        rad = int(self._wide_scan_radius)
        sx0 = max(int(x0_all), int(math.floor(pos[0])) - rad)
        sx1 = min(int(x1_all), int(math.ceil(pos[0])) + rad)
        sz0 = max(int(z0_all), int(math.floor(pos[2])) - rad)
        sz1 = min(int(z1_all), int(math.ceil(pos[2])) + rad)
        if sx0 > sx1 or sz0 > sz1:
            return 0, 0, 0
        y = int(y0_all)
        scan = await self._scan_region_world(
            sx0, sx1, sz0, sz1, y, skip_unloaded=True, max_count=250000)
        if not scan:
            return 0, 0, 0
        self._wide_scan_map = scan
        self._wide_scan_ts = now
        self._wide_scan_y = y

        # 2026-12-20 性能修复：
        #   筛选完全落在扫描盒且四角已加载的候选区；流式模式下不再逐区 aload+release
        #   （既避免上百次 DB 往返，也防止 release() 清空未完成区的 reg.need / reg.batches），
        #   改为单次坐标范围 SQL 命中 idx_mapart_bs_task_coord(task_id, x, z) 一次完成对账。
        candidates = []
        for reg in pending_regions:
            if reg.index in self._db_done_regions:
                continue
            rx0, rx1, rz0, rz1 = int(reg.x0), int(reg.x1), int(reg.z0), int(reg.z1)
            if rx0 < sx0 or rx1 > sx1 or rz0 < sz0 or rz1 > sz1:
                continue
            if (rx0, rz0) not in scan or (rx1, rz1) not in scan:
                continue
            candidates.append(reg)
        if not candidates:
            return 0, 0, 0

        skipped_regs = 0
        skipped_blocks = 0
        newly_recorded = 0
        if getattr(self, "_streaming", False) and self._persist:
            # 计算所有候选区的最小外接矩形，仅查 1 次 SQL
            cx0 = min(int(r.x0) for r in candidates)
            cx1 = max(int(r.x1) for r in candidates)
            cz0 = min(int(r.z0) for r in candidates)
            cz1 = max(int(r.z1) for r in candidates)

            def _scan_candidates_db():
                from vmtools_next.core.map_art.stream_targets import iter_box_block_states
                from vmtools_next.data.db import get_session_factory
                cell_size = 16
                grid: dict[tuple[int, int], list] = {}
                reg_state: dict[int, list] = {}
                for _r in candidates:
                    reg_state[int(_r.index)] = [True, 0, _r]  # [all_done, total_non_air, reg]
                    for gx in range(int(_r.x0) // cell_size, int(_r.x1) // cell_size + 1):
                        for gz in range(int(_r.z0) // cell_size, int(_r.z1) // cell_size + 1):
                            grid.setdefault((gx, gz), []).append(_r)
                to_flush: list[tuple[int, int, int, str]] = []
                db = get_session_factory()()
                try:
                    for tx, ty, tz, eb, db_placed in iter_box_block_states(
                        db, self.task_id, cx0, cx1, cz0, cz1
                    ):
                        name, _props = _split_block_state(eb)
                        if (not name) or (_norm(name) in AIR_LIKE) or name.endswith("air"):
                            continue
                        cands_at = grid.get((tx // cell_size, tz // cell_size))
                        if not cands_at:
                            continue
                        matched_reg = None
                        for _r in cands_at:
                            if int(_r.x0) <= tx <= int(_r.x1) and int(_r.z0) <= tz <= int(_r.z1):
                                matched_reg = _r
                                break
                        if matched_reg is None:
                            continue
                        st_entry = reg_state[int(matched_reg.index)]
                        st_entry[1] += 1
                        key = (tx, ty, tz)
                        if db_placed or key in self._done_cache:
                            continue
                        nm = scan.get((tx, tz))
                        if nm is not None and _norm(nm) == _norm(name):
                            to_flush.append((tx, ty, tz, name))
                        else:
                            st_entry[0] = False
                finally:
                    db.close()
                done_regs = [
                    (idx, entry[1])
                    for idx, entry in reg_state.items()
                    if entry[0] and entry[1] > 0
                ]
                return to_flush, done_regs

            try:
                to_flush, done_regs = await asyncio.to_thread(_scan_candidates_db)
            except Exception as exc:
                logger.debug("[%s] wide scan DB batch query failed: %s", self.task_id, exc)
                return 0, 0, 0
            for tx, ty, tz, name in to_flush:
                key = (tx, ty, tz)
                if key not in self._done_cache:
                    self._done_cache.add(key)
                    self._record_placed(key, name)
                    newly_recorded += 1
            for r_idx, r_total in done_regs:
                self._db_done_regions.add(r_idx)
                skipped_regs += 1
                skipped_blocks += r_total
        else:
            for reg in candidates:
                loaded_here = await self._ensure_region_loaded(reg)
                if not loaded_here or not reg.targets:
                    continue
                all_done = True
                reg_total = len(reg.targets)
                for t in reg.targets:
                    tx, ty, tz = int(t["x"]), int(t["y"]), int(t["z"])
                    key = (tx, ty, tz)
                    if key in self._done_cache:
                        continue
                    nm = scan.get((tx, tz))
                    if nm is not None and self._matches(t, nm):
                        self._done_cache.add(key)
                        self._record_placed(key, t.get("block"))
                        newly_recorded += 1
                    else:
                        all_done = False
                if all_done:
                    self._db_done_regions.add(reg.index)
                    skipped_regs += 1
                    skipped_blocks += reg_total

        if newly_recorded > 0:
            await asyncio.to_thread(self._flush_placed_now)
        if skipped_regs > 0 or newly_recorded > 0:
            self.activity.push(
                "info",
                f"大范围视野扫描（覆盖 {len(scan)} 格，半径 {rad}）：确认并保存 {newly_recorded} 块，"
                f"直接跳过 {skipped_regs} 个已完成区（{skipped_blocks} 块）")
        return skipped_regs, skipped_blocks, newly_recorded

    async def _status(self) -> dict:
        try:
            try:
                r = await self.client.printer_status(drain_placed=True)
            except TypeError:
                r = await self.client.printer_status()
            if isinstance(r, dict):
                st = r.get("status") or {}
                cells = st.get("placed_cells")
                if cells:
                    for c in cells:
                        try:
                            key = (int(c["x"]), int(c["y"]), int(c["z"]))
                            if key not in self._done_cache:
                                self._done_cache.add(key)
                                bn = str(c.get("block") or self._target_block_by_key.get(key) or "placed").split("[")[0]
                                self._placed_dirty.append((key[0], key[1], key[2], bn))
                        except Exception:
                            continue
                return st
        except Exception as exc:
            logger.debug("printer_status failed: %s", exc)
        return {}

    async def _player_pos(self):
        if self._cached_env and (time.monotonic() - self._cached_env_ts) < 0.45:
            p = self._cached_env.get("pos")
            if p is not None:
                return p
        env = await self._player_env(fresh=True)
        return env.get("pos")

    async def _player_snapshot(self):
        """一次读取玩家位置与血量（供带规划/越界/击退监测，减少重复 WS 往返）。"""
        try:
            r = await self.client.get_player_state()
            d = (r.get("data", r) if isinstance(r, dict) else {}) or {}
            loc = d.get("location") or {}
            pos = None
            if isinstance(loc, dict) and loc.get("x") is not None:
                pos = (float(loc["x"]), float(loc["y"]), float(loc["z"]))
            health = d.get("health")
            return pos, health
        except Exception:
            return None, None

    async def _maybe_report(self, done_n: int, total_n: int, st: dict) -> None:
        """需求 1.4：CLI 结构化定时汇报（默认 12s）。用 BuildLogSnapshot.to_line() 输出。"""
        now = time.monotonic()
        if self._log_interval_s <= 0 or (now - self._last_report_ts) < self._log_interval_s:
            return
        self._last_report_ts = now
        try:
            from vmtools_next.core.dispatch_contract import BuildLogSnapshot
            elapsed = max(0.001, now - (self._build_started_ts or self._started_at or now))
            new_done = max(0, int(done_n) - int(self._done_baseline or 0))
            rate = new_done / elapsed
            xyz = self._last_xyz or (0.0, 0.0, 0.0)
            snap = BuildLogSnapshot(
                task_id=self.task_id, bot_name=self.bot_name,
                x=xyz[0], y=xyz[1], z=xyz[2],
                placed=int(done_n), total=int(total_n),
                rate=rate, stage=self._action,
                retries=int(self._report_retries),
                region_label=self._region_label,
                ts=datetime.now(timezone.utc).strftime("%H:%M:%S"),
            )
            line = snap.to_line()
            logger.info(line)
            self.activity.push("info", line)
        except Exception as exc:
            logger.debug("[%s] report failed: %s", self.task_id, exc)

    async def _maybe_checkpoint(self) -> None:
        """需求 2.3：checkpoint 定期落盘（已完成方块/区块索引/材料消耗/当前状态）。"""
        now = time.monotonic()
        if self._checkpoint_interval_s <= 0 or (now - self._last_checkpoint_ts) < self._checkpoint_interval_s:
            return
        self._last_checkpoint_ts = now
        await self._write_checkpoint()

    def _is_pos_out_of_area(self, pos, env: Optional[dict] = None) -> tuple[bool, str]:
        """校验 bot 位置/高度/维度是否在合法建造范围（不含补货白名单位置）。"""
        env = env or {}
        dim = env.get("dim")
        if dim is not None and dim != self._build_world_kind():
            return True, f"维度错误({dim}≠{self._build_world_kind()})"
        if pos is None:
            return False, ""
        # 白名单：补货箱 / 睡觉床附近允许短时超出建造平台高度
        px, py, pz = float(pos[0]), float(pos[1]), float(pos[2])
        if self._sleep_point is not None:
            sx, sy, sz = self._sleep_point
            if abs(px - sx) <= 10 and abs(pz - sz) <= 10 and abs(py - sy) <= 6:
                return False, ""
        if self._region_label == "supply":
            return False, ""
        if self._region_label not in ("build", "supply"):
            return True, f"坐标越出建造区({self._region_label})"
        if self._bounds is not None:
            _x0, _x1, y0, y1, _z0, _z1 = self._bounds
            if py < float(y0) - 4.0 or py > float(y1) + 8.0:
                return True, f"高度越界(y={py:.1f} vs [{y0},{y1}])"
        return False, ""

    # ── 主循环 ──
    async def _run(self) -> None:
        try:
            await self._sleep(1.2)  # 等引擎完成 reconcile 进入 running
            # 2026-12-12：建造前环境/维度守卫
            if not await self._guard_build_env("建造前"):
                return
            self._last_progress_ts = time.monotonic()
            offline_ticks = 0
            while not self._stop.is_set():
                was_paused = not self._paused.is_set()
                await self._paused.wait()
                if was_paused:
                    self._last_progress_ts = time.monotonic()
                if self._stop.is_set():
                    break

                # 长跑容错：睡觉/恢复/重连期间保持安全挂起并冻结超时计时
                if self._sleeping or self._recovering or self._reconnecting:
                    self._last_progress_ts = time.monotonic()
                    await self._sleep(0.5)
                    continue

                if not self._is_client_connected():
                    offline_ticks += 1
                    self._last_progress_ts = time.monotonic()
                    if not await self._handle_disconnect_reconnect("轮询检测到连接断开"):
                        return
                    offline_ticks = 0
                    continue

                st = await self._status()
                self._last_status = st
                state = str(st.get("state") or "").lower()
                total_n = int(st.get("total") or self._task_total or len(self.targets))
                done_n = int(st.get("done") or 0)
                failed_n = int(st.get("failed") or 0)
                skipped_n = int(st.get("skipped") or 0)
                remaining_n = st.get("remaining")
                remaining_n = int(remaining_n) if remaining_n is not None else max(0, total_n - done_n)

                # ── 需求 1/2：刷新位置/扫描带/区域标签/动作 + 击退/越界监测 ──
                env = await self._player_env()
                pos, health = env.get("pos"), env.get("health")
                if not env.get("online"):
                    offline_ticks += 1
                    if offline_ticks >= 10 and not self._recovering and not self._restocking:
                        if self._reconnecting:
                            # 2026-12-13 修复（审查项2）：已有重连在进行（事件回调触发）→
                            # 等待其完成，勿重复调用拿到 False 而误判失败退出主循环。
                            self._last_progress_ts = time.monotonic()
                            await self._sleep(0.5)
                            continue
                        if not self._is_client_connected():
                            if not await self._handle_disconnect_reconnect("连续无法读取 bot 状态"):
                                return
                            offline_ticks = 0
                            continue
                else:
                    offline_ticks = 0

                prev_pos = self._prev_pos
                jump = 0.0
                if pos is not None:
                    self._last_xyz = pos
                    if self._bands:
                        try:
                            from vmtools_next.core.map_art.region_planner import band_bounds_at
                            self._last_band = band_bounds_at(pos[0], self._bands)
                        except Exception:
                            self._last_band = None
                    try:
                        self._region_label = self._compute_region_label(pos)
                    except Exception:
                        self._region_label = "unknown"
                    if prev_pos is not None:
                        jump = math.hypot(pos[0] - prev_pos[0], pos[2] - prev_pos[2])
                    self._prev_pos = pos
                self._action = self._action_for_state(state)
                # 击退/受击：血量短时明显下降，或非预期位移（单次采样水平位移 >10 格且非主动移动期间）
                # → 暂停发包 + 回建造区重校准路径回断点（不等待死亡）。
                health_drop = (health is not None and self._last_health is not None
                               and health < self._last_health - 5)
                unexpected_move = (jump > 10.0
                                   and (time.monotonic() - float(getattr(self, "_last_move_ts", 0.0) or 0.0)) > 1.5)
                if state == "running" and not self._restocking and not self._sleeping \
                        and not self._recovering and (health_drop or unexpected_move):
                    self.activity.push(
                        "warn",
                        (f"血量骤降（{self._last_health}→{health}）" if health_drop
                         else f"非预期位移（{jump:.1f} 格）") + "，疑似击退/受击，暂停放置并回区校准")
                    try:
                        await self.client.printer_pause()
                    except Exception:
                        pass
                    await self._ensure_in_area()
                    if not self._paused_by_user and not self._stop.is_set():
                        try:
                            await self.client.printer_resume()
                        except Exception:
                            pass
                    self._recover_events += 1
                    self._report_retries = self._recover_events
                if health is not None:
                    self._last_health = health
                # 建造区越界/跌落/错维监测（需求 2.2）：XZ + Y 高度 + 维度三合一校验
                out_flag, out_reason = self._is_pos_out_of_area(pos, env)
                if state == "running" and not self._restocking and not self._paused_by_user \
                        and not self._paused_by_env_guard and not self._sleeping \
                        and not self._recovering and out_flag:
                    self.activity.push(
                        "warn",
                        f"Bot 越出建造区/高度/维度（{out_reason}，坐标 {self._last_xyz}），挂起放置并触发回区")
                    try:
                        await self.client.printer_pause()
                    except Exception:
                        pass
                    # 2026-12-13 修复（审查项4）：回区失败要升级，防「pause→传送→resume」无限空转。
                    back_ok = await self._ensure_in_area()
                    if back_ok:
                        self._out_of_area_fail = 0
                        if not self._paused_by_user and not self._stop.is_set():
                            try:
                                await self.client.printer_resume()
                            except Exception:
                                pass
                    else:
                        self._out_of_area_fail += 1
                        if self._out_of_area_fail >= 5:
                            await self._pause_for_env_guard(
                                f"连续 {self._out_of_area_fail} 次无法回到建造区（{out_reason}）")
                            return
                    self._recover_events += 1
                    self._report_retries = self._recover_events

                # 记录对账基线：首次进入 running 时的 done（reconcile 已完成），之后新增才算速率
                if self._done_baseline is None and state == "running":
                    self._done_baseline = done_n
                    self.activity.push(
                        "info", f"对账完成，起始基线 done={self._done_baseline}（速率将扣此基线）")

                await self._emit_progress(st)
                # 需求 1.4：结构化定时汇报（默认 12s）+ 需求 2.3：checkpoint 定期落盘
                await self._maybe_report(done_n, total_n, st)
                await self._maybe_checkpoint()

                # ── 终态判定（S1：绝不把「有失败/缺口」当全量完成）──
                if state == "completed" or (total_n and remaining_n == 0):
                    if failed_n == 0 and skipped_n == 0 and done_n >= total_n:
                        await self._finalize(final_status="completed", reason="打印完成")
                    else:
                        await self._finalize(
                            final_status="failed",
                            reason=(f"打印结束但有未完成：done={done_n}/{total_n}, "
                                    f"failed={failed_n}, skipped={skipped_n}（剩余 {remaining_n}）"))
                    return
                if state == "failed":
                    await self._finalize(final_status="failed", reason="打印引擎失败")
                    return
                if state == "stopped":
                    # L7：若是用户主动停止（stop() 已置 _stop / 或手动暂停），按 cancelled，不误判 failed
                    if self._stop.is_set() or self._paused_by_user:
                        await self._finalize(final_status="cancelled", reason="用户停止")
                    else:
                        await self._finalize(final_status="failed", reason="打印引擎被停止")
                    return

                # ── 缺料处理：分区模式下由「每区开工批量补货 + 建造中 top-up」承接 ──
                if not self._region_mode:
                    await self._maybe_restock(st)
                else:
                    await self._maybe_region_topup(st)

                # ── M2：停滞 / 缺料 超时升级（避免无限 running 挂起）──
                if not await self._check_timeouts(state, done_n, total_n, st):
                    return

                # 移动驱动
                if self._auto_advance:
                    await self._recover_if_needed()
                elif self._region_mode:
                    await self._region_step(st)
                else:
                    await self._crawl_step(st)

                await self._sleep(self.poll_ms / 1000.0)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.exception("[%s] sweeper 异常", self.task_id)
            await self._finalize(final_status="failed", reason=f"sweeper 异常：{exc}")

    # ══════════════════════════════════════════════════════════════
    # 方案①：条带扫掠逐区接入（每个小区一个 printer job，区内 stripSweep，区间由协调器推进）
    #   大图（如 32×32）切成 ≤strip_region_size 的小区，单次移动始终限制在本区小范围，
    #   避免 32 长单带上的横向漂移/跨带跌落；区内由 Node 引擎沿中线 S 型扫掠，
    #   移动原语用生产 pathfinder（IO.moveTo → movement.move_to），比探针 direct 直走更稳。
    # ══════════════════════════════════════════════════════════════
    def _build_strip_regions(self) -> None:
        """规划 strip 作业单元：strip_band 按「带宽×段长」S 型长条带切片；strip_sweep 保留正方形小区。

        流式改造（§4.4）：不再要求全量 self.targets；直接从 DB 生成轻量 Region 计划（targets 留空），
        逐区执行前再由 loader 懒加载本区 targets，区末释放。
        """
        self._regions = []
        self._region_snake = {}
        try:
            if self._streaming:
                from vmtools_next.core.map_art.stream_targets import (
                    plan_regions_from_db,
                    plan_strip_regions_from_db,
                )
                from vmtools_next.data.db import get_session_factory
                db = get_session_factory()()
                try:
                    if self._strip_band_mode:
                        self._regions = plan_strip_regions_from_db(
                            db, self.task_id,
                            band_width=self._strip_band_width,
                            segment_length=self._strip_segment_length,
                            walk_axis=self._strip_band_axis,
                            slot_budget=self._region_slot_budget,
                        )
                    else:
                        self._regions = plan_regions_from_db(
                            db, self.task_id, region_size=self._strip_region_size,
                            slot_budget=self._region_slot_budget)
                finally:
                    db.close()
            else:
                if not self.targets:
                    return
                from vmtools_next.core.map_art.region_planner import (
                    plan_regions,
                    plan_strip_regions,
                )
                if self._strip_band_mode:
                    self._regions = plan_strip_regions(
                        self.targets,
                        band_width=self._strip_band_width,
                        segment_length=self._strip_segment_length,
                        walk_axis=self._strip_band_axis,
                        slot_budget=self._region_slot_budget,
                    )
                else:
                    self._regions = plan_regions(
                        self.targets, region_size=self._strip_region_size,
                        slot_budget=self._region_slot_budget)
                for r in self._regions:
                    self._region_snake[r.index] = list(r.targets)
            if self._strip_band_mode:
                self._region_plan_note = (
                    f"strip_band 长条带：{len(self._regions)} 段，"
                    f"带宽 {self._strip_band_width}×段长 {self._strip_segment_length}"
                    f"{'（流式懒加载）' if self._streaming else ''}")
                self.activity.push(
                    "info",
                    f"长条带扫掠分区：{len(self._regions)} 个条带段（宽 {self._strip_band_width} 格 × "
                    f"长 ≤{self._strip_segment_length} 格，S 型直走往返，R={self._strip_band_radius}）")
            else:
                self._region_plan_note = (
                    f"strip_sweep 逐区：{len(self._regions)} 区，每区边长 {self._strip_region_size}"
                    f"{'（流式懒加载）' if self._streaming else ''}")
                self.activity.push(
                    "info",
                    f"条带扫掠分区：{len(self._regions)} 个小区（每区 ≤{self._strip_region_size}×"
                    f"{self._strip_region_size} 方块，区内 stripSweep，区间协调器推进）")
        except Exception as exc:
            logger.warning("[%s] 构建 strip 小区失败：%s", self.task_id, exc)
            self._regions = []

    async def _ensure_region_loaded(self, reg) -> bool:
        """流式下按区懒加载：reg.targets 为空且 streaming 时从 DB 加载本区（含全部 y）。

        §4.5：这是「盲区 4（空 targets 被误判已完成 → 整区漏建）」的硬修复——每区执行前必须先
        物化本区真值。返回 True 表示本区 targets 已就绪；False 表示流式下加载失败/仍为空
        （调用方必须据此**不得判本区完成**、暂停或跳过重试，绝不能当已建好）。
        """
        if not getattr(self, "_streaming", False):
            return True
        if getattr(reg, "targets", None):
            return True
        if self._loader is None:
            self.activity.push("error", f"区#{getattr(reg, 'index', '?')} 流式加载器缺失（无法懒加载）")
            return False
        try:
            await self._loader.aload(reg)
            if self._region_pattern == "snake" and reg.targets:
                from vmtools_next.core.map_art.region_planner import snake_order_targets
                reg.targets = snake_order_targets(reg.targets)
            if not reg.targets:
                self.activity.push("error", f"区#{getattr(reg, 'index', '?')} 流式加载后仍为空（DB 异常？）")
                return False
            return True
        except Exception as exc:
            logger.warning("[%s] 流式加载区#%s 失败：%s",
                           self.task_id, getattr(reg, "index", "?"), exc)
            self.activity.push("error", f"区#{getattr(reg, 'index', '?')} 流式加载异常：{exc}")
            return False

    def _release_region(self, reg) -> None:
        """区末释放本区常驻 targets（流式下），使内存随建造推进回落（§4.5）。"""
        if getattr(self, "_streaming", False) and self._loader is not None:
            try:
                self._loader.release(reg)
            except Exception:
                pass

    async def _refresh_supply_config(self) -> None:
        """补货/复位前从 DB 热加载任务级补货配置，使运行中在 UI 修改的暂存/前往/返回指令即时生效。"""
        try:
            from vmtools_next.core.map_art.store import MapArtStore
            cfg = await asyncio.to_thread(MapArtStore(self.task_id).load_supply_config_only)
        except Exception as exc:
            logger.debug("[%s] refresh supply config failed: %s", self.task_id, exc)
            return
        if not isinstance(cfg, dict) or not cfg:
            return
        merged = dict(self._supply_config or {})
        for k, v in cfg.items():
            if v is None or v == "":
                continue
            merged[k] = v
        self._supply_config = merged
        # 任务级 place_in_air 热更新：同步到引擎配置，避免严格服务器持续拒绝放置
        if "place_in_air" in self._supply_config:
            try:
                engine_cfg = getattr(self, "_strip_engine_config", None)
                if isinstance(engine_cfg, dict):
                    engine_cfg["placeInAir"] = bool(self._supply_config.get("place_in_air"))
            except Exception:
                pass
        if self._runtime is not None:
            try:
                self._runtime._supply_cfg = dict(merged)
                self._runtime._reload_supply_derived()
            except Exception:
                pass
        try:
            self._use_item_homes = bool(self._supply_config.get("use_item_homes", self._use_item_homes))
        except Exception:
            pass

    async def _send_save_checked(self, cmd: str) -> bool:
        """发送「暂存位置」指令并确认真正执行（真实服未知命令只回聊天，普通 send_chat 会误报成功）。"""
        cmd = str(cmd or "").strip()
        if not cmd:
            return False
        checker = getattr(self.client, "send_command_checked", None)
        try:
            r = await checker(cmd, 800) if checker is not None else await self.client.send_chat(cmd)
        except Exception as exc:
            logger.warning("[%s] 暂存指令发送异常：%s", self.task_id, exc)
            return False
        if isinstance(r, dict) and r.get("success") is False:
            detail = r.get("reply") or r.get("error") or "未知错误"
            self.activity.push(
                "error",
                f"暂存位置指令执行失败（{cmd}）：服务器未识别该命令（{detail}）。"
                f"请检查任务「补货传送指令 · 暂存当前位置」（真实服通常为 /esethome dth 单数）。")
            return False
        return True

    def _strip_staging_point(self):
        """建造区西侧安全暂存点（用于存 dth 锚点）：(x, y, z)。

        §4.10.2：流式下 ``self.targets`` 为空会让暂存点返回 None → 无法存 dth 锚点 → ehomes 复位失效，
        故流式改用 ``bounds(db)`` 从 DB 计算。
        """
        if getattr(self, "_streaming", False):
            try:
                from vmtools_next.core.map_art.stream_targets import bounds as _bounds
                from vmtools_next.data.db import get_session_factory
                db = get_session_factory()()
                try:
                    b = _bounds(db, self.task_id)
                finally:
                    db.close()
                if not b:
                    return None
                minx, _maxx, miny, _maxy, minz, maxz = b
                return (int(minx) - 2, int(miny), (int(minz) + int(maxz)) // 2)
            except Exception:
                return None
        xs = [int(t["x"]) for t in self.targets]
        ys = [int(t["y"]) for t in self.targets]
        zs = [int(t["z"]) for t in self.targets]
        if not xs:
            return None
        return (min(xs) - 2, min(ys), (min(zs) + max(zs)) // 2)

    async def _strip_save_anchor(self) -> None:
        """建开始时把 bot 挪到建造区西侧暂存点并 /esethome dth 存动态锚点。"""
        if self._strip_reset_mode != "ehomes" or self._strip_anchor_saved:
            return
        # 2026-12-13：存锚点前热加载最新补货配置（运行中改暂存指令即时生效）
        await self._refresh_supply_config()
        pt = self._strip_staging_point()
        if pt is None:
            return
        sx, sy, sz = pt
        env = await self._player_env(fresh=True)
        if env.get("dim") is not None and env.get("dim") != self._build_world_kind():
            return
        # 2026-12-20 优化：若 bot 已站在建造区合法高度内且距西侧中点 >64 格（例如刚通过
        # return_fixed 传到分块角落的安全平台），跳过注定超时 15s 的悬空 move_to，原地存锚点。
        _pos_init = env.get("pos")
        _skip_stage_move = (
            _pos_init is not None
            and self._bounds is not None
            and float(_pos_init[1]) >= float(self._bounds[2]) - 3.0
            and math.hypot(float(_pos_init[0]) - sx, float(_pos_init[2]) - sz) > 64.0
        )
        if not _skip_stage_move:
            try:
                await self.client.move_to(int(sx), int(sy), int(sz), max_offset=1, timeout_ms=15000)
            except Exception as exc:
                logger.debug("[%s] 暂存点寻路失败（继续存点）：%s", self.task_id, exc)
                self.activity.push("warn", f"建造锚点暂存点寻路失败（继续在当前位存 dth）：{exc}")
        # 确保存点时 bot 处于合法建造高度，防在坑底/错误位置污染 dth
        env2 = await self._player_env(fresh=True)
        pos2 = env2.get("pos")
        if pos2 is not None and self._bounds is not None and float(pos2[1]) < float(self._bounds[2]) - 3.0:
            return
        cmd = (self._supply_config.get("save") or "/esethome dth").strip()
        # 2026-12-13：用回显校验版发送，未知命令（如 /esethomes 复数）如实判失败、不标记已存锚点
        if not await self._send_save_checked(cmd):
            self.activity.push("warn", f"建造锚点暂存失败（{cmd} 未生效），区切换复位可能不可靠")
            return
        await self._sleep(0.5)
        self._strip_anchor_saved = True
        self.activity.push("info", f"已保存建造锚点 dth（{cmd}），区切换用 "
                                   f"{self._supply_config.get('return') or '/ehomes dth'} 复位")

    async def _strip_region_reset(self, reg) -> None:
        """每区开工复位：tp（op）/ ehomes（默认，传回 dth 锚点 + 校验安全区后寻路本区西缘）/ off。"""
        mode = self._strip_reset_mode
        if mode == "off" or not reg.targets:
            return
        _y = int(reg.targets[0]["y"]) + int(self._strip_stand_offset)
        # 2026-12-20 优化：条带切片模式下直接按该段的「行走轴 + 方向 + 带中线」计算真实入口点，
        # 避免相邻 S 型段每次都绕回西缘中点折返浪费走路时间。
        _walk_axis = getattr(reg, "walk_axis", "") or ""
        _direction = int(getattr(reg, "direction", 1) or 1)
        _x0, _x1 = int(getattr(reg, "x0", 0)), int(getattr(reg, "x1", 0))
        _z0, _z1 = int(getattr(reg, "z0", 0)), int(getattr(reg, "z1", 0))
        if _walk_axis == "x":
            _bc = getattr(reg, "band_center", None)
            _cx = (_x0 - 1) if _direction >= 0 else (_x1 + 1)
            _cz = int(_bc) if _bc is not None else (_z0 + _z1) // 2
        elif _walk_axis == "z":
            _bc = getattr(reg, "band_center", None)
            _cx = int(_bc) if _bc is not None else (_x0 + _x1) // 2
            _cz = (_z0 - 1) if _direction >= 0 else (_z1 + 1)
        else:
            _cx = _x0 - 2
            _cz = (_z0 + _z1) // 2
        # 2026-12-13：复位前热加载最新补货配置（运行中改返回/暂存指令即时生效）
        await self._refresh_supply_config()
        if mode == "tp":
            try:
                await self.client.send_chat(f"/tp @s {_cx + 0.5} {_y} {_cz + 0.5}")
                await self._sleep(1.3)
            except Exception as exc:
                logger.debug("[%s] 区#%s tp 复位失败（忽略）：%s", self.task_id, reg.index, exc)
            return
        if not self._strip_anchor_saved:
            await self._strip_save_anchor()
        # 2026-12-13 提速优化：相邻区推进时 bot 往往已在建造区、距本区起点很近，
        # 无需每区都先 /ehomes dth 传回西侧锚点再走回来（每区白费 ~1.5s 传送 + 最多 15s 寻路）。
        # 若当前已在建造维度、站在建造区内、且距本区起点足够近（≤64 格、高度差 ≤6），直接寻路过去。
        try:
            env_now = await self._player_env(fresh=True)
            p_now = env_now.get("pos")
            _bw = self._build_world_kind()
            if (p_now is not None
                    and (env_now.get("dim") is None or env_now.get("dim") == _bw)
                    and self._build_bounds is not None
                    and self._build_bounds.contains(p_now[0], p_now[2])
                    and abs(float(p_now[1]) - float(_y)) <= 6.0
                    and math.hypot(float(p_now[0]) - _cx, float(p_now[2]) - _cz) <= 64.0):
                self.activity.push("info", f"区#{reg.index} 已在建造区且距起点较近，直接寻路（跳过传送复位）")
                try:
                    await self.client.move_to(int(_cx), int(_y), int(_cz), max_offset=1, timeout_ms=15000)
                except Exception as exc:
                    logger.debug("[%s] 区#%s 直连寻路失败（回退传送复位）：%s", self.task_id, reg.index, exc)
                env_direct = await self._player_env(fresh=True)
                p_direct = env_direct.get("pos")
                if p_direct is not None:
                    self._region_label = self._compute_region_label(p_direct)
                    out_flag, _ = self._is_pos_out_of_area(p_direct, env_direct)
                    if not out_flag:
                        return
                # 直连后仍越界/失败 → 继续走下方 /ehomes dth 传送兜底
        except Exception:
            pass
        cmd = (self._supply_config.get("return") or "/ehomes dth").strip()
        try:
            await self.client.send_chat(cmd)
            await self._sleep(1.5)
            self.activity.push("info", f"区#{reg.index} 复位：{cmd} → 寻路到本区起点")
        except Exception as exc:
            logger.debug("[%s] 区#%s ehomes 复位失败（继续寻路）：%s", self.task_id, reg.index, exc)
        env_after = await self._player_env(fresh=True)
        pos_after = env_after.get("pos")
        if pos_after is not None:
            self._region_label = self._compute_region_label(pos_after)
            out_flag, _ = self._is_pos_out_of_area(pos_after, env_after)
            if out_flag:
                await self._ensure_in_area()
        try:
            await self.client.move_to(int(_cx), int(_y), int(_cz), max_offset=1, timeout_ms=15000)
        except Exception as exc:
            logger.debug("[%s] 区#%s 复位寻路失败（忽略）：%s", self.task_id, reg.index, exc)

    async def _load_and_start_strip_region(self, reg) -> bool:
        """停止/卸载当前作业 → 先区切换复位 → 再下发并启动本区 strip 作业（消除并发移动竞态）。"""
        await self._ensure_region_loaded(reg)   # ← 流式（§4.10.5）：确保 reg.targets 已加载
        cfg = dict(self._strip_engine_config)
        if not self._is_client_connected():
            if not await self._handle_disconnect_reconnect(f"区#{reg.index} 开工前断线"):
                return False
        if not await self._ensure_build_dimension(f"区#{reg.index} 开工"):
            self.activity.push("error", f"区#{reg.index} 开工前无法回到建造维度")
            await self._pause_for_env_guard(f"区#{reg.index} 开工前维度复位失败")
            return False
        try:
            try:
                await self.client.printer_unload()
            except Exception:
                pass
            # 先把 bot 定位到本区起点，再启动 Node strip 循环，防止 Python reset 与 Node stripSweep 同时 moveTo 互抢
            try:
                await self._strip_region_reset(reg)
            except Exception as exc:
                logger.debug("[%s] 区#%s 开工复位失败（继续启动）：%s", self.task_id, reg.index, exc)
            # 2026-12-20：长条带切片模式下显式下发行走轴/方向/带中线，确保相邻 S 型段首尾相接、绝不掉头折返
            _walk_axis = getattr(reg, "walk_axis", "") or ""
            _band_axis = getattr(reg, "band_axis", "") or ""
            if _walk_axis in ("x", "z") and _band_axis in ("x", "z"):
                cfg["stripBandAxis"] = _band_axis
                cfg["stripStartDirection"] = 1 if int(getattr(reg, "direction", 1) or 1) >= 0 else -1
                _bc = getattr(reg, "band_center", None)
                if _bc is not None:
                    cfg["stripBandCenter"] = int(_bc)
                # 整段强制单带扫描：bandRadius 覆盖整条逻辑带宽（留物理余量）
                cfg["bandStep"] = max(int(cfg.get("bandRadius") or 4) * 2 + 2, 16)
            targets = [dict(t) for t in reg.targets]
            r = await self.client.printer_load_job(
                targets=targets, name=f"mapart:{self.task_id}:r{reg.index}",
                begin=True, append=False, commit=True, config=cfg)
            if not r or not r.get("success"):
                self.activity.push("warn", f"区#{reg.index} 下发失败：{(r or {}).get('error')}")
                return False
            s = await self.client.printer_start(config=cfg)
            if not s or not s.get("success"):
                self.activity.push("warn", f"区#{reg.index} 启动失败：{(s or {}).get('error')}")
                return False
            self._strip_cur_region = reg
            self.activity.push(
                "info", f"区#{reg.index} 开工（{reg.label()}）：strip 扫掠 R={self._strip_band_radius}")
            return True
        except Exception as exc:
            logger.warning("[%s] 区#%s 装载异常：%s", self.task_id, reg.index, exc)
            return False

    async def _emit_strip_progress(self, st: dict, base: int) -> None:
        """把「当前区引擎状态 + 已完成区基线」折算成整任务口径再推 build_progress（保留现有字段）。"""
        try:
            region_done = int(st.get("done") or 0)
            total = int(self._task_total or len(self.targets))
            cum = min(total, int(base) + region_done)
            elapsed = max(0.001, time.monotonic()
                          - (self._build_started_ts or self._started_at or time.monotonic()))
            st2 = dict(st)
            st2["total"] = total
            st2["done"] = cum
            st2["remaining"] = max(0, total - cum)
            st2["elapsedSec"] = elapsed
            self._last_status = dict(st)
            await self._emit_progress(st2)
        except Exception as exc:
            logger.debug("[%s] emit strip progress failed: %s", self.task_id, exc)

    async def _await_engine_terminal(self, base: int) -> dict:
        """轮询当前引擎作业直到终态/停滞超时；期间推进度、缺料补货、越界/受击回区、断线重连。"""
        last_stall_ts = time.monotonic()
        last_done = -1
        st = self._last_status or {}
        while not self._stop.is_set():
            was_paused = not self._paused.is_set()
            await self._paused.wait()
            if was_paused:
                last_stall_ts = time.monotonic()
            if self._stop.is_set():
                break
            if self._sleeping or self._recovering or self._reconnecting:
                last_stall_ts = time.monotonic()
                await self._sleep(0.5)
                continue
            if not self._is_client_connected():
                last_stall_ts = time.monotonic()
                return {"state": "disconnected", "done": max(0, last_done)}
            st = await self._status()
            state = str(st.get("state") or "").lower()
            done = int(st.get("done") or 0)
            env = await self._player_env()
            pos, health = env.get("pos"), env.get("health")
            prev_pos = self._prev_pos
            jump = 0.0
            if pos is not None:
                self._last_xyz = pos
                try:
                    self._region_label = self._compute_region_label(pos)
                except Exception:
                    pass
                if prev_pos is not None:
                    jump = math.hypot(pos[0] - prev_pos[0], pos[2] - prev_pos[2])
                self._prev_pos = pos
            self._action = self._action_for_state(state)
            health_drop = (health is not None and self._last_health is not None
                           and health < self._last_health - 5)
            unexpected_move = (jump > 10.0 and not self._restocking and not self._sleeping
                               and not self._recovering
                               and (time.monotonic() - float(getattr(self, "_last_move_ts", 0.0) or 0.0)) > 1.5)
            if state == "running" and (health_drop or unexpected_move):
                self.activity.push(
                    "warn",
                    (f"strip 血量骤降（{self._last_health}→{health}）" if health_drop
                     else f"strip 非预期位移（{jump:.1f} 格）") + "，暂停并回区校准")
                try:
                    await self.client.printer_pause()
                except Exception:
                    pass
                await self._ensure_in_area()
                if not self._paused_by_user and not self._stop.is_set():
                    try:
                        await self.client.printer_resume()
                    except Exception:
                        pass
                last_stall_ts = time.monotonic()
            if health is not None:
                self._last_health = health
            # 缺料补货（复用 BotRuntime 全量补货；无 supply 配置时内部早退）
            try:
                await self._maybe_restock(st)
            except Exception:
                pass
            if self._restocking or state == "paused":
                last_stall_ts = time.monotonic()
            # 越界/跌落/错维回区（修复旧版允许 "unknown" 且不查 Y 高度的漏洞）
            out_flag, out_reason = self._is_pos_out_of_area(pos, env)
            if state == "running" and not self._restocking and not self._sleeping \
                    and not self._recovering and not self._paused_by_env_guard and out_flag:
                self.activity.push(
                    "warn",
                    f"Bot 越出建造区/高度/维度（{out_reason}，dim={env.get('dim')}），挂起并回区")
                try:
                    await self.client.printer_pause()
                except Exception:
                    pass
                # 2026-12-13 修复（审查项4）：回区失败升级，防无限空转。
                back_ok = await self._ensure_in_area()
                if back_ok:
                    self._out_of_area_fail = 0
                    if not self._paused_by_user and not self._stop.is_set():
                        try:
                            await self.client.printer_resume()
                        except Exception:
                            pass
                else:
                    self._out_of_area_fail += 1
                    if self._out_of_area_fail >= 5:
                        await self._pause_for_env_guard(
                            f"连续 {self._out_of_area_fail} 次无法回到建造区（{out_reason}）")
                        return st
                last_stall_ts = time.monotonic()
            total = int(self._task_total or len(self.targets))
            await self._emit_strip_progress(st, base)
            await self._maybe_report(base + done, total, st)
            await self._maybe_checkpoint()
            if done > last_done:
                last_done = done
                last_stall_ts = time.monotonic()
            if state in ("completed", "failed", "stopped"):
                return st
            if not self._restocking and not self._sleeping and not self._recovering \
                    and state != "paused" \
                    and self._stall_timeout_s > 0 and (time.monotonic() - last_stall_ts) > self._stall_timeout_s:
                # 2026-12-20 修复（制造坑洞直接元凶）：停滞时若引擎仍在报缺料，
                # 绝不能盲目推进下一区留下大坑；先查是否耗尽/暂停，否则再给补货机会。
                if st.get("missing"):
                    rt = self._get_runtime()
                    if await self._pause_if_restock_exhausted(rt, "停滞缺料"):
                        return st
                    if rt is not None and getattr(rt, "_last_restock_skipped_cooldown", False):
                        last_stall_ts = time.monotonic()
                        await self._sleep(1.0)
                        continue
                    miss_names = [
                        (m.get("item") if isinstance(m, dict) else str(m))
                        for m in (st.get("missing") or [])
                    ][:6]
                    reason = f"当前区因缺料停滞 {int(self._stall_timeout_s)}s（缺：{'，'.join(miss_names)}），暂停任务避免跳过留坑"
                    logger.warning("[%s] %s", self.task_id, reason)
                    self.activity.push("error", reason)
                    await self._pause_for_env_guard(reason)
                    return st
                self.activity.push(
                    "warn", f"当前区停滞超时 {int(self._stall_timeout_s)}s（done={done}），推进下一区")
                return st
            await self._sleep(self.poll_ms / 1000.0)
        return st

    async def _strip_residual_pass(self, reg, unplaced: list,
                                   timeout_s: Optional[float] = None) -> None:
        """区末漏块残差兜底：把剩余目标作为「生产前沿补放」作业（autoAdvance=False，
        引擎在范围内放置 + Python 前沿爬行 move_to），绕开 strip 爬层问题的边角/边界漏块。

        这是保证大图成功率的关键：strip 主扫掠负责快速铺大部，本步对漏块用已证稳定的
        小区前沿爬行（`_region_sweep`：bot 站在平台层水平放置相邻目标）逐个补齐。
        """
        await self._ensure_region_loaded(reg)   # ← 流式（§4.10.6）：确保本区 targets 已加载
        if not unplaced or self._stop.is_set():
            return
        from types import SimpleNamespace
        _old_bounds = self._bounds
        _old_pattern = self._region_pattern
        _old_move_interval = self.move_interval_ms
        try:
            cfg = dict(self._strip_engine_config)
            cfg["stripSweep"] = False          # 本步用普通放置循环（引擎在范围内放，Python 驱动移动）
            cfg["autoAdvance"] = False
            # 2026-12-21：残差补放/补坑时，从远处走回可站位置可能 >20s，引擎默认 stallTimeoutMs
            # =20s 会在到达前就判 failed（r1041:fix 07:19:03 20s 即 failed）。给足 120s。
            try:
                cfg["stallTimeoutMs"] = max(int(cfg.get("stallTimeoutMs") or 0), 120000)
            except Exception:
                cfg["stallTimeoutMs"] = 120000
            try:
                await self.client.printer_unload()
            except Exception:
                pass
            targets = [dict(t) for t in unplaced]
            r = await self.client.printer_load_job(
                targets=targets, name=f"mapart:{self.task_id}:r{reg.index}:fix",
                begin=True, append=False, commit=True, config=cfg)
            if not r or not r.get("success"):
                return
            s = await self.client.printer_start(config=cfg)
            if not s or not s.get("success"):
                return
            self.activity.push("info", f"区#{reg.index} 残差前沿补放：{len(targets)} 块（autoAdvance=False）")

            tmp_idx = 900000 + int(getattr(reg, "index", 0))
            tmp = SimpleNamespace(index=tmp_idx, targets=targets,
                                  label=lambda: f"残差区#{reg.index}")
            self._region_snake[tmp_idx] = list(targets)
            self._region_cursor[tmp_idx] = 0
            self._region_pattern = "snake"
            self.move_interval_ms = min(self.move_interval_ms, 400)
            # 补边界行需站在建造区外一格：临时把 _bounds 外扩 4 格，避免 _ensure_in_area 把 bot 拉回
            if _old_bounds is not None:
                try:
                    _bx0, _bx1, _by0, _by1, _bz0, _bz1 = _old_bounds
                    self._bounds = (_bx0 - 4, _bx1 + 4, _by0, _by1, _bz0 - 4, _bz1 + 4)
                except Exception:
                    pass
            # 残差兜底为「小而快」：默认 45s 上限（防个别边界格反复抖动拖慢整任务；strip 主扫掠通常已铺 ~98%+）。
            deadline = time.monotonic() + float(
                timeout_s if timeout_s is not None
                else os.environ.get("VMT_STRIP_RESIDUAL_TIMEOUT", "45"))
            no_gain = 0
            last_remaining = len(targets)
            while not self._stop.is_set() and time.monotonic() < deadline:
                await self._paused.wait()
                if self._stop.is_set() or getattr(self, "_paused_by_env_guard", False):
                    break
                st = await self._status()
                state = str(st.get("state") or "").lower()
                # 2026-12-20：残差补放同样要响应缺料补货，否则缺料时白跑 45s 直接留坑
                if st.get("missing"):
                    try:
                        await self._maybe_restock(st)
                    except Exception:
                        pass
                    if self._stop.is_set() or getattr(self, "_paused_by_env_guard", False):
                        break
                    deadline = max(deadline, time.monotonic() + 15.0)
                res = await self._region_sweep(tmp, st)
                if res == "none":
                    # 前沿无可站：以世界真值确认是否已补齐
                    rem = await self._region_unplaced(tmp)
                    if not rem:
                        break
                    no_gain += 1
                    if no_gain >= 3:
                        break
                else:
                    no_gain = 0
                await self._sleep(max(0.15, self.poll_ms / 1000.0))
                if state in ("failed", "stopped"):
                    break
            # 收尾：再确认一次
        except Exception as exc:
            logger.debug("[%s] 区#%s 残差前沿补放异常：%s", self.task_id, reg.index, exc)
        finally:
            # 2026-12-20 修复：必须恢复 _region_pattern 与 move_interval_ms，防残差补放永久污染全局参数
            self._bounds = _old_bounds
            self._region_pattern = _old_pattern
            self.move_interval_ms = _old_move_interval

    def _db_unplaced_targets(self, reg) -> list:
        """从 DB 的 placed 标记筛出该区「未建造」的 targets（不依赖世界扫描/区块已加载）。

        2026-12-21：补坑优先的取数口径。block_states.placed=False 就是「后端知道没建」
        的权威事实；即使该区早已不在 Bot 视距内，也能完整列出还缺的格。
        """
        if self._store is None:
            return []
        try:
            placed_rows = self._store.query_cells(
                (int(reg.x0), int(reg.x1), int(reg.z0), int(reg.z1)),
                placed_only=True,
            )
            placed_keys = {(int(r[0]), int(r[1]), int(r[2])) for r in placed_rows}
            return [
                t for t in (reg.targets or [])
                if (int(t["x"]), int(t["y"]), int(t["z"])) not in placed_keys
            ]
        except Exception:
            return []

    async def _fill_known_holes(self, db_stats: dict) -> int:
        """2026-12-21 补坑优先：DB 已知的「已开工缺口区」先回填，再继续建新区。

        背景（用户反馈）：建造过的地方有坑（建漏了），后端 block_states 已标 placed=False
        「未建造」；strip 主循环却是单程向前的——残差补放 45s 超时后就继续下一区，
        从来不回头看，于是坑永远留着一直建新的。
        做法：用 count_placed_by_region 的统计找 0 < placed < total 的缺口区（已建过但不完整），
        按 DB placed 标记筛出缺失 targets → 先回填 → 成功则加入 _db_done_regions 并累计基线。
        """
        try:
            hole_ids = _select_hole_region_ids(db_stats)
        except Exception:
            hole_ids = []
        if not hole_ids:
            return 0
        try:
            total_missing = sum(
                max(0, int(db_stats[i][1]) - int(db_stats[i][0])) for i in hole_ids)
        except Exception:
            total_missing = 0
        self.activity.push(
            "info",
            f"补坑优先：DB 已知 {len(hole_ids)} 个缺口区（{total_missing} 块未建造），先回填再建新区")
        filled_total = 0
        for i in hole_ids:
            if self._stop.is_set() or getattr(self, "_paused_by_user", False):
                break
            if i < 0 or i >= len(self._regions):
                continue
            reg = self._regions[i]
            try:
                ok_load = await self._ensure_region_loaded(reg)
                if getattr(self, "_streaming", False) and not ok_load:
                    continue
                unplaced = await asyncio.to_thread(self._db_unplaced_targets, reg)
                if not unplaced:
                    self._db_done_regions.add(reg.index)
                    continue
                # 先做本缺口区的精准补货（只按真正缺的色/量），再走残差前沿补放
                try:
                    from vmtools_next.core.map_art_restock import RestockPlanner as _RP
                    need: dict = {}
                    for t in unplaced:
                        nk = _RP.normalize(t.get("item") or t.get("block") or "")
                        if nk and nk != "air":
                            need[nk] = need.get(nk, 0) + 1
                    if need and self._supply_boxes:
                        await self._ensure_region_restock(reg, need)
                        if self._stop.is_set() or getattr(self, "_paused_by_env_guard", False):
                            break
                except Exception as exc:
                    logger.debug("[%s] 缺口区#%s 补货异常：%s", self.task_id, i, exc)
                self._strip_cur_region = reg
                try:
                    await self._strip_region_reset(reg)
                except Exception:
                    pass
                # 2026-12-21：旧坑区与当前位置可能相隔数百格，_strip_region_reset 的 15s 寻路
                # 走不到（15s 到期仍离区 100+ 格 → 残差补放找不到站位直接 failed）。用长超时
                # move_to（不传送，仍 pathfinder）走到区中心，再开始残差前沿补放。
                try:
                    env_now = await self._player_env(fresh=True)
                    p_now = env_now.get("pos")
                    rx = (int(reg.x0) + int(reg.x1)) // 2
                    rz = (int(reg.z0) + int(reg.z1)) // 2
                    if p_now is not None and (
                            abs(float(p_now[0]) - rx) > 24 or abs(float(p_now[2]) - rz) > 24):
                        ty = int(reg.targets[0]["y"]) + int(self._strip_stand_offset)
                        await self.client.move_to(rx, ty, rz, max_offset=2, timeout_ms=120000)
                except Exception:
                    pass
                await self._strip_residual_pass(reg, unplaced, timeout_s=120.0)
                # 2026-12-21：引擎 reconcile 直接报 completed（done=4）时不会带 placed_cells →
                # _placed_dirty 为空。以引擎终态 done>=len(unplaced) 为准，把 unplaced 全部
                # 记入 _done_cache+_placed_dirty 再 flush（否则 DB 永远仍 placed=False）。
                try:
                    st_after = await self._status()
                    if (str(st_after.get("state") or "").lower() == "completed"
                            and int(st_after.get("done") or 0) >= len(unplaced)):
                        for t in unplaced:
                            key = (int(t["x"]), int(t["y"]), int(t["z"]))
                            self._done_cache.add(key)
                            self._record_placed(key, t.get("block"))
                except Exception:
                    pass
                # 2026-12-21：再用世界真值 _region_unplaced 复核一次（命中会 _record_placed）。
                try:
                    await self._region_unplaced(reg)
                except Exception:
                    pass
                # 2026-12-21：残差放完先 flush（_status 已把 placed_cells 记入 _placed_dirty）。
                # 不 flush → _db_unplaced_targets 仍读到旧 placed=False → got=0 又判「未齐」。
                try:
                    await asyncio.to_thread(self._flush_placed_now)
                except Exception:
                    pass
                left = await asyncio.to_thread(self._db_unplaced_targets, reg)
                got = max(0, len(unplaced) - len(left))
                filled_total += got
                if not left:
                    self._db_done_regions.add(reg.index)
                    self.activity.push("info", f"补坑完成：区#{reg.index} 已补齐（补 {got} 块）")
                else:
                    self.activity.push(
                        "warn", f"补坑未齐：区#{reg.index} 仍差 {len(left)} 块（已补 {got}）")
            except Exception as exc:
                logger.debug("[%s] 补坑区#%s 异常：%s", self.task_id, i, exc)
        if filled_total:
            try:
                await asyncio.to_thread(self._flush_placed_now)
            except Exception:
                pass
        return filled_total

    async def _run_strip_regions(self) -> None:
        """逐区 strip 扫掠主循环：装载本区 → 轮询终态 → 世界真值复核 → 残差补放 → 下一区。"""
        try:
            await self._sleep(1.0)
            # 2026-12-12：建造前环境/维度守卫（bot 可能上次补货后留在末地/异世界，先复位再开工）
            if not await self._guard_build_env("建造前"):
                return
            self._last_progress_ts = time.monotonic()
            self._done_baseline = 0
            base = 0
            total = int(self._task_total or len(self.targets))
            # 2026-12-12：ehomes 复位模式 → 建开始时先保存 dth 动态锚点（无 /tp 时用于区切换复位）
            try:
                await self._strip_save_anchor()
            except Exception as exc:
                logger.debug("[%s] strip 锚点保存失败（忽略）：%s", self.task_id, exc)
            # 2026-12-20 断点秒跳 Stage 1：启动时先用 DB「坐标级 placed=True」一次性跳过已建区，
            # 彻底避免重启后因为前面区块不在 Bot 视距内而被误判未建、又从头走一遍！
            self._db_done_regions = set()
            db_stats = {}
            if self._persist and self._store is not None and self._regions:
                try:
                    db_stats = await asyncio.to_thread(
                        self._store.count_placed_by_region, self._regions)
                    db_skip_cnt = 0
                    db_skip_blocks = 0
                    for _r in self._regions:
                        _p_cnt, _t_cnt = db_stats.get(int(_r.index), (0, 0))
                        if _t_cnt > 0 and _p_cnt >= _t_cnt:
                            self._db_done_regions.add(_r.index)
                            db_skip_cnt += 1
                            db_skip_blocks += _t_cnt
                    if db_skip_cnt > 0:
                        base += db_skip_blocks
                        self._done_baseline = int(self._done_baseline or 0) + db_skip_blocks
                        self._strip_base_done = base
                        self.activity.push(
                            "info",
                            f"DB 断点快跳：已跳过 {db_skip_cnt}/{len(self._regions)} 个已建区"
                            f"（{db_skip_blocks}/{total} 块），直接从首个未完成区继续")
                except Exception as exc:
                    logger.debug("[%s] DB 断点快跳失败（回退世界扫描）：%s", self.task_id, exc)
            # Stage 2：原地发 1 次「大范围视野扫描」，把当前已加载区块里已建但 DB 未记录的区一次全存库跳过
            try:
                _pending_init = [r for r in self._regions if r.index not in self._db_done_regions]
                if _pending_init and self._is_client_connected():
                    _w_skipped, _w_blocks, _ = await self._wide_scan_sync_regions(_pending_init, force=True)
                    if _w_blocks > 0:
                        base += _w_blocks
                        self._done_baseline = int(self._done_baseline or 0) + _w_blocks
                        self._strip_base_done = base
            except Exception as exc:
                logger.debug("[%s] 启动大范围视野扫描失败（忽略）：%s", self.task_id, exc)
            # 2026-12-21 补坑优先（用户反馈）：DB 已标 placed=False 的「已开工缺口区」不能
            # 被单程向前的 strip 主循环甩在身后。用 count_placed_by_region 找 0 < placed < total
            # 的缺口区，先把坑回填完，再进入正常的「建新区」流程（_fill_known_holes）。
            if db_stats:
                try:
                    _hole_filled = await self._fill_known_holes(db_stats)
                    if _hole_filled > 0:
                        base += _hole_filled
                        self._done_baseline = int(self._done_baseline or 0) + _hole_filled
                        self._strip_base_done = base
                except Exception as exc:
                    logger.debug("[%s] 补坑优先异常（忽略，按原流程继续）：%s", self.task_id, exc)
            for reg in self._regions:
                # 2026-12-20：进入本轮就把「当前扫描带」置为本段（含开工前补货/复位期间），
                # 避免上一段的 band 残留在新段装载前；_load_and_start_strip_region 成功后同样为 reg。
                self._strip_cur_region = reg
                if self._stop.is_set():
                    break
                while not self._paused.is_set() and not self._stop.is_set():
                    await self._sleep(0.1)
                if self._stop.is_set():
                    break
                if reg.index in self._db_done_regions:
                    continue
                # 2026-12-20 性能修复：移除运行中「每移动 >80 格强制全视距大范围扫描」。
                # 实测 8×64 条带段每 1~2 段位移即超过 80 格，反复扫描半径 160 格会制造
                # 26s～71s 的周期性停顿；大范围扫描仅保留在启动 Stage 2（断点续建）执行，
                # 正常运行中每段完工后立即 _flush_placed_now() 并加入 _db_done_regions。
                # 流式（§4.10.4 + §4.5 加固）：进入每区第一件事先懒加载本区真值，再判完成。
                _ok_load = await self._ensure_region_loaded(reg)
                if getattr(self, "_streaming", False) and not _ok_load:
                    self.activity.push(
                        "error", f"区#{reg.index} 流式加载失败，暂停任务避免误判完成而漏建")
                    await self._pause_for_env_guard(f"区#{reg.index} 流式加载失败")
                    break
                try:
                    region_started = time.monotonic()
                    # 断点续建：已世界真值完成的小区直接跳过，累计已完成基线，避免重置回锚点白走一圈。
                    # 2026-12-20 修复：同步累加 _done_baseline，防止跳过的历史方块被误算成
                    # 本轮新增放置（会导致净速率虚高到几十万/分钟、剩余时间 ETA 算崩成几秒）。
                    try:
                        if await self._region_complete(reg):
                            done_reg = len(reg.targets)
                            base += done_reg
                            self._done_baseline = int(self._done_baseline or 0) + done_reg
                            self._strip_base_done = base
                            self._db_done_regions.add(reg.index)
                            if self._placed_dirty:
                                await asyncio.to_thread(self._flush_placed_now)
                            self.activity.push("info", f"区#{reg.index} 世界真值已完成，跳过并已存库（{base}/{total}）")
                            continue
                    except Exception:
                        pass
                    # 逐区开工前预补货（已配潜影盒时按本区实际需求批量取料，减少中途缺料中断）
                    # 2026-12-20：汇总本区所有批次需求（避免只补 batches[0] 漏掉后续批次颜色），
                    # 若确认放错箱/空盒导致暂停，立即中断不再强行开建留坑。
                    if self._supply_boxes and getattr(reg, "need", None):
                        try:
                            full_need = dict(reg.need)
                            if any(k in (self._supply_boxes or {}) or f"minecraft:{k}" in (self._supply_boxes or {}) for k in full_need):
                                await self._ensure_region_restock(reg, full_need)
                        except Exception as exc:
                            logger.debug("[%s] strip 区#%s 开工预补货异常（忽略）：%s", self.task_id, reg.index, exc)
                        if self._stop.is_set() or getattr(self, "_paused_by_env_guard", False):
                            break
                    ok = await self._load_and_start_strip_region(reg)
                    if not ok:
                        if self._stop.is_set() or getattr(self, "_paused_by_env_guard", False):
                            break
                        self.activity.push("warn", f"区#{reg.index} 未能装载，跳过（终态世界扫描兜底）")
                        continue
                    term_st = await self._await_engine_terminal(base)
                    if self._stop.is_set() or getattr(self, "_paused_by_env_guard", False):
                        break
                    # 断线恢复：等待重连并在本区重新接续，绝不误把未建区计为已完成跳过
                    if str((term_st or {}).get("state") or "").lower() == "disconnected" and not self._stop.is_set():
                        # 2026-12-13 修复（审查项2）：先等待可能正在进行的重连完成，避免重复调用返回 False
                        # 被误当失败而跳过本区（造成该区漏建却继续推进）。
                        while self._reconnecting and not self._stop.is_set():
                            await self._sleep(1.0)
                        ok_conn = self._is_client_connected()
                        if not ok_conn:
                            ok_conn = await self._handle_disconnect_reconnect(f"区#{reg.index} 执行中掉线")
                        if ok_conn:
                            ok_retry = await self._load_and_start_strip_region(reg)
                            if ok_retry:
                                term_st = await self._await_engine_terminal(base)
                    if self._stop.is_set():
                        break
                    # 区末世界真值复核（若连接断开，不能把异常吞掉当作 0 漏块=全完成）
                    try:
                        if not self._is_client_connected():
                            unplaced = list(reg.targets)
                        else:
                            unplaced = await self._region_unplaced(reg)
                    except Exception:
                        unplaced = list(reg.targets)
                    placed_region = max(0, len(reg.targets) - len(unplaced))
                    base += placed_region
                    self._strip_base_done = base
                    stats = {
                        "index": reg.index, "blocks": len(reg.targets),
                        "done": placed_region, "unplaced": len(unplaced),
                        "elapsed_s": round(time.monotonic() - region_started, 1),
                    }
                    self._strip_region_stats.append(stats)
                    self.activity.push(
                        "info" if not unplaced else "warn",
                        f"区#{reg.index} 完成：真实 {placed_region}/{len(reg.targets)}"
                        f"（漏 {len(unplaced)}），{stats['elapsed_s']}s，累计 {base}/{total}")
                    # 残差重扫一次，尽量把漏块补回
                    if unplaced and not self._stop.is_set():
                        await self._strip_residual_pass(reg, unplaced)
                        if self._stop.is_set() or getattr(self, "_paused_by_env_guard", False):
                            break
                        try:
                            unplaced2 = await self._region_unplaced(reg)
                        except Exception:
                            unplaced2 = unplaced
                        placed_region2 = max(0, len(reg.targets) - len(unplaced2))
                        if placed_region2 > placed_region:
                            base += (placed_region2 - placed_region)
                            stats["done"] = placed_region2
                            stats["unplaced"] = len(unplaced2)
                            self._strip_base_done = base
                    # 区末立刻固化已放置方块到 DB，保证「建好一区、永久保存一区」
                    if self._placed_dirty:
                        await asyncio.to_thread(self._flush_placed_now)
                    # 2026-12-21 修复：原来用 unplaced（残差前的旧列表）判完成 → 残差已补齐也不入
                    # _db_done_regions。改用残差后的真实剩余。
                    if not (unplaced2 if unplaced else unplaced):
                        self._db_done_regions.add(reg.index)
                finally:
                    self._release_region(reg)

            if self._stop.is_set() and not self._completed:
                # 2026-12-12：死亡循环/环境守卫已落库 paused，避免被误改判 cancelled/completed
                if getattr(self, "_paused_by_env_guard", False) \
                        or getattr(self, "_paused_by_death_loop", False) \
                        or getattr(self, "_paused_by_user", False):
                    return
                await self._finalize(final_status="cancelled", reason="用户停止")
                return
            # 2026-12-21 收尾补坑兜底：主循环逐区单程扫完后，DB 凡 placed=False 的都是「走过但
            # 漏掉」的坑（前面 report 的残差超时/缺料遗留）。再按 DB 统计找缺口区反复回填，
            # 直到无缺口/无进展，再进终态判定——避免 99% 有坑就直接判 failed。
            if self._persist and self._store is not None and self._regions:
                for _hole_round in range(3):
                    try:
                        _st2 = await asyncio.to_thread(
                            self._store.count_placed_by_region, self._regions)
                        _remain = sum(
                            max(0, int(t or 0) - int(p or 0)) for p, t in _st2.values())
                        if _remain <= 0:
                            break
                        self.activity.push(
                            "info", f"收尾补坑第 {_hole_round + 1}/3 轮：DB 仍缺 {_remain} 块")
                        _got2 = await self._fill_known_holes(_st2)
                        if _got2 <= 0:
                            break
                    except Exception as exc:
                        logger.debug("[%s] 收尾补坑异常：%s", self.task_id, exc)
                        break
            await self._finalize(final_status="completed", reason="strip_sweep 逐区完成")
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.exception("[%s] strip sweeper 异常", self.task_id)
            await self._finalize(final_status="failed", reason=f"strip sweeper 异常：{exc}")

    async def _check_timeouts(self, state: str, done_n: int, total_n: int, st: dict) -> bool:
        """M2：停滞/缺料超时 → 升级 failed。返回 False 表示已 finalize（调用方应 return）。"""
        now = time.monotonic()
        if self._restocking or self._sleeping or self._recovering or self._reconnecting:
            self._last_progress_ts = now
        if state == "running":
            if done_n > self._last_done:
                self._last_done = done_n
                self._last_progress_ts = now
            elif self._stall_timeout_s > 0 and (now - self._last_progress_ts) > self._stall_timeout_s:
                await self._finalize(
                    final_status="failed",
                    reason=(f"停滞超时：{int(self._stall_timeout_s)}s 无进展 "
                            f"（done={done_n}/{total_n}, remaining={st.get('remaining')}）"))
                return False
            # 缺料超时（引擎 missing 非空持续；主动补货期间不扣超时，避免补货慢/跨维被误杀）
            missing = st.get("missing") or []
            if missing:
                if self._restocking:
                    self._missing_since = now
                elif self._missing_since is None:
                    self._missing_since = now
                    names = [m.get("item") if isinstance(m, dict) else str(m) for m in missing][:6]
                    self.activity.push("warn", f"缺料：{names}（累计中，超时 {int(self._missing_timeout_s)}s 将判失败）")
                elif self._missing_timeout_s > 0 and (now - self._missing_since) > self._missing_timeout_s:
                    await self._finalize(
                        final_status="failed",
                        reason=f"缺料超时：{int(self._missing_timeout_s)}s 未补齐材料 {st.get('missing')}")
                    return False
            else:
                self._missing_since = None
        return True

    # ── 进度真推 ──
    async def _emit_progress(self, st: dict) -> None:
        try:
            payload = printer_status_to_build_payload(
                self._task_view(), st,
                done_baseline=int(self._done_baseline or 0),
                bot_id=self.bot_id, bot_name=self.bot_name,
            )
            # 需求 1.9：补 version + bots[].x/y/z/band/action + bands（供 C 的 Canvas 2D 增量）
            done_n = int(st.get("done") or 0)
            ver = self._bump_progress_version(done_n)
            band = self.current_band()
            xyz = self._last_xyz or (None, None, None)
            payload["version"] = ver
            payload["bands"] = self.bands()
            payload["region_label"] = self._region_label
            for b in (payload.get("bots") or []):
                b.setdefault("action", self._action)
                b["x"] = None if xyz[0] is None else round(float(xyz[0]), 2)
                b["y"] = None if xyz[1] is None else round(float(xyz[1]), 2)
                b["z"] = None if xyz[2] is None else round(float(xyz[2]), 2)
                b["band"] = list(band) if band else None
                b["region_label"] = self._region_label
            self._last_payload = payload
            # 证据：真推数值（throttle ~3s 一条），证明 build_progress 真发
            nowi = time.monotonic()
            if nowi - getattr(self, "_last_emit_log_ts", 0) >= 3.0:
                self._last_emit_log_ts = nowi
                logger.info(
                    "[%s] 真推 build_progress status=%s placed=%s/%s net_rate=%s eta=%s net_eta=%s elapsed=%s",
                    self.task_id, payload.get("status"), payload.get("placed_blocks"),
                    payload.get("total_blocks"), payload.get("net_rate"), payload.get("eta_sec"),
                    payload.get("net_eta"), payload.get("elapsed_sec"))
            from vmtools_next.data.db import sio
            room = f"build_{self.task_id}"
            await sio.emit("build_progress", payload, room=room)
            await sio.emit("build_bot_status", {"task_id": self.task_id, "bots": payload["bots"]}, room=room)
            if os.environ.get("VMT_MAPART_PRINTER_GLOBAL_PROGRESS", "0") in ("1", "true", "True"):
                await sio.emit("build_progress", payload)  # e2e 抓包用（默认关闭，避免多任务混流）
        except Exception as exc:
            logger.warning("[%s] emit build_progress failed: %s", self.task_id, exc)

        # 低频落库（列表页/详情 REST 读 DB，非实时靠这条）
        now = time.monotonic()
        if now - self._last_db_sync_ts >= 3.0:
            self._last_db_sync_ts = now
            self._sync_db(st)

    def _sync_db(self, st: dict) -> None:
        if not self._persist:
            return
        if self._placed_dirty and self._store is not None:
            # 2026-12-13 修复（审查项6）：先 flush 成功再移除已提交前缀，失败则保留本批待下次重试，
            # 避免 flush 异常时整批静默丢失（长跑中途 DB 滞后）。
            dirty = list(self._placed_dirty)
            try:
                norm_dirty = [
                    (int(item[0]), int(item[1]), int(item[2]),
                     str(item[3]) if len(item) > 3 else self._target_block_by_key.get((int(item[0]), int(item[1]), int(item[2])), "placed"))
                    for item in dirty
                ]
                n = self._store.flush_placed(norm_dirty, self.bot_id)
                if n and n > 0:
                    del self._placed_dirty[:len(dirty)]
                else:
                    logger.debug("[%s] flush_placed 返回 0，保留 %d 条待下次重试", self.task_id, len(dirty))
            except Exception as exc:
                logger.warning("[%s] flush_placed failed, 保留 %d 条待重试: %s", self.task_id, len(dirty), exc)
        try:
            from vmtools_next.data.db import get_session_factory
            from vmtools_next.data.models.build_map_art import MapArtTask
            Session = get_session_factory()
            s = Session()
            try:
                t = s.query(MapArtTask).filter(MapArtTask.task_id == self.task_id).first()
                if t is not None:
                    # 2026-12-20 修复：禁止重启后用局部会话 done 覆写倒退 MapArtTask.placed_blocks
                    # （实测 DB 明明有 191,663 格，却被重启后的 29,056 覆写）
                    new_placed = int(st.get("done") or 0)
                    t.placed_blocks = max(int(t.placed_blocks or 0), new_placed)
                    s.commit()
            finally:
                s.close()
        except Exception as exc:
            logger.debug("[%s] sync db failed: %s", self.task_id, exc)

    # ── 移动驱动：Python 前沿爬行 ──
    # ══════════════════════════════════════════════════════════════
    # 维度 / 位置 环境守卫（2026-12-12 用户反馈）
    #   「死亡后没查位置/状态、补货前没查维度、建造前没查位置」→ bot 在错误维度
    #   （如补货仓库末地）对建造区/仓库坐标反复 move_to，跨维度寻路必然失败 → 死循环。
    #   这里统一提供：实时读 env（位置/血量/维度/落地）→ 校验 → 跨维度传送复位 → 失败暂停。
    # ══════════════════════════════════════════════════════════════
    @staticmethod
    def _norm_dim(v) -> Optional[str]:
        """把 mineflayer/配置里的维度值归一化为 overworld / world_nether / world_the_end。"""
        if not v:
            return None
        s = str(v).strip().lower()
        if s.startswith("minecraft:"):
            s = s[len("minecraft:"):]
        mp = {
            "overworld": "overworld", "world": "overworld",
            "nether": "world_nether", "the_nether": "world_nether", "world_nether": "world_nether",
            "end": "world_the_end", "the_end": "world_the_end", "world_the_end": "world_the_end",
        }
        return mp.get(s, s)

    def _build_world_kind(self) -> str:
        """建造维度（归一化）。默认 overworld，可由 settings.build_world 覆盖。"""
        try:
            s = getattr(self._settings, "build_world", None) or "overworld"
        except Exception:
            s = "overworld"
        return self._norm_dim(s) or "overworld"

    def _warehouse_dims(self) -> set:
        """补货仓库维度白名单（归一化）。默认 settings.whitelist_dimensions（末地）。"""
        try:
            wl = getattr(self._settings, "whitelist_dimensions", None) or ("world_the_end",)
        except Exception:
            wl = ("world_the_end",)
        out = {self._norm_dim(x) for x in wl if x}
        try:
            extra = (self._supply_config or {}).get("warehouse_dimension")
        except Exception:
            extra = None
        if extra:
            out.add(self._norm_dim(extra))
        out.discard(None)
        return out or {"world_the_end"}

    async def _player_env(self, *, fresh: bool = False) -> dict:
        """一次读取 bot 实时环境：{pos, health, dim, on_ground, online}。"""
        now = time.monotonic()
        if not fresh and self._cached_env and (now - self._cached_env_ts) < 0.45:
            return self._cached_env
        try:
            r = await self.client.get_player_state()
            d = (r.get("data", r) if isinstance(r, dict) else {}) or {}
            loc = d.get("location") or {}
            pos = None
            if isinstance(loc, dict) and loc.get("x") is not None:
                pos = (float(loc["x"]), float(loc["y"]), float(loc["z"]))
            env = {
                "pos": pos,
                "health": d.get("health"),
                "dim": self._norm_dim(d.get("dimension")),
                "on_ground": d.get("is_on_ground"),
                "online": pos is not None,
            }
            self._cached_env = env
            self._cached_env_ts = time.monotonic()
            return env
        except Exception:
            return {"pos": None, "health": None, "dim": None, "on_ground": None, "online": False}

    async def _wait_respawn(self, timeout_s: float = 60.0) -> dict:
        """轮询等待「复活并稳定」：pos 非空、血量>0、位置连续稳定或已落地。返回最后一次 env。"""
        t0 = time.monotonic()
        last = None
        stable = 0
        env: dict = {}
        while time.monotonic() - t0 < timeout_s:
            if self._stop.is_set():
                return env
            if not self._is_client_connected():
                await self._sleep(0.5)
                continue
            env = await self._player_env(fresh=True)
            h = env.get("health")
            if env.get("online") and (h is not None and h > 0):
                p = env["pos"]
                if last is not None and math.hypot(p[0] - last[0], p[2] - last[2]) < 1.0 \
                        and abs(p[1] - last[1]) < 1.0:
                    stable += 1
                    if stable >= 2 or env.get("on_ground") is True:
                        return env
                else:
                    stable = 0
                last = p
            await self._sleep(0.5)
        return env

    def _pos_in_build_area(self, pos) -> bool:
        """位置是否在建造区（含高度容差）。pos 为空返回 False。"""
        if pos is None:
            return False
        b = self._bounds
        if b is None:
            return True
        x0, x1, y0, y1, z0, z1 = b
        px, py, pz = float(pos[0]), float(pos[1]), float(pos[2])
        if py < float(y0) - 4.0 or py > float(y1) + 8.0:
            return False
        if self._build_bounds is not None:
            return self._build_bounds.contains(px, pz)
        return (x0 - 16 <= px <= x1 + 16) and (z0 - 16 <= pz <= z1 + 16)

    async def _return_to_work_position(self, reason: str = "") -> bool:
        """用「返回工作位置」指令（``supply_config.return``，默认 ``/ehomes dth``）把 bot 复位到建造点。

        2026-12-13 用户要求：bot 死亡重生产后先发射一次返回工作位置指令复位，再校验
        维度=建造维度且位置在建造区内；到位返回 True。指令/维度/位置任一不满足返回 False，
        由调用方继续走维度/区域兜底（不在此处暂停）。
        """
        try:
            await self._refresh_supply_config()
        except Exception:
            pass
        cmd = str((self._supply_config or {}).get("return") or "/ehomes dth").strip()
        if not cmd:
            return False
        try:
            await self.client.send_chat(cmd)
            self.activity.push("info", f"发送返回工作位置指令（{cmd}）复位（{reason}）")
        except Exception as exc:
            logger.debug("[%s] 返回工作位置指令 %s 异常：%s", self.task_id, cmd, exc)
            return False
        bw = self._build_world_kind()
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            env = await self._player_env(fresh=True)
            if env.get("online"):
                dim_ok = (env.get("dim") is None or env.get("dim") == bw)
                if dim_ok and self._pos_in_build_area(env.get("pos")):
                    p = env["pos"]
                    self.activity.push(
                        "info", f"已返回工作位置（{cmd}，{reason}）：({p[0]:.1f},{p[1]:.1f},{p[2]:.1f})")
                    return True
            await self._sleep(1.0)
        self.activity.push("warn", f"返回工作位置指令（{cmd}）未确认到位（{reason}）")
        return False

    async def _teleport_to_build(self, reason: str = "") -> bool:
        """发跨维度传送指令回建造点（return → return_fixed），轮询直到维度=建造维度。"""
        bw = self._build_world_kind()
        cmds: list[str] = []
        try:
            for k, dflt in (("return", "/ehomes dth"), ("return_fixed", "/ehomes mapart")):
                c = (self._supply_config.get(k) or dflt).strip()
                if c and c not in cmds:
                    cmds.append(c)
        except Exception:
            cmds = ["/ehomes dth", "/ehomes mapart"]
        for cmd in cmds:
            try:
                await self.client.send_chat(cmd)
            except Exception as exc:
                logger.debug("[%s] 传送回建造点指令 %s 异常：%s", self.task_id, cmd, exc)
            t0 = time.monotonic()
            while time.monotonic() - t0 < 10.0:
                await self._sleep(1.0)
                env = await self._player_env(fresh=True)
                if env.get("online") and env.get("dim") == bw:
                    self.activity.push("info", f"已传送回建造维度（{cmd}，{reason}）")
                    await self._sleep(1.0)
                    return True
        self.activity.push("warn", f"传送回建造维度失败（{reason}）")
        return False

    async def _ensure_build_dimension(self, reason: str = "") -> bool:
        """确保 bot 在建造维度：在→True；不在/未知→跨维度传送回建造点。"""
        env = await self._player_env(fresh=True)
        bw = self._build_world_kind()
        dim = env.get("dim")
        if dim == bw:
            return True
        if dim is None:
            # 维度不可判定（客户端未上报 dimension）：仅要求位置可读即放行，避免在无维度数据的
            # 旧客户端/测试上误判为错误维度并反复传送（真实 26.3 mineflayer 始终带 dimension）。
            if not env.get("online"):
                return False
            logger.debug("[%s] 维度未知（%s），跳过维度判定", self.task_id, reason)
            return True
        self.activity.push(
            "warn", f"bot 当前维度 {dim} ≠ 建造维度 {bw}（{reason}），尝试传送回建造点")
        return await self._teleport_to_build(reason)

    async def _guard_build_env(self, stage: str) -> bool:
        """建造前/关键节点校验：在线 + 维度=建造维度 + 能回到建造区。失败→暂停（不死循环）。"""
        env = await self._player_env()
        if not env.get("online"):
            self.activity.push("error", f"{stage}环境校验：bot 不在线/无法读取位置，暂停等待人工处理")
            await self._pause_for_env_guard(f"{stage}：bot 不在线或位置未知")
            return False
        if not await self._ensure_build_dimension(f"{stage}"):
            await self._pause_for_env_guard(f"{stage}：无法回到建造维度")
            return False
        # 位置：明显不在建造区 → 回区（_ensure_in_area 内含维度+坐标判断）
        if not await self._ensure_in_area():
            await self._pause_for_env_guard(f"{stage}：无法回到建造区")
            return False
        self.activity.push(
            "info", f"{stage}环境校验通过：维度={self._build_world_kind()} 位置={env.get('pos')}")
        return True

    async def _pause_for_env_guard(self, reason: str) -> None:
        """维度/位置守卫失败：暂停任务并落库 pause_reason，避免「错误维度反复寻路」死循环。"""
        if getattr(self, "_paused_by_env_guard", False):
            self._stop.set()
            self._paused.set()
            return
        self._paused_by_env_guard = True
        try:
            from vmtools_next.core.dispatch_contract import PauseReason
            pr = PauseReason.PAUSED_BY_ENV_GUARD
        except Exception:
            pr = "PAUSED_BY_ENV_GUARD"
        self._pause_reason = pr
        try:
            await self.client.printer_pause()
        except Exception:
            pass
        self.activity.push("error", f"环境/维度守卫失败：{reason}，已暂停任务（{pr}），需人工确认后重启")
        if self._persist:
            try:
                from vmtools_next.data.db import get_session_factory
                from vmtools_next.data.models.build_map_art import MapArtTask
                Session = get_session_factory()
                s = Session()
                try:
                    t = s.query(MapArtTask).filter(MapArtTask.task_id == self.task_id).first()
                    if t is not None:
                        t.status = "paused"
                        if hasattr(t, "pause_reason"):
                            t.pause_reason = pr
                        t.error_message = f"环境/维度守卫失败：{reason}"
                        s.commit()
                finally:
                    s.close()
            except Exception as exc:
                logger.warning("[%s] 写 env pause_reason 失败：%s", self.task_id, exc)
        self._stop.set()
        self._paused.set()
        self._stop_monitors()
        try:
            if self.plugin is not None and hasattr(self.plugin, "unbind_task"):
                self.plugin.unbind_task(self.bot_id)
        except Exception:
            pass
        try:
            from vmtools_next.core.map_art.registry import resolve_coordinator, unregister_coordinator
            if resolve_coordinator(self.task_id) is self:
                unregister_coordinator(self.task_id)
        except Exception:
            pass

    async def _ensure_in_area(self) -> bool:
        """死亡/被传走/掉下平台 → 复位到建造区安全点。

        策略（生存服友好，逐级兜底并复验高度与位置）：
          1) 同层近距（≤48 格且高度差 ≤4）→ `move_to` 正常寻路复位；
          2) 寻路失败 / 远距被传走 / 跌落空中平台（py < y0 - 4）→ 依次尝试
             `supply_config.return` (`/ehomes dth`) 与 `supply_config.return_fixed` (`/ehomes mapart`)，
             传送后严格校验维度、X/Z 在建造区且高度在 `[y0-3, y1+5]`；
          3) 仍失败且开启 `VMT_MAPART_PRINTER_TP_FALLBACK=1` → `/tp @s` 兜底。
        """
        b = self._bounds
        if b is None:
            return True
        if not await self._ensure_build_dimension("_ensure_in_area"):
            self._recover_fail += 1
            if self._recover_fail in (1, 10, 30):
                self.activity.push(
                    "warn", f"bot 不在建造维度且传送回建造点失败（第 {self._recover_fail} 次）")
            return False

        x0, x1, y0, y1, z0, z1 = b
        def _is_inside_ok(p) -> bool:
            if p is None:
                return False
            px, py, pz = float(p[0]), float(p[1]), float(p[2])
            if py < float(y0) - 4.0 or py > float(y1) + 8.0:
                return False
            if self._build_bounds is not None:
                return self._build_bounds.contains(px, pz)
            return (x0 - 16 <= px <= x1 + 16) and (z0 - 16 <= pz <= z1 + 16)

        pos = await self._player_pos()
        if _is_inside_ok(pos):
            return True

        reg = getattr(self, "_strip_cur_region", None) or (self._current_region() if self._regions else None)
        if reg is not None and getattr(reg, "x0", None) is not None and getattr(reg, "z0", None) is not None:
            rx0, rz0 = int(reg.x0), int(reg.z0)
            tx, ty, tz = rx0 + 0.5, float(y0 + (self._strip_stand_offset if self._strip_mode else 0)), rz0 - 1.5
        else:
            tx, ty, tz = x0 + 0.5, float(y0), z0 - 1.5

        near_same_level = (
            pos is not None
            and math.hypot(float(pos[0]) - tx, float(pos[2]) - tz) <= 48.0
            and abs(float(pos[1]) - ty) <= 4.0
        )
        if near_same_level:
            try:
                r = await self.client.move_to(int(math.floor(tx)), int(round(ty)), int(math.floor(tz)), max_offset=1, timeout_ms=8000)
                if r and r.get("success"):
                    p_check = (await self._player_env(fresh=True)).get("pos")
                    if _is_inside_ok(p_check):
                        self._fix_count += 1
                        self._recover_fail = 0
                        self.activity.push("info", f"bot 不在建造区（{pos}），已寻路复位到安全点")
                        return True
            except Exception as exc:
                logger.debug("move_to recover failed: %s", exc)

        bw = self._build_world_kind()
        tp_cmds: list[str] = []
        for k, dflt in (("return", "/ehomes dth"), ("return_fixed", "/ehomes mapart")):
            c = str((self._supply_config or {}).get(k) or dflt).strip()
            if c and c not in tp_cmds:
                tp_cmds.append(c)
        for cmd in tp_cmds:
            try:
                await self.client.send_chat(cmd)
                await self._sleep(1.6)
                env_after = await self._player_env(fresh=True)
                p_after = env_after.get("pos")
                dim_ok = (env_after.get("dim") is None or env_after.get("dim") == bw)
                if dim_ok and _is_inside_ok(p_after):
                    self._fix_count += 1
                    self._recover_fail = 0
                    self.activity.push("info", f"bot 越界/跌落（{pos}），已通过 {cmd} 传送回建造区 ({p_after[0]:.1f},{p_after[1]:.1f},{p_after[2]:.1f})")
                    return True
            except Exception as exc:
                logger.debug("ehome recover failed (%s): %s", cmd, exc)

        if not near_same_level:
            try:
                r = await self.client.move_to(int(math.floor(tx)), int(round(ty)), int(math.floor(tz)), max_offset=1, timeout_ms=10000)
                if r and r.get("success"):
                    p_check = (await self._player_env(fresh=True)).get("pos")
                    if _is_inside_ok(p_check):
                        self._fix_count += 1
                        self._recover_fail = 0
                        self.activity.push("info", f"bot 已寻路复位回建造区 ({p_check[0]:.1f},{p_check[1]:.1f},{p_check[2]:.1f})")
                        return True
            except Exception:
                pass

        if os.environ.get("VMT_MAPART_PRINTER_TP_FALLBACK", "0") in ("1", "true", "True"):
            try:
                await self.client.send_chat(f"/tp @s {tx} {ty} {tz}")
                self._fix_count += 1
                self._recover_fail = 0
                self.activity.push("warn", f"bot 不在建造区（{pos}），已 /tp 拉回安全点 ({tx:.1f},{ty},{tz:.1f})")
                await self._sleep(1.5)
                return True
            except Exception as exc:
                logger.debug("tp back failed: %s", exc)
        self._recover_fail += 1
        if self._recover_fail in (1, 10, 30):
            self.activity.push(
                "warn", f"bot 不在建造区且复位失败（pos={pos}；第 {self._recover_fail} 次；"
                        f"/tp 兜底={'on' if os.environ.get('VMT_MAPART_PRINTER_TP_FALLBACK','0') in ('1','true','True') else 'off'}）")
        return False

    async def _stand_candidates(self, t: dict) -> list[tuple[int, int, int]]:
        """目标 t 的候选站立点（脚下实体、身位可站、非待放目标、在交互范围内）。"""
        out = []
        rng = float(default_engine_config()["range"]) + 0.6
        tx, ty, tz = t["x"], t["y"], t["z"]
        dirs = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]
        for dy in (0, -1, 1):
            for dx, dz in dirs:
                sx, sy, sz = tx + dx, ty + dy, tz + dz
                if (sx, sy, sz) in self._target_keys:
                    continue
                ground = await self._world(sx, sy - 1, sz)
                if not _is_solid(ground):
                    continue
                feet = await self._world(sx, sy, sz)
                head = await self._world(sx, sy + 1, sz)
                if not _is_passable_for_stand(feet) or not _is_passable_for_stand(head):
                    continue
                dd = math.sqrt((sx + 0.5 - tx - 0.5) ** 2 + (sy + 0.5 - ty - 0.5) ** 2 + (sz + 0.5 - tz - 0.5) ** 2)
                if dd > rng:
                    continue
                out.append((sx, sy, sz))
        return out

    async def _find_frontier(self, pos, skip: Optional[set] = None) -> tuple[Optional[tuple[int, int, int]], Optional[dict]]:
        """滚动前沿：跳过已完成（缓存）、按未完成目标找到可站前沿点。

        修复 16×16 停滞：旧实现只扫「最近 24 个目标」，近处整片完成后该窗口全为已完成 →
        误判「无可站前沿」。现改为：
          - 维护 ``_done_cache``：确认完成的 key 不再读世界，直接跳过；
          - 按距离序遍历**全部**目标，对「未知/未完成」目标累计世界读取，直到命中可站前沿
            或达到扫描预算 ``_scan_budget``（预算只计未知目标读取，避免大图每步读爆）。
        这样近处已完成目标不会遮蔽远处未完成目标。
        ``skip``：本趟要跳过的目标 key 集合（卡死黑名单），防止死盯不可达目标。
        """
        if pos is None:
            return None, None
        skip = skip or set()
        self._wcache = {}  # L8：每趟扫描重置世界读取缓存
        px, py, pz = pos[0], pos[1], pos[2]
        ordered = sorted(
            self.targets,
            key=lambda t: (t["x"] - px) ** 2 + (t["z"] - pz) ** 2,
        )
        reads = 0
        for t in ordered:
            key = (t["x"], t["y"], t["z"])
            if key in self._done_cache or key in skip:
                continue  # 已完成/已拉黑，不读世界、不遮蔽
            if reads >= self._scan_budget:
                break
            reads += 1
            cur = await self._world(t["x"], t["y"], t["z"])
            if self._matches(t, cur):
                self._done_cache.add(key)
                continue
            stands = await self._stand_candidates(t)
            if not stands:
                continue
            stand = min(
                stands,
                key=lambda s: (s[0] + 0.5 - px) ** 2 + (s[1] + 0.5 - py) ** 2 + (s[2] + 0.5 - pz) ** 2,
            )
            return stand, t
        return None, None

    async def _emergency_stands(self, t: dict) -> list[tuple[int, int, int]]:
        """确定性补放用站位候选：**允许站进未放置的 air 目标格**（脚下实体、身位可站即合法）。

        与 ``_stand_candidates`` 的区别：不排除 target_keys——因为未放置的目标格是 air，
        临时站进去是安全的（引擎只会放周围目标，本格在 bot 离开后才补），正是打破
        「满铺平面边缘/角落死角」的关键。已放置实体格 feet 非 passable 会被自动排除。
        """
        dirs = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]
        out: list[tuple[int, int, int]] = []
        tx, ty, tz = t["x"], t["y"], t["z"]
        for dy in (0, 1, -1):
            for dx, dz in dirs:
                sx, sy, sz = tx + dx, ty + dy, tz + dz
                ground = await self._world(sx, sy - 1, sz)
                if not _is_solid(ground):
                    continue
                feet = await self._world(sx, sy, sz)
                head = await self._world(sx, sy + 1, sz)
                if not _is_passable_for_stand(feet) or not _is_passable_for_stand(head):
                    continue
                out.append((sx, sy, sz))
        return out

    async def _remaining_targets(self, cap: int = 256) -> list:
        """当前仍未放置（世界真值）的目标，最多 cap 个（跳过 _done_cache）。

        流式改造（§4.8）：只遍历「当前区」（懒加载），不再从头遍历全量 self.targets，避免大任务 O(全量) 扫描。
        """
        self._wcache = {}
        rem = []
        if getattr(self, "_streaming", False):
            reg = self._current_region() if self._regions else None
            if reg is None:
                return []
            await self._ensure_region_loaded(reg)
            pool = reg.targets or []
        else:
            pool = self.targets
        for t in pool:
            key = (t["x"], t["y"], t["z"])
            if key in self._done_cache:
                continue
            cur = await self._world(*key)
            if self._matches(t, cur):
                self._done_cache.add(key)
                continue
            rem.append(t)
            if len(rem) >= cap:
                break
        return rem

    async def _emergency_fill_remaining(self) -> None:
        """确定性补放：对剩余死角逐个 /tp 到合法站位，让引擎在范围内补放。"""
        if os.environ.get("VMT_MAPART_PRINTER_TP_FALLBACK", "0") not in ("1", "true", "True"):
            return
        rem = await self._remaining_targets(cap=int(os.environ.get("VMT_MAPART_PRINTER_EMERGENCY_MAX", "64")))
        if not rem:
            return
        self.activity.push("warn", f"确定性补放：剩余 {len(rem)} 个死角目标，逐个 /tp 到合法站位补放")
        placed_before = 0
        for t in rem:
            stands = await self._emergency_stands(t)
            if not stands:
                continue
            # 优先「地面层」（sy==t.y，站上平台地板）——与 flat8 成功策略一致；其次站顶(y+1)
            stands.sort(key=lambda s: (0 if s[1] == t["y"] else 1))
            s = stands[0]
            try:
                # 先保存建造点，避免 tp 到死角站后丢失返回点（补货/死亡恢复仍用 dth）
                await self.client.send_chat(f"/tp @s {s[0] + 0.5} {s[1]} {s[2] + 0.5}")
            except Exception as exc:
                logger.debug("emergency tp failed %s: %s", s, exc)
            await self._sleep(0.7)  # 给引擎留出在该站位放置范围内目标的 tick
        self._last_emergency_ts = time.monotonic()

    async def _crawl_step(self, st: dict) -> None:
        now = time.monotonic()
        if now - self._last_move_ts < self.move_interval_ms / 1000.0:
            return
        await self._ensure_in_area()
        pos = await self._player_pos()
        # 清理过期黑名单
        if self._blacklist:
            exp = [k for k, t in self._blacklist.items() if t <= now]
            for k in exp:
                self._blacklist.pop(k, None)
        done_now = int(st.get("done") or 0)
        skip = set(self._blacklist.keys())
        stand, target = await self._find_frontier(pos, skip=skip)
        # 若全部目标都在黑名单导致无前沿，则清空黑名单重试一次（防永久停滞）
        if stand is None and skip:
            self._blacklist.clear()
            stand, target = await self._find_frontier(pos, skip=set())
        if stand is None:
            # 无可达前沿：可能引擎还在放当前范围，或某些目标不可达；累计停滞日志
            self._stall += 1
            if self._stall in (6, 20, 60):
                self.activity.push("warn", "暂无可站前沿（等待引擎放置/可能是不可达目标）")
            # 触发确定性补放（Bounded：每 8s 最多一次，补后重找前沿）
            if self._stall >= 3 and (time.monotonic() - self._last_emergency_ts) > 8.0:
                self._blacklist.clear()
                await self._emergency_fill_remaining()
                pos = await self._player_pos()
                stand, target = await self._find_frontier(pos, skip=set())
            if stand is None:
                return
        self._stall = 0
        self._last_move_ts = now
        moved = False
        try:
            res = await self.client.move_to(stand[0], stand[1], stand[2], max_offset=0, timeout_ms=8000)
            moved = bool(res and res.get("success"))
        except Exception as exc:
            logger.debug("move_to frontier failed (%s): %s", stand, exc)
        self._move_count += 1
        if moved:
            self.activity.push(
                "info", f"前沿推进 → 站 ({stand[0]},{stand[1]},{stand[2]}) 目标({target['x']},{target['y']},{target['z']})")
        elif os.environ.get("VMT_MAPART_PRINTER_TP_FALLBACK", "0") in ("1", "true", "True"):
            # 寻路失败兜底：/tp 直传到前沿站（默认关闭；无 op 环境避免刷指令，需显式开启）
            try:
                await self.client.send_chat(
                    f"/tp @s {stand[0] + 0.5} {stand[1]} {stand[2] + 0.5}")
                await self._sleep(0.8)
                self.activity.push(
                    "warn", f"寻路失败 → /tp 兜底到前沿 ({stand[0]},{stand[1]},{stand[2]})")
            except Exception as exc:
                logger.debug("tp fallback failed: %s", exc)
        # ── 卡死检测：同一前沿目标连续多轮（done 不增长）→ 临时拉黑，换下一个 ──
        tkey = (target["x"], target["y"], target["z"])
        if self._last_frontier_key == tkey and done_now <= self._last_done_seen:
            self._frontier_no_gain += 1
        else:
            self._frontier_no_gain = 0
        self._last_frontier_key = tkey
        self._last_done_seen = done_now
        if self._frontier_no_gain >= 4:
            self._blacklist[tkey] = now + 45.0   # 拉黑 45s 后重试
            self.activity.push(
                "warn", f"前沿目标({tkey[0]},{tkey[1]},{tkey[2]}) 连续 {self._frontier_no_gain} 轮无进展，"
                        f"临时跳过换下一个前沿（防死循环）")
            self._frontier_no_gain = 0
            self._last_frontier_key = None

    async def _recover_if_needed(self) -> None:
        # 引擎 autoAdvance 模式下 Python 仅做死亡/掉落复位兜底
        await self._ensure_in_area()

    # ── 完成/失败收尾 ──
    async def _scan_world_placed(self, cap: int = 4096):
        """按世界真值统计「真实已放」坐标集合。过大(>cap)返回 None（改由引擎口径）。

        2026-12-12 优化：单层目标按 y 分层用 `scan_region_blocks` 每层一次批量读（往返从 N 次→层数）；
        多层/不支持时回退逐格读。
        """
        # 流式（§4.10.3）：不做全量逐格扫描（耗时/内存不可接受）；strip 模式由 _strip_base_done 逐区累计真值。
        if getattr(self, "_streaming", False):
            return None
        if len(self.targets) > cap:
            return None
        self._wcache = {}
        out: set = set()
        ys = {int(t["y"]) for t in self.targets}
        if len(ys) >= 1:
            batch_ok = True
            for y in ys:
                layer_ts = [t for t in self.targets if int(t["y"]) == y]
                xs = [int(t["x"]) for t in layer_ts]
                zs = [int(t["z"]) for t in layer_ts]
                scan = await self._scan_region_world(min(xs), max(xs), min(zs), max(zs), y)
                if scan is None:
                    batch_ok = False
                    break
                for t in layer_ts:
                    nm = scan.get((int(t["x"]), int(t["z"])))
                    if nm is not None and self._matches(t, nm):
                        out.add((t["x"], t["y"], t["z"]))
            if batch_ok:
                return out
        # 回退逐格
        out = set()
        for t in self.targets:
            cur = await self._world(t["x"], t["y"], t["z"])
            if self._matches(t, cur):
                out.add((t["x"], t["y"], t["z"]))
        return out

    async def _finalize(self, *, final_status: str, reason: str = "") -> None:
        if self._completed:
            return
        self._completed = True
        self._stop.set()
        # 最终状态快照
        st = await self._status()
        if not st:
            st = self._last_status or {}
        total = int(self._task_total or st.get("total") or len(self.targets))
        done_engine = int(st.get("done") or 0)
        failed_n = int(st.get("failed") or 0)
        skipped_n = int(st.get("skipped") or 0)

        # ── S1：以「世界真值」判定真实已放，绝不因 remaining==0 就当全量完成 ──
        placed_set = await self._scan_world_placed()
        if placed_set is None:
            # 目标过大不逐格扫：优先结合实时收集到的 _done_cache，断电/停止也能保留已放置坐标
            if failed_n == 0 and skipped_n == 0 and done_engine >= total:
                placed_count = total
                placed_keys = None  # 视为全部（下面 bulk 标记）
            else:
                placed_count = max(min(done_engine, total), min(len(self._done_cache), total))
                placed_keys = set(self._done_cache) if self._done_cache else set()
        else:
            placed_count = len(placed_set)
            placed_keys = placed_set if placed_count < total else None

        # strip_sweep 逐区模式：done_engine 只是「最后一区」的引擎计数，不代表整任务；
        # 以「逐区累计基线 + 世界真值扫描」合并判定，避免把「已全部建成」误判为未完成。
        if getattr(self, "_strip_mode", False):
            _base_done = int(getattr(self, "_strip_base_done", 0) or 0)
            if placed_set is not None:
                done_engine = max(_base_done, placed_count)
            else:
                # 2026-12-21：streaming 大任务 _scan_world_placed 返回 None → 用 DB placed 权威计数
                # 补齐 _base_done（重启/补坑后累计基线可能少算：真实 736057/737452 → S1 误判 failed）。
                _db_placed = 0
                try:
                    if self._persist and self._store is not None:
                        _db_placed = int(await asyncio.to_thread(
                            self._store.sync_task_placed_from_db))
                except Exception:
                    _db_placed = 0
                placed_count = min(total, max(_base_done, _db_placed))
                done_engine = placed_count
                placed_keys = set() if placed_count < total else None
            failed_n = 0
            skipped_n = 0

        true_complete = (failed_n == 0 and skipped_n == 0 and placed_count >= total and done_engine >= total)
        if final_status == "completed" and not true_complete:
            final_status = "failed"
            reason = (reason or "") + (
                f"［S1 防假完成］真实已放 {placed_count}/{total}，"
                f"failed={failed_n}, skipped={skipped_n}，不判完成")

        self._final_status = final_status
        if self._persist:
            try:
                from vmtools_next.data.db import get_session_factory
                from vmtools_next.data.models.build_map_art import MapArtTask, MapArtBlockState
                Session = get_session_factory()
                s = Session()
                try:
                    t = s.query(MapArtTask).filter(MapArtTask.task_id == self.task_id).first()
                    if t is not None:
                        now = datetime.now(timezone.utc)
                        if final_status == "completed":
                            t.status = "completed"
                            t.placed_blocks = total
                            t.verified_blocks = total
                            t.completed_at = now
                            t.error_message = ""
                            # 仅真实全量完成时才 bulk 全置 placed/verified
                            s.query(MapArtBlockState).filter(
                                MapArtBlockState.task_id == self.task_id).update(
                                {"placed": True, "verified": True})
                        else:
                            # failed / cancelled：只写真实已放数量，且只对真实已放坐标置位
                            t.status = final_status
                            t.placed_blocks = placed_count
                            t.verified_blocks = placed_count
                            if final_status != "completed":
                                t.completed_at = now
                            if final_status == "failed" and reason:
                                t.error_message = reason
                            if placed_keys is not None:
                                # §10.1：按已放置 key 分批 UPDATE（绝不读全表 .all()），
                                # 消除「收尾/取消」时刻把整任务全部行读成 ORM 的数百 MB 瞬时峰值。
                                from sqlalchemy import bindparam, update
                                tbl = MapArtBlockState.__table__

                                def _chunks(it, n=500):
                                    buf = []
                                    for k in it:
                                        buf.append(k)
                                        if len(buf) >= n:
                                            yield buf; buf = []
                                    if buf:
                                        yield buf

                                for chunk in _chunks(placed_keys):
                                    s.execute(
                                        update(tbl)
                                        .where(tbl.c.task_id == self.task_id)
                                        .where(tbl.c.x == bindparam("bx"))
                                        .where(tbl.c.y == bindparam("by"))
                                        .where(tbl.c.z == bindparam("bz"))
                                        .values(placed=True, verified=True),
                                        [{"bx": x, "by": y, "bz": z} for (x, y, z) in chunk],
                                        execution_options={"synchronize_session": None},
                                    )
                        s.commit()
                finally:
                    s.close()
            except Exception as exc:
                logger.warning("[%s] finalize db write failed: %s", self.task_id, exc)

        # 终态推送（placed 用真实已放，不虚报）
        try:
            payload = printer_status_to_build_payload(
                self._task_view(), st, done_baseline=int(self._done_baseline or 0),
                bot_id=self.bot_id, bot_name=self.bot_name,
            )
            payload["status"] = final_status
            payload["placed_blocks"] = placed_count
            payload["total_blocks"] = total
            payload["error_message"] = reason if final_status != "completed" else ""
            self._last_payload = payload
            from vmtools_next.data.db import sio
            room = f"build_{self.task_id}"
            await sio.emit("build_progress", payload, room=room)
            await sio.emit("build_bot_status", {"task_id": self.task_id, "bots": payload["bots"]}, room=room)
            await sio.emit("task_queue_update", {"ts": datetime.now(timezone.utc).isoformat()})
        except Exception as exc:
            logger.debug("[%s] finalize emit failed: %s", self.task_id, exc)

        lvl = "info" if final_status == "completed" else ("warn" if final_status == "cancelled" else "error")
        self.activity.push(lvl, f"任务终态：{final_status} {reason}（真实已放={placed_count}/{total}）")
        # 需求 A/D 硬数据：补货次数 / move_to 次数 / 模式
        try:
            elapsed = max(0.0, time.monotonic() - (self._build_started_ts or self._started_at))
            rate = (placed_count / elapsed) if elapsed > 0 else 0.0
            self.activity.push(
                "info",
                f"建造统计：模式={'小区'+getattr(self,'_region_pattern','snake') if self._region_mode else '最近目标爬行'}；"
                f"补货 {self._restock_trips} 次 / {self._restock_elapsed_s:.1f}s；"
                f"move_to {self._move_count} 次；耗时 {elapsed:.1f}s；"
                f"真实速率 {rate:.2f} 块/s（{rate * 60:.1f} 块/分）；"
                f"小区 {len(self._regions)} 个（{self._region_plan_note}）")
        except Exception:
            pass

        # 停止补货/食物监控协程
        self._stop_monitors()

        # 解绑 bot→task
        try:
            if self.plugin is not None and hasattr(self.plugin, "unbind_task"):
                self.plugin.unbind_task(self.bot_id)
        except Exception:
            pass

        # 联动调度器启动下一排队任务
        try:
            from vmtools_next.core.task_scheduler import get_task_scheduler
            sched = get_task_scheduler()
            if sched is not None:
                await sched.schedule_once()
        except Exception:
            pass


# ────────────────────────────── 5) API 启动入口 ──────────────────────────────
async def start_map_art_task(task_id: str, db, bot_mcps: dict) -> tuple[bool, str]:
    """方案B 启动入口：targets → printer 插件 start_from_targets → 起 sweeper → 注册协调器。

    返回 (success, message)。不负责 task.status（由调用方 API 管理）。
    """
    from vmtools_next.data.models.build_map_art import MapArtTask
    from vmtools_next.core.map_art.registry import register_coordinator
    from vmtools_next.core.map_art import stream_targets as _st

    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if task is None:
        return False, "任务不存在"

    if not bot_mcps:
        return False, "没有可用的 Mineflayer Bot（未连接）"

    # 单 bot（弃多 bot 协作）
    bot_id = next(iter(bot_mcps.keys()))
    bot_name, client = bot_mcps[bot_id]
    if client is None:
        return False, f"bot {bot_id} 未连接"

    # 取 printer 插件
    try:
        from vmtools_next.main import get_plugin_manager
        pm = get_plugin_manager()
        plugin = pm.plugins.get("printer") if pm is not None else None
    except Exception as exc:
        return False, f"插件管理器不可用：{exc}"
    if plugin is None:
        return False, "printer 插件未加载"

    # 先载入任务级补货/食物配置（含 MapArtSettings），据此决定寻路推进模式（region / strip_sweep）。
    settings = None
    supply_config = None
    supply_boxes = None
    food_config = None
    food_boxes = None
    sleep_point = None
    try:
        from vmtools_next.core.map_art.store import MapArtStore
        from vmtools_next.core.map_art.settings import MapArtSettings
        settings = MapArtSettings.load()
        _cfg = MapArtStore(task_id).load_task_config()
        supply_config = _cfg.get("supply_config") or None
        supply_boxes = _cfg.get("supply_boxes") or None
        food_config = _cfg.get("food_config") or None
        food_boxes = _cfg.get("food_boxes") or None
        sleep_point = _cfg.get("sleep_point") or None
    except Exception as exc:
        logger.warning("[%s] 载入补货/食物配置失败（将仅建造不补货）：%s", task_id, exc)

    # 寻路推进模式：任务级 supply_config.path_mode 优先 → settings → 环境变量 → 默认 region
    try:
        task_path_mode = str((supply_config or {}).get("path_mode") or "").strip().lower()
    except Exception:
        task_path_mode = ""
    try:
        path_mode = task_path_mode or (getattr(settings, "path_mode", None) if settings is not None else None)
    except Exception:
        path_mode = task_path_mode or None
    if not path_mode:
        path_mode = os.environ.get("VMT_MAPART_PATH_MODE", "region")
    path_mode = str(path_mode or "region").strip().lower()
    if path_mode == "strip":
        path_mode = "strip_sweep"
    strip_band_mode = (path_mode == "strip_band")
    strip_mode = path_mode in ("strip_sweep", "strip_band")

    # ── 流式判定（§4.2）：仅 strip_sweep 且超阈值时启用；否则走旧全量快速路径（零回归） ──
    # 2026-12-23 v0.4.0 P0-2：start_map_art_task 从 async 路由被 await，原先这里的 count/build_targets
    # 都是同步全表查询（470k 行 .all() 秒级）→ 主事件循环被冻。全部放 asyncio.to_thread 走线程池。
    stream = bool(strip_mode and await asyncio.to_thread(_st.should_stream, db, task_id))
    targets = None
    total_targets = 0
    if stream:
        total_targets = await asyncio.to_thread(_st.count_targets, db, task_id)
        if total_targets <= 0:
            return False, "任务无方块数据（投影解析结果缺失），无法启动"
        logger.info("[%s] 流式 targets 已启用：total=%d（阈值=%d, 模式=%s）",
                    task_id, total_targets, _st.stream_threshold(), _st.stream_mode())
    else:
        targets = await asyncio.to_thread(build_targets, db, task_id)
        if not targets:
            return False, "任务无方块数据（投影解析结果缺失），无法启动"
        total_targets = len(targets)

    engine_config = default_engine_config()
    if strip_mode:
        engine_config["stripSweep"] = True
        # 方案①：不整幅下发；由协调器逐区（≤strip_region_size）下发 strip 作业，
        #        避免 32 长单带上的横向漂移/跨带跌落（大图稳健）。
        logger.info(
            "[%s] 寻路模式=strip_sweep：逐区下发（每区 stripSweep，R=%s region_size=%s, 流式=%s），跳过整幅单作业",
            task_id, engine_config.get("bandRadius"), getattr(settings, "strip_region_size", 16), stream)
    else:
        # 非 strip：引擎需要完整 targets 数组。流式下临时用生成器喂料（仍会全量，仅降低瞬时峰值），
        # 并告警：超大任务应改用 strip_sweep，否则整幅单作业仍可能 OOM。
        _feed = targets if targets is not None else await asyncio.to_thread(
            lambda: list(_st.iter_targets_stream(db, task_id)))
        # 修正（Lead 复核·中-1）：非 strip 时 stream 恒 False，原 `if stream:` 告警是死代码、永不触发。
        # 真正的判据是「非 strip 且行数超阈值」——此时引擎仍需整幅 targets 数组、内存风险未缓解，必须告警。
        try:
            _nonstrip_big = await asyncio.to_thread(_st.count_rows, db, task_id) > _st.stream_threshold()
        except Exception:
            _nonstrip_big = False
        if _nonstrip_big:
            logger.warning(
                "[%s] 非 strip 大任务：start_from_targets 需一次性整幅 targets 数组（%d 行），"
                "内存风险未随流式缓解；强烈建议改 path_mode=strip_sweep",
                task_id, len(_feed) if isinstance(_feed, list) else -1)
        try:
            res = await plugin.start_from_targets(
                targets=_feed, bot_id=bot_id, engine_config=engine_config,
                name=f"mapart:{task_id}",
            )
        except Exception as exc:
            logger.exception("[%s] start_from_targets 异常", task_id)
            return False, f"打印机启动异常：{exc}"
        if not res or not res.get("success"):
            return False, f"打印机启动失败：{(res or {}).get('error')}"

    def _env_i(key: str, dflt: int) -> int:
        try:
            return int(os.environ.get(key, dflt))
        except Exception:
            return dflt

    # ── 多 bot strip 协同分支（2026-12-12）：仅 strip_sweep 启用正方形小区多 Bot 并行；
    #    strip_band 走单 Bot 长条带 S 型直走（严格保序首尾相接，不打散给多 Bot）──
    if strip_mode and not strip_band_mode:
        connected_bots = [
            (bid, (val[0] if isinstance(val, (tuple, list)) and len(val) > 0 else bid),
             (val[1] if isinstance(val, (tuple, list)) and len(val) > 1 else None))
            for bid, val in bot_mcps.items()
        ]
        connected_bots = [(bid, nm, cl) for bid, nm, cl in connected_bots if cl is not None]
        try:
            _sw_cfg = int(getattr(settings, "strip_workers", 0) or 0)
        except Exception:
            _sw_cfg = 0
        strip_workers = _env_i("VMT_MAPART_STRIP_WORKERS", _sw_cfg or len(connected_bots) or 1)
        if strip_workers >= 2 and len(connected_bots) >= 2:
            if len(connected_bots) < strip_workers:
                logger.info("[%s] 多bot strip：请求 %d bot，实际可用 %d bot", task_id, strip_workers, len(connected_bots))
            use = connected_bots[:strip_workers]

            def _sget(name: str, env_key: str, default):
                if os.environ.get(env_key) is not None:
                    return os.environ.get(env_key)
                v = getattr(settings, name, None) if settings is not None else None
                return default if v is None else v

            def _to_int(v, d):
                try:
                    return int(v)
                except Exception:
                    return d

            try:
                _bs = _to_int(_sget("strip_band_step", "VMT_MAPART_STRIP_BAND_STEP", 6), 6)
            except Exception:
                _bs = 6
            strip_cfg = dict(engine_config)
            strip_cfg.update({
                "stripSweep": True,
                "autoAdvance": False,
                "bandRadius": _to_int(_sget("strip_band_radius", "VMT_MAPART_STRIP_BAND_RADIUS", 3), 3),
                "bandStep": (_bs or None),
                "stripBandAxis": str(_sget("strip_band_axis", "VMT_MAPART_STRIP_BAND_AXIS", "auto") or "auto"),
                "stripAdvance": _to_int(_sget("strip_advance", "VMT_MAPART_STRIP_ADVANCE", 2), 2),
                "stripStandOffset": _to_int(_sget("strip_stand_offset", "VMT_MAPART_STRIP_STAND_OFFSET", 1), 1),
                "stripMoveMaxOffset": _to_int(os.environ.get("VMT_MAPART_STRIP_MOVE_MAX_OFFSET", "0"), 0),
                "stripMoveTimeoutMs": _to_int(_sget("strip_move_timeout_ms", "VMT_MAPART_STRIP_MOVE_TIMEOUT_MS", 10000), 10000),
            })
            region_size = _to_int(_sget("strip_region_size", "VMT_MAPART_STRIP_REGION_SIZE", 16), 16)
            workers = [{"bot_id": bid, "bot_name": nm, "client": cl} for bid, nm, cl in use]
            # 2026-12-23 v0.4.0 P0-2：构造含 plan_regions/全量拷贝等重活 → 走线程池
            coord = await asyncio.to_thread(
                lambda: MapArtMultiStripCoordinator(
                    task_id=task_id, task=task, targets=targets, workers=workers,
                    plugin=plugin,
                    region_size=region_size, strip_engine_config=strip_cfg,
                    poll_ms=_env_i("VMT_MAPART_PRINTER_POLL_MS", 400), settings=settings, persist=True,
                    task_total=total_targets, streaming=stream,
                )
            )
            try:
                if hasattr(plugin, "bind_task"):
                    for w in workers:
                        plugin.bind_task(w["bot_id"], task_id)
            except Exception:
                pass
            await coord.start(bot_mcps)
            register_coordinator(task_id, coord)
            logger.info("[%s] 多 bot strip 协同已启动：%d bot / %d 目标 / %d 小区（流式=%s）",
                        task_id, len(workers), total_targets, len(coord._regions), stream)
            return True, "started"

    # 绑定 bot→task：printer 事件额外按 build_{task_id} room 定向推送（全局广播保留）
    try:
        if hasattr(plugin, "bind_task"):
            plugin.bind_task(bot_id, task_id)
    except Exception:
        pass

    def _env_i(key: str, dflt: int) -> int:
        try:
            return int(os.environ.get(key, dflt))
        except Exception:
            return dflt

    # 2026-12-23 v0.4.0 P0-2：构造里 _compute_bounds 会扫 DB（streaming 时 stream_targets.bounds 全表）
    # 且非流式复制 targets → 全套走线程池，避免主事件循环被冻。
    coord = await asyncio.to_thread(
        lambda: MapArtSweeperCoordinator(
            task_id=task_id, task=task, targets=targets,
            bot_id=bot_id, bot_name=bot_name, client=client, plugin=plugin,
            settings=settings, supply_config=supply_config, supply_boxes=supply_boxes,
            food_config=food_config, food_boxes=food_boxes,
            sleep_point=sleep_point,
            # 寻路推进模式：region（现有）/ strip_sweep（逐区 strip）；strip_engine_config 为逐区下发配置
            path_mode=path_mode,
            strip_engine_config=(engine_config if strip_mode else None),
            # 前沿爬行节拍：默认 450ms（旧 1200ms 过慢），仍可通过环境变量覆盖
            move_interval_ms=_env_i("VMT_MAPART_PRINTER_MOVE_MS", 450),
            poll_ms=_env_i("VMT_MAPART_PRINTER_POLL_MS", 500),
            task_total=total_targets, streaming=stream,
        )
    )
    await coord.start(bot_mcps)
    register_coordinator(task_id, coord)
    logger.info("[%s] 打印机承接已启动：%d 目标 bot=%s（流式=%s）", task_id, total_targets, bot_id, stream)
    return True, "started"


# ══════════════════════════════════════════════════════════════════════════
# 生产级多 bot strip_sweep 协同（2026-12-12，Subagent-G3 / task-10）
#   把大图切成 16×16 小区，分配（互不相交）给 N 个 bot 并行条带扫掠；
#   协调器聚合跨 bot 进度、最终世界真值复核；bot 掉线/失败 → 其未完成小区重分配给在线 bot。
#   保持单 bot / region / column 行为不变（默认 strip_workers=1 走原单 bot 路径）。
# ══════════════════════════════════════════════════════════════════════════
class MapArtMultiStripCoordinator:
    """多 bot strip 协同协调器（对外接口与 MapArtSweeperCoordinator 最小兼容）。"""

    build_mode = "printer"

    def __init__(
        self,
        *,
        task_id: str,
        task,
        targets: Optional[list[dict]] = None,
        workers: list[dict],
        region_size: int = 16,
        strip_engine_config: Optional[dict] = None,
        poll_ms: int = 400,
        persist: bool = True,
        stall_timeout_s: Optional[float] = 180.0,
        sleep: Optional[Callable[[float], Awaitable[None]]] = None,
        settings=None,
        plugin=None,
        task_total: Optional[int] = None,
        streaming: bool = False,
    ) -> None:
        self.task_id = task_id
        self.plugin = plugin
        self._streaming = bool(streaming)
        if self._streaming:
            # 流式（§4.9）：不常驻全量 targets；逐区懒加载由 loader 负责。
            self.targets = []
            self._task_total = int(task_total or 0)
        else:
            self._task_total = len(targets)
            self.targets = [dict(t) for t in targets if "x" in t and "y" in t and "z" in t]
            for t in self.targets:
                t["x"] = int(t["x"]); t["y"] = int(t["y"]); t["z"] = int(t["z"])
        self._workers_spec = [w for w in (workers or []) if w.get("client") is not None]
        self._settings = settings
        self.poll_ms = max(150, int(poll_ms))
        self._persist = bool(persist)
        self._sleep = sleep or (lambda s: asyncio.sleep(s))
        self._stall_timeout_s = float(stall_timeout_s or 180.0)
        self.activity = ActivityLog(task_id)
        self._paused = asyncio.Event(); self._paused.set()
        self._stop = asyncio.Event()
        self._run_task: Optional[asyncio.Task] = None
        self._completed = False
        self._final_status: Optional[str] = None
        self._last_payload: dict = {}
        self._started_at = 0.0
        self._action = "waiting"
        self._progress_version = 0
        self._version_done = -1
        self._region_size = max(8, int(region_size or 16))
        self._strip_cfg = dict(strip_engine_config or {})
        self._strip_cfg.update({"stripSweep": True, "autoAdvance": False})
        self._loader = None
        if self._streaming:
            # 流式（§4.9 + §10.4）：region 计划推迟到 start() 用 to_thread 计算（双趟 DB 扫描不阻塞事件循环），
            # 此处先留空；loader 用于逐区懒加载本区 targets。
            from vmtools_next.core.map_art.stream_targets import RegionTargetLoader
            self._regions = []
            self._loader = RegionTargetLoader(task_id)
        else:
            try:
                from vmtools_next.core.map_art.region_planner import plan_regions
                self._regions = plan_regions(self.targets, region_size=self._region_size)
            except Exception as exc:
                logger.warning("[%s] 多bot 切区失败：%s", task_id, exc)
                self._regions = []
        if self._streaming:
            self._region_blocks = {r.index: int(sum((r.need or {}).values())) for r in self._regions}
        else:
            self._region_blocks = {r.index: len(r.targets) for r in self._regions}
        self._region_final: dict = {}   # idx -> 世界真值已放块数（完成时写入）
        self._region_live: dict = {}    # idx -> {done,state,bot,blocks}
        self._queue: list = list(range(len(self._regions)))
        self._qlock = asyncio.Lock()
        self._attempts: dict = {}
        self._worker_tasks: list = []
        self._workers_by_id = {w["bot_id"]: w for w in self._workers_spec}
        if self._streaming:
            self._target_block_by_key = {}
        else:
            self._target_block_by_key = {
                (t["x"], t["y"], t["z"]): str(t.get("block") or "placed")
                for t in self.targets
            }
        self._done_cache: set = set()
        self._placed_coords = self._done_cache
        self._placed_dirty: list = []
        self._last_db_sync_ts: float = 0.0
        # 统计
        self._progress_log_ts = 0.0

    def _plan_regions_sync(self) -> None:
        """流式（§4.9）：从 DB 生成轻量 region 计划（targets 留空），并重建 _region_blocks/_queue。

        同步 DB 双趟扫描，由 ``start()`` 用 ``asyncio.to_thread`` 调用，避免阻塞事件循环（§10.4）。
        """
        from vmtools_next.core.map_art.stream_targets import plan_regions_from_db
        from vmtools_next.data.db import get_session_factory
        db = get_session_factory()()
        try:
            self._regions = plan_regions_from_db(db, self.task_id, region_size=self._region_size)
        finally:
            db.close()
        self._region_blocks = {r.index: int(sum((r.need or {}).values())) for r in self._regions}
        self._queue = list(range(len(self._regions)))

    async def _ensure_region_loaded(self, reg) -> bool:
        """多 bot 流式：按区懒加载本区 targets（§4.9）。返回 True=已就绪，False=加载失败/仍空。"""
        if not getattr(self, "_streaming", False):
            return True
        if getattr(reg, "targets", None):
            return True
        if self._loader is None:
            return False
        try:
            await self._loader.aload(reg)
            if not reg.targets:
                self.activity.push("error", f"多bot 区#{getattr(reg, 'index', '?')} 流式加载后仍为空")
                return False
            return True
        except Exception as exc:
            logger.warning("[%s] 多bot 流式加载区#%s 失败：%s",
                           self.task_id, getattr(reg, "index", "?"), exc)
            self.activity.push("error", f"多bot 区#{getattr(reg, 'index', '?')} 流式加载异常：{exc}")
            return False

    def _release_region(self, reg) -> None:
        """多 bot 流式：区末释放本区常驻 targets（§4.9）。"""
        if getattr(self, "_streaming", False) and self._loader is not None:
            try:
                self._loader.release(reg)
            except Exception:
                pass

    # ── 生命周期 ──
    async def start(self, bot_mcps: Optional[dict] = None) -> None:
        if self._run_task is not None and not self._run_task.done():
            return
        self._started_at = time.monotonic()
        if bot_mcps:
            ws = []
            for bid, val in bot_mcps.items():
                try:
                    nm, cl = val
                except Exception:
                    continue
                if cl is not None:
                    ws.append({"bot_id": bid, "bot_name": nm or bid, "client": cl})
            if ws:
                self._workers_spec = ws
                self._workers_by_id = {w["bot_id"]: w for w in ws}
        if not self._workers_spec:
            logger.warning("[%s] 多bot strip：无可用 worker", self.task_id)
        # 流式（§10.4）：region 计划在 start() 用 to_thread 计算，避免同步 DB 双趟扫描阻塞事件循环。
        if getattr(self, "_streaming", False) and not self._regions:
            await asyncio.to_thread(self._plan_regions_sync)
        self.activity.push(
            "info",
            f"多 bot strip 协同启动：{len(self._workers_spec)} bot / {len(self._regions)} 小区"
            f"（每区 ≤{self._region_size}×{self._region_size}，R={self._strip_cfg.get('bandRadius')}）")
        self._run_task = asyncio.create_task(self._run())

    async def pause(self) -> None:
        self._paused.clear()
        for w in self._workers_spec:
            try:
                await w["client"].printer_pause()
            except Exception:
                pass
        self.activity.push("info", "多 bot 已暂停")

    async def resume(self) -> None:
        self._paused.set()
        for w in self._workers_spec:
            try:
                await w["client"].printer_resume()
            except Exception:
                pass
        self.activity.push("info", "多 bot 已继续")

    async def stop(self) -> None:
        self._stop.set(); self._paused.set()
        for w in self._workers_spec:
            try:
                await w["client"].printer_stop()
            except Exception:
                pass
        await self._finalize(final_status="cancelled", reason="用户手动停止")

    async def force_sleep(self, bot_id: str) -> dict:
        return {"success": False, "error": "多 bot strip 暂不支持任务内强制睡觉"}

    async def get_bot_inventory(self) -> list:
        """并行读取所有参与多 bot strip 协同的 bot 背包快照。"""
        coros = [
            _fetch_bot_inventory(w.get("client"), w.get("bot_id", ""), w.get("bot_name", ""))
            for w in self._workers_spec
        ]
        res = await asyncio.gather(*coros, return_exceptions=True)
        return [r for r in res if isinstance(r, dict)]

    # ── 主流程 ──
    async def _run(self) -> None:
        try:
            await self._sleep(1.0)
            if not self._regions:
                await self._finalize(final_status="failed", reason="无小区")
                return
            self._worker_tasks = [
                asyncio.create_task(self._worker_loop(wi, w))
                for wi, w in enumerate(self._workers_spec)
            ]
            while not self._stop.is_set():
                self._emit()
                if self._worker_tasks and all(t.done() for t in self._worker_tasks):
                    break
                if not self._worker_tasks:
                    break
                await self._sleep(self.poll_ms / 1000.0)
            await asyncio.gather(*self._worker_tasks, return_exceptions=True)
            self._emit()
            if self._stop.is_set() and not self._completed:
                await self._finalize(final_status="cancelled", reason="用户停止")
                return
            await self._finalize(final_status="completed", reason="多 bot strip 完成")
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.exception("[%s] 多 bot strip 异常", self.task_id)
            await self._finalize(final_status="failed", reason=f"异常：{exc}")

    async def _worker_loop(self, wi: int, w: dict) -> None:
        client = w["client"]; bid = w["bot_id"]
        while not self._stop.is_set():
            await self._paused.wait()
            if self._stop.is_set():
                break
            ridx = None
            async with self._qlock:
                if not self._queue:
                    break
                ridx = self._queue.pop(0)
            reg = self._regions[ridx]
            self._region_live[ridx] = {"done": 0, "state": "running", "bot": bid,
                                       "blocks": self._region_blocks[ridx]}
            ok = False
            try:
                ok = await self._run_region_on_bot(w, reg)
            except Exception as exc:
                logger.warning("[%s] [%s] 区#%s 异常：%s", self.task_id, bid, ridx, exc)
                ok = False
            if self._stop.is_set():
                break
            if ok:
                self._region_final[ridx] = self._region_blocks[ridx]
                self._region_live[ridx] = {"done": self._region_blocks[ridx], "state": "done",
                                           "bot": bid, "blocks": self._region_blocks[ridx]}
                self.activity.push("info", f"[{bid}] 区#{ridx} 完成（{self._region_blocks[ridx]} 块）")
            else:
                conn = False
                try:
                    conn = bool(getattr(client, "is_connected", True))
                except Exception:
                    conn = False
                self._attempts[ridx] = self._attempts.get(ridx, 0) + 1
                placed = int((self._region_live.get(ridx) or {}).get("done") or 0)
                blocks = self._region_blocks[ridx]
                # 近似完成（>=95%）或已重试且确有进展 → 接受并**继续下一区**（不放弃后续小区）
                if placed >= blocks * 0.95 or (self._attempts[ridx] >= 2 and placed > 0):
                    self._region_final[ridx] = placed
                    self._region_live[ridx] = {"done": placed, "state": "done", "bot": bid, "blocks": blocks}
                    self.activity.push("info", f"[{bid}] 区#{ridx} 收尾接受（{placed}/{blocks}）")
                    continue
                async with self._qlock:
                    self._queue.insert(0, ridx)
                if self._attempts[ridx] >= 3 or not conn:
                    # 彻底失败/掉线 → 交其它 bot（本 worker 退出，避免死循环）
                    self.activity.push("warn", f"[{bid}] 区#{ridx} 失败/掉线（{placed}/{blocks}），交其它 bot")
                    break
                self.activity.push("warn", f"[{bid}] 区#{ridx} 未完成（{placed}/{blocks}），同 bot 重试")
                continue

    @staticmethod
    def _norm_dim_multi(v):
        """多bot：维度值归一化。"""
        if not v:
            return None
        s = str(v).strip().lower()
        if s.startswith("minecraft:"):
            s = s[len("minecraft:"):]
        return {
            "overworld": "overworld", "world": "overworld",
            "nether": "world_nether", "the_nether": "world_nether", "world_nether": "world_nether",
            "end": "world_the_end", "the_end": "world_the_end", "world_the_end": "world_the_end",
        }.get(s, s)

    async def _ensure_worker_build_dimension(self, client, bid: str, reason: str = "") -> bool:
        """多bot：开工前确保该 bot 在建造维度，否则跨维度传送回建造点；失败返回 False（交其它 bot）。

        2026-12-12 用户反馈：补货仓库在末地，bot 可能在主世界反复寻路末地；
        多 bot 场景同样需要开工前维度校验，避免在错误维度 move_to 建造区坐标死循环。
        """
        try:
            bw = self._norm_dim_multi(getattr(self._settings, "build_world", None) or "overworld")
        except Exception:
            bw = "overworld"

        async def _cur():
            try:
                st = await client.get_player_state()
                d = st.get("data", st) if isinstance(st, dict) else {}
                return self._norm_dim_multi(d.get("dimension"))
            except Exception:
                return None

        dim = await _cur()
        if dim is None or dim == bw:
            # 维度未知（客户端未上报）：放行；已知且不等于建造维度才处理
            return True
        self.activity.push("warn", f"[{bid}] 区开工前维度={dim}≠建造维度{bw}（{reason}），尝试传回建造点")
        for cmd in ("/ehomes dth", "/ehomes mapart"):
            try:
                await client.send_chat(cmd)
            except Exception:
                pass
            t0 = time.monotonic()
            while time.monotonic() - t0 < 8.0:
                await self._sleep(1.0)
                if (await _cur()) == bw:
                    self.activity.push("info", f"[{bid}] 已回到建造维度（{cmd}）")
                    return True
        self.activity.push("error", f"[{bid}] 无法回到建造维度，跳过本区（交其它 bot）")
        return False

    async def _run_region_on_bot(self, w: dict, reg) -> bool:
        """在指定 bot 上跑一个 strip 小区作业；返回该区是否世界真值完成。"""
        if not await self._ensure_region_loaded(reg):   # ← 流式（§4.10.8）+ 加固：加载失败不得当完成
            self.activity.push("error", f"区#{getattr(reg, 'index', '?')} 流式加载失败，跳过并重排（不判完成）")
            return False
        client = w["client"]; bid = w["bot_id"]
        cfg = dict(self._strip_cfg)
        # 2026-12-12：开工前维度守卫（把错误维度的 bot 先传回建造点，避免跨维度寻路死循环）
        if not await self._ensure_worker_build_dimension(client, bid, f"区#{reg.index}"):
            self._release_region(reg)
            return False
        try:
            try:
                await client.printer_unload()
            except Exception:
                pass
            r = await client.printer_load_job(
                targets=[dict(t) for t in reg.targets],
                name=f"mapart:{self.task_id}:r{reg.index}",
                begin=True, append=False, commit=True, config=cfg)
            if not r or not r.get("success"):
                self.activity.push("warn", f"[{bid}] 区#{reg.index} 下发失败：{(r or {}).get('error')}")
                return False
            s = await client.printer_start(config=cfg)
            if not s or not s.get("success"):
                self.activity.push("warn", f"[{bid}] 区#{reg.index} 启动失败：{(s or {}).get('error')}")
                return False
            # 每区开工复位：默认**不用 /tp @s**（mineflayer 26.x teleport-confirm 易「Wrong teleport id」掉线），
            # 由 strip 循环用 pathfinder 自行走向本区带起点；确有 op 且稳定时可用 VMT_MAPART_MULTI_REGION_TP=1 开启。
            try:
                if os.environ.get("VMT_MAPART_MULTI_REGION_TP", "0") in ("1", "true", "True"):
                    _y = int(reg.targets[0]["y"]) if reg.targets else 0
                    _cx = int(getattr(reg, "x0", 0)) - 2
                    _cz = int((int(getattr(reg, "z0", 0)) + int(getattr(reg, "z1", 0))) // 2)
                    await client.send_chat(f"/tp @s {_cx + 0.5} {_y} {_cz + 0.5}")
                    await self._sleep(1.1)
            except Exception:
                pass
            last_prog = time.monotonic()
            last_done = -1
            while not self._stop.is_set():
                await self._paused.wait()
                if self._stop.is_set():
                    break
                st = await self._status(client)
                state = str(st.get("state") or "").lower()
                done = int(st.get("done") or 0)
                self._region_live[reg.index] = {"done": done, "state": state, "bot": bid,
                                                "blocks": self._region_blocks[reg.index]}
                if done > last_done:
                    last_done = done; last_prog = time.monotonic()
                if state in ("completed", "failed", "stopped"):
                    break
                try:
                    if not getattr(client, "is_connected", True):
                        return False
                except Exception:
                    pass
                if self._stall_timeout_s > 0 and (time.monotonic() - last_prog) > self._stall_timeout_s:
                    self.activity.push("warn", f"[{bid}] 区#{reg.index} 停滞超时，结束本区")
                    break
                await self._sleep(self.poll_ms / 1000.0)
            # 世界真值批量复核
            unplaced = await self._region_unplaced(client, reg)
            placed = max(0, self._region_blocks[reg.index] - len(unplaced))
            self._region_live[reg.index] = {"done": placed, "state": "verifying", "bot": bid,
                                            "blocks": self._region_blocks[reg.index]}
            return len(unplaced) == 0
        except Exception as exc:
            logger.debug("[%s] 区#%s 运行异常：%s", self.task_id, reg.index, exc)
            return False
        finally:
            self._release_region(reg)

    async def _status(self, client) -> dict:
        try:
            try:
                r = await client.printer_status(drain_placed=True)
            except TypeError:
                r = await client.printer_status()
            if isinstance(r, dict):
                st = r.get("status") or {}
                cells = st.get("placed_cells")
                if cells:
                    for c in cells:
                        try:
                            key = (int(c["x"]), int(c["y"]), int(c["z"]))
                            if key not in self._done_cache:
                                self._done_cache.add(key)
                                bn = str(c.get("block") or self._target_block_by_key.get(key) or "placed").split("[")[0]
                                self._placed_dirty.append((key[0], key[1], key[2], bn))
                        except Exception:
                            continue
                return st
        except Exception:
            pass
        return {}

    async def _region_unplaced(self, client, reg) -> list:
        """批量世界真值复核一个小区：scan_region_blocks 一次读整片；不支持则逐格。"""
        ordered = list(reg.targets)
        ys = list({int(t["y"]) for t in ordered})
        fn = getattr(client, "scan_region_blocks", None)
        if fn is not None and len(ys) == 1:
            y = ys[0]
            xs = [int(t["x"]) for t in ordered]; zs = [int(t["z"]) for t in ordered]
            try:
                r = await fn(min(xs), max(xs), min(zs), max(zs), y)
                if isinstance(r, dict) and r.get("success"):
                    scan = {}
                    for b in (r.get("blocks") or []):
                        if b.get("block") is not None:
                            scan[(int(b["x"]), int(b["z"]))] = b["block"]
                    up = []
                    for t in ordered:
                        nm = scan.get((int(t["x"]), int(t["z"])))
                        if nm is not None and _norm(nm) == _norm(t.get("block")):
                            continue
                        up.append(t)
                    return up
            except Exception:
                pass
        # 回退逐格
        up = []
        for t in ordered:
            try:
                r = await client.get_world_block_at(int(t["x"]), int(t["y"]), int(t["z"]))
                nm = (r or {}).get("name") if isinstance(r, dict) and r.get("exists") is not False else "air"
            except Exception:
                nm = "air"
            if _norm(nm) != _norm(t.get("block")):
                up.append(t)
        return up

    # ── 聚合进度 / 终态 ──
    def _placed_now(self) -> int:
        total = sum(self._region_final.values())
        for idx, live in self._region_live.items():
            if idx not in self._region_final:
                total += int(live.get("done") or 0)
        return min(int(self._task_total), int(total))

    def _bump_version(self, done: int) -> int:
        d = int(done or 0)
        if self._version_done < 0:
            self._version_done = d
        elif d > self._version_done:
            self._version_done = d
            self._progress_version += 1
        return self._progress_version

    def _emit(self) -> None:
        try:
            now = time.monotonic()
            elapsed = max(0.001, now - (self._started_at or now))
            placed = self._placed_now()
            remaining = max(0, self._task_total - placed)
            rate_ps = placed / elapsed if elapsed > 0 else 0.0
            rate_pm = rate_ps * 60.0
            eta = (remaining / rate_ps) if rate_ps > 0 else 0.0
            ver = self._bump_version(placed)
            bots = []
            for wi, w in enumerate(self._workers_spec):
                bid = w["bot_id"]
                bplaced = 0; btotal = 0; state = "waiting"
                for idx, live in self._region_live.items():
                    if live.get("bot") == bid:
                        bplaced += int(live.get("done") or 0) if idx not in self._region_final else int(self._region_final[idx])
                        btotal += int(live.get("blocks") or self._region_blocks.get(idx, 0))
                        if live.get("state") == "running":
                            state = "running"
                bots.append({
                    "bot_id": bid, "name": w.get("bot_name") or bid, "state": state,
                    "placed": bplaced, "total": btotal, "rate": round(rate_pm / max(1, len(self._workers_spec)), 1),
                    "blocks_placed": bplaced, "blocks_total": btotal,
                    "place_rate": round(rate_pm / max(1, len(self._workers_spec)), 1),
                    "current_row": -1, "column": 0, "squad_index": wi + 1,
                    "x": None, "y": None, "z": None, "band": None,
                    "action": self._action, "region_label": "build",
                })
            payload = {
                "task_id": self.task_id, "status": "running",
                "total_blocks": int(self._task_total), "placed_blocks": int(placed),
                "elapsed_sec": round(elapsed, 1), "eta_sec": round(eta, 1),
                "net_rate": round(rate_pm, 1), "net_eta": round(eta, 1),
                "squad_index": 0, "build_mode": "printer", "materials": {}, "error_message": "",
                "version": ver, "bands": [], "region_label": "build",
                "bots": bots,
            }
            self._last_payload = payload
            try:
                from vmtools_next.data.db import sio
                try:
                    loop = asyncio.get_event_loop()
                    loop.create_task(sio.emit("build_progress", payload, room=f"build_{self.task_id}"))
                except Exception:
                    pass
                now_sync = time.monotonic()
                if self._persist and (now_sync - self._last_db_sync_ts) >= 3.0:
                    self._last_db_sync_ts = now_sync
                    self._sync_db(placed)
            except Exception:
                pass
        except Exception as exc:
            logger.debug("[%s] 多bot emit 失败：%s", self.task_id, exc)

    def _sync_db(self, placed: int) -> None:
        if not self._persist:
            return
        if self._placed_dirty:
            dirty = self._placed_dirty
            self._placed_dirty = []
            try:
                from vmtools_next.core.map_art.store import MapArtStore
                bot_id = self._workers_spec[0]["bot_id"] if self._workers_spec else ""
                norm_dirty = [
                    (int(item[0]), int(item[1]), int(item[2]),
                     str(item[3]) if len(item) > 3 else self._target_block_by_key.get((int(item[0]), int(item[1]), int(item[2])), "placed"))
                    for item in dirty
                ]
                MapArtStore(self.task_id).flush_placed(norm_dirty, bot_id)
            except Exception:
                pass
        try:
            from vmtools_next.data.db import get_session_factory
            from vmtools_next.data.models.build_map_art import MapArtTask
            Session = get_session_factory()
            s = Session()
            try:
                t = s.query(MapArtTask).filter(MapArtTask.task_id == self.task_id).first()
                if t is not None:
                    t.placed_blocks = int(placed or 0)
                    s.commit()
            finally:
                s.close()
        except Exception:
            pass

    async def _final_verify(self) -> tuple:
        """用任一在线 bot 对每个小区做世界真值批量复核，返回 (placed, total, mismatches)。

        流式改造（§4.10.8）：每个区先用 loader 懒加载本区 targets，扫完即释放；其余逻辑与原实现一致。
        """
        placed = 0
        total = 0
        mism: list = []
        # 选一个在线客户端
        client = None
        for w in self._workers_spec:
            try:
                if getattr(w["client"], "is_connected", True):
                    client = w["client"]; break
            except Exception:
                continue
        if client is None:
            client = self._workers_spec[0]["client"] if self._workers_spec else None
        for reg in self._regions:
            total += self._region_blocks[reg.index]
            if client is None:
                placed += int(self._region_final.get(reg.index, 0))
                continue
            if not await self._ensure_region_loaded(reg):
                continue
            try:
                up = await self._region_unplaced(client, reg)
                good = self._region_blocks[reg.index] - len(up)
                placed += max(0, good)
                if up and len(mism) < 10:
                    for t in up[:3]:
                        mism.append({"pos": [t["x"], t["y"], t["z"]], "expect": t.get("block")})
            finally:
                self._release_region(reg)
        return placed, total, mism

    async def _finalize(self, *, final_status: str, reason: str = "") -> None:
        if self._completed:
            return
        self._completed = True
        self._stop.set()
        placed, total, mism = await self._final_verify()
        if placed == 0 and self._done_cache:
            placed = min(total, len(self._done_cache))
        true_complete = (placed >= total) and total > 0
        if final_status == "completed" and not true_complete:
            final_status = "failed"
            reason = (reason or "") + f"［世界真值］{placed}/{total}，未全量"
        self._final_status = final_status
        # 落库
        if self._persist:
            try:
                from vmtools_next.data.db import get_session_factory
                from vmtools_next.data.models.build_map_art import MapArtTask, MapArtBlockState
                Session = get_session_factory(); s = Session()
                try:
                    t = s.query(MapArtTask).filter(MapArtTask.task_id == self.task_id).first()
                    if t is not None:
                        now = datetime.now(timezone.utc)
                        if final_status == "completed":
                            t.status = "completed"; t.placed_blocks = total; t.verified_blocks = total
                            t.completed_at = now; t.error_message = ""
                            s.query(MapArtBlockState).filter(MapArtBlockState.task_id == self.task_id).update(
                                {"placed": True, "verified": True})
                        else:
                            t.status = final_status; t.placed_blocks = placed; t.verified_blocks = placed
                            t.completed_at = now
                            if reason:
                                t.error_message = reason
                            if self._done_cache:
                                # §10.1：按已放置 key 分批 UPDATE（绝不读全表 .all()），消除全表 ORM 物化峰值。
                                from sqlalchemy import bindparam, update
                                tbl = MapArtBlockState.__table__

                                def _chunks(it, n=500):
                                    buf = []
                                    for k in it:
                                        buf.append(k)
                                        if len(buf) >= n:
                                            yield buf; buf = []
                                    if buf:
                                        yield buf

                                for chunk in _chunks(self._done_cache):
                                    s.execute(
                                        update(tbl)
                                        .where(tbl.c.task_id == self.task_id)
                                        .where(tbl.c.x == bindparam("bx"))
                                        .where(tbl.c.y == bindparam("by"))
                                        .where(tbl.c.z == bindparam("bz"))
                                        .values(placed=True, verified=True),
                                        [{"bx": x, "by": y, "bz": z} for (x, y, z) in chunk],
                                        execution_options={"synchronize_session": None},
                                    )
                        s.commit()
                finally:
                    s.close()
            except Exception as exc:
                logger.warning("[%s] 多bot finalize 落库失败：%s", self.task_id, exc)
        # 终态推送
        try:
            payload = dict(self._last_payload or {})
            payload.update({
                "status": final_status, "placed_blocks": placed, "total_blocks": total,
                "error_message": reason if final_status != "completed" else "",
                "version": self._bump_version(placed),
            })
            self._last_payload = payload
            from vmtools_next.data.db import sio
            await sio.emit("build_progress", payload, room=f"build_{self.task_id}")
            await sio.emit("task_queue_update", {"ts": datetime.now(timezone.utc).isoformat()})
        except Exception as exc:
            logger.debug("[%s] 多bot finalize emit 失败：%s", self.task_id, exc)
        rate = (placed / max(0.001, time.monotonic() - self._started_at)) if self._started_at else 0.0
        self.activity.push(
            "info" if final_status == "completed" else "warn",
            f"多 bot strip 终态：{final_status} {reason}（真实 {placed}/{total}，{len(self._workers_spec)} bot，"
            f"速率 {rate:.2f} 块/s）")
        try:
            if self.plugin is not None and hasattr(self.plugin, "unbind_task"):
                for w in self._workers_spec:
                    self.plugin.unbind_task(w["bot_id"])
        except Exception:
            pass
        try:
            from vmtools_next.core.task_scheduler import get_task_scheduler
            sched = get_task_scheduler()
            if sched is not None:
                await sched.schedule_once()
        except Exception:
            pass

    def live_progress(self) -> dict:
        p = dict(self._last_payload or {})
        p.setdefault("version", int(self._progress_version))
        p.setdefault("bands", [])
        p.setdefault("region_label", "build")
        return p

    def current_band(self, bot_id: Optional[str] = None):
        return None

    def bands(self) -> list:
        return []

    @property
    def progress_version(self) -> int:
        return int(self._progress_version)
