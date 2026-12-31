package com.vmtools.app.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.widget.Toast
import androidx.compose.ui.graphics.Color
import com.vmtools.app.ui.theme.VmColors
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

fun formatInt(n: Long): String = String.format(Locale.US, "%,d", n)

/** 亿/万级数字紧凑缩写（如 1.85亿 / 12.4万），用于统计卡片避免挤换行。 */
fun formatCompactCount(n: Long): String {
    val abs = if (n < 0) -n else n
    val sign = if (n < 0) "-" else ""
    return when {
        abs >= 100_000_000L -> String.format(Locale.US, "%s%.2f亿", sign, abs / 100_000_000.0)
        abs >= 100_000L -> String.format(Locale.US, "%s%.1f万", sign, abs / 10_000.0)
        else -> formatInt(n)
    }
}

fun formatPercent(v: Double): String = String.format(Locale.US, "%.1f%%", v)

// C1（v0.2.0）：后端 net_rate / rate 的单位是「块/分钟」，旧文案「块/s」是错的。
fun formatRate(v: Double): String = String.format(Locale.US, "%.1f 块/分钟", v)

fun formatEta(seconds: Long?): String {
    if (seconds == null || seconds <= 0) return "—"
    val h = seconds / 3600
    val m = (seconds % 3600) / 60
    return when {
        h > 0 -> "约 ${h} 小时 ${m} 分"
        m > 0 -> "约 ${m} 分钟"
        else -> "约 ${seconds} 秒"
    }
}

private val FMT_MONTH_DAY_HM: DateTimeFormatter = DateTimeFormatter.ofPattern("MM-dd HH:mm", Locale.US)
private val FMT_CLOCK_HMS: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm:ss", Locale.US)
private val OFFSET_NO_COLON_REGEX = Regex("([+-]\\d{2})(\\d{2})$")
private val HEX_COLOR_REGEX = Regex("^[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")

/**
 * 统一解析服务端 ISO 时间戳并转换为设备本地时区。
 * - 兼容带时区（Z / +00:00 / +0000 / +08:00）与 SQLite 常见的无时区 naive UTC 字符串；
 * - 兼容空格分隔（"yyyy-MM-dd HH:mm:ss"）。
 */
private fun parseServerTimeToLocal(iso: String?): ZonedDateTime? {
    if (iso.isNullOrBlank()) return null
    val normalized = iso.trim().replace(' ', 'T')
        .replace(OFFSET_NO_COLON_REGEX, "$1:$2")
    return try {
        OffsetDateTime.parse(normalized).atZoneSameInstant(ZoneId.systemDefault())
    } catch (_: Exception) {
        try {
            LocalDateTime.parse(normalized)
                .atOffset(ZoneOffset.UTC)
                .atZoneSameInstant(ZoneId.systemDefault())
        } catch (_: Exception) {
            null
        }
    }
}

fun formatTime(iso: String?): String {
    if (iso.isNullOrBlank()) return "—"
    return parseServerTimeToLocal(iso)
        ?.format(FMT_MONTH_DAY_HM)
        ?: iso.trim().take(16).replace("T", " ")
}

/** ISO 时间 → 人类友好的相对时间（如「刚刚」「5 分钟前」「3 小时前」，超过 2 天回退到 MM-dd HH:mm）。 */
fun formatRelativeTime(iso: String?): String {
    if (iso.isNullOrBlank()) return "—"
    val local = parseServerTimeToLocal(iso) ?: return formatTime(iso)
    val diffSec = ((System.currentTimeMillis() - local.toInstant().toEpochMilli()) / 1000L).coerceAtLeast(0L)
    return when {
        diffSec < 60L -> "刚刚"
        diffSec < 3600L -> "${diffSec / 60L} 分钟前"
        diffSec < 86400L -> "${diffSec / 3600L} 小时前"
        diffSec < 172800L -> "昨天"
        else -> local.format(FMT_MONTH_DAY_HM)
    }
}

