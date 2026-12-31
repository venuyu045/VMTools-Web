<template>
  <div class="bots-page">
    <div class="page-header">
      <div>
        <h2 class="pixel page-title">{{ pageTitle }}</h2>
        <div class="mono page-subtitle">{{ engineRunningCount }} 运行中 / {{ engineTotalCount }} 实例<span v-if="engine === 'mineflayer'" class="engine-hint">（Mineflayer，服务于仓库/物流/地图画）</span></div>
      </div>
      <div class="header-actions">
        <button class="pixel-btn outline" :class="{ active: sortMode === 'name' }" @click="sortMode = 'name'">按名称</button>
        <button class="pixel-btn outline" :class="{ active: sortMode === 'running' }" @click="sortMode = 'running'">运行优先</button>
        <button class="pixel-btn warning" :disabled="engineRunningCount === 0" @click="stopAll">一键停止</button>
        <button class="pixel-btn danger" @click="forceKillAll">强制终止所有</button>
        <button class="pixel-btn outline" @click="refreshAll">刷新</button>
        <button class="pixel-btn" @click="showCreate = true">+ 新建{{ engine === 'mcc' ? ' MCC' : ' MF' }}实例</button>
      </div>
    </div>

    <div v-loading="mccStore.loading" class="instance-grid">
      <div v-if="sortedInstances.length === 0" class="empty-text mono">{{ emptyText }}</div>
      <div
        v-for="instance in sortedInstances"
        :key="instance.instance_id"
        class="pixel-card instance-card"
        role="button"
        tabindex="0"
        :aria-label="`打开实例 ${instance.display_name || instance.slug} 的详情`"
        @click="openInstance(instance, 'terminal')"
        @keydown.enter.self.prevent="openInstance(instance, 'terminal')"
        @keydown.space.self.prevent="openInstance(instance, 'terminal')"
      >
        <div class="instance-head">
          <div>
            <div class="instance-name">{{ instance.display_name || instance.slug }}</div>
            <div class="mono instance-slug">{{ instance.slug }}</div>
          </div>
          <span :class="['pixel-badge', instanceBadgeClass(instance.status)]">
            <span class="badge-dot"></span>
            {{ instance.status }}
          </span>
        </div>

        <!-- Bot connection status -->
        <div v-if="getBot(instance)" class="bot-status-row">
          <span :class="['status-dot-mini', botStatusDotClass(getBot(instance)!.status)]"></span>
          <span class="bot-status-label">{{ botStatusLabel(getBot(instance)!.status) }}</span>
          <span class="mono bot-server">{{ serverLabel(instance) }}</span>
        </div>

        <!-- HP / Food（仅 bot 在线时显示；改为小号数字 + 坐标） -->
        <div v-if="getBot(instance)?.status === 'online'" class="bot-bars">
          <div class="bar-row">
            <span class="bar-label hp">HP</span>
            <span class="bar-val mono">{{ fmtNum(getBot(instance)!.current_health) }}</span>
            <span class="bar-label fd">FD</span>
            <span class="bar-val mono">{{ fmtNum(getBot(instance)!.current_food) }}</span>
            <span class="bar-pos mono" :title="'坐标: ' + fmtPos(getBot(instance)!.current_location)">POS {{ fmtPos(getBot(instance)!.current_location) }}</span>
          </div>
        </div>

        <div class="actions" @click.stop>
          <button class="pixel-btn" :disabled="instance.status === 'running' || isBusy(instance.instance_id)" @click="handleStart(instance)">启动</button>
          <button class="pixel-btn warning" :disabled="instance.status !== 'running' || isBusy(instance.instance_id)" @click="handleStop(instance)">停止</button>
          <!-- MCP/WS 连接已全自动（start_instance 内部收敛），不再提供手动连接按钮（2026-08-13） -->
          <button class="pixel-btn outline" @click="openInstance(instance, 'terminal')">详情</button>
          <button class="pixel-btn danger" :disabled="instance.status === 'running'" @click="handleDelete(instance)">删除</button>
          <label class="reconnect-toggle" :title="instance.auto_reconnect ? '已开启自动重连' : '开启自动重连'">
            <input type="checkbox" :checked="instance.auto_reconnect" @change="toggleReconnect(instance, $event)" />
            <span class="mono toggle-label">自动重连</span>
          </label>
        </div>
      </div>
    </div>

    <!-- Create instance dialog -->
    <el-dialog v-model="showCreate" title="新建实例" width="560px">
      <el-form :model="createForm" label-width="110px">
        <el-form-item label="目录名 slug"><el-input v-model="createForm.slug" placeholder="bot-alice" /></el-form-item>
        <el-form-item label="显示名"><el-input v-model="createForm.display_name" placeholder="Alice Bot" /></el-form-item>
        <el-form-item label="Bot ID">
          <el-input v-model="createForm.bot_id" placeholder="可选：关联已有 Bot，留空自动生成" />
        </el-form-item>
        <el-form-item label="账号模板">
          <el-select v-model="createForm.account_profile_id" clearable placeholder="可选：从账号模板继承">
            <el-option v-for="profile in mccStore.accountProfiles" :key="profile.profile_id" :label="`${profile.name} · ${profile.username}`" :value="profile.profile_id" />
          </el-select>
        </el-form-item>
        <el-form-item label="MC 用户名"><el-input v-model="createForm.mc_username" placeholder="离线名/账号名" /></el-form-item>
        <el-form-item label="服务器地址"><el-input v-model="createForm.mc_server_host" placeholder="play.example.com" /></el-form-item>
        <el-form-item label="服务器端口"><el-input-number v-model="createForm.mc_server_port" :min="1" :max="65535" /></el-form-item>
        <el-form-item label="游戏版本">
          <el-select v-model="createForm.mc_version" filterable placeholder="选择游戏版本">
            <el-option v-for="v in mcVersionOptions" :key="v" :label="v" :value="v" />
          </el-select>
        </el-form-item>
        <el-form-item label="程序模式">
          <el-select v-model="createForm.binary_mode">
            <el-option label="符号链接（推荐）" value="symlink" />
            <el-option label="复制程序" value="copy" />
            <el-option label="外部路径" value="external" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showCreate = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="handleCreate">创建</el-button>
      </template>
    </el-dialog>

    <!-- Detail drawer (Terminal / Account / Files) -->
    <el-drawer v-model="detailOpen" size="92%" :title="drawerTitle">
      <div v-if="selectedInstance" class="detail-panel">
        <div class="terminal-meta mono">
          <span>{{ selectedInstance.display_name }}</span>
          <span>PID: {{ selectedInstance.pid || '--' }}</span>
          <span>PORT: {{ selectedInstance.mcp_port }}</span>
          <span v-if="isMf" class="live-coord" :title="'实时坐标'">{{ liveCoord }}</span>
          <span class="latency-badge" :class="latencyCls" :title="'浏览器→后端延迟（RTT），5 秒刷新一次'">{{ latencyMs === null ? '—' : latencyMs + 'ms' }}</span>
        </div>
        <el-tabs v-model="activeTab" class="mcc-tabs" @tab-change="handleTabChange">
          <el-tab-pane label="终端" name="terminal">
            <MccWebTerminal
              v-if="selectedInstance"
              :instance-id="selectedInstance.instance_id"
              :slug="selectedInstance.slug"
              :title="selectedInstance.display_name || selectedInstance.slug"
              height="480px"
              embedded
            />
          </el-tab-pane>

          <el-tab-pane label="账号" name="account">
            <div class="account-toolbar">
              <el-select v-model="selectedProfileId" clearable placeholder="选择账号模板应用到此实例">
                <el-option v-for="profile in mccStore.accountProfiles" :key="profile.profile_id" :label="`${profile.name} · ${profile.username}`" :value="profile.profile_id" />
              </el-select>
              <button class="pixel-btn outline" :disabled="!selectedProfileId" @click="applySelectedProfile">应用模板</button>
              <button class="pixel-btn outline" @click="showProfileCreate = true">新建模板</button>
            </div>
            <el-form :model="accountForm" label-width="130px" class="account-form">
              <el-form-item label="登录方式">
                <el-select v-model="accountForm.auth_type">
                  <el-option label="离线模式" value="offline" />
                  <el-option label="Microsoft 正版" value="microsoft" />
                  <el-option label="Mojang" value="mojang" />
                  <el-option label="Yggdrasil / 皮肤站" value="yggdrasil" />
                  <el-option label="自定义认证" value="custom" />
                </el-select>
              </el-form-item>
              <el-form-item label="用户名/邮箱"><el-input v-model="accountForm.username" /></el-form-item>
              <el-form-item label="密码"><el-input v-model="accountForm.password" type="password" show-password :placeholder="accountForm.password_set ? '已保存；留空则不修改' : '可选'" /></el-form-item>
              <el-form-item label="认证服务器"><el-input v-model="accountForm.auth_server_url" placeholder="https://auth.example.com" /></el-form-item>
              <el-form-item label="API Path"><el-input v-model="accountForm.auth_api_path" placeholder="/api/yggdrasil" /></el-form-item>
              <el-form-item label="Authlib Injector"><el-input v-model="accountForm.authlib_injector_path" placeholder="authlib-injector.jar 路径" /></el-form-item>
              <el-form-item label="MC 服务器"><el-input v-model="accountForm.mc_server_host" placeholder="play.example.com" /></el-form-item>
              <el-form-item label="服务器端口"><el-input-number v-model="accountForm.mc_server_port" :min="1" :max="65535" /></el-form-item>
              <el-form-item label="游戏版本">
                <el-select v-model="accountForm.mc_version" filterable placeholder="选择游戏版本">
                  <el-option v-for="v in mcVersionOptions" :key="v" :label="v" :value="v" />
                </el-select>
              </el-form-item>
              <el-form-item label="MCP 端口"><el-input :model-value="accountForm.mcp_port" disabled /></el-form-item>
              <el-form-item>
                <button class="pixel-btn" type="button" @click="saveAccountConfig">保存 MinecraftClient.ini</button>
                <button class="pixel-btn warning" type="button" :disabled="selectedInstance.status !== 'running'" @click="handleRestart(selectedInstance)">保存后重启</button>
              </el-form-item>
            </el-form>
          </el-tab-pane>

          <el-tab-pane label="文件" name="files">
            <MccFileManagerPanel
              v-if="selectedInstance"
              :instance-id="selectedInstance.instance_id"
              :slug="selectedInstance.slug"
              embedded
            />
          </el-tab-pane>

          <el-tab-pane label="背包" name="inventory">
            <div v-if="selectedInstance" class="inventory-tab">
              <!-- MF 移动控制台：前后左右/跳/蹲/视角摇杆 -->
              <MoveControlPad
                v-if="isMf && selectedInstance.bot_id"
                :bot-id="selectedInstance.bot_id"
              />
              <InventoryGrid
                :bot-id="selectedInstance.bot_id || ''"
                :inventory="inventoryData"
                :loading="inventoryLoading"
                :clickable="!['mineflayer', 'rust_afk'].includes(selectedInstance.bot_engine || '')"
                @refresh="fetchInventory"
                @action="handleInventoryAction"
                @drop="handleInventoryDrop"
                @select-hotbar="handleSelectHotbar"
                @move="handleInventoryMove"
                @use="handleInventoryUse"
              />
              <!-- 附加箱子：大箱子 UI + 扫描/前往（mineflayer only） -->
              <ContainerPanel
                v-if="isMf && selectedInstance.bot_id"
                :key="selectedInstance.bot_id"
                :bot-id="selectedInstance.bot_id"
              />
            </div>
            <div v-else class="empty-state">选择 Bot 实例查看背包</div>
          </el-tab-pane>

          <el-tab-pane v-if="isMf && selectedInstance?.bot_id" label="攻击" name="combat">
            <div v-if="selectedInstance" class="inventory-tab">
              <CombatPanel :bot-id="selectedInstance.bot_id" />
            </div>
            <div v-else class="empty-state">选择 Bot 实例查看攻击</div>
          </el-tab-pane>

          <el-tab-pane v-if="isMf && selectedInstance?.bot_id" label="功能" name="features">
            <div v-if="selectedInstance" class="inventory-tab">
              <FeaturePanel :bot-id="selectedInstance.bot_id" />
            </div>
            <div v-else class="empty-state">选择 Bot 实例查看功能</div>
          </el-tab-pane>

          <el-tab-pane v-if="isMf && selectedInstance?.bot_id" label="插件" name="plugins">
            <div v-if="selectedInstance" class="inventory-tab">
              <PluginPanel :bot-id="selectedInstance.bot_id" />
            </div>
            <div v-else class="empty-state">选择 Bot 实例查看插件</div>
          </el-tab-pane>
        </el-tabs>
      </div>
    </el-drawer>

    <!-- Create account profile dialog -->
    <el-dialog v-model="showProfileCreate" title="新建账号模板" width="560px">
      <el-form :model="profileForm" label-width="120px">
        <el-form-item label="模板名"><el-input v-model="profileForm.name" placeholder="Alice 正版账号" /></el-form-item>
        <el-form-item label="登录方式">
          <el-select v-model="profileForm.auth_type">
            <el-option label="离线模式" value="offline" />
            <el-option label="Microsoft 正版" value="microsoft" />
            <el-option label="Mojang" value="mojang" />
            <el-option label="Yggdrasil / 皮肤站" value="yggdrasil" />
            <el-option label="自定义认证" value="custom" />
          </el-select>
        </el-form-item>
        <el-form-item label="用户名/邮箱"><el-input v-model="profileForm.username" /></el-form-item>
        <el-form-item label="密码"><el-input v-model="profileForm.password" type="password" show-password /></el-form-item>
        <el-form-item label="认证服务器"><el-input v-model="profileForm.auth_server_url" /></el-form-item>
        <el-form-item label="API Path"><el-input v-model="profileForm.auth_api_path" /></el-form-item>
        <el-form-item label="MC 服务器"><el-input v-model="profileForm.mc_server_host" /></el-form-item>
        <el-form-item label="服务器端口"><el-input-number v-model="profileForm.mc_server_port" :min="1" :max="65535" /></el-form-item>
        <el-form-item label="游戏版本">
                <el-select v-model="profileForm.mc_version" filterable placeholder="选择游戏版本">
                  <el-option v-for="v in mcVersionOptions" :key="v" :label="v" :value="v" />
                </el-select>
              </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showProfileCreate = false">取消</el-button>
        <el-button type="primary" @click="createProfile">创建模板</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import MccWebTerminal from '@/components/MccWebTerminal.vue'
