//! 单 Bot 协议状态机（Handshaking -> Login -> Configuration -> Play）。
//!
//! 极简挂机职责：
//! - 支持 offline 与 Yggdrasil 外置登录（AES-128-CFB8 + Zlib 压缩），明确拒绝不支持的 auth 模式；
//! - 毫秒级回复 KeepAlive / Ping / Teleport Confirm / Configuration Ack，并通过 ping_request 测量真实 RTT；
//! - 非阻塞延迟队列执行 /afk、/afkfarm、/afk super（含二次确认），绝不阻塞事件循环；
//! - 解析 PLAY_LOGIN / PLAY_RESPAWN / PLAY_GAME_STATE_CHANGE 获取真实 dimension / game_mode / self_entity_id；
//! - 自动重生（death_combat_event 与 health <= 0 去重，避免双发重生）；
//! - 指数退避重连 + 稳定运行后重置退避 + 跨重连保留运行期 combat / plugins 热改与 Yggdrasil 会话；
//! - 零区块缓存、零物理引擎，单 Bot 运行时内存增量仅数百 KB。

use std::cmp::Reverse;
use std::collections::{BinaryHeap, HashMap};
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use rand::RngCore;
use reqwest::Client;
use rsa::{pkcs8::DecodePublicKey, Pkcs1v15Encrypt, RsaPublicKey};
use serde::Serialize;
use serde_json::json;
use tokio::net::TcpStream;
use tokio::sync::{broadcast, mpsc, RwLock};
use tokio::time::{interval, sleep, sleep_until, timeout, Instant};

use crate::auto_eat::{handle_offline_auto_eat_rpc, AutoEatConfig, AutoEatRuntime};
use crate::blocks_ops::{
    compute_look_yaw_pitch, encode_block_dig, encode_block_place, encode_chunk_batch_received,
    encode_entity_action, encode_look, encode_player_input, encode_position,
    encode_position_look, encode_use_item, movement_flags, resolve_place_plan, BlockFace,
    ControlState, PlaceRequest,
};
use crate::config::BotConfig;
use crate::features::{
    is_boat_entity_name, is_chest_boat_name, write_attack_packet, write_block_dig_action,
    write_held_item_packet, write_window_click_basic, AfkPluginsState, CombatConfig, EntityTracker,
    IceboatRaceState, InventoryState, OpenWindowState,
};
use crate::follow::{
    apply_external_update, apply_swarm_sync, build_status_json, build_status_json_opts,
    follow_tick_step_with_physics, handle_offline_rpc, FollowRuntime, FollowSettings,
    PlayerRegistry,
};
use crate::physics::PlayerPhysics;
use crate::mc_blocks_263::block_by_name;
use crate::nbt_text::parse_anonymous_nbt_text;
use crate::pathfinder::{find_path, step_yaw_pitch, PathConfig, PathGoal, PathStep};
use crate::printer::{ObservedBlock, PrinterConfig, PrinterEngine, PrinterState, PrinterTickAction};
use crate::protocol::{pkt, want_config_packet, want_login_packet, want_play_packet_with_world, McStream};
use crate::schematic::norm_id;
use crate::servux_sleep_ess::{
    is_bed_block_name, EssShim, ServuxState, TimeState,
};
use crate::varint::{
    fold_replacement_chars, offline_player_uuid, read_bool, read_f32, read_f64, read_i32, read_i64,
    read_i8, read_string, read_u32, read_uuid, read_varint, read_varint_bytes,
    sanitize_outbound_text, strip_mc_format, write_string, write_varint, write_varint_bytes,
};
use crate::villager_trade::{
    encode_select_trade, encode_use_entity_interact, VillagerTradeStateMachine,
};
use crate::world::WorldState;
use crate::yggdrasil::{
    minecraft_server_hash, yggdrasil_authenticate, yggdrasil_join_server, AuthSession,
    YggdrasilError,
};

const CONNECT_TIMEOUT: Duration = Duration::from_secs(15);
const READ_TIMEOUT: Duration = Duration::from_secs(90);
const MAX_RECONNECT_DELAY_S: u64 = 300;
const STABLE_SESSION_SECS: u64 = 60;

#[derive(Debug, Clone, Serialize)]
pub struct BotStatusSnapshot {
    pub bot_id: String,
    pub connected: bool,
    pub logged_in: bool,
    pub username: String,
    pub position: Position,
    pub yaw: f32,
    pub pitch: f32,
    pub health: f32,
    pub food: i32,
    pub dimension: String,
    pub game_mode: String,
    pub ping: i32,
    pub region_label: String,
    pub action: String,
    pub combat_mode: String,
    pub entity_count: usize,
    pub inventory: Vec<serde_json::Value>,
}

#[derive(Debug, Clone, Default, Serialize)]
pub struct Position {
    pub x: f64,
    pub y: f64,
    pub z: f64,
}

pub enum BotCmd {
    SendChat(String),
    RunCommand(String),
    AttackEntity(i32),
    SetCombat {
        mode: String,
        range: Option<f64>,
        interval_ms: Option<u64>,
        targets: Option<Vec<String>>,
    },
    StopCombat,
    GetCombat(tokio::sync::oneshot::Sender<serde_json::Value>),
    GetNearbyEntities {
        range: f64,
        reply: tokio::sync::oneshot::Sender<Vec<serde_json::Value>>,
    },
    GetInventory(tokio::sync::oneshot::Sender<serde_json::Value>),
    SelectHotbar(u8),
    DropHeld { all: bool },
    SwapHands,
    ClickSlot { window_id: i32, slot: i16, button: i8, mode: i32 },
    CloseWindow(i32),
    GetPlugins(tokio::sync::oneshot::Sender<serde_json::Value>),
    ConfigurePlugins {
        auto_afk: Option<bool>,
        auto_afkfarm: Option<bool>,
        auto_afk_super: Option<bool>,
        auto_respawn: Option<bool>,
        afk_delay_ms: Option<u64>,
        confirm_delay_ms: Option<u64>,
        apply_now: bool,
    },
    /// 非阻塞多路复用 Servux 方块实体预览请求（支持高并发流水线扫箱与同坐标合并复用）
    PreviewContainerAt {
        x: i32,
        y: i32,
        z: i32,
        timeout_ms: u64,
        reply: tokio::sync::oneshot::Sender<Result<serde_json::Value, String>>,
    },
    /// 全功能扩展 RPC 分发（世界/方块/寻路/打印/村民交易/Servux/睡眠/控制/ESS）
    GenericRpc {
        method: String,
        params: serde_json::Value,
        reply: tokio::sync::oneshot::Sender<Result<serde_json::Value, String>>,
    },
    Stop,
}

/// Servux 非阻塞并发挂起项（按坐标聚合，允许同坐标多协程合并复用一次回包）。
const MAX_PENDING_SERVUX_BLOCKS: usize = 256;

struct PendingServuxBlock {
    deadline: Instant,
    reply: tokio::sync::oneshot::Sender<Result<serde_json::Value, String>>,
}

/// 统一构造与原 `preview_container_at` 兼容的 JSON 响应。
fn format_servux_block_reply(
    x: i32,
    y: i32,
    z: i32,
    res: Option<Result<Vec<serde_json::Value>, String>>,
) -> serde_json::Value {
    match res {
        Some(Ok(items)) => json!({
            "success": true,
            "source": "servux",
            "x": x,
            "y": y,
            "z": z,
            "count": items.len(),
            "items": items,
        }),
        Some(Err(err)) => json!({
            "success": false,
            "x": x,
            "y": y,
            "z": z,
            "error": err,
        }),
        None => json!({
            "success": false,
            "x": x,
            "y": y,
            "z": z,
            "error": format!("Servux response missing at ({x},{y},{z})"),
        }),
    }
}

/// 立即向挂起表派发指定坐标刚刚收到的 Servux 方块实体结果。
fn dispatch_servux_block_result(
    key: (i32, i32, i32),
    servux: &mut ServuxState,
    pending: &mut HashMap<(i32, i32, i32), Vec<PendingServuxBlock>>,
) {
    let Some(waiters) = pending.remove(&key) else {
        return;
    };
    let payload = format_servux_block_reply(key.0, key.1, key.2, servux.take_block_result(key));
    for w in waiters {
        let _ = w.reply.send(Ok(payload.clone()));
    }
}

#[derive(Clone)]
pub struct BotHandle {
    pub bot_id: String,
    pub instance_id: u64,
    pub cmd_tx: mpsc::Sender<BotCmd>,
    pub status: Arc<RwLock<BotStatusSnapshot>>,
}

#[derive(PartialEq, Eq)]
enum ConnState {
    Login,
    Configuration,
    Play,
}

enum SessionExit {
    /// 主动停止，不应再重连
    Stop,
    /// 立即重连（例如低内存档位刚开启追随，需要从登录起接收区块数据）
    Reconnect,
}

/// 非阻塞延迟指令队列项（按到期时刻升序弹出）。
#[derive(Eq, PartialEq)]
struct ScheduledCmd {
    due: Instant,
    seq: u64,
    cmd: String,
    kind: u8, // 0=afk, 1=afkfarm, 2=afk_super
}

impl Ord for ScheduledCmd {
    fn cmp(&self, other: &Self) -> std::cmp::Ordering {
        self.due.cmp(&other.due).then_with(|| self.seq.cmp(&other.seq))
    }
}

impl PartialOrd for ScheduledCmd {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        Some(self.cmp(other))
    }
}

#[derive(Default)]
struct DelayedQueue {
    heap: BinaryHeap<Reverse<ScheduledCmd>>,
    seq: u64,
}

impl DelayedQueue {
    fn schedule(&mut self, delay_ms: u64, cmd: String, kind: u8) {
        self.seq = self.seq.wrapping_add(1);
        let due = Instant::now() + Duration::from_millis(delay_ms);
        self.heap.push(Reverse(ScheduledCmd {
            due,
            seq: self.seq,
            cmd,
            kind,
        }));
    }

    fn next_due(&self) -> Option<Instant> {
        self.heap.peek().map(|r| r.0.due)
    }

    fn pop_if_ready(&mut self, now: Instant) -> Option<(String, u8)> {
        if let Some(top) = self.heap.peek() {
            if top.0.due <= now {
                let item = self.heap.pop().unwrap().0;
                return Some((item.cmd, item.kind));
            }
        }
        None
    }
}

fn game_mode_name(id: i8) -> &'static str {
    match id {
        0 => "survival",
        1 => "creative",
        2 => "adventure",
        3 => "spectator",
        _ => "unknown",
    }
}

/// 解析 MC 26.3 `SpawnInfo`，返回 `(dimension_name, game_mode)`。
fn parse_spawn_info(payload: &[u8], c: &mut usize) -> Option<(String, &'static str)> {
    let _dim_id = read_varint(payload, c).ok()?;
    let dim_name = read_string(payload, c).ok()?;
    let _hashed_seed = read_i64(payload, c).ok()?;
    let gm_id = read_i8(payload, c).ok()?;
    Some((dim_name, game_mode_name(gm_id)))
}

/// 解析 MC 26.3 `packet_login`，返回 `(entity_id, dimension_name, game_mode)`。
fn parse_play_login(payload: &[u8]) -> Option<(i32, String, &'static str)> {
    let mut c = 0usize;
    let entity_id = read_i32(payload, &mut c).ok()?;
    let _is_hardcore = read_bool(payload, &mut c).ok()?;
    let world_count = read_varint(payload, &mut c).ok()?;
    if !(0..=1024).contains(&world_count) {
        return None;
    }
    for _ in 0..world_count {
        let _ = read_string(payload, &mut c).ok()?;
    }
    let _max_players = read_varint(payload, &mut c).ok()?;
    let _view_distance = read_varint(payload, &mut c).ok()?;
    let _sim_distance = read_varint(payload, &mut c).ok()?;
    let _reduced_debug = read_bool(payload, &mut c).ok()?;
    let _enable_respawn = read_bool(payload, &mut c).ok()?;
    let _limited_crafting = read_bool(payload, &mut c).ok()?;
    let (dim_name, gm) = parse_spawn_info(payload, &mut c)?;
    Some((entity_id, dim_name, gm))
}

fn write_client_settings(view_distance: i8) -> Vec<u8> {
    let mut p = Vec::with_capacity(32);
    write_string("zh_CN", &mut p);
    p.push(view_distance.clamp(2, 32) as u8); // i8 viewDistance
    write_varint(0, &mut p); // chatFlags = enabled
    p.push(1); // chatColors = true
    p.push(0x7f); // skinParts = all
    write_varint(1, &mut p); // mainHand = right
    p.push(0); // enableTextFiltering = false
    p.push(1); // enableServerListing = true
    write_varint(2, &mut p); // particleStatus = minimal (最低粒子流量)
    p
}

fn write_empty_known_packs() -> Vec<u8> {
    let mut p = Vec::with_capacity(2);
    write_varint(0, &mut p);
    p
}

fn write_cookie_response_empty(key: &str) -> Vec<u8> {
    let mut p = Vec::with_capacity(key.len() + 4);
    write_string(key, &mut p);
    p.push(0); // option = None
    p
}

fn write_chat_command(cmd: &str) -> Option<Vec<u8>> {
    let clean = sanitize_outbound_text(cmd.trim_start_matches('/'), 256);
    if clean.trim().is_empty() {
        return None;
    }
    let mut p = Vec::with_capacity(clean.len() + 4);
    write_string(&clean, &mut p);
    Some(p)
}

fn write_chat_message(msg: &str) -> Option<Vec<u8>> {
    let clean = sanitize_outbound_text(msg, 256);
    if clean.trim().is_empty() {
        return None;
    }
    let mut p = Vec::with_capacity(clean.len() + 32);
    write_string(&clean, &mut p);
    let ts = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as i64;
    p.extend_from_slice(&ts.to_be_bytes()); // timestamp i64
    p.extend_from_slice(&0i64.to_be_bytes()); // salt i64
    p.push(0); // signature Option = None
    write_varint(0, &mut p); // offset
    p.extend_from_slice(&[0u8; 3]); // acknowledged bitset
    p.push(0); // checksum u8
    Some(p)
}

fn emit_event(ws_tx: &broadcast::Sender<String>, bot_id: &str, event: &str, data: serde_json::Value) {
    let msg = json!({
        "type": "event",
        "event": event,
        "bot_id": bot_id,
        "data": data,
    });
    let _ = ws_tx.send(msg.to_string());
}

fn emit_status(ws_tx: &broadcast::Sender<String>, snap: &BotStatusSnapshot) {
    let msg = json!({
        "type": "status",
        "bot_id": snap.bot_id,
        "bot_status": snap,
    });
    let _ = ws_tx.send(msg.to_string());
}

/// 跨重连持久保存的运行期可变状态。
struct PersistentState {
    combat: CombatConfig,
    plugins: AfkPluginsState,
    follow: FollowSettings,
    auto_eat: AutoEatConfig,
    auth_session: Option<AuthSession>,
}

pub async fn run_bot_loop(
    cfg: BotConfig,
    http: Client,
    ws_tx: broadcast::Sender<String>,
    status: Arc<RwLock<BotStatusSnapshot>>,
    mut cmd_rx: mpsc::Receiver<BotCmd>,
    fold_repl: bool,
    fold_min_run: usize,
) {
    if let Err(e) = cfg.validate() {
        eprintln!("[rust-afk][{}] 配置无效，拒绝启动: {}", cfg.bot_id, e);
        set_disconnected(&status, &ws_tx, &cfg.bot_id, &e).await;
        return;
    }

    let mut persist = PersistentState {
        combat: CombatConfig::default(),
        plugins: AfkPluginsState {
            auto_afk: cfg.auto_afk,
            auto_afkfarm: cfg.auto_afkfarm,
            auto_afk_super: cfg.auto_afk_super,
            auto_respawn: cfg.auto_respawn,
            afk_delay_ms: cfg.afk_delay_ms,
            confirm_delay_ms: cfg.confirm_delay_ms.max(500),
        },
        follow: FollowSettings::from_player_config(&cfg.follow_player),
        auto_eat: AutoEatConfig::from_flags(cfg.auto_eat, cfg.auto_eat_start_at),
        auth_session: None,
    };

    let base_delay = cfg.reconnect_delay_s.max(5);
    let mut backoff = base_delay;
    let mut first_attempt = true;

    loop {
        if !first_attempt {
            let delay = backoff.min(MAX_RECONNECT_DELAY_S);
            println!("[rust-afk][{}] {}s 后重连…", cfg.bot_id, delay);
            // 固定 sleep future，确保等待退避期间收到离线查询/配置命令时不会提前打断重连倒计时
            let sleep_fut = sleep(Duration::from_secs(delay));
            tokio::pin!(sleep_fut);
            let mut stopped = false;
            loop {
                tokio::select! {
                    _ = &mut sleep_fut => break,
                    cmd = cmd_rx.recv() => {
                        match cmd {
                            Some(BotCmd::Stop) | None => {
                                stopped = true;
                                break;
                            }
                            Some(other) => handle_offline_cmd(other, &mut persist, &status).await,
                        }
                    }
                }
            }
            if stopped {
                break;
            }
            backoff = (backoff.saturating_mul(2)).min(MAX_RECONNECT_DELAY_S);
        }
        first_attempt = false;

        match run_single_session(
            &cfg,
            &http,
            &ws_tx,
            &status,
            &mut cmd_rx,
            &mut persist,
            fold_repl,
            fold_min_run,
        )
        .await
        {
            Ok(SessionExit::Stop) => {
                set_disconnected(&status, &ws_tx, &cfg.bot_id, "stopped").await;
                break;
            }
            Ok(SessionExit::Reconnect) => {
                eprintln!("[rust-afk][{}] 立即重连以启用追随所需的世界区块解码", cfg.bot_id);
                set_disconnected(&status, &ws_tx, &cfg.bot_id, "reconnect_for_world").await;
                // 跳过退避等待，下一轮直接重连
                first_attempt = true;
            }
            Err(SessionFailure::Permanent(err)) => {
                eprintln!("[rust-afk][{}] 不可恢复错误，停止重连: {}", cfg.bot_id, err);
                set_disconnected(&status, &ws_tx, &cfg.bot_id, &err).await;
                break;
            }
            Err(SessionFailure::Transient { reason, stable }) => {
                if stable {
                    backoff = base_delay;
                }
                eprintln!("[rust-afk][{}] 会话断开: {}", cfg.bot_id, reason);
                set_disconnected(&status, &ws_tx, &cfg.bot_id, &reason).await;
            }
        }
    }
}

enum SessionFailure {
    Permanent(String),
    Transient { reason: String, stable: bool },
}

async fn handle_offline_cmd(
    cmd: BotCmd,
    persist: &mut PersistentState,
    status: &Arc<RwLock<BotStatusSnapshot>>,
) {
    match cmd {
        BotCmd::SetCombat {
            mode,
            range,
            interval_ms,
            targets,
        } if CombatConfig::is_valid_mode(&mode) => {
            persist.combat.mode = mode;
            if let Some(r) = range {
                if r.is_finite() {
                    persist.combat.range = r.clamp(1.0, 12.0);
                }
            }
            if let Some(ms) = interval_ms {
                persist.combat.interval_ms = ms.clamp(200, 10000);
            }
            if let Some(ts) = targets {
                persist.combat.targets = ts;
            }
            status.write().await.combat_mode = persist.combat.mode.clone();
        }
        BotCmd::StopCombat => {
            persist.combat.mode = "off".to_string();
            status.write().await.combat_mode = "off".to_string();
        }
        BotCmd::GetCombat(reply) => {
            let _ = reply.send(json!({
                "mode": persist.combat.mode,
                "range": persist.combat.range,
                "interval_ms": persist.combat.interval_ms,
                "targets": persist.combat.targets,
                "attacks_total": persist.combat.attacks_total,
                "tracked_entities": 0,
            }));
        }
        BotCmd::GetNearbyEntities { reply, .. } => {
            let _ = reply.send(Vec::new());
        }
        BotCmd::GetInventory(reply) => {
            let _ = reply.send(json!({
                "held_slot": 0,
                "state_id": 0,
                "component_partial": false,
                "slots": [],
                "items": [],
            }));
        }
        BotCmd::GetPlugins(reply) => {
            let _ = reply.send(json!({
                "auto_afk": { "enabled": persist.plugins.auto_afk, "delay_ms": persist.plugins.afk_delay_ms },
                "auto_afkfarm": { "enabled": persist.plugins.auto_afkfarm, "delay_ms": persist.plugins.afk_delay_ms, "pending": false },
                "auto_afk_super": { "enabled": persist.plugins.auto_afk_super, "confirm_delay_ms": persist.plugins.confirm_delay_ms, "pending": false },
                "auto_respawn": { "enabled": persist.plugins.auto_respawn },
                "auto_eat": { "enabled": persist.auto_eat.enabled, "start_at": persist.auto_eat.start_at, "eating": false },
            }));
        }
        BotCmd::ConfigurePlugins {
            auto_afk,
            auto_afkfarm,
            auto_afk_super,
            auto_respawn,
            afk_delay_ms,
            confirm_delay_ms,
            ..
        } => {
            if let Some(v) = auto_afk { persist.plugins.auto_afk = v; }
            if let Some(v) = auto_afkfarm { persist.plugins.auto_afkfarm = v; }
            if let Some(v) = auto_afk_super { persist.plugins.auto_afk_super = v; }
            if let Some(v) = auto_respawn { persist.plugins.auto_respawn = v; }
            if let Some(v) = afk_delay_ms { persist.plugins.afk_delay_ms = v.clamp(0, 600_000); }
            if let Some(v) = confirm_delay_ms { persist.plugins.confirm_delay_ms = v.clamp(500, 120_000); }
        }
        BotCmd::PreviewContainerAt { reply, .. } => {
            let _ = reply.send(Err("bot disconnected or reconnecting".to_string()));
        }
        BotCmd::GenericRpc { method, params, reply } => {
            // 断线重连等待期间仍允许查询/设置追随与自动进食配置（跨重连保留）
            if let Some(res) = handle_offline_rpc(&method, &params, &mut persist.follow) {
                let _ = reply.send(res);
            } else if let Some(res) = handle_offline_auto_eat_rpc(&method, &params, &mut persist.auto_eat) {
                let _ = reply.send(res);
            }
            // 其余 RPC 保持原语义：直接丢弃 reply，WS 侧返回 disconnected/reconnecting
        }
        _ => {}
    }
}

async fn set_disconnected(
    status: &Arc<RwLock<BotStatusSnapshot>>,
    ws_tx: &broadcast::Sender<String>,
    bot_id: &str,
    reason: &str,
) {
    {
        let mut s = status.write().await;
        s.connected = false;
        s.logged_in = false;
        s.ping = -1;
    }
    emit_event(ws_tx, bot_id, "bot_disconnected", json!({ "reason": reason }));
}

