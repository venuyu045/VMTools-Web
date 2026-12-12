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
      <span class="mpc-spacer" />
      <span class="mpc-hint">滚轮/点击不缩放 · 自动适应窗口</span>
    </div>

    <div ref="wrapRef" class="mpc-wrap" :class="{ empty: !hasData }">
      <canvas ref="canvasRef" class="mpc-canvas" />
      <div v-if="loading" class="mpc-overlay">加载预览数据…</div>
      <div v-else-if="errorMsg" class="mpc-overlay error">{{ errorMsg }}</div>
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

const { on: sockOn, off: sockOff } = useSocketIO()

type RGB = [number, number, number]

const canvasRef = ref<HTMLCanvasElement | null>(null)
const wrapRef = ref<HTMLDivElement | null>(null)

const loading = ref(false)
const errorMsg = ref('')
const hasData = ref(false)
const placedCount = ref(0)
const totalCount = ref(0)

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

/** 感知亮度（用于调饱和） */
function luma(c: RGB): number {
  return 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]
}

/** 提高饱和度：以亮度为轴把各通道向外拉伸 */
function saturate(c: RGB, s: number): RGB {
  const l = luma(c)
  return [clampCh(l + (c[0] - l) * s), clampCh(l + (c[1] - l) * s), clampCh(l + (c[2] - l) * s)]
}

/** 整体加/减亮度 */
function shift(c: RGB, amt: number): RGB {
  return [clampCh(c[0] + amt), clampCh(c[1] + amt), clampCh(c[2] + amt)]
}

// 明暗两套基准色（与 theme.css 的 --bg-elevated 相近）
const BG_DARK: RGB = [34, 33, 25]
const BG_LIGHT: RGB = [245, 243, 236]

function bgColor(): RGB {
  return isDark() ? BG_DARK : BG_LIGHT
}

/**
 * 已放置格：提高饱和度（暗色主题再提亮），让彩色格明显「跳」出来。
 */
function placedColor(rgb: RGB): RGB {
  const s = saturate(rgb, 1.4)
  return isDark() ? shift(s, 16) : s
}

/**
 * 未放置格：以统一中性灰为基准（明暗各一套），仅保留 12% 原色相作极淡提示，
 * 再向背景压 15%——保证与已放置的饱和亮色形成稳定的大色差，
 * 且不随原色明暗剧烈变化（黑/白块都能与灰格清晰区分）。
 */
function unplacedColor(rgb: RGB): RGB {
  const target = bgColor()
  const base: RGB = isDark() ? [92, 90, 84] : [180, 177, 168]
  const gray = mix(base, target, 0.15)
  return mix(gray, rgb, 0.12)
}

/** 由材料表构建颜色映射（item_id 去 [ 后缀 → color_hex） */
function rebuildColorMap() {
  brightMap = new Map()
  dimMap = new Map()
  for (const m of props.materials || []) {
    const base = String(m.item_id || '').split('[')[0]
    if (!base) continue
    const rgb = parseHex(m.color_hex) || hashColor(base)
    brightMap.set(base, placedColor(rgb))
    dimMap.set(base, unplacedColor(rgb))
  }
}

function colorForItem(item: string, placed: boolean): RGB {
  const base = String(item || '').split('[')[0]
  const bright = brightMap.get(base)
  if (bright) return placed ? bright : (dimMap.get(base) || bright)
  const h = hashColor(base || 'unknown')
  return placed ? placedColor(h) : unplacedColor(h)
}

// ── 首帧全量加载 ──
async function loadFull() {
  loading.value = true
  errorMsg.value = ''
  try {
    const { data } = await mapArtApi.getBlocks(props.taskId)
    rebuildColorMap()
    initFromBlocks(data)
    hasData.value = true
    await nextTick()
    redraw()
  } catch (e) {
    errorMsg.value = '加载方块数据失败'
    hasData.value = false
  } finally {
    loading.value = false
    // 首帧后立刻尝试拉一次进度（版本/扫描带/Bot）
    void pollProgress()
    void pollPlaced()
  }
}

