<template>
  <!--
    依据生产构建产物 ModsView-BjfTKRW7.js / ModsView-DuzqRG1v.css（2026-12-27 09:34）
    1:1 还原为干净 Vue 3 + TypeScript 源码；若原部署设备后续推送原始源码，可按需核对覆盖。
  -->
  <div class="mods-page">
    <div class="page-header">
      <div>
        <h2 class="page-title">我的 Mod</h2>
        <p class="page-subtitle">
          模组下载与版本更新公告
          <el-tooltip
            content="站内直链需登录后下载；单 IP 限流：每小时 3 次 / 每 24 小时 6 次"
            placement="top"
          >
            <span class="subtitle-tip" tabindex="0">下载说明</span>
          </el-tooltip>
        </p>
      </div>
      <div v-if="isAdmin" class="header-actions">
        <el-button type="primary" @click="openCreateMod">+ 新增 Mod</el-button>
        <el-button @click="openCreateAnnouncement">+ 发布公告</el-button>
      </div>
    </div>

    <section class="section-block">
      <div class="section-header">
        <div class="section-title-group">
          <h3 class="section-title">模组列表</h3>
          <span class="section-count">{{ mods.length }}</span>
        </div>
      </div>

      <div v-if="modsLoading" class="state-box">正在加载模组列表…</div>

      <div v-else-if="mods.length === 0" class="state-box">
        <p class="empty-title">暂未发布任何 Mod</p>
        <p v-if="isAdmin" class="empty-hint">
          点击「新增 Mod」添加。
        </p>
      </div>

      <div v-else class="mods-grid">
        <div v-for="mod in mods" :key="mod.id" class="mod-card">
          <div class="mod-head">
            <div class="mod-title-row">
              <span class="mod-name">{{ mod.name }}</span>
              <el-tag v-if="mod.latest_version" size="small" type="success" effect="plain">
                v{{ stripVersionPrefix(mod.latest_version) }}
              </el-tag>
            </div>
            <div class="mod-meta">
              <el-tag v-if="mod.mc_version" size="small" effect="plain">
                MC {{ mod.mc_version }}
              </el-tag>
              <el-tag v-if="mod.loader" size="small" effect="plain">{{ mod.loader }}</el-tag>
              <span v-if="mod.file_size" class="mod-size">{{ mod.file_size }}</span>
            </div>
          </div>

          <p v-if="mod.summary" class="mod-summary">{{ mod.summary }}</p>

          <div class="mod-actions">
            <template v-if="mod.download_url && isLocalModDownloadUrl(mod.download_url)">
              <el-button
                type="primary"
                size="small"
                :loading="downloadingId === mod.id"
                @click="handleDownloadMod(mod)"
              >
                {{ isLoggedIn ? '下载安装包' : '登录后下载' }}
              </el-button>
            </template>
            <a
              v-else-if="mod.download_url && isHttpUrl(mod.download_url)"
              :href="mod.download_url"
              target="_blank"
              rel="noopener noreferrer"
              class="el-button el-button--primary el-button--small dl-link"
            >
              下载安装包
            </a>
            <el-button v-else size="small" disabled>暂无下载链接</el-button>

            <a
              v-if="mod.repo_url && isHttpUrl(mod.repo_url)"
              :href="mod.repo_url"
              target="_blank"
              rel="noopener noreferrer"
              class="el-button el-button--small dl-link"
            >
              源码仓库
            </a>

            <el-button
              size="small"
              text
              @click="selectedModId = selectedModId === mod.id ? '' : mod.id"
            >
              {{ selectedModId === mod.id ? '取消筛选公告' : '查看相关公告' }}
            </el-button>
          </div>

          <div v-if="isAdmin" class="card-admin-bar">
            <span class="sort-badge">排序 {{ mod.sort_order }}</span>
            <div>
              <el-button size="small" text type="primary" @click="openEditMod(mod)">编辑</el-button>
              <el-button size="small" text type="danger" @click="handleDeleteMod(mod)">删除</el-button>
            </div>
          </div>
        </div>
      </div>
    </section>

    <section class="section-block">
      <div class="section-header">
        <div class="section-title-group">
          <h3 class="section-title">更新公告</h3>
          <span class="section-count">{{ filteredAnnouncements.length }}</span>
        </div>
        <div v-if="mods.length > 0" class="ann-filter">
          <el-select
            v-model="selectedModId"
            clearable
            placeholder="按 Mod 筛选"
            size="small"
            style="width: 180px"
          >
            <el-option
              v-for="mod in mods"
              :key="mod.id"
              :label="mod.name"
              :value="mod.id"
            />
          </el-select>
        </div>
      </div>

      <div v-if="announcementsLoading" class="state-box">正在加载更新公告…</div>

      <div v-else-if="filteredAnnouncements.length === 0" class="state-box">
        <p class="empty-title">{{ announcements.length === 0 ? '暂无更新公告' : '该筛选下暂无公告' }}</p>
        <p v-if="isAdmin && announcements.length === 0" class="empty-hint">
          点击「发布公告」添加。
        </p>
      </div>

      <div v-else class="ann-list">
        <article
          v-for="ann in filteredAnnouncements"
          :key="ann.id"
          class="ann-card"
          :class="{ pinned: ann.pinned }"
        >
          <div class="ann-top">
            <div class="ann-title-row">
              <el-tag v-if="ann.pinned" size="small" type="warning" effect="dark">置顶</el-tag>
              <h4 class="ann-title">{{ ann.title }}</h4>
              <el-tag v-if="ann.version" size="small" type="success" effect="plain">
                v{{ stripVersionPrefix(ann.version) }}
              </el-tag>
              <el-tag v-if="ann.mod_id && modNameById(ann.mod_id)" size="small" effect="plain">
                {{ modNameById(ann.mod_id) }}
              </el-tag>
            </div>
            <span class="ann-time">{{ formatTime(ann.published_at || ann.created_at) }}</span>
          </div>

          <div v-if="ann.content" class="ann-content">{{ ann.content }}</div>

          <div v-if="isAdmin" class="ann-admin-bar">
            <el-button size="small" text @click="togglePin(ann)">
              {{ ann.pinned ? '取消置顶' : '置顶' }}
            </el-button>
            <el-button size="small" text type="primary" @click="openEditAnnouncement(ann)">
              编辑
            </el-button>
            <el-button size="small" text type="danger" @click="handleDeleteAnnouncement(ann)">
              删除
            </el-button>
          </div>
        </article>
      </div>
    </section>

    <el-dialog
      v-model="modDialogVisible"
      :title="editingModId ? '编辑 Mod' : '新增 Mod'"
      width="540px"
      destroy-on-close
    >
      <el-form :model="modForm" label-width="88px">
        <el-form-item label="Mod 名称" required>
          <el-input v-model="modForm.name" maxlength="100" placeholder="例如：VMTools" />
        </el-form-item>
        <el-form-item label="最新版本">
          <el-input v-model="modForm.latest_version" maxlength="40" placeholder="例如：5.21.0" />
        </el-form-item>
        <el-form-item label="MC 版本">
          <el-input v-model="modForm.mc_version" maxlength="40" placeholder="例如：26.3" />
        </el-form-item>
        <el-form-item label="加载器">
          <el-select
            v-model="modForm.loader"
            filterable
            allow-create
            default-first-option
            style="width: 100%"
          >
            <el-option label="Fabric" value="Fabric" />
            <el-option label="NeoForge" value="NeoForge" />
            <el-option label="Forge" value="Forge" />
            <el-option label="Quilt" value="Quilt" />
          </el-select>
        </el-form-item>
        <el-form-item label="下载地址">
          <div class="upload-row">
            <el-input
              v-model="modForm.download_url"
              maxlength="1000"
              placeholder="https://... 或点击右侧上传 .jar/.zip"
            />
            <input
              ref="fileInputRef"
              type="file"
              accept=".jar,.zip"
              style="display: none"
              @change="handleFileSelected"
            />
            <el-button :loading="uploading" @click="triggerFilePicker">上传文件</el-button>
          </div>
        </el-form-item>
        <el-form-item label="文件大小">
          <el-input
            v-model="modForm.file_size"
            maxlength="40"
            placeholder="可选，上传后自动填入"
          />
        </el-form-item>
        <el-form-item label="仓库地址">
          <el-input
            v-model="modForm.repo_url"
            maxlength="1000"
            placeholder="可选，https://github.com/..."
          />
        </el-form-item>
        <el-form-item label="简介">
          <el-input
            v-model="modForm.summary"
            type="textarea"
            :rows="3"
            maxlength="2000"
            show-word-limit
            placeholder="简要介绍模组功能"
          />
        </el-form-item>
        <el-form-item label="排序值">
          <el-input-number v-model="modForm.sort_order" :step="10" controls-position="right" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="modDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="modSaving" @click="handleSaveMod">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="annDialogVisible"
      :title="editingAnnId ? '编辑公告' : '发布更新公告'"
      width="580px"
      destroy-on-close
    >
      <el-form :model="annForm" label-width="84px">
        <el-form-item label="标题" required>
          <el-input
            v-model="annForm.title"
            maxlength="150"
            placeholder="例如：VMTools 5.21.0 更新公告"
          />
        </el-form-item>
        <el-form-item label="关联 Mod">
          <el-select
            v-model="annForm.mod_id"
            clearable
            placeholder="留空表示通用公告"
            style="width: 100%"
          >
            <el-option
              v-for="mod in mods"
              :key="mod.id"
              :label="mod.name"
              :value="mod.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="版本号">
          <el-input v-model="annForm.version" maxlength="40" placeholder="可选，例如：5.21.0" />
        </el-form-item>
        <el-form-item label="置顶">
          <el-switch v-model="annForm.pinned" />
        </el-form-item>
        <el-form-item label="公告正文">
          <el-input
            v-model="annForm.content"
            type="textarea"
            :rows="8"
            maxlength="20000"
            show-word-limit
            placeholder="填写更新内容、修复项或下载说明（保留换行）"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="annDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="annSaving" @click="handleSaveAnnouncement">
          保存
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { AxiosError } from 'axios'
import { useAuthStore } from '@/stores/auth'
import { errMsg } from '@/utils/error'
import { fmtApiTime } from '@/utils/time'
import {
  communityApi,
  type ModAnnouncementItem,
  type ModItem,
} from '@/api/community'

