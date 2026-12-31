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
    ):
        assert method in _APP_BOT_RPC_ALLOWLIST
