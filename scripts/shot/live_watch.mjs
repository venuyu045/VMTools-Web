/**
 * 自动等待 + 实时推进采集：先纯 HTTP 轮询任务列表（不启浏览器），
 * 一旦发现「running 且 0<placed<total 的小任务」立即启动浏览器抓 t0→mid→t1，
 * 消除人工反应延迟，确保抓到 running 中间态。
 *
 * env: SHOT_BASE(8090) SHOT_TOKEN_FILE TASK_ID(可选，指定则只等该 id)
 *      OUT MID_SEC(12) WAIT_SEC(120) FIND_TIMEOUT(180) MAX_TOTAL(2048)
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

const BASE = (process.env.SHOT_BASE || 'http://127.0.0.1:8090').replace(/\/+$/, '')
const OUT = process.env.OUT || path.resolve('docs/dev/截图-地图画全流程-2026-12-10')
const TOKEN = process.env.SHOT_TOKEN || (process.env.SHOT_TOKEN_FILE && fs.readFileSync(process.env.SHOT_TOKEN_FILE, 'utf8').trim())
const PIN = process.env.TASK_ID || ''
const MID = Number(process.env.MID_SEC || 12)
const WAIT = Number(process.env.WAIT_SEC || 120)
const FIND_TIMEOUT = Number(process.env.FIND_TIMEOUT || 180)
const MAX_TOTAL = Number(process.env.MAX_TOTAL || 2048)
const VP = { width: 1440, height: 900 }
const sleep = ms => new Promise(r => setTimeout(r, ms))
if (!TOKEN) { console.error('need token'); process.exit(1) }
fs.mkdirSync(OUT, { recursive: true })
const H = { Authorization: `Bearer ${TOKEN}` }

async function listTasks() {
  try {
    const r = await fetch(`${BASE}/api/build/map-art/tasks`, { headers: H })
    const j = await r.json(); return j.tasks || j || []
  } catch { return [] }
}

async function waitForRunning() {
  const t0 = Date.now()
  while (Date.now() - t0 < FIND_TIMEOUT * 1000) {
    const tasks = await listTasks()
    const cand = tasks.filter(t => t.status === 'running'
      && (PIN ? t.task_id === PIN : true)
      && (t.total_blocks || 0) <= MAX_TOTAL
      && (t.placed_blocks || 0) > 0 && (t.placed_blocks || 0) < (t.total_blocks || 1))
    if (cand.length) {
      cand.sort((a, b) => (b.total_blocks || 0) - (a.total_blocks || 0))
      return cand[0]
    }
    await sleep(2000)
  }
  return null
}

async function metrics(page) {
  const t = async s => { try { return (await page.locator(s).first().innerText()).replace(/\s+/g, ' ').trim() } catch { return '' } }
  const stats = await page.locator('.stat-row').allInnerTexts().catch(() => [])
  const bots = await page.locator('.bot-meta').allInnerTexts().catch(() => [])
  const ctrl = await page.locator('.control-bar .el-button').allInnerTexts().catch(() => [])
  const supply = await page.locator('.bot-row .el-tag').allInnerTexts().catch(() => [])
  return { ts: new Date().toISOString(), header: await t('.progress-text'), status: await t('.header-right .el-tag'),
    stats: stats.map(s => s.replace(/\s+/g, ' ').trim()), botMeta: bots.map(s => s.replace(/\s+/g, ' ').trim()),
    controlButtons: ctrl.map(s => s.trim()), botTags: supply.map(s => s.trim()) }
}

async function main() {
  console.log('[watch] waiting for running small task (find timeout', FIND_TIMEOUT, 's)...')
  const task = await waitForRunning()
  if (!task) { console.error('[watch] 未等到 running 任务'); process.exit(2) }
  console.log('[watch] FOUND', task.task_id, task.name, task.placed_blocks + '/' + task.total_blocks)
  const rec = { taskId: task.task_id, name: task.name, base: BASE, foundAt: new Date().toISOString(), points: [] }
  const browser = await chromium.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] })
  const ctx = await browser.newContext({ viewport: VP })
  await ctx.addInitScript(t => { try { localStorage.setItem('token', t) } catch { /* ignore */ } }, TOKEN)
  const page = await ctx.newPage()
  const errs = []
  page.on('console', m => { if (m.type() === 'error') errs.push(m.text()) })
  page.on('pageerror', e => errs.push('PAGEERROR: ' + e.message))
  try {
    await page.goto(`${BASE}/map-art/${task.task_id}`, { waitUntil: 'domcontentloaded', timeout: 30000 })
    await page.waitForSelector('.mapart-build-page', { timeout: 20000 }).catch(() => {})
    await page.waitForTimeout(1500)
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
      await sleep(4000)
      st = (await metrics(page)).status
    }
    await page.screenshot({ path: path.join(OUT, 'phase4-12-live-t1-desktop.png'), fullPage: true })
    rec.points.push({ point: `t+${MID + Math.round((Date.now() - start) / 1000)}s`, ...(await metrics(page)) })
    console.log('[live] t1', rec.points.at(-1).header, '|', rec.points.at(-1).status)
    rec.consoleErrors = errs.slice()
  } catch (e) { console.error('[live:err]', e.message); rec.error = e.message }
  finally { await ctx.close(); await browser.close() }
  fs.writeFileSync(path.join(OUT, 'phase4-live-metrics.json'), JSON.stringify(rec, null, 2))
  console.log('[watch:done] ->', path.join(OUT, 'phase4-live-metrics.json'))
}
main().catch(e => { console.error('[fatal]', e); process.exit(1) })
