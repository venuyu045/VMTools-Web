#!/usr/bin/env node
'use strict';
/**
 * sim_server.js — 零依赖本地可视化冰船模拟器 HTTP 服务
 *
 * 启动方式:
 *   node mineflayer-bots/iceboat/sim_server.js
 * 默认访问:
 *   http://127.0.0.1:4480
 */
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');

const PORT = Number(process.env.ICEBOAT_SIM_PORT || 4480);
const HOST = process.env.ICEBOAT_SIM_HOST || '127.0.0.1';
const BASE_DIR = __dirname;
const WEB_DIR = path.join(BASE_DIR, 'web');
const TRACKS_DIR = path.join(BASE_DIR, 'tracks');
const PLANS_DIR = path.join(BASE_DIR, 'plans');

fs.mkdirSync(PLANS_DIR, { recursive: true });

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
};

function sendJson(res, status, data) {
  const body = JSON.stringify(data);
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(body);
}

function readBody(req, limitBytes = 25 * 1024 * 1024) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on('data', (c) => {
      total += c.length;
      if (total > limitBytes) {
        reject(new Error('请求体超出限制'));
        req.destroy();
        return;
      }
      chunks.push(c);
    });
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    req.on('error', reject);
  });
}

function safeFileName(name) {
  const clean = String(name || 'plan').replace(/[^a-zA-Z0-9_\u4e00-\u9fa5.\-]/g, '_');
  return clean.endsWith('.json') ? clean : `${clean}.json`;
}

function isAutosaveArchiveFile(name) {
  // 仅匹配带时间戳的自动归档文件（绝不误删 autosave_best.json 或用户手动命名的方案）
  return /^autosave_.*_\d{6}\.json$/i.test(String(name || ''));
}

function readPlanRank(fp) {
  try {
    const stat = fs.statSync(fp);
    const obj = JSON.parse(fs.readFileSync(fp, 'utf8'));
    const m = obj && obj.meta ? obj.meta : {};
    const finished = m.finished ? 1 : 0;
    const lapTicks = Number.isFinite(m.lapTicks)
      ? m.lapTicks
      : (Number.isFinite(m.lapTimeSec) ? Math.round(m.lapTimeSec * 20) : Number.POSITIVE_INFINITY);
    const collisions = Number.isFinite(m.collisions) ? m.collisions : Number.POSITIVE_INFINITY;
    return { finished, lapTicks, collisions, mtimeMs: stat.mtimeMs };
  } catch {
    return { finished: 0, lapTicks: Number.POSITIVE_INFINITY, collisions: Number.POSITIVE_INFINITY, mtimeMs: 0 };
  }
}

function compareRank(a, b) {
  if (a.finished !== b.finished) return b.finished - a.finished;
  if (a.lapTicks !== b.lapTicks) return a.lapTicks - b.lapTicks;
  if (a.collisions !== b.collisions) return a.collisions - b.collisions;
  return b.mtimeMs - a.mtimeMs;
}

function pruneAutosaveArchives() {
  const archives = fs.readdirSync(PLANS_DIR)
    .filter((f) => isAutosaveArchiveFile(f))
    .map((f) => {
      const fp = path.join(PLANS_DIR, f);
      return { file: f, fp, rank: readPlanRank(fp) };
    });
  if (archives.length <= 1) {
    return { kept: archives.map((x) => x.file), deleted: [] };
  }
  archives.sort((a, b) => compareRank(a.rank, b.rank));
  const kept = [archives[0].file];
  const deleted = [];
  for (let i = 1; i < archives.length; i++) {
    try {
      fs.unlinkSync(archives[i].fp);
      deleted.push(archives[i].file);
    } catch {}
  }
  return { kept, deleted };
}

function sendStaticFile(res, filePath) {
  if (!fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) {
    res.writeHead(404);
    res.end('Not Found');
    return;
  }
  const ext = path.extname(filePath).toLowerCase();
  res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream', 'Cache-Control': 'no-store' });
  fs.createReadStream(filePath).pipe(res);
}

