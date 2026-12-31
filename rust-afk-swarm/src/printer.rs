//! 打印机核心状态机与调度引擎（无 I/O 纯状态机实现，方便 `bot.rs` 驱动与离线单测）。
//!
//! 完整移植自 `mineflayer-bots/printer/printer_engine.js` 与 `handlers/printer.js`，
//! 保留全部核心语义：
//! - 分块载入（`load_begin` / `load_append` / `load_commit`）
//! - 生命周期（`start` / `pause` / `resume` / `stop` / `unload` / `update_config`）
//! - 批量对账（`reconcile_batch`）、`skip_blocks`、`allow_replace`、不可替换实体方块阻塞判定
//! - 按材料分组排序（手持粘性优先 + 数量降序 + 自下而上 + 层内沿带方向贪心最近邻）
//! - S 型带状扫描与 `strip_sweep` 条带扫掠规划/推进
//! - 下落方块支撑检查、双半砖 2 passes、`accurate_placement_v3` cursor_x 编码
//! - `safe_mode` 发包节流、单格/材料冷却、状态不符上限、停滞超时收尾

use std::collections::{BTreeMap, HashMap, HashSet};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::schematic::{
    encode_accurate_placement_v3, is_falling_block_name, is_stair_block, norm_id, position_key,
    resolve_placement, AccuratePlacementV3, BlockTarget, BoundingBox, PrinterJob,
};

/// 补给容器世界整数坐标。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct BlockPos {
    pub x: i32,
    pub y: i32,
    pub z: i32,
}

/// 实读的世界方块快照（供对账与 `next_action` 回调函数返回）。
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct ObservedBlock {
    pub name: String,
    pub props: BTreeMap<String, String>,
}

impl ObservedBlock {
    pub fn air() -> Self {
        Self {
            name: "air".to_string(),
            props: BTreeMap::new(),
        }
    }

    pub fn simple(name: impl Into<String>) -> Self {
        Self {
            name: norm_id(&name.into()),
            props: BTreeMap::new(),
        }
    }

    pub fn with_props(name: impl Into<String>, props: BTreeMap<String, String>) -> Self {
        Self {
            name: norm_id(&name.into()),
            props,
        }
    }
}

/// 已完成放置增量记录（供 Python 后端实时同步画布与 DB）。
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PlacedCell {
    pub x: i32,
    pub y: i32,
    pub z: i32,
    pub block: String,
}

/// 打印引擎运行状态。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PrinterState {
    Idle,
    Loading,
    Reconciling,
    Running,
    Paused,
    Stopped,
    Completed,
    Failed,
}

impl PrinterState {
    pub fn as_str(&self) -> &'static str {
        match self {
            PrinterState::Idle => "idle",
            PrinterState::Loading => "loading",
            PrinterState::Reconciling => "reconciling",
            PrinterState::Running => "running",
            PrinterState::Paused => "paused",
            PrinterState::Stopped => "stopped",
            PrinterState::Completed => "completed",
            PrinterState::Failed => "failed",
        }
    }
}

/// 打印机配置（字段与 `handlers/printer.js` 及任务书完整对齐）。
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default, rename_all = "camelCase")]
pub struct PrinterConfig {
    pub safe_mode: bool,
    pub max_packets_per_sec: u32,
    pub range: f64,
    pub place_in_air: bool,
    pub trust_down: bool,
    pub fast_look: bool,
    pub batch_verify: bool,
    /// 轻松放置协议 V3（Litemoretica），默认关闭。
    pub accurate_placement_v3: bool,
    pub allow_replace: bool,
    pub skip_blocks: Vec<String>,
    /// 楼梯朝向策略：`"none"` | `"stand"`（兼容既有 snake_case 调用方）。
    #[serde(alias = "stair_facing_mode")]
    pub stair_facing_mode: String,
    pub dig_delay_ms: u64,
    pub state_mismatch_max: u32,
    pub supply_containers: Vec<BlockPos>,
    pub strip_sweep: bool,
    pub strip_band_radius: i32,
    pub strip_band_step: Option<i32>,
    /// 分带轴：`"auto"` | `"x"` | `"z"`。
    pub strip_band_axis: String,
    pub strip_advance: i32,
    pub reconcile_chunk: usize,
    pub fail_cooldown_ms: u64,
    pub falling_cooldown_ms: u64,
    pub missing_cooldown_ms: u64,
    pub max_place_fail_before_cooldown: u32,
    // 扩展兼容字段（对齐 printer_engine.js）
    pub band_scan: bool,
    pub band_margin: i32,
    pub strip_start_direction: i32,
    pub strip_band_center: Option<i32>,
    pub strip_stand_offset: i32,
    pub strip_move_max_offset: i32,
    pub strip_move_timeout_ms: u64,
    pub blocks_per_tick: usize,
    pub batch_size: usize,
    pub tick_interval_ms: u64,
    pub verify: bool,
    pub verify_poll_ms: u64,
    pub verify_timeout_ms: u64,
    pub verify_early_exit_ms: u64,
    pub reference_aware: bool,
    pub control_facing: bool,
    pub stall_timeout_ms: u64,
    /// 停滞动作：`"fail"` | `"skip"`。
    pub stall_action: String,
    pub max_permanent_fail: u32,
    pub auto_advance: bool,
    pub reconcile_on_start: bool,
}

impl Default for PrinterConfig {
    fn default() -> Self {
        Self {
            safe_mode: false,
            max_packets_per_sec: 40,
            range: 4.5,
            place_in_air: true,
            trust_down: false,
            fast_look: true,
            batch_verify: true,
            accurate_placement_v3: false,
            allow_replace: false,
            skip_blocks: Vec::new(),
            stair_facing_mode: "none".to_string(),
            dig_delay_ms: 120,
            state_mismatch_max: 4,
            supply_containers: Vec::new(),
            strip_sweep: false,
            strip_band_radius: 4,
            strip_band_step: None,
            strip_band_axis: "auto".to_string(),
            strip_advance: 0,
            reconcile_chunk: 4000,
            fail_cooldown_ms: 800,
            falling_cooldown_ms: 1500,
            missing_cooldown_ms: 4000,
            max_place_fail_before_cooldown: 3,
            band_scan: true,
            band_margin: 0,
            strip_start_direction: 0,
            strip_band_center: None,
            strip_stand_offset: 1,
            strip_move_max_offset: 1,
            strip_move_timeout_ms: 10000,
            blocks_per_tick: 32,
            batch_size: 16,
            tick_interval_ms: 10,
            verify: true,
            verify_poll_ms: 8,
            verify_timeout_ms: 400,
            verify_early_exit_ms: 180,
            reference_aware: true,
            control_facing: true,
            stall_timeout_ms: 20000,
            stall_action: "fail".to_string(),
            max_permanent_fail: 10,
            auto_advance: true,
            reconcile_on_start: true,
        }
    }
}

impl PrinterConfig {
    /// 范围校验与归一化（严格对齐 `handlers/printer.js` `sanitizeConfig`）。
    pub fn sanitize(&mut self) {
        if !self.range.is_finite() {
            self.range = 4.5;
        }
        self.range = self.range.clamp(1.0, 6.0);
        self.max_packets_per_sec = self.max_packets_per_sec.clamp(1, 200);
        self.strip_band_radius = self.strip_band_radius.clamp(1, 6);
        self.strip_band_step = self.strip_band_step.map(|s| s.clamp(1, 32));
        self.band_margin = self.band_margin.clamp(0, 64);
        self.strip_band_axis = match self.strip_band_axis.as_str() {
            "x" | "z" => self.strip_band_axis.clone(),
            _ => "auto".to_string(),
        };
        self.strip_start_direction = if self.strip_start_direction > 0 {
            1
        } else if self.strip_start_direction < 0 {
            -1
        } else {
            0
        };
        self.strip_stand_offset = self.strip_stand_offset.clamp(0, 2);
        self.strip_advance = self.strip_advance.clamp(0, 64);
        self.strip_move_max_offset = self.strip_move_max_offset.clamp(0, 3);
        self.strip_move_timeout_ms = self.strip_move_timeout_ms.clamp(100, 120_000);
        self.dig_delay_ms = self.dig_delay_ms.clamp(0, 5000);
        self.state_mismatch_max = self.state_mismatch_max.clamp(1, 100);
        self.reconcile_chunk = self.reconcile_chunk.clamp(1, 100_000);
        self.fail_cooldown_ms = self.fail_cooldown_ms.clamp(0, 60_000);
        self.falling_cooldown_ms = self.falling_cooldown_ms.clamp(0, 60_000);
        self.missing_cooldown_ms = self.missing_cooldown_ms.clamp(0, 120_000);
        self.max_place_fail_before_cooldown = self.max_place_fail_before_cooldown.clamp(1, 50);
        self.max_permanent_fail = self.max_permanent_fail.clamp(1, 100);
        self.blocks_per_tick = self.blocks_per_tick.clamp(1, 64);
        self.batch_size = self.batch_size.clamp(1, 64);
        self.tick_interval_ms = self.tick_interval_ms.clamp(5, 5000);
        self.verify_poll_ms = self.verify_poll_ms.clamp(1, 1000);
        self.verify_timeout_ms = self.verify_timeout_ms.clamp(1, 5000);
        self.verify_early_exit_ms = self.verify_early_exit_ms.clamp(0, 5000);
        self.stall_timeout_ms = self.stall_timeout_ms.clamp(0, 600_000);
        self.stair_facing_mode = if self.stair_facing_mode == "stand" {
            "stand".to_string()
        } else {
            "none".to_string()
        };
        self.stall_action = if self.stall_action == "skip" {
            "skip".to_string()
        } else {
            "fail".to_string()
        };
        self.skip_blocks = self
            .skip_blocks
            .iter()
            .map(|s| norm_id(s))
            .filter(|s| !s.is_empty())
            .collect();
    }
}

/// X/Z 水平 S 型扫描带定义。
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ScanBand {
    pub index: usize,
    pub x_center: i32,
    pub x0: i32,
    pub x1: i32,
    pub z0: i32,
    pub z1: i32,
    /// `+1` 沿 +Z，`-1` 沿 -Z。
    pub direction: i32,
}

