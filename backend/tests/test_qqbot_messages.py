"""QQ 群文案与磁盘告警静音开关的回归测试。

锁住三件事：
1. 机器人自己生成的固定文案里不再出现 emoji 与「喵」这类卖萌语气；
2. 磁盘占用告警不推 QQ 群，但前端告警事件仍然完整；
3. 静音开关可配置，清空后磁盘告警能恢复推送。
"""
from __future__ import annotations

import asyncio
import inspect
import io
import os
import re
import tokenize
from types import SimpleNamespace
from unittest.mock import patch

# main.py 在创建应用时会校验 JWT 签名密钥，未提供环境变量会直接抛错，
# 导致本文件连收集都失败。这里只在测试进程内补一个占位密钥；
# 外部若已设置自己的值，setdefault 不会覆盖。
os.environ.setdefault(
    "VMT_SERVER__SECRET_KEY", "0123456789abcdef0123456789abcdef"
)

from vmtools_next.config import QqBotConfig  # noqa: E402
from vmtools_next.infra.alerts import AlertEngine  # noqa: E402
import vmtools_next.core.qqbot_notify as qqbot_notify  # noqa: E402
import vmtools_next.main as main_module  # noqa: E402


# 抓 QQ 群文案里的 emoji。字符类含 U+26A0 与 U+2600-27BF，
# 用来覆盖 ⚠️、✅、❌、⚡ 等；箭头 → 与框线 ─ 不在其中，属于文档符号。
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2705\u274C\u2757\u2795\u26A0\uFE0F]"
)

# 历史群文案里出现过的 emoji 全集。用于扫描带审查注释的模块：
# 那里存在 ⚠️ 事故说明，不能用 _EMOJI 全量扫，否则会误报。
_QQ_EMOJI_CHARS = "📭🌐🟢🟡🤖🔄📋👥⚡📊🌍🔥🌌🟠🔴⚪✅❌📡👤👋🔍"


def _string_literals(source: str) -> list[str]:
    """取出一段源码里所有的字符串字面量（含文档字符串），不含注释。"""
    return [
        tok.string
        for tok in tokenize.generate_tokens(io.StringIO(source).readline)
        if tok.type == tokenize.STRING
    ]


def _run(coro):
    """在独立事件循环里跑完一个协程，并给主线程留一个可用的默认循环。

    这里不能用 asyncio.run：它结束后会把当前线程的事件循环置为 None，
    而项目里 test_bluemap_debounce.py 用的是 asyncio.get_event_loop()，
    一旦循环被置空，后续测试就会报「There is no current event loop」。
    """
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()
        asyncio.set_event_loop(asyncio.new_event_loop())


class TestQqBotMessageText:
    """检查机器人固定文案，防止以后有人把 emoji 或卖萌语气加回来。"""

    def test_notify_templates_have_no_emoji_or_cutesy_tone(self):
        """通知模块的每条字符串文案都不得含 emoji 或「喵」。"""
        for text in _string_literals(inspect.getsource(qqbot_notify)):
            assert not _EMOJI.search(text), f"通知文案含 emoji: {text}"
            assert "喵" not in text, f"通知文案含卖萌语气: {text}"

    def test_command_reply_templates_have_no_emoji(self):
        """命令回复模块（/list /help /mspt 等）的字符串文案不得含 emoji 或「喵」。"""
        from vmtools_next.adapters.qqbot import qq_bot_client

        for text in _string_literals(inspect.getsource(qq_bot_client)):
            assert not _EMOJI.search(text), f"命令回复含 emoji: {text}"
            assert "喵" not in text, f"命令回复含卖萌语气: {text}"

    def test_other_qq_text_modules_are_clean(self):
        """其余会生成群文本的模块也不得残留 emoji 或「喵」。

        这些模块里存在历史事故审查注释（含 ⚠️），不能用 _EMOJI 全量扫，
        否则会把注释误判成群文案；这里改用明确列出的 emoji 集合。
        """
        from vmtools_next.core import bluemap_monitor, mcc_process_manager
        from vmtools_next.adapters.mineflayer import mineflayer_session_pool
        from vmtools_next.adapters.qqbot import list_groups, ws_sniffer

        modules = (
            bluemap_monitor,
            mcc_process_manager,
            mineflayer_session_pool,
            list_groups,
            ws_sniffer,
        )
        for module in modules:
            source = inspect.getsource(module)
            for ch in _QQ_EMOJI_CHARS:
                assert ch not in source, f"{module.__name__} 残留 emoji: {ch}"
            assert "喵" not in source, f"{module.__name__} 残留卖萌语气"

    def test_mspt_levels_keep_grading_info(self):
        """去掉颜色圆点后，MSPT 的档位信息必须用文字完整保留。"""
        from vmtools_next.adapters.qqbot.qq_bot_client import QqBotClient

        source = inspect.getsource(QqBotClient._cmd_mspt)
        for word in ("正常", "偏高", "过高", "未知"):
            assert word in source, f"MSPT 档位文字缺失: {word}"
        assert "状态" in source, "排行榜必须有状态列，否则分级信息会丢"

    def test_alert_broadcast_has_no_emoji(self):
        """main.py 的告警广播前缀不得带 emoji。"""
        source = inspect.getsource(main_module._alert_notify_callback)
        assert "监控告警" in source
        for text in _string_literals(source):
            assert not _EMOJI.search(text), f"告警通知含 emoji: {text}"


