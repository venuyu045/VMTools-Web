//! 打印机任务（投影）数据模型、放置方案解析与轻松放置协议 V3（Accurate Block Placement）编码。
//!
//! 完整移植自 `mineflayer-bots/printer/schematic.js`，对齐 `mc-data-26.3` 状态定义与
//! `schematic.test.js` 全部测试向量。所有坐标一律使用世界整数坐标。

use std::collections::{BTreeMap, HashMap};
use std::f32::consts::PI;
use std::path::Path;
use std::sync::{OnceLock, RwLock};

use serde::{Deserialize, Serialize};
use serde_json::Value;

/// 统一去掉 `minecraft:` 命名空间前缀并转小写、去除首尾空白。
pub fn norm_id(name: &str) -> String {
    let trimmed = name.trim().to_ascii_lowercase();
    if let Some(rest) = trimmed.strip_prefix("minecraft:") {
        rest.to_string()
    } else {
        trimmed
    }
}

/// 生成坐标索引键 `"x,y,z"`。
pub fn position_key(x: i32, y: i32, z: i32) -> String {
    format!("{x},{y},{z}")
}

/// 方块名是否属于「下落方块」（沙/砾石/混凝土粉末/铁砧等受重力影响）。
/// 与 `schematic.js` 对齐：龙蛋与滴水石规则特殊，此处不归入普通下落方块。
pub fn is_falling_block_name(name: &str) -> bool {
    let n = norm_id(name);
    if n.is_empty() {
        return false;
    }
    if matches!(
        n.as_str(),
        "gravel" | "sand" | "red_sand" | "soul_sand" | "anvil" | "chipped_anvil" | "damaged_anvil"
    ) {
        return true;
    }
    if n == "dragon_egg" || n == "pointed_dripstone" {
        return false;
    }
    if n == "concrete_powder" || n.ends_with("_concrete_powder") {
        return true;
    }
    n.ends_with("_sand")
}

/// 方块名是否为半砖（`*_slab`）。
pub fn is_slab_block(name: &str) -> bool {
    norm_id(name).ends_with("_slab")
}

/// 方块名是否为楼梯（`*_stairs`）。
pub fn is_stair_block(name: &str) -> bool {
    norm_id(name).ends_with("_stairs")
}

/// 方块名是否为活板门（`*_trapdoor`）。
pub fn is_trapdoor_block(name: &str) -> bool {
    norm_id(name).ends_with("_trapdoor")
}

/// 方块名是否为栅栏门（`*_fence_gate`）。
pub fn is_fence_gate_block(name: &str) -> bool {
    norm_id(name).ends_with("_fence_gate")
}

/// 水平朝向（`facing`）映射到 mineflayer 约定的 `yaw`（弧度）。
///
/// 对齐 K1 修复：`mineflayer yaw = π - 原版 yaw`，因此 north/south 与原版相反：
/// - `north` -> `0.0`
/// - `south` -> `PI`
/// - `west`  -> `PI / 2.0`
/// - `east`  -> `-PI / 2.0`
pub fn direction_yaw(facing: &str) -> Option<f32> {
    match norm_id(facing).as_str() {
        "north" => Some(0.0),
        "south" => Some(PI),
        "west" => Some(PI / 2.0),
        "east" => Some(-PI / 2.0),
        _ => None,
    }
}

/// 单个打印目标（世界整数坐标 + 期望方块 + 可选状态子集）。
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BlockTarget {
    pub x: i32,
    pub y: i32,
    pub z: i32,
    /// 期望方块 ID（已归一化，不含 `minecraft:` 前缀）。
    pub block: String,
    /// 放置所需物品 ID（缺省等于 `block`）。
    #[serde(default)]
    pub item: String,
    /// 可选：需要精确匹配的方块状态子集（如 `{ "type": "top" }`）。
    #[serde(default)]
    pub state: Option<BTreeMap<String, String>>,
}

impl BlockTarget {
    /// 构造目标方块，放置物品默认与方块同名。
    pub fn new(
        x: i32,
        y: i32,
        z: i32,
        block: impl Into<String>,
        state: Option<BTreeMap<String, String>>,
    ) -> Self {
        let norm_block = norm_id(&block.into());
        Self {
            x,
            y,
            z,
            item: norm_block.clone(),
            block: norm_block,
            state,
        }
    }

    /// 构造目标方块并显式指定放置所需物品 ID。
    pub fn with_item(
        x: i32,
        y: i32,
        z: i32,
        block: impl Into<String>,
        state: Option<BTreeMap<String, String>>,
        item: impl Into<String>,
    ) -> Self {
        let norm_block = norm_id(&block.into());
        let raw_item = item.into();
        let norm_item = if raw_item.trim().is_empty() {
            norm_block.clone()
        } else {
            norm_id(&raw_item)
        };
        Self {
            x,
            y,
            z,
            block: norm_block,
            item: norm_item,
            state,
        }
    }

    /// 返回该目标在索引表中使用的坐标键。
    #[inline]
    pub fn key(&self) -> String {
        position_key(self.x, self.y, self.z)
    }

