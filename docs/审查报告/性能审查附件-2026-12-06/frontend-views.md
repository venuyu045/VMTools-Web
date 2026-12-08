# 前端视图与组件 · 性能为主审查报告

- 审查范围：`frontend/src/views/**`、`frontend/src/components/**`（只读，未修改任何源码，未做 git 提交）
- 技术栈：Vue 3.5 + Vite 8 + Pinia + Vue Router + Element Plus + ECharts(vue-echarts) + @xterm/xterm + three.js + socket.io-client
- 审查方式：逐文件阅读模板 / `<script setup>`，配合 `grep` 定位 `setInterval / setTimeout / addEventListener / watch / computed / v-for / el-table / el-tab-pane`；所有结论均贴真实 `file:line` 与关键代码片段，可核验。
- 结论概览：本代码库经历过较完整的多轮性能治理（ECharts 已改异步、路由已懒加载、多数大表已前端分页、多数定时器/监听器已在 `onUnmounted/onBeforeUnmount` 清理）。**仍存在的核心问题集中在三类**：① 轮询过度（尤其是按 bot 数量线性放大的 N+1 轮询、后台标签页不休眠）；② Element Plus `el-tab-pane` 默认非 lazy 导致隐藏页签也全量挂载 + 首屏一次性拉取重数据；③ 少数列表仍无分页/虚拟化（地铁站点、相册、仓库材料、目录文件）。未发现 `deep:true` 监听巨型对象、也未发现 three.js/xterm/echarts 卸载未 `dispose` 的严重泄漏。

## 问题清单（按影响降序）

| # | 级别 | 标题 | 位置 |
|---|------|------|------|
| 1 | 严重 | BotInventoryPanel 按 bot 数线性放大的 N+1 轮询、无并发守卫 | components/build/BotInventoryPanel.vue:65-86,136-139 |
| 2 | 中等 | 高频 setInterval 未监听 visibilitychange，后台标签页持续请求 | components/layout/AppHeader.vue:154-160 等 6 处 |
| 3 | 中等 | FashionAdminView 首屏无条件拉全量资产(5000+行)且 4 个 tab 非 lazy 全挂载 | views/fashion/FashionAdminView.vue:1450-1455,40/215/327/397 |
| 4 | 中等 | MiaomiaoView 地铁 tab 全量渲染线路+站点，无分页；tab 非 lazy | views/MiaomiaoView.vue:182-222 |
| 5 | 中等 | LXGallerySection 相册全量 v-for（无分页/渐进渲染） | components/lixiangxiang/LXGallerySection.vue:27,92-94 |
| 6 | 中等 | WarehouseDetailView 材料表全量渲染，无分页/虚拟滚动 | views/WarehouseDetailView.vue:128 |
| 7 | 中等 | MoveControlPad 视角 80ms 定时发请求且无 in-flight 保护 | components/bot/MoveControlPad.vue:104-137 |
| 8 | 轻微 | MccFileManagerPanel 目录文件全量 v-for，无分页/虚拟化 | components/MccFileManagerPanel.vue:44-58 |
| 9 | 轻微 | MangoWalletAdmin「发放时装」下拉全量渲染所有目录项为 el-option | components/fashion/MangoWalletAdmin.vue:144-149 |
| 10 | 轻微 | AppLayout window resize 监听未节流（每帧多次 matchMedia） | components/layout/AppLayout.vue:245-257 |
| 11 | 轻微 | MembersView / LixiangxiangAdmin 表格全量渲染，无分页 | views/MembersView.vue:18-20；views/lixiangxiang/LixiangxiangAdmin.vue:51/81/121 |
| 12 | 轻微 | MccWebTerminal 终端每来一行都 slice(1000) 生成新数组 + 全量 filter | components/MccWebTerminal.vue:571-578；stores/mccInstance.ts:189-201 |
| 13 | 轻微 | v-for 内联箭头函数，每次渲染重建闭包（触发子组件无谓更新） | views/MembersView.vue:31、LixiangxiangAdmin.vue、MapArtBuildView.vue:160 等 |

---

## 1. [严重] BotInventoryPanel 按 bot 数线性放大的 N+1 轮询、无并发守卫

