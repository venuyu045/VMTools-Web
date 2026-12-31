<template>
  <div class="iceboat-view">
    <div class="page-header">
      <div>
        <h2>AI 冰船</h2>
        <p class="subtitle">上传离线模拟器导出的 <code>plan.json</code> 方案包，驱动 Mineflayer Bot 按 MC 26.3 协议执行 MPC 闭环跑圈</p>
      </div>
      <div class="header-actions">
        <el-button @click="refreshAll">刷新</el-button>
        <el-upload
          :show-file-list="false"
          accept=".json"
          :http-request="handleUpload"
        >
          <el-button type="primary">上传方案包 (plan.json)</el-button>
        </el-upload>
      </div>
    </div>

    <div class="grid-layout">
      <!-- 左侧：方案库 + 预览 -->
      <el-card shadow="never" class="card-block">
        <template #header>
          <div class="card-title">
            <span>已上传方案 ({{ plans.length }})</span>
          </div>
        </template>
        <el-table :data="plans" stripe empty-text="暂无方案，请先在本地离线模拟器导出 plan.json 后上传" @row-click="selectPlan">
          <el-table-column prop="name" label="方案名称" min-width="170" />
          <el-table-column label="圈速" width="95">
            <template #default="{ row }">
              <span>{{ row.lapTimeSec != null ? row.lapTimeSec.toFixed(2) + 's' : '-' }}</span>
            </template>
          </el-table-column>
          <el-table-column label="碰撞" width="70">
            <template #default="{ row }">{{ row.collisions ?? '-' }}</template>
          </el-table-column>
          <el-table-column label="MPC完赛率" width="105">
            <template #default="{ row }">
              {{ row.robustness?.closedLoop ? (row.robustness.closedLoop.finishRate * 100).toFixed(0) + '%' : '-' }}
            </template>
          </el-table-column>
          <el-table-column label="大小" width="80">
            <template #default="{ row }">{{ row.sizeKB }}KB</template>
          </el-table-column>
          <el-table-column label="操作" width="130" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" @click.stop="selectPlan(row)">选中</el-button>
              <el-button link type="danger" @click.stop="handleDelete(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>

        <div v-if="previewPlan" class="preview-box">
          <div class="preview-head">
            <span>轨迹预览：{{ selectedPlan?.name }}</span>
            <span class="muted">发车门 {{ previewPlan.world?.startLine?.watchWorld?.join(', ') }} · Y={{ previewPlan.world?.worldBoatY }}</span>
          </div>
          <canvas ref="previewCanvas" width="600" height="320" class="preview-canvas"></canvas>
        </div>
      </el-card>

      <!-- 右侧：Bot 控制与实时遥测 -->
      <el-card shadow="never" class="card-block">
        <template #header>
          <div class="card-title">
            <span>Bot 闭环执行控制</span>
            <el-tag :type="statusTagType" size="small">{{ liveStatus.state || 'IDLE' }}</el-tag>
          </div>
        </template>

        <el-form label-width="110px" size="small">
          <el-form-item label="目标 Bot">
            <el-select v-model="selectedBotId" placeholder="选择在线 Mineflayer Bot" style="width: 100%">
              <el-option v-for="b in bots" :key="b.bot_id" :label="b.bot_id" :value="b.bot_id" />
            </el-select>
          </el-form-item>
          <el-form-item label="执行方案">
            <el-select v-model="selectedPlanId" placeholder="请选择方案" style="width: 100%">
              <el-option v-for="p in plans" :key="p.id" :label="`${p.name} (${p.lapTimeSec ?? '?'}s)`" :value="p.id" />
            </el-select>
          </el-form-item>
          <el-form-item label="控制模式">
            <el-radio-group v-model="startCfg.mode">
              <el-radio-button value="mpc">MPC 闭环（推荐）</el-radio-button>
              <el-radio-button value="open_loop">纯开环对比</el-radio-button>
            </el-radio-group>
          </el-form-item>
          <el-form-item label="运行圈数">
            <el-input-number v-model="startCfg.laps" :min="1" :max="99" />
          </el-form-item>
          <el-form-item label="发车门同步">
            <el-switch v-model="startCfg.wait_for_gate" active-text="等待开闸" inactive-text="直接发车" />
          </el-form-item>
          <el-form-item label="自动上船">
            <el-switch v-model="startCfg.auto_mount" />
            <span class="radius-hint">半径</span>
            <el-input-number v-model="startCfg.mount_radius" :min="1" :max="12" :step="0.5" style="width: 90px" />
          </el-form-item>
        </el-form>

        <div class="ctrl-btns">
          <el-button type="success" :disabled="!selectedBotId || !selectedPlanId" @click="handleStart">
            下发并启动
          </el-button>
          <el-button type="danger" :disabled="!selectedBotId" @click="handleStop">
            立即停止
          </el-button>
        </div>

        <el-divider />

        <div class="telemetry-grid">
          <div class="tel-item"><span>当前圈速</span><b>{{ liveStatus.current_lap_sec ?? 0 }}s</b></div>
          <div class="tel-item"><span>速度</span><b>{{ liveStatus.speed_mps ?? 0 }} m/s</b></div>
          <div class="tel-item"><span>检查点</span><b>{{ liveStatus.passed_cps ?? 0 }} / {{ liveStatus.total_cps ?? 0 }}</b></div>
          <div class="tel-item"><span>已完成圈数</span><b>{{ liveStatus.completed_laps ?? 0 }} / {{ liveStatus.target_laps ?? 0 }}</b></div>
          <div class="tel-item"><span>位置误差</span><b>{{ liveStatus.pos_err ?? 0 }} 格</b></div>
          <div class="tel-item"><span>服务端拉回</span><b>{{ liveStatus.pullback_count ?? 0 }} 次</b></div>
          <div class="tel-item"><span>名义 / MPC</span><b>{{ liveStatus.nominal_ticks ?? 0 }} / {{ liveStatus.mpc_ticks ?? 0 }}</b></div>
          <div class="tel-item"><span>脱困 tick</span><b>{{ liveStatus.recovery_ticks ?? 0 }}</b></div>
        </div>

        <div v-if="liveStatus.last_error" class="err-box">{{ liveStatus.last_error }}</div>
        <div v-if="events.length" class="events-box">
          <div v-for="(ev, idx) in events.slice().reverse()" :key="idx" class="ev-line">
            <span>{{ ev.event }}</span>
            <span class="muted">{{ JSON.stringify(ev.data) }}</span>
          </div>
        </div>
      </el-card>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { UploadRequestOptions } from 'element-plus'
