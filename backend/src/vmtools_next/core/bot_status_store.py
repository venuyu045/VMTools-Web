"""Bot 全维度状态持久化（2026-12-11 契约二.5 / 四.1 / 交付项7）。

职责：
  - 接收 Node（A）WS ``status`` 上报的 ``bot_status`` 增量（健康/饱食/坐标/维度/
    区域标签/当前动作/背包），upsert 到 ``bot_status_snapshot``；同时兼容旧字段。
  - 统一 emit ``bot_status_update``（契约四.1 载荷 + 旧字段追加，前端兼容）。
  - 提供 AFK 策略读写（``dispatch_bot_afk``）。

数据源：``adapters/mineflayer/mineflayer_session_pool.py::_persist_bot_state``
收到 status 事件后调用 :func:`record_status`；也提供
``POST /api/dispatch/bots/{bot_id}/status`` 供内部/其它引擎写入。

所有 DB 方法都支持传入 ``db``（便于单测用内存库）；不传则自开 Session。
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger("vmtools.dispatch.bot_status")

_DEFAULT_AFK = {"enabled": False, "strategy": "idle", "command": "", "interval_s": 60}


# ──────────────────────────────────────────────
# 会话 / 模型
# ──────────────────────────────────────────────

def _session():
    from vmtools_next.data.db import get_session_factory

    return get_session_factory()()


def _models():
    from vmtools_next.data.models import dispatch as m

    return m


# ──────────────────────────────────────────────
# 值解析
# ──────────────────────────────────────────────

def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _i(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _parse_inventory(status: dict) -> list[dict]:
    """把 Node 上报的 inventory 归一化为 ``[{"item":str,"count":int}]``。

    兼容 ``{item,name,type}`` 与 ``{count,amount}`` 多种键名。
    """
    raw = status.get("inventory")
    out: list[dict] = []
    if isinstance(raw, dict):
        # 兼容 {item: count} 形态
        raw = [{"item": k, "count": v} for k, v in raw.items()]
    if isinstance(raw, list):
        for it in raw:
            if not isinstance(it, dict):
                continue
            name = it.get("item") or it.get("name") or it.get("type") or it.get("id") or ""
            cnt = _i(it.get("count", it.get("amount", 0))) or 0
            if name and cnt > 0:
                out.append({"item": str(name), "count": int(cnt)})
    return out


def _extract(status: dict) -> dict:
    """从 Node status 载荷提炼快照字段。"""
    st = status if isinstance(status, dict) else {}
    connected = st.get("connected")
    # 无 connected 字段时默认在线（历史 status 推送不一定带）
    online = bool(connected) if connected is not None else True
    pos = st.get("position") or st.get("location") or st.get("pos")
    x = y = z = None
    if isinstance(pos, dict):
        x = _f(pos.get("x"))
        y = _f(pos.get("y"))
        z = _f(pos.get("z"))
    return {
        "online": online,
        "health": _i(st.get("health")),
        "food": _i(st.get("food")),
        "x": x, "y": y, "z": z,
        "dimension": str(st.get("dimension") or ""),
        "region_label": str(st.get("region_label") or "unknown"),
        "action": str(st.get("action") or ("" if online else "offline")),
        "inventory": _parse_inventory(st),
    }


# ──────────────────────────────────────────────
# AFK
# ──────────────────────────────────────────────

def get_afk(db, bot_id: str) -> dict:
    """读取 bot AFK 策略（无记录返回默认 idle/off）。"""
    try:
        m = _models()
        row = db.query(m.DispatchBotAfk).filter(m.DispatchBotAfk.bot_id == bot_id).first()
        if row is None:
            return dict(_DEFAULT_AFK)
        return {
            "enabled": bool(row.enabled),
            "strategy": row.strategy or "idle",
            "command": row.command or "",
            "interval_s": int(row.interval_s or 60),
        }
    except Exception as e:
        logger.debug("get_afk(%s) failed: %s", bot_id, e)
        return dict(_DEFAULT_AFK)


def set_afk(db, bot_id: str, enabled: bool, strategy: str = None,
            command: str = None, interval_s: int = None) -> dict:
    """写入 bot AFK 策略（upsert）。返回最新 afk dict。"""
    m = _models()
    row = db.query(m.DispatchBotAfk).filter(m.DispatchBotAfk.bot_id == bot_id).first()
    if row is None:
        row = m.DispatchBotAfk(bot_id=bot_id)
        db.add(row)
    cur = get_afk(db, bot_id)
    row.enabled = bool(enabled)
    if strategy is not None:
        row.strategy = (strategy or cur["strategy"] or "idle")
    elif row.strategy is None:
        row.strategy = "idle"
    if command is not None:
        row.command = command or ""
    if interval_s is not None:
        try:
            row.interval_s = max(1, int(interval_s))
        except (TypeError, ValueError):
            row.interval_s = 60
    elif row.interval_s is None:
        row.interval_s = 60
    row.updated_at = datetime.now(timezone.utc)
    db.commit()
    return get_afk(db, bot_id)


# ──────────────────────────────────────────────
# 快照 upsert / 读取
# ──────────────────────────────────────────────

def record_status(bot_id: str, status: dict, db=None) -> dict:
    """把一次 Node status 上报 upsert 到 ``bot_status_snapshot``（同步，不 emit）。

    返回契约四.1 的统一 bot 状态 dict（含 afk）。
    """
    own = db is None
    if own:
        db = _session()
    try:
        m = _models()
        data = _extract(status or {})
        row = db.query(m.BotStatusSnapshot).filter(
            m.BotStatusSnapshot.bot_id == bot_id).first()
        if row is None:
            row = m.BotStatusSnapshot(bot_id=bot_id)
            db.add(row)
        row.online = data["online"]
        if data["health"] is not None:
            row.health = data["health"]
        if data["food"] is not None:
            row.food = data["food"]
        if data["x"] is not None:
            row.x = data["x"]
        if data["y"] is not None:
            row.y = data["y"]
        if data["z"] is not None:
            row.z = data["z"]
        if data["dimension"]:
            row.dimension = data["dimension"]
        row.region_label = data["region_label"]
        row.action = data["action"]
        row.inventory_json = json.dumps(data["inventory"], ensure_ascii=False)
        row.updated_at = datetime.now(timezone.utc)
        db.commit()
        afk = get_afk(db, bot_id)
        return _to_unified(row, afk)
    except Exception as e:
        logger.warning("record_status(%s) failed: %s", bot_id, e)
        try:
            db.rollback()
        except Exception:
            pass
        return _to_unified(None, dict(_DEFAULT_AFK), bot_id=bot_id)
    finally:
        if own:
            db.close()


def _to_unified(row, afk: dict, bot_id: Optional[str] = None) -> dict:
    """ORM 行 → 契约四.1 统一载荷。row=None 时返回离线空态。"""
    if row is None:
        return {
            "bot_id": bot_id,
            "online": False,
            "health": None, "food": None,
            "position": {"x": None, "y": None, "z": None},
            "dimension": "",
            "region_label": "unknown",
            "action": "offline",
            "inventory": [],
            "afk": afk,
        }
    try:
        inventory = json.loads(row.inventory_json or "[]")
    except Exception:
        inventory = []
    return {
        "bot_id": row.bot_id,
        "online": bool(row.online),
        "health": row.health,
        "food": row.food,
        "position": {"x": row.x, "y": row.y, "z": row.z},
        "dimension": row.dimension or "",
        "region_label": row.region_label or "unknown",
        "action": row.action or "",
        "inventory": inventory,
        "afk": afk,
    }


def get_snapshot(bot_id: str, db=None) -> Optional[dict]:
    """读取单 bot 完整快照（契约 GET /bots/{bot_id}/status）。"""
    own = db is None
    if own:
        db = _session()
    try:
        m = _models()
        row = db.query(m.BotStatusSnapshot).filter(
            m.BotStatusSnapshot.bot_id == bot_id).first()
        if row is None:
            return None
        afk = get_afk(db, bot_id)
        snap = _to_unified(row, afk)
        snap["updated_at"] = row.updated_at.isoformat() if row.updated_at else None
        return snap
    except Exception as e:
        logger.debug("get_snapshot(%s) failed: %s", bot_id, e)
        return None
    finally:
        if own:
            db.close()


def list_snapshots(db=None) -> list[dict]:
    """全部 bot 快照（含 afk），供 overview / dispatch bots 列表。"""
    own = db is None
    if own:
        db = _session()
    try:
        m = _models()
        rows = db.query(m.BotStatusSnapshot).all()
        return [_to_unified(r, get_afk(db, r.bot_id)) for r in rows]
    except Exception as e:
        logger.debug("list_snapshots failed: %s", e)
        return []
    finally:
        if own:
            db.close()


# ──────────────────────────────────────────────
# emit（供 WS 接收侧 / 内部写入调用）
# ──────────────────────────────────────────────

async def emit_bot_status(payload: dict) -> None:
    """emit 契约四.1 ``bot_status_update``（含旧字段追加，前端兼容）。

    旧字段 ``status/current_health/current_food/current_location`` 一并携带，
    让既有「Bot 状态」页无需改动。
    """
    try:
        from vmtools_next.data.db import sio

        p = dict(payload)
        pos = p.get("position") or {}
        # 旧字段兼容（状态页读 current_location/current_health/current_food）
        p.setdefault("status", "online" if p.get("online") else "offline")
        p.setdefault("current_health", p.get("health"))
        p.setdefault("current_food", p.get("food"))
        if pos and pos.get("x") is not None:
            p.setdefault("current_location",
                         {"x": pos.get("x"), "y": pos.get("y"), "z": pos.get("z")})
        from vmtools_next.core.dispatch_contract import SocketEvent

        await sio.emit(SocketEvent.BOT_STATUS_UPDATE, p)
    except Exception as e:
        logger.debug("emit_bot_status failed: %s", e)


async def record_and_emit(bot_id: str, status: dict, db=None) -> dict:
    """record_status + emit（WS 接收侧调用入口）。

    ``record_status`` 是同步 DB 调用，放进线程池执行，避免在事件循环线程
    里直接查库（连接池耗尽时 checkout() 会把整个事件循环钉死）。

    调用方传入的 ``db`` Session 属于调用线程的会话，不能跨线程复用；此时
    沿原同步路径执行（该调用方通常已在同一事务上下文内），否则 db=None
    让 record_status 自取自关。
    """
    if db is None:
        payload = await asyncio.to_thread(record_status, bot_id, status)
    else:
        payload = record_status(bot_id, status, db=db)
    await emit_bot_status(payload)
    return payload
