package com.vmtools.app.ui

import androidx.compose.ui.graphics.Color
import com.vmtools.app.ui.theme.VmColors
import java.time.OffsetDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

fun formatInt(n: Long): String = String.format(Locale.US, "%,d", n)

fun formatPercent(v: Double): String = String.format(Locale.US, "%.1f%%", v)

fun formatRate(v: Double): String = String.format(Locale.US, "%.1f 块/s", v)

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
    "building" -> "建造中"
    "idle" -> "空闲"
    "paused" -> "已暂停"
    "sleeping" -> "睡觉中"
    "offline" -> "离线"
    else -> state.ifBlank { "未知" }
}
