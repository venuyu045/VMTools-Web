package com.vmtools.app.data

import org.json.JSONArray
import org.json.JSONObject

/* ───────────────────────── 通用 JSON 小工具（对缺字段/空值宽容） ───────────────────────── */

internal fun JSONObject.str(key: String, def: String = ""): String =
    if (isNull(key)) def else optString(key, def)

internal fun JSONObject.num(key: String, def: Double = 0.0): Double =
    if (isNull(key)) def else optDouble(key, Double.NaN).takeIf { it.isFinite() } ?: def

internal fun JSONObject.int(key: String, def: Int = 0): Int =
    if (isNull(key)) def else optInt(key, def)

internal fun JSONObject.lng(key: String, def: Long = 0L): Long =
    if (isNull(key)) def else optLong(key, def)

internal fun JSONObject.bool(key: String, def: Boolean = false): Boolean =
    if (isNull(key)) def else optBoolean(key, def)

internal fun JSONObject.numOrNull(key: String): Double? =
    if (isNull(key)) null else optDouble(key, Double.NaN).takeIf { it.isFinite() }

internal fun JSONObject.intOrNull(key: String): Int? =
    if (isNull(key)) null else optInt(key)

internal fun JSONObject.lngOrNull(key: String): Long? =
    if (isNull(key)) null else optLong(key)

internal fun JSONObject.strOrNull(key: String): String? =
    if (isNull(key)) null else optString(key, "")

private fun JSONObject.obj(key: String): JSONObject = optJSONObject(key) ?: JSONObject()

private fun JSONObject.objList(key: String): List<JSONObject> {
    val arr = optJSONArray(key) ?: return emptyList()
    val out = ArrayList<JSONObject>(arr.length())
    for (i in 0 until arr.length()) {
        val o = arr.optJSONObject(i)
        if (o != null) out.add(o)
    }
    return out
}

private fun JSONArray.intList(): List<Int> {
    val out = ArrayList<Int>(length())
    for (i in 0 until length()) out.add(optInt(i, 0))
    return out
}

/* ───────────────────────── 登录 / 用户 ───────────────────────── */

data class LoginResult(
    val token: String,
    val userId: String,
    val gameId: String,
    val role: String,
)

data class UserInfo(
    val id: String = "",
    val gameId: String = "",
    val displayName: String = "",
    val role: String = "",
    val status: String = "",
    val organizationId: String? = null,
    val lastSeenAt: String? = null,
)

fun parseUserInfo(o: JSONObject): UserInfo = UserInfo(
    id = o.str("id"),
    gameId = o.str("game_id"),
    displayName = o.str("display_name"),
    role = o.str("role"),
    status = o.str("status"),
    organizationId = o.strOrNull("organization_id"),
    lastSeenAt = o.strOrNull("last_seen_at"),
)

/* ───────────────────────── 数据版本号 /api/app/revision ───────────────────────── */

data class AppRevisionSnapshot(
    val revision: String = "",
    val parts: Map<String, String> = emptyMap(),
)

fun parseAppRevision(o: JSONObject): AppRevisionSnapshot {
    val partsObj = o.optJSONObject("parts")
    val map = HashMap<String, String>()
    if (partsObj != null) {
        val keys = partsObj.keys()
        while (keys.hasNext()) {
            val k = keys.next()
            val v = partsObj.opt(k)
            if (v != null && v != JSONObject.NULL) {
                map[k] = v.toString()
            }
        }
    }
    return AppRevisionSnapshot(revision = o.str("revision"), parts = map)
}

/* ───────────────────────── 主页 /api/app/home/summary ───────────────────────── */

data class HomeStats(
    val onlineBots: Int = 0,
    val totalBots: Int = 0,
    val onlinePlayers: Int = 0,
    val warehouses: Int = 0,
    val totalItems: Long = 0,
)

data class HomeCurrentTask(
    val taskId: String = "",
    val name: String = "",
    val status: String = "",
    val percent: Double = 0.0,
    val placed: Long = 0,
    val total: Long = 0,
    val rate: Double = 0.0,
    val etaSeconds: Long? = null,
    val sizeX: Int = 0,
    val sizeZ: Int = 0,
    val botName: String = "",
    // v0.6.0 跨任务类型支持（全部带默认值，兼容旧缓存）
    val taskType: String = "map_art",
    val typeLabel: String = "地图画",
    val statusLabel: String = "",
    val sizeY: Int = 0,
    val progressText: String = "",
    val updatedAt: String = "",
    val finishedAt: String = "",
    val warehouseId: String = "",
    val errorMessage: String = "",
)

