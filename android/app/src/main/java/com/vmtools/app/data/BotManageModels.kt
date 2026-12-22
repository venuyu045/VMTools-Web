package com.vmtools.app.data

import org.json.JSONArray
import org.json.JSONObject

/**
 * v0.3.0 · Bot 管理全量移植：数据模型 + 解析（与网页 `frontend/src/api/mccInstance.ts` 同构）。
 *
 * 约定：全部 `parseXxx` 对缺字段 / null / 类型不符宽容（不抛异常）。
 */

/* ───────────────────────── 账号配置 / 账号模板 ───────────────────────── */

data class BotAccountConfig(
    val authType: String = "offline",
    val username: String = "",
    val passwordSet: Boolean = false,
    val authServerUrl: String = "",
    val authApiPath: String = "",
    val authlibInjectorPath: String = "",
    val mcServerHost: String = "",
    val mcServerPort: Int = 25565,
    val mcVersion: String = "",
    val mcpPort: Int = 0,
    val mcpAuthTokenEnv: String = "",
)

fun parseBotAccountConfig(o: JSONObject): BotAccountConfig = BotAccountConfig(
    authType = o.str("auth_type", "offline").ifBlank { "offline" },
    username = o.str("username"),
    passwordSet = o.bool("password_set"),
    authServerUrl = o.str("auth_server_url"),
    authApiPath = o.str("auth_api_path"),
    authlibInjectorPath = o.str("authlib_injector_path"),
    mcServerHost = o.str("mc_server_host"),
    mcServerPort = o.int("mc_server_port", 25565),
    mcVersion = o.str("mc_version"),
    mcpPort = o.int("mcp_port"),
    mcpAuthTokenEnv = o.str("mcp_auth_token_env"),
)

data class BotAccountConfigSave(
    val config: BotAccountConfig = BotAccountConfig(),
    val snapshotId: String = "",
    val diff: String = "",
    val restartRequired: Boolean = true,
)

fun parseBotAccountConfigSave(o: JSONObject): BotAccountConfigSave = BotAccountConfigSave(
    config = o.optJSONObject("config")?.let(::parseBotAccountConfig) ?: BotAccountConfig(),
    snapshotId = o.str("snapshot_id"),
    diff = o.str("diff"),
    restartRequired = o.bool("restart_required", true),
)

data class BotAccountProfile(
    val profileId: String = "",
    val name: String = "",
    val authType: String = "offline",
    val username: String = "",
    val passwordSet: Boolean = false,
    val authServerUrl: String = "",
    val authApiPath: String = "",
    val authlibInjectorPath: String = "",
    val mcServerHost: String = "",
    val mcServerPort: Int = 25565,
    val mcVersion: String = "",
    val lastLoginName: String = "",
)

fun parseBotAccountProfile(o: JSONObject): BotAccountProfile = BotAccountProfile(
    profileId = o.str("profile_id"),
    name = o.str("name"),
    authType = o.str("auth_type", "offline"),
    username = o.str("username"),
    passwordSet = o.bool("password_set"),
    authServerUrl = o.str("auth_server_url"),
    authApiPath = o.str("auth_api_path"),
    authlibInjectorPath = o.str("authlib_injector_path"),
    mcServerHost = o.str("mc_server_host"),
    mcServerPort = o.int("mc_server_port", 25565),
    mcVersion = o.str("mc_version"),
    lastLoginName = o.str("last_login_name"),
)

fun parseBotAccountProfileList(o: JSONObject): List<BotAccountProfile> =
    o.objListOrEmpty("items").map(::parseBotAccountProfile)

/* ───────────────────────── 文件管理 ───────────────────────── */

data class BotFileEntry(
    val name: String = "",
    val path: String = "",
    val type: String = "file",
    val size: Long = 0L,
    val updatedAt: Double = 0.0,
    val editable: Boolean = false,
    val downloadable: Boolean = true,
    val language: String = "",
)