#[allow(clippy::too_many_arguments)]
async fn run_single_session(
    cfg: &BotConfig,
    http: &Client,
    ws_tx: &broadcast::Sender<String>,
    status: &Arc<RwLock<BotStatusSnapshot>>,
    cmd_rx: &mut mpsc::Receiver<BotCmd>,
    persist: &mut PersistentState,
    fold_repl: bool,
    fold_min_run: usize,
) -> Result<SessionExit, SessionFailure> {
    let mut play_started_at: Option<Instant> = None;
    let is_stable = |t: Option<Instant>| {
        t.map(|s| s.elapsed() >= Duration::from_secs(STABLE_SESSION_SECS))
            .unwrap_or(false)
    };
    let transient = |reason: String, t: Option<Instant>| SessionFailure::Transient {
        reason,
        stable: is_stable(t),
    };

    // 1. 认证阶段（复用已缓存 Yggdrasil 会话，防重连频繁 authenticate 触发限流）
    if cfg.auth.eq_ignore_ascii_case("yggdrasil") {
        if persist.auth_session.is_none() {
            match yggdrasil_authenticate(http, &cfg.auth_server_url, &cfg.username, &cfg.password)
                .await
            {
                Ok(s) => {
                    println!("[rust-afk][{}] Yggdrasil 登录成功: {}", cfg.bot_id, s.username);
                    persist.auth_session = Some(s);
                }
                Err(YggdrasilError::Permanent(e)) => return Err(SessionFailure::Permanent(e)),
                Err(e) => return Err(transient(e.to_string(), None)),
            }
        }
    } else if !cfg.auth.eq_ignore_ascii_case("offline") {
        return Err(SessionFailure::Permanent(format!(
            "不支持的 auth 模式: {}",
            cfg.auth
        )));
    }

    let mut real_name = persist
        .auth_session
        .as_ref()
        .map(|s| s.username.clone())
        .unwrap_or_else(|| cfg.username.clone());
    let player_uuid = persist
        .auth_session
        .as_ref()
        .map(|s| s.uuid)
        .unwrap_or_else(|| offline_player_uuid(&real_name));

    // 2. TCP 连接（支持 IPv4 / IPv6 / 域名，并强制 15s 超时）
    let tcp = timeout(
        CONNECT_TIMEOUT,
        TcpStream::connect((cfg.mc_host.as_str(), cfg.mc_port)),
    )
    .await
    .map_err(|_| transient(format!("连接 {}:{} 超时", cfg.mc_host, cfg.mc_port), None))?
    .map_err(|e| transient(format!("连接 {}:{} 失败: {e}", cfg.mc_host, cfg.mc_port), None))?;
    let mut stream = McStream::new(tcp);

    // 3. Handshaking: set_protocol (nextState = 2 Login)
    let mut hs = Vec::with_capacity(64);
    write_varint(cfg.protocol_version, &mut hs);
    write_string(&cfg.mc_host, &mut hs);
    hs.extend_from_slice(&cfg.mc_port.to_be_bytes());
    write_varint(2, &mut hs);
    stream
        .send_packet(pkt::HS_SET_PROTOCOL, &hs)
        .await
        .map_err(|e| transient(e.to_string(), None))?;

    // 4. Login: login_start
    let mut ls = Vec::with_capacity(64);
    write_string(&real_name, &mut ls);
    ls.extend_from_slice(player_uuid.as_bytes());
    stream
        .send_packet(pkt::LOGIN_START, &ls)
        .await
        .map_err(|e| transient(e.to_string(), None))?;

    let mut state = ConnState::Login;
    let mut pos = Position::default();
    let mut yaw = 0f32;
    let mut pitch = 0f32;
    let mut self_entity_id: Option<i32> = None;
    let mut spawned_emitted = false;
    let mut respawn_sent = false;
    let mut afk_pending_farm = false;
    let mut afk_pending_super = false;
    let mut afk_farm_reenables = 0u8;
    let mut delayed_queue = DelayedQueue::default();
    let mut pending_ping: Option<(i64, Instant)> = None;
    let mut ping_seq: i64 = 1;

    let mut entities = EntityTracker::default();
    let mut inventory = InventoryState::default();
    let mut world = WorldState::new(
        cfg.enable_world || persist.follow.enabled,
        -64,
        384,
        cfg.max_chunks.max(16),
    );
    let mut player_registry = PlayerRegistry::default();
    let mut follow_rt = FollowRuntime::default();
    if persist.follow.enabled && !cfg.enable_world {
        world.enabled = true;
        println!(
            "[rust-afk][{}] 追随玩家已启用，本会话开启世界区块解码",
            cfg.bot_id
        );
    }
    let mut controls = ControlState::default();
    let mut active_path: Option<(Vec<PathStep>, usize)> = None;
    let mut physics = PlayerPhysics::default();
    let mut auto_eat_rt = AutoEatRuntime::default();
    let mut current_health: f32 = 20.0;
    let mut current_food: i32 = 20;
    let mut printer = PrinterEngine::new(PrinterConfig::default());
    let mut villager_trade = VillagerTradeStateMachine::default();
    let mut servux = ServuxState::default();
    let mut pending_servux_blocks: HashMap<(i32, i32, i32), Vec<PendingServuxBlock>> = HashMap::new();
    let mut pending_servux_handshake: Vec<(i32, i32, i32, PendingServuxBlock)> = Vec::new();
    let mut servux_hs_deadline: Option<Instant> = None;
    let mut time_state = TimeState::default();
    let mut ess_shim = EssShim::from_env();
    let mut open_window = OpenWindowState::default();
    let mut iceboat = IceboatRaceState::default();
    let mut block_seq: i32 = 1;
    let mut current_dimension = "minecraft:overworld".to_string();
    let mut current_game_mode = "survival".to_string();
    let mut world_trim_at = Instant::now();

    let mut status_tick = interval(Duration::from_millis(cfg.status_interval_ms.max(1000)));
    status_tick.tick().await;
    let mut combat_tick = interval(Duration::from_millis(250));
    combat_tick.tick().await;
    let mut action_tick = interval(Duration::from_millis(50));
    action_tick.tick().await;
    let mut servux_tick = interval(Duration::from_millis(50));
    servux_tick.tick().await;
    let mut last_attack_at = Instant::now() - Duration::from_secs(10);
    let fold_repl_chat_prefix = std::env::var("VMT_RUST_AFK_CHAT_PREFIX")
        .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on"))
        .unwrap_or(false);
    // 独立追踪最后收到任意协议包的时间，确保 90s 读超时不会被其他 select! 分支重置
    let mut last_rx_at = Instant::now();

    loop {
        let cur_state = match state {
            ConnState::Login => 0u8,
            ConnState::Configuration => 1u8,
            ConnState::Play => 2u8,
        };
        let next_due = delayed_queue.next_due();
        let include_world = world.enabled;

        tokio::select! {
            pkt_res = stream.read_packet(move |pid| match cur_state {
                0 => want_login_packet(pid),
                1 => want_config_packet(pid),
                _ => want_play_packet_with_world(pid, include_world),
            }) => {
                let (pid, payload) = pkt_res.map_err(|e| transient(format!("读取包失败: {e}"), play_started_at))?;
                last_rx_at = Instant::now();
                match state {
                    ConnState::Login => match pid {
                        pkt::LOGIN_DISCONNECT => {
                            let mut c = 0;
                            let reason = read_string(&payload, &mut c).unwrap_or_else(|_| "disconnected".into());
                            println!("[bot][{}] kicked: {reason}", cfg.bot_id);
                            emit_event(ws_tx, &cfg.bot_id, "bot_kicked", json!({ "reason": reason }));
                            return Err(transient(format!("login_disconnect: {reason}"), play_started_at));
                        }
                        pkt::LOGIN_COMPRESS => {
                            let mut c = 0;
                            let threshold = read_varint(&payload, &mut c).map_err(|e| transient(e.to_string(), play_started_at))?;
                            stream.set_compression(threshold);
                        }
                        pkt::LOGIN_ENCRYPTION_BEGIN => {
                            let mut c = 0;
                            let server_id = read_string(&payload, &mut c).map_err(|e| transient(e.to_string(), play_started_at))?;
                            let pub_key_der = read_varint_bytes(&payload, &mut c).map_err(|e| transient(e.to_string(), play_started_at))?;
                            let verify_token = read_varint_bytes(&payload, &mut c).map_err(|e| transient(e.to_string(), play_started_at))?;
                            let should_auth = read_bool(&payload, &mut c).unwrap_or(true);

                            let mut shared_secret = [0u8; 16];
                            rand::thread_rng().fill_bytes(&mut shared_secret);

                            if should_auth {
                                if persist.auth_session.is_none() {
                                    return Err(SessionFailure::Permanent(
                                        "服务器要求加密认证但当前是 offline 模式".to_string(),
                                    ));
                                }
                                let hash = minecraft_server_hash(&server_id, &shared_secret, &pub_key_der);
                                let first_sess = persist.auth_session.clone().unwrap();
                                match yggdrasil_join_server(http, &cfg.auth_server_url, &first_sess, &hash).await {
                                    Ok(()) => {}
                                    Err(YggdrasilError::TokenExpired(_)) => {
                                        // 缓存 token 失效时自动重新 authenticate 一次并重试 join
                                        let refreshed = yggdrasil_authenticate(http, &cfg.auth_server_url, &cfg.username, &cfg.password)
                                            .await
                                            .map_err(|e| match e {
                                                YggdrasilError::Permanent(m) => SessionFailure::Permanent(m),
                                                other => transient(other.to_string(), play_started_at),
                                            })?;
                                        yggdrasil_join_server(http, &cfg.auth_server_url, &refreshed, &hash)
                                            .await
                                            .map_err(|e| transient(e.to_string(), play_started_at))?;
                                        persist.auth_session = Some(refreshed);
                                    }
                                    Err(e) => return Err(transient(e.to_string(), play_started_at)),
                                }
                            }

                            let pub_key = RsaPublicKey::from_public_key_der(&pub_key_der)
                                .map_err(|e| transient(format!("解析服务器公钥失败: {e}"), play_started_at))?;
                            let (enc_secret, enc_token) = {
                                let mut rng = rand::thread_rng();
                                let s = pub_key
                                    .encrypt(&mut rng, Pkcs1v15Encrypt, &shared_secret)
                                    .map_err(|e| transient(format!("加密 sharedSecret 失败: {e}"), play_started_at))?;
                                let t = pub_key
                                    .encrypt(&mut rng, Pkcs1v15Encrypt, &verify_token)
                                    .map_err(|e| transient(format!("加密 verifyToken 失败: {e}"), play_started_at))?;
                                (s, t)
                            };

                            let mut resp = Vec::with_capacity(enc_secret.len() + enc_token.len() + 8);
                            write_varint_bytes(&enc_secret, &mut resp);
                            write_varint_bytes(&enc_token, &mut resp);
                            stream.send_packet(pkt::LOGIN_ENCRYPTION_RESP, &resp).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                            stream.enable_encryption(&shared_secret);
                        }
                        pkt::LOGIN_SUCCESS => {
                            let mut c = 0;
                            let _uuid = read_uuid(&payload, &mut c).ok();
                            real_name = read_string(&payload, &mut c).unwrap_or_else(|_| real_name.clone());
                            // 进入 Configuration 阶段
                            stream.send_packet(pkt::LOGIN_ACKNOWLEDGED, &[]).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                            state = ConnState::Configuration;
                            {
                                let mut s = status.write().await;
                                s.username = real_name.clone();
                                s.connected = true;
                            }
                            println!("[bot] LOGIN_OK {real_name}");
                            let settings = write_client_settings(cfg.view_distance);
                            stream.send_packet(pkt::CFG_SETTINGS, &settings).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        }
                        _ => {}
                    },

                    ConnState::Configuration => match pid {
                        pkt::CFG_COOKIE_REQUEST => {
                            let mut c = 0;
                            if let Ok(key) = read_string(&payload, &mut c) {
                                let r = write_cookie_response_empty(&key);
                                stream.send_packet(pkt::CFG_COOKIE_RESPONSE, &r).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                            }
                        }
                        pkt::CFG_SELECT_KNOWN_PACKS => {
                            stream.send_packet(pkt::CFG_SELECT_KNOWN_PACKS_RESP, &write_empty_known_packs())
                                .await
                                .map_err(|e| transient(e.to_string(), play_started_at))?;
                        }
                        pkt::CFG_KEEP_ALIVE => {
                            stream.send_packet(pkt::CFG_KEEP_ALIVE_RESP, &payload).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        }
                        pkt::CFG_PING => {
                            stream.send_packet(pkt::CFG_PONG, &payload).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        }
                        pkt::CFG_DISCONNECT => {
                            let mut c = 0;
                            let reason = parse_anonymous_nbt_text(&payload, &mut c).unwrap_or_else(|_| "config_disconnect".into());
                            println!("[bot][{}] kicked: {reason}", cfg.bot_id);
                            emit_event(ws_tx, &cfg.bot_id, "bot_kicked", json!({ "reason": reason }));
                            return Err(transient(format!("config_disconnect: {reason}"), play_started_at));
                        }
                        pkt::CFG_FINISH_CONFIGURATION => {
                            stream.send_packet(pkt::CFG_FINISH_CONFIGURATION_ACK, &[]).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                            state = ConnState::Play;
                            let settings = write_client_settings(cfg.view_distance);
                            stream.send_packet(pkt::PLAY_SETTINGS, &settings).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        }
                        _ => {}
                    },

                    ConnState::Play => match pid {
                        pkt::PLAY_LOGIN => {
                            entities.clear();
                            inventory.clear();
                            player_registry.clear();
                            follow_rt.on_respawn();
                            respawn_sent = false;
                            if play_started_at.is_none() {
                                play_started_at = Some(Instant::now());
                            }
                            let parsed_login = parse_play_login(&payload);
                            if let Some((eid, dim_name, gm)) = parsed_login {
                                self_entity_id = Some(eid);
                                current_dimension = dim_name.clone();
                                current_game_mode = gm.to_string();
                                world.set_dimension(&dim_name);
                                let mut s = status.write().await;
                                s.connected = true;
                                s.logged_in = true;
                                s.action = "afk".to_string();
                                s.dimension = dim_name;
                                s.game_mode = gm.to_string();
                                s.combat_mode = persist.combat.mode.clone();
                            } else {
                                let mut s = status.write().await;
                                s.connected = true;
                                s.logged_in = true;
                                s.action = "afk".to_string();
                                s.combat_mode = persist.combat.mode.clone();
                            }
                            // MC 1.21.6+/26.3：告知服务端客户端已加载完成
                            let _ = stream.send_packet(pkt::PLAY_PLAYER_LOADED, &[]).await;

                            emit_event(ws_tx, &cfg.bot_id, "bot_ready", json!({
                                "username": real_name,
                                "engine": "rust_afk",
                            }));
                            if !spawned_emitted {
                                spawned_emitted = true;
                                emit_event(ws_tx, &cfg.bot_id, "bot_spawned", json!({
                                    "position": { "x": pos.x, "y": pos.y, "z": pos.z },
                                }));
                                if persist.plugins.auto_afk {
                                    delayed_queue.schedule(persist.plugins.afk_delay_ms, "/afk".into(), 0);
                                }
                                if persist.plugins.auto_afkfarm {
                                    delayed_queue.schedule(persist.plugins.afk_delay_ms + 1500, "/afkfarm".into(), 1);
                                }
                                if persist.plugins.auto_afk_super {
                                    delayed_queue.schedule(persist.plugins.afk_delay_ms + 3000, "/afk super".into(), 2);
                                }
                            }
                        }
                        pkt::PLAY_RESPAWN => {
                            let mut c = 0usize;
                            if let Some((dim_name, gm)) = parse_spawn_info(&payload, &mut c) {
                                current_dimension = dim_name.clone();
                                current_game_mode = gm.to_string();
                                world.set_dimension(&dim_name);
                                let mut s = status.write().await;
                                s.dimension = dim_name;
                                s.game_mode = gm.to_string();
                            }
                            entities.clear();
                            world.clear();
                            active_path = None;
                            controls.sneak = false;
                            villager_trade.in_vehicle = false;
                            villager_trade.vehicle_id = None;
                            physics.reset_velocity();
                            auto_eat_rt.on_respawn();
                            current_health = 20.0;
                            current_food = 20;
                            follow_rt.on_respawn();
                            respawn_sent = false;
                        }
                        pkt::PLAY_GAME_STATE_CHANGE => {
                            let mut c = 0usize;
                            if let (Ok(reason), Ok(val)) = (read_i8(&payload, &mut c), read_f32(&payload, &mut c)) {
                                time_state.on_game_state_change(reason, val);
                                if reason == 3 {
                                    let gm = game_mode_name(val as i8);
                                    current_game_mode = gm.to_string();
                                    status.write().await.game_mode = gm.to_string();
                                }
                            }
                        }
                        pkt::PLAY_KEEP_ALIVE => {
                            stream.send_packet(pkt::PLAY_KEEP_ALIVE_RESP, &payload).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        }
                        pkt::PLAY_PING => {
                            stream.send_packet(pkt::PLAY_PONG, &payload).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        }
                        pkt::PLAY_PING_RESPONSE => {
                            let mut c = 0usize;
                            if let Ok(resp_id) = read_i64(&payload, &mut c) {
                                if let Some((sent_id, sent_at)) = pending_ping {
                                    if resp_id == sent_id {
                                        let rtt = sent_at.elapsed().as_millis().min(i32::MAX as u128) as i32;
                                        status.write().await.ping = rtt;
                                        pending_ping = None;
                                    }
                                }
                            }
                        }
                        pkt::PLAY_COOKIE_REQUEST => {
                            let mut c = 0;
                            if let Ok(key) = read_string(&payload, &mut c) {
                                let r = write_cookie_response_empty(&key);
                                stream.send_packet(pkt::PLAY_COOKIE_RESPONSE, &r).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                            }
                        }
                        pkt::PLAY_START_CONFIGURATION => {
                            stream.send_packet(pkt::PLAY_CONFIGURATION_ACK, &[]).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                            state = ConnState::Configuration;
                        }
                        pkt::PLAY_POSITION => {
                            let prev_pos = (pos.x, pos.y, pos.z);
                            if handle_play_position(&mut stream, &payload, &mut pos, &mut yaw, &mut pitch)
                                .await
                                .map_err(|e| transient(e, play_started_at))?
                            {
                                // 服务端传送（含 /tpask 被目标接受后的传送）会使旧路径立刻失效；
                                // 若不在此清掉 active_path，下一 tick action_tick 会把 Bot 写回旧路径的下一格。
                                let jumped = ((pos.x - prev_pos.0).powi(2)
                                    + (pos.y - prev_pos.1).powi(2)
                                    + (pos.z - prev_pos.2).powi(2))
                                .sqrt();
                                if jumped > 0.05 {
                                    physics.reset_velocity();
                                }
                                if jumped > 3.0 {
                                    active_path = None;
                                    let was_moving = controls.forward
                                        || controls.backward
                                        || controls.left
                                        || controls.right;
                                    controls.forward = false;
                                    controls.backward = false;
                                    controls.left = false;
                                    controls.right = false;
                                    if was_moving {
                                        let _ = stream
                                            .send_packet(
                                                pkt::PLAY_PLAYER_INPUT,
                                                &encode_player_input(controls.to_input_flags()),
                                            )
                                            .await;
                                    }
                                    follow_rt.last_replan_at = None;
                                    follow_rt.last_path_goal = None;
                                    follow_rt.last_tpask_at = None;
                                    follow_rt.in_formation_settled = false;
                                    follow_rt.consecutive_path_failures = 0;
                                    follow_rt.path_failed_since = None;
                                    follow_rt.partial_best_dist = None;
                                    follow_rt.partial_progress_at = None;
                                    follow_rt.floating_ticks = 0;
                                    if follow_rt.sprinting {
                                        follow_rt.sprinting = false;
                                        if let Some(eid) = self_entity_id {
                                            let _ = stream
                                                .send_packet(
                                                    pkt::PLAY_ENTITY_ACTION,
                                                    &encode_entity_action(eid, 2, 0),
                                                )
                                                .await;
                                        }
                                    }
                                }
                                let mut s = status.write().await;
                                s.position = pos.clone();
                                s.yaw = yaw;
                                s.pitch = pitch;
                            }
                        }
                        pkt::PLAY_SPAWN_ENTITY => entities.on_spawn(&payload),
                        pkt::PLAY_REL_ENTITY_MOVE | pkt::PLAY_ENTITY_MOVE_LOOK => entities.on_stepped_move(&payload),
                        pkt::PLAY_SYNC_ENTITY_POSITION => entities.on_sync_position(&payload),
                        pkt::PLAY_ENTITY_TELEPORT => entities.on_teleport(&payload),
                        pkt::PLAY_ENTITY_DESTROY => {
                            let removed_ids = entities.on_destroy(&payload);
                            if !removed_ids.is_empty() {
                                if persist.follow.enabled {
                                    let riding_id = follow_rt.riding_target_id;
                                    let vehicle_id = if villager_trade.in_vehicle {
                                        villager_trade.vehicle_id
                                    } else {
                                        None
                                    };
                                    let hit_riding = riding_id
                                        .map(|id| removed_ids.contains(&id))
                                        .unwrap_or(false)
                                        || vehicle_id
                                            .map(|id| removed_ids.contains(&id))
                                            .unwrap_or(false);
                                    if hit_riding {
                                        follow_rt.was_riding_target = false;
                                        follow_rt.riding_target_id = None;
                                        follow_rt.riding_vehicle_id = None;
                                        follow_rt.riding_since = None;
                                        villager_trade.in_vehicle = false;
                                        villager_trade.vehicle_id = None;
                                        follow_rt.dismount_count += 1;
                                        follow_rt.dismounted_at = Some(std::time::Instant::now());
                                        follow_rt.request_unmount_sneak("target_entity_destroyed");
                                        active_path = None;
                                    }
                                }
                                if villager_trade.in_vehicle {
                                    if let Some(vid) = villager_trade.vehicle_id {
                                        if removed_ids.contains(&vid) {
                                            villager_trade.in_vehicle = false;
                                            villager_trade.vehicle_id = None;
                                        }
                                    }
                                }
                            }
                        }
                        pkt::PLAY_PLAYER_INFO => {
                            player_registry.on_player_info(&payload);
                        }
                        pkt::PLAY_PLAYER_REMOVE => {
                            let removed = player_registry.on_player_remove(&payload);
                            if persist.follow.enabled
                                && removed
                                    .iter()
                                    .any(|n| n.eq_ignore_ascii_case(&persist.follow.player))
                            {
                                follow_rt.on_target_removed();
                            }
                        }
                        pkt::PLAY_HELD_ITEM_SLOT => inventory.on_held_item(&payload),
                        pkt::PLAY_WINDOW_ITEMS => {
                            if !open_window.on_window_items(&payload) {
                                inventory.on_window_items(&payload);
                            }
                        }
                        pkt::PLAY_SET_SLOT => {
                            if !open_window.on_set_slot(&payload) {
                                inventory.on_set_slot(&payload);
                            }
                        }
                        pkt::PLAY_OPEN_WINDOW => {
                            let _ = open_window.on_open_window(&payload);
                        }
                        pkt::PLAY_CLOSE_WINDOW => {
                            let mut c = 0usize;
                            if let Ok(wid) = read_varint(&payload, &mut c) {
                                villager_trade.on_window_closed(wid);
                                open_window.on_close_window(wid);
                            }
                        }
                        pkt::PLAY_SET_PASSENGERS => {
                            update_passengers_state(&payload, self_entity_id, &mut entities, &mut villager_trade);
                        }
                        pkt::PLAY_TRADE_LIST => {
                            villager_trade.on_trade_list(&payload);
                        }
                        pkt::PLAY_CUSTOM_PAYLOAD => {
                            let (_, updated_pos) = servux.on_payload_with_block_pos(&payload);
                            if servux.handshake_mismatch {
                                servux.handshake_mismatch = false;
                                let unreg = servux.build_unregister_packet();
                                let _ = stream.send_packet(pkt::PLAY_CUSTOM_PAYLOAD_CS, &unreg).await;
                            }
                            if servux.handshake_ok && !pending_servux_handshake.is_empty() {
                                servux_hs_deadline = None;
                                let now = Instant::now();
                                let queued = std::mem::take(&mut pending_servux_handshake);
                                for (qx, qy, qz, waiter) in queued {
                                    if waiter.deadline <= now {
                                        let _ = waiter.reply.send(Ok(json!({
                                            "success": false,
                                            "x": qx, "y": qy, "z": qz,
                                            "error": format!("Servux read timeout at ({qx},{qy},{qz})"),
                                        })));
                                        continue;
                                    }
                                    let key = (qx, qy, qz);
                                    let first = !pending_servux_blocks.contains_key(&key);
                                    pending_servux_blocks.entry(key).or_default().push(waiter);
                                    if first {
                                        servux.clear_block_result(key);
                                        let req_pkt = servux.build_block_entity_request(qx, qy, qz);
                                        let _ = stream.send_packet(pkt::PLAY_CUSTOM_PAYLOAD_CS, &req_pkt).await;
                                    }
                                }
                            } else if servux.handshake_failed && !pending_servux_handshake.is_empty() {
                                servux_hs_deadline = None;
                                let err_msg = servux
                                    .last_error
                                    .clone()
                                    .unwrap_or_else(|| "handshake failed".to_string());
                                for (qx, qy, qz, waiter) in std::mem::take(&mut pending_servux_handshake) {
                                    let _ = waiter.reply.send(Ok(json!({
                                        "success": false,
                                        "x": qx, "y": qy, "z": qz,
                                        "error": format!("Servux not available: {err_msg}"),
                                    })));
                                }
                            }
                            if let Some(key) = updated_pos {
                                dispatch_servux_block_result(key, &mut servux, &mut pending_servux_blocks);
                            }
                        }
                        pkt::PLAY_UPDATE_TIME => {
                            time_state.on_update_time(&payload);
                        }
                        pkt::PLAY_MAP_CHUNK => {
                            world.set_center(pos.x, pos.z);
                            if let Err(e) = world.on_map_chunk(&payload) {
                                eprintln!("[world][{}] chunk decode skip: {e}", cfg.bot_id);
                            }
                            if world_trim_at.elapsed() >= Duration::from_secs(15) {
                                world.trim_far_chunks(pos.x, pos.z, cfg.chunk_retention_radius);
                                world_trim_at = Instant::now();
                            }
                        }
                        pkt::PLAY_BLOCK_CHANGE => {
                            let _ = world.on_block_change(&payload);
                        }
                        pkt::PLAY_MULTI_BLOCK_CHANGE => {
                            let _ = world.on_multi_block_change(&payload);
                        }
                        pkt::PLAY_UNLOAD_CHUNK => {
                            world.on_unload_chunk(&payload);
                        }
                        pkt::PLAY_CHUNK_BATCH_FINISHED => {
                            let ack = encode_chunk_batch_received(25.0);
                            let _ = stream.send_packet(pkt::PLAY_CHUNK_BATCH_RECEIVED, &ack).await;
                        }
                        pkt::PLAY_UPDATE_HEALTH => {
                            let mut c = 0;
                            if let (Ok(h), Ok(f)) = (read_f32(&payload, &mut c), read_varint(&payload, &mut c)) {
                                if let Ok(sat) = read_f32(&payload, &mut c) {
                                    if sat.is_finite() {
                                        auto_eat_rt.food_saturation = sat.max(0.0);
                                    }
                                }
                                current_health = h;
                                current_food = f;
                                {
                                    let mut s = status.write().await;
                                    s.health = h;
                                    s.food = f;
                                }
                                if h > 0.0 {
                                    respawn_sent = false;
                                } else if !respawn_sent {
                                    respawn_sent = true;
                                    ess_shim.record_death(pos.x, pos.y, pos.z);
                                    emit_event(ws_tx, &cfg.bot_id, "bot_death", json!({}));
                                    if persist.plugins.auto_respawn {
                                        let mut cmd = Vec::with_capacity(2);
                                        write_varint(0, &mut cmd);
                                        let _ = stream.send_packet(pkt::PLAY_CLIENT_COMMAND, &cmd).await;
                                    }
                                }
                            }
                        }
                        pkt::PLAY_DEATH_COMBAT_EVENT => {
                            let mut c = 0usize;
                            let target_id = read_varint(&payload, &mut c).ok();
                            let is_self = target_id.is_none() || self_entity_id.is_none() || target_id == self_entity_id;
                            if is_self && !respawn_sent {
                                respawn_sent = true;
                                emit_event(ws_tx, &cfg.bot_id, "bot_death", json!({}));
                                if persist.plugins.auto_respawn {
                                    let mut cmd = Vec::with_capacity(2);
                                    write_varint(0, &mut cmd);
                                    let _ = stream.send_packet(pkt::PLAY_CLIENT_COMMAND, &cmd).await;
                                }
                            }
                        }
                        pkt::PLAY_SYSTEM_CHAT => {
                            let mut c = 0;
                            match parse_anonymous_nbt_text(&payload, &mut c) {
                                Ok(text) if !text.is_empty() => {
                                    let display = if fold_repl { fold_replacement_chars(&text, fold_min_run) } else { text.clone() };
                                    // 单 Bot 终端已标明实例名，默认不加 [chat][bot_id] 避免误以为所有消息都是该 Bot 发送；
                                    // 多 Bot 同进程调试可设 VMT_RUST_AFK_CHAT_PREFIX=1 恢复来源前缀。
                                    if fold_repl_chat_prefix {
                                        println!("[chat][{}] {}", cfg.bot_id, display);
                                    } else {
                                        println!("{}", display);
                                    }
                                    emit_event(ws_tx, &cfg.bot_id, "bot_message", json!({ "message": text }));
                                    let plain = strip_mc_format(&text);
                                    // 若粉丝群消息解码后仍只剩标签头（无发送者/正文），输出前 256 字节供精准定位 NBT 结构
                                    if plain.trim() == "[粉丝群]" || plain.trim() == "▌[粉丝群]" {
                                        let preview_len = payload.len().min(256);
                                        let hex: String = payload[..preview_len].iter().map(|b| format!("{b:02x}")).collect();
                                        eprintln!("[chat-diag][{}] truncated fans msg len={} hex={hex}", cfg.bot_id, payload.len());
                                    }
                                    if afk_pending_farm {
                                        if plain.contains("已启用") {
                                            afk_pending_farm = false;
                                        } else if plain.contains("已关闭") && afk_farm_reenables < 2 {
                                            afk_pending_farm = false;
                                            afk_farm_reenables += 1;
                                            delayed_queue.schedule(3000, "/afkfarm".into(), 1);
                                        }
                                    }
                                    if afk_pending_super {
                                        if plain.contains("进入确认") {
                                            afk_pending_super = false;
                                            delayed_queue.schedule(persist.plugins.confirm_delay_ms, "/afk super".into(), 2);
                                        } else if plain.contains("已启用") {
                                            afk_pending_super = false;
                                        }
                                    }
                                }
                                Ok(_) => {}
                                Err(e) => {
                                    eprintln!("[chat][{}] system_chat decode err: {e}", cfg.bot_id);
                                }
                            }
                        }
                        pkt::PLAY_PLAYER_CHAT => {
                            let mut c = 0;
                            if read_varint(&payload, &mut c).is_ok()
                                && read_uuid(&payload, &mut c).is_ok()
                                && read_varint(&payload, &mut c).is_ok()
                            {
                                let has_sig = read_bool(&payload, &mut c).unwrap_or(false);
                                if has_sig {
                                    if payload.len().saturating_sub(c) < 256 {
                                        continue;
                                    }
                                    c += 256;
                                }
                                if let Ok(plain) = read_string(&payload, &mut c) {
                                    if !plain.is_empty() {
                                        let display = if fold_repl { fold_replacement_chars(&plain, fold_min_run) } else { plain.clone() };
                                        if fold_repl_chat_prefix {
                                            println!("[chat][{}] {}", cfg.bot_id, display);
                                        } else {
                                            println!("{}", display);
                                        }
                                        emit_event(ws_tx, &cfg.bot_id, "bot_message", json!({ "message": plain }));
                                    }
                                }
                            }
                        }
                        pkt::PLAY_KICK_DISCONNECT => {
                            let mut c = 0;
                            let reason = parse_anonymous_nbt_text(&payload, &mut c).unwrap_or_else(|_| "kicked".into());
                            println!("[bot][{}] kicked: {reason}", cfg.bot_id);
                            emit_event(ws_tx, &cfg.bot_id, "bot_kicked", json!({ "reason": reason }));
                            return Err(transient(format!("kicked: {reason}"), play_started_at));
                        }
                        _ => {}
                    },
                }
            }

            // 非阻塞延迟任务调度：仅在 Play 状态到期时弹出执行，期间绝不阻塞 TCP / KeepAlive / WS
            _ = async {
                match next_due {
                    Some(due) => sleep_until(due).await,
                    None => std::future::pending::<()>().await,
                }
            }, if state == ConnState::Play && next_due.is_some() => {
                let now = Instant::now();
                while let Some((cmd_text, kind)) = delayed_queue.pop_if_ready(now) {
                    if let Some(pkt_body) = write_chat_command(&cmd_text) {
                        stream.send_packet(pkt::PLAY_CHAT_COMMAND, &pkt_body).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        if kind == 1 { afk_pending_farm = true; }
                        if kind == 2 { afk_pending_super = true; }
                    }
                }
            }

            cmd = cmd_rx.recv() => {
                match cmd {
                    Some(BotCmd::Stop) | None => return Ok(SessionExit::Stop),
                    Some(BotCmd::SendChat(text)) if state == ConnState::Play => {
                        if let Some(shim_res) = ess_shim.handle(&text, &real_name, (pos.x, pos.y, pos.z)) {
                            match shim_res {
                                Ok(Some(tp_cmd)) => {
                                    if let Some(body) = write_chat_command(&tp_cmd) {
                                        stream.send_packet(pkt::PLAY_CHAT_COMMAND, &body).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                                    }
                                }
                                Ok(None) => {}
                                Err(reason) => eprintln!("ESS 模拟命令失败({}): {}", text, reason),
                            }
                        } else if text.starts_with('/') {
                            if let Some(body) = write_chat_command(&text) {
                                stream.send_packet(pkt::PLAY_CHAT_COMMAND, &body).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                            }
                        } else if let Some(body) = write_chat_message(&text) {
                            stream.send_packet(pkt::PLAY_CHAT_MESSAGE, &body).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        }
                    }
                    Some(BotCmd::RunCommand(cmd_text)) if state == ConnState::Play => {
                        if let Some(shim_res) = ess_shim.handle(&cmd_text, &real_name, (pos.x, pos.y, pos.z)) {
                            match shim_res {
                                Ok(Some(tp_cmd)) => {
                                    if let Some(body) = write_chat_command(&tp_cmd) {
                                        stream.send_packet(pkt::PLAY_CHAT_COMMAND, &body).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                                    }
                                }
                                Ok(None) => {}
                                Err(reason) => eprintln!("ESS 模拟命令失败({}): {}", cmd_text, reason),
                            }
                        } else if let Some(body) = write_chat_command(&cmd_text) {
                            stream.send_packet(pkt::PLAY_CHAT_COMMAND, &body).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        }
                    }
                    Some(BotCmd::AttackEntity(eid)) if state == ConnState::Play => {
                        stream.send_packet(pkt::PLAY_ATTACK, &write_attack_packet(eid)).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        stream.send_packet(pkt::PLAY_PUNCH, &[]).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        persist.combat.attacks_total += 1;
                    }
                    Some(BotCmd::SetCombat { mode, range, interval_ms, targets }) => {
                        if CombatConfig::is_valid_mode(&mode) {
                            persist.combat.mode = mode;
                            if let Some(r) = range {
                                if r.is_finite() { persist.combat.range = r.clamp(1.0, 12.0); }
                            }
                            if let Some(ms) = interval_ms { persist.combat.interval_ms = ms.clamp(200, 10000); }
                            if let Some(ts) = targets { persist.combat.targets = ts; }
                            status.write().await.combat_mode = persist.combat.mode.clone();
                        }
                    }
                    Some(BotCmd::StopCombat) => {
                        persist.combat.mode = "off".to_string();
                        status.write().await.combat_mode = "off".to_string();
                    }
                    Some(BotCmd::GetCombat(reply)) => {
                        let _ = reply.send(persist.combat.status_json(entities.entities.len()));
                    }
                    Some(BotCmd::GetNearbyEntities { range, reply }) => {
                        let _ = reply.send(entities.nearby_json(pos.x, pos.y, pos.z, range));
                    }
                    Some(BotCmd::GetInventory(reply)) => {
                        let _ = reply.send(inventory.to_json());
                    }
                    Some(BotCmd::SelectHotbar(slot)) if state == ConnState::Play => {
                        let clamped = slot.min(8);
                        stream.send_packet(pkt::PLAY_HELD_ITEM_SLOT_CS, &write_held_item_packet(clamped)).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        inventory.held_slot = clamped;
                    }
                    Some(BotCmd::DropHeld { all }) if state == ConnState::Play => {
                        stream.send_packet(pkt::PLAY_BLOCK_DIG, &write_block_dig_action(if all { 3 } else { 4 })).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                    }
                    Some(BotCmd::SwapHands) if state == ConnState::Play => {
                        stream.send_packet(pkt::PLAY_BLOCK_DIG, &write_block_dig_action(6)).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                    }
                    Some(BotCmd::ClickSlot { window_id, slot, button, mode }) if state == ConnState::Play => {
                        let body = write_window_click_basic(window_id, inventory.state_id, slot, button, mode);
                        stream.send_packet(pkt::PLAY_WINDOW_CLICK, &body).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                    }
                    Some(BotCmd::CloseWindow(window_id)) if state == ConnState::Play => {
                        let mut b = Vec::with_capacity(4);
                        write_varint(window_id, &mut b);
                        stream.send_packet(pkt::PLAY_CLOSE_WINDOW_CS, &b).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                    }
                    Some(BotCmd::GetPlugins(reply)) => {
                        let _ = reply.send(json!({
                            "auto_afk": { "enabled": persist.plugins.auto_afk, "delay_ms": persist.plugins.afk_delay_ms },
                            "auto_afkfarm": { "enabled": persist.plugins.auto_afkfarm, "delay_ms": persist.plugins.afk_delay_ms, "pending": afk_pending_farm },
                            "auto_afk_super": { "enabled": persist.plugins.auto_afk_super, "confirm_delay_ms": persist.plugins.confirm_delay_ms, "pending": afk_pending_super },
                            "auto_respawn": { "enabled": persist.plugins.auto_respawn },
                            "auto_eat": { "enabled": persist.auto_eat.enabled, "start_at": persist.auto_eat.start_at, "eating": auto_eat_rt.is_eating() },
                        }));
                    }
                    Some(BotCmd::ConfigurePlugins {
                        auto_afk, auto_afkfarm, auto_afk_super, auto_respawn, afk_delay_ms, confirm_delay_ms, apply_now,
                    }) => {
                        if let Some(v) = auto_afk { persist.plugins.auto_afk = v; }
                        if let Some(v) = auto_afkfarm { persist.plugins.auto_afkfarm = v; }
                        if let Some(v) = auto_afk_super { persist.plugins.auto_afk_super = v; }
                        if let Some(v) = auto_respawn { persist.plugins.auto_respawn = v; }
                        if let Some(v) = afk_delay_ms { persist.plugins.afk_delay_ms = v.clamp(0, 600_000); }
                        if let Some(v) = confirm_delay_ms { persist.plugins.confirm_delay_ms = v.clamp(500, 120_000); }
                        if apply_now && state == ConnState::Play {
                            if persist.plugins.auto_afk {
                                delayed_queue.schedule(0, "/afk".into(), 0);
                            }
                            if persist.plugins.auto_afkfarm {
                                delayed_queue.schedule(1200, "/afkfarm".into(), 1);
                            }
                            if persist.plugins.auto_afk_super {
                                delayed_queue.schedule(2400, "/afk super".into(), 2);
                            }
                        }
                    }
                    Some(BotCmd::PreviewContainerAt { x, y, z, timeout_ms, reply }) => {
                        if state != ConnState::Play {
                            let _ = reply.send(Err("Bot 尚未进入 Play 状态".to_string()));
                        } else if pending_servux_blocks.len() + pending_servux_handshake.len() >= MAX_PENDING_SERVUX_BLOCKS {
                            let _ = reply.send(Ok(json!({
                                "success": false,
                                "x": x, "y": y, "z": z,
                                "error": "Servux concurrent request queue busy",
                            })));
                        } else {
                            let dur = Duration::from_millis(timeout_ms.clamp(300, 20_000));
                            let waiter = PendingServuxBlock {
                                deadline: Instant::now() + dur,
                                reply,
                            };
                            if servux.handshake_ok {
                                let key = (x, y, z);
                                let first = !pending_servux_blocks.contains_key(&key);
                                pending_servux_blocks.entry(key).or_default().push(waiter);
                                if first {
                                    servux.clear_block_result(key);
                                    let req_pkt = servux.build_block_entity_request(x, y, z);
                                    if let Err(e) = stream.send_packet(pkt::PLAY_CUSTOM_PAYLOAD_CS, &req_pkt).await {
                                        if let Some(waiters) = pending_servux_blocks.remove(&key) {
                                            let msg = e.to_string();
                                            for w in waiters {
                                                let _ = w.reply.send(Err(msg.clone()));
                                            }
                                        }
                                        return Err(transient(e.to_string(), play_started_at));
                                    }
                                }
                            } else {
                                pending_servux_handshake.push((x, y, z, waiter));
                                if servux_hs_deadline.is_none() {
                                    servux.handshake_mismatch = false;
                                    servux.handshake_failed = false;
                                    servux_hs_deadline = Some(Instant::now() + Duration::from_millis(3000));
                                    let hs_pkt = servux.build_handshake_packet();
                                    if let Err(e) = stream.send_packet(pkt::PLAY_CUSTOM_PAYLOAD_CS, &hs_pkt).await {
                                        servux_hs_deadline = None;
                                        let msg = e.to_string();
                                        for (_qx, _qy, _qz, w) in std::mem::take(&mut pending_servux_handshake) {
                                            let _ = w.reply.send(Err(msg.clone()));
                                        }
                                        return Err(transient(msg, play_started_at));
                                    }
                                }
                            }
                        }
                    }
                    Some(BotCmd::GenericRpc { method, params, reply }) => {
                        let now_ms = SystemTime::now()
                            .duration_since(UNIX_EPOCH)
                            .map(|d| d.as_millis() as u64)
                            .unwrap_or(0);
                        let res = handle_generic_rpc(
                            &method,
                            &params,
                            state == ConnState::Play,
                            now_ms,
                            &cfg,
                            &real_name,
                            &current_dimension,
                            &current_game_mode,
                            self_entity_id,
                            &mut stream,
                            &mut pos,
                            &mut yaw,
                            &mut pitch,
                            &mut block_seq,
                            &mut open_window,
                            &mut world,
                            &mut entities,
                            &mut inventory,
                            &mut controls,
                            &mut active_path,
                            &mut printer,
                            &mut villager_trade,
                            &mut servux,
                            &mut time_state,
                            &mut ess_shim,
                            &mut persist.combat,
                            &mut iceboat,
                            &mut persist.follow,
                            &mut follow_rt,
                            &mut persist.auto_eat,
                            &mut auto_eat_rt,
                            current_food,
                            current_health,
                            &mut physics,
                            &player_registry,
                        )
                        .await;
                        let _ = reply.send(res);
                        if follow_rt.reconnect_requested {
                            follow_rt.reconnect_requested = false;
                            return Ok(SessionExit::Reconnect);
                        }
                    }
                    _ => {}
                }
            }

            _ = servux_tick.tick(), if state == ConnState::Play && (!pending_servux_blocks.is_empty() || servux_hs_deadline.is_some()) => {
                let now = Instant::now();
                // 1) 派发可能在同步 pump_play_until 期间已经收到的回包
                let ready_keys: Vec<(i32, i32, i32)> = pending_servux_blocks
                    .keys()
                    .copied()
                    .filter(|k| servux.has_block_result(*k))
                    .collect();
                for key in ready_keys {
                    dispatch_servux_block_result(key, &mut servux, &mut pending_servux_blocks);
                }
                // 2) 清理已超时的单个等待者
                let mut empty_keys = Vec::new();
                for (&(x, y, z), waiters) in pending_servux_blocks.iter_mut() {
                    let mut idx = 0;
                    while idx < waiters.len() {
                        if waiters[idx].deadline <= now {
                            let w = waiters.swap_remove(idx);
                            let _ = w.reply.send(Ok(json!({
                                "success": false,
                                "x": x, "y": y, "z": z,
                                "error": format!("Servux read timeout at ({x},{y},{z})"),
                            })));
                        } else {
                            idx += 1;
                        }
                    }
                    if waiters.is_empty() {
                        empty_keys.push((x, y, z));
                    }
                }
                for key in empty_keys {
                    pending_servux_blocks.remove(&key);
                }
                // 3) 握手超时兜底
                if let Some(hs_dl) = servux_hs_deadline {
                    if now >= hs_dl {
                        servux_hs_deadline = None;
                        let err_msg = servux
                            .last_error
                            .clone()
                            .unwrap_or_else(|| "handshake timeout".to_string());
                        for (qx, qy, qz, waiter) in std::mem::take(&mut pending_servux_handshake) {
                            let _ = waiter.reply.send(Ok(json!({
                                "success": false,
                                "x": qx, "y": qy, "z": qz,
                                "error": format!("Servux not available: {err_msg}"),
                            })));
                        }
                    }
                }
            }

            _ = sleep_until(last_rx_at + READ_TIMEOUT) => {
                return Err(transient("读取协议包超时 (90s 无数据)".to_string(), play_started_at));
            }

            _ = combat_tick.tick(), if state == ConnState::Play && persist.combat.mode != "off" && !auto_eat_rt.is_eating() => {
                // guard 守护模式：偏离锚点超出 guard_radius 时自动回归
                if persist.combat.mode == "guard" {
                    if let Some((gx, gy, gz)) = persist.combat.guard_pos {
                        let dist = ((pos.x - gx).powi(2) + (pos.z - gz).powi(2)).sqrt();
                        if dist > persist.combat.guard_radius.max(2.0) && active_path.is_none() {
                            if world.enabled && world.loaded_chunk_count() > 0 {
                                let goal = PathGoal::Near(gx.floor() as i32, gy.floor() as i32, gz.floor() as i32, 1);
                                let pr = find_path(&world, (pos.x.floor() as i32, pos.y.floor() as i32, pos.z.floor() as i32), &goal, &PathConfig::default());
                                if pr.found && !pr.steps.is_empty() {
                                    active_path = Some((pr.steps, 0));
                                }
                            } else {
                                let (nyaw, npitch) = compute_look_yaw_pitch((pos.x, pos.y, pos.z), (gx, pos.y, gz));
                                yaw = nyaw;
                                pitch = npitch;
                                controls.forward = true;
                                let _ = stream.send_packet(pkt::PLAY_LOOK, &encode_look(yaw, pitch, movement_flags(true, false))).await;
                                send_tick_end_best_effort(&mut stream).await;
                                let _ = stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await;
                            }
                        } else if controls.forward && active_path.is_none() {
                            controls.forward = false;
                            let _ = stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await;
                        }
                    }
                }
                if last_attack_at.elapsed() >= Duration::from_millis(persist.combat.effective_interval_ms()) {
                    if let Some(target) = entities.pick_target(self_entity_id, pos.x, pos.y, pos.z, &persist.combat) {
                        let (nyaw, npitch) = compute_look_yaw_pitch((pos.x, pos.y + 1.62, pos.z), (target.x, target.y + 0.9, target.z));
                        yaw = nyaw;
                        pitch = npitch;
                        let _ = stream.send_packet(pkt::PLAY_LOOK, &encode_look(yaw, pitch, movement_flags(true, false))).await;
                        send_tick_end_best_effort(&mut stream).await;
                        stream.send_packet(pkt::PLAY_ATTACK, &write_attack_packet(target.id)).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        stream.send_packet(pkt::PLAY_PUNCH, &[]).await.map_err(|e| transient(e.to_string(), play_started_at))?;
                        persist.combat.attacks_total += 1;
                        persist.combat.last_target_id = Some(target.id);
                        persist.combat.last_target_name = Some(target.name.to_string());
                        last_attack_at = Instant::now();
                    }
                }
            }

            _ = action_tick.tick(), if state == ConnState::Play => {
                // 0) 追随状态机与 20Hz action_tick 合拍运行：确保每 50ms tick 至多 1 帧移动 + 1 次 PLAY_TICK_END
                let mut follow_sent_tick_end = false;
                if persist.follow.enabled {
                    follow_rt.pause_interact = auto_eat_rt.is_eating();
                    let now = std::time::Instant::now();
                    follow_sent_tick_end = follow_tick_step_with_physics(
                        &cfg.bot_id,
                        &real_name,
                        &current_dimension,
                        &persist.follow,
                        &mut follow_rt,
                        &player_registry,
                        &entities,
                        &world,
                        &mut inventory,
                        &mut villager_trade,
                        &mut physics,
                        &mut pos,
                        &mut yaw,
                        &mut pitch,
                        &mut controls,
                        &mut active_path,
                        &mut stream,
                        self_entity_id,
                        ws_tx,
                        now,
                    )
                    .await
                    .map_err(|e| transient(e, play_started_at))?;
                }

                // 0.5) 自动进食（非阻塞 20Hz 状态机：副手 / 快捷栏 / 主背包）
                let ae_now_ms = SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .map(|d| d.as_millis() as u64)
                    .unwrap_or(0);
                if let Ok(Some((ate_item, ate_source))) = auto_eat_rt
                    .tick(
                        &persist.auto_eat,
                        &current_game_mode,
                        open_window.window_id.is_some(),
                        current_food,
                        current_health,
                        ae_now_ms,
                        yaw,
                        pitch,
                        &mut block_seq,
                        &mut inventory,
                        &mut stream,
                        std::time::Instant::now(),
                    )
                    .await
                {
                    emit_event(
                        ws_tx,
                        &cfg.bot_id,
                        "auto_eat",
                        json!({ "item": ate_item, "source": ate_source, "food": current_food, "health": current_health }),
                    );
                }

                // 1) A* 路径与自由物理步进（优先走完整 MC 玩家物理引擎：AABB 碰撞 + 重力 + 摩擦 + 跳跃抛物线 + 跨半砖）
                let want_sprint = persist.follow.enabled
                    && !auto_eat_rt.is_eating()
                    && active_path.is_some()
                    && follow_rt.last_distance.map(|d| d > 3.5).unwrap_or(false)
                    && !follow_sent_tick_end;
                if want_sprint != follow_rt.sprinting {
                    if let Some(eid) = self_entity_id {
                        let act = if want_sprint { 1 } else { 2 };
                        let _ = stream
                            .send_packet(
                                pkt::PLAY_ENTITY_ACTION,
                                &encode_entity_action(eid, act, 0),
                            )
                            .await;
                    }
                    follow_rt.sprinting = want_sprint;
                }
                if !follow_sent_tick_end {
                    let moved_res = if world.enabled && world.loaded_chunk_count() > 0 && active_path.is_some() {
                        step_along_path_with_physics(
                            &world,
                            &mut pos,
                            &mut active_path,
                            &mut physics,
                            follow_rt.sprinting,
                        )
                    } else if world.enabled
                        && world.loaded_chunk_count() > 0
                        && active_path.is_none()
                        && !villager_trade.in_vehicle
                        && (controls.forward
                            || controls.backward
                            || controls.left
                            || controls.right
                            || controls.jump
                            || !physics.on_ground
                            || !PlayerPhysics::has_support_below(&world, pos.x, pos.y, pos.z))
                    {
                        if physics.step_tick(&world, &mut pos, yaw, &controls, controls.sprint) {
                            Some((yaw, pitch, physics.on_ground, physics.horizontal_collision))
                        } else {
                            None
                        }
                    } else {
                        let step_speed = if follow_rt.sprinting { 0.275 } else { 0.215 };
                        advance_along_path(&mut pos, &mut active_path, step_speed)
                            .map(|(y, p, og)| (y, p, og, false))
                    };
                    if let Some((nyaw, npitch, on_ground, horiz_col)) = moved_res {
                        yaw = nyaw;
                        pitch = npitch;
                        let mv = encode_position_look(
                            pos.x,
                            pos.y,
                            pos.z,
                            yaw,
                            pitch,
                            movement_flags(on_ground, horiz_col),
                        );
                        let _ = stream.send_packet(pkt::PLAY_POSITION_LOOK, &mv).await;
                        send_tick_end_best_effort(&mut stream).await;
                        let mut s = status.write().await;
                        s.position = pos.clone();
                        s.yaw = yaw;
                        s.pitch = pitch;
                        s.action = if active_path.is_some() { "moving".to_string() } else { s.action.clone() };
                    } else if active_path.is_none() && status.read().await.action == "moving" {
                        status.write().await.action = "afk".to_string();
                    }
                }

                // 1.5) 冰船竞速航点推进
                if iceboat.running {
                    if let Some((wx, wy, wz)) = iceboat.next_waypoint(pos.x, pos.z) {
                        let (nyaw, npitch) = compute_look_yaw_pitch((pos.x, pos.y, pos.z), (wx, wy, wz));
                        yaw = nyaw;
                        pitch = npitch;
                        controls.forward = true;
                        let _ = stream.send_packet(pkt::PLAY_LOOK, &encode_look(yaw, pitch, movement_flags(true, false))).await;
                        send_tick_end_best_effort(&mut stream).await;
                        let _ = stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await;
                        let mut s = status.write().await;
                        s.yaw = yaw;
                        s.pitch = pitch;
                        s.action = "racing".to_string();
                    } else {
                        controls.forward = false;
                        let _ = stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await;
                        emit_event(ws_tx, &cfg.bot_id, "iceboat_done", iceboat.status_json());
                    }
                }

                // 2) 打印机引擎自动驱动（Reconciling / Running）
                let now_ms = SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .map(|d| d.as_millis() as u64)
                    .unwrap_or(0);
                if printer.status_json().get("state").and_then(|v| v.as_str()) == Some("reconciling") {
                    printer.finish_reconcile(now_ms);
                } else if !auto_eat_rt.is_eating() && printer.status_json().get("state").and_then(|v| v.as_str()) == Some("running") {
                    let held_name = inventory
                        .slots
                        .get(&(36 + inventory.held_slot as i16))
                        .map(|s| s.name.as_str());
                    let act = printer.next_action(now_ms, (pos.x, pos.y, pos.z), held_name, |bx, by, bz| {
                        match world.get_block_name(bx, by, bz) {
                            Some(n) => ObservedBlock::simple(n),
                            None => ObservedBlock::air(),
                        }
                    });
                    match act {
                        PrinterTickAction::SelectItem { item } => {
                            let want = norm_id(&item);
                            if let Some(slot_it) = inventory.slots.values().find(|s| (36..=44).contains(&s.slot) && norm_id(&s.name) == want) {
                                let hotbar = (slot_it.slot - 36) as u8;
                                if inventory.held_slot != hotbar {
                                    let _ = stream.send_packet(pkt::PLAY_HELD_ITEM_SLOT_CS, &write_held_item_packet(hotbar)).await;
                                    inventory.held_slot = hotbar;
                                }
                            } else if let Some(main_slot) = inventory.slots.values().find(|s| (9..=35).contains(&s.slot) && s.count > 0 && norm_id(&s.name) == want).map(|s| s.slot) {
                                // 关键修复：快捷栏用完但主背包仍有该材料时，用 mode=2（数字键互换）换入当前快捷栏
                                let target_hb = inventory.held_slot.min(8) as i8;
                                let swap_pkt = write_window_click_basic(0, inventory.state_id, main_slot, target_hb, 2);
                                let _ = stream.send_packet(pkt::PLAY_WINDOW_CLICK, &swap_pkt).await;
                            } else {
                                printer.on_missing_item(&want, now_ms);
                            }
                        }
                        PrinterTickAction::Place { x, y, z, item, face, look_yaw, look_pitch, ref_self, trust_down, place_in_air, force_look_ignore, accurate_v3, .. } => {
                            let want = norm_id(&item);
                            let cx_opt = accurate_v3.as_ref().filter(|v| v.eligible).map(|v| v.cursor_x);
                            let req = PlaceRequest {
                                x, y, z, face, trust_down, place_in_air, ref_self,
                                force_look_ignore,
                                look_yaw, look_pitch,
                                accurate_placement_v3: cx_opt.is_some(),
                                cursor_x: cx_opt,
                                offhand: false,
                            };
                            match resolve_place_plan(if world.enabled { Some(&world) } else { None }, &req, &want, (pos.x, pos.y + 1.62, pos.z)) {
                                Ok(plan) => {
                                    if let (Some(ly), false) = (plan.look_yaw, plan.force_look_ignore) {
                                        let lp = plan.look_pitch.unwrap_or(0.0);
                                        let _ = stream.send_packet(pkt::PLAY_LOOK, &encode_look(ly, lp, movement_flags(true, false))).await;
                                        send_tick_end_best_effort(&mut stream).await;
                                    }
                                    block_seq = block_seq.wrapping_add(1).max(1);
                                    let pkt_buf = encode_block_place(plan.hand, plan.ref_x, plan.ref_y, plan.ref_z, plan.direction, plan.cursor_x, plan.cursor_y, plan.cursor_z, false, false, block_seq);
                                    let _ = stream.send_packet(pkt::PLAY_BLOCK_PLACE, &pkt_buf).await;
                                    let _ = stream.send_packet(pkt::PLAY_PUNCH, &[]).await;
                                    printer.on_place_result(x, y, z, true, None, now_ms);
                                }
                                Err(e) => {
                                    printer.on_place_result(x, y, z, false, Some(&e), now_ms);
                                }
                            }
                        }
                        PrinterTickAction::Dig { x, y, z, .. } => {
                            block_seq = block_seq.wrapping_add(1).max(1);
                            let _ = stream.send_packet(pkt::PLAY_BLOCK_DIG, &encode_block_dig(0, x, y, z, BlockFace::Up, block_seq)).await;
                            let _ = stream.send_packet(pkt::PLAY_BLOCK_DIG, &encode_block_dig(2, x, y, z, BlockFace::Up, block_seq + 1)).await;
                            printer.on_dig_result(x, y, z, true, None, now_ms);
                        }
                        PrinterTickAction::MoveTo { x, y, z, max_offset, .. } => {
                            let goal = PathGoal::Near(x, y, z, max_offset.max(1));
                            let pr = find_path(&world, (pos.x.floor() as i32, pos.y.floor() as i32, pos.z.floor() as i32), &goal, &PathConfig::default());
                            if pr.found && !pr.steps.is_empty() {
                                active_path = Some((pr.steps, 0));
                            }
                        }
                        PrinterTickAction::BatchVerify { targets, .. } => {
                            let res: Vec<crate::printer::VerifyEntry> = targets
                                .into_iter()
                                .map(|bp| {
                                    let obs = match world.get_block_name(bp.x, bp.y, bp.z) {
                                        Some(n) => ObservedBlock::simple(n),
                                        None => ObservedBlock::air(),
                                    };
                                    let ok = world.get_block_name(bp.x, bp.y, bp.z).is_some();
                                    crate::printer::VerifyEntry {
                                        x: bp.x,
                                        y: bp.y,
                                        z: bp.z,
                                        ok,
                                        observed: Some(obs),
                                    }
                                })
                                .collect();
                            printer.on_batch_verify(&res, now_ms);
                        }
                        PrinterTickAction::Completed => {
                            emit_event(ws_tx, &cfg.bot_id, "printer_done", printer.status_json());
                        }
                        PrinterTickAction::Failed { reason } => {
                            emit_event(ws_tx, &cfg.bot_id, "printer_error", json!({ "error": reason }));
                        }
                        _ => {}
                    }
                }
            }

            _ = status_tick.tick() => {
                // 在 Play 状态定期发送 ping_request 测量真实 RTT（ms）
                if state == ConnState::Play {
                    let should_ping = pending_ping
                        .map(|(_, t)| t.elapsed() >= Duration::from_secs(30))
                        .unwrap_or(true);
                    if should_ping {
                        ping_seq = ping_seq.wrapping_add(1);
                        let _ = stream.send_packet(pkt::PLAY_PING_REQUEST, &ping_seq.to_be_bytes()).await;
                        pending_ping = Some((ping_seq, Instant::now()));
                    }
                }
                {
                    let pst = printer.status_json();
                    let p_state = pst.get("state").and_then(|v| v.as_str()).unwrap_or("idle");
                    let derived_action = if p_state == "running" || p_state == "reconciling" {
                        "printing"
                    } else if iceboat.running {
                        "racing"
                    } else if persist.follow.enabled {
                        if follow_rt.was_riding_target {
                            "riding"
                        } else {
                            "following"
                        }
                    } else if persist.combat.mode == "guard" {
                        "guard"
                    } else if persist.combat.mode != "off" {
                        "combat"
                    } else if active_path.is_some() {
                        "moving"
                    } else {
                        "afk"
                    };
                    let derived_region = if p_state == "running" || p_state == "reconciling" {
                        "build"
                    } else if iceboat.running {
                        "race"
                    } else if persist.follow.enabled {
                        "follow"
                    } else {
                        "unknown"
                    };
                    let mut s = status.write().await;
                    s.combat_mode = persist.combat.mode.clone();
                    s.entity_count = entities.entities.len();
                    s.inventory = inventory.aggregated_items();
                    s.action = derived_action.to_string();
                    s.region_label = derived_region.to_string();
                }
                let snap = status.read().await.clone();
                if snap.connected {
                    emit_status(ws_tx, &snap);
                }
            }
        }
    }
}

