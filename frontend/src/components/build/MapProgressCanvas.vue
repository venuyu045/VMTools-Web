<template>
  <el-card class="mpc-panel" shadow="never">
    <template #header>
      <div class="mpc-header">
        <span>2D 实时预览</span>
        <span v-if="taskLabel" class="mpc-task">{{ taskLabel }}</span>
        <span class="mpc-spacer" />
        <span class="mpc-stat mono">{{ placedCount }} / {{ totalCount }} · {{ pct }}%</span>
      </div>
    </template>

    <div class="mpc-legend">
      <span class="lg"><i class="sw placed" /> 已放置</span>
      <span class="lg"><i class="sw unplaced" /> 未放置</span>
      <span class="lg"><i class="sw dot" /> 当前 Bot</span>
      <span class="lg"><i class="sw band" /> 当前扫描带</span>
      <span class="mpc-ov-toggle" title="显示 / 隐藏当前扫描带">
        <el-switch v-model="showBand" size="small" />
        <span>扫描带</span>
      </span>
      <span class="mpc-ov-toggle" title="显示 / 隐藏 Bot 位置标记">
        <el-switch v-model="showBots" size="small" />
        <span>Bot 位置</span>
      </span>
      <span class="mpc-spacer" />
      <el-button v-if="hasData" size="small" text @click="zoomBy(0.8)" :disabled="zoom <= 1">−</el-button>
      <el-button v-if="hasData" size="small" text @click="zoomBy(1.25)" :disabled="zoom >= 16">+</el-button>
      <el-button v-if="zoom > 1" size="small" text type="primary" @click="resetView">重置缩放 ({{ zoom.toFixed(1) }}×)</el-button>
      <span class="mpc-hint">滚轮缩放 · 拖拽平移 · 悬停查看坐标</span>
    </div>

    <div
      ref="wrapRef"
      class="mpc-wrap"
      :class="{ empty: !hasData, panning: isDragging }"
      @wheel.prevent="onWheel"
      @mousedown="onMouseDown"
      @mousemove="onMouseMove"
      @mouseup="onMouseUp"
      @mouseleave="onMouseLeave"
      @dblclick="resetView"
    >
      <canvas ref="canvasRef" class="mpc-canvas" />
      <div v-if="hoverInfo" class="mpc-tooltip mono">
        ({{ hoverInfo.x }}, {{ hoverInfo.z }}) · {{ hoverInfo.block }} · {{ hoverInfo.placed ? '已放置' : '待放置' }}
      </div>
      <div v-if="loading" class="mpc-overlay">加载预览数据…</div>
      <div v-else-if="errorMsg" class="mpc-overlay error">
        <span>{{ errorMsg }}</span>
        <el-button size="small" type="primary" plain @click="loadFull">重试</el-button>
      </div>
      <div v-else-if="!hasData" class="mpc-overlay">暂无方块数据（任务需先解析投影）</div>
    </div>
  </el-card>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { mapArtApi, type MapArtTaskBot, type MapArtTaskMaterial } from '@/api/mapArt'
import { useSocketIO } from '@/composables/useSocketIO'

const props = defineProps<{
  taskId: string
  taskName?: string
  materials?: MapArtTaskMaterial[]
  /** 视图侧 Bot 实时列表（含 position/band），用于无 progress 端点时兜底叠加 */
  bots?: MapArtTaskBot[]
  status?: string
}>()

const { on: sockOn, off: sockOff, connected: sockConnected } = useSocketIO()

type RGB = [number, number, number]

const canvasRef = ref<HTMLCanvasElement | null>(null)
const wrapRef = ref<HTMLDivElement | null>(null)

const loading = ref(false)
const errorMsg = ref('')
const hasData = ref(false)
const placedCount = ref(0)
const totalCount = ref(0)

// ── 交互缩放 / 平移 / 悬停查看 ──
const zoom = ref(1)
const panX = ref(0)
const panY = ref(0)
const isDragging = ref(false)
let dragStartX = 0
let dragStartY = 0
let dragOrigPanX = 0
let dragOrigPanY = 0
const hoverInfo = ref<{ x: number; z: number; block: string; placed: boolean } | null>(null)

const taskLabel = computed(() => props.taskName || '')

// ── 地图几何（格） ──
let cellW = 0
let cellH = 0
let minX = 0
let minZ = 0

// 离屏逐格像素缓冲：cellW × cellH，一次 putImageData 后整体缩放到画布
let offscreen: HTMLCanvasElement | null = null
let offCtx: CanvasRenderingContext2D | null = null
let imgData: ImageData | null = null
let version = 0

// 每格已放置标记（避免重复涂色）：true=已放置
let placedMask: Uint8Array | null = null

// 每格期望物品（调色板索引）——增量涂色时用回原色，避免「新放置」变成随机色
let paletteItems: string[] = []
let paletteMap = new Map<string, number>()
let cellPalette: Uint16Array | null = null

// 颜色映射：material_item（去 [ 后缀）→ RGB
let brightMap = new Map<string, RGB>()
let dimMap = new Map<string, RGB>()

// 叠加层（扫描带 / Bot 标记），每帧随 redraw 重绘
interface BotMarker { x: number; z: number; color: string; label: string }
interface BandRect { x0: number; z0: number; x1: number; z1: number }
const liveBots = ref<BotMarker[]>([])
const liveBands = ref<BandRect[]>([])
// 2026-12-20：叠加层显示开关（默认开）。可分别关掉「当前扫描带」与「Bot 位置」渲染。
// 偏好写 localStorage，刷新/切页后保持；点一次只影响当前浏览器。
const showBand = ref(true)
const showBots = ref(true)
const OVERLAY_PREF_KEY = 'vmtools-mapart-preview-overlay'

function loadOverlayPrefs() {
  try {
    const raw = localStorage.getItem(OVERLAY_PREF_KEY)
    if (!raw) return
    const p = JSON.parse(raw)
    if (p && typeof p === 'object') {
      if (typeof p.showBand === 'boolean') showBand.value = p.showBand
      if (typeof p.showBots === 'boolean') showBots.value = p.showBots
    }
  } catch {
    /* 本地偏好损坏/不可用时保持默认（显示） */
  }
}

