<template>
  <div class="projection-build-page">
    <div class="page-header">
      <div>
        <h2 class="page-title">投影建造</h2>
        <div class="page-subtitle">Litematica 投影 3D 分层自动建造</div>
      </div>
      <el-button type="primary" @click="openCreate">+ 新建任务</el-button>
    </div>

    <el-table :data="tasks" stripe v-loading="loading" empty-text="暂无任务">
      <el-table-column label="任务" min-width="220">
        <template #default="{ row }">
          <div class="task-name">{{ row.name || '未命名任务' }}</div>
          <div class="task-meta">{{ row.task_id }}<span v-if="row.litematic_path"> · {{ row.litematic_path }}</span></div>
        </template>
      </el-table-column>

      <el-table-column label="状态" width="120">
        <template #default="{ row }">
          <el-tooltip v-if="row.error_message" :content="row.error_message" placement="top">
            <el-tag :type="statusTag(row.status)">{{ statusLabel(row.status) }} !</el-tag>
          </el-tooltip>
          <el-tag v-else :type="statusTag(row.status)">{{ statusLabel(row.status) }}</el-tag>
        </template>
      </el-table-column>

      <el-table-column label="进度" width="290">
        <template #default="{ row }">
          <div class="progress-cell">
            <el-progress :percentage="taskPct(row)" :stroke-width="6" :show-text="false" :status="progressStatus(row)" />
            <span class="progress-text">
              {{ row.placed_blocks ?? 0 }} / {{ row.verified_blocks ?? 0 }} / {{ row.total_blocks ?? 0 }}
            </span>
            <span class="progress-sub">已放置 / 已校验 / 总数 · 失败 {{ row.failed_blocks ?? 0 }} · 跳过 {{ row.skipped_blocks ?? 0 }}</span>
          </div>
        </template>
      </el-table-column>

      <el-table-column label="尺寸" width="130">
        <template #default="{ row }">
          {{ row.size_x ?? 0 }} × {{ row.size_y ?? 0 }} × {{ row.size_z ?? 0 }}
        </template>
      </el-table-column>

      <el-table-column label="Bot" width="120">
        <template #default="{ row }">{{ row.bot_id || '-' }}</template>
      </el-table-column>

      <el-table-column label="操作" width="330" fixed="right">
        <template #default="{ row }">
          <el-button size="small" type="primary" plain :disabled="!canStart(row)" @click="onStart(row)">开始</el-button>
          <el-button size="small" :disabled="row.status !== 'running'" @click="onPause(row)">暂停</el-button>
          <el-button size="small" :disabled="row.status !== 'paused'" @click="onResume(row)">继续</el-button>
          <el-button size="small" :disabled="!canStop(row)" @click="onStop(row)">停止</el-button>
          <el-button size="small" type="danger" plain @click="onDelete(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <!-- 新建任务弹窗 -->
    <el-dialog v-model="showCreate" title="新建投影建造任务" width="560px" append-to-body>
      <el-form :model="form" label-width="120px">
        <el-form-item label="任务名称" required>
          <el-input v-model="form.name" maxlength="128" placeholder="如 3×3×3 空心壳" />
        </el-form-item>
        <el-form-item label=".litematic 路径" required>
          <el-input v-model="form.litematic_path" placeholder="后端可读的 .litematic 绝对路径" />
        </el-form-item>
        <el-form-item label="原点 X / Y / Z">
          <div class="origin-row">
            <el-input-number v-model="form.origin_x" :controls="false" placeholder="X" />
            <el-input-number v-model="form.origin_y" :controls="false" placeholder="Y" />
            <el-input-number v-model="form.origin_z" :controls="false" placeholder="Z" />
          </div>
        </el-form-item>
        <el-form-item label="bot_id" required>
          <el-input v-model="form.bot_id" placeholder="Mineflayer Bot 实例 ID（必填，启动需要）" />
        </el-form-item>
        <el-form-item label="range">
          <el-input-number v-model="form.range" :min="1" :max="6" />
          <span class="tip">放置半径（格），默认 4</span>
        </el-form-item>
        <el-form-item label="blocksPerTick">
          <el-input-number v-model="form.blocksPerTick" :min="1" :max="64" />
        </el-form-item>
        <el-form-item label="允许脚手架">
          <el-switch v-model="form.allow_scaffold" />
          <span class="tip">默认关闭；开启后对无立足点层自动搭脚手架</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showCreate = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="createTask">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  projectionBuildApi,
  normalizeProjectionBuildTaskList,
  type ProjectionBuildCreatePayload,
  type ProjectionBuildTask,
} from '@/api/projectionBuild'
import { errMsg } from '@/utils/error'

