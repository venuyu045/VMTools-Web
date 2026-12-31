package com.vmtools.app.data

import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

/**
 * v0.3.0 · Bot 管理全量移植：API 封装。
 *
 * 复用网页版同一批后端接口（`/api/mcc/instances/…`、`/api/mcc-bots/…`、`/api/plugins/…`），
 * 与 `ApiClient` 的 `ApiResult` 约定一致。所有路径参数都经 URLEncoder 编码。
 */
object BotManageApi {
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

    private fun okUnit(r: ApiResult<JSONObject>): ApiResult<Unit> = map(r) { Unit }

    /* ───────────────────────── 实例管理（列表页新增动作） ───────────────────────── */

    /** 新建实例：POST /api/mcc/instances（body 要带 bot_engine）。成功返回 200。 */
    fun createInstance(baseUrl: String, token: String, body: JSONObject): ApiResult<Unit> =
        okUnit(ApiClient.request("POST", baseUrl, "/api/mcc/instances", body, token))

    /** 一键停止单个实例（force=true 同网页 stopInstance(id, true)）。 */
    fun stopInstanceForced(baseUrl: String, token: String, instanceId: String): ApiResult<Unit> =
        okUnit(
            ApiClient.request(
                "POST", baseUrl,
                "/api/mcc/instances/${enc(instanceId)}/stop",
                JSONObject().put("force", true).put("timeout_seconds", 10), token,
            )
        )

    data class KillAllResult(val killed: Int = 0)

    /** 强制终止所有：POST /api/mcc/instances/kill-all。 */
    fun killAllInstances(baseUrl: String, token: String): ApiResult<KillAllResult> = map(
        ApiClient.request("POST", baseUrl, "/api/mcc/instances/kill-all", null, token)
    ) { o -> KillAllResult(o.int("killed")) }

    /* ───────────────────────── 账号配置 / 账号模板 ───────────────────────── */

    fun getAccountConfig(baseUrl: String, token: String, instanceId: String): ApiResult<BotAccountConfig> = map(
        ApiClient.request("GET", baseUrl, "/api/mcc/instances/${enc(instanceId)}/account-config", null, token),
        ::parseBotAccountConfig,
    )

    /** 保存账号配置：PUT /api/mcc/instances/{id}/account-config。password 留空时不传该字段。 */
    fun saveAccountConfig(
        baseUrl: String, token: String, instanceId: String, body: JSONObject,
    ): ApiResult<BotAccountConfigSave> = map(
        ApiClient.request("PUT", baseUrl, "/api/mcc/instances/${enc(instanceId)}/account-config", body, token),
        ::parseBotAccountConfigSave,
    )

    fun applyAccountProfile(
        baseUrl: String, token: String, instanceId: String, profileId: String,
    ): ApiResult<BotAccountConfigSave> = map(
        ApiClient.request(
            "POST", baseUrl, "/api/mcc/instances/${enc(instanceId)}/account-config/apply-profile",
            JSONObject().put("profile_id", profileId), token,
        ),
        ::parseBotAccountConfigSave,
    )

    fun listAccountProfiles(baseUrl: String, token: String): ApiResult<List<BotAccountProfile>> = map(
        ApiClient.request("GET", baseUrl, "/api/mcc/instances/account-profiles", null, token),
        ::parseBotAccountProfileList,
    )

    fun createAccountProfile(
        baseUrl: String, token: String, body: JSONObject,
    ): ApiResult<BotAccountProfile> = map(
        ApiClient.request("POST", baseUrl, "/api/mcc/instances/account-profiles", body, token),
        ::parseBotAccountProfile,
    )

    /* ───────────────────────── 文件管理 ───────────────────────── */

    fun listFiles(baseUrl: String, token: String, instanceId: String, path: String = ""): ApiResult<BotFileList> = map(
        ApiClient.request("GET", baseUrl, "/api/mcc/instances/${enc(instanceId)}/files?path=${enc(path)}", null, token),
        ::parseBotFileList,
    )