/// 通过完整 MC 物理引擎沿着 A* 路径航点推进 1 个 20Hz tick（50ms）。
fn step_along_path_with_physics(
    world: &WorldState,
    pos: &mut Position,
    active_path: &mut Option<(Vec<PathStep>, usize)>,
    physics: &mut PlayerPhysics,
    sprinting: bool,
) -> Option<(f32, f32, bool, bool)> {
    let mut finished = false;
    let mut out = None;
    if let Some((ref steps, ref mut idx)) = active_path {
        // 跳过已经到达的航点
        while *idx < steps.len() {
            let st = &steps[*idx];
            let tx = st.x as f64 + 0.5;
            let ty = st.y as f64;
            let tz = st.z as f64 + 0.5;
            let hd = ((tx - pos.x).powi(2) + (tz - pos.z).powi(2)).sqrt();
            if hd < 0.45 && (ty - pos.y).abs() < 0.75 {
                *idx += 1;
            } else {
                break;
            }
        }
        if *idx >= steps.len() {
            finished = true;
        } else {
            let st = &steps[*idx];
            let tx = st.x as f64 + 0.5;
            let ty = st.y as f64;
            let tz = st.z as f64 + 0.5;
            let prefer_jump = matches!(st.action, crate::pathfinder::MoveAction::JumpUp)
                || (ty - pos.y > 0.6);
            let (nyaw, npitch, need_jump) =
                physics.steer_toward((pos.x, pos.y, pos.z), (tx, ty, tz), prefer_jump);
            let mut ctrl = ControlState::default();
            ctrl.forward = true;
            ctrl.jump = need_jump;
            physics.step_tick(world, pos, nyaw, &ctrl, sprinting);
            out = Some((nyaw, npitch, physics.on_ground, physics.horizontal_collision));
        }
    }
    if finished {
        *active_path = None;
    }
    out
}

