# VMTools-Web

面向 **Minecraft Bot 远程管理**与 **VMTools 客户端模组生态**的一体化平台：集成 **MCC / Mineflayer（MC 26.3 原生）/ Rust AFK Swarm** 三引擎守护、自动化物流与建造、地图画打印、综合物资中心、仓库扫描与动态同步、**VMFashion 时装云端衣柜**、**VMPing 标点中继**、**容器调试标记同步**、**合作房间与标记区**、社区 Mod 下载/公告，以及配套 **Android 客户端（v0.10.6）**。

> 仓库：[GitHub `venuyu045/VMTools-Web`](https://github.com/venuyu045/VMTools-Web) ｜ 镜像：[Gitee `de-spider/vmtools-next`](https://gitee.com/de-spider/vmtools-next)
> 配套模组：[VMTools-mod](https://github.com/venuyu045/VMTools-mod) ｜ 更新发布：[Releases](https://github.com/venuyu045/VMTools-Web/releases)

> [!WARNING]
> **公开仓库安全提示**：不要在文档、Issue 或代码中提交任何真实口令、Token、密钥或私钥。本平台自 2026-12-31 安全审查起默认使用 `VMT_ENV=prod`（关闭 debug 与 `/docs`），本地开发请显式设置 `VMT_ENV=dev`。

---

## ✨ 核心功能

### Bot 三引擎远程管理
- **MCC 引擎**：MCP 协议接入，支持多实例独立目录/端口/日志、Web 终端（`xterm.js` + PTY）、在线文件管理与账号配置。
- **Mineflayer 引擎（MC 26.3 原生）**：基于 Mineflayer `4.39.1` 与自研 `mineflayer-bots/mc-data-26.3`（协议 `777`），原生直连 MC 26.3，配备 `baritone-path` 寻路与 UTF-8 聊天兼容。
- **Rust AFK Swarm 引擎**：`rust-afk-swarm/` 单进程多 Bot 低内存守护进程，支持 MC 26.3 协议、NBT、寻路、自动进食、物理模拟、船只识别与上下船控制、自动追随玩家（含队形实时切换、坐头上与视野外 `/tpask` 传送）及村民交易。

### 自动化建造、地图画与物流
- **地图画多 Bot 协作与打印引擎**：支持 Litematica 投影解析、流式目标懒加载、`strip_sweep` 条带扫掠、分区批量补货、多 Bot 协同、减员容错与断点续建。
- **投影建造 2.0**：自动分层建造、缺失方块校验补放、轻松放置协议 V3 发包接线。
- **自动化物流与调度中心**：仓库扫描（含潜影盒递归与 Servux 并发 worker 池）、实时进度/速度/ETA/快照对比、统一 Bot 占用与全类型调度队列、服务器维护三态探活与断点续建。
- **综合物资中心与自动交易**：生产/物流/仓库台账闭环与村民自动交易配置/状态监控（部分机器控制接口仍为 dry-run）。

### VMTools 客户端生态后端
- **时装系统（VMFashion）**：云端衣柜、穿戴同步、时装包下发与按账号严格隔离。
- **标点中继（VMPing）**：房间级标点与表情实时 HTTP 中继（服务端零安装模组配合）。
- **容器调试标记多端同步**：`/api/ping/rooms/{roomId}/container-debug` 持久化选区（`scopeMode / Pos1 / Pos2`）与容器完成进度，增量操作避免多人互相覆盖。
- **合作房间与标记区**：支持创建/密码加入合作房间、共享标记区与网站 JWT 双通道鉴权。
- **仓库物品公开搜索与动态增量同步**：支持客户端搜索仓库箱子坐标及开箱关闭自动增量上报。
- **Mod 设置白名单同步 & 社区模块**：多设备安全白名单配置同步、芒果方块链接导航、Mod 安装包限流下载与置顶更新公告。
- **冰船竞速、BlueMap 监控与组织官网**：冰船竞速模块、玩家/Bot 上下线检测、QQ 通知、内置「理想乡」组织官网与管理后台。

### VMTools Android 客户端（v0.10.6）
- 基于 **Kotlin + Jetpack Compose**（`minSdk 26` / `targetSdk 34` / `com.vmtools.app`），通过 `/api/app/*` BFF 与服务端交互。
- 涵盖：主页总览、统一任务中心与调度中心、地图画 2D 预览与全状态控制、投影建造 2.0、村民自动交易、仓库扫描与 CRUD、Bot 管理（含终端/文件/背包/3D 预览）、系统监控、APP 自更新框架。
- **v0.10.2 ~ v0.10.6 新增**：Rust 全功能控制面板、**自动追随玩家**（独立追随页面、追随历史、实时切换队形、坐到头上、视野外 `/tpask` 传送）、**船只识别与上下船控制**、自动进食与物理联动控制。
- 详见 [`android/README.md`](android/README.md)。

> [!IMPORTANT]
> 当前发布的 Android 安装包（`VMTools-Android-0.10.6.apk`）为 **debug 签名构建**（与历史版本签名一致，可直接覆盖安装），请仅用于个人/测试环境分发。

---

## 🧰 技术栈

| 层级 | 技术选型 |
| :--- | :--- |
| **后端** | Python 3.11+ · FastAPI · SQLAlchemy · SQLite（可换 PostgreSQL）· Alembic |
| **实时通信** | `python-socketio` (WebSocket) |
| **前端** | Vue 3 · TypeScript · Vite · Element Plus · `@xterm/xterm` |
| **Node Bot 引擎** | Node.js · Mineflayer `4.39.1` · 自研 `mc-data-26.3` · 自研 `baritone-path` |
| **Rust AFK 引擎** | `rust-afk-swarm`（Rust / `x86_64-unknown-linux-gnu` 交叉编译） |
| **Android APP** | Kotlin `1.9.22` · Jetpack Compose BOM `2024.02.00` · AGP `8.1.4` · Gradle `8.2` · JDK 17 |

---

## 🚀 快速开始

### Docker（仅本地体验 / MCC 引擎）

> 当前根 `Dockerfile` 仅包含 Python 后端与前端静态产物，**未打包 Node.js、`mineflayer-bots/` 与 `rust-afk-swarm`**；如需 Mineflayer 或 Rust AFK 引擎，请在宿主机按 `docs/server-ops-guide.md` 部署。

```bash
git clone https://github.com/venuyu045/VMTools-Web.git
# 或 Gitee 镜像：git clone https://gitee.com/de-spider/vmtools-next.git
cd VMTools-Web

cp .env.example .env
# 编辑 .env（至少修改 VMT_SECRET_KEY，生产使用 Nginx 反代）
chmod +x start.sh
./start.sh
```

常用环境变量（嵌套配置项统一使用双下划线 `VMT_<SECTION>__<KEY>`）：

| 变量 | 说明 | 默认值 |
| :--- | :--- | :--- |
| `VMT_ENV` | 运行环境（开发调试请显式设为 `dev`） | `prod` |
| `VMT_SECRET_KEY` | **必须修改**，JWT 签名密钥（≥32 位随机串） | - |
| `VMT_PORT` | Web 服务监听端口 | `8080` |
| `SITE_ADMIN_GAME_ID` | 初始管理员游戏 ID | `admin` |
| `SITE_ADMIN_PASSWORD` | 初始管理员密码（留空则自动生成并打印一次） | - |
| `VMT_FASHION__YGGDRASIL_BASES` | 皮肤站 Yggdrasil 白名单（逗号分隔） | `https://littleskin.cn/api/yggdrasil` |
| `VMT_FASHION__ASSET_DIR` | 时装资产存储目录 | `data/fashion-assets` |

---

## 📁 项目结构

```text
VMTools-Web/
├── backend/              # Python FastAPI 后端（API / 核心引擎 / 适配器 / 模型 / 测试）
├── frontend/             # Vue 3 + TypeScript 前端（构建输出到 backend/static/）
├── mineflayer-bots/      # Node.js Mineflayer 4.39.1 引擎（含 mc-data-26.3 / printer / iceboat）
├── rust-afk-swarm/       # Rust 多 Bot 低内存挂机守护进程（含跟随 / 船只 / 自动进食 / 物理）
├── android/              # VMTools Android 客户端（Kotlin + Jetpack Compose，v0.10.6）
├── mcc-runtime-patch/    # MCC 运行时补丁
├── scripts/              # 辅助脚本与检查工具
├── docs/                 # 文档总索引（docs/README.md）、运维指南与开发报告
├── docker-compose.yml    # Docker 编排
└── start.sh              # 一键启动脚本
```

---

## 🛠️ 本地开发与测试

```bash
# 后端
cd backend
pip install -e ".[dev]"
VMT_ENV=dev python -m vmtools_next.main
pytest tests/ -q

# 前端
cd frontend
npm install
npm run dev
npm run build

# Node Bot 测试
cd mineflayer-bots
npm test

# Rust AFK 守护进程
cd rust-afk-swarm
cargo check

# Android 客户端（详见 android/README.md）
cd android
./gradlew --no-daemon assembleDebug
```

---

## 📚 相关文档

- [文档总索引](docs/README.md)
- [服务器运维指南（systemd + 文件同步）](docs/server-ops-guide.md)
- [MCC 部署指南](docs/mcc-deployment-guide.md)
- [Android 客户端说明（v0.10.6）](android/README.md)
- [时装 API](docs/fashion-api.md) ｜ [标点 API](docs/ping-api.md)

## 许可证

本项目遵循 **MIT** 许可证开源，详见 [LICENSE](LICENSE)。
