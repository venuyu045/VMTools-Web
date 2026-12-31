//! 自动追随指定玩家并尝试"坐到目标头上"的协议状态机。
//!
//! 设计要点（对应需求里的每个动作与边界）：
//! 1. 玩家名解析：`PLAYER_INFO` 维护 UUID→玩家名映射；`SPAWN_ENTITY` 的 `objectUUID` 把实体与 UUID 关联，
//!    因此能找到目标玩家当前实体 id，大小写不敏感匹配；
//! 2. 目标位置：优先使用客户端可见的目标实体实时坐标；目标在追踪范围外时，支持由外部
//!    （如 BlueMap 在线玩家位置）通过 `follow_player_update` 喂坐标；再退化为短暂保留的最后已知坐标；
//! 3. 寻路：用现有 A*（`find_path`）周期性重算，目标移动超过 1 格或路径走完后重算；
//!    目标在已加载区块之外时使用 A* 返回的 partial 路径向目标方向前进，走到新加载区块后再重算；
//! 4. 到达 <= stop_distance（默认 2 格）：先把主手切到空快捷栏（快捷栏全满则尝试把主手物品
//!    移到主背包空槽，背包也满则明确报 no_empty_slot 而不擅自丢物品），再面向目标发送
//!    `USE_ENTITY(hand=0)` 右键；
//! 5. 上车确认：服务端 `SET_PASSENGERS` 包更新 `villager_trade.in_vehicle/vehicle_id`（本模块复用该
//!    通用载具字段），当载具 id 等于目标实体 id 时视为已坐上目标；骑乘期间强制取消自主寻路/移动；
//! 6. 蹲下掉落：目标蹲下会让服务端清空其乘客列表，`SET_PASSENGERS` 把 `in_vehicle` 置 false，
//!    下一 tick 检测到"曾经骑目标、现在不在目标上"后计数并立即重新进入寻路/右键循环。

use std::collections::{HashMap, HashSet};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tokio::sync::broadcast;

use crate::blocks_ops::{
    compute_look_yaw_pitch, encode_look, encode_player_input, movement_flags, ControlState,
};
use crate::bot::Position;
use crate::features::{
    write_held_item_packet, write_window_click_basic, EntityTracker, InventoryState, TrackedEntity,
};
use crate::nbt_text::skip_anonymous_nbt;
use crate::pathfinder::{find_path, PathConfig, PathGoal, PathStep};
use crate::protocol::{pkt, McStream};
use crate::varint::{
    read_bool, read_string, read_u8, read_uuid, read_varint, sanitize_outbound_text, write_string,
};
use crate::villager_trade::{encode_use_entity_interact, VillagerTradeStateMachine};
use crate::world::WorldState;

/// 默认进入右键交互的距离（需求指定：两格之内）。
pub const DEFAULT_STOP_DISTANCE: f64 = 2.0;
/// 两次右键尝试的最小间隔，避免每 tick 狂发 use_entity 触发反作弊或刷屏。
pub const DEFAULT_INTERACT_INTERVAL_MS: u64 = 650;
/// 默认重算路径间隔（目标移动或路径走完后至少隔这么久才再跑一次 A*）。
pub const DEFAULT_REPLAN_INTERVAL_MS: u64 = 750;
/// 默认启用「目标不在视野时用 /tpask 请求传送到目标」。
pub const DEFAULT_USE_TPASK: bool = true;
/// 两次 /tpask 请求的最小间隔，避免刷屏或触发服务器指令冷却。
pub const DEFAULT_TPASK_INTERVAL_MS: u64 = 6000;
/// 外部坐标（BlueMap 等）的有效期；BlueMap 在线玩家约 5s 刷新一次，15s 足够容忍偶发延迟。
pub const EXTERNAL_POS_TTL_MS: u64 = 15_000;
/// 目标实体消失后，最后已知坐标继续用于赶路的最长时间。
pub const LAST_TARGET_POS_TTL_MS: u64 = 15_000;
/// 在线玩家名映射上限，防恶意/异常服务端塞爆内存。
const MAX_PLAYER_LIST_ENTRIES: usize = 4096;
/// 单次 A* 的迭代上限与墙钟超时：follow 是周期任务，必须限制在单线程 Tokio 上阻塞的时间。
const FOLLOW_PATH_MAX_ITERATIONS: usize = 6000;
const FOLLOW_PATH_TIMEOUT_MS: u64 = 150;

fn default_stop_distance() -> f64 {
    DEFAULT_STOP_DISTANCE
}
fn default_interact_interval_ms() -> u64 {
    DEFAULT_INTERACT_INTERVAL_MS
}
fn default_replan_interval_ms() -> u64 {
    DEFAULT_REPLAN_INTERVAL_MS
}
fn default_use_tpask() -> bool {
    DEFAULT_USE_TPASK
}
fn default_tpask_interval_ms() -> u64 {
    DEFAULT_TPASK_INTERVAL_MS
}

/// 可跨重连保留的追随配置。
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FollowSettings {
    #[serde(default)]
    pub enabled: bool,
    #[serde(default)]
    pub player: String,
    #[serde(default = "default_stop_distance")]
    pub stop_distance: f64,
    #[serde(default = "default_interact_interval_ms")]
    pub interact_interval_ms: u64,
    #[serde(default = "default_replan_interval_ms")]
    pub replan_interval_ms: u64,
    /// 目标不在 Bot 实体视野（拿不到实时实体）时，是否定期发送 `/tpask <玩家>` 请求传送过去。
    #[serde(default = "default_use_tpask")]
    pub use_tpask: bool,
    /// 两次 `/tpask` 请求的最小间隔（毫秒），防止刷指令。
    #[serde(default = "default_tpask_interval_ms")]
    pub tpask_interval_ms: u64,
}

impl Default for FollowSettings {
    fn default() -> Self {
        Self {
            enabled: false,
            player: String::new(),
            stop_distance: DEFAULT_STOP_DISTANCE,
            interact_interval_ms: DEFAULT_INTERACT_INTERVAL_MS,
            replan_interval_ms: DEFAULT_REPLAN_INTERVAL_MS,
            use_tpask: DEFAULT_USE_TPASK,
            tpask_interval_ms: DEFAULT_TPASK_INTERVAL_MS,
        }
    }
}

impl FollowSettings {
    /// 从 BotConfig 的可选 `follow_player` 字段初始化（启动即自动追随）。
    pub fn from_player_config(raw: &str) -> Self {
        let mut s = Self::default();
        let name = raw.trim();
        if !name.is_empty() {
            if s.start(name, None, None, None).is_ok() {
                // start 已置 enabled=true
            } else {
                s.enabled = false;
                s.player.clear();
            }
        }
        s
    }

    /// 校验并开启追随。参数为 None 时保留原值。
    pub fn start(
        &mut self,
        player: &str,
        distance: Option<f64>,
        interact_interval_ms: Option<u64>,
        replan_interval_ms: Option<u64>,
    ) -> Result<(), String> {
        let p = player.trim();
        if p.is_empty() {
            return Err("player 不能为空".to_string());
        }
        if p.chars().count() > 32 {
            return Err("player 过长（最多 32 字符）".to_string());
        }
        if p.chars().any(|c| c.is_whitespace() || c.is_control()) {
            return Err("player 不能包含空白或控制字符".to_string());
        }
        if let Some(d) = distance {
            if !d.is_finite() {
                return Err("distance 必须是有限数字".to_string());
            }
            self.stop_distance = d.clamp(1.0, 6.0);
        }
        if let Some(v) = interact_interval_ms {
            self.interact_interval_ms = v.clamp(200, 5000);
        }
        if let Some(v) = replan_interval_ms {
            self.replan_interval_ms = v.clamp(250, 10_000);
        }
        self.player = p.to_string();
        self.enabled = true;
        Ok(())
    }

    pub fn stop(&mut self) {
        self.enabled = false;
    }

    /// 配置 `/tpask` 行为（None 保持原值）。
    pub fn configure_tpask(&mut self, enabled: Option<bool>, interval_ms: Option<u64>) {
        if let Some(v) = enabled {
            self.use_tpask = v;
        }
        if let Some(v) = interval_ms {
            self.tpask_interval_ms = v.clamp(1000, 120_000);
        }
    }
}

