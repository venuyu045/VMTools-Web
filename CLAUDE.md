# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

> **2026-12-31 同步**：当前 `master` = `97e6f2ff`（含 2026-12-31 全项目审查修复 `fe882beb`、`Cargo.lock`）；Android 客户端 v0.10.1；生产运行 systemd（transient unit `vmtools-next`）+ 按文件同步，**不 `git pull`**。仓库文档总索引见 [`docs/README.md`](docs/README.md)；运维见 [`docs/server-ops-guide.md`](docs/server-ops-guide.md)；项目级审查/运维记录在上层文档仓库（`../交接文档.md`、`../docs/README.md`）。

## 项目概述

**VMTools-Web（vmtools-next）** 是一个基于无头 Minecraft Console Client (MCC) / Mineflayer 运行的 Minecraft bot 远程管理平台。用户无需 SSH 登录服务器，在浏览器中即可完成：

- **MCC/Mineflayer 多实例管理** — 创建、启动/停止、账号配置、Web 终端、在线文件编辑
- **自动化物流** — 仓库、路径点、任务模板配置，自动化取放任务 (Logistics Runner)
- **自动化建造** — Litematica 投影解析、自动分层建造、缺失方块验证
- **像素画/地图画构建** — 多机器人协作的大型二维平面分区构建系统
- **BlueMap 监控** — 轮询地图 API，检测 bot 与玩家上下线状态
- **即时通知** — 上下线/崩溃/重连事件通过 QQ / Discord 实时推送
- **综合物资中心** — 生产中心/物流中心/仓库管理（生产机器控制部分目前为 dry-run 半桩）
- **VMTools 安卓 APP** — `android/` Kotlin + Jetpack Compose 客户端（当前 v0.10.1，复用 `/api/app/*` BFF）
- **Rust AFK Swarm** — `rust-afk-swarm/` 单进程多 Bot 挂机守护进程（26.3 协议/NBT/寻路/打印/交易）
- **仓库扫描升级** — Servux 并发 worker 池（默认 16）、异步落库/节流、实时进度/速度/ETA、增量同步
- **社区 / 合作房间 / 容器调试 / 冰船** — 芒果方块导航与 Mod 公告、合作房间、容器调试同步、冰船竞速计划

运行在 Linux 服务器上（Ubuntu 20.04+ / Debian 11+），服务端与之配套的移动端/桌面端为 [VMTools v3](../README.md)。

### 技术栈

| 层 | 技术选型 |
|---|---|
| 后端 | Python 3.11+ · FastAPI · SQLAlchemy · SQLite (生产中可用 PostgreSQL) |
| Mineflayer 引擎 | Node.js（生产实跑 v18.19.1；上游 engines>=22）· Mineflayer **4.39.1** · 自研 `mineflayer-bots/mc-data-26.3` · 自研 `baritone-path` |
| Rust 引擎 | `rust-afk-swarm`（Rust 1.101 / x86_64-unknown-linux-gnu） |
| Android 客户端 | Kotlin 1.9.22 · Jetpack Compose BOM 2024.02.00 · AGP 8.1.4 / Gradle 8.2 / JDK 17 · minSdk 26 / targetSdk 34 |
| 实时通信 | python-socketio (WebSocket) |
| 前端 | Vue 3 · TypeScript · Vite · Element Plus |
| 终端 | @xterm/xterm（前端）+ PTY/stdout PIPE（后端，见 `core/mcc_process_manager.py`、`core/terminal_log_buffer.py`） |
| 图表/3D | ECharts · Three.js |
| 部署 | 生产：systemd（transient unit）+ 文件同步 · Nginx；Docker 仅本地/MCC（未含 Node.js/mineflayer-bots，审查 5.15 未修） |

---

## 常用命令

### 后端开发

```bash
cd backend

# 安装依赖（含 dev 依赖）
pip install -e ".[dev]"

# 初始化数据库
python -m vmtools_next.data.db init_db        # 或直接运行 main.py

# 启动开发服务器（热重载）
python -m vmtools_next.main
# 或
uvicorn main:app --host 0.0.0.0 --port 9090 --reload

# 运行测试（2026-12-31 基线：1309 passed, 21 skipped, 87 subtests, 0 failed）
pytest tests/ -q
```

### 前端开发

```bash
cd frontend

npm install
npm run dev          # 开发服务器
npm run build        # 生产构建 → 输出到 backend/static/
```

