<template>
  <div class="supply-config-panel">
    <!-- 2026-12-12：建造推进模式（任务级；条带扫掠配 2+ Bot 时自动多 Bot 并行） -->
    <el-card class="panel" header="建造推进模式">
      <el-form label-width="130px" size="small" class="cfg-form">
        <el-form-item label="推进模式">
          <el-select v-model="cfg.pathMode" style="width: 100%">
            <el-option value="region" label="默认（区域前沿爬行 · 稳）" />
            <el-option value="strip_band" label="长条带直走（推荐 · 带宽8×段长64 S型往返）" />
            <el-option value="strip_sweep" label="条带扫掠（16×16 小区 · 多 Bot 可并行）" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="cfg.pathMode === 'strip_sweep' || cfg.pathMode === 'strip_band'" label="每区复位方式">
          <el-select v-model="cfg.stripResetMode" style="width: 100%">
            <el-option value="" label="跟随全局（默认 /ehomes dth）" />
            <el-option value="ehomes" label="/ehomes dth 锚点复位（无 /tp 服推荐）" />
            <el-option value="tp" label="/tp 直接传送复位（需 OP 权限）" />
            <el-option value="off" label="不复位（纯 pathfinder 跨区寻路）" />
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" size="small" :loading="savingCfg" :disabled="!loaded || loading" @click="saveCfg">保存推进模式</el-button>
          <span class="cfg-hint">
            推荐 strip_band（单 Bot 沿打印机带宽中线 S 型直走，少转圈/少复位）；多 Bot 并行请选 strip_sweep。
          </span>
        </el-form-item>
      </el-form>
    </el-card>

    <!-- 传送指令设置（需求7：三个指令均可自定义 + 2026-08-14 固定返回兜底） -->
    <el-card class="panel" header="补货传送指令（可自定义）">
      <el-form label-width="130px" size="small" class="cfg-form">
        <el-form-item label="前往补给点">
          <el-input v-model="cfg.go" placeholder="/ehomes mdssj" />
        </el-form-item>
        <el-form-item label="暂存当前位置">
          <el-input v-model="cfg.save" placeholder="/esethome dth" />
        </el-form-item>
        <el-form-item label="返回工作位置">
          <el-input v-model="cfg.returnCmd" placeholder="/ehomes dth" />
        </el-form-item>
        <el-form-item label="固定返回（兜底）">
          <el-input v-model="cfg.returnFixed" placeholder="/ehomes mapart" />
          <span class="cfg-hint">死亡/意外导致临时点（dth）不在地图画区域时，用此固定方式传回地图画（如 /ehomes mapart 或 /tp x y z）</span>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" size="small" :loading="savingCfg" :disabled="!loaded || loading" @click="saveCfg">保存指令</el-button>
          <span class="cfg-hint">bot 物品用完补货时：先执行「暂存当前位置」→「前往补给点」取货 →「返回工作位置」；回建造点失败自动用「固定返回」兜底</span>
        </el-form-item>
      </el-form>
    </el-card>

    <!-- 颜色—传送指令映射（契约 §3.3，2026-12-11：自定义每色补货传送指令 + 一键校验） -->
    <SupplyCommandEditor :task-id="props.taskId" />

    <!-- 材料 ↔ 潜影盒坐标（需求6：每种材料定义对应潜影盒坐标；2026-08-14 改为可折叠，配置一次后基本不用动） -->
    <el-card class="panel" header="补货潜影盒配置（材料 ↔ 坐标）">
      <div class="collapse-toggle">
        <el-button size="small" text type="primary" @click="boxesCollapsed = !boxesCollapsed">
          {{ boxesCollapsed ? '展开配置' : '收起配置' }}
        </el-button>
        <span class="cfg-hint">配置一次即可长期复用，可折叠收起</span>
      </div>
      <template v-if="!boxesCollapsed">
        <div class="panel-head-actions">
          <p class="panel-desc">
            为任务需要的每种材料指定潜影盒坐标（**填补货仓库所在维度的世界坐标**，玩家站在该坐标附近可交互）。
            bot 补货时按顺序取货，取空自动尝试下一个坐标；未配置坐标的材料回退旧补货方式。
          </p>
          <div class="tpl-actions">
            <el-button size="small" @click="syncFromWarehouse">从全局仓库同步</el-button>
            <el-button size="small" @click="openSaveTpl">保存为模板</el-button>
            <el-button size="small" @click="openImportTpl">从模板导入</el-button>
          </div>
        </div>
        <div v-loading="loading" class="mat-list">
          <div v-if="!items.length && !loading" class="empty">暂无材料需求（任务需先解析投影生成材料）</div>
          <div v-for="it in items" :key="it.item_id" class="mat-item">
            <div class="mat-head">
              <ItemIcon :item-id="it.item_id" :name="it.display_name" :size="26" class="mat-icon" />
              <span class="mat-name">{{ it.display_name || zhItemName(it.item_id) }}</span>
              <el-button size="small" text type="primary" @click="addBox(it)">+ 添加潜影盒</el-button>
            </div>
            <div class="box-list">
              <div v-for="(b, i) in it.boxes" :key="i" class="box-row">
                <span class="box-label mono">#{{ i + 1 }}</span>
                <el-input-number v-model="b.x" :controls="false" size="small" class="box-input" placeholder="X" />
                <el-input-number v-model="b.y" :controls="false" size="small" class="box-input" placeholder="Y" />
                <el-input-number v-model="b.z" :controls="false" size="small" class="box-input" placeholder="Z" />
                <el-button size="small" text type="danger" @click="removeBox(it, i)">删除</el-button>
              </div>
              <div v-if="!it.boxes.length" class="box-empty mono">未配置（回退旧补货方式）</div>
            </div>
          </div>
        </div>
        <div class="save-bar">
          <el-button type="primary" :loading="savingBoxes" :disabled="!loaded || loading || !items.length" @click="saveBoxes">
            保存潜影盒配置
          </el-button>
        </div>
      </template>
    </el-card>

    <!-- 食物补货配置（2026-08-14 模块A：猪排仓库 + 进食阈值；2026-08-18 全局共享） -->
    <el-card class="panel" header="食物补货配置（副手猪排）">
      <p class="panel-desc">
        ⚠️ 2026-08-18：此配置为【全局共享】——在任意一个地图画任务里修改保存，所有任务同步生效。
      </p>
      <el-form label-width="130px" size="small" class="cfg-form">
        <el-form-item label="食物类型">
          <el-input v-model="foodCfg.item_id" placeholder="minecraft:cooked_porkchop" />
        </el-form-item>
        <el-form-item label="前往猪排仓库">
          <el-input v-model="foodCfg.go_command" placeholder="/res tp lixiangxiang.qwp" />
        </el-form-item>
        <el-form-item label="指令后等待">
          <el-input-number v-model="foodCfg.wait_after_go_ms" :min="0" :max="60000" :step="1000" :controls="false" />
          <span class="cfg-hint">ms（指令自带 3s 延迟，默认 5000 更保险）</span>
        </el-form-item>
        <el-form-item label="进食阈值·饱食度">
          <el-input-number v-model="foodCfg.eat_threshold_food" :min="1" :max="20" :controls="false" />
          <span class="cfg-hint">低于该值（满 20）吃副手猪排</span>
        </el-form-item>
        <el-form-item label="进食阈值·血量">
          <el-input-number v-model="foodCfg.eat_threshold_health" :min="1" :max="20" :controls="false" />
          <span class="cfg-hint">低于该值吃副手猪排</span>
        </el-form-item>
        <el-form-item label="自动进食">
          <el-switch v-model="foodCfg.auto_eat_enabled" active-text="开启" inactive-text="关闭" />
          <span class="cfg-hint">开启后，饱食度/血量低于阈值时会自动把背包里的食物装备到副手并吃掉</span>
        </el-form-item>
        <el-form-item label="自动补猪排">
          <el-switch v-model="foodCfg.auto_food_restock_enabled" active-text="开启" inactive-text="关闭" />
          <span class="cfg-hint">
            关闭后不再自动前往猪排仓库补货；仅需「吃背包里已有猪排」时，请开启「自动进食」并关闭此项（修改约 10 秒内对运行中任务生效）
          </span>
        </el-form-item>
        <el-form-item>
          <el-button type="primary" size="small" :loading="savingFoodCfg" :disabled="!loaded || loading" @click="saveFoodCfg">保存食物配置</el-button>
        </el-form-item>
      </el-form>

      <div class="panel-head-actions">
        <p class="panel-desc">
          猪排潜影盒坐标（填补货仓库所在维度的世界坐标）。bot 副手猪排不足时：
          保存当前位置 → 前往猪排仓库（等 5s）→ 取猪排 → 返回工作位置 → 装备副手。
          ⚠️ 2026-08-18：坐标为【全局共享】——任意任务保存后所有任务同步。
        </p>
      </div>
      <div v-for="(b, i) in foodBoxes" :key="i" class="box-row">
        <span class="box-label mono">#{{ i + 1 }}</span>
        <el-input-number v-model="b.x" :controls="false" size="small" class="box-input" placeholder="X" />
        <el-input-number v-model="b.y" :controls="false" size="small" class="box-input" placeholder="Y" />
        <el-input-number v-model="b.z" :controls="false" size="small" class="box-input" placeholder="Z" />
        <el-button size="small" text type="danger" @click="foodBoxes.splice(i, 1)">删除</el-button>
      </div>
      <div class="save-bar">
        <el-button size="small" @click="foodBoxes.push({ x: 0, y: 0, z: 0 })">+ 添加潜影盒</el-button>
        <el-button type="primary" :loading="savingFoodBoxes" :disabled="!loaded || loading" @click="saveFoodBoxes">保存潜影盒坐标</el-button>
      </div>
    </el-card>

    <!-- 睡觉点配置（2026-08-16：夜晚自动睡觉防怪物/幻翼；2026-08-18 per-bot 床绑定） -->
    <el-card class="panel" header="自动睡觉（夜晚防怪物 / 防幻翼）">
      <el-form label-width="130px" size="small" class="cfg-form">
        <el-form-item label="默认床（任务级）">
          <el-input-number v-model="sleepPoint.x" :controls="false" size="small" class="box-input" placeholder="X" />
          <el-input-number v-model="sleepPoint.y" :controls="false" size="small" class="box-input" placeholder="Y" />
          <el-input-number v-model="sleepPoint.z" :controls="false" size="small" class="box-input" placeholder="Z" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" size="small" :loading="savingSleepPoint" :disabled="!loaded || loading" @click="saveSleepPointCfg">保存默认床</el-button>
          <span class="cfg-hint">填床的方块坐标（世界坐标）；bot 夜晚暂停建造 → 寻路到床睡觉 → 天亮传回建造点。全 0 = 清空。下方可给每个 bot 绑定独立床（多 bot 协作）</span>
        </el-form-item>
      </el-form>

      <!-- 2026-08-18：per-bot 床绑定（不同 bot → 不同床；不填用默认床） -->
      <div class="perbot-sleep">
        <div class="perbot-title">各 Bot 独立床（可选，覆盖默认床）</div>
        <div v-if="!botSleepList.length" class="box-empty mono">暂无任务 bot（任务启动后显示）</div>
        <div v-for="bs in botSleepList" :key="bs.bot_id" class="perbot-row">
          <span class="perbot-name">{{ bs.bot_name || bs.bot_id }}</span>
          <el-input-number v-model="bs.x" :controls="false" size="small" class="box-input" placeholder="X" />
          <el-input-number v-model="bs.y" :controls="false" size="small" class="box-input" placeholder="Y" />
          <el-input-number v-model="bs.z" :controls="false" size="small" class="box-input" placeholder="Z" />
          <el-button size="small" type="primary" :loading="bs.saving" :disabled="!loaded || loading" @click="saveBotSleep(bs)">保存</el-button>
          <el-button v-if="bs.has_point" size="small" text type="danger" @click="clearBotSleep(bs)">清除</el-button>
        </div>
      </div>
    </el-card>

    <!-- 保存为模板（2026-08-14 二期） -->
    <el-dialog v-model="saveTplOpen" title="保存为补货模板" width="400px" append-to-body>
      <p class="tpl-desc">把当前任务的潜影盒配置保存为可复用模板（仅含已配置坐标的材料），下个任务可一键导入。</p>
      <el-input v-model="saveTplName" placeholder="模板名称（如：混凝土补货）" />
      <template #footer>
        <el-button @click="saveTplOpen = false">取消</el-button>
        <el-button type="primary" :disabled="!saveTplName.trim()" :loading="savingTpl" @click="doSaveTpl">保存</el-button>
      </template>
    </el-dialog>

    <!-- 从模板导入（2026-08-14 二期） -->
    <el-dialog v-model="importTplOpen" title="从模板导入潜影盒配置" width="440px" append-to-body>
      <p class="tpl-desc">选择模板导入到当前任务（仅导入本任务需要的材料，覆盖当前配置）。</p>
      <el-select v-model="importTplId" placeholder="选择模板" style="width: 100%">
        <el-option v-for="t in tplList" :key="t.id" :label="`${t.name}（${t.material_count} 种材料）`" :value="t.id" />
      </el-select>
      <template #footer>
        <el-button @click="importTplOpen = false">取消</el-button>
        <el-button type="primary" :disabled="!importTplId" :loading="importingTpl" @click="doImportTpl">导入</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted, reactive } from 'vue'
