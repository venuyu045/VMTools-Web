# 前端基础设施层性能审查报告（只读）

- 审查对象：`/workspace/VMTools-Web/vmtools-next/frontend`
- 技术栈：Vue 3.5 · Vite 8 · Pinia 3 · Vue Router 4 · Element Plus 2.14 · ECharts 6 · @xterm/xterm 6 · three.js 0.185 · socket.io-client 4
- 审查范围：`src/stores/**`、`src/composables/**`、`src/api/**`、`src/utils/**`、`src/router/index.ts`、`src/main.ts`、`src/App.vue`、`vite.config.ts`、`index.html`
- 审查日期：2026-12-06　｜　全部结论均为实读源码 + 实测产物得出，未修改任何源码。

## 实测基线（可核验）

在既有构建产物 `backend/static/` 上实测（命令：`ls -lahS backend/static/assets`、`gzip -c <f>|wc -c`）：

| 产物 | 原始体积 | gzip | 是否首屏加载 |
|---|---|---|---|
| `auth-C9o2aqIu.js`（入口三方供应商 chunk） | **965 KB** | **307.4 KB** | ✅ `index.html` `<head>` 内 `modulepreload` |
| `index-DDUN72rY.css`（Element Plus 全量样式 + 全局） | **737 KB** | **176.0 KB** | ✅ 渲染阻塞 `<link rel=stylesheet>` |
| `index-BwnEcvz3.js`（应用入口） | 72 KB | — | ✅ |
| `runtime-core.esm-bundler-*.js` | 67 KB | — | ✅ |
| `pinia-*.js` | 5.9 KB | — | ✅ |

即：任意访客（含未登录访问登录页/公开页）首屏必须下载 **约 1.1 MB JS + 737 KB CSS（合计 ≈1.84 MB，gzip ≈500 KB）** 后才会出现可交互界面。
`backend/static/assets/auth-*.js` 内实测含 `el-button`/`el-dialog`/`el-select`/`el-input`/`ElConfigProvider` 等全量 Element Plus 代码；`index-*.css` 实测含 `el-button`×580、`el-table`×548、`el-select`×143、`el-dialog`×59 等全组件样式（= 全量 CSS）。
全站模板共使用 **38 个**不同 `el-*` 组件（`el-button` 239 次、`el-form-item` 199 次、`el-input` 131 次…），远小于 Element Plus 全量组件集。

---

## 问题清单（按影响排序）

