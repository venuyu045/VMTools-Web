#!/usr/bin/env python3
"""校验 pc/26.3/entities.json 的实体 id 全表与 UMPK 777（协议 777 / MC 26.3）一致。

独立于 build_263.py 的 build_entities()：直接读 UMPK 777 entities.json 的 id_num 权威表，
逐条比对 26.3 entities.json，并核对与 26.1 旧表的差异数字。

检查项：
  1. 26.3 entities.json 条数 == UMPK 777 entries 条数（161），name 集合完全相等
  2. 每条 id == UMPK id_num；id 0..160 连续不重复；internalId == id
  3. 字段名/顺序 == 26.1 entities.json 的字段全集（同名字段结构）
  4. 关键实体：villager 143、minecart 86（旧 26.1 为 139/85）；旧 139→trident、旧 85→marker
  5. 与 26.1 的差异统计：33 同 / 124 异 / 4 新增（Phase0 §7.1 的同组数字）

用法：
    python3 scripts/verify_entities_263.py
    python3 scripts/verify_entities_263.py --diff entities_id_diff_263.md   # 另存全量差异清单
退出码 0 = 通过。
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
REPO = os.path.abspath(os.path.join(PKG, "..", ".."))
UMPK = os.environ.get(
    "UMPK_DATA_JAVA",
    os.path.abspath(os.path.join(REPO, "..", "前置项目", "UMPK", "data", "java")),
)
MD261 = os.environ.get(
    "MD_BASE_261",
    os.path.join(REPO, "mineflayer-bots", "node_modules", "minecraft-data",
                 "minecraft-data", "data", "pc", "26.1", "entities.json"),
)
MD263 = os.path.join(PKG, "data", "pc", "26.3", "entities.json")

ENTITY_FIELDS = ["id", "internalId", "name", "displayName", "width", "height",
                 "type", "category", "metadataKeys"]


def strip(n):
    return n.split(":", 1)[1] if ":" in n else n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--diff", help="把 26.1→26.3 全量 id 差异清单写成 markdown")
    args = ap.parse_args()

    md261 = json.load(open(MD261, encoding="utf-8"))
    md263 = json.load(open(MD263, encoding="utf-8"))
    up = json.load(open(os.path.join(UMPK, "777", "entities.json"), encoding="utf-8"))["entries"]

    ok = True
    fails = []

    def check(cond, msg):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + msg)
        if not cond:
            ok = False
            fails.append(msg)

    up_by_name = {strip(e["id"]): e for e in up}
    m263_by_name = {e["name"]: e for e in md263}
    m261_by_name = {e["name"]: e for e in md261}
    # 独立第二源：同一 UMPK 777 的 registries.json -> minecraft:entity_type
    reg = json.load(open(os.path.join(UMPK, "777", "registries.json"), encoding="utf-8"))["registries"]["minecraft:entity_type"]
    reg_by_name = {strip(r["name"]): r["id"] for r in reg}
    check(len(reg_by_name) == 161 and all(up_by_name[n]["id_num"] == reg_by_name[n] for n in up_by_name),
          "UMPK 777 entities.json id_num == registries.json minecraft:entity_type id（161/161）")

    check(len(md263) == len(up) == 161, f"26.3 entities.json 条数 {len(md263)} == UMPK 777 entries {len(up)} == 161")
    check(set(m263_by_name) == set(up_by_name), "26.3 name 集合 == UMPK 777 name 集合")
    check(set(m261_by_name) <= set(m263_by_name), "26.1 的 157 个 name 全部包含于 26.3（只多 4 个新增）")

    bad = [e["name"] for e in md263 if e["id"] != up_by_name.get(e["name"], {}).get("id_num")]
    check(not bad, f"全表 id == UMPK 777 id_num（{len(md263) - len(bad)}/{len(md263)} 一致；错={bad[:8]}）")

    ids = sorted(e["id"] for e in md263)
    check(ids == list(range(len(md263))), "id 0..160 连续、无重复、无缺号")
    check(all(e["internalId"] == e["id"] for e in md263), "每条 internalId == id")
    check(len({e["name"] for e in md263}) == len(md263), "name 无重复")

    bad_fields = [e["name"] for e in md263 if list(e.keys()) != ENTITY_FIELDS]
    check(not bad_fields, f"字段名/顺序 == 26.1 结构 {ENTITY_FIELDS}（例外={bad_fields[:5]}）")
    check(all(list(e.keys()) == ENTITY_FIELDS for e in md261), "26.1 源文件字段名/顺序基线断言")

    v = m263_by_name.get("villager", {})
    m = m263_by_name.get("minecart", {})
    check(v.get("id") == 143, f"villager id == 143（旧 26.1=139）实际={v.get('id')}")
    check(m.get("id") == 86, f"minecart id == 86（旧 26.1=85）实际={m.get('id')}")
    # 旧 id 在 777 的真实归属（L-1 误判根因）
    id2name = {e["id"]: e["name"] for e in md263}
    check(id2name.get(139) == "trident", f"旧 139 在 777 = trident 实际={id2name.get(139)}")
    check(id2name.get(85) == "marker", f"旧 85 在 777 = marker 实际={id2name.get(85)}")

    common = set(m261_by_name) & set(up_by_name)
    same = sum(1 for n in common if m261_by_name[n]["id"] == up_by_name[n]["id_num"])
    changed = len(common) - same
    new = len(set(up_by_name) - set(m261_by_name))
    check((same, changed, new) == (33, 124, 4),
          f"差异统计: 同 {same} / 异 {changed} / 新增 {new}（期望 33/124/4）")
    check(new == 4 and sorted(set(up_by_name) - set(m261_by_name)) ==
          ["cushion", "poplar_boat", "poplar_chest_boat", "sulfur_cube"],
          "新增 4 实体名 == cushion/poplar_boat/poplar_chest_boat/sulfur_cube")

    if args.diff:
        lines = ["# 26.1 → 26.3 entities.json 实体 id 差异清单", "",
                 "> 26.1 共 157 条；UMPK 777 共 161 条（4 个新增）。同 id 33 条，id 变化 124 条。", "",
                 "## 新增（26.1 没有）", "", "| name | 26.3 id |", "|---|---:|"]
        for n in sorted(set(up_by_name) - set(m261_by_name)):
            lines.append(f"| {n} | {up_by_name[n]['id_num']} |")
        lines += ["", "## id 变化（124 条）", "",
                  "| name | 26.1 id | 26.3 id | 26.1 同 id 的实体 | 26.3 同 id 的实体 |", "|---|---:|---:|---|---|"]
        name_at_261 = {e["id"]: e["name"] for e in md261}
        for n in sorted(common):
            old, new_id = m261_by_name[n]["id"], up_by_name[n]["id_num"]
            if old != new_id:
                lines.append(f"| {n} | {old} | {new_id} | {name_at_261.get(new_id, '?')} | {id2name.get(old, '?')} |")
        lines += ["", "## 未变（33 条）", "", ", ".join(sorted(n for n in common if m261_by_name[n]["id"] == up_by_name[n]["id_num"]))]
        with open(args.diff, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        print("diff ->", args.diff)

    print("\n26.3 entities.json 全表 id 对齐:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
