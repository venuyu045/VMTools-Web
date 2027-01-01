//! 极简但严格对齐 Minecraft 26.3 / `prismarine-physics` 原版数值的客户端玩家物理引擎。
//!
//! 设计目标：
//! - 零外部重依赖、低内存占用，保持 `rust-afk-swarm` 轻量优势；
//! - 完整模拟玩家 AABB（0.6 × 1.8，潜行 1.5）与方块碰撞箱（整块/半砖/楼梯/地毯/雪层/床/栅栏/墙）；
//! - 严格对齐原版重力（0.08）、空气阻力（0.98）、地面摩擦/滑动（普通 0.6 / 冰 0.98 / 蓝冰 0.989 / 粘液 0.8）、
//!   地面/空中加速度、疾跑倍率（1.3）、潜行倍率（0.3）与边缘防掉落、自动跨台阶（step_height = 0.6）；
//! - 支持水中浮力/阻力、岩浆阻力、梯子/藤蔓攀爬、蛛网减速；
//! - 未加载区块保守按阻挡处理，防止 Bot 掉进虚空。

use serde_json::{json, Value};

use crate::blocks_ops::{compute_look_yaw_pitch, ControlState};
use crate::bot::Position;
use crate::world::WorldState;

// ──────────────────── MC 原版物理常量（逐项对齐 LivingEntity.java） ────────────────────
pub const PLAYER_WIDTH: f64 = 0.6;
pub const PLAYER_HALF_W: f64 = PLAYER_WIDTH * 0.5; // 0.3
pub const PLAYER_HEIGHT: f64 = 1.8;
pub const PLAYER_HEIGHT_SNEAK: f64 = 1.5;

pub const GRAVITY: f64 = 0.08;
pub const AIR_DRAG_Y: f64 = 0.98;
pub const AIR_DRAG_XZ: f64 = 0.91;
pub const TERMINAL_VELOCITY: f64 = -3.92;
pub const JUMP_VELOCITY: f64 = 0.42;
pub const STEP_HEIGHT: f64 = 0.6;

pub const WALK_SPEED: f64 = 0.1;
pub const SPRINT_MULT: f64 = 1.3;
pub const SNEAK_MULT: f64 = 0.3;
pub const AIR_ACCEL: f64 = 0.02;
pub const AIR_SPRINT_ACCEL: f64 = 0.026;
pub const MAGIC_GROUND_FACTOR: f64 = 0.16277136; // 0.6^3 * 0.75... -> MC 常量

pub const WATER_GRAVITY: f64 = 0.02;
pub const WATER_DRAG: f64 = 0.8;
pub const WATER_ACCEL: f64 = 0.02;
pub const LAVA_GRAVITY: f64 = 0.02;
pub const LAVA_DRAG: f64 = 0.5;
pub const CLIMB_UP_SPEED: f64 = 0.2;
pub const CLIMB_MAX_FALL: f64 = -0.15;

pub const EPS: f64 = 1e-7;

/// 轴对齐包围盒（AABB）。
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Aabb {
    pub min_x: f64,
    pub min_y: f64,
    pub min_z: f64,
    pub max_x: f64,
    pub max_y: f64,
    pub max_z: f64,
}

impl Aabb {
    #[inline]
    pub fn player_at(x: f64, y: f64, z: f64, sneak: bool) -> Self {
        let h = if sneak {
            PLAYER_HEIGHT_SNEAK
        } else {
            PLAYER_HEIGHT
        };
        Self {
            min_x: x - PLAYER_HALF_W,
            min_y: y,
            min_z: z - PLAYER_HALF_W,
            max_x: x + PLAYER_HALF_W,
            max_y: y + h,
            max_z: z + PLAYER_HALF_W,
        }
    }

    #[inline]
    pub fn offset(&self, dx: f64, dy: f64, dz: f64) -> Self {
        Self {
            min_x: self.min_x + dx,
            min_y: self.min_y + dy,
            min_z: self.min_z + dz,
            max_x: self.max_x + dx,
            max_y: self.max_y + dy,
            max_z: self.max_z + dz,
        }
    }

