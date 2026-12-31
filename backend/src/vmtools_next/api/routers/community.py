"""芒果方块链接整合页 & 我的 Mod 下载/更新公告 API。

公开读接口（访客免登录可浏览）：
    GET    /api/community/mango-links
    GET    /api/community/mods
    GET    /api/community/mod-announcements         （支持 ?mod_id= 可选过滤）

登录接口（需已登录且账号已审批，未登录返回 401）：
    GET    /api/community/mods/download/{filename}  （带单 IP 限流：每小时 3 次 / 每 24 小时 6 次）
    HEAD   /api/community/mods/download/{filename}  （探活不计次，同样需登录）

管理接口（仅 admin / site_admin，非管理员 403）：
    POST   /api/community/mango-links
    PUT    /api/community/mango-links/{link_id}
    DELETE /api/community/mango-links/{link_id}
    POST   /api/community/mods
    PUT    /api/community/mods/{mod_id}
    DELETE /api/community/mods/{mod_id}
    POST   /api/community/mods/upload               （仅允许 .jar / .zip，存 backend/data/mods/）
    POST   /api/community/mod-announcements
    PUT    /api/community/mod-announcements/{announcement_id}
    DELETE /api/community/mod-announcements/{announcement_id}
"""
from __future__ import annotations

import math
import re
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from vmtools_next.api.deps import get_current_user, get_db, require_admin
from vmtools_next.data.models.community import (
    MangoLinkModel,
    ModAnnouncementModel,
    ModItemModel,
)
from vmtools_next.infra.logging import get_logger

logger = get_logger("api.community")
router = APIRouter(prefix="/api/community", tags=["community"])

# backend/data/mods（置于 /static 之外，避免绕过单 IP 下载限流直接拉取文件）
_BACKEND_DIR = Path(__file__).resolve().parent.parent.parent.parent.parent
_MODS_UPLOAD_DIR = _BACKEND_DIR / "data" / "mods"
_DOWNLOAD_URL_PREFIX = "/api/community/mods/download/"
_ALLOWED_MOD_EXT = {".jar", ".zip"}
_MAX_MOD_SIZE = 100 * 1024 * 1024  # 100MB
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.(?:jar|zip)$")

# ── 单 IP 下载限流（滑动时间窗，线程安全，防内存膨胀） ──
_MOD_DL_HOURLY_LIMIT = 3
_MOD_DL_DAILY_LIMIT = 6
_HOUR_SECONDS = 3600.0
_DAY_SECONDS = 86400.0
_MOD_DL_MAX_IPS = 10000
_MOD_DL_LOCK = threading.Lock()
_MOD_DL_HISTORY: dict[str, deque[float]] = {}


