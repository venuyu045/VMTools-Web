import client from './client'

export interface MangoLink {
  id: string
  title: string
  url: string
  category: string
  description: string
  tag: string
  sort_order: number
  created_at: string | null
  updated_at: string | null
}

export interface MangoLinkPayload {
  title: string
  url: string
  category: string
  description: string
  tag: string
  sort_order: number
}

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
  created_at: string | null
  updated_at: string | null
}

export interface ModItemPayload {
  name: string
  summary: string
  latest_version: string
  mc_version: string
  loader: string
  download_url: string
  repo_url: string
  file_size: string
  sort_order: number
}

export interface ModAnnouncement {
  id: string
  mod_id: string | null
  title: string
  version: string
  content: string
  pinned: boolean
  published_at: string | null
  created_at: string | null
  updated_at: string | null
}

export interface ModAnnouncementPayload {
  mod_id: string | null
  title: string
  version: string
  content: string
  pinned: boolean
}

export const communityApi = {
  // 芒果方块链接导航
  listMangoLinks() {
    return client.get<{ items: MangoLink[] }>('/community/mango-links')
  },
  createMangoLink(payload: MangoLinkPayload) {
    return client.post<MangoLink>('/community/mango-links', payload)
  },
  updateMangoLink(id: string, payload: Partial<MangoLinkPayload>) {
    return client.put<MangoLink>(`/community/mango-links/${id}`, payload)
  },
  deleteMangoLink(id: string) {
    return client.delete(`/community/mango-links/${id}`)
  },

  // 我的 Mod 列表与上传
  listMods() {
    return client.get<{ items: ModItem[] }>('/community/mods')
  },
  createMod(payload: ModItemPayload) {
    return client.post<ModItem>('/community/mods', payload)
  },
  updateMod(id: string, payload: Partial<ModItemPayload>) {
    return client.put<ModItem>(`/community/mods/${id}`, payload)
  },
  deleteMod(id: string) {
    return client.delete(`/community/mods/${id}`)
  },
  uploadModFile(file: File) {
    const fd = new FormData()
    fd.append('file', file)
    return client.post<{ url: string; filename: string; size_bytes: number; size_label: string }>(
      '/community/mods/upload',
      fd,
      { timeout: 120000 }
    )
  },

  // 更新公告
  listAnnouncements(modId?: string) {
    return client.get<{ items: ModAnnouncement[] }>('/community/mod-announcements', {
      params: modId ? { mod_id: modId } : undefined,
    })
  },
  createAnnouncement(payload: ModAnnouncementPayload) {
    return client.post<ModAnnouncement>('/community/mod-announcements', payload)
  },
  updateAnnouncement(id: string, payload: Partial<ModAnnouncementPayload>) {
    return client.put<ModAnnouncement>(`/community/mod-announcements/${id}`, payload)
  },
  deleteAnnouncement(id: string) {
    return client.delete(`/community/mod-announcements/${id}`)
  },
}