import { ElMessage } from 'element-plus'
import ItemIcon from '@/components/ItemIcon.vue'
import SupplyCommandEditor from '@/components/build/SupplyCommandEditor.vue'
import { mapArtApi } from '@/api/mapArt'
import { botApi } from '@/api/bot'
import { errMsg } from '@/utils/error'
import { zhItemName } from '@/utils/itemZh'

const props = defineProps<{ taskId: string }>()

interface Box { x: number; y: number; z: number }
interface SupplyItem { item_id: string; display_name: string; boxes: Box[] }

const loading = ref(false)
const loaded = ref(false)
const savingCfg = ref(false)
const savingBoxes = ref(false)
const items = ref<SupplyItem[]>([])
const cfg = reactive({ go: '/ehomes mdssj', save: '/esethome dth', returnCmd: '/ehomes dth', returnFixed: '/ehomes mapart', pathMode: 'region', stripResetMode: '' })
// 2026-08-14：补货潜影盒配置默认折叠（配置一次后基本不用动）
const boxesCollapsed = ref(true)

// ── 食物补货（2026-08-14 模块A）──
const foodCfg = reactive({
  item_id: 'minecraft:cooked_porkchop',
  go_command: '/res tp lixiangxiang.qwp',
  wait_after_go_ms: 5000,
  eat_threshold_food: 15,
  eat_threshold_health: 15,
  // 2026-12-20：拆分为独立双开关（保留 auto_food_enabled 兼容旧后端）
  auto_food_enabled: false,
  auto_eat_enabled: false,
  auto_food_restock_enabled: false,
})
const foodBoxes = ref<Box[]>([])
const savingFoodCfg = ref(false)
const savingFoodBoxes = ref(false)

