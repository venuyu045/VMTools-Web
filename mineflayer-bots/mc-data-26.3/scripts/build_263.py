#!/usr/bin/env python3
"""把 UMPK(协议 777 / MC 26.3) 数据与现有 minecraft-data pc/26.1 数据集合成为
minecraft-data 可用的 pc/26.3 数据集。

设计要点（详见 docs/dev/26.3原生协议-mfbot-2026-12-09.md）：
- protocol.json：以 26.1(775) 为底。26.1->26.2->26.3 的差异只有：
    * 776：login_finished 追加 sessionId(UUID)；JoinGame 追加 onlineMode(bool)；
           set_player_team 参数重排 + 可选 TeamColor。
    * 777：config/post_effects、play/add_transient_block、play/post_effects、
           play/swing_animation 四个新包 + serverbound punch（取代 swing），
           以及 776->777 的包 id 顺移（131 包会挪号）。
    新包字段级布局取自 UMPK src/Umpk.Protocol.Java/Families/**/*.Wire.cs。
- blocks.json / items.json / blockCollisionShapes.json：UMPK 777 为权威
  （26.3 相比 26.1 新增约 118 个方块、约 5851 个 blockstate，编号整体位移，
  因此必须用 777 的 state 区间，不能沿用 26.1）。
- entities.json：用 UMPK 777 entities.json 的 id_num 重建实体 id 全表
  （26.1 拷贝的 157 条有 124/161 条 id 错位：villager 139→143、minecart 85→86；
   26.3 共 161 条、新增 cushion/poplar_boat/poplar_chest_boat/sulfur_cube 4 个）。
  同名字段沿用 26.1；26.3 新增的 4 个实体给最小字段。
- 其余文件（biomes/effects/recipes/...）从 26.1 直接复制。

用法：
    python3 build_263.py            # 生成 data/pc/26.3/*
"""
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)  # mc-data-26.3
OUT = os.path.join(PKG, "data", "pc", "26.3")

# 路径：仓库内 node_modules 与 前置项目/UMPK
REPO = os.path.abspath(os.path.join(PKG, "..", ".."))  # vmtools-next
NODE_MODULES = os.path.join(REPO, "mineflayer-bots", "node_modules")
MD_BASE = os.path.join(NODE_MODULES, "minecraft-data", "minecraft-data", "data", "pc", "26.1")
UMPK = os.path.abspath(os.path.join(REPO, "..", "前置项目", "UMPK", "data", "java"))
# 允许用环境变量覆盖，便于移植
MD_BASE = os.environ.get("MD_BASE_261", MD_BASE)
UMPK = os.environ.get("UMPK_DATA_JAVA", UMPK)

STRIP_NS = lambda n: n.split(":", 1)[1] if ":" in n else n


