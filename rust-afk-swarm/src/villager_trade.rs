//! 村民自动交易模块（对齐 `mineflayer-bots/handlers/villager_trade.js` 与 MC 26.3 协议 777）。
//!
//! 能力：
//! - 严格解析 `packet_trade_list` (0x35) 中的交易列表与补货状态（遇自定义组件安全早停防读偏）；
//! - 构造 `packet_select_trade` (0x34) 与 26.3 `packet_use_entity` (0x1a，含 lpVec3 零向量编码)；
//! - 支持扫描附近村民/矿车候选、单轮/批量购买、累计成交统计及 `auto_drop` 自动丢弃标记。

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::features::TrackedEntity;
use crate::mc_data_263::item_name;
use crate::varint::{read_bool, read_f32, read_i32, read_varint, write_bool, write_varint};

/// 村民交易配置（默认关闭 `auto_drop`，买青金石用绿宝石）。
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct VillagerTradeConfig {
    pub enabled: bool,
    pub target_item: String,
    pub cost_item: String,
    pub max_trades_per_burst: u32,
    pub auto_drop: bool,
    pub min_interval_ms: u64,
    pub scan_radius: f64,
    pub mount_radius: f64,
}

impl Default for VillagerTradeConfig {
    fn default() -> Self {
        Self {
            enabled: false,
            target_item: "lapis_lazuli".to_string(),
            cost_item: "emerald".to_string(),
            max_trades_per_burst: 16,
            auto_drop: false,
            min_interval_ms: 550,
            scan_radius: 4.5,
            mount_radius: 3.5,
        }
    }
}

/// 单条村民交易报价。
#[derive(Debug, Clone, Serialize)]
pub struct TradeOffer {
    pub index: usize,
    pub input1_item: String,
    pub input1_count: i32,
    pub input2_item: Option<String>,
    pub input2_count: i32,
    pub output_item: String,
    pub output_count: i32,
    pub disabled: bool,
    pub uses: i32,
    pub max_uses: i32,
    pub xp: i32,
    pub special_price: i32,
    pub price_multiplier: f32,
    pub demand: i32,
}

impl TradeOffer {
    pub fn remaining_uses(&self) -> i32 {
        if self.disabled { 0 } else { self.max_uses.saturating_sub(self.uses).max(0) }
    }
}

/// `packet_trade_list` (0x35) 解析结果。
#[derive(Debug, Clone, Serialize)]
pub struct TradeWindowState {
    pub window_id: i32,
    pub offers: Vec<TradeOffer>,
    pub villager_level: i32,
    pub experience: i32,
    pub is_regular_villager: bool,
    pub can_restock: bool,
    pub partial_components: bool,
}

/// 跳过/读取 ExactComponentMatcher 中的简单头部（itemId + itemCount + components len）。
fn read_exact_item(buf: &[u8], c: &mut usize) -> Result<(String, i32, bool), String> {
    let item_id = read_varint(buf, c).map_err(|e| e.to_string())?;
    let count = read_varint(buf, c).map_err(|e| e.to_string())?;
    let comp_count = read_varint(buf, c).map_err(|e| e.to_string())?;
    let name = item_name(item_id).unwrap_or("unknown").to_string();
    Ok((name, count, comp_count != 0))
}

/// 读取 MC 26.3 `Slot` 头部（count + itemId + added + removed）。
fn read_slot_item(buf: &[u8], c: &mut usize) -> Result<(String, i32, bool), String> {
    let count = read_varint(buf, c).map_err(|e| e.to_string())?;
    if count <= 0 {
        return Ok(("air".to_string(), 0, false));
    }
    let item_id = read_varint(buf, c).map_err(|e| e.to_string())?;
    let added = read_varint(buf, c).map_err(|e| e.to_string())?;
    let removed = read_varint(buf, c).map_err(|e| e.to_string())?;
    let name = item_name(item_id).unwrap_or("unknown").to_string();
    Ok((name, count, added != 0 || removed != 0))
}

