"""自动追随玩家：BlueMap 坐标喂送器与 RPC 白名单/监视器单测。"""
import asyncio

from vmtools_next.core.follow_player_feeder import FollowPlayerFeeder


class _FakeClient:
    def __init__(self):
        self.is_connected = True
        self.calls = []
        self.fail_first = 0

    async def _send_request(self, method, params, timeout=15.0):
        if self.fail_first > 0:
            self.fail_first -= 1
            raise RuntimeError("temporary ws error")
        self.calls.append((method, dict(params), timeout))
        return {"success": True}


async def test_follow_feeder_sends_updates_and_stops():
    feeder = FollowPlayerFeeder(interval_s=0.5, request_timeout_s=1.0)
    client = _FakeClient()
    positions = [{"world": "world", "x": 1.5, "y": 64.0, "z": -2.5}]

    assert feeder.start(
        "inst-1",
        bot_id="bot-1",
        player="Alice",
        get_client=lambda: client,
        get_position=lambda name: positions[0] if name == "Alice" else None,
    )
    assert feeder.is_running("inst-1")
    await asyncio.sleep(0.05)
    feeder.stop("inst-1")
    assert not feeder.is_running("inst-1")

    assert len(client.calls) >= 1
    method, params, _timeout = client.calls[0]
    assert method == "follow_player_update"
    assert params["player"] == "Alice"
    assert params["bot_id"] == "bot-1"
    assert params["world"] == "world"
    assert (params["x"], params["y"], params["z"]) == (1.5, 64.0, -2.5)
    assert feeder.updates_sent >= 1


async def test_follow_feeder_recovers_from_errors_and_skips_missing_position():
    feeder = FollowPlayerFeeder(interval_s=0.5, request_timeout_s=1.0)
    client = _FakeClient()
    client.fail_first = 1
    calls = {"pos": 0}

    def get_pos(_name):
        calls["pos"] += 1
        if calls["pos"] == 1:
            return {"world": "world_nether", "x": 0, "y": 70, "z": 0}
        if calls["pos"] == 2:
            return None  # 玩家暂离线：不发送，也不清空 Bot 侧最后坐标
        return {"world": "world_nether", "x": 9, "y": 70, "z": 9}

    assert feeder.start(
        "inst-2",
        bot_id="bot-2",
        player="Bob",
        get_client=lambda: client,
        get_position=get_pos,
    )
    await asyncio.sleep(1.7)
    feeder.stop("inst-2")
    assert len(client.calls) >= 1
    assert feeder.last_error is None
    assert all(m == "follow_player_update" and p["player"] == "Bob" for m, p, _ in client.calls)


async def test_follow_feeder_start_replaces_old_task_and_rejects_empty_player():
    feeder = FollowPlayerFeeder(interval_s=0.5)
    client = _FakeClient()
    assert feeder.start(
        "k",
        bot_id="b",
        player="Alice",
        get_client=lambda: client,
        get_position=lambda _n: None,
    )
    assert feeder.start(
        "k",
        bot_id="b",
        player="Bob",
        get_client=lambda: client,
        get_position=lambda _n: None,
    )
    assert feeder.target_of("k") == "Bob"
    assert len(feeder.running_keys()) == 1
    feeder.stop_all()
    await asyncio.sleep(0)
    assert feeder.running_keys() == []

    feeder2 = FollowPlayerFeeder(interval_s=0.5)
    assert not feeder2.start(
        "k2",
        bot_id="b",
        player="   ",
        get_client=lambda: client,
        get_position=lambda _n: None,
    )


def test_bluemap_monitor_get_player_position_case_insensitive_and_valid():
    from vmtools_next.core.bluemap_monitor import BlueMapMonitor

    monitor = BlueMapMonitor.__new__(BlueMapMonitor)
    monitor._previous_players = {
        "Alice": {
            "name": "Alice",
            "world": "world_nether",
            "position": {"x": 12.5, "y": 80, "z": -3},
        },
        "Bob": {"name": "Bob", "world": "world", "position": {}},
        "Carol": {"name": "Carol", "world": "world", "position": {"x": "bad", "y": 1, "z": 2}},
    }
    pos = monitor.get_player_position("alice")
    assert pos == {"world": "world_nether", "x": 12.5, "y": 80.0, "z": -3.0}
    assert monitor.get_player_position("Bob") is None
    assert monitor.get_player_position("Carol") is None
    assert monitor.get_player_position("") is None
    assert monitor.get_player_position("nobody") is None