const server = http.createServer(async (req, res) => {
  try {
    const urlObj = new URL(req.url, `http://${req.headers.host || '127.0.0.1'}`);
    const pathname = urlObj.pathname;

    // 共享核心 JS 模块（浏览器与 Node 复用同一份源码）
    if (pathname === '/lib/track_map.js') return sendStaticFile(res, path.join(BASE_DIR, 'track_map.js'));
    if (pathname === '/lib/boat_physics.js') return sendStaticFile(res, path.join(BASE_DIR, 'boat_physics.js'));
    if (pathname === '/lib/mpc_controller.js') return sendStaticFile(res, path.join(BASE_DIR, 'mpc_controller.js'));
    if (pathname === '/lib/optimizer.js') return sendStaticFile(res, path.join(BASE_DIR, 'optimizer.js'));
    if (pathname === '/lib/sim_worker.js') return sendStaticFile(res, path.join(BASE_DIR, 'sim_worker.js'));

    // 赛道列表与读取
    if (pathname === '/api/track' && req.method === 'GET') {
      const name = safeFileName(urlObj.searchParams.get('name') || 'default_track.json');
      return sendStaticFile(res, path.join(TRACKS_DIR, name));
    }

    // 本地方案列表 / 保存 / 读取 / 删除 / 批量删除 / 清理旧自动保存
    if (pathname === '/api/plans' && req.method === 'GET') {
      const files = fs.readdirSync(PLANS_DIR).filter((f) => f.endsWith('.json'));
      const list = files.map((f) => {
        const fp = path.join(PLANS_DIR, f);
        try {
          const stat = fs.statSync(fp);
          const obj = JSON.parse(fs.readFileSync(fp, 'utf8'));
          return {
            file: f,
            sizeKB: +(stat.size / 1024).toFixed(1),
            mtimeMs: stat.mtimeMs,
            isAutosaveArchive: isAutosaveArchiveFile(f),
            meta: obj.meta || {},
          };
        } catch {
          return { file: f, sizeKB: +(fs.statSync(fp).size / 1024).toFixed(1), mtimeMs: 0, isAutosaveArchive: isAutosaveArchiveFile(f), meta: { name: f } };
        }
      });
      list.sort((a, b) => compareRank(
        {
          finished: a.meta && a.meta.finished ? 1 : 0,
          lapTicks: a.meta && Number.isFinite(a.meta.lapTicks) ? a.meta.lapTicks : (a.meta && Number.isFinite(a.meta.lapTimeSec) ? Math.round(a.meta.lapTimeSec * 20) : Number.POSITIVE_INFINITY),
          collisions: a.meta && Number.isFinite(a.meta.collisions) ? a.meta.collisions : Number.POSITIVE_INFINITY,
          mtimeMs: a.mtimeMs || 0,
        },
        {
          finished: b.meta && b.meta.finished ? 1 : 0,
          lapTicks: b.meta && Number.isFinite(b.meta.lapTicks) ? b.meta.lapTicks : (b.meta && Number.isFinite(b.meta.lapTimeSec) ? Math.round(b.meta.lapTimeSec * 20) : Number.POSITIVE_INFINITY),
          collisions: b.meta && Number.isFinite(b.meta.collisions) ? b.meta.collisions : Number.POSITIVE_INFINITY,
          mtimeMs: b.mtimeMs || 0,
        }
      ));
      return sendJson(res, 200, { plans: list });
    }

    if (pathname === '/api/plans/prune-autosaves' && req.method === 'POST') {
      const result = pruneAutosaveArchives();
      return sendJson(res, 200, { ok: true, ...result });
    }

    if (pathname === '/api/plans/batch-delete' && req.method === 'POST') {
      const raw = await readBody(req);
      const parsed = JSON.parse(raw || '{}');
      const files = Array.isArray(parsed.files) ? parsed.files : [];
      const deleted = [];
      const missing = [];
      for (const item of files) {
        const fname = safeFileName(item);
        const fp = path.join(PLANS_DIR, fname);
        if (fs.existsSync(fp) && fs.statSync(fp).isFile()) {
          fs.unlinkSync(fp);
          deleted.push(fname);
        } else {
          missing.push(fname);
        }
      }
      return sendJson(res, 200, { ok: true, deleted, missing });
    }

    if (pathname === '/api/plans' && req.method === 'POST') {
      const raw = await readBody(req);
      const parsed = JSON.parse(raw);
      const plan = parsed.plan || parsed;
      const fname = safeFileName(parsed.filename || (plan.meta && plan.meta.name) || `plan_${Date.now()}.json`);
      const fp = path.join(PLANS_DIR, fname);
      const tmpFp = `${fp}.${process.pid}.${Date.now()}.tmp`;
      let sizeKB = 0;
      try {
        const serialized = JSON.stringify(plan);
        fs.writeFileSync(tmpFp, serialized, 'utf8');
        fs.renameSync(tmpFp, fp);
        sizeKB = +(fs.statSync(fp).size / 1024).toFixed(1);
      } catch (err) {
        try { if (fs.existsSync(tmpFp)) fs.unlinkSync(tmpFp); } catch {}
        throw err;
      }
      let prunedFiles = [];
      let keptFile = fname;
      let wasPruned = false;
      if (parsed.keepOnlyFastestAutosave && isAutosaveArchiveFile(fname)) {
        const pruneRes = pruneAutosaveArchives();
        prunedFiles = pruneRes.deleted;
        if (pruneRes.kept && pruneRes.kept.length > 0) keptFile = pruneRes.kept[0];
        wasPruned = prunedFiles.includes(fname);
      }
      return sendJson(res, 200, { ok: true, file: fname, keptFile, wasPruned, path: fp, sizeKB, prunedFiles });
    }

    if (pathname.startsWith('/api/plans/') && req.method === 'GET') {
      const fname = safeFileName(decodeURIComponent(pathname.slice('/api/plans/'.length)));
      return sendStaticFile(res, path.join(PLANS_DIR, fname));
    }

    if (pathname.startsWith('/api/plans/') && req.method === 'DELETE') {
      const fname = safeFileName(decodeURIComponent(pathname.slice('/api/plans/'.length)));
      const fp = path.join(PLANS_DIR, fname);
      if (fs.existsSync(fp)) fs.unlinkSync(fp);
      return sendJson(res, 200, { ok: true });
    }

    // 静态页面
    if (pathname === '/' || pathname === '/index.html') {
      return sendStaticFile(res, path.join(WEB_DIR, 'index.html'));
    }

    const staticCandidate = path.join(WEB_DIR, path.normalize(pathname).replace(/^(\.\.(\/|\\|$))+/, ''));
    if (staticCandidate.startsWith(WEB_DIR) && fs.existsSync(staticCandidate) && fs.statSync(staticCandidate).isFile()) {
      return sendStaticFile(res, staticCandidate);
    }

    res.writeHead(404);
    res.end('Not Found');
  } catch (err) {
    sendJson(res, 500, { error: String(err && err.message ? err.message : err) });
  }
});

server.listen(PORT, HOST, () => {
  console.log(`\n================================================`);
  console.log(`  VMTools 冰船离线可视化模拟器已启动`);
  console.log(`  访问地址: http://${HOST}:${PORT}`);
  console.log(`  方案目录: ${PLANS_DIR}`);
  console.log(`================================================\n`);
});
