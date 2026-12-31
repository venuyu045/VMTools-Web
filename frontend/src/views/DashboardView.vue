<template>
  <div class="dashboard">
    <!-- 顶部概览头 -->
    <header class="dash-hero">
      <div class="hero-left">
        <div class="hero-title-row">
          <h2 class="hero-title">仪表盘</h2>
          <span class="live-pill">
            <span class="live-dot"></span>
            {{ lastSyncLabel ? `更新于 ${lastSyncLabel}` : '实时同步中' }}
          </span>
        </div>
        <p class="hero-subtitle">实时总览服务器玩家、Bot 运行状态、仓库库存与最新 Mod 动态</p>
      </div>
      <div class="hero-actions">
        <el-button size="small" :loading="refreshing" @click="refreshAll(true)">刷新数据</el-button>
        <router-link to="/player-tracking" class="el-button el-button--small hero-link">玩家列表</router-link>
        <router-link to="/warehouse-status" class="el-button el-button--primary el-button--small hero-link">查仓库</router-link>
      </div>
    </header>

    <!-- 快捷入口栏 -->
    <section class="quick-strip" aria-label="快捷入口">
      <router-link
        v-for="entry in quickEntries"
        :key="entry.path"
        :to="entry.path"
        class="quick-chip"
      >
        <span class="quick-dot" :style="{ background: entry.color }"></span>
        <span>{{ entry.label }}</span>
      </router-link>
    </section>

    <!-- 核心 KPI 行 -->
    <section class="kpi-grid">
      <router-link to="/player-tracking" class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">在线玩家</span>
          <span class="kpi-tag info">实时</span>
        </div>
        <div class="kpi-value" style="color: var(--chart-2)">{{ localPlayerCount }}</div>
        <div class="kpi-sub">
          活跃 {{ playerStore.humanActive.length }} · 挂机 {{ playerStore.humanAfk.length }} · Bot {{ playerStore.botTotal }}
        </div>
      </router-link>

      <router-link to="/mf-status" class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">在线 Bot</span>
          <span class="kpi-tag success">MCC + MF</span>
        </div>
        <div class="kpi-value" style="color: var(--chart-1)">
          {{ statValue(botLoading && !hasBotData, combinedOnlineBots) }}
          <span v-if="combinedTotalBots > 0" class="kpi-denom">/ {{ combinedTotalBots }}</span>
        </div>
        <div class="kpi-sub">
          MCC {{ mccOnlineCount }}/{{ mccItems.length }} · MF {{ mfOnlineCount }}/{{ mfItems.length }}
        </div>
      </router-link>

      <router-link to="/warehouse-status" class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">仓库总库存</span>
          <span class="kpi-tag accent">{{ warehouseStore.warehouses.length }} 仓</span>
        </div>
        <div class="kpi-value" style="color: var(--chart-3)">
          {{ statValue(warehouseStore.loading && warehouseStore.warehouses.length === 0, fmtBigNum(totalItems)) }}
        </div>
        <div class="kpi-sub">{{ totalContainers.toLocaleString() }} 个容器已记录</div>
      </router-link>

      <router-link to="/miaomiao" class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">{{ regionPerf ? '区域性能 (均值)' : '妙妙地图数据' }}</span>
          <span
            class="kpi-tag"
            :class="regionPerf ? regionPerf.healthClass : 'muted'"
          >
            {{ regionPerf ? regionPerf.healthLabel : '实时' }}
          </span>
        </div>
        <template v-if="regionPerf">
          <div class="kpi-value" :style="{ color: regionPerf.valueColor }">
            {{ regionPerf.avgTps.toFixed(1) }}
            <span class="kpi-denom">TPS</span>
          </div>
          <div class="kpi-sub">
            MSPT {{ regionPerf.avgMspt.toFixed(1) }}ms · {{ playerStore.regions.length }} 区域 · {{ playerStore.residences.length }} 领地
          </div>
        </template>
        <template v-else>
          <div class="kpi-value" style="color: var(--chart-6)">{{ playerStore.residences.length }}</div>
          <div class="kpi-sub">{{ playerStore.regions.length }} 区域 · {{ playerStore.markers.length }} 标记</div>
        </template>
      </router-link>

      <router-link to="/mods" class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">最新 Mod</span>
          <span class="kpi-tag accent">{{ primaryMod ? primaryMod.loader || 'Fabric' : '下载' }}</span>
        </div>
        <div class="kpi-value" style="color: var(--chart-5)">
          {{ primaryMod?.latest_version ? `v${primaryMod.latest_version.replace(/^v/i, '')}` : '--' }}
        </div>
        <div class="kpi-sub">
          {{ primaryMod ? `${primaryMod.name.split(' ')[0]} · MC ${primaryMod.mc_version || '-'}` : '点击前往 Mod 页' }}
        </div>
      </router-link>
    </section>

    <!-- 主内容双栏 -->
    <div class="content-grid">
      <!-- 左主栏 -->
      <div class="main-col">
        <!-- 在线玩家态势 -->
        <section class="panel-card">
          <div class="panel-header">
            <div class="panel-title-wrap">
              <h3 class="panel-title">在线玩家态势</h3>
              <div class="mini-badges">
                <span class="mini-badge ok">活跃 {{ playerStore.humanActive.length }}</span>
                <span class="mini-badge warn">挂机 {{ playerStore.humanAfk.length }}</span>
                <span class="mini-badge info">Bot {{ playerStore.botTotal }}</span>
              </div>
            </div>
            <router-link to="/player-tracking" class="view-all">查看全部 →</router-link>
          </div>

          <div v-if="localPlayerCount === 0" class="empty-box">暂无在线玩家</div>
          <template v-else>
            <!-- 维度占比条 -->
            <div v-if="worldDistribution.length > 0" class="world-bar-wrap">
              <div class="world-bar">
                <div
                  v-for="w in worldDistribution"
                  :key="w.world"
                  class="world-bar-seg"
                  :style="{ width: `${w.pct}%`, background: w.color }"
                  :title="`${w.label}: ${w.count} 人 (${w.pct}%)`"
                ></div>
              </div>
              <div class="world-legend">
                <span v-for="w in worldDistribution" :key="w.world" class="legend-item">
                  <span class="legend-dot" :style="{ background: w.color }"></span>
                  {{ w.label }} {{ w.count }}
                </span>
              </div>
            </div>

            <!-- 分维度玩家标签 -->
            <div class="world-groups">
              <div v-for="(list, world) in playerStore.byWorld" :key="world" class="world-group">
                <div class="world-label">
                  <span>{{ playerStore.getWorldLabel(world as string) }}</span>
                  <span class="world-count">{{ list.length }}</span>
                </div>
                <div class="player-tags">
                  <span
                    v-for="p in list"
                    :key="p.uuid"
                    class="player-chip"
                    :class="{ afk: p.afk, bot: !!p.bot_owner }"
                    :title="playerTooltip(p)"
                  >
                    <span class="player-dot"></span>
                    {{ p.name }}
                  </span>
                </div>
              </div>
            </div>
          </template>
        </section>

        <!-- Bot 运行概览（MCC / MF 合并视图） -->
        <section class="panel-card">
          <div class="panel-header">
            <div class="panel-title-wrap">
              <h3 class="panel-title">Bot 运行概览</h3>
              <div class="seg-tabs" role="tablist">
                <button
                  v-for="tab in botTabs"
                  :key="tab.key"
                  class="seg-btn"
                  :class="{ active: activeBotTab === tab.key }"
                  @click="activeBotTab = tab.key"
                >
                  {{ tab.label }} ({{ tab.count }})
                </button>
              </div>
            </div>
            <div class="header-links">
              <router-link to="/mcc-status" class="view-all">MCC →</router-link>
              <router-link to="/mf-status" class="view-all">MF →</router-link>
            </div>
          </div>

          <div v-if="botOverviewLoading && filteredBots.length === 0" class="empty-box">正在加载 Bot 状态…</div>
          <div v-else-if="filteredBots.length === 0" class="empty-box">当前筛选下暂无 Bot</div>
          <div v-else class="bot-list">
            <div v-for="bot in filteredBots.slice(0, 8)" :key="`${bot.engine}-${bot.bot_id}`" class="bot-row">
              <span class="bot-status-dot" :class="bot.status"></span>
              <div class="bot-main">
                <div class="bot-name-line">
                  <span class="bot-name">{{ bot.name || bot.bot_id }}</span>
                  <span class="engine-badge" :class="bot.engine">{{ bot.engine === 'mineflayer' ? 'MF' : 'MCC' }}</span>
                  <span v-if="bot.nearest_residence?.label" class="bot-loc">@ {{ bot.nearest_residence.label }}</span>
                </div>
                <div v-if="bot.current_task?.name" class="bot-task-line">
                  <span class="bot-task-name">{{ bot.current_task.name }}</span>
                  <div v-if="bot.current_task.progress != null" class="bot-task-bar">
                    <el-progress
                      :percentage="Math.min(100, Math.max(0, Math.round(bot.current_task.progress)))"
                      :stroke-width="5"
                      :show-text="false"
                    />
                  </div>
                  <span v-if="bot.current_task.progress != null" class="bot-task-pct">
                    {{ Math.round(bot.current_task.progress) }}%
                  </span>
                </div>
                <div v-else class="bot-task-idle">
                  {{ bot.status === 'online' ? '空闲待命' : '离线' }}
                </div>
              </div>
              <div class="bot-vitals" v-if="bot.status === 'online' && (bot.current_health != null || bot.current_food != null)">
                <span v-if="bot.current_health != null" class="vital hp" title="生命值">♥ {{ Math.round(bot.current_health) }}</span>
                <span v-if="bot.current_food != null" class="vital food" title="饱食度">🍗 {{ Math.round(bot.current_food) }}</span>
              </div>
              <span v-else class="bot-id">{{ bot.bot_id }}</span>
            </div>
            <div v-if="filteredBots.length > 8" class="more-hint">
              还有 {{ filteredBots.length - 8 }} 个 Bot，前往 MCC / MF 状态页查看全部
            </div>
          </div>
        </section>

        <!-- Mod 动态与芒果导航（打通新页面） -->
        <section class="panel-card">
          <div class="panel-header">
            <h3 class="panel-title">Mod 动态与芒果导航</h3>
            <div class="header-links">
              <router-link to="/mods" class="view-all">我的 Mod →</router-link>
              <router-link to="/mango-links" class="view-all">芒果链接 →</router-link>
            </div>
          </div>

          <div v-if="latestAnnouncement || primaryMod" class="mod-spotlight">
            <div class="mod-spot-head">
              <div class="mod-spot-title-row">
                <el-tag v-if="latestAnnouncement?.pinned" size="small" type="warning" effect="dark">置顶</el-tag>
                <span class="mod-spot-title">
                  {{ latestAnnouncement?.title || primaryMod?.name }}
                </span>
                <el-tag
                  v-if="latestAnnouncement?.version || primaryMod?.latest_version"
                  size="small"
                  type="success"
                  effect="plain"
                >
                  v{{ (latestAnnouncement?.version || primaryMod?.latest_version || '').replace(/^v/i, '') }}
                </el-tag>
              </div>
              <span v-if="latestAnnouncement?.published_at" class="spot-time">
                {{ fmtRelative(latestAnnouncement.published_at) }}
              </span>
            </div>

            <p class="mod-spot-excerpt">
              {{ spotlightText }}
            </p>

            <div class="mod-spot-actions">
              <a
                v-if="primaryMod?.download_url"
                :href="primaryMod.download_url"
                target="_blank"
                rel="noopener noreferrer"
                class="el-button el-button--primary el-button--small spot-btn"
              >
                下载 {{ primaryMod.name.split(' ')[0] }}
                <template v-if="primaryMod.file_size"> ({{ primaryMod.file_size }})</template>
              </a>
              <router-link to="/mods" class="el-button el-button--small spot-btn">
                查看完整公告
              </router-link>
            </div>
          </div>
          <div v-else class="empty-box">暂无 Mod 公告</div>

          <div v-if="mangoLinks.length > 0" class="mango-links-strip">
            <span class="strip-label">芒果常用：</span>
            <a
              v-for="link in mangoLinks.slice(0, 6)"
              :key="link.id"
              :href="link.url"
              target="_blank"
              rel="noopener noreferrer"
              class="mango-link-chip"
              :title="link.description || link.url"
            >
              {{ link.title }} ↗
            </a>
          </div>
        </section>
      </div>

      <!-- 右侧栏 -->
      <aside class="side-col">
        <!-- 仓库库存榜单 -->
        <section class="panel-card">
          <div class="panel-header">
            <h3 class="panel-title">仓库库存榜单</h3>
            <router-link to="/warehouse-status" class="view-all">查看全部 →</router-link>
          </div>
          <div v-if="topWarehouses.length === 0" class="empty-box">暂无仓库数据</div>
          <div v-else class="wh-list">
            <router-link
              v-for="w in topWarehouses"
              :key="w.warehouse_id"
              :to="`/warehouse-status/${w.warehouse_id}`"
              class="wh-row"
            >
              <div class="wh-top-line">
                <span class="wh-name">{{ w.name || w.warehouse_id.slice(0, 8) }}</span>
                <span class="wh-count">{{ fmtBigNum(w.total_items || 0) }}</span>
              </div>
              <div class="wh-bar-track">
                <div class="wh-bar-fill" :style="{ width: `${warehouseShare(w.total_items || 0)}%` }"></div>
              </div>
              <div class="wh-meta-line">
                <span>{{ (w.container_count || 0).toLocaleString() }} 容器</span>
                <span>{{ w.last_scan_time ? fmtRelative(w.last_scan_time) : '未扫描' }}</span>
              </div>
            </router-link>
            <div v-if="warehouseStore.warehouses.length > 6" class="more-hint">
              还有 {{ warehouseStore.warehouses.length - 6 }} 个仓库
            </div>
          </div>
        </section>

        <!-- 最近上下线事件 -->
        <section class="panel-card">
          <div class="panel-header">
            <h3 class="panel-title">最近上下线</h3>
            <div class="seg-tabs small">
              <button class="seg-btn" :class="{ active: eventFilter === 'all' }" @click="eventFilter = 'all'">全部</button>
              <button class="seg-btn" :class="{ active: eventFilter === 'join' }" @click="eventFilter = 'join'">上线</button>
              <button class="seg-btn" :class="{ active: eventFilter === 'leave' }" @click="eventFilter = 'leave'">离线</button>
            </div>
          </div>
          <div v-if="filteredEvents.length === 0" class="empty-box">暂无匹配事件</div>
          <div v-else class="event-list">
            <div
              v-for="(ev, i) in filteredEvents.slice(0, 12)"
              :key="i"
              class="event-item"
              :class="ev.event"
            >
              <span class="event-icon">{{ ev.event === 'join' ? '▲' : '▼' }}</span>
              <span class="event-name">{{ ev.name }}</span>
              <span class="event-action">{{ ev.event === 'join' ? '上线' : '离线' }}</span>
              <span v-if="ev.world" class="event-world">{{ playerStore.getWorldLabel(ev.world) }}</span>
              <span class="event-time">{{ fmtEventTime(ev.time) }}</span>
            </div>
          </div>
        </section>

        <!-- 建造任务进度（仅管理员及以上加载与显示，避免访客/普通用户触发 401/403） -->
        <section v-if="authStore.isAdmin" class="panel-card">
          <div class="panel-header">
            <h3 class="panel-title">建造任务</h3>
            <router-link to="/map-art-tasks" class="view-all">管理 →</router-link>
          </div>
          <div v-if="mapArtStore.loading && mapArtStore.tasks.length === 0" class="empty-box">加载中…</div>
          <div v-else-if="mapArtStore.tasks.length === 0" class="empty-box">暂无建造任务</div>
          <div v-else class="build-list">
            <div class="mini-badges build-summary">
              <span class="mini-badge ok">建造中 {{ mapArtStore.runningTasks.length }}</span>
              <span class="mini-badge warn">已暂停 {{ mapArtStore.pausedTasks.length }}</span>
              <span class="mini-badge muted">共 {{ mapArtStore.tasks.length }}</span>
            </div>
            <div v-for="t in mapArtStore.tasks.slice(0, 4)" :key="t.task_id" class="build-row">
              <div class="build-head">
                <span class="build-name">{{ t.name }}</span>
                <span class="build-status" :class="t.status">{{ statusLabel(t.status) }}</span>
              </div>
              <el-progress
                :percentage="buildPct(t)"
                :stroke-width="6"
                :status="t.status === 'completed' ? 'success' : undefined"
              />
              <div class="build-meta">{{ (t.placed_blocks || 0).toLocaleString() }} / {{ (t.total_blocks || 0).toLocaleString() }} 方块</div>
            </div>
          </div>
        </section>
      </aside>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import api from '@/api/client'
