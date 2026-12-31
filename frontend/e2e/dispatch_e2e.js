/* eslint-disable */
/**
 * 调度中心 模块5 全流程 E2E（Playwright 真实 UI 点击 + Python 数据/状态模拟编排）
 *
 * 覆盖契约第六节：
 *  1. 登录(VenusYu) → 侧栏「调度中心」→ 明暗主题 + 移动端视口切换
 *  2. 补货指令映射：新增/编辑颜色指令 → 一键校验(正确&非法) → 保存
 *  3. 调度中心「派发」地图画任务到指定 Bot → 观察队列/Bot 卡片更新
 *  4. 地图画详情 /map-art/{id}：Canvas 2D 预览渲染 + 改变已放置数据后增量刷新(像素变化 & version 递增)
 *  5. 断线→SUSPECTED→备用验证失败→MAINTENANCE(置 PAUSED_BY_MAINTENANCE)→探活恢复→自动续建
 *  6. Bot 区域/背包/血量饱食 实时刷新
 *
 * 运行：
 *   NODE_PATH=/tmp/pw/node_modules node frontend/e2e/dispatch_e2e.js
 * 环境：后端已在 http://127.0.0.1:18080 运行（dev 库）
 */
const { chromium } = require('playwright');
const { execFileSync, spawn } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const BASE = process.env.E2E_BASE_URL || 'http://127.0.0.1:18080';
const ROOT = path.resolve(__dirname, '..', '..');
const PY = path.join(ROOT, 'backend', '.venv', 'bin', 'python');
const SHOT_DIR = path.join(ROOT, 'docs', 'dev', '截图-调度中心-2026-12-11');
const GAME_ID = 'VenusYu';
const PW = process.env.E2E_PASSWORD || '';
if (!PW) {
  throw new Error('缺少 E2E_PASSWORD 环境变量（不再提供默认口令）');
}
const CANVAS_TASK = '1c67b5fd3380';       // 256 块、block_states 全未放置，适合增量测试
const PAUSE_USER_TASK = '567b313e911b';   // 用于验证「不恢复 PAUSED_BY_USER」

fs.mkdirSync(SHOT_DIR, { recursive: true });
const PYENV = {
  ...process.env,
  VMT_SERVER__SECRET_KEY: crypto.randomBytes(32).toString('hex'),
  VMT_ENV: 'dev',
  PYTHONPATH: path.join(ROOT, 'backend', 'src'),
};

const results = [];
const consoleErrors = [];
const screenshots = [];
function pass(name, detail = '') { results.push({ name, status: 'PASS', detail }); console.log(`✅ PASS  ${name}${detail ? '  — ' + detail : ''}`); }
function fail(name, detail = '') { results.push({ name, status: 'FAIL', detail }); console.log(`❌ FAIL  ${name}${detail ? '  — ' + detail : ''}`); }
function chk(cond, name, detail = '') { cond ? pass(name, detail) : fail(name, detail); return !!cond; }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function runPy(script, args = []) {
  const out = execFileSync(PY, [path.join(ROOT, 'scripts', 'e2e', script), ...args], {
    cwd: ROOT, env: PYENV, encoding: 'utf8', timeout: 120000,
  });
  process.stdout.write(out);
  return out;
}
function sha(buf) { return crypto.createHash('sha1').update(buf).digest('hex'); }

async function shot(name, page, opts = {}) {
  const p = path.join(SHOT_DIR, name);
  if (opts.locator) {
    await opts.locator.screenshot({ path: p });
  } else {
    await page.screenshot({ path: p, fullPage: opts.fullPage !== false });
  }
  screenshots.push(name);
  console.log(`📸 ${name}`);
  return p;
}

