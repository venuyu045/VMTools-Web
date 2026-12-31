# VMTools 安卓 APP v0.9.0 接入说明

> **归档说明（2026-12-31）**：v0.9.0 已合并入 `master`；`app_update_router` 已注册在 `backend/src/vmtools_next/main.py`（import 第 53 行、`include_router` 第 682 行），当前客户端版本为 **v0.10.1**。本文保留为 v0.9.0 接入历史说明，原文“需要补 2 行”已过时。

> 分支 `feat/ace-e-android-v090`（基于 `feat/night-goal-20261228` 8d7d61ec）。
> 本版 `versionCode 12 → 13`，`versionName 0.8.0 → 0.9.0`。
> 本文只说明**没有改 `main.py`** 时需要补的 2 行，以及新路由/新接口的契约。

## 0. 本版新增 / 改动文件

| 文件 | 说明 |
|---|---|
| `android/app/src/main/java/com/vmtools/app/ui/screens/MonitorScreen.kt` | **新增** 系统监控页：CPU/内存/磁盘/网络卡片、进程资源列表、告警规则/事件列表、手动刷新 + 前台 3s 轮询（`rememberAppForeground` 自动暂停） |
| `android/app/src/main/java/com/vmtools/app/data/MonitorApi.kt` | **新增** `/api/monitor/*` 的 Android 数据层（严格按 `monitor.py` 字段） |
| `android/app/src/main/java/com/vmtools/app/data/AppApi.kt` | **新增** AppApi 门面（转调 `MonitorApi`；仓库此前没有 AppApi.kt，补这层便于按任务口径统一入口） |
| `android/app/src/main/java/com/vmtools/app/ui/WarehouseAdminUi.kt` | **新增** 仓库新建/编辑/删除弹窗、仓库分组管理弹窗、StorageZone 三维范围新建/编辑/删除 |
| `android/app/src/main/java/com/vmtools/app/data/WarehouseApi.kt` | **改** 追加 `WarehouseGroup` / `WarehouseZone` / CRUD 方法（复用既有 `WarehouseApi` 对象） |
| `android/app/src/main/java/com/vmtools/app/ui/WarehouseScreen.kt` | **改** 接上新建仓库/分组管理/编辑删除/StorageZone 区块 |
| `android/app/src/main/java/com/vmtools/app/data/AppUpdater.kt` | **新增** APP 自更新：检查更新 / HttpURLConnection 下载到 `cacheDir/updates` / SHA-256 / FileProvider 安装 |
| `android/app/src/main/java/com/vmtools/app/ui/AppUpdateEntry.kt` | **新增**「我的」→「关于应用」里的「检查更新」入口与弹窗 |
| `android/app/src/main/java/com/vmtools/app/ui/FeatureHubScreen.kt` / `MainScreen.kt` | **改**「功能中心 → 服务器与运维 → 系统监控」入口 + `overlay == "monitor"` 路由 |
| `android/app/src/main/AndroidManifest.xml` | **改** `REQUEST_INSTALL_PACKAGES`、`FileProvider`、`<queries>` |
| `android/app/src/main/res/xml/file_paths.xml` | **新增** `<cache-path name="updates" path="updates/" />` |
| `android/app/build.gradle` | **改** versionCode 13 / versionName 0.9.0 |
| `backend/src/vmtools_next/api/routers/app_update.py` | **新增** 只读 `GET /api/app/update/check` 路由 |
| `backend/tests/test_app_update.py` | **新增** 该路由的单测 |

> **没有改** `main.py` / `db.py` / `frontend/**` / `task_scheduler.py` / `material_center/**`（按任务文件边界）。
> 所以 `app_update.py` 需要统筹在合并时把下面 **2 行** 加进 `main.py`：

## 1. 在 `main.py` 注册 `app_update_router`（2 行）

`backend/src/vmtools_next/main.py` 顶部 import 区（与其它 `from vmtools_next.api.routers.xxx import router as ...` 并排）加第 1 行：

```python
from vmtools_next.api.routers.app_update import router as app_update_router
```

`create_app()` 的 `app.include_router(...)` 区（任意把 `app_router` 之后即可）加第 2 行：

```python
    app.include_router(app_update_router)
```

