<template>
  <div class="terminal-page">
    <div class="page-header">
      <div>
        <h2 class="pixel page-title">{{ engineLabel }} TERMINAL</h2>
        <div class="mono page-subtitle">
          {{ instanceLabel }} · {{ instance?.status || 'loading' }} · {{ instance?.instance_dir || '--' }}
        </div>
      </div>
      <div class="header-actions">
        <router-link :to="backPath" class="pixel-btn outline terminal-link">返回实例</router-link>
        <button class="pixel-btn outline" @click="refreshInstance">刷新</button>
        <button class="pixel-btn" :disabled="!instance || instance.status === 'running' || isBusy" @click="startInstance">启动</button>
        <button class="pixel-btn warning" :disabled="!instance || instance.status !== 'running' || isBusy" @click="stopInstance">停止</button>
      </div>
    </div>

    <div v-if="instance" class="pixel-card terminal-card">
      <div class="terminal-meta mono">
        <span>PID: {{ instance.pid || '--' }}</span>
        <span>MCP: {{ instance.mcp_host }}:{{ instance.mcp_port }}</span>
        <span>账号: {{ instance.mc_username || '--' }}</span>
        <span>服务器: {{ serverLabel }}</span>
      </div>
      <MccWebTerminal
        :instance-id="instance.instance_id"
        :slug="instance.slug"
        :title="instance.display_name || instance.slug"
        height="var(--terminal-h, calc(100vh - 300px))"
      />
    </div>

    <div v-else class="pixel-card empty-state mono">
      -- 正在加载实例，或实例不存在 --
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { useRoute } from 'vue-router'
import MccWebTerminal from '@/components/MccWebTerminal.vue'
import { useMccInstanceStore } from '@/stores/mccInstance'
import { errMsg } from '@/utils/error'

const route = useRoute()
const store = useMccInstanceStore()
const instanceId = computed(() => String(route.params.id || ''))
const instance = computed(() => store.instances.find(item => item.instance_id === instanceId.value) || null)
const isBusy = computed(() => instance.value ? !!store.actionLoading[instance.value.instance_id] : false)
const instanceLabel = computed(() => instance.value ? `${instance.value.display_name || instance.value.slug}` : instanceId.value)
/** MF/Rust 实例返回 MF 管理列表，MCC 实例返回 MCC 管理列表（不再硬编码 /mcc-instances） */
const isMineflayer = computed(() => ['mineflayer', 'rust_afk'].includes(instance.value?.bot_engine || ''))
const engineLabel = computed(() => (instance.value?.bot_engine === 'rust_afk' ? 'RUST' : (isMineflayer.value ? 'MF' : 'MCC')))
const backPath = computed(() => (isMineflayer.value ? '/mf-instances' : '/mcc-instances'))
const serverLabel = computed(() => {
  if (!instance.value?.mc_server_host) return '--'
  return `${instance.value.mc_server_host}:${instance.value.mc_server_port}`
})

async function refreshInstance() {
  await store.fetchInstances()
  if (instance.value) await store.fetchTerminalHistory(instance.value.instance_id)
}

async function startInstance() {
  if (!instance.value) return
  try {
    await store.startInstance(instance.value.instance_id)
    await store.fetchTerminalHistory(instance.value.instance_id)
    ElMessage.success('启动命令已发送')
  } catch (error: any) {
    ElMessage.error(errMsg(error, '启动失败，请检查 MCC 程序路径'))
  }
}

async function stopInstance() {
  if (!instance.value) return
  await store.stopInstance(instance.value.instance_id)
  ElMessage.success('停止命令已发送')
}

onMounted(() => refreshInstance())
</script>

<style scoped>
.terminal-page { display: flex; flex-direction: column; gap: 18px; min-height: 100%; }
.page-header { display: flex; justify-content: space-between; gap: 16px; align-items: flex-start; }
.page-title { color: var(--text-primary); font-family: var(--font-display); font-size: 24px; font-weight: 400; letter-spacing: -0.6px; margin-bottom: 8px; }
.page-subtitle { color: var(--text-secondary); font-size: 14px; max-width: 860px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.header-actions { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
.terminal-link { text-decoration: none; display: inline-flex; align-items: center; }
.terminal-card { display: flex; flex-direction: column; gap: 12px; min-height: calc(100vh - 210px); }
.terminal-meta { display: flex; flex-wrap: wrap; gap: 18px; color: var(--text-secondary); font-size: 13px; }
.empty-state { color: var(--text-muted); text-align: center; padding: 80px 0; }
.pixel-btn:disabled { opacity: .45; cursor: not-allowed; }

/* ============ RESPONSIVE ============ */
@media (max-width: 768px) {
  .terminal-page { gap: 12px; }
  .page-header { flex-direction: column; gap: 10px; }
  .page-title { font-size: 14px; }
  .page-subtitle { font-size: 12px; max-width: 100%; }
  .header-actions .pixel-btn { font-size: 12px; padding: 6px 10px; }
  .terminal-meta { font-size: 11px; gap: 10px; }
  .terminal-card { min-height: calc(100dvh - 200px); }
  /* 终端高度改用 dvh：原 100vh - 300px 在移动端浏览器地址栏收起/展开时
     按「最大视口高度」计算，会导致终端底部被地址栏遮挡或留出空白；
     dvh 跟随动态视口，且移动端工具栏更高，多扣 40px 避免页面整体滚动。 */
  .terminal-page { --terminal-h: calc(100dvh - 380px); }
}
</style>
