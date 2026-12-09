# UMPK 项目拆解 与 mfbot 寻路优化（2026-12-08）

> 面向：VMTools-Web（vmtools-next）mineflayer 引擎（mfbot）自动化建造/物流/补货
> 目标：把 UMPK 项目 clone 为前置参考项目，拆解其代码结构与功能逻辑，重点**参考其寻路子系统**优化我们 mfbot 的寻路，其余有更优实现的地方一并记录。
> 结论先行：**UMPK 是 .NET 10 的 C# 库，无法直接作为 Node.js mfbot 的依赖，只能做「算法移植 / 设计借鉴」**。本次已把 UMPK 寻路核心（A* 减小键堆、八角可采纳启发、真实 tick 代价、下落表与落地安全、疾跑跳/助跑判定、最佳部分路径）**逐项移植进 `mineflayer-bots/baritone-path/`**，并配套完整单测（全绿）。真实「控制键 → 服务器位移」行为仍需实机验证（见 §7）。

---

## 0. 需求审视：先指出盲区（不盲从）

你的需求里存在几处需要先厘清的地方，直接影响「优化」该怎么做，先讲清楚再动手：

1. **UMPK 不能直接当依赖。「把 UMPK clone 下来当项目的前置项目」要理解为「作为参考实现（源码级学习/移植）」，而不是 `npm install` 或运行时依赖。**
   - UMPK 是 C#/.NET 10 库（`Umpk.Pathfinding`、`Umpk.Physics`），我们的 mfbot 是 Node.js + mineflayer。跨语言运行时不兼容。
   - 因此本次是**算法移植**：把 UMPK 里被实测标定过的常量、可行性判定、A* 结构，用 JS 重写进我们自己的 `baritone-path`。

2. **我们项目其实有「两套」寻路，优化必须分清对象。**
   - ① `mineflayer-pathfinder` 插件（`pathfinder_setup.js` + `handlers/movement.js:move_to`，GoalNear/GoalNearXZ）；
   - ② 自研 `baritone-path/`（`pathfinder.js:pathTo` → `astar.js` + `moves.js` + `world.js` + `executor.js`），由 `baritone_move` 调用。
   - 生产调用链（`core/map_art/runtime.py:_move_to`）是**先用 baritone 自研寻路，失败再回退 mineflayer-pathfinder**。所以自研 `baritone-path` 才是「我们自己的代码」，也是本次重点；`mineflayer-pathfinder` 只做参数级安全收紧。

3. **UMPK 的「寻路」和它的「物理引擎」是两件事，物理引擎不能整体移植。**
   - UMPK 用自研 `PlayerPhysics`（逐 tick 模拟碰撞/摩擦/水/气泡柱/活塞…）来**预演**落点（`PhysicsSimulator.PredictLanding`）。我们 mfbot 的物理是 mineflayer（已打 `minecraft-data 3.119` + tick_end 补丁），无法替换。
   - 能移植的是**物理常量与结论**（重力 0.08、阻力 0.98、跳跃初速 0.42、跳跃顶点≈1.25 格、安全下落 3 格、疾跑速度 5.612 m/s 等），用于把 A* 的「代价」和「跳跃/下落可行性」算准，而不是把物理引擎搬过来。

4. **对地图画这种「平地逐格建造」场景，A\* 绝对速度不是主要瓶颈，真正痛点是「规划出来的路径执行不了」。**
   - 旧 `baritone-path` 的 `moves.js` 对爬升/跳跃/下落只做「方块挡不挡路」的粗判定，不建模跳跃极限距离、助跑、下落伤害。结果是：**路径看着能到，执行时跳不过去 / 从高处掉下去摔死 / 卡住 → 整次 move_to 失败 → 上层频繁传送或蹲搭**。
   - 所以本次优化的第一优先级是「**规划可行性 = 执行可行性**」，第二才是搜索性能（减小键堆、键打包、去掉垂直启发）。

5. **必须承认一个验证边界：本环境没有可用的真实 Minecraft 服务器连接。**
   - 我可以且已经用「纯 mock 世界」验证 A* 的正确性/安全性/性能（可复现、可回归）；但「控制键驱动 mineflayer 真实位移」这一段只能实机验证。报告 §7 明确列出这一边界与后续验收步骤，不夸大为「已实机跑通」。

---

## 1. UMPK 项目结构与模块职责

clone 位置：`前置项目/UMPK`（commit `a1e743b`，merge PR #9 `refactor/client-memory`）。

