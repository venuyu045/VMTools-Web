//! MC 26.3（协议 777）按需世界区块存储与扫描模块。
//!
//! 二进制格式严格核对自 `mineflayer-bots/mc-data-26.3/data/pc/26.3/protocol.json`
//! 与 `prismarine-chunk` 1.21.5+（`noSizePrefix = true`）实现：
//! - `map_chunk` (0x2e): `x:i32, z:i32, heightmaps[], chunkData:ByteArray, blockEntities[], light...`
//! - 每个 16×16×16 section: `solidBlockCount:i16, blockStates:PalettedContainer(4096), biomes:PalettedContainer(64)`
//! - 1.21.5+/26.3 的 PalettedContainer **不再写入** data array length VarInt 前缀，
//!   `bits == 0` 单一值容器也不再带末尾 `0u8`；long 数组长度由 `ceil(capacity / floor(64 / bits))` 推导。
//! - `block_change` (0x08): `location:position, type:varint`
//! - `multi_block_change` (0x56): `chunkCoordinates(x:22,z:22,y:20), records:varint[](state_id<<12 | x<<8 | z<<4 | y)`
//! - `unload_chunk` (0x26): `chunkZ:i32, chunkX:i32`（**注意：Z 在前，X 在后！**）

use std::collections::{HashMap, HashSet};

use serde_json::{json, Value};

use crate::mc_blocks_263::{
    block_by_name, block_by_state_id, is_air_state, is_container_block_name,
    is_falling_block_name, is_interactive_block_name, is_liquid_state, is_usable_reference,
    BlockInfo,
};
use crate::varint::{
    read_block_pos, read_i32, read_i64, read_u8, read_u16, read_u64, read_varint,
    read_varint_bytes,
};

/// 单个 16×16×16 区块段体素数量。
pub const SECTION_VOLUME: usize = 16 * 16 * 16;
/// 单个 4×4×4 生物群系段条目数量。
const BIOME_VOLUME: usize = 4 * 4 * 4;
/// 方块间接调色盘最大位宽（>8 切换直接调色盘）。
const MAX_INDIRECT_BLOCK_BITS: u8 = 8;
/// 生物群系间接调色盘最大位宽（>3 切换直接调色盘）。
const MAX_INDIRECT_BIOME_BITS: u8 = 3;
/// 默认最大缓存区块数（超出按距中心最近原则驱逐最远区块）。
pub const DEFAULT_MAX_CHUNKS: usize = 256;
/// `scan_region_blocks` 默认单元格上限（对齐 `handlers/blocks.js` 1e6）。
pub const DEFAULT_BOX_MAX_CELLS: usize = 1_000_000;
/// 单次扫描返回结果硬上限：防止一次请求构造数十万 JSON 对象阻塞单线程守护进程/OOM。
pub const MAX_SCAN_RESULTS: usize = 20_000;

/// 压缩后的区块段方块存储：
/// - `Single`: 整段同一种方块（仅约 16B，天空/纯石头段零开销）
/// - `Indirect`: 调色盘 ≤ 256 种方块（`indices` 4KB + 调色盘，支持 O(调色盘长度) 快速跳过）
/// - `Direct`: 超过 256 种方块（`Box<[u32; 4096]>` 16KB，无损支持任意 stateId）
#[derive(Debug, Clone)]
enum SectionData {
    Single(u32),
    Indirect {
        palette: Vec<u32>,
        indices: Box<[u8; SECTION_VOLUME]>,
    },
    Direct(Box<[u32; SECTION_VOLUME]>),
}

impl SectionData {
    #[inline]
    fn get(&self, idx: usize) -> u32 {
        match self {
            SectionData::Single(v) => *v,
            SectionData::Indirect { palette, indices } => {
                let pi = indices[idx] as usize;
                palette.get(pi).copied().unwrap_or(0)
            }
            SectionData::Direct(arr) => arr[idx],
        }
    }

    fn set(&mut self, idx: usize, state_id: u32) {
        match self {
            SectionData::Single(v) => {
                if *v == state_id {
                    return;
                }
                let old = *v;
                let mut indices = Box::new([0u8; SECTION_VOLUME]);
                indices[idx] = 1;
                *self = SectionData::Indirect {
                    palette: vec![old, state_id],
                    indices,
                };
            }
            SectionData::Indirect { palette, indices } => {
                if let Some(pos) = palette.iter().position(|&p| p == state_id) {
                    indices[idx] = pos as u8;
                    return;
                }
                if palette.len() < 256 {
                    let pos = palette.len() as u8;
                    palette.push(state_id);
                    indices[idx] = pos;
                    return;
                }
                // 超过 256 种不同 stateId，平滑升级为 Direct 存储
                let mut arr = Box::new([0u32; SECTION_VOLUME]);
                for (i, dst) in arr.iter_mut().enumerate() {
                    *dst = palette.get(indices[i] as usize).copied().unwrap_or(0);
                }
                arr[idx] = state_id;
                *self = SectionData::Direct(arr);
            }
            SectionData::Direct(arr) => {
                arr[idx] = state_id;
            }
        }
    }

    /// 检查调色盘中是否可能包含满足谓词的 stateId（用于快速整段剪枝）。
    fn may_contain<F>(&self, mut pred: F) -> bool
    where
        F: FnMut(u32) -> bool,
    {
        match self {
            SectionData::Single(v) => pred(*v),
            SectionData::Indirect { palette, .. } => palette.iter().any(|&v| pred(v)),
            SectionData::Direct(_) => true,
        }
    }

    /// 估算该段堆内存占用（字节）。
    fn estimated_bytes(&self) -> usize {
        match self {
            SectionData::Single(_) => std::mem::size_of::<Self>(),
            SectionData::Indirect { palette, .. } => {
                std::mem::size_of::<Self>()
                    + SECTION_VOLUME
                    + palette.capacity() * std::mem::size_of::<u32>()
            }
            SectionData::Direct(_) => {
                std::mem::size_of::<Self>() + SECTION_VOLUME * std::mem::size_of::<u32>()
            }
        }
    }
}

/// 单个 16×16 区块列。
#[derive(Debug, Clone)]
pub struct ChunkColumn {
    sections: Vec<SectionData>,
    /// 各段服务端上报的非空气方块计数（仅作调试/统计参考）。
    #[allow(dead_code)]
    solid_counts: Vec<i16>,
}

impl ChunkColumn {
    fn new_empty(num_sections: usize) -> Self {
        Self {
            sections: vec![SectionData::Single(0); num_sections],
            solid_counts: vec![0; num_sections],
        }
    }

    fn estimated_bytes(&self) -> usize {
        let sec_sum: usize = self.sections.iter().map(|s| s.estimated_bytes()).sum();
        sec_sum
            + self.solid_counts.capacity() * std::mem::size_of::<i16>()
            + std::mem::size_of::<Self>()
    }
}

/// 计算 section 内方块索引：`(y << 8) | (z << 4) | x`。
#[inline]
fn section_block_index(lx: usize, ly: usize, lz: usize) -> usize {
    (ly << 8) | (lz << 4) | lx
}

/// 解码 VarLong（兼容标准 VarInt；最多 10 字节，严格防溢出与越界）。
fn read_varlong_u64(buf: &[u8], cursor: &mut usize) -> Result<u64, String> {
    let mut num_read = 0u32;
    let mut result = 0u64;
    loop {
        let byte = read_u8(buf, cursor).map_err(|e| format!("VarLong EOF: {e}"))?;
        if num_read == 9 && (byte & 0xfe) != 0 {
            return Err("VarLong 超过 64 位".to_string());
        }
        result |= ((byte & 0x7f) as u64) << (7 * num_read);
        num_read += 1;
        if (byte & 0x80) == 0 {
            break;
        }
    }
    Ok(result)
}

