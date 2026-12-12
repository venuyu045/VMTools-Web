"""维护状态机模拟器（模块5 断线/维护 E2E）。

覆盖契约第六节「模拟断线进入 SUSPECTED → 备用验证失败 → MAINTENANCE 落盘暂停
（PAUSED_BY_MAINTENANCE） → 探活恢复 → 自动续建」。

设计：状态机状态落 DB（dispatch_server_status 单例），本脚本以**独立进程**直接
调用应用代码 report_connection_failure() 驱动「连续失败→SUSPECTED」；而「SUSPECTED
→MAINTENANCE / MAINTENANCE→RUNNING」通过 **真实 HTTP `POST /api/dispatch/server/probe`**
（在服务端进程内执行、会 emit server_status_update 到前端）驱动，ping 层由
`fake_mc_status_server.py` 是否在监听决定（目标 127.0.0.1:25566）。

子命令：
  state                                打印当前 dispatch_server_status
  prepare-target [--port 25566]        把 mcc_instances 目标指向假服 & 探活配置归位
  fail -n 3 [--bot mf-001]             连续失败上报 n 次（→SUSPECTED）
  probe                                触发一次真实探活（服务端进程执行 + emit）
  set-running --task <id>              把某地图画任务置 running（供维护暂停）
  set-paused-user --task <id>          置 paused + PAUSED_BY_USER（验证恢复时不被动）
  tasks                                打印所有地图画任务状态/pause_reason
  reset                                恢复 RUNNING / 失败计数清零
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


def _machine():
    from vmtools_next.core.maintenance_state import get_maintenance_state

    return get_maintenance_state()


def cmd_state(_args):
    print(common.pj(common.server_status()))


def cmd_tasks(_args):
    s = common.session()
    try:
        from vmtools_next.data.models.build_map_art import MapArtTask

        for t in s.query(MapArtTask).order_by(MapArtTask.created_at).all():
            print(f"{t.task_id}  status={t.status:<10} pause_reason={t.pause_reason or '-':<24} "
                  f"placed={t.placed_blocks}/{t.total_blocks}  name={t.name}")
    finally:
        s.close()


def cmd_prepare_target(args):
    # 1) 把两台 mineflayer 实例都指向 127.0.0.1:<port>，保证 _probe_target 命中假服
    s = common.session()
    try:
        from vmtools_next.data.models.mcc_remote import MccInstanceModel

        rows = s.query(MccInstanceModel).filter(MccInstanceModel.deleted_at.is_(None)).all()
        for r in rows:
            r.mc_server_host = "127.0.0.1"
            r.mc_server_port = int(args.port)
        s.commit()
        print(f"[prepare] 已更新 {len(rows)} 个实例 -> 127.0.0.1:{args.port}")
    finally:
        s.close()
    # 2) 探活配置：probe_bot_id 清空（登录层按端口可达判定，实现 RUNNING/MAINTENANCE 双向），阈值 3，间隔短
    tok = common.login()
    data = common.put("/api/dispatch/server/config", tok, {
        "failure_threshold": 3, "probe_interval_s": 30, "probe_bot_id": "",
    })
    print("[prepare] server config ->", common.pj(data))


def cmd_fail(args):
    m = _machine()
    last = {}
    for i in range(args.n):
        last = m.report_connection_failure(bot_id=args.bot, detail="E2E 模拟连续连接失败")
        print(f"[fail {i + 1}/{args.n}] consecutive_failures={last.get('consecutive_failures')} "
              f"state={last.get('state')} last_probe_result={last.get('last_probe_result')}")
    print("[fail] final:", common.server_status().get("state"))


def cmd_probe(_args):
    tok = common.login()
    data = common.post("/api/dispatch/server/probe", tok, {})
    print("[probe] state=", data.get("state"), "last_probe_result=", data.get("last_probe_result"),
          "consecutive_failures=", data.get("consecutive_failures"))


def _set_task(task_id: str, status: str, pause_reason):
    s = common.session()
    try:
        from vmtools_next.data.models.build_map_art import MapArtTask

        t = s.query(MapArtTask).filter(MapArtTask.task_id == task_id).first()
        if not t:
            raise SystemExit(f"任务不存在: {task_id}")
        t.status = status
        t.pause_reason = pause_reason
        s.commit()
        print(f"[task] {task_id} -> status={status} pause_reason={pause_reason}")
    finally:
        s.close()


def cmd_set_running(args):
    _set_task(args.task, "running", None)


def cmd_set_paused_user(args):
    _set_task(args.task, "paused", "PAUSED_BY_USER")


def cmd_reset(_args):
    s = common.session()
    try:
        from vmtools_next.data.models.dispatch import DispatchServerStatus

        row = s.query(DispatchServerStatus).filter(DispatchServerStatus.id == 1).first()
        if row:
            row.state = "RUNNING"
            row.consecutive_failures = 0
            row.next_probe_at = None
            row.last_probe_result = ""
        s.commit()
        print("[reset] server_status -> RUNNING, failures=0")
    finally:
        s.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="维护状态机 E2E 模拟器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state").set_defaults(func=cmd_state)
    sub.add_parser("tasks").set_defaults(func=cmd_tasks)
    p = sub.add_parser("prepare-target"); p.add_argument("--port", type=int, default=25566); p.set_defaults(func=cmd_prepare_target)
    p = sub.add_parser("fail"); p.add_argument("-n", type=int, default=3); p.add_argument("--bot", default="mf-001"); p.set_defaults(func=cmd_fail)
    sub.add_parser("probe").set_defaults(func=cmd_probe)
    p = sub.add_parser("set-running"); p.add_argument("--task", required=True); p.set_defaults(func=cmd_set_running)
    p = sub.add_parser("set-paused-user"); p.add_argument("--task", required=True); p.set_defaults(func=cmd_set_paused_user)
    sub.add_parser("reset").set_defaults(func=cmd_reset)
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
