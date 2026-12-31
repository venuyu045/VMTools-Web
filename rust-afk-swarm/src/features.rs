//! 极简实体追踪、自动攻击、背包管理与挂机插件热控模块。

use std::collections::HashMap;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::mc_data_263::{entity_info, item_name};
use crate::nbt_text::parse_anonymous_nbt_text;
use crate::varint::{read_f64, read_i16, read_u32, read_uuid, read_varint, write_varint};

/// 实体追踪上限（防高密度主城内存膨胀；每实体仅存约 48 字节）。
const MAX_TRACKED_ENTITIES: usize = 512;

#[derive(Debug, Clone, Serialize)]
pub struct TrackedEntity {
    pub id: i32,
    pub type_id: i32,
    pub name: &'static str,
    pub hostile: bool,
    pub x: f64,
    pub y: f64,
    pub z: f64,
    /// 实体 UUID（仅内存使用，不输出到附近实体 JSON）；用于把玩家实体与 TAB 玩家名对应起来。
    #[serde(skip)]
    pub uuid: Option<[u8; 16]>,
}

#[derive(Default)]
pub struct EntityTracker {
    pub entities: HashMap<i32, TrackedEntity>,
}

impl EntityTracker {
    pub fn clear(&mut self) {
        self.entities.clear();
    }

    pub fn on_spawn(&mut self, payload: &[u8]) {
        let mut c = 0usize;
        let Ok(id) = read_varint(payload, &mut c) else { return };
        let Ok(uuid) = read_uuid(payload, &mut c) else { return };
        let Ok(type_id) = read_varint(payload, &mut c) else { return };
        let (Ok(x), Ok(y), Ok(z)) = (
            read_f64(payload, &mut c),
            read_f64(payload, &mut c),
            read_f64(payload, &mut c),
        ) else {
            return;
        };
        if !x.is_finite() || !y.is_finite() || !z.is_finite() {
            return;
        }
        let (name, hostile) = entity_info(type_id);
        if self.entities.len() >= MAX_TRACKED_ENTITIES && !self.entities.contains_key(&id) {
            let new_is_player = name == "player";
            if new_is_player {
                // 玩家实体优先保留（追随玩家功能依赖目标实体持续存在），只驱逐非玩家普通实体
                if let Some(evict) = self
                    .entities
                    .iter()
                    .find(|(_, e)| !e.hostile && e.name != "player")
                    .map(|(k, _)| *k)
                {
                    self.entities.remove(&evict);
                } else {
                    return;
                }
            } else if !hostile {
                return;
            } else {
                // 优先驱逐一个非敌对且非玩家的实体给敌对目标腾位置
                if let Some(evict) = self
                    .entities
                    .iter()
                    .find(|(_, e)| !e.hostile && e.name != "player")
                    .map(|(k, _)| *k)
                {
                    self.entities.remove(&evict);
                } else {
                    return;
                }
            }
        }
        self.entities.insert(
            id,
            TrackedEntity {
                id,
                type_id,
                name,
                hostile,
                x,
                y,
                z,
                uuid: Some(uuid),
            },
        );
    }

    pub fn on_stepped_move(&mut self, payload: &[u8]) {
        let mut c = 0usize;
        let Ok(id) = read_varint(payload, &mut c) else { return };
        let Ok(props) = read_varint(payload, &mut c) else { return };
        let step_count = (props as u32) >> 1;
        if step_count > 256 {
            return;
        }
        // 使用 i32 累加避免多步位移溢出 i16
        let mut dx = 0i32;
        let mut dy = 0i32;
        let mut dz = 0i32;
        if step_count == 0 {
            let (Ok(x), Ok(y), Ok(z)) = (
                read_i16(payload, &mut c),
                read_i16(payload, &mut c),
                read_i16(payload, &mut c),
            ) else {
                return;
            };
            dx = x as i32;
            dy = y as i32;
            dz = z as i32;
        } else {
            for _ in 0..step_count {
                if read_varint(payload, &mut c).is_err() {
                    return;
                }
                let (Ok(x), Ok(y), Ok(z)) = (
                    read_i16(payload, &mut c),
                    read_i16(payload, &mut c),
                    read_i16(payload, &mut c),
                ) else {
                    return;
                };
                dx += x as i32;
                dy += y as i32;
                dz += z as i32;
            }
        }
        if let Some(e) = self.entities.get_mut(&id) {
            e.x += (dx as f64) / 4096.0;
            e.y += (dy as f64) / 4096.0;
            e.z += (dz as f64) / 4096.0;
        }
    }

