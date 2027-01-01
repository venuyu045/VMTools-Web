package com.vmtools.app.data

import org.json.JSONArray
import org.json.JSONObject

/**
 * Rust 全功能 Bot（`rust_afk`）RPC 代理接口封装。
 *
 * 契约说明（后端需提供通用代理端点）：
 *   `POST /api/app/bots/{instance_id}/rpc`
 *   请求体：`{ "method": "<ws_rpc_method>", "params": { ... } }`
 *   响应体：后端透传 Rust WS 返回结果（兼容 `{ "success": true, "data": { ... } }`
 *   或直接扁平 JSON 对象）。
 *
 * 后端已注册该通用 RPC 代理端点（`POST /api/app/bots/{instance_id}/rpc`）；
 * 本客户端兼容外层包装与内层 Rust 结果的 `success=false` 与 `error` / `reason` / `detail` 错误提示。
 */

/** Rust 进程内存快照（`get_memory`）。 */
data class RustMemoryInfo(
    val rssMb: Double = 0.0,
    val botCount: Int = 0,
    val onlineCount: Int = 0,
)

/** Swarm 集群中的单个 Bot 快照（`swarm_list`）。 */
data class RustSwarmBotItem(
    val botId: String,
    val username: String,
    val server: String,
    val loggedIn: Boolean,
    val state: String,
    val x: Double? = null,
    val y: Double? = null,
    val z: Double? = null,
    val dimension: String = "",
)

/** 打印机引擎状态（`printer_status`）。 */
data class RustPrinterStatus(
    val status: String = "idle",
    val progress: Double = 0.0,
    val done: Int = 0,
    val total: Int = 0,
    val missingCount: Int = 0,
    val currentBand: String = "",
    val detail: String = "",
)

/** 附近村民交易扫描项（`villager_trade_scan`）。 */
data class RustVillagerItem(
    val entityId: Int,
    val name: String,
    val profession: String,
    val distance: Double? = null,
    val x: Double? = null,
    val y: Double? = null,
    val z: Double? = null,
)

/** 附近船只/竹筏扫描项（`scan_nearby_boats`）。 */
data class RustBoatItem(
    val entityId: Int,
    val name: String,
    val isChestBoat: Boolean = false,
    val distance: Double? = null,
    val x: Double? = null,
    val y: Double? = null,
    val z: Double? = null,
    val passengerCount: Int = 0,
    val maxSeats: Int = 2,
    val isFull: Boolean = false,
    val selfRiding: Boolean = false,
)

/** 附近船只扫描与当前骑乘状态结果（`scan_nearby_boats`）。 */
data class RustBoatScanResult(
    val inVehicle: Boolean = false,
    val vehicleId: Int? = null,
    val currentVehicleName: String = "",
    val inBoat: Boolean = false,
    val boats: List<RustBoatItem> = emptyList(),
)

/** 村民自动交易状态（`villager_trade_state`）。 */
data class RustVillagerTradeState(
    val active: Boolean = false,
    val autoDrop: Boolean = false,
    val completedTrades: Int = 0,
    val lastMessage: String = "",
)

/** 时间与睡眠状态（`get_time_status`）。 */
data class RustTimeStatus(
    val timeOfDay: Long? = null,
    val worldAge: Long? = null,
    val isDay: Boolean? = null,
    val isRaining: Boolean = false,
    val isThundering: Boolean = false,
    val isSleeping: Boolean = false,
    val dimension: String = "",
)

/** Servux 握手状态（`servux_handshake`）。 */
data class RustServuxStatus(
    val supported: Boolean = false,
    val protocolVersion: String = "",
    val message: String = "",
)

/** 自动追随玩家状态（`follow_player_status`）。 */
data class RustFollowStatus(
    val enabled: Boolean = false,
    val player: String = "",
    val state: String = "",
    val ridingTarget: Boolean = false,
    val ridingVehicleId: Int? = null,
    val targetSource: String = "",
    val targetEntityVisible: Boolean = false,
    val distance: Double? = null,
    val stopDistance: Double = 2.0,
    val useTpask: Boolean = true,
    val useExternalPos: Boolean = false,
    val formation: String = "stack",
    val formationIndex: Int = 0,
    val formationTotal: Int = 1,
    val formationSpacing: Double = 1.8,
    val trailPoints: Int = 0,
    val tpaskIntervalMs: Int = 6000,
    val tpaskAttempts: Int = 0,
    val sneakingToUnmount: Boolean = false,
    val unmountSneakCount: Int = 0,
    val lastUnmountReason: String = "",
    val targetX: Double? = null,
    val targetY: Double? = null,
    val targetZ: Double? = null,
    val interactAttempts: Int = 0,
    val mountCount: Int = 0,
    val dismountCount: Int = 0,
    val pathReplans: Int = 0,
    val worldEnabled: Boolean = false,
    val lastError: String = "",
    val onlinePlayers: List<String> = emptyList(),
    val nearbyPlayers: List<String> = emptyList(),
)

/** 自动追随总览摘要（`GET /api/app/follow/overview`）。 */
data class FollowOverviewSummary(
    val totalBots: Int = 0,
    val connectedBots: Int = 0,
    val followingBots: Int = 0,
    val ridingBots: Int = 0,
    val sneakingBots: Int = 0,
    val targetCount: Int = 0,
)

