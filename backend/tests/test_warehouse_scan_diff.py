"""仓库扫描「与上一次扫描对比」测试。

覆盖：
  - 首次完整成功扫描：has_previous=false 且 snapshot 写入；
  - 第二次完整成功扫描：added / removed / increased / decreased / delta 正确；
  - failed_containers>0（以及 cancelled）的扫描不更新基线（不污染 snapshot/comparison）。
"""
from __future__ import annotations

import json

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from vmtools_next.data.db import Base
from vmtools_next.data import models  # noqa: F401
from vmtools_next.data.models.warehouse import (
    WarehouseModel,
    WarehouseScanComparisonModel,
    WarehouseScanSnapshotModel,
)
from vmtools_next.core.dataclasses import ContainerSnapshot, MaterialStack
from vmtools_next.core.warehouse_scan_service import persist_scan_results
from vmtools_next.api.routers import warehouse as warehouse_router


def _make_db():
    """建一个只存在于内存的 SQLite 会话，并建好所有表。"""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def _seed_warehouse(db, warehouse_id: str = "wh-test") -> WarehouseModel:
    wh = WarehouseModel(warehouse_id=warehouse_id, name="测试仓库")
    db.add(wh)
    db.commit()
    return wh


def _results(counts: dict[str, int]) -> dict[str, ContainerSnapshot]:
    """把 {item_id: count} 组装成一个 ContainerSnapshot 的 results 字典。"""
    items = [
        MaterialStack(item_id=item_id, display_name=item_id.split(":")[-1], count=count)
        for item_id, count in counts.items()
    ]
    snap = ContainerSnapshot(
        x=1, y=64, z=1, container_type="chest",
        items=items, total_items=sum(counts.values()),
    )
    return {"1,64,1": snap}


def _scan(db, counts: dict[str, int], *, failed_containers: int = 0,
          status: str = "finished") -> None:
    persist_scan_results(
        db, "wh-test", _results(counts),
        total_containers=1, scanned_containers=1,
        failed_containers=failed_containers, status=status,
    )


def _snapshot_counts(db) -> dict[str, int]:
    rows = db.query(WarehouseScanSnapshotModel).filter(
        WarehouseScanSnapshotModel.warehouse_fk == "wh-test").all()
    return {r.item_id: r.count for r in rows}


def _comparison(db) -> WarehouseScanComparisonModel | None:
    return db.query(WarehouseScanComparisonModel).filter(
        WarehouseScanComparisonModel.warehouse_fk == "wh-test").first()


def test_first_scan_has_previous_false_and_snapshot_written():
    """首次完整成功扫描：has_previous=false，snapshot 写入，对比 items 为空。"""
    db = _make_db()
    _seed_warehouse(db)

    # 还没有任何扫描记录：不 404，返回 has_previous=false、items=[]
    empty = warehouse_router.get_scan_diff("wh-test", db=db, user=None)
    assert empty.has_previous is False
    assert empty.items == []
    assert empty.cur_scan_time is None

    _scan(db, {"minecraft:diamond": 10, "minecraft:iron_ingot": 5})

    # snapshot 写入本次 agg
    assert _snapshot_counts(db) == {"minecraft:diamond": 10, "minecraft:iron_ingot": 5}
    rows = db.query(WarehouseScanSnapshotModel).all()
    assert all(r.scanned_at is not None for r in rows)

    rec = _comparison(db)
    assert rec is not None
    assert rec.has_previous is False
    assert rec.prev_scan_at is None
    assert rec.cur_scan_at is not None
    payload = json.loads(rec.payload)
    assert payload["items"] == []
    assert payload["summary"] == {
        "added": 0, "removed": 0, "increased": 0, "decreased": 0, "unchanged": 0,
    }

    # API：无历史时 has_previous=false、items=[]
    out = warehouse_router.get_scan_diff("wh-test", db=db, user=None)
    assert out.has_previous is False
    assert out.items == []
    assert out.prev_scan_time is None
    assert out.cur_scan_time is not None


