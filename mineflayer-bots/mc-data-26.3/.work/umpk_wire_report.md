# UMPK 777（MC 26.3）wire 权威规格与 protocol.json 差异报告

> 分析对象：`mineflayer-bots/mc-data-26.3/data/pc/26.3/protocol.json`（自研解码数据集）
> 权威真值：`/workspace/VMTools-Web/前置项目/UMPK`（C# 协议实现 + `data/java/777` 数据表）
> 结论基于源码逐字段比对 **并用真实服务端抓包帧复现/验证修复**（抓包见 `.work/captures/`）。
> 仅分析，未改任何生产文件。

---

## 0. 结论速览（TL;DR）

线上三类解析错误的**真正根因只有两条**：`build_263.py` 忘了把 26.1 的两张“注册表排序”升级到 26.3。

| 错误 | 表面现象 | 真正根因 | 修复 |
|---|---|---|---|
| ① 槽位致命 `array size abnormally large` / `Missing characters in string` | set_slot/容器含组件物品时崩溃 | **`SlotComponentType` 映射仍是 26.1（110 项），26.3 已重排为 122 项**，组件 id ≥40 全部错位 → 组件 payload 用错类型解析 → 读飞 | build 补丁：把 `SlotComponentType` 重建为 V26_3（122 项）；`pot_decorations` 改成 4 个可选模板；补 `sulfur_cube_content` |
| ② entity_metadata 部分读（particle sonic_boom，Chunk 21 only 17） | 少读 4 字节 | **`Particle` 粒子 id 映射仍是 26.1（117 项），26.3 已重排为 128 项**；线上 wire 的 id 28 其实是 `entity_effect`（带 i32 颜色选项），被误当 `sonic_boom`（无选项）→ 少读 4 字节 | build 补丁：重建 `Particle` 映射为 V26_3（128 项）+ 补 geyser 家族 4 个选项 |
| ③ packet_advancements `Missing characters in string` | 解码失败 | **advancement 的包布局本身是对的（build 的 6a 补丁正确）**；失败来自 `displayData.icon`（`ItemStackTemplate`）内部携带物品组件时命中同一张错误 `SlotComponentType` 表 → 与错误①同源 | 修好①即随之修复；advancement 布局无需再改 |

> 已用真实抓包帧证明：把这两张表按 UPK 26.3 修正后，原本 `PARTIAL/FAIL` 的 set_slot、entity_metadata 帧全部 `full=true` 完整读完（见第 5 节复现记录）。

另外在广谱审计中还发现 **3 类“其他潜在 bug”**（详见第 6 节），其中 `instrument`/`jukebox_playable` 两个常见物品组件（山羊角/唱片）的 payload 形状从 base 26.1 起就是旧版（770-774）的，属高危遗留。

---

## 1. 权威共享编解码（UMPK）

### 1.1 物品堆 `Slot` 与 `ItemStackTemplate`（`ItemStackCodecs.cs`）

UMPK 有两套 26.x 物品堆线格式，**首字段顺序相反，均不自描述**：

- **count-first（`ReadModernStack`，L205-228）**：`count:VarInt` → 若 `count<=0` 即空 → `itemId:VarInt(holder)` → 组件补丁 `ReadPatch`。
  **容器/槽位（set_slot、window_items、set_player_inventory、cursor、equipment…）都用这一种**（`ItemPacketCodecShared.StackWire.Components` → `ComponentReader`，见 `ItemPacketCodecShared.cs:481-482`；`MakeContainerSetContent` L88-112 直接用 `ReadModernStack`）。
- **template（`ReadTemplateStack`，L355-364）**：`itemId:VarInt(holder)` → `count:VarInt` → 组件补丁。**用于嵌套栈**（container/bundle_contents/charged_projectiles/use_remainder/sulfur_cube_content/pot_decorations 内的元素）**以及 26.1+ advancement 的 icon**。

组件补丁 `ReadPatch`（L230-283）：`added:VarInt`、`removed:VarInt`、随后 `added` 个 `componentId:VarInt + payload`、再 `removed` 个 `componentId:VarInt`。payload 形状由**该 era 的组件 id 表**决定。

对应 protocol.json 现状：
- `Slot`（count-first）= `itemCount, itemId, addedComponentCount, removedComponentCount, components[], removeComponents[]` —— **结构正确**，与 `ReadModernStack` 一致。
- `ItemStackTemplate` = `itemId, itemCount, added, removed, ...` —— **结构正确**，与 `ReadTemplateStack` 一致。

> 关键：`Slot`/`ItemStackTemplate` 的**外层结构没问题**，问题在它们内部引用的 `SlotComponent` 的组件类型表。

### 1.2 组件 id 表 `SlotComponentType`（`ComponentIds.g.cs` + `data/java/777/components.json`）

