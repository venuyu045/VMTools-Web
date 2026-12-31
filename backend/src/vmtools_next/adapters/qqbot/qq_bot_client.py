"""QQ 官方机器人 HTTP 接口客户端：发送群消息与私聊消息。

接口文档：https://bot.qq.com/wiki/develop/api-v2/
"""
from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from typing import Optional

import httpx

from vmtools_next.infra.logging import get_logger

logger = get_logger("qqbot")

# QQ 官方接口地址
BASE_URL = "https://api.sgroup.qq.com"
SANDBOX_URL = "https://sandbox.api.sgroup.qq.com"

# /mspt 单群冷却（秒）：该指令会触发一次全量外部 BlueMap 轮询 + 6 次缓存写，
# 必须限频，否则一条群消息即可放大成对外部服务的放大攻击。
_MSPT_COOLDOWN = 60.0


class QqBotClient:
    """QQ 官方机器人 HTTP 接口的异步客户端。

    负责访问令牌的获取与刷新，并封装发消息的高层方法。
    限流：全局每分钟 60 条，单群每分钟 20 条（已认证机器人）。
    同时通过 WebSocket 监听群内 @机器人 指令。
    """

    def __init__(
        self,
        app_id: str,
        app_secret: str,
        sandbox: bool = False,
    ):
        self._app_id = app_id
        self._app_secret = app_secret
        self._sandbox = sandbox
        self._base = SANDBOX_URL if sandbox else BASE_URL
        self._token: Optional[str] = None
        self._token_expires_at: float = 0
        self._client: Optional[httpx.AsyncClient] = None
        self._rate_sem = asyncio.Semaphore(50)  # safe margin under 60 QPM
        # 真实滑动窗口限流（官方限制：全局 60 条/分钟、单群 20 条/分钟；留安全余量）
        self._send_times: deque[float] = deque()
        self._group_send_times: dict[str, deque[float]] = {}
        self._ws_task: Optional[asyncio.Task] = None
        self._ws_running = False
        # /mspt 单群冷却时间戳（见 _MSPT_COOLDOWN）
        self._mspt_last: dict[str, float] = {}

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, *args):
        await self.stop()

    async def start(self) -> bool:
        """获取访问令牌，成功返回 True。"""
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(10.0))
        try:
            await self._ensure_token()
            logger.info("QQ Bot connected: app_id={}", self._app_id)
            return True
        except Exception as e:
            logger.warning("QQ Bot token fetch failed: {}", e)
            return False

    async def stop(self):
        self._ws_running = False
        if self._ws_task:
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
            self._ws_task = None
        if self._client:
            await self._client.aclose()
            self._client = None

    # ── WebSocket 事件监听 ────────────────────────────

    async def start_ws_listener(self) -> None:
        """连接 QQ WebSocket 网关，监听群内 @机器人 指令。"""
        self._ws_running = True
        self._ws_task = asyncio.create_task(self._ws_loop())

    async def _ws_loop(self) -> None:
        """WebSocket 事件循环，处理 GROUP_AT_MESSAGE_CREATE 等事件。"""
        import websockets
        while self._ws_running:
            try:
                await self._ensure_token()
                ws_url = await self._get_gateway_url()
                logger.info(f"QQ Bot WebSocket connecting: {ws_url[:60]}")
                async with websockets.connect(ws_url) as ws:
                    await self._ws_identify(ws)
                    await self._ws_listen(ws)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning(f"QQ Bot WebSocket error, reconnecting in 5s: {exc}")
                await asyncio.sleep(5)

    async def _get_gateway_url(self) -> str:
        # 必须用 self._base：原实现写死生产域名，sandbox=true 时会出现
        # 「消息发到沙箱、事件从生产网关取」的错配 → 沙箱隔离失效，
        # 且沙箱应用拿生产网关通常返回无权限，表现为 WS 每 5s 重连、指令永不响应。
        resp = await self._client.get(
            f"{self._base}/gateway/bot",
            headers=self._headers,
        )
        data = self._safe_json(resp)
        if "url" not in data:
            raise RuntimeError(f"Gateway URL fetch failed: {data}")
        return data["url"]

    async def _ws_identify(self, ws) -> None:
        payload = {
            "op": 2,
            "d": {
                "token": f"QQBot {self._token}",
                "intents": 1 | (1 << 25),  # GUILDS + GROUP_AT_MESSAGE
                "shard": [0, 1],
                "properties": {"$os": "linux", "$browser": "vmtools", "$device": "server"},
            },
        }
        await ws.send(json.dumps(payload))

    async def _ws_listen(self, ws) -> None:
        heartbeat_task = None
        try:
            async for raw in ws:
                event = json.loads(raw)
                op = event.get("op")
                t = event.get("t")
                d = event.get("d", {})

                if op == 10:  # Hello
                    interval = d["heartbeat_interval"]
                    logger.info(f"QQ Bot WebSocket ready, heartbeat={interval}ms")
                    heartbeat_task = asyncio.create_task(self._ws_heartbeat(ws, interval))

                if op == 11:  # Heartbeat ACK
                    pass

                # 记录所有事件类型，方便排查问题
                if t:
                    logger.info(f"QQ Bot WS event: op={op} t={t}")

                if t == "READY":
                    user = d.get("user", {})
                    logger.info(f"QQ Bot WS ready: user={user.get('username')}")

                if t in ("GROUP_AT_MESSAGE_CREATE", "GROUP_MESSAGE_CREATE"):
                    # 不阻塞接收循环：_cmd_mspt 内部要跑外部轮询 + 6 次同步 DB 写，
                    # 原来直接 await 会让一条 /mspt 卡住后续所有群指令数十秒，
                    # 群友连发几条即形成排队雪崩。
                    asyncio.create_task(self._handle_at_message_safe(d))
        finally:
            # 必须用 finally：async for 在 CancelledError（stop() 主动取消）或
            # 任意异常（如非 JSON 帧）时都会跳出，原实现只在正常结束时 cancel，
            # 心跳任务会残留到下一个心跳间隔，关闭事件循环时可能报
            # "Task was destroyed but it is pending"。
            if heartbeat_task:
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except (asyncio.CancelledError, Exception):
                    pass

    async def _ws_heartbeat(self, ws, interval_ms: int) -> None:
        while self._ws_running:
            await asyncio.sleep(interval_ms / 1000)
            try:
                await ws.send(json.dumps({"op": 1, "d": {}}))
            except Exception:
                break

    async def _handle_at_message_safe(self, d: dict) -> None:
        """_handle_at_message 的异常隔离包装。

        改成 create_task 后异常不会再被 WS 循环的 try 捕获，
        必须在这里兜住，否则任务静默失败、排障时毫无线索。
        """
        try:
            await self._handle_at_message(d)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("QQ Bot 指令处理失败: {}", exc)

    @staticmethod
    def _sender_identity(d: dict) -> tuple[str, str, str]:
        """从事件里取发送者身份：(member_openid, member_role, username)。

        `author.member_role` 由 QQ 平台填写（member / admin / owner），
        客户端无法伪造，因此可以安全地作为鉴权依据。

        注意：不要改成调用 /v2/groups/{id}/members 反查角色 —— 该接口是
        内邀能力，普通机器人调用会返回 11253「应用无接口访问权限」。
        事件里直接带 role，既准确又零额外开销。
        """
        author = d.get("author") or {}
        member_openid = (
            author.get("member_openid")
            or author.get("id")
            or author.get("user_openid")
            or ""
        )
        # 角色缺省按最低权限处理（member），避免字段缺失时被误判为管理员
        member_role = (author.get("member_role") or "member").strip().lower()
        username = author.get("member_nickname") or author.get("username") or ""
        return member_openid, member_role, username

    def _is_write_allowed(self, cfg, group_id: str,
                          member_openid: str, member_role: str) -> tuple[bool, str]:
        """判断写指令是否放行，返回 (是否允许, 拒绝原因)。

        两道闸：群必须在 command_admin_groups 内；发送者角色必须在
        command_admin_roles 内（或 openid 在额外放行名单内）。
        """
        admin_groups = getattr(cfg, "command_admin_groups", []) or []
        if group_id not in admin_groups:
            return False, "本群未开启机器人名单修改权限"
        # 额外 openid 放行（用于「非群管理员但需授权」的场景）
        extra_openids = getattr(cfg, "command_admin_openids", []) or []
        if member_openid and member_openid in extra_openids:
            return True, ""
        allowed_roles = getattr(cfg, "command_admin_roles", ["admin", "owner"]) or []
        if member_role in allowed_roles:
            return True, ""
        return False, "无权限修改机器人名单（需要群主或管理员）"

    async def _handle_at_message(self, d: dict) -> None:
        """处理 @机器人 指令：/list、/mspt、/help。

        鉴权分两层：
          ① 群白名单 —— 决定该群能否使用指令（只读 + 写都受此约束）
          ② 群内角色 —— 仅写指令（/list add、/list del）需要，要求群主/管理员

        原实现零鉴权：机器人所在的任意群、任意成员都能改写全局机器人名单。
        """
        content = (d.get("content", "") or "").strip()
        # 先剥离 bot mention 前缀（<@!openid> / <@openid>）再匹配指令：
        # 群内 @机器人 时 content 以 "<" 开头，原逻辑先 startswith 匹配会
        # 永远 return，导致 /list、/mspt 等指令全部不响应（历史 bug）。
        import re
        content = re.sub(r"<@!?\w+>", "", content).strip()
        if not any(content.startswith(cmd) for cmd in ("/list", "/mspt", "/help")):
            return
        group_id = d.get("group_id") or d.get("group_openid") or ""
        if not group_id:
            return

        from vmtools_next.config import get_config
        cfg = get_config().qqbot

        member_openid, member_role, username = self._sender_identity(d)
        is_write_cmd = content.startswith(("/list add ", "/list del ", "/list remove "))

        # ① 群白名单
        # 配了 command_groups 就严格按列表来；没配则看 allow_readonly_by_default：
        # 为 True 时只读指令对所有群开放（写指令仍受 ② 约束），为 False 时全关。
        # 用 getattr 兜底默认值：热重载期间旧配置对象可能还没有新字段。
        if getattr(cfg, "command_groups", None):
            group_allowed = (
                group_id in cfg.command_groups
                or group_id in getattr(cfg, "command_admin_groups", [])
            )
        else:
            group_allowed = getattr(cfg, "allow_readonly_by_default", True)

        if not group_allowed:
            logger.warning(
                "QQ Bot 指令被拒绝（群未授权）: group={} content={}", group_id, content
            )
            return

        # ② 写指令校验群内角色
        if is_write_cmd:
            allowed, reason = self._is_write_allowed(
                cfg, group_id, member_openid, member_role
            )
            if not allowed:
                logger.warning(
                    "QQ Bot 写指令被拒绝: group={} sender={} role={} reason={} content={}",
                    group_id, member_openid[:12], member_role, reason, content[:60],
                )
                await self.send_group_message(group_id, reason)
                return

        # 无条件记录发送者身份：原实现只打 group + content，运维想配
        # command_admin_openids 时根本无从得知自己的 openid（死锁）。
        logger.info(
            "QQ Bot command: group={} sender={} role={} name={} content={}",
            group_id, member_openid[:12], member_role, username, content,
        )

        if content == "/list":
            await self._cmd_list(group_id)
        elif content.startswith("/list add "):
            await self._cmd_list_add(group_id, content)
        elif content.startswith("/list del ") or content.startswith("/list remove "):
            await self._cmd_list_del(group_id, content)
        elif content == "/mspt":
            await self._cmd_mspt(group_id)
        elif content == "/help":
            await self._cmd_help(group_id)

    # ── 机器人名单存储 ─────────────────────────────────────

    def _load_bot_list(self) -> dict[str, str]:
        """从数据库缓存读取机器人名单，格式为 {游戏名: 归属}。"""
        try:
            from vmtools_next.data.db import get_session_factory
            from sqlalchemy import text
            Session = get_session_factory()
            db = Session()
            try:
                row = db.execute(
                    text("SELECT cache_data FROM bluemap_cache WHERE cache_key = 'bot_list_json'")
                ).fetchone()
                if row and row[0]:
                    data = json.loads(row[0])
                    # 类型校验：缓存被写成 [] 或字符串时，后续 bot_list[name]=owner
                    # 会在 list 上赋值抛 TypeError，导致 /list add 直接崩掉。
                    return data if isinstance(data, dict) else {}
            finally:
                db.close()
        except Exception:
            pass
        return {}

    def _save_bot_list(self, data: dict[str, str]) -> None:
        """把机器人名单写回数据库缓存。"""
        try:
            from vmtools_next.data.db import get_session_factory
            from sqlalchemy import text
            Session = get_session_factory()
            db = Session()
            try:
                payload = json.dumps(data, ensure_ascii=False)
                now = time.time()
                db.execute(
                    text(
                        "INSERT INTO bluemap_cache (cache_key, cache_data, updated_at) "
                        "VALUES ('bot_list_json', :data, :ts) "
                        "ON CONFLICT(cache_key) DO UPDATE SET cache_data=:data2, updated_at=:ts2"
                    ),
                    {"data": payload, "ts": now, "data2": payload, "ts2": now},
                )
                db.commit()
            finally:
                db.close()
        except Exception as exc:
            logger.warning(f"Failed to save bot list: {exc}")

    @staticmethod
    def _detect_owner(name: str) -> str:
        """按游戏名前缀自动判断机器人归属。"""
        if name.startswith("Venus_Yu"):
            return "venus"
        if name.startswith("OG_Cat_"):
            return "gxko"
        return "其他"

    async def _cmd_list(self, group_id: str) -> None:
        """用 markdown 回复当前在线玩家列表。

        文案约定：纯文本 + markdown，不含 emoji 与卖萌语气（群是工作场景）。
        """
        try:
            from vmtools_next.main import get_bluemap_monitor
            monitor = get_bluemap_monitor()
            players: list[dict] = []
            if monitor:
                players = list(monitor._previous_players.values())
        except Exception as exc:
            logger.warning(f"QQ Bot /list error: {exc}")
            players = []

        if not players:
            await self.send_group_message(group_id, "当前没有在线玩家")
            return

        bot_list = self._load_bot_list()
        human_names: list[str] = []
        bot_groups: dict[str, list[str]] = {}

        for p in players:
            name = p.get("name", "?")
            if name in bot_list:
                owner = bot_list[name]
                bot_groups.setdefault(owner, []).append(name)
            else:
                human_names.append(name)

        # 把真人玩家分成活跃与挂机两类
        active_names: list[str] = []
        afk_names: list[str] = []
        if monitor:
            for name in human_names:
                if monitor.is_player_afk(name):
                    afk_names.append(name)
                else:
                    active_names.append(name)
        else:
            active_names = human_names

        total = len(players)

        owner_labels = {
            "venus": "venus 的机器人",
            "gxko": "gxko 的机器人",
            "快乐船": "快乐船的机器人",
            "其他": "其他机器人",
        }
        # 展示顺序：已知归属按固定顺序在前，未知归属（历史脏数据/手工写库）
        # 追加在后面。原实现只遍历固定列表，导致「标题总数」与「实际列出数量」
        # 对不上（脏归属被计入 total 却永远不显示）。
        display_order = ["venus", "gxko", "快乐船", "其他"]
        unknown_owners = sorted(set(bot_groups) - set(display_order))

        # 组织 markdown 正文
        lines = [f"## 当前在线 {total} 人"]

        # 玩家：活跃
        a_count = len(active_names)
        lines.append(f"\n### 活跃 {a_count} 人")
        if active_names:
            lines.append("`" + "` `".join(sorted(active_names)) + "`")
        else:
            lines.append("无")

        # 玩家：挂机
        afk_count = len(afk_names)
        lines.append(f"\n### 挂机 {afk_count} 人")
        if afk_names:
            lines.append("`" + "` `".join(sorted(afk_names)) + "`")
        else:
            lines.append("无")

        # 机器人：按实际存在的归属逐个列出，保证「总数 == 列出数」
        bot_total = sum(len(v) for v in bot_groups.values())
        if bot_total > 0:
            lines.append(f"\n### 机器人 {bot_total} 人")
            for owner in display_order + unknown_owners:
                names = bot_groups.get(owner, [])
                if not names:
                    continue
                label = owner_labels.get(owner, f"{owner} 的机器人")
                lines.append(f"\n**{label}**（{len(names)} 人）")
                lines.append("`" + "` `".join(sorted(names)) + "`")

        msg = "\n".join(lines)
        msg = self._truncate_md(msg, 1800)
        await self._send_md(group_id, msg)

    async def _send_md(self, group_id: str, content: str) -> None:
        """向群发送 markdown 消息。"""
        await self.send_group_message(
            group_id, "", msg_type=2,
            markdown={"content": content},
        )

    async def _cmd_list_add(self, group_id: str, content: str) -> None:
        """处理 /list add <游戏名> [归属]。"""
        parts = content.split()
        if len(parts) < 3:
            await self.send_group_message(group_id, "用法：/list add <游戏名> [venus|gxko|快乐船|其他]")
            return

        name = parts[2]
        # 游戏名校验：超长名字会原样落库并污染后续 markdown 渲染（列表截断、
        # 单行撑爆），且真实 MC 用户名上限是 16 字符。这里限制到 32 给足余量。
        if len(name) > 32:
            await self.send_group_message(
                group_id, f"游戏名过长（{len(name)} 字符，上限 32）"
            )
            return
        # 反引号/竖线会破坏 markdown 结构（名单用 `name` 包裹、mspt 用表格）
        if any(ch in name for ch in "`|"):
            await self.send_group_message(group_id, "游戏名不能包含反引号或竖线")
            return

        owner = parts[3] if len(parts) >= 4 else self._detect_owner(name)

        # 归属填得不对时，明确告知并按前缀兜底 —— 原实现静默改写用户意图，
        # 用户以为填生效了，实际归到了别处。
        valid_owners = {"venus", "gxko", "快乐船", "其他"}
        if owner not in valid_owners:
            fallback = self._detect_owner(name)
            await self.send_group_message(
                group_id,
                f"归属「{owner}」无效，可选值：venus、gxko、快乐船、其他。"
                f"已按名前缀归入「{fallback}」",
            )
            owner = fallback

        bot_list = self._load_bot_list()
        bot_list[name] = owner
        self._save_bot_list(bot_list)

        owner_labels = {
            "venus": "venus 的机器人",
            "gxko": "gxko 的机器人",
            "快乐船": "快乐船的机器人",
            "其他": "其他机器人",
        }
        label = owner_labels.get(owner, owner)
        await self.send_group_message(group_id, f"已添加 {name}，归入 {label}")

    async def _cmd_list_del(self, group_id: str, content: str) -> None:
        """处理 /list del|remove <游戏名>。"""
        parts = content.split()
        if len(parts) < 3:
            await self.send_group_message(group_id, "用法：/list del <游戏名>")
            return

        name = parts[2]
        bot_list = self._load_bot_list()
        if name in bot_list:
            del bot_list[name]
            self._save_bot_list(bot_list)
            await self.send_group_message(group_id, f"已移除 {name}")
        else:
            await self.send_group_message(group_id, f"{name} 不在机器人名单里")

    async def _cmd_help(self, group_id: str) -> None:
        """回复可用命令清单。

        文案里标明权限要求：写指令需要群主/管理员，避免普通成员反复试错。
        """
        from vmtools_next.config import get_config
        cfg = get_config().qqbot
        # 按当前配置动态生成权限说明，而不是写死「需要管理员」——
        # 运维把 command_admin_roles 改成 ["owner"] 后文案要跟着变。
        roles = getattr(cfg, "command_admin_roles", ["admin", "owner"]) or []
        role_labels = {"owner": "群主", "admin": "管理员", "member": "普通成员"}
        who = "、".join(role_labels.get(r, r) for r in roles) or "（未配置）"
        write_open = bool(getattr(cfg, "command_admin_groups", []))
        if write_open:
            write_hint = f"> 需要{who}权限"
        else:
            write_hint = "> 当前未开启（需管理员在服务端配置后可用）"

        msg = f"""## 可用命令

### 在线玩家
**`/list`**  查看当前在线玩家列表
> 按活跃、挂机、机器人分组显示

**`/list add <游戏名> [venus|gxko|快乐船|其他]`**  把玩家登记为机器人
{write_hint}
> 登记后在 /list 里归入对应分组
> 例：`/list add OG_Cat_001 venus`

**`/list del <游戏名>`**  取消登记
{write_hint}
> 例：`/list del OG_Cat_001`

### 服务器性能
**`/mspt`**  刷新并返回 MSPT 排行榜
> 覆盖主世界、地狱、末地，按 MSPT 从高到低排列
> 30ms 以内正常，30 到 45ms 偏高，超过 45ms 过高
> 显示每个区域内的玩家、实体数、TPS
> 同一群 60 秒内只刷新一次，重复请求返回缓存"""

        await self._send_md(group_id, msg.strip())

    async def _cmd_mspt(self, group_id: str) -> None:
        """刷新标记数据并返回 MSPT 排行榜。

        安全：`_poll_markers_once()` 会按世界逐个发起外部 HTTPS 请求，
        并同步写 6 个缓存 key、向所有网页客户端广播 6 次。原实现**无任何冷却**，
        一条几十字节的群消息就能放大成一次全量外部轮询 —— 群友连刷即可把
        BlueMap 打挂、把 SQLite 写竞争和 Socket.IO 广播风暴打满事件循环。
        这里按群加冷却，冷却期内直接复用已有缓存、不触发实时轮询。
        """
        now = time.time()
        last = self._mspt_last.get(group_id, 0.0)
        if now - last < _MSPT_COOLDOWN:
            # 冷却中：用缓存出结果，不重新轮询外部接口
            remain = int(_MSPT_COOLDOWN - (now - last))
            logger.info("QQ Bot /mspt 冷却中（{}s），使用缓存数据: group={}", remain, group_id)
        else:
            self._mspt_last[group_id] = now
            await self.send_group_message(group_id, "正在刷新区域 MSPT 数据")

        try:
            from vmtools_next.main import get_bluemap_monitor
            from vmtools_next.core.bluemap_monitor import _point_in_polygon_2d
            monitor = get_bluemap_monitor()
            regions: list[dict] = []
            players: list[dict] = []
            if monitor:
                # 只有不在冷却期才真正触发一次外部轮询
                if now - last >= _MSPT_COOLDOWN:
                    await monitor._poll_markers_once()
                regions = monitor.get_regions()
                players = list(monitor._previous_players.values())
        except Exception as exc:
            # 细节只进日志：异常原文可能带 BlueMap 内网地址/端口，
            # 原实现把 str(exc) 直接发进群，等于向任意群成员泄露内部拓扑。
            logger.warning(f"QQ Bot /mspt error: {exc}")
            await self.send_group_message(group_id, "刷新失败，请稍后再试")
            return

        if not regions:
            await self.send_group_message(group_id, "暂无区域 MSPT 数据")
            return

        # 排行榜里各世界的显示名
        WORLD_LABELS = {
            "world": "主世界",
            "world_nether": "地狱",
            "world_the_end": "末地",
        }
        WORLD_ORDER = ["world", "world_nether", "world_the_end"]

        def world_label(world: str) -> str:
            return WORLD_LABELS.get(world, world)

        # 按坐标把玩家归到所在区域（多边形点内判定），
        # 玩家只计入自己所在世界的区域。
        region_players: dict[str, list[str]] = {}
        for p in players:
            pos = p.get("position")
            name = p.get("name", "?")
            p_world = p.get("world")
            if not pos:
                continue
            x, z = pos.get("x"), pos.get("z")
            if x is None or z is None:
                continue
            for r in regions:
                if p_world and r.get("world") and r["world"] != p_world:
                    continue
                shape = r.get("shape", [])
                if shape and _point_in_polygon_2d(x, z, shape):
                    region_players.setdefault(r["id"], []).append(name)
                    break  # 一个玩家只归属一个区域

        def mspt_level(v: float) -> str:
            # 原来用绿/橙/红圆点区分档位，去掉 emoji 后改成文字，分级信息不丢
            if v <= 30:
                return "正常"
            if v <= 45:
                return "偏高"
            return "过高"

        # 按世界分组，各组内按 MSPT 从高到低排（最卡的排最前）
        by_world_regions: dict[str, list[dict]] = {}
        for r in regions:
            if r.get("mspt") is None:
                continue
            w = r.get("world", "world")
            by_world_regions.setdefault(w, []).append(r)
        for w in by_world_regions:
            by_world_regions[w].sort(key=lambda r: r.get("mspt") or 0, reverse=True)

        lines = ["## MSPT 排行榜\n"]
        total_shown = 0
        for w in WORLD_ORDER:
            world_regions = by_world_regions.get(w)
            if not world_regions:
                continue
            top = world_regions[:10]
            total_shown += len(top)
            lines.append(f"**{world_label(w)} 前 {len(top)} 个区域**")
            lines.append("")
            # 列顺序：把最需要横向对比的 MSPT 放最前，状态紧随其后。
            # 手机端 markdown 表格横向空间很窄，「区域」列（玩家名）最长，
            # 放最后可以让前几列在窄屏下不被截断。
            lines.append("| MSPT | 状态 | # | 区域 | TPS |")
            lines.append("|------|------|---|------|-----|")
            for i, r in enumerate(top, 1):
                mspt = r.get("mspt")
                tps = r.get("tps")
                mspt_str = f"{mspt:.1f}ms" if mspt is not None else "?"
                tps_str = f"{tps:.1f}" if tps is not None else "?"
                level = mspt_level(mspt) if mspt is not None else "未知"
                # 区域标签是 Folia 内部名（形如 Region@the_nether[-52084,-52084]），
                # 放在排行榜里太杂，改用该区域内的玩家名当标题。
                names = region_players.get(r["id"], [])
                if names:
                    title = "、".join(names[:3])
                    if len(names) > 3:
                        title += f" 等 {len(names)} 人"
                else:
                    title = "无人区域"
                lines.append(
                    f"| `{mspt_str}` | {level} | {i} | {title} | `{tps_str}` |"
                )
            lines.append("")

        if not total_shown:
            await self.send_group_message(group_id, "暂无区域 MSPT 数据")
            return

        # 原实现把同一链接输出两遍（markdown 链接 + 裸链接），群里显示重复；
        # 只保留 markdown 链接（QQ 客户端可点击）。
        lines.append("[查看全部排行榜](https://www.venusyu045.cn/miaomiao?tab=mspt)")

        msg = "\n".join(lines)
        msg = self._truncate_md(msg, 3000, is_table=True)
        await self._send_md(group_id, msg)

    # ── 访问令牌 ────────────────────────────────────────────────

    async def _ensure_token(self):
        """令牌为空或即将过期时重新获取。"""
        if self._token and time.time() < self._token_expires_at - 60:
            return
        resp = await self._client.post(
            "https://bots.qq.com/app/getAppAccessToken",
            json={"appId": self._app_id, "clientSecret": self._app_secret},
        )
        data = self._safe_json(resp)
        if resp.status_code != 200 or "access_token" not in data:
            raise RuntimeError(f"Token fetch failed: HTTP {resp.status_code} {resp.text[:300]}")
        self._token = data["access_token"]
        expires_in = data.get("expires_in", 7200)
        self._token_expires_at = time.time() + int(expires_in)

    @property
    def _headers(self) -> dict:
        return {
            "Authorization": f"QQBot {self._token}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _truncate_md(msg: str, limit: int, is_table: bool = False) -> str:
        r"""按 markdown 语法边界安全截断。

        原实现是 ``msg[:1800]`` 裸切：可能正好切在 "`name1` `na|me2`" 的中间，
        留下未闭合的反引号；``/mspt`` 截的是 markdown **表格**，切在半行处会留下
        残缺的 ``| 正常 | 3 | 玩家A | `12.3ms`` 行，整张表渲染崩坏。

        这里回退到最近的完整行边界；表格场景额外保证只保留完整的 ``| ... |`` 行，
        并修正未闭合的反引号。
        """
        if len(msg) <= limit:
            return msg
        cut = msg[:limit]

        if is_table:
            # 只保留到最后一个完整的表格行（以 | 结尾），避免半行残留
            lines = cut.split("\n")
            keep: list[str] = []
            for line in lines[:-1]:          # 最后一行可能被切一半，丢弃
                keep.append(line)
            if keep:
                cut = "\n".join(keep)
        elif "\n" in cut:
            # 普通文本：回退到最后一个完整行
            cut = cut[: cut.rfind("\n")]

        # 反引号必须成对，否则整段被当成 code span 导致后续排版错乱
        if cut.count("`") % 2:
            idx = cut.rfind("`")
            if idx > 0:
                cut = cut[:idx]

        return cut.rstrip() + "\n\n（列表过长，已截断）"

    @staticmethod
    def _safe_json(resp, default=None):
        """安全解析响应 JSON。

        原实现直接 `resp.json()`：QQ 网关返回 HTML 错误页（502/维护页）时
        会抛 JSONDecodeError，异常从 send_group_message 冒泡到 _ws_listen 的
        async for 体内 → **整条 WebSocket 指令通道断开重连**，期间所有群指令丢失。
        这里统一兜底，解析失败只记日志并返回默认值。
        """
        if default is None:
            default = {}
        try:
            return resp.json() if resp.text else default
        except Exception:
            logger.warning(
                "QQ 接口返回非 JSON 响应: HTTP {} body={}",
                getattr(resp, "status_code", "?"),
                (getattr(resp, "text", "") or "")[:200],
            )
            return default

    # ── 发送消息 ────────────────────────────────────────

    def _allow_send(self, group_openid: Optional[str] = None) -> bool:
        """滑动窗口限流检查：全局 55/60s，单群 18/60s；超限时丢弃并打印告警。"""
        now = time.monotonic()
        while self._send_times and now - self._send_times[0] > 60.0:
            self._send_times.popleft()
        if len(self._send_times) >= 55:
            return False
        if group_openid:
            q = self._group_send_times.setdefault(group_openid, deque())
            while q and now - q[0] > 60.0:
                q.popleft()
            if len(q) >= 18:
                return False
            q.append(now)
        self._send_times.append(now)
        return True

    async def send_group_message(
        self,
        group_openid: str,
        content: str,
        msg_type: int = 0,
        markdown: Optional[dict] = None,
        mention_openids: list[str] | None = None,
    ) -> dict:
        """向 QQ 群发送消息。

        参数：
            group_openid: QQ 平台分配的群 openid
            content: 消息正文
            msg_type: 0 为纯文本，2 为 markdown
            markdown: msg_type 为 2 时的 markdown 内容
            mention_openids: 有值时改用 markdown 包一层 <@!openid>，触发真正的 @提醒
        """
        if not self._allow_send(group_openid):
            logger.warning("QQ group send rate limit reached, drop message group={}", group_openid)
            return {}
        await self._ensure_token()
        async with self._rate_sem:
            if mention_openids:
                # QQ 官方接口里 msg_type=2 才是 markdown（不是 1）。
                # markdown 正文里的 <@!openid> 会触发真正的 @提醒。
                # 机器人没有 markdown 权限时，下面会回退成纯文本。
                mentions = "".join(f"<@!{oid}>" for oid in mention_openids)
                md_content = f"{mentions} {content}"
                payload = {
                    "msg_type": 2,
                    "content": "",
                    "markdown": {"content": md_content},
                }
            else:
                payload = {
                    "msg_type": msg_type,
                    "content": content,
                }
                if markdown and msg_type == 2:
                    payload["markdown"] = markdown
                    payload["content"] = ""

            resp = await self._client.post(
                f"{self._base}/v2/groups/{group_openid}/messages",
                headers=self._headers,
                json=payload,
            )
            data = self._safe_json(resp)
            if resp.status_code != 200:
                logger.warning(
                    "QQ send_group_message failed: HTTP {} body={} payload={}",
                    resp.status_code, resp.text[:300], payload,
                )
                # markdown 发送失败就回退成纯文本重试。
                #
                # ⚠️ 只有「格式/权限类」失败才值得回退。429 限流、401 鉴权失效、
                # 5xx 服务端故障，换成纯文本同样会失败 —— 原来对所有非 200 都重试，
                # 等于在限流时把请求量翻倍，越限越严重，甚至触发平台封禁。
                _no_fallback_status = {401, 403, 429, 500, 502, 503, 504}
                if mention_openids and resp.status_code not in _no_fallback_status:
                    mentions = "".join(f"<@!{oid}>" for oid in mention_openids)
                    text_payload = {
                        "msg_type": 0,
                        "content": f"{mentions} {content}",
                    }
                    resp2 = await self._client.post(
                        f"{self._base}/v2/groups/{group_openid}/messages",
                        headers=self._headers,
                        json=text_payload,
                    )
                    data = self._safe_json(resp2)
                    if resp2.status_code != 200:
                        logger.warning(
                            "QQ text fallback also failed: HTTP {} body={}",
                            resp2.status_code, resp2.text[:300],
                        )
                elif mention_openids:
                    logger.warning(
                        "QQ 群 {} 发送失败（HTTP {}），该状态码不回退重试以避免放大限流",
                        group_openid, resp.status_code,
                    )
            return data

    async def send_private_message(
        self,
        openid: str,
        content: str,
        msg_type: int = 0,
    ) -> dict:
        """向 QQ 用户发送私聊消息。"""
        if not self._allow_send(None):
            logger.warning("QQ private send rate limit reached, drop message user={}", openid)
            return {}
        await self._ensure_token()
        async with self._rate_sem:
            resp = await self._client.post(
                f"{self._base}/v2/users/{openid}/messages",
                headers=self._headers,
                json={"msg_type": msg_type, "content": content},
            )
            data = self._safe_json(resp)
            if resp.status_code != 200:
                logger.warning(
                    "QQ send_private_message failed: HTTP {} body={}",
                    resp.status_code, resp.text[:300],
                )
            return data

    async def list_groups(self) -> list[dict]:
        """获取机器人已加入的全部群。

        返回由 dict 组成的列表，字段包含 group_openid、group_name、member_count 等
        """
        await self._ensure_token()
        resp = await self._client.get(
            f"{self._base}/users/@me/groups",
            headers=self._headers,
        )
        data = self._safe_json(resp, default=[])
        return data if isinstance(data, list) else []

    async def list_group_members(self, group_openid: str) -> list[dict]:
        """获取某个群的全部成员。

        返回由 dict 组成的列表，字段包含 member_openid、nickname、role 等
        """
        await self._ensure_token()
        resp = await self._client.get(
            f"{self._base}/v2/groups/{group_openid}/members",
            headers=self._headers,
        )
        data = self._safe_json(resp, default=[])
        return data if isinstance(data, list) else []