### 1.1 顶层结构

```
前置项目/UMPK/
├── src/
│   ├── Umpk.Core / Umpk.Nbt / Umpk.Text        # 协议无关基础（模型、NBT、文本）
│   ├── Umpk.Game                              # 方块/实体/背包/物品/计分板等游戏模型
│   ├── Umpk.Data.Java / Umpk.Data.Lang        # 生成的协议数据与语言表（50 个协议 47~777）
│   ├── Umpk.Protocol.Java                     # 帧编解码、登录/配置/Play 阶段
│   ├── Umpk.Physics        ★                  # 逐 tick 玩家物理模拟
│   ├── Umpk.Pathfinding    ★                  # A* 寻路 + 执行
│   ├── Umpk.Client / Umpk.Auth / Umpk.Realms / Umpk.Commands
│   ├── Umpk.Server / Umpk.Proxy               # 保留空项目（未实现）
├── tests/                                     # 单测 + 集成测试（含 Pathfinding/Physics 测试）
├── samples/                                   # 示例（MinimalBot/PhysicsWalk/ConnectedBot…）
├── fixtures/ data/ tools/                     # 抓包/数据集/代码生成工具
└── docs/ engineering/ .skills/                # 文档/工程门禁/技能
```

### 1.2 与「寻路优化」直接相关的两个工程

| 工程 | 文件数/行数（约） | 职责 |
|---|---|---|
| `Umpk.Pathfinding` | Core 3211 行 + Moves 4096 行 + Execution 3613 行 | A* 搜索、移动族（Moves）、目标（Goals）、执行器（Execution Templates） |
| `Umpk.Physics` | 3100 行（`PlayerPhysics.cs` 单体 1573 行） | 逐 tick 物理模拟：重力/阻力/摩擦/水/岩浆/气泡柱/活塞/脚手架/细雪，并提供 `PredictLanding` 落点预演 |

---

## 2. 寻路子系统拆解（本次学习的核心）

### 2.1 A* 搜索（`Core/AStarPathFinder.cs`）

- **加权 A\*（Weighted A\*）+ 确定性**：开放集用二叉最小堆，比较键 `(F, H)`（F 相同比 H），时间源注入 `TimeProvider`、节点预算确定性，保证「同输入必出同路径」。
- **节点键四维打包**：`NodeKey = (packedPosition, EntryPreparation, AirBand, Lateral)` —— 位置外还带「助跑准备状态 / 氧气缺口档 / 身体在格内偏移」。绝大多数干地搜索后三维恒为默认值，所以对普通地形退化为纯 3D 键。
- **位置打包**：`Pack(x,y,z)` 用 26 位 x + 26 位 z + 12 位 y 塞进一个 `long`，`Dictionary<NodeKey,PathNode>` 探测快。
- **最佳部分路径**：即使超时/超节点/区块未加载，也返回「按 `H + 0.5*G` 评分最优」的前缀节点重建的路径（`PathStatus.Partial`），而不是直接失败。
- **超时检查**：每 1024 个节点读一次注入时钟（避免热路径读时钟）。
- **交互代价**：门/活板门/栅栏门需要交互的边，额外计 `InteractLatency=10 tick`（只在进入时收，走出免费）。
- **可采纳性铁律**：目标启发 `GoalBlock.DistanceHeuristic` 用**八角距离 × 疾跑单格成本**，且**故意不含垂直项**（垂直步进可被「走」以平地费率覆盖，加垂直项会高估、让 A\* 提前关闭节点）。

### 2.2 代价模型（`Core/ActionCosts.cs`，单位 tick）

| 常量 | 值 | 含义 |
|---|---|---|
| `WalkOneBlock` | `20/4.317 ≈ 4.633` | 步行 1 格 |
| `SprintOneBlock` | `20/5.612 ≈ 3.564` | 疾跑 1 格（**启发函数的每格价**） |
| `SneakOneBlock` | `20/1.3 ≈ 15.38` | 潜行 1 格（暂无消费方） |
| `SwimOneBlock` | `20/2.2 ≈ 9.09` | 游泳 1 格 |
| `LadderUp/Down` | `8.51 / 6.67` | 爬梯上/下 |
| `WalkOffBlock` | `WalkOneBlock*0.8` | 走出边缘 |
| `JumpPenalty` | `2.0` | 起跳附加 |
| `InteractLatency` | `10.0` | 一次门交互 |
| `SqueezeMultiplier` | `3.0` | 竹子挤缝 |
| `FallCost(n)` | **逐 tick 积分表** | `v+=0.08; v*=0.98; d+=v` 直到越过 n 格；下落 1 格≈5 tick、2 格≈7 tick、3 格≈8~9 tick |

