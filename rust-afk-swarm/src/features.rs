//! 极简实体追踪、自动攻击、背包管理与挂机插件热控模块。

use std::collections::{HashMap, HashSet};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::mc_data_263::{entity_info, item_name};
use crate::nbt_text::parse_anonymous_nbt_text;
use crate::varint::{read_f64, read_i16, read_u32, read_uuid, read_varint, write_varint};

/// 实体追踪上限（防高密度主城内存膨胀；每实体仅存约 48 字节）。
const MAX_TRACKED_ENTITIES: usize = 512;

/// 判断实体名是否为可乘坐的船 / 竹筏（含箱船与箱筏）。
pub fn is_boat_entity_name(name: &str) -> bool {
    let n = name.strip_prefix("minecraft:").unwrap_or(name);
    n.ends_with("_boat") || n.ends_with("_raft") || n == "boat" || n == "raft"
}

/// 判断实体名是否为运输船 / 箱筏（原版仅 1 个乘客座位）。
pub fn is_chest_boat_name(name: &str) -> bool {
    let n = name.strip_prefix("minecraft:").unwrap_or(name);
    n.ends_with("_chest_boat") || n.ends_with("_chest_raft")
}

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
    /// 载具实体 ID -> 当前乘客实体 ID 列表（来自 `PLAY_SET_PASSENGERS`）。
    pub passengers: HashMap<i32, Vec<i32>>,
}

