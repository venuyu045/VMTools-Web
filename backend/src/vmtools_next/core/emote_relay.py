"""头顶表情中继（EmoteRelay）—— 复用标点房间与长轮询语义的内存转发引擎。

端点挂在 ``/api/ping/rooms/{roomId}/emotes``，与标点共用同一套 JWT（``aud ∈ {ping, fashion}``）
与房间键（``sha256(serverAddress)[0:16]``）。
"""
from __future__ import annotations

import asyncio
import math
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from vmtools_next.core.ping_relay import (
    DEFAULT_MAX_ROOMS,
    DEFAULT_MAX_WAITERS_PER_ROOM,
    DEFAULT_MAX_WAIT_TIMEOUT_SECONDS,
    DEFAULT_RATE_LIMIT,
    DEFAULT_RATE_WINDOW_SECONDS,
    DEFAULT_ROOM_IDLE_SECONDS,
    DEFAULT_WAIT_TIMEOUT_SECONDS,
    PRUNE_EVERY_PUBLISHES,
    PingRelayError,
    SlidingWindowLimiter,
    _Waiter,
    normalize_room_id,
    normalize_uuid,
    validate_dimension,
    validate_player_name,
)

EMOTE_ID_RE = re.compile(r"^[a-zA-Z0-9_.:-]{1,64}$")
DEFAULT_EMOTE_DURATION_MS = 3500
MIN_EMOTE_DURATION_MS = 1000
MAX_EMOTE_DURATION_MS = 10000
DEFAULT_MAX_EMOTES_PER_ROOM = 100
DEFAULT_MAX_EMOTE_WAITERS_TOTAL = 2500


def validate_emote_id(value: object) -> str:
    """校验表情 ID（字母/数字/下划线/点/冒号/短横线，1~64 位）。"""
    raw = str(value or "").strip()
    if not EMOTE_ID_RE.match(raw):
        raise PingRelayError("bad_request", "emoteId 格式非法或长度超过 64")
    return raw


def clamp_duration_ms(value: Optional[int]) -> int:
    """夹紧展示时长到 [1000, 10000] ms，缺省 3500 ms。"""
    if value is None:
        return DEFAULT_EMOTE_DURATION_MS
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise PingRelayError("bad_request", "durationMs 必须是整数")
    return max(MIN_EMOTE_DURATION_MS, min(MAX_EMOTE_DURATION_MS, parsed))


@dataclass(frozen=True)
class Emote:
    """房间内的一条广播表情。"""

    id: str
    seq: int
    player_uuid: str
    player_name: str
    dimension: str
    emote_id: str
    duration_ms: int
    server_time: int
    expires_at: int
    expires_mono: float = field(repr=False)


@dataclass(frozen=True)
class EmoteBatch:
    """一次拉取返回：当前最大 seq + 服务端时间戳 + 表情列表。"""

    seq: int
    server_time: int
    emotes: list[Emote]


class _EmoteRoom:
    __slots__ = ("room_id", "seq", "emotes", "waiters", "last_active")

    def __init__(self, room_id: str, now: float):
        self.room_id = room_id
        self.seq = 0
        self.emotes: list[Emote] = []
        self.waiters: set[_Waiter] = set()
        self.last_active = now


