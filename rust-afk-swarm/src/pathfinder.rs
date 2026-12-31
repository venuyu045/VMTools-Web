//! A* 寻路模块（完整移植自 `mineflayer-bots/baritone-path/`）。
//!
//! 关键特性：
//! - 代价单位统一为 Minecraft tick（20 tick = 1s），与 `baritone-path/costs.js` 完全一致
//! - 启发函数使用可采纳的 octile 水平距离 × 疾跑速度（不含垂直项，避免高估爬升代价）
//! - 开放集采用 `BinaryHeap` 最小堆 + `HashMap` g-score 延迟去重
//! - 严格防斜角穿墙（双肩位校验）、避岩浆及危险方块、安全落差限制（默认 3 格）、疾跑跳真缺口校验
//! - 支持迭代上限与墙钟超时保护，未找到完整路径时可返回最佳部分路径前缀

use std::cmp::Ordering;
use std::collections::{BinaryHeap, HashMap};
use std::time::{Duration, Instant};

use crate::mc_blocks_263::BlockInfo;
use crate::world::WorldState;

// ────────────────────────────── 物理标定代价常量（tick/格） ──────────────────────────────
const WALK_ONE_BLOCK: f64 = 20.0 / 4.317;
const SPRINT_ONE_BLOCK: f64 = 20.0 / 5.612;
const SWIM_ONE_BLOCK: f64 = 20.0 / 2.2;
const DIAGONAL_MULTIPLIER: f64 = std::f64::consts::SQRT_2;
const WALK_OFF_BLOCK: f64 = WALK_ONE_BLOCK * 0.8;
const JUMP_PENALTY: f64 = 2.0;
const WATER_SINK_ONE_BLOCK: f64 = 40.0;
const MAX_FALL_HEIGHT_WATER: i32 = 20;
const MAX_SCAN_DROP: i32 = 32;
const COST_WATER_AVOID_MULT: f64 = 4.0;

/// 寻路目标类型。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PathGoal {
    /// 精确到达脚格 `(x, y, z)`。
    Block(i32, i32, i32),
    /// 到达 `(x, y, z)` 欧氏距离 `<= range` 的任意格。
    Near(i32, i32, i32, i32),
    /// 到达指定水平坐标 `(x, z)`（忽略 Y）。
    XZ(i32, i32),
    /// 到达指定高度 `y`（忽略 X/Z）。
    Y(i32),
}

impl PathGoal {
    #[inline]
    pub fn is_goal(&self, x: i32, y: i32, z: i32) -> bool {
        match *self {
            PathGoal::Block(gx, gy, gz) => x == gx && y == gy && z == gz,
            PathGoal::Near(gx, gy, gz, range) => {
                let r = range.max(0) as i64;
                let dx = (x - gx) as i64;
                let dy = (y - gy) as i64;
                let dz = (z - gz) as i64;
                dx * dx + dy * dy + dz * dz <= r * r
            }
            PathGoal::XZ(gx, gz) => x == gx && z == gz,
            PathGoal::Y(gy) => y == gy,
        }
    }

    /// 可采纳启发函数（tick）。
    #[inline]
    pub fn heuristic(&self, x: i32, y: i32, z: i32) -> f64 {
        match *self {
            PathGoal::Block(gx, gy, gz) => {
                let _ = gy;
                octile_heuristic((gx - x).abs(), (gz - z).abs())
            }
            PathGoal::Near(gx, gy, gz, range) => {
                let _ = gy;
                let r = range.max(0);
                let dx = ((gx - x).abs() - r).max(0);
                let dz = ((gz - z).abs() - r).max(0);
                octile_heuristic(dx, dz)
            }
            PathGoal::XZ(gx, gz) => octile_heuristic((gx - x).abs(), (gz - z).abs()),
            PathGoal::Y(gy) => {
                if y == gy {
                    0.0
                } else if y > gy {
                    // 下落远快于步行，按重力自由下落代价保证严格可采纳
                    fall_cost((y - gy) as usize)
                } else {
                    // 上升至少需要 1 tick/格以上
                    (gy - y) as f64
                }
            }
        }
    }
}

/// 移动动作分类。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MoveAction {
    Walk,
    JumpUp,
    FallDown,
    Parkour,
    Diagonal,
    Swim,
}