- **文件:行号**：`src/components/build/BotInventoryPanel.vue:65-86`（poll 循环）、`:136-139`（setInterval 3s）
- **根因**：`poll()`（每 3s 一次）在拿到 `bots` 后，对**每个 bot 再单独** `getBotSleepStatus(bot_id)`，且采用「循环里不 await、fire-and-forget」的写法；`setInterval` 也不等待上一轮结束。N 个 bot ⇒ 每 3s 产生 **1 + N 个请求**，慢接口时上一轮未完成下一轮又起，请求会叠加堆积。
- **关键代码**：
  ```ts
  async function poll() {
    if (!props.taskId) return
    try {
      const { data } = await mapArtApi.getBotsInventory(props.taskId) // 1 请求
      bots.value = data.bots || []
      for (const b of bots.value) {
        pollSleepStatus(b.bot_id)          // ← 每个 bot 一次，且不 await、无并发上限
      }
    } catch { /* 静默 */ }
  }
  // ...
  onMounted(() => { poll(); pollTimer = window.setInterval(poll, 3000) })
  ```
- **量化影响**：10 bot 的建造任务 ⇒ 单页面 ≈ (1+10)/3s = **220 请求/分钟**；若同时有 2~3 个管理员打开该任务页，后端仅「背包/睡眠状态」接口就承受 **440~660 请求/分钟**。后端响应 >3s 时并发请求无上限堆积，进一步拖慢并可能打满连接。该组件挂在 `MapArtBuildView` 常驻标签页，风险面大。
- **修复方案（含完整可替换代码）**：
  ```ts
  import { ref, reactive, onMounted, onUnmounted } from 'vue'

  let pollTimer: number | undefined
  let polling = false          // 并发守卫：上一轮未完成则跳过本轮

  async function poll() {
    if (!props.taskId || polling) return
    polling = true
    try {
      const { data } = await mapArtApi.getBotsInventory(props.taskId)
      bots.value = data.bots || []
      // 串行拉取，避免瞬时 N 个并发；单 bot 失败不影响其它 bot
      for (const b of bots.value) {
        try {
          const { data: st } = await mapArtApi.getBotSleepStatus(b.bot_id)
          sleepMap[b.bot_id] = st || {}
        } catch { /* bot 离线/未连：忽略 */ }
      }
    } catch { /* 静默 */ }
    finally { polling = false }
  }

  function start() { stop(); if (!document.hidden) { poll(); pollTimer = window.setInterval(poll, 3000) } }
  function stop() { if (pollTimer) { window.clearInterval(pollTimer); pollTimer = undefined } }
  const onVis = () => (document.hidden ? stop() : start())

  onMounted(() => { document.addEventListener('visibilitychange', onVis); start() })
  onUnmounted(() => { document.removeEventListener('visibilitychange', onVis); stop() })
  ```
  > 更彻底：建议后端新增「按 task_id 一次返回全部 bot 睡眠状态」的批量接口，把 1+N 降为 1。
- **是否建议直接改**：是（并发守卫 + visibility 暂停可立即改；批量接口需后端配合）。

---

## 2. [中等] 高频 setInterval 未监听 visibilitychange，后台标签页持续请求

- **文件:行号**（同类共 6 处，均只清理未做可见性暂停）：
  - `src/components/layout/AppHeader.vue:154-160`（`/api/ping` 每 5s，**全站常驻**，含访客页）
  - `src/components/build/BuildLogPanel.vue:164-173`（日志兜底每 3s）
  - `src/components/bot/FeaturePanel.vue:228-235`（睡眠状态每 5s）
  - `src/views/BotStatusView.vue:277-284,287-297`（每 10s，已做 keep-alive 暂停但未做 tab 隐藏暂停）
  - `src/views/DashboardView.vue:218-225`（每 10s）
  - `src/views/BotManageView.vue:943-953`（`/api/ping` 每 5s）
