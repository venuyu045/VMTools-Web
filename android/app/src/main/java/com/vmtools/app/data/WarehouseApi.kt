package com.vmtools.app.data

import org.json.JSONObject
import java.net.URLEncoder

/**
 * v0.5.0 · 仓库扫描（仓库状态 / 仓库详情）API 封装。
 *
 * 覆盖：仓库总览聚合（GET /api/app/warehouses/overview）、仓库详情、扫描状态、
 * 扫描控制（POST /api/app/warehouses/{id}/scan-control）、扫描队列、与上次扫描对比、
 * 材料 Top 列表、跨仓库物品搜索。
 * 复用 ApiClient.request 的 ApiResult 约定（HTTP 非 2xx 时 message 已从 detail 取）。
 */

data class WarehouseOverviewItem(
    val warehouseId: String = "",
    val name: String = "",
    val containerCount: Int = 0,
    val totalItems: Long = 0L,
    val materialCount: Int = 0,
    val lastScanTime: String? = null,
    val scanStatus: String = "idle",
    val scanProgress: Double = 0.0,
    val scanScanned: Int = 0,
    val scanTotal: Int = 0,
    val scanItems: Long = 0L,
    val scanSpeed: Double = 0.0,
    val scanEtaSeconds: Double? = null,
    val queuePosition: Int? = null,
)

data class WarehouseOverviewResponse(
    val items: List<WarehouseOverviewItem> = emptyList(),
    val total: Int = 0,
)

/** GET /api/warehouses/{id} 的仓库信息（只取页面要用的字段）。 */
data class WarehouseInfo(
    val warehouseId: String = "",
    val name: String = "",
    val lastScanTime: String? = null,
    val containerCount: Int = 0,
    val totalItems: Long = 0L,
    val materialCount: Int = 0,
    val teleportCmd: String = "",
    val logisticsEnabled: Boolean = false,
)

/** GET /api/warehouses/{id}/scan-status。progress 为 0-100 的百分数。 */
data class WarehouseScanStatus(
    val warehouseId: String = "",
    val status: String = "idle",
    val progress: Double = 0.0,
    val currentPos: String? = null,
    val totalContainers: Int = 0,
    val scannedContainers: Int = 0,
    val failedContainers: Int = 0,
    val itemsScanned: Long = 0L,
    val startedAt: String? = null,
    val finishedAt: String? = null,
    val speed: Double = 0.0,
    val etaSeconds: Double? = null,
    val elapsedSeconds: Double? = null,
    val concurrency: Int? = null,
)

data class WarehouseScanDiffSummary(
    val added: Int = 0,
    val removed: Int = 0,
    val increased: Int = 0,
    val decreased: Int = 0,
    val unchanged: Int = 0,
)

data class WarehouseScanDiffItem(
    val itemId: String = "",
    val displayName: String = "",
    val itemNameZh: String = "",
    val before: Long = 0L,
    val after: Long = 0L,
    val delta: Long = 0L,
    val change: String = "",
)

data class WarehouseScanDiffResponse(
    val warehouseId: String = "",
    val hasPrevious: Boolean = false,
    val prevScanTime: String? = null,
    val curScanTime: String? = null,
    val summary: WarehouseScanDiffSummary = WarehouseScanDiffSummary(),
    val items: List<WarehouseScanDiffItem> = emptyList(),
)

data class WarehouseMaterial(
    val itemId: String = "",
    val displayName: String = "",
    val itemNameZh: String = "",
    val count: Long = 0L,
)

data class WarehouseMaterialsPage(
    val items: List<WarehouseMaterial> = emptyList(),
    val total: Int = 0,
    val page: Int = 1,
    val pageSize: Int = 100,
)

/** GET /api/warehouses/scan-queue 的单项（字段同 scan_queue_manager.list_queue()）。 */
data class WarehouseScanQueueItem(
    val queueId: String = "",
    val warehouseId: String = "",
    val botId: String = "",
    val priority: Int = 0,
    val status: String = "",
    val error: String? = null,
    val totalContainers: Int = 0,
    val scannedContainers: Int = 0,
    val itemsScanned: Long = 0L,
    val failedContainers: Int = 0,
    val progress: Double = 0.0,
    val createdAt: String? = null,
    val startedAt: String? = null,
    val finishedAt: String? = null,
    val speed: Double = 0.0,
    val etaSeconds: Double? = null,
    val elapsedSeconds: Double? = null,
    val concurrency: Int? = null,
)