- 26.1（V26_1）：**110 项**，`ComponentIds.g.cs:418-530`。
- 26.3（V26_3）：**122 项**，`ComponentIds.g.cs:649-773`，且 `components.json`（vineflower 直取 `minecraft:data_component_type`）逐条确认 `id_num 0..121` 与此完全一致。
- 26.3 相对 26.1：**删除** `swing_animation`、`map_color`；**插入 14 个**：`attack_animation(40)`、`interact_animation(41)`、`block_transformer(43)`、`villager_food(44)`、`sulfur_cube_content(80)`、`compostable(84)`、`cooking_fuel(85)`、`brewing_fuel(86)`、`mob_visibility(87)`、`provides_pottery_pattern(117)`、`sign_text_front(118)`、`sign_text_back(119)`、`waxed(120)`、`cushion/color(121)`。→ 从 id 40 起**整体后移**。

`ItemComponentLayout.cs:70-71`：`V26_3 = V26_2 with { Ordering = ComponentIds.V26_3, PotDecorationsStacks = true }`，而 `V26_2 = V26_1 with { Ordering=V26_2 }`，`V26_1 = V1_21_9 with { Ordering=V26_1, NestedStacks=Template, UnwrappedHolders=true }`。**即 26.1→26.3 只动了两处 payload：`pot_decorations`（见 1.2.1），以及新增/删除的组件本身；其余同名组件 payload 不变。**

#### 1.2.1 `pot_decorations` 26.3 载荷变化（`ItemComponentCodecs.cs:411-457`）
26.3 由“VarInt 计数的 id 列表”改为 **恰好 4 个可选物品模板栈**，顺序 back/left/right/front，每个 = `present:bool` + `ItemStackTemplate`（`ReadOptionalTemplateStack`）。
`sulfur_cube_content`（26.2+，仅一个裸模板栈）= `ItemStackTemplate`（`ItemComponentCodecs.cs:179-183`）。

#### 1.2.2 UMPK 未建模的 12 个新组件
`ItemComponentCodecs/ItemComponentTable` 只对 `sulfur_cube_content`、`pot_decorations` 建模；其余 12 个（attack_animation/interact_animation/block_transformer/villager_food/compostable/cooking_fuel/brewing_fuel/mob_visibility/provides_pottery_pattern/sign_text_front/sign_text_back/waxed/cushion/color）在 UMPK 中**没有 `.Wire`/codec，`components.json` 里 codec 也全是 null**。→ **这 12 个的精确 wire 形状在权威源中无证据**，需要另从 vanilla 26.3 `DataComponents` 或客户端实现补；本报告不臆测其形状。

### 1.3 粒子 `Particle`（`ParticleCodec.cs` + `ParticleIds.g.cs` + `registries.json`）

- 26.1（V26_1）：**117 项**（`ParticleIds.g.cs:599`）。
- 26.3（V26_3）：**128 项**（`ParticleIds.g.cs:851`），且 `registries.json->minecraft:particle_type`（128 条）**与生成代码逐项一致**（已程序核对 `data==gen True`）。
- 新增/改名：`sulfur_bubbles, noxious_gas, noxious_gas_cloud, geyser, geyser_base, geyser_poof, geyser_plume, red/orange/yellow_poplar_leaves, trial_spawner_detection(_ominous), sulfur_cube_goo`。→ **从 id 4 起整体后移**（这正是 sonic_boom=28 被错位的来源）。
- 选项形状 `PayloadsV26_3 = PayloadsV26_2`（`ParticleCodec.cs:232-236`），关键点：**`geyser`=Int(i32)、`geyser_base`/`geyser_poof`=IntFloat(i32+f32)、`geyser_plume`=Int(i32)**；其余常见项 `entity_effect`=Int、`dust`=DustColor、`item`=**ItemTemplate（模板栈）**、`effect`/`instant_effect`=IntFloat、`dragon_breath`=Float、`flash`=Int；新增 poplar 三兄弟无选项。

### 1.4 实体元数据序列化器表（`ModernMetadataTable.g.cs:394-441` + `data/java/777/metadata.json`）
26.3 = V26_1 的 43 项 + 末尾追加 `43 DYE_COLOR`（VarInt 染料 id），**其余 0..42 与 26.1 完全一致**。`metadata.json` 逐条确认（0 BYTE … 42 HUMANOID_ARM、43 DYE_COLOR）。→ **当前 protocol.json 的 `entityMetadataEntry` 映射（含 build 追加的 43 dye_color）是正确的**，错误②不在这张表，而在 `Particle`（见 1.3）。

---

## 2. 三类错误逐字段规格 + 根因

### 2.1 ① 物品槽 Slot / ItemStackTemplate / SlotComponent（致命）