impl EntityTracker {
    pub fn clear(&mut self) {
        self.entities.clear();
        self.passengers.clear();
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
                // 玩家实体优先保留（追随玩家功能依赖目标实体持续存在）：先驱逐非敌对非玩家，其次任意非玩家
                if let Some(evict) = self
                    .entities
                    .iter()
                    .find(|(_, e)| !e.hostile && e.name != "player")
                    .or_else(|| self.entities.iter().find(|(_, e)| e.name != "player"))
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

    pub fn on_destroy(&mut self, payload: &[u8]) -> Vec<i32> {
        let mut removed = Vec::new();
        let mut c = 0usize;
        let Ok(cnt) = read_varint(payload, &mut c) else {
            return removed;
        };
        if cnt <= 0 {
            return removed;
        }
        for _ in 0..cnt.min(4096) {
            let Ok(id) = read_varint(payload, &mut c) else { break };
            self.entities.remove(&id);
            self.passengers.remove(&id);
            removed.push(id);
        }
        if !removed.is_empty() && !self.passengers.is_empty() {
            self.passengers.retain(|_, list| {
                list.retain(|pid| !removed.contains(pid));
                !list.is_empty()
            });
        }
        removed
    }

    /// 记录 `PLAY_SET_PASSENGERS` (0x6d) 上报的载具乘客列表（空列表立即删除，避免内存堆积）。
    pub fn set_vehicle_passengers(&mut self, vehicle_id: i32, passenger_ids: Vec<i32>) {
        if passenger_ids.is_empty() {
            self.passengers.remove(&vehicle_id);
            return;
        }
        if self.passengers.len() >= MAX_TRACKED_ENTITIES && !self.passengers.contains_key(&vehicle_id) {
            return;
        }
        self.passengers.insert(vehicle_id, passenger_ids);
    }

    /// 获取指定载具当前已知乘客数。
    pub fn passenger_count(&self, vehicle_id: i32) -> usize {
        self.passengers.get(&vehicle_id).map(|v| v.len()).unwrap_or(0)
    }

    /// 扫描附近船/竹筏实体（按距离升序），附带座位占用与自身乘坐标记。
    pub fn scan_nearby_boats(
        &self,
        px: f64,
        py: f64,
        pz: f64,
        radius: f64,
        self_entity_id: Option<i32>,
    ) -> Vec<Value> {
        let clamped_range = if radius.is_finite() {
            radius.clamp(1.0, 32.0)
        } else {
            8.0
        };
        let max_sq = clamped_range * clamped_range;
        let mut list: Vec<(f64, Value)> = self
            .entities
            .values()
            .filter(|e| is_boat_entity_name(e.name))
            .filter_map(|e| {
                let dsq = (e.x - px).powi(2) + (e.y - py).powi(2) + (e.z - pz).powi(2);
                if !dsq.is_finite() || dsq > max_sq {
                    return None;
                }
                let is_chest = is_chest_boat_name(e.name);
                let max_seats = if is_chest { 1usize } else { 2usize };
                let plist = self.passengers.get(&e.id);
                let pcount = plist.map(|v| v.len()).unwrap_or(0);
                let self_riding = self_entity_id
                    .map(|sid| plist.map(|v| v.contains(&sid)).unwrap_or(false))
                    .unwrap_or(false);
                Some((
                    dsq,
                    json!({
                        "id": e.id,
                        "name": e.name,
                        "is_chest_boat": is_chest,
                        "distance": (dsq.sqrt() * 100.0).round() / 100.0,
                        "x": (e.x * 100.0).round() / 100.0,
                        "y": (e.y * 100.0).round() / 100.0,
                        "z": (e.z * 100.0).round() / 100.0,
                        "passenger_count": pcount,
                        "max_seats": max_seats,
                        "is_full": pcount >= max_seats,
                        "self_riding": self_riding,
                    }),
                ))
            })
            .collect();
        list.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
        list.into_iter().take(32).map(|(_, v)| v).collect()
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
    /// 因 `PLAY_WINDOW_ITEMS` 在带自定义组件槽位处提前中断而未能解析内容的槽位集合。
    /// 这些槽位在收到单槽 `PLAY_SET_SLOT` 更新前属于"未知状态"，不能当成空槽！
    pub unknown_slots: HashSet<i16>,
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
        self.unknown_slots.clear();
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
                self.unknown_slots.remove(&slot);
            }
            ParsedSlot::Clean(it) => {
                self.slots.insert(slot, it);
                self.unknown_slots.remove(&slot);
            }
            ParsedSlot::WithComponents(it) => {
                self.slots.insert(slot, it);
                self.unknown_slots.remove(&slot);
                self.component_partial = true;
            }
            ParsedSlot::Truncated => {
                self.component_partial = true;
                self.unknown_slots.insert(slot);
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
        self.unknown_slots.clear();
        let mut parsed = HashMap::new();
        let capped = count.max(0).min(128);
        for idx in 0..capped {
            match parse_slot_header(payload, &mut c, idx as i16) {
                ParsedSlot::Empty => {}
                ParsedSlot::Clean(it) => {
                    parsed.insert(idx as i16, it);
                }
                ParsedSlot::WithComponents(it) => {
                    // 先记录本槽真实物品名和数量，再把后续未能解码的槽位标为未知，防止把未知槽误判为空手！
                    parsed.insert(idx as i16, it);
                    self.component_partial = true;
                    for unk in (idx + 1)..capped {
                        self.unknown_slots.insert(unk as i16);
                    }
                    break;
                }
                ParsedSlot::Truncated => {
                    self.component_partial = true;
                    for unk in idx..capped {
                        self.unknown_slots.insert(unk as i16);
                    }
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

    #[inline]
    pub fn is_slot_unknown(&self, slot: i16) -> bool {
        self.unknown_slots.contains(&slot)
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
    fn test_window_items_component_marks_following_slots_unknown_and_set_slot_clears() {
        let mut inv = InventoryState::default();
        let mut p = Vec::new();
        write_varint(0, &mut p); // window_id
        write_varint(1, &mut p); // state_id
        write_varint(46, &mut p); // 0..45
        for idx in 0..=36 {
            write_varint(0, &mut p); // empty
            let _ = idx;
        }
        // slot 37: 带组件的物品（模拟 leather_helmet）
        write_varint(1, &mut p); // count
        write_varint(100, &mut p); // item_id
        write_varint(1, &mut p); // added components
        write_varint(0, &mut p); // removed components
        inv.on_window_items(&p);
        assert!(inv.synced);
        assert!(inv.component_partial);
        assert!(!inv.is_slot_unknown(36));
        assert!(!inv.is_slot_unknown(37));
        assert!(inv.is_slot_unknown(38));
        assert!(inv.is_slot_unknown(40));
        assert!(inv.is_slot_unknown(45));

        // 服务端后续单槽包同步 slot 40 为空 -> 仅清除 40 的未知标记
        let mut s40 = Vec::new();
        write_varint(0, &mut s40);
        write_varint(2, &mut s40);
        s40.extend_from_slice(&40i16.to_be_bytes());
        write_varint(0, &mut s40); // empty
        inv.on_set_slot(&s40);
        assert!(!inv.is_slot_unknown(40));
        assert!(inv.is_slot_unknown(38));
        assert!(inv.is_slot_unknown(41));
    }

    #[test]
    fn test_combat_mode_validation() {
        assert!(CombatConfig::is_valid_mode("off"));
        assert!(CombatConfig::is_valid_mode("nearest"));
        assert!(CombatConfig::is_valid_mode("whitelist"));
        assert!(CombatConfig::is_valid_mode("all"));
        assert!(!CombatConfig::is_valid_mode("invalid"));
    }

    #[test]
    fn test_boat_detection_passengers_and_scan() {
        assert!(is_boat_entity_name("oak_boat"));
        assert!(is_boat_entity_name("minecraft:spruce_chest_boat"));
        assert!(is_boat_entity_name("bamboo_raft"));
        assert!(is_boat_entity_name("bamboo_chest_raft"));
        assert!(!is_boat_entity_name("minecart"));
        assert!(!is_boat_entity_name("villager"));
        assert!(is_chest_boat_name("oak_chest_boat"));
        assert!(is_chest_boat_name("bamboo_chest_raft"));
        assert!(!is_chest_boat_name("oak_boat"));

        let mut t = EntityTracker::default();
        // entity 10: oak_boat at (2, 64, 0) - 2 passengers (full)
        t.entities.insert(
            10,
            TrackedEntity {
                id: 10,
                type_id: 90,
                name: "oak_boat",
                hostile: false,
                x: 2.0,
                y: 64.0,
                z: 0.0,
                uuid: None,
            },
        );
        // entity 11: bamboo_chest_raft at (4, 64, 0) - empty
        t.entities.insert(
            11,
            TrackedEntity {
                id: 11,
                type_id: 8,
                name: "bamboo_chest_raft",
                hostile: false,
                x: 4.0,
                y: 64.0,
                z: 0.0,
                uuid: None,
            },
        );
        // entity 12: villager at (1, 64, 0) - ignored
        t.entities.insert(
            12,
            TrackedEntity {
                id: 12,
                type_id: 145,
                name: "villager",
                hostile: false,
                x: 1.0,
                y: 64.0,
                z: 0.0,
                uuid: None,
            },
        );
        t.set_vehicle_passengers(10, vec![99, 100]);
        let boats = t.scan_nearby_boats(0.0, 64.0, 0.0, 8.0, Some(99));
        assert_eq!(boats.len(), 2);
        assert_eq!(boats[0]["id"], 10);
        assert_eq!(boats[0]["is_full"], true);
        assert_eq!(boats[0]["max_seats"], 2);
        assert_eq!(boats[0]["self_riding"], true);
        assert_eq!(boats[1]["id"], 11);
        assert_eq!(boats[1]["is_chest_boat"], true);
        assert_eq!(boats[1]["max_seats"], 1);
        assert_eq!(boats[1]["is_full"], false);
        assert_eq!(boats[1]["self_riding"], false);

        // 销毁乘客 99 后应自动从载具乘客列表移除
        let mut destroy = Vec::new();
        write_varint(1, &mut destroy);
        write_varint(99, &mut destroy);
        t.on_destroy(&destroy);
        assert_eq!(t.passenger_count(10), 1);

        // 销毁船 10 后应清理其乘客记录
        let mut destroy_boat = Vec::new();
        write_varint(1, &mut destroy_boat);
        write_varint(10, &mut destroy_boat);
        t.on_destroy(&destroy_boat);
        assert_eq!(t.passenger_count(10), 0);
        assert_eq!(t.scan_nearby_boats(0.0, 64.0, 0.0, 8.0, None).len(), 1);
    }
}