def test_app_rpc_allowlist_contains_follow_methods():
    from vmtools_next.api.routers.app import _APP_BOT_RPC_ALLOWLIST

    for method in (
        "follow_player_start",
        "follow_player_stop",
        "follow_player_status",
        "follow_player_update",
        "follow_start",
        "follow_stop",
        "follow_status",
        "follow_update",
        "follow_player_config",
        "follow_config",
        "scan_nearby_boats",
        "mount_boat",
        "dismount_vehicle",
        "dismount_boat",
    ):
        assert method in _APP_BOT_RPC_ALLOWLIST


def test_update_follow_feeder_skips_when_external_pos_disabled():
    from vmtools_next.api.routers.app import _update_follow_feeder
    from vmtools_next.core.follow_player_feeder import reset_follow_feeder_for_test

    class _FakePool:
        def get_client(self, _bot_id):
            return _FakeClient()

    feeder = reset_follow_feeder_for_test()
    _update_follow_feeder(
        "inst-no-ext",
        "bot-1",
        _FakePool(),
        "follow_player_start",
        {"player": "Alice", "use_external_pos": False},
        {"success": True, "enabled": True, "player": "Alice", "use_external_pos": False},
    )
    assert not feeder.is_running("inst-no-ext")


def test_summarize_follow_overview_groups_targets_and_counts():
    from vmtools_next.api.routers.app import _summarize_follow_overview

    bots = [
        {
            "instance_id": "i1",
            "bot_id": "b1",
            "display_name": "Bot1",
            "ws_connected": True,
            "follow": {
                "enabled": True,
                "player": "Alice",
                "state": "riding",
                "riding_target": True,
                "target_source": "entity",
                "target_entity_visible": True,
                "online_players": ["Alice", "Bob"],
            },
        },
        {
            "instance_id": "i2",
            "bot_id": "b2",
            "display_name": "Bot2",
            "ws_connected": True,
            "follow": {
                "enabled": True,
                "player": "alice",
                "state": "unmounting_sneak",
                "riding_target": False,
                "sneaking_to_unmount": True,
                "online_players": ["Alice"],
            },
        },
        {
            "instance_id": "i3",
            "bot_id": "b3",
            "display_name": "Bot3",
            "ws_connected": False,
            "follow": None,
        },
    ]
    data = _summarize_follow_overview(bots, extra_online_players=["Carol"])
    assert data["summary"] == {
        "total_bots": 3,
        "connected_bots": 2,
        "following_bots": 2,
        "riding_bots": 1,
        "sneaking_bots": 1,
        "target_count": 1,
    }
    assert len(data["targets"]) == 1
    tgt = data["targets"][0]
    assert tgt["player"] == "Alice"
    assert tgt["online"] is True
    assert tgt["bot_count"] == 2
    assert tgt["riding_count"] == 1
    assert tgt["sneaking_count"] == 1
    assert data["online_players"] == ["Alice", "Bob", "Carol"]


def test_follow_history_store_records_merges_and_deletes(tmp_path):
    from vmtools_next.core.follow_coordinator import FollowHistoryStore

    store = FollowHistoryStore(path=tmp_path / "follow_history.json", max_entries=3)
    assert store.get_last() is None

    store.record_follow("Alice", formation="trail", formation_spacing=2.4, distance=2.0, bot_ids=["i1", "i2"])
    store.record_follow("Bob", formation="crowd", formation_spacing=1.8, bot_ids=["i3"])
    assert store.get_last()["player"] == "Bob"

    # 同名玩家大小写不敏感合并，并置顶
    store.record_follow("alice", formation="line", formation_spacing=3.2, bot_ids=["i4"], merge_bots=True)
    last = store.get_last()
    assert last["player"] == "alice"
    assert last["follow_count"] == 2
    assert last["formation"] == "line"
    assert last["formation_spacing"] == 3.2
    assert last["bot_ids"] == ["i1", "i2", "i4"]

    # 重新加载仍可持久化读回
    store2 = FollowHistoryStore(path=tmp_path / "follow_history.json", max_entries=3)
    assert store2.get_last()["player"] == "alice"
    assert store2.update_formation("Alice", "v_shape", 2.0)["formation"] == "v_shape"
    assert store2.remove("bob") is True
    assert [it["player"] for it in store2.list_history()] == ["alice"]
    assert store2.clear() == 1
    assert store2.get_last() is None