/// 路径单步节点（`y` 为玩家脚所在格，站在 `(x, y - 1, z)` 顶面）。
#[derive(Debug, Clone, PartialEq)]
pub struct PathStep {
    pub x: i32,
    pub y: i32,
    pub z: i32,
    pub action: MoveAction,
    pub cost: f64,
}

/// 寻路参数配置。
#[derive(Debug, Clone)]
pub struct PathConfig {
    pub max_iterations: usize,
    pub max_drop: i32,
    pub allow_parkour: bool,
    pub allow_diagonal: bool,
    pub allow_swim: bool,
    pub avoid_liquids: bool,
    pub timeout_ms: u64,
}

impl Default for PathConfig {
    fn default() -> Self {
        Self {
            max_iterations: 20_000,
            max_drop: 3,
            allow_parkour: true,
            allow_diagonal: true,
            allow_swim: true,
            avoid_liquids: true,
            timeout_ms: 5_000,
        }
    }
}

/// 寻路结果。
#[derive(Debug, Clone)]
pub struct PathResult {
    pub found: bool,
    pub partial: bool,
    pub already_there: bool,
    pub reason: String,
    pub steps: Vec<PathStep>,
    pub total_cost: f64,
    pub iterations: usize,
}

/// 八角距离启发：按疾跑速度计价，不含垂直项，严格可采纳。
#[inline]
fn octile_heuristic(dx: i32, dz: i32) -> f64 {
    let ax = dx.abs() as f64;
    let az = dz.abs() as f64;
    let diag = ax.min(az);
    let straight = ax.max(az) - diag;
    diag * SPRINT_ONE_BLOCK * DIAGONAL_MULTIPLIER + straight * SPRINT_ONE_BLOCK
}

/// 与 MC 重力+阻力积分一致的自由下落代价表（tick）。
pub fn fall_cost(blocks: usize) -> f64 {
    if blocks == 0 {
        return 0.0;
    }
    if blocks > 256 {
        return f64::INFINITY;
    }
    let mut velocity = 0.0f64;
    let mut distance = 0.0f64;
    let mut ticks = 0usize;
    while distance < blocks as f64 {
        velocity += 0.08;
        velocity *= 0.98;
        distance += velocity;
        ticks += 1;
        if ticks > 10_000 {
            return f64::INFINITY;
        }
    }
    ticks as f64
}

/// 危险方块判定（对齐 `baritone-path/moves.js`）。
#[inline]
fn is_hazard_name(name: &str) -> bool {
    let n = name.strip_prefix("minecraft:").unwrap_or(name);
    matches!(
        n,
        "lava"
            | "flowing_lava"
            | "fire"
            | "soul_fire"
            | "magma_block"
            | "cactus"
            | "sweet_berry_bush"
            | "powder_snow"
            | "wither_rose"
            | "campfire"
            | "soul_campfire"
            | "pointed_dripstone"
    )
}

/// 低速起跳地板（灵魂沙 / 蜂蜜块，跳跃无力禁止疾跑跳起跳）。
#[inline]
fn is_slow_jump_floor(name: &str) -> bool {
    let n = name.strip_prefix("minecraft:").unwrap_or(name);
    matches!(n, "soul_sand" | "honey_block")
}

#[inline]
fn is_water_name(name: &str) -> bool {
    name.contains("water") || name.contains("bubble_column")
}

#[inline]
fn is_lava_name(name: &str) -> bool {
    name.contains("lava")
}

#[inline]
fn is_climbable_name(name: &str) -> bool {
    matches!(name, "ladder" | "vine")
}

#[inline]
fn is_half_height_name(name: &str) -> bool {
    name.ends_with("_slab")
        || name.ends_with("_stairs")
        || name == "slab"
        || name == "stairs"
}

/// 寻路视角的方块分类（未加载块严格保守判定为不可站、不可穿）。
#[derive(Debug, Clone, Copy)]
struct BlockClass {
    info: Option<&'static BlockInfo>,
    solid: bool,
    passable: bool,
    water: bool,
    lava: bool,
    hazard: bool,
    climbable: bool,
    loaded: bool,
}

