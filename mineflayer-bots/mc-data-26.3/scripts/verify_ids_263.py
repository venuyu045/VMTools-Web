#!/usr/bin/env python3
"""比对生成的 pc/26.3 protocol.json 的 play 包 id 顺序与权威 UMPK data/java/777/packets.json。

方法（独立于 build_263.py 的对应逻辑）：
  UMPK 777 的包名 U 在 775 里同名同形 → 775 的 protocol_id pid775 →
  minecraft-data 26.1 在 pid775 上的 wiki 名 mdname；
  则在 26.3 中 U 的 protocol_id pid777 上应当正是 mdname。
逐包检查 id 覆盖（无缺号/多号、连续）与 name-at-id 一致性。

用法： python3 scripts/verify_ids_263.py
退出码 0 = 通过。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
REPO = os.path.abspath(os.path.join(PKG, "..", ".."))
UMPK = os.environ.get("UMPK_DATA_JAVA", os.path.abspath(os.path.join(REPO, "..", "前置项目", "UMPK", "data", "java")))
MD261 = os.path.join(REPO, "mineflayer-bots", "node_modules", "minecraft-data", "minecraft-data", "data", "pc", "26.1", "protocol.json")
MD263 = os.path.join(PKG, "data", "pc", "26.3", "protocol.json")

CRIT = ["tick_end", "player_loaded", "teleport_confirm", "accept_teleportation",
        "move_player_pos", "move_player_pos_rot", "move_player_rot", "move_player_status_only",
        "keep_alive", "pong", "chat", "chat_command", "interact", "use_item_on",
        "player_command", "player_action", "swing", "punch", "attack"]


def strip(n):
    return n.split(":", 1)[1] if ":" in n else n


def mdmap(md, phase, dr):
    m = md[phase][dr]["types"]["packet"][1][0]["type"][1]["mappings"]
    return {int(k, 16): v for k, v in m.items()}


def main():
    u775 = json.load(open(os.path.join(UMPK, "775", "packets.json")))["phases"]
    u777 = json.load(open(os.path.join(UMPK, "777", "packets.json")))["phases"]
    md261 = json.load(open(MD261, encoding="utf-8"))
    md263 = json.load(open(MD263, encoding="utf-8"))

    name2id775 = {}
    for phase in ["configuration", "play"]:
        for dr in ["clientbound", "serverbound"]:
            for p in u775[phase].get(dr, []):
                name2id775[(phase, dr, strip(p["id"]))] = p["protocol_id"]

    dirmap = {"clientbound": "toClient", "serverbound": "toServer"}
    ok = True
    for phase in ["configuration", "play"]:
        for dr in ["clientbound", "serverbound"]:
            m261 = mdmap(md261, phase, dirmap[dr])
            m263 = mdmap(md263, phase, dirmap[dr])
            up = u777[phase][dr]
            problems = []
            for p in up:
                pid, u = p["protocol_id"], strip(p["id"])
                key = (phase, dr, u)
                if key in name2id775:
                    mdname = m261.get(name2id775[key])
                    if mdname is not None and m263.get(pid) != mdname:
                        problems.append((pid, mdname, m263.get(pid)))
            up_ids = sorted(p["protocol_id"] for p in up)
            jids = sorted(m263)
            missing = sorted(set(up_ids) - set(jids))
            extra = sorted(set(jids) - set(up_ids))
            cont = (up_ids == list(range(len(up_ids))))
            status = "PASS" if (not problems and not missing and not extra and cont) else "FAIL"
            if status != "PASS":
                ok = False
            print(f"[{status}] {phase}/{dr}: UMPK777={len(up)} json263={len(m263)} 连续={cont} 缺={missing} 多={extra} 名错={problems[:6]}")
            for p in up:
                u = strip(p["id"])
                if u in CRIT:
                    print(f"        {p['protocol_id']:>3} {u:<24} -> {m263.get(p['protocol_id'])}")
    print("\nID 对齐:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
