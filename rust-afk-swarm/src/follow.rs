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

use std::collections::{HashMap, HashSet, VecDeque};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tokio::sync::broadcast;

use crate::blocks_ops::{
    compute_look_yaw_pitch, encode_entity_action, encode_look, encode_player_input,
    encode_position_look, movement_flags, ControlState,
};
use crate::bot::Position;
use crate::features::{
    write_held_item_packet, write_window_click_basic, EntityTracker, InventoryState, TrackedEntity,
};
use crate::nbt_text::skip_anonymous_nbt;
use crate::pathfinder::{find_path, PathConfig, PathGoal, PathStep};
use crate::physics::PlayerPhysics;
use crate::protocol::{pkt, McStream};
use crate::varint::{
    read_bool, read_string, read_u8, read_uuid, read_varint, sanitize_outbound_text, write_string,
};
use crate::villager_trade::{encode_use_entity_interact, VillagerTradeStateMachine};
use crate::world::WorldState;

/// 默认进入右键交互的距离（需求指定：两格之内）。
pub const DEFAULT_STOP_DISTANCE: f64 = 2.0;
/// 两次右键尝试的最小间隔（350ms，兼顾跟手响应与防刷包）。
pub const DEFAULT_INTERACT_INTERVAL_MS: u64 = 350;
/// 默认重算路径间隔（250ms，配合到位滞回避免抽搐重算）。
pub const DEFAULT_REPLAN_INTERVAL_MS: u64 = 250;
/// 默认启用「目标不在视野时用 /tpask 请求传送到目标」。
pub const DEFAULT_USE_TPASK: bool = true;
/// 默认不回退使用 BlueMap 外部坐标（避免地图延迟导致在玩家旧位置打转）。
pub const DEFAULT_USE_EXTERNAL_POS: bool = false;
/// 两次 /tpask 请求的最小间隔，避免刷屏或触发服务器指令冷却。
pub const DEFAULT_TPASK_INTERVAL_MS: u64 = 4000;
/// 外部坐标（BlueMap 等）的有效期（仅在显式开启 use_external_pos 时生效）。
pub const EXTERNAL_POS_TTL_MS: u64 = 8_000;
/// 集群队友 Bot 共享的实时实体坐标有效期（远比 BlueMap 新鲜）。
pub const SWARM_POS_TTL_MS: u64 = 1_500;
/// 目标实体短暂消失后，真实最后已知坐标继续用于赶路的最长时间（不被外部坐标续命）。
pub const LAST_TARGET_POS_TTL_MS: u64 = 3_000;
/// 单 tick 内目标实体位移超过该阈值视为瞬移/传送（格）。
pub const TELEPORT_JUMP_THRESHOLD: f64 = 12.0;
/// 骑乘时目标实体消失后等待多久判定为瞬移离开（避免 1 tick 重发包误判）。
pub const RIDING_MISSING_GRACE_MS: u64 = 100;
/// 脱离骑乘/目标瞬移后的先蹲下（shift）保持时长（约 3 个服务端 tick）。
pub const UNMOUNT_SNEAK_HOLD_MS: u64 = 150;
/// 松开蹲下后恢复站立等待时长（约 2 个服务端 tick），然后再发送 /tpask。
pub const UNMOUNT_STAND_WAIT_MS: u64 = 100;
/// 队形模式下滞回退出容差（格），防止方块中心对齐误差 sqrt(0.5^2+0.5^2)=0.707 引起边缘抽搐。
const FORMATION_HYSTERESIS_PAD: f64 = 0.45;
/// 寻路卡顿判定时间（ms）：超过该时长水平位移不足 0.25 格则强制重算。
const STUCK_REPLAN_MS: u64 = 1_200;
/// 在线玩家名映射上限，防恶意/异常服务端塞爆内存。
const MAX_PLAYER_LIST_ENTRIES: usize = 4096;
/// 单次 A* 的迭代上限与墙钟超时：follow 运行在单线程 Tokio 上，必须严控阻塞时间（<= 25ms）以防卡顿。
const FOLLOW_PATH_MAX_ITERATIONS: usize = 2200;
const FOLLOW_PATH_TIMEOUT_MS: u64 = 25;
/// 状态事件最小推送间隔（状态文本变更时会立即推送）。
const FOLLOW_EVENT_INTERVAL_MS: u64 = 250;
/// 即使目标实体仍在 64 格视野内，超过该直线距离或垂直落差时也主动发起 `/tpask`（避免隔着地形/深洞卡死）。
const FORCE_TPASK_DIST: f64 = 36.0;
const FORCE_TPASK_DY: f64 = 12.0;
/// 使用队友 `swarm` 坐标时，超过该距离或落差则不阻断 `/tpask`。
const SWARM_MAX_WALK_DIST: f64 = 20.0;
const SWARM_MAX_WALK_DY: f64 = 10.0;
/// 连续寻路失败达到该次数或时长后，自动触发 `/tpask`（如悬空/地形死胡同/矿洞）。
const TPASK_AFTER_PATH_FAILS: u32 = 3;
const TPASK_AFTER_PATH_FAIL_MS: u64 = 1_500;
/// 部分寻路超过该时长距离未缩短 >= 1.0 格时，自动触发 `/tpask`。
const TPASK_AFTER_PARTIAL_STALL_MS: u64 = 2_500;
/// 寻路失败时的最大退避间隔（防止每秒狂算 A* 把单线程 Tokio 卡死）。
const PATH_FAIL_MAX_BACKOFF_MS: u64 = 2_000;
/// 脚下悬空持续超过该 tick 数（50ms/tick）后，发一次 shift 解除服务器可能残留的骑乘浮空 Bug。
const FLOATING_UNMOUNT_TICKS: u32 = 16;
/// 默认队形间距（格）。
pub const DEFAULT_FORMATION_SPACING: f64 = 1.8;
/// 目标足迹轨迹保留上限（约 150 格移动历史）。
const MAX_TRAIL_POINTS: usize = 256;
/// 记录新足迹点的最小移动间距（格）。
const TRAIL_SAMPLE_DIST: f64 = 0.55;

/// 多 Bot 追随队形模式（可运行期实时热切换，无需重启追随）。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum FollowFormation {
    /// 叠罗汉坐头（原有默认行为：两格内切空手右键坐到目标头上）。
    #[default]
    Stack,
    /// 一字长蛇：沿被追随者走过的足迹轨迹依次排开。
    Trail,
    /// 簇拥环绕：均匀聚集在被追随者周围。
    Crowd,
    /// 横排并列：在被追随者身后垂直于朝向一字排开。
    Line,
    /// 雁行 V 字：以被追随者为尖端呈 V 字阵型跟随。
    VShape,
}

