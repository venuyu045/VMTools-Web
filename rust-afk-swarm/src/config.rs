//! 运行配置：支持单 Bot CLI 模式（兼容 MineflayerProcessManager）与多 Bot Swarm JSON 配置模式。

use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::env;
use std::fs;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BotConfig {
    pub bot_id: String,
    pub mc_host: String,
    #[serde(default = "default_mc_port")]
    pub mc_port: u16,
    pub username: String,
    #[serde(default)]
    pub password: String,
    #[serde(default = "default_auth")]
    pub auth: String, // "offline" | "yggdrasil"
    #[serde(default)]
    pub auth_server_url: String,
    #[serde(default = "default_version")]
    pub version: String,
    #[serde(default = "default_protocol_version")]
    pub protocol_version: i32,
    #[serde(default = "default_view_distance")]
    pub view_distance: i8,
    #[serde(default = "default_auto_respawn")]
    pub auto_respawn: bool,
    #[serde(default)]
    pub auto_afk: bool,
    #[serde(default)]
    pub auto_afkfarm: bool,
    #[serde(default)]
    pub auto_afk_super: bool,
    #[serde(default = "default_afk_delay_ms")]
    pub afk_delay_ms: u64,
    #[serde(default = "default_confirm_delay_ms")]
    pub confirm_delay_ms: u64,
    #[serde(default = "default_status_interval_ms")]
    pub status_interval_ms: u64,
    #[serde(default = "default_reconnect_delay_s")]
    pub reconnect_delay_s: u64,
    /// 按需世界区块解码开关（默认 false 保持极简挂机低内存；开启后支持完整寻路/方块/扫描/打印机/睡觉）
    #[serde(default)]
    pub enable_world: bool,
    /// 内存允许驻留的最大区块数（按距玩家最近原则驱逐远端区块）
    #[serde(default = "default_max_chunks")]
    pub max_chunks: usize,
    /// 区块保留半径（单位：chunk）
    #[serde(default = "default_chunk_retention_radius")]
    pub chunk_retention_radius: i32,
    /// 启动后自动追随的玩家名（留空表示不自动追随，可在运行期通过 RPC 开启）
    #[serde(default)]
    pub follow_player: String,
    /// 饿了自动吃背包/副手食物（默认开启）
    #[serde(default = "default_auto_eat")]
    pub auto_eat: bool,
    /// 自动进食触发饥饿值阈值（food <= auto_eat_start_at 时触发，默认 16）
    #[serde(default = "default_auto_eat_start_at")]
    pub auto_eat_start_at: i32,
}

fn default_max_chunks() -> usize { 256 }
fn default_chunk_retention_radius() -> i32 { 6 }
fn default_auto_eat() -> bool { true }
fn default_auto_eat_start_at() -> i32 { 16 }

fn default_mc_port() -> u16 { 25565 }
fn default_auth() -> String { "offline".to_string() }
fn default_version() -> String { "26.3".to_string() }
fn default_protocol_version() -> i32 { 777 }
fn default_view_distance() -> i8 { 2 }
fn default_auto_respawn() -> bool { true }
fn default_afk_delay_ms() -> u64 { 6000 }
fn default_confirm_delay_ms() -> u64 { 6000 }
fn default_status_interval_ms() -> u64 { 10000 }
fn default_reconnect_delay_s() -> u64 { 30 }

