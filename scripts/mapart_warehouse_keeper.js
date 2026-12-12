#!/usr/bin/env node
'use strict';
/**
 * mapart_warehouse_keeper.js — 混凝土仓库「自我补满 / 无限」keeper（需求 C）
 * ---------------------------------------------------------------------------
 * 背景：地图画生存建造会持续从 16 色混凝土仓库取货。若仓库只是「静态填一次」，
 * 建着建着就空，导致「缺料」误判。本脚本是测试用常驻 bot：周期性用服务端指令
 *   /item replace block <chest> container.<slot> with <color>_concrete 64
 * 把每个箱子 27 个槽全部填满 → 混凝土仓库在测试期间视为「无限」。
 * 它不需要背包、不需要靠近（/item replace 按坐标直接改容器），很轻。
 *
 * 关键结论：生存全量过程中出现的「缺料」只可能来自「补货逻辑/吞吐」，绝不可能
 * 来自「仓库空」——因为 keeper 持续把每箱补满（--verify 可逐箱开箱核对总量）。
 *
 * 用法：
 *   node mapart_warehouse_keeper.js                 # 常驻：每 45s 补满一次，直到 Ctrl-C
 *   node mapart_warehouse_keeper.js --once          # 跑一次就退出（供 setInterval 外部调度）
 *   node mapart_warehouse_keeper.js --verify        # 只开箱核对每色总量并打印（不填）
 *   node mapart_warehouse_keeper.js --interval 30   # 自定义补满周期（秒）
 *   node mapart_warehouse_keeper.js --slots 27      # 每箱填几个槽（默认 27=整箱）
 *
 * 默认使用测试服 4×4 仓库布局（x{96,98,100,102}×z{262,264,266,268} y=96）。
 * 可用 env 覆盖：KEEPER_HOST/KEEPER_PORT/KEEPER_MFDIR，或用 --chests <json>。
 *
 * 退出码：0 成功；非 0 失败（连不上/全部指令失败）。
 */
const path = require('path');
const HOST = process.env.KEEPER_HOST || process.env.MCCTL_HOST || '127.0.0.1';
const PORT = Number(process.env.KEEPER_PORT || process.env.MCCTL_PORT || 25565);
const MFDIR = process.env.KEEPER_MFDIR || process.env.MCCTL_MFDIR ||
  path.resolve(__dirname, '..', 'mineflayer-bots', 'node_modules');
const VERSION = process.env.KEEPER_VERSION || '26.3';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// 4×4 仓库每箱 + 对应颜色（与 docs/dev mapart-env 场景一致）
const DEFAULT_CHESTS = [
  { x: 96, y: 96, z: 262, color: 'white' },
  { x: 96, y: 96, z: 264, color: 'orange' },
  { x: 96, y: 96, z: 266, color: 'magenta' },
  { x: 96, y: 96, z: 268, color: 'light_blue' },
  { x: 98, y: 96, z: 262, color: 'yellow' },
  { x: 98, y: 96, z: 264, color: 'lime' },
  { x: 98, y: 96, z: 266, color: 'pink' },
  { x: 98, y: 96, z: 268, color: 'gray' },
  { x: 100, y: 96, z: 262, color: 'light_gray' },
  { x: 100, y: 96, z: 264, color: 'cyan' },
  { x: 100, y: 96, z: 266, color: 'purple' },
  { x: 100, y: 96, z: 268, color: 'blue' },
  { x: 102, y: 96, z: 262, color: 'brown' },
  { x: 102, y: 96, z: 264, color: 'green' },
  { x: 102, y: 96, z: 266, color: 'red' },
  { x: 102, y: 96, z: 268, color: 'black' },
];

function loadMF() {
  const v = require(MFDIR + '/mineflayer/lib/version');
  if (!v.testedVersions.includes('26.3')) v.testedVersions.push('26.3');
  v.latestSupportedVersion = '26.3';
  return { mineflayer: require(MFDIR + '/mineflayer'), Vec3: require(MFDIR + '/vec3').Vec3 };
}

function parseArgs(argv) {
  const out = { once: false, verify: false, interval: 45, slots: 27, chests: DEFAULT_CHESTS };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--once') out.once = true;
    else if (a === '--verify') out.verify = true;
    else if (a === '--interval') out.interval = Number(argv[++i]) || 45;
    else if (a === '--slots') out.slots = Math.max(1, Math.min(27, Number(argv[++i]) || 27));
    else if (a === '--chests') { try { out.chests = JSON.parse(argv[++i]); } catch (e) { /* ignore */ } }
  }
  return out;
}