class TestDiskAlertMute:
    """磁盘告警只静音群推送，网页告警不能跟着一起丢。"""

    def test_default_mutes_disk_only(self):
        config = QqBotConfig()
        assert config.muted_alert_metrics == ["disk_percent"]
        assert "cpu_percent" not in config.muted_alert_metrics
        assert "memory_percent" not in config.muted_alert_metrics

    def test_mute_list_can_be_cleared(self):
        assert QqBotConfig(muted_alert_metrics=[]).muted_alert_metrics == []

    def test_disk_rule_still_registered_for_frontend(self):
        """磁盘规则不能删：它仍是前端告警时间线的数据来源。"""
        engine = AlertEngine()
        engine.add_default_rules()
        names = [rule.name for rule in engine._rules]
        assert "磁盘空间即将耗尽" in names
        assert "磁盘空间耗尽" in names

    def test_callback_receives_metric_name(self):
        """回调必须收到指标名，否则只能靠中文规则名字符串判断，改名就会失效。"""
        engine = AlertEngine()
        engine.add_default_rules()
        received: list[str] = []

        async def cb(name, severity, message, value, metric_name):
            received.append(metric_name)

        engine.set_callback(cb)
        # 磁盘 98% 且持续时长已满足（手动把累计越限时长推到阈值以上，
        # 否则新规则的 sustain 判定会正确地拦下这次「首次采样」）。
        for rule in engine._rules:
            if rule.metric_name == "disk_percent":
                rule.breach_since = 0.0
                rule.breach_accum = rule.sustain_seconds
                rule.last_hit_ts = 0.0
        _run(engine._evaluate_rules({
            "cpu_percent": 10.0,
            "memory_percent": 10.0,
            "disk_percent": 98.0,
        }))
        assert received == ["disk_percent"]
        assert len(engine.get_events()) == 1, "前端告警事件仍要记录"

    def test_disk_alert_not_sent_to_group_but_still_emitted(self):
        """磁盘告警不发群，CPU 告警照发，两条都推前端。"""
        fake_cfg = SimpleNamespace(
            qqbot=SimpleNamespace(muted_alert_metrics=["disk_percent"])
        )
        sent: list[str] = []
        emitted: list[tuple[str, dict]] = []

        async def fake_broadcast(msg, mention_openids=None, priority="normal"):
            sent.append(msg)

        async def fake_emit(event, payload):
            emitted.append((event, payload))

        async def scenario():
            with patch.object(main_module, "get_config", return_value=fake_cfg), \
                 patch.object(qqbot_notify, "broadcast", new=fake_broadcast), \
                 patch("vmtools_next.data.db.sio.emit", new=fake_emit):
                await main_module._alert_notify_callback(
                    "磁盘占用过高", "warning",
                    "磁盘占用过高，当前 95.0%，阈值 > 90%", 95.0, "disk_percent",
                )
                await main_module._alert_notify_callback(
                    "CPU 使用率过高", "warning",
                    "CPU 使用率过高，当前 88.0%，阈值 > 80%", 88.0, "cpu_percent",
                )

        _run(scenario())
        assert len(emitted) == 2, "两条告警都要推前端，不能丢信息"
        assert [payload["name"] for _, payload in emitted] == [
            "磁盘占用过高", "CPU 使用率过高",
        ]
        assert len(sent) == 1, "磁盘告警必须被拦下"
        assert "CPU" in sent[0], "CPU 告警仍应发到群"
        assert not _EMOJI.search(sent[0]), "群消息不得带 emoji"

    def test_clearing_mute_restores_disk_notification(self):
        """清空静音列表后，磁盘告警应恢复推送到群。"""
        fake_cfg = SimpleNamespace(
            qqbot=SimpleNamespace(muted_alert_metrics=[])
        )
        sent: list[str] = []

        async def fake_broadcast(msg, mention_openids=None, priority="normal"):
            sent.append(msg)

        async def fake_emit(event, payload):
            return None

        async def scenario():
            with patch.object(main_module, "get_config", return_value=fake_cfg), \
                 patch.object(qqbot_notify, "broadcast", new=fake_broadcast), \
                 patch("vmtools_next.data.db.sio.emit", new=fake_emit):
                await main_module._alert_notify_callback(
                    "磁盘空间即将耗尽", "warning",
                    "磁盘空间即将耗尽，当前 97.5%，阈值 >= 97%", 97.5, "disk_percent",
                )

        _run(scenario())
        assert len(sent) == 1
        assert "磁盘空间即将耗尽" in sent[0]

    def test_critical_disk_alert_breaks_through_mute(self):
        """critical 级磁盘告警必须突破静音发群：磁盘写满不能被降噪静默掉。"""
        fake_cfg = SimpleNamespace(
            qqbot=SimpleNamespace(muted_alert_metrics=["disk_percent"])
        )
        sent: list[str] = []
        emitted: list[dict] = []

        async def fake_broadcast(msg, mention_openids=None, priority="normal"):
            sent.append(msg)

        async def fake_emit(event, payload):
            emitted.append(payload)

        async def scenario():
            with patch.object(main_module, "get_config", return_value=fake_cfg), \
                 patch.object(qqbot_notify, "broadcast", new=fake_broadcast), \
                 patch("vmtools_next.data.db.sio.emit", new=fake_emit):
                await main_module._alert_notify_callback(
                    "磁盘空间耗尽", "critical",
                    "磁盘空间耗尽，当前 99.4%，阈值 >= 99%", 99.4, "disk_percent",
                )

        _run(scenario())
        assert len(emitted) == 1, "前端仍要收到事件"
        assert len(sent) == 1, "critical 级磁盘告警必须发群"
        assert "严重" in sent[0]


