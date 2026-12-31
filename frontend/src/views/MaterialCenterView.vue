<template>
  <div class="mc-page">
    <div class="mc-header">
      <div>
        <h1 class="mc-title">综合物资中心</h1>
        <p class="mc-desc">统一管理物流点与机器档案、低库存运输规则、实时台账预留与盘点对账（不含自动合成）。</p>
      </div>
      <div class="mc-actions">
        <el-button @click="refreshAll" :loading="loading">刷新</el-button>
        <el-button type="danger" plain @click="handleEmergencyStop">急停全部运输</el-button>
      </div>
    </div>

    <el-tabs v-model="activeTab" class="mc-tabs">
      <!-- Tab 1：总览 -->
      <el-tab-pane label="总览" name="overview">
        <div class="kpi-grid">
          <div class="kpi-card"><span class="kpi-label">物流点总数</span><strong class="kpi-value">{{ overview.points_count }}</strong></div>
          <div class="kpi-card"><span class="kpi-label">机器 / 运行中</span><strong class="kpi-value">{{ overview.machines_count }} / {{ overview.running_machines }}</strong></div>
          <div class="kpi-card"><span class="kpi-label">活跃运输任务</span><strong class="kpi-value">{{ overview.active_jobs }}</strong></div>
          <div class="kpi-card"><span class="kpi-label">启用低库存规则</span><strong class="kpi-value">{{ overview.active_rules }}</strong></div>
          <div class="kpi-card"><span class="kpi-label">待核盘点差异</span><strong class="kpi-value" :class="{ warn: overview.discrepancy_count > 0 }">{{ overview.discrepancy_count }}</strong></div>
        </div>

        <div class="panel">
          <div class="panel-head">Bot 当前动作状态</div>
          <el-table :data="overview.bot_states" size="small" border empty-text="暂无活跃物资中心 Bot 动作">
            <el-table-column prop="bot_id" label="Bot ID" min-width="140" />
            <el-table-column prop="status_text" label="当前状态" min-width="120" />
            <el-table-column prop="point_name" label="关联点位" min-width="140" />
            <el-table-column prop="job_id" label="任务 ID" min-width="120" />
            <el-table-column label="更新时间" min-width="160">
              <template #default="{ row }">{{ fmtTime(row.updated_at) }}</template>
            </el-table-column>
          </el-table>
        </div>
      </el-tab-pane>

      <!-- Tab 2：物流点与机器 -->
      <el-tab-pane label="物流点与机器" name="points">
        <div class="toolbar">
          <el-select v-model="pointFilter" clearable placeholder="全部类型" style="width: 140px" @change="loadPoints">
            <el-option label="仓库" value="warehouse" />
            <el-option label="机器" value="machine" />
            <el-option label="其他" value="other" />
          </el-select>
          <el-button type="primary" @click="openPointDialog()">新增点位 / 机器</el-button>
          <el-button @click="syncWarehouseVisible = true">从现有仓库同步</el-button>
        </div>

        <div class="panel">
          <el-table :data="points" size="small" border empty-text="暂无物流点，可新增或从现有仓库同步">
            <el-table-column prop="name" label="名称" min-width="130" />
            <el-table-column label="类型" width="80">
              <template #default="{ row }">{{ pointTypeLabel(row.point_type) }}</template>
            </el-table-column>
            <el-table-column prop="dimension" label="维度" min-width="130" />
            <el-table-column label="坐标 / 传送" min-width="160">
              <template #default="{ row }">
                <div>{{ row.x }}, {{ row.y }}, {{ row.z }}</div>
                <div v-if="row.teleport_cmd" class="muted mono">{{ row.teleport_cmd }}</div>
              </template>
            </el-table-column>
            <el-table-column label="机器状态" width="100">
              <template #default="{ row }">
                <span v-if="row.point_type === 'machine'">{{ machineStatusLabel(row.machine_status) }}</span>
                <span v-else class="muted">-</span>
              </template>
            </el-table-column>
            <el-table-column label="绑定箱数" width="84">
              <template #default="{ row }">{{ row.containers?.length || 0 }}</template>
            </el-table-column>
            <el-table-column label="操作" min-width="300" fixed="right">
              <template #default="{ row }">
                <el-button size="small" link @click="openPointDialog(row)">编辑</el-button>
                <el-button size="small" link @click="openContainerDialog(row)">箱子({{ row.containers?.length || 0 }})</el-button>
                <template v-if="row.point_type === 'machine'">
                  <el-button size="small" link @click="handleCheckLamp(row)">查灯</el-button>
                  <el-button size="small" link @click="handleToggleMachine(row, 'toggle')">拉开关</el-button>
                  <el-button size="small" link @click="handleToggleAfk(row)">{{ row.keep_loaded ? '取消挂机' : '挂假人' }}</el-button>
                </template>
                <el-button size="small" link type="danger" @click="handleDeletePoint(row)">删除</el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </el-tab-pane>

      <!-- Tab 3：运输任务与规则 -->
      <el-tab-pane label="运输任务与规则" name="transport">
        <div class="toolbar">
          <el-button type="primary" @click="openRuleDialog()">新增低库存规则</el-button>
          <el-button @click="handleEvaluateRules(true)">试运行评估 (dry-run)</el-button>
          <el-button type="warning" plain @click="handleEvaluateRules(false)">执行规则触发</el-button>
          <el-button @click="openJobDialog">手动新建运输任务</el-button>
        </div>

        <div class="panel">
          <div class="panel-head">低库存触发规则（数量少于阈值触发，带迟滞/冷却/每小时限额）</div>
          <el-table :data="rules" size="small" border empty-text="暂无规则">
            <el-table-column prop="name" label="规则名" min-width="130" />
            <el-table-column label="流向" min-width="170">
              <template #default="{ row }">{{ pointName(row.source_point_id) }} → {{ pointName(row.target_point_id) }}</template>
            </el-table-column>
            <el-table-column prop="item_id" label="物品 ID" min-width="140" />
            <el-table-column label="阈值 / 单次" width="110">
              <template #default="{ row }">&lt; {{ row.threshold }} / {{ row.transfer_count }}</template>
            </el-table-column>
            <el-table-column label="防抖/限额" width="130">
              <template #default="{ row }">迟滞 {{ row.hysteresis_buffer }} · {{ row.cooldown_s }}s · {{ row.max_per_hour }}/h</template>
            </el-table-column>
            <el-table-column label="启用" width="68">
              <template #default="{ row }">{{ row.enabled ? '开' : '关' }}</template>
            </el-table-column>
            <el-table-column label="操作" width="120">
              <template #default="{ row }">
                <el-button size="small" link @click="toggleRuleEnabled(row)">{{ row.enabled ? '停用' : '启用' }}</el-button>
                <el-button size="small" link type="danger" @click="handleDeleteRule(row)">删除</el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <div class="panel mt-12">
          <div class="panel-head">运输任务列表</div>
          <el-table :data="jobs" size="small" border empty-text="暂无运输任务">
            <el-table-column prop="id" label="任务 ID" min-width="110" />
            <el-table-column label="流向" min-width="170">
              <template #default="{ row }">{{ pointName(row.source_point_id) }} → {{ pointName(row.target_point_id) }}</template>
            </el-table-column>
            <el-table-column prop="item_id" label="物品" min-width="140" />
            <el-table-column prop="count" label="数量" width="76" />
            <el-table-column prop="bot_id" label="Bot" min-width="100" />
            <el-table-column prop="status_text" label="状态文本" min-width="100" />
            <el-table-column prop="status" label="状态码" width="100" />
            <el-table-column label="操作" width="84">
              <template #default="{ row }">
                <el-button
                  v-if="['queued', 'moving_pickup', 'picking_up', 'moving_dropoff', 'dropping_off'].includes(row.status)"
                  size="small" link type="danger" @click="handleCancelJob(row)"
                >取消</el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </el-tab-pane>

      <!-- Tab 4：库存台账与对账 -->
      <el-tab-pane label="库存台账与对账" name="ledger">
        <div class="toolbar">
          <el-button type="primary" @click="handleReconcile">执行扫描快照对账</el-button>
          <el-button @click="loadLedger">刷新台账</el-button>
        </div>

        <div class="panel">
          <div class="panel-head">实时可用量汇总（可用量 = 基准 + 已完成净入账 − 预留 − 在途）</div>
          <el-table :data="ledgerSummary" size="small" border empty-text="暂无库存汇总">
            <el-table-column prop="point_name" label="物流点" min-width="130" />
            <el-table-column prop="item_id" label="物品 ID" min-width="150" />
            <el-table-column prop="base_count" label="扫描基准" width="90" />
            <el-table-column prop="delta_done" label="已完成净变" width="100" />
            <el-table-column prop="reserved" label="预留" width="76" />
            <el-table-column prop="in_transit" label="在途" width="76" />
            <el-table-column prop="available" label="可用量" width="88" />
          </el-table>
        </div>

        <div v-if="discrepancies.length > 0" class="panel mt-12">
          <div class="panel-head warn-text">盘点差异（{{ discrepancies.length }}）</div>
          <el-table :data="discrepancies" size="small" border>
            <el-table-column prop="point_name" label="物流点" min-width="130" />
            <el-table-column prop="item_id" label="物品 ID" min-width="150" />
            <el-table-column prop="expected" label="台账预期" width="96" />
            <el-table-column prop="scanned" label="扫描实测" width="96" />
            <el-table-column prop="diff" label="差异" width="86" />
          </el-table>
        </div>

        <div class="panel mt-12">
          <div class="panel-head">最近库存流水（{{ movements.length }}）</div>
          <el-table :data="movements" size="small" border empty-text="暂无库存流水">
            <el-table-column prop="item_id" label="物品 ID" min-width="150" />
            <el-table-column prop="count" label="数量" width="76" />
            <el-table-column prop="status" label="状态" width="94" />
            <el-table-column prop="bot_id" label="Bot" min-width="100" />
            <el-table-column prop="note" label="备注" min-width="160" show-overflow-tooltip />
            <el-table-column label="时间" min-width="150">
              <template #default="{ row }">{{ fmtTime(row.updated_at || row.created_at) }}</template>
            </el-table-column>
          </el-table>
        </div>
      </el-tab-pane>
    </el-tabs>

    <!-- 新增/编辑点位或机器 -->
    <el-dialog v-model="pointDialogVisible" :title="editingPointId ? '编辑点位 / 机器' : '新增点位 / 机器'" width="560px">
      <el-form label-width="96px">
        <el-form-item label="名称"><el-input v-model="pointForm.name" placeholder="如：主仓库 / 刷石机" /></el-form-item>
        <el-form-item label="类型">
          <el-select v-model="pointForm.point_type" style="width: 100%">
            <el-option label="仓库" value="warehouse" />
            <el-option label="机器" value="machine" />
            <el-option label="其他" value="other" />
          </el-select>
        </el-form-item>
        <el-form-item label="维度"><el-input v-model="pointForm.dimension" placeholder="minecraft:overworld" /></el-form-item>
        <el-form-item label="主坐标 XYZ">
          <div class="xyz-row">
            <el-input-number v-model="pointForm.x" :controls="false" placeholder="X" />
            <el-input-number v-model="pointForm.y" :controls="false" placeholder="Y" />
            <el-input-number v-model="pointForm.z" :controls="false" placeholder="Z" />
          </div>
        </el-form-item>
        <el-form-item label="传送指令"><el-input v-model="pointForm.teleport_cmd" placeholder="如 /ehomes main" /></el-form-item>
        <template v-if="pointForm.point_type === 'machine'">
          <el-form-item label="拉杆坐标">
            <div class="xyz-row">
              <el-input-number v-model="pointForm.switch_x" :controls="false" placeholder="X" />
              <el-input-number v-model="pointForm.switch_y" :controls="false" placeholder="Y" />
              <el-input-number v-model="pointForm.switch_z" :controls="false" placeholder="Z" />
            </div>
          </el-form-item>
          <el-form-item label="红石灯坐标">
            <div class="xyz-row">
              <el-input-number v-model="pointForm.lamp_x" :controls="false" placeholder="X" />
              <el-input-number v-model="pointForm.lamp_y" :controls="false" placeholder="Y" />
              <el-input-number v-model="pointForm.lamp_z" :controls="false" placeholder="Z" />
            </div>
          </el-form-item>
          <el-form-item label="TPA 挂假人"><el-switch v-model="pointForm.keep_loaded" /></el-form-item>
          <el-form-item label="挂机 Bot ID"><el-input v-model="pointForm.afk_bot_id" placeholder="留空自动挑空闲 Bot" /></el-form-item>
        </template>
        <el-form-item label="备注"><el-input v-model="pointForm.note" type="textarea" :rows="2" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="pointDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="savePoint">保存</el-button>
      </template>
    </el-dialog>

    <!-- 同步现有仓库 -->
    <el-dialog v-model="syncWarehouseVisible" title="从现有仓库同步物流点" width="420px">
      <el-select v-model="selectedWarehouseId" filterable placeholder="选择仓库" style="width: 100%">
        <el-option v-for="w in existingWarehouses" :key="w.warehouse_id" :label="w.name" :value="w.warehouse_id" />
      </el-select>
      <template #footer>
        <el-button @click="syncWarehouseVisible = false">取消</el-button>
        <el-button type="primary" @click="handleSyncWarehouse">同步</el-button>
      </template>
    </el-dialog>

    <!-- 箱子管理弹窗 -->
    <el-dialog v-model="containerDialogVisible" :title="`箱子管理 - ${currentPoint?.name || ''}`" width="560px">
      <div class="xyz-row mb-8">
        <el-select v-model="containerForm.role" style="width: 110px">
          <el-option label="取货箱" value="pickup" />
          <el-option label="卸货箱" value="dropoff" />
          <el-option label="输入箱" value="input" />
          <el-option label="输出箱" value="output" />
        </el-select>
        <el-input-number v-model="containerForm.x" :controls="false" placeholder="X" />
        <el-input-number v-model="containerForm.y" :controls="false" placeholder="Y" />
        <el-input-number v-model="containerForm.z" :controls="false" placeholder="Z" />
        <el-button type="primary" @click="handleAddContainer">添加</el-button>
      </div>
      <el-input v-model="containerForm.itemFilterText" placeholder="过滤物品 ID（逗号分隔，留空=全部）" class="mb-8" />
      <el-table :data="currentPoint?.containers || []" size="small" border>
        <el-table-column prop="role" label="角色" width="84" />
        <el-table-column label="坐标" width="130">
          <template #default="{ row }">{{ row.x }}, {{ row.y }}, {{ row.z }}</template>
        </el-table-column>
        <el-table-column label="过滤物品" min-width="140">
          <template #default="{ row }">{{ (row.item_filter || []).join(', ') || '全部' }}</template>
        </el-table-column>
        <el-table-column label="操作" width="70">
          <template #default="{ row }">
            <el-button size="small" type="danger" link @click="handleDeleteContainer(row.id)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>

    <!-- 新建规则弹窗 -->
    <el-dialog v-model="ruleDialogVisible" title="新增低库存触发规则" width="520px">
      <el-form label-width="100px">
        <el-form-item label="规则名称"><el-input v-model="ruleForm.name" /></el-form-item>
        <el-form-item label="来源点">
          <el-select v-model="ruleForm.source_point_id" style="width: 100%">
            <el-option v-for="p in points" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="目标点">
          <el-select v-model="ruleForm.target_point_id" style="width: 100%">
            <el-option v-for="p in points" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="物品 ID"><el-input v-model="ruleForm.item_id" placeholder="minecraft:cobblestone" /></el-form-item>
        <el-form-item label="触发阈值">&lt; <el-input-number v-model="ruleForm.threshold" :min="1" /></el-form-item>
        <el-form-item label="单次运输量"><el-input-number v-model="ruleForm.transfer_count" :min="1" /></el-form-item>
        <el-form-item label="迟滞缓冲"><el-input-number v-model="ruleForm.hysteresis_buffer" :min="0" /></el-form-item>
        <el-form-item label="冷却(秒)"><el-input-number v-model="ruleForm.cooldown_s" :min="0" /></el-form-item>
        <el-form-item label="每小时上限"><el-input-number v-model="ruleForm.max_per_hour" :min="1" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="ruleDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="saveRule">创建</el-button>
      </template>
    </el-dialog>

    <!-- 手动运输任务 -->
    <el-dialog v-model="jobDialogVisible" title="手动新建运输任务" width="460px">
      <el-form label-width="90px">
        <el-form-item label="来源点">
          <el-select v-model="jobForm.source_point_id" style="width: 100%">
            <el-option v-for="p in points" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="目标点">
          <el-select v-model="jobForm.target_point_id" style="width: 100%">
            <el-option v-for="p in points" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="物品 ID"><el-input v-model="jobForm.item_id" /></el-form-item>
        <el-form-item label="数量"><el-input-number v-model="jobForm.count" :min="1" /></el-form-item>
        <el-form-item label="指定 Bot"><el-input v-model="jobForm.bot_id" placeholder="留空自动分配" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="jobDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="saveJob">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  materialCenterApi,
  type ContainerRole,
  type MaterialCenterOverview,
  type MaterialJob,
  type MaterialPoint,
  type MaterialPointPayload,
  type MaterialRule,
  type ReconcileDiscrepancy,
  type StockMovement,
  type StockSummaryRow,
} from '@/api/materialCenter'
import { warehouseApi } from '@/api/warehouse'
import { errMsg } from '@/utils/error'

