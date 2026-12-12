'use strict';
/**
 * ess_shim.js — Essentials 兼容传送 shim（bot 层，默认关闭）
 * =====================================================================
 * 背景：真实芒果服使用 EssentialsX 提供 `/esethome(s)` `/ehome(s)` `/eback` `/back`
 * `/res tp` 等传送指令。测试服是 Pumpkin（Rust 服务端 + WASM 插件体系，无 Bukkit/Paper
 * API），无法安装 EssentialsX；本机亦无 Rust 工具链。因此在 **bot 层**实现一个语义兼容
 * 的传送 shim：拦截上述指令，本地维护「具名 home 表 + 死亡点」，翻译为服务端 `/tp`
 * 并返回 { success }，让 runtime 的「传送后轮询 bot 位置判断是否到位」逻辑照常工作。
 *
 * 设计要点：
 *   - 默认关闭：仅当 process.env.VMT_ESS_EMULATE 为 '1'/'true' 时启用；
 *     未启用时 chat.js 的 send_chat / run_command 行为与改造前 100% 一致（生产零影响）。
 *   - 纯位置驱动：runtime 不解析聊天回显，只看 bot 位置，所以 shim 只需真的把 bot
 *     移动到目标点（发 `/tp <self> x y z`），无需伪造聊天反馈。
 *   - 预置 home：环境变量 VMT_ESS_HOMES（JSON，形如
 *     {"mapart":[100,80,200],"mdssj":[...],"qwp":[...]}），启动时装载；
 *     `/esethomes` 运行期可覆盖同名 home。
 *
 * 语义（与任务书一致）：
 *   /esethome  <name> / /esethomes <name>   当前 bot 位置存为具名 home；x/z 取 .5 对齐、y 取整
 *   /ehome     <name> / /ehomes    <name>   存在→ /tp 过去并 success:true；不存在→ unknown_home:<name>
 *   /eback     / /back                      有死亡点→ /tp 到死亡点；否则 success:false
 *   /res tp    <name>                       把 <name> 当 home 名（同名映射），用于兼容食物仓库
 *   其它聊天/命令                            返回 null（由 chat.js 原样透传给 bot.chat）
 *
 * 名字含空格的多参数：取第一个 token 作为 name（如 `/esethomes dth foo` → name="dth"）。
 */

/** Essentials 传送系命令（首 token，小写） */
const ESS_COMMANDS = new Set(['esethome', 'esethomes', 'ehome', 'ehomes', 'eback', 'back', 'res']);

/** 是否启用 shim（默认关闭） */
function isEnabled() {
  const v = String(process.env.VMT_ESS_EMULATE == null ? '' : process.env.VMT_ESS_EMULATE)
    .trim()
    .toLowerCase();
  return v === '1' || v === 'true';
}

/** x/z 取 .5 对齐（方块中心），y 取整（站立方块顶面整数坐标） */
function alignXZ(n) { return Math.floor(Number(n)) + 0.5; }
function alignY(n) { return Math.round(Number(n)); }

/**
 * 创建 Essentials 兼容传送 shim。
 * @param {import('mineflayer').Bot} bot
 * @returns {{ enabled:boolean, handle:(rawText:string)=>object|null, homes:object,
 *            getHomes:()=>object, getDeathPoint:()=>object|null }}
 */
