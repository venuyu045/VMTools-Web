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
    """从 DB 的 ``MapArtBlockState``（世界坐标）生成 printer targets。

    要点（报告 §5.3）：
      - 坐标直接用 ``r.x/r.y/r.z``（DB 已是 origin+相对的世界坐标），**不再加 origin**；
      - ``state`` 子集透传（半砖/柱状确定性；楼梯/朝向实验性）；
      - 跳过 air。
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
    """打印机引擎配置（可用环境变量覆盖，便于真机调参）。"""
    def _i(key: str, dflt: int) -> int:
        try:
            return int(os.environ.get(key, dflt))
        except Exception:
            return dflt

    return {
        "range": _i("VMT_MAPART_PRINTER_RANGE", 4),
        "blocksPerTick": _i("VMT_MAPART_PRINTER_BPT", 4),
        "verify": os.environ.get("VMT_MAPART_PRINTER_VERIFY", "1") not in ("0", "false", "False"),
        # 平面移动默认由 Python 爬行驱动（autoAdvance=False）；置 1 则改由引擎启发式自驱，作对照/兜底。
        "autoAdvance": os.environ.get("VMT_MAPART_PRINTER_AUTOADVANCE", "0") in ("1", "true", "True"),
        "skipExisting": True,
        "reconcileOnStart": True,
        "tickIntervalMs": _i("VMT_MAPART_PRINTER_TICK_MS", 100),
        "placeIntervalMs": _i("VMT_MAPART_PRINTER_PLACE_MS", 0),
    }


# ────────────────────────────── 4) 平面移动驱动协调器（B-移动-1） ──────────────────────────────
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
        targets: list[dict],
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
    ) -> None:
        self.task_id = task_id
        # ⚠️ 不能持有请求 session 的 ORM 对象（control 里 commit 后属性过期 →
        #   后台访问触发 DetachedInstanceError，导致 build_progress 每次静默失败）。
        #    在 init 时快照成普通值。
        self._task_total = int(getattr(task, "total_blocks", 0) or 0)
        self.task = None
        self.targets = [dict(t) for t in (targets or []) if "x" in t and "y" in t and "z" in t]
        for t in self.targets:
            t["x"] = int(t["x"]); t["y"] = int(t["y"]); t["z"] = int(t["z"])
        # A12：统一 total 口径为「真实目标数」（build_targets 已过滤 air_like，
        # 可能与 DB 的 parser total_blocks 略有差异），避免进度永远到不了 100%。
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

        self._target_keys = {(t["x"], t["y"], t["z"]) for t in self.targets}
        self._bounds = self._compute_bounds()
        # 滚动前沿：已确认为已完成的目标 key 缓存，扫描时直接跳过（不再读世界），
        # 避免「近处已完成目标遮蔽远处未完成目标」导致误判无前沿（16×16 中段停滞根因）。
        self._done_cache: set = set()
        # M3：运行中已放坐标集合（供 /blocks/placed 高亮），与 _done_cache 同步。
        self._placed_coords = self._done_cache
        # 单次前沿扫描对「未知目标」的世界读取预算（done 目标走缓存不计入）。
        self._scan_budget = 96
        # L8：单趟前沿扫描内的世界读取短期缓存（同坐标复用，降低 WS 往返）。
        self._wcache: dict = {}

    # 供 API 兼容：`_coord_total_blocks` 读 total_blocks / _total_blocks
    @property
    def total_blocks(self) -> int:
        return int(self._task_total or 0)

    @property
    def loops(self) -> dict:
        return {}

    def _compute_bounds(self):
        if not self.targets:
            return None
        xs = [t["x"] for t in self.targets]
        ys = [t["y"] for t in self.targets]
        zs = [t["z"] for t in self.targets]
        return (min(xs), max(xs), min(ys), max(ys), min(zs), max(zs))

    # ── 生命周期接口 ──
    async def start(self, bot_mcps: Optional[dict] = None) -> None:
        if self._run_task is not None and not self._run_task.done():
            return
        self._started_at = time.monotonic()
        self.activity.push(
            "info",
            f"打印机承接启动：{len(self.targets)} 目标 / bot={self.bot_id} / "
            f"移动={'引擎autoAdvance' if self._auto_advance else 'Python爬行'}（方案B）",
        )
        self._run_task = asyncio.create_task(self._run())

    async def pause(self) -> None:
        self._paused_by_user = True
        self._paused.clear()
        try:
            await self.client.printer_pause()
        except Exception as exc:
            logger.debug("printer_pause failed: %s", exc)
        self.activity.push("info", "已暂停打印")

    async def resume(self) -> None:
        self._paused_by_user = False
        self._paused.set()
        try:
            await self.client.printer_resume()
        except Exception as exc:
            logger.debug("printer_resume failed: %s", exc)
        self.activity.push("info", "已继续打印")

    async def stop(self) -> None:
        self._stop.set()
        self._paused.set()
        try:
            await self.client.printer_stop()
        except Exception as exc:
            logger.debug("printer_stop failed: %s", exc)
        await self._finalize(final_status="cancelled", reason="用户手动停止")

    async def force_sleep(self, bot_id: str) -> dict:
        """printer 承接模式暂不复用地图画睡觉机制（单 bot 平地小任务，后续再接）。"""
        return {"success": False, "error": "printer 承接模式暂不支持任务内强制睡觉"}

    def live_progress(self) -> dict:
        return dict(self._last_payload or {})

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

    async def _status(self) -> dict:
        try:
            r = await self.client.printer_status()
            if isinstance(r, dict):
                return r.get("status") or {}
        except Exception as exc:
            logger.debug("printer_status failed: %s", exc)
        return {}

    async def _player_pos(self):
        try:
            r = await self.client.get_player_state()
            d = (r.get("data", r) if isinstance(r, dict) else {}) or {}
            loc = d.get("location")
            if isinstance(loc, dict) and loc.get("x") is not None:
                return (float(loc["x"]), float(loc["y"]), float(loc["z"]))
            return None
        except Exception:
            return None

    # ── 主循环 ──
    async def _run(self) -> None:
        try:
            await self._sleep(1.2)  # 等引擎完成 reconcile 进入 running
            self._last_progress_ts = time.monotonic()
            while not self._stop.is_set():
                await self._paused.wait()
                if self._stop.is_set():
                    break

                st = await self._status()
                self._last_status = st
                state = str(st.get("state") or "").lower()
                total_n = int(st.get("total") or self._task_total or len(self.targets))
                done_n = int(st.get("done") or 0)
                failed_n = int(st.get("failed") or 0)
                skipped_n = int(st.get("skipped") or 0)
                remaining_n = st.get("remaining")
                remaining_n = int(remaining_n) if remaining_n is not None else max(0, total_n - done_n)

                # 记录对账基线：首次进入 running 时的 done（reconcile 已完成），之后新增才算速率
                if self._done_baseline is None and state == "running":
                    self._done_baseline = done_n
                    self.activity.push(
                        "info", f"对账完成，起始基线 done={self._done_baseline}（速率将扣此基线）")

                await self._emit_progress(st)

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

                # ── M2：停滞 / 缺料 超时升级（避免无限 running 挂起）──
                if not await self._check_timeouts(state, done_n, total_n, st):
                    return

                # 移动驱动
                if self._auto_advance:
                    await self._recover_if_needed()
                else:
                    await self._crawl_step(st)

                await self._sleep(self.poll_ms / 1000.0)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.exception("[%s] sweeper 异常", self.task_id)
            await self._finalize(final_status="failed", reason=f"sweeper 异常：{exc}")

    async def _check_timeouts(self, state: str, done_n: int, total_n: int, st: dict) -> bool:
        """M2：停滞/缺料超时 → 升级 failed。返回 False 表示已 finalize（调用方应 return）。"""
        now = time.monotonic()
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
            # 缺料超时（引擎 missing 非空持续）
            missing = st.get("missing") or []
            if missing:
                if self._missing_since is None:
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
        try:
            from vmtools_next.data.db import get_session_factory
            from vmtools_next.data.models.build_map_art import MapArtTask
            Session = get_session_factory()
            s = Session()
            try:
                t = s.query(MapArtTask).filter(MapArtTask.task_id == self.task_id).first()
                if t is not None:
                    t.placed_blocks = int(st.get("done") or 0)
                    s.commit()
            finally:
                s.close()
        except Exception as exc:
            logger.debug("[%s] sync db failed: %s", self.task_id, exc)

    # ── 移动驱动：Python 前沿爬行 ──
    async def _ensure_in_area(self) -> bool:
        """死亡/被传走/掉下平台 → 复位到建造区北缘。

        M4：优先用正常寻路 move_to 复位；`/tp` 仅在显式开启兜底（VMT_MAPART_PRINTER_TP_FALLBACK=1）
        时使用（无 op 权限服务器不会无限刷指令）。返回是否已复位。
        """
        b = self._bounds
        pos = await self._player_pos()
        if b is None:
            return True
        x0, x1, y0, y1, z0, z1 = b
        need = False
        if pos is None:
            need = True
        else:
            px, py, pz = pos
            if py < y0 - 4:
                need = True
            elif px < x0 - 16 or px > x1 + 16 or pz < z0 - 16 or pz > z1 + 16:
                need = True
        if not need:
            return True
        tx, ty, tz = x0 + 0.5, float(y0), z0 - 1.5
        # 1) 先尝试正常寻路复位（不依赖 op）
        try:
            r = await self.client.move_to(int(x0), int(y0), int(z0 - 1), max_offset=1, timeout_ms=8000)
            if r and r.get("success"):
                self._fix_count += 1
                self._recover_fail = 0
                self.activity.push("info", f"bot 不在建造区（{pos}），已寻路复位到北缘")
                return True
        except Exception as exc:
            logger.debug("move_to recover failed: %s", exc)
        # 2) /tp 兜底：仅显式开启
        if os.environ.get("VMT_MAPART_PRINTER_TP_FALLBACK", "0") in ("1", "true", "True"):
            try:
                await self.client.send_chat(f"/tp @s {tx} {ty} {tz}")
                self._fix_count += 1
                self._recover_fail = 0
                self.activity.push("warn", f"bot 不在建造区（{pos}），已 /tp 拉回北缘 ({tx:.1f},{ty},{tz:.1f})")
                await self._sleep(1.5)
                return True
            except Exception as exc:
                logger.debug("tp back failed: %s", exc)
        # 3) 复位失败（未开启/权限不足/无路）→ 计数，交由 M2 超时升级 failed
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

    async def _find_frontier(self, pos) -> tuple[Optional[tuple[int, int, int]], Optional[dict]]:
        """滚动前沿：跳过已完成（缓存）、按未完成目标找到可站前沿点。

        修复 16×16 停滞：旧实现只扫「最近 24 个目标」，近处整片完成后该窗口全为已完成 →
        误判「无可站前沿」。现改为：
          - 维护 ``_done_cache``：确认完成的 key 不再读世界，直接跳过；
          - 按距离序遍历**全部**目标，对「未知/未完成」目标累计世界读取，直到命中可站前沿
            或达到扫描预算 ``_scan_budget``（预算只计未知目标读取，避免大图每步读爆）。
        这样近处已完成目标不会遮蔽远处未完成目标。
        """
        if pos is None:
            return None, None
        self._wcache = {}  # L8：每趟扫描重置世界读取缓存
        px, py, pz = pos[0], pos[1], pos[2]
        ordered = sorted(
            self.targets,
            key=lambda t: (t["x"] - px) ** 2 + (t["z"] - pz) ** 2,
        )
        reads = 0
        for t in ordered:
            key = (t["x"], t["y"], t["z"])
            if key in self._done_cache:
                continue  # 已完成（缓存），不读世界、不遮蔽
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

    async def _crawl_step(self, st: dict) -> None:
        now = time.monotonic()
        if now - self._last_move_ts < self.move_interval_ms / 1000.0:
            return
        await self._ensure_in_area()
        pos = await self._player_pos()
        stand, target = await self._find_frontier(pos)
        if stand is None:
            # 无可达前沿：可能引擎还在放当前范围，或某些目标不可达；累计停滞日志
            self._stall += 1
            if self._stall in (6, 20, 60):
                self.activity.push("warn", "暂无可站前沿（等待引擎放置/可能是不可达目标）")
            return
        self._stall = 0
        self._last_move_ts = now
        moved = False
        try:
            res = await self.client.move_to(stand[0], stand[1], stand[2], max_offset=0, timeout_ms=8000)
            moved = bool(res and res.get("success"))
        except Exception as exc:
            logger.debug("move_to frontier failed (%s): %s", stand, exc)
        if moved:
            self.activity.push(
                "info", f"前沿推进 → 站 ({stand[0]},{stand[1]},{stand[2]}) 目标({target['x']},{target['y']},{target['z']})")
        else:
            # 寻路失败兜底：/tp 直传到前沿站（默认关闭；无 op 环境避免刷指令，需显式开启）
            if os.environ.get("VMT_MAPART_PRINTER_TP_FALLBACK", "0") in ("1", "true", "True"):
                try:
                    await self.client.send_chat(
                        f"/tp @s {stand[0] + 0.5} {stand[1]} {stand[2] + 0.5}")
                    await self._sleep(0.8)
                    self.activity.push(
                        "warn", f"寻路失败 → /tp 兜底到前沿 ({stand[0]},{stand[1]},{stand[2]})")
                except Exception as exc:
                    logger.debug("tp fallback failed: %s", exc)

    async def _recover_if_needed(self) -> None:
        # 引擎 autoAdvance 模式下 Python 仅做死亡/掉落复位兜底
        await self._ensure_in_area()

    # ── 完成/失败收尾 ──
    async def _scan_world_placed(self, cap: int = 4096):
        """按世界真值统计「真实已放」坐标集合。过大(>cap)返回 None（改由引擎口径）。"""
        if len(self.targets) > cap:
            return None
        self._wcache = {}
        out: set = set()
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
            # 目标过大不逐格扫：仅当引擎无失败且 done>=total 时才敢判全量
            if failed_n == 0 and skipped_n == 0 and done_engine >= total:
                placed_count = total
                placed_keys = None  # 视为全部（下面 bulk 标记）
            else:
                placed_count = min(done_engine, total)
                placed_keys = set()
        else:
            placed_count = len(placed_set)
            placed_keys = placed_set if placed_count < total else None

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
                                rows = s.query(MapArtBlockState).filter(
                                    MapArtBlockState.task_id == self.task_id).all()
                                for r in rows:
                                    if (r.x, r.y, r.z) in placed_keys:
                                        r.placed = True
                                        r.verified = True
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

    task = db.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
    if task is None:
        return False, "任务不存在"

    targets = build_targets(db, task_id)
    if not targets:
        return False, "任务无方块数据（投影解析结果缺失），无法启动"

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

    engine_config = default_engine_config()
    try:
        res = await plugin.start_from_targets(
            targets=targets, bot_id=bot_id, engine_config=engine_config,
            name=f"mapart:{task_id}",
        )
    except Exception as exc:
        logger.exception("[%s] start_from_targets 异常", task_id)
        return False, f"打印机启动异常：{exc}"
    if not res or not res.get("success"):
        return False, f"打印机启动失败：{(res or {}).get('error')}"

    # 绑定 bot→task：printer 事件额外按 build_{task_id} room 定向推送（全局广播保留）
    try:
        if hasattr(plugin, "bind_task"):
            plugin.bind_task(bot_id, task_id)
    except Exception:
        pass

    coord = MapArtSweeperCoordinator(
        task_id=task_id, task=task, targets=targets,
        bot_id=bot_id, bot_name=bot_name, client=client, plugin=plugin,
    )
    await coord.start(bot_mcps)
    register_coordinator(task_id, coord)
    logger.info("[%s] 打印机承接已启动：%d 目标 bot=%s", task_id, len(targets), bot_id)
    return True, "started"
