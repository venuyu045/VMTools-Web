//! 方块操作、移动控制与 MC 26.3（协议 777）动作封包编码器。
//!
//! 对齐 `mineflayer-bots/handlers/blocks.js` 与 `handlers/movement.js` 的核心决策逻辑：
//! - 下落方块无支撑检查（FALLING_CHECK）
//! - 凭空放置（`place_in_air`，仅普通整块）
//! - `ref_self`（双半砖合并第 2 次）
//! - 自动选面优先级 `SOUTH → DOWN → NORTH → WEST → EAST → UP`（优先非交互方块）
//! - `trust_down` 兜底路径
//! - 轻松放置协议 V3 `cursorX` 位打包透传（强制 `force_look_ignore = true`，防转头望向假坐标）

use serde::{Deserialize, Serialize};

use crate::mc_blocks_263::{
    is_air_state, is_falling_block_name, is_interactive_block_name, is_liquid_state,
    is_usable_reference,
};
use crate::schematic::{is_fence_gate_block, is_slab_block, is_stair_block, is_trapdoor_block};
use crate::varint::{
    write_block_pos, write_bool, write_f32, write_f64, write_i8, write_u8, write_varint,
};
use crate::world::WorldState;

/// Minecraft 方块面方向（与 26.3 协议 `direction` 枚举一致）。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[repr(u8)]
pub enum BlockFace {
    Down = 0,
    Up = 1,
    North = 2,
    South = 3,
    West = 4,
    East = 5,
}

impl BlockFace {
    pub fn offset(self) -> (i32, i32, i32) {
        match self {
            BlockFace::Down => (0, -1, 0),
            BlockFace::Up => (0, 1, 0),
            BlockFace::North => (0, 0, -1),
            BlockFace::South => (0, 0, 1),
            BlockFace::West => (-1, 0, 0),
            BlockFace::East => (1, 0, 0),
        }
    }

    pub fn from_str_name(s: &str) -> Option<Self> {
        match s.trim().to_ascii_uppercase().as_str() {
            "DOWN" | "BOTTOM" => Some(BlockFace::Down),
            "UP" | "TOP" => Some(BlockFace::Up),
            "NORTH" => Some(BlockFace::North),
            "SOUTH" => Some(BlockFace::South),
            "WEST" => Some(BlockFace::West),
            "EAST" => Some(BlockFace::East),
            _ => None,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            BlockFace::Down => "DOWN",
            BlockFace::Up => "UP",
            BlockFace::North => "NORTH",
            BlockFace::South => "SOUTH",
            BlockFace::West => "WEST",
            BlockFace::East => "EAST",
        }
    }
}

/// 自动选面候选优先级（对齐 blocks.js：优先北面/下方支撑）。
pub const CANDIDATE_FACES: [BlockFace; 6] = [
    BlockFace::South,
    BlockFace::Down,
    BlockFace::North,
    BlockFace::West,
    BlockFace::East,
    BlockFace::Up,
];

/// 放置方块请求参数（兼容 blocks.js 与打印机引擎 V3 扩展）。
#[derive(Debug, Clone)]
pub struct PlaceRequest {
    pub x: i32,
    pub y: i32,
    pub z: i32,
    /// 指定点击面名称（`AUTO` / `UP` / `DOWN` / `NORTH` / `SOUTH` / `WEST` / `EAST`）。
    pub face: String,
    pub trust_down: bool,
    pub place_in_air: bool,
    pub ref_self: bool,
    pub force_look_ignore: bool,
    pub look_yaw: Option<f32>,
    pub look_pitch: Option<f32>,
    pub accurate_placement_v3: bool,
    pub cursor_x: Option<f64>,
    pub offhand: bool,
}

impl Default for PlaceRequest {
    fn default() -> Self {
        Self {
            x: 0,
            y: 0,
            z: 0,
            face: "UP".to_string(),
            trust_down: false,
            place_in_air: false,
            ref_self: false,
            force_look_ignore: false,
            look_yaw: None,
            look_pitch: None,
            accurate_placement_v3: false,
            cursor_x: None,
            offhand: false,
        }
    }
}

/// 经世界校验与策略计算后的最终发包计划。
#[derive(Debug, Clone)]
pub struct PlacePlan {
    pub ref_x: i32,
    pub ref_y: i32,
    pub ref_z: i32,
    pub direction: BlockFace,
    pub cursor_x: f32,
    pub cursor_y: f32,
    pub cursor_z: f32,
    pub force_look_ignore: bool,
    pub look_yaw: Option<f32>,
    pub look_pitch: Option<f32>,
    pub place_in_air: bool,
    pub v3_cursor_x: Option<f32>,
    pub hand: i32,
}