/// 安全解析 MC 26.3 `packet_trade_list` (0x35)。
///
/// 若某条交易含无法定长跳过的自定义组件，保留此前已解析出的完整条目并置 `partial_components = true`，
/// 绝不越界崩溃或误解析后续报价。
pub fn parse_trade_list(payload: &[u8]) -> Result<TradeWindowState, String> {
    let mut c = 0usize;
    let window_id = read_varint(payload, &mut c).map_err(|e| format!("windowId: {e}"))?;
    let trade_count = read_varint(payload, &mut c).map_err(|e| format!("tradeCount: {e}"))?;
    if !(0..=64).contains(&trade_count) {
        return Err(format!("异常交易条数: {trade_count}"));
    }

    let mut offers = Vec::with_capacity(trade_count as usize);
    let mut partial = false;
    for idx in 0..(trade_count as usize) {
        let Ok((in1_name, in1_cnt, in1_comp)) = read_exact_item(payload, &mut c) else {
            partial = true;
            break;
        };
        if in1_comp {
            partial = true;
            break;
        }
        let Ok((out_name, out_cnt, out_comp)) = read_slot_item(payload, &mut c) else {
            partial = true;
            break;
        };
        if out_comp {
            partial = true;
            break;
        }
        let has_in2 = read_bool(payload, &mut c).unwrap_or(false);
        let (in2_item, in2_cnt) = if has_in2 {
            match read_exact_item(payload, &mut c) {
                Ok((n, cnt, has_c)) if !has_c => (Some(n), cnt),
                _ => {
                    partial = true;
                    break;
                }
            }
        } else {
            (None, 0)
        };
        let Ok(disabled) = read_bool(payload, &mut c) else { partial = true; break; };
        let Ok(uses) = read_i32(payload, &mut c) else { partial = true; break; };
        let Ok(max_uses) = read_i32(payload, &mut c) else { partial = true; break; };
        let Ok(xp) = read_i32(payload, &mut c) else { partial = true; break; };
        let Ok(special_price) = read_i32(payload, &mut c) else { partial = true; break; };
        let Ok(price_multiplier) = read_f32(payload, &mut c) else { partial = true; break; };
        let Ok(demand) = read_i32(payload, &mut c) else { partial = true; break; };

        offers.push(TradeOffer {
            index: idx,
            input1_item: in1_name,
            input1_count: in1_cnt,
            input2_item: in2_item,
            input2_count: in2_cnt,
            output_item: out_name,
            output_count: out_cnt,
            disabled,
            uses,
            max_uses,
            xp,
            special_price,
            price_multiplier,
            demand,
        });
    }

    let (villager_level, experience, is_regular_villager, can_restock) = if !partial {
        (
            read_varint(payload, &mut c).unwrap_or(1),
            read_varint(payload, &mut c).unwrap_or(0),
            read_bool(payload, &mut c).unwrap_or(true),
            read_bool(payload, &mut c).unwrap_or(true),
        )
    } else {
        (1, 0, true, true)
    };

    Ok(TradeWindowState {
        window_id,
        offers,
        villager_level,
        experience,
        is_regular_villager,
        can_restock,
        partial_components: partial,
    })
}

/// 编码 `packet_select_trade` (0x34)。
pub fn encode_select_trade(slot: i32) -> Vec<u8> {
    let mut out = Vec::with_capacity(5);
    write_varint(slot.max(0), &mut out);
    out
}

/// 编码 MC 26.3 `packet_use_entity` (0x1a)：target, hand, lpVec3(0x00=零向量), sneaking。
pub fn encode_use_entity_interact(entity_id: i32, hand: i32, sneaking: bool) -> Vec<u8> {
    let mut out = Vec::with_capacity(10);
    write_varint(entity_id, &mut out);
    write_varint(hand.clamp(0, 1), &mut out);
    out.push(0x00); // lpVec3 zero (x=0,y=0,z=0)
    write_bool(sneaking, &mut out);
    out
}

/// 村民自动交易状态机（维护当前交易窗、统计、去重与载具状态）。
#[derive(Default)]
pub struct VillagerTradeStateMachine {
    pub config: VillagerTradeConfig,
    pub window: Option<TradeWindowState>,
    pub total_trades: u64,
    pub total_bought: u64,
    pub total_dropped: u64,
    pub last_error: Option<String>,
    pub active_entity_id: Option<i32>,
    pub last_villager_id: Option<i32>,
    pub prev_last_villager_id: Option<i32>,
    pub in_vehicle: bool,
    pub vehicle_id: Option<i32>,
    pub running: bool,
}

impl VillagerTradeStateMachine {
    pub fn record_last_villager(&mut self, eid: i32) {
        if self.last_villager_id != Some(eid) {
            self.prev_last_villager_id = self.last_villager_id;
            self.last_villager_id = Some(eid);
        }
    }

    pub fn is_already_tried(&self, eid: i32) -> bool {
        self.last_villager_id == Some(eid) || self.prev_last_villager_id == Some(eid)
    }

    pub fn on_trade_list(&mut self, payload: &[u8]) {
        match parse_trade_list(payload) {
            Ok(w) => {
                self.window = Some(w);
                self.last_error = None;
            }
            Err(e) => {
                self.last_error = Some(e);
            }
        }
    }

    pub fn on_window_closed(&mut self, window_id: i32) {
        if self.window.as_ref().map(|w| w.window_id) == Some(window_id) {
            self.window = None;
        }
    }

    pub fn cleanup(&mut self) {
        self.window = None;
        self.active_entity_id = None;
        self.running = false;
    }

