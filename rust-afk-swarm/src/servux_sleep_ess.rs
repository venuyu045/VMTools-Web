//! Servux 协议通道、时间/睡眠管理与 Essentials 兼容传送垫片。
//!
//! 完整对齐：
//! - `mineflayer-bots/handlers/servux.js`（握手 / `custom_payload` 编解码 / 容器预览请求）
//! - `mineflayer-bots/handlers/sleep.js`（26.3 `packet_update_time` / 床判定 / 昼夜状态）
//! - `mineflayer-bots/handlers/ess_shim.js`（默认关闭，仅 `VMT_ESS_EMULATE=1` 时启用）

use std::borrow::Cow;
use std::collections::{HashMap, VecDeque};
use std::env;
use std::io::Read;

use flate2::read::GzDecoder;
use serde_json::{json, Value};

use crate::nbt_text::{parse_nbt_compound_auto, NbtTag};
use crate::varint::{
    read_block_pos, read_i64, read_string, read_varint, write_block_pos, write_string, write_varint,
};

pub const SERVUX_HUD_CHANNEL: &str = "servux:hud_metadata";
pub const SERVUX_BLOCK_CHANNEL: &str = "servux:block_data";
pub const SERVUX_ENTITY_CHANNEL: &str = "servux:entity_data";
pub const SERVUX_LITEMATIC_CHANNEL: &str = "servux:litematics";

/// Servux Entity Data Sync 协议常量（严格对齐 `mineflayer-bots/handlers/servux.js`）。
pub const SERVUX_PROTOCOL_VERSION: i32 = 2;
pub const TYPE_S2C_METADATA: i32 = 1;
pub const TYPE_C2S_METADATA_REQUEST: i32 = 2;
pub const TYPE_C2S_BLOCK_ENTITY_REQUEST: i32 = 3;
pub const TYPE_C2S_ENTITY_REQUEST: i32 = 4;
pub const TYPE_S2C_BLOCK_NBT_RESPONSE_SIMPLE: i32 = 5;
pub const TYPE_S2C_ENTITY_NBT_RESPONSE_SIMPLE: i32 = 6;
pub const TYPE_C2S_UNREGISTER_REPLY: i32 = 7;

/// Gzip 解压上限（8MB），防止异常压缩包撑爆挂机进程内存。
const MAX_SERVUX_NBT_BYTES: u64 = 2 * 1024 * 1024;
/// 潜影盒最大递归展开深度（对齐 config.shulker_recursion_depth = 3）。
const MAX_SHULKER_DEPTH: usize = 3;
/// 方块实体结果缓存上限（防长期扫描内存无限增长）。
const MAX_BLOCK_CACHE: usize = 512;
/// 实体 NBT 结果缓存上限。
const MAX_ENTITY_CACHE: usize = 128;

// ── 1) Servux 自定义载荷协议 ──────────────────────────────────────────────

/// 编码 `packet_custom_payload` (Play -> Server 0x16)：channel string + 原始 data。
pub fn encode_custom_payload(channel: &str, data: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(channel.len() + 5 + data.len());
    write_string(channel, &mut out);
    out.extend_from_slice(data);
    out
}

/// 解析 `packet_custom_payload` (Play -> Client 0x18)。
pub fn parse_custom_payload(payload: &[u8]) -> Result<(String, Vec<u8>), String> {
    let mut c = 0usize;
    let ch = read_string(payload, &mut c).map_err(|e| format!("channel: {e}"))?;
    Ok((ch, payload[c..].to_vec()))
}

/// 自动检测并解压 Servux 方块实体 NBT（支持明文 / Gzip `1f 8b` / 4 字节大端长度前缀 + Gzip）。
fn decompress_servux_nbt(rest: &[u8]) -> Result<Cow<'_, [u8]>, String> {
    let gzip_slice = if rest.len() >= 2 && rest[0] == 0x1f && rest[1] == 0x8b {
        Some(rest)
    } else if rest.len() >= 6 && rest[4] == 0x1f && rest[5] == 0x8b {
        Some(&rest[4..])
    } else {
        None
    };

    if let Some(gz) = gzip_slice {
        let mut decoder = GzDecoder::new(gz).take(MAX_SERVUX_NBT_BYTES + 1);
        let mut out = Vec::new();
        decoder
            .read_to_end(&mut out)
            .map_err(|e| format!("Servux gzip 解压失败: {e}"))?;
        if (out.len() as u64) > MAX_SERVUX_NBT_BYTES {
            return Err("Servux NBT 解压体积超出 8MB 上限".to_string());
        }
        Ok(Cow::Owned(out))
    } else {
        Ok(Cow::Borrowed(rest))
    }
}