### 1. [严重] Element Plus 全量引入 + 全量 CSS 打进入口 chunk，首屏阻塞 ~483 KB(gzip)
- **文件:行号**：`src/main.ts:3-5, 24`；`vite.config.ts:48-52`（build 无 manualChunks）；产物 `backend/static/assets/auth-C9o2aqIu.js`、`index-DDUN72rY.css`
- **根因**：`main.ts` 执行 `import ElementPlus from 'element-plus'` + `app.use(ElementPlus, {...})` 全量注册，并 `import 'element-plus/dist/index.css'` 全量样式。全量注册使整个组件库无法被 tree-shake，全部并进入口三方 chunk，并被 Vite 通过 `<link rel="modulepreload">` 提前预取；而业务模板又依赖全局注册的 `<el-xxx>`（38 个组件、`el-button` 达 239 处），所以不能简单删掉注册。
- **量化影响**：入口 JS 实测 **965 KB / 307 KB gzip**、CSS **737 KB / 176 KB gzip**，全部在首屏（登录页/公开页也）加载。按需引入后 Element Plus 部分通常可降到此量级的一半以下（38/60+ 组件），预计首屏 JS 减少约 **500–600 KB**、CSS 减少约 **400–500 KB**（gzip 合计约省 250–350 KB），直接缩短移动端首屏可交互时间。
- **修复方案（推荐：按需自动注册，模板写法不变）**：
  ```bash
  npm i -D unplugin-auto-import unplugin-vue-components
  ```
  ```ts
  // vite.config.ts —— 在 plugins 数组增加两项（其余保持原样）
  import AutoImport from 'unplugin-auto-import/vite'
  import Components from 'unplugin-vue-components/vite'
  import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'

  export default defineConfig({
    plugins: [
      vue(),
      AutoImport({ resolvers: [ElementPlusResolver()] }),
      Components({ resolvers: [ElementPlusResolver()] }),
      { /* clean-static-assets 原插件保持不变 */ name: 'clean-static-assets', apply: 'build', buildStart() { /* ...原逻辑... */ } },
    ],
    // ...resolve/server/build 其余保持不变
  })
  ```
  ```ts
  // src/main.ts —— 完整替换（移除全量 EP 与全量 CSS，保留暗色变量）
  import { createApp, defineAsyncComponent } from 'vue'
  import { createPinia } from 'pinia'
  import 'element-plus/theme-chalk/dark/css-vars.css' // 仅暗色 CSS 变量（体积很小，必须保留）
  import './styles/fonts.css'
  import './styles/global.css'
  import App from './App.vue'
  import router from './router'

  const LazyVChart = defineAsyncComponent(() => import('@/components/monitor/LazyVChart.vue'))

  const app = createApp(App)
  app.use(createPinia())
  app.use(router)
  app.component('v-chart', LazyVChart)
  app.mount('#app')
  ```
  ```vue
  <!-- src/App.vue —— 用 ElConfigProvider 提供中文 locale（替代原 app.use(ElementPlus,{locale})） -->
  <template>
    <el-config-provider :locale="zhCn">
      <router-view />
    </el-config-provider>
  </template>

  <script setup lang="ts">
  import { onUnmounted, watch } from 'vue'
  import zhCn from 'element-plus/es/locale/lang/zh-cn'
  import { useAuthStore } from '@/stores/auth'
  import { useSocketIO } from '@/composables/useSocketIO'

  const authStore = useAuthStore()
  const { connect, disconnect } = useSocketIO()

  if (authStore.isLoggedIn) {
    authStore.ensureUser() // 与路由守卫共用 in-flight 去重（见问题 6）
    connect()
  }
  watch(() => authStore.isLoggedIn, (loggedIn) => { loggedIn ? connect() : disconnect() })
  onUnmounted(() => { disconnect() })
  </script>
  ```
  若 `unplugin` 版本与 Vite 8 不兼容的兜底：保留 `app.use(ElementPlus)` 但改为手动注册 38 个组件（`import { ElButton, ElTable, ... } from 'element-plus'` + 逐个 `app.component`），并删除 `element-plus/dist/index.css`，改为 `import 'element-plus/es/components/button/style/css'` 等按组件样式。工作量大但零新增依赖。
- **是否建议直接改**：✅ 建议（收益最大的单点改动，需回归全站弹窗/表格/表单样式）

---

### 2. [中等] 缺少 manualChunks，第三方库与业务全部并入单一入口 chunk，缓存粒度差
- **文件:行号**：`vite.config.ts:48-52`（`build` 仅配置 `outDir/emptyOutDir`，无 `rollupOptions.output.manualChunks`）
- **根因**：未显式分包，Rolldown/Vite 把 Element Plus + axios + socket.io + dayjs 等全部第三方压进同一个 `auth-*.js`（965 KB）。任一业务/依赖变更都会使该巨型 chunk 的 hash 变化，长期缓存几乎失效；且无法把「很少变动的三方库」与「频繁变动的业务代码」分离。
- **量化影响**：965 KB chunk 与 72 KB 业务 chunk 混为一体，发版后浏览器需重新下载近 1 MB 供应商代码；拆包后三方库可长期命中强缓存，重复访问/发版后二次加载可省约 **900 KB** 下载。
- **修复方案（与问题 1 叠加使用）**：
  ```ts
  // vite.config.ts：在 build 中补充此块（与问题1的按需引入配合）
  build: {
    outDir: process.env.VITE_OUT_DIR || path.resolve(__dirname, '../backend/static'),
    emptyOutDir: false,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return
          if (id.includes('element-plus') || id.includes('@element-plus')) return 'el-plus'
          if (id.includes('echarts') || id.includes('vue-echarts') || id.includes('zrender')) return 'echarts'
          if (id.includes('@xterm')) return 'xterm'
          if (id.includes('three')) return 'three'
          if (id.includes('socket.io') || id.includes('engine.io')) return 'socketio'
          return 'vendor'
        },
      },
    },
  },
  ```
- **是否建议直接改**：✅ 建议（改动小、无业务风险）

---