/** 单个 Rust Bot 在追随管理页中的快照。 */
data class FollowBotEntry(
    val instanceId: String = "",
    val botId: String = "",
    val slug: String = "",
    val displayName: String = "",
    val mcUsername: String = "",
    val status: String = "",
    val wsConnected: Boolean = false,
    val follow: RustFollowStatus? = null,
    val error: String = "",
)

/** 追随历史记录条目（用于保存上一个追随过的玩家及参数）。 */
data class FollowHistoryItem(
    val player: String = "",
    val lastFollowedAt: String = "",
    val followCount: Int = 1,
    val formation: String = "stack",
    val formationSpacing: Double = 1.8,
    val distance: Double = 2.0,
    val useTpask: Boolean = true,
    val useExternalPos: Boolean = false,
    val botIds: List<String> = emptyList(),
)

/** 被追随者分组中单个 Bot 的摘要。 */
data class FollowTargetBotRef(
    val instanceId: String = "",
    val botId: String = "",
    val displayName: String = "",
    val state: String = "",
    val ridingTarget: Boolean = false,
    val sneakingToUnmount: Boolean = false,
    val sprinting: Boolean = false,
    val formation: String = "stack",
    val formationIndex: Int = 0,
    val formationTotal: Int = 1,
    val formationSpacing: Double = 1.8,
    val trailPoints: Int = 0,
    val targetSource: String = "",
    val targetEntityVisible: Boolean = false,
    val distance: Double? = null,
    val mountCount: Int = 0,
    val dismountCount: Int = 0,
    val unmountSneakCount: Int = 0,
    val tpaskAttempts: Int = 0,
    val lastError: String = "",
)

/** 按被追随玩家聚合的分组。 */
data class FollowTargetGroup(
    val player: String = "",
    val online: Boolean = false,
    val botCount: Int = 0,
    val ridingCount: Int = 0,
    val pathingCount: Int = 0,
    val sneakingCount: Int = 0,
    val tpaskCount: Int = 0,
    val formation: String = "stack",
    val formationSpacing: Double = 1.8,
    val bots: List<FollowTargetBotRef> = emptyList(),
)

/** 自动追随管理页完整总览。 */
data class FollowOverview(
    val summary: FollowOverviewSummary = FollowOverviewSummary(),
    val bots: List<FollowBotEntry> = emptyList(),
    val targets: List<FollowTargetGroup> = emptyList(),
    val onlinePlayers: List<String> = emptyList(),
    val snapshotAgeMs: Int = 0,
    val lastFollowed: FollowHistoryItem? = null,
    val history: List<FollowHistoryItem> = emptyList(),
)

/** 批量启停结果。 */
data class FollowBatchResult(
    val okCount: Int = 0,
    val failCount: Int = 0,
    val firstError: String = "",
)

object RustBotApi {

    /**
     * 通用 RPC 调用入口：`POST /api/app/bots/{instance_id}/rpc`
     */
    fun callRpc(
        baseUrl: String,
        token: String,
        instanceId: String,
        method: String,
        params: JSONObject = JSONObject(),
    ): ApiResult<JSONObject> {
        val body = JSONObject()
            .put("method", method)
            .put("params", params)
        val path = "/api/app/bots/${ApiClient.encPath(instanceId)}/rpc"
        return when (val r = ApiClient.request("POST", baseUrl, path, body, token)) {
            // 404 可能是后端未注册，也可能是实例不存在；直接透传服务端 detail 避免误导排障
            is ApiResult.Err -> r
            is ApiResult.Ok -> {
                val root = r.data
                if (root.has("success") && !root.optBoolean("success", true)) {
                    val errText = root.str("error").ifBlank {
                        root.str("message").ifBlank { root.str("detail").ifBlank { "RPC 调用失败：$method" } }
                    }
                    ApiResult.Err(errText)
                } else {
                    // 若响应以 {"success": true, "data": {...}} 包装，则自动解包 data；否则直接返回 root
                    val inner = root.optJSONObject("data")
                    val payload = inner ?: root
                    // 后端代理外层固定 success=true，真正的操作成败在内层 Rust 结果中
                    if (payload.has("success") && !payload.optBoolean("success", true)) {
                        val errText = payload.str("error").ifBlank {
                            payload.str("reason").ifBlank {
                                payload.str("message").ifBlank { "RPC 调用失败：$method" }
                            }
                        }
                        ApiResult.Err(errText)
                    } else {
                        ApiResult.Ok(payload)
                    }
                }
            }
        }
    }

    /* ───────────────────────── 内存与集群 ───────────────────────── */

