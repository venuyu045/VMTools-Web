"""Projection Build 2.0 API 路由 — 投影建造（3D 多层 + blockstate）控制面。

全部接口 ``Depends(require_admin)``（仅 admin / site_admin）。

接口一览（prefix ``/api/projection-build``）：
    POST   /tasks                      创建任务（解析 .litematic → size/total → 落库）
    GET    /tasks                      列表（可用 ?status= 过滤）
    GET    /tasks/{task_id}            详情
    POST   /tasks/{task_id}/start      开始（body 可带 bot_id）
    POST   /tasks/{task_id}/pause      暂停
    POST   /tasks/{task_id}/resume     继续
    POST   /tasks/{task_id}/stop       停止
    DELETE /tasks/{task_id}            删除（运行中先 stop）
    GET    /tasks/{task_id}/status     数据库状态 + 实时 printer_status 合成

依赖说明：
  - ``core.projection_build``（runner）由并行任务负责，全部 **函数内延迟 import**；
    模块尚未就位时给 503（不影响本模块加载和其它路由）。
  - start 的 mineflayer client 走 ``vmtools_next.main.get_pool_for_engine("mineflayer")``
    → ``pool.get_client(bot_id)``，拿不到 / 未连接 → 400。
"""
from __future__ import annotations

import inspect
import json
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_db, require_admin
from vmtools_next.data.models.projection_build import ProjectionBuildTask

router = APIRouter(prefix="/api/projection-build", tags=["projection-build"])

# 任务级 config 缺省值（用户没传的键用这些补上，显式传入的覆盖）。
# 对应方案 §3.1 config_json 的五项：range / blocksPerTick / allow_scaffold /
# stair_facing_mode / verify。allow_scaffold 默认 False（用户决策：默认关）。
_DEFAULT_TASK_CONFIG: dict[str, Any] = {
    "range": 4,
    "blocksPerTick": 8,
    "allow_scaffold": False,
    "stair_facing_mode": "stand",
    "verify": True,
}


# ──────────────────────────────────────────────
# 请求体
# ──────────────────────────────────────────────

class OriginBody(BaseModel):
    """建造原点（世界坐标）。"""

    x: int = 0
    y: int = 0
    z: int = 0


class ProjectionBuildTaskCreate(BaseModel):
    """POST /tasks 的请求体。"""

    name: str
    litematic_path: str
    origin: OriginBody = Field(default_factory=OriginBody)
    bot_id: Optional[str] = None
    config: Optional[dict[str, Any]] = None
    description: str = ""


class StartBody(BaseModel):
    """POST /tasks/{task_id}/start 的可选 body（可带 bot_id 覆盖任务 bot）。"""

    bot_id: Optional[str] = None


# ──────────────────────────────────────────────
# 序列化 / 配置 / 任务读取
# ──────────────────────────────────────────────

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def _merge_config(raw: Any) -> dict[str, Any]:
    """合并默认 config（raw 可为 dict / JSON 字符串 / None）。"""
    cfg = dict(_DEFAULT_TASK_CONFIG)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except Exception:
            raw = None
    if isinstance(raw, dict):
        cfg.update(raw)
    return cfg


def _task_to_dict(task: ProjectionBuildTask) -> dict[str, Any]:
    """ORM → API 平铺 dict（列表 / 详情 / status 共用）。"""
    return {
        "task_id": task.task_id,
        "name": task.name,
        "description": task.description or "",
        "status": task.status,
        "litematic_path": task.litematic_path,
        "origin_x": task.origin_x or 0,
        "origin_y": task.origin_y or 0,
        "origin_z": task.origin_z or 0,
        "size_x": task.size_x or 0,
        "size_y": task.size_y or 0,
        "size_z": task.size_z or 0,
        "total_blocks": task.total_blocks or 0,
        "placed_blocks": task.placed_blocks or 0,
        "verified_blocks": task.verified_blocks or 0,
        "failed_blocks": task.failed_blocks or 0,
        "skipped_blocks": task.skipped_blocks or 0,
        "bot_id": task.bot_id,
        "config": _merge_config(task.config_json),
        "error_message": task.error_message or "",
        "created_at": _iso(task.created_at),
        "started_at": _iso(task.started_at),
        "completed_at": _iso(task.completed_at),
        "updated_at": _iso(task.updated_at),
    }


def _get_task_or_404(db: Session, task_id: str) -> ProjectionBuildTask:
    task = db.query(ProjectionBuildTask).filter(
        ProjectionBuildTask.task_id == task_id
    ).first()
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


