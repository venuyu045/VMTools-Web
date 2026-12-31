"""Mineflayer Process Manager — launches and manages Node.js mineflayer bot processes.

Replaces MccProcessManager for mineflayer backend. Manages:
  - Subprocess creation (node bot_main.js ...)
  - Process lifecycle (start/stop/restart)
  - Port allocation (reuses MccPortAllocator)
  - Auto-reconnect on crash
  - Stdout logging
  - Status sync: instance.status + bot login flag + Socket.IO broadcast
"""

from __future__ import annotations

import asyncio
import logging
import os
import pathlib
import shutil
import signal
import time
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy.orm import Session

from vmtools_next.config import get_config
from vmtools_next.core.mcc_port_allocator import MccPortAllocator
from vmtools_next.core.terminal_log_buffer import TerminalLogBuffer
from vmtools_next.data.models.mcc_remote import MccAccountProfileModel, MccInstanceModel, MccProcessEventModel

logger = logging.getLogger("vmtools.mineflayer_pm")

# 允许通过 start_instance(extra_env=...) 注入到 mineflayer 子进程的环境变量白名单。
# ⚠️ 2026-10-20 审查修复（中等·环境变量可覆盖密钥/Node 预加载）：
#   空集 = 当前不允许任何外部注入。绝不加入 MC_PASSWORD / VMT_VIEWER_SECRET /
#   NODE_OPTIONS / PATH / LD_PRELOAD 这类可改变凭据或加载行为的变量。
_EXTRA_ENV_ALLOWLIST: frozenset[str] = frozenset()

# 登录成功标志：bot_main.js 在 mineflayer login 事件里打印（作为 bot 真正进入服务器的确定性信号）
LOGIN_OK_MARKER = "LOGIN_OK"

# 2026-12-07：防"重启风暴"阈值。
# 进程存活不足 _EARLY_FAIL_UPTIME 秒即退出，视为「启动即失败」——多半根本没真正 login，
# 服务器对频繁登录限流 / 上一会话未释放时，会在握手阶段直接关 socket（表现为秒级
# disconnected: socketClosed 且无 kicked 原因）。连续 _MAX_EARLY_FAILS 次启动即失败，
# 判定服务器侧限流/故障，停止自动重启并告警，避免被反复踢入死循环（重启风暴）。
_EARLY_FAIL_UPTIME = 60.0
_MAX_EARLY_FAILS = 5


