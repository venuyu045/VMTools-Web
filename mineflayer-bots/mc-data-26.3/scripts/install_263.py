#!/usr/bin/env python3
"""把生成的 pc/26.3 数据集安装进 node_modules，并让 nmp/mineflayer/prismarine 认可 26.3。

本脚本直接改 node_modules（生产依赖树），这正是「fork minecraft-data 打补丁」的最小落地形态。

安全与可回滚（M6 修复）：
- 首次应用前，会把所有将被修改的原始文件**真实备份**到
  `<本目录>/.backup-md/<UTC时间戳>/`，并写 `manifest.json`；
  `.backup-md/LATEST` 指向最新一份，供 `--restore` 使用。
- `--restore`：从最新备份还原全部原文件，并删除本脚本新增的
  `data/pc/26.3/` 与 `datatypes/mc263-types.js`，回到打补丁前的状态。
- `--status`：显示是否已应用、备份位置与文件清单。
- 幂等：重复运行已应用的安装不会再改文件；备份集只创建一次（除非 --refresh-backup）。
- 防污染：若目标文件已是补丁态却无原始备份，拒绝把补丁态误存为原始态并中止。

用法：
    python3 install_263.py                # 应用（自动备份原文件）
    python3 install_263.py --restore      # 还原到打补丁前
    python3 install_263.py --status       # 查看状态
    python3 install_263.py --refresh-backup   # 强制重建备份集（先 --restore 后使用）
"""
import argparse
import datetime
import json
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)                 # mc-data-26.3
REPO = os.path.abspath(os.path.join(PKG, "..", ".."))  # vmtools-next
NM = os.path.join(REPO, "mineflayer-bots", "node_modules")
DATA = os.path.join(PKG, "data", "pc", "26.3")
SHIM = os.path.join(PKG, "shims", "mc263-types.js")

BACKUP_ROOT = os.path.join(PKG, ".backup-md")
LATEST_PTR = os.path.join(BACKUP_ROOT, "LATEST")

# node_modules 下的相对路径（相对 NM）
REL_DATA_JS = "minecraft-data/data.js"
REL_DATAPATHS = "minecraft-data/minecraft-data/data/dataPaths.json"
REL_NMP_VER = "minecraft-protocol/src/version.js"
REL_CHUNK = "prismarine-chunk/src/index.js"
REL_MF_VER = "mineflayer/lib/version.js"
REL_PHYS_FEAT = "prismarine-physics/lib/features.json"
REL_PHYS = "mineflayer/lib/plugins/physics.js"
REL_NORM_JS = "minecraft-protocol/src/datatypes/minecraft.js"
REL_NORM_CJS = "minecraft-protocol/src/datatypes/compiler-minecraft.js"
REL_ENTITIES = "mineflayer/lib/plugins/entities.js"
TARGETS = [REL_DATA_JS, REL_DATAPATHS, REL_NMP_VER, REL_CHUNK, REL_MF_VER,
           REL_PHYS_FEAT, REL_PHYS, REL_NORM_JS, REL_NORM_CJS, REL_ENTITIES]

# 某个文件「已应用」的标志（用于幂等与防污染备份）
MARKERS = {
    REL_DATA_JS: ["'26.3':"],
    REL_DATAPATHS: ['"26.3"'],
    REL_NMP_VER: ["'26.3'"],
    REL_CHUNK: ["26.3: require"],
    REL_MF_VER: ["'26.3'"],
    REL_PHYS_FEAT: ['"26.3"'],
    REL_PHYS: ["yaw, pitch", "跳过多余的 forced-move 位置包", "tick_end"],
    REL_NORM_JS: ["mc263-types"],
    REL_NORM_CJS: ["mc263-types"],
    REL_ENTITIES: ["swingPacketName"],
}

DATA_DST = os.path.join(NM, "minecraft-data", "minecraft-data", "data", "pc", "26.3")
SHIM_DST = os.path.join(NM, "minecraft-protocol", "src", "datatypes", "mc263-types.js")


def log(*a):
    print(*a)


def _nm(rel):
    return os.path.join(NM, rel)


def _read(p):
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def _write(p, s):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(s)


