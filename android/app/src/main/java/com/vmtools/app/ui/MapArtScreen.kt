package com.vmtools.app.ui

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
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.ui.platform.LocalContext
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
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.AppCache
import com.vmtools.app.data.MapArtBot
import com.vmtools.app.data.MapArtBotInventory
import com.vmtools.app.data.MapArtLogEntry
import com.vmtools.app.data.MapArtLogsResponse
import com.vmtools.app.data.MapArtMaterial
import com.vmtools.app.data.MapArtPreview
import com.vmtools.app.data.MapArtSummary
import com.vmtools.app.data.MapArtSupplyApi
import com.vmtools.app.data.MapArtTaskItem
import com.vmtools.app.data.MapArtTasksResponse
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.Session
import com.vmtools.app.data.parseMapArtBotInventory
import com.vmtools.app.data.parseMapArtLogs
import com.vmtools.app.data.parseMapArtPreview
import com.vmtools.app.data.parseMapArtSummary
import com.vmtools.app.data.parseMapArtTasks
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

private enum class TaskFilter(val label: String) {
    All("全部"), Running("运行中"), Paused("已暂停"), Completed("已完成"), Failed("失败")
}

/**
 * 地图画建造（优化版）：
 * - 列表页增加搜索框 + 状态筛选芯片，快速定位任务；
 * - 详情页顶部预览 + 核心进度与状态机控制常驻，下方以 4 段式分段器切换 `Bot与背包` / `日志` / `材料` / `参数`；
 * - 实时日志采用与 Bot 终端一致的黑底等宽样式；悬浮 Toast 反馈操作结果。
 */
@Composable
fun MapArtScreen(
    session: Session,
    taskId: String?,
    onSelectTask: (String?) -> Unit,
    onBackToCenter: (() -> Unit)? = null,
    onOpenBot: (String, Int) -> Unit = { _, _ -> },
    onUnauthorized: (String) -> Unit,
) {
    // v0.5.0：补货配置二级页（点「⋯ → 补货配置」进入，返回回详情）
    var showSupplyScreen by remember(taskId) { mutableStateOf(false) }
    if (taskId.isNullOrBlank()) {
        MapArtTaskList(
            session = session,
            onSelectTask = { onSelectTask(it) },
            onBack = onBackToCenter,
            onUnauthorized = onUnauthorized,
        )
    } else if (showSupplyScreen) {
        MapArtSupplyScreen(
            session = session,
            taskId = taskId,
            onBack = { showSupplyScreen = false },
            onUnauthorized = onUnauthorized,
        )
    } else {
        MapArtDetail(
            session = session,
            taskId = taskId,
            onBack = { onSelectTask(null) },
            onOpenBot = onOpenBot,
            onOpenSupply = { showSupplyScreen = true },
            onUnauthorized = onUnauthorized,
        )
    }
}

/* ───────────────────────── 任务列表 ───────────────────────── */

@Composable
private fun MapArtTaskList(
    session: Session,
    onSelectTask: (String) -> Unit,
    onBack: (() -> Unit)? = null,
    onUnauthorized: (String) -> Unit,
) {
    val cacheKey = "mapart:tasks"
    val cached = remember {
        AppCache.get(cacheKey)?.let { raw ->
            runCatching { parseMapArtTasks(JSONObject(raw)) }.getOrNull()
        }
    }
    var state by remember { mutableStateOf<UiState<MapArtTasksResponse>>(cached?.let { UiState.Success(it) } ?: UiState.Loading) }
    var reload by remember { mutableStateOf(0) }
    var cacheShown by remember { mutableStateOf(cached != null) }
    var cacheAt by remember { mutableStateOf(if (cached != null) AppCache.savedAt(cacheKey) else 0L) }
    var refreshing by remember { mutableStateOf(false) }
    var refreshErr by remember { mutableStateOf<String?>(null) }
    var query by remember { mutableStateOf("") }
    var filter by remember { mutableStateOf(TaskFilter.All) }
    var showUpload by remember { mutableStateOf(false) }

    LaunchedEffect(reload) {
        if (state !is UiState.Success) state = UiState.Loading
        refreshing = true
        val r = withContext(Dispatchers.IO) {
            when (val resp = ApiClient.mapArtTasksRaw(session.baseUrl, session.token)) {
                is ApiResult.Ok -> {
                    val parsed = runCatching { parseMapArtTasks(JSONObject(resp.data)) }.getOrNull()
                    if (parsed != null) {
                        AppCache.put(cacheKey, resp.data)
                        Triple(parsed, AppCache.savedAt(cacheKey), null)
                    } else {
                        Triple(null, 0L, ApiResult.Err("数据解析失败"))
                    }
                }
                is ApiResult.Err -> Triple(null, 0L, resp)
            }
        }
        refreshing = false
        val (parsed, savedTs, err) = r
        when {
            parsed != null -> {
                state = UiState.Success(parsed)
                cacheShown = false
                cacheAt = savedTs
                refreshErr = null
            }
            err != null -> {
                if (err.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (state is UiState.Success) refreshErr = err.message
                else state = UiState.Error(err.message)
            }
        }
    }

    // 任务列表按 map_art 分片监听（避免无关表变动触发重拉）
    ContentRevisionEffect(session, part = "map_art") { reload += 1 }

    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp)
            .padding(top = 10.dp, bottom = 20.dp),
    ) {
        PageHeader(
            title = "地图画建造",
            subtitle = if (state is UiState.Success) "共 ${(state as UiState.Success<MapArtTasksResponse>).data.total} 个任务" else "选择要查看的任务",
            onBack = onBack,
            trailing = {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    RoundIconButton(
                        iconRes = R.drawable.ic_add,
                        contentDescription = "上传新投影",
                        onClick = { showUpload = true },
                        size = 34.dp,
                        tint = VmColors.White,
                        bg = VmColors.Accent,
                        borderColor = VmColors.Accent,
                    )
                    RoundIconButton(R.drawable.ic_refresh, "刷新", onClick = { reload += 1 }, size = 34.dp)
                }
            },
        )
        if (cacheShown || refreshErr != null) {
            CacheBanner(savedAt = cacheAt, updating = refreshing, error = refreshErr)
        }
        when (val s = state) {
            is UiState.Loading -> LoadingView()
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
            is UiState.Success -> {
                val tasks = s.data.tasks
                Spacer(Modifier.height(6.dp))
                OutlinedTextField(
                    value = query,
                    onValueChange = { query = it },
                    placeholder = { Text("搜索任务名称或 ID…", fontSize = 13.sp, color = VmColors.Muted) },
                    leadingIcon = {
                        Icon(
                            painter = painterResource(R.drawable.ic_search),
                            contentDescription = null,
                            tint = VmColors.Muted,
                            modifier = Modifier.size(18.dp),
                        )
                    },
                    trailingIcon = {
                        if (query.isNotEmpty()) {
                            Box(
                                Modifier.size(30.dp).clip(CircleShape).clickable { query = "" },
                                contentAlignment = Alignment.Center,
                            ) {
                                Icon(
                                    painter = painterResource(R.drawable.ic_close),
                                    contentDescription = "清除",
                                    tint = VmColors.Muted,
                                    modifier = Modifier.size(16.dp),
                                )
                            }
                        }
                    },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(16.dp),
                    colors = vmTextFieldColors(),
                )

                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 8.dp, bottom = 10.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    TaskFilter.values().forEach { f ->
                        val count = tasks.count { matchesFilter(it, f) }
                        VmFilterChip("${f.label} $count", selected = filter == f, onClick = { filter = f })
                    }
                }

                val q = query.trim().lowercase()
                val shown = tasks.filter { t ->
                    matchesFilter(t, filter) && (q.isEmpty() ||
                        t.name.lowercase().contains(q) || t.taskId.lowercase().contains(q))
                }

                when {
                    tasks.isEmpty() -> VmCard { EmptyView("暂无地图画任务") }
                    shown.isEmpty() -> VmCard { EmptyView("没有匹配的任务", hint = "尝试调整搜索关键词或状态筛选") }
                    else -> shown.forEach { task -> TaskCard(task) { onSelectTask(task.taskId) } }
                }
            }
        }
    }

    if (showUpload) {
        ProjectionUploadDialog(
            session = session,
            onDismiss = { showUpload = false },
            onCreated = { reload += 1 },
        )
    }
}

