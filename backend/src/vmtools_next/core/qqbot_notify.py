"""QQ 群通知服务：把后端与各实例的事件转发到配置好的 QQ 群。"""
from __future__ import annotations

import asyncio
import time
from typing import Optional

from vmtools_next.adapters.qqbot import QqBotClient
from vmtools_next.config import get_config
from vmtools_next.infra.logging import get_logger

logger = get_logger("qqbot.notify")

_qq_client: Optional[QqBotClient] = None
_broadcast_task: Optional[asyncio.Task] = None

# ── 同类事件去重（防刷屏）─────────────────────────────────────
# 实例崩溃 → 自动重连 → 再次崩溃 这种循环里，每条通知都是「真实发生」的，
# 但对着群友就是刷屏。这里按 (事件键) 做滑动窗口去重：
# 同一个 key 在窗口内只发第一条，后续丢弃并记 debug 日志。
# 只用于**重复性事件**（重连开始/成功、上下线），一次性事件（后端启动/停止）不走这里。
_EVENT_DEDUP_WINDOW = 120.0  # 秒
_event_last_sent: dict[str, float] = {}


def _should_send(key: str, window: float = _EVENT_DEDUP_WINDOW) -> bool:
    """判断某个事件键是否允许发送（窗口内重复则拒绝）。"""
    now = time.time()
    last = _event_last_sent.get(key)
    if last is not None and (now - last) < window:
        return False
    _event_last_sent[key] = now
    # 顺手清理过期键，避免长期运行后字典无限增长
    if len(_event_last_sent) > 512:
        for k in [k for k, ts in _event_last_sent.items() if now - ts >= window]:
            _event_last_sent.pop(k, None)
    return True


# ── 群级发送节流（底层兜底）────────────────────────────────────
# QQ 官方限流：单群 20 条/分钟（已认证机器人）。这里留余量取 15 条/分钟，
# 超过就直接丢弃并告警 —— 宁可少发一条，也不要把群刷爆或触发平台封禁。
_GROUP_RATE_LIMIT = 15
_GROUP_RATE_WINDOW = 60.0
_group_send_times: dict[str, list[float]] = {}

# 高优先级消息独立配额（不占用普通配额）。
# 背景：15 条/分钟的桶是所有消息共用的，一批 tracked 玩家集体上下线
# （服务器重启 / BlueMap 抖动）就能吃光全部配额，随后「磁盘写满」级别的
# critical 告警会被静默丢弃 —— 这恰恰是最不该丢的那条。
# 高优先级单独给 5 条/分钟，且不与普通消息互相挤占。
_HIGH_PRIORITY_LIMIT = 5
_high_priority_send_times: dict[str, list[float]] = {}


def _allow_group_send(group_id: str, priority: str = "normal") -> bool:
    """按滑动窗口判断该群当前是否还有发送额度。

    参数：
        priority: "high" 走高优先级独立配额（用于 critical 告警），
                  其它值走普通配额。
    """
    now = time.time()
    if priority == "high":
        times = _high_priority_send_times.setdefault(group_id, [])
        limit = _HIGH_PRIORITY_LIMIT
    else:
        times = _group_send_times.setdefault(group_id, [])
        limit = _GROUP_RATE_LIMIT
    # 剔除窗口外的历史记录
    cutoff = now - _GROUP_RATE_WINDOW
    while times and times[0] < cutoff:
        times.pop(0)
    if len(times) >= limit:
        return False
    times.append(now)
    return True


async def start() -> bool:
    """启动 QQ 群通知服务，返回是否启动成功。"""
    global _qq_client
    config = get_config().qqbot
    if not config.enabled or not config.app_id:
        return False
    if not config.notify_groups:
        logger.info("QQ Bot enabled but no notify_groups configured, skipping")
        return False

    _qq_client = QqBotClient(
        app_id=config.app_id,
        app_secret=config.app_secret,
        sandbox=config.sandbox,
    )
    ok = await _qq_client.start()
    if ok:
        logger.info("QQ Bot notification service started, groups={}", config.notify_groups)
        # 上线提醒按配置开关发送，避免不需要的群消息
        if config.notify_on_start:
            await broadcast("后端已启动")
        # 启动 WebSocket 监听，接收群内 @机器人 的指令（例如 /list）
        await _qq_client.start_ws_listener()
    return ok


async def stop():
    """停止 QQ 群通知服务。"""
    global _qq_client, _broadcast_task
    config = get_config().qqbot
    # 原来还判断 _broadcast_task is None，但该变量从未被赋值、恒为真，
    # 等于把 notify_on_stop 开关架空了。这里改成只看开关本身。
    if _qq_client and config.notify_on_stop:
        await broadcast("后端已停止")
    if _qq_client:
        await _qq_client.stop()
        _qq_client = None
    if _broadcast_task:
        _broadcast_task.cancel()
        _broadcast_task = None
    logger.info("QQ Bot notification service stopped")


