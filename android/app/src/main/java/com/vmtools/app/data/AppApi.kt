package com.vmtools.app.data

/**
 * v0.9.0 · Android APP 专用接口门面（AppApi）。
 *
 * 仓库此前没有单独的 AppApi.kt（App 专用 BFF 的调用分散在 ApiClient.kt / WarehouseApi.kt 等
 * 文件）。本次新增本文件作为统一入口：把 /api/monitor/… 的接口在 AppApi 下再暴露一层，
 * 具体实现在 MonitorApi.kt（严格按 backend/src/vmtools_next/api/routers/monitor.py 的
 * 真实端点与字段）。
 *
 * 端点：GET /api/monitor/metrics、/api/monitor/alerts、/api/monitor/alerts/events、
 *      /api/monitor/processes、/api/monitor/health、/api/monitor/bots/summary。
 */
object AppApi {
    fun monitorMetrics(baseUrl: String, token: String, count: Int = 120) =
        MonitorApi.metrics(baseUrl, token, count)

    fun monitorAlerts(baseUrl: String, token: String) =
        MonitorApi.alerts(baseUrl, token)

    fun monitorAlertEvents(baseUrl: String, token: String, count: Int = 100) =
        MonitorApi.alertEvents(baseUrl, token, count)

    fun monitorProcesses(baseUrl: String, token: String) =
        MonitorApi.processes(baseUrl, token)

    fun monitorHealth(baseUrl: String, token: String) =
        MonitorApi.health(baseUrl, token)

    fun monitorBotsSummary(baseUrl: String, token: String) =
        MonitorApi.botsSummary(baseUrl, token)

    fun monitorSnapshot(baseUrl: String, token: String) =
        MonitorApi.snapshot(baseUrl, token)
}