import {
  deleteIceboatPlan,
  getIceboatBotStatus,
  getIceboatPlan,
  listIceboatBots,
  listIceboatPlans,
  startIceboatBot,
  stopIceboatBot,
  uploadIceboatPlan,
  type IceboatBotItem,
  type IceboatPlanSummary,
} from '@/api/iceboat'

const plans = ref<IceboatPlanSummary[]>([])
const bots = ref<IceboatBotItem[]>([])
const selectedPlanId = ref('')
const selectedBotId = ref('')
const previewPlan = ref<any>(null)
const previewCanvas = ref<HTMLCanvasElement | null>(null)
const liveStatus = ref<Record<string, any>>({})
const events = ref<any[]>([])

const startCfg = reactive({
  laps: 1,
  wait_for_gate: true,
  mode: 'mpc' as 'mpc' | 'open_loop',
  auto_mount: true,
  mount_radius: 5.0,
})

const selectedPlan = computed(() => plans.value.find((p) => p.id === selectedPlanId.value) || null)
const statusTagType = computed(() => {
  const s = liveStatus.value.state
  if (s === 'RACING') return 'success'
  if (s === 'STAGING' || s === 'WAIT_GATE' || s === 'MOUNTING') return 'warning'
  if (s === 'ERROR') return 'danger'
  return 'info'
})

async function refreshAll() {
  try {
    const [pRes, bRes] = await Promise.all([listIceboatPlans(), listIceboatBots()])
    plans.value = pRes.data.plans || []
    bots.value = bRes.data.bots || []
    if (!selectedBotId.value && bots.value.length > 0) {
      selectedBotId.value = bots.value[0].bot_id
    }
    if (!selectedPlanId.value && plans.value.length > 0) {
      await selectPlan(plans.value[0])
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '加载冰船数据失败')
  }
}

async function selectPlan(row: IceboatPlanSummary) {
  selectedPlanId.value = row.id
  try {
    const resp = await getIceboatPlan(row.id)
    previewPlan.value = resp.data.plan
    await nextTick()
    drawPreview()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '读取方案预览失败')
  }
}