private fun matchesFilter(t: MapArtTaskItem, f: TaskFilter): Boolean {
    val st = t.status.lowercase()
    return when (f) {
        TaskFilter.All -> true
        TaskFilter.Running -> st == "running"
        TaskFilter.Paused -> st == "paused" || st == "pending"
        TaskFilter.Completed -> st == "completed"
        TaskFilter.Failed -> st == "failed" || st == "cancelled" || st == "canceled"
    }
}

@Composable
private fun TaskCard(task: MapArtTaskItem, onClick: () -> Unit) {
    val c = mapStatusColors(task.status)
    VmCard(
        padding = 14.dp,
        corner = 20.dp,
        modifier = Modifier.padding(bottom = 10.dp),
        onClick = onClick,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f).padding(end = 8.dp)) {
                Text(
                    task.name.ifBlank { "未命名任务" },
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Bold,
                    color = VmColors.Ink,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    "${shortId(task.taskId)} · ${task.sizeX} × ${task.sizeZ}",
                    fontSize = 11.sp,
                    color = VmColors.Muted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            StatusChip(mapStatusLabel(task.status), c.fg, c.bg)
        }
        Spacer(Modifier.height(10.dp))
        VmProgressBar(
            progress = (task.percent / 100.0).toFloat(),
            height = 6.dp,
            color = if (task.status.equals("completed", true)) VmColors.Success else VmColors.Accent,
        )
        Row(Modifier.fillMaxWidth().padding(top = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(
                "${formatPercent(task.percent)} · ${formatInt(task.placed)} / ${formatInt(task.total)} 块",
                fontSize = 12.sp,
                color = VmColors.Sec,
                fontWeight = FontWeight.Medium,
                modifier = Modifier.weight(1f),
            )
            Text(formatTime(task.updatedAt), fontSize = 11.sp, color = VmColors.Muted)
        }
    }
}

/* ───────────────────────── 任务详情 ───────────────────────── */

