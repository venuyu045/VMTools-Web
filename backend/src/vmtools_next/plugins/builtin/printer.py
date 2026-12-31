"""Printer Plugin — mf 投影自动建造打印机（移植自 litematica-printer/Hana）。

把 Litematica 投影（.litematic）解析成「世界坐标 + 期望方块」的目标集合，
分块下发给 bot 进程内的 printer_engine，由引擎在交互范围内逐格放置并校验。
本插件负责：读取配置、解析投影、下发任务、启动/停止、订阅进度事件。

设计说明（与 mod 的对应关系见 docs/dev/litematica-printer拆解与mf打印机插件方案.md）：
  - 解析：复用 adapters/litematica/litematica_parser（ParsedProjection.layers 为 0-based
    相对坐标）→ 本插件加 origin 转世界坐标。
  - 执行：printer_engine（mineflayer-bots/printer/）负责扫描/排序/放置/校验/材料切换。
  - 材料补给：本插件只做「下发 + 监控」；缺料通过 printer_missing_material 事件暴露，
    由后续的补给模块（仓库/潜影盒）处理，避免与地图画补给逻辑耦合。

配置（plugin_states 持久化）::

    {
      "bot_id": "",                # 目标 mf bot 实例 id
      "litematic_path": "",        # .litematic 文件绝对路径（后端可读）
      "origin": {"x": 0, "y": 64, "z": 0},  # 投影相对原点(0,0,0)对应的世界坐标
      "range": 4,                  # 放置半径（格）
      "blocksPerTick": 8,          # 每 tick 有效放置块数
      "verify": true,              # 放置后世界校验
      "autoAdvance": false,        # 范围内无目标时自动寻路靠近最近目标（启发式）
      "chunk_size": 20000,         # 每块下发的目标数
      "start_on_bot_ready": false  # bot 上线后自动开始（需已配置 path+origin）
    }
"""
from __future__ import annotations

import asyncio
from typing import Any, Optional

from vmtools_next.infra.logging import get_logger
from vmtools_next.plugins.base import IPlugin, PluginContext

logger = get_logger("plugins.printer")

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "打印机配置",
    "properties": {
        "bot_id": {"type": "string", "title": "目标 Bot 实例 ID", "description": "要执行打印的 mineflayer 实例 id"},
        "litematic_path": {"type": "string", "title": "投影文件路径", "description": ".litematic 文件的绝对路径（后端可读）"},
        "origin": {
            "type": "object",
            "title": "投影原点（世界坐标）",
            "description": "投影相对坐标(0,0,0)对应的世界坐标；务必对准服务器里实际位置",
            "properties": {
                "x": {"type": "integer", "title": "X"},
                "y": {"type": "integer", "title": "Y"},
                "z": {"type": "integer", "title": "Z"},
            },
        },
        "range": {"type": "integer", "title": "放置半径（格）", "minimum": 1, "maximum": 6},
        "blocksPerTick": {"type": "integer", "title": "每 tick 放置块数", "minimum": 1, "maximum": 64},
        "verify": {"type": "boolean", "title": "放置后校验"},
        "autoAdvance": {"type": "boolean", "title": "自动靠近（启发式）"},
        "chunk_size": {"type": "integer", "title": "每块下发目标数", "minimum": 1000, "maximum": 100000},
        "start_on_bot_ready": {"type": "boolean", "title": "bot 上线自动开始"},
        "use_coordinator": {
            "type": "boolean",
            "title": "启用连续建造协调器",
            "description": "开启后由后端把 bot 依次挪到覆盖锚点，让引擎连续建造（要求目标附近有可站立地面/邻格）",
        },
        "skip_blocks": {
            "type": "array",
            "title": "跳过方块（PRINT_SKIP）",
            "description": "命中这些方块 id 的目标直接跳过（不放置、不算失败），如 bedrock/water",
            "items": {"type": "string"},
        },
        "allow_replace": {
            "type": "boolean",
            "title": "允许先挖后放（PRINT_REPLACE）",
            "description": "目标格有错误实体方块时先挖掉再放；破坏性，默认关",
        },
        "supply_containers": {
            "type": "array",
            "title": "补给容器坐标",
            "description": "缺料时依次尝试从这些容器取货（可选）",
            "items": {
                "type": "object",
                "properties": {
                    "x": {"type": "integer", "title": "X"},
                    "y": {"type": "integer", "title": "Y"},
                    "z": {"type": "integer", "title": "Z"},
                },
            },
        },
    },
}

