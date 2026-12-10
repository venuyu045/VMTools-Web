'use strict'
/*
 * 26.3 出站/入站包 trace（可选开关），用于本地直连 Pumpkin 26.3 验证：
 *   - 每 tick 是否发 tick_end（id 13）
 *   - 登录后是否发 player_loaded（id 44）
 *   - 收到 position(teleport) 后是否发 teleport_confirm/accept_teleportation（id 0，含目标坐标）
 * 运行： node test/trace_263.js   （HOST/PORT/USER/TRACE_MS 可覆盖）
 */
const path = require('path')
const MFDIR = path.resolve(__dirname, '..', '..', 'node_modules')
const mineflayer = require(path.join(MFDIR, 'mineflayer'))
const md = require(path.join(MFDIR, 'minecraft-data'))('26.3')

const HOST = process.env.HOST || '127.0.0.1'
const PORT = parseInt(process.env.PORT || '25565', 10)
const USER = process.env.USER_NAME || 'Proto263'
const TRACE_MS = parseInt(process.env.TRACE_MS || '8000', 10)

// 名称 -> 各 state/dir 的 id
const idMap = {}
for (const ph of ['handshaking', 'status', 'login', 'configuration', 'play']) {
  for (const d of ['toClient', 'toServer']) {
    const t = md.protocol[ph][d].types.packet
    const mp = t[1][0].type[1].mappings
    const m = {}
    for (const k in mp) m[mp[k]] = parseInt(k, 16)
    idMap[ph + '/' + d] = m
  }
}
function outId (state, name) {
  const key = state + '/toServer'
  return idMap[key] ? idMap[key][name] : undefined
}

const bot = mineflayer.createBot({
  host: HOST, port: PORT, username: USER, auth: 'offline',
  version: '26.3', hideErrors: false, physicsEnabled: true,
  plugins: { particle: false, fishing: false }
})

const t0 = Date.now()
const writes = []
const inbounds = []
const origWrite = bot._client.write.bind(bot._client)
bot._client.write = function (name, params) {
  try {
    const id = outId(bot._client.state, name)
    writes.push({ t: Date.now() - t0, state: bot._client.state, name, id })
  } catch (e) {}
  return origWrite(name, params)
}
// 入站包名
bot._client.on('packet', (data, meta) => {
  if (inbounds.length < 5000) inbounds.push({ t: Date.now() - t0, name: meta.name, state: meta.state })
})

bot.on('login', () => console.log('[trace] LOGIN_OK', bot.username))
bot.on('kicked', r => console.log('[trace] KICKED', typeof r === 'string' ? r : JSON.stringify(r)))
bot.on('error', e => console.log('[trace] ERR', e && e.message))

bot.once('spawn', () => {
  console.log('[trace] SPAWN pos', JSON.stringify(bot.entity.position))
  setTimeout(() => {
    // 汇总
    const cnt = (n) => writes.filter(w => w.name === n).length
    console.log('[trace] outbound counts:',
      'tick_end=' + cnt('tick_end'),
      'player_loaded=' + cnt('player_loaded'),
      'teleport_confirm=' + cnt('teleport_confirm'),
      'position=' + cnt('position'),
      'position_look=' + cnt('position_look'),
      'look=' + cnt('look'),
      'flying=' + cnt('flying'))
    // 首条入站 position 前后的出站序列
    const firstPos = inbounds.find(i => i.name === 'position')
    console.log('[trace] first inbound position at t=', firstPos && firstPos.t)
    if (firstPos) {
      const around = writes.filter(w => w.t >= firstPos.t - 20 && w.t <= firstPos.t + 400)
      console.log('[trace] outbound around first position:')
      for (const w of around) console.log('   +' + w.t + 'ms', w.state, w.name, w.id)
    }
    // tick_end id 与间隔
    const te = writes.filter(w => w.name === 'tick_end')
    if (te.length >= 2) {
      const dts = []
      for (let i = 1; i < te.length; i++) dts.push(te[i].t - te[i - 1].t)
      const avg = dts.reduce((a, b) => a + b, 0) / dts.length
      console.log('[trace] tick_end id=' + te[0].id + ' count=' + te.length +
        ' avgInterval=' + avg.toFixed(1) + 'ms')
    }
    // 关键包 id 断言
    const chk = (n, exp) => {
      const w = writes.find(x => x.name === n)
      console.log('[trace] idcheck ' + n + ' -> ' + (w ? w.id : 'NOT-SENT') + ' (expect ' + exp + ')')
    }
    chk('tick_end', 13); chk('player_loaded', 44); chk('teleport_confirm', 0)
    chk('position', 30); chk('position_look', 31); chk('look', 32); chk('flying', 33)
    // 严格校验模拟：两个「移动包」之间必须至少有一个 tick_end，否则真实服可能踢 invalid_player_movement
    const moveSet = new Set(['position', 'position_look', 'look', 'flying'])
    let violations = 0
    let sawMove = false
    let tickEndSinceMove = false
    for (const w of writes) {
      if (w.name === 'tick_end') tickEndSinceMove = true
      else if (moveSet.has(w.name)) {
        if (sawMove && !tickEndSinceMove) {
          violations++
          if (violations <= 5) console.log('[trace] VIOLATION: consecutive moves without tick_end, at +' + w.t + 'ms ' + w.name)
        }
        sawMove = true
        tickEndSinceMove = false
      }
    }
    console.log('[trace] movement-without-tick_end violations =', violations)
    try { bot.quit() } catch (e) {}
    setTimeout(() => process.exit(0), 300)
  }, TRACE_MS)
})

setTimeout(() => { if (bot._client.state !== 'play') { console.log('[trace] TIMEOUT state=' + bot._client.state); try { bot.quit() } catch (e) {}; setTimeout(() => process.exit(2), 300) } }, 40000)