/** 统一任务类型中文名。 */
fun taskTypeLabelZh(type: String): String = when (type.lowercase()) {
    "map_art" -> "地图画"
    "projection" -> "投影建造"
    "scan" -> "仓库扫描"
    "logistics" -> "物流任务"
    "auto_trade" -> "自动交易"
    "manual" -> "手动工作"
    else -> type.ifBlank { "任务" }
}

fun formatCoord(v: Double): String {
    if (!v.isFinite()) return "—"
    return if (v == Math.floor(v) && v >= Long.MIN_VALUE.toDouble() && v <= Long.MAX_VALUE.toDouble()) {
        v.toLong().toString()
    } else {
        String.format(Locale.US, "%.1f", v)
    }
}

fun formatDecimal(v: Double): String {
    if (!v.isFinite()) return "—"
    return if (v == Math.floor(v) && v >= Long.MIN_VALUE.toDouble() && v <= Long.MAX_VALUE.toDouble()) {
        v.toLong().toString()
    } else {
        String.format(Locale.US, "%.1f", v)
    }
}

/** 坐标区间统一格式化为「起始 ~ 结束」，避免负数拼出双减号（如 -9041--7990）。 */
fun formatRange(start: Int, end: Int): String = "$start ~ $end"

/** 扫描带区间格式化（同时避免双减号）。 */
fun formatBandRange(x0: Int, z0: Int, x1: Int, z1: Int): String =
    "X ${formatRange(x0, x1)} · Z ${formatRange(z0, z1)}"

/** 超长文本/文件名/UUID 首尾保留、中间省略（保留扩展名或末尾架构名）。 */
fun truncateMiddle(text: String, head: Int = 8, tail: Int = 8): String {
    val s = text.trim()
    if (s.length <= head + tail + 1) return s
    return "${s.take(head)}…${s.takeLast(tail)}"
}

/** 短 ID（用于头部副标题、任务卡片等，避免整段 UUID 换行）。 */
fun shortId(id: String): String {
    val s = id.trim()
    if (s.length <= 14) return s
    return truncateMiddle(s, head = 6, tail = 4)
}

/** 邮箱脱敏（如 3535917632@qq.com → 353***@qq.com）；非邮箱原样返回。 */
fun maskEmail(raw: String): String {
    val s = raw.trim()
    val at = s.indexOf('@')
    if (at <= 0 || at == s.lastIndex) return s
    val local = s.substring(0, at)
    val domain = s.substring(at)
    val prefix = when {
        local.length <= 2 -> local.take(1)
        local.length <= 4 -> local.take(2)
        else -> local.take(3)
    }
    return "$prefix***$domain"
}

fun isEmailLike(raw: String): Boolean {
    val s = raw.trim()
    val at = s.indexOf('@')
    return at > 0 && at < s.lastIndex && !s.contains(' ')
}

/** 复制文本到剪贴板并弹出轻提示。 */
fun copyToClipboard(context: Context, label: String, text: String, toastText: String = "已复制 $label") {
    if (text.isBlank()) return
    val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager ?: return
    cm.setPrimaryClip(ClipData.newPlainText(label, text))
    Toast.makeText(context, toastText, Toast.LENGTH_SHORT).show()
}

/** "#RRGGBB" / "#AARRGGBB" → Compose Color；非法颜色返回 null（调用方用兜底色）。 */
fun parseHexColor(hex: String): Color? {
    val s = hex.trim().removePrefix("#")
    if (!HEX_COLOR_REGEX.matches(s)) return null
    return try {
        when (s.length) {
            6 -> Color(0xFF000000L or s.toLong(16))
            8 -> Color(s.toLong(16))
            else -> null
        }
    } catch (_: Exception) {
        null
    }
}

data class StatusColors(val fg: Color, val bg: Color)

fun mapStatusLabel(status: String): String = when (status.lowercase()) {
    "running" -> "运行中"
    "scanning" -> "扫描中"
    "paused" -> "已暂停"
    "completed", "finished" -> "已完成"
    "stopped" -> "已停止"
    "cancelled", "canceled" -> "已取消"
    "failed", "error" -> "失败"
    "pending", "queued" -> "排队中"
    "draft" -> "草稿"
    "idle" -> "空闲"
    else -> status.ifBlank { "未知" }
}