**真实抓包证据**（`.work/captures/items3.run.log:249-250`）：
```
PARTIAL set_slot len=30 size=13
... {"itemCount":1,"itemId":1371,"addedComponentCount":1,...
      "components":[{"type":"trim","data":{"material":{"materialId":1},"pattern":{"patternId":6}}}]}
buffer: 14 00 3f 00 0f 01 db 0a 01 00 38 02 07 "draft a" 00 07 "draft b" 00
```
按 UMPK 拆解：componentId=`0x38`=**56**。26.3 的 56 = `writable_book_content`（`components.json` 56=`writable_book_content`），payload `02 07 "draft a" 00 07 "draft b" 00` 正是书内容。但当前表把 56 映射成 `trim` → 读成 material/pattern → 只读 13 字节，剩 17 字节 → PARTIAL。
另一条 `items3.run.log:451-452`：componentId=`0x4d`=**77**，当前映射成 `bees`，26.3 实为 `container`；payload `02 | 01 f4 07 05 00 00 | 01 fe 07 09 00 00` 手工按 container（2 个可选模板栈）解析**恰好 13 字节读完**，当前按 bees 解析则剩 5 字节 → PARTIAL。
`items2`：set_slot `n=333 fail=164 partial=151`；`items3`：`n=675 fail=333 partial=319` —— 与 `SlotComponentType` 错位规模吻合。

**根本修复**：重建 `SlotComponentType` 为 V26_3（122 项），并把 `SlotComponent` 内的 `pot_decorations` 改成 4 个可选模板栈、补 `sulfur_cube_content`。**已在内存补丁上对上述两条真实帧验证：均变成 `full 30/30`、`full 24/24`**（见第 5 节）。

### 2.2 ② entity_metadata / particles（部分读）

**真实抓包证据**（`.work/captures/entity.run.log:215-216`）：
```
PARTIAL entity_metadata len=15 size=8
{"entityId":6621,"metadata":[{"key":10,"type":"particles","value":[{"type":"sonic_boom"}]}]}
buffer: 65 dd33 0a 11 01 1c ff 33 eb ff 0b 08 00 ff
```
拆解：packet 0x65；entityId dd33=6621；metadata key=0x0a=10（`effect_particles`，见 `metadata-keys.json`：LivingEntity key10=effect_particles）；serializer=0x11=17=PARTICLES；count=1；particle id=`0x1c`=**28**。
- 26.3 的粒子 28 = **`entity_effect`（带 i32 颜色选项 4 字节）**；当前表把 28 映射成 `sonic_boom`（无选项）→ 漏读 `ff 33 eb ff` 这 4 字节 → “Chunk 15 only 8”（原线上是 21 only 17，差同样 4 字节）。后续 key11(bool) 也被连带错位。
- 第二条 `entity.run.log:218` 同因。

**根本修复**：重建 `Particle` 映射为 V26_3（128 项）+ 给 `Particle.data` 增补 `geyser/geyser_base/geyser_poof/geyser_plume` 四型。**内存补丁上两条真实帧验证：`full 15/15`、`full 20/20`，粒子解析为 `entity_effect` + 后续 key 正确**（见第 5 节）。

### 2.3 ③ packet_advancements

**UMPK 26.3 精确布局**（`UpdateAdvancements.Wire.cs:96-104` + `UiCodecShared.cs:408-415,475-604`，`AdvancementWireShape(HasPositions:true, HasDisplayCoordinates:false)`）：

```
update_advancements (play/toClient, 0x85):
  reset: bool
  added: List(
     id: Identifier(string)
     node:
        parent: option Identifier            # bool + Identifier
        display: option DisplayInfo          # bool + {
            title: Component(network NBT)
            description: Component(network NBT)
            icon: ItemStackTemplate          # holder-first, VarInt count, no empty sentinel
            frame: VarInt
            flags: i32                       # 全 32 位大端 int；bit0=has_background,bit1=show_toast,bit2=hidden
            background: Identifier           # 仅当 flags bit0=1
            # 26.3: 无 x/y（坐标移到外层 added 元素）
        }
        requirements: List( List(string) )
        telemetry: bool
     x: f32                                   # 26.3 末尾追加
     y: f32
  )
  removed: List(Identifier(string))
  progress: List( id:Identifier, criteria: List( criterionId:string, obtained: option long ) )
  showAdvancements: bool
```

