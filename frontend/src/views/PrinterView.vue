<template>
  <div class="printer-view">
    <el-card shadow="never">
      <template #header>
        <div class="card-header">
          <span>打印任务（投影自动建造）</span>
          <el-tag v-if="status" :type="stateTagType" size="small">{{ status.state || 'unknown' }}</el-tag>
        </div>
      </template>

      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="把 .litematic 投影切成目标方块，由 mineflayer bot 自动放置。多台 bot 用逗号分隔实例 ID 并行分区建造。"
        style="margin-bottom: 12px"
      />

      <el-form label-width="140px" :model="form">
        <el-form-item label="Bot 实例 ID">
          <el-input v-model="form.botIds" placeholder="如 mf-001（多台并行：mf-001,mf-002）" />
        </el-form-item>
        <el-form-item label="投影文件路径">
          <el-input v-model="form.litematic_path" placeholder="后端可读的 .litematic 绝对路径，如 /opt/uploads/demo.litematic" />
        </el-form-item>
        <el-form-item label="原点 X / Y / Z">
          <div class="origin-row">
            <el-input-number v-model="form.origin.x" :controls="false" placeholder="X" />
            <el-input-number v-model="form.origin.y" :controls="false" placeholder="Y" />
            <el-input-number v-model="form.origin.z" :controls="false" placeholder="Z" />
          </div>
        </el-form-item>
        <el-form-item label="放置半径（格）">
          <el-input-number v-model="form.range" :min="1" :max="6" />
          <span class="tip">服务器交互距离约 4.5，建议 4</span>
        </el-form-item>
        <el-form-item label="每 tick 放置块数">
          <el-input-number v-model="form.blocksPerTick" :min="1" :max="64" />
        </el-form-item>
        <el-form-item label="连续建造协调器">
          <el-switch v-model="form.use_coordinator" />
          <span class="tip">开启后由后端驱动 bot 移动到覆盖锚点（要求目标附近有立足点）</span>
        </el-form-item>
        <el-form-item label="放置后校验">
          <el-switch v-model="form.verify" />
        </el-form-item>

        <el-form-item>
          <el-button type="primary" :loading="starting" @click="onStart">开始打印</el-button>
          <el-button @click="onPause">暂停</el-button>
          <el-button @click="onResume">继续</el-button>
          <el-button type="danger" plain @click="onStop">停止</el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <el-card v-if="status" shadow="never" style="margin-top: 12px">
      <template #header>
        <span>进度 · {{ primaryBotId || '（未指定）' }}</span>
      </template>
      <el-progress
        :percentage="percent"
        :status="status.state === 'completed' ? 'success' : status.failed ? 'warning' : ''"
      />
      <div class="stat-row">
        <span>已完成：{{ status.done ?? 0 }} / {{ status.total ?? 0 }}</span>
        <span>剩余：{{ status.remaining ?? 0 }}</span>
        <span>失败：{{ status.failed ?? 0 }}</span>
        <span v-if="status.ratePerSec">速率：{{ status.ratePerSec }}/s</span>
        <span v-if="status.elapsedSec != null">耗时：{{ status.elapsedSec }}s</span>
      </div>
      <el-alert
        v-if="status.missing && status.missing.length"
        type="warning"
        :closable="false"
        show-icon
        :title="'缺料：' + status.missing.map((m) => m.item + '×' + m.count).join('、')"
        style="margin-top: 8px"
      />
      <el-alert
        v-else-if="status.failed"
        type="error"
        :closable="false"
        show-icon
        :title="'有 ' + status.failed + ' 个目标失败（状态不符/不可达/无参考等），详见 bot 终端日志'"
        style="margin-top: 8px"
      />
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { printerApi, type PrinterStatus } from '@/api/printer'
import { useSocketIO } from '@/composables/useSocketIO'

const { on: sockOn, off: sockOff, connectAsync } = useSocketIO()

const form = reactive({
  botIds: '',
  litematic_path: '',
  origin: { x: 0, y: 64, z: 0 },
  range: 4,
  blocksPerTick: 8,
  use_coordinator: true,
  verify: true,
})

const status = ref<PrinterStatus | null>(null)
const starting = ref(false)
const startedBotIds = ref<string[]>([])
let timer: number | null = null

const formBotIds = computed(() => {
  const ids = form.botIds.split(',').map((s) => s.trim()).filter(Boolean)
  return ids
})
const primaryBotId = computed(() => startedBotIds.value[0] || formBotIds.value[0] || '')

const percent = computed(() => {
  const s = status.value
  if (!s || !s.total) return 0
  return Math.min(100, Math.round(((s.done || 0) / s.total) * 100))
})

