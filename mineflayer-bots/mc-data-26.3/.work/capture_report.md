# 测试服抓包/复现报告：mineflayer 26.3(协议777) 解码失败三类真实包

- **执行时间**：2026-12-13（UTC）
- **服务端**：Pumpkin 26.3 原生（协议 777），`127.0.0.1:25565`，离线模式，`op_permission_level=4`（新离线 bot 默认即 OP4，可直接执行 `/give /summon /advancement /item` 等）
- **客户端库**：`node_modules`（minecraft-protocol 1.68.0 / minecraft-data 3.119.0 / mineflayer 4.39.0），26.3 数据集为 `build_263.py` 生成产物
- **抓包 bot**：`mineflayer.createBot({host:'127.0.0.1',port:25565,username:'cap*',auth:'offline',version:'26.3'})`，原生直连 25565（未走 ViaProxy；已停掉 ViaProxy 释放内存）
- **工具/用例**：
  - 抓包：`mc-data-26.3/scripts/capture/capture.js`
  - 回放：`mc-data-26.3/test/replay_captured_263.js`
  - fixtures：`mc-data-26.3/test/fixtures/*.hex`
  - 原始抓包 dump（含全部帧 hex/元信息）：`mc-data-26.3/.work/captures/*.json` / `*.summary.txt`
- **约束遵守**：仅写入 `scripts/capture/`、`test/`（fixtures+replay）、`.work/`；**未改动** `build_263.py` / `protocol.json` / `node_modules` / 生产代码。

---

## 0. 抓包原理（为何能拿到“解析失败”的原始字节）

不依赖“解析成功后才能拿到包”的 `raw` 事件，而是**劫持 protodef 的 `FullPacketParser.prototype.parsePacketBuffer`**：

- 在反序列化**之前**拿到每个入站包的 body（= 包 id varint + 参数，未含最外层 length 前缀；压缩已在 Decompressor 层剥掉）；
- 无论 `parsePacketBuffer` **成功 / 半解析(size<len) / 抛错**，都把原始 `Buffer` 记录为 `hex`；
- 因此即使“我们 schema 是错的”，也能拿到 Pumpkin 发出的**真实 777 字节**（真值来源），用于回放与后续修复协议。
- 帧的 hex 可直接喂给 `mc.createDeserializer({state:'play',version:'26.3'})` 的 `parsePacketBuffer` 重放。

去重：同一 `(state,name,len,hex,error)` 只保留一条（坏物品会被服务端每 tick 重同步，去重避免刷屏/文件爆炸），重复次数记录在 `repeats`。

---

## 1. 结论速览

| 类别 | 生产现象 | 本次是否复现 | 关键落地帧（fixtures） |
|---|---|---|---|
| ① 容器/物品包（带组件/NBT 的槽/容器） | 致命 `array size abnormally large … 50922519`，栈 `byteArray→nbtSwitch→anonymousNbt→SlotComponent→Slot` | **✅ 复现（同族根因）**：`Missing characters in string`（长度错乱）、`partial`（读不满）、`Unexpected buffer end`、`undefined` 抛错。**未逐一命中 `50922519` 这一具体数值**（该数值随物品字节而定，见 §2.5） | `window_items_with_items.hex`、`set_slot_written_book.hex`、`set_slot_writable_book.hex`、`set_slot_shulker_box.hex`、`set_slot_chest_shulker.hex`、`set_slot_bundle.hex` |
| ② `entity_metadata`（key10 particles，sonic_boom） | `partial`：`Chunk size 21 只读 17` | **✅ 复现**：`entity_metadata` key10、type=17(particles) —— `partial 15→8`、`20→13` | `entity_metadata_particles_a.hex`、`entity_metadata_particles_b.hex` |
| ③ `advancements`（packet_advancements） | `Missing characters in string`（字符串长度不符） | **⚠ 未复现**：当前数据集对 `advancements` **解析完整**（含 452KB 的 `everything` 全量包，均 full）。该“字符串长度”错乱**在 ①（成书/容器包）上复现**，属同类 string/NBT 读取错位；advancements 本身未见失败 | （对照）`advancement_join_a.hex`(275B)、`advancement_join_b.hex`(210B) 均 full |

