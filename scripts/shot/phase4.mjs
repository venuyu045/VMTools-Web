/**
 * Phase 4 网页监控真实截图验收脚本（Playwright）。
 *
 * 目标：对 8090 测试服上「128 全彩运行中任务」采集真实运行截图，并验证：
 *   - 列表页进度/状态
 *   - 详情页 t0 / 中间 / 终态 多点（证明实时进度与定时更新在推进）
 *   - 食物补货配置面板的「自动补猪排」开关（默认/关/开 两态，API 驱动并回读校验）
 *   - 512/1024 超大图详情（若存在对应任务）
 *
 * 资源约束：串行执行，每个截图组用完即关 context，避免与 flow-debugger 建造并发 OOM。
 *
 * 环境变量：
 *   SHOT_BASE         默认 http://127.0.0.1:8090
 *   SHOT_TOKEN_FILE   含 JWT 的文件（默认 /tmp/shot_token_8090.txt）
 *   SHOT_TOKEN        直接 JWT
 *   SHOT_OUT          输出目录（默认 docs/dev/截图-地图画全流程-2026-12-10）
 *   PHASE4_TASK_ID    指定运行任务 id（默认自动从列表挑 running 且块数最大者）
 *   PHASE4_WAIT_SEC   终态截图前最长等待秒数（默认 150）
 *   PHASE4_MID_SEC    中间截图等待秒数（默认 30）
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

const BASE = (process.env.SHOT_BASE || 'http://127.0.0.1:8090').replace(/\/+$/, '')
const OUT = process.env.SHOT_OUT || path.resolve('docs/dev/截图-地图画全流程-2026-12-10')
const TOKEN = process.env.SHOT_TOKEN || (process.env.SHOT_TOKEN_FILE && fs.existsSync(process.env.SHOT_TOKEN_FILE)
  ? fs.readFileSync(process.env.SHOT_TOKEN_FILE, 'utf8').trim()
  : (fs.existsSync('/tmp/shot_token_8090.txt') ? fs.readFileSync('/tmp/shot_token_8090.txt', 'utf8').trim() : ''))
const WAIT_SEC = Number(process.env.PHASE4_WAIT_SEC || 150)
const MID_SEC = Number(process.env.PHASE4_MID_SEC || 30)
const VP = { width: 1440, height: 900 }

if (!TOKEN) { console.error('无 token：请设置 SHOT_TOKEN_FILE/SHOT_TOKEN'); process.exit(1) }
fs.mkdirSync(OUT, { recursive: true })

const H = { Authorization: `Bearer ${TOKEN}` }
async function api(method, p, body) {
  const res = await fetch(BASE + p, {
    method, headers: { ...H, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  })
  const txt = await res.text()
  let json; try { json = JSON.parse(txt) } catch { json = txt }
  return { status: res.status, json }
}
const sleep = ms => new Promise(r => setTimeout(r, ms))

const metrics = { base: BASE, capturedAt: new Date().toISOString(), steps: {}, detail: [], food: {}, bigmap: {} }

async function capture(browser, route, file, opts = {}) {
  const ctx = await browser.newContext({ viewport: VP })
  await ctx.addInitScript(t => { try { localStorage.setItem('token', t) } catch { /* ignore */ } }, TOKEN)
  const page = await ctx.newPage()
  const consoleErrors = []
  page.on('console', m => { if (m.type() === 'error') consoleErrors.push(m.text()) })
  page.on('pageerror', e => consoleErrors.push('PAGEERROR: ' + e.message))
  try {
    await page.goto(BASE + route, { waitUntil: 'domcontentloaded', timeout: 30000 })
    if (opts.readySelector) await page.waitForSelector(opts.readySelector, { timeout: 20000 }).catch(() => {})
    await page.waitForTimeout(opts.settle ?? 1800)
    await page.screenshot({ path: file, fullPage: true })
    let extra = {}
    if (opts.collect) extra = await opts.collect(page)
    return { page, ctx, file, consoleErrors, extra }
  } catch (e) {
    console.error(`[shot:err] ${route} -> ${file}: ${e.message}`)
    await ctx.close().catch(() => {})
    throw e
  }
}

async function readDetailMetrics(page) {
  const read = async (sel) => { try { return (await page.locator(sel).first().innerText()).replace(/\s+/g, ' ').trim() } catch { return '' } }
  const stats = await page.locator('.stat-row').allInnerTexts().catch(() => [])
  return {
    headerProgress: await read('.progress-text'),
    statusTag: await read('.header-right .el-tag'),
    stats: stats.map(s => s.replace(/\s+/g, ' ').trim()),
    timestamp: new Date().toISOString(),
  }
}