fun parseBotFileEntry(o: JSONObject): BotFileEntry = BotFileEntry(
    name = o.str("name"),
    path = o.str("path"),
    type = o.str("type", "file"),
    size = o.lng("size"),
    updatedAt = o.num("updated_at"),
    editable = o.bool("editable"),
    downloadable = o.bool("downloadable", true),
    language = o.str("language"),
)

data class BotFileBreadcrumb(val name: String = "", val path: String = "")

data class BotFileList(
    val path: String = "",
    val breadcrumbs: List<BotFileBreadcrumb> = emptyList(),
    val items: List<BotFileEntry> = emptyList(),
)

fun parseBotFileList(o: JSONObject): BotFileList = BotFileList(
    path = o.str("path"),
    breadcrumbs = o.objListOrEmpty("breadcrumbs").map {
        BotFileBreadcrumb(it.str("name"), it.str("path"))
    },
    items = o.objListOrEmpty("items").map(::parseBotFileEntry),
)

data class BotFileContent(
    val path: String = "",
    val content: String = "",
    val encoding: String = "utf-8",
    val size: Long = 0L,
    val language: String = "",
    val masked: Boolean = false,
    val updatedAt: Double = 0.0,
)

fun parseBotFileContent(o: JSONObject): BotFileContent = BotFileContent(
    path = o.str("path"),
    content = o.str("content"),
    encoding = o.str("encoding", "utf-8"),
    size = o.lng("size"),
    language = o.str("language"),
    masked = o.bool("masked"),
    updatedAt = o.num("updated_at"),
)

data class BotFileSaveResult(
    val path: String = "",
    val size: Long? = null,
    val snapshotId: String? = null,
    val diff: String? = null,
    val maskedSecretsPreserved: Boolean = false,
)

fun parseBotFileSaveResult(o: JSONObject): BotFileSaveResult = BotFileSaveResult(
    path = o.str("path"),
    size = o.lngOrNull("size"),
    snapshotId = o.strOrNull("snapshot_id"),
    diff = o.strOrNull("diff"),
    maskedSecretsPreserved = o.bool("masked_secrets_preserved"),
)

data class BotFileDownload(
    val path: String = "",
    val name: String = "",
    val size: Long = 0L,
    val contentBase64: String = "",
    val language: String = "",
    val downloadName: String = "",
)

fun parseBotFileDownload(o: JSONObject): BotFileDownload = BotFileDownload(
    path = o.str("path"),
    name = o.str("name"),
    size = o.lng("size"),
    contentBase64 = o.str("content_base64"),
    language = o.str("language"),
    downloadName = o.str("download_name"),
)

/* ───────────────────────── 背包快照 / 容器 ───────────────────────── */

data class BotInventorySlot(
    val slot: Int = 0,
    val itemId: String = "",
    val displayName: String = "",
    val itemNameZh: String = "",
    val count: Int = 0,
    val maxStack: Int = 64,
    val durability: Int? = null,
    val maxDurability: Int? = null,
    val customName: String? = null,
    val lore: List<String> = emptyList(),
    val enchantments: List<String> = emptyList(),
)

fun parseBotInventorySlot(o: JSONObject): BotInventorySlot {
    val loreArr = o.optJSONArray("lore")
    val lore = ArrayList<String>()
    if (loreArr != null) for (i in 0 until loreArr.length()) {
        val v = loreArr.optString(i, "")
        if (v.isNotEmpty()) lore.add(v)
    }
    val ench = ArrayList<String>()
    val enchArr = o.optJSONArray("enchantments")
    if (enchArr != null) for (i in 0 until enchArr.length()) {
        val je = enchArr.optJSONObject(i)
        if (je != null) {
            val n = je.str("name").ifBlank { je.str("id") }
            val lv = je.int("lvl", je.int("level", 0))
            ench.add(if (n.isNotBlank()) "$n $lv" else je.toString())
        } else {
            val s = enchArr.optString(i, "")
            if (s.isNotBlank()) ench.add(s)
        }
    }
    return BotInventorySlot(
        slot = o.int("slot"),
        itemId = o.str("item_id").ifBlank { o.str("type") },
        displayName = o.str("display_name"),
        itemNameZh = o.str("item_name_zh"),
        count = o.int("count"),
        maxStack = o.int("max_stack", 64),
        durability = o.intOrNull("durability"),
        maxDurability = o.intOrNull("max_durability"),
        customName = o.strOrNull("custom_name"),
        lore = lore,
        enchantments = ench,
    )
}

