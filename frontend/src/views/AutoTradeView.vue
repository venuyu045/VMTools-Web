<template>
  <div class="auto-trade-page">
    <div class="page-head">
      <div>
        <h2 class="pixel page-title">自动交易</h2>
        <p class="page-subtitle">村民自动交易（villager_trade）配置与运行状态</p>
      </div>
      <el-button :loading="loading" @click="refreshAll">刷新</el-button>
    </div>

    <el-alert
      class="hint-alert"
      type="warning"
      :closable="false"
      show-icon
      title="插件默认全局关闭，请确认配置后再启用。"
    />

    <el-alert v-if="pageError" class="hint-alert" type="error" :closable="false" show-icon :title="pageError" />

    <!-- 全局开关 -->
    <section class="panel">
      <div class="panel-head">
        <div>
          <div class="panel-title">全局启用</div>
          <div class="panel-desc">所有 bot 的默认开关；未单独设置的 bot 跟随全局。</div>
        </div>
        <div class="panel-actions">
          <el-tag :type="plugin?.enabled ? 'success' : 'info'" effect="plain">
            {{ plugin?.enabled ? '已启用' : '已关闭' }}
          </el-tag>
          <el-switch
            :model-value="plugin?.enabled ?? false"
            :loading="globalToggling"
            :disabled="!plugin || globalToggling"
            @change="(val: string | number | boolean) => handleGlobalToggle(!!val)"
          />
        </div>
      </div>
    </section>

    <!-- 按 bot 开关 -->
    <section class="panel">
      <div class="panel-head">
        <div>
          <div class="panel-title">按 Bot 启用</div>
          <div class="panel-desc">每个 bot 单独开关。</div>
        </div>
      </div>
      <div v-loading="loading" class="bot-list">
        <div v-for="row in botRows" :key="row.bot_id" class="bot-row">
          <div class="bot-main">
            <span class="bot-name">{{ row.name }}</span>
            <span class="bot-id mono">{{ row.bot_id }}</span>
          </div>
          <div class="bot-actions">
            <el-tag size="small" :type="row.bot_enabled ? 'success' : 'info'" effect="plain">
              {{ row.bot_enabled ? '已启用' : '已禁用' }}
            </el-tag>
            <el-switch
              :model-value="row.bot_enabled"
              :loading="botPending.has(row.bot_id)"
              :disabled="botPending.has(row.bot_id)"
              @change="(val: string | number | boolean) => handleBotToggle(row.bot_id, !!val)"
            />
          </div>
        </div>
        <el-empty v-if="!botRows.length" :image-size="60" description="暂无可用 Bot（需先在 MF 或 Rust 管理页创建实例）" />
      </div>
    </section>

    <!-- 运行状态 -->
    <section class="panel">
      <div class="panel-head">
        <div>
          <div class="panel-title">运行状态</div>
          <div class="panel-desc">每 5 秒自动刷新。</div>
        </div>
        <el-button size="small" :loading="statusLoading" @click="loadStatus()">刷新状态</el-button>
      </div>
      <el-alert v-if="statusError" type="error" :closable="false" show-icon :title="statusError" class="hint-alert" />
      <el-table v-loading="statusLoading" :data="statusRows" size="small" empty-text="暂无运行状态">
        <el-table-column label="Bot" min-width="160">
          <template #default="{ row }">
            <span class="bot-name">{{ row.name }}</span>
            <span class="bot-id mono">{{ row.bot_id }}</span>
          </template>
        </el-table-column>
        <el-table-column label="运行中" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="row.running ? 'success' : 'info'">
              {{ row.running ? '运行中' : '未运行' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="累计买入" width="90">
          <template #default="{ row }">{{ row.total_bought }}</template>
        </el-table-column>
        <el-table-column label="累计丢出" width="90">
          <template #default="{ row }">{{ row.total_dropped }}</template>
        </el-table-column>
        <el-table-column label="最近一次结果" min-width="280">
          <template #default="{ row }">
            <template v-if="row.last_result">
              <el-tag size="small" :type="row.last_result.ok ? 'success' : 'danger'">
                {{ row.last_result.ok ? '成功' : '失败' }}
              </el-tag>
              <span class="result-text mono">
                reason={{ row.last_result.reason ?? '—' }} · bought={{ row.last_result.bought ?? 0 }} · dropped={{ row.last_result.dropped ?? 0 }}
                <template v-if="row.last_result.drop_error"> · drop_error={{ row.last_result.drop_error }}</template>
                <template v-if="row.last_result.ts"> · {{ fmtTime(row.last_result.ts) }}</template>
              </span>
            </template>
            <span v-else class="muted">暂无记录</span>
          </template>
        </el-table-column>
      </el-table>
    </section>

    <!-- 配置表单 -->
    <section class="panel">
      <div class="panel-head">
        <div>
          <div class="panel-title">配置</div>
          <div class="panel-desc">保存后立即生效。</div>
        </div>
        <div class="panel-actions">
          <el-button :disabled="saving || configLoading || !configLoaded" @click="resetConfig">恢复默认</el-button>
          <el-button type="primary" :loading="saving" :disabled="configLoading || !configLoaded" @click="saveConfig">保存配置</el-button>
        </div>
      </div>

      <el-alert v-if="configError" type="error" :closable="false" show-icon :title="configError" class="hint-alert" />

      <div v-loading="configLoading">
        <div class="sub-title">购买目标 targets</div>
        <div class="target-list">
          <div v-for="(t, i) in form.targets" :key="i" class="target-row">
            <el-input v-model="t.item" placeholder="物品 id，如 minecraft:lapis_lazuli" class="target-item" />
            <el-input-number
              v-model="t.max_price"
              :min="0"
              :step="1"
              :controls="false"
              placeholder="单件最高价（空=不限）"
              class="target-price"
            />
            <el-button size="small" type="danger" plain :disabled="form.targets.length <= 1" @click="removeTarget(i)">
              删除
            </el-button>
          </div>
          <el-button size="small" type="primary" plain @click="addTarget">+ 添加目标</el-button>
          <div class="field-hint">item 可带 minecraft: 前缀；max_price 为空表示不限价。</div>
        </div>

        <div class="sub-title">扫描 / 上矿车</div>
        <div class="form-grid">
          <div class="field">
            <label class="field-label">scan_radius（扫描半径）</label>
            <el-input-number v-model="form.scan_radius" :min="0.5" :max="8" :step="0.5" />
            <span class="field-hint">默认 3.0，范围 0.5–8</span>
          </div>
          <div class="field">
            <label class="field-label">scan_interval_ms（轮询间隔，毫秒）</label>
            <el-input-number v-model="form.scan_interval_ms" :min="10" :max="5000" :step="10" />
            <span class="field-hint">默认 20</span>
          </div>
          <div class="field">
            <label class="field-label">auto_mount（不在矿车时自动上最近矿车）</label>
            <el-switch v-model="form.auto_mount" active-text="开" inactive-text="关" />
          </div>
          <div class="field">
            <label class="field-label">mount_radius（找矿车半径）</label>
            <el-input-number v-model="form.mount_radius" :min="0.5" :max="8" :step="0.5" />
            <span class="field-hint">默认 3.0，范围 0.5–8</span>
          </div>
        </div>

        <div class="sub-title">交易行为</div>
        <div class="form-grid">
          <div class="field">
            <label class="field-label">cooldown_ms（一次 burst 后的冷却，毫秒）</label>
            <el-input-number v-model="form.cooldown_ms" :min="0" :max="60000" :step="50" />
            <span class="field-hint">默认 200</span>
          </div>
          <div class="field">
            <label class="field-label">count_cap（单次 burst 最多买几笔，空=不限）</label>
            <el-input-number v-model="form.count_cap" :min="0" :step="1" :controls="false" placeholder="空=不限" />
            <span class="field-hint">默认不限</span>
          </div>
          <div class="field">
            <label class="field-label">max_price（全局单件价格上限，空=不限）</label>
            <el-input-number v-model="form.max_price" :min="0" :step="1" :controls="false" placeholder="空=不限" />
            <span class="field-hint">targets 的 max_price 优先；默认不限</span>
          </div>
          <div class="field">
            <label class="field-label">daily_once（同一村民每天只交易一次）</label>
            <el-switch v-model="form.daily_once" active-text="开" inactive-text="关" />
            <span class="field-hint">默认关</span>
          </div>
          <div class="field">
            <label class="field-label">auto_drop（每次交易后就地丢出目标输出物，默认青金石）</label>
            <el-switch v-model="form.auto_drop" active-text="开" inactive-text="关" />
            <span class="field-hint">默认关；开启后每次交易后丢出该物品全部持有量</span>
          </div>
        </div>

        <div class="sub-title">超时 / 调试</div>
        <div class="form-grid">
          <div class="field">
            <label class="field-label">open_timeout_ms（开窗超时，毫秒）</label>
            <el-input-number v-model="form.open_timeout_ms" :min="100" :max="60000" :step="100" />
            <span class="field-hint">默认 2500</span>
          </div>
          <div class="field">
            <label class="field-label">burst_timeout_ms（交易阶段超时，毫秒）</label>
            <el-input-number v-model="form.burst_timeout_ms" :min="100" :max="60000" :step="100" />
            <span class="field-hint">默认 1000（建议 800–1200）</span>
          </div>
          <div class="field">
            <label class="field-label">verbose（打更详细的调试日志）</label>
            <el-switch v-model="form.verbose" active-text="开" inactive-text="关" />
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { pluginApi } from '@/api/plugin'
import { botApi } from '@/api/bot'
import { errMsg } from '@/utils/error'

/** 插件名（后端 builtin 插件） */
const PLUGIN_NAME = 'villager_trade'

/** 与后端 villager_trade.Plugin.default_config 对齐的默认值（用于「恢复默认」与缺省回填） */
const DEFAULT_CONFIG: Record<string, any> = {
  targets: [{ item: 'minecraft:lapis_lazuli', max_price: null }],
  scan_radius: 3.0,
  scan_interval_ms: 20,
  auto_mount: true,
  mount_radius: 3.0,
  cooldown_ms: 200,
  count_cap: null,
  daily_once: false,
  auto_drop: false,
  max_price: null,
  open_timeout_ms: 2500,
  burst_timeout_ms: 1000,
  verbose: false,
}

interface PluginBotState {
  bot_id: string
  bot_enabled: boolean
}

interface VillagerTradePlugin {
  name: string
  version: string
  enabled: boolean
  engine: string
  description: string
  bots: PluginBotState[]
}

interface BotInfo {
  bot_id: string
  name?: string
  status?: string
  mc_username?: string
}

interface TradeState {
  bot_id: string
  running: boolean
  last_result: Record<string, any> | null
  total_bought: number
  /** 累计丢出的青金石数量（后端新增状态字段，缺省按 0 显示） */
  total_dropped?: number
}

interface BotRow {
  bot_id: string
  name: string
  bot_enabled: boolean
}

interface StatusRow extends TradeState {
  name: string
}

const loading = ref(false)
const pageError = ref('')
const plugin = ref<VillagerTradePlugin | null>(null)
const bots = ref<BotInfo[]>([])
const botPending = ref<Set<string>>(new Set())
const globalToggling = ref(false)

const configLoading = ref(false)
const configError = ref('')
const configLoaded = ref(false)
const saving = ref(false)
const form = reactive<Record<string, any>>(cloneConfig(DEFAULT_CONFIG))
const defaultConfig = ref<Record<string, any>>(cloneConfig(DEFAULT_CONFIG))

const statusLoading = ref(false)
const statusError = ref('')
const statusMap = ref<Record<string, TradeState>>({})
let statusTimer: number | undefined

/** 深拷贝配置（targets 数组会被直接编辑，不能共享引用） */
function cloneConfig(src: Record<string, any>): Record<string, any> {
  return JSON.parse(JSON.stringify(src ?? {}))
}

function toNumber(value: any, fallback: number): number {
  const n = Number(value)
  return Number.isFinite(n) ? n : fallback
}

function toOptionalNumber(value: any): number | null {
  if (value === null || value === undefined || value === '') return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

function toBool(value: any, fallback: boolean): boolean {
  if (value === undefined || value === null) return fallback
  if (typeof value === 'string') {
    return !['', 'false', '0', 'no', 'none', 'null'].includes(value.trim().toLowerCase())
  }
  return !!value
}

/** 把任意来源的 targets 归一化成表单可编辑的行（item 字符串 / {item,max_price} 都接受） */
function normalizeTargets(raw: any): Array<{ item: string; max_price: number | null }> {
  if (!Array.isArray(raw)) return cloneConfig(DEFAULT_CONFIG).targets
  const out = raw
    .map((t: any) => {
      if (typeof t === 'string') return { item: t, max_price: null }
      return { item: String(t?.item ?? ''), max_price: toOptionalNumber(t?.max_price) }
    })
    .filter((t: any) => String(t.item ?? '').trim())
  return out.length ? out : cloneConfig(DEFAULT_CONFIG).targets
}

/** 把后端 config 回填到表单（缺省字段用默认值补齐） */
function applyConfigToForm(cfg: Record<string, any>) {
  const c = cfg || {}
  form.targets = normalizeTargets(c.targets !== undefined ? c.targets : DEFAULT_CONFIG.targets)
  form.scan_radius = toNumber(c.scan_radius, DEFAULT_CONFIG.scan_radius)
  form.scan_interval_ms = toNumber(c.scan_interval_ms, DEFAULT_CONFIG.scan_interval_ms)
  form.auto_mount = toBool(c.auto_mount, DEFAULT_CONFIG.auto_mount)
  form.mount_radius = toNumber(c.mount_radius, DEFAULT_CONFIG.mount_radius)
  form.cooldown_ms = toNumber(c.cooldown_ms, DEFAULT_CONFIG.cooldown_ms)
  form.count_cap = toOptionalNumber(c.count_cap)
  form.daily_once = toBool(c.daily_once, DEFAULT_CONFIG.daily_once)
  form.auto_drop = toBool(c.auto_drop, DEFAULT_CONFIG.auto_drop)
  form.max_price = toOptionalNumber(c.max_price)
  form.open_timeout_ms = toNumber(c.open_timeout_ms, DEFAULT_CONFIG.open_timeout_ms)
  form.burst_timeout_ms = toNumber(c.burst_timeout_ms, DEFAULT_CONFIG.burst_timeout_ms)
  form.verbose = toBool(c.verbose, DEFAULT_CONFIG.verbose)
}

/** bot_id -> 显示名（来自 /api/mcc-bots 的 name 字段，缺失回退 mc_username / bot_id） */
const botNameMap = computed(() => {
  const m = new Map<string, string>()
  for (const b of bots.value) {
    m.set(b.bot_id, b.name || b.mc_username || b.bot_id)
  }
  return m
})

/** 按 bot 开关列表 = 插件 bots 数组（每项 bot_enabled 为实际生效状态） */
const botRows = computed<BotRow[]>(() => {
  const list = plugin.value?.bots ?? []
  return list.map((b) => ({
    bot_id: b.bot_id,
    name: botNameMap.value.get(b.bot_id) || b.bot_id,
    bot_enabled: !!b.bot_enabled,
  }))
})

/** 运行状态行 = 状态接口返回的 bot ∪ 插件 bots */
const statusRows = computed<StatusRow[]>(() => {
  const ids = new Set<string>()
  for (const id of Object.keys(statusMap.value || {})) ids.add(id)
  for (const b of plugin.value?.bots ?? []) ids.add(b.bot_id)
  return [...ids]
    .map((id) => {
      const s = statusMap.value?.[id]
      return {
        bot_id: id,
        name: botNameMap.value.get(id) || id,
        running: !!s?.running,
        last_result: s?.last_result ?? null,
        total_bought: s?.total_bought ?? 0,
        total_dropped: s?.total_dropped ?? 0,
      }
    })
    .sort((a, b) => a.name.localeCompare(b.name))
})

function fmtTime(ts?: string | null): string {
  if (!ts) return ''
  try {
    const d = new Date(ts)
    if (Number.isNaN(d.getTime())) return ''
    const p = (n: number) => String(n).padStart(2, '0')
    return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
  } catch {
    return ''
  }
}

/** 加载插件列表 + mcc-bots 名字（/api/plugins 返回 villager_trade 的 enabled + bots） */
async function loadPluginInfo() {
  pageError.value = ''
  try {
    const [pluginsResp, botsResp] = await Promise.all([pluginApi.listPlugins(), botApi.list()])
    const pluginList = (pluginsResp.data || []) as VillagerTradePlugin[]
    bots.value = Array.isArray(botsResp.data) ? botsResp.data : []
    const found = pluginList.find((p) => p.name === PLUGIN_NAME) ?? null
    plugin.value = found
    if (!found) {
      pageError.value = '后端未加载 villager_trade 插件（请确认插件管理器已启动）'
    }
  } catch (e) {
    pageError.value = `加载插件信息失败：${errMsg(e, '未知错误')}`
    ElMessage.error(errMsg(e, '加载插件信息失败'))
  }
}

/** 加载插件配置（GET /api/plugins/villager_trade/config） */
async function loadConfig() {
  configLoading.value = true
  configError.value = ''
  try {
    const { data } = await pluginApi.getPluginConfig(PLUGIN_NAME)
    defaultConfig.value = cloneConfig({ ...DEFAULT_CONFIG, ...(data.default_config || {}) })
    applyConfigToForm({ ...defaultConfig.value, ...(data.config || {}) })
    configLoaded.value = true
  } catch (e) {
    configLoaded.value = false
    configError.value = `加载配置失败：${errMsg(e, '未知错误')}`
  } finally {
    configLoading.value = false
  }
}

/** 加载全部 bot 的运行状态（GET /api/plugins/villager_trade/status → dict of bot->state） */
async function loadStatus(silent = false) {
  if (!silent) statusLoading.value = true
  try {
    const { data } = await pluginApi.getVillagerTradeStatusAll()
    statusMap.value = data && typeof data === 'object' ? data : {}
    statusError.value = ''
  } catch (e) {
    if (!silent) statusError.value = `加载运行状态失败：${errMsg(e, '未知错误')}`
  } finally {
    if (!silent) statusLoading.value = false
  }
}

/** 全量刷新：插件信息 + 配置 + 状态 */
async function refreshAll() {
  loading.value = true
  pageError.value = ''
  try {
    await Promise.all([loadPluginInfo(), loadConfig(), loadStatus()])
  } finally {
    loading.value = false
  }
}

/** 全局启用/关闭（pluginApi.enablePlugin / disablePlugin） */
async function handleGlobalToggle(val: boolean) {
  if (!plugin.value || globalToggling.value) return
  globalToggling.value = true
  try {
    if (val) {
      await pluginApi.enablePlugin(PLUGIN_NAME)
    } else {
      await pluginApi.disablePlugin(PLUGIN_NAME)
    }
    ElMessage.success(`已${val ? '全局启用' : '全局关闭'} villager_trade`)
    await loadPluginInfo()
  } catch (e) {
    ElMessage.error(errMsg(e, '切换全局开关失败'))
  } finally {
    globalToggling.value = false
  }
}

/** 单个 bot 启用/关闭（pluginApi.enablePluginForBot / disablePluginForBot） */
async function handleBotToggle(botId: string, val: boolean) {
  if (botPending.value.has(botId)) return
  botPending.value.add(botId)
  try {
    if (val) {
      await pluginApi.enablePluginForBot(PLUGIN_NAME, botId)
    } else {
      await pluginApi.disablePluginForBot(PLUGIN_NAME, botId)
    }
    const target = plugin.value?.bots?.find((b) => b.bot_id === botId)
    if (target) target.bot_enabled = val
    ElMessage.success(`已${val ? '启用' : '关闭'} bot ${botId} 的自动交易`)
  } catch (e) {
    ElMessage.error(errMsg(e, '切换 bot 开关失败'))
    await loadPluginInfo()
  } finally {
    botPending.value.delete(botId)
  }
}

function addTarget() {
  if (!Array.isArray(form.targets)) form.targets = []
  form.targets.push({ item: '', max_price: null })
}

function removeTarget(index: number | string) {
  const idx = Number(index)
  if (!Array.isArray(form.targets) || form.targets.length <= 1) return
  form.targets.splice(idx, 1)
}

/** 恢复默认（只回填表单，需点「保存配置」才会生效） */
function resetConfig() {
  applyConfigToForm(cloneConfig(defaultConfig.value))
  ElMessage.info('已恢复默认配置，点击「保存配置」后生效')
}

/** 基本校验：targets 非空 + 数值范围 */
function validateForm(): string | null {
  const targets = Array.isArray(form.targets) ? form.targets : []
  if (!targets.length) return '至少需要一个购买目标（targets）'
  for (let i = 0; i < targets.length; i++) {
    if (!String(targets[i]?.item ?? '').trim()) return `第 ${i + 1} 个购买目标的物品 id 不能为空`
  }
  const ranges: Array<[string, string, number, number]> = [
    ['scan_radius', 'scan_radius', 0.5, 8],
    ['scan_interval_ms', 'scan_interval_ms', 10, 5000],
    ['mount_radius', 'mount_radius', 0.5, 8],
    ['cooldown_ms', 'cooldown_ms', 0, 60000],
    ['open_timeout_ms', 'open_timeout_ms', 100, 60000],
    ['burst_timeout_ms', 'burst_timeout_ms', 100, 60000],
  ]
  for (const [key, label, lo, hi] of ranges) {
    const n = Number(form[key])
    if (!Number.isFinite(n) || n < lo || n > hi) return `${label} 需为 ${lo}–${hi} 之间的数字`
  }
  if (form.count_cap !== null && form.count_cap !== undefined && form.count_cap !== '') {
    const n = Number(form.count_cap)
    if (!Number.isFinite(n) || n < 0) return 'count_cap 需为不小于 0 的数字，或留空'
  }
  if (form.max_price !== null && form.max_price !== undefined && form.max_price !== '') {
    const n = Number(form.max_price)
    if (!Number.isFinite(n) || n < 0) return 'max_price 需为不小于 0 的数字，或留空'
  }
  return null
}

/** 组装 PUT 的 config（字段与 villager_trade.default_config 一致） */
function buildPayload(): Record<string, any> {
  const optional = (v: any) => (v === null || v === undefined || v === '' ? null : Number(v))
  return {
    targets: (form.targets as any[]).map((t) => ({
      item: String(t?.item ?? '').trim(),
      max_price: optional(t?.max_price),
    })),
    scan_radius: Number(form.scan_radius),
    scan_interval_ms: Number(form.scan_interval_ms),
    auto_mount: !!form.auto_mount,
    mount_radius: Number(form.mount_radius),
    cooldown_ms: Number(form.cooldown_ms),
    count_cap: optional(form.count_cap),
    daily_once: !!form.daily_once,
    auto_drop: !!form.auto_drop,
    max_price: optional(form.max_price),
    open_timeout_ms: Number(form.open_timeout_ms),
    burst_timeout_ms: Number(form.burst_timeout_ms),
    verbose: !!form.verbose,
  }
}

/** 保存配置（PUT /api/plugins/villager_trade/config），保存后立即生效 */
async function saveConfig() {
  if (!configLoaded.value || configError.value) {
    ElMessage.warning('配置尚未成功加载，禁止保存以免覆盖')
    return
  }
  const invalid = validateForm()
  if (invalid) {
    ElMessage.warning(invalid)
    return
  }
  saving.value = true
  try {
    const { data } = await pluginApi.savePluginConfig(PLUGIN_NAME, buildPayload())
    if (data?.config) applyConfigToForm(data.config)
    ElMessage.success('配置已保存并立即生效')
  } catch (e) {
    ElMessage.error(errMsg(e, '保存配置失败'))
  } finally {
    saving.value = false
  }
}

onMounted(async () => {
  await refreshAll()
  statusTimer = window.setInterval(() => loadStatus(true), 5000)
})

onBeforeUnmount(() => {
  if (statusTimer) window.clearInterval(statusTimer)
})
</script>

<style scoped>
.auto-trade-page {
  max-width: 1080px;
  padding-bottom: 32px;
}
.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}
.page-title {
  color: var(--accent);
  font-family: var(--font-display);
  font-size: 22px;
  font-weight: 400;
  letter-spacing: -0.4px;
  margin: 0 0 2px;
}
.page-subtitle {
  color: var(--text-muted);
  font-size: 13px;
  margin: 0;
}
.hint-alert {
  margin-bottom: 12px;
}
.panel {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
  padding: 12px 14px;
  margin-top: 12px;
}
.panel-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.panel-title {
  font-size: 15px;
  font-weight: 600;
}
.panel-desc {
  color: var(--text-muted);
  font-size: 12px;
  margin-top: 3px;
  line-height: 1.5;
}
.panel-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.bot-list {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 0;
}
.bot-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  border-bottom: 1px solid var(--border-subtle);
  padding: 8px 2px;
}
.bot-row:last-child {
  border-bottom: none;
}
.bot-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.bot-name {
  font-size: 13px;
  font-weight: 600;
}
.bot-id {
  font-size: 12px;
  color: var(--text-muted);
}
.bot-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}
.result-text {
  font-size: 12px;
  color: var(--text-secondary);
  margin-left: 6px;
  overflow-wrap: anywhere;
}
.muted {
  color: var(--text-muted);
  font-size: 12px;
}
.sub-title {
  font-size: 13px;
  font-weight: 600;
  margin: 12px 0 6px;
  padding-bottom: 4px;
  border-bottom: 1px solid var(--border-subtle);
}
.target-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.target-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.target-item {
  flex: 1 1 240px;
  min-width: 180px;
}
.target-price {
  width: 190px;
}
.form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 10px 14px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.field-label {
  font-size: 12px;
  color: var(--text-secondary);
  line-height: 1.4;
}
.field-hint {
  font-size: 11px;
  color: var(--text-muted);
  line-height: 1.4;
}

@media (max-width: 768px) {
  .page-head {
    flex-direction: column;
    align-items: flex-start;
  }
  .panel-head {
    flex-direction: column;
  }
  .panel-actions {
    flex-wrap: wrap;
  }
  .target-price {
    width: 100%;
  }
  .bot-row {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
