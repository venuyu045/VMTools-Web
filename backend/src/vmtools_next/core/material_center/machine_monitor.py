"""综合物资中心 · 机器监测与「挂假人」—— machine_monitor。

严格按用户 2026-12-24 第 2/4 问口径：
- **机器是否开机 = 自定义坐标处的红石灯亮/灭**（亮 = running，灭 = off）；
- **拉杆**：switch_x/y/z 是机器开关坐标，Bot 去拉；
- **输入/输出箱**：缺料 = low_input，堵料 = full_output（有输入/输出箱快照时）；
- **挂假人 = 让空闲的 Bot 上线并 TPA 过来挂机**（不是另开小号）→ ``keep_loaded`` + ``afk_bot_id``。

所有外部动作都通过**可注入适配器**做到测试/真 Bot 都能接：
- ``read_block(dimension, x, y, z)`` → 方块信息（bool / str / dict 都尽量兼容）；
- ``bot_gateway`` → 需要实现 ``toggle_switch(point=, action=, bot_id=)`` /
  ``request_afk(point=, bot_id=, enable=)`` / ``pick_idle_bot()`` 任一（可选）。
**所有动作都支持 ``dry_run=True``**：不碰外部，只回报计划（默认 API 也会传 dry_run）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol

from vmtools_next.data.models.material_center import MaterialPointModel

# 机器状态（与前端 MachineStatus 一致）
MACHINE_OFF = "off"
MACHINE_RUNNING = "running"
MACHINE_LOW_INPUT = "low_input"
MACHINE_FULL_OUTPUT = "full_output"
MACHINE_ERROR = "error"
MACHINE_STATUSES = (MACHINE_OFF, MACHINE_RUNNING, MACHINE_LOW_INPUT,
                    MACHINE_FULL_OUTPUT, MACHINE_ERROR)

# Bot 当前动作文本（用户第 9 问：只要文本，不要坐标轨迹）
TEXT_TRANSPORTING = "运输中"
TEXT_REFILLING = "补料中"
TEXT_AFK = "挂机中"
TEXT_SWITCHING = "拉开关中"

DEFAULT_OUTPUT_FULL_THRESHOLD = 1728  # 27 格 × 64，一整箱


class BlockReader(Protocol):
    """读一个方块状态（可由真实 Bot / 测试桩注入）。"""

    def __call__(self, dimension: str, x: int, y: int, z: int) -> Any:
        ...


class BotGateway(Protocol):
    """可注入的 Bot 动作网关（真实 Bot 或测试桩）。"""

    def toggle_switch(self, *, point: MaterialPointModel, action: str,
                      bot_id: Optional[str] = None) -> Any:
        ...

    def request_afk(self, *, point: MaterialPointModel, bot_id: str,
                    enable: bool) -> Any:
        ...

    def pick_idle_bot(self) -> Optional[str]:
        ...


# 可注入的全局方块读取器（真实 Bot 接入时 set_block_reader(fn)）
_BLOCK_READER: Optional[Callable[..., Any]] = None


def set_block_reader(reader: Optional[Callable[..., Any]]) -> None:
    """设置全局 read_block 适配器（测试 / 真实 Bot 接入入口）。"""
    global _BLOCK_READER
    _BLOCK_READER = reader


def get_block_reader() -> Optional[Callable[..., Any]]:
    return _BLOCK_READER


# =====================================================================
# 红石灯亮灭判定
# =====================================================================

def lamp_lit_from_block(value: Any) -> Optional[bool]:
    """从 block 读取结果里抽出「红石灯是否亮」。

    兼容：bool / 0-1 / 字符串（含 ``lit=true`` / ``lit=false``）/ dict（``lit``、
    ``state``、``block_state``…）/ 带 ``lit`` 属性的对象。无法判断返回 None。
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if value in (0, 1):
            return bool(value)
        return None
    if isinstance(value, str):
        s = value.strip().lower()
        if "lit=true" in s or "lit: true" in s:
            return True
        if "lit=false" in s or "lit: false" in s:
            return False
        if s in ("true", "1", "on"):
            return True
        if s in ("false", "0", "off"):
            return False
        return None
    if isinstance(value, dict):
        for key in ("lit", "isLit", "is_lit", "lit_state"):
            if key in value and value[key] is not None:
                inner = value[key]
                if isinstance(inner, str):
                    if inner.strip().lower() in ("true", "1", "on"):
                        return True
                    if inner.strip().lower() in ("false", "0", "off"):
                        return False
                else:
                    return bool(inner)
        for key in ("state", "block_state", "blockState", "block"):
            if key in value and value[key] is not None:
                got = lamp_lit_from_block(value[key])
                if got is not None:
                    return got
        return None
    lit_attr = getattr(value, "lit", None)
    if lit_attr is not None:
        return bool(lit_attr)
    return None


