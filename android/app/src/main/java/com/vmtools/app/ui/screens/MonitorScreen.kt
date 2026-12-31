package com.vmtools.app.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.MonitorAlertEvent
import com.vmtools.app.data.MonitorAlertRule
import com.vmtools.app.data.MonitorApi
import com.vmtools.app.data.MonitorMetric
import com.vmtools.app.data.MonitorProcess
import com.vmtools.app.data.MonitorSnapshot
import com.vmtools.app.data.Session
import com.vmtools.app.ui.EmptyView
import com.vmtools.app.ui.ErrorView
import com.vmtools.app.ui.LoadingView
import com.vmtools.app.ui.NoticeTone
import com.vmtools.app.ui.PageHeader
import com.vmtools.app.ui.RoundIconButton
import com.vmtools.app.ui.SectionTitle
import com.vmtools.app.ui.SmallTag
import com.vmtools.app.ui.StatusChip
import com.vmtools.app.ui.UiState
import com.vmtools.app.ui.VmCard
import com.vmtools.app.ui.VmNoticeBanner
import com.vmtools.app.ui.VmProgressBar
import com.vmtools.app.ui.VmSwitchRow
import com.vmtools.app.ui.formatInt
import com.vmtools.app.ui.formatPercent
import com.vmtools.app.ui.rememberAppForeground
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * v0.9.0 · 系统监控（服务器性能占用）页面。
 *
 * 数据源全是后端现有 `/api/monitor/…`（见 MonitorApi.kt）：
 *  - metrics        → CPU / 内存 / 磁盘 / 网络 卡片 + 趋势统计
 *  - processes      → 进程资源列表
 *  - alerts         → 告警规则
 *  - alerts/events  → 告警事件时间线
 *  - bots/summary   → Bot 在线统计
 *
 * 交互：右上角手动刷新；「自动轮询（3 秒）」开关；`rememberAppForeground()` 在 App
 * 退后台时自动暂停轮询（回到前台恢复）。
 */
@Composable
fun MonitorScreen(
    session: Session,
    onBack: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var state by remember { mutableStateOf<UiState<MonitorSnapshot>>(UiState.Loading) }
    var reload by remember { mutableStateOf(0) }
    var autoPoll by remember { mutableStateOf(true) }
    var lastUpdatedMs by remember { mutableStateOf(0L) }
    val foreground = rememberAppForeground()

    // 首次进入 / 手动刷新 / 错误重试
    LaunchedEffect(reload) {
        if (state !is UiState.Success) state = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { MonitorApi.snapshot(session.baseUrl, session.token) }) {
            is ApiResult.Ok -> {
                state = UiState.Success(r.data)
                lastUpdatedMs = System.currentTimeMillis()
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (state !is UiState.Success) state = UiState.Error(r.message)
            }
        }
    }

    // 自动轮询：3 秒一次；自动轮询开关关闭或 App 退到后台即暂停（回前台自动恢复）
    LaunchedEffect(autoPoll, foreground, session.baseUrl, session.token) {
        if (!autoPoll || !foreground) return@LaunchedEffect
        while (true) {
            delay(3000L)
            val r = withContext(Dispatchers.IO) { MonitorApi.snapshot(session.baseUrl, session.token) }
            when (r) {
                is ApiResult.Ok -> {
                    state = UiState.Success(r.data)
                    lastUpdatedMs = System.currentTimeMillis()
                }
                is ApiResult.Err -> {
                    if (r.code == 401) {
                        onUnauthorized("登录已过期，请重新登录")
                        break
                    }
                }
            }
        }
    }

    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp)
            .padding(top = 10.dp, bottom = 28.dp),
    ) {
        PageHeader(
            title = "系统监控",
            subtitle = "服务器性能占用 · 进程资源 · 告警规则与事件",
            onBack = onBack,
            trailing = {
                RoundIconButton(R.drawable.ic_refresh, "刷新", onClick = { reload += 1 }, size = 34.dp)
            },
        )

        VmCard(padding = 12.dp) {
            VmSwitchRow(
                title = "自动轮询（3 秒）",
                checked = autoPoll,
                onCheckedChange = { autoPoll = it },
                subtitle = if (foreground) "仅前台生效；退到后台会自动暂停" else "App 在后台：轮询已暂停",
            )
            if (!foreground) {
                Spacer(Modifier.height(6.dp))
                VmNoticeBanner("App 已退到后台：自动轮询已暂停，回到前台自动恢复", NoticeTone.Info)
            }
            Spacer(Modifier.height(4.dp))
            Text(
                "上次刷新：${if (lastUpdatedMs > 0) monitorTime(lastUpdatedMs / 1000.0) else "—"}",
                fontSize = 11.sp,
                color = VmColors.Muted,
            )
        }

        Spacer(Modifier.height(6.dp))
        when (val s = state) {
            is UiState.Loading -> LoadingView(text = "正在读取服务器监控…")
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
            is UiState.Success -> MonitorContent(s.data)
        }
    }
}

