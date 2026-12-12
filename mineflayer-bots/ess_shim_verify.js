'use strict';
/**
 * ess_shim_verify.js — Essentials 兼容传送 shim 真机验证（连 127.0.0.1:25566，offline，26.1）
 * =====================================================================
 * 断言（全部基于 bot 位置轮询，与 runtime 判定方式一致）：
 *   ① 在 A 点 /esethomes t1 → 到远处 B 点（跨区块 >200 格）/ehomes t1 → 回到 A（容差 2）
 *   ② /kill 制造死亡 → 复活后 /eback → 回到死亡点附近（容差 2）
 *   ③ 预置 VMT_ESS_HOMES={"hub":[...]} → 从远处 /ehomes hub 生效
 *   附加：未知 home 返回 {success:false, error:'unknown_home:...'}；/res tp <home> 兼容
 *
 * 运行：node ess_shim_verify.js
 *   退出码 0 = 全部 PASS，1 = 有 FAIL。
 */
// ⚠️ 必须在 require 业务模块前设置环境（createEssShim 在创建时读取 env）
const A = { x: 70, y: 97, z: 300 };   // 近 spawn（可读区块），站得住的点
const A_FLOOR = { y: 96, x1: 66, x2: 74, z1: 296, z2: 304 };
const B = { x: 700, y: 100, z: 300 };  // 远处（跨区块、>200 格、超出视距）
process.env.VMT_ESS_EMULATE = '1';
process.env.VMT_ESS_HOMES = JSON.stringify({ hub: [A.x, A.y, A.z] });

const path = require('path');
const BOTS_DIR = __dirname;
const MF = path.join(BOTS_DIR, 'node_modules', 'mineflayer');
// 兼容 26.1（该版本数据层已含 26.1/26.3，这里再兜底一次）
try {
  const v = require(path.join(BOTS_DIR, 'node_modules', 'mineflayer', 'lib', 'version'));
  if (!v.testedVersions.includes('26.1')) v.testedVersions.push('26.1');
  v.latestSupportedVersion = v.testedVersions[v.testedVersions.length - 1];
} catch (e) { /* ignore */ }
const mineflayer = require(MF);
const { createChatHandlers } = require(path.join(BOTS_DIR, 'handlers', 'chat.js'));

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const results = [];
function record(name, pass, detail) {
  results.push({ name, pass, detail });
  console.log(`${pass ? 'PASS' : 'FAIL'} | ${name} | ${detail}`);
}
function dist(a, b) {
  if (!a || !b) return Infinity;
  return Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
}
function posOf(bot) {
  const p = bot && bot.entity && bot.entity.position;
  return p ? { x: p.x, y: p.y, z: p.z } : null;
}
async function waitNear(bot, target, tol, timeoutMs) {
  const t0 = Date.now();
  let last = null;
  while (Date.now() - t0 < timeoutMs) {
    last = posOf(bot);
    if (last && dist(last, target) <= tol) return { ok: true, pos: last, ms: Date.now() - t0 };
    await sleep(200);
  }
  return { ok: false, pos: last, ms: Date.now() - t0 };
}
async function rawTp(bot, x, y, z) {
  bot.chat(`/tp ${bot.username} ${x} ${y} ${z}`);
  await sleep(400);
}