const router = useRouter()
const authStore = useAuthStore()
const isLoggedIn = computed(() => authStore.isLoggedIn)
const isAdmin = computed(() => authStore.isAdmin)

const mods = ref<ModItem[]>([])
const announcements = ref<ModAnnouncementItem[]>([])
const modsLoading = ref(false)
const announcementsLoading = ref(false)
const selectedModId = ref('')
const downloadingId = ref<string | null>(null)

const modDialogVisible = ref(false)
const editingModId = ref<string | null>(null)
const modSaving = ref(false)
const uploading = ref(false)
const fileInputRef = ref<HTMLInputElement | null>(null)
const modForm = reactive({
  name: '',
  summary: '',
  latest_version: '',
  mc_version: '',
  loader: 'Fabric',
  download_url: '',
  repo_url: '',
  file_size: '',
  sort_order: 0,
})

const annDialogVisible = ref(false)
const editingAnnId = ref<string | null>(null)
const annSaving = ref(false)
const annForm = reactive<{
  mod_id: string | null
  title: string
  version: string
  content: string
  pinned: boolean
}>({
  mod_id: null,
  title: '',
  version: '',
  content: '',
  pinned: false,
})

const filteredAnnouncements = computed(() => {
  if (!selectedModId.value) return announcements.value
  return announcements.value.filter((ann) => ann.mod_id === selectedModId.value)
})

