import client from './client'

// ══════════════════════════════════════════════════════════════════════════
// 调度中心 API 封装（严格对齐 docs/dev/调度中心-架构与接口契约-2026-12-11.md 第三节）
//
// 字段名一律按契约；后端（Subagent-B）尚未落地的端点会 404，
// 调用方必须做防御式渲染（本文件只负责请求，不吞异常）。
// ══════════════════════════════════════════════════════════════════════════

/** 服务器维护状态机状态（= dispatch_contract.ServerState） */
export type ServerState = 'RUNNING' | 'SUSPECTED' | 'MAINTENANCE'

/** Bot 所处区域标签（= dispatch_contract.RegionLabel） */
export type RegionLabel = 'build' | 'supply' | 'spawn' | 'unknown'

/** Bot 当前动作（= dispatch_contract.BotAction） */
export type BotAction =
  | 'building' | 'restocking' | 'returning' | 'waiting' | 'afk' | 'recovering' | 'offline'

/** AFK 策略（= dispatch_contract DEFAULT_AFK_STRATEGY 系列） */
export type AfkStrategy = 'idle' | 'wander' | 'command'

/** 队列任务类型 */
export type DispatchTaskType = 'map_art' | 'logistics' | 'scan'

export interface Position3 {
  x: number
  y: number
  z: number
}

export interface InventoryEntry {
  item: string
  count: number
}

export interface AfkConfig {
  enabled: boolean
  strategy: AfkStrategy | string
  command?: string
  interval_s?: number
}

/** 探活历史一条 */
export interface ProbeHistoryEntry {
  ts?: string
  state_from?: string
  state_to?: string
  method?: string
  ok?: boolean
  detail?: string
}

/** GET /api/dispatch/server（也用于 PUT config / POST probe 的返回） */
export interface DispatchServerStatus {
  state: ServerState | string
  since?: string
  consecutive_failures: number
  failure_threshold: number
  probe_bot_id?: string | null
  probe_interval_s: number
  next_probe_at?: string | null
  last_probe_result?: string | null
  history?: ProbeHistoryEntry[]
}

/** 队列条目（GET /api/dispatch/bots 的 queue[] / POST /api/dispatch/queue 返回） */
export interface DispatchQueueItem {
  id: number
  task_type: DispatchTaskType | string
  task_id: string
  name?: string
  priority: number
  seq: number
  status?: 'queued' | 'running' | 'done' | string
}

/** GET /api/dispatch/bots 单条（bot 状态 + afk + 队列） */
export interface DispatchBot {
  bot_id: string
  name?: string
  engine?: string
  online: boolean
  status?: {
    health?: number
    food?: number
    position?: Position3
    dimension?: string
    region_label?: RegionLabel | string
    action?: BotAction | string
    inventory?: InventoryEntry[]
    updated_at?: string
  }
  afk?: AfkConfig
  queue?: DispatchQueueItem[]
}

/** GET /api/tasks/overview 顶层 bot_status[]（B 扩展后的统一 Bot 快照） */
export interface DispatchBotStatus {
  bot_id: string
  online?: boolean
  health?: number
  food?: number
  position?: Position3
  dimension?: string
  region_label?: RegionLabel | string
  action?: BotAction | string
  inventory?: InventoryEntry[]
  afk?: AfkConfig
}

/** GET /api/dispatch/bots/{bot_id}/status → 单 bot 完整快照 */
export interface DispatchBotStatusSnapshot extends DispatchBotStatus {
  updated_at?: string
}

export const dispatchApi = {
  // ── 服务器维护状态机 ──
  getServer() {
    return client.get<DispatchServerStatus>('/dispatch/server')
  },
  updateServerConfig(body: {
    failure_threshold?: number
    probe_interval_s?: number
    probe_bot_id?: string | null
  }) {
    return client.put<DispatchServerStatus>('/dispatch/server/config', body)
  },
  /** 手动立即探测一次（返回与 GET /dispatch/server 同结构） */
  probeServer() {
    return client.post<DispatchServerStatus>('/dispatch/server/probe')
  },

  // ── Bot 状态 / AFK ──
  listBots() {
    return client.get<DispatchBot[]>('/dispatch/bots')
  },
  getBotStatus(botId: string) {
    return client.get<DispatchBotStatusSnapshot>(`/dispatch/bots/${botId}/status`)
  },
  saveAfk(botId: string, body: AfkConfig) {
    return client.put<{ ok: boolean; afk: AfkConfig }>(`/dispatch/bots/${botId}/afk`, body)
  },

  // ── 自定义任务队列 ──
  addQueue(body: {
    bot_id: string
    task_type: DispatchTaskType | string
    task_id: string
    priority?: number
  }) {
    return client.post<DispatchQueueItem>('/dispatch/queue', body)
  },
  updateQueue(id: number, body: { priority?: number; seq?: number; bot_id?: string }) {
    return client.put<{ ok: boolean }>(`/dispatch/queue/${id}`, body)
  },
  deleteQueue(id: number) {
    return client.delete<{ deleted: number }>(`/dispatch/queue/${id}`)
  },
}

// ── 展示用中文映射（纯函数，供视图复用） ──

/** 服务器状态中文 */
export function serverStateLabel(state?: string | null): string {
  const m: Record<string, string> = {
    RUNNING: '运行中',
    SUSPECTED: '检测中',
    MAINTENANCE: '维护中',
  }
  return (state && m[state]) || state || '未知'
}

/** 服务器状态徽章色（返回语义 token 名：success/warning/danger/info） */
export function serverStateTone(state?: string | null): 'success' | 'warning' | 'danger' | 'info' {
  if (state === 'RUNNING') return 'success'
  if (state === 'SUSPECTED') return 'warning'
  if (state === 'MAINTENANCE') return 'danger'
  return 'info'
}

/** 区域标签中文（建造区 / 补货区 / 主城 / 越界） */
export function regionLabelText(region?: string | null): string {
  const m: Record<string, string> = {
    build: '建造区',
    supply: '补货区',
    spawn: '主城',
    unknown: '越界区',
  }
  return (region && m[region]) || region || '未知'
}

/** 区域标签徽章色 */
export function regionTone(region?: string | null): 'success' | 'warning' | 'info' | 'danger' {
  if (region === 'build') return 'success'
  if (region === 'supply') return 'warning'
  if (region === 'spawn') return 'info'
  return 'danger'
}

/** 动作中文 */
export function botActionText(action?: string | null): string {
  const m: Record<string, string> = {
    building: '建造中',
    restocking: '补货中',
    returning: '回区中',
    waiting: '等待中',
    afk: '挂机中',
    recovering: '恢复中',
    offline: '离线',
  }
  return (action && m[action]) || action || '未知'
}

/** AFK 策略中文 */
export function afkStrategyText(strategy?: string | null): string {
  const m: Record<string, string> = { idle: '原地待机', wander: '随机游走', command: '执行指令' }
  return (strategy && m[strategy]) || strategy || '原地待机'
}