### 生产部署（现行：systemd + 按文件同步，**不要 git pull**）

```bash
# 生产现状：systemd transient unit `vmtools-next`（禁 stop+start，只能 restart）；
# 代码根 /opt/vmtools-next/vmtools-next（两层），uvicorn cwd 为三层；
# 部署按「备份 → scp/tar 同步改动文件 → md5 校验 → 前端只替换 assets/+index.html → systemctl restart vmtools-next」。
# 完整步骤：上层文档仓库 DEPLOY-部署流程.md §11.3 + §12；运维见 docs/server-ops-guide.md。
```

- **Docker Compose 仅可用于 MCC 本地体验**：根 `Dockerfile` 当前未装 Node.js 与 `mineflayer-bots/`，Docker 下 Mineflayer 引擎不可用（2026-12-31 审查 5.15）；`backend/deploy/Dockerfile` 为历史废弃件，勿使用。
- `backend/deploy/systemd/vmtools-next.service` 是新环境模板（`ProtectSystem=strict`、`WorkingDirectory=/opt/vmtools-next`、`sqlite:///data/...`）；**不等同于生产运行中的 transient unit**，启用前先对齐实际路径并核对审查 5.3。
- 改完前端必须 `npm run build`（或 `VITE_OUT_DIR=/tmp/x vite build` 仅验证；**禁裸 `vite build --outDir`**），产物输出 `backend/static/`；部署只替换 `assets/` + `index.html`。

> ⚠️ **`backend/static/` 含非构建产物**：`item-icons/`（1231 张图标）与 `lixiangxiang/`（seed 占位资源 + `uploads/` 用户上传数据，运行时生成、不在 `npm run build` 产物里）。**部署禁 `rm -rf static/`** —— 会连用户数据一起删；只替换 `assets/` + `index.html`，替换后校验 `item-icons=1231`、`fonts=404`。

---

## ⚠️ 关键注意事项（务必阅读）

### 1. SQLite 数据库路径 = 启动目录决定数据归属

数据库是**相对路径** `vmtools-next.db`，取决于你从哪个目录启动 uvicorn：

| 启动目录 | 数据库位置 | 结果 |
|---|---|---|
| 生产三层 `/opt/vmtools-next/vmtools-next/vmtools-next/` ✅ | 同目录 `vmtools-next.db` | **正确，生产真实数据（2026-12-31 约 783MB）** |
| `backend/` ❌ | `backend/vmtools-next.db` | **空库！等于数据全丢** |

> **所有启动/重启命令必须由 systemd 在生产三层工作目录执行**（本地开发用显式 `VMT_SERVER__DATABASE_URL` 或固定工作目录），否则会新建空数据库导致配置和实例数据"丢失"。生产禁止 `git pull`/`git reset --hard`/`pkill -f "python.*main:app"`。详见 `docs/server-ops-guide.md` 与上层 `DEPLOY-部署流程.md`。

### 2. 不要在建造中的 bot 上手动输入终端命令

正在参与建造任务的 bot 若被玩家通过终端手动干扰（移动/操作），可能破坏建造一致性。相关逻辑见 `docs/dev/prompt-building-system.md` 需求八。

### 3. MCC `.ini` 前置配置

建造/物流功能依赖 MCC MCP Plugin，需在实例的 `MinecraftClient.ini` 中启用：

```ini
[InventoryHandling]
enabled = true      # 物品栏操作（物流/建造硬前提）

[TerrainAndMovements]
enabled = true      # 地形/移动/方块扫描（方块扫描硬前提）

[McpPlugin]
enabled = true      # MCP 插件本身
```

若未启用，MCP 的物品栏和方块方法全部不可用。

### 4. 默认安全口径（2026-12-31 审查修复后）
- `VMT_ENV` 默认已是 **prod**（不暴露 debug / `/docs` / 调试日志）；本地调试显式 `VMT_ENV=dev`。
- 子进程环境已脱敏：MCC/Mineflayer 子进程**不再注入 JWT 主密钥**（`sanitized_child_env()` + `derive_viewer_secret()`），viewer 使用派生密钥。
- 异步路由/handler **禁止直接同步 DB**（历史 504 根因）；统一 `await asyncio.to_thread(sync_helper, ...)`（helper 内自开自关 Session）。
- 其它安全/权限/资源上限修复清单见上层 `docs/审查报告/全项目审查-2026-12-31/README.md`。