fun mapStatusColors(status: String): StatusColors = when (status.lowercase()) {
    "running", "scanning", "completed", "finished" -> StatusColors(VmColors.Success, VmColors.SuccessBg)
    "paused", "pending", "queued" -> StatusColors(VmColors.Warning, VmColors.WarningBg)
    "failed", "error" -> StatusColors(VmColors.Danger, VmColors.DangerBg)
    else -> StatusColors(VmColors.Muted, VmColors.Elev)
}

fun botStateLabel(state: String): String = when (state.lowercase()) {
    "building", "placing" -> "建造中"
    "restocking" -> "补货中"
    "returning" -> "返回中"
    "moving" -> "移动中"
    "waiting" -> "等待中"
    "idle" -> "空闲"
    "paused" -> "已暂停"
    "completed" -> "已完成"
    "released" -> "已释放"
    "recovering" -> "恢复中"
    "reconnecting" -> "重连中"
    "sleeping" -> "睡觉中"
    "offline" -> "离线"
    "afk" -> "挂机中"
    "running" -> "运行中"
    "error", "failed", "crash", "crashed" -> "异常"
    "unknown" -> "未知"
    else -> state.ifBlank { "未知" }
}

/** 实例动作枚举中文映射。 */
fun botActionLabel(action: String): String = when (action.trim().lowercase()) {
    "" -> "—"
    "none" -> "无"
    else -> botStateLabel(action.trim())
}

/** 维度枚举中文映射。 */
fun dimensionLabel(raw: String): String = when (raw.trim().lowercase()) {
    "overworld", "minecraft:overworld" -> "主世界"
    "the_nether", "nether", "minecraft:the_nether" -> "下界"
    "the_end", "end", "minecraft:the_end" -> "末地"
    "unknown", "" -> "未知"
    else -> raw.substringAfter(':')
}

/** 程序模式枚举中文映射。 */
fun binaryModeLabel(raw: String): String = when (raw.trim().lowercase()) {
    "symlink" -> "符号链接"
    "copy" -> "复制程序"
    "external" -> "外部路径"
    "" -> "—"
    else -> raw
}

/** Bot 引擎名称映射。 */
fun botEngineLabel(raw: String): String = when (raw.trim().lowercase()) {
    "mineflayer", "mf" -> "Mineflayer"
    "mcc" -> "MCC"
    "rust_afk", "rust" -> "Rust 挂机"
    "" -> "未知引擎"
    else -> raw
}

/** 账号状态中文映射。 */
fun userStatusLabel(raw: String): String = when (raw.trim().lowercase()) {
    "approved", "active", "enabled", "normal" -> "正常"
    "inactive", "disabled" -> "已禁用"
    "banned" -> "已封禁"
    "pending" -> "待审核"
    "" -> "—"
    else -> raw
}

private val COMMON_ITEM_ZH = mapOf(
    "rotten_flesh" to "腐肉",
    "bone" to "骨头",
    "string" to "线",
    "gunpowder" to "火药",
    "arrow" to "箭",
    "ender_pearl" to "末影珍珠",
    "cobblestone" to "圆石",
    "stone" to "石头",
    "dirt" to "泥土",
    "grass_block" to "草方块",
    "sand" to "沙子",
    "gravel" to "沙砾",
    "obsidian" to "黑曜石",
    "netherrack" to "下界岩",
    "bread" to "面包",
    "cooked_porkchop" to "熟猪排",
    "porkchop" to "生猪排",
    "cooked_beef" to "熟牛排",
    "beef" to "生牛肉",
    "cooked_chicken" to "熟鸡肉",
    "golden_apple" to "金苹果",
    "golden_carrot" to "金胡萝卜",
    "lapis_lazuli" to "青金石",
    "emerald" to "绿宝石",
    "diamond" to "钻石",
    "iron_ingot" to "铁锭",
    "gold_ingot" to "金锭",
    "redstone" to "红石粉",
    "torch" to "火把",
    "crafting_table" to "工作台",
    "chest" to "箱子",
    "shulker_box" to "潜影盒",
    "diamond_pickaxe" to "钻石镐",
    "netherite_pickaxe" to "下界合金镐",
    "iron_pickaxe" to "铁镐",
    "shears" to "剪刀",
    "shield" to "盾牌",
    "elytra" to "鞘翅",
    "firework_rocket" to "烟花火箭",
    "water_bucket" to "水桶",
    "glass" to "玻璃",
    "oak_planks" to "橡木木板",
    "oak_log" to "橡木原木",
)

