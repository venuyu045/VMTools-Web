<template>
  <div class="player-list-page">
    <!-- 顶部头 -->
    <header class="page-header">
      <div>
        <div class="title-row">
          <h2 class="page-title">玩家列表</h2>
          <span class="live-pill">
            <span class="live-dot"></span>
            {{ lastUpdateText ? `更新于 ${lastUpdateText}` : '实时同步中' }}
          </span>
        </div>
        <p class="page-subtitle">通过 BlueMap API 实时追踪在线玩家、挂机状态、Bot 归属、所在领地与区域性能</p>
      </div>
      <div class="header-actions">
        <el-button size="small" :loading="refreshing" @click="manualRefresh">刷新快照</el-button>
      </div>
    </header>

    <!-- 可点击筛选的 KPI 行 -->
    <section class="kpi-grid">
      <button
        type="button"
        class="kpi-card"
        :class="{ active: statusFilter === 'all' }"
        @click="statusFilter = 'all'"
      >
        <span class="kpi-label">全部在线</span>
        <span class="kpi-value" style="color: var(--text-primary)">{{ allPlayers.length }}</span>
        <span class="kpi-sub">真人 {{ humanCount }} · Bot {{ botCount }}</span>
      </button>

      <button
        type="button"
        class="kpi-card"
        :class="{ active: statusFilter === 'active' }"
        @click="statusFilter = 'active'"
      >
        <span class="kpi-label">活跃玩家</span>
        <span class="kpi-value" style="color: var(--success)">{{ activeCount }}</span>
        <span class="kpi-sub">坐标实时变动</span>
      </button>

      <button
        type="button"
        class="kpi-card"
        :class="{ active: statusFilter === 'afk' }"
        @click="statusFilter = 'afk'"
      >
        <span class="kpi-label">挂机玩家</span>
        <span class="kpi-value" style="color: var(--warning)">{{ afkCount }}</span>
        <span class="kpi-sub">长时间无移动</span>
      </button>

      <button
        type="button"
        class="kpi-card"
        :class="{ active: statusFilter === 'bot' }"
        @click="statusFilter = 'bot'"
      >
        <span class="kpi-label">在线 Bot</span>
        <span class="kpi-value" style="color: var(--info)">{{ botCount }}</span>
        <span class="kpi-sub">{{ botOwnerCount }} 个归属组</span>
      </button>
    </section>

    <!-- 工具栏：搜索 / 维度筛选 / 视图切换 -->
    <section class="toolbar-card">
      <div class="toolbar-row">
        <el-input
          v-model="keyword"
          placeholder="搜索玩家名、领地、所有者、区域或 Bot 归属…"
          clearable
          class="search-input"
        />

        <div class="seg-tabs" role="tablist" aria-label="视图模式">
          <button class="seg-btn" :class="{ active: viewMode === 'group' }" @click="viewMode = 'group'">分组视图</button>
          <button class="seg-btn" :class="{ active: viewMode === 'table' }" @click="viewMode = 'table'">表格视图</button>
        </div>
      </div>

      <div class="filter-row">
        <div class="chip-group">
          <button
            class="chip-btn"
            :class="{ active: worldFilter === 'all' }"
            @click="worldFilter = 'all'"
          >
            全部维度 ({{ allPlayers.length }})
          </button>
          <button
            v-for="w in worldStats"
            :key="w.world"
            class="chip-btn"
            :class="{ active: worldFilter === w.world }"
            @click="worldFilter = w.world"
          >
            <span class="chip-dot" :style="{ background: w.color }"></span>
            {{ w.label }} ({{ w.count }})
          </button>
        </div>

        <el-button
          v-if="hasActiveFilter"
          size="small"
          text
          type="primary"
          @click="resetFilters"
        >
          清空筛选
        </el-button>
      </div>

      <!-- 维度分布进度条 -->
      <div v-if="worldStats.length > 0" class="world-bar">
        <div
          v-for="w in worldStats"
          :key="w.world"
          class="world-bar-seg"
          :style="{ width: `${w.pct}%`, background: w.color }"
          :title="`${w.label}: ${w.count} 人 (${w.pct}%)`"
        ></div>
      </div>
    </section>

    <!-- 在线玩家主区 -->
    <section class="panel-card">
      <div class="panel-header">
        <h3 class="panel-title">
          当前匹配
          <span class="count-badge">{{ filteredPlayers.length }}</span>
        </h3>
        <span class="panel-hint">点击任意玩家查看详情、复制坐标或 TPA 指令</span>
      </div>

      <div v-if="filteredPlayers.length === 0" class="empty-box">
        {{ allPlayers.length === 0 ? '暂无在线玩家' : '没有符合筛选条件的玩家' }}
      </div>

      <!-- 分组视图 -->
      <div v-else-if="viewMode === 'group'" class="player-groups">
        <div v-if="groupedActive.length" class="group-block">
          <div class="group-label">
            <span class="status-dot dot-active"></span>
            活跃玩家
            <span class="group-count">{{ groupedActive.length }}</span>
          </div>
          <div class="player-tags">
            <PlayerTag
              v-for="p in groupedActive"
              :key="p.uuid"
              :player="p"
              @select="openDetail"
            />
          </div>
        </div>

        <div v-if="groupedAfk.length" class="group-block">
          <div class="group-label">
            <span class="status-dot dot-afk"></span>
            挂机玩家
            <span class="group-count">{{ groupedAfk.length }}</span>
          </div>
          <div class="player-tags">
            <PlayerTag
              v-for="p in groupedAfk"
              :key="p.uuid"
              :player="p"
              @select="openDetail"
            />
          </div>
        </div>

        <div v-if="groupedBots.length" class="group-block">
          <div class="group-label">
            <span class="status-dot dot-bot"></span>
            Bot
            <span class="group-count">{{ groupedBotsCount }}</span>
          </div>
          <div v-for="g in groupedBots" :key="g.owner" class="bot-subgroup">
            <div class="bot-owner-label">
              {{ g.label }}
              <span class="group-count">{{ g.players.length }}</span>
            </div>
            <div class="player-tags">
              <PlayerTag
                v-for="p in g.players"
                :key="p.uuid"
                :player="p"
                @select="openDetail"
              />
            </div>
          </div>
        </div>
      </div>

      <!-- 表格视图 -->
      <div v-else class="table-wrap">
        <table class="player-table">
          <thead>
            <tr>
              <th @click="toggleSort('name')" class="sortable">
                玩家 <span class="sort-ind">{{ sortInd('name') }}</span>
              </th>
              <th>状态</th>
              <th @click="toggleSort('world')" class="sortable">
                维度 <span class="sort-ind">{{ sortInd('world') }}</span>
              </th>
              <th>坐标</th>
              <th>所在领地</th>
              <th @click="toggleSort('tps')" class="sortable">
                TPS <span class="sort-ind">{{ sortInd('tps') }}</span>
              </th>
              <th @click="toggleSort('mspt')" class="sortable">
                MSPT <span class="sort-ind">{{ sortInd('mspt') }}</span>
              </th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="p in sortedPlayers" :key="p.uuid" @click="openDetail(p)" class="table-row">
              <td>
                <div class="name-cell">
                  <span class="avatar-badge" :style="{ background: avatarColor(p.name) }">
                    {{ p.name.slice(0, 1).toUpperCase() }}
                  </span>
                  <span class="cell-player-name">{{ p.name }}</span>
                  <span v-if="p.foreign" class="foreign-pill">跨服</span>
                </div>
              </td>
              <td>
                <span class="status-pill" :class="playerStatusClass(p)">
                  {{ playerStatusLabel(p) }}
                </span>
              </td>
              <td>
                <span class="world-pill" :class="'world-' + p.world">
                  {{ playerStore.getWorldLabel(p.world) }}
                </span>
              </td>
              <td class="mono cell-muted" @click.stop>
                <button
                  v-if="p.position"
                  type="button"
                  class="coord-btn"
                  title="点击复制坐标"
                  @click="copyText(formatCoords(p), '已复制坐标')"
                >
                  {{ formatCoords(p) }}
                </button>
                <span v-else>--</span>
              </td>
              <td>
                <div v-if="p.residence" class="res-cell">
                  <span class="res-name">{{ p.residence.name }}</span>
                  <span class="res-owner">{{ p.residence.owner }}</span>
                </div>
                <span v-else class="cell-muted">无主之地</span>
              </td>
              <td class="mono" :class="tpsClass(p.region?.tps ?? null)">
                {{ p.region?.tps != null ? p.region.tps.toFixed(1) : '--' }}
              </td>
              <td class="mono" :class="msptClass(p.region?.mspt ?? null)">
                {{ p.region?.mspt != null ? `${p.region.mspt.toFixed(1)}ms` : '--' }}
              </td>
              <td @click.stop>
                <el-button size="small" text type="primary" @click="copyText(`/tpa ${p.name}`, `已复制 /tpa ${p.name}`)">
                  复制 TPA
                </el-button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 上下线事件 -->
    <section class="panel-card">
      <div class="panel-header">
        <div class="events-title-wrap">
          <h3 class="panel-title">上下线事件</h3>
          <span class="count-badge muted">{{ filteredEvents.length }}</span>
        </div>
        <div class="events-controls">
          <el-input
            v-model="eventKeyword"
            placeholder="按玩家名筛选事件…"
            clearable
            size="small"
            class="event-search"
          />
          <div class="seg-tabs small">
            <button class="seg-btn" :class="{ active: eventFilter === 'all' }" @click="eventFilter = 'all'">全部</button>
            <button class="seg-btn" :class="{ active: eventFilter === 'join' }" @click="eventFilter = 'join'">上线</button>
            <button class="seg-btn" :class="{ active: eventFilter === 'leave' }" @click="eventFilter = 'leave'">离线</button>
          </div>
        </div>
      </div>

      <div v-if="filteredEvents.length === 0" class="empty-box">
        {{ playerStore.events.length === 0 ? '暂无上下线事件' : '没有匹配的事件记录' }}
      </div>
      <div v-else class="event-list">
        <div
          v-for="(ev, i) in filteredEvents.slice(0, 200)"
          :key="i"
          class="event-item"
          :class="ev.event"
        >
          <span class="event-time mono">{{ fmtApiTime(ev.time) }}</span>
          <span class="event-dot" :class="ev.event === 'join' ? 'dot-active' : 'dot-leave'"></span>
          <button
            type="button"
            class="event-name-btn"
            title="点击仅看该玩家的上下线记录"
            @click="eventKeyword = eventKeyword === ev.name ? '' : ev.name"
          >
            {{ ev.name }}
          </button>
          <span class="event-action">{{ ev.event === 'join' ? '上线了' : '离线了' }}</span>
          <span v-if="ev.world" class="event-world">{{ playerStore.getWorldLabel(ev.world) }}</span>
          <span v-if="ev.residence?.name" class="event-res">@ {{ ev.residence.name }}</span>
        </div>
      </div>
    </section>

    <!-- 玩家详情弹窗（触控/手机端同样友好） -->
    <el-dialog
      v-model="detailVisible"
      :title="selectedPlayer ? selectedPlayer.name : '玩家详情'"
      width="440px"
      destroy-on-close
    >
      <div v-if="selectedPlayer" class="detail-body">
        <div class="detail-top">
          <span class="detail-avatar" :style="{ background: avatarColor(selectedPlayer.name) }">
            {{ selectedPlayer.name.slice(0, 1).toUpperCase() }}
          </span>
          <div class="detail-id-info">
            <div class="detail-name-line">
              <span class="detail-name">{{ selectedPlayer.name }}</span>
              <span class="status-pill" :class="playerStatusClass(selectedPlayer)">
                {{ playerStatusLabel(selectedPlayer) }}
              </span>
            </div>
            <div class="detail-sub">
              <span>{{ playerStore.getWorldLabel(selectedPlayer.world) }}</span>
              <span v-if="selectedPlayer.foreign"> · 跨服</span>
            </div>
          </div>
        </div>

        <div class="detail-grid">
          <div class="detail-box">
            <span class="detail-label">当前坐标</span>
            <span class="detail-val mono">
              {{ selectedPlayer.position ? formatCoords(selectedPlayer) : '--' }}
            </span>
          </div>
          <div class="detail-box">
            <span class="detail-label">所在领地</span>
            <span class="detail-val">
              {{ selectedPlayer.residence?.name || '无主之地' }}
            </span>
            <span v-if="selectedPlayer.residence" class="detail-extra">
              主人：{{ selectedPlayer.residence.owner }}
              <template v-if="selectedPlayer.residence.area"> · 面积 {{ selectedPlayer.residence.area }}</template>
            </span>
          </div>
        </div>

        <div v-if="selectedPlayer.region" class="detail-region">
          <div class="detail-label">所在区域：{{ selectedPlayer.region.label }}</div>
          <div class="region-stats-grid">
            <div class="r-stat">
              <span>TPS</span>
              <strong :class="tpsClass(selectedPlayer.region.tps)">
                {{ selectedPlayer.region.tps != null ? selectedPlayer.region.tps.toFixed(1) : '--' }}
              </strong>
            </div>
            <div class="r-stat">
              <span>MSPT</span>
              <strong :class="msptClass(selectedPlayer.region.mspt)">
                {{ selectedPlayer.region.mspt != null ? `${selectedPlayer.region.mspt.toFixed(1)}ms` : '--' }}
              </strong>
            </div>
            <div class="r-stat">
              <span>实体</span>
              <strong>{{ selectedPlayer.region.entities ?? '--' }}</strong>
            </div>
            <div class="r-stat">
              <span>区块</span>
              <strong>{{ selectedPlayer.region.chunks ?? '--' }}</strong>
            </div>
          </div>
        </div>

        <div class="detail-actions">
          <el-button
            v-if="selectedPlayer.position"
            size="small"
            @click="copyText(formatCoords(selectedPlayer), '已复制坐标')"
          >
            复制坐标
          </el-button>
          <el-button
            type="primary"
            size="small"
            @click="copyText(`/tpa ${selectedPlayer.name}`, `已复制 /tpa ${selectedPlayer.name}`)"
          >
            复制 /tpa 指令
          </el-button>
        </div>
      </div>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { useOnlinePlayersStore, type OnlinePlayer } from '@/stores/onlinePlayers'