### 3. [中等] 终端 store 每收到一行输出就整表 O(n) 复制 + 深响应式 + 触发全量 watcher
- **文件:行号**：`src/stores/mccInstance.ts:96-109`（`mergeTerminalLines`）、`src/stores/mccInstance.ts:189-202`（`pushTerminalLine`）；消费端 `src/components/MccWebTerminal.vue:571`（`watch(terminalLines, …)`）、`:91`（`computed(() => store.terminalLines[id] || [])`）；常量 `TERMINAL_MAX_LINES = 1000`
- **根因**：`pushTerminalLine` 每来一行都 `[...existing, newLine].slice(-1000)` 生成**全新数组**并覆盖响应式属性：①每次 O(1000) 深拷贝；②`.some(l => l.seq === seq)` 线性去重（seq 递增时新行总是在末尾 → 最坏扫满 1000）；③数组引用整体替换会让 `computed terminalLines` 与 `watch(terminalLines)` 每次都触发，`appendNewLines` 重新 diff；④`state` 内数组被 Pinia 深度响应式代理，1000 行 × 每行对象均被 Proxy 包裹。`mergeTerminalLines` 每次还先 `new Set(existing.map(seq))`（O(n)）+ `sort`（O(n log n)）。
- **量化影响**：MCC/MF bot 活跃时终端输出可达每秒数十行；每行 O(n)+重建数组+全量响应式追踪，10–50 行/秒即产生 **1万–5万次对象拷贝/秒** 与同频 watcher 唤醒，多实例同时开终端时主线程明显卡顿、输入延迟。
- **修复方案（原位追加 + 快路径去重，消除整表复制）**：
  ```ts
  // src/stores/mccInstance.ts —— 替换 mergeTerminalLines 与 pushTerminalLine
  mergeTerminalLines(instanceId: string, items: MccTerminalLine[]) {
    if (!Array.isArray(items) || !items.length) return
    const arr = this.terminalLines[instanceId] || (this.terminalLines[instanceId] = [])
    const seen = new Set(arr.map(l => l.seq))
    for (const line of items) {
      if (seen.has(line.seq)) continue
      seen.add(line.seq)
      arr.push({ seq: line.seq, stream: line.stream, content: line.content, created_at: line.created_at })
    }
    arr.sort((a, b) => a.seq - b.seq)
    const overflow = arr.length - TERMINAL_MAX_LINES
    if (overflow > 0) arr.splice(0, overflow)   // 原数组上裁剪，不新建数组
  },
  pushTerminalLine(payload: MccTerminalLine & { instance_id: string }) {
    const key = payload.instance_id
    const arr = this.terminalLines[key] || (this.terminalLines[key] = [])
    const lastSeq = arr.length ? arr[arr.length - 1].seq : 0
    if (payload.seq <= lastSeq && arr.some(l => l.seq === payload.seq)) return // 仅乱序才走 O(n)
    arr.push({ seq: payload.seq, stream: payload.stream, content: payload.content, created_at: payload.created_at, from_sid: payload.from_sid })
    const overflow = arr.length - TERMINAL_MAX_LINES
    if (overflow > 0) arr.splice(0, overflow)
  },
  ```
  ```ts
  // src/components/MccWebTerminal.vue —— 原位 push 不再改变 computed 引用，watch 需改为监听长度：
  // 原：watch(terminalLines, (lines) => { ... })
  // 改：
  watch(() => terminalLines.value.length, () => {
    const lines = terminalLines.value
    if (lastSeq === 0 && lines.length > 0) renderAllLines()
    else appendNewLines(lines)
  })
  ```
- **是否建议直接改**：✅ 建议（现代码在输出密集时是明确的热点；改后行为不变）

---

