package com.vmtools.app.data

import org.json.JSONException
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.URL
import java.net.URLEncoder
import java.net.UnknownHostException

/** 统一的接口结果：成功带数据，失败带可展示的中文提示与 HTTP 码（可空）。 */
sealed class ApiResult<out T> {
    data class Ok<T>(val data: T) : ApiResult<T>()
    data class Err(val message: String, val code: Int? = null) : ApiResult<Nothing>()
}

/**
 * 零第三方网络库：HttpURLConnection + org.json。
 * 连接超时 8 秒、读取超时 30 秒；Authorization: Bearer <token>。
 * 2026-12-22：读取超时 8→30 秒（生产首调 /map-art summary 第一次冷查询 ~9.6 秒会触发 8s 超时）。
 */
object ApiClient {
    private const val TIMEOUT_MS = 8_000
    private const val READ_TIMEOUT_MS = 30_000
    private const val MAX_JSON_BYTES = 10L * 1024L * 1024L
    private const val MAX_IMAGE_BYTES = 2L * 1024L * 1024L
    private val SCHEME_REGEX = Regex("^[a-zA-Z][a-zA-Z0-9+.-]*://")

    fun normalizeBaseUrl(raw: String): String {
        var s = raw.trim()
        if (s.isEmpty()) return SessionStore.DEFAULT_BASE_URL
        val lower = s.lowercase()
        if (SCHEME_REGEX.containsMatchIn(s)) {
            if (lower.startsWith("http://")) {
                s = "http://" + s.substring(7)
            } else if (lower.startsWith("https://")) {
                s = "https://" + s.substring(8)
            }
            // 其他协议（如 ftp://）原样保留，交由 isValidBaseUrl 拒绝
        } else {
            s = "https://$s"
        }
        return s.trimEnd('/')
    }

    fun isValidBaseUrl(raw: String): Boolean {
        val s = normalizeBaseUrl(raw)
        if (s.any { it.isWhitespace() }) return false
        return try {
            val uri = java.net.URI(s)
            val scheme = uri.scheme?.lowercase()
            (scheme == "http" || scheme == "https") && !uri.host.isNullOrBlank()
        } catch (_: Exception) {
            false
        }
    }

    /** URL query 参数编码（空格 → +）。 */
    internal fun enc(s: String): String = URLEncoder.encode(s, "UTF-8")

    /** URL path 段编码（空格 → %20，避免路径中出现字面 + 导致 404）。 */
    internal fun encPath(s: String): String = URLEncoder.encode(s, "UTF-8").replace("+", "%20")

    /** 解析 FastAPI 错误响应中的 detail（兼容字符串和 422 校验数组）。 */
    internal fun parseErrorDetail(text: String): String {
        if (text.isBlank()) return ""
        return try {
            val obj = JSONObject(text)
            when (val raw = obj.opt("detail")) {
                is String -> raw.trim()
                is org.json.JSONArray -> {
                    val parts = ArrayList<String>(raw.length())
                    for (i in 0 until raw.length()) {
                        val item = raw.optJSONObject(i)
                        if (item != null) {
                            val msg = item.optString("msg", "").trim()
                            val loc = item.optJSONArray("loc")
                            val field = if (loc != null && loc.length() > 0) {
                                loc.optString(loc.length() - 1, "").trim()
                            } else ""
                            if (msg.isNotBlank()) {
                                parts.add(if (field.isNotBlank() && field != "body") "$field: $msg" else msg)
                            }
                        } else {
                            val s = raw.optString(i, "").trim()
                            if (s.isNotBlank()) parts.add(s)
                        }
                    }
                    parts.joinToString("；")
                }
                else -> obj.optString("message", "").trim()
            }
        } catch (_: Exception) {
            ""
        }
    }

    /** 按上限读取字节流，防止异常大响应导致 OOM。 */
    private fun readBytesLimited(stream: java.io.InputStream, maxBytes: Long): ByteArray? {
        val out = java.io.ByteArrayOutputStream()
        val buf = ByteArray(8192)
        var total = 0L
        while (true) {
            val n = stream.read(buf)
            if (n <= 0) break
            total += n
            if (total > maxBytes) return null
            out.write(buf, 0, n)
        }
        return out.toByteArray()
    }