import { communityApi, type MangoLinkItem, type ModAnnouncementItem, type ModItem } from '@/api/community'
import { useAuthStore } from '@/stores/auth'
import { useBotStore } from '@/stores/bot'
import { useWarehouseStore } from '@/stores/warehouse'
import { useOnlinePlayersStore, type OnlinePlayer } from '@/stores/onlinePlayers'
import { useMapArtStore } from '@/stores/mapArt'
import { fmtBigNum } from '@/utils/format'
import { parseApiDate } from '@/utils/time'

interface BotOverviewItem {
  bot_id: string
  name: string
  status: string
  mc_username: string
  current_health: number | null
  current_food: number | null
  nearest_residence: { label: string } | null
  current_task: { name: string; progress: number | null } | null
  engine: 'mcc' | 'mineflayer'
}

const authStore = useAuthStore()
const botStore = useBotStore()
const warehouseStore = useWarehouseStore()
const playerStore = useOnlinePlayersStore()
const mapArtStore = useMapArtStore()

const refreshing = ref(false)
const lastSyncLabel = ref('')
const botOverviewLoading = ref(false)
const mccItems = ref<BotOverviewItem[]>([])
const mfItems = ref<BotOverviewItem[]>([])
const activeBotTab = ref<'all' | 'mcc' | 'mineflayer'>('all')
const eventFilter = ref<'all' | 'join' | 'leave'>('all')