- **根因**：定时器只在 `onBeforeUnmount` 里 `clearInterval`，没有监听 `document.visibilitychange`。当用户把页面切到后台或长期挂着（管理后台很常见）时，`setInterval` 仍在跑，持续发请求、写响应式状态。
- **量化影响**：以构建页为例，单标签页 `BuildLogPanel` 3s ≈ **1200 请求/小时**、`BotInventoryPanel` 见 #1；Dashboard/状态页每 10s ≈ 360 请求/小时。多标签 + 长时间后台时，纯属空转，浪费带宽和后端连接。`AppHeader` 与 `BotManageView` 还各有一个 5s `/api/ping`，同页叠加为 2 个。
- **修复方案（含完整可替换代码）**：新增统一 composable，全部轮询组件替换（以 AppHeader 为例）：
  ```ts
  // src/composables/usePolling.ts
  import { onMounted, onBeforeUnmount } from 'vue'
  export function usePolling(fn: () => void | Promise<void>, intervalMs: number, opts: { immediate?: boolean } = {}) {
    let timer: number | undefined
    let running = false
    const tick = async () => {
      if (running || document.hidden) return
      running = true
      try { await fn() } finally { running = false }
    }
    const stop = () => { if (timer) { window.clearInterval(timer); timer = undefined } }
    const start = () => {
      stop()
      if (!document.hidden) { if (opts.immediate !== false) void tick(); timer = window.setInterval(tick, intervalMs) }
    }
    const onVis = () => (document.hidden ? stop() : start())
    onMounted(() => { document.addEventListener('visibilitychange', onVis); start() })
    onBeforeUnmount(() => { document.removeEventListener('visibilitychange', onVis); stop() })
    return { start, stop }
  }
  ```
  ```ts
  // AppHeader.vue 内，替换原 onMounted/onBeforeUnmount
  import { usePolling } from '@/composables/usePolling'
  usePolling(probeLatency, 5000)   // 隐藏即暂停，回前台立即探测一次；自带并发守卫
  ```
- **是否建议直接改**：是（收益广、风险低）。

---

## 3. [中等] FashionAdminView 首屏无条件拉全量资产(5000+行)且 4 个 tab 非 lazy 全挂载

- **文件:行号**：`src/views/fashion/FashionAdminView.vue:1450-1455`（onMounted 并发拉 catalog+assets+packs）、`:40/215/327/397`（4 个 `el-tab-pane` 均未加 `lazy`）、`:38`（`<el-tabs>`）；旁证注释 `:721`「挂载时三个 tab 的内容都会渲染」。
- **根因**：Element Plus `el-tab-pane` 默认 `lazy=false`，**四个页签内容全部在挂载时渲染并触发各自 setup**：`assets` 表格、`packs` 表格、`wallet` 页签里的 `MangoWalletAdmin`（其 `onMounted` 又 `loadUsers()`）。同时 `onMounted` 无条件 `await Promise.all([loadAssets(), loadPacks()])`，而 `GET /admin/assets` 后端无分页、一次返回全量（注释自述生产可达 5000+ 行）。
- **量化影响**：进入管理页首屏即：① 下载/解析数千行资产 JSON（数百 KB~MB 级）存入响应式数组；② 同时挂载 4 个页签的表格/组件 DOM（即使不可见）；③ 额外触发钱包用户列表请求。用户实际只想看「目录管理」，前两项纯属浪费。
- **修复方案（含完整可替换代码）**：
  ```vue
  <!-- 每个 el-tab-pane 加 lazy：未激活不渲染 -->
  <el-tab-pane label="目录管理" name="catalog" lazy> ... </el-tab-pane>
  <el-tab-pane label="资产管理" name="assets"  lazy> ... </el-tab-pane>
  <el-tab-pane label="时装包"   name="packs"   lazy> ... </el-tab-pane>
  <el-tab-pane label="芒果块管理" name="wallet" lazy> ... </el-tab-pane>
  ```
  ```ts
  // onMounted 只加载首屏需要的目录；其余按需
  onMounted(async () => {
    if (denied.value) return
    await loadCatalog()
  })

  // 切换页签时按需加载（配合 lazy，只在首次进入时请求）
  watch(activeTab, (tab) => {
    if (denied.value) return
    if (tab === 'assets' && !assets.value.length) void loadAssets()
    else if (tab === 'packs' && !packs.value.length) void loadPacks()
    // wallet 由 MangoWalletAdmin 自身 onMounted 负责
  })
  ```
- **是否建议直接改**：是（`lazy` 一行改动，收益明显）。

---

## 4. [中等] MiaomiaoView 地铁 tab 全量渲染线路+站点，无分页；tab 非 lazy