/// 判断物品 ID 是否为潜影盒（需递归展开内部物品）。
pub fn is_shulker_box_item(item_id: &str) -> bool {
    let s = item_id.to_ascii_lowercase();
    s.ends_with("shulker_box") || s == "minecraft:shulker"
}

fn friendly_item_name(item_id: &str) -> &str {
    item_id.rsplit(':').next().unwrap_or(item_id)
}

/// 从物品 NBT compound 中提取嵌套方块实体数据（兼容旧格式 `tag.BlockEntityTag` 与组件化 `components["minecraft:block_entity_data"]`）。
fn find_block_entity_data(entry: &NbtTag) -> Option<&NbtTag> {
    if let Some(be) = entry.get("tag").and_then(|t| t.get("BlockEntityTag")) {
        if be.as_compound().is_some() {
            return Some(be);
        }
    }
    if let Some(be) = entry
        .get("components")
        .and_then(|c| c.get("minecraft:block_entity_data"))
    {
        if be.as_compound().is_some() {
            return Some(be);
        }
    }
    None
}

fn collect_shulker_contents(
    be_tag: &NbtTag,
    depth: usize,
    max_depth: usize,
    out: &mut Vec<Value>,
    container_slot: i64,
) {
    let target = match be_tag.get("BlockEntityTag").filter(|t| t.as_compound().is_some()) {
        Some(inner) => inner,
        None => be_tag,
    };
    let list_opt = target
        .get("Items")
        .or_else(|| target.get("Inventory"))
        .or_else(|| target.get("Container"));
    if let Some(list) = list_opt.and_then(NbtTag::as_list) {
        collect_list_items(list, depth, max_depth, out, container_slot);
    }
}

/// 展开 1.21+/26.3 潜影盒组件 `components["minecraft:container"]`：
/// `[{ slot: int, item: { id, count, components? } }, ...]`。
fn collect_container_component(
    list: &[NbtTag],
    depth: usize,
    max_depth: usize,
    out: &mut Vec<Value>,
    container_slot: i64,
) {
    for entry in list {
        let Some(item_tag) = entry.get("item") else {
            continue;
        };
        let Some(item_id) = item_tag
            .get("id")
            .or_else(|| item_tag.get("Id"))
            .and_then(NbtTag::as_str)
            .filter(|s| !s.is_empty())
        else {
            continue;
        };
        let count = item_tag
            .get("count")
            .or_else(|| item_tag.get("Count"))
            .and_then(NbtTag::as_i64)
            .unwrap_or(1);
        let slot = if container_slot >= 0 {
            container_slot
        } else {
            entry
                .get("slot")
                .or_else(|| entry.get("Slot"))
                .and_then(NbtTag::as_i64)
                .unwrap_or(-1)
        };
        out.push(json!({
            "item_id": item_id,
            "display_name": friendly_item_name(item_id),
            "count": count,
            "slot": slot,
        }));
        if is_shulker_box_item(item_id) && depth < max_depth {
            if let Some(be) = find_block_entity_data(item_tag) {
                collect_shulker_contents(be, depth + 1, max_depth, out, slot);
            }
            if let Some(inner_cc) = item_tag
                .get("components")
                .and_then(|c| c.get("minecraft:container"))
                .and_then(NbtTag::as_list)
            {
                collect_container_component(inner_cc, depth + 1, max_depth, out, slot);
            }
        }
    }
}

fn collect_shulker_from_entry(
    entry: &NbtTag,
    depth: usize,
    max_depth: usize,
    out: &mut Vec<Value>,
    container_slot: i64,
) {
    if let Some(cc) = entry
        .get("components")
        .and_then(|c| c.get("minecraft:container"))
        .and_then(NbtTag::as_list)
    {
        collect_container_component(cc, depth, max_depth, out, container_slot);
        return;
    }
    if let Some(be) = find_block_entity_data(entry) {
        collect_shulker_contents(be, depth + 1, max_depth, out, container_slot);
    }
}

fn collect_list_items(
    list: &[NbtTag],
    depth: usize,
    max_depth: usize,
    out: &mut Vec<Value>,
    container_slot: i64,
) {
    for entry in list {
        let Some(item_id) = entry
            .get("id")
            .or_else(|| entry.get("Id"))
            .and_then(NbtTag::as_str)
            .filter(|s| !s.is_empty())
        else {
            continue;
        };
        let count = entry
            .get("count")
            .or_else(|| entry.get("Count"))
            .and_then(NbtTag::as_i64)
            .unwrap_or(1);
        let raw_slot = entry
            .get("Slot")
            .or_else(|| entry.get("slot"))
            .and_then(NbtTag::as_i64)
            .unwrap_or(-1);
        let effective_slot = if container_slot >= 0 {
            container_slot
        } else {
            raw_slot
        };
        out.push(json!({
            "item_id": item_id,
            "display_name": friendly_item_name(item_id),
            "count": count,
            "slot": effective_slot,
        }));
        if is_shulker_box_item(item_id) && depth < max_depth {
            // 展开内部物品统一标记为外层潜影盒所在容器槽位，防止多盒 slot 0-26 覆盖混淆
            collect_shulker_from_entry(entry, depth + 1, max_depth, out, raw_slot);
        }
    }
}