/// 沿 A* 路径做平滑子格插值移动（50ms/tick：普通步行 0.215 格/tick = 4.30 格/s，疾跑 0.275 格/tick = 5.50 格/s）。
///
/// 具备平地拐角前瞻（corner lookahead），避免每个方块中心都刹停一次造成锯齿顿挫。
/// 返回 `Some((yaw, pitch, on_ground))` 表示本 tick 产生了位置更新；路径走完自动清空为 `None`。
fn advance_along_path(
    pos: &mut Position,
    active_path: &mut Option<(Vec<PathStep>, usize)>,
    max_horiz_step: f64,
) -> Option<(f32, f32, bool)> {
    let mut result = None;
    let mut finished = false;
    if let Some((ref steps, ref mut idx)) = active_path {
        let mut budget = max_horiz_step.max(0.05);
        let mut last_yaw_pitch: Option<(f32, f32)> = None;
        let mut on_ground = true;
        let mut moved_any = false;

        while *idx < steps.len() && budget > 1e-4 {
            let st = &steps[*idx];
            let tx = st.x as f64 + 0.5;
            let ty = st.y as f64;
            let tz = st.z as f64 + 0.5;
            let dx = tx - pos.x;
            let dz = tz - pos.z;
            let dy = ty - pos.y;
            let hd = (dx * dx + dz * dz).sqrt();
            if hd < 0.06 && dy.abs() < 0.06 {
                *idx += 1;
                continue;
            }
            let (nyaw, npitch) = step_yaw_pitch((pos.x, pos.y, pos.z), (tx, ty, tz));
            last_yaw_pitch = Some((nyaw, npitch));
            moved_any = true;

            if hd <= budget && dy.abs() <= 0.6 {
                pos.x = tx;
                pos.y = ty;
                pos.z = tz;
                budget -= hd;
                on_ground = dy.abs() <= 0.05;
                *idx += 1;
                // 若下一航点高度变化较大（跳跃/下落），本 tick 止步以免穿模
                if let Some(next) = steps.get(*idx) {
                    if (next.y as f64 - pos.y).abs() > 0.15 {
                        break;
                    }
                }
            } else {
                let horiz_ratio = if hd > 1e-6 {
                    (budget / hd).min(1.0)
                } else {
                    1.0
                };
                pos.x += dx * horiz_ratio;
                pos.z += dz * horiz_ratio;
                if dy > 0.05 {
                    // 平滑上跳（约 3~4 tick 登上一格台阶），避免瞬移 y 触发反作弊拉回
                    pos.y += dy.min(0.42);
                    on_ground = false;
                } else if dy < -0.05 {
                    pos.y += dy.max(-0.55);
                    on_ground = false;
                } else {
                    pos.y = ty;
                    on_ground = true;
                }
                break;
            }
        }
        if moved_any {
            if let Some((nyaw, npitch)) = last_yaw_pitch {
                result = Some((nyaw, npitch, on_ground));
            }
        }
        if *idx >= steps.len() {
            finished = true;
        }
    }
    if finished {
        *active_path = None;
    }
    result
}

/// 解析 MC 26.3 `packet_set_passengers` (0x6d)，维护载具乘客表与 Bot 骑乘状态。
fn update_passengers_state(
    payload: &[u8],
    self_entity_id: Option<i32>,
    entities: &mut EntityTracker,
    villager_trade: &mut VillagerTradeStateMachine,
) {
    let mut c = 0usize;
    let Ok(vehicle_id) = read_varint(payload, &mut c) else {
        return;
    };
    let Ok(count) = read_varint(payload, &mut c) else {
        return;
    };
    let capped = count.max(0).min(128) as usize;
    let mut passenger_ids = Vec::with_capacity(capped);
    let mut contains_self = false;
    for _ in 0..capped {
        let Ok(pid) = read_varint(payload, &mut c) else {
            break;
        };
        if self_entity_id == Some(pid) {
            contains_self = true;
        }
        passenger_ids.push(pid);
    }
    entities.set_vehicle_passengers(vehicle_id, passenger_ids);
    if self_entity_id.is_some() {
        if contains_self {
            villager_trade.in_vehicle = true;
            villager_trade.vehicle_id = Some(vehicle_id);
        } else if villager_trade.vehicle_id == Some(vehicle_id) {
            villager_trade.in_vehicle = false;
            villager_trade.vehicle_id = None;
        }
    }
}

/// 解析 MC 26.3 `PLAY_POSITION` (0x49) 传送包，按相对标志位更新坐标/视角，并构造完整的
/// 26.3 `PLAY_TELEPORT_CONFIRM` (0x00) 载荷（VarInt teleportId + x/y/z f64 + yaw/pitch f32）。
///
/// 重要：MC 26.3 严格服要求 `teleport_confirm` 必须回显目标坐标与视角，且**禁止**在其后
/// 紧跟多发一帧 forced-move 位置包（两个移动包之间无 `tick_end` 会触发 `invalid_player_movement`）。
fn parse_play_position_update(
    payload: &[u8],
    pos: &mut Position,
    yaw: &mut f32,
    pitch: &mut f32,
) -> Option<(i32, Vec<u8>)> {
    let mut c = 0usize;
    let tp_id = read_varint(payload, &mut c).ok()?;
    let rx = read_f64(payload, &mut c).ok()?;
    let ry = read_f64(payload, &mut c).ok()?;
    let rz = read_f64(payload, &mut c).ok()?;
    let _dx = read_f64(payload, &mut c).ok()?;
    let _dy = read_f64(payload, &mut c).ok()?;
    let _dz = read_f64(payload, &mut c).ok()?;
    let ryaw = read_f32(payload, &mut c).ok()?;
    let rpitch = read_f32(payload, &mut c).ok()?;
    if !(rx.is_finite() && ry.is_finite() && rz.is_finite() && ryaw.is_finite() && rpitch.is_finite()) {
        return None;
    }
    let flags = read_u32(payload, &mut c).unwrap_or(0);
    pos.x = if (flags & 0x01) != 0 { pos.x + rx } else { rx };
    pos.y = if (flags & 0x02) != 0 { pos.y + ry } else { ry };
    pos.z = if (flags & 0x04) != 0 { pos.z + rz } else { rz };
    *yaw = if (flags & 0x08) != 0 { *yaw + ryaw } else { ryaw };
    *pitch = if (flags & 0x10) != 0 { *pitch + rpitch } else { rpitch };

    let mut tc = Vec::with_capacity(38);
    write_varint(tp_id, &mut tc);
    tc.extend_from_slice(&pos.x.to_be_bytes());
    tc.extend_from_slice(&pos.y.to_be_bytes());
    tc.extend_from_slice(&pos.z.to_be_bytes());
    tc.extend_from_slice(&yaw.to_be_bytes());
    tc.extend_from_slice(&pitch.to_be_bytes());
    Some((tp_id, tc))
}

/// 发送 MC 26.3 `PLAY_TICK_END` (0x0d) 空包（忽略写入错误，供 best-effort 移动后调用）。
async fn send_tick_end_best_effort(stream: &mut McStream) {
    let _ = stream.send_packet(pkt::PLAY_TICK_END, &[]).await;
}

/// 处理服务端下发的 `PLAY_POSITION` 传送包：仅发送完整的 26.3 `PLAY_TELEPORT_CONFIRM`。
async fn handle_play_position(
    stream: &mut McStream,
    payload: &[u8],
    pos: &mut Position,
    yaw: &mut f32,
    pitch: &mut f32,
) -> Result<bool, String> {
    let Some((_tp_id, tc)) = parse_play_position_update(payload, pos, yaw, pitch) else {
        return Ok(false);
    };
    stream
        .send_packet(pkt::PLAY_TELEPORT_CONFIRM, &tc)
        .await
        .map_err(|e| e.to_string())?;
    Ok(true)
}

/// 在等待特定异步回包期间保持 KeepAlive / Ping / 窗口 / 交易 / Servux / 区块收发不中断。
#[allow(clippy::too_many_arguments)]
async fn pump_play_until<F>(
    stream: &mut McStream,
    timeout_dur: Duration,
    self_entity_id: Option<i32>,
    pos: &mut Position,
    yaw: &mut f32,
    pitch: &mut f32,
    world: &mut WorldState,
    entities: &mut EntityTracker,
    inventory: &mut InventoryState,
    open_window: &mut OpenWindowState,
    villager_trade: &mut VillagerTradeStateMachine,
    servux: &mut ServuxState,
    time_state: &mut TimeState,
    chat_out: &mut Option<Vec<String>>,
    mut done: F,
) -> Result<bool, String>
where
    F: FnMut(&InventoryState, &OpenWindowState, &VillagerTradeStateMachine, &ServuxState, &[String]) -> bool,
{
    let deadline = Instant::now() + timeout_dur;
    let empty_chat: [String; 0] = [];
    loop {
        {
            let chats: &[String] = chat_out.as_deref().unwrap_or(&empty_chat);
            if done(inventory, open_window, villager_trade, servux, chats) {
                return Ok(true);
            }
        }
        let include_world = world.enabled;
        tokio::select! {
            pkt_res = stream.read_packet(move |pid| want_play_packet_with_world(pid, include_world)) => {
                let (pid, payload) = pkt_res.map_err(|e| format!("读取协议包失败: {e}"))?;
                match pid {
                    pkt::PLAY_KEEP_ALIVE => {
                        let _ = stream.send_packet(pkt::PLAY_KEEP_ALIVE_RESP, &payload).await;
                    }
                    pkt::PLAY_PING => {
                        let _ = stream.send_packet(pkt::PLAY_PONG, &payload).await;
                    }
                    pkt::PLAY_POSITION => {
                        let _ = handle_play_position(stream, &payload, pos, yaw, pitch).await;
                    }
                    pkt::PLAY_SPAWN_ENTITY => entities.on_spawn(&payload),
                    pkt::PLAY_REL_ENTITY_MOVE | pkt::PLAY_ENTITY_MOVE_LOOK => entities.on_stepped_move(&payload),
                    pkt::PLAY_SYNC_ENTITY_POSITION => entities.on_sync_position(&payload),
                    pkt::PLAY_ENTITY_TELEPORT => entities.on_teleport(&payload),
                    pkt::PLAY_ENTITY_DESTROY => {
                        let removed_ids = entities.on_destroy(&payload);
                        if !removed_ids.is_empty() && villager_trade.in_vehicle {
                            if let Some(vid) = villager_trade.vehicle_id {
                                if removed_ids.contains(&vid) {
                                    villager_trade.in_vehicle = false;
                                    villager_trade.vehicle_id = None;
                                }
                            }
                        }
                    }
                    pkt::PLAY_HELD_ITEM_SLOT => inventory.on_held_item(&payload),
                    pkt::PLAY_OPEN_WINDOW => {
                        let _ = open_window.on_open_window(&payload);
                    }
                    pkt::PLAY_CLOSE_WINDOW => {
                        let mut c = 0usize;
                        if let Ok(wid) = read_varint(&payload, &mut c) {
                            villager_trade.on_window_closed(wid);
                            open_window.on_close_window(wid);
                        }
                    }
                    pkt::PLAY_WINDOW_ITEMS => {
                        if !open_window.on_window_items(&payload) {
                            inventory.on_window_items(&payload);
                        }
                    }
                    pkt::PLAY_SET_SLOT => {
                        if !open_window.on_set_slot(&payload) {
                            inventory.on_set_slot(&payload);
                        }
                    }
                    pkt::PLAY_TRADE_LIST => villager_trade.on_trade_list(&payload),
                    pkt::PLAY_CUSTOM_PAYLOAD => {
                        let _ = servux.on_payload(&payload);
                        if servux.handshake_mismatch {
                            servux.handshake_mismatch = false;
                            let unreg = servux.build_unregister_packet();
                            let _ = stream.send_packet(pkt::PLAY_CUSTOM_PAYLOAD_CS, &unreg).await;
                        }
                    }
                    pkt::PLAY_SET_PASSENGERS => {
                        update_passengers_state(&payload, self_entity_id, entities, villager_trade);
                    }
                    pkt::PLAY_UPDATE_TIME => time_state.on_update_time(&payload),
                    pkt::PLAY_MAP_CHUNK => {
                        world.set_center(pos.x, pos.z);
                        let _ = world.on_map_chunk(&payload);
                    }
                    pkt::PLAY_BLOCK_CHANGE => {
                        let _ = world.on_block_change(&payload);
                    }
                    pkt::PLAY_MULTI_BLOCK_CHANGE => {
                        let _ = world.on_multi_block_change(&payload);
                    }
                    pkt::PLAY_UNLOAD_CHUNK => world.on_unload_chunk(&payload),
                    pkt::PLAY_CHUNK_BATCH_FINISHED => {
                        let ack = encode_chunk_batch_received(25.0);
                        let _ = stream.send_packet(pkt::PLAY_CHUNK_BATCH_RECEIVED, &ack).await;
                    }
                    pkt::PLAY_SYSTEM_CHAT => {
                        if let Some(ref mut log) = chat_out {
                            let mut c = 0usize;
                            if let Ok(text) = parse_anonymous_nbt_text(&payload, &mut c) {
                                if !text.is_empty() {
                                    log.push(strip_mc_format(&text));
                                }
                            }
                        }
                    }
                    pkt::PLAY_KICK_DISCONNECT => {
                        let mut c = 0usize;
                        let reason = parse_anonymous_nbt_text(&payload, &mut c).unwrap_or_else(|_| "kicked".into());
                        return Err(format!("等待回包时被踢出: {reason}"));
                    }
                    _ => {}
                }
            }
            _ = sleep_until(deadline) => {
                return Ok(false);
            }
        }
    }
}

