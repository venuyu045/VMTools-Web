import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'
const BASE = (process.env.SHOT_BASE || 'http://127.0.0.1:8090').replace(/\/+$/, '')
const TOKEN = process.env.SHOT_TOKEN || (process.env.SHOT_TOKEN_FILE && fs.readFileSync(process.env.SHOT_TOKEN_FILE, 'utf8').trim())
const TASK_ID = process.env.TASK_ID
const DUR = Number(process.env.DUR || 18)
const sleep = ms => new Promise(r => setTimeout(r, ms))
const browser = await chromium.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] })
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
await ctx.addInitScript(t => { try { localStorage.setItem('token', t) } catch {} }, TOKEN)
const page = await ctx.newPage()
const frames = { recv: [], sent: [] }
page.on('websocket', ws => {
  ws.on('framereceived', f => { if (typeof f.payload === 'string') frames.recv.push(f.payload.slice(0, 160)) })
  ws.on('framesent', f => { if (typeof f.payload === 'string') frames.sent.push(f.payload.slice(0, 120)) })
})
page.on('console', m => console.log('[console]', m.type(), m.text().slice(0, 120)))
page.on('pageerror', e => console.log('[pageerror]', e.message))
await page.goto(`${BASE}/map-art/${TASK_ID}`, { waitUntil: 'domcontentloaded', timeout: 30000 })
await page.waitForSelector('.mapart-build-page', { timeout: 20000 }).catch(() => {})
const read = async () => { try { return (await page.locator('.progress-text').first().innerText()).replace(/\s+/g, ' ').trim() } catch { return '' } }
for (let i = 0; i < DUR / 3; i++) {
  await sleep(3000)
  console.log(`[${i * 3 + 3}s] header=`, await read())
}
console.log('=== SENT frames (client->server) ===')
frames.sent.forEach((f, i) => console.log(i, f))
console.log('=== RECV frames (server->client), build_progress count ===')
const bp = frames.recv.filter(f => f.includes('build_progress'))
console.log('total recv frames:', frames.recv.length, ' build_progress frames:', bp.length)
bp.slice(0, 5).forEach(f => console.log('BP:', f))
frames.recv.filter(f => !f.includes('build_progress')).slice(0, 8).forEach(f => console.log('OTHER:', f))
await ctx.close(); await browser.close()