/// 从 Servux 方块实体 NBT 中提取容器物品列表（含潜影盒递归展开，严格对齐 `servux.js::extractItems`）。
pub fn extract_items_from_nbt(root: &NbtTag, max_depth: usize) -> Vec<Value> {
    let mut items = Vec::new();
    let list_opt = root
        .get("Items")
        .or_else(|| root.get("Inventory"))
        .or_else(|| root.get("Container"));
    if let Some(list) = list_opt.and_then(NbtTag::as_list) {
        collect_list_items(list, 0, max_depth, &mut items, -1);
    }
    items
}

#[derive(Default)]
pub struct ServuxState {
    pub handshake_ok: bool,
    pub handshake_mismatch: bool,
    pub handshake_failed: bool,
    pub protocol_version: Option<i32>,
    pub server_version: Option<String>,
    pub last_channel: Option<String>,
    pub last_payload_len: usize,
    pub hud_packets: u64,
    pub block_packets: u64,
    pub entity_packets: u64,
    pub last_block_preview: Option<Value>,
    pub last_error: Option<String>,
    pub block_results: HashMap<(i32, i32, i32), Result<Vec<Value>, String>>,
    block_order: VecDeque<(i32, i32, i32)>,
    pub entity_results: HashMap<i32, Result<Value, String>>,
    entity_order: VecDeque<i32>,
}

impl ServuxState {
    /// 构造 Servux v2 握手请求（`servux:entity_data`）：
    /// `varint(2) + 匿名NBT{ version: TAG_Int(2) }`（逐字节对齐 `servux.js`）。
    pub fn build_handshake_packet(&self) -> Vec<u8> {
        let mut data = Vec::with_capacity(20);
        write_varint(TYPE_C2S_METADATA_REQUEST, &mut data);
        // TAG_Compound(0x0a) TAG_Int(0x03) len(7) "version" INT32(2) TAG_End(0x00)
        data.extend_from_slice(&[0x0a, 0x03, 0x00, 0x07]);
        data.extend_from_slice(b"version");
        data.extend_from_slice(&SERVUX_PROTOCOL_VERSION.to_be_bytes());
        data.push(0x00);
        encode_custom_payload(SERVUX_ENTITY_CHANNEL, &data)
    }

    /// 构造 Servux 版本不匹配时的注销回包（`varint(7) + 空匿名NBT{}`）。
    pub fn build_unregister_packet(&self) -> Vec<u8> {
        let mut data = Vec::with_capacity(4);
        write_varint(TYPE_C2S_UNREGISTER_REPLY, &mut data);
        data.extend_from_slice(&[0x0a, 0x00]);
        encode_custom_payload(SERVUX_ENTITY_CHANNEL, &data)
    }

    /// 构造 Servux v2 指定坐标方块实体请求（`servux:entity_data`）：
    /// `varint(3) + BlockPos(i64 BE)`（新版 v2 不带 transactionId）。
    pub fn build_block_entity_request(&self, x: i32, y: i32, z: i32) -> Vec<u8> {
        let mut data = Vec::with_capacity(12);
        write_varint(TYPE_C2S_BLOCK_ENTITY_REQUEST, &mut data);
        write_block_pos(x, y, z, &mut data);
        encode_custom_payload(SERVUX_ENTITY_CHANNEL, &data)
    }

    /// 构造 Servux v2 指定实体 NBT 请求（`servux:entity_data`）：
    /// `varint(4) + varint(entity_id)`。
    pub fn build_entity_request(&self, entity_id: i32) -> Vec<u8> {
        let mut data = Vec::with_capacity(8);
        write_varint(TYPE_C2S_ENTITY_REQUEST, &mut data);
        write_varint(entity_id, &mut data);
        encode_custom_payload(SERVUX_ENTITY_CHANNEL, &data)
    }

    pub fn clear_entity_result(&mut self, entity_id: i32) {
        self.entity_results.remove(&entity_id);
        self.entity_order.retain(|id| *id != entity_id);
    }

