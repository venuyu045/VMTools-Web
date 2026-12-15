# mc-data-26.3 —— 原生 26.3（协议 777）数据集与引擎补丁

让 mfbot（mineflayer 4.39 + minecraft-data 3.119 + node-minecraft-protocol 1.68）直连 MC 26.3（协议 777）服务端。

## 快速使用

```bash
cd vmtools-next/mineflayer-bots

# 1) 生成 26.3 数据集（以 26.1 为底 + 前置项目/UMPK data/java/777 对齐）
python3 mc-data-26.3/scripts/build_263.py

# 2) 安装到 node_modules 并打引擎补丁（幂等）
python3 mc-data-26.3/scripts/install_263.py

# 3) 校验
node -e "console.log(require('minecraft-data')('26.3').version)"
node mc-data-26.3/test/offline_types_263.js     # 自定义类型离线自测
node mc-data-26.3/test/connect_263.js           # 真实直连 25565

# 代码里使用
const bot = require('mineflayer').createBot({ host, port, username, auth:'offline', version:'26.3' })
```

## 依赖路径

- 基准数据：`node_modules/minecraft-data/minecraft-data/data/pc/26.1`
- UMPK 数据：`/workspace/VMTools-Web/前置项目/UMPK/data/java/777`
- 可用环境变量覆盖：`MD_BASE_261`、`UMPK_DATA_JAVA`

## 目录

- `scripts/build_263.py`：生成 `data/pc/26.3/*`（protocol/blocks/items/碰撞盒/**entities**/version；entities 按 UMPK 777 id_num 重建全表）。
- `scripts/install_263.py`：落库到 `node_modules` + 引擎补丁（数据目录、data.js、dataPaths、nmp supportedVersions、prismarine-chunk、mineflayer testedVersions、physics features、physics teleport_confirm、**physics 移动去重/提前 tick_end**、**entities swing→punch**、datatypes 自定义类型）。
- `scripts/verify_ids_263.py`：与 UMPK `data/java/777/packets.json` 逐包比对 play/config 包 id 顺序（输出 PASS/错位清单）。
- `scripts/verify_entities_263.py`：与 UMPK `data/java/777/entities.json` 比对 26.3 `entities.json` 全表实体 id（161/161）并校验 26.1 差异统计；`--diff` 生成全量差异清单（见 `entities_id_diff_263.md`）。
- `shims/mc263-types.js`：26.3 专用 protodef 类型（bitset263 / steppedMovePos263 / steppedMovePosRot263 / positionSync263）。
- `test/offline_types_263.js`：不依赖服务端的类型自测。
- `test/connect_263.js`：真实直连验证（login/spawn/读块/setblock/tick_end）。
- `test/trace_263.js`：可选出站/入站包 trace（含「移动包之间必须有 tick_end」严格校验模拟），用于排查真实服踢出。

## 回滚（真实备份，可执行）

`install_263.py` 在**首次应用前**会把将被修改的 10 个原始文件真实备份到本目录下的
`.backup-md/<UTC 时间戳>/`（含 `manifest.json`，`.backup-md/LATEST` 指向最新一份），
然后才修改 `node_modules`。新增的 `data/pc/26.3/` 与 `datatypes/mc263-types.js` 不在备份内，回滚时直接删除。

```bash
cd vmtools-next/mineflayer-bots/mc-data-26.3

python3 scripts/install_263.py --status     # 查看：是否已打补丁 / 备份集路径 / 各文件状态
python3 scripts/install_263.py --restore    # 从最新备份还原全部原文件，并删除新增的 26.3 数据与 shim
```

还原后 `require('minecraft-data')('26.3')` 返回 `null`，其它版本不受影响。备份集在 `--restore` 后仍保留，可再次
`python3 scripts/install_263.py` 重新应用（会复用同一份原始备份，不会重复备份/叠加）。

注意：`npm install` 会覆盖 `node_modules`，从而使补丁失效——**这是数据/补丁与安装树解耦的固有限制**。生产镜像请在
`postinstall` 中调用 `python3 mc-data-26.3/scripts/install_263.py`（幂等）。若 `node_modules` 被升级后需刷新原始备份，
先 `--restore` 再删除 `.backup-md/` 后重新安装（或 `--refresh-backup`）。

`.backup-md/` 为按环境生成的运行时备份，已在 `.gitignore` 中忽略、不入库；干净检出首次安装时会自动重建。

## 幂等 / 可重入

- 重复运行 `install_263.py`：检测到已安装则重拷 `data/pc/26.3` 后 `[skip]`（不重复打补丁、不新增备份；数据重建后能复跑生效）。
- 每个补丁点都带「已应用」标记判断（data.js 的 `'26.3':` 条目、datatypes 的 `mc263-types`、physics 的目标坐标回显等），
  不会重复插入。
- 防污染：若目标文件已是补丁态却找不到原始备份，脚本拒绝把补丁态误存为原始态并中止。

26.3 数据只在 `version==='26.3'` 时加载，不影响其它版本。


## 已知缺口

`commands.json`/参数类型表仍沿用 26.1（777 在 id≥55 插入新参数类型）；`recipe_book_add` 26.3 slot-display 变更未移植。
二者解码失败仅丢单包，不影响连接与登录/出生/读块。

详细拆解与生产迁移方案见 `../../docs/dev/26.3原生协议-mfbot-2026-12-09.md`。
