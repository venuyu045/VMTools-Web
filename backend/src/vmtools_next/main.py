"""FastAPI application entry point.

Lifespan initializes: logging → database → (future: MCC pool, task engine, plugins).
Routers are mounted incrementally as phases complete.
"""
from __future__ import annotations

import pathlib
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

import socketio

from vmtools_next.config import get_config
from vmtools_next.infra.logging import setup_logging, get_logger
from vmtools_next.data.db import init_db, sio
from vmtools_next.api.routers.health import router as health_router
from vmtools_next.api.routers.auth import router as auth_router
from vmtools_next.api.routers.admin_users import router as admin_users_router
from vmtools_next.api.routers.admin_organizations import router as admin_organizations_router
from vmtools_next.api.routers.warehouse import router as warehouse_router, materials_router
from vmtools_next.api.routers.mcc_bot import router as mcc_bot_router
from vmtools_next.api.routers.mcc_instances import router as mcc_instances_router
from vmtools_next.api.routers.config import router as config_router
from vmtools_next.api.routers.plugin import router as plugin_router
from vmtools_next.api.routers.monitor import router as monitor_router
from vmtools_next.api.routers.migration import router as migration_router
from vmtools_next.api.routers.logistics import router as logistics_router
from vmtools_next.api.routers.projection import router as projection_router
from vmtools_next.api.routers.player_tracking import router as player_tracking_router
from vmtools_next.api.routers.bluemap_api import router as bluemap_router
from vmtools_next.api.routers.build_map_art import router as map_art_router
from vmtools_next.api.routers.lixiangxiang import router as lixiangxiang_router
from vmtools_next.api.routers.tasks import router as tasks_router
from vmtools_next.api.routers.access import router as access_router
# 安卓 APP 只读 BFF 聚合接口（/api/app/*）
from vmtools_next.api.routers.app import router as app_router
# 2026-12-11 调度中心（服务器维护状态机 / Bot 队列 / AFK / 状态快照）
from vmtools_next.api.routers.dispatch import router as dispatch_router
from vmtools_next.api.routers.fashion import router as fashion_router
from vmtools_next.api.routers.ping import router as ping_router
from vmtools_next.api.routers.container_debug import router as container_debug_router
# 合作房间（R3 合作标记区）：独立「标记区」页面 + 单机无上限 / 合作房间绑定与密码
from vmtools_next.api.routers.coop_room import router as coop_room_router
# Mod 设置多设备同步（R10）：/api/mod/settings
from vmtools_next.api.routers.mod_settings import router as mod_settings_router
# 综合物资中心（ACE-C）：/api/material-center
from vmtools_next.api.routers.material_center import router as material_center_router
from vmtools_next.api.routers.app_update import router as app_update_router
# 2026-12-08 打印机（投影自动建造）控制面
from vmtools_next.api.routers.printer import router as printer_router
# 2026-12-16 投影建造 2.0（3D 多层 + blockstate）控制面
from vmtools_next.api.routers.projection_build import router as projection_build_router
# 2026-12-19 AI 冰船竞速（方案包上传 + MPC 闭环执行）控制面
from vmtools_next.api.routers.iceboat import router as iceboat_router
# 芒果方块链接整合页 & 我的 Mod 下载/更新公告
from vmtools_next.api.routers.community import router as community_router
from vmtools_next.adapters.mcc.mcc_session_pool import MccSessionPool
from vmtools_next.adapters.mineflayer.mineflayer_session_pool import MineflayerSessionPool
from vmtools_next.core.task_engine import TaskEngine
from vmtools_next.core.mcc_process_manager import MccProcessManager
from vmtools_next.core.mineflayer_process_manager import MineflayerProcessManager
from vmtools_next.core.rust_afk_process_manager import RustAfkProcessManager
from vmtools_next.plugins.base import PluginContext
from vmtools_next.plugins.manager import PluginManager
from vmtools_next.infra.monitor import MonitorCollector
from vmtools_next.infra.alerts import AlertEngine

logger = get_logger("main")
BASE_DIR = pathlib.Path(__file__).resolve().parent