import PlayerTag from '@/components/PlayerTag.vue'
import { fmtApiTime } from '@/utils/time'

const playerStore = useOnlinePlayersStore()

const refreshing = ref(false)
const keyword = ref('')
const statusFilter = ref<'all' | 'active' | 'afk' | 'bot'>('all')
const worldFilter = ref<string>('all')
const viewMode = ref<'group' | 'table'>('group')
const sortKey = ref<'name' | 'world' | 'tps' | 'mspt'>('name')
const sortAsc = ref(true)

const eventFilter = ref<'all' | 'join' | 'leave'>('all')
const eventKeyword = ref('')

const detailVisible = ref(false)
const selectedPlayer = ref<OnlinePlayer | null>(null)

const allPlayers = computed(() => playerStore.players)
const humanCount = computed(() => playerStore.humanPlayers.length)
const activeCount = computed(() => playerStore.humanActive.length)
const afkCount = computed(() => playerStore.humanAfk.length)
const botCount = computed(() => playerStore.botTotal)
const botOwnerCount = computed(() => playerStore.botGroups.length)

const lastUpdateText = computed(() => {
  if (!playerStore.lastUpdate) return ''
  return new Date(playerStore.lastUpdate).toLocaleTimeString('zh-CN', { hour12: false })
})

const hasActiveFilter = computed(
  () => keyword.value.trim() !== '' || statusFilter.value !== 'all' || worldFilter.value !== 'all'
)