    /// 严格对齐 `mc-data-26.3/shims/mc263-types.js` 的 `positionSync263`：
    /// `kind == 1` 时每个 `(x, y, z)` 之后还跟着一个 `ticks: VarInt`。
    pub fn on_sync_position(&mut self, payload: &[u8]) {
        let mut c = 0usize;
        let Ok(id) = read_varint(payload, &mut c) else { return };
        let Ok(kind) = read_varint(payload, &mut c) else { return };
        if kind == 0 {
            let (Ok(x), Ok(y), Ok(z)) = (
                read_f64(payload, &mut c),
                read_f64(payload, &mut c),
                read_f64(payload, &mut c),
            ) else {
                return;
            };
            if x.is_finite() && y.is_finite() && z.is_finite() {
                if let Some(e) = self.entities.get_mut(&id) {
                    e.x = x;
                    e.y = y;
                    e.z = z;
                }
            }
        } else if kind == 1 {
            let Ok(cnt) = read_varint(payload, &mut c) else { return };
            if !(0..=128).contains(&cnt) {
                return;
            }
            let mut last = None;
            for _ in 0..cnt {
                let (Ok(x), Ok(y), Ok(z)) = (
                    read_f64(payload, &mut c),
                    read_f64(payload, &mut c),
                    read_f64(payload, &mut c),
                ) else {
                    break;
                };
                // 关键修复：跳过每个路径点末尾的 ticks VarInt，否则后续点位全部错位
                if read_varint(payload, &mut c).is_err() {
                    break;
                }
                if x.is_finite() && y.is_finite() && z.is_finite() {
                    last = Some((x, y, z));
                }
            }
            if let (Some(e), Some((x, y, z))) = (self.entities.get_mut(&id), last) {
                e.x = x;
                e.y = y;
                e.z = z;
            }
        }
    }

    pub fn on_teleport(&mut self, payload: &[u8]) {
        let mut c = 0usize;
        let Ok(id) = read_varint(payload, &mut c) else { return };
        let (Ok(x), Ok(y), Ok(z)) = (
            read_f64(payload, &mut c),
            read_f64(payload, &mut c),
            read_f64(payload, &mut c),
        ) else {
            return;
        };
        if !x.is_finite() || !y.is_finite() || !z.is_finite() {
            return;
        }
        // 跳过 dx/dy/dz (24B) + yaw/pitch (8B)
        if payload.len().saturating_sub(c) < 32 {
            return;
        }
        c += 32;
        let flags = read_u32(payload, &mut c).unwrap_or(0);
        if let Some(e) = self.entities.get_mut(&id) {
            e.x = if (flags & 0x01) != 0 { e.x + x } else { x };
            e.y = if (flags & 0x02) != 0 { e.y + y } else { y };
            e.z = if (flags & 0x04) != 0 { e.z + z } else { z };
        }
    }

    pub fn on_destroy(&mut self, payload: &[u8]) {
        let mut c = 0usize;
        let Ok(cnt) = read_varint(payload, &mut c) else { return };
        if cnt <= 0 {
            return;
        }
        for _ in 0..cnt.min(4096) {
            let Ok(id) = read_varint(payload, &mut c) else { break };
            self.entities.remove(&id);
        }
    }

    pub fn pick_target(
        &self,
        self_entity_id: Option<i32>,
        px: f64,
        py: f64,
        pz: f64,
        cfg: &CombatConfig,
    ) -> Option<TrackedEntity> {
        if cfg.mode == "off" {
            return None;
        }
        let effective_radius = if cfg.mode == "auto" || cfg.mode == "guard" {
            cfg.attack_radius.max(0.5)
        } else {
            cfg.range.max(0.5)
        };
        let max_sq = effective_radius * effective_radius;
        let mut best: Option<(f64, TrackedEntity)> = None;
        for e in self.entities.values() {
            if self_entity_id == Some(e.id) {
                continue;
            }
            let matched = match cfg.mode.as_str() {
                "nearest" => e.hostile,
                "auto" | "guard" => {
                    if cfg.targets.is_empty() {
                        e.hostile
                    } else {
                        cfg.targets.iter().any(|t| {
                            let norm = t.trim().strip_prefix("minecraft:").unwrap_or(t.trim());
                            norm.eq_ignore_ascii_case(e.name)
                        })
                    }
                }
                "whitelist" => cfg.targets.iter().any(|t| {
                    let norm = t.trim().strip_prefix("minecraft:").unwrap_or(t.trim());
                    norm.eq_ignore_ascii_case(e.name)
                }),
                "all" => e.name != "item" && e.name != "experience_orb" && e.name != "player",
                _ => false,
            };
            if !matched {
                continue;
            }
            let dsq = (e.x - px).powi(2) + (e.y - py).powi(2) + (e.z - pz).powi(2);
            if dsq.is_finite() && dsq <= max_sq {
                if best.as_ref().map(|(b, _)| dsq < *b).unwrap_or(true) {
                    best = Some((dsq, e.clone()));
                }
            }
        }
        best.map(|(_, e)| e)
    }

