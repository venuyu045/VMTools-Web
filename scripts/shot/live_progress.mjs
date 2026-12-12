/**
 * 实时推进证据采集（精简版）：对单个 running 任务采 详情 t0 / mid / t1，
 * 记录 headerProgress/status/速率/ETA/bot 行，用于证明「实时进度+定时更新」。
 * 不含列表/食物/大图（那些已单独采），尽量轻量、快速。
 *
 * env: SHOT_BASE(默认8090) TASK_ID OUT SHOT_TOKEN_FILE MID_SEC(默认10) WAIT_SEC(默认130)
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

const BASE = (process.env.SHOT_BASE || 'http://127.0.0.1:8090').replace(/\/+$/, '')
const TASK_ID = process.env.TASK_ID
const OUT = process.env.OUT || path.resolve('docs/dev/截图-地图画全流程-2026-12-10')
const TOKEN = process.env.SHOT_TOKEN || (process.env.SHOT_TOKEN_FILE && fs.readFileSync(process.env.SHOT_TOKEN_FILE, 'utf8').trim())
const MID = Number(process.env.MID_SEC || 10)
const WAIT = Number(process.env.WAIT_SEC || 130)
const VP = { width: 1440, height: 900 }
if (!TASK_ID || !TOKEN) { console.error('need TASK_ID + token'); process.exit(1) }
fs.mkdirSync(OUT, { recursive: true })
const sleep = ms => new Promise(r => setTimeout(r, ms))

async function metrics(page) {
  const t = async s => { try { return (await page.locator(s).first().innerText()).replace(/\s+/g, ' ').trim() } catch { return '' } }
  const stats = await page.locator('.stat-row').allInnerTexts().catch(() => [])
  const bots = await page.locator('.bot-meta').allInnerTexts().catch(() => [])
  const ctrl = await page.locator('.control-bar .el-button').allInnerTexts().catch(() => [])
  return {
    ts: new Date().toISOString(),
    header: await t('.progress-text'),
    status: await t('.header-right .el-tag'),
    stats: stats.map(s => s.replace(/\s+/g, ' ').trim()),
    botMeta: bots.map(s => s.replace(/\s+/g, ' ').trim()),
    controlButtons: ctrl.map(s => s.trim()),
  }
}

const browser = await chromium.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] })
const ctx = await browser.newContext({ viewport: VP })
await ctx.addInitScript(t => { try { localStorage.setItem('token', t) } catch { /* ignore */ } }, TOKEN)
const page = await ctx.newPage()
const errs = []
page.on('console', m => { if (m.type() === 'error') errs.push(m.text()) })
page.on('pageerror', e => errs.push('PAGEERROR: ' + e.message))
const rec = { taskId: TASK_ID, base: BASE, points: [] }
try {
  await page.goto(`${BASE}/map-art/${TASK_ID}`, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForSelector('.mapart-build-page', { timeout: 20000 }).catch(() => {})
  await page.waitForTimeout(2200)
  await page.screenshot({ path: path.join(OUT, 'phase4-10-live-t0-desktop.png'), fullPage: true })
  rec.points.push({ point: 't0', ...(await metrics(page)) })
  console.log('[live] t0', rec.points.at(-1).header, '|', rec.points.at(-1).status)

  await sleep(MID * 1000)
  await page.screenshot({ path: path.join(OUT, 'phase4-11-live-mid-desktop.png'), fullPage: true })
  rec.points.push({ point: `t+${MID}s`, ...(await metrics(page)) })
  console.log(`[live] +${MID}s`, rec.points.at(-1).header, '|', rec.points.at(-1).status)

  const start = Date.now()
  let st = rec.points.at(-1).status
  while (Date.now() - start < (WAIT - MID) * 1000) {
    if (/已完成|失败|已取消/.test(st)) break
    await sleep(5000)
    st = (await metrics(page)).status
  }
  await page.screenshot({ path: path.join(OUT, 'phase4-12-live-t1-desktop.png'), fullPage: true })
  rec.points.push({ point: `t+${MID + Math.round((Date.now() - start) / 1000)}s`, ...(await metrics(page)) })
  console.log('[live] t1', rec.points.at(-1).header, '|', rec.points.at(-1).status)
  rec.consoleErrors = errs.slice()
} catch (e) {
  console.error('[live:err]', e.message); rec.error = e.message
} finally {
  await ctx.close(); await browser.close()
}
fs.writeFileSync(path.join(OUT, 'phase4-live-metrics.json'), JSON.stringify(rec, null, 2))
console.log('[live:done] ->', path.join(OUT, 'phase4-live-metrics.json'))
