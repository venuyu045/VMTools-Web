# rust-afk-swarm

极简无头 Minecraft **挂机 Swarm 守护进程**（MC 26.3 / 协议 777），直接兼容 VMTools 现有 WebSocket 控制协议。

## 核心特点
- **极致低内存**：单进程 `current_thread` Tokio 调度器，零区块缓存、零实体缓存、零物理引擎、压缩大包（区块/实体/粒子）**仅解头部 `packet_id` 后零正文解压直接丢弃**；
- **多 Bot 共享单进程**：单进程并发托管 10~30+ 个挂机账号，总 RSS 目标 **< 20MB**；
- **原生 Yggdrasil 外置登录**：支持 `authserver/authenticate` + `sessionserver/join` + Mojang SHA-1 有符号哈希 + AES-128-CFB8 加密 + Zlib 帧压缩；
- **内置 CESU-8 乱码无损还原**：自动把 Java Modified UTF-8 6 字节代理对 emoji（如 `📣`）还原为标准 4 字节 UTF-8，并对字面量连续 `U+FFFD` 折叠为 `[?×N]`；
- **双模式**：
  - Swarm 模式：`./rust-afk-swarm --config swarm.json --ws-port 44500`
  - 单 Bot 兼容模式：`./rust-afk-swarm --ws-port 44444 --mc-host ... --mc-port 25565 --username ... --auth offline|yggdrasil --auth-server-url ... --auto-afk 1 --auto-afkfarm 1`

## 常用 WS 方法（`127.0.0.1:<ws_port>`）
- `send_chat` / `run_command` / `get_status` / `get_position`
- `get_memory`：返回真实 Linux `/proc/self/status` `VmRSS`（MB）、总 Bot 数、在线数
- `swarm_list` / `swarm_add` / `swarm_remove`
- `follow_player_start` / `follow_player_stop` / `follow_player_status` / `follow_player_update`：
  自动追随在线玩家并尝试在 2 格内切空手右键坐到目标头上，目标蹲下掉落后自动重新追上；
  目标超出实体追踪范围时可由外部（BlueMap 坐标喂送 / `follow_player_update`）提供坐标。
  也支持在 BotConfig / CLI 中用 `follow_player` 预设启动即追随的玩家名。