### 5. 2026-12-31 全项目审查遗留（改相关模块前必读）
15 条严重/高危未修：Socket.IO 未按组织隔离、Android debug 包、systemd 权限路径、合作房解散残留、Rust 打印校验契约、打印机终态仍放置、PARKOUR3 跨 2 格、26.3 3D 查看器不支持、26.3 物品组件/方块/配方数据仍引用 26.1 ID、Rust `pump_play_until` 丢关键包、Docker 缺 Node/mineflayer-bots。完整清单/证据见上层 `docs/审查报告/全项目审查-2026-12-31/README.md` 与主报告 §五。

### 6. 文档约定
- 本仓库文档总索引 [`docs/README.md`](docs/README.md)；新增/修改开发报告请在对应主题下登记。
- 长期交接/运维事件/项目级审查放上层文档仓库；`docs/dev/` 报告中含内部运维信息，公开前需脱敏（审查 docs-1 M-1 未决策）。

---

## 项目结构

```
vmtools-next/
├── backend/                        # Python FastAPI 后端
│   ├── src/vmtools_next/           # 核心源码
│   │   ├── api/
│   │   │   ├── routers/            # REST API 路由（30+ 模块：app BFF / 地图画 / 投影 / 物资中心 / 合作房 / 社区 / 冰船 / 监控等）
│   │   │   ├── schemas/            # Pydantic 请求/响应模型
│   │   │   ├── deps.py             # 依赖注入
│   │   │   └── socketio_handlers.py# Socket.IO 事件处理
│   │   ├── core/                   # 核心业务逻辑（约 50 个 .py 模块 + map_art/material_center/projection_build 子包）
│   │   │   ├── mcc_process_manager.py    # MCC 进程守护+终端管理 (55KB，最复杂)
│   │   │   ├── rust_afk_process_manager.py # Rust AFK Swarm 进程守护
│   │   │   ├── scan_queue_manager.py     # 仓库扫描队列/实时进度
│   │   │   ├── material_center/          # 综合物资中心（生产/物流/仓库）
│   │   │   ├── projection_build/         # 投影建造 2.0
│   │   │   ├── mineflayer_process_manager.py
│   │   │   ├── mcc_instance_service.py
│   │   │   ├── logistics_runner.py       # 物流自动化引擎
│   │   │   ├── mf_logistics_runner.py    # 物流执行器（Mineflayer 侧）
│   │   │   ├── task_engine.py            # 通用任务引擎
│   │   │   ├── task_scheduler.py         # 任务调度
│   │   │   ├── scheduled_task_scheduler.py # 定时任务调度
│   │   │   ├── build_engine.py           # 建造引擎
│   │   │   ├── build_state_machine.py    # 建造状态机 (18 状态)
│   │   │   ├── multi_bot_coordinator.py  # 多 Bot 列式协作引擎（2026-08-19）
│   │   │   ├── map_art_coordinator.py    # 像素画/地图画多 bot 协调器
│   │   │   ├── warehouse_scanner.py      # 仓储扫描器
│   │   │   ├── inventory_scanner.py      # 背包扫描器
│   │   │   ├── material_calculator.py    # 材料计算
│   │   │   ├── bluemap_monitor.py        # BlueMap 上下线监控
│   │   │   ├── mcc_file_service.py       # 实例文件管理
│   │   │   ├── terminal_log_buffer.py    # 终端日志环形缓冲
│   │   │   ├── qqbot_notify.py           # QQ 通知
│   │   │   ├── safety_manager.py         # 安全防护
│   │   │   └── dataclasses.py            # 数据类定义
│   │   ├── adapters/               # 适配器层
│   │   │   ├── abstract/           # 抽象接口 (AbstractBotAgent 等)
│   │   │   ├── mcc/                # MCC 适配器
│   │   │   │   ├── mcc_mcp_client.py  # MCP JSON-RPC 客户端 (65+ 方法)
│   │   │   │   ├── mcc_session_pool.py# MCP 会话池
│   │   │   │   ├── mcc_printer.py     # 逐块放置
│   │   │   │   ├── mcc_litematica.py  # 投影解析+方块验证
│   │   │   │   ├── mcc_baritone.py    # Baritone 寻路
│   │   │   │   └── mcc_minihud.py
│   │   │   ├── mineflayer/         # Mineflayer 适配器 (WebSocket Bridge)
│   │   │   ├── litematica/         # .litematic NBT 解析
│   │   │   └── qqbot/              # QQ bot 通知
│   │   ├── plugins/                # 插件系统（仅服务 mineflayer 引擎）
│   │   │   ├── builtin/            # 内置插件 (mineflayer：聊天指令响应等)
│   │   │   └── manager.py          # 插件管理器
│   │   ├── data/                   # 数据层
│   │   │   ├── db.py               # SQLAlchemy + Socket.IO 实例
│   │   │   ├── models/             # ORM 模型
│   │   │   └── migration/          # Alembic 迁移
│   │   ├── infra/                  # 基础设施
│   │   ├── config.py               # Pydantic Settings 配置
│   │   ├── main.py                 # FastAPI 应用入口
│   │   └── __init__.py
│   ├── config/                     # YAML 配置文件
│   ├── static/                     # ⚠️ 含非构建产物，部署禁 `rm -rf static/`
│   │   │                           #    item-icons/（1231 张图标）、lixiangxiang/（seed + uploads 用户数据）
│   │   │                           #    只替换 assets/ + index.html；校验 item-icons=1231、fonts=404
│   ├── tests/                      # pytest 测试
│   ├── alembic/                    # 数据库迁移
│   ├── deploy/                     # 部署件（install.sh / nginx/ / systemd/ / Dockerfile）
│   ├── main.py
│   └── pyproject.toml              # 依赖与打包
├── frontend/                       # Vue 3 + TS 前端
│   ├── src/
│   │   ├── views/                  # 页面视图
│   │   ├── components/             # 公共组件
│   │   ├── composables/            # 组合式函数 (含 useSocketIO.ts)
│   │   ├── stores/                 # Pinia 状态
│   │   ├── api/                    # Axios 接口封装
│   │   ├── router/                 # 路由
│   │   └── ...
│   └── package.json
├── mineflayer-bots/                # Mineflayer bot 脚本 (Node.js)
│   ├── bot_main.js
│   ├── mineflayer_bot.js
│   ├── handlers/                   # printer / servux / villager_trade / iceboat 等
│   ├── mc-data-26.3/               # 自研 MC 26.3 数据包（build_263.py / install_263.py / 回放测试）
│   ├── baritone-path/              # 自研 A* 寻路
│   ├── ws_protocol.js              # WebSocket 桥接协议
│   ├── pathfinder_setup.js
│   └── test_mock_ws_server.js
├── android/                        # VMTools 安卓客户端（Kotlin + Compose，v0.10.1；README 内含本机编译方案）
├── rust-afk-swarm/                 # Rust AFK Swarm 守护进程（x86_64 交叉编译；Cargo.lock 已提交）
├── docs/                           # 项目文档
│   ├── README.md                   # ★ 文档总索引（2026-12-31 新增）
│   ├── dev/                        # 开发/验收/调研报告（约 80 篇，按主题见 docs/README.md）
│   ├── server-ops-guide.md         # 服务器运维指南（2026-12-31 重写：systemd + 文件同步）
│   ├── mcc-deployment-guide.md     # MCC 部署与运维指南
│   └── 审查报告/                    # 2026-12-06 全量性能审查（最新全项目审查在上层文档仓库）
├── scripts/                        # 构建辅助脚本（download-zh-fonts.js / frontend/）
├── .env.example                    # 环境变量模板
├── .dockerignore                   # 构建上下文排除（防止 config.yaml 进镜像层）
├── docker-compose.yml
├── Dockerfile
└── start.sh                        # 一键启动（自动生成密钥/口令并回写 .env）
```