/// 从背包中按物品名和数量丢弃物品（使用 MC 原生 `mode=4` Throw 点击）。
#[allow(clippy::too_many_arguments)]
async fn drop_items_by_name(
    stream: &mut McStream,
    item_name_raw: &str,
    max_count: i32,
    self_entity_id: Option<i32>,
    pos: &mut Position,
    yaw: &mut f32,
    pitch: &mut f32,
    world: &mut WorldState,
    entities: &mut EntityTracker,
    inventory: &mut InventoryState,
    open_window: &mut OpenWindowState,
    villager_trade: &mut VillagerTradeStateMachine,
    servux: &mut ServuxState,
    time_state: &mut TimeState,
) -> Result<i32, String> {
    let before = inventory.count_item(item_name_raw);
    if before <= 0 || max_count <= 0 {
        return Ok(0);
    }
    let mut dropped = 0i32;
    let mut remaining = max_count.min(before);
    let slots = inventory.find_slots_by_item(item_name_raw);
    for (slot, cnt) in slots {
        if remaining <= 0 {
            break;
        }
        if remaining >= cnt {
            let body = write_window_click_basic(0, inventory.state_id, slot, 1, 4);
            stream.send_packet(pkt::PLAY_WINDOW_CLICK, &body).await.map_err(|e| e.to_string())?;
            dropped += cnt;
            remaining -= cnt;
        } else {
            for _ in 0..remaining {
                let body = write_window_click_basic(0, inventory.state_id, slot, 0, 4);
                stream.send_packet(pkt::PLAY_WINDOW_CLICK, &body).await.map_err(|e| e.to_string())?;
                dropped += 1;
                remaining -= 1;
            }
        }
        let mut no_chat = None;
        let _ = pump_play_until(
            stream,
            Duration::from_millis(80),
            self_entity_id,
            pos,
            yaw,
            pitch,
            world,
            entities,
            inventory,
            open_window,
            villager_trade,
            servux,
            time_state,
            &mut no_chat,
            |_, _, _, _, _| false,
        )
        .await?;
    }
    Ok(dropped)
}