    pub fn has_entity_result(&self, entity_id: i32) -> bool {
        self.entity_results.contains_key(&entity_id)
    }

    pub fn take_entity_result(&mut self, entity_id: i32) -> Option<Result<Value, String>> {
        let res = self.entity_results.remove(&entity_id);
        if res.is_some() {
            self.entity_order.retain(|id| *id != entity_id);
        }
        res
    }

    fn record_entity_result(&mut self, entity_id: i32, res: Result<Value, String>) {
        if !self.entity_results.contains_key(&entity_id) {
            if self.entity_results.len() >= MAX_ENTITY_CACHE {
                while let Some(oldest) = self.entity_order.pop_front() {
                    if self.entity_results.remove(&oldest).is_some() {
                        break;
                    }
                }
            }
            self.entity_order.push_back(entity_id);
        }
        self.entity_results.insert(entity_id, res);
    }

    pub fn clear_block_result(&mut self, pos: (i32, i32, i32)) {
        self.block_results.remove(&pos);
        self.block_order.retain(|p| *p != pos);
    }

    pub fn has_block_result(&self, pos: (i32, i32, i32)) -> bool {
        self.block_results.contains_key(&pos)
    }

    pub fn take_block_result(&mut self, pos: (i32, i32, i32)) -> Option<Result<Vec<Value>, String>> {
        let res = self.block_results.remove(&pos);
        if res.is_some() {
            self.block_order.retain(|p| *p != pos);
        }
        res
    }

    fn record_block_result(&mut self, pos: (i32, i32, i32), res: Result<Vec<Value>, String>) {
        if !self.block_results.contains_key(&pos) {
            if self.block_results.len() >= MAX_BLOCK_CACHE {
                while let Some(oldest) = self.block_order.pop_front() {
                    if self.block_results.remove(&oldest).is_some() {
                        break;
                    }
                }
            }
            self.block_order.push_back(pos);
        }
        self.block_results.insert(pos, res);
    }

    /// 处理服务端下发的 `custom_payload`；仅对 `servux:entity_data` 按 Servux v2 协议解包。
    pub fn on_payload(&mut self, payload: &[u8]) -> Option<String> {
        self.on_payload_with_block_pos(payload).0
    }

    /// 处理 `custom_payload`，并在收到方块实体 NBT 回包时额外返回其 `(x, y, z)` 坐标，
    /// 供主事件循环做非阻塞异步多路复用派发（零轮询、微秒级响应）。
    pub fn on_payload_with_block_pos(
        &mut self,
        payload: &[u8],
    ) -> (Option<String>, Option<(i32, i32, i32)>) {
        let Ok((channel, data)) = parse_custom_payload(payload) else {
            return (None, None);
        };
        if !channel.starts_with("servux:") {
            return (None, None);
        }
        self.last_channel = Some(channel.clone());
        self.last_payload_len = data.len();

        if channel == SERVUX_HUD_CHANNEL {
            self.hud_packets += 1;
            return (Some(channel), None);
        }
        if channel == SERVUX_BLOCK_CHANNEL {
            self.block_packets += 1;
            return (Some(channel), None);
        }
        if channel != SERVUX_ENTITY_CHANNEL {
            return (Some(channel), None);
        }

        self.entity_packets += 1;
        if data.is_empty() {
            return (Some(channel), None);
        }
        let mut c = 0usize;
        let Ok(pkt_type) = read_varint(&data, &mut c) else {
            return (Some(channel), None);
        };
        let rest = &data[c..];
        let mut updated_block: Option<(i32, i32, i32)> = None;

        match pkt_type {
            TYPE_S2C_METADATA => match parse_nbt_compound_auto(rest) {
                Ok(nbt) => {
                    let version = nbt.get("version").and_then(NbtTag::as_i64).map(|v| v as i32);
                    let servux_name = nbt.get("servux").and_then(NbtTag::as_str);
                    // 同时兼容 Servux v1 与 v2（帧结构一致）
                    if matches!(version, Some(1) | Some(SERVUX_PROTOCOL_VERSION))
                        && servux_name.map(|s| s.starts_with("servux-")).unwrap_or(false)
                    {
                        self.handshake_ok = true;
                        self.handshake_mismatch = false;
                        self.handshake_failed = false;
                        self.protocol_version = version;
                        self.server_version = servux_name.map(String::from);
                        self.last_error = None;
                    } else {
                        self.handshake_mismatch = true;
                        self.handshake_failed = true;
                        self.protocol_version = version;
                        self.server_version = servux_name.map(String::from);
                        self.last_error = Some(format!(
                            "Servux handshake mismatch: version={version:?} servux={servux_name:?}"
                        ));
                    }
                }
                Err(e) => {
                    self.last_error = Some(format!("Servux metadata NBT parse failed: {e}"));
                }
            },
            TYPE_S2C_BLOCK_NBT_RESPONSE_SIMPLE => {
                let mut pc = 0usize;
                let Ok((x, y, z)) = read_block_pos(rest, &mut pc) else {
                    self.last_error = Some("Servux block response BlockPos EOF".to_string());
                    return (Some(channel), None);
                };
                self.block_packets += 1;
                let nbt_raw = &rest[pc..];
                let decoded = decompress_servux_nbt(nbt_raw).and_then(|bytes| {
                    let tag = parse_nbt_compound_auto(&bytes)
                        .map_err(|e| format!("Servux NBT parse failed: {e}"))?;
                    Ok(extract_items_from_nbt(&tag, MAX_SHULKER_DEPTH))
                });
                match &decoded {
                    Ok(items) => {
                        self.last_error = None;
                        self.last_block_preview = Some(json!({
                            "x": x,
                            "y": y,
                            "z": z,
                            "count": items.len(),
                            "received": true,
                        }));
                    }
                    Err(e) => {
                        self.last_error = Some(e.clone());
                    }
                }
                self.record_block_result((x, y, z), decoded);
                updated_block = Some((x, y, z));
            }
            TYPE_S2C_ENTITY_NBT_RESPONSE_SIMPLE => {
                let mut ec = 0usize;
                let Ok(entity_id) = read_varint(rest, &mut ec) else {
                    self.last_error = Some("Servux entity response entityId EOF".to_string());
                    return (Some(channel), None);
                };
                let nbt_raw = &rest[ec..];
                let decoded = decompress_servux_nbt(nbt_raw).and_then(|bytes| {
                    let tag = parse_nbt_compound_auto(&bytes)
                        .map_err(|e| format!("Servux entity NBT parse failed: {e}"))?;
                    let items = extract_items_from_nbt(&tag, MAX_SHULKER_DEPTH);
                    Ok(json!({
                        "entity_id": entity_id,
                        "nbt": tag.to_json(),
                        "items": items,
                    }))
                });
                if let Err(e) = &decoded {
                    self.last_error = Some(e.clone());
                }
                self.record_entity_result(entity_id, decoded);
            }
            _ => {}
        }
        (Some(channel), updated_block)
    }