import MccFileManagerPanel from '@/components/MccFileManagerPanel.vue'
import ContainerPanel from '@/components/bot/ContainerPanel.vue'
import InventoryGrid from '@/components/bot/InventoryGrid.vue'
import MoveControlPad from '@/components/bot/MoveControlPad.vue'
import CombatPanel from '@/components/bot/CombatPanel.vue'
import PluginPanel from '@/components/bot/PluginPanel.vue'
import FeaturePanel from '@/components/bot/FeaturePanel.vue'
import { useMccInstanceStore } from '@/stores/mccInstance'
import { useBotStore } from '@/stores/bot'
import { botApi } from '@/api/bot'
import api from '@/api/client'
import type { MccAccountConfig, MccAuthType, MccInstance } from '@/api/mccInstance'
import { mccInstanceApi } from '@/api/mccInstance'
import { errMsg } from '@/utils/error'
import { MF_MC_VERSIONS, MCC_MC_VERSIONS } from '@/utils/mcVersions'

const route = useRoute()
const mccStore = useMccInstanceStore()
const botStore = useBotStore()

/** 当前页面管理的引擎：'mcc'（MCC 管理）| 'mineflayer'（MF 管理）
 *  注意：/mcc-instances 与 /mf-instances 复用同一组件，路由切换时组件不会重新挂载，
 *  因此必须用 computed 保持响应式，否则切换后仍显示旧引擎的列表 */