DEFAULT_CONFIG: dict = {
    "bot_id": "",
    "litematic_path": "",
    "origin": {"x": 0, "y": 64, "z": 0},
    "range": 4,
    "blocksPerTick": 8,
    "verify": True,
    "autoAdvance": False,
    "chunk_size": 20000,
    "start_on_bot_ready": False,
    "supply_containers": [],
    "use_coordinator": False,
    "skip_blocks": [],
    "allow_replace": False,
}


_TRUE_STRINGS = {"true", "1", "yes", "on"}
_FALSE_STRINGS = {"false", "0", "no", "off", ""}


def _to_bool(v: Any, default: bool = False) -> bool:
    """稳健的布尔解析。

    apply_config 里持久化配置可能把布尔写成字符串（如 "false"），
    直接 ``bool("false")`` 会得到 True。这里显式识别常见的真假字面量，
    其余（以及无法判断的类型）按 ``bool(v)`` 兜底，None 回退到 ``default``。
    """
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    if isinstance(v, str):
        s = v.strip().lower()
        if s in _TRUE_STRINGS:
            return True
        if s in _FALSE_STRINGS:
            return False
        return bool(s)
    return bool(v)


def _to_int_clamped(v: Any, default: int, lo: int, hi: int) -> int:
    """把数值安全转成整数并 clamp 到 [lo, hi]；None/非数字 → default，不抛异常。"""
    if v is None:
        return default
    try:
        # bool 是 int 子类，int(True)=1，按数值处理即可（不抛异常）。
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _to_int(v: Any, default: int = 0) -> int:
    """把数值安全转成整数（不做范围限制）；None/非数字 → default，不抛异常。

    用于 origin 世界坐标等「可为负、可很大、无固定范围」的整数，
    防止持久化里混入脏数据（如 "abc"）导致 int() 抛 ValueError 使 apply_config 崩溃。
    """
    if v is None:
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _split_block_state(block_state: str) -> tuple[str, Optional[dict]]:
    """把 'minecraft:oak_stairs[facing=north,half=bottom]' 拆成 (name, props|None)。"""
    if not block_state:
        return ("minecraft:air", None)
    s = str(block_state).strip()
    if s.endswith("]") and "[" in s:
        name, prop_str = s[:-1].split("[", 1)
        props: dict = {}
        for kv in prop_str.split(","):
            if "=" in kv:
                k, v = kv.split("=", 1)
                props[k.strip()] = v.strip()
        return (name.strip(), props or None)
    return (s, None)


