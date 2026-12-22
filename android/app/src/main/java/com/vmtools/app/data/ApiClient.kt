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

    fun normalizeBaseUrl(raw: String): String {
        var s = raw.trim()
        if (s.isEmpty()) return SessionStore.DEFAULT_BASE_URL
        if (!s.startsWith("http://") && !s.startsWith("https://")) s = "https://$s"
        return s.trimEnd('/')
    }

    fun isValidBaseUrl(raw: String): Boolean {
        val s = normalizeBaseUrl(raw)
        return try {
            val u = URL(s)
            (u.protocol == "http" || u.protocol == "https") && !u.host.isNullOrBlank()
        } catch (_: Exception) {
            false
        }
    }

    private fun enc(s: String): String = URLEncoder.encode(s, "UTF-8")

    private fun request(
        method: String,
        baseUrl: String,
        path: String,
        body: JSONObject? = null,
        token: String? = null,
    ): ApiResult<JSONObject> {
        var conn: HttpURLConnection? = null
        try {
            val url = URL(normalizeBaseUrl(baseUrl) + path)
            conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = method
                connectTimeout = TIMEOUT_MS
                readTimeout = READ_TIMEOUT_MS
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
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            if (code !in 200..299) {
                val detail = try {
                    JSONObject(text).optString("detail", "")
                } catch (_: Exception) {
                    ""
                }
                val message = when {
                    detail.isNotBlank() -> detail
                    code == 401 -> "未登录或登录已过期"
                    code == 403 -> "没有管理员权限"
                    else -> "请求失败（HTTP $code）"
                }
                return ApiResult.Err(message, code)
            }
            val json = if (text.isBlank()) JSONObject() else JSONObject(text)
            return ApiResult.Ok(json)
        } catch (e: SocketTimeoutException) {
            return ApiResult.Err("网络超时（30 秒），请检查服务器地址或网络后重试")
        } catch (e: UnknownHostException) {
            return ApiResult.Err("无法解析服务器地址，请检查服务器地址是否正确")
        } catch (e: IOException) {
            return ApiResult.Err("网络连接失败：${e.message ?: "未知错误"}")
        } catch (e: JSONException) {
            return ApiResult.Err("数据解析失败：${e.message ?: "返回格式不对"}")
        } catch (e: Exception) {
            return ApiResult.Err("请求出错：${e.message ?: "未知错误"}")
        } finally {
            conn?.disconnect()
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

    /** 地图画控制（现有接口）：action = pause | resume | stop。 */
    fun control(baseUrl: String, token: String, taskId: String, action: String): ApiResult<ControlResult> =
        mapResult(
            request(
                "POST", baseUrl,
                "/api/build/map-art/tasks/${enc(taskId)}/control",
                JSONObject().put("action", action), token,
            )
        ) { o -> ControlResult(status = o.str("status"), message = o.str("message")) }
}