// ── 睡觉点（2026-08-16：夜晚自动睡觉防怪物/幻翼；2026-08-18 per-bot 床绑定）──
const sleepPoint = reactive({ x: 0, y: 0, z: 0 })
const savingSleepPoint = ref(false)
const botSleepList = ref<{ bot_id: string; bot_name: string; x: number; y: number; z: number; has_point: boolean; saving: boolean }[]>([])

/** 加载任务 bot 列表 + 每个 bot 已绑定的独立床（mcc_bots.sleep_x/y/z） */
async function loadBotSleepList() {
  try {
    const { data } = await mapArtApi.getTask(props.taskId)
    const bots = (data.bots || []) as any[]
    const list: typeof botSleepList.value = []
    for (const b of bots) {
      const row: typeof botSleepList.value[number] = {
        bot_id: b.bot_id, bot_name: b.bot_name || b.bot_id,
        x: 0, y: 0, z: 0, has_point: false, saving: false,
      }
      try {
        const { data: st } = await botApi.sleepStatus(b.bot_id)
        const sp = st?.sleep_point
        if (sp?.x != null) {
          row.x = sp.x; row.y = sp.y; row.z = sp.z; row.has_point = true
        }
      } catch { /* bot 离线/未连：保留默认 0 */ }
      list.push(row)
    }
    botSleepList.value = list
  } catch { /* 任务未运行/无 bots：忽略 */ }
}

