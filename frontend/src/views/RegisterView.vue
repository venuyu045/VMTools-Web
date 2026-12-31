<template>
  <div class="login-page">
    <!-- 右上角主题切换（三态：跟随系统 / 亮 / 暗，localStorage 持久化） -->
    <ThemeSwitch class="login-theme-switch" />
    <div class="login-card pixel-card">
      <div class="login-header">
        <h1 class="pixel">注册账号</h1>
        <p>使用 QQ 认证注册，注册后直接生效；如选择现有组织，需等待管理员审核确认</p>
      </div>
      <el-button
        class="qq-btn"
        size="large"
        :loading="qqLoading"
        @click="handleQqAuth"
        style="width: 100%"
      >
        <template v-if="!qqVerified">
          <span class="qq-icon">Q</span> 使用 QQ 一键注册
        </template>
        <template v-else>
          <span class="qq-icon">✓</span> QQ 已认证：{{ qqNickname || '已认证' }}
        </template>
      </el-button>
      <el-divider v-if="qqVerified" style="margin: 16px 0"><span style="color: var(--text-muted)">或</span></el-divider>
      <!-- QQ 已认证：选择注册新账号 / 绑定已有账号 -->
      <div v-if="qqVerified" class="mode-switch">
        <el-radio-group v-model="mode" size="large">
          <el-radio-button value="register">注册新账号</el-radio-button>
          <el-radio-button value="bind">绑定已有账号</el-radio-button>
        </el-radio-group>
      </div>
      <!-- 注册新账号 -->
      <el-form v-if="!qqVerified || mode === 'register'" @submit.prevent="handleRegister" class="login-form">
        <el-form-item>
          <el-input
            v-model="form.game_id"
            placeholder="Game ID"
            size="large"
            autocomplete="username"
          />
        </el-form-item>
        <el-form-item>
          <el-input
            v-model="form.password"
            type="password"
            placeholder="密码（至少 6 位）"
            size="large"
            show-password
            autocomplete="new-password"
          />
        </el-form-item>
        <el-form-item>
          <el-input
            v-model="form.confirm_password"
            type="password"
            placeholder="确认密码"
            size="large"
            show-password
            autocomplete="new-password"
          />
        </el-form-item>
        <el-form-item label="绑定现有组织（可选）">
          <el-select
            v-model="form.organization_id"
            placeholder="不绑定组织，直接注册"
            clearable
            filterable
            :loading="orgLoading"
            no-data-text="暂无可选组织，可直接注册"
            style="width: 100%"
          >
            <el-option v-for="org in organizations" :key="org.id" :label="org.name" :value="org.id" />
          </el-select>
          <div v-if="!orgLoading && organizations.length === 0" class="org-empty-hint">
            暂无可选组织，可直接注册（不影响注册）
          </div>
        </el-form-item>
        <el-button
          type="primary"
          size="large"
          :loading="loading"
          @click="handleRegister"
          style="width: 100%"
        >
          > 注册并登录
        </el-button>
        <div class="back-login">
          <el-link type="primary" @click="goBack">← 返回登录</el-link>
        </div>
      </el-form>
      <!-- 绑定已有账号（QQ 已认证后可用） -->
      <el-form v-else @submit.prevent="handleBind" class="login-form">
        <el-form-item>
          <el-input
            v-model="bindForm.game_id"
            placeholder="已有账号 Game ID"
            size="large"
            autocomplete="username"
          />
        </el-form-item>
        <el-form-item>
          <el-input
            v-model="bindForm.password"
            type="password"
            placeholder="已有账号密码"
            size="large"
            show-password
            autocomplete="current-password"
          />
        </el-form-item>
        <el-button
          type="primary"
          size="large"
          :loading="binding"
          @click="handleBind"
          style="width: 100%"
        >
          > 绑定并登录
        </el-button>
        <div class="back-login">
          <el-link type="primary" @click="goBack">← 返回登录</el-link>
        </div>
      </el-form>
      <div class="login-footer mono">
        v3.0 · MCC Server · Build Automation
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { ElMessage } from 'element-plus'
import ThemeSwitch from '@/components/ThemeSwitch.vue'
import { authApi, type OrganizationOption } from '@/api/auth'