# Global instances (initialized in lifespan)
_pool: MccSessionPool | MineflayerSessionPool = None
_mcc_pool: MccSessionPool | None = None
_mineflayer_pool: MineflayerSessionPool | None = None
_task_engine: TaskEngine = None
_mcc_task_engine: TaskEngine | None = None
_mineflayer_task_engine: TaskEngine | None = None
_plugin_manager: PluginManager = None
_monitor: MonitorCollector = None
_alert_engine: AlertEngine = None
_mcc_process_manager: MccProcessManager = None
_mineflayer_process_manager: MineflayerProcessManager = None
_rust_afk_process_manager: RustAfkProcessManager = None
_bluemap_monitor: "BlueMapMonitor" = None
_scan_queue_manager: "ScanQueueManager" = None


async def _alert_notify_callback(name: str, severity: str, message: str,
                                 value: float, metric_name: str) -> None:
    """告警触发回调：推前端时间线，并按配置决定是否发到 QQ 群。

    由 AlertEngine 在规则命中时调用（main.py lifespan 注册）。
    磁盘占用这类长期高位指标只记网页告警，不再往群里刷；
    前端告警时间线与 Socket.IO 推送始终保留，不丢信息。

    静音的粒度是**指标 + 严重级别**：``muted_alert_metrics`` 里列出的指标
    只拦 warning（预警），critical（严重）一律突破静音发群 —— 磁盘写满、
    内存耗尽这类真会损坏数据的事故，不能被「降噪」连带静默掉。
    """
    # Socket.IO 推送与 QQ 群广播要分开 try，否则前端 emit 一失败就顺带
    # 把群通知也跳过了（原实现共用一个 try，问题被掩盖）。
    try:
        import time as _time
        from vmtools_next.data.db import sio
        payload = {
            "timestamp": _time.time(),
            "name": name,
            "severity": severity,
            "message": message,
            "value": value,
        }
        await sio.emit("alert", payload)
    except Exception as exc:
        logger.warning("告警 Socket.IO 推送失败: {}", exc)

    try:
        from vmtools_next.core.qqbot_notify import broadcast
        from vmtools_next.infra.alerts import zh_severity
        # 按指标静音群推送：网页告警照常记录，只是不往 QQ 群发。
        # critical 不受静音限制，见函数文档说明。
        if metric_name in get_config().qqbot.muted_alert_metrics and severity != "critical":
            logger.info("告警 {}（{} 级）按配置不推送 QQ 群", name, severity)
            return
        await broadcast(
            f"[监控告警·{zh_severity(severity)}] {message}",
            # critical 走高优先级独立配额：普通配额被玩家上下线等低价值事件
            # 吃光时，磁盘写满级别的告警不能被一起丢弃。
            priority="high" if severity == "critical" else "normal",
        )
    except Exception as exc:
        # 原来这里直接 pass，QQ 发送失败时没有任何线索，改为留日志
        logger.warning("告警通知发送失败: {}", exc)


def get_pool() -> MccSessionPool | MineflayerSessionPool:
    return _pool


def get_pool_for_engine(engine: str) -> MccSessionPool | MineflayerSessionPool | None:
    """Return the session pool matching the given bot engine ('mcc' | 'mineflayer' | 'rust_afk')."""
    if engine in ("mineflayer", "rust_afk"):
        return _mineflayer_pool if _mineflayer_pool is not None else _pool
    if engine == "mcc":
        return _mcc_pool if _mcc_pool is not None else _pool
    return _pool


def get_task_engine_for_bot(bot_id: str, db) -> TaskEngine | None:
    """Return the TaskEngine matching a bot's engine, or None before startup."""
    from vmtools_next.core.bot_engine import resolve_bot_engine

    if _mcc_task_engine is None and _mineflayer_task_engine is None:
        return None
    engine = resolve_bot_engine(bot_id, db)
    if engine == "mineflayer":
        return _mineflayer_task_engine
    return _mcc_task_engine if _mcc_task_engine is not None else _task_engine


def get_task_engine() -> TaskEngine:
    return _task_engine


def get_all_task_engines() -> list:
    """All active task engines, primary first, deduplicated.

    Used by task control handlers (stop/pause/resume) that only know a
    task_id — the owning engine is the first one that reports success.
    """
    engines = []
    for e in (_task_engine, _mcc_task_engine, _mineflayer_task_engine):
        if e is not None and e not in engines:
            engines.append(e)
    return engines


def get_monitor() -> MonitorCollector:
    return _monitor


