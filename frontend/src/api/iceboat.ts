/**
 * AI 冰船 REST 封装 —— 对应后端 /api/iceboat
 * 与「投影建造」同级入口 `/iceboat`
 */
import client from './client'

export interface IceboatPlanSummary {
  id: string
  name: string
  preset: string
  trackName: string
  direction: string
  lapTimeSec?: number
  lapTicks?: number
  finished?: boolean
  collisions?: number
  concreteTicks?: number
  slimeTicks?: number
  safetyMargin?: number
  concreteRule?: string
  dynamicMode?: string
  robustness?: {
    openLoop?: { finishRate: number; avgCollisions: number; avgLapSec?: number | null }
    closedLoop?: { finishRate: number; avgCollisions: number; avgLapSec?: number | null }
  } | null
  sizeKB: number
  updatedAt: string
}

export interface IceboatBotItem {
  bot_id: string
  online: boolean
  iceboat: Record<string, any>
}

export interface IceboatStartParams {
  plan_id: string
  laps: number
  wait_for_gate: boolean
  mode: 'mpc' | 'open_loop'
  auto_mount: boolean
  mount_radius: number
}

export function listIceboatPlans() {
  return client.get<{ plans: IceboatPlanSummary[] }>('/iceboat/plans')
}

export function uploadIceboatPlan(file: File) {
  const fd = new FormData()
  fd.append('file', file)
  return client.post<{ ok: boolean; plan: IceboatPlanSummary }>('/iceboat/plans', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
}

export function getIceboatPlan(planId: string) {
  return client.get<{ plan: any; summary: IceboatPlanSummary }>(`/iceboat/plans/${planId}`)
}

export function deleteIceboatPlan(planId: string) {
  return client.delete<{ ok: boolean }>(`/iceboat/plans/${planId}`)
}

export function listIceboatBots() {
  return client.get<{ bots: IceboatBotItem[] }>('/iceboat/bots')
}

export function getIceboatBotStatus(botId: string) {
  return client.get<{ bot_id: string; status: Record<string, any>; events: any[] }>(`/iceboat/bots/${botId}/status`)
}

export function startIceboatBot(botId: string, params: IceboatStartParams) {
  return client.post<{ ok: boolean; result: any }>(`/iceboat/bots/${botId}/start`, params)
}

export function stopIceboatBot(botId: string) {
  return client.post<{ ok: boolean; result: any }>(`/iceboat/bots/${botId}/stop`, {})
}