> 回放测试 `node test/replay_captured_263.js` 当前结果：**13/13 符合预期**，状态分布 `full:5 / partial:5 / error:3`，稳定复现“解析不满/抛错”。

---

## 2. 分类详述

### 2.1 类别①：容器/物品包（带组件/NBT）

**触发命令**（节选，完整见 `.work/captures/items3.json` 的 `commands_sent`；Pumpkin **支持内联组件语法**）：

```text
/gamemode creative capItems3
/give capItems3 minecraft:written_book[minecraft:written_book_content={title:"CapTitle",author:"CapAuth",pages:["page one hello","page two world"]}] 1
/give capItems3 minecraft:writable_book[minecraft:writable_book_content={pages:["draft a","draft b"]}] 1
/give capItems3 minecraft:bundle[minecraft:bundle_contents=[{item:{id:"minecraft:emerald",count:7}}]] 1
/give capItems3 minecraft:shulker_box[minecraft:container=[{slot:0,item:{id:"minecraft:diamond",count:5}},{slot:1,item:{id:"minecraft:gold_ingot",count:9}}]] 1
/give capItems3 minecraft:netherite_chestplate[minecraft:enchantments={"minecraft:protection":4,"minecraft:thorns":3}] 1
/give capItems3 minecraft:player_head[minecraft:profile={name:"Notch"}] 1
# …另有 firework_rocket / banner_patterns / charged_projectiles / suspicious_stew / goat_horn / knowledge_book 等
```

**容器包（window_items）触发**（`--mode container`）：放箱子→`/item replace block <x> <y> <z> container.N with <带组件物品>` 塞满→`bot.openContainer(block)` 打开。
```text
/setblock 37 111 307 minecraft:chest
/item replace block 37 111 307 container.0 with minecraft:written_book[minecraft:written_book_content={title:"CapTitle",author:"CapAuth",pages:["c-page one","c-page two"]}] 1
/item replace block 37 111 307 container.1 with minecraft:shulker_box[minecraft:container=[{slot:0,item:{id:"minecraft:diamond",count:5}}]] 1
/item replace block 37 111 307 container.2 with minecraft:bundle[minecraft:bundle_contents=[{item:{id:"minecraft:emerald",count:7}}]] 1
/item replace block 37 111 307 container.3 with minecraft:diamond_sword[minecraft:custom_name="ChestBlade"] 1
/item replace block 37 111 307 container.4 with minecraft:stone 64
```

**关键包 id/name**：`window_items = 0x12`（container_set_content）、`set_slot = 0x14`（container_set_slot）。

**真实帧与当前解析结果**（原始 body hex，可直接回放）：

| fixture | 包 | len | 当前解析 | 说明 |
|---|---|---|---|---|
| `window_items_with_items.hex` | window_items 0x12 | 161 | **error**：`Missing characters in string, found size is 161 expected size was 17262` | 箱内成书 pages 组件导致容器包整体崩（直接对应生产“容器包”致命类） |
| `set_slot_written_book.hex` | set_slot 0x14 | 68 | **error**：`Missing characters in string, found size is 68 expected size was 17263` | 成书 `written_book_content` 组件误读 |
| `set_slot_writable_book.hex` | set_slot 0x14 | 30 | **partial 30→13** | 书与笔 `writable_book_content.pages` 数组误读 |
| `set_slot_shulker_box.hex` | set_slot 0x14 | 25 | **partial 25→20** | 潜影盒 `container` 组件（内含物品数组） |
| `set_slot_chest_shulker.hex` | set_slot 0x14 | 18 | **partial 18→16** | 箱内潜影盒经 set_slot 下发 |
| `set_slot_bundle.hex` | set_slot 0x14 | 13 | **error**：`Read error for undefined : undefined` | 收纳袋 `bundle_contents` |
| `set_slot_stone.hex` | set_slot 0x14 | 9 | full（对照） | 无组件普通物品，正常 |
| `set_slot_custom_name.hex` | set_slot 0x14 | 27 | full（对照） | `custom_name` 恰对齐时可整包读（但语义未必正确） |

