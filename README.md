# VMTools-Web

基于无头 **Minecraft Console Client (MCC)** 与 **Mineflayer** 双引擎的 Minecraft Bot 一站式远程管理平台。无需 SSH 登录服务器，在浏览器中即可完成多实例管理、Web 终端、自动化物流、多机器人协作建造等全部操作。

> 本平台是 VMTools v3 项目的服务端部分，运行在 Linux 服务器上（Ubuntu 20.04+ / Debian 11+）。
>
> 仓库：[GitHub `venuyu045/VMTools-Web`](https://github.com/venuyu045/VMTools-Web) ｜ 镜像：[Gitee `de-spider/vmtools-next`](https://gitee.com/de-spider/vmtools-next)
>
> **2026-12-31 文档同步**：当前 `master` 为 `97e6f2ff`（含 2026-12-31 全项目审查修复 `fe882beb`、`Cargo.lock`）；Android 客户端当前版本 **v0.10.1**（debug 签名）；项目级交接/运维记录/2026-12-31 全项目审查报告（886 项发现 / 修 158 / 15 条待决策）位于上级文档仓库（不随本仓库发布）；本仓库文档总索引见 [`docs/README.md`](docs/README.md)。
>
> ⚠️ **公开仓库提醒**：`docs/` 与历史报告中含内部主机、路径、任务 ID 等运维信息（2026-12-31 审查 docs-1 M-1）；对外公开/分发前请先脱敏或私有化，且**不要在文档/代码中新增口令、Token、密钥**。

## 主要特性

- **双引擎多实例管理**：MCC（MCP 协议）与 Mineflayer（WebSocket Bridge）两套 bot 引擎，独立目录/端口/日志，支持同时管理最多 20 个实例；Web 终端（xterm.js + PTY）、在线文件管理、账号配置。
- **自动化物流**：仓库扫描（含潜影盒递归、Servux 直读容器）、路径点、取放点与任务模板配置，Logistics Runner 自动化取放任务。
- **自动化建造**：Litematica 投影解析、材料清单计算、自动分层建造、缺失方块验证与补放。
- **地图画多 Bot 协作**：大型像素画列式/分区两种建造模式，多机器人排内并行、减员容错、断点续建、进度落盘。
- **地图画打印引擎**：litematica 投影 → 打印机逐块放置（选面 / 备料 / 放置 / 校验），支持 `strip_sweep` 条带扫掠、分区批量补货 / 逐色传送、多 bot 协同；47 万块地图画（流式 targets 按区懒加载）已真实跑通。
- **调度中心**：任务排队与派发、服务器维护三态（RUNNING / SUSPECTED / MAINTENANCE）+ 探活 + 断点续建 + 2D 进度预览。
- **MC 26.3 原生支持**：mineflayer **4.39.1** + 自研 `mineflayer-bots/mc-data-26.3`（协议 777，原生直连 26.3，不再经 Via；2026-12-10 起生产 8 台 MF 实例已切换）；`minecraft-data` 保持 3.119.0（上游无 26.3 数据）。
- **Rust AFK Swarm**：`rust-afk-swarm/` 单进程多 Bot 守护进程（MC 26.3 协议/NBT/寻路/打印机/村民交易/Servux·ESS 兼容），本地交叉编译 x86_64 后部署为 `/usr/local/bin/rust-afk-swarm`。
- **VMTools 安卓 APP**：`android/` Kotlin + Jetpack Compose 客户端（当前 **v0.10.1**，`/api/app/*` BFF）：地图画/投影建造/自动交易/仓库扫描/任务中心与调度中心/Bot 管理（终端·文件·背包·攻击·功能·插件）/系统监控/APP 自更新框架。
- **综合物资中心与仓库扫描**：生产中心/物流中心/现有仓库管理；仓库扫描 Servux 并发 worker 池（默认 16）、异步落库与节流、实时进度/速度/ETA、快照对比；制造与库存闭环（机器控制部分目前仍 dry-run）。
- **社区 / 合作房间 / 容器调试 / 冰船**：芒果方块链接导航与 Mod 下载/更新公告、合作房间生产设施协作、容器调试多端同步、冰船竞速计划等（2026-12-27 ~ 12-31 合入）。
- **战斗与挂机**：可配置攻击半径（最高 64 格）、守护/挂机模式、玩家预警与追踪。
- **任务中心**：定时任务调度、任务模板、批量执行。
- **BlueMap 监控**：轮询地图 API，精确检测机器人与玩家上下线状态。
- **即时通知**：实例上下线、崩溃、自动重连事件通过 QQ 机器人实时推送。
- **组织官网**：内置「理想乡」组织主页（介绍 / 成员 / 基地 / 相册），成员头像自动使用其 MC ID 的正版皮肤，自带管理后台。
- **时装系统（VMFashion）**：配套的纯客户端时装 mod 的云端衣柜与时装包级下发。
- **标点中继（VMPing）**：纯客户端标点 mod 的中继后端。
- **插件系统**：插件启停与在线配置管理。
- **安全**：JWT 认证、角色权限（site_admin / admin / user）、操作审计日志、登录限流。

## 技术栈

| 层级 | 技术选型 |
| :--- | :--- |
| **后端** | Python 3.11+ · FastAPI · SQLAlchemy · SQLite（生产可换 PostgreSQL） |
| **Bot 引擎（Node）** | Node.js（生产实跑 v18.19.1；上游 `engines>=22` 仅声明）· Mineflayer **4.39.1** · 自研 `mc-data-26.3` · 自研 `baritone-path` 寻路 |
| **Rust AFK 引擎** | `rust-afk-swarm`（Rust 1.101 / x86_64-unknown-linux-gnu 交叉编译，2026-12-31 部署） |
| **Android 客户端** | Kotlin 1.9.22 · Jetpack Compose（BOM 2024.02.00）· AGP 8.1.4 / Gradle 8.2 / JDK 17 · minSdk 26 / targetSdk 34 |
| **实时通信** | python-socketio (WebSocket) |
| **前端** | Vue 3 · TypeScript · Vite · Element Plus |
| **终端** | @xterm/xterm + PTY |
| **部署** | 生产：systemd（transient unit）+ 按文件同步（不 `git pull`）· Nginx；Docker Compose 仅用于本地/MCC（见下方限制） |

## 快速开始（Docker · 仅本地体验 / MCC 引擎）

> ⚠️ **Docker 限制（2026-12-31 审查 5.15 未修）**：根 `Dockerfile` 当前只安装 Python 后端 + 前端构建产物，**未安装 Node.js 与 `mineflayer-bots/`**，`rust-afk-swarm` 也不在镜像内；因此 Docker 部署下 **Mineflayer / Rust 引擎不可用**，只能使用 MCC 引擎。需要双引擎请用宿主机部署（生产即 systemd + Python 3.11+ + Node 18.19.1 实测 + venv）。

```bash
# 1. 克隆项目
git clone https://github.com/venuyu045/VMTools-Web.git
# 或：git clone https://gitee.com/de-spider/vmtools-next.git
cd VMTools-Web

# 2. 准备环境变量
cp .env.example .env
vim .env

# 3. 一键启动
chmod +x start.sh
./start.sh
```

访问 `http://<服务器IP>:8080` 即可使用。

> `start.sh` 会自动生成密钥与口令：首次运行若 `.env` 中 `VMT_SECRET_KEY` 为占位值，会自动生成并回写；`SITE_ADMIN_PASSWORD` 为空或仍为 `change-me` 时也会自动生成并在日志中打印一次。

> 2026-12-31 审查修复后默认环境为 **`VMT_ENV=prod`**（安全默认：不开 debug/`/docs`）；本地开发调试请显式设置 `VMT_ENV=dev`。

### 环境变量说明

| 变量 | 描述 | 默认值 |
| :--- | :--- | :--- |
| `VMT_SECRET_KEY` | **必须修改。** JWT 签名密钥（≥32 位随机串） | - |
| `VMT_PORT` | Web 服务端口 | 8080 |
| `SITE_ADMIN_GAME_ID` | 初始管理员游戏 ID | admin |
| `SITE_ADMIN_PASSWORD` | 初始管理员密码。留空则自动生成 | - |
| `MCC_RUNTIME_PATH` | MCC 程序目录（只读挂载） | /opt/vmtools/mcc-runtime |
| `MCC_INSTANCE_ROOT` | MCC 实例数据目录 | /opt/vmtools/mcc-instances |
| `MCC_PORT_RANGE` | MCP 协议端口分配范围 | 33333-33352 |

> ⚠️ **命名铁律**：后端配置项必须写成 `VMT_<SECTION>__<KEY>`，即「双下划线」分隔嵌套层级，如 `VMT_SERVER__HOST` / `VMT_SERVER__PORT`。

## 项目结构

```
VMTools-Web/
├── backend/                      # Python FastAPI 后端
│   ├── src/vmtools_next/
│   │   ├── api/routers/          # REST API 路由
│   │   │   ├── auth.py           # 认证登录
│   │   │   ├── mcc_instances.py  # MCC 实例管理
│   │   │   ├── mcc_bot.py        # MCC Bot 控制
│   │   │   ├── logistics.py      # 物流任务
│   │   │   ├── build_map_art.py  # 地图画任务
│   │   │   ├── warehouse.py      # 仓库管理
│   │   │   ├── fashion.py        # 时装系统 API
│   │   │   ├── ping.py           # 标点中继 API
│   │   │   └── lixiangxiang.py   # 组织官网 API
│   │   ├── core/                 # 核心业务逻辑
│   │   │   ├── mcc_process_manager.py   # MCC 进程守护
│   │   │   ├── mineflayer_process_manager.py # Mineflayer 进程守护
│   │   │   ├── logistics_runner.py      # 物流自动化引擎
│   │   │   ├── build_state_machine.py   # 建造状态机
│   │   │   ├── map_art_coordinator.py   # 地图画协调器
│   │   │   ├── map_art/                 # 地图画核心模块
│   │   │   ├── warehouse_scanner.py     # 仓库扫描器
│   │   │   ├── warehouse_manager.py     # 仓库管理器
│   │   │   ├── bluemap_monitor.py       # BlueMap 监控
│   │   │   ├── task_scheduler.py        # 任务调度器
│   │   │   ├── ping_relay.py            # 标点中继核心
│   │   │   ├── fashion_service.py       # 时装业务服务
│   │   │   └── fashion_auth.py          # 时装认证
│   │   ├── adapters/             # 适配器层
│   │   │   ├── mcc/              # MCC 适配器（MCP 协议）
│   │   │   │   ├── mcc_mcp_client.py    # MCP 客户端
│   │   │   │   ├── mcc_baritone.py      # Baritone 适配器
│   │   │   │   ├── mcc_litematica.py    # Litematica 适配器
│   │   │   │   └── mcc_minihud.py       # MiniHUD 适配器
│   │   │   └── mineflayer/       # Mineflayer 适配器
│   │   │       ├── mineflayer_client.py # WebSocket 客户端
│   │   │       ├── mf_baritone.py
│   │   │       └── mf_minihud.py
│   │   ├── data/                 # SQLAlchemy 数据模型
│   │   │   └── models/           # 数据库模型
│   │   ├── plugins/              # 插件系统
│   │   │   ├── builtin/          # 内置插件
│   │   │   │   ├── auto_afk.py
│   │   │   │   ├── auto_sleep.py
│   │   │   │   ├── printer.py
│   │   │   │   └── chat_responder.py
│   │   │   └── manager.py        # 插件管理器
│   │   └── config.py             # 配置加载
│   ├── config/                   # YAML 配置
│   ├── deploy/                   # 部署脚本
│   ├── static/                   # 前端构建产物
│   ├── alembic/                  # 数据库迁移
│   └── tests/                    # 单元测试
├── frontend/                     # Vue 3 前端
├── mineflayer-bots/              # Mineflayer bot 进程
├── android/                      # VMTools 安卓客户端（Kotlin + Compose，v0.10.1）
├── rust-afk-swarm/               # Rust 多 Bot AFK 守护进程源码
├── docs/                         # 项目文档（总索引 docs/README.md）
│   ├── README.md                 # ★ docs 总索引（2026-12-31 新增）
│   ├── dev/                      # 开发/验收/调研报告（约 80 篇）
│   └── 审查报告/                  # 2026-12-06 全量性能审查
└── docker-compose.yml            # Docker 编排
```

## 开发指南

```bash
# 后端
cd backend
pip install -e ".[dev]"
python -m vmtools_next.main    # 开发服务器（热重载）
pytest tests/ -q               # 运行测试

# 前端
cd frontend
npm install
npm run dev                    # 开发服务器
npm run build                  # 生产构建 → 输出到 backend/static/
```

## 非 Docker 部署

```bash
# 生产实际：systemd（transient unit `vmtools-next`）+ 按文件同步（不 git pull）
# 完整流程见上级文档仓库 DEPLOY-部署流程.md §11.3 + §12，以及本仓库 docs/server-ops-guide.md。
# 核心：后端 py 变更 → 备份 → 同步文件 + md5 → systemctl restart vmtools-next（禁 stop+start）
#       前端变更 → npm run build（或 VITE_OUT_DIR=/tmp/x vite build）→ 只替换 assets/ + index.html
#       Node 变更 → 同步后 pkill -f 'bot[_]main.js' 让进程管理器重载（不重启 uvicorn）

# 本地开发（不要从 backend/ 启动导致相对路径 DB 落错目录；具体见 CLAUDE.md / docs/server-ops-guide.md）
# 后端测试：cd backend && pytest tests -q（2026-12-31 基线 1309 passed / 21 skipped）
# 前端构建：cd frontend && npm run build
```

配置文件：`backend/config/config.yaml.example` → `backend/config/config.yaml`

> ⚠️ 部署/运维禁止事项：不要在生产 `git pull` / `git reset --hard`；不要 `rm -rf backend/static/`（会删 `item-icons`、`fonts`、`lixiangxiang` 运行时数据）；不要 `pkill -f "python.*main:app"`。

## 相关文档

- **[本仓库文档总索引](docs/README.md)**（2026-12-31 新增；含 `docs/dev/` 全部报告、契约与审查附件）
- [服务器运维指南（systemd + 文件同步，2026-12-31 重写）](docs/server-ops-guide.md)
- [MCC 部署指南](docs/mcc-deployment-guide.md)（MCC 专用；注意 Docker 部分与安全提示）
- [安卓客户端 README（v0.10.1）](android/README.md) · [v0.9.0 接入说明（历史）](docs/APP_V090_INTEGRATION.md)
- 开发/验收报告入口（`docs/dev/`）：地图画全流程/高速打印/[条带扫掠接入生产与32x32验证-2026-12-12.md](docs/dev/条带扫掠接入生产与32x32验证-2026-12-12.md)、[流式加载改造-实施报告-2026-12-14.md](docs/dev/流式加载改造-实施报告-2026-12-14.md)、[投影建造2.0-实施报告-2026-12-16.md](docs/dev/投影建造2.0-实施报告-2026-12-16.md)、[村民自动交易-实施报告-2026-12-15.md](docs/dev/村民自动交易-实施报告-2026-12-15.md)、[2026-12-28-夜间任务-晨报.md](docs/dev/2026-12-28-夜间任务-晨报.md)
- 2026-12-31 全项目审查（886 项发现 / 修 158 / 15 条严重·高危待决策）与最新运维记录位于上级文档仓库：`docs/审查报告/全项目审查-2026-12-31/README.md`、`docs/运维记录/审查修复同步Gitee并部署-2026-12-31.md`、`docs/运维记录/本地工具链与APK-Rust重建部署-2026-12-31.md`
- 历史审查：`审查报告.md`（2026-10-20 全项目 43 项，已被最新全项目审查取代）；`docs/审查报告/全量性能审查报告-2026-12-06.md`

## 许可证

本项目遵循 **MIT** 许可证开源，详见 [LICENSE](LICENSE) 文件。