const engine = computed(() => (route.meta.engine as 'mcc' | 'mineflayer') || 'mcc')
const engineName = computed(() => (engine.value === 'mcc' ? 'MCC' : 'MF'))
const mcVersionOptions = computed(() => (engine.value === 'mcc' ? MCC_MC_VERSIONS : MF_MC_VERSIONS))
const pageTitle = computed(() => (engine.value === 'mcc' ? 'MCC 管理' : 'MF 管理'))
const emptyText = computed(() =>
  engine.value === 'mcc'
    ? '-- 暂无 MCC 实例，点击右上角新建 --'
    : '-- 暂无 Mineflayer 实例，点击右上角新建 --'
)

/** 本引擎的实例列表 */
const engineInstances = computed(() =>
  mccStore.instances.filter(i => (i.bot_engine || 'mcc') === engine.value)
)
const engineRunningCount = computed(() => engineInstances.value.filter(i => i.status === 'running').length)
const engineTotalCount = computed(() => engineInstances.value.length)

const showCreate = ref(false)
const showProfileCreate = ref(false)
const detailOpen = ref(false)
const activeTab = ref<'terminal' | 'account' | 'files' | 'inventory' | 'combat' | 'features' | 'plugins'>('terminal')

// ── MF 实时坐标（实例详情抽屉顶部；3D 实时预览已弃用移除） ──
const isMf = computed(() => engine.value === 'mineflayer')
const liveCoord = ref('—')
let coordTimer: number | undefined
let coordLoadSeq = 0

