package com.vmtools.app.data

import org.json.JSONObject

/**
 * 玩家列表数据模型与 API 封装。
 *
 * 对齐网页端 `frontend/src/stores/onlinePlayers.ts` 与后端真实端点：
 * - `GET /api/bluemap/players`：返回 `players`、`botOwners`、`count`、`serverTime`
 * - `GET /api/player-tracking`（可选）：返回 `enabled`、`sentinel_instance`、`owners`
 *
 * 说明：后端 `/api/bluemap/players` 当前剥离了坐标字段（仅下发 uuid/name/world/afk/afkSince/isBot/botOwner）；
 * 本解析器同时兼容可选的 `position: {x, y, z}` 或顶层 `x/y/z` 与 `bot_owner` 字段。
 */

/** 在线玩家状态：活跃 / 挂机 / Bot。 */
enum class PlayerActivityStatus {
    Active,
    Afk,
    Bot,
}

/** 单个在线玩家快照项。 */
data class OnlinePlayerItem(
    val uuid: String,
    val name: String,
    val world: String,
    val x: Double? = null,
    val y: Double? = null,
    val z: Double? = null,
    val isBot: Boolean = false,
    val owner: String? = null,
    val status: PlayerActivityStatus = PlayerActivityStatus.Active,
    val afkSeconds: Long = 0L,
) {
    val hasPosition: Boolean get() = x != null && y != null && z != null
}

/** 玩家上下线事件记录。 */
data class PlayerJoinLeaveEvent(
    val name: String,
    val isJoin: Boolean,
    val world: String,
    val timestampMs: Long,
)

/** Bot 按归属玩家分组子块。 */
data class PlayerBotGroup(
    val owner: String,
    val label: String,
    val players: List<OnlinePlayerItem>,
)

/** 玩家追踪配置摘要（可选接口 `/api/player-tracking`）。 */
data class PlayerTrackingSummary(
    val enabled: Boolean = false,
    val sentinelInstance: String = "",
    val ownerByPlayer: Map<String, String> = emptyMap(),
)

/** 玩家列表完整快照。 */
data class PlayerListSnapshot(
    val players: List<OnlinePlayerItem>,
    val activeHumans: List<OnlinePlayerItem>,
    val afkHumans: List<OnlinePlayerItem>,
    val botGroups: List<PlayerBotGroup>,
    val botTotal: Int,
    val events: List<PlayerJoinLeaveEvent>,
    val serverTimeMs: Long,
    val trackingEnabled: Boolean? = null,
    val sentinelInstance: String = "",
)

/** 世界 ID 中文映射（与需求及网页端保持一致）。 */
fun worldLabelZh(worldId: String): String = when (worldId.trim().lowercase()) {
    "world", "overworld", "minecraft:overworld" -> "主世界"
    "world_nether", "the_nether", "nether", "minecraft:the_nether" -> "下界"
    "world_the_end", "the_end", "end", "minecraft:the_end" -> "末地"
    "" -> "未知世界"
    else -> worldId
}

/** 归属排序顺序（对齐 `onlinePlayers.ts` 的 BOT_OWNER_ORDER）。 */
private val BOT_OWNER_ORDER = listOf("venus", "gxko", "快乐船", "其他")

private fun botOwnerGroupLabel(owner: String): String = when (owner) {
    "venus" -> "venus 的 bot"
    "gxko" -> "gxko 的 bot"
    "快乐船" -> "快乐船的 bot"
    "其他" -> "其他 bot"
    else -> "$owner 的 bot"
}

/**
 * 本地轻量状态跟踪器：
 * 1. 根据前后两帧玩家名差集记录上下线事件（最多保留 200 条，首次基线不刷屏）；
 * 2. 当接口携带坐标时，依据坐标变化维护本地挂机计时（60 秒未移动判定挂机），
 *    同时尊重服务端已判定的 `afk` / `afkSince` 字段。
 */
