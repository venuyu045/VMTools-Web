# 村民自动交易遗留①：26.3 entities.json 按 UMPK 777 重建根治

> 日期：2026-12-15　执行：trade-core（Agent Teams）
> 关联：`docs/dev/村民自动交易-实施报告-2026-12-15.md` §8 #1、`docs/dev/村民自动交易-审查报告-2026-12-15.md` §3.2 L-1、`docs/dev/村民自动交易-Phase0-冒烟-2026-12-15.md` §7
> 结论：**已根治**——`mc-data-26.3/data/pc/26.3/entities.json` 不再是 26.1 的拷贝，按 UMPK 777 的 `id_num` 重建全表 161 条：`161/161` 条 id 与 UMPK 777 一致（`verify_entities_263.py` 全 PASS）。

## 1. 问题（改前现状）

- `mineflayer-bots/mc-data-26.3/data/pc/26.3/entities.json` 与 `minecraft-data/data/pc/26.1/entities.json` **字节级相同**（sha256 都是 `e65d88a15fac5fc0…`、88062 bytes、157 条）——因为 `build_263.py` 的 `COPY_FILES` 把 `entities.json` 列进「从 26.1 直接复制」。
- UMPK 777 的 `entities.json` 是 **161 条**（比 26.1 多 4 个：`cushion`(33)、`poplar_boat`(106)、`poplar_chest_boat`(107)、`sulfur_cube`(133)），实体注册表整体重排：**124/161 条 id 与 26.1 不同**。
  - `villager`：26.1 id **139** → 777 **143**（旧 139 在 777 是 `trident`）
  - `minecart`：26.1 id **85** → 777 **86**（旧 85 在 777 是 `marker`）
- 后果（Phase0 §7 / 审查 L-1）：`entitiesByName.villager.id` 给 139，服务端 `spawn_entity.type=143` → `e.name` 被映成 `wind_charge`，`bot.openVillager(e)` 的 `assert.strictEqual(entityType, entitiesByName.villager.id)` 抛 `143 !== 139`；`isEntityType` 的旧 id 分支还会把 `trident`/`marker` 误判成 villager/minecart。

```
改前（node）：
$ node -e "const md=require('minecraft-data')('26.3'); console.log(md.entitiesArray.length, md.entitiesByName.villager.id, md.entitiesByName.minecart.id)"
157 139 85
$ sha256sum mc-data-26.3/data/pc/26.3/entities.json node_modules/.../26.1/entities.json
e65d88a15fac5fc090cb2555c8cddaa80d9daf8c554d252680cec60a1d6eefc3  .../26.3/entities.json
e65d88a15fac5fc090cb2555c8cddaa80d9daf8c554d252680cec60a1d6eefc3  .../26.1/entities.json
```

## 2. 数据来源（权威）

- **UMPK 777**：`/workspace/VMTools-Web/前置项目/UMPK/data/java/777/entities.json` → `entries[]`：每条 `{id: "minecraft:xxx", id_num: N, width: null, height: null}`（161 条，`id_num` 0..160 连续）。
  - 该文件 `width`/`height` **全为 null**（无尺寸证据）→ 尺寸等非 id 字段仍按 name 沿用 26.1。
- 独立第二源：同目录 `registries.json` → `registries["minecraft:entity_type"]` 也是 161 条，`name→id` 与 `entities.json` 的 `id_num` **逐条一致**（已写进 verify）。
- 同名字段规则（`build_entities()`）：`id`/`internalId` = UMPK `id_num`；`displayName`/`width`/`height`/`type`/`category`/`metadataKeys` 按 `name` 取 26.1 同名实体。
  - 26.3 新增且 26.1 无同名源的 4 个：`poplar_boat`/`poplar_chest_boat` 借用 26.1 同族代表 `oak_boat`/`oak_chest_boat` 的非 id 字段；`cushion`/`sulfur_cube` 无同族/尺寸证据 → 给最小中性字段（width/height=0、type=other、category=UNKNOWN、metadataKeys=[]），`displayName` 用 `Cushion`/`Sulfur Cube`。**这 4 个只有 id/name/displayName 是权威，其余字段是兜底**。

## 3. 改动清单（文件:行）

