"""综合物资中心（ACE-C）后端全套测试。

覆盖：
- 库存台账：基准/预留/在途/已完成的可用量公式、失败退账/补偿（returned）、扫描快照对账差异；
- 仓库同步：从现有 warehouses/storage_zones 同步物流点（复用仓储数据，不双存）；
- 机器：红石灯亮灭（running/off）、拉杆开关（dry_run / gateway）、输入输出箱缺料/堵料、
  空闲 Bot TPA 挂假人（keep_loaded + bot_states）；
- 低库存规则：严格「< threshold」触发、迟滞 hysteresis、冷却 cooldown_s、在途去重、每小时限额；
- 运输任务状态机与急停；
- /api/material-center 全套 API 路由（含 require_admin）。

离线要求：需要 fastapi / sqlalchemy / pydantic（真依赖环境可跑）；也兼容 pytest。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
_BACKEND = os.path.dirname(_HERE)
_SRC = os.path.join(_BACKEND, "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from vmtools_next.api import deps  # noqa: E402
from vmtools_next.api.routers import material_center as mc_api  # noqa: E402
from vmtools_next.core.material_center import ledger, machine_monitor, transport_engine  # noqa: E402
from vmtools_next.data.db import Base  # noqa: E402
from vmtools_next.data.models.material_center import (  # noqa: E402
    MaterialPointContainerModel,
    MaterialPointModel,
    MaterialTransportJobModel,
    MaterialTransportRuleModel,
)
from vmtools_next.data.models.warehouse import (  # noqa: E402
    MaterialItemModel,
    StorageZoneModel,
    WarehouseModel,
)

PATH = "/api/material-center"


class _Env(unittest.TestCase):
    """独立 sqlite + FastAPI TestClient 测试栈（admin 用依赖覆盖，不走 JWT）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.engine = create_engine(
            f"sqlite:///{os.path.join(self._tmp.name, 'mc_test.db')}",
            connect_args={"check_same_thread": False},
            future=True,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)

        self.app = FastAPI()
        self.app.include_router(mc_api.router)

        def _get_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        self.app.dependency_overrides[deps.get_db] = _get_db
        self.app.dependency_overrides[deps.require_admin] = lambda: SimpleNamespace(role="admin")
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self.engine.dispose()
        self._tmp.cleanup()
        machine_monitor.set_block_reader(None)

    # ── 夹具小工具 ────────────────────────────────────────────────────
    def _seed_warehouse(self, wid: str, name: str = "", items=None, zone=None,
                        last_scan_time=None):
        db = self.Session()
        try:
            db.add(WarehouseModel(warehouse_id=wid, name=name or wid,
                                  last_scan_time=last_scan_time))
            for item_id, count in (items or {}).items():
                db.add(MaterialItemModel(
                    warehouse_fk=wid, item_id=item_id, display_name=item_id, count=count
                ))
            if zone is not None:
                db.add(StorageZoneModel(
                    zone_id=f"z-{wid}-{uuid.uuid4().hex[:6]}", warehouse_fk=wid, name="主区",
                    range_min_x=zone[0], range_min_y=zone[1], range_min_z=zone[2],
                    range_max_x=zone[3], range_max_y=zone[4], range_max_z=zone[5],
                ))
            db.commit()
        finally:
            db.close()

    def _create_point(self, name: str, point_type: str = "warehouse",
                      warehouse_id=None, **kw):
        payload = {"name": name, "point_type": point_type, "warehouse_id": warehouse_id}
        payload.update(kw)
        r = self.client.post(PATH + "/points", json=payload)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _set_item_count(self, wid: str, item_id: str, count: int):
        db = self.Session()
        try:
            row = (db.query(MaterialItemModel)
                   .filter(MaterialItemModel.warehouse_fk == wid,
                           MaterialItemModel.item_id == item_id).first())
            if row is None:
                db.add(MaterialItemModel(warehouse_fk=wid, item_id=item_id,
                                         display_name=item_id, count=count))
            else:
                row.count = count
            db.commit()
        finally:
            db.close()

    def _drive(self, job_id: str, statuses: list[str]):
        db = self.Session()
        try:
            job = db.query(MaterialTransportJobModel).filter_by(id=job_id).first()
            for st in statuses:
                transport_engine.transition_job(db, job, st)
            db.commit()
        finally:
            db.close()

    @staticmethod
    def _row(summary: list[dict], point_id: str, item_id: str):
        for r in summary:
            if r["point_id"] == point_id and r["item_id"] == item_id:
                return r
        return None

    # ── 台账：预留 → 在途 → 完成 → 对账 ────────────────────────────────
    def test_ledger_reserved_in_transit_done_and_reconcile(self):
        self._seed_warehouse("wh1", "主仓库", {"minecraft:cobblestone": 100})
        src = self._create_point("主仓库", "warehouse", "wh1")
        dst = self._create_point("副仓库", "warehouse", None)

        r = self.client.post(PATH + "/jobs", json={
            "source_point_id": src["id"], "target_point_id": dst["id"],
            "item_id": "minecraft:cobblestone", "count": 30,
        })
        self.assertEqual(r.status_code, 200, r.text)
        job = r.json()
        self.assertEqual("queued", job["status"])
        self.assertEqual("排队中", job["status_text"])

        summary = self.client.get(PATH + "/ledger").json()["summary"]
        row = self._row(summary, src["id"], "minecraft:cobblestone")
        self.assertEqual(100, row["base_count"])
        self.assertEqual(30, row["reserved"])
        self.assertEqual(0, row["in_transit"])
        self.assertEqual(70, row["available"])

        self._drive(job["id"], ["moving_pickup", "picking_up", "moving_dropoff"])
        summary = self.client.get(PATH + "/ledger").json()["summary"]
        row = self._row(summary, src["id"], "minecraft:cobblestone")
        self.assertEqual(0, row["reserved"])
        self.assertEqual(30, row["in_transit"])
        self.assertEqual(70, row["available"])

        self._drive(job["id"], ["dropping_off", "done"])
        summary = self.client.get(PATH + "/ledger").json()["summary"]
        src_row = self._row(summary, src["id"], "minecraft:cobblestone")
        dst_row = self._row(summary, dst["id"], "minecraft:cobblestone")
        self.assertEqual(-30, src_row["delta_done"])
        self.assertEqual(70, src_row["available"])
        self.assertEqual(30, dst_row["delta_done"])
        self.assertEqual(30, dst_row["available"])

        # 对账：扫描快照还没反映此次搬运 → 存在差异
        rec = self.client.post(PATH + "/ledger/reconcile", json={}).json()
        diffs = rec["discrepancies"]
        self.assertTrue(any(d["point_id"] == src["id"] and d["expected"] == 70
                            and d["scanned"] == 100 and d["diff"] == -30 for d in diffs))
        self.assertTrue(any(d["point_id"] == dst["id"] and d["expected"] == 30
                            and d["scanned"] == 0 and d["diff"] == 30 for d in diffs))
        self.assertGreater(self.client.get(PATH + "/overview").json()["discrepancy_count"], 0)

    def test_reconcile_clears_after_rescan(self):
        self._seed_warehouse("wh1", "主仓库", {"minecraft:cobblestone": 100})
        self._seed_warehouse("wh2", "副仓库", {"minecraft:cobblestone": 0})
        src = self._create_point("主仓库", "warehouse", "wh1")
        dst = self._create_point("副仓库", "warehouse", "wh2")
        job = self.client.post(PATH + "/jobs", json={
            "source_point_id": src["id"], "target_point_id": dst["id"],
            "item_id": "minecraft:cobblestone", "count": 30,
        }).json()
        self._drive(job["id"], ["moving_pickup", "picking_up", "moving_dropoff",
                                 "dropping_off", "done"])
        self.assertTrue(self.client.post(PATH + "/ledger/reconcile", json={}).json()["discrepancies"])

        # 模拟重新扫描：新快照 + last_scan_time 更新 → done 流水已被快照吸收，差异清零
        now = datetime.now(timezone.utc)
        db = self.Session()
        try:
            db.query(WarehouseModel).filter_by(warehouse_id="wh1").update(
                {"last_scan_time": now})
            db.query(WarehouseModel).filter_by(warehouse_id="wh2").update(
                {"last_scan_time": now})
            db.commit()
        finally:
            db.close()
        self._set_item_count("wh1", "minecraft:cobblestone", 70)
        self._set_item_count("wh2", "minecraft:cobblestone", 30)
        self.assertEqual([], self.client.post(PATH + "/ledger/reconcile", json={}).json()["discrepancies"])

    def test_cancel_and_failure_return_reservation(self):
        self._seed_warehouse("wh1", "主仓库", {"minecraft:cobblestone": 100})
        src = self._create_point("主仓库", "warehouse", "wh1")
        dst = self._create_point("副仓库", "warehouse", None)
        job = self.client.post(PATH + "/jobs", json={
            "source_point_id": src["id"], "target_point_id": dst["id"],
            "item_id": "minecraft:cobblestone", "count": 30,
        }).json()
        # 取消 → cancelled + returned
        res = self.client.post(PATH + f"/jobs/{job['id']}/cancel")
        self.assertEqual(200, res.status_code)
        self.assertEqual("cancelled", res.json()["status"])
        summary = self.client.get(PATH + "/ledger").json()["summary"]
        row = self._row(summary, src["id"], "minecraft:cobblestone")
        self.assertEqual(0, row["reserved"])
        self.assertEqual(100, row["available"])
        mv = [m for m in self.client.get(PATH + "/ledger").json()["items"]
              if m["job_id"] == job["id"]][0]
        self.assertEqual("returned", mv["status"])

        # 失败（取货后在途 → failed）同样要退账
        job2 = self.client.post(PATH + "/jobs", json={
            "source_point_id": src["id"], "target_point_id": dst["id"],
            "item_id": "minecraft:cobblestone", "count": 30,
        }).json()
        self._drive(job2["id"], ["moving_pickup", "picking_up", "moving_dropoff"])
        db = self.Session()
        try:
            j = db.query(MaterialTransportJobModel).filter_by(id=job2["id"]).first()
            transport_engine.transition_job(db, j, "failed", error_message="测试失败")
            db.commit()
        finally:
            db.close()
        row = self._row(self.client.get(PATH + "/ledger").json()["summary"],
                        src["id"], "minecraft:cobblestone")
        self.assertEqual(100, row["available"])

    # ── 仓库同步 ─────────────────────────────────────────────────────
    def test_sync_warehouse_reuses_existing_warehouse_and_is_idempotent(self):
        self._seed_warehouse("wh-sync", "主仓库", {"minecraft:cobblestone": 5},
                             zone=(0, 60, 0, 10, 70, 10))
        r = self.client.post(PATH + "/points/sync-warehouse/wh-sync")
        self.assertEqual(200, r.status_code, r.text)
        p = r.json()
        self.assertEqual("warehouse", p["point_type"])
        self.assertEqual("wh-sync", p["warehouse_id"])
        self.assertEqual("主仓库", p["name"])
        self.assertEqual(5, p["x"])
        self.assertEqual(65, p["y"])
        self.assertIsInstance(p["storage_zones"], list)
        self.assertEqual(1, len(p["storage_zones"]))

        again = self.client.post(PATH + "/points/sync-warehouse/wh-sync").json()
        self.assertEqual(p["id"], again["id"])
        self.assertEqual(1, len(self.client.get(PATH + "/points").json()["items"]))
        # 没把仓库数据复制到别的表（仍是同一个仓库）
        db = self.Session()
        try:
            self.assertEqual(1, db.query(WarehouseModel).count())
        finally:
            db.close()

        self.assertEqual(404, self.client.post(PATH + "/points/sync-warehouse/nope").status_code)

    # ── 机器 / 红石灯 / 拉杆 / 挂假人 ────────────────────────────────
    def test_machine_lamp_toggle_afk(self):
        p = self._create_point("刷石机", "machine", None,
                               dimension="minecraft:overworld", x=1, y=2, z=3,
                               lamp_x=10, lamp_y=64, lamp_z=10,
                               switch_x=11, switch_y=64, switch_z=10)
        # 直接传 lit（也用于测试 API 形状）
        r = self.client.post(PATH + f"/machines/{p['id']}/check-lamp", json={"lit": True})
        self.assertEqual(200, r.status_code, r.text)
        self.assertEqual("running", r.json()["machine_status"])
        self.assertTrue(r.json()["lit"])
        r = self.client.post(PATH + f"/machines/{p['id']}/check-lamp", json={"lit": False})
        self.assertEqual("off", r.json()["machine_status"])

        # 注入 read_block 适配器：字符串方块状态 lit=true → running
        seen = {}
        def fake_reader(dimension, x, y, z):
            seen["args"] = (dimension, x, y, z)
            return "minecraft:redstone_lamp[lit=true]"
        machine_monitor.set_block_reader(fake_reader)
        r = self.client.post(PATH + f"/machines/{p['id']}/check-lamp")
        self.assertEqual("running", r.json()["machine_status"])
        self.assertEqual(("minecraft:overworld", 10, 64, 10), seen["args"])

        # 拉杆 toggle（当前 running → toggle 得 off）
        r = self.client.post(PATH + f"/machines/{p['id']}/toggle", json={"action": "toggle"})
        self.assertEqual(200, r.status_code)
        self.assertEqual("off", r.json()["action"])
        self.assertTrue(r.json()["ok"])
        # AFK 挂假人
        r = self.client.post(PATH + f"/machines/{p['id']}/afk",
                             json={"enable": True, "bot_id": "bot-afk-1"})
        self.assertEqual(200, r.status_code)
        # 未接入 Bot 网关时默认 dry_run=True：只返回计划，不能把假状态写入数据库
        self.assertTrue(r.json()["dry_run"])
        self.assertFalse(r.json()["called_gateway"])
        self.assertFalse(r.json()["keep_loaded"])
        pts = self.client.get(PATH + "/points").json()["items"]
        self.assertFalse(next(x for x in pts if x["id"] == p["id"])["keep_loaded"])
        ov = self.client.get(PATH + "/overview").json()
        self.assertFalse(any(b["bot_id"] == "bot-afk-1" and b["status_text"] == "挂机中"
                            for b in ov["bot_states"]))

    def test_machine_monitor_pure_helpers_and_gateway(self):
        # 红石灯解析
        self.assertTrue(machine_monitor.lamp_lit_from_block("minecraft:redstone_lamp[lit=true]"))
        self.assertFalse(machine_monitor.lamp_lit_from_block({"lit": False}))
        self.assertIsNone(machine_monitor.lamp_lit_from_block("minecraft:stone"))
        self.assertEqual("running", machine_monitor.classify_machine_status(True))
        self.assertEqual("off", machine_monitor.classify_machine_status(False))
        self.assertEqual("error", machine_monitor.classify_machine_status(None))
        # 输入缺料 / 输出堵料
        self.assertEqual("low_input", machine_monitor.diagnose_machine_status(
            lamp_lit=True, input_count=0, output_count=0))
        self.assertEqual("full_output", machine_monitor.diagnose_machine_status(
            lamp_lit=True, input_count=10, output_count=1728))
        self.assertEqual("running", machine_monitor.diagnose_machine_status(
            lamp_lit=True, input_count=10, output_count=10))

        p = MaterialPointModel(id="p-m", name="刷石机", point_type="machine",
                               switch_x=1, switch_y=2, switch_z=3,
                               lamp_x=4, lamp_y=5, lamp_z=6)
        calls = []
        class GW:
            def toggle_switch(self, *, point, action, bot_id=None):
                calls.append(("toggle", action, bot_id))
            def pick_idle_bot(self):
                return "bot-idle-9"
            def request_afk(self, *, point, bot_id, enable):
                calls.append(("afk", bot_id, enable))

        gw = GW()
        r = machine_monitor.toggle_switch(p, "on", gateway=gw, dry_run=True)
        self.assertTrue(r["dry_run"]); self.assertEqual([], calls)
        r = machine_monitor.toggle_switch(p, "on", gateway=gw, dry_run=False)
        self.assertEqual(("toggle", "on", None), calls[0])
        r = machine_monitor.request_afk(p, True, gateway=gw, dry_run=True)
        self.assertEqual("bot-idle-9", r["bot_id"]); self.assertFalse(p.keep_loaded)
        self.assertTrue(r["dry_run"]); self.assertFalse(r["called_gateway"])
        self.assertEqual(1, len(calls))  # dry_run 还没调
        r = machine_monitor.request_afk(p, True, gateway=gw, dry_run=False)
        self.assertTrue(p.keep_loaded)
        self.assertEqual(("afk", "bot-idle-9", True), calls[-1])

    # ── 低库存规则评估 ────────────────────────────────────────────────
    def _rule_fixture(self, threshold=10, transfer=5, hyst=5, cooldown=0, max_per_hour=10,
                      target_count=9, source_count=1000):
        self._seed_warehouse("wh-src", "源", {"minecraft:cobblestone": source_count})
        self._seed_warehouse("wh-tgt", "目标", {"minecraft:cobblestone": target_count})
        src = self._create_point("源", "warehouse", "wh-src")
        tgt = self._create_point("目标", "warehouse", "wh-tgt")
        rule = self.client.post(PATH + "/rules", json={
            "name": "低库存补充", "enabled": True,
            "source_point_id": src["id"], "target_point_id": tgt["id"],
            "item_id": "minecraft:cobblestone", "threshold": threshold,
            "transfer_count": transfer, "hysteresis_buffer": hyst,
            "cooldown_s": cooldown, "max_per_hour": max_per_hour, "priority": 1,
        }).json()
        return src, tgt, rule

    def test_rules_strict_less_than_and_dry_run_and_dedupe(self):
        src, tgt, rule = self._rule_fixture(threshold=10, target_count=10)
        # 等于阈值不触发（严格小于）
        r = self.client.post(PATH + "/rules/evaluate", json={"dry_run": True}).json()
        self.assertEqual(0, r["triggered"], "等于阈值不应触发")
        # 低于阈值 → dry run 只报不建任务
        self._set_item_count("wh-tgt", "minecraft:cobblestone", 9)
        r = self.client.post(PATH + "/rules/evaluate", json={"dry_run": True}).json()
        self.assertEqual(1, r["evaluated"]); self.assertEqual(1, r["triggered"])
        self.assertEqual([], self.client.get(PATH + "/jobs").json()["items"])
        # 真触发 → 建 job + 预留
        r = self.client.post(PATH + "/rules/evaluate", json={"dry_run": False}).json()
        self.assertEqual(1, r["triggered"])
        jobs = self.client.get(PATH + "/jobs").json()["items"]
        self.assertEqual(1, len(jobs)); self.assertEqual("queued", jobs[0]["status"])
        self.assertEqual(rule["id"], jobs[0]["rule_id"])
        # 同规则已有活跃任务 → 在途去重
        r2 = self.client.post(PATH + "/rules/evaluate", json={"dry_run": False}).json()
        self.assertEqual(0, r2["triggered"]); self.assertIn("在途", r2["details"][0]["reason"])
        self.assertEqual(1, self.client.get(PATH + "/overview").json()["active_jobs"])

    def test_rule_hysteresis_cooldown_hour_limit_and_final_done(self):
        # 1) 迟滞：触发完成后库存仍低，必须回 stock >= threshold+hyst 才重新武装
        src, tgt, rule = self._rule_fixture(threshold=10, transfer=5, hyst=5,
                                            cooldown=0, target_count=9)
        r = self.client.post(PATH + "/rules/evaluate", json={"dry_run": False}).json()
        self.assertEqual(1, r["triggered"])
        job = self.client.get(PATH + "/jobs").json()["items"][0]
        self._drive(job["id"], ["moving_pickup", "picking_up", "moving_dropoff",
                                 "dropping_off", "done"])
        # 完成后目标可用 9+5=14 >10 → 不触发；改回 9 后应被迟滞锁住（<10+5）
        self._set_item_count("wh-tgt", "minecraft:cobblestone", 9)
        r = self.client.post(PATH + "/rules/evaluate", json={"dry_run": True}).json()
        self.assertEqual(0, r["triggered"]); self.assertIn("迟滞", r["details"][0]["reason"])
        # 回升到 15 → 重新武装（且 >=threshold 不触发）
        self._set_item_count("wh-tgt", "minecraft:cobblestone", 15)
        # 用非 dry_run 让重新武装的 hysteresis_locked=False 落库（dry_run 不改状态）
        r = self.client.post(PATH + "/rules/evaluate", json={"dry_run": False}).json()
        self.assertEqual(0, r["triggered"])
        # 再次低 → 触发
        # 上一笔 done 的 +5 仍在台账里（扫描未覆盖）：9 会变成 14，所以基准设 4 → 可用 9
        self._set_item_count("wh-tgt", "minecraft:cobblestone", 4)
        r = self.client.post(PATH + "/rules/evaluate", json={"dry_run": False}).json()
        self.assertEqual(1, r["triggered"])
        # 把刚创建的活跃任务走完，避免接下来被「在途去重」抢先命中
        for j in self.client.get(PATH + "/jobs").json()["items"]:
            if j["status"] in transport_engine.ACTIVE_JOB_STATUSES:
                self._drive(j["id"], ["moving_pickup", "picking_up", "moving_dropoff",
                                      "dropping_off", "done"])
        # 模拟重新扫描：把之前 done 的净入账吸收进快照（last_scan_time 之后不再重复计）
        db = self.Session()
        try:
            db.query(WarehouseModel).update(
                {"last_scan_time": datetime.now(timezone.utc)})
            db.commit()
        finally:
            db.close()
        self._set_item_count("wh-tgt", "minecraft:cobblestone", 1)

        # 2) 冷却：上一次触发时间很近则不触发
        db = self.Session()
        try:
            row = db.query(MaterialTransportRuleModel).filter_by(id=rule["id"]).first()
            row.hysteresis_locked = False
            row.last_triggered_at = datetime.now(timezone.utc)
            row.cooldown_s = 9999
            db.commit()
        finally:
            db.close()
        r = self.client.post(PATH + "/rules/evaluate", json={"dry_run": True}).json()
        self.assertEqual(0, r["triggered"]); self.assertIn("冷却", r["details"][0]["reason"])

        # 3) 每小时限额：该规则最近 1 小时已有 1 条任务（max_per_hour=1）
        db = self.Session()
        try:
            row = db.query(MaterialTransportRuleModel).filter_by(id=rule["id"]).first()
            row.cooldown_s = 0; row.max_per_hour = 1; row.last_triggered_at = None
            row.hysteresis_locked = False
            db.add(MaterialTransportJobModel(
                id="j-old-1", rule_id=row.id, source_point_id=row.source_point_id,
                target_point_id=row.target_point_id, item_id=row.item_id, count=1,
                status="done", status_text="已完成",
                created_at=datetime.now(timezone.utc),
            ))
            db.commit()
        finally:
            db.close()
        r = self.client.post(PATH + "/rules/evaluate", json={"dry_run": True}).json()
        self.assertEqual(0, r["triggered"]); self.assertIn("每小时", r["details"][0]["reason"])

    def test_emergency_stop_returns_all_active_jobs(self):
        self._seed_warehouse("wh1", "主仓库", {"minecraft:cobblestone": 100})
        src = self._create_point("主仓库", "warehouse", "wh1")
        dst = self._create_point("副仓库", "warehouse", None)
        for _ in range(2):
            r = self.client.post(PATH + "/jobs", json={
                "source_point_id": src["id"], "target_point_id": dst["id"],
                "item_id": "minecraft:cobblestone", "count": 10,
            })
            self.assertEqual(200, r.status_code, r.text)
        res = self.client.post(PATH + "/jobs/emergency-stop").json()
        self.assertEqual(2, res["stopped"])
        jobs = self.client.get(PATH + "/jobs").json()["items"]
        self.assertTrue(all(j["status"] == "cancelled" for j in jobs))
        row = self._row(self.client.get(PATH + "/ledger").json()["summary"],
                        src["id"], "minecraft:cobblestone")
        self.assertEqual(100, row["available"])
        self.assertEqual(0, row["reserved"])
        self.assertEqual(0, self.client.post(PATH + "/jobs/emergency-stop").json()["stopped"])

    # ── 其它 API 路由与权限 ───────────────────────────────────────────
    def test_points_and_containers_crud_and_overview(self):
        p = self._create_point("主仓库", "warehouse", None, x=1, y=64, z=1, note="n")
        self.assertEqual("主仓库", p["name"])
        r = self.client.get(PATH + "/points", params={"point_type": "warehouse"})
        self.assertEqual(1, len(r.json()["items"]))
        r = self.client.put(PATH + f"/points/{p['id']}", json={"name": "主仓库2"})
        self.assertEqual("主仓库2", r.json()["name"])
        r = self.client.post(PATH + f"/points/{p['id']}/containers", json={
            "role": "pickup", "x": 1, "y": 2, "z": 3,
            "item_filter": ["minecraft:cobblestone"], "priority": 2})
        self.assertEqual(200, r.status_code, r.text)
        c = r.json()
        self.assertEqual(["minecraft:cobblestone"], c["item_filter"])
        r = self.client.put(PATH + f"/containers/{c['id']}", json={"role": "input"})
        self.assertEqual("input", r.json()["role"])
        self.assertEqual(200, self.client.delete(PATH + f"/containers/{c['id']}").status_code)

        ov = self.client.get(PATH + "/overview").json()
        for k in ("points_count", "machines_count", "running_machines",
                  "active_jobs", "active_rules", "discrepancy_count", "bot_states"):
            self.assertIn(k, ov)
        self.assertEqual(1, ov["points_count"])

        self.assertEqual(200, self.client.delete(PATH + f"/points/{p['id']}").status_code)
        self.assertEqual(0, len(self.client.get(PATH + "/points").json()["items"]))
        # 规则/任务 CRUD 路由冒烟
        r = self.client.get(PATH + "/rules"); self.assertEqual(200, r.status_code)
        self.assertEqual({"items": []}, r.json())
        self.assertEqual(200, self.client.get(PATH + "/jobs").status_code)
        self.assertEqual(200, self.client.get(PATH + "/ledger").status_code)

    def test_requires_admin_dependency(self):
        # 撤掉 admin 依赖覆盖 → 无 Bearer token 应当 401（router-level require_admin）
        self.app.dependency_overrides.pop(deps.require_admin, None)
        r = self.client.get(PATH + "/overview")
        self.assertIn(r.status_code, (401, 403))
        self.app.dependency_overrides[deps.require_admin] = lambda: SimpleNamespace(role="admin")
        self.assertEqual(200, self.client.get(PATH + "/overview").status_code)

    def test_ledger_available_count_pure(self):
        self.assertEqual(55, ledger.available_count(100, -30, 10, 5))
        self.assertEqual(100, ledger.available_count(100, 0, 0, 0))
        self.assertEqual(0, ledger.available_count(10, 10, -5, 25))


if __name__ == "__main__":
    unittest.main()