**原始 hex（节选，完整见 fixtures）**：
```text
window_items_with_items (161B):
1201403f01dc0a010039084361705469746c65000743617041757468000208000a632d70616765206f6e650008000a632d706167652074776f000101900501004d0101f40705000001810901003400019a0801000608000a4368657374426c61646540010000…（余为空格槽 0x00）

set_slot_written_book (68B):
14003e000e01dc0a010039084361705469746c65000743617041757468000208000e70616765206f6e652068656c6c6f0008000e706167652074776f20776f726c640001

set_slot_writable_book (30B):
14003f000f01db0a01003802076472616674206100076472616674206200

set_slot_shulker_box (25B):
14008101001301900501004d0201f40705000001fe07090000

set_slot_bundle (13B):
14008001001201810901003400
```

**涉及物品 id**：`written_book=1372`、`shulker_box=656`、`bundle=1153`、`player_head=1386`、`firework_rocket=1393`、`knowledge_book=1458`、`potion=1271`。

**根因定位（供修复参考）**：当前数据集 `types.Slot = [itemCount varint, switch{itemId, addedComponentCount, removedComponentCount, components[SlotComponent]}]`，`SlotComponent = {type: SlotComponentType, data: switch(type)}`。其中若干组件的 `data` 被当作 `anonymousNbt` 读取（如 `custom_data`/`recipes`/`custom_name`，以及成书走到的匿名 NBT 分支），而真实 777 这些组件是**结构化编码**（如 `written_book_content = {rawTitle,filteredTitle?,author,generation,pages[]…}`）。一旦组分类型 id 与 Pumpkin 实际编号错位，`anonymousNbt` 就会从错误偏移读 NBT 字符串/字节数组 → 读到异常长度 → `Missing characters in string` / `array size abnormally large` / 半解析。这与生产栈 `SlotComponent→anonymousNbt→nbtSwitch→byteArray` **完全同源**。

### 2.2 类别②：`entity_metadata`（key10 particles / sonic_boom）

**触发命令**（`--mode entity`）：
```text
/gamemode creative capEntity
/tp capEntity 0 100 0
/summon minecraft:area_effect_cloud ~ ~ ~
/summon minecraft:area_effect_cloud ~2 ~ ~ {particle:"minecraft:sonic_boom"}      # 期望 sonic_boom
/summon minecraft:area_effect_cloud ~-2 ~ ~ {particle:"minecraft:flame",Radius:3.0f}
/summon minecraft:item / armor_stand / zombie / warden / *_display 等（多实体）
/effect give capEntity minecraft:speed 30 1
```
其中 **`area_effect_cloud`** 携带粒子元数据，成功命中 key10 粒子元数据。

**关键包 id/name**：`entity_metadata = 0x65`。

**真实帧与当前解析结果**：

| fixture | 包 | len | 当前解析 | 帧头解读 |
|---|---|---|---|---|
| `entity_metadata_particles_a.hex` | entity_metadata 0x65 | 15 | **partial 15→8** | entityId=6621；**metadata key=10、type=17** |
| `entity_metadata_particles_b.hex` | entity_metadata 0x65 | 20 | **partial 20→13** | entityId=6621；**metadata key=10、type=17** |

```text
entity_metadata_particles_a (15B): 65dd330a11011cff33ebff0b0800ff
entity_metadata_particles_b (20B): 65dd330a11021cff33ebff1cff94a061000040ff
```

**帧头解读**：`65`=entity_metadata；`dd33`=entityId 6621；`0a`=metadata **key 10**；`11`=type varint **17**；`1c`=粒子类型 **28 = sonic_boom**（`Particle` 映射中 28=sonic_boom，32=flame）。**与生产“metadata key10 particles sonic_boom”精确一致**。

