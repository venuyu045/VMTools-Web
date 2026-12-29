<template>
  <div class="page-wrap">
    <div class="page-header">
      <div>
        <h1 class="page-title">合作房间</h1>
        <p class="page-desc">管理与查看 Minecraft 合作标记房间、成员与共享进度。</p>
      </div>
      <div class="header-actions">
        <el-button @click="loadRooms" :loading="loading">刷新</el-button>
        <el-button type="primary" :disabled="unlinked" @click="createVisible = true">创建房间</el-button>
        <el-button :disabled="unlinked" @click="joinVisible = true">加入房间</el-button>
      </div>
    </div>

    <div v-if="unlinked" class="notice-bar">
      <span>当前网站账号尚未绑定 Minecraft 身份，无法访问合作房间。</span>
      <el-button size="small" type="primary" @click="router.push('/fashion/bind')">去绑定</el-button>
    </div>

    <div class="rooms-layout" v-else>
      <div class="panel rooms-list">
        <div class="panel-head">我的房间（{{ rooms.length }}）</div>
        <div v-if="rooms.length === 0 && !loading" class="empty-tip">暂无加入的合作房间，可创建或凭房间码加入。</div>
        <div
          v-for="r in rooms"
          :key="r.roomId"
          class="room-row"
          :class="{ active: activeRoom?.roomId === r.roomId }"
          @click="selectRoom(r)"
        >
          <div class="room-main">
            <span class="room-name">{{ r.name }}</span>
            <span class="room-meta">ID: {{ r.roomId }} · {{ r.role === 'owner' ? '房主' : '成员' }} · {{ r.memberCount }} 人 · v{{ r.progressVersion }}</span>
          </div>
        </div>
      </div>

      <div class="panel room-detail">
        <template v-if="activeRoom">
          <div class="panel-head detail-head">
            <div>
              <strong>{{ activeRoom.name }}</strong>
              <span class="muted ml-8">房间码 {{ activeRoom.roomId }} · 进度版本 v{{ completedInfo.version }} · 已标记 {{ completedInfo.count }} 处</span>
            </div>
            <div class="detail-actions">
              <el-button size="small" @click="refreshActiveDetail">刷新进度</el-button>
              <template v-if="activeRoom.role === 'owner'">
                <el-button size="small" @click="pwdVisible = true">改密</el-button>
                <el-button size="small" type="danger" plain @click="handleDissolve">解散</el-button>
              </template>
              <el-button v-else size="small" type="warning" plain @click="handleLeave">退出房间</el-button>
            </div>
          </div>

          <div class="section-block">
            <div class="section-title">成员列表（{{ members.length }}）</div>
            <el-table :data="members" size="small" border>
              <el-table-column prop="userId" label="用户 ID" min-width="180" show-overflow-tooltip />
              <el-table-column label="角色" width="90">
                <template #default="{ row }">{{ row.role === 'owner' ? '房主' : '成员' }}</template>
              </el-table-column>
              <el-table-column prop="joinedAt" label="加入时间" min-width="160">
                <template #default="{ row }">{{ formatTime(row.joinedAt) }}</template>
              </el-table-column>
              <el-table-column v-if="activeRoom.role === 'owner'" label="操作" width="90">
                <template #default="{ row }">
                  <el-button v-if="row.role !== 'owner'" size="small" type="danger" link @click="handleKick(row.userId)">踢出</el-button>
                </template>
              </el-table-column>
            </el-table>
          </div>

          <div class="section-block">
            <div class="section-title">合作标记范围（{{ zones.length }}）</div>
            <el-table :data="zones" size="small" border>
              <el-table-column prop="name" label="名称" min-width="120" />
              <el-table-column prop="ownerUserId" label="归属用户" min-width="150" show-overflow-tooltip />
              <el-table-column prop="dimension" label="维度" min-width="140" />
              <el-table-column prop="scopeMode" label="模式" width="90" />
              <el-table-column label="范围" min-width="160">
                <template #default="{ row }">
                  {{ row.scopeMode === 'RADIUS' ? `${row.pos1 || ''} R=${row.radius ?? ''}` : `${row.pos1 || ''} ~ ${row.pos2 || ''}` }}
                </template>
              </el-table-column>
            </el-table>
          </div>
        </template>
        <div v-else class="empty-tip">请在左侧选择一个合作房间查看成员与范围。</div>
      </div>
    </div>

    <!-- 创建房间弹窗 -->
    <el-dialog v-model="createVisible" title="创建合作房间" width="420px">
      <el-form label-width="76px">
        <el-form-item label="房间名称"><el-input v-model="createForm.name" maxlength="64" /></el-form-item>
        <el-form-item label="房间密码"><el-input v-model="createForm.password" type="password" show-password /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" @click="handleCreate">创建</el-button>
      </template>
    </el-dialog>

    <!-- 加入房间弹窗 -->
    <el-dialog v-model="joinVisible" title="加入合作房间" width="420px">
      <el-form label-width="76px">
        <el-form-item label="房间码"><el-input v-model="joinForm.roomId" placeholder="16 位房间 ID" /></el-form-item>
        <el-form-item label="房间密码"><el-input v-model="joinForm.password" type="password" show-password /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="joinVisible = false">取消</el-button>
        <el-button type="primary" @click="handleJoin">加入</el-button>
      </template>
    </el-dialog>

    <!-- 修改密码弹窗 -->
    <el-dialog v-model="pwdVisible" title="修改房间密码" width="400px">
      <el-form label-width="76px">
        <el-form-item label="新密码"><el-input v-model="newPassword" type="password" show-password /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="pwdVisible = false">取消</el-button>
        <el-button type="primary" @click="handleChangePwd">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  coopRoomsApi,
  type CoopRoomMember,
  type CoopRoomSummary,
  type CoopZone,
} from '@/api/materialCenter'