    fun getMemory(baseUrl: String, token: String, instanceId: String): ApiResult<RustMemoryInfo> =
        when (val r = callRpc(baseUrl, token, instanceId, "get_memory")) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> {
                val o = r.data
                ApiResult.Ok(
                    RustMemoryInfo(
                        rssMb = o.num("rss_mb", o.num("rssMb", 0.0)),
                        botCount = o.int("bot_count", o.int("botCount", 0)),
                        onlineCount = o.int("online_count", o.int("onlineCount", 0)),
                    )
                )
            }
        }

    fun swarmList(baseUrl: String, token: String, instanceId: String): ApiResult<Pair<Double, List<RustSwarmBotItem>>> =
        when (val r = callRpc(baseUrl, token, instanceId, "swarm_list")) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> {
                val o = r.data
                val rss = o.num("rss_mb", 0.0)
                val arr = o.optJSONArray("bots") ?: JSONArray()
                val out = ArrayList<RustSwarmBotItem>(arr.length())
                for (i in 0 until arr.length()) {
                    val b = arr.optJSONObject(i) ?: continue
                    val pos = b.optJSONObject("position")
                    out.add(
                        RustSwarmBotItem(
                            botId = b.str("bot_id").ifBlank { b.str("id") },
                            username = b.str("username").ifBlank { b.str("name") },
                            server = b.str("server").ifBlank { b.str("host") },
                            loggedIn = b.bool("logged_in", b.bool("online", false)),
                            state = b.str("state").ifBlank { b.str("status") },
                            x = pos?.numOrNull("x") ?: b.numOrNull("x"),
                            y = pos?.numOrNull("y") ?: b.numOrNull("y"),
                            z = pos?.numOrNull("z") ?: b.numOrNull("z"),
                            dimension = b.str("dimension"),
                        )
                    )
                }
                ApiResult.Ok(rss to out)
            }
        }

    /* ───────────────────────── 移动与寻路 ───────────────────────── */

    fun moveTo(
        baseUrl: String,
        token: String,
        instanceId: String,
        x: Double,
        y: Double,
        z: Double,
    ): ApiResult<JSONObject> = callRpc(
        baseUrl, token, instanceId, "move_to",
        JSONObject().put("x", x).put("y", y).put("z", z),
    )

    fun baritoneMove(
        baseUrl: String,
        token: String,
        instanceId: String,
        x: Double,
        y: Double,
        z: Double,
    ): ApiResult<JSONObject> = callRpc(
        baseUrl, token, instanceId, "baritone_move",
        JSONObject().put("x", x).put("y", y).put("z", z),
    )

    fun cancelMove(baseUrl: String, token: String, instanceId: String): ApiResult<JSONObject> =
        callRpc(baseUrl, token, instanceId, "cancel_move")

    fun jump(baseUrl: String, token: String, instanceId: String): ApiResult<JSONObject> =
        callRpc(baseUrl, token, instanceId, "jump")

    fun setSneak(baseUrl: String, token: String, instanceId: String, sneak: Boolean): ApiResult<JSONObject> =
        callRpc(baseUrl, token, instanceId, "set_control", JSONObject().put("control", "sneak").put("state", sneak))

    /* ───────────────────────── 方块与扫描 ───────────────────────── */

    fun placeBlock(
        baseUrl: String,
        token: String,
        instanceId: String,
        x: Int,
        y: Int,
        z: Int,
        face: String,
        easyPlaceV3: Boolean,
    ): ApiResult<JSONObject> = callRpc(
        baseUrl, token, instanceId, "place_block",
        JSONObject()
            .put("x", x)
            .put("y", y)
            .put("z", z)
            .put("face", face)
            .put("easy_place_v3", easyPlaceV3),
    )

    fun digBlock(
        baseUrl: String,
        token: String,
        instanceId: String,
        x: Int,
        y: Int,
        z: Int,
    ): ApiResult<JSONObject> = callRpc(
        baseUrl, token, instanceId, "dig_block",
        JSONObject().put("x", x).put("y", y).put("z", z),
    )

    fun scanContainers(
        baseUrl: String,
        token: String,
        instanceId: String,
        radius: Int = 16,
    ): ApiResult<JSONObject> = callRpc(
        baseUrl, token, instanceId, "scan_containers",
        JSONObject().put("radius", radius),
    )

    fun scanRegionBlocks(
        baseUrl: String,
        token: String,
        instanceId: String,
        x1: Int,
        y1: Int,
        z1: Int,
        x2: Int,
        y2: Int,
        z2: Int,
        filterBlock: String = "",
    ): ApiResult<JSONObject> {
        val params = JSONObject()
            .put("x1", x1).put("y1", y1).put("z1", z1)
            .put("x2", x2).put("y2", y2).put("z2", z2)
        if (filterBlock.isNotBlank()) params.put("filter", filterBlock.trim())
        return callRpc(baseUrl, token, instanceId, "scan_region_blocks", params)
    }

    /* ───────────────────────── 打印机引擎 ───────────────────────── */

    fun printerStatus(baseUrl: String, token: String, instanceId: String): ApiResult<RustPrinterStatus> =
        when (val r = callRpc(baseUrl, token, instanceId, "printer_status")) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> {
                // Rust printer_status 返回 {"success":true,"status":{state,done,total,progress(0~1),...}}
                val o = r.data.optJSONObject("status") ?: r.data
                val done = o.int("done", 0)
                val total = o.int("total", 0)
                val rawProgress = o.numOrNull("progress")?.let { if (it <= 1.0) it * 100.0 else it }
                    ?: if (total > 0) done.toDouble() * 100.0 / total.toDouble() else 0.0
                val missingField = o.opt("missing")
                val missingCount = when (missingField) {
                    is Number -> missingField.toInt()
                    is JSONArray -> missingField.length()
                    is JSONObject -> missingField.length()
                    else -> o.int("missing_count", 0)
                }
                ApiResult.Ok(
                    RustPrinterStatus(
                        status = o.str("status", o.str("state", "idle")),
                        progress = if (rawProgress.isFinite()) rawProgress.coerceIn(0.0, 100.0) else 0.0,
                        done = done,
                        total = total,
                        missingCount = missingCount,
                        currentBand = o.str("current_band"),
                        detail = o.str("message").ifBlank { o.str("detail") },
                    )
                )
            }
        }

    fun printerPause(baseUrl: String, token: String, instanceId: String): ApiResult<JSONObject> =
        callRpc(baseUrl, token, instanceId, "printer_pause")

    fun printerResume(baseUrl: String, token: String, instanceId: String): ApiResult<JSONObject> =
        callRpc(baseUrl, token, instanceId, "printer_resume")

    fun printerStop(baseUrl: String, token: String, instanceId: String): ApiResult<JSONObject> =
        callRpc(baseUrl, token, instanceId, "printer_stop")

    fun printerClearMissing(baseUrl: String, token: String, instanceId: String): ApiResult<JSONObject> =
        callRpc(baseUrl, token, instanceId, "printer_clear_missing")

    /* ───────────────────────── 村民自动交易 ───────────────────────── */

    fun villagerTradeScan(
        baseUrl: String,
        token: String,
        instanceId: String,
        radius: Int = 12,
    ): ApiResult<List<RustVillagerItem>> = when (
        val r = callRpc(baseUrl, token, instanceId, "villager_trade_scan", JSONObject().put("radius", radius))
    ) {
        is ApiResult.Err -> r
        is ApiResult.Ok -> {
            val arr = r.data.optJSONArray("villagers")
                ?: r.data.optJSONArray("items")
                ?: JSONArray()
            val out = ArrayList<RustVillagerItem>(arr.length())
            for (i in 0 until arr.length()) {
                val v = arr.optJSONObject(i) ?: continue
                out.add(
                    RustVillagerItem(
                        entityId = v.int("entity_id", v.int("id", 0)),
                        name = v.str("name").ifBlank { "村民" },
                        profession = v.str("profession").ifBlank { "未知职业" },
                        distance = v.numOrNull("distance"),
                        x = v.numOrNull("x"),
                        y = v.numOrNull("y"),
                        z = v.numOrNull("z"),
                    )
                )
            }
            ApiResult.Ok(out)
        }
    }

    fun villagerTradeBurst(
        baseUrl: String,
        token: String,
        instanceId: String,
        entityId: Int?,
        tradeIndex: Int,
        maxTrades: Int,
        autoDrop: Boolean,
    ): ApiResult<JSONObject> {
        val params = JSONObject()
            .put("trade_index", tradeIndex)
            .put("count_cap", maxTrades.coerceAtLeast(1))
            .put("auto_drop", autoDrop)
        if (entityId != null && entityId > 0) params.put("entity_id", entityId)
        return callRpc(baseUrl, token, instanceId, "villager_trade_burst", params)
    }

    fun villagerTradeState(baseUrl: String, token: String, instanceId: String): ApiResult<RustVillagerTradeState> =
        when (val r = callRpc(baseUrl, token, instanceId, "villager_trade_state")) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> {
                val o = r.data
                ApiResult.Ok(
                    RustVillagerTradeState(
                        active = o.bool("active", o.bool("running", false)),
                        autoDrop = o.bool("auto_drop", false),
                        completedTrades = o.int(
                            "total_trades",
                            o.int("completed_trades", o.int("count", 0)),
                        ),
                        lastMessage = o.str("last_error").ifBlank {
                            o.str("message").ifBlank { o.str("state") }
                        },
                    )
                )
            }
        }

    /* ───────────────────────── 睡眠 / 时间 / Servux ───────────────────────── */

    fun getTimeStatus(baseUrl: String, token: String, instanceId: String): ApiResult<RustTimeStatus> =
        when (val r = callRpc(baseUrl, token, instanceId, "get_time_status")) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> {
                val o = r.data
                val tod = o.lngOrNull("time_of_day")
                val isDay = if (o.has("is_day")) o.bool("is_day") else tod?.let { (it % 24000L) in 0L..12541L }
                ApiResult.Ok(
                    RustTimeStatus(
                        timeOfDay = tod,
                        worldAge = o.lngOrNull("world_age"),
                        isDay = isDay,
                        isRaining = o.bool("is_raining", o.bool("raining", false)),
                        isThundering = o.bool(
                            "is_thunder",
                            o.bool("is_thundering", o.bool("thundering", false)),
                        ),
                        isSleeping = o.bool("is_sleeping", o.bool("sleeping", false)),
                        dimension = o.str("dimension"),
                    )
                )
            }
        }

    fun findBed(baseUrl: String, token: String, instanceId: String, radius: Int = 16): ApiResult<JSONObject> =
        callRpc(baseUrl, token, instanceId, "find_bed", JSONObject().put("radius", radius))

    fun wakeUp(baseUrl: String, token: String, instanceId: String): ApiResult<JSONObject> =
        callRpc(baseUrl, token, instanceId, "wake_up")

    fun servuxHandshake(baseUrl: String, token: String, instanceId: String): ApiResult<RustServuxStatus> =
        when (val r = callRpc(baseUrl, token, instanceId, "servux_handshake")) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> {
                val o = r.data
                ApiResult.Ok(
                    RustServuxStatus(
                        supported = o.bool("handshake_ok", o.bool("supported", o.bool("ok", false))),
                        protocolVersion = o.str("protocol_version").ifBlank { o.str("version") },
                        message = o.str("last_error").ifBlank { o.str("message").ifBlank { o.str("status") } },
                    )
                )
            }
        }

    fun previewContainerAt(
        baseUrl: String,
        token: String,
        instanceId: String,
        x: Int,
        y: Int,
        z: Int,
    ): ApiResult<JSONObject> = callRpc(
        baseUrl, token, instanceId, "preview_container_at",
        JSONObject().put("x", x).put("y", y).put("z", z),
    )

    /* ───────────────────────── 自动追随玩家（坐到头上） ───────────────────────── */

    private fun parseFollowStatus(o: JSONObject): RustFollowStatus {
        val pos = o.optJSONObject("target_position")
        val online = ArrayList<String>()
        o.optJSONArray("online_players")?.let { arr ->
            for (i in 0 until arr.length()) {
                val name = arr.optString(i, "")
                if (name.isNotBlank()) online.add(name)
            }
        }
        val nearby = ArrayList<String>()
        o.optJSONArray("nearby_players")?.let { arr ->
            for (i in 0 until arr.length()) {
                val item = arr.optJSONObject(i) ?: continue
                val name = item.str("name")
                if (name.isNotBlank()) {
                    val dist = item.numOrNull("distance")
                    nearby.add(if (dist != null) "$name (${String.format(java.util.Locale.US, "%.1f", dist)}m)" else name)
                }
            }
        }
        return RustFollowStatus(
            enabled = o.bool("enabled", o.bool("active", false)),
            player = o.str("player"),
            state = o.str("state"),
            ridingTarget = o.bool("riding_target", false),
            ridingVehicleId = o.optInt("riding_vehicle_id").takeIf { o.has("riding_vehicle_id") && !o.isNull("riding_vehicle_id") },
            targetSource = o.str("target_source"),
            targetEntityVisible = o.bool("target_entity_visible", false),
            distance = o.numOrNull("distance"),
            stopDistance = o.numOrNull("stop_distance") ?: 2.0,
            useTpask = o.bool("use_tpask", true),
            useExternalPos = o.bool("use_external_pos", false),
            formation = o.str("formation").ifBlank { "stack" },
            formationIndex = o.int("formation_index", 0),
            formationTotal = o.int("formation_total", 1),
            formationSpacing = o.numOrNull("formation_spacing") ?: 1.8,
            trailPoints = o.int("trail_points", 0),
            tpaskIntervalMs = o.int("tpask_interval_ms", 6000),
            tpaskAttempts = o.int("tpask_attempts", 0),
            sneakingToUnmount = o.bool("sneaking_to_unmount", false),
            unmountSneakCount = o.int("unmount_sneak_count", 0),
            lastUnmountReason = o.str("last_unmount_reason"),
            targetX = pos?.numOrNull("x"),
            targetY = pos?.numOrNull("y"),
            targetZ = pos?.numOrNull("z"),
            interactAttempts = o.int("interact_attempts", 0),
            mountCount = o.int("mount_count", 0),
            dismountCount = o.int("dismount_count", 0),
            pathReplans = o.int("path_replans", 0),
            worldEnabled = o.bool("world_enabled", false),
            lastError = o.str("last_error"),
            onlinePlayers = online,
            nearbyPlayers = nearby,
        )
    }

    /** 开启追随：`follow_player_start`（默认只用游戏内实时实体坐标 + /tpask，可选开启地图网站远距引导与队形）。 */
    fun followPlayerStart(
        baseUrl: String,
        token: String,
        instanceId: String,
        player: String,
        distance: Double = 2.0,
        useTpask: Boolean = true,
        useExternalPos: Boolean = false,
        formation: String = "stack",
        formationSpacing: Double = 1.8,
    ): ApiResult<RustFollowStatus> = when (
        val r = callRpc(
            baseUrl, token, instanceId, "follow_player_start",
            JSONObject()
                .put("player", player)
                .put("distance", distance.coerceIn(1.0, 6.0))
                .put("tpask", useTpask)
                .put("use_external_pos", useExternalPos)
                .put("formation", formation)
                .put("formation_spacing", formationSpacing.coerceIn(0.8, 6.0)),
        )
    ) {
        is ApiResult.Err -> r
        is ApiResult.Ok -> ApiResult.Ok(parseFollowStatus(r.data))
    }

    /** 实时热更新单 Bot 追随配置/队形：`follow_player_config`。 */
    fun followPlayerConfig(
        baseUrl: String,
        token: String,
        instanceId: String,
        formation: String? = null,
        formationSpacing: Double? = null,
    ): ApiResult<RustFollowStatus> {
        val params = JSONObject()
        if (!formation.isNullOrBlank()) params.put("formation", formation)
        if (formationSpacing != null) params.put("formation_spacing", formationSpacing.coerceIn(0.8, 6.0))
        return when (val r = callRpc(baseUrl, token, instanceId, "follow_player_config", params)) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> ApiResult.Ok(parseFollowStatus(r.data))
        }
    }

    private fun parseHistoryItem(o: JSONObject): FollowHistoryItem {
        val botIds = ArrayList<String>()
        o.optJSONArray("bot_ids")?.let { arr ->
            for (i in 0 until arr.length()) {
                val id = arr.optString(i, "")
                if (id.isNotBlank()) botIds.add(id)
            }
        }
        return FollowHistoryItem(
            player = o.str("player"),
            lastFollowedAt = o.str("last_followed_at"),
            followCount = o.int("follow_count", 1),
            formation = o.str("formation").ifBlank { "stack" },
            formationSpacing = o.numOrNull("formation_spacing") ?: 1.8,
            distance = o.numOrNull("distance") ?: 2.0,
            useTpask = o.bool("use_tpask", true),
            useExternalPos = o.bool("use_external_pos", false),
            botIds = botIds,
        )
    }

    /** 追随统一管理总览：`GET /api/app/follow/overview`（后端走内存实时快照，支持高频轮询）。 */
    fun followOverview(baseUrl: String, token: String, force: Boolean = false): ApiResult<FollowOverview> {
        val path = if (force) "/api/app/follow/overview?force=true" else "/api/app/follow/overview"
        return when (val r = ApiClient.request("GET", baseUrl, path, null, token)) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> runCatching {
                val root = r.data
                val sumObj = root.optJSONObject("summary") ?: JSONObject()
                val summary = FollowOverviewSummary(
                    totalBots = sumObj.int("total_bots", 0),
                    connectedBots = sumObj.int("connected_bots", 0),
                    followingBots = sumObj.int("following_bots", 0),
                    ridingBots = sumObj.int("riding_bots", 0),
                    sneakingBots = sumObj.int("sneaking_bots", 0),
                    targetCount = sumObj.int("target_count", 0),
                )
                val bots = ArrayList<FollowBotEntry>()
                root.optJSONArray("bots")?.let { arr ->
                    for (i in 0 until arr.length()) {
                        val o = arr.optJSONObject(i) ?: continue
                        val followObj = o.optJSONObject("follow")
                        bots.add(
                            FollowBotEntry(
                                instanceId = o.str("instance_id"),
                                botId = o.str("bot_id"),
                                slug = o.str("slug"),
                                displayName = o.str("display_name"),
                                mcUsername = o.str("mc_username"),
                                status = o.str("status"),
                                wsConnected = o.bool("ws_connected", false),
                                follow = followObj?.let(::parseFollowStatus),
                                error = o.str("error"),
                            )
                        )
                    }
                }
                val targets = ArrayList<FollowTargetGroup>()
                root.optJSONArray("targets")?.let { arr ->
                    for (i in 0 until arr.length()) {
                        val o = arr.optJSONObject(i) ?: continue
                        val refs = ArrayList<FollowTargetBotRef>()
                        o.optJSONArray("bots")?.let { barr ->
                            for (j in 0 until barr.length()) {
                                val b = barr.optJSONObject(j) ?: continue
                                refs.add(
                                    FollowTargetBotRef(
                                        instanceId = b.str("instance_id"),
                                        botId = b.str("bot_id"),
                                        displayName = b.str("display_name"),
                                        state = b.str("state"),
                                        ridingTarget = b.bool("riding_target", false),
                                        sneakingToUnmount = b.bool("sneaking_to_unmount", false),
                                        sprinting = b.bool("sprinting", false),
                                        formation = b.str("formation").ifBlank { "stack" },
                                        formationIndex = b.int("formation_index", 0),
                                        formationTotal = b.int("formation_total", 1),
                                        formationSpacing = b.numOrNull("formation_spacing") ?: 1.8,
                                        trailPoints = b.int("trail_points", 0),
                                        targetSource = b.str("target_source"),
                                        targetEntityVisible = b.bool("target_entity_visible", false),
                                        distance = b.numOrNull("distance"),
                                        mountCount = b.int("mount_count", 0),
                                        dismountCount = b.int("dismount_count", 0),
                                        unmountSneakCount = b.int("unmount_sneak_count", 0),
                                        tpaskAttempts = b.int("tpask_attempts", 0),
                                        lastError = b.str("last_error"),
                                    )
                                )
                            }
                        }
                        targets.add(
                            FollowTargetGroup(
                                player = o.str("player"),
                                online = o.bool("online", false),
                                botCount = o.int("bot_count", refs.size),
                                ridingCount = o.int("riding_count", 0),
                                pathingCount = o.int("pathing_count", 0),
                                sneakingCount = o.int("sneaking_count", 0),
                                tpaskCount = o.int("tpask_count", 0),
                                formation = o.str("formation").ifBlank { "stack" },
                                formationSpacing = o.numOrNull("formation_spacing") ?: 1.8,
                                bots = refs,
                            )
                        )
                    }
                }
                val online = ArrayList<String>()
                root.optJSONArray("online_players")?.let { arr ->
                    for (i in 0 until arr.length()) {
                        val name = arr.optString(i, "")
                        if (name.isNotBlank()) online.add(name)
                    }
                }
                val history = ArrayList<FollowHistoryItem>()
                root.optJSONArray("history")?.let { arr ->
                    for (i in 0 until arr.length()) {
                        val h = arr.optJSONObject(i) ?: continue
                        val parsed = parseHistoryItem(h)
                        if (parsed.player.isNotBlank()) history.add(parsed)
                    }
                }
                val lastFollowed = root.optJSONObject("last_followed")?.let(::parseHistoryItem)
                    ?: history.firstOrNull()
                FollowOverview(
                    summary = summary,
                    bots = bots,
                    targets = targets,
                    onlinePlayers = online,
                    snapshotAgeMs = root.int("snapshot_age_ms", 0),
                    lastFollowed = lastFollowed,
                    history = history,
                )
            }.fold(
                onSuccess = { ApiResult.Ok(it) },
                onFailure = { ApiResult.Err("解析追随总览失败：${it.message ?: "格式错误"}") },
            )
        }
    }

    /** 一键恢复追随上一个追随过的玩家：`POST /api/app/follow/resume-last`。 */
    fun followResumeLast(baseUrl: String, token: String): ApiResult<FollowBatchResult> =
        when (val r = ApiClient.request("POST", baseUrl, "/api/app/follow/resume-last", JSONObject(), token)) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> {
                val o = r.data
                var firstErr = o.str("error")
                if (firstErr.isBlank()) {
                    o.optJSONArray("results")?.let { arr ->
                        for (i in 0 until arr.length()) {
                            val item = arr.optJSONObject(i) ?: continue
                            if (!item.optBoolean("ok", false)) {
                                firstErr = item.str("error")
                                if (firstErr.isNotBlank()) break
                            }
                        }
                    }
                }
                ApiResult.Ok(
                    FollowBatchResult(
                        okCount = o.int("started", 0),
                        failCount = o.int("failed", 0),
                        firstError = firstErr,
                    )
                )
            }
        }

    /** 删除单条或清空追随历史：`DELETE /api/app/follow/history`。 */
    fun followDeleteHistory(baseUrl: String, token: String, player: String? = null): ApiResult<JSONObject> {
        val path = if (!player.isNullOrBlank()) {
            "/api/app/follow/history?player=${ApiClient.encPath(player.trim())}"
        } else {
            "/api/app/follow/history"
        }
        return ApiClient.request("DELETE", baseUrl, path, null, token)
    }

    /** 批量开始追随：`POST /api/app/follow/batch-start`。 */
    fun followBatchStart(
        baseUrl: String,
        token: String,
        player: String,
        instanceIds: List<String>,
        distance: Double = 2.0,
        useTpask: Boolean = true,
        useExternalPos: Boolean = false,
        formation: String = "stack",
        formationSpacing: Double = 1.8,
    ): ApiResult<FollowBatchResult> {
        val ids = org.json.JSONArray()
        instanceIds.forEach { if (it.isNotBlank()) ids.put(it) }
        val body = JSONObject()
            .put("player", player.trim())
            .put("instance_ids", ids)
            .put("distance", distance.coerceIn(1.0, 6.0))
            .put("use_tpask", useTpask)
            .put("use_external_pos", useExternalPos)
            .put("formation", formation)
            .put("formation_spacing", formationSpacing.coerceIn(0.8, 6.0))
        return when (val r = ApiClient.request("POST", baseUrl, "/api/app/follow/batch-start", body, token)) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> {
                val o = r.data
                var firstErr = ""
                o.optJSONArray("results")?.let { arr ->
                    for (i in 0 until arr.length()) {
                        val item = arr.optJSONObject(i) ?: continue
                        if (!item.optBoolean("ok", false)) {
                            firstErr = item.str("error")
                            if (firstErr.isNotBlank()) break
                        }
                    }
                }
                ApiResult.Ok(
                    FollowBatchResult(
                        okCount = o.int("started", 0),
                        failCount = o.int("failed", 0),
                        firstError = firstErr,
                    )
                )
            }
        }
    }

    /** 实时切换队形与间距：`POST /api/app/follow/formation`。 */
    fun followSetFormation(
        baseUrl: String,
        token: String,
        formation: String,
        player: String? = null,
        instanceIds: List<String> = emptyList(),
        formationSpacing: Double? = null,
    ): ApiResult<FollowBatchResult> {
        val body = JSONObject().put("formation", formation)
        if (!player.isNullOrBlank()) body.put("player", player.trim())
        if (instanceIds.isNotEmpty()) {
            val ids = org.json.JSONArray()
            instanceIds.forEach { if (it.isNotBlank()) ids.put(it) }
            body.put("instance_ids", ids)
        }
        if (formationSpacing != null) {
            body.put("formation_spacing", formationSpacing.coerceIn(0.8, 6.0))
        }
        return when (val r = ApiClient.request("POST", baseUrl, "/api/app/follow/formation", body, token)) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> {
                val o = r.data
                var firstErr = ""
                o.optJSONArray("results")?.let { arr ->
                    for (i in 0 until arr.length()) {
                        val item = arr.optJSONObject(i) ?: continue
                        if (!item.optBoolean("ok", false)) {
                            firstErr = item.str("error")
                            if (firstErr.isNotBlank()) break
                        }
                    }
                }
                ApiResult.Ok(
                    FollowBatchResult(
                        okCount = o.int("updated", 0),
                        failCount = o.int("failed", 0),
                        firstError = firstErr.ifBlank { o.str("error") },
                    )
                )
            }
        }
    }

    /** 批量停止追随：`POST /api/app/follow/batch-stop`。 */
    fun followBatchStop(
        baseUrl: String,
        token: String,
        instanceIds: List<String> = emptyList(),
        player: String? = null,
    ): ApiResult<FollowBatchResult> {
        val ids = org.json.JSONArray()
        instanceIds.forEach { if (it.isNotBlank()) ids.put(it) }
        val body = JSONObject().put("instance_ids", ids)
        if (!player.isNullOrBlank()) body.put("player", player.trim())
        return when (val r = ApiClient.request("POST", baseUrl, "/api/app/follow/batch-stop", body, token)) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> {
                val o = r.data
                var firstErr = ""
                o.optJSONArray("results")?.let { arr ->
                    for (i in 0 until arr.length()) {
                        val item = arr.optJSONObject(i) ?: continue
                        if (!item.optBoolean("ok", false)) {
                            firstErr = item.str("error")
                            if (firstErr.isNotBlank()) break
                        }
                    }
                }
                ApiResult.Ok(
                    FollowBatchResult(
                        okCount = o.int("stopped", 0),
                        failCount = o.int("failed", 0),
                        firstError = firstErr,
                    )
                )
            }
        }
    }

    fun followPlayerStop(baseUrl: String, token: String, instanceId: String): ApiResult<RustFollowStatus> =
        when (val r = callRpc(baseUrl, token, instanceId, "follow_player_stop")) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> ApiResult.Ok(parseFollowStatus(r.data))
        }

    fun followPlayerStatus(baseUrl: String, token: String, instanceId: String): ApiResult<RustFollowStatus> =
        when (val r = callRpc(baseUrl, token, instanceId, "follow_player_status")) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> ApiResult.Ok(parseFollowStatus(r.data))
        }

    /** 手动喂一次外部坐标（通常由后端 BlueMap 喂坐标任务自动调用）。 */
    fun followPlayerUpdate(
        baseUrl: String,
        token: String,
        instanceId: String,
        player: String,
        x: Double,
        y: Double,
        z: Double,
        world: String = "",
    ): ApiResult<JSONObject> {
        val params = JSONObject()
            .put("player", player)
            .put("x", x)
            .put("y", y)
            .put("z", z)
        if (world.isNotBlank()) params.put("world", world)
        return callRpc(baseUrl, token, instanceId, "follow_player_update", params)
    }

    /* ───────────────────────── 附近船只识别与上下船 ───────────────────────── */

    /** 扫描附近船/竹筏及当前乘坐状态：`scan_nearby_boats`。 */
    fun scanNearbyBoats(
        baseUrl: String,
        token: String,
        instanceId: String,
        radius: Double = 8.0,
    ): ApiResult<RustBoatScanResult> = when (
        val r = callRpc(
            baseUrl,
            token,
            instanceId,
            "scan_nearby_boats",
            JSONObject().put("radius", radius.coerceIn(1.0, 32.0)),
        )
    ) {
        is ApiResult.Err -> r
        is ApiResult.Ok -> {
            val o = r.data
            val arr = o.optJSONArray("boats") ?: JSONArray()
            val out = ArrayList<RustBoatItem>(arr.length())
            for (i in 0 until arr.length()) {
                val b = arr.optJSONObject(i) ?: continue
                out.add(
                    RustBoatItem(
                        entityId = b.int("id", b.int("entity_id", 0)),
                        name = b.str("name"),
                        isChestBoat = b.bool("is_chest_boat", false),
                        distance = b.numOrNull("distance"),
                        x = b.numOrNull("x"),
                        y = b.numOrNull("y"),
                        z = b.numOrNull("z"),
                        passengerCount = b.int("passenger_count", 0),
                        maxSeats = b.int("max_seats", 2),
                        isFull = b.bool("is_full", false),
                        selfRiding = b.bool("self_riding", false),
                    )
                )
            }
            val vid = if (o.has("vehicle_id") && !o.isNull("vehicle_id")) o.optInt("vehicle_id") else null
            ApiResult.Ok(
                RustBoatScanResult(
                    inVehicle = o.bool("in_vehicle", false),
                    vehicleId = vid,
                    currentVehicleName = o.str("current_vehicle_name"),
                    inBoat = o.bool("in_boat", false),
                    boats = out,
                )
            )
        }
    }

    /** 坐上指定 ID 或 radius 内最近的有空位船只：`mount_boat`。 */
    fun mountBoat(
        baseUrl: String,
        token: String,
        instanceId: String,
        entityId: Int? = null,
        radius: Double = 6.0,
    ): ApiResult<JSONObject> {
        val params = JSONObject().put("radius", radius.coerceIn(1.0, 32.0))
        if (entityId != null && entityId > 0) params.put("entity_id", entityId)
        return when (val r = callRpc(baseUrl, token, instanceId, "mount_boat", params)) {
            is ApiResult.Err -> ApiResult.Err(boatReasonZh(r.message), r.code)
            is ApiResult.Ok -> r
        }
    }

    /** 下船 / 离开当前载具：`dismount_boat`。 */
    fun dismountBoat(
        baseUrl: String,
        token: String,
        instanceId: String,
    ): ApiResult<JSONObject> = when (val r = callRpc(baseUrl, token, instanceId, "dismount_boat")) {
        is ApiResult.Err -> ApiResult.Err(boatReasonZh(r.message), r.code)
        is ApiResult.Ok -> r
    }

    private fun boatReasonZh(raw: String): String = when (raw.trim().uppercase()) {
        "NO_BOAT" -> "附近没有检测到船或竹筏"
        "BOAT_FULL" -> "目标船只已坐满，没有空位"
        "BOAT_NOT_FOUND" -> "目标船只已离开或被销毁"
        "NOT_BOAT" -> "目标实体不是船或竹筏"
        "ALREADY_IN_VEHICLE" -> "Bot 当前已在其他载具中，请先下船"
        "MOUNT_TIMEOUT" -> "上船超时（可能距离过远、被阻挡或船已满）"
        "DISMOUNT_TIMEOUT" -> "下船超时，请重试"
        else -> raw
    }
}
