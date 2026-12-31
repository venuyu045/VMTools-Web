# VMTools-Web

基于无头 **Minecraft Console Client (MCC)** 与 **Mineflayer** 双引擎的 Minecraft Bot 一站式远程管理平台。无需 SSH 登录服务器，在浏览器中即可完成多实例管理、Web 终端、自动化物流、多机器人协作建造等全部操作。

> 本平台是 VMTools v3 项目的服务端部分，运行在 Linux 服务器上（Ubuntu 20.04+ / Debian 11+）。
>
> 仓库：[GitHub `venuyu045/VMTools-Web`](https://github.com/venuyu045/VMTools-Web) ｜ 镜像：[Gitee `de-spider/vmtools-next`](https://gitee.com/de-spider/vmtools-next)

## 主要特性

- **双引擎多实例管理**：MCC（MCP 协议）与 Mineflayer（WebSocket Bridge）两套 bot 引擎，独立目录/端口/日志，支持同时管理最多 20 个实例；Web 终端（xterm.js + PTY）、在线文件管理、账号配置。
- **自动化物流**：仓库扫描（含潜影盒递归、Servux 直读容器）、路径点、取放点与任务模板配置，Logistics Runner 自动化取放任务。
- **自动化建造**：Litematica 投影解析、材料清单计算、自动分层建造、缺失方块验证与补放。
- **地图画多 Bot 协作**：大型像素画列式/分区两种建造模式，多机器人排内并行、减员容错、断点续建、进度落盘。
- **地图画打印引擎**：litematica 投影 → 打印机逐块放置（选面 / 备料 / 放置 / 校验），支持 `strip_sweep` 条带扫掠、分区批量补货 / 逐色传送、多 bot 协同；47 万块地图画（流式 targets 按区懒加载）已真实跑通。
- **调度中心**：任务排队与派发、服务器维护三态（RUNNING / SUSPECTED / MAINTENANCE）+ 探活 + 断点续建 + 2D 进度预览。
- **MC 26.3 原生支持**：mineflayer 4.39.0 + 自研 `minecraft-data 26.3` 数据包（协议 777），原生直连 26.3。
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
| **Bot 引擎（Node）** | Node.js 20+ · Mineflayer · 自研 baritone-path 寻路 |
| **实时通信** | python-socketio (WebSocket) |
| **前端** | Vue 3 · TypeScript · Vite · Element Plus |
| **终端** | @xterm/xterm + PTY |
| **部署** | Docker · Docker Compose · Systemd · Nginx |

## 快速开始（Docker，推荐）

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
├── docs/                         # 运维文档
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
# 后端
cd backend
pip install -e .
uvicorn main:app --host 0.0.0.0 --port 8080

# 前端构建产物由后端托管
cd ../frontend && npm install && npm run build
```

配置文件：`backend/config/config.yaml.example` → `backend/config/config.yaml`

## 相关文档

- [服务器运维手册](docs/server-ops-guide.md)
- [MCC 部署指南](docs/mcc-deployment-guide.md)
- [开发与验收报告（docs/dev/）](docs/dev/) —— 2026-12 最新：地图画全流程、调度中心、strip_sweep 条带扫掠、流式加载改造
- [流式加载改造-实施报告-2026-12-14](docs/dev/流式加载改造-实施报告-2026-12-14.md)
- [安卓 APP 初版样品说明（2026-12-21）](docs/dev/2026-12-21-安卓APP首版样品-说明.md) —— 分支 `vmtools-app-preview-20261221`，代码 `android/`（UI 样品，未接后端）
- [安卓 APP 第一版（v0.1.0）说明（2026-12-22）](docs/dev/2026-12-22-安卓APP第一版-说明.md) —— 同分支 `android/`，Kotlin + Compose 三屏真数据版 + 后端 `/api/app/*` BFF
- [安卓 APP 第二版（v0.2.0）说明（2026-12-22）](docs/dev/2026-12-22-安卓APP第二版-说明.md) —— 地图画体验修复 + 全状态控制 + Bot 管理起步 + 皮肤站头像
- [安卓 APP 第三版（v0.3.0）说明（2026-12-22）](docs/dev/2026-12-22-安卓APP第三版-说明.md) —— **Bot 管理全量移植**（7 tab：终端/账号/文件/背包/攻击/功能/插件 + 列表页全量）
- [安卓 APP 第四版（v0.4.0）说明（2026-12-23）](docs/dev/2026-12-23-安卓APP第四版-说明.md) —— 剩余 Bot 管理（BotStatus 两页）+ 实时快速内容刷新 + 新投影文件上传 + 地图画启停网络优化
- [安卓 APP 第五版（v0.5.0）说明（2026-12-23）](docs/dev/2026-12-23-安卓APP第五版-说明.md) —— 地图画补货配置 + 投影建造 2.0 + 自动交易 + 仓库扫描 + 功能中心
- [安卓 APP 第六版（v0.6.0）说明（2026-12-24）](docs/dev/2026-12-24-安卓APP第六版-说明.md) —— 统一任务中心 + 跨类型主页任务选取 + 分片刷新与本地时区修复（已编译 APK 并部署生产后端）

## 许可证

本项目遵循 **MIT** 许可证开源，详见 [LICENSE](LICENSE) 文件。
