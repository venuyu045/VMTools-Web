#!/usr/bin/env python3
"""就地签发 site_admin 的合法 JWT —— 截图 harness 的「口令漂移」兜底认证。

背景：平台运行库 users.password_hash（bcrypt）与手头各种口令文件可能不一致
（见 docs/dev/测试服仓库物流bug修复-2026-12-10.md 的「登录口令漂移」）。
在不修改任何口令 / 配置 / DB 的前提下，用运行进程的 VMT_SERVER__SECRET_KEY
+ DB 里 site_admin 用户 id 直接签发一个 7 天有效的 HS256 token，供截图脚本注入。

⚠️ 只在本地调试/截图时使用；token 是完整管理员凭证，请勿外泄。

用法（必须用后端 venv 的 python，才有 PyJWT）：
  backend/.venv/bin/python scripts/shot/mint-token.py --pid 21866 --out /tmp/shot_token.txt
  # 或先从进程环境拿到 SECRET_KEY 再传：
  VMT_SERVER__SECRET_KEY=xxxx backend/.venv/bin/python scripts/shot/mint-token.py \
      --db vmtools-next/vmtools-next.db --game-id VenusYu --out /tmp/shot_token.txt

参数：
  --pid      平台 uvicorn 进程 pid（用于从 /proc/<pid>/environ 读取 SECRET_KEY）
  --db       sqlite 数据库路径（默认 vmtools-next/vmtools-next.db，相对当前目录）
  --game-id  目标账号（默认 VenusYu）
  --days     token 有效期天数（默认 7）
  --out      输出文件（默认打印到 stdout）
"""
import argparse
import datetime
import os
import sqlite3
import sys

try:
    import jwt
except ImportError:
    sys.exit("缺少 PyJWT：请用 backend/.venv/bin/python 运行本脚本")


def read_secret(args) -> str:
    # 1) 显式环境变量
    for k in ("VMT_SERVER__SECRET_KEY", "VMT_SECRET_KEY"):
        v = os.environ.get(k, "").strip()
        if v:
            return v
    # 2) 运行进程的 environ
    if args.pid:
        env_path = f"/proc/{args.pid}/environ"
        try:
            raw = open(env_path, "rb").read()
        except OSError as e:
            sys.exit(f"无法读取 {env_path}: {e}")
        env = {}
        for kv in raw.split(b"\0"):
            if b"=" in kv:
                k, v = kv.split(b"=", 1)
                env[k.decode("utf-8", "ignore")] = v.decode("utf-8", "ignore")
        for k in ("VMT_SERVER__SECRET_KEY", "VMT_SECRET_KEY"):
            if env.get(k):
                return env[k].strip()
    sys.exit("未找到 SECRET_KEY：请设置 VMT_SERVER__SECRET_KEY 或用 --pid 指定运行进程")


def main():
    ap = argparse.ArgumentParser(description="就地签发 site_admin JWT（截图兜底认证）")
    ap.add_argument("--pid", type=int, default=0, help="平台 uvicorn 进程 pid")
    ap.add_argument("--db", default="vmtools-next/vmtools-next.db", help="sqlite 数据库路径")
    ap.add_argument("--game-id", default="VenusYu", help="目标账号 game_id")
    ap.add_argument("--days", type=int, default=7, help="token 有效期（天）")
    ap.add_argument("--out", default="", help="token 输出文件（默认 stdout）")
    args = ap.parse_args()

    if not os.path.exists(args.db):
        sys.exit(f"数据库不存在: {args.db}（请在仓库根目录运行，或用 --db 指定）")

    secret = read_secret(args)
    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    row = conn.execute(
        "SELECT id, game_id, role, status FROM users WHERE game_id = ?", (args.game_id,)
    ).fetchone()
    if not row:
        sys.exit(f"数据库里找不到账号 game_id={args.game_id}")
    uid, gid, role, status = row
    print(f"[info] 目标账号: {gid} (id={uid}, role={role}, status={status})", file=sys.stderr)

    token = jwt.encode(
        {"sub": uid, "exp": datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=args.days)},
        secret,
        algorithm="HS256",
    )
    if args.out:
        with open(args.out, "w") as f:
            f.write(token)
        print(f"[info] 已写入 {args.out}（{len(token)} 字符，{args.days} 天有效）", file=sys.stderr)
    else:
        print(token)


if __name__ == "__main__":
    main()