**根因定位**：数据集 `entityMetadataEntry.value` 的类型映射表把 **16=`particle`（单个 Particle）、17=`particles`（array of Particle）** 都收录了。真实 26.3 key10 下发的是粒子值，而本 schema 按 **`particles`=array（countType varint）** 去读：把粒子的首字节当“数组长度”，少读/错读后续字节 → 只读到 8/15、13/20（半解析）。**生产报的“21 只读 17”即此类（具体字节数随粒子类型/数量而变）。** 需按 Pumpkin 真实的 metadata 类型表与 Particle 内层布局校正（`particles`/`particle` 二者取其一并与服务端一致）。

### 2.3 类别③：`advancements`（packet_advancements）

**触发命令**（`--mode advancement`）：
```text
/gamemode creative capAdv
/advancement grant capAdv everything
/advancement grant capAdv only minecraft:story/root
/advancement grant capAdv from minecraft:story/root everything
/advancement revoke capAdv only minecraft:story/root
```
另：**进服本身**即会下发 `advancements`（join 批次）。

**关键包 id/name**：`advancements = 0x85`。

**抓到的帧与解析结果**：
| 帧 | 包 | len | 解析 |
|---|---|---|---|
| join 下发 | advancements 0x85 | 275 | **full** |
| join 下发 | advancements 0x85 | 210 | **full** |
| `/advancement grant everything` | advancements 0x85 | **462238 (≈452KB)** | **full**（整个进度树一次性全部下发，仍完整解析） |
| 其它 | advancements 0x85 | 45 | full |

**结论：未复现失败。** 当前 26.3 数据集对 `advancements` 的 `advancementMapping`（含 `title/description` 的 `anonymousNbt`、`icon`、`frame_type`、`parentId` 等）**能完整解析**，包括 452KB 大包。生产中“packet_advancements Missing characters in string”很可能来自**更旧的 schema**（或另一份 `protocol.json`），当前 `build_263.py` 生成的数据集在此项上已不复现。**“Missing characters in string” 这一 string/NBT 读取错位现象已在类别①（成书/容器包）复现**，可作同类回归。对照 fixture：`advancement_join_a.hex`、`advancement_join_b.hex`（期望 full）。

### 2.4 其它尝试（未复现点为诚记录）

- **窗口容器 `window_items` 有内容**：已成功触发并复现（见 §2.1，`window_items_with_items.hex` 报 Missing characters）——说明容器整体包同样受影响。
- **`array size abnormally large 50922519` 精确数值**：本次未逐一命中。该错误由 `anonymousNbt` 把错位字节当作 TAG_Byte_Array 长度读出的**具体数值**决定（换一个物品字节就变），属类别①**同一根因的不同表现**；本次命中同族的 `Missing characters in string`(17262/17263)、`partial`、`Unexpected buffer end`。若要精确复刻该数值，需拿到生产当时使用的**同一件物品**再测（可后续用 `/give` 精确复刻该物品）。
- **`/summon ... {particle:"sonic_boom"}` 的 NBT 写法**：Pumpkin 可能未按该 NBT 解析（部分 summon 的粒子由默认/其它写法命中）；但 **key10 粒子元数据已通过 `area_effect_cloud` 默认粒子稳定命中并复现半解析**，不需依赖 sonic_boom 精确写法。

---

## 3. 回放测试用法与结果

```bash
cd vmtools-next/mineflayer-bots
node mc-data-26.3/test/replay_captured_263.js            # 期望 13/13 PASS，exit 0
node mc-data-26.3/test/replay_captured_263.js --verbose  # 额外打印 full 帧解析内容
```