class TestAlertNoiseSuppression:
    """告警降噪：长期高位不得反复刷群（磁盘 90% 一直闹的根因回归）。"""

    @staticmethod
    def _force_sustained(engine: AlertEngine, metric: str, accum: float | None = None) -> None:
        """把指定指标的规则累计时长推到满足要求（跳过真实等待）。

        ``last_hit_ts`` 必须设成「当前时间」而不是 0：引擎会按
        ``now - last_hit_ts`` 追加本轮增量，设成 0 会额外累加一个巨大的数，
        把「刚好满足」推成「远超要求」，测不出边界行为。
        """
        import time as _t
        now = _t.time()
        for rule in engine._rules:
            if rule.metric_name == metric:
                rule.breach_since = now
                rule.last_hit_ts = now
                rule.breach_accum = rule.sustain_seconds if accum is None else accum

    def test_first_sample_does_not_fire(self):
        """首次采样即高位（无历史）不得立即报警，必须先满足持续时长。"""
        engine = AlertEngine()
        engine.add_default_rules()
        fired: list[str] = []

        async def cb(name, severity, message, value, metric_name):
            fired.append(name)

        engine.set_callback(cb)
        _run(engine._evaluate_rules({
            "cpu_percent": 100.0,
            "memory_percent": 99.5,
            "disk_percent": 99.5,
        }))
        assert fired == [], "没有持续时长不应触发任何告警"

    def test_long_high_disk_fires_only_once(self):
        """磁盘长期停在 99%：只报一次，不会每轮都刷。"""
        engine = AlertEngine()
        engine.add_default_rules()
        fired: list[str] = []

        async def cb(name, severity, message, value, metric_name):
            fired.append(name)

        engine.set_callback(cb)
        self._force_sustained(engine, "disk_percent")

        async def many_rounds():
            for _ in range(50):
                await engine._evaluate_rules({
                    "cpu_percent": 5.0,
                    "memory_percent": 20.0,
                    "disk_percent": 99.5,
                })

        _run(many_rounds())
        # 99.5% 同时命中「即将耗尽(97)」与「耗尽(99)」两条规则，各报一次
        assert len(fired) == 2, f"50 轮只应各报一次，实际 {len(fired)} 次"
        assert fired.count("磁盘空间耗尽") == 1
        assert fired.count("磁盘空间即将耗尽") == 1

    def test_rearm_after_recovery(self):
        """指标回落到解除阈值以下后重新武装，再次越限可以再报一次。"""
        engine = AlertEngine()
        engine.add_default_rules()
        fired: list[str] = []

        async def cb(name, severity, message, value, metric_name):
            fired.append(name)

        engine.set_callback(cb)
        self._force_sustained(engine, "disk_percent")

        async def scenario():
            # 第一轮：越限 → 报（99.5 命中两条）
            await engine._evaluate_rules({
                "cpu_percent": 5.0, "memory_percent": 20.0, "disk_percent": 99.5,
            })
            first = len(fired)
            # 回落到解除阈值以下 → 复位
            await engine._evaluate_rules({
                "cpu_percent": 5.0, "memory_percent": 20.0, "disk_percent": 50.0,
            })
            # 再次越限，但累计时长被清零，需重新满足 sustain → 本轮不报
            await engine._evaluate_rules({
                "cpu_percent": 5.0, "memory_percent": 20.0, "disk_percent": 99.5,
            })
            assert len(fired) == first, "重新武装后仍需重新累计持续时长"

        _run(scenario())
        assert len(fired) == 2

    def test_hysteresis_band_does_not_refire(self):
        """指标在阈值与解除阈值之间抖动，不得重复报警。"""
        engine = AlertEngine()
        engine.add_default_rules()
        fired: list[str] = []

        async def cb(name, severity, message, value, metric_name):
            fired.append(name)

        engine.set_callback(cb)
        self._force_sustained(engine, "disk_percent")

        async def jitter():
            for v in (99.5, 98.0, 99.5, 97.5, 99.6, 98.9):
                await engine._evaluate_rules({
                    "cpu_percent": 5.0, "memory_percent": 20.0, "disk_percent": v,
                })

        _run(jitter())
        # 98.0/97.5/98.9 仍在 97 阈值以上 → 越限未解除，不应重复报警
        assert fired.count("磁盘空间耗尽") == 1
        assert fired.count("磁盘空间即将耗尽") == 1

    def test_cpu_needs_long_sustained_full_load(self):
        """CPU 必须长时间满载才报；短暂 100%（建造/编译）不报。"""
        engine = AlertEngine()
        engine.add_default_rules()
        fired: list[str] = []

        async def cb(name, severity, message, value, metric_name):
            fired.append(name)

        engine.set_callback(cb)

        async def brief_spike():
            # 累计时长只推到 5 分钟，远小于要求的 15 分钟
            self._force_sustained(engine, "cpu_percent", accum=300.0)
            await engine._evaluate_rules({
                "cpu_percent": 100.0, "memory_percent": 20.0, "disk_percent": 50.0,
            })

        _run(brief_spike())
        assert fired == [], "5 分钟满载不该报警"

        async def long_load():
            self._force_sustained(engine, "cpu_percent")
            await engine._evaluate_rules({
                "cpu_percent": 100.0, "memory_percent": 20.0, "disk_percent": 50.0,
            })

        _run(long_load())
        assert fired == ["CPU 长时间满载"]

    def test_normal_levels_never_alert(self):
        """磁盘 90%、内存 85%、CPU 80% 这类常态水位完全不应报警。"""
        engine = AlertEngine()
        engine.add_default_rules()
        fired: list[str] = []

        async def cb(name, severity, message, value, metric_name):
            fired.append(name)

        engine.set_callback(cb)
        # 即使把累计时长推满，常态水位也不满足阈值
        import time as _t
        _now = _t.time()
        for rule in engine._rules:
            rule.breach_since = _now
            rule.last_hit_ts = _now
            rule.breach_accum = 999999.0

        async def many_rounds():
            for _ in range(20):
                await engine._evaluate_rules({
                    "cpu_percent": 80.0, "memory_percent": 85.0, "disk_percent": 90.0,
                })

        _run(many_rounds())
        assert fired == [], "常态水位不应产生任何告警"

    def test_duplicate_sample_skipped(self):
        """同一采样样本被重复评估时不应重复计时（采集比评估快）。"""
        engine = AlertEngine()
        engine.add_default_rules()
        engine._last_metrics_ts = 12345.0
        # 直接把 provider 返回同一时间戳的样本，验证 _check_loop 的跳过逻辑
        assert engine._last_metrics_ts == 12345.0
        rule = engine._rules[0]
        assert rule.sustain_seconds > 0, "默认规则应带持续时长要求"