def _check_mod_download_rate_limit(client_ip: str) -> None:
    """检查并记录单 IP 下载次数；超限时抛 429 并附带 Retry-After。"""
    ip = (client_ip or "unknown").strip() or "unknown"
    now = time.monotonic()
    with _MOD_DL_LOCK:
        # 字典超限时按过期时间淘汰旧 IP，不清空他人计数
        if len(_MOD_DL_HISTORY) >= _MOD_DL_MAX_IPS and ip not in _MOD_DL_HISTORY:
            for k in list(_MOD_DL_HISTORY.keys()):
                dq_old = _MOD_DL_HISTORY[k]
                while dq_old and now - dq_old[0] >= _DAY_SECONDS:
                    dq_old.popleft()
                if not dq_old:
                    _MOD_DL_HISTORY.pop(k, None)
            if len(_MOD_DL_HISTORY) >= _MOD_DL_MAX_IPS:
                raise HTTPException(
                    status_code=429,
                    detail="当前下载请求过多，请稍后再试",
                    headers={"Retry-After": "60"},
                )

        dq = _MOD_DL_HISTORY.get(ip)
        if dq is None:
            dq = deque()
            _MOD_DL_HISTORY[ip] = dq
        while dq and now - dq[0] >= _DAY_SECONDS:
            dq.popleft()

        if len(dq) >= _MOD_DL_DAILY_LIMIT:
            retry_after = max(1, math.ceil(_DAY_SECONDS - (now - dq[0])))
            hours = max(1, math.ceil(retry_after / 3600))
            raise HTTPException(
                status_code=429,
                detail=f"今日下载次数已达上限（单 IP 每 24 小时最多 {_MOD_DL_DAILY_LIMIT} 次），请在约 {hours} 小时后再试",
                headers={"Retry-After": str(retry_after)},
            )

        hour_hits = [ts for ts in dq if now - ts < _HOUR_SECONDS]
        if len(hour_hits) >= _MOD_DL_HOURLY_LIMIT:
            retry_after = max(1, math.ceil(_HOUR_SECONDS - (now - hour_hits[0])))
            mins = max(1, math.ceil(retry_after / 60))
            raise HTTPException(
                status_code=429,
                detail=f"下载过于频繁（单 IP 每小时最多 {_MOD_DL_HOURLY_LIMIT} 次），请在约 {mins} 分钟后再试",
                headers={"Retry-After": str(retry_after)},
            )

        dq.append(now)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _validate_url(raw: str, *, allow_empty: bool = False, allow_local_mod_path: bool = False) -> str:
    """校验外链安全性：仅允许 http/https（及可选的站内限流下载路径）。"""
    url = (raw or "").strip()
    if not url:
        if allow_empty:
            return ""
        raise HTTPException(status_code=400, detail="链接地址不能为空")
    if allow_local_mod_path and url.startswith(_DOWNLOAD_URL_PREFIX):
        fname = url[len(_DOWNLOAD_URL_PREFIX):]
        if _SAFE_FILENAME_RE.match(fname) and ".." not in fname:
            return url
        raise HTTPException(status_code=400, detail="非法的站内 Mod 下载路径")
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        detail = (
            f"链接必须以 http:// 或 https:// 开头（或为站内 {_DOWNLOAD_URL_PREFIX} 路径）"
            if allow_local_mod_path
            else "链接必须以 http:// 或 https:// 开头"
        )
        raise HTTPException(status_code=400, detail=detail)
    return url


def _format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


# ──────────────────────────────────────────────
# Pydantic schemas
# ──────────────────────────────────────────────

class MangoLinkCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)
    url: str = Field(..., min_length=1, max_length=1000)
    category: str = Field("常用站点", max_length=50)
    description: str = Field("", max_length=1000)
    tag: str = Field("", max_length=32)
    sort_order: int = 0


class MangoLinkUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=100)
    url: Optional[str] = Field(None, min_length=1, max_length=1000)
    category: Optional[str] = Field(None, max_length=50)
    description: Optional[str] = Field(None, max_length=1000)
    tag: Optional[str] = Field(None, max_length=32)
    sort_order: Optional[int] = None


class ModItemCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    summary: str = Field("", max_length=2000)
    latest_version: str = Field("", max_length=40)
    mc_version: str = Field("", max_length=40)
    loader: str = Field("Fabric", max_length=40)
    download_url: str = Field("", max_length=1000)
    repo_url: str = Field("", max_length=1000)
    file_size: str = Field("", max_length=40)
    sort_order: int = 0


class ModItemUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    summary: Optional[str] = Field(None, max_length=2000)
    latest_version: Optional[str] = Field(None, max_length=40)
    mc_version: Optional[str] = Field(None, max_length=40)
    loader: Optional[str] = Field(None, max_length=40)
    download_url: Optional[str] = Field(None, max_length=1000)
    repo_url: Optional[str] = Field(None, max_length=1000)
    file_size: Optional[str] = Field(None, max_length=40)
    sort_order: Optional[int] = None


class ModAnnouncementCreate(BaseModel):
    mod_id: Optional[str] = Field(None, max_length=64)
    title: str = Field(..., min_length=1, max_length=150)
    version: str = Field("", max_length=40)
    content: str = Field("", max_length=20000)
    pinned: bool = False