data class HomeQuick(
    val mfOnline: Int = 0,
    val mfTotal: Int = 0,
    val mccOnline: Int = 0,
    val mccTotal: Int = 0,
    val dispatchQueue: Int = 0,
    val mapArtRunning: Int = 0,
    val projectionRunning: Int = 0,
    val scanRunning: Int = 0,
    val logisticsRunning: Int = 0,
    val autoTradeRunning: Int = 0,
    val manualRunning: Int = 0,
    val totalRunning: Int = 0,
)

data class ActivityItem(
    val kind: String = "",
    val text: String = "",
    val time: String = "",
    val targetId: String = "",
    val status: String = "",
)

data class HomeSummary(
    val generatedAt: String = "",
    val stats: HomeStats = HomeStats(),
    val currentTask: HomeCurrentTask? = null,
    val activeTasks: List<HomeCurrentTask> = emptyList(),
    val pausedOrQueuedCount: Int = 0,
    val quick: HomeQuick = HomeQuick(),
    val recentActivity: List<ActivityItem> = emptyList(),
)

private fun parseHomeCurrentTask(it: JSONObject): HomeCurrentTask = HomeCurrentTask(
    taskId = it.str("task_id"),
    name = it.str("name"),
    status = it.str("status"),
    percent = it.num("percent"),
    placed = it.lng("placed"),
    total = it.lng("total"),
    rate = it.num("rate"),
    etaSeconds = it.lngOrNull("eta_seconds"),
    sizeX = it.int("size_x"),
    sizeZ = it.int("size_z"),
    botName = it.str("bot_name"),
    taskType = it.str("task_type", "map_art").ifBlank { "map_art" },
    typeLabel = it.str("type_label"),
    statusLabel = it.str("status_label"),
    sizeY = it.int("size_y"),
    progressText = it.str("progress_text"),
    updatedAt = it.str("updated_at"),
    finishedAt = it.str("finished_at"),
    warehouseId = it.str("warehouse_id"),
    errorMessage = it.str("error_message"),
)

fun parseHomeSummary(o: JSONObject): HomeSummary {
    val st = o.obj("stats")
    val q = o.obj("quick")
    val qmf = q.obj("mf_bots")
    val qmcc = q.obj("mcc_instances")
    val ct = o.optJSONObject("current_task")?.takeIf { it.length() > 0 }
    val mapArtRun = q.int("map_art_running")
    val projRun = q.int("projection_running")
    val scanRun = q.int("scan_running")
    val logiRun = q.int("logistics_running")
    val tradeRun = q.int("auto_trade_running")
    val manualRun = q.int("manual_running")
    val totalRun = q.int("total_running", mapArtRun + projRun + scanRun + logiRun + tradeRun + manualRun)
    return HomeSummary(
        generatedAt = o.str("generated_at"),
        stats = HomeStats(
            onlineBots = st.int("online_bots"),
            totalBots = st.int("total_bots"),
            onlinePlayers = st.int("online_players"),
            warehouses = st.int("warehouses"),
            totalItems = st.lng("total_items"),
        ),
        currentTask = ct?.let(::parseHomeCurrentTask),
        activeTasks = o.objList("active_tasks").map(::parseHomeCurrentTask),
        pausedOrQueuedCount = o.int("paused_or_queued_count"),
        quick = HomeQuick(
            mfOnline = qmf.int("online"),
            mfTotal = qmf.int("total"),
            mccOnline = qmcc.int("online"),
            mccTotal = qmcc.int("total"),
            dispatchQueue = q.int("dispatch_queue"),
            mapArtRunning = mapArtRun,
            projectionRunning = projRun,
            scanRunning = scanRun,
            logisticsRunning = logiRun,
            autoTradeRunning = tradeRun,
            manualRunning = manualRun,
            totalRunning = totalRun,
        ),
        recentActivity = o.objList("recent_activity").map {
            ActivityItem(
                kind = it.str("kind"),
                text = it.str("text"),
                time = it.str("time"),
                targetId = it.str("target_id"),
                status = it.str("status"),
            )
        },
    )
}

