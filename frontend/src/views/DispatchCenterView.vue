<template>
  <div class="dispatch-center">
    <!-- ══════════ 服务器实时状态面板 ══════════ -->
    <el-card class="server-panel" shadow="never">
      <template #header>
        <div class="sp-head">
          <span class="sp-title">服务器状态</span>
          <el-tag :type="serverTone" effect="dark" size="small" class="sp-badge">{{ serverStateText }}</el-tag>
          <span class="sp-spacer" />
          <span class="sp-updated" v-if="lastUpdated">更新于 {{ lastUpdated }}</span>
          <el-button size="small" text type="primary" :loading="loading" @click="refreshAll">刷新</el-button>
        </div>
      </template>

      <div v-if="!server" class="sp-empty">服务器状态未就绪（等待调度后端 B 提供 /api/dispatch/server，当前展示占位）</div>
      <template v-else>
        <div class="sp-metrics">
          <div class="sp-metric">
            <span class="sp-metric-label">连续失败次数</span>
            <span class="sp-metric-val" :class="{ danger: server.consecutive_failures >= server.failure_threshold }">{{ server.consecutive_failures }} / {{ server.failure_threshold }}</span>
          </div>
          <div class="sp-metric">
            <span class="sp-metric-label">下次探活倒计时</span>
            <span class="sp-metric-val mono" :class="{ warn: probeOverdue }">{{ probeCountdown }}</span>
          </div>
          <div class="sp-metric">
            <span class="sp-metric-label">探测 Bot</span>
            <span class="sp-metric-val">{{ probeBotName || '未指定' }}</span>
          </div>
          <div class="sp-metric">
            <span class="sp-metric-label">最近探活结果</span>
            <span class="sp-metric-val" :class="probeResultTone">{{ server.last_probe_result || '—' }}</span>
          </div>
        </div>

        <div class="sp-config">
          <el-form inline size="small" class="sp-form">
            <el-form-item label="失败阈值">
              <el-input-number v-model="serverForm.failure_threshold" :min="1" :max="99" :controls="false" class="sp-num" @change="markServerDirty" />
            </el-form-item>
            <el-form-item label="探活间隔(s)">
              <el-input-number v-model="serverForm.probe_interval_s" :min="30" :max="86400" :step="60" :controls="false" class="sp-num" @change="markServerDirty" />
            </el-form-item>
            <el-form-item label="探测 Bot">
              <el-select v-model="serverForm.probe_bot_id" clearable placeholder="选择探测 Bot" class="sp-select" @change="markServerDirty">
                <el-option v-for="opt in probeBotOptions" :key="opt.id" :label="opt.name" :value="opt.id" />
              </el-select>
            </el-form-item>
            <el-form-item>
              <el-button type="primary" size="small" :loading="savingServer" :disabled="!serverDirty" @click="saveServerConfig">保存配置</el-button>
              <el-button size="small" :loading="probing" @click="probeNow">立即探活</el-button>
            </el-form-item>
          </el-form>
        </div>

        <el-collapse v-if="server.history && server.history.length" class="sp-history">
          <el-collapse-item :title="`探活历史（最近 ${server.history.length} 条）`" name="h">
            <el-table :data="server.history.slice(0, 20)" size="small" class="sp-history-table">
              <el-table-column label="时间" width="170">
                <template #default="{ row }">{{ fmtTime(row.ts) }}</template>
              </el-table-column>
              <el-table-column label="状态变化" min-width="150">
                <template #default="{ row }">
                  <span class="mono">{{ row.state_from || '-' }} → {{ row.state_to || '-' }}</span>
                </template>
              </el-table-column>
              <el-table-column label="方式" width="90">
                <template #default="{ row }">{{ row.method || '-' }}</template>
              </el-table-column>
              <el-table-column label="结果" width="80">
                <template #default="{ row }">
                  <el-tag size="small" :type="row.ok ? 'success' : 'danger'">{{ row.ok ? '成功' : '失败' }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column prop="detail" label="详情" show-overflow-tooltip />
            </el-table>
          </el-collapse-item>
        </el-collapse>
      </template>
    </el-card>

    <!-- ══════════ 概览统计 ══════════ -->
    <div class="stats-row">
      <div class="stat-item">
        <span class="stat-value" style="color: var(--chart-1)">{{ stats.running }}</span>
        <div><div class="stat-label">运行中</div><div class="stat-sub">任务</div></div>
      </div>
      <div class="stat-item">
        <span class="stat-value" style="color: var(--chart-2)">{{ stats.queued }}</span>
        <div><div class="stat-label">排队中</div><div class="stat-sub">等待调度</div></div>
      </div>
      <div class="stat-item">
        <span class="stat-value" style="color: var(--chart-3)">{{ stats.completed }}</span>
        <div><div class="stat-label">已完成</div><div class="stat-sub">历史记录</div></div>
      </div>
      <div class="stat-item">
        <span class="stat-value" style="color: var(--chart-5)">{{ stats.bot_idle }}<span class="stat-slash">/{{ stats.bot_total }}</span></span>
        <div><div class="stat-label">空闲 Bot</div><div class="stat-sub">在线 {{ stats.bot_online }}</div></div>
      </div>
    </div>

    <!-- ══════════ Bot 状态卡片 ══════════ -->
    <div class="section">
      <div class="section-header">
        <h3 class="section-title">Bot 状态与任务排布</h3>
        <span class="section-sub">区域 / 血量饱食 / 坐标 / 当前动作 / 背包 / AFK / 任务队列</span>
      </div>
      <div v-if="!botCards.length" class="empty-text">-- 暂无 Bot --</div>
      <div v-else class="bot-grid">
        <div v-for="bot in botCards" :key="bot.bot_id" class="bot-card">
          <div class="bot-head">
            <span class="engine-badge" :class="bot.engine === 'mcc' ? 'mcc' : 'mineflayer'">{{ (bot.engine || 'MF').toUpperCase().slice(0, 3) }}</span>
            <span class="bot-name">{{ bot.name }}</span>
            <span class="bot-online" :class="bot.online ? 'on' : 'off'">{{ bot.online ? '在线' : '离线' }}</span>
          </div>

          <!-- 区域 / 动作 / 坐标 -->
          <div class="bot-tags-row">
            <el-tag v-if="bot.region" size="small" :type="regionTone(bot.region)" effect="plain">{{ regionLabelText(bot.region) }}</el-tag>
            <el-tag v-if="bot.action" size="small" type="info" effect="plain">{{ botActionText(bot.action) }}</el-tag>
            <span class="bot-pos mono" :title="'世界坐标'">{{ fmtPos(bot.position) }}</span>
          </div>

          <!-- 血量 / 饱食 -->
          <div class="vital">
            <span class="vital-label">血量</span>
            <el-progress :percentage="clampPct(bot.health, 20)" :stroke-width="6" :show-text="false" :color="vitalColor(bot.health, 20)" class="vital-bar" />
            <span class="vital-num mono">{{ numOrDash(bot.health) }}</span>
          </div>
          <div class="vital">
            <span class="vital-label">饱食</span>
            <el-progress :percentage="clampPct(bot.food, 20)" :stroke-width="6" :show-text="false" :color="vitalColor(bot.food, 20)" class="vital-bar" />
            <span class="vital-num mono">{{ numOrDash(bot.food) }}</span>
          </div>

          <!-- 背包快照（可折叠） -->
          <el-collapse class="bot-collapse">
            <el-collapse-item :name="`inv-${bot.bot_id}`">
              <template #title>
                <span class="collapse-title">背包快照 <span class="muted">({{ bot.inventory.length }})</span></span>
              </template>
              <div v-if="!bot.inventory.length" class="mini-empty">背包为空 / 未采集</div>
              <div v-else class="inv-grid">
                <div v-for="(it, i) in bot.inventory" :key="i" class="inv-item" :title="`${it.item} × ${it.count}`">
                  <ItemIcon :item-id="it.item" :name="it.item" :size="20" class="inv-icon" />
                  <span class="inv-count mono">×{{ it.count }}</span>
                </div>
              </div>
            </el-collapse-item>
          </el-collapse>

          <!-- AFK 策略 -->
          <div class="afk-box">
            <div class="afk-head">
              <span class="collapse-title">AFK 策略</span>
              <el-switch v-model="afkOf(bot).enabled" size="small" />
            </div>
            <div class="afk-row">
              <el-select v-model="afkOf(bot).strategy" size="small" class="afk-strategy" :disabled="!afkOf(bot).enabled">
                <el-option label="原地待机" value="idle" />
                <el-option label="随机游走" value="wander" />
                <el-option label="执行指令" value="command" />
              </el-select>
              <el-input-number v-model="afkOf(bot).interval_s" :min="5" :max="3600" :step="5" :controls="false" size="small" class="afk-interval" :disabled="!afkOf(bot).enabled" />
              <span class="afk-unit">秒</span>
              <el-button size="small" :loading="afkSaving[bot.bot_id]" @click="saveAfk(bot)">保存</el-button>
            </div>
            <el-input v-if="afkOf(bot).strategy === 'command'" v-model="afkOf(bot).command" size="small" placeholder="AFK 时执行的指令，如 /warp afk" class="afk-cmd" :disabled="!afkOf(bot).enabled" />
          </div>

          <!-- 任务队列 -->
          <div class="queue-box">
            <div class="queue-head">
              <span class="collapse-title">任务队列 <span class="muted">({{ bot.queue.length }})</span></span>
            </div>
            <div v-if="!bot.queue.length" class="mini-empty">队列为空</div>
            <div v-for="(q, qi) in bot.queue" :key="q.id" class="queue-item">
              <span class="q-seq mono">{{ q.seq ?? qi + 1 }}</span>
              <span class="q-type" :class="q.task_type">{{ taskTypeLabel(q.task_type) }}</span>
              <span class="q-name" :title="q.name || q.task_id">{{ q.name || q.task_id }}</span>
              <span class="q-prio mono" :title="'优先级'">P{{ q.priority }}</span>
              <el-button size="small" text :disabled="qi === 0" @click="moveQueue(bot, qi, -1)">↑</el-button>
              <el-button size="small" text :disabled="qi === bot.queue.length - 1" @click="moveQueue(bot, qi, 1)">↓</el-button>
              <el-button size="small" text type="danger" @click="removeQueue(bot, q)">删</el-button>
            </div>
            <div class="queue-add">
              <el-select v-model="queueSel[bot.bot_id]" size="small" placeholder="选择任务加入队列" clearable class="queue-add-select">
                <el-option v-for="opt in taskOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
              </el-select>
              <el-input-number v-model="queuePrio[bot.bot_id]" :controls="false" :min="0" :max="99" size="small" class="queue-add-prio" placeholder="优先级" />
              <el-button size="small" type="primary" :disabled="!queueSel[bot.bot_id]" :loading="queueAdding[bot.bot_id]" @click="addQueue(bot)">加入</el-button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- ══════════ 任务列表 / CRUD ══════════ -->
    <div class="section">
      <div class="section-header">
        <h3 class="section-title">任务列表</h3>
        <div class="header-tools">
          <el-tabs v-model="activeTab" class="task-tabs">
            <el-tab-pane label="全部" name="all" />
            <el-tab-pane label="地图画建造" name="map_art" />
            <el-tab-pane label="物流任务" name="logistics" />
            <el-tab-pane label="仓库扫描" name="scan" />
          </el-tabs>
          <el-button size="small" type="primary" @click="$router.push('/map-art-tasks')">+ 新建地图画任务</el-button>
        </div>
      </div>
      <el-table :data="pagedTasks" v-loading="loading" stripe empty-text="暂无任务" size="default">
        <el-table-column label="类型" width="90">
          <template #default="{ row }">
            <span class="task-type" :class="row.type">{{ taskTypeLabel(row.type) }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="name" label="任务名" min-width="150" show-overflow-tooltip />
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <span class="task-status" :class="row.status">{{ row.status_label }}</span>
            <el-tag v-if="row.pause_reason" size="small" type="warning" effect="plain" class="pause-reason">{{ pauseReasonText(row.pause_reason) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="优先级" width="80">
          <template #default="{ row }">
            <span class="mono">{{ row.priority != null ? 'P' + row.priority : '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="指派 Bot" min-width="120">
          <template #default="{ row }">
            <span v-if="row.bots && row.bots.length" class="bot-tags">
              <el-tag v-for="b in row.bots" :key="b.bot_id" size="small" effect="plain">{{ b.bot_name || b.bot_id }}</el-tag>
            </span>
            <span v-else class="muted-text">—</span>
          </template>
        </el-table-column>
        <el-table-column label="进度" width="170">
          <template #default="{ row }">
            <el-progress :percentage="taskPct(row)" :stroke-width="6" :status="row.status === 'completed' ? 'success' : (row.status === 'failed' || row.status === 'cancelled' ? 'exception' : undefined)" />
            <div class="task-meta mono">{{ taskProgressText(row) }}</div>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="230" fixed="right">
          <template #default="{ row }">
            <template v-if="row.type === 'map_art'">
              <el-button v-if="row.status === 'running'" size="small" text type="warning" @click="controlTask(row, 'pause')">暂停</el-button>
              <el-button v-if="row.status === 'paused'" size="small" text type="success" @click="controlTask(row, 'resume')">恢复</el-button>
              <el-button v-if="row.status === 'running' || row.status === 'paused'" size="small" text type="danger" @click="controlTask(row, 'stop')">停止</el-button>
              <el-button v-if="row.status !== 'running'" size="small" text type="danger" @click="deleteTask(row)">删除</el-button>
              <el-button size="small" text type="primary" @click="openAddQueueForTask(row)">派发</el-button>
            </template>
            <span v-else class="muted-text">—</span>
          </template>
        </el-table-column>
      </el-table>
      <div class="pager-row">
        <el-pagination
          v-if="filteredTasks.length > pageSize"
          layout="total, prev, pager, next"
          :total="filteredTasks.length"
          :page-size="pageSize"
          :current-page="page"
          @current-change="page = $event"
        />
      </div>
    </div>

    <!-- 派发到队列弹窗（任务表「派发」按钮） -->
    <el-dialog v-model="dispatchDialog" title="派发任务到 Bot 队列" width="440px" append-to-body>
      <el-form label-width="90px" size="small">
        <el-form-item label="任务">
          <span class="mono">{{ dispatchTaskLabel }}</span>
        </el-form-item>
        <el-form-item label="目标 Bot">
          <el-select v-model="dispatchBotId" placeholder="选择 Bot" style="width: 100%">
            <el-option v-for="b in botCards" :key="b.bot_id" :label="b.name" :value="b.bot_id" />
          </el-select>
        </el-form-item>
        <el-form-item label="优先级">
          <el-input-number v-model="dispatchPriority" :min="0" :max="99" :controls="false" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dispatchDialog = false">取消</el-button>
        <el-button type="primary" :disabled="!dispatchBotId" :loading="dispatchAdding" @click="confirmDispatch">派发</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { tasksApi } from '@/api/tasks'
import { mapArtApi, type MapArtControlAction } from '@/api/mapArt'
import {
  dispatchApi,
  serverStateLabel,
  serverStateTone,
  regionLabelText,
  regionTone,
  botActionText,
  type DispatchServerStatus,
  type DispatchBot,
  type DispatchBotStatus,
  type DispatchQueueItem,
  type AfkConfig,
} from '@/api/dispatch'
import { useSocketIO } from '@/composables/useSocketIO'
import ItemIcon from '@/components/ItemIcon.vue'
import { errMsg } from '@/utils/error'

// ── 类型 ──
interface TaskRow {
  type: 'map_art' | 'logistics' | 'scan' | 'manual'
  id: string
  name: string
  status: string
  status_label: string
  progress: { placed?: number; total?: number; percent?: number }
  bots: { bot_id: string; bot_name?: string; state?: string }[]
  engine?: string
  pause_reason?: string | null
  priority?: number | null
  duration_seconds?: number | null
  items_scanned?: number
  scanned_containers?: number
  total_containers?: number
  failed_containers?: number
  current_state?: string | null
  loop_count?: number
  [k: string]: any
}

interface OverviewBot {
  bot_id: string
  name: string
  status: string
  engine: string
  busy?: boolean
  manual?: { working: boolean; name: string } | null
}

interface BotCard {
  bot_id: string
  name: string
  engine: string
  online: boolean
  region: string
  action: string
  health: number | null
  food: number | null
  position: { x?: number; y?: number; z?: number } | null
  inventory: { item: string; count: number }[]
  afk: AfkConfig
  queue: DispatchQueueItem[]
}

const { on, off } = useSocketIO()

const loading = ref(false)
const tasks = ref<TaskRow[]>([])
const overviewBots = ref<OverviewBot[]>([])
const botStatusList = ref<DispatchBotStatus[]>([])
const dispatchBots = ref<DispatchBot[]>([])
const stats = ref({ running: 0, queued: 0, completed: 0, failed: 0, bot_total: 0, bot_online: 0, bot_idle: 0 })
const activeTab = ref('all')
const lastUpdated = ref('')

// ── 服务器面板 ──
const server = ref<DispatchServerStatus | null>(null)
const serverForm = reactive<{ failure_threshold: number; probe_interval_s: number; probe_bot_id: string }>({
  failure_threshold: 3,
  probe_interval_s: 3600,
  probe_bot_id: '',
})
const serverDirty = ref(false)
const savingServer = ref(false)
const probing = ref(false)
const nowTick = ref(Date.now())

const serverStateText = computed(() => serverStateLabel(server.value?.state))
const serverTone = computed(() => serverStateTone(server.value?.state))
const probeBotName = computed(() => {
  const id = server.value?.probe_bot_id
  if (!id) return ''
  const hit = botCards.value.find((b) => b.bot_id === id)
  return hit?.name || id
})
const probeBotOptions = computed(() => botCards.value.map((b) => ({ id: b.bot_id, name: b.name })))
const probeOverdue = computed(() => {
  const npa = server.value?.next_probe_at
  if (!npa) return false
  const t = Date.parse(npa)
  return Number.isFinite(t) && t <= nowTick.value
})
const probeResultTone = computed(() => {
  const r = (server.value?.last_probe_result || '').toLowerCase()
  if (r.includes('fail') || r.includes('失败') || r.includes('error')) return 'danger'
  if (r.includes('ok') || r.includes('成功') || r.includes('success')) return 'success'
  return ''
})
const probeCountdown = computed(() => {
  const npa = server.value?.next_probe_at
  if (!npa) return '未安排'
  const t = Date.parse(npa)
  if (!Number.isFinite(t)) return '—'
  let diff = Math.floor((t - nowTick.value) / 1000)
  if (diff <= 0) return '已到期'
  const h = Math.floor(diff / 3600)
  const m = Math.floor((diff % 3600) / 60)
  const s = diff % 60
  if (h > 0) return `${h}时${m}分${s}秒`
  if (m > 0) return `${m}分${s}秒`
  return `${s}秒`
})

// ── Bot 卡片 ──
const afkDrafts = reactive<Record<string, AfkConfig>>({})
const afkSaving = reactive<Record<string, boolean>>({})
const queueSel = reactive<Record<string, string>>({})
const queuePrio = reactive<Record<string, number>>({})
const queueAdding = reactive<Record<string, boolean>>({})

const botCards = computed<BotCard[]>(() => {
  if (dispatchBots.value.length) {
    return dispatchBots.value.map((b) => ({
      bot_id: b.bot_id,
      name: b.name || b.bot_id,
      engine: b.engine || 'mineflayer',
      online: !!b.online,
      region: b.status?.region_label || '',
      action: b.status?.action || (b.online ? '' : 'offline'),
      health: b.status?.health ?? null,
      food: b.status?.food ?? null,
      position: b.status?.position || null,
      inventory: b.status?.inventory || [],
      afk: b.afk || { enabled: false, strategy: 'idle', command: '', interval_s: 60 },
      queue: b.queue || [],
    }))
  }
  // 退化：用 overview.bots + overview.bot_status 组合
  const statusMap = new Map<string, DispatchBotStatus>()
  for (const s of botStatusList.value) statusMap.set(s.bot_id, s)
  return overviewBots.value.map((b) => {
    const st = statusMap.get(b.bot_id) || ({} as DispatchBotStatus)
    return {
      bot_id: b.bot_id,
      name: b.name || b.bot_id,
      engine: b.engine || 'mineflayer',
      online: b.status === 'online',
      region: st.region_label || '',
      action: st.action || (b.status === 'online' ? '' : 'offline'),
      health: st.health ?? null,
      food: st.food ?? null,
      position: st.position || null,
      inventory: st.inventory || [],
      afk: st.afk || { enabled: false, strategy: 'idle', command: '', interval_s: 60 },
      queue: [],
    }
  })
})

function afkOf(bot: BotCard): AfkConfig {
  if (!afkDrafts[bot.bot_id]) {
    afkDrafts[bot.bot_id] = {
      enabled: !!bot.afk?.enabled,
      strategy: bot.afk?.strategy || 'idle',
      command: bot.afk?.command || '',
      interval_s: bot.afk?.interval_s ?? 60,
    }
  }
  return afkDrafts[bot.bot_id]
}

// ── 任务列表 ──
const taskOptions = computed(() => tasks.value.map((t) => ({ value: `${t.type}::${t.id}`, label: `[${taskTypeLabel(t.type)}] ${t.name}` })))
const filteredTasks = computed(() => (activeTab.value === 'all' ? tasks.value : tasks.value.filter((t) => t.type === activeTab.value)))
const pageSize = 10
const page = ref(1)
const pagedTasks = computed(() => {
  const list = filteredTasks.value
  const start = (page.value - 1) * pageSize
  return list.slice(start, start + pageSize)
})
watch(activeTab, () => { page.value = 1 })
watch(filteredTasks, () => {
  const maxPage = Math.max(1, Math.ceil(filteredTasks.value.length / pageSize))
  if (page.value > maxPage) page.value = maxPage
})

// ── 派发弹窗 ──
const dispatchDialog = ref(false)
const dispatchBotId = ref('')
const dispatchPriority = ref(0)
const dispatchTaskType = ref('')
const dispatchTaskId = ref('')
const dispatchAdding = ref(false)
const dispatchTaskLabel = computed(() => {
  if (!dispatchTaskId.value) return ''
  return `[${taskTypeLabel(dispatchTaskType.value)}] ${dispatchTaskId.value}`
})

// ══════════ 数据加载 ══════════
let loadSeq = 0

function applyServer(s: Partial<DispatchServerStatus> | null | undefined) {
  if (!s || !s.state) return
  server.value = {
    state: s.state,
    since: s.since,
    consecutive_failures: Number(s.consecutive_failures ?? 0),
    failure_threshold: Number(s.failure_threshold ?? 3),
    probe_bot_id: s.probe_bot_id ?? '',
    probe_interval_s: Number(s.probe_interval_s ?? 3600),
    next_probe_at: s.next_probe_at ?? null,
    last_probe_result: s.last_probe_result ?? null,
    history: s.history || server.value?.history || [],
  }
  if (!serverDirty.value) {
    serverForm.failure_threshold = server.value.failure_threshold
    serverForm.probe_interval_s = server.value.probe_interval_s
    serverForm.probe_bot_id = server.value.probe_bot_id || ''
  }
}

async function fetchOverview(silent = false) {
  const seq = ++loadSeq
  if (!silent) loading.value = true
  try {
    const { data } = await tasksApi.getOverview()
    if (seq !== loadSeq) return
    tasks.value = (data.tasks || []) as TaskRow[]
    overviewBots.value = data.bots || []
    stats.value = data.stats || stats.value
    if (data.server) applyServer(data.server)
    if (Array.isArray(data.bot_status)) botStatusList.value = data.bot_status
    lastUpdated.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  } catch (e) {
    console.error('[DispatchCenter] 加载聚合数据失败:', e)
  } finally {
    if (!silent && seq === loadSeq) loading.value = false
  }
}

async function fetchServer() {
  try {
    const { data } = await dispatchApi.getServer()
    applyServer(data)
  } catch {
    /* B 未落地：保持 overview.server 或占位 */
  }
}

async function fetchDispatchBots() {
  try {
    const { data } = await dispatchApi.listBots()
    dispatchBots.value = Array.isArray(data) ? data : []
    // 清理无对应 bot 的 AFK 草稿，并按服务端刷新未编辑项
    syncAfkDrafts()
  } catch {
    dispatchBots.value = []
  }
}

function syncAfkDrafts() {
  for (const b of botCards.value) {
    if (!afkDrafts[b.bot_id]) {
      afkDrafts[b.bot_id] = {
        enabled: !!b.afk?.enabled,
        strategy: b.afk?.strategy || 'idle',
        command: b.afk?.command || '',
        interval_s: b.afk?.interval_s ?? 60,
      }
    }
    if (queuePrio[b.bot_id] == null) queuePrio[b.bot_id] = 0
  }
}

async function refreshAll() {
  await Promise.all([fetchOverview(), fetchServer(), fetchDispatchBots()])
}

// ══════════ 服务器操作 ══════════
function markServerDirty() { serverDirty.value = true }

async function saveServerConfig() {
  savingServer.value = true
  try {
    const { data } = await dispatchApi.updateServerConfig({
      failure_threshold: serverForm.failure_threshold,
      probe_interval_s: serverForm.probe_interval_s,
      probe_bot_id: serverForm.probe_bot_id || null,
    })
    serverDirty.value = false
    applyServer(data)
    ElMessage.success('服务器探活配置已保存')
  } catch (e) {
    ElMessage.error(errMsg(e, '保存探活配置失败（后端可能未就绪）'))
  } finally {
    savingServer.value = false
  }
}

async function probeNow() {
  probing.value = true
  try {
    const { data } = await dispatchApi.probeServer()
    applyServer(data)
    ElMessage.success('已触发一次探活')
  } catch (e) {
    ElMessage.error(errMsg(e, '立即探活失败（后端可能未就绪）'))
  } finally {
    probing.value = false
  }
}

// ══════════ 队列 / AFK 操作 ══════════
async function saveAfk(bot: BotCard) {
  afkSaving[bot.bot_id] = true
  try {
    const draft = afkOf(bot)
    await dispatchApi.saveAfk(bot.bot_id, {
      enabled: draft.enabled,
      strategy: draft.strategy,
      command: draft.command || '',
      interval_s: draft.interval_s,
    })
    ElMessage.success(`${bot.name} 的 AFK 策略已保存`)
    await fetchDispatchBots()
  } catch (e) {
    ElMessage.error(errMsg(e, '保存 AFK 策略失败（后端可能未就绪）'))
  } finally {
    afkSaving[bot.bot_id] = false
  }
}

async function addQueue(bot: BotCard) {
  const raw = queueSel[bot.bot_id]
  if (!raw) return
  const [taskType, taskId] = raw.split('::')
  if (!taskType || !taskId) return
  queueAdding[bot.bot_id] = true
  try {
    await dispatchApi.addQueue({
      bot_id: bot.bot_id,
      task_type: taskType,
      task_id: taskId,
      priority: queuePrio[bot.bot_id] || 0,
    })
    ElMessage.success('任务已加入队列')
    queueSel[bot.bot_id] = ''
    await fetchDispatchBots()
  } catch (e) {
    ElMessage.error(errMsg(e, '加入队列失败（后端可能未就绪）'))
  } finally {
    queueAdding[bot.bot_id] = false
  }
}

async function moveQueue(bot: BotCard, idx: number, dir: number) {
  const target = idx + dir
  if (target < 0 || target >= bot.queue.length) return
  const a = bot.queue[idx]
  const b = bot.queue[target]
  try {
    // 交换 seq（以当前显示位置为准）
    await Promise.all([
      dispatchApi.updateQueue(a.id, { seq: target }),
      dispatchApi.updateQueue(b.id, { seq: idx }),
    ])
    await fetchDispatchBots()
  } catch (e) {
    ElMessage.error(errMsg(e, '调整队列顺序失败（后端可能未就绪）'))
  }
}

async function removeQueue(bot: BotCard, q: DispatchQueueItem) {
  try {
    await dispatchApi.deleteQueue(q.id)
    ElMessage.success('已从队列移除')
    await fetchDispatchBots()
  } catch (e) {
    ElMessage.error(errMsg(e, '移除队列项失败（后端可能未就绪）'))
  }
}

// ══════════ 任务 CRUD ══════════
const CONTROL_LABELS: Record<string, string> = { start: '开始', pause: '暂停', resume: '恢复', stop: '停止' }

async function controlTask(row: TaskRow, action: MapArtControlAction) {
  try {
    await mapArtApi.controlTask(row.id, action)
    ElMessage.success(`任务已${CONTROL_LABELS[action] || action}`)
    fetchOverview(true)
  } catch (e) {
    ElMessage.error(errMsg(e, `任务${CONTROL_LABELS[action] || action}失败`))
  }
}

async function deleteTask(row: TaskRow) {
  try {
    await ElMessageBox.confirm(`确认删除任务「${row.name}」？`, '确认删除', { type: 'warning' })
  } catch {
    return
  }
  try {
    await mapArtApi.deleteTask(row.id)
    ElMessage.success('任务已删除')
    fetchOverview(true)
  } catch (e) {
    ElMessage.error(errMsg(e, '删除任务失败'))
  }
}

function openAddQueueForTask(row: TaskRow) {
  dispatchTaskType.value = row.type
  dispatchTaskId.value = row.id
  dispatchBotId.value = botCards.value[0]?.bot_id || ''
  dispatchPriority.value = 0
  dispatchDialog.value = true
}

async function confirmDispatch() {
  if (!dispatchBotId.value || !dispatchTaskId.value) return
  dispatchAdding.value = true
  try {
    await dispatchApi.addQueue({
      bot_id: dispatchBotId.value,
      task_type: dispatchTaskType.value,
      task_id: dispatchTaskId.value,
      priority: dispatchPriority.value || 0,
    })
    ElMessage.success('已派发到 Bot 队列')
    dispatchDialog.value = false
    await fetchDispatchBots()
  } catch (e) {
    ElMessage.error(errMsg(e, '派发失败（后端可能未就绪）'))
  } finally {
    dispatchAdding.value = false
  }
}

// ══════════ 展示辅助 ══════════
function taskTypeLabel(type: string): string {
  return ({ manual: '手动', map_art: '地图画', logistics: '物流', scan: '仓库扫描' } as Record<string, string>)[type] || type
}
function pauseReasonText(reason: string): string {
  return ({ PAUSED_BY_USER: '用户暂停', PAUSED_BY_MAINTENANCE: '维护暂停', PAUSED_BY_DEATH_LOOP: '死亡循环' } as Record<string, string>)[reason] || reason
}
function taskPct(t: TaskRow): number {
  if (t.progress?.percent != null) return Math.min(100, Math.max(0, t.progress.percent))
  const total = t.progress?.total || 0
  if (!total) return 0
  return Math.min(100, Math.round(((t.progress?.placed || 0) / total) * 100))
}
function taskProgressText(t: TaskRow): string {
  if (t.type === 'scan') {
    const parts: string[] = []
    if (t.items_scanned != null) parts.push(`物品 ${t.items_scanned}`)
    if (t.scanned_containers != null && t.total_containers != null) parts.push(`容器 ${t.scanned_containers}/${t.total_containers}`)
    if (t.failed_containers) parts.push(`失败 ${t.failed_containers}`)
    return parts.length ? `${parts.join(' · ')}（${taskPct(t)}%）` : `${taskPct(t)}%`
  }
  if (t.type === 'logistics') {
    const bits: string[] = []
    if (t.loop_count != null && t.loop_count > 0) bits.push(`循环 ${t.loop_count} 次`)
    if (t.current_state && t.current_state !== 'IDLE') bits.push(t.current_state)
    return bits.length ? `${taskPct(t)}%${bits.map((b) => ` · ${b}`).join('')}` : `${taskPct(t)}%`
  }
  if (t.progress?.percent != null) return `${taskPct(t)}%`
  return `${t.progress?.placed || 0} / ${t.progress?.total || 0} 方块`
}
function clampPct(v: number | null, max: number): number {
  if (v == null || !Number.isFinite(v)) return 0
  return Math.min(100, Math.max(0, Math.round((v / max) * 100)))
}
function vitalColor(v: number | null, max: number): string {
  if (v == null) return 'var(--text-muted)'
  const r = v / max
  if (r <= 0.3) return 'var(--danger)'
  if (r <= 0.6) return 'var(--warning)'
  return 'var(--success)'
}
function numOrDash(v: number | null): string {
  return v == null || !Number.isFinite(v) ? '—' : String(Math.round(v))
}
function fmtPos(pos: { x?: number; y?: number; z?: number } | null): string {
  if (!pos) return '坐标未知'
  const f = (n?: number) => (typeof n === 'number' ? Math.round(n) : '?')
  return `${f(pos.x)}, ${f(pos.y)}, ${f(pos.z)}`
}
function fmtTime(ts?: string | null): string {
  if (!ts) return '—'
  const t = Date.parse(ts)
  if (!Number.isFinite(t)) return ts
  return new Date(t).toLocaleString('zh-CN', { hour12: false })
}

// ══════════ socket / 定时器 ══════════
function onAnyChange() { fetchOverview(true) }
function onServerUpdate(s: Partial<DispatchServerStatus>) { applyServer(s) }
function onBotStatusUpdate(_p: unknown) {
  // 单 bot 状态更新 → 轻量刷新 Bot 列表
  fetchDispatchBots()
}
function onQueueUpdate() { fetchDispatchBots() }

let pollTimer: number | undefined
let tickTimer: number | undefined

onMounted(() => {
  refreshAll()
  on('server_status_update', onServerUpdate)
  on('bot_status_update', onBotStatusUpdate)
  on('dispatch_queue_update', onQueueUpdate)
  on('build_progress', onAnyChange)
  on('task_queue_update', onAnyChange)
  pollTimer = window.setInterval(() => fetchOverview(true), 30000)
  tickTimer = window.setInterval(() => { nowTick.value = Date.now() }, 1000)
})

onBeforeUnmount(() => {
  off('server_status_update', onServerUpdate)
  off('bot_status_update', onBotStatusUpdate)
  off('dispatch_queue_update', onQueueUpdate)
  off('build_progress', onAnyChange)
  off('task_queue_update', onAnyChange)
  if (pollTimer) window.clearInterval(pollTimer)
  if (tickTimer) window.clearInterval(tickTimer)
})
</script>

<style scoped>
.dispatch-center { display: flex; flex-direction: column; gap: 20px; }

/* 服务器面板 */
.server-panel :deep(.el-card__header) { padding: 12px 16px; }
.sp-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.sp-title { font-family: var(--font-display); font-size: 18px; color: var(--text-primary); }
.sp-badge { font-weight: 600; }
.sp-spacer { flex: 1; }
.sp-updated { font-size: 12px; color: var(--text-muted); }
.sp-empty { color: var(--text-muted); font-size: 13px; padding: 10px 0; }
.sp-metrics { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 12px; }
.sp-metric { background: var(--bg-hover); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: 10px 12px; display: flex; flex-direction: column; gap: 4px; }
.sp-metric-label { font-size: 12px; color: var(--text-muted); }
.sp-metric-val { font-size: 16px; font-weight: 600; color: var(--text-primary); }
.sp-metric-val.danger { color: var(--danger); }
.sp-metric-val.warn { color: var(--warning); }
.sp-metric-val.success { color: var(--success); }
.sp-config { border-top: 1px dashed var(--border-subtle); padding-top: 10px; }
.sp-form { display: flex; flex-wrap: wrap; gap: 4px 8px; align-items: center; }
.sp-form :deep(.el-form-item) { margin-bottom: 6px; }
.sp-num { width: 110px; }
.sp-select { width: 160px; }
.sp-history { margin-top: 8px; }

/* 统计 */
.stats-row { display: flex; gap: 16px; flex-wrap: wrap; }
.stat-item { flex: 1 1 150px; min-width: 160px; background: var(--bg-card); border: 1px solid var(--border-subtle); border-radius: var(--radius-lg); box-shadow: var(--shadow-sm); padding: 16px 18px; display: flex; align-items: center; gap: 14px; }
.stat-value { font-size: 26px; font-family: var(--font-display); letter-spacing: -0.8px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.stat-slash { font-size: 13px; color: var(--text-muted); }
.stat-label { font-size: 14px; color: var(--text-primary); font-weight: 600; }
.stat-sub { font-size: 12px; color: var(--text-muted); margin-top: 2px; }

.section { display: flex; flex-direction: column; gap: 12px; }
.section-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.section-title { font-family: var(--font-display); font-size: 20px; font-weight: 400; letter-spacing: -0.5px; color: var(--text-primary); margin: 0; }
.section-sub { font-size: 12px; color: var(--text-muted); }
.header-tools { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.task-tabs { margin: 0; }
.task-tabs :deep(.el-tabs__header) { margin-bottom: 0 !important; }
.task-tabs :deep(.el-tabs__nav-wrap::after) { background-color: var(--border-subtle); }
.task-tabs :deep(.el-tabs__item) { font-size: 13px; color: var(--text-muted); }
.task-tabs :deep(.el-tabs__item.is-active) { color: var(--accent); font-weight: 600; }
.task-tabs :deep(.el-tabs__active-bar) { background-color: var(--accent); }

.empty-text { color: var(--text-muted); text-align: center; padding: 24px; font-size: 14px; }
.muted { color: var(--text-muted); font-weight: 400; }
.muted-text { color: var(--text-muted); font-size: 12px; }
.mini-empty { color: var(--text-muted); font-size: 12px; padding: 6px 0; }
.mono { font-variant-numeric: tabular-nums; }

/* Bot 卡片 */
.bot-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(330px, 1fr)); gap: 16px; }
.bot-card { background: var(--bg-card); border: 1px solid var(--border-subtle); border-radius: var(--radius-lg); padding: 14px; display: flex; flex-direction: column; gap: 8px; box-shadow: var(--shadow-sm); }
.bot-head { display: flex; align-items: center; gap: 8px; }
.engine-badge { font-size: 10px; font-weight: 700; letter-spacing: 0.5px; padding: 2px 8px; border-radius: 999px; flex-shrink: 0; }
.engine-badge.mineflayer, .engine-badge.mf { background: var(--accent-soft); color: var(--accent); }
.engine-badge.mcc { background: var(--info-bg); color: var(--info); }
.bot-name { font-size: 14px; font-weight: 600; color: var(--text-primary); flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.bot-online { font-size: 11px; padding: 1px 8px; border-radius: 999px; flex-shrink: 0; }
.bot-online.on { background: var(--success-bg); color: var(--success); }
.bot-online.off { background: var(--bg-hover); color: var(--text-muted); }
.bot-tags-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.bot-pos { font-size: 11px; color: var(--text-secondary); margin-left: auto; }
.vital { display: flex; align-items: center; gap: 8px; }
.vital-label { font-size: 12px; color: var(--text-muted); width: 30px; flex-shrink: 0; }
.vital-bar { flex: 1; }
.vital-num { font-size: 12px; color: var(--text-secondary); width: 26px; text-align: right; flex-shrink: 0; }
.bot-collapse { border: none; }
.bot-collapse :deep(.el-collapse-item__header) { height: 30px; line-height: 30px; background: transparent; border-bottom: 1px solid var(--border-subtle); }
.bot-collapse :deep(.el-collapse-item__wrap) { background: transparent; border-bottom: none; }
.bot-collapse :deep(.el-collapse-item__content) { padding-bottom: 4px; }
.collapse-title { font-size: 12px; color: var(--text-secondary); font-weight: 600; }
.inv-grid { display: flex; flex-wrap: wrap; gap: 6px; }
.inv-item { display: flex; align-items: center; gap: 2px; background: var(--bg-hover); border: 1px solid var(--border-subtle); border-radius: 4px; padding: 2px 4px; }
.inv-icon { border-radius: 2px; }
.inv-count { font-size: 11px; color: var(--text-secondary); }
.afk-box { border-top: 1px dashed var(--border-subtle); padding-top: 8px; display: flex; flex-direction: column; gap: 6px; }
.afk-head { display: flex; align-items: center; justify-content: space-between; }
.afk-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.afk-strategy { width: 100px; }
.afk-interval { width: 82px; }
.afk-unit { font-size: 11px; color: var(--text-muted); }
.afk-cmd { margin-top: 2px; }
.queue-box { border-top: 1px dashed var(--border-subtle); padding-top: 8px; display: flex; flex-direction: column; gap: 4px; }
.queue-head { display: flex; align-items: center; justify-content: space-between; }
.queue-item { display: flex; align-items: center; gap: 5px; font-size: 12px; }
.q-seq { font-size: 11px; color: var(--text-muted); width: 16px; }
.q-type { font-size: 10px; font-weight: 700; padding: 1px 6px; border-radius: 999px; flex-shrink: 0; }
.q-type.map_art { background: var(--accent-soft); color: var(--accent); }
.q-type.logistics { background: var(--info-bg); color: var(--info); }
.q-type.scan { background: var(--bg-active); color: var(--text-secondary); }
.q-name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-secondary); }
.q-prio { font-size: 11px; color: var(--text-muted); }
.queue-add { display: flex; align-items: center; gap: 6px; margin-top: 4px; }
.queue-add-select { flex: 1; min-width: 0; }
.queue-add-prio { width: 78px; }

/* 任务列表徽章 */
.task-type { font-size: 11px; font-weight: 700; padding: 1px 8px; border-radius: 999px; flex-shrink: 0; }
.task-type.map_art { background: var(--accent-soft); color: #A94E2C; }
[data-theme="dark"] .task-type.map_art { color: var(--accent); }
.task-type.logistics { background: var(--info-bg); color: var(--info); }
.task-type.scan { background: rgba(138, 154, 91, 0.18); color: #55622F; }
[data-theme="dark"] .task-type.scan { color: #9CAB6B; }
.task-status { font-size: 11px; padding: 1px 8px; border-radius: 999px; flex-shrink: 0; }
.task-status.running { background: var(--accent-soft); color: var(--accent-hover); }
.task-status.pending, .task-status.draft { background: var(--warning-bg); color: var(--warning); }
.task-status.paused { background: var(--bg-active); color: var(--text-secondary); }
.task-status.completed { background: var(--success-bg); color: var(--success); }
.task-status.failed, .task-status.cancelled { background: var(--danger-bg); color: var(--danger); }
.pause-reason { margin-left: 4px; }
.bot-tags { display: flex; gap: 4px; flex-wrap: wrap; }
.bot-tags :deep(.el-tag) { background: var(--bg-hover); border-color: var(--border-default); color: var(--text-secondary); }
.task-meta { font-size: 11px; color: var(--text-muted); margin-top: 4px; }
.pager-row { display: flex; justify-content: flex-end; padding-top: 6px; }
.pager-row:empty { display: none; }

/* 响应式 */
@media (max-width: 900px) {
  .sp-metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 768px) {
  .dispatch-center { gap: 16px; }
  .stats-row { gap: 10px; }
  .stats-row .stat-item { flex: 1 1 calc(50% - 10px); min-width: 140px; padding: 14px; }
  .stat-value { font-size: 22px; }
  .bot-grid { grid-template-columns: 1fr; }
  .sp-metrics { grid-template-columns: 1fr; }
  .section-header { flex-direction: column; align-items: flex-start; }
  .header-tools { width: 100%; justify-content: space-between; }
  .task-tabs { width: 100%; }
  .sp-num, .sp-select { width: 100%; }
  .sp-form :deep(.el-form-item) { width: 100%; margin-right: 0; }
}
</style>