/** 把 /progress 的 bands[] 与 bots[].band 归一化并去重（同一矩形两处都会给，避免叠加两次） */
function collectBandRects(data: any): BandRect[] {
  const out: BandRect[] = []
  const seen = new Set<string>()
  const add = (x0: any, z0: any, x1: any, z1: any) => {
    const n = [Number(x0), Number(z0), Number(x1), Number(z1)]
    if (!n.every(Number.isFinite)) return
    const key = n.join(',')
    if (seen.has(key)) return
    seen.add(key)
    out.push({ x0: n[0], z0: n[1], x1: n[2], z1: n[3] })
  }
  for (const bd of data?.bands || []) add(bd?.x0, bd?.z0, bd?.x1, bd?.z1)
  for (const pb of data?.bots || []) {
    const band = pb?.band
    if (Array.isArray(band) && band.length === 4) add(band[0], band[1], band[2], band[3])
  }
  return out
}

const pct = computed(() => {
  if (totalCount.value <= 0) return 0
  return Math.min(100, Math.max(0, Math.round((placedCount.value / totalCount.value) * 100)))
})

// ── 颜色工具 ──
function parseHex(hex?: string | null): RGB | null {
  if (!hex) return null
  let h = String(hex).trim().replace('#', '')
  if (h.length === 3) h = h.split('').map((c) => c + c).join('')
  if (h.length !== 6 || /[^0-9a-fA-F]/.test(h)) return null
  const n = parseInt(h, 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

function hashColor(seed: string): RGB {
  let h = 2166136261
  for (let i = 0; i < seed.length; i++) {
    h ^= seed.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  const n = h >>> 0
  // 限制亮度范围，避免过暗/过亮
  return [60 + (n & 159), 60 + ((n >> 8) & 159), 60 + ((n >> 16) & 159)]
}

function isDark(): boolean {
  const el = document.documentElement
  return el.getAttribute('data-theme') === 'dark' || el.classList.contains('dark')
}

function mix(a: RGB, b: RGB, t: number): RGB {
  return [
    Math.round(a[0] * (1 - t) + b[0] * t),
    Math.round(a[1] * (1 - t) + b[1] * t),
    Math.round(a[2] * (1 - t) + b[2] * t),
  ]
}

function clampCh(v: number): number {
  return v < 0 ? 0 : v > 255 ? 255 : Math.round(v)
}

// 明暗两套基准色（与 theme.css 的 --bg-elevated 相近）
const BG_DARK: RGB = [34, 33, 25]
const BG_LIGHT: RGB = [245, 243, 236]

function bgColor(): RGB {
  return isDark() ? BG_DARK : BG_LIGHT
}

// ── Minecraft 方块真实色板（兜底：后端 map_art_materials.color_hex 为空时不再退化为随机哈希伪色） ──
const CONCRETE_COLORS: Record<string, RGB> = {
  white: [207, 213, 214],
  light_gray: [125, 125, 115],
  gray: [54, 57, 61],
  black: [8, 10, 15],
  brown: [96, 59, 31],
  red: [142, 32, 32],
  orange: [224, 97, 0],
  yellow: [240, 175, 21],
  lime: [94, 168, 24],
  green: [73, 91, 36],
  cyan: [21, 119, 136],
  light_blue: [35, 137, 198],
  blue: [44, 46, 143],
  purple: [100, 31, 156],
  magenta: [169, 48, 159],
  pink: [213, 101, 142],
}

const WOOL_COLORS: Record<string, RGB> = {
  white: [233, 236, 236],
  light_gray: [142, 142, 134],
  gray: [62, 68, 71],
  black: [20, 21, 25],
  brown: [114, 71, 40],
  red: [160, 39, 34],
  orange: [240, 118, 19],
  yellow: [248, 197, 39],
  lime: [112, 185, 25],
  green: [84, 109, 27],
  cyan: [21, 137, 145],
  light_blue: [58, 175, 217],
  blue: [53, 57, 157],
  purple: [121, 42, 172],
  magenta: [189, 68, 179],
  pink: [237, 141, 172],
}

const TERRACOTTA_COLORS: Record<string, RGB> = {
  white: [209, 178, 161],
  light_gray: [135, 106, 97],
  gray: [57, 42, 35],
  black: [37, 22, 16],
  brown: [77, 51, 35],
  red: [143, 61, 46],
  orange: [161, 83, 37],
  yellow: [186, 133, 35],
  lime: [103, 117, 52],
  green: [76, 83, 42],
  cyan: [86, 91, 91],
  light_blue: [113, 108, 137],
  blue: [74, 59, 91],
  purple: [118, 70, 86],
  magenta: [149, 88, 108],
  pink: [161, 78, 78],
}

const CONCRETE_POWDER_COLORS: Record<string, RGB> = {
  white: [225, 227, 227],
  light_gray: [154, 154, 148],
  gray: [76, 81, 84],
  black: [25, 26, 31],
  brown: [125, 84, 53],
  red: [168, 54, 50],
  orange: [227, 131, 31],
  yellow: [232, 199, 54],
  lime: [125, 189, 41],
  green: [97, 119, 44],
  cyan: [36, 147, 157],
  light_blue: [74, 180, 213],
  blue: [70, 73, 166],
  purple: [131, 55, 177],
  magenta: [192, 83, 184],
  pink: [228, 153, 181],
}

const COMMON_BLOCK_COLORS: Record<string, RGB> = {
  stone: [125, 125, 125],
  smooth_stone: [158, 158, 158],
  cobblestone: [122, 122, 122],
  mossy_cobblestone: [110, 118, 94],
  stone_bricks: [122, 121, 122],
  andesite: [136, 136, 136],
  diorite: [188, 188, 188],
  granite: [149, 103, 85],
  deepslate: [80, 80, 83],
  cobbled_deepslate: [77, 77, 80],
  blackstone: [42, 35, 40],
  polished_blackstone: [53, 48, 56],
  basalt: [73, 72, 77],
  tuff: [108, 109, 102],
  calcite: [223, 224, 220],
  obsidian: [15, 10, 24],
  crying_obsidian: [32, 10, 60],
  bedrock: [85, 85, 85],
  dirt: [134, 96, 67],
  coarse_dirt: [119, 85, 59],
  grass_block: [121, 192, 90],
  podzol: [122, 87, 57],
  mycelium: [111, 98, 101],
  mud: [60, 57, 60],
  packed_mud: [142, 106, 79],
  mud_bricks: [137, 103, 79],
  sand: [219, 207, 163],
  sandstone: [216, 203, 155],
  red_sand: [190, 102, 33],
  red_sandstone: [186, 99, 29],
  gravel: [131, 127, 126],
  clay: [160, 166, 179],
  terracotta: [152, 94, 67],
  bricks: [150, 97, 83],
  netherrack: [97, 38, 38],
  nether_bricks: [44, 21, 26],
  nether_wart_block: [114, 2, 2],
  warped_wart_block: [22, 119, 121],
  soul_sand: [81, 62, 50],
  soul_soil: [75, 57, 46],
  magma_block: [142, 63, 31],
  glowstone: [171, 131, 84],
  sea_lantern: [172, 199, 190],
  end_stone: [219, 222, 158],
  purpur_block: [169, 125, 169],
  quartz_block: [235, 229, 222],
  smooth_quartz: [235, 229, 222],
  snow_block: [249, 254, 254],
  snow: [249, 254, 254],
  ice: [145, 183, 253],
  packed_ice: [141, 180, 250],
  blue_ice: [116, 167, 253],
  glass: [175, 213, 220],
  iron_block: [220, 220, 220],
  gold_block: [246, 208, 61],
  diamond_block: [98, 237, 228],
  emerald_block: [42, 203, 87],
  lapis_block: [30, 67, 140],
  redstone_block: [175, 24, 5],
  coal_block: [16, 15, 15],
  copper_block: [192, 107, 79],
  amethyst_block: [133, 97, 191],
  prismarine: [99, 156, 151],
  prismarine_bricks: [99, 171, 158],
  dark_prismarine: [51, 91, 75],
  slime_block: [111, 192, 91],
  honey_block: [251, 185, 52],
  sponge: [195, 192, 74],
  hay_block: [166, 136, 38],
  melon: [111, 145, 30],
  pumpkin: [198, 118, 24],
  moss_block: [89, 109, 45],
  sculk: [12, 29, 36],
  bone_block: [229, 225, 207],
  oak_planks: [162, 130, 78],
  spruce_planks: [114, 84, 48],
  birch_planks: [192, 175, 121],
  jungle_planks: [160, 115, 80],
  acacia_planks: [168, 90, 50],
  dark_oak_planks: [66, 43, 20],
  mangrove_planks: [117, 54, 48],
  cherry_planks: [226, 178, 172],
  bamboo_planks: [193, 173, 80],
  crimson_planks: [101, 48, 70],
  warped_planks: [43, 104, 99],
  pale_oak_planks: [227, 217, 212],
  ochre_froglight: [250, 245, 206],
  verdant_froglight: [216, 245, 206],
  pearlescent_froglight: [245, 216, 232],
}

/** 按方块 ID 查找官方近似 RGB（兼容带 minecraft: 前缀或 [states] 后缀） */
function defaultBlockColor(itemId: string): RGB | null {
  const clean = String(itemId || '').split('[')[0].replace(/^minecraft:/, '').toLowerCase()
  if (!clean) return null
  if (COMMON_BLOCK_COLORS[clean]) return COMMON_BLOCK_COLORS[clean]
  // 16 色方块按材质精确匹配（优先匹配较长颜色前缀 light_gray / light_blue）
  const colorOrder = [
    'light_gray', 'light_blue',
    'white', 'gray', 'black', 'brown', 'red', 'orange', 'yellow',
    'lime', 'green', 'cyan', 'blue', 'purple', 'magenta', 'pink',
  ]
  for (const c of colorOrder) {
    const prefix = `${c}_`
    if (!clean.startsWith(prefix)) continue
    const suffix = clean.slice(prefix.length)
    if (suffix === 'concrete') return CONCRETE_COLORS[c]
    if (suffix === 'concrete_powder') return CONCRETE_POWDER_COLORS[c]
    if (suffix === 'wool' || suffix === 'carpet') return WOOL_COLORS[c]
    if (suffix === 'terracotta' || suffix === 'glazed_terracotta') return TERRACOTTA_COLORS[c]
    if (suffix === 'stained_glass' || suffix === 'stained_glass_pane' || suffix === 'shulker_box' || suffix === 'bed' || suffix === 'candle') {
      return WOOL_COLORS[c]
    }
    return CONCRETE_COLORS[c]
  }
  return null
}

/**
 * 已放置格：直接保留方块真实颜色，避免过度拉高饱和度造成灰/棕/白混凝土偏色。
 */
function placedColor(rgb: RGB): RGB {
  return [clampCh(rgb[0]), clampCh(rgb[1]), clampCh(rgb[2])]
}

/**
 * 未放置格：向背景色淡化 55%，保留 45% 原色——既能看清完整原画内容，
 * 又能与已放置区域形成清晰分界（原 12% 保留率会把未建区洗成一整片灰）。
 */
function unplacedColor(rgb: RGB): RGB {
  return mix(bgColor(), rgb, 0.45)
}

/** 由材料表构建颜色映射（item_id 去 [ 后缀 → color_hex，空值走 MC 真实色板） */
function rebuildColorMap() {
  brightMap = new Map()
  dimMap = new Map()
  for (const m of props.materials || []) {
    const base = String(m.item_id || '').split('[')[0]
    if (!base) continue
    const rgb = parseHex(m.color_hex) || defaultBlockColor(base) || hashColor(base)
    brightMap.set(base, placedColor(rgb))
    dimMap.set(base, unplacedColor(rgb))
  }
}

function colorForItem(item: string, placed: boolean): RGB {
  const base = String(item || '').split('[')[0]
  const bright = brightMap.get(base)
  if (bright) return placed ? bright : (dimMap.get(base) || bright)
  const rgb = defaultBlockColor(base) || hashColor(base || 'unknown')
  return placed ? placedColor(rgb) : unplacedColor(rgb)
}

// ── 加载状态控制（防重入 / 防卸载后回写 / 防 reset 无限重载循环） ──
let loadInFlight = false
let loadSeq = 0
let disposed = false
let lastResetReloadAt = 0
const RESET_RELOAD_COOLDOWN_MS = 15_000

/** 格式化预览加载失败原因，避免吞掉真实错误（区分超时 / 权限 / 404 / 5xx / 网络） */
function formatLoadError(e: unknown): string {
  const err = e as {
    code?: string
    message?: string
    response?: { status?: number; data?: { detail?: unknown; message?: unknown } }
  } | null
  const status = err?.response?.status
  const rawDetail = err?.response?.data?.detail ?? err?.response?.data?.message
  const detail = typeof rawDetail === 'string' && rawDetail.trim() ? rawDetail.trim() : ''
  const msg = typeof err?.message === 'string' ? err.message : ''

  if (err?.code === 'ECONNABORTED' || /timeout/i.test(msg)) {
    return '加载方块数据超时（大图响应过慢或网络受限），请稍后重试'
  }
  if (status === 401) return '未登录或登录已过期（401）'
  if (status === 403) return '无权查看该任务预览（403，需管理员权限）'
  if (status === 404) return detail || '任务或预览数据不存在（404）'
  if (typeof status === 'number' && status >= 500) {
    return detail ? `服务端异常（${status}）：${detail}` : `服务端异常（${status}），请检查后端日志`
  }
  if (!err?.response && msg) {
    return `网络请求失败：${msg}`
  }
  if (detail) return `加载方块数据失败：${detail}`
  if (status) return `加载方块数据失败（HTTP ${status}）`
  return '加载方块数据失败'
}

/** 清理画布与缓存状态（切换任务时避免残留上一任务画面） */
function clearCanvasState() {
  offscreen = null
  offCtx = null
  imgData = null
  placedMask = null
  cellPalette = null
  paletteItems = []
  paletteMap = new Map()
  cellW = 0
  cellH = 0
  minX = 0
  minZ = 0
  version = 0
  dispW = 0
  dispH = 0
  zoom.value = 1
  panX.value = 0
  panY.value = 0
  hoverInfo.value = null
  liveBots.value = []
  liveBands.value = []
  placedCount.value = 0
  totalCount.value = 0
  hasData.value = false
  const canvas = canvasRef.value
  if (canvas) {
    const ctx = canvas.getContext('2d')
    ctx?.clearRect(0, 0, canvas.width, canvas.height)
  }
}

// ── 首帧全量加载 ──
async function loadFull() {
  if (!props.taskId) {
    clearCanvasState()
    errorMsg.value = '缺少任务 ID'
    return
  }
  if (loadInFlight) return
  loadInFlight = true
  const mySeq = ++loadSeq
  const reqTaskId = props.taskId
  loading.value = true
  errorMsg.value = ''
  try {
    const { data } = await mapArtApi.getBlocks(reqTaskId)
    if (disposed || mySeq !== loadSeq || props.taskId !== reqTaskId) return
    rebuildColorMap()
    const ok = initFromBlocks(data)
    hasData.value = ok
    if (ok) {
      await nextTick()
      if (!disposed && mySeq === loadSeq && props.taskId === reqTaskId) {
        redraw()
      }
    }
  } catch (e) {
    if (disposed || mySeq !== loadSeq || props.taskId !== reqTaskId) return
    console.error('[MapPreview] 加载方块数据失败:', e)
    errorMsg.value = formatLoadError(e)
    hasData.value = false
  } finally {
    if (mySeq === loadSeq) {
      loading.value = false
      loadInFlight = false
    }
    // 仅在首帧成功加载后才拉取进度/扫描带/Bot，避免失败时叠加无意义请求
    if (!disposed && mySeq === loadSeq && props.taskId === reqTaskId && hasData.value) {
      void pollProgress()
      void pollPlaced()
    }
  }
}

function initFromBlocks(data: any): boolean {
  let bMinX = Infinity
  let bMaxX = -Infinity
  let bMinZ = Infinity
  let bMaxZ = -Infinity
  const track = (x: number, z: number) => {
    if (!Number.isFinite(x) || !Number.isFinite(z)) return
    if (x < bMinX) bMinX = x
    if (x > bMaxX) bMaxX = x
    if (z < bMinZ) bMinZ = z
    if (z > bMaxZ) bMaxZ = z
  }

  const isCompact = !!(data && data.is_compact && Array.isArray(data.palette) && Array.isArray(data.runs))
  const isRuns = !isCompact && !!(data && data.is_runs && Array.isArray(data.runs))
  const isList = !isCompact && !isRuns && !!(data && Array.isArray(data.blocks))
  let countCells = 0
  let countPlaced = 0

  if (isCompact) {
    for (const run of data.runs) {
      if (!Array.isArray(run) || run.length < 5) continue
      const z = Number(run[0])
      const x0 = Number(run[1])
      const x1 = Number(run[2])
      if (!Number.isFinite(z) || !Number.isFinite(x0) || !Number.isFinite(x1)) continue
      track(x0, z)
      track(x1, z)
      const len = Math.max(0, x1 - x0 + 1)
      countCells += len
      if (run[4]) countPlaced += len
    }
  } else if (isRuns) {
    for (const run of data.runs) {
      const z = Number(run.z)
      const x0 = Number(run.x_start)
      const x1 = Number(run.x_end)
      if (!Number.isFinite(z) || !Number.isFinite(x0) || !Number.isFinite(x1)) continue
      track(x0, z)
      track(x1, z)
      const len = Math.max(0, x1 - x0 + 1)
      countCells += len
      if (run.placed) countPlaced += len
    }
  } else if (isList) {
    for (const b of data.blocks) {
      const bx = Number(b.x)
      const bz = Number(b.z)
      if (!Number.isFinite(bx) || !Number.isFinite(bz)) continue
      track(bx, bz)
      countCells++
      if (b.placed) countPlaced++
    }
  }

  totalCount.value = Number(data?.total ?? countCells) || countCells
  // 2026-12-20：/blocks 顶层带 placed（task.placed_blocks 权威值）；runs 里的 placed 位在
  // 大图 compact / 重启过渡时可能滞后 → 优先用顶层 placed，缺失才回退逐格计数。
  placedCount.value = typeof data?.placed === 'number' ? data.placed : countPlaced

  if (!countCells || !Number.isFinite(bMinX) || !Number.isFinite(bMinZ)) {
    offscreen = null
    offCtx = null
    imgData = null
    return false
  }

  minX = bMinX
  minZ = bMinZ
  cellW = bMaxX - bMinX + 1
  cellH = bMaxZ - bMinZ + 1

  const MAX_PIXELS = 6_000_000
  if (cellW <= 0 || cellH <= 0 || cellW * cellH > MAX_PIXELS) {
    console.warn('[MapPreview] 投影画布尺寸异常或过大，已中止渲染：', cellW, '×', cellH)
    errorMsg.value = `投影包围盒过大（${cellW} × ${cellH}），已中止 2D 预览渲染以防止页面崩溃`
    offscreen = null
    offCtx = null
    imgData = null
    return false
  }

  offscreen = document.createElement('canvas')
  offscreen.width = cellW
  offscreen.height = cellH
  offCtx = offscreen.getContext('2d')
  if (!offCtx) {
    errorMsg.value = '浏览器不支持创建 2D 离屏画布上下文'
    return false
  }
  imgData = offCtx.createImageData(cellW, cellH)
  placedMask = new Uint8Array(cellW * cellH)
  cellPalette = new Uint16Array(cellW * cellH)
  paletteItems = ['']
  paletteMap = new Map([['', 0]])

  // 底色：主题背景
  const bg = bgColor()
  const px = imgData.data
  for (let i = 0; i < px.length; i += 4) {
    px[i] = bg[0]
    px[i + 1] = bg[1]
    px[i + 2] = bg[2]
    px[i + 3] = 255
  }

  const paintCell = (col: number, row: number, block: string, placed: boolean) => {
    if (col < 0 || col >= cellW || row < 0 || row >= cellH) return
    const rgb = colorForItem(block, placed)
    setPixel(col, row, rgb)
    const idx = row * cellW + col
    placedMask![idx] = placed ? 1 : 0
    cellPalette![idx] = paletteIndex(block)
  }

  // 直接按 compact runs / runs / blocks 逐格填色，消除大图场景数十万临时对象分配与 GC 卡顿
  if (isCompact) {
    const srcPal: string[] = data.palette
    const palPid = new Uint16Array(srcPal.length)
    const palBright: RGB[] = new Array(srcPal.length)
    const palDim: RGB[] = new Array(srcPal.length)
    for (let i = 0; i < srcPal.length; i++) {
      const blk = String(srcPal[i] || '')
      palPid[i] = paletteIndex(blk)
      palBright[i] = colorForItem(blk, true)
      palDim[i] = colorForItem(blk, false)
    }
    for (const run of data.runs) {
      if (!Array.isArray(run) || run.length < 5) continue
      const z = Number(run[0])
      const x0 = Number(run[1])
      const x1 = Number(run[2])
      const spid = Number(run[3])
      const placed = !!run[4]
      if (!Number.isFinite(z) || !Number.isFinite(x0) || !Number.isFinite(x1)) continue
      if (spid < 0 || spid >= srcPal.length) continue
      const row = z - minZ
      if (row < 0 || row >= cellH) continue
      const pid = palPid[spid]
      const rgb = placed ? palBright[spid] : palDim[spid]
      const pFlag = placed ? 1 : 0
      for (let x = x0; x <= x1; x++) {
        const col = x - minX
        if (col < 0 || col >= cellW) continue
        setPixel(col, row, rgb)
        const idx = row * cellW + col
        placedMask[idx] = pFlag
        cellPalette[idx] = pid
      }
    }
  } else if (isRuns) {
    for (const run of data.runs) {
      const z = Number(run.z)
      const x0 = Number(run.x_start)
      const x1 = Number(run.x_end)
      if (!Number.isFinite(z) || !Number.isFinite(x0) || !Number.isFinite(x1)) continue
      const row = z - minZ
      const block = String(run.block || '')
      const placed = !!run.placed
      const pid = paletteIndex(block)
      const rgb = colorForItem(block, placed)
      for (let x = x0; x <= x1; x++) {
        const col = x - minX
        if (col < 0 || col >= cellW || row < 0 || row >= cellH) continue
        setPixel(col, row, rgb)
        const idx = row * cellW + col
        placedMask[idx] = placed ? 1 : 0
        cellPalette[idx] = pid
      }
    }
  } else if (isList) {
    for (const b of data.blocks) {
      const bx = Number(b.x)
      const bz = Number(b.z)
      if (!Number.isFinite(bx) || !Number.isFinite(bz)) continue
      const col = bx - minX
      const row = bz - minZ
      const block = String(b.expected || b.actual || b.block || '')
      paintCell(col, row, block, !!b.placed)
    }
  }
  offCtx.putImageData(imgData, 0, 0)
  version = Number(data?.version ?? 0) || 0
  return true
}

/** 材料表到达后原地重新着色 offscreen（0 网络请求，替代全量 re-fetch） */
function recolorOffscreen() {
  if (!offCtx || !imgData || !placedMask || !cellPalette || cellW <= 0 || cellH <= 0) return
  const total = cellW * cellH
  for (let idx = 0; idx < total; idx++) {
    const pid = cellPalette[idx]
    if (!pid) continue
    const block = paletteItems[pid] || ''
    if (!block) continue
    const rgb = colorForItem(block, placedMask[idx] === 1)
    const p = idx * 4
    imgData.data[p] = rgb[0]
    imgData.data[p + 1] = rgb[1]
    imgData.data[p + 2] = rgb[2]
    imgData.data[p + 3] = 255
  }
  offCtx.putImageData(imgData, 0, 0)
  redraw()
}

/** 物品名 → 调色板索引（上限 65535，足够覆盖地图画颜色数） */
function paletteIndex(item: string): number {
  const base = String(item || '').split('[')[0]
  let i = paletteMap.get(base)
  if (i === undefined) {
    if (paletteItems.length >= 65535) return 0
    i = paletteItems.length
    paletteMap.set(base, i)
    paletteItems.push(base)
  }
  return i
}

function setPixel(col: number, row: number, rgb: RGB) {
  if (!imgData) return
  const i = (row * cellW + col) * 4
  imgData.data[i] = rgb[0]
  imgData.data[i + 1] = rgb[1]
  imgData.data[i + 2] = rgb[2]
  imgData.data[i + 3] = 255
}

/** 把一个已放置方块涂亮（增量）；返回是否发生改变 */
function markPlaced(x: number, z: number, blockHint?: string): boolean {
  if (!placedMask || !imgData) return false
  const col = x - minX
  const row = z - minZ
  if (col < 0 || col >= cellW || row < 0 || row >= cellH) return false
  const idx = row * cellW + col
  if (placedMask[idx]) return false // 已经是放置态，跳过
  placedMask[idx] = 1
  // 优先用该格期望物品（调色板）着色；后端 delta 带实际 block 时优先用实际
  let item = cellPalette ? paletteItems[cellPalette[idx]] : ''
  if (blockHint && blockHint !== 'placed') item = blockHint
  const rgb = colorForItem(item || 'placed', true)
  setPixel(col, row, rgb)
  return true
}

// ── 叠加层与缩放绘制 ──
let dispW = 0
let dispH = 0

function computeDisplaySize(): { w: number; h: number } {
  const wrap = wrapRef.value
  const maxW = Math.max(200, (wrap?.clientWidth || 600) - 2)
  const maxH = Math.max(200, Math.round(window.innerHeight * 0.5))
  if (cellW <= 0 || cellH <= 0) return { w: maxW, h: maxH }
  let w = maxW
  let h = (maxW * cellH) / cellW
  if (h > maxH) {
    h = maxH
    w = (maxH * cellW) / cellH
  }
  return { w: Math.max(120, Math.round(w)), h: Math.max(120, Math.round(h)) }
}

function resetView() {
  zoom.value = 1
  panX.value = 0
  panY.value = 0
  redraw()
}

function clampPan(w: number, h: number, z: number) {
  const maxPx = Math.max(0, w * (z - 1) * 0.5 + 40)
  const maxPy = Math.max(0, h * (z - 1) * 0.5 + 40)
  panX.value = Math.max(-maxPx, Math.min(maxPx, panX.value))
  panY.value = Math.max(-maxPy, Math.min(maxPy, panY.value))
}

function zoomBy(factor: number) {
  if (!hasData.value || !dispW || !dispH) return
  const next = Math.max(1, Math.min(16, zoom.value * factor))
  if (Math.abs(next - zoom.value) < 0.01) return
  zoom.value = next < 1.05 ? 1 : next
  if (zoom.value === 1) {
    panX.value = 0
    panY.value = 0
  } else {
    clampPan(dispW, dispH, zoom.value)
  }
  redraw()
}

function onWheel(e: WheelEvent) {
  zoomBy(e.deltaY < 0 ? 1.25 : 0.8)
}

function onMouseDown(e: MouseEvent) {
  if (!hasData.value || e.button !== 0 || zoom.value <= 1) return
  isDragging.value = true
  dragStartX = e.clientX
  dragStartY = e.clientY
  dragOrigPanX = panX.value
  dragOrigPanY = panY.value
}

function onMouseMove(e: MouseEvent) {
  if (isDragging.value) {
    panX.value = dragOrigPanX + (e.clientX - dragStartX)
    panY.value = dragOrigPanY + (e.clientY - dragStartY)
    clampPan(dispW, dispH, zoom.value)
    redraw()
    return
  }
  const canvas = canvasRef.value
  if (!canvas || !hasData.value || !dispW || !dispH || cellW <= 0 || cellH <= 0) {
    hoverInfo.value = null
    return
  }
  const rect = canvas.getBoundingClientRect()
  const lx = e.clientX - rect.left
  const ly = e.clientY - rect.top
  if (lx < 0 || ly < 0 || lx >= rect.width || ly >= rect.height) {
    hoverInfo.value = null
    return
  }
  const z = zoom.value
  const cx = (lx - rect.width / 2 - panX.value) / z + rect.width / 2
  const cy = (ly - rect.height / 2 - panY.value) / z + rect.height / 2
  const col = Math.floor((cx / rect.width) * cellW)
  const row = Math.floor((cy / rect.height) * cellH)
  if (col < 0 || col >= cellW || row < 0 || row >= cellH) {
    hoverInfo.value = null
    return
  }
  const idx = row * cellW + col
  const pid = cellPalette ? cellPalette[idx] : 0
  const blk = (pid && paletteItems[pid]) || ''
  if (!blk) {
    hoverInfo.value = null
    return
  }
  hoverInfo.value = {
    x: minX + col,
    z: minZ + row,
    block: blk.replace(/^minecraft:/, ''),
    placed: !!(placedMask && placedMask[idx]),
  }
}

function onMouseUp() {
  isDragging.value = false
}

function onMouseLeave() {
  isDragging.value = false
  hoverInfo.value = null
}

function redraw() {
  const canvas = canvasRef.value
  if (!canvas || !offscreen) return
  const wrap = wrapRef.value
  if (!wrap) return
  const { w, h } = computeDisplaySize()
  dispW = w
  dispH = h
  const dpr = Math.min(window.devicePixelRatio || 1, 2)
  canvas.style.width = `${w}px`
  canvas.style.height = `${h}px`
  canvas.width = Math.round(w * dpr)
  canvas.height = Math.round(h * dpr)
  const ctx = canvas.getContext('2d')
  if (!ctx) return
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.clearRect(0, 0, w, h)
  ctx.save()
  const z = zoom.value
  if (z > 1 || panX.value !== 0 || panY.value !== 0) {
    ctx.translate(w / 2 + panX.value, h / 2 + panY.value)
    ctx.scale(z, z)
    ctx.translate(-w / 2, -h / 2)
  }
  ctx.imageSmoothingEnabled = false
  ctx.drawImage(offscreen, 0, 0, w, h)

  // 扫描带高亮（半透明橙/黄覆盖）—— 可用「扫描带」开关关闭
  const sx = w / cellW
  const sz = h / cellH
  if (showBand.value) {
    for (const band of liveBands.value) {
      const bx = (band.x0 - minX) * sx
      const bz = (band.z0 - minZ) * sz
      const bw = (band.x1 - band.x0 + 1) * sx
      const bh = (band.z1 - band.z0 + 1) * sz
      ctx.fillStyle = 'rgba(217, 119, 87, 0.16)'
      ctx.fillRect(bx, bz, bw, bh)
      ctx.strokeStyle = 'rgba(217, 119, 87, 0.85)'
      ctx.lineWidth = 1.5 / z
      ctx.strokeRect(bx + 0.5, bz + 0.5, bw - 1, bh - 1)
    }
  }

  // Bot 标记（位置点 + 标签）—— 可用「Bot 位置」开关关闭
  if (showBots.value) {
    ctx.font = `${Math.max(7, Math.round(11 / Math.sqrt(z)))}px sans-serif`
    ctx.textBaseline = 'bottom'
    for (const b of liveBots.value) {
      const bx = (b.x - minX + 0.5) * sx
      const bz = (b.z - minZ + 0.5) * sz
      ctx.beginPath()
      ctx.arc(bx, bz, Math.max(2.5, 5 / Math.sqrt(z)), 0, Math.PI * 2)
      ctx.fillStyle = b.color
      ctx.fill()
      ctx.lineWidth = 1.5 / z
      ctx.strokeStyle = '#ffffff'
      ctx.stroke()
      ctx.fillStyle = b.color
      ctx.fillText(b.label, bx + 8 / Math.sqrt(z), bz + 2 / Math.sqrt(z))
    }
  }
  ctx.restore()
}

const isTerminal = () => ['completed', 'failed', 'cancelled'].includes(props.status || '')

// ── 增量同步 ──
async function pollPlaced(force = false) {
  if (!hasData.value || loadInFlight) return
  if (!force && isTerminal()) return
  const reqTaskId = props.taskId
  try {
    const { data } = await mapArtApi.getPlacedBlocksSince(reqTaskId, version)
    if (disposed || props.taskId !== reqTaskId) return
    applyPlacedDelta(data)
  } catch {
    // 失败时静默跳过本轮等待下次重试：绝不再立刻打无 since 的全量拉取
    // （无 since 会触发 reset=true，进而与 loadFull() 形成死循环并压垮连接池）
  }
}

function applyPlacedDelta(data: any) {
  if (!data) return
  const incomingVersion = typeof data.version === 'number' ? data.version : null
  const blocks: any[] = Array.isArray(data.blocks) ? data.blocks : []
  if (data.reset) {
    // 若后端 reset 已携带完整 blocks（ProgressTracker.query 在 reset 时会返回全量已放置坐标），
    // 且没有发生「已放置数回退/原点重置」（placed 减少需清掉旧亮格 → 重载），
    // 则直接本地应用并对齐 version，避免频繁重新下载整张 /blocks 大报文。
    const isContraction = typeof data.placed === 'number' && data.placed < placedCount.value
    if (blocks.length > 0 && !isContraction) {
      if (incomingVersion !== null) version = incomingVersion
      let changed = 0
      for (const b of blocks) {
        if (markPlaced(Number(b.x), Number(b.z), b.block)) changed++
      }
      if (typeof data.placed === 'number') placedCount.value = data.placed
      if (typeof data.total === 'number') totalCount.value = data.total
      if (changed > 0 && offCtx && imgData) {
        offCtx.putImageData(imgData, 0, 0)
        redraw()
      }
      return
    }
    // 确需全量重载时加冷却保护，防止 reset: true → loadFull → reset: true 死循环
    const now = Date.now()
    if (!loadInFlight && now - lastResetReloadAt >= RESET_RELOAD_COOLDOWN_MS) {
      lastResetReloadAt = now
      void loadFull()
    } else if (incomingVersion !== null) {
      version = incomingVersion
    }
    return
  }
  if (incomingVersion !== null && incomingVersion > version) version = incomingVersion
  let changed = 0
  for (const b of blocks) {
    if (markPlaced(Number(b.x), Number(b.z), b.block)) changed++
  }
  if (typeof data.placed === 'number') placedCount.value = data.placed
  if (typeof data.total === 'number') totalCount.value = data.total
  if (changed > 0 && offCtx && imgData) {
    offCtx.putImageData(imgData, 0, 0)
    redraw()
  }
}

async function pollProgress(force = false) {
  if (!hasData.value) return
  if (!force && (isTerminal() || (sockConnected() && liveBots.value.length > 0))) return
  try {
    const { data } = await mapArtApi.getProgress(props.taskId)
    // ⚠️ /progress 快照不含增量坐标：不得据此前移增量游标 version，
    // 否则 REST 回退模式会把未消费的 delta 永久跳过（新放置方块不再显示）。
    if (typeof data.placed === 'number') placedCount.value = data.placed
    if (typeof data.total === 'number') totalCount.value = data.total
    // 扫描带 + 每 bot 的 band 兜底（去重，同一矩形只画一次）
    if (Array.isArray(data.bands) || (data.bots || []).some((pb: any) => Array.isArray(pb?.band))) {
      liveBands.value = collectBandRects(data)
    }
    // Bot 标记（仅当快照确实带坐标时替换，防无坐标/空数组清空叠加层）
    const withPos = (data.bots || [])
      .filter((pb: any) => Number.isFinite(Number(pb.x)) && Number.isFinite(Number(pb.z)))
    if (withPos.length) {
      liveBots.value = withPos.map((pb: any) => ({
        x: Number(pb.x),
        z: Number(pb.z),
        color: stableColor(pb.bot_id),
        label: pb.bot_id,
      }))
    }
    redraw()
  } catch {
    // B 未落地：用视图侧 bots（props）兜底叠加位置
    syncMarkersFromProps()
  }
}

function syncMarkersFromProps() {
  const list: BotMarker[] = []
  for (const b of props.bots || []) {
    const pos = b.position as { x?: number; y?: number; z?: number } | null | undefined
    if (pos && Number.isFinite(pos.x) && Number.isFinite(pos.z)) {
      list.push({ x: Number(pos.x), z: Number(pos.z), color: stableColor(b.bot_id), label: b.bot_name || b.bot_id })
    }
  }
  if (list.length) {
    liveBots.value = list
    redraw()
  }
}

function stableColor(seed: string): string {
  let h = 2166136261
  for (let i = 0; i < seed.length; i++) {
    h ^= seed.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  const c = (h >>> 0) & 0xffffff
  return `#${c.toString(16).padStart(6, '0')}`
}

// ── Socket：增量事件（可选，后端未推则静默） ──
function onDelta(data: any) {
  if (!data || (data.task_id && data.task_id !== props.taskId)) return
  applyPlacedDelta(data)
}
function onProgress(data: any) {
  if (!data || (data.task_id && data.task_id !== props.taskId)) return
  // build_progress 只同步计数，不能当作增量已消费（version 由 delta/blocks/placed 推进）
  // 2026-12-20：socket 的 build_progress 用 placed_blocks/total_blocks 字段；
  // 之前 onProgress 完全没更新 placedCount → 进入 socket 通道后预览头一直停在首帧计数。
  if (typeof data.placed_blocks === 'number') placedCount.value = data.placed_blocks
  else if (typeof data.placed === 'number') placedCount.value = data.placed
  if (typeof data.total_blocks === 'number') totalCount.value = data.total_blocks
  else if (typeof data.total === 'number') totalCount.value = data.total
  if (Array.isArray(data.bots)) {
    const withPos = data.bots
      .filter((pb: any) => Number.isFinite(Number(pb.x)) && Number.isFinite(Number(pb.z)))
    // 仅当载荷带真实坐标时替换，否则保留 /progress 或 props 的标记，避免周期闪烁
    if (withPos.length) {
      liveBots.value = withPos
        .map((pb: any) => ({ x: Number(pb.x), z: Number(pb.z), color: stableColor(pb.bot_id), label: pb.bot_id }))
    }
  }
  if (Array.isArray(data.bands) || (data.bots || []).some((pb: any) => Array.isArray(pb?.band))) {
    liveBands.value = collectBandRects(data)
  }
  redraw()
}

let progressTimer: number | undefined
let placedTimer: number | undefined
let ro: ResizeObserver | null = null

function onResize() {
  if (hasData.value) redraw()
}

onMounted(async () => {
  loadOverlayPrefs()
  await loadFull()
  progressTimer = window.setInterval(() => pollProgress(false), 2500)
  placedTimer = window.setInterval(() => pollPlaced(false), 3000)
  sockOn('build_progress_delta', onDelta)
  sockOn('build_progress', onProgress)
  if (typeof ResizeObserver !== 'undefined' && wrapRef.value) {
    ro = new ResizeObserver(() => onResize())
    ro.observe(wrapRef.value)
  }
  window.addEventListener('resize', onResize)
})

onBeforeUnmount(() => {
  disposed = true
  if (progressTimer) window.clearInterval(progressTimer)
  if (placedTimer) window.clearInterval(placedTimer)
  sockOff('build_progress_delta', onDelta)
  sockOff('build_progress', onProgress)
  if (ro) ro.disconnect()
  window.removeEventListener('resize', onResize)
})

// 路由复用组件切换 taskId 时清理旧画面并重新加载新任务预览
watch(
  () => props.taskId,
  (nextId, prevId) => {
    if (nextId === prevId) return
    loadSeq++
    loadInFlight = false
    lastResetReloadAt = 0
    clearCanvasState()
    errorMsg.value = ''
    void loadFull()
  },
)

// 材料表异步到达后原地重上色（避免重复全量请求 /blocks）
watch(
  () => (props.materials || []).length,
  (n, o) => {
    if (n > 0 && n !== o) {
      rebuildColorMap()
      if (hasData.value) recolorOffscreen()
    }
  },
)

// 叠加层开关：切换即重绘 + 记住偏好（两个开关独立，可只关扫描带保留 Bot 位置）
watch([showBand, showBots], () => {
  try {
    localStorage.setItem(OVERLAY_PREF_KEY, JSON.stringify({ showBand: showBand.value, showBots: showBots.value }))
  } catch {
    /* localStorage 不可用则仅本次生效 */
  }
  if (hasData.value) redraw()
})
</script>

<style scoped>
.mpc-panel { flex-shrink: 0; }
.mpc-header { display: flex; align-items: center; gap: 8px; min-width: 0; }
.mpc-task { font-size: 12px; color: var(--text-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mpc-spacer { flex: 1; }
.mpc-stat { font-size: 12px; color: var(--text-secondary); white-space: nowrap; }
.mpc-legend { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; padding: 0 0 8px; font-size: 12px; color: var(--text-secondary); }
.lg { display: inline-flex; align-items: center; gap: 5px; }
.mpc-ov-toggle { display: inline-flex; align-items: center; gap: 4px; font-size: 12px; color: var(--text-secondary); white-space: nowrap; }
.sw { width: 12px; height: 12px; border-radius: 3px; display: inline-block; border: 1px solid var(--border-default); }
.sw.placed { background: var(--accent); }
.sw.unplaced { background: var(--border-strong); }
.sw.dot { background: var(--success); border-radius: 50%; }
.sw.band { background: rgba(217, 119, 87, 0.25); border-color: var(--accent); }
.mpc-hint { font-size: 11px; color: var(--text-muted); }
.mpc-wrap {
  position: relative;
  width: 100%;
  min-height: 220px;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  overflow: hidden;
}
.mpc-wrap.empty { min-height: 220px; }
.mpc-wrap.panning { cursor: grabbing; }
.mpc-canvas { display: block; image-rendering: pixelated; }
.mpc-tooltip {
  position: absolute;
  left: 10px;
  bottom: 10px;
  padding: 4px 8px;
  border-radius: 6px;
  font-size: 11px;
  color: #fff;
  background: rgba(20, 20, 26, 0.82);
  pointer-events: none;
  z-index: 2;
}
.mpc-overlay {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  color: var(--text-muted);
  background: color-mix(in srgb, var(--bg-elevated) 70%, transparent);
}
.mpc-overlay.error {
  color: var(--danger);
  flex-direction: column;
  gap: 8px;
  padding: 16px;
  text-align: center;
}
.mono { font-variant-numeric: tabular-nums; }

@media (max-width: 768px) {
  .mpc-header { flex-wrap: wrap; row-gap: 4px; }
  .mpc-legend { gap: 8px; font-size: 11px; }
  .mpc-hint { display: none; }
}
</style>