const router = useRouter()
const route = useRoute()
const authStore = useAuthStore()
const loading = ref(false)
const qqLoading = ref(false)
const qqVerified = ref(false)
const qqTicket = ref('')
const qqNickname = ref('')
const form = reactive({ game_id: '', password: '', confirm_password: '', organization_id: '' })
const organizations = ref<OrganizationOption[]>([])
const orgLoading = ref(false)
// QQ 认证后两种落地方式：注册新账号 / 绑定已有账号
const mode = ref<'register' | 'bind'>('register')
const binding = ref(false)
const bindForm = reactive({ game_id: '', password: '' })

async function handleQqAuth() {
  if (qqVerified.value) return
  qqLoading.value = true
  try {
    await authStore.startQqAuth()
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || 'QQ 登录暂不可用，请稍后再试')
    qqLoading.value = false
  }
}

/** 处理 QQ 回调落地：已注册→直接登录；未注册→预填并允许注册 */
async function handleQqTicket(ticket: string) {
  try {
    const res = await authStore.qqTicketLogin(ticket)
    if (res.loggedIn) {
      ElMessage.success('QQ 登录成功')
      router.push('/dashboard')
    } else {
      qqVerified.value = true
      qqTicket.value = ticket
      qqNickname.value = res.nickname || ''
      ElMessage.success(`QQ 认证成功${res.nickname ? `（${res.nickname}）` : ''}，请填写 Game ID 和密码完成注册`)
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || 'QQ 认证已过期，请重新发起')
    router.replace('/register')
  }
}

async function handleRegister() {
  if (!qqVerified.value || !qqTicket.value) {
    ElMessage.warning('请先点击「使用 QQ 一键注册」完成 QQ 认证')
    return
  }
  if (!form.game_id.trim()) {
    ElMessage.warning('请输入游戏 Game ID')
    return
  }
  if (!form.password) {
    ElMessage.warning('请输入密码')
    return
  }
  if (form.password.length < 6) {
    ElMessage.warning('密码长度至少 6 位')
    return
  }
  if (form.password !== form.confirm_password) {
    ElMessage.warning('两次输入的密码不一致')
    return
  }
  loading.value = true
  try {
    const data = await authStore.register(
      form.game_id.trim(),
      form.password,
      qqNickname.value || form.game_id.trim(),
      qqTicket.value,
      form.organization_id || null,
    )
    if (data?.token) {
      ElMessage.success(form.organization_id ? '注册成功，已自动登录；组织申请已提交，等待管理员审核' : '注册成功，已自动登录')
      router.push('/dashboard')
    } else {
      ElMessage.success('注册成功')
      router.push('/login')
    }
  } catch (e: any) {
    ElMessage.error(e.response?.data?.detail || '注册失败')
  } finally {
    loading.value = false
  }
}

function goBack() {
  router.push('/login')
}

/** 绑定已有账号：QQ 已认证 + 已有账号的 Game ID/密码 → 绑定并登录 */
async function handleBind() {
  if (!qqVerified.value || !qqTicket.value) {
    ElMessage.warning('请先完成 QQ 认证')
    return
  }
  if (!bindForm.game_id.trim()) {
    ElMessage.warning('请输入已有账号的 Game ID')
    return
  }
  if (!bindForm.password) {
    ElMessage.warning('请输入已有账号的密码')
    return
  }
  binding.value = true
  try {
    const data = await authStore.qqBind(bindForm.game_id.trim(), bindForm.password, qqTicket.value)
    if (data?.token) {
      ElMessage.success('QQ 绑定成功，已自动登录')
      router.push('/dashboard')
    }
  } catch (e: any) {
    ElMessage.error(e.response?.data?.detail || '绑定失败')
  } finally {
    binding.value = false
  }
}

