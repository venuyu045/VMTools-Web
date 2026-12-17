"""Session pool for mineflayer bot WebSocket connections.

Manages MineflayerBridgeClient instances per bot, with health checks.
Unlike MccSessionPool, no event polling is needed — mineflayer pushes
events via WebSocket automatically.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from .mineflayer_client import MineflayerBridgeClient

logger = logging.getLogger("vmtools.mineflayer_session_pool")


class MineflayerSessionPool:
    """Manages mineflayer bot WebSocket connections.

    One MineflayerBridgeClient per bot. Health checks via WS ping/pong
    (handled by the websockets library automatically).
    """

    def __init__(self, health_check_interval: float = 5.0):
        self._clients: dict[str, MineflayerBridgeClient] = {}
        self._health_check_interval = health_check_interval
        self._health_check_task: Optional[asyncio.Task] = None
        self._running = False

    @property
    def running(self) -> bool:
        return self._running

    def get_client(self, bot_id: str) -> Optional[MineflayerBridgeClient]:
        """Get the bridge client for a bot."""
        return self._clients.get(bot_id)

    def is_connected(self, bot_id: str) -> bool:
        client = self._clients.get(bot_id)
        return client is not None and client.is_connected

    def get_bot_status(self, bot_id: str) -> dict:
        """Return live connection status for a bot (aligned with MccSessionPool).

        mineflayer 没有 MCP HTTP 心跳，状态直接取自 WS 连接是否存活。
        """
        client = self._clients.get(bot_id)
        if client is not None and client.is_connected:
            return {
                "status": "online",
                "port": getattr(client, "port", None),
                "connected_at": getattr(client, "connected_at", None),
                "last_heartbeat": getattr(client, "last_heartbeat_at", None),
            }
        return {"status": "offline", "port": None}

    async def connect_bot(self, bot_id: str, host: str = "127.0.0.1",
                           port: int = 44444, auth_token: str | None = None) -> bool:
        """Connect to a mineflayer bot process.

        ``auth_token`` 仅为兼容 MCC 引擎的 connect 接口签名，mineflayer WS
        不校验 token，直接忽略。
        """
        # 如果已有连接，先断开
        existing = self._clients.get(bot_id)
        if existing:
            await existing.disconnect()

        client = MineflayerBridgeClient(host=host, port=port)
        # bot_ready 事件 → 确认登录 → instance.status = running（补充 stdout LOGIN_OK 通道）
        client.on_event(self._on_bot_event(bot_id))
        ok = await client.connect()
        if ok:
            self._clients[bot_id] = client
            logger.info("Bot %s connected at %s:%d", bot_id, host, port)
            # 同步 bot 状态到 DB + Socket.IO（前端 bot 卡片实时变绿）
            await self._sync_bot_status(bot_id, "online")
        else:
            logger.warning("Bot %s failed to connect at %s:%d", bot_id, host, port)
        return ok

    async def disconnect_bot(self, bot_id: str) -> None:
        """Disconnect a bot."""
        client = self._clients.pop(bot_id, None)
        if client:
            await client.disconnect()
            logger.info("Bot %s disconnected", bot_id)
            await self._sync_bot_status(bot_id, "offline")

    async def disconnect_all(self) -> None:
        """Disconnect all bots."""
        for bot_id in list(self._clients.keys()):
            await self.disconnect_bot(bot_id)

    async def start(self) -> None:
        """Start health check loop."""
        self._running = True
        self._health_check_task = asyncio.create_task(self._health_check_loop())
        logger.info("MineflayerSessionPool started (health check every %ss)",
                     self._health_check_interval)

    async def stop(self) -> None:
        """Stop health check loop and disconnect all bots."""
        self._running = False
        if self._health_check_task:
            self._health_check_task.cancel()
            try:
                await self._health_check_task
            except asyncio.CancelledError:
                pass
            self._health_check_task = None
        await self.disconnect_all()
        logger.info("MineflayerSessionPool stopped")

    async def _health_check_loop(self) -> None:
        """Periodic health check — WS library handles pings internally."""
        while self._running:
            try:
                await asyncio.sleep(self._health_check_interval)
                for bot_id, client in list(self._clients.items()):
                    if not client.is_connected:
                        logger.warning("Bot %s disconnected during health check", bot_id)
                        # 移除失效 client（监听循环已退出），由 MineflayerProcessManager
                        # 处理重启；同时同步状态
                        self._clients.pop(bot_id, None)
                        try:
                            await client.disconnect()
                        except Exception:
                            pass
                        await self._sync_bot_status(bot_id, "offline")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Health check error: %s", e)

    @staticmethod
    def _sync_bot_status_sync(bot_id: str, status: str) -> None:
        """同步 DB 段：更新 mcc_bots.status（由 asyncio.to_thread 调用）。"""
        from vmtools_next.data.db import get_session_factory
        from vmtools_next.data.models.logistics import MccBotModel

        Session = get_session_factory()
        db = Session()
        try:
            bot = db.query(MccBotModel).filter(
                MccBotModel.bot_id == bot_id).first()
            if bot:
                bot.status = status
                db.commit()
        finally:
            db.close()

    @staticmethod
    async def _sync_bot_status(bot_id: str, status: str) -> None:
        """Sync a bot's status to the mcc_bots row + broadcast Socket.IO event."""
        try:
            from vmtools_next.data.db import sio

            # 2026-12-17：同步 DB 段放进线程池，避免 async 函数在事件循环线程里直接查库。
            await asyncio.to_thread(
                MineflayerSessionPool._sync_bot_status_sync, bot_id, status)
            await sio.emit("bot_status_update", {"bot_id": bot_id, "status": status})
            # 2026-12-11：离线/错误 → 同步 bot_status_snapshot（避免快照 online 长期陈旧）
            if status != "online":
                try:
                    from vmtools_next.core import bot_status_store

                    p = await asyncio.to_thread(
                        bot_status_store.record_status, bot_id, {"connected": False})
                    await bot_status_store.emit_bot_status(p)
                except Exception as _e:
                    logger.debug("record offline snapshot failed for %s: %s", bot_id, _e)
        except Exception as e:
            logger.warning("Failed to sync bot status for %s: %s", bot_id, e)

    @staticmethod
    def _load_combat_config_sync(bot_id: str):
        """同步 DB 段：读 mcc_bots.combat_config（由 asyncio.to_thread 调用）。"""
        from vmtools_next.data.db import get_session_factory
        from vmtools_next.data.models.logistics import MccBotModel

        with get_session_factory()() as db:
            row = db.query(MccBotModel).filter(
                MccBotModel.bot_id == bot_id,
            ).first()
            if not row or not row.combat_config:
                return None
            return row.combat_config

    @staticmethod
    async def _restore_combat_config(bot_id: str) -> None:
        """bot 进入服务器后自动恢复上次开启的攻击模式（2026-08-13）。

        从 mcc_bots.combat_config 读取持久化配置；仅当 enabled=true 时自动
        重新启用（set_auto_attack / set_guard），实现「关闭 bot 再打开保持攻击模式」。
        配置为 enabled=false 或无配置时不做任何事（前端面板仍可手动恢复参数）。
        """
        client = None
        try:
            # 从当前会话池取 client（本方法挂在池内，直接拿）
            import json as _json

            # 2026-12-17：同步 DB 段放进线程池，避免 async 函数在事件循环线程里直接查库。
            combat_config = await asyncio.to_thread(
                MineflayerSessionPool._load_combat_config_sync, bot_id)
            if not combat_config:
                return
            cfg = _json.loads(combat_config)
            if not isinstance(cfg, dict) or not cfg.get("enabled"):
                return
            mode = cfg.get("mode")
            if mode not in ("auto", "guard"):
                return
            # 找到该 bot 的会话 client
            from vmtools_next.main import get_pool_for_engine
            pool = get_pool_for_engine("mineflayer")
            if not pool:
                return
            client = pool.get_client(bot_id)
            if client is None:
                logger.warning("Restore combat config for %s: client not connected", bot_id)
                return
            # 公共参数
            kwargs = dict(
                enabled=True,
                radius=cfg.get("scan_radius") or cfg.get("radius") or 8,
                scan_radius=cfg.get("scan_radius") or cfg.get("radius") or 8,
                attack_radius=cfg.get("attack_radius") or 3.0,
                target_types=cfg.get("target_types") or [],
                interval_ms=cfg.get("interval_ms") or 1000,
                interval_tick=cfg.get("interval_tick"),
                interval_mode=cfg.get("interval_mode") or "auto",
                stop_durability=cfg.get("stop_durability") or 0.1,
                move_to_target=bool(cfg.get("move_to_target")),
            )
            if mode == "guard":
                gp = cfg.get("guard_pos") or {}
                result = await client.set_guard(
                    x=gp.get("x"), y=gp.get("y"), z=gp.get("z"), **kwargs)
            else:
                tk = cfg.get("tricks") or {}
                result = await client.set_auto_attack(
                    enable_sprint_attack=tk.get("sprint", True),
                    enable_jump_crit=tk.get("jump_crit", True),
                    enable_wtap=tk.get("wtap", True),
                    enable_stap=tk.get("stap", True),
                    enable_strafe=tk.get("strafe", True),
                    anti_afk=cfg.get("anti_afk", True),
                    anti_afk_interval_ms=cfg.get("anti_afk_interval_ms") or 60000,
                    **kwargs,
                )
            logger.info("Restored combat config for %s: mode=%s result_success=%s",
                        bot_id, mode, bool(result and result.get("success")))
        except Exception as e:
            logger.warning("Restore combat config failed for %s: %s", bot_id, e)

    @staticmethod
    def _persist_bot_state_sync(
        bot_id: str, health: float | None, food: int | None, location: dict | None,
    ) -> None:
        """同步 DB 段：写 mcc_bots 实时状态（由 asyncio.to_thread 调用）。"""
        import json as _json
        from vmtools_next.data.db import get_session_factory
        from vmtools_next.data.models.logistics import MccBotModel

        Session = get_session_factory()
        db = Session()
        try:
            bot = db.query(MccBotModel).filter(MccBotModel.bot_id == bot_id).first()
            if bot:
                bot.status = "online"
                if health is not None:
                    bot.current_health = health
                if food is not None:
                    bot.current_food = food
                if location is not None:
                    bot.current_location = _json.dumps(location, ensure_ascii=False)
                db.commit()
        except Exception as e:
            logger.warning("Persist MF bot state failed for %s: %s", bot_id, e)
        finally:
            db.close()

    @staticmethod
    async def _persist_bot_state(bot_id: str, status: dict) -> None:
        """把 mineflayer status 推送（坐标/血量/饱食度）写入 DB 并广播 Socket.IO。

        与 MccSessionPool._persist_bot_state 对齐：状态页 bot_status_overview
        从 mcc_bots.current_location 读取坐标计算最近领地，MF 必须写库。
        """
        if not isinstance(status, dict) or not status.get("connected"):
            return

        health: float | None = None
        food: int | None = None
        location: dict | None = None

        health_raw = status.get("health")
        if health_raw is not None:
            try:
                health = float(health_raw)
            except (TypeError, ValueError):
                health = None
        food_raw = status.get("food")
        if food_raw is not None:
            try:
                food = int(food_raw)
            except (TypeError, ValueError):
                food = None
        loc = status.get("position") or status.get("location") or status.get("pos")
        if isinstance(loc, dict):
            try:
                location = {
                    "x": round(float(loc.get("x", 0)), 1),
                    "y": round(float(loc.get("y", 0)), 1),
                    "z": round(float(loc.get("z", 0)), 1),
                }
            except (TypeError, ValueError):
                location = None

        # 2026-12-17：同步 DB 段放进线程池，避免 async 函数在事件循环线程里直接查库。
        await asyncio.to_thread(
            MineflayerSessionPool._persist_bot_state_sync,
            bot_id, health, food, location,
        )

        # 2026-12-11 契约二.5 / 四.1：落 bot_status_snapshot 并 emit 统一 bot_status_update
        # （载荷含 region_label/action/inventory，并追加旧字段保持状态页兼容）。
        try:
            from vmtools_next.core import bot_status_store

            await bot_status_store.record_and_emit(bot_id, status)
        except Exception as e:
            logger.warning("Persist/emit bot_status snapshot failed for %s: %s", bot_id, e)

    def _on_bot_event(self, bot_id: str):
        """Return an event handler that syncs instance status on bot_ready/kicked/end."""
        from vmtools_next.data.models.mcc_remote import MccInstanceModel

        async def handler(event: str, data: dict) -> None:
            if event == "bot_ready":
                logger.info("Bot %s reported bot_ready (logged in)", bot_id)
                await self._sync_bot_status(bot_id, "online")
                # 2026-12-11：连接成功 → 维护状态机失败计数清零
                try:
                    from vmtools_next.core.maintenance_state import get_maintenance_state
                    get_maintenance_state().report_connection_success(bot_id)
                except Exception:
                    pass
                # 同步关联 instance 状态
                try:
                    from vmtools_next.data.db import get_session_factory
                    Session = get_session_factory()
                    db = Session()
                    try:
                        inst = db.query(MccInstanceModel).filter(
                            MccInstanceModel.bot_id == bot_id,
                            MccInstanceModel.deleted_at.is_(None),
                        ).first()
                        if inst and inst.status != "running":
                            inst.status = "running"
                            db.commit()
                    finally:
                        db.close()
                except Exception as e:
                    logger.warning("Failed to sync instance status: %s", e)
            elif event == "bot_spawned":
                # bot 进入服务器（entity 就绪）→ 自动恢复上次开启的攻击模式
                # （2026-08-13：关闭 bot 再打开，保持之前的自动攻击/守护配置）
                await self._restore_combat_config(bot_id)
            elif event == "status":
                # 定期状态推送（默认 5s，含 position/health/food）：
                # 同步坐标/血量/饱食度到 DB + Socket.IO，状态页据此显示坐标与最近领地
                await self._persist_bot_state(bot_id, data)
            elif event in ("bot_kicked", "bot_disconnected", "bot_error"):
                logger.info("Bot %s event %s: %s", bot_id, event, data)
                await self._sync_bot_status(bot_id, "error" if event == "bot_error" else "offline")
                # 2026-12-11：异常断开/被踢 → 上报维护状态机（连续失败达阈值触发探测）。
                # 仅对「被踢 / error」计入失败（用户主动停机的 disconnected 不计数，防误判）。
                if event in ("bot_kicked", "bot_error"):
                    try:
                        from vmtools_next.core.maintenance_state import get_maintenance_state
                        get_maintenance_state().report_connection_failure(bot_id, event)
                    except Exception:
                        pass
            elif event in ("container_opened", "container_closed"):
                # 容器窗口自动打开/关闭（快捷潜影盒等服务器 GUI，2026-08-12）→ 前端切换容器面板
                logger.info("MF %s event %s payload=%s", bot_id, event, data)
                try:
                    from vmtools_next.data.db import sio as _sio
                    await _sio.emit(f"mf_{event}", {"bot_id": bot_id, **data})
                except Exception as e:
                    logger.warning("Emit mf_%s failed for %s: %s", event, bot_id, e)
            elif event == "combat_durability_low":
                # 自动攻击因主手武器耐久过低自动停止 → QQ 群 @bot 主人通知
                ratio = data.get("durability_ratio", 0) or 0
                weapon = data.get("weapon") or "主手武器"
                logger.warning(
                    "Bot %s 主手武器 %s 耐久不足（剩 %.0f%%），自动攻击已停止",
                    bot_id, weapon, ratio * 100,
                )
                try:
                    from vmtools_next.core import qqbot_notify
                    await qqbot_notify.broadcast(
                        f"[{bot_id}] 主手武器 {weapon} 耐久剩 {round(ratio * 100)}%，已停止自动攻击，需要更换武器"
                    )
                except Exception as exc:
                    logger.warning("QQ durability notify failed for %s: %s", bot_id, exc)

            # 事件桥接：MF bot 的全部事件（bot_chat / status / bot_ready 等）注入
            # bot_id 后转发给插件管理器，供仅服务 mineflayer 引擎的插件订阅
            # （如 chat_responder）。插件系统在 main.py 中已绑定本 SessionPool。
            try:
                from vmtools_next.main import get_plugin_manager
                pm = get_plugin_manager()
                if pm is not None:
                    await pm.dispatch_event(event, {"bot_id": bot_id, **data})
            except Exception as exc:
                logger.debug("Plugin dispatch failed for %s event %s: %s", bot_id, event, exc)

        return handler