private val COLOR_PREFIX_ZH = mapOf(
    "white" to "白色",
    "orange" to "橙色",
    "magenta" to "品红色",
    "light_blue" to "淡蓝色",
    "yellow" to "黄色",
    "lime" to "黄绿色",
    "pink" to "粉红色",
    "gray" to "灰色",
    "light_gray" to "淡灰色",
    "cyan" to "青色",
    "purple" to "紫色",
    "blue" to "蓝色",
    "brown" to "棕色",
    "green" to "绿色",
    "red" to "红色",
    "black" to "黑色",
)

/** 物品 ID → 可读中文名（优先常见词典，其次常见颜色+材质组合，最后去掉命名空间和下划线）。 */
fun itemNameZhFallback(raw: String): String {
    val clean = raw.trim().substringAfter(':').substringBefore('[')
    if (clean.isBlank()) return "未知物品"
    val lower = clean.lowercase()
    COMMON_ITEM_ZH[lower]?.let { return it }

    for ((en, zh) in COLOR_PREFIX_ZH) {
        if (lower.startsWith("${en}_")) {
            val rest = lower.removePrefix("${en}_")
            val mat = when (rest) {
                "concrete" -> "混凝土"
                "concrete_powder" -> "混凝土粉末"
                "wool" -> "羊毛"
                "terracotta" -> "陶瓦"
                "glazed_terracotta" -> "带釉陶瓦"
                "carpet" -> "地毯"
                "stained_glass" -> "染色玻璃"
                "stained_glass_pane" -> "染色玻璃板"
                "shulker_box" -> "潜影盒"
                "bed" -> "床"
                "dye" -> "染料"
                else -> null
            }
            if (mat != null) return "$zh$mat"
        }
    }
    return clean.replace('_', ' ')
}

/**
 * 综合判断是否允许在线编辑文件：
 * - 后端返回不可编辑或文件 > 512 KB（后端 read_file 上限）一律禁编辑；
 * - 拦截常见二进制/可执行文件与 linux-x64 等架构产物；
 * - 放行 Dockerfile / Makefile / .env / .gitignore 等常见无后缀纯文本配置。
 */
const val MAX_EDITABLE_FILE_BYTES = 512L * 1024L

private val EDITABLE_EXACT_NAMES = setOf(
    "dockerfile", "makefile", "readme", "license", "notice", "changelog",
    ".env", ".gitignore", ".gitattributes", ".editorconfig", "procfile",
)

private val NON_EDITABLE_EXTS = setOf(
    "exe", "dll", "so", "dylib", "bin", "elf", "o", "a", "class", "jar", "war",
    "zip", "gz", "tgz", "tar", "bz2", "xz", "7z", "rar",
    "png", "jpg", "jpeg", "gif", "webp", "bmp", "ico", "mp3", "ogg", "wav", "mp4",
    "pdf", "db", "sqlite", "sqlite3", "mca", "mcr", "nbt", "dat", "litematic", "schem",
)

private val BINARY_NAME_HINTS = listOf(
    "linux-x64", "linux-arm", "win-x64", "macos-", "osx-", "minecraftclient", "mineflayer-bin",
)

fun isEditableBotFile(name: String, size: Long, backendEditable: Boolean): Boolean {
    if (!backendEditable) return false
    if (size > MAX_EDITABLE_FILE_BYTES) return false
    val base = name.trim().substringAfterLast('/').lowercase()
    if (base.isEmpty()) return false
    if (base in EDITABLE_EXACT_NAMES || base.startsWith(".env.")) return true
    if (BINARY_NAME_HINTS.any { base.contains(it) }) return false
    val dot = base.lastIndexOf('.')
    if (dot <= 0) {
        // 无扩展名（如可执行文件）：不在白名单内默认禁止在线编辑，避免乱码误写破坏文件。
        return false
    }
    val ext = base.substring(dot + 1)
    return ext !in NON_EDITABLE_EXTS
}