- **文件:行号**：`src/views/MiaomiaoView.vue:191`（`v-for="line in playerStore.metroLines"`）、`:210`（`v-for="st in playerStore.metroStations"`）、`:182/225/8/80/123`（各 `el-tab-pane` 均无 `lazy`）。
- **根因**：本页其它 tab 都做了分页保护（`resPageSize/mkPageSize/lmPageSize/msptPageSize` 均 100/页，见 `:354-363`，注释明确「避免一次渲染 1800+ 行」），**唯独「地铁线路」tab 直接 `v-for` 全量渲染**线路与全部站点卡片，没有任何切片。同时 `el-tabs` 各 pane 非 lazy。
- **量化影响**：`metroStations` 为服务器地铁站点全量（配合本页 residences≈1800 的规模，站点数百量级很常见）；一次进入地铁 tab 即创建数百个 `.marker-card` DOM 节点，并因元素常驻不销毁，长期占用内存；非 lazy 还使隐藏页签的表格随首屏一起挂载。
- **修复方案（含完整可替换代码）**：
  ```vue
  <!-- 页签加 lazy -->
  <el-tab-pane label="领地排行榜" ... lazy>
  <el-tab-pane label="地铁线路" name="metro" lazy>
  ```
  ```ts
  // 新增站点分页，模板改为遍历 pagedStations
  const stPage = ref(1)
  const stPageSize = 100
  watch(mkSearch, () => { mkPage.value = 1 })               // 已有
  watch(() => playerStore.metroStations.length, () => { stPage.value = 1 })
  const pagedStations = computed(() => {
    const start = (stPage.value - 1) * stPageSize
    return playerStore.metroStations.slice(start, start + stPageSize)
  })
  ```
  ```vue
  <div class="markers-grid">
    <div v-for="st in pagedStations" :key="st.id" class="marker-card"> ... </div>
  </div>
  <div class="table-pagination" v-if="playerStore.metroStations.length > stPageSize">
    <el-pagination v-model:current-page="stPage" :page-size="stPageSize"
      :total="playerStore.metroStations.length" layout="total, prev, pager, next" background small />
  </div>
  ```
- **是否建议直接改**：是。

---

## 5. [中等] LXGallerySection 相册全量 v-for（无分页/渐进渲染）

- **文件:行号**：`src/components/lixiangxiang/LXGallerySection.vue:27`（`v-for="img in filteredImages"`）、`:92-94`（`filteredImages` 直接返回全部 `props.images`）。
- **根因**：相册按分类 `filter` 后**一次性渲染全部 `<figure><img></figure>`**，无分页或分批。`loading="lazy"` 只延迟图片**下载**，不延迟 DOM 创建。
- **量化影响**：理想乡官网为公开页，图片由用户持续上传，累计可达数百张；一次进入相册即创建数百个 `figure + img` 节点，首帧 DOM/CSS 布局与内存压力上升，移动端明显。
- **修复方案（含完整可替换代码）**：分批「加载更多」（也可换 IntersectionObserver 无限滚动）：
  ```ts
  const PAGE = 24
  const shown = ref(PAGE)
  const visibleImages = computed(() => filteredImages.value.slice(0, shown.value))
  watch(activeCat, () => { shown.value = PAGE })
  ```
  ```vue
  <div class="lx-masonry">
    <figure v-for="img in visibleImages" :key="img.id" class="lx-photo" @click="openPreview(img)"> ... </figure>
  </div>
  <div v-if="visibleImages.length < filteredImages.length" class="lx-load-more">
    <button class="pixel-btn" @click="shown += PAGE">加载更多（{{ shown }}/{{ filteredImages.length }}）</button>
  </div>
  ```
  > 注意：`filteredImages` 仍用于灯箱 `step()/previewIndex` 的全量索引，保持不变即可。
- **是否建议直接改**：是。

---

## 6. [中等] WarehouseDetailView 材料表全量渲染，无分页/虚拟滚动

