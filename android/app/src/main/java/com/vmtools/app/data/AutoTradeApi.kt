package com.vmtools.app.data

import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.URL
import java.net.URLEncoder
import java.net.UnknownHostException

/**
 * v0.5.0 · 自动交易（villager_trade 插件）接口封装。
 *
 * 只用 HttpURLConnection + org.json（零第三方依赖），与 ApiClient 的 ApiResult 约定一致。
 * 注意：GET /api/plugins 返回的是顶层 JSON 数组，而 ApiClient.request 只接受 JSONObject，
 * 所以这里单独写了一个 requestArray（JSONArray 版）请求函数。
 */

/** 插件 bots[]：bot_enabled 是该 bot 的实际生效状态（bot 记录优先，无记录回退全局）。 */
data class AutoTradePluginBot(
    val botId: String = "",
    val botEnabled: Boolean = false,
)

/** GET /api/plugins 里的一个插件项（只取自动交易页需要的字段）。 */
data class AutoTradePlugin(
    val name: String = "",
    val version: String = "",
    val enabled: Boolean = false,
    val engine: String = "",
    val description: String = "",
    val bots: List<AutoTradePluginBot> = emptyList(),
)

/** GET /api/plugins/villager_trade/config 的响应：config / default_config 原样保留 JSONObject。 */
data class AutoTradeConfigPayload(
    val name: String = "",
    val enabled: Boolean = false,
    val config: JSONObject = JSONObject(),
    val defaultConfig: JSONObject = JSONObject(),
)

/** GET /api/plugins/villager_trade/status 里 last_result 的页面所需字段。 */
data class AutoTradeLastResult(
    val ok: Boolean = false,
    val reason: String = "",
    val bought: Int = 0,
    val dropped: Int = 0,
    val dropError: String? = null,
    val ts: String? = null,
)

/** GET /api/plugins/villager_trade/status 的 value（按 bot_id 的字典）。 */
data class AutoTradeBotStatus(
    val botId: String = "",
    val running: Boolean = false,
    val lastResult: AutoTradeLastResult? = null,
    val totalBought: Long = 0,
    val totalDropped: Long = 0,
)

/** 解析 GET /api/plugins（顶层 JSON 数组）→ 插件列表。 */
fun parseAutoTradePlugins(arr: JSONArray): List<AutoTradePlugin> {
    val out = ArrayList<AutoTradePlugin>(arr.length())
    for (i in 0 until arr.length()) {
        val o = arr.optJSONObject(i) ?: continue
        val botList = ArrayList<AutoTradePluginBot>()
        val bots = o.optJSONArray("bots")
        if (bots != null) {
            for (j in 0 until bots.length()) {
                val b = bots.optJSONObject(j) ?: continue
                botList.add(
                    AutoTradePluginBot(
                        botId = b.str("bot_id"),
                        botEnabled = b.bool("bot_enabled"),
                    )
                )
            }
        }
        out.add(
            AutoTradePlugin(
                name = o.str("name"),
                version = o.str("version"),
                enabled = o.bool("enabled"),
                engine = o.str("engine"),
                description = o.str("description"),
                bots = botList,
            )
        )
    }
    return out
}

/** 解析 GET /api/plugins/villager_trade/config。 */
fun parseAutoTradeConfig(o: JSONObject): AutoTradeConfigPayload = AutoTradeConfigPayload(
    name = o.str("name"),
    enabled = o.bool("enabled"),
    config = o.optJSONObject("config") ?: JSONObject(),
    defaultConfig = o.optJSONObject("default_config") ?: JSONObject(),
)

private fun parseAutoTradeLastResult(o: JSONObject): AutoTradeLastResult = AutoTradeLastResult(
    ok = o.bool("ok"),
    reason = o.str("reason"),
    bought = o.int("bought"),
    dropped = o.int("dropped"),
    dropError = o.strOrNull("drop_error"),
    ts = o.strOrNull("ts"),
)

/** 解析 GET /api/plugins/villager_trade/status：{bot_id: state} 字典。 */
fun parseAutoTradeStatus(o: JSONObject): Map<String, AutoTradeBotStatus> {
    val out = LinkedHashMap<String, AutoTradeBotStatus>()
    val keys = o.keys()
    while (keys.hasNext()) {
        val key = keys.next()
        val v = o.optJSONObject(key) ?: continue
        val lr = v.optJSONObject("last_result")?.let { parseAutoTradeLastResult(it) }
        out[key] = AutoTradeBotStatus(
            botId = v.str("bot_id").ifBlank { key },
            running = v.bool("running"),
            lastResult = lr,
            totalBought = v.lng("total_bought"),
            totalDropped = v.lng("total_dropped"),
        )
    }
    return out
}

/**
 * 与后端 villager_trade.Plugin.default_config 对齐的内置兜底默认值。
 * 页面用「内置默认 ← default_config ← config」顺序合并，缺字段时也能回填。
 */
