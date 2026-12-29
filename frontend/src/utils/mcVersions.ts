/**
 * Minecraft 版本下拉选项（2026-12-28 R12-7）。
 *
 * 来源：mineflayer-bots/node_modules/minecraft-data 的 supportedVersions.pc 实际列表
 * （2026-12-08 实测最高到 26.1 —— 数据层没有 26.2/26.3）。
 * MCC 2.0 另外最高支持 26.2（26.3 由 Via 翻译）。
 * 建实例表单必须从这里选，不允许手填不存在的版本（填 26.2/26.3 给 mineflayer 会
 * `Cannot read properties of null`）。
 */
export const MF_MC_VERSIONS: string[] = [
  '1.20', '1.20.1', '1.20.2', '1.20.3', '1.20.4', '1.20.5', '1.20.6',
  '1.21', '1.21.1', '1.21.3', '1.21.4', '1.21.5', '1.21.6', '1.21.8',
  '1.21.9', '1.21.10', '1.21.11', '26.1',
]

/** MCC 2.0 最高 26.2（26.3 走 Via）；比 mineflayer 多 26.2。 */
export const MCC_MC_VERSIONS: string[] = [...MF_MC_VERSIONS, '26.2']