# ──────────────────────────────────────────────
# 延迟导入：LitematicaParser / core.projection_build.runner
# ──────────────────────────────────────────────

def _litematica_parser():
    """延迟导入 LitematicaParser（复用其 parse_file 算 size / total）。"""
    from vmtools_next.adapters.litematica.litematica_parser import LitematicaParser

    return LitematicaParser


def _get_runner_module():
    """延迟导入 task-5 的 ``core.projection_build.runner``；模块未就位 → 503。"""
    try:
        from vmtools_next.core.projection_build import runner as runner_module

        return runner_module
    except Exception as exc:  # ModuleNotFoundError / ImportError / 子模块依赖缺失
        raise HTTPException(
            status_code=503,
            detail=f"投影建造核心模块未就绪（core.projection_build）：{exc}",
        )


def _runner_get(runner_module: Any, task_id: str):
    getter = getattr(runner_module, "get_runner", None)
    if getter is None:
        return None
    try:
        return getter(task_id)
    except Exception:
        return None


def _runner_drop(runner_module: Any, task_id: str) -> None:
    dropper = getattr(runner_module, "drop_runner", None)
    if dropper is not None:
        try:
            dropper(task_id)
        except Exception:
            pass


def _get_mineflayer_client(bot_id: str, db: Optional[Session] = None):
    """取全功能引擎（mineflayer / rust_afk）会话 client；拿不到 / 未连接 → HTTP 400。"""
    try:
        from vmtools_next.main import get_pool_for_engine
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"无法加载主模块：{exc}")

    engine = "mineflayer"
    if db is not None:
        try:
            from vmtools_next.core.bot_engine import is_full_feature_engine, resolve_bot_engine
            engine = resolve_bot_engine(bot_id, db)
            if not is_full_feature_engine(engine):
                # resolve_bot_engine 在 bot 缺少 mcc_instances 映射时会回退 config 默认引擎（可能是 mcc）；
                # 仅在确有实例且实例声明为非全功能引擎时拒绝，否则回退尝试 mineflayer 池里已有的直连 client。
                from vmtools_next.data.models.mcc_remote import MccInstanceModel
                linked = (
                    db.query(MccInstanceModel)
                    .filter(
                        MccInstanceModel.bot_id == bot_id,
                        MccInstanceModel.deleted_at.is_(None),
                    )
                    .first()
                )
                if linked is not None:
                    raise HTTPException(
                        status_code=400,
                        detail=f"投影建造仅支持 Mineflayer / Rust Bot：{bot_id} 的引擎为 {engine}",
                    )
                engine = "mineflayer"
        except HTTPException:
            raise
        except Exception:
            engine = "mineflayer"

    try:
        pool = get_pool_for_engine(engine)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"获取 {engine} 连接池失败：{exc}")
    if pool is None:
        raise HTTPException(status_code=400, detail=f"{engine} 连接池不可用")

    try:
        client = pool.get_client(bot_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"获取 bot 连接失败：{exc}")
    if client is None:
        raise HTTPException(status_code=400, detail=f"未找到 bot {bot_id} 的 {engine} 连接")

    connected = getattr(client, "is_connected", True)
    if callable(connected):
        try:
            connected = connected()
        except Exception:
            connected = True
    if connected is False:
        raise HTTPException(status_code=400, detail=f"bot {bot_id} 未连接（{engine}）")
    return client


# ──────────────────────────────────────────────
# targets 构建：ParsedProjection.layers → 世界坐标 dict 列表
# ──────────────────────────────────────────────

def _split_block_state(raw: str) -> tuple[str, Optional[dict[str, str]]]:
    """``minecraft:oak_stairs[facing=north,half=bottom]`` → ("oak_stairs", {...})。"""
    text = str(raw or "").strip()
    name, sep, rest = text.partition("[")
    name = name.strip().split(":")[-1]
    state: Optional[dict[str, str]] = None
    if sep and rest:
        body = rest.rsplit("]", 1)[0]
        parsed_state: dict[str, str] = {}
        for part in body.split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                parsed_state[k.strip()] = v.strip()
        if parsed_state:
            state = parsed_state
    return name, state


