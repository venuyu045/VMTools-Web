//! 自动进食状态机（非阻塞 20Hz）：扫描副手（45）、快捷栏（36..=44）与主背包（9..=35）。
//!
//! 关键特性：
//! - 内置 MC 26.3 全部 40 种可食用物品的饥饿值、饱和度、进食耗时与安全分级（排除鱼桶等不可食用项）；
//! - 智能选粮：优先安全食物，支持 `prefer_offhand`（副手直吃免切槽），次选高营养质量；
//!   仅在无安全食物且饥饿值低于阈值时应急食用腐肉/生鸡肉；默认保护金苹果（低血量救急）并规避毒物/紫颂果；
//! - 主背包食物自动借用空快捷栏（若无空槽则借用当前手持槽）通过原生 mode=2 互换到手上食用，吃完自动还原；
//! - 严格非阻塞：在 20Hz `action_tick` 中推进，不阻塞 KeepAlive / 追随 / 物理引擎 / WS RPC；
//! - 失败退避与临时黑名单：连续失败两次自动跳过该槽位 10s，防止异常自定义物品死循环。

use std::collections::HashMap;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::blocks_ops::encode_use_item;
use crate::features::{write_block_dig_action, write_held_item_packet, write_window_click_basic, InventoryState};
use crate::protocol::{pkt, McStream};

/// 食物安全分级。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FoodCategory {
    /// 普通安全食物（无负面效果，含熟食、蔬果、炖汤、生牛/猪/羊/兔/鱼等）。
    Safe,
    /// 应急食物（腐肉、生鸡肉：仅饥饿减益，无毒不致死，净回复为正）。
    Emergency,
    /// 金苹果（默认保护，低血量 ≤ 10 时救急或显式开启）。
    GoldenApple,
    /// 附魔金苹果（默认严格保护，需显式开启）。
    EnchantedGoldenApple,
    /// 有害/随机传送食物（河豚、蜘蛛眼、毒马铃薯、紫颂果、谜之炖菜）。
    Harmful,
}

#[derive(Debug, Clone, Copy)]
pub struct FoodSpec {
    pub name: &'static str,
    pub food_points: i32,
    pub saturation: f32,
    /// 进食耗时（毫秒，含约 250ms 网络与服务端判定余量）。
    pub eat_duration_ms: u64,
    pub always_edible: bool,
    pub category: FoodCategory,
}

impl FoodSpec {
    #[inline]
    pub fn effective_quality(&self) -> f32 {
        self.food_points as f32 + self.saturation
    }
}

const DEFAULT_EAT_MS: u64 = 1850; // 32 ticks = 1600ms + 250ms
const FAST_EAT_MS: u64 = 1050;    // 16 ticks = 800ms (dried_kelp) + 250ms
const SLOW_EAT_MS: u64 = 2250;    // 40 ticks = 2000ms (honey_bottle) + 250ms

