"""Security helpers for MCC remote management."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from typing import Any

SENSITIVE_KEY_RE = re.compile(
    r"(password|passwd|pwd|token|secret|access[_-]?token|refresh[_-]?token|client[_-]?secret|session)",
    re.IGNORECASE,
)

SECRET_VALUE_RE = re.compile(
    r"(?im)^([\w.\-]*(?:password|passwd|pwd|token|secret|access_token|refresh_token|client_secret)[\w.\-]*\s*[:=]\s*)(.*)$"
)

# ⚠️ 2026-10-20 审查修复（中等·脱敏覆盖不全）：
#   SECRET_VALUE_RE 只匹配「行首 key: value / key=value」，以下真实场景全部漏网：
#     · `Password: xxx`（空格分隔，非冒号等号）—— MCC/服务端常见输出
#     · `> say login MyPass123`（终端回显，口令在命令参数里）
#     · `https://host/api?token=abc&x=1`（URL 内嵌 token）
#   新增两条正则，与 SECRET_VALUE_RE 一起在 mask_text 里依次应用。
SECRET_SPACE_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key|access[_-]?token)\b"
    r"(\s*(?:[:=]|is)\s+)(\S{3,})"
)
SECRET_URL_PARAM_RE = re.compile(
    r"(?i)([?&](?:token|access_token|refresh_token|key|secret|api[_-]?key|password)=)([^&\s#]+)"
)
# JSON 字段：{"password":"hunter2"} / "token": "abc"
SECRET_JSON_RE = re.compile(
    r'(?i)("(?:password|passwd|pwd|token|secret|api[_-]?key|access[_-]?token|refresh[_-]?token)"\s*:\s*")([^"]+)(")'
)
# 行中/无空白 key=value（日志常见：token=abc123、Login failed: password=abc）
SECRET_ANY_KV_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key|access[_-]?token|refresh[_-]?token)\b"
    r"(\s*[:=]\s*)([^\s,;\"']+)"
)
# 游戏内登录/注册指令：login <password> / /register <password>
SECRET_LOGIN_RE = re.compile(
    r"(?im)(^|[>\s/])(login|register|changepassword)\s+([^\s:]+)"
)
# Authorization: Bearer/Basic <token>
SECRET_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+([A-Za-z0-9._~+/=-]{6,})")

# 子进程环境变量中不应继承的敏感名称（后端自身机密）
_CHILD_ENV_SENSITIVE_RE = re.compile(
    r"(SECRET|PASSWORD|PASSWD|TOKEN|DATABASE_URL|API_KEY|ACCESS_KEY|PRIVATE_KEY|SIGNING_KEY|CREDENTIAL)",
    re.IGNORECASE,
)


def sanitized_child_env() -> dict[str, str]:
    """复制父进程环境并剔除后端机密，供 bot 子进程继承。

    子进程（MCC/Node/Rust）不需要 JWT 签名密钥、数据库 DSN、管理员口令等；
    通过 /proc/<pid>/environ 或调试输出泄露会导致后台被接管。
    """
    return {k: v for k, v in os.environ.items() if not _CHILD_ENV_SENSITIVE_RE.search(k)}


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def mask_secret(value: str, keep: int = 3) -> str:
    if not value:
        return ""
    if len(value) <= keep * 2:
        return "******"
    return f"{value[:keep]}******{value[-keep:]}"


def protect_secret(value: str | None) -> str | None:
    """对敏感值做认证加密（v2: AES 不可用时使用 HMAC-SHA256 密钥流 + Encrypt-then-MAC）。

    旧格式 v1 仅做 HMAC 校验 + base64（payload 为可逆明文），已废弃不再写出；
    reveal_secret 仍兼容读取历史 v1 数据。
    """
    if not value:
        return None
    from vmtools_next.config import get_config

    master = get_config().server.secret_key.encode("utf-8")
    key = hmac.new(master, b"vmtools:secret-protect:v2", hashlib.sha256).digest()
    nonce = secrets.token_bytes(16)
    payload = value.encode("utf-8")
    stream = _keystream_xor(key, nonce, payload)
    tag = hmac.new(key, b"mac" + nonce + stream, hashlib.sha256).digest()
    return "v2:" + base64.urlsafe_b64encode(nonce + tag + stream).decode("ascii")


def _keystream_xor(key: bytes, nonce: bytes, payload: bytes) -> bytes:
    """HMAC-SHA256 计数器模式密钥流异或（纯标准库，满足认证加密的机密性需求）。"""
    out = bytearray()
    counter = 0
    while len(out) < len(payload):
        out.extend(hmac.new(key, b"enc" + nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest())
        counter += 1
    return bytes(a ^ b for a, b in zip(payload, out))


def derive_viewer_secret() -> str:
    """从主 JWT 密钥派生 viewer 专用签名密钥（与主登录 Token 隔离）。

    不得把主 secret_key 直接注入 bot 子进程（环境变量可被 /proc/<pid>/environ、
    子进程内任意代码执行读取，进而伪造 7 天管理员 Token）。
    """
    from vmtools_next.config import get_config

    master = get_config().server.secret_key.encode("utf-8")
    return hmac.new(master, b"vmtools:viewer-token:v1", hashlib.sha256).hexdigest()


def reveal_secret(value: str | None) -> str | None:
    if not value:
        return None
    from vmtools_next.config import get_config

    if value.startswith("v2:"):
        try:
            raw = base64.urlsafe_b64decode(value[3:].encode("ascii"))
            if len(raw) < 16 + 32:
                return None
            nonce, tag, cipher = raw[:16], raw[16:48], raw[48:]
            master = get_config().server.secret_key.encode("utf-8")
            key = hmac.new(master, b"vmtools:secret-protect:v2", hashlib.sha256).digest()
            expected = hmac.new(key, b"mac" + nonce + cipher, hashlib.sha256).digest()
            if not hmac.compare_digest(tag, expected):
                return None
            payload = _keystream_xor(key, nonce, cipher)
            return payload.decode("utf-8")
        except Exception:
            return None
    if not value.startswith("v1:"):
        return value
    try:
        raw = base64.urlsafe_b64decode(value[3:].encode("ascii"))
        nonce, digest, payload = raw[:16], raw[16:48], raw[48:]
        key = get_config().server.secret_key.encode("utf-8")
        expected = hmac.new(key, nonce + payload, hashlib.sha256).digest()
        if not hmac.compare_digest(digest, expected):
            return None
        return payload.decode("utf-8")
    except Exception:
        return None


def mask_text(text: str) -> str:
    """Mask common key=value / key: value / URL-param secrets in text logs/configs.

    ⚠️ 2026-10-20 审查修复（中等·脱敏覆盖不全）：除原有的行首 `key: value`，
    额外覆盖「空格分隔」与「URL 查询参数」两种真实形态（见上方正则注释）。
    """
    if not text:
        return text

    def repl(match: re.Match[str]) -> str:
        return f"{match.group(1)}******"

    text = SECRET_VALUE_RE.sub(repl, text)
    # JSON 字段（{"password":"xxx"}）
    text = SECRET_JSON_RE.sub(lambda m: f"{m.group(1)}******{m.group(3)}", text)
    # URL 查询参数（?token=xxx / &key=xxx）
    text = SECRET_URL_PARAM_RE.sub(lambda m: f"{m.group(1)}******", text)
    # 行中/无空白 key=value（token=abc123）
    text = SECRET_ANY_KV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}******", text)
    # 游戏内 login/register 指令
    text = SECRET_LOGIN_RE.sub(lambda m: f"{m.group(1)}{m.group(2)} ******", text)
    # Authorization Bearer/Basic
    text = SECRET_BEARER_RE.sub(lambda m: f"{m.group(1)} ******", text)
    # 空格分隔且带明确分隔符（Password: xxx / token is xxx）
    text = SECRET_SPACE_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}******", text)
    return text


def mask_mapping(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "******" if SENSITIVE_KEY_RE.search(str(key)) else mask_mapping(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [mask_mapping(item) for item in value]
    return value


def dumps_masked(value: Any) -> str:
    return json.dumps(mask_mapping(value), ensure_ascii=False, default=str)