function modNameById(modId: string): string {
  return mods.value.find((m) => m.id === modId)?.name || ''
}

function stripVersionPrefix(v: string): string {
  return v.replace(/^v/i, '')
}

function formatTime(value: string | null | undefined): string {
  if (!value) return ''
  try {
    return fmtApiTime(value, {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    })
  } catch {
    return value
  }
}

function isHttpUrl(url: string): boolean {
  return /^https?:\/\/\S+/i.test(url)
}

function isLocalModDownloadUrl(url: string): boolean {
  return url.startsWith('/api/community/mods/download/') && !url.includes('..')
}

function isValidDownloadUrl(url: string): boolean {
  if (!url) return true
  if (isLocalModDownloadUrl(url)) {
    return true
  }
  return isHttpUrl(url)
}

/** 从 Content-Disposition 响应头或 URL 末尾解析下载文件名 */
function resolveDownloadFilename(headerValue: unknown, url: string): string {
  if (typeof headerValue === 'string') {
    const utf8Match = headerValue.match(/filename\*=UTF-8''([^;]+)/i)
    if (utf8Match?.[1]) {
      try {
        return decodeURIComponent(utf8Match[1].trim())
      } catch {
        // 解析失败时继续兜底
      }
    }
    const plainMatch = headerValue.match(/filename="?([^";]+)"?/i)
    if (plainMatch?.[1]) return plainMatch[1].trim()
  }
  return url.split('/').pop()?.split('?')[0] || 'mod.jar'
}

