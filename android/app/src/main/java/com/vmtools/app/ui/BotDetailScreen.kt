package com.vmtools.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.Session
import com.vmtools.app.data.TerminalHistoryResponse
import com.vmtools.app.data.TerminalLogLine
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Bot 详情页（v0.2.0 B2，新增）：
 * - 完整信息：slug / engine / 服务器 / 版本 / 账号 / auto_reconnect / 快照时间 / 动作状态 / 维度 / 区域 / PID
 * - 动作：启动 / 停止 / 重启 / 删除（AlertDialog 确认）/ 自动重连开关
 * - 终端历史（最近 100 行，只读）、背包快照、任务跳转
 * - 整页 LazyColumn（B4 性能）
 */
@Composable
fun BotDetailScreen(
    session: Session,
    subTab: Int,
    instanceId: String,
    onBack: () -> Unit,
    onOpenTask: (String) -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var state by remember(instanceId) { mutableStateOf<UiState<MfBotItem>>(UiState.Loading) }
    var historyState by remember(instanceId) { mutableStateOf<UiState<TerminalHistoryResponse>>(UiState.Loading) }
    var reload by remember(instanceId) { mutableStateOf(0) }
    var busy by remember { mutableStateOf(false) }
    var actionMsg by remember { mutableStateOf<String?>(null) }
    var actionErr by remember { mutableStateOf<String?>(null) }
    var refreshErr by remember { mutableStateOf<String?>(null) }
    var confirmDelete by remember { mutableStateOf(false) }
    var autoOverride by remember(instanceId) { mutableStateOf<Boolean?>(null) }
    val scope = rememberCoroutineScope()

    LaunchedEffect(instanceId, reload) {
        if (state !is UiState.Success) state = UiState.Loading
        val r = withContext(Dispatchers.IO) {
            if (subTab == 0) ApiClient.mfBotDetail(session.baseUrl, session.token, instanceId)
            else ApiClient.mccInstanceDetail(session.baseUrl, session.token, instanceId)
        }
        when (r) {
            is ApiResult.Ok -> { state = UiState.Success(r.data); refreshErr = null }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (state is UiState.Success) refreshErr = r.message
                else state = UiState.Error(r.message)
            }
        }
    }

    LaunchedEffect(instanceId, reload) {
        if (historyState !is UiState.Success) historyState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) {
            ApiClient.terminalHistory(session.baseUrl, session.token, instanceId, tail = 100)
        }) {
            is ApiResult.Ok -> historyState = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (historyState !is UiState.Success) historyState = UiState.Error(r.message)
            }
        }
    }

    val doAction: (String) -> Unit = { action ->
        if (!busy) {
            busy = true
            actionMsg = null
            actionErr = null
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.mfBotAction(session.baseUrl, session.token, instanceId, action)
                }
                busy = false
                when (r) {
                    is ApiResult.Ok -> {
                        actionMsg = r.data.message.ifBlank {
                            when (action) {
                                "start" -> "已发送启动指令"
                                "stop" -> "已发送停止指令"
                                "restart" -> "已发送重启指令"
                                else -> "操作成功"
                            }
                        }
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else actionErr = r.message
                    }
                }
            }
        }
    }

    val doDelete: () -> Unit = {
        if (!busy) {
            busy = true
            actionMsg = null
            actionErr = null
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.deleteInstance(session.baseUrl, session.token, instanceId)
                }
                busy = false
                when (r) {
                    is ApiResult.Ok -> onBack()
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else actionErr = r.message
                    }
                }
            }
        }
    }

    val doToggleAutoReconnect: (Boolean) -> Unit = { enabled ->
        if (!busy) {
            busy = true
            actionMsg = null
            actionErr = null
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.updateInstanceAutoReconnect(session.baseUrl, session.token, instanceId, enabled)
                }
                busy = false
                when (r) {
                    is ApiResult.Ok -> {
                        autoOverride = enabled
                        actionMsg = if (enabled) "自动重连已开启" else "自动重连已关闭"
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else actionErr = r.message
                    }
                }
            }
        }
    }

    if (confirmDelete) {
        AlertDialog(
            onDismissRequest = { confirmDelete = false },
            title = { Text("确认删除该实例？") },
            text = { Text("删除后不可恢复（后端只做软删除）。运行中的实例需要先停止。") },
            confirmButton = {
                TextButton(onClick = { confirmDelete = false; doDelete() }) { Text("确认删除", color = VmColors.Danger) }
            },
            dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("取消") } },
        )
    }

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 10.dp, bottom = 28.dp),
    ) {
        item {
            PageHeader(
                title = "Bot 详情",
                subtitle = if (subTab == 0) "MF Bot · $instanceId" else "MCC 实例 · $instanceId",
                onBack = onBack,
                trailing = { RoundIconButton(R.drawable.ic_refresh, "刷新", onClick = { reload += 1 }) },
            )
        }
        if (!refreshErr.isNullOrBlank()) {
            item {
                Box(Modifier.fillMaxWidth().padding(vertical = 4.dp).clip(RoundedCornerShape(12.dp))
                    .background(VmColors.DangerBg).padding(10.dp)) {
                    Text("刷新失败：$refreshErr（已显示旧数据）", fontSize = 12.sp, color = VmColors.Danger)
                }
            }
        }
        when (val s = state) {
            is UiState.Loading -> item { LoadingView() }
            is UiState.Error -> item { ErrorView(s.message, onRetry = { reload += 1 }) }
            is UiState.Success -> {
                val item = s.data
                item { DetailProfileCard(session, subTab, instanceId, item) }

                item {
                    VmCard(padding = 12.dp, modifier = Modifier.padding(top = 8.dp)) {
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            PillButton("启动", onClick = { doAction("start") }, modifier = Modifier.weight(1f),
                                enabled = !busy, fontSize = 13)
                            PillButton("停止", onClick = { doAction("stop") }, modifier = Modifier.weight(1f),
                                bg = VmColors.Warning, fg = VmColors.White, enabled = !busy, fontSize = 13)
                            PillButton("重启", onClick = { doAction("restart") }, modifier = Modifier.weight(1f),
                                enabled = !busy, fontSize = 13)
                        }
                        Spacer(Modifier.height(6.dp))
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text("自动重连", fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                                Text("实例掉线后自动重新启动", fontSize = 11.sp, color = VmColors.Muted)
                            }
                            Switch(
                                checked = autoOverride ?: item.autoReconnect,
                                onCheckedChange = { v -> doToggleAutoReconnect(v) },
                                enabled = !busy,
                            )
                        }
                        Spacer(Modifier.height(6.dp))
                        PillButton("删除实例", onClick = { confirmDelete = true }, modifier = Modifier.fillMaxWidth(),
                            bg = VmColors.Danger, fg = VmColors.White, enabled = !busy, fontSize = 13)
                    }
                }

                val aMsg = actionMsg
                if (!aMsg.isNullOrBlank()) {
                    item {
                        Box(Modifier.fillMaxWidth().padding(top = 6.dp).clip(RoundedCornerShape(12.dp))
                            .background(VmColors.SuccessBg).padding(10.dp)) {
                            Text(aMsg, fontSize = 12.sp, color = VmColors.Success)
                        }
                    }
                }
                if (!actionErr.isNullOrBlank()) {
                    item {
                        Box(Modifier.fillMaxWidth().padding(top = 6.dp).clip(RoundedCornerShape(12.dp))
                            .background(VmColors.DangerBg).padding(10.dp)) {
                            Text("操作失败：$actionErr", fontSize = 12.sp, color = VmColors.Danger)
                        }
                    }
                }

                item { SectionTitle("详细信息") }
                item {
                    VmCard(padding = 14.dp) {
                        InfoRow("实例 ID", item.instanceId.ifBlank { "—" })
                        InfoRow("Slug", item.slug.ifBlank { "—" })
                        InfoRow("显示名", item.displayName.ifBlank { "—" })
                        InfoRow("引擎", item.botEngine.ifBlank { "—" })
                        InfoRow("状态", "${item.status.ifBlank { "—" }}${if (item.online) " · 在线" else " · 离线"}")
                        InfoRow("服务器", item.server.ifBlank { "—" })
                        InfoRow("版本", item.mcVersion.ifBlank { "—" })
                        InfoRow("账号", item.mcUsername.ifBlank { "—" })
                        InfoRow("自动重连", (autoOverride ?: item.autoReconnect).let { if (it) "开启" else "关闭" })
                        InfoRow("动作", item.action.ifBlank { "—" })
                        InfoRow("维度", item.dimension.ifBlank { "—" })
                        InfoRow("区域", item.regionLabel.ifBlank { "—" })
                        InfoRow("延迟", item.latencyMs?.let { "$it ms" } ?: "—")
                        InfoRow("快照时间", formatTime(item.lastHeartbeatAt))
                        InfoRow("上次启动", formatTime(item.lastStartedAt))
                        InfoRow("上次停止", formatTime(item.lastStoppedAt))
                        InfoRow("PID", item.pid?.toString() ?: "—")
                    }
                }

                if (item.task != null) {
                    item { SectionTitle("当前任务") }
                    item {
                        VmCard(padding = 12.dp) {
                            Text(item.task.name.ifBlank { item.task.taskId }, fontSize = 15.sp,
                                fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                            Text("${item.task.taskId} · ${formatPercent(item.task.progress)}",
                                fontSize = 11.sp, color = VmColors.Muted)
                            Spacer(Modifier.height(6.dp))
                            Text("查看任务 →", fontSize = 13.sp, fontWeight = FontWeight.SemiBold,
                                color = VmColors.Accent,
                                modifier = Modifier.clickable { onOpenTask(item.task.taskId) }.padding(4.dp))
                        }
                    }
                }

                item { SectionTitle("终端历史（最近 100 行）") }
                when (val h = historyState) {
                    is UiState.Loading -> item { Text("终端历史加载中…", fontSize = 12.sp, color = VmColors.Muted) }
                    is UiState.Error -> item { Text("终端历史加载失败：${h.message}", fontSize = 12.sp, color = VmColors.Danger) }
                    is UiState.Success -> {
                        val lines = h.data.items.takeLast(100)
                        if (lines.isEmpty()) {
                            item { Text("暂无终端历史", fontSize = 12.sp, color = VmColors.Muted) }
                        } else {
                            items(lines) { line -> TerminalLineRow(line) }
                        }
                    }
                }

                item { SectionTitle("背包快照") }
                if (item.inventoryItems.isEmpty()) {
                    item { Text("暂无背包快照", fontSize = 12.sp, color = VmColors.Muted) }
                } else {
                    item {
                        VmCard(padding = 12.dp) {
                            Text(
                                "已用 ${item.inventoryUsed ?: "—"} / ${item.inventoryTotal ?: "—"} 槽",
                                fontSize = 11.sp, color = VmColors.Muted,
                            )
                            Text(
                                item.inventoryItems.joinToString(" · ") { "${it.item.substringAfter(':')} ×${it.count}" },
                                fontSize = 12.sp, color = VmColors.Sec,
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun DetailProfileCard(session: Session, subTab: Int, instanceId: String, item: MfBotItem) {
    val isError = !item.online && item.status.lowercase().let {
        it.contains("error") || it.contains("fail") || it.contains("crash")
    }
    val (statusText, fg, bg) = when {
        item.online -> Triple("在线", VmColors.Success, VmColors.SuccessBg)
        isError -> Triple("异常", VmColors.Danger, VmColors.DangerBg)
        else -> Triple("离线", VmColors.Muted, VmColors.Elev)
    }
    val avatarBg = when {
        item.online -> Color(0xFF8C5A43)
        isError -> Color(0xFFB08D57)
        else -> Color(0xFF9A958A)
    }
    VmCard(padding = 14.dp) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            BotAvatar(session, subTab, instanceId, item.displayName.ifBlank { item.slug },
                size = 56.dp, corner = 18.dp, bgColor = avatarBg)
            Column(Modifier.weight(1f).padding(start = 12.dp)) {
                Text(item.displayName.ifBlank { item.slug.ifBlank { instanceId } },
                    fontSize = 20.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                Text("${item.slug} · ${item.botEngine}", fontSize = 11.sp, color = VmColors.Muted)
            }
            StatusChip(statusText, fg, bg)
        }
    }
}

@Composable
private fun TerminalLineRow(line: TerminalLogLine) {
    Column(Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
        Text(
            "#${line.seq} · ${line.stream.ifBlank { "-" }} · ${formatClockTime(line.createdAt)}",
            fontSize = 10.sp, color = VmColors.Muted,
        )
        Text(line.content, fontSize = 11.sp, color = VmColors.Ink, fontFamily = FontFamily.Monospace)
    }
}