class PlayerStateTracker(
    private val afkThresholdMs: Long = 60_000L,
    private val maxEvents: Int = 200,
) {
    private data class MoveTrack(
        val x: Double,
        val y: Double,
        val z: Double,
        val lastMovedAtMs: Long,
    )

    private var initialized = false
    private val lastOnlineByName = LinkedHashMap<String, String>() // name -> world
    private val moveTrackByName = HashMap<String, MoveTrack>()
    private val eventsInternal = ArrayDeque<PlayerJoinLeaveEvent>()

    @Synchronized
    fun process(
        rawPlayers: List<RawPlayerEntry>,
        nowMs: Long,
        extraBotOwners: Map<String, String>,
    ): PlayerListSnapshot {
        val currentMap = LinkedHashMap<String, String>(rawPlayers.size)
        val processed = ArrayList<OnlinePlayerItem>(rawPlayers.size)

        for (raw in rawPlayers) {
            if (raw.name.isBlank()) continue
            currentMap[raw.name] = raw.world

            // 归属判定：优先接口自身 botOwner / bot_owner，其次全局 botOwners 映射，最后回退 tracking 配置
            val owner = raw.botOwner?.trim()?.takeIf { it.isNotEmpty() }
                ?: extraBotOwners[raw.name]?.trim()?.takeIf { it.isNotEmpty() }
            val isBot = raw.isBot || !owner.isNullOrEmpty()
            val resolvedOwner = if (isBot) (owner ?: "其他") else null

            // 本地坐标位移判定（仅当接口提供有效坐标时启用）
            var localAfk = false
            var localAfkSec = 0L
            if (raw.x != null && raw.y != null && raw.z != null) {
                val prev = moveTrackByName[raw.name]
                val moved = prev == null ||
                    kotlin.math.abs(prev.x - raw.x) > 0.05 ||
                    kotlin.math.abs(prev.y - raw.y) > 0.05 ||
                    kotlin.math.abs(prev.z - raw.z) > 0.05
                val lastMovedAt = if (moved) nowMs else prev!!.lastMovedAtMs
                moveTrackByName[raw.name] = MoveTrack(raw.x, raw.y, raw.z, lastMovedAt)
                val idleMs = (nowMs - lastMovedAt).coerceAtLeast(0L)
                if (idleMs >= afkThresholdMs) {
                    localAfk = true
                    localAfkSec = idleMs / 1000L
                }
            }

            // 结合服务端 afk / afkSince 与本地判定
            val serverAfkSec = if (raw.serverAfk && raw.afkSinceMs != null && raw.afkSinceMs > 0L) {
                ((nowMs - raw.afkSinceMs) / 1000L).coerceAtLeast(0L)
            } else 0L
            val finalAfk = raw.serverAfk || localAfk
            val finalAfkSec = maxOf(serverAfkSec, localAfkSec)

            val status = when {
                isBot -> PlayerActivityStatus.Bot
                finalAfk -> PlayerActivityStatus.Afk
                else -> PlayerActivityStatus.Active
            }

            processed.add(
                OnlinePlayerItem(
                    uuid = raw.uuid.ifBlank { raw.name },
                    name = raw.name,
                    world = raw.world,
                    x = raw.x,
                    y = raw.y,
                    z = raw.z,
                    isBot = isBot,
                    owner = resolvedOwner,
                    status = status,
                    afkSeconds = if (status == PlayerActivityStatus.Afk) finalAfkSec else 0L,
                )
            )
        }

        // 清理已下线玩家的位移缓存，避免内存持续增长
        val offlineNames = moveTrackByName.keys.filter { it !in currentMap }
        for (name in offlineNames) moveTrackByName.remove(name)

        // 记录上下线事件（首次快照只建立基线，不伪造全员上线事件）
        if (initialized) {
            for ((name, world) in currentMap) {
                if (name !in lastOnlineByName) {
                    pushEvent(PlayerJoinLeaveEvent(name = name, isJoin = true, world = world, timestampMs = nowMs))
                }
            }
            for ((name, world) in lastOnlineByName) {
                if (name !in currentMap) {
                    pushEvent(PlayerJoinLeaveEvent(name = name, isJoin = false, world = world, timestampMs = nowMs))
                }
            }
        } else {
            initialized = true
        }

        lastOnlineByName.clear()
        lastOnlineByName.putAll(currentMap)

        val humans = processed.filter { !it.isBot }
        val activeHumans = humans.filter { it.status == PlayerActivityStatus.Active }
            .sortedBy { it.name.lowercase() }
        val afkHumans = humans.filter { it.status == PlayerActivityStatus.Afk }
            .sortedWith(compareByDescending<OnlinePlayerItem> { it.afkSeconds }.thenBy { it.name.lowercase() })

        val bots = processed.filter { it.isBot }
        val groupedByOwner = bots.groupBy { it.owner ?: "其他" }
        val orderedOwners = buildList {
            for (o in BOT_OWNER_ORDER) {
                if (groupedByOwner.containsKey(o)) add(o)
            }
            for (o in groupedByOwner.keys.sorted()) {
                if (o !in BOT_OWNER_ORDER) add(o)
            }
        }
        val botGroups = orderedOwners.map { owner ->
            val list = groupedByOwner[owner].orEmpty().sortedBy { it.name.lowercase() }
            PlayerBotGroup(owner = owner, label = botOwnerGroupLabel(owner), players = list)
        }

        return PlayerListSnapshot(
            players = processed,
            activeHumans = activeHumans,
            afkHumans = afkHumans,
            botGroups = botGroups,
            botTotal = bots.size,
            events = eventsInternal.toList(),
            serverTimeMs = nowMs,
        )
    }

    @Synchronized
    fun clearEvents() {
        eventsInternal.clear()
    }

    private fun pushEvent(ev: PlayerJoinLeaveEvent) {
        eventsInternal.addFirst(ev)
        while (eventsInternal.size > maxEvents) {
            eventsInternal.removeLast()
        }
    }
}

