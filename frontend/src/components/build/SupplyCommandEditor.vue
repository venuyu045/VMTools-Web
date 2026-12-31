<template>
  <el-card class="sce-panel" header="补货指令 · 颜色—传送指令映射">
    <p class="sce-desc">
      为每种颜色配置 bot 补货时的传送指令（必须以 <code>/</code> 开头、非空、无换行）。
      留空则回退任务默认的 go/save/return 指令。可点「从全局仓库同步」从全局补货指令一键填入空行
      （任务级已填优先，不覆盖已填）。可一键校验格式，再保存到任务。
    </p>

    <div class="sce-toolbar">
      <el-switch v-model="useCustom" active-text="启用每色自定义指令" inactive-text="使用默认指令" />
      <span class="sce-spacer" />
      <el-button size="small" @click="addRow">+ 添加颜色</el-button>
      <el-button size="small" :loading="syncing" :disabled="!rows.length" @click="syncFromWarehouse">从全局仓库同步</el-button>
      <el-button size="small" :loading="validating" :disabled="!rows.length" @click="doValidate">一键校验</el-button>
      <el-button size="small" type="primary" :loading="saving" :disabled="!loaded || loading" @click="doSave">保存映射</el-button>
    </div>

    <div v-if="loading" class="sce-empty">加载中…</div>
    <div v-else-if="!rows.length" class="sce-empty">
      暂无可配置颜色（等待任务解析投影 / 后端 B 提供 colors 清单；仍可手动「添加颜色」）
    </div>

    <el-table v-else :data="rows" size="small" class="sce-table" :row-class-name="rowClass">
      <el-table-column label="颜色" width="150">
        <template #default="{ row, $index }">
          <div class="sce-color-cell">
            <!-- 有 material_item 的行用真实物品图标；手动添加的「自定义颜色」行（material_item 为空）保留色块兜底 -->
            <ItemIcon
              v-if="row.material_item"
              :item-id="row.material_item"
              :name="row.display_name"
              :size="20"
              class="sce-item-icon"
            />
            <i v-else class="sce-dot" :style="{ background: colorDot(row) }" />
            <el-input
              v-if="row.custom"
              v-model="row.color"
              size="small"
              placeholder="颜色键"
              class="sce-color-input"
            />
            <span v-else class="sce-color-name" :title="row.color">{{ row.display_name || row.color }}</span>
            <el-button v-if="!row.custom" size="small" text @click="editColor(row)">改键</el-button>
            <el-button v-else size="small" text @click="row.custom = false">完成</el-button>
            <span class="sce-idx">{{ $index + 1 }}</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="材料" width="150" show-overflow-tooltip>
        <template #default="{ row }">
          <span class="sce-mat mono">{{ row.material_item || '—' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="默认指令（只读）" width="180" show-overflow-tooltip>
        <template #default="{ row }">
          <span class="sce-default mono">{{ row.command || row.home || '—' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="自定义传送指令" min-width="220">
        <template #default="{ row }">
          <el-input
            v-model="row.customCommand"
            size="small"
            :disabled="!useCustom"
            placeholder="如 /res tp lixiangxiang.qwp"
            clearable
          />
          <div v-if="errors[row.color]" class="sce-error">{{ errors[row.color] }}</div>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="80" align="right">
        <template #default="{ $index }">
          <el-button size="small" text type="danger" @click="removeRow($index)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <div v-if="validateSummary" class="sce-summary" :class="{ ok: validateOk }">{{ validateSummary }}</div>
  </el-card>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import ItemIcon from '@/components/ItemIcon.vue'
import { mapArtApi, type SupplyColorMapping } from '@/api/mapArt'
import { errMsg } from '@/utils/error'

const props = defineProps<{ taskId: string }>()

interface Row {
  color: string
  display_name: string
  material_item: string
  /** 后端默认（只读展示） */
  command: string
  home: string
  /** 用户可编辑的指令；初始 = item_commands[color] ?? '' */
  customCommand: string
  custom: boolean
}

const loading = ref(false)
const loaded = ref(false)
const saving = ref(false)
const validating = ref(false)
const syncing = ref(false)
const useCustom = ref(true)
const rows = ref<Row[]>([])
const errors = reactive<Record<string, string>>({})
const validateSummary = ref('')
const validateOk = ref(false)
// 已加载的基础指令（保存映射时一并回传，避免后端未支持 item_commands 时把 go/save/return 重置为默认）
const baseCfg = ref({ go: '', save: '', return: '', return_fixed: '' })

/** 兜底色块用：FNV-1a 哈希伪随机色，仅用于没有 material_item 的「自定义颜色」行 */
function colorDot(row: Row): string {
  const seed = row.material_item || row.color || 'x'
  let h = 2166136261
  for (let i = 0; i < seed.length; i++) {
    h ^= seed.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return `#${((h >>> 0) & 0xffffff).toString(16).padStart(6, '0')}`
}

function rowClass({ row }: { row: Row }): string {
  return errors[row.color] ? 'sce-row-error' : ''
}

function buildRows(colors: SupplyColorMapping[], itemCommands: Record<string, string>, legacyHomes: Record<string, string>): Row[] {
  const out: Row[] = []
  const seen = new Set<string>()
  for (const c of colors || []) {
    const key = String(c.color)
    seen.add(key)
    out.push({
      color: key,
      display_name: c.display_name || key,
      material_item: c.material_item || '',
      command: c.command || '',
      home: c.home || '',
      customCommand: itemCommands[key] ?? '',
      custom: false,
    })
  }
  // 已配置但不在 colors 清单里的键（防御：后端只回 item_commands）
  for (const key of Object.keys(itemCommands || {})) {
    if (seen.has(key)) continue
    seen.add(key)
    out.push({
      color: key,
      display_name: key,
      material_item: '',
      command: '',
      home: '',
      customCommand: itemCommands[key] ?? '',
      custom: false,
    })
  }
  for (const key of Object.keys(legacyHomes || {})) {
    if (seen.has(key)) continue
    seen.add(key)
    out.push({
      color: key,
      display_name: key,
      material_item: '',
      command: legacyHomes[key] || '',
      home: '',
      customCommand: '',
      custom: false,
    })
  }
  return out
}

async function load() {
  loading.value = true
  loaded.value = false
  try {
    const { data } = await mapArtApi.getSupplyConfig(props.taskId)
    const itemCommands = data.item_commands || {}
    const legacyHomes = data.item_homes || {}
    useCustom.value = data.use_item_commands ?? data.use_item_homes ?? true
    baseCfg.value = {
      go: data.go || '',
      save: data.save || '',
      return: data.return || '',
      return_fixed: data.return_fixed || '',
    }
    rows.value = buildRows(data.colors || [], itemCommands, legacyHomes)
    loaded.value = true
  } catch (e) {
    // 加载失败时禁止保存，避免把空映射覆盖到任务配置；仍允许手动添加行
    loaded.value = false
    ElMessage.error(errMsg(e, '加载任务补货指令失败'))
  } finally {
    loading.value = false
  }
}

function addRow() {
  rows.value.push({
    color: `color_${rows.value.length + 1}`,
    display_name: '自定义颜色',
    material_item: '',
    command: '',
    home: '',
    customCommand: '',
    custom: true,
  })
}

function removeRow(idx: number) {
  const row = rows.value[idx]
  if (row) delete errors[row.color]
  rows.value.splice(idx, 1)
}

function editColor(row: Row) {
  row.custom = true
}

/**
 * 2026-12-19：从全局「颜色→自定义传送指令」字典同步。
 * 按 row.color（兼容 row.material_item 完整 item id）取指令，只填 customCommand 为空的行（不覆盖已填）。
 * 不自动保存，用户仍需点「保存映射」。
 */
async function syncFromWarehouse() {
  syncing.value = true
  try {
    const { data } = await mapArtApi.getGlobalSupplyCommands()
    const commands = data?.item_commands || {}
    let n = 0
    for (const row of rows.value) {
      if ((row.customCommand || '').trim()) continue
      const cmd = (commands[row.color.trim()] || (row.material_item ? commands[row.material_item] : '') || '').trim()
      if (!cmd) continue
      row.customCommand = cmd
      n++
    }
    if (n > 0) {
      useCustom.value = true
      ElMessage.success(`已从全局仓库同步 ${n} 条自定义传送指令（保存后生效）`)
    } else {
      ElMessage.info('无新增：没有可同步的全局传送指令')
    }
  } catch (e) {
    ElMessage.error(errMsg(e, '从全局仓库同步失败'))
  } finally {
    syncing.value = false
  }
}

/** 收集「颜色 → 指令」映射（只收非空自定义指令；启用且空=不覆盖） */
function collectCommands(): Record<string, string> {
  const out: Record<string, string> = {}
  for (const r of rows.value) {
    const key = r.color.trim()
    if (!key) continue
    const cmd = (r.customCommand || '').trim()
    if (cmd) out[key] = cmd
  }
  return out
}

function clearErrors() {
  for (const k of Object.keys(errors)) delete errors[k]
}

async function doValidate() {
  validating.value = true
  clearErrors()
  validateSummary.value = ''
  validateOk.value = false
  const payload = collectCommands()
  // 本地前置校验（后端未就绪时也能给出即时反馈）
  const localErrors: Record<string, string> = {}
  for (const [k, v] of Object.entries(payload)) {
    if (!v.startsWith('/')) localErrors[k] = '指令必须以 / 开头'
    else if (/[\r\n]/.test(v)) localErrors[k] = '指令不能包含换行'
  }
  try {
    const { data } = await mapArtApi.validateSupplyCommands(props.taskId, payload)
    for (const err of data.errors || []) {
      if (err?.color) errors[err.color] = err.reason || '格式错误'
    }
    const ok = data.ok && Object.keys(errors).length === 0 && Object.keys(localErrors).length === 0
    validateOk.value = ok
    if (ok) {
      validateSummary.value = `校验通过（${Object.keys(payload).length} 条指令）`
    } else {
      const n = Object.keys(errors).length + Object.keys(localErrors).length
      validateSummary.value = `校验失败：${n} 条指令格式有误`
      // 合并本地错误
      for (const [k, v] of Object.entries(localErrors)) if (!errors[k]) errors[k] = v
    }
    ElMessage[ok ? 'success' : 'warning'](validateSummary.value)
  } catch (e) {
    // 后端校验端点未就绪：退回本地校验结果
    for (const [k, v] of Object.entries(localErrors)) errors[k] = v
    const ok = Object.keys(localErrors).length === 0
    validateOk.value = ok
    validateSummary.value = ok
      ? `本地校验通过（${Object.keys(payload).length} 条；后端校验端点未就绪）`
      : `本地校验失败：${Object.keys(localErrors).length} 条格式有误`
    ElMessage[ok ? 'success' : 'warning'](validateSummary.value)
  } finally {
    validating.value = false
  }
}

async function doSave() {
  saving.value = true
  try {
    // 保存前先本地校验，避免非法指令落库
    const payload = collectCommands()
    for (const [k, v] of Object.entries(payload)) {
      if (!v.startsWith('/') || /[\r\n]/.test(v)) {
        ElMessage.error(`颜色「${k}」的指令格式不合法（需以 / 开头且无换行）`)
        saving.value = false
        return
      }
    }
    await mapArtApi.saveSupplyConfig(props.taskId, {
      item_commands: payload,
      use_item_commands: useCustom.value,
    })
    ElMessage.success('补货指令映射已保存')
  } catch (e) {
    ElMessage.error(errMsg(e, '保存补货指令失败'))
  } finally {
    saving.value = false
  }
}

onMounted(load)
defineExpose({ reload: load })
</script>

<style scoped>
.sce-panel { flex-shrink: 0; }
.sce-desc { font-size: 12px; color: var(--text-muted); margin: 0 0 10px; line-height: 1.6; }
.sce-desc code { background: var(--bg-hover); padding: 0 4px; border-radius: 3px; color: var(--accent); }
.sce-toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.sce-spacer { flex: 1; }
.sce-empty { color: var(--text-muted); font-size: 12px; padding: 14px 0; text-align: center; }
.sce-table { width: 100%; }
.sce-color-cell { display: flex; align-items: center; gap: 6px; min-width: 0; }
.sce-item-icon { flex-shrink: 0; border-radius: 3px; }
.sce-dot { width: 12px; height: 12px; border-radius: 3px; border: 1px solid var(--border-default); flex-shrink: 0; }
.sce-color-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sce-color-input { width: 96px; }
.sce-idx { color: var(--text-muted); font-size: 11px; margin-left: auto; }
.sce-mat, .sce-default { font-size: 12px; color: var(--text-secondary); }
.sce-error { color: var(--danger); font-size: 11px; margin-top: 2px; }
.sce-summary { margin-top: 8px; font-size: 12px; color: var(--danger); }
.sce-summary.ok { color: var(--success); }
:deep(.sce-row-error) { background: var(--danger-bg) !important; }
.mono { font-variant-numeric: tabular-nums; }

@media (max-width: 768px) {
  .sce-toolbar { gap: 6px; }
  .sce-toolbar :deep(.el-button) { flex: 1 1 auto; }
}
</style>
