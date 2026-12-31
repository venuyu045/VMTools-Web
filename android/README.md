# VMTools 安卓 APP · v0.6.0（2026-12-24，第六版：统一任务中心 + 跨类型主页任务选取 + 分片刷新与本地时区修复）

> 分支 `vmtools-app-preview-20261221` 的 `android/` 目录。
> 从 12-21 的「初版样品」（Java 原生 View，静态写死数据）升级为 **Kotlin + Jetpack Compose 单 Activity 真数据版**。
> 范围契约见 `_work/android_app_discussion_2026-12-21/09-安卓APP第一版-实施方案-2026-12-22.md` §2。
> **v0.1.1 闪退修复（2026-12-22）**：用户真机反馈 v0.1.0「登录后直接闪退，再也打不开」→ 根因 Compose BOM 2024.01.00 依赖错配（material3 1.1.2 与 animation-core 1.6.0 的 KeyframesSpec.at 字节码不兼容 → CircularProgressIndicator 首次组合 NoSuchMethodError）→ 升 BOM 2024.02.00（material3 1.2.0 + animation-core 1.6.1）修复，versionCode 3 / versionName 0.1.1 重打包。详见 `_work/android_app_discussion_2026-12-21/12-安卓APP第一版-闪退修复-2026-12-22.md`。
> **v0.1.2 三页面加载失败修复（2026-12-22）**：上一轮 `/api/app/*` 未部署生产（404，只有走旧 `/api/auth/me` 的「我的」正常）→ 已 §11.3 部署 6 端点；另 summary 首调 9.6s > 旧 8s 超时 → 后端加 30s TTL 缓存 + App 读取超时 8s→30s（versionCode 4 / 0.1.2）。详见 `_work/android_app_discussion_2026-12-21/13-安卓APP第一版-三页面加载失败-2026-12-22.md`。
> **v0.2.0（2026-12-22，第二版）**：主页三格等高 / AppCache 本地缓存 / 预览双指缩放拖动+色板彩色 / 材料色块 / 地图画全状态机控制+6 统计+Bot 增删+日志+背包 / Bot 详情页 + 皮肤站头像。详见 `_work/android_app_discussion_2026-12-21/14-安卓APP第二版-需求审视与实施方案-2026-12-22.md`、`15-…实施报告`、`16-…QA报告`。
> **v0.3.0（2026-12-22，第三版）**：**Bot 管理全量移植** —— 列表页全量（排序/一键停止/强制终止/新建实例/删除/自动重连）+ 详情 7 tab（终端/账号/文件/背包/攻击/功能/插件）+ 实时终端（黑底、可拖动、1.5s 增量轮询、可发消息、§/ANSI 着色）+ 3D 预览 WebView + 移动控制/容器。详见 `_work/android_app_discussion_2026-12-21/18~21` 号报告。
> **v0.4.0（2026-12-23，第四版）**：**剩余 Bot 管理**（BotStatusView 的 MCC 状态/MF 状态两页 + 终端导出日志/浏览器打开/后台暂停轮询/ContainerPanel 窗口栈/命令历史↑↓）+ **/api/app/revision 实时快速内容刷新** + **手机端新投影文件上传→新建任务** + **地图画启停网络优化**（control 快路径 + _placed_by_mat 30s 缓存）。详见 `_work/android_app_discussion_2026-12-21/22~25` 号报告。
> **v0.5.0（2026-12-23，第五版）**：**Gitee 最新 UI 大重构 0260f7cf 接入（先修 5 处编译错）** + **地图画建造剩余（补货配置四段：指令/潜影盒/食物/睡眠 + 编辑任务/删除）** + **投影建造 2.0 全页** + **自动交易全页** + **仓库扫描（总览/搜索/详情/扫描控制/对比）** + **功能中心**。详见 `_work/android_app_discussion_2026-12-21/26~29` 号报告。
> **v0.6.0（2026-12-24，第六版）**：**统一任务中心（`TaskCenterScreen.kt` 接管底部「任务」Tab）** + **跨 6 类任务主页 Hero 卡选取** + **`GET /api/app/tasks/overview` 与 `all_tasks` 分片刷新** + **本地时区修复（`parseServerTimeToLocal`）** + **生命周期门控与防闪白优化**。详见 `../docs/dev/2026-12-24-安卓APP第六版-说明.md`。

## 版本与产物