const activeTab = ref('overview')
const loading = ref(false)
const pointFilter = ref('')

const overview = reactive<MaterialCenterOverview>({
  points_count: 0,
  machines_count: 0,
  running_machines: 0,
  active_jobs: 0,
  active_rules: 0,
  discrepancy_count: 0,
  bot_states: [],
})

const points = ref<MaterialPoint[]>([])
const rules = ref<MaterialRule[]>([])
const jobs = ref<MaterialJob[]>([])
const movements = ref<StockMovement[]>([])
const ledgerSummary = ref<StockSummaryRow[]>([])
const discrepancies = ref<ReconcileDiscrepancy[]>([])
const existingWarehouses = ref<Array<{ warehouse_id: string; name: string }>>([])

const pointDialogVisible = ref(false)
const editingPointId = ref('')
const pointForm = reactive<MaterialPointPayload>({
  name: '',
  point_type: 'warehouse',
  dimension: 'minecraft:overworld',
  x: 0,
  y: 64,
  z: 0,
  teleport_cmd: '',
  switch_x: null,
  switch_y: null,
  switch_z: null,
  lamp_x: null,
  lamp_y: null,
  lamp_z: null,
  keep_loaded: false,
  afk_bot_id: '',
  note: '',
})

const syncWarehouseVisible = ref(false)
const selectedWarehouseId = ref('')