const worldStats = computed(() => {
  const map = new Map<string, number>()
  for (const p of allPlayers.value) {
    const key = p.world || 'world'
    map.set(key, (map.get(key) || 0) + 1)
  }
  const total = allPlayers.value.length || 1
  const colors: Record<string, string> = {
    world: 'var(--success)',
    world_nether: 'var(--danger)',
    world_the_end: 'var(--chart-6)',
  }
  return Array.from(map.entries())
    .sort((a, b) => b[1] - a[1])
    .map(([world, count]) => ({
      world,
      label: playerStore.getWorldLabel(world),
      count,
      pct: Math.max(4, Math.round((count / total) * 100)),
      color: colors[world] || 'var(--chart-2)',
    }))
})

function matchesQuery(p: OnlinePlayer, q: string): boolean {
  if (!q) return true
  return (
    p.name.toLowerCase().includes(q)
    || (p.bot_owner || '').toLowerCase().includes(q)
    || (p.residence?.name || '').toLowerCase().includes(q)
    || (p.residence?.owner || '').toLowerCase().includes(q)
    || (p.region?.label || '').toLowerCase().includes(q)
  )
}

const filteredPlayers = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  return allPlayers.value.filter(p => {
    if (statusFilter.value === 'active' && (p.bot_owner || p.afk)) return false
    if (statusFilter.value === 'afk' && (p.bot_owner || !p.afk)) return false
    if (statusFilter.value === 'bot' && !p.bot_owner) return false
    if (worldFilter.value !== 'all' && (p.world || 'world') !== worldFilter.value) return false
    return matchesQuery(p, q)
  })
})

