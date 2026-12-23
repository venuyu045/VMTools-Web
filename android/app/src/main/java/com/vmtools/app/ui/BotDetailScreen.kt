package com.vmtools.app.ui

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.widget.Toast
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import android.webkit.WebView
import android.webkit.WebViewClient
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.BotManageApi
import com.vmtools.app.data.BotPlayerState
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import java.net.URLEncoder
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Bot 详情页（v0.3.0 重写 · 7 tab 框架）。
 *
 * 结构（自上而下，一条外层 LazyColumn 统一滚动）：
 * - PageHeader + 详情摘要卡（头像/显示名/slug/引擎/状态）
 * - 顶部 meta 行：PID / PORT / 实时坐标（MF，5s 轮询 /api/mcc-bots/{bot_id}/state）/ 延迟徽标（/api/ping，5s）
 * - MF 3D 实时预览（默认折叠，点「展开 3D 预览」才 GET /api/auth/viewer-token → WebView 加载
 *   {base}/viewer/{bot_id}/?t={token}；收起/离开即销毁 WebView）
 * - 7 个横向可滚动 tab：终端 / 账号 / 文件 / 背包 / 攻击 / 功能 / 插件（后三个仅 subTab==0 的 MF 显示）
 * - tab 内容：终端 = BotTerminalPane（自己实现，1.5s 增量轮询）；其余 6 个 tab 调队友的 composable
 * - 保留 v0.2 的详情信息 / 动作（启动/停止/重启/删除/自动重连）/ 当前任务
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
    var reload by remember(instanceId) { mutableStateOf(0) }
    var busy by remember { mutableStateOf(false) }
    var actionMsg by remember { mutableStateOf<String?>(null) }
    var actionErr by remember { mutableStateOf<String?>(null) }
    var refreshErr by remember { mutableStateOf<String?>(null) }
    var confirmDelete by remember { mutableStateOf(false) }
    // QA P1-1：重启会 stop→start 打断在线 bot，属于危险操作，必须二次确认（18 §0-6）。
    var confirmRestart by remember { mutableStateOf(false) }
    var autoOverride by remember(instanceId) { mutableStateOf<Boolean?>(null) }
    val scope = rememberCoroutineScope()

    // 7 tab 框架：0 终端 / 1 账号 / 2 文件 / 3 背包 / 4 攻击 / 5 功能 / 6 插件
    var activeTab by remember(instanceId) { mutableStateOf(0) }
    // 顶部实时指标：实时坐标（MF） + 延迟徽标
    var liveState by remember(instanceId) { mutableStateOf<BotPlayerState?>(null) }
    var latencyMs by remember(instanceId) { mutableStateOf<Long?>(null) }

    // MF 3D 预览：默认折叠；点开才取 viewer token 并加载 WebView；收起清空 URL → WebView 被移除销毁。
    var previewExpanded by remember(instanceId) { mutableStateOf(false) }
    var viewerUrl by remember(instanceId) { mutableStateOf<String?>(null) }
    var viewerLoading by remember(instanceId) { mutableStateOf(false) }
    var viewerErr by remember(instanceId) { mutableStateOf<String?>(null) }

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

    // 延迟徽标：/api/ping 5s 一次（与网页 probeLatency 同口径的 RTT）。
    LaunchedEffect(instanceId) {
        while (true) {
            latencyMs = withContext(Dispatchers.IO) { BotManageApi.pingMs(session.baseUrl) }
            delay(5000)
        }
    }

    val loadedItem: MfBotItem? = (state as? UiState.Success<MfBotItem>)?.data
    val liveBotId = if (subTab == 0) loadedItem?.botId.orEmpty() else ""

    // 实时坐标：MF 才有；5s 轮询 /api/mcc-bots/{bot_id}/state 的 location / yaw / pitch。
    LaunchedEffect(liveBotId) {
        if (liveBotId.isBlank()) { liveState = null; return@LaunchedEffect }
        while (true) {
            val r = withContext(Dispatchers.IO) { BotManageApi.getBotState(session.baseUrl, session.token, liveBotId) }
            if (r is ApiResult.Ok) liveState = r.data
            delay(5000)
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

    // B3：展开 3D 预览 → 取 viewer-token → 拼 {base}/viewer/{bot_id}/?t={token} → WebView 加载。
    val togglePreview: () -> Unit = {
        if (!previewExpanded) {
            previewExpanded = true
            viewerErr = null
            val botId = loadedItem?.botId.orEmpty()
            if (botId.isBlank()) {
                viewerErr = "该实例未绑定 Bot，无法加载 3D 预览"
            } else if (loadedItem?.status?.lowercase() != "running") {
                viewerErr = "实例未运行，启动后可查看 3D 预览"
            } else {
                viewerLoading = true
                scope.launch {
                    val r = withContext(Dispatchers.IO) { BotManageApi.viewerToken(session.baseUrl, session.token) }
                    viewerLoading = false
                    when (r) {
                        is ApiResult.Ok -> {
                            val base = ApiClient.normalizeBaseUrl(session.baseUrl).trimEnd('/')
                            val encodedBot = URLEncoder.encode(botId, "UTF-8")
                            val token = r.data
                            viewerUrl = if (token.isBlank()) "$base/viewer/$encodedBot/"
                            else "$base/viewer/$encodedBot/?t=${URLEncoder.encode(token, "UTF-8")}"
                        }
                        is ApiResult.Err -> {
                            viewerErr = r.message
                            if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        }
                    }
                }
            }
        } else {
            // 收起：清空 viewerUrl → AndroidView 移出组合 → WebView onRelease 里 destroy（关闭即销毁）。
            previewExpanded = false
            viewerUrl = null
            viewerErr = null
            viewerLoading = false
        }
    }

    if (confirmRestart) {
        AlertDialog(
            onDismissRequest = { confirmRestart = false },
            title = { Text("确认重启该实例？") },
            text = { Text("重启会先停止再启动，正在运行的 Bot 会短暂断线。") },
            confirmButton = {
                TextButton(onClick = { confirmRestart = false; doAction("restart") }) { Text("确认重启", color = VmColors.Warning) }
            },
            dismissButton = { TextButton(onClick = { confirmRestart = false }) { Text("取消") } },
        )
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

    val tabTitles = if (subTab == 0) listOf("终端", "账号", "文件", "背包", "攻击", "功能", "插件")
    else listOf("终端", "账号", "文件", "背包")
    val safeTab = activeTab.coerceIn(0, tabTitles.lastIndex)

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

                // D1/B2：顶部 meta 行 PID / PORT / 实时坐标（MF）/ 延迟徽标。
                item { DetailMetaRow(subTab, item, liveState, latencyMs) }

                // D2/B3：MF 3D 实时预览（仅 MF 且绑定 bot_id 才有）。
                if (subTab == 0 && item.botId.isNotBlank()) {
                    item {
                        DetailPreviewBlock(
                            expanded = previewExpanded,
                            loading = viewerLoading,
                            url = viewerUrl,
                            error = viewerErr,
                            onToggle = togglePreview,
                        )
                    }
                }

                // B1：7 个横向可滚动 tab 栏（MF 专属 tab 只在 subTab == 0 时出现）。
                item {
                    DetailTabBar(titles = tabTitles, selected = safeTab, onSelect = { activeTab = it })
                }

                // tab 内容：终端自研组件；其余调队友的 composable（签名见契约）。
                item {
                    when (safeTab) {
                        0 -> BotTerminalPane(
                            session = session,
                            instanceId = item.instanceId,
                            onUnauthorized = onUnauthorized,
                            modifier = Modifier.fillMaxWidth(),
                        )
                        1 -> BotAccountTab(session = session, item = item, onUnauthorized = onUnauthorized, modifier = Modifier.fillMaxWidth())
                        2 -> BotFilesTab(session = session, item = item, onUnauthorized = onUnauthorized, modifier = Modifier.fillMaxWidth())
                        3 -> BotInventoryTab(session = session, item = item, onUnauthorized = onUnauthorized, modifier = Modifier.fillMaxWidth())
                        4 -> if (subTab == 0) BotCombatTab(session = session, item = item, onUnauthorized = onUnauthorized, modifier = Modifier.fillMaxWidth())
                        5 -> if (subTab == 0) BotFeatureTab(session = session, item = item, onUnauthorized = onUnauthorized, modifier = Modifier.fillMaxWidth())
                        6 -> if (subTab == 0) BotPluginTab(session = session, item = item, onUnauthorized = onUnauthorized, modifier = Modifier.fillMaxWidth())
                    }
                }

                // 以下保留 v0.2 的详情动作 / 详情信息 / 当前任务（不回退）。
                item {
                    VmCard(padding = 12.dp, modifier = Modifier.padding(top = 8.dp)) {
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            PillButton("启动", onClick = { doAction("start") }, modifier = Modifier.weight(1f),
                                enabled = !busy && item.status.lowercase() != "running", fontSize = 13)
                            PillButton("停止", onClick = { doAction("stop") }, modifier = Modifier.weight(1f),
                                bg = VmColors.Warning, fg = VmColors.White,
                                enabled = !busy && item.status.lowercase() == "running", fontSize = 13)
                            PillButton("重启", onClick = { confirmRestart = true }, modifier = Modifier.weight(1f),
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
                        InfoRow("Bot ID", item.botId.ifBlank { "—" })
                        InfoRow("MCP 端口", if (item.mcpPort > 0) item.mcpPort.toString() else "—")
                        InfoRow("MC 服务器", if (item.mcServerHost.isBlank()) "—" else "${item.mcServerHost}:${item.mcServerPort}")
                        InfoRow("账号模板", item.accountProfileId.ifBlank { "—" })
                        InfoRow("程序模式", item.binaryMode.ifBlank { "—" })
                    }
                }

                // B4：v0.2 的「背包快照」摘要仍保留（完整 46 槽交互在「背包」tab，由 BotInventoryTab 提供）。
                if (item.inventoryItems.isNotEmpty()) {
                    item { SectionTitle("背包快照") }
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

/** D1/B2：详情顶部 meta 行（可横向滚动）：PID / PORT / 实时坐标（MF） / 延迟徽标。 */
@Composable
private fun DetailMetaRow(subTab: Int, item: MfBotItem, live: BotPlayerState?, latencyMs: Long?) {
    Row(
        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        MetaChip("PID ${item.pid?.toString() ?: "--"}")
        MetaChip("PORT ${if (item.mcpPort > 0) item.mcpPort.toString() else "--"}")
        if (subTab == 0) {
            val coord = if (live == null) "—" else {
                val x = live.x?.let { Math.round(it).toString() } ?: "—"
                val y = live.y?.let { Math.round(it).toString() } ?: "—"
                val z = live.z?.let { Math.round(it).toString() } ?: "—"
                "x $x y $y z $z · yaw ${Math.round(live.yaw)}° · pitch ${Math.round(live.pitch)}°"
            }
            MetaChip("实时坐标 $coord")
        }
        val latencyColor = when {
            latencyMs == null -> VmColors.Muted
            latencyMs < 120 -> VmColors.Success
            latencyMs < 400 -> VmColors.Warning
            else -> VmColors.Danger
        }
        MetaChip(latencyMs?.let { "延迟 $it ms" } ?: "延迟 —", fg = latencyColor)
    }
}

@Composable
private fun MetaChip(text: String, fg: Color = VmColors.Sec) {
    Box(
        Modifier.clip(RoundedCornerShape(9.dp)).background(VmColors.Elev)
            .border(1.dp, VmColors.Border, RoundedCornerShape(9.dp)).padding(horizontal = 8.dp, vertical = 5.dp),
    ) {
        Text(text, fontSize = 11.sp, color = fg)
    }
}

/** B3：MF 3D 实时预览折叠块。展开才创建 AndroidView；收起即从组合移除并 destroy。 */
@Composable
private fun DetailPreviewBlock(
    expanded: Boolean,
    loading: Boolean,
    url: String?,
    error: String?,
    onToggle: () -> Unit,
) {
    val ctx = LocalContext.current
    VmCard(padding = 10.dp, modifier = Modifier.padding(top = 8.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text("3D 实时预览", fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                Text("MF 专用 · 点击展开后加载（省流量）", fontSize = 11.sp, color = VmColors.Muted)
            }
            Text(
                if (expanded) "收起 3D 预览" else "展开 3D 预览",
                fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Accent,
                modifier = Modifier.clip(RoundedCornerShape(99.dp)).background(VmColors.AccentSoft)
                    .clickable(onClick = onToggle).padding(horizontal = 12.dp, vertical = 10.dp),
            )
        }
        if (expanded) {
            Spacer(Modifier.height(8.dp))
            when {
                loading -> Text("3D 预览加载中…", fontSize = 12.sp, color = VmColors.Muted)
                !error.isNullOrBlank() -> Text("3D 预览加载失败：$error", fontSize = 12.sp, color = VmColors.Danger)
                url != null -> {
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.End,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            "浏览器打开",
                            fontSize = 12.sp,
                            fontWeight = FontWeight.SemiBold,
                            color = VmColors.Accent,
                            modifier = Modifier
                                .clip(RoundedCornerShape(99.dp))
                                .background(VmColors.AccentSoft)
                                .clickable { openViewerInBrowser(ctx, url) }
                                .padding(horizontal = 12.dp, vertical = 10.dp),
                        )
                    }
                    Spacer(Modifier.height(6.dp))
                    ViewerWebView(url = url, modifier = Modifier.fillMaxWidth().height(300.dp).clip(RoundedCornerShape(12.dp)))
                }
                else -> Text("3D 预览未加载", fontSize = 12.sp, color = VmColors.Muted)
            }
        }
    }
}

/** C2：系统浏览器打开 3D 预览（带 viewer token 的同一 URL）；无浏览器时 Toast 提示。 */
private fun openViewerInBrowser(context: Context, url: String) {
    try {
        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
    } catch (e: ActivityNotFoundException) {
        Toast.makeText(context, "没有可用的浏览器", Toast.LENGTH_SHORT).show()
    } catch (e: Exception) {
        Toast.makeText(context, "打开浏览器失败：${e.message ?: "未知错误"}", Toast.LENGTH_SHORT).show()
    }
}

/** Android 系统 WebView 加载 viewer iframe 同款 URL；离开组合时 pause + destroy（B3）。 */
@Composable
private fun ViewerWebView(url: String, modifier: Modifier = Modifier) {
    AndroidView(
        modifier = modifier,
        factory = { ctx ->
            WebView(ctx).apply {
                settings.javaScriptEnabled = true
                settings.domStorageEnabled = true
                settings.mediaPlaybackRequiresUserGesture = false
                settings.useWideViewPort = true
                settings.loadWithOverviewMode = true
                webViewClient = WebViewClient()
                loadUrl(url)
            }
        },
        update = { wv -> if (wv.url != url) wv.loadUrl(url) },
        onRelease = { wv ->
            wv.onPause()
            wv.destroy()
        },
    )
}

/** B1：7 个 tab 横向可滚动（Row + horizontalScroll），不挤成 7 等分小字。 */
@Composable
private fun DetailTabBar(titles: List<String>, selected: Int, onSelect: (Int) -> Unit) {
    Row(
        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 10.dp, bottom = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        titles.forEachIndexed { i, t ->
            val on = i == selected
            val shape = RoundedCornerShape(99.dp)
            Box(
                Modifier
                    .heightIn(min = 44.dp)
                    .clip(shape)
                    .background(if (on) VmColors.Ink else VmColors.Elev)
                    .border(1.dp, if (on) VmColors.Ink else VmColors.Border, shape)
                    .clickable { onSelect(i) }
                    .padding(horizontal = 16.dp, vertical = 10.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    t,
                    fontSize = 13.sp,
                    color = if (on) VmColors.White else VmColors.Muted,
                    fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal,
                )
            }
        }
    }
}