/* ───────────────────────── 统一任务中心 /api/app/tasks/overview ───────────────────────── */

data class UnifiedTaskBot(
    val botId: String = "",
    val botName: String = "",
    val state: String = "",
)

data class UnifiedTaskItem(
    val type: String = "",
    val typeLabel: String = "",
    val id: String = "",
    val name: String = "",
    val status: String = "",
    val statusLabel: String = "",
    val percent: Double = 0.0,
    val placed: Long = 0,
    val total: Long = 0,
    val rate: Double = 0.0,
    val etaSeconds: Long? = null,
    val sizeX: Int = 0,
    val sizeY: Int = 0,
    val sizeZ: Int = 0,
    val bots: List<UnifiedTaskBot> = emptyList(),
    val botName: String = "",
    val progressText: String = "",
    val errorMessage: String = "",
    val pauseReason: String? = null,
    val warehouseId: String = "",
    val currentState: String = "",
    val loopCount: Int = 0,
    val itemsScanned: Long = 0,
    val totalBought: Long = 0,
    val totalDropped: Long = 0,
    val updatedAt: String = "",
    val finishedAt: String = "",
)

data class UnifiedTaskStats(
    val total: Int = 0,
    val running: Int = 0,
    val paused: Int = 0,
    val queued: Int = 0,
    val completed: Int = 0,
    val failed: Int = 0,
    val byType: Map<String, Int> = emptyMap(),
)

data class UnifiedTasksOverview(
    val generatedAt: String = "",
    val stats: UnifiedTaskStats = UnifiedTaskStats(),
    val tasks: List<UnifiedTaskItem> = emptyList(),
    val total: Int = 0,
)

fun parseUnifiedTasksOverview(o: JSONObject): UnifiedTasksOverview {
    val st = o.obj("stats")
    val byTypeObj = st.optJSONObject("by_type")
    val byType = HashMap<String, Int>()
    if (byTypeObj != null) {
        val keys = byTypeObj.keys()
        while (keys.hasNext()) {
            val k = keys.next()
            byType[k] = byTypeObj.optInt(k, 0)
        }
    }
    return UnifiedTasksOverview(
        generatedAt = o.str("generated_at"),
        stats = UnifiedTaskStats(
            total = st.int("total"),
            running = st.int("running"),
            paused = st.int("paused"),
            queued = st.int("queued"),
            completed = st.int("completed"),
            failed = st.int("failed"),
            byType = byType,
        ),
        tasks = o.objList("tasks").map { t ->
            UnifiedTaskItem(
                type = t.str("type"),
                typeLabel = t.str("type_label"),
                id = t.str("id"),
                name = t.str("name"),
                status = t.str("status"),
                statusLabel = t.str("status_label"),
                percent = t.num("percent"),
                placed = t.lng("placed"),
                total = t.lng("total"),
                rate = t.num("rate"),
                etaSeconds = t.lngOrNull("eta_seconds"),
                sizeX = t.int("size_x"),
                sizeY = t.int("size_y"),
                sizeZ = t.int("size_z"),
                bots = t.objList("bots").map { b ->
                    UnifiedTaskBot(
                        botId = b.str("bot_id"),
                        botName = b.str("bot_name"),
                        state = b.str("state"),
                    )
                },
                botName = t.str("bot_name"),
                progressText = t.str("progress_text"),
                errorMessage = t.str("error_message"),
                pauseReason = t.strOrNull("pause_reason"),
                warehouseId = t.str("warehouse_id"),
                currentState = t.str("current_state"),
                loopCount = t.int("loop_count"),
                itemsScanned = t.lng("items_scanned"),
                totalBought = t.lng("total_bought"),
                totalDropped = t.lng("total_dropped"),
                updatedAt = t.str("updated_at"),
                finishedAt = t.str("finished_at"),
            )
        },
        total = o.int("total"),
    )
}

/* ───────────────────────── MF Bot 管理 /api/app/mf-bots（mcc-instances 同构） ───────────────────────── */

data class MfBotSummary(
    val total: Int = 0,
    val online: Int = 0,
    val offline: Int = 0,
    val error: Int = 0,
)