const groupedActive = computed(() => filteredPlayers.value.filter(p => !p.bot_owner && !p.afk))
const groupedAfk = computed(() => filteredPlayers.value.filter(p => !p.bot_owner && p.afk))

const groupedBots = computed(() => {
  const map = new Map<string, OnlinePlayer[]>()
  for (const p of filteredPlayers.value) {
    if (!p.bot_owner) continue
    const owner = p.bot_owner
    if (!map.has(owner)) map.set(owner, [])
    map.get(owner)!.push(p)
  }
  return Array.from(map.entries()).map(([owner, players]) => ({
    owner,
    label: owner === '其他' ? '其他 bot' : `${owner} 的 bot`,
    players,
  }))
})

const groupedBotsCount = computed(() => groupedBots.value.reduce((s, g) => s + g.players.length, 0))

const sortedPlayers = computed(() => {
  const list = [...filteredPlayers.value]
  const dir = sortAsc.value ? 1 : -1
  return list.sort((a, b) => {
    if (sortKey.value === 'world') {
      return (a.world || '').localeCompare(b.world || '') * dir
    }
    if (sortKey.value === 'tps') {
      return ((a.region?.tps ?? -1) - (b.region?.tps ?? -1)) * dir
    }
    if (sortKey.value === 'mspt') {
      return ((a.region?.mspt ?? 9999) - (b.region?.mspt ?? 9999)) * dir
    }
    return a.name.localeCompare(b.name) * dir
  })
})

