<template>
  <!--
    依据生产构建产物 MangoLinksView-DMtfHGGz.js / MangoLinksView-BvQu0hXc.css（2026-12-27 09:34）
    1:1 还原为干净 Vue 3 + TypeScript 源码；若原部署设备后续推送原始源码，可按需核对覆盖。
  -->
  <div class="mango-links-page">
    <div class="page-header">
      <div>
        <h2 class="page-title">芒果方块链接导航</h2>
        <p class="page-subtitle">服务器相关站点入口</p>
      </div>
      <div class="header-actions">
        <el-button v-if="isAdmin" type="primary" @click="openCreate">
          + 新增链接
        </el-button>
      </div>
    </div>

    <div class="filter-bar">
      <el-input
        v-model="keyword"
        placeholder="搜索名称、简介或网址…"
        clearable
        class="search-input"
      />
      <div class="category-filter">
        <button
          type="button"
          class="category-filter-btn"
          :class="{ active: activeCategory === '' }"
          @click="activeCategory = ''"
        >
          全部 ({{ links.length }})
        </button>
        <button
          v-for="cat in categories"
          :key="cat"
          type="button"
          class="category-filter-btn"
          :class="{ active: activeCategory === cat }"
          @click="activeCategory = cat"
        >
          {{ cat }} ({{ countByCategory(cat) }})
        </button>
      </div>
    </div>

    <div v-if="loading" class="state-box">正在加载链接…</div>

    <div v-else-if="groupedLinks.length === 0" class="state-box">
      <p class="empty-title">
        {{ links.length === 0 ? '暂未添加任何芒果方块链接' : '没有匹配的链接' }}
      </p>
      <p v-if="links.length === 0 && isAdmin" class="empty-hint">
        点击「新增链接」添加。
      </p>
      <el-button v-if="links.length === 0 && isAdmin" type="primary" @click="openCreate">
        立即添加
      </el-button>
    </div>

    <div v-else class="groups-wrap">
      <section v-for="group in groupedLinks" :key="group.category" class="link-group">
        <div class="group-header">
          <h3 class="group-title">{{ group.category }}</h3>
          <span class="group-count">{{ group.items.length }} 条</span>
        </div>
        <div class="cards-grid">
          <div v-for="item in group.items" :key="item.id" class="link-card">
            <a
              :href="safeHref(item.url)"
              target="_blank"
              rel="noopener noreferrer"
              class="card-main"
            >
              <div class="card-top">
                <span class="card-title">{{ item.title }}</span>
                <el-tag v-if="item.tag" size="small" effect="plain">{{ item.tag }}</el-tag>
              </div>
              <p v-if="item.description" class="card-desc">{{ item.description }}</p>
              <div class="card-url">
                <span class="url-host">{{ extractHost(item.url) }}</span>
                <span class="url-arrow">↗</span>
              </div>
            </a>
            <div v-if="isAdmin" class="card-admin-bar">
              <span class="sort-badge">排序 {{ item.sort_order }}</span>
              <div class="admin-btns">
                <el-button size="small" text type="primary" @click="openEdit(item)">编辑</el-button>
                <el-button size="small" text type="danger" @click="handleDelete(item)">删除</el-button>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>

    <el-dialog
      v-model="dialogVisible"
      :title="editingId ? '编辑链接' : '新增链接'"
      width="500px"
      destroy-on-close
    >
      <el-form :model="form" label-width="84px" @submit.prevent="handleSave">
        <el-form-item label="名称" required>
          <el-input
            v-model="form.title"
            maxlength="100"
            placeholder="例如：芒果方块官网"
          />
        </el-form-item>
        <el-form-item label="链接地址" required>
          <el-input
            v-model="form.url"
            maxlength="1000"
            placeholder="https://..."
          />
        </el-form-item>
        <el-form-item label="分类">
          <el-select
            v-model="form.category"
            filterable
            allow-create
            default-first-option
            placeholder="选择或输入新分类"
            style="width: 100%"
          >
            <el-option
              v-for="cat in categoryOptions"
              :key="cat"
              :label="cat"
              :value="cat"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="标签">
          <el-input
            v-model="form.tag"
            maxlength="32"
            placeholder="可选，如 官方 / 地图 / 开源"
          />
        </el-form-item>
        <el-form-item label="简介">
          <el-input
            v-model="form.description"
            type="textarea"
            :rows="3"
            maxlength="1000"
            show-word-limit
            placeholder="简单说明这个网站有什么用"
          />
        </el-form-item>
        <el-form-item label="排序值">
          <el-input-number v-model="form.sort_order" :step="10" controls-position="right" />
          <span class="field-hint">数字越小越靠前</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="handleSave">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useAuthStore } from '@/stores/auth'