def is_patched(rel):
    p = _nm(rel)
    if not os.path.exists(p):
        return False
    t = _read(p)
    if rel == REL_PHYS:
        # 兼容 mineflayer 4.39.0 与 4.39.1 两种补丁形态：
        # - 4.39.0：teleport_confirm 含 "yaw: newYaw, pitch: newPitch"，chunk 未加载含 "chunk 未加载也结束本 tick"
        # - 4.39.1：teleport_confirm 含 "x: pos.x, y: pos.y, z: pos.z, yaw, pitch"，原生已含 chunk 未加载后发 tick_end
        has_tc = ("yaw: newYaw, pitch: newPitch" in t) or ("x: pos.x, y: pos.y, z: pos.z, yaw, pitch" in t)
        has_dedup = "跳过多余的 forced-move 位置包" in t
        has_tick_end = ("chunk 未加载也结束本 tick" in t) or ("if (sendsTickEnd) bot._client.write('tick_end', {})" in t)
        return has_tc and has_dedup and has_tick_end
    ms = MARKERS.get(rel, [])
    # 同一文件可能有多处独立补丁：要求全部标记都在，才算「已完整打补丁」
    return bool(ms) and all(m in t for m in ms)


# ------------------------------------------------------------------ 备份 / 还原
def latest_dir():
    if os.path.exists(LATEST_PTR):
        p = _read(LATEST_PTR).strip()
        if p and os.path.isdir(p):
            return p
    return None


def backup_complete(d):
    return bool(d) and all(os.path.exists(os.path.join(d, rel)) for rel in TARGETS)


