import client from './client'

export interface OrganizationOption {
  id: string
  name: string
}

export const authApi = {
  login(game_id: string, password: string) {
    return client.post('/auth/login', { game_id, password })
  },
  register(game_id: string, password: string, display_name?: string, qq_ticket?: string, organization_id?: string | null) {
    return client.post('/auth/register', { game_id, password, display_name, qq_ticket, organization_id })
  },
  /** 公开的轻量组织列表（注册页「绑定现有组织」下拉） */
  listOrganizations() {
    return client.get<OrganizationOption[]>('/auth/organizations')
  },
  getMe() {
    return client.get('/auth/me')
  },
  changePassword(old_password: string, new_password: string) {
    return client.post('/auth/change-password', { old_password, new_password })
  },
  qqLoginUrl() {
    return client.get('/auth/qq/login')
  },
  qqTicketLogin(qq_ticket: string) {
    return client.post('/auth/qq/ticket-login', { qq_ticket })
  },
  qqBind(game_id: string, password: string, qq_ticket: string) {
    return client.post('/auth/qq/bind', { game_id, password, qq_ticket })
  },
}
