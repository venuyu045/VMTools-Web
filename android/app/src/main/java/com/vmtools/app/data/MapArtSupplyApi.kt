package com.vmtools.app.data

import org.json.JSONArray
import org.json.JSONObject
import java.net.URLEncoder

/**
 * v0.5.0 · 地图画「补货配置」API 封装（数据层）。
 *
 * 覆盖：补货传送指令 / 补货潜影盒 / 食物配置 / 食物潜影盒 / 任务睡觉点 /
 * 每 Bot 独立床 / 补货模板 / 任务编辑与删除。
 * 约定与 ApiClient 一致：路径参数统一 URLEncoder 编码，返回 ApiResult<T>。
 * 所有请求都走 ApiClient.request（internal，同模块可见），不引入第三方依赖。
 */

/** 整数坐标点（潜影盒坐标 / 床的方块坐标）。 */
data class MapArtSupplyCoord(
    val x: Int = 0,
    val y: Int = 0,
    val z: Int = 0,
)

/** GET/PUT /api/build/map-art/tasks/{id}/supply-boxes 的单个材料条目。 */
data class MapArtSupplyBoxItem(
    val itemId: String = "",
    val displayName: String = "",
    val boxes: List<MapArtSupplyCoord> = emptyList(),
)

/** 补货配置的 6 个基础字段；PUT 时只发这 6 个，绝不发 colors（响应生成物）。 */
data class MapArtSupplyConfig(
    val go: String = "",
    val save: String = "",
    val returnCmd: String = "",
    val returnFixed: String = "",
    val pathMode: String = "",
    val stripResetMode: String = "",
)

/** 食物配置（全局共享，所有任务同一份）。 */
data class MapArtFoodConfig(
    val itemId: String = "",
    val goCommand: String = "",
    val waitAfterGoMs: Int = 5000,
    val eatThresholdFood: Int = 15,
    val eatThresholdHealth: Int = 15,
    val autoEatEnabled: Boolean = false,
    val autoFoodRestockEnabled: Boolean = false,
)

/** GET /api/build/map-art/tasks/{id}/food-boxes 的返回：{item_id, boxes}。 */
data class MapArtFoodBoxes(
    val itemId: String = "",
    val boxes: List<MapArtSupplyCoord> = emptyList(),
)

/** 任务级睡觉点；未配置时三个字段都是 null（全 0 提交 = 清空）。 */
data class MapArtSleepPoint(
    val x: Int? = null,
    val y: Int? = null,
    val z: Int? = null,
)

/** GET /api/mcc-bots/{bot_id}/sleep/status 里本页用到的字段（sleep_point 可能为 null）。 */
data class MapArtBotSleepStatus(
    val botId: String = "",
    val sleepPoint: MapArtSupplyCoord? = null,
    val enabled: Boolean = false,
)

/** 补货模板条目（GET /api/build/map-art/supply-templates）。 */
data class MapArtSupplyTemplate(
    val id: Int = 0,
    val name: String = "",
    val materialCount: Int = 0,
    val createdAt: String = "",
)

/** POST /api/build/map-art/supply-templates/{id}/apply 的返回。 */
data class MapArtSupplyApplyResult(
    val saved: Int = 0,
    val appliedMaterials: Boolean = false,
)

object MapArtSupplyApi {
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

    private fun okUnit(r: ApiResult<JSONObject>): ApiResult<Unit> = map(r) { Unit }

    /** JSON 数组 → List<JSONObject>（缺字段 / 非数组一律空表，宽容解析）。 */
    private fun objList(o: JSONObject, key: String): List<JSONObject> {
        val arr = o.optJSONArray(key) ?: return emptyList()
        val out = ArrayList<JSONObject>(arr.length())
        for (i in 0 until arr.length()) {
            arr.optJSONObject(i)?.let { out.add(it) }
        }
        return out
    }

    private fun parseCoord(o: JSONObject): MapArtSupplyCoord =
        MapArtSupplyCoord(x = o.int("x"), y = o.int("y"), z = o.int("z"))

    private fun coordsJson(boxes: List<MapArtSupplyCoord>): JSONArray {
        val arr = JSONArray()
        boxes.forEach { b ->
            arr.put(JSONObject().put("x", b.x).put("y", b.y).put("z", b.z))
        }
        return arr
    }