**与当前 protocol.json 对照**（生成后 `packet_advancements` 结构）：`reset / advancementMapping{key,value{parentId,displayData{title,description,icon,frameType,flags(bitfield 29+1+1+1=32bit),backgroundTexture},requirements,sendsTelemtryData}, xCord: f32, yCord: f32} / identifiers / progressMapping{key,criterionIdentifier,criterionProgress:option i64} / showAdvancements` —— **逐字段与 UMPK 26.3 完全一致**；`flags` 的 bitfield 位序（29 unused→hidden→show_toast→has_background）在 protodef 中是「首个列出的占最高位」，等价 `bit0=background`，正确。
并且：拿一条 **3115 字节的真实 advancements 帧**（`entity.run.log:214`）当前（未修）解码就是 `full=true`。**所以 advancement 布局本身没有 bug，build 的 6a 补丁是对的。**

**那为什么线上报 advancement PartialRead？** 因为 advancement 的 `icon` 是 `ItemStackTemplate`，其内部 `SlotComponent` 用的是同一张错误 `SlotComponentType` 表。当某个 advancement 的图标物品带组件（数据包/服务器自定义 advancement 常见）时，图标解析错位 → 之后字段全错 → 在后续 string 长度处爆 `Missing characters in string`。已用合成帧复现：
- 当前 schema：普通图标 `full 69/69` 正常；**图标带组件（componentId 56）→ `Missing characters in string`**（与线上同类）。
- 应用 `SlotComponentType` 修复后：图标带组件也 `full 89/89`。
→ **结论：错误③是错误①的同源表现，改 `SlotComponentType` 即可，无需再动 advancement 布局。**

---

## 3. 差异清单（protocol.json 26.3 vs UMPK 777）

### 3.1 `SlotComponentType`（严重，致命根因）
- 现状：`mappings` = 110 项，**恰等于 V26_1**（已程序核对 `current==V26_1 True`）。
- 应为：122 项 V26_3（`components.json`/`ComponentIds.g.cs:649`）。**从 id 40 起全部错位**。

### 3.2 `Particle`（严重，部分读根因）
- 现状：117 项，**等于 V26_1**（仅 108/109 名字拼写作 `trial_spawner_detected_player`，非标准）。
- 应为：128 项 V26_3（`registries.json`）。**从 id 4 起全部错位**。
- 现状 `Particle.data` switch 缺 `geyser/geyser_base/geyser_poof/geyser_plume`。

### 3.3 `SlotComponent` 内 payload（中）
- `pot_decorations`：现状 `{decorations: array<varint>}`（26.1 旧式）→ 应为 4× `option ItemStackTemplate`（back/left/right/front）。
- 缺 `sulfur_cube_content: ItemStackTemplate`。
- 缺 12 个新组件名（UMPK 无 wire 证据，见 1.2.2）。

### 3.4 继承自 base 26.1 的组件 payload 错误（中/低，非 build 补丁、但 protocol.json≠UMPK 777）
以下在 base 26.1 与生成 26.3 里**完全相同**（build 未触及），但对 UMPK 775+ 是错的：

| 组件 | protocol.json 现状 | UMPK 775/776（`LateComponents.cs`） | 影响 |
|---|---|---|---|
| `instrument` | `{hasHolder:bool, data:switch{true:registryEntryHolder(instrumentId,otherwise InstrumentData), false:string}}`（770-774 的“包装”式） | **无外层 bool**，直接 `registryEntryHolder`（marker VarInt 0=内联，n=holder id n-1）；**L61-75, 645-717** | 山羊角（goat_horn）物品解码错位（**高概率**） |
| `jukebox_playable` | `{hasHolder:bool, song:switch{...}}`（包装式） | **无包装**，直接 `registryEntryHolder`；**L80-90, 786+** | 唱片（music disc）物品解码错位（**高概率**） |
| `damage_resistant` | `"string"`（768-774 的 tag 字符串） | **holder SET**（`registryEntryHolderSet`：marker VarInt + tag 或直接 id 列表）；**L37-41, 530-557** | 含该组件物品解码错位（低概率） |

> 说明：`registryEntryHolder` 的 native 实现见 `node_modules/minecraft-protocol/src/datatypes/compiler-minecraft.js:46-56`（VarInt marker）；`registryEntryHolderSet` 见 L57-74。因此上述形状差异确凿。是否触发取决于容器里是否出现这些物品。

---

## 4. build_263.py 建议补丁片段

> 目标：在 `patch_protocol()` 里新增以下步骤（放在 rebuild_group 之后、dump 之前）。**不要改生产**；此处仅为建议。

