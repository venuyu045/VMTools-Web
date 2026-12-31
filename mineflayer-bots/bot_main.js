#!/usr/bin/env node

/**
 * bot_main.js — mineflayer bot 进程入口
 *
 * 用法:
 *   node bot_main.js \
 *     --ws-port 44444 \
 *     --mc-host localhost \
 *     --mc-port 25565 \
 *     --username VMBot \
 *     --auth offline \
 *     --version 1.21.11 \
 *     --status-interval 5000 \
 *     --viewer-port 3007 \
 *     --viewer-host 0.0.0.0
 *
 * auth 模式：offline | microsoft | yggdrasil
 * yggdrasil 模��需设置 --auth-server-url 或 AUTH_SERVER_URL 环境变量
 * yggdrasil 默认使用 MC_USERNAME 和 MC_PASSWORD 作为登录凭据
 *
 * 由 MineflayerProcessManager 从 Python 端启动。
 */

// ── 解析命令行参数（必须在加载 mineflayer 前支持 --utf8-compat） ──
function parseArgs() {
  const args = {};
  const raw = process.argv.slice(2);
  for (let i = 0; i < raw.length; i++) {
    const token = raw[i];
    if (!token.startsWith('--')) continue;
    const key = token.replace(/^--/, '');
    const val = raw[++i];
    if (val !== undefined) {
      const num = Number(val);
      args[key.replace(/-/g, '_')] = (val !== '' && !isNaN(num)) ? num : val;
    }
  }
  return args;
}

function parseBoolFlag(val, fallback) {
  if (val === undefined || val === null || val === '') return fallback;
  if (typeof val === 'boolean') return val;
  const s = String(val).trim().toLowerCase();
  if (s === '1' || s === 'true' || s === 'yes' || s === 'on') return true;
  if (s === '0' || s === 'false' || s === 'no' || s === 'off') return false;
  return fallback;
}

const PRE_ARGS = parseArgs();

// ── UTF-8 / CESU-8（Java Modified UTF-8）兼容解码补丁（必须在加载 mineflayer 之前执行） ──
// 修复 QQ 群桥接插件 / Java 服务端发来的 6 字节代理对 emoji（如 📣）被 Node 解成 6 个 的问题。
const utf8CompatEnabled = parseBoolFlag(
  PRE_ARGS.utf8_compat !== undefined ? PRE_ARGS.utf8_compat : process.env.VMT_UTF8_COMPAT,
  true
);
if (utf8CompatEnabled) {
  try {
    const { patchProtodefUtf8 } = require('./handlers/utf8_compat');
    patchProtodefUtf8();
  } catch (err) {
    console.error(`[bot_main] utf8 compat patch failed: ${err.message}`);
  }
}

// ── 版本白名单扩展（必须在加载 mineflayer 之前执行） ──
// mineflayer 官方 testedVersions 最高 1.21.11，但数据层 minecraft-data 已支持 26.1。
// loader.js 从 lib/version.js 解构 latestSupportedVersion 做白名单检查，
// 此处利用 Node 模块缓存：先 require 并扩展该模块导出，再 require mineflayer，
// 使 bot 能以 26.1 协议连接服务器（服务器 26.2 由 ViaForge/Via 翻译兜底）。
// 未来 26.2 数据就绪后把 '26.2' 加入 extraVersions 即可。
try {
  const mfVersion = require('mineflayer/lib/version');
  const extraVersions = ['26.1'];
  for (const v of extraVersions) {
    if (!mfVersion.testedVersions.includes(v)) {
      mfVersion.testedVersions.push(v);
    }
  }
  mfVersion.latestSupportedVersion = mfVersion.testedVersions[mfVersion.testedVersions.length - 1];
  console.log(`[bot_main] mineflayer version whitelist extended, latestSupportedVersion=${mfVersion.latestSupportedVersion}`);
} catch (err) {
  console.error(`[bot_main] version whitelist patch failed: ${err.message}`);
}

const { createBotProcess } = require('./mineflayer_bot');