const mods = ref<ModItem[]>([])
const announcements = ref<ModAnnouncementItem[]>([])
const mangoLinks = ref<MangoLinkItem[]>([])

const quickEntries = computed(() => {
  const base = [
    { path: '/player-tracking', label: '玩家列表', color: 'var(--chart-2)' },
    { path: '/miaomiao', label: '妙妙工具', color: 'var(--chart-6)' },
    { path: '/warehouse-status', label: '仓库状态', color: 'var(--chart-3)' },
    { path: '/mcc-status', label: 'MCC 状态', color: 'var(--chart-1)' },
    { path: '/mf-status', label: 'MF 状态', color: 'var(--success)' },
    { path: '/mango-links', label: '芒果链接', color: 'var(--warning)' },
    { path: '/mods', label: '我的 Mod', color: 'var(--accent)' },
  ]
  if (authStore.isAdmin) {
    base.push(
      { path: '/tasks', label: '调度中心', color: 'var(--info)' },
      { path: '/warehouses', label: '仓库管理', color: 'var(--chart-3)' },
      { path: '/map-art-tasks', label: '地图画建造', color: 'var(--chart-5)' },
    )
  }
  return base
})

const localPlayerCount = computed(() => playerStore.players.filter(p => !p.foreign).length)
const totalItems = computed(() => warehouseStore.warehouses.reduce((sum, w) => sum + (w.total_items || 0), 0))
const totalContainers = computed(() => warehouseStore.warehouses.reduce((sum, w) => sum + (w.container_count || 0), 0))