@dataclass
class ProcessHandle:
    """Handle for a running mineflayer bot process."""
    instance_id: str
    process: asyncio.subprocess.Process
    ws_port: int
    started_at: float
    viewer_port: int = 0
    logged_in: bool = False
    output_task: Optional[asyncio.Task] = None
    exit_task: Optional[asyncio.Task] = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class MineflayerProcessManager:
    """Manages Node.js mineflayer bot subprocesses."""

    def __init__(self):
        config = get_config().mcc  # 复用 MCC 配置的 instance_root 等，WS 端口用新范围
        self._instance_root = pathlib.Path(config.instance_root)
        self._processes: dict[str, ProcessHandle] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        # 连续崩溃退避（2026-08-16 用户实测）：服务器"登录过于频繁"限流可能持续数分钟，
        # 固定 30s 重启会被持续踢出（踢→重启→登录频繁→再踢死循环）。连续崩溃时退避
        # 递增：30s→60s→120s→300s 封顶；稳定运行一段时间后重置。
        self._crash_ts: dict[str, float] = {}
        self._crash_backoff: dict[str, float] = {}
        # 连续"启动即失败"计数（2026-12-07 防重启风暴；存活 < _EARLY_FAIL_UPTIME 即退出算一次，
        # 连续 _MAX_EARLY_FAILS 次则停止自动重启，见 _watch_exit_loop）
        self._early_fail_count: dict[str, int] = {}
        # 端口分配全局锁（WS/viewer 分配串行化，避免并发恢复时 socket 探测竞态互换/撞车）
        self._alloc_lock = asyncio.Lock()
        self._port_allocator = MccPortAllocator(
            start_port=getattr(config, 'mineflayer_ws_start_port', 44444),
            end_port=getattr(config, 'mineflayer_ws_end_port', 44500),
        )
        # 3D 查看器端口分配器（prismarine-viewer，每实例一个 HTTP 端口）
        self._viewer_port_allocator = MccPortAllocator(
            start_port=getattr(config, 'mineflayer_viewer_start_port', 3007),
            end_port=getattr(config, 'mineflayer_viewer_end_port', 3060),
        )
        self._preferred_viewer_port = getattr(config, 'mineflayer_viewer_preferred_port', 3007)
        self._viewer_host = getattr(config, 'mineflayer_viewer_host', '0.0.0.0')
        self._viewer_prefix = getattr(config, 'mineflayer_viewer_prefix', '')
        self._viewer_distance = getattr(config, 'mineflayer_viewer_distance', 4)
        # 3D viewer 总开关（2026-12-13）：默认关闭，避免每个 bot 进程多加载 three.js/prismarine-viewer
        # （约 +16MB/bot）。关闭时不分配 viewer 端口、不传 --viewer-port，前端按钮自动隐藏。
        self._viewer_enabled = bool(getattr(config, 'mineflayer_viewer_enabled', False))
        self._node_path = self._find_node()
        self._script_path = self._find_script()
        # 终端日志缓冲：与 MccProcessManager 共用 TerminalLogBuffer，
        # tail_logs / mcc_terminal_output 事件格式完全兼容前端 MccWebTerminal。
        self._buffer = TerminalLogBuffer()

    @staticmethod
    def _find_node() -> str:
        """Find the Node.js executable (cross-platform)."""
        node = shutil.which("node")
        if node:
            return node
        for candidate in ["/usr/bin/node", "/usr/local/bin/node"]:
            if os.access(candidate, os.X_OK):
                return candidate
        # 兜底：靠 PATH
        return "node"

    def _find_script(self) -> str:
        """Find bot_main.js relative to the project."""
        # 文件路径：.../vmtools_next/core/mineflayer_process_manager.py
        # 从 core/ → vmtools_next/ → src/ → backend/ → project-root/ 计 4 层
        here = pathlib.Path(__file__).resolve().parent  # vmtools_next/core/
        project_root = here.parent.parent.parent.parent  # 项目根目录
        candidate = project_root / "mineflayer-bots" / "bot_main.js"
        if candidate.exists():
            return str(candidate.resolve())
        # fallback: 可能 CWD 是 backend/，往上一层
        cwd = pathlib.Path(os.getcwd())
        candidate2 = cwd.parent / "mineflayer-bots" / "bot_main.js"
        if candidate2.exists():
            return str(candidate2.resolve())
        return str(candidate)  # 实在找不到就给路径，让启动时报错

    def is_running(self, instance_id: str) -> bool:
        """Check if a mineflayer process is running."""
        handle = self._processes.get(instance_id)
        if handle is None:
            return False
        return handle.process.returncode is None

    async def start(self) -> None:
        """服务启动时恢复 desired_state=running 的 mineflayer 实例（与 MCC 对齐）。"""
        await self._recover_desired_running_instances()

    async def _recover_desired_running_instances(self) -> None:
        """Backend 重启后，自动拉起上次仍在期望运行的 MF 实例。"""
        from vmtools_next.data.db import get_session_factory
        Session = get_session_factory()
        db = Session()
        try:
            rows = db.query(MccInstanceModel).filter(
                MccInstanceModel.deleted_at.is_(None),
                MccInstanceModel.desired_state == "running",
                MccInstanceModel.bot_engine == "mineflayer",
            ).all()
        except Exception as exc:
            logger.warning("Mineflayer recover query failed: %s", exc)
            rows = []
        finally:
            db.close()
        for inst in rows:
            try:
                logger.info("Restoring mineflayer instance %s (desired_state=running)",
                            inst.instance_id[:8])
                # start_instance 内部会自动连接 Session Pool（_auto_connect_ws），
                # 无需在此重复连接
                await self.start_instance(inst.instance_id)
                # 错开启动：多个实例同时登录同一服务器会触发「登录过于频繁」
                # 限流，逐个间隔 8s 恢复。
                await asyncio.sleep(8)
            except Exception as exc:
                logger.warning("Failed to restore mineflayer %s: %s", inst.instance_id[:8], exc)

    async def start_instance(self, instance_id: str,
                              extra_env: dict[str, str] | None = None) -> dict:
        """Start a mineflayer bot process for the given instance."""
        lock = self._locks.setdefault(instance_id, asyncio.Lock())
        async with lock:
            if self.is_running(instance_id):
                handle = self._processes[instance_id]
                return {"status": "running", "pid": handle.process.pid,
                        "ws_port": handle.ws_port, "message": "already running"}

            # 从数据库加载实例
            from vmtools_next.data.db import get_session_factory
            Session = get_session_factory()
            db = Session()
            try:
                instance = db.query(MccInstanceModel).filter(
                    MccInstanceModel.instance_id == instance_id,
                    MccInstanceModel.deleted_at.is_(None),
                ).first()
                if not instance:
                    raise ValueError("Instance not found")
            finally:
                db.close()

            # 启动前预检：node 可执行 + bot_main.js 存在（否则 create_subprocess_exec 会失败）
            # 注意：self._node_path 可能是绝对路径，which() 只查 PATH；同时检查可执行性
            node_ok = self._node_path and (
                os.path.isabs(self._node_path) and os.access(self._node_path, os.X_OK)
                or shutil.which(self._node_path)
            )
            if not node_ok:
                raise ValueError(f"Node.js executable not found: {self._node_path!r}")
            if not self._script_path or not os.path.exists(self._script_path):
                raise ValueError(f"bot_main.js not found: {self._script_path!r}")

            # 分配 WS / Viewer 端口（串行化 + 持久化，避免并发恢复时 socket 探测竞态
            # 导致端口互换/撞车；端口持久化到 mcc_instances.ws_port / viewer_port，
            # 重启后各自复用同一端口，公网反代 /viewer/<slug>/ 配置长期稳定）
            async with self._alloc_lock:
                db_session = Session()
                try:
                    ws_preferred = getattr(instance, "ws_port", None)
                    ws_port = self._port_allocator.allocate(db_session, preferred=ws_preferred)
                    # 持久化 ws_port（首次启动/变化时写入）
                    if getattr(instance, "ws_port", None) != ws_port:
                        inst_db = db_session.query(MccInstanceModel).filter(
                            MccInstanceModel.instance_id == instance_id,
                        ).first()
                        if inst_db:
                            inst_db.ws_port = ws_port
                            db_session.commit()
                finally:
                    db_session.close()

                # 3D 查看器端口（prismarine-viewer，每实例一个；优先复用持久化端口保证
                # 重启后稳定；被占用则顺延；分配失败仅禁查看器，不影响 bot 启动）
                # ⚠️ 2026-12-13：受总开关 mineflayer_viewer_enabled 控制，默认 False 时直接跳过
                #   端口分配（不传 --viewer-port、不启 viewer），避免每个 bot 多占 ~16MB three.js。
                viewer_port = 0
                if self._viewer_enabled:
                    try:
                        db_session2 = Session()
                        try:
                            preferred = getattr(instance, "viewer_port", None) or self._preferred_viewer_port
                            viewer_port = self._viewer_port_allocator.allocate(
                                db_session2, preferred=preferred)
                            # 持久化分配结果（首次启动/端口变化时写入，重启后复用同一端口）
                            if getattr(instance, "viewer_port", None) != viewer_port:
                                inst_db = db_session2.query(MccInstanceModel).filter(
                                    MccInstanceModel.instance_id == instance_id,
                                ).first()
                                if inst_db:
                                    inst_db.viewer_port = viewer_port
                                    db_session2.commit()
                        finally:
                            db_session2.close()
                    except Exception as exc:
                        logger.warning("Viewer port allocation failed for %s: %s", instance_id, exc)
                        viewer_port = 0

            # 加载关联的账号配置（如果有）
            account_profile = None
            if instance.account_profile_id:
                try:
                    Session2 = get_session_factory()
                    db2 = Session2()
                    account_profile = db2.query(MccAccountProfileModel).filter(
                        MccAccountProfileModel.profile_id == instance.account_profile_id,
                    ).first()
                finally:
                    db2.close()

            # 加载独立挂机/低内存配置（backend/config/afk.yaml，支持按 mtime 热重载）
            from vmtools_next.core.afk_config import resolve_bot_runtime_config
            rt_args = resolve_bot_runtime_config(
                instance_id=instance.instance_id,
                slug=instance.slug or "",
                bot_id=instance.bot_id or "",
            )

            # 构建启动命令（先挂 V8 内存参数，再跟 bot_main.js 与业务参数）
            cmd = [
                self._node_path,
                *rt_args.node_flags,
                self._script_path,
                "--ws-port", str(ws_port),
                "--mc-host", self._get_mc_host(instance),
                "--mc-port", str(self._get_mc_port(instance)),
                "--username", instance.mc_username or instance.instance_id,
                # 2026-12-07：升级 mineflayer 4.39.0 + minecraft-data 3.119.0 后原生支持
                # MC 26.3（协议 777）；实例未显式填写 mc_version 时兜底用 26.3。
                # （旧实例若仍写 26.1/26.2，经 Velocity Via 也能连，不必强改）
                "--version", instance.mc_version or "26.3",
                *rt_args.bot_args,
            ]
            logger.info(
                "Mineflayer runtime profile for %s: profile=%s node_flags=%s",
                instance.slug or instance_id[:8], rt_args.profile_name, rt_args.node_flags,
            )

            # 3D 查看器参数（viewer_port>0 才启用）
            if viewer_port > 0:
                cmd += ["--viewer-port", str(viewer_port), "--viewer-host", self._viewer_host]
                # 每实例独立公网路径前缀：/viewer/<slug>/（多 MF 实例共存，OpenResty 按 slug 分流；
                # self._viewer_prefix 为全局基础前缀，config.yaml mineflayer_viewer_prefix=/viewer）
                base_prefix = (self._viewer_prefix or "/viewer").rstrip("/")
                cmd += ["--viewer-prefix", f"{base_prefix}/{instance.slug}"]
                # 渲染范围（chunk，默认 4；见 config.py mineflayer_viewer_distance）
                cmd += ["--viewer-distance", str(self._viewer_distance)]

            # ── 认���方式处理 ──
            auth_type = account_profile.auth_type if account_profile else "offline"
            # 密码经环境变量 MC_PASSWORD 传递，绝不写入 argv（避免 ps 可见，M2）
            plain_password = ""

            if auth_type == "yggdrasil":
                cmd += ["--auth", "yggdrasil"]

                # yggdrasil 登录使用账号的 username（邮箱），不是游戏内名字
                # 修复历史硬编码 cmd[9]（插入 V8 参数后下标会偏移，改为动态定位 --username）
                if account_profile and account_profile.username and "--username" in cmd:
                    _u_idx = cmd.index("--username")
                    if _u_idx + 1 < len(cmd):
                        cmd[_u_idx + 1] = account_profile.username

                # 从账号配置获取 auth server URL
                auth_url = account_profile.auth_server_url if account_profile else ""
                # authlib-injector 兼容：若"认证服务器"填的是根域名、API Path 单独填
                # （如 root=https://littleskin.cn + path=/api/yggdrasil），拼接成完整
                # API base（https://littleskin.cn/api/yggdrasil），否则直接请求根下的
                # /authserver 会 404。
                api_path = (account_profile.auth_api_path or "") if account_profile else ""
                if api_path and auth_url and not auth_url.rstrip("/").endswith(api_path.rstrip("/")):
                    auth_url = auth_url.rstrip("/") + "/" + api_path.lstrip("/")
                if not auth_url:
                    mf_config = get_config().mineflayer
                    auth_url = getattr(mf_config, "yggdrasil_auth_server_url", "")
                if auth_url:
                    cmd += ["--auth-server-url", auth_url]

                if account_profile and account_profile.password_secret:
                    from vmtools_next.core.mcc_security import reveal_secret
                    plain_password = reveal_secret(account_profile.password_secret) or ""
            else:
                cmd += ["--auth", auth_type]
                if account_profile and account_profile.password_secret:
                    from vmtools_next.core.mcc_security import reveal_secret
                    plain_password = reveal_secret(account_profile.password_secret) or ""

            # 环境变量
            from vmtools_next.core.mcc_security import sanitized_child_env
            env = sanitized_child_env()
            env["VMT_INSTANCE_ID"] = instance.instance_id
            if plain_password:
                env["MC_PASSWORD"] = plain_password  # 密码不进 argv（M2）
            # viewer 鉴权：把后端 JWT 密钥传给 bot 进程，viewer.js 用它校验
            # /viewer/?t=<token> 与 socket.io cookie（见 mineflayer-bots/viewer.js）
            if viewer_port > 0:
                # 仅下发 viewer 专用派生密钥，绝不下发主 JWT secret_key
                from vmtools_next.core.mcc_security import derive_viewer_secret
                env["VMT_VIEWER_SECRET"] = derive_viewer_secret()
            if extra_env:
                # ⚠️ 2026-10-20 审查修复（中等·环境变量可覆盖密钥/Node 预加载）：
                #   原实现无条件 env.update(extra_env)，发生在 MC_PASSWORD /
                #   VMT_VIEWER_SECRET 注入**之后** → 可覆盖这些密钥；
                #   更危险：mineflayer 是 `node` 子进程，注入 NODE_OPTIONS=--require
                #   即可加载攻击者脚本，实现进程内代码执行。
                #   修复：只允许白名单键（当前为空集），其余丢弃并记警告。
                _allowed = _EXTRA_ENV_ALLOWLIST
                _rejected = [k for k in extra_env if str(k) not in _allowed]
                if _rejected:
                    logger.warning(
                        "Ignored non-allowlisted extra_env keys for %s: %s",
                        instance_id[:8], ", ".join(map(str, _rejected)),
                    )
                env.update({
                    str(k): str(v) for k, v in extra_env.items()
                    if str(k) in _allowed
                })

            logger.info("Starting mineflayer bot: %s", " ".join(cmd[:6]) + " ...")

            # 启动进程（失败 → 弹回 stopped，与 MCC start_instance 的语义一致）
            try:
                process = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    env=env,
                )
            except Exception as exc:
                logger.error("Failed to spawn mineflayer bot %s: %s", instance_id[:8], exc)
                await self._update_instance_status(
                    instance_id, status="stopped", pid=None,
                    message=f"mineflayer spawn failed: {str(exc) or repr(exc)}",
                )
                raise

            handle = ProcessHandle(
                instance_id=instance_id,
                process=process,
                ws_port=ws_port,
                started_at=time.time(),
                viewer_port=viewer_port,
            )
            self._processes[instance_id] = handle

            # 自动注册/更新 mcc_bots 记录（mineflayer 引擎首次启动时；状态页/背包/控制接口
            # 都依赖 mcc_bots 表——此前新实例需手动 POST /api/mcc-bots 否则全部 404）
            try:
                from vmtools_next.data.db import get_session_factory as _gsf
                from vmtools_next.data.models.logistics import MccBotModel as _BotModel
                _Session3 = _gsf()
                _db3 = _Session3()
                try:
                    _bot_id = instance.bot_id or instance.slug
                    existing_bot = _db3.query(_BotModel).filter(
                        _BotModel.bot_id == _bot_id).first()
                    if existing_bot is None:
                        _db3.add(_BotModel(
                            bot_id=_bot_id,
                            name=instance.display_name or instance.slug,
                            ws_host="127.0.0.1",
                            ws_port=ws_port,
                            mc_username=instance.mc_username or "",
                            mc_account_type=(account_profile.auth_type if account_profile else "offline"),
                            mc_server_host=instance.mc_server_host or "",
                            mc_server_port=instance.mc_server_port or 25565,
                            status="online",
                        ))
                        _db3.commit()
                        logger.info("Auto-registered mcc_bots record for %s (ws_port=%s)", _bot_id, ws_port)
                    elif existing_bot.ws_port != ws_port:
                        existing_bot.ws_port = ws_port
                        existing_bot.status = "online"
                        _db3.commit()
                finally:
                    _db3.close()
            except Exception as exc:
                logger.warning("Auto-register mcc_bots failed for %s: %s", instance_id[:8], exc)

            # 启动 stdout 读取和退出监控
            handle.output_task = asyncio.create_task(
                self._read_output_loop(handle)
            )
            handle.exit_task = asyncio.create_task(
                self._watch_exit_loop(handle)
            )

            # 同步实例状态到 DB + Socket.IO（desired_state 由 _sync_desired_state 管理）
            await self._update_instance_status(
                instance_id,
                status="starting",
                pid=process.pid,
                message=f"mineflayer process started (ws_port={ws_port})",
            )
            await self._sync_desired_state(instance_id, "running")

            # 启动后自动连接 Session Pool（后台重试，覆盖 REST start / restart / 崩溃自启 / 启动恢复）。
            # WS 端口监听需要时间，重试 20 次 × 3s ≈ 60s。提前取出基本类型避免 DetachedInstanceError。
            if instance and instance.bot_id:
                import asyncio as _asyncio
                _iid = instance.instance_id
                _bot_id = instance.bot_id
                _ws_port = ws_port
                _asyncio.ensure_future(self._auto_connect_ws(_iid, _bot_id, _ws_port))

            return {
                "status": "started",
                "pid": process.pid,
                "ws_port": ws_port,
            }

    async def stop_instance(self, instance_id: str,
                             force: bool = False,
                             timeout_seconds: float = 10.0,
                             preserve_desired_state: bool = False) -> dict:
        """Stop a mineflayer bot process gracefully.

        ``preserve_desired_state=True`` 用于服务关闭（shutdown）：只停进程、
        保留 desired_state=running，重启后自动恢复；用户主动停止时传 False。
        """
        # 与 start_instance 共用实例锁：串行化并发 start/stop，并让 _stop_requested()
        # 在 stop 期间真正返回 True（原实现不持锁，退出监控可能误判为用户未停止）。
        lock = self._locks.setdefault(instance_id, asyncio.Lock())
        async with lock:
            return await self._stop_instance_locked(
                instance_id, force=force, timeout_seconds=timeout_seconds,
                preserve_desired_state=preserve_desired_state,
            )

    async def _stop_instance_locked(self, instance_id: str,
                                     force: bool = False,
                                     timeout_seconds: float = 10.0,
                                     preserve_desired_state: bool = False) -> dict:
        # 先同步 desired_state=stopped（用户主动停止），
        # 避免 _watch_exit_loop 在进程退出时仍读到 running 而竞态自动重启
        # （历史bug：stop 后实例又自己启动，desired_state 停留在 running）。
        if not preserve_desired_state:
            await self._sync_desired_state(instance_id, "stopped")

        handle = self._processes.get(instance_id)
        if not handle or handle.process.returncode is not None:
            # 进程可能已自行退出；无论如何确保 desired_state = stopped
            if not preserve_desired_state:
                await self._sync_desired_state(instance_id, "stopped")
            return {"status": "not_running"}

        try:
            # 先尝试 SIGTERM
            if hasattr(signal, 'SIGTERM'):
                handle.process.send_signal(signal.SIGTERM)
            else:
                handle.process.terminate()

            try:
                await asyncio.wait_for(handle.process.wait(), timeout=timeout_seconds)
            except asyncio.TimeoutError:
                handle.process.kill()
                await handle.process.wait()

        except ProcessLookupError:
            pass

        # 清理
        self._cleanup_handle(instance_id)

        # 同步状态：DB + Socket.IO（shutdown 时保留 desired_state=running 以便重启恢复）
        if not preserve_desired_state:
            await self._sync_desired_state(instance_id, "stopped")
        await self._update_instance_status(
            instance_id,
            status="stopped",
            pid=None,
            message="mineflayer process stopped",
        )

        # 断开 Session Pool 连接并同步 bot offline（否则状态页要等健康检查 ~5s 才更新）
        if not preserve_desired_state:
            try:
                from vmtools_next.data.db import get_session_factory
                Session = get_session_factory()
                db = Session()
                try:
                    inst = db.query(MccInstanceModel).filter(
                        MccInstanceModel.instance_id == instance_id,
                    ).first()
                    bot_id = inst.bot_id if inst else None
                    mc_username = inst.mc_username if inst else None
                finally:
                    db.close()
                if mc_username:
                    try:
                        from vmtools_next.core.bluemap_monitor import unregister_bot_player
                        unregister_bot_player(mc_username)
                    except Exception:
                        pass
                if bot_id:
                    from vmtools_next.main import get_pool_for_engine
                    pool = get_pool_for_engine("mineflayer")
                    if pool:
                        await pool.disconnect_bot(bot_id)
            except Exception as exc:
                logger.warning("Disconnect pool client failed for %s: %s", instance_id, exc)

        return {"status": "stopped"}

    async def stop_all(self, preserve_desired_state: bool = True) -> None:
        """Stop all mineflayer bot processes.

        默认保留 desired_state（服务 shutdown 语义）：重启后恢复运行；
        强制终止（kill-all）时传 False 清除。
        """
        for instance_id in list(self._processes.keys()):
            try:
                await self.stop_instance(instance_id, preserve_desired_state=preserve_desired_state)
            except Exception as exc:
                logger.warning("Failed to stop %s during stop_all: %s", instance_id[:8], exc)

    def get_ws_port(self, instance_id: str) -> Optional[int]:
        """Get the WebSocket port for a running bot."""
        handle = self._processes.get(instance_id)
        if handle and handle.process.returncode is None:
            return handle.ws_port
        return None

    def get_viewer_port(self, instance_id: str) -> Optional[int]:
        """Get the 3D viewer HTTP port for a running bot (0/None = viewer 未启用)."""
        handle = self._processes.get(instance_id)
        if handle and handle.process.returncode is None:
            return handle.viewer_port or None
        return None

    # ── 内部方法 ──

    async def _read_output_loop(self, handle: ProcessHandle) -> None:
        """Read stdout from the mineflayer process line by line."""
        try:
            # 用 readline 而非 async for —— Windows Proactor 下 async for 对
            # PIPE 的迭代可能不会逐行触发（缓冲问题），readline 稳定。
            while True:
                line = await handle.process.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    logger.debug("[%s] %s", handle.instance_id[:8], text)
                    # 终端日志：入缓冲 + 推送 mcc_terminal_output（前端 MccWebTerminal 直接显示）
                    self._append_line(handle.instance_id, "stdout", text)
                    # 检测 READY 信号
                    if "READY" in text:
                        logger.info("Mineflayer bot %s is ready (ws_port=%d)",
                                     handle.instance_id[:8], handle.ws_port)
                    # 检测登录成功信号 → 同步 instance.status = running
                    if LOGIN_OK_MARKER in text and not handle.logged_in:
                        handle.logged_in = True
                        logger.info("Mineflayer bot %s logged in (LOGIN_OK)",
                                    handle.instance_id[:8])
                        await self._update_instance_status(
                            handle.instance_id,
                            status="running",
                            pid=handle.process.pid,
                            message="mineflayer bot logged in (LOGIN_OK)",
                        )
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error("Output read error for %s: %s", handle.instance_id[:8], e)

    # ── 终端接口（与 MccProcessManager 对齐，供 MccWebTerminal / socketio 复用） ──

    def tail_logs(self, instance_id: str, tail: int = 500, after_seq: int | None = None) -> list:
        """Return the most recent terminal lines (TerminalLine objects)."""
        return self._buffer.tail(instance_id, tail, after_seq)

    async def write_stdin(self, instance_id: str, text: str,
                          append_newline: bool = True,
                          source_sid: str | None = None) -> None:
        """Send terminal input to the bot: /xxx → run_command, else send_chat.

        MF 没有 PTY：输入通过 bot 的 WS 通道转发（与 MCC 的 write_stdin 语义一致），
        同时回显一行 stdin 到终端缓冲/房间。
        """
        if not text:
            return
        ws_port = self.get_ws_port(instance_id)
        if not ws_port:
            raise RuntimeError("mineflayer bot 未运行（无法发送终端输入）")

        stripped = text.strip()
        import json as _json
        import uuid as _uuid
        method = "run_command" if stripped.startswith("/") else "send_chat"
        params = {"command": stripped.lstrip("/")} if method == "run_command" else {"message": stripped}

        import websockets
        try:
            async with websockets.connect(
                f"ws://127.0.0.1:{ws_port}",
                ping_interval=10, ping_timeout=5, open_timeout=5,
            ) as ws:
                await ws.send(_json.dumps({
                    "type": "request",
                    "request_id": str(_uuid.uuid4()),
                    "method": method,
                    "params": params,
                }))
        except Exception as exc:
            raise RuntimeError(f"向 mineflayer bot 发送失败: {exc}") from exc

        self._append_line(instance_id, "stdin", f"> {text}", from_sid=source_sid)

    async def resize_terminal(self, instance_id: str, cols: int, rows: int) -> None:
        """MF bot 无 PTY，resize 为 no-op（与 MCC 语义对齐保持接口一致）。"""
        return None

    def _append_line(self, instance_id: str, stream: str, content: str,
                     from_sid: str | None = None) -> None:
        """Append a line to the ring buffer and broadcast to the terminal room."""
        try:
            line = self._buffer.append(instance_id, stream, content)
            from vmtools_next.data.db import sio
            payload = {
                "instance_id": instance_id,
                "seq": line.seq,
                "stream": stream,
                "content": content,
                "from_sid": from_sid,
                "created_at": line.created_at.isoformat(),
            }
            try:
                asyncio.create_task(
                    sio.emit("mcc_terminal_output", payload, room=f"mcc:{instance_id}")
                )
            except Exception:
                pass
        except Exception as e:
            logger.debug("_append_line skipped for %s: %s", instance_id, e)

    async def _watch_exit_loop(self, handle: ProcessHandle) -> None:
        """Monitor the process for unexpected exits and auto-restart."""
        try:
            return_code = await handle.process.wait()
        except asyncio.CancelledError:
            return

        instance_id = handle.instance_id
        logger.warning("Mineflayer bot %s exited with code %d",
                        instance_id[:8], return_code)

        # 记录事件
        await self._record_event(instance_id, f"Process exited: code {return_code}")

        # 清理
        if self._processes.get(instance_id) is handle:
            self._processes.pop(instance_id, None)

        # 同步状态：进程退出 → stopped
        await self._update_instance_status(
            instance_id,
            status="stopped",
            pid=None,
            message=f"mineflayer process exited (code {return_code})",
        )

        # 意外退出（非 stop_instance 主动终止）且实例仍期望运行 → 自动重启，
        # 与 MccProcessManager 的 auto_reconnect/desired_state 语义一致。
        try:
            if not self._stop_requested(instance_id):
                if await self._desired_state_is(instance_id, "running"):
                    import time as _time
                    _now = _time.time()
                    # 2026-12-07 增强（根治"重启风暴"）：区分「启动即失败」与「稳定后断线」。
                    #  - 启动即失败：存活 < _EARLY_FAIL_UPTIME 秒，通常根本没 login（服务器频繁
                    #    登录限流时会在握手阶段直接关 socket）。用【长冷却】并递增
                    #    （120s→240s→480s→900s），避免每 30s 重登把限流窗口越撞越满；
                    #    连续 _MAX_EARLY_FAILS 次 → 判定服务器侧限流/故障，停止自动重启
                    #    （desired_state→stopped）并告警，等人工确认后再手动启动。
                    #  - 稳定后断线：存活 >= _EARLY_FAIL_UPTIME 秒，属偶发掉线，温和 30s 重连。
                    _uptime = _now - getattr(handle, "started_at", _now)
                    if _uptime < _EARLY_FAIL_UPTIME:
                        _n = self._early_fail_count.get(instance_id, 0) + 1
                        self._early_fail_count[instance_id] = _n
                        if _n >= _MAX_EARLY_FAILS:
                            logger.error(
                                "Mineflayer bot %s 连续 %d 次启动即失败，停止自动重启"
                                "（疑似服务器登录限流/故障），desired_state→stopped；请人工确认后手动启动",
                                instance_id[:8], _n,
                            )
                            await self._record_event(
                                instance_id,
                                f"连续 {_n} 次启动即失败，已停止自动重启"
                                f"（疑似服务器登录限流/故障），请人工确认后重新启动",
                            )
                            await self._update_instance_status(
                                instance_id, status="stopped", pid=None,
                                message="连续启动失败，自动重启已暂停（疑似服务器限流），请人工确认",
                            )
                            await self._sync_desired_state(instance_id, "stopped")
                            self._early_fail_count.pop(instance_id, None)
                            self._crash_ts[instance_id] = _now
                            return
                        # 长冷却：120s → 240s → 480s → 900s 封顶（远大于服务器限流窗口）
                        _delay = min(120.0 * (2 ** (_n - 1)), 900.0)
                        logger.warning(
                            "Mineflayer bot %s 启动即失败(第 %d 次，存活 %.0fs<%.0fs)，长冷却 %.0fs 后再试"
                            "（防重启风暴）",
                            instance_id[:8], _n, _uptime, _EARLY_FAIL_UPTIME, _delay,
                        )
                    else:
                        # 稳定运行后断线：重置早期失败计数，温和重启
                        self._early_fail_count[instance_id] = 0
                        _delay = 30.0
                        logger.warning(
                            "Mineflayer bot %s 稳定运行 %.0fs 后断线，温和 %.0fs 后重连",
                            instance_id[:8], _uptime, _delay,
                        )
                    self._crash_ts[instance_id] = _now
                    await asyncio.sleep(_delay)
                    # 冷却期间可能被人工 stop → 重启前再确认仍期望 running
                    if await self._desired_state_is(instance_id, "running"):
                        await self.start_instance(instance_id)
        except Exception as exc:
            logger.warning("Auto-restart failed for %s: %s", instance_id[:8], exc)

    async def _auto_connect_ws(self, instance_id: str, bot_id: str, ws_port: int) -> None:
        """启动后自动连接 mineflayer WS（后台重试 20 次 × 3s ≈ 60s，覆盖 bot 慢启动）。

        由 start_instance 统一调度，覆盖 REST start / restart / 崩溃自启 / 启动恢复；
        端口用启动时分配的 ws_port（不是 mcp_port），修正历史端口错误。
        """
        from vmtools_next.main import get_pool_for_engine
        pool = get_pool_for_engine("mineflayer")
        if not pool:
            return
        for attempt in range(20):
            await asyncio.sleep(3)
            try:
                ok = await pool.connect_bot(bot_id, port=ws_port)
                if ok:
                    logger.info("Auto-connected mineflayer WS for instance %s bot=%s (attempt %d)",
                                instance_id, bot_id, attempt + 1)
                    return
            except Exception as exc:
                logger.warning("Auto-connect attempt %d for %s failed: %s",
                               attempt + 1, instance_id, exc)
        logger.warning("Auto-connect mineflayer WS timed out for instance %s bot=%s", instance_id, bot_id)

    async def _desired_state_is(self, instance_id: str, state: str) -> bool:
        """Check the instance's desired_state in the DB."""
        from vmtools_next.data.db import get_session_factory
        Session = get_session_factory()
        db = Session()
        try:
            inst = db.query(MccInstanceModel).filter(
                MccInstanceModel.instance_id == instance_id,
            ).first()
            return bool(inst and inst.desired_state == state)
        finally:
            db.close()

    def _stop_requested(self, instance_id: str) -> bool:
        """True while stop_instance is still holding the instance lock (SIGTERM sent)."""
        lock = self._locks.get(instance_id)
        return bool(lock and lock.locked())

    async def _sync_desired_state(self, instance_id: str, state: str) -> None:
        """Persist desired_state (running on start, stopped on stop)."""
        try:
            from vmtools_next.data.db import get_session_factory
            Session = get_session_factory()
            db = Session()
            try:
                inst = db.query(MccInstanceModel).filter(
                    MccInstanceModel.instance_id == instance_id,
                ).first()
                if inst and inst.desired_state != state:
                    inst.desired_state = state
                    db.commit()
            finally:
                db.close()
        except Exception as e:
            logger.warning("Failed to sync desired_state for %s: %s", instance_id, e)

    def _cleanup_handle(self, instance_id: str) -> None:
        """Remove and clean up a process handle."""
        handle = self._processes.pop(instance_id, None)
        if handle:
            # 取消后台任务
            for task_name in ["output_task", "exit_task"]:
                task = getattr(handle, task_name, None)
                if task and not task.done():
                    task.cancel()

    @staticmethod
    async def _record_event(instance_id: str, message: str) -> None:
        """Record a process event in the database."""
        try:
            from vmtools_next.data.db import get_session_factory
            Session = get_session_factory()
            db = Session()
            try:
                event = MccProcessEventModel(
                    instance_id=instance_id,
                    event_type="process",
                    message=message,
                    created_at=datetime.now(timezone.utc),
                )
                db.add(event)
                db.commit()
            finally:
                db.close()
        except Exception as e:
            logger.warning("Failed to record event: %s", e)

    async def _update_instance_status(self, instance_id: str, status: str,
                                      pid: int | None, message: str = "") -> None:
        """Sync instance status to DB and broadcast via Socket.IO.

        Mirrors MccProcessManager._emit_status so the frontend reacts the same way.
        """
        try:
            from vmtools_next.data.db import get_session_factory, sio
            Session = get_session_factory()
            db = Session()
            try:
                instance = db.query(MccInstanceModel).filter(
                    MccInstanceModel.instance_id == instance_id,
                    MccInstanceModel.deleted_at.is_(None),
                ).first()
                if instance:
                    instance.status = status
                    instance.pid = pid
                    # SQLAlchemy DateTime 列必须用 datetime 对象（字符串会 TypeError）
                    from datetime import datetime as _dt
                    if status == "running":
                        instance.last_started_at = _dt.now(timezone.utc)
                    if status == "stopped":
                        instance.last_stopped_at = _dt.now(timezone.utc)
                    db.commit()
            finally:
                db.close()

            payload = {
                "instance_id": instance_id,
                "status": status,
                "pid": pid,
                "ws_port": self.get_ws_port(instance_id) if pid else None,
                "viewer_port": self.get_viewer_port(instance_id) if pid else None,
                "message": message,
            }
            # 房间内 + 全局广播（前端按 instance_id 去重）
            # sio.emit 在没有 socket server（如单元测试/独立脚本）时会抛异常，需保护
            try:
                await sio.emit("mcc_instance_status", payload, room=f"mcc:{instance_id}")
                await sio.emit("mcc_instance_status", payload)
            except Exception as emit_err:
                logger.debug("Socket.IO emit skipped: %s", emit_err)
        except Exception as e:
            logger.warning("Failed to sync status for %s: %s", instance_id, e)

    @staticmethod
    def _get_mc_host(instance: MccInstanceModel) -> str:
        return instance.mc_server_host or "127.0.0.1"

    @staticmethod
    def _get_mc_port(instance: MccInstanceModel) -> int:
        return instance.mc_server_port or 25565
