"""全局「颜色→自定义传送指令」（map_art_global_config.item_commands）测试。

覆盖：
  1) GET/PUT /build/map-art/supply-commands API 往返 + 非法 command → HTTP 400
  2) map_art_global_config 同行共存：保存食物配置不丢 item_commands，反之亦然
  3) load_task_config / load_supply_config_only：全局兜底 + 任务级同键优先
     + 合并后 item_commands 非空 → use_item_commands 自动 True
  4) color_key_from_item_id 边界（与 get_supply_config colors[].color 同一套推导）
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
import _stub_env
_stub_env.install()

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from vmtools_next.core.map_art.color_keys import color_key_from_item_id
from vmtools_next.core.map_art.store import MapArtStore
from vmtools_next.data.db import Base
from vmtools_next.data.models.build_map_art import (
    MapArtGlobalConfig,
    MapArtMaterial,
    MapArtTask,
)


class _User:
    username = "admin"
    role = "admin"


def _make_session_factory(static: bool = False):
    kw = {"connect_args": {"check_same_thread": False}}
    if static:
        kw["poolclass"] = StaticPool
    engine = create_engine("sqlite:///:memory:", **kw)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def _make_client(Session):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from vmtools_next.api.deps import get_db, require_admin
    from vmtools_next.api.routers.build_map_art import router as mapart_router

    def _db_override():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()
    app.include_router(mapart_router)
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[require_admin] = lambda: _User()
    return TestClient(app)


def _seed_task(db, task_id: str, supply_config: str = ""):
    db.add(MapArtTask(
        task_id=task_id,
        name=task_id,
        projection_file_path="/tmp/x.litematic",
        projection_name="x",
        origin_x=0, origin_y=64, origin_z=0,
        build_mode="printer",
        status="draft",
        supply_config=supply_config,
    ))


# ── 1) supply-commands API ──────────────────────────────────────────────


def test_supply_commands_api_roundtrip():
    Session = _make_session_factory(static=True)
    client = _make_client(Session)

    r = client.put("/api/build/map-art/supply-commands", json={
        "item_commands": {
            "white": " /ehomes baise ",
            "light_blue": "/ehomes danlanse",
        },
    })
    assert r.status_code == 200
    assert r.json() == {
        "status": "ok",
        "item_commands": {"white": "/ehomes baise", "light_blue": "/ehomes danlanse"},
    }

    r2 = client.get("/api/build/map-art/supply-commands")
    assert r2.status_code == 200
    assert r2.json()["item_commands"] == {
        "white": "/ehomes baise", "light_blue": "/ehomes danlanse",
    }

    # 落库位置：map_art_global_config(id=1).config_json 顶层 item_commands
    with Session() as db:
        row = db.query(MapArtGlobalConfig).filter(MapArtGlobalConfig.id == 1).first()
        assert row is not None
        data = json.loads(row.config_json)
        assert data["item_commands"] == {
            "white": "/ehomes baise", "light_blue": "/ehomes danlanse",
        }


def test_supply_commands_invalid_command_400():
    Session = _make_session_factory(static=True)
    client = _make_client(Session)

    ok = client.put("/api/build/map-art/supply-commands", json={
        "item_commands": {"white": "/ehomes baise"},
    })
    assert ok.status_code == 200

    # 不以 / 开头 / 含换行 / 空值 → 都是非法（复用 _validate_item_command 语义）
    for bad in ("ehomes baise", "/ehomes baise\nsecond", ""):
        r = client.put("/api/build/map-art/supply-commands", json={
            "item_commands": {"white": bad},
        })
        assert r.status_code == 400, f"应拒绝非法指令: {bad!r}"

    # 非法请求不能覆盖已保存的全局指令
    r2 = client.get("/api/build/map-art/supply-commands")
    assert r2.json()["item_commands"] == {"white": "/ehomes baise"}


def test_supply_commands_empty_color_key_400_and_key_strip():
    Session = _make_session_factory(static=True)
    client = _make_client(Session)

    # L1：颜色 key strip 后为空 → 400（不能把空 key 落库）
    for bad_key in ("", "   "):
        r = client.put("/api/build/map-art/supply-commands", json={
            "item_commands": {bad_key: "/ehomes x"},
        })
        assert r.status_code == 400, f"空颜色键应 400: {bad_key!r}"

    # 颜色 key 按 strip 后归一
    r = client.put("/api/build/map-art/supply-commands", json={
        "item_commands": {" white ": "/ehomes baise"},
    })
    assert r.status_code == 200
    assert r.json()["item_commands"] == {"white": "/ehomes baise"}
    assert client.get("/api/build/map-art/supply-commands").json()["item_commands"] == {
        "white": "/ehomes baise",
    }


# ── 2) 与全局食物配置同行共存，互不覆盖 ────────────────────────────────


def test_global_item_commands_do_not_wipe_food_config():
    Session = _make_session_factory(static=True)
    client = _make_client(Session)
    food = {
        "item_id": "minecraft:cooked_porkchop",
        "go_command": "/res tp lixiangxiang.qwp",
        "wait_after_go_ms": 5000,
        "auto_food_enabled": True,
        "eat_threshold_food": 12,
        "eat_threshold_health": 10,
        "food_boxes": [{"x": 1, "y": 2, "z": 3}],
    }
    with Session() as db:
        _seed_task(db, "t-food")
        db.add(MapArtGlobalConfig(id=1, config_json=json.dumps(food, ensure_ascii=False)))
        db.commit()

    # 写 item_commands → 食物字段仍在
    r = client.put("/api/build/map-art/supply-commands", json={
        "item_commands": {"white": "/ehomes baise"},
    })
    assert r.status_code == 200
    with Session() as db:
        data = json.loads(db.query(MapArtGlobalConfig).filter(
            MapArtGlobalConfig.id == 1).first().config_json)
        assert data["item_commands"] == {"white": "/ehomes baise"}
        for k, v in food.items():
            assert data.get(k) == v
    got_food = client.get("/api/build/map-art/tasks/t-food/food-config")
    assert got_food.status_code == 200
    assert got_food.json()["item_id"] == food["item_id"]
    assert got_food.json()["food_boxes"] == food["food_boxes"]

    # 写食物配置 → item_commands 不被整份覆盖掉
    r2 = client.put("/api/build/map-art/tasks/t-food/food-config", json={
        "item_id": "minecraft:cooked_porkchop",
        "go_command": "/res tp lixiangxiang.qwp",
        "wait_after_go_ms": 5000,
        "auto_food_enabled": True,
        "eat_threshold_food": 12,
        "eat_threshold_health": 10,
    })
    assert r2.status_code == 200
    r3 = client.get("/api/build/map-art/supply-commands")
    assert r3.json()["item_commands"] == {"white": "/ehomes baise"}
    with Session() as db:
        data = json.loads(db.query(MapArtGlobalConfig).filter(
            MapArtGlobalConfig.id == 1).first().config_json)
        assert data["item_commands"] == {"white": "/ehomes baise"}
        assert data["item_id"] == "minecraft:cooked_porkchop"


# ── 3) store：全局兜底合并 + 任务级同键优先 + use_item_commands 自动 True ──


def _seed_merge_case(Session):
    with Session() as db:
        _seed_task(db, "t-merge", json.dumps({
            "go": "/ehomes wh", "save": "/esethomes dth", "return": "/ehomes dth",
            "item_commands": {"white": "/task-white", "red": "/task-red"},
        }, ensure_ascii=False))
        db.add(MapArtGlobalConfig(id=1, config_json=json.dumps({
            "item_commands": {
                "white": "/global-white",
                "blue": "/global-blue",
                "light_blue": "/global-light-blue",
            },
            "item_id": "minecraft:cooked_porkchop",
        }, ensure_ascii=False)))
        db.commit()


def test_load_task_config_merges_global_item_commands(monkeypatch):
    import vmtools_next.data.db as db_mod

    Session = _make_session_factory()
    monkeypatch.setattr(db_mod, "get_session_factory", lambda: Session)
    _seed_merge_case(Session)

    sc = MapArtStore("t-merge").load_task_config()["supply_config"]
    # 同键 white → 任务级优先；red 任务级保留；blue/light_blue 全局兜底
    assert sc["item_commands"] == {
        "white": "/task-white",
        "red": "/task-red",
        "blue": "/global-blue",
        "light_blue": "/global-light-blue",
    }
    # 任务未显式设置 use_item_commands 且全局兜底加入 → 自动 True
    assert sc["use_item_commands"] is True


def test_explicit_use_item_commands_false_is_respected(monkeypatch):
    """M2：任务显式 use_item_commands:false 必须尊重（不能被全局兜底强制 True）。"""
    import vmtools_next.data.db as db_mod

    Session = _make_session_factory()
    monkeypatch.setattr(db_mod, "get_session_factory", lambda: Session)
    with Session() as db:
        _seed_task(db, "t-explicit-false", json.dumps({
            "go": "/ehomes wh",
            "item_commands": {"white": "/task-white"},
            "use_item_commands": False,
        }, ensure_ascii=False))
        db.add(MapArtGlobalConfig(id=1, config_json=json.dumps({
            "item_commands": {"white": "/global-white", "blue": "/global-blue"},
        })))
        db.commit()

    sc = MapArtStore("t-explicit-false").load_task_config()["supply_config"]
    assert sc["item_commands"] == {"white": "/task-white", "blue": "/global-blue"}
    assert sc["use_item_commands"] is False

    out = MapArtStore("t-explicit-false").load_supply_config_only()
    assert out["item_commands"] == {"white": "/task-white", "blue": "/global-blue"}
    assert out["use_item_commands"] is False


def test_explicit_use_item_commands_false_without_global_stays_false(monkeypatch):
    """M2：无全局兜底时也不得把任务显式 false 改成 true。"""
    import vmtools_next.data.db as db_mod

    Session = _make_session_factory()
    monkeypatch.setattr(db_mod, "get_session_factory", lambda: Session)
    with Session() as db:
        _seed_task(db, "t-explicit-false2", json.dumps({
            "item_commands": {"white": "/task-only-white"},
            "use_item_commands": False,
        }, ensure_ascii=False))
        db.commit()

    sc = MapArtStore("t-explicit-false2").load_task_config()["supply_config"]
    assert sc["item_commands"] == {"white": "/task-only-white"}
    assert sc["use_item_commands"] is False


def test_load_task_config_global_only_commands_auto_enable(monkeypatch):
    import vmtools_next.data.db as db_mod

    Session = _make_session_factory()
    monkeypatch.setattr(db_mod, "get_session_factory", lambda: Session)
    with Session() as db:
        _seed_task(db, "t-global-only")  # 无任务级 supply_config
        db.add(MapArtGlobalConfig(id=1, config_json=json.dumps({
            "item_commands": {"white": "/global-white"},
        })))
        db.commit()

    sc = MapArtStore("t-global-only").load_task_config()["supply_config"]
    assert sc["item_commands"] == {"white": "/global-white"}
    assert sc["use_item_commands"] is True


def test_load_supply_config_only_merges_global_item_commands(monkeypatch):
    import vmtools_next.data.db as db_mod

    Session = _make_session_factory()
    monkeypatch.setattr(db_mod, "get_session_factory", lambda: Session)
    _seed_merge_case(Session)

    out = MapArtStore("t-merge").load_supply_config_only()
    assert out["item_commands"] == {
        "white": "/task-white",
        "red": "/task-red",
        "blue": "/global-blue",
        "light_blue": "/global-light-blue",
    }
    assert out["use_item_commands"] is True


def test_load_supply_config_only_global_only(monkeypatch):
    import vmtools_next.data.db as db_mod

    Session = _make_session_factory()
    monkeypatch.setattr(db_mod, "get_session_factory", lambda: Session)
    with Session() as db:
        _seed_task(db, "t-global-only2")
        db.add(MapArtGlobalConfig(id=1, config_json=json.dumps({
            "item_commands": {"light_blue": "/ehomes danlanse"},
        })))
        db.commit()

    out = MapArtStore("t-global-only2").load_supply_config_only()
    assert out["item_commands"] == {"light_blue": "/ehomes danlanse"}
    assert out["use_item_commands"] is True


# ── 4) color_key_from_item_id ──────────────────────────────────────────


def test_color_key_from_item_id_boundaries():
    assert color_key_from_item_id("light_blue_concrete") == "light_blue"
    assert color_key_from_item_id("light_blue_wool") == "light_blue"
    assert color_key_from_item_id("minecraft:white_concrete") == "white"
    assert color_key_from_item_id("white_concrete") == "white"
    assert color_key_from_item_id("stone") == "stone"
    assert color_key_from_item_id("minecraft:light_blue_stained_glass_pane") == "light_blue"
    assert color_key_from_item_id("minecraft:light_blue_concrete_powder") == "light_blue"
    assert color_key_from_item_id("red_terracotta") == "red"
    assert color_key_from_item_id("yellow_carpet") == "yellow"
    assert color_key_from_item_id("blue_bed") == "blue"
    assert color_key_from_item_id("cyan_shulker_box") == "cyan"
    assert color_key_from_item_id("gray_banner") == "gray"
    assert color_key_from_item_id("black_candle") == "black"
    assert color_key_from_item_id("pink_dye") == "pink"
    assert color_key_from_item_id("minecraft:white_wool[damage=0]") == "white"
    assert color_key_from_item_id("") == ""

    # 16 色基色（羊毛）：全部能还原成颜色键
    for c in ("white", "orange", "magenta", "light_blue", "yellow", "lime",
              "pink", "gray", "light_gray", "cyan", "purple", "blue", "brown",
              "green", "red", "black"):
        assert color_key_from_item_id(f"minecraft:{c}_wool") == c


def test_get_supply_config_colors_use_same_color_key():
    from vmtools_next.api.routers import build_map_art as bma

    Session = _make_session_factory()
    with Session() as db:
        _seed_task(db, "t-colors")
        db.add(MapArtMaterial(task_id="t-colors", item_id="minecraft:light_blue_concrete",
                              display_name="浅蓝色混凝土", required_count=1))
        db.add(MapArtMaterial(task_id="t-colors", item_id="minecraft:light_blue_wool",
                              display_name="浅蓝色羊毛", required_count=1))
        db.commit()
        out = bma.get_supply_config("t-colors", db=db, user=SimpleNamespace(username="admin"))
        assert {c["color"] for c in out["colors"]} == {"light_blue"}