/** 打开抽屉时：MF 在线实例拉取并轮询实时坐标 */
async function setupMfCoord(instance: MccInstance) {
  liveCoord.value = '—'
  if (!isMf.value || instance.status !== 'running' || !instance.bot_id) return
  const seq = ++coordLoadSeq
  try {
    const r = await botApi.getState(instance.bot_id)
    if (seq !== coordLoadSeq) return
    const loc = r.data?.result?.location
    if (loc) {
      liveCoord.value = `x ${Math.round(loc.x)} y ${Math.round(loc.y)} z ${Math.round(loc.z)}`
    }
  } catch {
    /* 坐标获取失败不阻塞抽屉 */
  }
  if (coordTimer) window.clearInterval(coordTimer)
  coordTimer = window.setInterval(async () => {
    if (!selectedInstance.value?.bot_id || !isMf.value) return
    try {
      const r = await botApi.getState(selectedInstance.value.bot_id)
      const loc = r.data?.result?.location
      if (loc) {
        liveCoord.value = `x ${Math.round(loc.x)} y ${Math.round(loc.y)} z ${Math.round(loc.z)}`
      }
    } catch { /* ignore */ }
  }, 5000)
}

function clearMfCoord() {
  coordLoadSeq++
  if (coordTimer) {
    window.clearInterval(coordTimer)
    coordTimer = undefined
  }
}

// Inventory state
const inventoryData = ref<any>(null)
const inventoryLoading = ref(false)
const selectedInstance = ref<MccInstance | null>(null)
const selectedProfileId = ref('')
const lastDiff = ref('')
const sortMode = ref<'name' | 'running'>('running')

const sortedInstances = computed(() => {
  const items = [...engineInstances.value]
  if (sortMode.value === 'name') {
    return items.sort((a, b) => (a.display_name || a.slug).localeCompare(b.display_name || b.slug))
  }
  return items.sort((a, b) => {
    if (a.status === 'running' && b.status !== 'running') return -1
    if (a.status !== 'running' && b.status === 'running') return 1
    return (a.display_name || a.slug).localeCompare(b.display_name || b.slug)
  })
})

const createForm = reactive({
  slug: '',
  display_name: '',
  bot_id: '' as string | null,
  account_profile_id: null as string | null,
  binary_mode: 'symlink' as 'symlink' | 'copy' | 'external',

  mc_username: '',
  mc_server_host: '',
  mc_server_port: 25565,
  mc_version: '26.1',
})

const accountForm = reactive<MccAccountConfig>({
  auth_type: 'offline',
  username: '',
  password_set: false,
  password: '',
  auth_server_url: '',
  auth_api_path: '',
  authlib_injector_path: '',
  mc_server_host: '',
  mc_server_port: 25565,
  mc_version: '26.1',
  mcp_port: 0,
  mcp_auth_token_env: 'MCC_MCP_AUTH_TOKEN',
})