> 该路由不依赖数据库/配置开关：没有配置任何元数据时只返回 `has_update=false`，不会注册失败。
> 如不想全局挂载，也可以 `if` 包住，但推荐无条件挂载（只读、无副作用）。

## 2. `GET /api/app/update/check` 契约

Query（均可省略）：
- `current_version`（str，默认 `""`）如 `0.8.0`
- `current_version_code`（int，默认 `0`）如 `12`

200 响应（永远 200；异常也降级为「无更新」）：

```json
{
  "has_update": true,
  "latest_version": "0.9.0",
  "latest_version_code": 13,
  "download_url": "https://.../VMTools-Android-0.9.0.apk",
  "sha256": "…64位小写…",
  "release_notes": "系统监控 + 仓库 CRUD + 自更新",
  "force": false
}
```

元数据来源（优先环境变量，其次 `config.app_update.<attr>`，全空 → 无更新默认值）：

| 环境变量 | config 属性 | 说明 |
|---|---|---|
| `VMT_APP_UPDATE_LATEST_VERSION` | `latest_version` | 最新版本名（如 `0.9.0`） |
| `VMT_APP_UPDATE_LATEST_VERSION_CODE` | `latest_version_code` | 最新 versionCode（int，如 `13`） |
| `VMT_APP_UPDATE_DOWNLOAD_URL` | `download_url` | APK 完整 URL |
| `VMT_APP_UPDATE_SHA256` | `sha256` | APK sha256（可空；有则 App 必校验） |
| `VMT_APP_UPDATE_RELEASE_NOTES` | `release_notes` | 更新说明 |
| `VMT_APP_UPDATE_FORCE` | `force` | `1/true` 表示强制更新 |

服务端 `has_update = latest_version_code > current_version_code 或 版本号比较更新`；若未配置 `latest_version/latest_version_code`
直接返回 `{"has_update": false}`。**Android 端 `AppUpdater.parseAppUpdateInfo` 对 `has_update` 缺失会按版本号自算，字段全缺也不崩**。

## 3. Android 自更新流程（AppUpdater.kt）

```
「我的」→「关于应用」→ AppUpdateEntry「检查更新」
   → AppUpdater.checkUpdate()  GET /api/app/update/check?current_version=…&current_version_code=…
   → AlertDialog: 发现新版本 vX（release_notes）→「下载并安装」
   → AppUpdater.downloadApk()  HttpURLConnection
        → cacheDir/updates/vmtools-<version>.apk
        → 接口带 sha256 时流式 MessageDigest SHA-256 校验（不一致删除并提示）
   → AppUpdater.installApk()
        → Android 8+: 若未授予「安装未知应用」→ 打开 ACTION_MANAGE_UNKNOWN_APP_SOURCES 引导（只在点安装时）
        → FileProvider.getUriForFile(context, "${'{'}packageName{'}'}.fileprovider", apk)
        → Intent ACTION_VIEW + application/vnd.android.package-archive + FLAG_GRANT_READ_URI_PERMISSION
```

Manifest（已改）关键片段：

```xml
<uses-permission android:name="android.permission.REQUEST_INSTALL_PACKAGES" />
<provider
    android:name="androidx.core.content.FileProvider"
    android:authorities="${applicationId}.fileprovider"
    android:exported="false"
    android:grantUriPermissions="true">
    <meta-data android:name="android.support.FILE_PROVIDER_PATHS"
               android:resource="@xml/file_paths" />
</provider>
```

`res/xml/file_paths.xml`：

```xml
<paths xmlns:android="http://schemas.android.com/apk/res/android">
    <cache-path name="updates" path="updates/" />
</paths>
```

## 4. 系统监控页 → 真实 `/api/monitor/*` 端点/字段

`backend/src/vmtools_next/api/routers/monitor.py`（全部 `require_admin`，普通用户会显示 403 文案）：