    /// 返回已归一化的放置物品名（若反序列化时为空则回退到 `block`）。
    #[inline]
    pub fn effective_item(&self) -> &str {
        if self.item.is_empty() {
            &self.block
        } else {
            &self.item
        }
    }
}

/// 轴对齐世界包围盒。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct BoundingBox {
    #[serde(rename = "minX")]
    pub min_x: i32,
    #[serde(rename = "minY")]
    pub min_y: i32,
    #[serde(rename = "minZ")]
    pub min_z: i32,
    #[serde(rename = "maxX")]
    pub max_x: i32,
    #[serde(rename = "maxY")]
    pub max_y: i32,
    #[serde(rename = "maxZ")]
    pub max_z: i32,
}

impl BoundingBox {
    /// 判断给定世界坐标是否落在包围盒内（闭区间）。
    pub fn contains(&self, x: i32, y: i32, z: i32) -> bool {
        x >= self.min_x
            && x <= self.max_x
            && y >= self.min_y
            && y <= self.max_y
            && z >= self.min_z
            && z <= self.max_z
    }
}

/// 一个打印任务：持有去重后的目标集合、包围盒和冻结标记。
#[derive(Debug, Clone)]
pub struct PrinterJob {
    pub name: String,
    pub targets: HashMap<String, BlockTarget>,
    bounds: Option<BoundingBox>,
    finalized: bool,
}

impl Default for PrinterJob {
    fn default() -> Self {
        Self::new("printer-job")
    }
}

impl PrinterJob {
    pub fn new(name: impl Into<String>) -> Self {
        Self {
            name: name.into(),
            targets: HashMap::new(),
            bounds: None,
            finalized: false,
        }
    }

    /// 添加单个目标（世界坐标），同坐标重复添加时以最后一次为准。
    /// 返回 `true` 表示新增，`false` 表示同坐标覆盖或方块名为空。
    pub fn add_target(
        &mut self,
        x: i32,
        y: i32,
        z: i32,
        block: &str,
        state: Option<BTreeMap<String, String>>,
    ) -> bool {
        self.add_target_with_item(x, y, z, block, state, None)
    }

    /// 添加单个目标并支持指定放置物品 ID。
    pub fn add_target_with_item(
        &mut self,
        x: i32,
        y: i32,
        z: i32,
        block: &str,
        state: Option<BTreeMap<String, String>>,
        item: Option<&str>,
    ) -> bool {
        let norm_block = norm_id(block);
        if norm_block.is_empty() {
            return false;
        }
        let norm_item = match item {
            Some(i) if !norm_id(i).is_empty() => norm_id(i),
            _ => norm_block.clone(),
        };
        let key = position_key(x, y, z);
        let existed = self.targets.contains_key(&key);
        self.targets.insert(
            key,
            BlockTarget {
                x,
                y,
                z,
                block: norm_block,
                item: norm_item,
                state,
            },
        );
        self.finalized = false;
        !existed
    }

    /// 批量添加强类型目标，返回实际处理（方块名非空）的条数。
    pub fn add_targets<I>(&mut self, list: I) -> usize
    where
        I: IntoIterator<Item = BlockTarget>,
    {
        let mut count = 0usize;
        for t in list {
            let item_opt = if t.item.trim().is_empty() {
                None
            } else {
                Some(t.item.as_str())
            };
            let norm_block = norm_id(&t.block);
            if norm_block.is_empty() {
                continue;
            }
            self.add_target_with_item(t.x, t.y, t.z, &norm_block, t.state, item_opt);
            count += 1;
        }
        count
    }

    /// 批量添加 JSON 目标（兼容 `[x,y,z,block,state?,item?]` 与 `{x,y,z,block,state?,item?}`）。
    pub fn add_targets_json(&mut self, value: &Value) -> usize {
        let Some(arr) = value.as_array() else {
            return 0;
        };
        let mut count = 0usize;
        for entry in arr {
            if let Some(tuple) = entry.as_array() {
                if tuple.len() < 4 {
                    continue;
                }
                let (Some(x), Some(y), Some(z), Some(block)) = (
                    json_round_i32(&tuple[0]),
                    json_round_i32(&tuple[1]),
                    json_round_i32(&tuple[2]),
                    tuple[3].as_str(),
                ) else {
                    continue;
                };
                if norm_id(block).is_empty() {
                    continue;
                }
                let state = tuple.get(4).and_then(parse_state_map);
                let item = tuple.get(5).and_then(|v| v.as_str());
                self.add_target_with_item(x, y, z, block, state, item);
                count += 1;
            } else if let Some(obj) = entry.as_object() {
                let (Some(x), Some(y), Some(z), Some(block)) = (
                    obj.get("x").and_then(json_round_i32),
                    obj.get("y").and_then(json_round_i32),
                    obj.get("z").and_then(json_round_i32),
                    obj.get("block").and_then(|v| v.as_str()),
                ) else {
                    continue;
                };
                if norm_id(block).is_empty() {
                    continue;
                }
                let state = obj.get("state").and_then(parse_state_map);
                let item = obj.get("item").and_then(|v| v.as_str());
                self.add_target_with_item(x, y, z, block, state, item);
                count += 1;
            }
        }
        count
    }