onMounted(() => {
  const ticket = route.query.qq_ticket as string | undefined
  if (ticket) {
    handleQqTicket(ticket)
  }
  loadOrganizations()
})

async function loadOrganizations() {
  orgLoading.value = true
  try {
    const { data } = await authApi.listOrganizations()
    organizations.value = data || []
  } catch {
    // 公开组织列表不可用时不影响注册（空态友好提示）
    organizations.value = []
  } finally {
    orgLoading.value = false
  }
}
</script>

<style scoped>
.login-page {
  height: 100vh;
  height: 100dvh; /* 移动端 Safari 地址栏收起时用动态视口，避免底部被遮挡 */
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--bg-page);
  position: relative;
}

/* 右上角主题切换：固定悬浮，避让刘海屏安全区 */
.login-theme-switch {
  position: fixed;
  top: calc(env(safe-area-inset-top, 0px) + 12px);
  right: 14px;
  z-index: 50;
}

.login-card {
  width: 400px;
  max-width: calc(100vw - 32px);
  padding: 48px 40px;
}

.login-header {
  text-align: center;
  margin-bottom: 32px;
}

.login-header h1 {
  color: var(--text-primary);
  font-family: var(--font-display);
  font-size: 28px;
  font-weight: 400;
  letter-spacing: -0.8px;
  margin-bottom: 8px;
  text-shadow: 0 0 20px rgba(217, 119, 87, 0.15);
}

.login-header p {
  color: var(--text-secondary);
  font-size: 14px;
  font-family: var(--font-body);
}

.back-login {
  text-align: center;
  margin-top: 16px;
}

.org-empty-hint {
  color: var(--text-muted);
  font-size: 12px;
  line-height: 1.5;
  margin-top: 4px;
}

.mode-switch {
  display: flex;
  justify-content: center;
  margin-bottom: 20px;
}

.qq-btn {
  background: #12b7f5;
  border-color: #12b7f5;
  color: #fff;
}
.qq-btn:hover {
  background: #0aa3dc;
  border-color: #0aa3dc;
  color: #fff;
}
/* 2026-12-08 审查修复（暗色·明确缺陷）：注册页 QQ 按钮此前只有亮色 #12b7f5
   满色块，缺少暗色变体——暗色主题下高亮青色块面积大且刺眼、与暖墨底不协调，
   也与已适配的登录页不一致。补齐与 LoginView 完全一致的暗色处理（低饱和半透明
   底 + 品牌色描边/文字），并同步 .qq-icon 暗色样式，保持两页视觉统一。 */
[data-theme="dark"] .qq-btn,
html.dark .qq-btn {
  background: rgba(18, 183, 245, 0.14) !important;
  border-color: rgba(18, 183, 245, 0.45) !important;
  color: #6fd3fa !important;
}
[data-theme="dark"] .qq-btn:hover,
html.dark .qq-btn:hover {
  background: rgba(18, 183, 245, 0.22) !important;
  border-color: rgba(18, 183, 245, 0.65) !important;
  color: #9ce2ff !important;
}
[data-theme="dark"] .qq-icon,
html.dark .qq-icon {
  background: rgba(18, 183, 245, 0.9);
  color: #0d1b22;
}
.qq-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  margin-right: 8px;
  border-radius: 4px;
  background: #fff;
  color: #12b7f5;
  font-weight: 700;
  font-size: 13px;
  line-height: 1;
}

.login-footer {
  text-align: center;
  margin-top: 24px;
  color: var(--text-muted);
  font-size: 14px;
}

@media (max-width: 480px) {
  .login-card {
    width: 100%;
    max-width: 100%;
    padding: 36px 20px;
    border-left: none;
    border-right: none;
  }

  .login-header h1 {
    font-size: 20px;
  }

  .login-header p {
    font-size: 12px;
  }

  .login-footer {
    font-size: 12px;
    margin-top: 20px;
  }
}
</style>