data class MfBotTask(
    val taskId: String = "",
    val name: String = "",
    val progress: Double = 0.0,
)

data class BotPosition(
    val x: Double = 0.0,
    val y: Double = 0.0,
    val z: Double = 0.0,
)

data class MfBotItem(
    val instanceId: String = "",
    val slug: String = "",
    val displayName: String = "",
    val botEngine: String = "",
    // ── v0.3.0 新增字段（_instance_item 新增，供 Bot 管理全量功能调用 bot 级接口）──
    val botId: String = "",
    val mcpPort: Int = 0,
    val mcServerHost: String = "",
    val mcServerPort: Int = 25565,
    val accountProfileId: String = "",
    val binaryMode: String = "",
    val status: String = "",
    val online: Boolean = false,
    val mcUsername: String = "",
    val server: String = "",
    val mcVersion: String = "",
    val task: MfBotTask? = null,
    val inventoryUsed: Int? = null,
    val inventoryTotal: Int? = null,
    val health: Double? = null,
    val food: Double? = null,
    val position: BotPosition? = null,
    val latencyMs: Long? = null,
    // ── v0.2.0 新增字段（GET /api/app/mf-bots 与 mcc-instances 的 item）──
    val autoReconnect: Boolean = false,
    val action: String = "",
    val dimension: String = "",
    val regionLabel: String = "",
    val inventoryItems: List<BotInventoryItem> = emptyList(),
    val lastStartedAt: String = "",
    val lastStoppedAt: String = "",
    val lastHeartbeatAt: String = "",
    val pid: Long? = null,
)

/** 实例 item 里的背包摘要项（只有 item 名 + 数量）。 */
data class BotInventoryItem(
    val item: String = "",
    val count: Int = 0,
)

data class MfBotsResponse(
    val summary: MfBotSummary = MfBotSummary(),
    val items: List<MfBotItem> = emptyList(),
)

/** 单个实例 item → 模型（列表项与详情接口共用同一结构）。 */
fun parseMfBotItem(o: JSONObject): MfBotItem {
    val t = o.optJSONObject("task")?.takeIf { t0 -> t0.length() > 0 }
    val p = o.optJSONObject("position")
    return MfBotItem(
        instanceId = o.str("instance_id"),
        slug = o.str("slug"),
        displayName = o.str("display_name").ifBlank { o.str("slug") },
        botEngine = o.str("bot_engine"),
        botId = o.str("bot_id"),
        mcpPort = o.int("mcp_port"),
        mcServerHost = o.str("mc_server_host"),
        mcServerPort = o.int("mc_server_port", 25565),
        accountProfileId = o.str("account_profile_id"),
        binaryMode = o.str("binary_mode"),
        status = o.str("status"),
        online = o.bool("online"),
        mcUsername = o.str("mc_username"),
        server = o.str("server"),
        mcVersion = o.str("mc_version"),
        task = t?.let { x -> MfBotTask(x.str("task_id"), x.str("name"), x.num("progress")) },
        inventoryUsed = o.intOrNull("inventory_used"),
        inventoryTotal = o.intOrNull("inventory_total"),
        health = o.numOrNull("health"),
        food = o.numOrNull("food"),
        position = p?.takeIf { !it.isNull("x") || !it.isNull("y") || !it.isNull("z") }
            ?.let { x -> BotPosition(x.num("x"), x.num("y"), x.num("z")) },
        latencyMs = o.lngOrNull("latency_ms"),
        autoReconnect = o.bool("auto_reconnect"),
        action = o.str("action"),
        dimension = o.str("dimension"),
        regionLabel = o.str("region_label"),
        inventoryItems = o.objList("inventory_items").map { x ->
            BotInventoryItem(item = x.str("item"), count = x.int("count"))
        },
        lastStartedAt = o.str("last_started_at"),
        lastStoppedAt = o.str("last_stopped_at"),
        lastHeartbeatAt = o.str("last_heartbeat_at"),
        pid = o.lngOrNull("pid"),
    )
}

fun parseMfBots(o: JSONObject): MfBotsResponse {
    val sm = o.obj("summary")
    return MfBotsResponse(
        summary = MfBotSummary(
            total = sm.int("total"),
            online = sm.int("online"),
            offline = sm.int("offline"),
            error = sm.int("error"),
        ),
        items = o.objList("items").map { parseMfBotItem(it) },
    )
}