impl FollowFormation {
    pub fn as_str(self) -> &'static str {
        match self {
            FollowFormation::Stack => "stack",
            FollowFormation::Trail => "trail",
            FollowFormation::Crowd => "crowd",
            FollowFormation::Line => "line",
            FollowFormation::VShape => "v_shape",
        }
    }

    pub fn parse(raw: &str) -> Result<Self, String> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "stack" | "ride" | "head" | "mount" => Ok(FollowFormation::Stack),
            "trail" | "snake" | "path" | "follow_trail" => Ok(FollowFormation::Trail),
            "crowd" | "swarm" | "cluster" | "circle" => Ok(FollowFormation::Crowd),
            "line" | "row" | "abreast" => Ok(FollowFormation::Line),
            "v_shape" | "vshape" | "v" | "wedge" => Ok(FollowFormation::VShape),
            other => Err(format!(
                "不支持的队形 '{other}'，可选: stack / trail / crowd / line / v_shape"
            )),
        }
    }

    #[inline]
    pub fn is_riding_mode(self) -> bool {
        matches!(self, FollowFormation::Stack)
    }
}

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
fn default_use_external_pos() -> bool {
    DEFAULT_USE_EXTERNAL_POS
}
fn default_tpask_interval_ms() -> u64 {
    DEFAULT_TPASK_INTERVAL_MS
}
fn default_formation_total() -> u32 {
    1
}
fn default_formation_spacing() -> f64 {
    DEFAULT_FORMATION_SPACING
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
    /// 目标不在视野时是否允许用 BlueMap 外部坐标粗略寻路（默认 false，只用游戏内实时实体坐标）。
    #[serde(default = "default_use_external_pos")]
    pub use_external_pos: bool,
    /// 两次 `/tpask` 请求的最小间隔（毫秒），防止刷指令。
    #[serde(default = "default_tpask_interval_ms")]
    pub tpask_interval_ms: u64,
    /// 队形模式（可实时切换）。
    #[serde(default)]
    pub formation: FollowFormation,
    /// 本 Bot 在队形中的 0-based 编号。
    #[serde(default)]
    pub formation_index: u32,
    /// 队形总人数（至少 1）。
    #[serde(default = "default_formation_total")]
    pub formation_total: u32,
    /// 队形间距（格，默认 1.8，范围 0.8..=6.0）。
    #[serde(default = "default_formation_spacing")]
    pub formation_spacing: f64,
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
            use_external_pos: DEFAULT_USE_EXTERNAL_POS,
            tpask_interval_ms: DEFAULT_TPASK_INTERVAL_MS,
            formation: FollowFormation::Stack,
            formation_index: 0,
            formation_total: 1,
            formation_spacing: DEFAULT_FORMATION_SPACING,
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

    /// 配置是否允许回退使用 BlueMap 等外部坐标（None 保持原值）。
    pub fn configure_external_pos(&mut self, enabled: Option<bool>) {
        if let Some(v) = enabled {
            self.use_external_pos = v;
        }
    }

    /// 实时更新队形参数（None 保持原值）。返回队形类型/槽位/间距是否发生变化。
    pub fn configure_formation(
        &mut self,
        formation: Option<&str>,
        index: Option<u32>,
        total: Option<u32>,
        spacing: Option<f64>,
    ) -> Result<bool, String> {
        let mut changed = false;
        if let Some(raw) = formation {
            let trimmed = raw.trim();
            if !trimmed.is_empty() {
                let parsed = FollowFormation::parse(trimmed)?;
                if parsed != self.formation {
                    self.formation = parsed;
                    changed = true;
                }
            }
        }
        if let Some(i) = index {
            if i != self.formation_index {
                self.formation_index = i.min(255);
                changed = true;
            }
        }
        if let Some(t) = total {
            let clamped = t.clamp(1, 256);
            if clamped != self.formation_total {
                self.formation_total = clamped;
                changed = true;
            }
        }
        if let Some(sp) = spacing {
            if !sp.is_finite() {
                return Err("formation_spacing 必须是有限数字".to_string());
            }
            let clamped = sp.clamp(0.8, 6.0);
            if (clamped - self.formation_spacing).abs() > 1e-4 {
                self.formation_spacing = clamped;
                changed = true;
            }
        }
        Ok(changed)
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

/// 同组其他 Rust Bot 看到的真实 MC 实体坐标与朝向（由后端编队协调器低延迟同步）。
#[derive(Debug, Clone)]
pub struct SwarmTargetSync {
    pub player: String,
    pub x: f64,
    pub y: f64,
    pub z: f64,
    pub heading: Option<(f64, f64)>,
    pub dimension: Option<String>,
    pub received_at: Instant,
}

/// 骑乘时目标突然瞬移/消失，服务器 Bug 会让 Bot 卡在空中：先下蹲再起身，然后才能 /tpask。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum UnmountSneakPhase {
    #[default]
    None,
    Sneaking {
        since: Instant,
    },
    Standing {
        since: Instant,
    },
}

/// 单次连接生命周期内的追随运行态（重连/重生时按需重置）。
#[derive(Debug)]
pub struct FollowRuntime {
    pub external: Option<ExternalTargetPos>,
    pub swarm_target: Option<SwarmTargetSync>,
    pub target_entity_id: Option<i32>,
    /// 最近一次来自真实游戏实体的坐标（绝不会被外部 BlueMap 坐标覆盖或续命）。
    pub last_entity_pos: Option<(f64, f64, f64)>,
    pub last_entity_at: Option<Instant>,
    /// 目标玩家的历史足迹轨迹（后台持续记录，切到「一字长蛇」队形可立刻生效）。
    pub target_trail: VecDeque<(f64, f64, f64)>,
    /// 目标玩家水平朝向单位向量 (hx, hz)，用于计算横排/V 字队形位置。
    pub target_heading: (f64, f64),
    pub last_target_pos: Option<(f64, f64, f64)>,
    pub last_target_pos_at: Option<Instant>,
    pub last_resolved_pos: Option<(f64, f64, f64)>,
    pub last_formation_goal: Option<(f64, f64, f64)>,
    pub last_target_source: String,
    pub last_bot_pos: Option<(f64, f64, f64)>,
    pub last_distance: Option<f64>,
    pub in_formation_settled: bool,
    pub last_progress_pos: Option<(f64, f64, f64)>,
    pub last_progress_at: Option<Instant>,
    pub sprinting: bool,
    pub path_steps_remaining: usize,
    pub consecutive_path_failures: u32,
    pub path_failed_since: Option<Instant>,
    pub partial_best_dist: Option<f64>,
    pub partial_progress_at: Option<Instant>,
    pub floating_ticks: u32,
    pub steering_mode: String,
    pub state: String,
    pub last_error: Option<String>,
    pub was_riding_target: bool,
    pub riding_target_id: Option<i32>,
    pub riding_vehicle_id: Option<i32>,
    pub riding_since: Option<Instant>,
    pub riding_missing_since: Option<Instant>,
    pub dismounted_at: Option<Instant>,
    pub need_sneak_before_tpask: bool,
    pub sneak_phase: UnmountSneakPhase,
    pub unmount_sneak_count: u64,
    pub last_unmount_reason: Option<String>,
    pub last_interact_at: Option<Instant>,
    pub last_hand_action_at: Option<Instant>,
    pub last_tpask_at: Option<Instant>,
    pub last_replan_at: Option<Instant>,
    pub last_path_goal: Option<(i32, i32, i32)>,
    pub last_dimension: Option<String>,
    pub last_emit_at: Option<Instant>,
    pub last_emit_state: String,
    /// 正在自动进食时暂时挂起叠罗汉切槽与右键，避免打断进食。
    pub pause_interact: bool,
    /// 当前快捷栏槽位处于"未知状态"时已连续尝试右键却未上车的次数（用于轮询探测真实空槽）。
    pub hand_probe_attempts: u32,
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
            swarm_target: None,
            target_entity_id: None,
            last_entity_pos: None,
            last_entity_at: None,
            target_trail: VecDeque::with_capacity(MAX_TRAIL_POINTS),
            target_heading: (0.0, 1.0),
            last_target_pos: None,
            last_target_pos_at: None,
            last_resolved_pos: None,
            last_formation_goal: None,
            last_target_source: "none".to_string(),
            last_bot_pos: None,
            last_distance: None,
            in_formation_settled: false,
            last_progress_pos: None,
            last_progress_at: None,
            sprinting: false,
            path_steps_remaining: 0,
            consecutive_path_failures: 0,
            path_failed_since: None,
            partial_best_dist: None,
            partial_progress_at: None,
            floating_ticks: 0,
            steering_mode: "idle".to_string(),
            state: "idle".to_string(),
            last_error: None,
            was_riding_target: false,
            riding_target_id: None,
            riding_vehicle_id: None,
            riding_since: None,
            riding_missing_since: None,
            dismounted_at: None,
            need_sneak_before_tpask: false,
            sneak_phase: UnmountSneakPhase::None,
            unmount_sneak_count: 0,
            last_unmount_reason: None,
            last_interact_at: None,
            last_hand_action_at: None,
            last_tpask_at: None,
            last_replan_at: None,
            last_path_goal: None,
            last_dimension: None,
            last_emit_at: None,
            last_emit_state: String::new(),
            pause_interact: false,
            hand_probe_attempts: 0,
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

    /// 重新启动追随：如果是同一个玩家，保留已采集的足迹轨迹与朝向，切队形/重派无缝衔接。
    pub fn reset_for_new_target(&mut self, same_player: bool) {
        let saved_trail = if same_player {
            std::mem::take(&mut self.target_trail)
        } else {
            VecDeque::with_capacity(MAX_TRAIL_POINTS)
        };
        let saved_heading = if same_player {
            self.target_heading
        } else {
            (0.0, 1.0)
        };
        let saved_counts = (self.mount_count, self.dismount_count, self.unmount_sneak_count);
        *self = Self::default();
        self.target_trail = saved_trail;
        self.target_heading = saved_heading;
        if same_player {
            self.mount_count = saved_counts.0;
            self.dismount_count = saved_counts.1;
            self.unmount_sneak_count = saved_counts.2;
        }
    }

    /// 请求在下次移动或发送 `/tpask` 之前先执行一次「蹲下 → 起身」动作（修复骑乘目标瞬移后滞空 Bug）。
    pub fn request_unmount_sneak(&mut self, reason: &str) {
        self.need_sneak_before_tpask = true;
        self.last_unmount_reason = Some(reason.to_string());
        self.riding_missing_since = None;
    }

    /// 记录目标实时足迹点与水平朝向；遇到瞬移跳变会清空旧轨迹以免沿着旧路乱跑。
    pub fn record_trail_point(&mut self, pos: (f64, f64, f64)) {
        if let Some(&last) = self.target_trail.back() {
            let dx = pos.0 - last.0;
            let dy = pos.1 - last.1;
            let dz = pos.2 - last.2;
            let dist = (dx * dx + dy * dy + dz * dz).sqrt();
            if dist > TELEPORT_JUMP_THRESHOLD {
                self.target_trail.clear();
                self.target_trail.push_back(pos);
                return;
            }
            let hdist = (dx * dx + dz * dz).sqrt();
            if hdist >= 0.2 {
                self.target_heading = (dx / hdist, dz / hdist);
            }
            if dist < TRAIL_SAMPLE_DIST {
                return;
            }
        }
        if self.target_trail.len() >= MAX_TRAIL_POINTS {
            self.target_trail.pop_front();
        }
        self.target_trail.push_back(pos);
    }

    /// 重生时清掉目标实体与骑乘运行态，保留计数和配置。
    pub fn on_respawn(&mut self) {
        self.target_entity_id = None;
        self.last_entity_pos = None;
        self.last_entity_at = None;
        self.target_trail.clear();
        self.last_target_pos = None;
        self.last_target_pos_at = None;
        self.last_resolved_pos = None;
        self.last_target_source = "none".to_string();
        self.last_distance = None;
        self.was_riding_target = false;
        self.riding_target_id = None;
        self.riding_vehicle_id = None;
        self.riding_since = None;
        self.riding_missing_since = None;
        self.need_sneak_before_tpask = false;
        self.sneak_phase = UnmountSneakPhase::None;
        self.last_replan_at = None;
        self.last_path_goal = None;
        self.last_tpask_at = None;
        self.last_dimension = None;
        self.reconnect_requested = false;
        self.pause_interact = false;
        self.hand_probe_attempts = 0;
        self.state = "respawned".to_string();
        self.last_error = None;
    }

    /// 目标从玩家列表移除时清掉可能过期的位置与外部坐标；若之前正骑乘则保留先蹲下标记。
    pub fn on_target_removed(&mut self) {
        let was_riding = self.was_riding_target || self.riding_target_id.is_some();
        self.target_entity_id = None;
        self.last_entity_pos = None;
        self.last_entity_at = None;
        self.target_trail.clear();
        self.last_target_pos = None;
        self.last_target_pos_at = None;
        self.last_resolved_pos = None;
        self.last_distance = None;
        self.external = None;
        self.last_replan_at = None;
        self.last_path_goal = None;
        self.last_tpask_at = None;
        if was_riding {
            self.was_riding_target = false;
            self.riding_target_id = None;
            self.riding_vehicle_id = None;
            self.riding_since = None;
            self.request_unmount_sneak("target_removed_while_riding");
        }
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
///
/// 关键修复：当 `PLAY_WINDOW_ITEMS` 因前面槽位带自定义组件而提前中断（`unknown_slots` 非空）时，
/// 后续未解码槽位不能直接当成确认空槽；优先级如下：
/// 1. 当前手持槽确认为空 → `AlreadyEmpty`；
/// 2. 存在确认为空的其他快捷栏槽 → `SwitchHotbar(idx)`；
/// 3. 当前手持槽确认有物品且存在其他未知快捷栏槽 → `SwitchHotbar(idx)`（先切走已知非空手）；
/// 4. 当前手持槽确认有物品且存在确认空的主背包槽 → `MoveHeldToMain(held_slot)`；
/// 5. 若当前手持槽未知（仍可能藏有物品），先保持并在右键失败后通过 `pick_next_hotbar_probe` 轮换！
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
    let held_unknown = inv.is_slot_unknown(held_slot);
    if !held_occupied && !held_unknown {
        return EmptyHandPlan::AlreadyEmpty;
    }
    // 优先切换到「确认空」的快捷栏槽
    for idx in 0..=8u8 {
        let slot = 36i16 + idx as i16;
        if slot == held_slot {
            continue;
        }
        let occupied = inv.slots.get(&slot).map(|s| s.count > 0).unwrap_or(false);
        if !occupied && !inv.is_slot_unknown(slot) {
            return EmptyHandPlan::SwitchHotbar(idx);
        }
    }
    // 若当前手持槽明确有物品，优先切到未解码的未知快捷栏槽（避免明知手里有东西还硬点）
    if held_occupied {
        for idx in 0..=8u8 {
            let slot = 36i16 + idx as i16;
            if slot == held_slot {
                continue;
            }
            if inv.is_slot_unknown(slot) {
                return EmptyHandPlan::SwitchHotbar(idx);
            }
        }
        for slot in 9..=35i16 {
            let occupied = inv.slots.get(&slot).map(|s| s.count > 0).unwrap_or(false);
            if !occupied && !inv.is_slot_unknown(slot) {
                return EmptyHandPlan::MoveHeldToMain(held_slot);
            }
        }
        return EmptyHandPlan::NoEmptySlot;
    }
    // held_unknown 且无确认空快捷栏槽：允许先试当前槽，若右键未上车则由 pick_next_hotbar_probe 轮换
    EmptyHandPlan::AlreadyEmpty
}

/// 在部分背包未解码（`unknown_slots` 非空）导致当前手持槽未知且右键未成功时，
/// 轮换到下一个非已知占用的快捷栏槽（跳过确认有物品的槽位）。
pub fn pick_next_hotbar_probe(inv: &InventoryState) -> Option<u8> {
    let cur = inv.held_slot.min(8);
    for step in 1..=8u8 {
        let idx = (cur + step) % 9;
        let slot = 36i16 + idx as i16;
        let occupied = inv.slots.get(&slot).map(|s| s.count > 0).unwrap_or(false);
        if !occupied {
            return Some(idx);
        }
    }
    None
}

/// 横排交替偏移序列：0, -1, +1, -2, +2, ...
fn alternating_slot(index: u32) -> f64 {
    if index == 0 {
        0.0
    } else {
        let k = ((index + 1) / 2) as f64;
        if index % 2 == 1 { -k } else { k }
    }
}

/// 沿足迹轨迹从最新位置回溯 `want_dist` 格，返回线性插值后的目标点。
fn sample_trail_back(
    trail: &VecDeque<(f64, f64, f64)>,
    current: (f64, f64, f64),
    heading: (f64, f64),
    want_dist: f64,
) -> (f64, f64, f64) {
    let want = want_dist.max(0.5);
    let mut prev = current;
    let mut walked = 0.0f64;
    for &pt in trail.iter().rev() {
        let dx = prev.0 - pt.0;
        let dy = prev.1 - pt.1;
        let dz = prev.2 - pt.2;
        let seg = (dx * dx + dy * dy + dz * dz).sqrt();
        if seg > 1e-4 {
            if walked + seg >= want {
                let t = (want - walked) / seg;
                return (
                    prev.0 + (pt.0 - prev.0) * t,
                    prev.1 + (pt.1 - prev.1) * t,
                    prev.2 + (pt.2 - prev.2) * t,
                );
            }
            walked += seg;
            prev = pt;
        }
    }
    if trail.is_empty() {
        (
            current.0 - heading.0 * want,
            current.1,
            current.2 - heading.1 * want,
        )
    } else {
        prev
    }
}

/// 计算指定队形下当前 Bot 的期望站位坐标。
pub fn compute_formation_goal(
    formation: FollowFormation,
    target_pos: (f64, f64, f64),
    heading: (f64, f64),
    trail: &VecDeque<(f64, f64, f64)>,
    index: u32,
    total: u32,
    spacing: f64,
) -> (f64, f64, f64) {
    let sp = spacing.clamp(0.8, 6.0);
    let hlen = (heading.0 * heading.0 + heading.1 * heading.1).sqrt();
    let (hx, hz) = if hlen > 1e-4 {
        (heading.0 / hlen, heading.1 / hlen)
    } else {
        (0.0, 1.0)
    };
    let (rx, rz) = (-hz, hx);
    match formation {
        FollowFormation::Stack => target_pos,
        FollowFormation::Trail => {
            sample_trail_back(trail, target_pos, (hx, hz), (index + 1) as f64 * sp)
        }
        FollowFormation::Crowd => {
            let ring_cap = 8u32;
            let ring = index / ring_cap;
            let pos_in_ring = index % ring_cap;
            let ring_total = if ring * ring_cap + ring_cap <= total {
                ring_cap
            } else {
                total.saturating_sub(ring * ring_cap).max(1)
            };
            let base_radius = (sp * 0.85).max(1.25);
            let radius = base_radius + ring as f64 * (sp * 0.72).max(1.0);
            let angle = (pos_in_ring as f64 / ring_total as f64) * std::f64::consts::TAU
                + (ring as f64 * 0.35);
            (
                target_pos.0 + angle.cos() * radius,
                target_pos.1,
                target_pos.2 + angle.sin() * radius,
            )
        }
        FollowFormation::Line => {
            let back = (sp * 1.05).max(1.3);
            let lateral = alternating_slot(index) * sp;
            (
                target_pos.0 - hx * back + rx * lateral,
                target_pos.1,
                target_pos.2 - hz * back + rz * lateral,
            )
        }
        FollowFormation::VShape => {
            let row = (index / 2 + 1) as f64;
            let side = if index % 2 == 0 { -1.0 } else { 1.0 };
            let back = row * sp * 0.92;
            let lateral = side * row * sp * 0.82;
            (
                target_pos.0 - hx * back + rx * lateral,
                target_pos.1,
                target_pos.2 - hz * back + rz * lateral,
            )
        }
    }
}

fn is_block_hazard_name(name: &str) -> bool {
    name.contains("lava") || name.contains("magma") || name.contains("cactus") || name.contains("fire")
}

/// 判断 `(x, y, z)` 脚格是否安全可站立（脚下实心非危险，身体/头顶非实心非危险）。
fn is_cell_standable(world: &WorldState, x: i32, y: i32, z: i32) -> bool {
    let Some(below) = world.get_block_info(x, y - 1, z) else {
        return false;
    };
    let Some(feet) = world.get_block_info(x, y, z) else {
        return false;
    };
    let Some(head) = world.get_block_info(x, y + 1, z) else {
        return false;
    };
    if !below.solid || is_block_hazard_name(below.name) {
        return false;
    }
    if feet.solid || head.solid || is_block_hazard_name(feet.name) || is_block_hazard_name(head.name) {
        return false;
    }
    if feet.name.contains("water") || head.name.contains("water") {
        return false;
    }
    true
}

/// 查找 `(x, y, z)` 垂直附近的可站立落脚高度（用于 A* 起点向下吸附或目标地面吸附）。
fn snap_start_to_ground(world: &WorldState, x: i32, y: i32, z: i32) -> (i32, i32, i32) {
    if is_cell_standable(world, x, y, z) {
        return (x, y, z);
    }
    for dy in 1..=6 {
        if is_cell_standable(world, x, y - dy, z) {
            return (x, y - dy, z);
        }
    }
    for dy in 1..=2 {
        if is_cell_standable(world, x, y + dy, z) {
            return (x, y + dy, z);
        }
    }
    (x, y, z)
}

/// 沿水平线段逐小步（0.45m）采样，检查是否可以无障碍、无深坑、无岩浆地直走（允许 ±1 格台阶）。
fn has_clear_walk_segment(
    world: &WorldState,
    from: (f64, f64, f64),
    to: (f64, f64, f64),
) -> bool {
    let dx = to.0 - from.0;
    let dz = to.2 - from.2;
    let hdist = (dx * dx + dz * dz).sqrt();
    if hdist < 1e-4 {
        return true;
    }
    let steps = (hdist / 0.45).ceil().max(1.0) as usize;
    let mut cur_y = from.1.floor() as i32;
    for i in 1..=steps {
        let t = i as f64 / steps as f64;
        let sx = (from.0 + dx * t).floor() as i32;
        let sz = (from.2 + dz * t).floor() as i32;
        if is_cell_standable(world, sx, cur_y, sz) {
            continue;
        }
        // 允许上 1 格台阶或下 1~2 格台阶
        if is_cell_standable(world, sx, cur_y + 1, sz) {
            cur_y += 1;
            continue;
        }
        if is_cell_standable(world, sx, cur_y - 1, sz) {
            cur_y -= 1;
            continue;
        }
        if is_cell_standable(world, sx, cur_y - 2, sz) {
            cur_y -= 2;
            continue;
        }
        return false;
    }
    true
}

/// 贪心视线拉直（String-Pulling）：移除平地 A* 路径中多余的锯齿拐点，走路丝滑不拐来拐去。
fn smooth_path(world: &WorldState, steps: Vec<PathStep>) -> Vec<PathStep> {
    if steps.len() <= 2 {
        return steps;
    }
    let mut out = Vec::with_capacity(steps.len());
    out.push(steps[0].clone());
    let mut i = 0usize;
    while i + 1 < steps.len() {
        let a = &steps[i];
        let mut furthest = i + 1;
        // 最多向前看 8 步，避免单次拉直耗时
        let max_j = (i + 8).min(steps.len() - 1);
        for j in (i + 2..=max_j).rev() {
            let b = &steps[j];
            if a.y == b.y
                && has_clear_walk_segment(
                    world,
                    (a.x as f64 + 0.5, a.y as f64, a.z as f64 + 0.5),
                    (b.x as f64 + 0.5, b.y as f64, b.z as f64 + 0.5),
                )
            {
                furthest = j;
                break;
            }
        }
        out.push(steps[furthest].clone());
        i = furthest;
    }
    out
}

/// 给定开阔地目标点，计算本 tick 应采用的朝向角与是否需要跳跃（叠加轻量队友防重叠斥力）。
/// 若前方 1.0 格内有墙/深坑/岩浆，返回 `None` 交给 A* 绕障。
fn compute_direct_steer_inputs(
    world: &WorldState,
    entities: &EntityTracker,
    registry: &PlayerRegistry,
    self_entity_id: Option<i32>,
    target_entity_id: Option<i32>,
    physics: &PlayerPhysics,
    pos: (f64, f64, f64),
    goal: (f64, f64, f64),
) -> Option<(f32, f32, bool)> {
    let dx = goal.0 - pos.0;
    let dz = goal.2 - pos.2;
    let dy = goal.1 - pos.1;
    let hdist = (dx * dx + dz * dz).sqrt();
    if hdist < 0.05 || hdist > 18.0 || dy.abs() > 3.5 {
        return None;
    }
    let mut dir_x = dx / hdist;
    let mut dir_z = dz / hdist;

    let mut sep_x = 0.0f64;
    let mut sep_z = 0.0f64;
    for e in entities.entities.values() {
        if Some(e.id) == self_entity_id || Some(e.id) == target_entity_id {
            continue;
        }
        let Some(uuid) = e.uuid else { continue };
        if registry.name_of(&uuid).is_none() || (e.y - pos.1).abs() > 1.5 {
            continue;
        }
        let ox = pos.0 - e.x;
        let oz = pos.2 - e.z;
        let d = (ox * ox + oz * oz).sqrt();
        if d > 0.02 && d < 1.15 {
            let weight = (1.15 - d) / 1.15 * 0.45;
            sep_x += (ox / d) * weight;
            sep_z += (oz / d) * weight;
        }
    }
    if sep_x.abs() > 1e-4 || sep_z.abs() > 1e-4 {
        let sx = dir_x + sep_x;
        let sz = dir_z + sep_z;
        let slen = (sx * sx + sz * sz).sqrt();
        if slen > 1e-4 {
            dir_x = sx / slen;
            dir_z = sz / slen;
        }
    }

    let probe_dist = hdist.min(1.0);
    let probe = (pos.0 + dir_x * probe_dist, pos.1, pos.2 + dir_z * probe_dist);
    if !has_clear_walk_segment(world, pos, probe) {
        return None;
    }
    let steer_target = (pos.0 + dir_x * hdist, goal.1, pos.2 + dir_z * hdist);
    let cur_iy = pos.1.floor() as i32;
    let next_ix = (pos.0 + dir_x * 0.75).floor() as i32;
    let next_iz = (pos.2 + dir_z * 0.75).floor() as i32;
    let step_up_full = !is_cell_standable(world, next_ix, cur_iy, next_iz)
        && is_cell_standable(world, next_ix, cur_iy + 1, next_iz);
    let (nyaw, npitch, need_jump) = physics.steer_toward(pos, steer_target, step_up_full);
    Some((nyaw, npitch, need_jump))
}

/// 实时开阔地直追（0ms 计算、无 A* 阻塞、带轻量队友防重叠斥力与 1 格台阶安全抬升）。
/// 返回 `Some((next_x, next_y, next_z, on_ground, yaw, pitch))` 表示本 tick 可直接丝滑迈步；
/// 若前方有墙/深渊/岩浆/水，返回 `None` 交给 A* 绕障。
fn try_direct_steer(
    world: &WorldState,
    entities: &EntityTracker,
    registry: &PlayerRegistry,
    self_entity_id: Option<i32>,
    target_entity_id: Option<i32>,
    pos: (f64, f64, f64),
    goal: (f64, f64, f64),
    max_step: f64,
) -> Option<(f64, f64, f64, bool, f32, f32)> {
    let dx = goal.0 - pos.0;
    let dz = goal.2 - pos.2;
    let dy = goal.1 - pos.1;
    let hdist = (dx * dx + dz * dz).sqrt();
    if hdist < 0.05 || hdist > 18.0 || dy.abs() > 3.5 {
        return None;
    }
    let mut dir_x = dx / hdist;
    let mut dir_z = dz / hdist;

    // 轻量队友防重叠斥力：避开 1.15m 内的其他玩家实体（目标本人除外），消除多 Bot 叠成一坨
    let mut sep_x = 0.0f64;
    let mut sep_z = 0.0f64;
    for e in entities.entities.values() {
        if Some(e.id) == self_entity_id || Some(e.id) == target_entity_id {
            continue;
        }
        let Some(uuid) = e.uuid else {
            continue;
        };
        if registry.name_of(&uuid).is_none() {
            continue;
        }
        if (e.y - pos.1).abs() > 1.5 {
            continue;
        }
        let ox = pos.0 - e.x;
        let oz = pos.2 - e.z;
        let d = (ox * ox + oz * oz).sqrt();
        if d > 0.02 && d < 1.15 {
            let weight = (1.15 - d) / 1.15 * 0.45;
            sep_x += (ox / d) * weight;
            sep_z += (oz / d) * weight;
        }
    }
    if sep_x.abs() > 1e-4 || sep_z.abs() > 1e-4 {
        let sx = dir_x + sep_x;
        let sz = dir_z + sep_z;
        let slen = (sx * sx + sz * sz).sqrt();
        if slen > 1e-4 {
            dir_x = sx / slen;
            dir_z = sz / slen;
        }
    }

    // 检查前方 1.0 格短距离是否无墙/无深坑/无岩浆
    let probe_dist = hdist.min(1.0);
    let probe = (pos.0 + dir_x * probe_dist, pos.1, pos.2 + dir_z * probe_dist);
    if !has_clear_walk_segment(world, pos, probe) {
        return None;
    }

    let step = max_step.min(hdist);
    let nx = pos.0 + dir_x * step;
    let nz = pos.2 + dir_z * step;
    let cur_iy = pos.1.floor() as i32;
    let ix = nx.floor() as i32;
    let iz = nz.floor() as i32;

    let (ny, on_ground) = if is_cell_standable(world, ix, cur_iy, iz) {
        (cur_iy as f64, true)
    } else if is_cell_standable(world, ix, cur_iy + 1, iz) {
        // 前方 1 格台阶：先合法抬升 Y 到台阶顶面，避免水平硬撞台阶侧面被拉回
        let next_y = (cur_iy + 1) as f64;
        if pos.1 < next_y - 0.1 {
            return Some((pos.0, (pos.1 + 0.42).min(next_y), pos.2, false, compute_look_yaw_pitch(pos, goal).0, 0.0));
        }
        (next_y, true)
    } else if is_cell_standable(world, ix, cur_iy - 1, iz) {
        let next_y = (cur_iy - 1) as f64;
        ((pos.1 - 0.45).max(next_y), pos.1 - 0.45 <= next_y)
    } else if is_cell_standable(world, ix, cur_iy - 2, iz) {
        let next_y = (cur_iy - 2) as f64;
        ((pos.1 - 0.48).max(next_y), pos.1 - 0.48 <= next_y)
    } else {
        return None;
    };

    let (nyaw, npitch) = compute_look_yaw_pitch((pos.0, pos.1 + 1.62, pos.2), (goal.0, goal.1 + 1.6, goal.2));
    Some((nx, ny, nz, on_ground, nyaw, npitch))
}

/// 在 `world` 已加载区块内，把队形期望站位吸附到附近可站立地面（避免算进墙里、岩浆或悬崖深渊）。
fn snap_to_standable(
    world: &WorldState,
    goal: (f64, f64, f64),
    fallback: (f64, f64, f64),
) -> (f64, f64, f64) {
    if !world.enabled || world.loaded_chunk_count() == 0 {
        return goal;
    }
    let gx = goal.0.floor() as i32;
    let gy = goal.1.floor() as i32;
    let gz = goal.2.floor() as i32;
    // 若该水平列区块未加载，原样返回交给寻路器处理 partial
    if world.get_block_info(gx, gy, gz).is_none() {
        return goal;
    }
    // 先查目标高度，再上下各 1~3 格
    for dy in [0, -1, 1, -2, 2, -3, 3] {
        if is_cell_standable(world, gx, gy + dy, gz) {
            return (goal.0, (gy + dy) as f64, goal.2);
        }
    }
    // 偏移位不可站立（墙/悬崖/水坑）→ 向目标玩家方向回退找可站立格
    for t in [0.5f64, 0.25, 0.0] {
        let rx = fallback.0 + (goal.0 - fallback.0) * t;
        let rz = fallback.2 + (goal.2 - fallback.2) * t;
        let ix = rx.floor() as i32;
        let iz = rz.floor() as i32;
        for dy in [0, -1, 1, -2, 2] {
            if is_cell_standable(world, ix, gy + dy, iz) {
                return (ix as f64 + 0.5, (gy + dy) as f64, iz as f64 + 0.5);
            }
        }
    }
    fallback
}

/// 生成完整状态 JSON（在线可追踪目标时用；`compact=true` 时省略玩家列表大字段供协调器高频轮询）。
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
    build_status_json_opts(
        settings,
        rt,
        self_name,
        dimension,
        world_enabled,
        registry,
        entities,
        self_entity_id,
        now,
        false,
    )
}

#[allow(clippy::too_many_arguments)]
pub fn build_status_json_opts(
    settings: &FollowSettings,
    rt: &FollowRuntime,
    self_name: &str,
    dimension: &str,
    world_enabled: bool,
    registry: &PlayerRegistry,
    entities: &EntityTracker,
    self_entity_id: Option<i32>,
    now: Instant,
    compact: bool,
) -> Value {
    let target_position = rt
        .last_resolved_pos
        .map(|(x, y, z)| json!({ "x": round2(x), "y": round2(y), "z": round2(z) }));
    let distance = rt.last_distance.map(round2);
    let external_age_ms = rt
        .external
        .as_ref()
        .map(|e| now.saturating_duration_since(e.received_at).as_millis() as u64);
    let entity_age_ms = rt
        .last_entity_at
        .map(|t| now.saturating_duration_since(t).as_millis() as u64);
    let riding_for_ms = rt
        .riding_since
        .map(|t| now.saturating_duration_since(t).as_millis() as u64);
    let last_interact_age_ms = rt
        .last_interact_at
        .map(|t| now.saturating_duration_since(t).as_millis() as u64);
    let last_tpask_age_ms = rt
        .last_tpask_at
        .map(|t| now.saturating_duration_since(t).as_millis() as u64);
    let sneaking_to_unmount =
        rt.need_sneak_before_tpask || !matches!(rt.sneak_phase, UnmountSneakPhase::None);
    let mut out = json!({
        "success": true,
        "enabled": settings.enabled,
        "active": settings.enabled,
        "player": settings.player,
        "state": rt.state,
        "riding_target": rt.was_riding_target,
        "riding_vehicle_id": rt.riding_vehicle_id,
        "riding_for_ms": riding_for_ms,
        "target_entity_id": rt.target_entity_id,
        "target_entity_visible": rt.target_entity_id.is_some(),
        "target_source": rt.last_target_source,
        "target_position": target_position,
        "distance": distance,
        "stop_distance": settings.stop_distance,
        "interact_interval_ms": settings.interact_interval_ms,
        "replan_interval_ms": settings.replan_interval_ms,
        "use_tpask": settings.use_tpask,
        "use_external_pos": settings.use_external_pos,
        "tpask_interval_ms": settings.tpask_interval_ms,
        "tpask_attempts": rt.tpask_attempts,
        "last_tpask_age_ms": last_tpask_age_ms,
        "sneaking_to_unmount": sneaking_to_unmount,
        "unmount_sneak_count": rt.unmount_sneak_count,
        "last_unmount_reason": rt.last_unmount_reason,
        "world_enabled": world_enabled,
        "dimension": dimension,
        "self_name": self_name,
        "interact_attempts": rt.interact_attempts,
        "mount_count": rt.mount_count,
        "dismount_count": rt.dismount_count,
        "path_replans": rt.path_replans,
        "last_error": rt.last_error,
        "external_age_ms": external_age_ms,
        "entity_age_ms": entity_age_ms,
        "last_interact_age_ms": last_interact_age_ms,
        "online_players": if compact { Vec::<String>::new() } else { registry.online_names() },
        "nearby_players": if compact { Vec::<Value>::new() } else { nearby_players_json(entities, registry, self_entity_id, rt.last_bot_pos, 64.0) },
    });
    if let Some(obj) = out.as_object_mut() {
        obj.insert("formation".into(), json!(settings.formation.as_str()));
        obj.insert("formation_index".into(), json!(settings.formation_index));
        obj.insert("formation_total".into(), json!(settings.formation_total));
        obj.insert("formation_spacing".into(), json!(settings.formation_spacing));
        obj.insert("trail_points".into(), json!(rt.target_trail.len()));
        obj.insert("sprinting".into(), json!(rt.sprinting));
        obj.insert("path_steps_remaining".into(), json!(rt.path_steps_remaining));
        obj.insert("path_failures".into(), json!(rt.consecutive_path_failures));
        obj.insert("floating_ticks".into(), json!(rt.floating_ticks));
        obj.insert("steering_mode".into(), json!(rt.steering_mode));
        obj.insert(
            "self_position".into(),
            rt.last_bot_pos
                .map(|(x, y, z)| json!({ "x": round2(x), "y": round2(y), "z": round2(z) }))
                .unwrap_or(Value::Null),
        );
        obj.insert(
            "target_heading".into(),
            json!([round2(rt.target_heading.0), round2(rt.target_heading.1)]),
        );
        obj.insert(
            "formation_goal".into(),
            rt.last_formation_goal
                .map(|(x, y, z)| json!({ "x": round2(x), "y": round2(y), "z": round2(z) }))
                .unwrap_or(Value::Null),
        );
        // 仅在自己直接看到实时实体且轨迹非空时输出最近 24 个足迹点，供协调器同步给新入队/刚 TP 队友
        let trail_tail: Vec<[f64; 3]> = if rt.target_entity_id.is_some() && !rt.target_trail.is_empty() {
            let len = rt.target_trail.len();
            let skip = len.saturating_sub(24);
            rt.target_trail
                .iter()
                .skip(skip)
                .map(|(x, y, z)| [round2(*x), round2(*y), round2(*z)])
                .collect()
        } else {
            Vec::new()
        };
        obj.insert("target_trail_tail".into(), json!(trail_tail));
    }
    out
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
        "use_external_pos": settings.use_external_pos,
        "formation": settings.formation.as_str(),
        "formation_index": settings.formation_index,
        "formation_total": settings.formation_total,
        "formation_spacing": settings.formation_spacing,
        "trail_points": 0,
        "tpask_interval_ms": settings.tpask_interval_ms,
        "tpask_attempts": 0,
        "last_tpask_age_ms": Value::Null,
        "sneaking_to_unmount": false,
        "unmount_sneak_count": 0,
        "last_unmount_reason": Value::Null,
        "riding_target": false,
        "target_entity_id": Value::Null,
        "target_entity_visible": false,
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

/// 写入来自同组队友 Bot 看到的实时实体坐标与轨迹（仅在自己看不到目标时作为新鲜参考源）。
#[allow(clippy::too_many_arguments)]
pub fn apply_swarm_sync(
    settings: &FollowSettings,
    rt: &mut FollowRuntime,
    player: Option<&str>,
    x: f64,
    y: f64,
    z: f64,
    heading: Option<(f64, f64)>,
    trail_points: Option<&[[f64; 3]]>,
    dimension: Option<String>,
    current_dimension: &str,
    now: Instant,
) -> bool {
    if !settings.enabled || !(x.is_finite() && y.is_finite() && z.is_finite()) {
        return false;
    }
    if let Some(p) = player {
        let p = p.trim();
        if !p.is_empty() && !p.eq_ignore_ascii_case(&settings.player) {
            return false;
        }
    }
    let dim_ok = dimension
        .as_deref()
        .filter(|d| !d.trim().is_empty())
        .map(|d| normalize_dimension(d) == normalize_dimension(current_dimension))
        .unwrap_or(true);
    if !dim_ok {
        return false;
    }
    rt.swarm_target = Some(SwarmTargetSync {
        player: settings.player.clone(),
        x,
        y,
        z,
        heading,
        dimension,
        received_at: now,
    });
    // 自己看不到实时实体且本地轨迹比队友短时，采用队友同步的轨迹与朝向，让 trail 队形即刻齐步
    if rt.target_entity_id.is_none() {
        if let Some(h) = heading {
            let hl = (h.0 * h.0 + h.1 * h.1).sqrt();
            if hl > 1e-4 {
                rt.target_heading = (h.0 / hl, h.1 / hl);
            }
        }
        if let Some(pts) = trail_points {
            if !pts.is_empty() && rt.target_trail.len() + 2 < pts.len() {
                rt.target_trail.clear();
                for pt in pts.iter().take(MAX_TRAIL_POINTS) {
                    if pt[0].is_finite() && pt[1].is_finite() && pt[2].is_finite() {
                        rt.target_trail.push_back((pt[0], pt[1], pt[2]));
                    }
                }
            }
        }
    }
    true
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
            let ext_pos = params
                .get("use_external_pos")
                .or_else(|| params.get("external_pos"))
                .and_then(Value::as_bool);
            settings.configure_external_pos(ext_pos);
            let form = params.get("formation").and_then(Value::as_str);
            let form_idx = params
                .get("formation_index")
                .and_then(Value::as_u64)
                .map(|v| v as u32);
            let form_total = params
                .get("formation_total")
                .and_then(Value::as_u64)
                .map(|v| v as u32);
            let form_spacing = params.get("formation_spacing").and_then(Value::as_f64);
            if let Err(e) = settings.configure_formation(form, form_idx, form_total, form_spacing) {
                return Some(Err(e));
            }
            Some(Ok(offline_status_json(settings)))
        }
        "follow_player_config" | "follow_config" => {
            let form = params.get("formation").and_then(Value::as_str);
            let form_idx = params
                .get("formation_index")
                .and_then(Value::as_u64)
                .map(|v| v as u32);
            let form_total = params
                .get("formation_total")
                .and_then(Value::as_u64)
                .map(|v| v as u32);
            let form_spacing = params.get("formation_spacing").and_then(Value::as_f64);
            if let Err(e) = settings.configure_formation(form, form_idx, form_total, form_spacing) {
                return Some(Err(e));
            }
            if let Some(d) = params
                .get("distance")
                .or_else(|| params.get("stop_distance"))
                .and_then(Value::as_f64)
            {
                if d.is_finite() {
                    settings.stop_distance = d.clamp(1.0, 6.0);
                }
            }
            let tpask = params
                .get("tpask")
                .or_else(|| params.get("use_tpask"))
                .and_then(Value::as_bool);
            let tpask_interval = params.get("tpask_interval_ms").and_then(Value::as_u64);
            settings.configure_tpask(tpask, tpask_interval);
            let ext_pos = params
                .get("use_external_pos")
                .or_else(|| params.get("external_pos"))
                .and_then(Value::as_bool);
            settings.configure_external_pos(ext_pos);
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

fn maybe_emit_follow_state(
    ws_tx: &broadcast::Sender<String>,
    bot_id: &str,
    settings: &FollowSettings,
    rt: &mut FollowRuntime,
    now: Instant,
) {
    let state_changed = rt.last_emit_state != rt.state;
    let interval_ok = rt
        .last_emit_at
        .map(|t| now.saturating_duration_since(t) >= Duration::from_millis(FOLLOW_EVENT_INTERVAL_MS))
        .unwrap_or(true);
    if !state_changed && !interval_ok {
        return;
    }
    rt.last_emit_state = rt.state.clone();
    rt.last_emit_at = Some(now);
    emit_follow_event(
        ws_tx,
        bot_id,
        "follow_state",
        json!({
            "player": settings.player,
            "state": rt.state,
            "riding_target": rt.was_riding_target,
            "formation": settings.formation.as_str(),
            "formation_index": settings.formation_index,
            "formation_total": settings.formation_total,
            "target_source": rt.last_target_source,
            "target_entity_visible": rt.target_entity_id.is_some(),
            "distance": rt.last_distance.map(round2),
            "trail_points": rt.target_trail.len(),
        }),
    );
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

/// 跟随主循环：每个 follow_tick（与 MC 服务端对齐的 50ms / 20Hz）推进一次。
///
/// 返回 `Ok(true)` 表示本 tick 已向服务端发送移动/转头/下蹲/右键包及收尾 `PLAY_TICK_END`，
/// 上层 `action_tick` 应跳过本拍移动包，保证严格每 tick 至多 1 帧移动 + 1 次 `PLAY_TICK_END`。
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
    villager_trade: &mut VillagerTradeStateMachine,
    pos: &mut Position,
    yaw: &mut f32,
    pitch: &mut f32,
    controls: &mut ControlState,
    active_path: &mut Option<(Vec<PathStep>, usize)>,
    stream: &mut McStream,
    self_entity_id: Option<i32>,
    ws_tx: &broadcast::Sender<String>,
    now: Instant,
) -> Result<bool, String> {
    let mut temp_phys = PlayerPhysics::default();
    follow_tick_step_with_physics(
        bot_id,
        self_name,
        dimension,
        settings,
        rt,
        registry,
        entities,
        world,
        inventory,
        villager_trade,
        &mut temp_phys,
        pos,
        yaw,
        pitch,
        controls,
        active_path,
        stream,
        self_entity_id,
        ws_tx,
        now,
    )
    .await
}

#[allow(clippy::too_many_arguments)]
pub async fn follow_tick_step_with_physics(
    bot_id: &str,
    self_name: &str,
    dimension: &str,
    settings: &FollowSettings,
    rt: &mut FollowRuntime,
    registry: &PlayerRegistry,
    entities: &EntityTracker,
    world: &WorldState,
    inventory: &mut InventoryState,
    villager_trade: &mut VillagerTradeStateMachine,
    physics: &mut PlayerPhysics,
    pos: &mut Position,
    yaw: &mut f32,
    pitch: &mut f32,
    controls: &mut ControlState,
    active_path: &mut Option<(Vec<PathStep>, usize)>,
    stream: &mut McStream,
    self_entity_id: Option<i32>,
    ws_tx: &broadcast::Sender<String>,
    now: Instant,
) -> Result<bool, String> {
    if !settings.enabled {
        return Ok(false);
    }
    let _ = self_name;
    let mut sent_tick_end = false;
    rt.last_bot_pos = Some((pos.x, pos.y, pos.z));
    rt.path_steps_remaining = active_path
        .as_ref()
        .map(|(steps, idx)| steps.len().saturating_sub(*idx))
        .unwrap_or(0);

    // 0) 维度变化：旧位置/旧路径全部作废
    let dim_now = normalize_dimension(dimension);
    if rt.last_dimension.as_deref() != Some(dim_now.as_str()) {
        if rt.last_dimension.is_some() {
            rt.target_entity_id = None;
            rt.last_entity_pos = None;
            rt.last_entity_at = None;
            rt.swarm_target = None;
            rt.last_target_pos = None;
            rt.last_target_pos_at = None;
            rt.last_resolved_pos = None;
            rt.last_formation_goal = None;
            rt.last_distance = None;
            rt.last_replan_at = None;
            rt.last_path_goal = None;
            rt.riding_missing_since = None;
            rt.in_formation_settled = false;
            rt.target_trail.clear();
            if controls.sneak {
                controls.sneak = false;
                let _ = stream
                    .send_packet(
                        pkt::PLAY_PLAYER_INPUT,
                        &encode_player_input(controls.to_input_flags()),
                    )
                    .await;
                let _ = stream.send_packet(pkt::PLAY_TICK_END, &[]).await;
                sent_tick_end = true;
            }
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
            } else if settings.formation.is_riding_mode()
                && rt
                    .last_interact_at
                    .map(|t| now.saturating_duration_since(t) <= Duration::from_secs(2))
                    .unwrap_or(false)
            {
                // 兼容服务端把玩家挂载到辅助载具实体（如隐形 armor_stand / 叠罗汉上层玩家）
                rt.riding_target_id = Some(v);
            }
        }
    }
    let riding_target = rt.riding_target_id.is_some() && current_vehicle == rt.riding_target_id;
    if riding_target {
        if !rt.was_riding_target {
            rt.was_riding_target = true;
            rt.riding_since = Some(now);
            rt.riding_missing_since = None;
            rt.mount_count += 1;
            rt.hand_probe_attempts = 0;
            rt.dismounted_at = None;
            rt.last_error = None;
            emit_follow_event(
                ws_tx,
                bot_id,
                "follow_mounted",
                json!({ "player": settings.player, "vehicle_id": current_vehicle, "mount_count": rt.mount_count }),
            );
        }
        stop_movement(stream, controls, active_path).await?;
        if let Some(e) = find_player_entity(entities, registry, &settings.player, self_entity_id) {
            rt.riding_missing_since = None;
            // 检测目标在骑乘期间瞬间传送很远：服务器 Bug 会导致 Bot 飘在空中，必须先蹲下恢复站立再 /tpask。
            let jumped_far = rt
                .last_entity_pos
                .map(|(lx, ly, lz)| {
                    ((e.x - lx).powi(2) + (e.y - ly).powi(2) + (e.z - lz).powi(2)).sqrt()
                        > TELEPORT_JUMP_THRESHOLD
                })
                .unwrap_or(false);
            rt.target_entity_id = Some(e.id);
            rt.last_entity_pos = Some((e.x, e.y, e.z));
            rt.last_entity_at = Some(now);
            rt.record_trail_point((e.x, e.y, e.z));
            rt.last_target_pos = Some((e.x, e.y, e.z));
            rt.last_target_pos_at = Some(now);
            rt.last_resolved_pos = Some((e.x, e.y, e.z));
            rt.last_target_source = "entity".to_string();
            if jumped_far {
                rt.was_riding_target = false;
                rt.riding_target_id = None;
                rt.riding_vehicle_id = None;
                rt.riding_since = None;
                villager_trade.in_vehicle = false;
                villager_trade.vehicle_id = None;
                rt.dismount_count += 1;
                rt.dismounted_at = Some(now);
                rt.request_unmount_sneak("target_teleported_far");
                emit_follow_event(
                    ws_tx,
                    bot_id,
                    "follow_dismounted",
                    json!({
                        "player": settings.player,
                        "dismount_count": rt.dismount_count,
                        "reason": "target_teleported_far",
                    }),
                );
            } else {
                rt.state = "riding".to_string();
                physics.reset_velocity();
                pos.x = e.x;
                pos.y = e.y;
                pos.z = e.z;
                rt.last_bot_pos = Some((pos.x, pos.y, pos.z));
                rt.last_distance = Some(0.0);
                maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
                return Ok(sent_tick_end);
            }
        } else {
            // 骑乘时目标实体消失：多半是目标直接传送走导致服务器没清乘客，短暂宽限后立即先蹲下再传送。
            let missing_since = *rt.riding_missing_since.get_or_insert(now);
            if now.saturating_duration_since(missing_since)
                >= Duration::from_millis(RIDING_MISSING_GRACE_MS)
                || rt.need_sneak_before_tpask
            {
                rt.was_riding_target = false;
                rt.riding_target_id = None;
                rt.riding_vehicle_id = None;
                rt.riding_since = None;
                villager_trade.in_vehicle = false;
                villager_trade.vehicle_id = None;
                rt.dismount_count += 1;
                rt.dismounted_at = Some(now);
                rt.request_unmount_sneak("target_vanished_while_riding");
                emit_follow_event(
                    ws_tx,
                    bot_id,
                    "follow_dismounted",
                    json!({
                        "player": settings.player,
                        "dismount_count": rt.dismount_count,
                        "reason": "target_vanished_while_riding",
                    }),
                );
            } else {
                rt.state = "riding".to_string();
                rt.last_bot_pos = Some((pos.x, pos.y, pos.z));
                rt.last_distance = Some(0.0);
                maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
                return Ok(sent_tick_end);
            }
        }
    } else if rt.was_riding_target {
        // 目标蹲下（或瞬移/其它原因）导致乘客被清空
        rt.was_riding_target = false;
        rt.riding_target_id = None;
        rt.riding_since = None;
        rt.riding_missing_since = None;
        rt.dismount_count += 1;
        rt.dismounted_at = Some(now);
        rt.state = "dismounted".to_string();
        rt.last_error = None;
        stop_movement(stream, controls, active_path).await?;
        let far_or_missing =
            match find_player_entity(entities, registry, &settings.player, self_entity_id) {
                None => true,
                Some(e) => {
                    ((e.x - pos.x).powi(2) + (e.y - pos.y).powi(2) + (e.z - pos.z).powi(2)).sqrt()
                        > TELEPORT_JUMP_THRESHOLD
                }
            };
        if far_or_missing {
            rt.request_unmount_sneak("dismounted_target_far");
        }
        emit_follow_event(
            ws_tx,
            bot_id,
            "follow_dismounted",
            json!({
                "player": settings.player,
                "dismount_count": rt.dismount_count,
                "need_sneak": rt.need_sneak_before_tpask,
            }),
        );
    }

    // 1.5) 先蹲下恢复站立状态机（修复服务器 Bug：骑在玩家头上时玩家瞬移走会导致 Bot 飘在天上，必须 shift 一下再传送）
    if rt.need_sneak_before_tpask || !matches!(rt.sneak_phase, UnmountSneakPhase::None) {
        if let Some(e) = find_player_entity(entities, registry, &settings.player, self_entity_id) {
            rt.last_distance = Some(
                ((pos.x - e.x).powi(2) + (pos.y - e.y).powi(2) + (pos.z - e.z).powi(2)).sqrt(),
            );
            rt.last_resolved_pos = Some((e.x, e.y, e.z));
        }
        stop_movement(stream, controls, active_path).await?;
        match rt.sneak_phase {
            UnmountSneakPhase::None => {
                controls.sneak = true;
                stream
                    .send_packet(
                        pkt::PLAY_PLAYER_INPUT,
                        &encode_player_input(controls.to_input_flags()),
                    )
                    .await
                    .map_err(|e| e.to_string())?;
                let _ = stream.send_packet(pkt::PLAY_TICK_END, &[]).await;
                sent_tick_end = true;
                rt.sneak_phase = UnmountSneakPhase::Sneaking { since: now };
                rt.state = "unmounting_sneak".to_string();
                rt.last_error = Some("检测到目标瞬移或脱离骑乘，先蹲下（Shift）恢复站立".to_string());
                maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
                return Ok(sent_tick_end);
            }
            UnmountSneakPhase::Sneaking { since } => {
                if now.saturating_duration_since(since)
                    >= Duration::from_millis(UNMOUNT_SNEAK_HOLD_MS)
                {
                    controls.sneak = false;
                    stream
                        .send_packet(
                            pkt::PLAY_PLAYER_INPUT,
                            &encode_player_input(controls.to_input_flags()),
                        )
                        .await
                        .map_err(|e| e.to_string())?;
                    let _ = stream.send_packet(pkt::PLAY_TICK_END, &[]).await;
                    sent_tick_end = true;
                    rt.sneak_phase = UnmountSneakPhase::Standing { since: now };
                    rt.state = "unmounting_stand".to_string();
                    rt.last_error = Some("已松开蹲下，等待恢复站立后传送".to_string());
                } else {
                    rt.state = "unmounting_sneak".to_string();
                }
                maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
                return Ok(sent_tick_end);
            }
            UnmountSneakPhase::Standing { since } => {
                if now.saturating_duration_since(since)
                    < Duration::from_millis(UNMOUNT_STAND_WAIT_MS)
                {
                    rt.state = "unmounting_stand".to_string();
                    maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
                    return Ok(sent_tick_end);
                }
                rt.sneak_phase = UnmountSneakPhase::None;
                rt.need_sneak_before_tpask = false;
                rt.unmount_sneak_count += 1;
                villager_trade.in_vehicle = false;
                villager_trade.vehicle_id = None;
                rt.last_error = None;
                emit_follow_event(
                    ws_tx,
                    bot_id,
                    "follow_unmount_sneak",
                    json!({
                        "player": settings.player,
                        "reason": rt.last_unmount_reason,
                        "unmount_sneak_count": rt.unmount_sneak_count,
                    }),
                );
                // 完成蹲下起身后立即继续往下走（若目标不在视野会直接发出 /tpask）
            }
        }
    }

    // 1.6) 浮空重力检测：当脚下区块已加载且为空气/无支撑、无路径且不在骑乘中时，
    // 逐步合法下落到地面；避免像断骑后卡在空中 y=63.9 导致 A* 起点永远 unreachable！
    if world.enabled && world.loaded_chunk_count() > 0 && active_path.is_none() && !sent_tick_end {
        let bx = pos.x.floor() as i32;
        let bz = pos.z.floor() as i32;
        let below_y = (pos.y - 0.1).floor() as i32;
        if let (Some(below), Some(feet)) = (
            world.get_block_info(bx, below_y, bz),
            world.get_block_info(bx, pos.y.floor() as i32, bz),
        ) {
            let in_liquid = below.name.contains("water")
                || below.name.contains("lava")
                || feet.name.contains("water")
                || feet.name.contains("lava");
            let on_ground_now = below.solid || below.name.contains("ladder") || below.name.contains("vine") || in_liquid;
            if on_ground_now {
                rt.floating_ticks = 0;
            } else {
                rt.floating_ticks = rt.floating_ticks.saturating_add(1);
                if rt.floating_ticks == FLOATING_UNMOUNT_TICKS && settings.use_tpask {
                    // 持续浮空可能是服务端残存骑乘 Bug，发一次 shift 解除
                    rt.request_unmount_sneak("floating_in_air");
                    maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
                    return Ok(sent_tick_end);
                }
                let fall_ctrl = ControlState::default();
                physics.step_tick(world, pos, *yaw, &fall_ctrl, false);
                rt.last_bot_pos = Some((pos.x, pos.y, pos.z));
                let _ = stream
                    .send_packet(
                        pkt::PLAY_POSITION_LOOK,
                        &encode_position_look(
                            pos.x,
                            pos.y,
                            pos.z,
                            *yaw,
                            *pitch,
                            movement_flags(physics.on_ground, physics.horizontal_collision),
                        ),
                    )
                    .await;
                let _ = stream.send_packet(pkt::PLAY_TICK_END, &[]).await;
                sent_tick_end = true;
            }
        }
    }

    // 2) 解析目标实体与目标坐标（优先使用游戏内实时实体坐标）
    let target_entity = find_player_entity(entities, registry, &settings.player, self_entity_id);
    if let Some(e) = target_entity.as_ref() {
        let jumped_far = rt
            .last_entity_pos
            .map(|(lx, ly, lz)| {
                ((e.x - lx).powi(2) + (e.y - ly).powi(2) + (e.z - lz).powi(2)).sqrt()
                    > TELEPORT_JUMP_THRESHOLD
            })
            .unwrap_or(false);
        rt.target_entity_id = Some(e.id);
        rt.last_entity_pos = Some((e.x, e.y, e.z));
        rt.last_entity_at = Some(now);
        rt.record_trail_point((e.x, e.y, e.z));
        rt.last_target_pos = Some((e.x, e.y, e.z));
        rt.last_target_pos_at = Some(now);
        if jumped_far && villager_trade.in_vehicle {
            villager_trade.in_vehicle = false;
            villager_trade.vehicle_id = None;
            rt.request_unmount_sneak("entity_jumped_while_in_vehicle");
            maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
            return Ok(sent_tick_end);
        }
        if jumped_far {
            // 目标瞬移：旧路径与失败退避立即作废，防止继续走去旧坐标打转
            *active_path = None;
            rt.last_replan_at = None;
            rt.last_path_goal = None;
            rt.in_formation_settled = false;
            rt.consecutive_path_failures = 0;
            rt.path_failed_since = None;
            rt.partial_best_dist = None;
            rt.partial_progress_at = None;
        }
    } else {
        rt.target_entity_id = None;
    }
    // 目标不在实体视野（看不到玩家实体）→ 确认非载具状态后定期 /tpask 请求传送过去
    let target_visible = target_entity.is_some();
    if !target_visible {
        if villager_trade.in_vehicle && settings.use_tpask {
            villager_trade.in_vehicle = false;
            villager_trade.vehicle_id = None;
            rt.request_unmount_sneak("in_vehicle_before_tpask");
            maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
            return Ok(sent_tick_end);
        }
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
                    "reason": "target_out_of_view",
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
        // 1) 仅当队友 `swarm` 坐标与本 Bot 较近（水平 <= 20m, |dy| <= 10m）且尚未连续寻路失败时才用于过渡走位，
        //    绝不用远距 swarm 坐标阻断 /tpask 或拖着掉队 Bot 跑 A*！
        if let Some(sw) = rt.swarm_target.as_ref() {
            if sw.player.eq_ignore_ascii_case(&settings.player)
                && rt.consecutive_path_failures < 2
                && now.saturating_duration_since(sw.received_at)
                    <= Duration::from_millis(SWARM_POS_TTL_MS)
            {
                let dim_ok = sw
                    .dimension
                    .as_deref()
                    .filter(|d| !d.trim().is_empty())
                    .map(|d| normalize_dimension(d) == normalize_dimension(dimension))
                    .unwrap_or(true);
                let hdist = ((pos.x - sw.x).powi(2) + (pos.z - sw.z).powi(2)).sqrt();
                let vdist = (pos.y - sw.y).abs();
                if dim_ok && hdist <= SWARM_MAX_WALK_DIST && vdist <= SWARM_MAX_WALK_DY {
                    target_pos = Some((sw.x, sw.y, sw.z));
                    source = "swarm";
                }
            }
        }
        // 2) 仅当目标刚从游戏内视野短暂消失、且尚未进入 /tpask 等待时，短时间保留真实实体最后位置
        let waiting_tpask = settings.use_tpask && rt.last_tpask_at.is_some();
        if target_pos.is_none() && !waiting_tpask {
            if let (Some(p), Some(t)) = (rt.last_entity_pos, rt.last_entity_at) {
                if now.saturating_duration_since(t) <= Duration::from_millis(LAST_TARGET_POS_TTL_MS)
                {
                    target_pos = Some(p);
                    source = "last_known";
                }
            }
        }
        // 3) BlueMap 外部坐标：仅在用户显式启用 use_external_pos 时作为远距引导，避免延迟造成原地打转
        if target_pos.is_none() && settings.use_external_pos {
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
                    } else {
                        rt.last_error = Some(format!(
                            "外部坐标维度 {} 与当前维度 {} 不一致",
                            ext.dimension.as_deref().unwrap_or("?"),
                            dimension
                        ));
                    }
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
            "目标在线，但不在实体追踪范围内（可开启 /tpask 或等队友共享坐标）"
                .to_string()
        } else {
            "在线玩家列表中未找到目标玩家".to_string()
        });
        rt.last_distance = None;
        rt.last_formation_goal = None;
        rt.in_formation_settled = false;
        stop_movement(stream, controls, active_path).await?;
        rt.last_bot_pos = Some((pos.x, pos.y, pos.z));
        maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
        return Ok(sent_tick_end);
    };

    let dist = ((pos.x - tx).powi(2) + (pos.y - ty).powi(2) + (pos.z - tz).powi(2)).sqrt();
    let dy_abs = (pos.y - ty).abs();
    rt.last_distance = Some(dist);
    rt.last_bot_pos = Some((pos.x, pos.y, pos.z));

    // 2.5) 主动 /tpask 兜底：即使目标实体仍在 64 格视野内，只要直线过远(>36m)、垂直落差过大(>12m)、
    //      连续寻路失败(>=3次或>=1.5s)、或 partial 寻路停滞(>=2.5s)，立即发起 /tpask 摆脱卡死！
    if settings.use_tpask && target_visible {
        let too_far = dist > FORCE_TPASK_DIST || dy_abs > FORCE_TPASK_DY;
        let path_broken = rt.consecutive_path_failures >= TPASK_AFTER_PATH_FAILS
            || rt
                .path_failed_since
                .map(|t| now.saturating_duration_since(t) >= Duration::from_millis(TPASK_AFTER_PATH_FAIL_MS))
                .unwrap_or(false);
        let partial_stalled = rt.state == "pathing_partial"
            && rt
                .partial_progress_at
                .map(|t| now.saturating_duration_since(t) >= Duration::from_millis(TPASK_AFTER_PARTIAL_STALL_MS))
                .unwrap_or(false);
        if too_far || path_broken || partial_stalled {
            let reason = if too_far {
                "too_far_or_vertical_gap"
            } else if path_broken {
                "path_unreachable"
            } else {
                "partial_path_stalled"
            };
            if villager_trade.in_vehicle {
                villager_trade.in_vehicle = false;
                villager_trade.vehicle_id = None;
                rt.request_unmount_sneak("in_vehicle_before_tpask");
                maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
                return Ok(sent_tick_end);
            }
            if maybe_send_tpask(stream, settings, rt, registry, now).await? {
                emit_follow_event(
                    ws_tx,
                    bot_id,
                    "follow_tpask",
                    json!({
                        "player": settings.player,
                        "tpask_attempts": rt.tpask_attempts,
                        "command": format!("tpask {}", settings.player),
                        "reason": reason,
                        "distance": round2(dist),
                        "dy": round2(dy_abs),
                    }),
                );
                if too_far || path_broken {
                    stop_movement(stream, controls, active_path).await?;
                    rt.state = "tpask_requested".to_string();
                    rt.last_error = Some(format!(
                        "距目标过远或无法寻路到达（{:.1}m, Δy={:.1}），已发送 /tpask {} 请求传送",
                        dist, dy_abs, settings.player
                    ));
                    maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
                    return Ok(sent_tick_end);
                }
            }
        }
    }

    // 队形模式（trail / crowd / line / v_shape）：不右键坐头，平滑走位到目标队形槽位并面向目标
    let is_formation = !settings.formation.is_riding_mode();
    let real_or_swarm = source == "entity" || source == "swarm";
    let (move_tx, move_ty, move_tz) = if is_formation && real_or_swarm {
        let raw_goal = compute_formation_goal(
            settings.formation,
            (tx, ty, tz),
            rt.target_heading,
            &rt.target_trail,
            settings.formation_index,
            settings.formation_total,
            settings.formation_spacing,
        );
        snap_to_standable(world, raw_goal, (tx, ty, tz))
    } else {
        (tx, ty, tz)
    };
    rt.last_formation_goal = Some((move_tx, move_ty, move_tz));
    let move_dist = ((pos.x - move_tx).powi(2)
        + (pos.y - move_ty).powi(2)
        + (pos.z - move_tz).powi(2))
    .sqrt();

    if is_formation {
        // 关键修复：A* 只能落在方块中心 (floor+0.5)，与浮点目标最大偏差 sqrt(0.5^2+0.5^2)=0.707m；
        // 旧 arrive_dist=0.65m 会导致 Bot 永远算不到位、疯狂重算 A*！现改为 0.95/1.05 + 0.45 滞回。
        let enter_dist = if matches!(settings.formation, FollowFormation::Crowd) {
            1.05
        } else {
            0.95
        };
        let exit_dist = enter_dist + FORMATION_HYSTERESIS_PAD;
        let settled = if rt.in_formation_settled {
            move_dist <= exit_dist
        } else {
            move_dist <= enter_dist
        };
        rt.in_formation_settled = settled && real_or_swarm;
        if rt.in_formation_settled {
            stop_movement(stream, controls, active_path).await?;
            rt.last_progress_pos = None;
            rt.last_progress_at = None;
            let ang = (tx, ty + 1.6, tz);
            let (nyaw, npitch) = compute_look_yaw_pitch((pos.x, pos.y + 1.62, pos.z), ang);
            if !sent_tick_end && ((nyaw - *yaw).abs() > 4.0 || (npitch - *pitch).abs() > 4.0) {
                *yaw = nyaw;
                *pitch = npitch;
                let _ = stream
                    .send_packet(
                        pkt::PLAY_LOOK,
                        &encode_look(nyaw, npitch, movement_flags(true, false)),
                    )
                    .await;
                let _ = stream.send_packet(pkt::PLAY_TICK_END, &[]).await;
                sent_tick_end = true;
            }
            rt.state = "in_formation".to_string();
            rt.last_error = None;
            maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
            return Ok(sent_tick_end);
        }
    } else if dist <= settings.stop_distance {
        // 3) 进入交互距离：停步 → 切空手 → 右键目标（同一 TCP 流内顺序保证，切槽后同拍即可右键）
        stop_movement(stream, controls, active_path).await?;
        rt.last_progress_pos = None;
        rt.last_progress_at = None;
        let Some(tid) = rt.target_entity_id else {
            rt.state = "target_entity_missing".to_string();
            rt.last_error = Some(
                if source == "swarm" {
                    "已同步队友实时坐标，等待目标实体进入视野"
                } else {
                    "已在目标附近，但目标实体尚未进入追踪范围，等待实体生成"
                }
                .to_string(),
            );
            maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
            return Ok(sent_tick_end);
        };
        if rt.pause_interact {
            rt.state = "paused_for_eat".to_string();
            rt.last_error = None;
            maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
            return Ok(sent_tick_end);
        }
        match plan_empty_hand(inventory) {
            EmptyHandPlan::NotSynced => {
                rt.state = "waiting_inventory".to_string();
                rt.last_error = Some("背包内容尚未同步，暂不能确认主手是否为空".to_string());
                maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
                return Ok(sent_tick_end);
            }
            EmptyHandPlan::SwitchHotbar(idx) => {
                stream
                    .send_packet(pkt::PLAY_HELD_ITEM_SLOT_CS, &write_held_item_packet(idx))
                    .await
                    .map_err(|e| e.to_string())?;
                // 同一条 TCP 流内顺序有保证：先切槽再 use_entity 是安全的，省掉一拍空等
                inventory.held_slot = idx;
                rt.hand_probe_attempts = 0;
                rt.last_hand_action_at = Some(now);
            }
            EmptyHandPlan::MoveHeldToMain(slot) => {
                let throttle_ok = rt
                    .last_hand_action_at
                    .map(|t| now.saturating_duration_since(t) >= Duration::from_millis(200))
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
                maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
                return Ok(sent_tick_end);
            }
            EmptyHandPlan::NoEmptySlot => {
                rt.state = "no_empty_slot".to_string();
                rt.last_error =
                    Some("快捷栏与主背包均已满，无法切到空手（不自动丢弃物品）".to_string());
                maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
                return Ok(sent_tick_end);
            }
            EmptyHandPlan::AlreadyEmpty => {
                // 若当前手持槽其实处于未知状态（component_partial 导致未解码，如 rust-002），
                // 上次右键未成功上车时立即轮换到下一个非已知占用的快捷栏槽探测真实空手！
                let cur_slot = 36i16 + inventory.held_slot.min(8) as i16;
                if inventory.is_slot_unknown(cur_slot) && rt.hand_probe_attempts >= 1 {
                    let probe_ready = rt
                        .last_interact_at
                        .map(|t| now.saturating_duration_since(t) >= Duration::from_millis(settings.interact_interval_ms.max(150)))
                        .unwrap_or(true);
                    if probe_ready {
                        if let Some(next_idx) = pick_next_hotbar_probe(inventory) {
                            stream
                                .send_packet(pkt::PLAY_HELD_ITEM_SLOT_CS, &write_held_item_packet(next_idx))
                                .await
                                .map_err(|e| e.to_string())?;
                            inventory.held_slot = next_idx;
                            rt.hand_probe_attempts = 0;
                            rt.last_hand_action_at = Some(now);
                        }
                    }
                }
            }
        }
        // 多 Bot 叠罗汉错峰：避免同一毫秒多个 Bot 齐发右键撞包
        let stagger_ms = if settings.formation_total > 1 {
            (settings.formation_index % 4) as u64 * 90
        } else {
            0
        };
        let interval = Duration::from_millis(
            settings.interact_interval_ms.max(150).saturating_add(stagger_ms),
        );
        if rt
            .last_interact_at
            .map(|t| now.saturating_duration_since(t) < interval)
            .unwrap_or(false)
        {
            // 等待冷却期间保持平滑面向目标，避免视角僵硬或突然甩头
            let ang = target_entity
                .as_ref()
                .map(|e| (e.x, e.y + 1.6, e.z))
                .unwrap_or((tx, ty + 1.6, tz));
            let (nyaw, npitch) = compute_look_yaw_pitch((pos.x, pos.y + 1.62, pos.z), ang);
            if !sent_tick_end && ((nyaw - *yaw).abs() > 4.0 || (npitch - *pitch).abs() > 4.0) {
                *yaw = nyaw;
                *pitch = npitch;
                let _ = stream
                    .send_packet(
                        pkt::PLAY_LOOK,
                        &encode_look(nyaw, npitch, movement_flags(true, false)),
                    )
                    .await;
                let _ = stream.send_packet(pkt::PLAY_TICK_END, &[]).await;
                sent_tick_end = true;
            }
            rt.state = "in_range_waiting".to_string();
            rt.last_error = None;
            maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
            return Ok(sent_tick_end);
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
        let interact = encode_use_entity_interact(tid, 0, false);
        stream
            .send_packet(pkt::PLAY_USE_ENTITY, &interact)
            .await
            .map_err(|e| e.to_string())?;
        let _ = stream.send_packet(pkt::PLAY_PUNCH, &[]).await;
        // 统一在本帧末尾发 1 次 PLAY_TICK_END，严禁在同一服务端 tick 内发两次 tick_end
        let _ = stream.send_packet(pkt::PLAY_TICK_END, &[]).await;
        sent_tick_end = true;
        rt.last_interact_at = Some(now);
        rt.interact_attempts += 1;
        rt.hand_probe_attempts = rt.hand_probe_attempts.saturating_add(1);
        rt.state = "interacting".to_string();
        rt.last_error = None;
        maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
        return Ok(sent_tick_end);
    }

    // 4) 距离 > stop_distance：优先 0ms 开阔地直线直追（20Hz 丝滑跟跑 + 队友防重叠），有墙/坑才切 A* 绕障！
    if source == "external" && dist <= 4.0 {
        // 外部 BlueMap 坐标延迟大，已经到附近却仍未见到实体时不要反复重算打转
        stop_movement(stream, controls, active_path).await?;
        rt.steering_mode = "idle".to_string();
        rt.state = "target_entity_missing".to_string();
        rt.last_error = Some("已到外部坐标附近，但目标实体不在游戏视野，等待实体出现或 /tpask".to_string());
        maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
        return Ok(sent_tick_end);
    }
    if !world.enabled {
        rt.steering_mode = "idle".to_string();
        rt.state = "waiting_world".to_string();
        rt.last_error = Some("世界区块解码未启用，无法寻路（请开启 enable_world）".to_string());
        maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
        return Ok(sent_tick_end);
    }
    if world.loaded_chunk_count() == 0 {
        rt.steering_mode = "idle".to_string();
        rt.state = "waiting_chunks".to_string();
        rt.last_error = Some("已加载区块为 0，等待服务端发送区块".to_string());
        maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
        return Ok(sent_tick_end);
    }

    // 4.1) 实时开阔地直追快路径（仅在无有效绕障 A* 路径时，且距离 <= 18m / |dy| <= 3.5m）
    if !sent_tick_end && active_path.is_none() && real_or_swarm {
        let want_sprint = move_dist > 3.2;
        if want_sprint != rt.sprinting {
            if let Some(eid) = self_entity_id {
                let act = if want_sprint { 1 } else { 2 };
                let _ = stream
                    .send_packet(
                        pkt::PLAY_ENTITY_ACTION,
                        &encode_entity_action(eid, act, 0),
                    )
                    .await;
            }
            rt.sprinting = want_sprint;
        }
        if let Some((nyaw, npitch, need_jump)) = compute_direct_steer_inputs(
            world,
            entities,
            registry,
            self_entity_id,
            rt.target_entity_id,
            physics,
            (pos.x, pos.y, pos.z),
            (move_tx, move_ty, move_tz),
        ) {
            *yaw = nyaw;
            *pitch = npitch;
            let mut steer_ctrl = ControlState::default();
            steer_ctrl.forward = true;
            steer_ctrl.jump = need_jump;
            physics.step_tick(world, pos, *yaw, &steer_ctrl, rt.sprinting);
            let mv = encode_position_look(
                pos.x,
                pos.y,
                pos.z,
                *yaw,
                *pitch,
                movement_flags(physics.on_ground, physics.horizontal_collision),
            );
            let _ = stream.send_packet(pkt::PLAY_POSITION_LOOK, &mv).await;
            let _ = stream.send_packet(pkt::PLAY_TICK_END, &[]).await;
            sent_tick_end = true;
            rt.last_bot_pos = Some((pos.x, pos.y, pos.z));
            rt.consecutive_path_failures = 0;
            rt.path_failed_since = None;
            rt.steering_mode = "direct".to_string();
            rt.state = "pathing".to_string();
            rt.last_error = None;
            maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
            return Ok(sent_tick_end);
        }
    }

    // 4.2) 障碍/复杂地形 → A* 绕障 + 视线拉直平滑（仅在目标偏移 >= 2 格/路径空/卡住时重算）
    let mut stuck = false;
    if active_path.is_some() {
        match (rt.last_progress_pos, rt.last_progress_at) {
            (Some((px, _py, pz)), Some(pt)) => {
                let moved = ((pos.x - px).powi(2) + (pos.z - pz).powi(2)).sqrt();
                if moved >= 0.25 {
                    rt.last_progress_pos = Some((pos.x, pos.y, pos.z));
                    rt.last_progress_at = Some(now);
                } else if now.saturating_duration_since(pt) >= Duration::from_millis(STUCK_REPLAN_MS) {
                    stuck = true;
                    rt.last_progress_pos = Some((pos.x, pos.y, pos.z));
                    rt.last_progress_at = Some(now);
                }
            }
            _ => {
                rt.last_progress_pos = Some((pos.x, pos.y, pos.z));
                rt.last_progress_at = Some(now);
            }
        }
    } else {
        rt.last_progress_pos = None;
        rt.last_progress_at = None;
    }

    let gx = move_tx.floor() as i32;
    let gy = move_ty.floor() as i32;
    let gz = move_tz.floor() as i32;
    let base_interval_ms = settings.replan_interval_ms.max(200);
    // 寻路失败时指数退避（450ms -> 900ms -> 1800ms 上限 2000ms），严禁狂算 A* 堵死 Tokio！
    let effective_interval_ms = if rt.consecutive_path_failures > 0 {
        let mult = 1u64 << (rt.consecutive_path_failures.min(3) - 1);
        (450u64.saturating_mul(mult)).min(PATH_FAIL_MAX_BACKOFF_MS).max(base_interval_ms)
    } else {
        base_interval_ms
    };
    let interval = Duration::from_millis(effective_interval_ms);
    let elapsed_ok = rt
        .last_replan_at
        .map(|t| now.saturating_duration_since(t) >= interval)
        .unwrap_or(true);
    let goal_changed = match rt.last_path_goal {
        None => true,
        Some(g) => (g.0 - gx).abs() >= 2 || (g.1 - gy).abs() >= 2 || (g.2 - gz).abs() >= 2,
    };
    let need_replan = (active_path.is_none() && elapsed_ok) || (elapsed_ok && goal_changed) || stuck;
    if need_replan {
        let raw_start = (
            pos.x.floor() as i32,
            pos.y.floor() as i32,
            pos.z.floor() as i32,
        );
        let start = snap_start_to_ground(world, raw_start.0, raw_start.1, raw_start.2);
        // 队形模式或近距离时收紧 goal_range=0，配合 0.95/1.05 滞回既整齐又绝不抽搐
        let goal_range = if is_formation || move_dist <= 4.0 {
            0
        } else {
            ((settings.stop_distance.floor() as i32) - 1).clamp(0, 2)
        };
        let goal = PathGoal::Near(gx, gy, gz, goal_range);
        let mut pcfg = PathConfig::default();
        pcfg.max_iterations = FOLLOW_PATH_MAX_ITERATIONS;
        pcfg.timeout_ms = FOLLOW_PATH_TIMEOUT_MS;
        let pr = find_path(world, start, &goal, &pcfg);
        rt.last_replan_at = Some(now);
        rt.path_replans += 1;
        rt.last_path_goal = Some((gx, gy, gz));
        if (pr.found || pr.partial) && !pr.steps.is_empty() {
            rt.consecutive_path_failures = 0;
            rt.path_failed_since = None;
            let smoothed = smooth_path(world, pr.steps);
            // 跳过已经贴近或经过的起始步，消除重算时的回退顿挫
            let mut start_idx = 0usize;
            while start_idx + 1 < smoothed.len() {
                let st = &smoothed[start_idx];
                let dsq = (st.x as f64 + 0.5 - pos.x).powi(2)
                    + (st.z as f64 + 0.5 - pos.z).powi(2);
                if dsq < 0.36 && (st.y as f64 - pos.y).abs() < 0.65 {
                    start_idx += 1;
                } else {
                    break;
                }
            }
            *active_path = Some((smoothed, start_idx));
            rt.steering_mode = "astar".to_string();
            rt.path_steps_remaining = active_path
                .as_ref()
                .map(|(s, i)| s.len().saturating_sub(*i))
                .unwrap_or(0);
            if pr.found {
                rt.state = "pathing".to_string();
                rt.last_error = None;
                rt.partial_best_dist = None;
                rt.partial_progress_at = None;
            } else {
                rt.state = "pathing_partial".to_string();
                rt.last_error = Some(format!(
                    "目标较远/区块未加载，先走部分路径（{}），若停滞将自动 /tpask",
                    pr.reason
                ));
                match rt.partial_best_dist {
                    Some(best) if dist < best - 1.0 => {
                        rt.partial_best_dist = Some(dist);
                        rt.partial_progress_at = Some(now);
                    }
                    None => {
                        rt.partial_best_dist = Some(dist);
                        rt.partial_progress_at = Some(now);
                    }
                    _ => {}
                }
            }
        } else if pr.already_there {
            rt.consecutive_path_failures = 0;
            rt.path_failed_since = None;
            rt.partial_best_dist = None;
            rt.partial_progress_at = None;
            rt.steering_mode = "idle".to_string();
            rt.state = if is_formation {
                rt.in_formation_settled = true;
                "in_formation".to_string()
            } else {
                "in_range_waiting".to_string()
            };
            rt.last_error = None;
        } else {
            rt.consecutive_path_failures = rt.consecutive_path_failures.saturating_add(1);
            rt.path_failed_since.get_or_insert(now);
            rt.steering_mode = "idle".to_string();
            rt.state = "path_failed".to_string();
            rt.last_error = Some(format!(
                "寻路失败({}次): {}（将退避重试或自动 /tpask）",
                rt.consecutive_path_failures, pr.reason
            ));
            *active_path = None;
        }
    } else if active_path.is_none() {
        rt.state = if rt.consecutive_path_failures > 0 {
            "path_failed".to_string()
        } else {
            "path_waiting".to_string()
        };
    } else if !rt.state.starts_with("pathing") {
        rt.state = "pathing".to_string();
    }
    maybe_emit_follow_state(ws_tx, bot_id, settings, rt, now);
    Ok(sent_tick_end)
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
    fn test_plan_empty_hand_partial_inventory_prefers_confirmed_and_probes_unknown() {
        // 模拟 rust-006：36..=39 已知占用，40 为带组件的地图，41..=44 未知；手持 3 (slot 39)
        let mut inv = inv_with(&[
            (36, "oak_planks"),
            (37, "bone"),
            (38, "rotten_flesh"),
            (39, "cooked_porkchop"),
            (40, "filled_map"),
        ]);
        inv.held_slot = 3;
        for s in 41..=44i16 {
            inv.unknown_slots.insert(s);
        }
        assert_eq!(plan_empty_hand(&inv), EmptyHandPlan::SwitchHotbar(5));

        // 若 44 已通过 set_slot 确认为空，应优先切到确认空槽 8 (slot 44) 而非未知槽 5
        inv.unknown_slots.remove(&44);
        assert_eq!(plan_empty_hand(&inv), EmptyHandPlan::SwitchHotbar(8));

        // 模拟 rust-002：36/37 已知占用（37 为带组件头盔），38..=44 全未知，当前手持 4 (slot 40 实际可能是猪排)
        let mut inv2 = inv_with(&[(36, "rotten_flesh"), (37, "leather_helmet")]);
        inv2.held_slot = 4;
        for s in 38..=44i16 {
            inv2.unknown_slots.insert(s);
        }
        // pick_next_hotbar_probe 应从 4 -> 5 开始，跳过已知占用的 0 和 1
        assert_eq!(pick_next_hotbar_probe(&inv2), Some(5));
        inv2.held_slot = 8;
        assert_eq!(pick_next_hotbar_probe(&inv2), Some(2));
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
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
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
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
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
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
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
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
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
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, Instant::now(),
        )
        .await
        .unwrap();
        // 同一 TCP 流保证顺序：切空手后同拍直接发出右键，消除多余空等 tick
        assert_eq!(rt.state, "interacting");
        assert_eq!(inventory.held_slot, 1);
        assert_eq!(rt.interact_attempts, 1);
        let pkts = collect_until(&mut server, pkt::PLAY_USE_ENTITY).await;
        let held = pkts
            .iter()
            .find(|(pid, _)| *pid == pkt::PLAY_HELD_ITEM_SLOT_CS)
            .expect("应发切换快捷栏包");
        assert_eq!(held.1, 1i16.to_be_bytes().to_vec());
        let held_idx = pkts.iter().position(|(pid, _)| *pid == pkt::PLAY_HELD_ITEM_SLOT_CS).unwrap();
        let use_idx = pkts.iter().position(|(pid, _)| *pid == pkt::PLAY_USE_ENTITY).unwrap();
        assert!(held_idx < use_idx, "必须先发切空手包再发右键包");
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
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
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
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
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
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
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
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, t0 + Duration::from_millis(5000),
        )
        .await
        .unwrap();
        assert_eq!(rt.tpask_attempts, 2);
        assert_eq!(rt.state, "target_out_of_range");
    }

    #[tokio::test]
    async fn test_follow_tick_sneaks_then_stands_before_tpask_when_target_teleports_far() {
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
        trade.in_vehicle = true;
        trade.vehicle_id = Some(55);
        let mut pos = Position { x: 1.0, y: 64.0, z: 0.0 };
        let mut yaw = 0.0f32;
        let mut pitch = 0.0f32;
        let mut controls = ControlState::default();
        let mut active_path = None;
        let t0 = Instant::now();

        // 先进入骑乘态
        rt.target_entity_id = Some(55);
        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, t0,
        )
        .await
        .unwrap();
        assert_eq!(rt.state, "riding");

        // 模拟玩家瞬间传送 500 格之外（实体销毁）
        entities.entities.remove(&55);
        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, t0 + Duration::from_millis(50),
        )
        .await
        .unwrap();
        // 宽限期内仍保持 riding
        assert_eq!(rt.state, "riding");

        // 宽限期过后 → 立即解除本地骑乘并发送 sneak=true（尚未发 /tpask）
        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, t0 + Duration::from_millis(250),
        )
        .await
        .unwrap();
        assert_eq!(rt.state, "unmounting_sneak");
        assert!(controls.sneak);
        assert!(!trade.in_vehicle);
        assert_eq!(rt.tpask_attempts, 0);
        let pkts_sn = collect_until(&mut server, pkt::PLAY_PLAYER_INPUT).await;
        let inp = pkts_sn.iter().find(|(pid, _)| *pid == pkt::PLAY_PLAYER_INPUT).unwrap();
        assert_eq!(inp.1[0] & (1 << 5), 1 << 5);

        // 保持蹲下 220ms → 发送 sneak=false 起身
        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, t0 + Duration::from_millis(470),
        )
        .await
        .unwrap();
        assert_eq!(rt.state, "unmounting_stand");
        assert!(!controls.sneak);
        assert_eq!(rt.tpask_attempts, 0);

        // 起身等待 180ms → 完成后立刻发出 /tpask
        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, t0 + Duration::from_millis(660),
        )
        .await
        .unwrap();
        assert_eq!(rt.unmount_sneak_count, 1);
        assert_eq!(rt.state, "tpask_requested");
        assert_eq!(rt.tpask_attempts, 1);
    }

    #[test]
    fn test_follow_formations_trail_crowd_line_and_v_shape() {
        let mut rt = FollowRuntime::default();
        // 沿 +Z 方向走一条直线轨迹
        for z in 0..=10 {
            rt.record_trail_point((0.0, 64.0, z as f64));
        }
        let target = (0.0, 64.0, 10.0);
        assert!((rt.target_heading.1 - 1.0).abs() < 1e-4);

        // trail：#0 落后 2 格，#1 落后 4 格
        let t0 = compute_formation_goal(FollowFormation::Trail, target, rt.target_heading, &rt.target_trail, 0, 2, 2.0);
        let t1 = compute_formation_goal(FollowFormation::Trail, target, rt.target_heading, &rt.target_trail, 1, 2, 2.0);
        assert!((t0.2 - 8.0).abs() < 0.05 && t0.0.abs() < 0.05);
        assert!((t1.2 - 6.0).abs() < 0.05 && t1.0.abs() < 0.05);

        // crowd：4 人均匀分布在周围且彼此间距明显
        let c0 = compute_formation_goal(FollowFormation::Crowd, target, rt.target_heading, &rt.target_trail, 0, 4, 2.0);
        let c2 = compute_formation_goal(FollowFormation::Crowd, target, rt.target_heading, &rt.target_trail, 2, 4, 2.0);
        let cd = ((c0.0 - c2.0).powi(2) + (c0.2 - c2.2).powi(2)).sqrt();
        assert!(cd > 2.5);

        // line：横排在目标身后且 #1/#2 左右对称
        let l0 = compute_formation_goal(FollowFormation::Line, target, rt.target_heading, &rt.target_trail, 0, 3, 2.0);
        let l1 = compute_formation_goal(FollowFormation::Line, target, rt.target_heading, &rt.target_trail, 1, 3, 2.0);
        let l2 = compute_formation_goal(FollowFormation::Line, target, rt.target_heading, &rt.target_trail, 2, 3, 2.0);
        assert!(l0.2 < target.2);
        assert!((l1.0 + l2.0).abs() < 0.01);
        assert!((l1.0 - l2.0).abs() > 3.5);

        // v_shape：越靠后越靠外
        let v0 = compute_formation_goal(FollowFormation::VShape, target, rt.target_heading, &rt.target_trail, 0, 4, 2.0);
        let v2 = compute_formation_goal(FollowFormation::VShape, target, rt.target_heading, &rt.target_trail, 2, 4, 2.0);
        assert!(v2.2 < v0.2);
        assert!(v2.0.abs() > v0.0.abs());

        // 实时参数解析校验
        let mut s = FollowSettings::default();
        assert!(s.configure_formation(Some("trail"), Some(1), Some(3), Some(2.4)).unwrap());
        assert_eq!(s.formation, FollowFormation::Trail);
        assert_eq!(s.formation_index, 1);
        assert_eq!(s.formation_total, 3);
        assert!((s.formation_spacing - 2.4).abs() < 1e-4);
        assert!(s.configure_formation(Some("invalid"), None, None, None).is_err());

        // 校验队友共享坐标（swarm）与足迹同步
        let now = Instant::now();
        let synced_trail = [[0.0, 64.0, 0.0], [0.0, 64.0, 1.0], [0.0, 64.0, 2.0]];
        let mut rt2 = FollowRuntime::default();
        s.start("Alice", None, None, None).unwrap();
        assert!(apply_swarm_sync(
            &s,
            &mut rt2,
            Some("Alice"),
            10.0,
            64.0,
            10.0,
            Some((1.0, 0.0)),
            Some(&synced_trail),
            Some("world".into()),
            "minecraft:overworld",
            now,
        ));
        assert!(rt2.swarm_target.is_some());
        assert_eq!(rt2.target_trail.len(), 3);
        assert!((rt2.target_heading.0 - 1.0).abs() < 1e-4);
    }

    #[tokio::test]
    async fn test_follow_tick_auto_tpasks_when_visible_but_too_far_or_unreachable() {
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
        // 让目标在视野内但水平/垂直落差很大（模拟掉矿洞或浮空），触发主动 /tpask
        if let Some(e) = entities.entities.get_mut(&55) {
            e.x = 1.0;
            e.y = 50.0;
            e.z = 0.0;
        }
        let world = WorldState::new(false, -64, 384, 16);
        let mut inventory = InventoryState::default();
        inventory.synced = true;
        let mut trade = VillagerTradeStateMachine::default();
        let mut pos = Position { x: 1.0, y: 68.0, z: 0.0 }; // Δy = 18m > 12m
        let mut yaw = 0.0f32;
        let mut pitch = 0.0f32;
        let mut controls = ControlState::default();
        let mut active_path = None;

        follow_tick_step(
            "bot", "me", "minecraft:overworld", &settings, &mut rt, &registry, &entities,
            &world, &mut inventory, &mut trade, &mut pos, &mut yaw, &mut pitch, &mut controls,
            &mut active_path, &mut stream, Some(1), &ws_tx, Instant::now(),
        )
        .await
        .unwrap();
        assert_eq!(rt.state, "tpask_requested");
        assert_eq!(rt.tpask_attempts, 1);
        let pkts = collect_until(&mut server, pkt::PLAY_CHAT_COMMAND).await;
        assert!(pkts.iter().any(|(pid, _)| *pid == pkt::PLAY_CHAT_COMMAND));
    }

    #[test]
    fn test_direct_steer_moves_smoothly_and_separates_peers() {
        use crate::mc_blocks_263::block_by_name;
        use crate::pathfinder::MoveAction;

        let mut world = WorldState::new_overworld(true);
        let stone = block_by_name("stone").unwrap().default_state_id;
        for x in -4..=10 {
            for z in -4..=10 {
                world.set_state_id(x, 63, z, stone);
            }
        }
        let mut reg = PlayerRegistry::default();
        let mut reg_pkt = Vec::new();
        reg_pkt.push(0x01);
        write_varint(1, &mut reg_pkt);
        let peer_uuid = [0xEEu8; 16];
        reg_pkt.extend_from_slice(&peer_uuid);
        push_str(&mut reg_pkt, "PeerBot");
        write_varint(0, &mut reg_pkt);
        reg.on_player_info(&reg_pkt);

        let mut entities = EntityTracker::default();
        let mut spawn = Vec::new();
        write_varint(77, &mut spawn);
        spawn.extend_from_slice(&peer_uuid);
        write_varint(159, &mut spawn);
        spawn.extend_from_slice(&0.5f64.to_be_bytes());
        spawn.extend_from_slice(&64.0f64.to_be_bytes());
        spawn.extend_from_slice(&0.5f64.to_be_bytes());
        entities.on_spawn(&spawn);

        // 前方平地无障碍：应直接返回平滑直走步，并被右侧队友推开一点
        let step = try_direct_steer(
            &world,
            &entities,
            &reg,
            Some(1),
            Some(55),
            (0.0, 64.0, 0.0),
            (6.0, 64.0, 0.0),
            0.275,
        )
        .expect("开阔地应命中直追快路径");
        assert!(step.0 > 0.1);
        assert!(step.2 < -0.01, "应被右侧队友轻轻排斥避开");
        assert!(step.3);

        // 视线拉直：共线平地 5 步应被压成首尾 2 步
        let raw_steps = vec![
            PathStep { x: 0, y: 64, z: 0, action: MoveAction::Walk, cost: 1.0 },
            PathStep { x: 1, y: 64, z: 0, action: MoveAction::Walk, cost: 1.0 },
            PathStep { x: 2, y: 64, z: 0, action: MoveAction::Walk, cost: 1.0 },
            PathStep { x: 3, y: 64, z: 0, action: MoveAction::Walk, cost: 1.0 },
            PathStep { x: 4, y: 64, z: 0, action: MoveAction::Walk, cost: 1.0 },
        ];
        let smoothed = smooth_path(&world, raw_steps);
        assert_eq!(smoothed.len(), 2);
        assert_eq!((smoothed[1].x, smoothed[1].z), (4, 0));
    }
}