    fun readFile(baseUrl: String, token: String, instanceId: String, path: String): ApiResult<BotFileContent> = map(
        ApiClient.request("GET", baseUrl, "/api/mcc/instances/${enc(instanceId)}/files/content?path=${enc(path)}", null, token),
        ::parseBotFileContent,
    )

    fun saveFile(
        baseUrl: String, token: String, instanceId: String, path: String, content: String,
        encoding: String = "utf-8",
    ): ApiResult<BotFileSaveResult> = map(
        ApiClient.request(
            "PUT", baseUrl, "/api/mcc/instances/${enc(instanceId)}/files/content",
            JSONObject().put("path", path).put("content", content).put("encoding", encoding.ifBlank { "utf-8" }), token,
        ),
        ::parseBotFileSaveResult,
    )

    fun createFile(
        baseUrl: String, token: String, instanceId: String, path: String, content: String = "",
    ): ApiResult<BotFileSaveResult> = map(
        ApiClient.request(
            "POST", baseUrl, "/api/mcc/instances/${enc(instanceId)}/files",
            JSONObject().put("path", path).put("content", content).put("overwrite", false), token,
        ),
        ::parseBotFileSaveResult,
    )

    fun createDirectory(
        baseUrl: String, token: String, instanceId: String, path: String,
    ): ApiResult<Unit> = okUnit(
        ApiClient.request(
            "POST", baseUrl, "/api/mcc/instances/${enc(instanceId)}/directories",
            JSONObject().put("path", path).put("overwrite", false), token,
        )
    )

    fun deleteFile(
        baseUrl: String, token: String, instanceId: String, path: String,
    ): ApiResult<Unit> = okUnit(
        ApiClient.request("DELETE", baseUrl, "/api/mcc/instances/${enc(instanceId)}/files?path=${enc(path)}", null, token)
    )

    fun renameFile(
        baseUrl: String, token: String, instanceId: String, sourcePath: String, targetPath: String,
    ): ApiResult<Unit> = okUnit(
        ApiClient.request(
            "POST", baseUrl, "/api/mcc/instances/${enc(instanceId)}/files/rename",
            JSONObject().put("source_path", sourcePath).put("target_path", targetPath).put("overwrite", false), token,
        )
    )

    /** 上传：接口吃 base64 文本（contentBase64）。 */
    fun uploadFile(
        baseUrl: String, token: String, instanceId: String, path: String, contentBase64: String,
        overwrite: Boolean = false,
    ): ApiResult<BotFileSaveResult> = map(
        ApiClient.request(
            "POST", baseUrl, "/api/mcc/instances/${enc(instanceId)}/files/upload",
            JSONObject().put("path", path).put("content", contentBase64).put("overwrite", overwrite), token,
        ),
        ::parseBotFileSaveResult,
    )

    fun downloadFile(
        baseUrl: String, token: String, instanceId: String, path: String,
    ): ApiResult<BotFileDownload> = map(
        ApiClient.request("GET", baseUrl, "/api/mcc/instances/${enc(instanceId)}/files/download?path=${enc(path)}", null, token),
        ::parseBotFileDownload,
    )

    /* ───────────────────────── 背包 / 容器 / 移动控制（mineflayer） ───────────────────────── */

    fun getInventory(baseUrl: String, token: String, botId: String): ApiResult<BotInventorySnapshot> = map(
        ApiClient.request("GET", baseUrl, "/api/mcc-bots/${enc(botId)}/inventory", null, token),
        ::parseBotInventorySnapshot,
    )

    fun inventoryAction(
        baseUrl: String, token: String, botId: String, slotId: Int, action: String, inventoryId: Int = 0,
    ): ApiResult<Unit> = okUnit(
        ApiClient.request(
            "POST", baseUrl, "/api/mcc-bots/${enc(botId)}/inventory/action",
            JSONObject().put("inventory_id", inventoryId).put("slot_id", slotId).put("action", action), token,
        )
    )