const containerDialogVisible = ref(false)
const currentPoint = ref<MaterialPoint | null>(null)
const containerForm = reactive({ role: 'pickup' as ContainerRole, x: 0, y: 64, z: 0, itemFilterText: '' })

const ruleDialogVisible = ref(false)
const ruleForm = reactive({
  name: '',
  enabled: true,
  source_point_id: '',
  target_point_id: '',
  item_id: 'minecraft:cobblestone',
  threshold: 64,
  transfer_count: 64,
  hysteresis_buffer: 16,
  cooldown_s: 60,
  max_per_hour: 10,
  priority: 0,
})

const jobDialogVisible = ref(false)
const jobForm = reactive({ source_point_id: '', target_point_id: '', item_id: 'minecraft:cobblestone', count: 64, bot_id: '' })

function pointTypeLabel(t: string): string {
  return ({ warehouse: '仓库', machine: '机器', other: '其他' } as Record<string, string>)[t] || t
}

function machineStatusLabel(s: string): string {
  return ({ off: '关机', running: '运行中', low_input: '缺料', full_output: '堵料', error: '异常' } as Record<string, string>)[s] || s
}

function pointName(id: string): string {
  return points.value.find(p => p.id === id)?.name || id
}

function fmtTime(v?: string | null): string {
  if (!v) return '-'
  const d = new Date(v)
  return Number.isNaN(d.getTime()) ? v : d.toLocaleString()
}