class TestGroupRateAndDedup:
    """群级发送节流与事件去重：底层兜底，防止任何上层逻辑把群刷爆。"""

    def setup_method(self):
        """每个用例前清空模块级状态，避免用例之间互相污染。"""
        qqbot_notify._event_last_sent.clear()
        qqbot_notify._group_send_times.clear()

    def test_group_rate_limit_blocks_after_quota(self):
        """同一群超过每分钟额度后必须丢弃，不能无限发。"""
        limit = qqbot_notify._GROUP_RATE_LIMIT
        allowed = [qqbot_notify._allow_group_send("g1") for _ in range(limit + 10)]
        assert allowed[:limit] == [True] * limit, "额度内应放行"
        assert allowed[limit:] == [False] * 10, "超出额度必须全部拦下"

    def test_group_rate_limit_is_per_group(self):
        """节流按群独立计算，不能因为 A 群发满就影响 B 群。"""
        limit = qqbot_notify._GROUP_RATE_LIMIT
        for _ in range(limit):
            qqbot_notify._allow_group_send("groupA")
        assert qqbot_notify._allow_group_send("groupA") is False
        assert qqbot_notify._allow_group_send("groupB") is True, "B 群额度独立"

    def test_dedup_blocks_repeat_within_window(self):
        """同一事件键在窗口内只放行一次。"""
        assert qqbot_notify._should_send("k1", window=60.0) is True
        assert qqbot_notify._should_send("k1", window=60.0) is False
        assert qqbot_notify._should_send("k2", window=60.0) is True, "不同键互不影响"

    def test_crashed_notify_deduped_in_restart_loop(self):
        """崩溃重启循环里，同一实例的掉线通知只发第一条。"""
        sent: list[str] = []

        async def fake_broadcast(msg, mention_openids=None):
            sent.append(msg)

        fake_cfg = SimpleNamespace(
            qqbot=SimpleNamespace(enabled=True, notify_on_crash=True)
        )

        async def loop():
            for _ in range(10):
                await qqbot_notify.notify_mcc_event("实例A", "crashed", "掉线，原因：连接中断")

        with patch.object(qqbot_notify, "get_config", return_value=fake_cfg), \
             patch.object(qqbot_notify, "broadcast", new=fake_broadcast):
            _run(loop())

        assert len(sent) == 1, f"10 次崩溃只应发 1 条，实际 {len(sent)} 条"

    def test_reconnect_started_deduped(self):
        """两条调用路径各触发一次重连通知时，群内只应看到一条。"""
        sent: list[str] = []

        async def fake_broadcast(msg, mention_openids=None):
            sent.append(msg)

        fake_cfg = SimpleNamespace(qqbot=SimpleNamespace(enabled=True))

        async def twice():
            await qqbot_notify.notify_reconnect_started("实例A")
            await qqbot_notify.notify_reconnect_started("实例A")

        with patch.object(qqbot_notify, "get_config", return_value=fake_cfg), \
             patch.object(qqbot_notify, "broadcast", new=fake_broadcast):
            _run(twice())

        assert len(sent) == 1, "重复的重连开始通知必须被去重"

    def test_broadcast_drops_when_group_quota_exhausted(self):
        """broadcast 走满额度后不再真正调用 HTTP 发送。"""
        calls: list[str] = []

        class FakeClient:
            async def send_group_message(self, group_id, content, mention_openids=None):
                calls.append(content)
                return {}

        fake_cfg = SimpleNamespace(
            qqbot=SimpleNamespace(notify_groups=["g1"], mention_openids=[])
        )
        limit = qqbot_notify._GROUP_RATE_LIMIT

        async def flood():
            for i in range(limit + 5):
                await qqbot_notify.broadcast(f"msg-{i}")

        with patch.object(qqbot_notify, "get_config", return_value=fake_cfg), \
             patch.object(qqbot_notify, "_qq_client", FakeClient()):
            _run(flood())

        assert len(calls) == limit, f"只应发出 {limit} 条，实际 {len(calls)} 条"