    fun inventoryDrop(
        baseUrl: String, token: String, botId: String, itemType: String, count: Int, slotId: Int? = null,
    ): ApiResult<Unit> {
        val body = JSONObject().put("item_type", itemType).put("count", count).put("inventory_id", 0)
        if (slotId != null) body.put("slot_id", slotId)
        return okUnit(ApiClient.request("POST", baseUrl, "/api/mcc-bots/${enc(botId)}/inventory/drop", body, token))
    }

    fun inventorySelectHotbar(baseUrl: String, token: String, botId: String, slot: Int): ApiResult<Unit> =
        okUnit(
            ApiClient.request(
                "POST", baseUrl, "/api/mcc-bots/${enc(botId)}/inventory/select-hotbar",
                JSONObject().put("slot", slot), token,
            )
        )

    fun inventoryMove(
        baseUrl: String, token: String, botId: String, slotId: Int, destSlotId: Int,
    ): ApiResult<Unit> = okUnit(
        ApiClient.request(
            "POST", baseUrl, "/api/mcc-bots/${enc(botId)}/inventory/move",
            JSONObject().put("slot_id", slotId).put("dest_slot_id", destSlotId), token,
        )
    )

    fun inventoryUse(
        baseUrl: String, token: String, botId: String, itemType: String? = null, slotId: Int? = null,
    ): ApiResult<Unit> {
        val body = JSONObject()
        if (!itemType.isNullOrBlank()) body.put("item_type", itemType)
        if (slotId != null) body.put("slot_id", slotId)
        return okUnit(ApiClient.request("POST", baseUrl, "/api/mcc-bots/${enc(botId)}/inventory/use", body, token))
    }

    fun inventoryClick(
        baseUrl: String, token: String, botId: String, target: String, slot: Int,
        mouseButton: Int = 0, containerId: String? = null, mode: Int = 0,
    ): ApiResult<JSONObject> {
        val body = JSONObject()
            .put("target", target)
            .put("slot", slot)
            .put("mouse_button", mouseButton)
            .put("mode", mode)
        if (!containerId.isNullOrBlank()) body.put("container_id", containerId)
        return ApiClient.request("POST", baseUrl, "/api/mcc-bots/${enc(botId)}/inventory/click", body, token)
    }

    fun inventoryActivateItem(baseUrl: String, token: String, botId: String): ApiResult<Unit> =
        okUnit(ApiClient.request("POST", baseUrl, "/api/mcc-bots/${enc(botId)}/inventory/activate-item", JSONObject(), token))

    fun inventoryActivateBlock(
        baseUrl: String, token: String, botId: String, x: Int, y: Int, z: Int,
    ): ApiResult<JSONObject> = ApiClient.request(
        "POST", baseUrl, "/api/mcc-bots/${enc(botId)}/inventory/activate-block",
        JSONObject().put("x", x).put("y", y).put("z", z), token,
    )

    fun scanContainers(baseUrl: String, token: String, botId: String, maxCount: Int = 300): ApiResult<List<BotContainerBlock>> = map(
        ApiClient.request("GET", baseUrl, "/api/mcc-bots/${enc(botId)}/inventory/containers?max_count=$maxCount", null, token)
    ) { o ->
        val arr = o.optJSONArray("blocks") ?: o.optJSONArray("containers")
        val out = ArrayList<BotContainerBlock>()
        if (arr != null) for (i in 0 until arr.length()) {
            val b = arr.optJSONObject(i) ?: continue
            out.add(
                BotContainerBlock(
                    x = b.int("x"), y = b.int("y"), z = b.int("z"),
                    name = b.str("name"), type = b.str("type"),
                )
            )
        }
        out
    }

    fun openContainer(baseUrl: String, token: String, botId: String, x: Int, y: Int, z: Int): ApiResult<JSONObject> =
        ApiClient.request(
            "POST", baseUrl, "/api/mcc-bots/${enc(botId)}/inventory/container/open",
            JSONObject().put("x", x).put("y", y).put("z", z), token,
        )