### 4. [中等] onlinePlayers 以深响应式保存大量几何数组，并对领地×区域做重计算
- **文件:行号**：`src/stores/onlinePlayers.ts:124-134`（`ref<...[]>` 声明全部大数组）、`:200-229`（`residencesByWorld` + `regionResidences` 的 `pointInPolygon` 双层循环）、`:279-306`（setter 整体替换）
- **根因**：`players / residences / regions / markers / landmarks / metroLines / metroStations` 用 `ref` 深度响应式保存；其中 `residences[].shape`、`regions[].shape`、`metroLines[].line` 是**大量多边形坐标点数组**，每个点/嵌套结构都被 Vue Proxy 包裹。`regionResidences` 计算为 `regions × 同世界 residences × 多边形边数` 的点包含测试。这些数组均「整体替换、从不原地改」，深度响应式纯属浪费。
- **量化影响**：服务器领地/区域数据通常数百~上千条、每条 shape 几十个点 → 数千~数万顶点被逐个代理，内存与首次渲染开销放大；`regionResidences` 在 `MiaomiaoView`（`src/views/MiaomiaoView.vue:277-285`）每 60s 数据刷新时全量重算一次，O(R×S×V) 可达数十万次比较，切到该页/数据推送后有可感知卡顿。
- **修复方案（大数组改 shallowRef，整体替换语义不变）**：
  ```ts
  // src/stores/onlinePlayers.ts
  import { ref, shallowRef, computed } from 'vue'
  // 原：const residences = ref<ResidenceEntry[]>([])
  const residences = shallowRef<ResidenceEntry[]>([])
  const regions = shallowRef<RegionEntry[]>([])
  const markers = shallowRef<MarkerEntry[]>([])
  const landmarks = shallowRef<LandmarkEntry[]>([])
  const metroLines = shallowRef<MetroLineEntry[]>([])
  const metroStations = shallowRef<MetroStationEntry[]>([])
  const players = shallowRef<OnlinePlayer[]>([])
  // events 保持 ref（100 条小对象，需 unshift 原地更新）
  ```
  `setXxx(list) { x.value = list }` 无需改动——`shallowRef` 在 `.value` 整体替换时仍会触发依赖它的 computed/watch，只是不再深度代理每个顶点。
  （如需进一步优化 `regionResidences`，可对 `regions` 先按 `world` 分桶再逐桶匹配，避免跨世界无谓测试。）
- **是否建议直接改**：✅ 建议（低风险，收益明确）

---

### 5. [中等] mccInstance 按实例保存的 Map 无上限，删除实例不清引用 → 内存泄漏
- **文件:行号**：`src/stores/mccInstance.ts:88-91`（`deleteInstance` 仅过滤 `instances`）、`:9-20`（`terminalLines/fileLists/fileBreadcrumbs/fileTrees/fileContents/accountConfigs/actionLoading` 均为以 instanceId 为键的全局 Map）、`:108`（terminal 最多 1000 行/实例）、`:126`（`fileContents[`${instanceId}:${path}`]` 无淘汰）
- **根因**：这些缓存字典是模块级 Pinia state，键为实例 id；`deleteInstance` 只把实例从列表移除，未删除对应的 `terminalLines[id]`（可达 1000 行）、`fileContents['id:path']`（整文件内容）、`fileTrees`、`fileLists` 等。实例删除后其终端历史与文件内容永久驻留内存，且无任何容量上限。
- **量化影响**：每实例终端 1000 行（含 reactively 代理）× 多实例；文件编辑器打开过的每个文件全文保留。删除/重建实例（MCC 管理常见操作）后旧数据永不释放，长时间运行的单页应用内存持续上涨（数十 MB 级）。
- **修复方案（删除实例时清理所有按实例维度缓存）**：
  ```ts
  // src/stores/mccInstance.ts —— 替换 deleteInstance
  async deleteInstance(instanceId: string) {
    await mccInstanceApi.delete(instanceId)
    this.instances = this.instances.filter(item => item.instance_id !== instanceId)
    delete this.terminalLines[instanceId]
    delete this.fileLists[instanceId]
    delete this.fileBreadcrumbs[instanceId]
    delete this.fileTrees[instanceId]
    delete this.accountConfigs[instanceId]
    delete this.actionLoading[instanceId]
    for (const key of Object.keys(this.fileContents)) {
      if (key.startsWith(instanceId + ':')) delete this.fileContents[key]
    }
  },
  ```
- **是否建议直接改**：✅ 建议（明确的资源泄漏路径）

---

