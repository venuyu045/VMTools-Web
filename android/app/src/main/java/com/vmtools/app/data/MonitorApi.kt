package com.vmtools.app.data

import org.json.JSONArray
import org.json.JSONObject

/**
 * v0.9.0 · 系统监控接口封装（/api/monitor/…）。
 *
 * 全部字段严格对齐后端 `backend/src/vmtools_next/api/routers/monitor.py` 的
 * Pydantic 模型（snake_case）：
 *  - GET  /api/monitor/metrics?count=N     → list[MetricResponse]
 *  - GET  /api/monitor/alerts              → list[AlertRule dict]
 *  - GET  /api/monitor/alerts/events?count=N → list[AlertEvent dict]
 *  - GET  /api/monitor/processes           → list[Process dict]
 *  - GET  /api/monitor/health              → {status, service}
 *  - GET  /api/monitor/bots/summary        → {total, online, offline}
 *
 * 这些接口在后端都依赖 require_admin，普通用户会得到 403（ApiClient 已转中文提示）。
 */

/* ───────────────────────── MetricResponse ───────────────────────── */

data class MonitorMetric(
    val timestamp: Double = 0.0,
    val cpuPercent: Double = 0.0,
    val memoryPercent: Double = 0.0,
    val memoryUsed: Long = 0L,
    val memoryTotal: Long = 0L,
    val diskPercent: Double = 0.0,
    val diskUsed: Long = 0L,
    val diskTotal: Long = 0L,
    val netBytesSent: Long = 0L,
    val netBytesRecv: Long = 0L,
    val netSentRate: Double = 0.0,
    val netRecvRate: Double = 0.0,
)

/* ───────────────────────── Alert rule / event ───────────────────────── */

data class MonitorAlertRule(
    val name: String = "",
    val metricName: String = "",
    val operator: String = "",
    val threshold: Double = 0.0,
    val severity: String = "warning",
    val enabled: Boolean = true,
    val sustainSeconds: Double = 0.0,
    val clearThreshold: Double? = null,
    val cooldownSeconds: Int = 0,
)

data class MonitorAlertEvent(
    val timestamp: Double = 0.0,
    val name: String = "",
    val severity: String = "",
    val metricName: String = "",
    val value: Double = 0.0,
    val operator: String = "",
    val threshold: Double = 0.0,
    val message: String = "",
)

/* ───────────────────────── Process dict ───────────────────────── */

data class MonitorProcess(
    val name: String = "",
    val pid: Int = 0,
    val cpuPercent: Double = 0.0,
    val memMb: Double = 0.0,
    val cmdline: String = "",
    val role: String = "",
    val instanceId: String? = null,
    val instanceName: String? = null,
)

data class MonitorBotsSummary(
    val total: Int = 0,
    val online: Int = 0,
    val offline: Int = 0,
)

data class MonitorHealth(
    val status: String = "",
    val service: String = "",
)

/** 一次拉齐 MonitorScreen 所需的全部数据（顺序请求，任何一个失败就返回 AltResult.Err）。 */
data class MonitorSnapshot(
    val metrics: List<MonitorMetric> = emptyList(),
    val alerts: List<MonitorAlertRule> = emptyList(),
    val alertEvents: List<MonitorAlertEvent> = emptyList(),
    val processes: List<MonitorProcess> = emptyList(),
    val botsSummary: MonitorBotsSummary = MonitorBotsSummary(),
)

/* ───────────────────────── 解析（对缺字段宽容） ───────────────────────── */

private fun JSONArray.mapMonitorObjects(): List<JSONObject> {
    val out = ArrayList<JSONObject>(length())
    for (i in 0 until length()) {
        val o = optJSONObject(i)
        if (o != null) out.add(o)
    }
    return out
}

fun parseMonitorMetrics(arr: JSONArray): List<MonitorMetric> = arr.mapMonitorObjects().map { o ->
    MonitorMetric(
        timestamp = o.num("timestamp"),
        cpuPercent = o.num("cpu_percent"),
        memoryPercent = o.num("memory_percent"),
        memoryUsed = o.lng("memory_used"),
        memoryTotal = o.lng("memory_total"),
        diskPercent = o.num("disk_percent"),
        diskUsed = o.lng("disk_used"),
        diskTotal = o.lng("disk_total"),
        netBytesSent = o.lng("net_bytes_sent"),
        netBytesRecv = o.lng("net_bytes_recv"),
        netSentRate = o.num("net_sent_rate"),
        netRecvRate = o.num("net_recv_rate"),
    )
}

fun parseMonitorAlerts(arr: JSONArray): List<MonitorAlertRule> = arr.mapMonitorObjects().map { o ->
    MonitorAlertRule(
        name = o.str("name"),
        metricName = o.str("metric_name"),
        operator = o.str("operator"),
        threshold = o.num("threshold"),
        severity = o.str("severity", "warning").ifBlank { "warning" },
        enabled = o.bool("enabled", true),
        sustainSeconds = o.num("sustain_seconds"),
        clearThreshold = o.numOrNull("clear_threshold"),
        cooldownSeconds = o.int("cooldown_seconds"),
    )
}

