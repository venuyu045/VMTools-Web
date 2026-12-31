"""AI 冰船 REST API 路由 — 方案包上传管理 + Bot 闭环执行控制面。

全部接口 ``Depends(require_admin)``（仅 admin / site_admin，与投影建造同级）。

接口一览（prefix ``/api/iceboat``）：
    GET    /plans                  列出已上传的 plan.json 方案包
    POST   /plans                  上传方案包（支持 JSON 或 multipart 文件）
    GET    /plans/{plan_id}        获取单个方案包详情（含轨迹点供预览）
    DELETE /plans/{plan_id}        删除方案包
    GET    /bots                   列出 Mineflayer bot 与当前冰船状态摘要
    GET    /bots/{bot_id}/status   获取指定 bot 的实时状态与最近事件
    POST   /bots/{bot_id}/start    下发方案包并启动冰船执行
    POST   /bots/{bot_id}/stop     停止指定 bot 的冰船执行
"""
from __future__ import annotations

import json
import pathlib
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from vmtools_next.api.deps import require_admin

router = APIRouter(prefix="/api/iceboat", tags=["iceboat"])

# 方案包持久化目录（位于 vmtools-next/data/iceboat_plans）
_BASE_DIR = pathlib.Path(__file__).resolve().parents[4]
_PLANS_DIR = _BASE_DIR / "data" / "iceboat_plans"
_MAX_PLAN_BYTES = 20 * 1024 * 1024  # 20 MB 上限
_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_\-]{1,80}$")


def _ensure_plans_dir() -> pathlib.Path:
    _PLANS_DIR.mkdir(parents=True, exist_ok=True)
    return _PLANS_DIR


def _validate_plan_id(plan_id: str) -> str:
    if not _SAFE_ID_RE.match(plan_id):
        raise HTTPException(status_code=400, detail="非法方案 ID")
    return plan_id


def _validate_plan_payload(plan: Any) -> dict[str, Any]:
    if not isinstance(plan, dict):
        raise HTTPException(status_code=400, detail="方案包必须是 JSON 对象")
    traj = plan.get("trajectory")
    if not isinstance(traj, list) or len(traj) == 0:
        raise HTTPException(status_code=400, detail="方案包缺少有效的 trajectory 数组")
    snap = plan.get("trackSnapshot")
    if not isinstance(snap, dict) or "surface" not in snap or "width" not in snap:
        raise HTTPException(status_code=400, detail="方案包缺少有效的 trackSnapshot 快照")
    return plan


def _get_mf_pool():
    try:
        from vmtools_next.main import get_pool_for_engine
        return get_pool_for_engine("mineflayer")
    except Exception:
        return None


def _get_iceboat_plugin():
    try:
        from vmtools_next.main import get_plugin_manager
        pm = get_plugin_manager()
        if pm is None:
            return None
        return pm.plugins.get("iceboat")
    except Exception:
        return None


def _plan_summary(plan_id: str, path: pathlib.Path, obj: dict[str, Any]) -> dict[str, Any]:
    stat = path.stat()
    meta = obj.get("meta") if isinstance(obj.get("meta"), dict) else {}
    return {
        "id": plan_id,
        "name": meta.get("name") or plan_id,
        "preset": meta.get("preset") or "robust",
        "trackName": meta.get("trackName") or "冰船赛道",
        "direction": meta.get("direction") or "-x",
        "lapTimeSec": meta.get("lapTimeSec"),
        "lapTicks": meta.get("lapTicks"),
        "finished": meta.get("finished"),
        "collisions": meta.get("collisions"),
        "concreteTicks": meta.get("concreteTicks"),
        "slimeTicks": meta.get("slimeTicks"),
        "safetyMargin": meta.get("safetyMargin"),
        "concreteRule": meta.get("concreteRule"),
        "dynamicMode": meta.get("dynamicMode"),
        "robustness": meta.get("robustness"),
        "sizeKB": round(stat.st_size / 1024, 1),
        "updatedAt": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
    }


def _save_plan(plan: dict[str, Any], custom_name: Optional[str] = None) -> dict[str, Any]:
    _validate_plan_payload(plan)
    meta = plan.setdefault("meta", {})
    if custom_name and custom_name.strip():
        meta["name"] = custom_name.strip()
    plan_id = f"plan_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    pdir = _ensure_plans_dir()
    out_path = pdir / f"{plan_id}.json"
    raw = json.dumps(plan, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > _MAX_PLAN_BYTES:
        raise HTTPException(status_code=413, detail="方案包超出 20MB 上限")
    out_path.write_bytes(raw)
    return _plan_summary(plan_id, out_path, plan)


class StartIceboatBody(BaseModel):
    plan_id: str
    laps: int = Field(default=1, ge=1, le=99)
    wait_for_gate: bool = True
    mode: str = Field(default="mpc", pattern="^(mpc|open_loop)$")
    auto_mount: bool = True
    mount_radius: float = Field(default=5.0, ge=1.0, le=12.0)


@router.get("/plans", dependencies=[Depends(require_admin)])
async def list_plans():
    pdir = _ensure_plans_dir()
    items = []
    for fp in sorted(pdir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            obj = json.loads(fp.read_text(encoding="utf-8"))
            items.append(_plan_summary(fp.stem, fp, obj))
        except Exception:
            continue
    return {"plans": items}


@router.post("/plans", dependencies=[Depends(require_admin)])
async def upload_plan(request: Request, file: Optional[UploadFile] = File(default=None)):
    """支持 multipart 文件上传（file 字段）或直接 POST JSON body。"""
    if file is not None:
        raw = await file.read()
        if len(raw) > _MAX_PLAN_BYTES:
            raise HTTPException(status_code=413, detail="方案文件超出 20MB 上限")
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"JSON 解析失败: {exc}")
        return {"ok": True, "plan": _save_plan(obj)}

    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"请求体 JSON 无效: {exc}")
    if isinstance(body, dict) and "plan" in body and isinstance(body["plan"], dict):
        return {"ok": True, "plan": _save_plan(body["plan"], body.get("name"))}
    return {"ok": True, "plan": _save_plan(body)}