async function saveBotSleep(bs: { bot_id: string; x: number; y: number; z: number; saving: boolean }) {
  if (bs.x === 0 && bs.y === 0 && bs.z === 0) {
    ElMessage.warning('请先填写该 bot 的床坐标（全 0 请用「清除」）')
    return
  }
  bs.saving = true
  try {
    await botApi.saveSleepPoint(bs.bot_id, { x: bs.x, y: bs.y, z: bs.z })
    ElMessage.success(`${bs.bot_id} 的独立床已保存（优先于默认床）`)
    await loadBotSleepList()
  } catch (e) {
    ElMessage.error(errMsg(e, '保存失败'))
  } finally {
    bs.saving = false
  }
}

async function clearBotSleep(bs: { bot_id: string; x: number; y: number; z: number; has_point: boolean; saving: boolean }) {
  bs.saving = true
  try {
    await botApi.clearSleepPoint(bs.bot_id)
    bs.x = 0; bs.y = 0; bs.z = 0; bs.has_point = false
    ElMessage.success(`${bs.bot_id} 的独立床已清除（回退默认床）`)
  } catch (e) {
    ElMessage.error(errMsg(e, '清除失败'))
  } finally {
    bs.saving = false
  }
}

// ── 模板保存/导入（2026-08-14 二期） ──
const saveTplOpen = ref(false)
const saveTplName = ref('')
const savingTpl = ref(false)
const importTplOpen = ref(false)
const importTplId = ref<number | null>(null)
const importingTpl = ref(false)
const tplList = ref<any[]>([])