def test_second_scan_diff_added_removed_increased_decreased():
    """第二次完整成功扫描：四类变化与 delta 正确，按 |delta| 降序，只列有变化的。"""
    db = _make_db()
    _seed_warehouse(db)
    _scan(db, {
        "minecraft:diamond": 10,
        "minecraft:iron_ingot": 5,
        "minecraft:coal": 4,
        "minecraft:stone": 8,
    })
    first_cur = _comparison(db).cur_scan_at

    _scan(db, {
        "minecraft:diamond": 15,   # increased +5
        "minecraft:iron_ingot": 2,  # decreased -3
        "minecraft:gold_ingot": 7,  # added +7
        "minecraft:stone": 8,       # unchanged（不出现）
        # minecraft:coal 消失 → removed -4
    })

    rec = _comparison(db)
    assert rec.has_previous is True
    assert rec.prev_scan_at == first_cur
    assert rec.cur_scan_at is not None and rec.cur_scan_at != first_cur

    payload = json.loads(rec.payload)
    assert payload["summary"] == {
        "added": 1, "removed": 1, "increased": 1, "decreased": 1, "unchanged": 1,
    }
    items = payload["items"]
    # 按 |delta| 降序：gold 7 → diamond 5 → coal 4 → iron 3；stone 无变化不列
    assert [i["item_id"] for i in items] == [
        "minecraft:gold_ingot", "minecraft:diamond",
        "minecraft:coal", "minecraft:iron_ingot",
    ]
    by_id = {i["item_id"]: i for i in items}
    assert by_id["minecraft:gold_ingot"]["change"] == "added"
    assert by_id["minecraft:gold_ingot"]["before"] == 0
    assert by_id["minecraft:gold_ingot"]["after"] == 7
    assert by_id["minecraft:gold_ingot"]["delta"] == 7
    assert by_id["minecraft:diamond"]["change"] == "increased"
    assert by_id["minecraft:diamond"]["delta"] == 5
    assert by_id["minecraft:coal"]["change"] == "removed"
    assert by_id["minecraft:coal"]["before"] == 4
    assert by_id["minecraft:coal"]["after"] == 0
    assert by_id["minecraft:coal"]["delta"] == -4
    assert by_id["minecraft:iron_ingot"]["change"] == "decreased"
    assert by_id["minecraft:iron_ingot"]["delta"] == -3
    assert all(i["item_name_zh"] for i in items)

    # 快照已覆盖为本次 agg
    assert _snapshot_counts(db) == {
        "minecraft:diamond": 15, "minecraft:iron_ingot": 2,
        "minecraft:gold_ingot": 7, "minecraft:stone": 8,
    }

    out = warehouse_router.get_scan_diff("wh-test", db=db, user=None)
    assert out.has_previous is True
    assert out.summary.added == 1 and out.summary.removed == 1
    assert out.summary.increased == 1 and out.summary.decreased == 1
    assert [i.item_id for i in out.items] == [i["item_id"] for i in items]


def test_failed_scan_does_not_update_baseline():
    """failed_containers>0 的扫描不更新基线（snapshot / comparison 均保持）。"""
    db = _make_db()
    _seed_warehouse(db)
    _scan(db, {"minecraft:diamond": 10, "minecraft:iron_ingot": 5})
    before_payload = _comparison(db).payload

    # 不完整扫描：结果不同但不能当基线
    _scan(db, {"minecraft:diamond": 99, "minecraft:iron_ingot": 1},
          failed_containers=1, status="finished")

    assert _snapshot_counts(db) == {"minecraft:diamond": 10, "minecraft:iron_ingot": 5}
    assert _comparison(db).payload == before_payload
    assert _comparison(db).has_previous is False

    # 取消的扫描同样不得动基线
    _scan(db, {"minecraft:diamond": 77}, failed_containers=0, status="cancelled")
    assert _snapshot_counts(db) == {"minecraft:diamond": 10, "minecraft:iron_ingot": 5}

    # 下一次完整成功扫描仍与「上一次完整成功扫描」比（不是与失败结果比）
    _scan(db, {"minecraft:diamond": 12, "minecraft:iron_ingot": 5})
    payload = json.loads(_comparison(db).payload)
    assert _comparison(db).has_previous is True
    assert payload["summary"]["increased"] == 1
    assert payload["summary"]["added"] == 0
    assert payload["summary"]["removed"] == 0
    assert [i["item_id"] for i in payload["items"]] == ["minecraft:diamond"]
    assert payload["items"][0]["delta"] == 2
