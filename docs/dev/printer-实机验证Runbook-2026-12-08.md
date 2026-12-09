# mf 打印机 · 实机验证 Runbook（2026-12-08）

> 目标：在真实服务器（MC 26.3，Velocity+Via）上，用 mf bot 跑通"投影自动建造"的最小闭环。
> 适用：`printer` 插件 + `printer_engine`（Node，in-process）+ `PrinterCoordinator`（Python）。
> 原则：先小后大、先备份后动手、能停能回滚。

---

## 0. 前置检查

- [ ] 目标 mf bot 已能正常登录且稳定（能手动放置/挖掘）。
- [ ] 有一个**有建造权限**的区域（领地/主城外的测试区，禁止在成品建筑上试）。
- [ ] 背包里有目标方块（或已配置 `supply_containers` 补给箱）。
- [ ] 服务器版本与 bot 数据层匹配：`mc_version=26.1`（服务器 26.3 由 Via 翻译，**不要填 26.3**）。
- [ ] 先跑本地离线 E2E 自检（见 §7），确认代码无回归。

---

## 1. 部署代码（文件同步，勿整包覆盖）

需同步/重启的变更：
- `mineflayer-bots/`：`printer/`（引擎）、`handlers/printer.js`、`mineflayer_bot.js`
- `backend/src/vmtools_next/`：`adapters/mineflayer/protocol.py`、`adapters/mineflayer/mineflayer_client.py`、`core/printer_coordinator.py`、`plugins/builtin/printer.py`、`api/routers/printer.py`、`main.py`

步骤：
1. 备份：`cp -a` 上述文件到 `/root/deploy-bak-printer-<时间>/`。
2. 同步文件（scp/rsync）到生产对应目录（按 `DEPLOY-部署流程.md`；环境变量双下划线）。
3. 重启后端：`systemctl restart vmtools-next`（**禁 stop+start**；超时≠失败，等 ~25s）。
4. **重启 mf bot 进程**以加载新的 Node 代码：
   - 对目标实例执行"停止→启动"，或按进程管理器重启（改的是 `mineflayer-bots`，**不要只重启 uvicorn**）。
5. 校验：`systemctl status vmtools-next`；访问 `/api/printer/status` 应返回 200（鉴权需 admin）。

---

## 2. 启用插件并配置

```bash
# 启用 printer 插件
curl -s -X POST "$BASE/api/plugins/printer/enable" -H "Authorization: Bearer $TOKEN"

# 配置（示例：小范围、自动补给、开协调器）
curl -s -X PUT "$BASE/api/plugins/printer/config" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{
    "config": {
      "bot_id": "mf-001",
      "litematic_path": "/opt/uploads/printer-test-wall.litematic",
      "origin": {"x": 100, "y": 64, "z": -200},
      "range": 4, "blocksPerTick": 8, "verify": true,
      "use_coordinator": true,
      "chunk_size": 20000,
      "supply_containers": [{"x": 101, "y": 64, "z": -198}]
    }
  }'
```

> `origin` = 投影相对坐标 (0,0,0) 对应的**世界坐标**，务必对准测试区。

> **前端页面**：已在 `frontend` 增加「打印任务」页（路由 `/printer`，管理组侧栏）。若要用它，
> 需重新构建前端产物后再部署：`cd frontend`，**务必用** `VITE_OUT_DIR=/tmp/xxx npx vite build`
> 或正式 `npm run build`（注意 `clean-static-assets` 插件按 `VITE_OUT_DIR || backend/static` 清 assets，
> 别用裸 `vite build --outDir`，否则会清空真实 `backend/static/assets`）。构建后按 DEPLOY §11.3 只换 `assets/`+`index.html`。

---

## 3. 准备小投影

1. 用 Litematica 造一个**极小**测试投影：建议 **一面 5×3 的墙**（x:0..4, y:0..2, z:0）或 **3×3 平台**。
2. 导出 `.litematic`，上传到后端可读路径（§2 的 `litematic_path`）。
3. 该投影要求：目标附近有**可站立地面/邻格**（墙前有地面、平台边缘可站），否则协调器会报不可达。

---

## 4. 启动并观察

```bash
# 启动（解析投影→分块下发→引擎启动→协调器移动）
curl -s -X POST "$BASE/api/printer/start" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{
    "bot_id":"mf-001",
    "litematic_path":"/opt/uploads/printer-test-wall.litematic",
    "origin":{"x":100,"y":64,"z":-200}
  }'

# 轮询进度
watch -n1 'curl -s "$BASE/api/printer/status?bot_id=mf-001" -H "Authorization: Bearer $TOKEN"'
```

> **多 bot 分区并行**（>1 台同时建）：把 `bot_id` 换成 `bot_ids` 数组即可，后端按 z 轴均分：
> ```bash
> curl -s -X POST "$BASE/api/printer/start" -H "Authorization: Bearer $TOKEN" \
>   -H "Content-Type: application/json" -d '{
>     "bot_ids":["mf-001","mf-002"],
>     "litematic_path":"/opt/uploads/printer-test-wall.litematic",
>     "origin":{"x":100,"y":64,"z":-200}
>   }'
> # 每台各自查询：GET /api/printer/status?bot_id=mf-002
> ```
> 建议先 2 台灰度；相邻分区交界留 1 列间隙，避免两个 bot 站位挤占。

