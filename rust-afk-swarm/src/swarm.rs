//! Swarm 管理器：在单进程内并发托管 1~N 个极简挂机 Bot，并提供 /proc/self/status RSS 统计。

use std::collections::HashMap;
use std::fs;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

use reqwest::Client;
use tokio::sync::{broadcast, mpsc, RwLock};

use crate::bot::{run_bot_loop, BotCmd, BotHandle, BotStatusSnapshot, Position};
use crate::config::BotConfig;

pub struct SwarmManager {
    pub bots: RwLock<HashMap<String, BotHandle>>,
    pub http: Client,
    pub ws_tx: broadcast::Sender<String>,
    pub fold_repl: bool,
    pub fold_min_run: usize,
    next_instance_id: AtomicU64,
}

impl SwarmManager {
    pub fn new(ws_tx: broadcast::Sender<String>, fold_repl: bool, fold_min_run: usize) -> Self {
        let http = Client::builder()
            .connect_timeout(std::time::Duration::from_secs(10))
            .timeout(std::time::Duration::from_secs(15))
            .build()
            .expect("reqwest client");
        Self {
            bots: RwLock::new(HashMap::new()),
            http,
            ws_tx,
            fold_repl,
            fold_min_run,
            next_instance_id: AtomicU64::new(1),
        }
    }

    pub async fn spawn_bot(self: &Arc<Self>, cfg: BotConfig) -> Result<(), String> {
        cfg.validate()?;
        let bot_id = cfg.bot_id.clone();
        let instance_id = self.next_instance_id.fetch_add(1, Ordering::Relaxed);
        let (cmd_tx, cmd_rx) = mpsc::channel::<BotCmd>(64);
        let status = Arc::new(RwLock::new(BotStatusSnapshot {
            bot_id: bot_id.clone(),
            connected: false,
            logged_in: false,
            username: cfg.username.clone(),
            position: Position::default(),
            yaw: 0.0,
            pitch: 0.0,
            health: 20.0,
            food: 20,
            dimension: "unknown".to_string(),
            game_mode: "unknown".to_string(),
            ping: -1,
            region_label: "unknown".to_string(),
            action: "afk".to_string(),
            combat_mode: "off".to_string(),
            entity_count: 0,
            inventory: Vec::new(),
        }));

        let handle = BotHandle {
            bot_id: bot_id.clone(),
            instance_id,
            cmd_tx,
            status: status.clone(),
        };

        // 查重与插入在同一把写锁内完成，避免并发 swarm_add 产生孤儿任务
        {
            let mut guard = self.bots.write().await;
            if guard.contains_key(&bot_id) {
                return Err(format!("bot {bot_id} 已存在"));
            }
            guard.insert(bot_id.clone(), handle);
        }

        let mgr = Arc::clone(self);
        let http = self.http.clone();
        let ws_tx = self.ws_tx.clone();
        let fold_repl = self.fold_repl;
        let fold_min_run = self.fold_min_run;
        tokio::spawn(async move {
            run_bot_loop(cfg, http, ws_tx, status, cmd_rx, fold_repl, fold_min_run).await;
            mgr.remove_if_instance(&bot_id, instance_id).await;
        });
        Ok(())
    }

    async fn remove_if_instance(&self, bot_id: &str, instance_id: u64) {
        let mut guard = self.bots.write().await;
        if guard.get(bot_id).map(|h| h.instance_id) == Some(instance_id) {
            guard.remove(bot_id);
        }
    }

    pub async fn remove_bot(&self, bot_id: &str) -> bool {
        if let Some(handle) = self.bots.write().await.remove(bot_id) {
            let _ = handle.cmd_tx.send(BotCmd::Stop).await;
            true
        } else {
            false
        }
    }

    pub async fn stop_all(&self) {
        let handles: Vec<BotHandle> = self.bots.write().await.drain().map(|(_, h)| h).collect();
        for h in handles {
            let _ = h.cmd_tx.send(BotCmd::Stop).await;
        }
    }

    pub async fn get_default_or_by_id(&self, bot_id: Option<&str>) -> Option<BotHandle> {
        let guard = self.bots.read().await;
        if let Some(id) = bot_id {
            if !id.is_empty() {
                return guard.get(id).cloned();
            }
        }
        // 确定性选择字典序最小的 bot_id，避免 HashMap 随机迭代
        guard
            .iter()
            .min_by(|(a, _), (b, _)| a.cmp(b))
            .map(|(_, h)| h.clone())
    }

    pub async fn list_snapshots(&self) -> Vec<BotStatusSnapshot> {
        let mut handles: Vec<BotHandle> = self.bots.read().await.values().cloned().collect();
        handles.sort_by(|a, b| a.bot_id.cmp(&b.bot_id));
        let mut out = Vec::with_capacity(handles.len());
        for h in handles {
            out.push(h.status.read().await.clone());
        }
        out
    }

    #[cfg(test)]
    pub async fn insert_handle_for_test(&self, handle: BotHandle) {
        self.bots.write().await.insert(handle.bot_id.clone(), handle);
    }
}

/// 读取当前进程真实物理内存占用 RSS（MB，Linux /proc/self/status）。
pub fn read_self_rss_mb() -> f64 {
    if let Ok(text) = fs::read_to_string("/proc/self/status") {
        for line in text.lines() {
            if let Some(rest) = line.strip_prefix("VmRSS:") {
                if let Some(kb) = rest.split_whitespace().next().and_then(|s| s.parse::<f64>().ok()) {
                    return (kb / 1024.0 * 10.0).round() / 10.0;
                }
            }
        }
    }
    0.0
}