- **文件:行号**：`src/views/WarehouseDetailView.vue:128`（`<el-table :data="warehouseStore.materials" max-height="600">`）
- **根因**：材料统计为「仓库内所有物品类型」，直接整表绑定。`el-table` **不做虚拟滚动**（虚拟需 `el-table-v2`），`max-height` 只裁剪出滚动视口，**所有行仍会创建真实 DOM**。
- **量化影响**：大型仓库材料种类可达数百~上千，`el-table` 每行多列 + slot，一次性渲染上千行会造成明显首帧卡顿与内存占用；该页在扫描完成后刷新 `materials` 时还会整表重渲染。
- **修复方案（含完整可替换代码）**：前端分页（简单）：
  ```ts
  const matPage = ref(1)
  const matPageSize = 100
  const pagedMaterials = computed(() => {
    const start = (matPage.value - 1) * matPageSize
    return warehouseStore.materials.slice(start, start + matPageSize)
  })
  watch(() => warehouseStore.materials.length, () => { matPage.value = 1 })
  ```
  ```vue
  <el-table :data="pagedMaterials" style="width: 100%; margin-top: 12px" max-height="600"> ... </el-table>
  <div v-if="warehouseStore.materials.length > matPageSize" class="pane-footer">
    <el-pagination v-model:current-page="matPage" :page-size="matPageSize"
      :total="warehouseStore.materials.length" layout="total, prev, pager, next" background small />
  </div>
  ```
  > 若需保留「长列表不翻页」体验，改用 Element Plus `el-table-v2` 虚拟滚动。
- **是否建议直接改**：是。

---

## 7. [中等] MoveControlPad 视角 80ms 定时发请求且无 in-flight 保护

- **文件:行号**：`src/components/bot/MoveControlPad.vue:104-113`（`onLookMove` → `setInterval(flushLook, 80)`）、`:115-137`（`flushLook` 发 `botApi.look`）。
- **根因**：拖动视角摇杆时以 **80ms（≈12.5 次/秒）** 的频率调用 `botApi.look`；`flushLook` 发请求后不等待返回即由定时器继续下一次，**若后端响应 >80ms 则请求在途叠加**。虽为交互态（松手即 `stopLookTimer`），但长按不松会持续 12.5 rps。
- **量化影响**：单次拖拽 3s ⇒ ≈37 个请求，后端慢时并发叠加、UI 侧内存/连接抖动；低频设备上易触发接口超时取消。
- **修复方案（含完整可替换代码）**：加「上一请求未返回则跳过」+ 提高到 ~120ms（仍流畅）：
  ```ts
  let lookInflight = false
  function flushLook() {
    if (!lookPending) { stopLookTimer(); return }
    if (lookInflight) return                 // 上一请求未回，跳过本帧，避免叠加
    const { yaw, pitch } = lookPending
    lookPending = null
    lookInflight = true
    botApi.look(props.botId, { yaw, pitch })
      .then((resp: any) => { /* 回读修正 baseYaw/basePitch 保持原逻辑 */ })
      .catch(() => { /* 限频提示保持原逻辑 */ stopLookTimer() })
      .finally(() => { lookInflight = false })
  }
  // onLookMove 里：lookTimer = window.setInterval(flushLook, 120)
  ```
- **是否建议直接改**：可选（体验敏感组件，建议改）。

---

## 8. [轻微] MccFileManagerPanel 目录文件全量 v-for，无分页/虚拟化

- **文件:行号**：`src/components/MccFileManagerPanel.vue:44-58`（`v-for="file in fileList"`）
- **根因**：当前目录文件列表直接全量渲染；`fileList` 来自后端目录列表，未做切片。日志目录、`world/` 等大目录可能上千条目。
- **量化影响**：打开超大目录时一次创建上千 `.file-row` DOM，切换目录时整体重渲染，输入/滚动卡顿。
- **修复方案（含完整可替换代码）**：前端分页或虚拟列表；最小改动：
  ```ts
  const filePage = ref(1)
  const filePageSize = 200
  const pagedFiles = computed(() => {
    const start = (filePage.value - 1) * filePageSize
    return fileList.value.slice(start, start + filePageSize)
  })
  // 切换目录后 filePage.value = 1
  ```
  ```vue
  <div v-for="file in pagedFiles" :key="file.path" ...> ... </div>
  ```
- **是否建议直接改**：可选（管理端低频页，视目录规模）。

---

## 9. [轻微] MangoWalletAdmin「发放时装」下拉全量渲染所有目录项为 el-option

