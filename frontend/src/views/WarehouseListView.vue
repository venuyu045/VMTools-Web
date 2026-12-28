<template>
  <div>
    <div class="page-header">
      <div class="page-header-left">
        <button class="pixel-btn" @click="showCreate = true">+ 新建仓库</button>
        <button class="pixel-btn outline" @click="openGroupManager">分组管理</button>
      </div>
      <div class="group-filter">
        <span class="mono filter-label">分组：</span>
        <el-select v-model="groupFilter" size="small" style="width: 180px">
          <el-option label="全部" value="all" />
          <el-option label="未分组" value="none" />
          <el-option
            v-for="g in warehouseStore.groups"
            :key="g.id"
            :label="`${g.name}（${groupCount(g)}）`"
            :value="g.id"
          />
        </el-select>
      </div>
    </div>
    <div v-if="warehouseStore.warehouses.length === 0" class="empty-text mono">
      -- 暂无仓库，点击上方按钮创建 --
    </div>
    <template v-else>
      <div v-for="sec in displaySections" :key="sec.key" class="group-section">
        <div class="group-section-head" @click="toggleGroup(sec.key)">
          <span class="group-collapse">{{ collapsed.has(sec.key) ? '▸' : '▾' }}</span>
          <h3 class="pixel group-title">{{ sec.label }}</h3>
          <span class="mono group-count">{{ sec.items.length }} 个仓库</span>
        </div>
        <div v-show="!collapsed.has(sec.key)" class="wh-grid">
          <div v-if="sec.items.length === 0" class="empty-text mono">-- 该分组暂无仓库 --</div>
          <div
            v-for="wh in sec.items"
            :key="wh.warehouse_id"
            class="wh-card pixel-card"
            @click="$router.push(`/warehouses/${wh.warehouse_id}`)"
          >
            <div class="wh-header">
              <h3 class="wh-name pixel">{{ wh.name }}</h3>
              <span class="pixel-badge green">
                <span class="badge-dot"></span>
                已同步
              </span>
            </div>
            <div class="wh-stats">
              <div class="wh-stat">
                <span class="wh-stat-val pixel" :title="fmtExact(wh.total_items)">{{ fmtBigNum(wh.total_items || 0) }}</span>
                <span class="wh-stat-lbl mono">物品数</span>
              </div>
              <div class="wh-stat">
                <span class="wh-stat-val pixel" style="color: var(--chart-3)">{{ fmtBigNum(wh.container_count || 0) }}</span>
                <span class="wh-stat-lbl mono">容器数</span>
              </div>
              <div class="wh-stat">
                <span class="wh-stat-val pixel" style="color: var(--chart-2)">{{ wh.material_count || 0 }}</span>
                <span class="wh-stat-lbl mono">物品种类</span>
              </div>
              <div class="wh-stat">
                <span class="wh-stat-val pixel" style="font-size: 13px">{{ fmtTime(wh.last_scan_time) }}</span>
                <span class="wh-stat-lbl mono">上次扫描</span>
              </div>
            </div>
            <div class="wh-actions">
              <button class="pixel-btn" style="flex: 1; padding: 10px 0; font-size: 13px">详情</button>
              <button class="pixel-btn outline" style="flex: 1; padding: 10px 0; font-size: 13px" @click.stop="openEdit(wh)">编辑</button>
            </div>
          </div>
        </div>
      </div>
    </template>

    <el-dialog v-model="showCreate" title="创建仓库" width="480px">
      <el-form :model="createForm" label-width="100px">
        <el-form-item label="名称">
          <el-input v-model="createForm.name" placeholder="仓库名称" />
        </el-form-item>
        <el-form-item label="前往指令">
          <el-input v-model="createForm.teleport_cmd" placeholder="例如 /tp 100 64 -200（可稍后编辑）" />
        </el-form-item>
        <el-form-item label="所属分组">
          <el-select v-model="createForm.group_id" placeholder="未分组" clearable style="width: 100%">
            <el-option v-for="g in warehouseStore.groups" :key="g.id" :label="g.name" :value="g.id" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showCreate = false">取消</el-button>
        <el-button type="primary" @click="handleCreate">创建</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="showEdit" title="编辑仓库" width="480px">
      <el-form :model="editForm" label-width="100px">
        <el-form-item label="名称">
          <el-input v-model="editForm.name" placeholder="仓库名称" />
        </el-form-item>
        <el-form-item label="前往指令">
          <el-input v-model="editForm.teleport_cmd" placeholder="例如 /tp 100 64 -200" />
        </el-form-item>
        <el-form-item label="所属分组">
          <el-select v-model="editForm.group_id" placeholder="未分组" clearable style="width: 100%">
            <el-option v-for="g in warehouseStore.groups" :key="g.id" :label="g.name" :value="g.id" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showEdit = false">取消</el-button>
        <el-button type="primary" @click="handleEdit">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="showGroupManager" title="分组管理" width="760px">
      <div class="group-new-row">
        <el-input v-model="newGroup.name" placeholder="新分组名称" style="width: 180px" />
        <el-input v-model="newGroup.description" placeholder="说明（可选）" style="flex: 1" />
        <el-input-number v-model="newGroup.sort_order" :controls="false" placeholder="排序" style="width: 90px" />
        <el-button type="primary" @click="createGroup">新建分组</el-button>
      </div>
      <el-table :data="warehouseStore.groups" size="small" style="margin-top: 12px">
        <el-table-column label="名称" min-width="150">
          <template #default="{ row }">
            <el-input v-model="row.name" size="small" />
          </template>
        </el-table-column>
        <el-table-column label="说明" min-width="180">
          <template #default="{ row }">
            <el-input v-model="row.description" size="small" />
          </template>
        </el-table-column>
        <el-table-column label="排序" width="110">
          <template #default="{ row }">
            <el-input-number v-model="row.sort_order" :controls="false" size="small" style="width: 100%" />
          </template>
        </el-table-column>
        <el-table-column label="仓库数" width="80">
          <template #default="{ row }">{{ groupCount(row) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="150">
          <template #default="{ row }">
            <el-button size="small" type="primary" plain @click="saveGroup(row)">保存</el-button>
            <el-button size="small" type="danger" plain @click="removeGroup(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, onMounted } from 'vue'