/// 在线玩家 UUID→名字注册表。
#[derive(Default)]
pub struct PlayerRegistry {
    /// 保留全部见过的 UUID→名字（玩家下线后仍可识别短暂残留的实体，防 vanish/重连时序误判）。
    names: HashMap<[u8; 16], String>,
    /// 当前在线（在 TAB 玩家列表中）的 UUID 集合。
    online: HashSet<[u8; 16]>,
}

fn skip_bytes(buf: &[u8], c: &mut usize, n: usize) -> Result<(), ()> {
    let rest = buf.len().saturating_sub(*c);
    if rest < n {
        return Err(());
    }
    *c += n;
    Ok(())
}

fn skip_string(buf: &[u8], c: &mut usize) -> Result<(), ()> {
    let len = read_varint(buf, c).map_err(|_| ())?;
    if len < 0 {
        return Err(());
    }
    skip_bytes(buf, c, len as usize)
}

fn skip_len_prefixed(buf: &[u8], c: &mut usize) -> Result<(), ()> {
    skip_string(buf, c)
}

impl PlayerRegistry {
    pub fn clear(&mut self) {
        self.names.clear();
        self.online.clear();
    }

    /// 解析 MC 26.3 `packet_player_info` (0x47)。返回本次新增/更新名字的条数。
    ///
    /// 位顺序（与 protocol.json 的字段顺序一致）：
    /// add_player(0x01) → initialize_chat(0x02) → update_game_mode(0x04)
    /// → update_listed(0x08) → update_latency(0x10) → update_display_name(0x20)
    /// → listPriority(0x80) → showHat(0x40)。
    pub fn on_player_info(&mut self, payload: &[u8]) -> usize {
        let mut c = 0usize;
        let Ok(action) = read_u8(payload, &mut c) else {
            return 0;
        };
        let Ok(count) = read_varint(payload, &mut c) else {
            return 0;
        };
        if count <= 0 {
            return 0;
        }
        let count = (count as usize).min(MAX_PLAYER_LIST_ENTRIES);
        let mut added = 0usize;
        for _ in 0..count {
            let Ok(uuid) = read_uuid(payload, &mut c) else {
                break;
            };
            let mut name: Option<String> = None;
            if action & 0x01 != 0 {
                let Ok(n) = read_string(payload, &mut c) else {
                    break;
                };
                let Ok(props) = read_varint(payload, &mut c) else {
                    break;
                };
                if props < 0 || props as usize > 512 {
                    break;
                }
                let mut ok = true;
                for _ in 0..props {
                    if skip_string(payload, &mut c).is_err()
                        || skip_string(payload, &mut c).is_err()
                    {
                        ok = false;
                        break;
                    }
                    let Ok(has_sig) = read_bool(payload, &mut c) else {
                        ok = false;
                        break;
                    };
                    if has_sig && skip_string(payload, &mut c).is_err() {
                        ok = false;
                        break;
                    }
                }
                if !ok {
                    break;
                }
                let trimmed = n.trim();
                if !trimmed.is_empty() {
                    name = Some(trimmed.to_string());
                }
            }
            if action & 0x02 != 0 {
                let Ok(has_chat) = read_bool(payload, &mut c) else {
                    break;
                };
                if has_chat {
                    if skip_bytes(payload, &mut c, 16 + 8).is_err()
                        || skip_len_prefixed(payload, &mut c).is_err()
                        || skip_len_prefixed(payload, &mut c).is_err()
                    {
                        break;
                    }
                }
            }
            if action & 0x04 != 0 && read_varint(payload, &mut c).is_err() {
                break;
            }
            if action & 0x08 != 0 && read_varint(payload, &mut c).is_err() {
                break;
            }
            if action & 0x10 != 0 && read_varint(payload, &mut c).is_err() {
                break;
            }
            if action & 0x20 != 0 {
                let Ok(has_display) = read_bool(payload, &mut c) else {
                    break;
                };
                if has_display && skip_anonymous_nbt(payload, &mut c).is_err() {
                    break;
                }
            }
            // 字段顺序：listPriority(0x80) 在 showHat(0x40) 之前
            if action & 0x80 != 0 && read_varint(payload, &mut c).is_err() {
                break;
            }
            if action & 0x40 != 0 && read_bool(payload, &mut c).is_err() {
                break;
            }
            if action & 0x01 != 0 {
                self.online.insert(uuid);
                if let Some(n) = name {
                    if self.names.len() < MAX_PLAYER_LIST_ENTRIES || self.names.contains_key(&uuid)
                    {
                        self.names.insert(uuid, n);
                        added += 1;
                    }
                }
            }
        }
        added
    }

    /// 解析 MC 26.3 `packet_player_remove` (0x46)，返回被移出在线列表的玩家名。
    pub fn on_player_remove(&mut self, payload: &[u8]) -> Vec<String> {
        let mut removed = Vec::new();
        let mut c = 0usize;
        let Ok(count) = read_varint(payload, &mut c) else {
            return removed;
        };
        if count <= 0 {
            return removed;
        }
        for _ in 0..(count as usize).min(MAX_PLAYER_LIST_ENTRIES) {
            let Ok(uuid) = read_uuid(payload, &mut c) else {
                break;
            };
            self.online.remove(&uuid);
            if let Some(n) = self.names.get(&uuid) {
                removed.push(n.clone());
            }
        }
        removed
    }

    pub fn name_of(&self, uuid: &[u8; 16]) -> Option<&str> {
        self.names.get(uuid).map(|s| s.as_str())
    }

    pub fn is_online_name(&self, name: &str) -> bool {
        let want = name.trim();
        if want.is_empty() {
            return false;
        }
        self.online
            .iter()
            .filter_map(|u| self.names.get(u))
            .any(|n| n.eq_ignore_ascii_case(want))
    }

    /// 当前在线玩家名（按字典序，供状态 RPC/UI 选择目标）。
    pub fn online_names(&self) -> Vec<String> {
        let mut out: Vec<String> = self
            .online
            .iter()
            .filter_map(|u| self.names.get(u).cloned())
            .collect();
        out.sort_by(|a, b| a.to_ascii_lowercase().cmp(&b.to_ascii_lowercase()));
        out.truncate(256);
        out
    }
}

/// 外部（BlueMap）喂来的目标坐标。
#[derive(Debug, Clone)]
pub struct ExternalTargetPos {
    pub player: String,
    pub x: f64,
    pub y: f64,
    pub z: f64,
    pub dimension: Option<String>,
    pub received_at: Instant,
}

/// 单次连接生命周期内的追随运行态（重连/重生时按需重置）。
#[derive(Debug)]
pub struct FollowRuntime {
    pub external: Option<ExternalTargetPos>,
    pub target_entity_id: Option<i32>,
    pub last_target_pos: Option<(f64, f64, f64)>,
    pub last_target_pos_at: Option<Instant>,
    pub last_resolved_pos: Option<(f64, f64, f64)>,
    pub last_target_source: String,
    pub last_bot_pos: Option<(f64, f64, f64)>,
    pub last_distance: Option<f64>,
    pub state: String,
    pub last_error: Option<String>,
    pub was_riding_target: bool,
    pub riding_target_id: Option<i32>,
    pub riding_vehicle_id: Option<i32>,
    pub riding_since: Option<Instant>,
    pub dismounted_at: Option<Instant>,
    pub last_interact_at: Option<Instant>,
    pub last_hand_action_at: Option<Instant>,
    pub last_tpask_at: Option<Instant>,
    pub last_replan_at: Option<Instant>,
    pub last_path_goal: Option<(i32, i32, i32)>,
    pub last_dimension: Option<String>,
    pub interact_attempts: u64,
    pub mount_count: u64,
    pub dismount_count: u64,
    pub path_replans: u64,
    pub tpask_attempts: u64,
    /// 低内存档位（启动时未解码区块）开启追随后，需要立即重连以让世界区块从登录起被接收。
    pub reconnect_requested: bool,
}

impl Default for FollowRuntime {
    fn default() -> Self {
        Self {
            external: None,
            target_entity_id: None,
            last_target_pos: None,
            last_target_pos_at: None,
            last_resolved_pos: None,
            last_target_source: "none".to_string(),
            last_bot_pos: None,
            last_distance: None,
            state: "idle".to_string(),
            last_error: None,
            was_riding_target: false,
            riding_target_id: None,
            riding_vehicle_id: None,
            riding_since: None,
            dismounted_at: None,
            last_interact_at: None,
            last_hand_action_at: None,
            last_tpask_at: None,
            last_replan_at: None,
            last_path_goal: None,
            last_dimension: None,
            interact_attempts: 0,
            mount_count: 0,
            dismount_count: 0,
            path_replans: 0,
            tpask_attempts: 0,
            reconnect_requested: false,
        }
    }
}