/// 条带扫掠（`strip_sweep`）单条带定义。
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct StripBand {
    pub index: usize,
    /// 分带轴：`'x'` | `'z'`。
    pub band_axis: char,
    /// 行走轴：`'x'` | `'z'`。
    pub walk_axis: char,
    pub center: i32,
    pub band_lo: i32,
    pub band_hi: i32,
    pub walk_lo: i32,
    pub walk_hi: i32,
    /// `+1` 沿行走轴正向，`-1` 沿行走轴反向。
    pub direction: i32,
}

impl StripBand {
    /// 把 `(band_coord, walk_coord, y)` 映射回世界整数坐标。
    pub fn world_pos(&self, band_coord: i32, walk_coord: i32, y: i32) -> BlockPos {
        if self.band_axis == 'x' {
            BlockPos {
                x: band_coord,
                y,
                z: walk_coord,
            }
        } else {
            BlockPos {
                x: walk_coord,
                y,
                z: band_coord,
            }
        }
    }

    /// 判断目标坐标是否落在该条带范围内。
    pub fn contains_xz(&self, x: i32, z: i32) -> bool {
        let (bc, wc) = if self.band_axis == 'x' {
            (x, z)
        } else {
            (z, x)
        };
        bc >= self.band_lo && bc <= self.band_hi && wc >= self.walk_lo && wc <= self.walk_hi
    }
}

/// 有效带间距：缺省 `2R + 1`。
pub fn effective_band_step(radius: i32, step: Option<i32>) -> i32 {
    let r = radius.max(1);
    match step {
        Some(s) if s >= 1 => s,
        _ => 2 * r + 1,
    }
}

/// 计算带中心序列（确保覆盖 `[min_c, max_c]`）。
pub fn compute_band_centers(min_c: i32, max_c: i32, radius: i32, step: Option<i32>) -> Vec<i32> {
    let r = radius.max(1);
    let st = effective_band_step(r, step).max(1);
    let mut centers = Vec::new();
    let mut c = min_c + r;
    let span = (max_c - min_c).max(0);
    let mut guard = span / st + 3;
    while c - r <= max_c && guard > 0 {
        centers.push(c);
        c += st;
        guard -= 1;
    }
    if centers.is_empty() {
        centers.push(min_c + r);
    }
    centers
}

/// 规划水平 X/Z S 型扫描带。
pub fn plan_bands<'a, I>(targets: I, radius: i32, step: Option<i32>, margin: i32) -> Vec<ScanBand>
where
    I: IntoIterator<Item = &'a BlockTarget>,
{
    let mut iter = targets.into_iter();
    let Some(first) = iter.next() else {
        return Vec::new();
    };
    let (mut min_x, mut max_x) = (first.x, first.x);
    let (mut min_z, mut max_z) = (first.z, first.z);
    for t in iter {
        min_x = min_x.min(t.x);
        max_x = max_x.max(t.x);
        min_z = min_z.min(t.z);
        max_z = max_z.max(t.z);
    }
    let r = radius.max(1);
    let z0 = min_z - margin;
    let z1 = max_z + margin;
    compute_band_centers(min_x, max_x, r, step)
        .into_iter()
        .enumerate()
        .map(|(i, c)| ScanBand {
            index: i,
            x_center: c,
            x0: c - r,
            x1: c + r,
            z0,
            z1,
            direction: if i % 2 == 0 { 1 } else { -1 },
        })
        .collect()
}

/// 规划 `strip_sweep` 条带，返回 `(bands, build_y, band_axis, walk_axis)`。
pub fn compute_strip_bands<'a, I>(
    targets: I,
    radius: i32,
    step: Option<i32>,
    band_axis_opt: &str,
) -> (Vec<StripBand>, i32, char, char)
where
    I: IntoIterator<Item = &'a BlockTarget>,
{
    let collected: Vec<&BlockTarget> = targets.into_iter().collect();
    if collected.is_empty() {
        return (Vec::new(), 0, 'z', 'x');
    }
    let mut min_x = collected[0].x;
    let mut max_x = collected[0].x;
    let mut min_z = collected[0].z;
    let mut max_z = collected[0].z;
    let mut y_counts: HashMap<i32, usize> = HashMap::new();
    for t in &collected {
        min_x = min_x.min(t.x);
        max_x = max_x.max(t.x);
        min_z = min_z.min(t.z);
        max_z = max_z.max(t.z);
        *y_counts.entry(t.y).or_insert(0) += 1;
    }
    let mut build_y = collected[0].y;
    let mut best_c = 0usize;
    for (y, c) in y_counts {
        if c > best_c || (c == best_c && y < build_y) {
            best_c = c;
            build_y = y;
        }
    }
    let band_axis = match band_axis_opt {
        "x" => 'x',
        "z" => 'z',
        _ => {
            let span_x = max_x - min_x;
            let span_z = max_z - min_z;
            if span_x > span_z {
                'z'
            } else if span_z > span_x {
                'x'
            } else {
                'z'
            }
        }
    };
    let walk_axis = if band_axis == 'x' { 'z' } else { 'x' };
    let (lo, hi) = if band_axis == 'x' {
        (min_x, max_x)
    } else {
        (min_z, max_z)
    };
    let (w_lo, w_hi) = if walk_axis == 'x' {
        (min_x, max_x)
    } else {
        (min_z, max_z)
    };
    let r = radius.max(1);
    let bands = compute_band_centers(lo, hi, r, step)
        .into_iter()
        .enumerate()
        .map(|(i, c)| StripBand {
            index: i,
            band_axis,
            walk_axis,
            center: c,
            band_lo: c - r,
            band_hi: c + r,
            walk_lo: w_lo,
            walk_hi: w_hi,
            direction: if i % 2 == 0 { 1 } else { -1 },
        })
        .collect();
    (bands, build_y, band_axis, walk_axis)
}

/// 引擎统计计数。
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct PrinterStats {
    pub packets_sent: u64,
    pub batches: u64,
    pub max_batch: usize,
    pub verified_batches: u64,
}

/// 状态机对外输出的下一步原子动作。
#[derive(Debug, Clone, PartialEq)]
pub enum PrinterTickAction {
    /// 当前无可执行动作（如未启动、暂停中、或目标均在冷却）。
    Idle,
    /// 需要等待指定毫秒（如 `safe_mode` 发包节流或短冷却）。
    Wait { ms: u64 },
    /// 需要移动（条带扫掠推进、楼梯站位、或自动靠近）。
    MoveTo {
        x: i32,
        y: i32,
        z: i32,
        max_offset: i32,
        timeout_ms: u64,
        reason: String,
    },
    /// `allow_replace` 模式下先挖除错误实体方块。
    Dig {
        x: i32,
        y: i32,
        z: i32,
        expected: String,
        found: String,
        delay_ms: u64,
    },
    /// 切换手持物品（缺失时由上层触发补给并回调 `on_missing_item`）。
    SelectItem { item: String },
    /// 发送放置方块动作（含双半砖 pass 序号及可选 V3 编码）。
    Place {
        x: i32,
        y: i32,
        z: i32,
        block: String,
        item: String,
        face: String,
        look_yaw: Option<f32>,
        look_pitch: Option<f32>,
        passes: u8,
        pass_index: u8,
        ref_self: bool,
        trust_down: bool,
        place_in_air: bool,
        force_look_ignore: bool,
        accurate_v3: Option<AccuratePlacementV3>,
    },
    /// 批量校验刚发出的待确认目标。
    BatchVerify {
        targets: Vec<BlockPos>,
        timeout_ms: u64,
        poll_ms: u64,
        early_exit_ms: u64,
    },
    /// 所有目标已完成。
    Completed,
    /// 任务失败（如停滞超时）。
    Failed { reason: String },
}

/// 批量对账单条观测记录。
#[derive(Debug, Clone)]
pub struct ReconcileEntry {
    pub x: i32,
    pub y: i32,
    pub z: i32,
    pub observed: ObservedBlock,
}

/// 批量对账汇总。
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ReconcileSummary {
    pub matched: usize,
    pub mismatched: usize,
    pub skipped: usize,
}

/// 批量校验回写结果。
#[derive(Debug, Clone)]
pub struct VerifyEntry {
    pub x: i32,
    pub y: i32,
    pub z: i32,
    pub ok: bool,
    pub observed: Option<ObservedBlock>,
}

/// 纯状态机打印机引擎。
pub struct PrinterEngine {
    pub config: PrinterConfig,
    pub state: PrinterState,
    pub job_id: Option<String>,
    job: Option<PrinterJob>,
    staging_job: Option<PrinterJob>,
    remaining: HashMap<String, BlockTarget>,
    section_index: HashMap<(i32, i32, i32), HashSet<String>>,
    placed_queue: Vec<PlacedCell>,
    cooldowns: HashMap<String, u64>,
    item_cooldowns: HashMap<String, u64>,
    fail_count: HashMap<String, u32>,
    state_mismatch: HashMap<String, u32>,
    /// 对账发现的错误实体方块（`allow_replace=true` 时优先挖除）。
    mismatched_dig_queue: HashSet<String>,
    /// 已发包但待批量校验的目标键（`batch_verify=true` 时使用）。
    pending_verify: Vec<String>,
    /// 双半砖第一遍完成后等待第二遍合并的键。
    double_slab_second_pass: HashSet<String>,
    missing: HashMap<String, u32>,
    failed: HashMap<String, String>,
    skipped: HashMap<String, String>,
    total: usize,
    done_count: usize,
    started_at_ms: Option<u64>,
    paused_at_ms: Option<u64>,
    last_now_ms: u64,
    next_packet_at_ms: u64,
    stall_sig: Option<usize>,
    stall_ref_ms: u64,
    stats: PrinterStats,
    bands: Vec<ScanBand>,
    band_done: HashSet<usize>,
    key_band: HashMap<String, usize>,
    band_remaining: Vec<usize>,
    strips: Vec<StripBand>,
    strip_done: HashSet<usize>,
    strip_cursor: usize,
    strip_build_y: i32,
    last_bot_pos: Option<(f64, f64, f64)>,
}

impl Default for PrinterEngine {
    fn default() -> Self {
        Self::new(PrinterConfig::default())
    }
}