// ── Node 侧 API 断言 ──
async function apiLogin() {
  const r = await fetch(BASE + '/api/auth/login', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ game_id: GAME_ID, 'password': PW }),
  });
  const d = await r.json();
  return d.token;
}
async function apiGet(token, p) {
  const r = await fetch(BASE + p, { headers: { Authorization: 'Bearer ' + token } });
  if (!r.ok) throw new Error(`GET ${p} -> ${r.status}`);
  return r.json();
}
async function apiPost(token, p, body) {
  const r = await fetch(BASE + p, {
    method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
    body: JSON.stringify(body || {}),
  });
  if (!r.ok) throw new Error(`POST ${p} -> ${r.status} ${await r.text()}`);
  return r.json();
}

// ── UI 辅助 ──
async function uiLogin(page) {
  await page.goto(BASE + '/login', { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('input[placeholder="Game ID"], input[name="game_id"]', { timeout: 15000 });
  await page.locator('input[placeholder="Game ID"], input[name="game_id"]').first().fill(GAME_ID);
  await page.locator('input[placeholder="Password"]').first().fill(PW);
  await page.getByRole('button', { name: '登录', exact: true }).click();
  await page.waitForFunction(() => !!localStorage.getItem('token'), null, { timeout: 20000 });
  await page.waitForTimeout(800);
}

async function ensureTheme(page, want) {
  for (let i = 0; i < 4; i++) {
    const cur = await page.evaluate(() => document.documentElement.getAttribute('data-theme'));
    if (cur === want) return true;
    await page.locator('.theme-btn').first().click();
    await page.waitForTimeout(400);
  }
  return (await page.evaluate(() => document.documentElement.getAttribute('data-theme'))) === want;
}

async function gotoDispatch(page) {
  // 尝试真实侧栏点击「工具」组 → 「调度中心」
  try {
    const grp = page.locator('.nav-group-title-btn', { hasText: '工具' }).first();
    if (await grp.count()) {
      const arrow = await grp.locator('.group-arrow').first().innerText().catch(() => '');
      if (arrow.includes('▸') || arrow.trim() === '') await grp.click();
      await page.waitForTimeout(300);
    }
    const item = page.locator('.nav-item', { hasText: '调度中心' }).first();
    if (await item.count()) {
      await item.click();
    } else {
      await page.goto(BASE + '/tasks');
    }
  } catch (e) {
    await page.goto(BASE + '/tasks');
  }
  await page.waitForURL('**/tasks', { timeout: 10000 }).catch(() => {});
  await page.waitForSelector('.server-panel', { timeout: 20000 });
}

async function waitServerBadge(page, timeout = 15000) {
  await page.waitForFunction(() => {
    const b = document.querySelector('.sp-badge');
    return b && b.textContent.trim().length > 0;
  }, null, { timeout });
  return (await page.locator('.sp-badge').first().innerText()).trim();
}

async function refreshDispatch(page) {
  const btn = page.getByRole('button', { name: '刷新' }).first();
  if (await btn.count()) { await btn.click(); }
  await page.waitForTimeout(1600);
}

// ── 主流程 ──
(async () => {
  const browser = await chromium.launch({ headless: true, args: ['--disable-dev-shm-usage'] });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  page.setDefaultTimeout(15000);
  page.on('pageerror', (e) => consoleErrors.push({ kind: 'pageerror', text: String(e) }));
  page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push({ kind: 'console', text: m.text() }); });

  let token = null;
  try {
    // ========== 1. 登录 + 进入调度中心 ==========
    await uiLogin(page);
    pass('登录 VenusYu（UI 表单）');
    await gotoDispatch(page);
    const badge0 = await waitServerBadge(page);
    pass('侧栏点击进入调度中心', `服务器徽章=${badge0}`);

    // 预置 Bot 状态（区域/血量饱食/背包）
    try { runPy('bot_status_sim.py', ['--bot', 'mf-001', '--region', 'build', '--health', '18', '--food', '15']); } catch (e) { console.log('bot_status_sim warn', e.message); }

    // ========== 2. 明暗主题（PC） ==========
    await ensureTheme(page, 'light');
    await page.waitForTimeout(600);
    await shot('02-pc-light-dispatch-overview.png', page);
    const thL = await page.evaluate(() => document.documentElement.getAttribute('data-theme'));
    chk(thL === 'light', 'PC 亮色主题生效', `data-theme=${thL}`);

    await ensureTheme(page, 'dark');
    await page.waitForTimeout(600);
    await shot('03-pc-dark-dispatch-overview.png', page);
    const thD = await page.evaluate(() => document.documentElement.getAttribute('data-theme'));
    chk(thD === 'dark', 'PC 暗色主题生效', `data-theme=${thD}`);
    await ensureTheme(page, 'light');

    // ========== 3. 移动端视口 390×844 ==========
    const mctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
    const mp = await mctx.newPage();
    mp.on('pageerror', (e) => consoleErrors.push({ kind: 'pageerror(mobile)', text: String(e) }));
    await uiLogin(mp);
    await mp.goto(BASE + '/tasks');
    await mp.waitForSelector('.server-panel', { timeout: 20000 });
    await mp.waitForTimeout(800);
    await ensureTheme(mp, 'light');
    await shot('04-mobile-light-dispatch-overview.png', mp);
    await ensureTheme(mp, 'dark');
    await shot('05-mobile-dark-dispatch-overview.png', mp);
    await mctx.close();
    pass('移动端 390×844 明/暗截图');

    // ========== 4. Bot 状态刷新（区域/背包/血量饱食） ==========
    await page.goto(BASE + '/tasks');
    await page.waitForSelector('.server-panel', { timeout: 20000 });
    try { runPy('bot_status_sim.py', ['--bot', 'mf-001', '--region', 'build', '--health', '18', '--food', '15']); } catch (e) {}
    await page.waitForTimeout(2500); // socket/poll
    const botCardText = await page.locator('.bot-grid').first().innerText().catch(() => '');
    chk(/18/.test(botCardText) && /15/.test(botCardText), 'Bot 卡片实时显示血量18/饱食15', botCardText.replace(/\n/g, ' ').slice(0, 80));
    chk(/建造/.test(botCardText), 'Bot 卡片显示区域标签(建造区)');
    // 展开背包快照
    const invHeader = page.locator('.bot-collapse .el-collapse-item__header').first();
    if (await invHeader.count()) { await invHeader.click(); await page.waitForTimeout(500); }
    await shot('06-pc-bot-status.png', page, { locator: page.locator('.bot-grid').first(), fullPage: false });
    await shot('06b-pc-bot-status-fullpage.png', page);
    pass('Bot 详情(状态/区域/背包) 截图');

    // ========== 5. 补货指令映射（新增/编辑 → 校验正确&非法 → 保存） ==========
    await page.goto(BASE + '/map-art-tasks');
    await page.waitForSelector('.mapart-list-page', { timeout: 20000 });
    await page.waitForFunction(() => document.querySelectorAll('.el-table__row').length > 0, null, { timeout: 15000 }).catch(() => {});
    await page.getByRole('button', { name: '补货指令映射' }).click();
    await page.waitForSelector('.el-dialog', { timeout: 10000 });
    await page.waitForSelector('.sce-table, .sce-empty', { timeout: 10000 });
    await page.waitForTimeout(500);
    // 确保「启用每色自定义指令」开关打开（否则输入框 disabled）
    const sw = page.locator('.sce-toolbar .el-switch').first();
    if (await sw.count()) {
      const cls = (await sw.getAttribute('class')) || '';
      if (!/is-checked/.test(cls)) { await sw.click(); await page.waitForTimeout(300); }
    }
    const cmdInput = page.locator('input[placeholder="如 /res tp lixiangxiang.qwp"]').first();
    let supplyOk = false;
    if (await cmdInput.count()) {
      if (await cmdInput.isDisabled().catch(() => true)) {
        if (await sw.count()) { await sw.click(); await page.waitForTimeout(300); }
      }
      // 合法
      await cmdInput.fill('/res tp lixiangxiang.qwp', { timeout: 8000 });
      await page.getByRole('button', { name: '一键校验' }).click();
      await page.waitForTimeout(900);
      const validSummary = await page.locator('.sce-summary').first().innerText().catch(() => '');
      await shot('07-supply-cmd-valid.png', page);
      chk(/校验通过/.test(validSummary), '补货指令：合法指令一键校验通过', validSummary);
      // 非法
      await cmdInput.fill('tp xxx');
      await page.getByRole('button', { name: '一键校验' }).click();
      await page.waitForTimeout(900);
      const invalidSummary = await page.locator('.sce-summary').first().innerText().catch(() => '');
      const errCount = await page.locator('.sce-error').count();
      await shot('08-supply-cmd-invalid.png', page);
      chk(/校验失败/.test(invalidSummary) || errCount > 0, '补货指令：非法指令校验给出错误反馈', invalidSummary || `errorRows=${errCount}`);
      // 保存合法
      await cmdInput.fill('/res tp lixiangxiang.qwp');
      await page.getByRole('button', { name: '保存映射' }).click();
      await page.waitForTimeout(1000);
      supplyOk = true;
    } else {
      fail('补货指令映射：未找到指令输入框');
    }
    // 关闭对话框
    await page.keyboard.press('Escape').catch(() => {});
    await page.waitForTimeout(400);

    // API 双验证：校验端点正确/非法
    token = await apiLogin();
    try {
      const firstTask = (await apiGet(token, '/api/build/map-art/tasks')).tasks[0].task_id;
      const ok = await apiPost(token, `/api/build/map-art/tasks/${firstTask}/supply-config/validate`, { item_commands: { stone: '/res tp ok.place' } });
      const bad = await apiPost(token, `/api/build/map-art/tasks/${firstTask}/supply-config/validate`, { item_commands: { stone: 'no_slash' } });
      chk(ok.ok === true, 'supply-config/validate 合法返回 ok=true');
      chk(bad.ok === false && (bad.errors || []).length > 0, 'supply-config/validate 非法返回 errors', JSON.stringify(bad.errors));
      if (supplyOk) {
        const cfg = await apiGet(token, `/api/build/map-art/tasks/${firstTask}/supply-config`);
        chk(!!(cfg.item_commands && cfg.item_commands.stone), '补货指令映射已落库(item_commands.stone)', JSON.stringify(cfg.item_commands));
      }
    } catch (e) { fail('supply-config API 验证异常', e.message); }

    // ========== 6. 派发到队列 ==========
    await page.goto(BASE + '/tasks');
    await page.waitForSelector('.server-panel', { timeout: 20000 });
    await page.getByRole('tab', { name: '地图画建造' }).click().catch(() => {});
    await page.waitForTimeout(600);
    const dispatchBtns = page.locator('.el-table__row').getByRole('button', { name: '派发' });
    const nDisp = await dispatchBtns.count();
    if (nDisp > 0) {
      await dispatchBtns.first().click();
      await page.waitForSelector('.el-dialog:has-text("派发任务到 Bot 队列")', { timeout: 10000 });
      await page.waitForTimeout(400);
      await shot('09-dispatch-dialog.png', page);
      // 选择目标 Bot
      const sel = page.locator('.el-dialog .el-select').first();
      await sel.click();
      await page.waitForTimeout(500);
      const opt = page.locator('.el-select-dropdown__item:visible').filter({ hasText: 'MapBot' }).first();
      await opt.waitFor({ state: 'visible', timeout: 8000 });
      await opt.click({ timeout: 8000 });
      await page.waitForTimeout(300);
      // 确认派发（对话框 footer 的派发按钮）
      const confirm = page.locator('.el-dialog__footer').getByRole('button', { name: '派发' }).first();
      await confirm.click();
      await page.waitForTimeout(2500);
      const qCount = await page.locator('.queue-item').count();
      chk(qCount > 0, '派发后 Bot 任务队列出现队列项', `queueItems=${qCount}`);
      await shot('10-queue-after-dispatch.png', page);
      pass('派发地图画任务到指定 Bot（队列）');
    } else {
      fail('派发到队列：地图画任务行无「派发」按钮');
    }

    // ========== 7. 地图画 2D 预览 + 增量刷新 ==========
    runPy('mapart_placed_sim.py', ['--task', CANVAS_TASK, '--reset']);
    // 同步 task.placed_blocks=0 以保持一致
    try { runPy('mapart_placed_sim.py', ['--task', CANVAS_TASK, '--progress']); } catch (e) {}
    await page.goto(BASE + '/map-art/' + CANVAS_TASK);
    await page.waitForSelector('canvas.mpc-canvas', { timeout: 20000 });
    await page.waitForTimeout(1800);
    const canvasVisible = await page.locator('canvas.mpc-canvas').first().isVisible().catch(() => false);
    const overlayTxt = await page.locator('.mpc-overlay').first().innerText().catch(() => '');
    chk(canvasVisible, '地图画详情 Canvas 2D 预览渲染', overlayTxt ? `overlay=${overlayTxt}` : '');
    const v0 = (await apiGet(token, `/api/build/map-art/tasks/${CANVAS_TASK}/progress`)).version;
    await shot('11-mapart-canvas-initial.png', page, { locator: page.locator('.mpc-panel').first(), fullPage: false });
    const h1 = sha(await page.locator('canvas.mpc-canvas').first().screenshot());
    // 放置增量
    runPy('mapart_placed_sim.py', ['--task', CANVAS_TASK, '--count', '12', '--steps', '4', '--interval', '0.5']);
    await page.waitForTimeout(4000); // 等 2.5s 轮询
    const v1 = (await apiGet(token, `/api/build/map-art/tasks/${CANVAS_TASK}/progress`)).version;
    const h2 = sha(await page.locator('canvas.mpc-canvas').first().screenshot());
    await shot('12-mapart-canvas-incremented.png', page, { locator: page.locator('.mpc-panel').first(), fullPage: false });
    chk(v1 > v0, '2D 增量：progress.version 递增', `v0=${v0} -> v1=${v1}`);
    chk(h1 !== h2, '2D 增量：Canvas 像素发生变化(增量重绘)', `sha ${h1.slice(0, 8)} -> ${h2.slice(0, 8)}`);
    // 增量接口带宽/正确性
    const delta = await apiGet(token, `/api/build/map-art/tasks/${CANVAS_TASK}/blocks/placed?since=${v0}`);
    chk(Array.isArray(delta.blocks) && delta.blocks.length > 0, 'blocks/placed?since 返回增量方块', `delta=${delta.blocks.length} version=${delta.version}`);

    // ========== 8. 断线/维护状态机 ==========
    runPy('maintenance_sim.py', ['reset']);
    runPy('maintenance_sim.py', ['prepare-target', '--port', '25566']);
    runPy('maintenance_sim.py', ['set-running', '--task', CANVAS_TASK]);
    runPy('maintenance_sim.py', ['set-paused-user', '--task', PAUSE_USER_TASK]);
    // 确保假服未在监听（模拟端口维护）
    try { execFileSync('pkill', ['-f', 'fake_mc_status[_]server.py'], { stdio: 'ignore' }); } catch (e) {}
    await sleep(800);

    await page.goto(BASE + '/tasks');
    await page.waitForSelector('.server-panel', { timeout: 20000 });
    await waitServerBadge(page);
    // 连续失败 → SUSPECTED
    runPy('maintenance_sim.py', ['fail', '-n', '3', '--bot', 'mf-001']);
    const st1 = await apiGet(token, '/api/dispatch/server');
    chk(st1.state === 'SUSPECTED', '连续失败达阈值进入 SUSPECTED', `state=${st1.state} failures=${st1.consecutive_failures}`);
    await refreshDispatch(page);
    await shot('13-server-suspected.png', page);

    // 探活（端口不通）→ MAINTENANCE，运行任务置 PAUSED_BY_MAINTENANCE
    runPy('maintenance_sim.py', ['probe']);
    const st2 = await apiGet(token, '/api/dispatch/server');
    chk(st2.state === 'MAINTENANCE', '备用验证失败(ping 不通)→MAINTENANCE', `state=${st2.state} detail=${(st2.last_probe_result || '').slice(0, 60)}`);
    const ovAfterMaint = (await apiGet(token, '/api/tasks/overview')).tasks.filter((t) => t.type === 'map_art');
    const canvasTask = ovAfterMaint.find((t) => t.id === CANVAS_TASK) || {};
    const pauseUserTask = ovAfterMaint.find((t) => t.id === PAUSE_USER_TASK) || {};
    chk(canvasTask.status === 'paused' && canvasTask.pause_reason === 'PAUSED_BY_MAINTENANCE',
      '运行任务被置 paused + PAUSED_BY_MAINTENANCE', `status=${canvasTask.status} reason=${canvasTask.pause_reason}`);
    await refreshDispatch(page);
    await shot('14-server-maintenance.png', page);
    pass('服务器维护徽章/探活倒计时 截图');

    // 恢复：起假服 → ping 通 → RUNNING，仅 PAUSED_BY_MAINTENANCE 任务续建，PAUSED_BY_USER 不动
    const srv = spawn(PY, [path.join(ROOT, 'scripts', 'e2e', 'fake_mc_status_server.py'), '--port', '25566'],
      { env: PYENV, detached: true, stdio: 'ignore' });
    srv.unref();
    await sleep(1800);
    runPy('maintenance_sim.py', ['probe']);
    const st3 = await apiGet(token, '/api/dispatch/server');
    chk(st3.state === 'RUNNING', '端口恢复(ping 通)→RUNNING', `state=${st3.state} detail=${(st3.last_probe_result || '').slice(0, 60)}`);
    await sleep(1500);
    const ovAfterRecover = (await apiGet(token, '/api/tasks/overview')).tasks.filter((t) => t.type === 'map_art');
    const canvasTask2 = ovAfterRecover.find((t) => t.id === CANVAS_TASK) || {};
    const pauseUserTask2 = ovAfterRecover.find((t) => t.id === PAUSE_USER_TASK) || {};
    chk(!canvasTask2.pause_reason && canvasTask2.status !== 'paused',
      '维护暂停任务已自动续建(不再 PAUSED_BY_MAINTENANCE)', `status=${canvasTask2.status} reason=${canvasTask2.pause_reason}`);
    chk(pauseUserTask2.status === 'paused' && pauseUserTask2.pause_reason === 'PAUSED_BY_USER',
      'PAUSED_BY_USER 任务不被动恢复', `status=${pauseUserTask2.status} reason=${pauseUserTask2.pause_reason}`);
    await refreshDispatch(page);
    await shot('15-server-recovered.png', page);
    try { process.kill(-srv.pid); } catch (e) { try { srv.kill(); } catch (e2) {} }

    // 控制台错误汇总
    chk(consoleErrors.filter((e) => e.kind.startsWith('pageerror')).length === 0,
      '无未捕获页面异常(pageerror)', `count=${consoleErrors.filter((e) => e.kind.startsWith('pageerror')).length}`);

  } catch (e) {
    fail('E2E 主流程异常', e && e.stack ? e.stack.split('\n').slice(0, 4).join(' | ') : String(e));
    try { await shot('99-error.png', page); } catch (e2) {}
  } finally {
    const passed = results.filter((r) => r.status === 'PASS').length;
    const total = results.length;
    const report = {
      time: new Date().toISOString(),
      base: BASE,
      summary: { passed, failed: total - passed, total, passRate: total ? +(passed / total * 100).toFixed(1) : 0 },
      results,
      screenshots,
      consoleErrors,
    };
    fs.writeFileSync(path.join(SHOT_DIR, 'e2e_report.json'), JSON.stringify(report, null, 2));
    console.log('\n================ E2E 汇总 ================');
    console.log(`通过 ${passed}/${total} (${report.summary.passRate}%)  截图 ${screenshots.length} 张`);
    results.filter((r) => r.status === 'FAIL').forEach((r) => console.log('  FAIL:', r.name, '—', r.detail));
    console.log('报告:', path.join(SHOT_DIR, 'e2e_report.json'));
    await browser.close().catch(() => {});
    process.exit(total - passed > 0 ? 1 : 0);
  }
})();
