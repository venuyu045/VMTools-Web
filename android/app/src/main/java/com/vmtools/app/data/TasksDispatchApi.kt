package com.vmtools.app.data

import org.json.JSONArray
import org.json.JSONObject

/**
 * 任务管理（TaskManageView.vue）与调度中心（DispatchCenterView.vue）API 与数据模型。
 *
 * 覆盖：
 * - 手动工作标记：GET /api/tasks/manual-work、PUT /api/tasks/manual-work/{bot_id}
 * - 定时任务 CRUD：GET/POST/PUT/DELETE /api/tasks/scheduled（支持完整编辑）
 * - 定时任务目标下拉：仓库列表 / 物流模板列表 / 地图画任务列表
 * - 调度服务器维护状态机：GET /api/dispatch/server、PUT /api/dispatch/server/config、POST /api/dispatch/server/probe
 * - 调度 Bot 与 AFK：GET /api/dispatch/bots、PUT /api/dispatch/bots/{bot_id}/afk
 * - Bot 任务队列：POST /api/dispatch/queue、PUT /api/dispatch/queue/{id}、
 *   PUT /api/dispatch/bots/{bot_id}/queue/reorder（单事务原子重排）、DELETE /api/dispatch/queue/{id}
 * - 统一任务聚合（含调度统计）：GET /api/tasks/overview
 */

/* ───────────────────────── 任务管理模型 ───────────────────────── */

data class ManualWorkSystemTask(
    val type: String = "",
    val name: String = "",
    val status: String = "",
    val progress: Double? = null,
)

data class ManualWorkBotItem(
    val botId: String = "",
    val name: String = "",
    val status: String = "offline",
    val systemTask: ManualWorkSystemTask? = null,
    val manualWorking: Boolean = false,
    val manualName: String = "",
)

data class ScheduledTaskItem(
    val id: String = "",
    val name: String = "",
    val taskType: String = "scan", // scan | logistics | map_art
    val targetId: String = "",
    val targetName: String = "",
    val botIds: List<String> = emptyList(),
    val scheduleKind: String = "daily", // once | daily | weekly
    val runAt: String? = null,
    val scheduleTime: String = "",
    val scheduleWeekday: Int = 0,
    val scheduleText: String = "",
    val enabled: Boolean = true,
    val autoManage: Boolean = true,
    val lastRunAt: String? = null,
    val createdAt: String? = null,
)

data class ScheduleTargetOption(
    val value: String,
    val label: String,
)

data class ScheduledTaskPayload(
    val name: String,
    val taskType: String,
    val targetId: String,
    val botIds: List<String>,
    val scheduleKind: String,
    val runAt: String? = null,
    val scheduleTime: String = "",
    val scheduleWeekday: Int = 0,
    val autoManage: Boolean = true,
    val enabled: Boolean? = null,
)

/* ───────────────────────── 调度中心模型 ───────────────────────── */

data class DispatchProbeHistoryItem(
    val ts: String = "",
    val stateFrom: String = "",
    val stateTo: String = "",
    val method: String = "",
    val ok: Boolean = false,
    val detail: String = "",
)

data class DispatchServerStatus(
    val state: String = "RUNNING", // RUNNING | SUSPECTED | MAINTENANCE
    val since: String? = null,
    val consecutiveFailures: Int = 0,
    val failureThreshold: Int = 3,
    val probeBotId: String = "",
    val probeIntervalS: Int = 3600,
    val nextProbeAt: String? = null,
    val lastProbeResult: String = "",
    val history: List<DispatchProbeHistoryItem> = emptyList(),
)

data class DispatchInventoryEntry(
    val item: String = "",
    val count: Int = 0,
)

data class DispatchAfkConfig(
    val enabled: Boolean = false,
    val strategy: String = "idle", // idle | wander | command
    val command: String = "",
    val intervalS: Int = 60,
)

data class DispatchQueueItem(
    val id: Int = 0,
    val botId: String = "",
    val taskType: String = "",
    val taskId: String = "",
    val name: String = "",
    val priority: Int = 0,
    val seq: Int = 0,
    val status: String = "queued",
)