    /// 扫描附近村民与矿车候选（按距离升序）。
    pub fn scan_nearby<'a>(
        &self,
        entities: impl Iterator<Item = &'a TrackedEntity>,
        px: f64,
        py: f64,
        pz: f64,
        radius: f64,
    ) -> Value {
        let r = if radius.is_finite() { radius.clamp(1.0, 32.0) } else { self.config.scan_radius };
        let max_sq = r * r;
        let mut villagers: Vec<(f64, Value)> = Vec::new();
        let mut minecarts: Vec<(f64, Value)> = Vec::new();

        for e in entities {
            let dsq = (e.x - px).powi(2) + (e.y - py).powi(2) + (e.z - pz).powi(2);
            if !dsq.is_finite() || dsq > max_sq {
                continue;
            }
            let item = json!({
                "id": e.id,
                "name": e.name,
                "distance": (dsq.sqrt() * 100.0).round() / 100.0,
                "x": (e.x * 100.0).round() / 100.0,
                "y": (e.y * 100.0).round() / 100.0,
                "z": (e.z * 100.0).round() / 100.0,
            });
            if e.name == "villager" || e.name == "wandering_trader" {
                villagers.push((dsq, item));
            } else if e.name == "minecart" {
                minecarts.push((dsq, item));
            }
        }
        villagers.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
        minecarts.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
        let villager_list: Vec<Value> = villagers.into_iter().map(|(_, v)| v).collect();
        let minecart_list: Vec<Value> = minecarts.into_iter().map(|(_, v)| v).collect();
        let first_villager = villager_list.first().cloned();
        let already_tried = first_villager
            .as_ref()
            .and_then(|v| v.get("id"))
            .and_then(Value::as_i64)
            .map(|id| self.is_already_tried(id as i32))
            .unwrap_or(false);
        json!({
            "found": first_villager.is_some(),
            "villager": first_villager,
            "already_tried": already_tried,
            "in_vehicle": self.in_vehicle,
            "vehicle_id": self.vehicle_id,
            "villagers": villager_list,
            "minecarts": minecart_list,
            "radius": r,
        })
    }

    /// 查找匹配目标物品且未耗尽的交易槽位索引。
    pub fn find_offer(&self, target_item: Option<&str>) -> Option<&TradeOffer> {
        let tgt = target_item
            .unwrap_or(&self.config.target_item)
            .strip_prefix("minecraft:")
            .unwrap_or(target_item.unwrap_or(&self.config.target_item));
        let win = self.window.as_ref()?;
        win.offers.iter().find(|o| {
            let norm_out = o.output_item.strip_prefix("minecraft:").unwrap_or(&o.output_item);
            norm_out.eq_ignore_ascii_case(tgt) && o.remaining_uses() > 0
        })
    }

    /// 按多目标 `targets` 列表与 `max_price` 选择单价最优且未售罄的报价。
    ///
    /// 返回 `Ok((offer_index, effective_price, output_item, output_count, input1_item, remaining,
    /// input2_item, input2_count))`
    /// 或 `Err(reason)`（`NO_LAPIS_TRADE` / `SOLD_OUT` / `PRICE_TOO_HIGH`）。
    pub fn pick_best_offer(
        &self,
        targets: &[Value],
        global_max_price: Option<f64>,
    ) -> Result<(usize, i32, String, i32, String, i32, Option<String>, i32), &'static str> {
        let Some(win) = self.window.as_ref() else {
            return Err("NO_TRADE_WINDOW");
        };
        let mut want_rules: Vec<(String, Option<f64>)> = Vec::new();
        for t in targets {
            if let Some(item) = t
                .get("item")
                .or_else(|| t.get("item_id"))
                .and_then(Value::as_str)
            {
                let norm = item.trim().strip_prefix("minecraft:").unwrap_or(item.trim()).to_string();
                if !norm.is_empty() {
                    let mp = t.get("max_price").and_then(Value::as_f64).or(global_max_price);
                    want_rules.push((norm, mp));
                }
            } else if let Some(item) = t.as_str() {
                let norm = item.trim().strip_prefix("minecraft:").unwrap_or(item.trim()).to_string();
                if !norm.is_empty() {
                    want_rules.push((norm, global_max_price));
                }
            }
        }
        if want_rules.is_empty() {
            let norm = self
                .config
                .target_item
                .strip_prefix("minecraft:")
                .unwrap_or(&self.config.target_item)
                .to_string();
            want_rules.push((norm, global_max_price));
        }

        let mut matched_any = false;
        let mut avail_any = false;
        let mut best: Option<(f64, usize, i32, String, i32, String, i32, Option<String>, i32)> = None;

        for offer in &win.offers {
            let out_norm = offer.output_item.strip_prefix("minecraft:").unwrap_or(&offer.output_item);
            let Some((_, mp_opt)) = want_rules
                .iter()
                .find(|(w, _)| out_norm.eq_ignore_ascii_case(w))
            else {
                continue;
            };
            matched_any = true;
            let rem = offer.remaining_uses();
            if rem <= 0 {
                continue;
            }
            avail_any = true;
            let price = {
                let base = offer.input1_count.saturating_add(offer.special_price) as f64;
                let demand_diff = (offer.input1_count as f64
                    * offer.demand as f64
                    * offer.price_multiplier as f64)
                    .floor()
                    .max(0.0);
                ((base + demand_diff).max(1.0)).min(64.0) as i32
            };
            let unit_price = price as f64 / offer.output_count.max(1) as f64;
            if let Some(mp) = mp_opt {
                if price as f64 > *mp {
                    continue;
                }
            }
            let replace = best
                .as_ref()
                .map(|b| unit_price < b.0)
                .unwrap_or(true);
            if replace {
                best = Some((
                    unit_price,
                    offer.index,
                    price,
                    offer.output_item.clone(),
                    offer.output_count,
                    offer.input1_item.clone(),
                    rem,
                    offer.input2_item.clone(),
                    offer.input2_count,
                ));
            }
        }

        if let Some((_, idx, price, out_item, out_cnt, in1_item, rem, in2_item, in2_cnt)) = best {
            Ok((idx, price, out_item, out_cnt, in1_item, rem, in2_item, in2_cnt))
        } else if !matched_any {
            Err("NO_LAPIS_TRADE")
        } else if !avail_any {
            Err("SOLD_OUT")
        } else {
            Err("PRICE_TOO_HIGH")
        }
    }

    pub fn record_trade(&mut self, output_count: u64, dropped: u64) {
        self.total_trades += 1;
        self.total_bought += output_count;
        self.total_dropped += dropped;
    }

    pub fn status_json(&self) -> Value {
        json!({
            "enabled": self.config.enabled,
            "running": self.running,
            "target_item": self.config.target_item,
            "cost_item": self.config.cost_item,
            "auto_drop": self.config.auto_drop,
            "active_entity_id": self.active_entity_id,
            "window_open": self.window.is_some(),
            "window_id": self.window.as_ref().map(|w| w.window_id),
            "offer_count": self.window.as_ref().map(|w| w.offers.len()).unwrap_or(0),
            "offers": self.window.as_ref().map(|w| &w.offers),
            "total_trades": self.total_trades,
            "total_bought": self.total_bought,
            "total_dropped": self.total_dropped,
            "in_vehicle": self.in_vehicle,
            "vehicle_id": self.vehicle_id,
            "last_villager_id": self.last_villager_id,
            "last_error": self.last_error,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::varint::write_f32;

    #[test]
    fn test_parse_trade_list_and_find_offer() {
        let mut p = Vec::new();
        write_varint(5, &mut p); // window_id
        write_varint(1, &mut p); // 1 trade
        // input1: emerald (id find by dummy 1) x1
        write_varint(1, &mut p);
        write_varint(1, &mut p);
        write_varint(0, &mut p); // 0 components
        // output: count=4, id=2, 0 added, 0 removed
        write_varint(4, &mut p);
        write_varint(2, &mut p);
        write_varint(0, &mut p);
        write_varint(0, &mut p);
        write_bool(false, &mut p); // no input2
        write_bool(false, &mut p); // not disabled
        p.extend_from_slice(&0i32.to_be_bytes()); // uses
        p.extend_from_slice(&12i32.to_be_bytes()); // max_uses
        p.extend_from_slice(&2i32.to_be_bytes()); // xp
        p.extend_from_slice(&0i32.to_be_bytes()); // special_price
        write_f32(0.05, &mut p); // price_multiplier
        p.extend_from_slice(&0i32.to_be_bytes()); // demand
        write_varint(2, &mut p); // level
        write_varint(10, &mut p); // xp
        write_bool(true, &mut p); // regular
        write_bool(true, &mut p); // can_restock

        let parsed = parse_trade_list(&p).expect("应成功解析 trade_list");
        assert_eq!(parsed.window_id, 5);
        assert_eq!(parsed.offers.len(), 1);
        assert_eq!(parsed.offers[0].output_count, 4);
        assert_eq!(parsed.offers[0].remaining_uses(), 12);
        assert!(!parsed.partial_components);
    }

    #[test]
    fn test_encode_select_trade_and_use_entity() {
        let s = encode_select_trade(3);
        let mut c = 0;
        assert_eq!(read_varint(&s, &mut c).unwrap(), 3);

        let u = encode_use_entity_interact(42, 0, false);
        let mut c2 = 0;
        assert_eq!(read_varint(&u, &mut c2).unwrap(), 42);
        assert_eq!(read_varint(&u, &mut c2).unwrap(), 0);
        assert_eq!(u[c2], 0x00);
        assert_eq!(u[c2 + 1], 0x00);
    }
}