/// 跳过 `map_chunk` 的 heightmaps 数组（26.3 格式：VarInt 条目数，每条 type:VarInt + data:i64[]）。
fn skip_heightmaps(buf: &[u8], cursor: &mut usize) -> Result<(), String> {
    let count = read_varint(buf, cursor).map_err(|e| format!("读取 heightmaps 数量失败: {e}"))?;
    if count < 0 || count > 64 {
        return Err(format!("非法 heightmaps 数量: {count}"));
    }
    for _ in 0..count {
        let _hm_type =
            read_varint(buf, cursor).map_err(|e| format!("读取 heightmap type 失败: {e}"))?;
        let data_len =
            read_varint(buf, cursor).map_err(|e| format!("读取 heightmap data 长度失败: {e}"))?;
        if data_len < 0 || data_len > 4096 {
            return Err(format!("非法 heightmap data 长度: {data_len}"));
        }
        // 使用 read_i64 严格验证边界；对于较大数组直接检查剩余字节后前进
        if data_len <= 8 {
            for _ in 0..data_len {
                let _ = read_i64(buf, cursor)
                    .map_err(|e| format!("读取 heightmap long 失败: {e}"))?;
            }
        } else {
            let skip = (data_len as usize)
                .checked_mul(8)
                .ok_or_else(|| "heightmap 字节长度溢出".to_string())?;
            if buf.len().saturating_sub(*cursor) < skip {
                return Err("heightmap data 越界".to_string());
            }
            *cursor += skip;
        }
    }
    Ok(())
}

/// 解码 MC 1.21.5+（含 26.3 / 协议 777）方块调色盘容器（无 dataArrayLength 前缀）。
fn read_block_paletted_container(buf: &[u8], cursor: &mut usize) -> Result<SectionData, String> {
    let bits = read_u8(buf, cursor).map_err(|e| format!("读取 block bitsPerEntry 失败: {e}"))?;

    // 情况 1：单一值调色盘（bits == 0，26.3 无末尾额外字节）
    if bits == 0 {
        let single_val =
            read_varint(buf, cursor).map_err(|e| format!("读取单一值 stateId 失败: {e}"))?;
        if single_val < 0 {
            return Err(format!("非法单一值 stateId: {single_val}"));
        }
        return Ok(SectionData::Single(single_val as u32));
    }

    if bits > 32 {
        return Err(format!("非法 block bitsPerEntry: {bits}"));
    }

    let values_per_long = 64usize / (bits as usize);
    if values_per_long == 0 {
        return Err(format!("非法 block bitsPerEntry: {bits}"));
    }
    let long_count = (SECTION_VOLUME + values_per_long - 1) / values_per_long;
    let mask: u64 = if bits >= 32 {
        u32::MAX as u64
    } else {
        (1u64 << bits) - 1
    };

    // 情况 2：间接调色盘（1..=8）
    if bits <= MAX_INDIRECT_BLOCK_BITS {
        let palette_len =
            read_varint(buf, cursor).map_err(|e| format!("读取 block 调色盘长度失败: {e}"))?;
        if palette_len < 0 || palette_len > SECTION_VOLUME as i32 {
            return Err(format!("非法 block 调色盘长度: {palette_len}"));
        }
        let mut palette = Vec::with_capacity(palette_len as usize);
        for _ in 0..palette_len {
            let sid =
                read_varint(buf, cursor).map_err(|e| format!("读取 block 调色盘项失败: {e}"))?;
            if sid < 0 {
                return Err(format!("非法调色盘 stateId: {sid}"));
            }
            palette.push(sid as u32);
        }

        // MC 1.16+ packed longs 不跨 i64 边界；MC 1.21.5+ 无长度前缀
        let needed_bytes = long_count
            .checked_mul(8)
            .ok_or_else(|| "block long 数组字节数溢出".to_string())?;
        if buf.len().saturating_sub(*cursor) < needed_bytes {
            return Err(format!(
                "block 间接调色盘数据越界: need={needed_bytes}, remain={}",
                buf.len().saturating_sub(*cursor)
            ));
        }

        // 调色盘条目 <= 256 使用紧凑 Indirect，否则降级 Direct（理论 bits<=8 时 len<=256）
        if palette.len() <= 256 {
            let mut indices = Box::new([0u8; SECTION_VOLUME]);
            let mut idx = 0usize;
            for _ in 0..long_count {
                let raw = read_u64(buf, cursor)
                    .map_err(|e| format!("读取 block packed long 失败: {e}"))?;
                for j in 0..values_per_long {
                    if idx >= SECTION_VOLUME {
                        break;
                    }
                    let pi = ((raw >> (j * bits as usize)) & mask) as usize;
                    indices[idx] = if pi < palette.len() { pi as u8 } else { 0 };
                    idx += 1;
                }
            }
            // 若调色盘恰好为空则返回单一空气段
            if palette.is_empty() {
                return Ok(SectionData::Single(0));
            }
            return Ok(SectionData::Indirect { palette, indices });
        }

        let mut arr = Box::new([0u32; SECTION_VOLUME]);
        let mut idx = 0usize;
        for _ in 0..long_count {
            let raw = read_u64(buf, cursor)
                .map_err(|e| format!("读取 block packed long 失败: {e}"))?;
            for j in 0..values_per_long {
                if idx >= SECTION_VOLUME {
                    break;
                }
                let pi = ((raw >> (j * bits as usize)) & mask) as usize;
                arr[idx] = palette.get(pi).copied().unwrap_or(0);
                idx += 1;
            }
        }
        return Ok(SectionData::Direct(arr));
    }

    // 情况 3：直接调色盘（>= 9，MC 26.3 实际为 16 位）
    let needed_bytes = long_count
        .checked_mul(8)
        .ok_or_else(|| "direct block long 数组字节数溢出".to_string())?;
    if buf.len().saturating_sub(*cursor) < needed_bytes {
        return Err(format!(
            "block 直接调色盘数据越界: need={needed_bytes}, remain={}",
            buf.len().saturating_sub(*cursor)
        ));
    }
    let mut arr = Box::new([0u32; SECTION_VOLUME]);
    let mut idx = 0usize;
    for _ in 0..long_count {
        let raw =
            read_u64(buf, cursor).map_err(|e| format!("读取 direct packed long 失败: {e}"))?;
        for j in 0..values_per_long {
            if idx >= SECTION_VOLUME {
                break;
            }
            arr[idx] = ((raw >> (j * bits as usize)) & mask) as u32;
            idx += 1;
        }
    }
    Ok(SectionData::Direct(arr))
}

/// 跳过生物群系调色盘容器（MC 1.21.5+/26.3 无长度前缀，capacity=64）。
fn skip_biome_paletted_container(buf: &[u8], cursor: &mut usize) -> Result<(), String> {
    let bits = read_u8(buf, cursor).map_err(|e| format!("读取 biome bitsPerEntry 失败: {e}"))?;
    if bits == 0 {
        let _ = read_varint(buf, cursor).map_err(|e| format!("读取单一值 biome 失败: {e}"))?;
        return Ok(());
    }
    if bits > 32 {
        return Err(format!("非法 biome bitsPerEntry: {bits}"));
    }
    if bits <= MAX_INDIRECT_BIOME_BITS {
        let palette_len =
            read_varint(buf, cursor).map_err(|e| format!("读取 biome 调色盘长度失败: {e}"))?;
        if palette_len < 0 || palette_len > 1024 {
            return Err(format!("非法 biome 调色盘长度: {palette_len}"));
        }
        for _ in 0..palette_len {
            let _ = read_varint(buf, cursor)
                .map_err(|e| format!("读取 biome 调色盘项失败: {e}"))?;
        }
    }
    let values_per_long = 64usize / (bits as usize);
    let long_count = (BIOME_VOLUME + values_per_long - 1) / values_per_long;
    let skip = long_count
        .checked_mul(8)
        .ok_or_else(|| "biome long 数组字节数溢出".to_string())?;
    if buf.len().saturating_sub(*cursor) < skip {
        return Err(format!(
            "biome 数据越界: need={skip}, remain={}",
            buf.len().saturating_sub(*cursor)
        ));
    }
    *cursor += skip;
    Ok(())
}

/// 安全跳过 `map_chunk` 尾部 optional blockEntities/light 中的 `bitset263` / `ByteArray` 片段。
///
/// 当前 `on_map_chunk` 在读取完带长度前缀的 `chunkData` 后即已获取全部方块段数据，
/// 此函数保留用于校验不含 NBT 的光照掩码与数组越界安全。
#[allow(dead_code)]
fn skip_light_data_if_present(buf: &[u8], cursor: &mut usize) {
    // 4 个 bitset263 掩码（VarInt 字节长 + bytes）
    for _ in 0..4 {
        if *cursor >= buf.len() {
            return;
        }
        if read_varint_bytes(buf, cursor).is_err() {
            return;
        }
    }
    // skyLight / blockLight：VarInt 段数 × (VarInt 字节长 + bytes)
    for _ in 0..2 {
        let Ok(cnt) = read_varint(buf, cursor) else {
            return;
        };
        if cnt < 0 || cnt > 256 {
            return;
        }
        for _ in 0..cnt {
            if read_varint_bytes(buf, cursor).is_err() {
                return;
            }
        }
    }
}

