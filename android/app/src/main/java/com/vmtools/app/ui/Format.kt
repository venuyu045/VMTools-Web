package com.vmtools.app.ui

import androidx.compose.ui.graphics.Color
import com.vmtools.app.ui.theme.VmColors
import java.time.OffsetDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

fun formatInt(n: Long): String = String.format(Locale.US, "%,d", n)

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

fun formatTime(iso: String?): String {
    if (iso.isNullOrBlank()) return "—"
    return try {
        OffsetDateTime.parse(iso).format(DateTimeFormatter.ofPattern("MM-dd HH:mm"))
    } catch (_: Exception) {
        iso.take(16).replace("T", " ")
    }
}

fun formatCoord(v: Double): String =
    if (v == Math.floor(v)) v.toInt().toString() else String.format(Locale.US, "%.1f", v)

fun formatDecimal(v: Double): String =
    if (v == Math.floor(v)) v.toInt().toString() else String.format(Locale.US, "%.1f", v)

/** "#RRGGBB" / "#AARRGGBB" → Compose Color；非法颜色返回 null（调用方用兜底色）。 */
fun parseHexColor(hex: String): Color? {
    val s = hex.trim().removePrefix("#")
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
    "paused" -> "已暂停"
    "completed" -> "已完成"
    "cancelled", "canceled" -> "已停止"
    "failed" -> "失败"
    "pending" -> "排队中"
    "draft" -> "草稿"
    else -> status.ifBlank { "未知" }
}

fun mapStatusColors(status: String): StatusColors = when (status.lowercase()) {
    "running", "completed" -> StatusColors(VmColors.Success, VmColors.SuccessBg)
    "paused", "pending" -> StatusColors(VmColors.Warning, VmColors.WarningBg)
    "failed" -> StatusColors(VmColors.Danger, VmColors.DangerBg)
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
    "error", "failed" -> "异常"
    else -> state.ifBlank { "未知" }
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
            .format(DateTimeFormatter.ofPattern("MM-dd HH:mm"))
    } catch (_: Exception) {
        "—"
    }
}

/** 日志时间戳 → 「HH:mm:ss」（解析失败退回原字符串截取）。 */
fun formatClockTime(iso: String?): String {
    if (iso.isNullOrBlank()) return "—"
    return try {
        OffsetDateTime.parse(iso).format(DateTimeFormatter.ofPattern("HH:mm:ss"))
    } catch (_: Exception) {
        iso.substringAfter("T", iso).take(8)
    }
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
