//! rust-afk-swarm 入口：极简无头 Minecraft 挂机 Swarm 守护进程。

mod auto_eat;
mod blocks_ops;
mod bot;
mod config;
mod features;
mod follow;
mod mc_blocks_263;
mod mc_data_263;
mod nbt_text;
mod pathfinder;
mod physics;
mod printer;
mod protocol;
mod schematic;
mod servux_sleep_ess;
mod swarm;
mod varint;
mod villager_trade;
mod world;
mod ws_server;
mod yggdrasil;

use std::sync::Arc;
use tokio::sync::broadcast;

use crate::config::parse_args;
use crate::swarm::{read_self_rss_mb, SwarmManager};
use crate::ws_server::run_ws_server;

async fn wait_shutdown_signal() {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{signal, SignalKind};
        let mut term = signal(SignalKind::terminate()).expect("register SIGTERM");
        tokio::select! {
            _ = tokio::signal::ctrl_c() => {}
            _ = term.recv() => {}
        }
    }
    #[cfg(not(unix))]
    {
        let _ = tokio::signal::ctrl_c().await;
    }
}

// 单线程 current_thread 调度器足够轻松扛住几十上百个低频挂机连接，省去多线程栈内存！
#[tokio::main(flavor = "current_thread")]
async fn main() {
    let args = match parse_args() {
        Ok(a) => a,
        Err(e) => {
            eprintln!("[rust-afk] 参数错误: {e}");
            std::process::exit(1);
        }
    };

    let (ws_tx, _) = broadcast::channel::<String>(512);
    let manager = Arc::new(SwarmManager::new(
        ws_tx,
        args.fold_replacement_chars,
        args.fold_min_run,
    ));

    println!(
        "[rust-afk] starting mode={} ws_port={} bots={} initial_rss={}MB",
        if args.swarm_mode { "swarm" } else { "single" },
        args.ws_port,
        args.bots.len(),
        read_self_rss_mb()
    );

    let ws_mgr = manager.clone();
    let ws_port = args.ws_port;
    let ws_task = tokio::spawn(async move {
        if let Err(e) = run_ws_server(ws_port, ws_mgr).await {
            eprintln!("[rust-afk] WS server error: {e}");
            std::process::exit(1);
        }
    });

    for (idx, bot_cfg) in args.bots.into_iter().enumerate() {
        let id = bot_cfg.bot_id.clone();
        if idx > 0 {
            // 错开 2s 启动，防止同服大量同时握手触发登录限流
            tokio::time::sleep(std::time::Duration::from_secs(2)).await;
        }
        if let Err(e) = manager.spawn_bot(bot_cfg).await {
            eprintln!("[rust-afk] spawn bot {id} failed: {e}");
        }
    }

    // 与 MineflayerProcessManager 对齐的就绪标记
    println!("[bot_main] READY");

    wait_shutdown_signal().await;
    println!("[rust-afk] shutting down...");
    manager.stop_all().await;
    ws_task.abort();
}
