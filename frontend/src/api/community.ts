import client from './client'

/** 芒果方块链接项 */
export interface MangoLinkItem {
  id: string
  title: string
  url: string
  category: string
  description: string
  tag: string
  sort_order: number
  created_at?: string | null
  updated_at?: string | null
}

export interface MangoLinkPayload {
  title: string
  url: string
  category?: string
  description?: string
  tag?: string
  sort_order?: number
}

/** 我的 Mod 列表项 */
export interface ModItem {
  id: string
  name: string
  summary: string
  latest_version: string
  mc_version: string
  loader: string
  download_url: string
  repo_url: string
  file_size: string
  sort_order: number
  created_at?: string | null
  updated_at?: string | null
}

export interface ModPayload {
  name: string
  summary?: string
  latest_version?: string
  mc_version?: string
  loader?: string
  download_url?: string
  repo_url?: string
  file_size?: string
  sort_order?: number
}

export interface ModUploadResult {
  url: string
  filename: string
  size_bytes: number
  size_label: string
}

/** Mod 更新公告 */
export interface ModAnnouncementItem {
  id: string
  mod_id: string | null
  title: string
  version: string
  content: string
  pinned: boolean
  published_at?: string | null
  created_at?: string | null
  updated_at?: string | null
}

export interface ModAnnouncementPayload {
  mod_id?: string | null
  title: string
  version?: string
  content?: string
  pinned?: boolean
}

/** 芒果方块链接导航 & 我的 Mod 下载/更新公告 API（对应后端 /api/community/*） */
export const communityApi = {
  // ── 芒果方块链接导航 ──
  listMangoLinks() {
    return client.get<{ items: MangoLinkItem[] }>('/community/mango-links')
  },
  createMangoLink(payload: MangoLinkPayload) {
    return client.post<MangoLinkItem>('/community/mango-links', payload)
  },
  updateMangoLink(id: string, payload: Partial<MangoLinkPayload>) {
    return client.put<MangoLinkItem>(`/community/mango-links/${id}`, payload)
  },
  deleteMangoLink(id: string) {
    return client.delete<{ ok: boolean }>(`/community/mango-links/${id}`)
  },

  // ── 我的 Mod 列表与安装包上传 ──
  listMods() {
    return client.get<{ items: ModItem[] }>('/community/mods')
  },
  createMod(payload: ModPayload) {
    return client.post<ModItem>('/community/mods', payload)
  },
  updateMod(id: string, payload: Partial<ModPayload>) {
    return client.put<ModItem>(`/community/mods/${id}`, payload)
  },
  deleteMod(id: string) {
    return client.delete<{ ok: boolean }>(`/community/mods/${id}`)
  },
  uploadModFile(file: File) {
    const formData = new FormData()
    formData.append('file', file)
    return client.post<ModUploadResult>('/community/mods/upload', formData, {
      timeout: 120_000,
    })
  },
  /** 通过 axios 携带 Bearer token 下载站内托管的 Mod 安装包（后端要求登录） */
  downloadModFile(downloadUrl: string) {
    // client 已配 baseURL='/api'，需剥离前导 /api 防止重复拼接
    const path = downloadUrl.startsWith('/api/') ? downloadUrl.slice(4) : downloadUrl
    return client.get<Blob>(path, {
      responseType: 'blob',
      timeout: 120_000,
    })
  },

  // ── Mod 更新公告 / 版本日志 ──
  listAnnouncements(modId?: string) {
    return client.get<{ items: ModAnnouncementItem[] }>('/community/mod-announcements', {
      params: modId ? { mod_id: modId } : undefined,
    })
  },
  createAnnouncement(payload: ModAnnouncementPayload) {
    return client.post<ModAnnouncementItem>('/community/mod-announcements', payload)
  },
  updateAnnouncement(id: string, payload: Partial<ModAnnouncementPayload>) {
    return client.put<ModAnnouncementItem>(`/community/mod-announcements/${id}`, payload)
  },
  deleteAnnouncement(id: string) {
    return client.delete<{ ok: boolean }>(`/community/mod-announcements/${id}`)
  },
}