| 文件 | 改动 |
|---|---|
| `mineflayer-bots/mc-data-26.3/scripts/build_263.py` | 新增 `ENTITY_FIELDS`(385-386) / `ENTITY_NEW_FAMILY`(391-394) / `ENTITY_NEW_DISPLAY`(395-400) / **`build_entities()`(403-443)**；`main()` 在 `build_collision_shapes()` 后调 `build_entities()`(579)；`COPY_FILES` 删 `entities.json`(553-556)；文件头 docstring 同步(16-20) |
| `mineflayer-bots/mc-data-26.3/data/pc/26.3/entities.json` | 重新生成：157→**161 条**，88062→61192 bytes（`dump()` 紧凑 JSON）；全表 id 按 UMPK 777 `id_num` |
| `mineflayer-bots/mc-data-26.3/scripts/verify_entities_263.py` | **新增**独立校验（全表 id 对 UMPK 777 + registries 第二源 + 字段结构 + 33/124/4 统计 + 关键 id）；`--diff` 可导出差异清单 |
| `mineflayer-bots/mc-data-26.3/test/entities_263.test.js` | **新增** Node 侧回归：`require('minecraft-data')('26.3')` 的 `entitiesByName.villager.id===143` 等 10 条断言 |
| `mineflayer-bots/mc-data-26.3/entities_id_diff_263.md` | **新增** 26.1→26.3 全量差异清单（4 新增 + 124 变化 + 33 未变；含 `139→143`、`85→86`） |
| `mineflayer-bots/mc-data-26.3/scripts/install_263.py` | 已安装态 `[skip]` 分支改为**先幂等重拷 `data/pc/26.3` 再返回**(395-400)：`build_263.py` 重建数据后重跑 `install_263.py` 即可生效（以前会直接 skip 不拷） |
| `mineflayer-bots/mc-data-26.3/README.md` | 目录/幂等说明同步 entities 重建与 verify 脚本 |

> 本地 `node_modules/minecraft-data/minecraft-data/data/pc/26.3/entities.json`（gitignore，不入库）已通过 `install_263.py` 同步为同一内容；`require('minecraft-data')('26.3')` 实测生效。生产部署按 `DEPLOY-部署流程.md` §11.3 文件同步（不 git pull）时需带上 `data/pc/26.3/entities.json` 并重跑 `install_263.py`（或直接同步 node_modules 同名文件）。
> 未动 `villager_trade.js/.py`（task-2 另一位 teammate 负责）。

## 4. 差异清单摘要（26.1 → UMPK 777）

- 统计：**33 同 / 124 异 / 4 新增**（157+4=161）。位移分布：+1 有 72 个、+3 有 25 个、+4 有 27 个（`cushion@33`、`poplar_boat@106`/`poplar_chest_boat@107`、`sulfur_cube@133` 四处插入所致）。
- 必列关键项：

| name | 26.1 id | 26.3 id | 备注 |
|---|---:|---:|---|
| villager | 139 | **143** | 旧 139 在 777 = trident |
| minecart | 85 | **86** | 旧 85 在 777 = marker |
| trident | 135 | 139 | 被旧 villager id 撞上的实体 |
| wind_charge | 143 | 147 | 旧 143 曾误映射到它 |
| marker | 84 | 85 | 被旧 minecart id 撞上的实体 |
| fishing_bobber | 156 | 160 | 尾部偏移最大 |

- 新增 4 实体：`cushion`=33、`poplar_boat`=106、`poplar_chest_boat`=107、`sulfur_cube`=133。
- **全量 124 条变化表**：见 `mineflayer-bots/mc-data-26.3/entities_id_diff_263.md`（列为 name | 26.1 id | 26.3 id | 26.1 同 id 的实体 | 26.3 同 id 的实体）。

## 5. 校验与输出（原样）

