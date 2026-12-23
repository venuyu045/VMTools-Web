package com.vmtools.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.LinearProgressIndicator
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
import com.vmtools.app.data.AppCache
import com.vmtools.app.data.MapArtBot
import com.vmtools.app.data.MapArtBotInventory
import com.vmtools.app.data.MapArtLogEntry
import com.vmtools.app.data.MapArtLogsResponse
import com.vmtools.app.data.MapArtMaterial
import com.vmtools.app.data.MapArtPreview
import com.vmtools.app.data.MapArtSummary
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

/**
 * 任务 tab = 地图画建造（v0.2.0）：
 * - 任务列表：GET /api/app/map-art/tasks（本地缓存先显示 → 后台拉新）
 * - 详情：GET .../summary + GET .../preview（summary / preview 都有本地缓存，秒开）
 * - 状态机全控制：开始 / 暂停 / 继续 / 停止 / 重新开始（停止、重新开始二次确认）
 * - 统计：已耗时 / 当前速率 / 平均速率 / 净 ETA / 朝向 / 建造模式
 * - Bot 增删、实时日志、Bot 背包
 */
@Composable
fun MapArtScreen(
    session: Session,
    taskId: String?,
    onSelectTask: (String?) -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    if (taskId.isNullOrBlank()) {
        MapArtTaskList(session, onSelectTask = { onSelectTask(it) }, onUnauthorized = onUnauthorized)
    } else {
        MapArtDetail(
            session = session,
            taskId = taskId,
            onBack = { onSelectTask(null) },
            onUnauthorized = onUnauthorized,
        )
    }
}

/* ───────────────────────── 任务列表（带本地缓存） ───────────────────────── */