最近一次运行输出：
```
PASS advancement_join_a.hex          advancements     id=0x85 len=275 => full
PASS advancement_join_b.hex          advancements     id=0x85 len=210 => full
PASS entity_metadata_particles_a.hex entity_metadata  id=0x65 len=15 => partial(8)
PASS entity_metadata_particles_b.hex entity_metadata  id=0x65 len=20 => partial(13)
PASS set_slot_bundle.hex             set_slot         id=0x14 len=13 => error [undefined]
PASS set_slot_chest_shulker.hex      set_slot         id=0x14 len=18 => partial(16)
PASS set_slot_custom_name.hex        set_slot         id=0x14 len=27 => full
PASS set_slot_shulker_box.hex        set_slot         id=0x14 len=25 => partial(20)
PASS set_slot_stone.hex              set_slot         id=0x14 len=9  => full
PASS set_slot_writable_book.hex      set_slot         id=0x14 len=30 => partial(13)
PASS set_slot_written_book.hex       set_slot         id=0x14 len=68 => error [Missing characters in string, found size is 68 expected size was 17263]
PASS window_items_empty.hex          window_items     id=0x12 len=51 => full
PASS window_items_with_items.hex     window_items     id=0x12 len=161 => error [Missing characters in string, found size is 161 expected size was 17262]
== SUMMARY == {"total":13,"pass":13,"fail":0}
当前解析状态分布: {"full":5,"partial":5,"error":3}
ALL REPLAY EXPECTATIONS MATCHED（真实现象稳定复现）
```

> 说明：当前脚本把“现状（失败）”写成期望值。**修复协议后**，应把 `EXPECT` 中 `error/partial` 的条目改为 `full`，届时该用例即成为“修复后回归通过”的回归测试。

---

## 4. Fixtures 清单（`mc-data-26.3/test/fixtures/`）

| 文件 | 包(id) | 字节 | 现状 | 类别 |
|---|---|---|---|---|
| `window_items_with_items.hex` | window_items(0x12) | 161 | error / Missing characters | ① |
| `window_items_empty.hex` | window_items(0x12) | 51 | full（对照） | ① 对照 |
| `set_slot_written_book.hex` | set_slot(0x14) | 68 | error / Missing characters | ① |
| `set_slot_writable_book.hex` | set_slot(0x14) | 30 | partial 13 | ① |
| `set_slot_shulker_box.hex` | set_slot(0x14) | 25 | partial 20 | ① |
| `set_slot_chest_shulker.hex` | set_slot(0x14) | 18 | partial 16 | ① |
| `set_slot_bundle.hex` | set_slot(0x14) | 13 | error / undefined | ① |
| `set_slot_stone.hex` | set_slot(0x14) | 9 | full（对照） | ① 对照 |
| `set_slot_custom_name.hex` | set_slot(0x14) | 27 | full（对照） | ① 对照 |
| `entity_metadata_particles_a.hex` | entity_metadata(0x65) | 15 | partial 8 | ② |
| `entity_metadata_particles_b.hex` | entity_metadata(0x65) | 20 | partial 13 | ② |
| `advancement_join_a.hex` | advancements(0x85) | 275 | full（对照） | ③ 对照 |
| `advancement_join_b.hex` | advancements(0x85) | 210 | full（对照） | ③ 对照 |

---

## 5. 复现命令速查

```bash
cd vmtools-next/mineflayer-bots/mc-data-26.3
# 起测试服（若未起）
cd /workspace/mc-test-runtime/pumpkin && nohup ./pumpkin-X64-Linux > ../run/pumpkin.log 2>&1 &
# 抓包（各类别）
node scripts/capture/capture.js --mode items       --tag items3  --ms 40000 --user capItems3   # ① 带组件物品
node scripts/capture/capture.js --mode container   --tag container --ms 16000 --user capCont    # ① 有内容容器
node scripts/capture/capture.js --mode entity      --tag entity   --ms 25000 --user capEntity   # ② 实体粒子元数据
node scripts/capture/capture.js --mode advancement --tag advancement --ms 18000 --user capAdv   # ③ 进度
# 回放
node test/replay_captured_263.js
```

## 6. 环境备注

- 原生直连 25565 即协议 777，无需 ViaProxy；为省内存（本机 1.8G）启动时停掉了 ViaProxy（不影响的），Pumpkin 保持运行供抓包。
- 抓包完成后已调用 `bash /workspace/mc-test-runtime/stop.sh` 停止测试服（避免占内存）。
- 内存/负载：仅启动单只最小抓包 bot；`particles/fishing` 插件关闭、`physicsEnabled:false`。