fn classify_at(world: &WorldState, x: i32, y: i32, z: i32) -> BlockClass {
    let Some(info) = world.get_block_info(x, y, z) else {
        return BlockClass {
            info: None,
            solid: false,
            passable: false,
            water: false,
            lava: false,
            hazard: false,
            climbable: false,
            loaded: false,
        };
    };
    let name = info.name;
    let lava = is_lava_name(name);
    let water = !lava && is_water_name(name);
    let hazard = lava || is_hazard_name(name);
    let climbable = is_climbable_name(name);
    let half = is_half_height_name(name);

    let mut solid = info.solid;
    let mut passable = !info.solid;
    if water || lava {
        solid = false;
        passable = true;
    } else if climbable
        || name.ends_with("_carpet")
        || name == "snow"
        || name.ends_with("_rail")
        || name == "rail"
    {
        passable = true;
        if name.ends_with("_carpet") {
            solid = false;
        }
    }
    if half {
        solid = true;
        passable = true;
    }
    BlockClass {
        info: Some(info),
        solid,
        passable,
        water,
        lava,
        hazard,
        climbable,
        loaded: true,
    }
}

#[inline]
fn can_walk_on(world: &WorldState, x: i32, y: i32, z: i32) -> bool {
    let c = classify_at(world, x, y, z);
    c.loaded && c.solid && !c.hazard
}

#[inline]
fn can_land_on(world: &WorldState, x: i32, y: i32, z: i32, allow_swim: bool) -> bool {
    let c = classify_at(world, x, y, z);
    if !c.loaded || c.lava || c.hazard {
        return false;
    }
    c.solid || (allow_swim && c.water)
}

#[inline]
fn can_walk_through(world: &WorldState, x: i32, y: i32, z: i32, cfg: &PathConfig) -> bool {
    let c = classify_at(world, x, y, z);
    if !c.loaded || !c.passable || c.lava || c.hazard {
        return false;
    }
    if c.water && !cfg.allow_swim {
        return false;
    }
    true
}

#[inline]
fn column_passable(world: &WorldState, x: i32, y: i32, z: i32, cfg: &PathConfig) -> bool {
    can_walk_through(world, x, y, z, cfg) && can_walk_through(world, x, y + 1, z, cfg)
}

#[inline]
fn standable_at(world: &WorldState, x: i32, y: i32, z: i32, cfg: &PathConfig) -> bool {
    can_walk_on(world, x, y - 1, z) && column_passable(world, x, y, z, cfg)
}

/// 液体穿越成本倍率（`avoid_liquids = true` 时给水体显著惩罚，优先绕行干地）。
#[inline]
fn water_cost(base: f64, cfg: &PathConfig) -> f64 {
    if cfg.avoid_liquids {
        base * COST_WATER_AVOID_MULT
    } else {
        base
    }
}

/// 落点扫描结果。
struct LandingScan {
    land_y: i32,
    is_water: bool,
    drop: i32,
    hazard: bool,
}

fn scan_landing(world: &WorldState, x: i32, y: i32, z: i32, max_scan: i32) -> Option<LandingScan> {
    for d in 1..=max_scan {
        let cy = y - d;
        let c = classify_at(world, x, cy, z);
        if !c.loaded {
            return None;
        }
        if c.lava {
            return Some(LandingScan {
                land_y: cy,
                is_water: false,
                drop: d,
                hazard: true,
            });
        }
        if c.water {
            return Some(LandingScan {
                land_y: cy,
                is_water: true,
                drop: d,
                hazard: false,
            });
        }
        if c.solid {
            return Some(LandingScan {
                land_y: cy + 1,
                is_water: false,
                drop: y - (cy + 1),
                hazard: c.hazard,
            });
        }
        if c.passable {
            continue;
        }
        return None;
    }
    None
}

/// 判断下落安全性并计算下落代价（粘液块免伤；水在 `allow_swim` 时最高允许 20 格）。
fn fall_safety_cost(
    world: &WorldState,
    x: i32,
    scan: &LandingScan,
    z: i32,
    cfg: &PathConfig,
) -> Option<f64> {
    if scan.hazard {
        return None;
    }
    if scan.is_water {
        if !cfg.allow_swim || scan.drop > MAX_FALL_HEIGHT_WATER {
            return None;
        }
        let c = fall_cost(scan.drop.max(0) as usize);
        return if c.is_finite() {
            Some(water_cost(c, cfg))
        } else {
            None
        };
    }
    let land_name = world
        .get_block_info(x, scan.land_y - 1, z)
        .map(|b| b.name)
        .unwrap_or("");
    let is_slime = land_name == "slime_block" || land_name == "slime";
    if !is_slime && scan.drop > cfg.max_drop {
        return None;
    }
    let c = fall_cost(scan.drop.max(0) as usize);
    if c.is_finite() {
        Some(c)
    } else {
        None
    }
}

