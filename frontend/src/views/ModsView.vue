<template>
  <div class="mods-page">
    <div class="page-header">
      <div>
        <h2 class="page-title">我的 Mod</h2>
        <p class="page-subtitle">模组下载入口与版本更新公告（站内直链单 IP 限流：每小时 3 次 / 每 24 小时 6 次）</p>
      </div>
      <div v-if="canEdit" class="header-actions">
        <el-button type="primary" @click="openCreateMod">+ 新增 Mod</el-button>
        <el-button @click="openCreateAnn">+ 发布公告</el-button>
      </div>
    </div>

    <!-- 模组下载区 -->
    <section class="section-block">
      <div class="section-header">
        <h3 class="section-title">模组列表</h3>
        <span class="section-count">{{ mods.length }}</span>
      </div>

      <div v-if="loadingMods" class="state-box">正在加载模组列表…</div>

      <div v-else-if="mods.length === 0" class="state-box">
        <p class="empty-title">暂未发布任何 Mod</p>
        <p v-if="canEdit" class="empty-hint">点击「新增 Mod」填写版本信息、下载链接或直接上传 .jar 安装包。</p>
      </div>

      <div v-else class="mods-grid">
        <div v-for="mod in mods" :key="mod.id" class="mod-card">
          <div class="mod-head">
            <div class="mod-title-row">
              <span class="mod-name">{{ mod.name }}</span>
              <el-tag v-if="mod.latest_version" size="small" type="success" effect="plain">
                v{{ mod.latest_version.replace(/^v/i, '') }}
              </el-tag>
            </div>
            <div class="mod-meta">
              <el-tag v-if="mod.mc_version" size="small" effect="plain">MC {{ mod.mc_version }}</el-tag>
              <el-tag v-if="mod.loader" size="small" effect="plain">{{ mod.loader }}</el-tag>
              <span v-if="mod.file_size" class="mod-size">{{ mod.file_size }}</span>
            </div>
          </div>

          <p v-if="mod.summary" class="mod-summary">{{ mod.summary }}</p>

          <div class="mod-actions">
            <a
              v-if="mod.download_url"
              :href="mod.download_url"
              target="_blank"
              rel="noopener noreferrer"
              class="el-button el-button--primary el-button--small dl-link"
            >
              下载安装包
            </a>
            <el-button v-else size="small" disabled>暂无下载链接</el-button>

            <a
              v-if="mod.repo_url"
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
              @click="filterModId = filterModId === mod.id ? '' : mod.id"
            >
              {{ filterModId === mod.id ? '取消筛选公告' : '查看相关公告' }}
            </el-button>
          </div>

          <div v-if="canEdit" class="card-admin-bar">
            <span class="sort-badge">排序 {{ mod.sort_order }}</span>
            <div>
              <el-button size="small" text type="primary" @click="openEditMod(mod)">编辑</el-button>
              <el-button size="small" text type="danger" @click="removeMod(mod)">删除</el-button>
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- 更新公告区 -->
    <section class="section-block">
      <div class="section-header">
        <div class="section-title-group">
          <h3 class="section-title">更新公告</h3>
          <span class="section-count">{{ filteredAnnouncements.length }}</span>
        </div>
        <div class="ann-filter" v-if="mods.length > 0">
          <el-select v-model="filterModId" clearable placeholder="按 Mod 筛选" size="small" style="width: 180px">
            <el-option v-for="m in mods" :key="m.id" :label="m.name" :value="m.id" />
          </el-select>
        </div>
      </div>

      <div v-if="loadingAnns" class="state-box">正在加载更新公告…</div>

      <div v-else-if="filteredAnnouncements.length === 0" class="state-box">
        <p class="empty-title">{{ announcements.length === 0 ? '暂无更新公告' : '该筛选下暂无公告' }}</p>
        <p v-if="canEdit && announcements.length === 0" class="empty-hint">点击「发布公告」编写版本更新内容。</p>
      </div>

      <div v-else class="ann-list">
        <article v-for="ann in filteredAnnouncements" :key="ann.id" class="ann-card" :class="{ pinned: ann.pinned }">
          <div class="ann-top">
            <div class="ann-title-row">
              <el-tag v-if="ann.pinned" size="small" type="warning" effect="dark">置顶</el-tag>
              <h4 class="ann-title">{{ ann.title }}</h4>
              <el-tag v-if="ann.version" size="small" type="success" effect="plain">
                v{{ ann.version.replace(/^v/i, '') }}
              </el-tag>
              <el-tag v-if="ann.mod_id && modName(ann.mod_id)" size="small" effect="plain">
                {{ modName(ann.mod_id) }}
              </el-tag>
            </div>
            <span class="ann-time">{{ fmtDate(ann.published_at || ann.created_at) }}</span>
          </div>

          <div v-if="ann.content" class="ann-content">{{ ann.content }}</div>

          <div v-if="canEdit" class="ann-admin-bar">
            <el-button size="small" text @click="togglePin(ann)">
              {{ ann.pinned ? '取消置顶' : '置顶' }}
            </el-button>
            <el-button size="small" text type="primary" @click="openEditAnn(ann)">编辑</el-button>
            <el-button size="small" text type="danger" @click="removeAnn(ann)">删除</el-button>
          </div>
        </article>
      </div>
    </section>

    <!-- 新增/编辑 Mod 弹窗 -->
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
          <el-select v-model="modForm.loader" filterable allow-create default-first-option style="width: 100%">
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
              @change="onFileSelected"
            />
            <el-button :loading="uploading" @click="triggerFileUpload">上传文件</el-button>
          </div>
        </el-form-item>
        <el-form-item label="文件大小">
          <el-input v-model="modForm.file_size" maxlength="40" placeholder="可选，上传后自动填入" />
        </el-form-item>
        <el-form-item label="仓库地址">
          <el-input v-model="modForm.repo_url" maxlength="1000" placeholder="可选，https://github.com/..." />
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
        <el-button type="primary" :loading="savingMod" @click="submitMod">保存</el-button>
      </template>
    </el-dialog>

    <!-- 发布/编辑公告弹窗 -->
    <el-dialog
      v-model="annDialogVisible"
      :title="editingAnnId ? '编辑公告' : '发布更新公告'"
      width="580px"
      destroy-on-close
    >
      <el-form :model="annForm" label-width="84px">
        <el-form-item label="标题" required>
          <el-input v-model="annForm.title" maxlength="150" placeholder="例如：VMTools 5.21.0 更新公告" />
        </el-form-item>
        <el-form-item label="关联 Mod">
          <el-select v-model="annForm.mod_id" clearable placeholder="留空表示通用公告" style="width: 100%">
            <el-option v-for="m in mods" :key="m.id" :label="m.name" :value="m.id" />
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
        <el-button type="primary" :loading="savingAnn" @click="submitAnn">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  communityApi,
  type ModAnnouncement,
  type ModAnnouncementPayload,
  type ModItem,
  type ModItemPayload,
} from '@/api/community'
import { useAuthStore } from '@/stores/auth'
import { errMsg } from '@/utils/error'
import { fmtApiTime } from '@/utils/time'

