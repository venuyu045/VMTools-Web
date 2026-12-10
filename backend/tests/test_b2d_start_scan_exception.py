"""T9-R2 单测：`_start_scan` 发现阶段抛未预期异常时，队列项应置 failed 收尾（不留 running 残留）。

用假 Session/Pool/引擎 + monkeypatch 依赖，令 `_discover_containers` 抛异常，验证：
  - 队列项 status == 'failed'，error 含「扫描启动异常」；
  - 未被当成成功（没有 scanner 残留）。
"""
from __future__ import annotations

import asyncio
import sys
import types
from types import SimpleNamespace

import vmtools_next.core.scan_queue_manager as sqm
from vmtools_next.core.scan_queue_manager import ScanQueueManager
from vmtools_next.data.models.warehouse import ScanQueueModel


class _FakeQuery:
    def __init__(self, model, q):
        self._model = model
        self._q = q

    def filter(self, *a, **k):
        return self

    def first(self):
        return self._q if self._model is ScanQueueModel else None

    def all(self):
        return [self._q] if self._model is ScanQueueModel else []

    def order_by(self, *a, **k):
        return self

    def limit(self, *a, **k):
        return self


class _FakeSession:
    def __init__(self, q):
        self._q = q

    def query(self, model):
        return _FakeQuery(model, self._q)

    def commit(self):
        pass

    def close(self):
        pass

    def add(self, obj):
        pass

    def refresh(self, obj):
        pass


class _FakePool:
    def get_client(self, bot_id):
        return object()


def test_start_scan_unexpected_exception_marks_failed(monkeypatch):
    q = SimpleNamespace(
        queue_id="qid-1", bot_id="b1", warehouse_id="wh1", status="running",
        error=None, finished_at=None, started_at=None,
        total_containers=0, scanned_containers=0, items_scanned=0, progress=0.0,
    )
    fake_session = _FakeSession(q)

    monkeypatch.setattr(sqm, "get_session_factory", lambda: (lambda: fake_session))
    # 用假 main 模块，避免真实 import vmtools_next.main 触发 SECRET_KEY 启动校验
    fake_main = types.ModuleType("vmtools_next.main")
    fake_main.get_pool_for_engine = lambda engine: _FakePool()
    monkeypatch.setitem(sys.modules, "vmtools_next.main", fake_main)
    monkeypatch.setattr("vmtools_next.core.bot_engine.resolve_bot_engine",
                        lambda bot_id, db: "mcc")

    mgr = ScanQueueManager()

    async def _boom(*a, **k):
        raise RuntimeError("simulated discovery crash")

    mgr._discover_containers = _boom  # 实例级覆盖，令发现阶段抛异常

    # _broadcast_queue 会走真实 sio/DB；用 no-op 覆盖避免副作用
    async def _noop_broadcast():
        return None
    mgr._broadcast_queue = _noop_broadcast

    asyncio.new_event_loop().run_until_complete(mgr._start_scan("qid-1"))

    assert q.status == "failed", f"应为 failed，实际 {q.status}"
    assert q.error and "扫描启动异常" in q.error
    # 未创建 scanner（无残留 running）
    assert "qid-1" not in mgr._scanners
