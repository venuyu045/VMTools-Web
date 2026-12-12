"""Bot 状态/背包模拟器（模块5 g：Bot 区域/背包/状态监测刷新）。

通过内部写入入口 `POST /api/dispatch/bots/{bot_id}/status` 落快照并 emit
`bot_status_update`，前端 Bot 卡片（区域标签 / 血量 / 饱食 / 背包）实时刷新。

用法：
  # 单次写入（区域=建造区、血16/饱食14、背包若干）
  python scripts/e2e/bot_status_sim.py --bot mf-001 --region build --health 16 --food 14

  # 持续写入 n 次、每 interval 秒（用于观察实时刷新）
  python scripts/e2e/bot_status_sim.py --bot mf-001 --loop 10 --interval 1
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

DEFAULT_INV = [
    {"item": "minecraft:white_wool", "count": 64},
    {"item": "minecraft:stone", "count": 32},
    {"item": "minecraft:cooked_beef", "count": 16},
    {"item": "minecraft:iron_pickaxe", "count": 1},
]


def push(tok: str, bot: str, *, region: str, health: float, food: int,
         pos: dict, action: str, inventory: list) -> dict:
    body = {
        "connected": True,
        "health": health,
        "food": food,
        "position": pos,
        "dimension": "minecraft:overworld",
        "region_label": region,
        "action": action,
        "inventory": inventory,
    }
    return common.post(f"/api/dispatch/bots/{bot}/status", tok, body)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bot", default="mf-001")
    ap.add_argument("--region", default="build", choices=["build", "supply", "spawn", "unknown"])
    ap.add_argument("--health", type=float, default=16.0)
    ap.add_argument("--food", type=int, default=14)
    ap.add_argument("--x", type=float, default=100.0)
    ap.add_argument("--y", type=float, default=96.0)
    ap.add_argument("--z", type=float, default=320.0)
    ap.add_argument("--action", default="building")
    ap.add_argument("--loop", type=int, default=1)
    ap.add_argument("--interval", type=float, default=1.0)
    args = ap.parse_args()

    tok = common.login()
    import time

    pos = {"x": args.x, "y": args.y, "z": args.z}
    for i in range(args.loop):
        # 轻微抖动，观察 UI 数值/坐标是否实时跟随
        p = {"x": args.x + i, "y": args.y, "z": args.z + i}
        res = push(tok, args.bot, region=args.region, health=args.health,
                   food=args.food, pos=p, action=args.action, inventory=DEFAULT_INV)
        print(f"[{i + 1}/{args.loop}] {args.bot} online={res.get('online')} "
              f"region={res.get('region_label')} health={res.get('health')} food={res.get('food')}")
        if i < args.loop - 1:
            time.sleep(args.interval)


if __name__ == "__main__":
    main()