def create_backup(force=False):
    if not force:
        d = latest_dir()
        if backup_complete(d):
            log("[backup] 复用已有备份集:", os.path.relpath(d, PKG))
            return d
    # 防污染：若尚无备份但目标文件已呈现「已打补丁」状态，说明当前树不是原始态，
    # 拒绝把补丁态当原始态备份。
    contaminated = [rel for rel in TARGETS if is_patched(rel)]
    if contaminated and not force:
        raise SystemExit(
            "[backup][拒绝] 检测到以下文件已处于已打补丁状态，但尚无原始备份，"
            "为避免把补丁态误存为原始态，已中止。请先还原原始 node_modules"
            "（或用 --refresh-backup 明确确认）。\n  " + "\n  ".join(contaminated))
    ts = datetime.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    d = os.path.join(BACKUP_ROOT, ts)
    os.makedirs(d, exist_ok=True)
    for rel in TARGETS:
        src = _nm(rel)
        if not os.path.exists(src):
            raise SystemExit("[backup][失败] 目标文件不存在，无法备份: " + rel)
        dst = os.path.join(d, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
    manifest = {
        "created_at": ts,
        "note": "26.3 补丁前原始文件备份；--restore 用于还原",
        "files": TARGETS,
        "new_paths": [os.path.relpath(DATA_DST, NM), os.path.relpath(SHIM_DST, NM)],
    }
    _write(os.path.join(d, "manifest.json"),
           json.dumps(manifest, ensure_ascii=False, indent=2))
    os.makedirs(BACKUP_ROOT, exist_ok=True)
    _write(LATEST_PTR, d)
    log("[backup] 已备份原始文件 ->", os.path.relpath(d, PKG))
    return d


def cmd_restore():
    d = latest_dir()
    if not backup_complete(d):
        raise SystemExit("[restore][失败] 未找到完整备份集（先运行一次安装以生成备份）。")
    for rel in TARGETS:
        src = os.path.join(d, rel)
        dst = _nm(rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
        log("[restore] 还原", rel)
    if os.path.isdir(DATA_DST):
        shutil.rmtree(DATA_DST)
        log("[restore] 删除 data/pc/26.3")
    if os.path.exists(SHIM_DST):
        os.remove(SHIM_DST)
        log("[restore] 删除 datatypes/mc263-types.js")
    log("[restore] 完成。node_modules 已回到打补丁前状态。备份集保留于", os.path.relpath(d, PKG))


# ------------------------------------------------------------------ 各补丁
def install_data_dir():
    if os.path.isdir(DATA_DST):
        shutil.rmtree(DATA_DST)
    shutil.copytree(DATA, DATA_DST)
    log("[1] 复制数据 ->", os.path.relpath(DATA_DST, NM), "files=", len(os.listdir(DATA_DST)))


def patch_data_js():
    p = _nm(REL_DATA_JS)
    s = _read(p)
    if "'26.3':" in s:
        log("[2] data.js 已有 26.3，跳过"); return
    marker = "    }\n  },\n  'bedrock': {"
    if s.count(marker) != 1:
        raise SystemExit("data.js 定位失败，marker count=" + str(s.count(marker)))
    start = s.index("    '26.1': {")
    end = s.index("\n    }\n", start) + len("\n    }\n")
    entry = s[start:end]
    entry = entry.replace("'26.1':", "'26.3':", 1).replace("data/pc/26.1/", "data/pc/26.3/").rstrip("\n")
    _write(p, s.replace(marker, "    },\n" + entry + "\n  },\n  'bedrock': {", 1))
    log("[2] data.js 注入 '26.3' 条目")


def patch_data_paths():
    p = _nm(REL_DATAPATHS)
    d = json.loads(_read(p))
    if "26.3" in d.get("pc", {}):
        log("[3] dataPaths.json 已有 26.3，跳过"); return
    base = dict(d["pc"]["26.1"])
    for k in list(base):
        base[k] = base[k].replace("pc/26.1", "pc/26.3")
    d["pc"]["26.3"] = base
    _write(p, json.dumps(d, ensure_ascii=False, indent=2))
    log("[3] dataPaths.json 增加 26.3")


def patch_nmp_versions():
    p = _nm(REL_NMP_VER)
    s = _read(p)
    if "'26.3'" in s:
        log("[4] nmp version.js 已有 26.3，跳过"); return
    s2 = s.replace("'26.1']", "'26.1', '26.3']", 1)
    if s2 == s:
        raise SystemExit("nmp version.js supportedVersions 定位失败")
    _write(p, s2)
    log("[4] minecraft-protocol/src/version.js supportedVersions += 26.3")


def patch_chunk_index():
    p = _nm(REL_CHUNK)
    s = _read(p)
    if re.search(r"26\.3:\s*require", s):
        log("[5] prismarine-chunk 已有 26.3，跳过"); return
    s2 = s.replace("26.1: require('./pc/1.18/chunk')",
                   "26.1: require('./pc/1.18/chunk'),\n    26.3: require('./pc/1.18/chunk')", 1)
    if s2 == s:
        raise SystemExit("prismarine-chunk index 定位失败")
    _write(p, s2)
    log("[5] prismarine-chunk/src/index.js 26.3 -> 1.18 chunk")


def patch_mineflayer_and_physics():
    p = _nm(REL_MF_VER)
    s = _read(p)
    if "'26.3'" not in s:
        _write(p, s.replace("'26.1']", "'26.1', '26.3']", 1))
        log("[6a] mineflayer/lib/version.js testedVersions += 26.3")
    else:
        log("[6a] mineflayer testedVersions 已有 26.3，跳过")

    q = _nm(REL_PHYS_FEAT)
    t = _read(q)
    if '"26.3"' not in t:
        _write(q, t.replace('"26.1"]', '"26.1", "26.3"]'))
        log("[6b] prismarine-physics features.json += 26.3")
    else:
        log("[6b] prismarine-physics 已有 26.3，跳过")

    ph = _nm(REL_PHYS)
    ps = _read(ph)
    # 兼容 mineflayer 4.39.0（packet.teleportId）与 4.39.1（answerTeleport 局部变量 teleportId/yaw/pitch）
    old_4390 = "bot._client.write('teleport_confirm', { teleportId: packet.teleportId })"
    new_4390 = ("bot._client.write('teleport_confirm', { teleportId: packet.teleportId, " +
                "x: pos.x, y: pos.y, z: pos.z, yaw: newYaw, pitch: newPitch })")
    old_4391 = "bot._client.write('teleport_confirm', { teleportId })"
    new_4391 = ("bot._client.write('teleport_confirm', { teleportId, " +
                "x: pos.x, y: pos.y, z: pos.z, yaw, pitch })")
    if old_4391 in ps:
        _write(ph, ps.replace(old_4391, new_4391, 1))
        log("[6c] mineflayer 4.39.1 physics teleport_confirm += destination")
    elif old_4390 in ps:
        _write(ph, ps.replace(old_4390, new_4390, 1))
        log("[6c] mineflayer 4.39.0 physics teleport_confirm += destination")
    else:
        log("[6c] teleport_confirm 已打过或未找到，跳过")


def patch_physics_no_dup_move():
    """26.3 真实服修复：收到 position(teleport) 后不再额外发一个 position_look。

    accept_teleportation 已回显目标坐标；若再立刻发 position_look，会与同一/下一 tick 的
    移动包形成「两个移动包之间无 tick_end」，严格服（Paper/Velocity）会踢
    multiplayer.disconnect.invalid_player_movement。
    同时兼容 mineflayer 4.39.0 与 4.39.1（answerTeleport + flushReplies）。
    """
    ph = _nm(REL_PHYS)
    ps = _read(ph)
    mark = "跳过多余的 forced-move 位置包"
    if mark in ps:
        log("[6d] forced-move 去重已打，跳过")
        return
    # 4.39.1 分支：answerTeleport() 在 tickPhysics() 开头的 flushReplies() 中执行，
    # 如果再发 sendPacketPositionAndLook()，同 tick 后方的 updatePosition() 会紧接着发第二个移动包
    old_4391 = ("    }\n"
                "\n"
                "    sendPacketPositionAndLook(pos, yaw, pitch, false)\n"
                "    confirmMove()\n"
                "  }")
    new_4391 = ("    }\n"
                "\n"
                "    if (sendsTickEnd) {\n"
                "      // 26.3/1.21.2+：跳过多余的 forced-move 位置包（accept_teleportation 已回显目标坐标）；\n"
                "      // 否则 flushReplies() 在 tickPhysics() 开头先发 position_look，紧接着 updatePosition() 又发一个，\n"
                "      // 同一 tick 内出现两个移动包且中间无 tick_end，严格服会踢 invalid_player_movement。\n"
                "      lastSent.x = pos.x\n"
                "      lastSent.y = pos.y\n"
                "      lastSent.z = pos.z\n"
                "      // lastSent.yaw/pitch 在 sendPacketPositionAndLook 中使用 Notchian 角度制\n"
                "      lastSent.yaw = yaw\n"
                "      lastSent.pitch = pitch\n"
                "      lastSent.onGround = bot.entity.onGround\n"
                "      lastSent.flags = { onGround: bot.entity.onGround, hasHorizontalCollision: undefined }\n"
                "    } else {\n"
                "      sendPacketPositionAndLook(pos, yaw, pitch, false)\n"
                "    }\n"
                "    confirmMove()\n"
                "  }")
    old_4390 = ("    sendPacketPositionAndLook(pos, newYaw, newPitch, bot.entity.onGround)\n"
                "\n"
                "    shouldUsePhysics = true")
    new_4390 = ("    if (sendsTickEnd) {\n"
                "      // 26.3/1.21.2+：跳过多余的 forced-move 位置包（accept_teleportation 已回显目标坐标）；\n"
                "      // 否则该 position_look 与下一 tick 的移动包之间没有 tick_end，严格服会踢 invalid_player_movement。\n"
                "      lastSent.x = pos.x\n"
                "      lastSent.y = pos.y\n"
                "      lastSent.z = pos.z\n"
                "      lastSent.yaw = newYaw\n"
                "      lastSent.pitch = newPitch\n"
                "      lastSent.onGround = bot.entity.onGround\n"
                "      lastSent.flags = { onGround: bot.entity.onGround, hasHorizontalCollision: undefined }\n"
                "    } else {\n"
                "      sendPacketPositionAndLook(pos, newYaw, newPitch, bot.entity.onGround)\n"
                "    }\n"
                "\n"
                "    shouldUsePhysics = true")
    if old_4391 in ps:
        ps = ps.replace(old_4391, new_4391, 1)
        old2_4391 = ("        sendPacketPositionAndLook(pos, yaw, pitch, false)\n"
                     "        confirmMove()")
        new2_4391 = ("        sendPacketPositionAndLook(pos, yaw, pitch, false)\n"
                     "        if (sendsTickEnd && bot._client.state === 'play') bot._client.write('tick_end', {})\n"
                     "        confirmMove()")
        if old2_4391 in ps:
            ps = ps.replace(old2_4391, new2_4391, 1)
        _write(ph, ps)
        log("[6d] mineflayer 4.39.1 forced-move 去重 + respawn tick_end 已打")
    elif old_4390 in ps:
        ps = ps.replace(old_4390, new_4390, 1)
        # respawn 后延迟的 out-of-band 移动包：补一个 tick_end 关闭该 tick
        old2 = ("        sendPacketPositionAndLook(delayedPos, delayedYaw, delayedPitch, delayedOnGround)\n"
                "        shouldUsePhysics = true")
        new2 = ("        sendPacketPositionAndLook(delayedPos, delayedYaw, delayedPitch, delayedOnGround)\n"
                "        if (sendsTickEnd) bot._client.write('tick_end', {})\n"
                "        shouldUsePhysics = true")
        if old2 in ps:
            ps = ps.replace(old2, new2, 1)
        _write(ph, ps)
        log("[6d] mineflayer 4.39.0 forced-move 去重 + respawn tick_end 已打")
    else:
        raise SystemExit("[6d] 定位 forced-move 失败，无法打 26.3 移动去重补丁")


def patch_physics_tick_end_early():
    """chunk 未加载导致 tickPhysics 提前 return 时，也补发 tick_end，贴合 vanilla「每 tick 一个 tick_end」。
    4.39.1 已原生将 tick_end 放在 chunk 加载判断之外；本函数保留用于兼容 4.39.0。"""
    ph = _nm(REL_PHYS)
    ps = _read(ph)
    mark = "chunk 未加载也结束本 tick"
    if mark in ps:
        log("[6f] 提前返回 tick_end 已打，跳过")
        return
    if "if (bot.blockAt(bot.entity.position) != null) {" in ps and "if (sendsTickEnd) bot._client.write('tick_end', {})" in ps:
        log("[6f] mineflayer 4.39.1 原生已覆盖 chunk 未加载 tick_end，跳过")
        return
    old = "    if (bot.blockAt(bot.entity.position) == null) return // check if chunk is unloaded"
    new = ("    if (bot.blockAt(bot.entity.position) == null) { // chunk 未加载也结束本 tick\n"
           "      if (sendsTickEnd) bot._client.write('tick_end', {})\n"
           "      return\n"
           "    }")
    if old not in ps:
        log("[6f] 未找到 chunk 未加载早退行，跳过")
        return
    _write(ph, ps.replace(old, new, 1))
    log("[6f] chunk 未加载早退分支补发 tick_end")


def patch_swing_alias():
    """26.3 移除 swing，改由 punch（空包体）承载左键/挥手；mineflayer entities.js 仍写 arm_animation。
    加一个运行时别名，避免 26.3 下 write('arm_animation') 抛错。"""
    p = _nm("mineflayer/lib/plugins/entities.js")
    s = _read(p)
    mark = "swingPacketName"
    if mark in s:
        log("[6e] swing->punch 别名已打，跳过")
        return
    old = "    bot._client.write('arm_animation', packet)"
    new = ("    // 26.3 起 serverbound swing 并入 punch（空包体）；按协议是否存在 punch 选择包名。\n"
           "    const swingPacketName = (bot.registry?.protocol?.play?.toServer?.types?.packet?.[1]?.[0]?.type?.[1]?.mappings"
           " && Object.values(bot.registry.protocol.play.toServer.types.packet[1][0].type[1].mappings).includes('punch'))"
           " ? 'punch' : 'arm_animation'\n"
           "    bot._client.write(swingPacketName, swingPacketName === 'punch' ? {} : packet)")
    if old not in s:
        log("[6e] entities.js arm_animation 未找到，跳过")
        return
    _write(p, s.replace(old, new, 1))
    log("[6e] entities.js arm_animation -> punch 别名已打")


def patch_datatypes():
    shutil.copyfile(SHIM, SHIM_DST)

    mj = _nm(REL_NORM_JS)
    s = _read(mj)
    if "mc263-types" not in s:
        s = s.replace("module.exports = {",
                      "const mc263 = require('./mc263-types')\nmodule.exports = Object.assign({", 1)
        s = s.replace("  lpVec3: [readLpVec3, writeLpVec3, sizeOfLpVec3]\n}",
                      "  lpVec3: [readLpVec3, writeLpVec3, sizeOfLpVec3]\n}, mc263.interpreter)", 1)
        _write(mj, s)
        log("[7a] minecraft.js 合并 mc263 interpreter 类型")
    else:
        log("[7a] minecraft.js 已有 mc263，跳过")

    cj = _nm(REL_NORM_CJS)
    c = _read(cj)
    if "mc263-types" not in c:
        c = c.replace("module.exports = {",
                      "const mc263 = require('./mc263-types')\nmodule.exports = {", 1)
        c = c.rstrip() + "\nfor (const k of ['Read', 'Write', 'SizeOf']) Object.assign(module.exports[k], mc263.compiler[k])\n"
        _write(cj, c)
        log("[7b] compiler-minecraft.js 合并 mc263 compiler 类型")
    else:
        log("[7b] compiler-minecraft.js 已有 mc263，跳过")


# ------------------------------------------------------------------ 状态
def cmd_status():
    d = latest_dir()
    log("数据目录 data/pc/26.3:", "存在" if os.path.isdir(DATA_DST) else "不存在")
    log("datatypes/mc263-types.js:", "存在" if os.path.exists(SHIM_DST) else "不存在")
    log("备份集:", os.path.relpath(d, PKG) if backup_complete(d) else "无")
    log("各文件状态:")
    for rel in TARGETS:
        log("  -", rel, "->", "已打补丁" if is_patched(rel) else "原始")


def cmd_apply(refresh=False):
    if not os.path.isdir(DATA):
        raise SystemExit("先生成数据: python3 scripts/build_263.py")

    already = (all(is_patched(rel) for rel in TARGETS)
               and os.path.isdir(DATA_DST) and os.path.exists(SHIM_DST))
    if already and not refresh:
        # 已打补丁时仍幂等重拷 data/pc/26.3：build_263.py 重建数据（如 entities.json 全表 id）后可直接复跑生效。
        install_data_dir()
        log("[skip] 引擎补丁已是安装态；已幂等重拷 data/pc/26.3。用 --status 查看，--restore 还原。")
        return

    # 先备份原始文件（在任何修改之前）
    create_backup(force=refresh)

    install_data_dir()
    patch_data_js()
    patch_data_paths()
    patch_nmp_versions()
    patch_chunk_index()
    patch_mineflayer_and_physics()
    patch_physics_no_dup_move()
    patch_physics_tick_end_early()
    patch_swing_alias()
    patch_datatypes()

    bad = [rel for rel in TARGETS if not is_patched(rel)]
    if bad or not os.path.isdir(DATA_DST) or not os.path.exists(SHIM_DST):
        raise SystemExit("[verify][失败] 安装后校验未通过: " + ", ".join(bad))
    log("[ok] 安装完成并自检通过。备份集:", os.path.relpath(latest_dir(), PKG))
    log("     验证: node -e \"console.log(require('minecraft-data')('26.3').version)\"")
    log("     回滚: python3 scripts/install_263.py --restore")


def main():
    ap = argparse.ArgumentParser(description="安装/回滚 26.3 数据集与引擎补丁")
    ap.add_argument("--restore", action="store_true", help="从备份还原到打补丁前")
    ap.add_argument("--status", action="store_true", help="查看安装/备份状态")
    ap.add_argument("--refresh-backup", action="store_true",
                    help="强制重建备份集（应先 --restore 到原始态再使用）")
    args = ap.parse_args()
    if args.status:
        cmd_status(); return
    if args.restore:
        cmd_restore(); return
    cmd_apply(refresh=args.refresh_backup)


if __name__ == "__main__":
    main()