    pub fn status_json(&self) -> Value {
        json!({
            "handshake_ok": self.handshake_ok,
            "handshake_mismatch": self.handshake_mismatch,
            "protocol_version": self.protocol_version,
            "version": self.server_version,
            "channel": SERVUX_ENTITY_CHANNEL,
            "last_channel": self.last_channel,
            "last_payload_len": self.last_payload_len,
            "hud_packets": self.hud_packets,
            "block_packets": self.block_packets,
            "entity_packets": self.entity_packets,
            "last_block_preview": self.last_block_preview,
            "last_error": self.last_error,
        })
    }
}

// ── 2) 时间与睡眠状态（严格对齐 MC 26.3 `packet_update_time`） ───────────

#[derive(Debug, Clone, Default)]
pub struct TimeState {
    pub world_age: i64,
    pub total_ticks: i64,
    pub time_of_day: i64,
    pub is_night: bool,
    pub is_raining: bool,
    pub is_thunder: bool,
    pub sleeping: bool,
}

impl TimeState {
    /// 解析 MC 26.3 `packet_update_time` (0x73)：
    /// `age: i64`, `clockUpdates: Array<{ id: varint, totalTicks: varlong, partialTick: f32, rate: f32 }>`。
    pub fn on_update_time(&mut self, payload: &[u8]) {
        let mut c = 0usize;
        let Ok(age) = read_i64(payload, &mut c) else { return };
        self.world_age = age;
        let Ok(cnt) = read_varint(payload, &mut c) else { return };
        if cnt <= 0 {
            return;
        }
        // 读取第一个时钟条目（id=0 通常为主世界时钟）
        if read_varint(payload, &mut c).is_ok() {
            if let Ok(total_ticks) = read_varlong(payload, &mut c) {
                self.total_ticks = total_ticks;
                let tod = total_ticks.rem_euclid(24000);
                self.time_of_day = tod;
                self.is_night = (12542..=23460).contains(&tod);
            }
        }
    }

    pub fn on_game_state_change(&mut self, reason: i8, val: f32) {
        match reason {
            1 => self.is_raining = true,
            2 => self.is_raining = false,
            7 => self.is_raining = val > 0.01,
            8 => self.is_thunder = val > 0.01,
            _ => {}
        }
    }

    pub fn can_sleep(&self) -> bool {
        self.is_night || (self.is_raining && self.is_thunder)
    }