// ── ANSI 颜色（终端显示用，与 mineflayer_bot.js 一致） ──
const ANSI = {
  reset: '\x1b[0m',
  green: '\x1b[32m',
  yellow: '\x1b[33m',
  red: '\x1b[31m',
  cyan: '\x1b[36m',
  dim: '\x1b[90m',
};

async function main() {
  const args = PRE_ARGS;

  const options = {
    wsPort: args.ws_port || parseInt(process.env.WS_PORT || '44444', 10),
    mcHost: args.mc_host || process.env.MC_HOST || '127.0.0.1',
    mcPort: args.mc_port || parseInt(process.env.MC_PORT || '25565', 10),
    username: args.username || process.env.MC_USERNAME || 'VMBot',
    password: args.password || process.env.MC_PASSWORD || '',
    auth: args.auth || process.env.MC_AUTH || 'offline',
    version: args.version || process.env.MC_VERSION || '1.21.11',
    statusInterval: args.status_interval || parseInt(process.env.STATUS_INTERVAL || '5000', 10),
    authServerUrl: args.auth_server_url || process.env.AUTH_SERVER_URL || '',
    viewerPort: args.viewer_port || parseInt(process.env.VIEWER_PORT || '0', 10),
    viewerHost: args.viewer_host || process.env.VIEWER_HOST || '0.0.0.0',
    viewerPrefix: args.viewer_prefix || process.env.VIEWER_PREFIX || '',
    viewerFirstPerson: args.viewer_first_person === true || args.viewer_first_person === 1 || String(args.viewer_first_person) === 'true',
    viewerDistance: args.viewer_distance || parseInt(process.env.VIEWER_DISTANCE || '6', 10),
    // 低内存与挂机档位参数（来自 backend/config/afk.yaml）
    profile: args.profile || process.env.VMT_BOT_PROFILE || 'normal',
    viewDistance: args.view_distance,
    disableUnusedPlugins: args.disable_unused_plugins,
    disablePathfinder: args.disable_pathfinder,
    disabledHandlers: args.disabled_handlers,
    unloadFarChunks: args.unload_far_chunks,
    chunkKeepRadius: args.chunk_keep_radius,
    chunkPruneIntervalMs: args.chunk_prune_interval_ms,
    gcIntervalMs: args.gc_interval_ms,
    warnRssMb: args.warn_rss_mb !== undefined ? Number(args.warn_rss_mb) : 0,
    foldReplacementChars: parseBoolFlag(args.fold_replacement_chars, true),
    foldMinRun: args.fold_min_run !== undefined ? Number(args.fold_min_run) : 3,
  };

  console.log(`${ANSI.dim}[bot_main]${ANSI.reset} starting mineflayer bot...`);
  console.log(`${ANSI.dim}[bot_main]${ANSI.reset} ws_port=${options.wsPort} mc_host=${options.mcHost}:${options.mcPort}`);
  console.log(`${ANSI.dim}[bot_main]${ANSI.reset} username=${options.username} auth=${options.auth} version=${options.version}`);
  if (options.viewerPort > 0) {
    console.log(`${ANSI.dim}[bot_main]${ANSI.reset} viewer_port=${options.viewerPort} host=${options.viewerHost} first_person=${options.viewerFirstPerson}`);
  }
  if (options.authServerUrl) {
    console.log(`${ANSI.dim}[bot_main]${ANSI.reset} auth_server_url=${options.authServerUrl}`);
  }

  try {
    const botProcess = await createBotProcess(options);

    // 优雅退出
    const shutdown = async (signal) => {
      console.log(`${ANSI.yellow}[bot_main]${ANSI.reset} received ${signal}, shutting down...`);
      await botProcess.stop();
      process.exit(0);
    };
    process.on('SIGTERM', () => shutdown('SIGTERM'));
    process.on('SIGINT', () => shutdown('SIGINT'));

    // 告诉父进程（Python）已经准备好了
    console.log(`${ANSI.green}[bot_main] READY${ANSI.reset}`);

  } catch (err) {
    console.error(`${ANSI.red}[bot_main] FAILED:${ANSI.reset} ${err.message}`);
    process.exit(1);
  }
}

main();
