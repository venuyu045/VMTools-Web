# litematica-printer(Hana) 拆解 & mf 打印机插件移植方案

> 版本：2026-12-08　｜　作者：VMTools 打印机组
> 目的：把客户端 mod「Litematica Printer — Hana」的自动建造能力，移植成 **mineflayer(mf) bot 的打印机插件功能模块**，
> 让 mf 在服务器里能像 mod 一样按投影自动放置方块。
>
> 源码基线：`前置项目/litematica-printer`（`Yur1Ca/litematica-printer` master，2026-11-30，主代码约 5.4 万行 Java）。

---

## 一、结论速览

- **本质**：Hana 并不是「读一次投影就无脑逐格 place」的脚本，而是一个由「**近场窗口扫描 → 材料分组排序 → 单格执行（选面/备料/放置/校验）→ 冷却/失败退避**」组成的**状态机主循环**，每 tick 在玩家交互范围内的投影缺口里挑若干格完成放置。
- **真正决定能不能用/好不好用的，不是 place 动作本身，而是 4 件事**：
  1. **选面**（`Action.getValidSide`）：必须点到「有碰撞箱、不可替换、尽量非交互」的邻面，否则放不上/误开 GUI；
  2. **备料**（`MaterialSelector` + 材料请求）：手持必须换到正确方块，缺料要有补给通道；
  3. **排序**（`SortedSchematicTargetQueue`）：**按材料分组**批量放，减少换手，否则速度极慢；
  4. **退避**（冷却/下落方块/失败重试）：否则会在放不上的格子上空转死循环。
- mf 侧**已有**大量对齐：`handlers/blocks.js` 的 `place_block(face='AUTO')` 已经移植了 `getValidSide` + 垫块兜底 + 下落方块判断；`handlers/inventory.js` 有 `select_hotbar_item`；`handlers/movement.js` 有寻路。
- **因此本次新增的是一个「打印引擎」而不是「放置原语」**：`mineflayer-bots/printer/*`（引擎 + 任务模型）+ `handlers/printer.js`（WS 方法）+ Python `plugins/builtin/printer.py`（解析投影/下发/启停/监控）。

---

## 二、mod 代码结构与模块职责

主包：`src/main/java/me/aleksilassila/litematica/printer/`

| 目录 | 职责 |
|---|---|
| `handler/` | 主循环与模块基类。`FeatureModuleBase`（tick/迭代/范围/冷却）、`ModuleRuntimeLoop`、`ModuleIterationRunner`、`InteractionBoxTracker`（玩家交互盒）、`TickScheduler` |
| `handler/handlers/` | 具体功能：`PrintHandler`（打印主入口）、`FillHandler`（填充）、`MineHandler`（挖掘）、`CoverHandler`、`FluidHandler` |
| `handler/handlers/print/` | **打印核心**：`PrintTargetScheduler`、`SortedSchematicTargetQueue`、`PrintPlacementExecutor`、`PrintWorkflowScheduler`、`WaterPrintTask`、`FallingPlacementTracker` |
| `handler/handlers/bedrock/` | 破基岩流程（大量细分：Admission/Placer/Breaker/Environment/InventorySession…） |
| `printer/` | 放置抽象：`Action`（选面/所需物品/朝向）、`ActionManager`、`ActionBroker`、`PrinterUtils`、`SchematicBlockContext`（world 与 schematic 的当前/期望状态）、`PrinterBox`（区域盒/迭代器）、`MissingMaterialTracker` |
| `interaction/` | 挖矿/工具切换/耐久守卫 |
| `integration/` | 与 Litematica / 快捷潜影盒(QuickShulker) / 容器同步 / VoidWarehouse / ChestTracker / Tweakeroo 的集成 |
| `config/Configs.java` | 全部配置（Print/Placement/…） |
| `mixin/` | 对 MC / Litematica / MaLiLib / IPN 的字节码注入 |

> 也就是说：**Hana 的复杂度 80% 在「材料/仓库/潜影盒/破基岩/水」这些“周边生态”**，核心「按投影放置」的部分相对清晰。移植时要清醒：先移植“核心放置 + 校验”，周边按需增量。

---

## 三、打印主链路拆解（核心）