impl PrinterEngine {
    pub fn new(mut config: PrinterConfig) -> Self {
        config.sanitize();
        Self {
            config,
            state: PrinterState::Idle,
            job_id: None,
            job: None,
            staging_job: None,
            remaining: HashMap::new(),
            section_index: HashMap::new(),
            placed_queue: Vec::new(),
            cooldowns: HashMap::new(),
            item_cooldowns: HashMap::new(),
            fail_count: HashMap::new(),
            state_mismatch: HashMap::new(),
            mismatched_dig_queue: HashSet::new(),
            pending_verify: Vec::new(),
            double_slab_second_pass: HashSet::new(),
            missing: HashMap::new(),
            failed: HashMap::new(),
            skipped: HashMap::new(),
            total: 0,
            done_count: 0,
            started_at_ms: None,
            paused_at_ms: None,
            last_now_ms: 0,
            next_packet_at_ms: 0,
            stall_sig: None,
            stall_ref_ms: 0,
            stats: PrinterStats::default(),
            bands: Vec::new(),
            band_done: HashSet::new(),
            key_band: HashMap::new(),
            band_remaining: Vec::new(),
            strips: Vec::new(),
            strip_done: HashSet::new(),
            strip_cursor: 0,
            strip_build_y: 0,
            last_bot_pos: None,
        }
    }

    // ────────────────────────────── 分块载入与生命周期 ──────────────────────────────

    /// 开始分块载入新任务。
    pub fn load_begin(&mut self, name: impl Into<String>) -> Result<(), String> {
        if matches!(
            self.state,
            PrinterState::Running | PrinterState::Paused | PrinterState::Reconciling
        ) {
            return Err(format!(
                "当前引擎正在 {}，请先 stop 再重新载入",
                self.state.as_str()
            ));
        }
        self.staging_job = Some(PrinterJob::new(name));
        self.state = PrinterState::Loading;
        Ok(())
    }

    /// 向暂存任务追加一批强类型目标，返回暂存总条数。
    pub fn load_append<I>(&mut self, targets: I) -> Result<usize, String>
    where
        I: IntoIterator<Item = BlockTarget>,
    {
        if self.staging_job.is_none() {
            self.load_begin("printer-job")?;
        }
        let job = self.staging_job.as_mut().expect("staging job initialized");
        job.add_targets(targets);
        Ok(job.len())
    }

    /// 向暂存任务追加 JSON 数组目标，返回本次新增/处理的条数。
    pub fn load_append_json(&mut self, targets: &Value) -> Result<usize, String> {
        if self.staging_job.is_none() {
            self.load_begin("printer-job")?;
        }
        let job = self.staging_job.as_mut().expect("staging job initialized");
        Ok(job.add_targets_json(targets))
    }

    /// 提交并冻结暂存任务，装载进引擎。
    pub fn load_commit(&mut self, config_override: Option<PrinterConfig>) -> Result<Value, String> {
        if matches!(
            self.state,
            PrinterState::Running | PrinterState::Paused | PrinterState::Reconciling
        ) {
            return Err(format!(
                "当前引擎正在 {}，请先 stop 再提交任务",
                self.state.as_str()
            ));
        }
        let mut job = self
            .staging_job
            .take()
            .ok_or_else(|| "无待提交的暂存任务（请先 load_begin / load_append）".to_string())?;
        job.finalize();
        if let Some(mut cfg) = config_override {
            cfg.sanitize();
            self.config = cfg;
        }
        self.install_job(job);
        Ok(self.status_json())
    }

    /// 直接载入完整 `PrinterJob`（便捷方法）。
    pub fn load_job(&mut self, mut job: PrinterJob) -> Result<Value, String> {
        if matches!(
            self.state,
            PrinterState::Running | PrinterState::Paused | PrinterState::Reconciling
        ) {
            return Err(format!(
                "当前引擎正在 {}，请先 stop 再重新载入",
                self.state.as_str()
            ));
        }
        job.finalize();
        self.staging_job = None;
        self.install_job(job);
        Ok(self.status_json())
    }

    fn install_job(&mut self, job: PrinterJob) {
        self.remaining.clear();
        self.section_index.clear();
        self.placed_queue.clear();
        self.cooldowns.clear();
        self.item_cooldowns.clear();
        self.fail_count.clear();
        self.state_mismatch.clear();
        self.mismatched_dig_queue.clear();
        self.pending_verify.clear();
        self.double_slab_second_pass.clear();
        self.missing.clear();
        self.failed.clear();
        self.skipped.clear();
        self.done_count = 0;
        self.started_at_ms = None;
        self.paused_at_ms = None;
        self.next_packet_at_ms = 0;
        self.stall_sig = None;
        self.stall_ref_ms = 0;
        self.stats = PrinterStats::default();
        self.strip_cursor = 0;

        for (k, t) in &job.targets {
            self.remaining.insert(k.clone(), t.clone());
            self.index_add(t, k);
        }
        self.total = self.remaining.len();
        self.job_id = Some(job.name.clone());
        self.job = Some(job);
        self.recompute_bands();
        self.recompute_strips();
        self.state = PrinterState::Idle;
    }

    /// 启动打印任务。若需要启动对账且尚未完成，进入 `Reconciling` 或直接进入 `Running`。
    pub fn start(&mut self, now_ms: u64) -> Result<Value, String> {
        self.last_now_ms = now_ms;
        if self.job.is_none() {
            return Err("尚未载入任务（请先 load_commit）".to_string());
        }
        if self.total == 0 || self.remaining.is_empty() {
            self.state = PrinterState::Completed;
            return Ok(self.status_json());
        }
        if matches!(
            self.state,
            PrinterState::Running | PrinterState::Reconciling
        ) {
            return Ok(self.status_json());
        }
        self.started_at_ms = Some(now_ms);
        self.paused_at_ms = None;
        self.stall_sig = Some(self.progress_sig());
        self.stall_ref_ms = now_ms;
        if self.config.strip_sweep {
            self.config.auto_advance = false;
        }
        self.state = if self.config.reconcile_on_start && self.done_count == 0 {
            PrinterState::Reconciling
        } else {
            PrinterState::Running
        };
        Ok(self.status_json())
    }

    /// 结束启动对账阶段并进入 `Running`（若已全部匹配则直接 `Completed`）。
    pub fn finish_reconcile(&mut self, now_ms: u64) {
        self.last_now_ms = now_ms;
        if self.state == PrinterState::Reconciling {
            if self.remaining.is_empty() {
                self.state = PrinterState::Completed;
            } else {
                self.state = PrinterState::Running;
                self.stall_sig = Some(self.progress_sig());
                self.stall_ref_ms = now_ms;
            }
        }
    }

    /// 暂停打印。
    pub fn pause(&mut self, now_ms: u64) -> Value {
        self.last_now_ms = now_ms;
        if matches!(
            self.state,
            PrinterState::Running | PrinterState::Reconciling
        ) {
            self.state = PrinterState::Paused;
            self.paused_at_ms = Some(now_ms);
        }
        self.status_json()
    }

    /// 恢复打印，暂停时长不计入停滞超时。
    pub fn resume(&mut self, now_ms: u64) -> Value {
        self.last_now_ms = now_ms;
        if self.state == PrinterState::Paused {
            self.state = PrinterState::Running;
            if let Some(paused_at) = self.paused_at_ms.take() {
                let dur = now_ms.saturating_sub(paused_at);
                self.stall_ref_ms = self.stall_ref_ms.saturating_add(dur).min(now_ms);
            } else {
                self.stall_ref_ms = now_ms;
            }
        }
        self.status_json()
    }

    /// 停止任务（保留统计与状态快照）。
    pub fn stop(&mut self) -> Value {
        if matches!(
            self.state,
            PrinterState::Running
                | PrinterState::Paused
                | PrinterState::Reconciling
                | PrinterState::Loading
        ) {
            self.state = PrinterState::Stopped;
        }
        self.pending_verify.clear();
        self.status_json()
    }

    /// 卸载当前任务并重置引擎。
    pub fn unload(&mut self) {
        let cfg = self.config.clone();
        *self = Self::new(cfg);
    }

    /// 运行时更新配置（重新校验范围，并按需刷新条带规划）。
    pub fn update_config(&mut self, mut cfg: PrinterConfig) -> Value {
        let reband = cfg.strip_sweep != self.config.strip_sweep
            || cfg.strip_band_radius != self.config.strip_band_radius
            || cfg.strip_band_step != self.config.strip_band_step
            || cfg.strip_band_axis != self.config.strip_band_axis
            || cfg.band_scan != self.config.band_scan
            || cfg.band_margin != self.config.band_margin
            || cfg.strip_band_center != self.config.strip_band_center
            || cfg.strip_start_direction != self.config.strip_start_direction;
        cfg.sanitize();
        self.config = cfg;
        if reband && self.job.is_some() {
            self.recompute_bands();
            self.recompute_strips();
        }
        self.status_json()
    }

    // ────────────────────────────── 对账与进度维护 ──────────────────────────────

    /// 批量世界对账：
    /// - 命中 `skip_blocks` -> 直接标记 skipped
    /// - 与目标状态匹配 -> 标记已完成（启动对账默认 `record_placed=false`，避免污染增量同步队列）
    /// - 为非空气/非液体/不可替换的错误实体方块：
    ///   - `allow_replace=true` -> 加入待挖队列
    ///   - `allow_replace=false` -> 记录为失败 `blocked_by(...)`
    pub fn reconcile_batch(
        &mut self,
        entries: &[ReconcileEntry],
        record_placed: bool,
    ) -> ReconcileSummary {
        let mut summary = ReconcileSummary::default();
        for entry in entries {
            let key = position_key(entry.x, entry.y, entry.z);
            let Some(target) = self.remaining.get(&key).cloned() else {
                continue;
            };
            if self.is_skipped_block(&target.block) {
                self.mark_skipped(&key, Some("skip_blocks"));
                summary.skipped += 1;
                continue;
            }
            if matches_target(&target, &entry.observed) {
                self.mark_placed(&key, record_placed);
                summary.matched += 1;
                continue;
            }
            if !is_air_like(&entry.observed.name)
                && !is_liquid(&entry.observed.name)
                && !is_replaceable(&entry.observed.name)
                && norm_id(&entry.observed.name) != norm_id(&target.block)
            {
                if self.config.allow_replace {
                    self.mismatched_dig_queue.insert(key);
                } else {
                    self.failed.insert(
                        key.clone(),
                        format!("blocked_by({})", norm_id(&entry.observed.name)),
                    );
                    self.remaining.remove(&key);
                    self.index_remove(&target, &key);
                    self.note_band_key(&key);
                }
                summary.mismatched += 1;
            }
        }
        if self.remaining.is_empty() && self.total > 0 {
            self.state = PrinterState::Completed;
        }
        summary
    }

    // ────────────────────────────── 核心动作调度 ──────────────────────────────

