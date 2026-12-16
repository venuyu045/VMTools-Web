import client from './client'

/**
 * 投影建造 2.0 REST 封装 —— 对应后端 /api/projection-build/*
 * 契约：docs/dev/投影建造2.0-需求确认与实施方案-2026-12-16.md §3.5 / §3.7
 */

/** 任务级配置（config_json 反序列化后的结构） */
export interface ProjectionBuildTaskConfig {
  range?: number
  blocksPerTick?: number
  /** 是否允许脚手架（默认 false） */
  allow_scaffold?: boolean
  stair_facing_mode?: string
  verify?: boolean
}

/** 投影建造任务（字段对齐后端 ProjectionBuildTask） */
export interface ProjectionBuildTask {
  task_id: string
  name?: string
  description?: string | null
  litematic_path?: string
  status?: string
  placed_blocks?: number
  verified_blocks?: number
  failed_blocks?: number
  skipped_blocks?: number
  total_blocks?: number
  size_x?: number
  size_y?: number
  size_z?: number
  origin_x?: number
  origin_y?: number
  origin_z?: number
  bot_id?: string | null
  error_message?: string | null
  config_json?: string | null
  config?: ProjectionBuildTaskConfig | null
  created_at?: string | null
  started_at?: string | null
  completed_at?: string | null
  updated_at?: string | null
  /** GET /tasks/{id}/status 合成返回的实时 printer 状态（存在时） */
  printer_status?: Record<string, unknown> | null
}

/** 新建任务请求体（POST /tasks） */
export interface ProjectionBuildCreatePayload {
  name: string
  litematic_path: string
  origin: { x: number; y: number; z: number }
  bot_id?: string
  config?: ProjectionBuildTaskConfig
}

/** 列表返回：兼容 {tasks, total} 与裸数组 */
export interface ProjectionBuildTaskListResponse {
  tasks?: ProjectionBuildTask[]
  total?: number
  items?: ProjectionBuildTask[]
}

/** 控制类接口（start/pause/resume/stop）返回 */
export interface ProjectionBuildActionResult {
  success?: boolean
  task_id?: string
  status?: string
  message?: string
  detail?: string
  [key: string]: unknown
}

/** 把列表接口的多种返回形态统一成数组（防御式） */
export function normalizeProjectionBuildTaskList(data: unknown): ProjectionBuildTask[] {
  if (Array.isArray(data)) return data as ProjectionBuildTask[]
  const d = data as ProjectionBuildTaskListResponse | null | undefined
  if (Array.isArray(d?.tasks)) return d.tasks
  if (Array.isArray(d?.items)) return d.items
  return []
}

export function listProjectionBuildTasks(params?: { status?: string }) {
  return client.get<ProjectionBuildTaskListResponse | ProjectionBuildTask[]>('/projection-build/tasks', { params })
}

export function getProjectionBuildTask(taskId: string) {
  return client.get<ProjectionBuildTask>(`/projection-build/tasks/${taskId}`)
}

export function createProjectionBuildTask(payload: ProjectionBuildCreatePayload) {
  return client.post<ProjectionBuildTask>('/projection-build/tasks', payload)
}

export function startProjectionBuildTask(taskId: string, botId?: string) {
  return client.post<ProjectionBuildActionResult>(
    `/projection-build/tasks/${taskId}/start`,
    botId ? { bot_id: botId } : {},
  )
}

export function pauseProjectionBuildTask(taskId: string) {
  return client.post<ProjectionBuildActionResult>(`/projection-build/tasks/${taskId}/pause`, {})
}

export function resumeProjectionBuildTask(taskId: string) {
  return client.post<ProjectionBuildActionResult>(`/projection-build/tasks/${taskId}/resume`, {})
}

export function stopProjectionBuildTask(taskId: string) {
  return client.post<ProjectionBuildActionResult>(`/projection-build/tasks/${taskId}/stop`, {})
}

export function deleteProjectionBuildTask(taskId: string) {
  return client.delete(`/projection-build/tasks/${taskId}`)
}

export function getProjectionBuildStatus(taskId: string) {
  return client.get<ProjectionBuildTask>(`/projection-build/tasks/${taskId}/status`)
}

/** 投影建造 API 对象（方法与上方命名导出等价） */
export const projectionBuildApi = {
  listProjectionBuildTasks,
  getProjectionBuildTask,
  createProjectionBuildTask,
  start: startProjectionBuildTask,
  pause: pauseProjectionBuildTask,
  resume: resumeProjectionBuildTask,
  stop: stopProjectionBuildTask,
  delete: deleteProjectionBuildTask,
  getStatus: getProjectionBuildStatus,
}