### 4.1 `SlotComponentType` 重建为 26.3（122 项）
```python
COMPONENT_IDS_263 = [
    "custom_data","max_stack_size","max_damage","damage","unbreakable","use_effects",
    "custom_name","minimum_attack_charge","damage_type","item_name","item_model","lore",
    "rarity","enchantments","can_place_on","can_break","attribute_modifiers","custom_model_data",
    "tooltip_display","repair_cost","creative_slot_lock","enchantment_glint_override",
    "intangible_projectile","food","consumable","use_remainder","use_cooldown","damage_resistant",
    "tool","weapon","attack_range","enchantable","equippable","repairable","glider","tooltip_style",
    "death_protection","blocks_attacks","piercing_weapon","kinetic_weapon","attack_animation",
    "interact_animation","additional_trade_cost","block_transformer","villager_food",
    "stored_enchantments","dye","dyed_color","map_id","map_decorations","map_post_processing",
    "charged_projectiles","bundle_contents","potion_contents","potion_duration_scale",
    "suspicious_stew_effects","writable_book_content","written_book_content","trim","debug_stick_state",
    "entity_data","bucket_entity_data","block_entity_data","instrument","provides_trim_material",
    "ominous_bottle_amplifier","jukebox_playable","provides_banner_patterns","recipes",
    "lodestone_tracker","firework_explosion","fireworks","profile","note_block_sound",
    "banner_patterns","base_color","pot_decorations","container","block_state","bees",
    "sulfur_cube_content","lock","container_loot","break_sound","compostable","cooking_fuel",
    "brewing_fuel","mob_visibility","villager/variant","wolf/variant","wolf/sound_variant",
    "wolf/collar","fox/variant","salmon/size","parrot/variant","tropical_fish/pattern",
    "tropical_fish/base_color","tropical_fish/pattern_color","mooshroom/variant","rabbit/variant",
    "pig/variant","pig/sound_variant","cow/variant","cow/sound_variant","chicken/variant",
    "chicken/sound_variant","zombie_nautilus_variant","frog/variant","horse/variant",
    "painting/variant","llama/variant","axolotl/variant","cat/variant","cat/sound_variant",
    "cat/collar","sheep/color","shulker/color","provides_pottery_pattern","sign_text_front",
    "sign_text_back","waxed","cushion/color",
]
sct = proto["types"]["SlotComponentType"]
sct[1]["mappings"] = {str(i): n for i, n in enumerate(COMPONENT_IDS_263)}   # 覆盖 110→122
```

### 4.2 `SlotComponent` 载荷：pot_decorations 改造 + sulfur_cube_content
```python
sc = proto["types"]["SlotComponent"][1][1]["type"][1]["fields"]
sc["pot_decorations"] = ["container", [
    {"name": "back",  "type": ["option", "ItemStackTemplate"]},
    {"name": "left",  "type": ["option", "ItemStackTemplate"]},
    {"name": "right", "type": ["option", "ItemStackTemplate"]},
    {"name": "front", "type": ["option", "ItemStackTemplate"]},
]]
sc["sulfur_cube_content"] = "ItemStackTemplate"
# 其余 12 个 26.3 新组件（attack_animation 等）：UMPK 无 wire 证据。
# 注意：protodef 编译路径对“映射里存在、switch 里缺字段”的组件会默认读 void(0 字节)，
# 若该组件实际带 payload 会静默错位。强烈建议从 vanilla 26.3 DataComponents 补齐形状，
# 未补齐前不要声称“已完全支持 26.3 物品组件”。
```

### 4.3 `Particle` 重建为 26.3（128 项）+ geyser 选项
```python
PARTICLE_IDS_263 = [
    "angry_villager","block","block_marker","bubble","sulfur_bubbles","noxious_gas",
    "noxious_gas_cloud","geyser","geyser_base","geyser_poof","geyser_plume","cloud",
    "copper_fire_flame","crit","damage_indicator","dragon_breath","dripping_lava","falling_lava",
    "landing_lava","dripping_water","falling_water","dust","dust_color_transition","effect",
    "elder_guardian","enchanted_hit","enchant","end_rod","entity_effect","explosion_emitter",
    "explosion","gust","small_gust","gust_emitter_large","gust_emitter_small","sonic_boom",
    "falling_dust","firework","fishing","flame","infested","cherry_leaves","pale_oak_leaves",
    "red_poplar_leaves","orange_poplar_leaves","yellow_poplar_leaves","tinted_leaves","sculk_soul",
    "sculk_charge","sculk_charge_pop","soul_fire_flame","soul","flash","happy_villager","composter",
    "heart","instant_effect","item","vibration","trail","pause_mob_growth","reset_mob_growth",
    "item_slime","item_cobweb","item_snowball","large_smoke","lava","mycelium","note","poof",
    "portal","rain","smoke","white_smoke","sneeze","spit","squid_ink","sweep_attack",
    "totem_of_undying","underwater","splash","witch","bubble_pop","current_down","bubble_column_up",
    "nautilus","dolphin","campfire_cosy_smoke","campfire_signal_smoke","dripping_honey",
    "falling_honey","landing_honey","falling_nectar","falling_spore_blossom","ash","crimson_spore",
    "warped_spore","spore_blossom_air","dripping_obsidian_tear","falling_obsidian_tear",
    "landing_obsidian_tear","reverse_portal","white_ash","small_flame","snowflake",
    "dripping_dripstone_lava","falling_dripstone_lava","dripping_dripstone_water",
    "falling_dripstone_water","glow_squid_ink","glow","wax_on","wax_off","electric_spark","scrape",
    "shriek","egg_crack","dust_plume","trial_spawner_detection","trial_spawner_detection_ominous",
    "vault_connection","dust_pillar","ominous_spawning","raid_omen","trial_omen","block_crumble",
    "firefly","sulfur_cube_goo",
]
pt = proto["types"]["Particle"]
pt[1][0]["type"][1]["mappings"] = {str(i): n for i, n in enumerate(PARTICLE_IDS_263)}
psw = pt[1][1]["type"][1]["fields"]
psw["geyser"]       = "i32"
psw["geyser_base"]  = ["container", [{"name": "color", "type": "i32"}, {"name": "power", "type": "f32"}]]
psw["geyser_poof"]  = ["container", [{"name": "color", "type": "i32"}, {"name": "power", "type": "f32"}]]
psw["geyser_plume"] = "i32"
```

