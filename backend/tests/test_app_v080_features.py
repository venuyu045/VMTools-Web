"""v0.8.0 新能力测试：头像 ETag/304、扫描实时内存速度与扣除暂停、定时任务完整编辑、调度队列原子重排。"""
from __future__ import annotations

import json
import time
from collections import deque
from datetime import datetime, timezone

from fastapi import Response
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.api.routers.app import _etag_matches
from vmtools_next.api.routers.dispatch import _resolve_queue_names_map
from vmtools_next.api.routers.tasks import ScheduledTaskUpdate, _validate_schedule_params
from vmtools_next.core.scan_queue_manager import ScanQueueManager
from vmtools_next.core.scheduled_task_scheduler import ScheduledTaskScheduler
from vmtools_next.data.db import Base
from vmtools_next.data.models.build_map_art import MapArtTask
from vmtools_next.data.models.dispatch import DispatchTaskQueue
from vmtools_next.data.models.logistics import LogisticsTaskTemplateModel
from vmtools_next.data.models.scheduled_task import ScheduledTaskModel
from vmtools_next.data.models.warehouse import WarehouseModel


def test_etag_matches_variants():
    assert _etag_matches('"abc123"', "abc123") is True
    assert _etag_matches('W/"abc123"', "abc123") is True
    assert _etag_matches('"other", "abc123"', "abc123") is True
    assert _etag_matches("*", "abc123") is True
    assert _etag_matches('"other"', "abc123") is False
    assert _etag_matches(None, "abc123") is False


def test_scan_queue_live_speed_and_pause_deduction():
    qm = ScanQueueManager()
    qid = "q-test-1"
    t0 = 1000.0
    qm._started_at[qid] = t0
    qm._paused_total[qid] = 0.0
    qm._speed_samples[qid] = deque([(t0, 0), (t0 + 2.0, 40)], maxlen=64)

    speed, eta, elapsed = qm._compute_speed_and_eta(qid, scanned=80, total=200, now=t0 + 4.0)
    assert abs(speed - 20.0) < 0.01
    assert abs(eta - 6.0) < 0.1
    assert abs(elapsed - 4.0) < 0.01

    # 暂停 100 秒后再计算，有效耗时必须扣除暂停时长
    qm._paused_since[qid] = t0 + 4.0
    speed2, _eta2, elapsed2 = qm._compute_speed_and_eta(qid, scanned=80, total=200, now=t0 + 104.0)
    assert abs(elapsed2 - 4.0) < 0.01
    assert speed2 > 0


def test_scan_queue_live_progress_snapshot_isolation():
    qm = ScanQueueManager()
    qm._live_progress["wh-1"] = {
        "warehouse_id": "wh-1",
        "status": "scanning",
        "scanned": 120,
        "total": 240,
        "speed": 30.5,
    }
    snap = qm.get_live_progress("wh-1")
    assert snap is not None and snap["speed"] == 30.5
    snap["speed"] = 0.0
    assert qm.get_live_progress("wh-1")["speed"] == 30.5


def test_validate_schedule_params_daily_and_once():
    n, tid, bots, run_at, stime, wd = _validate_schedule_params(
        "  每日扫描 ", "scan", " wh-1 ", ["mf-001", " "], "daily", None, "08:30", 0
    )
    assert n == "每日扫描"
    assert tid == "wh-1"
    assert bots == ["mf-001"]
    assert run_at is None
    assert stime == "08:30"
    assert wd == 0

    n2, _tid2, _bots2, run_at2, stime2, _wd2 = _validate_schedule_params(
        "单次任务", "map_art", "t-1", ["mf-001"], "once", "2026-12-27T14:30:00", "08:30", 2
    )
    assert n2 == "单次任务"
    assert run_at2 is not None and run_at2.hour == 14 and run_at2.minute == 30
    assert stime2 == ""


def test_scheduled_task_update_schema_supports_full_edit():
    upd = ScheduledTaskUpdate(
        name="新名称",
        task_type="logistics",
        target_id="tpl-1",
        bot_ids=["mf-002"],
        schedule_kind="weekly",
        schedule_time="09:15",
        schedule_weekday=3,
        auto_manage=False,
        enabled=True,
    )
    assert upd.task_type == "logistics"
    assert upd.bot_ids == ["mf-002"]
    assert upd.schedule_weekday == 3


def test_scheduled_is_due_uses_configured_timezone():
    now_utc = datetime(2026, 12, 26, 6, 30, 0, tzinfo=timezone.utc)  # 北京时间 14:30
    now_local = ScheduledTaskScheduler._to_local_naive(now_utc)
    task = ScheduledTaskModel(
        id="st1",
        name="测试",
        task_type="scan",
        target_id="w1",
        bot_ids=json.dumps(["mf-001"]),
        schedule_kind="daily",
        schedule_time=now_local.strftime("%H:%M"),
        schedule_weekday=0,
        enabled=True,
        auto_manage=True,
    )
    assert ScheduledTaskScheduler._is_due(task, now_utc) is True


def test_resolve_queue_names_map_all_types():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    try:
        db.add(WarehouseModel(warehouse_id="wh-a", name="主仓库"))
        db.add(LogisticsTaskTemplateModel(
            template_id="tpl-a",
            name="自动补石",
            source_waypoint_id="wp-1",
            drop_point_id="dp-1",
        ))
        db.add(MapArtTask(task_id="ma-a", name="星空地图画", projection_file_path="/tmp/test.litematic"))
        db.commit()

        rows = [
            DispatchTaskQueue(bot_id="mf-001", task_type="scan", task_id="wh-a", seq=0, priority=1),
            DispatchTaskQueue(bot_id="mf-001", task_type="logistics", task_id="tpl-a", seq=1, priority=0),
            DispatchTaskQueue(bot_id="mf-001", task_type="map_art", task_id="ma-a", seq=2, priority=5),
        ]
        names = _resolve_queue_names_map(db, rows)
        assert names[("scan", "wh-a")] == "主仓库"
        assert names[("logistics", "tpl-a")] == "自动补石"
        assert names[("map_art", "ma-a")] == "星空地图画"
    finally:
        db.close()