function initFromBlocks(data: any) {
  // 归一化成 { x, z, block, placed } 列表（小图 blocks / 大图 runs 两种形态）
  const cells: { x: number; z: number; block: string; placed: boolean }[] = []
  let bMinX = Infinity
  let bMaxX = -Infinity
  let bMinZ = Infinity
  let bMaxZ = -Infinity
  const track = (x: number, z: number) => {
    if (x < bMinX) bMinX = x
    if (x > bMaxX) bMaxX = x
    if (z < bMinZ) bMinZ = z
    if (z > bMaxZ) bMaxZ = z
  }

  if (data && data.is_runs && Array.isArray(data.runs)) {
    for (const run of data.runs) {
      const z = Number(run.z)
      const x0 = Number(run.x_start)
      const x1 = Number(run.x_end)
      const block = String(run.block || '')
      const placed = !!run.placed
      for (let x = x0; x <= x1; x++) {
        cells.push({ x, z, block, placed })
        track(x, z)
      }
    }
  } else if (data && Array.isArray(data.blocks)) {
    for (const b of data.blocks) {
      const x = Number(b.x)
      const z = Number(b.z)
      const block = String(b.expected || b.actual || b.block || '')
      const placed = !!b.placed
      cells.push({ x, z, block, placed })
      track(x, z)
    }
  }

  totalCount.value = data?.total ?? cells.length
  placedCount.value = cells.reduce((acc, c) => acc + (c.placed ? 1 : 0), 0)

  if (!cells.length || !Number.isFinite(bMinX) || !Number.isFinite(bMinZ)) {
    hasData.value = false
    return
  }

  minX = bMinX
  minZ = bMinZ
  cellW = bMaxX - bMinX + 1
  cellH = bMaxZ - bMinZ + 1

  // 单帧像素缓冲保护（> 约 2500×2500 会占 25MB；投影一般远小于此）
  const MAX_PIXELS = 6_000_000
  if (cellW * cellH > MAX_PIXELS) {
    // 极端大图：仍按格渲染，但提示（离屏尺寸=格数，不改分辨率，仅内存上限兜底）
    console.warn('[MapPreview] 投影格子数过大，可能影响性能：', cellW, '×', cellH)
  }

  offscreen = document.createElement('canvas')
  offscreen.width = cellW
  offscreen.height = cellH
  offCtx = offscreen.getContext('2d')
  if (!offCtx) {
    hasData.value = false
    return
  }
  imgData = offCtx.createImageData(cellW, cellH)
  placedMask = new Uint8Array(cellW * cellH)
  cellPalette = new Uint16Array(cellW * cellH)
  paletteItems = []
  paletteMap = new Map()

  // 底色：主题背景
  const dark = isDark()
  const bg = dark ? [34, 33, 25] : [245, 243, 236]
  const px = imgData.data
  for (let i = 0; i < px.length; i += 4) {
    px[i] = bg[0]
    px[i + 1] = bg[1]
    px[i + 2] = bg[2]
    px[i + 3] = 255
  }

  // 逐格填色（未放置 = 暗色，已放置 = 亮色）
  for (const c of cells) {
    const col = c.x - minX
    const row = c.z - minZ
    if (col < 0 || col >= cellW || row < 0 || row >= cellH) continue
    const rgb = colorForItem(c.block, c.placed)
    setPixel(col, row, rgb)
    const idx = row * cellW + col
    placedMask[idx] = c.placed ? 1 : 0
    cellPalette![idx] = paletteIndex(c.block)
  }
  offCtx.putImageData(imgData, 0, 0)
  version = Number(data?.version ?? 0) || 0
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
  ctx.imageSmoothingEnabled = false
  ctx.drawImage(offscreen, 0, 0, w, h)

  // 扫描带高亮（半透明橙/黄覆盖）
  const sx = w / cellW
  const sz = h / cellH
  for (const band of liveBands.value) {
    const bx = (band.x0 - minX) * sx
    const bz = (band.z0 - minZ) * sz
    const bw = (band.x1 - band.x0 + 1) * sx
    const bh = (band.z1 - band.z0 + 1) * sz
    ctx.fillStyle = 'rgba(217, 119, 87, 0.16)'
    ctx.fillRect(bx, bz, bw, bh)
    ctx.strokeStyle = 'rgba(217, 119, 87, 0.85)'
    ctx.lineWidth = 1.5
    ctx.strokeRect(bx + 0.5, bz + 0.5, bw - 1, bh - 1)
  }

  // Bot 标记（位置点 + 标签）
  ctx.font = '11px sans-serif'
  ctx.textBaseline = 'bottom'
  for (const b of liveBots.value) {
    const bx = (b.x - minX + 0.5) * sx
    const bz = (b.z - minZ + 0.5) * sz
    ctx.beginPath()
    ctx.arc(bx, bz, 5, 0, Math.PI * 2)
    ctx.fillStyle = b.color
    ctx.fill()
    ctx.lineWidth = 1.5
    ctx.strokeStyle = '#ffffff'
    ctx.stroke()
    ctx.fillStyle = b.color
    ctx.fillText(b.label, bx + 8, bz + 2)
  }
}

// ── 增量同步 ──
async function pollPlaced() {
  if (!hasData.value) return
  try {
    const { data } = await mapArtApi.getPlacedBlocksSince(props.taskId, version)
    applyPlacedDelta(data)
  } catch {
    // progress/since 端点未就绪（B 未落地）→ 全量 placed 拉取兜底
    try {
      const { data } = await mapArtApi.getPlacedBlocksSince(props.taskId)
      applyPlacedDelta(data)
    } catch {
      /* 静默：下一轮再试 */
    }
  }
}