    /// 计算并缓存包围盒，标记任务已冻结。
    pub fn finalize(&mut self) -> Option<BoundingBox> {
        let computed = self.compute_bbox();
        self.bounds = computed;
        self.finalized = true;
        computed
    }

    /// 获取包围盒（若尚未 `finalize` 或有新增修改则实时计算）。
    pub fn bbox(&self) -> Option<BoundingBox> {
        if self.finalized {
            self.bounds
        } else {
            self.compute_bbox()
        }
    }

    fn compute_bbox(&self) -> Option<BoundingBox> {
        let mut iter = self.targets.values();
        let first = iter.next()?;
        let mut bb = BoundingBox {
            min_x: first.x,
            min_y: first.y,
            min_z: first.z,
            max_x: first.x,
            max_y: first.y,
            max_z: first.z,
        };
        for t in iter {
            if t.x < bb.min_x {
                bb.min_x = t.x;
            }
            if t.y < bb.min_y {
                bb.min_y = t.y;
            }
            if t.z < bb.min_z {
                bb.min_z = t.z;
            }
            if t.x > bb.max_x {
                bb.max_x = t.x;
            }
            if t.y > bb.max_y {
                bb.max_y = t.y;
            }
            if t.z > bb.max_z {
                bb.max_z = t.z;
            }
        }
        Some(bb)
    }

    /// 返回目标总数。
    #[inline]
    pub fn len(&self) -> usize {
        self.targets.len()
    }

    /// 判断任务是否为空。
    #[inline]
    pub fn is_empty(&self) -> bool {
        self.targets.is_empty()
    }

    /// 是否已完成 `finalize`。
    #[inline]
    pub fn is_finalized(&self) -> bool {
        self.finalized
    }

    /// 判断给定坐标是否落在任务包围盒内。
    pub fn contains(&self, x: i32, y: i32, z: i32) -> bool {
        self.bbox().map_or(false, |b| b.contains(x, y, z))
    }

    /// 按世界坐标查询目标。
    pub fn get(&self, x: i32, y: i32, z: i32) -> Option<&BlockTarget> {
        self.targets.get(&position_key(x, y, z))
    }

    /// 清空全部目标并重置包围盒。
    pub fn clear(&mut self) {
        self.targets.clear();
        self.bounds = None;
        self.finalized = false;
    }
}

fn json_round_i32(v: &Value) -> Option<i32> {
    if let Some(i) = v.as_i64() {
        i32::try_from(i).ok()
    } else if let Some(u) = v.as_u64() {
        i32::try_from(u).ok()
    } else if let Some(f) = v.as_f64() {
        if f.is_finite() {
            let r = f.round();
            if r >= i32::MIN as f64 && r <= i32::MAX as f64 {
                return Some(r as i32);
            }
        }
        None
    } else {
        None
    }
}

fn parse_state_map(v: &Value) -> Option<BTreeMap<String, String>> {
    let obj = v.as_object()?;
    let mut map = BTreeMap::new();
    for (k, val) in obj {
        let s = match val {
            Value::String(s) => s.clone(),
            Value::Bool(b) => b.to_string(),
            Value::Number(n) => n.to_string(),
            Value::Null => continue,
            other => other.to_string(),
        };
        map.insert(k.clone(), s);
    }
    Some(map)
}

// ────────────────────────────── 放置方案解析 ──────────────────────────────

/// 单格放置计划（点击参考面、可选视角朝向、放置次数、实验性标记）。
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PlacementPlan {
    /// 参考点击面：`"AUTO" | "UP" | "DOWN" | "EAST" | "SOUTH" | "WEST" | "NORTH"`。
    pub face: String,
    pub look_yaw: Option<f32>,
    pub look_pitch: Option<f32>,
    /// 放置次数：普通方块为 1，双半砖（`double`）为 2。
    pub passes: u8,
    /// 若无法仅凭点击面/朝向保证状态精确匹配，标记为 `true`。
    pub experimental: bool,
    pub note: Option<String>,
}

impl PlacementPlan {
    fn auto() -> Self {
        Self {
            face: "AUTO".to_string(),
            look_yaw: None,
            look_pitch: None,
            passes: 1,
            experimental: false,
            note: None,
        }
    }
}

