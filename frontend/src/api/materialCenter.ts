import client from './client'

/** 综合物资中心 · 物流点类型 */
export type PointType = 'warehouse' | 'machine' | 'other'
/** 物流点容器角色 */
export type ContainerRole = 'pickup' | 'dropoff' | 'input' | 'output'
/** 机器状态 */
export type MachineStatus = 'off' | 'running' | 'low_input' | 'full_output' | 'error'

export interface MaterialPointContainer {
  id: string
  point_id: string
  role: ContainerRole
  x: number
  y: number
  z: number
  item_filter: string[]
  priority: number
}

export interface MaterialPoint {
  id: string
  name: string
  point_type: PointType
  warehouse_id?: string | null
  dimension: string
  x: number
  y: number
  z: number
  teleport_cmd: string
  switch_x?: number | null
  switch_y?: number | null
  switch_z?: number | null
  lamp_x?: number | null
  lamp_y?: number | null
  lamp_z?: number | null
  keep_loaded: boolean
  afk_bot_id?: string | null
  machine_status: MachineStatus
  note: string
  containers: MaterialPointContainer[]
  created_at?: string | null
  updated_at?: string | null
}

export interface BotActionState {
  bot_id: string
  status_text: string
  job_id?: string | null
  point_name?: string | null
  updated_at?: string | null
}

export interface MaterialCenterOverview {
  points_count: number
  machines_count: number
  running_machines: number
  active_jobs: number
  active_rules: number
  discrepancy_count: number
  bot_states: BotActionState[]
}

export interface StockMovement {
  id: string
  source_point_id?: string | null
  target_point_id?: string | null
  item_id: string
  count: number
  job_id?: string | null
  bot_id?: string | null
  status: 'reserved' | 'in_transit' | 'done' | 'failed' | 'returned'
  note?: string
  created_at?: string | null
  updated_at?: string | null
}

export interface StockSummaryRow {
  point_id: string
  point_name: string
  item_id: string
  base_count: number
  delta_done: number
  reserved: number
  in_transit: number
  available: number
}

export interface ReconcileDiscrepancy {
  point_id: string
  point_name: string
  item_id: string
  expected: number
  scanned: number
  diff: number
}

export interface MaterialRule {
  id: string
  name: string
  enabled: boolean
  source_point_id: string
  target_point_id: string
  item_id: string
  threshold: number
  transfer_count: number
  hysteresis_buffer: number
  cooldown_s: number
  max_per_hour: number
  priority: number
  last_triggered_at?: string | null
  last_note?: string
}

export interface MaterialJob {
  id: string
  rule_id?: string | null
  source_point_id: string
  target_point_id: string
  item_id: string
  count: number
  bot_id?: string | null
  status: string
  status_text: string
  error_message?: string
  started_at?: string | null
  finished_at?: string | null
  created_at?: string | null
}

export interface MaterialPointPayload {
  name: string
  point_type: PointType
  warehouse_id?: string | null
  dimension?: string
  x?: number
  y?: number
  z?: number
  teleport_cmd?: string
  switch_x?: number | null
  switch_y?: number | null
  switch_z?: number | null
  lamp_x?: number | null
  lamp_y?: number | null
  lamp_z?: number | null
  keep_loaded?: boolean
  afk_bot_id?: string | null
  note?: string
}