/* ───────────────────────── 地图画任务：列表 / summary / preview ───────────────────────── */

data class MapArtTaskItem(
    val taskId: String = "",
    val name: String = "",
    val status: String = "",
    val percent: Double = 0.0,
    val placed: Long = 0,
    val total: Long = 0,
    val sizeX: Int = 0,
    val sizeZ: Int = 0,
    val updatedAt: String = "",
)

data class MapArtTasksResponse(
    val tasks: List<MapArtTaskItem> = emptyList(),
    val total: Int = 0,
)

fun parseMapArtTasks(o: JSONObject): MapArtTasksResponse = MapArtTasksResponse(
    tasks = o.objList("tasks").map {
        MapArtTaskItem(
            taskId = it.str("task_id"),
            name = it.str("name"),
            status = it.str("status"),
            percent = it.num("percent"),
            placed = it.lng("placed"),
            total = it.lng("total"),
            sizeX = it.int("size_x"),
            sizeZ = it.int("size_z"),
            updatedAt = it.str("updated_at"),
        )
    },
    total = o.int("total"),
)

data class MapArtBand(val x0: Int = 0, val z0: Int = 0, val x1: Int = 0, val z1: Int = 0)

data class MapArtBot(
    val botId: String = "",
    val botName: String = "",
    val state: String = "",
    val x: Double? = null,
    val y: Double? = null,
    val z: Double? = null,
    val band: List<Int>? = null,
    val rate: Double = 0.0,
)

data class MapArtMaterial(
    val itemId: String = "",
    val displayName: String = "",
    val required: Long = 0,
    val placed: Long = 0,
    val colorHex: String = "",
)

data class MapArtSummary(
    val taskId: String = "",
    val name: String = "",
    val status: String = "",
    val buildMode: String = "",
    val pauseReason: String? = null,
    val errorMessage: String = "",
    val percent: Double = 0.0,
    val placed: Long = 0,
    val total: Long = 0,
    val verified: Long = 0,
    val rate: Double = 0.0,
    val etaSeconds: Long? = null,
    val sizeX: Int = 0,
    val sizeZ: Int = 0,
    val originX: Double = 0.0,
    val originY: Double = 0.0,
    val originZ: Double = 0.0,
    // ── v0.2.0 新增 summary 字段（§2.1 契约）──
    val rotation: Int = 0,
    val elapsedSeconds: Double = 0.0,
    val avgRate: Double = 0.0,
    val netRate: Double = 0.0,
    val netEtaSeconds: Long? = null,
    val startedAt: String = "",
    val completedAt: String = "",
    val canRestart: Boolean = false,
    val bots: List<MapArtBot> = emptyList(),
    val bands: List<MapArtBand> = emptyList(),
    val materials: List<MapArtMaterial> = emptyList(),
    val updatedAt: String = "",
)

fun parseMapArtSummary(o: JSONObject): MapArtSummary {
    val size = o.obj("size")
    val origin = o.obj("origin")
    return MapArtSummary(
        taskId = o.str("task_id"),
        name = o.str("name"),
        status = o.str("status"),
        buildMode = o.str("build_mode"),
        pauseReason = o.strOrNull("pause_reason"),
        errorMessage = o.str("error_message"),
        percent = o.num("percent"),
        placed = o.lng("placed"),
        total = o.lng("total"),
        verified = o.lng("verified"),
        rate = o.num("rate"),
        etaSeconds = o.lngOrNull("eta_seconds"),
        sizeX = size.int("x"),
        sizeZ = size.int("z"),
        originX = origin.num("x"),
        originY = origin.num("y"),
        originZ = origin.num("z"),
        rotation = o.int("rotation"),
        elapsedSeconds = o.num("elapsed_seconds"),
        avgRate = o.num("avg_rate"),
        netRate = o.num("net_rate"),
        netEtaSeconds = o.lngOrNull("net_eta_seconds"),
        startedAt = o.str("started_at"),
        completedAt = o.str("completed_at"),
        canRestart = o.bool("can_restart"),
        bots = o.objList("bots").map {
            MapArtBot(
                botId = it.str("bot_id"),
                botName = it.str("bot_name"),
                state = it.str("state"),
                x = it.numOrNull("x"),
                y = it.numOrNull("y"),
                z = it.numOrNull("z"),
                band = it.optJSONArray("band")?.intList(),
                rate = it.num("rate"),
            )
        },
        bands = o.objList("bands").map {
            MapArtBand(it.int("x0"), it.int("z0"), it.int("x1"), it.int("z1"))
        },
        materials = o.objList("materials").map {
            MapArtMaterial(
                itemId = it.str("item_id"),
                displayName = it.str("display_name"),
                required = it.lng("required"),
                placed = it.lng("placed"),
                colorHex = it.str("color_hex"),
            )
        },
        updatedAt = o.str("updated_at"),
    )
}