@Composable
private fun MonitorContent(data: MonitorSnapshot) {
    val latest = data.metrics.lastOrNull()

    SectionTitle("服务器资源（最新）")
    if (latest == null) {
        VmCard { EmptyView("暂无监控指标", hint = "后端 MonitorCollector 可能尚未采集到数据") }
    } else {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            MonitorPercentTile(
                title = "CPU",
                percent = latest.cpuPercent,
                detail = "使用率",
                modifier = Modifier.weight(1f),
            )
            MonitorPercentTile(
                title = "内存",
                percent = latest.memoryPercent,
                detail = "${monitorBytes(latest.memoryUsed)} / ${monitorBytes(latest.memoryTotal)}",
                modifier = Modifier.weight(1f),
            )
        }
        Spacer(Modifier.height(8.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            MonitorPercentTile(
                title = "磁盘",
                percent = latest.diskPercent,
                detail = "${monitorBytes(latest.diskUsed)} / ${monitorBytes(latest.diskTotal)}",
                modifier = Modifier.weight(1f),
            )
            VmCard(modifier = Modifier.weight(1f), padding = 10.dp, corner = 16.dp) {
                Text("网络", fontSize = 12.sp, color = VmColors.Muted)
                Spacer(Modifier.height(2.dp))
                Text(
                    "↑ ${monitorByteRate(latest.netSentRate)}",
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Bold,
                    color = VmColors.Ink,
                )
                Text(
                    "↓ ${monitorByteRate(latest.netRecvRate)}",
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Bold,
                    color = VmColors.Ink,
                )
                Spacer(Modifier.height(2.dp))
                Text(
                    "累计 ↑${monitorBytes(latest.netBytesSent)} ↓${monitorBytes(latest.netBytesRecv)}",
                    fontSize = 10.sp,
                    color = VmColors.Muted,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
        Spacer(Modifier.height(4.dp))
        val cpuMax = data.metrics.maxOfOrNull { it.cpuPercent } ?: 0.0
        val memMax = data.metrics.maxOfOrNull { it.memoryPercent } ?: 0.0
        val diskMax = data.metrics.maxOfOrNull { it.diskPercent } ?: 0.0
        Text(
            "最近 ${data.metrics.size} 个采样：CPU 峰值 ${formatPercent(cpuMax)} · 内存峰值 ${formatPercent(memMax)} · 磁盘峰值 ${formatPercent(diskMax)}",
            fontSize = 11.sp,
            color = VmColors.Muted,
        )
    }

    Spacer(Modifier.height(2.dp))
    Text(
        "Bot 在线：${data.botsSummary.online} / ${data.botsSummary.total}（离线 ${data.botsSummary.offline}）",
        fontSize = 12.sp,
        color = VmColors.Sec,
    )

    SectionTitle("进程资源列表（${data.processes.size}）")
    MonitorProcessList(data.processes)

    SectionTitle("告警规则（${data.alerts.size}）")
    MonitorAlertRules(data.alerts)

    SectionTitle("告警事件（${data.alertEvents.size}）")
    MonitorAlertEvents(data.alertEvents)
}

@Composable
private fun MonitorPercentTile(
    title: String,
    percent: Double,
    detail: String,
    modifier: Modifier = Modifier,
) {
    val safe = if (percent.isFinite()) percent else 0.0
    val color = when {
        safe >= 90.0 -> VmColors.Danger
        safe >= 70.0 -> VmColors.Warning
        else -> VmColors.Accent
    }
    VmCard(modifier = modifier, padding = 10.dp, corner = 16.dp) {
        Text(title, fontSize = 12.sp, color = VmColors.Muted)
        Spacer(Modifier.height(2.dp))
        Text(
            formatPercent(safe),
            fontSize = 22.sp,
            fontWeight = FontWeight.Bold,
            color = VmColors.Ink,
            maxLines = 1,
        )
        Spacer(Modifier.height(3.dp))
        VmProgressBar(progress = (safe / 100.0).toFloat().coerceIn(0f, 1f), height = 5.dp, color = color)
        Spacer(Modifier.height(3.dp))
        Text(detail, fontSize = 10.sp, color = VmColors.Muted, maxLines = 2, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun MonitorProcessList(processes: List<MonitorProcess>) {
    if (processes.isEmpty()) {
        VmCard { EmptyView("暂无进程资源快照", hint = "后端 MonitorCollector 每 10 秒采集一次") }
        return
    }
    VmCard(padding = 12.dp) {
        val shown = processes.take(15)
        shown.forEachIndexed { index, p ->
            if (index > 0) Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f).padding(end = 8.dp)) {
                    Text(
                        p.instanceName ?: p.name.ifBlank { "pid ${p.pid}" },
                        fontSize = 13.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = VmColors.Ink,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        "${p.role.ifBlank { "process" }} · pid ${p.pid}" +
                            (p.instanceId?.let { " · ${it.take(8)}" } ?: ""),
                        fontSize = 11.sp,
                        color = VmColors.Muted,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    if (p.cmdline.isNotBlank()) {
                        Text(
                            p.cmdline,
                            fontSize = 10.sp,
                            fontFamily = FontFamily.Monospace,
                            color = VmColors.Muted,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
                Column(horizontalAlignment = Alignment.End) {
                    Text("CPU ${formatPercent(p.cpuPercent)}", fontSize = 11.sp, color = VmColors.Sec)
                    Text("${String.format(Locale.US, "%.1f", p.memMb)} MB", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                }
            }
        }
        if (processes.size > shown.size) {
            Spacer(Modifier.height(4.dp))
            Text("共 ${processes.size} 个进程，仅显示前 ${shown.size} 个", fontSize = 11.sp, color = VmColors.Muted)
        }
    }
}

@Composable
private fun MonitorAlertRules(rules: List<MonitorAlertRule>) {
    if (rules.isEmpty()) {
        VmCard { EmptyView("暂无告警规则", hint = "后端未配置 AlertEngine 规则或读取失败") }
        return
    }
    VmCard(padding = 12.dp) {
        rules.forEachIndexed { index, r ->
            if (index > 0) Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f).padding(end = 8.dp)) {
                    Text(
                        r.name.ifBlank { r.metricName.ifBlank { "未命名规则" } },
                        fontSize = 13.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = VmColors.Ink,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        "${r.metricName} ${r.operator} ${String.format(Locale.US, "%.1f", r.threshold)}%",
                        fontSize = 12.sp,
                        color = VmColors.Sec,
                    )
                    Text(
                        "持续 ${String.format(Locale.US, "%.0f", r.sustainSeconds)}s · 解除 " +
                            (r.clearThreshold?.let { String.format(Locale.US, "%.1f%%", it) } ?: "阈值") +
                            " · 冷却 ${r.cooldownSeconds}s",
                        fontSize = 10.sp,
                        color = VmColors.Muted,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                Column(horizontalAlignment = Alignment.End) {
                    StatusChip(
                        monitorSeverityLabel(r.severity),
                        monitorSeverityColor(r.severity),
                        monitorSeverityBg(r.severity),
                    )
                    Spacer(Modifier.height(4.dp))
                    SmallTag(if (r.enabled) "启用" else "停用", fg = if (r.enabled) VmColors.Success else VmColors.Muted)
                }
            }
        }
    }
}

@Composable
private fun MonitorAlertEvents(events: List<MonitorAlertEvent>) {
    if (events.isEmpty()) {
        VmCard { EmptyView("暂无告警事件", hint = "指标越限并满足持续时长后会出现告警记录") }
        return
    }
    VmCard(padding = 12.dp) {
        events.sortedByDescending { it.timestamp }.take(20).forEachIndexed { index, e ->
            if (index > 0) Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f).padding(end = 8.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            e.name.ifBlank { e.metricName.ifBlank { "告警" } },
                            fontSize = 13.sp,
                            fontWeight = FontWeight.SemiBold,
                            color = VmColors.Ink,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f, fill = false),
                        )
                        Spacer(Modifier.width(6.dp))
                        StatusChip(
                            monitorSeverityLabel(e.severity),
                            monitorSeverityColor(e.severity),
                            monitorSeverityBg(e.severity),
                            showDot = false,
                        )
                    }
                    Text(
                        e.message.ifBlank { "${e.metricName} ${e.operator} ${e.threshold} = ${e.value}" },
                        fontSize = 11.sp,
                        color = VmColors.Sec,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        monitorTime(e.timestamp) + " · ${e.metricName} = ${String.format(Locale.US, "%.2f", e.value)}",
                        fontSize = 10.sp,
                        color = VmColors.Muted,
                    )
                }
            }
        }
        if (events.size > 20) {
            Spacer(Modifier.height(4.dp))
            Text("共 ${events.size} 条，仅显示最近 20 条", fontSize = 11.sp, color = VmColors.Muted)
        }
    }
}

private fun monitorSeverityLabel(raw: String): String = when (raw.trim().lowercase()) {
    "critical" -> "严重"
    "warning" -> "预警"
    "info" -> "提示"
    else -> raw.ifBlank { "未知" }
}

private fun monitorSeverityColor(raw: String): androidx.compose.ui.graphics.Color = when (raw.trim().lowercase()) {
    "critical" -> VmColors.Danger
    "warning" -> VmColors.Warning
    else -> VmColors.Info
}

private fun monitorSeverityBg(raw: String): androidx.compose.ui.graphics.Color = when (raw.trim().lowercase()) {
    "critical" -> VmColors.DangerBg
    "warning" -> VmColors.WarningBg
    else -> VmColors.InfoBg
}

private fun monitorBytes(bytes: Long): String {
    if (bytes < 0) return "—"
    return when {
        bytes >= 1L shl 40 -> String.format(Locale.US, "%.1f TB", bytes / (1024.0 * 1024.0 * 1024.0 * 1024.0))
        bytes >= 1L shl 30 -> String.format(Locale.US, "%.1f GB", bytes / (1024.0 * 1024.0 * 1024.0))
        bytes >= 1L shl 20 -> String.format(Locale.US, "%.1f MB", bytes / (1024.0 * 1024.0))
        bytes >= 1024L -> String.format(Locale.US, "%.1f KB", bytes / 1024.0)
        else -> "$bytes B"
    }
}

private fun monitorByteRate(bytesPerSec: Double): String {
    if (!bytesPerSec.isFinite() || bytesPerSec <= 0.0) return "0 B/s"
    return when {
        bytesPerSec >= 1024.0 * 1024.0 -> String.format(Locale.US, "%.1f MB/s", bytesPerSec / (1024.0 * 1024.0))
        bytesPerSec >= 1024.0 -> String.format(Locale.US, "%.1f KB/s", bytesPerSec / 1024.0)
        else -> String.format(Locale.US, "%.0f B/s", bytesPerSec)
    }
}

private fun monitorTime(epochSeconds: Double): String {
    if (!epochSeconds.isFinite() || epochSeconds <= 0.0) return "—"
    return try {
        SimpleDateFormat("MM-dd HH:mm:ss", Locale.getDefault()).format(Date((epochSeconds * 1000.0).toLong()))
    } catch (_: Exception) {
        "—"
    }
}