const profileForm = reactive({
  name: '',
  auth_type: 'offline' as MccAuthType,
  username: '',
  password: '',
  auth_server_url: '',
  auth_api_path: '',
  authlib_injector_path: '',
  mc_server_host: '',
  mc_server_port: 25565,
  mc_version: '26.1',
})

const drawerTitle = computed(() => selectedInstance.value ? `Bot · ${selectedInstance.value.display_name || selectedInstance.value.slug}` : 'Bot')

// Look up bot by instance's bot_id
function getBot(instance: MccInstance) {
  if (!instance.bot_id) return null
  return botStore.bots.find(b => b.bot_id === instance.bot_id) || null
}

function instanceBadgeClass(status: string): string {
  if (status === 'running') return 'green'
  if (status === 'error' || status === 'crashed') return 'red'
  if (status === 'starting' || status === 'stopping') return 'yellow'
  return 'green muted'
}

function botStatusDotClass(status: string): string {
  const map: Record<string, string> = { online: 'online', connecting: 'warning', error: 'error', offline: 'offline' }
  return map[status] || 'warning'
}

function botStatusLabel(status: string): string {
  const map: Record<string, string> = { online: 'BOT ONLINE', connecting: 'CONNECTING', error: 'ERROR', offline: 'OFFLINE' }
  return map[status] || 'IDLE'
}

function serverLabel(instance: MccInstance): string {
  if (!instance.mc_server_host) return ''
  return `${instance.mc_server_host}:${instance.mc_server_port}`
}

/** 数字格式化：整数直接显示，小数保留 1 位 */
function fmtNum(v: any): string {
  if (v == null || isNaN(Number(v))) return '--'
  const n = Number(v)
  return Number.isInteger(n) ? String(n) : n.toFixed(1)
}

/** 坐标格式化：x, y, z（四舍五入） */
function fmtPos(loc: any): string {
  if (!loc || loc.x == null) return '--, --, --'
  const f = (v: any) => Math.round(Number(v) || 0)
  return `${f(loc.x)}, ${f(loc.y)}, ${f(loc.z)}`
}

function isBusy(instanceId: string): boolean {
  return !!mccStore.actionLoading[instanceId]
}

async function refreshAll() {
  await Promise.all([mccStore.fetchInstances(), mccStore.fetchProfiles(), botStore.fetchBots()])
}

/**
 * 创建实例。
 *
 * ⚠️ 2026-10-30 审查修复（中等·重复提交 / 失败静默）：
 *   原实现无 `creating` 守卫、无 try/catch —— 双击「创建」会发两次 POST
 *   （产生两个实例）；后端报错时是未捕获 rejection，界面无任何提示、对话框不关。
 */
const creating = ref(false)

async function handleCreate() {
  if (creating.value) return
  if (!createForm.slug.trim()) {
    ElMessage.warning('请输入 slug')
    return
  }
  creating.value = true
  try {
    const payload: any = { ...createForm, bot_engine: engine.value }
    if (!payload.bot_id) delete payload.bot_id
    await mccStore.createInstance(payload)
    showCreate.value = false
    Object.assign(createForm, { slug: '', display_name: '', bot_id: '', account_profile_id: null, binary_mode: 'symlink', mc_username: '', mc_server_host: '', mc_server_port: 25565, mc_version: '26.1' })
    ElMessage.success('实例已创建')
  } catch (e: any) {
    ElMessage.error(errMsg(e, '创建实例失败'))
  } finally {
    creating.value = false
  }
}

async function handleStart(instance: MccInstance) {
  try {
    await mccStore.startInstance(instance.instance_id)
    // 终端历史后台加载，不阻塞启停反馈
    mccStore.fetchTerminalHistory(instance.instance_id).catch(() => {})
    ElMessage.success('启动命令已发送')
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '启动失败，请检查 MCC 程序路径')
  }
}

async function handleStop(instance: MccInstance) {
  try {
    await mccStore.stopInstance(instance.instance_id)
    ElMessage.success('停止命令已发送')
  } catch (e: any) {
    ElMessage.error(errMsg(e, '停止失败'))
  }
}

async function stopAll() {
  try {
    await ElMessageBox.confirm(`确认停止所有 ${engineRunningCount.value} 个运行中的实例？`, '一键停止', { type: 'warning' })
  } catch { return }
  const running = sortedInstances.value.filter(i => i.status === 'running')
  // 并行强制停止：从 N×10s 降到 ~2-3s
  await Promise.all(
    running.map(instance => mccStore.stopInstance(instance.instance_id, true).catch(() => {}))
  )
  ElMessage.success(`已停止 ${running.length} 个实例`)
}

async function forceKillAll() {
  try {
    await ElMessageBox.confirm(
      `将立即强制终止服务器上所有 Bot 进程！\n\n包括：正在运行的实例 + 后端重启后残留的孤儿进程。`,
      '强制终止所有进程',
      { type: 'error', confirmButtonText: '确认终止', cancelButtonText: '取消' },
    )
  } catch { return }
  try {
    const result = await mccStore.killAllInstances()
    ElMessage.success(`已强制终止 ${result.killed} 个进程`)
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '操作失败')
  }
}