/// 根据「期望方块名 + 状态子集」推断确定性放置方案。
///
/// - 半砖 `type`：`bottom -> UP`、`top -> DOWN`、`double -> UP`（`passes=2`）
/// - 楼梯 `*_stairs`：`half=bottom -> UP` / `half=top -> DOWN`，水平 `facing` 映射到 `look_yaw`
/// - 活板门 `*_trapdoor` / 栅栏门 `*_fence_gate`：同上；缺 `facing` 标 `experimental=true`
/// - 柱状 `axis`：`y -> UP`、`x -> EAST`、`z -> SOUTH`
/// - 其余含 `facing` / `rotation` / `orientation` 的方块：`face="AUTO"` 且 `experimental=true`
pub fn resolve_placement(
    block_name: &str,
    state: Option<&BTreeMap<String, String>>,
) -> PlacementPlan {
    let n = norm_id(block_name);
    let mut res = PlacementPlan::auto();
    let Some(st) = state else {
        return res;
    };

    // 半砖
    if is_slab_block(&n) {
        if let Some(slab_type) = st.get("type") {
            match slab_type.as_str() {
                "bottom" => {
                    res.face = "UP".to_string();
                    return res;
                }
                "top" => {
                    res.face = "DOWN".to_string();
                    return res;
                }
                "double" => {
                    res.face = "UP".to_string();
                    res.passes = 2;
                    res.note =
                        Some("double-slab：先放底半砖，再放一次合并为双层".to_string());
                    return res;
                }
                _ => {}
            }
        }
    }

    // 楼梯：half 决定点击面，facing 决定玩家朝向（yaw）
    if is_stair_block(&n) {
        if let Some(half) = st.get("half") {
            if half == "top" {
                res.face = "DOWN".to_string();
            } else if half == "bottom" {
                res.face = "UP".to_string();
            }
        }
        if let Some(facing) = st.get("facing") {
            if let Some(yaw) = direction_yaw(facing) {
                res.look_yaw = Some(yaw);
                res.look_pitch = Some(0.0);
                res.experimental = false;
                res.note = Some(format!(
                    "楼梯 half={} facing={}：点击面 {} + bot.look({yaw:.3})",
                    st.get("half").map(String::as_str).unwrap_or("?"),
                    facing,
                    res.face
                ));
                return res;
            }
        }
        if res.face != "AUTO" {
            res.experimental = true;
            res.note = Some(format!(
                "楼梯 half={}，facing 未给/yaw 未知，仅按点击面放置",
                st.get("half").map(String::as_str).unwrap_or("?")
            ));
        }
        return res;
    }

    // 活板门 / 栅栏门
    if is_trapdoor_block(&n) || is_fence_gate_block(&n) {
        if let Some(half) = st.get("half") {
            if half == "top" {
                res.face = "DOWN".to_string();
            } else if half == "bottom" {
                res.face = "UP".to_string();
            }
        }
        if let Some(facing) = st.get("facing") {
            if let Some(yaw) = direction_yaw(facing) {
                res.look_yaw = Some(yaw);
                res.look_pitch = Some(0.0);
                res.experimental = false;
                res.note = Some(format!(
                    "活板门/栅栏门 half={} facing={}：点击面 {} + bot.look({yaw:.3})",
                    st.get("half").map(String::as_str).unwrap_or("?"),
                    facing,
                    res.face
                ));
                return res;
            }
        }
        res.experimental = true;
        res.note = Some(format!(
            "活板门/栅栏门 half={}，facing 未给/yaw 未知，仅按点击面放置",
            st.get("half").map(String::as_str).unwrap_or("?")
        ));
        return res;
    }

    // 柱状/原木 axis
    if let Some(axis) = st.get("axis") {
        match axis.as_str() {
            "y" => {
                res.face = "UP".to_string();
                return res;
            }
            "x" => {
                res.face = "EAST".to_string();
                return res;
            }
            "z" => {
                res.face = "SOUTH".to_string();
                return res;
            }
            _ => {}
        }
    }

    // 其它朝向类（告示牌/方向方块等）：保留 AUTO 并标注实验性
    if st.contains_key("facing") || st.contains_key("rotation") || st.contains_key("orientation") {
        res.experimental = true;
        let state_json = serde_json::to_string(st).unwrap_or_else(|_| "{}".to_string());
        res.note = Some(format!(
            "朝向类状态({state_json})无法仅凭点击面保证，按 AUTO 放置，可能需实机校准"
        ));
    }

    res
}

// ──────────────────── 轻松放置协议 V3（Accurate Block Placement）────────────────────

/// 轻松放置协议 V3 编码结果。
///
/// 服务端按 `(int)(hitVec.x - blockX) - 2` 还原 `protocol_value`。
/// 因此：
/// - `cursor_x_offset = 2 + protocol_value`
/// - `cursor_x = 2.5 + protocol_value`
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct AccuratePlacementV3 {
    pub eligible: bool,
    pub protocol_value: u32,
    pub cursor_x_offset: u32,
    pub cursor_x: f64,
}

const V3_DIRECTION_ORDER: &[&str] = &["down", "up", "north", "south", "west", "east"];

const V3_DIRECTION_PROP_NAMES: &[&str] = &["facing", "horizontal_facing", "facing_hopper"];

/// Direction 3D data value 映射（down=0, up=1, north=2, south=3, west=4, east=5）。
fn v3_direction_3d(dir: &str) -> Option<u32> {
    match dir {
        "down" => Some(0),
        "up" => Some(1),
        "north" => Some(2),
        "south" => Some(3),
        "west" => Some(4),
        "east" => Some(5),
        _ => None,
    }
}

/// `PlacementHandler.WHITELISTED_PROPERTIES`。
fn v3_is_whitelisted(prop: &str) -> bool {
    matches!(
        prop,
        "inverted"
            | "open"
            | "attachment"
            | "axis"
            | "half"
            | "face"
            | "type"
            | "mode"
            | "hinge"
            | "facing"
            | "orientation"
            | "shape"
            | "copper_golem_pose"
            | "bites"
            | "delay"
            | "note"
            | "rotation"
    )
}