/// 判断是否属于允许「凭空放置」的普通整块（排除朝向/楼梯/半砖/活板门/下落方块）。
pub fn is_air_placeable_simple_block(name: &str) -> bool {
    let n = name.strip_prefix("minecraft:").unwrap_or(name);
    if n.is_empty() || is_falling_block_name(n) {
        return false;
    }
    if is_stair_block(n)
        || is_slab_block(n)
        || is_trapdoor_block(n)
        || is_fence_gate_block(n)
        || n.contains("door")
        || n.contains("bed")
        || n.contains("sign")
        || n.contains("banner")
        || n.contains("torch")
        || n.contains("repeater")
        || n.contains("comparator")
        || n.contains("observer")
        || n.contains("piston")
        || n.contains("hopper")
        || n.contains("dispenser")
        || n.contains("dropper")
        || n.contains("chest")
        || n.contains("furnace")
    {
        return false;
    }
    true
}

/// 根据机器人眼部坐标与目标方块中心选择最自然的空气放置面。
pub fn choose_air_place_face(eye: (f64, f64, f64), target: (i32, i32, i32)) -> BlockFace {
    let dx = eye.0 - (target.0 as f64 + 0.5);
    let dy = eye.1 - (target.1 as f64 + 0.5);
    let dz = eye.2 - (target.2 as f64 + 0.5);
    let (ax, ay, az) = (dx.abs(), dy.abs(), dz.abs());
    if ay >= ax && ay >= az {
        if dy >= 0.0 { BlockFace::Up } else { BlockFace::Down }
    } else if ax >= az {
        if dx >= 0.0 { BlockFace::East } else { BlockFace::West }
    } else if dz >= 0.0 {
        BlockFace::South
    } else {
        BlockFace::North
    }
}

/// 解析最终放置发包计划（严格对齐 `handlers/blocks.js` 含 V3 `cursorX` 语义）。
pub fn resolve_place_plan(
    world: Option<&WorldState>,
    req: &PlaceRequest,
    held_item_name: &str,
    eye_pos: (f64, f64, f64),
) -> Result<PlacePlan, String> {
    let held_norm = held_item_name.strip_prefix("minecraft:").unwrap_or(held_item_name);
    if held_norm.is_empty() || held_norm == "air" {
        return Err("手持为空，无法放置方块".to_string());
    }

    // 1) 下落方块无支撑检查（FALLING_CHECK）
    if is_falling_block_name(held_norm) {
        if let Some(w) = world {
            let below = w.get_state_id(req.x, req.y - 1, req.z).unwrap_or(0);
            if is_air_state(below) || is_liquid_state(below) {
                return Err(format!("下落方块无支撑（{held_norm} 下方为空或液体），跳过"));
            }
        }
    }

    let hand = if req.offhand { 1 } else { 0 };
    let v3_cx = if req.accurate_placement_v3 {
        req.cursor_x.filter(|v| v.is_finite()).map(|v| v as f32)
    } else {
        None
    };

    // 2) 凭空放置快路径（仅普通整块）
    if req.place_in_air && is_air_placeable_simple_block(held_norm) {
        let face = choose_air_place_face(eye_pos, (req.x, req.y, req.z));
        let (fx, fy, fz) = face.offset();
        return Ok(PlacePlan {
            ref_x: req.x,
            ref_y: req.y,
            ref_z: req.z,
            direction: face,
            cursor_x: 0.5 + fx as f32 * 0.5,
            cursor_y: 0.5 + fy as f32 * 0.5,
            cursor_z: 0.5 + fz as f32 * 0.5,
            // 有显式 look_yaw 时必须允许上层发送 PLAY_LOOK（否则楼梯/活板门朝向永远不转）
            force_look_ignore: req.force_look_ignore || req.look_yaw.is_none(),
            look_yaw: req.look_yaw,
            look_pitch: req.look_pitch,
            place_in_air: true,
            v3_cursor_x: None,
            hand,
        });
    }

    // 3) 确定参考方块与点击面
    let (ref_x, ref_y, ref_z, direction) = if req.ref_self {
        (req.x, req.y, req.z, BlockFace::Up)
    } else {
        let explicit_face = if req.face.eq_ignore_ascii_case("AUTO") {
            None
        } else {
            BlockFace::from_str_name(&req.face)
        };

        let usable = |w: &WorldState, rx: i32, ry: i32, rz: i32| -> Option<(bool, bool)> {
            let sid = w.get_state_id(rx, ry, rz)?;
            if !is_usable_reference(sid) {
                return None;
            }
            let interactive = crate::mc_blocks_263::block_by_state_id(sid)
                .map(|b| is_interactive_block_name(b.name))
                .unwrap_or(false);
            Some((true, interactive))
        };

        match (world, explicit_face) {
            (Some(w), Some(f)) => {
                let (ox, oy, oz) = f.offset();
                let (rx, ry, rz) = (req.x - ox, req.y - oy, req.z - oz);
                if usable(w, rx, ry, rz).is_some() {
                    (rx, ry, rz, f)
                } else if req.trust_down {
                    (req.x, req.y - 1, req.z, BlockFace::Up)
                } else {
                    pick_candidate_face(w, req.x, req.y, req.z, req.trust_down)?
                }
            }
            (Some(w), None) => pick_candidate_face(w, req.x, req.y, req.z, req.trust_down)?,
            (None, Some(f)) => {
                let (ox, oy, oz) = f.offset();
                (req.x - ox, req.y - oy, req.z - oz, f)
            }
            (None, None) => (req.x, req.y - 1, req.z, BlockFace::Up),
        }
    };

    let (fx, fy, fz) = direction.offset();
    let default_cx = 0.5 + fx as f32 * 0.5;
    let default_cy = 0.5 + fy as f32 * 0.5;
    let default_cz = 0.5 + fz as f32 * 0.5;

    let final_cx = v3_cx.unwrap_or(default_cx);
    // force_look_ignore 语义 = 禁止自动 lookAt；显式 look_yaw 需要先转头，
    // 因此仅在 V3 未指定 look_yaw 时由 V3 抑制自动转头（原实现把 look_yaw 自身也吞掉）。
    let force_look_ignore = req.force_look_ignore || (v3_cx.is_some() && req.look_yaw.is_none());

    Ok(PlacePlan {
        ref_x,
        ref_y,
        ref_z,
        direction,
        cursor_x: final_cx,
        cursor_y: default_cy,
        cursor_z: default_cz,
        force_look_ignore,
        look_yaw: req.look_yaw,
        look_pitch: req.look_pitch,
        place_in_air: false,
        v3_cursor_x: v3_cx,
        hand,
    })
}