class Plugin(IPlugin):
    """mf 打印机插件（engine=mineflayer）。"""

    name = "printer"
    version = "1.1.0"
    engine = "mineflayer"
    description = "投影自动建造打印机：解析 .litematic → mf bot 逐格放置（移植自 litematica-printer/Hana）"

    config_schema = CONFIG_SCHEMA
    default_config = dict(DEFAULT_CONFIG)

    def __init__(self) -> None:
        self._context: Optional[PluginContext] = None
        self._enabled = True
        self._config: dict = dict(DEFAULT_CONFIG)
        self._tasks: dict[str, asyncio.Task] = {}
        self._auto_started: set[str] = set()
        self._coord_tasks: dict[str, asyncio.Task] = {}
        # 地图画承接（2026-12-09）：bot_id → build task_id 映射，用于 printer 事件
        # 额外按 build_{task_id} room 定向推送（全局广播保留以兼容 PrinterView）。
        self._bot_task: dict[str, str] = {}

    # ── 生命周期 ──
    async def load(self, context: PluginContext) -> None:
        self._context = context

    def apply_config(self, config: dict) -> None:
        cfg = dict(DEFAULT_CONFIG)
        for k, v in (config or {}).items():
            if k in cfg:
                cfg[k] = v
        # origin 规范化：非数字/None 安全回退为 0（防止持久化脏数据导致 int() 抛 ValueError）
        origin = cfg.get("origin")
        if not isinstance(origin, dict):
            origin = {}
        cfg["origin"] = {
            "x": _to_int(origin.get("x", 0), 0),
            "y": _to_int(origin.get("y", 0), 0),
            "z": _to_int(origin.get("z", 0), 0),
        }
        # supply_containers 规范化
        sc = cfg.get("supply_containers")
        if isinstance(sc, list):
            cleaned = []
            for c in sc:
                if isinstance(c, dict):
                    try:
                        cleaned.append({"x": int(c.get("x", 0)), "y": int(c.get("y", 0)), "z": int(c.get("z", 0))})
                    except (TypeError, ValueError):
                        continue
            cfg["supply_containers"] = cleaned
        else:
            cfg["supply_containers"] = []
        # skip_blocks 规范化
        sb = cfg.get("skip_blocks")
        cfg["skip_blocks"] = [str(x) for x in sb if x] if isinstance(sb, list) else []
        # 字符串字段：确保是 str（None→""，其它→str()），避免后续拼接/比较异常
        cfg["bot_id"] = "" if cfg.get("bot_id") is None else str(cfg.get("bot_id"))
        cfg["litematic_path"] = "" if cfg.get("litematic_path") is None else str(cfg.get("litematic_path"))
        # 数值字段：安全转 int 并按 config_schema 边界 clamp，非法/None 回退默认值
        cfg["range"] = _to_int_clamped(cfg.get("range"), 4, 1, 6)
        cfg["blocksPerTick"] = _to_int_clamped(cfg.get("blocksPerTick"), 8, 1, 64)
        cfg["chunk_size"] = _to_int_clamped(cfg.get("chunk_size"), 20000, 1000, 100000)
        # 布尔字段：统一稳健解析，避免字符串 "false" 被 bool() 误判为 True
        cfg["verify"] = _to_bool(cfg.get("verify"), True)
        cfg["autoAdvance"] = _to_bool(cfg.get("autoAdvance"), False)
        cfg["start_on_bot_ready"] = _to_bool(cfg.get("start_on_bot_ready"), False)
        cfg["use_coordinator"] = _to_bool(cfg.get("use_coordinator"), False)
        cfg["allow_replace"] = _to_bool(cfg.get("allow_replace"), False)
        self._config = cfg
        logger.info("printer config applied (bot_id={!r}, path={!r}, origin={})",
                    cfg.get("bot_id"), cfg.get("litematic_path"), cfg.get("origin"))

    async def start(self) -> None:
        self._enabled = True
        logger.info("printer started")

    async def stop(self) -> None:
        self._enabled = False
        for task in list(self._tasks.values()):
            task.cancel()
        self._tasks.clear()
        # 取消协调器后台任务
        for task in list(self._coord_tasks.values()):
            task.cancel()
        self._coord_tasks.clear()
        # 尝试停止所有正在打印的 bot
        try:
            for bot_id in list(self._auto_started):
                client = self._context.pool.get_client(bot_id) if self._context else None
                if client and client.is_connected:
                    await client.printer_stop()
        except Exception as exc:
            logger.warning("printer stop error: {}", exc)
        self._auto_started.clear()

    async def reload(self) -> None:
        await self.load(self._context)

    # ── 地图画承接：bot→task 绑定（printer 事件定向 room 推送用） ──
    def bind_task(self, bot_id: str, task_id: str) -> None:
        if bot_id and task_id:
            self._bot_task[bot_id] = task_id

    def unbind_task(self, bot_id: str) -> None:
        self._bot_task.pop(bot_id, None)

    # ── 事件订阅 ──
    async def on_event(self, event_type: str, payload: dict) -> None:
        if not self._enabled:
            return
        bot_id = (payload or {}).get("bot_id") or ""
        # 打印机事件 → 实时广播到 Socket.IO（前端订阅替代轮询）
        if event_type.startswith("printer_"):
            try:
                from vmtools_next.data.db import sio as _sio
                _tid = self._bot_task.get(bot_id)
                _pl = payload
                if _tid:
                    _pl = {**(payload or {}), "task_id": _tid}
                # 全局广播：保持原行为（PrinterView 订阅全局 printer_* 不受影响）
                await _sio.emit(event_type, _pl)
                if _tid:
                    # 地图画承接：额外按 build_{task_id} room 定向推送（房间成员已在 join 时 admin 门禁）
                    await _sio.emit(event_type, _pl, room=f"build_{_tid}")
                payload = _pl
            except Exception as exc:
                logger.debug("emit printer socket event failed: {}", exc)
        if event_type == "printer_progress":
            st = payload
            logger.debug("Bot {} 打印进度 {}/{} remaining={}", bot_id, st.get("done"), st.get("total"), st.get("remaining"))
        elif event_type == "printer_completed":
            logger.info("Bot {} 打印完成：{}", bot_id, payload)
        elif event_type == "printer_missing_material":
            logger.warning("Bot {} 缺料：{}（{} 次）", bot_id, payload.get("item"), payload.get("count"))
        elif event_type == "printer_error":
            logger.error("Bot {} 打印引擎异常：{}", bot_id, payload.get("error"))
        elif event_type == "bot_ready" and self._config.get("start_on_bot_ready"):
            target = self._config.get("bot_id") or bot_id
            if bot_id == target and bot_id not in self._auto_started:
                self._auto_started.add(bot_id)
                self._schedule_start(bot_id)

    def _schedule_start(self, bot_id: str) -> None:
        async def _run() -> None:
            try:
                await asyncio.sleep(3.0)  # 等 bot 稳定
                res = await self.start_print(bot_id=bot_id)
                logger.info("Bot {} 自动开始打印：{}", bot_id, res)
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.error("Bot {} 自动打印失败：{}", bot_id, exc)
            finally:
                if self._tasks.get(bot_id) is asyncio.current_task():
                    self._tasks.pop(bot_id, None)

        old = self._tasks.get(bot_id)
        if old and not old.done():
            old.cancel()
        self._tasks[bot_id] = asyncio.ensure_future(_run())

    # ── 供外部 API 调用的核心方法 ──
    async def start_print(self, bot_id: str | None = None,
                          litematic_path: str | None = None,
                          origin: dict | None = None,
                          engine_config: dict | None = None,
                          bot_ids: list[str] | None = None) -> dict:
        """解析投影 → （单 bot 直接 / 多 bot 分区并行）分块下发 → 启动打印。

        - ``bot_ids`` 长度 > 1 时：把目标按 z 轴均分给多台 bot，各自加载自己那一片并启动，
          再由各 bot 的协调器驱动移动 → 真正的多 bot 并行建造。
        - 只给 ``bot_id``（或都不给、用配置）时：单 bot 全量建造（兼容旧用法）。
        """
        litematic_path = litematic_path or self._config.get("litematic_path") or ""
        origin = origin or self._config.get("origin") or {"x": 0, "y": 0, "z": 0}
        if not litematic_path:
            return {"success": False, "error": "未配置 litematic_path"}

        # 解析 bot 列表：bot_ids 优先，其次 bot_id，其次配置里的 bot_id
        ids = [b for b in (bot_ids or []) if b]
        if not ids:
            single = bot_id or self._config.get("bot_id") or ""
            if single:
                ids = [single]
        if not ids:
            return {"success": False, "error": "未配置 bot_id"}

        # 1) 解析投影（只解析一次，多 bot 复用同一份目标）
        try:
            from vmtools_next.adapters.litematica import LitematicaParser
            from vmtools_next.adapters.litematica.litematica_parser import _block_state_to_item_id
            parsed = await LitematicaParser.parse_file(litematic_path)
        except Exception as exc:
            logger.error("解析投影失败 {}: {}", litematic_path, exc)
            return {"success": False, "error": f"解析投影失败: {exc}"}

        ox = int(origin.get("x", 0) or 0)
        oy = int(origin.get("y", 0) or 0)
        oz = int(origin.get("z", 0) or 0)

        targets: list[dict] = []
        for y_rel, blocks in (parsed.layers or {}).items():
            for (rx, ry, rz, block_state) in blocks:
                name, props = _split_block_state(block_state)
                if not name or name.endswith("air"):
                    continue
                try:
                    item = _block_state_to_item_id(block_state)
                except Exception:
                    item = name
                t = {
                    "x": ox + rx,
                    "y": oy + ry,
                    "z": oz + rz,
                    "block": name,
                    "item": item,
                }
                if props:
                    t["state"] = props
                targets.append(t)
        if not targets:
            return {"success": False, "error": "投影没有可放置方块（layers 为空？）"}

        # 2) 组装引擎配置
        use_coord = bool(self._config.get("use_coordinator", False))
        if engine_config is None:
            engine_config = {
                "range": int(self._config.get("range", 4) or 4),
                "blocksPerTick": int(self._config.get("blocksPerTick", 8) or 8),
                "verify": bool(self._config.get("verify", True)),
                "autoAdvance": bool(self._config.get("autoAdvance", False)),
                "supplyContainers": list(self._config.get("supply_containers") or []),
                "skipBlocks": list(self._config.get("skip_blocks") or []),
                "allowReplace": bool(self._config.get("allow_replace", False)),
            }
        if use_coord:
            engine_config = dict(engine_config or {})
            engine_config["autoAdvance"] = False

        # 3) 单 bot 路径
        if len(ids) == 1:
            bid = ids[0]
            client = self._context.pool.get_client(bid) if self._context else None
            if client is None or not client.is_connected:
                return {"success": False, "error": f"bot {bid} 未连接"}
            return await self._load_and_start_one(bid, client, targets, engine_config, litematic_path, use_coord)

        # 4) 多 bot 分区并行路径
        from vmtools_next.core.printer_coordinator import partition_targets_rectangular
        parts = partition_targets_rectangular(targets, len(ids), axis="z")
        results = []
        all_ok = True
        for bid, part in zip(ids, parts):
            if not part:
                results.append({"bot_id": bid, "success": False, "error": "空分区（无目标）"})
                all_ok = False
                continue
            client = self._context.pool.get_client(bid) if self._context else None
            if client is None or not client.is_connected:
                results.append({"bot_id": bid, "success": False, "error": "未连接"})
                all_ok = False
                continue
            res = await self._load_and_start_one(bid, client, part, engine_config, litematic_path, use_coord)
            results.append({"bot_id": bid, **{k: res.get(k) for k in ("success", "total", "coordinator", "status", "error") if k in res}})
            all_ok = all_ok and bool(res.get("success"))
        return {"success": all_ok, "total": len(targets), "bot_count": len(ids), "bots": results}

    async def start_from_targets(self, targets: list[dict], bot_id: str | None = None,
                                 engine_config: dict | None = None,
                                 bot_ids: list[str] | None = None,
                                 name: str = "mapart") -> dict:
        """从「已是世界坐标的 targets」直接启动打印（不解析 .litematic）。

        供地图画承接层（core/map_art_printer_bridge）调用：DB 的 MapArtBlockState
        已含旋转后的世界坐标，直接喂 targets，避免重 parse 丢失旋转。
        """
        if not targets:
            return {"success": False, "error": "targets 为空"}
        ids = [b for b in (bot_ids or []) if b]
        if not ids:
            single = bot_id or self._config.get("bot_id") or ""
            if single:
                ids = [single]
        if not ids:
            return {"success": False, "error": "未配置 bot_id"}
        if engine_config is None:
            engine_config = {
                "range": int(self._config.get("range", 4) or 4),
                "blocksPerTick": int(self._config.get("blocksPerTick", 8) or 8),
                "verify": bool(self._config.get("verify", True)),
                "autoAdvance": bool(self._config.get("autoAdvance", False)),
                "supplyContainers": list(self._config.get("supply_containers") or []),
                "skipBlocks": list(self._config.get("skip_blocks") or []),
                "allowReplace": bool(self._config.get("allow_replace", False)),
            }
        if len(ids) == 1:
            bid = ids[0]
            client = self._context.pool.get_client(bid) if self._context else None
            if client is None or not client.is_connected:
                return {"success": False, "error": f"bot {bid} 未连接"}
            return await self._load_and_start_one(
                bid, client, targets, engine_config, litematic_path="", use_coord=False,
                job_name=name)
        # 多 bot 分区（地图画弃多 bot，仅兼容保留）
        from vmtools_next.core.printer_coordinator import partition_targets_rectangular
        parts = partition_targets_rectangular(targets, len(ids), axis="z")
        results = []
        all_ok = True
        for bid, part in zip(ids, parts):
            client = self._context.pool.get_client(bid) if self._context else None
            if not part or client is None or not client.is_connected:
                results.append({"bot_id": bid, "success": False, "error": "空分区或未连接"})
                all_ok = False
                continue
            res = await self._load_and_start_one(
                bid, client, part, engine_config, litematic_path="", use_coord=False,
                job_name=name)
            results.append({"bot_id": bid, "success": res.get("success")})
            all_ok = all_ok and bool(res.get("success"))
        return {"success": all_ok, "total": len(targets), "bot_count": len(ids), "bots": results}

    async def _load_and_start_one(self, bot_id: str, client, targets: list[dict],
                                  engine_config: dict, litematic_path: str, use_coord: bool,
                                  job_name: str | None = None) -> dict:
        """给单个 bot 分块下发 + 启动 + （可选）启动协调器。"""
        total = len(targets)
        chunk_size = max(1000, int(self._config.get("chunk_size", 20000) or 20000))
        logger.info("下发打印任务：bot={} 目标={} 分块={}", bot_id, total, chunk_size)
        job_title = job_name or f"litematic:{litematic_path}"
        try:
            idx = 0
            first = True
            while idx < total:
                chunk = targets[idx: idx + chunk_size]
                is_last = (idx + chunk_size) >= total
                res = await client.printer_load_job(
                    targets=chunk,
                    name=job_title,
                    begin=first,
                    append=not first,
                    commit=is_last,
                    config=engine_config,
                )
                if not res or not res.get("success"):
                    return {"success": False, "error": f"下发失败(第{idx}块): {res}"}
                first = False
                idx += chunk_size
        except Exception as exc:
            logger.error("下发打印任务失败: {}", exc)
            return {"success": False, "error": f"下发失败: {exc}"}

        try:
            start_res = await client.printer_start(config=engine_config)
            if not start_res or not start_res.get("success"):
                return {"success": False, "error": f"启动失败: {start_res}"}
        except Exception as exc:
            return {"success": False, "error": f"启动失败: {exc}"}

        self._auto_started.add(bot_id)
        coord_started = False
        if use_coord:
            self._spawn_coordinator(bot_id, client, targets)
            coord_started = True

        return {
            "success": True,
            "bot_id": bot_id,
            "total": total,
            "coordinator": coord_started,
            "status": start_res.get("status"),
        }

    def _spawn_coordinator(self, bot_id: str, client, targets: list[dict]) -> None:
        async def _run() -> None:
            try:
                from vmtools_next.core.printer_coordinator import PrinterCoordinator
                coord = PrinterCoordinator(
                    client,
                    targets,
                    range_=int(self._config.get("range", 4) or 4),
                )
                rep = await coord.run()
                logger.info(
                    "Bot {} 协调建造结束：completed={} 锚点={} 不可达={} 说明={}",
                    bot_id, rep.completed, rep.planned_anchors, len(rep.unreachable), rep.note,
                )
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.error("Bot {} 协调建造异常：{}", bot_id, exc)
            finally:
                if self._coord_tasks.get(bot_id) is asyncio.current_task():
                    self._coord_tasks.pop(bot_id, None)

        old = self._coord_tasks.get(bot_id)
        if old and not old.done():
            old.cancel()
        self._coord_tasks[bot_id] = asyncio.ensure_future(_run())

    async def stop_print(self, bot_id: str | None = None) -> dict:
        bot_id = bot_id or self._config.get("bot_id") or ""
        client = self._context.pool.get_client(bot_id) if self._context else None
        if client is None or not client.is_connected:
            return {"success": False, "error": f"bot {bot_id} 未连接"}
        self._auto_started.discard(bot_id)
        task = self._coord_tasks.pop(bot_id, None)
        if task and not task.done():
            task.cancel()
        return await client.printer_stop()

    async def printer_status(self, bot_id: str | None = None) -> dict:
        bot_id = bot_id or self._config.get("bot_id") or ""
        client = self._context.pool.get_client(bot_id) if self._context else None
        if client is None or not client.is_connected:
            return {"success": False, "error": f"bot {bot_id} 未连接"}
        return await client.printer_status()

    async def pause_print(self, bot_id: str | None = None) -> dict:
        bot_id = bot_id or self._config.get("bot_id") or ""
        client = self._context.pool.get_client(bot_id) if self._context else None
        if client is None or not client.is_connected:
            return {"success": False, "error": f"bot {bot_id} 未连接"}
        return await client.printer_pause()

    async def resume_print(self, bot_id: str | None = None) -> dict:
        bot_id = bot_id or self._config.get("bot_id") or ""
        client = self._context.pool.get_client(bot_id) if self._context else None
        if client is None or not client.is_connected:
            return {"success": False, "error": f"bot {bot_id} 未连接"}
        return await client.printer_resume()