/** 解析 responseType='blob' 接口报错时响应体里的 JSON detail */
async function extractBlobErrorMsg(e: unknown, fallback: string): Promise<string> {
  const err = e as AxiosError<Blob> | undefined
  const data = err?.response?.data
  if (data instanceof Blob) {
    try {
      const text = await data.text()
      const parsed = JSON.parse(text) as { detail?: unknown }
      if (typeof parsed?.detail === 'string' && parsed.detail.trim()) {
        return parsed.detail
      }
    } catch {
      // 非 JSON 错误体，回退到通用错误转换
    }
  }
  return errMsg(e, fallback)
}

async function handleDownloadMod(mod: ModItem) {
  if (!isLoggedIn.value) {
    ElMessage.warning('请先登录后再下载 Mod 安装包')
    router.push({ path: '/login', query: { redirect: '/mods' } })
    return
  }
  if (!mod.download_url) return

  downloadingId.value = mod.id
  try {
    const res = await communityApi.downloadModFile(mod.download_url)
    const filename = resolveDownloadFilename(res.headers['content-disposition'], mod.download_url)
    const blobUrl = URL.createObjectURL(res.data)
    const link = document.createElement('a')
    link.href = blobUrl
    link.download = filename
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(blobUrl), 1000)
  } catch (e) {
    // 401 已由 axios 拦截器统一提示并跳转登录，避免重复弹窗
    if ((e as { authErrorHandled?: boolean } | undefined)?.authErrorHandled) return
    ElMessage.error(await extractBlobErrorMsg(e, '下载失败'))
  } finally {
    downloadingId.value = null
  }
}

async function fetchAll() {
  modsLoading.value = true
  announcementsLoading.value = true
  try {
    const [modsRes, annsRes] = await Promise.all([
      communityApi.listMods(),
      communityApi.listAnnouncements(),
    ])
    mods.value = modsRes.data.items || []
    announcements.value = annsRes.data.items || []
  } catch (e) {
    ElMessage.error(errMsg(e, '加载模组数据失败'))
  } finally {
    modsLoading.value = false
    announcementsLoading.value = false
  }
}

function openCreateMod() {
  editingModId.value = null
  modForm.name = ''
  modForm.summary = ''
  modForm.latest_version = ''
  modForm.mc_version = ''
  modForm.loader = 'Fabric'
  modForm.download_url = ''
  modForm.repo_url = ''
  modForm.file_size = ''
  modForm.sort_order = 0
  modDialogVisible.value = true
}

function openEditMod(mod: ModItem) {
  editingModId.value = mod.id
  modForm.name = mod.name
  modForm.summary = mod.summary || ''
  modForm.latest_version = mod.latest_version || ''
  modForm.mc_version = mod.mc_version || ''
  modForm.loader = mod.loader || 'Fabric'
  modForm.download_url = mod.download_url || ''
  modForm.repo_url = mod.repo_url || ''
  modForm.file_size = mod.file_size || ''
  modForm.sort_order = mod.sort_order || 0
  modDialogVisible.value = true
}