def get_alert_engine() -> AlertEngine:
    return _alert_engine


def get_plugin_manager() -> PluginManager:
    return _plugin_manager


def get_mcc_process_manager() -> MccProcessManager:
    return _mcc_process_manager


def get_mineflayer_process_manager() -> MineflayerProcessManager:
    return _mineflayer_process_manager


def get_rust_afk_process_manager() -> RustAfkProcessManager:
    return _rust_afk_process_manager


def get_bluemap_monitor() -> "BlueMapMonitor":
    return _bluemap_monitor


def get_scan_queue_manager() -> "ScanQueueManager":
    """返回全局扫描队列管理器（lifespan 初始化）。"""
    return _scan_queue_manager


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application startup & shutdown lifecycle."""
    global _pool, _task_engine, _plugin_manager, _monitor, _alert_engine, _mcc_process_manager, _mineflayer_process_manager, _rust_afk_process_manager, _bluemap_monitor, _mcc_pool, _mineflayer_pool, _mcc_task_engine, _mineflayer_task_engine
    config = get_config()

    # 1. Logging
    setup_logging(log_dir="logs", debug=config.generic.debug_logging)
    logger.info("VMTools Next starting up (v{})", "0.1.0")

    # 2. Database
    init_db()
    # 日志里不能直接打印 database_url：PostgreSQL 部署时形如
    # postgresql://user:password@host/db，口令会明文落进保留 30 天的日志文件。
    # API 层（api/routers/config.py）早已把该字段脱敏，日志层这里补齐。
    from urllib.parse import urlsplit as _urlsplit
    _db_url = config.server.database_url or ""
    try:
        _u = _urlsplit(_db_url)
        _db_desc = f"{_u.scheme}://{_u.hostname or ''}{_u.path}" if _u.scheme else "sqlite"
    except Exception:
        _db_desc = "unknown"
    logger.info("Database initialized: {}", _db_desc)

    # 3. Session Pools — BOTH engines coexist: each instance routes by its own bot_engine.
    #    The "primary" engine is decided by config (used as the fallback pool for bot
    #    operations that don't carry an engine — e.g. the /api/bots MCP bridge).
    use_mineflayer = config.mineflayer.enabled
    _pool = MineflayerSessionPool() if use_mineflayer else MccSessionPool()
    logger.info("Using {} bot engine as primary pool",
                "Mineflayer" if use_mineflayer else "MCC")
    # Always create both pools so either engine's instances can connect at runtime.
    _mcc_pool = MccSessionPool()
    _mineflayer_pool = MineflayerSessionPool()
    await _pool.start()
    await _mcc_pool.start()
    await _mineflayer_pool.start()
    logger.info("Session Pools started (mcc + mineflayer)")

    # 3.5 Process Managers — start BOTH so instances with either bot_engine can run.
    #    (MccProcessManager.start() spawns the MCC runtime watcher; MineflayerProcessManager
    #     is lazy and only spawns node processes on demand.)
    _mcc_process_manager = MccProcessManager()
    await _mcc_process_manager.start()
    logger.info("MCC Process Manager started")
    # 说明：MCC 实例恢复（desired_state=running）后的 MCP 自动连接由
    # MccProcessManager.start_instance 内部统一调度（_auto_connect_mcp），
    # 覆盖 REST start / restart / 崩溃自启 / 启动恢复全部路径，此处不再重复调度。
    _mineflayer_process_manager = MineflayerProcessManager()
    await _mineflayer_process_manager.start()  # 恢复 desired_state=running 的 MF 实例
    logger.info("Mineflayer Process Manager started")
    _rust_afk_process_manager = RustAfkProcessManager()
    await _rust_afk_process_manager.start()  # 恢复 desired_state=running 的 Rust AFK 实例
    logger.info("Rust AFK Process Manager started")

    # 4. Task Engine — one per engine; each TaskEngine's pool is fixed at
    #    construction, so it can only ever see clients of one engine.
    _task_engine = TaskEngine(_pool)
    _mcc_task_engine = TaskEngine(_mcc_pool)
    _mineflayer_task_engine = TaskEngine(_mineflayer_pool)
    logger.info("Task Engines initialized (primary + mcc + mineflayer)")

    # 5. Plugin Manager — 插件体系仅服务 mineflayer 引擎（MCC 为固定 C# 客户端，
    #    不需要额外插件）。上下文绑定 mineflayer 的 TaskEngine 与 SessionPool，
    #    插件可经 pool.get_client(bot_id) 拿到 MineflayerBridgeClient 调用 WS 桥接方法。
    context = PluginContext(_mineflayer_task_engine, _mineflayer_pool)
    _plugin_manager = PluginManager(context)
    await _plugin_manager.load_builtin()
    await _plugin_manager.start_all()
    logger.info("Plugin Manager started (engine=mineflayer)")

    # 5.5 Config Hot-Reload Watcher
    from vmtools_next.infra.config_watcher import ConfigWatcher
    from vmtools_next.config import reload_config as _reload_config
    from vmtools_next.config import get_config_dir

    async def _on_config_change():
        _reload_config()
        logger.info("Config reloaded via hot-reload")
        if _plugin_manager:
            await _plugin_manager.reload_all()

    config_dir = get_config_dir()  # 与 _find_config_dir 保持一致（模块路径，而非 cwd）
    if config_dir.is_dir():
        _config_watcher = ConfigWatcher(
            config_dir=str(config_dir),
            on_change=_on_config_change,
        )
        await _config_watcher.start()
    else:
        logger.debug("Config directory not found, hot-reload disabled")

    # 6. Monitor & Alerts
    # 配置项 monitor.collect_interval_seconds / alert_check_interval_seconds / enabled
    # 之前完全没被读取（恒用默认 10s / 30s，monitor.enabled=false 也照样采集），
    # 运维改配置文件看不到任何效果。这里改为真正生效。
    if config.monitor.enabled:
        _monitor = MonitorCollector(interval_seconds=config.monitor.collect_interval_seconds)
        await _monitor.start()
        _alert_engine = AlertEngine(check_interval=config.monitor.alert_check_interval_seconds)
        _alert_engine.add_default_rules()
        _alert_engine.set_metrics_provider(_monitor.get_latest)
        # 告警触发 → QQ 群广播 + Socket.IO 推送（前端告警时间线/通知）
        _alert_engine.set_callback(_alert_notify_callback)
        await _alert_engine.start()
        logger.info("Monitor & Alert Engine started")
    else:
        logger.info("Monitor disabled by config (monitor.enabled=false), metrics collection skipped")

    # 7. Socket.IO event handlers (import triggers @sio.event registration)
    import vmtools_next.api.socketio_handlers  # noqa: F401
    logger.info("Socket.IO event handlers registered")

    # 7.5 扫描队列管理器（依赖 sio / pools）
    from vmtools_next.core.scan_queue_manager import ScanQueueManager
    global _scan_queue_manager
    _scan_queue_manager = ScanQueueManager(
        max_concurrent_scans=getattr(config, "scan_max_concurrent_scans", 2),
    )
    await _scan_queue_manager.start()
    logger.info("Scan Queue Manager started")

    # 7.6 任务调度器（地图画自动排队执行，2026-08-12 实施计划阶段 2）
    from vmtools_next.core.task_scheduler import TaskScheduler, set_task_scheduler, get_task_scheduler
    _dq_cfg = bool(getattr(config.mineflayer, "dispatch_queue_enabled", False))
    set_task_scheduler(TaskScheduler(
        max_concurrent_build=getattr(config.mineflayer, "task_max_concurrent_build", 1),
        poll_interval=getattr(config.mineflayer, "task_poll_interval", 2.0),
        dispatch_queue_enabled=True if _dq_cfg else None,
    ))
    await get_task_scheduler().start()
    logger.info("Task Scheduler started")

    # 7.7 定时任务调度器（任务管理页定时调度 + 7 天记录清理，2026-08-13）
    from vmtools_next.core.scheduled_task_scheduler import (
        ScheduledTaskScheduler, set_scheduled_task_scheduler, get_scheduled_task_scheduler,
    )
    set_scheduled_task_scheduler(ScheduledTaskScheduler(poll_interval=60.0))
    await get_scheduled_task_scheduler().start()
    logger.info("Scheduled Task Scheduler started")

    # 7.75 过期仓库自动重扫调度器（Plan B：配合客户端开箱增量上报做兜底校准）
    from vmtools_next.core.warehouse_auto_rescan import (
        WarehouseAutoRescanScheduler,
        set_warehouse_auto_rescan_scheduler,
    )
    _wh_auto_rescan = WarehouseAutoRescanScheduler()
    set_warehouse_auto_rescan_scheduler(_wh_auto_rescan)
    await _wh_auto_rescan.start()

    # 7.8 调度中心：服务器维护状态机自动探活 + build_progress_delta 增量广播
    from vmtools_next.core.maintenance_state import get_maintenance_state
    from vmtools_next.core.dispatch_service import get_dispatch_service

    await get_maintenance_state().start()
    await get_dispatch_service().start()
    logger.info("Dispatch center services started (maintenance / progress-delta)")

    # 8. QQ Bot notification service
    from vmtools_next.core.qqbot_notify import start as qqbot_start
    await qqbot_start()

    # 8.5 BlueMap player monitor (replaces sentinel-bot terminal parsing)
    from vmtools_next.core.bluemap_monitor import BlueMapMonitor
    _bluemap_monitor = BlueMapMonitor()
    await _bluemap_monitor.start()

    # 8.6 多 Bot 自动追随编队协调器（槽位自动重排 + 实时坐标/足迹共享 + 快照缓存）
    from vmtools_next.core.follow_coordinator import start_follow_coordinator
    await start_follow_coordinator()

    # 9. Periodic broadcast task + MCP 连接对账（兜底补连）
    import asyncio
    broadcast_task = asyncio.create_task(_periodic_broadcast())
    mcp_reconcile_task = asyncio.create_task(_mcp_reconcile_loop())

    logger.info("Startup complete — listening on {}:{}", config.server.host, config.server.port)
    yield

    # Shutdown
    logger.info("VMTools Next shutting down...")
    from vmtools_next.core.qqbot_notify import stop as qqbot_stop
    await qqbot_stop()
    broadcast_task.cancel()
    mcp_reconcile_task.cancel()
    if _bluemap_monitor:
        await _bluemap_monitor.stop()
    if _monitor:
        await _monitor.stop()
    if _alert_engine:
        await _alert_engine.stop()
    if _plugin_manager:
        await _plugin_manager.stop_all()
    if _mcc_process_manager:
        await _mcc_process_manager.stop()
    if _mineflayer_process_manager:
        await _mineflayer_process_manager.stop_all()
    if _rust_afk_process_manager:
        await _rust_afk_process_manager.stop_all()
    if _scan_queue_manager:
        await _scan_queue_manager.stop()
    from vmtools_next.core.warehouse_auto_rescan import get_warehouse_auto_rescan_scheduler
    _wh_rescan = get_warehouse_auto_rescan_scheduler()
    if _wh_rescan:
        await _wh_rescan.stop()
    from vmtools_next.core.follow_player_feeder import stop_all_follow_feeders
    stop_all_follow_feeders()
    from vmtools_next.core.follow_coordinator import stop_follow_coordinator
    await stop_follow_coordinator()
    from vmtools_next.core.scheduled_task_scheduler import get_scheduled_task_scheduler
    _sts = get_scheduled_task_scheduler()
    if _sts:
        await _sts.stop()
    from vmtools_next.core.task_scheduler import get_task_scheduler
    _ts = get_task_scheduler()
    if _ts:
        await _ts.stop()
    # 调度中心服务停止
    try:
        from vmtools_next.core.dispatch_service import get_dispatch_service
        from vmtools_next.core.maintenance_state import get_maintenance_state

        await get_dispatch_service().stop()
        await get_maintenance_state().stop()
    except Exception:
        pass
    if _pool:
        await _pool.stop()
    if _mcc_pool:
        await _mcc_pool.stop()
    if _mineflayer_pool:
        await _mineflayer_pool.stop()


async def _mcp_reconcile_loop(interval: float = 30.0):
    """周期性对账：status=running 且有 bot_id 的实例，若对应引擎池无连接则补连。

    兜底场景：bot 在实例启动后才绑定、自动连接全部失败、后端重启竞态等，
    确保「实例上线但 MCP/WS 未自动连接」时状态仍能及时更新。
    单实例 60s 内不重复尝试，避免连接风暴。
    """
    import asyncio
    import time as _time

    _last_attempt: dict[str, float] = {}
    while True:
        await asyncio.sleep(interval)
        try:
            from vmtools_next.data.db import get_session_factory
            from vmtools_next.data.models.mcc_remote import MccInstanceModel

            def _load_instances() -> list[tuple]:
                """同步 DB 读取 —— 必须在 worker 线程里跑。

                ⚠️ 2026-11-01 事故（§六.106）：本循环原先直接在事件循环里
                `db.query(...).all()`。连接池只有 5+10 个连接，一旦被占满，
                `checkout()` 会**同步阻塞 30 秒**，把整个 asyncio 事件循环
                冻死 → 所有 HTTP 请求（含静态页）超时 → nginx 返回 504。
                """
                Session = get_session_factory()
                db = Session()
                try:
                    instances = db.query(MccInstanceModel).filter(
                        MccInstanceModel.deleted_at.is_(None),
                        MccInstanceModel.status == "running",
                        MccInstanceModel.bot_id.isnot(None),
                    ).all()
                    from vmtools_next.core.mcc_security import reveal_secret
                    return [
                        (i.instance_id, i.bot_id, i.bot_engine or "mcc",
                         i.mcp_host or "127.0.0.1", i.mcp_port or 33333,
                         reveal_secret(i.mcp_auth_token_secret) or None)
                        for i in instances
                    ]
                finally:
                    db.close()

            rows = await asyncio.to_thread(_load_instances)

            now = _time.monotonic()
            for instance_id, bot_id, engine, host, port, token in rows:
                if now - _last_attempt.get(instance_id, 0.0) < 60.0:
                    continue
                _last_attempt[instance_id] = now
                try:
                    from vmtools_next.main import get_pool_for_engine
                    pool = get_pool_for_engine(engine)
                    if not pool:
                        continue
                    st = pool.get_bot_status(bot_id)
                    if st.get("status") == "online":
                        continue
                    logger.info("MCP reconcile: connecting running instance {} bot={} engine={}",
                                instance_id[:8], bot_id, engine)
                    if engine in ("mineflayer", "rust_afk"):
                        if engine == "mineflayer":
                            from vmtools_next.main import get_mineflayer_process_manager
                            mgr = get_mineflayer_process_manager()
                        else:
                            from vmtools_next.main import get_rust_afk_process_manager
                            mgr = get_rust_afk_process_manager()
                        ws_port = mgr.get_ws_port(instance_id) if mgr else None
                        if ws_port:
                            await pool.connect_bot(bot_id, port=ws_port)
                    else:
                        await pool.connect_bot(bot_id, host=host, port=port, auth_token=token)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("MCP reconcile attempt failed for {}: {}", instance_id, exc)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("MCP reconcile loop error: {}", exc)


async def _periodic_broadcast():
    """Broadcast bot/task status to all connected clients every 5 seconds."""
    import asyncio
    import time
    while True:
        await asyncio.sleep(5)
        try:
            from vmtools_next.data.db import sio, get_session_factory
            from vmtools_next.data.models.logistics import MccBotModel, LogisticsTaskRunModel

            def _load_broadcast() -> tuple[list, list]:
                """同步 DB 读取 —— 必须在 worker 线程里跑（§六.106）。

                本循环每 5 秒一次，是连接池耗尽后**最先**把事件循环冻死的地方：
                `checkout()` 等不到连接会同步阻塞 30s，期间全站无响应。
                """
                Session = get_session_factory()
                db = Session()
                try:
                    import json as _json
                    bots = []
                    for b in db.query(MccBotModel).all():
                        try:
                            _loc = _json.loads(b.current_location) if b.current_location else None
                        except Exception:
                            _loc = None
                        bots.append({
                            "bot_id": b.bot_id,
                            "name": b.name,
                            "status": b.status,
                            "mc_username": b.mc_username,
                            "current_health": b.current_health,
                            "current_food": b.current_food,
                            "current_location": _loc,
                        })

                    active_runs = []
                    for r in db.query(LogisticsTaskRunModel).filter(
                        LogisticsTaskRunModel.status.in_(["running", "paused"])
                    ).all():
                        active_runs.append({
                            "run_id": r.run_id,
                            "template_id": r.template_id,
                            "bot_id": r.bot_id,
                            "status": r.status,
                            "progress": r.progress,
                        })
                    return bots, active_runs
                finally:
                    db.close()

            bots, active_runs = await asyncio.to_thread(_load_broadcast)
            await sio.emit("sync_update", {
                "bots": bots,
                "active_task_runs": active_runs,
                "timestamp": time.time(),
            })
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning("Periodic broadcast error: {}", e)


def _collect_route_paths(routes) -> set[str]:
    """收集已注册路由的精确 path（SPA fallback 判定用）。

    FastAPI 0.162 起 ``include_router`` 产生惰性 ``_IncludedRouter`` 对象，
    顶层 ``route.path`` 是 ``None``；真实 path 在 ``original_router.routes`` 里，
    所以这里递归收集。全部用 ``getattr`` 兜底，未来 FastAPI 内部结构变化时
    最坏情况是退化成「收集不到 → 不 307，只 404」，不影响安全性。
    """
    paths: set[str] = set()
    for route in routes or []:
        original = getattr(route, "original_router", None)
        nested = getattr(original, "routes", None) if original is not None else None
        if nested is not None:
            paths |= _collect_route_paths(nested)
            continue
        path = getattr(route, "path", None)
        if path:
            paths.add(path)
    return paths


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    config = get_config()

    # ⚠️ 2026-10-20 审查修复（轻微·接口 schema 未认证泄露）：
    #   FastAPI 默认开放 /docs、/redoc、/openapi.json，且**无需认证**。
    #   这三者会完整列出全部接口路径、参数与响应 schema（含管理类接口），
    #   等于给攻击者一份现成的攻击面地图。生产环境关闭，仅 debug 时开启。
    _docs_enabled = bool(config.server.debug)
    app = FastAPI(
        title="VMTools Next",
        description="MCC-based server-side automation for Minecraft building & logistics",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs" if _docs_enabled else None,
        redoc_url="/redoc" if _docs_enabled else None,
        openapi_url="/openapi.json" if _docs_enabled else None,
    )

    # CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.server.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Routers
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(admin_users_router)
    app.include_router(admin_organizations_router)
    app.include_router(warehouse_router)
    app.include_router(materials_router)
    app.include_router(mcc_bot_router)
    app.include_router(mcc_instances_router)
    app.include_router(config_router)
    app.include_router(plugin_router)
    app.include_router(monitor_router)
    app.include_router(migration_router)
    app.include_router(logistics_router)
    app.include_router(projection_router)
    app.include_router(player_tracking_router)
    app.include_router(bluemap_router)
    app.include_router(map_art_router)
    app.include_router(lixiangxiang_router)
    app.include_router(tasks_router)
    app.include_router(access_router)
    app.include_router(app_router)
    # 调度中心（服务器维护状态机 / Bot 状态 / 队列 / AFK）
    app.include_router(dispatch_router)
    # 打印机控制面（依赖 printer 插件已加载）
    app.include_router(printer_router)
    # 投影建造 2.0（3D 多层 + blockstate）：独立新页面/新表/新路由
    app.include_router(projection_build_router)
    # AI 冰船竞速控制面（方案包管理 + Bot 闭环跑圈）
    app.include_router(iceboat_router)
    # 芒果方块链接导航 & 我的 Mod 下载/更新公告
    app.include_router(community_router)
    # VMT_FASHION__ENABLED（docs/fashion-api.md §11）：默认开启；关闭后不挂载时装路由
    if config.fashion.enabled:
        app.include_router(fashion_router)
    # VMT_PING__ENABLED（docs/后端实现.md）：默认开启；关闭后不挂载标点中继路由。
    # 用 getattr 兜底：老配置对象 / 离线 stub 环境下 config.ping 可能是 None。
    if getattr(getattr(config, "ping", None), "enabled", True):
        app.include_router(ping_router)
        app.include_router(container_debug_router)
    # 合作房间（R3）：独立「标记区」页面后端（token 鉴权，不依赖 ping 开关）
    if getattr(getattr(config, "coop_room", None), "enabled", True):
        app.include_router(coop_room_router)
    # Mod 设置多设备同步（R10）
    app.include_router(mod_settings_router)
    # 综合物资中心（ACE-C）
    app.include_router(material_center_router)
    app.include_router(app_update_router)

    # Static files (Web UI — will be populated in phase 6)
    static_dir = BASE_DIR.parent.parent / "static"
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    # SPA fallback (serves index.html for non-API routes)
    # ⚠️ 2026-08-14 修复：index.html 必须 no-cache——前端构建产物（assets/*.js）带内容 hash，
    # 若浏览器缓存旧 index.html 会引用已删除的旧 chunk（懒加载 404 → 页面点击无反应/白屏）。
    # assets 本身带 hash 可安全长缓存（浏览器按新 hash 重新拉取），index.html 每次都必须重新验证。
    #
    # ⚠️ 审计 v1.2 P3-4：`/api`（无尾斜杠）曾经也落到 SPA 返回 200 HTML；且 catch-all 会
    # 先于 Starlette 的 redirect_slashes 命中，`/api/xxx/` 拿不到 307。这里：
    #   · api / static 命名空间（含无斜杠的 /api 本身）一律不回落 index.html；
    #   · 尾斜杠请求若「去掉斜杠后确实存在精确路由」，手动补 307（等价 redirect_slashes）。
    # 路由表在挂载 catch-all 之前快照一次（FastAPI 0.162 的 include_router 是惰性对象，
    # 需要递归进 original_router 才能拿到真实 path）。
    _known_route_paths = _collect_route_paths(app.router.routes)

    # ⚠️ 2026-11-17 备案核查加固：必须同时接受 HEAD。
    # 原写法只有 @app.get，Starlette 不对 HEAD 复用 GET 处理器 → 所有页面 HEAD 返回
    # 405 {"detail":"Method Not Allowed"}（GET 正常 200）。接入商/工信部核查与探活监控
    # 常用 HEAD 探首页，拿到 405 会被误判为「网站不可访问」。
    # 用 api_route 注册 GET+HEAD：Starlette 会复用 GET 处理器处理 HEAD 并丢弃响应体，
    # FileResponse 也原生支持 HEAD（只发头不发 body）。
    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"])
    def spa_index(full_path: str, request: Request):
        if full_path == "api" or full_path.startswith(("api/", "static/")):
            stripped = "/" + full_path.rstrip("/")
            if full_path.endswith("/") and request.method in ("GET", "HEAD"):
                if stripped in _known_route_paths:
                    return RedirectResponse(url=stripped, status_code=307)
            raise HTTPException(status_code=404, detail="Not found")
        index = BASE_DIR.parent.parent / "static" / "index.html"
        if index.is_file():
            return FileResponse(
                str(index),
                headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
            )
        return {"message": "VMTools Next API", "docs": "/docs"}

    return app


# Build the ASGI app: Socket.IO wrapping FastAPI
app = create_app()
sio_app = socketio.ASGIApp(sio, other_asgi_app=app)


def run():
    """Entry point for `vmtools-next` console script and `python -m vmtools_next.main`."""
    import uvicorn

    config = get_config()
    debug = config.server.debug
    # ⚠️ 审计 v1.2 P1-4（只告警，不改行为）：forwarded_allow_ips="*" 表示信任任何
    # 来源的 X-Forwarded-For。若后端端口还能被公网直连（默认 docker-compose 就把
    # 8080 映射到宿主机），攻击者可以伪造任意来源 IP → 登录/认证限流与 challenge
    # 的来源 IP 绑定全部失效。生产请只让反代网段访问后端端口，或把 8080 绑到
    # 127.0.0.1（compose: "127.0.0.1:8080:8080"）并启用 nginx 反代。
    if config.server.host not in ("127.0.0.1", "localhost", "::1"):
        logger.warning(
            "安全提示：uvicorn forwarded_allow_ips='*'，而服务监听在 {}:{}。"
            "任何能直连该端口的客户端都能伪造 X-Forwarded-For，"
            "绕过登录/认证限流与 challenge 来源 IP 绑定；"
            "请限制后端端口只对反代网段开放（或改绑 127.0.0.1）。",
            config.server.host,
            config.server.port,
        )
    uvicorn.run(
        "vmtools_next.main:sio_app" if debug else sio_app,
        host=config.server.host,
        port=config.server.port,
        reload=debug,
        log_level="debug" if debug else "info",
        # 部署在 nginx/OpenResty 后面时，使用 X-Forwarded-For 还原客户端 IP。
        # fashion challenge 的来源 IP 绑定、登录限流都依赖 request.client.host。
        # 注意：后端端口必须只对反代网段开放，不能直接暴露公网（否则可伪造 IP 头）。
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    run()