const mccOnlineCount = computed(() => mccItems.value.filter(b => b.status === 'online').length)
const mfOnlineCount = computed(() => mfItems.value.filter(b => b.status === 'online').length)
const hasBotData = computed(() => mccItems.value.length > 0 || mfItems.value.length > 0 || botStore.bots.length > 0)
const botLoading = computed(() => botOverviewLoading.value || botStore.loading)

const combinedTotalBots = computed(() => {
  const fromOverview = mccItems.value.length + mfItems.value.length
  return fromOverview > 0 ? fromOverview : botStore.bots.length
})
const combinedOnlineBots = computed(() => {
  if (mccItems.value.length + mfItems.value.length > 0) {
    return mccOnlineCount.value + mfOnlineCount.value
  }
  return botStore.onlineCount
})

const allOverviewBots = computed(() => {
  const merged = [...mccItems.value, ...mfItems.value]
  // 在线优先，再按名称排序
  return merged.sort((a, b) => {
    const ao = a.status === 'online' ? 0 : 1
    const bo = b.status === 'online' ? 0 : 1
    if (ao !== bo) return ao - bo
    return (a.name || a.bot_id).localeCompare(b.name || b.bot_id)
  })
})

const botTabs = computed(() => [
  { key: 'all' as const, label: '全部', count: allOverviewBots.value.length },
  { key: 'mcc' as const, label: 'MCC', count: mccItems.value.length },
  { key: 'mineflayer' as const, label: 'MF', count: mfItems.value.length },
])