def _build_targets(parsed: Any, task: ProjectionBuildTask) -> list[dict[str, Any]]:
    """ParsedProjection.layers → 世界坐标 targets（dict 列表，供 runner/coordinator3d）。

    ``parsed.layers``：``y_rel -> [(x_rel, y_rel, z_rel, block_state), ...]``（0-based 相对
    坐标）→ 世界坐标 = origin + 相对。每项 ``{"x","y","z","block","state"}``。
    """
    ox = int(task.origin_x or 0)
    oy = int(task.origin_y or 0)
    oz = int(task.origin_z or 0)
    out: list[dict[str, Any]] = []
    for _layer_y, blocks in (getattr(parsed, "layers", None) or {}).items():
        for item in blocks or []:
            try:
                rel_x, rel_y, rel_z, block_state = item[0], item[1], item[2], item[3]
            except Exception:
                continue
            block, state = _split_block_state(block_state)
            if not block or block == "air":
                continue
            out.append({
                "x": ox + int(rel_x),
                "y": oy + int(rel_y),
                "z": oz + int(rel_z),
                "block": block,
                "state": state,
            })
    return out


async def _call_runner(runner: Any, method: str, action_cn: str):
    """调用 runner 的异步/同步控制方法，异常统一转 500。"""
    fn = getattr(runner, method, None)
    if fn is None:
        return None
    try:
        res = fn()
        if inspect.isawaitable(res):
            res = await res
        return res
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"{action_cn}失败：{exc}")


async def _live_printer_status(task: ProjectionBuildTask) -> Optional[dict]:
    """实时 printer_status：优先 runner.client，其次 mineflayer pool 的 client。

    任何环节不可用（无 runner / 无 client / 调用异常）都返回 None，不影响 DB 状态返回。
    """
    client = None
    try:
        runner_module = _get_runner_module()
        runner = _runner_get(runner_module, task.task_id)
        client = getattr(runner, "client", None) if runner is not None else None
    except Exception:
        client = None

    if client is None and task.bot_id:
        try:
            from vmtools_next.main import get_pool_for_engine

            pool = get_pool_for_engine("mineflayer")
            client = pool.get_client(task.bot_id) if pool is not None else None
        except Exception:
            client = None

    if client is None:
        return None
    fn = getattr(client, "printer_status", None)
    if fn is None:
        return None
    try:
        res = fn()
        if inspect.isawaitable(res):
            res = await res
    except Exception:
        return None
    if isinstance(res, dict):
        return res
    return {"result": res}


def _unwrap_printer_status(ps: Any) -> Optional[dict]:
    """把 printer_status 的返回拆出内层 status 字典（兼容裸 dict / {"status": {...}}）。"""
    if not isinstance(ps, dict):
        return None
    inner = ps.get("status")
    if isinstance(inner, dict):
        return inner
    if any(k in ps for k in ("done", "remaining", "state", "total")):
        return ps
    return None


async def _sync_task_live(db: Session, task: ProjectionBuildTask) -> None:
    """把 runner 终态 / 实时 printer_status 的进度回写 DB（best-effort）——Lead 补的整合层。

    背景（Lead review）：runner.state 只在内存的 runner 对象里；不读它的话，
    `GET /tasks` 的 DB status 会永远停在 ``running``、`placed_blocks` 永远是 0，
    前端进度条不动。本函数：
      1) task.status ∈ (running, paused) 才做；
      2) runner.state == completed/failed/stopped → 回写 task.status（+error_message/completed_at）；
      3) 读取实时 printer_status（当前层 job 的 done）→ 换算成全局 placed：
            base = 前面已完成层的块数（runner.last_progress.index 之前的层）
            placed = base + done
        再写 placed_blocks / verified_blocks / failed_blocks / skipped_blocks。
    失败一律忽略（best-effort，不影响读接口返回）。
    """
    if task.status not in ("running", "paused"):
        return

    runner = None
    try:
        runner_module = _get_runner_module()
        runner = _runner_get(runner_module, task.task_id)
    except HTTPException:
        runner = None

    changed = False
    rs = getattr(runner, "state", None) if runner is not None else None
    if rs == "completed" and task.status != "completed":
        task.status = "completed"
        task.completed_at = task.completed_at or _now()
        changed = True
    elif rs == "failed" and task.status != "failed":
        task.status = "failed"
        task.error_message = (getattr(runner, "_last_error", "") or task.error_message or "任务未完成")
        task.completed_at = _now()
        changed = True
    elif rs == "stopped" and task.status != "stopped":
        task.status = "stopped"
        task.completed_at = task.completed_at or _now()
        changed = True

    st = _unwrap_printer_status(await _live_printer_status(task))
    if st:
        try:
            done = int(st.get("done") or 0)
        except Exception:
            done = 0
        base = 0
        idx = None
        lp = getattr(runner, "last_progress", None) if runner is not None else None
        if isinstance(lp, dict):
            idx = lp.get("index")
        if runner is not None and isinstance(idx, int) and idx > 0:
            try:
                from vmtools_next.core.projection_build.planner3d import split_into_layers

                layers = split_into_layers(getattr(runner, "targets", []) or [])
                base = sum(len(layer) for _, layer in layers[:idx])
            except Exception:
                base = 0
        placed = base + done
        if task.total_blocks:
            placed = min(int(task.total_blocks), placed)
        if placed != int(task.placed_blocks or 0):
            task.placed_blocks = placed
            changed = True
        if placed != int(task.verified_blocks or 0):
            task.verified_blocks = placed
            changed = True
        for fld, key in (("failed_blocks", "failed"), ("skipped_blocks", "skipped")):
            try:
                val = int(st.get(key) or 0)
            except Exception:
                val = 0
            if val != int(getattr(task, fld) or 0):
                setattr(task, fld, val)
                changed = True

    if changed:
        try:
            db.commit()
            db.refresh(task)
        except Exception:
            db.rollback()


