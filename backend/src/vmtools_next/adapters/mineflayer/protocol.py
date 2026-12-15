"""WebSocket protocol constants and message types for mineflayer bridge.

Message flow:
  Request  (Python → Node):  {"type":"request", "request_id":"...", "method":"xxx", "params":{...}}
  Response (Node → Python):  {"type":"response", "request_id":"...", "success":bool, "result":{...}}
  Event    (Node → Python):  {"type":"event",    "event":"xxx",           "data":{...}}
  Status   (Node → Python):  {"type":"status",   "bot_status":{...}}
"""

# ── Method names exposed by the mineflayer bot process ──

# Movement / pathfinding
METHOD_MOVE_TO = "move_to"
# 2026-08-15 baritone 移植寻路（A* + Moves 模型，支持爬升/跳跃/下降）
METHOD_BARITONE_MOVE = "baritone_move"
METHOD_LOOK_AT = "look_at"
METHOD_GET_PLAYER_STATE = "get_player_state"
METHOD_CANCEL_PATHING = "cancel_pathing"
METHOD_IS_PLAYER_NEARBY = "is_player_nearby"
# 玩家操控（2026-08-09 背包页移动控制台）
METHOD_SET_CONTROL_STATE = "set_control_state"
METHOD_LOOK = "look"
METHOD_JUMP = "jump"
METHOD_SNEAK = "sneak"
# 2026-08-15 第三批：行内小步直走（控制键直走，替代每格寻路）
METHOD_WALK_TOWARD = "walk_toward"

# Block operations
METHOD_PLACE_BLOCK = "place_block"
METHOD_DIG_BLOCK = "dig_block"
METHOD_GET_WORLD_BLOCK_AT = "get_world_block_at"
METHOD_SCAN_NEARBY_BLOCKS = "scan_nearby_blocks"
METHOD_SCAN_LOADED_CONTAINERS = "scan_loaded_containers"
METHOD_SCAN_REGION_BLOCKS = "scan_region_blocks"

# Inventory / containers
METHOD_SELECT_HOTBAR_ITEM = "select_hotbar_item"
METHOD_SET_QUICK_BAR_SLOT = "set_quick_bar_slot"
METHOD_GET_INVENTORY_SNAPSHOT = "get_inventory_snapshot"
METHOD_OPEN_CONTAINER_AT = "open_container_at"
METHOD_CLOSE_CONTAINER = "close_container"
METHOD_GET_CONTAINER_SNAPSHOT = "get_container_snapshot"
METHOD_WITHDRAW_CONTAINER_ITEM = "withdraw_container_item"
METHOD_DEPOSIT_CONTAINER_ITEM = "deposit_container_item"
METHOD_DROP_ITEM = "drop_item"
METHOD_MOVE_ITEM = "move_item"
METHOD_USE_ITEM = "use_item"
# 窗口内点击/右键使用（2026-08-12，快捷潜影盒等）
METHOD_CLICK_WINDOW = "click_window"
METHOD_ACTIVATE_ITEM = "activate_item"
METHOD_ACTIVATE_BLOCK = "activate_block"
METHOD_GET_CURRENT_WINDOW = "get_current_window"
# 副手 / 食物（2026-08-14 模块A）
METHOD_EQUIP_OFFHAND = "equip_offhand"
METHOD_CONSUME_OFFHAND = "consume_offhand"
# 自动蹲搭搭路（2026-08-14：pathfinder 不可达时用方块搭路前往）
METHOD_SCAFFOLD_TO = "scaffold_to"
# 确保目标站立点安全（2026-08-15：站立点有水/岩浆时用背包方块填掉）
METHOD_ENSURE_STANDABLE = "ensure_standable"

# Servux 容器预览（不打开容器，直接请求方块实体 NBT）
METHOD_SERVUX_HANDSHAKE = "servux_handshake"
METHOD_PREVIEW_CONTAINER_AT = "preview_container_at"

# Chat
METHOD_SEND_CHAT = "send_chat"
METHOD_RUN_COMMAND = "run_command"
# 发送命令并校验服务端回显（「暂存位置」等必须确认执行的命令；未知命令会返回 success:false）
METHOD_SEND_COMMAND_CHECKED = "send_command_checked"

# World queries
METHOD_GET_SERVER_INFO = "get_server_info"
METHOD_FIND_BLOCKS = "find_blocks"