data class WarehouseScanQueueResponse(
    val items: List<WarehouseScanQueueItem> = emptyList(),
)

data class WarehouseItemSearchContainer(
    val x: Int = 0,
    val y: Int = 0,
    val z: Int = 0,
    val count: Long = 0L,
    val slot: Int = -1,
)

data class WarehouseItemSearchWarehouse(
    val warehouseId: String = "",
    val warehouseName: String = "",
    val count: Long = 0L,
    val containers: List<WarehouseItemSearchContainer> = emptyList(),
)

data class WarehouseItemSearchItem(
    val itemId: String = "",
    val displayName: String = "",
    val itemNameZh: String = "",
    val totalCount: Long = 0L,
    val warehouses: List<WarehouseItemSearchWarehouse> = emptyList(),
)

data class WarehouseItemSearchResponse(
    val items: List<WarehouseItemSearchItem> = emptyList(),
    val total: Int = 0,
)

/** POST /api/app/warehouses/{id}/scan-control 的响应：{ok, message, queue_id?}。 */
data class WarehouseScanControlResult(
    val ok: Boolean = false,
    val message: String = "",
    val queueId: String? = null,
)

/* ───────────────────────── JSON 解析小工具（对缺字段宽容） ───────────────────────── */

private fun JSONObject.arrObjects(key: String): List<JSONObject> {
    val arr = optJSONArray(key) ?: return emptyList()
    val out = ArrayList<JSONObject>(arr.length())
    for (i in 0 until arr.length()) {
        val o = arr.optJSONObject(i)
        if (o != null) out.add(o)
    }
    return out
}

fun parseWarehouseOverview(o: JSONObject): WarehouseOverviewResponse = WarehouseOverviewResponse(
    items = o.arrObjects("items").map { it ->
        WarehouseOverviewItem(
            warehouseId = it.str("warehouse_id"),
            name = it.str("name"),
            containerCount = it.int("container_count"),
            totalItems = it.lng("total_items"),
            materialCount = it.int("material_count"),
            lastScanTime = it.strOrNull("last_scan_time")?.takeIf { v -> v.isNotBlank() },
            scanStatus = it.str("scan_status", "idle").ifBlank { "idle" },
            scanProgress = it.num("scan_progress"),
            scanScanned = it.int("scan_scanned"),
            scanTotal = it.int("scan_total"),
            scanItems = it.lng("scan_items"),
            scanSpeed = it.num("scan_speed").takeIf { v -> v.isFinite() && v >= 0.0 } ?: 0.0,
            scanEtaSeconds = if (it.isNull("scan_eta_seconds")) null else it.num("scan_eta_seconds").takeIf { v -> v.isFinite() && v >= 0.0 },
            queuePosition = it.intOrNull("queue_position"),
        )
    },
    total = o.int("total"),
)

fun parseWarehouseInfo(o: JSONObject): WarehouseInfo = WarehouseInfo(
    warehouseId = o.str("warehouse_id"),
    name = o.str("name"),
    lastScanTime = o.strOrNull("last_scan_time")?.takeIf { it.isNotBlank() },
    containerCount = o.int("container_count"),
    totalItems = o.lng("total_items"),
    materialCount = o.int("material_count"),
    teleportCmd = o.str("teleport_cmd").ifBlank { o.str("logistics_teleport_cmd") },
    logisticsEnabled = o.bool("logistics_enabled"),
)

fun parseWarehouseScanStatus(o: JSONObject): WarehouseScanStatus = WarehouseScanStatus(
    warehouseId = o.str("warehouse_id"),
    status = o.str("status", "idle").ifBlank { "idle" },
    progress = o.num("progress"),
    currentPos = o.strOrNull("current_pos")?.takeIf { it.isNotBlank() },
    totalContainers = o.int("total_containers"),
    scannedContainers = o.int("scanned_containers"),
    failedContainers = o.int("failed_containers"),
    itemsScanned = o.lng("items_scanned"),
    startedAt = o.strOrNull("started_at")?.takeIf { it.isNotBlank() },
    finishedAt = o.strOrNull("finished_at")?.takeIf { it.isNotBlank() },
    speed = o.num("speed").takeIf { it.isFinite() && it >= 0.0 } ?: 0.0,
    etaSeconds = if (o.isNull("eta_seconds")) null else o.num("eta_seconds").takeIf { it.isFinite() && it >= 0.0 },
    elapsedSeconds = if (o.isNull("elapsed_seconds")) null else o.num("elapsed_seconds").takeIf { it.isFinite() && it >= 0.0 },
    concurrency = o.intOrNull("concurrency"),
)

