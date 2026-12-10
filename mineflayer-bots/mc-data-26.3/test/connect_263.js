'use strict'
/*
 * 26.3(协议777) 原生直连验证脚本
 * 直连 Pumpkin 测试服（协议777，离线模式），断言：
 *   login -> spawn -> 读到出生点方块(blockAt) -> /setblock 后回读 -> play 状态稳定(tick_end 正常)
 * 说明：出生点 16 格内有 spawn_protection 会拦截 use_item 放置；本脚本用 /setblock 命令（op 不受限），
 *       目标选在距出生点 ~20 格、仍在初始视距内。
 * 运行：node test/connect_263.js   （HOST/PORT/USER 可覆盖）
 */
const path = require('path')
const MFDIR = path.resolve(__dirname, '..', '..', 'node_modules')
const mineflayer = require(path.join(MFDIR, 'mineflayer'))
const Vec3 = require(path.join(MFDIR, 'vec3'))

const HOST = process.env.HOST || '127.0.0.1'
const PORT = parseInt(process.env.PORT || '25565', 10)
const USER = process.env.USER_NAME || 'Proto263'
const VERSION = '26.3'
const result = { login: false, spawn: false, chunk: false, blockRead: null, setblock: null, tickStable: false }

const log = (...a) => console.log('[263]', ...a)
let finished = false
function finish (code) {
  if (finished) return; finished = true
  log('RESULT ' + JSON.stringify(result))
  try { bot.quit() } catch (e) {}
  setTimeout(() => process.exit(code), 400)
}

log(`connecting ${USER} -> ${HOST}:${PORT} version=${VERSION} offline`)
const bot = mineflayer.createBot({
  host: HOST, port: PORT, username: USER, auth: 'offline',
  version: VERSION, hideErrors: false, physicsEnabled: true,
  plugins: { particle: false, fishing: false }
})

bot.on('login', () => { result.login = true; log('LOGIN_OK user=' + bot.username) })
bot.on('kicked', r => log('KICKED ' + (typeof r === 'string' ? r : JSON.stringify(r))))
bot.on('error', e => log('ERR ' + (e && e.message)))
bot.on('end', reason => { log('END ' + reason); finish(result.spawn && result.blockRead ? 0 : 3) })

async function waitFor (fn, ms) {
  const end = Date.now() + ms
  while (Date.now() < end) { if (fn()) return true; await new Promise(r => setTimeout(r, 250)) }
  return false
}

bot.once('spawn', async () => {
  result.spawn = true
  const p = bot.entity.position
  log('SPAWN_OK pos=' + JSON.stringify({ x: p.x, y: p.y, z: p.z }) + ' gameMode=' + (bot.game && bot.game.gameMode))
  try {
    const fp = p.floored()
    result.chunk = await waitFor(() => !!bot.blockAt(fp.offset(0, 30, 0)), 25000)
    log('CHUNK_READY ' + result.chunk)
    const below = bot.blockAt(fp.offset(0, -1, 0))
    const at = bot.blockAt(fp)
    const high = bot.blockAt(fp.offset(0, 30, 0))
    result.blockRead = {
      below: below && below.name, at: at && at.name, high: high && high.name,
      chunks: bot.world && Object.keys(bot.world.columns || {}).length
    }
    log('BLOCK_READ ' + JSON.stringify(result.blockRead))

    // /setblock 回读（距出生点 ~20 格，避开 spawn_protection）
    const tx = fp.x + 20; const ty = fp.y + 2; const tz = fp.z
    const target = 'minecraft:gold_block'
    log(`chat /setblock ${tx} ${ty} ${tz} ${target}`)
    bot.chat(`/setblock ${tx} ${ty} ${tz} ${target}`)
    const pos = new Vec3(tx, ty, tz)
    let got = null
    await waitFor(() => { const b = bot.blockAt(pos); if (b && b.name === 'gold_block') { got = b.name; return true } return false }, 6000)
    result.setblock = { expect: 'gold_block', got, pos: [tx, ty, tz] }
    log('SETBLOCK ' + JSON.stringify(result.setblock))

    await new Promise(r => setTimeout(r, 5000))
    result.tickStable = bot._client.state === 'play'
    log('TICK_STABLE state=' + bot._client.state + ' health=' + bot.health)

    const ok = result.login && result.spawn && result.chunk && result.blockRead &&
      result.blockRead.below && result.setblock.got === 'gold_block' && result.tickStable
    finish(ok ? 0 : 2)
  } catch (e) {
    log('TEST_ERR ' + (e && e.stack || e)); finish(2)
  }
})

setTimeout(() => { if (!result.spawn) { log('TIMEOUT no spawn in 75s'); finish(2) } }, 75000)