    /**
     * 发送 HTTP 请求并返回原始响应文本（支持顶层 JSON 对象 / 数组）。
     */
    internal fun requestRaw(
        method: String,
        baseUrl: String,
        path: String,
        body: JSONObject? = null,
        token: String? = null,
        readTimeoutMs: Int = READ_TIMEOUT_MS,
    ): ApiResult<String> {
        var conn: HttpURLConnection? = null
        try {
            val url = URL(normalizeBaseUrl(baseUrl) + path)
            conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = method
                connectTimeout = TIMEOUT_MS
                readTimeout = readTimeoutMs
                useCaches = false
                setRequestProperty("Accept", "application/json")
                if (token != null) setRequestProperty("Authorization", "Bearer $token")
            }
            if (body != null) {
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val bytes = if (stream != null) {
                stream.use { readBytesLimited(it, MAX_JSON_BYTES) }
                    ?: return ApiResult.Err("响应内容过大（超过 10 MB），已中止读取", code)
            } else {
                ByteArray(0)
            }
            val text = String(bytes, Charsets.UTF_8)
            if (code !in 200..299) {
                val detail = parseErrorDetail(text)
                val message = when {
                    detail.isNotBlank() -> detail
                    code == 401 -> "未登录或登录已过期"
                    code == 403 -> "没有管理员权限"
                    else -> "请求失败（HTTP $code）"
                }
                return ApiResult.Err(message, code)
            }
            return ApiResult.Ok(text)
        } catch (e: SocketTimeoutException) {
            return ApiResult.Err("网络连接或响应超时，请检查服务器地址或网络后重试")
        } catch (e: UnknownHostException) {
            return ApiResult.Err("无法解析服务器地址，请检查服务器地址是否正确")
        } catch (e: IOException) {
            return ApiResult.Err("网络连接失败：${e.message ?: "未知错误"}")
        } catch (e: Exception) {
            return ApiResult.Err("请求出错：${e.message ?: "未知错误"}")
        } finally {
            conn?.disconnect()
        }
    }

    /** 发送请求并解析顶层 JSON 数组响应（如 /api/warehouses、/api/dispatch/bots）。 */
    internal fun requestArray(
        method: String,
        baseUrl: String,
        path: String,
        body: JSONObject? = null,
        token: String? = null,
        readTimeoutMs: Int = READ_TIMEOUT_MS,
    ): ApiResult<org.json.JSONArray> = when (val r = requestRaw(method, baseUrl, path, body, token, readTimeoutMs)) {
        is ApiResult.Err -> r
        is ApiResult.Ok -> try {
            val txt = r.data.trim()
            ApiResult.Ok(if (txt.isEmpty()) org.json.JSONArray() else org.json.JSONArray(txt))
        } catch (e: JSONException) {
            ApiResult.Err("数据解析失败：${e.message ?: "返回格式不对"}")
        }
    }

    /** v0.3.0：从 private 放宽到 internal，供同包 `BotManageApi.kt` 复用（同一模块内可见）。 */
    internal fun request(
        method: String,
        baseUrl: String,
        path: String,
        body: JSONObject? = null,
        token: String? = null,
        readTimeoutMs: Int = READ_TIMEOUT_MS,
    ): ApiResult<JSONObject> = when (val r = requestRaw(method, baseUrl, path, body, token, readTimeoutMs)) {
        is ApiResult.Err -> r
        is ApiResult.Ok -> try {
            val txt = r.data
            ApiResult.Ok(if (txt.isBlank()) JSONObject() else JSONObject(txt))
        } catch (e: JSONException) {
            ApiResult.Err("数据解析失败：${e.message ?: "返回格式不对"}")
        }
    }