#[allow(clippy::too_many_arguments)]
async fn handle_generic_rpc(
    method: &str,
    params: &serde_json::Value,
    in_play: bool,
    now_ms: u64,
    cfg: &BotConfig,
    real_name: &str,
    dimension: &str,
    game_mode: &str,
    self_entity_id: Option<i32>,
    stream: &mut McStream,
    pos: &mut Position,
    yaw: &mut f32,
    pitch: &mut f32,
    block_seq: &mut i32,
    open_window: &mut OpenWindowState,
    world: &mut WorldState,
    entities: &mut EntityTracker,
    inventory: &mut InventoryState,
    controls: &mut ControlState,
    active_path: &mut Option<(Vec<PathStep>, usize)>,
    printer: &mut PrinterEngine,
    villager_trade: &mut VillagerTradeStateMachine,
    servux: &mut ServuxState,
    time_state: &mut TimeState,
    ess_shim: &mut EssShim,
    combat: &mut CombatConfig,
    iceboat: &mut IceboatRaceState,
    follow_settings: &mut FollowSettings,
    follow_rt: &mut FollowRuntime,
    auto_eat_cfg: &mut AutoEatConfig,
    auto_eat_rt: &mut AutoEatRuntime,
    current_food: i32,
    current_health: f32,
    physics: &mut PlayerPhysics,
    player_registry: &PlayerRegistry,
) -> Result<serde_json::Value, String> {
    use serde_json::Value;
    let pi32 = |k: &str, def: i32| params.get(k).and_then(Value::as_i64).map(|v| v as i32).unwrap_or(def);
    let pf64 = |k: &str, def: f64| params.get(k).and_then(Value::as_f64).unwrap_or(def);
    let pbool = |k: &str, def: bool| params.get(k).and_then(Value::as_bool).unwrap_or(def);
    let pstr = |k: &str, def: &'static str| -> String {
        params.get(k).and_then(Value::as_str).unwrap_or(def).to_string()
    };
    let require_play = || if in_play { Ok(()) } else { Err("Bot 尚未进入 Play 状态".to_string()) };

    match method {
        // ── 世界开关 / 服务器信息 ──
        "enable_world" => {
            let on = pbool("enabled", true);
            world.enabled = on;
            if !on { world.clear(); }
            Ok(json!({ "success": true, "enabled": world.enabled, "loaded_chunks": world.loaded_chunk_count() }))
        }
        "get_server_info" => Ok(json!({
            "success": true,
            "host": cfg.mc_host,
            "port": cfg.mc_port,
            "version": cfg.version,
            "protocol_version": cfg.protocol_version,
            "username": real_name,
            "dimension": dimension,
            "game_mode": game_mode,
            "world_enabled": world.enabled,
            "loaded_chunks": world.loaded_chunk_count(),
            "chunk_mem_kb": world.chunk_memory_estimate_kb(),
            "entities": entities.entities.len(),
            "ess_shim": ess_shim.enabled,
        })),
        "send_command_checked" => {
            require_play()?;
            let msg = params
                .get("message")
                .or_else(|| params.get("command"))
                .and_then(Value::as_str)
                .unwrap_or("");
            if msg.trim().is_empty() { return Err("command/message 不能为空".into()); }
            let window_ms = pi32("window_ms", 800).clamp(100, 5000) as u64;
            if let Some(body) = write_chat_command(msg) {
                stream.send_packet(pkt::PLAY_CHAT_COMMAND, &body).await.map_err(|e| e.to_string())?;
            }
            let mut replies: Option<Vec<String>> = Some(Vec::new());
            let _ = pump_play_until(
                stream,
                Duration::from_millis(window_ms),
                self_entity_id,
                pos,
                yaw,
                pitch,
                world,
                entities,
                inventory,
                open_window,
                villager_trade,
                servux,
                time_state,
                &mut replies,
                |_, _, _, _, _| false,
            )
            .await?;
            let collected = replies.unwrap_or_default();
            let joined = collected.join(" | ");
            let lower = joined.to_ascii_lowercase();
            let unknown_cmd = lower.contains("unknown command")
                || lower.contains("incorrect argument")
                || joined.contains("未知的命令")
                || joined.contains("未知命令")
                || joined.contains("没有权限");
            if unknown_cmd {
                Ok(json!({
                    "success": false,
                    "command": msg,
                    "dispatched": true,
                    "error": "unknown_command",
                    "reply": joined,
                }))
            } else {
                Ok(json!({
                    "success": true,
                    "command": msg,
                    "dispatched": true,
                    "reply": joined,
                }))
            }
        }

        // ── 方块查询 / 扫描 / 放置 / 挖掘 ──
        "get_world_block_at" => {
            let (x, y, z) = (pi32("x", 0), pi32("y", 0), pi32("z", 0));
            let sid = world.get_state_id(x, y, z);
            let info = world.get_block_info(x, y, z);
            Ok(json!({
                "success": true,
                "x": x, "y": y, "z": z,
                "loaded": world.is_loaded_at(x, z),
                "state_id": sid,
                "name": info.map(|b| b.name).unwrap_or("air"),
                "solid": world.is_solid(x, y, z),
                "liquid": world.is_liquid_at(x, y, z),
                "world_enabled": world.enabled,
            }))
        }
        "scan_nearby_blocks" => {
            let max_count = pi32("max_count", 4096).clamp(1, 500_000) as usize;
            let max_cells = pi32("max_cells", 1_000_000).clamp(1, 5_000_000) as usize;
            let matching: Option<Vec<String>> = params.get("matching").and_then(|v| {
                if let Some(s) = v.as_str() {
                    let parts: Vec<String> = s
                        .split(',')
                        .map(|p| p.trim().to_string())
                        .filter(|p| !p.is_empty())
                        .collect();
                    if parts.is_empty() { None } else { Some(parts) }
                } else {
                    v.as_array().map(|arr| {
                        arr.iter()
                            .filter_map(|x| x.as_str())
                            .flat_map(|s| s.split(','))
                            .map(|p| p.trim().to_string())
                            .filter(|p| !p.is_empty())
                            .collect()
                    })
                }
            });

            // 兼容 box_min_x..box_max_z 平铺格式（mineflayer-bots/handlers/blocks.js）及嵌套 box 对象
            let nested_box = params.get("box");
            let box_val = |flat_k: &str, nest_k: &str| -> Option<i32> {
                params
                    .get(flat_k)
                    .or_else(|| nested_box.and_then(|b| b.get(nest_k)))
                    .and_then(Value::as_i64)
                    .map(|v| v as i32)
            };
            if let (Some(bx0), Some(bx1), Some(by0), Some(by1), Some(bz0), Some(bz1)) = (
                box_val("box_min_x", "min_x"),
                box_val("box_max_x", "max_x"),
                box_val("box_min_y", "min_y"),
                box_val("box_max_y", "max_y"),
                box_val("box_min_z", "min_z"),
                box_val("box_max_z", "max_z"),
            ) {
                return Ok(world.scan_box_blocks(
                    bx0, by0, bz0, bx1, by1, bz1, max_count, matching.as_deref(), max_cells,
                ));
            }

            let cx = pi32("x", pos.x.floor() as i32);
            let cy = pi32("y", pos.y.floor() as i32);
            let cz = pi32("z", pos.z.floor() as i32);
            let radius = pi32("radius", 16).clamp(1, 64);
            Ok(world.scan_box_blocks(
                cx.saturating_sub(radius),
                cy.saturating_sub(radius),
                cz.saturating_sub(radius),
                cx.saturating_add(radius),
                cy.saturating_add(radius),
                cz.saturating_add(radius),
                max_count,
                matching.as_deref(),
                max_cells,
            ))
        }
        "find_blocks" => {
            let cx = pi32("x", pos.x.floor() as i32);
            let cy = pi32("y", pos.y.floor() as i32);
            let cz = pi32("z", pos.z.floor() as i32);
            let radius = pi32("radius", 32).clamp(1, 96);
            let max_count = pi32("max_count", 100).clamp(1, 1000) as usize;
            let names: Vec<String> = match params.get("matching") {
                Some(Value::String(s)) => s.split(',').map(|p| p.trim().to_string()).filter(|p| !p.is_empty()).collect(),
                Some(Value::Array(arr)) => arr.iter().filter_map(|x| x.as_str().map(String::from)).collect(),
                _ => Vec::new(),
            };
            let found = world.find_blocks(cx, cy, cz, radius, &names, max_count);
            let list: Vec<Value> = found.into_iter().map(|(x, y, z, n)| json!({"x": x, "y": y, "z": z, "name": n})).collect();
            Ok(json!({ "success": true, "count": list.len(), "blocks": list }))
        }
        "scan_loaded_containers" | "scan_containers" => {
            let max_count = pi32("max_count", 50_000).clamp(1, 500_000) as usize;
            let radius_opt = params.get("radius").and_then(Value::as_f64).filter(|r| r.is_finite() && *r > 0.0);
            let mut list = world.scan_loaded_containers(if radius_opt.is_some() { 500_000 } else { max_count });
            if let Some(radius) = radius_opt {
                let r_sq = radius * radius;
                list.retain(|b| {
                    let bx = b.get("x").and_then(Value::as_f64).unwrap_or(0.0);
                    let by = b.get("y").and_then(Value::as_f64).unwrap_or(0.0);
                    let bz = b.get("z").and_then(Value::as_f64).unwrap_or(0.0);
                    let dx = bx - pos.x;
                    let dy = by - pos.y;
                    let dz = bz - pos.z;
                    dx * dx + dy * dy + dz * dz <= r_sq
                });
                list.truncate(max_count);
            }
            let warning = if !world.enabled {
                Value::String("世界区块缓存未启用（请先切换 normal 全功能模式或调用 enable_world）".to_string())
            } else {
                Value::Null
            };
            // 对齐 handlers/blocks.js 与 scan_queue_manager.py：仅返回一份 `blocks`，避免 2 万+ 容器双份 JSON 翻倍撑爆 WS
            Ok(json!({
                "success": true,
                "count": list.len(),
                "blocks": list,
                "loaded_chunks": world.loaded_chunk_count(),
                "world_enabled": world.enabled,
                "warning": warning,
            }))
        }
        "scan_region_blocks" => {
            let x1 = pi32("x_start", pi32("min_x", pi32("x1", pos.x.floor() as i32 - 8)));
            let x2 = pi32("x_end", pi32("max_x", pi32("x2", pos.x.floor() as i32 + 8)));
            let y1 = pi32("y_start", pi32("min_y", pi32("y1", pos.y.floor() as i32 - 4)));
            let y2 = pi32("y_end", pi32("max_y", pi32("y2", pos.y.floor() as i32 + 8)));
            let z1 = pi32("z_start", pi32("min_z", pi32("z1", pos.z.floor() as i32 - 8)));
            let z2 = pi32("z_end", pi32("max_z", pi32("z2", pos.z.floor() as i32 + 8)));
            let max_cells = pi32("max_cells", 100_000).clamp(1, 1_000_000) as usize;
            let matching: Option<Vec<String>> = params
                .get("matching")
                .or_else(|| params.get("filter"))
                .and_then(|v| {
                    if let Some(s) = v.as_str() {
                        let parts: Vec<String> = s
                            .split(',')
                            .map(|p| p.trim().to_string())
                            .filter(|p| !p.is_empty())
                            .collect();
                        if parts.is_empty() { None } else { Some(parts) }
                    } else {
                        v.as_array().map(|arr| {
                            arr.iter()
                                .filter_map(|x| x.as_str())
                                .flat_map(|s| s.split(','))
                                .map(|p| p.trim().to_string())
                                .filter(|p| !p.is_empty())
                                .collect()
                        })
                    }
                });
            Ok(world.scan_region_blocks_filtered(
                x1.min(x2),
                y1.min(y2),
                z1.min(z2),
                x1.max(x2),
                y1.max(y2),
                z1.max(z2),
                max_cells,
                matching.as_deref(),
            ))
        }
        "place_block" => {
            require_play()?;
            let x = pi32("x", 0);
            let y = pi32("y", 0);
            let z = pi32("z", 0);
            let face = pstr("face", "UP");
            let v3_flag = pbool("accuratePlacementV3", pbool("easy_place_v3", false));
            let cursor_x = params.get("cursorX").or_else(|| params.get("cursor_x")).and_then(Value::as_f64);
            let held_name = inventory
                .slots
                .get(&(36 + inventory.held_slot as i16))
                .map(|s| s.name.clone())
                .unwrap_or_else(|| pstr("block", "stone"));
            let req = PlaceRequest {
                x, y, z, face,
                trust_down: pbool("trust_down", false),
                place_in_air: pbool("place_in_air", false),
                ref_self: pbool("ref_self", false),
                force_look_ignore: pbool("force_look_ignore", false),
                look_yaw: params.get("lookYaw").and_then(Value::as_f64).map(|v| v as f32),
                look_pitch: params.get("lookPitch").and_then(Value::as_f64).map(|v| v as f32),
                accurate_placement_v3: v3_flag,
                cursor_x,
                offhand: pbool("offhand", false),
            };
            let plan = resolve_place_plan(if world.enabled { Some(&*world) } else { None }, &req, &held_name, (pos.x, pos.y + 1.62, pos.z))?;
            if let (Some(ly), false) = (plan.look_yaw, plan.force_look_ignore) {
                let lp = plan.look_pitch.unwrap_or(0.0);
                *yaw = ly;
                *pitch = lp;
                let _ = stream.send_packet(pkt::PLAY_LOOK, &encode_look(ly, lp, movement_flags(true, false))).await;
                send_tick_end_best_effort(stream).await;
            }
            *block_seq = block_seq.wrapping_add(1).max(1);
            let pkt_buf = encode_block_place(plan.hand, plan.ref_x, plan.ref_y, plan.ref_z, plan.direction, plan.cursor_x, plan.cursor_y, plan.cursor_z, false, false, *block_seq);
            stream.send_packet(pkt::PLAY_BLOCK_PLACE, &pkt_buf).await.map_err(|e| e.to_string())?;
            let _ = stream.send_packet(pkt::PLAY_PUNCH, &[]).await;
            if pbool("force_local", false) {
                if let Some(bi) = block_by_name(&held_name) {
                    world.set_state_id(x, y, z, bi.default_state_id);
                }
            }
            Ok(json!({
                "success": true,
                "block": { "x": x, "y": y, "z": z },
                "placed_with": held_name,
                "face": plan.direction.as_str(),
                "v3_cursor_x": plan.v3_cursor_x,
            }))
        }
        "dig_block" => {
            require_play()?;
            let (x, y, z) = (pi32("x", 0), pi32("y", 0), pi32("z", 0));
            let wait_ms = pi32("timeout_ms", 250).clamp(50, 10_000) as u64;
            let face = BlockFace::from_str_name(&pstr("face", "UP")).unwrap_or(BlockFace::Up);
            *block_seq = block_seq.wrapping_add(1).max(1);
            stream.send_packet(pkt::PLAY_BLOCK_DIG, &encode_block_dig(0, x, y, z, face, *block_seq)).await.map_err(|e| e.to_string())?;
            *block_seq = block_seq.wrapping_add(1).max(1);
            stream.send_packet(pkt::PLAY_BLOCK_DIG, &encode_block_dig(2, x, y, z, face, *block_seq)).await.map_err(|e| e.to_string())?;
            let _ = stream.send_packet(pkt::PLAY_PUNCH, &[]).await;
            let mut no_chat = None;
            let _ = pump_play_until(
                stream, Duration::from_millis(wait_ms), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                open_window, villager_trade, servux, time_state, &mut no_chat, |_, _, _, _, _| false,
            ).await?;
            let now_name = world.get_block_name(x, y, z).unwrap_or("air");
            Ok(json!({ "success": true, "x": x, "y": y, "z": z, "block_after": now_name }))
        }

        // ── 移动 / 寻路 / 视角 / 控制 ──
        "move_to" | "baritone_move" => {
            require_play()?;
            let (tx, ty, tz) = (pf64("x", pos.x), pf64("y", pos.y), pf64("z", pos.z));
            let range = pi32("max_offset", pi32("range", 1)).max(0);
            let goal = PathGoal::Near(tx.floor() as i32, ty.floor() as i32, tz.floor() as i32, range);
            let dist = ((tx - pos.x).powi(2) + (ty - pos.y).powi(2) + (tz - pos.z).powi(2)).sqrt();
            if dist <= range as f64 + 0.5 {
                return Ok(json!({
                    "success": true,
                    "already_there": true,
                    "position": { "x": pos.x, "y": pos.y, "z": pos.z },
                }));
            }
            if !world.enabled || world.loaded_chunk_count() == 0 {
                return Ok(json!({
                    "success": false,
                    "reason": "no_world_chunks",
                    "error": "世界区块未启用或未加载（请先切至 normal 全功能模式或等待区块加载）",
                }));
            }
            let start = (pos.x.floor() as i32, pos.y.floor() as i32, pos.z.floor() as i32);
            let pr = find_path(world, start, &goal, &PathConfig::default());
            if pr.found {
                let count = pr.steps.len();
                *active_path = Some((pr.steps, 0));
                return Ok(json!({ "success": true, "mode": "astar", "steps": count, "cost": pr.total_cost }));
            }
            if pr.already_there {
                return Ok(json!({ "success": true, "already_there": true }));
            }
            Ok(json!({
                "success": false,
                "reason": pr.reason,
                "error": format!("寻路失败: {}", pr.reason),
            }))
        }
        "walk_toward" => {
            require_play()?;
            let (tx, tz) = (pf64("x", pos.x), pf64("z", pos.z));
            let timeout_ms = pi32("timeout_ms", 0).clamp(0, 15_000) as u64;
            let (nyaw, npitch) = compute_look_yaw_pitch((pos.x, pos.y, pos.z), (tx, pos.y, tz));
            *yaw = nyaw;
            *pitch = npitch;
            controls.forward = true;
            stream.send_packet(pkt::PLAY_LOOK, &encode_look(*yaw, *pitch, movement_flags(true, false))).await.map_err(|e| e.to_string())?;
            send_tick_end_best_effort(stream).await;
            stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await.map_err(|e| e.to_string())?;
            if timeout_ms > 0 {
                let mut no_chat = None;
                let _ = pump_play_until(
                    stream, Duration::from_millis(timeout_ms), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                    open_window, villager_trade, servux, time_state, &mut no_chat, |_, _, _, _, _| false,
                ).await?;
                controls.forward = false;
                let _ = stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await;
            }
            let dist = ((tx - pos.x).powi(2) + (tz - pos.z).powi(2)).sqrt();
            Ok(json!({
                "success": true,
                "yaw": *yaw,
                "arrived": dist <= 1.2,
                "distance": (dist * 100.0).round() / 100.0,
                "position": { "x": pos.x, "y": pos.y, "z": pos.z },
            }))
        }
        "look_at" => {
            require_play()?;
            let (tx, ty, tz) = (pf64("x", pos.x), pf64("y", pos.y), pf64("z", pos.z));
            let (nyaw, npitch) = compute_look_yaw_pitch((pos.x, pos.y + 1.62, pos.z), (tx, ty, tz));
            *yaw = nyaw;
            *pitch = npitch;
            stream.send_packet(pkt::PLAY_LOOK, &encode_look(*yaw, *pitch, movement_flags(true, false))).await.map_err(|e| e.to_string())?;
            send_tick_end_best_effort(stream).await;
            Ok(json!({ "success": true, "yaw": *yaw, "pitch": *pitch }))
        }
        "look" => {
            require_play()?;
            *yaw = pf64("yaw", *yaw as f64) as f32;
            *pitch = pf64("pitch", *pitch as f64).clamp(-90.0, 90.0) as f32;
            stream.send_packet(pkt::PLAY_LOOK, &encode_look(*yaw, *pitch, movement_flags(true, false))).await.map_err(|e| e.to_string())?;
            send_tick_end_best_effort(stream).await;
            Ok(json!({ "success": true, "yaw": *yaw, "pitch": *pitch }))
        }
        "jump" => {
            require_play()?;
            controls.jump = true;
            stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await.map_err(|e| e.to_string())?;
            // 修正：原误发 clientbound pkt::PLAY_POSITION (0x49)，应使用 serverbound pkt::PLAY_POSITION_MOVE (0x1e) 并补发 tick_end
            stream.send_packet(pkt::PLAY_POSITION_MOVE, &encode_position(pos.x, pos.y + 0.42, pos.z, movement_flags(false, false))).await.map_err(|e| e.to_string())?;
            send_tick_end_best_effort(stream).await;
            controls.jump = false;
            stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await.map_err(|e| e.to_string())?;
            Ok(json!({ "success": true }))
        }
        "sneak" => {
            require_play()?;
            let on = params.get("state").and_then(Value::as_bool).unwrap_or(!controls.sneak);
            controls.sneak = on;
            stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await.map_err(|e| e.to_string())?;
            Ok(json!({ "success": true, "sneak": on }))
        }
        "set_control_state" | "set_control" => {
            require_play()?;
            let ctrl = pstr("control", "");
            let st = pbool("state", pbool("value", true));
            controls.set_by_name(&ctrl, st)?;
            stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await.map_err(|e| e.to_string())?;
            if ctrl.eq_ignore_ascii_case("sprint") {
                if let Some(eid) = self_entity_id {
                    let act = if st { 1 } else { 2 };
                    let _ = stream.send_packet(pkt::PLAY_ENTITY_ACTION, &encode_entity_action(eid, act, 0)).await;
                }
            }
            Ok(json!({ "success": true, "control": ctrl, "state": st }))
        }
        "cancel_pathing" | "cancel_move" => {
            *active_path = None;
            controls.forward = false;
            controls.backward = false;
            controls.left = false;
            controls.right = false;
            if in_play {
                let _ = stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await;
            }
            Ok(json!({ "success": true }))
        }
        "get_player_state" => Ok(json!({
            "success": true,
            "position": { "x": pos.x, "y": pos.y, "z": pos.z },
            "yaw": *yaw,
            "pitch": *pitch,
            "dimension": dimension,
            "game_mode": game_mode,
            "controls": controls,
            "pathing": active_path.is_some(),
            "in_vehicle": villager_trade.in_vehicle,
            "vehicle_id": villager_trade.vehicle_id,
        })),
        "is_player_nearby" => {
            let r = pf64("radius", 10.0);
            let list = entities.nearby_json(pos.x, pos.y, pos.z, r);
            let players: Vec<Value> = list.into_iter().filter(|e| e.get("name").and_then(Value::as_str) == Some("player")).collect();
            Ok(json!({ "success": true, "nearby": !players.is_empty(), "players": players }))
        }

        // ── 背包 / 容器 / 物品交互（真实异步闭环） ──
        "get_inventory_snapshot" => Ok(inventory.to_json()),
        "set_quick_bar_slot" => {
            require_play()?;
            let s = pi32("slot_index", pi32("slot", 0)).clamp(0, 8) as u8;
            stream.send_packet(pkt::PLAY_HELD_ITEM_SLOT_CS, &write_held_item_packet(s)).await.map_err(|e| e.to_string())?;
            inventory.held_slot = s;
            Ok(json!({ "success": true, "slot": s }))
        }
        "select_hotbar_item" => {
            require_play()?;
            let want = norm_id(&params.get("item_type").or_else(|| params.get("item")).and_then(Value::as_str).unwrap_or(""));
            if let Some(slot_it) = inventory.slots.values().find(|s| (36..=44).contains(&s.slot) && norm_id(&s.name) == want) {
                let hotbar = (slot_it.slot - 36) as u8;
                stream.send_packet(pkt::PLAY_HELD_ITEM_SLOT_CS, &write_held_item_packet(hotbar)).await.map_err(|e| e.to_string())?;
                inventory.held_slot = hotbar;
                Ok(json!({ "success": true, "slot": hotbar, "item": slot_it.name }))
            } else {
                Ok(json!({ "success": false, "error": format!("快捷栏未找到物品: {want}") }))
            }
        }
        "open_container_at" | "activate_block" => {
            require_play()?;
            let (x, y, z) = (pi32("x", 0), pi32("y", 0), pi32("z", 0));
            let wait_ms = pi32("timeout_ms", 3500).clamp(300, 10_000) as u64;
            let block_name = world.get_block_name(x, y, z).unwrap_or("unknown").to_string();
            // 先清旧窗状态再右键，防止误把上一次的窗口当作新容器
            open_window.clear();
            let (nyaw, npitch) = compute_look_yaw_pitch((pos.x, pos.y + 1.62, pos.z), (x as f64 + 0.5, y as f64 + 0.5, z as f64 + 0.5));
            *yaw = nyaw;
            *pitch = npitch;
            let _ = stream.send_packet(pkt::PLAY_LOOK, &encode_look(nyaw, npitch, movement_flags(true, false))).await;
            send_tick_end_best_effort(stream).await;
            *block_seq = block_seq.wrapping_add(1).max(1);
            let pkt_buf = encode_block_place(0, x, y, z, BlockFace::Up, 0.5, 1.0, 0.5, false, false, *block_seq);
            stream.send_packet(pkt::PLAY_BLOCK_PLACE, &pkt_buf).await.map_err(|e| e.to_string())?;
            let mut no_chat = None;
            let opened = pump_play_until(
                stream,
                Duration::from_millis(wait_ms),
                self_entity_id,
                pos,
                yaw,
                pitch,
                world,
                entities,
                inventory,
                open_window,
                villager_trade,
                servux,
                time_state,
                &mut no_chat,
                |_, ow, _, _, _| ow.window_id.is_some() && ow.items_ready,
            )
            .await?;
            if opened || open_window.window_id.is_some() {
                open_window.block_name = block_name;
                open_window.block_pos = Some((x, y, z));
                Ok(open_window.snapshot_json(inventory))
            } else {
                Ok(json!({
                    "success": false,
                    "error": format!("打开容器超时 ({x},{y},{z})"),
                    "x": x, "y": y, "z": z,
                }))
            }
        }
        "get_current_window" | "get_container_snapshot" => {
            Ok(open_window.snapshot_json(inventory))
        }
        "close_container" => {
            require_play()?;
            let wid = params
                .get("container_id")
                .and_then(|v| v.as_str().and_then(|s| s.parse::<i32>().ok()).or_else(|| v.as_i64().map(|n| n as i32)))
                .or_else(|| params.get("window_id").and_then(Value::as_i64).map(|n| n as i32))
                .or(open_window.window_id)
                .unwrap_or(0);
            if wid > 0 {
                let mut b = Vec::with_capacity(4);
                write_varint(wid, &mut b);
                let _ = stream.send_packet(pkt::PLAY_CLOSE_WINDOW_CS, &b).await;
                open_window.on_close_window(wid);
            }
            Ok(json!({ "success": true, "window_id": wid }))
        }
        "use_item" | "activate_item" => {
            require_play()?;
            let offhand = pbool("offhand", false);
            let slot_opt = params.get("slot").and_then(Value::as_i64).map(|v| v as i16);
            let item_type = params
                .get("item_type")
                .or_else(|| params.get("item"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();

            if !offhand {
                let target_slot = slot_opt.or_else(|| {
                    if !item_type.is_empty() {
                        inventory.find_slots_by_item(item_type).first().map(|(s, _)| *s)
                    } else {
                        None
                    }
                });
                if let Some(s) = target_slot {
                    if (36..=44).contains(&s) {
                        let hb = (s - 36) as u8;
                        stream.send_packet(pkt::PLAY_HELD_ITEM_SLOT_CS, &write_held_item_packet(hb)).await.map_err(|e| e.to_string())?;
                        inventory.held_slot = hb;
                    } else if (9..=35).contains(&s) {
                        let hb = inventory.held_slot.min(8) as i8;
                        let body = write_window_click_basic(0, inventory.state_id, s, hb, 2);
                        stream.send_packet(pkt::PLAY_WINDOW_CLICK, &body).await.map_err(|e| e.to_string())?;
                        let mut no_chat = None;
                        let _ = pump_play_until(
                            stream, Duration::from_millis(80), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                            open_window, villager_trade, servux, time_state, &mut no_chat, |_, _, _, _, _| false,
                        ).await?;
                    }
                }
            }
            let hand = if offhand { 1 } else { 0 };
            *block_seq = block_seq.wrapping_add(1).max(1);
            stream.send_packet(pkt::PLAY_USE_ITEM, &encode_use_item(hand, *block_seq, *yaw, *pitch)).await.map_err(|e| e.to_string())?;
            Ok(json!({ "success": true, "hand": hand, "held_slot": inventory.held_slot }))
        }
        "drop_item" | "drop_inventory_item" => {
            require_play()?;
            let item_type = params
                .get("item_type")
                .or_else(|| params.get("item"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            if !item_type.is_empty() {
                let count = pi32("count", 64).clamp(1, 2304);
                let dropped = drop_items_by_name(
                    stream,
                    item_type,
                    count,
                    self_entity_id,
                    pos,
                    yaw,
                    pitch,
                    world,
                    entities,
                    inventory,
                    open_window,
                    villager_trade,
                    servux,
                    time_state,
                )
                .await?;
                return Ok(json!({
                    "success": true,
                    "item_type": item_type,
                    "dropped": dropped,
                }));
            }
            let all = pbool("all", true);
            stream.send_packet(pkt::PLAY_BLOCK_DIG, &write_block_dig_action(if all { 3 } else { 4 })).await.map_err(|e| e.to_string())?;
            Ok(json!({ "success": true, "all": all }))
        }
        "withdraw_container_item" => {
            require_play()?;
            let Some(wid) = open_window.window_id else {
                return Ok(json!({ "success": false, "error": "当前没有打开的容器" }));
            };
            let item_type = params.get("item_type").or_else(|| params.get("item")).and_then(Value::as_str).unwrap_or("").trim();
            if item_type.is_empty() {
                return Err("item_type 不能为空".into());
            }
            let want_count = pi32("count", 64).clamp(1, 2304);
            let mut moved = 0i32;
            let slots = open_window.find_container_slots(item_type);
            for (slot, cnt) in slots {
                if moved >= want_count {
                    break;
                }
                let body = write_window_click_basic(wid, open_window.state_id, slot, 0, 1); // shift-click 取出
                stream.send_packet(pkt::PLAY_WINDOW_CLICK, &body).await.map_err(|e| e.to_string())?;
                moved += cnt;
                let mut no_chat = None;
                let _ = pump_play_until(
                    stream, Duration::from_millis(80), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                    open_window, villager_trade, servux, time_state, &mut no_chat, |_, _, _, _, _| false,
                ).await?;
            }
            Ok(json!({
                "success": moved > 0,
                "item_type": item_type,
                "requested": want_count,
                "moved": moved,
                "window_id": wid,
            }))
        }
        "deposit_container_item" => {
            require_play()?;
            let Some(wid) = open_window.window_id else {
                return Ok(json!({ "success": false, "error": "当前没有打开的容器" }));
            };
            let item_type = params.get("item_type").or_else(|| params.get("item")).and_then(Value::as_str).unwrap_or("").trim();
            if item_type.is_empty() {
                return Err("item_type 不能为空".into());
            }
            let want_count = pi32("count", 64).clamp(1, 2304);
            let mut moved = 0i32;
            let slots = open_window.find_player_slots_in_window(item_type);
            for (slot, cnt) in slots {
                if moved >= want_count {
                    break;
                }
                let body = write_window_click_basic(wid, open_window.state_id, slot, 0, 1); // shift-click 存入
                stream.send_packet(pkt::PLAY_WINDOW_CLICK, &body).await.map_err(|e| e.to_string())?;
                moved += cnt;
                let mut no_chat = None;
                let _ = pump_play_until(
                    stream, Duration::from_millis(80), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                    open_window, villager_trade, servux, time_state, &mut no_chat, |_, _, _, _, _| false,
                ).await?;
            }
            Ok(json!({
                "success": moved > 0,
                "item_type": item_type,
                "requested": want_count,
                "moved": moved,
                "window_id": wid,
            }))
        }
        "move_item" => {
            require_play()?;
            let wid = pi32("window_id", 0);
            let sid = if wid == 0 { inventory.state_id } else { open_window.state_id };
            let src = pi32("slot", pi32("slot_id", -1)) as i16;
            let dst = pi32("dest_slot", pi32("dest_slot_id", -1)) as i16;
            if src < 0 || dst < 0 {
                return Err("move_item 需要合法的 slot 与 dest_slot".into());
            }
            if src == dst {
                return Ok(json!({ "success": true, "slot": src, "dest_slot": dst, "noop": true }));
            }
            // MC 原生 3 步原子搬运：pickup(src) → click(dst) → 若 dst 原有物品交换至光标则放回 src
            let had_dst = if wid == 0 {
                inventory.slots.contains_key(&dst)
            } else {
                open_window.slots.contains_key(&dst)
            };
            let p1 = write_window_click_basic(wid, sid, src, 0, 0);
            stream.send_packet(pkt::PLAY_WINDOW_CLICK, &p1).await.map_err(|e| e.to_string())?;
            let p2 = write_window_click_basic(wid, sid, dst, 0, 0);
            stream.send_packet(pkt::PLAY_WINDOW_CLICK, &p2).await.map_err(|e| e.to_string())?;
            if had_dst {
                let p3 = write_window_click_basic(wid, sid, src, 0, 0);
                stream.send_packet(pkt::PLAY_WINDOW_CLICK, &p3).await.map_err(|e| e.to_string())?;
            }
            let mut no_chat = None;
            let _ = pump_play_until(
                stream, Duration::from_millis(120), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                open_window, villager_trade, servux, time_state, &mut no_chat, |_, _, _, _, _| false,
            ).await?;
            Ok(json!({ "success": true, "window_id": wid, "slot": src, "dest_slot": dst, "swapped": had_dst }))
        }
        "click_window" => {
            require_play()?;
            let wid = pi32("window_id", open_window.window_id.unwrap_or(0));
            let sid = if wid == 0 { inventory.state_id } else { open_window.state_id };
            let slot = pi32("slot", pi32("slot_id", 0)) as i16;
            let btn = pi32("mouse_button", pi32("button", 0)) as i8;
            let mode = pi32("mode", 0);
            let body = write_window_click_basic(wid, sid, slot, btn, mode);
            stream.send_packet(pkt::PLAY_WINDOW_CLICK, &body).await.map_err(|e| e.to_string())?;
            let mut no_chat = None;
            let _ = pump_play_until(
                stream, Duration::from_millis(80), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                open_window, villager_trade, servux, time_state, &mut no_chat, |_, _, _, _, _| false,
            ).await?;
            Ok(json!({
                "success": true,
                "window_id": wid,
                "slot": slot,
                "new_container_id": open_window.window_id.filter(|w| *w != wid).map(|w| w.to_string()),
            }))
        }
        "equip_offhand" => {
            require_play()?;
            let item_type = params
                .get("item_type")
                .or_else(|| params.get("item"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim();
            if !item_type.is_empty() {
                if let Some(off) = inventory.offhand_item() {
                    if off.name.strip_prefix("minecraft:").unwrap_or(&off.name).eq_ignore_ascii_case(item_type.strip_prefix("minecraft:").unwrap_or(item_type)) {
                        return Ok(json!({ "success": true, "already_equipped": true, "item": off.name }));
                    }
                }
                let slots = inventory.find_slots_by_item(item_type);
                let Some((slot, _)) = slots.first().copied() else {
                    return Ok(json!({ "success": false, "error": format!("背包未找到物品: {item_type}") }));
                };
                // MC 原生 mode=2, button=40 将任意背包槽与副手(slot 45)精准互换
                let body = write_window_click_basic(0, inventory.state_id, slot, 40, 2);
                stream.send_packet(pkt::PLAY_WINDOW_CLICK, &body).await.map_err(|e| e.to_string())?;
                let mut no_chat = None;
                let _ = pump_play_until(
                    stream, Duration::from_millis(120), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                    open_window, villager_trade, servux, time_state, &mut no_chat, |_, _, _, _, _| false,
                ).await?;
                return Ok(json!({ "success": true, "item_type": item_type, "from_slot": slot }));
            }
            stream.send_packet(pkt::PLAY_BLOCK_DIG, &write_block_dig_action(6)).await.map_err(|e| e.to_string())?;
            Ok(json!({ "success": true }))
        }
        "consume_offhand" => {
            require_play()?;
            let duration_ms = pi32("duration_ms", 1650).clamp(200, 5000) as u64;
            let off_name = inventory.offhand_item().map(|s| s.name.clone()).unwrap_or_default();
            if off_name.is_empty() {
                return Ok(json!({ "success": false, "error": "副手为空，无可食用物品" }));
            }
            *block_seq = block_seq.wrapping_add(1).max(1);
            stream.send_packet(pkt::PLAY_USE_ITEM, &encode_use_item(1, *block_seq, *yaw, *pitch)).await.map_err(|e| e.to_string())?;
            let mut no_chat = None;
            let _ = pump_play_until(
                stream, Duration::from_millis(duration_ms), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                open_window, villager_trade, servux, time_state, &mut no_chat, |_, _, _, _, _| false,
            ).await?;
            Ok(json!({ "success": true, "item": off_name, "waited_ms": duration_ms }))
        }
        "ensure_standable" => {
            let (x, y, z) = (pi32("x", pos.x.floor() as i32), pi32("y", pos.y.floor() as i32), pi32("z", pos.z.floor() as i32));
            if world.is_standable(x, y, z) {
                return Ok(json!({ "success": true, "standable": true, "filled": false, "x": x, "y": y, "z": z }));
            }
            if !in_play {
                return Ok(json!({ "success": false, "standable": false, "error": "Bot 尚未进入 Play 状态", "x": x, "y": y, "z": z }));
            }
            let floor_y = y - 1;
            let need_fill = !world.is_solid(x, floor_y, z) || world.is_liquid_at(x, floor_y, z) || world.is_liquid_at(x, y, z);
            if !need_fill {
                return Ok(json!({ "success": true, "standable": world.is_standable(x, y, z), "filled": false, "x": x, "y": y, "z": z }));
            }
            let Some((slot, bname)) = inventory.find_solid_building_block() else {
                return Ok(json!({ "success": false, "standable": false, "need_block": true, "error": "背包缺少实心垫脚方块" }));
            };
            if (36..=44).contains(&slot) {
                let hb = (slot - 36) as u8;
                let _ = stream.send_packet(pkt::PLAY_HELD_ITEM_SLOT_CS, &write_held_item_packet(hb)).await;
                inventory.held_slot = hb;
            } else {
                let hb = inventory.held_slot.min(8) as i8;
                let swap_pkt = write_window_click_basic(0, inventory.state_id, slot, hb, 2);
                let _ = stream.send_packet(pkt::PLAY_WINDOW_CLICK, &swap_pkt).await;
            }
            let fill_y = if world.is_liquid_at(x, y, z) { y } else { floor_y };
            *block_seq = block_seq.wrapping_add(1).max(1);
            let pkt_buf = encode_block_place(0, x, fill_y, z, BlockFace::Up, 0.5, 1.0, 0.5, false, false, *block_seq);
            stream.send_packet(pkt::PLAY_BLOCK_PLACE, &pkt_buf).await.map_err(|e| e.to_string())?;
            let _ = stream.send_packet(pkt::PLAY_PUNCH, &[]).await;
            Ok(json!({
                "success": true,
                "standable": true,
                "filled": true,
                "block": bname,
                "x": x, "y": fill_y, "z": z,
            }))
        }
        "scaffold_to" => {
            require_play()?;
            if !world.enabled || world.loaded_chunk_count() == 0 {
                return Ok(json!({ "success": false, "reason": "no_world_chunks" }));
            }
            let (tx, ty, tz) = (pi32("x", pos.x.floor() as i32), pi32("y", pos.y.floor() as i32), pi32("z", pos.z.floor() as i32));
            let cur = (pos.x.floor() as i32, pos.y.floor() as i32, pos.z.floor() as i32);
            let goal = PathGoal::Near(tx, ty, tz, 1);
            let pr = find_path(world, cur, &goal, &PathConfig::default());
            if pr.found || pr.already_there {
                if pr.found {
                    *active_path = Some((pr.steps, 0));
                }
                return Ok(json!({ "success": true, "mode": "path", "reason": pr.reason }));
            }
            // 寻路不可达时尝试搭桥/垫柱一格（最多 8 步，配合背包实心方块）
            let Some((slot, bname)) = inventory.find_solid_building_block() else {
                return Ok(json!({ "success": false, "need_block": true, "reason": "no_building_block" }));
            };
            if (36..=44).contains(&slot) {
                let hb = (slot - 36) as u8;
                let _ = stream.send_packet(pkt::PLAY_HELD_ITEM_SLOT_CS, &write_held_item_packet(hb)).await;
                inventory.held_slot = hb;
            } else {
                let hb = inventory.held_slot.min(8) as i8;
                let swap_pkt = write_window_click_basic(0, inventory.state_id, slot, hb, 2);
                let _ = stream.send_packet(pkt::PLAY_WINDOW_CLICK, &swap_pkt).await;
            }
            let mut placed = 0u32;
            let (mut cx, mut cy, mut cz) = cur;
            controls.sneak = true;
            let _ = stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await;
            for _ in 0..8 {
                if (tx - cx).abs() <= 1 && (tz - cz).abs() <= 1 && (ty - cy).abs() <= 1 {
                    break;
                }
                let step_x = (tx - cx).signum();
                let step_z = if step_x == 0 { (tz - cz).signum() } else { 0 };
                let (nx, ny, nz) = if ty > cy { (cx, cy + 1, cz) } else { (cx + step_x, cy, cz + step_z) };
                let support_y = ny - 1;
                if !world.is_solid(nx, support_y, nz) {
                    *block_seq = block_seq.wrapping_add(1).max(1);
                    let pkt_buf = encode_block_place(0, nx, support_y, nz, BlockFace::Up, 0.5, 1.0, 0.5, false, false, *block_seq);
                    if stream.send_packet(pkt::PLAY_BLOCK_PLACE, &pkt_buf).await.is_ok() {
                        let _ = stream.send_packet(pkt::PLAY_PUNCH, &[]).await;
                        placed += 1;
                    }
                }
                cx = nx;
                cy = ny;
                cz = nz;
            }
            controls.sneak = false;
            let _ = stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await;
            Ok(json!({
                "success": placed > 0,
                "mode": "scaffold",
                "block": bname,
                "placed": placed,
                "target": { "x": tx, "y": ty, "z": tz },
            }))
        }

        // ── 打印机引擎全套方法 ──
        "printer_load_job" => {
            let begin = pbool("begin", false);
            let append = pbool("append", false);
            let commit = pbool("commit", false);
            if begin {
                printer.load_begin(&pstr("name", "printer-job"))?;
            }
            let mut added = 0usize;
            if let Some(targets) = params.get("targets") {
                if !append && !begin {
                    printer.load_begin(&pstr("name", "printer-job"))?;
                }
                added = printer.load_append_json(targets)?;
            }
            if commit {
                let cfg_opt = params.get("config").and_then(|v| serde_json::from_value::<PrinterConfig>(v.clone()).ok());
                let st = printer.load_commit(cfg_opt)?;
                return Ok(json!({ "success": true, "added": added, "status": st }));
            }
            Ok(json!({ "success": true, "added": added, "status": printer.status_json() }))
        }
        "printer_start" => {
            if let Some(cfg_v) = params.get("config") {
                if let Ok(c) = serde_json::from_value::<PrinterConfig>(cfg_v.clone()) {
                    printer.update_config(c);
                }
            }
            let st = printer.start(now_ms)?;
            Ok(json!({ "success": true, "status": st }))
        }
        "printer_pause" => Ok(json!({ "success": true, "status": printer.pause(now_ms) })),
        "printer_resume" => Ok(json!({ "success": true, "status": printer.resume(now_ms) })),
        "printer_stop" => Ok(json!({ "success": true, "status": printer.stop() })),
        "printer_unload" => {
            printer.unload();
            Ok(json!({ "success": true }))
        }
        "printer_status" => {
            let mut st = printer.status_json();
            if pbool("drain_placed", false) {
                let lim = pi32("drain_limit", 5000).clamp(1, 50_000) as usize;
                let placed = printer.drain_placed(lim);
                if let Some(obj) = st.as_object_mut() {
                    obj.insert("placed_cells".into(), serde_json::to_value(placed).unwrap_or(json!([])));
                }
            }
            Ok(json!({ "success": true, "status": st }))
        }
        "printer_drain_placed" => {
            let lim = pi32("limit", 5000).clamp(1, 50_000) as usize;
            Ok(json!({ "success": true, "placed": printer.drain_placed(lim) }))
        }
        "printer_clear_missing" => {
            let items: Option<Vec<String>> = params.get("items").and_then(|v| {
                v.as_array().map(|a| a.iter().filter_map(|x| x.as_str().map(String::from)).collect())
            });
            printer.clear_missing(items.as_deref());
            Ok(json!({ "success": true, "status": printer.status_json() }))
        }
        "printer_config" => {
            if let Some(cfg_v) = params.get("config") {
                let c = serde_json::from_value::<PrinterConfig>(cfg_v.clone()).map_err(|e| format!("invalid printer config: {e}"))?;
                return Ok(json!({ "success": true, "status": printer.update_config(c) }));
            }
            Ok(json!({ "success": true, "status": printer.status_json() }))
        }

        // ── 村民自动交易（完整协议闭环，对齐 villager_trade.js / villager_trade.py） ──
        "villager_trade_scan" => {
            let r = pf64("radius", villager_trade.config.scan_radius);
            Ok(villager_trade.scan_nearby(entities.entities.values(), pos.x, pos.y, pos.z, r))
        }
        // ── 附近船只识别与上下船 ──
        "scan_nearby_boats" => {
            let r = pf64("radius", 8.0);
            let boats = entities.scan_nearby_boats(pos.x, pos.y, pos.z, r, self_entity_id);
            let current_vehicle_name = villager_trade
                .vehicle_id
                .and_then(|vid| entities.entities.get(&vid).map(|e| e.name));
            let in_boat = current_vehicle_name
                .map(is_boat_entity_name)
                .unwrap_or(false);
            Ok(json!({
                "success": true,
                "in_vehicle": villager_trade.in_vehicle,
                "vehicle_id": villager_trade.vehicle_id,
                "current_vehicle_name": current_vehicle_name,
                "in_boat": in_boat,
                "count": boats.len(),
                "boats": boats,
            }))
        }
        "mount_boat" => {
            require_play()?;
            let r = pf64("radius", 6.0).clamp(1.0, 32.0);
            let requested_id = params
                .get("entity_id")
                .and_then(Value::as_i64)
                .map(|v| v as i32);

            // 若已在载具中：是目标船直接返回成功，否则提示先下船
            if villager_trade.in_vehicle {
                let cur_vid = villager_trade.vehicle_id;
                let cur_name = cur_vid
                    .and_then(|vid| entities.entities.get(&vid).map(|e| e.name))
                    .unwrap_or("");
                if requested_id.is_none() && is_boat_entity_name(cur_name) {
                    return Ok(json!({
                        "ok": true,
                        "success": true,
                        "already_riding": true,
                        "vehicle_id": cur_vid,
                        "boat_name": cur_name,
                    }));
                }
                if requested_id.is_some() && requested_id == cur_vid {
                    return Ok(json!({
                        "ok": true,
                        "success": true,
                        "already_riding": true,
                        "vehicle_id": cur_vid,
                        "boat_name": cur_name,
                    }));
                }
                return Ok(json!({
                    "ok": false,
                    "success": false,
                    "reason": "ALREADY_IN_VEHICLE",
                    "vehicle_id": cur_vid,
                    "boat_name": cur_name,
                }));
            }

            let target_boat = if let Some(eid) = requested_id {
                let Some(e) = entities.entities.get(&eid) else {
                    return Ok(json!({
                        "ok": false,
                        "success": false,
                        "reason": "BOAT_NOT_FOUND",
                        "entity_id": eid,
                    }));
                };
                if !is_boat_entity_name(e.name) {
                    return Ok(json!({
                        "ok": false,
                        "success": false,
                        "reason": "NOT_BOAT",
                        "entity_id": eid,
                        "entity_name": e.name,
                    }));
                }
                let max_seats = if is_chest_boat_name(e.name) { 1usize } else { 2usize };
                if entities.passenger_count(e.id) >= max_seats {
                    return Ok(json!({
                        "ok": false,
                        "success": false,
                        "reason": "BOAT_FULL",
                        "entity_id": eid,
                        "boat_name": e.name,
                    }));
                }
                e.clone()
            } else {
                let max_sq = r * r;
                let mut candidates: Vec<(f64, bool, crate::features::TrackedEntity)> = entities
                    .entities
                    .values()
                    .filter(|e| is_boat_entity_name(e.name))
                    .filter_map(|e| {
                        let dsq = (e.x - pos.x).powi(2) + (e.y - pos.y).powi(2) + (e.z - pos.z).powi(2);
                        if !dsq.is_finite() || dsq > max_sq {
                            return None;
                        }
                        let max_seats = if is_chest_boat_name(e.name) { 1usize } else { 2usize };
                        let full = entities.passenger_count(e.id) >= max_seats;
                        Some((dsq, full, e.clone()))
                    })
                    .collect();
                candidates.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
                if candidates.is_empty() {
                    return Ok(json!({
                        "ok": false,
                        "success": false,
                        "reason": "NO_BOAT",
                    }));
                }
                match candidates.into_iter().find(|(_, full, _)| !*full) {
                    Some((_, _, e)) => e,
                    None => {
                        return Ok(json!({
                            "ok": false,
                            "success": false,
                            "reason": "BOAT_FULL",
                        }));
                    }
                }
            };

            let dist = ((target_boat.x - pos.x).powi(2)
                + (target_boat.y - pos.y).powi(2)
                + (target_boat.z - pos.z).powi(2))
            .sqrt();
            // 潜行态右键或上船瞬间都会下船，先确保松开 Shift
            if controls.sneak {
                controls.sneak = false;
                let _ = stream
                    .send_packet(
                        pkt::PLAY_PLAYER_INPUT,
                        &encode_player_input(controls.to_input_flags()),
                    )
                    .await;
            }
            let (nyaw, npitch) = compute_look_yaw_pitch(
                (pos.x, pos.y + 1.62, pos.z),
                (target_boat.x, target_boat.y + 0.35, target_boat.z),
            );
            *yaw = nyaw;
            *pitch = npitch;
            let _ = stream
                .send_packet(
                    pkt::PLAY_LOOK,
                    &encode_look(*yaw, *pitch, movement_flags(true, false)),
                )
                .await;
            stream
                .send_packet(
                    pkt::PLAY_USE_ENTITY,
                    &encode_use_entity_interact(target_boat.id, 0, false),
                )
                .await
                .map_err(|e| e.to_string())?;
            let _ = stream.send_packet(pkt::PLAY_PUNCH, &[]).await;
            send_tick_end_best_effort(stream).await;

            let mut no_chat = None;
            let mounted = pump_play_until(
                stream,
                Duration::from_millis(1500),
                self_entity_id,
                pos,
                yaw,
                pitch,
                world,
                entities,
                inventory,
                open_window,
                villager_trade,
                servux,
                time_state,
                &mut no_chat,
                |_, _, vt, _, _| vt.in_vehicle,
            )
            .await?;
            if mounted {
                let vid = villager_trade.vehicle_id.unwrap_or(target_boat.id);
                let vname = entities
                    .entities
                    .get(&vid)
                    .map(|e| e.name)
                    .unwrap_or(target_boat.name);
                return Ok(json!({
                    "ok": true,
                    "success": true,
                    "vehicle_id": vid,
                    "boat_name": vname,
                    "distance": (dist * 100.0).round() / 100.0,
                }));
            }
            Ok(json!({
                "ok": false,
                "success": false,
                "reason": "MOUNT_TIMEOUT",
                "entity_id": target_boat.id,
                "boat_name": target_boat.name,
                "distance": (dist * 100.0).round() / 100.0,
            }))
        }
        "dismount_vehicle" | "dismount_boat" => {
            require_play()?;
            if !villager_trade.in_vehicle {
                return Ok(json!({
                    "ok": true,
                    "success": true,
                    "already_dismounted": true,
                    "in_vehicle": false,
                }));
            }
            controls.sneak = true;
            stream
                .send_packet(
                    pkt::PLAY_PLAYER_INPUT,
                    &encode_player_input(controls.to_input_flags()),
                )
                .await
                .map_err(|e| e.to_string())?;
            send_tick_end_best_effort(stream).await;

            let mut no_chat = None;
            let dismounted = pump_play_until(
                stream,
                Duration::from_millis(1200),
                self_entity_id,
                pos,
                yaw,
                pitch,
                world,
                entities,
                inventory,
                open_window,
                villager_trade,
                servux,
                time_state,
                &mut no_chat,
                |_, _, vt, _, _| !vt.in_vehicle,
            )
            .await;

            // 无论成功或超时，始终松开潜行，避免 Bot 一直卡在潜行姿态
            controls.sneak = false;
            let _ = stream
                .send_packet(
                    pkt::PLAY_PLAYER_INPUT,
                    &encode_player_input(controls.to_input_flags()),
                )
                .await;
            let _ = dismounted?;

            Ok(json!({
                "ok": !villager_trade.in_vehicle,
                "success": !villager_trade.in_vehicle,
                "in_vehicle": villager_trade.in_vehicle,
                "vehicle_id": villager_trade.vehicle_id,
                "reason": if villager_trade.in_vehicle { "DISMOUNT_TIMEOUT" } else { "OK" },
            }))
        }
        "villager_mount_nearest_minecart" => {
            require_play()?;
            if villager_trade.in_vehicle {
                return Ok(json!({ "ok": true, "success": true, "vehicle_id": villager_trade.vehicle_id }));
            }
            let r = pf64("radius", villager_trade.config.mount_radius);
            let scan = villager_trade.scan_nearby(entities.entities.values(), pos.x, pos.y, pos.z, r);
            if let Some(mc) = scan["minecarts"].as_array().and_then(|a| a.first()) {
                if let Some(id) = mc["id"].as_i64() {
                    stream.send_packet(pkt::PLAY_USE_ENTITY, &encode_use_entity_interact(id as i32, 0, false)).await.map_err(|e| e.to_string())?;
                    let mut no_chat = None;
                    let mounted = pump_play_until(
                        stream,
                        Duration::from_millis(1500),
                        self_entity_id,
                        pos,
                        yaw,
                        pitch,
                        world,
                        entities,
                        inventory,
                        open_window,
                        villager_trade,
                        servux,
                        time_state,
                        &mut no_chat,
                        |_, _, vt, _, _| vt.in_vehicle,
                    )
                    .await?;
                    if mounted {
                        return Ok(json!({ "ok": true, "success": true, "vehicle_id": villager_trade.vehicle_id.unwrap_or(id as i32) }));
                    }
                    return Ok(json!({ "ok": false, "success": false, "reason": "MOUNT_TIMEOUT" }));
                }
            }
            Ok(json!({ "ok": false, "success": false, "reason": "NO_MINECART" }))
        }
        "villager_trade_burst" => {
            require_play()?;
            if let Some(v) = params.get("auto_drop").and_then(Value::as_bool) {
                villager_trade.config.auto_drop = v;
            }
            let open_timeout_ms = pi32("open_timeout_ms", 2500).clamp(200, 15_000) as u64;
            let burst_timeout_ms = pi32("burst_timeout_ms", 1000).clamp(200, 15_000) as u64;
            let max_price = params.get("max_price").and_then(Value::as_f64);
            let count_cap = params.get("count_cap").and_then(Value::as_i64).map(|v| v.max(1) as i32);
            let dry_run = pbool("dry_run", false);
            let targets_vec: Vec<Value> = params
                .get("targets")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_else(|| {
                    params
                        .get("target_item")
                        .and_then(Value::as_str)
                        .map(|s| vec![json!({"item": s})])
                        .unwrap_or_default()
                });

            let radius = pf64("radius", villager_trade.config.scan_radius);
            let eid_opt = params
                .get("entity_id")
                .and_then(Value::as_i64)
                .map(|v| v as i32)
                .or_else(|| {
                    let s = villager_trade.scan_nearby(entities.entities.values(), pos.x, pos.y, pos.z, radius);
                    s.get("villager").and_then(|v| v.get("id")).and_then(Value::as_i64).map(|id| id as i32)
                });
            let Some(eid) = eid_opt else {
                return Ok(json!({
                    "ok": false,
                    "success": false,
                    "reason": "NO_VILLAGER",
                    "bought": 0,
                    "dropped": 0,
                    "state": villager_trade.status_json(),
                }));
            };

            villager_trade.window = None;
            villager_trade.active_entity_id = Some(eid);
            villager_trade.record_last_villager(eid);
            stream.send_packet(pkt::PLAY_USE_ENTITY, &encode_use_entity_interact(eid, 0, false)).await.map_err(|e| e.to_string())?;
            let mut no_chat = None;
            let got_list = pump_play_until(
                stream,
                Duration::from_millis(open_timeout_ms),
                self_entity_id,
                pos,
                yaw,
                pitch,
                world,
                entities,
                inventory,
                open_window,
                villager_trade,
                servux,
                time_state,
                &mut no_chat,
                |_, _, vt, _, _| vt.window.is_some(),
            )
            .await?;
            if !got_list {
                return Ok(json!({
                    "ok": false,
                    "success": false,
                    "reason": "OPEN_TIMEOUT",
                    "bought": 0,
                    "dropped": 0,
                    "villager_id": eid,
                    "state": villager_trade.status_json(),
                }));
            }

            let offer_pick = villager_trade.pick_best_offer(&targets_vec, max_price);
            let (trade_idx, price, out_item, out_cnt, cost_item, rem_uses, cost2_item, cost2_cnt) = match offer_pick {
                Ok(t) => t,
                Err(reason) => {
                    if let Some(wid) = villager_trade.window.as_ref().map(|w| w.window_id) {
                        let mut b = Vec::with_capacity(4);
                        write_varint(wid, &mut b);
                        let _ = stream.send_packet(pkt::PLAY_CLOSE_WINDOW_CS, &b).await;
                    }
                    return Ok(json!({
                        "ok": false,
                        "success": false,
                        "reason": reason,
                        "bought": 0,
                        "dropped": 0,
                        "villager_id": eid,
                        "state": villager_trade.status_json(),
                    }));
                }
            };

            let wid = villager_trade.window.as_ref().map(|w| w.window_id).unwrap_or(0);
            let offers_count = villager_trade.window.as_ref().map(|w| w.offers.len()).unwrap_or(0);
            let have_cost = inventory.count_item(&cost_item);
            let mut afford = (have_cost / price.max(1)).max(0);
            if let Some(second) = cost2_item.as_ref() {
                let have_second = inventory.count_item(second);
                afford = afford.min((have_second / cost2_cnt.max(1)).max(0));
            }
            let mut max_times = rem_uses.min(afford);
            if let Some(cap) = count_cap {
                max_times = max_times.min(cap);
            }
            if dry_run || max_times <= 0 {
                let reason = if dry_run { "DRY_RUN" } else { "NO_COST_ITEM" };
                let mut b = Vec::with_capacity(4);
                write_varint(wid, &mut b);
                let _ = stream.send_packet(pkt::PLAY_CLOSE_WINDOW_CS, &b).await;
                return Ok(json!({
                    "ok": dry_run,
                    "success": dry_run,
                    "reason": reason,
                    "bought": 0,
                    "dropped": 0,
                    "trade_index": trade_idx,
                    "price": price,
                    "offers_count": offers_count,
                    "villager_id": eid,
                    "state": villager_trade.status_json(),
                }));
            }

            let burst_deadline = Instant::now() + Duration::from_millis(burst_timeout_ms);
            let mut performed = 0i32;
            let mut bought = 0i32;
            let mut closed_early = false;
            for _ in 0..max_times {
                if Instant::now() >= burst_deadline || villager_trade.window.is_none() {
                    closed_early = villager_trade.window.is_none();
                    break;
                }
                stream.send_packet(pkt::PLAY_SELECT_TRADE, &encode_select_trade(trade_idx as i32)).await.map_err(|e| e.to_string())?;
                // 拿取交易结果槽（slot 2，shift-click 进背包）
                let sid = open_window.state_id;
                let click_pkt = write_window_click_basic(wid, sid, 2, 0, 1);
                stream.send_packet(pkt::PLAY_WINDOW_CLICK, &click_pkt).await.map_err(|e| e.to_string())?;
                performed += 1;
                bought += out_cnt;
                let mut no_chat = None;
                let _ = pump_play_until(
                    stream, Duration::from_millis(40), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                    open_window, villager_trade, servux, time_state, &mut no_chat,
                    |_, _, vt, _, _| vt.window.is_none(),
                ).await?;
            }

            // 关闭交易窗后再按需自动丢出目标物品
            if villager_trade.window.is_some() {
                let mut b = Vec::with_capacity(4);
                write_varint(wid, &mut b);
                let _ = stream.send_packet(pkt::PLAY_CLOSE_WINDOW_CS, &b).await;
                villager_trade.on_window_closed(wid);
                open_window.on_close_window(wid);
            }
            let mut dropped = 0i32;
            if villager_trade.config.auto_drop && bought > 0 {
                // 等待服务端将成交物品同步到玩家背包（window_id=0）后再精准丢弃
                let mut no_chat = None;
                let before_cnt = inventory.count_item(&out_item);
                let _ = pump_play_until(
                    stream, Duration::from_millis(200), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                    open_window, villager_trade, servux, time_state, &mut no_chat,
                    |inv, _, _, _, _| inv.count_item(&out_item) > before_cnt,
                ).await?;
                dropped = drop_items_by_name(
                    stream,
                    &out_item,
                    bought,
                    self_entity_id,
                    pos,
                    yaw,
                    pitch,
                    world,
                    entities,
                    inventory,
                    open_window,
                    villager_trade,
                    servux,
                    time_state,
                )
                .await
                .unwrap_or(0);
            }
            villager_trade.record_trade(bought.max(0) as u64, dropped.max(0) as u64);
            let ok = bought > 0;
            Ok(json!({
                "ok": ok,
                "success": ok,
                "partial": closed_early && bought > 0,
                "reason": if closed_early && bought > 0 { "WINDOW_CLOSED_EARLY" } else if ok { "OK" } else { "NO_TRADE" },
                "bought": bought,
                "dropped": dropped,
                "performed": performed,
                "trades_performed": performed,
                "trade_index": trade_idx,
                "price": price,
                "item": out_item,
                "offers_count": offers_count,
                "villager_id": eid,
                "state": villager_trade.status_json(),
            }))
        }
        "villager_trade_state" => Ok(villager_trade.status_json()),
        "villager_trade_cleanup" => {
            villager_trade.cleanup();
            Ok(json!({ "success": true }))
        }

        // ── Servux Entity Data Sync v2（逐字节对齐 handlers/servux.js） ──
        "servux_handshake" => {
            require_play()?;
            if servux.handshake_ok {
                let mut st = servux.status_json();
                if let Some(obj) = st.as_object_mut() {
                    obj.insert("success".into(), Value::Bool(true));
                }
                return Ok(st);
            }
            let timeout_ms = pi32("timeout_ms", 3500).clamp(300, 15_000) as u64;
            servux.handshake_mismatch = false;
            servux.handshake_failed = false;
            let pkt_buf = servux.build_handshake_packet();
            stream.send_packet(pkt::PLAY_CUSTOM_PAYLOAD_CS, &pkt_buf).await.map_err(|e| e.to_string())?;
            let mut no_chat = None;
            let _ = pump_play_until(
                stream,
                Duration::from_millis(timeout_ms),
                self_entity_id,
                pos,
                yaw,
                pitch,
                world,
                entities,
                inventory,
                open_window,
                villager_trade,
                servux,
                time_state,
                &mut no_chat,
                |_, _, _, sx, _| sx.handshake_ok || sx.handshake_failed,
            )
            .await?;
            let mut st = servux.status_json();
            if let Some(obj) = st.as_object_mut() {
                obj.insert("success".into(), Value::Bool(servux.handshake_ok));
                if !servux.handshake_ok {
                    let msg = servux
                        .last_error
                        .clone()
                        .unwrap_or_else(|| "Servux handshake timeout".to_string());
                    obj.insert("error".into(), Value::String(msg));
                }
            }
            Ok(st)
        }
        "preview_container_at" => {
            require_play()?;
            let (x, y, z) = (pi32("x", 0), pi32("y", 0), pi32("z", 0));
            let timeout_ms = pi32("timeout_ms", 5000).clamp(300, 20_000) as u64;

            // 尚未握手时先自动尝试一次 Servux v2 握手
            if !servux.handshake_ok {
                servux.handshake_mismatch = false;
                servux.handshake_failed = false;
                let hs_pkt = servux.build_handshake_packet();
                stream.send_packet(pkt::PLAY_CUSTOM_PAYLOAD_CS, &hs_pkt).await.map_err(|e| e.to_string())?;
                let mut no_chat = None;
                let _ = pump_play_until(
                    stream,
                    Duration::from_millis(3000),
                    self_entity_id,
                    pos,
                    yaw,
                    pitch,
                    world,
                    entities,
                    inventory,
                    open_window,
                    villager_trade,
                    servux,
                    time_state,
                    &mut no_chat,
                    |_, _, _, sx, _| sx.handshake_ok || sx.handshake_failed,
                )
                .await?;
                if !servux.handshake_ok {
                    let err_msg = servux
                        .last_error
                        .clone()
                        .unwrap_or_else(|| "handshake failed".to_string());
                    return Ok(json!({
                        "success": false,
                        "x": x,
                        "y": y,
                        "z": z,
                        "error": format!("Servux not available: {err_msg}"),
                    }));
                }
            }

            let key = (x, y, z);
            servux.clear_block_result(key);
            let req_pkt = servux.build_block_entity_request(x, y, z);
            stream.send_packet(pkt::PLAY_CUSTOM_PAYLOAD_CS, &req_pkt).await.map_err(|e| e.to_string())?;
            let mut no_chat = None;
            let got = pump_play_until(
                stream,
                Duration::from_millis(timeout_ms),
                self_entity_id,
                pos,
                yaw,
                pitch,
                world,
                entities,
                inventory,
                open_window,
                villager_trade,
                servux,
                time_state,
                &mut no_chat,
                |_, _, _, sx, _| sx.has_block_result(key),
            )
            .await?;

            if !got {
                return Ok(json!({
                    "success": false,
                    "x": x,
                    "y": y,
                    "z": z,
                    "error": format!("Servux read timeout at ({x},{y},{z})"),
                }));
            }
            match servux.take_block_result(key) {
                Some(Ok(items)) => Ok(json!({
                    "success": true,
                    "source": "servux",
                    "x": x,
                    "y": y,
                    "z": z,
                    "count": items.len(),
                    "items": items,
                })),
                Some(Err(err)) => Ok(json!({
                    "success": false,
                    "x": x,
                    "y": y,
                    "z": z,
                    "error": err,
                })),
                None => Ok(json!({
                    "success": false,
                    "x": x,
                    "y": y,
                    "z": z,
                    "error": format!("Servux response missing at ({x},{y},{z})"),
                })),
            }
        }
        "servux_entity_request" | "preview_entity_at" => {
            require_play()?;
            let entity_id = params
                .get("entity_id")
                .or_else(|| params.get("id"))
                .and_then(Value::as_i64)
                .ok_or("entity_id 必填")? as i32;
            let timeout_ms = pi32("timeout_ms", 5000).clamp(300, 20_000) as u64;
            if !servux.handshake_ok {
                servux.handshake_mismatch = false;
                servux.handshake_failed = false;
                let hs_pkt = servux.build_handshake_packet();
                stream.send_packet(pkt::PLAY_CUSTOM_PAYLOAD_CS, &hs_pkt).await.map_err(|e| e.to_string())?;
                let mut no_chat = None;
                let _ = pump_play_until(
                    stream, Duration::from_millis(3000), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                    open_window, villager_trade, servux, time_state, &mut no_chat,
                    |_, _, _, sx, _| sx.handshake_ok || sx.handshake_failed,
                ).await?;
                if !servux.handshake_ok {
                    return Ok(json!({
                        "success": false,
                        "entity_id": entity_id,
                        "error": format!("Servux not available: {}", servux.last_error.clone().unwrap_or_else(|| "handshake failed".into())),
                    }));
                }
            }
            servux.clear_entity_result(entity_id);
            let req_pkt = servux.build_entity_request(entity_id);
            stream.send_packet(pkt::PLAY_CUSTOM_PAYLOAD_CS, &req_pkt).await.map_err(|e| e.to_string())?;
            let mut no_chat = None;
            let got = pump_play_until(
                stream, Duration::from_millis(timeout_ms), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                open_window, villager_trade, servux, time_state, &mut no_chat,
                |_, _, _, sx, _| sx.has_entity_result(entity_id),
            ).await?;
            if !got {
                return Ok(json!({ "success": false, "entity_id": entity_id, "error": format!("Servux entity read timeout for {entity_id}") }));
            }
            match servux.take_entity_result(entity_id) {
                Some(Ok(data)) => Ok(json!({ "success": true, "source": "servux", "entity_id": entity_id, "data": data })),
                Some(Err(err)) => Ok(json!({ "success": false, "entity_id": entity_id, "error": err })),
                None => Ok(json!({ "success": false, "entity_id": entity_id, "error": "Servux entity response missing" })),
            }
        }
        "get_time_status" => Ok(time_state.status_json_with_pos(dimension, Some((pos.x, pos.y, pos.z)))),
        "find_bed" => {
            let r = pi32("radius", 32).clamp(1, 64);
            let names: Vec<String> = vec!["red_bed", "white_bed", "blue_bed", "green_bed", "black_bed", "yellow_bed", "cyan_bed", "light_blue_bed", "purple_bed", "orange_bed", "gray_bed", "light_gray_bed", "lime_bed", "pink_bed", "magenta_bed", "brown_bed"]
                .into_iter().map(String::from).collect();
            let beds = world.find_blocks(pos.x.floor() as i32, pos.y.floor() as i32, pos.z.floor() as i32, r, &names, 20);
            let list: Vec<Value> = beds.into_iter().filter(|(_, _, _, n)| is_bed_block_name(n)).map(|(x, y, z, n)| json!({"x": x, "y": y, "z": z, "name": n})).collect();
            Ok(json!({ "success": true, "count": list.len(), "beds": list }))
        }
        "sleep_at" | "interact_bed" => {
            require_play()?;
            let (x, y, z) = (pi32("x", 0), pi32("y", 0), pi32("z", 0));
            let force = pbool("force", false) || method == "interact_bed";
            if !force && !time_state.can_sleep() {
                return Ok(json!({
                    "success": false,
                    "sleeping": false,
                    "reason": "not_night",
                    "time_of_day": time_state.time_of_day,
                }));
            }
            let (nyaw, npitch) = compute_look_yaw_pitch((pos.x, pos.y + 1.62, pos.z), (x as f64 + 0.5, y as f64 + 0.5, z as f64 + 0.5));
            *yaw = nyaw;
            *pitch = npitch;
            let _ = stream.send_packet(pkt::PLAY_LOOK, &encode_look(nyaw, npitch, movement_flags(true, false))).await;
            send_tick_end_best_effort(stream).await;
            *block_seq = block_seq.wrapping_add(1).max(1);
            let pkt_buf = encode_block_place(0, x, y, z, BlockFace::Up, 0.5, 0.5, 0.5, false, false, *block_seq);
            stream.send_packet(pkt::PLAY_BLOCK_PLACE, &pkt_buf).await.map_err(|e| e.to_string())?;
            let mut replies: Option<Vec<String>> = Some(Vec::new());
            let _ = pump_play_until(
                stream, Duration::from_millis(500), self_entity_id, pos, yaw, pitch, world, entities, inventory,
                open_window, villager_trade, servux, time_state, &mut replies, |_, _, _, _, _| false,
            ).await?;
            let reply_text = replies.unwrap_or_default().join(" | ");
            let denied = reply_text.contains("只能在夜间")
                || reply_text.contains("怪物")
                || reply_text.to_ascii_lowercase().contains("you can only sleep")
                || reply_text.to_ascii_lowercase().contains("monsters nearby");
            if denied {
                time_state.sleeping = false;
                Ok(json!({ "success": false, "sleeping": false, "reason": "sleep_denied", "reply": reply_text, "x": x, "y": y, "z": z }))
            } else {
                time_state.sleeping = true;
                Ok(json!({ "success": true, "sleeping": true, "reply": reply_text, "x": x, "y": y, "z": z }))
            }
        }
        "wake_up" => {
            require_play()?;
            if let Some(eid) = self_entity_id {
                stream.send_packet(pkt::PLAY_ENTITY_ACTION, &encode_entity_action(eid, 0, 0)).await.map_err(|e| e.to_string())?;
            }
            time_state.sleeping = false;
            Ok(json!({ "success": true }))
        }

        // ── 战斗全套方法（严格对齐 handlers/combat.js） ──
        "set_auto_attack" => {
            let enabled = pbool("enabled", true);
            if !enabled {
                combat.mode = "off".to_string();
                return Ok(combat.status_json(entities.entities.len()));
            }
            let scan_r = params.get("scan_radius").or_else(|| params.get("radius")).and_then(Value::as_f64).unwrap_or(8.0);
            let atk_r = params.get("attack_radius").and_then(Value::as_f64).unwrap_or(3.0);
            combat.mode = "auto".to_string();
            combat.scan_radius = scan_r.clamp(1.0, 32.0);
            combat.attack_radius = atk_r.clamp(1.0, 8.0);
            combat.range = combat.attack_radius;
            combat.interval_ms = params.get("interval_ms").and_then(Value::as_u64).unwrap_or(1000).clamp(100, 10_000);
            combat.interval_tick = params.get("interval_tick").and_then(Value::as_u64).map(|v| v.max(1));
            combat.interval_mode = pstr("interval_mode", "auto");
            combat.move_to_target = pbool("move_to_target", false);
            combat.anti_afk = pbool("anti_afk", true);
            combat.stop_durability = params.get("stop_durability").and_then(Value::as_f64).unwrap_or(0.1);
            if let Some(arr) = params.get("target_types").or_else(|| params.get("targets")).and_then(Value::as_array) {
                combat.targets = arr.iter().filter_map(Value::as_str).map(String::from).collect();
            }
            Ok(combat.status_json(entities.entities.len()))
        }
        "set_guard" => {
            let enabled = pbool("enabled", true);
            if !enabled {
                combat.mode = "off".to_string();
                combat.guard_pos = None;
                return Ok(combat.status_json(entities.entities.len()));
            }
            let gx = params.get("x").and_then(Value::as_f64).unwrap_or(pos.x);
            let gy = params.get("y").and_then(Value::as_f64).unwrap_or(pos.y);
            let gz = params.get("z").and_then(Value::as_f64).unwrap_or(pos.z);
            let scan_r = params.get("scan_radius").or_else(|| params.get("radius")).and_then(Value::as_f64).unwrap_or(8.0);
            let atk_r = params.get("attack_radius").and_then(Value::as_f64).unwrap_or(3.0);
            combat.mode = "guard".to_string();
            combat.guard_pos = Some((gx, gy, gz));
            combat.guard_radius = scan_r.clamp(1.0, 64.0);
            combat.scan_radius = combat.guard_radius;
            combat.attack_radius = atk_r.clamp(1.0, 8.0);
            combat.range = combat.attack_radius;
            combat.interval_ms = params.get("interval_ms").and_then(Value::as_u64).unwrap_or(1000).clamp(100, 10_000);
            combat.interval_tick = params.get("interval_tick").and_then(Value::as_u64).map(|v| v.max(1));
            combat.interval_mode = pstr("interval_mode", "auto");
            combat.move_to_target = pbool("move_to_target", false);
            combat.stop_durability = params.get("stop_durability").and_then(Value::as_f64).unwrap_or(0.1);
            if let Some(arr) = params.get("target_types").or_else(|| params.get("targets")).and_then(Value::as_array) {
                combat.targets = arr.iter().filter_map(Value::as_str).map(String::from).collect();
            }
            Ok(combat.status_json(entities.entities.len()))
        }
        "stop_combat" => {
            combat.mode = "off".to_string();
            combat.guard_pos = None;
            controls.forward = false;
            if in_play {
                let _ = stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await;
            }
            Ok(json!({ "success": true, "active_mode": Value::Null, "mode": "off" }))
        }
        "attack" => {
            require_play()?;
            let eid = params.get("target_id").or_else(|| params.get("entity_id")).and_then(Value::as_i64).ok_or("target_id 必填")? as i32;
            stream.send_packet(pkt::PLAY_ATTACK, &write_attack_packet(eid)).await.map_err(|e| e.to_string())?;
            stream.send_packet(pkt::PLAY_PUNCH, &[]).await.map_err(|e| e.to_string())?;
            combat.attacks_total += 1;
            combat.last_target_id = Some(eid);
            Ok(json!({ "success": true, "entity_id": eid, "attacks_total": combat.attacks_total }))
        }
        "get_combat_status" => Ok(combat.status_json(entities.entities.len())),

        // ── AI 冰船竞速全套方法 ──
        "iceboat_load_plan" => {
            let plan = params.get("plan").unwrap_or(params);
            let cnt = iceboat.load_plan(plan)?;
            Ok(json!({ "success": true, "waypoints": cnt, "status": iceboat.status_json() }))
        }
        "iceboat_start" => {
            require_play()?;
            let laps = pi32("laps", 1).max(1) as u32;
            let wait_for_gate = pbool("wait_for_gate", true);
            let mode = pstr("mode", "mpc");
            let auto_mount = pbool("auto_mount", true);
            let mount_radius = pf64("mount_radius", 5.0);
            iceboat.start(laps, wait_for_gate, mode, auto_mount, mount_radius)?;
            Ok(iceboat.status_json())
        }
        "iceboat_stop" => {
            iceboat.stop();
            controls.forward = false;
            if in_play {
                let _ = stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await;
            }
            Ok(iceboat.status_json())
        }
        "iceboat_status" => Ok(iceboat.status_json()),
        "iceboat_unload" => {
            iceboat.unload();
            controls.forward = false;
            if in_play {
                let _ = stream.send_packet(pkt::PLAY_PLAYER_INPUT, &encode_player_input(controls.to_input_flags())).await;
            }
            Ok(iceboat.status_json())
        }

        // ── 自动追随指定玩家并尝试坐到头上（follow_player_*） ──
        "follow_player_start" | "follow_start" => {
            let player = ["player", "name", "target"]
                .iter()
                .find_map(|k| params.get(*k).and_then(Value::as_str))
                .unwrap_or("")
                .trim()
                .to_string();
            if player.is_empty() {
                return Err("player 不能为空".into());
            }
            if player.eq_ignore_ascii_case(real_name) {
                return Err("不能追随自己".into());
            }
            let pst = printer.status_json();
            let pstate = pst.get("state").and_then(Value::as_str).unwrap_or("idle");
            if pstate == "running" || pstate == "reconciling" {
                return Err("打印机正在运行，请先停止打印机再开启追随".into());
            }
            if iceboat.running {
                return Err("冰船竞速正在运行，请先停止冰船再开启追随".into());
            }
            if combat.mode == "guard" {
                return Err("守护模式（guard）正在运行，请先停止战斗再开启追随".into());
            }
            let distance = params
                .get("distance")
                .or_else(|| params.get("range"))
                .and_then(Value::as_f64);
            let interact = params.get("interact_interval_ms").and_then(Value::as_u64);
            let replan = params.get("replan_interval_ms").and_then(Value::as_u64);
            let same_player = !follow_settings.player.is_empty()
                && follow_settings.player.eq_ignore_ascii_case(&player);
            follow_settings.start(&player, distance, interact, replan)?;
            let tpask = params
                .get("tpask")
                .or_else(|| params.get("use_tpask"))
                .and_then(Value::as_bool);
            let tpask_interval = params.get("tpask_interval_ms").and_then(Value::as_u64);
            follow_settings.configure_tpask(tpask, tpask_interval);
            let ext_pos = params
                .get("use_external_pos")
                .or_else(|| params.get("external_pos"))
                .and_then(Value::as_bool);
            follow_settings.configure_external_pos(ext_pos);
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
            follow_settings.configure_formation(form, form_idx, form_total, form_spacing)?;
            follow_rt.reset_for_new_target(same_player);
            follow_rt.state = "starting".to_string();
            *active_path = None;
            if in_play {
                let was = controls.forward || controls.backward || controls.left || controls.right;
                controls.forward = false;
                controls.backward = false;
                controls.left = false;
                controls.right = false;
                if was {
                    let _ = stream
                        .send_packet(
                            pkt::PLAY_PLAYER_INPUT,
                            &encode_player_input(controls.to_input_flags()),
                        )
                        .await;
                }
            }
            let mut world_auto_enabled = false;
            let mut reconnect_required = false;
            if !cfg.enable_world && world.loaded_chunk_count() == 0 {
                // 低内存档位在登录时丢弃了区块包，服务端不会因运行期打开 world.enabled 而补发。
                // 立即重连：run_single_session 会按 persist.follow.enabled 从登录起解码区块。
                reconnect_required = true;
                follow_rt.reconnect_requested = true;
            }
            if !world.enabled {
                world.enabled = true;
                world_auto_enabled = true;
            }
            let now = std::time::Instant::now();
            if let (Some(x), Some(y), Some(z)) = (
                params.get("x").and_then(Value::as_f64),
                params.get("y").and_then(Value::as_f64),
                params.get("z").and_then(Value::as_f64),
            ) {
                let dim = params
                    .get("dimension")
                    .or_else(|| params.get("world"))
                    .and_then(Value::as_str)
                    .map(|s| s.to_string());
                let _ = apply_external_update(
                    follow_settings,
                    follow_rt,
                    Some(&player),
                    x,
                    y,
                    z,
                    dim,
                    dimension,
                    now,
                )?;
            }
            follow_rt.last_bot_pos = Some((pos.x, pos.y, pos.z));
            let mut st = build_status_json(
                follow_settings,
                follow_rt,
                real_name,
                dimension,
                world.enabled,
                player_registry,
                entities,
                self_entity_id,
                now,
            );
            if world_auto_enabled {
                if let Some(obj) = st.as_object_mut() {
                    obj.insert("world_auto_enabled".into(), json!(true));
                }
            }
            if reconnect_required {
                if let Some(obj) = st.as_object_mut() {
                    obj.insert("reconnect_required".into(), json!(true));
                    obj.insert(
                        "message".into(),
                        json!("当前低内存档位登录时未解码区块，正在自动重连以启用世界区块解码"),
                    );
                }
            }
            Ok(st)
        }
        "follow_player_stop" | "follow_stop" => {
            let was_sprinting = follow_rt.sprinting;
            let was_riding = follow_rt.was_riding_target || villager_trade.in_vehicle;
            follow_settings.stop();
            follow_rt.reset_all();
            follow_rt.state = "stopped".to_string();
            *active_path = None;
            if in_play {
                if was_riding {
                    // 停追随前若正骑在玩家头上/叠罗汉，先发一次 shift 解除骑乘避免挂在空中
                    controls.sneak = true;
                    let _ = stream
                        .send_packet(
                            pkt::PLAY_PLAYER_INPUT,
                            &encode_player_input(controls.to_input_flags()),
                        )
                        .await;
                    let _ = stream.send_packet(pkt::PLAY_TICK_END, &[]).await;
                    villager_trade.in_vehicle = false;
                    villager_trade.vehicle_id = None;
                }
                if was_sprinting {
                    if let Some(eid) = self_entity_id {
                        let _ = stream
                            .send_packet(
                                pkt::PLAY_ENTITY_ACTION,
                                &encode_entity_action(eid, 2, 0),
                            )
                            .await;
                    }
                }
                let was = controls.forward
                    || controls.backward
                    || controls.left
                    || controls.right
                    || controls.sneak;
                controls.forward = false;
                controls.backward = false;
                controls.left = false;
                controls.right = false;
                controls.sneak = false;
                if was {
                    let _ = stream
                        .send_packet(
                            pkt::PLAY_PLAYER_INPUT,
                            &encode_player_input(controls.to_input_flags()),
                        )
                        .await;
                }
            }
            follow_rt.last_bot_pos = Some((pos.x, pos.y, pos.z));
            Ok(build_status_json(
                follow_settings,
                follow_rt,
                real_name,
                dimension,
                world.enabled,
                player_registry,
                entities,
                self_entity_id,
                std::time::Instant::now(),
            ))
        }
        "follow_player_config" | "follow_config" => {
            let prev_riding = follow_settings.formation.is_riding_mode();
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
            let changed =
                follow_settings.configure_formation(form, form_idx, form_total, form_spacing)?;
            if let Some(d) = params
                .get("distance")
                .or_else(|| params.get("stop_distance"))
                .and_then(Value::as_f64)
            {
                if d.is_finite() {
                    follow_settings.stop_distance = d.clamp(1.0, 6.0);
                }
            }
            let tpask = params
                .get("tpask")
                .or_else(|| params.get("use_tpask"))
                .and_then(Value::as_bool);
            let tpask_interval = params.get("tpask_interval_ms").and_then(Value::as_u64);
            follow_settings.configure_tpask(tpask, tpask_interval);
            let ext_pos = params
                .get("use_external_pos")
                .or_else(|| params.get("external_pos"))
                .and_then(Value::as_bool);
            follow_settings.configure_external_pos(ext_pos);
            if changed {
                *active_path = None;
                follow_rt.last_replan_at = None;
                follow_rt.last_path_goal = None;
                follow_rt.in_formation_settled = false;
                // 从叠罗汉坐头实时切换到行走队形时，若正骑在目标头上则先蹲下下来再归队
                if prev_riding && !follow_settings.formation.is_riding_mode() {
                    if follow_rt.was_riding_target || villager_trade.in_vehicle {
                        follow_rt.was_riding_target = false;
                        follow_rt.riding_target_id = None;
                        follow_rt.riding_vehicle_id = None;
                        follow_rt.riding_since = None;
                        villager_trade.in_vehicle = false;
                        villager_trade.vehicle_id = None;
                        follow_rt.request_unmount_sneak("formation_switched");
                    }
                }
            }
            // 支持编队协调器下发队友看到的实时 MC 实体坐标、朝向与足迹轨迹
            if let Some(lp) = params.get("leader_pos").and_then(Value::as_object) {
                if let (Some(lx), Some(ly), Some(lz)) = (
                    lp.get("x").and_then(Value::as_f64),
                    lp.get("y").and_then(Value::as_f64),
                    lp.get("z").and_then(Value::as_f64),
                ) {
                    let lplayer = params.get("leader_player").and_then(Value::as_str);
                    let ldim = params
                        .get("leader_dimension")
                        .and_then(Value::as_str)
                        .map(|s| s.to_string());
                    let lhead = params.get("leader_heading").and_then(Value::as_array).and_then(|a| {
                        if a.len() >= 2 {
                            Some((a[0].as_f64()?, a[1].as_f64()?))
                        } else {
                            None
                        }
                    });
                    let ltrail: Option<Vec<[f64; 3]>> = params
                        .get("leader_trail")
                        .and_then(Value::as_array)
                        .map(|arr| {
                            arr.iter()
                                .filter_map(|it| {
                                    let p = it.as_array()?;
                                    if p.len() >= 3 {
                                        Some([p[0].as_f64()?, p[1].as_f64()?, p[2].as_f64()?])
                                    } else {
                                        None
                                    }
                                })
                                .collect()
                        });
                    apply_swarm_sync(
                        follow_settings,
                        follow_rt,
                        lplayer,
                        lx,
                        ly,
                        lz,
                        lhead,
                        ltrail.as_deref(),
                        ldim,
                        dimension,
                        std::time::Instant::now(),
                    );
                }
            }
            follow_rt.last_bot_pos = Some((pos.x, pos.y, pos.z));
            Ok(build_status_json(
                follow_settings,
                follow_rt,
                real_name,
                dimension,
                world.enabled,
                player_registry,
                entities,
                self_entity_id,
                std::time::Instant::now(),
            ))
        }
        "follow_player_status" | "follow_status" => {
            follow_rt.last_bot_pos = Some((pos.x, pos.y, pos.z));
            let compact = params.get("compact").and_then(Value::as_bool).unwrap_or(false);
            let mut st = build_status_json_opts(
                follow_settings,
                follow_rt,
                real_name,
                dimension,
                world.enabled,
                player_registry,
                entities,
                self_entity_id,
                std::time::Instant::now(),
                compact,
            );
            if let Some(obj) = st.as_object_mut() {
                obj.insert("physics".into(), physics.status_json());
            }
            Ok(st)
        }
        "follow_player_update" | "follow_update" => {
            let x = params
                .get("x")
                .and_then(Value::as_f64)
                .ok_or_else(|| "x 必填且必须是数字".to_string())?;
            let y = params
                .get("y")
                .and_then(Value::as_f64)
                .ok_or_else(|| "y 必填且必须是数字".to_string())?;
            let z = params
                .get("z")
                .and_then(Value::as_f64)
                .ok_or_else(|| "z 必填且必须是数字".to_string())?;
            let player = params.get("player").and_then(Value::as_str);
            let dim = params
                .get("dimension")
                .or_else(|| params.get("world"))
                .and_then(Value::as_str)
                .map(|s| s.to_string());
            let now = std::time::Instant::now();
            let applied = apply_external_update(
                follow_settings,
                follow_rt,
                player,
                x,
                y,
                z,
                dim,
                dimension,
                now,
            )?;
            follow_rt.last_bot_pos = Some((pos.x, pos.y, pos.z));
            let mut st = build_status_json(
                follow_settings,
                follow_rt,
                real_name,
                dimension,
                world.enabled,
                player_registry,
                entities,
                self_entity_id,
                now,
            );
            if let Some(obj) = st.as_object_mut() {
                let active_applied = applied && follow_settings.use_external_pos;
                obj.insert("applied".into(), json!(active_applied));
                if !applied {
                    obj.insert("reason".into(), json!("dimension_mismatch"));
                } else if !follow_settings.use_external_pos {
                    obj.insert("reason".into(), json!("external_pos_disabled"));
                }
            }
            Ok(st)
        }

        // ── 自动进食（副手 / 快捷栏 / 主背包） ──
        "auto_eat_status" => Ok(auto_eat_rt.status_json(auto_eat_cfg, inventory, current_food, current_health)),
        "auto_eat_configure" => {
            auto_eat_cfg.apply_params(params);
            Ok(auto_eat_rt.status_json(auto_eat_cfg, inventory, current_food, current_health))
        }
        "auto_eat_start" => {
            auto_eat_cfg.apply_params(params);
            auto_eat_cfg.enabled = true;
            Ok(auto_eat_rt.status_json(auto_eat_cfg, inventory, current_food, current_health))
        }
        "auto_eat_stop" => {
            auto_eat_cfg.enabled = false;
            Ok(auto_eat_rt.status_json(auto_eat_cfg, inventory, current_food, current_health))
        }
        "eat_now" => {
            require_play()?;
            auto_eat_rt.force_eat_once = true;
            auto_eat_rt.next_allowed_at = None;
            Ok(auto_eat_rt.status_json(auto_eat_cfg, inventory, current_food, current_health))
        }

        other => Err(format!("Unknown method: {other}")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_delayed_queue_ordering_and_ready() {
        let mut q = DelayedQueue::default();
        q.schedule(50, "/later".into(), 1);
        q.schedule(0, "/now".into(), 0);
        let first = q.pop_if_ready(Instant::now()).expect("immediate cmd ready");
        assert_eq!(first.0, "/now");
        assert!(q.pop_if_ready(Instant::now()).is_none());
    }

    #[test]
    fn test_parse_play_login_extracts_dim_and_gamemode() {
        let mut p = Vec::new();
        p.extend_from_slice(&42i32.to_be_bytes()); // entityId
        p.push(0); // isHardcore
        write_varint(1, &mut p); // worldNames len
        write_string("minecraft:overworld", &mut p);
        write_varint(100, &mut p); // maxPlayers
        write_varint(8, &mut p); // viewDistance
        write_varint(6, &mut p); // simDistance
        p.push(0); // reducedDebugInfo
        p.push(1); // enableRespawnScreen
        p.push(0); // doLimitedCrafting
        // SpawnInfo
        write_varint(0, &mut p); // dimension registry id
        write_string("minecraft:overworld", &mut p);
        p.extend_from_slice(&123456i64.to_be_bytes()); // hashedSeed
        p.push(0); // gamemode = survival
        let (eid, dim, gm) = parse_play_login(&p).expect("should parse PLAY_LOGIN");
        assert_eq!(eid, 42);
        assert_eq!(dim, "minecraft:overworld");
        assert_eq!(gm, "survival");
    }

    #[test]
    fn test_write_chat_command_sanitizes() {
        let pkt = write_chat_command("/afk\r\n§c").unwrap();
        let mut c = 0;
        assert_eq!(read_string(&pkt, &mut c).unwrap(), "afkc");
        assert!(write_chat_command("   \r\n  ").is_none());
    }

    #[test]
    fn test_parse_play_position_update_263_full_confirm_and_relative() {
        let mut pos = Position { x: 10.0, y: 64.0, z: -20.0 };
        let mut yaw = 15.0f32;
        let mut pitch = -5.0f32;

        // 构造绝对传送包（flags = 0）
        let mut p = Vec::new();
        write_varint(7, &mut p); // teleport_id
        p.extend_from_slice(&(-2616.5f64).to_be_bytes());
        p.extend_from_slice(&(57.0f64).to_be_bytes());
        p.extend_from_slice(&(9626.25f64).to_be_bytes());
        p.extend_from_slice(&0.0f64.to_be_bytes()); // dx
        p.extend_from_slice(&0.0f64.to_be_bytes()); // dy
        p.extend_from_slice(&0.0f64.to_be_bytes()); // dz
        p.extend_from_slice(&90.0f32.to_be_bytes()); // yaw
        p.extend_from_slice(&(12.5f32).to_be_bytes()); // pitch
        p.extend_from_slice(&0u32.to_be_bytes()); // flags

        let (tp_id, tc) = parse_play_position_update(&p, &mut pos, &mut yaw, &mut pitch).expect("should parse");
        assert_eq!(tp_id, 7);
        assert_eq!(pos.x, -2616.5);
        assert_eq!(pos.y, 57.0);
        assert_eq!(pos.z, 9626.25);
        assert_eq!(yaw, 90.0);
        assert_eq!(pitch, 12.5);
        // 26.3 teleport_confirm = varint(1B) + 3*f64(24B) + 2*f32(8B) = 33 字节
        assert_eq!(tc.len(), 33);

        // 构造相对偏移包（flags = x|y|yaw = 0x01 | 0x02 | 0x08）
        let mut pr = Vec::new();
        write_varint(8, &mut pr);
        pr.extend_from_slice(&1.5f64.to_be_bytes());
        pr.extend_from_slice(&(-2.0f64).to_be_bytes());
        pr.extend_from_slice(&(100.0f64).to_be_bytes()); // z 绝对
        pr.extend_from_slice(&0.0f64.to_be_bytes());
        pr.extend_from_slice(&0.0f64.to_be_bytes());
        pr.extend_from_slice(&0.0f64.to_be_bytes());
        pr.extend_from_slice(&(-10.0f32).to_be_bytes()); // yaw 相对
        pr.extend_from_slice(&(0.0f32).to_be_bytes()); // pitch 绝对
        pr.extend_from_slice(&0x0bu32.to_be_bytes());

        let (tp2, _tc2) = parse_play_position_update(&pr, &mut pos, &mut yaw, &mut pitch).expect("should parse rel");
        assert_eq!(tp2, 8);
        assert_eq!(pos.x, -2615.0);
        assert_eq!(pos.y, 55.0);
        assert_eq!(pos.z, 100.0);
        assert_eq!(yaw, 80.0);
        assert_eq!(pitch, 0.0);

        // NaN 防护
        let mut pnan = Vec::new();
        write_varint(9, &mut pnan);
        pnan.extend_from_slice(&f64::NAN.to_be_bytes());
        pnan.extend_from_slice(&0.0f64.to_be_bytes());
        pnan.extend_from_slice(&0.0f64.to_be_bytes());
        pnan.extend_from_slice(&0.0f64.to_be_bytes());
        pnan.extend_from_slice(&0.0f64.to_be_bytes());
        pnan.extend_from_slice(&0.0f64.to_be_bytes());
        pnan.extend_from_slice(&0.0f32.to_be_bytes());
        pnan.extend_from_slice(&0.0f32.to_be_bytes());
        pnan.extend_from_slice(&0u32.to_be_bytes());
        assert!(parse_play_position_update(&pnan, &mut pos, &mut yaw, &mut pitch).is_none());

        // 确认 tick_end 包 ID 与 MC 26.3 协议 777 一致
        assert_eq!(pkt::PLAY_TICK_END, 0x0d);
    }

    #[test]
    fn test_servux_block_dispatch_coalescing_and_format() {
        let mut servux = ServuxState::default();
        let mut pending: HashMap<(i32, i32, i32), Vec<PendingServuxBlock>> = HashMap::new();
        let (tx1, mut rx1) = tokio::sync::oneshot::channel();
        let (tx2, mut rx2) = tokio::sync::oneshot::channel();
        let key = (-2615, 40, 9622);
        pending.entry(key).or_default().push(PendingServuxBlock {
            deadline: Instant::now() + Duration::from_secs(5),
            reply: tx1,
        });
        pending.entry(key).or_default().push(PendingServuxBlock {
            deadline: Instant::now() + Duration::from_secs(5),
            reply: tx2,
        });
        servux.block_results.insert(
            key,
            Ok(vec![json!({ "item_id": "minecraft:shears", "count": 1, "slot": 0 })]),
        );
        dispatch_servux_block_result(key, &mut servux, &mut pending);
        assert!(pending.is_empty());
        let r1 = rx1.try_recv().unwrap().unwrap();
        let r2 = rx2.try_recv().unwrap().unwrap();
        assert_eq!(r1["success"], true);
        assert_eq!(r1["source"], "servux");
        assert_eq!(r1["count"], 1);
        assert_eq!(r1, r2);
    }
}