// 手动连接已移除（MCP/WS 连接全自动，2026-08-13）；botStore.connectBot 保留供其他入口使用

async function toggleReconnect(instance: MccInstance, event: Event) {
  const checked = (event.target as HTMLInputElement).checked
  try {
    await mccInstanceApi.update(instance.instance_id, { auto_reconnect: checked })
    instance.auto_reconnect = checked
  } catch {
    ElMessage.error('更新失败')
  }
}

/**
 * ⚠️ 2026-10-30 审查修复（中等·未捕获 rejection）：
 *   ElMessageBox.confirm 在用户点「取消」时以 'cancel' reject；
 *   原实现直接 await（无 try/catch）→ 每次取消都产生一条 unhandled rejection。
 */
async function handleRestart(instance: MccInstance) {
  try {
    await ElMessageBox.confirm('配置已保存后通常需要重启 MCC 才会生效，确认重启？', '重启确认', { type: 'warning' })
  } catch {
    return // 用户取消
  }
  await handleStop(instance)
  await handleStart(instance)
}

async function handleDelete(instance: MccInstance) {
  try {
    await ElMessageBox.confirm(`确认删除实例 ${instance.slug}？当前只软删除，不会删除目录文件。`, '删除确认', { type: 'warning' })
  } catch {
    return // 用户取消
  }
  // Also delete associated bot if exists
  const bot = getBot(instance)
  if (bot) {
    try { await botStore.deleteBot(bot.bot_id) }
    catch {
      ElMessage.warning(`实例已删除，但关联 Bot「${bot.bot_id}」删除失败（可能仍在运行），可稍后手动清理`)
    }
  }
  // 实例删除失败必须可见：否则 Bot 已删、实例仍在，列表与实际状态不一致且用户无感
  try {
    await mccStore.deleteInstance(instance.instance_id)
  } catch (e: any) {
    ElMessage.error(errMsg(e, '删除实例失败'))
    return
  }
  ElMessage.success('实例已删除')
}

async function openInstance(instance: MccInstance, tab: 'terminal' | 'account' | 'files') {
  selectedInstance.value = instance
  activeTab.value = tab
  detailOpen.value = true
  await loadActiveTab()
  // MF 实例：抽屉顶部加载并轮询实时坐标
  await setupMfCoord(instance)
}

async function loadActiveTab() {
  if (!selectedInstance.value) return
  if (activeTab.value === 'account') {
    await mccStore.fetchProfiles()
    const data = await mccStore.fetchAccountConfig(selectedInstance.value.instance_id)
    Object.assign(accountForm, { ...data, password: '' })
    selectedProfileId.value = selectedInstance.value.account_profile_id || ''
  }
  if (activeTab.value === 'inventory') {
    fetchInventory()
  }
}

async function handleTabChange() { await loadActiveTab() }

// ── Inventory ──────────────────────────────

async function fetchInventory() {
  if (!selectedInstance.value) return
  const botId = selectedInstance.value.bot_id
  if (!botId) { ElMessage.warning('此实例未绑定 Bot'); return }
  inventoryLoading.value = true
  // 切换实例/引擎时立即清空旧背包，避免新请求返回前仍显示上一个 bot 的物品
  inventoryData.value = null
  try {
    const { data } = await botApi.getInventory(botId)
    inventoryData.value = data
  } catch (e: any) {
    ElMessage.error(errMsg(e, '获取背包失败'))
  } finally { inventoryLoading.value = false }
}

async function handleInventoryAction(payload: { action: string; slot_id: number; inventory_id?: number }) {
  const botId = selectedInstance.value?.bot_id
  if (!botId) { ElMessage.warning('未绑定 Bot'); return }
  try {
    await botApi.inventoryAction(botId, {
      action: payload.action,
      slot_id: payload.slot_id,
      inventory_id: payload.inventory_id ?? 0,
    })
    ElMessage.success('操作完成')
    fetchInventory()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '操作失败'))
  }
}

async function handleInventoryDrop(payload: { item_type: string; count: number; slot?: number }) {
  const botId = selectedInstance.value?.bot_id
  if (!botId) { ElMessage.warning('未绑定 Bot'); return }
  try {
    await botApi.inventoryDrop(botId, {
      item_type: payload.item_type,
      count: payload.count,
      ...(payload.slot !== undefined ? { slot_id: payload.slot } : {}),
    })
    ElMessage.success(`丢弃 ${payload.item_type} ×${payload.count}${payload.slot !== undefined ? `（槽位 ${payload.slot}）` : ''}`)
    fetchInventory()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '丢弃失败'))
  }
}

/** MF：点击快捷栏槽位 → 设置为主手 */
async function handleSelectHotbar(slot: number) {
  const botId = selectedInstance.value?.bot_id
  if (!botId) { ElMessage.warning('未绑定 Bot'); return }
  try {
    await botApi.inventorySelectHotbar(botId, slot)
    ElMessage.success(`已切换到快捷栏槽位 ${slot + 1}`)
    fetchInventory()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '切换手持失败'))
  }
}