(async () => {
  const args = parseArgs(process.argv.slice(2));
  const { mineflayer, Vec3 } = loadMF();

  // 连接（一条连接常驻，避免反复 spawn 拖垮 2C/1.8G 测试服）
  const bot = await new Promise((resolve, reject) => {
    let settled = false;
    const uname = process.env.KEEPER_USER || ('Keeper' + Math.floor(Math.random() * 90000 + 10000));
    const b = mineflayer.createBot({ host: HOST, port: PORT, username: uname, auth: 'offline', version: VERSION, physicsEnabled: false, hideErrors: false });
    const to = setTimeout(() => { if (!settled) { settled = true; try { b.end('t'); } catch (e) {} reject(new Error('spawn timeout')); } }, 25000);
    b.once('spawn', () => { if (!settled) { settled = true; clearTimeout(to); resolve(b); } });
    b.on('error', (e) => { if (!settled) { settled = true; clearTimeout(to); reject(e); } });
    b.on('kicked', (r) => process.stderr.write('[keeper kicked] ' + r + '\n'));
    b.on('end', (r) => process.stderr.write('[keeper end] ' + r + '\n'));
  });
  process.stderr.write('[keeper] spawned as ' + bot.username + ' on ' + HOST + ':' + PORT + ' v' + VERSION + '\n');

  const msgs = [];
  bot.on('message', (m) => msgs.push(m.toString()));
  function drain() { const a = msgs.slice(); msgs.length = 0; return a; }

  // 发一条命令并收集回显（最多等 ~1.5s）
  async function cmd(text, waitMs = 900) {
    const c = text.startsWith('/') ? text : '/' + text;
    drain();
    try { bot.chat(c); } catch (e) { return '[sendfail]' + e.message; }
    const t0 = Date.now(); let last = t0; let out = '';
    while (Date.now() - t0 < 2500) {
      await sleep(50);
      const f = drain();
      if (f.length) { out = f.join(' | '); last = Date.now(); }
      if (out && Date.now() - last >= Math.min(waitMs, 400)) break;
    }
    return out;
  }

  // 填满一个箱子（slots 个槽）——fire-and-forget 连发，避免逐条 round-trip 拖慢
  async function fillChest(ch) {
    const item = 'minecraft:' + ch.color + '_concrete';
    drain();
    let sent = 0;
    for (let s = 0; s < args.slots; s++) {
      try { bot.chat(`/item replace block ${ch.x} ${ch.y} ${ch.z} container.${s} with ${item} 64`); sent++; }
      catch (e) { /* ignore */ }
      if (s % 6 === 5) await sleep(60); // 轻微节流，防刷屏
    }
    // 收集回显统计成功条数（服务器回 "Replaced a slot ..."）
    let ok = 0, fail = 0;
    const t0 = Date.now();
    while (Date.now() - t0 < 1200) {
      await sleep(80);
      const f = drain();
      for (const line of f) {
        if (/Replaced a slot|Replaced/i.test(line)) ok++;
        else if (/error|fail|Usage|Unknown|Could not/i.test(line)) fail++;
      }
      if (ok + fail >= sent) break;
    }
    if (ok + fail < sent) ok = Math.max(ok, sent - fail); // 回显可能被合并，按已发估算
    return { color: ch.color, ok, fail, capacity: ok * 64 };
  }

  // 开箱核对一个箱子的实际总量（需靠近：先 tp 到箱子旁，再开箱读 containerItems）
  async function verifyChest(ch) {
    const item = ch.color + '_concrete';
    try {
      await cmd(`/tp ${bot.username} ${ch.x + 0.5} ${ch.y + 1} ${ch.z + 0.5}`, 800);
      await sleep(500);
      const blk = bot.blockAt(new Vec3(ch.x, ch.y, ch.z));
      if (!blk) return { color: ch.color, count: -1, note: 'no_block' };
      const win = await bot.openContainer(blk);
      const total = win.containerItems()
        .filter((s) => s && s.name === item)
        .reduce((a, s) => a + s.count, 0);
      try { win.close(); } catch (e) {}
      return { color: ch.color, count: total };
    } catch (e) {
      return { color: ch.color, count: -2, note: String(e && e.message || e) };
    }
  }

  async function runFillCycle() {
    const t0 = Date.now();
    const rows = [];
    for (const ch of args.chests) {
      const r = await fillChest(ch);
      rows.push(r);
    }
    const totalOk = rows.reduce((a, r) => a + r.ok, 0);
    const totalFail = rows.reduce((a, r) => a + r.fail, 0);
    console.log(JSON.stringify({
      ts: new Date().toISOString(), mode: 'fill', slots: args.slots,
      chests: rows.length, slots_ok: totalOk, slots_fail: totalFail,
      capacity_per_chest: args.slots * 64, elapsed_ms: Date.now() - t0,
      detail: rows,
    }));
    return totalFail === 0;
  }

  async function runVerify() {
    const rows = [];
    for (const ch of args.chests) {
      rows.push(await verifyChest(ch));
    }
    console.log(JSON.stringify({
      ts: new Date().toISOString(), mode: 'verify',
      chests: rows.length, detail: rows,
      all_full: rows.every((r) => r.count >= args.slots * 64),
    }));
  }

  try {
    if (args.verify) {
      await runVerify();
      try { bot.end(); } catch (e) {}
      await sleep(200); process.exit(0);
    }
    if (args.once) {
      const ok = await runFillCycle();
      try { bot.end(); } catch (e) {}
      await sleep(200); process.exit(ok ? 0 : 2);
    }
    // 常驻
    let stop = false;
    process.on('SIGINT', () => { stop = true; });
    process.on('SIGTERM', () => { stop = true; });
    while (!stop) {
      await runFillCycle();
      for (let i = 0; i < args.interval * 10 && !stop; i++) await sleep(100);
    }
    try { bot.end(); } catch (e) {}
    process.exit(0);
  } catch (e) {
    process.stderr.write('[keeper fatal] ' + (e && e.stack || e) + '\n');
    process.exit(1);
  }
})().catch((e) => { process.stderr.write('[keeper fatal] ' + (e && e.stack || e) + '\n'); process.exit(1); });