const stateTagType = computed(() => {
  const st = status.value?.state
  if (st === 'completed') return 'success'
  if (st === 'running' || st === 'reconciling') return 'primary'
  if (st === 'failed') return 'danger'
  return 'info'
})

async function refresh() {
  if (!primaryBotId.value) return
  try {
    const { data } = await printerApi.getStatus(primaryBotId.value)
    status.value = data?.status || null
  } catch {
    /* 静默：可能未连接 */
  }
}

async function onStart() {
  const ids = form.botIds.split(',').map((s) => s.trim()).filter(Boolean)
  if (!ids.length) return ElMessage.warning('请填写 Bot 实例 ID')
  if (!form.litematic_path) return ElMessage.warning('请填写投影文件路径')
  starting.value = true
  try {
    const payload: any = {
      litematic_path: form.litematic_path,
      origin: form.origin,
      engine_config: {
        range: form.range,
        blocksPerTick: form.blocksPerTick,
        verify: form.verify,
        autoAdvance: false,
      },
    }
    if (ids.length === 1) payload.bot_id = ids[0]
    else payload.bot_ids = ids
    const { data } = await printerApi.start(payload)
    if (data?.success) {
      startedBotIds.value = [...ids]
      ElMessage.success('已启动打印')
    }
    else ElMessage.error('启动失败：' + (data?.error || JSON.stringify(data)))
    await refresh()
  } catch (e: any) {
    ElMessage.error('启动失败：' + (e?.response?.data?.detail || e?.message || e))
  } finally {
    starting.value = false
  }
}

async function onStop() {
  const targets = startedBotIds.value.length ? startedBotIds.value : formBotIds.value
  if (!targets.length) return ElMessage.warning('请填写 Bot 实例 ID')
  const results = await Promise.allSettled(targets.map((id) => printerApi.stop(id)))
  const fails = results.filter((r) => r.status === 'rejected').length
  if (fails) ElMessage.warning(`${fails} 台 bot 停止失败，请检查终端`)
  else { ElMessage.success('已停止'); startedBotIds.value = [] }
  await refresh()
}
async function onPause() {
  const targets = startedBotIds.value.length ? startedBotIds.value : formBotIds.value
  if (!targets.length) return ElMessage.warning('请填写 Bot 实例 ID')
  const results = await Promise.allSettled(targets.map((id) => printerApi.pause(id)))
  const fails = results.filter((r) => r.status === 'rejected').length
  if (fails) ElMessage.warning(`${fails} 台 bot 暂停失败，请检查终端`)
  else ElMessage.success('已暂停')
  await refresh()
}
async function onResume() {
  const targets = startedBotIds.value.length ? startedBotIds.value : formBotIds.value
  if (!targets.length) return ElMessage.warning('请填写 Bot 实例 ID')
  const results = await Promise.allSettled(targets.map((id) => printerApi.resume(id)))
  const fails = results.filter((r) => r.status === 'rejected').length
  if (fails) ElMessage.warning(`${fails} 台 bot 继续失败，请检查终端`)
  else ElMessage.success('已继续')
  await refresh()
}

// ── Socket.IO 实时进度（优先），轮询仅作兜底 ──
function applySocketPayload(payload: any) {
  if (!payload) return
  // 只接受当前关注的 bot 的事件（多 bot 时主 bot 为准）
  if (primaryBotId.value && payload.bot_id && payload.bot_id !== primaryBotId.value) return
  const missing = Array.isArray(payload.missing)
    ? payload.missing.map((m: any) => (typeof m === 'string' ? { item: m, count: 0 } : m))
    : []
  status.value = {
    jobId: payload.jobId,
    state: payload.state,
    total: payload.total,
    done: payload.done,
    remaining: payload.remaining,
    failed: payload.failed,
    missing,
  }
}
function onPrinterProgress(payload: any) {
  applySocketPayload(payload)
}
function onPrinterCompleted(payload: any) {
  applySocketPayload(payload)
  ElMessage.success('打印任务已完成')
}

onMounted(() => {
  // 先登记 handler 再建连（useSocketIO 支持未建连先登记、建连补挂）
  sockOn('printer_progress', onPrinterProgress)
  sockOn('printer_completed', onPrinterCompleted)
  void connectAsync?.()
  timer = window.setInterval(refresh, 3000) // 兜底轮询（socket 实时为主）
})
onUnmounted(() => {
  if (timer != null) window.clearInterval(timer)
  sockOff('printer_progress', onPrinterProgress)
  sockOff('printer_completed', onPrinterCompleted)
})
</script>

<style scoped>
.card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.origin-row {
  display: flex;
  gap: 8px;
}
.tip {
  margin-left: 10px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
.stat-row {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  margin-top: 10px;
  font-size: 13px;
  color: var(--el-text-color-regular);
}
</style>
