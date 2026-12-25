package com.vmtools.app.ui

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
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
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.BotManageApi
import com.vmtools.app.data.BotPlayerState
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.ui.input.pointer.pointerInput
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.net.URLEncoder

/**
 * Bot 详情页（彻底重构版）：
 * - 固定顶部 Header（返回 / Bot 名+状态 / 快捷启动或停止 / ⋮更多菜单：重启、自动重连、3D预览、删除）；
 * - 固定吸顶 Tab 栏（MF：终端/概览/账号/文件/背包/攻击/功能/插件；MCC：终端/概览/账号/文件/背包）；
 * - **消除嵌套滚动打架**：终端 Tab 直接弹性占满屏幕剩余高度，输入栏贴底；其余 Tab 各自独立滚动；
 * - 原来永远拖在每个 tab 底部的「控制卡/22行信息/背包快照/当前任务」全部归位到「概览」Tab！
 */
@Composable
fun BotDetailScreen(
    session: Session,
    subTab: Int,
    instanceId: String,
    initialTab: Int = 0,
    onBack: () -> Unit,
    onOpenTask: (String) -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var state by remember(instanceId) { mutableStateOf<UiState<MfBotItem>>(UiState.Loading) }
    var reload by remember(instanceId) { mutableStateOf(0) }
    var busy by remember { mutableStateOf(false) }
    var toastMsg by remember { mutableStateOf<String?>(null) }
    var toastTone by remember { mutableStateOf(NoticeTone.Success) }
    var refreshErr by remember(instanceId) { mutableStateOf<String?>(null) }
    var confirmDelete by remember { mutableStateOf(false) }
    var confirmRestart by remember { mutableStateOf(false) }
    var showMenu by remember { mutableStateOf(false) }
    var autoOverride by remember(instanceId) { mutableStateOf<Boolean?>(null) }
    var showFullAccount by remember(instanceId) { mutableStateOf(false) }
    var advancedExpanded by remember(instanceId) { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val context = LocalContext.current

    val tabTitles = if (subTab == 0) {
        listOf("终端", "概览", "账号", "文件", "背包", "攻击", "功能", "插件")
    } else {
        listOf("终端", "概览", "账号", "文件", "背包")
    }
    var activeTab by remember(instanceId, initialTab) {
        mutableStateOf(initialTab.coerceIn(0, tabTitles.lastIndex))
    }

    var liveState by remember(instanceId) { mutableStateOf<BotPlayerState?>(null) }
    var latencyMs by remember(instanceId) { mutableStateOf<Long?>(null) }

    // MF 3D 实时预览（默认折叠，收起即销毁 WebView；附带快捷移动遥控开关）
    var previewExpanded by remember(instanceId) { mutableStateOf(false) }
    var previewControlsOpen by remember(instanceId) { mutableStateOf(false) }
    var viewerUrl by remember(instanceId) { mutableStateOf<String?>(null) }
    var viewerLoading by remember(instanceId) { mutableStateOf(false) }
    var viewerErr by remember(instanceId) { mutableStateOf<String?>(null) }
    var viewerJob by remember(instanceId) { mutableStateOf<kotlinx.coroutines.Job?>(null) }
    val previewControlMutex = remember(instanceId) { kotlinx.coroutines.sync.Mutex() }

    fun showToast(msg: String, tone: NoticeTone = NoticeTone.Success) {
        toastMsg = msg
        toastTone = tone
    }

    LaunchedEffect(instanceId, reload) {
        if (state !is UiState.Success) state = UiState.Loading
        val r = withContext(Dispatchers.IO) {
            if (subTab == 0) ApiClient.mfBotDetail(session.baseUrl, session.token, instanceId)
            else ApiClient.mccInstanceDetail(session.baseUrl, session.token, instanceId)
        }
        when (r) {
            is ApiResult.Ok -> {
                state = UiState.Success(r.data)
                refreshErr = null
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (state is UiState.Success) refreshErr = r.message
                else state = UiState.Error(r.message)
            }
        }
    }

    val foreground = rememberAppForeground()
    LaunchedEffect(instanceId, foreground) {
        if (!foreground) return@LaunchedEffect
        while (true) {
            latencyMs = withContext(Dispatchers.IO) { BotManageApi.pingMs(session.baseUrl) }
            delay(5000)
        }
    }

    val loadedItem: MfBotItem? = (state as? UiState.Success<MfBotItem>)?.data
    val liveBotId = if (subTab == 0) loadedItem?.botId.orEmpty() else ""

    LaunchedEffect(liveBotId, foreground) {
        if (liveBotId.isBlank()) {
            liveState = null
            return@LaunchedEffect
        }
        if (!foreground) return@LaunchedEffect
        while (true) {
            val r = withContext(Dispatchers.IO) { BotManageApi.getBotState(session.baseUrl, session.token, liveBotId) }
            when (r) {
                is ApiResult.Ok -> liveState = r.data
                is ApiResult.Err -> if (r.code == 401) {
                    onUnauthorized("登录已过期，请重新登录")
                    break
                }
            }
            delay(5000)
        }
    }

    val doAction: (String) -> Unit = { action ->
        if (!busy) {
            busy = true
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.mfBotAction(session.baseUrl, session.token, instanceId, action)
                }
                busy = false
                when (r) {
                    is ApiResult.Ok -> {
                        val fallback = when (action) {
                            "start" -> "已发送启动指令"
                            "stop" -> "已发送停止指令"
                            "restart" -> "已发送重启指令"
                            else -> "操作成功"
                        }
                        showToast(r.data.message.ifBlank { fallback })
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else showToast("操作失败：${r.message}", NoticeTone.Danger)
                    }
                }
            }
        }
    }

    val doDelete: () -> Unit = {
        if (!busy) {
            busy = true
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.deleteInstance(session.baseUrl, session.token, instanceId)
                }
                busy = false
                when (r) {
                    is ApiResult.Ok -> onBack()
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else showToast("删除失败：${r.message}", NoticeTone.Danger)
                    }
                }
            }
        }
    }

    val doToggleAutoReconnect: (Boolean) -> Unit = { enabled ->
        if (!busy) {
            busy = true
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.updateInstanceAutoReconnect(session.baseUrl, session.token, instanceId, enabled)
                }
                busy = false
                when (r) {
                    is ApiResult.Ok -> {
                        autoOverride = enabled
                        showToast(if (enabled) "自动重连已开启" else "自动重连已关闭")
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else showToast("设置失败：${r.message}", NoticeTone.Danger)
                    }
                }
            }
        }
    }

    val togglePreview: () -> Unit = {
        if (!previewExpanded) {
            viewerJob?.cancel()
            previewExpanded = true
            viewerErr = null
            viewerUrl = null
            val botId = loadedItem?.botId.orEmpty()
            if (botId.isBlank()) {
                viewerErr = "该实例未绑定 Bot，无法加载 3D 预览"
            } else if (loadedItem?.status?.lowercase() != "running") {
                viewerErr = "实例未运行，启动后可查看 3D 预览"
            } else {
                viewerLoading = true
                viewerJob = scope.launch {
                    val r = withContext(Dispatchers.IO) { BotManageApi.viewerToken(session.baseUrl, session.token) }
                    if (!previewExpanded) return@launch
                    viewerLoading = false
                    when (r) {
                        is ApiResult.Ok -> {
                            val base = ApiClient.normalizeBaseUrl(session.baseUrl).trimEnd('/')
                            val encodedBot = ApiClient.encPath(botId)
                            val token = r.data
                            viewerUrl = if (token.isBlank()) "$base/viewer/$encodedBot/"
                            else "$base/viewer/$encodedBot/?t=${ApiClient.enc(token)}"
                        }
                        is ApiResult.Err -> {
                            viewerErr = r.message
                            if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        }
                    }
                }
            }
        } else {
            viewerJob?.cancel()
            viewerJob = null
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
                TextButton(onClick = { confirmRestart = false; doAction("restart") }) {
                    Text("确认重启", color = VmColors.Warning)
                }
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
                TextButton(onClick = { confirmDelete = false; doDelete() }) {
                    Text("确认删除", color = VmColors.Danger)
                }
            },
            dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("取消") } },
        )
    }

    val safeTab = activeTab.coerceIn(0, tabTitles.lastIndex)

    Box(Modifier.fillMaxSize().background(VmColors.Bg).navigationBarsPadding()) {
        Column(Modifier.fillMaxSize()) {
            // ── 固定紧凑顶部栏：返回 + 头像 + 实例名 + 状态 + 精简启停 + ⋯ 菜单 ──
            Row(
                Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 12.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                RoundIconButton(R.drawable.ic_arrow_back, "返回", onBack, size = 34.dp)
                Spacer(Modifier.width(8.dp))
                if (loadedItem != null) {
                    BotAvatar(
                        session = session,
                        subTab = subTab,
                        instanceId = instanceId,
                        name = loadedItem.displayName.ifBlank { loadedItem.slug },
                        size = 34.dp,
                        corner = 10.dp,
                        bgColor = if (loadedItem.online) Color(0xFF8C5A43) else Color(0xFF9A958A),
                    )
                    Spacer(Modifier.width(8.dp))
                }
                Column(Modifier.weight(1f).padding(end = 6.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            loadedItem?.let { it.displayName.ifBlank { it.slug } } ?: "Bot 详情",
                            fontSize = 16.sp,
                            fontWeight = FontWeight.Bold,
                            color = VmColors.Ink,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f, fill = false),
                        )
                        if (loadedItem != null) {
                            Spacer(Modifier.width(6.dp))
                            val isErr = !loadedItem.online && loadedItem.status.lowercase().let {
                                it.contains("error") || it.contains("fail") || it.contains("crash")
                            }
                            val (txt, fg, bg) = when {
                                loadedItem.online -> Triple("在线", VmColors.Success, VmColors.SuccessBg)
                                isErr -> Triple("异常", VmColors.Danger, VmColors.DangerBg)
                                loadedItem.status.equals("running", true) -> Triple("运行中", VmColors.Warning, VmColors.WarningBg)
                                else -> Triple("离线", VmColors.Muted, VmColors.Track)
                            }
                            StatusChip(txt, fg, bg)
                        }
                    }
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier
                            .clip(RoundedCornerShape(6.dp))
                            .clickable { copyToClipboard(context, "实例 ID", instanceId) },
                    ) {
                        Text(
                            "${botEngineLabel(loadedItem?.botEngine.orEmpty())} · ${shortId(instanceId)}",
                            fontSize = 11.sp,
                            color = VmColors.Muted,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Spacer(Modifier.width(3.dp))
                        Icon(
                            painter = painterResource(R.drawable.ic_copy),
                            contentDescription = "复制实例 ID",
                            tint = VmColors.Muted,
                            modifier = Modifier.size(11.dp),
                        )
                    }
                }

                if (loadedItem != null) {
                    val isRunning = loadedItem.status.equals("running", ignoreCase = true)
                    if (isRunning) {
                        SoftPillButton(
                            text = "停止",
                            onClick = { doAction("stop") },
                            fg = VmColors.Warning,
                            bg = VmColors.WarningBg,
                            enabled = !busy,
                            fontSize = 12,
                        )
                    } else {
                        PillButton(
                            text = "启动",
                            onClick = { doAction("start") },
                            bg = VmColors.Accent,
                            fg = VmColors.White,
                            enabled = !busy,
                            fontSize = 12,
                            verticalPadding = 6.dp,
                            horizontalPadding = 12.dp,
                        )
                    }
                    Spacer(Modifier.width(5.dp))
                }

                Box {
                    RoundIconButton(R.drawable.ic_more_vert, "更多操作", onClick = { showMenu = true }, size = 34.dp)
                    DropdownMenu(expanded = showMenu, onDismissRequest = { showMenu = false }) {
                        DropdownMenuItem(
                            text = { Text("刷新详情") },
                            onClick = { showMenu = false; reload += 1 },
                        )
                        if (loadedItem != null) {
                            if (subTab == 0 && loadedItem.botId.isNotBlank()) {
                                DropdownMenuItem(
                                    text = { Text(if (previewExpanded) "收起 3D 预览" else "展开 3D 预览") },
                                    onClick = { showMenu = false; togglePreview() },
                                )
                            }
                            DropdownMenuItem(
                                text = { Text("重启实例") },
                                enabled = !busy,
                                onClick = { showMenu = false; confirmRestart = true },
                            )
                            val curAuto = autoOverride ?: loadedItem.autoReconnect
                            DropdownMenuItem(
                                text = { Text(if (curAuto) "关闭自动重连" else "开启自动重连") },
                                enabled = !busy,
                                onClick = { showMenu = false; doToggleAutoReconnect(!curAuto) },
                            )
                            val isRunning = loadedItem.status.equals("running", ignoreCase = true)
                            DropdownMenuItem(
                                text = { Text("删除实例", color = if (isRunning) VmColors.Muted else VmColors.Danger) },
                                enabled = !busy && !isRunning,
                                onClick = { showMenu = false; confirmDelete = true },
                            )
                        }
                    }
                }
            }

            if (!refreshErr.isNullOrBlank()) {
                VmNoticeBanner(
                    text = "刷新失败：$refreshErr（已显示旧数据）",
                    tone = NoticeTone.Danger,
                    onDismiss = { refreshErr = null },
                    modifier = Modifier.padding(horizontal = 14.dp, vertical = 2.dp),
                )
            }

            when (val s = state) {
                is UiState.Loading -> LoadingView()
                is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
                is UiState.Success -> {
                    val item = s.data

                    // 可选展开的 MF 3D 预览（内置快捷方向控制开关，方便边看画面边操控）
                    if (previewExpanded && subTab == 0 && item.botId.isNotBlank()) {
                        DetailPreviewBlock(
                            loading = viewerLoading,
                            url = viewerUrl,
                            error = viewerErr,
                            controlsOpen = previewControlsOpen,
                            onToggleControls = { previewControlsOpen = !previewControlsOpen },
                            onControl = { dir, pressed ->
                                scope.launch {
                                    kotlinx.coroutines.withContext(kotlinx.coroutines.NonCancellable) {
                                        previewControlMutex.lock()
                                        try {
                                            withContext(Dispatchers.IO) {
                                                BotManageApi.control(session.baseUrl, session.token, item.botId, dir, pressed)
                                            }
                                        } finally {
                                            previewControlMutex.unlock()
                                        }
                                    }
                                }
                            },
                            onJump = {
                                scope.launch {
                                    withContext(Dispatchers.IO) {
                                        BotManageApi.jump(session.baseUrl, session.token, item.botId)
                                    }
                                }
                            },
                            onClose = {
                                previewControlsOpen = false
                                togglePreview()
                            },
                        )
                    }

                    // 吸顶横向可滚动 Tab 栏（左右留足边距避免文字贴边生硬截断）
                    DetailTabBar(
                        titles = tabTitles,
                        selected = safeTab,
                        onSelect = { activeTab = it },
                    )
                    ThinDivider()

                    // Tab 内容区：终端 Tab 不套 verticalScroll，彻底消除嵌套滚动冲突！
                    if (safeTab == 0) {
                        BotTerminalPane(
                            session = session,
                            instanceId = item.instanceId,
                            canPreview = subTab == 0 && item.botId.isNotBlank(),
                            previewExpanded = previewExpanded,
                            onTogglePreview = togglePreview,
                            onUnauthorized = onUnauthorized,
                            modifier = Modifier
                                .weight(1f)
                                .fillMaxWidth()
                                .padding(horizontal = 12.dp, vertical = 6.dp),
                        )
                    } else {
                        Column(
                            Modifier
                                .weight(1f)
                                .fillMaxWidth()
                                .imePadding()
                                .verticalScroll(rememberScrollState())
                                .padding(horizontal = 14.dp)
                                .padding(top = 8.dp, bottom = 20.dp),
                        ) {
                            when (safeTab) {
                                1 -> DetailOverviewTab(
                                    item = item,
                                    liveState = liveState,
                                    latencyMs = latencyMs,
                                    autoReconnect = autoOverride ?: item.autoReconnect,
                                    busy = busy,
                                    showFullAccount = showFullAccount,
                                    onToggleFullAccount = { showFullAccount = !showFullAccount },
                                    advancedExpanded = advancedExpanded,
                                    onToggleAdvanced = { advancedExpanded = !advancedExpanded },
                                    onToggleAuto = doToggleAutoReconnect,
                                    onRequestDelete = { confirmDelete = true },
                                    onOpenTask = onOpenTask,
                                )
                                2 -> BotAccountTab(session = session, item = item, onUnauthorized = onUnauthorized)
                                3 -> BotFilesTab(session = session, item = item, onUnauthorized = onUnauthorized)
                                4 -> BotInventoryTab(session = session, item = item, onUnauthorized = onUnauthorized)
                                5 -> if (subTab == 0) BotCombatTab(session = session, item = item, onUnauthorized = onUnauthorized)
                                6 -> if (subTab == 0) BotFeatureTab(session = session, item = item, onUnauthorized = onUnauthorized)
                                7 -> if (subTab == 0) BotPluginTab(session = session, item = item, onUnauthorized = onUnauthorized)
                            }
                        }
                    }
                }
            }
        }

        VmFloatingToast(
            text = toastMsg,
            tone = toastTone,
            onDismiss = { toastMsg = null },
            modifier = Modifier.align(Alignment.TopCenter).padding(top = 54.dp),
        )
    }
}