@Composable
private fun MapArtTaskList(
    session: Session,
    onSelectTask: (String) -> Unit,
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
    var showUpload by remember { mutableStateOf(false) }

    LaunchedEffect(reload) {
        if (state !is UiState.Success) state = UiState.Loading
        refreshing = true
        val r = withContext(Dispatchers.IO) { ApiClient.mapArtTasksRaw(session.baseUrl, session.token) }
        refreshing = false
        when (r) {
            is ApiResult.Ok -> {
                val parsed = runCatching { parseMapArtTasks(JSONObject(r.data)) }.getOrNull()
                if (parsed != null) {
                    AppCache.put(cacheKey, r.data)
                    state = UiState.Success(parsed)
                    cacheShown = false
                    cacheAt = AppCache.savedAt(cacheKey)
                    refreshErr = null
                } else if (state !is UiState.Success) {
                    state = UiState.Error("数据解析失败")
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                // C5：失败保留旧数据，不清屏，只提示小错误。
                else if (state is UiState.Success) refreshErr = r.message
                else state = UiState.Error(r.message)
            }
        }
    }

    // v0.4.0 A4：任务列表接 /api/app/revision 版本号，变了才 reload（1.5s 轻量检查）。
    ContentRevisionEffect(session) { reload += 1 }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp).padding(top = 10.dp, bottom = 28.dp),
    ) {
        PageHeader(
            title = "地图画建造",
            subtitle = "地图画任务 · 选择要查看的任务",
            trailing = { RoundIconButton(R.drawable.ic_refresh, "刷新", onClick = { reload += 1 }) },
        )
        // v0.4.0 D1：「＋ 上传新投影」入口（列表顶部，显眼）。
        PillButton(
            text = "＋ 上传新投影",
            onClick = { showUpload = true },
            modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
            bg = VmColors.Accent,
            fg = VmColors.White,
            fontSize = 15,
        )
        if (cacheShown || refreshErr != null) {
            CacheBanner(savedAt = cacheAt, updating = refreshing, error = refreshErr)
        }
        when (val s = state) {
            is UiState.Loading -> LoadingView()
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
            is UiState.Success -> {
                if (s.data.tasks.isEmpty()) {
                    EmptyView("暂无地图画任务")
                } else {
                    Text("共 ${s.data.total} 个任务", fontSize = 12.sp, color = VmColors.Muted,
                        modifier = Modifier.padding(top = 4.dp, bottom = 10.dp))
                    s.data.tasks.forEach { task -> TaskCard(task) { onSelectTask(task.taskId) } }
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

@Composable
private fun TaskCard(task: MapArtTaskItem, onClick: () -> Unit) {
    Box(Modifier.fillMaxWidth().padding(bottom = 10.dp).clip(RoundedCornerShape(24.dp)).clickable(onClick = onClick)) {
        VmCard(padding = 14.dp) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(task.name.ifBlank { "未命名任务" }, fontSize = 18.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                    Text("${task.taskId} · ${task.sizeX} × ${task.sizeZ}", fontSize = 11.sp, color = VmColors.Muted)
                }
                val c = mapStatusColors(task.status)
                StatusChip(mapStatusLabel(task.status), c.fg, c.bg)
            }
            Spacer(Modifier.height(8.dp))
            LinearProgressIndicator(
                progress = (task.percent / 100.0).toFloat().coerceIn(0f, 1f),
                modifier = Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(99.dp)),
                color = VmColors.Accent,
                trackColor = VmColors.Border,
            )
            Row(Modifier.fillMaxWidth().padding(top = 6.dp)) {
                Text("${formatPercent(task.percent)} · ${formatInt(task.placed)} / ${formatInt(task.total)} 块",
                    fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.weight(1f))
                Text("更新 ${formatTime(task.updatedAt)}", fontSize = 11.sp, color = VmColors.Muted)
            }
        }
    }
}

/* ───────────────────────── 详情（summary / preview 都先读缓存） ───────────────────────── */

@Composable
private fun MapArtDetail(
    session: Session,
    taskId: String,
    onBack: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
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
    // v0.2.0 QA P2-1：5s 自动 tick 只刷 summary（不连带 logs / bots/inventory），
    // 日志与背包只在「进入 / 手动刷新 / 操作后 reload」时拉取。
    var autoTick by remember(taskId) { mutableStateOf(0) }
    var busy by remember { mutableStateOf(false) }
    var actionMsg by remember { mutableStateOf<String?>(null) }
    var actionErr by remember { mutableStateOf<String?>(null) }
    var botMsg by remember { mutableStateOf<String?>(null) }
    var botErr by remember { mutableStateOf<String?>(null) }
    var botBusy by remember { mutableStateOf(false) }
    var confirmAction by remember(taskId) { mutableStateOf<String?>(null) }
    var showAddBot by remember(taskId) { mutableStateOf(false) }
    var logsState by remember(taskId) { mutableStateOf<UiState<MapArtLogsResponse>>(UiState.Loading) }
    var logsErr by remember(taskId) { mutableStateOf<String?>(null) }
    var inventoryState by remember(taskId) { mutableStateOf<UiState<MapArtBotInventory>>(UiState.Loading) }
    var inventoryErr by remember(taskId) { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    LaunchedEffect(taskId, reload, autoTick) {
        if (summaryState !is UiState.Success) summaryState = UiState.Loading
        summaryBusy = true
        val r = withContext(Dispatchers.IO) { ApiClient.mapArtSummaryRaw(session.baseUrl, session.token, taskId) }
        summaryBusy = false
        when (r) {
            is ApiResult.Ok -> {
                val parsed = runCatching { parseMapArtSummary(JSONObject(r.data)) }.getOrNull()
                if (parsed != null) {
                    AppCache.put(summaryKey, r.data)
                    summaryState = UiState.Success(parsed)
                    summaryCacheShown = false
                    summaryCacheAt = AppCache.savedAt(summaryKey)
                    summaryErr = null
                } else if (summaryState !is UiState.Success) {
                    summaryState = UiState.Error("数据解析失败")
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (summaryState is UiState.Success) summaryErr = r.message
                else summaryState = UiState.Error(r.message)
            }
        }
    }

    LaunchedEffect(taskId, previewReload) {
        if (previewState !is UiState.Success) previewState = UiState.Loading
        previewBusy = true
        val r = withContext(Dispatchers.IO) { ApiClient.mapArtPreviewRaw(session.baseUrl, session.token, taskId) }
        previewBusy = false
        when (r) {
            is ApiResult.Ok -> {
                val parsed = runCatching { parseMapArtPreview(JSONObject(r.data)) }.getOrNull()
                if (parsed != null) {
                    AppCache.put(previewKey, r.data)
                    previewState = UiState.Success(parsed)
                    previewCacheShown = false
                    previewCacheAt = AppCache.savedAt(previewKey)
                    previewErr = null
                } else if (previewState !is UiState.Success) {
                    previewState = UiState.Error("数据解析失败")
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (previewState is UiState.Success) previewErr = r.message
                else previewState = UiState.Error(r.message)
            }
        }
    }

    // v0.4.0 A4：详情页改 /api/app/revision 版本号驱动——1.5s 轻量检查，变了才 autoTick += 1
    // （只刷 summary，不重复拉 preview、logs、inventory，省流量；QA P2-1）。
    // 另保留 30 秒兜底循环（不再 5 秒盲刷）。
    ContentRevisionEffect(session) { autoTick += 1 }
    LaunchedEffect(taskId) {
        while (true) {
            delay(30_000)
            autoTick += 1
        }
    }

    LaunchedEffect(taskId, reload) {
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

    LaunchedEffect(taskId, reload) {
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
            actionMsg = null
            actionErr = null
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.control(session.baseUrl, session.token, taskId, action)
                }
                busy = false
                when (r) {
                    is ApiResult.Ok -> {
                        actionMsg = r.data.message.ifBlank { "操作成功" }
                        reload += 1
                        previewReload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else actionErr = r.message
                    }
                }
            }
        }
    }

    val doManageBot: (String, String) -> Unit = { action, botId ->
        if (!botBusy) {
            botBusy = true
            botMsg = null
            botErr = null
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.mapArtManageBot(session.baseUrl, session.token, taskId, action, botId)
                }
                botBusy = false
                when (r) {
                    is ApiResult.Ok -> {
                        botMsg = r.data.message.ifBlank { if (action == "add") "Bot 已添加" else "Bot 已移除" }
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else botErr = r.message
                    }
                }
            }
        }
    }

    confirmAction?.let { action ->
        AlertDialog(
            onDismissRequest = { confirmAction = null },
            title = { Text(if (action == "stop") "确认停止任务？" else "确认重新开始任务？") },
            text = {
                Text(
                    if (action == "stop") "停止后任务状态会变为「已停止」，之后可以重新开始。"
                    else "将从当前进度继续建造（断点续建）。"
                )
            },
            confirmButton = {
                TextButton(onClick = { confirmAction = null; doControl(action) }) {
                    Text(if (action == "stop") "确认停止" else "确认重新开始")
                }
            },
            dismissButton = {
                TextButton(onClick = { confirmAction = null }) { Text("取消") }
            },
        )
    }

    if (showAddBot) {
        AddBotDialog(
            existingIds = (summaryState as? UiState.Success)?.data?.bots?.map { it.botId }?.toSet() ?: emptySet(),
            session = session,
            onDismiss = { showAddBot = false },
            onPick = { id -> showAddBot = false; doManageBot("add", id) },
        )
    }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp).padding(top = 10.dp, bottom = 28.dp),
    ) {
        val summaryData = when (val s = summaryState) {
            is UiState.Success -> s.data
            else -> null
        }
        PageHeader(
            title = "地图画建造",
            subtitle = "地图画任务 / $taskId",
            onBack = onBack,
            trailing = {
                if (summaryData != null) {
                    val c = mapStatusColors(summaryData.status)
                    StatusChip(mapStatusLabel(summaryData.status), c.fg, c.bg)
                }
            },
        )

        // A2：进入详情有缓存时顶部标「缓存于 MM-dd HH:mm · 正在更新…」（成功后消失）。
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
                    PillButton("返回任务列表", onClick = onBack)
                }
            }
            is UiState.Success -> {
                val sum = s.data
                Spacer(Modifier.height(4.dp))
                PreviewCard(previewState = previewState, summary = sum, onRetry = { previewReload += 1 })
                Spacer(Modifier.height(10.dp))
                ProgressCard(
                    s = sum,
                    busy = busy,
                    onAction = doControl,
                    onRequestConfirm = { confirmAction = it },
                    actionMsg = actionMsg,
                    actionErr = actionErr,
                    onRefresh = { reload += 1; previewReload += 1 },
                )

                if (sum.errorMessage.isNotBlank()) {
                    Box(Modifier.fillMaxWidth().padding(top = 8.dp).clip(RoundedCornerShape(14.dp))
                        .background(VmColors.DangerBg).padding(10.dp)) {
                        Text("错误：${sum.errorMessage}", fontSize = 12.sp, color = VmColors.Danger)
                    }
                }
                if (!sum.pauseReason.isNullOrBlank()) {
                    Text("暂停原因：${sum.pauseReason}", fontSize = 12.sp, color = VmColors.Warning,
                        modifier = Modifier.padding(top = 8.dp))
                }

                val st = sum.status.lowercase()
                val canEditBots = st != "completed"
                SectionTitle(
                    title = "建造 Bot（${sum.bots.size}）",
                    actionLabel = if (canEditBots) "添加 Bot" else null,
                    onAction = { showAddBot = true },
                )
                sum.bots.forEach { bot ->
                    BotRow(bot, canRemove = canEditBots, onRemove = { doManageBot("remove", bot.botId) })
                }
                val bMsg = botMsg
                if (!bMsg.isNullOrBlank()) {
                    Box(Modifier.fillMaxWidth().padding(top = 4.dp).clip(RoundedCornerShape(12.dp))
                        .background(VmColors.SuccessBg).padding(10.dp)) {
                        Text(bMsg, fontSize = 12.sp, color = VmColors.Success)
                    }
                }
                if (!botErr.isNullOrBlank()) {
                    Box(Modifier.fillMaxWidth().padding(top = 4.dp).clip(RoundedCornerShape(12.dp))
                        .background(VmColors.DangerBg).padding(10.dp)) {
                        Text("Bot 操作失败：$botErr", fontSize = 12.sp, color = VmColors.Danger)
                    }
                }

                SectionTitle("实时日志")
                LogsSection(state = logsState, error = logsErr)

                SectionTitle("Bot 背包")
                BotInventorySection(state = inventoryState, error = inventoryErr)

                if (sum.bands.isNotEmpty()) {
                    SectionTitle("扫描带（${sum.bands.size}）")
                    val b = sum.bands.first()
                    VmCard(padding = 12.dp, modifier = Modifier.padding(bottom = 8.dp)) {
                        Text("当前扫描带", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                        // C3：+1 才是真实尺寸（1052×701，不是 1051×700）。
                        Text(
                            "X ${b.x0}–${b.x1} · Z ${b.z0}–${b.z1} · ${b.x1 - b.x0 + 1} × ${b.z1 - b.z0 + 1}",
                            fontSize = 11.sp, color = VmColors.Muted,
                        )
                    }
                }
                if (sum.materials.isNotEmpty()) {
                    SectionTitle("材料（${sum.materials.size}）")
                    VmCard(padding = 12.dp) {
                        sum.materials.forEach { m -> MaterialRow(m) }
                    }
                }

                Spacer(Modifier.height(14.dp))
                Text("数据更新于 ${formatTime(sum.updatedAt)} · 版本变化自动刷新（1.5 秒检查）", fontSize = 11.sp, color = VmColors.Muted)
            }
        }
    }
}