async function loadOverview() {
  const res = await materialCenterApi.getOverview()
  Object.assign(overview, res.data)
}

async function loadPoints() {
  const res = await materialCenterApi.listPoints(pointFilter.value || undefined)
  points.value = res.data.items || []
  if (currentPoint.value) {
    currentPoint.value = points.value.find(p => p.id === currentPoint.value?.id) || null
  }
}

async function loadTransport() {
  const [rRes, jRes] = await Promise.all([materialCenterApi.listRules(), materialCenterApi.listJobs({ limit: 100 })])
  rules.value = rRes.data.items || []
  jobs.value = jRes.data.items || []
}

async function loadLedger() {
  const res = await materialCenterApi.getLedger({ limit: 100 })
  movements.value = res.data.items || []
  ledgerSummary.value = res.data.summary || []
}

async function refreshAll() {
  loading.value = true
  try {
    await Promise.all([loadOverview(), loadPoints(), loadTransport(), loadLedger()])
    try {
      const wRes = await warehouseApi.list()
      existingWarehouses.value = Array.isArray(wRes.data) ? wRes.data : (wRes.data?.items || [])
    } catch { /* 忽略仓库列表错误 */ }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '加载物资中心失败')
  } finally {
    loading.value = false
  }
}

function openPointDialog(p?: MaterialPoint) {
  editingPointId.value = p?.id || ''
  Object.assign(pointForm, {
    name: p?.name || '',
    point_type: p?.point_type || 'warehouse',
    dimension: p?.dimension || 'minecraft:overworld',
    x: p?.x ?? 0,
    y: p?.y ?? 64,
    z: p?.z ?? 0,
    teleport_cmd: p?.teleport_cmd || '',
    switch_x: p?.switch_x ?? null,
    switch_y: p?.switch_y ?? null,
    switch_z: p?.switch_z ?? null,
    lamp_x: p?.lamp_x ?? null,
    lamp_y: p?.lamp_y ?? null,
    lamp_z: p?.lamp_z ?? null,
    keep_loaded: p?.keep_loaded ?? false,
    afk_bot_id: p?.afk_bot_id || '',
    note: p?.note || '',
  })
  pointDialogVisible.value = true
}