const filteredBots = computed(() => {
  if (activeBotTab.value === 'all') return allOverviewBots.value
  return allOverviewBots.value.filter(b => b.engine === activeBotTab.value)
})

const worldDistribution = computed(() => {
  const entries = Object.entries(playerStore.byWorld)
  const total = entries.reduce((sum, [, list]) => sum + list.length, 0)
  if (total === 0) return []
  const colors: Record<string, string> = {
    world: 'var(--success)',
    world_nether: 'var(--danger)',
    world_the_end: 'var(--chart-6)',
  }
  return entries.map(([world, list]) => ({
    world,
    label: playerStore.getWorldLabel(world),
    count: list.length,
    pct: Math.max(4, Math.round((list.length / total) * 100)),
    color: colors[world] || 'var(--chart-2)',
  }))
})

const regionPerf = computed(() => {
  const list = playerStore.regions.filter(r => r.tps != null && r.mspt != null && (r.tps ?? 0) > 0)
  if (list.length === 0) return null
  const avgTps = list.reduce((s, r) => s + (r.tps || 0), 0) / list.length
  const avgMspt = list.reduce((s, r) => s + (r.mspt || 0), 0) / list.length
  if (avgTps >= 18.5 && avgMspt < 35) {
    return { avgTps, avgMspt, healthLabel: '流畅', healthClass: 'success', valueColor: 'var(--success)' }
  }
  if (avgTps >= 15 && avgMspt < 55) {
    return { avgTps, avgMspt, healthLabel: '一般', healthClass: 'warn', valueColor: 'var(--warning)' }
  }
  return { avgTps, avgMspt, healthLabel: '偏慢', healthClass: 'danger', valueColor: 'var(--danger)' }
})

const topWarehouses = computed(() => {
  return [...warehouseStore.warehouses]
    .sort((a, b) => (b.total_items || 0) - (a.total_items || 0))
    .slice(0, 6)
})

const maxWarehouseItems = computed(() => {
  const max = topWarehouses.value.reduce((m, w) => Math.max(m, w.total_items || 0), 0)
  return max > 0 ? max : 1
})

function warehouseShare(count: number): number {
  if (count <= 0) return 0
  return Math.max(4, Math.round((count / maxWarehouseItems.value) * 100))
}

const filteredEvents = computed(() => {
  if (eventFilter.value === 'all') return playerStore.events
  return playerStore.events.filter(ev => ev.event === eventFilter.value)
})

const primaryMod = computed(() => mods.value[0] || null)
const latestAnnouncement = computed(() => announcements.value[0] || null)