/// 展开当前节点的所有合法后继移动。
fn expand_neighbors(
    world: &WorldState,
    x: i32,
    y: i32,
    z: i32,
    cfg: &PathConfig,
    out: &mut Vec<(i32, i32, i32, MoveAction, f64)>,
) {
    out.clear();
    const DIRS: [(i32, i32); 4] = [(1, 0), (-1, 0), (0, 1), (0, -1)];
    const DIAGS: [(i32, i32); 4] = [(1, 1), (1, -1), (-1, 1), (-1, -1)];

    let cur_cls = classify_at(world, x, y, z);
    let in_water = cur_cls.loaded && cur_cls.water;

    // 1) 四向水平移动 / 游泳 / 爬升 / 走下悬崖 / 疾跑跳
    for &(dx, dz) in &DIRS {
        let nx = x + dx;
        let nz = z + dz;
        let target_cls = classify_at(world, nx, y, nz);

        // 游泳进入水体
        if cfg.allow_swim && target_cls.loaded && target_cls.water && column_passable(world, nx, y, nz, cfg)
        {
            out.push((
                nx,
                y,
                nz,
                MoveAction::Swim,
                water_cost(SWIM_ONE_BLOCK, cfg),
            ));
        } else if standable_at(world, nx, y, nz, cfg) {
            // 同层步行
            let step_cost = if in_water {
                water_cost(SWIM_ONE_BLOCK, cfg)
            } else {
                WALK_ONE_BLOCK
            };
            out.push((nx, y, nz, MoveAction::Walk, step_cost));
        }

        // 爬升 1 格（JumpUp）
        if can_walk_on(world, nx, y, nz)
            && column_passable(world, nx, y + 1, nz, cfg)
            && can_walk_through(world, x, y + 1, z, cfg)
            && can_walk_through(world, x, y + 2, z, cfg)
        {
            out.push((nx, y + 1, nz, MoveAction::JumpUp, WALK_ONE_BLOCK + JUMP_PENALTY));
        }

        // 走下台阶/悬崖（FallDown）
        if !can_walk_on(world, nx, y - 1, nz) && column_passable(world, nx, y, nz, cfg) {
            let max_scan = MAX_SCAN_DROP.max(cfg.max_drop);
            if let Some(scan) = scan_landing(world, nx, y, nz, max_scan) {
                if let Some(fc) = fall_safety_cost(world, nx, &scan, nz, cfg) {
                    let body_ok = if scan.is_water {
                        column_passable(world, nx, scan.land_y, nz, cfg)
                    } else {
                        column_passable(world, nx, scan.land_y, nz, cfg)
                    };
                    if body_ok {
                        let action = if scan.is_water {
                            MoveAction::Swim
                        } else {
                            MoveAction::FallDown
                        };
                        out.push((nx, scan.land_y, nz, action, WALK_OFF_BLOCK + fc));
                    }
                }
            }
        }

        // 疾跑跳跨空隙（Parkour，仅真实缺口 D=2..=3）
        if cfg.allow_parkour
            && !in_water
            && !cur_cls.climbable
            && !cur_cls.lava
            && can_walk_on(world, x, y - 1, z)
            && can_walk_through(world, x, y + 1, z, cfg)
            && can_walk_through(world, x, y + 2, z, cfg)
        {
            let floor_slow = world
                .get_block_info(x, y - 1, z)
                .map(|b| is_slow_jump_floor(b.name))
                .unwrap_or(false);
            if !floor_slow {
                for dist in 2..=3i32 {
                    let lx = x + dx * dist;
                    let lz = z + dz * dist;
                    // 中间列必须身体可穿且下方无落点（真缺口，避免平地误触发 parkour）
                    let mut gap_ok = true;
                    for i in 1..dist {
                        let mx = x + dx * i;
                        let mz = z + dz * i;
                        if !column_passable(world, mx, y, mz, cfg) {
                            gap_ok = false;
                            break;
                        }
                        if can_land_on(world, mx, y - 1, mz, cfg.allow_swim) {
                            gap_ok = false;
                            break;
                        }
                    }
                    if !gap_ok {
                        continue;
                    }
                    if can_walk_on(world, lx, y - 1, lz) && column_passable(world, lx, y, lz, cfg) {
                        let cost = (dist as f64) * SPRINT_ONE_BLOCK + JUMP_PENALTY;
                        out.push((lx, y, lz, MoveAction::Parkour, cost));
                    }
                }
            }
        }
    }

    // 2) 四向对角线移动（严格校验两个肩位列，防止斜角穿墙！）
    if cfg.allow_diagonal {
        for &(dx, dz) in &DIAGS {
            let nx = x + dx;
            let nz = z + dz;
            if !standable_at(world, nx, y, nz, cfg) {
                continue;
            }
            if !column_passable(world, x + dx, y, z, cfg) {
                continue;
            }
            if !column_passable(world, x, y, z + dz, cfg) {
                continue;
            }
            out.push((
                nx,
                y,
                nz,
                MoveAction::Diagonal,
                WALK_ONE_BLOCK * DIAGONAL_MULTIPLIER,
            ));
        }
    }

    // 3) 水中垂直上浮/下沉
    if in_water && cfg.allow_swim {
        let up = classify_at(world, x, y + 1, z);
        if up.loaded && (up.water || up.passable) && !up.hazard && column_passable(world, x, y + 1, z, cfg)
        {
            out.push((
                x,
                y + 1,
                z,
                MoveAction::Swim,
                water_cost(SWIM_ONE_BLOCK, cfg),
            ));
        }
        let down = classify_at(world, x, y - 1, z);
        if down.loaded && down.water && !down.hazard && column_passable(world, x, y - 1, z, cfg) {
            out.push((
                x,
                y - 1,
                z,
                MoveAction::Swim,
                water_cost(WATER_SINK_ONE_BLOCK, cfg),
            ));
        }
    }

    // 4) 原地垂直下落（脚下无支撑且不在水中）
    if !in_water && !can_walk_on(world, x, y - 1, z) {
        let max_scan = MAX_SCAN_DROP.max(cfg.max_drop);
        if let Some(scan) = scan_landing(world, x, y, z, max_scan) {
            if scan.drop > 0 {
                if let Some(fc) = fall_safety_cost(world, x, &scan, z, cfg) {
                    if column_passable(world, x, scan.land_y, z, cfg) {
                        let action = if scan.is_water {
                            MoveAction::Swim
                        } else {
                            MoveAction::FallDown
                        };
                        out.push((x, scan.land_y, z, action, fc));
                    }
                }
            }
        }
    }
}

