# VMTools 安卓 APP（Kotlin + Jetpack Compose）· 当前 v0.10.3

> **2026-12-31 整理**：本 README 原先停留在 v0.6.0（2026-12-24），已更新到 **v0.10.3**（versionCode 18，2026-12-31 本机编译；v0.10.2 为 Rust 全功能面板新增「自动追随玩家（坐到头上）」，v0.10.3 增补「视野外 /tpask 传送」开关）。分支 `vmtools-app-preview-20261221` 已于 2026-12-27 合并入 `master`，后续代码均在 `master`。
> 历史版本说明（v0.1.0 ~ v0.6.0）见 `docs/dev/2026-12-2*-安卓APP*-说明.md`；v0.7.0 起的运维/编译/部署记录见上级文档仓库 `docs/运维记录/`（2026-12-25 ~ 12-31）；2026-12-31 全项目审查的 Android 专项发现见上级文档仓库 `docs/审查报告/全项目审查-2026-12-31/reports/android-1.md ~ android-6.md`。

## 一、当前版本与产物（v0.10.3）

| 项 | 值 |
|---|---|
| 包名 | `com.vmtools.app` |
| versionName / versionCode | **`0.10.3`** / **`18`** |
| 应用名 | `VMTools` |
| minSdk / targetSdk / compileSdk | 26 / 34 / 34 |
| 架构/工具链 | Kotlin 1.9.22 · Jetpack Compose BOM 2024.02.00（Compose Compiler 1.5.8）· AGP 8.1.4 · Gradle 8.2 · JDK 17 |
| 签名 | **Android debug 签名**（APK Signature Scheme v2 校验通过；**无 release 签名配置、仍 debuggable**，属 2026-12-31 审查 5.2 待决策项） |
| 已编译 APK | `android/app/build/outputs/apk/debug/app-debug.apk`（2026-12-31 本地构建，`11,268,196 B`） |
| 归档副本 | 工作区 `_work/android_app_discussion_2026-12-21/样品/VMTools-Android-0.10.3.apk`；分发副本 `/sdcard/Download/DSH-Go/VMTools-Android-0.10.3.apk`（APK 按 `.gitignore` 不入库） |
| APK SHA-256 | `d92859f706768fa879bf8b424b1b52012e6ba40a37571ccbfcbf95b83586d5ba` |
| 包信息校验 | `aapt2 dump badging`：`package: name='com.vmtools.app' versionCode='18' versionName='0.10.3'`，minSdk 26 / targetSdk 34（debug 签名，与 v0.10.1 相同 debug keystore 可直接覆盖安装） |

## 二、怎么编译

### 1. 普通 x86_64 构建机 / Android Studio

```bash
cd vmtools-next/android
JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64 ANDROID_HOME=/opt/android-sdk \
  ./gradlew --no-daemon assembleDebug
# 或使用已装 Gradle 8.2：
# JAVA_HOME=... ANDROID_HOME=/opt/android-sdk /opt/gradle-8.2/bin/gradle --no-daemon assembleDebug
```

### 2. 本机 aarch64（DSH 手机 Ubuntu，2026-12-31 实测可用）

本机 `/opt/android-sdk/build-tools/{34.0.0,33.0.1}/aapt2` 是 x86_64 ELF，直接执行会报 `Syntax error: word unexpected`。用 `qemu-x86_64` 包装成必须以 `aapt2` 结尾的脚本后，通过 Gradle 属性覆盖：

```bash
# 一次性准备（已在本机安装，换机才需要）
apt-get install -y qemu-user gcc-x86-64-linux-gnu libc6-amd64-cross \
  libc6-dev-amd64-cross libstdc++6-amd64-cross
mkdir -p /opt/android-sdk/qemu
cat > /opt/android-sdk/qemu/aapt2 <<'EOF'
#!/bin/sh
exec /usr/bin/qemu-x86_64 -L /usr/x86_64-linux-gnu /opt/android-sdk/build-tools/34.0.0/aapt2 "$@"
EOF
chmod 755 /opt/android-sdk/qemu/aapt2

# 编译（无需改 local.properties）
cd /root/workspace/vmtools/vmtools-next/android
JAVA_HOME=/usr/lib/jvm/java-17-openjdk-arm64 ANDROID_HOME=/opt/android-sdk \
  /opt/gradle-8.2/bin/gradle --no-daemon \
  -Pandroid.aapt2FromMavenOverride=/opt/android-sdk/qemu/aapt2 assembleDebug
# 2026-12-31 实测：BUILD SUCCESSFUL in 6m 37s（首次全量 Kotlin 编译）
```

