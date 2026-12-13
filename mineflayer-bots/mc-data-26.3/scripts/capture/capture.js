#!/usr/bin/env node
'use strict'
/*
 * capture.js — 26.3(协议777) 入站原始帧抓包工具
 * ---------------------------------------------------------------
 * 原理：劫持 protodef 的 FullPacketParser.prototype.parsePacketBuffer，
 * 在“反序列化之前”拿到每个入站包的原始 body（= 包 id varint + 参数），
 * 因此即便我们的 schema 解析失败/半解析，也能拿到真实线上字节（真值来源）。
 *
 * 记录：
 *   { seq, state, id, idHex, name, bytes_len, hex, size, full, error }
 *   - full = (反序列化读取字节数 size === bytes_len)
 *   - error = 抛错信息（数组过大 / Missing characters 等）
 * 只对“关注包”(见 TARGETS) 或 解析失败/半解析 的包保存 hex，避免 chunk 等大包爆内存。
 *
 * 用法：
 *   node capture.js --mode sniff      --tag sniff   --ms 12000
 *   node capture.js --mode items      --tag items   --ms 20000
 *   node capture.js --mode entity     --tag entity  --ms 20000
 *   node capture.js --mode advancement --tag adv     --ms 15000
 *   node capture.js --mode all        --tag all     --ms 45000
 * 可选：--user cap1  --host 127.0.0.1 --port 25565 --out <dir>
 *
 * 产出：<out>/<tag>.json   以及 <out>/<tag>.summary.txt
 * 默认 out = mc-data-26.3/.work/captures
 */
const path = require('path')
const fs = require('fs')

const MFDIR = path.resolve(__dirname, '..', '..', '..', 'node_modules')
const protodef = require(path.join(MFDIR, 'protodef'))
const mcData = require(path.join(MFDIR, 'minecraft-data'))
const md = mcData('26.3')

// ---- 参数解析 ----
const argv = process.argv.slice(2)
function arg (name, def) {
  const i = argv.indexOf('--' + name)
  if (i >= 0 && i + 1 < argv.length) return argv[i + 1]
  return def
}
const MODE = arg('mode', 'sniff')
const TAG = arg('tag', MODE)
const HOST = arg('host', '127.0.0.1')
const PORT = parseInt(arg('port', '25565'), 10)
const USER = arg('user', 'cap1')
const RUN_MS = parseInt(arg('ms', '15000'), 10)
const OUT = path.resolve(arg('out', path.resolve(__dirname, '..', '..', '.work', 'captures')))
const VERBOSE = argv.includes('--verbose')

// 关注包名（26.3 数据集名）：容器/物品、实体元数据、进度
const TARGETS = new Set([
  'set_slot', 'window_items', 'entity_metadata', 'advancements',
  'set_entity_data', 'set_equipment'
])

// ---- 各 state 的 toClient id->name ----
const NAME_MAPS = {}
function buildMap (state) {
  try {
    const t = md.protocol[state].toClient.types.packet
    const mp = t[1][0].type[1].mappings
    const m = {}
    for (const k in mp) m[parseInt(k, 16)] = mp[k]
    NAME_MAPS[state] = m
  } catch (e) { NAME_MAPS[state] = {} }
}
;['play', 'configuration', 'login', 'handshaking', 'status'].forEach(buildMap)

function readVarInt (buf, off) {
  let num = 0; let shift = 0; let byte
  do {
    if (off >= buf.length) throw new Error('varint eof')
    byte = buf[off++]
    num |= (byte & 0x7f) << shift
    shift += 7
  } while (byte & 0x80)
  return { value: num >>> 0, size: off }
}