# ──────────────────────────────────────────────
# 路由
# ──────────────────────────────────────────────

@router.post("/tasks")
async def create_task(
    data: ProjectionBuildTaskCreate,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """创建投影建造任务：解析 .litematic 得 size/total → 落库 → 返回 task。"""
    if not (data.name or "").strip():
        raise HTTPException(status_code=400, detail="任务名不能为空")
    if not (data.litematic_path or "").strip():
        raise HTTPException(status_code=400, detail="litematic_path 不能为空")

    parser = _litematica_parser()
    try:
        parsed = await parser.parse_file(data.litematic_path)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"投影解析失败：{exc}")

    try:
        size_x, size_y, size_z = parser.bounding_size(parsed)
    except Exception:
        size_x = size_y = size_z = 0

    total_blocks = sum(
        len(blocks or [])
        for blocks in (getattr(parsed, "layers", None) or {}).values()
    )
    if total_blocks <= 0:
        total_blocks = int(getattr(parsed, "total_blocks", 0) or 0)
    if total_blocks <= 0:
        raise HTTPException(status_code=400, detail="投影解析结果为空（0 个方块）")

    task = ProjectionBuildTask(
        name=data.name.strip(),
        description=data.description or "",
        litematic_path=data.litematic_path,
        origin_x=int(data.origin.x),
        origin_y=int(data.origin.y),
        origin_z=int(data.origin.z),
        size_x=int(size_x or 0),
        size_y=int(size_y or 0),
        size_z=int(size_z or 0),
        total_blocks=int(total_blocks),
        status="draft",
        bot_id=data.bot_id,
        config_json=json.dumps(_merge_config(data.config), ensure_ascii=False),
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return _task_to_dict(task)


@router.get("/tasks")
async def list_tasks(
    status: Optional[str] = None,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """任务列表（可按 status 过滤，按 created_at 倒序）。"""
    q = db.query(ProjectionBuildTask)
    if status:
        q = q.filter(ProjectionBuildTask.status == status)
    tasks = q.order_by(ProjectionBuildTask.created_at.desc()).limit(200).all()
    # Lead 补：轮询列表时把 runner 终态/实时进度回写 DB（前端 5s 轮询读的就是这个接口）
    for t in tasks:
        if t.status in ("running", "paused"):
            await _sync_task_live(db, t)
    return {"tasks": [_task_to_dict(t) for t in tasks], "total": len(tasks)}


@router.get("/tasks/{task_id}")
async def get_task(
    task_id: str,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """任务详情。"""
    task = _get_task_or_404(db, task_id)
    await _sync_task_live(db, task)
    return _task_to_dict(task)


@router.post("/tasks/{task_id}/start")
async def start_task(
    task_id: str,
    body: Optional[StartBody] = None,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """开始任务：校验 bot → 取 mineflayer client → 解析 targets → 启 runner。

    返回 ``{success, task_id, status}``。
    """
    task = _get_task_or_404(db, task_id)
    if task.status == "running":
        raise HTTPException(status_code=400, detail="任务已在运行中")
    if task.status == "paused":
        raise HTTPException(status_code=400, detail="任务已暂停，请使用 resume")

    bot_id = (body.bot_id if body is not None else None) or task.bot_id
    if not bot_id:
        raise HTTPException(status_code=400, detail="缺少 bot_id")
    client = _get_mineflayer_client(bot_id, db=db)
    try:
        from vmtools_next.core.bot_engine import resolve_bot_engine
        if resolve_bot_engine(bot_id, db) == "rust_afk" and hasattr(client, "_send_request"):
            await client._send_request("enable_world", {"enabled": True}, timeout=5.0)
    except Exception:
        pass

    parser = _litematica_parser()
    try:
        parsed = await parser.parse_file(task.litematic_path)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"投影解析失败：{exc}")
    targets = _build_targets(parsed, task)
    if not targets:
        raise HTTPException(status_code=400, detail="投影解析结果为空（0 个方块）")

    runner_module = _get_runner_module()
    runner_cls = getattr(runner_module, "ProjectionBuildRunner", None)
    if runner_cls is None:
        raise HTTPException(status_code=503, detail="投影建造 runner 未就绪")

    config = _merge_config(task.config_json)
    try:
        runner = runner_cls(task_id=task.task_id, targets=targets, config=config, client=client)
    except TypeError:
        # 兼容只接受位置参数的实现
        runner = runner_cls(task.task_id, targets, config, client)

    runners = getattr(runner_module, "RUNNERS", None)
    if isinstance(runners, dict):
        runners[task.task_id] = runner

    try:
        started = runner.start()
        if inspect.isawaitable(started):
            await started
    except Exception as exc:
        _runner_drop(runner_module, task.task_id)
        raise HTTPException(status_code=500, detail=f"启动失败：{exc}")

    task.bot_id = bot_id
    task.status = "running"
    task.started_at = _now()
    task.completed_at = None
    task.error_message = ""
    db.commit()
    db.refresh(task)
    return {"success": True, "task_id": task.task_id, "status": task.status}


@router.post("/tasks/{task_id}/pause")
async def pause_task(
    task_id: str,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """暂停运行中的任务。"""
    task = _get_task_or_404(db, task_id)
    if task.status != "running":
        raise HTTPException(status_code=400, detail=f"仅 running 状态可暂停（当前 {task.status}）")

    runner_module = _get_runner_module()
    runner = _runner_get(runner_module, task.task_id)
    if runner is None:
        raise HTTPException(status_code=400, detail="任务未在运行（runner 不存在）")
    await _call_runner(runner, "pause", "暂停")

    task.status = "paused"
    db.commit()
    return {"success": True, "task_id": task.task_id, "status": task.status}


@router.post("/tasks/{task_id}/resume")
async def resume_task(
    task_id: str,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """继续已暂停的任务。"""
    task = _get_task_or_404(db, task_id)
    if task.status != "paused":
        raise HTTPException(status_code=400, detail=f"仅 paused 状态可继续（当前 {task.status}）")

    runner_module = _get_runner_module()
    runner = _runner_get(runner_module, task.task_id)
    if runner is None:
        raise HTTPException(status_code=400, detail="任务未在运行（runner 不存在）")
    await _call_runner(runner, "resume", "继续")

    task.status = "running"
    db.commit()
    return {"success": True, "task_id": task.task_id, "status": task.status}


@router.post("/tasks/{task_id}/stop")
async def stop_task(
    task_id: str,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """停止任务（尽力调 runner.stop，然后置 stopped）。"""
    task = _get_task_or_404(db, task_id)

    runner_module = None
    try:
        runner_module = _get_runner_module()
    except HTTPException:
        runner_module = None
    runner = _runner_get(runner_module, task.task_id) if runner_module is not None else None
    if runner is not None:
        await _call_runner(runner, "stop", "停止")
        _runner_drop(runner_module, task.task_id)

    task.status = "stopped"
    task.completed_at = _now()
    db.commit()
    return {"success": True, "task_id": task.task_id, "status": task.status}


@router.delete("/tasks/{task_id}")
async def delete_task(
    task_id: str,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """删除任务（运行中先 stop → 删 DB 行）。"""
    task = _get_task_or_404(db, task_id)

    if task.status in ("running", "paused"):
        runner_module = None
        try:
            runner_module = _get_runner_module()
        except HTTPException:
            runner_module = None
        if runner_module is not None:
            runner = _runner_get(runner_module, task.task_id)
            if runner is not None:
                await _call_runner(runner, "stop", "停止")
            _runner_drop(runner_module, task.task_id)

    db.delete(task)
    db.commit()
    return {"success": True, "task_id": task_id}


@router.get("/tasks/{task_id}/status")
async def get_task_status(
    task_id: str,
    db: Session = Depends(get_db),
    user=Depends(require_admin),
):
    """DB 状态 + 实时 printer_status 合成的任务状态。"""
    task = _get_task_or_404(db, task_id)
    await _sync_task_live(db, task)
    data = _task_to_dict(task)
    data["printer_status"] = await _live_printer_status(task)
    return data