    fun containerSnapshot(baseUrl: String, token: String, botId: String, containerId: String): ApiResult<BotContainerSnapshot> =
        map(
            ApiClient.request("GET", baseUrl, "/api/mcc-bots/${enc(botId)}/inventory/container/${enc(containerId)}", null, token),
            ::parseBotContainerSnapshot,
        )

    fun closeContainer(baseUrl: String, token: String, botId: String, containerId: String): ApiResult<Unit> =
        okUnit(ApiClient.request("POST", baseUrl, "/api/mcc-bots/${enc(botId)}/inventory/container/${enc(containerId)}/close", JSONObject(), token))

    fun getBotState(baseUrl: String, token: String, botId: String): ApiResult<BotPlayerState> = map(
        ApiClient.request("GET", baseUrl, "/api/mcc-bots/${enc(botId)}/state", null, token),
        ::parseBotPlayerState,
    )

    fun control(baseUrl: String, token: String, botId: String, direction: String, state: Boolean): ApiResult<Unit> =
        okUnit(
            ApiClient.request(
                "POST", baseUrl, "/api/mcc-bots/${enc(botId)}/control",
                JSONObject().put("direction", direction).put("state", state), token,
            )
        )

    fun jump(baseUrl: String, token: String, botId: String): ApiResult<Unit> =
        okUnit(ApiClient.request("POST", baseUrl, "/api/mcc-bots/${enc(botId)}/jump", JSONObject(), token))

    fun sneak(baseUrl: String, token: String, botId: String, state: Boolean): ApiResult<Unit> =
        okUnit(ApiClient.request("POST", baseUrl, "/api/mcc-bots/${enc(botId)}/sneak", JSONObject().put("state", state), token))

    fun look(baseUrl: String, token: String, botId: String, yaw: Double, pitch: Double): ApiResult<JSONObject> =
        ApiClient.request(
            "POST", baseUrl, "/api/mcc-bots/${enc(botId)}/look",
            JSONObject().put("yaw", yaw).put("pitch", pitch), token,
        )

    /* ───────────────────────── 攻击（mineflayer） ───────────────────────── */

    fun combatStatus(baseUrl: String, token: String, botId: String): ApiResult<JSONObject> =
        ApiClient.request("GET", baseUrl, "/api/mcc-bots/${enc(botId)}/combat/status", null, token)

    fun combatEntities(
        baseUrl: String, token: String, botId: String, radius: Int = 16, targetTypes: List<String> = emptyList(),
    ): ApiResult<JSONObject> {
        val tt = if (targetTypes.isEmpty()) "" else "&target_types=" + enc(targetTypes.joinToString(","))
        return ApiClient.request("GET", baseUrl, "/api/mcc-bots/${enc(botId)}/combat/entities?radius=$radius$tt", null, token)
    }

    fun combatAutoAttack(baseUrl: String, token: String, botId: String, body: JSONObject): ApiResult<JSONObject> =
        ApiClient.request("POST", baseUrl, "/api/mcc-bots/${enc(botId)}/combat/auto-attack", body, token)

    fun combatAttack(baseUrl: String, token: String, botId: String, body: JSONObject): ApiResult<JSONObject> =
        ApiClient.request("POST", baseUrl, "/api/mcc-bots/${enc(botId)}/combat/attack", body, token)

    fun combatGuard(baseUrl: String, token: String, botId: String, body: JSONObject): ApiResult<JSONObject> =
        ApiClient.request("POST", baseUrl, "/api/mcc-bots/${enc(botId)}/combat/guard", body, token)

    fun combatStop(baseUrl: String, token: String, botId: String): ApiResult<JSONObject> =
        ApiClient.request("POST", baseUrl, "/api/mcc-bots/${enc(botId)}/combat/stop", JSONObject(), token)

    /* ───────────────────────── 功能：永昼（auto_sleep） ───────────────────────── */

    fun sleepStatus(baseUrl: String, token: String, botId: String): ApiResult<JSONObject> =
        ApiClient.request("GET", baseUrl, "/api/mcc-bots/${enc(botId)}/sleep/status", null, token)

