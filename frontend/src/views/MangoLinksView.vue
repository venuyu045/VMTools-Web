<template>
  <div class="mango-links-page">
    <div class="page-header">
      <div>
        <h2 class="page-title">芒果方块链接导航</h2>
        <p class="page-subtitle">汇总与芒果方块服务器相关的官网、地图、百科、工具与社区入口</p>
      </div>
      <div class="header-actions">
        <el-button v-if="canEdit" type="primary" @click="openCreateDialog">
          + 新增链接
        </el-button>
      </div>
    </div>

    <!-- 筛选栏 -->
    <div class="filter-bar">
      <el-input
        v-model="keyword"
        placeholder="搜索名称、简介或网址…"
        clearable
        class="search-input"
      />
      <div class="category-chips">
        <button
          class="chip-btn"
          :class="{ active: selectedCategory === '' }"
          @click="selectedCategory = ''"
        >
          全部 ({{ links.length }})
        </button>
        <button
          v-for="cat in categories"
          :key="cat"
          class="chip-btn"
          :class="{ active: selectedCategory === cat }"
          @click="selectedCategory = cat"
        >
          {{ cat }} ({{ categoryCount(cat) }})
        </button>
      </div>
    </div>

    <div v-if="loading" class="state-box">正在加载链接…</div>

    <div v-else-if="groupedLinks.length === 0" class="state-box">
      <p class="empty-title">{{ links.length === 0 ? '暂未添加任何芒果方块链接' : '没有匹配的链接' }}</p>
      <p v-if="links.length === 0 && canEdit" class="empty-hint">
        点击右上角「新增链接」添加官网、BlueMap、Wiki、Mod 仓库等常用地址。
      </p>
      <el-button v-if="links.length === 0 && canEdit" type="primary" @click="openCreateDialog">
        立即添加
      </el-button>
    </div>

    <!-- 分类卡片网格 -->
    <div v-else class="groups-wrap">
      <section v-for="group in groupedLinks" :key="group.category" class="link-group">
        <div class="group-header">
          <h3 class="group-title">{{ group.category }}</h3>
          <span class="group-count">{{ group.items.length }}</span>
        </div>

        <div class="cards-grid">
          <div v-for="item in group.items" :key="item.id" class="link-card">
            <a
              :href="item.url"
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

            <div v-if="canEdit" class="card-admin-bar">
              <span class="sort-badge">排序 {{ item.sort_order }}</span>
              <div class="admin-btns">
                <el-button size="small" text type="primary" @click="openEditDialog(item)">编辑</el-button>
                <el-button size="small" text type="danger" @click="removeLink(item)">删除</el-button>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>

    <!-- 新增/编辑弹窗（仅管理员） -->
    <el-dialog
      v-model="dialogVisible"
      :title="editingId ? '编辑链接' : '新增链接'"
      width="500px"
      destroy-on-close
    >
      <el-form :model="form" label-width="84px" @submit.prevent="submitForm">
        <el-form-item label="名称" required>
          <el-input v-model="form.title" maxlength="100" placeholder="例如：芒果方块官网" />
        </el-form-item>
        <el-form-item label="链接地址" required>
          <el-input v-model="form.url" maxlength="1000" placeholder="https://..." />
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
            <el-option v-for="c in suggestedCategories" :key="c" :label="c" :value="c" />
          </el-select>
        </el-form-item>
        <el-form-item label="标签">
          <el-input v-model="form.tag" maxlength="32" placeholder="可选，如 官方 / 地图 / 开源" />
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
        <el-button type="primary" :loading="saving" @click="submitForm">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { communityApi, type MangoLink, type MangoLinkPayload } from '@/api/community'
import { useAuthStore } from '@/stores/auth'
import { errMsg } from '@/utils/error'

const authStore = useAuthStore()
const canEdit = computed(() => authStore.isAdmin)

const loading = ref(false)
const saving = ref(false)
const links = ref<MangoLink[]>([])
const keyword = ref('')
const selectedCategory = ref('')

const dialogVisible = ref(false)
const editingId = ref<string | null>(null)
const form = reactive<MangoLinkPayload>({
  title: '',
  url: '',
  category: '常用站点',
  description: '',
  tag: '',
  sort_order: 0,
})

const DEFAULT_CATEGORIES = ['常用站点', '地图与百科', '工具与Mod', '社区与反馈']