```
$ cd vmtools-next/mineflayer-bots/mc-data-26.3 && python3 scripts/verify_entities_263.py
PASS UMPK 777 entities.json id_num == registries.json minecraft:entity_type id（161/161）
PASS 26.3 entities.json 条数 161 == UMPK 777 entries 161 == 161
PASS 26.3 name 集合 == UMPK 777 name 集合
PASS 26.1 的 157 个 name 全部包含于 26.3（只多 4 个新增）
PASS 全表 id == UMPK 777 id_num（161/161 一致；错=[]）
PASS id 0..160 连续、无重复、无缺号
PASS 每条 internalId == id
PASS name 无重复
PASS 字段名/顺序 == 26.1 结构 ['id', 'internalId', 'name', 'displayName', 'width', 'height', 'type', 'category', 'metadataKeys']（例外=[]）
PASS 26.1 源文件字段名/顺序基线断言
PASS villager id == 143（旧 26.1=139）实际=143
PASS minecart id == 86（旧 26.1=85）实际=86
PASS 旧 139 在 777 = trident 实际=trident
PASS 旧 85 在 777 = marker 实际=marker
PASS 差异统计: 同 33 / 异 124 / 新增 4（期望 33/124/4）
PASS 新增 4 实体名 == cushion/poplar_boat/poplar_chest_boat/sulfur_cube

26.3 entities.json 全表 id 对齐: PASS
[exit 0]

$ cd vmtools-next/mineflayer-bots && node mc-data-26.3/test/entities_263.test.js
PASS entities 条数 161 == UMPK 777
PASS id 0..160 连续、internalId==id
PASS 全表 id == UMPK 777 id_num (161/161)
PASS villager.id === 143（旧 139）
PASS minecart.id === 86（旧 85）
PASS 139 在 777 = trident
PASS 85 在 777 = marker
PASS 字段名/顺序 == 26.1 结构
PASS 差异统计 同33/异124/新增4 == 33/124/4
PASS 新增 4 实体名

ALL ENTITIES 263 TESTS PASSED
[exit 0]

$ node -e "const md=require('minecraft-data')('26.3'); console.log(md.entitiesArray.length, md.entitiesByName.villager.id, md.entitiesByName.minecart.id)"
161 143 86
```

- 重跑 `python3 scripts/build_263.py`：除 `entities.json` 外**其它 26.3 数据文件 sha256 全不变**（逐文件对比哈希：仅 `e65d88… → 4577b406… entities.json` 一行变化）。
- 现有离线测试无回归：`node mc-data-26.3/test/offline_types_263.js` → `ALL OFFLINE TYPE TESTS PASSED`；`replay_captured_263.js` → `{"total":13,"pass":13,"fail":0}`；`check_shapes_263.js` → `blocks=1286 collision_entries=1286 missing=0 badRefs=0 PASS`。
- `python3 -m py_compile scripts/build_263.py scripts/verify_entities_263.py scripts/install_263.py` → OK；`node --check test/entities_263.test.js` → OK。
- `python3 scripts/install_263.py` 复跑输出：`[1] 复制数据 -> ... files= 20` / `[skip] 引擎补丁已是安装态；已幂等重拷 data/pc/26.3。` → 之后 `require('minecraft-data')('26.3')` = `161 143 86`。

## 6. 影响面复核 / 风险 / 未决

- 全仓 `entitiesByName.*.id` 只用者：`mineflayer-bots/handlers/villager_trade.js`（Phase0 §7.2 已 grep；复核未变）。数据修好后：
  - `entityTypeId('villager')` 现在 143、`entityTypeId('minecart')` 86 → 其 `entityTypeAliases` 的硬编码 `[143]`/`[86]` 与真实 id **一致，无害**；`pinEntityTypeForOpen`（旧 139）现在 `id===v.entityType` 不再 pin（无影响）；`looksLikeVillagerByMetadata` 仍可用。
  - `mineflayer/lib/plugins/entities.js:461` 的 `entitiesByName[entity.name]?.metadataKeys` 对 villager 现在能拿到正常数组（之前 undefined，影响小）。
  - **未改** `villager_trade.js` 里那些「26.3 旧 id 139/85」注释/别名（文件属 task-2 写范围）→ 建议 task-2 owner 顺手把注释更新/别名清理（非必须；别名 143/86 与新表一致，不会错判）。
- **残余风险**：① 新增 4 实体的 `width/height/type/category/metadataKeys` 为兜底值（非权威）——`cushion`/`sulfur_cube` 全默认，`poplar_boat*` 借 oak 船族；只影响这 4 个新实体的非关键属性。② UMPK 只给 id/name，`width/height` 全 null；其余 157 个同名实体的 `width/height/type/category/metadataKeys` 仍沿用 26.1 的——**没有 26.3 权威证据证明 26.1 的这几个值未变**（本次只证 id 表）。
- **回滚**：改动未提交前 `git checkout -- mineflayer-bots/mc-data-26.3/data/pc/26.3/entities.json mineflayer-bots/mc-data-26.3/scripts/build_263.py mineflayer-bots/mc-data-26.3/scripts/install_263.py mineflayer-bots/mc-data-26.3/README.md` 并删新增的 `scripts/verify_entities_263.py`、`test/entities_263.test.js`、`entities_id_diff_263.md`；再跑 `python3 scripts/install_263.py`（回退后会把旧 26.1 拷贝版重新拷进 node_modules），或 `python3 scripts/build_263.py` 回旧状态。回滚后 `require('minecraft-data')('26.3').entitiesByName.villager.id` 回到 139。