| 方法 | 路径 | 返回 | MonitorScreen 展示 |
|---|---|---|---|
| GET | `/api/monitor/metrics?count=120` | `list[MetricResponse]`（timestamp/cpu_percent/memory_percent/memory_used/memory_total/disk_percent/disk_used/disk_total/net_bytes_sent/net_bytes_recv/net_sent_rate/net_recv_rate） | CPU/内存/磁盘/网络 4 卡片 + 峰值统计 |
| GET | `/api/monitor/processes` | `list[{name,pid,cpu_percent,mem_mb,cmdline,role,instance_id,instance_name}]` | 进程资源列表（前 15 条，CPU/MB） |
| GET | `/api/monitor/alerts` | `list[{name,metric_name,operator,threshold,severity,enabled,sustain_seconds,clear_threshold,cooldown_seconds}]` | 告警规则列表（含持续/解除/冷却） |
| GET | `/api/monitor/alerts/events?count=100` | `list[{timestamp,name,severity,metric_name,value,operator,threshold,message}]` | 告警事件列表（时间倒序前 20） |
| GET | `/api/monitor/bots/summary` | `{total, online, offline}` | Bot 在线统计 |
| GET | `/api/monitor/health` | `{status, service}` | 已封装 `MonitorApi.health`（可选） |

`MonitorScreen` 入口：`FeatureHubScreen` 新参数 `onOpenMonitor` → 新增「服务器与运维 / 系统监控」卡片；
`MainScreen` 的 overlay 状态机增加 `"monitor" -> MonitorScreen(...)`。
轮询：`LaunchedEffect(autoPoll, foreground)` 每 3s `MonitorApi.snapshot(...)`；`rememberAppForeground()` 退后台时自动停止。

## 5. 仓库 CRUD + 分组 + StorageZone

`backend/src/vmtools_next/api/routers/warehouse.py` 真实接口（字段全为 snake_case，Android `WarehouseApi.kt` 已对齐）：

| 功能 | 方法/路径 | 关键字段 |
|---|---|---|
| 分组列表 | GET `/api/warehouses/groups` | `id/name/description/sort_order/warehouse_count` |
| 新建/改/删分组 | POST/PUT/DELETE `/api/warehouses/groups[/{group_id}]` | `{name, description, sort_order}` |
| 新建仓库 | POST `/api/warehouses` | `{name, teleport_cmd, logistics_enabled, group_id}` |
| 编辑仓库 | PUT `/api/warehouses/{warehouse_id}` | 同上（group_id 传 null → 归未分组） |
| 删除仓库 | DELETE `/api/warehouses/{warehouse_id}` | — |
| 区域列表 | GET `/api/warehouses/{warehouse_id}/zones` | `zone_id, warehouse_fk, name, range_min_x…range_max_z` |
| 新建区域 | POST `/api/warehouses/{warehouse_id}/zones` | 同 ZoneCreate：`name + range_min_x..range_max_z` |
| 改/删区域 | PUT/DELETE `/api/warehouses/{warehouse_id}/zones/{zone_id}` | — |

UI 接入：`WarehouseScreen.kt`
- 列表页「仓库总览」上方：`＋ 新建仓库` / `分组管理` 两个按钮。
- 每个仓库详情页：`编辑仓库` / `删除仓库` 按钮 + 在信息卡下插入 `WarehouseZonesSection(...)`（`StorageZone 三维范围` 卡片，带「＋ 新建区域」与每行编辑/删除）。
- 弹窗组件都在 `WarehouseAdminUi.kt`：`WarehouseEditorDialog`、`WarehouseGroupManagerDialog`、`WarehouseZoneEditDialog`、`WarehouseDeleteConfirmDialog`。

## 6. 版本号 & 验证

- `android/app/build.gradle`: `versionCode 12 -> 13`，`versionName "0.8.0" -> "0.9.0"`（已改）。
- 后端路由单测：`python -m pytest backend/tests/test_app_update.py -q`（或仓库既有 pytest 命令）。
- Android：**不要新增 Gradle 第三方依赖**（只用已有 cache 内的 Compose BOM 2024.02.00 / activity-compose / core-ktx / lifecycle）；
  `AppUpdater` 只用 `java.net.HttpURLConnection` + `androidx.core.content.FileProvider`（core-ktx 已带 core）。
- 静态核对：`MonitorApi` 全部 URL 逐字来自 `monitor.py`（`prefix=/api/monitor`）：
  `/api/monitor/metrics`、`/api/monitor/alerts`、`/api/monitor/alerts/events`、`/api/monitor/processes`、`/api/monitor/bots/summary`、`/api/monitor/health`；
  `WarehouseApi` 的 group 路由放 `/api/warehouses/groups`（必须靠 backend 里定义在 `/{warehouse_id}` 前的顺序，已按真实路径写死）。