    #[inline]
    pub fn intersects(&self, o: &Aabb) -> bool {
        self.min_x < o.max_x - EPS
            && self.max_x > o.min_x + EPS
            && self.min_y < o.max_y - EPS
            && self.max_y > o.min_y + EPS
            && self.min_z < o.max_z - EPS
            && self.max_z > o.min_z + EPS
    }

    /// 沿 Y 轴扫掠裁剪 `dy`（对齐 MC `VoxelShape.collide`）。
    pub fn clip_y(&self, other: &Aabb, mut dy: f64) -> f64 {
        if self.max_x <= other.min_x + EPS
            || self.min_x >= other.max_x - EPS
            || self.max_z <= other.min_z + EPS
            || self.min_z >= other.max_z - EPS
        {
            return dy;
        }
        if dy > 0.0 && self.max_y <= other.min_y + EPS {
            let max = other.min_y - self.max_y;
            if max < dy {
                dy = max;
            }
        } else if dy < 0.0 && self.min_y >= other.max_y - EPS {
            let max = other.max_y - self.min_y;
            if max > dy {
                dy = max;
            }
        }
        dy
    }

    /// 沿 X 轴扫掠裁剪 `dx`。
    pub fn clip_x(&self, other: &Aabb, mut dx: f64) -> f64 {
        if self.max_y <= other.min_y + EPS
            || self.min_y >= other.max_y - EPS
            || self.max_z <= other.min_z + EPS
            || self.min_z >= other.max_z - EPS
        {
            return dx;
        }
        if dx > 0.0 && self.max_x <= other.min_x + EPS {
            let max = other.min_x - self.max_x;
            if max < dx {
                dx = max;
            }
        } else if dx < 0.0 && self.min_x >= other.max_x - EPS {
            let max = other.max_x - self.min_x;
            if max > dx {
                dx = max;
            }
        }
        dx
    }

    /// 沿 Z 轴扫掠裁剪 `dz`。
    pub fn clip_z(&self, other: &Aabb, mut dz: f64) -> f64 {
        if self.max_x <= other.min_x + EPS
            || self.min_x >= other.max_x - EPS
            || self.max_y <= other.min_y + EPS
            || self.min_y >= other.max_y - EPS
        {
            return dz;
        }
        if dz > 0.0 && self.max_z <= other.min_z + EPS {
            let max = other.min_z - self.max_z;
            if max < dz {
                dz = max;
            }
        } else if dz < 0.0 && self.min_z >= other.max_z - EPS {
            let max = other.max_z - self.min_z;
            if max > dz {
                dz = max;
            }
        }
        dz
    }
}

#[inline]
fn is_water_block(name: &str) -> bool {
    name.contains("water") || name.contains("bubble_column")
}

#[inline]
fn is_lava_block(name: &str) -> bool {
    name.contains("lava")
}

#[inline]
fn is_climbable_block(name: &str) -> bool {
    matches!(
        name,
        "ladder" | "vine" | "scaffolding" | "weeping_vines" | "weeping_vines_plant" | "twisting_vines" | "twisting_vines_plant"
    )
}

#[inline]
fn block_slipperiness(name: &str) -> f64 {
    match name {
        "ice" | "packed_ice" | "frosted_ice" => 0.98,
        "blue_ice" => 0.989,
        "slime_block" => 0.8,
        _ => 0.6,
    }
}

