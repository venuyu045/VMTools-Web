"""标点中继 API（VMPing Fabric 客户端 mod）。

接口分组
--------
认证（匿名）::

    POST /api/ping/auth/challenge          申请一次性 serverId（TTL 120s，绑定来源 IP）
    POST /api/ping/auth/verify             反查 hasJoined 后签发 token（有效期 24h）

mod（``Authorization: Bearer <token>``，token ``aud`` ∈ ``{ping, fashion}``）::

    POST /api/ping/rooms/{roomId}/pings    发送标点（201）
    GET  /api/ping/rooms/{roomId}/pings    长轮询拉取（200，最多等 25s）

鉴权
----
复用 ``core/fashion_auth.py`` 的 serverId 挑战表与 hasJoined 校验（**不复制**那套
逻辑）。token 的 ``sub`` 就是 ``mcUuid``：中继本身是纯内存的，不需要身份表。
（2026-12-28 起为「同前缀合作房间」成员守卫加了 ``Depends(get_db)``：room_id 在
``coop_rooms`` 表里时必须校验成员身份；不在表里的旧公开房仍按原行为放行。）

受众（``aud``）策略（v1.2，2026-11-03）
---------------------------------------
- **业务路由**（``/rooms/{roomId}/pings``）接受 ``aud="ping"`` **与** ``aud="fashion"``：
  VMFashion 2.0 合订版把标点功能并入时装 mod 后，客户端复用时装认证拿到的
  fashion token 调这里，不再走 ping 自己的 challenge/verify。
- **认证接口**（``/auth/challenge``、``/auth/verify``）**不变**，仍签发 ``aud="ping"``
  的 token —— 独立 VMPing 0.1.0 客户端照原样认证、发标点，不受影响。
- **时装路由**仍然只接受 ``aud="fashion"``：ping token 调时装接口依旧 401。
- ``serverId`` 仍记录用途，不能跨用途消费（ping 的 serverId 换不到 fashion token）。

容量（默认值，``VMT_PING__*`` 可覆盖，详见 ``docs/ping-api.md``）
--------------------------------------------------------------
每房间存活标点 200 ｜ 标点 TTL 20s ｜ 房间空闲回收 60s ｜ 全局房间 1000 ｜
每房间长轮询等待者 64（超出**立即返回 200 空数组**）｜ 全局长轮询并发 5000
（超出 503 ``server_busy``）｜ 每玩家 5 条 / 3s ｜ 认证 challenge 每 IP 20 次 / 60s。

房间被回收后**重建时 ``seq`` 从 0/1 重新开始**（不是全局单调）：客户端用
``seq < 本地 lastSeq`` 判定「房间被回收」，重置游标并清空他人标点。

错误体
------
统一 ``{"detail": {"code": "...", "message": "..."}}``；429 / 503 额外带 ``Retry-After``（秒）。
业务路由严格用协议 §1 的 code（``unauthorized`` / ``bad_token`` / ``rate_limited`` /
``room_full`` / ``bad_request`` / ``server_error``），外加 v1 实现补充的
``server_busy``（503，全局长轮询并发打满）；认证接口沿用 ``fashion_auth`` 的细分 code
（``challenge_expired`` / ``not_joined`` / ``uuid_mismatch`` …），客户端按 HTTP 状态码
降级即可。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from loguru import logger
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_db
from vmtools_next.api.schemas.ping import (
    ChallengeRequest,
    ChallengeResponse,
    EmoteBatchResponse,
    EmoteOut,
    EmoteSendRequest,
    EmoteSendResponse,
    PingBatchResponse,
    PingOut,
    PingSendRequest,
    PingSendResponse,
    PlayerRef,
    VerifyRequest,
    VerifyResponse,
)
from vmtools_next.core import emote_relay as emote_core
from vmtools_next.core import ping_relay as relay_core
from vmtools_next.core.coop_room_access import ensure_coop_room_access
from vmtools_next.core.fashion_auth import (
    AUDIENCE_FASHION,
    AUDIENCE_PING,
    FashionAuthError,
    consume_challenge,
    create_challenge,
    decode_token_any,
    issue_token,
    verify_with_session_server,
)

router = APIRouter(prefix="/api/ping", tags=["ping"])
_bearer = HTTPBearer(auto_error=False)

#: ``/auth/challenge`` + ``/auth/verify`` 签发（并消费 serverId）的用途。**保持不变**：
#: 独立 VMPing 0.1.0 客户端仍拿 ``aud="ping"`` 的 token。
TOKEN_AUDIENCE = AUDIENCE_PING

#: 业务路由（``/rooms/{roomId}/pings``）接受的 token 受众，按尝试顺序：
#: ``ping`` = 独立 VMPing；``fashion`` = VMFashion 2.0 合订版复用时装 token。
TOKEN_AUDIENCES = (AUDIENCE_PING, AUDIENCE_FASHION)


# ── 统一错误体 ──────────────────────────────────────────────────────────

def _error(
    code: str,
    message: str,
    status_code: int = 400,
    retry_after: Optional[int] = None,
) -> HTTPException:
    """构造 ``{"detail": {"code", "message"}}`` 形式的 HTTPException。

    ``headers`` 用属性赋值而不是构造参数：离线 stub 环境（``tests/_stub_env.py``）
    的 ``HTTPException`` 不接受 ``headers``，而真 FastAPI 的 ``HTTPException.headers``
    本来就是个普通属性（Starlette 渲染响应时读它），两种环境都能工作。
    """
    exc = HTTPException(status_code=status_code, detail={"code": code, "message": message})
    if retry_after is not None:
        try:
            exc.headers = {"Retry-After": str(max(1, int(retry_after)))}
        except Exception:  # pragma: no cover - 只可能出现在极端替身
            pass
    return exc


def _relay_error(exc: relay_core.PingRelayError) -> HTTPException:
    """中继业务错误 → HTTP（429 带 Retry-After）。"""
    return _error(exc.code, exc.message, exc.status_code, retry_after=exc.retry_after)


def _fashion_error(exc: FashionAuthError) -> HTTPException:
    """认证错误 → HTTP（沿用 fashion_auth 的细分 code，便于客户端/运维定位）。"""
    return _error(exc.code, exc.message, exc.status_code)


# ── 配置 / 中继实例 ────────────────────────────────────────────────────

def _ping_config() -> relay_core.PingConfig:
    """读 ``config.PingSettings``；读不到（离线测试 / 配置损坏）退化为内置默认值。"""
    settings = None
    try:
        from vmtools_next.config import get_config

        settings = getattr(get_config(), "ping", None)
    except Exception as exc:  # pragma: no cover - 仅异常路径
        logger.warning("ping: 读取配置失败，使用默认值：{}", exc)
    return relay_core.PingConfig.from_settings(settings)


_relay: Optional[relay_core.PingRelay] = None
_emote_relay: Optional[emote_core.EmoteRelay] = None
_challenge_limiter: Optional[relay_core.SlidingWindowLimiter] = None
_state_lock = threading.Lock()


def get_relay() -> relay_core.PingRelay:
    """进程内单例中继（首次调用时按配置构造）。

    ⚠️ 纯内存、单进程：多 worker 部署时同一房间的玩家会落到不同进程，互相收不到
    标点（见 ``docs/后端实现.md``）。改配置需要重启进程。
    """
    global _relay
    if _relay is None:
        with _state_lock:
            if _relay is None:
                _relay = relay_core.PingRelay(_ping_config())
    return _relay


def set_relay(relay: Optional[relay_core.PingRelay]) -> None:
    """替换中继实例（单测注入假时钟 / 小容量；传 None = 下次按配置重建）。"""
    global _relay
    with _state_lock:
        _relay = relay


def get_emote_relay() -> emote_core.EmoteRelay:
    """进程内单例表情中继（与标点共用单进程内存模型）。"""
    global _emote_relay
    if _emote_relay is None:
        with _state_lock:
            if _emote_relay is None:
                _emote_relay = emote_core.EmoteRelay()
    return _emote_relay


def set_emote_relay(relay: Optional[emote_core.EmoteRelay]) -> None:
    """替换表情中继实例（单测用）。"""
    global _emote_relay
    with _state_lock:
        _emote_relay = relay


def get_challenge_limiter() -> relay_core.SlidingWindowLimiter:
    """challenge 限流器（防刷爆共用的挑战表；每 IP 20 次 / 60s）。"""
    global _challenge_limiter
    if _challenge_limiter is None:
        with _state_lock:
            if _challenge_limiter is None:
                cfg = _ping_config()
                _challenge_limiter = relay_core.SlidingWindowLimiter(
                    cfg.challenge_rate_limit, cfg.challenge_rate_window_seconds
                )
    return _challenge_limiter


def reset_state() -> None:
    """清空进程内状态（单测用；生产不要调用）。"""
    global _relay, _emote_relay, _challenge_limiter
    with _state_lock:
        _relay = None
        _emote_relay = None
        _challenge_limiter = None


# ── 鉴权依赖 ────────────────────────────────────────────────────────────

@dataclass
class PingPrincipal:
    """调用者身份：直接来自 token 的 claims（``aud`` 为 ``ping`` 或 ``fashion``）。"""

    mc_uuid: str
    mc_name: str = ""


def get_ping_principal(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> PingPrincipal:
    """校验 ``Authorization: Bearer <token>``（``aud`` ∈ ``{ping, fashion}``）。

    两种受众都接受：独立 VMPing 用 ``aud="ping"``，VMFashion 2.0 合订版复用
    ``aud="fashion"``（见 :data:`TOKEN_AUDIENCES`）。签名错 / 过期 / 受众都不匹配
    一律 ``bad_token``（401，客户端重新认证一次）；只有服务端自己没配好 JWT 密钥
    才回 ``server_error``（500）—— 多受众尝试**不得**吞掉 ``server_misconfigured``。
    """
    token = getattr(credentials, "credentials", "") if credentials is not None else ""
    if not token:
        raise _error("unauthorized", "缺少 Authorization: Bearer token", 401)
    try:
        claims = decode_token_any(token, audiences=TOKEN_AUDIENCES)
    except FashionAuthError as exc:
        if exc.code == "server_misconfigured":
            raise _error("server_error", "服务端未配置 JWT 签名密钥", 500)
        # 签名错 / 过期 / 受众不在 {ping, fashion} 内一律 bad_token：客户端重新认证一次
        raise _error("bad_token", "token 无效或已过期，请重新认证", 401)
    try:
        mc_uuid = relay_core.normalize_uuid(claims.get("mcUuid"))
    except relay_core.PingRelayError:
        raise _error("bad_token", "token 缺少有效的 mcUuid", 401)
    return PingPrincipal(
        mc_uuid=mc_uuid, mc_name=str(claims.get("mcName") or "").strip()[:32]
    )


# ── 认证：challenge / verify ────────────────────────────────────────────

def _client_ip(request: Request) -> str:
    client = getattr(request, "client", None)
    return str(getattr(client, "host", "") or "")


def _check_challenge_rate(source_ip: str) -> None:
    try:
        get_challenge_limiter().check(
            source_ip or "unknown", message="认证请求过于频繁，请稍后再试"
        )
    except relay_core.PingRelayError as exc:
        raise _relay_error(exc)


@router.post("/auth/challenge", response_model=ChallengeResponse)
def auth_challenge(body: ChallengeRequest, request: Request) -> ChallengeResponse:
    """生成一次性 serverId（TTL 120s，绑定来源 IP）。

    挑战表与 VMFashion **共用**（同一个 ``core.fashion_auth``），只是用途标记为
    ``ping`` —— 这个 serverId 只能在本组 ``/verify`` 消费。
    """
    source_ip = _client_ip(request)
    _check_challenge_rate(source_ip)
    try:
        challenge = create_challenge(
            body.mc_uuid,
            body.mc_name,
            body.auth_server,
            source_ip=source_ip,
            audience=TOKEN_AUDIENCE,
        )
    except FashionAuthError as exc:
        raise _fashion_error(exc)
    return ChallengeResponse(
        server_id=challenge.server_id,
        expires_in=challenge.ttl_remaining,
        auth_type=challenge.auth_type,
    )


@router.post("/auth/verify", response_model=VerifyResponse)
async def auth_verify(body: VerifyRequest, request: Request) -> VerifyResponse:
    """消费 serverId → 反查会话服务器 hasJoined → 签发 ``aud="ping"`` 的 token。"""
    source_ip = _client_ip(request)
    try:
        challenge = consume_challenge(
            body.server_id,
            body.mc_uuid,
            body.mc_name,
            source_ip=source_ip,
            audience=TOKEN_AUDIENCE,
        )
        info = await verify_with_session_server(challenge)
        token, ttl = issue_token(
            info["mc_uuid"],
            mc_uuid=info["mc_uuid"],
            mc_name=info["mc_name"],
            audience=TOKEN_AUDIENCE,
            ttl_seconds=_ping_config().token_ttl_seconds,
        )
    except FashionAuthError as exc:
        logger.warning(
            "ping verify failed uuid={} code={}",
            getattr(body, "mc_uuid", "?"),
            getattr(exc, "code", "?"),
        )
        raise _fashion_error(exc)

    logger.info(
        "ping verify ok uuid={} name={} type={}",
        info["mc_uuid"], info["mc_name"], info["auth_type"],
    )
    return VerifyResponse(
        token=token,
        expires_at=int(time.time() * 1000) + ttl * 1000,
        mc_uuid=info["mc_uuid"],
        mc_name=info["mc_name"],
        auth_type=info["auth_type"],
    )


# ── 标点：发送 / 长轮询 ────────────────────────────────────────────────

def _to_ping_out(ping: relay_core.Ping) -> PingOut:
    """中继实体 → 协议 §5 的响应模型（字段名与协议一一对应）。"""
    return PingOut(
        seq=ping.seq,
        id=ping.id,
        player=PlayerRef(uuid=ping.player_uuid, name=ping.player_name),
        dimension=ping.dimension,
        x=ping.x,
        y=ping.y,
        z=ping.z,
        kind=ping.kind,
        target_uuid=ping.target_uuid,
        target_name=ping.target_name,
        server_time=ping.server_time,
        expires_at=ping.expires_at,
    )


@router.post("/rooms/{room_id}/pings", response_model=PingSendResponse, status_code=201)
async def send_ping(
    room_id: str,
    body: PingSendRequest,
    principal: PingPrincipal = Depends(get_ping_principal),
    version: Optional[str] = Header(default=None, alias="X-VMPing-Version"),
    db: Session = Depends(get_db),
) -> PingSendResponse:
    """发送一条标点（201）。

    校验：坐标有限且在 ``|x|,|z| ≤ 3e7``、``|y| ≤ 2048`` 内；``kind`` 白名单；
    ``dimension`` ≤128 字符；``targetName`` ≤64 字符；``targetUuid`` 合法 UUID。
    限流（每玩家 5 条 / 3s）与房间容量（200）由中继核心判定。
    """
    # 同前缀边界：已存在的 coop_room（密码房）必须校验成员身份；旧公开房原行为
    ensure_coop_room_access(db, room_id, principal.mc_uuid)
    try:
        ping = get_relay().publish(
            room_id=room_id,
            player_uuid=principal.mc_uuid,
            player_name=principal.mc_name,
            dimension=body.dimension,
            x=body.x,
            y=body.y,
            z=body.z,
            kind=body.kind,
            target_uuid=body.target_uuid,
            target_name=body.target_name,
            client_time=body.client_time,
        )
    except relay_core.PingRelayError as exc:
        raise _relay_error(exc)
    if version or body.client_time is not None:
        # 协议 §1：版本头只记日志，不做强校验；clientTime 同样只做诊断
        # 注意：loguru 用 str.format 风格，占位符数量必须和实参一致（少一个就是 IndexError → 500）
        logger.debug(
            "ping publish version={} clientTime={} room={} seq={} player={}",
            version or "-", body.client_time, room_id, ping.seq, ping.player_name,
        )
    return PingSendResponse(
        id=ping.id,
        seq=ping.seq,
        server_time=ping.server_time,
        expires_at=ping.expires_at,
    )


@router.get("/rooms/{room_id}/pings", response_model=PingBatchResponse)
async def fetch_pings(
    room_id: str,
    since: Optional[int] = Query(default=None, alias="since"),
    timeout: Optional[float] = Query(default=None, alias="timeout"),
    dimension: Optional[str] = Query(default=None, alias="dimension"),
    principal: PingPrincipal = Depends(get_ping_principal),
    db: Session = Depends(get_db),
) -> PingBatchResponse:
    """长轮询拉取标点（200）。

    - ``since``：只返回 ``seq > since`` 的存活标点；缺省 0（重连补齐拿全部）
    - ``timeout``：最多等多少秒；缺省 20，上限 25，0 = 立即返回
    - ``dimension``：可选，按维度过滤（不同维度共用房间）
    - 返回的 ``seq`` 是房间当前最大序号，客户端下次用它做 ``since``
    """
    ensure_coop_room_access(db, room_id, principal.mc_uuid)
    # 长轮询最长 25s：守卫查库后立即归还连接，避免 15 个并发等待者打满连接池
    if hasattr(db, "close"):
        db.close()
    try:
        batch = await get_relay().wait_for_pings(
            room_id,
            since if since is not None else 0,
            timeout,
            dimension,
        )
    except relay_core.PingRelayError as exc:
        raise _relay_error(exc)
    return PingBatchResponse(
        seq=batch.seq,
        server_time=batch.server_time,
        pings=[_to_ping_out(ping) for ping in batch.pings],
    )


# ── 头顶表情：发送 / 长轮询 ────────────────────────────────────────────

def _to_emote_out(emote: emote_core.Emote) -> EmoteOut:
    return EmoteOut(
        seq=emote.seq,
        id=emote.id,
        player=PlayerRef(uuid=emote.player_uuid, name=emote.player_name),
        dimension=emote.dimension,
        emote_id=emote.emote_id,
        duration_ms=emote.duration_ms,
        server_time=emote.server_time,
        expires_at=emote.expires_at,
    )


@router.post("/rooms/{room_id}/emotes", response_model=EmoteSendResponse, status_code=201)
async def send_emote(
    room_id: str,
    body: EmoteSendRequest,
    principal: PingPrincipal = Depends(get_ping_principal),
    db: Session = Depends(get_db),
) -> EmoteSendResponse:
    """发送一条头顶表情（201），复用标点房间与 token 鉴权（aud ∈ {ping, fashion}）。"""
    ensure_coop_room_access(db, room_id, principal.mc_uuid)
    try:
        emote = get_emote_relay().publish(
            room_id=room_id,
            player_uuid=principal.mc_uuid,
            player_name=principal.mc_name,
            dimension=body.dimension,
            emote_id=body.emote_id,
            duration_ms=body.duration_ms,
            client_time=body.client_time,
        )
    except relay_core.PingRelayError as exc:
        raise _relay_error(exc)
    return EmoteSendResponse(
        id=emote.id,
        seq=emote.seq,
        server_time=emote.server_time,
        expires_at=emote.expires_at,
    )


@router.get("/rooms/{room_id}/emotes", response_model=EmoteBatchResponse)
async def fetch_emotes(
    room_id: str,
    since: Optional[int] = Query(default=None, alias="since"),
    timeout: Optional[float] = Query(default=None, alias="timeout"),
    dimension: Optional[str] = Query(default=None, alias="dimension"),
    principal: PingPrincipal = Depends(get_ping_principal),
    db: Session = Depends(get_db),
) -> EmoteBatchResponse:
    """长轮询拉取同房间头顶表情（200）。"""
    ensure_coop_room_access(db, room_id, principal.mc_uuid)
    # 同上：表情长轮询等待期间不得占用数据库连接
    if hasattr(db, "close"):
        db.close()
    try:
        batch = await get_emote_relay().wait_for_emotes(
            room_id,
            since if since is not None else 0,
            timeout,
            dimension,
        )
    except relay_core.PingRelayError as exc:
        raise _relay_error(exc)
    return EmoteBatchResponse(
        seq=batch.seq,
        server_time=batch.server_time,
        emotes=[_to_emote_out(e) for e in batch.emotes],
    )