def classify_machine_status(lamp_lit: Optional[bool]) -> str:
    """亮 = running，灭 = off；读不到 = error。"""
    if lamp_lit is None:
        return MACHINE_ERROR
    return MACHINE_RUNNING if lamp_lit else MACHINE_OFF


def diagnose_machine_status(
    *,
    lamp_lit: Optional[bool],
    input_count: Optional[int] = None,
    output_count: Optional[int] = None,
    input_low_threshold: int = 1,
    output_full_threshold: int = DEFAULT_OUTPUT_FULL_THRESHOLD,
) -> str:
    """红石灯 + 箱子健康度 → 机器状态（纯函数）。

    灯灭/未知优先；灯亮时再按输入箱缺料 / 输出箱满判断：
    ``input_count < input_low_threshold`` → low_input；
    ``output_count >= output_full_threshold`` → full_output；否则 running。
    """
    base = classify_machine_status(lamp_lit)
    if base != MACHINE_RUNNING:
        return base
    if input_count is not None and int(input_count) < int(input_low_threshold):
        return MACHINE_LOW_INPUT
    if output_count is not None and int(output_count) >= int(output_full_threshold):
        return MACHINE_FULL_OUTPUT
    return MACHINE_RUNNING


def _call_read_block(reader: Callable[..., Any], point: MaterialPointModel) -> Any:
    """统一调用 read_block（优先 4 参，退化为只传 point）。"""
    try:
        return reader(point.dimension, point.lamp_x, point.lamp_y, point.lamp_z)
    except TypeError:
        return reader(point)


def check_lamp(point: MaterialPointModel,
               read_block: Optional[Callable[..., Any]] = None) -> dict[str, Any]:
    """检测一台机器自定义坐标红石灯：亮=running，灭=off。

    返回 API 形状：{point_id, machine_status, lit, message}；并会顺手写入
    ``point.machine_status``（调用方负责 commit）。
    """
    pid = getattr(point, "id", "")
    if point.lamp_x is None or point.lamp_y is None or point.lamp_z is None:
        point.machine_status = MACHINE_ERROR
        return {"point_id": pid, "machine_status": MACHINE_ERROR, "lit": None,
                "message": "未配置红石灯坐标（lamp_x/y/z）"}
    reader = read_block or _BLOCK_READER
    if reader is None:
        return {
            "point_id": pid,
            "machine_status": point.machine_status or MACHINE_OFF,
            "lit": None,
            "message": "未接入 read_block 适配器（真实 Bot 接入前只能手动判断）",
        }
    try:
        raw = _call_read_block(reader, point)
    except Exception as exc:  # 读取失败 = 异常状态
        point.machine_status = MACHINE_ERROR
        return {"point_id": pid, "machine_status": MACHINE_ERROR, "lit": None,
                "message": f"读取红石灯失败: {exc}"}
    lit = lamp_lit_from_block(raw)
    status = classify_machine_status(lit)
    point.machine_status = status
    if lit is True:
        msg = "红石灯亮 → 机器开机（running）"
    elif lit is False:
        msg = "红石灯灭 → 机器关机（off）"
    else:
        msg = "红石灯读数无法识别 → 异常（error）"
    return {"point_id": pid, "machine_status": status, "lit": lit, "message": msg}


# 更直白的别名
check_machine_lamp = check_lamp


# =====================================================================
# 输入 / 输出箱缺料、堵料判断
# =====================================================================

def _parse_item_filter(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw if str(x or "").strip()]
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(data, list):
            return [str(x) for x in data if str(x or "").strip()]
    except Exception:
        pass
    return []


def total_container_items(
    containers: list[Any],
    count_by_pos: dict[tuple[int, int, int], int],
    role: str,
) -> int:
    """按 role 汇总箱子里的指定物品数量（可选 item_filter 过滤）。

    ``containers`` 可为 ORM 对象或 dict（需有 role/x/y/z/item_filter）。
    ``count_by_pos``: (x,y,z) -> 该箱全部物品总数量（或已按 filter 过滤的计数）。
    """
    total = 0
    for c in containers:
        if isinstance(c, dict):
            c_role = c.get("role")
            x, y, z = c.get("x"), c.get("y"), c.get("z")
        else:
            c_role = getattr(c, "role", None)
            x, y, z = c.x, c.y, c.z
        if c_role != role:
            continue
        total += int(count_by_pos.get((x, y, z), 0) or 0)
    return total