function triggerFilePicker() {
  fileInputRef.value?.click()
}

async function handleFileSelected(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return

  uploading.value = true
  try {
    const { data } = await communityApi.uploadModFile(file)
    modForm.download_url = data.url
    if (data.size_label) {
      modForm.file_size = data.size_label
    }
    ElMessage.success(`已上传：${data.filename}`)
  } catch (e) {
    ElMessage.error(errMsg(e, '上传失败'))
  } finally {
    uploading.value = false
  }
}

async function handleSaveMod() {
  const name = modForm.name.trim()
  if (!name) {
    ElMessage.warning('请填写 Mod 名称')
    return
  }
  const downloadUrl = modForm.download_url.trim()
  const repoUrl = modForm.repo_url.trim()
  if (!isValidDownloadUrl(downloadUrl)) {
    ElMessage.warning('下载地址须为 http(s):// 或站内 /api/community/mods/download/ 路径')
    return
  }
  if (repoUrl && !isHttpUrl(repoUrl)) {
    ElMessage.warning('仓库地址须以 http:// 或 https:// 开头')
    return
  }

  modSaving.value = true
  try {
    const payload = {
      name,
      summary: modForm.summary.trim(),
      latest_version: modForm.latest_version.trim(),
      mc_version: modForm.mc_version.trim(),
      loader: modForm.loader.trim() || 'Fabric',
      download_url: downloadUrl,
      repo_url: repoUrl,
      file_size: modForm.file_size.trim(),
      sort_order: Number(modForm.sort_order) || 0,
    }
    if (editingModId.value) {
      await communityApi.updateMod(editingModId.value, payload)
      ElMessage.success('已更新 Mod 信息')
    } else {
      await communityApi.createMod(payload)
      ElMessage.success('已新增 Mod')
    }
    modDialogVisible.value = false
    await fetchAll()
  } catch (e) {
    ElMessage.error(errMsg(e, '保存失败'))
  } finally {
    modSaving.value = false
  }
}

async function handleDeleteMod(mod: ModItem) {
  try {
    await ElMessageBox.confirm(
      `确定删除 Mod「${mod.name}」吗？（关联的历史公告会保留为通用公告）`,
      '删除确认',
      {
        type: 'warning',
        confirmButtonText: '删除',
        cancelButtonText: '取消',
      },
    )
  } catch {
    return
  }
  try {
    await communityApi.deleteMod(mod.id)
    if (selectedModId.value === mod.id) selectedModId.value = ''
    ElMessage.success('已删除 Mod')
    await fetchAll()
  } catch (e) {
    ElMessage.error(errMsg(e, '删除失败'))
  }
}

function openCreateAnnouncement() {
  editingAnnId.value = null
  annForm.mod_id = selectedModId.value || null
  annForm.title = ''
  annForm.version = ''
  annForm.content = ''
  annForm.pinned = false
  annDialogVisible.value = true
}

function openEditAnnouncement(ann: ModAnnouncementItem) {
  editingAnnId.value = ann.id
  annForm.mod_id = ann.mod_id || null
  annForm.title = ann.title
  annForm.version = ann.version || ''
  annForm.content = ann.content || ''
  annForm.pinned = !!ann.pinned
  annDialogVisible.value = true
}

async function handleSaveAnnouncement() {
  const title = annForm.title.trim()
  if (!title) {
    ElMessage.warning('请填写公告标题')
    return
  }
  annSaving.value = true
  try {
    const payload = {
      mod_id: annForm.mod_id || null,
      title,
      version: annForm.version.trim(),
      content: annForm.content.trim(),
      pinned: !!annForm.pinned,
    }
    if (editingAnnId.value) {
      await communityApi.updateAnnouncement(editingAnnId.value, payload)
      ElMessage.success('已更新公告')
    } else {
      await communityApi.createAnnouncement(payload)
      ElMessage.success('已发布公告')
    }
    annDialogVisible.value = false
    await fetchAll()
  } catch (e) {
    ElMessage.error(errMsg(e, '保存公告失败'))
  } finally {
    annSaving.value = false
  }
}