    /// 计算下一步原子动作（纯状态机，无 I/O）。
    pub fn next_action<F>(
        &mut self,
        now_ms: u64,
        bot_pos: (f64, f64, f64),
        held_item: Option<&str>,
        mut read_block: F,
    ) -> PrinterTickAction
    where
        F: FnMut(i32, i32, i32) -> ObservedBlock,
    {
        self.last_now_ms = now_ms;
        self.last_bot_pos = Some(bot_pos);

        if self.state == PrinterState::Reconciling {
            self.finish_reconcile(now_ms);
        }
        if self.state == PrinterState::Completed {
            return PrinterTickAction::Completed;
        }
        if self.state == PrinterState::Failed {
            return PrinterTickAction::Failed {
                reason: "printer_failed".to_string(),
            };
        }
        if self.state != PrinterState::Running {
            return PrinterTickAction::Idle;
        }

        if self.remaining.is_empty() {
            self.state = PrinterState::Completed;
            return PrinterTickAction::Completed;
        }

        // verify=true 时（无论 batch_verify 开关）都要世界读回校验，不能直接计完成
        if self.config.verify && !self.pending_verify.is_empty() {
            let max_batch = if self.config.batch_verify { self.effective_batch_size() } else { 1 };
            if !self.config.batch_verify
                || self.pending_verify.len() >= max_batch
                || !self.has_immediate_candidate(now_ms, bot_pos)
            {
                let targets: Vec<BlockPos> = self
                    .pending_verify
                    .iter()
                    .filter_map(|k| self.remaining.get(k))
                    .map(|t| BlockPos {
                        x: t.x,
                        y: t.y,
                        z: t.z,
                    })
                    .take(max_batch)
                    .collect();
                if !targets.is_empty() {
                    return PrinterTickAction::BatchVerify {
                        targets,
                        timeout_ms: self.config.verify_timeout_ms,
                        poll_ms: self.config.verify_poll_ms,
                        early_exit_ms: self.config.verify_early_exit_ms,
                    };
                }
                self.pending_verify.clear();
            }
        }

        // 停滞超时检测
        let sig = self.progress_sig();
        if self.stall_sig != Some(sig) {
            self.stall_sig = Some(sig);
            self.stall_ref_ms = now_ms;
        } else if self.config.stall_timeout_ms > 0
            && now_ms.saturating_sub(self.stall_ref_ms) >= self.config.stall_timeout_ms
        {
            return self.handle_stall(bot_pos);
        }

        // safe_mode 发包节流
        if self.config.safe_mode && now_ms < self.next_packet_at_ms {
            return PrinterTickAction::Wait {
                ms: self.next_packet_at_ms - now_ms,
            };
        }

        // 收集当前交互范围内候选
        let candidates = self.collect_candidates(now_ms, bot_pos, &mut read_block);
        if self.remaining.is_empty() {
            self.state = PrinterState::Completed;
            return PrinterTickAction::Completed;
        }

        if candidates.is_empty() {
            // 条带扫掠推进
            if self.config.strip_sweep {
                if let Some(mv) = self.next_strip_move(bot_pos) {
                    return mv;
                }
            }
            // 普通模式自动靠近
            if self.config.auto_advance {
                if let Some(mv) = self.next_advance_move(bot_pos) {
                    return mv;
                }
            }
            if let Some(wait_ms) = self.min_local_cooldown_wait_ms(now_ms, bot_pos, 450) {
                return PrinterTickAction::Wait { ms: wait_ms };
            }
            return PrinterTickAction::Idle;
        }

        let ordered = self.order_candidates(candidates, bot_pos, held_item);
        for (key, _dist) in ordered {
            let Some(target) = self.remaining.get(&key).cloned() else {
                continue;
            };
            // reference_aware 检查（批内不阻塞无依赖方块）
            if self.config.reference_aware && !self.placement_ready(&target, &mut read_block) {
                continue;
            }
            // 下落方块支撑检查
            if is_falling_block_name(&target.block) {
                let below = read_block(target.x, target.y - 1, target.z);
                if is_air_like(&below.name) || is_liquid(&below.name) {
                    self.set_cooldown(&key, now_ms, self.config.falling_cooldown_ms);
                    continue;
                }
            }

            let cur = read_block(target.x, target.y, target.z);
            if matches_target(&target, &cur) {
                self.mark_placed(&key, true);
                if self.remaining.is_empty() {
                    self.state = PrinterState::Completed;
                    return PrinterTickAction::Completed;
                }
                continue;
            }

            // 错误实体方块：allow_replace 先挖后放，否则判阻塞失败
            if !is_air_like(&cur.name)
                && !is_liquid(&cur.name)
                && !is_replaceable(&cur.name)
                && norm_id(&cur.name) != norm_id(&target.block)
            {
                if self.config.allow_replace {
                    self.mismatched_dig_queue.insert(key.clone());
                    return PrinterTickAction::Dig {
                        x: target.x,
                        y: target.y,
                        z: target.z,
                        expected: target.block,
                        found: norm_id(&cur.name),
                        delay_ms: self.config.dig_delay_ms,
                    };
                } else {
                    self.failed
                        .insert(key.clone(), format!("blocked_by({})", norm_id(&cur.name)));
                    self.remaining.remove(&key);
                    self.index_remove(&target, &key);
                    self.note_band_key(&key);
                    continue;
                }
            }

            // 备料检查
            let want_item = norm_id(target.effective_item());
            let held_norm = held_item.map(norm_id).unwrap_or_default();
            if held_norm != want_item {
                return PrinterTickAction::SelectItem { item: want_item };
            }

            // 解析放置计划
            let mut plan = resolve_placement(&target.block, target.state.as_ref());
            if !self.config.control_facing && is_stair_block(&target.block) {
                plan.face = "AUTO".to_string();
                plan.look_yaw = None;
                plan.look_pitch = None;
            }

            // 楼梯站位策略
            if self.config.stair_facing_mode == "stand" && is_stair_block(&target.block) {
                if let Some(facing) = target.state.as_ref().and_then(|s| s.get("facing")) {
                    if let Some(stand) = stair_stand_cell(target.x, target.y, target.z, facing) {
                        let near = (bot_pos.0 - (stand.x as f64 + 0.5)).abs() < 0.9
                            && (bot_pos.2 - (stand.z as f64 + 0.5)).abs() < 0.9
                            && (bot_pos.1 - stand.y as f64).abs() < 1.8;
                        if !near && self.stair_stand_cell_valid(&stand, &target, &mut read_block) {
                            return PrinterTickAction::MoveTo {
                                x: stand.x,
                                y: stand.y,
                                z: stand.z,
                                max_offset: 1,
                                timeout_ms: 4000,
                                reason: "stair_stand".to_string(),
                            };
                        }
                    }
                }
            }

            // 双半砖 pass 规划
            let (passes, pass_index, ref_self) = if plan.passes == 2 {
                let cur_is_single_slab = norm_id(&cur.name) == norm_id(&target.block)
                    && cur.props.get("type").map(String::as_str) != Some("double")
                    && cur.props.contains_key("type");
                if cur_is_single_slab || self.double_slab_second_pass.contains(&key) {
                    (2, 1, true)
                } else {
                    (2, 0, false)
                }
            } else {
                (1, 0, false)
            };

            let force_look_ignore =
                self.config.fast_look && plan.look_yaw.is_none() && !is_stair_block(&target.block);
            let accurate_v3 = if self.config.accurate_placement_v3 {
                encode_accurate_placement_v3(&target.block, target.state.as_ref())
            } else {
                None
            };

            // 更新节流与发包统计
            self.stats.packets_sent += 1;
            if self.config.safe_mode {
                let interval = (1000.0 / self.config.max_packets_per_sec.max(1) as f64).ceil() as u64;
                let base = now_ms.max(self.next_packet_at_ms);
                self.next_packet_at_ms = base + interval;
            }

            return PrinterTickAction::Place {
                x: target.x,
                y: target.y,
                z: target.z,
                block: target.block,
                item: want_item,
                face: plan.face,
                look_yaw: plan.look_yaw,
                look_pitch: plan.look_pitch,
                passes,
                pass_index,
                ref_self,
                trust_down: self.config.trust_down,
                place_in_air: self.config.place_in_air,
                force_look_ignore,
                accurate_v3,
            };
        }

        PrinterTickAction::Idle
    }

    // ────────────────────────────── 结果回写 ──────────────────────────────

    /// 回写单格放置发包结果。
    pub fn on_place_result(
        &mut self,
        x: i32,
        y: i32,
        z: i32,
        success: bool,
        error: Option<&str>,
        now_ms: u64,
    ) {
        self.last_now_ms = now_ms;
        let key = position_key(x, y, z);
        if !self.remaining.contains_key(&key) {
            return;
        }
        if !success {
            let err_str = error.unwrap_or("place_failed");
            let fail = self.fail_count.get(&key).copied().unwrap_or(0) + 1;
            self.fail_count.insert(key.clone(), fail);
            if err_str.contains("下落方块无支撑") {
                self.set_cooldown(&key, now_ms, self.config.falling_cooldown_ms);
            } else if fail >= self.config.max_place_fail_before_cooldown {
                self.set_cooldown(&key, now_ms, self.config.fail_cooldown_ms * 3);
            } else {
                self.set_cooldown(&key, now_ms, self.config.fail_cooldown_ms);
            }
            if fail >= self.config.max_permanent_fail {
                if let Some(t) = self.remaining.remove(&key) {
                    self.index_remove(&t, &key);
                    self.failed.insert(key.clone(), err_str.to_string());
                    self.note_band_key(&key);
                }
                self.double_slab_second_pass.remove(&key);
                self.pending_verify.retain(|k| k != &key);
            }
            if self.remaining.is_empty() && self.total > 0 {
                self.state = PrinterState::Completed;
            }
            return;
        }

        // 双半砖检测：若第一遍成功，先标记进入第二遍合并
        if let Some(t) = self.remaining.get(&key) {
            let plan = resolve_placement(&t.block, t.state.as_ref());
            if plan.passes == 2 && !self.double_slab_second_pass.contains(&key) {
                self.double_slab_second_pass.insert(key);
                return;
            }
        }
        self.double_slab_second_pass.remove(&key);

        if !self.config.verify {
            self.mark_placed(&key, true);
            if self.remaining.is_empty() {
                self.state = PrinterState::Completed;
            }
        } else if !self.pending_verify.contains(&key) {
            // verify=true 必须经过世界读回校验（batch_verify=false 时单块校验）
            self.pending_verify.push(key);
        }
    }