### 3.1 主入口 `PrintHandler`
`handler/handlers/PrintHandler.java`
- 构造时装配 3 大件：`PrintWorkflowScheduler`（多阶段任务，如破冰放水）、`PrintTargetScheduler`（目标调度/冷却/等待状态）、`PrintPlacementExecutor`（单格执行）。
- 每个 tick 由基类 `FeatureModuleBase.runIteration(playerInteractionBox)` 驱动：
  1. 用 `InteractionBoxTracker` 维护**玩家交互盒**（玩家周围 `range` 范围）；
  2. 在该盒 ∩ Litematica 选区范围内扫描候选位置；
  3. `executeIteration(pos)` → 调 `placementExecutor.execute(ctx, action, taskAction)` 放一格；
  4. 根据 `PrintPlacementResult`（SUCCESS/QUEUED/HAND_SWITCHED/MATERIAL_UNAVAILABLE/WORLD_BLOCKED/FAILURE…）更新调度器与冷却。

### 3.2 候选 = 「world 与 schematic 不一致」
`printer/SchematicBlockContext`：`currentState = level.getBlockState(pos)`，`requiredState = schematic.getBlockState(pos)`。
- 候选筛选本质：`currentState != requiredState`（`BlockMatchResult.compare`，可忽略某些属性）。

### 3.3 单格执行 `PrintPlacementExecutor.execute()`
`handler/handlers/print/PrintPlacementExecutor.java`（本移植的主要参照）流程：
1. **FALLING_CHECK**：期望方块是 `FallingBlock` 且下方 `FallingBlock.isFree` → 返回 `worldBlocked`（本格冷却，等下方变化被邻居更新唤醒，不热重试）。
2. **选面** `action.getValidSide(level, pos)`：见 §3.4。失败 → `failure`（仅本格，不影响其它格）。
3. **所需物品** `action.getRequiredItems(requiredBlock)`：默认就是该方块物品。
4. **材料路由（仓库）**：`VoidWarehousePlacementPolicy.route(...)` 决定 DIRECT（直接从虚空仓库放）/ INVENTORY（走背包）/ MATERIAL_UNAVAILABLE / WAIT。
5. **碰撞检查** `WaterPrintTask.collisionCheck(...)`（放水/冰等特例）。
6. **备料** `MaterialSelector.switchToItems(player, requiredItems, reserve, ...)`：把正确方块换到主手；失败则记录 `MissingMaterialTracker` 并发起材料请求。
7. **确定是否潜行** `getUseShift`：邻接方块是交互方块（箱子/工作台…）且不是点击动作 → 潜行，防误开 GUI。
8. **入队点击** `action.queueAction(...)` → `ActionBroker` 发包（可支持 easy-place 协议、精确命中偏移、批量）。
9. **完成回调**：记录 `HudStats`、冷却 `CooldownUtils.setCooldown`、下落方块 `FallingPlacementTracker.mark`、签名牌等。

### 3.4 选面 `Action.getValidSide()`
`printer/action/Action.java:143`
- 默认面顺序：`UP, NORTH, SOUTH, EAST, WEST, DOWN`；若 `PRINT_SORT_SIDES` 且玩家存在，按「射线朝向」对候选面排序。
- 遍历面 `side`，取 `neighborPos = pos.relative(side)`：
  - `reachFrom != null` 时要求 `neighborPos` 在交互距离内；
  - `PrinterUtils.canBeClicked(world, neighborPos)`（点击位置有**碰撞箱轮廓**）且 `!BlockUtils.isReplaceable(neighborState)`；
  - 第一个满足的是 `firstValidSide`；若该邻块**非交互方块**且当前格可存活 → 直接返回它；否则继续找，最后兜底返回 `firstValidSide`。
- `PLACE_IN_AIR` 且不要求支撑 → 直接返回第一个面（配合服务端空中放置协议）。
- **mf 对齐**：`handlers/blocks.js` 的 `place_block(face='AUTO')` 已实现等价逻辑（`isUsableReference` + `isInteractiveBlock` 排序 + 垫块兜底），本引擎直接 `face='AUTO'` 复用。

### 3.5 排序 `SortedSchematicTargetQueue`
`handler/handlers/print/SortedSchematicTargetQueue.java`
- 关键：**按材料分组**（`materials` 记录 target→item，`activeGroup`、`missingGroups`、`materialArrivals`），
  让同一材料的格连续放，减少 `switchToItems` 换手；到达稳定分组（`stableGroups`）时优先批处理。
- 有 `MovingPrintWindow`（移动打印窗口，随玩家移动取子集）、`retryFences`（失败栅栏）、`excluded` 等。
- **mf 对齐**：本引擎 `_orderCandidates()` 采用「按 item 分组、组按数量降序、组内 y 升序再距离升序」，是最小可用版。

