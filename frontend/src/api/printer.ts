import client from './client'

/** 打印机（投影自动建造）REST 封装 —— 对应后端 /api/printer/* */
export interface PrinterStatus {
  jobId?: string | null
  name?: string | null
  state?: string
  total?: number
  done?: number
  remaining?: number
  failed?: number
  missing?: Array<{ item: string; count: number }>
  bounds?: any
  ratePerSec?: number
  elapsedSec?: number
}

export const printerApi = {
  /** 查询某 bot 的打印状态 */
  getStatus(botId?: string) {
    return client.get('/printer/status', { params: botId ? { bot_id: botId } : {} })
  },
  /** 启动（单 bot 传 bot_id；多 bot 分区并行传 bot_ids） */
  start(payload: {
    bot_id?: string
    bot_ids?: string[]
    litematic_path?: string
    origin?: { x: number; y: number; z: number }
    engine_config?: Record<string, any>
  }) {
    return client.post('/printer/start', payload)
  },
  stop(botId?: string) {
    return client.post('/printer/stop', { bot_id: botId })
  },
  pause(botId?: string) {
    return client.post('/printer/pause', { bot_id: botId })
  },
  resume(botId?: string) {
    return client.post('/printer/resume', { bot_id: botId })
  },
}