class EmoteRelay:
    """纯内存表情中继（支持跨房间并发隔离与事件驱动长轮询）。"""

    def __init__(
        self,
        *,
        clock: Optional[Callable[[], float]] = None,
        wall_clock: Optional[Callable[[], float]] = None,
        id_factory: Optional[Callable[[], str]] = None,
    ):
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or time.time
        self._id_factory = id_factory or (lambda: secrets.token_hex(8))
        self._lock = threading.RLock()
        self._rooms: dict[str, _EmoteRoom] = {}
        self._waiters: set[_Waiter] = set()
        self._limiter = SlidingWindowLimiter(
            DEFAULT_RATE_LIMIT, DEFAULT_RATE_WINDOW_SECONDS
        )
        self._publish_count = 0

    def _now(self) -> float:
        return float(self._clock())

    def _now_ms(self) -> int:
        return int(self._wall_clock() * 1000)

    def publish(
        self,
        *,
        room_id: str,
        player_uuid: str,
        player_name: str = "",
        dimension: Optional[str] = None,
        emote_id: str,
        duration_ms: Optional[int] = None,
        client_time: Optional[int] = None,
    ) -> Emote:
        room_key = normalize_room_id(room_id)
        dim = validate_dimension(dimension or "minecraft:overworld", optional=False)
        clean_emote_id = validate_emote_id(emote_id)
        clean_duration = clamp_duration_ms(duration_ms)
        uuid_value = normalize_uuid(player_uuid)
        name_value = validate_player_name(player_name)

        self._limiter.check(
            uuid_value, now=self._now(), message="表情发送过于频繁，请稍后再试"
        )

        now = self._now()
        now_ms = self._now_ms()
        waiters: list[_Waiter] = []
        with self._lock:
            room = self._rooms.get(room_key)
            if room is None:
                room = self._create_room_locked(room_key, now)
            self._prune_emotes_locked(room, now)
            if len(room.emotes) >= DEFAULT_MAX_EMOTES_PER_ROOM:
                # 丢弃最旧条目，避免表情高频发送阻塞房间
                room.emotes = room.emotes[-(DEFAULT_MAX_EMOTES_PER_ROOM - 1):]
            room.seq += 1
            emote = Emote(
                id=self._id_factory(),
                seq=room.seq,
                player_uuid=uuid_value,
                player_name=name_value,
                dimension=dim,
                emote_id=clean_emote_id,
                duration_ms=clean_duration,
                server_time=now_ms,
                expires_at=now_ms + clean_duration,
                expires_mono=now + (clean_duration / 1000.0),
            )
            room.emotes.append(emote)
            room.last_active = now
            self._publish_count += 1
            if self._publish_count % PRUNE_EVERY_PUBLISHES == 0:
                self._prune_idle_rooms_locked(now)
            waiters = list(room.waiters)

        for waiter in waiters:
            waiter.wake()
        return emote

    def snapshot(
        self,
        room_id: str,
        since: int = 0,
        dimension: Optional[str] = None,
        *,
        create: bool = False,
    ) -> EmoteBatch:
        room_key = normalize_room_id(room_id)
        since_value = max(0, int(since or 0))
        dim = validate_dimension(dimension, optional=True)
        now = self._now()
        with self._lock:
            room = self._rooms.get(room_key)
            if room is None:
                if not create:
                    return EmoteBatch(seq=0, server_time=self._now_ms(), emotes=[])
                room = self._create_room_locked(room_key, now)
            self._prune_emotes_locked(room, now)
            room.last_active = now
            emotes = [
                e
                for e in room.emotes
                if e.seq > since_value and (dim is None or e.dimension == dim)
            ]
            return EmoteBatch(seq=room.seq, server_time=self._now_ms(), emotes=emotes)

    async def wait_for_emotes(
        self,
        room_id: str,
        since: int = 0,
        timeout: Optional[float] = None,
        dimension: Optional[str] = None,
    ) -> EmoteBatch:
        room_key = normalize_room_id(room_id)
        since_value = max(0, int(since or 0))
        dim = validate_dimension(dimension, optional=True)
        wait_seconds = self._clamp_timeout(timeout)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_seconds
        while True:
            batch = self.snapshot(room_key, since_value, dim, create=False)
            if batch.emotes:
                return batch
            remaining = deadline - loop.time()
            if remaining <= 0:
                return batch
            waiter = self._try_add_waiter(room_key, loop)
            if waiter is None:
                return self.snapshot(room_key, since_value, dim, create=False)
            try:
                batch = self.snapshot(room_key, since_value, dim, create=False)
                if batch.emotes:
                    return batch
                await asyncio.wait_for(waiter.event.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                return self.snapshot(room_key, since_value, dim, create=False)
            finally:
                self._remove_waiter(room_key, waiter)

    def reset(self) -> None:
        with self._lock:
            self._rooms.clear()
            self._waiters.clear()
        self._limiter.reset()

    @staticmethod
    def _clamp_timeout(timeout: Optional[float]) -> float:
        try:
            value = DEFAULT_WAIT_TIMEOUT_SECONDS if timeout is None else float(timeout)
        except (TypeError, ValueError):
            value = DEFAULT_WAIT_TIMEOUT_SECONDS
        if not math.isfinite(value):
            value = DEFAULT_WAIT_TIMEOUT_SECONDS
        return max(0.0, min(value, DEFAULT_MAX_WAIT_TIMEOUT_SECONDS))

    def _create_room_locked(self, room_key: str, now: float) -> _EmoteRoom:
        if len(self._rooms) >= DEFAULT_MAX_ROOMS:
            self._prune_idle_rooms_locked(now)
            if len(self._rooms) >= DEFAULT_MAX_ROOMS:
                raise PingRelayError(
                    "room_full", "服务端房间数已达上限，请稍后再试", 429, retry_after=5
                )
        room = _EmoteRoom(room_key, now)
        self._rooms[room_key] = room
        return room

    def _prune_idle_rooms_locked(self, now: float) -> None:
        for room_key in list(self._rooms):
            room = self._rooms[room_key]
            if room.waiters:
                continue
            if now - room.last_active >= DEFAULT_ROOM_IDLE_SECONDS:
                self._rooms.pop(room_key, None)

    @staticmethod
    def _prune_emotes_locked(room: _EmoteRoom, now: float) -> None:
        if room.emotes:
            room.emotes = [e for e in room.emotes if e.expires_mono > now]

    def _try_add_waiter(
        self, room_key: str, loop: asyncio.AbstractEventLoop
    ) -> Optional[_Waiter]:
        now = self._now()
        with self._lock:
            room = self._rooms.get(room_key)
            if room is None:
                room = self._create_room_locked(room_key, now)
            if len(room.waiters) >= DEFAULT_MAX_WAITERS_PER_ROOM:
                return None
            if len(self._waiters) >= DEFAULT_MAX_EMOTE_WAITERS_TOTAL:
                raise PingRelayError(
                    "server_busy", "服务端表情长轮询连接数已达上限，请稍后再试", 503, retry_after=1
                )
            waiter = _Waiter(loop)
            room.waiters.add(waiter)
            self._waiters.add(waiter)
            room.last_active = now
            return waiter

    def _remove_waiter(self, room_key: str, waiter: _Waiter) -> None:
        with self._lock:
            self._waiters.discard(waiter)
            room = self._rooms.get(room_key)
            if room is None:
                return
            room.waiters.discard(waiter)
            room.last_active = self._now()