const POLL_INTERVAL_MS = 5000

const tasks = ref<ProjectionBuildTask[]>([])
const loading = ref(false)
const showCreate = ref(false)
const creating = ref(false)

interface CreateForm {
  name: string
  litematic_path: string
  origin_x: number
  origin_y: number
  origin_z: number
  bot_id: string
  range: number
  blocksPerTick: number
  allow_scaffold: boolean
}

function emptyForm(): CreateForm {
  return {
    name: '',
    litematic_path: '',
    origin_x: 0,
    origin_y: 64,
    origin_z: 0,
    bot_id: '',
    range: 4,
    blocksPerTick: 8,
    allow_scaffold: false,
  }
}

const form = reactive<CreateForm>(emptyForm())

function openCreate() {
  Object.assign(form, emptyForm())
  showCreate.value = true
}

function statusLabel(s?: string): string {
  const map: Record<string, string> = {
    draft: '草稿',
    pending: '待启动',
    running: '运行中',
    paused: '已暂停',
    completed: '已完成',
    failed: '失败',
    stopped: '已停止',
    cancelled: '已取消',
  }
  return map[s || ''] || s || '-'
}

type TagType = 'primary' | 'success' | 'info' | 'warning' | 'danger'

function statusTag(s?: string): TagType {
  if (s === 'running') return 'success'
  if (s === 'completed') return 'primary'
  if (s === 'failed' || s === 'cancelled') return 'danger'
  if (s === 'paused') return 'warning'
  return 'info'
}

/** 进度百分比（防除零/NaN，夹在 0–100） */
function taskPct(row: ProjectionBuildTask): number {
  const total = Number(row.total_blocks ?? 0)
  const placed = Number(row.placed_blocks ?? 0)
  if (!Number.isFinite(total) || total <= 0) return 0
  return Math.min(100, Math.max(0, Math.round((placed / total) * 100)))
}

function progressStatus(row: ProjectionBuildTask): '' | 'success' | 'warning' | 'exception' {
  if (row.status === 'completed') return 'success'
  if (row.status === 'failed') return 'exception'
  if ((row.failed_blocks ?? 0) > 0) return 'warning'
  return ''
}

function canStart(row: ProjectionBuildTask): boolean {
  return !!row.bot_id && row.status !== 'running' && row.status !== 'paused'
}

function canStop(row: ProjectionBuildTask): boolean {
  return row.status === 'running' || row.status === 'paused'
}

async function fetchTasks() {
  loading.value = true
  try {
    const { data } = await projectionBuildApi.listProjectionBuildTasks()
    tasks.value = normalizeProjectionBuildTaskList(data)
  } catch (e) {
    ElMessage.error('加载投影建造任务失败：' + errMsg(e))
  } finally {
    loading.value = false
  }
}

/** 5s 轮询：静默刷新（不显示 loading、不弹错） */
async function refreshTasksSilently() {
  try {
    const { data } = await projectionBuildApi.listProjectionBuildTasks()
    tasks.value = normalizeProjectionBuildTaskList(data)
  } catch {
    /* 轮询失败静默：下一轮再试 */
  }
}

type ActionKind = 'start' | 'pause' | 'resume' | 'stop'
const ACTION_LABEL: Record<ActionKind, string> = {
  start: '开始',
  pause: '暂停',
  resume: '继续',
  stop: '停止',
}