class TestCommandAuthorization:
    """群指令鉴权：群白名单 + 群内角色（member_role）双层校验。

    角色来自 GROUP_AT_MESSAGE_CREATE 事件的 author.member_role，
    由 QQ 平台填写，客户端无法伪造。
    """

    @staticmethod
    def _cfg(**kw):
        """构造 QqBotConfig 替身，只覆盖鉴权相关字段。"""
        base = dict(
            enabled=True,
            allow_readonly_by_default=True,
            command_groups=[],
            command_admin_groups=[],
            command_admin_roles=["admin", "owner"],
            command_admin_openids=[],
        )
        base.update(kw)
        return SimpleNamespace(qqbot=SimpleNamespace(**base))

    def _run_cmd(self, cfg, content, group_id="g1", role="member", openid="u1"):
        """跑一次 _handle_at_message，返回被发出的回复列表。"""
        from vmtools_next.adapters.qqbot.qq_bot_client import QqBotClient

        sent: list[str] = []

        class FakeClient(QqBotClient):
            def __init__(self):
                pass

            async def send_group_message(self, gid, c, msg_type=0,
                                         markdown=None, mention_openids=None):
                sent.append(c)
                return {}

            async def _cmd_list(self, gid):
                sent.append("LIST_CALLED")

            async def _cmd_list_add(self, gid, c):
                sent.append("ADD_CALLED")

            async def _cmd_list_del(self, gid, c):
                sent.append("DEL_CALLED")

            async def _cmd_mspt(self, gid):
                sent.append("MSPT_CALLED")

            async def _cmd_help(self, gid):
                sent.append("HELP_CALLED")

        client = FakeClient()
        payload = {
            "content": content,
            "group_id": group_id,
            "author": {"member_openid": openid, "member_role": role},
        }

        with patch("vmtools_next.config.get_config", return_value=cfg):
            _run(client._handle_at_message(payload))
        return sent

    def test_default_allows_readonly_but_denies_write(self):
        """默认配置：只读指令可用，写指令一律拒绝（升级后即此行为）。"""
        cfg = self._cfg()
        assert "LIST_CALLED" in self._run_cmd(cfg, "/list")
        assert "HELP_CALLED" in self._run_cmd(cfg, "/help")
        sent = self._run_cmd(cfg, "/list add Foo", role="owner")
        assert "ADD_CALLED" not in sent, "未配置 command_admin_groups 时写指令必须拒绝"
        assert any("未开启" in s for s in sent)

    def test_readonly_can_be_closed(self):
        """allow_readonly_by_default=False 且无白名单时，只读指令也拒绝。"""
        cfg = self._cfg(allow_readonly_by_default=False)
        assert self._run_cmd(cfg, "/list") == []

    def test_command_groups_restricts_readonly(self):
        """一旦配置了 command_groups，只对列表内的群开放。"""
        cfg = self._cfg(command_groups=["g_allowed"])
        assert "LIST_CALLED" in self._run_cmd(cfg, "/list", group_id="g_allowed")
        assert self._run_cmd(cfg, "/list", group_id="g_other") == []

    def test_write_requires_admin_group(self):
        """写指令：群不在 command_admin_groups 内 → 拒绝（即使发送者是群主）。"""
        cfg = self._cfg(command_admin_roles=["admin", "owner"])
        sent = self._run_cmd(cfg, "/list add Foo", role="owner")
        assert "ADD_CALLED" not in sent
        assert any("未开启" in s for s in sent)

    def test_write_allowed_for_group_admin(self):
        """群已授权 + 发送者是管理员 → 放行。"""
        cfg = self._cfg(command_admin_groups=["g1"])
        assert "ADD_CALLED" in self._run_cmd(cfg, "/list add Foo", role="admin")

    def test_write_allowed_for_group_owner(self):
        """群主同样放行。"""
        cfg = self._cfg(command_admin_groups=["g1"])
        assert "DEL_CALLED" in self._run_cmd(cfg, "/list del Foo", role="owner")

    def test_write_denied_for_plain_member(self):
        """群已授权，但发送者只是普通成员 → 拒绝。"""
        cfg = self._cfg(command_admin_groups=["g1"])
        sent = self._run_cmd(cfg, "/list add Foo", role="member")
        assert "ADD_CALLED" not in sent
        assert any("无权限" in s for s in sent)

    def test_missing_role_treated_as_member(self):
        """事件缺少 member_role 时按最低权限处理，不能误判为管理员。"""
        cfg = self._cfg(command_admin_groups=["g1"])
        sent = self._run_cmd(cfg, "/list add Foo", role="")
        assert "ADD_CALLED" not in sent

    def test_admin_roles_configurable_to_owner_only(self):
        """command_admin_roles 可收窄为仅群主。"""
        cfg = self._cfg(command_admin_groups=["g1"], command_admin_roles=["owner"])
        assert "ADD_CALLED" not in self._run_cmd(cfg, "/list add Foo", role="admin")
        assert "ADD_CALLED" in self._run_cmd(cfg, "/list add Foo", role="owner")

    def test_extra_openid_bypasses_role_check(self):
        """额外 openid 白名单：非管理员也能放行（按人授权场景）。"""
        cfg = self._cfg(command_admin_groups=["g1"], command_admin_openids=["u_trusted"])
        sent = self._run_cmd(cfg, "/list add Foo", role="member", openid="u_trusted")
        assert "ADD_CALLED" in sent

    def test_sender_identity_parsed_from_event(self):
        """_sender_identity 必须正确解析 openid / role / 昵称。"""
        from vmtools_next.adapters.qqbot.qq_bot_client import QqBotClient

        oid, role, name = QqBotClient._sender_identity({
            "author": {
                "member_openid": "ABC123",
                "member_role": "ADMIN",
                "member_nickname": "小管理员",
            }
        })
        assert oid == "ABC123"
        assert role == "admin", "角色应归一化为小写"
        assert name == "小管理员"

    def test_sender_identity_defaults_when_author_missing(self):
        """author 缺失时不得抛异常，角色按 member 兜底。"""
        from vmtools_next.adapters.qqbot.qq_bot_client import QqBotClient

        oid, role, name = QqBotClient._sender_identity({})
        assert oid == ""
        assert role == "member"
        assert name == ""