    /// 回写挖除结果。
    pub fn on_dig_result(
        &mut self,
        x: i32,
        y: i32,
        z: i32,
        success: bool,
        error: Option<&str>,
        now_ms: u64,
    ) {
        self.last_now_ms = now_ms;
        let key = position_key(x, y, z);
        self.mismatched_dig_queue.remove(&key);
        if !success {
            let fail = self.fail_count.get(&key).copied().unwrap_or(0) + 1;
            self.fail_count.insert(key.clone(), fail);
            self.set_cooldown(&key, now_ms, self.config.fail_cooldown_ms);
            if fail >= self.config.max_permanent_fail {
                if let Some(t) = self.remaining.remove(&key) {
                    self.index_remove(&t, &key);
                    self.failed
                        .insert(key.clone(), error.unwrap_or("dig_failed").to_string());
                    self.note_band_key(&key);
                }
            }
        }
    }

    /// 回写材料缺失事件，对该材料整组设置冷却。
    pub fn on_missing_item(&mut self, item: &str, now_ms: u64) {
        self.last_now_ms = now_ms;
        let norm = norm_id(item);
        if norm.is_empty() {
            return;
        }
        *self.missing.entry(norm.clone()).or_insert(0) += 1;
        self.item_cooldowns
            .insert(norm, now_ms.saturating_add(self.config.missing_cooldown_ms));
    }

    /// 回写批量校验结果，返回本批确认完成的格数。
    pub fn on_batch_verify(&mut self, results: &[VerifyEntry], now_ms: u64) -> usize {
        self.last_now_ms = now_ms;
        if results.is_empty() {
            return 0;
        }
        self.stats.batches += 1;
        self.stats.verified_batches += 1;
        if results.len() > self.stats.max_batch {
            self.stats.max_batch = results.len();
        }
        let mut confirmed = 0usize;
        for entry in results {
            let key = position_key(entry.x, entry.y, entry.z);
            self.pending_verify.retain(|k| k != &key);
            let Some(target) = self.remaining.get(&key).cloned() else {
                continue;
            };
            if entry.ok {
                self.mark_placed(&key, true);
                confirmed += 1;
                continue;
            }
            if let Some(ref obs) = entry.observed {
                if norm_id(&obs.name) == norm_id(&target.block) {
                    let mc = self.state_mismatch.get(&key).copied().unwrap_or(0) + 1;
                    self.state_mismatch.insert(key.clone(), mc);
                    if mc >= self.config.state_mismatch_max {
                        let st_json = target
                            .state
                            .as_ref()
                            .and_then(|s| serde_json::to_string(s).ok())
                            .unwrap_or_else(|| "{}".to_string());
                        self.failed
                            .insert(key.clone(), format!("state_mismatch({st_json})"));
                        self.remaining.remove(&key);
                        self.index_remove(&target, &key);
                        self.note_band_key(&key);
                        continue;
                    }
                }
            }
            self.set_cooldown(&key, now_ms, self.config.fail_cooldown_ms);
            let fail = self.fail_count.get(&key).copied().unwrap_or(0) + 1;
            self.fail_count.insert(key, fail);
        }
        if self.remaining.is_empty() && self.total > 0 {
            self.state = PrinterState::Completed;
        }
        confirmed
    }

    /// 清除缺失材料缓存与整组冷却（`items=None` 或空切片时全清）。
    pub fn clear_missing(&mut self, items: Option<&[String]>) {
        let Some(list) = items else {
            self.missing.clear();
            self.item_cooldowns.clear();
            return;
        };
        if list.is_empty() {
            self.missing.clear();
            self.item_cooldowns.clear();
            return;
        }
        for raw in list {
            let k = norm_id(raw);
            self.missing.remove(&k);
            self.item_cooldowns.remove(&k);
        }
    }

    /// 取出并清空最近确认完成的放置增量队列。
    pub fn drain_placed(&mut self, limit: usize) -> Vec<PlacedCell> {
        if self.placed_queue.is_empty() {
            return Vec::new();
        }
        let n = limit.max(1);
        if self.placed_queue.len() <= n {
            std::mem::take(&mut self.placed_queue)
        } else {
            self.placed_queue.drain(..n).collect()
        }
    }

    // ────────────────────────────── 状态快照 ──────────────────────────────

    /// 生成对齐 `printer_status` 契约的 JSON 快照。
    pub fn status_json(&self) -> Value {
        let elapsed_sec = self
            .started_at_ms
            .map(|s| self.last_now_ms.saturating_sub(s) as f64 / 1000.0)
            .unwrap_or(0.0);
        let rate_per_sec = if elapsed_sec > 0.0 {
            self.done_count as f64 / elapsed_sec
        } else {
            0.0
        };
        let progress = if self.total > 0 {
            ((self.done_count + self.skipped.len()) as f64 / self.total as f64).min(1.0)
        } else {
            0.0
        };
        let bbox = self.job.as_ref().and_then(|j| j.bbox());
        let missing_arr: Vec<Value> = self
            .missing
            .iter()
            .map(|(item, count)| json!({ "item": item, "count": count }))
            .collect();
        let current_band = self
            .last_bot_pos
            .and_then(|(px, _, _)| self.band_for_x(px.floor() as i32))
            .map(|b| json!([b.x0, b.z0, b.x1, b.z1]));
        let action = self.action_label();

        json!({
            "state": self.state.as_str(),
            "job_id": self.job_id,
            "jobId": self.job_id,
            "name": self.job.as_ref().map(|j| j.name.as_str()),
            "total": self.total,
            "done": self.done_count,
            "remaining": self.remaining.len(),
            "failed": self.failed.len(),
            "skipped": self.skipped.len(),
            "missing": missing_arr,
            "packets_sent": self.stats.packets_sent,
            "progress": (progress * 10000.0).round() / 10000.0,
            "ratePerSec": (rate_per_sec * 1000.0).round() / 1000.0,
            "elapsedSec": (elapsed_sec * 10.0).round() / 10.0,
            "current_band": current_band,
            "bands_total": self.bands.len(),
            "bands_done": self.band_done.len(),
            "strip_mode": self.config.strip_sweep,
            "strips_total": self.strips.len(),
            "strips_done": self.strip_done.len(),
            "bbox": bbox,
            "bounds": bbox,
            "action": action,
            "stats": {
                "packetsSent": self.stats.packets_sent,
                "batches": self.stats.batches,
                "maxBatch": self.stats.max_batch,
                "verifiedBatches": self.stats.verified_batches,
            },
        })
    }

    // ────────────────────────────── 只读辅助访问器 ──────────────────────────────

    pub fn strips(&self) -> &[StripBand] {
        &self.strips
    }

    pub fn remaining_len(&self) -> usize {
        self.remaining.len()
    }

    pub fn done_count(&self) -> usize {
        self.done_count
    }

    pub fn failed_len(&self) -> usize {
        self.failed.len()
    }

    pub fn skipped_len(&self) -> usize {
        self.skipped.len()
    }

    // ────────────────────────────── 内部实现 ──────────────────────────────