/** 2D 预览：palette 是颜色表，runs 的每条 = [z, x0, x1, palette_index]。 */
data class MapArtPreview(
    val taskId: String = "",
    val width: Int = 0,
    val height: Int = 0,
    val gridW: Int = 0,
    val gridH: Int = 0,
    val scale: Int = 1,
    val palette: List<String> = emptyList(),
    val runs: List<IntArray> = emptyList(),
    val version: Int = 0,
)

fun parseMapArtPreview(o: JSONObject): MapArtPreview {
    val pal = o.optJSONArray("palette")
    val palette = ArrayList<String>(pal?.length() ?: 0)
    if (pal != null) for (i in 0 until pal.length()) palette.add(pal.optString(i, ""))
    val runsArr = o.optJSONArray("runs")
    val runs = ArrayList<IntArray>(runsArr?.length() ?: 0)
    if (runsArr != null) {
        for (i in 0 until runsArr.length()) {
            val r = runsArr.optJSONArray(i) ?: continue
            if (r.length() >= 4) runs.add(intArrayOf(r.optInt(0), r.optInt(1), r.optInt(2), r.optInt(3)))
        }
    }
    return MapArtPreview(
        taskId = o.str("task_id"),
        width = o.int("width"),
        height = o.int("height"),
        gridW = o.int("grid_w"),
        gridH = o.int("grid_h"),
        scale = o.int("scale", 1),
        palette = palette,
        runs = runs,
        version = o.int("version"),
    )
}

data class ControlResult(val status: String = "", val message: String = "")

/* ───────────────────────── v0.2.0：地图画日志 / Bot 背包 / 实例动作 ───────────────────────── */

/** GET /api/app/map-art/tasks/{id}/logs 的单条日志。 */
data class MapArtLogEntry(
    val botName: String = "",
    val level: String = "",
    val message: String = "",
    val ts: String = "",
)

data class MapArtLogsResponse(
    val logs: List<MapArtLogEntry> = emptyList(),
    val count: Int = 0,
)

fun parseMapArtLogs(o: JSONObject): MapArtLogsResponse = MapArtLogsResponse(
    logs = o.objList("logs").map {
        MapArtLogEntry(
            botName = it.str("bot_name"),
            level = it.str("level"),
            message = it.str("message"),
            ts = it.str("ts"),
        )
    },
    count = o.int("count"),
)

/** GET /api/app/map-art/tasks/{id}/bots/inventory 的单格物品。 */
data class MapArtInventoryItem(
    val slot: Int? = null,
    val name: String = "",
    val count: Int = 0,
)

/** 单个 Bot 的背包快照。 */
data class MapArtBotInventoryBot(
    val botId: String = "",
    val botName: String = "",
    val items: List<MapArtInventoryItem> = emptyList(),
    val totalItems: Int = 0,
    val emptySlots: Int = 0,
    val totalSlots: Int = 0,
    val health: Double? = null,
    val food: Double? = null,
)

data class MapArtBotInventory(
    val bots: List<MapArtBotInventoryBot> = emptyList(),
)

fun parseMapArtBotInventory(o: JSONObject): MapArtBotInventory = MapArtBotInventory(
    bots = o.objList("bots").map { b ->
        MapArtBotInventoryBot(
            botId = b.str("bot_id"),
            botName = b.str("bot_name"),
            items = b.objList("items").map {
                MapArtInventoryItem(
                    slot = it.intOrNull("slot"),
                    name = it.str("name"),
                    count = it.int("count"),
                )
            },
            totalItems = b.int("total_items"),
            emptySlots = b.int("empty_slots"),
            totalSlots = b.int("total_slots"),
            health = b.numOrNull("health"),
            food = b.numOrNull("food"),
        )
    },
)