class ModAnnouncementUpdate(BaseModel):
    mod_id: Optional[str] = Field(None, max_length=64)
    title: Optional[str] = Field(None, min_length=1, max_length=150)
    version: Optional[str] = Field(None, max_length=40)
    content: Optional[str] = Field(None, max_length=20000)
    pinned: Optional[bool] = None


def _serialize_link(row: MangoLinkModel) -> dict:
    return {
        "id": row.id,
        "title": row.title,
        "url": row.url,
        "category": row.category or "常用站点",
        "description": row.description or "",
        "tag": row.tag or "",
        "sort_order": row.sort_order or 0,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _serialize_mod(row: ModItemModel) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "summary": row.summary or "",
        "latest_version": row.latest_version or "",
        "mc_version": row.mc_version or "",
        "loader": row.loader or "",
        "download_url": row.download_url or "",
        "repo_url": row.repo_url or "",
        "file_size": row.file_size or "",
        "sort_order": row.sort_order or 0,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _serialize_announcement(row: ModAnnouncementModel) -> dict:
    return {
        "id": row.id,
        "mod_id": row.mod_id or None,
        "title": row.title,
        "version": row.version or "",
        "content": row.content or "",
        "pinned": bool(row.pinned),
        "published_at": _iso(row.published_at),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


# ──────────────────────────────────────────────
# 芒果方块链接导航
# ──────────────────────────────────────────────

@router.get("/mango-links")
def list_mango_links(db: Session = Depends(get_db)):
    rows = (
        db.query(MangoLinkModel)
        .order_by(MangoLinkModel.sort_order.asc(), MangoLinkModel.created_at.asc())
        .all()
    )
    return {"items": [_serialize_link(r) for r in rows]}


@router.post("/mango-links")
def create_mango_link(
    payload: MangoLinkCreate,
    db: Session = Depends(get_db),
    _admin=Depends(require_admin),
):
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="链接名称不能为空")
    row = MangoLinkModel(
        id=uuid.uuid4().hex,
        title=title,
        url=_validate_url(payload.url),
        category=(payload.category or "").strip() or "常用站点",
        description=(payload.description or "").strip(),
        tag=(payload.tag or "").strip(),
        sort_order=payload.sort_order,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_link(row)


@router.put("/mango-links/{link_id}")
def update_mango_link(
    link_id: str,
    payload: MangoLinkUpdate,
    db: Session = Depends(get_db),
    _admin=Depends(require_admin),
):
    row = db.query(MangoLinkModel).filter(MangoLinkModel.id == link_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="链接不存在")
    if payload.title is not None:
        title = payload.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="链接名称不能为空")
        row.title = title
    if payload.url is not None:
        row.url = _validate_url(payload.url)
    if payload.category is not None:
        row.category = payload.category.strip() or "常用站点"
    if payload.description is not None:
        row.description = payload.description.strip()
    if payload.tag is not None:
        row.tag = payload.tag.strip()
    if payload.sort_order is not None:
        row.sort_order = payload.sort_order
    row.updated_at = _now()
    db.commit()
    db.refresh(row)
    return _serialize_link(row)


@router.delete("/mango-links/{link_id}")
def delete_mango_link(
    link_id: str,
    db: Session = Depends(get_db),
    _admin=Depends(require_admin),
):
    row = db.query(MangoLinkModel).filter(MangoLinkModel.id == link_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="链接不存在")
    db.delete(row)
    db.commit()
    return {"ok": True}


# ──────────────────────────────────────────────
# 我的 Mod 列表与安装包上传
# ──────────────────────────────────────────────

@router.get("/mods")
def list_mods(db: Session = Depends(get_db)):
    rows = (
        db.query(ModItemModel)
        .order_by(ModItemModel.sort_order.asc(), ModItemModel.created_at.asc())
        .all()
    )
    return {"items": [_serialize_mod(r) for r in rows]}


@router.post("/mods")
def create_mod(
    payload: ModItemCreate,
    db: Session = Depends(get_db),
    _admin=Depends(require_admin),
):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Mod 名称不能为空")
    row = ModItemModel(
        id=uuid.uuid4().hex,
        name=name,
        summary=(payload.summary or "").strip(),
        latest_version=(payload.latest_version or "").strip(),
        mc_version=(payload.mc_version or "").strip(),
        loader=(payload.loader or "").strip() or "Fabric",
        download_url=_validate_url(payload.download_url, allow_empty=True, allow_local_mod_path=True),
        repo_url=_validate_url(payload.repo_url, allow_empty=True),
        file_size=(payload.file_size or "").strip(),
        sort_order=payload.sort_order,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_mod(row)


@router.put("/mods/{mod_id}")
def update_mod(
    mod_id: str,
    payload: ModItemUpdate,
    db: Session = Depends(get_db),
    _admin=Depends(require_admin),
):
    row = db.query(ModItemModel).filter(ModItemModel.id == mod_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Mod 不存在")
    if payload.name is not None:
        name = payload.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Mod 名称不能为空")
        row.name = name
    if payload.summary is not None:
        row.summary = payload.summary.strip()
    if payload.latest_version is not None:
        row.latest_version = payload.latest_version.strip()
    if payload.mc_version is not None:
        row.mc_version = payload.mc_version.strip()
    if payload.loader is not None:
        row.loader = payload.loader.strip()
    if payload.download_url is not None:
        row.download_url = _validate_url(payload.download_url, allow_empty=True, allow_local_mod_path=True)
    if payload.repo_url is not None:
        row.repo_url = _validate_url(payload.repo_url, allow_empty=True)
    if payload.file_size is not None:
        row.file_size = payload.file_size.strip()
    if payload.sort_order is not None:
        row.sort_order = payload.sort_order
    row.updated_at = _now()
    db.commit()
    db.refresh(row)
    return _serialize_mod(row)


@router.delete("/mods/{mod_id}")
def delete_mod(
    mod_id: str,
    db: Session = Depends(get_db),
    _admin=Depends(require_admin),
):
    row = db.query(ModItemModel).filter(ModItemModel.id == mod_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Mod 不存在")
    # 解除公告关联，不误删历史公告
    db.query(ModAnnouncementModel).filter(ModAnnouncementModel.mod_id == mod_id).update(
        {ModAnnouncementModel.mod_id: None}
    )
    db.delete(row)
    db.commit()
    return {"ok": True}


@router.post("/mods/upload")
async def upload_mod_file(
    file: UploadFile = File(...),
    _admin=Depends(require_admin),
):
    """上传 Mod 安装包（仅限 .jar / .zip，上限 100MB），返回站内下载地址。"""
    orig_name = Path(file.filename or "mod.jar").name
    ext = Path(orig_name).suffix.lower()
    if ext not in _ALLOWED_MOD_EXT:
        raise HTTPException(status_code=400, detail="仅支持上传 .jar 或 .zip 文件")

    stem = _SAFE_NAME_RE.sub("_", Path(orig_name).stem).strip("._-") or "mod"
    stem = stem[:80]
    save_name = f"{uuid.uuid4().hex[:8]}_{stem}{ext}"

    _MODS_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest = _MODS_UPLOAD_DIR / save_name

    size = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > _MAX_MOD_SIZE:
                    out.close()
                    dest.unlink(missing_ok=True)
                    raise HTTPException(status_code=413, detail="文件超过 100MB 上限")
                out.write(chunk)
    except HTTPException:
        raise
    except Exception as exc:
        dest.unlink(missing_ok=True)
        logger.warning("Mod upload failed: {}", exc)
        raise HTTPException(status_code=500, detail="上传保存失败")

    return {
        "url": f"{_DOWNLOAD_URL_PREFIX}{save_name}",
        "filename": save_name,
        "size_bytes": size,
        "size_label": _format_size(size),
    }


def _serve_mod_download(filename: str, request: Request, *, count_rate_limit: bool) -> FileResponse:
    """校验文件名并输出站内托管的 Mod 安装包（仅 GET 计入单 IP 限流）。"""
    if not _SAFE_FILENAME_RE.match(filename) or ".." in filename:
        raise HTTPException(status_code=400, detail="非法文件名")

    base_dir = _MODS_UPLOAD_DIR.resolve()
    target = (base_dir / filename).resolve()
    if target.parent != base_dir or not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")

    if count_rate_limit:
        client_ip = request.client.host if request.client else "unknown"
        _check_mod_download_rate_limit(client_ip)

    return FileResponse(
        path=str(target),
        media_type="application/octet-stream",
        filename=filename,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/mods/download/{filename}")
def download_mod_file(
    filename: str,
    request: Request,
    _user=Depends(get_current_user),
):
    """需登录下载站内托管的 Mod 安装包（单 IP：每小时 3 次 / 每 24 小时 6 次）。"""
    return _serve_mod_download(filename, request, count_rate_limit=True)


@router.head("/mods/download/{filename}")
def head_mod_file(
    filename: str,
    request: Request,
    _user=Depends(get_current_user),
):
    """需登录探活站内托管的 Mod 安装包（不消耗下载配额）。"""
    return _serve_mod_download(filename, request, count_rate_limit=False)


# ──────────────────────────────────────────────
# Mod 更新公告 / 版本日志
# ──────────────────────────────────────────────

@router.get("/mod-announcements")
def list_mod_announcements(
    mod_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    q = db.query(ModAnnouncementModel)
    if mod_id:
        q = q.filter(ModAnnouncementModel.mod_id == mod_id)
    rows = q.order_by(
        ModAnnouncementModel.pinned.desc(),
        ModAnnouncementModel.published_at.desc(),
        ModAnnouncementModel.created_at.desc(),
    ).all()
    return {"items": [_serialize_announcement(r) for r in rows]}


@router.post("/mod-announcements")
def create_mod_announcement(
    payload: ModAnnouncementCreate,
    db: Session = Depends(get_db),
    _admin=Depends(require_admin),
):
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="公告标题不能为空")
    mod_id = (payload.mod_id or "").strip() or None
    if mod_id is not None:
        exists = db.query(ModItemModel.id).filter(ModItemModel.id == mod_id).first()
        if not exists:
            raise HTTPException(status_code=400, detail="关联的 Mod 不存在")
    now = _now()
    row = ModAnnouncementModel(
        id=uuid.uuid4().hex,
        mod_id=mod_id,
        title=title,
        version=(payload.version or "").strip(),
        content=(payload.content or "").strip(),
        pinned=bool(payload.pinned),
        published_at=now,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _serialize_announcement(row)


@router.put("/mod-announcements/{announcement_id}")
def update_mod_announcement(
    announcement_id: str,
    payload: ModAnnouncementUpdate,
    db: Session = Depends(get_db),
    _admin=Depends(require_admin),
):
    row = (
        db.query(ModAnnouncementModel)
        .filter(ModAnnouncementModel.id == announcement_id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="公告不存在")
    if "mod_id" in payload.model_fields_set:
        mod_id = (payload.mod_id or "").strip() or None
        if mod_id is not None:
            exists = db.query(ModItemModel.id).filter(ModItemModel.id == mod_id).first()
            if not exists:
                raise HTTPException(status_code=400, detail="关联的 Mod 不存在")
        row.mod_id = mod_id
    if payload.title is not None:
        title = payload.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="公告标题不能为空")
        row.title = title
    if payload.version is not None:
        row.version = payload.version.strip()
    if payload.content is not None:
        row.content = payload.content.strip()
    if payload.pinned is not None:
        row.pinned = bool(payload.pinned)
    row.updated_at = _now()
    db.commit()
    db.refresh(row)
    return _serialize_announcement(row)


@router.delete("/mod-announcements/{announcement_id}")
def delete_mod_announcement(
    announcement_id: str,
    db: Session = Depends(get_db),
    _admin=Depends(require_admin),
):
    row = (
        db.query(ModAnnouncementModel)
        .filter(ModAnnouncementModel.id == announcement_id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="公告不存在")
    db.delete(row)
    db.commit()
    return {"ok": True}