// ---- 劫持 parsePacketBuffer ----
const CAP = {
  records: [],
  seq: 0,
  state: 'handshaking',
  currentPlay: false,
  seen: new Map() // 去重：sig -> record（重复只计数）
}
const origParse = protodef.FullPacketParser.prototype.parsePacketBuffer
protodef.FullPacketParser.prototype.parsePacketBuffer = function (buffer) {
  const state = CAP.state
  let result = null; let err = null
  try {
    result = origParse.call(this, buffer)
  } catch (e) {
    err = e
  }
  // 只关心 play 状态（也记录 login/config 的失败帧，便于排查）
  try {
    let id = null; let name = null
    try { const v = readVarInt(buffer, 0); id = v.value; name = (NAME_MAPS[state] || {})[id] || null } catch (_) {}
    const isPlay = state === 'play'
    const isTarget = isPlay && name && TARGETS.has(name)
    const partial = result && result.metadata && result.metadata.size !== buffer.length
    const failed = !!err
    if (isPlay || failed) {
      const rec = {
        seq: CAP.seq++,
        state,
        id,
        idHex: id == null ? null : '0x' + id.toString(16),
        name,
        bytes_len: buffer.length,
        size: result && result.metadata ? result.metadata.size : null,
        full: result && result.metadata ? result.metadata.size === buffer.length : false,
        partial: !!partial,
        error: failed ? (err.message || String(err)) : null
      }
      // 保存 hex：目标包 / 失败 / 半解析
      if (isTarget || failed || partial) rec.hex = buffer.toString('hex')
      // 去重：同一 (state,name,len,hex,error) 只保留一条，重复计数（避免“坏物品每 tick 重同步”刷屏）
      if (rec.hex) {
        const sig = state + '|' + name + '|' + rec.bytes_len + '|' + rec.hex + '|' + (rec.error || '-')
        const prev = CAP.seen.get(sig)
        if (prev) { prev.repeats = (prev.repeats || 1) + 1; if (err) throw err; return result }
        rec.repeats = 1
        CAP.seen.set(sig, rec)
      }
      CAP.records.push(rec)
      if (rec.error || rec.partial) {
        console.log('[capture] ' + (rec.error ? 'FAIL' : 'PARTIAL') + ' state=' + state +
          ' id=' + rec.idHex + ' name=' + rec.name + ' len=' + rec.bytes_len + ' size=' + rec.size +
          (rec.error ? ' err=' + rec.error : ''))
      } else if (isTarget) {
        console.log('[capture] TARGET id=' + rec.idHex + ' name=' + rec.name + ' len=' + rec.bytes_len +
          ' full=' + rec.full + ' size=' + rec.size)
      }
    }
  } catch (e) { /* 记录逻辑自身异常忽略 */ }
  if (err) throw err
  return result
}

// ---- 建立 bot ----
function loadMineflayer () {
  const mfVersion = require(path.join(MFDIR, 'mineflayer', 'lib', 'version'))
  for (const v of ['26.3', '26.1']) if (!mfVersion.testedVersions.includes(v)) mfVersion.testedVersions.push(v)
  mfVersion.latestSupportedVersion = mfVersion.testedVersions[mfVersion.testedVersions.length - 1]
  return require(path.join(MFDIR, 'mineflayer'))
}
const mineflayer = loadMineflayer()

console.log(`[capture] mode=${MODE} tag=${TAG} -> ${HOST}:${PORT} user=${USER} ver=26.3 ms=${RUN_MS}`)

const bot = mineflayer.createBot({
  host: HOST, port: PORT, username: USER, auth: 'offline',
  version: '26.3', hideErrors: false, physicsEnabled: false,
  plugins: { particle: false, fishing: false }
})
bot.on('error', (e) => { if (VERBOSE) console.log('[capture] bot error:', e && e.message) })
bot.on('kicked', (r) => console.log('[capture] KICKED ' + (typeof r === 'string' ? r : JSON.stringify(r))))
bot._client.on('state', (s) => { CAP.state = s; console.log('[capture] state ->', s) })

const sleep = (ms) => new Promise(r => setTimeout(r, ms))
const sent = []

function send (cmd, note) {
  try { bot.chat(cmd); sent.push({ cmd, note }); console.log('[cmd] ' + cmd + (note ? '  # ' + note : '')) } catch (e) { console.log('[cmd][ERR] ' + cmd + ' ' + e.message) }
}