### 3.6 材料与补给（mod 的重量级部分）
- `MaterialSelector`：在背包/快捷栏里挑正确物品并换手（含 reserve 保留数量，避免把最后一组用光）。
- `MissingMaterialTracker` + `MaterialRequestCoordinator`：缺料时按 `PRINT_RESERVE_ITEMS` 逻辑请求。
- `integration/quickshulker/`（快捷潜影盒自动取放）、`integration/voidwarehouse/`（虚空仓库网络放置）、`integration/inventory/ChestTrackerAdapter`（箱子追踪）。
- **本次移植只内置「背包/快捷栏换手」，其余补给留给上层（见盲区 §8）。**

### 3.7 水 / 下落 / 基岩（本次不移植）
- `WaterPrintTask`：水+冰多阶段放水（先放冰再破冰造水）。
- `handler/handlers/bedrock/`：破基岩一整套（准入/候选规划/工具/容器/环境）。
- 这些属“高级周边”，核心放置跑通后再增量。

### 3.8 关键配置（`Configs.java`）
| 配置 | key | 含义 |
|---|---|---|
| `PLACE_INTERVAL` / `PLACE_COOLDOWN` | placeInterval / placeCooldown | 放置间隔/冷却（tick） |
| `PLACE_BLOCKS_PER_TICK` | placeBlocksPerTick | 每 tick 放置上限 |
| `FALLING_CHECK` | printFallingBlockCheck | 下落方块支撑检查 |
| `PRINT_SELECTION_TYPE` | printSelectionType | 选区模式 |
| `PLACE_IN_AIR` | placeInAir | 空中放置（需服务端支持） |
| `PRINT_SORT_TARGETS` / `PRINT_SORT_SIDES` | printSortTargets / printSortSides | 目标/面排序 |
| `PRINT_SKIP` / `PRINT_SKIP_LIST` | printSkip / printSkipList | 跳过某些方块 |
| `PRINT_FORCED_SNEAK` | printForcedSneak | 强制潜行放置 |
| `PRINT_RESERVE_ITEMS` / `PRINT_RESERVE_ITEM_COUNT` | printReserveItems / printReserveItemCount | 保留材料 |
| `QUICK_SHULKER` / `QUICK_SHULKER_MODE` | quickShulker / quickShulkerMode | 快捷潜影盒补给 |
| `PRINT_ICE_FOR_WATER` | printIceForWater | 放水流程 |

---

## 四、mf 移植映射表

| mod 概念 | mf 对应实现 | 状态 |
|---|---|---|
| 投影（WorldSchematic 的 requiredState） | `Python: ParsedProjection.layers` → 世界坐标 targets → 下发 | ✅ 本插件 |
| 世界当前状态（currentState） | `bot.blockAt(Vec3)`（读 name + getProperties） | ✅ 引擎 |
| 交互盒扫描 | `_collectCandidates()`（分区索引 + 半径过滤） | ✅ 引擎 |
| `Action.getValidSide` | `blocks.js place_block(face='AUTO')` | ✅ 已存在，复用 |
| `FALLING_CHECK` | 引擎 `_placeOne` 里按**期望方块**判下落 + 下方空/液 → 冷却 | ✅ 本引擎 |
| `MaterialSelector.switchToItems` | `inventory.js select_hotbar_item` | ✅ 复用 |
| `SortedSchematicTargetQueue`（材料分组） | `_orderCandidates()`（item 分组 + y/距离排序） | ✅ 精简版 |
| 冷却/失败退避 | `_cooldowns` / `_itemCooldowns` / `_failCount` | ✅ 本引擎 |
| 校验（期望状态回读） | `_verify()` 读世界匹配 name(+state 子集) | ✅ 本引擎 |
| QuickShulker / VoidWarehouse / ChestTracker | 未移植（留回调/上层） | ⏳ 后续 |
| 水 / 破基岩 | 未移植 | ⏳ 后续 |
| 玩家移动 | `autoAdvance` 启发式 or 上层协调 | ⚠️ 有限（见盲区） |

---

## 五、mf 打印机插件实现（本次交付）

### 5.1 文件与职责
```
mineflayer-bots/
  printer/
    schematic.js            任务模型：PrinterJob（targets/bounds）、坐标键、下落方块判定
    printer_engine.js       打印引擎：扫描/排序/单格执行/校验/冷却/自动靠近/进度
    printer_engine.test.js  引擎级单测（5 用例，假 bot/假世界）
    printer_handler.test.js 适配层+引擎集成测试（分块下发→启动→完成→事件）
  handlers/
    printer.js              WS 方法适配层（printer_load_job/start/pause/resume/stop/status/config/unload）
  mineflayer_bot.js         已接入：创建打印机 handler、注册方法、断线时 cleanup
backend/src/vmtools_next/
  adapters/mineflayer/protocol.py         新增 printer_* 方法与事件常量
  adapters/mineflayer/mineflayer_client.py 新增 printer_load_job/start/... 客户端方法
  plugins/builtin/printer.py              插件：解析 .litematic→分块下发→启停→订阅进度
```
（文档：`vmtools-next/docs/dev/litematica-printer-拆解与mf打印机插件方案-2026-12-08.md`）