import { useWarehouseStore, type Warehouse } from '@/stores/warehouse'
import { fmtApiTime } from '@/utils/time'
import { ElMessage, ElMessageBox } from 'element-plus'
import { fmtBigNum, fmtExact } from '@/utils/format'
import { warehouseApi, type WarehouseGroup } from '@/api/warehouse'

function fmtTime(iso: string | null): string {
  if (!iso) return '--'
  try {
    return fmtApiTime(iso, { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
  } catch {
    return iso
  }
}

const warehouseStore = useWarehouseStore()
const showCreate = ref(false)
const createForm = ref({ name: '', teleport_cmd: '', group_id: '' })

const showEdit = ref(false)
const editWarehouseId = ref('')
const editForm = ref({ name: '', teleport_cmd: '', group_id: '' })

const showGroupManager = ref(false)
const newGroup = ref({ name: '', description: '', sort_order: 0 })

const groupFilter = ref('all')
const collapsed = ref(new Set<string>())
const NONE_KEY = '__none__'

function groupCount(g: WarehouseGroup): number {
  return Number(g.warehouse_count ?? g.warehouseCount ?? 0)
}

const displaySections = computed(() => {
  const all = warehouseStore.warehouses
  if (groupFilter.value === 'all') {
    const sections: { key: string; label: string; items: Warehouse[] }[] = []
    for (const g of warehouseStore.groups) {
      const items = all.filter(w => w.group_id === g.id)
      if (items.length) sections.push({ key: g.id, label: g.name, items })
    }
    const ungrouped = all.filter(w => !w.group_id)
    if (ungrouped.length) sections.push({ key: NONE_KEY, label: '未分组', items: ungrouped })
    return sections
  }
  if (groupFilter.value === 'none') {
    return [{ key: NONE_KEY, label: '未分组', items: all.filter(w => !w.group_id) }]
  }
  const g = warehouseStore.groups.find(x => x.id === groupFilter.value)
  return [{
    key: groupFilter.value,
    label: g?.name || '未分组',
    items: all.filter(w => w.group_id === groupFilter.value),
  }]
})

function toggleGroup(key: string) {
  const next = new Set(collapsed.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  collapsed.value = next
}

async function handleCreate() {
  if (!createForm.value.name) {
    ElMessage.warning('请输入仓库名称')
    return
  }
  await warehouseStore.createWarehouse(createForm.value.name, createForm.value.teleport_cmd, createForm.value.group_id || null)
  showCreate.value = false
  createForm.value = { name: '', teleport_cmd: '', group_id: '' }
  ElMessage.success('仓库已创建')
}

function openEdit(wh: Warehouse) {
  editWarehouseId.value = wh.warehouse_id
  editForm.value = {
    name: wh.name,
    teleport_cmd: wh.teleport_cmd || wh.logistics_teleport_cmd || '',
    group_id: wh.group_id || '',
  }
  showEdit.value = true
}

async function handleEdit() {
  if (!editForm.value.name) {
    ElMessage.warning('请输入仓库名称')
    return
  }
  await warehouseStore.updateWarehouse(editWarehouseId.value, {
    name: editForm.value.name,
    teleport_cmd: editForm.value.teleport_cmd,
    group_id: editForm.value.group_id || null,
  })
  showEdit.value = false
  await warehouseStore.fetchWarehouses()
  ElMessage.success('仓库已保存')
}

async function loadGroups() {
  await warehouseStore.fetchGroups()
  // 保证编辑框的 description/sort_order 有默认值
  warehouseStore.groups = warehouseStore.groups.map(g => ({
    ...g,
    description: g.description || '',
    sort_order: g.sort_order ?? 0,
  }))
}

async function openGroupManager() {
  await loadGroups()
  showGroupManager.value = true
}

async function createGroup() {
  const name = newGroup.value.name.trim()
  if (!name) {
    ElMessage.warning('请输入分组名称')
    return
  }
  try {
    await warehouseApi.createGroup({
      name,
      description: newGroup.value.description || '',
      sort_order: newGroup.value.sort_order || 0,
    })
    newGroup.value = { name: '', description: '', sort_order: 0 }
    await loadGroups()
    await warehouseStore.fetchWarehouses()
    ElMessage.success('分组已创建')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '创建分组失败')
  }
}

async function saveGroup(g: WarehouseGroup) {
  try {
    await warehouseApi.updateGroup(g.id, {
      name: g.name,
      description: g.description || '',
      sort_order: g.sort_order ?? 0,
    })
    await loadGroups()
    ElMessage.success('分组已保存')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '保存分组失败')
  }
}

async function removeGroup(g: WarehouseGroup) {
  try {
    await ElMessageBox.confirm(`确认删除分组「${g.name}」？该组下仓库将归入「未分组」，不会被删除。`, '删除分组', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    await warehouseApi.deleteGroup(g.id)
    if (groupFilter.value === g.id) groupFilter.value = 'all'
    await loadGroups()
    await warehouseStore.fetchWarehouses()
    ElMessage.success('分组已删除')
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || '删除分组失败')
  }
}

onMounted(async () => {
  await Promise.all([warehouseStore.fetchWarehouses(), loadGroups()])
})
</script>

<style scoped>
.page-header { margin-bottom: 24px; display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.page-header-left { display: flex; align-items: center; gap: 8px; }
.group-filter { display: flex; align-items: center; gap: 6px; }
.filter-label { color: var(--text-muted); font-size: 12px; }
.group-section { margin-bottom: 20px; }
.group-section-head { display: flex; align-items: center; gap: 8px; cursor: pointer; margin-bottom: 10px; }
.group-collapse { color: var(--text-muted); font-size: 12px; }
.group-title { font-size: 15px; color: var(--text-primary); }
.group-count { color: var(--text-muted); font-size: 12px; }
.wh-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 16px; }
.empty-text { color: var(--text-muted); text-align: center; padding: 60px 0; font-size: 18px; }
.wh-card { cursor: pointer; min-width: 0; }
.wh-card:hover { border-color: var(--border-active); }
.wh-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; min-width: 0; }
.wh-name { font-size: 14px; color: var(--text-primary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.wh-stats { display: flex; gap: 0; margin-bottom: 16px; min-width: 0; }
.wh-stat { flex: 1; display: flex; flex-direction: column; gap: 4px; padding-right: 20px; min-width: 0; }
.wh-stat:last-child { padding-right: 0; }
.wh-stat-val { font-size: 20px; color: var(--green-primary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.wh-stat-lbl { font-size: 14px; color: var(--text-secondary); }
.wh-actions { display: flex; gap: 8px; }
.group-new-row { display: flex; gap: 8px; align-items: center; }
@media (max-width: 1000px) { .wh-grid { grid-template-columns: 1fr; } }

/* ============ 移动端适配 ============ */
@media (max-width: 768px) {
  .page-header { display: flex; }
  .page-header .pixel-btn { width: 100%; padding: 12px 0; font-size: 14px; }
  .wh-header { margin-bottom: 14px; }
  .wh-stats { flex-wrap: wrap; }
  .wh-stat { min-width: 50%; padding-right: 8px; }
  .wh-stat:nth-child(3) { min-width: 100%; padding-top: 8px; }
  .wh-stat-val { font-size: 18px; }
  .wh-stat-lbl { font-size: 13px; }
  .group-new-row { flex-wrap: wrap; }
}
@media (max-width: 480px) {
  .wh-stat-val { font-size: 16px; }
}
</style>