async def test_follow_coordinator_reindexes_slots_and_syncs_swarm_target(tmp_path):
    from vmtools_next.core.follow_coordinator import FollowCoordinator, FollowHistoryStore

    class _BotClient:
        def __init__(self, status):
            self.is_connected = True
            self.status = dict(status)
            self.configs = []

        async def _send_request(self, method, params, timeout=5.0):
            if method == "follow_player_status":
                return dict(self.status)
            if method == "follow_player_config":
                self.configs.append(dict(params))
                if "formation" in params:
                    self.status["formation"] = params["formation"]
                if "formation_index" in params:
                    self.status["formation_index"] = params["formation_index"]
                if "formation_total" in params:
                    self.status["formation_total"] = params["formation_total"]
                if "formation_spacing" in params:
                    self.status["formation_spacing"] = params["formation_spacing"]
                return dict(self.status)
            raise AssertionError(f"unexpected {method}")

    c1 = _BotClient({
        "enabled": True,
        "player": "Venus_Yu",
        "state": "in_formation",
        "formation": "trail",
        "formation_index": 0,
        "formation_total": 6,  # 残留错误 total
        "formation_spacing": 1.8,
        "target_entity_visible": True,
        "entity_age_ms": 20,
        "dimension": "minecraft:the_end",
        "target_position": {"x": 100.0, "y": 64.0, "z": 200.0},
        "target_heading": [1.0, 0.0],
        "trail_points": 10,
        "target_trail_tail": [[98.0, 64.0, 200.0], [99.0, 64.0, 200.0], [100.0, 64.0, 200.0]],
    })
    c2 = _BotClient({
        "enabled": True,
        "player": "Venus_Yu",
        "state": "tpask_requested",
        "formation": "stack",  # 与组队形不一致
        "formation_index": 5,  # 错乱槽位
        "formation_total": 6,
        "formation_spacing": 1.8,
        "target_entity_visible": False,
        "dimension": "minecraft:the_end",
        "self_position": {"x": 92.0, "y": 64.0, "z": 200.0},
        "target_position": None,
        "trail_points": 0,
    })
    clients = {"b1": c1, "b2": c2}

    class _Pool:
        def get_client(self, bot_id):
            return clients.get(bot_id)

    coord = FollowCoordinator(
        load_instances=lambda: [
            {"instance_id": "i1", "bot_id": "b1", "slug": "b1", "display_name": "BotA", "mc_username": "A", "status": "running"},
            {"instance_id": "i2", "bot_id": "b2", "slug": "b2", "display_name": "BotB", "mc_username": "B", "status": "running"},
        ],
        get_pool=lambda: _Pool(),
        history_store=FollowHistoryStore(path=tmp_path / "h.json"),
    )
    coord.set_target_config("Venus_Yu", formation="trail", formation_spacing=1.8)
    await coord.sync_now()

    assert c1.status["formation_index"] == 0
    assert c1.status["formation_total"] == 2
    assert c2.status["formation"] == "trail"
    assert c2.status["formation_index"] == 1
    assert c2.status["formation_total"] == 2
    assert c2.configs, "应向失联 Bot 下发槽位与实时坐标同步"
    last_cfg = c2.configs[-1]
    assert last_cfg["leader_pos"] == {"x": 100.0, "y": 64.0, "z": 200.0}
    assert last_cfg["leader_heading"] == [1.0, 0.0]
    assert len(last_cfg["leader_trail"]) == 3