/// 标准化方块名（去除 `minecraft:` 命名空间并转小写）。
#[inline]
fn normalize_block_name(name: &str) -> String {
    name.strip_prefix("minecraft:")
        .unwrap_or(name)
        .to_ascii_lowercase()
}

/// 构造可选方块名匹配集合；`None` 或空切片返回 `None`（不过滤）。
fn build_match_set(matching: Option<&[String]>) -> Option<HashSet<String>> {
    let list = matching?;
    let set: HashSet<String> = list
        .iter()
        .flat_map(|s| s.split(','))
        .map(|s| normalize_block_name(s.trim()))
        .filter(|s| !s.is_empty())
        .collect();
    if set.is_empty() {
        None
    } else {
        Some(set)
    }
}

/// 世界按需区块缓存与方块查询/扫描状态。
#[derive(Debug, Clone)]
pub struct WorldState {
    /// 是否启用世界区块存储（挂机模式默认 false，省去所有区块解码与内存占用）。
    pub enabled: bool,
    /// 世界最低 Y（主世界 -64，下界/末地 0）。
    pub min_y: i32,
    /// 世界总高度（主世界 384，下界/末地 256）。
    pub height: i32,
    /// 最大缓存区块数量（默认 256，超出按距中心最近驱逐最远区块）。
    pub max_chunks: usize,
    /// 缓存的区块列，键为 `(chunk_x, chunk_z)`。
    chunks: HashMap<(i32, i32), ChunkColumn>,
    /// 最近一次记录的参考中心区块坐标（用于 `max_chunks` 超限驱逐）。
    center_chunk: Option<(i32, i32)>,
}

impl Default for WorldState {
    fn default() -> Self {
        Self::new_overworld(false)
    }
}

impl WorldState {
    /// 创建主世界配置（`min_y = -64`, `height = 384`, `max_chunks = 256`）。
    pub fn new_overworld(enabled: bool) -> Self {
        Self::new(enabled, -64, 384, DEFAULT_MAX_CHUNKS)
    }

    /// 创建下界/末地配置（`min_y = 0`, `height = 256`, `max_chunks = 256`）。
    pub fn new_nether_or_end(enabled: bool) -> Self {
        Self::new(enabled, 0, 256, DEFAULT_MAX_CHUNKS)
    }

    /// 自定义世界高度与缓存上限。
    pub fn new(enabled: bool, min_y: i32, height: i32, max_chunks: usize) -> Self {
        let aligned_h = (height.max(16) / 16) * 16;
        Self {
            enabled,
            min_y,
            height: aligned_h,
            max_chunks,
            chunks: HashMap::new(),
            center_chunk: None,
        }
    }

    /// 根据维度名更新 `min_y` 与 `height`（维度切换时自动清空旧区块）。
    pub fn set_dimension(&mut self, dimension: &str) {
        let d = dimension.to_ascii_lowercase();
        let (new_min_y, new_height) = if d.contains("nether") || d.contains("the_end") {
            (0, 256)
        } else {
            (-64, 384)
        };
        if new_min_y != self.min_y || new_height != self.height {
            self.min_y = new_min_y;
            self.height = new_height;
            self.chunks.clear();
        }
    }

    /// 更新驱逐策略使用的玩家中心坐标。
    pub fn set_center(&mut self, center_x: f64, center_z: f64) {
        let cx = (center_x.floor() as i32).div_euclid(16);
        let cz = (center_z.floor() as i32).div_euclid(16);
        self.center_chunk = Some((cx, cz));
    }

    #[inline]
    pub fn num_sections(&self) -> usize {
        (self.height / 16) as usize
    }

    #[inline]
    pub fn max_y(&self) -> i32 {
        self.min_y + self.height - 1
    }

    /// 解码 MC 26.3 `map_chunk` (0x2e) 载荷并存入缓存。
    pub fn on_map_chunk(&mut self, payload: &[u8]) -> Result<(i32, i32), String> {
        let mut cursor = 0usize;
        let cx = read_i32(payload, &mut cursor).map_err(|e| format!("读取 chunkX 失败: {e}"))?;
        let cz = read_i32(payload, &mut cursor).map_err(|e| format!("读取 chunkZ 失败: {e}"))?;

        // 跳过 heightmaps 数组
        skip_heightmaps(payload, &mut cursor)?;

        // 读取带 VarInt 长度前缀的 chunkData 字节流
        let chunk_data =
            read_varint_bytes(payload, &mut cursor).map_err(|e| format!("读取 chunkData 失败: {e}"))?;

        // chunkData 已自带长度边界，后续 blockEntities(含可选 NBT) / light 可安全不解析
        let num_sections = self.num_sections();
        let mut col = ChunkColumn::new_empty(num_sections);
        let mut data_cursor = 0usize;

        for si in 0..num_sections {
            if data_cursor >= chunk_data.len() {
                if si == 0 && !chunk_data.is_empty() {
                    return Err("chunkData 首段异常提前结束".to_string());
                }
                break;
            }
            // solidBlockCount 为大端 i16（MC wire 定义为 short）
            let solid_count = read_u16(&chunk_data, &mut data_cursor)
                .map_err(|e| format!("读取 section[{si}] solidBlockCount 失败: {e}"))?
                as i16;
            // MC 26.1+（含 26.3 / 协议 777）：新增 2 字节 fluidCount (i16)
            let _fluid_count = read_u16(&chunk_data, &mut data_cursor)
                .map_err(|e| format!("读取 section[{si}] fluidCount 失败: {e}"))?
                as i16;
            let section = read_block_paletted_container(&chunk_data, &mut data_cursor)
                .map_err(|e| format!("解析 section[{si}] 方块容器失败: {e}"))?;
            // 跳过紧随其后的 biome 容器
            skip_biome_paletted_container(&chunk_data, &mut data_cursor)
                .map_err(|e| format!("跳过 section[{si}] biome 容器失败: {e}"))?;

            col.solid_counts[si] = solid_count;
            col.sections[si] = section;
        }

        // 严控内存：插入新区块前若超过 max_chunks，按距玩家最近原则驱逐最远区块
        if self.max_chunks == 0 {
            return Ok((cx, cz));
        }
        if !self.chunks.contains_key(&(cx, cz)) {
            let ref_center = self.center_chunk.unwrap_or((cx, cz));
            while self.chunks.len() >= self.max_chunks {
                if !self.evict_farthest_chunk(ref_center.0, ref_center.1) {
                    break;
                }
            }
        }
        self.chunks.insert((cx, cz), col);
        Ok((cx, cz))
    }

    /// 驱逐距离 `(ref_cx, ref_cz)` 最远的已缓存区块。
    fn evict_farthest_chunk(&mut self, ref_cx: i32, ref_cz: i32) -> bool {
        let victim = self
            .chunks
            .keys()
            .copied()
            .max_by_key(|&(cx, cz)| {
                let dx = (cx as i64) - (ref_cx as i64);
                let dz = (cz as i64) - (ref_cz as i64);
                dx * dx + dz * dz
            });
        if let Some(key) = victim {
            self.chunks.remove(&key);
            true
        } else {
            false
        }
    }

    /// 解码 MC 26.3 `block_change` (0x08) 并就地更新已缓存区块。
    pub fn on_block_change(&mut self, payload: &[u8]) -> Option<(i32, i32, i32, u32)> {
        let mut cursor = 0usize;
        let (x, y, z) = read_block_pos(payload, &mut cursor).ok()?;
        let state_id = read_varint(payload, &mut cursor).ok()?;
        if state_id < 0 {
            return None;
        }
        let sid = state_id as u32;
        self.set_state_id_if_loaded(x, y, z, sid);
        Some((x, y, z, sid))
    }