impl FollowRuntime {
    pub fn reset_all(&mut self) {
        *self = Self::default();
    }

    /// 重生时清掉目标实体与骑乘运行态，保留计数和配置。
    pub fn on_respawn(&mut self) {
        self.target_entity_id = None;
        self.last_target_pos = None;
        self.last_target_pos_at = None;
        self.last_resolved_pos = None;
        self.last_target_source = "none".to_string();
        self.last_distance = None;
        self.was_riding_target = false;
        self.riding_target_id = None;
        self.riding_vehicle_id = None;
        self.riding_since = None;
        self.last_replan_at = None;
        self.last_path_goal = None;
        self.last_tpask_at = None;
        self.last_dimension = None;
        self.reconnect_requested = false;
        self.state = "respawned".to_string();
        self.last_error = None;
    }

    /// 目标从玩家列表移除时清掉可能过期的位置与外部坐标；实体若仍在下一 tick 会自动重新识别。
    pub fn on_target_removed(&mut self) {
        self.target_entity_id = None;
        self.last_target_pos = None;
        self.last_target_pos_at = None;
        self.last_resolved_pos = None;
        self.last_distance = None;
        self.external = None;
        self.last_replan_at = None;
        self.last_path_goal = None;
        self.last_tpask_at = None;
        self.state = "target_offline".to_string();
        self.last_error = Some("目标玩家已离开服务器/在线列表".to_string());
    }

    pub fn reset_route(&mut self) {
        self.last_replan_at = None;
        self.last_path_goal = None;
        self.last_target_pos = None;
        self.last_target_pos_at = None;
        self.last_resolved_pos = None;
        self.last_distance = None;
        self.last_dimension = None;
    }
}

/// 归一化世界/维度名，兼容 BlueMap world 与 MC 注册表维度 id。
pub fn normalize_dimension(raw: &str) -> String {
    let t = raw.trim().to_ascii_lowercase();
    match t.as_str() {
        "world" | "overworld" | "minecraft:overworld" => "minecraft:overworld".to_string(),
        "world_nether" | "nether" | "the_nether" | "minecraft:the_nether" => {
            "minecraft:the_nether".to_string()
        }
        "world_the_end" | "end" | "the_end" | "minecraft:the_end" => {
            "minecraft:the_end".to_string()
        }
        _ => t,
    }
}

/// 在已追踪实体里按玩家名找目标实体（大小写不敏感，排除 bot 自己）。
pub fn find_player_entity(
    entities: &EntityTracker,
    registry: &PlayerRegistry,
    player: &str,
    self_entity_id: Option<i32>,
) -> Option<TrackedEntity> {
    let want = player.trim();
    if want.is_empty() {
        return None;
    }
    let mut best: Option<TrackedEntity> = None;
    for e in entities.entities.values() {
        if Some(e.id) == self_entity_id {
            continue;
        }
        let Some(uuid) = e.uuid else {
            continue;
        };
        let Some(name) = registry.name_of(&uuid) else {
            continue;
        };
        if name.eq_ignore_ascii_case(want)
            && best.as_ref().map(|b| e.id < b.id).unwrap_or(true)
        {
            best = Some(e.clone());
        }
    }
    best
}

/// 附近玩家（含名字）列表，供状态 RPC 展示/UI 选择。
pub fn nearby_players_json(
    entities: &EntityTracker,
    registry: &PlayerRegistry,
    self_entity_id: Option<i32>,
    origin: Option<(f64, f64, f64)>,
    max_dist: f64,
) -> Vec<Value> {
    let Some((ox, oy, oz)) = origin else {
        return Vec::new();
    };
    let max_sq = max_dist.max(1.0) * max_dist.max(1.0);
    let mut list: Vec<(f64, Value)> = entities
        .entities
        .values()
        .filter_map(|e| {
            if Some(e.id) == self_entity_id {
                return None;
            }
            let uuid = e.uuid?;
            let name = registry.name_of(&uuid)?;
            let dsq = (e.x - ox).powi(2) + (e.y - oy).powi(2) + (e.z - oz).powi(2);
            if !dsq.is_finite() || dsq > max_sq {
                return None;
            }
            Some((
                dsq,
                json!({
                    "name": name,
                    "entity_id": e.id,
                    "distance": round2(dsq.sqrt()),
                    "x": round2(e.x),
                    "y": round2(e.y),
                    "z": round2(e.z),
                }),
            ))
        })
        .collect();
    list.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
    list.into_iter().take(32).map(|(_, v)| v).collect()
}

fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

/// 空手方案：检查是否需要/如何把主手变空。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EmptyHandPlan {
    AlreadyEmpty,
    SwitchHotbar(u8),
    MoveHeldToMain(i16),
    NotSynced,
    NoEmptySlot,
}

/// 依据已同步的背包状态决定如何让主手为空；不会擅自丢物品。
pub fn plan_empty_hand(inv: &InventoryState) -> EmptyHandPlan {
    if !inv.synced {
        return EmptyHandPlan::NotSynced;
    }
    let held_slot = 36i16 + inv.held_slot.min(8) as i16;
    let held_occupied = inv
        .slots
        .get(&held_slot)
        .map(|s| s.count > 0)
        .unwrap_or(false);
    if !held_occupied {
        return EmptyHandPlan::AlreadyEmpty;
    }
    for idx in 0..=8u8 {
        let slot = 36i16 + idx as i16;
        if slot == held_slot {
            continue;
        }
        let occupied = inv.slots.get(&slot).map(|s| s.count > 0).unwrap_or(false);
        if !occupied {
            return EmptyHandPlan::SwitchHotbar(idx);
        }
    }
    for slot in 9..=35i16 {
        let occupied = inv.slots.get(&slot).map(|s| s.count > 0).unwrap_or(false);
        if !occupied {
            return EmptyHandPlan::MoveHeldToMain(held_slot);
        }
    }
    EmptyHandPlan::NoEmptySlot
}

/// 生成完整状态 JSON（在线可追踪目标时用）。
#[allow(clippy::too_many_arguments)]
pub fn build_status_json(
    settings: &FollowSettings,
    rt: &FollowRuntime,
    self_name: &str,
    dimension: &str,
    world_enabled: bool,
    registry: &PlayerRegistry,
    entities: &EntityTracker,
    self_entity_id: Option<i32>,
    now: Instant,
) -> Value {
    let target_position = rt
        .last_resolved_pos
        .map(|(x, y, z)| json!({ "x": round2(x), "y": round2(y), "z": round2(z) }));
    let distance = rt.last_distance.map(round2);
    let external_age_ms = rt
        .external
        .as_ref()
        .map(|e| now.saturating_duration_since(e.received_at).as_millis() as u64);
    let riding_for_ms = rt
        .riding_since
        .map(|t| now.saturating_duration_since(t).as_millis() as u64);
    let last_interact_age_ms = rt
        .last_interact_at
        .map(|t| now.saturating_duration_since(t).as_millis() as u64);
    let last_tpask_age_ms = rt
        .last_tpask_at
        .map(|t| now.saturating_duration_since(t).as_millis() as u64);
    json!({
        "success": true,
        "enabled": settings.enabled,
        "active": settings.enabled,
        "player": settings.player,
        "state": rt.state,
        "riding_target": rt.was_riding_target,
        "riding_vehicle_id": rt.riding_vehicle_id,
        "riding_for_ms": riding_for_ms,
        "target_entity_id": rt.target_entity_id,
        "target_source": rt.last_target_source,
        "target_position": target_position,
        "distance": distance,
        "stop_distance": settings.stop_distance,
        "interact_interval_ms": settings.interact_interval_ms,
        "replan_interval_ms": settings.replan_interval_ms,
        "use_tpask": settings.use_tpask,
        "tpask_interval_ms": settings.tpask_interval_ms,
        "tpask_attempts": rt.tpask_attempts,
        "last_tpask_age_ms": last_tpask_age_ms,
        "world_enabled": world_enabled,
        "dimension": dimension,
        "self_name": self_name,
        "interact_attempts": rt.interact_attempts,
        "mount_count": rt.mount_count,
        "dismount_count": rt.dismount_count,
        "path_replans": rt.path_replans,
        "last_error": rt.last_error,
        "external_age_ms": external_age_ms,
        "last_interact_age_ms": last_interact_age_ms,
        "online_players": registry.online_names(),
        "nearby_players": nearby_players_json(entities, registry, self_entity_id, rt.last_bot_pos, 64.0),
    })
}