---

## 架构与数据流

### 双通道 MCC 数据交互

```
                    ┌────────────────────────────────────────────┐
前端 (Vue) ←→ FastAPI 后端                                        │
                    │                                            │
                    ├─ 通道 A: MCP HTTP API (JSON-RPC 2.0)       │
                    │   结构化数据：物品栏/方块/实体/玩家状态      │
                    │   客户端: adapters/mcc/mcc_mcp_client.py   │
                    │                                            │
                    ├─ 通道 B: stdout PIPE (进程日志)             │
                    │   人类可读文本：断联/上下线/终端展示          │
                    │   管理: core/mcc_process_manager.py        │
                    │                                            │
                    └──→ MCC 子进程 (实际控制 Minecraft bot)     │
                    └──→ Mineflayer 子进程 (WebSocket 桥接)      │
                        └───────────────┘
```

> **重要设计原则：** 结构化数据永远走通道 A（MCP），终端日志仅用于事件检测与展示。不要用终端输出解析结构化数据。

### 地图画多 bot 建造流程

```
上传 .litematic → 解析投影 → 二维矩阵 {x,z: block_id}
→ 按 Z 轴分区给 N 个 bot (partition_rectangular)
→ 每个 bot 独立 BotBuildLoop (逐行 Z，站在北边缘向南放置，按颜色分组)
→ 进度每 2s 或每 10 块经 Socket.IO 推送 (room: "build_{task_id}")
```