function openSaveTpl() {
  saveTplName.value = ''
  saveTplOpen.value = true
}

/** 2026-08-14 三期：从全局补货仓库同步本任务材料（未配置坐标的材料自动复用全局，任务级配置优先） */
async function syncFromWarehouse() {
  try {
    const { data } = await mapArtApi.getSupplyWarehouse()
    const globalMap = new Map<string, Box[]>()
    for (const it of ((data.items || []) as any[])) {
      globalMap.set(it.item_id, ((it.boxes || []) as any[]).map((b: any) => ({ x: b.x, y: b.y, z: b.z })))
    }
    let synced = 0
    for (const it of items.value) {
      const gBoxes = globalMap.get(it.item_id)
      if (gBoxes && gBoxes.length > 0 && it.boxes.length === 0) {
        it.boxes = gBoxes.map((b) => ({ x: b.x, y: b.y, z: b.z }))
        synced++
      }
    }
    ElMessage.success(synced > 0 ? `已同步 ${synced} 种材料的全局仓库坐标（保存后生效）` : '无新增（材料均已有配置或全局仓库无该材料）')
  } catch (e) {
    ElMessage.error(errMsg(e, '同步全局仓库失败'))
  }
}
async function doSaveTpl() {
  savingTpl.value = true
  try {
    const payload = items.value
      .map(it => ({ item_id: it.item_id, boxes: it.boxes.filter(b => !(b.x === 0 && b.y === 0 && b.z === 0)) }))
      .filter(it => it.boxes.length > 0)
    await mapArtApi.createSupplyTemplate(saveTplName.value.trim(), payload)
    ElMessage.success('已保存为模板')
    saveTplOpen.value = false
  } catch (e) {
    ElMessage.error(errMsg(e, '保存模板失败'))
  } finally {
    savingTpl.value = false
  }
}

async function openImportTpl() {
  importTplOpen.value = true
  importTplId.value = null
  try {
    const { data } = await mapArtApi.listSupplyTemplates()
    tplList.value = data.templates || []
    if (!tplList.value.length) ElMessage.info('暂无可用模板，可先在上方「保存为模板」创建')
  } catch (e) {
    ElMessage.error(errMsg(e, '加载模板列表失败'))
  }
}
async function doImportTpl() {
  if (!importTplId.value) return
  importingTpl.value = true
  try {
    const resp = await mapArtApi.applySupplyTemplate(importTplId.value, props.taskId)
    ElMessage.success(`已导入 ${resp.data?.saved ?? 0} 个潜影盒坐标`)
    importTplOpen.value = false
    await load()
  } catch (e) {
    ElMessage.error(errMsg(e, '导入模板失败'))
  } finally {
    importingTpl.value = false
  }
}