data class BotInventorySnapshot(
    val botId: String = "",
    val inventoryId: Int = 0,
    val slots: List<BotInventorySlot> = emptyList(),
    val selectedHotbar: Int = 0,
    val emptySlots: Int = 0,
    val totalItems: Int = 0,
)

fun parseBotInventorySnapshot(o: JSONObject): BotInventorySnapshot = BotInventorySnapshot(
    botId = o.str("bot_id"),
    inventoryId = o.int("inventory_id"),
    slots = o.objListOrEmpty("slots").map(::parseBotInventorySlot),
    selectedHotbar = o.int("selected_hotbar"),
    emptySlots = o.int("empty_slots"),
    totalItems = o.int("total_items"),
)

data class BotContainerBlock(
    val x: Int = 0,
    val y: Int = 0,
    val z: Int = 0,
    val name: String = "",
    val type: String = "",
)

data class BotContainerSnapshot(
    val containerId: String = "",
    val blockName: String = "",
    val slotCount: Int = 0,
    val items: List<BotInventorySlot> = emptyList(),
)

/** 容器快照 items 的字段与背包槽位近似（slot/slot_index + item_id/name）。 */
fun parseBotContainerSnapshot(o: JSONObject): BotContainerSnapshot {
    val arr = o.optJSONArray("items")
    val out = ArrayList<BotInventorySlot>()
    if (arr != null) for (i in 0 until arr.length()) {
        val it = arr.optJSONObject(i) ?: continue
        val slot = if (it.has("slot")) it.int("slot") else it.int("slot_index")
        val name = it.str("item_id").ifBlank { it.str("name") }
        out.add(
            BotInventorySlot(
                slot = slot,
                itemId = name,
                displayName = it.str("display_name"),
                itemNameZh = it.str("item_name_zh").ifBlank { it.str("display_name_zh") },
                count = it.int("count"),
                customName = it.strOrNull("custom_name"),
                lore = emptyList(),
            )
        )
    }
    return BotContainerSnapshot(
        containerId = o.str("container_id"),
        blockName = o.str("block_name"),
        slotCount = o.int("slot_count"),
        items = out,
    )
}

/* ───────────────────────── 其它（小工具 / 状态） ───────────────────────── */

/** /api/mcc-bots/{bot_id}/state 的 result 子集（移动/视角基准）。 */
data class BotPlayerState(
    val yaw: Double = 0.0,
    val pitch: Double = 0.0,
    val x: Double? = null,
    val y: Double? = null,
    val z: Double? = null,
    val health: Double? = null,
    val food: Double? = null,
)

fun parseBotPlayerState(o: JSONObject): BotPlayerState {
    val root = o.optJSONObject("result") ?: o
    val loc = root.optJSONObject("location") ?: root.optJSONObject("position")
    return BotPlayerState(
        yaw = root.num("yaw"),
        pitch = root.num("pitch"),
        x = loc?.numOrNull("x"),
        y = loc?.numOrNull("y"),
        z = loc?.numOrNull("z"),
        health = root.numOrNull("health"),
        food = root.numOrNull("food"),
    )
}

/** JSONArray → List<JSONObject>（对 null 宽容）。 */
internal fun JSONObject.objListOrEmpty(key: String): List<JSONObject> {
    val arr: JSONArray = optJSONArray(key) ?: return emptyList()
    val out = ArrayList<JSONObject>(arr.length())
    for (i in 0 until arr.length()) {
        val o = arr.optJSONObject(i)
        if (o != null) out.add(o)
    }
    return out
}

/** JSONArray → List<String>（对 null 宽容）。 */
internal fun JSONObject.strList(key: String): List<String> {
    val arr: JSONArray = optJSONArray(key) ?: return emptyList()
    val out = ArrayList<String>(arr.length())
    for (i in 0 until arr.length()) out.add(arr.optString(i, ""))
    return out
}
