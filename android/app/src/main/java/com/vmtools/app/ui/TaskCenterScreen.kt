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
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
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
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.AppCache
import com.vmtools.app.data.Session
import com.vmtools.app.data.TasksDispatchApi
import com.vmtools.app.data.UnifiedTaskItem
import com.vmtools.app.data.UnifiedTasksOverview
import com.vmtools.app.data.parseUnifiedTasksOverview
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

private enum class UnifiedStatusFilter(val label: String) {
    All("全部"),
    Running("运行中"),
    ActiveWait("暂停/排队"),
    Completed("已完成"),
    Failed("失败/停止"),
}

private data class TypeChipDef(val key: String, val label: String)

private val TASK_TYPE_CHIPS = listOf(
    TypeChipDef("all", "全部"),
    TypeChipDef("map_art", "地图画"),
    TypeChipDef("projection", "投影建造"),
    TypeChipDef("scan", "仓库扫描"),
    TypeChipDef("logistics", "物流"),
    TypeChipDef("auto_trade", "自动交易"),
    TypeChipDef("manual", "手动"),
)

private fun unifiedStatusBucket(status: String): String = when (status.trim().lowercase()) {
    "running", "scanning" -> "running"
    "paused" -> "paused"
    "pending", "queued" -> "queued"
    "completed", "finished" -> "completed"
    "failed", "error", "stopped", "cancelled", "canceled" -> "failed"
    else -> "draft"
}

private fun unifiedTypeColors(type: String): Pair<Color, Color> = when (type.lowercase()) {
    "map_art" -> VmColors.AccentDeep to VmColors.AccentSoft
    "projection" -> VmColors.Info to VmColors.InfoBg
    "scan" -> VmColors.Success to VmColors.SuccessBg
    "logistics" -> Color(0xFF4F5D8A) to Color(0xFFE8ECF5)
    "auto_trade" -> VmColors.Warning to VmColors.WarningBg
    "manual" -> VmColors.Sec to VmColors.Track
    else -> VmColors.Sec to VmColors.Elev
}

private fun unifiedTypeIcon(type: String): Int = when (type.lowercase()) {
    "map_art" -> R.drawable.ic_image
    "projection" -> R.drawable.ic_bolt
    "scan" -> R.drawable.ic_folder
    "logistics" -> R.drawable.ic_nav_tasks
    "auto_trade" -> R.drawable.ic_terminal
    "manual" -> R.drawable.ic_nav_manage
    else -> R.drawable.ic_nav_tasks
}

/**
 * 统一任务中心（底部「任务」Tab 主页）：
 * 顶部紧凑 3 段切换：总览 | 任务管理 | 调度中心
 * - 总览：跨全类型展示 + 运行中置顶 + 搜索/筛选 + 卡片「⋮」快捷控制（暂停/继续/停止/派发/删除）；
 * - 任务管理：全功能移植 TaskManageView.vue（定时任务新建/完整编辑/启停/自动上下线 + 手动工作标记）；
 * - 调度中心：全功能移植 DispatchCenterView.vue（服务器维护状态/探活/折叠配置与历史 + Bot 排布/队列/折叠背包与 AFK）。
 */