const filteredEvents = computed(() => {
  const q = eventKeyword.value.trim().toLowerCase()
  return playerStore.events.filter(ev => {
    if (eventFilter.value !== 'all' && ev.event !== eventFilter.value) return false
    if (q && !ev.name.toLowerCase().includes(q)) return false
    return true
  })
})

function toggleSort(key: 'name' | 'world' | 'tps' | 'mspt') {
  if (sortKey.value === key) sortAsc.value = !sortAsc.value
  else {
    sortKey.value = key
    sortAsc.value = key === 'name' || key === 'world' || key === 'mspt'
  }
}

function sortInd(key: 'name' | 'world' | 'tps' | 'mspt'): string {
  if (sortKey.value !== key) return ''
  return sortAsc.value ? '↑' : '↓'
}

function resetFilters() {
  keyword.value = ''
  statusFilter.value = 'all'
  worldFilter.value = 'all'
}

function playerStatusClass(p: OnlinePlayer): string {
  if (p.bot_owner) return 'is-bot'
  if (p.afk) return 'is-afk'
  return 'is-active'
}

function playerStatusLabel(p: OnlinePlayer): string {
  if (p.bot_owner) return `Bot · ${p.bot_owner}`
  if (p.afk) return '挂机'
  return '活跃'
}

function formatCoords(p: OnlinePlayer): string {
  if (!p.position) return '--'
  return `${Math.round(p.position.x)} ${Math.round(p.position.y)} ${Math.round(p.position.z)}`
}