    pub fn status_json_with_pos(&self, dimension: &str, pos: Option<(f64, f64, f64)>) -> Value {
        let is_day = self.time_of_day < 13000;
        let day = if self.total_ticks >= 0 {
            Some(self.total_ticks / 24000)
        } else {
            None
        };
        let pos_json = pos.map(|(x, y, z)| {
            json!({
                "x": (x * 100.0).round() / 100.0,
                "y": (y * 100.0).round() / 100.0,
                "z": (z * 100.0).round() / 100.0,
            })
        });
        json!({
            "success": true,
            "world_age": self.world_age,
            "total_ticks": self.total_ticks,
            "time_of_day": self.time_of_day,
            "day": day,
            "is_day": is_day,
            "is_night": self.is_night,
            "do_daylight_cycle": Value::Null,
            "is_raining": self.is_raining,
            "thunder_state": if self.is_thunder { 1.0 } else { 0.0 },
            "is_thunder": self.is_thunder,
            "can_sleep": self.can_sleep(),
            "sleeping": self.sleeping,
            "is_sleeping": self.sleeping,
            "dimension": dimension,
            "position": pos_json,
        })
    }

    pub fn status_json(&self, dimension: &str) -> Value {
        self.status_json_with_pos(dimension, None)
    }
}

fn read_varlong(buf: &[u8], cursor: &mut usize) -> Result<i64, &'static str> {
    let mut num_read = 0u32;
    let mut result = 0u64;
    loop {
        if *cursor >= buf.len() {
            return Err("unexpected EOF in varlong");
        }
        if num_read >= 10 {
            return Err("varlong too long");
        }
        let byte = buf[*cursor];
        *cursor += 1;
        let val = (byte & 0x7f) as u64;
        result |= val << (7 * num_read);
        num_read += 1;
        if (byte & 0x80) == 0 {
            return Ok(result as i64);
        }
    }
}

/// 判断方块名称是否为床。
pub fn is_bed_block_name(name: &str) -> bool {
    let n = name.strip_prefix("minecraft:").unwrap_or(name);
    n.ends_with("_bed") || n == "bed"
}

// ── 3) Essentials 兼容传送垫片（默认关闭） ───────────────────────────────

#[derive(Debug, Clone, Copy)]
pub struct HomePoint {
    pub x: f64,
    pub y: f64,
    pub z: f64,
}

pub struct EssShim {
    pub enabled: bool,
    pub homes: HashMap<String, HomePoint>,
    pub death_point: Option<HomePoint>,
}

impl Default for EssShim {
    fn default() -> Self {
        Self::from_env()
    }
}

impl EssShim {
    pub fn from_env() -> Self {
        let enabled = env::var("VMT_ESS_EMULATE")
            .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true"))
            .unwrap_or(false);
        let mut shim = Self {
            enabled,
            homes: HashMap::new(),
            death_point: None,
        };
        if let Ok(raw) = env::var("VMT_ESS_HOMES") {
            if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(&raw) {
                for (name, arr) in map {
                    if let Some(a) = arr.as_array() {
                        if a.len() >= 3 {
                            if let (Some(x), Some(y), Some(z)) = (a[0].as_f64(), a[1].as_f64(), a[2].as_f64()) {
                                shim.homes.insert(
                                    name,
                                    HomePoint { x: x.floor() + 0.5, y: y.round(), z: z.floor() + 0.5 },
                                );
                            }
                        }
                    }
                }
            }
        }
        shim
    }

    pub fn record_death(&mut self, x: f64, y: f64, z: f64) {
        self.death_point = Some(HomePoint { x: x.floor() + 0.5, y: y.round(), z: z.floor() + 0.5 });
    }

