"""自动追随多 Bot 编队协调器与追随历史持久化。

解决的问题：
1. 静态槽位错乱：单 Bot 启停、增派、掉线重连后自动重排全组 ``formation_index / formation_total``；
2. 信息孤岛：某 Bot 看不到目标（如刚 /tpask 落地或略远）时，将同组队友看到的**实时 MC 实体坐标、朝向与足迹轨迹**
   以 ``leader_pos / leader_heading / leader_trail`` 形式低延迟同步过去（绝不使用延迟巨大的 BlueMap）；
3. 实时性：后台以 0.35s 节奏维护内存实时快照，``/api/app/follow/overview`` 直接秒回缓存，App 可放心高频轮询；
4. 追随历史：原子持久化最近追随过的玩家与配置（队形、间距、距离、TP 开关、Bot 列表），支持一键恢复「上一个追随过的玩家」。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import pathlib
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

logger = logging.getLogger("vmtools.follow_coordinator")

VALID_FOLLOW_FORMATIONS = {"stack", "trail", "crowd", "line", "v_shape"}
MAX_HISTORY_ENTRIES = 20


def _default_history_path() -> pathlib.Path:
    # backend/src/vmtools_next/core/follow_coordinator.py -> backend/data/follow_history.json
    backend_dir = pathlib.Path(__file__).resolve().parent.parent.parent.parent
    return backend_dir / "data" / "follow_history.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clamp_spacing(value: Any, default: float = 1.8) -> float:
    try:
        v = float(value)
        if not (v == v):  # NaN
            return default
        return max(0.8, min(6.0, round(v, 2)))
    except (TypeError, ValueError):
        return default


def _clamp_distance(value: Any, default: float = 2.0) -> float:
    try:
        v = float(value)
        if not (v == v):
            return default
        return max(1.0, min(6.0, round(v, 2)))
    except (TypeError, ValueError):
        return default


def _norm_formation(value: Any, default: str = "stack") -> str:
    raw = str(value or "").strip().lower()
    return raw if raw in VALID_FOLLOW_FORMATIONS else default


class FollowHistoryStore:
    """线程安全的追随历史 JSON 持久化存储（原子替换防损坏）。"""

    def __init__(self, path: Optional[pathlib.Path] = None, max_entries: int = MAX_HISTORY_ENTRIES):
        self.path = pathlib.Path(path) if path is not None else _default_history_path()
        self.max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()
        self._loaded = False
        self._items: list[dict[str, Any]] = []

    def _ensure_loaded_locked(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            if not self.path.exists():
                self._items = []
                return
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                cleaned: list[dict[str, Any]] = []
                for entry in raw:
                    if not isinstance(entry, dict):
                        continue
                    player = str(entry.get("player") or "").strip()
                    if not player:
                        continue
                    cleaned.append({
                        "player": player,
                        "last_followed_at": str(entry.get("last_followed_at") or ""),
                        "follow_count": max(1, int(entry.get("follow_count") or 1)),
                        "formation": _norm_formation(entry.get("formation")),
                        "formation_spacing": _clamp_spacing(entry.get("formation_spacing")),
                        "distance": _clamp_distance(entry.get("distance")),
                        "use_tpask": bool(entry.get("use_tpask", True)),
                        "use_external_pos": bool(entry.get("use_external_pos", False)),
                        "bot_ids": list(dict.fromkeys(str(b).strip() for b in (entry.get("bot_ids") or []) if str(b).strip())),
                    })
                self._items = cleaned[: self.max_entries]
        except Exception as exc:
            logger.warning("load follow history failed (%s): %s", self.path, exc)
            self._items = []

    def _save_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(
                json.dumps(self._items, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, self.path)
        except Exception as exc:
            logger.warning("save follow history failed (%s): %s", self.path, exc)

    def record_follow(
        self,
        player: str,
        *,
        formation: Optional[str] = None,
        formation_spacing: Optional[float] = None,
        distance: Optional[float] = None,
        use_tpask: Optional[bool] = None,
        use_external_pos: Optional[bool] = None,
        bot_ids: Optional[list[str]] = None,
        merge_bots: bool = False,
    ) -> dict[str, Any]:
        clean = str(player or "").strip()
        if not clean:
            return {}
        key = clean.lower()
        with self._lock:
            self._ensure_loaded_locked()
            existing = next((it for it in self._items if str(it.get("player") or "").lower() == key), None)
            if existing is not None:
                self._items = [it for it in self._items if it is not existing]
                prev_bots = list(existing.get("bot_ids") or [])
                if bot_ids is not None:
                    new_bots = [str(b).strip() for b in bot_ids if str(b).strip()]
                    merged_bots = list(dict.fromkeys(prev_bots + new_bots)) if merge_bots else list(dict.fromkeys(new_bots))
                else:
                    merged_bots = prev_bots
                entry = {
                    "player": clean,
                    "last_followed_at": _now_iso(),
                    "follow_count": int(existing.get("follow_count") or 0) + 1,
                    "formation": _norm_formation(formation, existing.get("formation", "stack")) if formation is not None else _norm_formation(existing.get("formation")),
                    "formation_spacing": _clamp_spacing(formation_spacing, existing.get("formation_spacing", 1.8)) if formation_spacing is not None else _clamp_spacing(existing.get("formation_spacing")),
                    "distance": _clamp_distance(distance, existing.get("distance", 2.0)) if distance is not None else _clamp_distance(existing.get("distance")),
                    "use_tpask": bool(use_tpask) if use_tpask is not None else bool(existing.get("use_tpask", True)),
                    "use_external_pos": bool(use_external_pos) if use_external_pos is not None else bool(existing.get("use_external_pos", False)),
                    "bot_ids": merged_bots[:64],
                }
            else:
                new_bots = list(dict.fromkeys(str(b).strip() for b in (bot_ids or []) if str(b).strip()))
                entry = {
                    "player": clean,
                    "last_followed_at": _now_iso(),
                    "follow_count": 1,
                    "formation": _norm_formation(formation),
                    "formation_spacing": _clamp_spacing(formation_spacing),
                    "distance": _clamp_distance(distance),
                    "use_tpask": True if use_tpask is None else bool(use_tpask),
                    "use_external_pos": False if use_external_pos is None else bool(use_external_pos),
                    "bot_ids": new_bots[:64],
                }
            self._items.insert(0, entry)
            self._items = self._items[: self.max_entries]
            self._save_locked()
            return dict(entry)

    def update_formation(
        self,
        player: str,
        formation: str,
        formation_spacing: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        clean = str(player or "").strip()
        if not clean:
            return None
        key = clean.lower()
        norm_form = _norm_formation(formation)
        with self._lock:
            self._ensure_loaded_locked()
            existing = next((it for it in self._items if str(it.get("player") or "").lower() == key), None)
            if existing is None:
                return None
            existing["formation"] = norm_form
            if formation_spacing is not None:
                existing["formation_spacing"] = _clamp_spacing(formation_spacing, existing.get("formation_spacing", 1.8))
            self._save_locked()
            return dict(existing)

    def list_history(self) -> list[dict[str, Any]]:
        with self._lock:
            self._ensure_loaded_locked()
            return [dict(it) for it in self._items]

    def get_last(self) -> Optional[dict[str, Any]]:
        with self._lock:
            self._ensure_loaded_locked()
            return dict(self._items[0]) if self._items else None

    def remove(self, player: str) -> bool:
        key = str(player or "").strip().lower()
        if not key:
            return False
        with self._lock:
            self._ensure_loaded_locked()
            before = len(self._items)
            self._items = [it for it in self._items if str(it.get("player") or "").lower() != key]
            changed = len(self._items) != before
            if changed:
                self._save_locked()
            return changed

    def clear(self) -> int:
        with self._lock:
            self._ensure_loaded_locked()
            cnt = len(self._items)
            if cnt:
                self._items = []
                self._save_locked()
            return cnt


def _default_load_instances() -> list[dict[str, Any]]:
    from vmtools_next.data.db import get_session_factory
    from vmtools_next.data.models.mcc_remote import MccInstanceModel

    db = get_session_factory()()
    try:
        rows = (
            db.query(MccInstanceModel)
            .filter(
                MccInstanceModel.deleted_at.is_(None),
                MccInstanceModel.bot_engine == "rust_afk",
            )
            .all()
        )
        out = [
            {
                "instance_id": str(i.instance_id),
                "bot_id": str(i.bot_id or i.slug or i.instance_id),
                "slug": str(i.slug or ""),
                "display_name": str(i.display_name or i.slug or i.bot_id or i.instance_id),
                "mc_username": str(i.mc_username or ""),
                "status": str(i.status or ""),
            }
            for i in rows
        ]
        out.sort(key=lambda x: (x["display_name"].lower(), x["instance_id"]))
        return out
    finally:
        db.close()


def _default_get_pool() -> Any:
    from vmtools_next.main import get_pool_for_engine

    return get_pool_for_engine("rust_afk")


class FollowCoordinator:
    """多 Bot 自动追随实时编队协调器（槽位重排 + 实时坐标/足迹共享 + 内存快照缓存）。"""

    def __init__(
        self,
        *,
        active_interval_s: float = 0.35,
        idle_interval_s: float = 2.0,
        status_timeout_s: float = 0.85,
        config_timeout_s: float = 1.5,
        load_instances: Optional[Callable[[], list[dict[str, Any]]]] = None,
        get_pool: Optional[Callable[[], Any]] = None,
        history_store: Optional[FollowHistoryStore] = None,
    ):
        self.active_interval_s = max(0.2, float(active_interval_s))
        self.idle_interval_s = max(0.5, float(idle_interval_s))
        self.status_timeout_s = max(0.4, float(status_timeout_s))
        self.config_timeout_s = max(0.5, float(config_timeout_s))
        self._load_instances = load_instances or _default_load_instances
        self._get_pool = get_pool or _default_get_pool
        self.history = history_store or FollowHistoryStore()

        self._task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
        self._bots_snapshot: list[dict[str, Any]] = []
        self._snapshot_at: float = 0.0
        self._target_configs: dict[str, dict[str, Any]] = {}
        self._last_sync_at: float = 0.0
        self._last_error: str = ""
        self._reconcile_count: int = 0
        self._slot_updates_sent: int = 0
        self._swarm_syncs_sent: int = 0
        self._cached_online_players: dict[str, str] = {}
        self._last_full_fetch_at: float = 0.0

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def set_target_config(
        self,
        player: str,
        *,
        formation: Optional[str] = None,
        formation_spacing: Optional[float] = None,
    ) -> None:
        key = str(player or "").strip().lower()
        if not key:
            return
        cur = dict(self._target_configs.get(key) or {"formation": "stack", "formation_spacing": 1.8})
        if formation is not None:
            cur["formation"] = _norm_formation(formation, cur["formation"])
        if formation_spacing is not None:
            cur["formation_spacing"] = _clamp_spacing(formation_spacing, cur["formation_spacing"])
        self._target_configs[key] = cur

    def get_target_config(self, player: str) -> Optional[dict[str, Any]]:
        key = str(player or "").strip().lower()
        cfg = self._target_configs.get(key)
        return dict(cfg) if cfg else None

    async def start(self) -> None:
        if self.is_running:
            return
        self._task = asyncio.get_running_loop().create_task(self._loop(), name="follow-coordinator")
        logger.info("FollowCoordinator started (active=%.2fs idle=%.2fs)", self.active_interval_s, self.idle_interval_s)

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        logger.info("FollowCoordinator stopped")

    async def _loop(self) -> None:
        try:
            while True:
                has_active = False
                try:
                    bots = await self.refresh_and_reconcile()
                    has_active = any(
                        bool((b.get("follow") or {}).get("enabled"))
                        for b in bots
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._last_error = str(exc)
                    logger.debug("follow coordinator tick failed: %s", exc)
                await asyncio.sleep(self.active_interval_s if has_active else self.idle_interval_s)
        except asyncio.CancelledError:
            pass

    async def get_snapshot(self, *, max_age_s: float = 1.2) -> tuple[list[dict[str, Any]], int]:
        """返回 (bots_snapshot, snapshot_age_ms)；缓存新鲜直接秒回，避免压垮 Bot WS。"""
        age = time.monotonic() - self._snapshot_at if self._snapshot_at > 0 else 9999.0
        if self._bots_snapshot and age <= max_age_s:
            return list(self._bots_snapshot), int(max(0.0, age) * 1000)
        bots = await self.refresh_and_reconcile()
        age2 = time.monotonic() - self._snapshot_at if self._snapshot_at > 0 else 0.0
        return list(bots), int(max(0.0, age2) * 1000)

    async def sync_now(self) -> list[dict[str, Any]]:
        """立刻执行一轮状态刷新 + 编队槽位重排 + 实时坐标同步。"""
        return await self.refresh_and_reconcile(force_swarm=True)

    async def refresh_and_reconcile(self, *, force_swarm: bool = False) -> list[dict[str, Any]]:
        async with self._lock:
            pool = self._get_pool()
            try:
                instances = await asyncio.to_thread(self._load_instances)
            except Exception as exc:
                self._last_error = str(exc)
                return list(self._bots_snapshot)

            use_compact = (time.monotonic() - self._last_full_fetch_at) < 3.0 and not force_swarm

            async def _fetch_one(inst: dict[str, Any]) -> dict[str, Any]:
                bot_id = inst["bot_id"]
                client = pool.get_client(bot_id) if pool is not None else None
                connected = bool(client is not None and getattr(client, "is_connected", False))
                item: dict[str, Any] = {
                    **inst,
                    "ws_connected": connected,
                    "follow": None,
                    "error": "",
                }
                if connected:
                    try:
                        req_params: dict[str, Any] = {"bot_id": bot_id}
                        if use_compact:
                            req_params["compact"] = True
                        resp = await client._send_request(
                            "follow_player_status",
                            req_params,
                            timeout=self.status_timeout_s,
                        )
                        if isinstance(resp, dict):
                            if use_compact and not resp.get("online_players") and self._cached_online_players:
                                resp["online_players"] = list(self._cached_online_players.values())
                            elif not use_compact:
                                for name in (resp.get("online_players") or []):
                                    clean = str(name or "").strip()
                                    if clean:
                                        self._cached_online_players.setdefault(clean.lower(), clean)
                            item["follow"] = resp
                        else:
                            item["error"] = "返回格式异常"
                    except Exception as exc:
                        item["error"] = str(exc)
                return item

            bots = list(await asyncio.gather(*(_fetch_one(i) for i in instances))) if instances else []
            if not use_compact:
                self._last_full_fetch_at = time.monotonic()
            self._bots_snapshot = bots
            self._snapshot_at = time.monotonic()
            self._reconcile_count += 1

            # ── 分组编队调度 ──
            groups: dict[str, list[dict[str, Any]]] = {}
            for item in bots:
                if not item.get("ws_connected"):
                    continue
                st = item.get("follow")
                if not isinstance(st, dict) or not st.get("enabled"):
                    continue
                pname = str(st.get("player") or "").strip()
                if not pname:
                    continue
                groups.setdefault(pname.lower(), []).append(item)

            now = time.monotonic()
            should_sync_swarm = force_swarm or (now - self._last_sync_at >= 0.35)
            updates: list[tuple[dict[str, Any], dict[str, Any], bool, bool]] = []

            for key, members in groups.items():
                # 稳定排序：保证每次新增/移除/重连后槽位整齐一致
                members.sort(key=lambda b: (str(b.get("display_name") or "").lower(), str(b.get("instance_id") or "")))
                total = len(members)
                cfg = self._target_configs.get(key)
                if cfg is None:
                    # 首次发现该目标组（例如进程重启后）：选取多数 Bot 使用的队形，避免乱跳
                    first_st = members[0]["follow"]
                    form_counts: dict[str, int] = {}
                    for m in members:
                        fm = _norm_formation(m["follow"].get("formation"))
                        form_counts[fm] = form_counts.get(fm, 0) + 1
                    best_form = max(form_counts.items(), key=lambda kv: kv[1])[0]
                    cfg = {
                        "formation": best_form,
                        "formation_spacing": _clamp_spacing(first_st.get("formation_spacing")),
                    }
                    self._target_configs[key] = cfg

                want_form = _norm_formation(cfg["formation"])
                want_spacing = _clamp_spacing(cfg["formation_spacing"])

                # 选取视野最鲜活的领队 Bot（必须直接看到实时 MC 实体）
                leader = None
                best_age = 10**9
                for m in members:
                    st = m["follow"]
                    if not st.get("target_entity_visible") or not isinstance(st.get("target_position"), dict):
                        continue
                    age_ms = st.get("entity_age_ms")
                    age_val = int(age_ms) if isinstance(age_ms, (int, float)) else 500
                    if age_val < best_age:
                        best_age = age_val
                        leader = m

                leader_pos = leader["follow"].get("target_position") if leader else None
                leader_dim = str(leader["follow"].get("dimension") or "") if leader else ""
                leader_heading = leader["follow"].get("target_heading") if leader else None
                leader_trail = leader["follow"].get("target_trail_tail") if leader else None
                leader_player = str(leader["follow"].get("player") or "") if leader else ""
                leader_trail_len = int(leader["follow"].get("trail_points") or 0) if leader else 0

                for idx, m in enumerate(members):
                    st = m["follow"]
                    cur_form = _norm_formation(st.get("formation"))
                    cur_idx = int(st.get("formation_index") or 0)
                    cur_total = int(st.get("formation_total") or 1)
                    cur_spacing = _clamp_spacing(st.get("formation_spacing"))
                    need_slot = (
                        cur_form != want_form
                        or cur_idx != idx
                        or cur_total != total
                        or abs(cur_spacing - want_spacing) > 0.05
                    )
                    need_swarm = False
                    if should_sync_swarm and leader is not None and m is not leader and isinstance(leader_pos, dict):
                        m_visible = bool(st.get("target_entity_visible"))
                        m_trail_len = int(st.get("trail_points") or 0)
                        m_dim = str(st.get("dimension") or "").strip().lower()
                        l_dim = leader_dim.strip().lower()
                        same_dim = (not m_dim or not l_dim or m_dim == l_dim)
                        # 仅当队友与领队在同一维度且距离较近（水平 <= 22m, |dy| <= 10m）时才同步坐标，
                        # 绝不用远距 swarm 坐标拖着掉队 Bot 跑 A* 或阻断 /tpask！
                        close_enough = False
                        m_self_pos = st.get("self_position")
                        if same_dim and isinstance(m_self_pos, dict):
                            try:
                                dx = float(m_self_pos["x"]) - float(leader_pos["x"])
                                dy = float(m_self_pos["y"]) - float(leader_pos["y"])
                                dz = float(m_self_pos["z"]) - float(leader_pos["z"])
                                close_enough = (dx * dx + dz * dz) <= (22.0 * 22.0) and abs(dy) <= 10.0
                            except Exception:
                                close_enough = False
                        if close_enough and (not m_visible or (want_form == "trail" and m_trail_len + 2 < leader_trail_len)):
                            need_swarm = True
                    if not need_slot and not need_swarm:
                        continue
                    params: dict[str, Any] = {
                        "bot_id": m["bot_id"],
                    }
                    if need_slot:
                        params["formation"] = want_form
                        params["formation_index"] = idx
                        params["formation_total"] = total
                        params["formation_spacing"] = want_spacing
                    if need_swarm and isinstance(leader_pos, dict):
                        params["leader_player"] = leader_player
                        params["leader_pos"] = leader_pos
                        if leader_dim:
                            params["leader_dimension"] = leader_dim
                        if isinstance(leader_heading, list) and len(leader_heading) >= 2:
                            params["leader_heading"] = leader_heading[:2]
                        if isinstance(leader_trail, list) and leader_trail:
                            params["leader_trail"] = leader_trail
                    updates.append((m, params, need_slot, need_swarm))

            if should_sync_swarm:
                self._last_sync_at = now

            if updates and pool is not None:
                async def _push_one(m: dict[str, Any], params: dict[str, Any], is_slot: bool, is_swarm: bool) -> None:
                    client = pool.get_client(m["bot_id"])
                    if client is None or not getattr(client, "is_connected", False):
                        return
                    try:
                        resp = await client._send_request(
                            "follow_player_config",
                            params,
                            timeout=self.config_timeout_s,
                        )
                        if isinstance(resp, dict):
                            m["follow"] = resp
                        if is_slot:
                            self._slot_updates_sent += 1
                        if is_swarm:
                            self._swarm_syncs_sent += 1
                    except Exception as exc:
                        logger.debug("follow coordinator config push failed bot=%s: %s", m["bot_id"], exc)

                await asyncio.gather(*(_push_one(m, p, s, sw) for m, p, s, sw in updates))
                self._bots_snapshot = bots
                self._snapshot_at = time.monotonic()

            self._last_error = ""
            return list(bots)


_COORDINATOR: Optional[FollowCoordinator] = None


def get_follow_coordinator() -> FollowCoordinator:
    global _COORDINATOR
    if _COORDINATOR is None:
        _COORDINATOR = FollowCoordinator()
    return _COORDINATOR


async def start_follow_coordinator() -> None:
    await get_follow_coordinator().start()


async def stop_follow_coordinator() -> None:
    if _COORDINATOR is not None:
        await _COORDINATOR.stop()
