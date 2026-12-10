'use strict'
/*
 * 26.3(协议777) 专用 protodef 自定义类型（供 minecraft-protocol 编译型/解释型两条路径共用）。
 * 对应 UMPK Wire/WorldCodecShared.cs(ReadBitSetMask) 与 Wire/EntityCodecShared.cs
 * (ReadSteppedDeltas / ReadPositionPath)。
 *
 * 由 install_263.py 复制到 node_modules/minecraft-protocol/src/datatypes/mc263-types.js，
 * 并在 minecraft.js 与 compiler-minecraft.js 里合并注册。
 */
const protodef = require('protodef')
const [readVarInt, writeVarInt, sizeOfVarInt] = protodef.types.varint
const PartialReadError = protodef.utils.PartialReadError

// ------------------------------------------------------------------ bitset263
// 读：VarInt 字节长度 + 小端字节(BitSet.toByteArray) -> [[high32,low32], ...]（与 protodef i64 的 SignedBigInt 同型）
function readBitset263 (buffer, offset) {
  const { value: len, size: vsize } = readVarInt(buffer, offset)
  if (offset + vsize + len > buffer.length) throw new PartialReadError()
  const start = offset + vsize
  const end = start + len
  const nLongs = Math.ceil(len / 8)
  const out = []
  for (let g = 0; g < nLongs; g++) {
    const lo = readI32LEBounded(buffer, start + g * 8, end)
    const hi = readI32LEBounded(buffer, start + g * 8 + 4, end)
    out.push([hi, lo])
  }
  return { value: out, size: vsize + len }
}

function readI32LEBounded (buf, pos, end) {
  let v = 0
  for (let i = 0; i < 4; i++) {
    const p = pos + i
    const b = p < end ? buf[p] : 0
    v |= b << (i * 8)
  }
  return v | 0
}

function bitsetToBytes (value) {
  // value: [[hi,lo],...] 取最长非零 long 的有效字节（canonical BitSet.toByteArray）
  let end = value.length
  while (end > 0 && ((value[end - 1][0] | 0) === 0 && (value[end - 1][1] | 0) === 0)) end--
  if (end === 0) return Buffer.alloc(0)
  let total = end * 8
  // 去掉最后一个 long 的高位 0 字节
  while (total > 0) {
    const idx = total - 1
    const g = Math.floor(idx / 8)
    const within = idx % 8
    const word = within < 4 ? (value[g][1] | 0) : (value[g][0] | 0)
    const byte = (word >>> ((within % 4) * 8)) & 0xFF
    if (byte !== 0) break
    total--
  }
  const buf = Buffer.alloc(end * 8)
  for (let g = 0; g < end; g++) {
    buf.writeInt32LE(value[g][1] | 0, g * 8)
    buf.writeInt32LE(value[g][0] | 0, g * 8 + 4)
  }
  return buf.subarray(0, total)
}

function writeBitset263 (value, buffer, offset) {
  const bytes = bitsetToBytes(value || [])
  offset = writeVarInt(bytes.length, buffer, offset)
  bytes.copy(buffer, offset)
  return offset + bytes.length
}

function sizeOfBitset263 (value) {
  const bytes = bitsetToBytes(value || [])
  return sizeOfVarInt(bytes.length) + bytes.length
}

// ------------------------------------------------------------------ stepped 移动
function readStepped (buffer, offset) {
  const id = readVarInt(buffer, offset); offset += id.size
  const props = readVarInt(buffer, offset); offset += props.size
  const stepCount = props.value >>> 1
  const onGround = (props.value & 1) === 1
  const steps = []
  let dX = 0; let dY = 0; let dZ = 0
  if (stepCount === 0) {
    if (offset + 6 > buffer.length) throw new PartialReadError()
    dX = buffer.readInt16BE(offset); dY = buffer.readInt16BE(offset + 2); dZ = buffer.readInt16BE(offset + 4)
    offset += 6
  } else {
    for (let i = 0; i < stepCount; i++) {
      const ticks = readVarInt(buffer, offset); offset += ticks.size
      if (offset + 6 > buffer.length) throw new PartialReadError()
      const sx = buffer.readInt16BE(offset); const sy = buffer.readInt16BE(offset + 2); const sz = buffer.readInt16BE(offset + 4)
      offset += 6
      steps.push({ ticks: ticks.value, dX: sx, dY: sy, dZ: sz })
    }
    dX = steps[0].dX; dY = steps[0].dY; dZ = steps[0].dZ
  }
  return { id: id.value, dX, dY, dZ, onGround, steps, offset }
}

function readSteppedMovePos263 (buffer, offset) {
  const r = readStepped(buffer, offset)
  return { value: { entityId: r.id, dX: r.dX, dY: r.dY, dZ: r.dZ, onGround: r.onGround, steps: r.steps }, size: r.offset - offset }
}

function readSteppedMovePosRot263 (buffer, offset) {
  const r = readStepped(buffer, offset)
  if (r.offset + 2 > buffer.length) throw new PartialReadError()
  const yaw = buffer.readInt8(r.offset)
  const pitch = buffer.readInt8(r.offset + 1)
  return { value: { entityId: r.id, dX: r.dX, dY: r.dY, dZ: r.dZ, yaw, pitch, onGround: r.onGround, steps: r.steps }, size: r.offset + 2 - offset }
}

