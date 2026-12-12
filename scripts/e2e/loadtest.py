"""调度中心 模块5 系统压测（大图 2D 增量 / 高频状态背包推送 / 多 Bot 同时掉线维护）。

测量目标（契约第六节 5）：无内存泄漏 / 竞态 / 重复重启 / 帧率骤降。

用法（先确保后端在 18080 运行）：
  VMT_SERVER__SECRET_KEY=$(openssl rand -hex 32) VMT_ENV=dev PYTHONPATH=backend/src \
  backend/.venv/bin/python scripts/e2e/loadtest.py all
或单项： big2d | statusflood | multidrop

指标：进程 RSS（前/后/峰值，读 /proc），请求耗时/吞吐，响应字节，异常计数。
结果写 docs/dev/截图-调度中心-2026-12-11/loadtest_report.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "docs" / "dev" / "截图-调度中心-2026-12-11" / "loadtest_report.json"
BIG_TASK = "loadtest-big-50k"
BIG_W, BIG_H = 250, 200   # 50000 块


# ── 进程 RSS ──
def _pid_listening(port: int) -> int | None:
    """按监听端口精确定位服务进程（遍历 /proc/net/tcp{,6} LISTEN inode → /proc/*/fd）。"""
    hexport = f"{port:04X}"
    inodes = set()
    for f in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            for line in Path(f).read_text().splitlines()[1:]:
                parts = line.split()
                if len(parts) < 10:
                    continue
                local, state = parts[1], parts[3]
                try:
                    _ip, p = local.split(":")
                except ValueError:
                    continue
                if p.upper() == hexport and state == "0A":
                    inodes.add(parts[9])
        except Exception:
            continue
    if not inodes:
        return None
    targets = {f"socket:[{i}]" for i in inodes}
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            for fd in (p / "fd").iterdir():
                try:
                    if os.readlink(fd) in targets:
                        return int(p.name)
                except Exception:
                    pass
        except Exception:
            pass
    return None


def _descendants(pid: int) -> list[int]:
    """返回 pid 及其所有后代进程（读 /proc/*/status PPid 建树）。"""
    children: dict[int, list[int]] = {}
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            ppid = None
            for line in (p / "status").read_text().splitlines():
                if line.startswith("PPid:"):
                    ppid = int(line.split()[1]); break
            if ppid is not None:
                children.setdefault(ppid, []).append(int(p.name))
        except Exception:
            continue
    out, stack = [], [pid]
    while stack:
        cur = stack.pop()
        out.append(cur)
        stack.extend(children.get(cur, []))
    return out


def _server_pid() -> int | None:
    port = 18080
    try:
        from urllib.parse import urlparse
        port = int(urlparse(common.BASE_URL).port or 18080)
    except Exception:
        pass
    hit = _pid_listening(port)
    if hit:
        # 取监听进程及其后代中 RSS 最大者（reload 模式下真正干活的是子进程）
        fam = _descendants(hit)
        fam.sort(key=_rss_of, reverse=True)
        return fam[0] if fam else hit
    # 回退：cmdline 含 vmtools_next.main 且 RSS 最大
    best, best_rss = None, -1
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            cmd = (p / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore")
            if "vmtools_next.main" not in cmd:
                continue
            rss = _rss_of(int(p.name))
            if rss > best_rss:
                best, best_rss = int(p.name), rss
        except Exception:
            continue
    return best


def _rss_of(pid: int) -> int:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])  # KB
    except Exception:
        pass
    return -1


def rss_now(pid: int | None, label: str = "") -> dict:
    kb = _rss_of(pid) if pid else -1
    d = {"label": label, "pid": pid, "rss_kb": kb, "rss_mb": round(kb / 1024, 1) if kb > 0 else None}
    print(f"[rss] {label}: {d['rss_mb']} MB (pid={pid})")
    return d


# ── 构造大图任务 ──
def ensure_big_task():
    s = common.session()
    try:
        from vmtools_next.data.models.build_map_art import MapArtTask, MapArtBlockState

        existed = s.query(MapArtTask).filter(MapArtTask.task_id == BIG_TASK).first()
        if not existed:
            t = MapArtTask(
                task_id=BIG_TASK, name="压测大图-50k", status="draft",
                projection_file_path="loadtest-synthetic://big50k",
                projection_name="flat-big", total_blocks=BIG_W * BIG_H, placed_blocks=0,
                projection_total_blocks=BIG_W * BIG_H,
                origin_x=0, origin_y=100, origin_z=0,
                projection_size_x=BIG_W, projection_size_y=1, projection_size_z=BIG_H,
                build_mode="printer",
            )
            s.add(t)
            s.commit()
        n_states = s.query(MapArtBlockState).filter(MapArtBlockState.task_id == BIG_TASK).count()
        if n_states < BIG_W * BIG_H:
            s.query(MapArtBlockState).filter(MapArtBlockState.task_id == BIG_TASK).delete()
            s.commit()
            batch = []
            k = 0
            for z in range(BIG_H):
                for x in range(BIG_W):
                    batch.append(MapArtBlockState(
                        task_id=BIG_TASK, x=x, y=100, z=z,
                        expected_block="minecraft:stone", actual_block="", placed=False, verified=False,
                    ))
                    k += 1
                    if len(batch) >= 5000:
                        s.bulk_save_objects(batch); s.commit(); batch = []
            if batch:
                s.bulk_save_objects(batch); s.commit()
        print(f"[big] 任务就绪: {BIG_TASK} 状态行={BIG_W * BIG_H}")
    finally:
        s.close()


def place_more(n: int) -> int:
    s = common.session()
    try:
        from vmtools_next.data.models.build_map_art import MapArtBlockState

        rows = (s.query(MapArtBlockState)
                .filter(MapArtBlockState.task_id == BIG_TASK, MapArtBlockState.placed.is_(False))
                .order_by(MapArtBlockState.id).limit(n).all())
        for r in rows:
            r.placed = True; r.actual_block = r.expected_block
        s.commit()
        return len(rows)
    finally:
        s.close()


def run_big2d(token: str):
    ensure_big_task()
    # 复位全部未放置
    s = common.session()
    try:
        from vmtools_next.data.models.build_map_art import MapArtBlockState
        s.query(MapArtBlockState).filter(MapArtBlockState.task_id == BIG_TASK).update(
            {MapArtBlockState.placed: False, MapArtBlockState.actual_block: ""}, synchronize_session=False)
        s.commit()
    finally:
        s.close()
    pid = _server_pid()
    r0 = rss_now(pid, "big2d-before")
    total_blocks = BIG_W * BIG_H
    # 先一次性放置约 99.8%（模拟已建大半），随后测「全量」带宽
    place_more(total_blocks - 100)
    t0 = time.time(); st, fullresp = common._request("GET", f"/api/build/map-art/tasks/{BIG_TASK}/blocks/placed", token)
    full_ms = (time.time() - t0) * 1000
    full_bytes = len(json.dumps(fullresp, ensure_ascii=False).encode())
    version = fullresp.get("version", 0)
    print(f"[big2d] 全量: {full_ms:.0f}ms, {full_bytes / 1024:.1f} KB, placed={fullresp.get('placed')}, version={version}")

    polls = []
    peak = r0["rss_kb"]
    for i in range(20):
        place_more(5)
        t0 = time.time()
        st, br = common._request("GET", f"/api/build/map-art/tasks/{BIG_TASK}/blocks/placed?since={version}", token)
        dt = (time.time() - t0) * 1000
        b = len(json.dumps(br, ensure_ascii=False).encode())
        version = br.get("version", version)
        polls.append({"i": i, "ms": round(dt, 1), "bytes": b, "delta": len(br.get("blocks") or [])})
        peak = max(peak, _rss_of(pid))
    r1 = rss_now(pid, "big2d-after")
    avg_ms = sum(p["ms"] for p in polls) / len(polls)
    avg_bytes = sum(p["bytes"] for p in polls) / len(polls)
    res = {
        "scenario": "big2d",
        "task": BIG_TASK, "blocks": total_blocks,
        "full_response_kb": round(full_bytes / 1024, 2), "full_latency_ms": round(full_ms, 1),
        "incremental_avg_kb": round(avg_bytes / 1024, 2), "incremental_avg_ms": round(avg_ms, 1),
        "bandwidth_reduction_x": round(full_bytes / max(avg_bytes, 1), 1),
        "rss_before_mb": r0["rss_mb"], "rss_after_mb": r1["rss_mb"],
        "rss_peak_mb": round(peak / 1024, 1) if peak > 0 else None,
        "rss_growth_mb": round((r1["rss_kb"] - r0["rss_kb"]) / 1024, 1) if r0["rss_kb"] > 0 and r1["rss_kb"] > 0 else None,
        "polls_sample": polls[:5] + polls[-3:],
        "anomaly": (r0["rss_kb"] > 0 and r1["rss_kb"] > 0 and (r1["rss_kb"] - r0["rss_kb"]) / 1024 > 150),
    }
    print(f"[big2d] 增量均 {res['incremental_avg_ms']}ms/{res['incremental_avg_kb']}KB, "
          f"带宽降低 {res['bandwidth_reduction_x']}x, RSS {res['rss_before_mb']}->{res['rss_after_mb']}MB")
    return res


def run_statusflood(token: str, rate: int = 40, seconds: int = 20):
    pid = _server_pid()
    r0 = rss_now(pid, "statusflood-before")
    stop = threading.Event()
    stats = {"ok": 0, "err": 0, "lat": []}
    lock = threading.Lock()

    def worker(bot: str):
        import random
        while not stop.is_set():
            t0 = time.time()
            try:
                body = {
                    "connected": True, "health": random.randint(10, 20), "food": random.randint(8, 20),
                    "position": {"x": random.randint(0, 200), "y": 100, "z": random.randint(0, 200)},
                    "dimension": "minecraft:overworld",
                    "region_label": random.choice(["build", "supply", "spawn"]),
                    "action": random.choice(["building", "supplying", "idle"]),
                    "inventory": [{"item": "minecraft:white_wool", "count": random.randint(1, 64)}],
                }
                st, _ = common._request("POST", f"/api/dispatch/bots/{bot}/status", token, body)
                with lock:
                    stats["ok" if st < 400 else "err"] += 1
                    stats["lat"].append((time.time() - t0) * 1000)
            except Exception:
                with lock:
                    stats["err"] += 1
            time.sleep(max(0.0, 1.0 / max(1, rate // 4)))

    bots = ["mf-001", "mf-263"]
    threads = [threading.Thread(target=worker, args=(bots[i % len(bots)],), daemon=True) for i in range(4)]
    peak = r0["rss_kb"]
    t_start = time.time()
    for th in threads:
        th.start()
    while time.time() - t_start < seconds:
        time.sleep(1.0)
        peak = max(peak, _rss_of(pid))
    stop.set()
    for th in threads:
        th.join(timeout=3)
    r1 = rss_now(pid, "statusflood-after")
    total = stats["ok"] + stats["err"]
    lat = sorted(stats["lat"]) or [0]
    res = {
        "scenario": "statusflood", "duration_s": seconds, "target_rate_per_s": rate,
        "requests": total, "ok": stats["ok"], "err": stats["err"],
        "actual_rate_per_s": round(total / max(seconds, 1), 1),
        "lat_avg_ms": round(sum(stats["lat"]) / max(len(stats["lat"]), 1), 1),
        "lat_p95_ms": round(lat[int(len(lat) * 0.95) - 1], 1),
        "lat_max_ms": round(lat[-1], 1),
        "rss_before_mb": r0["rss_mb"], "rss_after_mb": r1["rss_mb"],
        "rss_peak_mb": round(peak / 1024, 1) if peak > 0 else None,
        "rss_growth_mb": round((r1["rss_kb"] - r0["rss_kb"]) / 1024, 1) if r0["rss_kb"] > 0 and r1["rss_kb"] > 0 else None,
        "anomaly": stats["err"] > total * 0.05 or (r0["rss_kb"] > 0 and r1["rss_kb"] > 0 and (r1["rss_kb"] - r0["rss_kb"]) / 1024 > 120),
    }
    print(f"[statusflood] {total} req / {seconds}s = {res['actual_rate_per_s']}/s, ok={stats['ok']} err={stats['err']}, "
          f"p95={res['lat_p95_ms']}ms, RSS {res['rss_before_mb']}->{res['rss_after_mb']}MB")
    return res


def run_multidrop(token: str):
    """多 Bot 同时掉线：并发失败上报 → SUSPECTED；真实探活(端口不通) → MAINTENANCE 批量暂停，验证无重复。"""
    import subprocess
    pid = _server_pid()
    r0 = rss_now(pid, "multidrop-before")
    py = str(ROOT / "backend" / ".venv" / "bin" / "python")
    sim = str(ROOT / "scripts" / "e2e" / "maintenance_sim.py")
    env = {
        **os.environ,
        "VMT_ENV": "dev",
        "PYTHONPATH": str(ROOT / "backend" / "src"),
        "VMT_SERVER__SECRET_KEY": os.environ.get("VMT_SERVER__SECRET_KEY")
        or __import__("secrets").token_hex(32),
    }
    # 选若干「非完成态」任务置 running，模拟多 Bot 正在建造（记录原状态以便复原）
    tasks = common.get("/api/build/map-art/tasks", token).get("tasks", [])
    cand = [t for t in tasks if t["task_id"] != BIG_TASK and t["status"] in ("draft", "cancelled", "failed", "pending")]
    orig = {t["task_id"]: t["status"] for t in cand[:5]}
    running_ids = list(orig.keys())
    for tid in running_ids:
        subprocess.run([py, sim, "set-running", "--task", tid], cwd=str(ROOT), env=env,
                       capture_output=True, text=True)
    subprocess.run([py, sim, "reset"], cwd=str(ROOT), env=env, capture_output=True, text=True)
    # 并发失败上报（模拟多 bot 同时掉线）
    procs = []
    for i in range(10):
        procs.append(subprocess.Popen([py, sim, "fail", "-n", "1", "--bot", f"mf-{i:03d}"],
                                      cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    for p in procs:
        p.wait()
    st = common.get("/api/dispatch/server", token)
    print(f"[multidrop] 并发失败后 state={st['state']} failures={st['consecutive_failures']}")
    # 真实探活（端口不通 → MAINTENANCE，批量暂停 running 任务）
    try:
        subprocess.run(["pkill", "-f", "fake_mc_status[_]server.py"], capture_output=True)
    except Exception:
        pass
    time.sleep(0.6)
    common.post("/api/dispatch/server/probe", token, {})
    st2 = common.get("/api/dispatch/server", token)
    ov = common.get("/api/tasks/overview", token).get("tasks", [])
    ovmap = {t["id"]: t for t in ov if t.get("type") == "map_art"}
    paused = [tid for tid in running_ids
              if (ovmap.get(tid) or {}).get("status") == "paused"
              and (ovmap.get(tid) or {}).get("pause_reason") == "PAUSED_BY_MAINTENANCE"]
    r1 = rss_now(pid, "multidrop-after")
    res = {
        "scenario": "multidrop", "running_tasks": running_ids,
        "state_after_fail": st["state"], "consecutive_failures": st["consecutive_failures"],
        "state_after_probe": st2["state"], "paused_count": len(paused), "expected_paused": len(running_ids),
        "rss_before_mb": r0["rss_mb"], "rss_after_mb": r1["rss_mb"],
        "anomaly": st2["state"] != "MAINTENANCE" or len(paused) != len(running_ids),
    }
    print(f"[multidrop] probe->{st2['state']}, 暂停 {len(paused)}/{len(running_ids)} 任务, "
          f"失败计数={st['consecutive_failures']}")
    # 复原：恢复原状态，回 RUNNING
    s = common.session()
    try:
        from vmtools_next.data.models.build_map_art import MapArtTask
        for tid, orig_status in orig.items():
            t = s.query(MapArtTask).filter(MapArtTask.task_id == tid).first()
            if t:
                t.status = orig_status
                t.pause_reason = None
        s.commit()
    finally:
        s.close()
    subprocess.run([py, sim, "reset"], cwd=str(ROOT), env=env, capture_output=True, text=True)
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("which", nargs="?", default="all", choices=["all", "big2d", "statusflood", "multidrop"])
    ap.add_argument("--rate", type=int, default=40)
    ap.add_argument("--seconds", type=int, default=20)
    args = ap.parse_args()
    token = common.login()
    out = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "base": common.BASE_URL, "results": []}
    if args.which in ("all", "big2d"):
        out["results"].append(run_big2d(token))
    if args.which in ("all", "statusflood"):
        out["results"].append(run_statusflood(token, args.rate, args.seconds))
    if args.which in ("all", "multidrop"):
        out["results"].append(run_multidrop(token))
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n[loadtest] 报告:", REPORT)
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