# Combat（自动攻击/手动攻击/守护模式，2026-08-10）
METHOD_GET_NEARBY_ENTITIES = "get_nearby_entities"
METHOD_ATTACK = "attack"
METHOD_SET_AUTO_ATTACK = "set_auto_attack"
METHOD_SET_GUARD = "set_guard"
METHOD_GET_COMBAT_STATUS = "get_combat_status"
METHOD_STOP_COMBAT = "stop_combat"

# Sleep（永昼：夜晚自动睡觉跳过黑夜，2026-08-16）
METHOD_GET_TIME_STATUS = "get_time_status"
METHOD_FIND_BED = "find_bed"
METHOD_SLEEP_AT = "sleep_at"
METHOD_WAKE_UP = "wake_up"
# 与床交互一次（保存重生点；不检查昼夜，白天手动触发，2026-12-14）
METHOD_INTERACT_BED = "interact_bed"

# ── 打印机（投影自动建造，2026-12-08）──────────────────────────────
# 由 mf bot 进程内运行的 printer_engine 提供；后端通过下列方法载入投影/启停/查询。
METHOD_PRINTER_LOAD_JOB = "printer_load_job"   # 载入投影目标（支持 begin/append/commit 分块）
METHOD_PRINTER_START = "printer_start"         # 启动打印（后台运行）
METHOD_PRINTER_PAUSE = "printer_pause"         # 暂停
METHOD_PRINTER_RESUME = "printer_resume"       # 继续
METHOD_PRINTER_STOP = "printer_stop"           # 停止
METHOD_PRINTER_STATUS = "printer_status"       # 查询进度/状态
METHOD_PRINTER_CONFIG = "printer_config"       # 运行时更新配置
METHOD_PRINTER_UNLOAD = "printer_unload"       # 卸载任务

# ── 村民自动交易（villager_trade，2026-12-15）────────────────────────
# 由 mf bot 进程内 handlers/villager_trade.js 提供：
#   扫描附近村民 → 上最近矿车 → 窗口内批量交易 → 查询最近状态
METHOD_VILLAGER_TRADE_SCAN = "villager_trade_scan"
METHOD_VILLAGER_MOUNT_NEAREST_MINECART = "villager_mount_nearest_minecart"
METHOD_VILLAGER_TRADE_BURST = "villager_trade_burst"
METHOD_VILLAGER_TRADE_STATE = "villager_trade_state"

# ── Event names pushed by the bot process ──
EVENT_BOT_READY = "bot_ready"
EVENT_BOT_SPAWNED = "bot_spawned"
EVENT_BOT_DEATH = "bot_death"
EVENT_BOT_KICKED = "bot_kicked"
EVENT_BOT_ERROR = "bot_error"
EVENT_BOT_DISCONNECTED = "bot_disconnected"
EVENT_BOT_CHAT = "bot_chat"
EVENT_PLAYER_JOINED = "player_joined"
EVENT_PLAYER_LEFT = "player_left"
EVENT_COMBAT_DURABILITY_LOW = "combat_durability_low"
# 容器窗口自动打开/关闭（2026-08-12：快捷潜影盒等服务器 GUI）
EVENT_CONTAINER_OPENED = "container_opened"
EVENT_CONTAINER_CLOSED = "container_closed"
# 睡觉状态变化（2026-08-16：永昼插件；data={is_sleeping, time_of_day, dimension, position, event}）
EVENT_SLEEP_STATE = "sleep_state"

# 打印机事件（2026-12-08）
EVENT_PRINTER_LOADED = "printer_loaded"                  # 任务载入完成 {jobId,total,bounds}
EVENT_PRINTER_PROGRESS = "printer_progress"              # 进度 {jobId,state,total,done,remaining,failed,missing,bounds}
EVENT_PRINTER_COMPLETED = "printer_completed"            # 完成（data=status）
EVENT_PRINTER_MISSING_MATERIAL = "printer_missing_material"  # 缺料 {jobId,item,count}
EVENT_PRINTER_ERROR = "printer_error"                    # 引擎异常 {jobId,error}

# ── Default timeout ──

DEFAULT_CMD_TIMEOUT = 30.0  # seconds
MOVE_TIMEOUT = 15.0
CONTAINER_TIMEOUT = 10.0