@router.get("/plans/{plan_id}", dependencies=[Depends(require_admin)])
async def get_plan(plan_id: str):
    pid = _validate_plan_id(plan_id)
    fp = _ensure_plans_dir() / f"{pid}.json"
    if not fp.exists():
        raise HTTPException(status_code=404, detail="方案不存在")
    obj = json.loads(fp.read_text(encoding="utf-8"))
    return {"plan": obj, "summary": _plan_summary(pid, fp, obj)}


@router.delete("/plans/{plan_id}", dependencies=[Depends(require_admin)])
async def delete_plan(plan_id: str):
    pid = _validate_plan_id(plan_id)
    fp = _ensure_plans_dir() / f"{pid}.json"
    if fp.exists():
        fp.unlink()
    return {"ok": True}


@router.get("/bots", dependencies=[Depends(require_admin)])
async def list_bots():
    pool = _get_mf_pool()
    plugin = _get_iceboat_plugin()
    cached = plugin.get_all_states() if plugin else {}
    bots = []
    if pool is not None:
        # 兼容 MineflayerSessionPool 的常见属性
        clients = getattr(pool, "_clients", None) or getattr(pool, "clients", {}) or {}
        for bot_id in sorted(clients.keys()):
            bots.append({
                "bot_id": bot_id,
                "online": True,
                "iceboat": cached.get(bot_id, {"state": "IDLE"}),
            })
    return {"bots": bots}


@router.get("/bots/{bot_id}/status", dependencies=[Depends(require_admin)])
async def get_bot_status(bot_id: str):
    pool = _get_mf_pool()
    plugin = _get_iceboat_plugin()
    cached = plugin.get_bot_state(bot_id) if plugin else {}
    events = plugin.get_bot_events(bot_id) if plugin else []
    live = None
    if pool is not None:
        client = pool.get_client(bot_id)
        if client is not None:
            try:
                res = await client.iceboat_status()
                if isinstance(res, dict):
                    live = res.get("status")
            except Exception:
                live = None
    return {
        "bot_id": bot_id,
        "status": live or cached or {"state": "IDLE"},
        "events": events[-20:],
    }


@router.post("/bots/{bot_id}/start", dependencies=[Depends(require_admin)])
async def start_bot_iceboat(bot_id: str, body: StartIceboatBody):
    pid = _validate_plan_id(body.plan_id)
    fp = _ensure_plans_dir() / f"{pid}.json"
    if not fp.exists():
        raise HTTPException(status_code=404, detail="方案不存在")
    pool = _get_mf_pool()
    if pool is None:
        raise HTTPException(status_code=503, detail="Mineflayer 会话池未就绪")
    client = pool.get_client(bot_id)
    if client is None:
        raise HTTPException(status_code=400, detail=f"Bot {bot_id} 未连接或不是 Mineflayer 实例")

    plan = json.loads(fp.read_text(encoding="utf-8"))
    load_res = await client.iceboat_load_plan(plan)
    if not (isinstance(load_res, dict) and load_res.get("ok")):
        raise HTTPException(status_code=400, detail=f"加载方案失败: {load_res}")

    start_res = await client.iceboat_start(
        laps=body.laps,
        wait_for_gate=body.wait_for_gate,
        mode=body.mode,
        auto_mount=body.auto_mount,
        mount_radius=body.mount_radius,
    )
    if not (isinstance(start_res, dict) and start_res.get("ok")):
        raise HTTPException(status_code=400, detail=f"启动失败: {start_res}")
    return {"ok": True, "result": start_res}


@router.post("/bots/{bot_id}/stop", dependencies=[Depends(require_admin)])
async def stop_bot_iceboat(bot_id: str):
    pool = _get_mf_pool()
    if pool is None:
        raise HTTPException(status_code=503, detail="Mineflayer 会话池未就绪")
    client = pool.get_client(bot_id)
    if client is None:
        raise HTTPException(status_code=400, detail=f"Bot {bot_id} 未连接")
    res = await client.iceboat_stop()
    return {"ok": True, "result": res}
