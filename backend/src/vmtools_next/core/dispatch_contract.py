"""dispatch_contract.py — 调度中心共享契约（常量 / 枚举 / 纯数据 / 纯函数）。

⚠️ 本文件由 Leader 定义、A/B/C 只读。需要新增字段请回报 Leader，禁止各自私改。
无任何 IO / 框架依赖，可被后端任意模块与单测直接导入。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Optional


# ──────────────────────────────────────────────────────────────
# 一、暂停原因（task.pause_reason / 状态机共用）
# ──────────────────────────────────────────────────────────────
class PauseReason:
    """任务暂停原因枚举（字符串常量，落库到 MapArtTask.pause_reason）。"""

    PAUSED_BY_USER = "PAUSED_BY_USER"                # 用户手动暂停：恢复时绝不自动重启
    PAUSED_BY_MAINTENANCE = "PAUSED_BY_MAINTENANCE"  # 服务器维护/掉线自动暂停：恢复后自动续建
    PAUSED_BY_DEATH_LOOP = "PAUSED_BY_DEATH_LOOP"    # 连续死亡保护：需人工确认后重启
    # 环境/维度守卫保护（2026-12-12）：bot 不在建造维度/建造区、且多轮传送复位失败时暂停，
    # 避免「在主世界反复寻路末地仓库」「在错误维度反复 move_to 建造区坐标」的死循环。
    PAUSED_BY_ENV_GUARD = "PAUSED_BY_ENV_GUARD"      # 维度/位置守卫失败：需人工确认后重启

    ALL = (PAUSED_BY_USER, PAUSED_BY_MAINTENANCE, PAUSED_BY_DEATH_LOOP, PAUSED_BY_ENV_GUARD)


# ──────────────────────────────────────────────────────────────
# 二、服务器维护状态机状态
# ──────────────────────────────────────────────────────────────
class ServerState:
    RUNNING = "RUNNING"          # 运行中
    SUSPECTED = "SUSPECTED"      # 疑似异常 / 检测中（连续失败达阈值但未证实）
    MAINTENANCE = "MAINTENANCE"  # 维护中（已证实，暂停落盘所有运行任务）

    ALL = (RUNNING, SUSPECTED, MAINTENANCE)


# ──────────────────────────────────────────────────────────────
# 三、Bot 所处区域标签 / 当前动作
# ──────────────────────────────────────────────────────────────
class RegionLabel:
    BUILD = "build"            # 建造区（投影包围盒 + 外扩）
    SUPPLY = "supply"          # 补货区
    SPAWN = "spawn"            # 主城 / 出生点
    UNKNOWN = "unknown"        # 未知越界区

    ALL = (BUILD, SUPPLY, SPAWN, UNKNOWN)


class BotAction:
    BUILDING = "building"      # 建造中
    RESTOCKING = "restocking"  # 补货中
    RETURNING = "returning"    # 回区中
    WAITING = "waiting"        # 等待 / 排队
    AFK = "afk"                # 空闲挂机
    RECOVERING = "recovering"  # 击退/死亡恢复中
    OFFLINE = "offline"        # 离线

    ALL = (BUILDING, RESTOCKING, RETURNING, WAITING, AFK, RECOVERING, OFFLINE)


# ──────────────────────────────────────────────────────────────
# 四、运营参数默认值（可被 config 覆盖；此处仅为契约默认）
# ──────────────────────────────────────────────────────────────
DEFAULT_PRINT_RADIUS = 4                # 打印机有效半径 R
DEFAULT_BAND_STEP = None                # None → 取 2R+1；可配 2R 留 1 格重叠
DEFAULT_BUILD_MARGIN = 5                # 建造区在投影 X/Z 四方向外扩格数
DEFAULT_MAINT_FAILURE_THRESHOLD = 3     # 连续重连失败阈值
DEFAULT_PROBE_INTERVAL_S = 3600         # 探活间隔（秒，默认 1 小时）
DEFAULT_DEATH_LOOP_WINDOW_S = 120       # 死亡循环统计窗口
DEFAULT_DEATH_LOOP_THRESHOLD = 3        # 窗口内连续死亡阈值
DEFAULT_AFK_STRATEGY = "idle"           # idle / wander / command


# ──────────────────────────────────────────────────────────────
# 五、S 型带状扫描（纯计算，锁定需求模块1.1的步进口径）
#     水平面 X/Z；严禁与垂直 Y 轴混淆。
# ──────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Band:
    """一条扫描带：X 方向闭区间 [x_center-R, x_center+R] 与 Z 覆盖范围，含往返方向。"""

    index: int
    x_center: int
    x0: int
    x1: int
    z0: int
    z1: int
    direction: int  # +1 沿 Z 正向，-1 沿 Z 反向（S 型往返）

    def bounds(self) -> tuple[int, int, int, int]:
        return (self.x0, self.z0, self.x1, self.z1)


def effective_step(radius: int = DEFAULT_PRINT_RADIUS,
                   step: Optional[int] = None) -> int:
    """计算带步进：默认 ``2R+1``（无重叠）；显式传 ``2R`` 时留 1 格重叠。"""
    r = max(1, int(radius))
    if step is None:
        return 2 * r + 1
    s = int(step)
    return s if s >= 1 else 2 * r + 1


def compute_band_centers(min_x: int, max_x: int,
                         radius: int = DEFAULT_PRINT_RADIUS,
                         step: Optional[int] = None) -> list[int]:
    """从 ``minX`` 向正半轴延伸，返回各扫描带中心 X。

    - 首带中心 = ``minX + R``（覆盖 ``[minX, minX+2R]``）；
    - 次带中心 = ``minX + R + step``；
    - 直到覆盖到 >= ``maxX``（含最后一条可能越界的收尾带）。
    """
    r = max(1, int(radius))
    st = effective_step(r, step)
    centers: list[int] = []
    c = int(min_x) + r
    # 防御死循环：最多 (跨度/step)+2 条
    span = max(0, int(max_x) - int(min_x))
    guard = span // max(1, st) + 3
    while c - r <= int(max_x) and guard > 0:
        centers.append(c)
        c += st
        guard -= 1
    if not centers:  # 极窄区域兜底：至少一条
        centers.append(int(min_x) + r)
    return centers


def plan_bands(targets: Iterable[dict],
               radius: int = DEFAULT_PRINT_RADIUS,
               step: Optional[int] = None,
               margin: int = 0) -> list[Band]:
    """把世界坐标 targets（含 x/z）规划成 S 型扫描带列表。

    - ``margin``：在目标 Z 范围两侧额外外扩（通常传 0；建造区外扩另算）；
    - 奇偶带 Z 方向交替（S 型往返），最大化复用打印半径、减少折返空跑。
    """
    ts = [t for t in (targets or []) if "x" in t and "z" in t]
    if not ts:
        return []
    xs = [int(t["x"]) for t in ts]
    zs = [int(t["z"]) for t in ts]
    min_x, max_x = min(xs), max(xs)
    min_z, max_z = min(zs) - int(margin), max(zs) + int(margin)
    r = max(1, int(radius))
    centers = compute_band_centers(min_x, max_x, r, step)
    bands: list[Band] = []
    for i, c in enumerate(centers):
        bands.append(Band(
            index=i,
            x_center=c,
            x0=c - r,
            x1=c + r,
            z0=min_z,
            z1=max_z,
            direction=1 if i % 2 == 0 else -1,
        ))
    return bands


def band_for_x(x: int, bands: list[Band]) -> Optional[Band]:
    """给定世界 x，返回所属扫描带（用于「当前 Bot 所在扫描带高亮」）。"""
    for b in bands:
        if b.x0 <= int(x) <= b.x1:
            return b
    return None


# ──────────────────────────────────────────────────────────────
# 六、建造区越界判定（需求模块2.2）
# ──────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class BuildBounds:
    """合法建造作业边界（世界坐标闭区间）。投影包围盒 X/Z 四方向各外扩 margin。"""

    x0: int
    x1: int
    z0: int
    z1: int
    y_min: int = -64
    y_max: int = 320

    @classmethod
    def from_projection(cls, origin_x: int, origin_z: int,
                        size_x: int, size_z: int,
                        margin: int = DEFAULT_BUILD_MARGIN,
                        y_min: int = -64, y_max: int = 320) -> "BuildBounds":
        m = max(0, int(margin))
        return cls(
            x0=int(origin_x) - m,
            x1=int(origin_x) + max(0, int(size_x) - 1) + m,
            z0=int(origin_z) - m,
            z1=int(origin_z) + max(0, int(size_z) - 1) + m,
            y_min=int(y_min),
            y_max=int(y_max),
        )

    def contains(self, x: float, z: float, y: Optional[float] = None) -> bool:
        if not (self.x0 <= x <= self.x1 and self.z0 <= z <= self.z1):
            return False
        if y is not None and not (self.y_min <= y <= self.y_max):
            return False
        return True

    def bounds(self) -> tuple[int, int, int, int]:
        return (self.x0, self.z0, self.x1, self.z1)


def region_label_for(x: float, z: float, bounds: Optional[BuildBounds],
                     supply_points: Optional[list[tuple[float, float]]] = None,
                     spawn_points: Optional[list[tuple[float, float]]] = None,
                     radius: float = 24.0) -> str:
    """按坐标粗判 Bot 所处区域标签（A 在 runtime 调用；纯函数便于单测）。"""
    if bounds is not None and bounds.contains(x, z):
        return RegionLabel.BUILD
    for (sx, sz) in (supply_points or []):
        if abs(x - sx) <= radius and abs(z - sz) <= radius:
            return RegionLabel.SUPPLY
    for (px, pz) in (spawn_points or []):
        if abs(x - px) <= radius and abs(z - pz) <= radius:
            return RegionLabel.SPAWN
    return RegionLabel.UNKNOWN


# ──────────────────────────────────────────────────────────────
# 七、结构化 CLI 定时汇报（需求模块1.4）——日志行构造（纯函数）
# ──────────────────────────────────────────────────────────────
@dataclass
class BuildLogSnapshot:
    task_id: str
    bot_name: str
    x: float
    y: float
    z: float
    placed: int
    total: int
    rate: float          # blocks/s
    stage: str           # building/restocking/returning/waiting
    retries: int = 0
    region_label: str = RegionLabel.BUILD
    ts: str = ""

    def percent(self) -> float:
        return round((self.placed / self.total) * 100.0, 1) if self.total else 0.0

    def to_line(self) -> str:
        """单行结构化日志（中文键名，便于人读 + 可 grep）。"""
        return (
            f"[建造汇报] 任务={self.task_id} Bot={self.bot_name} "
            f"坐标=({self.x:.1f},{self.y:.1f},{self.z:.1f}) "
            f"进度={self.placed}/{self.total}({self.percent()}%) "
            f"速度={self.rate:.2f}块/s 阶段={self.stage} 区域={self.region_label} "
            f"重试={self.retries}" + (f" 时间={self.ts}" if self.ts else "")
        )


# ──────────────────────────────────────────────────────────────
# 八、WebSocket 事件名（后端 ↔ 前端 Socket.IO）
# ──────────────────────────────────────────────────────────────
class SocketEvent:
    BUILD_PROGRESS = "build_progress"
    BUILD_PROGRESS_DELTA = "build_progress_delta"
    SERVER_STATUS_UPDATE = "server_status_update"
    BOT_STATUS_UPDATE = "bot_status_update"
    DISPATCH_QUEUE_UPDATE = "dispatch_queue_update"
    TASK_QUEUE_UPDATE = "task_queue_update"
    BUILD_BOT_STATUS = "build_bot_status"
