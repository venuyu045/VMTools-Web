/**
 * VMTools-Web 前端可复现截图 harness（Playwright）。
 *
 * 功能：登录（或注入 token）→ 依次进入指定路由 → 桌面/窄屏各截一张全页图。
 *
 * 认证两种方式（二选一，优先级从高到低）：
 *   1. 注入已有 token：环境变量 SHOT_TOKEN 或 SHOT_TOKEN_FILE（文件内容为 JWT）。
 *      —— 适用于「管理员口令漂移」场景：用 mint-token.py 就地签发合法 JWT。
 *   2. 账号密码登录：环境变量 SHOT_PASSWORD（配合默认 game_id=VenusYu）。
 *      登录走 POST /api/auth/login，取响应的 token。
 *
 * 用法示例：
 *   SHOT_PASSWORD='******' SHOT_ROUTES='/map-art-tasks' node shot.mjs
 *   SHOT_TOKEN_FILE=/tmp/shot_token.txt SHOT_ROUTES='/map-art-tasks,/map-art/<id>' node shot.mjs
 *
 * 全部可用环境变量：
 *   SHOT_BASE        平台地址        默认 http://127.0.0.1:8080
 *   SHOT_GAME_ID     登录 game_id    默认 VenusYu
 *   SHOT_PASSWORD    登录口令        默认空
 *   SHOT_TOKEN       直接注入的 JWT  默认空
 *   SHOT_TOKEN_FILE  含 JWT 的文件    默认空
 *   SHOT_ROUTES      逗号分隔路由    默认 /map-art-tasks
 *   SHOT_OUT         输出目录        默认 docs/dev/截图-地图画全流程-2026-12-10
 *   SHOT_VIEWPORTS   desktop,mobile  默认 desktop,mobile
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

const BASE = (process.env.SHOT_BASE || 'http://127.0.0.1:8080').replace(/\/+$/, '')
const GAME_ID = process.env.SHOT_GAME_ID || 'VenusYu'
const PASSWORD = process.env.SHOT_PASSWORD || ''
const TOKEN_ENV = process.env.SHOT_TOKEN || ''
const TOKEN_FILE = process.env.SHOT_TOKEN_FILE || ''
const OUT_DIR = process.env.SHOT_OUT || path.resolve('docs/dev/截图-地图画全流程-2026-12-10')
const ROUTES = (process.env.SHOT_ROUTES || '/map-art-tasks')
  .split(',').map(s => s.trim()).filter(Boolean)

const ALL_VIEWPORTS = {
  desktop: { name: 'desktop', width: 1440, height: 900 },
  mobile: { name: 'mobile', width: 390, height: 844 },
}
const VIEWPORTS = (process.env.SHOT_VIEWPORTS || 'desktop,mobile')
  .split(',').map(s => s.trim()).filter(Boolean)
  .map(n => ALL_VIEWPORTS[n]).filter(Boolean)

function slug(route) {
  const s = route.replace(/^\/+/, '').replace(/[/?=&]+/g, '_').replace(/_+$/, '')
  return s || 'root'
}

/** 解析认证 token：优先进制式 token，其次账号密码登录 */
async function resolveToken() {
  if (TOKEN_ENV) return { token: TOKEN_ENV.trim(), how: 'SHOT_TOKEN 注入' }
  if (TOKEN_FILE && fs.existsSync(TOKEN_FILE)) {
    const t = fs.readFileSync(TOKEN_FILE, 'utf8').trim()
    if (t) return { token: t, how: `SHOT_TOKEN_FILE(${TOKEN_FILE}) 注入` }
  }
  if (!PASSWORD) return { token: '', how: '无（访客）' }
  const res = await fetch(`${BASE}/api/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ game_id: GAME_ID, password: PASSWORD }),
  })
  const body = await res.json().catch(() => ({}))
  if (!res.ok || !body.token) {
    throw new Error(`账号密码登录失败 HTTP ${res.status}: ${JSON.stringify(body)}`)
  }
  return { token: body.token, how: `账号密码登录（game_id=${GAME_ID}）` }
}

async function main() {
  const { token, how } = await resolveToken()
  if (token) console.log(`[auth] token 已就绪：${how}`)
  else console.log('[auth] 无 token，将以访客身份访问（仅公开页可正常渲染）')

  fs.mkdirSync(OUT_DIR, { recursive: true })
  console.log(`[cfg] base=${BASE} out=${OUT_DIR} routes=${ROUTES.join(', ')} viewports=${VIEWPORTS.map(v => v.name).join(',')}`)

  const browser = await chromium.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] })
  const results = []
  try {
    for (const vp of VIEWPORTS) {
      const context = await browser.newContext({ viewport: { width: vp.width, height: vp.height } })
      // SPA 启动时从 localStorage 读 token（Pinia auth store 初始化）→ 必须在任何脚本前写入
      if (token) await context.addInitScript(t => { try { localStorage.setItem('token', t) } catch { /* ignore */ } }, token)
      for (const route of ROUTES) {
        const page = await context.newPage()
        const url = BASE + (route.startsWith('/') ? route : '/' + route)
        const file = path.join(OUT_DIR, `${slug(route)}-${vp.name}.png`)
        try {
          await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 })
          await page.waitForLoadState('networkidle', { timeout: 15000 }).catch(() => {})
          // 等 SPA 渲染/图表/接口首屏稳定
          await page.waitForTimeout(1500)
          await page.screenshot({ path: file, fullPage: true })
          const finalUrl = page.url()
          console.log(`[shot] OK ${route} [${vp.name}] -> ${file} (url=${finalUrl})`)
          results.push({ route, vp: vp.name, file, ok: true, url: finalUrl })
        } catch (e) {
          console.error(`[shot] ERR ${route} [${vp.name}]: ${e.message}`)
          results.push({ route, vp: vp.name, file, ok: false, error: e.message })
        } finally {
          await page.close()
        }
      }
      await context.close()
    }
  } finally {
    await browser.close()
  }

  const okCount = results.filter(r => r.ok).length
  console.log(`[done] ${okCount}/${results.length} 张成功`)
  if (okCount !== results.length) process.exitCode = 1
}

main().catch(e => { console.error('[fatal]', e); process.exit(1) })
