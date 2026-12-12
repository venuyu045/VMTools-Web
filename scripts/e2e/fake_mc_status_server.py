"""假 Minecraft 服务器（仅实现 Server List Ping / status 握手）。

用途：让维护状态机的两层探测「ping 层」可控——
  · 进程在跑 → 端口可达、ping 成功（模拟服务器恢复 / RUNNING）；
  · 进程不在 → 连接被拒、ping 失败（模拟端口级维护 / MAINTENANCE）。

只实现 status（next state=1），不实现 login；配合 `probe_bot_id=''` 时
maintenance_state 的登录层会直接返回 True（仅端口可达判定），从而正确驱动
RUNNING / MAINTENANCE 双向切换。

用法：
    backend/.venv/bin/python scripts/e2e/fake_mc_status_server.py --port 25566
"""
from __future__ import annotations

import argparse
import json
import socket
import socketserver
import sys
import threading


def varint_encode(value: int) -> bytes:
    out = b""
    value &= 0xFFFFFFFF
    while True:
        temp = value & 0x7F
        value >>= 7
        if value:
            out += bytes((temp | 0x80,))
        else:
            out += bytes((temp,))
            return out


def read_varint(conn: socket.socket) -> int:
    num = 0
    for i in range(5):
        b = conn.recv(1)
        if not b:
            raise ConnectionError("peer closed")
        byte = b[0]
        num |= (byte & 0x7F) << (7 * i)
        if not (byte & 0x80):
            return num
    raise ValueError("varint too long")


class Handler(socketserver.BaseRequestHandler):
    def handle(self):  # noqa: D401
        conn: socket.socket = self.request
        conn.settimeout(5.0)
        try:
            # 读握手包 + 状态请求（读到两段即可，不解析细节）
            _hs_len = read_varint(conn)      # handshake length
            _hs = conn.recv(_hs_len)         # handshake body
            _req_len = read_varint(conn)     # status request length
            _req = conn.recv(_req_len)       # status request body

            status = {
                "version": {"name": "Fake-1.20.x", "protocol": 763},
                "players": {"max": 100, "online": 3, "sample": []},
                "description": {"text": "Fake MC status server (E2E)"},
            }
            raw = json.dumps(status, ensure_ascii=False).encode("utf-8")
            packet = varint_encode(0x00) + varint_encode(len(raw)) + raw
            payload = varint_encode(len(packet)) + packet
            conn.sendall(payload)
        except Exception as e:  # noqa: BLE001
            print(f"[fake-mc] handle error: {e}", file=sys.stderr)
        finally:
            try:
                conn.close()
            except Exception:
                pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=25566)
    args = ap.parse_args()
    srv = Server((args.host, args.port), Handler)
    print(f"[fake-mc] listening on {args.host}:{args.port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()


if __name__ == "__main__":
    main()
