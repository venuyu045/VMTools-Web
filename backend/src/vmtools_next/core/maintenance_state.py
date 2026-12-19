"""服务器维护状态机（2026-12-11 契约三/四/五，交付项3）。

三态：``RUNNING`` / ``SUSPECTED`` / ``MAINTENANCE``（见 ``dispatch_contract.ServerState``）。

流程（严格按契约五.4）：
  1. Bot 断线重连连续失败达阈值（默认 3，可配）→ 进入 ``SUSPECTED``，触发两层探测。
  2. **两层验证**：
       a) Server List Ping（TCP status）判端口是否在线；
       b) 派**备用探测 Bot** 登录验证（区分「端口维护」vs「单账号被踢/凭证失效」）。
     - ping 不通 → 端口级维护 → ``MAINTENANCE``；
     - ping 通 + 备用 bot 登录成功 → 服务器正常 → ``RUNNING``；
     - ping 通 + 备用 bot 登录失败 → 个体问题（账号/凭证），不判维护（保持原态/回 RUNNING）。
  3. 证实 ``MAINTENANCE``：暂停所有运行任务（含地图画）并落盘断点，
     ``MapArtTask.status='paused'``、``pause_reason='PAUSED_BY_MAINTENANCE'``。
  4. 维护期每 ``probe_interval_s``（默认 3600，可配短）自动探测；也支持手动 probe。
  5. 恢复 ``RUNNING``：错峰（3~10s）重连，**仅恢复 ``pause_reason=PAUSED_BY_MAINTENANCE``**
     的任务，**严禁恢复 ``PAUSED_BY_USER``**。

副作用：每次探测写 ``dispatch_probe_history``，状态变化 emit ``server_status_update``。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import socket
import struct
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from vmtools_next.core.dispatch_contract import (
    DEFAULT_MAINT_FAILURE_THRESHOLD,
    DEFAULT_PROBE_INTERVAL_S,
    PauseReason,
    ServerState,
    SocketEvent,
)

logger = logging.getLogger("vmtools.dispatch.maintenance")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt) -> Optional[str]:
    return dt.isoformat() if dt else None


def _session():
    from vmtools_next.data.db import get_session_factory

    return get_session_factory()()


def _models():
    from vmtools_next.data.models import dispatch as m

    return m


# ──────────────────────────────────────────────
# Minecraft Server List Ping（1.7+ 协议，纯 socket 实现）
# ──────────────────────────────────────────────

def _varint_encode(value: int) -> bytes:
    out = b""
    value &= 0xFFFFFFFF
    while True:
        temp = value & 0x7F
        value >>= 7
        if value:
            out += bytes((temp | 0x80,))
        else:
            out += bytes((temp,))
            return out


def _read_varint(sock: socket.socket) -> int:
    num = 0
    for i in range(5):
        b = sock.recv(1)
        if not b:
            raise ConnectionError("连接被对端关闭")
        byte = b[0]
        num |= (byte & 0x7F) << (7 * i)
        if not (byte & 0x80):
            return num
    raise ValueError("VarInt 过长")


def server_list_ping(host: str, port: int = 25565, timeout: float = 3.0) -> tuple[bool, str]:
    """原生 Server List Ping（status 握手），返回 (端口是否在线, 详情)。

    只判「端口/服务是否响应 status」——不做登录。异常一律视为端口不通。
    """
    if not host:
        return False, "未配置服务器地址"
    try:
        with socket.create_connection((host, int(port)), timeout=float(timeout)) as sock:
            sock.settimeout(float(timeout))
            # Handshake（protocol -1 / next state 1=status）
            host_bytes = host.encode("utf-8")
            handshake = (
                _varint_encode(0x00)          # packet id
                + _varint_encode(0)           # protocol version（0 = 仅探测）
                + _varint_encode(len(host_bytes)) + host_bytes
                + struct.pack(">H", int(port))
                + _varint_encode(1)           # next state = status
            )
            sock.sendall(_varint_encode(len(handshake)) + handshake)
            # Status Request
            sock.sendall(_varint_encode(1) + _varint_encode(0x00))
            _length = _read_varint(sock)
            packet_id = _read_varint(sock)
            if packet_id != 0x00:
                return True, f"端口可达（返回包 id={packet_id}）"
            json_len = _read_varint(sock)
            raw = b""
            while len(raw) < json_len:
                chunk = sock.recv(json_len - len(raw))
                if not chunk:
                    break
                raw += chunk
            try:
                data = json.loads(raw.decode("utf-8", errors="replace"))
                ver = (data.get("version") or {}).get("name")
                return True, f"端口可达" + (f"（{ver}）" if ver else "")
            except Exception:
                return True, "端口可达（status 响应非 JSON）"
    except socket.timeout:
        return False, f"端口探测超时（{timeout}s）"
    except ConnectionRefusedError:
        return False, "端口拒绝连接（服务未监听）"
    except OSError as e:
        return False, f"端口不可达：{e}"
    except Exception as e:  # noqa: BLE001
        return False, f"端口探测失败：{e}"


async def _maybe_await(value):
    if inspect.isawaitable(value):
        return await value
    return value


# ──────────────────────────────────────────────
# 状态机
# ──────────────────────────────────────────────

class MaintenanceStateMachine:
    """服务器维护状态机（进程内单例，状态落 DB 单例行 id=1）。"""

    def __init__(self):
        self._bg_task: Optional[asyncio.Task] = None
        self._running = False
        self._probing = False

    # ── 行初始化 ──

    def _ensure_row(self, db):
        m = _models()
        row = db.query(m.DispatchServerStatus).filter(
            m.DispatchServerStatus.id == 1).first()
        if row is not None:
            return row
        cfg = None
        try:
            from vmtools_next.config import get_config

            cfg = getattr(get_config(), "mineflayer", None)
        except Exception:
            cfg = None
        row = m.DispatchServerStatus(
            id=1,
            state=ServerState.RUNNING,
            since=_now(),
            consecutive_failures=0,
            failure_threshold=int(getattr(cfg, "dispatch_failure_threshold",
                                          DEFAULT_MAINT_FAILURE_THRESHOLD) or DEFAULT_MAINT_FAILURE_THRESHOLD),
            probe_bot_id=str(getattr(cfg, "dispatch_probe_bot_id", "") or ""),
            probe_interval_s=int(getattr(cfg, "dispatch_probe_interval_s",
                                         DEFAULT_PROBE_INTERVAL_S) or DEFAULT_PROBE_INTERVAL_S),
            next_probe_at=None,
            last_probe_result="",
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row

    # ── 读取 / 配置 ──

    @staticmethod
    def _row_to_dict(row) -> dict:
        return {
            "state": row.state,
            "since": _iso(row.since),
            "consecutive_failures": int(row.consecutive_failures or 0),
            "failure_threshold": int(row.failure_threshold or DEFAULT_MAINT_FAILURE_THRESHOLD),
            "probe_bot_id": row.probe_bot_id or "",
            "probe_interval_s": int(row.probe_interval_s or DEFAULT_PROBE_INTERVAL_S),
            "next_probe_at": _iso(row.next_probe_at),
            "last_probe_result": row.last_probe_result or "",
        }

    def get_status(self, db, include_history: bool = False) -> dict:
        row = self._ensure_row(db)
        data = self._row_to_dict(row)
        if include_history:
            m = _models()
            rows = db.query(m.DispatchProbeHistory).order_by(
                m.DispatchProbeHistory.ts.desc()).limit(50).all()
            data["history"] = [
                {
                    "ts": _iso(r.ts),
                    "state_from": r.state_from,
                    "state_to": r.state_to,
                    "method": r.method,
                    "ok": bool(r.ok),
                    "detail": r.detail or "",
                }
                for r in rows
            ]
        return data

    def update_config(self, db, failure_threshold: Optional[int] = None,
                      probe_interval_s: Optional[int] = None,
                      probe_bot_id: Optional[str] = None) -> dict:
        row = self._ensure_row(db)
        if failure_threshold is not None:
            row.failure_threshold = max(1, int(failure_threshold))
        if probe_interval_s is not None:
            row.probe_interval_s = max(10, int(probe_interval_s))
            if row.state == ServerState.MAINTENANCE:
                row.next_probe_at = _now() + timedelta(seconds=row.probe_interval_s)
        if probe_bot_id is not None:
            row.probe_bot_id = str(probe_bot_id or "")
        row.updated_at = _now()
        db.commit()
        db.refresh(row)
        return self.get_status(db, include_history=False)

    # ── 探测目标 / 登录验证 ──

    def _probe_target(self, db, row) -> tuple[str, int]:
        try:
            from vmtools_next.data.models.mcc_remote import MccInstanceModel

            inst = None
            if row.probe_bot_id:
                inst = db.query(MccInstanceModel).filter(
                    MccInstanceModel.bot_id == row.probe_bot_id,
                    MccInstanceModel.deleted_at.is_(None),
                ).first()
            if inst is None:
                inst = db.query(MccInstanceModel).filter(
                    MccInstanceModel.deleted_at.is_(None),
                    MccInstanceModel.mc_server_host != "",
                ).first()
            if inst is not None and inst.mc_server_host:
                return inst.mc_server_host, int(inst.mc_server_port or 25565)
        except Exception as e:
            logger.debug("probe target lookup failed: %s", e)
        return "127.0.0.1", 25565

    async def _default_login_probe(self, db, probe_bot_id: str) -> tuple[bool, str]:
        """备用 Bot 登录验证：优先看是否已在线；否则尝试拉起其实例再判定。"""
        if not probe_bot_id:
            return True, "未配置备用探测Bot（仅端口探测通过）"

        def _get_client():
            try:
                from vmtools_next.main import get_pool_for_engine

                pool = get_pool_for_engine("mineflayer")
                return pool.get_client(probe_bot_id) if pool else None
            except Exception:
                return None

        client = _get_client()
        if client is not None and getattr(client, "is_connected", False):
            return True, "备用bot在线，登录验证通过"

        cfg = getattr(getattr(__import__("vmtools_next.config", fromlist=["get_config"]), "get_config")(), "mineflayer", None)
        auto_spawn = bool(getattr(cfg, "dispatch_probe_auto_spawn", True))
        wait_s = float(getattr(cfg, "dispatch_probe_login_wait_s", 20.0) or 20.0)
        if not auto_spawn:
            return True, "备用bot未连接且禁用自动拉起（按端口可达判定）"

        try:
            from vmtools_next.data.models.mcc_remote import MccInstanceModel
            from vmtools_next.main import get_mineflayer_process_manager

            inst = db.query(MccInstanceModel).filter(
                MccInstanceModel.bot_id == probe_bot_id,
                MccInstanceModel.deleted_at.is_(None),
            ).first()
            if inst is None:
                return True, "备用探测bot无实例（按端口可达判定）"
            pm = get_mineflayer_process_manager()
            if pm is None:
                return True, "进程管理器未就绪（按端口可达判定）"
            # 记录本次探活是否自己拉起了实例：只有 start_instance 返回 status == "started"
            # 才算「本次启动」；返回 "running"（本来就在运行）或其它值都不能停。
            spawned = False
            try:
                start_result = await pm.start_instance(inst.instance_id)
                spawned = isinstance(start_result, dict) and start_result.get("status") == "started"
            except Exception as e:  # noqa: BLE001
                logger.debug("probe bot start failed: %s", e)

            # 本次探活拉起的实例：无论成功 / 失败 / 超时 / 异常，返回前都要停掉。
            try:
                deadline = time.monotonic() + wait_s
                while time.monotonic() < deadline:
                    client = _get_client()
                    if client is not None and getattr(client, "is_connected", False):
                        return True, "备用bot登录成功"
                    await asyncio.sleep(1.0)
                return False, f"备用bot登录失败（{wait_s:.0f}s 内未连接）"
            finally:
                if spawned:
                    try:
                        await pm.stop_instance(inst.instance_id, preserve_desired_state=False)
                    except Exception as e:  # noqa: BLE001
                        # 停止失败只记 warning，不影响本次探活结果
                        logger.warning("probe bot stop failed: %s", e)
        except Exception as e:  # noqa: BLE001
            # 探测机制本身异常不应误判维护：按「端口可达」处理
            return True, f"备用探测异常（按端口可达判定）：{e}"

    # ── 探测主流程 ──

    async def probe(self, db=None, manual: bool = False,
                    ping_fn=None, login_fn=None) -> dict:
        """执行一次两层探测，返回服务器状态 dict。

        ``ping_fn`` / ``login_fn`` 可注入（单测用）：接受零参可调用，返回
        ``(ok, detail)`` 或可 await 的同结构。默认走真实 Ping + 备用bot登录。
        """
        own = db is None
        if own:
            db = _session()
        if self._probing:
            # 已在探测中：直接返回当前状态
            try:
                return self.get_status(db, include_history=False)
            finally:
                if own:
                    db.close()
        self._probing = True
        try:
            row = self._ensure_row(db)
            state_from = row.state
            host, port = self._probe_target(db, row)

            if ping_fn is None:
                cfg = None
                try:
                    from vmtools_next.config import get_config

                    cfg = getattr(get_config(), "mineflayer", None)
                except Exception:
                    cfg = None
                timeout = float(getattr(cfg, "dispatch_probe_ping_timeout_s", 3.0) or 3.0)
                ping_ok, ping_detail = await asyncio.to_thread(
                    server_list_ping, host, port, timeout)
            else:
                ping_ok, ping_detail = await _maybe_await(ping_fn())

            method = "ping"
            ok = bool(ping_ok)
            detail = ping_detail
            if ping_ok:
                # 第二层：备用 bot 登录验证
                method = "login"
                if login_fn is None:
                    login_ok, login_detail = await self._default_login_probe(db, row.probe_bot_id)
                else:
                    login_ok, login_detail = await _maybe_await(login_fn())
                ok = bool(login_ok)
                detail = f"ping 通过（{ping_detail}）；登录验证：{login_detail}"
                if login_ok:
                    new_state = ServerState.RUNNING
                else:
                    # ping 通但登录失败 = 个体问题（账号/凭证），不判服务器维护
                    new_state = (ServerState.MAINTENANCE if state_from == ServerState.MAINTENANCE
                                 else ServerState.RUNNING)
            else:
                new_state = ServerState.MAINTENANCE

            changed = new_state != state_from
            row.last_probe_result = detail
            if changed:
                row.state = new_state
                row.since = _now()
            if new_state == ServerState.MAINTENANCE:
                row.next_probe_at = _now() + timedelta(seconds=int(row.probe_interval_s or DEFAULT_PROBE_INTERVAL_S))
            elif new_state == ServerState.RUNNING:
                row.next_probe_at = None
                if ping_ok and ok:
                    row.consecutive_failures = 0
            row.updated_at = _now()
            self._record_history(db, state_from, new_state, method, ok, detail)
            db.commit()
            db.refresh(row)

            # 状态转移副作用（暂停 / 恢复）
            if changed and new_state == ServerState.MAINTENANCE:
                await self._pause_all_running(db)
            elif changed and new_state == ServerState.RUNNING and state_from == ServerState.MAINTENANCE:
                await self._resume_maintenance(db)

            await self._emit_status(row)
            return self.get_status(db, include_history=False)
        except Exception as e:  # noqa: BLE001
            logger.warning("server probe failed: %s", e)
            try:
                db.rollback()
            except Exception:
                pass
            return self.get_status(db, include_history=False)
        finally:
            self._probing = False
            if own:
                db.close()

    def _record_history(self, db, state_from, state_to, method, ok, detail) -> None:
        try:
            m = _models()
            db.add(m.DispatchProbeHistory(
                ts=_now(), state_from=state_from, state_to=state_to,
                method=method, ok=bool(ok), detail=str(detail or "")[:2000],
            ))
        except Exception as e:
            logger.debug("record probe history failed: %s", e)

    # ── 状态转移副作用：暂停 / 恢复 ──

    async def _pause_all_running(self, db) -> int:
        """暂停所有运行中地图画任务并落盘断点，标 PAUSED_BY_MAINTENANCE。"""
        from vmtools_next.core.map_art.registry import resolve_coordinator
        from vmtools_next.data.models.build_map_art import MapArtTask

        paused = 0
        try:
            tasks = db.query(MapArtTask).filter(MapArtTask.status == "running").all()
            for t in tasks:
                coord = resolve_coordinator(t.task_id)
                if coord is not None:
                    try:
                        await coord.pause()
                    except Exception:
                        pass
                    # 落盘断点（_persist_progress 为 BaseCoordinator 既有能力）
                    persist = getattr(coord, "_persist_progress", None)
                    if callable(persist):
                        try:
                            await persist()
                        except Exception:
                            pass
                t.status = "paused"
                t.pause_reason = PauseReason.PAUSED_BY_MAINTENANCE
                paused += 1
            db.commit()
            if paused:
                logger.info("服务器维护：已暂停 %d 个运行任务并落盘断点", paused)
                await self._emit_queue_update()
        except Exception as e:  # noqa: BLE001
            logger.warning("pause all running failed: %s", e)
        return paused

    async def _resume_maintenance(self, db, stagger: bool = True) -> int:
        """恢复仅 PAUSED_BY_MAINTENANCE 的任务（错峰重连），绝不恢复 PAUSED_BY_USER。"""
        from vmtools_next.core.map_art.registry import resolve_coordinator, unregister_coordinator
        from vmtools_next.data.models.build_map_art import MapArtTask

        resumed = 0
        try:
            tasks = db.query(MapArtTask).filter(
                MapArtTask.status == "paused",
                MapArtTask.pause_reason == PauseReason.PAUSED_BY_MAINTENANCE,
            ).all()
            if not tasks:
                return 0
            ids = []
            for t in tasks:
                coord = resolve_coordinator(t.task_id)
                if coord is not None:
                    try:
                        await coord.stop()
                    except Exception:
                        pass
                    try:
                        unregister_coordinator(t.task_id)
                    except Exception:
                        pass
                # 置回 pending，交 TaskScheduler 重新启动（重新连接 bot、断点续建）
                t.status = "pending"
                t.pause_reason = None
                ids.append(t.task_id)
                resumed += 1
            db.commit()

            # 错峰触发（仅调度器就绪时；无调度器则保持 pending 待启动）
            try:
                from vmtools_next.core.task_scheduler import get_task_scheduler

                sched = get_task_scheduler()
            except Exception:
                sched = None
            if sched is not None:
                import random

                for _tid in ids:
                    if stagger:
                        await asyncio.sleep(random.uniform(3.0, 10.0))
                    try:
                        await sched.schedule_once()
                    except Exception:
                        pass
            logger.info("服务器恢复：%d 个维护暂停任务已进入续建队列", resumed)
            await self._emit_queue_update()
        except Exception as e:  # noqa: BLE001
            logger.warning("resume maintenance tasks failed: %s", e)
        return resumed

    # ── 上报入口（Bot 断线重连计数） ──

    def report_connection_failure(self, bot_id: str = "", detail: str = "", db=None) -> dict:
        """Bot 连接失败上报：累计失败计数，达阈值进入 SUSPECTED 并触发探测。"""
        own = db is None
        if own:
            db = _session()
        try:
            row = self._ensure_row(db)
            row.consecutive_failures = int(row.consecutive_failures or 0) + 1
            threshold = int(row.failure_threshold or DEFAULT_MAINT_FAILURE_THRESHOLD)
            changed = False
            if row.state == ServerState.RUNNING and row.consecutive_failures >= threshold:
                row.state = ServerState.SUSPECTED
                row.since = _now()
                row.next_probe_at = _now() + timedelta(seconds=min(int(row.probe_interval_s or 60), 30))
                changed = True
            row.last_probe_result = f"连接失败 x{row.consecutive_failures}" + (
                f"（{bot_id}: {detail}）" if bot_id else (f"（{detail}）" if detail else ""))
            row.updated_at = _now()
            db.commit()
            db.refresh(row)
            if changed:
                logger.warning("服务器疑似异常：连续失败 %d 次达阈值，进入 SUSPECTED 并触发探测",
                               row.consecutive_failures)
                self._schedule_probe()
            return self._row_to_dict(row)
        except Exception as e:  # noqa: BLE001
            logger.warning("report_connection_failure failed: %s", e)
            return {}
        finally:
            if own:
                db.close()

    def report_connection_success(self, bot_id: str = "", db=None) -> dict:
        """Bot 连接成功上报：清零失败计数；SUSPECTED → RUNNING。"""
        own = db is None
        if own:
            db = _session()
        try:
            row = self._ensure_row(db)
            row.consecutive_failures = 0
            row.updated_at = _now()
            if row.state == ServerState.SUSPECTED:
                row.state = ServerState.RUNNING
                row.since = _now()
                row.next_probe_at = None
                row.last_probe_result = "连接恢复，回到 RUNNING"
                db.commit()
                db.refresh(row)
                self._schedule_emit(row)
                return self._row_to_dict(row)
            db.commit()
            return self._row_to_dict(row)
        except Exception as e:  # noqa: BLE001
            logger.debug("report_connection_success failed: %s", e)
            return {}
        finally:
            if own:
                db.close()

    # ── emit ──

    async def _emit_status(self, row) -> None:
        try:
            from vmtools_next.data.db import sio

            await sio.emit(SocketEvent.SERVER_STATUS_UPDATE, self._row_to_dict(row))
        except Exception as e:
            logger.debug("emit server_status_update failed: %s", e)

    def _schedule_emit(self, row) -> None:
        try:
            asyncio.get_running_loop().create_task(self._emit_status(row))
        except RuntimeError:
            pass

    def _schedule_probe(self) -> None:
        try:
            asyncio.get_running_loop().create_task(self.probe())
        except RuntimeError:
            # 无事件循环（同步单测）→ 忽略
            pass

    async def _emit_queue_update(self) -> None:
        try:
            from vmtools_next.data.db import sio

            await sio.emit(SocketEvent.DISPATCH_QUEUE_UPDATE, {"ts": _now().isoformat()})
        except Exception:
            pass

    # ── 后台自动探活 ──

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._bg_task = asyncio.create_task(self._bg_loop())
        logger.info("服务器维护状态机已启动（自动探活后台协程）")

    async def stop(self) -> None:
        self._running = False
        if self._bg_task:
            self._bg_task.cancel()
            try:
                await self._bg_task
            except asyncio.CancelledError:
                pass
            self._bg_task = None

    async def _bg_loop(self) -> None:
        while self._running:
            try:
                await self._bg_tick()
            except Exception as e:  # noqa: BLE001
                logger.debug("maintenance bg tick failed: %s", e)
            # 10s 巡检一次（仅一次 DB 读，成本可忽略）；维护期 next_probe_at 到点即探测，
            # 支持把 probe_interval_s 配短（如 15/30s）用于联调/测试。
            await asyncio.sleep(10.0)

    async def _bg_tick(self) -> None:
        """维护期到点自动探测。"""

        def _load_due():
            """同步 DB 段：读状态行并判断是否到点（由 asyncio.to_thread 调用）。"""
            db = _session()
            try:
                row = self._ensure_row(db)
                if row.state != ServerState.MAINTENANCE:
                    return None
                if row.next_probe_at is None:
                    row.next_probe_at = _now() + timedelta(
                        seconds=int(row.probe_interval_s or DEFAULT_PROBE_INTERVAL_S))
                    db.commit()
                    return None
                nxt = row.next_probe_at
                if nxt.tzinfo is None:
                    nxt = nxt.replace(tzinfo=timezone.utc)
                return nxt
            finally:
                db.close()

        # 2026-12-17：同步 DB 段放线程池 + Session 读完即关，不跨 await 长期持有。
        nxt = await asyncio.to_thread(_load_due)
        if nxt is None:
            return
        if _now() >= nxt and not self._probing:
            await self.probe(manual=False)


# ──────────────────────────────────────────────
# 单例
# ──────────────────────────────────────────────

_MACHINE: Optional[MaintenanceStateMachine] = None


def get_maintenance_state() -> MaintenanceStateMachine:
    global _MACHINE
    if _MACHINE is None:
        _MACHINE = MaintenanceStateMachine()
    return _MACHINE


def reset_maintenance_state_for_tests() -> None:
    """单测重置单例（避免跨用例共享 _probing/_running 状态）。"""
    global _MACHINE
    _MACHINE = None