const spotlightText = computed(() => {
  const raw = latestAnnouncement.value?.content || primaryMod.value?.summary || ''
  const compact = raw.replace(/\s+/g, ' ').trim()
  return compact.length > 140 ? compact.slice(0, 140) + '…' : compact
})

function statValue(loading: boolean, value: number | string): string {
  return loading ? '--' : String(value)
}

function playerTooltip(p: OnlinePlayer): string {
  const parts = [p.name]
  if (p.bot_owner) parts.push(`Bot (${p.bot_owner})`)
  else if (p.afk) parts.push('挂机中')
  else parts.push('活跃')
  if (p.residence?.name) parts.push(`领地: ${p.residence.name}`)
  if (p.position) {
    parts.push(`坐标: ${Math.round(p.position.x)}, ${Math.round(p.position.y)}, ${Math.round(p.position.z)}`)
  }
  return parts.join(' · ')
}

function buildPct(t: { placed_blocks?: number; total_blocks?: number }): number {
  const total = t.total_blocks || 0
  if (!total) return 0
  return Math.min(100, Math.round(((t.placed_blocks || 0) / total) * 100))
}

function statusLabel(s: string): string {
  return {
    draft: '草稿',
    pending: '待启动',
    running: '建造中',
    paused: '已暂停',
    completed: '已完成',
    failed: '失败',
    cancelled: '已取消',
  }[s] ?? s
}