async def broadcast(message: str, mention_openids: list[str] | None = None,
                    priority: str = "normal") -> None:
    """向所有配置的 QQ 群发送同一条消息。

    参数：
        message: 消息正文
        mention_openids: 需要 @ 的 QQ openid 列表；为 None 时用配置里的 mention_openids
        priority: "high" 走高优先级独立配额（critical 告警用），不与普通消息抢配额
    """
    if not _qq_client:
        # 原来静默 return：QQ 启动失败后所有通知消失且无任何痕迹，排障时
        # 完全看不出「为什么群里没消息」。补一条 debug。
        logger.debug("QQ 客户端未启动，跳过广播：{}", message[:60])
        return
    config = get_config().qqbot
    targets = mention_openids if mention_openids is not None else config.mention_openids

    # 逐群隔离 + 群级发送节流：QQ 官方限流是单群 20 条/分钟，超了会 429
    # 且可能短时封禁。底层兜一道闸，避免任何上层逻辑失控时把群刷爆。
    for group_id in config.notify_groups:
        if not _allow_group_send(group_id, priority=priority):
            logger.warning(
                "QQ 群 {} 发送过于频繁（{}优先级超过配额），本条已丢弃：{}",
                group_id, "高" if priority == "high" else "普通", message[:80],
            )
            continue
        try:
            await _qq_client.send_group_message(group_id, message, mention_openids=targets)
        except Exception as exc:
            logger.warning("QQ broadcast failed for group {}: {}", group_id, exc)


async def notify_mcc_event(
    instance_name: str,
    event: str,  # "running" / "started" / "stopped" / "crashed" / "error"
    extra: str = "",
) -> None:
    """把 MCC 实例的状态变化发到 QQ 群。"""
    config = get_config().qqbot
    if not config.enabled:
        return
    # 掉线提醒单独受开关控制
    if event == "crashed" and not config.notify_on_crash:
        return
    # 同一实例的掉线通知去重：崩溃重启循环里每轮都会触发一次，
    # 不去重就会变成「每 30 秒一条掉线」的刷屏。
    if event in ("crashed", "error") and not _should_send(f"mcc:{event}:{instance_name}"):
        logger.debug("掉线通知去重命中，跳过：{} {}", instance_name, event)
        return

    labels = {
        "running": "已上线",
        "started": "已上线",
        "stopped": "已下线",
        "crashed": "已掉线",
        "error": "运行异常",
    }
    label = labels.get(event, event)

    msg = f"[{instance_name}] {label}"
    if extra:
        msg = f"[{instance_name}] {extra}"
    await broadcast(msg)


async def notify_mcc_chat(instance_name: str, player: str, message: str) -> None:
    """转发游戏内聊天到 QQ 群。

    玩家发言属于用户原话，原样转发，不做润色或改写。
    """
    config = get_config().qqbot
    if not config.enabled or not config.notify_on_chat:
        return
    await broadcast(f"[{instance_name}] {player}: {message}")


# ── 自动重连通知 ──────────────────────────────────────────────

async def notify_reconnect_started(instance_name: str) -> None:
    """断线后开始自动重连。"""
    config = get_config().qqbot
    if not config.enabled:
        return
    # 重连风暴去重：mcc_process_manager 里有两条路径都会调用本函数
    # （_watch_exit_loop 与 _check_auto_reconnect），同一次掉线可能各调一次；
    # 重连反复失败时更会每轮都发。窗口内只保留第一条。
    if not _should_send(f"reconnect_start:{instance_name}", window=300.0):
        logger.debug("重连开始通知去重命中，跳过：{}", instance_name)
        return
    await broadcast(f"[{instance_name}] 开始自动重连")


async def notify_reconnect_success(instance_name: str) -> None:
    """自动重连成功（机器人已确认进入服务器）。"""
    config = get_config().qqbot
    if not config.enabled:
        return
    if not _should_send(f"reconnect_ok:{instance_name}"):
        logger.debug("重连完成通知去重命中，跳过：{}", instance_name)
        return
    await broadcast(f"[{instance_name}] 重连完成")


# ── 服务器侧探测到的上下线通知 ──────────────────────────────────

async def notify_instance_online(instance_name: str) -> None:
    """实例上线（由 BlueMap 接口探测到）。"""
    config = get_config().qqbot
    if not config.enabled:
        return
    # BlueMap 轮询存在抖动（已由 bluemap_monitor 的防抖兜底），这里再加一道
    # 通知层去重，避免实例反复被判定上下线时刷屏。
    if not _should_send(f"online:{instance_name}"):
        logger.debug("上线通知去重命中，跳过：{}", instance_name)
        return
    await broadcast(f"[{instance_name}] 已上线")


async def notify_instance_offline(instance_name: str) -> None:
    """实例下线（由 BlueMap 接口探测到）。"""
    config = get_config().qqbot
    if not config.enabled:
        return
    if not _should_send(f"offline:{instance_name}"):
        logger.debug("下线通知去重命中，跳过：{}", instance_name)
        return
    await broadcast(f"[{instance_name}] 已下线")