import { errMsg } from '@/utils/error'
import { communityApi, type MangoLinkItem } from '@/api/community'

const DEFAULT_CATEGORIES = ['常用站点', '地图与百科', '工具与Mod', '社区与反馈'] as const

const authStore = useAuthStore()
const isAdmin = computed(() => authStore.isAdmin)

const loading = ref(false)
const saving = ref(false)
const links = ref<MangoLinkItem[]>([])
const keyword = ref('')
const activeCategory = ref('')

const dialogVisible = ref(false)
const editingId = ref<string | null>(null)
const form = reactive({
  title: '',
  url: '',
  category: '常用站点',
  description: '',
  tag: '',
  sort_order: 0,
})

const categories = computed(() => {
  const seen = new Set<string>()
  const list: string[] = []
  for (const item of links.value) {
    const cat = (item.category || '常用站点').trim() || '常用站点'
    if (!seen.has(cat)) {
      seen.add(cat)
      list.push(cat)
    }
  }
  return list
})

const categoryOptions = computed(() => {
  return Array.from(new Set<string>([...DEFAULT_CATEGORIES, ...categories.value]))
})

function countByCategory(cat: string): number {
  return links.value.filter((item) => ((item.category || '常用站点').trim() || '常用站点') === cat).length
}

const filteredLinks = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return links.value.filter((item) => {
    const cat = (item.category || '常用站点').trim() || '常用站点'
    if (activeCategory.value && cat !== activeCategory.value) return false
    if (!kw) return true
    return (
      item.title.toLowerCase().includes(kw)
      || (item.description || '').toLowerCase().includes(kw)
      || (item.tag || '').toLowerCase().includes(kw)
      || item.url.toLowerCase().includes(kw)
    )
  })
})

const groupedLinks = computed(() => {
  const map = new Map<string, MangoLinkItem[]>()
  for (const item of filteredLinks.value) {
    const cat = (item.category || '常用站点').trim() || '常用站点'
    if (!map.has(cat)) map.set(cat, [])
    map.get(cat)!.push(item)
  }
  return Array.from(map.entries()).map(([category, items]) => ({ category, items }))
})

function extractHost(url: string): string {
  try {
    return new URL(url).host
  } catch {
    return url
  }
}

/** 前端兜底校验协议，防止异常数据渲染 javascript: 伪协议链接 */
function safeHref(url: string): string {
  return /^https?:\/\//i.test(url.trim()) ? url.trim() : '#'
}

async function fetchLinks() {
  loading.value = true
  try {
    const { data } = await communityApi.listMangoLinks()
    links.value = data.items || []
  } catch (e) {
    ElMessage.error(errMsg(e, '加载链接失败'))
  } finally {
    loading.value = false
  }
}

function resetForm() {
  form.title = ''
  form.url = ''
  form.category = activeCategory.value || '常用站点'
  form.description = ''
  form.tag = ''
  form.sort_order = 0
}

function openCreate() {
  editingId.value = null
  resetForm()
  dialogVisible.value = true
}

function openEdit(item: MangoLinkItem) {
  editingId.value = item.id
  form.title = item.title
  form.url = item.url
  form.category = item.category || '常用站点'
  form.description = item.description || ''
  form.tag = item.tag || ''
  form.sort_order = item.sort_order || 0
  dialogVisible.value = true
}