async function savePoint() {
  if (!pointForm.name.trim()) {
    ElMessage.warning('请填写点位名称')
    return
  }
  const payload = { ...pointForm, name: pointForm.name.trim(), afk_bot_id: pointForm.afk_bot_id || null }
  if (editingPointId.value) {
    await materialCenterApi.updatePoint(editingPointId.value, payload)
    ElMessage.success('点位已更新')
  } else {
    await materialCenterApi.createPoint(payload)
    ElMessage.success('点位已创建')
  }
  pointDialogVisible.value = false
  await refreshAll()
}

async function handleDeletePoint(p: MaterialPoint) {
  await ElMessageBox.confirm(`确认删除「${p.name}」？`, '确认')
  await materialCenterApi.deletePoint(p.id)
  ElMessage.success('已删除')
  await refreshAll()
}

async function handleSyncWarehouse() {
  if (!selectedWarehouseId.value) return
  await materialCenterApi.syncWarehouse(selectedWarehouseId.value)
  syncWarehouseVisible.value = false
  ElMessage.success('已从现有仓库同步')
  await refreshAll()
}

function openContainerDialog(p: MaterialPoint) {
  currentPoint.value = p
  containerDialogVisible.value = true
}

async function handleAddContainer() {
  if (!currentPoint.value) return
  const item_filter = containerForm.itemFilterText
    .split(',')
    .map(s => s.trim())
    .filter(Boolean)
  await materialCenterApi.addContainer(currentPoint.value.id, {
    role: containerForm.role,
    x: containerForm.x,
    y: containerForm.y,
    z: containerForm.z,
    item_filter,
    priority: 0,
  })
  containerForm.itemFilterText = ''
  ElMessage.success('已添加箱子')
  await loadPoints()
}