### 5.2 数据流
```
用户/API 触发 printer 插件 start_print(bot_id, litematic_path, origin)
   → LitematicaParser.parse_file()  得到 ParsedProjection.layers（0-based 相对坐标）
   → 每条 (rx,ry,rz,block_state) 加 origin 转世界坐标，拆 state 属性 → targets[]
   → 按 chunk_size 分块 client.printer_load_job(begin/append/commit)  ← WS→Node
   → Node: PrinterJob.addTargets → finalize → PrinterEngine.loadJob
   → client.printer_start → 引擎后台循环：
        _collectCandidates（半径内、非冷却、world≠required）
        → _orderCandidates（材料分组）
        → _placeOne（下落检查→备料→place_block(AUTO)→校验→完成/冷却）
        → 事件 printer_progress/completed/missing_material 广播 → Python 插件 on_event
```

### 5.3 WS 方法
| 方法 | 参数 | 说明 |
|---|---|---|
| `printer_load_job` | `{name, targets, begin?, append?, commit?, config?}` | 分块载入；`commit=true` 才生效 |
| `printer_start` | `{config?}` | 后台启动（内含开始对账） |
| `printer_pause` / `printer_resume` / `printer_stop` | `{}` | 控制 |
| `printer_status` | `{}` | `{jobId,state,total,done,remaining,failed,missing,bounds,ratePerSec,...}` |
| `printer_config` | `{config}` | 运行时改配置（部分生效） |
| `printer_unload` | `{}` | 卸载任务 |

### 5.4 引擎配置项（`DEFAULT_OPTIONS`）
`range`（默认 4）、`blocksPerTick`（8）、`tickIntervalMs`（50）、`verify`（true）、`verifyDelayMs`（120）、`skipExisting`（true，断点续建）、`reconcileOnStart`（true）、`autoAdvance`（false）、`missingCooldownMs`（4000）等。

### 5.5 使用
1. 后端插件页启用 `printer`，填 `bot_id`、`litematic_path`、`origin{x,y,z}`、`range` 等；
2. 调 `start_print(bot_id=..., litematic_path=..., origin=...)`（或 `start_on_bot_ready=true` 让 bot 上线自动开）；
3. `printer_status()` 查进度；`stop_print()` 停。

### 5.6 本轮增量（Round 2：REST 控制面 + 就近容器补给）
- **REST 控制面**（`backend/src/vmtools_next/api/routers/printer.py`，已在 `main.py` 注册）：
  | 路由 | 说明 |
  |---|---|
  | `GET  /api/printer/status?bot_id=` | 查进度/状态 |
  | `POST /api/printer/start` | `{bot_id?, litematic_path?, origin?, engine_config?}` 解析投影并启动 |
  | `POST /api/printer/stop` / `pause` / `resume` | 控制 |
  （需 admin；依赖 `printer` 插件已加载并启用）
- **就地容器补给**：引擎新增 `supplyContainers:[{x,y,z}]` 选项；缺料时 `resolveMissing` 会依次
  `open_container_at` → `get_container_snapshot` → 找到该物品 → `withdraw_container_item(64)` → 关闭，
  成功后自动续放。插件配置项 `supply_containers` 会映射到引擎 `supplyContainers`。
  （这是「就近容器」最小实现；仓库/潜影盒级补给仍建议复用地图画的 `ShulkerRestocker`。）

### 5.7 本轮增量（Round 3：连续建造协调器）
- **问题**：引擎只在「当前站位半径内」放，不会自己走 → 只能放一圈。
- **方案**：新增 `backend/src/vmtools_next/core/printer_coordinator.py`（`PrinterCoordinator`）：
  - 把目标按「覆盖锚点」做**贪心覆盖规划**：对建造范围按网格生成候选锚点（脚所在格必须脚下实心、身位可站、且不是待放目标），每个锚点覆盖其半径内（欧氏距离 ≤ range）的所有目标；贪心选覆盖未完成目标最多的锚点直到全覆盖。
  - **执行**：依次 `move_to` 每个锚点，驻留等引擎把范围内目标放完（`printer_status.remaining` 不再下降则换下一个），多趟兜底。
  - **诚实边界**：不做桥接/搭路/边放边踩/死亡复位；目标附近无立足点（整片实心平面且四周无立足）会被标 `unreachable`，此时应走地图画列式引擎。