    fn action_label(&self) -> &'static str {
        match self.state {
            PrinterState::Running | PrinterState::Reconciling => {
                if !self.missing.is_empty() {
                    "restocking"
                } else {
                    "building"
                }
            }
            PrinterState::Paused | PrinterState::Idle | PrinterState::Loading => "waiting",
            PrinterState::Stopped | PrinterState::Failed => "offline",
            PrinterState::Completed => "waiting",
        }
    }

    fn progress_sig(&self) -> usize {
        self.done_count + self.skipped.len() + self.failed.len()
    }

    fn effective_batch_size(&self) -> usize {
        self.config.batch_size.max(1)
    }

    fn recompute_bands(&mut self) {
        self.bands.clear();
        self.band_done.clear();
        self.key_band.clear();
        self.band_remaining.clear();
        if !self.config.band_scan {
            return;
        }
        let Some(ref job) = self.job else {
            return;
        };
        self.bands = plan_bands(
            job.targets.values(),
            self.config.strip_band_radius,
            self.config.strip_band_step,
            self.config.band_margin,
        );
        self.band_remaining = vec![0; self.bands.len()];
        for (k, t) in &job.targets {
            if let Some(b) = self.bands.iter().find(|b| b.x0 <= t.x && t.x <= b.x1) {
                self.key_band.insert(k.clone(), b.index);
                self.band_remaining[b.index] += 1;
            }
        }
    }

    fn recompute_strips(&mut self) {
        self.strips.clear();
        self.strip_done.clear();
        self.strip_cursor = 0;
        self.strip_build_y = 0;
        if !self.config.strip_sweep {
            return;
        }
        let Some(ref job) = self.job else {
            return;
        };
        if job.is_empty() {
            return;
        }
        let explicit_dir = self.config.strip_start_direction;
        if (explicit_dir == 1 || explicit_dir == -1) && self.config.strip_band_center.is_some() {
            let center = self.config.strip_band_center.unwrap();
            let band_axis = match self.config.strip_band_axis.as_str() {
                "x" => 'x',
                "z" => 'z',
                _ => 'z',
            };
            let walk_axis = if band_axis == 'x' { 'z' } else { 'x' };
            let (mut min_x, mut max_x) = (i32::MAX, i32::MIN);
            let (mut min_z, mut max_z) = (i32::MAX, i32::MIN);
            let mut y_counts: HashMap<i32, usize> = HashMap::new();
            for t in job.targets.values() {
                min_x = min_x.min(t.x);
                max_x = max_x.max(t.x);
                min_z = min_z.min(t.z);
                max_z = max_z.max(t.z);
                *y_counts.entry(t.y).or_insert(0) += 1;
            }
            let build_y = y_counts
                .into_iter()
                .max_by_key(|(_, c)| *c)
                .map(|(y, _)| y)
                .unwrap_or(0);
            let (b_lo, b_hi, w_lo, w_hi) = if band_axis == 'x' {
                (min_x, max_x, min_z, max_z)
            } else {
                (min_z, max_z, min_x, max_x)
            };
            self.strips.push(StripBand {
                index: 0,
                band_axis,
                walk_axis,
                center,
                band_lo: b_lo,
                band_hi: b_hi,
                walk_lo: w_lo,
                walk_hi: w_hi,
                direction: explicit_dir,
            });
            self.strip_build_y = build_y;
            return;
        }
        let (bands, build_y, _, _) = compute_strip_bands(
            job.targets.values(),
            self.config.strip_band_radius,
            self.config.strip_band_step,
            &self.config.strip_band_axis,
        );
        self.strips = bands;
        self.strip_build_y = build_y;
    }

    fn strip_advance_step(&self) -> i32 {
        let r = self.config.strip_band_radius.max(1);
        let reach = (self.config.range * self.config.range - 0.25).max(1.0).sqrt();
        let cap = r.min(reach.floor() as i32).max(1);
        if self.config.strip_advance > 0 {
            self.config.strip_advance.min(cap)
        } else {
            cap
        }
    }

    fn next_strip_move(&mut self, bot_pos: (f64, f64, f64)) -> Option<PrinterTickAction> {
        let stand_y = self.strip_build_y + self.config.strip_stand_offset.clamp(0, 1);
        let step = self.strip_advance_step();
        while self.strip_cursor < self.strips.len() {
            let band = self.strips[self.strip_cursor].clone();
            let has_rem = self.remaining.values().any(|t| band.contains_xz(t.x, t.z));
            if !has_rem {
                self.strip_done.insert(band.index);
                self.strip_cursor += 1;
                continue;
            }
            let cur_walk = if band.walk_axis == 'x' {
                bot_pos.0.round() as i32
            } else {
                bot_pos.2.round() as i32
            };
            let cur_band = if band.band_axis == 'x' {
                bot_pos.0.round() as i32
            } else {
                bot_pos.2.round() as i32
            };
            let start_walk = if band.direction > 0 {
                band.walk_lo - 1
            } else {
                band.walk_hi + 1
            };
            // 不在当前带中线上或超出带外时，先移动到带起点
            let out_of_lane = (cur_band - band.center).abs() > 1
                || (band.direction > 0 && cur_walk < band.walk_lo - 1)
                || (band.direction < 0 && cur_walk > band.walk_hi + 1);
            let next_walk = if out_of_lane {
                start_walk
            } else if band.direction > 0 {
                if cur_walk >= band.walk_hi {
                    // 带末：寻找本带剩余最近的目标
                    let nearest = self
                        .remaining
                        .values()
                        .filter(|t| band.contains_xz(t.x, t.z))
                        .min_by_key(|t| {
                            let wc = if band.walk_axis == 'x' { t.x } else { t.z };
                            (wc - cur_walk).abs()
                        });
                    match nearest {
                        Some(t) => {
                            if band.walk_axis == 'x' {
                                t.x
                            } else {
                                t.z
                            }
                        }
                        None => return None,
                    }
                } else {
                    (cur_walk + step).min(band.walk_hi)
                }
            } else if cur_walk <= band.walk_lo {
                let nearest = self
                    .remaining
                    .values()
                    .filter(|t| band.contains_xz(t.x, t.z))
                    .min_by_key(|t| {
                        let wc = if band.walk_axis == 'x' { t.x } else { t.z };
                        (wc - cur_walk).abs()
                    });
                match nearest {
                    Some(t) => {
                        if band.walk_axis == 'x' {
                            t.x
                        } else {
                            t.z
                        }
                    }
                    None => return None,
                }
            } else {
                (cur_walk - step).max(band.walk_lo)
            };
            let wp = band.world_pos(band.center, next_walk, stand_y);
            return Some(PrinterTickAction::MoveTo {
                x: wp.x,
                y: wp.y,
                z: wp.z,
                max_offset: self.config.strip_move_max_offset,
                timeout_ms: self.config.strip_move_timeout_ms,
                reason: format!("strip_band_{}", band.index),
            });
        }
        None
    }

    fn next_advance_move(&self, bot_pos: (f64, f64, f64)) -> Option<PrinterTickAction> {
        let best = self.remaining.values().min_by(|a, b| {
            let da = sq_dist(bot_pos, a);
            let db = sq_dist(bot_pos, b);
            da.partial_cmp(&db).unwrap_or(std::cmp::Ordering::Equal)
        })?;
        Some(PrinterTickAction::MoveTo {
            x: best.x,
            y: best.y + 1,
            z: best.z,
            max_offset: 2,
            timeout_ms: 8000,
            reason: "auto_advance".to_string(),
        })
    }

    fn has_immediate_candidate(&self, now_ms: u64, bot_pos: (f64, f64, f64)) -> bool {
        let (px, py, pz) = bot_pos;
        let r = self.config.range;
        let min_sx = ((px - r) / 16.0).floor() as i32;
        let max_sx = ((px + r) / 16.0).floor() as i32;
        let min_sy = ((py - r) / 16.0).floor() as i32;
        let max_sy = ((py + r) / 16.0).floor() as i32;
        let min_sz = ((pz - r) / 16.0).floor() as i32;
        let max_sz = ((pz + r) / 16.0).floor() as i32;
        for sx in min_sx..=max_sx {
            for sy in min_sy..=max_sy {
                for sz in min_sz..=max_sz {
                    let Some(set) = self.section_index.get(&(sx, sy, sz)) else {
                        continue;
                    };
                    for key in set {
                        let Some(t) = self.remaining.get(key) else {
                            continue;
                        };
                        if self.pending_verify.contains(key) {
                            continue;
                        }
                        if self.cooldowns.get(key).copied().unwrap_or(0) > now_ms {
                            continue;
                        }
                        if self
                            .item_cooldowns
                            .get(t.effective_item())
                            .copied()
                            .unwrap_or(0)
                            > now_ms
                        {
                            continue;
                        }
                        if sq_dist(bot_pos, t).sqrt() <= r {
                            return true;
                        }
                    }
                }
            }
        }
        false
    }

    fn collect_candidates<F>(
        &mut self,
        now_ms: u64,
        bot_pos: (f64, f64, f64),
        read_block: &mut F,
    ) -> Vec<(String, f64)>
    where
        F: FnMut(i32, i32, i32) -> ObservedBlock,
    {
        let (px, py, pz) = bot_pos;
        let r = self.config.range;
        let min_sx = ((px - r) / 16.0).floor() as i32;
        let max_sx = ((px + r) / 16.0).floor() as i32;
        let min_sy = ((py - r) / 16.0).floor() as i32;
        let max_sy = ((py + r) / 16.0).floor() as i32;
        let min_sz = ((pz - r) / 16.0).floor() as i32;
        let max_sz = ((pz + r) / 16.0).floor() as i32;

        let mut keys_to_check = Vec::new();
        for sx in min_sx..=max_sx {
            for sy in min_sy..=max_sy {
                for sz in min_sz..=max_sz {
                    if let Some(set) = self.section_index.get(&(sx, sy, sz)) {
                        keys_to_check.extend(set.iter().cloned());
                    }
                }
            }
        }

        let mut out = Vec::new();
        for key in keys_to_check {
            let Some(t) = self.remaining.get(&key).cloned() else {
                continue;
            };
            if self.is_skipped_block(&t.block) {
                self.mark_skipped(&key, Some("skip_blocks"));
                continue;
            }
            if self.pending_verify.contains(&key) {
                continue;
            }
            if self.cooldowns.get(&key).copied().unwrap_or(0) > now_ms {
                continue;
            }
            if self
                .item_cooldowns
                .get(t.effective_item())
                .copied()
                .unwrap_or(0)
                > now_ms
            {
                continue;
            }
            let dist = sq_dist(bot_pos, &t).sqrt();
            if dist > r {
                continue;
            }
            let rb = read_block(t.x, t.y, t.z);
            if matches_target(&t, &rb) {
                self.mark_placed(&key, true);
                continue;
            }
            out.push((key, dist));
        }
        out
    }

    fn order_candidates(
        &self,
        candidates: Vec<(String, f64)>,
        bot_pos: (f64, f64, f64),
        held_item: Option<&str>,
    ) -> Vec<(String, f64)> {
        if !self.config.band_scan || self.bands.len() <= 1 {
            return self.order_within_batch(candidates, 1, bot_pos, held_item);
        }
        let mut buckets: BTreeMap<usize, Vec<(String, f64)>> = BTreeMap::new();
        let mut leftover = Vec::new();
        for (k, d) in candidates {
            if let Some(t) = self.remaining.get(&k) {
                if let Some(b) = self.band_for_x(t.x) {
                    buckets.entry(b.index).or_default().push((k, d));
                    continue;
                }
            }
            leftover.push((k, d));
        }
        let mut out = Vec::new();
        for (idx, list) in buckets {
            let dir = self.bands.get(idx).map(|b| b.direction).unwrap_or(1);
            out.extend(self.order_within_batch(list, dir, bot_pos, held_item));
        }
        out.extend(self.order_within_batch(leftover, 1, bot_pos, held_item));
        out
    }

    fn order_within_batch(
        &self,
        candidates: Vec<(String, f64)>,
        direction: i32,
        bot_pos: (f64, f64, f64),
        held_item: Option<&str>,
    ) -> Vec<(String, f64)> {
        let mut groups: HashMap<String, Vec<(String, f64)>> = HashMap::new();
        for (k, d) in candidates {
            if let Some(t) = self.remaining.get(&k) {
                groups
                    .entry(norm_id(t.effective_item()))
                    .or_default()
                    .push((k, d));
            }
        }
        let held_norm = held_item.map(norm_id).unwrap_or_default();
        let mut ordered_groups: Vec<(String, Vec<(String, f64)>)> = groups.into_iter().collect();
        ordered_groups.sort_by(|a, b| {
            if !held_norm.is_empty() {
                let ha = usize::from(a.0 == held_norm);
                let hb = usize::from(b.0 == held_norm);
                if ha != hb {
                    return hb.cmp(&ha);
                }
            }
            b.1.len().cmp(&a.1.len()).then_with(|| a.0.cmp(&b.0))
        });

        let (mut cx, mut cy, mut cz) = bot_pos;
        let mut out = Vec::new();
        for (_, mut list) in ordered_groups {
            // 先下后上
            list.sort_by_key(|(k, _)| self.remaining.get(k).map(|t| t.y).unwrap_or(0));
            let mut i = 0;
            while i < list.len() {
                let cur_y = self.remaining.get(&list[i].0).map(|t| t.y).unwrap_or(0);
                let start = i;
                while i < list.len()
                    && self.remaining.get(&list[i].0).map(|t| t.y).unwrap_or(0) == cur_y
                {
                    i += 1;
                }
                let mut layer: Vec<(String, f64)> = list[start..i].to_vec();
                layer.sort_by(|a, b| {
                    let ta = self.remaining.get(&a.0);
                    let tb = self.remaining.get(&b.0);
                    match (ta, tb) {
                        (Some(ta), Some(tb)) => ((ta.z - tb.z) * direction)
                            .cmp(&0)
                            .then_with(|| ta.x.cmp(&tb.x)),
                        _ => std::cmp::Ordering::Equal,
                    }
                });
                let (mut px, mut py, mut pz) = (cx, cy, cz);
                while !layer.is_empty() {
                    let mut best_i = 0;
                    let mut best_d = f64::INFINITY;
                    for (j, (k, _)) in layer.iter().enumerate() {
                        if let Some(t) = self.remaining.get(k) {
                            let d = sq_dist((px, py, pz), t);
                            if d < best_d {
                                best_d = d;
                                best_i = j;
                            }
                        }
                    }
                    let chosen = layer.remove(best_i);
                    if let Some(t) = self.remaining.get(&chosen.0) {
                        px = t.x as f64 + 0.5;
                        py = t.y as f64 + 0.5;
                        pz = t.z as f64 + 0.5;
                    }
                    out.push(chosen);
                }
                cx = px;
                cy = py;
                cz = pz;
            }
        }
        out
    }

    fn placement_ready<F>(&self, t: &BlockTarget, read_block: &mut F) -> bool
    where
        F: FnMut(i32, i32, i32) -> ObservedBlock,
    {
        if self.config.trust_down {
            return true;
        }
        let dirs = [
            (0, -1, 0),
            (0, 1, 0),
            (0, 0, -1),
            (0, 0, 1),
            (-1, 0, 0),
            (1, 0, 0),
        ];
        let mut has_pending = false;
        for (dx, dy, dz) in dirs {
            let (nx, ny, nz) = (t.x + dx, t.y + dy, t.z + dz);
            let rb = read_block(nx, ny, nz);
            if !is_air_like(&rb.name) && !is_liquid(&rb.name) {
                return true;
            }
            if self.remaining.contains_key(&position_key(nx, ny, nz)) {
                has_pending = true;
            }
        }
        !has_pending
    }

    fn stair_stand_cell_valid<F>(
        &self,
        stand: &BlockPos,
        target: &BlockTarget,
        read_block: &mut F,
    ) -> bool
    where
        F: FnMut(i32, i32, i32) -> ObservedBlock,
    {
        if stand.x == target.x && stand.y == target.y && stand.z == target.z {
            return false;
        }
        if self
            .remaining
            .contains_key(&position_key(stand.x, stand.y, stand.z))
        {
            return false;
        }
        let feet = read_block(stand.x, stand.y, stand.z);
        let head = read_block(stand.x, stand.y + 1, stand.z);
        let ground = read_block(stand.x, stand.y - 1, stand.z);
        is_passable(&feet.name) && is_passable(&head.name) && !is_passable(&ground.name)
    }

    fn handle_stall(&mut self, bot_pos: (f64, f64, f64)) -> PrinterTickAction {
        let (fx, fy, fz) = (
            bot_pos.0.floor() as i32,
            bot_pos.1.floor() as i32,
            bot_pos.2.floor() as i32,
        );
        let occupied_keys: Vec<String> = self
            .remaining
            .iter()
            .filter(|(_, t)| t.x == fx && t.z == fz && (t.y == fy || t.y == fy + 1))
            .map(|(k, _)| k.clone())
            .collect();
        for k in occupied_keys {
            self.mark_skipped(&k, Some("bot_occupied"));
        }
        if self.remaining.is_empty() {
            self.state = PrinterState::Completed;
            return PrinterTickAction::Completed;
        }
        let rem_keys: Vec<String> = self.remaining.keys().cloned().collect();
        if self.config.stall_action == "skip" {
            for k in rem_keys {
                self.mark_skipped(&k, Some("stalled"));
            }
            self.state = PrinterState::Completed;
            PrinterTickAction::Completed
        } else {
            for k in rem_keys {
                if let Some(t) = self.remaining.remove(&k) {
                    self.index_remove(&t, &k);
                    self.failed.insert(k.clone(), "stalled_unreachable".to_string());
                    self.note_band_key(&k);
                }
            }
            self.state = PrinterState::Failed;
            PrinterTickAction::Failed {
                reason: "stalled_unreachable".to_string(),
            }
        }
    }

    fn min_local_cooldown_wait_ms(
        &self,
        now_ms: u64,
        bot_pos: (f64, f64, f64),
        max_wait_ms: u64,
    ) -> Option<u64> {
        let r = self.config.range;
        let mut best: Option<u64> = None;
        for (key, &until) in &self.cooldowns {
            if until <= now_ms {
                continue;
            }
            let wait = until - now_ms;
            if wait > max_wait_ms {
                continue;
            }
            let Some(t) = self.remaining.get(key) else {
                continue;
            };
            if self
                .item_cooldowns
                .get(t.effective_item())
                .copied()
                .unwrap_or(0)
                > now_ms
            {
                continue;
            }
            if sq_dist(bot_pos, t).sqrt() <= r {
                best = Some(best.map_or(wait, |b| b.min(wait)));
            }
        }
        best
    }

    fn band_for_x(&self, x: i32) -> Option<&ScanBand> {
        self.bands.iter().find(|b| b.x0 <= x && x <= b.x1)
    }

    fn note_band_key(&mut self, key: &str) {
        if let Some(idx) = self.key_band.remove(key) {
            if let Some(rem) = self.band_remaining.get_mut(idx) {
                if *rem > 0 {
                    *rem -= 1;
                    if *rem == 0 {
                        self.band_done.insert(idx);
                    }
                }
            }
        }
    }

    fn mark_placed(&mut self, key: &str, record: bool) {
        let Some(t) = self.remaining.remove(key) else {
            return;
        };
        self.index_remove(&t, key);
        self.fail_count.remove(key);
        self.cooldowns.remove(key);
        self.state_mismatch.remove(key);
        self.mismatched_dig_queue.remove(key);
        self.double_slab_second_pass.remove(key);
        self.pending_verify.retain(|k| k != key);
        self.done_count += 1;
        if record && self.placed_queue.len() < 100_000 {
            self.placed_queue.push(PlacedCell {
                x: t.x,
                y: t.y,
                z: t.z,
                block: t.block,
            });
        }
        self.note_band_key(key);
    }

    fn mark_skipped(&mut self, key: &str, reason: Option<&str>) {
        let Some(t) = self.remaining.remove(key) else {
            return;
        };
        self.index_remove(&t, key);
        let label = match reason {
            Some(r) => format!("{}({r})", t.block),
            None => t.block,
        };
        self.skipped.insert(key.to_string(), label);
        self.fail_count.remove(key);
        self.cooldowns.remove(key);
        self.mismatched_dig_queue.remove(key);
        self.pending_verify.retain(|k| k != key);
        self.note_band_key(key);
    }

    fn is_skipped_block(&self, block_name: &str) -> bool {
        if self.config.skip_blocks.is_empty() {
            return false;
        }
        let n = norm_id(block_name);
        self.config.skip_blocks.iter().any(|s| norm_id(s) == n)
    }

    fn set_cooldown(&mut self, key: &str, now_ms: u64, ms: u64) {
        self.cooldowns
            .insert(key.to_string(), now_ms.saturating_add(ms));
    }

    fn index_add(&mut self, t: &BlockTarget, key: &str) {
        let sec = (t.x >> 4, t.y >> 4, t.z >> 4);
        self.section_index
            .entry(sec)
            .or_default()
            .insert(key.to_string());
    }

    fn index_remove(&mut self, t: &BlockTarget, key: &str) {
        let sec = (t.x >> 4, t.y >> 4, t.z >> 4);
        if let Some(set) = self.section_index.get_mut(&sec) {
            set.remove(key);
        }
    }
}

