"""暂存指令确认 + 补货配置热加载 单元测试（2026-12-13）。

背景（生产现场证据）：真实芒果服暂存命令为 ``/esethome dth``（单数），复数
``/esethomes dth`` 会返回 "Unknown or incomplete command"；而 mineflayer 的
``bot.chat`` 已成功把包发出，``send_chat`` 只回 ``success:true``，导致「位置从未真正
保存」被静默吞掉，补货后 ``/ehomes dth`` 传回旧点。

修复：
  1) 新增 ``send_command_checked``（Node 监听回显 / Python 客户端封装），识别未知命令；
  2) BotRuntime / 桥接层「暂存位置」改用 ``_send_save_checked``，失败即中止补货、不传仓库；
  3) 补货前 ``_refresh_supply_cfg`` 从 DB 热加载任务级配置，运行中改指令即时生效；
  4) 默认暂存指令纠正为单数 ``/esethome dth``。

本测试用 FakeAgent（无真实服务器/Node）。
"""
import sys
from pathlib import Path

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
import _stub_env
_stub_env.install()

import pytest

from fake_agent import FakeAgent
from vmtools_next.core.map_art.runtime import BotRuntime
from vmtools_next.core.map_art.settings import MapArtSettings


def _make_runtime(**kw):
    client = kw.pop("client", None) or FakeAgent("b", held="white_wool")
    rt = BotRuntime(
        bot_id="b", bot_name="B", task_id=kw.pop("task_id", "t-save"),
        block_matrix={}, origin_x=0, origin_y=64, origin_z=0,
        mcp=client, settings=MapArtSettings.load(),
        **kw,
    )
    return rt, client


@pytest.mark.asyncio
async def test_send_save_checked_detects_unknown_command():
    """客户端回显校验报告未知命令 → 返回 False（不再静默当真）。"""
    rt, client = _make_runtime()

    async def _bad(cmd, window_ms=800):
        return {"success": False, "error": "unknown_command",
                "reply": "Unknown or incomplete command. ... esethomes dth <--[HERE]"}

    client.send_command_checked = _bad
    ok = await rt._send_save_checked("/esethomes dth")
    assert ok is False


@pytest.mark.asyncio
async def test_send_save_checked_success():
    rt, client = _make_runtime()

    async def _ok(cmd, window_ms=800):
        return {"success": True}

    client.send_command_checked = _ok
    assert await rt._send_save_checked("/esethome dth") is True


@pytest.mark.asyncio
async def test_send_save_checked_falls_back_to_plain_send_chat():
    """客户端不支持回显校验（如 MCC）时退化为 send_chat，保持向后兼容。"""
    rt, client = _make_runtime()
    # FakeAgent 无 send_command_checked → getattr 返回 None → 走 send_chat
    assert not hasattr(client, "send_command_checked")
    assert await rt._send_save_checked("/esethome dth") is True
    assert "/esethome dth" in client.chats


@pytest.mark.asyncio
async def test_refresh_supply_cfg_hot_reloads_from_store():
    """补货前热加载：DB 中改过的暂存指令应覆盖运行期缓存的旧值。"""
    rt, _client = _make_runtime(
        supply_config={"go": "/ehomes mdssj", "save": "/esethomes dth",
                       "return": "/ehomes dth", "return_fixed": "/ehomes mapart"})
    assert rt._supply_cfg["save"] == "/esethomes dth"

    rt.store.load_supply_config_only = lambda: {
        "go": "/ehomes mdssj", "save": "/esethome dth",
        "return": "/ehomes dth", "return_fixed": "/ehomes mapart",
    }
    rt._supply_reload_ts = 0.0
    await rt._refresh_supply_cfg()
    assert rt._supply_cfg["save"] == "/esethome dth", "应热加载为单数 /esethome"


@pytest.mark.asyncio
async def test_full_restock_aborts_when_save_fails_no_warehouse_teleport():
    """暂存失败 → 全量补货直接放弃，绝不发送前往仓库指令（避免丢失建造点）。"""
    rt, client = _make_runtime()
    # 用缺料触发（背包无 black_concrete），并预置区域需求 + 潜影盒坐标
    rt._region_materials = {"black_concrete": 64}
    rt._supply_boxes = {"black_concrete": [(1, 1, 1)]}
    rt._last_restock_at = 0.0

    async def _dim_ok(reason=""):
        return True

    rt._ensure_build_dimension_before_restock = _dim_ok

    async def _bad(cmd, window_ms=800):
        return {"success": False, "error": "unknown_command", "reply": "Unknown command"}

    client.send_command_checked = _bad

    ok = await rt._do_full_restock("black_concrete")
    assert ok is False
    assert "/ehomes mdssj" not in client.chats, f"暂存失败后不应传送仓库，实际 chats={client.chats}"
    assert rt.progress.state == "placing"