function tpsClass(tps: number | null): string {
  if (tps === null) return 'cell-muted'
  if (tps >= 19.5) return 'perf-good'
  if (tps >= 17) return 'perf-warn'
  return 'perf-bad'
}

function msptClass(mspt: number | null): string {
  if (mspt === null) return 'cell-muted'
  if (mspt <= 30) return 'perf-good'
  if (mspt <= 45) return 'perf-warn'
  return 'perf-bad'
}

const AVATAR_COLORS = [
  'var(--chart-1)',
  'var(--chart-2)',
  'var(--chart-3)',
  'var(--chart-5)',
  'var(--chart-6)',
]

function avatarColor(name: string): string {
  let hash = 0
  for (let i = 0; i < name.length; i++) hash = (hash * 31 + name.charCodeAt(i)) | 0
  return AVATAR_COLORS[Math.abs(hash) % AVATAR_COLORS.length]
}

function openDetail(p: OnlinePlayer) {
  selectedPlayer.value = p
  detailVisible.value = true
}

async function copyText(text: string, msg: string) {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success(msg)
  } catch {
    // 兼容非 HTTPS 或权限受限环境
    const ta = document.createElement('textarea')
    ta.value = text
    document.body.appendChild(ta)
    ta.select()
    document.execCommand('copy')
    document.body.removeChild(ta)
    ElMessage.success(msg)
  }
}

async function manualRefresh() {
  if (refreshing.value) return
  refreshing.value = true
  try {
    const { data } = await api.get('/bluemap/players')
    if (Array.isArray(data?.players)) {
      playerStore.setPlayers(data.players)
      ElMessage.success(`已刷新（${data.players.length} 人在线）`)
    }
  } catch {
    ElMessage.error('刷新失败，请稍后重试')
  } finally {
    refreshing.value = false
  }
}
</script>

<style scoped>
.player-list-page {
  max-width: 1180px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.page-title {
  margin: 0;
  color: var(--text-primary);
  font-family: var(--font-display);
  font-size: 24px;
  font-weight: 400;
  letter-spacing: -0.6px;
}

.live-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-secondary);
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: 999px;
  padding: 3px 10px;
}

.live-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--success);
  box-shadow: 0 0 0 3px var(--success-bg);
}

.page-subtitle {
  margin: 6px 0 0;
  color: var(--text-secondary);
  font-size: 13px;
}

/* KPI 筛选卡片 */
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

.kpi-card {
  border: 1px solid var(--border-subtle);
  background: var(--bg-card);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  cursor: pointer;
  text-align: left;
  font-family: inherit;
  transition: border-color 150ms var(--ease-out), transform 150ms var(--ease-out);
}