async function runAction(row: ProjectionBuildTask, kind: ActionKind) {
  const label = ACTION_LABEL[kind]
  try {
    let res
    if (kind === 'start') res = await projectionBuildApi.start(row.task_id, row.bot_id || undefined)
    else if (kind === 'pause') res = await projectionBuildApi.pause(row.task_id)
    else if (kind === 'resume') res = await projectionBuildApi.resume(row.task_id)
    else res = await projectionBuildApi.stop(row.task_id)
    const data = res.data
    if (data && data.success === false) {
      ElMessage.error(`${label}失败：${data.message || data.detail || '后端未说明原因'}`)
    } else {
      ElMessage.success(`${label}成功`)
    }
    await refreshTasksSilently()
  } catch (e) {
    ElMessage.error(`${label}失败：` + errMsg(e))
  }
}

function onStart(row: ProjectionBuildTask) {
  void runAction(row, 'start')
}
function onPause(row: ProjectionBuildTask) {
  void runAction(row, 'pause')
}
function onResume(row: ProjectionBuildTask) {
  void runAction(row, 'resume')
}
function onStop(row: ProjectionBuildTask) {
  void runAction(row, 'stop')
}

async function onDelete(row: ProjectionBuildTask) {
  try {
    await ElMessageBox.confirm(`确认删除任务「${row.name || row.task_id}」？`, '确认删除', { type: 'warning' })
  } catch {
    return
  }
  try {
    await projectionBuildApi.delete(row.task_id)
    ElMessage.success('已删除')
    await refreshTasksSilently()
  } catch (e) {
    ElMessage.error('删除失败：' + errMsg(e))
  }
}

async function createTask() {
  const name = form.name.trim()
  const litematicPath = form.litematic_path.trim()
  if (!name) {
    ElMessage.warning('请填写任务名称')
    return
  }
  if (!litematicPath) {
    ElMessage.warning('请填写 .litematic 路径')
    return
  }
  if (!form.bot_id.trim()) {
    ElMessage.warning('请填写 bot_id（启动任务需要）')
    return
  }
  creating.value = true
  try {
    const payload: ProjectionBuildCreatePayload = {
      name,
      litematic_path: litematicPath,
      origin: { x: form.origin_x, y: form.origin_y, z: form.origin_z },
      config: {
        range: form.range,
        blocksPerTick: form.blocksPerTick,
        allow_scaffold: form.allow_scaffold,
        stair_facing_mode: 'stand',
        verify: true,
      },
    }
    payload.bot_id = form.bot_id.trim()
    await projectionBuildApi.createProjectionBuildTask(payload)
    ElMessage.success('任务创建成功')
    showCreate.value = false
    Object.assign(form, emptyForm())
    await fetchTasks()
  } catch (e) {
    ElMessage.error('创建失败：' + errMsg(e))
  } finally {
    creating.value = false
  }
}

let pollTimer: number | undefined

onMounted(() => {
  void fetchTasks()
  pollTimer = window.setInterval(refreshTasksSilently, POLL_INTERVAL_MS)
})

onUnmounted(() => {
  if (pollTimer !== undefined) {
    window.clearInterval(pollTimer)
    pollTimer = undefined
  }
})
</script>

<style scoped>
.projection-build-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.page-title {
  margin: 0;
  font-size: 22px;
  font-weight: 400;
  font-family: var(--font-display);
  letter-spacing: -0.5px;
  color: var(--text-primary);
}
.page-subtitle {
  margin-top: 4px;
  font-size: 12px;
  color: var(--text-muted);
}
.task-name {
  font-weight: 600;
}
.task-meta {
  font-size: 12px;
  color: var(--text-muted);
  word-break: break-all;
}
.progress-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.progress-text {
  font-size: 12px;
}
.progress-sub {
  font-size: 12px;
  color: var(--text-muted);
}
.origin-row {
  display: flex;
  gap: 8px;
}
.origin-row :deep(.el-input-number) {
  flex: 1 1 0;
  width: auto;
  min-width: 0;
}
.tip {
  margin-left: 10px;
  color: var(--text-secondary);
  font-size: 12px;
}

@media (max-width: 768px) {
  .page-header {
    flex-direction: column;
    align-items: stretch;
    gap: 10px;
  }
  .page-title {
    font-size: 20px;
  }
  .origin-row {
    flex-wrap: wrap;
  }
  .origin-row :deep(.el-input-number) {
    flex: 1 1 90px;
  }
  .tip {
    display: block;
    margin-left: 0;
    margin-top: 4px;
  }
}
</style>