/** 概览 Tab：分组卡片化（运行状态 / 连接与进程 / 高级配置折叠），去掉重复大按钮与冗余文本行。 */
@Composable
private fun DetailOverviewTab(
    item: MfBotItem,
    liveState: BotPlayerState?,
    latencyMs: Long?,
    autoReconnect: Boolean,
    busy: Boolean,
    showFullAccount: Boolean,
    onToggleFullAccount: () -> Unit,
    advancedExpanded: Boolean,
    onToggleAdvanced: () -> Unit,
    onToggleAuto: (Boolean) -> Unit,
    onRequestDelete: () -> Unit,
    onOpenTask: (String) -> Unit,
) {
    val context = LocalContext.current
    val isRunning = item.status.equals("running", ignoreCase = true)
    val serverAddr = when {
        item.mcServerHost.isNotBlank() && item.mcServerPort > 0 -> "${item.mcServerHost}:${item.mcServerPort}"
        item.mcServerHost.isNotBlank() -> item.mcServerHost
        else -> item.server.ifBlank { "—" }
    }
    val coordText = when {
        liveState?.x != null && liveState.y != null && liveState.z != null ->
            "${Math.round(liveState.x)}, ${Math.round(liveState.y)}, ${Math.round(liveState.z)}"
        item.position != null ->
            "${formatCoord(item.position.x)}, ${formatCoord(item.position.y)}, ${formatCoord(item.position.z)}"
        else -> "—"
    }
    val latencyColor = when {
        latencyMs == null -> VmColors.Muted
        latencyMs < 120 -> VmColors.Success
        latencyMs < 400 -> VmColors.Warning
        else -> VmColors.Danger
    }

    // 分组 1：运行状态（状态/动作/维度/坐标/延迟/自动重连开关）
    SectionTitle("运行状态", modifier = Modifier.padding(top = 2.dp, bottom = 4.dp))
    VmCard(padding = 12.dp, corner = 16.dp) {
        InfoRow("实例状态", if (item.online) "在线" else botStateLabel(item.status), valueColor = if (item.online) VmColors.Success else VmColors.Ink)
        ThinDivider()
        InfoRow("当前动作", botActionLabel(item.action))
        ThinDivider()
        InfoRow("所在维度", dimensionLabel(item.dimension))
        ThinDivider()
        InfoRow("实时坐标", coordText, onCopy = if (coordText != "—") ({ copyToClipboard(context, "坐标", coordText) }) else null)
        if (item.regionLabel.isNotBlank()) {
            ThinDivider()
            InfoRow("所在区域", item.regionLabel)
        }
        ThinDivider()
        InfoRow("连接延迟", latencyMs?.let { "$it ms" } ?: "—", valueColor = latencyColor)
        ThinDivider()
        VmSwitchRow(
            title = "自动重连",
            subtitle = "掉线后自动尝试重新拉起实例",
            checked = autoReconnect,
            onCheckedChange = onToggleAuto,
            enabled = !busy,
        )
    }

    if (item.task != null) {
        SectionTitle("当前任务", modifier = Modifier.padding(top = 10.dp, bottom = 4.dp))
        VmCard(padding = 12.dp, corner = 16.dp, onClick = { onOpenTask(item.task.taskId) }) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(
                        item.task.name.ifBlank { shortId(item.task.taskId) },
                        fontSize = 14.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = VmColors.Ink,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        "${shortId(item.task.taskId)} · 进度 ${formatPercent(item.task.progress)}",
                        fontSize = 11.sp,
                        color = VmColors.Muted,
                    )
                }
                Icon(
                    painter = painterResource(R.drawable.ic_chevron_right),
                    contentDescription = "查看任务",
                    tint = VmColors.AccentDeep,
                    modifier = Modifier.size(18.dp),
                )
            }
        }
    }

    // 分组 2：连接与进程（单一去重服务器地址、版本、脱敏账号、PID/端口、启停时间）
    SectionTitle("连接与进程", modifier = Modifier.padding(top = 10.dp, bottom = 4.dp))
    VmCard(padding = 12.dp, corner = 16.dp) {
        InfoRow(
            "服务器地址",
            serverAddr,
            maxLines = 1,
            onCopy = if (serverAddr != "—") ({ copyToClipboard(context, "服务器地址", serverAddr) }) else null,
        )
        ThinDivider()
        InfoRow("游戏版本", item.mcVersion.ifBlank { "未知" })
        ThinDivider()
        val rawAccount = item.mcUsername
        val shownAccount = when {
            rawAccount.isBlank() -> "—"
            isEmailLike(rawAccount) && !showFullAccount -> maskEmail(rawAccount)
            else -> rawAccount
        }
        Row(
            Modifier.fillMaxWidth().padding(vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("登录账号", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.width(80.dp))
            Text(
                shownAccount,
                fontSize = 13.sp,
                color = VmColors.Ink,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            if (isEmailLike(rawAccount)) {
                Text(
                    if (showFullAccount) "隐藏" else "查看",
                    fontSize = 11.sp,
                    color = VmColors.AccentDeep,
                    modifier = Modifier.clip(RoundedCornerShape(6.dp)).clickable(onClick = onToggleFullAccount).padding(horizontal = 6.dp, vertical = 2.dp),
                )
            }
            if (rawAccount.isNotBlank()) {
                Box(
                    Modifier.size(26.dp).clip(RoundedCornerShape(99.dp)).clickable { copyToClipboard(context, "账号", rawAccount) },
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(painterResource(R.drawable.ic_copy), "复制账号", tint = VmColors.Muted, modifier = Modifier.size(13.dp))
                }
            }
        }
        ThinDivider()
        InfoRow("PID / 端口", "${item.pid?.toString() ?: "—"} / ${if (item.mcpPort > 0) item.mcpPort.toString() else "—"}")
        ThinDivider()
        InfoRow("上次启动", formatTime(item.lastStartedAt))
        ThinDivider()
        InfoRow("上次停止", formatTime(item.lastStoppedAt))
        ThinDivider()
        InfoRow("最近心跳", formatTime(item.lastHeartbeatAt))
    }

    if (item.inventoryItems.isNotEmpty()) {
        SectionTitle("背包快照", modifier = Modifier.padding(top = 10.dp, bottom = 4.dp))
        VmCard(padding = 12.dp, corner = 16.dp) {
            Text(
                "已用槽位 ${item.inventoryUsed ?: "—"} / ${item.inventoryTotal ?: 36}",
                fontSize = 11.sp,
                color = VmColors.Muted,
            )
            Spacer(Modifier.height(4.dp))
            Text(
                item.inventoryItems.joinToString(" · ") { "${itemNameZhFallback(it.item)} ×${it.count}" },
                fontSize = 12.sp,
                color = VmColors.Sec,
            )
        }
    }

    // 分组 3：高级配置（默认折叠）
    Spacer(Modifier.height(10.dp))
    VmExpandableCard(
        title = "高级配置",
        subtitle = "实例 ID / Slug / 账号模板 / 程序模式",
        expanded = advancedExpanded,
        onToggle = onToggleAdvanced,
    ) {
        InfoRow(
            "实例 ID",
            truncateMiddle(item.instanceId, 8, 6).ifBlank { "—" },
            maxLines = 1,
            onCopy = if (item.instanceId.isNotBlank()) ({ copyToClipboard(context, "实例 ID", item.instanceId) }) else null,
        )
        ThinDivider()
        InfoRow("Slug", item.slug.ifBlank { "—" }, maxLines = 1)
        ThinDivider()
        InfoRow(
            "Bot ID",
            truncateMiddle(item.botId, 8, 6).ifBlank { "—" },
            maxLines = 1,
            onCopy = if (item.botId.isNotBlank()) ({ copyToClipboard(context, "Bot ID", item.botId) }) else null,
        )
        ThinDivider()
        InfoRow("账号模板", if (item.accountProfileId.isNotBlank()) shortId(item.accountProfileId) else "未绑定", maxLines = 1)
        ThinDivider()
        InfoRow("程序模式", binaryModeLabel(item.binaryMode))
    }

    // 低权重底部幽灵删除按钮（点击弹出二次确认）
    Spacer(Modifier.height(14.dp))
    OutlinedPillButton(
        text = if (isRunning) "删除实例（需先停止）" else "删除此实例",
        onClick = onRequestDelete,
        modifier = Modifier.fillMaxWidth(),
        fg = if (isRunning) VmColors.Muted else VmColors.Danger,
        borderColor = if (isRunning) VmColors.BorderSubtle else VmColors.Danger.copy(alpha = 0.4f),
        bg = Color.Transparent,
        enabled = !busy && !isRunning,
        fontSize = 12,
    )
}

@Composable
private fun DetailPreviewBlock(
    loading: Boolean,
    url: String?,
    error: String?,
    controlsOpen: Boolean,
    onToggleControls: () -> Unit,
    onControl: (String, Boolean) -> Unit,
    onJump: () -> Unit,
    onClose: () -> Unit,
) {
    val ctx = LocalContext.current
    VmCard(padding = 10.dp, corner = 16.dp, modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("3D 实时预览", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink, modifier = Modifier.weight(1f))
            if (url != null) {
                OutlinedPillButton(
                    text = "浏览器",
                    onClick = { openViewerInBrowser(ctx, url) },
                    fontSize = 11,
                )
            }
            VmFilterChip(
                text = if (controlsOpen) "收起遥控" else "移动遥控",
                selected = controlsOpen,
                onClick = onToggleControls,
            )
            SoftPillButton(text = "收起", onClick = onClose, fontSize = 11)
        }
        Spacer(Modifier.height(6.dp))
        when {
            loading -> Text("3D 预览加载中…", fontSize = 12.sp, color = VmColors.Muted)
            !error.isNullOrBlank() -> Text("加载失败：$error", fontSize = 12.sp, color = VmColors.Danger)
            url != null -> Box(Modifier.fillMaxWidth().height(210.dp).clip(RoundedCornerShape(12.dp))) {
                ViewerWebView(url = url, modifier = Modifier.fillMaxSize())
                if (controlsOpen) {
                    // 联动悬浮简化方向盘，边看画面边操作
                    Row(
                        Modifier
                            .align(Alignment.BottomCenter)
                            .fillMaxWidth()
                            .background(Color(0x99141413))
                            .padding(horizontal = 10.dp, vertical = 6.dp),
                        horizontalArrangement = Arrangement.SpaceEvenly,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        MiniHoldKey("前", "forward", onControl)
                        MiniHoldKey("后", "back", onControl)
                        MiniHoldKey("左", "left", onControl)
                        MiniHoldKey("右", "right", onControl)
                        Box(
                            Modifier
                                .clip(RoundedCornerShape(8.dp))
                                .background(VmColors.Accent)
                                .clickable(onClick = onJump)
                                .padding(horizontal = 10.dp, vertical = 6.dp),
                        ) {
                            Text("跳", fontSize = 12.sp, color = VmColors.White, fontWeight = FontWeight.SemiBold)
                        }
                    }
                }
            }
            else -> Text("3D 预览未加载", fontSize = 12.sp, color = VmColors.Muted)
        }
    }
}

