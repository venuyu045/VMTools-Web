"""core/maintenance_state.py::_default_login_probe 探活 Bot 自动下线单测。

需求：调度中心「服务器状态」的「探测 Bot」在探活登录验证后要自动下线。
覆盖：
  - start_instance 返回 {"status": "started"}：成功 / 超时 / 异常都要 stop_instance；
  - start_instance 返回 running 或其它值：不是本次启动的，不能 stop；
  - client 一开始就 online（早退路径）：不能 start，也不能 stop；
  - stop_instance 抛异常：只 log warning，不影响探活返回值。
"""
from __future__ import annotations

import logging
import sys
import types
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.core import maintenance_state as ms
from vmtools_next.core.maintenance_state import MaintenanceStateMachine
from vmtools_next.data.db import Base
from vmtools_next.data import models  # noqa: F401
from vmtools_next.data.models.mcc_remote import MccInstanceModel

PROBE_BOT = "probe-bot"
INSTANCE_ID = "inst-probe"


class FakeClient:
    def __init__(self, connected=False):
        self.is_connected = connected


class FakePool:
    def __init__(self, client):
        self.client = client

    def get_client(self, bot_id):
        return self.client


class FakePM:
    """假 mineflayer 进程管理器：记录 start/stop 调用。"""

    def __init__(self, start_result=None, start_exc=None, stop_exc=None):
        self.start_result = start_result
        self.start_exc = start_exc
        self.stop_exc = stop_exc
        self.start_calls = []
        self.stop_calls = []

    async def start_instance(self, instance_id, extra_env=None):
        self.start_calls.append(instance_id)
        if self.start_exc is not None:
            raise self.start_exc
        return self.start_result

    async def stop_instance(self, instance_id, preserve_desired_state=False, **kwargs):
        self.stop_calls.append((instance_id, preserve_desired_state))
        if self.stop_exc is not None:
            raise self.stop_exc
        return {"status": "stopped"}


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def make_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    db.add(MccInstanceModel(
        instance_id=INSTANCE_ID,
        slug="probe-slug",
        bot_id=PROBE_BOT,
        instance_dir="/tmp/probe-instance",
        mcp_port=34567,
    ))
    db.commit()
    return db


def install_fake_main(monkeypatch, pool, pm):
    fake_main = types.ModuleType("vmtools_next.main")
    fake_main.get_pool_for_engine = lambda engine: pool if engine == "mineflayer" else None
    fake_main.get_mineflayer_process_manager = lambda: pm
    monkeypatch.setitem(sys.modules, "vmtools_next.main", fake_main)


def patch_config(monkeypatch, wait_s=20.0, auto_spawn=True):
    import vmtools_next.config as config_mod

    cfg = SimpleNamespace(mineflayer=SimpleNamespace(
        dispatch_probe_auto_spawn=auto_spawn,
        dispatch_probe_login_wait_s=wait_s,
    ))
    monkeypatch.setattr(config_mod, "get_config", lambda: cfg)


def patch_clock(monkeypatch, clock, sleep_fn):
    """替换 maintenance_state 里的 time.monotonic 与 asyncio.sleep（避免真实等待）。"""
    monkeypatch.setattr(ms, "time", SimpleNamespace(monotonic=clock.monotonic))
    monkeypatch.setattr(ms, "asyncio", SimpleNamespace(sleep=sleep_fn))


@pytest.mark.asyncio
async def test_started_probe_stops_after_login_success(monkeypatch):
    """本次探活 start_instance 返回 started，等待期间登录成功 → 要 stop。"""
    db = make_session()
    try:
        client = FakeClient(connected=False)
        pm = FakePM(start_result={"status": "started", "pid": 1234})
        install_fake_main(monkeypatch, FakePool(client), pm)
        patch_config(monkeypatch, wait_s=20.0)
        clock = FakeClock()

        async def fake_sleep(_seconds):
            clock.advance(1.0)
            client.is_connected = True  # 等待期间登录成功

        patch_clock(monkeypatch, clock, fake_sleep)

        ok, detail = await MaintenanceStateMachine()._default_login_probe(db, PROBE_BOT)

        assert (ok, detail) == (True, "备用bot登录成功")
        assert pm.start_calls == [INSTANCE_ID]
        assert pm.stop_calls == [(INSTANCE_ID, False)]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_started_probe_stops_after_timeout(monkeypatch):
    """started 但等待超时（返回 False）→ 也要 stop。"""
    db = make_session()
    try:
        client = FakeClient(connected=False)
        pm = FakePM(start_result={"status": "started"})
        install_fake_main(monkeypatch, FakePool(client), pm)
        patch_config(monkeypatch, wait_s=20.0)
        clock = FakeClock()

        async def fast_forward(_seconds):
            clock.advance(60.0)

        patch_clock(monkeypatch, clock, fast_forward)

        ok, detail = await MaintenanceStateMachine()._default_login_probe(db, PROBE_BOT)

        assert ok is False
        assert detail == "备用bot登录失败（20s 内未连接）"
        assert pm.stop_calls == [(INSTANCE_ID, False)]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_started_probe_stops_when_wait_raises(monkeypatch):
    """started 且等待抛异常（外层兜底返回 True）→ 也要 stop。"""
    db = make_session()
    try:
        client = FakeClient(connected=False)
        pm = FakePM(start_result={"status": "started"})
        install_fake_main(monkeypatch, FakePool(client), pm)
        patch_config(monkeypatch, wait_s=20.0)
        clock = FakeClock()

        async def boom_sleep(_seconds):
            raise RuntimeError("模拟等待异常")

        patch_clock(monkeypatch, clock, boom_sleep)

        ok, detail = await MaintenanceStateMachine()._default_login_probe(db, PROBE_BOT)

        assert ok is True
        assert detail == "备用探测异常（按端口可达判定）：模拟等待异常"
        assert pm.stop_calls == [(INSTANCE_ID, False)]
    finally:
        db.close()