const router = useRouter()
const loading = ref(false)
const unlinked = ref(false)
const rooms = ref<CoopRoomSummary[]>([])
const activeRoom = ref<CoopRoomSummary | null>(null)
const members = ref<CoopRoomMember[]>([])
const zones = ref<CoopZone[]>([])
const completedInfo = reactive({ version: 0, count: 0 })

const createVisible = ref(false)
const joinVisible = ref(false)
const pwdVisible = ref(false)
const createForm = reactive({ name: '', password: '' })
const joinForm = reactive({ roomId: '', password: '' })
const newPassword = ref('')

function errMsg(e: any, fallback: string): string {
  const d = e?.response?.data?.detail
  if (typeof d === 'string') return d
  if (d && typeof d === 'object' && d.message) return d.message
  return fallback
}

function isUnlinked(e: any): boolean {
  return e?.response?.status === 403 && e?.response?.data?.detail?.code === 'account_not_linked'
}

function formatTime(v?: string | null): string {
  if (!v) return '-'
  const d = new Date(v)
  return Number.isNaN(d.getTime()) ? v : d.toLocaleString()
}

async function loadRooms() {
  loading.value = true
  unlinked.value = false
  try {
    const res = await coopRoomsApi.list()
    rooms.value = res.data.rooms || []
    if (activeRoom.value) {
      const hit = rooms.value.find(r => r.roomId === activeRoom.value?.roomId) || null
      activeRoom.value = hit
      if (hit) await refreshActiveDetail()
    } else if (rooms.value.length > 0) {
      await selectRoom(rooms.value[0])
    }
  } catch (e: any) {
    if (isUnlinked(e)) {
      unlinked.value = true
    } else {
      ElMessage.error(errMsg(e, '加载合作房间失败'))
    }
  } finally {
    loading.value = false
  }
}

async function selectRoom(r: CoopRoomSummary) {
  activeRoom.value = r
  await refreshActiveDetail()
}

async function refreshActiveDetail() {
  if (!activeRoom.value) return
  const roomId = activeRoom.value.roomId
  try {
    const [mRes, zRes, cRes] = await Promise.all([
      coopRoomsApi.getMembers(roomId),
      coopRoomsApi.getZones(roomId),
      coopRoomsApi.getCompleted(roomId, 0),
    ])
    members.value = mRes.data.members || []
    zones.value = zRes.data.zones || []
    completedInfo.version = cRes.data.version ?? 0
    completedInfo.count = cRes.data.count ?? 0
  } catch (e: any) {
    ElMessage.error(errMsg(e, '加载房间详情失败'))
  }
}