async function togglePin(ann: ModAnnouncementItem) {
  try {
    await communityApi.updateAnnouncement(ann.id, { pinned: !ann.pinned })
    ElMessage.success(ann.pinned ? '已取消置顶' : '已置顶')
    await fetchAll()
  } catch (e) {
    ElMessage.error(errMsg(e, '操作失败'))
  }
}

async function handleDeleteAnnouncement(ann: ModAnnouncementItem) {
  try {
    await ElMessageBox.confirm(`确定删除公告「${ann.title}」吗？`, '删除确认', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await communityApi.deleteAnnouncement(ann.id)
    ElMessage.success('已删除公告')
    await fetchAll()
  } catch (e) {
    ElMessage.error(errMsg(e, '删除失败'))
  }
}

onMounted(fetchAll)
</script>

<style scoped>
.mods-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 1120px;
  margin: 0 auto;
}

.page-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}

.page-title {
  color: var(--text-primary);
  font-family: var(--font-display);
  letter-spacing: -0.6px;
  margin: 0 0 4px;
  font-size: 24px;
  font-weight: 400;
}

.page-subtitle {
  color: var(--text-secondary);
  margin: 0;
  font-size: 13px;
}

.subtitle-tip {
  margin-left: 6px;
  color: var(--text-muted);
  border-bottom: 1px dashed var(--border-strong);
  font-size: 12px;
  cursor: help;
}

.header-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.section-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.section-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}

.section-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
}

.section-title {
  color: var(--text-primary);
  margin: 0;
  font-size: 16px;
  font-weight: 600;
}

.section-count {
  color: var(--text-muted);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.state-box {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  text-align: center;
  color: var(--text-secondary);
  padding: 24px 16px;
}

.empty-title {
  color: var(--text-primary);
  margin: 0 0 6px;
  font-size: 15px;
}

.empty-hint {
  color: var(--text-muted);
  margin: 0;
  font-size: 13px;
}

.mods-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
  gap: 10px;
}

.mod-card {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.mod-head {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px 0;
}

.mod-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.mod-name {
  color: var(--text-primary);
  font-size: 17px;
  font-weight: 600;
}

.mod-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.mod-size {
  color: var(--text-muted);
  font-size: 12px;
}

.mod-summary {
  color: var(--text-secondary);
  flex: 1;
  margin: 8px 14px 0;
  font-size: 13px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.mod-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 10px 14px 12px;
}

.dl-link {
  text-decoration: none;
}

.card-admin-bar {
  border-top: 1px solid var(--border-subtle);
  background: var(--bg-hover);
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 6px 12px;
}

.sort-badge {
  color: var(--text-muted);
  font-size: 12px;
}

.ann-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ann-card {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
}

.ann-card.pinned {
  border-color: var(--accent);
}

.ann-top {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
}

.ann-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.ann-title {
  color: var(--text-primary);
  margin: 0;
  font-size: 15px;
  font-weight: 600;
}

.ann-time {
  color: var(--text-muted);
  white-space: nowrap;
  font-size: 12px;
}

.ann-content {
  color: var(--text-secondary);
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 13px;
  line-height: 1.65;
}

.ann-admin-bar {
  border-top: 1px solid var(--border-subtle);
  display: flex;
  justify-content: flex-end;
  align-items: center;
  gap: 4px;
  padding-top: 8px;
}

.upload-row {
  display: flex;
  gap: 8px;
  width: 100%;
}

@media (max-width: 768px) {
  .mods-page {
    gap: 14px;
  }
  .page-title {
    font-size: 22px;
  }
  .mods-grid {
    grid-template-columns: 1fr;
  }
  .ann-filter {
    width: 100%;
  }
  .ann-filter :deep(.el-select) {
    width: 100% !important;
  }
  .upload-row {
    flex-wrap: wrap;
  }
  .upload-row :deep(.el-input) {
    flex: 1 1 180px;
    min-width: 0;
  }
  .mod-head {
    padding: 12px 12px 0;
  }
  .mod-summary {
    margin: 8px 12px 0;
  }
  .mod-actions {
    padding: 10px 12px 12px;
  }
  .ann-card {
    padding: 12px;
  }
}
</style>
