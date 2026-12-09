/**
 * pathfinder.js —— mfbot 寻路对外接口（UMPK 风格：A* + 部分路径 + 重规划 + 安全下落）
 *
 * pathTo(bot, goalX, goalY, goalZ, opts)：
 *   1) World 世界模型（blockAt 读取方块，带缓存）
 *   2) A* 计算 movement 序列（moves.js 移动族，含疾跑跳/安全下落）
 *   3) executor 逐段执行（控制键：forward/jump/sprint）
 *   4) 执行失败或只拿到「部分路径」→ 从当前位置【重规划】（最多 maxReplans 次）
 *   5) 遇到 PILLAR（需搭块）→ scaffold_to 兜底（mineflayer 自带）
 *
 * 返回 { success, reason?, path?, position? }
 *
 * 说明（关键改进）：
 *   - 旧版找到的路径一旦某段执行失败就直接整体失败返回；新版会重规划，显著降低
 *     「长距离偶尔卡一下 → 整次寻路失败 → 上层传送/蹲搭」的概率。
 *   - 旧版 A* 只能返回「完整路径或 null」；新版在超时/超节点/区块未加载时返回
 *     「最佳部分路径」，先走一段再重规划，避免大图远距离直接 no_path。
 *   - 下落安全由 moves.js 的下落臂门控（超过 3 格实心地面一律不可行），executor 不再
 *     可能被要求跳崖。
 */

const { World } = require('./world');
const { findPath } = require('./astar');
const { executeMovement, botFoot } = require('./executor');

/** bot 是否已在目标容差内（与 astar 的目标判定语义一致）。 */
function isAtGoal(bot, goalX, goalY, goalZ, maxOffset) {
  const f = botFoot(bot);
  if (!f) return false;
  const yTol = maxOffset === 1 ? 1 : 3;
  const hTol = maxOffset === 1 ? 0 : maxOffset;
  return Math.abs(f.x - goalX) <= hTol
    && Math.abs(f.z - goalZ) <= hTol
    && Math.abs(f.py - goalY) <= yTol;
}

/**
 * 完整寻路执行。
 * @param {Bot} bot mineflayer bot
 * @param {number} goalX @param {number} goalY @param {number} goalZ 目标方块坐标
 * @param {object} opts {
 *   maxOffset=1, maxNodes=20000, timeoutMs=60000, onLog,
 *   maxReplans=3, maxFallHeight=3, maxFallHeightWater=20, allowParkour=true, allowSprint=true, allowScaffold=true, allowPillar=false
 * }
 */
