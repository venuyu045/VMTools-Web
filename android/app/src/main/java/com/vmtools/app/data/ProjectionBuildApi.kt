package com.vmtools.app.data

import org.json.JSONObject
import java.net.URLEncoder

/**
 * v0.5.0 · 投影建造 2.0（ProjectionBuildView → App）的 API 与数据模型。
 *
 * 对应后端 /api/projection-build 路由（全部 require_admin）：
 *   GET    /api/projection-build/tasks
 *   POST   /api/projection-build/tasks
 *   GET    /api/projection-build/tasks/{task_id}/status
 *   POST   /api/projection-build/tasks/{task_id}/start | pause | resume | stop
 *   DELETE /api/projection-build/tasks/{task_id}
 *
 * 走 ApiClient.request（HttpURLConnection + org.json），无第三方依赖。
 */

/** 任务级 config（后端 _merge_config 的默认五项：range / blocksPerTick / allow_scaffold / stair_facing_mode / verify）。 */
data class ProjectionBuildConfig(
    val range: Int = 4,
    val blocksPerTick: Int = 8,
    val allowScaffold: Boolean = false,
    val stairFacingMode: String = "stand",
    val verify: Boolean = true,
)

/** 投影建造任务（列表 / 详情 / status 同构；printerStatus 仅 /status 返回，可能为 null）。 */
data class ProjectionBuildTask(
    val taskId: String = "",
    val name: String = "",
    val description: String = "",
    val status: String = "",
    val litematicPath: String = "",
    val originX: Int = 0,
    val originY: Int = 0,
    val originZ: Int = 0,
    val sizeX: Int = 0,
    val sizeY: Int = 0,
    val sizeZ: Int = 0,
    val totalBlocks: Long = 0,
    val placedBlocks: Long = 0,
    val verifiedBlocks: Long = 0,
    val failedBlocks: Long = 0,
    val skippedBlocks: Long = 0,
    val botId: String = "",
    val config: ProjectionBuildConfig = ProjectionBuildConfig(),
    val errorMessage: String = "",
    val createdAt: String = "",
    val startedAt: String = "",
    val completedAt: String = "",
    val updatedAt: String = "",
    val printerStatus: JSONObject? = null,
)

/** GET /api/projection-build/tasks → {"tasks":[...],"total":N}。 */
data class ProjectionBuildTaskListResponse(
    val tasks: List<ProjectionBuildTask> = emptyList(),
    val total: Int = 0,
)

/**
 * 控制类接口（start / pause / resume / stop / delete）的返回。
 * 注意：HTTP 200 的 JSON 里也可能 success=false —— message 必须展示给用户，不能只看 HTTP 码。
 */
data class ProjectionBuildActionResult(
    val success: Boolean = true,
    val taskId: String = "",
    val status: String = "",
    val message: String = "",
)

/** 解析任务级 config（缺字段按后端默认值兜底）。 */
private fun parseProjectionBuildConfig(raw: JSONObject?): ProjectionBuildConfig {
    if (raw == null) return ProjectionBuildConfig()
    return ProjectionBuildConfig(
        range = raw.int("range", 4),
        blocksPerTick = raw.int("blocksPerTick", 8),
        allowScaffold = raw.bool("allow_scaffold", false),
        stairFacingMode = raw.str("stair_facing_mode", "stand").ifBlank { "stand" },
        verify = raw.bool("verify", true),
    )
}

/** 单个任务 JSON → ProjectionBuildTask（对 null / 缺字段宽容）。 */
fun parseProjectionBuildTask(o: JSONObject): ProjectionBuildTask {
    // config 正常是 dict；也兼容旧接口的 config_json 字符串形态。
    val cfgObj = o.optJSONObject("config")
        ?: runCatching { JSONObject(o.str("config_json")) }.getOrNull()
    return ProjectionBuildTask(
        taskId = o.str("task_id"),
        name = o.str("name"),
        description = o.str("description"),
        status = o.str("status"),
        litematicPath = o.str("litematic_path"),
        originX = o.int("origin_x"),
        originY = o.int("origin_y"),
        originZ = o.int("origin_z"),
        sizeX = o.int("size_x"),
        sizeY = o.int("size_y"),
        sizeZ = o.int("size_z"),
        totalBlocks = o.lng("total_blocks"),
        placedBlocks = o.lng("placed_blocks"),
        verifiedBlocks = o.lng("verified_blocks"),
        failedBlocks = o.lng("failed_blocks"),
        skippedBlocks = o.lng("skipped_blocks"),
        botId = o.str("bot_id"),
        config = parseProjectionBuildConfig(cfgObj),
        errorMessage = o.str("error_message"),
        createdAt = o.str("created_at"),
        startedAt = o.str("started_at"),
        completedAt = o.str("completed_at"),
        updatedAt = o.str("updated_at"),
        printerStatus = o.optJSONObject("printer_status"),
    )
}

/** 列表响应解析（兼容 {tasks,total} / {items,total} 两种形态）。 */
fun parseProjectionBuildTaskList(o: JSONObject): ProjectionBuildTaskListResponse {
    val arr = o.optJSONArray("tasks") ?: o.optJSONArray("items")
    val tasks = ArrayList<ProjectionBuildTask>(arr?.length() ?: 0)
    if (arr != null) {
        for (i in 0 until arr.length()) {
            val item = arr.optJSONObject(i) ?: continue
            tasks.add(parseProjectionBuildTask(item))
        }
    }
    return ProjectionBuildTaskListResponse(tasks = tasks, total = o.int("total", tasks.size))
}

