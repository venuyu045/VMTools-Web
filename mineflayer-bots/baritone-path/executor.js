/**
 * executor.js —— baritone / UMPK 风格移动执行器（逐 Movement 控制键执行）
 *
 * 相比旧版的改进：
 *   1) 明确区分移动种类：TRAVERSE / DIAGONAL（走）、ASCEND（跳上 1 格）、
 *      PARKOUR（疾跑跳跨空隙）、DESCEND / FALL（走下悬崖/自由下落，可能多格）；
 *   2) 疾跑跳（PARKOUR）改为「起跳即按住 jump+sprint+forward 连续小跳」，
 *      修复旧版「到落点 2 格内才跳」导致起跳过晚跳不过空隙的问题；
 *   3) 下落类（DESCEND/FALL）不再按普通走处理：朝向目标水平位置、必要时前进，
 *      持续等待「落地且 y 到位」，按体积/下落距离给足超时；
 *   4) 到位判定对下落类要求 onGround，避免半空误判；对走/跳类沿用旧版宽容判定
 *      （格坐标一致或水平浮点距 <1.0，且 y 偏差≤1）。
 *
 * 每个 Movement 通过 mineflayer 控制键模拟：
 *   - 先 lookAt 目标格（保证 forward 语义=朝目标）
 *   - forward 前进；ASCEND/PARKOUR 按需 jump；sprint 由调用方按剩余路径决定
 */

const { Vec3 } = require('vec3');

const TICK_MS = 50;
const ARRIVE_Y = 1.0;          // 垂直到位容差（格）
const HORIZONTAL_ARRIVE = 1.0; // 水平浮点到位容差（格）

/** 读取 bot 脚部坐标（floor 为脚格，p* 为浮点坐标）。 */
function botFoot(bot) {
  const p = bot.entity ? bot.entity.position : null;
  if (!p) return null;
  return { x: Math.floor(p.x), y: Math.floor(p.y), z: Math.floor(p.z), px: p.x, py: p.y, pz: p.z };
}

function isOnGround(bot) {
  try { return !!(bot.entity && bot.entity.onGround); } catch (e) { return false; }
}

/** 判断移动种类。 */
function moveKind(mv) {
  const n = String(mv.name || '');
  if (n.startsWith('PILLAR') || n.startsWith('BRIDGE')) return 'place';
  if (n.startsWith('PARKOUR')) return 'parkour';
  if (n.startsWith('ASCEND')) return 'ascend';
  if (n === 'FALL' || n.startsWith('DESCEND') || (mv.dy < 0)) return 'descend';
  if (n.startsWith('DIAGONAL')) return 'diagonal';
  return 'traverse';
}

/**
 * 执行一个 movement（阻塞直到到位/超时/失败）。
 * @param {object} opts { onLog?, sprint? }
 * @returns {{success:boolean, reason?:string, position?:object}}
 */