/// 开放集堆元素（按 `f` 升序、`seq` 升序出堆）。
#[derive(Debug, Clone, Copy)]
struct OpenEntry {
    f: f64,
    g: f64,
    seq: u64,
    x: i32,
    y: i32,
    z: i32,
}

impl PartialEq for OpenEntry {
    fn eq(&self, other: &Self) -> bool {
        self.f.to_bits() == other.f.to_bits() && self.seq == other.seq
    }
}
impl Eq for OpenEntry {}

impl PartialOrd for OpenEntry {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for OpenEntry {
    fn cmp(&self, other: &Self) -> Ordering {
        // BinaryHeap 为大顶堆，这里反转比较使其表现为小顶堆
        other
            .f
            .total_cmp(&self.f)
            .then_with(|| other.seq.cmp(&self.seq))
    }
}

/// 已访问节点元数据（用于 g-score 松弛与路径回溯）。
struct NodeMeta {
    g: f64,
    parent: Option<(i32, i32, i32)>,
    action: MoveAction,
    step_cost: f64,
    closed: bool,
}

fn reconstruct_path(
    nodes: &HashMap<(i32, i32, i32), NodeMeta>,
    end: (i32, i32, i32),
) -> (Vec<PathStep>, f64) {
    let mut rev = Vec::new();
    let mut cur = end;
    let total_cost = nodes.get(&end).map(|n| n.g).unwrap_or(0.0);
    while let Some(meta) = nodes.get(&cur) {
        if meta.parent.is_none() {
            break;
        }
        rev.push(PathStep {
            x: cur.0,
            y: cur.1,
            z: cur.2,
            action: meta.action,
            cost: meta.step_cost,
        });
        cur = meta.parent.unwrap();
    }
    rev.reverse();
    (rev, total_cost)
}

/// 执行 A* 寻路。
pub fn find_path(
    world: &WorldState,
    start: (i32, i32, i32),
    goal: &PathGoal,
    cfg: &PathConfig,
) -> PathResult {
    let (sx, mut sy, sz) = start;
    // 起点修正：脚格被占据但头格可穿时上移一格（对齐 astar.js resolveStart）
    if !can_walk_through(world, sx, sy, sz, cfg) && can_walk_through(world, sx, sy + 1, sz, cfg) {
        sy += 1;
    }

    if goal.is_goal(sx, sy, sz) {
        return PathResult {
            found: true,
            partial: false,
            already_there: true,
            reason: "already_there".to_string(),
            steps: Vec::new(),
            total_cost: 0.0,
            iterations: 0,
        };
    }

    if !world.is_loaded_at(sx, sz) {
        return PathResult {
            found: false,
            partial: false,
            already_there: false,
            reason: "start_chunk_unloaded".to_string(),
            steps: Vec::new(),
            total_cost: 0.0,
            iterations: 0,
        };
    }

    let deadline = if cfg.timeout_ms > 0 {
        Some(Instant::now() + Duration::from_millis(cfg.timeout_ms))
    } else {
        None
    };

    let mut open = BinaryHeap::<OpenEntry>::new();
    let mut nodes = HashMap::<(i32, i32, i32), NodeMeta>::new();
    let mut seq = 0u64;

    let start_h = goal.heuristic(sx, sy, sz);
    nodes.insert(
        (sx, sy, sz),
        NodeMeta {
            g: 0.0,
            parent: None,
            action: MoveAction::Walk,
            step_cost: 0.0,
            closed: false,
        },
    );
    open.push(OpenEntry {
        f: start_h,
        g: 0.0,
        seq,
        x: sx,
        y: sy,
        z: sz,
    });
    seq += 1;

    let mut best_partial = (sx, sy, sz);
    let mut best_partial_score = start_h;
    let mut iterations = 0usize;
    let mut abort_reason: Option<&'static str> = None;
    let mut neighbors = Vec::with_capacity(24);

    while let Some(cur) = open.pop() {
        let cur_key = (cur.x, cur.y, cur.z);
        if let Some(meta) = nodes.get_mut(&cur_key) {
            // 跳过堆中过期的重复条目或已关闭节点
            if meta.closed || cur.g > meta.g + 1e-9 {
                continue;
            }
            meta.closed = true;
        } else {
            continue;
        }

        // 每 1024 次迭代检查一次墙钟超时
        if (iterations & 1023) == 0 {
            if let Some(dl) = deadline {
                if Instant::now() > dl {
                    abort_reason = Some("timeout");
                    break;
                }
            }
        }
        if iterations >= cfg.max_iterations {
            abort_reason = Some("max_iterations");
            break;
        }
        iterations += 1;

        if goal.is_goal(cur.x, cur.y, cur.z) {
            let (steps, total_cost) = reconstruct_path(&nodes, cur_key);
            return PathResult {
                found: true,
                partial: false,
                already_there: false,
                reason: "done".to_string(),
                steps,
                total_cost,
                iterations,
            };
        }

        expand_neighbors(world, cur.x, cur.y, cur.z, cfg, &mut neighbors);
        for &(nx, ny, nz, action, step_cost) in &neighbors {
            if !step_cost.is_finite() {
                continue;
            }
            let ng = cur.g + step_cost;
            let nkey = (nx, ny, nz);

            if let Some(existing) = nodes.get_mut(&nkey) {
                if existing.closed || ng >= existing.g - 1e-9 {
                    continue;
                }
                existing.g = ng;
                existing.parent = Some(cur_key);
                existing.action = action;
                existing.step_cost = step_cost;
            } else {
                nodes.insert(
                    nkey,
                    NodeMeta {
                        g: ng,
                        parent: Some(cur_key),
                        action,
                        step_cost,
                        closed: false,
                    },
                );
            }

            let h = goal.heuristic(nx, ny, nz);
            open.push(OpenEntry {
                f: ng + h,
                g: ng,
                seq,
                x: nx,
                y: ny,
                z: nz,
            });
            seq += 1;

            let score = h + ng * 0.5;
            if score < best_partial_score {
                best_partial_score = score;
                best_partial = nkey;
            }
        }
    }

    let reason = abort_reason.unwrap_or("unreachable").to_string();
    if best_partial != (sx, sy, sz) {
        let (steps, total_cost) = reconstruct_path(&nodes, best_partial);
        return PathResult {
            found: false,
            partial: true,
            already_there: false,
            reason,
            steps,
            total_cost,
            iterations,
        };
    }

    PathResult {
        found: false,
        partial: false,
        already_there: false,
        reason,
        steps: Vec::new(),
        total_cost: 0.0,
        iterations,
    }
}

/// 校验已有路径从 `from_idx` 起在当前世界状态下是否仍然可行。
pub fn is_path_still_valid(world: &WorldState, steps: &[PathStep], from_idx: usize) -> bool {
    if from_idx >= steps.len() {
        return true;
    }
    let cfg = PathConfig::default();
    for idx in from_idx..steps.len() {
        let step = &steps[idx];
        if !world.is_loaded_at(step.x, step.z) {
            return false;
        }
        match step.action {
            MoveAction::Swim => {
                if !column_passable(world, step.x, step.y, step.z, &cfg) {
                    return false;
                }
            }
            MoveAction::Diagonal => {
                if !standable_at(world, step.x, step.y, step.z, &cfg) {
                    return false;
                }
                if idx > 0 {
                    let prev = &steps[idx - 1];
                    let dx = step.x - prev.x;
                    let dz = step.z - prev.z;
                    if dx.abs() == 1 && dz.abs() == 1 {
                        if !column_passable(world, prev.x + dx, prev.y, prev.z, &cfg)
                            || !column_passable(world, prev.x, prev.y, prev.z + dz, &cfg)
                        {
                            return false;
                        }
                    }
                }
            }
            _ => {
                if !standable_at(world, step.x, step.y, step.z, &cfg) {
                    return false;
                }
            }
        }
    }
    true
}

/// 计算从 `from` 看向 `to` 的 Minecraft 偏航角与俯仰角（单位：度）。
///
/// Minecraft 角度约定：
/// - `yaw`: 南 (+Z) = 0°, 西 (-X) = +90°, 北 (-Z) = ±180°, 东 (+X) = -90°
/// - `pitch`: 水平 = 0°, 低头向下 = +90°, 抬头向上 = -90°
pub fn step_yaw_pitch(from: (f64, f64, f64), to: (f64, f64, f64)) -> (f32, f32) {
    let dx = to.0 - from.0;
    let dy = to.1 - from.1;
    let dz = to.2 - from.2;
    let horiz = (dx * dx + dz * dz).sqrt();
    if horiz < 1e-9 && dy.abs() < 1e-9 {
        return (0.0, 0.0);
    }
    let yaw = (-dx).atan2(dz).to_degrees() as f32;
    let pitch = (-dy.atan2(horiz)).to_degrees() as f32;
    (yaw, pitch)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mc_blocks_263::block_by_name;

    fn fill_flat_floor(world: &mut WorldState, x0: i32, x1: i32, z0: i32, z1: i32, y: i32) {
        let stone = block_by_name("stone").unwrap().default_state_id;
        for x in x0..=x1 {
            for z in z0..=z1 {
                world.set_state_id(x, y, z, stone);
            }
        }
    }

    #[test]
    fn test_flat_straight_line() {
        let mut world = WorldState::new_overworld(true);
        fill_flat_floor(&mut world, -2, 12, -2, 2, 63);
        let cfg = PathConfig::default();
        let res = find_path(&world, (0, 64, 0), &PathGoal::Block(8, 64, 0), &cfg);
        assert!(res.found);
        assert!(!res.partial);
        assert_eq!(res.steps.last().map(|s| (s.x, s.y, s.z)), Some((8, 64, 0)));
        assert!(is_path_still_valid(&world, &res.steps, 0));
    }

    #[test]
    fn test_detour_around_wall() {
        let mut world = WorldState::new_overworld(true);
        let stone = block_by_name("stone").unwrap().default_state_id;
        fill_flat_floor(&mut world, -2, 10, -4, 4, 63);
        // x=3 上造一堵墙，z=-2..=2，留出 z=3 绕行通道
        for z in -2..=2 {
            world.set_state_id(3, 64, z, stone);
            world.set_state_id(3, 65, z, stone);
        }
        let cfg = PathConfig::default();
        let res = find_path(&world, (0, 64, 0), &PathGoal::Block(6, 64, 0), &cfg);
        assert!(res.found);
        assert!(res.steps.iter().all(|s| !(s.x == 3 && (-2..=2).contains(&s.z))));
    }

    #[test]
    fn test_step_up_and_down() {
        let mut world = WorldState::new_overworld(true);
        fill_flat_floor(&mut world, 0, 2, 0, 0, 63);
        fill_flat_floor(&mut world, 3, 5, 0, 0, 64); // 上 1 格台阶
        fill_flat_floor(&mut world, 6, 8, 0, 0, 62); // 下 2 格安全落差
        let cfg = PathConfig::default();
        let res = find_path(&world, (0, 64, 0), &PathGoal::Block(8, 63, 0), &cfg);
        assert!(res.found);
        assert!(res.steps.iter().any(|s| s.action == MoveAction::JumpUp));
        assert!(res.steps.iter().any(|s| s.action == MoveAction::FallDown));
    }

    #[test]
    fn test_refuses_high_cliff() {
        let mut world = WorldState::new_overworld(true);
        fill_flat_floor(&mut world, 0, 2, 0, 0, 63);
        fill_flat_floor(&mut world, 3, 5, 0, 0, 55); // 8 格致命悬崖
        let cfg = PathConfig {
            max_drop: 3,
            ..Default::default()
        };
        let res = find_path(&world, (0, 64, 0), &PathGoal::Block(4, 56, 0), &cfg);
        assert!(!res.found);
    }

    #[test]
    fn test_avoids_lava() {
        let mut world = WorldState::new_overworld(true);
        let lava = block_by_name("lava").unwrap().default_state_id;
        fill_flat_floor(&mut world, 0, 6, -3, 3, 63);
        // 在直线 x=3, z=-1..=1 铺岩浆
        for z in -1..=1 {
            world.set_state_id(3, 64, z, lava);
        }
        let cfg = PathConfig::default();
        let res = find_path(&world, (0, 64, 0), &PathGoal::Block(6, 64, 0), &cfg);
        assert!(res.found);
        assert!(res.steps.iter().all(|s| !world.is_lava(s.x, s.y, s.z)));
    }

    #[test]
    fn test_unreachable_returns_clear_status() {
        let mut world = WorldState::new_overworld(true);
        let stone = block_by_name("stone").unwrap().default_state_id;
        fill_flat_floor(&mut world, 0, 4, 0, 4, 63);
        // 把目标 (3, 64, 3) 四周完全封死
        for (dx, dz) in [(1, 0), (-1, 0), (0, 1), (0, -1)] {
            world.set_state_id(3 + dx, 64, 3 + dz, stone);
            world.set_state_id(3 + dx, 65, 3 + dz, stone);
        }
        let cfg = PathConfig::default();
        let res = find_path(&world, (0, 64, 0), &PathGoal::Block(3, 64, 3), &cfg);
        assert!(!res.found);
        assert_eq!(res.reason, "unreachable");
    }

    #[test]
    fn test_diagonal_no_corner_cutting() {
        let mut world = WorldState::new_overworld(true);
        let stone = block_by_name("stone").unwrap().default_state_id;
        fill_flat_floor(&mut world, 0, 3, 0, 3, 63);
        // 封住 (0,0) -> (1,1) 的两个肩位 (1,0) 和 (0,1)
        world.set_state_id(1, 64, 0, stone);
        world.set_state_id(1, 65, 0, stone);
        world.set_state_id(0, 64, 1, stone);
        world.set_state_id(0, 65, 1, stone);

        // 限制只允许走 Diagonal，应无法穿过墙角
        let cfg = PathConfig {
            allow_parkour: false,
            allow_diagonal: true,
            ..Default::default()
        };
        let res = find_path(&world, (0, 64, 0), &PathGoal::Block(1, 64, 1), &cfg);
        assert!(!res.found);
    }

    #[test]
    fn test_step_yaw_pitch_mc_convention() {
        let (yaw_s, pitch_s) = step_yaw_pitch((0.0, 64.0, 0.0), (0.0, 64.0, 5.0));
        assert!((yaw_s - 0.0).abs() < 1e-3);
        assert!((pitch_s - 0.0).abs() < 1e-3);

        let (yaw_e, _) = step_yaw_pitch((0.0, 64.0, 0.0), (5.0, 64.0, 0.0));
        assert!((yaw_e - (-90.0)).abs() < 1e-3);

        let (_, pitch_down) = step_yaw_pitch((0.0, 64.0, 0.0), (0.0, 59.0, 0.0));
        assert!((pitch_down - 90.0).abs() < 1e-3);

        let (_, pitch_up) = step_yaw_pitch((0.0, 64.0, 0.0), (0.0, 69.0, 0.0));
        assert!((pitch_up - (-90.0)).abs() < 1e-3);
    }
}
