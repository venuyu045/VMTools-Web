<template>
  <el-card class="gsce-panel" header="全局补货指令 · 颜色→自定义传送指令">
    <p class="gsce-desc">
      这里的映射是所有地图画任务共享的；「补货指令·颜色—传送指令映射」可一键从全局仓库同步。
      每条指令必须以 <code>/</code> 开头、非空、无换行；颜色键即映射里的颜色（如 white、light_blue）。
    </p>

    <div class="gsce-toolbar">
      <el-button size="small" @click="addRow">+ 添加颜色</el-button>
      <span class="gsce-spacer" />
      <el-button size="small" type="primary" :loading="saving" :disabled="!loaded || loading" @click="doSave">保存全局补货指令</el-button>
    </div>

    <div v-if="loading" class="gsce-empty">加载中…</div>
    <div v-else-if="!rows.length" class="gsce-empty">暂无全局补货指令，可点「+ 添加颜色」新增</div>

    <el-table v-else :data="rows" size="small" class="gsce-table">
      <el-table-column label="颜色" width="180">
        <template #default="{ row }">
          <el-input v-model="row.color" size="small" placeholder="如 white / light_blue" />
        </template>
      </el-table-column>
      <el-table-column label="自定义传送指令" min-width="240">
        <template #default="{ row }">
          <el-input v-model="row.command" size="small" placeholder="如 /ehomes c_white" clearable />
        </template>
      </el-table-column>
      <el-table-column label="操作" width="80" align="right">
        <template #default="{ $index }">
          <el-button size="small" text type="danger" @click="removeRow($index)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>
  </el-card>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { mapArtApi } from '@/api/mapArt'
import { errMsg } from '@/utils/error'

interface Row {
  color: string
  command: string
}

const loading = ref(false)
const loaded = ref(false)
const saving = ref(false)
const rows = ref<Row[]>([])

async function load() {
  loading.value = true
  loaded.value = false
  try {
    const { data } = await mapArtApi.getGlobalSupplyCommands()
    rows.value = Object.entries(data?.item_commands || {}).map(([color, command]) => ({
      color,
      command: command || '',
    }))
    loaded.value = true
  } catch (e) {
    loaded.value = false
    ElMessage.error(errMsg(e, '加载全局补货指令失败'))
  } finally {
    loading.value = false
  }
}

function addRow() {
  rows.value.push({ color: '', command: '' })
}

function removeRow(idx: number) {
  rows.value.splice(idx, 1)
}

function collectCommands(): Record<string, string> {
  const out: Record<string, string> = {}
  for (const r of rows.value) {
    const key = r.color.trim()
    const cmd = (r.command || '').trim()
    if (key && cmd) out[key] = cmd
  }
  return out
}

async function doSave() {
  saving.value = true
  try {
    const payload = collectCommands()
    // 本地前置校验：非空指令必须以 / 开头且不能有换行
    for (const r of rows.value) {
      const cmd = (r.command || '').trim()
      if (!cmd) continue
      if (!r.color.trim()) {
        ElMessage.error('颜色不能为空')
        return
      }
      if (!cmd.startsWith('/') || /[\r\n]/.test(cmd)) {
        ElMessage.error(`颜色「${r.color.trim()}」的指令格式不合法（需以 / 开头且无换行）`)
        return
      }
    }
    await mapArtApi.saveGlobalSupplyCommands(payload)
    ElMessage.success('全局补货指令已保存，所有地图画任务将共享这份映射')
    await load()
  } catch (e) {
    ElMessage.error(errMsg(e, '保存全局补货指令失败'))
  } finally {
    saving.value = false
  }
}

onMounted(load)
defineExpose({ reload: load })
</script>

<style scoped>
.gsce-panel { flex-shrink: 0; }
.gsce-desc { font-size: 12px; color: var(--text-muted); margin: 0 0 10px; line-height: 1.6; }
.gsce-desc code { background: var(--bg-hover); padding: 0 4px; border-radius: 3px; color: var(--accent); }
.gsce-toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.gsce-spacer { flex: 1; }
.gsce-empty { color: var(--text-muted); font-size: 12px; padding: 14px 0; text-align: center; }
.gsce-table { width: 100%; }

@media (max-width: 768px) {
  .gsce-toolbar { gap: 6px; }
  .gsce-toolbar :deep(.el-button) { flex: 1 1 auto; }
}
</style>