async function runItems () {
  // 直接给出带组件/NBT 的物品，触发 set_slot / window_items
  // 顺序：普通物品 -> 附魔 -> 自定义名(尝试现代组件语法，失败再退化) -> 书面书/药水/头颅
  const cmds = [
    ['/gamemode creative ' + USER, '创造模式，避免捡取流程'],
    ['/give ' + USER + ' minecraft:stone 1', '基线物品（无组件）'],
    ['/give ' + USER + ' minecraft:diamond_sword 1', '普通剑'],
    ['/give ' + USER + ' minecraft:written_book 1', '书面书（written_book_content 组件/NBT）'],
    ['/give ' + USER + ' minecraft:enchanted_book 1', '附魔书（stored_enchantments 组件）'],
    ['/give ' + USER + ' minecraft:potion 1', '药水（potion_contents 组件）'],
    ['/give ' + USER + ' minecraft:player_head 1', '玩家头颅（profile 组件）'],
    ['/give ' + USER + ' minecraft:bundle 1', '收纳袋（container 组件）'],
    ['/give ' + USER + ' minecraft:diamond_pickaxe 1', '钻石镐（待附魔）'],
    ['/enchant ' + USER + ' minecraft:sharpness 5', '附魔：锋利5（enchantments 组件）'],
    ['/enchant ' + USER + ' minecraft:unbreaking 3', '附魔：耐久3'],
    ['/give ' + USER + ' minecraft:diamond_chestplate 1', '胸甲（待命名）'],
    ['/give ' + USER + ' minecraft:netherite_sword 1', '下界合金剑'],
    ['/enchant ' + USER + ' minecraft:fire_aspect 2', '附魔：火焰附加2'],
    ['/give ' + USER + ' minecraft:writable_book 1', '书与笔（writable_book_content）'],
    ['/give ' + USER + ' minecraft:splash_potion 1', '喷溅药水'],
    ['/give ' + USER + ' minecraft:goat_horn 1', '山羊角（instrument 组件，26.1+ 直接 holder）'],
    ['/give ' + USER + ' minecraft:music_disc_cat 1', '唱片（jukebox_playable 组件，26.1+ 直接 holder）']
  ]
  for (const [c, n] of cmds) { send(c, n); await sleep(700) }
  // 尝试现代内联组件语法（Pumpkin 已确认支持）
  send('/give ' + USER + ' minecraft:diamond_sword[minecraft:custom_name="CapturedBlade"] 1', '内联 custom_name 组件（若支持）')
  await sleep(700)
  send('/give ' + USER + ' minecraft:stick[minecraft:enchantments={"minecraft:sharpness":5}] 1', '内联 enchantments 组件（若支持）')
  await sleep(700)
  // ==== 关键：带“真实 NBT/结构化组件内容”的物品，最可能触发 SlotComponent→anonymousNbt 巨型数组 ====
  const rich = [
    ['/give ' + USER + ' minecraft:written_book[minecraft:written_book_content={title:"CapTitle",author:"CapAuth",pages:["page one hello","page two world"]}] 1', '成书含 pages 数组（written_book_content）'],
    ['/give ' + USER + ' minecraft:writable_book[minecraft:writable_book_content={pages:["draft a","draft b"]}] 1', '书与笔含 pages（writable_book_content）'],
    ['/give ' + USER + " minecraft:paper[minecraft:custom_name='{\"text\":\"NamedPaper\",\"color\":\"gold\"}',minecraft:lore=['{\"text\":\"LoreLine1\"}','{\"text\":\"LoreLine2\"}']] 1", 'custom_name(JSON文本NBT)+lore 数组'],
    ['/give ' + USER + ' minecraft:stick[minecraft:custom_data={mykey:"myval",num:42}] 1', 'custom_data 复合 NBT'],
    ['/give ' + USER + ' minecraft:bundle[minecraft:bundle_contents=[{item:{id:"minecraft:emerald",count:7}}]] 1', 'bundle_contents 物品数组'],
    ['/give ' + USER + ' minecraft:shulker_box[minecraft:container=[{slot:0,item:{id:"minecraft:diamond",count:5}},{slot:1,item:{id:"minecraft:gold_ingot",count:9}}]] 1', 'container 组件（潜影盒内含物品数组）'],
    ['/give ' + USER + ' minecraft:netherite_chestplate[minecraft:enchantments={"minecraft:protection":4,"minecraft:thorns":3}] 1', '多附魔 map 组件'],
    ['/give ' + USER + ' minecraft:potion[minecraft:potion_contents={potion:"minecraft:strong_healing"}] 1', 'potion_contents 结构化组件'],
    ['/give ' + USER + ' minecraft:player_head[minecraft:profile={name:"Notch"}] 1', 'profile 组件（含 name）'],
    ['/give ' + USER + ' minecraft:golden_apple[minecraft:custom_name="{\\"text\\":\\"GoldenApple\\"}"] 1', 'custom_name 为 JSON 文本形式']
  ]
  for (const [c, n] of rich) { send(c, n); await sleep(750) }
  await sleep(800)
  // ==== 第二批：专门带“数组/复合 NBT”的组件（最易触发 array size abnormally large）====
  const rich2 = [
    ['/give ' + USER + ' minecraft:knowledge_book[minecraft:recipes=["minecraft:stone","minecraft:dirt","minecraft:apple"]] 1', 'recipes 字符串数组'],
    ['/give ' + USER + ' minecraft:firework_rocket[minecraft:fireworks={flight_duration:2,explosions:[{shape:"small_ball",colors:[16711680,65280],trail:true,flicker:true}]}] 1', 'fireworks 复合 NBT(爆炸数组)'],
    ['/give ' + USER + ' minecraft:white_banner[minecraft:banner_patterns=[{pattern:"minecraft:stripe_top",color:"red"},{pattern:"minecraft:border",color:"blue"}]] 1', 'banner_patterns 数组'],
    ['/give ' + USER + ' minecraft:crossbow[minecraft:charged_projectiles=[{id:"minecraft:arrow",count:3}]] 1', 'charged_projectiles 物品数组'],
    ['/give ' + USER + ' minecraft:suspicious_stew[minecraft:suspicious_stew_effects=[{id:"minecraft:night_vision",duration:100}]] 1', 'suspicious_stew_effects 数组'],
    ['/give ' + USER + ' minecraft:goat_horn[minecraft:instrument="minecraft:ponder_goat_horn"] 1', 'instrument 组件'],
    ['/give ' + USER + ' minecraft:stick[minecraft:custom_data={myints:[I;1,2,3,4],mylist:[1,2,3],mystr:"abc"}] 1', 'custom_data 含 intArray/list（byteArray 风险）'],
    ['/give ' + USER + ' minecraft:map[minecraft:map_id=3] 1', 'map 组件'],
    ['/give ' + USER + ' minecraft:filled_map[minecraft:map_id=5,minecraft:map_decorations={} ] 1', 'filled_map 组件'],
    ['/give ' + USER + ' minecraft:music_disc_cat 1', '唱片(默认组件)']
  ]
  for (const [c, n] of rich2) { send(c, n); await sleep(750) }
  await sleep(1200)
}

