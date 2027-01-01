"""Rust AFK Process Manager — manages rust-afk-swarm bot subprocesses.

复用 MineflayerProcessManager 的全部生命周期、账号解密、WS 端口分配、
TerminalLogBuffer 终端缓冲、desired_state 崩溃自动重连与防重启风暴逻辑；
仅替换启动二进制与命令行参数，让 rust_afk 实例可以直接复用 MF/MCC 账号模板登录。
"""
from __future__ import annotations

import asyncio
import logging
import os
import pathlib
import shutil
import time

from vmtools_next.config import get_config
from vmtools_next.core.mineflayer_process_manager import (
    MineflayerProcessManager,
    ProcessHandle,
)
from vmtools_next.data.models.mcc_remote import MccAccountProfileModel, MccInstanceModel

logger = logging.getLogger("vmtools.rust_afk_pm")


class RustAfkProcessManager(MineflayerProcessManager):
    """管理 rust-afk-swarm 极简挂机进程（单实例 ~3.4MB RSS）。"""

    def __init__(self):
        super().__init__()
        self._bin_path = self._find_binary()

    @staticmethod
    def _find_binary() -> str:
        """定位 rust-afk-swarm 可执行文件。"""
        env_bin = os.getenv("VMT_RUST_AFK_BIN")
        if env_bin and os.access(env_bin, os.X_OK):
            return env_bin

        candidates = [
            pathlib.Path("/usr/local/bin/rust-afk-swarm"),
            pathlib.Path("/opt/vmtools/rust-afk-swarm"),
        ]
        here = pathlib.Path(__file__).resolve().parent
        repo_root = here.parent.parent.parent.parent
        candidates.append(repo_root / "rust-afk-swarm" / "target" / "release" / "rust-afk-swarm")
        candidates.append(repo_root / "rust-afk-swarm" / "rust-afk-swarm")

        for p in candidates:
            if p.is_file() and os.access(p, os.X_OK):
                return str(p.resolve())

        found = shutil.which("rust-afk-swarm")
        if found:
            return found
        return str(candidates[0])

    async def _recover_desired_running_instances(self) -> None:
        """Backend 重启后，自动拉起 desired_state=running 的 rust_afk 实例。"""
        from vmtools_next.data.db import get_session_factory

        Session = get_session_factory()
        db = Session()
        try:
            rows = db.query(MccInstanceModel).filter(
                MccInstanceModel.deleted_at.is_(None),
                MccInstanceModel.desired_state == "running",
                MccInstanceModel.bot_engine == "rust_afk",
            ).all()
        except Exception as exc:
            logger.warning("Rust AFK recover query failed: %s", exc)
            rows = []
        finally:
            db.close()

        for inst in rows:
            try:
                logger.info("Restoring rust_afk instance %s (desired_state=running)", inst.instance_id[:8])
                await self.start_instance(inst.instance_id)
                await asyncio.sleep(5)
            except Exception as exc:
                logger.warning("Failed to restore rust_afk %s: %s", inst.instance_id[:8], exc)

    async def start_instance(
        self,
        instance_id: str,
        extra_env: dict[str, str] | None = None,
    ) -> dict:
        """启动 rust-afk-swarm 子进程，直接复用 MF/MCC 账号模板与 offline/yggdrasil 登录。"""
        lock = self._locks.setdefault(instance_id, asyncio.Lock())
        async with lock:
            if self.is_running(instance_id):
                handle = self._processes[instance_id]
                return {
                    "status": "running",
                    "pid": handle.process.pid,
                    "ws_port": handle.ws_port,
                    "message": "already running",
                }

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

            bin_path = self._find_binary()
            self._bin_path = bin_path
            if not (bin_path and os.path.isfile(bin_path) and os.access(bin_path, os.X_OK)):
                raise ValueError(f"rust-afk-swarm binary not found or not executable: {bin_path!r}")

            # 串行分配并持久化 WS 端口（与 Mineflayer 共享端口分配器避免冲突）
            async with self._alloc_lock:
                db_session = Session()
                try:
                    ws_preferred = getattr(instance, "ws_port", None)
                    ws_port = self._port_allocator.allocate(db_session, preferred=ws_preferred)
                    if getattr(instance, "ws_port", None) != ws_port:
                        inst_db = db_session.query(MccInstanceModel).filter(
                            MccInstanceModel.instance_id == instance_id,
                        ).first()
                        if inst_db:
                            inst_db.ws_port = ws_port
                            db_session.commit()
                finally:
                    db_session.close()

            # 加载关联的 MF/MCC 账号模板（直接复用同一张表与加密口令）
            account_profile = None
            if instance.account_profile_id:
                db2 = Session()
                try:
                    account_profile = db2.query(MccAccountProfileModel).filter(
                        MccAccountProfileModel.profile_id == instance.account_profile_id,
                    ).first()
                finally:
                    db2.close()

            auth_type = account_profile.auth_type if account_profile else "offline"
            username = instance.mc_username or instance.slug or instance.instance_id
            plain_password = ""
            auth_server_url = ""

            if auth_type == "yggdrasil":
                if account_profile and account_profile.username:
                    username = account_profile.username
                auth_url = account_profile.auth_server_url if account_profile else ""
                api_path = (account_profile.auth_api_path or "") if account_profile else ""
                if api_path and auth_url and not auth_url.rstrip("/").endswith(api_path.rstrip("/")):
                    auth_url = auth_url.rstrip("/") + "/" + api_path.lstrip("/")
                if not auth_url:
                    mf_config = get_config().mineflayer
                    auth_url = getattr(mf_config, "yggdrasil_auth_server_url", "")
                auth_server_url = auth_url or ""
                if account_profile and account_profile.password_secret:
                    from vmtools_next.core.mcc_security import reveal_secret
                    plain_password = reveal_secret(account_profile.password_secret) or ""
            elif account_profile and account_profile.password_secret:
                from vmtools_next.core.mcc_security import reveal_secret
                plain_password = reveal_secret(account_profile.password_secret) or ""

            # 从 backend/config/afk.yaml 读取该实例真实运行模式（MccInstanceModel 无 runtime_profile 列）：
            #   normal（Rust 全功能）-> --enable-world 1 --view-distance 6 --status-interval 5000
            #   afk / ultra_afk      -> --enable-world 0 --view-distance 2（极致低内存挂机）
            try:
                from vmtools_next.core.afk_config import get_bot_runtime_profile_info
                _pinfo = get_bot_runtime_profile_info(
                    instance_id=instance.instance_id,
                    slug=instance.slug or "",
                    bot_id=instance.bot_id or "",
                )
                _profile = str(_pinfo.get("profile") or "normal").strip().lower()
            except Exception:
                _profile = "normal"
            _enable_world = "0" if _profile in ("afk", "ultra_afk") else "1"
            _status_ms = "15000" if _profile == "ultra_afk" else ("10000" if _profile == "afk" else "5000")
            # 自动 /afk 与 /afkfarm 默认关闭，仅在 afk.yaml 或插件开关显式开启时启用
            _auto_afk = False
            _auto_afkfarm = False
            _auto_afk_super = False
            try:
                from vmtools_next.core.afk_config import get_afk_plugin_defaults
                _auto_afk = bool(get_afk_plugin_defaults("auto_afk").get("apply_on_spawn", False))
                _auto_afkfarm = bool(get_afk_plugin_defaults("auto_afkfarm").get("apply_on_spawn", False))
                _auto_afk_super = bool(get_afk_plugin_defaults("auto_afk_super").get("apply_on_spawn", False))
            except Exception:
                pass
            cmd = [
                bin_path,
                "--ws-port", str(ws_port),
                "--mc-host", self._get_mc_host(instance),
                "--mc-port", str(self._get_mc_port(instance)),
                "--username", username,
                "--auth", auth_type,
                "--bot-id", instance.bot_id or instance.slug or instance.instance_id,
                "--version", instance.mc_version or "26.3",
                "--protocol-version", "777",
                "--view-distance", "2" if _enable_world == "0" else "6",
                "--enable-world", _enable_world,
                "--status-interval", _status_ms,
                "--fold-replacement-chars", "1",
                "--fold-min-run", "3",
                "--auto-afk", "1" if _auto_afk else "0",
                "--auto-afkfarm", "1" if _auto_afkfarm else "0",
                "--auto-afk-super", "1" if _auto_afk_super else "0",
            ]
            if auth_server_url:
                cmd += ["--auth-server-url", auth_server_url]

            # 密码仅经环境变量 MC_PASSWORD 传入，绝不进入 argv
            from vmtools_next.core.mcc_security import sanitized_child_env
            env = sanitized_child_env()
            env["VMT_INSTANCE_ID"] = instance.instance_id
            if plain_password:
                env["MC_PASSWORD"] = plain_password

            logger.info("Starting rust_afk bot %s (auth=%s ws_port=%d)",
                        instance.slug or instance_id[:8], auth_type, ws_port)

            try:
                process = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    env=env,
                )
            except Exception as exc:
                logger.error("Failed to spawn rust_afk bot %s: %s", instance_id[:8], exc)
                await self._update_instance_status(
                    instance_id,
                    status="stopped",
                    pid=None,
                    message=f"rust_afk spawn failed: {str(exc) or repr(exc)}",
                )
                raise

            handle = ProcessHandle(
                instance_id=instance_id,
                process=process,
                ws_port=ws_port,
                started_at=time.time(),
                viewer_port=0,
            )
            self._processes[instance_id] = handle

            # 自动注册/更新 mcc_bots 记录，确保状态/终端/控制接口对齐
            try:
                from vmtools_next.data.models.logistics import MccBotModel as _BotModel
                _db3 = Session()
                try:
                    _bot_id = instance.bot_id or instance.slug
                    existing_bot = _db3.query(_BotModel).filter(_BotModel.bot_id == _bot_id).first()
                    if existing_bot is None:
                        _db3.add(_BotModel(
                            bot_id=_bot_id,
                            name=instance.display_name or instance.slug,
                            ws_host="127.0.0.1",
                            ws_port=ws_port,
                            mc_username=instance.mc_username or "",
                            mc_account_type=auth_type,
                            mc_server_host=instance.mc_server_host or "",
                            mc_server_port=instance.mc_server_port or 25565,
                            status="online",
                        ))
                        _db3.commit()
                    elif existing_bot.ws_port != ws_port:
                        existing_bot.ws_port = ws_port
                        existing_bot.status = "online"
                        _db3.commit()
                finally:
                    _db3.close()
            except Exception as exc:
                logger.warning("Auto-register mcc_bots failed for rust_afk %s: %s", instance_id[:8], exc)

            handle.output_task = asyncio.create_task(self._read_output_loop(handle))
            handle.exit_task = asyncio.create_task(self._watch_exit_loop(handle))

            # 注册在线 Bot 玩家名，确保玩家列表即时识别 rust_afk 归属
            try:
                if instance.mc_username:
                    from vmtools_next.core.bluemap_monitor import register_bot_player
                    register_bot_player(instance.mc_username, instance.display_name or instance.slug or instance.bot_id or "rust_afk")
            except Exception:
                pass

            await self._update_instance_status(
                instance_id,
                status="starting",
                pid=process.pid,
                message=f"rust_afk process started (ws_port={ws_port})",
            )
            await self._sync_desired_state(instance_id, "running")

            if instance.bot_id:
                asyncio.ensure_future(self._auto_connect_ws(instance.instance_id, instance.bot_id, ws_port))

            return {
                "status": "started",
                "pid": process.pid,
                "ws_port": ws_port,
            }