    /// 拦截 `/esethome(s)` / `/ehome(s)` / `/eback` / `/back` / `/res tp`。
    /// - 返回 `None`：未启用或非 Essentials 指令，原样透传给服务端；
    /// - 返回 `Some(Ok(Some(tp_cmd)))`：翻译为 `/tp <username> x y z` 发出；
    /// - 返回 `Some(Ok(None))`：本地已处理（如 `/esethome` 存点）；
    /// - 返回 `Some(Err(reason))`：指令命中但失败（如未知 home / 无死亡点）。
    pub fn handle(&mut self, raw: &str, username: &str, pos: (f64, f64, f64)) -> Option<Result<Option<String>, String>> {
        if !self.enabled {
            return None;
        }
        let Some(body) = raw.trim().strip_prefix('/') else {
            return None;
        };
        if body.is_empty() {
            return None;
        }
        let parts: Vec<&str> = body.split_whitespace().collect();
        let cmd = parts[0].to_ascii_lowercase();
        match cmd.as_str() {
            "esethome" | "esethomes" => {
                let name = parts.get(1).copied().unwrap_or("");
                if name.is_empty() {
                    return Some(Err("missing_home_name".into()));
                }
                self.homes.insert(
                    name.to_string(),
                    HomePoint { x: pos.0.floor() + 0.5, y: pos.1.round(), z: pos.2.floor() + 0.5 },
                );
                Some(Ok(None))
            }
            "ehome" | "ehomes" => {
                let name = parts.get(1).copied().unwrap_or("");
                if name.is_empty() {
                    return Some(Err("missing_home_name".into()));
                }
                match self.homes.get(name) {
                    Some(h) => Some(Ok(Some(format!("/tp {username} {} {} {}", h.x, h.y, h.z)))),
                    None => Some(Err(format!("unknown_home:{name}"))),
                }
            }
            "res" => {
                if parts.get(1).map(|s| s.to_ascii_lowercase()).as_deref() != Some("tp") {
                    return None;
                }
                let name = parts.get(2).copied().unwrap_or("");
                if name.is_empty() {
                    return Some(Err("missing_home_name".into()));
                }
                match self.homes.get(name) {
                    Some(h) => Some(Ok(Some(format!("/tp {username} {} {} {}", h.x, h.y, h.z)))),
                    None => Some(Err(format!("unknown_home:{name}"))),
                }
            }
            "eback" | "back" => match self.death_point {
                Some(dp) => Some(Ok(Some(format!("/tp {username} {} {} {}", dp.x, dp.y, dp.z)))),
                None => Some(Err("no_death_point".into())),
            },
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_servux_handshake_and_metadata_roundtrip() {
        let s = ServuxState::default();
        let hs = s.build_handshake_packet();
        let (ch, data) = parse_custom_payload(&hs).unwrap();
        assert_eq!(ch, SERVUX_ENTITY_CHANNEL);
        assert_eq!(data[0], TYPE_C2S_METADATA_REQUEST as u8);
        assert_eq!(&data[1..], &[0x0a, 0x03, 0x00, 0x07, b'v', b'e', b'r', b's', b'i', b'o', b'n', 0, 0, 0, 2, 0]);

        // 模拟 S2C_METADATA（匿名 NBT：version=2, servux="servux-fabric-26.3-1.0"）
        let mut resp_data = vec![TYPE_S2C_METADATA as u8, 0x0a];
        resp_data.extend_from_slice(&[0x03, 0x00, 0x07]);
        resp_data.extend_from_slice(b"version");
        resp_data.extend_from_slice(&2i32.to_be_bytes());
        let sv = b"servux-fabric-26.3-1.0";
        resp_data.extend_from_slice(&[0x08, 0x00, 0x06]);
        resp_data.extend_from_slice(b"servux");
        resp_data.extend_from_slice(&(sv.len() as u16).to_be_bytes());
        resp_data.extend_from_slice(sv);
        resp_data.push(0x00);

        let pkt = encode_custom_payload(SERVUX_ENTITY_CHANNEL, &resp_data);
        let mut s2 = ServuxState::default();
        assert_eq!(s2.on_payload(&pkt).as_deref(), Some(SERVUX_ENTITY_CHANNEL));
        assert!(s2.handshake_ok);
        assert!(!s2.handshake_mismatch);
        assert_eq!(s2.protocol_version, Some(2));
        assert_eq!(s2.server_version.as_deref(), Some("servux-fabric-26.3-1.0"));
    }

    #[test]
    fn test_servux_block_nbt_gzip_prefix_and_shulker_component() {
        use flate2::{write::GzEncoder, Compression};
        use std::io::Write;

        // 构造容器匿名 NBT：slot 2 含一个白色潜影盒，潜影盒 components["minecraft:container"] 内含 32 个钻石
        let mut nbt = vec![0x0a, 0x09, 0x00, 0x05]; // TAG_List "Items"
        nbt.extend_from_slice(b"Items");
        nbt.push(0x0a); // elem = TAG_Compound
        nbt.extend_from_slice(&1i32.to_be_bytes());
        // 外层 item entry
        nbt.extend_from_slice(&[0x01, 0x00, 0x04]);
        nbt.extend_from_slice(b"Slot");
        nbt.push(2);
        nbt.extend_from_slice(&[0x08, 0x00, 0x02]);
        nbt.extend_from_slice(b"id");
        let sh = b"minecraft:white_shulker_box";
        nbt.extend_from_slice(&(sh.len() as u16).to_be_bytes());
        nbt.extend_from_slice(sh);
        nbt.extend_from_slice(&[0x03, 0x00, 0x05]);
        nbt.extend_from_slice(b"count");
        nbt.extend_from_slice(&1i32.to_be_bytes());
        // components compound
        nbt.extend_from_slice(&[0x0a, 0x00, 0x0a]);
        nbt.extend_from_slice(b"components");
        // list "minecraft:container"
        nbt.extend_from_slice(&[0x09, 0x00, 0x13]);
        nbt.extend_from_slice(b"minecraft:container");
        nbt.push(0x0a);
        nbt.extend_from_slice(&1i32.to_be_bytes());
        // inner entry: { slot: 0, item: { id: "minecraft:diamond", count: 32 } }
        nbt.extend_from_slice(&[0x03, 0x00, 0x04]);
        nbt.extend_from_slice(b"slot");
        nbt.extend_from_slice(&0i32.to_be_bytes());
        nbt.extend_from_slice(&[0x0a, 0x00, 0x04]);
        nbt.extend_from_slice(b"item");
        nbt.extend_from_slice(&[0x08, 0x00, 0x02]);
        nbt.extend_from_slice(b"id");
        let dm = b"minecraft:diamond";
        nbt.extend_from_slice(&(dm.len() as u16).to_be_bytes());
        nbt.extend_from_slice(dm);
        nbt.extend_from_slice(&[0x03, 0x00, 0x05]);
        nbt.extend_from_slice(b"count");
        nbt.extend_from_slice(&32i32.to_be_bytes());
        nbt.push(0x00); // end item
        nbt.push(0x00); // end container entry
        nbt.push(0x00); // end components
        nbt.push(0x00); // end outer item entry
        nbt.push(0x00); // end root

        // Gzip 压缩并加 4 字节大端长度前缀（模拟 servux-fabric-26.3-*）
        let mut enc = GzEncoder::new(Vec::new(), Compression::fast());
        enc.write_all(&nbt).unwrap();
        let gz = enc.finish().unwrap();

        let mut resp = vec![TYPE_S2C_BLOCK_NBT_RESPONSE_SIMPLE as u8];
        write_block_pos(-10, 64, 25, &mut resp);
        resp.extend_from_slice(&(gz.len() as u32).to_be_bytes());
        resp.extend_from_slice(&gz);

        let pkt = encode_custom_payload(SERVUX_ENTITY_CHANNEL, &resp);
        let mut st = ServuxState::default();
        st.on_payload(&pkt);
        let items = st.take_block_result((-10, 64, 25)).unwrap().unwrap();
        assert_eq!(items.len(), 2);
        assert_eq!(items[0]["item_id"], "minecraft:white_shulker_box");
        assert_eq!(items[0]["slot"], 2);
        assert_eq!(items[1]["item_id"], "minecraft:diamond");
        assert_eq!(items[1]["display_name"], "diamond");
        assert_eq!(items[1]["count"], 32);
        // 内部物品必须沿用外层潜影盒所在槽位 2
        assert_eq!(items[1]["slot"], 2);
    }

    #[test]
    fn test_update_time_263() {
        let mut p = Vec::new();
        p.extend_from_slice(&12345i64.to_be_bytes());
        write_varint(1, &mut p); // 1 clockUpdate
        write_varint(0, &mut p); // id = 0
        // totalTicks = 18000 (varlong)
        let mut v = 18000u64;
        loop {
            let mut b = (v & 0x7f) as u8;
            v >>= 7;
            if v != 0 { b |= 0x80; }
            p.push(b);
            if v == 0 { break; }
        }
        let mut ts = TimeState::default();
        ts.on_update_time(&p);
        assert_eq!(ts.world_age, 12345);
        assert_eq!(ts.time_of_day, 18000);
        assert!(ts.is_night);
        assert!(ts.can_sleep());
    }

    #[test]
    fn test_ess_shim() {
        let mut shim = EssShim { enabled: true, homes: HashMap::new(), death_point: None };
        assert!(matches!(shim.handle("/esethome base", "Bot1", (10.2, 64.4, -5.8)), Some(Ok(None))));
        assert_eq!(
            shim.handle("/ehome base", "Bot1", (0.0, 0.0, 0.0)),
            Some(Ok(Some("/tp Bot1 10.5 64 -5.5".into())))
        );
        assert_eq!(
            shim.handle("/say hi", "Bot1", (0.0, 0.0, 0.0)),
            None
        );
        shim.record_death(1.9, 70.1, 2.2);
        assert_eq!(
            shim.handle("/back", "Bot1", (0.0, 0.0, 0.0)),
            Some(Ok(Some("/tp Bot1 1.5 70 2.5".into())))
        );
    }
}