/** GET /api/mcc/instances/{id}/terminal/history 的单行终端历史。 */
data class TerminalLogLine(
    val seq: Int = 0,
    val stream: String = "",
    val content: String = "",
    val createdAt: String = "",
)

data class TerminalHistoryResponse(
    val items: List<TerminalLogLine> = emptyList(),
    val lastSeq: Int = 0,
)

fun parseTerminalHistory(o: JSONObject): TerminalHistoryResponse = TerminalHistoryResponse(
    items = o.objList("items").map {
        TerminalLogLine(
            seq = it.int("seq"),
            stream = it.str("stream"),
            content = it.str("content"),
            createdAt = it.str("created_at"),
        )
    },
    lastSeq = o.int("last_seq"),
)

/** 实例启动 / 停止 / 重启的返回（MccStartStopResponse 的 App 侧精简）。 */
data class InstanceActionResult(
    val status: String = "",
    val pid: Long? = null,
    val mcpPort: Int = 0,
    val message: String = "",
)

/* ───────────────────────── v0.4.0：Bot 状态总览（/api/mcc-bots/status/overview） ───────────────────────── */

/** 最近领地（MccBotStatusItem.nearest_residence）。 */
data class BotStatusNearestResidence(
    val label: String = "",
    val owner: String = "",
    val world: String = "",
    val distance: Double = 0.0,
    val position: BotPosition? = null,
)

/** 当前工作（MccBotStatusItem.current_task）。 */
data class BotStatusTask(
    val type: String = "",
    val name: String = "",
    val status: String = "",
    val progress: Double? = null,
)

/** GET /api/mcc-bots/status/overview 的单个 bot 条目（多个字段可能为 null）。 */
data class BotStatusItem(
    val botId: String = "",
    val name: String = "",
    val status: String = "",
    val mcUsername: String = "",
    val currentHealth: Double? = null,
    val currentFood: Int? = null,
    val currentLocation: BotPosition? = null,
    val mcpPort: Int? = null,
    val viewerPort: Int? = null,
    val lastHeartbeat: String? = null,
    val nearestResidence: BotStatusNearestResidence? = null,
    val currentTask: BotStatusTask? = null,
)

/** GET /api/mcc-bots/status/overview 的响应：{items:[...], residences_total}。 */
data class BotStatusOverview(
    val items: List<BotStatusItem> = emptyList(),
    val residencesTotal: Int = 0,
)

fun parseBotStatusOverview(o: JSONObject): BotStatusOverview = BotStatusOverview(
    items = o.objList("items").map { it ->
        val loc = it.optJSONObject("current_location")
        val nr = it.optJSONObject("nearest_residence")
        val task = it.optJSONObject("current_task")
        BotStatusItem(
            botId = it.str("bot_id"),
            name = it.str("name"),
            status = it.str("status"),
            mcUsername = it.str("mc_username"),
            currentHealth = it.numOrNull("current_health"),
            currentFood = it.intOrNull("current_food"),
            currentLocation = loc?.takeIf { !it.isNull("x") || !it.isNull("y") || !it.isNull("z") }
                ?.let { l -> BotPosition(l.num("x"), l.num("y"), l.num("z")) },
            mcpPort = it.intOrNull("mcp_port"),
            viewerPort = it.intOrNull("viewer_port"),
            lastHeartbeat = it.strOrNull("last_heartbeat"),
            nearestResidence = nr?.let { r ->
                BotStatusNearestResidence(
                    label = r.str("label"),
                    owner = r.str("owner"),
                    world = r.str("world"),
                    distance = r.num("distance"),
                    position = r.optJSONObject("position")
                        ?.takeIf { !it.isNull("x") || !it.isNull("y") || !it.isNull("z") }
                        ?.let { p -> BotPosition(p.num("x"), p.num("y"), p.num("z")) },
                )
            },
            currentTask = task?.let { t ->
                BotStatusTask(
                    type = t.str("type"),
                    name = t.str("name"),
                    status = t.str("status"),
                    progress = t.numOrNull("progress"),
                )
            },
        )
    },
    residencesTotal = o.int("residences_total"),
)
