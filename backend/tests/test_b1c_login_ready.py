"""T9-M2 单测：扫描降级前的「bot 登录就绪门控」`_wait_ready`。

- probe 失败若干次后成功 → 就绪 True；
- 一直失败 → 超时 False；
- probe 抛异常视为未就绪，不中断。
"""
from __future__ import annotations

import asyncio

from vmtools_next.core.scan_queue_manager import _wait_ready


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_ready_after_retries():
    state = {"n": 0}

    async def probe():
        state["n"] += 1
        return state["n"] >= 3

    ok = _run(_wait_ready(probe, timeout_s=5.0, interval_s=0.01))
    assert ok is True
    assert state["n"] >= 3


def test_ready_timeout():
    async def probe():
        return False

    ok = _run(_wait_ready(probe, timeout_s=0.2, interval_s=0.05))
    assert ok is False


def test_exception_counts_as_not_ready_then_ok():
    state = {"n": 0}

    async def probe():
        state["n"] += 1
        if state["n"] < 2:
            raise RuntimeError("not logged in")
        return True

    ok = _run(_wait_ready(probe, timeout_s=2.0, interval_s=0.01))
    assert ok is True


def test_probe_always_raises_returns_false():
    async def probe():
        raise RuntimeError("bridge dead")

    ok = _run(_wait_ready(probe, timeout_s=0.2, interval_s=0.05))
    assert ok is False