/// 返回指定方块坐标的碰撞箱列表（未加载区块返回保守整块防止坠入虚空）。
pub fn block_collision_boxes(world: &WorldState, bx: i32, by: i32, bz: i32) -> Option<Aabb> {
    if !world.enabled {
        return None;
    }
    let Some(info) = world.get_block_info(bx, by, bz) else {
        // 未加载区块保守当作实心墙，避免走入未知虚空
        return Some(Aabb {
            min_x: bx as f64,
            min_y: by as f64,
            min_z: bz as f64,
            max_x: bx as f64 + 1.0,
            max_y: by as f64 + 1.0,
            max_z: bz as f64 + 1.0,
        });
    };
    let n = info.name;
    if !info.solid
        || n == "air"
        || n == "cave_air"
        || n == "void_air"
        || is_water_block(n)
        || is_lava_block(n)
        || is_climbable_block(n)
        || n == "cobweb"
        || n == "sweet_berry_bush"
        || n.ends_with("_rail")
        || n == "rail"
        || n.ends_with("_pressure_plate")
        || n.ends_with("_button")
        || n.ends_with("_sign")
        || n.ends_with("_banner")
        || n == "torch"
        || n == "wall_torch"
        || n == "soul_torch"
        || n == "redstone_torch"
        || n == "tall_grass"
        || n == "short_grass"
        || n == "grass"
        || n == "fern"
        || n == "sugar_cane"
    {
        return None;
    }
    let fx = bx as f64;
    let fy = by as f64;
    let fz = bz as f64;
    // 精确常见非整块高度（半砖/楼梯/地毯/雪/床/栅栏/墙）
    let (h, inset) = if n.ends_with("_carpet") {
        (0.0625, 0.0)
    } else if n == "snow" {
        (0.125, 0.0)
    } else if n.ends_with("_slab") || n.ends_with("_stairs") {
        // 下半砖/楼梯底部：按 0.5 高度（auto stepHeight=0.6 可丝滑直接迈上！）
        (0.5, 0.0)
    } else if n.ends_with("_bed") {
        (0.5625, 0.0)
    } else if n == "soul_sand" || n == "mud" {
        (0.875, 0.0)
    } else if n == "farmland" || n == "dirt_path" {
        (0.9375, 0.0)
    } else if n.ends_with("_fence") || n.ends_with("_wall") {
        (1.5, 0.25)
    } else if n.ends_with("_fence_gate") {
        (1.5, 0.125)
    } else if n.ends_with("_trapdoor") {
        (0.1875, 0.0)
    } else if n.ends_with("chest") {
        (0.875, 0.0625)
    } else {
        (1.0, 0.0)
    };
    Some(Aabb {
        min_x: fx + inset,
        min_y: fy,
        min_z: fz + inset,
        max_x: fx + 1.0 - inset,
        max_y: fy + h,
        max_z: fz + 1.0 - inset,
    })
}

/// 收集与给定包围盒相交候选范围内的所有方块碰撞箱。
fn collect_boxes(world: &WorldState, region: &Aabb, out: &mut Vec<Aabb>) {
    out.clear();
    let x0 = (region.min_x - 0.5).floor() as i32;
    let x1 = (region.max_x + 0.5).floor() as i32;
    let y0 = (region.min_y - 1.0).floor() as i32;
    let y1 = (region.max_y + 0.5).floor() as i32;
    let z0 = (region.min_z - 0.5).floor() as i32;
    let z1 = (region.max_z + 0.5).floor() as i32;
    for bx in x0..=x1 {
        for bz in z0..=z1 {
            for by in y0..=y1 {
                if let Some(bb) = block_collision_boxes(world, bx, by, bz) {
                    out.push(bb);
                }
            }
        }
    }
}

/// 沿 `Y → X → Z` 做无 stepHeight 的单次扫掠碰撞。
fn collide_move(mut player: Aabb, mut dx: f64, mut dy: f64, mut dz: f64, boxes: &[Aabb]) -> (f64, f64, f64) {
    for b in boxes {
        dy = player.clip_y(b, dy);
    }
    player = player.offset(0.0, dy, 0.0);

    for b in boxes {
        dx = player.clip_x(b, dx);
    }
    player = player.offset(dx, 0.0, 0.0);

    for b in boxes {
        dz = player.clip_z(b, dz);
    }
    (dx, dy, dz)
}