    private inline fun <T> mapResult(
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

    fun login(baseUrl: String, gameId: String, password: String): ApiResult<LoginResult> {
        val body = JSONObject().put("game_id", gameId).put("password", password)
        return when (val r = request("POST", baseUrl, "/api/auth/login", body)) {
            is ApiResult.Err ->
                if (r.code == 401) ApiResult.Err("账号或密码错误", 401) else r
            is ApiResult.Ok -> {
                val o = r.data
                val token = o.str("token")
                if (token.isBlank()) ApiResult.Err("登录响应缺少 token")
                else ApiResult.Ok(
                    LoginResult(
                        token = token,
                        userId = o.str("user_id"),
                        gameId = o.str("game_id"),
                        role = o.str("role"),
                    )
                )
            }
        }
    }

    fun me(baseUrl: String, token: String): ApiResult<UserInfo> =
        mapResult(request("GET", baseUrl, "/api/auth/me", token = token), ::parseUserInfo)

    fun homeSummary(baseUrl: String, token: String): ApiResult<HomeSummary> =
        mapResult(request("GET", baseUrl, "/api/app/home/summary", token = token), ::parseHomeSummary)

    fun mfBots(baseUrl: String, token: String): ApiResult<MfBotsResponse> =
        mapResult(request("GET", baseUrl, "/api/app/mf-bots", token = token), ::parseMfBots)

    fun mccInstances(baseUrl: String, token: String): ApiResult<MfBotsResponse> =
        mapResult(request("GET", baseUrl, "/api/app/mcc-instances", token = token), ::parseMfBots)

    fun rustBots(baseUrl: String, token: String): ApiResult<MfBotsResponse> =
        mapResult(request("GET", baseUrl, "/api/app/rust-bots", token = token), ::parseMfBots)

    /**
     * 全功能 Bot 聚合（`mineflayer` + `rust_afk`），供地图画/投影/仓库/自动交易/任务/调度统一选择。
     * 若后端尚未升级无 `/api/app/full-bots`（404），自动回退并发拉取 `mf-bots` + `rust-bots` 并在本地合并去重。
     */
    fun fullBots(baseUrl: String, token: String): ApiResult<MfBotsResponse> {
        val unified = mapResult(request("GET", baseUrl, "/api/app/full-bots", token = token), ::parseMfBots)
        if (unified is ApiResult.Ok) return unified
        if (unified is ApiResult.Err && unified.code != 404) return unified

        val mf = mfBots(baseUrl, token)
        val rust = rustBots(baseUrl, token)
        val items = linkedMapOf<String, MfBotItem>()
        if (mf is ApiResult.Ok) {
            mf.data.items.forEach { items[it.instanceId.ifBlank { it.botId }] = it }
        }
        if (rust is ApiResult.Ok) {
            rust.data.items.forEach { items[it.instanceId.ifBlank { it.botId }] = it }
        }
        if (items.isNotEmpty()) {
            val merged = items.values.toList()
            val summary = MfBotSummary(
                total = merged.size,
                online = merged.count { it.online },
                offline = merged.count { !it.online && it.status != "error" && it.status != "crashed" },
                error = merged.count { it.status == "error" || it.status == "crashed" },
            )
            return ApiResult.Ok(MfBotsResponse(summary = summary, items = merged))
        }
        return if (mf is ApiResult.Err) mf else rust
    }

    fun runningBots(baseUrl: String, token: String): ApiResult<MfBotsResponse> =
        mapResult(request("GET", baseUrl, "/api/app/running-bots", token = token), ::parseMfBots)

    fun mapArtTasks(baseUrl: String, token: String): ApiResult<MapArtTasksResponse> =
        mapResult(request("GET", baseUrl, "/api/app/map-art/tasks", token = token), ::parseMapArtTasks)

    fun mapArtSummary(baseUrl: String, token: String, taskId: String): ApiResult<MapArtSummary> =
        mapResult(
            request("GET", baseUrl, "/api/app/map-art/tasks/${enc(taskId)}/summary", token = token),
            ::parseMapArtSummary,
        )

    fun mapArtPreview(baseUrl: String, token: String, taskId: String): ApiResult<MapArtPreview> =
        mapResult(
            request("GET", baseUrl, "/api/app/map-art/tasks/${enc(taskId)}/preview", token = token),
            ::parseMapArtPreview,
        )

    /** 地图画控制（现有接口）：action = start | pause | resume | stop。 */
    fun control(baseUrl: String, token: String, taskId: String, action: String): ApiResult<ControlResult> =
        mapResult(
            request(
                "POST", baseUrl,
                "/api/build/map-art/tasks/${enc(taskId)}/control",
                JSONObject().put("action", action), token,
            )
        ) { o -> ControlResult(status = o.str("status"), message = o.str("message")) }

    /* ───────────────────────── v0.2.0 原始 JSON 文本（写本地缓存用） ───────────────────────── */

    private fun rawText(r: ApiResult<JSONObject>): ApiResult<String> = when (r) {
        is ApiResult.Err -> r
        is ApiResult.Ok -> ApiResult.Ok(r.data.toString())
    }

    fun homeSummaryRaw(baseUrl: String, token: String): ApiResult<String> =
        rawText(request("GET", baseUrl, "/api/app/home/summary", token = token))

    /** 统一任务中心（跨地图画/投影/扫描/物流/自动交易/手动工作）原始 JSON。 */
    fun tasksOverviewRaw(baseUrl: String, token: String, limit: Int = 80): ApiResult<String> =
        rawText(request("GET", baseUrl, "/api/app/tasks/overview?limit=$limit", token = token))

    fun mapArtTasksRaw(baseUrl: String, token: String): ApiResult<String> =
        rawText(request("GET", baseUrl, "/api/app/map-art/tasks", token = token))

    fun mapArtSummaryRaw(baseUrl: String, token: String, taskId: String): ApiResult<String> =
        rawText(request("GET", baseUrl, "/api/app/map-art/tasks/${enc(taskId)}/summary", token = token))

    fun mapArtPreviewRaw(baseUrl: String, token: String, taskId: String): ApiResult<String> =
        rawText(request("GET", baseUrl, "/api/app/map-art/tasks/${enc(taskId)}/preview", token = token))

    /* ───────────────────────── v0.2.0 地图画：日志 / Bot 背包 / Bot 增删 ───────────────────────── */

    fun mapArtLogs(
        baseUrl: String,
        token: String,
        taskId: String,
        limit: Int = 200,
    ): ApiResult<MapArtLogsResponse> = mapResult(
        request("GET", baseUrl, "/api/app/map-art/tasks/${encPath(taskId)}/logs?limit=$limit", token = token),
        ::parseMapArtLogs,
    )

    fun mapArtBotInventory(baseUrl: String, token: String, taskId: String): ApiResult<MapArtBotInventory> =
        mapResult(
            request("GET", baseUrl, "/api/app/map-art/tasks/${encPath(taskId)}/bots/inventory", token = token),
            ::parseMapArtBotInventory,
        )

    /** 地图画任务 Bot 增删：action = add | remove，bot_id 为实例的 bot_id（非 instance_id）。 */
    fun mapArtManageBot(
        baseUrl: String,
        token: String,
        taskId: String,
        action: String,
        botId: String,
    ): ApiResult<ControlResult> = mapResult(
        request(
            "POST", baseUrl,
            "/api/build/map-art/tasks/${encPath(taskId)}/bots",
            JSONObject().put("action", action).put("bot_id", botId), token,
        )
    ) { o ->
        val fallback = if (action == "add") "Bot 已添加" else "Bot 已移除"
        ControlResult(status = o.str("status"), message = o.str("message").ifBlank { fallback })
    }

    /* ───────────────────────── v0.2.0 Bot 管理：单实例详情 / 动作 / 终端 / 头像 ───────────────────────── */

    fun mfBotDetail(baseUrl: String, token: String, instanceId: String): ApiResult<MfBotItem> =
        mapResult(
            request("GET", baseUrl, "/api/app/mf-bots/${encPath(instanceId)}", token = token),
            ::parseMfBotItem,
        )

    fun mccInstanceDetail(baseUrl: String, token: String, instanceId: String): ApiResult<MfBotItem> =
        mapResult(
            request("GET", baseUrl, "/api/app/mcc-instances/${encPath(instanceId)}", token = token),
            ::parseMfBotItem,
        )

    fun rustBotDetail(baseUrl: String, token: String, instanceId: String): ApiResult<MfBotItem> =
        mapResult(
            request("GET", baseUrl, "/api/app/rust-bots/${encPath(instanceId)}", token = token),
            ::parseMfBotItem,
        )

    /** 实例动作：POST /api/mcc/instances/{id}/{start|stop|restart}。 */
    fun mfBotAction(
        baseUrl: String,
        token: String,
        instanceId: String,
        action: String,
    ): ApiResult<InstanceActionResult> = instanceAction(baseUrl, token, instanceId, action)

    fun instanceAction(
        baseUrl: String,
        token: String,
        instanceId: String,
        action: String,
    ): ApiResult<InstanceActionResult> = mapResult(
        request(
            "POST", baseUrl,
            "/api/mcc/instances/${encPath(instanceId)}/${encPath(action)}",
            JSONObject(), token,
        )
    ) { o ->
        InstanceActionResult(
            status = o.str("status"),
            pid = o.lngOrNull("pid"),
            mcpPort = o.int("mcp_port"),
            message = o.str("message"),
        )
    }

    /** 自动重连开关：PATCH /api/mcc/instances/{id} body {"auto_reconnect": bool}。 */
    fun updateInstanceAutoReconnect(
        baseUrl: String,
        token: String,
        instanceId: String,
        enabled: Boolean,
    ): ApiResult<Unit> = mapResult(
        request(
            "PATCH", baseUrl,
            "/api/mcc/instances/${encPath(instanceId)}",
            JSONObject().put("auto_reconnect", enabled), token,
        )
    ) { Unit }

    /** 删除实例：DELETE /api/mcc/instances/{id}（运行中后端会拒绝，提示照常展示）。 */
    fun deleteInstance(baseUrl: String, token: String, instanceId: String): ApiResult<Unit> =
        mapResult(request("DELETE", baseUrl, "/api/mcc/instances/${encPath(instanceId)}", token = token)) { Unit }

    /** 终端历史（只读，v0.2 只展示最近 100 行）。 */
    fun terminalHistory(
        baseUrl: String,
        token: String,
        instanceId: String,
        tail: Int = 100,
    ): ApiResult<TerminalHistoryResponse> = mapResult(
        request(
            "GET", baseUrl,
            "/api/mcc/instances/${encPath(instanceId)}/terminal/history?tail=$tail",
            token = token,
        ),
        ::parseTerminalHistory,
    )

    /** 终端输入（v0.2 暂不开放 UI，接口先备好；v0.3 终端交互用）。 */
    fun terminalInput(
        baseUrl: String,
        token: String,
        instanceId: String,
        input: String,
        appendNewline: Boolean = true,
    ): ApiResult<Unit> = mapResult(
        request(
            "POST", baseUrl,
            "/api/mcc/instances/${encPath(instanceId)}/terminal/input",
            JSONObject().put("input", input).put("append_newline", appendNewline), token,
        )
    ) { Unit }

    /** v0.4.0 A3：轻量数据版本号（GET /api/app/revision）→ revision 字符串（1.5s 轮询用）。 */
    fun appRevision(baseUrl: String, token: String): ApiResult<String> = mapResult(
        request("GET", baseUrl, "/api/app/revision", token = token)
    ) { o -> o.str("revision") }

    /** 轻量数据版本号（含分片 parts）：供各页面按自身关心的 part 精确触发刷新，避免无意义全站重拉。 */
    fun appRevisionSnapshot(baseUrl: String, token: String): ApiResult<AppRevisionSnapshot> = mapResult(
        request("GET", baseUrl, "/api/app/revision", token = token),
        ::parseAppRevision,
    )

    /** 条件请求二进制资源结果（支持 ETag / 304 协商缓存）。 */
    sealed class FetchBytesResult {
        data class Ok(val bytes: ByteArray, val etag: String?) : FetchBytesResult()
        object NotModified : FetchBytesResult()
        data class Error(val code: Int? = null) : FetchBytesResult()
    }

    /**
     * 带 If-None-Match 条件的二进制请求（用于头像本地磁盘缓存静默校验）。
     * - 200 image 响应 → Ok(bytes, etag)
     * - 304 Not Modified → NotModified（零图片下载流量）
     * - 其他/异常 → Error(code)
     */
    fun fetchBytesConditional(
        baseUrl: String,
        token: String,
        path: String,
        ifNoneMatch: String? = null,
    ): FetchBytesResult {
        var conn: HttpURLConnection? = null
        return try {
            val url = URL(normalizeBaseUrl(baseUrl) + path)
            conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = TIMEOUT_MS
                readTimeout = READ_TIMEOUT_MS
                useCaches = false
                setRequestProperty("Accept", "image/png")
                setRequestProperty("Authorization", "Bearer $token")
                if (!ifNoneMatch.isNullOrBlank()) {
                    setRequestProperty("If-None-Match", ifNoneMatch)
                }
            }
            val code = conn.responseCode
            when {
                code == HttpURLConnection.HTTP_NOT_MODIFIED -> FetchBytesResult.NotModified
                code in 200..299 -> {
                    val contentType = conn.contentType?.lowercase().orEmpty()
                    if (contentType.isNotBlank() && !contentType.startsWith("image/")) {
                        FetchBytesResult.Error(code)
                    } else {
                        val bytes = conn.inputStream.use { readBytesLimited(it, MAX_IMAGE_BYTES) }
                        if (bytes == null) FetchBytesResult.Error(code)
                        else FetchBytesResult.Ok(bytes, conn.getHeaderField("ETag")?.trim()?.takeIf { it.isNotEmpty() })
                    }
                }
                else -> FetchBytesResult.Error(code)
            }
        } catch (_: Exception) {
            FetchBytesResult.Error(null)
        } finally {
            conn?.disconnect()
        }
    }

    /**
     * 取二进制资源（皮肤站头像）：GET path，带 Authorization: Bearer token。
     * 成功 → ByteArray；任何失败（404/网络/解析）→ null（调用方回退首字母头像）。
     */
    fun fetchBytes(baseUrl: String, token: String, path: String): ByteArray? =
        when (val r = fetchBytesConditional(baseUrl, token, path, null)) {
            is FetchBytesResult.Ok -> r.bytes
            else -> null
        }
}