### 6. [中等] 每次刷新（已登录）都会并发两次 `GET /auth/me`
- **文件:行号**：`src/App.vue:18-21`（`authStore.getMe()`）与 `src/router/index.ts:132-134`（守卫 `await authStore.ensureUser()`）并存；`src/stores/auth.ts:100-107`（`getMe` 无 in-flight 去重）、`:116-133`（`ensureUser` 仅自身去重）
- **根因**：硬刷新 / 直接输 URL 后 `state.user` 为 null。路由守卫在 `isLoggedIn && !user` 时 `await ensureUser()`（内部走 `userInflight` 去重并发一次 `getMe`）；与此同时 `App.vue` setup 又独立调用 `authStore.getMe()`（不走 `userInflight`）。两条独立代码路径各发一次相同请求。守卫逻辑对 public / guestReadable 页也无条件执行该判断，故**任何**已登录页面加载都会双发。
- **量化影响**：每次整页加载多 1 次 `GET /auth/me`（携带完整用户对象），并发期间后端多一次鉴权/DB 查询；弱网下还会放大首屏等待。虽单请求不大，但属于 100% 复现的重复请求。
- **修复方案**：
  ```ts
  // src/App.vue —— 已并入问题 1 的完整替换：把 authStore.getMe() 改为 authStore.ensureUser()
  // （ensureUser 内部 userInflight 与守卫共用同一 Promise，重复调用只发一次请求）
  ```
  ```ts
  // src/stores/auth.ts —— 为 getMe 自身也加 in-flight 去重（登录/QQ 绑定等直接调用方共用）
  async getMe() {
    if (this.user) return
    if (!userInflight) {
      userInflight = authApi.getMe()
        .then(({ data }) => { this.user = data })
        .catch(() => { this.logout() })
        .finally(() => { userInflight = null })
    }
    await userInflight
  },
  ```
- **是否建议直接改**：✅ 建议（结合问题 1 的 `App.vue` 一并改）

---

### 7. [中等] 请求层无通用去重/缓存，相同 GET 并发或重复进入页面会重复打到后端
- **文件:行号**：`src/api/client.ts`（全文 66 行，仅含 401 闩锁，无任何 in-flight 去重/缓存）；各处 `fetchXxx()` 直接 `client.get`（如 `src/stores/mapArt.ts:46-54`、`src/stores/bot.ts:29-37`、`src/stores/warehouse.ts:56-64`）
- **根因**：`client.ts` 只做了 `Authorization` 注入与 401 统一处理，未提供「同一 GET 并发只发一次」「短 TTL 缓存」的机制。多个组件/守卫/重试场景并发调用同一 `list()`/`getMe()` 时，每个调用都会真实请求后端（问题 6 即此类的具体表现之一）。
- **量化影响**：首屏多个页面组件（Dashboard/TaskCenter 等）常并发拉取相同列表；无去重时相同请求成倍放大，后端 QPS 与响应体解析次数上升，弱网下首屏更慢。
- **修复方案（新增可复用的去重 GET，业务按需替换；不影响 POST）**：
  ```ts
  // src/api/client.ts —— 追加
  import type { AxiosRequestConfig, AxiosResponse } from 'axios'
  const inflightGet = new Map<string, Promise<AxiosResponse<any>>>()
  /**
   * 并发去重 GET：完全相同的 url+params 在第一个请求返回前，其余调用复用同一 Promise。
   * 不缓存已完成的响应（避免陈旧数据），仅合并并发。
   */
  export function getDeduped<T = any>(url: string, config?: AxiosRequestConfig): Promise<AxiosResponse<T>> {
    const key = url + '?' + new URLSearchParams((config?.params ?? {}) as Record<string, string>).toString()
    const existing = inflightGet.get(key)
    if (existing) return existing as Promise<AxiosResponse<T>>
    const p = client.get<T>(url, config).finally(() => inflightGet.delete(key))
    inflightGet.set(key, p as Promise<AxiosResponse<any>>)
    return p
  }
  ```
  将 `botApi.list / mapArtApi.listTasks / monitorApi.getMetrics` 等只读列表改为 `getDeduped(...)`；`getMe` 亦可改用它。
- **是否建议直接改**：⚠️ 建议先对只读列表接口灰度（去重为纯增量优化，不改响应语义）

---