- **文件:行号**：`src/components/fashion/MangoWalletAdmin.vue:144-149`
- **根因**：`<el-select filterable>` 内 `v-for="item in cosmetics"`，`cosmetics` 即 `catalogRows`（全量时装目录）。Element Plus 下拉打开时会把所有选项渲染进 DOM。
- **量化影响**：目录数千件时，展开一次下拉即创建数千 `el-option` 节点，弹层打开卡顿；配合 `filterable` 每次输入还会全量过滤。
- **修复方案（含完整可替换代码）**：改远程搜索（按关键字分页拉取），避免一次性渲染全量：
  ```ts
  const grantOptions = ref<AdminCatalogItem[]>([])
  const grantLoading = ref(false)
  async function searchCosmetics(kw: string) {
    grantLoading.value = true
    try {
      // 若有 /admin/catalog?keyword= 接口优先用；否则本地先 slice
      const q = kw.trim().toLowerCase()
      grantOptions.value = (q
        ? props.cosmetics.filter(c => c.cosmeticId.toLowerCase().includes(q) || (c.name || '').toLowerCase().includes(q))
        : props.cosmetics).slice(0, 50)
    } finally { grantLoading.value = false }
  }
  ```
  ```vue
  <el-select v-model="grant.cosmeticId" filterable remote :remote-method="searchCosmetics"
             :loading="grantLoading" placeholder="输入名称/ID 搜索" style="width: 100%">
    <el-option v-for="item in grantOptions" :key="item.cosmeticId"
      :label="`${item.cosmeticId}${item.name ? ' · ' + item.name : ''}`" :value="item.cosmeticId" />
  </el-select>
  ```
- **是否建议直接改**：可选（仅弹窗内，低频）。

---

## 10. [轻微] AppLayout window resize 监听未节流

- **文件:行号**：`src/components/layout/AppLayout.vue:245-257`
- **根因**：`handleViewportChange` 在 `resize` 上直接绑定，内部调用 3 次 `window.matchMedia(...)` 并写两个 ref。窗口拖拽期间 `resize` 每帧触发。
- **量化影响**：拖拽调整窗口时每秒触发数十次 `matchMedia` + 响应式写入，虽单次很轻，但叠加在布局重排上易造成轻微掉帧。
- **修复方案（含完整可替换代码）**：
  ```ts
  let rafId = 0
  function onResize() {
    if (rafId) return
    rafId = requestAnimationFrame(() => { rafId = 0; handleViewportChange() })
  }
  onMounted(() => { window.addEventListener('resize', onResize); onResize() })
  onBeforeUnmount(() => { window.removeEventListener('resize', onResize); if (rafId) cancelAnimationFrame(rafId) })
  ```
- **是否建议直接改**：可选（低风险小优化）。

---

## 11. [轻微] MembersView / LixiangxiangAdmin 表格全量渲染，无分页

- **文件:行号**：`src/views/MembersView.vue:18-20`（`el-table :data="users"`，整页无 `el-pagination`）；`src/views/lixiangxiang/LixiangxiangAdmin.vue:51`（members）、`:81`（bases）、`:121`（images）三张表均 `:data` 全量。
- **根因**：成员/基地/图片列表直接整表绑定，无分页、无虚拟滚动。
- **量化影响**：站点成员、相册图片数量增长后，管理端表格一次性渲染全部行（图片表每行还带缩略图），滚动与首帧变慢。当前规模下影响有限，属**随数据增长会恶化**的项。
- **修复方案（含完整可替换代码）**：与 #6 同款前端分页：
  ```ts
  const page = ref(1); const pageSize = 50
  const pagedUsers = computed(() => users.value.slice((page.value - 1) * pageSize, page.value * pageSize))
  watch(() => users.value.length, () => { page.value = 1 })
  ```
  ```vue
  <el-table :data="pagedUsers" ...> ... </el-table>
  <el-pagination v-model:current-page="page" :page-size="pageSize" :total="users.length"
    layout="total, prev, pager, next" background small />
  ```
- **是否建议直接改**：可选（数据量小可不改，建议加个分页兜底）。

---

## 12. [轻微] MccWebTerminal 终端每来一行都 slice(1000) 生成新数组 + 全量 filter

