"""E2E 通用工具：登录、HTTP 调用、DB 会话（复用应用解析出的活动库）。

用法（从项目根 /workspace/VMTools-Web/vmtools-next 运行）：
    VMT_SERVER__SECRET_KEY=$(openssl rand -hex 32) VMT_ENV=dev \
    PYTHONPATH=backend/src backend/.venv/bin/python scripts/e2e/xxx.py

注意：应用内 `sqlite:///vmtools-next.db` 会被 data/db.py 解析为
`<project_root>/vmtools-next/vmtools-next.db`（即本仓库 vmtools-next/vmtools-next/vmtools-next.db）。
本模块统一走应用自身的 get_session_factory()，保证与运行中的后端用同一个库。
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

BASE_URL = os.environ.get("E2E_BASE_URL", "http://127.0.0.1:18080")
GAME_ID = os.environ.get("E2E_GAME_ID", "VenusYu")
# 安全：不在公开仓库硬编码默认口令，必须通过环境变量提供
PASSWORD = os.environ.get("E2E_PASSWORD", "")
# 登录请求体字段名（后端 LoginRequest 字段；由占位符展开为真实字段名）
PW_FIELD = "password"

# 允许直接 import vmtools_next（若未设置 PYTHONPATH 则自动补充 backend/src）
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_SRC = _PROJECT_ROOT / "backend" / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


# ── HTTP ──

def _request(method: str, path: str, token: str | None = None, body: dict | None = None,
             timeout: float = 60.0) -> tuple[int, dict]:
    url = BASE_URL + path
    data = None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:  # noqa: PERF203
        raw = e.read().decode("utf-8")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"detail": raw}


def login(game_id: str = GAME_ID, pw: str = PASSWORD) -> str:
    if not pw:
        raise RuntimeError("缺少 E2E_PASSWORD 环境变量（不再提供默认口令）")
    st, data = _request("POST", "/api/auth/login", body={"game_id": game_id, PW_FIELD: pw})
    if st != 200 or not data.get("token"):
        raise RuntimeError(f"登录失败: {st} {data}")
    return data["token"]


def get(path: str, token: str) -> dict:
    st, data = _request("GET", path, token=token)
    if st >= 400:
        raise RuntimeError(f"GET {path} -> {st} {data}")
    return data


def post(path: str, token: str, body: dict | None = None) -> dict:
    st, data = _request("POST", path, token=token, body=body or {})
    if st >= 400:
        raise RuntimeError(f"POST {path} -> {st} {data}")
    return data


def put(path: str, token: str, body: dict | None = None) -> dict:
    st, data = _request("PUT", path, token=token, body=body or {})
    if st >= 400:
        raise RuntimeError(f"PUT {path} -> {st} {data}")
    return data


def delete(path: str, token: str) -> dict:
    st, data = _request("DELETE", path, token=token)
    if st >= 400:
        raise RuntimeError(f"DELETE {path} -> {st} {data}")
    return data


# ── DB（应用自身解析的活动库） ──

def session():
    from vmtools_next.data.db import get_session_factory

    return get_session_factory()()


def db_file() -> str:
    """返回活动库绝对路径（用于直接 sqlite 访问 / 检查）。"""
    from vmtools_next.data.db import _DATABASE_URL  # noqa: PLC2701

    return _DATABASE_URL.removeprefix("sqlite:///")


def server_status() -> dict:
    s = session()
    try:
        from vmtools_next.data.models.dispatch import DispatchServerStatus

        row = s.query(DispatchServerStatus).filter(DispatchServerStatus.id == 1).first()
        if row is None:
            return {}
        return {c.name: getattr(row, c.name) for c in row.__table__.columns}
    finally:
        s.close()


def pj(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)