/** 动作返回解析：success 默认 true（HTTP 200 且缺字段按成功），message 兼容 detail。 */
private fun parseProjectionBuildActionResult(o: JSONObject): ProjectionBuildActionResult =
    ProjectionBuildActionResult(
        success = o.bool("success", true),
        taskId = o.str("task_id"),
        status = o.str("status"),
        message = o.str("message").ifBlank { o.str("detail") },
    )

/**
 * /status 返回的 printer_status 是任意 dict（常见 {"status": {...}} 或裸 dict）。
 * 抽成一句人能看懂的摘要；解析不出已知字段就退化为原文截断。
 */
fun projectionPrinterStatusSummary(ps: JSONObject?): String {
    if (ps == null) return ""
    val inner = ps.optJSONObject("status") ?: ps.optJSONObject("data") ?: ps
    val parts = ArrayList<String>()
    val state = inner.str("state")
    if (state.isNotBlank()) parts.add("state=$state")
    val done = inner.lngOrNull("done")
    val total = inner.lngOrNull("total")
    if (done != null || total != null) parts.add("done=${done ?: 0}/${total ?: 0}")
    inner.lngOrNull("remaining")?.let { parts.add("remaining=$it") }
    inner.lngOrNull("failed")?.let { parts.add("failed=$it") }
    if (parts.isEmpty()) return ps.toString().take(200)
    return parts.joinToString(" · ")
}

/** 投影建造 2.0 接口封装。 */
object ProjectionBuildApi {
    private fun enc(s: String): String = URLEncoder.encode(s, "UTF-8")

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

    /** 任务列表：GET /api/projection-build/tasks。 */
    fun listTasks(baseUrl: String, token: String): ApiResult<ProjectionBuildTaskListResponse> = map(
        ApiClient.request("GET", baseUrl, "/api/projection-build/tasks", null, token),
        ::parseProjectionBuildTaskList,
    )

    /** 任务状态（含实时 printer_status）：GET /api/projection-build/tasks/{id}/status。 */
    fun getTaskStatus(baseUrl: String, token: String, taskId: String): ApiResult<ProjectionBuildTask> = map(
        ApiClient.request("GET", baseUrl, "/api/projection-build/tasks/${enc(taskId)}/status", null, token),
        ::parseProjectionBuildTask,
    )

    /** 新建任务：POST /api/projection-build/tasks（origin 为嵌套对象，config 五项）。 */
    fun createTask(
        baseUrl: String,
        token: String,
        name: String,
        litematicPath: String,
        originX: Int,
        originY: Int,
        originZ: Int,
        botId: String?,
        description: String,
        config: ProjectionBuildConfig,
    ): ApiResult<ProjectionBuildTask> {
        val origin = JSONObject()
            .put("x", originX)
            .put("y", originY)
            .put("z", originZ)
        val cfg = JSONObject()
            .put("range", config.range)
            .put("blocksPerTick", config.blocksPerTick)
            .put("allow_scaffold", config.allowScaffold)
            .put("stair_facing_mode", config.stairFacingMode)
            .put("verify", config.verify)
        val body = JSONObject()
            .put("name", name)
            .put("litematic_path", litematicPath)
            .put("origin", origin)
            .put("description", description)
            .put("config", cfg)
        if (!botId.isNullOrBlank()) body.put("bot_id", botId)
        return map(
            ApiClient.request("POST", baseUrl, "/api/projection-build/tasks", body, token),
            ::parseProjectionBuildTask,
        )
    }

    /** 开始：POST .../{id}/start，body {"bot_id": ...} 可选（接口要求找不到 bot 会 400）。 */
    fun startTask(
        baseUrl: String,
        token: String,
        taskId: String,
        botId: String? = null,
    ): ApiResult<ProjectionBuildActionResult> {
        val body = JSONObject()
        if (!botId.isNullOrBlank()) body.put("bot_id", botId)
        return map(
            ApiClient.request("POST", baseUrl, "/api/projection-build/tasks/${enc(taskId)}/start", body, token),
            ::parseProjectionBuildActionResult,
        )
    }

    /** 暂停：POST .../{id}/pause（无 body）。 */
    fun pauseTask(baseUrl: String, token: String, taskId: String): ApiResult<ProjectionBuildActionResult> = map(
        ApiClient.request("POST", baseUrl, "/api/projection-build/tasks/${enc(taskId)}/pause", null, token),
        ::parseProjectionBuildActionResult,
    )

    /** 继续：POST .../{id}/resume（无 body）。 */
    fun resumeTask(baseUrl: String, token: String, taskId: String): ApiResult<ProjectionBuildActionResult> = map(
        ApiClient.request("POST", baseUrl, "/api/projection-build/tasks/${enc(taskId)}/resume", null, token),
        ::parseProjectionBuildActionResult,
    )

    /** 停止：POST .../{id}/stop（无 body）。 */
    fun stopTask(baseUrl: String, token: String, taskId: String): ApiResult<ProjectionBuildActionResult> = map(
        ApiClient.request("POST", baseUrl, "/api/projection-build/tasks/${enc(taskId)}/stop", null, token),
        ::parseProjectionBuildActionResult,
    )

    /** 删除：DELETE .../{id}。 */
    fun deleteTask(baseUrl: String, token: String, taskId: String): ApiResult<ProjectionBuildActionResult> = map(
        ApiClient.request("DELETE", baseUrl, "/api/projection-build/tasks/${enc(taskId)}", null, token),
        ::parseProjectionBuildActionResult,
    )
}