/** 原始解析条目（内部使用）。 */
data class RawPlayerEntry(
    val uuid: String,
    val name: String,
    val world: String,
    val x: Double?,
    val y: Double?,
    val z: Double?,
    val isBot: Boolean,
    val botOwner: String?,
    val serverAfk: Boolean,
    val afkSinceMs: Long?,
)

object PlayerListApi {

    /**
     * 拉取在线玩家列表：GET /api/bluemap/players
     * 可选附带拉取 `/api/player-tracking`（失败不影响玩家列表展示）。
     */
    fun fetchSnapshot(
        baseUrl: String,
        token: String,
        tracker: PlayerStateTracker,
        includeTracking: Boolean = true,
    ): ApiResult<PlayerListSnapshot> {
        val playersRes = ApiClient.request("GET", baseUrl, "/api/bluemap/players", null, token)
        if (playersRes is ApiResult.Err) return playersRes

        val root = (playersRes as ApiResult.Ok).data
        val serverTimeMs = root.lng("serverTime").takeIf { it > 0L } ?: System.currentTimeMillis()

        // 解析全局 botOwners 映射（兼容 Map<玩家名, 归属名>）
        val botOwners = HashMap<String, String>()
        val ownersObj = root.optJSONObject("botOwners")
        if (ownersObj != null) {
            val keys = ownersObj.keys()
            while (keys.hasNext()) {
                val k = keys.next()
                val v = ownersObj.optString(k, "").trim()
                if (k.isNotBlank() && v.isNotEmpty() && v != "null") {
                    botOwners[k] = v
                }
            }
        }

        // 可选拉取追踪配置（仅读取 enabled 与 sentinel_instance 状态；
        // 注意：track_players 是被提醒的真人名单，绝不能混入 botOwners 误判成 Bot）
        val tracking = if (includeTracking) {
            when (val tr = fetchTracking(baseUrl, token)) {
                is ApiResult.Ok -> tr.data
                is ApiResult.Err -> null
            }
        } else null

        val arr = root.optJSONArray("players")
        val rawList = ArrayList<RawPlayerEntry>(arr?.length() ?: 0)
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val obj = arr.optJSONObject(i) ?: continue
                rawList.add(parseRawPlayer(obj))
            }
        }

        val baseSnapshot = tracker.process(rawList, serverTimeMs, botOwners)
        return ApiResult.Ok(
            baseSnapshot.copy(
                trackingEnabled = tracking?.enabled,
                sentinelInstance = tracking?.sentinelInstance.orEmpty(),
            )
        )
    }

    /** 可选接口：GET /api/player-tracking。 */
    fun fetchTracking(baseUrl: String, token: String): ApiResult<PlayerTrackingSummary> {
        return when (val r = ApiClient.request("GET", baseUrl, "/api/player-tracking", null, token)) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> {
                val o = r.data
                val ownerMap = HashMap<String, String>()
                val ownersArr = o.optJSONArray("owners")
                if (ownersArr != null) {
                    for (i in 0 until ownersArr.length()) {
                        val item = ownersArr.optJSONObject(i) ?: continue
                        val ownerName = item.str("name")
                        val trackArr = item.optJSONArray("track_players") ?: continue
                        for (j in 0 until trackArr.length()) {
                            val pName = trackArr.optString(j, "").trim()
                            if (pName.isNotEmpty() && ownerName.isNotBlank()) {
                                ownerMap[pName] = ownerName
                            }
                        }
                    }
                }
                ApiResult.Ok(
                    PlayerTrackingSummary(
                        enabled = o.bool("enabled", false),
                        sentinelInstance = o.str("sentinel_instance"),
                        ownerByPlayer = ownerMap,
                    )
                )
            }
        }
    }

    private fun parseRawPlayer(o: JSONObject): RawPlayerEntry {
        val posObj = o.optJSONObject("position")
        val x = posObj?.numOrNull("x") ?: o.numOrNull("x")
        val y = posObj?.numOrNull("y") ?: o.numOrNull("y")
        val z = posObj?.numOrNull("z") ?: o.numOrNull("z")
        val botOwner = o.strOrNull("botOwner") ?: o.strOrNull("bot_owner")
        val isBot = o.bool("isBot", false) || o.bool("is_bot", false) || !botOwner.isNullOrBlank()
        val afkSince = o.lngOrNull("afkSince") ?: o.lngOrNull("afk_since")
        return RawPlayerEntry(
            uuid = o.str("uuid"),
            name = o.str("name"),
            world = o.str("world", "world"),
            x = x?.takeIf { it.isFinite() },
            y = y?.takeIf { it.isFinite() },
            z = z?.takeIf { it.isFinite() },
            isBot = isBot,
            botOwner = botOwner,
            serverAfk = o.bool("afk", false),
            afkSinceMs = afkSince?.takeIf { it > 0L },
        )
    }
}