    /// 解码 MC 26.3 `multi_block_change` (0x56)：
    /// `chunkCoordinates`（x:22, z:22, y:20 有符号位域）+ `records`（VarLong/VarInt 数组：`state_id << 12 | x<<8 | z<<4 | y`）。
    pub fn on_multi_block_change(&mut self, payload: &[u8]) -> usize {
        let mut cursor = 0usize;
        let Ok(section_pos) = read_i64(payload, &mut cursor) else {
            return 0;
        };
        let sec_x = (section_pos >> 42) as i32;
        let sec_z = ((section_pos << 22) >> 42) as i32;
        let sec_y = ((section_pos << 44) >> 44) as i32;

        let Ok(count) = read_varint(payload, &mut cursor) else {
            return 0;
        };
        if count <= 0 || count > SECTION_VOLUME as i32 * 4 {
            return 0;
        }

        let base_x = sec_x.saturating_mul(16);
        let base_y = sec_y.saturating_mul(16);
        let base_z = sec_z.saturating_mul(16);
        let si = match self.section_index_for_y(base_y) {
            Some(i) => i,
            None => return 0,
        };

        let mut updated = 0usize;
        for _ in 0..count {
            let Ok(record) = read_varlong_u64(payload, &mut cursor) else {
                break;
            };
            let state_id = (record >> 12) as u32;
            let local_x = ((record >> 8) & 0x0f) as usize;
            let local_z = ((record >> 4) & 0x0f) as usize;
            let local_y = (record & 0x0f) as usize;

            if let Some(col) = self.chunks.get_mut(&(sec_x, sec_z)) {
                let idx = section_block_index(local_x, local_y, local_z);
                col.sections[si].set(idx, state_id);
                updated += 1;
            } else {
                // 区块未加载时仍按已解析计数（避免误以为格式解析失败）；也可直接跳过
                let _ = (base_x, base_z);
            }
        }
        updated
    }

    /// 解码 MC 26.3 `unload_chunk` (0x26)：**顺序为 `chunkZ: i32`, `chunkX: i32`！**
    pub fn on_unload_chunk(&mut self, payload: &[u8]) {
        let mut cursor = 0usize;
        let Ok(chunk_z) = read_i32(payload, &mut cursor) else {
            return;
        };
        let Ok(chunk_x) = read_i32(payload, &mut cursor) else {
            return;
        };
        self.chunks.remove(&(chunk_x, chunk_z));
    }

    /// 驱逐超出以 `(center_x, center_z)` 为中心、半径 `radius_chunks`（切比雪夫距离）以外的区块。
    pub fn trim_far_chunks(&mut self, center_x: f64, center_z: f64, radius_chunks: i32) {
        let ccx = (center_x.floor() as i32).div_euclid(16);
        let ccz = (center_z.floor() as i32).div_euclid(16);
        self.center_chunk = Some((ccx, ccz));
        let r = radius_chunks.max(0);
        self.chunks
            .retain(|&(cx, cz), _| (cx - ccx).abs() <= r && (cz - ccz).abs() <= r);
    }

    /// 清空所有已缓存区块。
    pub fn clear(&mut self) {
        self.chunks.clear();
    }

    #[inline]
    fn section_index_for_y(&self, y: i32) -> Option<usize> {
        if y < self.min_y || y > self.max_y() {
            return None;
        }
        Some(((y - self.min_y) >> 4) as usize)
    }

    /// 获取指定世界坐标的 block stateId；区块未加载或 Y 越界返回 `None`。
    pub fn get_state_id(&self, x: i32, y: i32, z: i32) -> Option<u32> {
        let si = self.section_index_for_y(y)?;
        let cx = x.div_euclid(16);
        let cz = z.div_euclid(16);
        let col = self.chunks.get(&(cx, cz))?;
        let lx = x.rem_euclid(16) as usize;
        let ly = (y - self.min_y).rem_euclid(16) as usize;
        let lz = z.rem_euclid(16) as usize;
        Some(col.sections[si].get(section_block_index(lx, ly, lz)))
    }

