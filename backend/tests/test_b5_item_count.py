"""B5 回归单测：物流取货量不再硬编码 64，按模板/参数解析。

对应 2026-12-10 任务9 B5（原缺陷：task_scheduler item_count=64 硬编码）。
"""
from __future__ import annotations

from types import SimpleNamespace

from vmtools_next.core.task_scheduler import (
    _resolve_logistics_item_count,
    DEFAULT_LOGISTICS_ITEM_COUNT,
)


def test_default_is_64():
    assert DEFAULT_LOGISTICS_ITEM_COUNT == 64
    assert _resolve_logistics_item_count(SimpleNamespace(), SimpleNamespace()) == 64


def test_template_item_count_priority():
    tpl = SimpleNamespace(item_count=32)
    wp = SimpleNamespace(item_count=10)
    assert _resolve_logistics_item_count(tpl, wp) == 32


def test_waypoint_item_count():
    wp = SimpleNamespace(item_count=10)
    assert _resolve_logistics_item_count(SimpleNamespace(), wp) == 10


def test_transfer_slots_dict_count():
    wp = SimpleNamespace(transfer_slots='{"count": 5}')
    assert _resolve_logistics_item_count(None, wp) == 5


def test_transfer_slots_list_ignored_default():
    wp = SimpleNamespace(transfer_slots='[[0,54],[1,55]]')
    assert _resolve_logistics_item_count(None, wp) == 64


def test_invalid_values_default():
    wp = SimpleNamespace(item_count=0, transfer_slots="not-json")
    assert _resolve_logistics_item_count(None, wp) == 64