async function runEntity () {
  // 传送到空旷处，summon 多种实体，捕获 entity_metadata（含粒子/展示字段），并给自身加效果
  send('/gamemode creative ' + USER, '创造')
  send('/tp ' + USER + ' 0 100 0', '抬高到空旷平面')
  await sleep(1000)
  const summons = [
    'minecraft:area_effect_cloud',
    'minecraft:item',
    'minecraft:armor_stand',
    'minecraft:zombie',
    'minecraft:warden',
    'minecraft:glow_item_frame',
    'minecraft:block_display',
    'minecraft:item_display',
    'minecraft:text_display'
  ]
  for (const e of summons) { send('/summon ' + e + ' ~ ~ ~', 'summon ' + e); await sleep(600) }
  send('/effect give ' + USER + ' minecraft:speed 30 1', '自身效果→entity_effect+metadata')
  await sleep(400)
  send('/effect give ' + USER + ' minecraft:glowing 30 1', '发光效果')
  await sleep(400)
  // 粒子命令也可能触发客户端粒子，但 entity_metadata 主要靠实体；再来几个带粒子的实体
  send('/summon minecraft:area_effect_cloud ~2 ~ ~ {particle:"minecraft:sonic_boom"}', '区域效果云 sonic_boom 粒子')
  await sleep(600)
  send('/summon minecraft:area_effect_cloud ~-2 ~ ~ {particle:"minecraft:flame",Radius:3.0f}', '区域效果云 flame 粒子')
  await sleep(1200)
}

async function runAdvancement () {
  // 触发 advancements 包：加入时服务端本就会下发全部进度；再显式 grant 一次
  send('/gamemode creative ' + USER, '创造')
  const cmds = [
    '/advancement grant ' + USER + ' everything',
    '/advancement grant ' + USER + ' only minecraft:story/root',
    '/advancement grant ' + USER + ' from minecraft:story/root everything',
    '/advancement revoke ' + USER + ' only minecraft:story/root'
  ]
  for (const c of cmds) { send(c, 'advancement'); await sleep(900) }
  await sleep(800)
}

async function runSniff () {
  // 仅观察：连接后静置，记录 join 期间的所有失败/半解析/目标包
  await sleep(500)
}