@pytest.mark.parametrize("start_result", [
    {"status": "running", "pid": 1, "message": "already running"},
    {"status": "other"},
    None,
])
@pytest.mark.asyncio
async def test_non_started_result_is_not_stopped(monkeypatch, start_result):
    """start_instance 返回 running / 其它值：不是本次启动的，不能 stop。"""
    db = make_session()
    try:
        client = FakeClient(connected=False)
        pm = FakePM(start_result=start_result)
        install_fake_main(monkeypatch, FakePool(client), pm)
        patch_config(monkeypatch, wait_s=20.0)
        clock = FakeClock()

        async def fake_sleep(_seconds):
            clock.advance(1.0)
            client.is_connected = True

        patch_clock(monkeypatch, clock, fake_sleep)

        ok, detail = await MaintenanceStateMachine()._default_login_probe(db, PROBE_BOT)

        assert (ok, detail) == (True, "备用bot登录成功")
        assert pm.start_calls == [INSTANCE_ID]
        assert pm.stop_calls == []
    finally:
        db.close()


@pytest.mark.asyncio
async def test_client_already_online_no_start_no_stop(monkeypatch):
    """client 一开始就 connected（早退路径）→ 不 start 也不 stop。"""
    db = make_session()
    try:
        client = FakeClient(connected=True)
        pm = FakePM(start_result={"status": "started"})
        install_fake_main(monkeypatch, FakePool(client), pm)

        ok, detail = await MaintenanceStateMachine()._default_login_probe(db, PROBE_BOT)

        assert (ok, detail) == (True, "备用bot在线，登录验证通过")
        assert pm.start_calls == []
        assert pm.stop_calls == []
    finally:
        db.close()


@pytest.mark.asyncio
async def test_start_exception_is_not_stopped(monkeypatch):
    """start_instance 抛异常 → 没启动成功，不 stop；等待逻辑照旧。"""
    db = make_session()
    try:
        client = FakeClient(connected=False)
        pm = FakePM(start_exc=RuntimeError("start failed"))
        install_fake_main(monkeypatch, FakePool(client), pm)
        patch_config(monkeypatch, wait_s=20.0)
        clock = FakeClock()

        async def fake_sleep(_seconds):
            clock.advance(1.0)
            client.is_connected = True

        patch_clock(monkeypatch, clock, fake_sleep)

        ok, detail = await MaintenanceStateMachine()._default_login_probe(db, PROBE_BOT)

        assert (ok, detail) == (True, "备用bot登录成功")
        assert pm.start_calls == [INSTANCE_ID]
        assert pm.stop_calls == []
    finally:
        db.close()


@pytest.mark.asyncio
async def test_stop_failure_logs_warning_and_keeps_result(monkeypatch, caplog):
    """stop_instance 抛异常 → 只 log warning，不影响返回值。"""
    db = make_session()
    try:
        client = FakeClient(connected=False)
        pm = FakePM(start_result={"status": "started"}, stop_exc=RuntimeError("stop boom"))
        install_fake_main(monkeypatch, FakePool(client), pm)
        patch_config(monkeypatch, wait_s=20.0)
        clock = FakeClock()

        async def fake_sleep(_seconds):
            clock.advance(1.0)
            client.is_connected = True

        patch_clock(monkeypatch, clock, fake_sleep)

        with caplog.at_level(logging.WARNING, logger="vmtools.dispatch.maintenance"):
            ok, detail = await MaintenanceStateMachine()._default_login_probe(db, PROBE_BOT)

        assert (ok, detail) == (True, "备用bot登录成功")
        assert pm.stop_calls == [(INSTANCE_ID, False)]
        assert any("probe bot stop failed" in r.getMessage() for r in caplog.records)
    finally:
        db.close()