- **文件:行号**：`src/components/MccWebTerminal.vue:571-578`（`watch(terminalLines, ...)` → `appendNewLines`）；`src/stores/mccInstance.ts:189-201`（`pushTerminalLine` 每次 `[...existing, 新行].slice(-1000)`）；`:105-108`（历史合并同样 `slice`）。
- **根因**：`pushTerminalLine` **每收到一行日志就重建一个最多 1000 元素的数组**，从而让 `terminalLines` 计算属性引用变化、触发 `watch`；`appendNewLines` 又对整段数组 `filter(line => line.seq > lastSeq)`。即每行日志的成本是 O(1000) 拷贝 + O(1000) 过滤。
- **量化影响**：日志量大的 bot（如刷屏）每秒数十行时，每秒产生数十次千元素数组分配与全量 filter；上限 1000 使单次成本恒定但频率高，长期占用 CPU/GC。功能正确，属可优化项。
- **修复方案（含完整可替换代码）**：改为**原地追加 + 超限才截断**，并让组件只处理「新增行」：
  ```ts
  // stores/mccInstance.ts —— pushTerminalLine
  pushTerminalLine(payload: MccTerminalLine & { instance_id: string }) {
    const arr = this.terminalLines[payload.instance_id] || (this.terminalLines[payload.instance_id] = [])
    arr.push(payload)
    if (arr.length > TERMINAL_MAX_LINES) arr.splice(0, arr.length - TERMINAL_MAX_LINES) // 原地裁剪，不重建引用
  }
  ```
  组件侧改用浅层 `watch` 传入的行批次即可（若 store 保留「最近一批」字段），避免每次对整段数组 filter。
- **是否建议直接改**：可选（核心诉求是高频日志场景的 CPU/GC）。

---

## 13. [轻微] v-for 内联箭头函数，每次渲染重建闭包

- **文件:行号**：`src/views/MembersView.vue:31`（`@change="(val: string) => changeRole(row, val)"` 在表格行 v-for 内）；`src/views/lixiangxiang/LixiangxiangAdmin.vue`（多处行内 `@click` 闭包）；`src/views/MapArtBuildView.vue:160`（`:key="m.item_id"` 的 `materials?.slice(0, 12)` 每次渲染新建数组）。
- **根因**：模板中每次渲染都为每个 `el-option / 行` 新建箭头函数或表达式（如 `slice` 生成新数组），Vue 无法复用，触发子组件 props/事件处理器更新。
- **量化影响**：单行开销小，但表格/下拉行数多（数百行）时，每次父组件重渲染都会重建数百个闭包/数组，累积成可感的渲染开销。属典型「每次渲染新建函数/对象」反模式。
- **修复方案（含完整可替换代码）**：提取为具名方法并传参；数组在 computed 中缓存：
  ```ts
  // MembersView.vue：模板改为 @change="onRoleChange(row)"
  function onRoleChange(row: any) { return changeRole(row, row.role) }
  // 或用事件对象：@change="changeRole(row, $event)"
  ```
  ```ts
  // MapArtBuildView.vue：避免模板里 slice
  const topMaterials = computed(() => (materials.value || []).slice(0, 12))
  // 模板：v-for="m in topMaterials"
  ```
- **是否建议直接改**：可选（低优先级代码整洁性优化）。

---

## 附：已核验「无问题」的关键点（避免误报）

- **deep 监听巨型对象**：全 `src/views`、`src/components` 未发现 `watch(..., { deep: true })`；`watch(filteredTasks, ...)` 等均为浅层引用比较。
- **ECharts 懒加载**：`src/main.ts:17` 用 `defineAsyncComponent(() => import('@/components/monitor/LazyVChart.vue'))`，仅监控页首次渲染 `<v-chart>` 才拉 echarts chunk，未进主包。
- **路由懒加载**：`src/router/index.ts` 所有业务视图均为 `() => import(...)`。
- **xterm 卸载释放**：`src/components/MccWebTerminal.vue:610-624` 在 `onBeforeUnmount` 中 `socket.off`、`resizeObserver.disconnect()`、`terminal.dispose()`，且已改用 `onBeforeUnmount` 清理。
- **多数监听器成对清理**：`MccWebTerminal` 的 pointer/touch、`AppLayout` 的 resize/keydown、`ContainerPanel` 的 `vmt:gui-opened`、`InventoryGrid` 的 document 监听、`MetricsChart` 的 `matchMedia`、`useResponsivePageSize`/`useReveal` 的 observer 均有对应移除。
- **three.js**：全 `src` 未直接 `import 'three'`（3D 预览走 `BotManageView` 的受控 iframe，默认折叠、展开才加载、折叠即清空 src），故无 renderer 泄漏问题；three.js 依赖可视为未使用。
- **大表分页**：FashionWardrobe/FashionStore/FashionAdmin/WarehouseItems/TaskCenter/Miaomiao(除地铁 tab)/MangoWallet 等均已做前端分页；`v-for` 基本都带稳定 `:key`（如 `item.cosmeticId`、`bot.bot_id`、`st.id`）。