fun parseMonitorAlertEvents(arr: JSONArray): List<MonitorAlertEvent> = arr.mapMonitorObjects().map { o ->
    MonitorAlertEvent(
        timestamp = o.num("timestamp"),
        name = o.str("name"),
        severity = o.str("severity"),
        metricName = o.str("metric_name"),
        value = o.num("value"),
        operator = o.str("operator"),
        threshold = o.num("threshold"),
        message = o.str("message"),
    )
}

fun parseMonitorProcesses(arr: JSONArray): List<MonitorProcess> = arr.mapMonitorObjects().map { o ->
    MonitorProcess(
        name = o.str("name"),
        pid = o.int("pid"),
        cpuPercent = o.num("cpu_percent"),
        memMb = o.num("mem_mb"),
        cmdline = o.str("cmdline"),
        role = o.str("role"),
        instanceId = o.strOrNull("instance_id")?.takeIf { it.isNotBlank() },
        instanceName = o.strOrNull("instance_name")?.takeIf { it.isNotBlank() },
    )
}

fun parseMonitorBotsSummary(o: JSONObject): MonitorBotsSummary = MonitorBotsSummary(
    total = o.int("total"),
    online = o.int("online"),
    offline = o.int("offline"),
)

fun parseMonitorHealth(o: JSONObject): MonitorHealth = MonitorHealth(
    status = o.str("status"),
    service = o.str("service"),
)

/* ───────────────────────── API 入口 ───────────────────────── */

object MonitorApi {
    private inline fun <T> mapArray(
        r: ApiResult<JSONArray>,
        transform: (JSONArray) -> T,
    ): ApiResult<T> = when (r) {
        is ApiResult.Err -> r
        is ApiResult.Ok -> try {
            ApiResult.Ok(transform(r.data))
        } catch (e: Exception) {
            ApiResult.Err("数据解析失败：${e.message ?: "返回格式不对"}")
        }
    }

    private inline fun <T> mapObject(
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

    /** GET /api/monitor/metrics?count=N → list[MetricResponse]（count 上限 500）。 */
    fun metrics(baseUrl: String, token: String, count: Int = 120): ApiResult<List<MonitorMetric>> {
        val c = count.coerceIn(1, 500)
        return mapArray(
            ApiClient.requestArray("GET", baseUrl, "/api/monitor/metrics?count=$c", token = token),
            ::parseMonitorMetrics,
        )
    }

    /** GET /api/monitor/alerts → list[AlertRule]。 */
    fun alerts(baseUrl: String, token: String): ApiResult<List<MonitorAlertRule>> =
        mapArray(
            ApiClient.requestArray("GET", baseUrl, "/api/monitor/alerts", token = token),
            ::parseMonitorAlerts,
        )

    /** GET /api/monitor/alerts/events?count=N → list[AlertEvent]（count 上限 200）。 */
    fun alertEvents(baseUrl: String, token: String, count: Int = 100): ApiResult<List<MonitorAlertEvent>> {
        val c = count.coerceIn(1, 200)
        return mapArray(
            ApiClient.requestArray("GET", baseUrl, "/api/monitor/alerts/events?count=$c", token = token),
            ::parseMonitorAlertEvents,
        )
    }

    /** GET /api/monitor/processes → list[Process]（已按 mem_mb 降序）。 */
    fun processes(baseUrl: String, token: String): ApiResult<List<MonitorProcess>> =
        mapArray(
            ApiClient.requestArray("GET", baseUrl, "/api/monitor/processes", token = token),
            ::parseMonitorProcesses,
        )

    /** GET /api/monitor/health（公开）→ {status, service}。 */
    fun health(baseUrl: String, token: String): ApiResult<MonitorHealth> =
        mapObject(ApiClient.request("GET", baseUrl, "/api/monitor/health", token = token), ::parseMonitorHealth)

    /** GET /api/monitor/bots/summary → {total, online, offline}。 */
    fun botsSummary(baseUrl: String, token: String): ApiResult<MonitorBotsSummary> =
        mapObject(
            ApiClient.request("GET", baseUrl, "/api/monitor/bots/summary", token = token),
            ::parseMonitorBotsSummary,
        )

    /** 一次拉齐 MonitorScreen 所需数据：metrics / alerts / alertEvents / processes / botsSummary。 */
    fun snapshot(baseUrl: String, token: String): ApiResult<MonitorSnapshot> {
        val rMetrics = metrics(baseUrl, token)
        if (rMetrics is ApiResult.Err) return rMetrics
        val rAlerts = alerts(baseUrl, token)
        if (rAlerts is ApiResult.Err) return rAlerts
        val rEvents = alertEvents(baseUrl, token)
        if (rEvents is ApiResult.Err) return rEvents
        val rProcesses = processes(baseUrl, token)
        if (rProcesses is ApiResult.Err) return rProcesses
        val rBots = botsSummary(baseUrl, token)
        if (rBots is ApiResult.Err) return rBots
        return ApiResult.Ok(
            MonitorSnapshot(
                metrics = (rMetrics as ApiResult.Ok<List<MonitorMetric>>).data,
                alerts = (rAlerts as ApiResult.Ok<List<MonitorAlertRule>>).data,
                alertEvents = (rEvents as ApiResult.Ok<List<MonitorAlertEvent>>).data,
                processes = (rProcesses as ApiResult.Ok<List<MonitorProcess>>).data,
                botsSummary = (rBots as ApiResult.Ok<MonitorBotsSummary>).data,
            )
        )
    }
}