fun parseWarehouseScanDiff(o: JSONObject): WarehouseScanDiffResponse {
    val sm = o.optJSONObject("summary")
    return WarehouseScanDiffResponse(
        warehouseId = o.str("warehouse_id"),
        hasPrevious = o.bool("has_previous"),
        prevScanTime = o.strOrNull("prev_scan_time")?.takeIf { it.isNotBlank() },
        curScanTime = o.strOrNull("cur_scan_time")?.takeIf { it.isNotBlank() },
        summary = WarehouseScanDiffSummary(
            added = sm?.int("added") ?: 0,
            removed = sm?.int("removed") ?: 0,
            increased = sm?.int("increased") ?: 0,
            decreased = sm?.int("decreased") ?: 0,
            unchanged = sm?.int("unchanged") ?: 0,
        ),
        items = o.arrObjects("items").map { it ->
            WarehouseScanDiffItem(
                itemId = it.str("item_id"),
                displayName = it.str("display_name"),
                itemNameZh = it.str("item_name_zh"),
                before = it.lng("before"),
                after = it.lng("after"),
                delta = it.lng("delta"),
                change = it.str("change"),
            )
        },
    )
}

fun parseWarehouseMaterialsPage(o: JSONObject): WarehouseMaterialsPage = WarehouseMaterialsPage(
    items = o.arrObjects("items").map { it ->
        WarehouseMaterial(
            itemId = it.str("item_id"),
            displayName = it.str("display_name"),
            itemNameZh = it.str("item_name_zh"),
            count = it.lng("count"),
        )
    },
    total = o.int("total"),
    page = o.int("page", 1),
    pageSize = o.int("page_size", 100),
)

fun parseWarehouseScanQueue(o: JSONObject): WarehouseScanQueueResponse = WarehouseScanQueueResponse(
    items = o.arrObjects("items").map { it ->
        WarehouseScanQueueItem(
            queueId = it.str("queue_id"),
            warehouseId = it.str("warehouse_id"),
            botId = it.str("bot_id"),
            priority = it.int("priority"),
            status = it.str("status"),
            error = it.strOrNull("error")?.takeIf { v -> v.isNotBlank() },
            totalContainers = it.int("total_containers"),
            scannedContainers = it.int("scanned_containers"),
            itemsScanned = it.lng("items_scanned"),
            failedContainers = it.int("failed_containers"),
            progress = it.num("progress"),
            createdAt = it.strOrNull("created_at")?.takeIf { v -> v.isNotBlank() },
            startedAt = it.strOrNull("started_at")?.takeIf { v -> v.isNotBlank() },
            finishedAt = it.strOrNull("finished_at")?.takeIf { v -> v.isNotBlank() },
            speed = it.num("speed").takeIf { v -> v.isFinite() && v >= 0.0 } ?: 0.0,
            etaSeconds = if (it.isNull("eta_seconds")) null else it.num("eta_seconds").takeIf { v -> v.isFinite() && v >= 0.0 },
            elapsedSeconds = if (it.isNull("elapsed_seconds")) null else it.num("elapsed_seconds").takeIf { v -> v.isFinite() && v >= 0.0 },
            concurrency = it.intOrNull("concurrency"),
        )
    },
)

fun parseWarehouseItemSearch(o: JSONObject): WarehouseItemSearchResponse = WarehouseItemSearchResponse(
    items = o.arrObjects("items").map { it ->
        WarehouseItemSearchItem(
            itemId = it.str("item_id"),
            displayName = it.str("display_name"),
            itemNameZh = it.str("item_name_zh"),
            totalCount = it.lng("total_count"),
            warehouses = it.arrObjects("warehouses").map { w ->
                WarehouseItemSearchWarehouse(
                    warehouseId = w.str("warehouse_id"),
                    warehouseName = w.str("warehouse_name"),
                    count = w.lng("count"),
                    containers = w.arrObjects("containers").map { c ->
                        WarehouseItemSearchContainer(
                            x = c.int("x"),
                            y = c.int("y"),
                            z = c.int("z"),
                            count = c.lng("count"),
                            slot = c.int("slot", -1),
                        )
                    },
                )
            },
        )
    },
    total = o.int("total"),
)