/// 带 `STEP_HEIGHT = 0.6` 自动跨台阶的碰撞解算（对齐 MC `Entity.collide`）。
fn resolve_move_with_step(
    world: &WorldState,
    player: Aabb,
    dx: f64,
    dy: f64,
    dz: f64,
    was_on_ground: bool,
) -> (f64, f64, f64, bool, bool) {
    let sweep = Aabb {
        min_x: player.min_x.min(player.min_x + dx),
        min_y: player.min_y.min(player.min_y + dy),
        min_z: player.min_z.min(player.min_z + dz),
        max_x: player.max_x.max(player.max_x + dx),
        max_y: player.max_y.max(player.max_y + dy).max(player.max_y + STEP_HEIGHT),
        max_z: player.max_z.max(player.max_z + dz),
    };
    let mut boxes = Vec::with_capacity(24);
    collect_boxes(world, &sweep, &mut boxes);

    let (mut mdx, mut mdy, mut mdz) = collide_move(player, dx, dy, dz, &boxes);
    let hit_x = (dx - mdx).abs() > 1e-6;
    let hit_z = (dz - mdz).abs() > 1e-6;
    let hit_y = (dy - mdy).abs() > 1e-6;
    let mut on_ground = hit_y && dy < 0.0;

    // 脚下站地且发生水平碰撞时，尝试抬高 STEP_HEIGHT=0.6 跨过半砖/楼梯/地毯
    if (hit_x || hit_z) && (was_on_ground || on_ground) && (dx.abs() > 1e-6 || dz.abs() > 1e-6) {
        let step_up = collide_move(player, 0.0, STEP_HEIGHT, 0.0, &boxes).1;
        if step_up > 1e-4 {
            let lifted = player.offset(0.0, step_up, 0.0);
            let (sdx, _, sdz) = collide_move(lifted, dx, 0.0, dz, &boxes);
            let stepped = lifted.offset(sdx, 0.0, sdz);
            let drop = collide_move(stepped, 0.0, -step_up + mdy.min(0.0), 0.0, &boxes).1;
            let orig_hsq = mdx * mdx + mdz * mdz;
            let step_hsq = sdx * sdx + sdz * sdz;
            if step_hsq > orig_hsq + 1e-6 {
                mdx = sdx;
                mdy = step_up + drop;
                mdz = sdz;
                on_ground = true;
            }
        }
    }

    let horiz_collision = (dx - mdx).abs() > 1e-6 || (dz - mdz).abs() > 1e-6;
    (mdx, mdy, mdz, on_ground, horiz_collision)
}

/// 玩家物理运行时状态（每 50ms / 20Hz 调用一次 `step_tick`）。
#[derive(Debug, Clone)]
pub struct PlayerPhysics {
    pub vx: f64,
    pub vy: f64,
    pub vz: f64,
    pub on_ground: bool,
    pub horizontal_collision: bool,
    pub in_water: bool,
    pub in_lava: bool,
    pub on_climbable: bool,
    pub in_cobweb: bool,
}

impl Default for PlayerPhysics {
    fn default() -> Self {
        Self {
            vx: 0.0,
            vy: 0.0,
            vz: 0.0,
            on_ground: true,
            horizontal_collision: false,
            in_water: false,
            in_lava: false,
            on_climbable: false,
            in_cobweb: false,
        }
    }
}

impl PlayerPhysics {
    pub fn reset_velocity(&mut self) {
        self.vx = 0.0;
        self.vy = 0.0;
        self.vz = 0.0;
        self.horizontal_collision = false;
    }

    pub fn status_json(&self) -> Value {
        json!({
            "on_ground": self.on_ground,
            "horizontal_collision": self.horizontal_collision,
            "in_water": self.in_water,
            "in_lava": self.in_lava,
            "on_climbable": self.on_climbable,
            "vx": (self.vx * 1000.0).round() / 1000.0,
            "vy": (self.vy * 1000.0).round() / 1000.0,
            "vz": (self.vz * 1000.0).round() / 1000.0,
        })
    }

