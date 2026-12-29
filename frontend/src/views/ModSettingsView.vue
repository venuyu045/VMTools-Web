<template>
  <div class="page-wrap">
    <div class="page-header">
      <div>
        <h1 class="page-title">Mod 设置同步</h1>
        <p class="page-desc">查看与维护账号云端保存的 VMTools-mod 白名单偏好设置（乐观锁版本控制）。</p>
      </div>
      <div class="header-actions">
        <el-button @click="load" :loading="loading">刷新云端</el-button>
        <el-button @click="formatJson">格式化 JSON</el-button>
        <el-button type="primary" :disabled="unlinked || saving" :loading="saving" @click="handleSave">
          保存并递增版本
        </el-button>
      </div>
    </div>

    <div v-if="unlinked" class="notice-bar">
      <span>当前网站账号尚未绑定 Minecraft 身份，无法读写云端 Mod 设置。</span>
      <el-button size="small" type="primary" @click="router.push('/fashion/bind')">去绑定</el-button>
    </div>

    <template v-else>
      <div class="meta-strip">
        <div class="meta-cell"><span class="meta-label">云端版本</span><span class="meta-value">v{{ meta.version }}</span></div>
        <div class="meta-cell"><span class="meta-label">Schema</span><span class="meta-value">{{ meta.schemaVersion }}</span></div>
        <div class="meta-cell"><span class="meta-label">最近更新</span><span class="meta-value">{{ formatTime(meta.updatedAt) }}</span></div>
        <div class="meta-cell"><span class="meta-label">来源 MC UUID</span><span class="meta-value mono">{{ meta.updatedByMcUuid || '-' }}</span></div>
      </div>

      <div v-if="conflictTip" class="conflict-bar">
        <span>{{ conflictTip }}</span>
        <el-button size="small" @click="load">拉取最新版本覆盖编辑区</el-button>
      </div>

      <div class="panel">
        <div class="panel-head">settings_json（≤ 256 KB；禁止包含 token / secret / apiBaseUrl / 本机路径等敏感键）</div>
        <el-input
          v-model="rawJson"
          type="textarea"
          :rows="20"
          class="json-editor"
          placeholder="{}"
        />
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { modSettingsApi } from '@/api/materialCenter'

const router = useRouter()
const loading = ref(false)
const saving = ref(false)
const unlinked = ref(false)
const conflictTip = ref('')
const rawJson = ref('{}')
const meta = reactive({
  version: 0,
  schemaVersion: 1,
  updatedAt: '' as string | null,
  updatedByMcUuid: '',
})

function errMsg(e: any, fallback: string): string {
  const d = e?.response?.data?.detail
  if (typeof d === 'string') return d
  if (d && typeof d === 'object' && d.message) return d.message
  return fallback
}

function formatTime(v?: string | null): string {
  if (!v) return '-'
  const d = new Date(v)
  return Number.isNaN(d.getTime()) ? v : d.toLocaleString()
}

async function load() {
  loading.value = true
  unlinked.value = false
  conflictTip.value = ''
  try {
    const res = await modSettingsApi.get()
    meta.version = res.data.version ?? 0
    meta.schemaVersion = res.data.schemaVersion ?? 1
    meta.updatedAt = res.data.updatedAt || null
    meta.updatedByMcUuid = res.data.updatedByMcUuid || ''
    rawJson.value = JSON.stringify(res.data.settings || {}, null, 2)
  } catch (e: any) {
    if (e?.response?.status === 403 && e?.response?.data?.detail?.code === 'account_not_linked') {
      unlinked.value = true
    } else {
      ElMessage.error(errMsg(e, '读取云端设置失败'))
    }
  } finally {
    loading.value = false
  }
}

function formatJson() {
  try {
    const parsed = JSON.parse(rawJson.value || '{}')
    rawJson.value = JSON.stringify(parsed, null, 2)
  } catch {
    ElMessage.warning('JSON 格式不合法，无法格式化')
  }
}

async function handleSave() {
  let parsed: Record<string, any>
  try {
    const obj = JSON.parse(rawJson.value || '{}')
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) {
      ElMessage.warning('settings 必须是 JSON 对象 {}')
      return
    }
    parsed = obj
  } catch {
    ElMessage.warning('JSON 格式不合法，请检查括号与逗号')
    return
  }

  saving.value = true
  conflictTip.value = ''
  try {
    const res = await modSettingsApi.put({
      baseVersion: meta.version,
      schemaVersion: meta.schemaVersion || 1,
      settings: parsed,
    })
    meta.version = res.data.version
    meta.schemaVersion = res.data.schemaVersion
    meta.updatedAt = res.data.updatedAt || null
    meta.updatedByMcUuid = res.data.updatedByMcUuid || ''
    rawJson.value = JSON.stringify(res.data.settings || {}, null, 2)
    ElMessage.success(`已保存至云端 v${meta.version}`)
  } catch (e: any) {
    if (e?.response?.status === 409) {
      const latestVer = e?.response?.data?.detail?.latest?.version
      conflictTip.value = `版本冲突：本地基于 v${meta.version}，云端已更新至 v${latestVer ?? '新版本'}。请拉取后再合并保存。`
    } else {
      ElMessage.error(errMsg(e, '保存云端设置失败'))
    }
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.page-wrap { display: flex; flex-direction: column; gap: 12px; }
.page-header { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
.page-title { margin: 0; font-size: 20px; color: var(--text-primary); }
.page-desc { margin: 4px 0 0; font-size: 13px; color: var(--text-secondary); }
.header-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.notice-bar, .conflict-bar {
  display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
  padding: 10px 14px; border: 1px solid var(--border-default); background: var(--bg-card); border-radius: 6px;
}
.conflict-bar { border-color: var(--warning, #d97706); }
.meta-strip { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
.meta-cell { border: 1px solid var(--border-subtle); background: var(--bg-card); border-radius: 6px; padding: 10px 12px; }
.meta-label { display: block; font-size: 12px; color: var(--text-muted); }
.meta-value { display: block; margin-top: 4px; font-size: 14px; font-weight: 600; color: var(--text-primary); word-break: break-all; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }
.panel { border: 1px solid var(--border-subtle); background: var(--bg-card); border-radius: 6px; overflow: hidden; }
.panel-head { padding: 9px 14px; border-bottom: 1px solid var(--border-subtle); font-size: 12px; color: var(--text-secondary); }
.json-editor :deep(textarea) { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px; border: none; border-radius: 0; }
@media (max-width: 768px) {
  .meta-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