impl BotConfig {
    /// 校验单个 Bot 配置的必要字段和合法取值（不回显密码）。
    pub fn validate(&self) -> Result<(), String> {
        if self.bot_id.trim().is_empty() {
            return Err("bot_id 不能为空".to_string());
        }
        if self.mc_host.trim().is_empty() {
            return Err(format!("bot {}: mc_host 不能为空", self.bot_id));
        }
        if self.mc_port == 0 {
            return Err(format!("bot {}: mc_port 不能为 0", self.bot_id));
        }
        if self.username.trim().is_empty() {
            return Err(format!("bot {}: username 不能为空", self.bot_id));
        }
        if self.protocol_version <= 0 {
            return Err(format!("bot {}: protocol_version 必须为正整数", self.bot_id));
        }
        let auth_lc = self.auth.trim().to_ascii_lowercase();
        match auth_lc.as_str() {
            "offline" => Ok(()),
            "yggdrasil" => {
                if self.auth_server_url.trim().is_empty() {
                    return Err(format!("bot {}: auth=yggdrasil 必须提供 auth_server_url", self.bot_id));
                }
                if !self.auth_server_url.starts_with("http://")
                    && !self.auth_server_url.starts_with("https://")
                {
                    return Err(format!(
                        "bot {}: auth_server_url 必须以 http:// 或 https:// 开头",
                        self.bot_id
                    ));
                }
                if self.password.is_empty() {
                    return Err(format!("bot {}: auth=yggdrasil 必须提供 password", self.bot_id));
                }
                Ok(())
            }
            "microsoft" => Err(format!(
                "bot {}: rust-afk-swarm 暂不支持 microsoft OAuth 登录（仅支持 offline / yggdrasil）",
                self.bot_id
            )),
            other => Err(format!(
                "bot {}: 不支持的 auth 模式 '{other}'（仅支持 offline / yggdrasil）",
                self.bot_id
            )),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SwarmFileConfig {
    #[serde(default = "default_ws_port")]
    pub ws_port: u16,
    #[serde(default)]
    pub fold_replacement_chars: bool,
    #[serde(default = "default_fold_min_run")]
    pub fold_min_run: usize,
    #[serde(default)]
    pub bots: Vec<BotConfig>,
}

fn default_ws_port() -> u16 { 44500 }
fn default_fold_min_run() -> usize { 3 }

#[derive(Debug, Clone)]
pub struct AppArgs {
    pub ws_port: u16,
    pub fold_replacement_chars: bool,
    pub fold_min_run: usize,
    pub bots: Vec<BotConfig>,
    pub swarm_mode: bool,
}

fn parse_u16_arg(map: &std::collections::HashMap<String, String>, key: &str, env_key: Option<&str>, default: u16) -> Result<u16, String> {
    if let Some(v) = map.get(key) {
        return v.parse::<u16>().map_err(|_| format!("参数 --{} 不是有效端口: {v}", key.replace('_', "-")));
    }
    if let Some(ek) = env_key {
        if let Ok(v) = env::var(ek) {
            if !v.trim().is_empty() {
                return v.trim().parse::<u16>().map_err(|_| format!("环境变量 {ek} 不是有效端口: {v}"));
            }
        }
    }
    Ok(default)
}

pub fn parse_args() -> Result<AppArgs, String> {
    let raw: Vec<String> = env::args().skip(1).collect();
    let mut map = std::collections::HashMap::<String, String>::new();
    let mut i = 0;
    while i < raw.len() {
        let token = &raw[i];
        if let Some((flag, val)) = token.split_once('=') {
            let k = flag.trim_start_matches('-').replace('-', "_");
            map.insert(k, val.to_string());
            i += 1;
            continue;
        }
        let k = token.trim_start_matches('-').replace('-', "_");
        if i + 1 < raw.len() && !raw[i + 1].starts_with("--") {
            map.insert(k, raw[i + 1].clone());
            i += 2;
        } else {
            map.insert(k, "true".to_string());
            i += 1;
        }
    }

    if let Some(cfg_path) = map.get("config") {
        let content = fs::read_to_string(cfg_path)
            .map_err(|e| format!("读取 swarm 配置文件失败 {cfg_path}: {e}"))?;
        let file_cfg: SwarmFileConfig = serde_json::from_str(&content)
            .map_err(|e| format!("解析 swarm 配置 JSON 失败: {e}"))?;
        let ws_port = parse_u16_arg(&map, "ws_port", None, file_cfg.ws_port)?;
        if ws_port == 0 {
            return Err("ws_port 不能为 0".to_string());
        }
        let mut seen = HashSet::new();
        for b in &file_cfg.bots {
            b.validate()?;
            if !seen.insert(b.bot_id.clone()) {
                return Err(format!("swarm 配置中存在重复 bot_id: {}", b.bot_id));
            }
        }
        return Ok(AppArgs {
            ws_port,
            fold_replacement_chars: file_cfg.fold_replacement_chars,
            fold_min_run: file_cfg.fold_min_run.max(2),
            bots: file_cfg.bots,
            swarm_mode: true,
        });
    }

    let ws_port = parse_u16_arg(&map, "ws_port", Some("WS_PORT"), 44444)?;
    if ws_port == 0 {
        return Err("ws_port 不能为 0".to_string());
    }
    let mc_host = map
        .get("mc_host")
        .cloned()
        .or_else(|| env::var("MC_HOST").ok())
        .unwrap_or_else(|| "127.0.0.1".to_string());
    let mc_port = parse_u16_arg(&map, "mc_port", Some("MC_PORT"), 25565)?;
    let username = map
        .get("username")
        .cloned()
        .or_else(|| env::var("MC_USERNAME").ok())
        .unwrap_or_else(|| "RustAfkBot".to_string());
    let password = map
        .get("password")
        .cloned()
        .or_else(|| env::var("MC_PASSWORD").ok())
        .unwrap_or_default();
    let auth = map
        .get("auth")
        .cloned()
        .or_else(|| env::var("MC_AUTH").ok())
        .unwrap_or_else(|| "offline".to_string());
    let auth_server_url = map
        .get("auth_server_url")
        .cloned()
        .or_else(|| env::var("AUTH_SERVER_URL").ok())
        .unwrap_or_default();
    let bot_id = map
        .get("bot_id")
        .cloned()
        .or_else(|| env::var("VMT_INSTANCE_ID").ok())
        .unwrap_or_else(|| username.clone());
    let version = map
        .get("version")
        .cloned()
        .unwrap_or_else(|| "26.3".to_string());
    let protocol_version = map
        .get("protocol_version")
        .map(|v| v.parse::<i32>().map_err(|_| format!("无效 protocol-version: {v}")))
        .transpose()?
        .unwrap_or(777);
    let view_distance = map
        .get("view_distance")
        .map(|v| v.parse::<i8>().map_err(|_| format!("无效 view-distance: {v}")))
        .transpose()?
        .unwrap_or(2)
        .clamp(2, 32);
    let status_interval_ms = map
        .get("status_interval")
        .map(|v| v.parse::<u64>().map_err(|_| format!("无效 status-interval: {v}")))
        .transpose()?
        .unwrap_or(10000);
    let afk_delay_ms = map
        .get("afk_delay_ms")
        .map(|v| v.parse::<u64>().map_err(|_| format!("无效 afk-delay-ms: {v}")))
        .transpose()?
        .unwrap_or(6000);
    let confirm_delay_ms = map
        .get("confirm_delay_ms")
        .map(|v| v.parse::<u64>().map_err(|_| format!("无效 confirm-delay-ms: {v}")))
        .transpose()?
        .unwrap_or(6000);
    let reconnect_delay_s = map
        .get("reconnect_delay_s")
        .map(|v| v.parse::<u64>().map_err(|_| format!("无效 reconnect-delay-s: {v}")))
        .transpose()?
        .unwrap_or(30);
    let parse_flag = |k: &str| {
        map.get(k)
            .map(|s| matches!(s.to_lowercase().as_str(), "1" | "true" | "yes" | "on"))
            .unwrap_or(false)
    };

    let enable_world = parse_flag("enable_world") || parse_flag("full_mf");
    // 未显式指定 max_chunks 时按 (2*view_distance+1)^2 + 32 自动推导且不低于 256，
    // 防止调大视野后误驱逐仓库边缘区块导致漏扫。
    let vd_chunks = ((view_distance as usize).saturating_mul(2) + 1)
        .saturating_pow(2)
        .saturating_add(32);
    let default_max_chunks = vd_chunks.max(256).min(4096);
    let max_chunks = map
        .get("max_chunks")
        .and_then(|v| v.parse::<usize>().ok())
        .unwrap_or(default_max_chunks)
        .clamp(16, 4096);
    let chunk_retention_radius = map
        .get("chunk_retention_radius")
        .and_then(|v| v.parse::<i32>().ok())
        .unwrap_or((view_distance as i32).max(6))
        .clamp(2, 32);
    let follow_player = map
        .get("follow_player")
        .cloned()
        .or_else(|| env::var("VMT_FOLLOW_PLAYER").ok())
        .unwrap_or_default()
        .trim()
        .to_string();
    let auto_eat = !matches!(map.get("auto_eat").map(String::as_str), Some("0") | Some("false"));
    let auto_eat_start_at = map
        .get("auto_eat_start")
        .or_else(|| map.get("auto_eat_start_at"))
        .and_then(|v| v.parse::<i32>().ok())
        .unwrap_or(16)
        .clamp(1, 19);

    let bot_cfg = BotConfig {
        bot_id,
        mc_host,
        mc_port,
        username,
        password,
        auth,
        auth_server_url,
        version,
        protocol_version,
        view_distance,
        auto_respawn: !matches!(map.get("auto_respawn").map(String::as_str), Some("0") | Some("false")),
        auto_afk: parse_flag("auto_afk"),
        auto_afkfarm: parse_flag("auto_afkfarm"),
        auto_afk_super: parse_flag("auto_afk_super"),
        afk_delay_ms,
        confirm_delay_ms,
        status_interval_ms,
        reconnect_delay_s,
        enable_world,
        max_chunks,
        chunk_retention_radius,
        follow_player,
        auto_eat,
        auto_eat_start_at,
    };
    bot_cfg.validate()?;

    Ok(AppArgs {
        ws_port,
        fold_replacement_chars: !matches!(
            map.get("fold_replacement_chars").map(String::as_str),
            Some("0") | Some("false")
        ),
        fold_min_run: map
            .get("fold_min_run")
            .and_then(|v| v.parse().ok())
            .unwrap_or(3)
            .max(2),
        swarm_mode: false,
        bots: vec![bot_cfg],
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_offline() -> BotConfig {
        BotConfig {
            bot_id: "b1".into(),
            mc_host: "127.0.0.1".into(),
            mc_port: 25565,
            username: "tester".into(),
            password: String::new(),
            auth: "offline".into(),
            auth_server_url: String::new(),
            version: "26.3".into(),
            protocol_version: 777,
            view_distance: 2,
            auto_respawn: true,
            auto_afk: false,
            auto_afkfarm: false,
            auto_afk_super: false,
            afk_delay_ms: 6000,
            confirm_delay_ms: 6000,
            status_interval_ms: 10000,
            reconnect_delay_s: 30,
            enable_world: false,
            max_chunks: 256,
            chunk_retention_radius: 6,
            follow_player: String::new(),
            auto_eat: true,
            auto_eat_start_at: 16,
        }
    }

    #[test]
    fn test_bot_config_validate_rejects_microsoft_and_bad_yggdrasil() {
        assert!(sample_offline().validate().is_ok());

        let mut ms = sample_offline();
        ms.auth = "microsoft".into();
        assert!(ms.validate().unwrap_err().contains("microsoft"));

        let mut ygg = sample_offline();
        ygg.auth = "yggdrasil".into();
        assert!(ygg.validate().is_err());

        ygg.auth_server_url = "https://skin.example.com".into();
        assert!(ygg.validate().is_err()); // 缺 password

        ygg.password = "pw".into();
        assert!(ygg.validate().is_ok());
    }
}