> 关键：`FallCost` 是**用与游戏一致的积分模型预计算**的表，不是拍脑袋线性值。所以「下落」在 UMPK 里比「走一格」便宜得多，A* 会正确地倾向于走下落台阶而非绕远。

### 2.3 目标（`Goals/`）

`IGoal = IsInGoal(pos) + Heuristic(pos)`；提供 `GoalBlock`（精确格）、`GoalNear`、`GoalXZ`、`GoalComposite`、`EntityGoal`。启发为八角距离（见 2.1）。

### 2.4 移动族（`Moves/`）

- **统一跳跃族 `MoveJump` + `JumpDescriptor`**：四种 flavor `Walk / Step / SprintJump / Sidewall`，所有几何由 descriptor 派生，A* 枚举 descriptor 而不是硬编码子类。
- **`JumpFeasibility`（780 行）**：按「真实跳跃弧」判定——疾跑跳极限水平距离分档：**上坡 3 格、平/下坡 5 格**（对角线用最大轴，平 4）；`CanTakeOffForAJump` 拒绝灵魂沙/蜂蜜块（速度 0.4）起跳、拒绝悬挂/液体起跳；起跳格上方必须有 2 格空间。
- **`ParkourFeasibility`（295 行）**：**助跑判定**——超过「冷启动可达距离」（上坡 2.5 / 下坡 3.3 / 平 3.2）的长跳，需要起跳点后方 1~2 格地面可站；对角线可达距离按 `|dx|+|dz|` 计（不是直线）。
- **`MoveDescend`（195 行）/`MoveFall`（137 行）/`MoveSprintDescend`（150 行）**：向下扫描落点，支持**落水**（`MaxFallHeightIntoWater=20`）、**半空抓梯**（≤11 格）、**落地伤害门控**（普通地面 >3 格拒绝；粘液块任意高度 0 伤害；干草块 0.2 倍）。`MoveSprintDescend` 是「疾跑跳下 2 格外 + 落 1~3 格」。
- **`MoveHelper`（952 行）**：`CanWalkOn / CanWalkThrough / CanLandOn / IsWalkedStep / IsHazard / 台阶高度 / 半格支撑 / 门交互` 等最热判定。
- **`MoveSwim*`**：水体移动（水面/水下/竖直/出水）。

### 2.5 物理（`Umpk.Physics`）

- `PhysicsConstants`：玩家宽 0.6、站高 1.8；重力 0.08、`DragY 0.98`、水平摩擦基 `0.91`；跳跃初速 `0.42`、跳跃顶点≈1.25 格；台阶高 0.6；水阻尼 0.8/0.9、水中下沉 40 tick/格、气泡柱上升 2.28571 tick/格…
- `PhysicsSimulator.PredictLanding`：`PlayerPhysics.Step` 逐 tick 前推 `MovementInput`，直到 `OnGround`，给出落点——这是「跳跃/下落可达性」的**真值来源**（MoveFeasibility 里很多常数是对着它实测出来的）。

### 2.6 执行（`Execution/`，3613 行）

- `PathExecutor` + `PathSegmentBuilder` + 各 `*Template`（Walk/Ascend/Descend/SprintJump/Fall/Swim/Climb）：把 A* 的「格子级路径」转成「带 tick 预算的移动段」，每段有制动/过渡（`TransitionBrakingPlanner`）、站立控制（`StationController`）、执行观测（`IPathExecutionObserver`）。
- 核心思想：**A* 只负责「格到格」可行性；执行模板负责「怎么按键、按多久、何时刹车」**，两者共享同一套几何/成本模型，避免「算得能走、执行走不出」。

---

## 3. 我们项目 mfbot 寻路现状与痛点

### 3.1 现状（改造前）