关键模块：`core/map_art_coordinator.py`（协调器+BotBuildLoop）、`adapters/mcc/mcc_litematica.py`（解析+验证）、`adapters/mcc/mcc_printer.py`（放置）、`core/material_calculator.py`（材料）。

---

## 环境变量

在 `.env` 中配置（模板见 `.env.example`）。下表是 `start.sh`/Docker 的简化变量；**直接给后端/Systemd 配环境时一律用 `VMT_<SECTION>__<KEY>` 双下划线**（如 `VMT_SERVER__SECRET_KEY`、`VMT_SERVER__DATABASE_URL`），且默认 `VMT_ENV=prod`。

| 变量 | 描述 | 默认值 |
|---|---|---|
| `VMT_SECRET_KEY` | **必须修改** JWT 签名密钥（≥32 字符） | - |
| `VMT_PORT` | Web 服务端口 | 8080 |
| `SITE_ADMIN_GAME_ID` | 初始管理员游戏 ID | admin |
| `SITE_ADMIN_PASSWORD` | 初始管理员密码（MD5/SHA256 校验） | - |
| `MCC_RUNTIME_PATH` | MCC 程序 (exe/dll) 所在目录 | /opt/vmtools/mcc-runtime |
| `MCC_INSTANCE_ROOT` | 实例数据存储根目录 | /opt/vmtools/mcc-instances |
| `MCC_PORT_RANGE` | MCP 协议端口分配范围 | 33333-33352 |
| `VMT_MCC__MAX_INSTANCES` | 最大实例数 | 20 |
| `VMT_MCC__LOG_RETENTION_DAYS` | 终端日志保留天数 | 14 |

后端所有配置通过 Pydantic Settings 读取（`backend/src/vmtools_next/config.py`），命名采用 `VMT_<SECTION>__<KEY>` 双下划线分隔。

---

## 关键实现要点

### MCC MCP 客户端 (`adapters/mcc/mcc_mcp_client.py`)
- 基于 JSON-RPC 2.0 over HTTP POST，封装 **65+ 方法**
- 常用方法：`get_inventory_snapshot`、`place_block`、`move_to`、`look_at`、`send_chat`、`open_container_at`、`withdraw_container_item`、`scan_nearby_blocks`、`get_world_block_at`、`list_entities` 等
- `mcc_session_pool.py` 提供会话池复用/并发管理

### 建造状态机 (`core/build_state_machine.py`)
- 18 状态状态机（`CHECK_INVENTORY → ... → BUILD_LAYER → VERIFY` 等）
- 状态常量以 `Xxx.STATE` 形式定义，用 `BuildStateMachine` 类维护

### 地图画协调器 (`core/map_art_coordinator.py`)
- `partition_rectangular(width, depth, n)`：按 Z 轴切成 N 条等宽 strip，每 bot 覆盖完整 X 范围
- `BotBuildLoop`：单 bot 独立循环，站在行北边缘（z-1）向南放置，按颜色分组减少换手
- 补货：使用 EssentialsX 传送点（`WAREHOUSE_HOME="mdssj"` 仓库、`TEMP_HOME="gzqy"` 建造点），`/esethome` → `/ehomes` 往返，通过 `scan_nearby_blocks` 找箱子后 `open_container_at` + `withdraw_container_item`
- `_active_coordinators` 全局注册表管理活跃任务

### Socket.IO 实时事件
- 全局实例：`vmtools_next.data.db.sio`
- 建造房间：`build_{task_id}`
- 关键事件：`build_progress`、`build_bot_status`、`build_map_init`、`bot_status_update`、`sync_update`
- 处理逻辑见 `api/socketio_handlers.py`