data class DispatchBotItem(
    val botId: String = "",
    val name: String = "",
    val engine: String = "mineflayer",
    val online: Boolean = false,
    val health: Double? = null,
    val food: Double? = null,
    val posX: Double? = null,
    val posY: Double? = null,
    val posZ: Double? = null,
    val dimension: String = "",
    val regionLabel: String = "",
    val action: String = "",
    val inventory: List<DispatchInventoryEntry> = emptyList(),
    val updatedAt: String? = null,
    val afk: DispatchAfkConfig = DispatchAfkConfig(),
    val queue: List<DispatchQueueItem> = emptyList(),
)

data class DispatchTaskStats(
    val running: Int = 0,
    val queued: Int = 0,
    val completed: Int = 0,
    val failed: Int = 0,
    val botTotal: Int = 0,
    val botOnline: Int = 0,
    val botIdle: Int = 0,
)

data class DispatchTaskRow(
    val type: String = "",
    val id: String = "",
    val name: String = "",
    val status: String = "",
    val statusLabel: String = "",
    val placed: Long = 0L,
    val total: Long = 0L,
    val percent: Double = 0.0,
    val hasPercent: Boolean = false,
    val botNames: List<String> = emptyList(),
    val pauseReason: String? = null,
    val itemsScanned: Long = 0L,
    val scannedContainers: Int = 0,
    val totalContainers: Int = 0,
    val failedContainers: Int = 0,
    val currentState: String? = null,
    val loopCount: Int = 0,
    val errorMessage: String? = null,
)

data class DispatchOverview(
    val tasks: List<DispatchTaskRow> = emptyList(),
    val stats: DispatchTaskStats = DispatchTaskStats(),
    val server: DispatchServerStatus? = null,
)

/* ───────────────────────── JSON 解析 ───────────────────────── */

private fun JSONObject.optFiniteDoubleOrNull(key: String): Double? {
    if (!has(key) || isNull(key)) return null
    val v = optDouble(key, Double.NaN)
    return if (v.isFinite()) v else null
}

fun parseManualWorkList(o: JSONObject): List<ManualWorkBotItem> {
    val arr = o.optJSONArray("bots") ?: return emptyList()
    val out = ArrayList<ManualWorkBotItem>(arr.length())
    for (i in 0 until arr.length()) {
        val b = arr.optJSONObject(i) ?: continue
        val sys = b.optJSONObject("system_task")
        val man = b.optJSONObject("manual")
        out.add(
            ManualWorkBotItem(
                botId = b.str("bot_id"),
                name = b.str("name"),
                status = b.str("status", "offline"),
                systemTask = sys?.let {
                    ManualWorkSystemTask(
                        type = it.str("type"),
                        name = it.str("name"),
                        status = it.str("status"),
                        progress = it.optFiniteDoubleOrNull("progress"),
                    )
                },
                manualWorking = man?.optBoolean("working", false) ?: false,
                manualName = man?.str("name").orEmpty(),
            )
        )
    }
    return out
}

fun parseScheduledTask(o: JSONObject): ScheduledTaskItem {
    val botsArr = o.optJSONArray("bot_ids")
    val bots = ArrayList<String>()
    if (botsArr != null) {
        for (i in 0 until botsArr.length()) {
            val s = botsArr.optString(i, "").trim()
            if (s.isNotEmpty()) bots.add(s)
        }
    }
    return ScheduledTaskItem(
        id = o.str("id"),
        name = o.str("name"),
        taskType = o.str("task_type", "scan"),
        targetId = o.str("target_id"),
        targetName = o.str("target_name"),
        botIds = bots,
        scheduleKind = o.str("schedule_kind", "daily"),
        runAt = o.strOrNull("run_at")?.takeIf { it.isNotBlank() },
        scheduleTime = o.str("schedule_time"),
        scheduleWeekday = o.int("schedule_weekday", 0),
        scheduleText = o.str("schedule_text"),
        enabled = o.optBoolean("enabled", true),
        autoManage = o.optBoolean("auto_manage", true),
        lastRunAt = o.strOrNull("last_run_at")?.takeIf { it.isNotBlank() },
        createdAt = o.strOrNull("created_at")?.takeIf { it.isNotBlank() },
    )
}

fun parseScheduledTaskList(o: JSONObject): List<ScheduledTaskItem> {
    val arr = o.optJSONArray("tasks") ?: return emptyList()
    val out = ArrayList<ScheduledTaskItem>(arr.length())
    for (i in 0 until arr.length()) {
        val it = arr.optJSONObject(i) ?: continue
        out.add(parseScheduledTask(it))
    }
    return out
}