export const materialCenterApi = {
  getOverview() {
    return client.get<MaterialCenterOverview>('/material-center/overview')
  },
  listPoints(pointType?: string) {
    return client.get<{ items: MaterialPoint[] }>('/material-center/points', {
      params: pointType ? { point_type: pointType } : undefined,
    })
  },
  createPoint(data: MaterialPointPayload) {
    return client.post<MaterialPoint>('/material-center/points', data)
  },
  updatePoint(pointId: string, data: Partial<MaterialPointPayload>) {
    return client.put<MaterialPoint>(`/material-center/points/${pointId}`, data)
  },
  deletePoint(pointId: string) {
    return client.delete(`/material-center/points/${pointId}`)
  },
  syncWarehouse(warehouseId: string) {
    return client.post<MaterialPoint>(`/material-center/points/sync-warehouse/${warehouseId}`)
  },
  addContainer(pointId: string, data: { role: ContainerRole; x: number; y: number; z: number; item_filter?: string[]; priority?: number }) {
    return client.post<MaterialPointContainer>(`/material-center/points/${pointId}/containers`, data)
  },
  deleteContainer(containerId: string) {
    return client.delete(`/material-center/containers/${containerId}`)
  },
  checkLamp(pointId: string) {
    return client.post<{ point_id: string; machine_status: MachineStatus; lit?: boolean; message?: string }>(
      `/material-center/machines/${pointId}/check-lamp`,
    )
  },
  toggleMachine(pointId: string, action: 'on' | 'off' | 'toggle', botId?: string) {
    return client.post(`/material-center/machines/${pointId}/toggle`, { action, bot_id: botId || undefined })
  },
  setMachineAfk(pointId: string, enable: boolean, botId?: string) {
    return client.post(`/material-center/machines/${pointId}/afk`, { enable, bot_id: botId || undefined })
  },
  getLedger(params?: { point_id?: string; item_id?: string; status?: string; limit?: number }) {
    return client.get<{ items: StockMovement[]; summary: StockSummaryRow[] }>('/material-center/ledger', { params })
  },
  reconcile(pointId?: string) {
    return client.post<{ checked_at: string; discrepancies: ReconcileDiscrepancy[] }>(
      '/material-center/ledger/reconcile',
      pointId ? { point_id: pointId } : {},
    )
  },
  listRules() {
    return client.get<{ items: MaterialRule[] }>('/material-center/rules')
  },
  createRule(data: Omit<MaterialRule, 'id' | 'last_triggered_at' | 'last_note'>) {
    return client.post<MaterialRule>('/material-center/rules', data)
  },
  updateRule(ruleId: string, data: Partial<MaterialRule>) {
    return client.put<MaterialRule>(`/material-center/rules/${ruleId}`, data)
  },
  deleteRule(ruleId: string) {
    return client.delete(`/material-center/rules/${ruleId}`)
  },
  evaluateRules(dryRun = true) {
    return client.post('/material-center/rules/evaluate', { dry_run: dryRun })
  },
  listJobs(params?: { status?: string; limit?: number }) {
    return client.get<{ items: MaterialJob[] }>('/material-center/jobs', { params })
  },
  createJob(data: { source_point_id: string; target_point_id: string; item_id: string; count: number; bot_id?: string }) {
    return client.post<MaterialJob>('/material-center/jobs', data)
  },
  cancelJob(jobId: string) {
    return client.post(`/material-center/jobs/${jobId}/cancel`)
  },
  emergencyStop() {
    return client.post('/material-center/jobs/emergency-stop')
  },
}

// ── 合作房间 API（对接 /api/coop-rooms）──
export interface CoopRoomSummary {
  roomId: string
  name: string
  role: 'owner' | 'member'
  ownerUserId: string
  memberCount: number
  progressVersion: number
  createdAt?: string | null
  updatedAt?: string | null
}

export interface CoopRoomMember {
  userId: string
  role: 'owner' | 'member'
  joinedAt?: string | null
}

export interface CoopZone {
  id: string
  roomId: string
  dimension: string
  ownerUserId: string
  name: string
  scopeMode: 'RADIUS' | 'BOX'
  pos1?: string | null
  pos2?: string | null
  radius?: number | null
  updatedAt?: string | null
}

export const coopRoomsApi = {
  list() {
    return client.get<{ rooms: CoopRoomSummary[] }>('/coop-rooms')
  },
  create(name: string, password: string) {
    return client.post<CoopRoomSummary>('/coop-rooms', { name, password })
  },
  join(roomId: string, password: string) {
    return client.post('/coop-rooms/join', { roomId, password })
  },
  getMembers(roomId: string) {
    return client.get<{ members: CoopRoomMember[] }>(`/coop-rooms/${roomId}/members`)
  },
  getZones(roomId: string) {
    return client.get<{ zones: CoopZone[] }>(`/coop-rooms/${roomId}/zones`)
  },
  getCompleted(roomId: string, since = 0) {
    return client.get<{ roomId: string; version: number; changed: boolean; count: number; entries: any[] }>(
      `/coop-rooms/${roomId}/completed`,
      { params: { since } },
    )
  },
  leave(roomId: string) {
    return client.post(`/coop-rooms/${roomId}/leave`)
  },
  kick(roomId: string, userId: string) {
    return client.post(`/coop-rooms/${roomId}/kick`, { userId })
  },
  changePassword(roomId: string, password: string) {
    return client.post(`/coop-rooms/${roomId}/password`, { password })
  },
  dissolve(roomId: string) {
    return client.delete(`/coop-rooms/${roomId}`)
  },
}

// ── Mod 设置多设备同步 API（对接 /api/mod/settings）──
export interface ModSettingsPayload {
  schemaVersion: number
  version: number
  settings: Record<string, any>
  updatedAt?: string | null
  updatedByMcUuid?: string
}

export const modSettingsApi = {
  get() {
    return client.get<ModSettingsPayload>('/mod/settings')
  },
  put(data: { baseVersion: number; schemaVersion: number; settings: Record<string, any> }) {
    return client.put<ModSettingsPayload>('/mod/settings', data)
  },
}