async function executeMovement(bot, mv, opts = {}) {
  const { onLog, sprint = false } = opts;
  const log = (msg) => { if (onLog) onLog(msg); };

  const kind = moveKind(mv);
  // 需要搭块的移动 → 交给调用方 scaffold 兜底
  if (kind === 'place') {
    return { success: false, reason: 'need_place:' + mv.name, position: botFoot(bot) };
  }

  const to = mv.to;
  const startFoot = botFoot(bot);
  if (!startFoot) return { success: false, reason: 'no_entity' };
  const dropBlocks = startFoot.y - to.y;   // >0 表示下落
  // 单段超时：基础 8s；下落类按格数放大（每格 0.35s，封顶 15s）
  let MOVE_TIMEOUT_MS = 8000;
  if (kind === 'descend' && dropBlocks > 1) {
    MOVE_TIMEOUT_MS = Math.min(15000, 8000 + dropBlocks * 350);
  }

  // 1) 面向目标格（forward 语义=朝目标）。下落类若目标就在正下方，则保持当前朝向。
  const horizontalDist = Math.hypot((to.x + 0.5) - startFoot.px, (to.z + 0.5) - startFoot.pz);
  try {
    if (horizontalDist > 0.6 || kind !== 'descend') {
      await bot.lookAt(new Vec3(to.x + 0.5, startFoot.py, to.z + 0.5));
      await sleep(120);
    }
  } catch (e) { /* lookAt 失败继续 */ }

  let arrived = false;
  let lastPos = botFoot(bot);
  let stillMs = 0;
  let strafeAttempts = 0;
  const start = Date.now();

  const ctrl = { forward: false, back: false, left: false, right: false, jump: false, sneak: false, sprint: false };
  const setCtrl = (patch) => {
    for (const k of Object.keys(ctrl)) {
      const v = patch[k] !== undefined ? patch[k] : false;
      if (bot.controlState[k] !== v) bot.setControlState(k, v);
      ctrl[k] = v;
    }
  };

  try {
    // 2) 初始控制键
    if (kind === 'parkour') {
      // 疾跑跳：起跳即按住 jump+sprint+forward（连续小跳）。
      // 实机验证 2026-12-09：静止/低速起跳跳距约 2.4 格，可稳定跨越 1 格空隙（需水平 2 格位移）；
      // 跨 ≥2 格空隙需要满速疾跑（约 3 格助跑），而本分段执行器每段收尾会清空控制键与速度，
      // parkour 段从静止起跳助跑不足，故 D=3（跨 2 格）在真实环境不可靠（已知限制，见报告）。
      setCtrl({ forward: true, sprint: true, jump: true });
    } else if (kind === 'descend') {
      // 下落类：需要前进到目标列（走到边缘），但绝不跳跃
      setCtrl({ forward: horizontalDist > 0.6, sprint: false, jump: false });
    } else {
      // 走/爬升：长距离疾跑（爬升段强制关疾跑防跳过头）
      const allowSprint = !!sprint && kind !== 'ascend';
      setCtrl({ forward: true, sprint: allowSprint });
    }

    while (Date.now() - start < MOVE_TIMEOUT_MS) {
      await sleep(TICK_MS);
      const f = botFoot(bot);
      if (!f) continue;

      const hDistToTarget = Math.hypot(f.px - (to.x + 0.5), f.pz - (to.z + 0.5));
      const horizontalOK = (f.x === to.x && f.z === to.z) || hDistToTarget < HORIZONTAL_ARRIVE;
      // 爬升类目标比当前高 1 格：若沿用 ARRIVE_Y=1.0，脚 y 与目标 y 天然差 1 会被误判「已到位」，
      // 导致不跳/停住（实机验证 2026-12-09：上 1 格台阶超时卡住）。爬升类收紧到 0.5。
      const yTol = kind === 'ascend' ? 0.5 : ARRIVE_Y;
      const yOK = Math.abs(f.py - to.y) <= yTol;

      if (kind === 'ascend') {
        // 爬升 1 格：始终前进；接近目标且尚未跳上去时保持 jump，跳上去后停跳。
        // ⚠️ setCtrl 会把未指定的键重置为 false，所以这里必须显式带 forward:true，
        //    否则一按 jump 就把 forward 关掉 → 原地跳不前进 → 永远上不去（实机验证 2026-12-09）。
        if (hDistToTarget < 1.5 && !yOK) {
          setCtrl({ forward: true, sprint: false, jump: true });
        } else if (yOK) {
          setCtrl({ forward: true, sprint: false, jump: false });
        }
      }
      // parkour：保持初始 setCtrl({forward:true,sprint:true,jump:true}) 的连续跳，
      // 循环内不重置（否则 yOK 一满足就关掉 forward 导致停在沟边/掉沟）。

      if (kind === 'descend') {
        // 下落类：到达目标水平列后停止前进，避免冲出落点；等待落地
        if (hDistToTarget < 0.7) {
          setCtrl({ forward: false });
        } else {
          setCtrl({ forward: true, sprint: false });
        }
        // 到位需「水平接近 + y 到位 + 已落地」
        if (horizontalOK && yOK && isOnGround(bot)) { arrived = true; break; }
      } else if (kind === 'parkour') {
        // 疾跑跳跨越：必须落到对岸且已落地才算到位（避免半空经过目标上方误判）
        if (horizontalOK && yOK && isOnGround(bot)) { arrived = true; break; }
      } else {
        if (horizontalOK && yOK) { arrived = true; break; }
      }

      // 卡住检测（仅非下落类；下落类本身会出现「停住等落地」）
      if (kind !== 'descend' && lastPos) {
        const moved = Math.hypot(f.px - lastPos.px, f.py - lastPos.py, f.pz - lastPos.pz);
        if (moved < 0.05) {
          stillMs += TICK_MS;
          if (stillMs > 2000) {
            if (strafeAttempts < 2) {
              strafeAttempts++;
              stillMs = 0;
              const side = strafeAttempts % 2 === 1 ? 'left' : 'right';
              try {
                setCtrl({ forward: false, [side]: true, sprint: false });
                await sleep(600);
                setCtrl({ forward: true, [side]: false, sprint: !!sprint });
              } catch (e) { /* 侧移失败忽略 */ }
              continue;
            }
            break;
          }
        } else {
          stillMs = 0;
        }
      }
      lastPos = f;
    }
  } finally {
    setCtrl({ forward: false, back: false, left: false, right: false, jump: false, sneak: false, sprint: false });
  }

  if (arrived) {
    return { success: true, position: botFoot(bot) };
  }
  return { success: false, reason: 'move_timeout:' + mv.name, position: botFoot(bot) };
}

function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }

module.exports = { executeMovement, botFoot, moveKind };