    private fun parseSupplyBoxItem(o: JSONObject): MapArtSupplyBoxItem =
        MapArtSupplyBoxItem(
            itemId = o.str("item_id"),
            displayName = o.str("display_name"),
            boxes = objList(o, "boxes").map { parseCoord(it) },
        )

    private fun parseSupplyConfig(o: JSONObject): MapArtSupplyConfig =
        MapArtSupplyConfig(
            go = o.str("go"),
            save = o.str("save"),
            returnCmd = o.str("return"),
            returnFixed = o.str("return_fixed"),
            pathMode = o.str("path_mode"),
            stripResetMode = o.str("strip_reset_mode"),
        )

    /* ───────────────────────── 补货传送指令 / 推进模式 ───────────────────────── */

    /** GET /api/build/map-art/tasks/{task_id}/supply-config */
    fun getSupplyConfig(baseUrl: String, token: String, taskId: String): ApiResult<MapArtSupplyConfig> =
        map(
            ApiClient.request(
                "GET", baseUrl,
                "/api/build/map-art/tasks/${enc(taskId)}/supply-config",
                null, token,
            )
        ) { parseSupplyConfig(it) }

    /** PUT /api/build/map-art/tasks/{task_id}/supply-config（只发 6 个基础字段，绝不带 colors）。 */
    fun saveSupplyConfig(
        baseUrl: String,
        token: String,
        taskId: String,
        config: MapArtSupplyConfig,
    ): ApiResult<Unit> = okUnit(
        ApiClient.request(
            "PUT", baseUrl,
            "/api/build/map-art/tasks/${enc(taskId)}/supply-config",
            JSONObject()
                .put("go", config.go.trim())
                .put("save", config.save.trim())
                .put("return", config.returnCmd.trim())
                .put("return_fixed", config.returnFixed.trim())
                .put("path_mode", config.pathMode)
                .put("strip_reset_mode", config.stripResetMode),
            token,
        )
    )

    /* ───────────────────────── 补货潜影盒（材料 ↔ 坐标） ───────────────────────── */

    /** GET /api/build/map-art/tasks/{task_id}/supply-boxes → {items:[{item_id,display_name,boxes}]} */
    fun getSupplyBoxes(
        baseUrl: String,
        token: String,
        taskId: String,
    ): ApiResult<List<MapArtSupplyBoxItem>> = map(
        ApiClient.request(
            "GET", baseUrl,
            "/api/build/map-art/tasks/${enc(taskId)}/supply-boxes",
            null, token,
        )
    ) { o -> objList(o, "items").map { parseSupplyBoxItem(it) } }

    /** PUT .../supply-boxes，body 同形 {"items":[{"item_id","boxes":[{"x","y","z"}]}]}（整体替换）。 */
    fun saveSupplyBoxes(
        baseUrl: String,
        token: String,
        taskId: String,
        items: List<MapArtSupplyBoxItem>,
    ): ApiResult<Int> = map(
        ApiClient.request(
            "PUT", baseUrl,
            "/api/build/map-art/tasks/${enc(taskId)}/supply-boxes",
            JSONObject().put(
                "items",
                JSONArray().also { arr ->
                    items.forEach { item ->
                        arr.put(
                            JSONObject()
                                .put("item_id", item.itemId)
                                .put("boxes", coordsJson(item.boxes))
                        )
                    }
                },
            ),
            token,
        )
    ) { o -> o.int("saved") }

    /* ───────────────────────── 食物配置 / 食物潜影盒（全局共享） ───────────────────────── */