fun parseDispatchServer(o: JSONObject): DispatchServerStatus {
    val hArr = o.optJSONArray("history")
    val history = ArrayList<DispatchProbeHistoryItem>()
    if (hArr != null) {
        for (i in 0 until hArr.length()) {
            val h = hArr.optJSONObject(i) ?: continue
            history.add(
                DispatchProbeHistoryItem(
                    ts = h.str("ts"),
                    stateFrom = h.str("state_from"),
                    stateTo = h.str("state_to"),
                    method = h.str("method"),
                    ok = h.optBoolean("ok", false),
                    detail = h.str("detail"),
                )
            )
        }
    }
    return DispatchServerStatus(
        state = o.str("state", "RUNNING").ifBlank { "RUNNING" },
        since = o.strOrNull("since")?.takeIf { it.isNotBlank() },
        consecutiveFailures = o.int("consecutive_failures", 0),
        failureThreshold = o.int("failure_threshold", 3).coerceAtLeast(1),
        probeBotId = o.str("probe_bot_id"),
        probeIntervalS = o.int("probe_interval_s", 3600).coerceAtLeast(10),
        nextProbeAt = o.strOrNull("next_probe_at")?.takeIf { it.isNotBlank() },
        lastProbeResult = o.str("last_probe_result"),
        history = history,
    )
}

fun parseDispatchQueueItem(o: JSONObject, fallbackBotId: String = ""): DispatchQueueItem =
    DispatchQueueItem(
        id = o.int("id", 0),
        botId = o.str("bot_id").ifBlank { fallbackBotId },
        taskType = o.str("task_type"),
        taskId = o.str("task_id"),
        name = o.str("name").ifBlank { o.str("task_id") },
        priority = o.int("priority", 0),
        seq = o.int("seq", 0),
        status = o.str("status", "queued"),
    )

fun parseDispatchBots(arr: JSONArray): List<DispatchBotItem> {
    val out = ArrayList<DispatchBotItem>(arr.length())
    for (i in 0 until arr.length()) {
        val o = arr.optJSONObject(i) ?: continue
        val bid = o.str("bot_id")
        val st = o.optJSONObject("status")
        val pos = st?.optJSONObject("position")
        val invArr = st?.optJSONArray("inventory")
        val inv = ArrayList<DispatchInventoryEntry>()
        if (invArr != null) {
            for (j in 0 until invArr.length()) {
                val it = invArr.optJSONObject(j) ?: continue
                inv.add(
                    DispatchInventoryEntry(
                        item = it.str("item"),
                        count = it.int("count", 0),
                    )
                )
            }
        }
        val afkObj = o.optJSONObject("afk")
        val afk = DispatchAfkConfig(
            enabled = afkObj?.optBoolean("enabled", false) ?: false,
            strategy = afkObj?.str("strategy", "idle")?.ifBlank { "idle" } ?: "idle",
            command = afkObj?.str("command").orEmpty(),
            intervalS = (afkObj?.int("interval_s", 60) ?: 60).coerceIn(5, 3600),
        )
        val qArr = o.optJSONArray("queue")
        val queue = ArrayList<DispatchQueueItem>()
        if (qArr != null) {
            for (j in 0 until qArr.length()) {
                val q = qArr.optJSONObject(j) ?: continue
                queue.add(parseDispatchQueueItem(q, bid))
            }
        }
        out.add(
            DispatchBotItem(
                botId = bid,
                name = o.str("name").ifBlank { bid },
                engine = o.str("engine", "mineflayer"),
                online = o.optBoolean("online", false),
                health = st?.optFiniteDoubleOrNull("health"),
                food = st?.optFiniteDoubleOrNull("food"),
                posX = pos?.optFiniteDoubleOrNull("x"),
                posY = pos?.optFiniteDoubleOrNull("y"),
                posZ = pos?.optFiniteDoubleOrNull("z"),
                dimension = st?.str("dimension").orEmpty(),
                regionLabel = st?.str("region_label").orEmpty(),
                action = st?.str("action").orEmpty(),
                inventory = inv,
                updatedAt = st?.strOrNull("updated_at")?.takeIf { it.isNotBlank() },
                afk = afk,
                queue = queue,
            )
        )
    }
    return out
}