fn pick_candidate_face(
    world: &WorldState,
    x: i32,
    y: i32,
    z: i32,
    trust_down: bool,
) -> Result<(i32, i32, i32, BlockFace), String> {
    let mut fallback: Option<(i32, i32, i32, BlockFace)> = None;
    for f in CANDIDATE_FACES {
        let (ox, oy, oz) = f.offset();
        let (rx, ry, rz) = (x - ox, y - oy, z - oz);
        let Some(sid) = world.get_state_id(rx, ry, rz) else {
            continue;
        };
        if !is_usable_reference(sid) {
            continue;
        }
        let interactive = crate::mc_blocks_263::block_by_state_id(sid)
            .map(|b| is_interactive_block_name(b.name))
            .unwrap_or(false);
        if !interactive {
            return Ok((rx, ry, rz, f));
        }
        if fallback.is_none() {
            fallback = Some((rx, ry, rz, f));
        }
    }
    if let Some(fb) = fallback {
        return Ok(fb);
    }
    if trust_down {
        return Ok((x, y - 1, z, BlockFace::Up));
    }
    Err(format!("No reference block near ({x},{y},{z})"))
}

/// 移动控制输入状态（对齐 MC 26.3 `packet_player_input` 位掩码）。
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct ControlState {
    pub forward: bool,
    pub backward: bool,
    pub left: bool,
    pub right: bool,
    pub jump: bool,
    pub sneak: bool,
    pub sprint: bool,
}

impl ControlState {
    /// 编码为 26.3 `player_input` (0x2b) bitflags u8。
    pub fn to_input_flags(&self) -> u8 {
        let mut f = 0u8;
        if self.forward { f |= 1 << 0; }
        if self.backward { f |= 1 << 1; }
        if self.left { f |= 1 << 2; }
        if self.right { f |= 1 << 3; }
        if self.jump { f |= 1 << 4; }
        if self.sneak { f |= 1 << 5; }
        if self.sprint { f |= 1 << 6; }
        f
    }

    pub fn set_by_name(&mut self, control: &str, value: bool) -> Result<(), String> {
        match control.trim().to_ascii_lowercase().as_str() {
            "forward" => self.forward = value,
            "back" | "backward" => self.backward = value,
            "left" => self.left = value,
            "right" => self.right = value,
            "jump" => self.jump = value,
            "sneak" | "shift" => self.sneak = value,
            "sprint" => self.sprint = value,
            other => return Err(format!("不支持的控制键: {other}")),
        }
        Ok(())
    }
}