fun parseWarehouseScanControl(o: JSONObject): WarehouseScanControlResult = WarehouseScanControlResult(
    ok = o.bool("ok"),
    message = o.str("message"),
    queueId = o.strOrNull("queue_id")?.takeIf { it.isNotBlank() },
)

/* ───────────────────────── API 入口 ───────────────────────── */

object WarehouseApi {
    private fun enc(s: String): String = ApiClient.encPath(s)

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

    /** 仓库总览（v0.5.0 新聚合接口，一次拿全部仓库 + 扫描状态 + 队列位置）。 */
    fun overview(baseUrl: String, token: String): ApiResult<WarehouseOverviewResponse> =
        map(ApiClient.request("GET", baseUrl, "/api/app/warehouses/overview", token = token), ::parseWarehouseOverview)

    /** 仓库详情：GET /api/warehouses/{id}。 */
    fun detail(baseUrl: String, token: String, warehouseId: String): ApiResult<WarehouseInfo> =
        map(ApiClient.request("GET", baseUrl, "/api/warehouses/${enc(warehouseId)}", token = token), ::parseWarehouseInfo)

    /** 扫描状态：GET /api/warehouses/{id}/scan-status。 */
    fun scanStatus(baseUrl: String, token: String, warehouseId: String): ApiResult<WarehouseScanStatus> =
        map(
            ApiClient.request("GET", baseUrl, "/api/warehouses/${enc(warehouseId)}/scan-status", token = token),
            ::parseWarehouseScanStatus,
        )

    /** 扫描控制：POST /api/app/warehouses/{id}/scan-control（action = start|pause|resume|cancel）。 */
    fun scanControl(
        baseUrl: String,
        token: String,
        warehouseId: String,
        action: String,
        botId: String? = null,
        queueId: String? = null,
    ): ApiResult<WarehouseScanControlResult> {
        val body = JSONObject().put("action", action)
        if (!botId.isNullOrBlank()) body.put("bot_id", botId)
        if (!queueId.isNullOrBlank()) body.put("queue_id", queueId)
        return map(
            ApiClient.request("POST", baseUrl, "/api/app/warehouses/${enc(warehouseId)}/scan-control", body, token),
            ::parseWarehouseScanControl,
        )
    }

    /** 扫描队列：GET /api/warehouses/scan-queue → {items:[...]}。 */
    fun scanQueue(baseUrl: String, token: String): ApiResult<WarehouseScanQueueResponse> =
        map(ApiClient.request("GET", baseUrl, "/api/warehouses/scan-queue", token = token), ::parseWarehouseScanQueue)

    /** 与上次扫描对比：GET /api/warehouses/{id}/scan-diff。 */
    fun scanDiff(baseUrl: String, token: String, warehouseId: String): ApiResult<WarehouseScanDiffResponse> =
        map(
            ApiClient.request("GET", baseUrl, "/api/warehouses/${enc(warehouseId)}/scan-diff", token = token),
            ::parseWarehouseScanDiff,
        )

    /** 材料列表（Top100）：GET /api/warehouses/{id}/materials?page=1&page_size=100。 */
    fun materials(
        baseUrl: String,
        token: String,
        warehouseId: String,
        page: Int = 1,
        pageSize: Int = 100,
    ): ApiResult<WarehouseMaterialsPage> =
        map(
            ApiClient.request(
                "GET", baseUrl,
                "/api/warehouses/${enc(warehouseId)}/materials?page=$page&page_size=$pageSize",
                token = token,
            ),
            ::parseWarehouseMaterialsPage,
        )

    /** 跨仓库物品搜索：GET /api/warehouses/items/search?q=<enc>&limit=50。 */
    fun searchItems(
        baseUrl: String,
        token: String,
        query: String,
        limit: Int = 50,
    ): ApiResult<WarehouseItemSearchResponse> =
        map(
            ApiClient.request(
                "GET", baseUrl,
                "/api/warehouses/items/search?q=${enc(query)}&limit=$limit",
                token = token,
            ),
            ::parseWarehouseItemSearch,
        )
}