async function load() {
  loading.value = true
  loaded.value = false
  try {
    const [cfgResp, boxResp, foodCfgResp, foodBoxResp, sleepResp] = await Promise.all([
      mapArtApi.getSupplyConfig(props.taskId),
      mapArtApi.getSupplyBoxes(props.taskId),
      mapArtApi.getFoodConfig(props.taskId),
      mapArtApi.getFoodBoxes(props.taskId),
      mapArtApi.getSleepPoint(props.taskId),
    ])
    const c = cfgResp.data || {}
    cfg.go = c.go || '/ehomes mdssj'
    cfg.save = c.save || '/esethome dth'
    cfg.returnCmd = c.return || '/ehomes dth'
    cfg.returnFixed = c.return_fixed || '/ehomes mapart'
    cfg.pathMode = c.path_mode || 'region'
    cfg.stripResetMode = c.strip_reset_mode || ''
    items.value = (boxResp.data?.items || []).map((it: any) => ({
      item_id: it.item_id,
      display_name: it.display_name || '',
      boxes: (it.boxes || []).map((b: any) => ({ x: b.x, y: b.y, z: b.z })),
    }))
    // 食物配置 + 猪排潜影盒（2026-08-14 模块A）
    const fc = foodCfgResp.data || {}
    foodCfg.item_id = fc.item_id || 'minecraft:cooked_porkchop'
    foodCfg.go_command = fc.go_command || '/res tp lixiangxiang.qwp'
    foodCfg.wait_after_go_ms = fc.wait_after_go_ms ?? 5000
    foodCfg.eat_threshold_food = fc.eat_threshold_food ?? 15
    foodCfg.eat_threshold_health = fc.eat_threshold_health ?? 15
    // 2026-12-20：优先读新双开关，兼容旧数据仅存在 auto_food_enabled 的情况
    const legacyAf = fc.auto_food_enabled ?? false
    foodCfg.auto_eat_enabled = fc.auto_eat_enabled ?? legacyAf
    foodCfg.auto_food_restock_enabled = fc.auto_food_restock_enabled ?? legacyAf
    foodCfg.auto_food_enabled = Boolean(foodCfg.auto_eat_enabled || foodCfg.auto_food_restock_enabled)
    foodBoxes.value = (foodBoxResp.data?.boxes || []).map((b: any) => ({ x: b.x, y: b.y, z: b.z }))
    // 睡觉点（2026-08-16）
    const sp = sleepResp.data || {}
    sleepPoint.x = sp.x ?? 0
    sleepPoint.y = sp.y ?? 0
    sleepPoint.z = sp.z ?? 0
    // 2026-08-18：per-bot 床绑定列表
    await loadBotSleepList()
    loaded.value = true
  } catch (e) {
    loaded.value = false
    ElMessage.error(errMsg(e, '加载补货配置失败'))
  } finally {
    loading.value = false
  }
}

async function saveFoodCfg() {
  savingFoodCfg.value = true
  try {
    foodCfg.auto_food_enabled = Boolean(foodCfg.auto_eat_enabled || foodCfg.auto_food_restock_enabled)
    await mapArtApi.saveFoodConfig(props.taskId, { ...foodCfg })
    ElMessage.success('食物配置已保存（运行中任务约 10 秒内生效）')
  } catch (e) {
    ElMessage.error(errMsg(e, '保存食物配置失败'))
  } finally {
    savingFoodCfg.value = false
  }
}

async function saveFoodBoxes() {
  savingFoodBoxes.value = true
  try {
    await mapArtApi.saveFoodBoxes(props.taskId, [{
      item_id: foodCfg.item_id,
      boxes: foodBoxes.value.filter(b => !(b.x === 0 && b.y === 0 && b.z === 0)),
    }])
    ElMessage.success('猪排潜影盒坐标已保存')
    await load()
  } catch (e) {
    ElMessage.error(errMsg(e, '保存猪排潜影盒坐标失败'))
  } finally {
    savingFoodBoxes.value = false
  }
}

