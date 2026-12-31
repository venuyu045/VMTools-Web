"""容器调试标记多端同步 API（挂载在 ``/api/ping/rooms`` 下，复用标点/时装 JWT）。

接口：
- ``GET  /api/ping/rooms/{room_id}/container-debug?dimension=...&since=0``
  拉取当前房间+维度的范围与已完成进度；当 ``since >= version`` 且 ``since > 0`` 时
  仅返回 ``changed=false`` 的轻量响应。
- ``POST /api/ping/rooms/{room_id}/container-debug/ops``
  应用原子增量操作（``mark_completed`` / ``mark_incomplete`` / ``clear_completed`` /
  ``set_box`` / ``set_scope_mode``），持久化到数据库并递增 ``version``。
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_db
from vmtools_next.api.routers.ping import PingPrincipal, get_ping_principal
from vmtools_next.core.coop_room_access import ensure_coop_room_access
from vmtools_next.core.ping_relay import PingRelayError, normalize_room_id, validate_dimension
from vmtools_next.data.models.container_debug import ContainerDebugStateModel

router = APIRouter(prefix="/api/ping/rooms", tags=["container-debug"])

MAX_COMPLETED_PER_DIM = 4096
MAX_COORDS_PER_OP = 2048
MAX_COORD_ABS = 30_000_000
MAX_Y_ABS = 4096


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _error(code: str, message: str, status_code: int = 400) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _parse_coord(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    parts = s.split(",")
    if len(parts) != 3:
        return None
    try:
        x = int(parts[0].strip())
        y = int(parts[1].strip())
        z = int(parts[2].strip())
    except ValueError:
        return None
    if abs(x) > MAX_COORD_ABS or abs(z) > MAX_COORD_ABS or abs(y) > MAX_Y_ABS:
        return None
    return f"{x},{y},{z}"


def _load_completed_list(raw_json: Optional[str]) -> list[str]:
    if not raw_json:
        return []
    try:
        data = json.loads(raw_json)
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, str):
            continue
        parsed = _parse_coord(item)
        if parsed and parsed not in seen:
            seen.add(parsed)
            out.append(parsed)
    if len(out) > MAX_COMPLETED_PER_DIM:
        out = out[-MAX_COMPLETED_PER_DIM:]
    return out


def _cap_completed(items: list[str]) -> list[str]:
    if len(items) > MAX_COMPLETED_PER_DIM:
        return items[-MAX_COMPLETED_PER_DIM:]
    return items


class ContainerDebugOpRequest(BaseModel):
    dimension: str = Field(default="minecraft:overworld", max_length=128)
    op: Literal["mark_completed", "mark_incomplete", "clear_completed", "set_box", "set_scope_mode"]
    coords: list[str] = Field(default_factory=list)
    scopeMode: Optional[Literal["RADIUS", "BOX"]] = None
    pos1: Optional[str] = Field(default=None, max_length=64)
    pos2: Optional[str] = Field(default=None, max_length=64)


class ContainerDebugStateResponse(BaseModel):
    roomId: str
    dimension: str
    version: int
    changed: bool
    scopeMode: str = "RADIUS"
    pos1: Optional[str] = None
    pos2: Optional[str] = None
    completed: list[str] = Field(default_factory=list)
    updatedBy: str = ""
    updatedAt: Optional[str] = None


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _to_response(room_id: str, dim: str, row: Optional[ContainerDebugStateModel], changed: bool) -> ContainerDebugStateResponse:
    if row is None:
        return ContainerDebugStateResponse(
            roomId=room_id,
            dimension=dim,
            version=0,
            changed=changed,
            scopeMode="RADIUS",
            pos1=None,
            pos2=None,
            completed=[],
            updatedBy="",
            updatedAt=None,
        )
    return ContainerDebugStateResponse(
        roomId=room_id,
        dimension=dim,
        version=int(row.version or 0),
        changed=changed,
        scopeMode=(row.scope_mode or "RADIUS") if changed else "RADIUS",
        pos1=row.pos1 if changed else None,
        pos2=row.pos2 if changed else None,
        completed=_load_completed_list(row.completed_json) if changed else [],
        updatedBy=row.updated_by or "",
        updatedAt=_iso(row.updated_at),
    )


def _normalize_inputs(room_id: str, dimension: str) -> tuple[str, str]:
    try:
        clean_room = normalize_room_id(room_id)
        clean_dim = validate_dimension(dimension)
    except PingRelayError as exc:
        raise _error(exc.code, exc.message, 400)
    return clean_room, clean_dim


@router.get("/{room_id}/container-debug", response_model=ContainerDebugStateResponse)
def get_container_debug_state(
    room_id: str,
    dimension: str = Query(default="minecraft:overworld", max_length=128),
    since: int = Query(default=0, ge=0),
    principal: PingPrincipal = Depends(get_ping_principal),
    db: Session = Depends(get_db),
) -> ContainerDebugStateResponse:
    clean_room, clean_dim = _normalize_inputs(room_id, dimension)
    # 同前缀旧接口边界：已存在的 coop_room（密码房）必须校验成员身份；旧公开房原行为
    ensure_coop_room_access(db, clean_room, principal.mc_uuid)
    row = db.scalars(
        select(ContainerDebugStateModel).where(
            ContainerDebugStateModel.room_id == clean_room,
            ContainerDebugStateModel.dimension == clean_dim,
        )
    ).first()
    cur_ver = int(row.version or 0) if row is not None else 0
    if since > 0 and since >= cur_ver:
        return _to_response(clean_room, clean_dim, row, changed=False)
    return _to_response(clean_room, clean_dim, row, changed=True)


@router.post("/{room_id}/container-debug/ops", response_model=ContainerDebugStateResponse)
def apply_container_debug_op(
    room_id: str,
    body: ContainerDebugOpRequest,
    principal: PingPrincipal = Depends(get_ping_principal),
    db: Session = Depends(get_db),
) -> ContainerDebugStateResponse:
    clean_room, clean_dim = _normalize_inputs(room_id, body.dimension)
    # 同前缀旧接口边界：已存在的 coop_room（密码房）必须校验成员身份；旧公开房原行为
    ensure_coop_room_access(db, clean_room, principal.mc_uuid)
    if len(body.coords) > MAX_COORDS_PER_OP:
        raise _error("bad_request", f"单次操作坐标数不能超过 {MAX_COORDS_PER_OP}", 400)

    row = db.scalars(
        select(ContainerDebugStateModel).where(
            ContainerDebugStateModel.room_id == clean_room,
            ContainerDebugStateModel.dimension == clean_dim,
        )
    ).first()

    now = _utcnow()
    created = False
    if row is None:
        row = ContainerDebugStateModel(
            id=uuid.uuid4().hex,
            room_id=clean_room,
            dimension=clean_dim,
            version=0,
            scope_mode="RADIUS",
            pos1=None,
            pos2=None,
            completed_json="[]",
            updated_by=principal.mc_name[:64] if principal.mc_name else "",
            updated_at=now,
        )
        db.add(row)
        created = True

    changed = False
    if body.op in ("mark_completed", "mark_incomplete"):
        items = _load_completed_list(row.completed_json)
        seen = set(items)
        if body.op == "mark_completed":
            for raw in body.coords:
                parsed = _parse_coord(raw)
                if parsed is None:
                    continue
                if parsed not in seen:
                    seen.add(parsed)
                    items.append(parsed)
                    changed = True
            if changed:
                items = _cap_completed(items)
                row.completed_json = json.dumps(items, separators=(",", ":"))
        else:
            remove_set = {p for raw in body.coords if (p := _parse_coord(raw)) is not None}
            if remove_set:
                new_items = [c for c in items if c not in remove_set]
                if len(new_items) != len(items):
                    row.completed_json = json.dumps(new_items, separators=(",", ":"))
                    changed = True

    elif body.op == "clear_completed":
        if row.completed_json and row.completed_json != "[]":
            row.completed_json = "[]"
            changed = True

    elif body.op == "set_box":
        new_pos1 = None if body.pos1 is None or not str(body.pos1).strip() else _parse_coord(body.pos1)
        new_pos2 = None if body.pos2 is None or not str(body.pos2).strip() else _parse_coord(body.pos2)
        if body.pos1 is not None and str(body.pos1).strip() and new_pos1 is None:
            raise _error("bad_request", "pos1 坐标格式非法", 400)
        if body.pos2 is not None and str(body.pos2).strip() and new_pos2 is None:
            raise _error("bad_request", "pos2 坐标格式非法", 400)
        new_mode = body.scopeMode if body.scopeMode is not None else row.scope_mode
        if row.pos1 != new_pos1 or row.pos2 != new_pos2 or row.scope_mode != new_mode:
            row.pos1 = new_pos1
            row.pos2 = new_pos2
            row.scope_mode = new_mode or "RADIUS"
            changed = True

    elif body.op == "set_scope_mode":
        if body.scopeMode is None:
            raise _error("bad_request", "缺少 scopeMode", 400)
        if row.scope_mode != body.scopeMode:
            row.scope_mode = body.scopeMode
            changed = True

    if changed or created:
        if changed:
            row.version = int(row.version or 0) + 1
        row.updated_by = principal.mc_name[:64] if principal.mc_name else ""
        row.updated_at = now
        db.commit()
        db.refresh(row)

    return _to_response(clean_room, clean_dim, row, changed=True)