async function main() {
  metrics.steps.start = new Date().toISOString()
  // 1) 任务列表
  const listResp = await api('GET', '/api/build/map-art/tasks')
  const tasks = (listResp.json && (listResp.json.tasks || listResp.json)) || []
  const running = tasks.filter(t => t.status === 'running').sort((a, b) => (b.total_blocks || 0) - (a.total_blocks || 0))
  const big = tasks.filter(t => (t.total_blocks || 0) >= 262144
    || /512|1024/.test(String(t.projection_name || '') + String(t.name || ''))).sort((a, b) => (b.total_blocks || 0) - (a.total_blocks || 0))
  const runTid = process.env.PHASE4_TASK_ID || (running[0] && running[0].task_id) || ''
  console.log(`[info] tasks=${tasks.length} running=${running.length} big=${big.length} runTid=${runTid || '(none)'}`)
  metrics.tasks = tasks.map(t => ({ task_id: t.task_id, name: t.name, status: t.status, placed: t.placed_blocks, total: t.total_blocks, proj: t.projection_name }))
  metrics.runningTaskId = runTid

  const browser = await chromium.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] })
  try {
    // 1) 列表页
    {
      const r = await capture(browser, '/map-art-tasks', path.join(OUT, 'phase4-01-list-desktop.png'),
        { readySelector: '.mapart-list-page', settle: 2000 })
      await r.ctx.close()
      console.log('[shot] 01 list ok')
    }

    // 2) 详情页 t0 / mid / t1（同一 page 保持打开，靠 socket 实时推进）
    if (runTid) {
      const ctx = await browser.newContext({ viewport: VP })
      await ctx.addInitScript(t => { try { localStorage.setItem('token', t) } catch { /* ignore */ } }, TOKEN)
      const page = await ctx.newPage()
      const consoleErrors = []
      page.on('console', m => { if (m.type() === 'error') consoleErrors.push(m.text()) })
      page.on('pageerror', e => consoleErrors.push('PAGEERROR: ' + e.message))
      try {
        await page.goto(`${BASE}/map-art/${runTid}`, { waitUntil: 'domcontentloaded', timeout: 30000 })
        await page.waitForSelector('.mapart-build-page', { timeout: 20000 }).catch(() => {})
        await page.waitForTimeout(2500)
        // t0
        await page.screenshot({ path: path.join(OUT, 'phase4-02-detail-t0-desktop.png'), fullPage: true })
        const m0 = await readDetailMetrics(page)
        metrics.detail.push({ point: 't0', ...m0 })
        console.log('[shot] 02 detail t0:', m0.headerProgress, '|', m0.statusTag)
        try { metrics.detail[0].consoleErrors = consoleErrors.slice() } catch { /* ignore */ }

        // 中间点
        await sleep(Math.max(5, MID_SEC) * 1000)
        await page.screenshot({ path: path.join(OUT, 'phase4-02b-detail-mid-desktop.png'), fullPage: true })
        const mm = await readDetailMetrics(page)
        metrics.detail.push({ point: `t+${MID_SEC}s`, ...mm })
        console.log(`[shot] 02b detail +${MID_SEC}s:`, mm.headerProgress, '|', mm.statusTag)

        // 继续等到 +WAIT_SEC 或终态
        const start = Date.now()
        let status = mm.statusTag
        while (Date.now() - start < Math.max(0, WAIT_SEC - MID_SEC) * 1000) {
          if (/已完成|失败|已取消/.test(status)) break
          await sleep(6000)
          status = (await readDetailMetrics(page)).statusTag
        }
        await page.screenshot({ path: path.join(OUT, 'phase4-03-detail-t1-desktop.png'), fullPage: true })
        const m1 = await readDetailMetrics(page)
        metrics.detail.push({ point: `t+${Math.round((Date.now() - start) / 1000) + MID_SEC}s`, ...m1 })
        console.log('[shot] 03 detail t1:', m1.headerProgress, '|', m1.statusTag)
        metrics.detailConsoleErrors = consoleErrors.slice()

        // 3) 食物补货配置面板（el-switch 两态）——API 驱动并回读校验
        const foodCard = page.locator('.supply-panel .el-card').filter({ hasText: '食物补货配置' }).first()
        async function shotFoodCard(name) {
          try {
            await foodCard.scrollIntoViewIfNeeded({ timeout: 5000 })
            await page.waitForTimeout(400)
            await foodCard.screenshot({ path: path.join(OUT, name) })
          } catch (e) { console.error('[food:err]', e.message) }
        }
        async function switchChecked() {
          try { return await foodCard.locator('.el-switch').first().evaluate(el => el.classList.contains('is-checked')) } catch { return null }
        }
        // 当前（默认开启）
        await shotFoodCard('phase4-05-foodpanel-on-default-desktop.png')
        metrics.food.defaultChecked = await switchChecked()

        // 取当前 food-config，API 置 false
        const cur = await api('GET', `/api/build/map-art/tasks/${runTid}/food-config`)
        const cfg = (cur.json && cur.json.food_config) ? { ...cur.json.food_config } : { ...(cur.json || {}) }
        let apiTwoStateOk = false
        try {
          const offBody = { item_id: cfg.item_id, go_command: cfg.go_command, wait_after_go_ms: cfg.wait_after_go_ms, eat_threshold_food: cfg.eat_threshold_food, eat_threshold_health: cfg.eat_threshold_health, auto_food_enabled: false }
          const putOff = await api('PUT', `/api/build/map-art/tasks/${runTid}/food-config`, offBody)
          const getOff = await api('GET', `/api/build/map-art/tasks/${runTid}/food-config`)
          const offVal = getOff.json && (getOff.json.auto_food_enabled ?? getOff.json.food_config?.auto_food_enabled)
          await page.reload({ waitUntil: 'domcontentloaded' }); await page.waitForSelector('.mapart-build-page', { timeout: 15000 }).catch(() => {}); await page.waitForTimeout(1500)
          await shotFoodCard('phase4-06-foodpanel-off-desktop.png')
          const offChecked = await switchChecked()
          const putOn = await api('PUT', `/api/build/map-art/tasks/${runTid}/food-config`, { ...offBody, auto_food_enabled: true })
          const getOn = await api('GET', `/api/build/map-art/tasks/${runTid}/food-config`)
          const onVal = getOn.json && (getOn.json.auto_food_enabled ?? getOn.json.food_config?.auto_food_enabled)
          await page.reload({ waitUntil: 'domcontentloaded' }); await page.waitForSelector('.mapart-build-page', { timeout: 15000 }).catch(() => {}); await page.waitForTimeout(1500)
          await shotFoodCard('phase4-07-foodpanel-on-restored-desktop.png')
          const onChecked = await switchChecked()
          metrics.food = { defaultChecked: metrics.food.defaultChecked, api: { putOffStatus: putOff.status, getOff, offVal, putOnStatus: putOn.status, getOn, onVal }, uiCheckedAfterOff: offChecked, uiCheckedAfterOn: onChecked }
          apiTwoStateOk = (offVal === false && onVal === true && offChecked === false && onChecked === true)
          console.log('[food] two-state API ok=', apiTwoStateOk, 'offVal=', offVal, 'onVal=', onVal, 'offChecked=', offChecked, 'onChecked=', onChecked)
        } catch (e) {
          console.error('[food] API 两态失败，回退 UI 点击:', e.message)
          try {
            const sw = foodCard.locator('.el-switch').first()
            await sw.scrollIntoViewIfNeeded(); await sw.click(); await page.waitForTimeout(400)
            await shotFoodCard('phase4-06-foodpanel-off-desktop.png')
            const offChecked = await switchChecked()
            await sw.click(); await page.waitForTimeout(400)
            await shotFoodCard('phase4-07-foodpanel-on-restored-desktop.png')
            const onChecked = await switchChecked()
            metrics.food = { mode: 'ui-click-fallback', uiCheckedAfterOff: offChecked, uiCheckedAfterOn: onChecked, error: e.message }
          } catch (e2) { metrics.food = { mode: 'failed', error: e2.message } }
        }
        metrics.food.twoStateOk = apiTwoStateOk
      } finally {
        await ctx.close()
      }
    } else {
      console.log('[warn] 无 running 任务：仅截列表，详情/食物面板需等任务 running')
    }

    // 4) 512/1024 超大图详情（若存在任务）
    if (big.length) {
      const bt = big[0]
      const r = await capture(browser, `/map-art/${bt.task_id}`, path.join(OUT, 'phase4-04-bigmap-detail-desktop.png'),
        { readySelector: '.mapart-build-page', settle: 2500, collect: readDetailMetrics })
      metrics.bigmap = { task_id: bt.task_id, name: bt.name, total: bt.total_blocks, proj: bt.projection_name, ...r.extra }
      await r.ctx.close()
      console.log('[shot] 04 bigmap ok:', bt.task_id, bt.total_blocks)
    } else {
      metrics.bigmap = { skipped: true, reason: '测试库暂无 512/1024 任务（仅有 128=16384 块任务；投影文件 mapart_512_stress/mapart_1024_stress 存在但未建任务）' }
      console.log('[warn] 无 512/1024 任务，跳过')
    }

    metrics.steps.end = new Date().toISOString()
  } finally {
    await browser.close()
  }

  const mfile = path.join(OUT, 'phase4-metrics.json')
  fs.writeFileSync(mfile, JSON.stringify(metrics, null, 2))
  console.log('[done] metrics ->', mfile)
}

main().catch(e => { console.error('[fatal]', e); process.exit(1) })