fun parseDispatchOverview(o: JSONObject): DispatchOverview {
    val stObj = o.optJSONObject("stats")
    val stats = DispatchTaskStats(
        running = stObj?.int("running", 0) ?: 0,
        queued = stObj?.int("queued", 0) ?: 0,
        completed = stObj?.int("completed", 0) ?: 0,
        failed = stObj?.int("failed", 0) ?: 0,
        botTotal = stObj?.int("bot_total", 0) ?: 0,
        botOnline = stObj?.int("bot_online", 0) ?: 0,
        botIdle = stObj?.int("bot_idle", 0) ?: 0,
    )
    val tArr = o.optJSONArray("tasks")
    val tasks = ArrayList<DispatchTaskRow>()
    if (tArr != null) {
        for (i in 0 until tArr.length()) {
            val t = tArr.optJSONObject(i) ?: continue
            val prog = t.optJSONObject("progress")
            val placed = prog?.lng("placed", 0L) ?: 0L
            val total = prog?.lng("total", 0L) ?: 0L
            val rawPct = prog?.optFiniteDoubleOrNull("percent")
            val hasPct = rawPct != null
            val pct = when {
                rawPct != null -> rawPct.coerceIn(0.0, 100.0)
                total > 0L -> ((placed.toDouble() / total.toDouble()) * 100.0).coerceIn(0.0, 100.0)
                else -> 0.0
            }
            val botsArr = t.optJSONArray("bots")
            val botNames = ArrayList<String>()
            if (botsArr != null) {
                for (j in 0 until botsArr.length()) {
                    val b = botsArr.optJSONObject(j) ?: continue
                    val bn = b.str("bot_name").ifBlank { b.str("bot_id") }
                    if (bn.isNotBlank()) botNames.add(bn)
                }
            }
            tasks.add(
                DispatchTaskRow(
                    type = t.str("type"),
                    id = t.str("id"),
                    name = t.str("name"),
                    status = t.str("status"),
                    statusLabel = t.str("status_label"),
                    placed = placed,
                    total = total,
                    percent = pct,
                    hasPercent = hasPct,
                    botNames = botNames,
                    pauseReason = t.strOrNull("pause_reason")?.takeIf { it.isNotBlank() },
                    itemsScanned = t.lng("items_scanned", 0L),
                    scannedContainers = t.int("scanned_containers", 0),
                    totalContainers = t.int("total_containers", 0),
                    failedContainers = t.int("failed_containers", 0),
                    currentState = t.strOrNull("current_state")?.takeIf { it.isNotBlank() },
                    loopCount = t.int("loop_count", 0),
                    errorMessage = t.strOrNull("error_message")?.takeIf { it.isNotBlank() },
                )
            )
        }
    }
    val srvObj = o.optJSONObject("server")
    val server = if (srvObj != null && srvObj.str("state").isNotBlank()) parseDispatchServer(srvObj) else null
    return DispatchOverview(tasks = tasks, stats = stats, server = server)
}

/* ───────────────────────── API 入口 ───────────────────────── */

object TasksDispatchApi {
    private inline fun <T> map(
        r: ApiResult<JSONObject>,
        transform: (JSONObject) -> T,
    ): ApiResult<T> = when (r) {
        is ApiResult.Err -> r
        is ApiResult.Ok -> try {
            ApiResult.Ok(transform(r.data))
        } catch (e: Exception) {
            ApiResult.Err("数据解析失败：${e.message ?: "返回格式不对"}")
        }
    }

    /* ── 任务管理 ── */

    fun getManualWork(baseUrl: String, token: String): ApiResult<List<ManualWorkBotItem>> =
        map(ApiClient.request("GET", baseUrl, "/api/tasks/manual-work", token = token), ::parseManualWorkList)

    fun setManualWork(
        baseUrl: String,
        token: String,
        botId: String,
        working: Boolean,
        name: String,
    ): ApiResult<Unit> = map(
        ApiClient.request(
            "PUT",
            baseUrl,
            "/api/tasks/manual-work/${ApiClient.encPath(botId)}",
            JSONObject().put("working", working).put("name", name),
            token,
        )
    ) { Unit }

    fun listScheduled(baseUrl: String, token: String): ApiResult<List<ScheduledTaskItem>> =
        map(ApiClient.request("GET", baseUrl, "/api/tasks/scheduled", token = token), ::parseScheduledTaskList)