/// 计算从 `from` 望向 `to` 的 Minecraft 偏航角/俯仰角（单位：度）。
pub fn compute_look_yaw_pitch(from: (f64, f64, f64), to: (f64, f64, f64)) -> (f32, f32) {
    let dx = to.0 - from.0;
    let dy = to.1 - from.1;
    let dz = to.2 - from.2;
    let horiz = (dx * dx + dz * dz).sqrt();
    let yaw = (-dx.atan2(dz)).to_degrees() as f32;
    let pitch = (-dy.atan2(horiz.max(1e-6))).to_degrees().clamp(-90.0, 90.0) as f32;
    (yaw, pitch)
}

// ── MC 26.3（协议 777）Play -> Server 封包编码器 ──────────────────────────

/// `packet_block_place` (0x42)：hand, location, direction, cursorXYZ, insideBlock, worldBorderHit, sequence。
#[allow(clippy::too_many_arguments)]
pub fn encode_block_place(
    hand: i32,
    x: i32,
    y: i32,
    z: i32,
    direction: BlockFace,
    cursor_x: f32,
    cursor_y: f32,
    cursor_z: f32,
    inside_block: bool,
    world_border_hit: bool,
    sequence: i32,
) -> Vec<u8> {
    let mut out = Vec::with_capacity(32);
    write_varint(hand, &mut out);
    write_block_pos(x, y, z, &mut out);
    write_varint(direction as i32, &mut out);
    write_f32(cursor_x, &mut out);
    write_f32(cursor_y, &mut out);
    write_f32(cursor_z, &mut out);
    write_bool(inside_block, &mut out);
    write_bool(world_border_hit, &mut out);
    write_varint(sequence, &mut out);
    out
}

/// `packet_block_dig` (0x29)：status(0=start,1=cancel,2=finish,3=drop_all,4=drop_one,5=release,6=swap), pos, face, sequence。
pub fn encode_block_dig(status: i32, x: i32, y: i32, z: i32, face: BlockFace, sequence: i32) -> Vec<u8> {
    let mut out = Vec::with_capacity(16);
    write_varint(status, &mut out);
    write_block_pos(x, y, z, &mut out);
    write_i8(face as i8, &mut out);
    write_varint(sequence, &mut out);
    out
}

/// 构造 26.3 MovementFlags（bit0=on_ground, bit1=horizontal_collision）。
#[inline]
pub fn movement_flags(on_ground: bool, horizontal_collision: bool) -> u8 {
    (if on_ground { 0x01 } else { 0 }) | (if horizontal_collision { 0x02 } else { 0 })
}

/// `packet_position` (0x1e)
pub fn encode_position(x: f64, y: f64, z: f64, flags: u8) -> Vec<u8> {
    let mut out = Vec::with_capacity(25);
    write_f64(x, &mut out);
    write_f64(y, &mut out);
    write_f64(z, &mut out);
    write_u8(flags, &mut out);
    out
}

/// `packet_position_look` (0x1f)
pub fn encode_position_look(x: f64, y: f64, z: f64, yaw: f32, pitch: f32, flags: u8) -> Vec<u8> {
    let mut out = Vec::with_capacity(33);
    write_f64(x, &mut out);
    write_f64(y, &mut out);
    write_f64(z, &mut out);
    write_f32(yaw, &mut out);
    write_f32(pitch, &mut out);
    write_u8(flags, &mut out);
    out
}

/// `packet_look` (0x20)
pub fn encode_look(yaw: f32, pitch: f32, flags: u8) -> Vec<u8> {
    let mut out = Vec::with_capacity(9);
    write_f32(yaw, &mut out);
    write_f32(pitch, &mut out);
    write_u8(flags, &mut out);
    out
}

/// `packet_flying` (0x21)
pub fn encode_flying(flags: u8) -> Vec<u8> {
    vec![flags]
}

/// `packet_entity_action` (0x2a)：0=stop_sleeping, 1=start_sprinting, 2=stop_sprinting, 5=open_inventory, 6=start_fall_flying。
pub fn encode_entity_action(entity_id: i32, action_id: i32, jump_boost: i32) -> Vec<u8> {
    let mut out = Vec::with_capacity(12);
    write_varint(entity_id, &mut out);
    write_varint(action_id, &mut out);
    write_varint(jump_boost, &mut out);
    out
}

/// `packet_player_input` (0x2b)
pub fn encode_player_input(flags: u8) -> Vec<u8> {
    vec![flags]
}

