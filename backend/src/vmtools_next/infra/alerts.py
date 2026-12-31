"""告警引擎：按阈值规则评估监控指标，命中时触发回调。

规则由 main.py 在启动时注册，指标来自 MonitorCollector。
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Optional, Callable, Awaitable

logger = logging.getLogger("vmtools.alerts")

# 告警回调参数：(规则名, 严重级别, 消息, 指标值, 指标名)
# 多传一个指标名，订阅方才能按指标决定是否往 QQ 群推送，
# 例如磁盘占用告警只留网页时间线、不刷群。
AlertCallback = Callable[[str, str, str, float, str], Awaitable[None]]

# 监控指标汉化（用于告警消息与前端展示）
METRIC_LABELS: dict[str, str] = {
    "cpu_percent": "CPU 使用率",
    "memory_percent": "内存占用",
    "disk_percent": "磁盘占用",
}

SEVERITY_LABELS: dict[str, str] = {
    "warning": "警告",
    "critical": "严重",
    "error": "错误",
}


def zh_metric(metric_name: str) -> str:
    """监控指标英文名 → 中文名（未知原样返回）。"""
    return METRIC_LABELS.get(metric_name, metric_name)


def zh_severity(severity: str) -> str:
    """严重级别英文 → 中文（未知原样返回）。"""
    return SEVERITY_LABELS.get(severity, severity)


class AlertRule:
    """基于阈值的告警规则（支持持续时长与滞回，避免长期高位反复刷屏）。

    三个防刷屏机制（缺一不可，详见 ``AlertEngine._evaluate_rules``）：

    1. ``sustain_seconds``：指标必须**连续**越限满这么多秒才允许报警。
       原实现只要单次采样越限就报，磁盘长期停在 90% 就会每轮都命中。
    2. ``clear_threshold``：滞回带下沿。指标回落到该值以下才重新武装规则；
       只在阈值上下抖动（例如 95.0 → 94.9 → 95.1）不会重复报警。
    3. ``fired``（锁存）：一轮越限周期内**最多只报一次**，不会靠冷却时间
       到期后继续循环刷群。
    """

    def __init__(self, name: str, metric_name: str, operator: str,
                 threshold: float, severity: str = "warning",
                 cooldown_seconds: int = 300,
                 sustain_seconds: float = 0,
                 clear_threshold: Optional[float] = None):
        self.name = name
        self.metric_name = metric_name
        self.operator = operator
        self.threshold = threshold
        self.severity = severity
        self.cooldown_seconds = cooldown_seconds
        # 持续越限时长要求（秒）。0 表示不做持续判定（兼容旧规则行为）。
        self.sustain_seconds = float(sustain_seconds)
        # 解除阈值（滞回下沿）。None 时退化为「回落到阈值本身即解除」。
        self.clear_threshold = clear_threshold
        self.last_triggered: float = 0
        self.enabled: bool = True  # 规则启用状态（接口 /api/monitor/alerts 依赖此字段）
        # ── 运行期状态（由 AlertEngine 维护，重启进程即重置）──
        # 本轮越限的起始时间；None 表示当前不在越限周期内。
        self.breach_since: Optional[float] = None
        # 本轮越限的**累计**越限秒数（只累加真正越限的时间，不含滞回带内的空档）。
        self.breach_accum: float = 0.0
        # 上次参与累计的时间戳，用于按轮次间隔累加。
        self.last_hit_ts: Optional[float] = None
        # 本轮越限是否已经报过（锁存）。回落到 clear_threshold 以下才复位。
        self.fired: bool = False

    def evaluate(self, value: float) -> bool:
        """判断指标值是否命中阈值。"""
        ops = {
            ">": lambda a, b: a > b,
            "<": lambda a, b: a < b,
            ">=": lambda a, b: a >= b,
            "<=": lambda a, b: a <= b,
            "==": lambda a, b: a == b,
        }
        op = ops.get(self.operator)
        if not op:
            return False
        return op(value, self.threshold)

    def is_cleared(self, value: float) -> bool:
        """指标是否已回落到解除阈值（本轮越限结束，规则可重新武装）。

        用 ``clear_threshold`` 而不是 ``threshold`` 做判定，是为了形成滞回带：
        阈值 95、解除 92 时，指标在 92~95 之间徘徊既不算「已恢复」也不会重复报警。
        """
        boundary = self.threshold if self.clear_threshold is None else self.clear_threshold
        if self.operator in (">", ">="):
            return value <= boundary
        if self.operator in ("<", "<="):
            return value >= boundary
        return value != boundary

    def is_on_cooldown(self) -> bool:
        """是否仍在冷却期。

        ``last_triggered`` 为 0 表示「从未触发过」，必须直接返回 False。
        原实现靠 ``time.time() - 0`` 自然很大来间接成立，但那依赖系统时钟
        已远大于 cooldown_seconds；一旦时钟被替换/回拨（测试、容器时钟同步），
        就会把「从未触发」误判成「冷却中」，导致规则永远不报警。
        """
        if self.last_triggered <= 0:
            return False
        return (time.time() - self.last_triggered) < self.cooldown_seconds


class AlertEngine:
    """按采集到的指标逐条评估告警规则。"""

    def __init__(self, check_interval: int = 30):
        self._rules: list[AlertRule] = []
        self._check_interval = check_interval
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._callback: Optional[AlertCallback] = None
        self._metrics_provider: Optional[Callable[[], dict]] = None
        # 告警事件历史（最近触发记录；前端「告警时间线」数据源）
        self._events: deque = deque(maxlen=200)
        # 上一轮参与评估的指标样本时间戳，用于跳过重复样本（见 _check_loop）
        self._last_metrics_ts: Optional[float] = None

    def set_callback(self, callback: AlertCallback) -> None:
        self._callback = callback

    def set_metrics_provider(self, provider: Callable) -> None:
        self._metrics_provider = provider

    def add_rule(self, rule: AlertRule) -> None:
        self._rules.append(rule)
        logger.info("Added alert rule: %s (%s %s %.1f)", rule.name, rule.metric_name, rule.operator, rule.threshold)

    def remove_rule(self, name: str) -> bool:
        """按名称移除一条规则，返回是否移除成功。"""
        for i, rule in enumerate(self._rules):
            if rule.name == name:
                self._rules.pop(i)
                logger.info("Removed alert rule: %s", name)
                return True
        return False

    def clear_rules(self) -> None:
        """清空全部规则。"""
        self._rules.clear()
        logger.info("All alert rules cleared")

    def add_default_rules(self) -> None:
        """注册默认告警规则。

        阈值设计原则（2026-11-17 调整，解决「磁盘 90% 就一直往群里刷」）：

        · 磁盘 / 内存：只在**真正会出事**的极端水位才报，并且要求持续越限，
          不再对「长期缓慢占用」的常态高位报警。
        · CPU：瞬时打满是正常的（建造/扫描/编译都会打满），只有**持续 100%
          满载**才说明卡死或死循环，因此用长持续时间判定。
        · 磁盘规则保留：它仍会写入网页告警时间线并推送 Socket.IO，
          只是不往 QQ 群发（由 main.py 的告警回调按配置静音）。
          直接删掉这条规则会连带砍掉前端告警，不要这么做。
        """
        # ── CPU：瞬时 100% 属正常，必须连续满载 15 分钟才报警 ──
        # 告警引擎 30s 一轮，15 分钟 = 连续 30 轮都 >= 99.5%。
        self.add_rule(AlertRule(
            "CPU 长时间满载", "cpu_percent", ">=", 99.5, "critical",
            cooldown_seconds=3600, sustain_seconds=900,
            clear_threshold=90.0,
        ))
        # ── 内存：90% 是 Linux 常态（page cache 会吃满），极端水位才报 ──
        self.add_rule(AlertRule(
            "内存占用极高", "memory_percent", ">=", 97.0, "warning",
            cooldown_seconds=3600, sustain_seconds=600,
            clear_threshold=90.0,
        ))
        self.add_rule(AlertRule(
            "内存即将耗尽", "memory_percent", ">=", 99.0, "critical",
            cooldown_seconds=3600, sustain_seconds=300,
            clear_threshold=94.0,
        ))
        # ── 磁盘：只剩一点点空间才是真事故；持续 1 小时才报，且不刷群 ──
        self.add_rule(AlertRule(
            "磁盘空间即将耗尽", "disk_percent", ">=", 97.0, "warning",
            cooldown_seconds=21600, sustain_seconds=3600,
            clear_threshold=90.0,
        ))
        self.add_rule(AlertRule(
            "磁盘空间耗尽", "disk_percent", ">=", 99.0, "critical",
            cooldown_seconds=21600, sustain_seconds=600,
            clear_threshold=94.0,
        ))

    def get_events(self, count: int = 100) -> list[dict]:
        """最近触发的告警事件历史（新→旧）。"""
        events = list(self._events)
        events.reverse()
        return events[:count]

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._check_loop())
        logger.info("Alert engine started (interval=%ds, rules=%d)",
                     self._check_interval, len(self._rules))

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()

    async def _check_loop(self) -> None:
        while self._running:
            try:
                if self._metrics_provider:
                    metrics = self._metrics_provider()
                    if metrics:
                        # 去重：采集循环（默认 10s）比告警评估（默认 30s）快，
                        # 同一个样本会被评估多次。若不去重，持续时长会按「评估次数」
                        # 累加而不是按真实时间；采集停摆时更会用同一条陈旧样本
                        # 一路累加到满足 sustain 条件，凭空报出「已持续 N 分钟」。
                        ts = metrics.get("timestamp")
                        if ts is not None and ts == self._last_metrics_ts:
                            await asyncio.sleep(self._check_interval)
                            continue
                        self._last_metrics_ts = ts
                        await self._evaluate_rules(metrics)
            except Exception as e:
                logger.warning("Alert check error: %s", e)
            await asyncio.sleep(self._check_interval)

    async def _evaluate_rules(self, metrics: dict) -> None:
        """逐条评估规则，命中且满足持续时长 / 滞回 / 锁存条件才触发告警。

        防刷屏的三道闸（对应「磁盘 90% 就一直刷群」的根因）：

        1. **滞回解除**：指标回落到 ``clear_threshold`` 以下，本轮越限才结束、
           规则重新武装。仅在阈值附近抖动不会反复触发。
        2. **持续时长**：``breach_since`` 记录本轮越限起点，连续越限满
           ``sustain_seconds`` 才允许报警。单次毛刺直接忽略。
        3. **锁存**：``fired`` 置位后，本轮越限周期内不再重复报警；
           即使 ``cooldown_seconds`` 到期也不会继续刷。
        """
        now = time.time()
        for rule in self._rules:
            value = metrics.get(rule.metric_name)
            if value is None:
                continue

            # ① 未启用 / 已停用的规则不参与评估
            if not rule.enabled:
                continue

            hit = rule.evaluate(value)

            # ② 指标已回落到解除阈值 → 结束本轮越限，复位状态等下次
            if not hit and rule.is_cleared(value):
                if rule.breach_since is not None or rule.fired:
                    logger.info("Alert rule recovered: %s (value=%.1f)", rule.name, value)
                rule.breach_since = None
                rule.breach_accum = 0.0
                rule.last_hit_ts = None
                rule.fired = False
                continue

            # ③ 未命中阈值但仍在滞回带内（越限已解除、尚未回到 clear_threshold）：
            #    保留本轮状态不归零，避免指标在阈值附近抖动时反复重新计时。
            if not hit:
                # 滞回带内不计入累计越限时长：清空上次命中时间，避免下次命中时
                # 把整段滞回带空档加到 breach_accum。
                rule.last_hit_ts = None
                continue

            # ④ 命中阈值：按轮次间隔累加**实际**越限时长。
            #    不用「now - breach_since」是因为滞回带内的空档会被虚算进去，
            #    导致消息里的「已持续 N 分钟」被夸大。
            if rule.breach_since is None:
                rule.breach_since = now
                rule.breach_accum = 0.0
                rule.last_hit_ts = None
            if rule.last_hit_ts is not None:
                rule.breach_accum += max(0.0, now - rule.last_hit_ts)
            rule.last_hit_ts = now

            sustained = rule.breach_accum
            if sustained < rule.sustain_seconds:
                logger.debug(
                    "Alert rule %s breaching %.0fs / %.0fs required (value=%.1f)",
                    rule.name, sustained, rule.sustain_seconds, value,
                )
                continue

            # ⑤ 锁存：本轮越限已经报过，不再重复
            if rule.fired:
                continue

            # ⑥ 冷却：兜底保护，避免极端情况下高频触发
            if rule.is_on_cooldown():
                continue

            message = f"{rule.name}，当前 {value:.1f}%，阈值 {rule.operator} {rule.threshold}%"
            if rule.sustain_seconds > 0:
                # 用「累计」而不是「已持续」：期间允许短暂回落到解除阈值以上的
                # 滞回带（那段不计时也不清零），说「已持续」会夸大时长。
                message += f"（累计满载 {int(sustained // 60)} 分钟）"
            logger.warning("ALERT [%s]: %s", rule.severity, message)
            callback_ok = True
            if self._callback:
                try:
                    await self._callback(rule.name, rule.severity, message, value, rule.metric_name)
                except Exception as e:
                    logger.warning("Alert callback error: %s", e)
                    callback_ok = False
            # 只有回调成功（或没有回调）才开始冷却计时并锁存，
            # 回调失败时保持未锁存，下一轮可以重试（QQ 发送失败不该吞掉告警）。
            if callback_ok:
                rule.last_triggered = now
                rule.fired = True
            # 记录告警事件历史（前端时间线 + API 查询）
            self._events.append({
                "timestamp": now,
                "name": rule.name,
                "severity": rule.severity,
                "metric_name": rule.metric_name,
                "value": round(float(value), 2),
                "operator": rule.operator,
                "threshold": rule.threshold,
                "message": message,
            })