async function saveSleepPointCfg() {
  savingSleepPoint.value = true
  try {
    await mapArtApi.saveSleepPoint(props.taskId, { ...sleepPoint })
    ElMessage.success('睡觉点已保存（全 0 = 清空）')
    await load()
  } catch (e) {
    ElMessage.error(errMsg(e, '保存睡觉点失败'))
  } finally {
    savingSleepPoint.value = false
  }
}

async function saveCfg() {
  savingCfg.value = true
  try {
    await mapArtApi.saveSupplyConfig(props.taskId, {
      go: cfg.go.trim(),
      save: cfg.save.trim(),
      return: cfg.returnCmd.trim(),
      return_fixed: cfg.returnFixed.trim(),
      path_mode: cfg.pathMode,
      strip_reset_mode: cfg.stripResetMode,
    })
    ElMessage.success('配置已保存')
  } catch (e) {
    ElMessage.error(errMsg(e, '保存指令失败'))
  } finally {
    savingCfg.value = false
  }
}

function addBox(it: SupplyItem) {
  it.boxes.push({ x: 0, y: 0, z: 0 })
}
function removeBox(it: SupplyItem, idx: number) {
  it.boxes.splice(idx, 1)
}

async function saveBoxes() {
  savingBoxes.value = true
  try {
    const payload = items.value.map(it => ({
      item_id: it.item_id,
      boxes: it.boxes.filter(b => !(b.x === 0 && b.y === 0 && b.z === 0)),
    }))
    await mapArtApi.saveSupplyBoxes(props.taskId, payload)
    ElMessage.success('潜影盒配置已保存')
    await load()
  } catch (e) {
    ElMessage.error(errMsg(e, '保存潜影盒配置失败'))
  } finally {
    savingBoxes.value = false
  }
}

onMounted(load)
defineExpose({ reload: load })
</script>

<style scoped>
.supply-config-panel { display: flex; flex-direction: column; gap: 12px; }
.panel { flex-shrink: 0; }
.cfg-form :deep(.el-form-item) { margin-bottom: 8px; }
.cfg-hint { font-size: 11px; color: var(--text-muted); margin-left: 8px; line-height: 1.5; }
.panel-desc { font-size: 12px; color: var(--text-muted); margin: 0 0 8px; line-height: 1.6; }
.panel-head-actions { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
.collapse-toggle { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
.tpl-actions { display: flex; gap: 6px; flex-shrink: 0; }
.tpl-desc { font-size: 12px; color: var(--text-muted); margin: 0 0 10px; line-height: 1.5; }
.mat-list { display: flex; flex-direction: column; gap: 8px; max-height: 420px; overflow-y: auto; }
.mat-item { border: 1px solid var(--border-subtle); border-radius: 8px; padding: 8px 10px; }
.mat-head { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.mat-icon { flex-shrink: 0; border-radius: 3px; }
.mat-name { flex: 1; font-size: 13px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.box-list { display: flex; flex-direction: column; gap: 4px; }
.box-row { display: flex; align-items: center; gap: 6px; }
.box-label { width: 30px; color: var(--text-muted); font-size: 11px; }
.box-input { width: 90px; }
.box-empty { font-size: 11px; color: var(--text-muted); padding: 2px 0 2px 36px; }
.save-bar { margin-top: 10px; text-align: right; }
.empty { color: var(--text-muted); padding: 16px 0; text-align: center; font-size: 12px; }
/* 2026-08-18 per-bot 床绑定 */
.perbot-sleep { border-top: 1px dashed var(--border-subtle); padding-top: 8px; margin-top: 4px; }
.perbot-title { font-size: 12px; color: var(--text-muted); margin-bottom: 6px; }
.perbot-row { display: flex; align-items: center; gap: 6px; margin-bottom: 6px; }
.perbot-name { font-size: 12px; font-weight: 600; min-width: 90px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--accent); }

/* 2026-12-08 移动端：潜影盒/床坐标行（标签+XYZ 三输入+操作按钮）与头部操作区在窄屏会横向溢出，允许换行并让输入框自适应 */
@media (max-width: 768px) {
  .box-row,
  .perbot-row { flex-wrap: wrap; }
  .box-input { flex: 1 1 64px; width: auto; min-width: 0; }
  .panel-head-actions { flex-direction: column; align-items: stretch; }
  .tpl-actions { flex-wrap: wrap; }
}
</style>