    /// 获取指定世界坐标的静态方块定义（查表 `mc_blocks_263`）。
    pub fn get_block_info(&self, x: i32, y: i32, z: i32) -> Option<&'static BlockInfo> {
        let sid = self.get_state_id(x, y, z)?;
        block_by_state_id(sid)
    }

    /// 获取指定世界坐标的方块名称。
    pub fn get_block_name(&self, x: i32, y: i32, z: i32) -> Option<&'static str> {
        self.get_block_info(x, y, z).map(|b| b.name)
    }

    /// 仅在目标区块已加载时写入 stateId（用于网络增量包更新）。
    fn set_state_id_if_loaded(&mut self, x: i32, y: i32, z: i32, state_id: u32) -> bool {
        let Some(si) = self.section_index_for_y(y) else {
            return false;
        };
        let cx = x.div_euclid(16);
        let cz = z.div_euclid(16);
        let Some(col) = self.chunks.get_mut(&(cx, cz)) else {
            return false;
        };
        let lx = x.rem_euclid(16) as usize;
        let ly = (y - self.min_y).rem_euclid(16) as usize;
        let lz = z.rem_euclid(16) as usize;
        col.sections[si].set(section_block_index(lx, ly, lz), state_id);
        true
    }

    /// 设置指定世界坐标的 stateId；若目标区块尚未存在则自动创建空区块列（用于测试/本地同步）。
    pub fn set_state_id(&mut self, x: i32, y: i32, z: i32, state_id: u32) {
        let Some(si) = self.section_index_for_y(y) else {
            return;
        };
        let cx = x.div_euclid(16);
        let cz = z.div_euclid(16);
        let num_sections = self.num_sections();
        let col = self
            .chunks
            .entry((cx, cz))
            .or_insert_with(|| ChunkColumn::new_empty(num_sections));
        let lx = x.rem_euclid(16) as usize;
        let ly = (y - self.min_y).rem_euclid(16) as usize;
        let lz = z.rem_euclid(16) as usize;
        col.sections[si].set(section_block_index(lx, ly, lz), state_id);
    }

    /// 按方块名设置默认状态（便捷辅助）。
    #[allow(dead_code)]
    pub fn set_block_by_name(&mut self, x: i32, y: i32, z: i32, name: &str) -> bool {
        if let Some(info) = block_by_name(name) {
            self.set_state_id(x, y, z, info.default_state_id);
            true
        } else {
            false
        }
    }

    #[inline]
    pub fn has_chunk(&self, cx: i32, cz: i32) -> bool {
        self.chunks.contains_key(&(cx, cz))
    }

    #[inline]
    pub fn is_loaded_at(&self, x: i32, z: i32) -> bool {
        self.has_chunk(x.div_euclid(16), z.div_euclid(16))
    }

    #[inline]
    pub fn loaded_chunk_count(&self) -> usize {
        self.chunks.len()
    }

    /// 判断方块是否为实心（未加载或未知 stateId 保守返回 `false`）。
    pub fn is_solid(&self, x: i32, y: i32, z: i32) -> bool {
        self.get_block_info(x, y, z).map(|b| b.solid).unwrap_or(false)
    }

    /// 判断方块是否为岩浆。
    pub fn is_lava(&self, x: i32, y: i32, z: i32) -> bool {
        self.get_block_info(x, y, z)
            .map(|b| b.name.contains("lava"))
            .unwrap_or(false)
    }

    /// 判断方块是否为水（含气泡柱）。
    pub fn is_water(&self, x: i32, y: i32, z: i32) -> bool {
        self.get_block_info(x, y, z)
            .map(|b| b.name.contains("water") || b.name.contains("bubble_column"))
            .unwrap_or(false)
    }

    /// 判断 `(x, y, z)` 是否可站立（脚下 `(x, y-1, z)` 实心，身体 `y` 与头部 `y+1` 已加载且非实心非岩浆）。
    pub fn is_standable(&self, x: i32, y: i32, z: i32) -> bool {
        let Some(floor) = self.get_block_info(x, y - 1, z) else {
            return false;
        };
        let Some(body) = self.get_block_info(x, y, z) else {
            return false;
        };
        let Some(head) = self.get_block_info(x, y + 1, z) else {
            return false;
        };
        floor.solid
            && !floor.name.contains("lava")
            && !body.solid
            && !body.name.contains("lava")
            && !head.solid
            && !head.name.contains("lava")
    }

    /// 供 `blocks_ops` / `world` 复用的参考面判定辅助：非空气非液体。
    #[inline]
    pub fn is_usable_reference_at(&self, x: i32, y: i32, z: i32) -> bool {
        self.get_state_id(x, y, z)
            .map(is_usable_reference)
            .unwrap_or(false)
    }

    /// 供 `blocks_ops` 复用的交互方块判定辅助。
    #[inline]
    pub fn is_interactive_at(&self, x: i32, y: i32, z: i32) -> bool {
        self.get_block_info(x, y, z)
            .map(|b| is_interactive_block_name(b.name))
            .unwrap_or(false)
    }

    /// 供 `blocks_ops` 复用的下落方块判定辅助。
    #[inline]
    pub fn is_falling_at(&self, x: i32, y: i32, z: i32) -> bool {
        self.get_block_info(x, y, z)
            .map(|b| is_falling_block_name(b.name))
            .unwrap_or(false)
    }

    /// 供外部复用的液体判定。
    #[inline]
    pub fn is_liquid_at(&self, x: i32, y: i32, z: i32) -> bool {
        self.get_state_id(x, y, z)
            .map(is_liquid_state)
            .unwrap_or(false)
    }

    /// 以 `(cx, cy, cz)` 为中心、半径 `radius` 扫描附近方块（支持按名称过滤 + 调色盘快速剪枝）。
    pub fn scan_nearby_blocks(
        &self,
        cx: i32,
        cy: i32,
        cz: i32,
        radius: i32,
        max_count: usize,
        matching: Option<&[String]>,
    ) -> Vec<Value> {
        let mut results = Vec::new();
        if max_count == 0 || radius < 0 {
            return results;
        }
        let min_x = cx.saturating_sub(radius);
        let max_x = cx.saturating_add(radius);
        let min_y = cy.saturating_sub(radius).max(self.min_y);
        let max_y = cy.saturating_add(radius).min(self.max_y());
        let min_z = cz.saturating_sub(radius);
        let max_z = cz.saturating_add(radius);
        if min_y > max_y {
            return results;
        }

        let match_set = build_match_set(matching);
        let c_min_x = min_x.div_euclid(16);
        let c_max_x = max_x.div_euclid(16);
        let c_min_z = min_z.div_euclid(16);
        let c_max_z = max_z.div_euclid(16);

        for chunk_x in c_min_x..=c_max_x {
            if results.len() >= max_count {
                break;
            }
            for chunk_z in c_min_z..=c_max_z {
                if results.len() >= max_count {
                    break;
                }
                let Some(col) = self.chunks.get(&(chunk_x, chunk_z)) else {
                    continue;
                };
                let base_x = chunk_x * 16;
                let base_z = chunk_z * 16;
                let lx0 = (min_x - base_x).clamp(0, 15) as usize;
                let lx1 = (max_x - base_x).clamp(0, 15) as usize;
                let lz0 = (min_z - base_z).clamp(0, 15) as usize;
                let lz1 = (max_z - base_z).clamp(0, 15) as usize;

                let si_start = ((min_y - self.min_y) >> 4) as usize;
                let si_end = ((max_y - self.min_y) >> 4) as usize;
                for si in si_start..=si_end {
                    if results.len() >= max_count {
                        break;
                    }
                    let sec = &col.sections[si];
                    let may_hit = sec.may_contain(|sid| {
                        if is_air_state(sid) {
                            return false;
                        }
                        if let Some(ref set) = match_set {
                            block_by_state_id(sid)
                                .map(|b| set.contains(b.name))
                                .unwrap_or(false)
                        } else {
                            true
                        }
                    });
                    if !may_hit {
                        continue;
                    }

                    let sec_y = self.min_y + (si as i32) * 16;
                    let ly0 = (min_y - sec_y).clamp(0, 15) as usize;
                    let ly1 = (max_y - sec_y).clamp(0, 15) as usize;

                    for ly in ly0..=ly1 {
                        for lz in lz0..=lz1 {
                            for lx in lx0..=lx1 {
                                if results.len() >= max_count {
                                    return results;
                                }
                                let sid = sec.get(section_block_index(lx, ly, lz));
                                if is_air_state(sid) {
                                    continue;
                                }
                                let Some(info) = block_by_state_id(sid) else {
                                    continue;
                                };
                                if let Some(ref set) = match_set {
                                    if !set.contains(info.name) {
                                        continue;
                                    }
                                }
                                results.push(json!({
                                    "x": base_x + lx as i32,
                                    "y": sec_y + ly as i32,
                                    "z": base_z + lz as i32,
                                    "name": info.name,
                                    "type": info.id,
                                    "state_id": sid,
                                }));
                            }
                        }
                    }
                }
            }
        }
        results
    }

    /// 按方块名列表查找附近目标方块，返回 `(x, y, z, name)` 并按距离由近及远排序。
    pub fn find_blocks(
        &self,
        cx: i32,
        cy: i32,
        cz: i32,
        radius: i32,
        names: &[String],
        max_count: usize,
    ) -> Vec<(i32, i32, i32, &'static str)> {
        if max_count == 0 || radius < 0 || names.is_empty() {
            return Vec::new();
        }
        let match_set: HashSet<String> = names
            .iter()
            .map(|s| normalize_block_name(s.trim()))
            .filter(|s| !s.is_empty())
            .collect();
        if match_set.is_empty() {
            return Vec::new();
        }

        let min_x = cx.saturating_sub(radius);
        let max_x = cx.saturating_add(radius);
        let min_y = cy.saturating_sub(radius).max(self.min_y);
        let max_y = cy.saturating_add(radius).min(self.max_y());
        let min_z = cz.saturating_sub(radius);
        let max_z = cz.saturating_add(radius);
        if min_y > max_y {
            return Vec::new();
        }

        let max_count = max_count.min(MAX_SCAN_RESULTS);
        if max_count == 0 {
            return Vec::new();
        }
        let mut found: std::collections::BinaryHeap<(i64, i32, i32, i32, &'static str)> =
            std::collections::BinaryHeap::with_capacity(max_count.min(1024));
        let c_min_x = min_x.div_euclid(16);
        let c_max_x = max_x.div_euclid(16);
        let c_min_z = min_z.div_euclid(16);
        let c_max_z = max_z.div_euclid(16);

        for chunk_x in c_min_x..=c_max_x {
            for chunk_z in c_min_z..=c_max_z {
                let Some(col) = self.chunks.get(&(chunk_x, chunk_z)) else {
                    continue;
                };
                let base_x = chunk_x * 16;
                let base_z = chunk_z * 16;
                let lx0 = (min_x - base_x).clamp(0, 15) as usize;
                let lx1 = (max_x - base_x).clamp(0, 15) as usize;
                let lz0 = (min_z - base_z).clamp(0, 15) as usize;
                let lz1 = (max_z - base_z).clamp(0, 15) as usize;

                let si_start = ((min_y - self.min_y) >> 4) as usize;
                let si_end = ((max_y - self.min_y) >> 4) as usize;
                for si in si_start..=si_end {
                    let sec = &col.sections[si];
                    if !sec.may_contain(|sid| {
                        block_by_state_id(sid)
                            .map(|b| match_set.contains(b.name))
                            .unwrap_or(false)
                    }) {
                        continue;
                    }
                    let sec_y = self.min_y + (si as i32) * 16;
                    let ly0 = (min_y - sec_y).clamp(0, 15) as usize;
                    let ly1 = (max_y - sec_y).clamp(0, 15) as usize;
                    for ly in ly0..=ly1 {
                        let wy = sec_y + ly as i32;
                        let dy = (wy - cy) as i64;
                        for lz in lz0..=lz1 {
                            let wz = base_z + lz as i32;
                            let dz = (wz - cz) as i64;
                            for lx in lx0..=lx1 {
                                let sid = sec.get(section_block_index(lx, ly, lz));
                                let Some(info) = block_by_state_id(sid) else {
                                    continue;
                                };
                                if !match_set.contains(info.name) {
                                    continue;
                                }
                                let wx = base_x + lx as i32;
                                let dx = (wx - cx) as i64;
                                let item = (dx * dx + dy * dy + dz * dz, wx, wy, wz, info.name);
                                if found.len() < max_count {
                                    found.push(item);
                                } else if let Some(top) = found.peek() {
                                    if item.0 < top.0 {
                                        found.pop();
                                        found.push(item);
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        let mut out: Vec<_> = found.into_vec();
        out.sort_unstable_by_key(|item| item.0);
        out.into_iter()
            .map(|(_, x, y, z, name)| (x, y, z, name))
            .collect()
    }

    /// 扫描所有已加载区块中的容器方块（利用调色盘整段剪枝，不受 ±15 格限制）。
    pub fn scan_loaded_containers(&self, max_count: usize) -> Vec<Value> {
        let max_count = max_count.min(MAX_SCAN_RESULTS);
        let mut results = Vec::new();
        if max_count == 0 {
            return results;
        }
        for (&(chunk_x, chunk_z), col) in &self.chunks {
            if results.len() >= max_count {
                break;
            }
            let base_x = chunk_x * 16;
            let base_z = chunk_z * 16;
            for (si, sec) in col.sections.iter().enumerate() {
                if results.len() >= max_count {
                    break;
                }
                let has_container = sec.may_contain(|sid| {
                    block_by_state_id(sid)
                        .map(|b| is_container_block_name(b.name))
                        .unwrap_or(false)
                });
                if !has_container {
                    continue;
                }
                let sec_y = self.min_y + (si as i32) * 16;
                for ly in 0..16usize {
                    for lz in 0..16usize {
                        for lx in 0..16usize {
                            if results.len() >= max_count {
                                return results;
                            }
                            let sid = sec.get(section_block_index(lx, ly, lz));
                            let Some(info) = block_by_state_id(sid) else {
                                continue;
                            };
                            if !is_container_block_name(info.name) {
                                continue;
                            }
                            results.push(json!({
                                "x": base_x + lx as i32,
                                "y": sec_y + ly as i32,
                                "z": base_z + lz as i32,
                                "name": info.name,
                                "type": info.id,
                                "state_id": sid,
                            }));
                        }
                    }
                }
            }
        }
        results
    }

    /// 精确扫描指定包围盒区域内的匹配方块（对齐 `handlers/blocks.js` 的 box 扫描契约）。
    ///
    /// 支持逗号分隔的 `matching` 过滤、`max_count` 数量上限、`max_cells` 单元格上限，
    /// 并返回 `{success, count, blocks, truncated, scanned_cells, total_cells, max_cells, world_enabled}`。
    #[allow(clippy::too_many_arguments)]
    pub fn scan_box_blocks(
        &self,
        min_x: i32,
        min_y: i32,
        min_z: i32,
        max_x: i32,
        max_y: i32,
        max_z: i32,
        max_count: usize,
        matching: Option<&[String]>,
        max_cells: usize,
    ) -> Value {
        let max_count = max_count.min(MAX_SCAN_RESULTS);
        let lo_x = min_x.min(max_x);
        let hi_x = min_x.max(max_x);
        let lo_z = min_z.min(max_z);
        let hi_z = min_z.max(max_z);
        let lo_y = min_y.min(max_y).max(self.min_y);
        let hi_y = min_y.max(max_y).min(self.max_y());

        let effective_max_cells = if max_cells == 0 {
            DEFAULT_BOX_MAX_CELLS
        } else {
            max_cells
        };

        if max_count == 0 || lo_y > hi_y {
            return json!({
                "success": true,
                "count": 0,
                "blocks": [],
                "truncated": false,
                "scanned_cells": 0,
                "total_cells": 0,
                "max_cells": effective_max_cells,
                "world_enabled": self.enabled,
            });
        }

        let dx = (hi_x as i128 - lo_x as i128 + 1) as u128;
        let dy = (hi_y as i128 - lo_y as i128 + 1) as u128;
        let dz = (hi_z as i128 - lo_z as i128 + 1) as u128;
        let total_cells = dx.saturating_mul(dy).saturating_mul(dz);
        let total_cells_display = total_cells.min(u64::MAX as u128) as u64;

        let match_set = build_match_set(matching);
        let mut results = Vec::new();
        let mut scanned_cells: usize = 0;
        let mut truncated = false;

        let c_min_x = lo_x.div_euclid(16);
        let c_max_x = hi_x.div_euclid(16);
        let c_min_z = lo_z.div_euclid(16);
        let c_max_z = hi_z.div_euclid(16);

        'outer: for chunk_x in c_min_x..=c_max_x {
            for chunk_z in c_min_z..=c_max_z {
                let base_x = chunk_x * 16;
                let base_z = chunk_z * 16;
                let lx0 = (lo_x - base_x).clamp(0, 15) as usize;
                let lx1 = (hi_x - base_x).clamp(0, 15) as usize;
                let lz0 = (lo_z - base_z).clamp(0, 15) as usize;
                let lz1 = (hi_z - base_z).clamp(0, 15) as usize;
                let si_start = ((lo_y - self.min_y) >> 4) as usize;
                let si_end = ((hi_y - self.min_y) >> 4) as usize;

                let col_opt = self.chunks.get(&(chunk_x, chunk_z));
                for si in si_start..=si_end {
                    let sec_y = self.min_y + (si as i32) * 16;
                    let ly0 = (lo_y - sec_y).clamp(0, 15) as usize;
                    let ly1 = (hi_y - sec_y).clamp(0, 15) as usize;
                    let sec_cells = (lx1 - lx0 + 1) * (ly1 - ly0 + 1) * (lz1 - lz0 + 1);

                    if scanned_cells > 0
                        && scanned_cells.saturating_add(sec_cells) > effective_max_cells
                    {
                        truncated = true;
                        break 'outer;
                    }
                    scanned_cells = scanned_cells.saturating_add(sec_cells);

                    let Some(col) = col_opt else {
                        continue;
                    };
                    let sec = &col.sections[si];
                    let may_hit = sec.may_contain(|sid| {
                        if is_air_state(sid) {
                            return false;
                        }
                        if let Some(ref set) = match_set {
                            block_by_state_id(sid)
                                .map(|b| set.contains(b.name))
                                .unwrap_or(false)
                        } else {
                            true
                        }
                    });
                    if !may_hit {
                        continue;
                    }

                    for ly in ly0..=ly1 {
                        for lz in lz0..=lz1 {
                            for lx in lx0..=lx1 {
                                if results.len() >= max_count {
                                    truncated = true;
                                    break 'outer;
                                }
                                let sid = sec.get(section_block_index(lx, ly, lz));
                                if is_air_state(sid) {
                                    continue;
                                }
                                let Some(info) = block_by_state_id(sid) else {
                                    continue;
                                };
                                if let Some(ref set) = match_set {
                                    if !set.contains(info.name) {
                                        continue;
                                    }
                                }
                                results.push(json!({
                                    "x": base_x + lx as i32,
                                    "y": sec_y + ly as i32,
                                    "z": base_z + lz as i32,
                                    "name": info.name,
                                    "type": info.id,
                                    "state_id": sid,
                                }));
                            }
                        }
                    }
                }
            }
        }

        let warning = if !self.enabled {
            Value::String("世界区块缓存未启用（请先切换 normal 全功能模式或调用 enable_world）".to_string())
        } else if truncated {
            Value::String(format!(
                "扫描达到上限（max_cells={effective_max_cells}, max_count={max_count}），已扫描 {scanned_cells}/{total_cells_display} 格"
            ))
        } else {
            Value::Null
        };

        json!({
            "success": true,
            "count": results.len(),
            "blocks": results,
            "truncated": truncated,
            "scanned_cells": scanned_cells,
            "total_cells": total_cells_display,
            "max_cells": effective_max_cells,
            "world_enabled": self.enabled,
            "warning": warning,
        })
    }

    /// 精确扫描指定包围盒区域内的非空气方块（对齐 `handlers/blocks.js`，默认上限 1e6 格 + 分片截断标记）。
    #[allow(clippy::too_many_arguments)]
    pub fn scan_region_blocks(
        &self,
        min_x: i32,
        min_y: i32,
        min_z: i32,
        max_x: i32,
        max_y: i32,
        max_z: i32,
        max_cells: usize,
    ) -> Value {
        self.scan_region_blocks_filtered(min_x, min_y, min_z, max_x, max_y, max_z, max_cells, None)
    }

    /// 精确扫描指定包围盒区域内的方块，可选按 `matching` 方块名列表过滤。
    #[allow(clippy::too_many_arguments)]
    pub fn scan_region_blocks_filtered(
        &self,
        min_x: i32,
        min_y: i32,
        min_z: i32,
        max_x: i32,
        max_y: i32,
        max_z: i32,
        max_cells: usize,
        matching: Option<&[String]>,
    ) -> Value {
        let lo_x = min_x.min(max_x);
        let hi_x = min_x.max(max_x);
        let lo_z = min_z.min(max_z);
        let hi_z = min_z.max(max_z);
        let lo_y = min_y.min(max_y).max(self.min_y);
        let hi_y = min_y.max(max_y).min(self.max_y());

        let effective_max_cells = if max_cells == 0 {
            DEFAULT_BOX_MAX_CELLS
        } else {
            max_cells
        };

        if lo_y > hi_y {
            return json!({
                "success": true,
                "count": 0,
                "blocks": [],
                "sharded": false,
                "truncated": false,
                "shards": 0,
                "scanned_cells": 0,
                "total_cells": 0,
                "max_cells": effective_max_cells,
                "world_enabled": self.enabled,
                "warning": if !self.enabled {
                    Value::String("世界区块缓存未启用（请先切换 normal 全功能模式或调用 enable_world）".to_string())
                } else {
                    Value::Null
                },
            });
        }

        let match_set = build_match_set(matching);
        let dx = (hi_x as i128 - lo_x as i128 + 1) as u128;
        let dy = (hi_y as i128 - lo_y as i128 + 1) as u128;
        let dz = (hi_z as i128 - lo_z as i128 + 1) as u128;
        let total_cells = dx.saturating_mul(dy).saturating_mul(dz);
        let sharded = total_cells > 4096;

        let mut blocks: Vec<Value> = Vec::new();
        let mut scanned_cells: usize = 0;
        let mut truncated = false;
        let mut shards: usize = 0;

        let mut sy = lo_y;
        'outer: while sy <= hi_y {
            let ey = sy.saturating_add(15).min(hi_y);
            let mut sz = lo_z;
            while sz <= hi_z {
                let ez = sz.saturating_add(15).min(hi_z);
                let mut sx = lo_x;
                while sx <= hi_x {
                    let ex = sx.saturating_add(15).min(hi_x);
                    let shard_cells = ((ex as i128 - sx as i128 + 1) as usize)
                        .saturating_mul((ey as i128 - sy as i128 + 1) as usize)
                        .saturating_mul((ez as i128 - sz as i128 + 1) as usize);

                    // 与 blocks.js 对齐：至少处理完一片，后续片若超过上限则截断退出
                    if scanned_cells > 0
                        && scanned_cells.saturating_add(shard_cells) > effective_max_cells
                    {
                        truncated = true;
                        break 'outer;
                    }
                    shards += 1;

                    for wy in sy..=ey {
                        for wz in sz..=ez {
                            for wx in sx..=ex {
                                scanned_cells = scanned_cells.saturating_add(1);
                                let Some(sid) = self.get_state_id(wx, wy, wz) else {
                                    continue;
                                };
                                if is_air_state(sid) {
                                    continue;
                                }
                                let Some(info) = block_by_state_id(sid) else {
                                    continue;
                                };
                                if let Some(ref set) = match_set {
                                    if !set.contains(info.name) {
                                        continue;
                                    }
                                }
                                if blocks.len() >= MAX_SCAN_RESULTS {
                                    truncated = true;
                                    break 'outer;
                                }
                                blocks.push(json!({
                                    "x": wx,
                                    "y": wy,
                                    "z": wz,
                                    "name": info.name,
                                    "type": info.id,
                                    "state_id": sid,
                                }));
                            }
                        }
                    }

                    if ex == i32::MAX {
                        break;
                    }
                    sx = ex + 1;
                }
                if ez == i32::MAX {
                    break;
                }
                sz = ez + 1;
            }
            if ey == i32::MAX {
                break;
            }
            sy = ey + 1;
        }

        let total_cells_display = total_cells.min(u64::MAX as u128) as u64;
        let warning = if !self.enabled {
            Value::String("世界区块缓存未启用（请先切换 normal 全功能模式或调用 enable_world）".to_string())
        } else if truncated {
            Value::String(format!(
                "box 超单元格上限 {effective_max_cells}，已截断至 {scanned_cells}/{total_cells_display} 格"
            ))
        } else {
            Value::Null
        };

        json!({
            "success": true,
            "count": blocks.len(),
            "blocks": blocks,
            "sharded": sharded,
            "truncated": truncated,
            "shards": shards,
            "scanned_cells": scanned_cells,
            "total_cells": total_cells_display,
            "max_cells": effective_max_cells,
            "world_enabled": self.enabled,
            "warning": warning,
        })
    }

    /// 估算全部已缓存区块占用内存（KB，向上取整）。
    pub fn chunk_memory_estimate_kb(&self) -> usize {
        let total_bytes: usize = self.chunks.values().map(|c| c.estimated_bytes()).sum();
        (total_bytes + 1023) / 1024
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::varint::{write_block_pos, write_i32, write_i64, write_u8, write_varint, write_varint_bytes};

    /// 写入 VarLong（仅测试构造 multi_block_change 载荷使用）。
    fn write_varlong_u64(mut v: u64, out: &mut Vec<u8>) {
        loop {
            let mut b = (v & 0x7f) as u8;
            v >>= 7;
            if v != 0 {
                b |= 0x80;
            }
            out.push(b);
            if v == 0 {
                break;
            }
        }
    }

    /// 按 MC 26.3 无长度前缀格式打包一个 4096 项的 long 数组。
    fn pack_no_span_longs(values: &[u32], bits: u8) -> Vec<u8> {
        let values_per_long = 64usize / (bits as usize);
        let long_count = (values.len() + values_per_long - 1) / values_per_long;
        let mask: u64 = (1u64 << bits) - 1;
        let mut out = Vec::with_capacity(long_count * 8);
        for li in 0..long_count {
            let mut word = 0u64;
            for j in 0..values_per_long {
                let idx = li * values_per_long + j;
                if idx >= values.len() {
                    break;
                }
                word |= ((values[idx] as u64) & mask) << (j * bits as usize);
            }
            out.extend_from_slice(&word.to_be_bytes());
        }
        out
    }

    fn write_air_biome_section(out: &mut Vec<u8>) {
        write_u8(0, out); // bits = 0 (single value)
        write_varint(0, out); // biome 0 (plains)
    }

    fn build_map_chunk_payload(cx: i32, cz: i32, sections_bytes: &[u8]) -> Vec<u8> {
        let mut buf = Vec::new();
        write_i32(cx, &mut buf);
        write_i32(cz, &mut buf);
        // heightmaps: 1 条
        write_varint(1, &mut buf);
        write_varint(4, &mut buf); // motion_blocking
        write_varint(1, &mut buf);
        write_i64(0x0102_0304_0506_0708, &mut buf);
        // chunkData
        write_varint_bytes(sections_bytes, &mut buf);
        // blockEntities = 0
        write_varint(0, &mut buf);
        // 4 个空 bitset263 掩码 + 2 个空光照数组
        for _ in 0..4 {
            write_varint(0, &mut buf);
        }
        write_varint(0, &mut buf);
        write_varint(0, &mut buf);
        buf
    }

    #[test]
    fn test_map_chunk_single_indirect_direct_palettes() {
        let stone = block_by_name("stone").unwrap().default_state_id;
        let dirt = block_by_name("dirt").unwrap().default_state_id;
        let chest = block_by_name("chest").unwrap().default_state_id;
        let barrel = block_by_name("barrel").unwrap().default_state_id;

        let mut sec_bytes = Vec::new();

        // section 0 (y = -64..-49): Single-valued 全石头
        sec_bytes.extend_from_slice(&4096i16.to_be_bytes());
        sec_bytes.extend_from_slice(&0i16.to_be_bytes()); // fluidCount (MC 26.1+)
        write_u8(0, &mut sec_bytes);
        write_varint(stone as i32, &mut sec_bytes);
        write_air_biome_section(&mut sec_bytes);

        // section 1 (y = -48..-33): Indirect (bits = 4), palette = [air, dirt, chest]
        let mut indirect_vals = vec![0u32; SECTION_VOLUME];
        indirect_vals[section_block_index(2, 3, 4)] = 1; // dirt
        indirect_vals[section_block_index(7, 8, 9)] = 2; // chest
        sec_bytes.extend_from_slice(&2i16.to_be_bytes());
        sec_bytes.extend_from_slice(&0i16.to_be_bytes()); // fluidCount (MC 26.1+)
        write_u8(4, &mut sec_bytes);
        write_varint(3, &mut sec_bytes);
        write_varint(0, &mut sec_bytes);
        write_varint(dirt as i32, &mut sec_bytes);
        write_varint(chest as i32, &mut sec_bytes);
        sec_bytes.extend_from_slice(&pack_no_span_longs(&indirect_vals, 4));
        write_air_biome_section(&mut sec_bytes);

        // section 2 (y = -32..-17): Direct (bits = 16)
        let mut direct_vals = vec![0u32; SECTION_VOLUME];
        direct_vals[section_block_index(1, 0, 15)] = barrel;
        direct_vals[section_block_index(15, 15, 0)] = stone;
        sec_bytes.extend_from_slice(&2i16.to_be_bytes());
        sec_bytes.extend_from_slice(&0i16.to_be_bytes()); // fluidCount (MC 26.1+)
        write_u8(16, &mut sec_bytes);
        sec_bytes.extend_from_slice(&pack_no_span_longs(&direct_vals, 16));
        write_air_biome_section(&mut sec_bytes);

        // 其余 21 段全空气单一值
        for _ in 3..24 {
            sec_bytes.extend_from_slice(&0i16.to_be_bytes());
            sec_bytes.extend_from_slice(&0i16.to_be_bytes()); // fluidCount (MC 26.1+)
            write_u8(0, &mut sec_bytes);
            write_varint(0, &mut sec_bytes);
            write_air_biome_section(&mut sec_bytes);
        }

        let payload = build_map_chunk_payload(-1, 2, &sec_bytes);
        let mut world = WorldState::new_overworld(true);
        assert_eq!(world.on_map_chunk(&payload).unwrap(), (-1, 2));
        assert!(world.has_chunk(-1, 2));

        // 验证负区块坐标换算 (-1 * 16 + lx, y, 2 * 16 + lz)
        assert_eq!(world.get_state_id(-16, -64, 32), Some(stone));
        assert_eq!(world.get_state_id(-16 + 2, -48 + 3, 32 + 4), Some(dirt));
        assert_eq!(world.get_state_id(-16 + 7, -48 + 8, 32 + 9), Some(chest));
        assert_eq!(world.get_state_id(-16 + 1, -32, 32 + 15), Some(barrel));
        assert_eq!(world.get_state_id(-16 + 15, -32 + 15, 32), Some(stone));
        assert_eq!(world.get_state_id(-16, 100, 32), Some(0));
        assert!(world.chunk_memory_estimate_kb() > 0);
    }

    #[test]
    fn test_block_change_and_multi_block_change() {
        let stone = block_by_name("stone").unwrap().default_state_id;
        let dirt = block_by_name("dirt").unwrap().default_state_id;
        let chest = block_by_name("chest").unwrap().default_state_id;

        let mut world = WorldState::new_overworld(true);
        world.set_state_id(0, 64, 0, 0); // 触发创建 (0,0) 区块

        // block_change
        let mut bc = Vec::new();
        write_block_pos(5, 65, 6, &mut bc);
        write_varint(stone as i32, &mut bc);
        assert_eq!(world.on_block_change(&bc), Some((5, 65, 6, stone)));
        assert_eq!(world.get_state_id(5, 65, 6), Some(stone));

        // multi_block_change (section 0, 4, 0) => y = 64..79
        let sec_x = 0i64;
        let sec_y = 4i64;
        let sec_z = 0i64;
        let packed_sec = ((sec_x & 0x3f_ffff) << 42)
            | ((sec_z & 0x3f_ffff) << 20)
            | (sec_y & 0x0f_ffff);
        let mut mbc = Vec::new();
        write_i64(packed_sec, &mut mbc);
        write_varint(2, &mut mbc);
        // local (x=3, z=4, y=2) -> dirt
        let rec1 = ((dirt as u64) << 12) | (3 << 8) | (4 << 4) | 2;
        // local (x=10, z=11, y=5) -> chest
        let rec2 = ((chest as u64) << 12) | (10 << 8) | (11 << 4) | 5;
        write_varlong_u64(rec1, &mut mbc);
        write_varlong_u64(rec2, &mut mbc);

        assert_eq!(world.on_multi_block_change(&mbc), 2);
        assert_eq!(world.get_state_id(3, 66, 4), Some(dirt));
        assert_eq!(world.get_state_id(10, 69, 11), Some(chest));
    }

    #[test]
    fn test_unload_chunk_z_before_x_and_trim_and_eviction() {
        let mut world = WorldState::new(true, -64, 384, 3);
        let mut empty_sec = Vec::new();
        for _ in 0..24 {
            empty_sec.extend_from_slice(&0i16.to_be_bytes());
            empty_sec.extend_from_slice(&0i16.to_be_bytes()); // fluidCount (MC 26.1+)
            write_u8(0, &mut empty_sec);
            write_varint(0, &mut empty_sec);
            write_air_biome_section(&mut empty_sec);
        }
        world.set_center(0.0, 0.0);
        world.on_map_chunk(&build_map_chunk_payload(0, 0, &empty_sec)).unwrap();
        world.on_map_chunk(&build_map_chunk_payload(1, 0, &empty_sec)).unwrap();
        world.on_map_chunk(&build_map_chunk_payload(10, 0, &empty_sec)).unwrap();
        // 插入第 4 个区块时应驱逐最远的 (10, 0)
        world.on_map_chunk(&build_map_chunk_payload(0, 1, &empty_sec)).unwrap();
        assert_eq!(world.loaded_chunk_count(), 3);
        assert!(!world.has_chunk(10, 0));
        assert!(world.has_chunk(0, 0));

        // unload_chunk: Z 在前, X 在后 -> 卸载 (0, 1)
        let mut uc = Vec::new();
        write_i32(1, &mut uc); // chunkZ = 1
        write_i32(0, &mut uc); // chunkX = 0
        world.on_unload_chunk(&uc);
        assert!(!world.has_chunk(0, 1));
        assert!(world.has_chunk(1, 0));

        // trim_far_chunks: 半径 0 仅保留 (0, 0)
        world.trim_far_chunks(0.0, 0.0, 0);
        assert_eq!(world.loaded_chunk_count(), 1);
        assert!(world.has_chunk(0, 0));
    }

    #[test]
    fn test_scan_loaded_containers_and_region_truncation() {
        let mut world = WorldState::new_overworld(true);
        let chest = block_by_name("chest").unwrap().default_state_id;
        let barrel = block_by_name("barrel").unwrap().default_state_id;
        let stone = block_by_name("stone").unwrap().default_state_id;

        world.set_state_id(2, -10, 3, chest);
        world.set_state_id(35, 70, -20, barrel);
        world.set_state_id(0, 63, 0, stone);

        let containers = world.scan_loaded_containers(100);
        assert_eq!(containers.len(), 2);
        let names: HashSet<&str> = containers
            .iter()
            .filter_map(|v| v.get("name").and_then(|n| n.as_str()))
            .collect();
        assert!(names.contains("chest"));
        assert!(names.contains("barrel"));

        // scan_nearby_blocks 过滤 chest
        let filter = vec!["minecraft:chest".to_string()];
        let near = world.scan_nearby_blocks(2, -10, 3, 4, 10, Some(&filter));
        assert_eq!(near.len(), 1);
        assert_eq!(near[0]["name"], "chest");

        // find_blocks 返回排序结果
        let find_names = vec!["chest".to_string(), "stone".to_string()];
        let found = world.find_blocks(0, 64, 0, 100, &find_names, 5);
        assert_eq!(found.len(), 2);
        assert_eq!(found[0].3, "stone");
        assert_eq!(found[1].3, "chest");

        // is_standable 验证
        assert!(world.is_standable(0, 64, 0));
        assert!(!world.is_standable(0, 63, 0));

        // scan_region_blocks 截断保护（两片 16×16×16=4096 格，上限 5000 -> 处理第 1 片后截断）
        let region = world.scan_region_blocks(0, 64, 0, 31, 79, 15, 5000);
        assert_eq!(region["truncated"], true);
        assert_eq!(region["sharded"], true);
        assert_eq!(region["shards"], 1);
        assert_eq!(region["scanned_cells"], 4096);
        assert_eq!(region["total_cells"], 8192);
        assert!(region["warning"].is_string());
    }
}