fn sq_dist(pos: (f64, f64, f64), t: &BlockTarget) -> f64 {
    let dx = t.x as f64 + 0.5 - pos.0;
    let dy = t.y as f64 + 0.5 - pos.1;
    let dz = t.z as f64 + 0.5 - pos.2;
    dx * dx + dy * dy + dz * dz
}

fn stair_stand_cell(x: i32, y: i32, z: i32, facing: &str) -> Option<BlockPos> {
    let (dx, dz) = match norm_id(facing).as_str() {
        "north" => (0, -1),
        "south" => (0, 1),
        "east" => (1, 0),
        "west" => (-1, 0),
        _ => return None,
    };
    Some(BlockPos {
        x: x - dx,
        y,
        z: z - dz,
    })
}

fn matches_target(t: &BlockTarget, obs: &ObservedBlock) -> bool {
    if norm_id(&obs.name) != norm_id(&t.block) {
        return false;
    }
    if let Some(ref want_state) = t.state {
        for (k, want_val) in want_state {
            match obs.props.get(k) {
                Some(got) if got == want_val => {}
                _ => return false,
            }
        }
    }
    true
}

fn is_air_like(name: &str) -> bool {
    let n = norm_id(name);
    n.is_empty() || matches!(n.as_str(), "air" | "void_air" | "cave_air")
}

fn is_liquid(name: &str) -> bool {
    let n = norm_id(name);
    n.contains("water") || n.contains("lava") || n == "bubble_column"
}

fn is_passable(name: &str) -> bool {
    let n = norm_id(name);
    if is_air_like(&n) {
        return true;
    }
    n.ends_with("_carpet")
        || matches!(
            n.as_str(),
            "short_grass"
                | "tall_grass"
                | "fern"
                | "dead_bush"
                | "snow"
                | "vine"
                | "torch"
                | "wall_torch"
                | "fire"
                | "ladder"
        )
}