| 文件 | 作用 | 主要问题 |
|---|---|---|
| `baritone-path/astar.js` | A*（二叉堆 + 24 静态 Move） | ① 启发 `(横向+纵向)*20` 高估、未用疾跑下限；② 重复入堆（"堆不更新，简化：重新压入"）→ 同一格反复展开、堆膨胀；③ 无部分路径（超预算直接 null）；④ 字符串键 `"x,y,z"`；⑤ 循环内不查超时 |
| `baritone-path/moves.js` | 24 静态移动 | ① 跳跃只查「挡不挡路」，**不建模跳跃极限/助跑/对角线肩位**；② 下落只有 1 格固定 `DESCEND`，**无下落表、无落地伤害模型** → 可能规划跳崖摔死；③ 无落水处理 |
| `baritone-path/world.js` | 方块分类/可走判定 | 未加载块 `canWalkThrough=true`（乐观）；无落水/落地/危险方块的细分 |
| `baritone-path/executor.js` | 控制键执行 | ① 疾跑跳「到落点 2 格内才跳」→ 起跳过晚、跳不过空隙；② 下落类与普通走同处理，无「落地等待」；③ 单段失败即上报 |
| `baritone-path/pathfinder.js` | 对外接口 | 单段失败=整体失败；无重规划；部分路径丢弃 |
| `pathfinder_setup.js` | mineflayer-pathfinder 配置 | `maxDropDown=4`（4 格会掉 1 心），未利用「落水不受伤」 |

### 3.2 生产调用链（证明改造会真正生效）

`core/map_art/runtime.py:_move_to()` → 先 `mcp.baritone_move(...)`（走我们的 `pathfinder.pathTo`）→ 失败回退 `mcp.move_to(...)`（mineflayer-pathfinder）→ 再失败 `scaffold_to` 蹲搭。`plugins/builtin/auto_sleep.py`、`handlers/sleep.js` 也直接调 `pathTo`。

---

## 4. 优化方案与实现映射

> 原则：**不删旧能力、接口向后兼容、算法对标 UMPK、全中文注释、可直接运行**。

| # | 优化点 | 参考 UMPK | 落地文件 | 效果 |
|---|---|---|---|---|
| 1 | 开放集改「减小键堆」（F,H,seq 确定性 tie-break） | `BinaryHeapOpenSet` | 新增 `hashHeap.js` | 同一格不再重复入堆，热格只展开一次；复杂地形搜索量显著下降 |
| 2 | 启发改正八角距离 + 疾跑速度、**去垂直项** | `GoalBlock.DistanceHeuristic` | `astar.js` | 严格可采纳，搜索更聚焦，纯爬升地形不瞎展开 |
| 3 | 位置键打包成 Number（20+20+12 位，越界回退字符串） | `PathNode.Pack` | `astar.js` | Map 键更快更省内存 |
| 4 | **最佳部分路径** + 搜索内超时（每 1024 节点） | `AStarPathFinder.Calculate` | `astar.js` | 超时/超节点/区块缺失时返回可执行前缀，不再直接 no_path |
| 5 | 代价单位统一 tick + **下落积分表** + 落地伤害模型 | `ActionCosts` / `FallDamageModel` | 新增 `costs.js` | 下落/落地代价贴近真实；超 3 格实心地面禁止（防摔死）；落水 ≤20 格允许 |
| 6 | 移动族改 expander（支持动态落点：下落/走下悬崖扫描） | `Moves/*`、`MoveDescend/MoveFall` | `moves.js` | 支持多格下坡/落水；旧固定 1 格 DESCEND 无法表达 |
| 7 | 疾跑跳极限距离 + 冷启动/助跑 + 起跳地板 + 对角线肩位 | `JumpFeasibility`/`ParkourFeasibility` | 新增 `physics.js` + `moves.js` | 不再规划「跳不过去」的路径 |
| 8 | 世界模型：未加载保守不可穿、落水/落地/危险方块细分 | `MoveHelper` | `world.js` | 避免空 chunk 踩空、避免跳进岩浆/仙人掌 |
| 9 | 执行器：疾跑跳连续小跳、下落类等待落地、按类超时 | `Execution/Templates` | `executor.js` | 修复「跳不过空隙」「下落类当走处理」 |
| 10 | 对外接口：失败/部分路径**重规划**（≤maxReplans） | `MaxReplans=5` | `pathfinder.js` | 偶发卡顿不再整次失败，降低传送/蹲搭触发率 |
| 11 | mineflayer-pathfinder：`maxDropDown=3` + 落水不设限 | `FallDamageModel` / `MaxFallHeightIntoWater` | `pathfinder_setup.js` | 安全下落口径与 UMPK 一致 |

### 4.1 与 UMPK 有意「保守偏离」的地方（诚实记录）