function applyPlacedDelta(data: any) {
  if (!data) return
  if (data.reset) {
    // 需要全量重绘（如重启）
    void loadFull()
    return
  }
  if (typeof data.version === 'number' && data.version > version) version = data.version
  const blocks: any[] = Array.isArray(data.blocks) ? data.blocks : []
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

async function pollProgress() {
  if (!hasData.value) return
  try {
    const { data } = await mapArtApi.getProgress(props.taskId)
    if (typeof data.version === 'number') version = Math.max(version, data.version)
    if (typeof data.placed === 'number') placedCount.value = data.placed
    if (typeof data.total === 'number') totalCount.value = data.total
    // 扫描带
    const bands: BandRect[] = []
    for (const bd of data.bands || []) {
      if (bd && Number.isFinite(bd.x0)) bands.push({ x0: bd.x0, z0: bd.z0, x1: bd.x1, z1: bd.z1 })
    }
    // 每 bot 的 band 兜底
    for (const pb of data.bots || []) {
      const band = pb.band
      if (Array.isArray(band) && band.length === 4) {
        bands.push({ x0: band[0], z0: band[1], x1: band[2], z1: band[3] })
      }
    }
    liveBands.value = bands
    // Bot 标记
    liveBots.value = (data.bots || [])
      .filter((pb) => Number.isFinite(pb.x) && Number.isFinite(pb.z))
      .map((pb) => ({
        x: Number(pb.x),
        z: Number(pb.z),
        color: stableColor(pb.bot_id),
        label: pb.bot_id,
      }))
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
  if (typeof data.version === 'number') version = Math.max(version, data.version)
  if (Array.isArray(data.bots)) {
    liveBots.value = data.bots
      .filter((pb: any) => Number.isFinite(pb.x) && Number.isFinite(pb.z))
      .map((pb: any) => ({ x: Number(pb.x), z: Number(pb.z), color: stableColor(pb.bot_id), label: pb.bot_id }))
  }
  const bands: BandRect[] = []
  for (const pb of data.bots || []) {
    const band = pb?.band
    if (Array.isArray(band) && band.length === 4) bands.push({ x0: band[0], z0: band[1], x1: band[2], z1: band[3] })
  }
  if (Array.isArray(data.bands)) {
    for (const bd of data.bands) if (bd) bands.push({ x0: bd.x0, z0: bd.z0, x1: bd.x1, z1: bd.z1 })
  }
  if (bands.length) liveBands.value = bands
  redraw()
}

let progressTimer: number | undefined
let placedTimer: number | undefined
let ro: ResizeObserver | null = null

function onResize() {
  if (hasData.value) redraw()
}

onMounted(async () => {
  await loadFull()
  progressTimer = window.setInterval(pollProgress, 2500)
  placedTimer = window.setInterval(pollPlaced, 3000)
  sockOn('build_progress_delta', onDelta)
  sockOn('build_progress', onProgress)
  if (typeof ResizeObserver !== 'undefined' && wrapRef.value) {
    ro = new ResizeObserver(() => onResize())
    ro.observe(wrapRef.value)
  }
  window.addEventListener('resize', onResize)
})

onBeforeUnmount(() => {
  if (progressTimer) window.clearInterval(progressTimer)
  if (placedTimer) window.clearInterval(placedTimer)
  sockOff('build_progress_delta', onDelta)
  sockOff('build_progress', onProgress)
  if (ro) ro.disconnect()
  window.removeEventListener('resize', onResize)
})

// 材料表异步到达后重建颜色并重绘（首帧可能早于材料加载）
watch(
  () => (props.materials || []).length,
  (n, o) => {
    if (n > 0 && n !== o) {
      rebuildColorMap()
      if (hasData.value) void loadFull()
    }
  },
)
</script>

<style scoped>
.mpc-panel { flex-shrink: 0; }
.mpc-header { display: flex; align-items: center; gap: 8px; min-width: 0; }
.mpc-task { font-size: 12px; color: var(--text-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mpc-spacer { flex: 1; }
.mpc-stat { font-size: 12px; color: var(--text-secondary); white-space: nowrap; }
.mpc-legend { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; padding: 0 0 8px; font-size: 12px; color: var(--text-secondary); }
.lg { display: inline-flex; align-items: center; gap: 5px; }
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
.mpc-canvas { display: block; image-rendering: pixelated; }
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
.mpc-overlay.error { color: var(--danger); }
.mono { font-variant-numeric: tabular-nums; }

@media (max-width: 768px) {
  .mpc-legend { gap: 8px; font-size: 11px; }
  .mpc-hint { display: none; }
}
</style>