/** MF：移动/交换背包槽位 */
async function handleInventoryMove(payload: { slot_id: number; dest_slot_id: number }) {
  const botId = selectedInstance.value?.bot_id
  if (!botId) { ElMessage.warning('未绑定 Bot'); return }
  try {
    await botApi.inventoryMove(botId, {
      slot_id: payload.slot_id,
      dest_slot_id: payload.dest_slot_id,
    })
    ElMessage.success(`已移动槽位 ${payload.slot_id} → ${payload.dest_slot_id}`)
    fetchInventory()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '移动失败'))
  }
}

/** MF：使用物品（吃食物等） */
async function handleInventoryUse(payload: { item_type: string; slot: number }) {
  const botId = selectedInstance.value?.bot_id
  if (!botId) { ElMessage.warning('未绑定 Bot'); return }
  try {
    await botApi.inventoryUse(botId, {
      item_type: payload.item_type,
      slot_id: payload.slot,
    })
    ElMessage.success(`已使用 ${payload.item_type}`)
    fetchInventory()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '使用失败'))
  }
}

async function saveAccountConfig() {
  if (!selectedInstance.value) return
  const result = await mccStore.saveAccountConfig(selectedInstance.value.instance_id, { ...accountForm })
  lastDiff.value = result.diff
  ElMessage.success(result.restart_required ? '配置已保存，建议重启 MCC 生效' : '配置已保存')
}

async function createProfile() {
  if (!profileForm.name || !profileForm.username) {
    ElMessage.warning('请填写模板名和用户名')
    return
  }
  const profile = await mccStore.createProfile({ ...profileForm })
  selectedProfileId.value = profile.profile_id
  showProfileCreate.value = false
  Object.assign(profileForm, { name: '', auth_type: 'offline', username: '', password: '', auth_server_url: '', auth_api_path: '', authlib_injector_path: '', mc_server_host: '', mc_server_port: 25565, mc_version: '26.1' })
  ElMessage.success('账号模板已创建')
}

async function applySelectedProfile() {
  if (!selectedInstance.value || !selectedProfileId.value) return
  const result = await mccStore.applyProfile(selectedInstance.value.instance_id, selectedProfileId.value)
  Object.assign(accountForm, { ...result.config, password: '' })
  lastDiff.value = result.diff
  ElMessage.success('账号模板已应用，建议重启 MCC 生效')
}

watch(detailOpen, (open) => {
  if (!open) {
    selectedInstance.value = null
    clearMfCoord()
  }
})

onMounted(() => refreshAll())

// ── 浏览器→后端延迟指示（详情抽屉坐标旁，每 5s 探测 /api/ping） ──
const latencyMs = ref<number | null>(null)
let latencyTimer: ReturnType<typeof setInterval> | null = null
const latencyCls = computed(() => {
  if (latencyMs.value === null) return 'latency-off'
  if (latencyMs.value < 80) return 'latency-good'
  if (latencyMs.value < 200) return 'latency-mid'
  return 'latency-bad'
})

async function probeLatency() {
  const t0 = performance.now()
  try {
    const resp = await fetch('/api/ping', { cache: 'no-store' })
    if (!resp.ok) throw new Error('bad status')
    await resp.json()
    latencyMs.value = Math.max(0, Math.round(performance.now() - t0))
  } catch {
    latencyMs.value = null
  }
}

onMounted(() => {
  probeLatency()
  latencyTimer = setInterval(probeLatency, 5000)
})
onBeforeUnmount(() => {
  if (latencyTimer) clearInterval(latencyTimer)
  // ⚠️ 2026-10-30 审查修复（中等·定时器泄漏）：
  //   MF 坐标轮询（coordTimer）原先只在「抽屉关闭」时清（watch(detailOpen) → clearMfCoord）；
  //   若用户开着抽屉直接切路由，定时器会常驻并每 5s 继续请求 /mcc-bots/{id}/state。
  clearMfCoord()
})

// 同一组件在 /mcc-instances 与 /mf-instances 间切换时（组件复用、不重新挂载），
// 重新拉取实例列表，确保切换到 MCC 管理时列表立即更新
watch(
  () => route.meta.engine,
  () => {
    detailOpen.value = false
    selectedInstance.value = null
    refreshAll()
  }
)
</script>