### 4.4 （建议，独立于 26.3 delta）修 base 26.1 的 3 个组件 payload
如果要从源头彻底对齐 UMPK 777，应修 base 26.1 或在此覆盖：
```python
# instrument：去掉外层 hasHolder bool，直接 holder（marker VarInt；0=内联 InstrumentData）
sc["instrument"] = ["registryEntryHolder", {
    "baseName": "instrumentId",
    "otherwise": {"name": "data", "type": "InstrumentData"}}]
# jukebox_playable：直接 holder
sc["jukebox_playable"] = ["registryEntryHolder", {
    "baseName": "songId",
    "otherwise": {"name": "data", "type": "JukeboxSongData"}}]
# damage_resistant：holder SET
sc["damage_resistant"] = ["registryEntryHolderSet", {
    "base": {"name": "name", "type": "string"},
    "otherwise": {"name": "ids", "type": "varint"}}]
```
（`InstrumentData`/`JukeboxSongData` 已存在于 protocol.json 的 types；形状与 UMPK 内联分支一致：sound, f32 seconds, f32 range/…, description component 等，需按 26.3 再核。）
> ⚠️ 上表三处属 base 26.1 遗留，**建议先写离线用例（山羊角/唱片物品帧）验证后再上线**。

---

## 5. 修复复现验证（真实抓包帧 + 内存补丁）

脚本 `.work/verify_fix.js`：把 `SlotComponentType`/`Particle`/`pot_decorations` 就地改为 26.3，再用 nmp 反序列化真实帧：

```
[OK] set_slot written_book(id56): size=30/30
     components-> writable_book_content {pages:[{content:"draft a"},{content:"draft b"}]}
[OK] set_slot container(id77) a: size=24/24
     components-> container {contents:[{itemId:1012,itemCount:5,...}, ...]}
[OK] set_slot container(id77) b: size=24/24
[OK] entity_metadata effect_particles 1: size=15/15
     value=[{type:"entity_effect",data:-13374465}], next key=11 boolean
[OK] entity_metadata effect_particles 2: size=20/20
[OK] advancement iconComp=false: 69/69
[OK] advancement iconComp=true (icon 带 component 56): 89/89
```
对照修改前：同样的 set_slot/entity_metadata 帧在 `items3.run.log:249`/`entity.run.log:215` 是 PARTIAL，advancement 带组件图标是 `Missing characters in string`。→ **修复方向正确且已被真实数据验证。**

---

## 6. 广谱审计清单（build_263.py 全部补丁 + shims）