async function runContainer () {
  // 放置箱子→用 /item replace 塞入带组件物品→打开箱子，触发「有内容的 window_items」
  const Vec3 = require(path.join(MFDIR, 'vec3')).Vec3
  send('/gamemode creative ' + USER, '创造')
  await sleep(600)
  const p = bot.entity.position
  const bx = Math.floor(p.x) + 3; const by = Math.floor(p.y); const bz = Math.floor(p.z)
  send(`/setblock ${bx} ${by} ${bz} minecraft:chest`, '放箱子')
  await sleep(800)
  const fills = [
    [`/item replace block ${bx} ${by} ${bz} container.0 with minecraft:written_book[minecraft:written_book_content={title:"CapTitle",author:"CapAuth",pages:["c-page one","c-page two"]}] 1`, '箱内 written_book 带 pages'],
    [`/item replace block ${bx} ${by} ${bz} container.1 with minecraft:shulker_box[minecraft:container=[{slot:0,item:{id:"minecraft:diamond",count:5}}]] 1`, '箱内潜影盒(container 组件)'],
    [`/item replace block ${bx} ${by} ${bz} container.2 with minecraft:bundle[minecraft:bundle_contents=[{item:{id:"minecraft:emerald",count:7}}]] 1`, '箱内收纳袋(bundle_contents)'],
    [`/item replace block ${bx} ${by} ${bz} container.3 with minecraft:diamond_sword[minecraft:custom_name="ChestBlade"] 1`, '箱内自定义名剑'],
    [`/item replace block ${bx} ${by} ${bz} container.4 with minecraft:stone 64`, '箱内普通石头对照组']
  ]
  for (const [c, n] of fills) { send(c, n); await sleep(500) }
  // 打开箱子
  try {
    const waitBlock = async (n) => { for (let i = 0; i < 40; i++) { const b = bot.blockAt(new Vec3(bx, by, bz)); if (b && b.name === 'chest') return b; await sleep(150) } return null }
    const block = await waitBlock()
    console.log('[capture] chest block=' + (block && block.name))
    if (block) {
      const win = await bot.openContainer(block)
      console.log('[capture] opened container windowId=' + (win && win.id))
      // 逐格读取，确认服务端下发的物品（mineflayer 侧可能因解析失败而不全）
      try { console.log('[capture] container slots=' + win.containerItems().length) } catch (e) {}
      await sleep(1500)
      try { win.close() } catch (e) {}
    }
  } catch (e) { console.log('[capture] openContainer err: ' + (e && e.message)) }
  await sleep(800)
}

let spawned = false
bot.once('spawn', async () => {
  spawned = true
  console.log('[capture] SPAWN pos=' + JSON.stringify(bot.entity && bot.entity.position))
  await sleep(1500) // 等 join 批次包（含 advancements）先到达
  try {
    if (MODE === 'items') await runItems()
    else if (MODE === 'entity') await runEntity()
    else if (MODE === 'advancement') await runAdvancement()
    else if (MODE === 'container') await runContainer()
    else if (MODE === 'all') { await runAdvancement(); await runItems(); await runEntity() }
    else await runSniff()
  } catch (e) { console.log('[capture] trigger error: ' + (e && e.stack || e)) }
  await sleep(2500)
  finish()
})

function finish () {
  try { fs.mkdirSync(OUT, { recursive: true }) } catch (e) {}
  // 汇总
  const nameCount = {}
  for (const r of CAP.records) {
    if (!r.name) continue
    nameCount[r.name] = nameCount[r.name] || { n: 0, fail: 0, partial: 0, maxlen: 0 }
    const g = nameCount[r.name]; g.n++
    if (r.error) g.fail++
    if (r.partial) g.partial++
    if (r.bytes_len > g.maxlen) g.maxlen = r.bytes_len
  }
  const summary = {
    tag: TAG, mode: MODE, host: HOST, port: PORT, user: USER,
    captured_at: new Date().toISOString(),
    total_records: CAP.records.length,
    targets_and_failures: CAP.records.filter(r => TARGETS.has(r.name) || r.error || r.partial),
    name_counts: nameCount,
    commands_sent: sent
  }
  const jp = path.join(OUT, TAG + '.json')
  fs.writeFileSync(jp, JSON.stringify(summary, null, 2))
  const lines = []
  lines.push('== capture ' + TAG + ' mode=' + MODE + ' records=' + CAP.records.length + ' @ ' + summary.captured_at)
  for (const [n, g] of Object.entries(nameCount)) lines.push(String(n).padEnd(22) + ' n=' + g.n + ' fail=' + g.fail + ' partial=' + g.partial + ' maxlen=' + g.maxlen)
  lines.push('-- targeted/failed/partial frames --')
  for (const r of summary.targets_and_failures) {
    lines.push(`#${r.seq} ${r.state} ${r.idHex} ${r.name} len=${r.bytes_len} size=${r.size} full=${r.full} partial=${r.partial} err=${r.error || '-'} hexlen=${r.hex ? r.hex.length / 2 : 0}`)
  }
  const tp = path.join(OUT, TAG + '.summary.txt')
  fs.writeFileSync(tp, lines.join('\n') + '\n')
  console.log('\n' + lines.join('\n'))
  console.log('\n[capture] wrote ' + jp)
  try { bot.quit() } catch (e) {}
  setTimeout(() => process.exit(0), 400)
}

// 兜底超时
setTimeout(() => {
  if (!spawned) { console.log('[capture] TIMEOUT no spawn, state=' + bot._client.state); finish() }
}, Math.max(RUN_MS, 30000))