@Composable
fun TaskCenterScreen(
    session: Session,
    initialSection: Int = 0,
    onOpenMapArtTask: (String) -> Unit,
    onOpenMapArtList: () -> Unit,
    onOpenProjection: () -> Unit,
    onOpenWarehouse: (String?) -> Unit,
    onOpenAutoTrade: () -> Unit,
    onOpenBot: (String) -> Unit,
    onRunningCountChange: (Int) -> Unit = {},
    onUnauthorized: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var section by remember(initialSection) { mutableStateOf(initialSection.coerceIn(0, 2)) }
    var subReloadKey by remember { mutableStateOf(0) }
    var createSchedTrigger by remember { mutableStateOf(0) }
    var toastText by remember { mutableStateOf<String?>(null) }
    var toastTone by remember { mutableStateOf(NoticeTone.Info) }
    var deleteMapArtTarget by remember { mutableStateOf<UnifiedTaskItem?>(null) }

    val cacheKey = "tasks:overview"
    val cached = remember {
        AppCache.get(cacheKey)?.let { raw ->
            runCatching { parseUnifiedTasksOverview(JSONObject(raw)) }.getOrNull()
        }
    }
    var state by remember {
        mutableStateOf<UiState<UnifiedTasksOverview>>(cached?.let { UiState.Success(it) } ?: UiState.Loading)
    }
    var reload by remember { mutableStateOf(0) }
    var refreshing by remember { mutableStateOf(false) }
    var refreshErr by remember { mutableStateOf<String?>(null) }
    var offlineCache by remember { mutableStateOf(cached != null) }
    var cacheAt by remember { mutableStateOf(if (cached != null) AppCache.savedAt(cacheKey) else 0L) }

    var query by remember { mutableStateOf("") }
    var typeFilter by remember { mutableStateOf("all") }
    var statusFilter by remember { mutableStateOf(UnifiedStatusFilter.All) }
    var showCreateMenu by remember { mutableStateOf(false) }
    var showUploadMapArt by remember { mutableStateOf(false) }
    var logisticsDetail by remember { mutableStateOf<UnifiedTaskItem?>(null) }

    LaunchedEffect(reload) {
        if (state !is UiState.Success) state = UiState.Loading
        refreshing = true
        val r = withContext(Dispatchers.IO) { ApiClient.tasksOverviewRaw(session.baseUrl, session.token) }
        refreshing = false
        when (r) {
            is ApiResult.Ok -> {
                val parsed = runCatching { parseUnifiedTasksOverview(JSONObject(r.data)) }.getOrNull()
                if (parsed != null) {
                    AppCache.put(cacheKey, r.data)
                    state = UiState.Success(parsed)
                    offlineCache = false
                    cacheAt = AppCache.savedAt(cacheKey)
                    refreshErr = null
                    onRunningCountChange(parsed.stats.running)
                } else if (state !is UiState.Success) {
                    state = UiState.Error("任务数据解析失败")
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (state is UiState.Success) refreshErr = r.message
                else state = UiState.Error(r.message)
            }
        }
    }

    // 仅在「总览」子视图监听 all_tasks 分片：任务管理与调度中心有各自独立分片，避免无谓重拉
    ContentRevisionEffect(session, part = "all_tasks", enabled = section == 0, onUnauthorized = onUnauthorized) { reload += 1 }

    val openTask: (UnifiedTaskItem) -> Unit = { item ->
        when (item.type.lowercase()) {
            "map_art" -> onOpenMapArtTask(item.id)
            "projection" -> onOpenProjection()
            "scan" -> onOpenWarehouse(item.warehouseId.ifBlank { null })
            "auto_trade" -> onOpenAutoTrade()
            "manual" -> {
                val targetBot = item.bots.firstOrNull()?.botId.orEmpty().ifBlank { item.botName }
                if (targetBot.isNotBlank()) onOpenBot(targetBot)
            }
            "logistics" -> logisticsDetail = item
            else -> {}
        }
    }

    Box(Modifier.fillMaxSize()) {
        Column(
            Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp)
                .padding(top = 8.dp, bottom = 24.dp),
        ) {
            val successData = (state as? UiState.Success)?.data
            val headerTitle = when (section) {
                1 -> "任务管理"
                2 -> "调度中心"
                else -> "任务中心"
            }
            val subtitle = when (section) {
                1 -> "定时任务编辑 · Bot 手动工作标记"
                2 -> "维护状态探活 · Bot 排布 · 队列与 AFK"
                else -> when {
                    refreshing && successData != null -> "正在同步最新任务…"
                    successData != null && successData.stats.running > 0 ->
                        "${successData.stats.running} 个运行中 · 共 ${successData.total} 条任务"
                    successData != null -> "当前空闲 · 共 ${successData.total} 条记录"
                    else -> "地图画 · 投影 · 扫描 · 物流 · 自动交易"
                }
            }

            PageHeader(
                title = headerTitle,
                subtitle = subtitle,
                trailing = {
                    Row(
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Box {
                            RoundIconButton(
                                iconRes = R.drawable.ic_add,
                                contentDescription = "新建任务",
                                onClick = { showCreateMenu = true },
                                size = 34.dp,
                                tint = VmColors.White,
                                bg = VmColors.Accent,
                                borderColor = VmColors.Accent,
                            )
                            DropdownMenu(
                                expanded = showCreateMenu,
                                onDismissRequest = { showCreateMenu = false },
                            ) {
                                DropdownMenuItem(
                                    text = { Text("新建定时任务") },
                                    onClick = {
                                        showCreateMenu = false
                                        section = 1
                                        createSchedTrigger += 1
                                    },
                                )
                                DropdownMenuItem(
                                    text = { Text("上传地图画投影") },
                                    onClick = {
                                        showCreateMenu = false
                                        showUploadMapArt = true
                                    },
                                )
                                DropdownMenuItem(
                                    text = { Text("进入地图画任务管理") },
                                    onClick = {
                                        showCreateMenu = false
                                        onOpenMapArtList()
                                    },
                                )
                                DropdownMenuItem(
                                    text = { Text("进入投影建造 2.0") },
                                    onClick = {
                                        showCreateMenu = false
                                        onOpenProjection()
                                    },
                                )
                                DropdownMenuItem(
                                    text = { Text("进入仓库扫描") },
                                    onClick = {
                                        showCreateMenu = false
                                        onOpenWarehouse(null)
                                    },
                                )
                                DropdownMenuItem(
                                    text = { Text("进入自动交易") },
                                    onClick = {
                                        showCreateMenu = false
                                        onOpenAutoTrade()
                                    },
                                )
                            }
                        }
                        RoundIconButton(
                            R.drawable.ic_refresh,
                            "刷新",
                            onClick = {
                                reload += 1
                                subReloadKey += 1
                            },
                            size = 34.dp,
                        )
                    }
                },
            )

            // 顶部 3 段紧凑胶囊：总览 | 任务管理 | 调度中心
            Row(
                Modifier
                    .fillMaxWidth()
                    .padding(top = 2.dp, bottom = 10.dp)
                    .clip(RoundedCornerShape(14.dp))
                    .background(VmColors.Track)
                    .padding(3.dp),
                horizontalArrangement = Arrangement.spacedBy(3.dp),
            ) {
                listOf("总览", "任务管理", "调度中心").forEachIndexed { idx, label ->
                    val on = section == idx
                    Box(
                        Modifier
                            .weight(1f)
                            .clip(RoundedCornerShape(11.dp))
                            .background(if (on) VmColors.Card else Color.Transparent)
                            .clickable { section = idx }
                            .padding(vertical = 7.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(
                            label,
                            fontSize = 13.sp,
                            fontWeight = if (on) FontWeight.Bold else FontWeight.Medium,
                            color = if (on) VmColors.Ink else VmColors.Sec,
                            maxLines = 1,
                        )
                    }
                }
            }

            if (section == 1) {
                TaskManagePane(
                    session = session,
                    externalReloadKey = subReloadKey,
                    openCreateTrigger = createSchedTrigger,
                    onToast = { msg, tone ->
                        toastText = msg
                        toastTone = tone
                    },
                    onUnauthorized = onUnauthorized,
                )
            } else if (section == 2) {
                DispatchCenterPane(
                    session = session,
                    externalReloadKey = subReloadKey,
                    onOpenMapArtTask = onOpenMapArtTask,
                    onToast = { msg, tone ->
                        toastText = msg
                        toastTone = tone
                    },
                    onUnauthorized = onUnauthorized,
                )
            } else {

        // 仅在同步失败时弹出提示条，平时同步中由副标题承载，避免布局跳动
        if (refreshErr != null) {
            CacheBanner(savedAt = cacheAt, updating = false, error = refreshErr)
        } else if (offlineCache && refreshing) {
            Spacer(Modifier.height(2.dp))
        }

        when (val s = state) {
            is UiState.Loading -> LoadingView()
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
            is UiState.Success -> {
                val data = s.data
                val allTasks = data.tasks

                // 三格紧凑统计（点击直接切换状态筛选）
                Row(
                    Modifier.fillMaxWidth().padding(top = 4.dp, bottom = 10.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    TaskStatPill(
                        modifier = Modifier.weight(1f),
                        value = data.stats.running,
                        label = "运行中",
                        selected = statusFilter == UnifiedStatusFilter.Running,
                        activeFg = VmColors.AccentDeep,
                        activeBg = VmColors.AccentSoft,
                        onClick = {
                            statusFilter = if (statusFilter == UnifiedStatusFilter.Running) UnifiedStatusFilter.All else UnifiedStatusFilter.Running
                        },
                    )
                    TaskStatPill(
                        modifier = Modifier.weight(1f),
                        value = data.stats.paused + data.stats.queued,
                        label = "暂停/排队",
                        selected = statusFilter == UnifiedStatusFilter.ActiveWait,
                        activeFg = VmColors.Warning,
                        activeBg = VmColors.WarningBg,
                        onClick = {
                            statusFilter = if (statusFilter == UnifiedStatusFilter.ActiveWait) UnifiedStatusFilter.All else UnifiedStatusFilter.ActiveWait
                        },
                    )
                    TaskStatPill(
                        modifier = Modifier.weight(1f),
                        value = data.stats.completed,
                        label = "已完成",
                        selected = statusFilter == UnifiedStatusFilter.Completed,
                        activeFg = VmColors.Success,
                        activeBg = VmColors.SuccessBg,
                        onClick = {
                            statusFilter = if (statusFilter == UnifiedStatusFilter.Completed) UnifiedStatusFilter.All else UnifiedStatusFilter.Completed
                        },
                    )
                }

                // 搜索框
                OutlinedTextField(
                    value = query,
                    onValueChange = { query = it },
                    placeholder = { Text("搜索任务名、ID 或 Bot…", fontSize = 13.sp, color = VmColors.Muted) },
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

                // 类型筛选（只显示「全部」、核心三类、以及数量 > 0 的类型，收起空类型保持清爽）
                val visibleTypeChips = TASK_TYPE_CHIPS.filter { chip ->
                    chip.key == "all" ||
                        chip.key in setOf("map_art", "projection", "scan") ||
                        (data.stats.byType[chip.key] ?: 0) > 0 ||
                        typeFilter == chip.key
                }
                Row(
                    Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState())
                        .padding(top = 8.dp, bottom = 4.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    visibleTypeChips.forEach { chip ->
                        val count = if (chip.key == "all") {
                            data.stats.total.coerceAtLeast(allTasks.size)
                        } else {
                            data.stats.byType[chip.key] ?: 0
                        }
                        VmFilterChip(
                            text = if (count > 0 || chip.key == "all") "${chip.label} $count" else chip.label,
                            selected = typeFilter == chip.key,
                            onClick = { typeFilter = chip.key },
                        )
                    }
                }

                // 状态筛选
                Row(
                    Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState())
                        .padding(top = 2.dp, bottom = 10.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    UnifiedStatusFilter.values().forEach { f ->
                        VmFilterChip(
                            text = f.label,
                            selected = statusFilter == f,
                            onClick = { statusFilter = f },
                        )
                    }
                }

                // 过滤结果
                val q = query.trim().lowercase()
                val shown = allTasks.filter { t ->
                    val typeOk = typeFilter == "all" || t.type.equals(typeFilter, ignoreCase = true)
                    val bucket = unifiedStatusBucket(t.status)
                    val statusOk = when (statusFilter) {
                        UnifiedStatusFilter.All -> true
                        UnifiedStatusFilter.Running -> bucket == "running"
                        UnifiedStatusFilter.ActiveWait -> bucket == "paused" || bucket == "queued"
                        UnifiedStatusFilter.Completed -> bucket == "completed"
                        UnifiedStatusFilter.Failed -> bucket == "failed"
                    }
                    val queryOk = q.isEmpty() ||
                        t.name.lowercase().contains(q) ||
                        t.id.lowercase().contains(q) ||
                        t.botName.lowercase().contains(q) ||
                        t.bots.any { it.botName.lowercase().contains(q) || it.botId.lowercase().contains(q) }
                    typeOk && statusOk && queryOk
                }

                val runningShown = shown.filter { unifiedStatusBucket(it.status) == "running" }
                val otherShown = shown.filter { unifiedStatusBucket(it.status) != "running" }

                when {
                    allTasks.isEmpty() -> VmCard {
                        EmptyView(
                            text = "暂无任何任务记录",
                            hint = "点击右上角「+」可上传地图画或前往投影建造 / 仓库扫描。",
                        )
                    }
                    shown.isEmpty() -> VmCard {
                        EmptyView(
                            text = "没有匹配的任务",
                            hint = "尝试切换类型/状态筛选或清空搜索关键词。",
                        )
                    }
                    else -> {
                        val quickControl: (UnifiedTaskItem, String) -> Unit = { task, action ->
                            scope.launch {
                                val r = withContext(Dispatchers.IO) {
                                    ApiClient.control(session.baseUrl, session.token, task.id, action)
                                }
                                when (r) {
                                    is ApiResult.Ok -> {
                                        val actZh = when (action) {
                                            "pause" -> "已暂停"
                                            "resume" -> "已恢复"
                                            "stop" -> "已停止"
                                            "start" -> "已开始"
                                            else -> "已执行"
                                        }
                                        toastText = "${task.name}：$actZh"
                                        toastTone = NoticeTone.Success
                                        reload += 1
                                    }
                                    is ApiResult.Err -> {
                                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                                        else {
                                            toastText = r.message
                                            toastTone = NoticeTone.Danger
                                        }
                                    }
                                }
                            }
                        }

                        if (runningShown.isNotEmpty() && statusFilter == UnifiedStatusFilter.All) {
                            SectionTitle(
                                title = "正在进行 (${runningShown.size})",
                                modifier = Modifier.padding(top = 2.dp, bottom = 4.dp),
                            )
                            runningShown.forEach { task ->
                                UnifiedTaskCard(
                                    task = task,
                                    highlight = true,
                                    onClick = { openTask(task) },
                                    onControl = { act -> quickControl(task, act) },
                                    onDelete = { deleteMapArtTarget = task },
                                    onOpenDispatch = { section = 2 },
                                )
                            }
                            if (otherShown.isNotEmpty()) {
                                SectionTitle(
                                    title = "历史与待处理 (${otherShown.size})",
                                    modifier = Modifier.padding(top = 6.dp, bottom = 4.dp),
                                )
                            }
                            otherShown.forEach { task ->
                                UnifiedTaskCard(
                                    task = task,
                                    highlight = false,
                                    onClick = { openTask(task) },
                                    onControl = { act -> quickControl(task, act) },
                                    onDelete = { deleteMapArtTarget = task },
                                    onOpenDispatch = { section = 2 },
                                )
                            }
                        } else {
                            shown.forEach { task ->
                                UnifiedTaskCard(
                                    task = task,
                                    highlight = unifiedStatusBucket(task.status) == "running",
                                    onClick = { openTask(task) },
                                    onControl = { act -> quickControl(task, act) },
                                    onDelete = { deleteMapArtTarget = task },
                                    onOpenDispatch = { section = 2 },
                                )
                            }
                        }
                    }
                }
            }
        }
            }
        }

        VmFloatingToast(
            text = toastText,
            tone = toastTone,
            onDismiss = { toastText = null },
            modifier = Modifier.align(Alignment.TopCenter).padding(top = 4.dp),
        )
    }

    deleteMapArtTarget?.let { target ->
        AlertDialog(
            onDismissRequest = { deleteMapArtTarget = null },
            containerColor = VmColors.Bg,
            title = { Text("删除地图画任务？", fontWeight = FontWeight.Bold) },
            text = { Text("确认删除「${target.name}」吗？") },
            confirmButton = {
                TextButton(onClick = {
                    deleteMapArtTarget = null
                    scope.launch {
                        val r = withContext(Dispatchers.IO) {
                            TasksDispatchApi.deleteMapArtTask(session.baseUrl, session.token, target.id)
                        }
                        when (r) {
                            is ApiResult.Ok -> {
                                toastText = "已删除「${target.name}」"
                                toastTone = NoticeTone.Success
                                reload += 1
                            }
                            is ApiResult.Err -> {
                                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                                else {
                                    toastText = r.message
                                    toastTone = NoticeTone.Danger
                                }
                            }
                        }
                    }
                }) { Text("确认删除", color = VmColors.Danger, fontWeight = FontWeight.Bold) }
            },
            dismissButton = {
                TextButton(onClick = { deleteMapArtTarget = null }) { Text("取消") }
            },
        )
    }

    if (showUploadMapArt) {
        ProjectionUploadDialog(
            session = session,
            onDismiss = { showUploadMapArt = false },
            onCreated = { reload += 1 },
        )
    }

    logisticsDetail?.let { item ->
        AlertDialog(
            onDismissRequest = { logisticsDetail = null },
            title = { Text(item.name.ifBlank { "物流任务" }) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    InfoRow("状态", item.statusLabel.ifBlank { mapStatusLabel(item.status) })
                    if (item.botName.isNotBlank()) InfoRow("负责 Bot", item.botName)
                    if (item.currentState.isNotBlank()) InfoRow("当前步骤", item.currentState)
                    if (item.loopCount > 0) InfoRow("循环次数", "${item.loopCount} 次")
                    if (item.progressText.isNotBlank()) InfoRow("进度摘要", item.progressText)
                    if (item.updatedAt.isNotBlank()) InfoRow("时间", formatTime(item.updatedAt))
                    if (item.errorMessage.isNotBlank()) {
                        ThinDivider()
                        Text(item.errorMessage, fontSize = 12.sp, color = VmColors.Danger)
                    }
                    Text(
                        "提示：物流模板编辑与启停目前请使用网页端「物流管理」。",
                        fontSize = 11.sp,
                        color = VmColors.Muted,
                        modifier = Modifier.padding(top = 4.dp),
                    )
                }
            },
            confirmButton = {
                if (item.botName.isNotBlank()) {
                    TextButton(onClick = {
                        val targetBot = item.bots.firstOrNull()?.botId.orEmpty().ifBlank { item.botName }
                        logisticsDetail = null
                        onOpenBot(targetBot)
                    }) {
                        Text("查看 Bot", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
                    }
                }
            },
            dismissButton = {
                TextButton(onClick = { logisticsDetail = null }) { Text("关闭") }
            },
        )
    }
}

@Composable
private fun TaskStatPill(
    modifier: Modifier,
    value: Int,
    label: String,
    selected: Boolean,
    activeFg: Color,
    activeBg: Color,
    onClick: () -> Unit,
) {
    val shape = RoundedCornerShape(14.dp)
    val bg = if (selected) activeBg else VmColors.Card
    val border = if (selected) activeFg.copy(alpha = 0.5f) else VmColors.Border
    val fg = if (selected || value > 0) activeFg else VmColors.Ink
    Column(
        modifier = modifier
            .clip(shape)
            .background(bg)
            .border(1.dp, border, shape)
            .clickable(onClick = onClick)
            .padding(horizontal = 10.dp, vertical = 8.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(
            value.toString(),
            fontSize = 18.sp,
            fontWeight = FontWeight.Bold,
            color = fg,
            maxLines = 1,
        )
        Text(
            label,
            fontSize = 11.sp,
            color = if (selected) activeFg else VmColors.Sec,
            maxLines = 1,
        )
    }
}

@Composable
private fun UnifiedTaskCard(
    task: UnifiedTaskItem,
    highlight: Boolean,
    onClick: () -> Unit,
    onControl: ((String) -> Unit)? = null,
    onDelete: (() -> Unit)? = null,
    onOpenDispatch: (() -> Unit)? = null,
) {
    val (typeFg, typeBg) = unifiedTypeColors(task.type)
    val statusColors = mapStatusColors(task.status)
    val bucket = unifiedStatusBucket(task.status)
    val showProgress = task.total > 0 || task.percent > 0.0 || bucket == "completed"
    val progressFrac = (task.percent / 100.0).toFloat().coerceIn(0f, 1f)
    val barColor = when (bucket) {
        "failed" -> VmColors.Danger
        "completed" -> VmColors.Success
        "paused", "queued" -> VmColors.Warning
        else -> VmColors.Accent
    }
    var showMenu by remember(task.id) { mutableStateOf(false) }
    val isMapArt = task.type.equals("map_art", ignoreCase = true)

    VmCard(
        padding = 12.dp,
        corner = 18.dp,
        borderColor = if (highlight) VmColors.Accent.copy(alpha = 0.48f) else VmColors.Border,
        bgColor = if (highlight) VmColors.Elev else VmColors.Card,
        modifier = Modifier.padding(bottom = 8.dp),
        onClick = onClick,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(
                Modifier.size(30.dp).clip(RoundedCornerShape(9.dp)).background(typeBg),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    painter = painterResource(unifiedTypeIcon(task.type)),
                    contentDescription = null,
                    tint = typeFg,
                    modifier = Modifier.size(16.dp),
                )
            }
            Column(Modifier.weight(1f).padding(start = 9.dp, end = 6.dp)) {
                Text(
                    task.name.ifBlank { "未命名任务" },
                    fontSize = 15.sp,
                    fontWeight = FontWeight.Bold,
                    color = VmColors.Ink,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                ) {
                    Text(
                        task.typeLabel.ifBlank { taskTypeLabelZh(task.type) },
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Medium,
                        color = typeFg,
                        maxLines = 1,
                    )
                    if (task.botName.isNotBlank()) {
                        Text("·", fontSize = 11.sp, color = VmColors.Muted)
                        Text(
                            task.botName,
                            fontSize = 11.sp,
                            color = VmColors.Sec,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    if (task.sizeX > 0 && task.sizeZ > 0) {
                        Text("·", fontSize = 11.sp, color = VmColors.Muted)
                        val dim = if (task.sizeY > 0) "${task.sizeX}×${task.sizeY}×${task.sizeZ}" else "${task.sizeX}×${task.sizeZ}"
                        Text(dim, fontSize = 11.sp, color = VmColors.Muted, maxLines = 1)
                    }
                }
            }
            StatusChip(
                text = task.statusLabel.ifBlank { mapStatusLabel(task.status) },
                fg = statusColors.fg,
                bg = statusColors.bg,
            )
            if (isMapArt && onControl != null) {
                Box {
                    Box(
                        Modifier
                            .padding(start = 4.dp)
                            .size(28.dp)
                            .clip(CircleShape)
                            .clickable { showMenu = true },
                        contentAlignment = Alignment.Center,
                    ) {
                        Icon(
                            painter = painterResource(R.drawable.ic_more_vert),
                            contentDescription = "更多操作",
                            tint = VmColors.Muted,
                            modifier = Modifier.size(16.dp),
                        )
                    }
                    DropdownMenu(expanded = showMenu, onDismissRequest = { showMenu = false }) {
                        if (bucket == "running") {
                            DropdownMenuItem(text = { Text("暂停") }, onClick = { showMenu = false; onControl("pause") })
                        }
                        if (bucket == "paused") {
                            DropdownMenuItem(text = { Text("继续") }, onClick = { showMenu = false; onControl("resume") })
                        }
                        if (bucket == "draft" || bucket == "queued") {
                            DropdownMenuItem(text = { Text("开始") }, onClick = { showMenu = false; onControl("start") })
                        }
                        if (bucket == "running" || bucket == "paused") {
                            DropdownMenuItem(text = { Text("停止", color = VmColors.Danger) }, onClick = { showMenu = false; onControl("stop") })
                        }
                        if (onOpenDispatch != null) {
                            DropdownMenuItem(text = { Text("前往调度中心派发") }, onClick = { showMenu = false; onOpenDispatch() })
                        }
                        if (bucket != "running" && onDelete != null) {
                            DropdownMenuItem(text = { Text("删除", color = VmColors.Danger) }, onClick = { showMenu = false; onDelete() })
                        }
                    }
                }
            }
        }

        if (showProgress) {
            Spacer(Modifier.height(9.dp))
            VmProgressBar(
                progress = if (bucket == "completed" && progressFrac <= 0f) 1f else progressFrac,
                height = 5.dp,
                color = barColor,
                errorTailFraction = if (bucket == "failed" && progressFrac < 1f) (1f - progressFrac) else 0f,
            )
        }

        Spacer(Modifier.height(7.dp))
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(
                task.progressText.ifBlank { formatPercent(task.percent) },
                fontSize = 12.sp,
                color = VmColors.Sec,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            Spacer(Modifier.width(8.dp))
            val timeIso = task.finishedAt.ifBlank { task.updatedAt }
            if (timeIso.isNotBlank()) {
                Text(
                    formatRelativeTime(timeIso),
                    fontSize = 11.sp,
                    color = VmColors.Muted,
                    maxLines = 1,
                )
            }
            Spacer(Modifier.width(2.dp))
            Icon(
                painter = painterResource(R.drawable.ic_chevron_right),
                contentDescription = null,
                tint = VmColors.Muted,
                modifier = Modifier.size(14.dp),
            )
        }

        if (bucket == "failed" && task.errorMessage.isNotBlank()) {
            Spacer(Modifier.height(4.dp))
            Text(
                task.errorMessage.lineSequence().firstOrNull()?.take(60).orEmpty(),
                fontSize = 11.sp,
                color = VmColors.Danger,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}