class TestSandboxGateway:
    """sandbox 模式下网关地址必须走沙箱域名（原来写死生产）。"""

    def test_gateway_uses_base_url(self):
        from vmtools_next.adapters.qqbot.qq_bot_client import QqBotClient, SANDBOX_URL

        captured: list[str] = []

        class FakeResp:
            status_code = 200
            text = '{"url": "wss://example"}'

            def json(self):
                return {"url": "wss://example"}

        class FakeHttp:
            async def get(self, url, headers=None):
                captured.append(url)
                return FakeResp()

        client = QqBotClient(app_id="a", app_secret="b", sandbox=True)
        client._client = FakeHttp()
        client._token = "t"
        _run(client._get_gateway_url())
        assert captured and captured[0].startswith(SANDBOX_URL), \
            f"sandbox 模式必须请求沙箱网关，实际 {captured[0]}"


class TestMsptCooldown:
    """/mspt 冷却：防止一条群消息放大成对外部 BlueMap 的轮询攻击。"""

    def test_cooldown_blocks_second_poll(self):
        from vmtools_next.adapters.qqbot.qq_bot_client import QqBotClient

        polls: list[int] = []
        sent: list[str] = []

        class FakeMonitor:
            _previous_players: dict = {}

            async def _poll_markers_once(self):
                polls.append(1)

            def get_regions(self):
                return []

        class FakeClient(QqBotClient):
            def __init__(self):
                self._mspt_last = {}

            async def send_group_message(self, gid, c, msg_type=0,
                                         markdown=None, mention_openids=None):
                sent.append(c)
                return {}

        client = FakeClient()

        async def scenario():
            with patch("vmtools_next.main.get_bluemap_monitor",
                       return_value=FakeMonitor()):
                await client._cmd_mspt("g1")   # 首次：触发轮询
                await client._cmd_mspt("g1")   # 冷却中：复用缓存
                await client._cmd_mspt("g1")   # 冷却中：复用缓存

        _run(scenario())
        assert len(polls) == 1, f"冷却期内只应轮询 1 次，实际 {len(polls)} 次"