    /// 检查玩家当前脚底正下方是否存在支撑方块（用于 `on_ground` 初值及潜行防掉）。
    pub fn has_support_below(world: &WorldState, x: f64, y: f64, z: f64) -> bool {
        let foot = Aabb {
            min_x: x - PLAYER_HALF_W + 0.01,
            min_y: y - 0.08,
            min_z: z - PLAYER_HALF_W + 0.01,
            max_x: x + PLAYER_HALF_W - 0.01,
            max_y: y + 0.02,
            max_z: z + PLAYER_HALF_W - 0.01,
        };
        let mut boxes = Vec::with_capacity(8);
        collect_boxes(world, &foot, &mut boxes);
        boxes.iter().any(|b| foot.intersects(b))
    }

    /// 执行 1 个 MC 20Hz 物理 tick（50ms），返回本 tick 是否发生明显位移或落地状态变化。
    pub fn step_tick(
        &mut self,
        world: &WorldState,
        pos: &mut Position,
        yaw_deg: f32,
        controls: &ControlState,
        sprinting: bool,
    ) -> bool {
        if !world.enabled || world.loaded_chunk_count() == 0 {
            return false;
        }
        let prev = (pos.x, pos.y, pos.z);
        let prev_ground = self.on_ground;

        // 0) 采样环境方块（水/岩浆/梯子/蛛网/脚下摩擦力）
        let bx = pos.x.floor() as i32;
        let by = pos.y.floor() as i32;
        let bz = pos.z.floor() as i32;
        let feet_name = world.get_block_name(bx, by, bz).unwrap_or("air");
        let head_name = world.get_block_name(bx, by + 1, bz).unwrap_or("air");
        let below_name = world
            .get_block_name(bx, (pos.y - 0.2).floor() as i32, bz)
            .unwrap_or("air");
        self.in_water = is_water_block(feet_name) || is_water_block(head_name);
        self.in_lava = is_lava_block(feet_name) || is_lava_block(head_name);
        self.on_climbable = is_climbable_block(feet_name) || is_climbable_block(head_name);
        self.in_cobweb = feet_name == "cobweb" || head_name == "cobweb";

        // 1) 输入方向向量（strafe, forward）→ 转为 MC 世界坐标系水平加速度方向
        let mut forward = 0.0f64;
        if controls.forward {
            forward += 1.0;
        }
        if controls.backward {
            forward -= 1.0;
        }
        let mut strafe = 0.0f64;
        if controls.left {
            strafe += 1.0;
        }
        if controls.right {
            strafe -= 1.0;
        }
        let input_len = (forward * forward + strafe * strafe).sqrt();
        if input_len > 1.0 {
            forward /= input_len;
            strafe /= input_len;
        }
        if controls.sneak {
            forward *= SNEAK_MULT;
            strafe *= SNEAK_MULT;
        }

        // MC yaw 约定：0=+Z(南), -90=+X(东), +90=-X(西), ±180=-Z(北)
        let yaw_rad = (yaw_deg as f64).to_radians();
        let sin_y = yaw_rad.sin();
        let cos_y = yaw_rad.cos();
        let wish_x = strafe * cos_y - forward * sin_y;
        let wish_z = forward * cos_y + strafe * sin_y;

        // 2) 速度积分（严格对齐水中/岩浆/陆地/空中分支）
        if self.in_water {
            self.vx += wish_x * WATER_ACCEL;
            self.vz += wish_z * WATER_ACCEL;
            if controls.jump {
                self.vy += 0.04;
            }
            self.vy -= WATER_GRAVITY;
            self.vx *= WATER_DRAG;
            self.vy *= WATER_DRAG;
            self.vz *= WATER_DRAG;
        } else if self.in_lava {
            self.vx += wish_x * WATER_ACCEL;
            self.vz += wish_z * WATER_ACCEL;
            if controls.jump {
                self.vy += 0.04;
            }
            self.vy -= LAVA_GRAVITY;
            self.vx *= LAVA_DRAG;
            self.vy *= LAVA_DRAG;
            self.vz *= LAVA_DRAG;
        } else {
            // 跳跃初速度
            let mut jumped_this_tick = false;
            if controls.jump && self.on_ground {
                let jump_mul = if below_name == "honey_block" { 0.5 } else { 1.0 };
                self.vy = JUMP_VELOCITY * jump_mul;
                if sprinting && !controls.sneak && forward > 0.0 {
                    // 原版疾跑跳水平助推
                    self.vx -= sin_y * 0.2;
                    self.vz += cos_y * 0.2;
                }
                self.on_ground = false;
                jumped_this_tick = true;
            }

            let slip = if self.on_ground {
                block_slipperiness(below_name)
            } else {
                1.0
            };
            let base_speed = WALK_SPEED * if sprinting && !controls.sneak { SPRINT_MULT } else { 1.0 };
            let accel = if self.on_ground {
                base_speed * (MAGIC_GROUND_FACTOR / (slip * slip * slip))
            } else if sprinting && !controls.sneak {
                AIR_SPRINT_ACCEL
            } else {
                AIR_ACCEL
            };

            self.vx += wish_x * accel;
            self.vz += wish_z * accel;

            if self.on_climbable {
                if controls.jump || controls.forward {
                    self.vy = CLIMB_UP_SPEED;
                } else if controls.sneak {
                    self.vy = 0.0;
                } else {
                    self.vy = (self.vy - GRAVITY).max(CLIMB_MAX_FALL);
                }
            } else if !jumped_this_tick {
                // 对齐 MC 原版 LivingEntity.travel 顺序：起跳当 tick 先以 vy=0.42 移动，后续 tick 再施加重力与空气阻力
                // （否则最大跳高会从原版 1.252 格缩水成 0.907 格，连 1 格整块都跳不上去！）
                self.vy = (self.vy - GRAVITY) * AIR_DRAG_Y;
            }
            if self.vy < TERMINAL_VELOCITY {
                self.vy = TERMINAL_VELOCITY;
            }
            // 在本 tick 移动前按蛛网衰减
            if self.in_cobweb {
                self.vx *= 0.25;
                self.vy *= 0.05;
                self.vz *= 0.25;
            }
        }

        // 微小速度清零（防止浮点抖动每 tick 刷位置包）
        if self.vx.abs() < 0.003 {
            self.vx = 0.0;
        }
        if self.vz.abs() < 0.003 {
            self.vz = 0.0;
        }
        if self.vy.abs() < 0.003 && self.on_ground {
            self.vy = 0.0;
        }

        // 3) 潜行边缘防掉落保护
        let mut req_dx = self.vx;
        let mut req_dz = self.vz;
        if controls.sneak && self.on_ground {
            if req_dx.abs() > 1e-6 && !Self::has_support_below(world, pos.x + req_dx, pos.y, pos.z) {
                req_dx = 0.0;
                self.vx = 0.0;
            }
            if req_dz.abs() > 1e-6 && !Self::has_support_below(world, pos.x, pos.y, pos.z + req_dz) {
                req_dz = 0.0;
                self.vz = 0.0;
            }
        }

        // 4) 分轴 AABB 扫掠碰撞 + 自动跨台阶（step_height=0.6）
        let player_box = Aabb::player_at(pos.x, pos.y, pos.z, controls.sneak);
        let (mdx, mdy, mdz, new_ground, horiz_col) =
            resolve_move_with_step(world, player_box, req_dx, self.vy, req_dz, self.on_ground);

        pos.x += mdx;
        pos.y += mdy;
        pos.z += mdz;

        // 撞墙轴速度清零
        if (req_dx - mdx).abs() > 1e-6 {
            self.vx = 0.0;
        }
        if (req_dz - mdz).abs() > 1e-6 {
            self.vz = 0.0;
        }
        if (self.vy - mdy).abs() > 1e-6 {
            // 粘液块落地反弹（未潜行）
            if below_name == "slime_block" && !controls.sneak && self.vy < -0.15 {
                self.vy = -self.vy * 0.9;
            } else {
                self.vy = 0.0;
            }
        }

        // 更新地面/撞墙标志
        self.on_ground = new_ground || (self.vy <= 0.0 && Self::has_support_below(world, pos.x, pos.y, pos.z));
        self.horizontal_collision = horiz_col;

        // 5) 陆地阻力（放在移动之后，严格对齐 MC LivingEntity.travel 顺序）
        if !self.in_water && !self.in_lava {
            let slip = if self.on_ground {
                block_slipperiness(
                    world
                        .get_block_name(
                            pos.x.floor() as i32,
                            (pos.y - 0.2).floor() as i32,
                            pos.z.floor() as i32,
                        )
                        .unwrap_or("air"),
                )
            } else {
                1.0
            };
            let drag = if self.on_ground {
                slip * AIR_DRAG_XZ
            } else {
                AIR_DRAG_XZ
            };
            self.vx *= drag;
            self.vz *= drag;
        }

        let moved = (pos.x - prev.0).abs() > 1e-5
            || (pos.y - prev.1).abs() > 1e-5
            || (pos.z - prev.2).abs() > 1e-5;
        moved || self.on_ground != prev_ground
    }