async function handleDeleteContainer(cid: string) {
  await materialCenterApi.deleteContainer(cid)
  ElMessage.success('已删除箱子')
  await loadPoints()
}

async function handleCheckLamp(p: MaterialPoint) {
  try {
    const res = await materialCenterApi.checkLamp(p.id)
    const d: any = res.data || {}
    // lit=null 表示未接入 read_block 适配器/读取失败，不能按「检测成功」绿色提示
    if (d.lit === null || d.lit === undefined) {
      ElMessage.warning(d.message || '红石灯检测未接入真实读取器，无法判断亮灭')
    } else {
      ElMessage.success(d.message || `红石灯检测完成：${machineStatusLabel(d.machine_status)}`)
    }
  } catch (e: any) {
    ElMessage.error(errMsg(e, '红石灯检测失败'))
  }
  await refreshAll()
}

async function handleToggleMachine(p: MaterialPoint, action: 'on' | 'off' | 'toggle') {
  try {
    const res = await materialCenterApi.toggleMachine(p.id, action)
    const d: any = res.data || {}
    if (d.dry_run || !d.called_gateway) {
      ElMessage.warning(d.message || '未接入 Bot 网关，本次仅生成计划（未实际拉杆）')
    } else {
      ElMessage.success('已发送开关控制指令')
    }
  } catch (e: any) {
    ElMessage.error(errMsg(e, '开关控制失败'))
  }
  await refreshAll()
}

async function handleToggleAfk(p: MaterialPoint) {
  try {
    const res = await materialCenterApi.setMachineAfk(p.id, !p.keep_loaded, p.afk_bot_id || undefined)
    const d: any = res.data || {}
    if (d.dry_run || !d.called_gateway) {
      ElMessage.warning(d.message || '未接入 Bot 网关，本次仅生成计划（未实际挂假人/未写入状态）')
    } else {
      ElMessage.success(!p.keep_loaded ? '已启用空闲 Bot TPA 挂假人' : '已取消挂假人')
    }
  } catch (e: any) {
    ElMessage.error(errMsg(e, '挂假人操作失败'))
  }
  await refreshAll()
}