<style scoped>
.bots-page { display: flex; flex-direction: column; gap: 24px; }
.page-header { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.page-title { color: var(--text-primary); font-family: var(--font-display); font-size: 24px; font-weight: 400; letter-spacing: -0.6px; margin-bottom: 8px; }
.page-subtitle { color: var(--text-secondary); font-size: 16px; }
.engine-hint { color: var(--text-muted); font-size: 13px; margin-left: 8px; }
.header-actions { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
.instance-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; min-height: 160px; }
.instance-card { display: flex; flex-direction: column; gap: 12px; cursor: pointer; transition: border-color 0.15s; }
.instance-card:hover { border-color: var(--border-active); }
/* 键盘可达（role=button + tabindex=0）：聚焦时必须有可见焦点环，否则键盘用户无法定位 */
.instance-card:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.instance-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.instance-name { color: var(--text-primary); font-weight: bold; font-size: 16px; }
.instance-slug { color: var(--text-muted); font-size: 14px; margin-top: 4px; }
.instance-dir { color: var(--text-muted); font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* Bot status row */
.bot-status-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  min-width: 0; /* 允许子项收缩，长服务器地址 ellipsis 而不撑破卡片 */
}
.status-dot-mini {
  width: 8px; height: 8px;
  flex-shrink: 0;
  border-radius: 50%;
}
.status-dot-mini.online { background: var(--success); box-shadow: 0 0 6px var(--success-bg); }
.status-dot-mini.warning { background: var(--warning); box-shadow: 0 0 6px var(--warning-bg); }
.status-dot-mini.error { background: var(--danger); box-shadow: 0 0 6px var(--danger-bg); }
.status-dot-mini.offline { background: var(--text-muted); }
.bot-status-label { font-family: var(--font-body); font-size: 13px; color: var(--text-secondary); flex-shrink: 0; }
.bot-server { font-size: 13px; color: var(--text-muted); margin-left: auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

/* HP / Food 数字行 */
.bot-bars { display: flex; flex-direction: column; gap: 6px; }
.bar-row { display: flex; align-items: center; gap: 8px; }
.bar-label { font-family: var(--font-mono); font-size: 12px; width: 20px; flex-shrink: 0; }
.bar-label.hp { color: var(--danger); }
.bar-label.fd { color: var(--warning); }
.bar-val { font-size: 13px; color: var(--text-primary); min-width: 26px; }
.bar-pos { font-size: 12px; color: var(--text-secondary); margin-left: auto; white-space: nowrap; min-width: 0; overflow: hidden; text-overflow: ellipsis; }

.actions { display: flex; flex-wrap: wrap; gap: 10px; }
.actions .pixel-btn { padding: 8px 14px; }
.terminal-link { text-decoration: none; display: inline-flex; align-items: center; }
.pixel-btn.outline.active { border-color: var(--green-primary); color: var(--green-primary); background: var(--green-glow); }
.pixel-btn:disabled { opacity: .45; cursor: not-allowed; }
.pixel-badge.muted { opacity: .6; }
.reconnect-toggle { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; padding: 4px 8px; border: 1px solid var(--border-subtle); border-radius: var(--radius-md); background: var(--bg-card); }
.reconnect-toggle input { accent-color: var(--green-primary); }
.toggle-label { font-size: 12px; color: var(--text-secondary); }
.empty-text { grid-column: 1 / -1; color: var(--text-muted); text-align: center; padding: 60px 0; font-size: 18px; }
.detail-panel { height: 100%; display: flex; flex-direction: column; gap: 12px; }
.terminal-meta { display: flex; flex-wrap: wrap; gap: 20px; color: var(--text-secondary); font-size: 14px; margin-bottom: 12px; }
.meta-path { max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.account-toolbar { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; margin-bottom: 16px; }
.account-toolbar .el-select { width: 360px; }
.account-form { max-width: 760px; }

/* ============ RESPONSIVE ============ */
@media (max-width: 1024px) {
  .instance-grid { grid-template-columns: 1fr; }
}
@media (max-width: 768px) {
  .bots-page { gap: 16px; }
  .page-header { flex-direction: column; align-items: stretch; gap: 12px; }
  .page-title { font-size: 14px; }
  .page-subtitle { font-size: 14px; }
  /* 顶部工具按钮：紧凑排列（按内容宽度），不占满 */
  .header-actions { justify-content: flex-start; gap: 8px; }
  .header-actions .pixel-btn { flex: none; padding: 5px 10px; font-size: 12px; min-height: 30px; }
  .instance-name { font-size: 14px; }
  .instance-slug { font-size: 12px; }
  .instance-dir { font-size: 11px; }
  /* 实例卡片紧凑化：缩小间距与按钮 */
  .instance-card { gap: 8px; }
  .instance-head { gap: 8px; }
  .actions { gap: 6px; }
  .actions .pixel-btn { font-size: 12px; padding: 5px 10px; min-height: 32px; }
  .reconnect-toggle { padding: 2px 6px; }
  .bot-status-row { padding: 4px 8px; }
  .account-toolbar { flex-direction: column; align-items: stretch; }
  .account-toolbar .el-select { width: 100%; }
  .account-form { max-width: 100%; }
  .terminal-meta { font-size: 12px; gap: 10px; }
  .live-coord { font-size: 12px; }
  /* 详情抽屉移动端全宽 */
  :deep(.el-drawer) { width: 100% !important; }
}
@media (max-width: 480px) {
  .actions .pixel-btn { flex: none; font-size: 11px; padding: 4px 8px; }
  .header-actions .pixel-btn { font-size: 11px; padding: 4px 8px; }
  .instance-dir { font-size: 10px; }
}

.live-coord { color: var(--success); font-size: 13px; }
/* 延迟指示（详情坐标旁） */
.latency-badge {
  font-size: 12px;
  padding: 1px 8px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  white-space: nowrap;
  user-select: none;
}
/* 延迟指示：改用主题语义 Token（原 #e6a23c/#e34d59 为冷硬 EP 色，深色下过艳） */
.latency-good { color: var(--success); }
.latency-mid { color: var(--warning); }
.latency-bad { color: var(--danger); }
.latency-off { color: var(--text-muted); }
</style>