- **接入**：插件新增配置 `use_coordinator`（默认 False）。开启后 `start_print` 会强制引擎 `autoAdvance=false`（移动交给协调器），并后台启动协调器。
- **两条路径怎么选**：
  - 墙/立面/立体结构/地面有立足点 → 用 `use_coordinator=true`（本协调器）。
  - 纯平面像素画/需桥接防坠 → 仍用 `core/map_art` 列式引擎（已成熟）。

### 5.8 本轮增量（Round 5：多 bot 分区并行接入）
- `printer` 插件 `start_print(..., bot_ids=[...])`：给出 **>1 个 bot** 时，用
  `partition_targets_rectangular(targets, n, axis="z")` 把目标按 **z 轴均分**给多台 bot，
  每台各自 `printer_load_job`（自己那一片）+ `printer_start` + 启动**各自的协调器** → 真正多 bot 并行。
  解析投影只做一次（复用同一份 targets）；每个 bot 只负责自己子集（引擎不会放别人的格）。
- REST：`POST /api/printer/start` 新增 `bot_ids: [...]`，自动走多 bot 路径；返回 `{bot_count, bots:[...]}`。
- **注意/边界**：多 bot 并行时相邻分区交界处可能两个 bot 站得较近、寻路互相挤占（不是重复放块，
  因为目标集不相交），建议在初始分区时于相邻段之间留 1 列间隙；且并发 bot 数受内存限制（见 `subagent` 之外的
  mf 进程内存），生产先 2~3 台灰度。

### 5.9 本轮增量（Round 6：状态敏感方块）
- 新增 `resolvePlacement(block, state)`（`schematic.js`）：按期望状态解析点击参考面——
  - **半砖 slab.type**：`bottom→UP`（点下方顶面）、`top→DOWN`（点上方底面）、`double→UP`（需两次，标注）；
  - **柱状 axis**：`y→UP`、`x→EAST`（点西邻东面）、`z→SOUTH`（点北邻南面）。
- 引擎 `_placeOne` 改为用解析出的 `face` 调 `place_block`（之前固定 `AUTO`）；`facing/rotation` 等**朝向类**不假装能精确控制，仍按 AUTO 放。
- **防死循环**：新增 `stateMismatchMax`（默认 4）——某格「方块名对了但状态一直不符」累计到上限即判 `failed(state_mismatch)`，不再无限重试；并广播 `printer_state_mismatch_failed` 事件。
- 引擎 `_readBlock` 兼容自注入 `readBlock` 的 `{name, props}` 返回（此前只认 `getProperties/properties`）。

### 5.10 本轮增量（Round 7：前端"打印任务"页 + REST 冒烟）
- 新增前端页面：`frontend/src/views/PrinterView.vue` + `frontend/src/api/printer.ts`；
  路由 `/printer`（名称"打印任务"，admin/site_admin），侧栏"管理"组新增入口。
  功能：填 Bot 实例 ID（多台逗号分隔→自动走 `bot_ids` 分区并行）、投影路径、原点、
  半径/每 tick 块数/协调器/校验；开始/暂停/继续/停止；进度条 + 已/剩/失败/缺料（每 1.5s 轮询 `/api/printer/status`）。
- 前端验证：`npx vue-tsc -b` 通过；`VITE_OUT_DIR=/tmp/... npx vite build` **✓ built**。
- **构建重要提醒（踩坑）**：`frontend/vite.config.ts` 的 `clean-static-assets` 插件在 build 时按
  `VITE_OUT_DIR || ../backend/static` 清 `assets`。**若只想验证打包千万别裸跑 `vite build --outDir /tmp`**
  （CLI `--outDir` 不改 `VITE_OUT_DIR`，会导致真实 `backend/static/assets` 被清空）。正确做法：
  `VITE_OUT_DIR=/tmp/xxx npx vite build`，或正式构建后按 §11.3 部署。
- REST 契约冒烟测试：`backend/tests/test_printer_router.py`（注入假插件管理器 + 覆盖鉴权），
  验证 status/start(单/多 bot 参数透传)/stop/pause/resume 与 403/404/503。

### 5.11 本轮增量（Round 8：一键实机验证脚本）
- 新增 `backend/scripts/printer/verify_printer.py`（纯标准库 HTTP），三子命令：
  - `gen --out …` 生成极小合法投影（默认 5×3×1 stone 墙，nbtlib 写 NBT+gzip）；
  - `validate --file …` 用项目解析器离线校验块数/尺寸；
  - `run --base-url … --token … --bot-id … --generate-auto --origin X Y Z` 走 REST 全流程并断言。