const authStore = useAuthStore()
const canEdit = computed(() => authStore.isAdmin)

const mods = ref<ModItem[]>([])
const announcements = ref<ModAnnouncement[]>([])
const loadingMods = ref(false)
const loadingAnns = ref(false)
const filterModId = ref('')

const modDialogVisible = ref(false)
const editingModId = ref<string | null>(null)
const savingMod = ref(false)
const uploading = ref(false)
const fileInputRef = ref<HTMLInputElement | null>(null)

const modForm = reactive<ModItemPayload>({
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
const savingAnn = ref(false)

const annForm = reactive<ModAnnouncementPayload>({
  mod_id: null,
  title: '',
  version: '',
  content: '',
  pinned: false,
})

const filteredAnnouncements = computed(() => {
  if (!filterModId.value) return announcements.value
  return announcements.value.filter(a => a.mod_id === filterModId.value)
})

function modName(modId: string): string {
  return mods.value.find(m => m.id === modId)?.name || ''
}

function fmtDate(iso: string | null): string {
  if (!iso) return ''
  try {
    return fmtApiTime(iso, {
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    })
  } catch {
    return iso
  }
}

async function loadAll() {
  loadingMods.value = true
  loadingAnns.value = true
  try {
    const [mRes, aRes] = await Promise.all([
      communityApi.listMods(),
      communityApi.listAnnouncements(),
    ])
    mods.value = mRes.data.items || []
    announcements.value = aRes.data.items || []
  } catch (e: any) {
    ElMessage.error(errMsg(e, '加载模组数据失败'))
  } finally {
    loadingMods.value = false
    loadingAnns.value = false
  }
}

// ── Mod 管理 ──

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

function triggerFileUpload() {
  fileInputRef.value?.click()
}

async function onFileSelected(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  uploading.value = true
  try {
    const { data } = await communityApi.uploadModFile(file)
    modForm.download_url = data.url
    if (data.size_label) modForm.file_size = data.size_label
    ElMessage.success(`已上传：${data.filename}`)
  } catch (err: any) {
    ElMessage.error(errMsg(err, '上传失败'))
  } finally {
    uploading.value = false
  }
}

function isSafeDownloadUrl(url: string): boolean {
  if (!url) return true
  if (url.startsWith('/api/community/mods/download/') && !url.includes('..')) return true
  return /^https?:\/\/\S+/i.test(url)
}

async function submitMod() {
  const name = modForm.name.trim()
  if (!name) {
    ElMessage.warning('请填写 Mod 名称')
    return
  }
  const downloadUrl = modForm.download_url.trim()
  const repoUrl = modForm.repo_url.trim()
  if (!isSafeDownloadUrl(downloadUrl)) {
    ElMessage.warning('下载地址须为 http(s):// 或站内 /api/community/mods/download/ 路径')
    return
  }
  if (repoUrl && !/^https?:\/\/\S+/i.test(repoUrl)) {
    ElMessage.warning('仓库地址须以 http:// 或 https:// 开头')
    return
  }
  savingMod.value = true
  try {
    const payload: ModItemPayload = {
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
    await loadAll()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '保存失败'))
  } finally {
    savingMod.value = false
  }
}

async function removeMod(mod: ModItem) {
  try {
    await ElMessageBox.confirm(`确定删除 Mod「${mod.name}」吗？（关联的历史公告会保留为通用公告）`, '删除确认', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await communityApi.deleteMod(mod.id)
    if (filterModId.value === mod.id) filterModId.value = ''
    ElMessage.success('已删除 Mod')
    await loadAll()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '删除失败'))
  }
}