async function handleSave() {
  const title = form.title.trim()
  const url = form.url.trim()
  if (!title) {
    ElMessage.warning('请填写链接名称')
    return
  }
  if (!/^https?:\/\/\S+/i.test(url)) {
    ElMessage.warning('链接地址必须以 http:// 或 https:// 开头')
    return
  }

  saving.value = true
  try {
    const payload = {
      title,
      url,
      category: (form.category || '').trim() || '常用站点',
      description: (form.description || '').trim(),
      tag: (form.tag || '').trim(),
      sort_order: Number(form.sort_order) || 0,
    }
    if (editingId.value) {
      await communityApi.updateMangoLink(editingId.value, payload)
      ElMessage.success('已更新链接')
    } else {
      await communityApi.createMangoLink(payload)
      ElMessage.success('已新增链接')
    }
    dialogVisible.value = false
    await fetchLinks()
  } catch (e) {
    ElMessage.error(errMsg(e, '保存失败'))
  } finally {
    saving.value = false
  }
}

async function handleDelete(item: MangoLinkItem) {
  try {
    await ElMessageBox.confirm(`确定删除链接「${item.title}」吗？`, '删除确认', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await communityApi.deleteMangoLink(item.id)
    ElMessage.success('已删除链接')
    await fetchLinks()
  } catch (e) {
    ElMessage.error(errMsg(e, '删除失败'))
  }
}

onMounted(fetchLinks)
</script>

<style scoped>
.mango-links-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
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

.filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
}

.search-input {
  max-width: 300px;
  flex: 1 1 220px;
  min-width: 0;
}

.category-filter {
  display: flex;
  flex-wrap: wrap;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  background: var(--bg-card);
}

.category-filter-btn {
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-secondary);
  cursor: pointer;
  transition: background-color 0.15s var(--ease-out), border-color 0.15s var(--ease-out),
    color 0.15s var(--ease-out);
  border-radius: 4px;
  padding: 4px 10px;
  font-size: 12px;
  line-height: 1.4;
}

.category-filter-btn:hover {
  background: var(--bg-hover);
  color: var(--text-primary);
}

.category-filter-btn.active {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}

.state-box {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  text-align: center;
  color: var(--text-secondary);
  padding: 28px 16px;
}

.empty-title {
  color: var(--text-primary);
  margin: 0 0 8px;
  font-size: 15px;
}

.empty-hint {
  color: var(--text-muted);
  margin: 0 0 16px;
  font-size: 13px;
}

.groups-wrap {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.link-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.group-header {
  display: flex;
  align-items: center;
  gap: 8px;
}

.group-title {
  color: var(--text-primary);
  margin: 0;
  font-size: 15px;
  font-weight: 600;
}

.group-count {
  color: var(--text-muted);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.cards-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 10px;
}

.link-card {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  transition: border-color 0.15s var(--ease-out);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.link-card:hover {
  border-color: var(--accent);
}

.card-main {
  color: inherit;
  display: flex;
  flex-direction: column;
  flex: 1;
  gap: 6px;
  padding: 12px 14px;
  text-decoration: none;
  min-width: 0;
}

.card-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.card-title {
  color: var(--text-primary);
  font-size: 15px;
  font-weight: 600;
  overflow-wrap: anywhere;
}

.card-desc {
  color: var(--text-secondary);
  flex: 1;
  margin: 0;
  font-size: 13px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.card-url {
  color: var(--text-muted);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding-top: 2px;
  font-size: 12px;
}

.url-host {
  text-overflow: ellipsis;
  white-space: nowrap;
  overflow: hidden;
  min-width: 0;
}

.url-arrow {
  color: var(--accent);
  font-weight: 600;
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

.admin-btns {
  display: flex;
  align-items: center;
  gap: 2px;
}

.field-hint {
  color: var(--text-muted);
  margin-left: 10px;
  font-size: 12px;
}

@media (max-width: 768px) {
  .mango-links-page {
    gap: 12px;
  }
  .page-title {
    font-size: 22px;
  }
  .filter-bar {
    flex-direction: column;
    align-items: stretch;
  }
  .search-input {
    max-width: none;
    width: 100%;
    flex: none;
  }
  .category-filter {
    width: 100%;
  }
  .category-filter-btn {
    flex: 1 1 auto;
    text-align: center;
  }
  .cards-grid {
    grid-template-columns: 1fr;
  }
}
</style>