/// MC 26.3 全部 40 种可食用物品静态表（核对自 `mc-data-26.3/data/pc/26.3/foods.json`，已排除 4 种鱼桶）。
pub fn lookup_food(raw_name: &str) -> Option<FoodSpec> {
    let name = raw_name.trim().strip_prefix("minecraft:").unwrap_or(raw_name.trim());
    let spec = |n: &'static str, fp: i32, sat: f32, dur: u64, always: bool, cat: FoodCategory| FoodSpec {
        name: n,
        food_points: fp,
        saturation: sat,
        eat_duration_ms: dur,
        always_edible: always,
        category: cat,
    };
    Some(match name {
        // ── 安全食物（按大致营养与常见度排列，仅便于阅读） ──
        "golden_carrot" => spec("golden_carrot", 6, 14.4, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "cooked_porkchop" => spec("cooked_porkchop", 8, 12.8, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "cooked_beef" => spec("cooked_beef", 8, 12.8, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "rabbit_stew" => spec("rabbit_stew", 10, 12.0, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "cooked_mutton" => spec("cooked_mutton", 6, 9.6, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "cooked_salmon" => spec("cooked_salmon", 6, 9.6, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "cooked_chicken" => spec("cooked_chicken", 6, 7.2, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "mushroom_stew" => spec("mushroom_stew", 6, 7.2, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "beetroot_soup" => spec("beetroot_soup", 6, 7.2, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "pumpkin_pie" => spec("pumpkin_pie", 8, 4.8, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "bread" => spec("bread", 5, 6.0, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "baked_potato" => spec("baked_potato", 5, 6.0, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "cooked_cod" => spec("cooked_cod", 5, 6.0, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "cooked_rabbit" => spec("cooked_rabbit", 5, 6.0, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "honey_bottle" => spec("honey_bottle", 6, 1.2, SLOW_EAT_MS, true, FoodCategory::Safe),
        "carrot" => spec("carrot", 3, 3.6, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "apple" => spec("apple", 4, 2.4, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "porkchop" => spec("porkchop", 3, 1.8, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "beef" => spec("beef", 3, 1.8, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "rabbit" => spec("rabbit", 3, 1.8, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "melon_slice" => spec("melon_slice", 2, 1.2, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "mutton" => spec("mutton", 2, 1.2, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "cookie" => spec("cookie", 2, 0.4, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "sweet_berries" => spec("sweet_berries", 2, 0.4, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "glow_berries" => spec("glow_berries", 2, 0.4, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "cod" => spec("cod", 2, 0.4, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "salmon" => spec("salmon", 2, 0.4, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "beetroot" => spec("beetroot", 1, 1.2, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "dried_kelp" => spec("dried_kelp", 1, 0.6, FAST_EAT_MS, false, FoodCategory::Safe),
        "potato" => spec("potato", 1, 0.6, DEFAULT_EAT_MS, false, FoodCategory::Safe),
        "tropical_fish" => spec("tropical_fish", 1, 0.2, DEFAULT_EAT_MS, false, FoodCategory::Safe),

        // ── 应急食物（仅饥饿效果） ──
        "rotten_flesh" => spec("rotten_flesh", 4, 0.8, DEFAULT_EAT_MS, false, FoodCategory::Emergency),
        "chicken" => spec("chicken", 2, 1.2, DEFAULT_EAT_MS, false, FoodCategory::Emergency),

        // ── 稀缺保护食物 ──
        "golden_apple" => spec("golden_apple", 4, 9.6, DEFAULT_EAT_MS, true, FoodCategory::GoldenApple),
        "enchanted_golden_apple" => {
            spec("enchanted_golden_apple", 4, 9.6, DEFAULT_EAT_MS, true, FoodCategory::EnchantedGoldenApple)
        }

        // ── 有害 / 随机传送食物（默认不吃） ──
        "spider_eye" => spec("spider_eye", 2, 3.2, DEFAULT_EAT_MS, false, FoodCategory::Harmful),
        "poisonous_potato" => spec("poisonous_potato", 2, 1.2, DEFAULT_EAT_MS, false, FoodCategory::Harmful),
        "pufferfish" => spec("pufferfish", 1, 0.2, DEFAULT_EAT_MS, false, FoodCategory::Harmful),
        "chorus_fruit" => spec("chorus_fruit", 4, 2.4, DEFAULT_EAT_MS, true, FoodCategory::Harmful),
        "suspicious_stew" => spec("suspicious_stew", 6, 7.2, DEFAULT_EAT_MS, true, FoodCategory::Harmful),

        _ => return None,
    })
}

/// 跨重连保留的自动进食配置。
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AutoEatConfig {
    pub enabled: bool,
    /// 饥饿值 `<= start_at` 时触发自动进食（1..=19）。
    pub start_at: i32,
    /// 生命值未满（< 20）且 `food < 18` 时也进食以便自然回血。
    pub eat_for_health: bool,
    /// 无安全食物时允许应急食用腐肉 / 生鸡肉。
    pub allow_emergency_food: bool,
    /// 应急食物触发饥饿阈值（0..=19）。
    pub emergency_threshold: i32,
    /// 允许平时食用金苹果（为 false 时仍会在血量 ≤ 10 时救急食用）。
    pub allow_golden_apple: bool,
    /// 允许食用附魔金苹果。
    pub allow_enchanted_golden_apple: bool,
    /// 允许在无其他食物时食用有害/传送食物。
    pub allow_harmful: bool,
    /// 同等安全级别内优先食用副手（slot 45）食物，免切快捷栏。
    pub prefer_offhand: bool,
    /// 从其他快捷栏或主背包拿食物吃完后，自动还原原快捷栏与槽位。
    pub restore_slot: bool,
    /// 两次成功进食间的冷却时间（ms）。
    pub cooldown_ms: u64,
    /// 用户自定义禁食列表（不带 `minecraft:` 前缀比较）。
    pub banned_foods: Vec<String>,
}

impl Default for AutoEatConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            start_at: 16,
            eat_for_health: true,
            allow_emergency_food: true,
            emergency_threshold: 10,
            allow_golden_apple: false,
            allow_enchanted_golden_apple: false,
            allow_harmful: false,
            prefer_offhand: true,
            restore_slot: true,
            cooldown_ms: 350,
            banned_foods: Vec::new(),
        }
    }
}

impl AutoEatConfig {
    pub fn from_flags(enabled: bool, start_at: i32) -> Self {
        Self {
            enabled,
            start_at: start_at.clamp(1, 19),
            ..Self::default()
        }
    }

    pub fn is_banned(&self, food_name: &str) -> bool {
        let norm = food_name.trim().strip_prefix("minecraft:").unwrap_or(food_name.trim());
        self.banned_foods.iter().any(|b| {
            let bn = b.trim().strip_prefix("minecraft:").unwrap_or(b.trim());
            bn.eq_ignore_ascii_case(norm)
        })
    }

    /// 按 JSON 参数热更新配置，返回是否有字段变化。
    pub fn apply_params(&mut self, params: &Value) -> bool {
        let mut changed = false;
        if let Some(v) = params.get("enabled").and_then(Value::as_bool) {
            self.enabled = v;
            changed = true;
        }
        if let Some(v) = params.get("start_at").or_else(|| params.get("min_hunger")).and_then(Value::as_i64) {
            self.start_at = (v as i32).clamp(1, 19);
            changed = true;
        }
        if let Some(v) = params.get("eat_for_health").and_then(Value::as_bool) {
            self.eat_for_health = v;
            changed = true;
        }
        if let Some(v) = params.get("allow_emergency_food").or_else(|| params.get("allow_rotten_flesh")).and_then(Value::as_bool) {
            self.allow_emergency_food = v;
            changed = true;
        }
        if let Some(v) = params.get("emergency_threshold").and_then(Value::as_i64) {
            self.emergency_threshold = (v as i32).clamp(0, 19);
            changed = true;
        }
        if let Some(v) = params.get("allow_golden_apple").and_then(Value::as_bool) {
            self.allow_golden_apple = v;
            changed = true;
        }
        if let Some(v) = params.get("allow_enchanted_golden_apple").and_then(Value::as_bool) {
            self.allow_enchanted_golden_apple = v;
            changed = true;
        }
        if let Some(v) = params.get("allow_harmful").and_then(Value::as_bool) {
            self.allow_harmful = v;
            changed = true;
        }
        if let Some(v) = params.get("prefer_offhand").and_then(Value::as_bool) {
            self.prefer_offhand = v;
            changed = true;
        }
        if let Some(v) = params.get("restore_slot").and_then(Value::as_bool) {
            self.restore_slot = v;
            changed = true;
        }
        if let Some(v) = params.get("cooldown_ms").and_then(Value::as_u64) {
            self.cooldown_ms = v.clamp(100, 60_000);
            changed = true;
        }
        if let Some(arr) = params.get("banned_foods").and_then(Value::as_array) {
            self.banned_foods = arr
                .iter()
                .filter_map(Value::as_str)
                .map(|s| s.trim().strip_prefix("minecraft:").unwrap_or(s.trim()).to_ascii_lowercase())
                .filter(|s| !s.is_empty())
                .collect();
            changed = true;
        }
        changed
    }

    pub fn to_json(&self) -> Value {
        json!({
            "enabled": self.enabled,
            "start_at": self.start_at,
            "eat_for_health": self.eat_for_health,
            "allow_emergency_food": self.allow_emergency_food,
            "emergency_threshold": self.emergency_threshold,
            "allow_golden_apple": self.allow_golden_apple,
            "allow_enchanted_golden_apple": self.allow_enchanted_golden_apple,
            "allow_harmful": self.allow_harmful,
            "prefer_offhand": self.prefer_offhand,
            "restore_slot": self.restore_slot,
            "cooldown_ms": self.cooldown_ms,
            "banned_foods": self.banned_foods,
        })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FoodSource {
    Offhand,
    CurrentHeld,
    Hotbar,
    MainInventory,
}

impl FoodSource {
    pub fn as_str(&self) -> &'static str {
        match self {
            FoodSource::Offhand => "offhand",
            FoodSource::CurrentHeld => "held",
            FoodSource::Hotbar => "hotbar",
            FoodSource::MainInventory => "main",
        }
    }
}

#[derive(Debug, Clone)]
pub struct FoodCandidate {
    pub slot: i16,
    pub item_name: String,
    pub count: i32,
    pub source: FoodSource,
    pub spec: FoodSpec,
}

/// 从玩家完整背包（副手 45、快捷栏 36..=44、主背包 9..=35）中挑选最佳食物。
pub fn pick_best_food(
    inventory: &InventoryState,
    cfg: &AutoEatConfig,
    food: i32,
    health: f32,
    force: bool,
    blocked_slots: &HashMap<i16, Instant>,
    now: Instant,
) -> Option<FoodCandidate> {
    let held_inv_slot = 36 + inventory.held_slot.min(8) as i16;
    let need_heal_urgent = health > 0.0 && health <= 10.0;
    let full_food = food >= 20;

    let mut candidates: Vec<(u8, u8, i32, u8, i16, FoodCandidate)> = Vec::new();
    for (&slot, inv_slot) in &inventory.slots {
        if inv_slot.count <= 0 {
            continue;
        }
        let source = if slot == 45 {
            FoodSource::Offhand
        } else if slot == held_inv_slot {
            FoodSource::CurrentHeld
        } else if (36..=44).contains(&slot) {
            FoodSource::Hotbar
        } else if (9..=35).contains(&slot) {
            FoodSource::MainInventory
        } else {
            continue;
        };
        if blocked_slots.get(&slot).map(|until| *until > now).unwrap_or(false) {
            continue;
        }
        let Some(spec) = lookup_food(&inv_slot.name) else {
            continue;
        };
        if cfg.is_banned(spec.name) {
            continue;
        }
        // 满饱食度时只能吃 always_edible 食物（如金苹果/蜂蜜瓶）
        if full_food && !spec.always_edible {
            continue;
        }

        // 按安全分类过滤并赋予优先级（数值越小越优先）
        let tier = match spec.category {
            FoodCategory::GoldenApple => {
                if need_heal_urgent {
                    0 // 残血救急最优先
                } else if cfg.allow_golden_apple {
                    2
                } else {
                    continue;
                }
            }
            FoodCategory::Safe => 1,
            FoodCategory::Emergency => {
                if cfg.allow_emergency_food && (force || food <= cfg.emergency_threshold) {
                    3
                } else {
                    continue;
                }
            }
            FoodCategory::EnchantedGoldenApple => {
                if cfg.allow_enchanted_golden_apple {
                    4
                } else {
                    continue;
                }
            }
            FoodCategory::Harmful => {
                if cfg.allow_harmful {
                    5
                } else {
                    continue;
                }
            }
        };

        // 同级内来源优先级：prefer_offhand 时副手最优先（免切槽），否则当前手持优先
        let offhand_prio: u8 = if cfg.prefer_offhand {
            if source == FoodSource::Offhand { 0 } else { 1 }
        } else {
            0
        };
        let ease_prio: u8 = if cfg.prefer_offhand {
            match source {
                FoodSource::Offhand => 0,
                FoodSource::CurrentHeld => 1,
                FoodSource::Hotbar => 2,
                FoodSource::MainInventory => 3,
            }
        } else {
            match source {
                FoodSource::CurrentHeld => 0,
                FoodSource::Hotbar => 1,
                FoodSource::MainInventory => 2,
                FoodSource::Offhand => 3,
            }
        };
        // 用负质量升序实现高质量优先
        let neg_quality = -((spec.effective_quality() * 10.0).round() as i32);

        candidates.push((
            tier,
            offhand_prio,
            neg_quality,
            ease_prio,
            slot,
            FoodCandidate {
                slot,
                item_name: spec.name.to_string(),
                count: inv_slot.count,
                source,
                spec,
            },
        ));
    }

    candidates.sort_by_key(|(tier, off_p, neg_q, ease_p, slot, _)| (*tier, *off_p, *neg_q, *ease_p, *slot));
    candidates.into_iter().next().map(|(_, _, _, _, _, c)| c)
}

/// 统计背包所有可食用食物（副手 + 快捷栏 + 主背包），供 `auto_eat_status` 展示。
pub fn list_available_foods(inventory: &InventoryState) -> Vec<Value> {
    let mut rows: Vec<Value> = Vec::new();
    let mut slots: Vec<i16> = inventory.slots.keys().copied().collect();
    slots.sort();
    for slot in slots {
        let Some(it) = inventory.slots.get(&slot) else { continue };
        if it.count <= 0 {
            continue;
        }
        let source = if slot == 45 {
            "offhand"
        } else if (36..=44).contains(&slot) {
            "hotbar"
        } else if (9..=35).contains(&slot) {
            "main"
        } else {
            continue;
        };
        let Some(spec) = lookup_food(&it.name) else { continue };
        rows.push(json!({
            "slot": slot,
            "source": source,
            "item": spec.name,
            "count": it.count,
            "food_points": spec.food_points,
            "saturation": spec.saturation,
            "category": match spec.category {
                FoodCategory::Safe => "safe",
                FoodCategory::Emergency => "emergency",
                FoodCategory::GoldenApple => "golden_apple",
                FoodCategory::EnchantedGoldenApple => "enchanted_golden_apple",
                FoodCategory::Harmful => "harmful",
            },
        }));
    }
    rows
}

/// 从快捷栏选择用于临时交换主背包食物的槽位：优先空槽，其次当前手持槽。
pub fn pick_swap_hotbar_slot(inventory: &InventoryState) -> u8 {
    for hb in 0u8..9u8 {
        let slot = 36 + hb as i16;
        if inventory.slots.get(&slot).map(|s| s.count <= 0).unwrap_or(true) {
            return hb;
        }
    }
    inventory.held_slot.min(8)
}

/// 是否满足自动进食触发条件。
pub fn should_auto_eat(cfg: &AutoEatConfig, food: i32, health: f32, force: bool) -> bool {
    if health <= 0.0 {
        return false;
    }
    if force {
        return true;
    }
    if !cfg.enabled {
        return false;
    }
    if health <= 10.0 && food < 20 {
        return true;
    }
    if food <= cfg.start_at && food < 20 {
        return true;
    }
    if cfg.eat_for_health && health < 20.0 && food < 18 {
        return true;
    }
    false
}

/// 允许进食的游戏模式。
#[inline]
pub fn is_edible_game_mode(game_mode: &str) -> bool {
    matches!(game_mode, "survival" | "adventure" | "")
}

enum EatPhase {
    Idle,
    PreparingSwap {
        candidate: FoodCandidate,
        hand: i32,
        /// 实际发起 `use_item` 时所在的玩家槽位（副手=45，快捷栏=36+hb）。
        active_slot: i16,
        prev_held_slot: u8,
        swapped_main_slot: Option<i16>,
        swap_target_hb: u8,
        ready_at: Instant,
        force: bool,
    },
    Eating {
        candidate: FoodCandidate,
        hand: i32,
        active_slot: i16,
        start_food: i32,
        start_sat: f32,
        start_count: i32,
        start_item: String,
        deadline: Instant,
        prev_held_slot: u8,
        swapped_main_slot: Option<i16>,
        swap_target_hb: u8,
    },
}

/// 单会话运行态（随连接重建重置）。
pub struct AutoEatRuntime {
    phase: EatPhase,
    pub food_saturation: f32,
    pub next_allowed_at: Option<Instant>,
    pub force_eat_once: bool,
    pub consecutive_failures: u32,
    slot_failures: HashMap<i16, u32>,
    blocked_slots: HashMap<i16, Instant>,
    pub eat_success_total: u64,
    pub eat_fail_total: u64,
    pub last_ate_item: Option<String>,
    pub last_ate_source: Option<String>,
    pub last_ate_at_ms: Option<u64>,
    pub last_error: Option<String>,
}

impl Default for AutoEatRuntime {
    fn default() -> Self {
        Self {
            phase: EatPhase::Idle,
            food_saturation: 5.0,
            next_allowed_at: None,
            force_eat_once: false,
            consecutive_failures: 0,
            slot_failures: HashMap::new(),
            blocked_slots: HashMap::new(),
            eat_success_total: 0,
            eat_fail_total: 0,
            last_ate_item: None,
            last_ate_source: None,
            last_ate_at_ms: None,
            last_error: None,
        }
    }
}

impl AutoEatRuntime {
    #[inline]
    pub fn is_eating(&self) -> bool {
        !matches!(self.phase, EatPhase::Idle)
    }

    pub fn state_name(&self) -> &'static str {
        match self.phase {
            EatPhase::Idle => "idle",
            EatPhase::PreparingSwap { .. } => "preparing",
            EatPhase::Eating { .. } => "eating",
        }
    }

    pub fn on_respawn(&mut self) {
        self.phase = EatPhase::Idle;
        self.force_eat_once = false;
        self.next_allowed_at = None;
        self.consecutive_failures = 0;
        self.slot_failures.clear();
        self.blocked_slots.clear();
    }

    /// 每次 20Hz `action_tick` 推进状态机。返回 `Some((item_name, source))` 表示本 tick 刚成功吃完一次。
    #[allow(clippy::too_many_arguments)]
    pub async fn tick(
        &mut self,
        cfg: &AutoEatConfig,
        game_mode: &str,
        window_open: bool,
        food: i32,
        health: f32,
        now_ms: u64,
        yaw: f32,
        pitch: f32,
        block_seq: &mut i32,
        inventory: &mut InventoryState,
        stream: &mut McStream,
        now: Instant,
    ) -> Result<Option<(String, String)>, String> {
        // 清理已过期的黑名单槽位
        self.blocked_slots.retain(|_, until| *until > now);

        match std::mem::replace(&mut self.phase, EatPhase::Idle) {
            EatPhase::Idle => {
                if !is_edible_game_mode(game_mode) || window_open || !inventory.synced {
                    // 注意：如果只是刚进服未收到 window_items，但已收到 set_slot 且有食物也允许继续
                    if !is_edible_game_mode(game_mode) || window_open || inventory.slots.is_empty() {
                        return Ok(None);
                    }
                }
                if self.next_allowed_at.map(|t| now < t).unwrap_or(false) && !self.force_eat_once {
                    return Ok(None);
                }
                let force = self.force_eat_once;
                if !should_auto_eat(cfg, food, health, force) {
                    return Ok(None);
                }
                let Some(cand) = pick_best_food(inventory, cfg, food, health, force, &self.blocked_slots, now) else {
                    if force {
                        self.force_eat_once = false;
                        self.last_error = Some("背包及副手无可食用食物".to_string());
                    }
                    return Ok(None);
                };
                self.force_eat_once = false;
                self.last_error = None;

                let prev_held_slot = inventory.held_slot.min(8);
                match cand.source {
                    FoodSource::Offhand => {
                        *block_seq = block_seq.wrapping_add(1).max(1);
                        stream
                            .send_packet(pkt::PLAY_USE_ITEM, &encode_use_item(1, *block_seq, yaw, pitch))
                            .await
                            .map_err(|e| e.to_string())?;
                        let active_slot = 45;
                        let start_count = inventory.slots.get(&active_slot).map(|s| s.count).unwrap_or(cand.count);
                        let start_item = inventory
                            .slots
                            .get(&active_slot)
                            .map(|s| s.name.clone())
                            .unwrap_or_else(|| cand.item_name.clone());
                        self.phase = EatPhase::Eating {
                            deadline: now + Duration::from_millis(cand.spec.eat_duration_ms),
                            candidate: cand,
                            hand: 1,
                            active_slot,
                            start_food: food,
                            start_sat: self.food_saturation,
                            start_count,
                            start_item,
                            prev_held_slot,
                            swapped_main_slot: None,
                            swap_target_hb: prev_held_slot,
                        };
                    }
                    FoodSource::CurrentHeld => {
                        *block_seq = block_seq.wrapping_add(1).max(1);
                        stream
                            .send_packet(pkt::PLAY_USE_ITEM, &encode_use_item(0, *block_seq, yaw, pitch))
                            .await
                            .map_err(|e| e.to_string())?;
                        let active_slot = cand.slot;
                        let start_count = inventory.slots.get(&active_slot).map(|s| s.count).unwrap_or(cand.count);
                        let start_item = inventory
                            .slots
                            .get(&active_slot)
                            .map(|s| s.name.clone())
                            .unwrap_or_else(|| cand.item_name.clone());
                        self.phase = EatPhase::Eating {
                            deadline: now + Duration::from_millis(cand.spec.eat_duration_ms),
                            candidate: cand,
                            hand: 0,
                            active_slot,
                            start_food: food,
                            start_sat: self.food_saturation,
                            start_count,
                            start_item,
                            prev_held_slot,
                            swapped_main_slot: None,
                            swap_target_hb: prev_held_slot,
                        };
                    }
                    FoodSource::Hotbar => {
                        let hb = (cand.slot - 36).clamp(0, 8) as u8;
                        stream
                            .send_packet(pkt::PLAY_HELD_ITEM_SLOT_CS, &write_held_item_packet(hb))
                            .await
                            .map_err(|e| e.to_string())?;
                        inventory.held_slot = hb;
                        let active_slot = cand.slot;
                        self.phase = EatPhase::PreparingSwap {
                            candidate: cand,
                            hand: 0,
                            active_slot,
                            prev_held_slot,
                            swapped_main_slot: None,
                            swap_target_hb: hb,
                            ready_at: now + Duration::from_millis(60),
                            force,
                        };
                    }
                    FoodSource::MainInventory => {
                        let target_hb = pick_swap_hotbar_slot(inventory);
                        let body = write_window_click_basic(0, inventory.state_id, cand.slot, target_hb as i8, 2);
                        stream
                            .send_packet(pkt::PLAY_WINDOW_CLICK, &body)
                            .await
                            .map_err(|e| e.to_string())?;
                        if target_hb != inventory.held_slot {
                            stream
                                .send_packet(pkt::PLAY_HELD_ITEM_SLOT_CS, &write_held_item_packet(target_hb))
                                .await
                                .map_err(|e| e.to_string())?;
                            inventory.held_slot = target_hb;
                        }
                        let main_slot = cand.slot;
                        self.phase = EatPhase::PreparingSwap {
                            candidate: cand,
                            hand: 0,
                            active_slot: 36 + target_hb as i16,
                            prev_held_slot,
                            swapped_main_slot: Some(main_slot),
                            swap_target_hb: target_hb,
                            ready_at: now + Duration::from_millis(120),
                            force,
                        };
                    }
                }
                Ok(None)
            }
            EatPhase::PreparingSwap {
                candidate,
                hand,
                active_slot,
                prev_held_slot,
                swapped_main_slot,
                swap_target_hb,
                ready_at,
                force,
            } => {
                // 中途死亡/开容器/切换游戏模式/关闭功能 -> 立即还原并终止
                if (!cfg.enabled && !force)
                    || !is_edible_game_mode(game_mode)
                    || window_open
                    || health <= 0.0
                    || (food >= 20 && !candidate.spec.always_edible)
                {
                    if cfg.restore_slot {
                        restore_slots(stream, inventory, swapped_main_slot, swap_target_hb, prev_held_slot).await;
                    }
                    return Ok(None);
                }
                if now < ready_at {
                    self.phase = EatPhase::PreparingSwap {
                        candidate,
                        hand,
                        active_slot,
                        prev_held_slot,
                        swapped_main_slot,
                        swap_target_hb,
                        ready_at,
                        force,
                    };
                    return Ok(None);
                }
                *block_seq = block_seq.wrapping_add(1).max(1);
                stream
                    .send_packet(pkt::PLAY_USE_ITEM, &encode_use_item(hand, *block_seq, yaw, pitch))
                    .await
                    .map_err(|e| e.to_string())?;
                let start_count = inventory.slots.get(&active_slot).map(|s| s.count).unwrap_or(candidate.count);
                let start_item = inventory
                    .slots
                    .get(&active_slot)
                    .map(|s| s.name.clone())
                    .unwrap_or_else(|| candidate.item_name.clone());
                self.phase = EatPhase::Eating {
                    deadline: now + Duration::from_millis(candidate.spec.eat_duration_ms),
                    candidate,
                    hand,
                    active_slot,
                    start_food: food,
                    start_sat: self.food_saturation,
                    start_count,
                    start_item,
                    prev_held_slot,
                    swapped_main_slot,
                    swap_target_hb,
                };
                Ok(None)
            }
            EatPhase::Eating {
                candidate,
                hand,
                active_slot,
                start_food,
                start_sat,
                start_count,
                start_item,
                deadline,
                prev_held_slot,
                swapped_main_slot,
                swap_target_hb,
            } => {
                // 1) 判定是否已经成功吃完
                let slot_now = inventory.slots.get(&active_slot);
                let finished = is_eat_finished(
                    food,
                    start_food,
                    self.food_saturation,
                    start_sat,
                    slot_now.map(|s| (s.name.as_str(), s.count)),
                    &start_item,
                    start_count,
                );
                if finished {
                    if cfg.restore_slot {
                        restore_slots(stream, inventory, swapped_main_slot, swap_target_hb, prev_held_slot).await;
                    }
                    self.eat_success_total += 1;
                    self.consecutive_failures = 0;
                    self.slot_failures.remove(&candidate.slot);
                    self.last_ate_item = Some(candidate.item_name.clone());
                    self.last_ate_source = Some(candidate.source.as_str().to_string());
                    self.last_ate_at_ms = Some(now_ms);
                    self.last_error = None;
                    self.next_allowed_at = Some(now + Duration::from_millis(cfg.cooldown_ms));
                    return Ok(Some((candidate.item_name, candidate.source.as_str().to_string())));
                }

                // 2) 检查是否需要中途放弃（死亡/切创造/开容器/关闭功能/饥饿已满）
                let abort = !is_edible_game_mode(game_mode)
                    || window_open
                    || health <= 0.0
                    || (food >= 20 && !candidate.spec.always_edible);
                if abort {
                    let _ = stream.send_packet(pkt::PLAY_BLOCK_DIG, &write_block_dig_action(5)).await;
                    if cfg.restore_slot {
                        restore_slots(stream, inventory, swapped_main_slot, swap_target_hb, prev_held_slot).await;
                    }
                    return Ok(None);
                }

                // 3) 超时未判定成功 -> 释放使用物品并退避
                if now >= deadline {
                    let _ = stream.send_packet(pkt::PLAY_BLOCK_DIG, &write_block_dig_action(5)).await;
                    if cfg.restore_slot {
                        restore_slots(stream, inventory, swapped_main_slot, swap_target_hb, prev_held_slot).await;
                    }
                    self.eat_fail_total += 1;
                    self.consecutive_failures = self.consecutive_failures.saturating_add(1);
                    let sf = self.slot_failures.entry(candidate.slot).or_insert(0);
                    *sf = sf.saturating_add(1);
                    if *sf >= 2 {
                        self.blocked_slots.insert(candidate.slot, now + Duration::from_secs(10));
                        *sf = 0;
                    }
                    let backoff_ms = (1500u64.saturating_mul(1u64 << self.consecutive_failures.saturating_sub(1).min(3))).min(10_000);
                    self.next_allowed_at = Some(now + Duration::from_millis(backoff_ms));
                    self.last_error = Some(format!(
                        "进食超时未生效: {} (slot={})",
                        candidate.item_name, candidate.slot
                    ));
                    return Ok(None);
                }

                // 继续等待服务端判定完成
                self.phase = EatPhase::Eating {
                    candidate,
                    hand,
                    active_slot,
                    start_food,
                    start_sat,
                    start_count,
                    start_item,
                    deadline,
                    prev_held_slot,
                    swapped_main_slot,
                    swap_target_hb,
                };
                Ok(None)
            }
        }
    }

    pub fn status_json(
        &self,
        cfg: &AutoEatConfig,
        inventory: &InventoryState,
        food: i32,
        health: f32,
    ) -> Value {
        let now = Instant::now();
        let current = match &self.phase {
            EatPhase::Idle => Value::Null,
            EatPhase::PreparingSwap { candidate, hand, active_slot, .. } => json!({
                "phase": "preparing",
                "item": candidate.item_name,
                "source": candidate.source.as_str(),
                "slot": candidate.slot,
                "active_slot": active_slot,
                "hand": hand,
            }),
            EatPhase::Eating { candidate, hand, active_slot, .. } => json!({
                "phase": "eating",
                "item": candidate.item_name,
                "source": candidate.source.as_str(),
                "slot": candidate.slot,
                "active_slot": active_slot,
                "hand": hand,
            }),
        };
        let next_best = pick_best_food(inventory, cfg, food, health, false, &self.blocked_slots, now).map(|c| {
            json!({
                "item": c.item_name,
                "slot": c.slot,
                "source": c.source.as_str(),
                "count": c.count,
                "food_points": c.spec.food_points,
                "saturation": c.spec.saturation,
            })
        });
        json!({
            "success": true,
            "enabled": cfg.enabled,
            "state": self.state_name(),
            "eating": self.is_eating(),
            "food": food,
            "food_saturation": (self.food_saturation * 100.0).round() / 100.0,
            "health": health,
            "current": current,
            "next_food": next_best,
            "available_foods": list_available_foods(inventory),
            "config": cfg.to_json(),
            "eat_success_total": self.eat_success_total,
            "eat_fail_total": self.eat_fail_total,
            "last_ate_item": self.last_ate_item,
            "last_ate_source": self.last_ate_source,
            "last_ate_at_ms": self.last_ate_at_ms,
            "last_error": self.last_error,
        })
    }
}

/// 判断进食是否完成（饱食度提升、饱和度提升、数量减少或碗/瓶替换）。
pub fn is_eat_finished(
    food: i32,
    start_food: i32,
    sat: f32,
    start_sat: f32,
    slot_now: Option<(&str, i32)>,
    start_item: &str,
    start_count: i32,
) -> bool {
    if food > start_food || sat > start_sat + 0.05 {
        return true;
    }
    match slot_now {
        None => true,
        Some((name, count)) => {
            if count < start_count {
                return true;
            }
            let n1 = name.strip_prefix("minecraft:").unwrap_or(name);
            let n2 = start_item.strip_prefix("minecraft:").unwrap_or(start_item);
            !n1.eq_ignore_ascii_case(n2)
        }
    }
}

async fn restore_slots(
    stream: &mut McStream,
    inventory: &mut InventoryState,
    swapped_main_slot: Option<i16>,
    swap_target_hb: u8,
    prev_held_slot: u8,
) {
    if let Some(main_slot) = swapped_main_slot {
        let body = write_window_click_basic(0, inventory.state_id, main_slot, swap_target_hb as i8, 2);
        let _ = stream.send_packet(pkt::PLAY_WINDOW_CLICK, &body).await;
    }
    let prev = prev_held_slot.min(8);
    if inventory.held_slot != prev {
        let _ = stream.send_packet(pkt::PLAY_HELD_ITEM_SLOT_CS, &write_held_item_packet(prev)).await;
        inventory.held_slot = prev;
    }
}

/// 断线重连期间仍支持查询/修改 auto_eat 配置。
pub fn handle_offline_auto_eat_rpc(
    method: &str,
    params: &Value,
    cfg: &mut AutoEatConfig,
) -> Option<Result<Value, String>> {
    match method {
        "auto_eat_status" => Some(Ok(json!({
            "success": true,
            "enabled": cfg.enabled,
            "state": "offline",
            "eating": false,
            "config": cfg.to_json(),
        }))),
        "auto_eat_configure" => {
            cfg.apply_params(params);
            Some(Ok(json!({
                "success": true,
                "enabled": cfg.enabled,
                "config": cfg.to_json(),
            })))
        }
        "auto_eat_start" => {
            cfg.apply_params(params);
            cfg.enabled = true;
            Some(Ok(json!({
                "success": true,
                "enabled": true,
                "config": cfg.to_json(),
            })))
        }
        "auto_eat_stop" => {
            cfg.enabled = false;
            Some(Ok(json!({
                "success": true,
                "enabled": false,
                "config": cfg.to_json(),
            })))
        }
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::features::InvSlot;

    fn make_inv(held_slot: u8, items: &[(i16, &str, i32)]) -> InventoryState {
        let mut inv = InventoryState {
            held_slot,
            synced: true,
            ..Default::default()
        };
        for &(slot, name, count) in items {
            inv.slots.insert(
                slot,
                InvSlot {
                    slot,
                    item_id: 1,
                    name: name.to_string(),
                    count,
                    has_components: false,
                },
            );
        }
        inv
    }

    #[test]
    fn test_buckets_excluded_and_lookup_works() {
        assert!(lookup_food("cooked_porkchop").is_some());
        assert!(lookup_food("minecraft:golden_carrot").is_some());
        assert!(lookup_food("pufferfish_bucket").is_none());
        assert!(lookup_food("salmon_bucket").is_none());
        assert!(lookup_food("cod_bucket").is_none());
        assert!(lookup_food("tropical_fish_bucket").is_none());
        assert!(lookup_food("cobblestone").is_none());
        assert_eq!(lookup_food("dried_kelp").unwrap().eat_duration_ms, FAST_EAT_MS);
        assert_eq!(lookup_food("honey_bottle").unwrap().eat_duration_ms, SLOW_EAT_MS);
    }

    #[test]
    fn test_prefers_safe_food_in_main_over_rotten_flesh_and_spider_eye() {
        // 类似线上 rust-003 背包：主背包有熟猪排、生鸡肉、腐肉、蜘蛛眼
        let inv = make_inv(
            0,
            &[
                (9, "rotten_flesh", 64),
                (11, "chicken", 3),
                (17, "spider_eye", 1),
                (22, "cooked_porkchop", 5),
            ],
        );
        let cfg = AutoEatConfig::default();
        let cand = pick_best_food(&inv, &cfg, 12, 20.0, false, &HashMap::new(), Instant::now())
            .expect("should pick cooked_porkchop");
        assert_eq!(cand.item_name, "cooked_porkchop");
        assert_eq!(cand.slot, 22);
        assert_eq!(cand.source, FoodSource::MainInventory);
    }

    #[test]
    fn test_prefers_offhand_when_configured() {
        // 类似线上 rust-006 背包：副手 45 和快捷栏 39 均有熟猪排
        let inv = make_inv(
            3,
            &[
                (38, "rotten_flesh", 19),
                (39, "cooked_porkchop", 1),
                (45, "cooked_porkchop", 64),
            ],
        );
        let cfg = AutoEatConfig::default();
        let cand = pick_best_food(&inv, &cfg, 14, 20.0, false, &HashMap::new(), Instant::now())
            .expect("should pick offhand");
        assert_eq!(cand.slot, 45);
        assert_eq!(cand.source, FoodSource::Offhand);

        // 关闭 prefer_offhand 时优先当前手持槽 39 (held_slot=3 -> slot 39)
        let mut cfg2 = cfg.clone();
        cfg2.prefer_offhand = false;
        let cand2 = pick_best_food(&inv, &cfg2, 14, 20.0, false, &HashMap::new(), Instant::now())
            .expect("should pick current held");
        assert_eq!(cand2.slot, 39);
        assert_eq!(cand2.source, FoodSource::CurrentHeld);
    }

    #[test]
    fn test_emergency_rotten_flesh_fallback_and_threshold() {
        // 类似线上 rust-001 背包：只有腐肉且 food=0
        let inv = make_inv(1, &[(36, "rotten_flesh", 13)]);
        let cfg = AutoEatConfig::default();

        // food=0 <= emergency_threshold(10) -> 允许吃腐肉保命
        let cand = pick_best_food(&inv, &cfg, 0, 20.0, false, &HashMap::new(), Instant::now())
            .expect("should fallback to rotten_flesh");
        assert_eq!(cand.item_name, "rotten_flesh");

        // food=15 > emergency_threshold(10) -> 不轻易吃腐肉
        assert!(pick_best_food(&inv, &cfg, 15, 20.0, false, &HashMap::new(), Instant::now()).is_none());

        // 关闭应急食物 -> 即使 food=0 也不吃
        let mut cfg_no_em = cfg.clone();
        cfg_no_em.allow_emergency_food = false;
        assert!(pick_best_food(&inv, &cfg_no_em, 0, 20.0, false, &HashMap::new(), Instant::now()).is_none());
    }

    #[test]
    fn test_harmful_avoided_and_golden_apple_preserved_until_low_hp() {
        let inv = make_inv(
            0,
            &[
                (36, "spider_eye", 4),
                (37, "pufferfish", 2),
                (38, "chorus_fruit", 5),
                (39, "golden_apple", 2),
            ],
        );
        let mut cfg = AutoEatConfig::default();
        // 满血时既不吃毒物也不浪费金苹果
        assert!(pick_best_food(&inv, &cfg, 10, 20.0, false, &HashMap::new(), Instant::now()).is_none());

        // 残血(8.0)救急 -> 优先金苹果
        let cand = pick_best_food(&inv, &cfg, 10, 8.0, false, &HashMap::new(), Instant::now())
            .expect("golden apple for low hp");
        assert_eq!(cand.item_name, "golden_apple");

        // 显式允许金苹果 -> 满血也会吃
        cfg.allow_golden_apple = true;
        assert_eq!(
            pick_best_food(&inv, &cfg, 10, 20.0, false, &HashMap::new(), Instant::now())
                .unwrap()
                .item_name,
            "golden_apple"
        );
    }

    #[test]
    fn test_pick_swap_hotbar_prefers_empty_slot() {
        let inv = make_inv(0, &[(36, "iron_sword", 1), (37, "pickaxe", 1), (39, "dirt", 10)]);
        assert_eq!(pick_swap_hotbar_slot(&inv), 2); // slot 38 空着
        let full = make_inv(
            5,
            &[
                (36, "a", 1),
                (37, "b", 1),
                (38, "c", 1),
                (39, "d", 1),
                (40, "e", 1),
                (41, "f", 1),
                (42, "g", 1),
                (43, "h", 1),
                (44, "i", 1),
            ],
        );
        assert_eq!(pick_swap_hotbar_slot(&full), 5);
    }

    #[test]
    fn test_is_eat_finished_variants() {
        assert!(is_eat_finished(18, 12, 0.0, 0.0, Some(("cooked_porkchop", 5)), "cooked_porkchop", 5));
        assert!(is_eat_finished(12, 12, 12.8, 0.0, Some(("cooked_porkchop", 5)), "cooked_porkchop", 5));
        assert!(is_eat_finished(12, 12, 0.0, 0.0, Some(("cooked_porkchop", 4)), "cooked_porkchop", 5));
        assert!(is_eat_finished(12, 12, 0.0, 0.0, Some(("bowl", 1)), "mushroom_stew", 1));
        assert!(is_eat_finished(12, 12, 0.0, 0.0, None, "bread", 1));
        assert!(!is_eat_finished(12, 12, 0.0, 0.0, Some(("cooked_porkchop", 5)), "cooked_porkchop", 5));
    }

    #[test]
    fn test_should_auto_eat_and_game_mode_guard() {
        let cfg = AutoEatConfig::default();
        assert!(should_auto_eat(&cfg, 16, 20.0, false));
        assert!(!should_auto_eat(&cfg, 17, 20.0, false));
        assert!(should_auto_eat(&cfg, 17, 15.0, false)); // 受伤回血
        assert!(!should_auto_eat(&cfg, 20, 20.0, false)); // 满饱食度
        assert!(should_auto_eat(&cfg, 19, 20.0, true)); // eat_now 强制
        assert!(!should_auto_eat(&cfg, 0, 0.0, true)); // 已死亡

        assert!(is_edible_game_mode("survival"));
        assert!(is_edible_game_mode("adventure"));
        assert!(!is_edible_game_mode("creative"));
        assert!(!is_edible_game_mode("spectator"));
    }

    #[test]
    fn test_offline_auto_eat_rpc() {
        let mut cfg = AutoEatConfig::default();
        let st = handle_offline_auto_eat_rpc("auto_eat_status", &json!({}), &mut cfg).unwrap().unwrap();
        assert_eq!(st["enabled"], true);
        handle_offline_auto_eat_rpc("auto_eat_stop", &json!({}), &mut cfg).unwrap().unwrap();
        assert!(!cfg.enabled);
        handle_offline_auto_eat_rpc(
            "auto_eat_start",
            &json!({"start_at": 14, "banned_foods": ["minecraft:dried_kelp"]}),
            &mut cfg,
        )
        .unwrap()
        .unwrap();
        assert!(cfg.enabled);
        assert_eq!(cfg.start_at, 14);
        assert!(cfg.is_banned("dried_kelp"));
    }
}