### BlueMap 监控 (`core/bluemap_monitor.py`)
- 轮询 BlueMap 地图 API（**BlueMap 5.16 新端点**），精确检测 bot/玩家上下线
- 端点：`/maps/{world}/live/players.json`（玩家，5s）、`/maps/{world}/live/markers.json`（标记，30s）
- **解析全部 6 个标记集**：Residences（领地）、folia-regions（区域性能 TPS/MSPT）、markers（行政）、mangopassport-landmarks（服务器地标，含类型）、folia-metro-lines（地铁线路）、folia-metro-stations（地铁站点）
- 通过 `/settings.json` 动态发现世界列表（不硬编码）
- 缓存落库 `bluemap_cache` 表，Socket.IO 推送 `regions_update` / `residences_update` / `markers_update` / `landmarks_update` / `metro_lines_update` / `metro_stations_update`
- 相关路由 `api/routers/bluemap_api.py`（含 `/landmarks`、`/metro-lines`、`/metro-stations`、`/worlds`）、`api/routers/player_tracking.py`
- 地标类型从 detail HTML 提取（正则 `类型[:：]([^<，,]+?)(?=<br|坐标|$)`），`lineColor` 用 `_rgba_to_css` 转 CSS 颜色

---

## 测试

- 后端测试用 pytest，`asyncio_mode = "auto"`（pytest-asyncio）
- 测试路径：`backend/tests/`
- 相关依赖：`respx`（mock HTTP）、`httpx`
- 运行：`cd backend && pytest tests/ -q`（2026-12-31 基线：**1309 passed, 21 skipped, 87 subtests, 0 failed**）

---

## 代码风格约定

- 后端遵循 Python 类型注解，使用 dataclass 定义领域模型（见 `core/dataclasses.py`）
- MCP 返回结构统一为 `{"data": ..., ...}`，解析时用 `result.get("data", result)` 兼容两种形态
- 日志使用 `loguru`（生产）与内置 `logging`（部分模块）
- 前端使用 Vue 3 `<script setup>` + TypeScript + Pinia stores + axios 封装 + socket.io-client
- 所有影响实例/配置/终端/文件的操作都应写审计日志（`core/mcc_audit_log_service.py`）

---

## 前端页面速查

| 路由/文件（`frontend/src/views/`） | 功能 |
|---|---|
| `DashboardView.vue` | 仪表盘 |
| `BotManageView.vue` | Bot 管理主页（实例卡片+终端+账号+文件等） |
| `MccInstanceListView.vue` / `BotStatusView.vue` | MCC 实例列表 / Bot 状态 |
| `MccTerminalView.vue` / `MccFileManagerView.vue` | 全屏终端 / 文件管理器 |
| `MapArtTaskList.vue` / `MapArtBuildView.vue` | 地图画任务 / 地图画建造视图 |
| `ProjectionBuildView.vue` / `PrinterView.vue` | 投影建造 2.0 / 打印任务 |
| `AutoTradeView.vue` | 自动交易（村民交易） |
| `DispatchCenterView.vue` / `TaskManageView.vue` | 调度中心 / 任务管理（`/tasks` 与 `/task-manage`） |
| `MaterialCenterView.vue` / `CoopRoomsView.vue` | 综合物资中心 / 合作房间 |
| `WarehouseListView.vue` / `WarehouseDetailView.vue` / `WarehouseItemsView.vue` / `WarehouseStatusView.vue` | 仓库与仓库状态 |
| `LogisticsWaypointView.vue` / `LogisticsTemplateView.vue` / `LogisticsRunView.vue` / `LogisticsDropPointView.vue` | 物流系统页面 |
| `PlayerTrackingView.vue` / `PlayerAlertsView.vue` | 玩家追踪 / 告警 |
| `MonitorView.vue` | 系统监控 |
| `MiaomiaoView.vue` | （喵喵）工具页：领地排行榜 / 标记点目录 / 服务器地标 / 地铁线路+站点 / MSPT 排行榜 |
| `MangoLinksView.vue` / `ModsView.vue` / `IceboatView.vue` | 芒果方块链接导航 / Mod 下载公告 / 冰船竞速 |
| `PluginView.vue` / `PluginConfigView.vue` / `ConfigView.vue` | 插件 / 插件配置 / 系统配置 |
| `MembersView.vue` / `LoginView.vue` / `RegisterView.vue` | 成员 / 登录 / 注册 |
| `fashion/` / `lixiangxiang/` | 时装中心 / 理想乡官网 |