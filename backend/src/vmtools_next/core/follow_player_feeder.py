"""自动追随玩家 —— BlueMap 在线玩家位置喂给 Bot 的后台任务。

Rust Bot 只能看到客户端实体追踪范围（默认约 48~64 格）内的玩家实体；目标走远后
需要外部坐标源继续寻路。本模块周期读取 BlueMap 监控缓存的在线玩家坐标，经
``follow_player_update`` RPC 喂给 Bot；Bot 侧按维度校验并在目标进入实体追踪范围后
自动改回使用实时实体坐标。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Optional

logger = logging.getLogger("vmtools.follow_feeder")

GetClient = Callable[[], Any]
GetPosition = Callable[[str], Optional[dict]]


class FollowPlayerFeeder:
    """管理每个 Bot 实例的追随位置喂送协程（同一实例重复 start 会替换旧任务）。"""

    def __init__(self, interval_s: float = 2.0, request_timeout_s: float = 3.0):
        self.interval_s = max(0.5, float(interval_s))
        self.request_timeout_s = max(0.5, float(request_timeout_s))
        self._tasks: dict[str, asyncio.Task] = {}
        self._targets: dict[str, str] = {}
        self.updates_sent = 0
        self.last_error: Optional[str] = None

    def start(
        self,
        key: str,
        *,
        bot_id: str,
        player: str,
        get_client: GetClient,
        get_position: GetPosition,
    ) -> bool:
        """开始/重启某实例的坐标喂送；返回是否成功创建任务。"""
        self.stop(key)
        player = (player or "").strip()
        if not player:
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.debug("follow feeder start without running loop (key=%s)", key)
            return False
        task = loop.create_task(self._run(key, bot_id, player, get_client, get_position))
        self._tasks[key] = task
        self._targets[key] = player
        return True

    def stop(self, key: str) -> None:
        self._targets.pop(key, None)
        task = self._tasks.pop(key, None)
        if task is not None and not task.done():
            task.cancel()

    def stop_all(self) -> None:
        for key in list(self._tasks.keys()):
            self.stop(key)

    def is_running(self, key: str) -> bool:
        task = self._tasks.get(key)
        return task is not None and not task.done()

    def running_keys(self) -> list[str]:
        return [key for key, task in list(self._tasks.items()) if not task.done()]

    def target_of(self, key: str) -> Optional[str]:
        return self._targets.get(key)

    async def _run(
        self,
        key: str,
        bot_id: str,
        player: str,
        get_client: GetClient,
        get_position: GetPosition,
    ) -> None:
        current = asyncio.current_task()
        try:
            while True:
                try:
                    pos = get_position(player)
                    client = get_client()
                    if pos and client is not None and getattr(client, "is_connected", False):
                        params: dict[str, Any] = {
                            "player": player,
                            "x": float(pos.get("x", 0.0)),
                            "y": float(pos.get("y", 0.0)),
                            "z": float(pos.get("z", 0.0)),
                            "world": str(pos.get("world") or ""),
                        }
                        if bot_id:
                            params["bot_id"] = bot_id
                        await client._send_request(
                            "follow_player_update",
                            params,
                            timeout=self.request_timeout_s,
                        )
                        self.updates_sent += 1
                        self.last_error = None
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # 单次失败不终止循环，下轮继续喂
                    self.last_error = str(exc)
                    logger.debug("follow feeder %s update failed: %s", key, exc)
                await asyncio.sleep(self.interval_s)
        except asyncio.CancelledError:
            pass
        finally:
            if self._tasks.get(key) is current:
                self._tasks.pop(key, None)
                self._targets.pop(key, None)


_FEEDER: Optional[FollowPlayerFeeder] = None


def get_follow_feeder() -> FollowPlayerFeeder:
    global _FEEDER
    if _FEEDER is None:
        _FEEDER = FollowPlayerFeeder()
    return _FEEDER


def stop_all_follow_feeders() -> None:
    global _FEEDER
    if _FEEDER is not None:
        _FEEDER.stop_all()


def reset_follow_feeder_for_test() -> FollowPlayerFeeder:
    """测试辅助：丢弃旧单例并返回全新实例。"""
    global _FEEDER
    if _FEEDER is not None:
        _FEEDER.stop_all()
    _FEEDER = FollowPlayerFeeder(interval_s=0.5, request_timeout_s=1.0)
    return _FEEDER