@Composable
private fun MapArtDetail(
    session: Session,
    taskId: String,
    onBack: () -> Unit,
    onOpenBot: (String, Int) -> Unit,
    onOpenSupply: () -> Unit = {},
    onUnauthorized: (String) -> Unit,
) {
    val context = LocalContext.current
    val summaryKey = "mapart:summary:$taskId"
    val previewKey = "mapart:preview:$taskId"
    val cachedSummary = remember(taskId) {
        AppCache.get(summaryKey)?.let { raw -> runCatching { parseMapArtSummary(JSONObject(raw)) }.getOrNull() }
    }
    val cachedPreview = remember(taskId) {
        AppCache.get(previewKey)?.let { raw -> runCatching { parseMapArtPreview(JSONObject(raw)) }.getOrNull() }
    }

    var summaryState by remember(taskId) { mutableStateOf<UiState<MapArtSummary>>(cachedSummary?.let { UiState.Success(it) } ?: UiState.Loading) }
    var previewState by remember(taskId) { mutableStateOf<UiState<MapArtPreview>>(cachedPreview?.let { UiState.Success(it) } ?: UiState.Loading) }
    var summaryCacheShown by remember(taskId) { mutableStateOf(cachedSummary != null) }
    var previewCacheShown by remember(taskId) { mutableStateOf(cachedPreview != null) }
    var summaryCacheAt by remember(taskId) { mutableStateOf(if (cachedSummary != null) AppCache.savedAt(summaryKey) else 0L) }
    var previewCacheAt by remember(taskId) { mutableStateOf(if (cachedPreview != null) AppCache.savedAt(previewKey) else 0L) }
    var summaryBusy by remember(taskId) { mutableStateOf(false) }
    var previewBusy by remember(taskId) { mutableStateOf(false) }
    var summaryErr by remember(taskId) { mutableStateOf<String?>(null) }
    var previewErr by remember(taskId) { mutableStateOf<String?>(null) }
    var reload by remember(taskId) { mutableStateOf(0) }
    var previewReload by remember(taskId) { mutableStateOf(0) }
    var autoTick by remember(taskId) { mutableStateOf(0) }
    var busy by remember { mutableStateOf(false) }
    var botBusy by remember { mutableStateOf(false) }
    var confirmAction by remember(taskId) { mutableStateOf<String?>(null) }
    var removeBotTarget by remember(taskId) { mutableStateOf<MapArtBot?>(null) }
    var showHeaderMenu by remember(taskId) { mutableStateOf(false) }
    var showFullscreenPreview by remember(taskId) { mutableStateOf(false) }
    var diagExpanded by remember(taskId) { mutableStateOf(false) }
    var showDoneMaterials by remember(taskId) { mutableStateOf(false) }
    var showAddBot by remember(taskId) { mutableStateOf(false) }
    var showEditTaskDialog by remember(taskId) { mutableStateOf(false) }
    var showDeleteTaskDialog by remember(taskId) { mutableStateOf(false) }
    var deleteTaskBusy by remember(taskId) { mutableStateOf(false) }
    var detailSection by remember(taskId) { mutableStateOf(0) } // 0 Bot与背包 / 1 日志 / 2 材料 / 3 参数
    var logsState by remember(taskId) { mutableStateOf<UiState<MapArtLogsResponse>>(UiState.Loading) }
    var logsErr by remember(taskId) { mutableStateOf<String?>(null) }
    var inventoryState by remember(taskId) { mutableStateOf<UiState<MapArtBotInventory>>(UiState.Loading) }
    var inventoryErr by remember(taskId) { mutableStateOf<String?>(null) }
    var toastMsg by remember(taskId) { mutableStateOf<String?>(null) }
    var toastTone by remember(taskId) { mutableStateOf(NoticeTone.Success) }
    val scope = rememberCoroutineScope()

    fun showToast(msg: String, tone: NoticeTone = NoticeTone.Success) {
        toastMsg = msg
        toastTone = tone
    }

    LaunchedEffect(taskId, reload, autoTick) {
        if (summaryState !is UiState.Success) summaryState = UiState.Loading
        summaryBusy = true
        val r = withContext(Dispatchers.IO) {
            when (val resp = ApiClient.mapArtSummaryRaw(session.baseUrl, session.token, taskId)) {
                is ApiResult.Ok -> {
                    val parsed = runCatching { parseMapArtSummary(JSONObject(resp.data)) }.getOrNull()
                    if (parsed != null) {
                        AppCache.put(summaryKey, resp.data)
                        Triple(parsed, AppCache.savedAt(summaryKey), null)
                    } else {
                        Triple(null, 0L, ApiResult.Err("数据解析失败"))
                    }
                }
                is ApiResult.Err -> Triple(null, 0L, resp)
            }
        }
        summaryBusy = false
        val (parsed, savedTs, err) = r
        when {
            parsed != null -> {
                summaryState = UiState.Success(parsed)
                summaryCacheShown = false
                summaryCacheAt = savedTs
                summaryErr = null
            }
            err != null -> {
                if (err.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (summaryState is UiState.Success) summaryErr = err.message
                else summaryState = UiState.Error(err.message)
            }
        }
    }

    LaunchedEffect(taskId, previewReload) {
        if (previewState !is UiState.Success) previewState = UiState.Loading
        previewBusy = true
        val r = withContext(Dispatchers.IO) {
            when (val resp = ApiClient.mapArtPreviewRaw(session.baseUrl, session.token, taskId)) {
                is ApiResult.Ok -> {
                    val parsed = runCatching { parseMapArtPreview(JSONObject(resp.data)) }.getOrNull()
                    if (parsed != null) {
                        AppCache.put(previewKey, resp.data)
                        Triple(parsed, AppCache.savedAt(previewKey), null)
                    } else {
                        Triple(null, 0L, ApiResult.Err("数据解析失败"))
                    }
                }
                is ApiResult.Err -> Triple(null, 0L, resp)
            }
        }
        previewBusy = false
        val (parsed, savedTs, err) = r
        when {
            parsed != null -> {
                previewState = UiState.Success(parsed)
                previewCacheShown = false
                previewCacheAt = savedTs
                previewErr = null
            }
            err != null -> {
                if (err.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (previewState is UiState.Success) previewErr = err.message
                else previewState = UiState.Error(err.message)
            }
        }
    }

    // v0.4.0 A4：仅在任务运行态接入版本号驱动刷新（1.5s 轻量检查 + 30s 兜底）；非运行态停止自动刷新避免误导
    val currentStatus = (summaryState as? UiState.Success)?.data?.status?.lowercase().orEmpty()
    val isTaskRunning = currentStatus == "running"
    if (isTaskRunning) {
        ContentRevisionEffect(session, part = "map_art", onUnauthorized = onUnauthorized) { autoTick += 1 }
    }
    val appForeground = rememberAppForeground()
    LaunchedEffect(taskId, isTaskRunning, appForeground) {
        if (!isTaskRunning || !appForeground) return@LaunchedEffect
        while (true) {
            delay(30_000)
            autoTick += 1
        }
    }

    LaunchedEffect(taskId, reload, autoTick) {
        if (logsState !is UiState.Success) logsState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { ApiClient.mapArtLogs(session.baseUrl, session.token, taskId) }) {
            is ApiResult.Ok -> { logsState = UiState.Success(r.data); logsErr = null }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (logsState is UiState.Success) logsErr = r.message
                else logsState = UiState.Error(r.message)
            }
        }
    }

    LaunchedEffect(taskId, reload, autoTick) {
        if (inventoryState !is UiState.Success) inventoryState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { ApiClient.mapArtBotInventory(session.baseUrl, session.token, taskId) }) {
            is ApiResult.Ok -> { inventoryState = UiState.Success(r.data); inventoryErr = null }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (inventoryState is UiState.Success) inventoryErr = r.message
                else inventoryState = UiState.Error(r.message)
            }
        }
    }

    val doControl: (String) -> Unit = { action ->
        if (!busy) {
            busy = true
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.control(session.baseUrl, session.token, taskId, action)
                }
                busy = false
                when (r) {
                    is ApiResult.Ok -> {
                        showToast(r.data.message.ifBlank { "操作成功" })
                        reload += 1
                        previewReload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else showToast("操作失败：${r.message}", NoticeTone.Danger)
                    }
                }
            }
        }
    }

    val doManageBot: (String, String) -> Unit = { action, botId ->
        if (!botBusy) {
            botBusy = true
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.mapArtManageBot(session.baseUrl, session.token, taskId, action, botId)
                }
                botBusy = false
                when (r) {
                    is ApiResult.Ok -> {
                        showToast(r.data.message.ifBlank { if (action == "add") "Bot 已添加" else "Bot 已移除" })
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else showToast("Bot 操作失败：${r.message}", NoticeTone.Danger)
                    }
                }
            }
        }
    }

    confirmAction?.let { action ->
        val isRestartClear = action == "start_clear"
        val isContinue = action == "start" || action == "resume"
        AlertDialog(
            onDismissRequest = { confirmAction = null },
            title = {
                Text(
                    when {
                        action == "stop" -> "确认停止任务？"
                        isRestartClear -> "确认重新启动（断点续建）？"
                        else -> "确认继续建造 / 补建缺漏？"
                    },
                )
            },
            text = {
                Text(
                    when {
                        action == "stop" -> "停止后任务将变为「已取消」，之后可从当前进度重新启动。"
                        isRestartClear -> "将保留已放置进度并重新启动建造校验与补建（不会清空已建方块）。"
                        else -> "将从当前进度继续建造并补建缺漏方块（断点续建）。"
                    },
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    confirmAction = null
                    doControl(if (isRestartClear) "start" else action)
                }) {
                    Text(
                        when {
                            action == "stop" -> "确认停止"
                            isRestartClear -> "确认启动"
                            isContinue -> "确认继续"
                            else -> "确认"
                        },
                        color = if (action == "stop") VmColors.Danger else VmColors.AccentDeep,
                        fontWeight = FontWeight.SemiBold,
                    )
                }
            },
            dismissButton = { TextButton(onClick = { confirmAction = null }) { Text("取消") } },
        )
    }

    val rmBot = removeBotTarget
    if (rmBot != null) {
        AlertDialog(
            onDismissRequest = { removeBotTarget = null },
            title = { Text("移除建造 Bot？") },
            text = { Text("确认将「${rmBot.botName.ifBlank { rmBot.botId }}」从本任务中移除？") },
            confirmButton = {
                TextButton(onClick = {
                    removeBotTarget = null
                    doManageBot("remove", rmBot.botId)
                }) {
                    Text("确认移除", color = VmColors.Danger)
                }
            },
            dismissButton = { TextButton(onClick = { removeBotTarget = null }) { Text("取消") } },
        )
    }

    if (showAddBot) {
        AddBotDialog(
            existingIds = (summaryState as? UiState.Success)?.data?.bots?.map { it.botId }?.toSet() ?: emptySet(),
            session = session,
            onDismiss = { showAddBot = false },
            onPick = { id -> showAddBot = false; doManageBot("add", id) },
            onUnauthorized = onUnauthorized,
        )
    }

    val summaryData = (summaryState as? UiState.Success)?.data
    val previewData = (previewState as? UiState.Success)?.data

    if (showFullscreenPreview && summaryData != null && previewData != null) {
        MapArtFullscreenPreviewDialog(
            preview = previewData,
            summary = summaryData,
            onDismiss = { showFullscreenPreview = false },
        )
    }

    if (showEditTaskDialog && summaryData != null) {
        EditTaskDialog(
            session = session,
            taskId = taskId,
            initialName = summaryData.name,
            initialOriginX = summaryData.originX,
            initialOriginY = summaryData.originY,
            initialOriginZ = summaryData.originZ,
            onDismiss = { showEditTaskDialog = false },
            onSaved = {
                showEditTaskDialog = false
                reload += 1
                showToast("任务信息已保存")
            },
            onUnauthorized = onUnauthorized,
        )
    }

    if (showDeleteTaskDialog && summaryData != null) {
        AlertDialog(
            onDismissRequest = { if (!deleteTaskBusy) showDeleteTaskDialog = false },
            title = { Text("确认删除任务？") },
            text = { Text("将永久删除任务「${summaryData.name.ifBlank { "未命名任务" }}」及其补货配置，删除后无法恢复。") },
            confirmButton = {
                TextButton(
                    enabled = !deleteTaskBusy,
                    onClick = {
                        if (!deleteTaskBusy) {
                            deleteTaskBusy = true
                            scope.launch {
                                val r = withContext(Dispatchers.IO) {
                                    MapArtSupplyApi.deleteTask(session.baseUrl, session.token, taskId)
                                }
                                deleteTaskBusy = false
                                when (r) {
                                    is ApiResult.Ok -> { showDeleteTaskDialog = false; onBack() }
                                    is ApiResult.Err -> {
                                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                                        else showToast("删除失败：${r.message}", NoticeTone.Danger)
                                    }
                                }
                            }
                        }
                    },
                ) { Text(if (deleteTaskBusy) "删除中…" else "确认删除", color = VmColors.Danger, fontWeight = FontWeight.SemiBold) }
            },
            dismissButton = {
                TextButton(enabled = !deleteTaskBusy, onClick = { showDeleteTaskDialog = false }) { Text("取消") }
            },
        )
    }

    Box(Modifier.fillMaxSize().background(VmColors.Bg).navigationBarsPadding()) {
        Column(Modifier.fillMaxSize()) {
            // 固定紧凑顶部 Header（任务名 + 可复制短 ID + 状态徽章 + 刷新 + ⋯ 菜单收纳高危操作）
            Row(
                Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                RoundIconButton(R.drawable.ic_arrow_back, "返回", onBack, size = 34.dp)
                Spacer(Modifier.width(8.dp))
                Column(Modifier.weight(1f).padding(end = 6.dp)) {
                    Text(
                        summaryData?.name?.ifBlank { "地图画建造" } ?: "地图画建造",
                        fontSize = 17.sp,
                        fontWeight = FontWeight.Bold,
                        color = VmColors.Ink,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier
                            .clip(RoundedCornerShape(6.dp))
                            .clickable { copyToClipboard(context, "任务 ID", taskId) },
                    ) {
                        Text(shortId(taskId), fontSize = 11.sp, color = VmColors.Muted, maxLines = 1)
                        Spacer(Modifier.width(3.dp))
                        Icon(
                            painter = painterResource(R.drawable.ic_copy),
                            contentDescription = "复制任务 ID",
                            tint = VmColors.Muted,
                            modifier = Modifier.size(11.dp),
                        )
                    }
                }
                if (summaryData != null) {
                    val c = mapStatusColors(summaryData.status)
                    StatusChip(mapStatusLabel(summaryData.status), c.fg, c.bg)
                    Spacer(Modifier.width(5.dp))
                }
                RoundIconButton(R.drawable.ic_refresh, "刷新", onClick = { reload += 1; previewReload += 1 }, size = 34.dp)
                Spacer(Modifier.width(4.dp))
                Box {
                    RoundIconButton(R.drawable.ic_more_vert, "更多操作", onClick = { showHeaderMenu = true }, size = 34.dp)
                    DropdownMenu(expanded = showHeaderMenu, onDismissRequest = { showHeaderMenu = false }) {
                        DropdownMenuItem(
                            text = { Text("刷新任务与预览") },
                            onClick = { showHeaderMenu = false; reload += 1; previewReload += 1 },
                        )
                        if (previewData != null && previewData.runs.isNotEmpty()) {
                            DropdownMenuItem(
                                text = { Text("全屏查看 2D 预览") },
                                onClick = { showHeaderMenu = false; showFullscreenPreview = true },
                            )
                        }
                        DropdownMenuItem(
                            text = { Text("补货配置") },
                            onClick = { showHeaderMenu = false; onOpenSupply() },
                        )
                        val editBlocked = summaryData == null ||
                            summaryData.status.lowercase() in setOf("running", "paused", "completed")
                        DropdownMenuItem(
                            text = {
                                Column {
                                    Text("编辑任务")
                                    if (editBlocked) {
                                        Text("运行中 / 已暂停 / 已完成不可编辑", fontSize = 10.sp, color = VmColors.Muted)
                                    }
                                }
                            },
                            enabled = !editBlocked,
                            onClick = { showHeaderMenu = false; showEditTaskDialog = true },
                        )
                        val deleteBlocked = summaryData == null ||
                            summaryData.status.lowercase() !in setOf("draft", "cancelled", "canceled", "completed")
                        DropdownMenuItem(
                            text = {
                                Column {
                                    Text("删除任务", color = if (deleteBlocked) VmColors.Muted else VmColors.Danger)
                                    if (deleteBlocked) {
                                        Text("仅草稿 / 已取消 / 已完成可删除", fontSize = 10.sp, color = VmColors.Muted)
                                    }
                                }
                            },
                            enabled = !deleteBlocked,
                            onClick = { showHeaderMenu = false; showDeleteTaskDialog = true },
                        )
                        val st = summaryData?.status?.lowercase().orEmpty()
                        val canRestartTask = summaryData != null && (
                            st in setOf("draft", "pending", "failed", "cancelled") ||
                                (st == "completed" && summaryData.placed < summaryData.total)
                            )
                        if (canRestartTask) {
                            DropdownMenuItem(
                                text = { Text(if (st == "draft" || st == "pending") "开始建造" else "重新启动（断点续建）") },
                                enabled = !busy,
                                onClick = { showHeaderMenu = false; confirmAction = "start_clear" },
                            )
                        }
                    }
                }
            }

            Column(
                Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 14.dp)
                    .padding(bottom = 20.dp),
            ) {
                if (summaryCacheShown || previewCacheShown || summaryErr != null || previewErr != null) {
                    CacheBanner(
                        savedAt = if (summaryCacheShown) summaryCacheAt else previewCacheAt,
                        updating = summaryBusy || previewBusy,
                        error = summaryErr ?: previewErr,
                    )
                }

                when (val s = summaryState) {
                    is UiState.Loading -> LoadingView()
                    is UiState.Error -> {
                        ErrorView(s.message, onRetry = { reload += 1 })
                        Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                            OutlinedPillButton("返回任务列表", onClick = onBack)
                        }
                    }
                    is UiState.Success -> {
                        val sum = s.data
                        val stLower = sum.status.lowercase()
                        val isRunningNow = stLower == "running"

                        // 独立标题与参数栏在画布上方，零叠字重叠
                        Row(
                            Modifier.fillMaxWidth().padding(horizontal = 2.dp, vertical = 4.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text("2D 实时预览", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink, modifier = Modifier.weight(1f))
                            Text(
                                if (previewData != null && previewData.width > 0) "${previewData.width} × ${previewData.height}" else "${sum.sizeX} × ${sum.sizeZ}",
                                fontSize = 11.sp,
                                color = VmColors.Muted,
                            )
                        }
                        PreviewCard(
                            previewState = previewState,
                            summary = sum,
                            onRetry = { previewReload += 1 },
                            onOpenFullscreen = { showFullscreenPreview = true },
                        )
                        // 外置图例（画布外侧下方）
                        Row(
                            Modifier.fillMaxWidth().padding(horizontal = 4.dp, vertical = 5.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                        ) {
                            LegendItem(Color(0xFF7FB08A), "扫描带")
                            LegendItem(Color(0xFFFFB08C), "Bot 位置")
                            Spacer(Modifier.weight(1f))
                            Text("点击画布或按钮全屏缩放", fontSize = 10.sp, color = VmColors.Muted)
                        }

                        // 一句话可读错误摘要 + 可折叠原始诊断码 + 快捷出口
                        val diagSummary = mapDiagnosticSummary(sum.errorMessage, sum.pauseReason, sum.placed, sum.total)
                        if (diagSummary.isNotBlank()) {
                            val isErrTone = sum.errorMessage.isNotBlank() || stLower == "failed"
                            val bg = if (isErrTone) VmColors.DangerBg else VmColors.WarningBg
                            val fg = if (isErrTone) VmColors.Danger else VmColors.Warning
                            Column(
                                Modifier
                                    .fillMaxWidth()
                                    .padding(bottom = 8.dp)
                                    .clip(RoundedCornerShape(14.dp))
                                    .background(bg)
                                    .border(1.dp, fg.copy(alpha = 0.22f), RoundedCornerShape(14.dp))
                                    .padding(10.dp),
                            ) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Icon(
                                        painter = painterResource(R.drawable.ic_warning),
                                        contentDescription = null,
                                        tint = fg,
                                        modifier = Modifier.size(16.dp),
                                    )
                                    Spacer(Modifier.width(6.dp))
                                    Text(
                                        diagSummary,
                                        fontSize = 12.sp,
                                        fontWeight = FontWeight.SemiBold,
                                        color = fg,
                                        modifier = Modifier.weight(1f),
                                    )
                                }
                                Row(
                                    Modifier.fillMaxWidth().padding(top = 6.dp),
                                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    if (!isRunningNow && sum.placed < sum.total) {
                                        Text(
                                            "重试校验 / 补建",
                                            fontSize = 11.sp,
                                            fontWeight = FontWeight.SemiBold,
                                            color = VmColors.AccentDeep,
                                            modifier = Modifier
                                                .clip(RoundedCornerShape(8.dp))
                                                .background(VmColors.Elev)
                                                .clickable { confirmAction = if (stLower == "paused") "resume" else "start" }
                                                .padding(horizontal = 8.dp, vertical = 4.dp),
                                        )
                                    }
                                    val firstBot = sum.bots.firstOrNull()
                                    if (firstBot != null) {
                                        Text(
                                            "查看 Bot 日志",
                                            fontSize = 11.sp,
                                            fontWeight = FontWeight.Medium,
                                            color = fg,
                                            modifier = Modifier
                                                .clip(RoundedCornerShape(8.dp))
                                                .border(1.dp, fg.copy(alpha = 0.35f), RoundedCornerShape(8.dp))
                                                .clickable { onOpenBot(firstBot.botId, 0) }
                                                .padding(horizontal = 8.dp, vertical = 4.dp),
                                        )
                                    }
                                    Spacer(Modifier.weight(1f))
                                    if (sum.errorMessage.isNotBlank() || !sum.pauseReason.isNullOrBlank()) {
                                        Text(
                                            if (diagExpanded) "收起详情" else "诊断码",
                                            fontSize = 11.sp,
                                            color = VmColors.Muted,
                                            modifier = Modifier.clickable { diagExpanded = !diagExpanded }.padding(4.dp),
                                        )
                                    }
                                }
                                if (diagExpanded) {
                                    val rawDiag = listOfNotNull(
                                        sum.pauseReason?.takeIf { it.isNotBlank() }?.let { "暂停原因：$it" },
                                        sum.errorMessage.takeIf { it.isNotBlank() }?.let { "原始错误：$it" },
                                    ).joinToString("\n")
                                    Text(
                                        rawDiag,
                                        fontSize = 10.sp,
                                        fontFamily = FontFamily.Monospace,
                                        color = VmColors.Sec,
                                        modifier = Modifier
                                            .fillMaxWidth()
                                            .padding(top = 6.dp)
                                            .clip(RoundedCornerShape(8.dp))
                                            .background(VmColors.Elev)
                                            .padding(8.dp),
                                    )
                                }
                            }
                        }

                        ProgressCard(
                            s = sum,
                            busy = busy,
                            onAction = doControl,
                            onRequestConfirm = { confirmAction = it },
                        )

                        Spacer(Modifier.height(10.dp))
                        VmSegmentedControl(
                            options = listOf("Bot", "日志", "材料", "参数"),
                            selectedIndex = detailSection,
                            onSelect = { detailSection = it },
                        )
                        Spacer(Modifier.height(8.dp))

                        when (detailSection) {
                            0 -> {
                                val st = sum.status.lowercase()
                                val printerRunning = st == "running" && sum.buildMode.lowercase() == "printer"
                                val canEditBots = st != "completed" && !printerRunning
                                SectionTitle(
                                    title = "建造 Bot（${sum.bots.size}）",
                                    actionLabel = if (canEditBots) "＋ 添加 Bot" else null,
                                    onAction = if (canEditBots) ({ showAddBot = true }) else null,
                                    modifier = Modifier.padding(top = 2.dp, bottom = 4.dp),
                                )
                                if (printerRunning) {
                                    Text(
                                        "打印机模式运行中暂不支持增删 Bot，如需调整请先停止任务",
                                        fontSize = 11.sp,
                                        color = VmColors.Warning,
                                        modifier = Modifier.padding(bottom = 6.dp),
                                    )
                                }
                                if (sum.bots.isEmpty()) {
                                    VmCard(padding = 12.dp, corner = 14.dp) {
                                        Text("尚未分配建造 Bot", fontSize = 12.sp, color = VmColors.Muted)
                                    }
                                } else {
                                    sum.bots.forEach { bot ->
                                        BotRow(
                                            bot = bot,
                                            canRemove = canEditBots,
                                            onOpenBot = { onOpenBot(bot.botId, 0) },
                                            onRequestRemove = { removeBotTarget = bot },
                                        )
                                    }
                                }
                                SectionTitle("Bot 背包", modifier = Modifier.padding(top = 8.dp, bottom = 4.dp))
                                BotInventorySection(state = inventoryState, error = inventoryErr)
                            }
                            1 -> LogsSection(state = logsState, error = logsErr)
                            2 -> {
                                if (sum.materials.isEmpty()) {
                                    VmCard(padding = 12.dp, corner = 14.dp) {
                                        Text("暂无材料统计数据", fontSize = 12.sp, color = VmColors.Muted)
                                    }
                                } else {
                                    val incomplete = sum.materials.filter { it.placed < it.required }
                                        .sortedByDescending { it.required - it.placed }
                                    val completed = sum.materials.filter { it.placed >= it.required }

                                    if (incomplete.isNotEmpty()) {
                                        SectionTitle(
                                            "待补材料（${incomplete.size}）",
                                            modifier = Modifier.padding(top = 2.dp, bottom = 4.dp),
                                        )
                                        VmCard(padding = 12.dp, corner = 16.dp) {
                                            incomplete.forEachIndexed { idx, m ->
                                                MaterialRow(m, completed = false)
                                                if (idx < incomplete.lastIndex) ThinDivider(Modifier.padding(vertical = 4.dp))
                                            }
                                        }
                                    }
                                    if (completed.isNotEmpty()) {
                                        Spacer(Modifier.height(8.dp))
                                        VmExpandableCard(
                                            title = "已完成材料（${completed.size}）",
                                            subtitle = if (incomplete.isEmpty()) "全部材料均已放置完毕" else "默认折叠，点击查看",
                                            expanded = showDoneMaterials || incomplete.isEmpty(),
                                            onToggle = { showDoneMaterials = !showDoneMaterials },
                                        ) {
                                            completed.forEachIndexed { idx, m ->
                                                MaterialRow(m, completed = true)
                                                if (idx < completed.lastIndex) ThinDivider(Modifier.padding(vertical = 3.dp))
                                            }
                                        }
                                    }
                                }
                            }
                            3 -> {
                                val timeLabel = when (stLower) {
                                    "completed" -> "完成于"
                                    "failed", "error" -> "中断于"
                                    "paused", "cancelled", "canceled" -> "暂停/结束于"
                                    else -> "结束于"
                                }
                                VmCard(padding = 12.dp, corner = 16.dp) {
                                    InfoRow(
                                        "任务 ID",
                                        shortId(sum.taskId),
                                        maxLines = 1,
                                        onCopy = { copyToClipboard(context, "任务 ID", sum.taskId) },
                                    )
                                    ThinDivider()
                                    InfoRow("朝向", rotationLabel(sum.rotation))
                                    ThinDivider()
                                    InfoRow("原点坐标", "(${formatCoord(sum.originX)}, ${formatCoord(sum.originY)}, ${formatCoord(sum.originZ)})")
                                    ThinDivider()
                                    InfoRow("开始时间", formatTime(sum.startedAt))
                                    ThinDivider()
                                    InfoRow(timeLabel, formatTime(sum.completedAt.ifBlank { if (!isRunningNow) sum.updatedAt else "" }))
                                    if (sum.bands.isNotEmpty()) {
                                        val b = sum.bands.first()
                                        ThinDivider()
                                        InfoRow("当前扫描带", "${formatBandRange(b.x0, b.z0, b.x1, b.z1)}（${b.x1 - b.x0 + 1}×${b.z1 - b.z0 + 1}）")
                                    }
                                    ThinDivider()
                                    InfoRow(
                                        "轮询状态",
                                        if (isRunningNow) "版本变化自动刷新（30s 兜底）· 上次 ${formatTime(sum.updatedAt)}"
                                        else "已暂停轮询（下拉或点击手动刷新）",
                                    )
                                }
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

@Composable
private fun LegendItem(color: Color, label: String) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(8.dp).clip(CircleShape).background(color))
        Spacer(Modifier.width(4.dp))
        Text(label, fontSize = 11.sp, color = VmColors.Sec)
    }
}

@Composable
private fun PreviewCard(
    previewState: UiState<MapArtPreview>,
    summary: MapArtSummary,
    onRetry: () -> Unit,
    onOpenFullscreen: () -> Unit,
) {
    val shape = RoundedCornerShape(18.dp)
    Box(Modifier.fillMaxWidth().height(210.dp).clip(shape).background(VmColors.DarkPreview)) {
        when (previewState) {
            is UiState.Loading -> CircularProgressIndicator(
                color = VmColors.White,
                strokeWidth = 3.dp,
                modifier = Modifier.align(Alignment.Center),
            )
            is UiState.Error -> Column(
                Modifier.align(Alignment.Center).padding(20.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text("预览加载失败：${previewState.message}", fontSize = 12.sp, color = Color.White.copy(alpha = 0.85f))
                Spacer(Modifier.height(8.dp))
                SoftPillButton("重试预览", onClick = onRetry, fg = VmColors.White, bg = VmColors.Accent)
            }
            is UiState.Success -> {
                val p = previewState.data
                if (p.gridW <= 0 || p.gridH <= 0 || p.runs.isEmpty()) {
                    Text("暂无预览数据", fontSize = 13.sp, color = Color.White.copy(alpha = 0.8f), modifier = Modifier.align(Alignment.Center))
                } else {
                    MapArtPreviewCanvas(
                        preview = p,
                        summary = summary,
                        modifier = Modifier.fillMaxSize(),
                        interactive = false,
                        onOpenFullscreen = onOpenFullscreen,
                    )
                }
            }
        }
    }
}

@Composable
private fun ProgressCard(
    s: MapArtSummary,
    busy: Boolean,
    onAction: (String) -> Unit,
    onRequestConfirm: (String) -> Unit,
) {
    val st = s.status.lowercase()
    val isRunning = st == "running"
    val isFailed = st == "failed" || st == "error"
    val hasProgress = s.placed > 0L && s.placed < s.total
    val doneFraction = (s.percent / 100.0).toFloat().coerceIn(0f, 1f)
    val errTail = if (isFailed && doneFraction < 1f) (1f - doneFraction) else 0f
    val netEta = if ((s.netEtaSeconds ?: 0L) > 0L) s.netEtaSeconds else s.etaSeconds

    VmCard(padding = 14.dp, corner = 18.dp) {
        Row(verticalAlignment = Alignment.Bottom) {
            Text(
                formatPercent(s.percent),
                fontSize = 32.sp,
                fontWeight = FontWeight.Bold,
                color = if (isFailed) VmColors.Danger else VmColors.Ink,
                modifier = Modifier.weight(1f),
            )
            Column(horizontalAlignment = Alignment.End) {
                Text("${formatInt(s.placed)} / ${formatInt(s.total)} 块", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                Text("已校验 ${formatInt(s.verified)} · ${s.bots.count { it.state == "building" }} Bot 建造中", fontSize = 10.sp, color = VmColors.Muted)
            }
        }
        Spacer(Modifier.height(7.dp))
        VmProgressBar(
            progress = doneFraction,
            height = 7.dp,
            color = if (st == "completed") VmColors.Success else VmColors.Accent,
            errorTailFraction = errTail,
        )

        Spacer(Modifier.height(10.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            MiniMetricTile(Modifier.weight(1f), "已耗时", formatElapsed(s.elapsedSeconds))
            MiniMetricTile(Modifier.weight(1f), "当前速率", formatRate(s.netRate))
            MiniMetricTile(Modifier.weight(1f), "平均速率", formatRate(s.avgRate))
        }
        Spacer(Modifier.height(6.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            if (isRunning) {
                MiniMetricTile(Modifier.weight(1f), "预计剩余", formatEta(netEta))
            } else {
                val missing = (s.total - s.placed).coerceAtLeast(0L)
                MiniMetricTile(Modifier.weight(1f), "尚缺方块", formatInt(missing))
            }
            MiniMetricTile(Modifier.weight(1f), "扫描带", "${s.bands.size}")
            MiniMetricTile(Modifier.weight(1f), "朝向", rotationLabel(s.rotation))
        }

        val canRestart = s.canRestart || isFailed || st == "cancelled" || st == "canceled" ||
            (st == "completed" && s.placed < s.total)
        when {
            st == "draft" || st == "pending" -> {
                Spacer(Modifier.height(10.dp))
                PillButton(
                    "开始建造",
                    onClick = { onAction("start") },
                    modifier = Modifier.fillMaxWidth(),
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !busy,
                    fontSize = 14,
                )
            }
            isRunning -> {
                Row(Modifier.fillMaxWidth().padding(top = 10.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    PillButton("暂停建造", onClick = { onAction("pause") }, modifier = Modifier.weight(1f), bg = VmColors.Ink, fg = VmColors.White, enabled = !busy, fontSize = 13)
                    SoftPillButton("停止", onClick = { onRequestConfirm("stop") }, modifier = Modifier.weight(0.55f), fg = VmColors.Danger, bg = VmColors.DangerBg, enabled = !busy, fontSize = 13)
                }
            }
            st == "paused" -> {
                Row(Modifier.fillMaxWidth().padding(top = 10.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    PillButton(
                        if (hasProgress) "继续建造 / 补建缺漏" else "继续建造",
                        onClick = { onAction("resume") },
                        modifier = Modifier.weight(1f),
                        bg = VmColors.Accent,
                        fg = VmColors.White,
                        enabled = !busy,
                        fontSize = 13,
                    )
                    SoftPillButton("停止", onClick = { onRequestConfirm("stop") }, modifier = Modifier.weight(0.5f), fg = VmColors.Danger, bg = VmColors.DangerBg, enabled = !busy, fontSize = 13)
                }
            }
            canRestart -> {
                Spacer(Modifier.height(10.dp))
                PillButton(
                    if (hasProgress) "继续建造 / 补建缺漏" else "开始建造",
                    onClick = { onRequestConfirm("start") },
                    modifier = Modifier.fillMaxWidth(),
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !busy,
                    fontSize = 13,
                )
            }
            st == "completed" -> Text(
                "任务已全部完成",
                fontSize = 12.sp,
                fontWeight = FontWeight.Medium,
                color = VmColors.Success,
                modifier = Modifier.padding(top = 8.dp),
            )
            else -> Text(
                "当前状态（${mapStatusLabel(s.status)}）不支持控制操作",
                fontSize = 12.sp,
                color = VmColors.Muted,
                modifier = Modifier.padding(top = 8.dp),
            )
        }
    }
}

@Composable
private fun MiniMetricTile(modifier: Modifier = Modifier, label: String, value: String) {
    Column(
        modifier
            .clip(RoundedCornerShape(10.dp))
            .background(VmColors.Elev)
            .border(1.dp, VmColors.BorderSubtle, RoundedCornerShape(10.dp))
            .padding(horizontal = 8.dp, vertical = 6.dp),
    ) {
        Text(label, fontSize = 10.sp, color = VmColors.Muted, maxLines = 1)
        Spacer(Modifier.height(1.dp))
        Text(value, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun BotRow(
    bot: MapArtBot,
    canRemove: Boolean,
    onOpenBot: () -> Unit,
    onRequestRemove: () -> Unit,
) {
    var menuOpen by remember(bot.botId) { mutableStateOf(false) }
    VmCard(
        padding = 11.dp,
        corner = 14.dp,
        modifier = Modifier.padding(bottom = 7.dp),
        onClick = onOpenBot,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                bot.botName.ifBlank { shortId(bot.botId) },
                fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold,
                color = VmColors.Ink,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            val bsColors = when (bot.state.lowercase()) {
                "building", "placing", "running", "completed" -> StatusColors(VmColors.Success, VmColors.SuccessBg)
                "restocking", "returning", "moving", "waiting", "paused", "recovering", "reconnecting", "sleeping" ->
                    StatusColors(VmColors.Warning, VmColors.WarningBg)
                "error", "failed", "crash", "crashed" -> StatusColors(VmColors.Danger, VmColors.DangerBg)
                else -> StatusColors(VmColors.Muted, VmColors.Elev)
            }
            StatusChip(botStateLabel(bot.state), bsColors.fg, bsColors.bg)
            if (canRemove) {
                Box {
                    Box(
                        Modifier.size(30.dp).clip(CircleShape).clickable { menuOpen = true },
                        contentAlignment = Alignment.Center,
                    ) {
                        Icon(
                            painter = painterResource(R.drawable.ic_more_vert),
                            contentDescription = "Bot 操作",
                            tint = VmColors.Muted,
                            modifier = Modifier.size(16.dp),
                        )
                    }
                    DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                        DropdownMenuItem(
                            text = { Text("查看 Bot 详情") },
                            onClick = { menuOpen = false; onOpenBot() },
                        )
                        DropdownMenuItem(
                            text = { Text("从任务移除", color = VmColors.Danger) },
                            onClick = { menuOpen = false; onRequestRemove() },
                        )
                    }
                }
            }
        }
        val bx = bot.x
        val by = bot.y
        val bz = bot.z
        val posText = if (bx != null && by != null && bz != null) {
            "位置 ${formatCoord(bx)}, ${formatCoord(by)}, ${formatCoord(bz)}"
        } else {
            "位置 —"
        }
        val bandText = bot.band?.takeIf { it.size >= 4 }?.let {
            " · ${formatBandRange(it[0], it[1], it[2], it[3])}"
        } ?: ""
        Text(
            "$posText · ${formatRate(bot.rate)}$bandText",
            fontSize = 11.sp,
            color = VmColors.Muted,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(top = 3.dp),
        )
    }
}

@Composable
private fun LogsSection(state: UiState<MapArtLogsResponse>, error: String?) {
    Column(Modifier.fillMaxWidth()) {
        if (!error.isNullOrBlank()) {
            VmNoticeBanner("日志更新失败：$error", tone = NoticeTone.Warning, modifier = Modifier.padding(bottom = 6.dp))
        }
        when (state) {
            is UiState.Loading -> Text("日志加载中…", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(vertical = 8.dp))
            is UiState.Error -> VmNoticeBanner("日志加载失败：${state.message}", tone = NoticeTone.Danger)
            is UiState.Success -> {
                val logs = state.data.logs.takeLast(120)
                if (logs.isEmpty()) {
                    // 空态折叠为紧凑单行
                    VmCard(padding = 12.dp, corner = 14.dp) {
                        Text("暂无实时日志", fontSize = 12.sp, color = VmColors.Muted)
                    }
                } else {
                    Box(
                        Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(14.dp))
                            .background(Color(0xFF141413))
                            .padding(10.dp),
                    ) {
                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            logs.forEach { e -> LogRow(e) }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun LogRow(e: MapArtLogEntry) {
    val lv = e.level.lowercase()
    val color = when {
        lv.contains("err") || lv.contains("fail") -> Color(0xFFE0665A)
        lv.contains("warn") -> Color(0xFFC9A05C)
        else -> Color(0xFFF5F3EC)
    }
    Column(Modifier.fillMaxWidth()) {
        Text(
            "${formatClockTime(e.ts)} · ${e.botName.ifBlank { "系统" }} · ${e.level.ifBlank { "info" }}",
            fontSize = 10.sp,
            color = Color(0xFF8A877D),
            fontFamily = FontFamily.Monospace,
        )
        Text(e.message, fontSize = 11.sp, lineHeight = 16.sp, color = color, fontFamily = FontFamily.Monospace)
    }
}

@Composable
private fun BotInventorySection(state: UiState<MapArtBotInventory>, error: String?) {
    Column(Modifier.fillMaxWidth()) {
        if (!error.isNullOrBlank()) {
            VmNoticeBanner("背包更新失败：$error", tone = NoticeTone.Warning, modifier = Modifier.padding(bottom = 6.dp))
        }
        when (state) {
            is UiState.Loading -> Text("背包加载中…", fontSize = 12.sp, color = VmColors.Muted)
            is UiState.Error -> VmNoticeBanner("背包加载失败：${state.message}", tone = NoticeTone.Danger)
            is UiState.Success -> {
                if (state.data.bots.isEmpty()) {
                    // 空态折叠为紧凑单行
                    VmCard(padding = 12.dp, corner = 14.dp) {
                        Text("暂无 Bot 背包数据", fontSize = 12.sp, color = VmColors.Muted)
                    }
                } else {
                    state.data.bots.forEach { b ->
                        val usedSlots = (b.totalSlots - b.emptySlots).coerceAtLeast(0)
                        VmCard(padding = 11.dp, corner = 14.dp, modifier = Modifier.padding(bottom = 7.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(
                                    b.botName.ifBlank { shortId(b.botId) },
                                    fontSize = 14.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    color = VmColors.Ink,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f),
                                )
                                SmallTag("槽 $usedSlots/${b.totalSlots} · ${b.totalItems}件")
                            }
                            val extra = listOfNotNull(
                                b.health?.let { "生命 ${formatDecimal(it)}" },
                                b.food?.let { "饱食 ${formatDecimal(it)}" },
                            ).joinToString(" · ")
                            if (extra.isNotBlank()) Text(extra, fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 2.dp))
                            Spacer(Modifier.height(4.dp))
                            if (b.items.isEmpty()) {
                                Text("背包为空", fontSize = 11.sp, color = VmColors.Muted)
                            } else {
                                Text(
                                    b.items.sortedBy { it.slot ?: Int.MAX_VALUE }
                                        .joinToString(" · ") { "${itemNameZhFallback(it.name)} ×${it.count}" },
                                    fontSize = 12.sp,
                                    color = VmColors.Sec,
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun AddBotDialog(
    existingIds: Set<String>,
    session: Session,
    onDismiss: () -> Unit,
    onPick: (String) -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    var candidates by remember { mutableStateOf<List<MfBotItem>>(emptyList()) }
    LaunchedEffect(Unit) {
        when (val r = withContext(Dispatchers.IO) { ApiClient.fullBots(session.baseUrl, session.token) }) {
            // 后端 /api/build/map-art/tasks/{id}/bots 接收并匹配的是 bot_id（非 instance_id）
            is ApiResult.Ok -> candidates = r.data.items.filter { it.botId.isNotBlank() && it.botId !in existingIds }
            is ApiResult.Err -> {
                if (r.code == 401) {
                    onDismiss()
                    onUnauthorized("登录已过期，请重新登录")
                } else {
                    error = r.message
                }
            }
        }
        loading = false
    }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("添加建造 Bot") },
        text = {
            Column(Modifier.heightIn(max = 320.dp).verticalScroll(rememberScrollState())) {
                when {
                    loading -> Text("加载 Bot 列表…", fontSize = 13.sp, color = VmColors.Muted)
                    error != null -> VmNoticeBanner("加载失败：$error", tone = NoticeTone.Danger)
                    candidates.isEmpty() -> Text("没有可添加的 Bot（仅支持已分配 bot_id 的 Mineflayer / Rust 实例）", fontSize = 13.sp, color = VmColors.Muted)
                    else -> candidates.forEach { b ->
                        Row(
                            Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(10.dp))
                                .clickable { onPick(b.botId) }
                                .padding(horizontal = 6.dp, vertical = 10.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Column(Modifier.weight(1f)) {
                                Text(b.displayName.ifBlank { b.slug.ifBlank { b.botId } }, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                Text("${b.botId} · ${botEngineLabel(b.botEngine)}${if (b.online) " · 在线" else ""}", fontSize = 11.sp, color = VmColors.Muted, maxLines = 1)
                            }
                            Text("添加", fontSize = 13.sp, color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("关闭") } },
    )
}

@Composable
private fun MaterialRow(m: MapArtMaterial, completed: Boolean) {
    val shape = RoundedCornerShape(6.dp)
    val gap = (m.required - m.placed).coerceAtLeast(0L)
    val ratio = if (m.required > 0) (m.placed.toFloat() / m.required.toFloat()).coerceIn(0f, 1f) else 1f
    val labelName = m.displayName.takeIf { it.isNotBlank() && it != m.itemId } ?: itemNameZhFallback(m.itemId)

    Column(Modifier.fillMaxWidth().padding(vertical = 3.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(
                Modifier
                    .size(16.dp)
                    .clip(shape)
                    .background(parseHexColor(m.colorHex) ?: VmColors.Muted)
                    .border(1.dp, Color(0x33000000), shape),
            )
            Text(
                labelName,
                fontSize = 13.sp,
                fontWeight = if (completed) FontWeight.Normal else FontWeight.SemiBold,
                color = if (completed) VmColors.Muted else VmColors.Ink,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).padding(start = 8.dp, end = 6.dp),
            )
            if (gap > 0) {
                SmallTag("缺 ${formatInt(gap)}", fg = VmColors.Danger, bg = VmColors.DangerBg)
                Spacer(Modifier.width(6.dp))
            }
            Text(
                "${formatInt(m.placed)} / ${formatInt(m.required)}",
                fontSize = 11.sp,
                fontWeight = FontWeight.Medium,
                color = if (completed) VmColors.Success else VmColors.Sec,
                maxLines = 1,
            )
        }
        Spacer(Modifier.height(4.dp))
        VmProgressBar(
            progress = ratio,
            height = 4.dp,
            color = if (completed) VmColors.Success.copy(alpha = 0.7f) else VmColors.Accent,
            trackColor = VmColors.Track,
        )
    }
}

/**
 * v0.5.0 · 地图画「编辑任务」对话框：任务名称 + origin_x / origin_y / origin_z。
 * 仅非 running / completed 状态可从「⋯」菜单打开；保存成功后由调用方 reload += 1。
 */
@Composable
private fun EditTaskDialog(
    session: Session,
    taskId: String,
    initialName: String,
    initialOriginX: Double,
    initialOriginY: Double,
    initialOriginZ: Double,
    onDismiss: () -> Unit,
    onSaved: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var name by remember { mutableStateOf(initialName) }
    var ox by remember { mutableStateOf(kotlin.math.round(initialOriginX).toLong().toString()) }
    var oy by remember { mutableStateOf(kotlin.math.round(initialOriginY).toLong().toString()) }
    var oz by remember { mutableStateOf(kotlin.math.round(initialOriginZ).toLong().toString()) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    fun submit() {
        if (busy) return
        val nx = ox.trim().toIntOrNull()
        val ny = oy.trim().toIntOrNull()
        val nz = oz.trim().toIntOrNull()
        if (name.isBlank()) {
            error = "任务名称不能为空"
            return
        }
        if (nx == null || ny == null || nz == null) {
            error = "原点坐标必须是整数"
            return
        }
        busy = true
        error = null
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                MapArtSupplyApi.updateTask(
                    baseUrl = session.baseUrl,
                    token = session.token,
                    taskId = taskId,
                    name = name.trim(),
                    originX = nx,
                    originY = ny,
                    originZ = nz,
                )
            }
            busy = false
            when (r) {
                is ApiResult.Ok -> onSaved()
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else error = r.message
                }
            }
        }
    }

    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text("编辑任务") },
        text = {
            Column {
                Text(
                    "修改任务名称与原点坐标。修改原点会整体平移方块坐标并清空已放置进度。",
                    fontSize = 12.sp, color = VmColors.Muted,
                )
                Spacer(Modifier.height(8.dp))
                OutlinedTextField(
                    value = name,
                    onValueChange = { name = it },
                    label = { Text("任务名称", fontSize = 12.sp) },
                    singleLine = true,
                    textStyle = TextStyle(fontSize = 13.sp),
                    shape = RoundedCornerShape(12.dp),
                    colors = vmTextFieldColors(),
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(6.dp))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    OutlinedTextField(
                        value = ox,
                        onValueChange = { ox = it },
                        label = { Text("origin_x", fontSize = 12.sp) },
                        singleLine = true,
                        textStyle = TextStyle(fontSize = 13.sp),
                        shape = RoundedCornerShape(12.dp),
                        colors = vmTextFieldColors(),
                        modifier = Modifier.weight(1f),
                    )
                    OutlinedTextField(
                        value = oy,
                        onValueChange = { oy = it },
                        label = { Text("origin_y", fontSize = 12.sp) },
                        singleLine = true,
                        textStyle = TextStyle(fontSize = 13.sp),
                        shape = RoundedCornerShape(12.dp),
                        colors = vmTextFieldColors(),
                        modifier = Modifier.weight(1f),
                    )
                    OutlinedTextField(
                        value = oz,
                        onValueChange = { oz = it },
                        label = { Text("origin_z", fontSize = 12.sp) },
                        singleLine = true,
                        textStyle = TextStyle(fontSize = 13.sp),
                        shape = RoundedCornerShape(12.dp),
                        colors = vmTextFieldColors(),
                        modifier = Modifier.weight(1f),
                    )
                }
                if (!error.isNullOrBlank()) {
                    Text(error ?: "", fontSize = 12.sp, color = VmColors.Danger, modifier = Modifier.padding(top = 6.dp))
                }
            }
        },
        confirmButton = {
            TextButton(enabled = !busy, onClick = { submit() }) {
                Text(if (busy) "保存中…" else "保存", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
            }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = onDismiss) { Text("取消") } },
    )
}
