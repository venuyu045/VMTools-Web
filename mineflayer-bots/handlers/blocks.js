/**
 * blocks.js — 方块操作 handler
 *
 * 方法：
 *   place_block(x, y, z, face?)              → 放置方块
 *   dig_block(x, y, z)                       → 挖掘方块
 *   get_world_block_at(x, y, z)              → 获取方块信息
 *   scan_nearby_blocks(radius?, max_count?, matching?) → 扫描附近方块
 */

const { Vec3 } = require('vec3');

// 2026-12-10(B2 补充)：box 扫描的默认单元格上限（≈1e6 格）。超过即按 section 分片并截断告警，
// 避免超大 zone 一次遍历海量坐标拖垮事件循环 / 长时间无响应。可按调用参数 max_cells 覆盖。
const DEFAULT_BOX_MAX_CELLS = 1000000;

// 放置面的方向向量映射
const FACE_VECTORS = {
  'DOWN':  new Vec3(0, -1, 0),
  'UP':    new Vec3(0, 1, 0),
  'NORTH': new Vec3(0, 0, -1),
  'SOUTH': new Vec3(0, 0, 1),
  'WEST':  new Vec3(-1, 0, 0),
  'EAST':  new Vec3(1, 0, 0),
};

// 液体方块不能作为放置参考面（对齐 printer PrinterUtils.canBeClicked：无碰撞箱不可点击）
function isLiquidBlock(block) {
  const name = block?.name || '';
  return name.includes('water') || name.includes('lava') || name.includes('bubble_column');
}

// ── 2026-08-15 第二批（对齐 litematica-printer Action.getValidSide）──
// 交互方块（点击触发 GUI/交互，需潜行；作为参考面时排在最后，防误开箱子/工作台）
function isInteractiveBlock(block) {
  if (!block) return false;
  const name = block.name || '';
  return /chest|barrel|furnace|blast_furnace|smoker|brewing|hopper|dispenser|dropper|crafting_table|enchanting|anvil|door|trapdoor|fence_gate|note_block|jukebox|beacon|lectern|shulker|ender_chest|grindstone|smithing|stonecutter|loom|cartography|composter|cake|dragon_egg|bell|campfire|respawn|lodestone|daylight|cauldron|button|lever|chiseled_bookshelf|decorated_pot/.test(name);
}

// 参考方块有效性：非空气非液体即可。
// ⚠️ 2026-08-15 修正：去掉"不可替换"正则判定——宽泛子串正则（grass/redstone/root
// 等）会误伤 grass_block / redstone_block 等实心平台方块，导致 DOWN 参考被跳过、
// 平台上第一行放置全失败（No reference block）。对齐 printer canBeClicked 的
// 宽松语义：有方块（非空气非液体）即可作为放置参考；交互方块由调用方排序规避。
function isUsableReference(block) {
  if (!block || block.type === 0) return false;
  if (isLiquidBlock(block)) return false;
  return true;
}

// 下落方块（对齐 printer FALLING_CHECK：下方无支撑时放置后立即下落错位）
function isFallingBlockName(name) {
  return name.includes('sand') || name === 'gravel' || name.includes('concrete_powder');
}

function isAirLikeName(name) {
  return !name || name === 'air' || name === 'void_air' || name === 'cave_air';
}

/**
 * @param {import('mineflayer').Bot} bot
 */