    /// 给定目标点 `(tx, ty, tz)`，计算本 tick 应设置的转向角与按键输入（供直追与 A* 航点驱动）。
    pub fn steer_toward(
        &self,
        pos: (f64, f64, f64),
        target: (f64, f64, f64),
        prefer_jump: bool,
    ) -> (f32, f32, bool) {
        let (nyaw, npitch) = compute_look_yaw_pitch(
            (pos.0, pos.1 + 1.62, pos.2),
            (target.0, target.1 + 1.6, target.2),
        );
        let need_jump = prefer_jump
            || (target.1 - pos.1 > 0.65 && self.on_ground)
            || (self.horizontal_collision && self.on_ground)
            || (self.in_water && target.1 > pos.1 + 0.1);
        (nyaw, npitch, need_jump)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mc_blocks_263::block_by_name;

    fn flat_world(y_floor: i32) -> WorldState {
        let mut w = WorldState::new_overworld(true);
        let stone = block_by_name("stone").unwrap().default_state_id;
        for x in -10..=20 {
            for z in -10..=20 {
                w.set_state_id(x, y_floor, z, stone);
            }
        }
        w
    }

    #[test]
    fn test_gravity_fall_and_land_on_floor() {
        let w = flat_world(63);
        let mut pos = Position { x: 0.5, y: 67.0, z: 0.5 };
        let mut phys = PlayerPhysics::default();
        phys.on_ground = false;
        let ctrl = ControlState::default();
        for _ in 0..40 {
            phys.step_tick(&w, &mut pos, 0.0, &ctrl, false);
        }
        assert!(phys.on_ground, "应落到地面");
        assert!((pos.y - 64.0).abs() < 1e-4, "应精确停在石块顶面 y=64.0，实际 {}", pos.y);
        assert_eq!(phys.vy, 0.0);
    }

    #[test]
    fn test_walk_acceleration_and_wall_collision() {
        let mut w = flat_world(63);
        let stone = block_by_name("stone").unwrap().default_state_id;
        // 在 z=3 放一堵两格高墙
        for x in -2..=2 {
            w.set_state_id(x, 64, 3, stone);
            w.set_state_id(x, 65, 3, stone);
        }
        let mut pos = Position { x: 0.5, y: 64.0, z: 0.5 };
        let mut phys = PlayerPhysics::default();
        let mut ctrl = ControlState::default();
        ctrl.forward = true;
        // 朝 +Z (yaw=0) 行走 30 tick
        for _ in 0..30 {
            phys.step_tick(&w, &mut pos, 0.0, &ctrl, false);
        }
        assert!(pos.z <= 2.71 && pos.z >= 2.69, "玩家半宽 0.3 应挡在墙前 z=2.7，实际 {}", pos.z);
        assert!(phys.horizontal_collision, "应置 horizontal_collision 标志");
    }

    #[test]
    fn test_auto_step_over_slab_and_jump_full_block() {
        let mut w = flat_world(63);
        let slab = block_by_name("stone_slab").unwrap().default_state_id;
        let stone = block_by_name("stone").unwrap().default_state_id;
        w.set_state_id(0, 64, 2, slab);
        w.set_state_id(0, 64, 5, stone);

        // 先验证原版跳跃高度 ≈ 1.252 格（确保能轻松登上 1 格整块）
        {
            let mut jpos = Position { x: 0.5, y: 64.0, z: 0.5 };
            let mut jphys = PlayerPhysics::default();
            let mut jctrl = ControlState::default();
            jctrl.jump = true;
            let mut peak = 64.0f64;
            for _ in 0..12 {
                jphys.step_tick(&w, &mut jpos, 0.0, &jctrl, false);
                jctrl.jump = false;
                if jpos.y > peak {
                    peak = jpos.y;
                }
            }
            assert!(peak - 64.0 >= 1.20 && peak - 64.0 <= 1.30, "原版跳高应约为 1.252，实际 {}", peak - 64.0);
        }

        let mut pos = Position { x: 0.5, y: 64.0, z: 0.5 };
        let mut phys = PlayerPhysics::default();
        let mut ctrl = ControlState::default();
        ctrl.forward = true;
        // 自动迈上半砖 (0.5 <= step_height 0.6)
        for _ in 0..15 {
            phys.step_tick(&w, &mut pos, 0.0, &ctrl, false);
        }
        assert!(pos.y >= 64.49 && pos.z > 2.0, "应自动迈上半砖，pos=({},{},{})", pos.x, pos.y, pos.z);

        // 遇整块石头按跳跃能登上去
        ctrl.jump = true;
        for _ in 0..25 {
            phys.step_tick(&w, &mut pos, 0.0, &ctrl, false);
            if pos.y >= 65.0 && pos.z >= 5.0 {
                break;
            }
        }
        assert!(pos.y >= 64.99, "应跳上整块石头，pos=({},{},{})", pos.x, pos.y, pos.z);
    }

    #[test]
    fn test_sneak_prevents_falling_off_ledge() {
        let mut w = WorldState::new_overworld(true);
        let stone = block_by_name("stone").unwrap().default_state_id;
        // 只有 z=0..=2 有地板，z=3 以后是悬崖
        for x in -2..=2 {
            for z in 0..=2 {
                w.set_state_id(x, 63, z, stone);
            }
        }
        let mut pos = Position { x: 0.5, y: 64.0, z: 1.5 };
        let mut phys = PlayerPhysics::default();
        let mut ctrl = ControlState::default();
        ctrl.forward = true;
        ctrl.sneak = true;
        for _ in 0..40 {
            phys.step_tick(&w, &mut pos, 0.0, &ctrl, false);
        }
        assert!(pos.y >= 63.99, "潜行不应掉落悬崖，实际 y={}", pos.y);
        assert!(pos.z <= 3.31, "潜行应停在悬崖边缘，实际 z={}", pos.z);
    }

    #[test]
    fn test_unloaded_chunk_blocks_falling_into_void() {
        let w = WorldState::new_overworld(true);
        let mut pos = Position { x: 0.5, y: 64.0, z: 0.5 };
        let mut phys = PlayerPhysics::default();
        // 世界未加载区块时不做步进，位置保持不变
        assert!(!phys.step_tick(&w, &mut pos, 0.0, &ControlState::default(), false));
        assert_eq!(pos.y, 64.0);
    }

    #[test]
    fn test_water_buoyancy_lifts_player() {
        let mut w = flat_world(60);
        let water = block_by_name("water").unwrap().default_state_id;
        for y in 61..=66 {
            w.set_state_id(0, y, 0, water);
        }
        let mut pos = Position { x: 0.5, y: 62.0, z: 0.5 };
        let mut phys = PlayerPhysics::default();
        phys.on_ground = false;
        let mut ctrl = ControlState::default();
        ctrl.jump = true;
        for _ in 0..20 {
            phys.step_tick(&w, &mut pos, 0.0, &ctrl, false);
        }
        assert!(phys.in_water);
        assert!(pos.y > 63.0, "在水中按住跳跃应上浮，实际 y={}", pos.y);
    }
}