async function handleCreate() {
  if (!createForm.name.trim() || !createForm.password) {
    ElMessage.warning('请填写房间名称和密码')
    return
  }
  try {
    const res = await coopRoomsApi.create(createForm.name.trim(), createForm.password)
    createVisible.value = false
    createForm.name = ''
    createForm.password = ''
    ElMessage.success('合作房间已创建')
    await loadRooms()
    activeRoom.value = res.data
    await refreshActiveDetail()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '创建房间失败'))
  }
}

async function handleJoin() {
  if (!joinForm.roomId.trim() || !joinForm.password) {
    ElMessage.warning('请填写房间码和密码')
    return
  }
  try {
    await coopRoomsApi.join(joinForm.roomId.trim(), joinForm.password)
    joinVisible.value = false
    joinForm.roomId = ''
    joinForm.password = ''
    ElMessage.success('已加入合作房间')
    await loadRooms()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '加入房间失败'))
  }
}

async function handleLeave() {
  if (!activeRoom.value) return
  await ElMessageBox.confirm('确定退出该合作房间？', '确认')
  try {
    await coopRoomsApi.leave(activeRoom.value.roomId)
    activeRoom.value = null
    ElMessage.success('已退出房间')
    await loadRooms()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '退出失败'))
  }
}

async function handleKick(userId: string) {
  if (!activeRoom.value) return
  await ElMessageBox.confirm(`确定踢出成员 ${userId}？`, '确认')
  try {
    await coopRoomsApi.kick(activeRoom.value.roomId, userId)
    ElMessage.success('已踢出成员')
    await refreshActiveDetail()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '踢出失败'))
  }
}

async function handleChangePwd() {
  if (!activeRoom.value || !newPassword.value) return
  try {
    await coopRoomsApi.changePassword(activeRoom.value.roomId, newPassword.value)
    pwdVisible.value = false
    newPassword.value = ''
    ElMessage.success('房间密码已更新')
  } catch (e: any) {
    ElMessage.error(errMsg(e, '改密失败'))
  }
}

async function handleDissolve() {
  if (!activeRoom.value) return
  await ElMessageBox.confirm('解散后房间成员、范围和进度将被删除，确定继续？', '警告', { type: 'warning' })
  try {
    await coopRoomsApi.dissolve(activeRoom.value.roomId)
    activeRoom.value = null
    ElMessage.success('房间已解散')
    await loadRooms()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '解散失败'))
  }
}

onMounted(loadRooms)
</script>

<style scoped>
.page-wrap { display: flex; flex-direction: column; gap: 12px; }
.page-header { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
.page-title { margin: 0; font-size: 20px; color: var(--text-primary); }
.page-desc { margin: 4px 0 0; font-size: 13px; color: var(--text-secondary); }
.header-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.notice-bar {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 12px 14px; border: 1px solid var(--border-default); background: var(--bg-card); border-radius: 6px;
}
.rooms-layout { display: grid; grid-template-columns: 280px 1fr; gap: 12px; }
.panel { border: 1px solid var(--border-subtle); background: var(--bg-card); border-radius: 6px; overflow: hidden; }
.panel-head { padding: 10px 14px; border-bottom: 1px solid var(--border-subtle); font-weight: 600; font-size: 14px; color: var(--text-primary); }
.detail-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
.detail-actions { display: flex; gap: 6px; flex-wrap: wrap; }
.room-row { padding: 10px 14px; border-bottom: 1px solid var(--border-subtle); cursor: pointer; }
.room-row:hover { background: var(--bg-hover); }
.room-row.active { background: var(--accent-soft); border-left: 3px solid var(--accent); padding-left: 11px; }
.room-name { display: block; font-weight: 500; color: var(--text-primary); }
.room-meta { display: block; margin-top: 2px; font-size: 12px; color: var(--text-muted); }
.section-block { padding: 12px 14px; }
.section-title { font-size: 13px; font-weight: 600; margin-bottom: 8px; color: var(--text-secondary); }
.empty-tip { padding: 24px 14px; font-size: 13px; color: var(--text-muted); text-align: center; }
.muted { font-size: 12px; font-weight: 400; color: var(--text-muted); }
.ml-8 { margin-left: 8px; }
@media (max-width: 768px) {
  .rooms-layout { grid-template-columns: 1fr; }
}
</style>
