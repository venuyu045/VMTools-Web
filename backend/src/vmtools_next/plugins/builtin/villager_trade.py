"""村民自动交易插件（villager_trade）— 坐矿车经过村民时自动买青金石（2026-12-15）。

方案：``docs/dev/村民自动交易-方案-2026-12-15.md`` §4.3。

做法（Python 端只做轮询与状态，真正的开窗/交易在 Node 端 handler）::

    _loop(bot_id) 每 scan_interval_ms 一轮：
      1. bot 没上矿车 → villager_mount_nearest_minecart(radius=mount_radius) 上最近矿车；
      2. villager_trade_scan(radius=scan_radius) 找 3 格内最近的村民；
      3. found → villager_trade_burst(targets=..., max_price=..., count_cap=...)
         在 <1 秒的交互窗口内尽可能多买 → 记 last_result / total_bought；
      4. 睡 cooldown_ms 再继续（循环持续跑，矿车不断前进）。

任何异常都只记日志、绝不让轮询 loop 崩掉（原因词表见方案 §4.4，由 Node 端返回，
Python 端原样 pass-through 记录）。

配置（plugin_states 持久化，前端「功能」tab 的 per-bot 开关走 plugin_bot_states）::

    {"targets": [{"item": "minecraft:lapis_lazuli", "max_price": null}],
     "scan_radius": 3.0, "scan_interval_ms": 20,
     "auto_mount": true, "mount_radius": 3.0,
     "cooldown_ms": 200, "count_cap": null, "daily_once": false,
     "max_price": null, "open_timeout_ms": 2500, "burst_timeout_ms": 1000,
     "auto_drop": false, "verbose": false}

``scan_interval_ms`` 默认 20ms：Phase0 实测矿车位置包一步 2–5 格大跳、扫描窗口只有
~150–300ms，50ms 轮询「会漏」，≤20ms 才稳。
``open_timeout_ms`` / ``burst_timeout_ms`` 是 Node 端 openVillager 开窗超时与
trade 阶段超时（burst_timeout_ms 默认 1000 = Phase0 建议 800–1200 / Node 默认值）；
Python 侧等 WS 响应的超时 = (open + burst)/1000 + 5 秒。
``targets`` 是多物品接口：以后加物品只加一条
（item 去 ``minecraft:`` 前缀后比较 minecraft 的 item.name；max_price 是该条目的
单件价格上限，null=不限）。
``default_enabled = False``：新插件首次加载默认全局关闭（部署安全），需显式启用。

per-bot 启停：``on_bot_toggle(bot_id, enabled)`` 启停该 bot 的 asyncio loop
（照 auto_sleep 的 ``_ensure_loop`` / ``_stop_loop``）；``on_event`` 任意事件自愈
（同 auto_sleep），``bot_disconnected`` 停 loop。
"""
from __future__ import annotations

import asyncio
import math
from datetime import datetime, timezone
from typing import Any, Optional

from vmtools_next.infra.logging import get_logger
from vmtools_next.plugins.base import IPlugin, PluginContext

logger = get_logger("plugins.villager_trade")

# 默认 target 物品（去命名空间后的 item.name）；空 targets 时回退为这一条
_DEFAULT_TARGET_ITEM = "lapis_lazuli"

# 低-2：与 Node record() 同口径的「非终态」reason —— 不写 last_result（不能把上一笔成功记录盖掉）。
_NON_TERMINAL_REASONS = ("WINDOW_BUSY", "NO_VILLAGER", "DEDUP_SKIP")