| # | 补丁 | 结论 | 优先级 |
|---|---|---|---|
| 1 | `rebuild_group` 包重排 | **通过**：`verify_ids_263.py` 对 config/play 双向全部 PASS（144/69 等，连续、无缺多、名对齐）。`punch`(空)、`swing_animation`(4×varint)、`add_transient_block`(pos+varint)、`post_effects`(varint*string) 与 UMPK Wire 一致（`SwingAnimation/Punch/AddTransientBlock/PostEffects*.Wire.cs`）。 | — |
| 2 | `packet_success += sessionId(UUID)` | **通过**：`LoginFinished.Wire.cs:43-44` 末尾 `WriteUuid`；protocol `uuid,username,properties,sessionId` 对齐。 | — |
| 3 | `packet_login += onlineMode(bool)` | **通过**：`Play/Login/Login.Wire.cs:88-91` 在 spawnInfo 后、enforcesSecureChat 前。 | — |
| 4 | `packet_teams` add/change 26.2 布局 | **通过**：`UiCodecShared.cs:165-225` V26_2 = display,prefix,suffix, visVarInt, collisionVarInt, optional color, options。build 字段顺序/类型一致。 | — |
| 5 | `entityMetadataEntry += 43 dye_color(varint)` | **通过**：`ModernMetadataTable.g.cs:394-441` + `metadata.json` 确认 0..43。 | — |
| 6 | `packet_advancements`（added x/y、display 去坐标） | **通过（布局正确）**；线上失败源于图标组件→SlotComponentType（见 2.3），非本补丁。 | — |
| 7 | `packet_explosion += playSound(bool)` | **结构正确**：`Explode.Wire.cs:196-239`；依赖 `Particle` 修正后即正确。 | 低（依赖粒子） |
| 8 | `update_light` 4×bitset263 | **通过**：`LightUpdate.Wire.cs:41-57` + `WorldCodecShared.cs:346-401`；离线自测+真实 map_chunk/update_light 全 full。 | — |
| 9 | `map_chunk` 4×bitset263 | **通过（经验证）**：真实 `map_chunk n=638 full=true maxlen=99561`。注意 UMPK 对 chunk 的 light 段是 opaque tail（`LevelChunkWithLight.Wire.cs:602`），此补丁属“按 vanilla 共享 LightData 推断”，但抓包已验证正确。 | — |
| 10 | `rel_entity_move/entity_move_look/sync_entity_position` 自定义类型 | **通过**：`shims/mc263-types.js` 的 `readStepped`/`readSteppedMovePosRot263`/`readPositionSync263` 与 `EntityCodecShared.cs:163-246` 逐字段一致（props>>1 步数、bit0 onGround、零步 3×i16；pos-rot 末尾 2 个 angle 字节；positionPath 0=3×f64 / 1=count+每结 3×f64+VarInt，末尾 f32 yaw/pitch + bool）；离线自测通过。 | — |
| 11 | `teleport_confirm` 加目标坐标/朝向 | **通过**：`AcceptTeleportation.Wire.cs:20-33` = VarInt id + 3×f64 + 2×f32。 | — |
| 12 | `world_particles` 26.3 重排 | **结构正确**：`WorldCodecShared.cs:190-236`（particle-first, overrideLimiter, alwaysShow, 3×f64, 3×f32 偏移, 3×f32 速度, VarInt count, VarInt randomization）；依赖 `Particle` 修正。真实帧自测 full。 | 低（依赖粒子） |
| 13 | shims `bitset263` | **通过**：读写与 `WorldCodecShared.cs:346-378` 一致（VarInt 字节长 + 小端字节，去尾零；i64 以 `[hi,lo]` 表示）。 | — |
| 14 | shims `steppedMovePos263/…Rot263` | **通过**（见 #10）。 | — |
| 15 | shims `positionSync263` | **通过**（见 #10）。 | — |

### 6.x “其他潜在 bug”（本次新发现，须一并修）

| 编号 | 问题 | 证据 | 优先级 |
|---|---|---|---|
| B1 | **`SlotComponentType` 未升级到 26.3（110→122）** — 本次三类错误主根因 | 第 2.1/3.1；`components.json` | **高** |
| B2 | **`Particle` 未升级到 26.3（117→128）** — 实体元数据部分读根因 | 第 2.2/3.2；`registries.json` | **高** |
| B3 | `pot_decorations` payload 仍为 26.1 计数列表，26.3 应为 4×可选模板 | `ItemComponentCodecs.cs:411-457` | 中 |
| B4 | 缺 `sulfur_cube_content`（26.2+）组件 | `ItemComponentCodecs.cs:179` | 中 |
| B5 | 12 个 26.3 新组件无 switch 项（编译路径默认读 void→静默错位） | UMPK 未建模，无证据 | 中（视出现率） |
| B6 | `instrument` payload 为旧“包装”式（山羊角会错位） | `LateComponents.cs:61-75,645-717` | 中高 |
| B7 | `jukebox_playable` payload 为旧“包装”式（唱片会错位） | `LateComponents.cs:80-90,786+` | 中高 |
| B8 | `damage_resistant` 为 string（应为 holder set） | `LateComponents.cs:37-41,530-557` | 低 |
| B9 | `particles.json` 仍复制自 26.1（缺新粒子名，纯展示/名称，不影响 wire） | `build_263.py:444` COPY_FILES | 低 |
| B10 | `commands.json` 参数类型表沿用 26.1（777 在 id≥55 插入新参数类型，README 已列已知缺口） | `README.md` 已知缺口 | 低（丢单包） |
| B11 | `recipe_book_add` 26.3 slot-display 变更未移植（README 已知缺口） | `README.md` | 低（丢单包） |

**最高优先级项：B1 + B2（就是线上三类错误的根因），其次 B3/B4/B6/B7。**