/// `packet_use_item` (0x43)：hand, sequence, rotation(yaw, pitch)。
pub fn encode_use_item(hand: i32, sequence: i32, yaw: f32, pitch: f32) -> Vec<u8> {
    let mut out = Vec::with_capacity(16);
    write_varint(hand, &mut out);
    write_varint(sequence, &mut out);
    write_f32(yaw, &mut out);
    write_f32(pitch, &mut out);
    out
}

/// `packet_chunk_batch_received` (0x0b)
pub fn encode_chunk_batch_received(chunks_per_tick: f32) -> Vec<u8> {
    let mut out = Vec::with_capacity(4);
    write_f32(chunks_per_tick.clamp(0.01, 64.0), &mut out);
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mc_blocks_263::block_by_name;
    use crate::varint::{read_block_pos, read_bool, read_f32, read_varint};

    #[test]
    fn test_resolve_place_plan_v3_and_auto_face() {
        let mut w = WorldState::new(true, -64, 384, 16);
        let stone = block_by_name("stone").unwrap().default_state_id;
        w.set_state_id(10, 63, 10, stone);

        // V3 开启且传入合法 cursor_x=28.5
        let req = PlaceRequest {
            x: 10,
            y: 64,
            z: 10,
            face: "AUTO".into(),
            accurate_placement_v3: true,
            cursor_x: Some(28.5),
            ..Default::default()
        };
        let plan = resolve_place_plan(Some(&w), &req, "oak_stairs", (10.5, 65.6, 12.5)).unwrap();
        assert_eq!((plan.ref_x, plan.ref_y, plan.ref_z), (10, 63, 10));
        assert_eq!(plan.direction, BlockFace::Up);
        assert_eq!(plan.cursor_x, 28.5);
        assert_eq!(plan.v3_cursor_x, Some(28.5));
        assert!(plan.force_look_ignore);

        // V3 关闭时不应用 cursor_x
        let req_off = PlaceRequest {
            x: 10,
            y: 64,
            z: 10,
            face: "UP".into(),
            accurate_placement_v3: false,
            cursor_x: Some(28.5),
            ..Default::default()
        };
        let plan_off = resolve_place_plan(Some(&w), &req_off, "oak_stairs", (10.5, 65.6, 12.5)).unwrap();
        assert_eq!(plan_off.cursor_x, 0.5);
        assert_eq!(plan_off.v3_cursor_x, None);
        assert!(!plan_off.force_look_ignore);
    }

    #[test]
    fn test_falling_check_and_air_place_guard() {
        let w = WorldState::new(true, -64, 384, 16);
        let sand_req = PlaceRequest { x: 0, y: 64, z: 0, face: "AUTO".into(), ..Default::default() };
        assert!(resolve_place_plan(Some(&w), &sand_req, "sand", (0.5, 65.6, 2.5)).is_err());

        // 凭空放置仅限普通整块：楼梯不应走 place_in_air
        let stair_req = PlaceRequest {
            x: 0, y: 64, z: 0, face: "UP".into(), place_in_air: true, trust_down: true, ..Default::default()
        };
        let p = resolve_place_plan(Some(&w), &stair_req, "oak_stairs", (0.5, 65.6, 2.5)).unwrap();
        assert!(!p.place_in_air);
    }

    #[test]
    fn test_encode_block_place_roundtrip() {
        let buf = encode_block_place(0, 10, 63, -20, BlockFace::Up, 28.5, 1.0, 0.5, false, false, 7);
        let mut c = 0;
        assert_eq!(read_varint(&buf, &mut c).unwrap(), 0);
        assert_eq!(read_block_pos(&buf, &mut c).unwrap(), (10, 63, -20));
        assert_eq!(read_varint(&buf, &mut c).unwrap(), 1);
        assert_eq!(read_f32(&buf, &mut c).unwrap(), 28.5);
        assert_eq!(read_f32(&buf, &mut c).unwrap(), 1.0);
        assert_eq!(read_f32(&buf, &mut c).unwrap(), 0.5);
        assert!(!read_bool(&buf, &mut c).unwrap());
        assert!(!read_bool(&buf, &mut c).unwrap());
        assert_eq!(read_varint(&buf, &mut c).unwrap(), 7);
        assert_eq!(c, buf.len());
    }

    #[test]
    fn test_control_state_and_look() {
        let mut cs = ControlState::default();
        cs.set_by_name("forward", true).unwrap();
        cs.set_by_name("sneak", true).unwrap();
        assert_eq!(cs.to_input_flags(), (1 << 0) | (1 << 5));
        let (yaw, pitch) = compute_look_yaw_pitch((0.0, 64.0, 0.0), (0.0, 64.0, 10.0));
        assert!(yaw.abs() < 0.01 && pitch.abs() < 0.01);
    }
}
