"""Printer API routes — mf 打印机（投影自动建造）控制面。

通过插件管理器拿到内置 ``printer`` 插件，调用其 start_print / stop_print /
printer_status 等方法，驱动 mineflayer bot 进程内的打印引擎。

接口：
    GET  /api/printer/status?bot_id=xxx      查询打印进度/状态
    POST /api/printer/start                   解析投影并启动打印
    POST /api/printer/stop                    停止
    POST /api/printer/pause                   暂停
    POST /api/printer/resume                  继续
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional

from vmtools_next.api.deps import require_admin

router = APIRouter(prefix="/api/printer", tags=["printer"])

PRINTER_PLUGIN_NAME = "printer"


class StartRequest(BaseModel):
    bot_id: Optional[str] = None
    # 多 bot 分区并行：给出 >1 个 bot_id 时，后端自动把目标按 z 轴均分给多台 bot 同时建造
    bot_ids: Optional[list[str]] = None
    litematic_path: Optional[str] = None
    origin: Optional[dict] = None
    engine_config: Optional[dict] = None


class BotRequest(BaseModel):
    bot_id: Optional[str] = None


def _printer_plugin():
    from vmtools_next.main import get_plugin_manager
    pm = get_plugin_manager()
    if pm is None:
        raise HTTPException(status_code=503, detail="插件管理器不可用")
    plugin = pm.plugins.get(PRINTER_PLUGIN_NAME)
    if plugin is None:
        raise HTTPException(status_code=404, detail="printer 插件未加载")
    if not pm.is_enabled(PRINTER_PLUGIN_NAME):
        raise HTTPException(status_code=403, detail="printer 插件未启用")
    return plugin


@router.get("/status")
async def printer_status(bot_id: Optional[str] = None, user=Depends(require_admin)):
    """查询打印机状态/进度。bot_id 省略时用插件配置里的 bot_id。"""
    plugin = _printer_plugin()
    try:
        return await plugin.printer_status(bot_id=bot_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"查询失败: {exc}")


@router.post("/start")
async def printer_start(body: StartRequest, user=Depends(require_admin)):
    """解析 .litematic 投影并启动打印。

    单 bot::

        POST /api/printer/start
        {"bot_id":"mf-001","litematic_path":"/opt/uploads/demo.litematic","origin":{"x":100,"y":64,"z":-200}}

    多 bot 分区并行（>1 个 bot_ids，自动按 z 轴均分给多台同时建造）::

        POST /api/printer/start
        {"bot_ids":["mf-001","mf-002","mf-045"],"litematic_path":"/opt/uploads/demo.litematic","origin":{"x":100,"y":64,"z":-200}}
    """
    plugin = _printer_plugin()
    try:
        return await plugin.start_print(
            bot_id=body.bot_id,
            litematic_path=body.litematic_path,
            origin=body.origin,
            engine_config=body.engine_config,
            bot_ids=body.bot_ids,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"启动失败: {exc}")


@router.post("/stop")
async def printer_stop(body: BotRequest, user=Depends(require_admin)):
    plugin = _printer_plugin()
    try:
        return await plugin.stop_print(bot_id=body.bot_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"停止失败: {exc}")


@router.post("/pause")
async def printer_pause(body: BotRequest, user=Depends(require_admin)):
    plugin = _printer_plugin()
    try:
        return await plugin.pause_print(bot_id=body.bot_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"暂停失败: {exc}")


@router.post("/resume")
async def printer_resume(body: BotRequest, user=Depends(require_admin)):
    plugin = _printer_plugin()
    try:
        return await plugin.resume_print(bot_id=body.bot_id)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"继续失败: {exc}")