function drawPreview() {
  const cvs = previewCanvas.value
  const p = previewPlan.value
  if (!cvs || !p?.trackSnapshot) return
  const ctx = cvs.getContext('2d')
  if (!ctx) return
  const snap = p.trackSnapshot
  const w = cvs.width
  const h = cvs.height
  ctx.fillStyle = '#0b1020'
  ctx.fillRect(0, 0, w, h)

  const scale = Math.min((w - 20) / snap.width, (h - 20) / snap.height)
  const ox = (w - snap.width * scale) / 2
  const oz = (h - snap.height * scale) / 2
  const surf: string = snap.surface || ''

  for (let z = 0; z < snap.height; z += 2) {
    for (let x = 0; x < snap.width; x += 2) {
      const ch = surf[z * snap.width + x]
      if (ch === '1') ctx.fillStyle = '#4c86c6'
      else if (ch === '2') ctx.fillStyle = '#00e5ff'
      else if (ch === '4') ctx.fillStyle = '#65d45e'
      else continue
      ctx.fillRect(ox + x * scale, oz + z * scale, Math.max(1.5, scale * 2), Math.max(1.5, scale * 2))
    }
  }

  const traj = p.trajectory || []
  if (traj.length > 1) {
    ctx.strokeStyle = '#fde047'
    ctx.lineWidth = 2
    ctx.beginPath()
    traj.forEach((pt: any, i: number) => {
      const px = ox + pt.x * scale
      const pz = oz + pt.z * scale
      if (i === 0) ctx.moveTo(px, pz)
      else ctx.lineTo(px, pz)
    })
    ctx.stroke()
  }
}

async function handleUpload(opt: UploadRequestOptions) {
  try {
    const resp = await uploadIceboatPlan(opt.file as File)
    ElMessage.success(`已上传方案：${resp.data.plan.name}`)
    await refreshAll()
    await selectPlan(resp.data.plan)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '上传方案失败')
  }
}

async function handleDelete(row: IceboatPlanSummary) {
  await ElMessageBox.confirm(`确认删除方案「${row.name}」？`, '删除确认', { type: 'warning' })
  await deleteIceboatPlan(row.id)
  if (selectedPlanId.value === row.id) {
    selectedPlanId.value = ''
    previewPlan.value = null
  }
  await refreshAll()
}

async function handleStart() {
  if (!selectedBotId.value || !selectedPlanId.value) return
  try {
    await startIceboatBot(selectedBotId.value, { plan_id: selectedPlanId.value, ...startCfg })
    ElMessage.success('方案已下发，Bot 开始执行')
    await pollStatus()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '启动失败')
  }
}

async function handleStop() {
  if (!selectedBotId.value) return
  try {
    await stopIceboatBot(selectedBotId.value)
    ElMessage.success('已停止')
    await pollStatus()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '停止失败')
  }
}

async function pollStatus() {
  if (!selectedBotId.value) return
  try {
    const resp = await getIceboatBotStatus(selectedBotId.value)
    liveStatus.value = resp.data.status || {}
    events.value = resp.data.events || []
  } catch { /* ignore transient */ }
}

let timer: number | undefined
onMounted(() => {
  refreshAll()
  timer = window.setInterval(pollStatus, 1500)
})
onUnmounted(() => {
  if (timer) window.clearInterval(timer)
})
</script>

<style scoped>
.iceboat-view { padding: 16px; display: flex; flex-direction: column; gap: 16px; }
.page-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.subtitle { color: var(--el-text-color-secondary); font-size: 13px; margin-top: 4px; }
.header-actions { display: flex; gap: 10px; align-items: center; }
.grid-layout { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(320px, 0.9fr); gap: 16px; }
.card-title { display: flex; align-items: center; justify-content: space-between; font-weight: 600; }
.preview-box { margin-top: 14px; }
.preview-head { display: flex; justify-content: space-between; font-size: 12px; margin-bottom: 6px; }
.muted { color: var(--el-text-color-secondary); }
.preview-canvas { width: 100%; border-radius: 8px; border: 1px solid var(--el-border-color); background: #0b1020; display: block; }
.ctrl-btns { display: flex; gap: 10px; margin-top: 8px; }
.radius-hint { margin: 0 8px; font-size: 12px; color: var(--el-text-color-secondary); }
.telemetry-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; }
.tel-item { background: var(--el-fill-color-light); border-radius: 6px; padding: 8px 10px; display: flex; flex-direction: column; font-size: 12px; }
.tel-item span { color: var(--el-text-color-secondary); font-size: 11px; }
.tel-item b { font-size: 15px; font-family: Consolas, monospace; margin-top: 2px; }
.err-box { margin-top: 10px; padding: 8px 10px; border-radius: 6px; background: rgba(245, 108, 108, 0.14); color: #f56c6c; font-size: 12px; }
.events-box { margin-top: 10px; max-height: 150px; overflow-y: auto; border: 1px solid var(--el-border-color-lighter); border-radius: 6px; padding: 6px 8px; font-size: 11px; font-family: Consolas, monospace; }
.ev-line { display: flex; gap: 8px; padding: 2px 0; border-bottom: 1px dashed var(--el-border-color-extra-light); }
@media (max-width: 1024px) {
  .grid-layout { grid-template-columns: 1fr; }
}
</style>