/// 离线/重连等待期间的状态 JSON（无世界/实体数据）。
pub fn offline_status_json(settings: &FollowSettings) -> Value {
    json!({
        "success": true,
        "enabled": settings.enabled,
        "active": settings.enabled,
        "player": settings.player,
        "state": if settings.enabled { "reconnecting" } else { "idle" },
        "stop_distance": settings.stop_distance,
        "interact_interval_ms": settings.interact_interval_ms,
        "replan_interval_ms": settings.replan_interval_ms,
        "use_tpask": settings.use_tpask,
        "tpask_interval_ms": settings.tpask_interval_ms,
        "tpask_attempts": 0,
        "last_tpask_age_ms": Value::Null,
        "riding_target": false,
        "target_entity_id": Value::Null,
        "target_position": Value::Null,
        "distance": Value::Null,
        "last_error": Value::Null,
        "online_players": Vec::<String>::new(),
        "nearby_players": Vec::<Value>::new(),
    })
}

/// 校验并写入外部目标坐标；返回 `true` 表示维度与当前 bot 一致（坐标会立刻用于寻路）。
pub fn apply_external_update(
    settings: &FollowSettings,
    rt: &mut FollowRuntime,
    player: Option<&str>,
    x: f64,
    y: f64,
    z: f64,
    dimension: Option<String>,
    current_dimension: &str,
    now: Instant,
) -> Result<bool, String> {
    if !settings.enabled {
        return Err("尚未开启追随，请先调用 follow_player_start".to_string());
    }
    if !(x.is_finite() && y.is_finite() && z.is_finite()) {
        return Err("x/y/z 必须是有限数字".to_string());
    }
    if let Some(p) = player {
        let p = p.trim();
        if !p.is_empty() && !p.eq_ignore_ascii_case(&settings.player) {
            return Err(format!(
                "player '{p}' 与当前追随目标 '{}' 不一致",
                settings.player
            ));
        }
    }
    let dimension = dimension.filter(|d| !d.trim().is_empty());
    let matches = dimension
        .as_deref()
        .map(|d| normalize_dimension(d) == normalize_dimension(current_dimension))
        .unwrap_or(true);
    rt.external = Some(ExternalTargetPos {
        player: settings.player.clone(),
        x,
        y,
        z,
        dimension,
        received_at: now,
    });
    Ok(matches)
}

/// 离线/重连等待期间收到 RPC 时的处理：只响应 follow_*，其它方法返回 None 走原有断开语义。
pub fn handle_offline_rpc(
    method: &str,
    params: &Value,
    settings: &mut FollowSettings,
) -> Option<Result<Value, String>> {
    let pstr = |key: &str| params.get(key).and_then(Value::as_str).unwrap_or("");
    match method {
        "follow_player_start" | "follow_start" => {
            let player = [pstr("player"), pstr("name"), pstr("target")]
                .into_iter()
                .map(str::trim)
                .find(|s| !s.is_empty())
                .unwrap_or("");
            let distance = params
                .get("distance")
                .or_else(|| params.get("range"))
                .and_then(Value::as_f64);
            let interact = params
                .get("interact_interval_ms")
                .and_then(Value::as_u64);
            let replan = params.get("replan_interval_ms").and_then(Value::as_u64);
            if let Err(e) = settings.start(player, distance, interact, replan) {
                return Some(Err(e));
            }
            let tpask = params
                .get("tpask")
                .or_else(|| params.get("use_tpask"))
                .and_then(Value::as_bool);
            let tpask_interval = params.get("tpask_interval_ms").and_then(Value::as_u64);
            settings.configure_tpask(tpask, tpask_interval);
            Some(Ok(offline_status_json(settings)))
        }
        "follow_player_stop" | "follow_stop" => {
            settings.stop();
            Some(Ok(offline_status_json(settings)))
        }
        "follow_player_status" | "follow_status" => Some(Ok(offline_status_json(settings))),
        "follow_player_update" | "follow_update" => {
            Some(Err("bot disconnected or reconnecting".to_string()))
        }
        _ => None,
    }
}

fn emit_follow_event(
    ws_tx: &broadcast::Sender<String>,
    bot_id: &str,
    event: &str,
    data: Value,
) {
    let msg = json!({
        "type": "event",
        "event": event,
        "bot_id": bot_id,
        "data": data,
    });
    let _ = ws_tx.send(msg.to_string());
}

async fn stop_movement(
    stream: &mut McStream,
    controls: &mut ControlState,
    active_path: &mut Option<(Vec<PathStep>, usize)>,
) -> Result<(), String> {
    *active_path = None;
    let was = controls.forward || controls.backward || controls.left || controls.right;
    controls.forward = false;
    controls.backward = false;
    controls.left = false;
    controls.right = false;
    if was {
        stream
            .send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags()))
            .await
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}

/// 目标不在实体视野时，按间隔向目标发送 `/tpask <玩家>` 请求传送过去。
///
/// 只在 `PLAYER_INFO` 在线列表里能看到目标时发送，避免对离线/拼错的玩家名刷无效指令；
/// 发送频率受 `tpask_interval_ms` 限制（默认 6s 一次），防止刷屏或撞服务器指令冷却。
async fn maybe_send_tpask(
    stream: &mut McStream,
    settings: &FollowSettings,
    rt: &mut FollowRuntime,
    registry: &PlayerRegistry,
    now: Instant,
) -> Result<bool, String> {
    if !settings.use_tpask || !registry.is_online_name(&settings.player) {
        return Ok(false);
    }
    let interval = Duration::from_millis(settings.tpask_interval_ms.max(1000));
    if rt
        .last_tpask_at
        .map(|t| now.saturating_duration_since(t) < interval)
        .unwrap_or(false)
    {
        return Ok(false);
    }
    let raw = format!("tpask {}", settings.player);
    let clean = sanitize_outbound_text(&raw, 256);
    let clean = clean.trim().trim_start_matches('/');
    if clean.is_empty() {
        return Ok(false);
    }
    let mut payload = Vec::with_capacity(clean.len() + 8);
    write_string(clean, &mut payload);
    stream
        .send_packet(pkt::PLAY_CHAT_COMMAND, &payload)
        .await
        .map_err(|e| e.to_string())?;
    rt.last_tpask_at = Some(now);
    rt.tpask_attempts += 1;
    Ok(true)
}

