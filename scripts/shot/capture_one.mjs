/** 通用单页采集：ROUTE → OUT_FILE，打印 header/status/stats/控制按钮/bot 行。 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'
const BASE = (process.env.SHOT_BASE || 'http://127.0.0.1:8090').replace(/\/+$/, '')
const TOKEN = process.env.SHOT_TOKEN || (process.env.SHOT_TOKEN_FILE && fs.readFileSync(process.env.SHOT_TOKEN_FILE, 'utf8').trim())
const ROUTE = process.env.ROUTE
const OUTFILE = process.env.OUT_FILE
if (!TOKEN || !ROUTE || !OUTFILE) { console.error('need TOKEN ROUTE OUT_FILE'); process.exit(1) }
fs.mkdirSync(path.dirname(OUTFILE), { recursive: true })
const sleep = ms => new Promise(r => setTimeout(r, ms))
const browser = await chromium.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] })
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
await ctx.addInitScript(t => { try { localStorage.setItem('token', t) } catch {} }, TOKEN)
const page = await ctx.newPage()
const errs = []
page.on('console', m => { if (m.type() === 'error') errs.push(m.text().slice(0, 140)) })
page.on('pageerror', e => errs.push('PAGEERROR: ' + e.message))
try {
  await page.goto(BASE + ROUTE, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await page.waitForSelector('.mapart-build-page, .mapart-list-page', { timeout: 20000 }).catch(() => {})
  await sleep(2200)
  await page.screenshot({ path: OUTFILE, fullPage: true })
  const t = async s => { try { return (await page.locator(s).first().innerText()).replace(/\s+/g, ' ').trim() } catch { return '' } }
  const stats = await page.locator('.stat-row').allInnerTexts().catch(() => [])
  const ctrl = await page.locator('.control-bar .el-button').allInnerTexts().catch(() => [])
  const out = {
    route: ROUTE, file: OUTFILE, url: page.url(),
    header: await t('.progress-text'), status: await t('.header-right .el-tag'),
    stats: stats.map(s => s.replace(/\s+/g, ' ').trim()),
    controlButtons: ctrl.map(s => s.trim()),
    errors: errs,
  }
  console.log(JSON.stringify(out, null, 2))
} catch (e) { console.error('[one:err]', e.message); process.exitCode = 1 }
finally { await ctx.close(); await browser.close() }