fn is_replaceable(name: &str) -> bool {
    let n = norm_id(name);
    if is_air_like(&n) || is_liquid(&n) || n.ends_with("_carpet") {
        return true;
    }
    matches!(
        n.as_str(),
        "short_grass"
            | "tall_grass"
            | "fern"
            | "large_fern"
            | "dead_bush"
            | "snow"
            | "vine"
            | "torch"
            | "wall_torch"
            | "soul_torch"
            | "soul_wall_torch"
            | "fire"
            | "soul_fire"
            | "ladder"
            | "hanging_roots"
            | "glow_lichen"
            | "moss_carpet"
            | "pale_moss_carpet"
            | "crimson_roots"
            | "warped_roots"
            | "nether_sprouts"
            | "seagrass"
            | "tall_seagrass"
            | "kelp"
            | "kelp_plant"
            | "sugar_cane"
            | "brown_mushroom"
            | "red_mushroom"
            | "dandelion"
            | "poppy"
            | "oxeye_daisy"
            | "cornflower"
            | "azure_bluet"
            | "wheat"
            | "carrots"
            | "potatoes"
            | "beetroots"
            | "sweet_berry_bush"
            | "lever"
            | "tripwire"
            | "tripwire_hook"
            | "redstone_wire"
            | "rail"
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn map_of(pairs: &[(&str, &str)]) -> BTreeMap<String, String> {
        pairs
            .iter()
            .map(|(k, v)| ((*k).to_string(), (*v).to_string()))
            .collect()
    }

    #[test]
    fn test_load_commit_start_reconcile_and_place() {
        let mut eng = PrinterEngine::new(PrinterConfig::default());
        assert!(eng.config.accurate_placement_v3 == false);
        eng.load_begin("test-job").unwrap();
        assert_eq!(eng.state, PrinterState::Loading);
        eng.load_append(vec![
            BlockTarget::new(0, 64, 0, "stone", None),
            BlockTarget::new(1, 64, 0, "dirt", None),
        ])
        .unwrap();
        let loaded = eng.load_commit(None).unwrap();
        assert_eq!(loaded["state"], "idle");
        assert_eq!(loaded["total"], 2);
        assert_eq!(loaded["remaining"], 2);

        eng.start(1000).unwrap();
        assert_eq!(eng.state, PrinterState::Reconciling);
        let summary = eng.reconcile_batch(
            &[ReconcileEntry {
                x: 0,
                y: 64,
                z: 0,
                observed: ObservedBlock::simple("stone"),
            }],
            false,
        );
        assert_eq!(summary.matched, 1);
        assert_eq!(eng.done_count(), 1);
        assert_eq!(eng.drain_placed(10).len(), 0); // 启动对账不进增量队列

        eng.finish_reconcile(1010);
        assert_eq!(eng.state, PrinterState::Running);

        // 手持不是 dirt -> 先切手
        let a1 = eng.next_action(1020, (1.5, 65.0, 0.5), Some("stone"), |_, _, _| {
            ObservedBlock::air()
        });
        assert_eq!(
            a1,
            PrinterTickAction::SelectItem {
                item: "dirt".to_string()
            }
        );

        // 切好手后发放置包
        let a2 = eng.next_action(1030, (1.5, 65.0, 0.5), Some("dirt"), |x, y, z| {
            if y == 63 {
                ObservedBlock::simple("stone")
            } else {
                ObservedBlock::air()
            }
        });
        match a2 {
            PrinterTickAction::Place { x, y, z, block, .. } => {
                assert_eq!((x, y, z), (1, 64, 0));
                assert_eq!(block, "dirt");
            }
            other => panic!("expected Place, got {other:?}"),
        }

        eng.on_place_result(1, 64, 0, true, None, 1040);
        let confirmed = eng.on_batch_verify(
            &[VerifyEntry {
                x: 1,
                y: 64,
                z: 0,
                ok: true,
                observed: Some(ObservedBlock::simple("dirt")),
            }],
            1060,
        );
        assert_eq!(confirmed, 1);
        assert_eq!(eng.state, PrinterState::Completed);
        assert_eq!(eng.drain_placed(10).len(), 1);
        assert_eq!(eng.drain_placed(10).len(), 0);
    }

    #[test]
    fn test_pause_resume_stop() {
        let mut eng = PrinterEngine::new(PrinterConfig {
            reconcile_on_start: false,
            stall_timeout_ms: 5000,
            ..Default::default()
        });
        eng.load_begin("lifecycle").unwrap();
        eng.load_append(vec![BlockTarget::new(0, 64, 0, "stone", None)])
            .unwrap();
        eng.load_commit(None).unwrap();
        eng.start(100).unwrap();
        assert_eq!(eng.state, PrinterState::Running);

        eng.pause(200);
        assert_eq!(eng.state, PrinterState::Paused);
        assert_eq!(
            eng.next_action(1000, (0.5, 65.0, 0.5), Some("stone"), |_, _, _| {
                ObservedBlock::air()
            }),
            PrinterTickAction::Idle
        );

        eng.resume(1200);
        assert_eq!(eng.state, PrinterState::Running);

        let st = eng.stop();
        assert_eq!(st["state"], "stopped");
    }

    #[test]
    fn test_accurate_placement_v3_attached() {
        let mut cfg = PrinterConfig::default();
        cfg.accurate_placement_v3 = true;
        cfg.reconcile_on_start = false;
        let mut eng = PrinterEngine::new(cfg);
        eng.load_begin("v3-job").unwrap();
        eng.load_append(vec![BlockTarget::new(
            2,
            64,
            2,
            "minecraft:oak_stairs",
            Some(map_of(&[
                ("facing", "east"),
                ("half", "bottom"),
                ("shape", "straight"),
            ])),
        )])
        .unwrap();
        eng.load_commit(None).unwrap();
        eng.start(0).unwrap();

        let action = eng.next_action(10, (2.5, 65.0, 2.5), Some("oak_stairs"), |_, y, _| {
            if y == 63 {
                ObservedBlock::simple("stone")
            } else {
                ObservedBlock::air()
            }
        });
        match action {
            PrinterTickAction::Place { accurate_v3, .. } => {
                let v3 = accurate_v3.expect("expected accurate_v3");
                assert_eq!(v3.protocol_value, 26);
                assert_eq!(v3.cursor_x, 28.5);
            }
            other => panic!("expected Place, got {other:?}"),
        }
    }

    #[test]
    fn test_skip_blocks_and_allow_replace() {
        let mut cfg = PrinterConfig::default();
        cfg.reconcile_on_start = false;
        cfg.skip_blocks = vec!["minecraft:bedrock".to_string()];
        cfg.allow_replace = true;
        let mut eng = PrinterEngine::new(cfg);
        eng.load_begin("replace-job").unwrap();
        eng.load_append(vec![
            BlockTarget::new(0, 64, 0, "bedrock", None),
            BlockTarget::new(1, 64, 0, "stone", None),
        ])
        .unwrap();
        eng.load_commit(None).unwrap();
        eng.start(0).unwrap();

        let action = eng.next_action(10, (1.5, 65.0, 0.5), Some("stone"), |x, y, z| {
            if (x, y, z) == (1, 64, 0) {
                ObservedBlock::simple("dirt")
            } else {
                ObservedBlock::air()
            }
        });
        assert_eq!(eng.skipped_len(), 1);
        match action {
            PrinterTickAction::Dig {
                x, y, z, found, ..
            } => {
                assert_eq!((x, y, z), (1, 64, 0));
                assert_eq!(found, "dirt");
            }
            other => panic!("expected Dig, got {other:?}"),
        }
    }

    #[test]
    fn test_strip_sweep_planning_and_move() {
        let mut cfg = PrinterConfig::default();
        cfg.reconcile_on_start = false;
        cfg.strip_sweep = true;
        cfg.strip_band_radius = 4;
        let mut eng = PrinterEngine::new(cfg);
        eng.load_begin("strip-job").unwrap();
        let mut targets = Vec::new();
        for x in 0..20 {
            for z in 0..18 {
                targets.push(BlockTarget::new(x, 64, z, "white_carpet", None));
            }
        }
        eng.load_append(targets).unwrap();
        eng.load_commit(None).unwrap();
        eng.start(0).unwrap();

        assert!(eng.strips().len() >= 2);
        // 站远时输出 MoveTo 移到条带起点
        let action = eng.next_action(10, (-50.0, 65.0, -50.0), Some("white_carpet"), |_, _, _| {
            ObservedBlock::air()
        });
        match action {
            PrinterTickAction::MoveTo { reason, .. } => {
                assert!(reason.starts_with("strip_band_0"));
            }
            other => panic!("expected MoveTo strip_band_0, got {other:?}"),
        }
    }

    #[test]
    fn test_clear_missing_and_fail_limit() {
        let mut cfg = PrinterConfig::default();
        cfg.reconcile_on_start = false;
        cfg.max_permanent_fail = 3;
        let mut eng = PrinterEngine::new(cfg);
        eng.load_begin("fail-job").unwrap();
        eng.load_append(vec![BlockTarget::new(0, 64, 0, "stone", None)])
            .unwrap();
        eng.load_commit(None).unwrap();
        eng.start(0).unwrap();

        eng.on_missing_item("minecraft:stone", 100);
        assert_eq!(eng.status_json()["missing"].as_array().unwrap().len(), 1);
        eng.clear_missing(Some(&["stone".to_string()]));
        assert_eq!(eng.status_json()["missing"].as_array().unwrap().len(), 0);

        for i in 0..3 {
            eng.on_place_result(0, 64, 0, false, Some("rejected"), 200 + i * 10);
        }
        assert_eq!(eng.failed_len(), 1);
        assert_eq!(eng.remaining_len(), 0);
        assert_eq!(eng.state, PrinterState::Completed);
    }

    #[test]
    fn test_safe_mode_throttle_and_sanitize() {
        let mut cfg = PrinterConfig {
            safe_mode: true,
            max_packets_per_sec: 10, // 100ms 间隔
            range: 99.0,
            reconcile_on_start: false,
            ..Default::default()
        };
        cfg.sanitize();
        assert_eq!(cfg.range, 6.0);

        let mut eng = PrinterEngine::new(cfg);
        eng.load_begin("throttle").unwrap();
        eng.load_append(vec![
            BlockTarget::new(0, 64, 0, "stone", None),
            BlockTarget::new(1, 64, 0, "stone", None),
        ])
        .unwrap();
        eng.load_commit(None).unwrap();
        eng.start(0).unwrap();

        let a1 = eng.next_action(100, (0.5, 65.0, 0.5), Some("stone"), |_, y, _| {
            if y == 63 {
                ObservedBlock::simple("dirt")
            } else {
                ObservedBlock::air()
            }
        });
        assert!(matches!(a1, PrinterTickAction::Place { .. }));
        // 仅过 20ms，应返回 Wait { ms: 80 }
        let a2 = eng.next_action(120, (0.5, 65.0, 0.5), Some("stone"), |_, y, _| {
            if y == 63 {
                ObservedBlock::simple("dirt")
            } else {
                ObservedBlock::air()
            }
        });
        assert_eq!(a2, PrinterTickAction::Wait { ms: 80 });
    }
}
