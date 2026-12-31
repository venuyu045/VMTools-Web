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
 * 已确认后端目前（`app.py` / `mcc_instances.py`）尚未注册该通用 RPC 代理端点；
 * 本客户端已按上述统一契约封装完毕，并兼容 `success=false` 与 `error` / `detail` 错误提示。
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
            is ApiResult.Err -> {
                if (r.code == 404) {
                    ApiResult.Err("后端尚未提供 RPC 代理接口 $path（方法：$method）", 404)
                } else {
                    r
                }
            }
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
                    ApiResult.Ok(inner ?: root)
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
        callRpc(baseUrl, token, instanceId, "set_control", JSONObject().put("direction", "jump").put("state", true))

    fun setSneak(baseUrl: String, token: String, instanceId: String, sneak: Boolean): ApiResult<JSONObject> =
        callRpc(baseUrl, token, instanceId, "set_control", JSONObject().put("direction", "sneak").put("state", sneak))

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
                val o = r.data
                val done = o.int("done", 0)
                val total = o.int("total", 0)
                val rawProgress = o.numOrNull("progress") ?: if (total > 0) done.toDouble() * 100.0 / total.toDouble() else 0.0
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
            .put("max_trades", maxTrades.coerceAtLeast(1))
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
                        completedTrades = o.int("completed_trades", o.int("count", 0)),
                        lastMessage = o.str("message").ifBlank { o.str("state") },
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
                        isThundering = o.bool("is_thundering", o.bool("thundering", false)),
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
                        supported = o.bool("supported", o.bool("ok", false)),
                        protocolVersion = o.str("protocol_version").ifBlank { o.str("version") },
                        message = o.str("message").ifBlank { o.str("status") },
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
}