function fmtEventTime(ts: number): string {
  const d = new Date(ts)
  const pad = (n: number) => String(n).padStart(2, '0')
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`
  return d.toDateString() === new Date().toDateString()
    ? hm
    : `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`
}

function fmtRelative(iso: string): string {
  const dt = parseApiDate(iso)
  if (!dt) return iso
  const diffSec = Math.floor((Date.now() - dt.getTime()) / 1000)
  if (diffSec < 60) return '刚刚'
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)} 分钟前`
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} 小时前`
  return `${Math.floor(diffSec / 86400)} 天前`
}

async function fetchBotOverviews() {
  botOverviewLoading.value = true
  try {
    const [mccRes, mfRes] = await Promise.allSettled([
      api.get('/mcc-bots/status/overview?engine=mcc'),
      api.get('/mcc-bots/status/overview?engine=mineflayer'),
    ])
    if (mccRes.status === 'fulfilled') {
      mccItems.value = (mccRes.value.data?.items || []).map((i: any) => ({ ...i, engine: 'mcc' as const }))
    }
    if (mfRes.status === 'fulfilled') {
      mfItems.value = (mfRes.value.data?.items || []).map((i: any) => ({ ...i, engine: 'mineflayer' as const }))
    }
  } finally {
    botOverviewLoading.value = false
  }
}

async function fetchCommunity() {
  const [mRes, aRes, lRes] = await Promise.allSettled([
    communityApi.listMods(),
    communityApi.listAnnouncements(),
    communityApi.listMangoLinks(),
  ])
  if (mRes.status === 'fulfilled') mods.value = mRes.value.data.items || []
  if (aRes.status === 'fulfilled') announcements.value = aRes.value.data.items || []
  if (lRes.status === 'fulfilled') mangoLinks.value = lRes.value.data.items || []
}

function stampSyncTime() {
  const d = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  lastSyncLabel.value = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

async function refreshAll(includeCommunity = false) {
  if (refreshing.value) return
  refreshing.value = true
  try {
    const jobs: Promise<any>[] = [
      botStore.fetchBots(),
      warehouseStore.fetchWarehouses(),
      fetchBotOverviews(),
    ]
    if (includeCommunity) {
      jobs.push(fetchCommunity())
    }
    if (authStore.isAdmin) {
      jobs.push(mapArtStore.fetchTasks())
    }
    await Promise.allSettled(jobs)
    stampSyncTime()
  } finally {
    refreshing.value = false
  }
}

watch(
  () => authStore.isAdmin,
  (isAdmin) => {
    if (isAdmin) {
      mapArtStore.fetchTasks().catch(() => {})
    }
  }
)

let interval: ReturnType<typeof setInterval> | undefined

onMounted(async () => {
  await refreshAll(true)
  interval = setInterval(() => {
    const jobs: Promise<any>[] = [
      botStore.fetchBots(),
      fetchBotOverviews(),
    ]
    if (authStore.isAdmin) jobs.push(mapArtStore.fetchTasks())
    Promise.allSettled(jobs).then(stampSyncTime)
  }, 10000)
})

onBeforeUnmount(() => {
  if (interval) clearInterval(interval)
})
</script>

<style scoped>
.dashboard {
  max-width: 1280px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 18px;
}

/* 顶部概览头 */
.dash-hero {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.hero-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.hero-title {
  margin: 0;
  font-family: var(--font-display);
  font-size: 26px;
  font-weight: 400;
  letter-spacing: -0.6px;
  color: var(--text-primary);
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

.hero-subtitle {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--text-secondary);
}

.hero-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.hero-link {
  text-decoration: none;
}

/* 快捷入口栏 */
.quick-strip {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.quick-chip {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 6px 12px;
  border-radius: var(--radius-md);
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  color: var(--text-secondary);
  font-size: 13px;
  font-weight: 500;
  text-decoration: none;
  transition: border-color 150ms var(--ease-out), color 150ms var(--ease-out), background-color 150ms var(--ease-out);
}

.quick-chip:hover {
  border-color: var(--accent);
  color: var(--text-primary);
  background: var(--bg-hover);
}

.quick-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}

/* KPI 卡片行 */
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 14px;
}

.kpi-card {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  text-decoration: none;
  color: inherit;
  transition: border-color 150ms var(--ease-out), transform 150ms var(--ease-out);
}

.kpi-card:hover {
  border-color: var(--accent);
  transform: translateY(-1px);
}

.kpi-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.kpi-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
}

.kpi-tag {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  white-space: nowrap;
}

.kpi-tag.info { background: var(--info-bg); color: var(--info); }
.kpi-tag.success { background: var(--success-bg); color: var(--success); }
.kpi-tag.accent { background: var(--accent-soft); color: var(--accent); }
.kpi-tag.warn { background: var(--warning-bg); color: var(--warning); }
.kpi-tag.danger { background: var(--danger-bg, var(--warning-bg)); color: var(--danger); }
.kpi-tag.muted { background: var(--bg-hover); color: var(--text-muted); }

.kpi-value {
  font-family: var(--font-display);
  font-size: 28px;
  font-weight: 400;
  letter-spacing: -0.9px;
  line-height: 1.1;
  font-variant-numeric: tabular-nums;
}

.kpi-denom {
  font-size: 14px;
  color: var(--text-muted);
  margin-left: 3px;
  letter-spacing: 0;
}

.kpi-sub {
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* 主双栏 */
.content-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 360px;
  gap: 18px;
  align-items: start;
}

.main-col,
.side-col {
  display: flex;
  flex-direction: column;
  gap: 18px;
  min-width: 0;
}

.panel-card {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  padding: 18px 20px;
}

.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}

.panel-title-wrap {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.panel-title {
  margin: 0;
  font-family: var(--font-display);
  font-size: 17px;
  font-weight: 400;
  color: var(--text-primary);
}

.header-links {
  display: flex;
  align-items: center;
  gap: 12px;
}

.view-all {
  font-size: 12px;
  color: var(--accent);
  text-decoration: none;
  opacity: 0.85;
  transition: opacity 150ms var(--ease-out);
}

.view-all:hover {
  opacity: 1;
}

.empty-box {
  color: var(--text-muted);
  font-size: 13px;
  text-align: center;
  padding: 20px 10px;
}

.more-hint {
  font-size: 12px;
  color: var(--text-muted);
  text-align: center;
  padding-top: 8px;
}

.mini-badges {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.mini-badge {
  font-size: 11px;
  padding: 1px 8px;
  border-radius: 999px;
}

.mini-badge.ok { background: var(--success-bg); color: var(--success); }
.mini-badge.warn { background: var(--warning-bg); color: var(--warning); }
.mini-badge.info { background: var(--info-bg); color: var(--info); }
.mini-badge.muted { background: var(--bg-hover); color: var(--text-muted); }

/* 玩家态势 */
.world-bar-wrap {
  margin-bottom: 14px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.world-bar {
  height: 8px;
  border-radius: 999px;
  overflow: hidden;
  display: flex;
  gap: 2px;
  background: var(--bg-hover);
}

.world-bar-seg {
  height: 100%;
  transition: width 300ms var(--ease-out);
}

.world-legend {
  display: flex;
  gap: 14px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--text-secondary);
}

.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.legend-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.world-groups {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.world-label {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
  margin-bottom: 6px;
}

.world-count {
  font-size: 11px;
  color: var(--text-muted);
}

.player-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.player-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  padding: 3px 9px;
  border-radius: 999px;
  background: var(--success-bg);
  color: var(--text-primary);
  border: 1px solid transparent;
}

.player-chip .player-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--success);
}

.player-chip.afk {
  background: var(--warning-bg);
}

.player-chip.afk .player-dot {
  background: var(--warning);
}

.player-chip.bot {
  background: var(--info-bg);
}

.player-chip.bot .player-dot {
  background: var(--info);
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
  padding: 3px 9px;
  border-radius: calc(var(--radius-md) - 2px);
  cursor: pointer;
  transition: background-color 150ms var(--ease-out), color 150ms var(--ease-out);
}

.seg-btn.active {
  background: var(--bg-card);
  color: var(--accent);
  font-weight: 600;
  box-shadow: var(--shadow-sm);
}

/* Bot 概览 */
.bot-list {
  display: flex;
  flex-direction: column;
}

.bot-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 0;
  border-bottom: 1px solid var(--border-subtle);
}

.bot-row:last-child {
  border-bottom: none;
}

.bot-status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
  background: var(--text-muted);
}

.bot-status-dot.online { background: var(--success); }
.bot-status-dot.error { background: var(--danger); }

.bot-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.bot-name-line {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.bot-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.engine-badge {
  font-size: 10px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 4px;
}

.engine-badge.mcc { background: var(--accent-soft); color: var(--accent); }
.engine-badge.mineflayer { background: var(--info-bg); color: var(--info); }

.bot-loc {
  font-size: 12px;
  color: var(--text-muted);
}

.bot-task-line {
  display: flex;
  align-items: center;
  gap: 8px;
}

.bot-task-name {
  font-size: 12px;
  color: var(--text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 220px;
}

.bot-task-bar {
  width: 80px;
  flex-shrink: 0;
}

.bot-task-pct {
  font-size: 11px;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
}

.bot-task-idle {
  font-size: 12px;
  color: var(--text-muted);
}

.bot-vitals {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--text-secondary);
  flex-shrink: 0;
  font-variant-numeric: tabular-nums;
}

.vital.hp { color: var(--danger); }
.vital.food { color: var(--warning); }

.bot-id {
  font-size: 11px;
  color: var(--text-muted);
  flex-shrink: 0;
}

/* Mod 动态与芒果导航 */
.mod-spotlight {
  background: var(--bg-hover);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.mod-spot-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.mod-spot-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.mod-spot-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.spot-time {
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
}

.mod-spot-excerpt {
  margin: 0;
  font-size: 13px;
  line-height: 1.55;
  color: var(--text-secondary);
}

.mod-spot-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.spot-btn {
  text-decoration: none;
}

.mango-links-strip {
  margin-top: 12px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.strip-label {
  font-size: 12px;
  color: var(--text-muted);
}

.mango-link-chip {
  font-size: 12px;
  color: var(--accent);
  background: var(--accent-soft);
  padding: 3px 10px;
  border-radius: 999px;
  text-decoration: none;
  transition: opacity 150ms var(--ease-out);
}

.mango-link-chip:hover {
  opacity: 0.85;
}

/* 仓库库存榜单 */
.wh-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.wh-row {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 8px 10px;
  border-radius: var(--radius-md);
  text-decoration: none;
  color: inherit;
  border: 1px solid transparent;
  transition: background-color 150ms var(--ease-out), border-color 150ms var(--ease-out);
}

.wh-row:hover {
  background: var(--bg-hover);
  border-color: var(--border-subtle);
}

.wh-top-line {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.wh-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.wh-count {
  font-size: 13px;
  font-weight: 600;
  color: var(--accent);
  font-variant-numeric: tabular-nums;
}

.wh-bar-track {
  height: 5px;
  background: var(--bg-hover);
  border-radius: 999px;
  overflow: hidden;
}

.wh-bar-fill {
  height: 100%;
  background: var(--chart-3);
  border-radius: 999px;
  transition: width 300ms var(--ease-out);
}

.wh-meta-line {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11px;
  color: var(--text-muted);
}

/* 上下线事件 */
.event-list {
  display: flex;
  flex-direction: column;
}

.event-item {
  display: flex;
  align-items: center;
  gap: 7px;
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

.event-item.join .event-icon { color: var(--success); }
.event-item.leave .event-icon { color: var(--text-muted); }

.event-icon { font-size: 10px; }
.event-name { font-weight: 600; color: var(--text-primary); }
.event-action { color: var(--text-secondary); font-size: 12px; }
.event-world { font-size: 11px; color: var(--text-muted); }
.event-time { margin-left: auto; font-size: 11px; color: var(--text-muted); font-variant-numeric: tabular-nums; }

/* 建造任务 */
.build-summary {
  margin-bottom: 10px;
}

.build-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.build-row {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.build-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.build-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.build-status {
  font-size: 11px;
  padding: 1px 8px;
  border-radius: 999px;
  flex-shrink: 0;
}

.build-status.running { background: var(--accent-soft); color: var(--accent); }
.build-status.completed { background: var(--success-bg); color: var(--success); }
.build-status.paused { background: var(--warning-bg); color: var(--warning); }
.build-status.cancelled, .build-status.draft, .build-status.pending { background: var(--info-bg); color: var(--info); }

.build-meta {
  font-size: 11px;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
}

/* 响应式 */
@media (max-width: 1200px) {
  .kpi-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@media (max-width: 1024px) {
  .content-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 768px) {
  .dashboard { gap: 14px; }
  .kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
  }
  .kpi-card { padding: 14px; }
  .kpi-value { font-size: 22px; }
  .panel-card { padding: 14px 16px; }
}

@media (max-width: 480px) {
  .kpi-grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .hero-title { font-size: 22px; }
}
</style>