const categories = computed(() => {
  const seen = new Set<string>()
  const out: string[] = []
  for (const item of links.value) {
    const c = (item.category || '常用站点').trim() || '常用站点'
    if (!seen.has(c)) {
      seen.add(c)
      out.push(c)
    }
  }
  return out
})

const suggestedCategories = computed(() => {
  const set = new Set<string>([...DEFAULT_CATEGORIES, ...categories.value])
  return Array.from(set)
})

function categoryCount(cat: string): number {
  return links.value.filter(i => (i.category || '常用站点') === cat).length
}

const filteredLinks = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  return links.value.filter(item => {
    if (selectedCategory.value && (item.category || '常用站点') !== selectedCategory.value) {
      return false
    }
    if (!q) return true
    return (
      item.title.toLowerCase().includes(q)
      || (item.description || '').toLowerCase().includes(q)
      || (item.tag || '').toLowerCase().includes(q)
      || item.url.toLowerCase().includes(q)
    )
  })
})

const groupedLinks = computed(() => {
  const map = new Map<string, MangoLink[]>()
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

async function loadLinks() {
  loading.value = true
  try {
    const { data } = await communityApi.listMangoLinks()
    links.value = data.items || []
  } catch (e: any) {
    ElMessage.error(errMsg(e, '加载链接失败'))
  } finally {
    loading.value = false
  }
}

function resetForm() {
  form.title = ''
  form.url = ''
  form.category = selectedCategory.value || '常用站点'
  form.description = ''
  form.tag = ''
  form.sort_order = 0
}

function openCreateDialog() {
  editingId.value = null
  resetForm()
  dialogVisible.value = true
}

function openEditDialog(item: MangoLink) {
  editingId.value = item.id
  form.title = item.title
  form.url = item.url
  form.category = item.category || '常用站点'
  form.description = item.description || ''
  form.tag = item.tag || ''
  form.sort_order = item.sort_order || 0
  dialogVisible.value = true
}

async function submitForm() {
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
    const payload: MangoLinkPayload = {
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
    await loadLinks()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '保存失败'))
  } finally {
    saving.value = false
  }
}

async function removeLink(item: MangoLink) {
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
    await loadLinks()
  } catch (e: any) {
    ElMessage.error(errMsg(e, '删除失败'))
  }
}

onMounted(loadLinks)
</script>

<style scoped>
.mango-links-page {
  max-width: 1120px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 18px;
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

.filter-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.search-input {
  max-width: 300px;
}

.category-chips {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.chip-btn {
  border: 1px solid var(--border-default);
  background: var(--bg-card);
  color: var(--text-secondary);
  border-radius: 999px;
  padding: 5px 12px;
  font-size: 12px;
  cursor: pointer;
  transition: all 150ms var(--ease-out);
}

.chip-btn:hover {
  border-color: var(--accent);
  color: var(--text-primary);
}

.chip-btn.active {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent);
}

.state-box {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  padding: 40px 20px;
  text-align: center;
  color: var(--text-secondary);
}

.empty-title {
  margin: 0 0 8px;
  font-size: 15px;
  color: var(--text-primary);
}

.empty-hint {
  margin: 0 0 16px;
  font-size: 13px;
  color: var(--text-muted);
}

.groups-wrap {
  display: flex;
  flex-direction: column;
  gap: 20px;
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
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.group-count {
  font-size: 12px;
  color: var(--text-muted);
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: 999px;
  padding: 1px 8px;
}

.cards-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 12px;
}

.link-card {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  transition: border-color 150ms var(--ease-out), transform 150ms var(--ease-out);
}

.link-card:hover {
  border-color: var(--accent);
  transform: translateY(-1px);
}

.card-main {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 14px 16px;
  text-decoration: none;
  color: inherit;
}

.card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.card-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.card-desc {
  margin: 0;
  font-size: 13px;
  line-height: 1.5;
  color: var(--text-secondary);
  flex: 1;
}

.card-url {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: var(--text-muted);
  padding-top: 4px;
}

.url-host {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.url-arrow {
  color: var(--accent);
  font-weight: 600;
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

.admin-btns {
  display: flex;
  align-items: center;
  gap: 2px;
}

.field-hint {
  margin-left: 10px;
  font-size: 12px;
  color: var(--text-muted);
}
</style>
