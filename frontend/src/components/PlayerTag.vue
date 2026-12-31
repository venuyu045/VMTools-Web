<template>
  <el-popover placement="top" :width="280" trigger="hover" :show-after="260">
    <template #reference>
      <button
        type="button"
        class="player-tag"
        :class="tagStatusClass"
        @click="$emit('select', player)"
      >
        <span class="status-dot"></span>
        <span class="player-name">{{ player.name }}</span>
        <span class="world-badge" :class="'world-' + player.world">{{ worldLabel(player.world) }}</span>
        <span v-if="player.foreign" class="foreign-badge">跨服</span>
      </button>
    </template>
    <div class="player-popover">
      <div class="pop-header">
        <span class="pop-title">{{ player.name }}</span>
        <span class="pop-status" :class="tagStatusClass">{{ statusText }}</span>
      </div>
      <div class="pop-section" v-if="player.residence">
        <span class="pop-label">所在领地</span>
        <span class="pop-value">{{ player.residence.name }}</span>
        <span class="pop-sub">所有者: {{ player.residence.owner }}</span>
      </div>
      <div class="pop-section" v-else>
        <span class="pop-label">所在领地</span>
        <span class="pop-none">无主之地</span>
      </div>
      <div class="pop-divider"></div>
      <div class="pop-section" v-if="player.region">
        <span class="pop-label">区域性能 · {{ player.region.label }}</span>
        <div class="pop-stats">
          <div class="pop-stat"><span>TPS</span><span :class="tpsClass(player.region.tps)">{{ player.region.tps ?? '--' }}</span></div>
          <div class="pop-stat"><span>MSPT</span><span :class="msptClass(player.region.mspt)">{{ player.region.mspt ?? '--' }}ms</span></div>
          <div class="pop-stat"><span>实体</span><span>{{ player.region.entities ?? '--' }}</span></div>
          <div class="pop-stat"><span>区块</span><span>{{ player.region.chunks ?? '--' }}</span></div>
          <div class="pop-stat"><span>区域内玩家</span><span>{{ player.region.players_in_region ?? '--' }}</span></div>
        </div>
      </div>
      <div class="pop-divider" v-if="player.position"></div>
      <div class="pop-section" v-if="player.position">
        <span class="pop-label">坐标</span>
        <span class="pop-sub">{{ player.position.x.toFixed(0) }}, {{ player.position.y.toFixed(0) }}, {{ player.position.z.toFixed(0) }}</span>
      </div>
      <div class="pop-tip">点击查看详情与快捷复制</div>
    </div>
  </el-popover>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { OnlinePlayer } from '@/stores/onlinePlayers'

const props = defineProps<{
  player: OnlinePlayer
}>()

defineEmits<{
  select: [player: OnlinePlayer]
}>()

const WORLD_LABELS: Record<string, string> = {
  world: '主世界',
  world_nether: '地狱',
  world_the_end: '末地',
}

const tagStatusClass = computed(() => {
  if (props.player.bot_owner) return 'is-bot'
  if (props.player.afk) return 'is-afk'
  return 'is-active'
})

const statusText = computed(() => {
  if (props.player.bot_owner) return `Bot · ${props.player.bot_owner}`
  if (props.player.afk) return '挂机中'
  return '活跃'
})

function worldLabel(world: string): string {
  return WORLD_LABELS[world] || world
}

function tpsClass(tps: number | null): string {
  if (tps === null) return ''
  if (tps >= 19.5) return 'perf-good'
  if (tps >= 17) return 'perf-warn'
  return 'perf-bad'
}

function msptClass(mspt: number | null): string {
  if (mspt === null) return ''
  if (mspt <= 30) return 'perf-good'
  if (mspt <= 45) return 'perf-warn'
  return 'perf-bad'
}
</script>

<style scoped>
.player-tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 999px;
  border: 1px solid var(--border-subtle);
  background: var(--bg-card);
  color: var(--text-primary);
  font-size: 13px;
  font-family: inherit;
  cursor: pointer;
  transition: border-color 150ms var(--ease-out), background-color 150ms var(--ease-out), transform 150ms var(--ease-out);
}
.player-tag:hover {
  border-color: var(--accent);
  background: var(--bg-hover);
  transform: translateY(-1px);
}
.status-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}
.player-tag.is-active .status-dot { background: var(--success); }
.player-tag.is-afk .status-dot { background: var(--warning); }
.player-tag.is-bot .status-dot { background: var(--info); }

.player-name { font-weight: 600; }
.world-badge {
  font-size: 10px;
  line-height: 1.1;
  padding: 2px 6px;
  border-radius: 999px;
  font-weight: 500;
}
.world-world { background: var(--success-bg); color: var(--success); }
.world-world_nether { background: var(--warning-bg); color: var(--warning); }
.world-world_the_end { background: var(--info-bg); color: var(--info); }
.foreign-badge {
  font-size: 10px;
  padding: 2px 5px;
  border-radius: 999px;
  background: var(--bg-hover);
  color: var(--text-muted);
}

.player-popover { font-size: 13px; }
.pop-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}
.pop-title { font-weight: 600; color: var(--text-primary); }
.pop-status { font-size: 11px; padding: 1px 7px; border-radius: 999px; }
.pop-status.is-active { background: var(--success-bg); color: var(--success); }
.pop-status.is-afk { background: var(--warning-bg); color: var(--warning); }
.pop-status.is-bot { background: var(--info-bg); color: var(--info); }

.pop-section { margin-bottom: 8px; }
.pop-label { display: block; font-weight: 600; margin-bottom: 4px; font-size: 12px; color: var(--text-secondary); }
.pop-value { font-size: 14px; font-weight: 600; }
.pop-sub { display: block; color: var(--text-muted); font-size: 12px; margin-top: 2px; }
.pop-none { color: var(--text-muted); font-style: italic; }
.pop-divider { height: 1px; background: var(--border-subtle); margin: 8px 0; }
.pop-stats { display: grid; grid-template-columns: 1fr 1fr; gap: 4px 8px; }
.pop-stat { display: flex; justify-content: space-between; font-size: 12px; color: var(--text-secondary); }
.pop-stat span:last-child { font-weight: 600; color: inherit; }
.perf-good { color: var(--success) !important; }
.perf-warn { color: var(--warning) !important; }
.perf-bad { color: var(--danger) !important; }
.pop-tip {
  margin-top: 6px;
  font-size: 11px;
  color: var(--text-muted);
  text-align: right;
}
</style>
