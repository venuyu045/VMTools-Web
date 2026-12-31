"""Authentication API routes."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_db, get_current_user
from vmtools_next.config import get_config
from vmtools_next.data.models.auth import OrganizationModel, UserModel
from vmtools_next.infra.logging import get_logger

logger = get_logger("auth")

# ── 登录限流（防暴力破解，M1） ──
_LOGIN_ATTEMPTS: dict[str, tuple[float, int]] = {}
_LOGIN_LIMIT = 5          # 窗口内最大失败尝试次数
_LOGIN_WINDOW = 60.0      # 窗口秒数


def _check_login_rate_limit(key: str) -> None:
    import time as _time
    now = _time.monotonic()
    # 防内存膨胀：字典超过上限时清理**已过期**的条目，而不是整体清空。
    #
    # ⚠️ 2026-10-20 审查修复（中等·限流可被一次性清零）：
    #   原实现 `_LOGIN_ATTEMPTS.clear()` 会把**全站所有账号**的失败计数一次归零。
    #   而 key 是 f"{game_id}|{ip}"，**每个新 key 都会插入一条记录**（无论成败），
    #   攻击者只要用 10001 个随机 game_id 各发 1 次请求，就能触发 clear() →
    #   目标账号的计数归零 → 继续爆破，且可无限重复（每轮仅 1 万次廉价请求）。
    #   修复：按时间窗口逐条淘汰过期项；若清理后仍超限（攻击者持续灌入新 key），
    #   则拒绝**新 key**（fail-closed），不再牺牲已有计数。
    if len(_LOGIN_ATTEMPTS) > 10000:
        for k, (ts, _cnt) in list(_LOGIN_ATTEMPTS.items()):
            if now - ts > _LOGIN_WINDOW:
                _LOGIN_ATTEMPTS.pop(k, None)
        if len(_LOGIN_ATTEMPTS) > 10000 and key not in _LOGIN_ATTEMPTS:
            raise HTTPException(429, "尝试过于频繁，请稍后再试")
    ts, cnt = _LOGIN_ATTEMPTS.get(key, (0.0, 0))
    if now - ts > _LOGIN_WINDOW:
        ts, cnt = now, 0
    if cnt >= _LOGIN_LIMIT:
        raise HTTPException(429, "尝试过于频繁，请稍后再试")
    _LOGIN_ATTEMPTS[key] = (ts, cnt + 1)


def _reset_login_rate_limit(key: str) -> None:
    _LOGIN_ATTEMPTS.pop(key, None)

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.get("/organizations")
def list_public_organizations(db: Session = Depends(get_db)):
    """公开轻量组织列表（注册页「绑定现有组织」下拉用）。

    只返回 id 与 name，绝不暴露 description / 成员列表等内部信息。
    """
    orgs = db.query(OrganizationModel).order_by(OrganizationModel.name.asc()).all()
    return [{"id": o.id, "name": o.name} for o in orgs]


class LoginRequest(BaseModel):
    game_id: str
    password: str


class LoginResponse(BaseModel):
    token: str
    user_id: str
    game_id: str
    role: str


class RegisterRequest(BaseModel):
    game_id: str
    password: str
    display_name: str = ""
    qq_ticket: str = ""  # QQ 互联认证后签发的一次性 ticket（注册必须携带）
    # R6：可选「绑定现有组织」——只写入 requested_organization_id（待管理员审核），
    # 绝不直接写入 organization_id（防越权）。
    organization_id: str | None = None


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


class QqTicketLoginRequest(BaseModel):
    qq_ticket: str


class QqBindRequest(BaseModel):
    """QQ 绑定已有账号：凭 QQ ticket + 已有账号的 game_id/password。"""
    game_id: str
    password: str
    qq_ticket: str


def _make_token(user: UserModel) -> str:
    config = get_config()
    # P2-21：主 token 从 24h 延长到 7 天——管理后台低频使用，7 天免登录
    # 大幅降低"操作到一半过期"概率；仍无 refresh_token（短期可接受，见审查报告）。
    return jwt.encode(
        {"sub": user.id, "exp": datetime.now(timezone.utc) + timedelta(days=7)},
        config.server.secret_key,
        algorithm=config.server.jwt_algorithm,
    )


def _password_bytes_too_long(password: str) -> bool:
    """bcrypt 5.x 对超过 72 字节口令抛 ValueError（4.x 静默截断），统一提前拦截。"""
    return len(str(password or "").encode("utf-8")) > 72


def _bcrypt_verify(password: str, password_hash: str) -> bool:
    if _password_bytes_too_long(password):
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def _bcrypt_hash(password: str) -> str:
    if _password_bytes_too_long(password):
        raise HTTPException(400, "密码 UTF-8 字节长度不能超过 72")
    try:
        return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, "密码格式不合法") from exc


@router.get("/viewer-token")
def get_viewer_token(user=Depends(get_current_user)):
    """签发 viewer 专用短时效 JWT（aud=viewer，10 分钟）。

    供 MF 状态页「视奸→」内嵌 iframe 使用：iframe 加载 /viewer/?t=<token>
    （OpenResty 反代到 prismarine-viewer），viewer 服务（mineflayer-bots/viewer.js）
    用同一 secret_key 校验并种 HttpOnly cookie，此后 iframe 内静态资源与
    socket.io 连接自动携带 cookie，未登录用户无法打开预览/连接世界数据流。
    """
    config = get_config()
    from vmtools_next.core.mcc_security import derive_viewer_secret
    # viewer 专用派生密钥：与主登录 JWT 密钥隔离，bot 子进程无法据此伪造管理员 Token
    token = jwt.encode(
        {
            "sub": user.id,
            "aud": "viewer",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=10),
        },
        derive_viewer_secret(),
        algorithm=config.server.jwt_algorithm,
    )
    return {"token": token, "expires_in": 600}


@router.post("/login", response_model=LoginResponse)
def login(data: LoginRequest, request: Request, db: Session = Depends(get_db)):
    """Login with game_id and password."""
    client_ip = request.client.host if request.client else "unknown"
    rate_key = f"{data.game_id.lower()}|{client_ip}"
    _check_login_rate_limit(rate_key)

    user = db.query(UserModel).filter(UserModel.game_id == data.game_id).first()
    if not user:
        raise HTTPException(401, "Invalid credentials")

    if not _bcrypt_verify(data.password, user.password_hash):
        raise HTTPException(401, "Invalid credentials")

    if user.status != "approved":
        raise HTTPException(403, "User not approved")

    _reset_login_rate_limit(rate_key)
    # 记录上次上线时间（成员管理「上次上线」列）
    user.last_seen_at = datetime.now(timezone.utc)
    db.commit()
    return LoginResponse(token=_make_token(user), user_id=user.id, game_id=user.game_id, role=user.role)


@router.post("/register")
def register(data: RegisterRequest, db: Session = Depends(get_db)):
    """注册新账号——必须经过 QQ 互联认证（qq_ticket）。

    认证通过后直接创建账号：status=approved（无需管理员审核）、role=user（用户权限组）。
    一个 QQ（openid）只能注册一个账号；Game ID 也全局唯一。
    """
    # 1) QQ 认证校验
    from vmtools_next.core.qq_oauth import consume_ticket, is_configured
    if not is_configured():
        raise HTTPException(503, "QQ 互联未配置，暂不支持注册")
    if not data.qq_ticket:
        raise HTTPException(400, "请先使用 QQ 认证")
    qq_info = consume_ticket(data.qq_ticket)
    if not qq_info:
        raise HTTPException(400, "QQ 认证已过期，请重新发起 QQ 登录")

    openid = qq_info["openid"]
    # 1.5) 入参校验（与 change-password 口径一致，M8）
    if len(data.password) < 6:
        raise HTTPException(400, "密码长度不能少于 6 位")
    gid = (data.game_id or "").strip()
    if not gid or len(gid) > 32 or any(c in gid for c in " \t\r\n"):
        raise HTTPException(400, "Game ID 格式不合法")
    # 2) 唯一性校验（用 strip 后的 gid，避免「带空格/不带空格」两个账号并存，审查 M2）
    if db.query(UserModel).filter(UserModel.game_id == gid).first():
        raise HTTPException(400, "Game ID already registered")
    if db.query(UserModel).filter(UserModel.qq_openid == openid).first():
        raise HTTPException(400, "该 QQ 已注册过账号（一个 QQ 只能注册一个账号）")

    # 2.5) R6：可选「绑定现有组织」——校验存在性，只记录申请（requested_organization_id）。
    #      严禁直接写入 organization_id：必须等 site_admin 在成员管理里显式 org_action=approve。
    requested_org_id = (data.organization_id or "").strip()
    if requested_org_id:
        if not db.query(OrganizationModel).filter(OrganizationModel.id == requested_org_id).first():
            raise HTTPException(400, "所选组织不存在")

    # 3) 创建账号：approved + user（game_id 存 strip 后的规范值）
    password_hash = _bcrypt_hash(data.password)
    user = UserModel(
        id=str(uuid.uuid4()),
        game_id=gid,
        password_hash=password_hash,
        display_name=data.display_name or qq_info.get("nickname") or gid,
        role="user",
        status="approved",
        approved_at=datetime.now(timezone.utc),
        qq_openid=openid,
        qq_nickname=qq_info.get("nickname") or "",
        requested_organization_id=requested_org_id or None,
    )
    db.add(user)
    db.commit()

    return {
        "status": "approved",
        "message": "注册成功",
        "token": _make_token(user),
        "requested_organization_id": user.requested_organization_id,
    }


@router.get("/qq/login")
def qq_login():
    """返回 QQ 互联授权跳转 URL（前端整页跳转）。"""
    from vmtools_next.core.qq_oauth import get_authorize_url, is_configured
    if not is_configured():
        raise HTTPException(503, "QQ 互联未配置，暂不支持 QQ 登录")
    return {"auth_url": get_authorize_url()}


@router.get("/qq/callback")
async def qq_callback(code: str = "", state: str = ""):
    """QQ 授权回调：换 openid → 签发一次性 ticket → 302 到前端。

    - 已注册用户：前端凭 ticket 调 /api/auth/qq/ticket-login 直接登录
    - 未注册用户：前端跳注册页预填 QQ 信息并完成注册
    """
    from vmtools_next.core.qq_oauth import (
        QqOAuthError, create_ticket, exchange_code, get_user_info, is_configured,
    )
    if not is_configured():
        raise HTTPException(503, "QQ 互联未配置")
    if not code or not state:
        raise HTTPException(400, "QQ 回调参数缺失")

    try:
        access_token, openid = await exchange_code(code, state)
        info = await get_user_info(access_token, openid)
        ticket = create_ticket(openid, info.get("nickname", ""), info.get("avatar", ""))
        return RedirectResponse(url=f"/login?qq_ticket={ticket}", status_code=302)
    except QqOAuthError as exc:
        raise HTTPException(400, str(exc))
    except Exception:
        logger.exception("QQ 认证回调失败")
        raise HTTPException(500, "QQ 认证失败，请稍后再试")


@router.post("/qq/ticket-login")
def qq_ticket_login(data: QqTicketLoginRequest, db: Session = Depends(get_db)):
    """凭 QQ ticket 登录：已注册 → 返回 token；未注册 → need_register=true。"""
    from vmtools_next.core.qq_oauth import consume_ticket
    qq_info = consume_ticket(data.qq_ticket)
    if not qq_info:
        raise HTTPException(400, "QQ 认证已过期，请重新发起 QQ 登录")

    user = db.query(UserModel).filter(UserModel.qq_openid == qq_info["openid"]).first()
    if user:
        if user.status != "approved":
            raise HTTPException(403, "User not approved")
        user.last_seen_at = datetime.now(timezone.utc)
        db.commit()
        return {
            "need_register": False,
            "token": _make_token(user),
            "user_id": user.id,
            "game_id": user.game_id,
            "role": user.role,
            "nickname": qq_info.get("nickname", ""),
        }
    return {
        "need_register": True,
        "nickname": qq_info.get("nickname", ""),
        "avatar": qq_info.get("avatar", ""),
    }


@router.post("/qq/bind")
def qq_bind(data: QqBindRequest, request: Request, db: Session = Depends(get_db)):
    """把已认证的 QQ（openid）绑定到已有账号。

    校验已有账号的 game_id/password 后写入 qq_openid（一 QQ 一账号，QQ 已绑定其他
    账号或该账号已绑定其他 QQ 均拒绝），绑定成功即返回登录 token。

    ⚠️ 2026-10-20 审查修复（中等·口令爆破 → 直接接管账号）：
      本接口用「game_id + password」校验并**成功即返回 7 天 JWT**，本质是第二个
      登录入口，但原先**完全没有限流**（/login 有 5 次/60 秒）。而 qq ticket 在
      600 秒 TTL 内可重复消费（qq_oauth.consume_ticket 不做 pop，为多步流程设计）。
      攻击链：攻击者用自己的 QQ 走一次 OAuth 拿 ticket → 在 TTL 内对任意已知
      game_id（登录页/成员列表可见）无限次尝试本接口 → 命中即拿到该账号 token，
      并把攻击者 QQ 绑定上去（持久化接管）；目标可以是 site_admin。
      修复：与 /login 共用同一套限流计数（同一 key 口径），失败不重置计数。
    """
    client_ip = request.client.host if request.client else "unknown"
    rate_key = f"{data.game_id.lower()}|{client_ip}"
    _check_login_rate_limit(rate_key)

    from vmtools_next.core.qq_oauth import consume_ticket
    qq_info = consume_ticket(data.qq_ticket)
    if not qq_info:
        raise HTTPException(400, "QQ 认证已过期，请重新发起 QQ 登录")
    openid = qq_info["openid"]

    user = db.query(UserModel).filter(UserModel.game_id == data.game_id).first()
    if not user or not _bcrypt_verify(data.password, user.password_hash):
        raise HTTPException(401, "Invalid credentials")
    if user.status != "approved":
        raise HTTPException(403, "User not approved")

    # 该 QQ 是否已绑定其他账号（一 QQ 一账号）
    existing = db.query(UserModel).filter(UserModel.qq_openid == openid).first()
    if existing and existing.id != user.id:
        raise HTTPException(400, "该 QQ 已绑定其他账号（一个 QQ 只能绑定一个账号），请直接用 QQ 登录")
    if user.qq_openid and user.qq_openid != openid:
        raise HTTPException(400, "该账号已绑定其他 QQ，如需换绑请联系管理员")

    user.qq_openid = openid
    user.qq_nickname = qq_info.get("nickname") or user.qq_nickname or ""
    user.last_seen_at = datetime.now(timezone.utc)
    db.commit()
    # 成功后才清零失败计数（与 /login 口径一致）
    _reset_login_rate_limit(rate_key)
    return LoginResponse(token=_make_token(user), user_id=user.id, game_id=user.game_id, role=user.role)


@router.get("/me")
def get_me(user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Get current user info；同时记录本次访问（上次上线时间 = 最近一次访问网页时间）。"""
    user.last_seen_at = datetime.now(timezone.utc)
    db.commit()
    return {
        "id": user.id,
        "game_id": user.game_id,
        "display_name": user.display_name,
        "role": user.role,
        "status": user.status,
        "organization_id": user.organization_id,
        "last_seen_at": user.last_seen_at,
    }


@router.post("/change-password")
def change_password(
    data: ChangePasswordRequest,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Change the current user's password (requires old password)."""
    if not data.old_password or not data.new_password:
        raise HTTPException(400, "旧密码与新密码不能为空")

    if not _bcrypt_verify(data.old_password, user.password_hash):
        raise HTTPException(401, "旧密码不正确")

    if len(data.new_password) < 6:
        raise HTTPException(400, "新密码长度不能少于 6 位")

    user.password_hash = _bcrypt_hash(data.new_password)
    db.commit()
    return {"status": "ok", "message": "密码修改成功"}