# 插件配置结构声明（L-6）：供配置页渲染与边界提示；边界与 apply_config 的 clamp 一致。
CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "村民自动交易配置",
    "properties": {
        "targets": {
            "type": "array",
            "title": "目标物品列表",
            "description": "每条 {item, max_price}；item 去 minecraft: 前缀后与输出物品名比较；"
                           "max_price 是该条目的单件价格上限（null=不限）。",
            "items": {
                "type": "object",
                "properties": {
                    "item": {"type": "string", "title": "物品名", "description": "如 minecraft:lapis_lazuli"},
                    "max_price": {"type": "number", "title": "单件价格上限（null=不限）"},
                },
            },
        },
        "scan_radius": {
            "type": "number", "title": "村民扫描半径（格）",
            "description": "clamp 0.5–8.0（默认 3.0；原版 entityInteractionRange=3.0，建议 ≤3）",
            "default": 3.0, "minimum": 0.5, "maximum": 8.0,
        },
        "scan_interval_ms": {
            "type": "integer", "title": "扫描间隔（毫秒）",
            "description": "clamp 10–5000（默认 20；Phase0：≤20ms 才稳，50ms 会漏）",
            "default": 20, "minimum": 10, "maximum": 5000,
        },
        "auto_mount": {
            "type": "boolean", "title": "自动上矿车",
            "description": "不在矿车里时自动上最近的矿车（默认开）", "default": True,
        },
        "mount_radius": {
            "type": "number", "title": "找矿车半径（格）",
            "description": "clamp 0.5–8.0（默认 3.0）",
            "default": 3.0, "minimum": 0.5, "maximum": 8.0,
        },
        "cooldown_ms": {
            "type": "integer", "title": "一次 burst 后冷却（毫秒）",
            "description": "clamp 0–60000（默认 200）",
            "default": 200, "minimum": 0, "maximum": 60000,
        },
        "count_cap": {
            "type": ["integer", "null"], "title": "单次 burst 最多买几笔",
            "description": "null=不限（默认）；≤0 会被 _as_optional_int 归为 None（不限）",
            "default": None, "minimum": 1,
        },
        "daily_once": {
            "type": "boolean", "title": "同一村民每天只交易一次", "default": False,
        },
        "max_price": {
            "type": ["number", "null"], "title": "全局单件价格上限",
            "description": "null=不限（默认）；targets 的 max_price 优先", "default": None,
        },
        "open_timeout_ms": {
            "type": "integer", "title": "开窗超时（毫秒）",
            "description": "clamp 100–60000（默认 2500）",
            "default": 2500, "minimum": 100, "maximum": 60000,
        },
        "burst_timeout_ms": {
            "type": "integer", "title": "交易阶段超时（毫秒）",
            "description": "clamp 100–60000（默认 1000；Phase0 建议 800–1200）",
            "default": 1000, "minimum": 100, "maximum": 60000,
        },
        "auto_drop": {
            "type": "boolean", "title": "交易后自动丢出青金石",
            "description": "每次交易买到后把背包里的目标物品整批丢出（默认关）",
            "default": False,
        },
        "verbose": {
            "type": "boolean", "title": "详细日志", "default": False,
        },
    },
}

# ── 纯函数（配置归一化 / 匹配 / 数量算术）——可单测 ──────────────────


def _truthy(value: Any) -> bool:
    """宽松真值：字符串 "false"/"0"/"no"/"" 等判 False（同 auto_sleep 约定）。"""
    if isinstance(value, str):
        return value.strip().lower() not in ("", "false", "0", "no", "none", "null")
    return bool(value)


def _as_float(value: Any, default: float, lo: float | None = None,
              hi: float | None = None) -> float:
    """安全转 float：非法值回退 default，超界 clamp。"""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(out):  # NaN / ±Inf
        return default
    if lo is not None and out < lo:
        out = lo
    if hi is not None and out > hi:
        out = hi
    return out


def _as_int(value: Any, default: int, lo: int | None = None,
            hi: int | None = None) -> int:
    """安全转 int：非法值回退 default，超界 clamp。"""
    try:
        f = float(value)
        if not math.isfinite(f):  # NaN / ±Inf（int(inf) 会 OverflowError）
            return default
        out = int(f)
    except (TypeError, ValueError, OverflowError):
        return default
    if lo is not None and out < lo:
        out = lo
    if hi is not None and out > hi:
        out = hi
    return out


def _as_optional_int(value: Any) -> Optional[int]:
    """可选 int（count_cap 用）：None/非法/<=0 → None（= 不限）。"""
    if value is None or value == "":
        return None
    try:
        f = float(value)
        if not math.isfinite(f):  # NaN / ±Inf
            return None
        out = int(f)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if out > 0 else None


