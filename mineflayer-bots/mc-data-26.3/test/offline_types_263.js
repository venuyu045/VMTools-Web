'use strict'
/*
 * 26.3 自定义 protodef 类型的离线自测（不依赖测试服）。
 * 直接构造符合 26.3 wire 的帧体，用 nmp 的 play 反序列化器解析，断言：
 *  - update_light 的 BitSet 掩码与 nibble 数组
 *  - move_entity_pos / move_entity_pos_rot 的 stepped delta
 *  - sync_entity_position 的 position path
 *  - world_particles 的 26.3 重排（用一个已知真实帧）
 */
const path = require('path')
const MFDIR = path.resolve(__dirname, '..', '..', 'node_modules')
const mc = require(path.join(MFDIR, 'minecraft-protocol'))
const md = require(path.join(MFDIR, 'minecraft-data'))('26.3')

function idOf (phase, dir, name) {
  const mp = md.protocol[phase][dir].types.packet[1][0].type[1].mappings
  for (const k in mp) if (mp[k] === name) return parseInt(k, 16)
  throw new Error('no id ' + name)
}
const de = mc.createDeserializer({ state: 'play', version: '26.3', isServer: false, noErrorLogging: true })
function decode (body) {
  const pkt = de.parsePacketBuffer(Buffer.from(body))
  return { pkt, full: pkt.metadata.size === body.length }
}
let ok = true
function assert (cond, msg) { console.log((cond ? 'PASS ' : 'FAIL ') + msg); if (!cond) ok = false }

// ---- update_light: id + chunkX/chunkZ + 4 bitsets + 2 nibble lists
{
  const id = idOf('play', 'toClient', 'update_light')
  const body = [id, 0x00, 0x00, /*sky*/ 0x02, 0x03, 0x00, /*block*/ 0x00, /*emptySky*/ 0x01, 0x01, /*emptyBlock*/ 0x00, /*skyLight count*/0x01, 0x02, 0x11, 0x22, /*blockLight count*/0x00]
  const r = decode(body)
  assert(r.full, 'update_light consumes all bytes (' + r.pkt.metadata.size + '/' + body.length + ')')
  const p = r.pkt.data.params
  assert(Array.isArray(p.skyLightMask) && p.skyLightMask.length === 1 && p.skyLightMask[0][1] === 3, 'update_light skyLightMask == [[0,3]]')
  assert(p.skyLight.length === 1 && p.skyLight[0].length === 2, 'update_light skyLight[0] 2 bytes')
}

// ---- move_entity_pos: id + entityId + properties(step0) + 3 shorts
{
  const id = idOf('play', 'toClient', 'rel_entity_move')
  const body = [id, 0x07, /*props stepcount0,onground1*/ 0x01, 0x00, 0x05, 0x00, 0x02, 0x00, 0x03]
  const r = decode(body)
  assert(r.full, 'move_entity_pos consumes all')
  const p = r.pkt.data.params
  assert(p.entityId === 7 && p.dX === 5 && p.dY === 2 && p.dZ === 3 && p.onGround === true, 'move_entity_pos stepped(0) fields')
}

// ---- move_entity_pos_rot with 1 step: id + eid + props(count1<<1|1=3) + [ticks=2,dx=1,dy=2,dz=3] + yaw,pitch
{
  const id = idOf('play', 'toClient', 'entity_move_look')
  const body = [id, 0x09, 0x03, 0x02, 0x00, 0x01, 0x00, 0x02, 0x00, 0x03, 0x10, 0x20]
  const r = decode(body)
  assert(r.full, 'move_entity_pos_rot consumes all')
  const p = r.pkt.data.params
  assert(p.entityId === 9 && p.steps.length === 1 && p.steps[0].ticks === 2 && p.yaw === 0x10 && p.pitch === 0x20, 'move_entity_pos_rot stepped(1) fields')
}

// ---- sync_entity_position linear: id + eid + type0 + 3 doubles + yaw/pitch f32 + onGround
{
  const id = idOf('play', 'toClient', 'sync_entity_position')
  const buf = Buffer.alloc(1 + 1 + 1 + 24 + 8 + 1)
  let o = 0
  buf[o++] = id; buf[o++] = 3; buf[o++] = 0
  buf.writeDoubleBE(1.5, o); o += 8
  buf.writeDoubleBE(64, o); o += 8
  buf.writeDoubleBE(-2.25, o); o += 8
  buf.writeFloatBE(90, o); o += 4
  buf.writeFloatBE(45, o); o += 4
  buf[o++] = 1
  const r = decode(buf)
  assert(r.full, 'sync_entity_position consumes all')
  const p = r.pkt.data.params
  assert(p.entityId === 3 && p.x === 1.5 && p.y === 64 && p.z === -2.25 && p.yaw === 90 && p.onGround === true, 'sync_entity_position linear fields')
}

// ---- world_particles 已知真实帧
{
  const hex = '3003000040804c000000000040482000000000004081ec00000000003ecccccd3ecccccd3ecccccd3f0000003f0000003f0000000200'
  const r = decode(Buffer.from(hex, 'hex'))
  assert(r.full, 'world_particles real frame consumes all')
  const p = r.pkt.data.params
  assert(p.particle.type === 'bubble' && p.amount === 2 && p.x === 521.5, 'world_particles real frame fields')
}

console.log(ok ? '\nALL OFFLINE TYPE TESTS PASSED' : '\nSOME OFFLINE TYPE TESTS FAILED')
process.exit(ok ? 0 : 1)