| 项 | 值 |
|---|---|
| 包名 | `com.vmtools.app` |
| versionName / versionCode | `0.6.0` / `9` |
| 应用名 | `VMTools` |
| minSdk / targetSdk / compileSdk | 26 / 34 / 34 |
| 签名 | Android debug 签名（证书 SHA-256 `c76a7233…13f3`，与 v0.5.0 一致，可覆盖安装） |
| APK | `/workspace/VMTools-Web/_work/android_app_discussion_2026-12-21/样品/VMTools-Android-0.6.0.apk`（10,256,406 B） |
| APK SHA-256 | `e66db1f8b087fa5b2e3e8f88b490217b6f1b0c69abba06f139da893d66944097` |
| 构建产物 | `android/app/build/outputs/apk/debug/app-debug.apk` |

## 怎么编译

```bash
cd /workspace/vmtools-app-preview/android
JAVA_HOME=/opt/jdk ANDROID_HOME=/opt/android-sdk /opt/gradle-8.2/bin/gradle --no-daemon assembleDebug
# → app/build/outputs/apk/debug/app-debug.apk
# BUILD SUCCESSFUL
```

工具链：AGP 8.1.4、Kotlin 1.9.22、Compose BOM 2024.02.00（Compose Compiler 1.5.8）、Java 17。
依赖：Jetpack Compose（ui/foundation/material3）、activity-compose、core-ktx、lifecycle-runtime-ktx；
网络只用 `HttpURLConnection` + `org.json`，没有引入第三方网络库。

验证（本机）：

```text
$ aapt dump badging app/build/outputs/apk/debug/app-debug.apk | head -1
package: name='com.vmtools.app' versionCode='6' versionName='0.3.0' ...
application-label:'VMTools'
sdkVersion:'26'  targetSdkVersion:'34'
uses-permission: name='android.permission.INTERNET'
$ apksigner verify --verbose app-debug.apk
Verifies; Verified using v2 scheme (APK Signature Scheme v2): true
```

## 已实现（v0.1.2 基础 + v0.2.0 见上 + v0.3.0 Bot 管理全量移植）

| 页面 | 数据源 | 能力 |
|---|---|---|
| **管理 · 列表（v0.3.0）** | `/api/app/mf-bots` · `/api/app/mcc-instances` | 排序（按名称/运行优先）、一键停止、强制终止所有、＋新建实例 9 字段、卡片 启动/停止/详情/删除/自动重连 Switch、「运行中 X / 共 Y」 |
| **管理 · 详情 7 tab（v0.3.0）** | `/api/mcc/instances/*` · `/api/mcc-bots/*` · `/api/plugins/*` | 终端（黑底/可拖动/1.5s 轮询/可发送/§+ANSI 着色）· 账号 · 文件 · 背包（46 槽 + 移动控制 + 容器）· 攻击 · 功能（永昼）· 插件；顶部 PID/PORT/坐标/延迟 + 3D 预览 WebView |
| **登录页** | `POST /api/auth/login`（`{game_id,password}`）| 服务器地址默认 `https://www.venusyu045.cn`、可改并保存到 SharedPreferences；role 必须 `admin`/`site_admin`，否则提示无权限；token 存 SharedPreferences 私有文件；任何接口 401 → 清 token 回登录页并提示「登录已过期」；密码可显示/隐藏 |
| **主页** | `GET /api/app/home/summary` | 三格统计（在线 Bot / 在线玩家 / 仓库）、当前任务 hero 卡（百分比、placed/total、rate、ETA、进度条、点击进详情）、快捷入口（MF/MCC 管理、调度中心、地图画建造）、最近活动；刷新按钮 |
| **管理（MF Bot 管理）** | `GET /api/app/mf-bots`；MCC 管理 tab → `GET /api/app/mcc-instances`（同结构） | 概览计数、搜索（Bot/服务器/任务）、全部/在线/离线/异常 筛选；Bot 卡：状态、当前任务+进度、背包 used/total、生命、饱食、位置、延迟；「查看任务 →」跳地图画详情 |
| **任务（地图画建造）** | `GET /api/app/map-art/tasks` → `/tasks/{id}/summary` + `/tasks/{id}/preview` | 任务列表选任务；2D 本地 Canvas 自绘预览（`palette` + `runs`，绿色扫描带框、橙色 Bot 点，不请求旧的 blocks 大 JSON）；进度卡（percent / placed / total / verified / rate / ETA / 扫描带 / Bot 数）；**暂停 / 继续 / 停止** 调 `POST /api/build/map-art/tasks/{id}/control` 后刷新；材料、建造 Bot、扫描带；每 5 秒自动刷新 summary |
| **我的** | `GET /api/auth/me` | 用户信息（显示名、Game ID、角色、状态、最近上线）、服务器地址、应用版本、退出登录（清 token 回登录页） |