/* ───────────────────────── 2D 预览（含缩放 / 拖动，见 MapArtPreview.kt） ───────────────────────── */

@Composable
private fun PreviewCard(
    previewState: UiState<MapArtPreview>,
    summary: MapArtSummary,
    onRetry: () -> Unit,
) {
    val shape = RoundedCornerShape(26.dp)
    Box(Modifier.fillMaxWidth().height(270.dp).clip(shape).background(VmColors.DarkPreview)) {
        when (previewState) {
            is UiState.Loading -> CircularProgressIndicator(
                color = VmColors.White, strokeWidth = 3.dp,
                modifier = Modifier.align(Alignment.Center),
            )
            is UiState.Error -> Column(
                Modifier.align(Alignment.Center).padding(20.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text("预览加载失败：${previewState.message}", fontSize = 12.sp, color = Color.White.copy(alpha = 0.85f))
                Spacer(Modifier.height(8.dp))
                Text("点击重试", fontSize = 12.sp, color = VmColors.Accent,
                    modifier = Modifier.clickable(onClick = onRetry).padding(6.dp))
            }
            is UiState.Success -> {
                val p = previewState.data
                if (p.gridW <= 0 || p.gridH <= 0 || p.runs.isEmpty()) {
                    Text("暂无预览数据", fontSize = 13.sp, color = Color.White.copy(alpha = 0.8f),
                        modifier = Modifier.align(Alignment.Center))
                } else {
                    MapArtPreviewCanvas(preview = p, summary = summary, modifier = Modifier.fillMaxSize())
                }
            }
        }
    }
}

/* ───────────────────────── 进度 / 控制卡 ───────────────────────── */

@Composable
private fun ProgressCard(
    s: MapArtSummary,
    busy: Boolean,
    onAction: (String) -> Unit,
    onRequestConfirm: (String) -> Unit,
    actionMsg: String?,
    actionErr: String?,
    onRefresh: () -> Unit,
) {
    VmCard {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(s.name.ifBlank { "未命名任务" }, fontSize = 20.sp, fontWeight = FontWeight.Bold,
                color = VmColors.Ink, modifier = Modifier.weight(1f))
            Text("刷新", fontSize = 12.sp, color = VmColors.Accent,
                modifier = Modifier.clickable(onClick = onRefresh).padding(4.dp))
        }
        Text(
            "任务 ${s.taskId} · 建造模式 ${buildModeLabel(s.buildMode)} · 原点 (${formatCoord(s.originX)}, ${formatCoord(s.originY)}, ${formatCoord(s.originZ)})",
            fontSize = 11.sp, color = VmColors.Muted,
        )
        Text(
            "开始 ${formatTime(s.startedAt)} · 完成 ${formatTime(s.completedAt)}",
            fontSize = 11.sp, color = VmColors.Muted,
        )

        Spacer(Modifier.height(10.dp))
        Row(verticalAlignment = Alignment.Bottom) {
            Text(formatPercent(s.percent), fontSize = 36.sp, fontWeight = FontWeight.Bold,
                color = VmColors.Ink, modifier = Modifier.weight(1f))
            Column(horizontalAlignment = Alignment.End) {
                Text("${formatInt(s.placed)} / ${formatInt(s.total)} 块", fontSize = 12.sp, color = VmColors.Sec)
                Text("${formatRate(s.rate)} · ${formatEta(s.etaSeconds)}", fontSize = 12.sp, color = VmColors.Sec)
            }
        }
        Spacer(Modifier.height(8.dp))
        LinearProgressIndicator(
            progress = (s.percent / 100.0).toFloat().coerceIn(0f, 1f),
            modifier = Modifier.fillMaxWidth().height(10.dp).clip(RoundedCornerShape(99.dp)),
            color = VmColors.Accent,
            trackColor = VmColors.Border,
        )

        // A5：六项关键统计（v0.2.0 新 summary 字段）。
        Row(Modifier.fillMaxWidth().padding(top = 6.dp)) {
            StatTile(Modifier.weight(1f), "已耗时", formatElapsed(s.elapsedSeconds))
            StatTile(Modifier.weight(1f), "当前速率", formatRate(s.netRate))
            StatTile(Modifier.weight(1f), "平均速率", formatRate(s.avgRate))
        }
        Row(Modifier.fillMaxWidth()) {
            // QA P2-2：net_eta_seconds 后端口径恒为 int（0 不是 null）→ 必须判 >0 再回退 etaSeconds。
            val netEta = if ((s.netEtaSeconds ?: 0L) > 0L) s.netEtaSeconds else s.etaSeconds
            StatTile(Modifier.weight(1f), "净 ETA", formatEta(netEta))
            StatTile(Modifier.weight(1f), "朝向", rotationLabel(s.rotation))
            StatTile(Modifier.weight(1f), "建造模式", buildModeLabel(s.buildMode))
        }

        Row(Modifier.fillMaxWidth().padding(top = 4.dp)) {
            Text("已校验 ${formatInt(s.verified)}", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.weight(1f))
            Text("扫描带 ${s.bands.size}", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.weight(1f))
            Text("${s.bots.count { it.state == "building" }} 个 Bot 建造中", fontSize = 12.sp,
                color = VmColors.Muted, modifier = Modifier.weight(1f))
        }

        // A5：全状态机控制按钮。停止 / 重新开始走 AlertDialog 二次确认。
        val st = s.status.lowercase()
        val canRestart = s.canRestart || st == "failed" || st == "cancelled" || st == "canceled" ||
            (st == "completed" && s.placed < s.total)
        when {
            st == "draft" || st == "pending" -> {
                Spacer(Modifier.height(10.dp))
                PillButton(
                    "开始建造", onClick = { onAction("start") }, modifier = Modifier.fillMaxWidth(),
                    bg = VmColors.Accent, fg = VmColors.White, enabled = !busy, fontSize = 15,
                )
            }
            st == "running" -> {
                Row(Modifier.fillMaxWidth().padding(top = 10.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    PillButton("暂停", onClick = { onAction("pause") }, modifier = Modifier.weight(1f),
                        enabled = !busy, fontSize = 15)
                    PillButton("停止", onClick = { onRequestConfirm("stop") }, modifier = Modifier.weight(0.6f),
                        bg = VmColors.Danger, fg = VmColors.White, enabled = !busy, fontSize = 15)
                }
            }
            st == "paused" -> {
                Row(Modifier.fillMaxWidth().padding(top = 10.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    PillButton("继续", onClick = { onAction("resume") }, modifier = Modifier.weight(1f),
                        enabled = !busy, fontSize = 15)
                    PillButton("停止", onClick = { onRequestConfirm("stop") }, modifier = Modifier.weight(0.6f),
                        bg = VmColors.Danger, fg = VmColors.White, enabled = !busy, fontSize = 15)
                }
            }
            canRestart -> {
                Spacer(Modifier.height(10.dp))
                PillButton(
                    "重新开始", onClick = { onRequestConfirm("start") }, modifier = Modifier.fillMaxWidth(),
                    bg = VmColors.Accent, fg = VmColors.White, enabled = !busy, fontSize = 15,
                )
            }
            st == "completed" -> Text("任务已完成", fontSize = 12.sp, color = VmColors.Success,
                modifier = Modifier.padding(top = 10.dp))
            else -> Text("当前状态（${mapStatusLabel(s.status)}）不支持控制操作", fontSize = 12.sp,
                color = VmColors.Muted, modifier = Modifier.padding(top = 10.dp))
        }

        if (!actionMsg.isNullOrBlank()) {
            Box(Modifier.fillMaxWidth().padding(top = 8.dp).clip(RoundedCornerShape(12.dp))
                .background(VmColors.SuccessBg).padding(10.dp)) {
                Text(actionMsg, fontSize = 12.sp, color = VmColors.Success)
            }
        }
        if (!actionErr.isNullOrBlank()) {
            Box(Modifier.fillMaxWidth().padding(top = 8.dp).clip(RoundedCornerShape(12.dp))
                .background(VmColors.DangerBg).padding(10.dp)) {
                Text("操作失败：$actionErr", fontSize = 12.sp, color = VmColors.Danger)
            }
        }
    }
}

@Composable
private fun StatTile(modifier: Modifier = Modifier, label: String, value: String) {
    Column(modifier.padding(vertical = 3.dp)) {
        Text(label, fontSize = 10.sp, color = VmColors.Muted)
        Text(value, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
    }
}

/* ───────────────────────── Bot 行 / 日志 / 背包 / 添加 Bot ───────────────────────── */

@Composable
private fun BotRow(bot: MapArtBot, canRemove: Boolean, onRemove: () -> Unit) {
    VmCard(padding = 12.dp, modifier = Modifier.padding(bottom = 8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(bot.botName.ifBlank { bot.botId }, fontSize = 15.sp, fontWeight = FontWeight.SemiBold,
                color = VmColors.Ink, modifier = Modifier.weight(1f))
            StatusChip(botStateLabel(bot.state), VmColors.Success, VmColors.SuccessBg)
        }
        val bx = bot.x
        val by = bot.y
        val bz = bot.z
        val posText = if (bx != null && by != null && bz != null) {
            "位置 ${formatCoord(bx)}, ${formatCoord(by)}, ${formatCoord(bz)}"
        } else {
            "位置 —"
        }
        Text(
            "$posText · ${formatRate(bot.rate)}" +
                (bot.band?.takeIf { it.size >= 4 }?.let { " · 带 ${it[0]}–${it[2]}×${it[1]}–${it[3]}" } ?: ""),
            fontSize = 11.sp, color = VmColors.Muted,
        )
        if (canRemove) {
            Row(Modifier.fillMaxWidth().padding(top = 4.dp), horizontalArrangement = Arrangement.End) {
                Text("移除", fontSize = 12.sp, color = VmColors.Danger,
                    modifier = Modifier.clickable(onClick = onRemove).padding(4.dp))
            }
        }
    }
}

@Composable
private fun LogsSection(state: UiState<MapArtLogsResponse>, error: String?) {
    when (state) {
        is UiState.Loading -> Text("日志加载中…", fontSize = 12.sp, color = VmColors.Muted)
        is UiState.Error -> Text("日志加载失败：${state.message}", fontSize = 12.sp, color = VmColors.Danger)
        is UiState.Success -> {
            val logs = state.data.logs.takeLast(100)
            if (logs.isEmpty()) {
                Text("暂无实时日志", fontSize = 12.sp, color = VmColors.Muted)
            } else {
                VmCard(padding = 12.dp) {
                    logs.forEach { e -> LogRow(e) }
                }
            }
        }
    }
    if (!error.isNullOrBlank()) {
        Text("日志更新失败：$error", fontSize = 11.sp, color = VmColors.Warning, modifier = Modifier.padding(top = 4.dp))
    }
}

@Composable
private fun LogRow(e: MapArtLogEntry) {
    val lv = e.level.lowercase()
    val color = when {
        lv.contains("err") || lv.contains("fail") -> VmColors.Danger
        lv.contains("warn") -> VmColors.Warning
        else -> VmColors.Ink
    }
    Column(Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
        Text(
            "${formatClockTime(e.ts)} · ${e.botName.ifBlank { "系统" }} · ${e.level.ifBlank { "info" }}",
            fontSize = 10.sp, color = VmColors.Muted,
        )
        Text(e.message, fontSize = 12.sp, color = color, fontFamily = FontFamily.Monospace)
    }
}

@Composable
private fun BotInventorySection(state: UiState<MapArtBotInventory>, error: String?) {
    when (state) {
        is UiState.Loading -> Text("背包加载中…", fontSize = 12.sp, color = VmColors.Muted)
        is UiState.Error -> Text("背包加载失败：${state.message}", fontSize = 12.sp, color = VmColors.Danger)
        is UiState.Success -> {
            if (state.data.bots.isEmpty()) {
                Text("暂无 Bot 背包数据", fontSize = 12.sp, color = VmColors.Muted)
            } else {
                state.data.bots.forEach { b ->
                    VmCard(padding = 12.dp, modifier = Modifier.padding(bottom = 8.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(b.botName.ifBlank { b.botId }, fontSize = 14.sp, fontWeight = FontWeight.SemiBold,
                                color = VmColors.Ink, modifier = Modifier.weight(1f))
                            Text("${b.totalItems} 件 · 空位 ${b.emptySlots}/${b.totalSlots}",
                                fontSize = 11.sp, color = VmColors.Muted)
                        }
                        val extra = listOfNotNull(
                            b.health?.let { "生命 ${formatDecimal(it)}" },
                            b.food?.let { "饱食 ${formatDecimal(it)}" },
                        ).joinToString(" · ")
                        if (extra.isNotBlank()) Text(extra, fontSize = 11.sp, color = VmColors.Muted)
                        if (b.items.isEmpty()) {
                            Text("背包为空", fontSize = 11.sp, color = VmColors.Muted)
                        } else {
                            Text(
                                b.items.sortedBy { it.slot }
                                    .joinToString(" · ") { "${it.name.substringAfter(':')} ×${it.count}" },
                                fontSize = 11.sp, color = VmColors.Sec,
                            )
                        }
                    }
                }
            }
        }
    }
    if (!error.isNullOrBlank()) {
        Text("背包更新失败：$error", fontSize = 11.sp, color = VmColors.Warning, modifier = Modifier.padding(top = 4.dp))
    }
}

/** 添加 Bot 弹窗：从 /api/app/mf-bots 拉 mineflayer 实例列表，排除已在任务里的 Bot。 */
@Composable
private fun AddBotDialog(
    existingIds: Set<String>,
    session: Session,
    onDismiss: () -> Unit,
    onPick: (String) -> Unit,
) {
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    var candidates by remember { mutableStateOf<List<MfBotItem>>(emptyList()) }
    LaunchedEffect(Unit) {
        when (val r = withContext(Dispatchers.IO) { ApiClient.mfBots(session.baseUrl, session.token) }) {
            is ApiResult.Ok -> candidates = r.data.items.filter { it.instanceId !in existingIds }
            is ApiResult.Err -> error = r.message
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
                    error != null -> Text("加载失败：$error", fontSize = 13.sp, color = VmColors.Danger)
                    candidates.isEmpty() -> Text("没有可添加的 Bot（仅支持 Mineflayer 实例）", fontSize = 13.sp, color = VmColors.Muted)
                    else -> candidates.forEach { b ->
                        Row(
                            Modifier.fillMaxWidth().clickable { onPick(b.instanceId) }.padding(vertical = 8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Column(Modifier.weight(1f)) {
                                Text(b.displayName.ifBlank { b.slug.ifBlank { b.instanceId } }, fontSize = 14.sp,
                                    fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                                Text("${b.instanceId} · ${b.botEngine}${if (b.online) " · 在线" else ""}",
                                    fontSize = 11.sp, color = VmColors.Muted)
                            }
                            Text("添加", fontSize = 13.sp, color = VmColors.Accent, fontWeight = FontWeight.SemiBold)
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("关闭") } },
    )
}

@Composable
private fun MaterialRow(m: MapArtMaterial) {
    // A4：用 color_hex 的圆角方块 + 描边显示对应颜色（不再灰圆点）。
    val shape = RoundedCornerShape(5.dp)
    Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(
            Modifier.size(18.dp).clip(shape)
                .background(parseHexColor(m.colorHex) ?: VmColors.Muted)
                .border(1.dp, Color(0x33000000), shape),
        )
        Text(m.displayName.ifBlank { m.itemId }, fontSize = 13.sp, color = VmColors.Ink,
            modifier = Modifier.weight(1f).padding(start = 8.dp))
        Text("${formatInt(m.placed)} / ${formatInt(m.required)}", fontSize = 12.sp, color = VmColors.Sec)
    }
}