// ── 公告管理 ──

function openCreateAnn() {
  editingAnnId.value = null
  annForm.mod_id = filterModId.value || null
  annForm.title = ''
  annForm.version = ''
  annForm.content = ''
  annForm.pinned = false
  annDialogVisible.value = true
}

function openEditAnn(ann: ModAnnouncement) {
  editingAnnId.value = ann.id
  annForm.mod_id = ann.mod_id || null
  annForm.title = ann.title
  annForm.version = ann.version || ''
  annForm.content = ann.content || ''
  annForm.pinned = Boolean(ann.pinned)
  annDialogVisible.value = true
}

async function submitAnn() {
  const title = annForm.title.trim()
  if (!title) {
    ElMessage.warning('请填写公告标题')
    return
  }
  savingAnn.value = true
  try {
    const payload: ModAnnouncementPayload = {
      mod_id: annForm.mod_id || null,
      title,
      version: annForm.version.trim(),
      content: annForm.content.trim(),
      pinned: Boolean(annForm.pinned),
    }
    if (editingAnnId.value) {
      await communityApi.updateAnnouncement(editingAnnId.value, payload)
      ElMessage.success('已更新公告')
    } else {
      await communityApi.createAnnouncement(payload)
      ElMessage.success('已发布公告')
    }
    annDialogVisible.value = false
    await loadAll()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '保存公告失败'))
  } finally {
    savingAnn.value = false
  }
}

async function togglePin(ann: ModAnnouncement) {
  try {
    await communityApi.updateAnnouncement(ann.id, { pinned: !ann.pinned })
    ElMessage.success(ann.pinned ? '已取消置顶' : '已置顶')
    await loadAll()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '操作失败'))
  }
}

async function removeAnn(ann: ModAnnouncement) {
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
    await loadAll()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '删除失败'))
  }
}

onMounted(loadAll)
</script>

<style scoped>
.mods-page {
  max-width: 1120px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 24px;
}

.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.page-title {
  color: var(--text-primary);
  font-family: var(--font-display);
  font-size: 24px;
  font-weight: 400;
  letter-spacing: -0.6px;
  margin: 0 0 6px;
}

.page-subtitle {
  color: var(--text-secondary);
  font-size: 13px;
  margin: 0;
}

.header-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.section-block {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.section-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.section-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
}

.section-title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--text-primary);
}

.section-count {
  font-size: 12px;
  color: var(--text-muted);
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: 999px;
  padding: 1px 8px;
}

.state-box {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  padding: 32px 20px;
  text-align: center;
  color: var(--text-secondary);
}

.empty-title {
  margin: 0 0 6px;
  font-size: 15px;
  color: var(--text-primary);
}

.empty-hint {
  margin: 0;
  font-size: 13px;
  color: var(--text-muted);
}

.mods-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: 14px;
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
  padding: 14px 16px 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.mod-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.mod-name {
  font-size: 17px;
  font-weight: 600;
  color: var(--text-primary);
}

.mod-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.mod-size {
  font-size: 12px;
  color: var(--text-muted);
}

.mod-summary {
  margin: 10px 16px 0;
  font-size: 13px;
  line-height: 1.55;
  color: var(--text-secondary);
  flex: 1;
}

.mod-actions {
  padding: 14px 16px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.dl-link {
  text-decoration: none;
}

.card-admin-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 12px;
  border-top: 1px solid var(--border-subtle);
  background: var(--bg-hover);
}

.sort-badge {
  font-size: 12px;
  color: var(--text-muted);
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
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.ann-card.pinned {
  border-color: var(--accent);
}

.ann-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.ann-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ann-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.ann-time {
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
}

.ann-content {
  font-size: 13px;
  line-height: 1.65;
  color: var(--text-secondary);
  white-space: pre-wrap;
  word-break: break-word;
}

.ann-admin-bar {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
  padding-top: 8px;
  border-top: 1px solid var(--border-subtle);
}

.upload-row {
  display: flex;
  gap: 8px;
  width: 100%;
}
</style>
