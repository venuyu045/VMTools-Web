"""core/bot_status_store.py 单测（契约二.5 / 四.1）。

用内存 SQLite + 直接传 db 覆盖：快照 upsert / inventory 归一化 / AFK 读写 /
离线态 / list_snapshots。
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.data.db import Base
from vmtools_next.data import models  # noqa: F401  —— 注册全部表
from vmtools_next.core import bot_status_store


def make_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def test_record_and_get_snapshot():
    db = make_session()
    try:
        status = {
            "connected": True, "health": 18.5, "food": 12,
            "position": {"x": 10.2, "y": 64.0, "z": -3.7},
            "dimension": "world_the_end", "region_label": "build",
            "action": "building",
            "inventory": [{"item": "minecraft:white_wool", "count": 64},
                          {"name": "minecraft:stone", "count": 3}],
        }
        payload = bot_status_store.record_status("bot-1", status, db=db)
        assert payload["bot_id"] == "bot-1"
        assert payload["online"] is True
        assert payload["health"] == 18 and payload["food"] == 12
        assert payload["position"]["x"] == 10.2
        assert payload["region_label"] == "build"
        assert payload["action"] == "building"
        assert {"item": "minecraft:white_wool", "count": 64} in payload["inventory"]
        assert {"item": "minecraft:stone", "count": 3} in payload["inventory"]

        snap = bot_status_store.get_snapshot("bot-1", db=db)
        assert snap is not None
        assert snap["dimension"] == "world_the_end"
        assert snap["updated_at"] is not None
    finally:
        db.close()


def test_record_offline_and_upsert():
    db = make_session()
    try:
        bot_status_store.record_status("bot-x", {"connected": True, "health": 20, "food": 20,
                                                 "position": {"x": 1, "y": 2, "z": 3}}, db=db)
        bot_status_store.record_status("bot-x", {"connected": False}, db=db)
        snap = bot_status_store.get_snapshot("bot-x", db=db)
        assert snap["online"] is False
        assert snap["action"] == "offline"
    finally:
        db.close()


def test_afk_get_set():
    db = make_session()
    try:
        default = bot_status_store.get_afk(db, "bot-afk")
        assert default["enabled"] is False and default["strategy"] == "idle"

        afk = bot_status_store.set_afk(db, "bot-afk", enabled=True,
                                       strategy="wander", interval_s=30)
        assert afk["enabled"] is True and afk["strategy"] == "wander"
        assert afk["interval_s"] == 30

        # 再次读取一致
        assert bot_status_store.get_afk(db, "bot-afk")["strategy"] == "wander"
    finally:
        db.close()


def test_list_snapshots():
    db = make_session()
    try:
        bot_status_store.record_status("b1", {"connected": True, "health": 10}, db=db)
        bot_status_store.record_status("b2", {"connected": True, "health": 20}, db=db)
        snaps = bot_status_store.list_snapshots(db=db)
        ids = {s["bot_id"] for s in snaps}
        assert {"b1", "b2"} <= ids
        # 每条都带 afk
        for s in snaps:
            assert "afk" in s and "inventory" in s
    finally:
        db.close()


def test_missing_snapshot_returns_none():
    db = make_session()
    try:
        assert bot_status_store.get_snapshot("nope", db=db) is None
    finally:
        db.close()