function openRuleDialog() {
  ruleForm.name = ''
  ruleForm.source_point_id = points.value[0]?.id || ''
  ruleForm.target_point_id = points.value[1]?.id || points.value[0]?.id || ''
  ruleDialogVisible.value = true
}

async function saveRule() {
  if (!ruleForm.name.trim() || !ruleForm.source_point_id || !ruleForm.target_point_id) {
    ElMessage.warning('请填写规则名称并选择来源/目标点')
    return
  }
  await materialCenterApi.createRule({ ...ruleForm, name: ruleForm.name.trim() })
  ruleDialogVisible.value = false
  ElMessage.success('规则已创建')
  await loadTransport()
}

async function toggleRuleEnabled(r: MaterialRule) {
  await materialCenterApi.updateRule(r.id, { enabled: !r.enabled })
  await loadTransport()
}

async function handleDeleteRule(r: MaterialRule) {
  await ElMessageBox.confirm(`确认删除规则「${r.name}」？`, '确认')
  await materialCenterApi.deleteRule(r.id)
  await loadTransport()
}

async function handleEvaluateRules(dryRun: boolean) {
  const res = await materialCenterApi.evaluateRules(dryRun)
  ElMessage.success(dryRun
    ? `试运行完成：评估 ${res.data.evaluated}，将触发 ${res.data.triggered}`
    : `规则评估完成：触发 ${res.data.triggered} 条任务`)
  await refreshAll()
}

function openJobDialog() {
  jobForm.source_point_id = points.value[0]?.id || ''
  jobForm.target_point_id = points.value[1]?.id || points.value[0]?.id || ''
  jobDialogVisible.value = true
}

async function saveJob() {
  await materialCenterApi.createJob({
    source_point_id: jobForm.source_point_id,
    target_point_id: jobForm.target_point_id,
    item_id: jobForm.item_id.trim(),
    count: jobForm.count,
    bot_id: jobForm.bot_id.trim() || undefined,
  })
  jobDialogVisible.value = false
  ElMessage.success('已创建运输任务并预留库存')
  await refreshAll()
}

async function handleCancelJob(j: MaterialJob) {
  await materialCenterApi.cancelJob(j.id)
  ElMessage.success('已取消任务并释放预留')
  await refreshAll()
}

async function handleEmergencyStop() {
  await ElMessageBox.confirm('确定急停所有进行中的运输任务并退回预留？', '急停确认', { type: 'warning' })
  await materialCenterApi.emergencyStop()
  ElMessage.success('已执行急停')
  await refreshAll()
}

async function handleReconcile() {
  const res = await materialCenterApi.reconcile()
  discrepancies.value = res.data.discrepancies || []
  ElMessage.success(`对账完成，发现 ${discrepancies.value.length} 项差异`)
  await loadOverview()
}

onMounted(refreshAll)
</script>

<style scoped>
.mc-page { display: flex; flex-direction: column; gap: 12px; }
.mc-header { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
.mc-title { margin: 0; font-size: 20px; color: var(--text-primary); }
.mc-desc { margin: 4px 0 0; font-size: 13px; color: var(--text-secondary); }
.mc-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.kpi-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px; }
.kpi-card { border: 1px solid var(--border-subtle); background: var(--bg-card); border-radius: 6px; padding: 12px; }
.kpi-label { display: block; font-size: 12px; color: var(--text-muted); }
.kpi-value { display: block; margin-top: 6px; font-size: 20px; color: var(--text-primary); }
.kpi-value.warn { color: var(--warning, #d97706); }
.toolbar { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 10px; }
.panel { border: 1px solid var(--border-subtle); background: var(--bg-card); border-radius: 6px; overflow-x: auto; }
.panel-head { padding: 10px 12px; border-bottom: 1px solid var(--border-subtle); font-size: 13px; font-weight: 600; color: var(--text-primary); }
.warn-text { color: var(--warning, #d97706); }
.muted { font-size: 12px; color: var(--text-muted); }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.mt-12 { margin-top: 12px; }
.mb-8 { margin-bottom: 8px; }
.xyz-row { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
@media (max-width: 768px) {
  .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
