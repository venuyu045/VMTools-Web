//! 兼容 VMTools 现有 ws_protocol.js 的 WebSocket 服务（仅绑定 127.0.0.1）。

use std::sync::Arc;
use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use serde_json::{json, Value};
use tokio::net::{TcpListener, TcpStream};
use tokio_tungstenite::{
    accept_async_with_config,
    tungstenite::{protocol::WebSocketConfig, Message},
};

use crate::bot::BotCmd;
use crate::config::BotConfig;
use crate::features::CombatConfig;
use crate::swarm::{read_self_rss_mb, SwarmManager};

// 对齐 Python/Node 侧对大 JSON（printer_load_job/3D 投影）的承载能力，避免 256KB 单帧直接断链
const MAX_WS_MESSAGE_BYTES: usize = 16 * 1024 * 1024;
const MAX_WS_FRAME_BYTES: usize = 16 * 1024 * 1024;
/// 单条 WebSocket 连接允许的最大并发在途请求数（支持 Servux 16~64 并发流水线且防洪泛）。
const MAX_INFLIGHT_WS_REQS: usize = 64;

pub async fn run_ws_server(port: u16, manager: Arc<SwarmManager>) -> Result<(), String> {
    let addr = format!("127.0.0.1:{port}");
    let listener = TcpListener::bind(&addr)
        .await
        .map_err(|e| format!("绑定 WS {addr} 失败: {e}"))?;
    println!("[ws] WebSocket server listening on {addr}");

    loop {
        match listener.accept().await {
            Ok((stream, _)) => {
                let mgr = manager.clone();
                tokio::spawn(async move {
                    handle_conn(stream, mgr).await;
                });
            }
            Err(e) => {
                // 避免瞬时 accept 错误（如 EMFILE）直接杀掉整个守护进程
                eprintln!("[ws] accept error: {e}");
                tokio::time::sleep(Duration::from_millis(50)).await;
            }
        }
    }
}

async fn handle_conn(stream: TcpStream, manager: Arc<SwarmManager>) {
    let mut cfg = WebSocketConfig::default();
    cfg.max_message_size = Some(MAX_WS_MESSAGE_BYTES);
    cfg.max_frame_size = Some(MAX_WS_FRAME_BYTES);
    let ws = match accept_async_with_config(stream, Some(cfg)).await {
        Ok(w) => w,
        Err(_) => return,
    };
    let (mut sink, mut rx) = ws.split();
    let mut event_rx = manager.ws_tx.subscribe();
    let (resp_tx, mut resp_rx) = tokio::sync::mpsc::channel::<String>(MAX_INFLIGHT_WS_REQS * 2);
    let inflight = Arc::new(tokio::sync::Semaphore::new(MAX_INFLIGHT_WS_REQS));

    loop {
        tokio::select! {
            ev = event_rx.recv() => {
                match ev {
                    Ok(text) => {
                        if sink.send(Message::Text(text)).await.is_err() {
                            break;
                        }
                    }
                    Err(tokio::sync::broadcast::error::RecvError::Lagged(skipped)) => {
                        eprintln!("[ws] slow client dropped {skipped} events");
                        continue;
                    }
                    Err(_) => break,
                }
            }
            resp = resp_rx.recv() => {
                match resp {
                    Some(text) => {
                        if sink.send(Message::Text(text)).await.is_err() {
                            break;
                        }
                    }
                    None => break,
                }
            }
            incoming = rx.next() => {
                let msg = match incoming {
                    Some(Ok(m)) => m,
                    _ => break,
                };
                match msg {
                    Message::Text(text) => {
                        if let Ok(req) = serde_json::from_str::<Value>(&text) {
                            if req.get("type").and_then(Value::as_str) == Some("request") {
                                let mgr = manager.clone();
                                let tx = resp_tx.clone();
                                let sem = inflight.clone();
                                tokio::spawn(async move {
                                    let resp = match sem.try_acquire_owned() {
                                        Ok(_permit) => handle_request(&mgr, &req).await,
                                        Err(_) => {
                                            let req_id = req.get("request_id").cloned().unwrap_or_else(|| json!(""));
                                            json!({
                                                "type": "response",
                                                "request_id": req_id,
                                                "success": false,
                                                "error": "ws concurrent request limit reached",
                                            })
                                        }
                                    };
                                    let _ = tx.send(resp.to_string()).await;
                                });
                            }
                        }
                    }
                    Message::Close(frame) => {
                        let _ = sink.send(Message::Close(frame)).await;
                        break;
                    }
                    _ => {}
                }
            }
        }
    }
}