/// `PlacementHandler.BLACKLISTED_PROPERTIES`：永不进协议。
fn v3_is_blacklisted(prop: &str) -> bool {
    matches!(prop, "waterlogged" | "powered")
}

/// 静态属性可能值兜底表（对齐 `mc-data-26.3/data/pc/26.3/blocks.json`）。
fn v3_fallback_values(prop_name: &str) -> Option<Vec<String>> {
    let slice: &[&str] = match prop_name {
        "half" => &["top", "bottom"],
        "type" => &["top", "bottom", "double"],
        "axis" => &["x", "y", "z"],
        "mode" => &["compare", "subtract"],
        "hinge" => &["left", "right"],
        "face" => &["floor", "wall", "ceiling"],
        "attachment" => &["floor", "ceiling", "single_wall", "double_wall"],
        "shape" => &[
            "straight",
            "inner_left",
            "inner_right",
            "outer_left",
            "outer_right",
        ],
        "delay" => &["1", "2", "3", "4"],
        "rotation" => &[
            "0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14", "15",
        ],
        "open" | "inverted" => &["false", "true"],
        "bites" => &["0", "1", "2", "3", "4", "5", "6"],
        "note" => &[
            "0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14", "15",
            "16", "17", "18", "19", "20", "21", "22", "23", "24",
        ],
        _ => return None,
    };
    Some(slice.iter().map(|s| (*s).to_string()).collect())
}

/// 常见方块在 `blocks.json` 中存在特殊枚举值时（如门 `half=upper/lower`、箱子 `type=single/left/right`）
/// 的内置精准查询表，避免无外部 `blocks.json` 时取值错误。
fn v3_builtin_block_values(block_norm: &str, prop_name: &str) -> Option<Vec<String>> {
    let slice: &[&str] = if block_norm.ends_with("_door") && prop_name == "half" {
        &["upper", "lower"]
    } else if (block_norm == "chest" || block_norm == "trapped_chest") && prop_name == "type" {
        &["single", "left", "right"]
    } else if block_norm == "hopper" && prop_name == "facing" {
        &["down", "north", "south", "west", "east"]
    } else if (block_norm == "observer"
        || block_norm == "piston"
        || block_norm == "sticky_piston"
        || block_norm == "dispenser"
        || block_norm == "dropper"
        || block_norm == "barrel")
        && prop_name == "facing"
    {
        &["north", "east", "south", "west", "up", "down"]
    } else if block_norm.ends_with("_stairs")
        || block_norm.ends_with("_trapdoor")
        || block_norm.ends_with("_fence_gate")
        || block_norm == "repeater"
        || block_norm == "comparator"
        || block_norm == "lectern"
        || block_norm == "bell"
        || block_norm == "lever"
        || block_norm.ends_with("_button")
        || block_norm == "furnace"
        || block_norm == "blast_furnace"
        || block_norm == "smoker"
        || block_norm == "wall_torch"
    {
        if prop_name == "facing" {
            &["north", "south", "west", "east"]
        } else {
            return None;
        }
    } else {
        return None;
    };
    Some(slice.iter().map(|s| (*s).to_string()).collect())
}

#[derive(Debug, Clone)]
struct V3StateDef {
    name: String,
    values: Vec<String>,
    all_directions: bool,
}

type V3BlockCache = HashMap<String, Vec<V3StateDef>>;

fn v3_cache() -> &'static RwLock<V3BlockCache> {
    static CACHE: OnceLock<RwLock<V3BlockCache>> = OnceLock::new();
    CACHE.get_or_init(|| RwLock::new(HashMap::new()))
}

/// 可选：从 `mc-data-26.3/data/pc/26.3/blocks.json` 加载方块状态定义表到全局缓存。
/// 返回成功缓存的方块数量；若文件缺失或格式非法返回错误，调用方可安全忽略并回退到内置表。
pub fn load_v3_blocks_json(path: &Path) -> Result<usize, String> {
    let raw = std::fs::read_to_string(path).map_err(|e| format!("读取 blocks.json 失败: {e}"))?;
    let val: Value =
        serde_json::from_str(&raw).map_err(|e| format!("解析 blocks.json 失败: {e}"))?;
    let arr = val
        .as_array()
        .ok_or_else(|| "blocks.json 根节点不是数组".to_string())?;

    let mut next: V3BlockCache = HashMap::with_capacity(arr.len());
    for entry in arr {
        let Some(name_str) = entry.get("name").and_then(|v| v.as_str()) else {
            continue;
        };
        let norm = norm_id(name_str);
        let mut defs = Vec::new();
        if let Some(states) = entry.get("states").and_then(|v| v.as_array()) {
            for st in states {
                let Some(prop_name) = st.get("name").and_then(|v| v.as_str()) else {
                    continue;
                };
                let values: Vec<String> =
                    if let Some(vals) = st.get("values").and_then(|v| v.as_array()) {
                        vals.iter()
                            .filter_map(|v| match v {
                                Value::String(s) => Some(s.to_ascii_lowercase()),
                                Value::Bool(b) => Some(b.to_string()),
                                Value::Number(n) => Some(n.to_string()),
                                _ => None,
                            })
                            .collect()
                    } else if st.get("type").and_then(|v| v.as_str()) == Some("bool")
                        || st.get("num_values").and_then(|v| v.as_u64()) == Some(2)
                    {
                        vec!["false".to_string(), "true".to_string()]
                    } else if st.get("type").and_then(|v| v.as_str()) == Some("int") {
                        let nv = st.get("num_values").and_then(|v| v.as_u64()).unwrap_or(0);
                        (0..nv).map(|i| i.to_string()).collect()
                    } else {
                        Vec::new()
                    };
                let all_directions = !values.is_empty()
                    && values.iter().all(|v| v3_direction_3d(v).is_some());
                defs.push(V3StateDef {
                    name: prop_name.to_string(),
                    values,
                    all_directions,
                });
            }
        }
        next.insert(norm, defs);
    }
    let count = next.len();
    if let Ok(mut guard) = v3_cache().write() {
        *guard = next;
    }
    Ok(count)
}