/// 跟随主循环：每个 follow_tick（约 100ms）推进一次。
///
/// 注意：函数内所有 `await` 都是短包发送；A* 使用 150ms 上限的同步调用以保护单线程调度器。
#[allow(clippy::too_many_arguments)]
pub async fn follow_tick_step(
    bot_id: &str,
    self_name: &str,
    dimension: &str,
    settings: &FollowSettings,
    rt: &mut FollowRuntime,
    registry: &PlayerRegistry,
    entities: &EntityTracker,
    world: &WorldState,
    inventory: &mut InventoryState,
    villager_trade: &VillagerTradeStateMachine,
    pos: &mut Position,
    yaw: &mut f32,
    pitch: &mut f32,
    controls: &mut ControlState,
    active_path: &mut Option<(Vec<PathStep>, usize)>,
    stream: &mut McStream,
    self_entity_id: Option<i32>,
    ws_tx: &broadcast::Sender<String>,
    now: Instant,
) -> Result<(), String> {
    if !settings.enabled {
        return Ok(());
    }
    let _ = self_name;
    rt.last_bot_pos = Some((pos.x, pos.y, pos.z));

    // 0) 维度变化：旧位置/旧路径全部作废
    let dim_now = normalize_dimension(dimension);
    if rt.last_dimension.as_deref() != Some(dim_now.as_str()) {
        if rt.last_dimension.is_some() {
            rt.target_entity_id = None;
            rt.last_target_pos = None;
            rt.last_target_pos_at = None;
            rt.last_resolved_pos = None;
            rt.last_distance = None;
            rt.last_replan_at = None;
            rt.last_path_goal = None;
            *active_path = None;
        }
        rt.last_dimension = Some(dim_now);
    }

    // 1) 骑乘状态（SET_PASSENGERS 已写入 villager_trade.in_vehicle/vehicle_id）
    let current_vehicle = if villager_trade.in_vehicle {
        villager_trade.vehicle_id
    } else {
        None
    };
    rt.riding_vehicle_id = current_vehicle;
    if rt.riding_target_id.is_none() {
        if let (Some(v), Some(tid)) = (current_vehicle, rt.target_entity_id) {
            if v == tid {
                rt.riding_target_id = Some(v);
            }
        }
    }
    let riding_target = rt.riding_target_id.is_some() && current_vehicle == rt.riding_target_id;
    if riding_target {
        if !rt.was_riding_target {
            rt.was_riding_target = true;
            rt.riding_since = Some(now);
            rt.mount_count += 1;
            rt.dismounted_at = None;
            rt.last_error = None;
            emit_follow_event(
                ws_tx,
                bot_id,
                "follow_mounted",
                json!({ "player": settings.player, "vehicle_id": current_vehicle, "mount_count": rt.mount_count }),
            );
        }
        rt.state = "riding".to_string();
        if active_path.is_some() {
            *active_path = None;
        }
        stop_movement(stream, controls, active_path).await?;
        // 骑乘时服务端未必继续发 bot 自身位置包，这里用目标位置 + 头顶高度同步本地坐标，
        // 既保证状态/距离展示正确，也使掉落后即使还没收到传送包也能判断距离。
        if let Some(e) = find_player_entity(entities, registry, &settings.player, self_entity_id) {
            rt.target_entity_id = Some(e.id);
            rt.last_target_pos = Some((e.x, e.y, e.z));
            rt.last_target_pos_at = Some(now);
            rt.last_resolved_pos = Some((e.x, e.y, e.z));
            rt.last_target_source = "entity".to_string();
            pos.x = e.x;
            // 乘坐时客户端实际在目标头顶；这里按"掉落会回到目标脚边"记录本地坐标，
            // 这样掉落后即使服务端传送包尚未到达，也能立刻判定在两格内重新右键。
            pos.y = e.y;
            pos.z = e.z;
        } else if let Some((x, y, z)) = rt.last_resolved_pos {
            pos.x = x;
            pos.y = y;
            pos.z = z;
        }
        rt.last_bot_pos = Some((pos.x, pos.y, pos.z));
        rt.last_distance = Some(0.0);
        return Ok(());
    }
    if rt.was_riding_target {
        // 目标蹲下（或其它原因）导致乘客被清空：计数并进入重新寻路/右键流程
        rt.was_riding_target = false;
        rt.riding_target_id = None;
        rt.riding_since = None;
        rt.dismount_count += 1;
        rt.dismounted_at = Some(now);
        rt.state = "dismounted".to_string();
        rt.last_error = None;
        if active_path.is_some() {
            *active_path = None;
        }
        stop_movement(stream, controls, active_path).await?;
        emit_follow_event(
            ws_tx,
            bot_id,
            "follow_dismounted",
            json!({ "player": settings.player, "dismount_count": rt.dismount_count }),
        );
    }

    // 2) 解析目标实体与目标坐标
    let target_entity = find_player_entity(entities, registry, &settings.player, self_entity_id);
    if let Some(e) = target_entity.as_ref() {
        rt.target_entity_id = Some(e.id);
        rt.last_target_pos = Some((e.x, e.y, e.z));
        rt.last_target_pos_at = Some(now);
    } else {
        rt.target_entity_id = None;
    }
    // 目标不在实体视野（看不到玩家实体）→ 定期 /tpask 请求目标把我们传送过去
    let target_visible = target_entity.is_some();
    if !target_visible {
        let tpask_sent_this_tick =
            maybe_send_tpask(stream, settings, rt, registry, now).await?;
        if tpask_sent_this_tick {
            emit_follow_event(
                ws_tx,
                bot_id,
                "follow_tpask",
                json!({
                    "player": settings.player,
                    "tpask_attempts": rt.tpask_attempts,
                    "command": format!("tpask {}", settings.player),
                }),
            );
        }
    }

    let mut target_pos: Option<(f64, f64, f64)> = target_entity
        .as_ref()
        .map(|e| (e.x, e.y, e.z));
    let mut source = "entity";
    if target_pos.is_none() {
        source = "none";
        if let Some(ext) = rt.external.as_ref() {
            if ext.player.eq_ignore_ascii_case(&settings.player)
                && now.saturating_duration_since(ext.received_at)
                    <= Duration::from_millis(EXTERNAL_POS_TTL_MS)
            {
                let dim_ok = ext
                    .dimension
                    .as_deref()
                    .filter(|d| !d.trim().is_empty())
                    .map(|d| normalize_dimension(d) == normalize_dimension(dimension))
                    .unwrap_or(true);
                if dim_ok {
                    target_pos = Some((ext.x, ext.y, ext.z));
                    source = "external";
                    rt.last_target_pos = Some((ext.x, ext.y, ext.z));
                    rt.last_target_pos_at = Some(now);
                } else {
                    rt.last_error = Some(format!(
                        "外部坐标维度 {} 与当前维度 {} 不一致",
                        ext.dimension.as_deref().unwrap_or("?"),
                        dimension
                    ));
                }
            }
        }
        if target_pos.is_none() {
            if let (Some(p), Some(t)) = (rt.last_target_pos, rt.last_target_pos_at) {
                if now.saturating_duration_since(t) <= Duration::from_millis(LAST_TARGET_POS_TTL_MS)
                {
                    target_pos = Some(p);
                    source = "last_known";
                }
            }
        }
    }
    rt.last_target_source = source.to_string();
    rt.last_resolved_pos = target_pos;

    let Some((tx, ty, tz)) = target_pos else {
        let online = registry.is_online_name(&settings.player);
        let tpask_active = settings.use_tpask && online;
        rt.state = if tpask_active {
            "tpask_requested".to_string()
        } else if online {
            "target_out_of_range".to_string()
        } else {
            "waiting_target".to_string()
        };
        rt.last_error = Some(if tpask_active {
            format!(
                "目标不在视野，已通过 /tpask {} 请求传送（等待目标接受；每 {}ms 重试）",
                settings.player, settings.tpask_interval_ms
            )
        } else if online {
            "目标在线，但不在实体追踪范围内且没有外面坐标（可调用 follow_player_update 喂坐标）"
                .to_string()
        } else {
            "在线玩家列表中未找到目标玩家".to_string()
        });
        rt.last_distance = None;
        stop_movement(stream, controls, active_path).await?;
        rt.last_bot_pos = Some((pos.x, pos.y, pos.z));
        return Ok(());
    };

    let dist = ((pos.x - tx).powi(2) + (pos.y - ty).powi(2) + (pos.z - tz).powi(2)).sqrt();
    rt.last_distance = Some(dist);
    rt.last_bot_pos = Some((pos.x, pos.y, pos.z));

    if dist <= settings.stop_distance {
        // 3) 进入交互距离：停步 → 切空手 → 右键目标
        stop_movement(stream, controls, active_path).await?;
        let Some(tid) = rt.target_entity_id else {
            rt.state = "target_entity_missing".to_string();
            rt.last_error = Some(
                "已在目标附近（外部坐标/最后位置），但目标实体尚未进入追踪范围，等待实体生成"
                    .to_string(),
            );
            return Ok(());
        };
        match plan_empty_hand(inventory) {
            EmptyHandPlan::NotSynced => {
                rt.state = "waiting_inventory".to_string();
                rt.last_error = Some("背包内容尚未同步，暂不能确认主手是否为空".to_string());
                return Ok(());
            }
            EmptyHandPlan::SwitchHotbar(idx) => {
                let throttle_ok = rt
                    .last_hand_action_at
                    .map(|t| now.saturating_duration_since(t) >= Duration::from_millis(180))
                    .unwrap_or(true);
                if throttle_ok {
                    stream
                        .send_packet(pkt::PLAY_HELD_ITEM_SLOT_CS, &write_held_item_packet(idx))
                        .await
                        .map_err(|e| e.to_string())?;
                    // 同一条 TCP 流内顺序有保证：先切槽再 use_entity 是安全的
                    inventory.held_slot = idx;
                    rt.last_hand_action_at = Some(now);
                }
                rt.state = "switching_hand".to_string();
                rt.last_error = None;
                return Ok(());
            }
            EmptyHandPlan::MoveHeldToMain(slot) => {
                let throttle_ok = rt
                    .last_hand_action_at
                    .map(|t| now.saturating_duration_since(t) >= Duration::from_millis(250))
                    .unwrap_or(true);
                if throttle_ok {
                    // mode=1 shift-click：把主手物品快速移入主背包空槽
                    let body = write_window_click_basic(0, inventory.state_id, slot, 0, 1);
                    stream
                        .send_packet(pkt::PLAY_WINDOW_CLICK, &body)
                        .await
                        .map_err(|e| e.to_string())?;
                    rt.last_hand_action_at = Some(now);
                }
                rt.state = "clearing_hand".to_string();
                rt.last_error = None;
                return Ok(());
            }
            EmptyHandPlan::NoEmptySlot => {
                rt.state = "no_empty_slot".to_string();
                rt.last_error =
                    Some("快捷栏与主背包均已满，无法切到空手（不自动丢弃物品）".to_string());
                return Ok(());
            }
            EmptyHandPlan::AlreadyEmpty => {}
        }
        let interval = Duration::from_millis(settings.interact_interval_ms.max(150));
        if rt
            .last_interact_at
            .map(|t| now.saturating_duration_since(t) < interval)
            .unwrap_or(false)
        {
            rt.state = "in_range_waiting".to_string();
            rt.last_error = None;
            return Ok(());
        }
        if controls.sneak {
            controls.sneak = false;
            let _ = stream
                .send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags()))
                .await;
        }
        let ang = target_entity
            .as_ref()
            .map(|e| (e.x, e.y + 1.6, e.z))
            .unwrap_or((tx, ty + 1.6, tz));
        let (nyaw, npitch) = compute_look_yaw_pitch((pos.x, pos.y + 1.62, pos.z), ang);
        *yaw = nyaw;
        *pitch = npitch;
        let _ = stream
            .send_packet(
                pkt::PLAY_LOOK,
                &encode_look(nyaw, npitch, movement_flags(true, false)),
            )
            .await;
        let _ = stream.send_packet(pkt::PLAY_TICK_END, &[]).await;
        let interact = encode_use_entity_interact(tid, 0, false);
        stream
            .send_packet(pkt::PLAY_USE_ENTITY, &interact)
            .await
            .map_err(|e| e.to_string())?;
        let _ = stream.send_packet(pkt::PLAY_PUNCH, &[]).await;
        rt.last_interact_at = Some(now);
        rt.interact_attempts += 1;
        rt.state = "interacting".to_string();
        rt.last_error = None;
        return Ok(());
    }

    // 4) 距离 > stop_distance：A* 追过去（目标移动/路径走完后周期性重算）
    if !world.enabled {
        rt.state = "waiting_world".to_string();
        rt.last_error = Some("世界区块解码未启用，无法寻路（请开启 enable_world）".to_string());
        return Ok(());
    }
    if world.loaded_chunk_count() == 0 {
        rt.state = "waiting_chunks".to_string();
        rt.last_error = Some("已加载区块为 0，等待服务端发送区块".to_string());
        return Ok(());
    }
    let gx = tx.floor() as i32;
    let gy = ty.floor() as i32;
    let gz = tz.floor() as i32;
    let interval = Duration::from_millis(settings.replan_interval_ms.max(250));
    let elapsed_ok = rt
        .last_replan_at
        .map(|t| now.saturating_duration_since(t) >= interval)
        .unwrap_or(true);
    let goal_changed = match rt.last_path_goal {
        None => true,
        Some(g) => {
            (g.0 - gx).abs() > 1 || (g.1 - gy).abs() > 1 || (g.2 - gz).abs() > 1
        }
    };
    let need_replan = elapsed_ok && (active_path.is_none() || goal_changed);
    if need_replan {
        let start = (
            pos.x.floor() as i32,
            pos.y.floor() as i32,
            pos.z.floor() as i32,
        );
        // 目标终点取比交互距离略小的块距离，保证路径走完时欧氏距离 <= stop_distance
        let goal_range = ((settings.stop_distance.floor() as i32) - 1).clamp(0, 2);
        let goal = PathGoal::Near(gx, gy, gz, goal_range);
        let mut pcfg = PathConfig::default();
        pcfg.max_iterations = FOLLOW_PATH_MAX_ITERATIONS;
        pcfg.timeout_ms = FOLLOW_PATH_TIMEOUT_MS;
        let pr = find_path(world, start, &goal, &pcfg);
        rt.last_replan_at = Some(now);
        rt.path_replans += 1;
        rt.last_path_goal = Some((gx, gy, gz));
        if (pr.found || pr.partial) && !pr.steps.is_empty() {
            *active_path = Some((pr.steps, 0));
            if pr.found {
                rt.state = "pathing".to_string();
                rt.last_error = None;
            } else {
                rt.state = "pathing_partial".to_string();
                rt.last_error = Some(format!(
                    "目标较远/区块未加载，先走部分路径（{}），走到新区域后继续重算",
                    pr.reason
                ));
            }
        } else if pr.already_there {
            rt.state = "in_range_waiting".to_string();
            rt.last_error = None;
        } else {
            rt.state = "path_failed".to_string();
            rt.last_error = Some(format!("寻路失败: {}", pr.reason));
            *active_path = None;
        }
    } else if active_path.is_none() {
        rt.state = "path_waiting".to_string();
    } else if !rt.state.starts_with("pathing") {
        rt.state = "pathing".to_string();
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::features::InvSlot;
    use crate::varint::write_varint;

    fn push_str(buf: &mut Vec<u8>, s: &str) {
        write_varint(s.len() as i32, buf);
        buf.extend_from_slice(s.as_bytes());
    }

    fn push_uuid(buf: &mut Vec<u8>, a: u8) {
        buf.extend_from_slice(&[a; 16]);
    }

    fn simple_player_info(uuid: &[u8; 16], name: &str, action: u8) -> Vec<u8> {
        let mut p = Vec::new();
        p.push(action);
        write_varint(1, &mut p);
        p.extend_from_slice(uuid);
        if action & 0x01 != 0 {
            push_str(&mut p, name);
            write_varint(0, &mut p); // properties
        }
        if action & 0x02 != 0 {
            p.push(0); // no chat session
        }
        if action & 0x04 != 0 {
            write_varint(0, &mut p);
        }
        if action & 0x08 != 0 {
            write_varint(1, &mut p);
        }
        if action & 0x10 != 0 {
            write_varint(30, &mut p);
        }
        if action & 0x20 != 0 {
            p.push(0); // no display name
        }
        if action & 0x80 != 0 {
            write_varint(0, &mut p);
        }
        if action & 0x40 != 0 {
            p.push(1);
        }
        p
    }

    #[test]
    fn test_player_info_add_combined_actions_and_remove() {
        let mut reg = PlayerRegistry::default();
        let mut u = [0u8; 16];
        u[15] = 7;
        // 同时带 add/chat/gamemode/listed/latency/displayName/listPriority/showHat
        let pkt = simple_player_info(&u, "Alice", 0xFF);
        assert_eq!(reg.on_player_info(&pkt), 1);
        assert_eq!(reg.name_of(&u), Some("Alice"));
        assert!(reg.is_online_name("alice"));
        assert_eq!(reg.online_names(), vec!["Alice".to_string()]);

        // 仅 update_latency 的包不应破坏名字，也不应误读
        let pkt_lat = simple_player_info(&u, "", 0x10);
        assert_eq!(reg.on_player_info(&pkt_lat), 0);
        assert_eq!(reg.name_of(&u), Some("Alice"));

        // 移除
        let mut rm = Vec::new();
        write_varint(1, &mut rm);
        rm.extend_from_slice(&u);
        let removed = reg.on_player_remove(&rm);
        assert_eq!(removed, vec!["Alice".to_string()]);
        assert!(!reg.is_online_name("Alice"));
        // 名字缓存仍保留，短暂时序下仍能识别残留实体
        assert_eq!(reg.name_of(&u), Some("Alice"));
    }

    #[test]
    fn test_player_info_display_name_nbt_skip_keeps_next_entry_aligned() {
        let mut reg = PlayerRegistry::default();
        let mut u1 = [0u8; 16];
        u1[15] = 1;
        let mut u2 = [0u8; 16];
        u2[15] = 2;

        let mut p = Vec::new();
        p.push(0x21); // add_player + update_display_name
        write_varint(2, &mut p);
        // entry 1: name + 0 props + displayName = TAG_String("A")
        p.extend_from_slice(&u1);
        push_str(&mut p, "First");
        write_varint(0, &mut p);
        p.push(1);
        p.push(0x08); // TAG_String
        p.extend_from_slice(&1u16.to_be_bytes());
        p.push(b'A');
        // entry 2
        p.extend_from_slice(&u2);
        push_str(&mut p, "Second");
        write_varint(0, &mut p);
        p.push(0);
        assert_eq!(reg.on_player_info(&p), 2);
        assert_eq!(reg.name_of(&u1), Some("First"));
        assert_eq!(reg.name_of(&u2), Some("Second"));
    }

    #[test]
    fn test_find_player_entity_case_insensitive_and_skip_self() {
        let mut reg = PlayerRegistry::default();
        let mut reg_pkt = Vec::new();
        reg_pkt.push(0x01);
        write_varint(1, &mut reg_pkt);
        let uuid = [9u8; 16];
        reg_pkt.extend_from_slice(&uuid);
        push_str(&mut reg_pkt, "Target");
        write_varint(0, &mut reg_pkt);
        reg.on_player_info(&reg_pkt);

        let mut tracker = EntityTracker::default();
        let mut spawn = Vec::new();
        write_varint(42, &mut spawn);
        spawn.extend_from_slice(&uuid);
        write_varint(159, &mut spawn); // player
        spawn.extend_from_slice(&10.0f64.to_be_bytes());
        spawn.extend_from_slice(&64.0f64.to_be_bytes());
        spawn.extend_from_slice(&(10.0f64).to_be_bytes());
        tracker.on_spawn(&spawn);
        assert!(find_player_entity(&tracker, &reg, "target", Some(42)).is_none());
        let found = find_player_entity(&tracker, &reg, "tArGeT", Some(1)).expect("应找到目标");
        assert_eq!(found.id, 42);
        assert_eq!((found.x, found.y, found.z), (10.0, 64.0, 10.0));
    }

    fn inv_with(slots: &[(i16, &str)]) -> InventoryState {
        let mut inv = InventoryState::default();
        inv.synced = true;
        for (slot, name) in slots {
            inv.slots.insert(
                *slot,
                InvSlot {
                    slot: *slot,
                    item_id: 1,
                    name: name.to_string(),
                    count: 1,
                    has_components: false,
                },
            );
        }
        inv
    }

    #[test]
    fn test_plan_empty_hand_all_paths() {
        let mut inv = InventoryState::default();
        assert_eq!(plan_empty_hand(&inv), EmptyHandPlan::NotSynced);
        inv.synced = true;
        assert_eq!(plan_empty_hand(&inv), EmptyHandPlan::AlreadyEmpty);

        // 主手有物品，快捷栏 3 为空
        inv.held_slot = 0;
        inv.slots.insert(
            36,
            InvSlot { slot: 36, item_id: 1, name: "stone".into(), count: 1, has_components: false },
        );
        assert_eq!(plan_empty_hand(&inv), EmptyHandPlan::SwitchHotbar(1));

        // 快捷栏全满但主背包有空位
        for slot in 36..=44 {
            inv.slots.insert(
                slot,
                InvSlot { slot, item_id: 1, name: "stone".into(), count: 1, has_components: false },
            );
        }
        assert_eq!(plan_empty_hand(&inv), EmptyHandPlan::MoveHeldToMain(36));

        // 36 格全满
        for slot in 9..=35 {
            inv.slots.insert(
                slot,
                InvSlot { slot, item_id: 1, name: "stone".into(), count: 1, has_components: false },
            );
        }
        assert_eq!(plan_empty_hand(&inv), EmptyHandPlan::NoEmptySlot);
    }

    #[test]
    fn test_normalize_dimension_maps_bluemap_worlds() {
        assert_eq!(normalize_dimension("world"), "minecraft:overworld");
        assert_eq!(normalize_dimension("minecraft:overworld"), "minecraft:overworld");
        assert_eq!(normalize_dimension("world_nether"), "minecraft:the_nether");
        assert_eq!(normalize_dimension("world_the_end"), "minecraft:the_end");
    }

    #[test]
    fn test_follow_settings_validation_and_offline_rpc() {
        let mut s = FollowSettings::default();
        assert!(s.start("", None, None, None).is_err());
        assert!(s.start("A B", None, None, None).is_err());
        assert!(s.start("Alice", Some(f64::NAN), None, None).is_err());
        assert!(s.start("Alice", Some(99.0), Some(10), Some(99_999)).is_ok());
        assert!(s.enabled);
        assert_eq!(s.player, "Alice");
        assert_eq!(s.stop_distance, 6.0);
        assert_eq!(s.interact_interval_ms, 200);
        assert_eq!(s.replan_interval_ms, 10_000);

        let r = handle_offline_rpc("follow_player_status", &json!({}), &mut s).unwrap().unwrap();
        assert_eq!(r["enabled"], true);
        assert_eq!(r["state"], "reconnecting");
        let r = handle_offline_rpc("follow_stop", &json!({}), &mut s).unwrap().unwrap();
        assert_eq!(r["enabled"], false);
        assert!(handle_offline_rpc("scan_nearby_blocks", &json!({}), &mut s).is_none());
        assert!(
            handle_offline_rpc("follow_player_update", &json!({"x":1,"y":2,"z":3}), &mut s)
                .unwrap()
                .is_err()
        );
    }

    #[test]
    fn test_apply_external_update_dimension_mismatch_and_player_mismatch() {
        let mut s = FollowSettings::default();
        s.start("Alice", None, None, None).unwrap();
        let mut rt = FollowRuntime::default();
        let now = Instant::now();
        let ok = apply_external_update(
            &s,
            &mut rt,
            Some("alice"),
            1.0,
            64.0,
            2.0,
            Some("world".into()),
            "minecraft:overworld",
            now,
        )
        .unwrap();
        assert!(ok);
        assert!(rt.external.is_some());
        let mismatch = apply_external_update(
            &s,
            &mut rt,
            Some("Alice"),
            1.0,
            64.0,
            2.0,
            Some("world_nether".into()),
            "minecraft:overworld",
            now,
        )
        .unwrap();
        assert!(!mismatch);
        assert!(apply_external_update(
            &s,
            &mut rt,
            Some("Bob"),
            1.0,
            64.0,
            2.0,
            None,
            "minecraft:overworld",
            now,
        )
        .is_err());
        // 关闭状态拒绝外部坐标
        s.stop();
        assert!(apply_external_update(
            &s,
            &mut rt,
            None,
            1.0,
            64.0,
            2.0,
            None,
            "minecraft:overworld",
            now,
        )
        .is_err());
    }

    #[test]
    fn test_inventory_clear_resets_synced_flag() {
        let mut inv = inv_with(&[(36, "stone")]);
        assert!(inv.synced);
        assert_eq!(plan_empty_hand(&inv), EmptyHandPlan::SwitchHotbar(1));
        inv.clear();
        assert!(!inv.synced);
    }

    async fn collect_until(server: &mut McStream, want_pid: i32) -> Vec<(i32, Vec<u8>)> {
        let mut out = Vec::new();
        loop {
            match tokio::time::timeout(Duration::from_millis(300), server.read_packet(|_| true))
                .await
            {
                Ok(Ok((pid, payload))) => {
                    out.push((pid, payload));
                    if pid == want_pid {
                        break;
                    }
                }
                _ => break,
            }
        }
        out
    }

    fn spawn_target_player(tracker: &mut EntityTracker, registry: &mut PlayerRegistry) {
        let mut reg = Vec::new();
        reg.push(0x01);
        write_varint(1, &mut reg);
        let uuid = [0xABu8; 16];
        reg.extend_from_slice(&uuid);
        push_str(&mut reg, "Alice");
        write_varint(0, &mut reg);
        registry.on_player_info(&reg);

        let mut spawn = Vec::new();
        write_varint(55, &mut spawn);
        spawn.extend_from_slice(&uuid);
        write_varint(159, &mut spawn); // player
        spawn.extend_from_slice(&1.0f64.to_be_bytes());
        spawn.extend_from_slice(&64.0f64.to_be_bytes());
        spawn.extend_from_slice(&0.0f64.to_be_bytes());
        tracker.on_spawn(&spawn);
    }

    #[tokio::test]
    async fn test_follow_tick_interacts_then_mounts_and_remounts_after_dismount() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server_task = tokio::spawn(async move {
            let (sock, _) = listener.accept().await.unwrap();
            McStream::new(sock)
        });
        let client = tokio::net::TcpStream::connect(addr).await.unwrap();
        let mut stream = McStream::new(client);
        let mut server = server_task.await.unwrap();

        let (ws_tx, _ws_rx) = broadcast::channel(8);
        let mut settings = FollowSettings::default();
        settings.start("Alice", None, None, None).unwrap();
        let mut rt = FollowRuntime::default();
        let mut registry = PlayerRegistry::default();
        let mut entities = EntityTracker::default();
        spawn_target_player(&mut entities, &mut registry);
        let world = WorldState::new(false, -64, 384, 16);
        let mut inventory = InventoryState::default();
        inventory.synced = true;
        let mut trade = VillagerTradeStateMachine::default();
        let mut pos = Position { x: 0.0, y: 64.0, z: 0.0 };
        let mut yaw = 0.0f32;
        let mut pitch = 0.0f32;
        let mut controls = ControlState::default();
        let mut active_path: Option<(Vec<PathStep>, usize)> = None;

        // 第一次 tick：距离 1 格，空手 → 应发 USE_ENTITY(55) 右键
        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, Instant::now(),
        )
        .await
        .unwrap();
        assert_eq!(rt.state, "interacting");
        assert_eq!(rt.interact_attempts, 1);
        let pkts = collect_until(&mut server, pkt::PLAY_USE_ENTITY).await;
        let use_pkt = pkts.iter().find(|(pid, _)| *pid == pkt::PLAY_USE_ENTITY).expect("应发右键包");
        let mut c = 0usize;
        assert_eq!(read_varint(&use_pkt.1, &mut c).unwrap(), 55);
        assert_eq!(read_varint(&use_pkt.1, &mut c).unwrap(), 0); // 主手 hand=0

        // 模拟服务端 SET_PASSENGERS 确认乘客：载具=55（目标实体）
        trade.in_vehicle = true;
        trade.vehicle_id = Some(55);
        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, Instant::now(),
        )
        .await
        .unwrap();
        assert!(rt.was_riding_target);
        assert_eq!(rt.state, "riding");
        assert_eq!(rt.mount_count, 1);
        assert!(active_path.is_none());

        // 目标蹲下：SET_PASSENGERS 清空乘客 → 检测到掉落并重新右键
        trade.in_vehicle = false;
        trade.vehicle_id = None;
        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, Instant::now(),
        )
        .await
        .unwrap();
        assert!(!rt.was_riding_target);
        assert_eq!(rt.dismount_count, 1);
        // 默认 650ms 冷却：刚骑乘前已互交过，这里需等冷却；验证状态机没有崩溃且记录掉落
        assert_eq!(rt.state, "in_range_waiting");
        let _ = collect_until(&mut server, pkt::PLAY_USE_ENTITY).await;

        // 冷却结束（手动把 last_interact_at 回拨）后应再次右键
        rt.last_interact_at = Some(Instant::now() - Duration::from_secs(2));
        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, Instant::now(),
        )
        .await
        .unwrap();
        assert_eq!(rt.state, "interacting");
        assert_eq!(rt.interact_attempts, 2);
        let pkts2 = collect_until(&mut server, pkt::PLAY_USE_ENTITY).await;
        assert!(pkts2.iter().any(|(pid, _)| *pid == pkt::PLAY_USE_ENTITY));
    }

    #[tokio::test]
    async fn test_follow_tick_switches_to_empty_hotbar_before_interacting() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server_task = tokio::spawn(async move {
            let (sock, _) = listener.accept().await.unwrap();
            McStream::new(sock)
        });
        let client = tokio::net::TcpStream::connect(addr).await.unwrap();
        let mut stream = McStream::new(client);
        let mut server = server_task.await.unwrap();
        let (ws_tx, _ws_rx) = broadcast::channel(8);
        let mut settings = FollowSettings::default();
        settings.start("Alice", None, None, None).unwrap();
        let mut rt = FollowRuntime::default();
        let mut registry = PlayerRegistry::default();
        let mut entities = EntityTracker::default();
        spawn_target_player(&mut entities, &mut registry);
        let world = WorldState::new(false, -64, 384, 16);
        let mut inventory = inv_with(&[(36, "stone")]);
        let mut trade = VillagerTradeStateMachine::default();
        let mut pos = Position { x: 0.0, y: 64.0, z: 0.0 };
        let mut yaw = 0.0f32;
        let mut pitch = 0.0f32;
        let mut controls = ControlState::default();
        let mut active_path = None;

        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, Instant::now(),
        )
        .await
        .unwrap();
        assert_eq!(rt.state, "switching_hand");
        assert_eq!(inventory.held_slot, 1); // 切到空快捷栏 1
        assert_eq!(rt.interact_attempts, 0); // 本 tick 还没右键
        let pkts = collect_until(&mut server, pkt::PLAY_HELD_ITEM_SLOT_CS).await;
        let held = pkts
            .iter()
            .find(|(pid, _)| *pid == pkt::PLAY_HELD_ITEM_SLOT_CS)
            .expect("应发切换快捷栏包");
        assert_eq!(held.1, 1i16.to_be_bytes().to_vec());
        assert!(!pkts.iter().any(|(pid, _)| *pid == pkt::PLAY_USE_ENTITY));

        // 下一 tick 主手已空 → 右键
        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, Instant::now(),
        )
        .await
        .unwrap();
        assert_eq!(rt.state, "interacting");
        assert_eq!(rt.interact_attempts, 1);
        let pkts2 = collect_until(&mut server, pkt::PLAY_USE_ENTITY).await;
        assert!(pkts2.iter().any(|(pid, _)| *pid == pkt::PLAY_USE_ENTITY));
    }

    #[tokio::test]
    async fn test_follow_tick_sends_tpask_when_target_out_of_view_and_throttles() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server_task = tokio::spawn(async move {
            let (sock, _) = listener.accept().await.unwrap();
            McStream::new(sock)
        });
        let client = tokio::net::TcpStream::connect(addr).await.unwrap();
        let mut stream = McStream::new(client);
        let mut server = server_task.await.unwrap();
        let (ws_tx, _ws_rx) = broadcast::channel(8);

        let mut settings = FollowSettings::default();
        settings.start("Alice", None, Some(6000), None).unwrap();
        settings.configure_tpask(None, Some(1000));
        let mut rt = FollowRuntime::default();
        // 只注册在线玩家名，不 spawn 实体 → 目标不在 Bot 视野
        let mut registry = PlayerRegistry::default();
        let mut reg = Vec::new();
        reg.push(0x01);
        write_varint(1, &mut reg);
        reg.extend_from_slice(&[0xCDu8; 16]);
        push_str(&mut reg, "Alice");
        write_varint(0, &mut reg);
        registry.on_player_info(&reg);
        let entities = EntityTracker::default();
        let world = WorldState::new(false, -64, 384, 16);
        let mut inventory = InventoryState::default();
        inventory.synced = true;
        let mut trade = VillagerTradeStateMachine::default();
        let mut pos = Position::default();
        let mut yaw = 0.0f32;
        let mut pitch = 0.0f32;
        let mut controls = ControlState::default();
        let mut active_path = None;
        let t0 = Instant::now();

        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, t0,
        )
        .await
        .unwrap();
        assert_eq!(rt.state, "tpask_requested");
        assert_eq!(rt.tpask_attempts, 1);
        let pkts = collect_until(&mut server, pkt::PLAY_CHAT_COMMAND).await;
        let cmd = pkts
            .iter()
            .find(|(pid, _)| *pid == pkt::PLAY_CHAT_COMMAND)
            .expect("应发送 /tpask 指令");
        let mut c = 0usize;
        assert_eq!(read_string(&cmd.1, &mut c).unwrap(), "tpask Alice");

        // 1s 内不重复发送
        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, t0 + Duration::from_millis(500),
        )
        .await
        .unwrap();
        assert_eq!(rt.tpask_attempts, 1);
        let pkts2 = collect_until(&mut server, pkt::PLAY_CHAT_COMMAND).await;
        assert!(!pkts2.iter().any(|(pid, _)| *pid == pkt::PLAY_CHAT_COMMAND));

        // 超过间隔后重发
        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, t0 + Duration::from_millis(1500),
        )
        .await
        .unwrap();
        assert_eq!(rt.tpask_attempts, 2);
        let pkts3 = collect_until(&mut server, pkt::PLAY_CHAT_COMMAND).await;
        assert!(pkts3.iter().any(|(pid, _)| *pid == pkt::PLAY_CHAT_COMMAND));

        // 关闭 tpask 后不再发
        settings.configure_tpask(Some(false), None);
        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, t0 + Duration::from_millis(5000),
        )
        .await
        .unwrap();
        assert_eq!(rt.tpask_attempts, 2);
        assert_eq!(rt.state, "target_out_of_range");
    }
}
