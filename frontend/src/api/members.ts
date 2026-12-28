import client from './client'

export interface MemberUser {
  id: string
  game_id: string
  display_name: string
  role: string
  status: string
  organization_id: string | null
  organization_name: string | null
  requested_organization_id: string | null
  requested_organization_name: string | null
  created_at: string | null
  approved_at: string | null
  last_seen_at: string | null
}

export interface MemberUpdatePayload {
  status?: string
  role?: string
  /** 显式改绑所属组织；传 null / '' 清空 */
  organization_id?: string | null
  /** 组织申请审核：approve 转正，reject 仅清空申请 */
  org_action?: 'approve' | 'reject'
}

export const membersApi = {
  /** 列出所有用户（仅 site_admin），可按状态 / 待审组织过滤 */
  list(status?: string, orgPending?: boolean) {
    const params: Record<string, string | boolean> = {}
    if (status) params.status = status
    if (orgPending !== undefined) params.org_pending = orgPending
    return client.get<MemberUser[]>('/admin/users', { params })
  },
  /** 更新用户状态 / 角色 / 组织（仅 site_admin） */
  update(id: string, data: MemberUpdatePayload) {
    return client.patch<MemberUser>(`/admin/users/${id}`, data)
  },
  /** 删除成员（仅 site_admin） */
  remove(id: string) {
    return client.delete(`/admin/users/${id}`)
  },
}