.kpi-card:hover {
  border-color: var(--accent);
  transform: translateY(-1px);
}

.kpi-card.active {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.kpi-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
}

.kpi-value {
  font-family: var(--font-display);
  font-size: 26px;
  font-weight: 400;
  line-height: 1.1;
  font-variant-numeric: tabular-nums;
}

.kpi-sub {
  font-size: 12px;
  color: var(--text-muted);
}

/* 工具栏 */
.toolbar-card {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.toolbar-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.search-input {
  flex: 1;
  min-width: 220px;
  max-width: 440px;
}

.filter-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.chip-group {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.chip-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--border-default);
  background: var(--bg-card);
  color: var(--text-secondary);
  border-radius: 999px;
  padding: 4px 11px;
  font-size: 12px;
  font-family: inherit;
  cursor: pointer;
  transition: all 150ms var(--ease-out);
}

.chip-btn:hover {
  border-color: var(--accent);
  color: var(--text-primary);
}

.chip-btn.active {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}

.chip-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
}

.world-bar {
  height: 6px;
  border-radius: 999px;
  overflow: hidden;
  display: flex;
  gap: 2px;
  background: var(--bg-hover);
}

.world-bar-seg {
  height: 100%;
  transition: width 250ms var(--ease-out);
}

/* 切换 tabs */
.seg-tabs {
  display: inline-flex;
  background: var(--bg-hover);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  padding: 2px;
  gap: 2px;
}

.seg-btn {
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-size: 12px;
  padding: 4px 10px;
  border-radius: calc(var(--radius-md) - 2px);
  cursor: pointer;
  font-family: inherit;
}

.seg-btn.active {
  background: var(--bg-card);
  color: var(--accent);
  font-weight: 600;
  box-shadow: var(--shadow-sm);
}

/* 主面板 */
.panel-card {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  padding: 16px 18px;
}

.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}

.panel-title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--text-primary);
  display: flex;
  align-items: center;
  gap: 8px;
}

.count-badge {
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 12px;
  padding: 1px 8px;
  border-radius: 999px;
}

.count-badge.muted {
  background: var(--bg-hover);
  color: var(--text-muted);
}

.panel-hint {
  font-size: 12px;
  color: var(--text-muted);
}

.empty-box {
  padding: 24px;
  text-align: center;
  color: var(--text-muted);
  font-size: 13px;
}

/* 分组视图 */
.player-groups {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.group-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.group-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
  display: flex;
  align-items: center;
  gap: 7px;
}

.group-count {
  font-size: 11px;
  color: var(--text-muted);
}

.status-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.dot-active { background: var(--success); }
.dot-afk { background: var(--warning); }
.dot-bot { background: var(--info); }
.dot-leave { background: var(--text-muted); }

.bot-subgroup {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-left: 14px;
  border-left: 2px solid var(--border-subtle);
}

.bot-owner-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
  display: flex;
  align-items: center;
  gap: 6px;
}

.player-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

/* 表格视图 */
.table-wrap {
  overflow-x: auto;
}

.player-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.player-table th {
  text-align: left;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
  padding: 8px 10px;
  border-bottom: 1px solid var(--border-subtle);
  white-space: nowrap;
}

.player-table th.sortable {
  cursor: pointer;
  user-select: none;
}

.player-table th.sortable:hover {
  color: var(--accent);
}

.sort-ind {
  color: var(--accent);
  margin-left: 2px;
}

.player-table td {
  padding: 9px 10px;
  border-bottom: 1px solid var(--border-subtle);
  vertical-align: middle;
}

.table-row {
  cursor: pointer;
  transition: background-color 150ms var(--ease-out);
}

.table-row:hover {
  background: var(--bg-hover);
}

.name-cell {
  display: flex;
  align-items: center;
  gap: 8px;
}

.avatar-badge {
  width: 24px;
  height: 24px;
  border-radius: 6px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  font-size: 12px;
  font-weight: 700;
  flex-shrink: 0;
}