    private fun scheduledPayloadToJson(p: ScheduledTaskPayload): JSONObject = JSONObject().apply {
        put("name", p.name.trim())
        put("task_type", p.taskType)
        put("target_id", p.targetId)
        put("bot_ids", JSONArray(p.botIds))
        put("schedule_kind", p.scheduleKind)
        if (p.scheduleKind == "once" && !p.runAt.isNullOrBlank()) {
            put("run_at", p.runAt)
        } else {
            put("run_at", JSONObject.NULL)
        }
        put("schedule_time", if (p.scheduleKind == "once") "" else p.scheduleTime)
        put("schedule_weekday", p.scheduleWeekday)
        put("auto_manage", p.autoManage)
        if (p.enabled != null) put("enabled", p.enabled)
    }

    fun createScheduled(baseUrl: String, token: String, payload: ScheduledTaskPayload): ApiResult<ScheduledTaskItem> =
        map(
            ApiClient.request("POST", baseUrl, "/api/tasks/scheduled", scheduledPayloadToJson(payload), token),
            ::parseScheduledTask,
        )

    fun updateScheduled(baseUrl: String, token: String, taskId: String, payload: ScheduledTaskPayload): ApiResult<ScheduledTaskItem> =
        map(
            ApiClient.request(
                "PUT",
                baseUrl,
                "/api/tasks/scheduled/${ApiClient.encPath(taskId)}",
                scheduledPayloadToJson(payload),
                token,
            ),
            ::parseScheduledTask,
        )

    fun patchScheduled(
        baseUrl: String,
        token: String,
        taskId: String,
        enabled: Boolean? = null,
        autoManage: Boolean? = null,
        name: String? = null,
    ): ApiResult<ScheduledTaskItem> {
        val body = JSONObject().apply {
            if (enabled != null) put("enabled", enabled)
            if (autoManage != null) put("auto_manage", autoManage)
            if (name != null) put("name", name)
        }
        return map(
            ApiClient.request("PUT", baseUrl, "/api/tasks/scheduled/${ApiClient.encPath(taskId)}", body, token),
            ::parseScheduledTask,
        )
    }

    fun deleteScheduled(baseUrl: String, token: String, taskId: String): ApiResult<Unit> =
        map(
            ApiClient.request("DELETE", baseUrl, "/api/tasks/scheduled/${ApiClient.encPath(taskId)}", token = token)
        ) { Unit }

    /** 加载定时任务目标选项（兼容仓库/物流模板返回顶层数组，地图画返回对象）。 */
    fun loadTargetOptions(baseUrl: String, token: String, taskType: String): ApiResult<List<ScheduleTargetOption>> {
        return when (taskType) {
            "scan" -> when (val r = ApiClient.requestArray("GET", baseUrl, "/api/warehouses", token = token)) {
                is ApiResult.Err -> r
                is ApiResult.Ok -> {
                    val out = ArrayList<ScheduleTargetOption>()
                    for (i in 0 until r.data.length()) {
                        val o = r.data.optJSONObject(i) ?: continue
                        val id = o.str("warehouse_id")
                        if (id.isNotBlank()) out.add(ScheduleTargetOption(id, o.str("name").ifBlank { id }))
                    }
                    ApiResult.Ok(out)
                }
            }
            "logistics" -> when (
                val r = ApiClient.requestArray("GET", baseUrl, "/api/logistics/task-templates?page=1&page_size=200", token = token)
            ) {
                is ApiResult.Err -> r
                is ApiResult.Ok -> {
                    val out = ArrayList<ScheduleTargetOption>()
                    for (i in 0 until r.data.length()) {
                        val o = r.data.optJSONObject(i) ?: continue
                        val id = o.str("template_id")
                        if (id.isNotBlank()) out.add(ScheduleTargetOption(id, o.str("name").ifBlank { id }))
                    }
                    ApiResult.Ok(out)
                }
            }
            else -> when (val r = ApiClient.mapArtTasks(baseUrl, token)) {
                is ApiResult.Err -> r
                is ApiResult.Ok -> {
                    val out = r.data.tasks.map {
                        ScheduleTargetOption(
                            value = it.taskId,
                            label = "${it.name.ifBlank { it.taskId }}（${it.status}）",
                        )
                    }
                    ApiResult.Ok(out)
                }
            }
        }
    }