- 生成器已用解析器回读验证（15 块 / 尺寸 5×3×1 一致）；单测 `tests/test_printer_verify_script.py`。
- Runbook 增「§4.1 一键验证脚本 + 期望结果核对清单」。

### 5.12 本轮增量（Round 9：跳过 / 先挖后放）
- 引擎新增两项（对齐 mod 的 `PRINT_SKIP` / `PRINT_REPLACE`）：
  - **跳过** `skipBlocks:[rootId…]`：命中这些方块的目标直接标 `skipped`（不放置、不算失败、不卡任务），
    状态里 `skipped` 计数、广播 `printer_target_skipped`；
  - **先挖后放** `allowReplace`（默认关，破坏性）：目标格是「错误实体方块」时先 `dig_block` 再放，
    `digDelayMs` 控制挖后等待。仅当当前既非空气也非液体且与目标不同才挖。
- 插件配置新增 `skip_blocks`（数组）/ `allow_replace`（布尔），映射到引擎 `skipBlocks`/`allowReplace`。
- 单测：T9（跳过不计失败）、T10（挖 dirt 后放 stone）。

### 5.13 本轮增量（Round 10：Socket.IO 实时进度）
- 后端：`printer` 插件 `on_event` 把 `printer_*` 事件（progress/completed/missing/error）**实时 emit 到 Socket.IO**（含 bot_id）。
- 前端：`PrinterView.vue` 用 `useSocketIO` 订阅 `printer_progress` / `printer_completed` 实时更新进度条，
  轮询降为 3s 兜底（socket 为主）；仅接受当前关注 bot 的事件。
- 单测：`test_printer_plugin_flow.py::test_printer_event_emits_socketio`（monkeypatch sio.emit 断言）。

### 5.14 本轮增量（Round 11：解耦层单测 + 使用说明）
- 新增 `printer/schematic.test.js`：`resolvePlacement`（半砖 bottom/top/double、柱状 x/y/z、朝向类→AUTO 实验性）、
  `PrinterJob`（增/覆盖/包围盒）、`normId`/`positionKey`/`isFallingBlockName`，共 10 用例。
- 新增使用说明：[printer-使用说明-2026-12-08.md](printer-使用说明-2026-12-08.md)（启用/配置/REST/前端/参数/排错/一键验证）。
- 另验证：真实 `create_app()` 已挂载 5 条 `/api/printer/*`（含在 201 条路由中）；不纳入 pytest（会创建 DB 有副作用）。

### 5.15 本轮增量（Round 12：前端正式构建产物）
- 执行 `npm run build` 正式构建到 `backend/static`，把「打印任务」页打进可部署产物：
  - 产物含 `PrinterView-*.js` / `PrinterView-*.css`；`assets` 96→98；`index.html` 指向新入口 `index-*.js`；
  - **`item-icons` 仍 1231、`lixiangxiang` 保留**（clean 插件只清 assets，不误删非构建产物）。
- 说明：这只是"构建产物就位"；**真正上线仍需按 DEPLOY §11.3 只把 `assets/`+`index.html` 同步到生产**（需确认部署时机）。

---

## 六、验证证据（本次已执行）
- `node --check`：`schematic.js` / `printer_engine.js` / `handlers/printer.js` / `mineflayer_bot.js` / 两个测试文件 全部 OK。
- `node printer/printer_engine.test.js`：**5/5 通过**（基本打印+对账跳过、材料分组、下落方块无支撑/有支撑、缺料冷却、包围盒+完成事件）。
- `node printer/printer_handler.test.js`：**通过**（分块下发 + 启动 + 完成 + 事件）。
- `python -m py_compile` + 导入：`protocol.py` / `mineflayer_client.py` / `printer.py` 全部 OK；插件实例化 + `apply_config` + `_split_block_state` 正常。
- 模块冒烟：`require('./printer/printer_engine')`、`require('./handlers/printer')`、`require('./mineflayer_bot')` 均正常。

### Round 2 追加验证
- `node printer/printer_handler.test.js`：**2/2 通过**（① 分块下发+启动+完成+事件　② 缺料→就近容器补给→成功放置）。
- `py_compile`：`api/routers/printer.py`、`main.py`、`plugins/builtin/printer.py`、`protocol.py`、`mineflayer_client.py` 全部 OK。
- 路由：`printer_router` 已定义 5 条 `/api/printer/*`；带临时 `VMT_SERVER__SECRET_KEY` 导入 `main` 成功，且 `create_app` 源码含 `printer_router`（确认已注册）。