fn v3_possible_values(block_name: &str, prop_name: &str) -> Option<Vec<String>> {
    let norm = norm_id(block_name);
    if let Ok(guard) = v3_cache().read() {
        if let Some(defs) = guard.get(&norm) {
            if let Some(st) = defs.iter().find(|d| d.name == prop_name) {
                if !st.values.is_empty() {
                    return Some(st.values.clone());
                }
            }
        }
    }
    if let Some(vals) = v3_builtin_block_values(&norm, prop_name) {
        return Some(vals);
    }
    v3_fallback_values(prop_name)
}

fn v3_first_direction_prop(block_name: &str, state: &BTreeMap<String, String>) -> Option<String> {
    let norm = norm_id(block_name);
    if let Ok(guard) = v3_cache().read() {
        if let Some(defs) = guard.get(&norm) {
            for st in defs {
                if state.contains_key(&st.name) && st.all_directions {
                    return Some(st.name.clone());
                }
            }
        }
    }
    for &k in V3_DIRECTION_PROP_NAMES {
        if state.contains_key(k) {
            return Some(k.to_string());
        }
    }
    None
}

fn v3_bits(n: usize) -> u32 {
    if n <= 1 {
        return 0;
    }
    let mut bits = 0u32;
    let mut x = n - 1;
    while x > 0 {
        bits += 1;
        x >>= 1;
    }
    bits
}