    /* ── 调度中心 ── */

    fun getOverview(baseUrl: String, token: String): ApiResult<DispatchOverview> =
        map(ApiClient.request("GET", baseUrl, "/api/tasks/overview", token = token), ::parseDispatchOverview)

    fun getServer(baseUrl: String, token: String): ApiResult<DispatchServerStatus> =
        map(ApiClient.request("GET", baseUrl, "/api/dispatch/server", token = token), ::parseDispatchServer)

    fun updateServerConfig(
        baseUrl: String,
        token: String,
        failureThreshold: Int,
        probeIntervalS: Int,
        probeBotId: String?,
    ): ApiResult<DispatchServerStatus> {
        val body = JSONObject()
            .put("failure_threshold", failureThreshold)
            .put("probe_interval_s", probeIntervalS)
            .put("probe_bot_id", probeBotId?.trim().orEmpty())
        return map(
            ApiClient.request("PUT", baseUrl, "/api/dispatch/server/config", body, token),
            ::parseDispatchServer,
        )
    }

    fun probeServer(baseUrl: String, token: String): ApiResult<DispatchServerStatus> =
        map(
            ApiClient.request("POST", baseUrl, "/api/dispatch/server/probe", JSONObject(), token),
            ::parseDispatchServer,
        )

    fun listDispatchBots(baseUrl: String, token: String): ApiResult<List<DispatchBotItem>> =
        when (val r = ApiClient.requestArray("GET", baseUrl, "/api/dispatch/bots", token = token)) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> try {
                ApiResult.Ok(parseDispatchBots(r.data))
            } catch (e: Exception) {
                ApiResult.Err("数据解析失败：${e.message ?: "返回格式不对"}")
            }
        }

    fun saveAfk(baseUrl: String, token: String, botId: String, cfg: DispatchAfkConfig): ApiResult<Unit> {
        val body = JSONObject()
            .put("enabled", cfg.enabled)
            .put("strategy", cfg.strategy)
            .put("command", cfg.command.trim())
            .put("interval_s", cfg.intervalS.coerceIn(5, 3600))
        return map(
            ApiClient.request("PUT", baseUrl, "/api/dispatch/bots/${ApiClient.encPath(botId)}/afk", body, token)
        ) { Unit }
    }

    fun addQueue(
        baseUrl: String,
        token: String,
        botId: String,
        taskType: String,
        taskId: String,
        priority: Int,
    ): ApiResult<DispatchQueueItem> {
        val body = JSONObject()
            .put("bot_id", botId)
            .put("task_type", taskType)
            .put("task_id", taskId)
            .put("priority", priority)
        return map(
            ApiClient.request("POST", baseUrl, "/api/dispatch/queue", body, token),
            ::parseDispatchQueueItem,
        )
    }

    fun updateQueue(
        baseUrl: String,
        token: String,
        queueId: Int,
        priority: Int? = null,
        seq: Int? = null,
        botId: String? = null,
    ): ApiResult<Unit> {
        val body = JSONObject().apply {
            if (priority != null) put("priority", priority)
            if (seq != null) put("seq", seq)
            if (!botId.isNullOrBlank()) put("bot_id", botId)
        }
        return map(
            ApiClient.request("PUT", baseUrl, "/api/dispatch/queue/$queueId", body, token)
        ) { Unit }
    }

    fun reorderQueue(
        baseUrl: String,
        token: String,
        botId: String,
        orderedQueueIds: List<Int>,
    ): ApiResult<Unit> {
        val body = JSONObject().put("queue_ids", JSONArray(orderedQueueIds))
        return map(
            ApiClient.request("PUT", baseUrl, "/api/dispatch/bots/${ApiClient.encPath(botId)}/queue/reorder", body, token)
        ) { Unit }
    }

    fun deleteQueue(baseUrl: String, token: String, queueId: Int): ApiResult<Unit> =
        map(ApiClient.request("DELETE", baseUrl, "/api/dispatch/queue/$queueId", token = token)) { Unit }

    fun deleteMapArtTask(baseUrl: String, token: String, taskId: String): ApiResult<Unit> =
        map(ApiClient.request("DELETE", baseUrl, "/api/build/map-art/tasks/${ApiClient.encPath(taskId)}", token = token)) { Unit }
}