fun autoTradeDefaultConfig(): JSONObject {
    val targets = JSONArray()
    targets.put(JSONObject().put("item", "minecraft:lapis_lazuli").put("max_price", JSONObject.NULL))
    return JSONObject()
        .put("targets", targets)
        .put("scan_radius", 3.0)
        .put("scan_interval_ms", 20)
        .put("auto_mount", true)
        .put("mount_radius", 3.0)
        .put("cooldown_ms", 200)
        .put("count_cap", JSONObject.NULL)
        .put("daily_once", false)
        .put("auto_drop", false)
        .put("max_price", JSONObject.NULL)
        .put("open_timeout_ms", 2500)
        .put("burst_timeout_ms", 1000)
        .put("verbose", false)
}

object AutoTradeApi {
    /** 插件名（后端 builtin 插件）。 */
    const val PLUGIN_NAME = "villager_trade"

    private const val CONNECT_TIMEOUT_MS = 8_000
    private const val READ_TIMEOUT_MS = 30_000

    private fun enc(s: String): String = URLEncoder.encode(s, "UTF-8")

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

    /** GET /api/plugins → 全部插件列表（找 name == villager_trade 的那一项）。 */
    fun listPlugins(baseUrl: String, token: String): ApiResult<List<AutoTradePlugin>> =
        when (val r = requestArray("/api/plugins", baseUrl, token)) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> try {
                ApiResult.Ok(parseAutoTradePlugins(r.data))
            } catch (e: Exception) {
                ApiResult.Err("数据解析失败：${e.message ?: "返回格式不对"}")
            }
        }

    /** GET /api/plugins/villager_trade/config → {name,enabled,config,schema,default_config}。 */
    fun getConfig(baseUrl: String, token: String): ApiResult<AutoTradeConfigPayload> =
        mapResult(
            ApiClient.request("GET", baseUrl, "/api/plugins/$PLUGIN_NAME/config", token = token),
            ::parseAutoTradeConfig,
        )

    /** PUT /api/plugins/villager_trade/config，body {"config": 完整配置对象}（后端 merge over defaults）。 */
    fun saveConfig(baseUrl: String, token: String, config: JSONObject): ApiResult<Unit> =
        mapResult(
            ApiClient.request(
                "PUT", baseUrl, "/api/plugins/$PLUGIN_NAME/config",
                JSONObject().put("config", config), token,
            )
        ) { Unit }

    /** 全局启用/关闭：POST /api/plugins/villager_trade/enable|disable（无 body、无 bot_id）。 */
    fun setGlobalEnabled(baseUrl: String, token: String, enabled: Boolean): ApiResult<Unit> {
        val action = if (enabled) "enable" else "disable"
        return mapResult(
            ApiClient.request("POST", baseUrl, "/api/plugins/$PLUGIN_NAME/$action", null, token)
        ) { Unit }
    }

    /** 按 bot 启用/关闭：POST /api/plugins/villager_trade/enable|disable?bot_id=<urlencode>。 */
    fun setBotEnabled(baseUrl: String, token: String, botId: String, enabled: Boolean): ApiResult<Unit> {
        val action = if (enabled) "enable" else "disable"
        return mapResult(
            ApiClient.request(
                "POST", baseUrl, "/api/plugins/$PLUGIN_NAME/$action?bot_id=${enc(botId)}", null, token
            )
        ) { Unit }
    }

    /** GET /api/plugins/villager_trade/status → dict: bot_id -> {bot_id,running,last_result,total_bought,total_dropped}。 */
    fun getStatus(baseUrl: String, token: String): ApiResult<Map<String, AutoTradeBotStatus>> =
        mapResult(
            ApiClient.request("GET", baseUrl, "/api/plugins/$PLUGIN_NAME/status", token = token),
            ::parseAutoTradeStatus,
        )

    /**
     * GET 请求，返回顶层 JSON 数组（GET /api/plugins 专用）。
     * 错误文案与 ApiClient.request 保持一致（detail 优先，其次 401/403 文案）。
     */
    private fun requestArray(path: String, baseUrl: String, token: String): ApiResult<JSONArray> {
        var conn: HttpURLConnection? = null
        try {
            val url = URL(ApiClient.normalizeBaseUrl(baseUrl) + path)
            conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = CONNECT_TIMEOUT_MS
                readTimeout = READ_TIMEOUT_MS
                useCaches = false
                setRequestProperty("Accept", "application/json")
                setRequestProperty("Authorization", "Bearer $token")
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
            return ApiResult.Ok(if (text.isBlank()) JSONArray() else JSONArray(text))
        } catch (e: SocketTimeoutException) {
            return ApiResult.Err("网络超时（30 秒），请检查服务器地址或网络后重试")
        } catch (e: UnknownHostException) {
            return ApiResult.Err("无法解析服务器地址，请检查服务器地址是否正确")
        } catch (e: IOException) {
            return ApiResult.Err("网络连接失败：${e.message ?: "未知错误"}")
        } catch (e: Exception) {
            return ApiResult.Err("数据解析失败：${e.message ?: "返回格式不对"}")
        } finally {
            conn?.disconnect()
        }
    }
}