def _as_optional_float(value: Any) -> Optional[float]:
    """可选 float（max_price 用）：None/非法 → None（= 不限）。"""
    if value is None or value == "":
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _strip_namespace(name: Any) -> str:
    """``minecraft:lapis_lazuli`` → ``lapis_lazuli``（去命名空间、去空白、小写）。

    mineflayer 的 ``item.name`` 是不带命名空间的（``lapis_lazuli``），而配置里
    用户常写 ``minecraft:lapis_lazuli`` —— 比较前统一 strip。
    """
    s = str(name or "").strip().lower()
    if ":" in s:
        s = s.split(":", 1)[1]
    return s


def _normalize_targets(raw_targets: Any) -> list[dict]:
    """把配置里的 targets 归一化成 handler 参数：[{"item": "lapis_lazuli", "max_price": ...}]。

    - 条目可为 str（``"minecraft:lapis_lazuli"``）或 dict（``{"item": ..., "max_price": ...}``）；
    - item 去 ``minecraft:`` 前缀并小写；空 item 丢弃；
    - max_price 转 float，null/非法 → None（不限）；
    - 全空/非法 → 回退默认青金石一条（保持向后兼容）。
    """
    out: list[dict] = []
    items = raw_targets if isinstance(raw_targets, (list, tuple)) else []
    for raw in items:
        if isinstance(raw, str):
            item = _strip_namespace(raw)
            max_price: Optional[float] = None
        elif isinstance(raw, dict):
            item = _strip_namespace(raw.get("item") or raw.get("name") or "")
            max_price = _as_optional_float(raw.get("max_price"))
        else:
            continue
        if not item:
            continue
        out.append({"item": item, "max_price": max_price})
    if not out:
        return [{"item": _DEFAULT_TARGET_ITEM, "max_price": None}]
    return out


def _is_burst_success(result: dict) -> bool:
    """burst 是否算「成功」：ok=True 或 bought>0（M-1）。

    正常矿车窗口的常态是 ``ok:false, reason:'WINDOW_CLOSED_EARLY', bought:8``
    （窗口被服务端提前关，但已买到）→ 不能只看 ``ok``，否则 daily_once 永不生效、
    ``rec['ok']`` 恒 false。成功判据统一为 ``bool(ok) or bought>0``。
    """
    try:
        return bool(result.get("ok")) or int(result.get("bought") or 0) > 0
    except (TypeError, ValueError):
        return bool(result.get("ok"))


# ── 插件本体 ────────────────────────────────────────────────────────────