    pub fn nearby_json(&self, px: f64, py: f64, pz: f64, range: f64) -> Vec<Value> {
        let clamped_range = if range.is_finite() { range.clamp(0.5, 128.0) } else { 16.0 };
        let max_sq = clamped_range * clamped_range;
        let mut list: Vec<(f64, Value)> = self
            .entities
            .values()
            .filter_map(|e| {
                let dsq = (e.x - px).powi(2) + (e.y - py).powi(2) + (e.z - pz).powi(2);
                if dsq.is_finite() && dsq <= max_sq {
                    Some((
                        dsq,
                        json!({
                            "id": e.id,
                            "type_id": e.type_id,
                            "name": e.name,
                            "hostile": e.hostile,
                            "distance": (dsq.sqrt() * 100.0).round() / 100.0,
                            "x": (e.x * 100.0).round() / 100.0,
                            "y": (e.y * 100.0).round() / 100.0,
                            "z": (e.z * 100.0).round() / 100.0,
                        }),
                    ))
                } else {
                    None
                }
            })
            .collect();
        list.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
        list.into_iter().take(64).map(|(_, v)| v).collect()
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CombatConfig {
    pub mode: String, // "off" | "auto" | "guard" | "nearest" | "whitelist" | "all"
    pub range: f64,
    pub scan_radius: f64,
    pub attack_radius: f64,
    pub interval_ms: u64,
    pub interval_tick: Option<u64>,
    pub interval_mode: String,
    pub targets: Vec<String>,
    pub guard_pos: Option<(f64, f64, f64)>,
    pub guard_radius: f64,
    pub move_to_target: bool,
    pub anti_afk: bool,
    pub stop_durability: f64,
    pub attacks_total: u64,
    pub last_target_id: Option<i32>,
    pub last_target_name: Option<String>,
}

impl CombatConfig {
    pub fn is_valid_mode(mode: &str) -> bool {
        matches!(mode, "off" | "auto" | "guard" | "nearest" | "whitelist" | "all")
    }

    pub fn effective_interval_ms(&self) -> u64 {
        if let Some(ticks) = self.interval_tick {
            (ticks.max(1) * 50).clamp(100, 10_000)
        } else {
            self.interval_ms.clamp(100, 10_000)
        }
    }

    pub fn status_json(&self, entity_count: usize) -> Value {
        let active = self.mode != "off";
        json!({
            "success": true,
            "active_mode": if active { Value::String(self.mode.clone()) } else { Value::Null },
            "mode": self.mode,
            "config": if active {
                json!({
                    "mode": self.mode,
                    "range": self.range,
                    "scan_radius": self.scan_radius,
                    "attack_radius": self.attack_radius,
                    "interval_ms": self.effective_interval_ms(),
                    "interval_tick": self.interval_tick,
                    "interval_mode": self.interval_mode,
                    "target_types": self.targets,
                    "targets": self.targets,
                    "guard_pos": self.guard_pos.map(|(x, y, z)| json!({"x": x, "y": y, "z": z})),
                    "guard_radius": self.guard_radius,
                    "move_to_target": self.move_to_target,
                    "anti_afk": self.anti_afk,
                    "stop_durability": self.stop_durability,
                })
            } else {
                Value::Null
            },
            "attacks_total": self.attacks_total,
            "last_target_id": self.last_target_id,
            "last_target_name": self.last_target_name,
            "entity_count": entity_count,
            "tracked_entities": entity_count,
        })
    }
}

impl Default for CombatConfig {
    fn default() -> Self {
        Self {
            mode: "off".to_string(),
            range: 4.5,
            scan_radius: 8.0,
            attack_radius: 4.5,
            interval_ms: 650,
            interval_tick: None,
            interval_mode: "auto".to_string(),
            targets: Vec::new(),
            guard_pos: None,
            guard_radius: 8.0,
            move_to_target: false,
            anti_afk: true,
            stop_durability: 0.1,
            attacks_total: 0,
            last_target_id: None,
            last_target_name: None,
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct InvSlot {
    pub slot: i16,
    pub item_id: i32,
    pub name: String,
    pub count: i32,
    pub has_components: bool,
}

#[derive(Default)]
pub struct InventoryState {
    pub held_slot: u8,
    pub state_id: i32,
    pub slots: HashMap<i16, InvSlot>,
    pub component_partial: bool,
    /// 是否已收到过一次 window_id=0 的完整背包内容（`PLAY_WINDOW_ITEMS`）。
    /// 追随功能的"空手"判断必须等它为 true，避免把尚未同步的背包误判为空。
    pub synced: bool,
}

enum ParsedSlot {
    Empty,
    Clean(InvSlot),
    WithComponents(InvSlot),
    Truncated,
}

impl InventoryState {
    pub fn clear(&mut self) {
        self.slots.clear();
        self.state_id = 0;
        self.component_partial = false;
        self.synced = false;
    }

    pub fn on_held_item(&mut self, payload: &[u8]) {
        let mut c = 0usize;
        if let Ok(slot) = read_varint(payload, &mut c) {
            if (0..=8).contains(&slot) {
                self.held_slot = slot as u8;
            }
        }
    }

    pub fn on_set_slot(&mut self, payload: &[u8]) {
        let mut c = 0usize;
        let Ok(window_id) = read_varint(payload, &mut c) else { return };
        if window_id != 0 {
            return;
        }
        let Ok(state_id) = read_varint(payload, &mut c) else { return };
        let Ok(slot) = read_i16(payload, &mut c) else { return };
        self.state_id = state_id;
        // 单槽包末尾没有下一个槽位，即使带自定义组件也能准确记录 item_id/count，避免残留旧物品！
        match parse_slot_header(payload, &mut c, slot) {
            ParsedSlot::Empty => {
                self.slots.remove(&slot);
            }
            ParsedSlot::Clean(it) => {
                self.slots.insert(slot, it);
            }
            ParsedSlot::WithComponents(it) => {
                self.slots.insert(slot, it);
                self.component_partial = true;
            }
            ParsedSlot::Truncated => {
                self.component_partial = true;
            }
        }
    }

    pub fn on_window_items(&mut self, payload: &[u8]) {
        let mut c = 0usize;
        let Ok(window_id) = read_varint(payload, &mut c) else { return };
        if window_id != 0 {
            return;
        }
        let Ok(state_id) = read_varint(payload, &mut c) else { return };
        let Ok(count) = read_varint(payload, &mut c) else { return };
        self.state_id = state_id;
        self.component_partial = false;
        let mut parsed = HashMap::new();
        for idx in 0..count.max(0).min(128) {
            match parse_slot_header(payload, &mut c, idx as i16) {
                ParsedSlot::Empty => {}
                ParsedSlot::Clean(it) => {
                    parsed.insert(idx as i16, it);
                }
                ParsedSlot::WithComponents(it) => {
                    // 先记录本槽真实物品名和数量，再安全停止扫尾，防止跨过未知长度组件读偏后续槽位
                    parsed.insert(idx as i16, it);
                    self.component_partial = true;
                    break;
                }
                ParsedSlot::Truncated => {
                    self.component_partial = true;
                    break;
                }
            }
        }
        self.slots = parsed;
        self.synced = true;
    }

    pub fn aggregated_items(&self) -> Vec<Value> {
        let mut agg: HashMap<&str, i32> = HashMap::new();
        for it in self.slots.values() {
            *agg.entry(it.name.as_str()).or_insert(0) += it.count;
        }
        let mut out: Vec<Value> = agg
            .into_iter()
            .map(|(item, count)| json!({ "item": item, "count": count }))
            .collect();
        out.sort_by(|a, b| a["item"].as_str().cmp(&b["item"].as_str()));
        out
    }

    pub fn count_item(&self, item_name_raw: &str) -> i32 {
        let want = item_name_raw.trim().strip_prefix("minecraft:").unwrap_or(item_name_raw.trim());
        self.slots
            .values()
            .filter(|s| s.name.strip_prefix("minecraft:").unwrap_or(&s.name).eq_ignore_ascii_case(want))
            .map(|s| s.count.max(0))
            .sum()
    }

    /// 返回指定物品所在的所有背包槽位（优先主背包 9..=35，再快捷栏 36..=44，不含副手）。
    pub fn find_slots_by_item(&self, item_name_raw: &str) -> Vec<(i16, i32)> {
        let want = item_name_raw.trim().strip_prefix("minecraft:").unwrap_or(item_name_raw.trim());
        let mut out: Vec<(i16, i32)> = self
            .slots
            .values()
            .filter(|s| {
                (9..=44).contains(&s.slot)
                    && s.count > 0
                    && s.name.strip_prefix("minecraft:").unwrap_or(&s.name).eq_ignore_ascii_case(want)
            })
            .map(|s| (s.slot, s.count))
            .collect();
        out.sort_by_key(|(slot, _)| *slot);
        out
    }

    pub fn held_item_name(&self) -> Option<&str> {
        self.slots
            .get(&(36 + self.held_slot as i16))
            .map(|s| s.name.as_str())
    }

    pub fn offhand_item(&self) -> Option<&InvSlot> {
        self.slots.get(&45).filter(|s| s.count > 0)
    }

    /// 在背包（优先快捷栏 36..=44，再主背包 9..=35）中挑选可用于搭桥/填水的普通实心非下落方块。
    pub fn find_solid_building_block(&self) -> Option<(i16, String)> {
        let is_good = |name: &str| -> bool {
            let n = name.strip_prefix("minecraft:").unwrap_or(name);
            matches!(
                n,
                "cobblestone"
                    | "stone"
                    | "cobbled_deepslate"
                    | "deepslate"
                    | "dirt"
                    | "netherrack"
                    | "obsidian"
                    | "andesite"
                    | "diorite"
                    | "granite"
                    | "tuff"
                    | "oak_planks"
                    | "spruce_planks"
                    | "birch_planks"
                    | "jungle_planks"
                    | "acacia_planks"
                    | "dark_oak_planks"
                    | "mangrove_planks"
                    | "cherry_planks"
                    | "bamboo_planks"
                    | "crimson_planks"
                    | "warped_planks"
                    | "white_wool"
                    | "glass"
                    | "smooth_stone"
                    | "stone_bricks"
            )
        };
        let mut hotbar = self
            .slots
            .values()
            .filter(|s| (36..=44).contains(&s.slot) && s.count > 0 && is_good(&s.name))
            .map(|s| (s.slot, s.name.clone()))
            .collect::<Vec<_>>();
        hotbar.sort_by_key(|(s, _)| *s);
        if let Some(first) = hotbar.into_iter().next() {
            return Some(first);
        }
        let mut main = self
            .slots
            .values()
            .filter(|s| (9..=35).contains(&s.slot) && s.count > 0 && is_good(&s.name))
            .map(|s| (s.slot, s.name.clone()))
            .collect::<Vec<_>>();
        main.sort_by_key(|(s, _)| *s);
        main.into_iter().next()
    }

    pub fn to_json(&self) -> Value {
        let mut slot_list: Vec<&InvSlot> = self.slots.values().collect();
        slot_list.sort_by_key(|s| s.slot);
        let main_slots: Vec<&InvSlot> = slot_list
            .iter()
            .copied()
            .filter(|s| (9..=35).contains(&s.slot))
            .collect();
        let hotbar_slots: Vec<&InvSlot> = slot_list
            .iter()
            .copied()
            .filter(|s| (36..=44).contains(&s.slot))
            .collect();
        let armor_slots: Vec<&InvSlot> = slot_list
            .iter()
            .copied()
            .filter(|s| (5..=8).contains(&s.slot))
            .collect();
        let used_slots = main_slots.len() + hotbar_slots.len();
        let free_slots = 36usize.saturating_sub(used_slots);
        json!({
            "success": true,
            "held_slot": self.held_slot,
            "state_id": self.state_id,
            "component_partial": self.component_partial,
            "used_slots": used_slots,
            "free_slots": free_slots,
            "slots": slot_list,
            "main_slots": main_slots,
            "hotbar_slots": hotbar_slots,
            "armor_slots": armor_slots,
            "offhand": self.slots.get(&45),
            "items": self.aggregated_items(),
        })
    }
}

/// 独立维护当前打开的外部容器/交易窗口（window_id != 0），供仓库扫描降级与补货搬运使用。
#[derive(Default, Clone)]
pub struct OpenWindowState {
    pub window_id: Option<i32>,
    pub window_type: i32,
    pub title: String,
    pub state_id: i32,
    pub total_slots: usize,
    pub slots: HashMap<i16, InvSlot>,
    pub items_ready: bool,
    pub component_partial: bool,
    pub block_name: String,
    pub block_pos: Option<(i32, i32, i32)>,
}

impl OpenWindowState {
    pub fn clear(&mut self) {
        self.window_id = None;
        self.window_type = -1;
        self.title.clear();
        self.state_id = 0;
        self.total_slots = 0;
        self.slots.clear();
        self.items_ready = false;
        self.component_partial = false;
        self.block_name.clear();
        self.block_pos = None;
    }

    pub fn on_open_window(&mut self, payload: &[u8]) -> Option<i32> {
        let mut c = 0usize;
        let Ok(wid) = read_varint(payload, &mut c) else { return None };
        let wtype = read_varint(payload, &mut c).unwrap_or(-1);
        let title = parse_anonymous_nbt_text(payload, &mut c).unwrap_or_default();
        self.window_id = Some(wid);
        self.window_type = wtype;
        self.title = title;
        self.slots.clear();
        self.total_slots = 0;
        self.items_ready = false;
        self.component_partial = false;
        Some(wid)
    }

    pub fn on_close_window(&mut self, wid: i32) {
        if self.window_id == Some(wid) {
            self.clear();
        }
    }

    pub fn on_window_items(&mut self, payload: &[u8]) -> bool {
        let mut c = 0usize;
        let Ok(wid) = read_varint(payload, &mut c) else { return false };
        if wid == 0 || self.window_id != Some(wid) {
            return false;
        }
        let Ok(state_id) = read_varint(payload, &mut c) else { return false };
        let Ok(count) = read_varint(payload, &mut c) else { return false };
        self.state_id = state_id;
        let capped = count.max(0).min(256) as usize;
        self.total_slots = capped;
        self.component_partial = false;
        let mut parsed = HashMap::new();
        for idx in 0..capped {
            match parse_slot_header(payload, &mut c, idx as i16) {
                ParsedSlot::Empty => {}
                ParsedSlot::Clean(it) => {
                    parsed.insert(idx as i16, it);
                }
                ParsedSlot::WithComponents(it) => {
                    parsed.insert(idx as i16, it);
                    self.component_partial = true;
                    break;
                }
                ParsedSlot::Truncated => {
                    self.component_partial = true;
                    break;
                }
            }
        }
        self.slots = parsed;
        self.items_ready = true;
        true
    }

    pub fn on_set_slot(&mut self, payload: &[u8]) -> bool {
        let mut c = 0usize;
        let Ok(wid) = read_varint(payload, &mut c) else { return false };
        if wid == 0 || self.window_id != Some(wid) {
            return false;
        }
        let Ok(state_id) = read_varint(payload, &mut c) else { return false };
        let Ok(slot) = read_i16(payload, &mut c) else { return false };
        self.state_id = state_id;
        if slot >= 0 && (slot as usize) + 1 > self.total_slots {
            self.total_slots = (slot as usize) + 1;
        }
        match parse_slot_header(payload, &mut c, slot) {
            ParsedSlot::Empty => {
                self.slots.remove(&slot);
            }
            ParsedSlot::Clean(it) => {
                self.slots.insert(slot, it);
            }
            ParsedSlot::WithComponents(it) => {
                self.slots.insert(slot, it);
                self.component_partial = true;
            }
            ParsedSlot::Truncated => {
                self.component_partial = true;
            }
        }
        true
    }

    /// 区分外部容器槽位与尾部 36 个玩家背包槽位。
    pub fn container_slot_count(&self) -> usize {
        if self.total_slots >= 36 {
            self.total_slots - 36
        } else {
            self.total_slots
        }
    }

    /// 在容器区间 `[0, container_slot_count)` 内查找指定物品槽位。
    pub fn find_container_slots(&self, item_name_raw: &str) -> Vec<(i16, i32)> {
        let want = item_name_raw.trim().strip_prefix("minecraft:").unwrap_or(item_name_raw.trim());
        let lim = self.container_slot_count() as i16;
        let mut out: Vec<(i16, i32)> = self
            .slots
            .values()
            .filter(|s| {
                s.slot >= 0
                    && s.slot < lim
                    && s.count > 0
                    && s.name.strip_prefix("minecraft:").unwrap_or(&s.name).eq_ignore_ascii_case(want)
            })
            .map(|s| (s.slot, s.count))
            .collect();
        out.sort_by_key(|(slot, _)| *slot);
        out
    }

    /// 在窗口附带的玩家背包区间 `[container_slot_count, total_slots)` 内查找指定物品槽位。
    pub fn find_player_slots_in_window(&self, item_name_raw: &str) -> Vec<(i16, i32)> {
        let want = item_name_raw.trim().strip_prefix("minecraft:").unwrap_or(item_name_raw.trim());
        let start = self.container_slot_count() as i16;
        let end = self.total_slots as i16;
        let mut out: Vec<(i16, i32)> = self
            .slots
            .values()
            .filter(|s| {
                s.slot >= start
                    && s.slot < end
                    && s.count > 0
                    && s.name.strip_prefix("minecraft:").unwrap_or(&s.name).eq_ignore_ascii_case(want)
            })
            .map(|s| (s.slot, s.count))
            .collect();
        out.sort_by_key(|(slot, _)| *slot);
        out
    }

    /// 容器物品快照（严格对齐 Python `warehouse_scanner.py` 与 `mcc_bot.py` 字段）。
    pub fn container_items_json(&self) -> Vec<Value> {
        let lim = self.container_slot_count() as i16;
        let mut items: Vec<&InvSlot> = self
            .slots
            .values()
            .filter(|s| s.slot >= 0 && s.slot < lim && s.count > 0)
            .collect();
        items.sort_by_key(|s| s.slot);
        items
            .into_iter()
            .map(|s| {
                json!({
                    "slot": s.slot,
                    "item_id": s.name,
                    "name": s.name,
                    "display_name": s.name,
                    "count": s.count,
                    "has_components": s.has_components,
                })
            })
            .collect()
    }

    pub fn snapshot_json(&self, player_inv: &InventoryState) -> Value {
        let cid = self.window_id.map(|w| w.to_string()).unwrap_or_default();
        let items = self.container_items_json();
        json!({
            "success": self.window_id.is_some(),
            "container_id": cid,
            "window_id": self.window_id,
            "window_type": self.window_type,
            "title": self.title,
            "block_name": self.block_name,
            "slot_count": self.container_slot_count(),
            "total_slots": self.total_slots,
            "state_id": self.state_id,
            "items_ready": self.items_ready,
            "component_partial": self.component_partial,
            "items": items,
            "inventory": player_inv.to_json(),
        })
    }
}

/// 读取 MC 26.3 `Slot` 头部，区分空槽 / 无组件 / 带自定义组件 / 截断。
fn parse_slot_header(buf: &[u8], cursor: &mut usize, slot: i16) -> ParsedSlot {
    let Ok(count) = read_varint(buf, cursor) else { return ParsedSlot::Truncated };
    if count <= 0 {
        return ParsedSlot::Empty;
    }
    let Ok(item_id) = read_varint(buf, cursor) else { return ParsedSlot::Truncated };
    let Ok(added) = read_varint(buf, cursor) else { return ParsedSlot::Truncated };
    let Ok(removed) = read_varint(buf, cursor) else { return ParsedSlot::Truncated };
    let name = item_name(item_id).unwrap_or("unknown").to_string();
    let has_components = added != 0 || removed != 0;
    let item = InvSlot {
        slot,
        item_id,
        name,
        count,
        has_components,
    };
    if has_components {
        ParsedSlot::WithComponents(item)
    } else {
        ParsedSlot::Clean(item)
    }
}

/// AI 冰船竞速状态机（完整支持 `iceboat_load_plan` / `start` / `stop` / `status` / `unload`）。
#[derive(Debug, Clone, Default)]
pub struct IceboatRaceState {
    pub plan_loaded: bool,
    pub plan_name: String,
    pub waypoints: Vec<(f64, f64, f64)>,
    pub running: bool,
    pub mode: String,
    pub laps_target: u32,
    pub lap_current: u32,
    pub waypoint_idx: usize,
    pub wait_for_gate: bool,
    pub auto_mount: bool,
    pub mount_radius: f64,
    pub status_text: String,
}

impl IceboatRaceState {
    pub fn load_plan(&mut self, plan: &Value) -> Result<usize, String> {
        let name = plan
            .get("name")
            .and_then(Value::as_str)
            .unwrap_or("iceboat-plan")
            .to_string();
        let raw_pts = plan
            .get("waypoints")
            .or_else(|| plan.get("points"))
            .or_else(|| plan.get("path"))
            .and_then(Value::as_array)
            .ok_or_else(|| "plan 缺少 waypoints/points/path 数组".to_string())?;
        let mut pts = Vec::with_capacity(raw_pts.len());
        for p in raw_pts {
            if let (Some(x), Some(z)) = (
                p.get("x").and_then(Value::as_f64),
                p.get("z").and_then(Value::as_f64),
            ) {
                let y = p.get("y").and_then(Value::as_f64).unwrap_or(64.0);
                pts.push((x, y, z));
            } else if let Some(arr) = p.as_array() {
                if arr.len() >= 3 {
                    if let (Some(x), Some(y), Some(z)) = (arr[0].as_f64(), arr[1].as_f64(), arr[2].as_f64()) {
                        pts.push((x, y, z));
                    }
                } else if arr.len() == 2 {
                    if let (Some(x), Some(z)) = (arr[0].as_f64(), arr[1].as_f64()) {
                        pts.push((x, 64.0, z));
                    }
                }
            }
        }
        if pts.is_empty() {
            return Err("航线 waypoints 不能为空".to_string());
        }
        self.plan_name = name;
        self.waypoints = pts;
        self.plan_loaded = true;
        self.running = false;
        self.lap_current = 0;
        self.waypoint_idx = 0;
        self.status_text = "loaded".to_string();
        Ok(self.waypoints.len())
    }

    pub fn start(&mut self, laps: u32, wait_for_gate: bool, mode: String, auto_mount: bool, mount_radius: f64) -> Result<(), String> {
        if !self.plan_loaded || self.waypoints.is_empty() {
            return Err("请先调用 iceboat_load_plan 加载航线计划".to_string());
        }
        self.laps_target = laps.max(1);
        self.lap_current = 1;
        self.waypoint_idx = 0;
        self.wait_for_gate = wait_for_gate;
        self.mode = mode;
        self.auto_mount = auto_mount;
        self.mount_radius = mount_radius.clamp(1.0, 16.0);
        self.running = true;
        self.status_text = "running".to_string();
        Ok(())
    }

    pub fn stop(&mut self) {
        self.running = false;
        self.status_text = if self.plan_loaded { "stopped" } else { "idle" }.to_string();
    }

    pub fn unload(&mut self) {
        *self = Self::default();
        self.status_text = "idle".to_string();
    }

    /// 每次 action_tick 推进航点检查，返回当前应驶向的目标点 `(x, y, z)`（已完成则返回 None）。
    pub fn next_waypoint(&mut self, px: f64, pz: f64) -> Option<(f64, f64, f64)> {
        if !self.running || self.waypoints.is_empty() {
            return None;
        }
        let wp = self.waypoints[self.waypoint_idx];
        let dist_sq = (wp.0 - px).powi(2) + (wp.2 - pz).powi(2);
        if dist_sq <= 6.25 {
            self.waypoint_idx += 1;
            if self.waypoint_idx >= self.waypoints.len() {
                if self.lap_current >= self.laps_target {
                    self.running = false;
                    self.status_text = "completed".to_string();
                    return None;
                }
                self.lap_current += 1;
                self.waypoint_idx = 0;
            }
        }
        Some(self.waypoints[self.waypoint_idx])
    }

    pub fn status_json(&self) -> Value {
        json!({
            "success": true,
            "plan_loaded": self.plan_loaded,
            "plan_name": self.plan_name,
            "waypoint_count": self.waypoints.len(),
            "running": self.running,
            "status": if self.status_text.is_empty() { "idle" } else { &self.status_text },
            "mode": self.mode,
            "laps_target": self.laps_target,
            "lap_current": self.lap_current,
            "waypoint_index": self.waypoint_idx,
            "wait_for_gate": self.wait_for_gate,
            "auto_mount": self.auto_mount,
            "mount_radius": self.mount_radius,
        })
    }
}

/// 挂机插件热控配置（支持运行期 WS 动态切换与调参，无需重启 Bot）。
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AfkPluginsState {
    pub auto_afk: bool,
    pub auto_afkfarm: bool,
    pub auto_afk_super: bool,
    pub auto_respawn: bool,
    pub afk_delay_ms: u64,
    pub confirm_delay_ms: u64,
}

pub fn write_attack_packet(entity_id: i32) -> Vec<u8> {
    let mut p = Vec::with_capacity(5);
    write_varint(entity_id, &mut p);
    p
}

pub fn write_held_item_packet(slot: u8) -> Vec<u8> {
    (slot.min(8) as i16).to_be_bytes().to_vec()
}

pub fn write_block_dig_action(status: i32) -> Vec<u8> {
    let mut p = Vec::with_capacity(14);
    write_varint(status, &mut p); // 3=drop_all, 4=drop_one, 6=swap_offhand
    p.extend_from_slice(&0i64.to_be_bytes()); // location (0,0,0)
    p.push(0); // face
    write_varint(0, &mut p); // sequence
    p
}

pub fn write_window_click_basic(
    window_id: i32,
    state_id: i32,
    slot: i16,
    button: i8,
    mode: i32,
) -> Vec<u8> {
    let mut p = Vec::with_capacity(24);
    write_varint(window_id, &mut p);
    write_varint(state_id, &mut p);
    p.extend_from_slice(&slot.to_be_bytes());
    p.push(button as u8);
    write_varint(mode, &mut p);
    write_varint(0, &mut p); // changedSlots = []
    p.push(0); // cursorItem Option<HashedSlot> = None
    p
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_entity_spawn_move_pick_hostile_and_skip_self() {
        let mut t = EntityTracker::default();
        let mut p = Vec::new();
        write_varint(99, &mut p);
        p.extend_from_slice(&[0u8; 16]);
        write_varint(154, &mut p); // zombie
        p.extend_from_slice(&2.0f64.to_be_bytes());
        p.extend_from_slice(&64.0f64.to_be_bytes());
        p.extend_from_slice(&1.0f64.to_be_bytes());
        t.on_spawn(&p);
        let cfg = CombatConfig {
            mode: "nearest".into(),
            range: 5.0,
            ..Default::default()
        };
        assert!(t.pick_target(Some(99), 0.0, 64.0, 0.0, &cfg).is_none());
        let target = t
            .pick_target(Some(1), 0.0, 64.0, 0.0, &cfg)
            .expect("should pick zombie");
        assert_eq!(target.id, 99);
        assert_eq!(target.name, "zombie");
        assert!(target.hostile);
    }

    #[test]
    fn test_entity_sync_position_kind1_reads_ticks() {
        let mut t = EntityTracker::default();
        t.entities.insert(
            7,
            TrackedEntity {
                id: 7,
                type_id: 154,
                name: "zombie",
                hostile: true,
                x: 0.0,
                y: 0.0,
                z: 0.0,
                uuid: None,
            },
        );
        let mut p = Vec::new();
        write_varint(7, &mut p);
        write_varint(1, &mut p); // kind = path
        write_varint(2, &mut p); // 2 points
        // point 1
        p.extend_from_slice(&1.0f64.to_be_bytes());
        p.extend_from_slice(&2.0f64.to_be_bytes());
        p.extend_from_slice(&3.0f64.to_be_bytes());
        write_varint(5, &mut p); // ticks 1
        // point 2
        p.extend_from_slice(&10.0f64.to_be_bytes());
        p.extend_from_slice(&64.0f64.to_be_bytes());
        p.extend_from_slice(&(-5.0f64).to_be_bytes());
        write_varint(10, &mut p); // ticks 2
        t.on_sync_position(&p);
        let e = t.entities.get(&7).unwrap();
        assert_eq!((e.x, e.y, e.z), (10.0, 64.0, -5.0));
    }

    #[test]
    fn test_inventory_set_slot_with_components_replaces_old() {
        let mut inv = InventoryState::default();
        // 先放入无组件物品
        let mut p1 = Vec::new();
        write_varint(0, &mut p1);
        write_varint(1, &mut p1);
        p1.extend_from_slice(&36i16.to_be_bytes());
        write_varint(16, &mut p1);
        write_varint(1, &mut p1); // stone
        write_varint(0, &mut p1);
        write_varint(0, &mut p1);
        inv.on_set_slot(&p1);
        assert_eq!(inv.slots.get(&36).unwrap().count, 16);
        assert!(!inv.component_partial);

        // 用带组件的物品覆盖同一槽位，不应保留旧 stone 数据
        let mut p2 = Vec::new();
        write_varint(0, &mut p2);
        write_varint(2, &mut p2);
        p2.extend_from_slice(&36i16.to_be_bytes());
        write_varint(1, &mut p2);
        write_varint(2, &mut p2); // granite (or other id)
        write_varint(1, &mut p2); // added = 1
        write_varint(0, &mut p2); // removed = 0
        inv.on_set_slot(&p2);
        let slot = inv.slots.get(&36).unwrap();
        assert_eq!(slot.item_id, 2);
        assert_eq!(slot.count, 1);
        assert!(slot.has_components);
        assert!(inv.component_partial);
    }

    #[test]
    fn test_combat_mode_validation() {
        assert!(CombatConfig::is_valid_mode("off"));
        assert!(CombatConfig::is_valid_mode("nearest"));
        assert!(CombatConfig::is_valid_mode("whitelist"));
        assert!(CombatConfig::is_valid_mode("all"));
        assert!(!CombatConfig::is_valid_mode("invalid"));
    }
}