### 8. [中等] 系统监控页「轮询 + socket 推送」双通道同时刷同一份数据
- **文件:行号**：`src/stores/monitor.ts:51-75`（`fetchMetrics/fetchProcesses` 会整体覆盖数组）；`src/composables/useSocketIO.ts:144-153`（`metrics_update`→`pushMetric`、`monitor_processes`→`pushProcesses` 实时推送）；触发方 `src/views/MonitorView.vue:157-164`（`setInterval(...,30000)` 无条件轮询）
- **根因**：socket 正常连接时后端已持续推送 metrics/processes，但监控页仍以固定 30s `setInterval` 无条件再拉一次 `fetchMetrics(60)`+`fetchProcesses()`。两条通道写同一个 store：socket 走 push（增量/限长），轮询走整体覆盖，既产生冗余请求，又用「最近 60 条 REST 结果」覆盖掉 socket 已累积的数据，造成图表回退/抖动。
- **量化影响**：每 30s 多 2 个请求（metrics 含 60 个采样点 + 进程列表），且每次覆盖使 200 点滚动窗口被重置；长时间停留监控页时请求与重渲染白白翻倍。
- **修复方案（仅当 socket 未连接时才走兜底轮询）**：
  ```ts
  // src/views/MonitorView.vue —— 利用 useSocketIO 已暴露的 connected()
  import { useSocketIO } from '@/composables/useSocketIO'
  const { connected } = useSocketIO()
  let fallbackTimer: ReturnType<typeof setInterval> | undefined
  onMounted(() => {
    refreshAll()
    fallbackTimer = setInterval(() => {
      if (connected()) return           // socket 在线 → 数据由推送更新，跳过轮询
      monitorStore.fetchMetrics(60)
      monitorStore.fetchProcesses()
    }, 30000)
  })
  ```
  （或把该判断下沉到 `monitor` store 的 `fetchProcesses/fetchMetrics` 内，作为通用兜底策略。）
- **是否建议直接改**：✅ 建议（抑制冗余请求 + 修复图表被覆盖抖动）

---

### 9. [轻微] `downloadFile` 用 `atob` + 手写逐字节循环同步解码，大文件阻塞主线程
- **文件:行号**：`src/stores/mccInstance.ts:152-158`
- **根因**：后端返回 base64，前端 `atob` 后再用 `for` 循环逐字节写入 `Uint8Array`。`atob` 与循环均为同步，文件越大阻塞越久；单资产上限 64 MB 时字符串与 Uint8Array 双份驻留内存。
- **量化影响**：以 10 MB 文件为例，`atob`+逐字节复制会产生千万级循环迭代，阻塞主线程数百毫秒~秒级，期间页面无响应。
- **修复方案**：
  ```ts
  async downloadFile(instanceId: string, path: string) {
    const { data } = await mccInstanceApi.downloadFile(instanceId, path)
    const binary = atob(data.content_base64)
    // 用原生 Uint8Array.from 替代手写 for 循环（更快、代码更少）
    return new Blob([Uint8Array.from(binary, c => c.charCodeAt(0))], { type: 'application/octet-stream' })
  },
  ```
  更优：若后端支持，`mccInstanceApi.downloadFile` 改用 `responseType: 'blob'` 直接拿二进制，彻底免去 base64 解码（需后端配合，超出本次只读范围）。
- **是否建议直接改**：⚠️ 可选（原生替换零风险；blob 直连需后端配合）

---

### 10. [轻微] useSocketIO 对高频事件无条件下 `console.log`，生产环境也执行
- **文件:行号**：`src/composables/useSocketIO.ts:100-102`（`task_log`）、`:121-123`（`scan_progress`）、`:70-76`（connect/disconnect）
- **根因**：`task_log` / `scan_progress` 属高频推送（建造/扫描过程日志），处理器仅 `console.log(payload)`，未按环境关闭。生产构建保留 console，每条事件都做一次格式化+控制台写入，且 DevTools 打开时 console 会持有 payload 引用。
- **量化影响**：建造/扫描期间每秒多条日志 → 持续的 console 写入开销与内存驻留（console 保留对象引用），低端机/长会话可感知。
- **修复方案**：
  ```ts
  const isDev = import.meta.env.DEV
  socket.on('task_log', (payload) => { if (isDev) console.log('[SIO] task_log:', payload) })
  socket.on('scan_progress', (payload) => { if (isDev) console.log('[SIO] scan_progress:', payload) })
  ```
- **是否建议直接改**：✅ 建议（一行包裹，零风险）

---