    fun saveSleepPoint(baseUrl: String, token: String, botId: String, x: Int, y: Int, z: Int): ApiResult<JSONObject> =
        ApiClient.request(
            "PUT", baseUrl, "/api/mcc-bots/${enc(botId)}/sleep/point",
            JSONObject().put("x", x).put("y", y).put("z", z), token,
        )

    fun clearSleepPoint(baseUrl: String, token: String, botId: String): ApiResult<JSONObject> =
        ApiClient.request("DELETE", baseUrl, "/api/mcc-bots/${enc(botId)}/sleep/point", null, token)

    fun sleepNow(baseUrl: String, token: String, botId: String): ApiResult<JSONObject> =
        ApiClient.request("POST", baseUrl, "/api/mcc-bots/${enc(botId)}/sleep", JSONObject(), token)

    fun interactBed(baseUrl: String, token: String, botId: String): ApiResult<JSONObject> =
        ApiClient.request("POST", baseUrl, "/api/mcc-bots/${enc(botId)}/sleep/interact-bed", JSONObject(), token)

    /* ───────────────────────── 运行模式（普通 / 挂机 / 超级挂机，不影响登录账号） ───────────────────────── */

    fun getRuntimeProfile(baseUrl: String, token: String, instanceId: String): ApiResult<JSONObject> =
        ApiClient.request("GET", baseUrl, "/api/mcc/instances/${enc(instanceId)}/runtime-profile", null, token)

    fun setRuntimeProfile(
        baseUrl: String,
        token: String,
        instanceId: String,
        profile: String,
        restart: Boolean,
    ): ApiResult<JSONObject> = ApiClient.request(
        "PUT",
        baseUrl,
        "/api/mcc/instances/${enc(instanceId)}/runtime-profile",
        JSONObject().put("profile", profile).put("restart", restart),
        token,
    )

    /* ───────────────────────── 插件（per-bot 开关） ───────────────────────── */

    fun botPluginStatus(baseUrl: String, token: String, botId: String): ApiResult<JSONObject> =
        ApiClient.request("GET", baseUrl, "/api/plugins/status?bot_id=${enc(botId)}", null, token)

    fun setPluginForBot(
        baseUrl: String, token: String, name: String, botId: String, enabled: Boolean,
    ): ApiResult<Unit> = okUnit(
        ApiClient.request(
            "POST", baseUrl,
            "/api/plugins/${enc(name)}/${if (enabled) "enable" else "disable"}?bot_id=${enc(botId)}",
            null, token,
        )
    )

    /* ───────────────────────── 延迟探测 ───────────────────────── */

    /**
     * 与网页 `probeLatency()` 同口径：GET /api/ping 的往返毫秒数（无鉴权，失败返回 null）。
     * 不用 ApiClient.request 是为了抓准确的开始/结束时刻，且 /api/ping 返回非 JSON 也可接受。
     */
    fun pingMs(baseUrl: String): Long? {
        var conn: HttpURLConnection? = null
        return try {
            val t0 = System.nanoTime()
            conn = (URL(ApiClient.normalizeBaseUrl(baseUrl).trimEnd('/') + "/api/ping").openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 3000
                readTimeout = 3000
                useCaches = false
            }
            if (conn.responseCode !in 200..299) return null
            conn.inputStream.use { it.readBytes() }
            (System.nanoTime() - t0) / 1_000_000L
        } catch (_: Exception) {
            null
        } finally {
            conn?.disconnect()
        }
    }

    /* ───────────────────────── v0.4.0：Bot 状态总览（只读） ───────────────────────── */

    /**
     * 状态页：GET /api/mcc-bots/status/overview?engine=mcc|mineflayer
     * 响应 items 列表 + residences_total，解析为 BotStatusOverview。
     */
    fun statusOverview(baseUrl: String, token: String, engine: String): ApiResult<BotStatusOverview> = map(
        ApiClient.request("GET", baseUrl, "/api/mcc-bots/status/overview?engine=${enc(engine)}", null, token),
        ::parseBotStatusOverview,
    )
}