    /** GET .../food-config（全局共享）。 */
    fun getFoodConfig(baseUrl: String, token: String, taskId: String): ApiResult<MapArtFoodConfig> =
        map(
            ApiClient.request(
                "GET", baseUrl,
                "/api/build/map-art/tasks/${enc(taskId)}/food-config",
                null, token,
            )
        ) { o ->
            val legacy = o.bool("auto_food_enabled")
            val hasEat = o.has("auto_eat_enabled") && !o.isNull("auto_eat_enabled")
            val hasRestock = o.has("auto_food_restock_enabled") && !o.isNull("auto_food_restock_enabled")
            MapArtFoodConfig(
                itemId = o.str("item_id"),
                goCommand = o.str("go_command"),
                waitAfterGoMs = o.int("wait_after_go_ms", 5000),
                eatThresholdFood = o.int("eat_threshold_food", 15),
                eatThresholdHealth = o.int("eat_threshold_health", 15),
                autoEatEnabled = if (hasEat) o.bool("auto_eat_enabled") else legacy,
                autoFoodRestockEnabled = if (hasRestock) o.bool("auto_food_restock_enabled") else legacy,
            )
        }

    /** PUT .../food-config：字段名同 GET（food_boxes 不传，走 food-boxes 单独保存）。 */
    fun saveFoodConfig(
        baseUrl: String,
        token: String,
        taskId: String,
        config: MapArtFoodConfig,
    ): ApiResult<Unit> = okUnit(
        ApiClient.request(
            "PUT", baseUrl,
            "/api/build/map-art/tasks/${enc(taskId)}/food-config",
            JSONObject()
                .put("item_id", config.itemId.trim())
                .put("go_command", config.goCommand.trim())
                .put("wait_after_go_ms", config.waitAfterGoMs)
                .put("eat_threshold_food", config.eatThresholdFood)
                .put("eat_threshold_health", config.eatThresholdHealth)
                .put("auto_eat_enabled", config.autoEatEnabled)
                .put("auto_food_restock_enabled", config.autoFoodRestockEnabled)
                .put("auto_food_enabled", config.autoEatEnabled || config.autoFoodRestockEnabled),
            token,
        )
    )

    /** GET .../food-boxes → {item_id, boxes:[{x,y,z}]}（全局共享）。 */
    fun getFoodBoxes(baseUrl: String, token: String, taskId: String): ApiResult<MapArtFoodBoxes> =
        map(
            ApiClient.request(
                "GET", baseUrl,
                "/api/build/map-art/tasks/${enc(taskId)}/food-boxes",
                null, token,
            )
        ) { o ->
            MapArtFoodBoxes(
                itemId = o.str("item_id"),
                boxes = objList(o, "boxes").map { parseCoord(it) },
            )
        }

    /**
     * PUT .../food-boxes：body 必须是 {"items":[{"item_id":"<当前 food item_id>","boxes":[...]}]}
     * （不是 boxes 顶层；照 SupplyBoxesRequest）。
     */
    fun saveFoodBoxes(
        baseUrl: String,
        token: String,
        taskId: String,
        itemId: String,
        boxes: List<MapArtSupplyCoord>,
    ): ApiResult<Unit> = okUnit(
        ApiClient.request(
            "PUT", baseUrl,
            "/api/build/map-art/tasks/${enc(taskId)}/food-boxes",
            JSONObject().put(
                "items",
                JSONArray().put(
                    JSONObject()
                        .put("item_id", itemId)
                        .put("boxes", coordsJson(boxes))
                ),
            ),
            token,
        )
    )

    /* ───────────────────────── 任务睡觉点 + 每 Bot 独立床 ───────────────────────── */

    /** GET .../sleep-point → {x,y,z}（未配置时三者为 null）。 */
    fun getSleepPoint(baseUrl: String, token: String, taskId: String): ApiResult<MapArtSleepPoint> =
        map(
            ApiClient.request(
                "GET", baseUrl,
                "/api/build/map-art/tasks/${enc(taskId)}/sleep-point",
                null, token,
            )
        ) { o ->
            MapArtSleepPoint(
                x = o.intOrNull("x"),
                y = o.intOrNull("y"),
                z = o.intOrNull("z"),
            )
        }

    /** PUT .../sleep-point：全 0 = 清空。 */
    fun saveSleepPoint(
        baseUrl: String,
        token: String,
        taskId: String,
        x: Int,
        y: Int,
        z: Int,
    ): ApiResult<Unit> = okUnit(
        ApiClient.request(
            "PUT", baseUrl,
            "/api/build/map-art/tasks/${enc(taskId)}/sleep-point",
            JSONObject().put("x", x).put("y", y).put("z", z),
            token,
        )
    )