产物在 `app/build/outputs/apk/debug/app-debug.apk`；完整记录见上级文档仓库 `docs/运维记录/本地工具链与APK-Rust重建部署-2026-12-31.md`。

## 三、当前功能面（v0.10.3）

- **数据层/BFF**：复用后端 `/api/app/*`（`app.py` 及 `app_update.py`）；`GET /api/app/revision` 1.5s 版本号驱动增量刷新（401 退避）；`AppCache` 本地缓存秒开 + 后台更新；`ContentRevision` 分片。
- **登录 / 我的**：服务器地址默认 `https://www.venusyu045.cn` 可改；`POST /api/auth/login`（`game_id` + `password`，`role` 需 admin/site_admin）；token 存 SharedPreferences 私有文件；401 统一回登录页并清 token；退出登录。
- **主页**：在线 Bot / 在线玩家 / 仓库统计；跨任务类型 Hero 卡（地图画/投影/打印/自动交易/仓库扫描等）；快捷入口；最近活动；缓存于时间提示。
- **任务中心（底部「任务」Tab，v0.6.0 起）**：`总览 | 任务管理 | 调度中心` 三段切换；跨类型任务列表、状态、进度、控制入口；调度队列/可编辑定时任务；低频项默认折叠。
- **地图画建造**：任务列表、2D 本地 Canvas 预览（降采样 palette+runs，双指缩放 1–8x / 拖动 / 双击复位 / ± / 重置；扫描带与 Bot 位置叠加层开关）；全状态机控制（开始/暂停/停止/继续/重新开始，操作后刷新）；6 项统计；材料与色块；Bot 增删；实时日志；Bot 背包；补货配置（指令/潜影盒/食物/睡眠/模板）+ 编辑任务/删除。
- **投影建造 2.0**：投影文件选择/上传 → 元数据 → 新建任务；任务列表/详情/控制；保留网页端能力对齐。
- **自动交易（村民交易）**：全局/每 Bot 开关 + 12 字段配置 + 状态表轮询。
- **仓库扫描**：总览/搜索/详情/扫描控制（`POST /api/app/warehouses/{id}/scan-control`）/与上次对比；实时进度、速度（`XX.X 箱/秒`）、ETA、并发；仓库分组与 StorageZone CRUD。
- **Bot 管理**：MF/MCC 列表全量（排序/一键停止/强制终止/新建 9 字段/删除/自动重连）；详情 7 tab（终端/账号/文件/背包/攻击/功能/插件）+ 终端（黑底、可拖动、增量轮询、可发送、ANSI 着色、命令历史、导出日志）+ 3D 预览 WebView + 移动控制/容器；BotStatus 两页（MCC/MF 状态）；皮肤站头像（本地持久化缓存，ETag/304）。
- **Rust 全功能面板 · 自动追随玩家（v0.10.2，v0.10.3 增补 /tpask）**：在 Rust Bot 详情「Rust 全功能控制面板」中新增「自动追随玩家（坐到头上）」卡片——输入/点选在线玩家、设置交互距离（默认 2 格）、**视野外使用 /tpask 传送开关**、开始/停止/刷新状态，显示状态、目标距离、坐标来源、右键/上车/掉落/tpask 计数与错误提示；对应后端 `follow_player_start/stop/status/update` RPC。
- **系统监控（v0.9.0）**：CPU/内存/磁盘/网络卡片、进程资源列表、告警规则/事件、前台 3s 轮询。
- **APP 自更新框架（v0.9.0）**：`GET /api/app/update/check` + `AppUpdater.kt` 下载/校验 SHA-256/FileProvider 安装（`REQUEST_INSTALL_PACKAGES`）；实际发布元数据配置在服务端。
- **Rust AFK / 功能中心**：Rust Bot 列表/控制与网站/后端接入（v0.10.1）、系统监控、仓库管理等入口。

> 2026-12-31 全项目审查对 Android 模块共提出约 120 条发现（6 个分组报告）；已修部分在提交 `57cf928c`→`fe882beb` 中，未修高危含 Android debug 包（5.2）与 Rust/账号相关问题。详见上级文档仓库审查报告。

## 四、版本历史（摘要）