(async () => {
  console.log('=== 连接测试服 127.0.0.1:25566 (offline, 26.1) ===');
  const bot = await new Promise((resolve, reject) => {
    const b = mineflayer.createBot({
      host: '127.0.0.1', port: 25566, username: 'EssVerify',
      auth: 'offline', version: '26.1', physicsEnabled: true, respawn: true,
    });
    const to = setTimeout(() => reject(new Error('spawn 超时')), 25000);
    b.once('spawn', () => { clearTimeout(to); resolve(b); });
    b.once('error', (e) => { clearTimeout(to); reject(e); });
    b.once('end', (r) => { /* 断线在下方断言中体现 */ });
  });
  console.log('已登录:', bot.username, 'spawn pos:', JSON.stringify(posOf(bot)));

  // 创建 handlers（内部即创建 ess shim，启用并注册 death 监听）
  const h = createChatHandlers(bot);

  try {
    // 铺 A 点地板（近 spawn，命令可用）
    bot.chat(`/fill ${A_FLOOR.x1} ${A_FLOOR.y} ${A_FLOOR.z1} ${A_FLOOR.x2} ${A_FLOOR.y} ${A_FLOOR.z2} minecraft:stone`);
    await sleep(800);

    // ── 断言 ①：A 存 home → B 取 home 回 A ──
    await rawTp(bot, A.x + 0.5, A.y, A.z + 0.5);
    await sleep(600);
    const rSet = h.run_command({ command: 'esethomes t1' });
    await sleep(300);
    const posA = posOf(bot);
    record('①-a /esethomes t1 返回 success', !!(rSet && rSet.success === true), JSON.stringify(rSet));

    await rawTp(bot, B.x + 0.5, B.y, B.z + 0.5);
    await sleep(1000);
    const posB = posOf(bot);
    record('①-b 已移动到远处 B (>200格)', dist(posB, A) > 200, `B=${JSON.stringify(posB)} 距A=${dist(posB, A).toFixed(1)}`);

    const rHome = h.run_command({ command: 'ehomes t1' });
    const w1 = await waitNear(bot, A, 2, 8000);
    record('①-c /ehomes t1 回到 A (±2)', !!(rHome && rHome.success && w1.ok),
      `resp=${JSON.stringify(rHome)} final=${JSON.stringify(w1.pos)} 距A=${w1.pos ? dist(w1.pos, A).toFixed(2) : 'n/a'}`);

    // ── 断言 ②：/kill 死亡 → 复活 → /eback 回死亡点 ──
    await rawTp(bot, A.x + 0.5, A.y, A.z + 0.5);
    await sleep(600);
    const deathPromise = new Promise((res) => {
      let done = false;
      bot.once('death', () => { if (!done) { done = true; res({ died: true, pos: posOf(bot) }); } });
      setTimeout(() => { if (!done) { done = true; res({ died: false }); } }, 8000);
    });
    bot.chat(`/kill ${bot.username}`);
    let dres = await deathPromise;
    if (!dres.died) { // 兜底 /damage
      bot.chat(`/damage ${bot.username} 1000`);
      dres = await new Promise((res) => { bot.once('death', () => res({ died: true, pos: posOf(bot) })); setTimeout(() => res({ died: false }), 8000); });
    }
    const deathPos = bot._vmtLastDeathPos || dres.pos || null;
    record('②-a /kill 成功制造死亡', dres.died, `death=${JSON.stringify(dres)} deathPos=${JSON.stringify(deathPos)}`);

    // 等待复活（auto-respawn）
    let respawned = false;
    for (let i = 0; i < 60; i++) {
      const p = posOf(bot);
      if (dres.died && p && (bot.health == null || bot.health > 0) && dist(p, A) > 20) { respawned = true; break; }
      // 复活点通常在 world spawn，离 A 有距离
      await sleep(200);
    }
    const afterRespawn = posOf(bot);
    record('②-b 已自动复活（离开死亡点）', respawned, `respawnPos=${JSON.stringify(afterRespawn)} health=${bot.health}`);

    if (deathPos) {
      const rBack = h.run_command({ command: 'eback' });
      const w2 = await waitNear(bot, deathPos, 2, 8000);
      record('②-c /eback 回到死亡点 (±2)', !!(rBack && rBack.success && w2.ok),
        `resp=${JSON.stringify(rBack)} final=${JSON.stringify(w2.pos)} 距死亡点=${w2.pos ? dist(w2.pos, deathPos).toFixed(2) : 'n/a'}`);
    } else {
      record('②-c /eback 回到死亡点 (±2)', false, '未能记录死亡点');
    }

    // ── 断言 ③：预置 hub（VMT_ESS_HOMES） ──
    await rawTp(bot, B.x + 0.5, B.y, B.z + 0.5);
    await sleep(1000);
    const rHub = h.run_command({ command: 'ehomes hub' });
    const w3 = await waitNear(bot, A, 2, 8000);
    record('③ 预置 hub 生效 /ehomes hub 回 A (±2)', !!(rHub && rHub.success && w3.ok),
      `resp=${JSON.stringify(rHub)} final=${JSON.stringify(w3.pos)} 距A=${w3.pos ? dist(w3.pos, A).toFixed(2) : 'n/a'}`);

    // ── 附加：未知 home / res tp 兼容 ──
    const rUnknown = h.run_command({ command: 'ehomes __nope__' });
    record('④ 未知 home 返回 success:false', !!(rUnknown && rUnknown.success === false && String(rUnknown.error || '').startsWith('unknown_home:')),
      JSON.stringify(rUnknown));
    const rRes = h.run_command({ command: 'res tp hub' });
    const w4 = await waitNear(bot, A, 2, 8000);
    record('⑤ /res tp hub 兼容生效', !!(rRes && rRes.success && w4.ok), `resp=${JSON.stringify(rRes)} 距A=${w4.pos ? dist(w4.pos, A).toFixed(2) : 'n/a'}`);

    // 透传检查：非 ess 指令不拦截（run_command 应返回原始 {success:true, command}）
    const rPass = h.run_command({ command: 'time set day' });
    record('⑥ 非 ess 指令原样透传', !!(rPass && rPass.success === true && rPass.command === 'time set day'), JSON.stringify(rPass));

  } finally {
    try { bot.quit(); } catch (e) {}
    await sleep(300);
  }

  const passed = results.filter((r) => r.pass).length;
  const total = results.length;
  console.log(`\n===== 结果: PASS ${passed}/${total} =====`);
  process.exit(passed === total ? 0 : 1);
})().catch((e) => {
  console.error('VERIFY_ERROR:', e && e.stack || e);
  process.exit(1);
});