class Plugin(IPlugin):
    """MF 村民自动交易插件：坐矿车经过村民时自动买青金石。"""

    name = "villager_trade"
    version = "1.0.0"
    engine = "mineflayer"
    description = "村民自动交易：坐矿车经过村民时自动买青金石"
    # 部署安全：新插件首次加载默认全局关闭（PluginManager.load_builtin 读此属性），
    # 需在「功能」tab / API 显式启用后才开始 20ms 轮询 + auto_mount。
    default_enabled = False

    config_schema = CONFIG_SCHEMA

    default_config = {
        # 多物品接口：每条 {item, max_price}；item 去 minecraft: 前缀后比较 item.name
        "targets": [{"item": "minecraft:lapis_lazuli", "max_price": None}],
        "scan_radius": 3.0,        # 村民扫描半径（原版 entityInteractionRange=3.0，建议 ≤3）
        "scan_interval_ms": 20,     # 轮询间隔（毫秒）— Phase0：矿车位置包一步 2–5 格大跳、窗口 ~150–300ms，≤20ms 才稳（50ms 会漏）
        "auto_mount": True,         # 不在矿车里时自动上最近的矿车
        "mount_radius": 3.0,        # 找矿车的半径
        "cooldown_ms": 200,         # 一次 burst 后等多久再扫（毫秒）
        "count_cap": None,          # 单次 burst 最多买几笔（None=不限）
        "daily_once": False,        # 同一村民每天只交易一次（默认关）
        "max_price": None,          # 全局单件价格上限（None=不限；targets 的 max_price 优先）
        "open_timeout_ms": 2500,    # Node 端 openVillager 开窗超时（毫秒）
        "burst_timeout_ms": 1000,   # Node 端 trade() 交易阶段超时（Phase0 建议 800–1200 / Node 默认 1000）
        "auto_drop": False,         # 交易后自动丢出青金石（默认关；配套自动收集装置）
        "verbose": False,           # 打更详细的 debug 日志
    }

    def __init__(self) -> None:
        self._context: Optional[PluginContext] = None
        self._enabled = True

        # —— 配置（apply_config 填充）——
        self._targets: list[dict] = _normalize_targets(None)
        self._scan_radius = 3.0
        self._scan_interval_ms = 20
        self._auto_mount = True
        self._mount_radius = 3.0
        self._cooldown_ms = 200
        self._count_cap: Optional[int] = None
        self._daily_once = False
        self._max_price: Optional[float] = None
        self._open_timeout_ms = 2500
        self._burst_timeout_ms = 1000
        self._auto_drop = False
        self._verbose = False

        # —— 运行时状态 ——
        self._tasks: dict[str, asyncio.Task] = {}
        self._last_result: dict[str, dict] = {}
        self._total_bought: dict[str, int] = {}
        self._total_dropped: dict[str, int] = {}
        # daily_once 的「今天已交易村民」记录（按 bot）
        self._daily_day: dict[str, str] = {}
        self._daily_traded: dict[str, set[str]] = {}

    # ── 生命周期 ──

    async def load(self, context: PluginContext) -> None:
        self._context = context

    def apply_config(self, config: dict) -> None:
        """应用（默认+持久化合并后的）配置：全部容错、非法值回退默认。"""
        cfg = config if isinstance(config, dict) else {}
        self._targets = _normalize_targets(cfg.get("targets"))
        self._scan_radius = _as_float(cfg.get("scan_radius"), 3.0, 0.5, 8.0)
        self._scan_interval_ms = _as_int(cfg.get("scan_interval_ms"), 20, 10, 5000)
        self._auto_mount = _truthy(cfg.get("auto_mount", True))
        self._mount_radius = _as_float(cfg.get("mount_radius"), 3.0, 0.5, 8.0)
        self._cooldown_ms = _as_int(cfg.get("cooldown_ms"), 200, 0, 60000)
        self._count_cap = _as_optional_int(cfg.get("count_cap"))
        self._daily_once = _truthy(cfg.get("daily_once", False))
        self._max_price = _as_optional_float(cfg.get("max_price"))
        self._open_timeout_ms = _as_int(cfg.get("open_timeout_ms"), 2500, 100, 60000)
        self._burst_timeout_ms = _as_int(cfg.get("burst_timeout_ms"), 1000, 100, 60000)
        self._auto_drop = _truthy(cfg.get("auto_drop", False))
        self._verbose = _truthy(cfg.get("verbose", False))
        logger.info(
            "villager_trade config applied (targets={} radius={} interval={}ms auto_mount={} "
            "mount_radius={} cooldown={}ms count_cap={} daily_once={} max_price={} "
            "open_timeout_ms={} burst_timeout_ms={} auto_drop={})",
            self._targets, self._scan_radius, self._scan_interval_ms, self._auto_mount,
            self._mount_radius, self._cooldown_ms, self._count_cap, self._daily_once,
            self._max_price, self._open_timeout_ms, self._burst_timeout_ms, self._auto_drop,
        )

    async def start(self) -> None:
        self._enabled = True
        logger.info("villager_trade started")

    async def stop(self) -> None:
        self._enabled = False
        for task in self._tasks.values():
            task.cancel()
        self._tasks.clear()
        # 清掉每日去重缓存，避免停止后残留旧状态
        self._daily_day.clear()
        self._daily_traded.clear()

    async def reload(self) -> None:
        await self.load(self._context)

    # ── 事件 ──

    def _is_client_connected(self, bot_id: str) -> bool:
        """低-4：读该 bot 的 mineflayer client 是否已连接（无 context/pool 时 False）。"""
        try:
            pool = getattr(self._context, "pool", None)
            client = pool.get_client(bot_id) if pool is not None else None
            return bool(getattr(client, "is_connected", False))
        except Exception:
            return False

    async def on_event(self, event_type: str, payload: dict) -> None:
        bot_id = (payload or {}).get("bot_id") or ""
        if not bot_id:
            return
        if event_type == "bot_disconnected":
            self._stop_loop(bot_id)
            return
        # 低-4：bot_disconnected 之后，同一 WS 缓冲里排队的 status 事件可能随后到达 →
        # 若无 is_connected 闸门，_ensure_loop 会重新拉起 loop，_tick 因 is_connected false
        # 立刻返回 False → 20ms sleep → 50Hz 空转。连接断开时就不要再自愈建 loop。
        if not self._is_client_connected(bot_id):
            return
        # 2026-12-15 自愈：任何事件（含每 5s 的 status）都确保该 bot 的轮询 loop 在跑，
        # 不再仅依赖 bot_spawned——「插件启用/服务重启时 bot 已在线」不会再有 bot_spawned，
        # 若只监听它则 loop 永不启动。dispatch 已按「该 bot 是否启用本插件」过滤，
        # 能收到事件即代表该 bot 应启用，可安全自愈。
        self._ensure_loop(bot_id)

    async def on_bot_toggle(self, bot_id: str, enabled: bool) -> None:
        """per-bot 开关联动：启用即启动该 bot 的轮询 loop，禁用即停止。"""
        if not bot_id:
            return
        if enabled:
            # per-bot 显式启用优先级最高：即使全局开关关闭也允许本 bot 的 loop 运行。
            self._enabled = True
            self._ensure_loop(bot_id)
            logger.info("villager_trade 已为 bot {} 启动轮询 loop（per-bot 启用）", bot_id)
        else:
            self._stop_loop(bot_id)
            logger.info("villager_trade 已停止 bot {} 的轮询 loop（per-bot 禁用）", bot_id)

    # ── 轮询循环 ──

    def _ensure_loop(self, bot_id: str) -> None:
        if bot_id in self._tasks and not self._tasks[bot_id].done():
            return
        self._tasks[bot_id] = asyncio.ensure_future(self._loop(bot_id))

    def _stop_loop(self, bot_id: str) -> None:
        task = self._tasks.pop(bot_id, None)
        if task and not task.done():
            task.cancel()

    async def _loop(self, bot_id: str) -> None:
        try:
            # 低-3：loop 的退出只靠 task cancel（stop() 会 cancel）；不能看 self._enabled，
            # 否则「全局 disable 但该 bot per-bot 仍启用」时 on_event→_ensure_loop 建出的 loop
            # 第一行就退出（manager 的语义是 per-bot 显式启用 > 全局开关）。
            while True:
                did_burst = False
                try:
                    did_burst = await self._tick(bot_id)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # _tick 已各自 catch；这里再兜一层，loop 永不崩
                    logger.warning("villager_trade loop {} tick 异常: {}", bot_id, exc)
                delay_ms = self._cooldown_ms if did_burst else self._scan_interval_ms
                await asyncio.sleep(max(delay_ms, 1) / 1000.0)
        except asyncio.CancelledError:
            pass
        finally:
            # 身份校验（M-2）：_stop_loop 先 pop 再 cancel 后，若已 _ensure_loop 建了新 task，
            # 旧 task 的 finally 不能把新 task 从 _tasks 删掉（否则新 loop 成孤儿/重复 loop）。
            if self._tasks.get(bot_id) is asyncio.current_task():
                self._tasks.pop(bot_id, None)

    # ── 单轮 ──

    async def _tick(self, bot_id: str) -> bool:
        """单轮：auto_mount → scan → 命中则 burst → 记录。返回本轮是否做过 burst。"""
        if self._context is None:
            return False
        pool = getattr(self._context, "pool", None)
        client = pool.get_client(bot_id) if pool is not None else None
        if client is None or not getattr(client, "is_connected", False):
            return False

        # 1) 扫描 scan_radius 内最近的村民（scan 返回自带 in_vehicle，供 auto_mount 判断）
        try:
            scan = await client.villager_trade_scan(radius=self._scan_radius)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("villager_trade {} scan 异常: {}", bot_id, exc)
            return False
        if not isinstance(scan, dict):
            return False

        in_vehicle = scan.get("in_vehicle")
        if in_vehicle is None:  # 老版本 handler 没有该字段 → 退回 client 属性
            in_vehicle = getattr(client, "in_vehicle", None)

        # 2) auto_mount：不在矿车 → 上最近矿车（复用 scan 的 in_vehicle，省一次 state 往返）
        if self._auto_mount and in_vehicle is not True:
            await self._ensure_mounted(bot_id, client)

        if not scan.get("found"):
            return False
        # 同一村民已被 Node 侧去重（already_tried）→ 不再调 burst，避免 DEDUP_SKIP 刷 last_result
        if scan.get("already_tried"):
            return False
        villager = scan.get("villager") or {}
        villager_id = villager.get("id") if isinstance(villager, dict) else None

        # daily_once：同一村民当天已交易过 → 本轮跳过（默认 False = 不限制）
        if self._daily_once and villager_id is not None:
            if str(villager_id) in self._daily_traded_set(bot_id):
                return False

        # 3) 窗口内尽量多买（targets 是当前配置的多物品列表）
        #    radius 必须与 scan 一致（否则 scan 找到但 Node burst 按默认半径找不到）；
        #    open/burst 超时分别透传给 Node 的 openVillager / trade 阶段；
        #    Python 侧 WS 等待超时 = open + burst + 5s 余量（不能比 open 阶段还短）。
        ws_timeout_s = (self._open_timeout_ms + self._burst_timeout_ms) / 1000.0 + 5.0
        # F-1（2026-12-18 测试服实测）：per-bot disable / 停 loop 会 task.cancel() —— 若此刻正
        # await 在 villager_trade_burst 上，CancelledError 会把已经发出的 WS 请求的结果丢掉：
        # Node 侧其实已成交并记了 Node 的 total_bought，而 Python 的 last_result / total_bought
        # 永远少这一笔（实测少记 12）。用 asyncio.shield 保住底层请求：被 cancel 时挂 done 回调，
        # 等它回来照常迟到记账（_record_result），然后照常向上抛 CancelledError 结束 loop。
        burst_task = asyncio.ensure_future(client.villager_trade_burst(
            targets=[dict(t) for t in self._targets],
            max_price=self._max_price,
            count_cap=self._count_cap,
            dry_run=False,
            radius=self._scan_radius,
            open_timeout_ms=self._open_timeout_ms,
            burst_timeout_ms=self._burst_timeout_ms,
            auto_drop=self._auto_drop,
            timeout=ws_timeout_s,
        ))
        try:
            result = await asyncio.shield(burst_task)
        except asyncio.CancelledError:
            def _record_late(t: asyncio.Future) -> None:
                """cancel 后 burst 仍返回 → 把这一笔照常记入 last_result/total_bought。"""
                try:
                    if t.cancelled():
                        return
                    r = t.result()
                except Exception:  # noqa: BLE001
                    return
                try:
                    if not isinstance(r, dict):
                        r = {"ok": False, "reason": "EXCEPTION", "error": f"bad result: {r!r}"}
                    self._record_result(bot_id, r, villager_id)
                    if self._daily_once and _is_burst_success(r) and villager_id is not None:
                        self._daily_traded_set(bot_id).add(str(villager_id))
                except Exception as exc:  # noqa: BLE001
                    logger.warning("villager_trade {} 迟到结果记录异常: {}", bot_id, exc)

            burst_task.add_done_callback(_record_late)
            raise
        except Exception as exc:
            logger.warning("villager_trade {} burst 异常: {}", bot_id, exc)
            self._record_result(
                bot_id, {"ok": False, "reason": "EXCEPTION", "error": str(exc)}, villager_id
            )
            return True

        if not isinstance(result, dict):
            result = {"ok": False, "reason": "EXCEPTION", "error": f"bad result: {result!r}"}
        self._record_result(bot_id, result, villager_id)

        if self._daily_once and _is_burst_success(result) and villager_id is not None:
            self._daily_traded_set(bot_id).add(str(villager_id))
        return True

    async def _ensure_mounted(self, bot_id: str, client) -> None:
        """auto_mount：上最近矿车。失败只记日志（下轮再试），不阻断 scan。"""
        try:
            res = await client.villager_mount_nearest_minecart(radius=self._mount_radius)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("villager_trade {} mount 异常: {}", bot_id, exc)
            return
        if isinstance(res, dict) and not res.get("ok"):
            logger.debug("villager_trade {} mount 未成功: {}", bot_id, res.get("reason"))

    # ── 状态记录 / 查询 ──

    def _record_result(self, bot_id: str, result: dict, villager_id: Any = None) -> None:
        """写 last_result（§4.5 字段）并累计 total_bought / total_dropped。"""
        # 低-2：与 Node record() 同口径，非终态不写 last_result（不能把上一笔成功记录盖掉）。
        if isinstance(result, dict) and result.get("reason") in _NON_TERMINAL_REASONS:
            return
        try:
            bought = int(result.get("bought") or 0)
        except (TypeError, ValueError):
            bought = 0
        try:
            dropped = int(result.get("dropped") or 0)
        except (TypeError, ValueError):
            dropped = 0
        rec = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "villager_id": result.get("villager_id") or villager_id,
            "trade_index": result.get("trade_index"),
            "price": result.get("price"),
            "bought": bought,
            "dropped": dropped,
            "emerald_before": result.get("emerald_before"),
            "emerald_after": result.get("emerald_after"),
            "uses_before": result.get("uses_before"),
            "uses_after": result.get("uses_after"),
            "reason": result.get("reason") or ("OK" if result.get("ok") else "UNKNOWN"),
            "ok": _is_burst_success(result),
        }
        if result.get("error") is not None:
            rec["error"] = result["error"]
        if result.get("drop_error") is not None:
            rec["drop_error"] = result["drop_error"]
        self._last_result[bot_id] = rec
        if bought > 0:
            self._total_bought[bot_id] = self._total_bought.get(bot_id, 0) + bought
        if dropped > 0:
            self._total_dropped[bot_id] = self._total_dropped.get(bot_id, 0) + dropped
        if self._verbose or bought > 0:
            logger.info(
                "villager_trade {} 结果: reason={} bought={} dropped={} total_bought={} "
                "total_dropped={} error={}",
                bot_id, rec["reason"], bought, dropped, self._total_bought.get(bot_id, 0),
                self._total_dropped.get(bot_id, 0), rec.get("error") or "-",
            )
        elif rec.get("error") is not None or not rec["ok"]:
            # L-5：失败（含异常文本）默认 INFO，不再只 debug 看不见
            logger.info(
                "villager_trade {} 结果: reason={} bought={} dropped={} total_bought={} "
                "total_dropped={} error={}",
                bot_id, rec["reason"], bought, dropped, self._total_bought.get(bot_id, 0),
                self._total_dropped.get(bot_id, 0), rec.get("error") or "-",
            )
        else:
            logger.debug(
                "villager_trade {} 结果: reason={} bought={} dropped={} total_bought={} "
                "total_dropped={} error={}",
                bot_id, rec["reason"], bought, dropped, self._total_bought.get(bot_id, 0),
                self._total_dropped.get(bot_id, 0), rec.get("error") or "-",
            )

    def _daily_traded_set(self, bot_id: str) -> set[str]:
        """取该 bot 当天已交易过的村民 id 集合（跨天自动清空）。"""
        # 低-5：统一用 UTC 日期（原 time.strftime 是本地时区，TZ=UTC+8 时 08:00 UTC 才换日）
        day = datetime.now(timezone.utc).date().isoformat()
        if self._daily_day.get(bot_id) != day:
            self._daily_day[bot_id] = day
            self._daily_traded[bot_id] = set()
        return self._daily_traded.setdefault(bot_id, set())

    def get_state(self, bot_id: str) -> dict:
        """状态查询（供接口/前端）：最近结果 + 累计买入/丢出 + loop 是否在跑。"""
        task = self._tasks.get(bot_id)
        return {
            "bot_id": bot_id,
            "running": bool(task is not None and not task.done()),
            "last_result": self._last_result.get(bot_id),
            "total_bought": self._total_bought.get(bot_id, 0),
            "total_dropped": self._total_dropped.get(bot_id, 0),
        }

    def get_last_result(self, bot_id: str) -> Optional[dict]:
        """最近一次 burst 的结果记录（§4.5）。"""
        return self._last_result.get(bot_id)

    def get_total_bought(self, bot_id: str) -> int:
        """该 bot 累计买入数量。"""
        return self._total_bought.get(bot_id, 0)

    def get_total_dropped(self, bot_id: str) -> int:
        """该 bot 累计丢出数量（auto_drop）。"""
        return self._total_dropped.get(bot_id, 0)