def load(p):
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def dump(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    print("  wrote", os.path.relpath(p, PKG), os.path.getsize(p), "bytes")


def norm_name(n):
    """UMPK/minecraft-data 名称归一化为无命名空间的 snake_case 名。"""
    return STRIP_NS(n)


# ------------------------------------------------------------------ protocol
def ump_group(v, phase, direction):
    d = load(os.path.join(UMPK, v, "packets.json"))
    return d["phases"][phase][direction]


def rebuild_group(proto, phase, direction, mdtypes, new_defs):
    """按 UMPK 777 包表重排某 phase/direction 的 packet mapper + params switch。"""
    md_pk = mdtypes["packet"]
    orig_mapper = md_pk[1][0]["type"][1]["mappings"]  # {hex:id -> mdname}
    orig_params = md_pk[1][1]["type"][1]["fields"]     # {mdname -> type}

    u775 = ump_group("775", phase, direction)
    u776 = ump_group("776", phase, direction)
    u777 = ump_group("777", phase, direction)

    # 776 的 id -> 混淆名，775 的 id -> 混淆名
    name776 = {p["protocol_id"]: norm_name(p["id"]) for p in u776}
    # md 26.1 id == UMPK 775/776 id（已校验），建立 混淆名 -> md 名 对应
    corr = {}
    for hexid, mdname in orig_mapper.items():
        pid = int(hexid, 16)
        if pid in name776:
            corr[name776[pid]] = mdname

    new_mapper = {}
    new_params = {}
    added = []
    for p in u777:
        uname = norm_name(p["id"])
        pid = p["protocol_id"]
        if uname in corr:
            mdname = corr[uname]
        elif uname in new_defs:
            mdname, tdef = new_defs[uname]
            mdtypes["packet_" + mdname] = tdef
            added.append(mdname)
        else:
            raise SystemExit(f"[fatal] {phase}/{direction} 未知包 {p['id']} id={pid}")
        new_mapper[hex(pid)] = mdname
        new_params[mdname] = orig_params.get(mdname, "packet_" + mdname)

    # 未被任何包引用的旧 params（如被移除的 swing 对应 arm_animation）保留也无害，但清理更干净
    used = set(new_params)
    dropped = [k for k in orig_params if k not in used]
    mdtypes["packet"] = [
        "container",
        [
            {"name": "name", "type": ["mapper", {"type": "varint", "mappings": new_mapper}]},
            {"name": "params", "type": ["switch", {"compareTo": "name", "fields": new_params}]},
        ],
    ]
    print(f"  {phase}/{direction}: {len(new_mapper)} packets; added={added}; dropped_params={dropped}")


def patch_protocol():
    print("[protocol] 合成 pc/26.3/protocol.json")
    proto = load(os.path.join(MD_BASE, "protocol.json"))

    # 新包定义（字段来自 UMPK Wire.cs）
    post_effects = [
        "container",
        [{"name": "effects", "type": ["array", {"countType": "varint", "type": "string"}]}],
    ]
    new_defs = {
        "post_effects": ("post_effects", post_effects),
        "add_transient_block": (
            "add_transient_block",
            [
                "container",
                [
                    {"name": "location", "type": "position"},
                    {"name": "blockStateId", "type": "varint"},
                ],
            ],
        ),
        "swing_animation": (
            "swing_animation",
            [
                "container",
                [
                    {"name": "entityId", "type": "varint"},
                    {"name": "hand", "type": ["mapper", {"type": "varint",
                     "mappings": {"0": "main_hand", "1": "off_hand"}}]},
                    {"name": "animationType", "type": "varint"},
                    {"name": "duration", "type": "varint"},
                ],
            ],
        ),
        "punch": ("punch", ["container", []]),
    }

    # 1) 重排 config/toClient、play/toClient、play/toServer
    rebuild_group(proto, "configuration", "clientbound",
                  proto["configuration"]["toClient"]["types"], new_defs)
    rebuild_group(proto, "play", "clientbound",
                  proto["play"]["toClient"]["types"], new_defs)
    rebuild_group(proto, "play", "serverbound",
                  proto["play"]["toServer"]["types"], new_defs)

    # 注意：UMPK phases/directions 用 configuration/clientbound 等命名，
    # 而 minecraft-data 用 configuration/toClient。rebuild_group 已按 UMPK 名取数据，
    # 这里传入的是 md 的 types 容器。

    # 2) login_finished：追加 sessionId (26.2 起)
    succ = proto["login"]["toClient"]["types"]["packet_success"]
    if not any(f.get("name") == "sessionId" for f in succ[1]):
        succ[1].append({"name": "sessionId", "type": "UUID"})
    print("  packet_success += sessionId(UUID)")

    # 3) JoinGame(play login)：worldState 之后、enforcesSecureChat 之前插 onlineMode(bool)
    login = proto["play"]["toClient"]["types"]["packet_login"]
    names = [f.get("name") for f in login[1]]
    if "onlineMode" not in names:
        idx = names.index("enforcesSecureChat")
        login[1].insert(idx, {"name": "onlineMode", "type": "bool"})
    print("  packet_login += onlineMode(bool)")

    # 4) set_player_team(26.2 布局)：display,prefix,suffix,vis,collision,color?,options
    vis_map = {"type": "varint", "mappings": {"0": "always", "1": "never",
               "2": "hide_for_other_teams", "3": "hide_for_own_team"}}
    col_map = {"type": "varint", "mappings": {"0": "always", "1": "never",
               "2": "push_other_teams", "3": "push_own_team"}}
    add_body = [
        {"name": "name", "type": "anonymousNbt"},
        {"name": "prefix", "type": "anonymousNbt"},
        {"name": "suffix", "type": "anonymousNbt"},
        {"name": "nameTagVisibility", "type": ["mapper", vis_map]},
        {"name": "collisionRule", "type": ["mapper", col_map]},
        {"name": "formatting", "type": ["option", "varint"]},
        {"name": "flags", "type": ["bitflags", {"type": "u8",
         "flags": ["friendly_fire", "see_friendly_invisible"]}]},
    ]
    teams = proto["play"]["toClient"]["types"]["packet_teams"]
    sw = teams[1][2]["type"][1]
    sw["fields"]["add"] = ["container", add_body]
    sw["fields"]["change"] = ["container", add_body]
    print("  packet_teams add/change -> 26.2 布局")

    # 5) entityMetadata: 追加 DYE_COLOR(id 43, VarInt)
    entry = proto["types"]["entityMetadataEntry"]
    mp = entry[1][1]["type"][1]["mappings"]
    fl = entry[1][2]["type"][1]["fields"]
    if "43" not in mp:
        mp["43"] = "dye_color"
        fl["dye_color"] = "varint"
    print("  entityMetadataEntry += 43 dye_color(varint)")

    # 6) 26.2/26.3 字段级 wire 变更（UMPK Wire.cs 证据）
    tc = proto["play"]["toClient"]["types"]
    ts = proto["play"]["toServer"]["types"]

    # 6a) update_advancements: 26.3 每个 added 元素末尾追加 x/y(f32)；DisplayInfo 去掉内部 x/y
    adv = tc["packet_advancements"]
    added_entry = adv[1][1]["type"][1]["type"][1]
    if not any(f.get("name") == "xCord" for f in added_entry):
        added_entry.append({"name": "xCord", "type": "f32"})
        added_entry.append({"name": "yCord", "type": "f32"})
    display = None
    for f in added_entry:
        if f.get("name") == "value":
            for nf in f["type"][1]:
                if nf.get("name") == "displayData":
                    display = nf["type"][1][1]
    if display:
        display[:] = [f for f in display if f.get("name") not in ("xCord", "yCord")]
    print("  packet_advancements -> 26.3 (added x/y, display no coords)")

    # 6b) explosion: 26.3 末尾追加 playSound bool
    ex = tc["packet_explosion"]
    if not any(f.get("name") == "playSound" for f in ex[1]):
        ex[1].append({"name": "playSound", "type": "bool"})
    print("  packet_explosion += playSound(bool)")

    # 6c) update_light: 4 个 BitSet 掩码改为 26.3 字节数组（自定义 bitset263 还原为 long 对）
    ul = tc["packet_update_light"]
    for f in ul[1]:
        if f["name"] in ("skyLightMask", "blockLightMask", "emptySkyLightMask", "emptyBlockLightMask"):
            f["type"] = "bitset263"
    # level_chunk_with_light 的 light 数据块与独立 light_update 使用同一 LightData STREAM_CODEC，
    # 26.3 同样把 4 个掩码变为 BitSet 字节数组（UMPK chunk codec 将该 tail 原样保留，故未在 C# 侧体现）。
    mc = tc["packet_map_chunk"]
    for f in mc[1]:
        if f["name"] in ("skyLightMask", "blockLightMask", "emptySkyLightMask", "emptyBlockLightMask"):
            f["type"] = "bitset263"
    print("  packet_update_light / packet_map_chunk masks -> bitset263")

    # 6d) 实体移动/位置同步 26.3 stepped 布局 -> 自定义类型
    tc["packet_rel_entity_move"] = "steppedMovePos263"
    tc["packet_entity_move_look"] = "steppedMovePosRot263"
    tc["packet_sync_entity_position"] = "positionSync263"
    print("  move/position-sync -> 26.3 自定义 stepped 类型")

    # 6e) teleport_confirm(serverbound 26.3 accept_teleportation)：id + 目标坐标/朝向
    ts["packet_teleport_confirm"] = ["container", [
        {"name": "teleportId", "type": "varint"},
        {"name": "x", "type": "f64"}, {"name": "y", "type": "f64"}, {"name": "z", "type": "f64"},
        {"name": "yaw", "type": "f32"}, {"name": "pitch", "type": "f32"},
    ]]
    print("  packet_teleport_confirm += destination(x,y,z,yaw,pitch)")

    # 6f) level_particles(world_particles) 26.3：particle 移到最前；单速度拆成 x/y/z 三档；
    #     count 由 i32 改 VarInt；末尾追加 randomization VarInt。
    wp = tc["packet_world_particles"]
    tc["packet_world_particles"] = ["container", [
        {"name": "particle", "type": "Particle"},
        {"name": "longDistance", "type": "bool"},
        {"name": "alwaysShow", "type": "bool"},
        {"name": "x", "type": "f64"}, {"name": "y", "type": "f64"}, {"name": "z", "type": "f64"},
        {"name": "offsetX", "type": "f32"}, {"name": "offsetY", "type": "f32"}, {"name": "offsetZ", "type": "f32"},
        {"name": "velocityOffset", "type": "f32"},
        {"name": "velocityOffsetY", "type": "f32"},
        {"name": "velocityOffsetZ", "type": "f32"},
        {"name": "amount", "type": "varint"},
        {"name": "randomization", "type": "varint"},
    ]]
    print("  packet_world_particles -> 26.3 (particle-first, 3 speeds, varint count + randomization)")

    # 7) 26.3 注册表排序对齐 UMPK —— 修复 2026-12-13 线上「异常掉线」根因：
    #    build 以 26.1 为底时漏升级两张“注册表排序”，导致 26.3 的组件 id / 粒子 id
    #    整体错位，解码时选错类型 → 读串/数组长度错乱 → 崩连接。
    #    (a) SlotComponentType：26.1 的 110 项 -> 26.3 的 122 项（UMPK components.json）
    #    (b) Particle：          26.1 的 117 项 -> 26.3 的 128 项（UMPK registries particle_type）
    comp_doc = load(os.path.join(UMPK, "26.3", "components.json")) if os.path.exists(
        os.path.join(UMPK, "26.3", "components.json")) else load(os.path.join(UMPK, "777", "components.json"))
    comp_entries = comp_doc["entries"] if isinstance(comp_doc, dict) else comp_doc
    comp_names = [norm_name(e["id"]) for e in sorted(comp_entries, key=lambda x: x["id_num"])]
    proto["types"]["SlotComponentType"] = [
        "mapper", {"type": "varint", "mappings": {str(i): n for i, n in enumerate(comp_names)}}]
    print(f"  SlotComponentType -> 26.3 ({len(comp_names)} 项)")

    # pot_decorations：26.3 由“计数 id 列表”改为“4 个可选模板栈(back/left/right/front)”
    scf = proto["types"]["SlotComponent"][1][1]["type"][1]["fields"]
    scf["pot_decorations"] = ["container", [
        {"name": "back", "type": ["option", "ItemStackTemplate"]},
        {"name": "left", "type": ["option", "ItemStackTemplate"]},
        {"name": "right", "type": ["option", "ItemStackTemplate"]},
        {"name": "front", "type": ["option", "ItemStackTemplate"]},
    ]]
    scf["sulfur_cube_content"] = "ItemStackTemplate"
    # instrument / jukebox_playable：26.1+(775+) 为“直接 holder”形式（无 hasHolder 包装 bool），
    # 26.1 base 仍保留 770-774 的包装式，导致山羊角/唱片物品解码错位（A 审计 B-中高）。
    scf["instrument"] = ["registryEntryHolder", {"baseName": "instrumentId",
        "otherwise": {"name": "data", "type": "InstrumentData"}}]
    scf["jukebox_playable"] = ["registryEntryHolder", {"baseName": "songId",
        "otherwise": {"name": "data", "type": "JukeboxSongData"}}]
    print("  SlotComponent.pot_decorations -> 26.3 (4 optional ItemStackTemplate); +sulfur_cube_content; instrument/jukebox 直接 holder")

    reg = load(os.path.join(UMPK, "26.3", "registries.json")) if os.path.exists(
        os.path.join(UMPK, "26.3", "registries.json")) else load(os.path.join(UMPK, "777", "registries.json"))
    particle_list = reg["registries"]["minecraft:particle_type"]
    part_names = [norm_name(p["name"] if isinstance(p, dict) else p) for p in particle_list]
    proto["types"]["Particle"][1][0]["type"][1]["mappings"] = {
        str(i): n for i, n in enumerate(part_names)}
    pdf = proto["types"]["Particle"][1][1]["type"][1]
    pdf["fields"]["geyser"] = "i32"
    pdf["fields"]["geyser_base"] = ["container", [{"name": "color", "type": "i32"}, {"name": "power", "type": "f32"}]]
    pdf["fields"]["geyser_poof"] = ["container", [{"name": "color", "type": "i32"}, {"name": "power", "type": "f32"}]]
    pdf["fields"]["geyser_plume"] = "i32"
    # 绝大多数粒子无 option 字节：补 default void，避免“简单粒子”无匹配 case 时报错崩连接
    pdf.setdefault("default", "void")
    print(f"  Particle -> 26.3 ({len(part_names)} 项) + geyser 家族 payload + default=void")

    dump(os.path.join(OUT, "protocol.json"), proto)


# ------------------------------------------------------------------ blocks
def build_blocks():
    print("[blocks] 用 UMPK 777 生成 pc/26.3/blocks.json")
    base = {b["name"]: b for b in load(os.path.join(MD_BASE, "blocks.json"))}
    ump = load(os.path.join(UMPK, "777", "blocks.json"))["blocks"]
    out = []
    for b in ump:
        name = norm_name(b["name"])
        src = base.get(name)
        e = {
            "id": b["block_id"],
            "name": name,
            "displayName": (src or {}).get("displayName", name.replace("_", " ").title()),
            "hardness": (src or {}).get("hardness", 0.0),
            "resistance": (src or {}).get("resistance", 0.0),
            "stackSize": (src or {}).get("stackSize", 64),
            "diggable": (src or {}).get("diggable", True),
            "material": (src or {}).get("material", "default"),
            "transparent": (src or {}).get("transparent", False),
            "emitLight": (src or {}).get("emitLight", 0),
            "filterLight": (src or {}).get("filterLight", 15),
            "defaultState": b["default_state"],
            "minStateId": b["min_state"],
            "maxStateId": b["max_state"],
            "states": (src or {}).get("states", []),
            "drops": (src or {}).get("drops", []),
            "boundingBox": (src or {}).get("boundingBox", "block"),
        }
        if src and "harvestTools" in src:
            e["harvestTools"] = src["harvestTools"]
        out.append(e)
    out.sort(key=lambda x: x["id"])
    dump(os.path.join(OUT, "blocks.json"), out)
    return {b["name"]: b for b in out}


def build_items():
    print("[items] 用 UMPK 777 生成 pc/26.3/items.json")
    base = {i["name"]: i for i in load(os.path.join(MD_BASE, "items.json"))}
    ump = load(os.path.join(UMPK, "777", "items.json"))["entries"]
    out = []
    for it in ump:
        name = norm_name(it["name"])
        b = base.get(name)
        out.append({
            "id": it["id"],
            "name": name,
            "displayName": (b or {}).get("displayName", name.replace("_", " ").title()),
            "stackSize": (b or {}).get("stackSize", 64),
        })
    out.sort(key=lambda x: x["id"])
    dump(os.path.join(OUT, "items.json"), out)


# ---------------------------------------------------------------- entities
# 26.1 entities.json 的字段全集/顺序（26.3 输出保持同名同结构）
ENTITY_FIELDS = ["id", "internalId", "name", "displayName", "width", "height",
                 "type", "category", "metadataKeys"]

# 26.3 新增、26.1 没有同名字段的 4 个实体：
#   - poplar_boat / poplar_chest_boat：同族（船）新增 → 借用 26.1 同族代表 oak_boat / oak_chest_boat 的非 id 字段
#   - cushion / sulfur_cube：没有同族/尺寸证据（UMPK entities.json 的 width/height 全是 null）→ 给最小中性字段
ENTITY_NEW_FAMILY = {
    "poplar_boat": "oak_boat",
    "poplar_chest_boat": "oak_chest_boat",
}
ENTITY_NEW_DISPLAY = {
    "cushion": "Cushion",
    "poplar_boat": "Poplar Boat",
    "poplar_chest_boat": "Poplar Boat with Chest",
    "sulfur_cube": "Sulfur Cube",
}


def build_entities():
    """按 UMPK 777 entities.json 的 id_num 重建 pc/26.3/entities.json 实体 id 全表。

    根因：以前 entities.json 走 copy_rest() 原样复制 26.1（157 条，id 是 26.1 注册表）；
    26.3（协议 777）实体注册表已重排并新增 4 个实体（161 条）→ 124/161 条 id 错位：
      villager 139→143、minecart 85→86（旧 139 在 777 是 trident，旧 85 是 marker）。
    修法：UMPK 777 entries.id_num 为 id/internalId 权威；displayName/width/height/type/
    category/metadataKeys 按 name 沿用 26.1；26.3 新增 4 个见 ENTITY_NEW_* 兜底。
    """
    print("[entities] 用 UMPK 777 entities.json 重建 pc/26.3/entities.json")
    base = {e["name"]: e for e in load(os.path.join(MD_BASE, "entities.json"))}
    ump = load(os.path.join(UMPK, "777", "entities.json"))["entries"]
    out = []
    new_names = set()
    for e in sorted(ump, key=lambda x: x["id_num"]):
        name = norm_name(e["id"])
        src = base.get(name)
        fam = ENTITY_NEW_FAMILY.get(name)
        if src is None and fam is not None:
            src = base.get(fam)
        if src is None:
            new_names.add(name)
            row = {
                "id": e["id_num"], "internalId": e["id_num"], "name": name,
                "displayName": ENTITY_NEW_DISPLAY.get(name, name.replace("_", " ").title()),
                "width": 0.0, "height": 0.0,
                "type": "other", "category": "UNKNOWN", "metadataKeys": [],
            }
        else:
            row = {
                "id": e["id_num"], "internalId": e["id_num"], "name": name,
                "displayName": ENTITY_NEW_DISPLAY.get(name, src["displayName"]),
                "width": src["width"], "height": src["height"],
                "type": src["type"], "category": src["category"],
                "metadataKeys": list(src["metadataKeys"]),
            }
        assert list(row) == ENTITY_FIELDS, "entities 字段结构须与 26.1 同名同序"
        out.append(row)
    dump(os.path.join(OUT, "entities.json"), out)
    print(f"  entities: UMPK777={len(ump)} out={len(out)} 新增无 26.1 同名源={sorted(new_names)}")
    return out


def _shape_ref_value(src_out, rep_name, n, stone_val):
    """按代表方块 shapes_ref 生成目标方块的 shapes_ref（number 或 array），按状态数 n 补齐/截断。"""
    val = src_out.get(rep_name)
    if val is None:
        val = stone_val
    arr = list(val) if isinstance(val, list) else [val]
    if n <= 0:
        n = len(arr) or 1
    if not arr:
        arr = [stone_val]
    if len(arr) != n:
        arr = arr[:n] + [arr[-1]] * max(0, n - len(arr))
    uniq = set(arr)
    return arr[0] if len(uniq) == 1 else arr


def _family_rep(name):
    """把 UMPK 缺碰撞盒的方块按「同族」映射到已有碰撞盒的代表方块。

    这些缺失方块（*_wool_stairs/_slab、*_concrete_stairs/_slab、poplar_* 木系、
    straw_bed、shrub/mushroom 等）是 26.3 自定义/新增方块，UMPK 的
    block-shape-refs 未收录；若不补，prismarine-block 得到 shapes=undefined，
    mineflayer-pathfinder 的 new Movements() 在 block.shapes.length 处崩溃，
    导致 bot.pathfinder 未注入、所有 move_to 报 "reading 'setGoal'"——bot 完全无法移动。
    """
    n = name
    if "hanging_sign" in n:
        return "oak_wall_hanging_sign" if "wall_hanging_sign" in n else "oak_hanging_sign"
    if "wall_sign" in n:
        return "oak_wall_sign"
    if "sign" in n:
        return "oak_sign"
    if "pressure_plate" in n:
        return "oak_pressure_plate"
    if "fence_gate" in n:
        return "oak_fence_gate"
    if "fence" in n:
        return "oak_fence"
    if "trapdoor" in n:
        return "oak_trapdoor"
    if "door" in n:
        return "oak_door"
    if "button" in n:
        return "oak_button"
    if "stairs" in n:
        return "stone_stairs"
    if "slab" in n:
        return "stone_slab"
    if "bed" in n:
        return "white_bed"
    if "planks" in n:
        return "oak_planks"
    if "leaves" in n:
        return "oak_leaves"
    if "sapling" in n:
        return "potted_oak_sapling" if n.startswith("potted_") else "oak_sapling"
    if "log" in n:
        return "oak_log"
    if "wood" in n:
        return "oak_wood"
    if "mushroom" in n:
        return "short_grass"
    if "shrub" in n:
        return "short_grass"
    if "shelf" in n:
        return "bookshelf"
    return "stone"


def build_collision_shapes(blocks_by_name):
    print("[shapes] 用 UMPK 777 shapes/block-shape-refs 生成 blockCollisionShapes.json")
    shapes = load(os.path.join(UMPK, "777", "shapes.json"))["shapes"]  # list[list[box]]
    refs = load(os.path.join(UMPK, "777", "block-shape-refs.json"))
    collision = refs["collision"]  # {nsname: [shape ids per state]}
    shapes_out = {str(i): s for i, s in enumerate(shapes)}
    blocks_out = {}
    for nsname, arr in collision.items():
        name = norm_name(nsname)
        b = blocks_by_name.get(name)
        n = (b["maxStateId"] - b["minStateId"] + 1) if b else len(arr)
        arr = list(arr)
        if n > 0 and len(arr) != n:
            # 用最后一个值补齐/截断，保证 metadata 索引安全
            arr = arr[:n] + [arr[-1] if arr else 0] * max(0, n - len(arr))
        uniq = set(arr)
        blocks_out[name] = arr[0] if len(uniq) == 1 else arr

    # ── 补齐 UMPK 未收录碰撞盒的方块（否则 prismarine-block shapes=undefined →
    #    mineflayer-pathfinder new Movements() 崩溃 → bot.pathfinder 未注入 → bot 无法移动）──
    stone_val = blocks_out.get("stone", 1)
    filled = []
    for name, b in blocks_by_name.items():
        if name in blocks_out:
            continue
        n = b["maxStateId"] - b["minStateId"] + 1
        blocks_out[name] = _shape_ref_value(blocks_out, _family_rep(name), n, stone_val)
        filled.append(name)
    if filled:
        print(f"  [shapes] 补齐 {len(filled)} 个缺失碰撞盒方块: {filled[:12]}{' ...' if len(filled) > 12 else ''}")
    still = [n for n in blocks_by_name if n not in blocks_out]
    if still:
        print("  [shapes][warn] 仍有缺碰撞盒方块:", still[:10])

    dump(os.path.join(OUT, "blockCollisionShapes.json"),
         {"blocks": blocks_out, "shapes": shapes_out})


COPY_FILES = [
    "attributes.json", "biomes.json", "commands.json", "effects.json",
    "enchantments.json", "foods.json", "instruments.json",
    "language.json", "loginPacket.json", "materials.json", "particles.json",
    "recipes.json", "sounds.json", "tints.json",
]


def copy_rest():
    print("[copy] 复制 26.1 的其余数据文件")
    for f in COPY_FILES:
        src = os.path.join(MD_BASE, f)
        if os.path.exists(src):
            shutil.copyfile(src, os.path.join(OUT, f))


def main():
    if not os.path.isdir(MD_BASE):
        raise SystemExit(f"找不到 26.1 基准数据: {MD_BASE}")
    if not os.path.isdir(UMPK):
        raise SystemExit(f"找不到 UMPK data/java: {UMPK}")
    os.makedirs(OUT, exist_ok=True)
    patch_protocol()
    blocks_by_name = build_blocks()
    build_items()
    build_collision_shapes(blocks_by_name)
    build_entities()
    copy_rest()
    dump(os.path.join(OUT, "version.json"),
         {"version": 777, "minecraftVersion": "26.3",
          "majorVersion": "26.3", "releaseType": "release"})
    print("[done] pc/26.3 数据集已生成")


if __name__ == "__main__":
    main()