/** 地图画异常一句话摘要（完整诊断码留给折叠面板查看）。 */
fun mapDiagnosticSummary(
    errorMessage: String,
    pauseReason: String?,
    placed: Long,
    total: Long,
): String {
    val missing = (total - placed).coerceAtLeast(0L)
    val raw = listOf(errorMessage, pauseReason.orEmpty()).joinToString(" ").lowercase()
    return when {
        missing > 0 && (raw.contains("strip") || raw.contains("verify") || raw.contains("校验") || raw.contains("未完成")) ->
            "已放 ${formatInt(placed)} / ${formatInt(total)}，尚缺 ${formatInt(missing)} 块，校验未判完成"
        raw.contains("restock") || raw.contains("补货") || raw.contains("缺料") ->
            "补货受阻已暂停（尚缺 ${formatInt(missing)} 块），请检查材料箱或背包空间"
        raw.contains("env_guard") || raw.contains("维度") || raw.contains("位置守卫") ->
            "环境/维度守卫触发暂停，请确认 Bot 位置后重试"
        raw.contains("disconnect") || raw.contains("断线") || raw.contains("offline") ->
            "Bot 断线导致任务中断（已放 ${formatInt(placed)} / ${formatInt(total)}）"
        missing > 0 && errorMessage.isNotBlank() ->
            "任务异常中断：已放 ${formatInt(placed)} / ${formatInt(total)}，尚缺 ${formatInt(missing)} 块"
        errorMessage.isNotBlank() ->
            errorMessage.lineSequence().firstOrNull()?.take(48).orEmpty().ifBlank { "任务异常" }
        !pauseReason.isNullOrBlank() ->
            "已暂停：$pauseReason"
        else -> ""
    }
}

/** 已耗时（秒，Double）→ 中文短文本；0 / 空 → 「—」。 */
fun formatElapsed(seconds: Double?): String {
    if (seconds == null || seconds <= 0) return "—"
    val s = seconds.toLong()
    val h = s / 3600
    val m = (s % 3600) / 60
    val sec = s % 60
    return when {
        h > 0 -> "${h} 小时 ${m} 分"
        m > 0 -> "${m} 分 ${sec} 秒"
        else -> "${sec} 秒"
    }
}

/** 缓存时间（毫秒时间戳）→ 「MM-dd HH:mm」。 */
fun formatCacheTime(ms: Long): String {
    if (ms <= 0) return "—"
    return try {
        java.time.Instant.ofEpochMilli(ms).atZone(java.time.ZoneId.systemDefault())
            .format(FMT_MONTH_DAY_HM)
    } catch (_: Exception) {
        "—"
    }
}

/** 日志时间戳 → 本地时区「HH:mm:ss」（兼容带时区与 naive UTC，解析失败退回原字符串截取）。 */
fun formatClockTime(iso: String?): String {
    if (iso.isNullOrBlank()) return "—"
    val trimmed = iso.trim()
    return parseServerTimeToLocal(trimmed)
        ?.format(FMT_CLOCK_HMS)
        ?: trimmed.substringAfter('T', trimmed).let { it.substringAfter(' ', it) }.take(8)
}

/** 建造模式中文名（与网页 buildModeLabel 同口径）。 */
fun buildModeLabel(mode: String): String = when (mode.lowercase()) {
    "printer" -> "打印机"
    "strip" -> "分区独立"
    "column" -> "多Bot协作（列式）"
    else -> mode.ifBlank { "—" }
}

/** 任务朝向（0/1/2/3 四向，与网页 rotationLabel 同口径）。 */
fun rotationLabel(rotation: Int): String = when (((rotation % 4) + 4) % 4) {
    0 -> "0°（北）"
    1 -> "90°（东）"
    2 -> "180°（南）"
    3 -> "270°（西）"
    else -> "${rotation}°"
}