- **疾跑跳水平距离上限取 3（UMPK 允许平/下坡 5）**：地图画是「逐格建造」，长距疾跑跳易冲过头/错位，保守优先；需要跨更大空隙再由上层蹲搭。
- **不生成「上跳跨空隙」移动族**：多格上跳风险高且与简单 ASCEND 竞争，用 ASCEND（1 格台阶）+ 水平 PARKOUR 已够。
- **PILLAR（搭柱）默认不进 A* 图**：开阔/平台上无条件生成 PILLAR 会让 A* 向天空无限「搭柱上升」浪费预算；需要垫方块走上层 `scaffold_to` 兜底（保留实现，`allowPillar:true` 可开）。
- **不做起点「悬空向下重定位」**：生产 Via 不推 blockUpdate、客户端可能读到旧 air（交接文档记录），盲目下移起点会算错。保留「脚格被占但头可穿则 +1」的安全修正。
- **落水后不实现完整 SWIM 移动族**：本次只实现「落水安全」与「不淹死」的落点判定；长距离水体寻路仍由 mineflayer-pathfinder 回退。（UMPK 有完整 swim，后续可参考，见 §8）

---

## 5. 代码变更清单（全部中文注释、可直接运行）

新增：
- `mineflayer-bots/baritone-path/costs.js`（136 行）：tick 速度常量、下落积分表 `fallCost(n)`、落地伤害 `fallDamage`。
- `mineflayer-bots/baritone-path/physics.js`（139 行）：疾跑跳极限距离、助跑 `hasRunUp`、起跳资格 `canTakeOffForJump`、`parkourCost`。
- `mineflayer-bots/baritone-path/hashHeap.js`（94 行）：减小键二叉堆 `PathHeap`。
- `mineflayer-bots/baritone-path/test_um_pk_pathfinding.js`（219 行）：28 项寻路单测。
- `mineflayer-bots/baritone-path/test_executor_mock.js`（41 行）：执行器基础单测。

改写（向后兼容，导出名/签名保留）：
- `baritone-path/astar.js`（218 行）：`findPath(world,start,gx,gy,gz,maxOffset,maxNodes,opts)`，仍返回 movement 数组/null，附加 `.partial`。
- `baritone-path/moves.js`（340 行）：`allMoves(opts)` 返回 expander；保留 `COST_INF`。
- `baritone-path/world.js`（220 行）：保留 `World/classify/isLiquid`，新增 `isWater/canLandOn/nameAt` 等。
- `baritone-path/executor.js`（179 行）：`executeMovement/botFoot`，新增 `moveKind`。
- `baritone-path/pathfinder.js`（196 行）：`pathTo` 签名不变，新增重规划/部分路径/选项。
- `baritone-path/debug_astar.js`、`debug_ascend.js`：适配新 API。
- `pathfinder_setup.js`：`maxDropDown=3`、`infiniteLiquidDropdownDistance=true`。

> 未改动、也**不得**动：工作区里既有的 `mineflayer_bot.js`、`handlers/printer.js`、`printer/`、`backend/*`、`backend/static/*` 等是上个会话遗留改动，与本次无关。

---

## 6. 测试与验证（已执行）

命令与结果（Node v24.22.0）：

```bash
cd vmtools-next/mineflayer-bots
node --check baritone-path/{costs,physics,hashHeap,world,moves,astar,executor,pathfinder}.js   # 全部语法 OK
node baritone-path/test_astar.js            # 旧单测：✅ 全通过
node baritone-path/test_ascend_diag.js      # 旧单测：✅ 通过
node baritone-path/test_um_pk_pathfinding.js # 新单测：PASS=28 FAIL=0
node baritone-path/test_executor_mock.js     # 新单测：PASS=9  FAIL=0
```

新单测覆盖：
1. 下落表性质（0=0tick；1 格=5tick；单调递增；负格=∞）
2. 启发可采纳（1 格轴向=疾跑单格=3.5638；对角=×√2；≤步行成本）
3. 开阔平地 150 格寻路（60 段、**~250ms**、终点正确、路径回放合法）
4. 绕 4 格高墙（16 段、不穿墙）
5. 爬升 1 格（含 ASCEND、终点 y 正确）
6. 走下 1 格 / **深井（>3 格实心）拒绝** / **深水（19 格落水）允许**
7. 部分路径（节点预算 6 时返回前缀、`.partial=true`）
8. 确定性（同输入两次结果逐段一致）
9. 单格空隙用 PARKOUR 跨越