    /** GET /api/mcc-bots/{bot_id}/sleep/status → 只取 sleep_point（可能 null）与 enabled。 */
    fun getBotSleepStatus(baseUrl: String, token: String, botId: String): ApiResult<MapArtBotSleepStatus> =
        map(
            ApiClient.request(
                "GET", baseUrl,
                "/api/mcc-bots/${enc(botId)}/sleep/status",
                null, token,
            )
        ) { o ->
            MapArtBotSleepStatus(
                botId = o.str("bot_id").ifBlank { botId },
                sleepPoint = o.optJSONObject("sleep_point")?.let { parseCoord(it) },
                enabled = o.bool("enabled"),
            )
        }

    /** PUT /api/mcc-bots/{bot_id}/sleep/point，body {x,y,z}。 */
    fun saveBotSleepPoint(
        baseUrl: String,
        token: String,
        botId: String,
        x: Int,
        y: Int,
        z: Int,
    ): ApiResult<Unit> = okUnit(
        ApiClient.request(
            "PUT", baseUrl,
            "/api/mcc-bots/${enc(botId)}/sleep/point",
            JSONObject().put("x", x).put("y", y).put("z", z),
            token,
        )
    )

    /** DELETE /api/mcc-bots/{bot_id}/sleep/point（清除该 bot 独立床，回退默认床）。 */
    fun clearBotSleepPoint(baseUrl: String, token: String, botId: String): ApiResult<Unit> = okUnit(
        ApiClient.request(
            "DELETE", baseUrl,
            "/api/mcc-bots/${enc(botId)}/sleep/point",
            null, token,
        )
    )

    /* ───────────────────────── 补货模板 ───────────────────────── */

    /** GET /api/build/map-art/supply-templates → {templates:[{id,name,material_count,...}]} */
    fun getSupplyTemplates(baseUrl: String, token: String): ApiResult<List<MapArtSupplyTemplate>> = map(
        ApiClient.request("GET", baseUrl, "/api/build/map-art/supply-templates", null, token)
    ) { o ->
        objList(o, "templates").map { t ->
            MapArtSupplyTemplate(
                id = t.int("id"),
                name = t.str("name"),
                materialCount = t.int("material_count"),
                createdAt = t.str("created_at"),
            )
        }
    }

    /** POST /api/build/map-art/supply-templates/{tpl_id}/apply，body {"task_id": taskId}。 */
    fun applySupplyTemplate(
        baseUrl: String,
        token: String,
        templateId: Int,
        taskId: String,
    ): ApiResult<MapArtSupplyApplyResult> = map(
        ApiClient.request(
            "POST", baseUrl,
            "/api/build/map-art/supply-templates/$templateId/apply",
            JSONObject().put("task_id", taskId),
            token,
        )
    ) { o ->
        MapArtSupplyApplyResult(
            saved = o.int("saved"),
            appliedMaterials = o.bool("applied_materials"),
        )
    }

    /* ───────────────────────── 任务编辑 / 删除（MapArtDetail「⋯」菜单用） ───────────────────────── */

    /** PATCH /api/build/map-art/tasks/{task_id}：只发需要改的字段（name / origin_x / origin_y / origin_z）。 */
    fun updateTask(
        baseUrl: String,
        token: String,
        taskId: String,
        name: String? = null,
        originX: Int? = null,
        originY: Int? = null,
        originZ: Int? = null,
    ): ApiResult<Unit> {
        val body = JSONObject()
        if (name != null && name.isNotBlank()) body.put("name", name.trim())
        if (originX != null) body.put("origin_x", originX)
        if (originY != null) body.put("origin_y", originY)
        if (originZ != null) body.put("origin_z", originZ)
        return okUnit(ApiClient.request("PATCH", baseUrl, "/api/build/map-art/tasks/${enc(taskId)}", body, token))
    }

    /** DELETE /api/build/map-art/tasks/{task_id}（仅 draft/cancelled/completed，后端会再校验）。 */
    fun deleteTask(baseUrl: String, token: String, taskId: String): ApiResult<Unit> = okUnit(
        ApiClient.request("DELETE", baseUrl, "/api/build/map-art/tasks/${enc(taskId)}", null, token)
    )
}