| 版本 | 日期 | 关键内容 |
|---|---|---|
| 初版样品 | 2026-12-21 | Java 原生 View 静态三屏样品（`a020e73`） |
| v0.1.0 | 2026-12-22 | Kotlin + Compose 单 Activity 三屏真数据 + `/api/app/*` BFF 6 路径；底部 vector 图标 |
| v0.1.1 | 2026-12-22 | 登录后闪退修复（Compose BOM 2024.01.00 → 2024.02.00） |
| v0.1.2 | 2026-12-22 | 三页面加载失败：部署 `/api/app/*` + summary 30s TTL 缓存 + 读取超时 8→30s |
| v0.2.0 | 2026-12-22 | 主页三格等高、AppCache、预览缩放拖动+彩色、材料色块、地图画全状态控制、Bot 详情页、皮肤站头像（修头像踢线） |
| v0.3.0 | 2026-12-22 | **Bot 管理全量移植**：列表全量 + 详情 7 tab + 实时终端 + 3D 预览 + 移动控制/容器 |
| v0.4.0 | 2026-12-23 | BotStatus 两页 + `/api/app/revision` 1.5s 刷新 + 投影上传建任务 + 地图画启停性能 |
| v0.5.0 | 2026-12-23 | Gitee UI 大重构接入 + 补货配置 + 投影建造 2.0 + 自动交易 + 仓库扫描 + 功能中心 |
| v0.6.0 | 2026-12-24 | 统一任务中心、跨类型主页任务选取、分片刷新与本地时区修复 |
| v0.7.0 | 2026-12-25 | 全量审查修复 30+ 项 P0/P1（含路径遍历、上传 OOM、yaw 弧度、NaN 进度崩溃、422 解析、`encPath` 等） |
| v0.7.1 | 2026-12-26 | 四项问题修复（MCC `.ini`/TOML 配置 500、`%` 插值等） |
| v0.8.0 | 2026-12-26 | 头像本地持久化缓存（ETag/304）、仓库扫描实时进度/速度/ETA、任务管理与调度中心全功能移植 |
| v0.9.0 | 2026-12-29 | 系统监控页、仓库/分组/StorageZone CRUD、APP 自更新框架（接入说明见 `docs/APP_V090_INTEGRATION.md`） |
| **v0.10.1** | **2026-12-31** | 接入 Rust AFK 引擎与低内存挂机档位、聊天 UTF-8 兼容、网站/后端适配；2026-12-31 本地编译 APK |

## 五、已知限制与待决策（2026-12-31）

1. **仍为 debug 构建**：无 release 签名配置、`debuggable` 未关（2026-12-31 审查 5.2 严重/高危待决策）；对外分发前需 release keystore/签名/去 debuggable 方案。
2. **明文 HTTP/Token 存储**：允许自定义 http 局域网地址；token 存 SharedPreferences 私有文件，未做加密/证书固定（审查 android 组有中危项，待产品/安全决策）。
3. **无真机/模拟器自动化测试**：当前以编译、`aapt`/`apksigner` 静态校验与真机人工验证为主；前端/Android 无 CI 自动化（主报告 §六）。
4. **机器控制类接口**：物资中心/部分机器控制后端仍为 dry-run 半桩；App 侧按接口状态如实展示。
5. 更早版本遗留（v0.1.x 的「无 3D 渲染/无其它 29 页」等）多数已在 v0.3~v0.9 落地；仍缺的细节见各版遗留文档与 2026-12-31 审查报告。

## 六、工程结构（当前）

```
android/
├── build.gradle / settings.gradle / gradle.properties
├── README.md
├── docs/screenshots/                 # 历史截图（v0.1.0 样品，仅存档）
└── app/
    ├── build.gradle                  # compileSdk 34 / minSdk 26 / targetSdk 34 / versionCode 16 / versionName 0.10.1
    └── src/main/
        ├── AndroidManifest.xml       # INTERNET、REQUEST_INSTALL_PACKAGES、FileProvider 等
        ├── res/xml/file_paths.xml    # cache-path updates
        └── java/com/vmtools/app/
            ├── MainActivity.kt
            ├── data/                 # ApiClient / Models / SessionStore / AppCache / BotAvatarCache /
            │                         # ProjectionUpload / BotManageApi / MonitorApi / WarehouseApi / AppUpdater 等
            └── ui/                   # MainScreen / 各 Screen / 组件 / 主题；screens/ 下 TaskCenter、Monitor 等
```

## 七、相关文档

- 本仓库总索引：`../docs/README.md`；安卓开发说明：`../docs/dev/2026-12-21~24 安卓APP*-说明.md`
- 上级文档仓库运维记录：`docs/运维记录/`（v0.7.0、v0.7.1、v0.8.0、ACE v0.9.0、工具链与 v0.10.1 本地编译）
- 2026-12-31 全项目审查：`docs/审查报告/全项目审查-2026-12-31/reports/android-1.md` ~ `android-6.md`
- 历史接入说明：`../docs/APP_V090_INTEGRATION.md`