async function pathTo(bot, goalX, goalY, goalZ, opts = {}) {
  const {
    maxOffset = 1,
    maxNodes = 20000,
    timeoutMs = 60000,
    onLog,
    maxReplans = 3,
    maxFallHeight = 3,
    maxFallHeightWater = 20,
    allowParkour = true,
    allowSprint = true,
    allowScaffold = true,
    allowPillar = false,
  } = opts;
  const log = (m) => { if (onLog) onLog(m); };

  const world = new World(bot);
  world.clearCache();
  const start = botFoot(bot);
  if (!start) return { success: false, reason: 'no_position' };

  // chunk 走廊预检：等待起点→目标矩形走廊内【全部】chunk 加载（配合 world.js
  // 未加载块保守判定，避免 A* 在空 chunk 上规划踩空路径）。
  try {
    if (typeof bot.world.hasChunk === 'function') {
      const cx0 = Math.floor(Math.min(start.x, goalX) / 16);
      const cx1 = Math.floor(Math.max(start.x, goalX) / 16);
      const cz0 = Math.floor(Math.min(start.z, goalZ) / 16);
      const cz1 = Math.floor(Math.max(start.z, goalZ) / 16);
      const needed = (cx1 - cx0 + 1) * (cz1 - cz0 + 1);
      let loaded = 0;
      for (let i = 0; i < 25; i++) { // 最多等 5s（25×200ms）
        loaded = 0;
        for (let cx = cx0; cx <= cx1; cx++) {
          for (let cz = cz0; cz <= cz1; cz++) {
            if (bot.world.hasChunk(cx, cz)) loaded++;
          }
        }
        if (loaded >= needed) break;
        await sleep(200);
      }
      if (loaded < needed) {
        log(`[baritone] 走廊 chunk 未全部加载（${loaded}/${needed}），等待后仍缺失`);
      }
    }
  } catch (e) { /* 无法检查 chunk 则跳过（回退旧行为） */ }

  log(`[baritone] 寻路 from=(${start.x},${start.y},${start.z}) to=(${goalX},${goalY},${goalZ})`);
  const deadline = Date.now() + timeoutMs;
  const astarOpts = {
    deadline, maxFallHeight, maxFallHeightWater, allowParkour, allowSprint, allowScaffold, allowPillar,
  };

  let curStart = start;
  let replans = 0;
  let totalExecuted = 0;

  for (;;) {
    if (Date.now() > deadline) {
      return { success: false, reason: 'timeout', position: curStart };
    }
    world.clearCache();

    const path = findPath(world, curStart, goalX, goalY, goalZ, maxOffset, maxNodes, astarOpts);
    if (!path || path.length === 0) {
      // 已在目标附近
      if (isAtGoal(bot, goalX, goalY, goalZ, maxOffset)) {
        return { success: true, reason: 'already_there', path: [], position: botFoot(bot) };
      }
      return { success: false, reason: 'no_path', position: curStart };
    }
    log(`[baritone] 路径 ${path.length} 段${path.partial ? '（部分）' : ''}: ${path.map(p => p.name).join(' → ')}`);

    let failed = false;
    let failReason = null;

    for (let i = 0; i < path.length; i++) {
      if (Date.now() > deadline) {
        return { success: false, reason: 'timeout', position: botFoot(bot), path: path.slice(0, i) };
      }
      const mv = path[i];
      const remaining = path.length - i;
      // 疾跑跳（PARKOUR）及其前一段必须 sprint：前一段加速建立满速初速，parkour 才能带速飞跃空隙。
      // ⚠️ 实机验证 2026-12-09：短路径 remaining>8 恒 false → 全程不疾跑，parkour 从低速起跳
      //    跳距仅 ~2.4 格，跨不过 2 格沟（差 ~0.3 格掉沟）。这里强制 parkour 前后 sprint。
      const curIsParkour = String(mv.name).startsWith('PARKOUR');
      const nextIsParkour = (i + 1 < path.length) && String(path[i + 1].name).startsWith('PARKOUR');
      const shouldSprint = remaining > 8 || curIsParkour || nextIsParkour;
      log(`[baritone] 执行 ${i + 1}/${path.length} ${mv.name} → (${mv.to.x},${mv.to.y},${mv.to.z})${shouldSprint ? ' [sprint]' : ''}`);

      const r = await executeMovement(bot, mv, { onLog, sprint: shouldSprint });
      if (r.success) {
        world.clearCache();
        totalExecuted++;
        continue;
      }
      if (r.reason && r.reason.startsWith('need_place:')) {
        // PILLAR/BRIDGE → mineflayer scaffold_to 兜底
        log(`[baritone] ${r.reason} → scaffold 兜底`);
        try {
          if (typeof bot.scaffoldTo === 'function') {
            const sr = await bot.scaffoldTo(new (require('vec3'))(mv.to.x, mv.to.y, mv.to.z), { timeoutMs: 8000 });
            const f = botFoot(bot);
            if (sr && f && Math.hypot(f.px - mv.to.x, f.pz - mv.to.z) <= 0.8) {
              world.clearCache();
              totalExecuted++;
              continue;
            }
          }
        } catch (e) { /* scaffold 失败 */ }
        failed = true; failReason = r.reason; break;
      }
      // 普通移动失败：重试一次（world 缓存可能过期）
      const r2 = await executeMovement(bot, mv, { onLog, sprint: shouldSprint });
      if (r2.success) {
        world.clearCache();
        totalExecuted++;
        continue;
      }
      failed = true;
      failReason = (r2.reason || r.reason || 'move_failed');
      break;
    }

    if (!failed) {
      const f = botFoot(bot);
      if (isAtGoal(bot, goalX, goalY, goalZ, maxOffset)) {
        return { success: true, reason: 'done', path, position: f };
      }
      // 走完路径但未到目标（部分路径，或最后一段落点偏差）→ 重规划
      if (replans < maxReplans) {
        replans++;
        curStart = f;
        log(`[baritone] 路径耗尽未达目标，重规划 #${replans}`);
        continue;
      }
      return { success: false, reason: 'partial_exhausted', position: f };
    }

    // 某段失败 → 从当前位置重规划
    if (replans < maxReplans) {
      replans++;
      const f = botFoot(bot);
      curStart = f || curStart;
      log(`[baritone] 段失败(${failReason})，重规划 #${replans}`);
      // 稍作停顿，等待服务器状态/区块稳定
      await sleep(200);
      continue;
    }
    return { success: false, reason: failReason, position: botFoot(bot) };
  }
}

function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }

module.exports = { pathTo, isAtGoal };