.cell-player-name {
  font-weight: 600;
  color: var(--text-primary);
}

.foreign-pill {
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 999px;
  background: var(--bg-hover);
  color: var(--text-muted);
}

.status-pill {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  white-space: nowrap;
}

.status-pill.is-active { background: var(--success-bg); color: var(--success); }
.status-pill.is-afk { background: var(--warning-bg); color: var(--warning); }
.status-pill.is-bot { background: var(--info-bg); color: var(--info); }

.world-pill {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  white-space: nowrap;
}

.world-world { background: var(--success-bg); color: var(--success); }
.world-world_nether { background: var(--warning-bg); color: var(--warning); }
.world-world_the_end { background: var(--info-bg); color: var(--info); }

.coord-btn {
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-family: inherit;
  font-size: 12px;
  cursor: pointer;
  padding: 2px 4px;
  border-radius: 4px;
}

.coord-btn:hover {
  background: var(--accent-soft);
  color: var(--accent);
}

.res-cell {
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.res-name {
  color: var(--text-primary);
  font-weight: 500;
}

.res-owner {
  font-size: 11px;
  color: var(--text-muted);
}

.cell-muted { color: var(--text-muted); }
.perf-good { color: var(--success); font-weight: 600; }
.perf-warn { color: var(--warning); font-weight: 600; }
.perf-bad { color: var(--danger); font-weight: 600; }

/* 上下线事件 */
.events-title-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
}

.events-controls {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.event-search {
  width: 170px;
}

.event-list {
  max-height: 460px;
  overflow-y: auto;
}

.event-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 0;
  font-size: 13px;
  border-bottom: 1px solid var(--border-subtle);
}

.event-item:last-child {
  border-bottom: none;
}

.event-item.leave {
  opacity: 0.72;
}

.event-time {
  color: var(--text-muted);
  font-size: 11px;
  min-width: 132px;
}

.event-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}

.event-name-btn {
  border: none;
  background: transparent;
  padding: 0;
  font-weight: 600;
  color: var(--text-primary);
  font-family: inherit;
  font-size: 13px;
  cursor: pointer;
}

.event-name-btn:hover {
  color: var(--accent);
}

.event-action { color: var(--text-secondary); }
.event-world { font-size: 11px; color: var(--text-muted); }
.event-res { font-size: 11px; color: var(--text-muted); }

/* 详情弹窗 */
.detail-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.detail-top {
  display: flex;
  align-items: center;
  gap: 12px;
}

.detail-avatar {
  width: 44px;
  height: 44px;
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  font-size: 20px;
  font-weight: 700;
  flex-shrink: 0;
}

.detail-id-info {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.detail-name-line {
  display: flex;
  align-items: center;
  gap: 8px;
}

.detail-name {
  font-size: 17px;
  font-weight: 600;
  color: var(--text-primary);
}

.detail-sub {
  font-size: 12px;
  color: var(--text-muted);
}

.detail-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.detail-box {
  background: var(--bg-hover);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.detail-label {
  font-size: 12px;
  color: var(--text-secondary);
  font-weight: 600;
}

.detail-val {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.detail-extra {
  font-size: 11px;
  color: var(--text-muted);
}

.detail-region {
  background: var(--bg-hover);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.region-stats-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}

.r-stat {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 12px;
  color: var(--text-muted);
}

.r-stat strong {
  font-size: 14px;
  color: var(--text-primary);
}

.detail-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

/* 响应式 */
@media (max-width: 900px) {
  .kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 600px) {
  .kpi-card { padding: 12px; }
  .kpi-value { font-size: 22px; }
  .detail-grid { grid-template-columns: minmax(0, 1fr); }
  .region-stats-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .event-time { min-width: 0; }
  .event-item { flex-wrap: wrap; gap: 5px; }
}
</style>
