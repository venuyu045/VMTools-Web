"""地图画已放置方块模拟器（模块5 e：Canvas 2D 增量刷新验证）。

直接写 `map_art_block_states`（placed=1 / actual_block=expected_block）来模拟
建造推进；随后前端轮询 `GET /api/build/map-art/tasks/{id}/blocks/placed?since=`
会拿到增量、`version` 单调递增、Canvas 像素随之变化。

用法：
  python scripts/e2e/mapart_placed_sim.py --task 1c67b5fd3380 --count 40        # 再放置 40 块
  python scripts/e2e/mapart_placed_sim.py --task 1c67b5fd3380 --count 40 --interval 0.5 --steps 5  # 分 5 批
  python scripts/e2e/mapart_placed_sim.py --task 1c67b5fd3380 --reset           # 全部清零
  python scripts/e2e/mapart_placed_sim.py --task 1c67b5fd3380 --progress        # 打印 progress
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


def place_batch(task_id: str, count: int) -> int:
    s = common.session()
    try:
        from vmtools_next.data.models.build_map_art import MapArtBlockState

        rows = (s.query(MapArtBlockState)
                .filter(MapArtBlockState.task_id == task_id, MapArtBlockState.placed.is_(False))
                .order_by(MapArtBlockState.id)
                .limit(count).all())
        for r in rows:
            r.placed = True
            r.actual_block = r.expected_block
            r.placed_by_bot = "mf-001"
            r.placed_at = __import__("datetime").datetime.utcnow()
        s.commit()
        return len(rows)
    finally:
        s.close()


def reset(task_id: str) -> int:
    s = common.session()
    try:
        from vmtools_next.data.models.build_map_art import MapArtBlockState, MapArtTask

        n = (s.query(MapArtBlockState)
             .filter(MapArtBlockState.task_id == task_id, MapArtBlockState.placed.is_(True))
             .update({MapArtBlockState.placed: False, MapArtBlockState.actual_block: "",
                      MapArtBlockState.placed_by_bot: ""}, synchronize_session=False))
        # 同步清零任务聚合字段，保证详情页头部与 Canvas 一致
        t = s.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
        if t:
            t.placed_blocks = 0
        s.commit()
        return int(n or 0)
    finally:
        s.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    ap.add_argument("--count", type=int, default=40)
    ap.add_argument("--steps", type=int, default=1)
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--progress", action="store_true")
    args = ap.parse_args()

    tok = common.login()
    if args.reset:
        n = reset(args.task)
        print(f"[reset] 清零 {n} 块")
    if args.progress:
        pr = common.get(f"/api/build/map-art/tasks/{args.task}/progress", tok)
        print("[progress]", common.pj({k: pr.get(k) for k in ("status", "placed", "total", "percent", "version")}))
        return
    if args.reset:
        # reset only
        pr = common.get(f"/api/build/map-art/tasks/{args.task}/progress", tok)
        print("[progress]", common.pj({k: pr.get(k) for k in ("status", "placed", "total", "version")}))
        return

    for i in range(args.steps):
        n = place_batch(args.task, args.count)
        pr = common.get(f"/api/build/map-art/tasks/{args.task}/progress", tok)
        bp = common.get(f"/api/build/map-art/tasks/{args.task}/blocks/placed", tok)
        print(f"[step {i + 1}/{args.steps}] +{n} 块 | progress placed={pr.get('placed')}/{pr.get('total')} "
              f"version={pr.get('version')} | blocks/placed version={bp.get('version')} delta={len(bp.get('blocks') or [])}")
        if i < args.steps - 1:
            time.sleep(args.interval)


if __name__ == "__main__":
    main()