function createBlockHandlers(bot) {

  // ── 本地强制更新方块（2026-08-15 P3：服务器放置成功但客户端 blockAt 未同步）──
  // 服务器接受放置后，用 prismarine-block 构造方块并 bot.world.setBlock 写入本地，
  // 让后续 verify / baritone A* 能读到正确状态（否则全是旧 air）。
  async function forceLocalBlock(pos, heldItem) {
    try {
      if (!heldItem || !pos) return;
      const Block = require('prismarine-block')(bot.version);
      const reg = bot.registry;
      const def = reg.blocksByName[heldItem.name];
      if (!def) return;
      // 构造本地方块（biome=0, metadata=0；世界刷新后服务器会覆盖为真实值）
      // ⚠️ 2026-08-16 修复：第4参 stateId 必须传数字（def.defaultState），
      // 此前误传 reg（注册表对象）→ nb.stateId = 整个注册表 → 后续
      // get_world_block_at 返回 state_id 序列化出 271MB 帧 → Python 端
      // websockets max_size 64MB 超限强制关闭连接 → bot 掉线（#50 根因）。
      const nb = new Block(def.id, 0, 0, typeof def.defaultState === 'number' ? def.defaultState : undefined);
      nb.position = pos;
      bot.world.setBlock(pos, nb);
      // 同时广播 blockUpdate（让依赖该事件的逻辑感知）
      bot.emit('blockUpdate', nb, null);
    } catch (e) { /* 本地更新失败忽略 */ }
  }

  // ── 凭空放置（2026-12-13，对齐 litematica-printer `Configs.Print.PLACE_IN_AIR`「凭空放置」）──
  // 与普通放置的区别：不依赖「相邻可点击参考方块」，直接把 use_item_on 包的 location 指向
  // 目标格本身（air），direction 取「目标→bot」方向的面；由服务器判定是否落地
  // （最终仍由引擎 verify 读取服务器真实方块状态确认，绝不本地伪造）。
  // 适用：平坦地图画（脚下有无平台均可）、真实服参考块同步滞后/垫块慢的场景。
  // 不适用：下落方块（会掉落）、楼梯/半砖/门/床等需几何朝向或两段合并的方块（继续走普通路径）。
  const AIR_PLACE_EXCLUDE = /stairs|_slab|_wall$|fence|_door|_trapdoor|_pane$|_plate$|_carpet|_bed$|piston|observer|_torch|_sign$|banner|_button$|lever|_rail|_snow$|_layer$|_candle|_anvil|_grindstone|_hopper|_furnace|_chest$|_barrel|_dispenser|_dropper|_brewing|_beacon|_conduit|_campfire|_lectern|_composter|_stonecutter|_smithing|_loom|_cartography|_bell$|_cauldron|_jukebox|_note_block|_tnt$|_spawner|_head$|_skull$/i;

  function _isAirPlaceableSimpleBlock(name) {
    if (!name) return false;
    const n = String(name).toLowerCase();
    if (isFallingBlockName(n)) return false;  // 下落方块必须走支撑检查
    if (AIR_PLACE_EXCLUDE.test(n)) return false;  // 几何/朝向敏感块走普通路径
    return true;
  }

  // 选择「朝向 bot」的面：把 use_item_on 的 direction 指向 bot 一侧，
  // 命中点落在目标格朝向 bot 的那个面中心（服务器按此判定落点，与朝向无关的整块均可落位）。
  function _chooseAirPlaceFace(pos) {
    const cx = pos.x + 0.5, cy = pos.y + 0.5, cz = pos.z + 0.5;
    let bx = cx, by = cy + 2.0, bz = cz;
    try {
      const p = bot.entity && bot.entity.position;
      if (p) { bx = p.x; by = p.y + 1.6; bz = p.z; }
    } catch (e) { /* ignore */ }
    const dx = bx - cx, dy = by - cy, dz = bz - cz;
    const ax = Math.abs(dx), ay = Math.abs(dy), az = Math.abs(dz);
    if (ay >= ax && ay >= az) return dy >= 0 ? FACE_VECTORS.UP : FACE_VECTORS.DOWN;
    if (ax >= az) return dx >= 0 ? FACE_VECTORS.EAST : FACE_VECTORS.WEST;
    return dz >= 0 ? FACE_VECTORS.SOUTH : FACE_VECTORS.NORTH;
  }

  // ── 放置方块 ──
  // face: UP/DOWN/NORTH/SOUTH/WEST/EAST（点击参考方块的哪个面）
  //       AUTO = 自动选面：遍历候选面找第一个非空气、非液体的参考方块
  //              （对齐 litematica-printer Action.getValidSide 的简化版）
  // 自动选面候选优先级（地图画场景：bot 站行北缘 → 优先北面参考，其次下方地面，
  // 南面/行内/上方兜底）：
  //   SOUTH（ref=北面 z-1）→ DOWN（ref=下方）→ NORTH（ref=南面）
  //   → WEST/EAST（ref=行内 x±1）→ UP（ref=上方）
  // force_local：是否在放置后「在本地客户端世界强制标记该格为已放置」。
  //   默认 true 保持原地图画行为（Via 下客户端可能收不到 blockUpdate，靠本地标记供后续 A*/校验读取）。
  //   ⚠️ 打印机场景必须传 false：否则 verify 读到的是本地伪造值而非服务器真实方块，
  //   会把「服务器其实没放上」误判为成功（实机验证 2026-12-09 发现）。
  // force_look_ignore：跳过 mineflayer `_genericPlace` 内部的 `lookAt`（非 force 会等若干物理 tick ~80ms/块）。
  //   打印机批量高速档用：每批先统一 force look 一次到区域中心，再对本批非朝向类方块用 ignore 发包 →
  //   单块耗时从 ~80ms 降到 ~1ms，服务器仍按覆盖范围/光标接受（实机 bench 验证接受率 100%）。
  //   默认 false，完全保持其它调用方既有行为（朝向类/楼梯 绝不能用 ignore）。
  // 构造 _genericPlace 选项：当启用轻松放置协议 V3（accuratePlacementV3=true 且 cursorX 有效）时，
  // 通过 options.delta 将 V3 位打包的 cursorX（如 2.5 + protocolValue）直接写入 block_place 包，
  // 并强制 forceLook='ignore'，防止 bot.lookAt 瞄向 28.5 格外的假坐标导致朝向被掰歪。
  function _buildGenericPlaceOptions(faceVec, forceLookIgnore, cursorX, accuratePlacementV3) {
    const useV3 = accuratePlacementV3 === true && typeof cursorX === 'number' && Number.isFinite(cursorX);
    if (!useV3) {
      return {
        swingArm: 'right',
        forceLook: forceLookIgnore ? 'ignore' : undefined,
      };
    }
    return {
      swingArm: 'right',
      forceLook: 'ignore',
      delta: new Vec3(cursorX, 0.5 + faceVec.y * 0.5, 0.5 + faceVec.z * 0.5),
    };
  }

  async function place_block({ x, y, z, face = 'UP', trust_down = false, force_local = true, force_look_ignore = false, place_in_air = false, retry_wait_ms = 1500, allow_pad = true, lookYaw = null, lookPitch = null, ref_self = false, cursorX = null, accuratePlacementV3 = false } = {}) {
    try {
      const pos = new Vec3(x, y, z);
      const options = { trust_down };
      let faceVec = FACE_VECTORS[face] || FACE_VECTORS.UP;
      let refPos = pos.minus(faceVec);
      let refBlock = bot.blockAt(refPos);
      // ref_self：双半砖合并的第 2 次（2026-12-17 修 AC-02）→ 要点击「目标格里的已有半砖」的顶面。
      //   点下方石头（原来的 refPos）不会合并，只会一直是 bottom。参考块 = 目标格自身，face=UP。
      if (ref_self) {
        faceVec = FACE_VECTORS.UP;
        refPos = pos;
        refBlock = bot.blockAt(pos);
      }

      // 0) 朝向控制（2026-12-16 修 K1）：printer_engine 的 resolvePlacement 会给朝向类方块
      //    算 lookYaw（如 trapdoor/fence_gate 的 facing）。以前它把 lookYaw 传进来但本函数
      //    不认这个参数 → _genericPlace 内部又 lookAt 目标点把它盖掉 → facing 必错。
      //    这里按 lookYaw 转头并让 _genericPlace 的 lookAt 别覆盖（force_look_ignore=true）。
      if (lookYaw !== null && lookYaw !== undefined) {
        const _yb = bot.entity ? bot.entity.yaw : null;
        try {
          if (typeof bot.look === 'function') await bot.look(lookYaw, lookPitch === null || lookPitch === undefined ? 0 : lookPitch, true);
        } catch (e) { /* ignore */ }
        // 等一个 physics tick：bot.look(force=true) 只设 lastSentYaw，下一 tick 的移动包才把新 yaw 告诉
        // 服务端；立刻发包的话服务端仍按旧朝向判定 facing（实测 trapdoor 必 south）。
        await new Promise((r) => setTimeout(r, 250));
        force_look_ignore = true;
        if (process.env.VMT_PLACE_DIAG === '1') console.log(`[place-diag] lookYaw=${lookYaw} yawBefore=${_yb} yawAfter=${bot.entity && bot.entity.yaw}`);
      }

      // 0. FALLING_CHECK（2026-08-15 第二批，对齐 litematica-printer）：
      //    下落方块（沙/砾石/混凝土粉末）下方无支撑时放置后立即下落错位 → 跳过并提示。
      //    ⚠️ 2026-12-16 修 K1：原来用 targetName = 目标格「当前」方块（通常是 air）判，
      //    永远判不出是下落方块。应看「要放的方块」= 手里的物品名。
      const targetBlock = bot.blockAt(pos);
      const targetName = (targetBlock && targetBlock.name) || '';
      const placeName = ((bot.heldItem && bot.heldItem.name) || targetName || '').replace(/^minecraft:/, '');
      if (isFallingBlockName(placeName)) {
        const below = bot.blockAt(pos.offset(0, -1, 0));
        const belowName = (below && below.name) || 'air';
        if (isAirLikeName(belowName) || isLiquidBlock(below)) {
          return { success: false, error: `下落方块无支撑（${placeName} 下方为 ${belowName}），跳过` };
        }
      }

      // 0.5) 凭空放置（可选）：直接把 use_item_on 包的 location 指向目标格本身，
      //     不找参考面、不垫块、不转头。仅对「普通整块」启用（下落块/楼梯/半砖等走普通路径）。
      //     服务器按自身规则判定是否落位；引擎仍会在之后 verify 读真实状态，避免假成功。
      //    ⚠️ 2026-12-16 修 K1：原判 `_isAirPlaceableSimpleBlock(targetName)` 用的是目标格
      //    「当前」方块（通常是 air）→ 永远 true → 楼梯/半砖/门 也走 AIR 路径（不看 face/
      //    lookYaw → 朝 random）→ 12-13 起 placeInAir 默认开后楼梯精控全废（K1 根因）。
      //    改成判「要放的方块」placeName（手里的物品名）。
      if (place_in_air && _isAirPlaceableSimpleBlock(placeName)) {
        if (!bot.heldItem) return { success: false, error: 'No item in hand' };
        const airFaceVec = _chooseAirPlaceFace(pos);
        try {
          await bot._genericPlace({ position: pos }, airFaceVec, { swingArm: 'right', forceLook: 'ignore' });
          if (process.env.VMT_PLACE_DIAG === '1') {
            console.log(`[place-diag] AIR placed ${x},${y},${z} face=${airFaceVec} held=${bot.heldItem.name}`);
          }
          return { success: true, block: { x, y, z }, placed_with: bot.heldItem.name, face: 'AIR', place_in_air: true };
        } catch (err) {
          return { success: false, error: `凭空放置失败：${err.message}` };
        }
      }

      // 1. 自动选面：face='AUTO' 或指定面参考不可用时，遍历候选面。
      //    2026-08-15 第二批升级（对齐 printer getValidSide）：
      //    - 参考必须「非空气非液体且不可替换」（isUsableReference，半砖/楼梯/按钮不再误当参考）
      //    - 优先「非交互方块」面（北面是箱子/工作台时不再误开 GUI，自动跳到其他面）
      const CANDIDATE_FACES = ['SOUTH', 'DOWN', 'NORTH', 'WEST', 'EAST', 'UP'];
      if (!ref_self && (face === 'AUTO' || !isUsableReference(refBlock))) {
        let chosen = null;    // 首选：非交互方块面
        let fallback = null;  // 兜底：第一个可用面（可能是交互方块）
        for (const f of CANDIDATE_FACES) {
          const fv = FACE_VECTORS[f];
          const rp = pos.minus(fv);
          const rb = bot.blockAt(rp);
          if (!isUsableReference(rb)) continue;
          if (!fallback) fallback = { fv, rp, rb };
          if (!isInteractiveBlock(rb)) {
            chosen = { fv, rp, rb };
            break;
          }
        }
        const finalRef = chosen || fallback;
        if (finalRef) {
          faceVec = finalRef.fv;
          refPos = finalRef.rp;
          refBlock = finalRef.rb;
        }
      }

      if (!ref_self && !isUsableReference(refBlock)) {
        // 2026-08-15 修复：参考全失效可能是 chunk 未加载（传送后/跨 chunk 边界）。
        // 2026-12-13 优化：若目标所在 chunk 已加载且调用方指定 retry_wait_ms <= 0，
        // 立即跳过 1.5s 睡眠（打印机高频流水线不能为已加载区块的空参考白等 1.5s）。
        const refChunkLoaded = (() => {
          try {
            return !!(bot.world && typeof bot.world.hasChunk === 'function'
              && bot.world.hasChunk(Math.floor(refPos.x / 16), Math.floor(refPos.z / 16)));
          } catch (e) { return false; }
        })();
        const effectiveWait = (!refChunkLoaded || retry_wait_ms > 0) ? Math.max(0, Number(retry_wait_ms) || 0) : 0;
        if (effectiveWait > 0 && !(refChunkLoaded && retry_wait_ms === 0)) {
          await new Promise(r => setTimeout(r, effectiveWait));
          refBlock = bot.blockAt(refPos);
          if (!ref_self && !isUsableReference(refBlock)) {
            let chosen = null;
            let fallback = null;
            for (const f of CANDIDATE_FACES) {
              const fv = FACE_VECTORS[f];
              const rp = pos.minus(fv);
              const rb = bot.blockAt(rp);
              if (!isUsableReference(rb)) continue;
              if (!fallback) fallback = { fv, rp, rb };
              if (!isInteractiveBlock(rb)) { chosen = { fv, rp, rb }; break; }
            }
            const finalRef = chosen || fallback;
            if (finalRef) {
              faceVec = finalRef.fv;
              refPos = finalRef.rp;
              refBlock = finalRef.rb;
            }
          }
        }
      }

      if (!ref_self && !isUsableReference(refBlock)) {
        // 2026-08-15 P3 关键：地图画场景 trust_down=true —— 目标正下方是平台
        // （服务器端真实存在），但客户端 blockAt 可能读到旧 air（重连后 Via chunk
        // 数据过期）→ 参考检测误判失效。信任服务器：直接以目标下方为参考发送
        // 放置请求（mineflayer placeBlock 用 refBlock.position，服务器端决定成败）。
        if (options.trust_down) {
          refPos = new Vec3(pos.x, pos.y - 1, pos.z);
          const rb = bot.blockAt(refPos);
          // 即使 rb 是 air 也构造参考（仅用 position），服务器端下方有平台即成功
          refBlock = rb || { position: refPos };
          faceVec = FACE_VECTORS.UP;
          if (rb && isUsableReference(rb)) {
            // 下方确实有参考（客户端读到）→ 直接放置
            // （继续走下方放置逻辑）
          }
          // 客户端读到 air：仍尝试放置（服务器端决定）；失败走垫块兜底
          try {
            if (bot.heldItem) {
              // 2026-08-15 P3：用 _genericPlace 直接发送放置请求（不等待 blockUpdate——
              // 经 Via 服务器放置成功但客户端可能收不到块更新，waitForUpdate 5s 必超时误判失败）
              const trustPlaceOpts = _buildGenericPlaceOptions(faceVec, force_look_ignore, cursorX, accuratePlacementV3);
              await bot._genericPlace(refBlock, faceVec, trustPlaceOpts);
              if (force_local) await forceLocalBlock(pos, bot.heldItem);
              if (process.env.VMT_PLACE_DIAG === '1') {
                console.log(`[place-diag] trust_down OK placed ${x},${y},${z}${trustPlaceOpts.delta ? ` v3CursorX=${trustPlaceOpts.delta.x}` : ''}`);
              }
              return { success: true, block: { x, y, z }, placed_with: bot.heldItem.name, face: 'DOWN', ...(trustPlaceOpts.delta ? { v3_cursor_x: trustPlaceOpts.delta.x } : {}) };
            }
          } catch (e) { /* trust_down 放置失败 → 走垫块 */ }
          // 信任失败（服务器端下方确无方块）→ 真实垫块兜底
          const padded = await padUnderTarget(pos);
          if (!padded) {
            return { success: false, error: `No reference block near ${pos}（自动垫块失败）` };
          }
          refPos = new Vec3(pos.x, pos.y - 1, pos.z);
          refBlock = bot.blockAt(refPos);
          faceVec = FACE_VECTORS.UP;
          if (!ref_self && !isUsableReference(refBlock)) {
            return { success: false, error: `垫块后仍无参考（${pos}）` };
          }
        } else {
          if (!allow_pad) {
            return { success: false, no_reference: true, error: `No reference block near ${pos}` };
          }
          // 2026-08-15 修复「No reference block near」：目标方块周围全是空气
          // （地图画建在平台边缘/悬空处，目标正下方无地面支撑）——参考面全失效。
          // 用背包方块先垫到目标正下方（参考 = bot 脚下/附近的相邻实心方块），
          // 再以垫块为参考放置目标（对齐 litematica-printer PLACE_IN_AIR + Baritone
          // 自动搭支撑的简化实现）。
          const padded = await padUnderTarget(pos);
          if (!padded) {
            return { success: false, error: `No reference block near ${pos}（自动垫块失败）` };
          }
          // 垫块成功后：以垫块为参考（UP 面）放置目标
          refPos = new Vec3(pos.x, pos.y - 1, pos.z);
          refBlock = bot.blockAt(refPos);
          faceVec = FACE_VECTORS.UP;
          if (!ref_self && !isUsableReference(refBlock)) {
            return { success: false, error: `垫块后仍无参考（${pos}）` };
          }
        }
      }

      // 2. 检查手持物品
      if (!bot.heldItem) {
        return { success: false, error: 'No item in hand' };
      }

      // 3. 放置方块（2026-08-15 P3 关键：统一用 _genericPlace 直接发送放置请求——
      //    mineflayer 的 placeBlock 会 waitForUpdate 5s，经 Via 服务器放置成功但
      //    客户端收不到 blockUpdate → 必超时抛错误判失败。发出即成功（信任服务器），
      //    forceLocalBlock 本地标记供 verify/A* 读取。
      const placeOpts = _buildGenericPlaceOptions(faceVec, force_look_ignore, cursorX, accuratePlacementV3);
      if (process.env.VMT_PLACE_DIAG === '1') {
        try {
          const bp = bot.entity?.position;
          console.log(`[place-diag] target=(${x},${y},${z}) ref=${refBlock.name || '?'}@(${refPos.x},${refPos.y},${refPos.z}) face=${faceVec} held=${bot.heldItem.name}x${bot.heldItem.count} botPos=(${bp ? bp.x.toFixed(2) : '?'},${bp ? bp.y.toFixed(2) : '?'},${bp ? bp.z.toFixed(2) : '?'}) ground=${bot.entity?.onGround}${placeOpts.delta ? ` v3CursorX=${placeOpts.delta.x}` : ''}`);
        } catch (e) { /* 日志失败忽略 */ }
      }
      await bot._genericPlace(refBlock, faceVec, placeOpts);
      // 本地强制同步（服务器已放置，客户端 blockAt 可能未更新）
      // ⚠️ 打印机（force_local=false）不做本地伪造，交给引擎读真实同步状态校验。
      if (force_local) { try { await forceLocalBlock(pos, bot.heldItem); } catch (e) { /* 忽略 */ } }
      if (process.env.VMT_PLACE_DIAG === '1') {
        console.log(`[place-diag] OK placed ${x},${y},${z}`);
      }
      return { success: true, block: { x, y, z }, placed_with: bot.heldItem.name, face, ...(placeOpts.delta ? { v3_cursor_x: placeOpts.delta.x } : {}) };
    } catch (err) {
      return { success: false, error: err.message };
    }
  }

  // ── 自动垫参考块（2026-08-15：目标周围无参考面时，用背包方块垫到目标下方）──
  // 目标 (x,y,z) 正下方是空气/水时，找 bot 可触及的相邻实心方块作参考，把背包
  // 方块放到 (x,y-1,z)，让目标有 DOWN 参考面。返回 true 表示垫块成功。
  async function padUnderTarget(pos) {
    try {
      const blockItem = bot.inventory.items()
        .filter(i => i.name && i.name !== 'air' && i.count > 0)
        .sort((a, b) => (b.count || 0) - (a.count || 0))[0];
      if (!blockItem) return false;
      await bot.equip(blockItem, 'hand');
      await new Promise(r => setTimeout(r, 300));

      const below = new Vec3(pos.x, pos.y - 1, pos.z);
      // 候选参考面（从 bot 当前站位/目标下方附近找实心方块，点击其相邻面）
      const botPos = bot.entity?.position;
      const candidates = [];
      if (botPos) {
        const bx = Math.floor(botPos.x), by = Math.floor(botPos.y), bz = Math.floor(botPos.z);
        // bot 脚下及其 8 邻域（水平面），点击朝向 below 的方向
        for (let dx = -1; dx <= 1; dx++) {
          for (let dz = -1; dz <= 1; dz++) {
            const p = new Vec3(bx + dx, by - 1, bz + dz);
            if (p.distanceTo(below) <= 2.5) candidates.push(p);
          }
        }
        // bot 站立格同层（水平 8 邻域），可能用于垫目标正下方侧面
        for (let dx = -1; dx <= 1; dx++) {
          for (let dz = -1; dz <= 1; dz++) {
            const p = new Vec3(bx + dx, by, bz + dz);
            if (p.distanceTo(below) <= 2.5) candidates.push(p);
          }
        }
      }
      // 直接目标下方附近的方块（below 的 6 邻域）
      for (const d of [new Vec3(1,0,0), new Vec3(-1,0,0), new Vec3(0,0,1), new Vec3(0,0,-1), new Vec3(0,-1,0), new Vec3(0,1,0)]) {
        candidates.push(below.plus(d));
      }
      for (const ref of candidates) {
        const rb = bot.blockAt(ref);
        if (!rb || rb.type === 0 || isLiquidBlock(rb)) continue;
        const faceVec = below.minus(ref); // 从 ref 指向 below 的方向
        if (faceVec.x * faceVec.x + faceVec.y * faceVec.y + faceVec.z * faceVec.z !== 1) continue;
        try {
          await bot.placeBlock(rb, faceVec);
          await new Promise(r => setTimeout(r, 400));
          const placed = bot.blockAt(below);
          if (placed && placed.type !== 0) {
            // 2026-08-15 P3：垫块成功后本地同步（客户端 blockAt 可能未更新，
            // 否则垫块后参考检测仍读 air → 放置失败）
            try {
              const held = bot.heldItem;
              if (held) await forceLocalBlock(below, held);
            } catch (e) { /* 忽略 */ }
            return true;
          }
        } catch (e) { /* 尝试下一个候选 */ }
      }
      return false;
    } catch (err) {
      return false;
    }
  }

  // ── 挖掘方块 ──
  async function dig_block({ x, y, z } = {}) {
    try {
      const pos = new Vec3(x, y, z);
      const block = bot.blockAt(pos);

      if (!block || block.type === 0) {
        return { success: false, error: `No block at (${x},${y},${z})` };
      }

      await bot.dig(block);
      return { success: true, dug: { name: block.name, type: block.type }, position: { x, y, z } };
    } catch (err) {
      return { success: false, error: err.message };
    }
  }

  // ── 获取方块信息 ──
  function get_world_block_at({ x, y, z } = {}) {
    try {
      const pos = new Vec3(x, y, z);
      const block = bot.blockAt(pos);
      if (!block || block.type === 0) {
        return { success: true, exists: false, name: 'air', type: 0 };
      }
      return {
        success: true,
        exists: true,
        name: block.name,
        type: block.type,
        // ⚠️ 2026-08-16 防御：stateId 必须数字；若异常（如本地坏 block）返回 null，
        // 严禁把对象（注册表）序列化进响应（曾产生 271MB 帧导致连接被强制关闭）
        state_id: typeof block.stateId === 'number' ? block.stateId : null,
        metadata: block.metadata,
        light: block.light,
        sky_light: block.skyLight,
      };
    } catch (err) {
      return { success: false, error: err.message };
    }
  }

  // ── 大范围平面扫描（2026-08-16：地图画启动对账/环境感知专用） ──
  // 一次遍历区域内【指定层 y】所有方块，返回 {x, z, block}（block 为方块名或 air），
  // 供 Python 端与投影 block_matrix 批量匹配（替代 16384 次逐格 get_world_block_at
  // WS 往返 → 大幅缩短启动对账/重启后重走时间）。
  // ⚠️ bot 重启后本地 world 从服务器重拉（权威状态），此扫描此时最准确。
  // ⚠️ 2026-08-18 修复：未加载 chunk 的坐标 block 返回 null（而非 'air'）——
  // 此前统一返回 'air' 导致「启动对账 → 补放」在 chunk 未加载时把整片区域误判为
  // 缺口（实测 60 格全 air→补放 0 成功）。Python 端对 null 跳过（运行中 _verify_block 兜底）。
  function scan_region_blocks({ x_start, x_end, z_start, z_end, y, max_count = 200000, skip_unloaded = false } = {}) {
    try {
      if (x_start == null || x_end == null || z_start == null || z_end == null || y == null) {
        return { success: false, error: 'x_start/x_end/z_start/z_end/y required' };
      }
      const blocks = [];
      const x0 = Math.min(x_start, x_end), x1 = Math.max(x_start, x_end);
      const z0 = Math.min(z_start, z_end), z1 = Math.max(z_start, z_end);
      let loadedChunks = 0;
      let skippedUnloadedChunks = 0;
      // 2026-12-20 优化：大范围视野扫描模式（skip_unloaded=true）按 16×16 chunk 对齐遍历，
      // 未加载区块整块跳过、不再逐格推送 null，避免超大地图产生百万级空对象撑爆 WS 帧与内存。
      if (skip_unloaded) {
        const cx0 = Math.floor(x0 / 16), cx1 = Math.floor(x1 / 16);
        const cz0 = Math.floor(z0 / 16), cz1 = Math.floor(z1 / 16);
        const yi = Math.floor(y);
        for (let cx = cx0; cx <= cx1 && blocks.length < max_count; cx++) {
          for (let cz = cz0; cz <= cz1 && blocks.length < max_count; cz++) {
            let col = null;
            try { col = bot.world.getColumn(cx, cz); } catch (e) { col = null; }
            if (!col) {
              skippedUnloadedChunks++;
              continue;
            }
            loadedChunks++;
            const bx0 = Math.max(x0, cx * 16), bx1 = Math.min(x1, cx * 16 + 15);
            const bz0 = Math.max(z0, cz * 16), bz1 = Math.min(z1, cz * 16 + 15);
            for (let x = bx0; x <= bx1 && blocks.length < max_count; x++) {
              for (let z = bz0; z <= bz1 && blocks.length < max_count; z++) {
                const b = bot.blockAt(new Vec3(x, yi, z));
                blocks.push({ x, z, block: (b && b.name) ? b.name : 'air' });
              }
            }
          }
        }
        return {
          success: true,
          count: blocks.length,
          blocks,
          loaded_chunks: loadedChunks,
          skipped_unloaded_chunks: skippedUnloadedChunks,
        };
      }
      for (let x = x0; x <= x1 && blocks.length < max_count; x++) {
        for (let z = z0; z <= z1 && blocks.length < max_count; z++) {
          // chunk 未加载：blockAt 返回的也是 air（旧数据/占位），无法区分「真空气」与
          // 「未加载」→ 显式检查 column 是否存在，未加载返回 null 供上层跳过。
          let col = null;
          try { col = bot.world.getColumn(Math.floor(x / 16), Math.floor(z / 16)); } catch (e) { col = null; }
          if (!col) {
            blocks.push({ x, z, block: null });
            continue;
          }
          const b = bot.blockAt(new Vec3(x, y, z));
          blocks.push({ x, z, block: (b && b.name) ? b.name : 'air' });
        }
      }
      return { success: true, count: blocks.length, blocks };
    } catch (err) {
      return { success: false, error: err.message };
    }
  }
  // 性能优化：按 chunk 的 section palette 快速过滤——只对含目标方块的 section
  // 逐格确认坐标，仓库类容器集中场景提速数十倍。
  // 支持两种范围模式：
  //   1) radius：以 bot 为中心 ±radius 包围盒（默认）
  //   2) box：显式 box_min_x/box_max_x/... 按给定范围遍历（适合 zone 已知场景，
  //      避免绕 bot 中心遍历大量无关区块）。max_count 默认 500000，支持超大仓库。
  function scan_nearby_blocks({ radius = 16, max_count = 500000, matching = null,
                                 box_min_x, box_max_x, box_min_y, box_max_y, box_min_z, box_max_z,
                                 max_cells = null } = {}) {
    try {
      if (!bot.entity) {
        return { success: false, error: 'Bot not spawned' };
      }
      const pos = bot.entity.position;

      const blocks = [];
      let minX, maxX, minY, maxY, minZ, maxZ;
      if (box_min_x !== undefined) {
        minX = Math.floor(box_min_x); maxX = Math.ceil(box_max_x);
        minY = Math.max(0, Math.floor(box_min_y)); maxY = Math.min(255, Math.ceil(box_max_y));
        minZ = Math.floor(box_min_z); maxZ = Math.ceil(box_max_z);
      } else {
        minX = Math.floor(pos.x - radius);
        maxX = Math.ceil(pos.x + radius);
        minY = Math.max(0, Math.floor(pos.y - radius));
        maxY = Math.min(255, Math.ceil(pos.y + radius));
        minZ = Math.floor(pos.z - radius);
        maxZ = Math.ceil(pos.z + radius);
      }

      // matching 名集合（去命名空间前缀，兼容 "minecraft:chest" / "chest"）
      let matchSet = null;
      if (matching) {
        const names = String(matching).split(',').map(s => s.trim()).filter(Boolean);
        if (names.length > 0) {
          matchSet = new Set(names.map(n => String(n).includes(':') ? String(n).split(':')[1] : n));
        }
      }

      // 2026-12-10(B2 修复)：box 精确扫描分支——直接用 bot.blockAt 逐坐标判定，
      // **不依赖 getColumn/palette 预过滤**。原因：ViaProxy(26.1↔26.3) 下
      // `bot.world.getColumn()` 返回的 section palette 与实际方块不一致（palette 可能
      // 不含 chest 而该坐标 blockAt 实为 chest），导致原 palette 预过滤把含容器的 section
      // 整段跳过 → 发现 count=0。而 `bot.blockAt` 在本环境（26.1/Via 与 26.3）实测可靠
      // （chest→stateId 3988、barrel→20743 均正确），故 box 扫描按坐标直接读方块名即可。
      if (box_min_x !== undefined) {
        // 2026-12-10(B2 补充·大 zone 保护)：box 逐坐标 blockAt 后，超大仓库/zone 一次遍历
        // 过多坐标会拖慢事件循环。按 **16×16×16 section 分片** 逐片处理，并施加「单元格
        // 上限 max_cells」（默认 DEFAULT_BOX_MAX_CELLS）保护：超过上限即停止并 truncated=true
        // 告警（超限跳过而非无界遍历）。小 zone 仍按原逐坐标语义完整扫描。
        const MAX_CELLS = (typeof max_cells === 'number' && max_cells > 0)
          ? Math.floor(max_cells) : DEFAULT_BOX_MAX_CELLS;
        const dx = maxX - minX + 1, dy = maxY - minY + 1, dz = maxZ - minZ + 1;
        const totalCells = dx * dy * dz;
        const boxBlocks = [];
        let scannedCells = 0;
        let truncated = false;
        let shards = 0;
        outer:
        for (let sy = minY; sy <= maxY; sy += 16) {
          const ey = Math.min(sy + 15, maxY);
          for (let sz = minZ; sz <= maxZ; sz += 16) {
            const ez = Math.min(sz + 15, maxZ);
            for (let sx = minX; sx <= maxX; sx += 16) {
              const ex = Math.min(sx + 15, maxX);
              const shardCells = (ex - sx + 1) * (ey - sy + 1) * (ez - sz + 1);
              // 单元格上限：本片会超限则停止（至少处理完一片，避免 0 进度）
              if (scannedCells > 0 && scannedCells + shardCells > MAX_CELLS) {
                truncated = true;
                break outer;
              }
              shards++;
              for (let wy = sy; wy <= ey; wy++) {
                for (let wz = sz; wz <= ez; wz++) {
                  for (let wx = sx; wx <= ex; wx++) {
                    if (boxBlocks.length >= max_count) { truncated = truncated || (totalCells > scannedCells + 1); break outer; }
                    scannedCells++;
                    let blk = null;
                    try { blk = bot.blockAt(new Vec3(wx, wy, wz)); } catch (e) { blk = null; }
                    if (!blk || blk.type === 0 || !blk.name || blk.name === 'air' || blk.name === 'cave_air' || blk.name === 'void_air') continue;
                    const bname = String(blk.name);
                    const bbase = bname.includes(':') ? bname.split(':')[1] : bname;
                    if (matchSet && !matchSet.has(bbase)) continue;
                    boxBlocks.push({ x: wx, y: wy, z: wz, name: blk.name, type: blk.type });
                  }
                }
              }
            }
          }
        }
        const sharded = totalCells > 4096;  // 大于一个 section 即按 section 分片处理
        if (truncated) {
          console.warn(`[scan_nearby] box 超单元格上限：已扫描 ${scannedCells}/${totalCells} 格 (max_cells=${MAX_CELLS})，结果可能不完整，建议缩小 zone 或分区扫描`);
        }
        return {
          success: true, count: boxBlocks.length, blocks: boxBlocks,
          sharded, truncated, shards,
          scanned_cells: scannedCells, total_cells: totalCells, max_cells: MAX_CELLS,
          warning: truncated ? `box 超单元格上限 ${MAX_CELLS}，已截断至 ${scannedCells}/${totalCells} 格` : null,
        };
      }

      const registry = bot.registry || {};
      const blocksByStateId = registry.blocksByStateId || {};

      const chunkMinX = Math.floor(minX / 16), chunkMaxX = Math.floor(maxX / 16);
      const chunkMinZ = Math.floor(minZ / 16), chunkMaxZ = Math.floor(maxZ / 16);

      for (let cx = chunkMinX; cx <= chunkMaxX && blocks.length < max_count; cx++) {
        for (let cz = chunkMinZ; cz <= chunkMaxZ && blocks.length < max_count; cz++) {
          let col = null;
          try { col = bot.world.getColumn(cx, cz); } catch (e) { col = null; }
          if (!col && bot.world.columns) col = bot.world.columns[`${cx},${cz}`];
          if (!col) continue;

          const sections = col.sections || [];
          for (let si = 0; si < sections.length && blocks.length < max_count; si++) {
            const section = sections[si];
            if (!section) continue;

            // palette 快速过滤：该区块段不含目标方块则整段跳过
            // 注意：palette 是 stateId 数字数组，需 registry.blocksByStateId 转名字；
            // 若解析不出任何名字（registry 结构不匹配），保守处理为"含目标"逐格确认，
            // 避免误跳过导致漏扫（正确性优先于性能）。
            let hasMatch = false;
            let resolvedAny = false;
            try {
              const palette = section.palette || [];
              for (const p of palette) {
                let nm = '';
                if (typeof p === 'number' || typeof p === 'bigint') {
                  const b = blocksByStateId[Number(p)];
                  nm = (b && b.name) || '';
                } else if (typeof p === 'string') {
                  nm = p;
                } else if (p && (p.name || p.Name)) {
                  nm = p.name || p.Name;
                }
                const base = String(nm).includes(':') ? String(nm).split(':')[1] : nm;
                if (nm) resolvedAny = true;
                if (matchSet) {
                  if (matchSet.has(base)) { hasMatch = true; break; }
                } else if (base && base !== 'air' && base !== 'cave_air' && base !== 'void_air') {
                  hasMatch = true; break;
                }
              }
              if (!resolvedAny) hasMatch = true;  // 全解析失败 → 保守逐格确认
            } catch { hasMatch = true; }

            if (!hasMatch) continue;

            // 逐格确认该 section 与扫描范围的交集
            const baseX = cx * 16, baseZ = cz * 16, secY = si * 16;
            const lx0 = Math.max(0, minX - baseX), lx1 = Math.min(15, maxX - baseX);
            const ly0 = Math.max(0, minY - secY), ly1 = Math.min(15, maxY - secY);
            const lz0 = Math.max(0, minZ - baseZ), lz1 = Math.min(15, maxZ - baseZ);
            for (let ly = ly0; ly <= ly1 && blocks.length < max_count; ly++) {
              for (let lx = lx0; lx <= lx1 && blocks.length < max_count; lx++) {
                for (let lz = lz0; lz <= lz1 && blocks.length < max_count; lz++) {
                  const wx = baseX + lx, wy = secY + ly, wz = baseZ + lz;
                  let blk = null;
                  try { blk = bot.blockAt(new Vec3(wx, wy, wz)); } catch {}
                  if (!blk || blk.type === 0) continue;
                  const bname = String(blk.name || '');
                  const bbase = bname.includes(':') ? bname.split(':')[1] : bname;
                  if (matchSet && !matchSet.has(bbase)) continue;
                  blocks.push({ x: wx, y: wy, z: wz, name: blk.name, type: blk.type });
                }
              }
            }
          }
        }
      }

      return { success: true, count: blocks.length, blocks };
    } catch (err) {
      return { success: false, error: err.message };
    }
  }

  // ── 容器方块名集合（仓库扫描用） ──
  const CONTAINER_NAMES = new Set([
    'chest', 'trapped_chest', 'barrel', 'hopper', 'dispenser', 'dropper',
    'furnace', 'blast_furnace', 'smoker', 'brewing_stand', 'ender_chest',
    'shulker_box', 'white_shulker_box', 'orange_shulker_box', 'magenta_shulker_box',
    'light_blue_shulker_box', 'yellow_shulker_box', 'lime_shulker_box',
    'pink_shulker_box', 'gray_shulker_box', 'light_gray_shulker_box',
    'cyan_shulker_box', 'purple_shulker_box', 'blue_shulker_box',
    'brown_shulker_box', 'green_shulker_box', 'red_shulker_box', 'black_shulker_box',
  ]);

  // ── 扫描已加载区块内的全部容器（不受 ±15 格限制） ──
  // 遍历 bot 已加载的所有区块（范围由服务器下发区块的视野决定，通常
  // view-distance 6~12 区块 = 96~192 格半径），用 section palette 快速过滤
  // 含容器的区块段，再逐格确认容器方块坐标。
  // 读取阶段仍走 Servux（服务端读 NBT，不受距离限制），这里只负责"发现坐标"。
  function scan_loaded_containers({ max_count = 100000 } = {}) {
    try {
      if (!bot.entity) {
        return { success: false, error: 'Bot not spawned' };
      }

      const blocks = [];
      // prismarine-world: columns 是 {"chunkX,chunkZ": chunk} 普通对象；
      // getColumns() 返回 [{chunkX, chunkZ, column}]（推荐），否则从 key 解析。
      let cols = [];
      try { cols = bot.world.getColumns() || []; } catch (e) { console.log('[scan_loaded] getColumns err:', e.message); }
      if (!cols.length && bot.world.columns) {
        cols = Object.entries(bot.world.columns).map(([key, column]) => {
          const parts = String(key).split(',');
          return { chunkX: Number(parts[0]), chunkZ: Number(parts[1]), column };
        });
      }
      let totalSections = 0;
      let samplePalette = '';
      let paletteKeys = '';
      let hitSections = 0;
      let blockNameSample = '';
      const _registry = bot.registry || {};
      const _bbsid = _registry.blocksByStateId || {};
      const _stateId85 = _bbsid[85] ? (_bbsid[85].name || '?') : '(none)';
      for (const { column: col } of cols) {
        const secs = (col && col.sections) || [];
        for (const s of secs) {
          if (!s) continue;
          totalSections++;
          if (!samplePalette && s.palette) {
            samplePalette = JSON.stringify(Array.isArray(s.palette) ? s.palette.slice(0, 3) : s.palette).slice(0, 200);
            paletteKeys = Object.keys(s).join(',');
          }
        }
      }
      console.log('[scan_loaded] cols=', cols.length, 'sections=', totalSections,
                  'palette=', samplePalette, 'sectionKeys=', paletteKeys,
                  'registryKeys=', Object.keys(_registry).slice(0, 12).join(','),
                  'stateId85=', _stateId85);

      for (const { chunkX, chunkZ, column: col } of cols) {
        if (!col || chunkX === undefined || chunkZ === undefined) continue;
        if (blocks.length >= max_count) break;

        const baseX = chunkX * 16;
        const baseZ = chunkZ * 16;
        const sections = col.sections || [];
        for (let si = 0; si < sections.length; si++) {
          const section = sections[si];
          if (!section) continue;
          if (blocks.length >= max_count) break;

          // palette 快速过滤：该区块段不含容器方块则整段跳过（避免逐格 getBlock）
          // prismarine-chunk palette 是 stateId 数字数组，需经 registry 转方块名
          let hasContainer = false;
          try {
            const registry = bot.registry || {};
            const blocksByStateId = registry.blocksByStateId || {};
            const palette = section.palette || [];
            for (const p of palette) {
              let nm = '';
              if (typeof p === 'number' || typeof p === 'bigint') {
                const b = blocksByStateId[Number(p)];
                nm = (b && b.name) || '';
              } else if (typeof p === 'string') {
                nm = p;
              } else if (p && (p.name || p.Name)) {
                nm = p.name || p.Name;
              }
              const base = String(nm).includes(':') ? String(nm).split(':')[1] : nm;
              if (CONTAINER_NAMES.has(base)) { hasContainer = true; hitSections++; break; }
            }
          } catch { hasContainer = true; }

          if (!hasContainer) continue;

          const secY = si * 16;
          // bot.blockAt 读已加载区块方块（mineflayer 公开 API，数据可靠）
          for (let ly = 0; ly < 16 && blocks.length < max_count; ly++) {
            for (let lx = 0; lx < 16 && blocks.length < max_count; lx++) {
              for (let lz = 0; lz < 16 && blocks.length < max_count; lz++) {
                const wx = baseX + lx, wy = secY + ly, wz = baseZ + lz;
                let blk = null;
                try { blk = bot.blockAt(new Vec3(wx, wy, wz)); } catch {}
                if (blk) {
                  const bname = String(blk.name || '');
                  if (!blockNameSample && bname) blockNameSample = bname;
                  const bbase = bname.includes(':') ? bname.split(':')[1] : bname;
                  if (CONTAINER_NAMES.has(bbase)) {
                    blocks.push({ x: wx, y: wy, z: wz, name: blk.name, type: blk.type });
                  }
                }
              }
            }
          }
        }
      }

      console.log('[scan_loaded] found=', blocks.length);
      return { success: true, count: blocks.length, blocks, debug: { cols: cols.length, sections: totalSections, hitSections, blockNameSample, palette: samplePalette, stateId85: _stateId85 } };
    } catch (err) {
      console.error('[scan_loaded] error:', err.message, err.stack);
      return { success: false, error: err.message };
    }
  }

  return { place_block, dig_block, get_world_block_at, scan_nearby_blocks, scan_loaded_containers, scan_region_blocks };
}

module.exports = { createBlockHandlers };