/// 轻松放置协议 V3 编码（纯函数，可直接单测）。
///
/// 规则：
/// 1. 第一个 Direction 属性：`protocol_value |= dir_3d << 1`（占 3 bit，bit0 留空）；
/// 2. 其余属性按属性名升序排序，仅保留白名单且非黑名单（`waterlogged` / `powered`），
///    按可能值列表索引依次位打包（`bits = ceil(log2(len))`）；
/// 3. 返回 `cursor_x_offset = 2 + pv`、`cursor_x = 2.5 + pv`；
///    无任何可编码属性或方向值非法时返回 `None`，调用方安全回退原行为。
pub fn encode_accurate_placement_v3(
    block_name: &str,
    state: Option<&BTreeMap<String, String>>,
) -> Option<AccuratePlacementV3> {
    let st = state?;
    if st.is_empty() {
        return None;
    }
    let norm = norm_id(block_name);
    if norm.is_empty() {
        return None;
    }

    let dir_prop = v3_first_direction_prop(&norm, st);
    let mut protocol_value: u32 = 0;
    let mut shift_amount: u32 = 1;
    let mut prop_count: usize = 0;

    if let Some(ref dp) = dir_prop {
        if dp != "vertical_direction" {
            let val = st.get(dp)?.to_ascii_lowercase();
            let dv = v3_direction_3d(&val)?;
            protocol_value |= dv << shift_amount;
            shift_amount += 3;
            prop_count += 1;
        }
    }

    // BTreeMap 已按属性名升序排列，保证与 JS `Object.keys(state).sort()` 顺序一致
    for (name, raw_val) in st {
        if dir_prop.as_deref() == Some(name.as_str()) {
            continue;
        }
        if !v3_is_whitelisted(name) || v3_is_blacklisted(name) {
            continue;
        }
        let Some(list) = v3_possible_values(&norm, name) else {
            continue;
        };
        if list.is_empty() {
            continue;
        }
        let lower_val = raw_val.to_ascii_lowercase();
        let Some(idx) = list.iter().position(|v| v == &lower_val) else {
            continue;
        };
        let bits = v3_bits(list.len());
        if shift_amount < 32 {
            protocol_value |= (idx as u32) << shift_amount;
        }
        shift_amount += bits;
        prop_count += 1;
    }

    if prop_count == 0 {
        return None;
    }

    // 保留常量引用校验：仅在需要按 3D 方向顺序过滤时使用
    let _ = V3_DIRECTION_ORDER;

    Some(AccuratePlacementV3 {
        eligible: true,
        protocol_value,
        cursor_x_offset: 2 + protocol_value,
        cursor_x: 2.5 + protocol_value as f64,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn state_of(pairs: &[(&str, &str)]) -> BTreeMap<String, String> {
        pairs
            .iter()
            .map(|(k, v)| ((*k).to_string(), (*v).to_string()))
            .collect()
    }

    #[test]
    fn test_norm_id_and_position_key() {
        assert_eq!(norm_id("minecraft:Smooth_Stone"), "smooth_stone");
        assert_eq!(norm_id("STONE"), "stone");
        assert_eq!(norm_id("  "), "");
        assert_eq!(position_key(1, -2, 3), "1,-2,3");
    }

    #[test]
    fn test_block_type_predicates() {
        assert!(is_falling_block_name("sand"));
        assert!(is_falling_block_name("minecraft:red_sand"));
        assert!(is_falling_block_name("gravel"));
        assert!(is_falling_block_name("white_concrete_powder"));
        assert!(!is_falling_block_name("stone"));
        assert!(!is_falling_block_name("dragon_egg"));
        assert!(!is_falling_block_name("pointed_dripstone"));

        assert!(is_slab_block("minecraft:oak_slab"));
        assert!(!is_slab_block("stone"));
        assert!(is_stair_block("oak_stairs"));
        assert!(!is_stair_block("oak_slab"));
        assert!(is_trapdoor_block("minecraft:oak_trapdoor"));
        assert!(!is_trapdoor_block("oak_door"));
        assert!(is_fence_gate_block("oak_fence_gate"));
        assert!(!is_fence_gate_block("oak_fence"));
    }

    #[test]
    fn test_direction_yaw() {
        assert_eq!(direction_yaw("north"), Some(0.0));
        assert_eq!(direction_yaw("south"), Some(PI));
        assert_eq!(direction_yaw("west"), Some(PI / 2.0));
        assert_eq!(direction_yaw("east"), Some(-PI / 2.0));
        assert_eq!(direction_yaw("unknown"), None);
    }

    #[test]
    fn test_printer_job_add_overwrite_and_bbox() {
        let mut job = PrinterJob::new("x");
        let n = job.add_targets(vec![
            BlockTarget::new(0, 64, 0, "minecraft:stone", None),
            BlockTarget::new(4, 66, -2, "minecraft:dirt", None),
        ]);
        assert_eq!(n, 2);
        assert_eq!(job.len(), 2);
        assert!(!job.is_empty());

        // 同坐标覆盖
        let added = job.add_target(0, 64, 0, "minecraft:oak_planks", None);
        assert!(!added);
        assert_eq!(job.len(), 2);
        let bb = job.finalize().unwrap();
        assert_eq!(
            bb,
            BoundingBox {
                min_x: 0,
                min_y: 64,
                min_z: -2,
                max_x: 4,
                max_y: 66,
                max_z: 0,
            }
        );
        assert!(job.contains(2, 65, -1));
        assert!(!job.contains(5, 65, 0));

        let t0 = job.get(0, 64, 0).unwrap();
        assert_eq!(t0.block, "oak_planks");
        assert_eq!(t0.item, "oak_planks");
    }

    #[test]
    fn test_printer_job_json_compat() {
        let mut job = PrinterJob::new("json-job");
        let payload = serde_json::json!([
            [1, 70, 2, "minecraft:oak_slab", { "type": "top" }],
            { "x": 3, "y": 70, "z": 4, "block": "minecraft:oak_stairs", "state": { "facing": "east", "half": "bottom" } }
        ]);
        assert_eq!(job.add_targets_json(&payload), 2);
        assert_eq!(job.len(), 2);
        let t = job.get(1, 70, 2).unwrap();
        assert_eq!(t.block, "oak_slab");
        assert_eq!(
            t.state.as_ref().and_then(|m| m.get("type")).map(String::as_str),
            Some("top")
        );
    }

    #[test]
    fn test_resolve_placement_slabs_and_axis() {
        assert_eq!(
            resolve_placement("oak_slab", Some(&state_of(&[("type", "bottom")]))).face,
            "UP"
        );
        assert_eq!(
            resolve_placement("minecraft:stone_slab", Some(&state_of(&[("type", "top")]))).face,
            "DOWN"
        );
        let dbl = resolve_placement("stone_slab", Some(&state_of(&[("type", "double")])));
        assert_eq!(dbl.face, "UP");
        assert_eq!(dbl.passes, 2);
        assert!(dbl.note.as_deref().unwrap_or("").contains("double"));

        assert_eq!(
            resolve_placement("oak_log", Some(&state_of(&[("axis", "y")]))).face,
            "UP"
        );
        assert_eq!(
            resolve_placement("oak_log", Some(&state_of(&[("axis", "x")]))).face,
            "EAST"
        );
        assert_eq!(
            resolve_placement("oak_log", Some(&state_of(&[("axis", "z")]))).face,
            "SOUTH"
        );
    }

    #[test]
    fn test_resolve_placement_stairs_trapdoor_fence_gate() {
        let s1 = resolve_placement(
            "minecraft:oak_stairs",
            Some(&state_of(&[("facing", "east"), ("half", "bottom")])),
        );
        assert_eq!(s1.face, "UP");
        assert!(!s1.experimental);
        assert_eq!(s1.look_yaw, direction_yaw("east"));

        let s2 = resolve_placement(
            "oak_stairs",
            Some(&state_of(&[("facing", "north"), ("half", "top")])),
        );
        assert_eq!(s2.face, "DOWN");
        assert_eq!(s2.look_yaw, direction_yaw("north"));

        let s3 = resolve_placement("oak_stairs", Some(&state_of(&[("half", "bottom")])));
        assert_eq!(s3.face, "UP");
        assert!(s3.experimental);

        for f in ["north", "east", "south", "west"] {
            let td = resolve_placement(
                "oak_trapdoor",
                Some(&state_of(&[("facing", f), ("half", "bottom")])),
            );
            assert_eq!(td.face, "UP");
            assert_eq!(td.look_yaw, direction_yaw(f));
            assert_eq!(td.look_pitch, Some(0.0));
            assert!(!td.experimental);
        }
        let td_top = resolve_placement(
            "oak_trapdoor",
            Some(&state_of(&[("facing", "north"), ("half", "top")])),
        );
        assert_eq!(td_top.face, "DOWN");
        assert_eq!(td_top.look_yaw, direction_yaw("north"));

        let td_nf = resolve_placement("oak_trapdoor", Some(&state_of(&[("half", "bottom")])));
        assert_eq!(td_nf.face, "UP");
        assert!(td_nf.look_yaw.is_none());
        assert!(td_nf.experimental);

        let fg = resolve_placement(
            "minecraft:oak_fence_gate",
            Some(&state_of(&[("facing", "south")])),
        );
        assert_eq!(fg.look_yaw, direction_yaw("south"));
        assert!(!fg.experimental);
        assert_eq!(fg.face, "AUTO");

        let fg_top = resolve_placement(
            "oak_fence_gate",
            Some(&state_of(&[("facing", "west"), ("half", "top")])),
        );
        assert_eq!(fg_top.face, "DOWN");
        assert_eq!(fg_top.look_yaw, direction_yaw("west"));

        let fg_nf = resolve_placement("oak_fence_gate", Some(&state_of(&[("half", "bottom")])));
        assert_eq!(fg_nf.face, "UP");
        assert!(fg_nf.experimental);

        // 门类不误判为 trapdoor/fence_gate
        let door = resolve_placement(
            "oak_door",
            Some(&state_of(&[("facing", "north"), ("half", "bottom")])),
        );
        assert_eq!(door.face, "AUTO");
        assert!(door.look_yaw.is_none());
        assert!(door.experimental);

        // 告示牌与普通方块
        let sign = resolve_placement("oak_sign", Some(&state_of(&[("rotation", "8")])));
        assert_eq!(sign.face, "AUTO");
        assert!(sign.experimental);

        let plain = resolve_placement("stone", None);
        assert_eq!(plain.face, "AUTO");
        assert!(!plain.experimental);
    }

    #[test]
    fn test_encode_accurate_placement_v3() {
        // 楼梯 facing=east, half=bottom, shape=straight -> 26, cursor_x=28.5
        let st = state_of(&[
            ("facing", "east"),
            ("half", "bottom"),
            ("shape", "straight"),
        ]);
        let v = encode_accurate_placement_v3("minecraft:oak_stairs", Some(&st)).unwrap();
        assert!(v.eligible);
        assert_eq!(v.protocol_value, 26);
        assert_eq!(v.cursor_x_offset, 28);
        assert_eq!(v.cursor_x, 28.5);

        // 观察者 facing=east -> 10, cursor_x=12.5
        let obs = encode_accurate_placement_v3("observer", Some(&state_of(&[("facing", "east")])))
            .unwrap();
        assert_eq!(obs.protocol_value, 10);
        assert_eq!(obs.cursor_x, 12.5);

        // 中继器 facing=north, delay=3 -> 36
        let rep = encode_accurate_placement_v3(
            "repeater",
            Some(&state_of(&[("facing", "north"), ("delay", "3")])),
        )
        .unwrap();
        assert_eq!(rep.protocol_value, 36);

        // 活板门 facing=south, half=top, open=true -> 38
        let td = encode_accurate_placement_v3(
            "oak_trapdoor",
            Some(&state_of(&[
                ("facing", "south"),
                ("half", "top"),
                ("open", "true"),
            ])),
        )
        .unwrap();
        assert_eq!(td.protocol_value, 38);

        // 无状态 / 无属性 / 非法方向 -> None
        assert!(encode_accurate_placement_v3("stone", None).is_none());
        assert!(encode_accurate_placement_v3("stone", Some(&BTreeMap::new())).is_none());
        assert!(encode_accurate_placement_v3("", None).is_none());
        assert!(encode_accurate_placement_v3(
            "oak_stairs",
            Some(&state_of(&[("facing", "diagonal")]))
        )
        .is_none());

        // 黑名单 waterlogged / powered 不参与位打包
        let st_wl = state_of(&[
            ("facing", "east"),
            ("half", "bottom"),
            ("shape", "straight"),
            ("waterlogged", "true"),
            ("powered", "true"),
        ]);
        let v_wl = encode_accurate_placement_v3("oak_stairs", Some(&st_wl)).unwrap();
        assert_eq!(v.protocol_value, v_wl.protocol_value);
    }
}