- **底部导航重做（修「主页图标歪」）**：4 Tab 主页 / 任务 / 管理 / 我的；图标全部改为 **24×24dp vector drawable**（`res/drawable/ic_nav_home|tasks|manage|profile.xml`），放在 44×28dp 图标容器里用 `Box(contentAlignment=Center)` 居中；每个 tab 触控区 = 1/4 宽 × 64dp 高（≥44dp）。不再使用 emoji/字符字形（旧版 `⌂▤◉◐` 已删）。
- **失败态不崩**：所有请求 8 秒超时（连接/读取各 8s）；加载中、加载失败（错误信息 + 重试按钮）、空数据、筛选无结果均有独立状态；解析缺字段宽容；401 统一回登录页。
- 全部界面为中文；配色 / 圆角语言沿用网站的亮色 token（`#ECE9E0` / `#D97757` 等）。

## 工程结构

```
android/
├── build.gradle                     # AGP 8.1.4 + Kotlin 1.9.22 插件
├── settings.gradle / gradle.properties
├── README.md
└── app/
    ├── build.gradle                 # Compose BOM 2024.02.00、versionName 0.1.1、versionCode 3
    └── src/main/
        ├── AndroidManifest.xml      # INTERNET 权限；单 Activity 竖屏
        ├── java/com/vmtools/app/
        │   ├── MainActivity.kt
        │   ├── data/ApiClient.kt    # HttpURLConnection + org.json，8s 超时
        │   ├── data/Models.kt       # 接口数据模型与解析
        │   ├── data/SessionStore.kt # SharedPreferences（token/baseUrl）
        │   └── ui/                  # AppRoot / LoginScreen / MainScreen / HomeScreen /
        │                            # MfBotScreen / MapArtScreen / ProfileScreen / Components / Format / theme
        └── res/drawable/ic_nav_*.xml 等矢量图标
```

## 已知限制（v0.1.2）

- **无模拟器/真机**：只验证了 Gradle 编译（BUILD SUCCESSFUL）、aapt 包信息、apksigner v2 签名；**没有实际启动过 UI**（无 Android 模拟器）。布局、Canvas 预览的实际观感需真机复核。
- `docs/screenshots/` 下的截图仍是 12-21 初版样品的旧图（仅存档，不代表 v0.1.0 界面）；本机无模拟器未生成新截图。
- 未写自动化测试（本次只有构建/打包静态验证）。
- 地图画控制只做 **暂停 / 继续 / 停止** 三个按钮（按方案 §2）；没有「开始」、没有 3D 渲染、没有其它 29 个管理页（第二期）。
- 2D 预览是后端降采样后的最多 256 格网格（`scale = ceil(max(size)/256)`）的本地 Canvas 绘制：不是 1:1 方块视图，不支持缩放/平移。
- 允许 http 明文（`usesCleartextTraffic=true`），给自定义的局域网服务器地址用；默认地址是 https。
- 默认服务器上的 `/api/app/*` 本轮按方案「生产后端不部署」只在分支里：部署前调用会 404（会按「加载失败 + 重试」显示，不崩）。
- token 为 SharedPreferences 私有文件明文保存（方案约定，未做加密）。

### QA 复核 P1 处理（2026-12-22 返修）

- 已修：**P1-1** runs 宽度按 x1 闭区间 `(x1 - x0 + 1) * cw`；**P1-2** 扫描带绿框 left/top 减 `summary.originX/originZ`；**P1-5** `MapArtBot.x/y/z` 改可空（`numOrNull`），无坐标的 bot 不画点。
- 未改（文档注明）：**P1-3** 无下拉刷新（仅右上角刷新按钮 / 错误重试）；**P1-4** 后端 `latency_ms` 无数据源恒 null（Android 已容错，不显示延迟）；**P1-6** 后端 preview 缓存签名（属后端范围）。