---

## 7. 证据索引（文件:行）

**UMPK（真值）**
- `src/Umpk.Protocol.Java/Wire/ItemStackCodecs.cs:203-228`（count-first）、`:355-364`（template）、`:230-283`（patch）
- `src/Umpk.Protocol.Java/Wire/ItemPacketCodecShared.cs:481-482,88-112`（容器用 count-first）
- `src/Umpk.Protocol.Java/Wire/Components/ItemComponentTable.cs:158-160`（V26_3）
- `src/Umpk.Protocol.Java/Wire/Components/ItemComponentLayout.cs:60-71`
- `src/Umpk.Protocol.Java/Wire/Components/ComponentIds.g.cs:418-530`（V26_1）、`:649-773`（V26_3）
- `src/Umpk.Protocol.Java/Wire/Components/ItemComponentCodecs.cs:411-457`（pot_decorations 26.3）、`:179-183`（sulfur_cube_content）
- `src/Umpk.Protocol.Java/Wire/Components/ItemComponentCodecs.LateComponents.cs:37-41,530-557`（damage_resistant）、`:61-75,645-717`（instrument）、`:80-90,786+`（jukebox_playable）
- `src/Umpk.Protocol.Java/Wire/Particles/ParticleCodec.cs:184-209,232-236,281-300`
- `src/Umpk.Protocol.Java/Wire/Particles/ParticleIds.g.cs:599`（V26_1）、`:851`（V26_3）
- `src/Umpk.Protocol.Java/Wire/Metadata/ModernMetadataTable.g.cs:394-441`（V777）
- `src/Umpk.Protocol.Java/Wire/UiCodecShared.cs:408-415,475-604`（advancements）
- `src/Umpk.Protocol.Java/Families/Ui/UpdateAdvancements/UpdateAdvancements.Wire.cs:96-104`
- `src/Umpk.Protocol.Java/Families/Entity/SetEntityData/SetEntityData.Wire.cs:186-192`
- `src/Umpk.Protocol.Java/Wire/WorldCodecShared.cs:190-236`（level_particles 777）、`:346-401`（BitSet/light）
- `src/Umpk.Protocol.Java/Families/World/LightUpdate/LightUpdate.Wire.cs:41-57`
- `src/Umpk.Protocol.Java/Families/World/Explode/Explode.Wire.cs:196-239`
- `src/Umpk.Protocol.Java/Families/Entity/AcceptTeleportation/AcceptTeleportation.Wire.cs:20-33`
- `src/Umpk.Protocol.Java/Wire/EntityCodecShared.cs:163-181,217-246`
- `src/Umpk.Protocol.Java/Wire/UiCodecShared.cs:165-225`（set_player_team V26_2）
- `src/Umpk.Protocol.Java/Families/{World/AddTransientBlock,Entity/SwingAnimation,Entity/Punch,Common/PostEffects}/**.Wire.cs`
- `data/java/777/components.json`（122）、`registries.json`（particle_type 128）、`metadata.json`、`metadata-keys.json`

**本仓库 / 数据**
- `mc-data-26.3/scripts/build_263.py:104-110`（rebuild_group）、`:163-167`（success）、`:169-175`（login）、`:177-196`（teams）、`:198-205`（entityMetadata43）、`:211-225`（advancements）、`:227-231`（explosion）、`:233-244`（light/chunk bitset）、`:246-250`（stepped）、`:252-258`（teleport_confirm）、`:260-275`（world_particles）
- `mc-data-26.3/shims/mc263-types.js:16-75`（bitset263）、`:78-144`（stepped）、`:147-184`（positionSync）
- `mc-data-26.3/data/pc/26.3/protocol.json`（被审计对象；`types.SlotComponentType`=110 项、`types.Particle`=117 项）

**真实抓包证据（`.work/captures/`）**
- `items3.run.log:236`（set_slot FAIL `expected 17263`）、`:249-250`（set_slot PARTIAL，componentId 56→误 trim，buffer）
- `items3.run.log:451-452,466-467,…`（componentId 77→误 bees，buffer）
- `items2.summary.txt`：`set_slot n=333 fail=164 partial=151`；`items3.summary.txt`：`set_slot n=675 fail=333 partial=319`
- `entity.run.log:215-216,218`（entity_metadata PARTIAL，particle 28→误 sonic_boom，buffer）
- `entity.summary.txt`：`entity_metadata n=196 partial=2`
- `sniff.summary.txt`：全量包计数（advancements/window_items/entity_metadata 等）

**复现脚本（仅写于 .work）**
- `.work/adv_test.js`（advancement 布局自证 + 图标带组件复现失败）
- `.work/verify_fix.js`（内存改表后真实帧/合成帧全部 full）
