"""头顶表情中继与 BlueMap 在线玩家状态 REST 接口单测。"""
from __future__ import annotations

import asyncio
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from _stub_env import install, quiet_stub_noise  # noqa: E402

install()
quiet_stub_noise()

from test_fashion_auth import _ensure_jwt, make_settings as make_fashion_settings  # noqa: E402

_ensure_jwt()

import vmtools_next.config as config_module  # noqa: E402
from vmtools_next.api.routers import bluemap_api  # noqa: E402
from vmtools_next.api.routers import ping as ping_api  # noqa: E402
from vmtools_next.api.schemas import ping as schemas  # noqa: E402
from vmtools_next.core import emote_relay as emote_core  # noqa: E402
from vmtools_next.core import fashion_auth as fa  # noqa: E402

ROOM = "0123456789abcdef"
UUID_A = "11111111-1111-1111-1111-111111111111"
SECRET = "unit-test-secret-key-0123456789abcdef"


class _Creds:
    def __init__(self, token: str):
        self.credentials = token


class _FakeClock:
    def __init__(self, now: float = 1000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def wall(self) -> float:
        return 1_730_000_000.0 + (self.now - 1000.0)


class _FakeMonitor:
    def get_players_snapshot(self):
        return [
            {
                "uuid": UUID_A,
                "name": "VenusYu",
                "world": "world",
                "afk": True,
                "afkSince": 1730000000000,
                "isBot": False,
                "botOwner": None,
            },
            {
                "uuid": "22222222-2222-2222-2222-222222222222",
                "name": "mf-001",
                "world": "world",
                "afk": False,
                "afkSince": None,
                "isBot": True,
                "botOwner": "venus",
            },
        ]

    def get_bot_owners_snapshot(self):
        return {"mf-001": "venus"}


class EmoteAndPresenceApiTest(unittest.TestCase):
    def setUp(self):
        self._orig_get_config = config_module.get_config
        cfg = make_fashion_settings(jwt_secret=SECRET)
        server_cfg = type(
            "Server", (), {"secret_key": SECRET, "jwt_algorithm": "HS256"}
        )()
        config_module.get_config = lambda: type(
            "Cfg", (), {"fashion": cfg, "ping": None, "server": server_cfg}
        )()
        ping_api.reset_state()
        self.clock = _FakeClock()
        ping_api.set_emote_relay(
            emote_core.EmoteRelay(clock=self.clock, wall_clock=self.clock.wall)
        )

    def tearDown(self):
        ping_api.reset_state()
        config_module.get_config = self._orig_get_config

    def test_send_and_fetch_emote_with_fashion_token(self):
        token, _ = fa.issue_token(
            UUID_A, mc_uuid=UUID_A, mc_name="VenusYu", audience="fashion", secret=SECRET
        )
        principal = ping_api.get_ping_principal(_Creds(token))
        req = schemas.EmoteSendRequest(
            dimension="minecraft:overworld",
            emoteId="wave",
            durationMs=3500,
        )
        sent = asyncio.run(ping_api.send_emote(ROOM, req, principal))
        self.assertEqual(sent.seq, 1)

        batch = asyncio.run(
            ping_api.fetch_emotes(ROOM, since=0, timeout=0, dimension="minecraft:overworld", principal=principal)
        )
        self.assertEqual(batch.seq, 1)
        self.assertEqual(len(batch.emotes), 1)
        self.assertEqual(batch.emotes[0].emote_id, "wave")
        self.assertEqual(batch.emotes[0].player.name, "VenusYu")

        # 过期后不应再返回
        self.clock.now += 4.0
        expired_batch = asyncio.run(
            ping_api.fetch_emotes(ROOM, since=0, timeout=0, dimension="minecraft:overworld", principal=principal)
        )
        self.assertEqual(len(expired_batch.emotes), 0)

    def test_bluemap_players_endpoint(self):
        orig = bluemap_api._get_monitor
        try:
            bluemap_api._get_monitor = lambda: _FakeMonitor()
            res = bluemap_api.get_players(user=None)
            self.assertEqual(res["count"], 2)
            self.assertEqual(res["botOwners"]["mf-001"], "venus")
            self.assertTrue(res["players"][0]["afk"])
            self.assertTrue(res["players"][1]["isBot"])
        finally:
            bluemap_api._get_monitor = orig


if __name__ == "__main__":
    unittest.main()