### 11. [轻微] 仓库物品接口默认 `page_size=5000`，单次拉全量
- **文件:行号**：`src/api/warehouse.ts:19-21`（`getMaterials(id, page = 1, pageSize = 5000)`）
- **根因**：列表接口默认一次取 5000 条物品明细，响应体可达数 MB；`src/stores/warehouse.ts:84-89` 又整体存入 `materials` 并被深度响应式化、整表渲染。
- **量化影响**：大型仓库 5000 行 × 每行多字段 → 数百 KB~MB 级 JSON 解析 + 全量响应式 + 表格渲染一次性完成，打开「仓库详情/物品页」明显卡顿。
- **修复方案**：默认页大小降到合理值并配合后端分页/虚拟滚动，例如 `pageSize = 200`，页面用 `el-pagination` 增量加载；或后端提供聚合接口只返回汇总。示例：
  ```ts
  getMaterials(id: string, page = 1, pageSize = 200) { // 原 5000 → 200
    return client.get(`/warehouses/${id}/materials`, { params: { page, page_size: pageSize } })
  },
  ```
- **是否建议直接改**：⚠️ 需与页面分页/加载逻辑一起改（单改默认值会影响现有「一次看全」行为）

---

### 12. [轻微] monitor 每次推送都用 `.slice()` 重建整个数组
- **文件:行号**：`src/stores/monitor.ts:76-90`（`pushMetric` 的 `this.metrics = this.metrics.slice(-200)`；`pushAlertEvent` 的 `this.alertEvents = this.alertEvents.slice(0, 100)`）
- **根因**：每次 metrics/alert 推送都 `push` 后 `slice` 生成新数组覆盖，O(200)/O(100) 拷贝 + 引用替换触发依赖重算。虽量级不大，但推送频率高（每秒级）时可优化为原地上限裁剪。
- **量化影响**：每秒多次 O(200) 拷贝与整表依赖重算，长期运行下的稳定小开销（单次 <0.1ms，可接受，属优化项）。
- **修复方案**：
  ```ts
  pushMetric(payload: MetricSample) {
    this.metrics.push(payload)
    const overflow = this.metrics.length - 200
    if (overflow > 0) this.metrics.splice(0, overflow)
  },
  pushAlertEvent(payload: AlertEvent) {
    this.alertEvents.unshift(payload)
    const overflow = this.alertEvents.length - 100
    if (overflow > 0) this.alertEvents.splice(overflow) // 删除尾部多余项
  },
  ```
- **是否建议直接改**：🔸 可选（微小优化，注意图表依赖数组引用时需确认）

---

### 13. [轻微] 依赖声明了 three.js / @types/three 但全仓未使用
- **文件:行号**：`package.json:13`（`"@types/three"` 误放 dependencies）、`package.json:25`（`"three"`）
- **根因**：全仓 `src` 无任何 `three` / `THREE` / `new THREE` / WebGL 引用（已 grep 核验，`MapArtBuildView.vue` 用原生 `<canvas>` 2D，未用 three）。声明为生产依赖既增加 `npm install` 体积与安全面，也埋下「未来有人 import 即被静态并入 chunk」的隐患；`@types/three` 属开发依赖却放在 dependencies。
- **量化影响**：当前不进入产物（因无 import），对线上包无直接影响；但 node_modules 体积/安装时间增加，且类型包放置错误。属依赖卫生问题。
- **修复方案**：
  ```bash
  npm uninstall three @types/three
  ```
  若确需保留类型供未来使用：`npm i -D @types/three`（移入 devDependencies），`three` 保留时须确保按路由 `await import('three')` 动态加载，切勿静态引入入口。
- **是否建议直接改**：🔸 可选（不影响线上性能，清理依赖即可）

---

## 结论与优先级建议

1. **先做（收益最高）**：问题 1（Element Plus 按需引入）+ 问题 2（manualChunks）——把首屏 ~1.84 MB 原始资源压到约一半，移动端首屏改善最明显。
2. **紧接着**：问题 3（终端 store 热路径）、问题 4（onlinePlayers 深响应式）——直接降低运行时主线程与内存压力。
3. **顺手修**：问题 5（实例删除内存泄漏）、问题 6（重复 /auth/me）、问题 8（监控双通道）、问题 9/10/11/12/13。
4. 路由层已全部使用 `() => import()` 懒加载、ECharts（`LazyVChart`）与 xterm（`MccWebTerminal`）均已隔离为独立懒加载 chunk（实测 566 KB / 412 KB，仅在对应页面加载），**这两项已是良好实践，未列为问题**。

> 说明：所有 file:line 均对应当前工作区源码；构建产物体积随 hash 变化，但「Element Plus 全量进入口 chunk + 全量 CSS」的结构性问题稳定存在，可在每次 `npm run build` 后用 `ls -lahS backend/static/assets` 与 `gzip -c` 复测。