性能对比（同一开阔平地 120×30 目标）：改造前受「重复入堆 + PILLAR 无限上升」影响更慢；改造后（关 PILLAR）**~250ms**，且节点预算更少浪费。

---

## 7. 验证边界与后续实机验收（不夸大为已跑通）

- ✅ 已用 mock 世界证明：A* 正确性、可采纳启发、下落/落水安全、部分路径、确定性、执行器分类/兜底分支。
- ⚠️ **未做**：真实 mineflayer 客户端「控制键 → 服务器位移」的端到端验证。因为本环境无真实 MC 服务器连接，且物理由 mineflayer 侧决定。
- 实机验收步骤（在有 bot 实例的环境执行）：
  1. 取一条非关键 MF 实例（如 mf-045），单实例启动，日志确认 `LOGIN_OK`。
  2. 在平坦平台用 `baritone_move` 跑 3 个冒烟：① 5 格直线；② 跨 2 格空隙；③ 上 1 格台阶；观察 `[baritone]` 日志路径与实际到位。
  3. 安全用例：目标在 4 格高台/深井对面，确认**规划为绕行或 no_path**，不出现跳崖。
  4. 落水用例：目标在水面对岸，确认落水后能继续（落水落点允许）。
  5. 记录：到位耗时、是否触发重规划、是否进入 scaffold 兜底、有无 `move_timeout`。
- 回滚：本次为独立文件重写，新增文件可删；如需回到旧引擎，`git checkout -- mineflayer-bots/baritone-path/{astar,moves,world,executor,pathfinder}.js` 即可（旧实现未另存，但 git 可还原）。

---

## 8. 其它 UMPK 更优实现（记录，供后续借鉴）

| 功能 | UMPK 做法 | 我们现状 | 借鉴价值 |
|---|---|---|---|
| 容器物品点击 | `Game/Inventory/ClickSimulator`：服务端权威模拟点击 + 计数核对（`ContainerSnapshot/ClickResult`） | `handlers/inventory.js` 直接 `clickWindow` | 高：可减少「客户端与服务器背包不一致」导致的放置/取放失败 |
| 落点预演 | `PhysicsSimulator.PredictLanding` 逐 tick 仿真 | 无 | 中：可用于关键跳跃的二次确认（但需 JS 物理移植，成本高） |
| 氧气/水体 | `BreathModel/BreathValidator` 把「憋气」做成 A* 维度 | 无（不游泳） | 低（地图画少涉及深水） |
| 台阶/半格支撑 | `SupportElevation` + `BlockSupport.FootprintSupportHeight` | 用方块名正则近似 | 中：解决「半砖/雪层/耕地」站立高度精度 |
| 执行段预算 | `SegmentBudgetPolicy` 给每段设 tick 预算并制动 | 无 | 中：防「规划很美好、执行早到/晚到」 |
| 门/活板门交互 | `DoorActivation` + 交互代价 | 无（avoid） | 低（建造场景少） |

---

## 9. 附：UMPK 关键源码索引（便于对照）

- A*：`src/Umpk.Pathfinding/Core/AStarPathFinder.cs`
- 代价：`src/Umpk.Pathfinding/Core/ActionCosts.cs`、`Core/FallDamageModel.cs`
- 启发：`src/Umpk.Pathfinding/Goals/GoalBlock.cs`
- 堆：`src/Umpk.Pathfinding/Core/BinaryHeapOpenSet.cs`、`Core/PathNode.cs`
- 跳跃：`src/Umpk.Pathfinding/Moves/JumpFeasibility.cs`、`Moves/ParkourFeasibility.cs`、`Moves/Impl/MoveJump.cs`
- 下落：`src/Umpk.Pathfinding/Moves/Impl/MoveFall.cs`、`MoveDescend.cs`、`MoveSprintDescend.cs`
- 物理常量：`src/Umpk.Physics/PhysicsConstants.cs`、`PhysicsSimulator.cs`
- 执行：`src/Umpk.Pathfinding/Execution/PathExecutor.cs`、`Execution/Templates/*`

---

*本报告所有 UMPK 结论均来自对源码的直接阅读（已 clone 到 `前置项目/UMPK`），非二手转述。代码改造已在 `mineflayer-bots/baritone-path/` 落地并通过全部 mock 单测；实机验证待接入真实 bot 实例后执行（见 §7）。*
