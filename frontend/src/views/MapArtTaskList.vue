<template>
  <div class="mapart-list-page">
    <div class="page-header">
      <h2>地图画建造任务</h2>
      <div class="header-actions">
        <el-button @click="openCmdDialog">补货指令映射</el-button>
        <el-button @click="showTemplates = true">补货仓库</el-button>
        <el-button type="primary" @click="showCreate = true">+ 新建任务</el-button>
      </div>
    </div>

    <!-- 补货指令映射（颜色—传送指令，契约 §3.3；全局入口：选任务后编辑其映射） -->
    <el-dialog v-model="cmdDialog" title="补货指令映射（颜色 → 传送指令）" width="800px" append-to-body>
      <el-form inline size="small" class="cmd-task-form">
        <el-form-item label="选择任务">
          <el-select v-model="cmdTaskId" placeholder="选择要配置的地图画任务" style="width: 320px">
            <el-option v-for="t in tasks" :key="t.task_id" :label="t.name || t.task_id" :value="t.task_id" />
          </el-select>
        </el-form-item>
      </el-form>
      <SupplyCommandEditor v-if="cmdTaskId" :key="cmdTaskId" :task-id="cmdTaskId" />
      <div v-else class="cmd-empty">请选择一个任务后再配置补货指令映射</div>
    </el-dialog>

    <!-- 补货仓库（2026-08-14 三期：全局仓库为主，模板保留为备份） -->
    <el-dialog v-model="showTemplates" title="补货仓库" width="760px">
      <el-tabs>
        <el-tab-pane label="全局仓库（材料↔潜影盒）">
          <SupplyWarehouseEditor />
        </el-tab-pane>
        <el-tab-pane label="全局补货指令（颜色→传送指令）">
          <GlobalSupplyCommandEditor />
        </el-tab-pane>
        <el-tab-pane label="模板（备份）">
          <SupplyTemplateManager />
        </el-tab-pane>
      </el-tabs>
    </el-dialog>

    <el-table :data="tasks" stripe v-loading="loading" empty-text="暂无任务">
      <el-table-column prop="task_id" label="任务ID" width="150" show-overflow-tooltip />
      <el-table-column prop="name" label="名称" />
      <el-table-column prop="status" label="状态" width="120">
        <template #default="{ row }">
          <el-tooltip v-if="row.error_message || row.pause_reason" :content="`${row.pause_reason ? `[${row.pause_reason}] ` : ''}${row.error_message || ''}`" placement="top">
            <el-tag :type="statusTag(row.status)">{{ statusLabel(row.status) }} !</el-tag>
          </el-tooltip>
          <el-tag v-else :type="statusTag(row.status)">{{ statusLabel(row.status) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="进度" width="220">
        <template #default="{ row }">
          <div class="list-progress">
            <el-progress :percentage="taskPct(row)" :stroke-width="6" :show-text="false" />
            <span class="list-progress-text">{{ row.placed_blocks ?? 0 }} / {{ row.total_blocks ?? 0 }} · {{ taskPct(row) }}%</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="建造模式" width="150">
        <template #default="{ row }">
          <!-- 列表接口老版本不带 build_mode → 显示 '-' 而不是猜成「分区独立」 -->
          <span v-if="row.build_mode">{{ buildModeLabel(row.build_mode) }}</span>
          <span v-else style="color: var(--text-muted)">-</span>
        </template>
      </el-table-column>
      <el-table-column prop="projection_name" label="投影" />
      <el-table-column label="操作" width="145" fixed="right">
        <template #default="{ row }">
          <el-button size="small" type="primary" plain @click="$router.push(`/map-art/${row.task_id}`)">详情</el-button>
          <el-button size="small" type="danger" @click="deleteTask(row.task_id)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <!-- 新建任务弹窗 -->
    <el-dialog v-model="showCreate" title="新建地图画任务" width="520px">
      <el-form :model="form" label-width="100px">
        <el-form-item label="任务名称">
          <el-input v-model="form.name" placeholder="我的地图画" />
        </el-form-item>
        <el-form-item label="投影文件">
          <el-upload :auto-upload="false" :on-change="onFileChange" :limit="1" accept=".litematic">
            <el-button>选择 .litematic 文件</el-button>
          </el-upload>
          <span v-if="uploadedPath" style="color: var(--success); font-size: 12px;">已上传: {{ uploadedPath }}</span>
        </el-form-item>
        <el-form-item label="原点 X">
          <el-input-number v-model="form.origin_x" />
        </el-form-item>
        <el-form-item label="原点 Y">
          <el-input-number v-model="form.origin_y" />
        </el-form-item>
        <el-form-item label="原点 Z">
          <el-input-number v-model="form.origin_z" />
        </el-form-item>
        <el-form-item label="朝向">
          <el-select v-model="form.rotation" style="width: 100%">
            <el-option :value="0" label="0°（北 / 原方向）" />
            <el-option :value="1" label="90°（东 / 顺时针）" />
            <el-option :value="2" label="180°（南）" />
            <el-option :value="3" label="270°（西）" />
          </el-select>
          <span style="color: var(--text-muted); font-size: 12px;">投影绕 Y 轴旋转后放置在原点</span>
        </el-form-item>
        <el-form-item label="建造模式">
          <!-- 2026-12-09：已放弃多 Bot 协作，统一使用打印机引擎，选项只保留 printer -->
          <el-select v-model="form.build_mode" style="width: 100%" disabled>
            <el-option value="printer" label="打印机（printer）—— 单 Bot 全量逐格建造" />
          </el-select>
          <span style="color: var(--text-muted); font-size: 12px;">已放弃多 Bot 协作，统一使用打印机引擎建造（单 Bot 全量推进）</span>
        </el-form-item>
        <el-form-item label="选择 Bot">
          <el-select v-model="form.bot_ids" multiple placeholder="选择参与建造的 Bot">
            <el-option
              v-for="bot in allBots"
              :key="bot.bot_id"
              :label="`${bot.name || bot.bot_id} [${botStatus(bot)}]`"
              :value="bot.bot_id"
            />
          </el-select>
          <span v-if="!allBots.length" style="color: var(--text-muted); font-size: 12px;">暂无 Mineflayer Bot，请先在 MF 管理中创建 Mineflayer 实例并绑定 Bot</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showCreate = false">取消</el-button>
        <el-button type="primary" @click="createTask" :loading="creating">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted, onUnmounted } from 'vue'
import { mapArtApi, buildModeLabel, type MapArtBuildMode, type MapArtTaskSummary } from '@/api/mapArt'
import { botApi } from '@/api/bot'
import { useBotStore } from '@/stores/bot'
import { useMccInstanceStore } from '@/stores/mccInstance'
import { useSocketIO } from '@/composables/useSocketIO'
import { ElMessage, ElMessageBox } from 'element-plus'
import { errMsg } from '@/utils/error'
import SupplyTemplateManager from '@/components/build/SupplyTemplateManager.vue'
import SupplyWarehouseEditor from '@/components/build/SupplyWarehouseEditor.vue'
import SupplyCommandEditor from '@/components/build/SupplyCommandEditor.vue'
import GlobalSupplyCommandEditor from '@/components/build/GlobalSupplyCommandEditor.vue'

const botStore = useBotStore()
const mccStore = useMccInstanceStore()
// 实时进度：列表页订阅 build_progress（按 task_id 更新对应行）+ task_queue_update，
// 并以 5s 轮询兜底（build_progress 走 build_{task_id} 房间，列表页无需占坑也可靠刷新）
const { on: sockOn, off: sockOff, connectAsync: sockConnectAsync } = useSocketIO()
const tasks = ref<MapArtTaskSummary[]>([])
const loading = ref(false)
const showCreate = ref(false)
const creating = ref(false)
const uploadedPath = ref('')
const allBots = ref<any[]>([])
const showTemplates = ref(false) // 补货仓库模板弹窗（2026-08-14 二期）
// 补货指令映射全局入口（2026-12-11）：选任务后编辑其「颜色—传送指令」
const cmdDialog = ref(false)
const cmdTaskId = ref('')

function openCmdDialog() {
  if (!tasks.value.length) {
    ElMessage.info('暂无地图画任务，请先新建任务')
    return
  }
  cmdTaskId.value = tasks.value[0].task_id
  cmdDialog.value = true
}

/** 2026-12-09：放弃多 Bot 协作，创建默认且仅可选打印机引擎 */
const DEFAULT_BUILD_MODE: MapArtBuildMode = 'printer'

const CREATE_PREFS_KEY = 'vmtools_mapart_create_prefs'
function loadCreatePrefs() {
  try {
    const raw = localStorage.getItem(CREATE_PREFS_KEY)
    if (raw) return JSON.parse(raw)
  } catch { /* ignore */ }
  return null
}

function emptyForm() {
  const prefs = loadCreatePrefs()
  return {
    name: '',
    origin_x: Number.isFinite(prefs?.origin_x) ? Number(prefs.origin_x) : 0,
    origin_y: Number.isFinite(prefs?.origin_y) ? Number(prefs.origin_y) : 64,
    origin_z: Number.isFinite(prefs?.origin_z) ? Number(prefs.origin_z) : 0,
    bot_ids: Array.isArray(prefs?.bot_ids) ? (prefs.bot_ids as string[]) : ([] as string[]),
    rotation: 0,
    build_mode: DEFAULT_BUILD_MODE as MapArtBuildMode,
  }
}

const form = ref(emptyForm())

async function loadBots() {
  try {
    // 地图画建造使用 Mineflayer Bot：只列出 Mineflayer 引擎实例绑定的 Bot
    await Promise.all([botStore.fetchBots(), mccStore.fetchInstances()])
    allBots.value = filterMineflayerBots(botStore.bots || [])
    if (!allBots.value.length) {
      const { data } = await botApi.list()
      const fallback = Array.isArray(data) ? data : (data.bots || data.items || [])
      allBots.value = filterMineflayerBots(fallback)
    }
  } catch (e) {
    console.error('加载 Bot 列表失败:', e)
  }
}

function filterMineflayerBots(bots: any[]): any[] {
  const fullBotIds = new Set(
    mccStore.instances
      .filter(i => ['mineflayer', 'rust_afk'].includes(i.bot_engine || '') && i.bot_id)
      .map(i => i.bot_id as string)
  )
  return bots.filter(b => fullBotIds.has(b.bot_id))
}

function botStatus(bot: any): string {
  // Socket.IO might update status to "online", DB has "error"/"offline"
  const s = bot.status || 'unknown'
  if (s === 'online') return '在线'
  if (s === 'offline') return '离线'
  if (s === 'error') return '错误'
  return s
}

function statusLabel(s: string): string {
  const map: Record<string, string> = {
    draft: '草稿', pending: '待启动', running: '运行中',
    paused: '已暂停', completed: '已完成', failed: '失败', cancelled: '已取消'
  }
  return map[s] || s
}

function statusTag(s: string): string {
  if (s === 'running') return 'success'
  if (s === 'completed') return ''
  if (s === 'failed' || s === 'cancelled') return 'danger'
  if (s === 'paused') return 'warning'
  return 'info'
}

/** 列表进度百分比（防除零/NaN，夹在 0–100） */
function taskPct(row: MapArtTaskSummary): number {
  const total = Number(row.total_blocks ?? 0)
  const placed = Number(row.placed_blocks ?? 0)
  if (!Number.isFinite(total) || total <= 0) return 0
  const p = (Number.isFinite(placed) ? placed : 0) / total
  return Math.min(100, Math.max(0, Math.round(p * 100)))
}

async function fetchTasks() {
  loading.value = true
  try {
    const { data } = await mapArtApi.listTasks()
    tasks.value = data.tasks || []
  } catch (e) {
    ElMessage.error('加载任务列表失败')
  } finally {
    loading.value = false
  }
}

/** 轮询兜底刷新：静默执行（不显示 loading，不打扰用户） */
async function refreshTasksSilently() {
  try {
    const { data } = await mapArtApi.listTasks()
    tasks.value = data.tasks || []
  } catch {
    /* 轮询失败静默：下一次 socket 推送/轮询会再刷新 */
  }
}

// ── 实时进度（socket 增量更新对应行 + 轮询兜底） ──
const POLL_INTERVAL_MS = 5000
let pollTimer: number | undefined
let queueTimer: number | undefined

/** build_progress：按 task_id 找到对应行，只回写进度相关字段（不动其它列） */
function onBuildProgress(data: any) {
  if (!data?.task_id) return
  const idx = tasks.value.findIndex(t => t.task_id === data.task_id)
  if (idx < 0) return
  const row = tasks.value[idx]
  const next: MapArtTaskSummary = { ...row }
  if (typeof data.placed_blocks === 'number') next.placed_blocks = data.placed_blocks
  if (typeof data.total_blocks === 'number') next.total_blocks = data.total_blocks
  if (data.status) next.status = data.status
  if (data.build_mode) next.build_mode = data.build_mode
  tasks.value.splice(idx, 1, next)
}

/** task_queue_update：队列/状态变化 → 轻量刷新列表（800ms 去抖，避免连发） */
function onQueueUpdate() {
  if (queueTimer !== undefined) return
  queueTimer = window.setTimeout(() => {
    queueTimer = undefined
    refreshTasksSilently()
  }, 800)
}

async function onFileChange(uploadFile: any) {
  const file = uploadFile.raw
  if (!file) return
  try {
    const { data } = await mapArtApi.uploadProjection(file)
    uploadedPath.value = data.file_path
    if (!form.value.name.trim()) {
      form.value.name = String(file.name || '').replace(/\.litematic$/i, '').slice(0, 64)
    }
    ElMessage.success(`投影上传成功: ${data.projection_info.total_blocks} 个方块`)
  } catch (e) {
    ElMessage.error(errMsg(e, '投影上传失败'))
  }
}

async function createTask() {
  if (!uploadedPath.value) { ElMessage.warning('请先上传 .litematic 投影文件'); return }
  // 打印机引擎至少需要 1 个 Mineflayer Bot 承接建造
  const botIds = (form.value.bot_ids || []).filter((id): id is string => !!id)
  if (!botIds.length) { ElMessage.warning('请至少选择 1 个 Mineflayer Bot'); return }
  creating.value = true
  try {
    try {
      localStorage.setItem(CREATE_PREFS_KEY, JSON.stringify({
        origin_x: form.value.origin_x,
        origin_y: form.value.origin_y,
        origin_z: form.value.origin_z,
        bot_ids: botIds,
      }))
    } catch { /* ignore */ }
    await mapArtApi.createTask({
      name: form.value.name || '未命名',
      projection_file_path: uploadedPath.value,
      origin_x: form.value.origin_x, origin_y: form.value.origin_y, origin_z: form.value.origin_z,
      bot_ids: botIds,
      rotation: form.value.rotation,
      // 统一走打印机引擎（DEFAULT_BUILD_MODE = printer）
      build_mode: form.value.build_mode || DEFAULT_BUILD_MODE,
    })
    ElMessage.success('任务创建成功！')
    showCreate.value = false
    form.value = emptyForm()
    uploadedPath.value = ''
    fetchTasks()
  } catch (e: any) {
    ElMessage.error(`创建失败：${errMsg(e, '创建任务失败')}`)
  } finally { creating.value = false }
}

async function deleteTask(taskId: string) {
  try {
    await ElMessageBox.confirm('确认删除此任务？', '确认', { type: 'warning' })
    await mapArtApi.deleteTask(taskId)
    ElMessage.success('已删除')
    fetchTasks()
  } catch { /* 取消 */ }
}

onMounted(() => {
  fetchTasks()
  loadBots()
  // 实时进度：订阅 build_progress（按 task_id 更新对应行）与 task_queue_update
  sockOn('build_progress', onBuildProgress)
  sockOn('task_queue_update', onQueueUpdate)
  void sockConnectAsync(8000)
  // 兜底轮询：socket 未连接/被踢/非管理员时列表也能刷新（5s）
  pollTimer = window.setInterval(refreshTasksSilently, POLL_INTERVAL_MS)
})

onUnmounted(() => {
  sockOff('build_progress', onBuildProgress)
  sockOff('task_queue_update', onQueueUpdate)
  if (pollTimer !== undefined) {
    window.clearInterval(pollTimer)
    pollTimer = undefined
  }
  if (queueTimer !== undefined) {
    window.clearTimeout(queueTimer)
    queueTimer = undefined
  }
})
</script>

<style scoped>
.mapart-list-page { padding: 20px; }
.page-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; }
.header-actions { display: flex; gap: 8px; }
.page-header h2 { margin: 0; font-size: 20px; }
.list-progress { display: flex; flex-direction: column; gap: 2px; }
.list-progress-text { font-size: 12px; color: var(--text-muted); }
.cmd-task-form { margin-bottom: 4px; }
.cmd-empty { color: var(--text-muted); font-size: 13px; padding: 20px 0; text-align: center; }

/* ============ 移动端适配 ============ */
@media (max-width: 768px) {
  .mapart-list-page { padding: 12px; }
  .page-header { flex-direction: column; align-items: stretch; gap: 10px; }
  .page-header .header-actions { justify-content: flex-end; }
}
</style>