async fn send_cmd(tx: &tokio::sync::mpsc::Sender<BotCmd>, cmd: BotCmd) -> Result<(), &'static str> {
    tokio::time::timeout(Duration::from_secs(2), tx.send(cmd))
        .await
        .map_err(|_| "bot command queue full")?
        .map_err(|_| "bot is no longer running")
}

async fn handle_request(manager: &Arc<SwarmManager>, req: &Value) -> Value {
    let req_id = req.get("request_id").cloned().unwrap_or_else(|| json!(""));
    let method = req.get("method").and_then(Value::as_str).unwrap_or("");
    let params = req.get("params").cloned().unwrap_or_else(|| json!({}));
    let target_bot_id = params.get("bot_id").and_then(Value::as_str);

    let ok = |result: Value| json!({ "type": "response", "request_id": req_id, "success": true, "result": result });
    let err = |msg: &str| json!({ "type": "response", "request_id": req_id, "success": false, "error": msg });

    match method {
        "send_chat" => {
            let text = params.get("message").and_then(Value::as_str).unwrap_or("");
            if text.trim().is_empty() {
                return err("message 不能为空");
            }
            match manager.get_default_or_by_id(target_bot_id).await {
                Some(h) => match send_cmd(&h.cmd_tx, BotCmd::SendChat(text.to_string())).await {
                    Ok(()) => ok(json!({ "success": true })),
                    Err(e) => err(e),
                },
                None => err("bot not found"),
            }
        }
        "run_command" => {
            let cmd = params.get("command").and_then(Value::as_str).unwrap_or("");
            if cmd.trim().is_empty() {
                return err("command 不能为空");
            }
            match manager.get_default_or_by_id(target_bot_id).await {
                Some(h) => match send_cmd(&h.cmd_tx, BotCmd::RunCommand(cmd.to_string())).await {
                    Ok(()) => ok(json!({ "success": true, "command": cmd })),
                    Err(e) => err(e),
                },
                None => err("bot not found"),
            }
        }
        "get_status" | "get_position" => match manager.get_default_or_by_id(target_bot_id).await {
            Some(h) => {
                let snap = h.status.read().await.clone();
                ok(serde_json::to_value(snap).unwrap_or_else(|_| json!({})))
            }
            None => err("bot not found"),
        },
        "get_memory" => {
            let bots = manager.list_snapshots().await;
            ok(json!({
                "rss_mb": read_self_rss_mb(),
                "bot_count": bots.len(),
                "online_count": bots.iter().filter(|b| b.logged_in).count(),
            }))
        }
        "swarm_list" => {
            let bots = manager.list_snapshots().await;
            ok(json!({ "bots": bots, "rss_mb": read_self_rss_mb() }))
        }
        "swarm_add" => match serde_json::from_value::<BotConfig>(params) {
            Ok(cfg) => {
                let id = cfg.bot_id.clone();
                match manager.spawn_bot(cfg).await {
                    Ok(()) => ok(json!({ "bot_id": id, "status": "starting" })),
                    Err(e) => err(&e),
                }
            }
            Err(e) => err(&format!("invalid BotConfig: {e}")),
        },
        "swarm_remove" => {
            let id = target_bot_id.unwrap_or("").trim();
            if id.is_empty() {
                return err("bot_id 必填");
            }
            let removed = manager.remove_bot(id).await;
            ok(json!({ "bot_id": id, "removed": removed }))
        }
        "attack_entity" => {
            let Some(eid_i64) = params.get("entity_id").and_then(Value::as_i64) else {
                return err("entity_id 必填");
            };
            if eid_i64 < 0 || eid_i64 > i32::MAX as i64 {
                return err("entity_id 超出有效范围");
            }
            let eid = eid_i64 as i32;
            match manager.get_default_or_by_id(target_bot_id).await {
                Some(h) => match send_cmd(&h.cmd_tx, BotCmd::AttackEntity(eid)).await {
                    Ok(()) => ok(json!({ "success": true, "entity_id": eid })),
                    Err(e) => err(e),
                },
                None => err("bot not found"),
            }
        }
        "combat_start" | "set_combat_mode" => {
            let mode = params
                .get("mode")
                .and_then(Value::as_str)
                .unwrap_or("nearest")
                .to_lowercase();
            if !CombatConfig::is_valid_mode(&mode) {
                return err("无效 mode（仅允许 off / nearest / whitelist / all）");
            }
            let range = params.get("range").and_then(Value::as_f64);
            let interval_ms = params.get("interval_ms").and_then(Value::as_u64);
            let targets = params.get("targets").and_then(Value::as_array).map(|arr| {
                arr.iter()
                    .filter_map(Value::as_str)
                    .map(|s| s.to_string())
                    .collect()
            });
            match manager.get_default_or_by_id(target_bot_id).await {
                Some(h) => match send_cmd(
                    &h.cmd_tx,
                    BotCmd::SetCombat {
                        mode: mode.clone(),
                        range,
                        interval_ms,
                        targets,
                    },
                )
                .await
                {
                    Ok(()) => ok(json!({ "success": true, "mode": mode })),
                    Err(e) => err(e),
                },
                None => err("bot not found"),
            }
        }
        "combat_stop" => match manager.get_default_or_by_id(target_bot_id).await {
            Some(h) => match send_cmd(&h.cmd_tx, BotCmd::StopCombat).await {
                Ok(()) => ok(json!({ "success": true, "mode": "off" })),
                Err(e) => err(e),
            },
            None => err("bot not found"),
        },
        "combat_status" => match manager.get_default_or_by_id(target_bot_id).await {
            Some(h) => {
                let (tx, rx) = tokio::sync::oneshot::channel();
                if let Err(e) = send_cmd(&h.cmd_tx, BotCmd::GetCombat(tx)).await {
                    return err(e);
                }
                match tokio::time::timeout(Duration::from_secs(3), rx).await {
                    Ok(Ok(v)) => ok(v),
                    Ok(Err(_)) => err("bot disconnected or reconnecting"),
                    Err(_) => err("timeout"),
                }
            }
            None => err("bot not found"),
        },
        "get_nearby_entities" => {
            let raw_range = params.get("range").and_then(Value::as_f64).unwrap_or(16.0);
            let range = if raw_range.is_finite() {
                raw_range.clamp(0.5, 128.0)
            } else {
                16.0
            };
            match manager.get_default_or_by_id(target_bot_id).await {
                Some(h) => {
                    let (tx, rx) = tokio::sync::oneshot::channel();
                    if let Err(e) = send_cmd(&h.cmd_tx, BotCmd::GetNearbyEntities { range, reply: tx }).await {
                        return err(e);
                    }
                    match tokio::time::timeout(Duration::from_secs(3), rx).await {
                        Ok(Ok(v)) => ok(json!({ "entities": v })),
                        _ => err("timeout"),
                    }
                }
                None => err("bot not found"),
            }
        }
        "get_inventory" => match manager.get_default_or_by_id(target_bot_id).await {
            Some(h) => {
                let (tx, rx) = tokio::sync::oneshot::channel();
                if let Err(e) = send_cmd(&h.cmd_tx, BotCmd::GetInventory(tx)).await {
                    return err(e);
                }
                match tokio::time::timeout(Duration::from_secs(3), rx).await {
                    Ok(Ok(v)) => ok(v),
                    Ok(Err(_)) => err("bot disconnected or reconnecting"),
                    Err(_) => err("timeout"),
                }
            }
            None => err("bot not found"),
        },
        "select_hotbar_slot" => {
            let Some(slot_u64) = params.get("slot").and_then(Value::as_u64) else {
                return err("slot 必填 (0..=8)");
            };
            if slot_u64 > 8 {
                return err("slot 必须在 0..=8 之间");
            }
            let slot = slot_u64 as u8;
            match manager.get_default_or_by_id(target_bot_id).await {
                Some(h) => match send_cmd(&h.cmd_tx, BotCmd::SelectHotbar(slot)).await {
                    Ok(()) => ok(json!({ "success": true, "slot": slot })),
                    Err(e) => err(e),
                },
                None => err("bot not found"),
            }
        }
        "drop_held_item" => {
            let all = params.get("all").and_then(Value::as_bool).unwrap_or(true);
            match manager.get_default_or_by_id(target_bot_id).await {
                Some(h) => match send_cmd(&h.cmd_tx, BotCmd::DropHeld { all }).await {
                    Ok(()) => ok(json!({ "success": true, "all": all })),
                    Err(e) => err(e),
                },
                None => err("bot not found"),
            }
        }
        "swap_hands" => match manager.get_default_or_by_id(target_bot_id).await {
            Some(h) => match send_cmd(&h.cmd_tx, BotCmd::SwapHands).await {
                Ok(()) => ok(json!({ "success": true })),
                Err(e) => err(e),
            },
            None => err("bot not found"),
        },
        "click_slot" => {
            let window_id_i = params.get("window_id").and_then(Value::as_i64).unwrap_or(0);
            let slot_i = params.get("slot").and_then(Value::as_i64).unwrap_or(0);
            let button_i = params.get("button").and_then(Value::as_i64).unwrap_or(0);
            let mode_i = params.get("mode").and_then(Value::as_i64).unwrap_or(0);
            if !(0..=127).contains(&window_id_i)
                || !(-999..=255).contains(&slot_i)
                || !(-1..=40).contains(&button_i)
                || !(0..=6).contains(&mode_i)
            {
                return err("click_slot 参数超出有效范围");
            }
            match manager.get_default_or_by_id(target_bot_id).await {
                Some(h) => match send_cmd(
                    &h.cmd_tx,
                    BotCmd::ClickSlot {
                        window_id: window_id_i as i32,
                        slot: slot_i as i16,
                        button: button_i as i8,
                        mode: mode_i as i32,
                    },
                )
                .await
                {
                    Ok(()) => ok(json!({ "success": true })),
                    Err(e) => err(e),
                },
                None => err("bot not found"),
            }
        }
        "close_window" => {
            let window_id_i = params.get("window_id").and_then(Value::as_i64).unwrap_or(0);
            if !(0..=127).contains(&window_id_i) {
                return err("window_id 超出有效范围");
            }
            match manager.get_default_or_by_id(target_bot_id).await {
                Some(h) => match send_cmd(&h.cmd_tx, BotCmd::CloseWindow(window_id_i as i32)).await {
                    Ok(()) => ok(json!({ "success": true })),
                    Err(e) => err(e),
                },
                None => err("bot not found"),
            }
        }
        "plugin_status" => match manager.get_default_or_by_id(target_bot_id).await {
            Some(h) => {
                let (tx, rx) = tokio::sync::oneshot::channel();
                if let Err(e) = send_cmd(&h.cmd_tx, BotCmd::GetPlugins(tx)).await {
                    return err(e);
                }
                match tokio::time::timeout(Duration::from_secs(3), rx).await {
                    Ok(Ok(v)) => ok(v),
                    Ok(Err(_)) => err("bot disconnected or reconnecting"),
                    Err(_) => err("timeout"),
                }
            }
            None => err("bot not found"),
        },
        "plugin_configure" => match manager.get_default_or_by_id(target_bot_id).await {
            Some(h) => match send_cmd(
                &h.cmd_tx,
                BotCmd::ConfigurePlugins {
                    auto_afk: params.get("auto_afk").and_then(Value::as_bool),
                    auto_afkfarm: params.get("auto_afkfarm").and_then(Value::as_bool),
                    auto_afk_super: params.get("auto_afk_super").and_then(Value::as_bool),
                    auto_respawn: params.get("auto_respawn").and_then(Value::as_bool),
                    afk_delay_ms: params.get("afk_delay_ms").and_then(Value::as_u64),
                    confirm_delay_ms: params.get("confirm_delay_ms").and_then(Value::as_u64),
                    apply_now: params.get("apply_now").and_then(Value::as_bool).unwrap_or(false),
                },
            )
            .await
            {
                Ok(()) => ok(json!({ "success": true })),
                Err(e) => err(e),
            },
            None => err("bot not found"),
        },
        "preview_container_at" => {
            let (Some(x), Some(y), Some(z)) = (
                params.get("x").and_then(Value::as_i64).map(|v| v as i32),
                params.get("y").and_then(Value::as_i64).map(|v| v as i32),
                params.get("z").and_then(Value::as_i64).map(|v| v as i32),
            ) else {
                return err("preview_container_at 需要合法的 x/y/z 坐标");
            };
            let timeout_ms = params
                .get("timeout_ms")
                .and_then(Value::as_u64)
                .unwrap_or(5000)
                .clamp(300, 20_000);
            match manager.get_default_or_by_id(target_bot_id).await {
                Some(h) => {
                    let (tx, rx) = tokio::sync::oneshot::channel();
                    if let Err(e) = send_cmd(
                        &h.cmd_tx,
                        BotCmd::PreviewContainerAt {
                            x,
                            y,
                            z,
                            timeout_ms,
                            reply: tx,
                        },
                    )
                    .await
                    {
                        return err(e);
                    }
                    // 外层等待略高于内层 timeout_ms，防止内层超时结果还没返回就被外层覆盖
                    match tokio::time::timeout(Duration::from_millis(timeout_ms + 2000), rx).await {
                        Ok(Ok(Ok(v))) => ok(v),
                        Ok(Ok(Err(e))) => err(&e),
                        Ok(Err(_)) => err("bot disconnected or reconnecting"),
                        Err(_) => err("timeout"),
                    }
                }
                None => err("bot not found"),
            }
        }
        other => match manager.get_default_or_by_id(target_bot_id).await {
            Some(h) => {
                let (tx, rx) = tokio::sync::oneshot::channel();
                if let Err(e) = send_cmd(
                    &h.cmd_tx,
                    BotCmd::GenericRpc {
                        method: other.to_string(),
                        params: params.clone(),
                        reply: tx,
                    },
                )
                .await
                {
                    return err(e);
                }
                match tokio::time::timeout(Duration::from_secs(15), rx).await {
                    Ok(Ok(Ok(v))) => ok(v),
                    Ok(Ok(Err(e))) => err(&e),
                    // 会话断开/被踢出时 oneshot Sender 会被 drop，必须与真实超时区分，避免误导排查
                    Ok(Err(_)) => err("bot disconnected or reconnecting"),
                    Err(_) => err("timeout"),
                }
            }
            None => err("bot not found"),
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::sync::broadcast;

    #[tokio::test]
    async fn test_ws_handle_request_validation() {
        let (tx, _) = broadcast::channel(8);
        let mgr = Arc::new(SwarmManager::new(tx, true, 3));

        let r1 = handle_request(
            &mgr,
            &json!({"type":"request","request_id":"1","method":"set_combat_mode","params":{"mode":"bogus"}}),
        )
        .await;
        assert_eq!(r1["success"], false);

        let r2 = handle_request(
            &mgr,
            &json!({"type":"request","request_id":"2","method":"select_hotbar_slot","params":{"slot":99}}),
        )
        .await;
        assert_eq!(r2["success"], false);

        let r3 = handle_request(
            &mgr,
            &json!({"type":"request","request_id":"3","method":"send_chat","params":{"message":"   "}}),
        )
        .await;
        assert_eq!(r3["success"], false);

        let r4 = handle_request(
            &mgr,
            &json!({"type":"request","request_id":"4","method":"swarm_remove","params":{"bot_id":""}}),
        )
        .await;
        assert_eq!(r4["success"], false);

        let r5 = handle_request(
            &mgr,
            &json!({"type":"request","request_id":"5","method":"get_memory","params":{}}),
        )
        .await;
        assert_eq!(r5["success"], true);
    }

    #[tokio::test]
    async fn test_ws_distinguishes_disconnect_from_timeout() {
        let (tx, _) = broadcast::channel(8);
        let mgr = Arc::new(SwarmManager::new(tx, true, 3));
        let (cmd_tx, mut cmd_rx) = tokio::sync::mpsc::channel(4);
        let status = Arc::new(tokio::sync::RwLock::new(crate::bot::BotStatusSnapshot {
            bot_id: "test-bot".to_string(),
            connected: true,
            logged_in: true,
            username: "tester".to_string(),
            position: crate::bot::Position::default(),
            yaw: 0.0,
            pitch: 0.0,
            health: 20.0,
            food: 20,
            dimension: "minecraft:overworld".to_string(),
            game_mode: "survival".to_string(),
            ping: 10,
            region_label: "unknown".to_string(),
            action: "afk".to_string(),
            combat_mode: "off".to_string(),
            entity_count: 0,
            inventory: Vec::new(),
        }));
        mgr.insert_handle_for_test(crate::bot::BotHandle {
            bot_id: "test-bot".to_string(),
            instance_id: 1,
            cmd_tx,
            status,
        })
        .await;

        // 模拟 bot 会话断开导致 oneshot Sender 被直接 drop
        let dropper = tokio::spawn(async move {
            if let Some(BotCmd::GenericRpc { reply, .. }) = cmd_rx.recv().await {
                drop(reply);
            }
        });

        let resp = handle_request(
            &mgr,
            &json!({"type":"request","request_id":"9","method":"scan_nearby_blocks","params":{"bot_id":"test-bot"}}),
        )
        .await;
        dropper.await.unwrap();
        assert_eq!(resp["success"], false);
        assert_eq!(resp["error"], "bot disconnected or reconnecting");
    }

    #[tokio::test]
    async fn test_ws_preview_container_at_concurrent_multiplex() {
        let (tx, _) = broadcast::channel(8);
        let mgr = Arc::new(SwarmManager::new(tx, true, 3));
        let (cmd_tx, mut cmd_rx) = tokio::sync::mpsc::channel(32);
        let status = Arc::new(tokio::sync::RwLock::new(crate::bot::BotStatusSnapshot {
            bot_id: "mux-bot".to_string(),
            connected: true,
            logged_in: true,
            username: "mux".to_string(),
            position: crate::bot::Position::default(),
            yaw: 0.0,
            pitch: 0.0,
            health: 20.0,
            food: 20,
            dimension: "minecraft:overworld".to_string(),
            game_mode: "survival".to_string(),
            ping: 10,
            region_label: "unknown".to_string(),
            action: "afk".to_string(),
            combat_mode: "off".to_string(),
            entity_count: 0,
            inventory: Vec::new(),
        }));
        mgr.insert_handle_for_test(crate::bot::BotHandle {
            bot_id: "mux-bot".to_string(),
            instance_id: 2,
            cmd_tx,
            status,
        })
        .await;

        // 模拟收集 8 个并发请求后逆序回包，验证真正异步多路复用且无串行阻塞
        let responder = tokio::spawn(async move {
            let mut batch = Vec::new();
            for _ in 0..8 {
                match tokio::time::timeout(Duration::from_secs(2), cmd_rx.recv()).await {
                    Ok(Some(BotCmd::PreviewContainerAt { x, y, z, reply, .. })) => {
                        batch.push((x, y, z, reply));
                    }
                    other => panic!("unexpected cmd: {:?}", other.is_ok()),
                }
            }
            for (x, y, z, reply) in batch.into_iter().rev() {
                let _ = reply.send(Ok(json!({ "success": true, "source": "servux", "x": x, "y": y, "z": z, "count": x, "items": [] })));
            }
        });

        let mut futs = Vec::new();
        for i in 0..8i32 {
            let m = mgr.clone();
            futs.push(tokio::spawn(async move {
                let r = handle_request(
                    &m,
                    &json!({"type":"request","request_id":format!("p{i}"),"method":"preview_container_at","params":{"bot_id":"mux-bot","x":i,"y":64,"z":0,"timeout_ms":1000}}),
                )
                .await;
                (i, r)
            }));
        }

        for f in futs {
            let (i, r) = f.await.unwrap();
            assert_eq!(r["success"], true);
            assert_eq!(r["result"]["x"], i);
            assert_eq!(r["result"]["count"], i);
        }
        responder.await.unwrap();
    }
}