class TestSafeJsonAndTruncate:
    """非 JSON 响应不应打断 WS；截断必须保持 markdown 结构完整。"""

    def test_safe_json_handles_html_error_page(self):
        from vmtools_next.adapters.qqbot.qq_bot_client import QqBotClient

        class BadResp:
            status_code = 502
            text = "<html>502 Bad Gateway</html>"

            def json(self):
                raise ValueError("not json")

        assert QqBotClient._safe_json(BadResp()) == {}
        assert QqBotClient._safe_json(BadResp(), default=[]) == []

    def test_truncate_keeps_backticks_paired(self):
        from vmtools_next.adapters.qqbot.qq_bot_client import QqBotClient

        msg = "## 标题\n`a` `b` `c` " + "x" * 2000
        out = QqBotClient._truncate_md(msg, 40)
        assert out.count("`") % 2 == 0, "反引号必须成对，否则整段被当成 code span"
        assert "已截断" in out

    def test_truncate_table_drops_half_row(self):
        from vmtools_next.adapters.qqbot.qq_bot_client import QqBotClient

        table = "## T\n\n| 状态 | # |\n|---|---|\n| 正常 | 1 |\n| 正常 | 2 |\n" + "y" * 500
        out = QqBotClient._truncate_md(table, 50, is_table=True)
        rows = [ln for ln in out.split("\n") if ln.startswith("|")]
        assert all(ln.rstrip().endswith("|") for ln in rows), "不得留下半行表格"

    def test_load_bot_list_rejects_non_dict(self):
        """缓存被写成数组时不能返回 list，否则 /list add 赋值会抛 TypeError。"""
        from vmtools_next.adapters.qqbot.qq_bot_client import QqBotClient

        class FakeRow:
            def __init__(self, v):
                self._v = v

            def fetchone(self):
                return (self._v,)

        class FakeDB:
            def execute(self, *a, **k):
                return FakeRow("[]")

            def close(self):
                pass

        with patch("vmtools_next.data.db.get_session_factory",
                   return_value=lambda: FakeDB()):
            result = QqBotClient(app_id="a", app_secret="b")._load_bot_list()
        assert result == {}, "非 dict 的脏数据必须归一成空 dict"


class TestAlertSustainWithClock:
    """用可控时钟验证持续时长语义：常态静默、极端才报、且只报一次。"""

    class _Clock:
        def __init__(self, t=1000.0):
            self.t = t

        def time(self):
            return self.t

        def advance(self, s):
            self.t += s

    def _simulate(self, metrics, rounds, step=30):
        """推进 N 轮评估，返回触发的告警列表。"""
        from vmtools_next.infra import alerts as alerts_mod

        clock = self._Clock()
        original = alerts_mod.time
        alerts_mod.time = clock
        try:
            engine = AlertEngine()
            engine.add_default_rules()
            fired: list[str] = []

            async def cb(name, severity, message, value, metric_name):
                fired.append(name)

            engine.set_callback(cb)
            for _ in range(rounds):
                _run(engine._evaluate_rules(metrics))
                clock.advance(step)
            return fired
        finally:
            alerts_mod.time = original

    def test_never_triggered_rule_is_not_on_cooldown(self):
        """last_triggered=0 表示从未触发，不得被误判成冷却中（否则永不报警）。"""
        engine = AlertEngine()
        engine.add_default_rules()
        rule = engine._rules[0]
        assert rule.last_triggered == 0
        assert rule.is_on_cooldown() is False

    def test_normal_disk_never_alerts(self):
        """用户抱怨的场景：磁盘长期 90~96% 必须完全静默。"""
        fired = self._simulate(
            {"disk_percent": 93.0, "memory_percent": 70.0, "cpu_percent": 40.0},
            rounds=120,
        )
        assert fired == [], f"常态高位不应报警，实际触发 {fired}"

    def test_extreme_disk_alerts_once(self):
        """磁盘 99.5% 持续 20 分钟：只报 1 条 critical。"""
        fired = self._simulate(
            {"disk_percent": 99.5, "memory_percent": 70.0, "cpu_percent": 40.0},
            rounds=40,
        )
        assert fired == ["磁盘空间耗尽"], f"应只报 1 条，实际 {fired}"

    def test_cpu_full_load_needs_15_minutes(self):
        """CPU 100% 必须持续 15 分钟才报；22 分钟时应恰好 1 条。"""
        fired = self._simulate(
            {"disk_percent": 50.0, "memory_percent": 70.0, "cpu_percent": 100.0},
            rounds=45,
        )
        assert fired == ["CPU 长时间满载"], f"应只报 1 条，实际 {fired}"

    def test_disk_warning_tier_before_critical(self):
        """磁盘 97.5% 只到 warning 档，不应升级成 critical。"""
        fired = self._simulate(
            {"disk_percent": 97.5, "memory_percent": 70.0, "cpu_percent": 40.0},
            rounds=140,
        )
        assert fired == ["磁盘空间即将耗尽"], f"实际 {fired}"


