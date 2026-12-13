#!/usr/bin/env node
'use strict'
/*
 * replay_captured_263.js — 用真实抓包帧回放，复现 mineflayer 解码失败
 * -------------------------------------------------------------------
 * 数据来源：mc-data-26.3/scripts/capture/capture.js 在 Pumpkin 26.3(协议777) 上抓到的
 *           真实入站包 body（= 包 id varint + 参数，未含外层 length 前缀）。
 * 解析器：minecraft-protocol 的 26.3 play toClient 反序列化器（与 mineflayer 运行时同源）。
 * 判定：
 *   full      —— 恰好消费全部字节（metadata.size === buffer.length），即「解析满意」
 *   partial   —— 只读了部分字节（metadata.size < buffer.length），即「解析不满」（对应生产 “Chunk size N 只读 M”）
 *   error     —— 抛异常（对应生产 “Missing characters in string / array size abnormally large” 等）
 *
 * 用法： node mc-data-26.3/test/replay_captured_263.js [--verbose]
 * 退出码： 0 = 全部符合预期（真实现象稳定复现）；1 = 有偏差。
 */
const fs = require('fs')
const path = require('path')
const MFDIR = path.resolve(__dirname, '..', '..', 'node_modules')
const mc = require(path.join(MFDIR, 'minecraft-protocol'))
const md = require(path.join(MFDIR, 'minecraft-data'))('26.3')

const FIX = path.resolve(__dirname, 'fixtures')
const VERBOSE = process.argv.includes('--verbose')

// play/toClient id -> name
const toClient = md.protocol.play.toClient.types.packet[1][0].type[1].mappings
const idToName = {}
for (const k in toClient) idToName[parseInt(k, 16)] = toClient[k]

function readVarInt (b, off) {
  let num = 0; let shift = 0; let byte
  do { if (off >= b.length) throw new Error('eof'); byte = b[off++]; num |= (byte & 0x7f) << shift; shift += 7 } while (byte & 0x80)
  return { value: num >>> 0, size: off }
}

const de = mc.createDeserializer({ state: 'play', version: '26.3', isServer: false, noErrorLogging: true })
function decode (body) {
  try {
    const pkt = de.parsePacketBuffer(Buffer.from(body))
    return { status: pkt.metadata.size === body.length ? 'full' : 'partial', size: pkt.metadata.size, pkt }
  } catch (e) {
    return { status: 'error', size: null, error: e.message || String(e) }
  }
}

/*
 * 期望表：每个 fixture 断言「当前数据集的解析结果」。这些是抓包当时的真实现象，
 * 修复协议后应更新期望（届时预期应改为 full）。
 *  - status: 期望的解析状态 full/partial/error
 *  - match : （error 时）错误信息需包含的子串
 *  - note : 说明
 */
const EXPECT = {
  'set_slot_stone.hex': { status: 'full', note: '对照：无组件普通物品' },
  'set_slot_custom_name.hex': { status: 'full', note: '对照：自定义名' },
  'set_slot_written_book.hex': { status: 'full', note: '成书 written_book_content（修复 SlotComponentType 后 full）' },
  'set_slot_writable_book.hex': { status: 'full', note: '书与笔 writable_book_content（修复后 full）' },
  'set_slot_shulker_box.hex': { status: 'full', note: '潜影盒 container（修复后 full）' },
  'set_slot_chest_shulker.hex': { status: 'full', note: '箱子内潜影盒 container（修复后 full）' },
  'set_slot_bundle.hex': { status: 'full', note: '收纳袋 bundle_contents（修复后 full）' },
  'window_items_empty.hex': { status: 'full', note: '对照：空容器 window_items' },
  'window_items_with_items.hex': { status: 'full', note: '有内容容器 window_items（修复后 full，生产致命类已根治）' },
  'entity_metadata_particles_a.hex': { status: 'full', note: 'entity_metadata particles（修复 Particle 表后 full）' },
  'entity_metadata_particles_b.hex': { status: 'full', note: 'entity_metadata particles（修复后 full）' },
  'advancement_join_a.hex': { status: 'full', note: 'advancements 全量包' },
  'advancement_join_b.hex': { status: 'full', note: 'advancements 全量包' }
}

const files = fs.readdirSync(FIX).filter(f => f.endsWith('.hex')).sort()
let ok = true
const rows = []
for (const f of files) {
  const hex = fs.readFileSync(path.join(FIX, f), 'utf8').trim()
  const body = Buffer.from(hex, 'hex')
  let id = null; let name = null
  try { const v = readVarInt(body, 0); id = v.value; name = idToName[id] || null } catch (_) {}
  const r = decode(body)
  const exp = EXPECT[f] || { status: 'full' }
  let pass = r.status === exp.status
  if (pass && exp.status === 'error' && exp.match) pass = (r.error || '').includes(exp.match)
  if (!pass) ok = false
  const line = `${pass ? 'PASS' : 'FAIL'} ${f.padEnd(34)} ${String(name).padEnd(18)} id=0x${(id == null ? '?' : id.toString(16))} len=${body.length} => ${r.status}${r.status === 'partial' ? '(' + r.size + ')' : ''}${r.error ? ' [' + r.error + ']' : ''}  expect=${exp.status}${exp.match ? '/' + exp.match : ''}`
  console.log(line)
  rows.push({ file: f, name, id, len: body.length, status: r.status, size: r.size, error: r.error, expect: exp.status, pass, note: exp.note })
  if (VERBOSE && r.status === 'full') console.log('    parsed:', JSON.stringify(r.pkt.data.params).slice(0, 240))
}

// 分组小结
const summary = { total: rows.length, pass: rows.filter(x => x.pass).length, fail: rows.filter(x => !x.pass).length }
console.log('\n== SUMMARY ==', JSON.stringify(summary))
const byStatus = {}
for (const x of rows) byStatus[x.status] = (byStatus[x.status] || 0) + 1
console.log('当前解析状态分布:', JSON.stringify(byStatus))
console.log(ok ? 'ALL REPLAY EXPECTATIONS MATCHED（真实现象稳定复现）' : 'SOME REPLAY EXPECTATIONS FAILED')
process.exit(ok ? 0 : 1)