### Round 3 追加验证
- `py_compile`：`core/printer_coordinator.py`、`plugins/builtin/printer.py` 及两个测试文件 OK。
- `pytest tests/test_printer_coordinator.py tests/test_printer_plugin_flow.py -q` → **5 passed**：
  - 协调器：覆盖规划+移动+完成；悬空目标识别为 unreachable；空目标。
  - 插件流程：分块下发(begin/commit)、目标加 origin 转世界坐标、`use_coordinator` 时强制 `autoAdvance=false`、`printer_start` 调用、协调器后台任务创建与结束。

### Round 4 追加验证（跨语言 + 多 bot 工具 + Runbook）
- **跨语言 WS 端到端**：`backend/tests/test_printer_ws_e2e.py` + `mineflayer-bots/printer/printer_ws_test_server.js`：
  用真实 `createPrinterHandlers`（假 bot/假世界）+ 生产同款 `MineflayerBridgeClient`，经**真实 WebSocket 桥**
  `printer_load_job → printer_start → printer_status` 建一面 3×2 墙，断言 `done==total`、`remaining==0`、世界方块确实被放置 → **通过**。
  这是最接近“在服务器实现打印”的离线验证（跨了 Python↔Node 边界）。
- **多 bot 分区工具**：`partition_targets_rectangular(targets, n, axis)` + 单测（2 段不重叠、并集等于全集、单 worker 原样、空集）→ 通过。
- **实机 Runbook**：[printer-实机验证Runbook-2026-12-08.md](printer-实机验证Runbook-2026-12-08.md)（部署/配置/启动/观测点/回滚/排查/调参）。

### Round 6 追加验证（状态敏感方块）
- `node printer/printer_engine.test.js` → **8/8 通过**：新增
  - T6 半砖 `type=top` → 引擎用 `DOWN` 面放置且状态匹配；
  - T7 原木 `axis=x` → 引擎用 `EAST` 面放置且状态匹配；
  - T8 状态永远不符 → 达 `stateMismatchMax` 判 `failed`，**不死循环**。
- 其余回归：`printer_handler.test.js` **2/2**；Python `test_printer_coordinator + plugin_flow + ws_e2e` **8 passed**。

### Round 7 追加验证（前端 + REST 契约）
- 前端：`vue-tsc -b` 通过；`VITE_OUT_DIR=/tmp/... vite build` ✓ built（真实 `backend/static` 未被清）。
- `pytest tests/test_printer_router.py -q` → **7 passed**（status/start 单&多 bot 参数透传 / stop/pause/resume / 403 / 404 / 503）。

### Round 8 追加验证（一键验证脚本）
- `pytest tests/test_printer_verify_script.py -q` → **2 passed**（生成 5×3 墙→解析器回读 15 块/尺寸一致；换材质/尺寸再验）。
- `verify_printer.py gen` / `validate` 子命令实跑通过（输出 15 块、尺寸 [5,3,1]）。

### Round 9 追加验证（跳过 / 先挖后放）
- `node printer/printer_engine.test.js` → **10/10**（新增 T9 skipBlocks 跳过不计失败、T10 allowReplace 先挖 dirt 再放 stone）。
- 回归：`printer_handler.test.js` 2/2；Python 全部打印机测试 **17 passed**。

### Round 10 追加验证（Socket.IO 实时进度）
- `pytest tests/test_printer_plugin_flow.py` → **4 passed**（含 socket emit 断言）；全套 Python 打印机测试 **18 passed**。
- 前端：`vue-tsc -b` 通过；`VITE_OUT_DIR=/tmp/... vite build` ✓ built；真实 `backend/static` 未被清。

### Round 11 追加验证（解耦层单测）
- `node printer/schematic.test.js` → **10/10**（resolvePlacement/任务模型/归一化）。
- 全量回归：Node 引擎 10/10、适配 2/2；Python **18 passed**。

### Round 12 追加验证（前端正式构建）
- `npm run build` ✓ built；产物含 `PrinterView-*.js/.css`；`assets` 96→98；`index.html` 指向新入口。
- 完整性：`item-icons=1231`、`lixiangxiang` 保留。

> ⚠️ 以上为**离线/模拟**验证。真实服务器端到端（连服放置、服务端反作弊、Via 协议）尚需在实机验证，见盲区 §8。

---

## 七、与地图画引擎的关系
- 现有地图画（`core/map_art/`，Python `BotRuntime`）是**2D 像素画专用**、Python 驱动、逐 row 移动+放置+对账+补给，非常成熟。
- 本打印机是**通用 3D 投影**、mf in-process 引擎，二者**并行不冲突**：地图画继续走原引擎；通用投影建造（任意 .litematic）走本打印机。
- 若要把地图画也切到本引擎，需补「材料补给 + 站位/搭路 + 断点续建落库」，不建议短期替换（见 §8）。

---

## 八、盲区 / 风险 / 更优建议（重点）