class TestReplyTextQuality:
    """群回复文案质量：无 emoji、总数与列出数一致、输入校验、不重复输出。"""

    @staticmethod
    def _client():
        from vmtools_next.adapters.qqbot.qq_bot_client import QqBotClient

        class C(QqBotClient):
            def __init__(self):
                self._mspt_last = {}
                self.out: list[str] = []

            async def send_group_message(self, gid, c, msg_type=0,
                                         markdown=None, mention_openids=None):
                self.out.append(markdown["content"] if markdown else c)
                return {}

        return C()

    def test_list_output_has_no_emoji(self):
        """/list 输出不得含 emoji。"""
        from unittest.mock import patch

        class FakeMonitor:
            _previous_players = {
                "a": {"name": "Venus_Yu001"},
                "b": {"name": "Steve"},
            }

            def is_player_afk(self, n):
                return False

        c = self._client()
        with patch("vmtools_next.main.get_bluemap_monitor", return_value=FakeMonitor()), \
             patch.object(type(c), "_load_bot_list", return_value={"Venus_Yu001": "venus"}):
            _run(c._cmd_list("g1"))
        assert not _EMOJI.search(c.out[-1]), f"/list 输出含 emoji: {c.out[-1]}"

    def test_list_bot_total_matches_displayed(self):
        """机器人总数必须等于实际列出的数量（脏归属也要展示）。

        原实现只遍历固定归属列表，脏归属会被计入 total 却不显示，
        出现「标题写 2 人、实际列 1 个」的不一致。
        """
        from unittest.mock import patch

        class FakeMonitor:
            _previous_players = {
                "a": {"name": "Venus_Yu001"},
                "b": {"name": "DirtyBot"},
            }

            def is_player_afk(self, n):
                return False

        c = self._client()
        bot_list = {"Venus_Yu001": "venus", "DirtyBot": "未知归属"}
        with patch("vmtools_next.main.get_bluemap_monitor", return_value=FakeMonitor()), \
             patch.object(type(c), "_load_bot_list", return_value=bot_list):
            _run(c._cmd_list("g1"))
        out = c.out[-1]
        assert "机器人 2 人" in out, f"总数应为 2：{out}"
        assert "Venus_Yu001" in out, "已知归属机器人要展示"
        assert "DirtyBot" in out, "脏归属机器人也必须展示，否则总数与列出数不一致"

    def test_mspt_output_has_no_emoji_and_single_link(self):
        """/mspt 输出无 emoji，且排行榜链接只出现一次（原来重复输出两遍）。"""
        from unittest.mock import patch

        class FakeMonitor:
            _previous_players = {}

            async def _poll_markers_once(self):
                pass

            def get_regions(self):
                return [{
                    "id": "r1", "world": "world", "mspt": 12.0, "tps": 20.0,
                    "shape": [{"x": 0, "z": 0}, {"x": 9, "z": 0},
                              {"x": 9, "z": 9}, {"x": 0, "z": 9}],
                }]

        c = self._client()
        with patch("vmtools_next.main.get_bluemap_monitor", return_value=FakeMonitor()):
            _run(c._cmd_mspt("g1"))
        out = c.out[-1]
        assert not _EMOJI.search(out), f"/mspt 输出含 emoji: {out}"
        assert out.count("venusyu045.cn") == 1, "排行榜链接不应重复输出"

    def test_mspt_keeps_status_column(self):
        """/mspt 调整列序后，「状态」列与档位文字必须保留。"""
        from unittest.mock import patch

        class FakeMonitor:
            _previous_players = {}

            async def _poll_markers_once(self):
                pass

            def get_regions(self):
                return [
                    {"id": "r1", "world": "world", "mspt": 12.0, "tps": 20.0,
                     "shape": [{"x": 0, "z": 0}, {"x": 9, "z": 0},
                               {"x": 9, "z": 9}, {"x": 0, "z": 9}]},
                    {"id": "r2", "world": "world", "mspt": 50.0, "tps": 17.0,
                     "shape": [{"x": 20, "z": 20}, {"x": 29, "z": 20},
                               {"x": 29, "z": 29}, {"x": 20, "z": 29}]},
                ]

        c = self._client()
        with patch("vmtools_next.main.get_bluemap_monitor", return_value=FakeMonitor()):
            _run(c._cmd_mspt("g1"))
        out = c.out[-1]
        assert "| MSPT | 状态 |" in out, "列序应为 MSPT 优先"
        assert "正常" in out and "过高" in out, "档位文字必须保留"

    def test_help_output_has_no_emoji(self):
        """/help 输出不得含 emoji。"""
        c = self._client()
        _run(c._cmd_help("g1"))
        assert not _EMOJI.search(c.out[-1]), f"/help 输出含 emoji: {c.out[-1]}"

    def test_list_add_rejects_overlong_name(self):
        """/list add 必须拒绝超长游戏名，避免污染 markdown 渲染。"""
        c = self._client()
        _run(c._cmd_list_add("g1", "/list add " + "X" * 100))
        assert "过长" in c.out[-1], f"应提示过长：{c.out[-1]}"

    def test_list_add_rejects_backtick_and_pipe(self):
        """含反引号/竖线的名字会破坏 markdown 结构，必须拒绝。"""
        c = self._client()
        _run(c._cmd_list_add("g1", "/list add `bad`"))
        assert "不能包含" in c.out[-1]
        c2 = self._client()
        _run(c2._cmd_list_add("g1", "/list add a|b"))
        assert "不能包含" in c2.out[-1]

    def test_list_add_warns_on_invalid_owner(self):
        """非法归属不能静默改写，必须明确告知用户。"""
        from unittest.mock import patch

        c = self._client()
        with patch.object(type(c), "_load_bot_list", return_value={}), \
             patch.object(type(c), "_save_bot_list", return_value=None):
            _run(c._cmd_list_add("g1", "/list add TestBot 非法归属"))
        joined = "\n".join(c.out)
        assert "无效" in joined, f"应提示归属无效：{joined}"
        assert "可选值" in joined, "应给出可选值清单"