**期望观测点**：
- `status.state`：`reconciling` → `running` → `completed`；
- `done` 单调递增，`remaining` 递减到 **0**，`failed` 为 0；
- 游戏内目标区域方块**真的被放上**且朝向/数量正确；
- MF 终端无 `socketClosed`/`kicked`/`PartialReadError` 等异常；
- 事件流里有 `printer_progress` / `printer_completed`（后端日志可见）。

---

## 4.1 一键验证脚本（可选，推荐）

```bash
cd vmtools-next/backend
# ① 离线自检：生成并校验一个 5×3 墙投影（不连服务器）
./.venv/bin/python scripts/printer/verify_printer.py gen --out /tmp/printer-selftest.litematic
PYTHONPATH=src ./.venv/bin/python scripts/printer/verify_printer.py validate --file /tmp/printer-selftest.litematic

# ② 端到端（需 token / bot 在线 / 插件已启用）：
PYTHONPATH=src ./.venv/bin/python scripts/printer/verify_printer.py run \
  --base-url http://127.0.0.1:8080 --token "<TOKEN>" \
  --bot-id mf-001 --generate-auto --origin 100 64 -200
```

脚本会：自动生成投影 → `POST /api/printer/start` → 轮询 `GET /api/printer/status` → 断言 `done>=期望` 且 `remaining=0`，并打印游戏内复核清单。

### 期望结果核对清单（人工确认）
- [ ] `status.state` 依次 `reconciling → running → completed`，`remaining` 归零、`failed=0`。
- [ ] 游戏内 `origin` 处出现 **5×3 的 stone 墙**（15 块），无缺块、无错位。
- [ ] MF 终端无 `kicked` / `socketClosed` / `PartialReadError`。
- [ ] 若有掉线/失败：对照 §6 排查（缺料/无参考/权限/反作弊/origin 偏移）。
- [ ] 多 bot 时各分区都建好、交界无重复/无空洞。

---

## 5. 停 / 回滚

```bash
# 暂停/继续/停止
curl -s -X POST "$BASE/api/printer/pause"  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"bot_id":"mf-001"}'
curl -s -X POST "$BASE/api/printer/resume" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"bot_id":"mf-001"}'
curl -s -X POST "$BASE/api/printer/stop"   -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"bot_id":"mf-001"}'

# 彻底回滚：禁用插件 + 还原备份文件 + systemctl restart vmtools-next + 重启 mf bot
curl -s -X POST "$BASE/api/plugins/printer/disable" -H "Authorization: Bearer $TOKEN"
```

---

## 6. 常见问题排查

| 现象 | 可能原因 | 处理 |
|---|---|---|
| `No item in hand` | 手持没有目标方块 | 配 `supply_containers` 或背包备料 |
| `No reference block near` | 目标悬空/邻面无可点击参考 | 需先有支撑/脚手架；或 `placeInAir` 服务端支持 |
| `下落方块无支撑` | 沙/砾石/混凝土粉末下方空/水 | 先放底块，或改顺序自下而上 |
| `printer_missing_material` 持续 | 背包+补给都没有该材料 | 补货；该材料整组会冷却 4s 重试 |
| bot 被踢 `socketClosed` | 服务端登录限流/Via 解析 | 停止连点、单次启动；见交接文档 mf-001 老病 |
| 放上去但朝向/半砖错 | 状态敏感方块未处理 | 当前版本限制（见方案文档盲区 #3），需按 state 计算面/朝向 |
| 位置整体偏移 | `origin` 填错 | 校准 origin 为投影(0,0,0)的世界坐标 |
| 协调器报 `unreachable` | 目标附近无可站立地面 | 改走 `core/map_art` 列式引擎，或先搭立足点 |

---

## 7. 部署前本地自检（离线，必跑）

```bash
cd vmtools-next/mineflayer-bots
node printer/printer_engine.test.js      # 期望 5/5
node printer/printer_handler.test.js     # 期望 2/2

cd ../backend
./.venv/bin/python -m pytest tests/test_printer_coordinator.py tests/test_printer_plugin_flow.py tests/test_printer_ws_e2e.py -q
# 期望全部通过（含跨语言 WS E2E）
```

---

## 8. 参数调优建议（实机）

- `range`：默认 4；服务器交互距离约 4.5，别设 >5（可能被服务端拒绝）。
- `verifyDelayMs`：默认 120ms；高延迟服调到 200~300ms，或 `verify=false` 提速（但可能误计）。
- `blocksPerTick`：默认 8；TPS 紧张或掉线时降到 3~4。
- `placeIntervalMs`：默认 0；服务端限速严格时加 50~100ms。
- 缺料频繁时优先配 `supply_containers`，别靠反复重试。

---

## 9. 安全

- 打印机=大量改方块，**仅限有权限测试区**，由 admin/site_admin 触发。
- 生产成品区/主城**禁止**试跑。
- 建议先 `pause` 观察再全速，随时 `stop`。