function createEssShim(bot) {
  const enabled = isEnabled();
  /** @type {Record<string,{x:number,y:number,z:number}>} */
  const homes = Object.create(null);

  // ── 预置 home（VMT_ESS_HOMES） ──
  (function loadPresetHomes() {
    const raw = process.env.VMT_ESS_HOMES;
    if (!raw) return;
    try {
      const obj = JSON.parse(raw);
      for (const [name, arr] of Object.entries(obj || {})) {
        if (Array.isArray(arr) && arr.length >= 3 && arr.every((n) => Number.isFinite(Number(n)))) {
          homes[name] = { x: alignXZ(arr[0]), y: alignY(arr[1]), z: alignXZ(arr[2]) };
        }
      }
      console.log(`[ess_shim] 已装载预置 home: ${Object.keys(homes).join(',') || '(空)'}`);
    } catch (e) {
      console.error('[ess_shim] VMT_ESS_HOMES 解析失败（忽略）:', e.message);
    }
  })();

  // ── 死亡点记录 ──
  let deathPoint = null;
  function onDeath() {
    try {
      const p = bot.entity && bot.entity.position;
      if (!p) return;
      deathPoint = { x: alignXZ(p.x), y: alignY(p.y), z: alignXZ(p.z) };
      bot._vmtLastDeathPos = deathPoint; // 与 mineflayer_bot.js 的 death 监听保持同步
      console.log(`[ess_shim] 记录死亡点: ${deathPoint.x},${deathPoint.y},${deathPoint.z}`);
    } catch (e) { /* 忽略 */ }
  }
  if (enabled) {
    try { bot.on('death', onDeath); } catch (e) { /* 忽略 */ }
  }

  function setHome(name) {
    const p = bot.entity && bot.entity.position;
    if (!p) return { success: false, error: 'no_position' };
    homes[name] = { x: alignXZ(p.x), y: alignY(p.y), z: alignXZ(p.z) };
    console.log(`[ess_shim] 存储 home "${name}" = ${homes[name].x},${homes[name].y},${homes[name].z}`);
    return { success: true, name, home: homes[name] };
  }

  function goHome(name) {
    const h = homes[name];
    if (!h) return { success: false, error: `unknown_home:${name}` };
    try {
      bot.chat(`/tp ${bot.username} ${h.x} ${h.y} ${h.z}`);
      console.log(`[ess_shim] 传送 home "${name}" → ${h.x},${h.y},${h.z}`);
      return { success: true, name, home: h };
    } catch (e) {
      return { success: false, error: e.message };
    }
  }

  function goBack() {
    const dp = deathPoint || bot._vmtLastDeathPos;
    if (!dp) return { success: false, error: 'no_death_point' };
    try {
      bot.chat(`/tp ${bot.username} ${dp.x} ${dp.y} ${dp.z}`);
      console.log(`[ess_shim] 返回死亡点 → ${dp.x},${dp.y},${dp.z}`);
      return { success: true, home: dp };
    } catch (e) {
      return { success: false, error: e.message };
    }
  }

  /**
   * 解析并处理一条聊天/命令文本。
   * @param {string} rawText 原始文本（可能带或不带前导 '/'）
   * @returns {object|null} 命中 ess 命令返回结果对象；否则 null（透传）
   */
  function handle(rawText) {
    const text = String(rawText == null ? '' : rawText).trim();
    if (!text) return null;
    const body = text.startsWith('/') ? text.slice(1) : text;
    const tokens = body.split(/\s+/);
    const cmd = (tokens[0] || '').toLowerCase();
    if (!ESS_COMMANDS.has(cmd)) return null; // 透传

    // `/res tp <name>`：只接管 tp 子命令，其余 /res 原样透传
    if (cmd === 'res') {
      if ((tokens[1] || '').toLowerCase() !== 'tp') return null;
      const name = tokens[2];
      if (!name) return { success: false, error: 'missing_home_name' };
      return goHome(name);
    }
    // 存 home
    if (cmd === 'esethome' || cmd === 'esethomes') {
      const name = tokens[1];
      if (!name) return { success: false, error: 'missing_home_name' };
      return setHome(name);
    }
    // 去 home
    if (cmd === 'ehome' || cmd === 'ehomes') {
      const name = tokens[1];
      if (!name) return { success: false, error: 'missing_home_name' };
      return goHome(name);
    }
    // 返回死亡点
    if (cmd === 'eback' || cmd === 'back') {
      return goBack();
    }
    return null;
  }

  return {
    enabled,
    handle,
    homes,
    getHomes: () => Object.assign({}, homes),
    getDeathPoint: () => deathPoint,
  };
}

module.exports = { createEssShim, isEnabled, ESS_COMMANDS };