> 按用户要求，主动指出逻辑漏洞、边界情况与更优方案。

1. **移动/站位（已做“覆盖锚点协调器”，仍非通用寻路）**
   - 已新增 `PrinterCoordinator`：把 bot 依次挪到覆盖锚点，适用于**有立足点**的结构（墙/立面/立体件/地面结构）。
   - **仍不做**：桥接防坠（边放边踩）、搭路、悬空补块、死亡 `/back` 复位、卡墙自救。
   - **整片实心平面**（四周无立足点、需从边缘桥接推进）→ 本协调器会把目标标为不可达；**应改用 `core/map_art` 列式引擎**（它已内置“连接条+边放边踩+死亡复位”）。
   - **建议**：通用 3D 建造的最终方案是「协调器 + 复用 runtime 的 `_stand_solid/_move_to_step` 与搭路」，或长期移植 baritone build；本轮机只能算“可用的第一版”。

2. **材料补给（已做“就近容器”，仍缺仓库级）**
   - 已内置 `supplyContainers`：缺料时自动打开配置的容器取一组（`withdraw_container_item`）再续放。
   - 但仍**不做**“找到最近装该物品的容器/仓库/潜影盒”的智能路由，也未对接地图画的 `ShulkerRestocker` 与传送点仓库。
   - **建议**：生产上把 `supplyContainers` 配成建造点旁的补给箱；大工程接仓库链。

3. **方块状态精确匹配（已做确定性解析，朝向类仍受限）**
   - 已实现 `resolvePlacement`：半砖上下、柱状 axis 通过选择点击面**确定性**放对（引擎已用它选面）。
   - **限**：`top` 半砖需上方存在参考块，否则放不出（会被判 `state_mismatch` 失败，不死循环）；楼梯/朝向/告示依赖玩家朝向，**未精确控制**（标实验性）。
   - **建议**：精确命中偏移/朝向需接 mod 的 `hitModifier`+朝向控制并实机校准；短期可让投影避免强朝向或施工后人工修。

4. **服务端可达性与反作弊**
   - 放置受服务端交互距离/朝向校验；Via 翻译客户端（26.3 服务器 + 26.1 数据）下偶发包解析问题。
   - `PLACE_IN_AIR`（空中放置）依赖服务端协议支持，本引擎**未启用**该协议，一律走“点邻面”。
   - **建议**：实机先用小投影（几十~几百块）验证服务端是否接受；再逐步放量。

5. **大投影的数据通道**
   - 分块下发（`chunk_size`）阈值要按 WS 单帧上限（历史 64MB）与内存权衡；47 万块级别全量常驻 Node 内存是有压力的。
   - **建议**：超大工程按「区域/层」分批下发与执行，或引擎端流式读取（后续优化）。

6. **并发/多 bot**
   - 本引擎是**单 bot 单任务**；多 bot 并行建造需上层协调（分区）否则互相踩格/重复放。
   - **建议**：多 bot 场景由协调器按区域切分、各自 `printer_load_job` 子集。

7. **断点续建 / 持久化**
   - 引擎有 `skipExisting` + `reconcileOnStart`（对账跳过已符合格），但**进度不落库**；进程重启后需调用方重新下发同一投影（对账会自动跳过已完成部分）。
   - **建议**：需要“暂停续建/进度看板”时，把 targets 与已完成情况落 `map_art_task_progress` 类似的表。

8. **校验的时序性**
   - 放置后 120ms 读世界可能仍滞后（服务端回包）；`verifyMaxAttempts=2` 兜底。极慢服/高延迟下可能“误判未放上 → 重复放”。
   - **建议**：实机调 `verifyDelayMs`；或改用服务端 `blockUpdate` 事件确认。

9. **安全/权限**
   - 打印机等于“替玩家大量改方块”，**仅对有权限的建造区使用**；生产上应限制为 admin/site_admin 触发，避免误操作破坏主城。

---

## 九、后续路线（建议顺序）
1. **实机小投影验证**（10×10×5 以内），确认选面/放置/校验/服务端接受 → 调参（verifyDelay、blocksPerTick、range）。
2. **接入移动协调器**（复用地图画 runtime 的 move/stand/搭路/死亡恢复），跑通“整片平地/多层”。
3. **接补给链**（仓库/潜影盒），解决缺料卡住。
4. **状态敏感方块**（楼梯/半砖/朝向）的放置端支持。
5. **前端打印页 / REST 路由**（任务创建、上传 .litematic、进度看板、暂停/继续/停止）。
6. **多 bot 分区并行** + 进度落库续建。
7. （可选）水/破基岩等高级能力按需移植。