function writeSteppedCommon (v, buffer, offset) {
  offset = writeVarInt(v.entityId | 0, buffer, offset)
  const steps = v.steps || []
  offset = writeVarInt((steps.length << 1) | (v.onGround ? 1 : 0), buffer, offset)
  if (steps.length === 0) {
    buffer.writeInt16BE((v.dX | 0), offset); buffer.writeInt16BE((v.dY | 0), offset + 2); buffer.writeInt16BE((v.dZ | 0), offset + 4)
    return offset + 6
  }
  for (const s of steps) {
    offset = writeVarInt(s.ticks | 0, buffer, offset)
    buffer.writeInt16BE(s.dX | 0, offset); buffer.writeInt16BE(s.dY | 0, offset + 2); buffer.writeInt16BE(s.dZ | 0, offset + 4)
    offset += 6
  }
  return offset
}

function writeSteppedMovePos263 (v, buffer, offset) { return writeSteppedCommon(v, buffer, offset) }
function sizeOfSteppedMovePos263 (v) {
  const steps = (v && v.steps) || []
  let n = sizeOfVarInt(v.entityId | 0) + sizeOfVarInt((steps.length << 1) | (v.onGround ? 1 : 0))
  if (steps.length === 0) n += 6
  else for (const s of steps) n += sizeOfVarInt(s.ticks | 0) + 6
  return n
}
function writeSteppedMovePosRot263 (v, buffer, offset) {
  offset = writeSteppedCommon(v, buffer, offset)
  buffer.writeInt8(v.yaw | 0, offset); buffer.writeInt8(v.pitch | 0, offset + 1)
  return offset + 2
}
function sizeOfSteppedMovePosRot263 (v) { return sizeOfSteppedMovePos263(v) + 2 }

// ------------------------------------------------------------------ positionSync263
function readPositionSync263 (buffer, offset) {
  const start = offset
  const id = readVarInt(buffer, offset); offset += id.size
  const type = readVarInt(buffer, offset); offset += type.size
  let x = 0; let y = 0; let z = 0
  if (type.value === 0) {
    if (offset + 24 > buffer.length) throw new PartialReadError()
    x = buffer.readDoubleBE(offset); y = buffer.readDoubleBE(offset + 8); z = buffer.readDoubleBE(offset + 16)
    offset += 24
  } else if (type.value === 1) {
    const cnt = readVarInt(buffer, offset); offset += cnt.size
    for (let i = 0; i < cnt.value; i++) {
      if (offset + 24 > buffer.length) throw new PartialReadError()
      x = buffer.readDoubleBE(offset); y = buffer.readDoubleBE(offset + 8); z = buffer.readDoubleBE(offset + 16)
      offset += 24
      const tk = readVarInt(buffer, offset); offset += tk.size
    }
  } else {
    throw new Error('positionSync263: unknown position path type ' + type.value)
  }
  if (offset + 9 > buffer.length) throw new PartialReadError()
  const yaw = buffer.readFloatBE(offset)
  const pitch = buffer.readFloatBE(offset + 4)
  const onGround = buffer.readUInt8(offset + 8) === 1
  return { value: { entityId: id.value, x, y, z, dx: 0, dy: 0, dz: 0, yaw, pitch, onGround }, size: offset + 9 - start }
}

function writePositionSync263 (v, buffer, offset) {
  offset = writeVarInt(v.entityId | 0, buffer, offset)
  offset = writeVarInt(0, buffer, offset)
  buffer.writeDoubleBE(v.x || 0, offset); buffer.writeDoubleBE(v.y || 0, offset + 8); buffer.writeDoubleBE(v.z || 0, offset + 16)
  offset += 24
  buffer.writeFloatBE(v.yaw || 0, offset); buffer.writeFloatBE(v.pitch || 0, offset + 4)
  offset += 8
  buffer.writeUInt8(v.onGround ? 1 : 0, offset)
  return offset + 1
}
function sizeOfPositionSync263 () { return 1 + 1 + 24 + 8 + 1 }

// ------------------------------------------------------------------ 注册表
const interpreter = {
  bitset263: [readBitset263, writeBitset263, sizeOfBitset263],
  steppedMovePos263: [readSteppedMovePos263, writeSteppedMovePos263, sizeOfSteppedMovePos263],
  steppedMovePosRot263: [readSteppedMovePosRot263, writeSteppedMovePosRot263, sizeOfSteppedMovePosRot263],
  positionSync263: [readPositionSync263, writePositionSync263, sizeOfPositionSync263]
}

const compiler = {
  Read: {
    bitset263: ['native', readBitset263],
    steppedMovePos263: ['native', readSteppedMovePos263],
    steppedMovePosRot263: ['native', readSteppedMovePosRot263],
    positionSync263: ['native', readPositionSync263]
  },
  Write: {
    bitset263: ['native', writeBitset263],
    steppedMovePos263: ['native', writeSteppedMovePos263],
    steppedMovePosRot263: ['native', writeSteppedMovePosRot263],
    positionSync263: ['native', writePositionSync263]
  },
  SizeOf: {
    bitset263: ['native', sizeOfBitset263],
    steppedMovePos263: ['native', sizeOfSteppedMovePos263],
    steppedMovePosRot263: ['native', sizeOfSteppedMovePosRot263],
    positionSync263: ['native', sizeOfPositionSync263]
  }
}

module.exports = { interpreter, compiler }