@Composable
private fun MiniHoldKey(label: String, dir: String, onControl: (String, Boolean) -> Unit) {
    var pressed by remember { mutableStateOf(false) }
    Box(
        Modifier
            .clip(RoundedCornerShape(8.dp))
            .background(if (pressed) VmColors.Accent else Color(0x66FFFFFF))
            .pointerInput(dir) {
                detectTapGestures(
                    onPress = {
                        pressed = true
                        onControl(dir, true)
                        try {
                            tryAwaitRelease()
                        } finally {
                            pressed = false
                            onControl(dir, false)
                        }
                    },
                )
            }
            .padding(horizontal = 11.dp, vertical = 6.dp),
    ) {
        Text(label, fontSize = 12.sp, color = VmColors.White, fontWeight = FontWeight.SemiBold)
    }
}

/** v0.4.0 C2：系统浏览器打开 3D 预览（带 viewer token 的同一 URL）；无浏览器时 Toast 提示。 */
private fun openViewerInBrowser(context: Context, url: String) {
    try {
        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
    } catch (_: ActivityNotFoundException) {
        Toast.makeText(context, "没有可用的浏览器", Toast.LENGTH_SHORT).show()
    } catch (e: Exception) {
        Toast.makeText(context, "打开浏览器失败：${e.message ?: "未知错误"}", Toast.LENGTH_SHORT).show()
    }
}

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

@Composable
private fun DetailTabBar(titles: List<String>, selected: Int, onSelect: (Int) -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .horizontalScroll(rememberScrollState())
            .padding(horizontal = 14.dp, vertical = 6.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        titles.forEachIndexed { i, t ->
            val on = i == selected
            val shape = RoundedCornerShape(99.dp)
            Box(
                Modifier
                    .heightIn(min = 36.dp)
                    .clip(shape)
                    .background(if (on) VmColors.Ink else VmColors.Elev)
                    .border(1.dp, if (on) VmColors.Ink else VmColors.Border, shape)
                    .clickable { onSelect(i) }
                    .padding(horizontal = 14.dp, vertical = 7.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    t,
                    fontSize = 13.sp,
                    color = if (on) VmColors.White else VmColors.Sec,
                    fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal,
                )
            }
        }
    }
}