def evaluate_machine_health(
    *,
    lamp_lit: Optional[bool],
    input_count: Optional[int] = None,
    output_count: Optional[int] = None,
    input_low_threshold: int = 1,
    output_full_threshold: int = DEFAULT_OUTPUT_FULL_THRESHOLD,
) -> str:
    """同 ``diagnose_machine_status``（语义别名，给「输入/输出箱缺料/堵料」调用）。"""
    return diagnose_machine_status(
        lamp_lit=lamp_lit, input_count=input_count, output_count=output_count,
        input_low_threshold=input_low_threshold,
        output_full_threshold=output_full_threshold,
    )


# =====================================================================
# 拉杆开关 / 空闲 Bot TPA 挂假人
# =====================================================================

def normalize_toggle_action(action: str, current_status: str = "") -> str:
    """把 on/off/toggle 归一为 on/off。"""
    a = (action or "toggle").strip().lower()
    if a in ("on", "open", "start", "1", "true"):
        return "on"
    if a in ("off", "close", "stop", "0", "false"):
        return "off"
    # toggle：当前 running 则关，否则开
    return "off" if current_status == MACHINE_RUNNING else "on"


def toggle_switch(
    point: MaterialPointModel,
    action: str = "toggle",
    *,
    bot_id: Optional[str] = None,
    gateway: Optional[Any] = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """拉杆开关控制：把 switch_x/y/z 的拉杆拉一下。

    返回：{ok, point_id, action(on|off), bot_id, dry_run, message}。
    ``gateway`` 有 ``toggle_switch(point=, action=, bot_id=)`` 时调用；
    dry_run=True（默认）只回报计划不碰外部。
    """
    if point.switch_x is None or point.switch_y is None or point.switch_z is None:
        return {"ok": False, "point_id": point.id, "action": None, "bot_id": bot_id,
                "dry_run": dry_run, "message": "未配置拉杆坐标（switch_x/y/z）"}
    target = normalize_toggle_action(action, point.machine_status or "")
    called = False
    if not dry_run and gateway is not None:
        fn = getattr(gateway, "toggle_switch", None)
        if callable(fn):
            try:
                fn(point=point, action=target, bot_id=bot_id)
            except TypeError:
                fn(point, target, bot_id)
            called = True
    return {
        "ok": True,
        "point_id": point.id,
        "action": target,
        "bot_id": bot_id,
        "dry_run": dry_run,
        "called_gateway": called,
        "status_text": TEXT_SWITCHING,
        "message": f"拉杆指令（{target}）：{point.switch_x},{point.switch_y},{point.switch_z}",
    }


def request_afk(
    point: MaterialPointModel,
    enable: bool = True,
    *,
    bot_id: Optional[str] = None,
    gateway: Optional[Any] = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """空闲 Bot 上线并 TPA 过来挂假人（keep_loaded 开关）。

    - enable=True：挑 bot（显式 bot_id → point.afk_bot_id → gateway.pick_idle_bot()），
      写入 point.keep_loaded=True / point.afk_bot_id；
    - enable=False：point.keep_loaded=False；
    - gateway 有 request_afk(...) 时会在非 dry_run 调用；默认 dry_run。
    """
    chosen = bot_id or point.afk_bot_id
    if enable and not chosen and gateway is not None:
        pick = getattr(gateway, "pick_idle_bot", None)
        if callable(pick):
            try:
                chosen = pick()
            except Exception:
                chosen = None
    if enable and not chosen:
        chosen = "idle-bot"
    called = False
    if not dry_run:
        point.keep_loaded = bool(enable)
        if enable:
            point.afk_bot_id = chosen
        if gateway is not None and getattr(gateway, "request_afk", None):
            try:
                gateway.request_afk(point=point, bot_id=chosen or "", enable=bool(enable))
            except TypeError:
                gateway.request_afk(point, chosen or "", bool(enable))
            called = True
    effective = bool(enable) and not dry_run
    if dry_run or not called:
        msg = "未接入 Bot 网关，本次仅生成计划（未实际执行挂假人/取消，未写入状态）"
    else:
        msg = "已让空闲 Bot 上线并 TPA 过来挂假人" if enable else "已取消挂假人"
    return {
        "ok": bool(called) if not dry_run else True,
        "point_id": point.id,
        "requested": bool(enable),
        "keep_loaded": bool(point.keep_loaded),
        "afk_bot_id": point.afk_bot_id if point.keep_loaded else None,
        "bot_id": chosen,
        "dry_run": dry_run,
        "called_gateway": called,
        "effective": effective,
        "status_text": TEXT_AFK if point.keep_loaded else "空闲",
        "message": msg,
    }


# 常用别名
set_machine_afk = request_afk
toggle_machine_switch = toggle_switch
