package com.vmtools.app.ui

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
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
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.ProjectionBuildApi
import com.vmtools.app.data.ProjectionBuildConfig
import com.vmtools.app.data.ProjectionBuildTask
import com.vmtools.app.data.ProjectionBuildTaskListResponse
import com.vmtools.app.data.Session
import com.vmtools.app.data.projectionPrinterStatusSummary
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.Locale

/* ───────────────────────── 投影建造 2.0：列表页辅助 ───────────────────────── */

private enum class ProjectionBuildFilter(val label: String) {
    All("全部"), Running("运行中"), Paused("已暂停"), Completed("已完成"), Failed("失败")
}

/** 投影建造状态中文（与网页 ProjectionBuildView.statusLabel 同口径，8 个状态）。 */
private fun projectionStatusLabel(status: String): String = when (status.lowercase()) {
    "draft" -> "草稿"
    "pending" -> "待启动"
    "running" -> "运行中"
    "paused" -> "已暂停"
    "completed" -> "已完成"
    "failed" -> "失败"
    "stopped" -> "已停止"
    "cancelled", "canceled" -> "已取消"
    else -> status.ifBlank { "未知" }
}

private fun projectionMatchesFilter(task: ProjectionBuildTask, filter: ProjectionBuildFilter): Boolean {
    val st = task.status.lowercase()
    return when (filter) {
        ProjectionBuildFilter.All -> true
        ProjectionBuildFilter.Running -> st == "running"
        ProjectionBuildFilter.Paused -> st == "paused"
        ProjectionBuildFilter.Completed -> st == "completed"
        // 「失败」filter 收尾 failed 及两类非正常结束的终态
        ProjectionBuildFilter.Failed -> st == "failed" || st == "stopped" || st == "cancelled" || st == "canceled"
    }
}

/** 每张卡片的唯一主按钮（看当前状态下一步该做什么）。 */
private data class ProjectionPrimaryAction(val label: String, val action: String)

private fun projectionPrimaryAction(status: String): ProjectionPrimaryAction? = when (status.lowercase()) {
    "running" -> ProjectionPrimaryAction("暂停", "pause")
    "paused" -> ProjectionPrimaryAction("继续", "resume")
    "draft", "pending", "failed", "stopped", "cancelled", "canceled" -> ProjectionPrimaryAction("开始", "start")
    else -> null
}

private fun projectionProgress(task: ProjectionBuildTask): Float =
    if (task.totalBlocks <= 0L) 0f
    else (task.placedBlocks.toFloat() / task.totalBlocks.toFloat()).coerceIn(0f, 1f)

/**
 * v0.5.0 · 投影建造 2.0 整页（ProjectionBuildView → App）。
 *
 * 手机端不用网页的 6 列表格：卡片流（name+状态 → 进度条 → 三数字 → 尺寸/bot → 动态主按钮）
 * + 搜索 + 状态筛选 chip；点卡片展开 /status 详情；「＋ 新建」进两段式新建表单。
 */
@Composable
fun ProjectionBuildScreen(
    session: Session,
    onBack: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var showCreate by remember { mutableStateOf(false) }
    // v0.5.0 QA P2-1：新建表单打开时，系统返回键回列表页（不是直接跳功能中心）。
    BackHandler(enabled = showCreate) { showCreate = false }
    if (showCreate) {
        ProjectionBuildCreatePanel(
            session = session,
            onBack = { showCreate = false },
            onCreated = { showCreate = false },
            onUnauthorized = onUnauthorized,
        )
    } else {
        ProjectionBuildListPage(
            session = session,
            onBack = onBack,
            onUnauthorized = onUnauthorized,
            onNew = { showCreate = true },
        )
    }
}

/* ───────────────────────── 列表页 ───────────────────────── */

@Composable
private fun ProjectionBuildListPage(
    session: Session,
    onBack: () -> Unit,
    onUnauthorized: (String) -> Unit,
    onNew: () -> Unit,
) {
    var state by remember { mutableStateOf<UiState<ProjectionBuildTaskListResponse>>(UiState.Loading) }
    var reload by remember { mutableStateOf(0) }
    var refreshing by remember { mutableStateOf(false) }
    var refreshErr by remember { mutableStateOf<String?>(null) }
    var query by remember { mutableStateOf("") }
    var filter by remember { mutableStateOf(ProjectionBuildFilter.All) }
    var expandedId by remember { mutableStateOf<String?>(null) }
    var detailState by remember { mutableStateOf<UiState<ProjectionBuildTask>?>(null) }
    var detailReload by remember { mutableStateOf(0) }
    var busyTaskIds by remember { mutableStateOf<Set<String>>(emptySet()) }
    var toastMsg by remember { mutableStateOf<String?>(null) }
    var toastTone by remember { mutableStateOf(NoticeTone.Success) }
    var deleteTarget by remember { mutableStateOf<ProjectionBuildTask?>(null) }
    var botPickerTask by remember { mutableStateOf<ProjectionBuildTask?>(null) }
    var exactNumbers by remember { mutableStateOf<Pair<String, String>?>(null) }
    val scope = rememberCoroutineScope()

    // v0.5.0 QA P2-1：详情展开时，系统返回键先收起详情。
    BackHandler(enabled = expandedId != null) {
        expandedId = null
        detailState = null
    }

    fun showToast(text: String, tone: NoticeTone = NoticeTone.Success) {
        toastMsg = text
        toastTone = tone
    }

    // 列表拉取：reload 每次 +1 都重拉（手动刷新 / 操作后 / revision 变化）。
    LaunchedEffect(reload) {
        if (state !is UiState.Success) state = UiState.Loading
        refreshing = true
        val r = withContext(Dispatchers.IO) { ProjectionBuildApi.listTasks(session.baseUrl, session.token) }
        refreshing = false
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

    // 按 projection_build 分片精确监听，避免无关表变动触发重拉。
    ContentRevisionEffect(session, part = "projection_build") { reload += 1 }

    // 点卡片展开的 /status 详情（同字段 + printer_status）。
    LaunchedEffect(expandedId, reload, detailReload) {
        val id = expandedId
        if (id == null) {
            detailState = null
            return@LaunchedEffect
        }
        if (detailState !is UiState.Success) detailState = UiState.Loading
        val r = withContext(Dispatchers.IO) { ProjectionBuildApi.getTaskStatus(session.baseUrl, session.token, id) }
        when (r) {
            is ApiResult.Ok -> detailState = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (detailState !is UiState.Success) detailState = UiState.Error(r.message)
                else showToast("刷新详情失败：${r.message}", NoticeTone.Warning)
            }
        }
    }

    val doAction: (ProjectionBuildTask, String, String?) -> Unit = { task, action, botId ->
        if (task.taskId !in busyTaskIds) {
            busyTaskIds = busyTaskIds + task.taskId
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    when (action) {
                        "start" -> ProjectionBuildApi.startTask(session.baseUrl, session.token, task.taskId, botId)
                        "pause" -> ProjectionBuildApi.pauseTask(session.baseUrl, session.token, task.taskId)
                        "resume" -> ProjectionBuildApi.resumeTask(session.baseUrl, session.token, task.taskId)
                        "stop" -> ProjectionBuildApi.stopTask(session.baseUrl, session.token, task.taskId)
                        "delete" -> ProjectionBuildApi.deleteTask(session.baseUrl, session.token, task.taskId)
                        else -> ApiResult.Err("未知操作：$action")
                    }
                }
                busyTaskIds = busyTaskIds - task.taskId
                val label = when (action) {
                    "start" -> "开始"
                    "pause" -> "暂停"
                    "resume" -> "继续"
                    "stop" -> "停止"
                    "delete" -> "删除"
                    else -> action
                }
                when (r) {
                    is ApiResult.Ok -> {
                        // 关键：HTTP 200 不等于成功 —— 后端返回 success=false 时要展示 message。
                        if (!r.data.success) {
                            showToast("${label}失败：${r.data.message.ifBlank { "后端未说明原因" }}", NoticeTone.Danger)
                        } else {
                            showToast(if (action == "delete") "已删除" else "${label}成功")
                        }
                        reload += 1
                        detailReload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else showToast("${label}失败：${r.message}", NoticeTone.Danger)
                    }
                }
            }
        }
    }

    Box(Modifier.fillMaxSize()) {
        Column(
            Modifier
                .fillMaxSize()
                .navigationBarsPadding()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp)
                .padding(top = 10.dp, bottom = 96.dp),
        ) {
            PageHeader(
                title = "投影建造",
                subtitle = "Litematic 投影 3D 分层自动建造",
                onBack = onBack,
                trailing = {
                    RoundIconButton(
                        iconRes = R.drawable.ic_refresh,
                        contentDescription = "刷新",
                        onClick = { reload += 1 },
                        size = 34.dp,
                    )
                },
            )
            if (refreshErr != null) {
                VmNoticeBanner(
                    text = "刷新失败：$refreshErr（已显示上次数据）",
                    tone = NoticeTone.Danger,
                    modifier = Modifier.padding(bottom = 6.dp),
                )
            }
            when (val s = state) {
                is UiState.Loading -> LoadingView()
                is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
                is UiState.Success -> {
                    val tasks = s.data.tasks
                    val q = query.trim().lowercase()
                    val shown = tasks.filter { t ->
                        projectionMatchesFilter(t, filter) && (q.isEmpty() ||
                            t.name.lowercase().contains(q) || t.taskId.lowercase().contains(q))
                    }

                    Spacer(Modifier.height(4.dp))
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
                        Modifier
                            .fillMaxWidth()
                            .horizontalScroll(rememberScrollState())
                            .padding(top = 8.dp, bottom = 10.dp),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        ProjectionBuildFilter.values().forEach { f ->
                            val count = tasks.count { projectionMatchesFilter(it, f) }
                            VmFilterChip(
                                text = "${f.label} $count",
                                selected = filter == f,
                                onClick = { filter = f },
                            )
                        }
                    }

                    if (refreshing) {
                        Text("刷新中…", fontSize = 11.sp, color = VmColors.Muted)
                    }

                    when {
                        tasks.isEmpty() -> VmCard { EmptyView("暂无投影建造任务", hint = "点击下方「＋ 新建」创建第一个任务") }
                        shown.isEmpty() -> VmCard { EmptyView("没有匹配的任务", hint = "尝试调整搜索关键词或状态筛选") }
                        else -> shown.forEach { task ->
                            key(task.taskId) {
                            val isExpanded = expandedId == task.taskId
                            ProjectionTaskCard(
                                task = task,
                                expanded = isExpanded,
                                busy = task.taskId in busyTaskIds,
                                detailState = if (isExpanded) detailState else null,
                                onToggle = {
                                    if (isExpanded) {
                                        expandedId = null
                                        detailState = null
                                    } else {
                                        expandedId = task.taskId
                                        detailState = null
                                    }
                                },
                                onPrimary = {
                                    val primary = projectionPrimaryAction(task.status)
                                    if (primary != null) {
                                        if (primary.action == "start" && task.botId.isBlank()) {
                                            botPickerTask = task
                                        } else {
                                            doAction(task, primary.action, if (primary.action == "start") task.botId else null)
                                        }
                                    }
                                },
                                onStop = { doAction(task, "stop", null) },
                                onDelete = { deleteTarget = task },
                                onRetryDetail = { detailReload += 1 },
                                onShowExact = {
                                    exactNumbers = "已放置 / 已校验 / 总数" to
                                        "${formatInt(task.placedBlocks)} / ${formatInt(task.verifiedBlocks)} / ${formatInt(task.totalBlocks)}\n" +
                                        "失败 ${formatInt(task.failedBlocks)} · 跳过 ${formatInt(task.skippedBlocks)}"
                                },
                            )
                            }
                        }
                    }
                }
            }
        }

        // 底部浮动「＋ 新建」（低层、大命中区）。
        Box(
            Modifier
                .align(Alignment.BottomCenter)
                .fillMaxWidth()
                .navigationBarsPadding()
                .padding(start = 16.dp, end = 16.dp, top = 8.dp, bottom = 10.dp),
        ) {
            PillButton(
                text = "＋ 新建",
                onClick = onNew,
                modifier = Modifier.fillMaxWidth(),
                bg = VmColors.Accent,
                fg = VmColors.White,
                fontSize = 15,
                verticalPadding = 14.dp,
            )
        }

        VmFloatingToast(
            text = toastMsg,
            tone = toastTone,
            onDismiss = { toastMsg = null },
            modifier = Modifier.align(Alignment.TopCenter).padding(top = 54.dp),
        )
    }

    // 删除二次确认。
    val deleting = deleteTarget
    if (deleting != null) {
        AlertDialog(
            onDismissRequest = { deleteTarget = null },
            title = { Text("确认删除任务？") },
            text = {
                Text("将删除投影建造任务「${deleting.name.ifBlank { deleting.taskId }}」，删除后不可恢复。")
            },
            confirmButton = {
                TextButton(onClick = {
                    deleteTarget = null
                    doAction(deleting, "delete", null)
                }) {
                    Text("确认删除", color = VmColors.Danger, fontWeight = FontWeight.SemiBold)
                }
            },
            dismissButton = { TextButton(onClick = { deleteTarget = null }) { Text("取消") } },
        )
    }

    // 开始任务但 task.bot_id 为空 → 先选 bot（来自 GET /api/app/mf-bots 的 items，botId 非空者）。
    val pickTask = botPickerTask
    if (pickTask != null) {
        ProjectionBotPickerDialog(
            session = session,
            task = pickTask,
            onDismiss = { botPickerTask = null },
            onPick = { chosen ->
                botPickerTask = null
                doAction(pickTask, "start", chosen)
            },
            onUnauthorized = onUnauthorized,
        )
    }

    // 数字点开看精确值（§3-7：紧凑缩写 + 点开 AlertDialog）。
    exactNumbers?.let { (title, value) ->
        AlertDialog(
            onDismissRequest = { exactNumbers = null },
            title = { Text(title) },
            text = { Text(value) },
            confirmButton = { TextButton(onClick = { exactNumbers = null }) { Text("知道了") } },
        )
    }
}

/* ───────────────────────── 任务卡片 ───────────────────────── */

@Composable
private fun ProjectionTaskCard(
    task: ProjectionBuildTask,
    expanded: Boolean,
    busy: Boolean,
    detailState: UiState<ProjectionBuildTask>?,
    onToggle: () -> Unit,
    onPrimary: () -> Unit,
    onStop: () -> Unit,
    onDelete: () -> Unit,
    onRetryDetail: () -> Unit,
    onShowExact: () -> Unit,
) {
    var menuOpen by remember { mutableStateOf(false) }
    val statusColors = mapStatusColors(task.status)
    val primary = projectionPrimaryAction(task.status)
    val st = task.status.lowercase()
    val canStop = st == "running" || st == "paused"
    val pct = projectionProgress(task)

    VmCard(
        padding = 14.dp,
        corner = 20.dp,
        modifier = Modifier.padding(bottom = 10.dp),
        onClick = onToggle,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f).padding(end = 6.dp)) {
                Text(
                    task.name.ifBlank { "未命名任务" },
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Bold,
                    color = VmColors.Ink,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    "${shortId(task.taskId)} · 更新 ${formatTime(task.updatedAt)}",
                    fontSize = 11.sp,
                    color = VmColors.Muted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            StatusChip(projectionStatusLabel(task.status), statusColors.fg, statusColors.bg)
            Spacer(Modifier.width(2.dp))
            Box {
                RoundIconButton(
                    iconRes = R.drawable.ic_more_vert,
                    contentDescription = "更多操作",
                    onClick = { menuOpen = true },
                    size = 34.dp,
                )
                DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                    DropdownMenuItem(
                        text = { Text("停止", fontSize = 13.sp) },
                        enabled = canStop,
                        onClick = {
                            menuOpen = false
                            onStop()
                        },
                    )
                    DropdownMenuItem(
                        text = { Text("删除", fontSize = 13.sp, color = VmColors.Danger) },
                        onClick = {
                            menuOpen = false
                            onDelete()
                        },
                    )
                }
            }
        }

        Spacer(Modifier.height(8.dp))
        VmProgressBar(
            progress = pct,
            height = 6.dp,
            color = when {
                st == "completed" -> VmColors.Success
                st == "failed" -> VmColors.Danger
                else -> VmColors.Accent
            },
        )
        Row(
            Modifier.fillMaxWidth().padding(top = 5.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                "已放置 ${formatCompactCount(task.placedBlocks)} / 已校验 ${formatCompactCount(task.verifiedBlocks)} / 总数 ${formatCompactCount(task.totalBlocks)}",
                fontSize = 11.sp,
                color = VmColors.Sec,
                fontWeight = FontWeight.Medium,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).clickable(onClick = onShowExact),
            )
            Text(formatPercent(pct.toDouble() * 100.0), fontSize = 11.sp, color = VmColors.Muted)
        }
        Text(
            "失败 ${formatCompactCount(task.failedBlocks)} · 跳过 ${formatCompactCount(task.skippedBlocks)}",
            fontSize = 11.sp,
            color = VmColors.Muted,
        )
        Spacer(Modifier.height(3.dp))
        Text(
            "尺寸 ${task.sizeX} × ${task.sizeY} × ${task.sizeZ} · Bot ${task.botId.ifBlank { "未指定" }}",
            fontSize = 11.sp,
            color = VmColors.Sec,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        if (task.errorMessage.isNotBlank()) {
            Spacer(Modifier.height(3.dp))
            Text(
                "错误：${task.errorMessage.lineSequence().firstOrNull()?.take(80).orEmpty()}",
                fontSize = 11.sp,
                color = VmColors.Danger,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }

        Spacer(Modifier.height(8.dp))
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(
                if (expanded) "收起详情" else "查看详情",
                fontSize = 12.sp,
                color = VmColors.AccentDeep,
                fontWeight = FontWeight.SemiBold,
            )
            Spacer(Modifier.weight(1f))
            if (primary != null) {
                PillButton(
                    text = if (busy) "处理中…" else primary.label,
                    onClick = onPrimary,
                    enabled = !busy,
                    bg = if (primary.action == "pause") VmColors.Warning else VmColors.Accent,
                    fg = VmColors.White,
                    fontSize = 13,
                    verticalPadding = 8.dp,
                    horizontalPadding = 18.dp,
                )
            }
        }

        if (expanded) {
            ThinDivider(Modifier.padding(top = 10.dp))
            when (detailState) {
                null -> LoadingView(text = "正在加载详情…")
                is UiState.Loading -> LoadingView(text = "正在加载详情…")
                is UiState.Error -> ErrorView(detailState.message, onRetry = onRetryDetail)
                is UiState.Success -> ProjectionDetailContent(detailState.data)
            }
        }
    }
}

/** 展开的详情区：/status 返回的完整字段 + 配置摘要 + 错误信息 + printer_status。 */
@Composable
private fun ProjectionDetailContent(detail: ProjectionBuildTask) {
    val context = LocalContext.current
    val c = detail.config
    Column(Modifier.fillMaxWidth().padding(top = 4.dp)) {
        if (detail.description.isNotBlank()) {
            Text(detail.description, fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.padding(bottom = 4.dp))
        }
        InfoRow(
            "任务 ID",
            shortId(detail.taskId),
            maxLines = 1,
            onCopy = { copyToClipboard(context, "任务 ID", detail.taskId) },
        )
        ThinDivider()
        InfoRow("状态", projectionStatusLabel(detail.status))
        ThinDivider()
        InfoRow(
            "投影文件",
            detail.litematicPath.ifBlank { "—" },
            maxLines = 2,
            onCopy = { copyToClipboard(context, "投影文件路径", detail.litematicPath) },
        )
        ThinDivider()
        InfoRow("原点", "(${detail.originX}, ${detail.originY}, ${detail.originZ})")
        ThinDivider()
        InfoRow("尺寸", "${detail.sizeX} × ${detail.sizeY} × ${detail.sizeZ}")
        ThinDivider()
        InfoRow("Bot", detail.botId.ifBlank { "未指定" })
        ThinDivider()
        InfoRow("已放置", formatInt(detail.placedBlocks))
        ThinDivider()
        InfoRow("已校验", formatInt(detail.verifiedBlocks))
        ThinDivider()
        InfoRow("总数", formatInt(detail.totalBlocks))
        ThinDivider()
        InfoRow("失败 / 跳过", "${formatInt(detail.failedBlocks)} / ${formatInt(detail.skippedBlocks)}")
        ThinDivider()
        InfoRow("创建时间", formatTime(detail.createdAt))
        ThinDivider()
        InfoRow("开始时间", formatTime(detail.startedAt))
        ThinDivider()
        InfoRow("完成时间", formatTime(detail.completedAt))
        ThinDivider()
        InfoRow("更新时间", formatTime(detail.updatedAt))
        ThinDivider()
        InfoRow(
            "错误信息",
            detail.errorMessage.ifBlank { "—" },
            valueColor = if (detail.errorMessage.isNotBlank()) VmColors.Danger else VmColors.Muted,
            maxLines = 4,
        )
        ThinDivider()
        InfoRow(
            "printer 状态",
            projectionPrinterStatusSummary(detail.printerStatus).ifBlank { "—" },
            maxLines = 3,
        )

        Text(
            "配置摘要",
            fontSize = 13.sp,
            fontWeight = FontWeight.Bold,
            color = VmColors.Ink,
            modifier = Modifier.padding(top = 10.dp, bottom = 2.dp),
        )
        InfoRow("range", "${c.range}")
        InfoRow("blocksPerTick", "${c.blocksPerTick}")
        InfoRow("allow_scaffold", if (c.allowScaffold) "true（开启）" else "false（默认关闭）")
        InfoRow("stair_facing_mode", c.stairFacingMode.ifBlank { "stand" })
        InfoRow("verify", if (c.verify) "true" else "false")
    }
}

/* ───────────────────────── 开始前选 Bot ───────────────────────── */

@Composable
private fun ProjectionBotPickerDialog(
    session: Session,
    task: ProjectionBuildTask,
    onDismiss: () -> Unit,
    onPick: (String) -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    var bots by remember { mutableStateOf<List<MfBotItem>>(emptyList()) }
    var chosen by remember { mutableStateOf("") }
    var reload by remember { mutableStateOf(0) }

    LaunchedEffect(reload) {
        loading = true
        error = null
        when (val r = withContext(Dispatchers.IO) { ApiClient.fullBots(session.baseUrl, session.token) }) {
            is ApiResult.Ok -> {
                bots = r.data.items.filter { it.botId.isNotBlank() }
                if (chosen.isBlank() && bots.isNotEmpty()) chosen = bots.first().botId
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else error = "加载 Bot 列表失败：${r.message}"
            }
        }
        loading = false
    }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("选择 Bot 开始任务") },
        text = {
            Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
                Text(
                    "任务「${task.name.ifBlank { task.taskId }}」未指定 bot_id，开始前请选择一个 Mineflayer / Rust Bot：",
                    fontSize = 12.sp,
                    color = VmColors.Muted,
                )
                Spacer(Modifier.height(6.dp))
                when {
                    loading -> Row(verticalAlignment = Alignment.CenterVertically) {
                        CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp, color = VmColors.Accent)
                        Spacer(Modifier.width(8.dp))
                        Text("加载 Bot 列表…", fontSize = 12.sp, color = VmColors.Muted)
                    }
                    !error.isNullOrBlank() -> Column {
                        Text(error ?: "", fontSize = 12.sp, color = VmColors.Danger)
                        TextButton(onClick = { reload += 1 }) { Text("重试") }
                    }
                    bots.isEmpty() -> Text("没有可用的 Mineflayer Bot（botId 为空）", fontSize = 12.sp, color = VmColors.Muted)
                    else -> bots.forEach { b ->
                        Row(
                            Modifier.fillMaxWidth().clickable { chosen = b.botId }.padding(vertical = 3.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            RadioButton(
                                selected = chosen == b.botId,
                                onClick = { chosen = b.botId },
                            )
                            Column(Modifier.weight(1f)) {
                                Text(
                                    b.displayName.ifBlank { b.slug.ifBlank { b.botId } },
                                    fontSize = 13.sp,
                                    color = VmColors.Ink,
                                )
                                Text(b.botId, fontSize = 10.sp, color = VmColors.Muted)
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(
                onClick = { if (chosen.isNotBlank()) onPick(chosen) },
                enabled = chosen.isNotBlank() && !loading,
            ) {
                Text("开始", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("取消") } },
    )
}

/* ───────────────────────── 新建表单 ───────────────────────── */

private const val PROJECTION_BUILD_MAX_UPLOAD_BYTES = 50L * 1024L * 1024L

private data class LitematicPick(val name: String, val size: Long)

/**
 * v0.5.0 新建投影建造任务（两段式）：
 *  ① 投影文件：name + litematic_path（手输 + 选择 .litematic 上传）
 *  ② 原点与选项：origin x/y/z + bot 选择 + VmExpandableCard 折叠的高级参数
 */
@Composable
private fun ProjectionBuildCreatePanel(
    session: Session,
    onBack: () -> Unit,
    onCreated: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    var name by remember { mutableStateOf("") }
    var litematicPath by remember { mutableStateOf("") }
    var description by remember { mutableStateOf("") }
    var originX by remember { mutableStateOf("0") }
    var originY by remember { mutableStateOf("64") }
    var originZ by remember { mutableStateOf("0") }
    var botId by remember { mutableStateOf("") }
    var rangeText by remember { mutableStateOf("4") }
    var blocksPerTickText by remember { mutableStateOf("8") }
    var allowScaffold by remember { mutableStateOf(false) }
    var stairFacingMode by remember { mutableStateOf("stand") }
    var verify by remember { mutableStateOf(true) }
    var advancedOpen by remember { mutableStateOf(false) }

    var uploading by remember { mutableStateOf(false) }
    var uploadError by remember { mutableStateOf<String?>(null) }
    var uploaded by remember { mutableStateOf<ProjectionUploadResult?>(null) }
    var pickedName by remember { mutableStateOf("") }
    var pickedSize by remember { mutableStateOf(-1L) }
    var submitting by remember { mutableStateOf(false) }
    var submitError by remember { mutableStateOf<String?>(null) }

    var bots by remember { mutableStateOf<List<MfBotItem>>(emptyList()) }
    var botsLoading by remember { mutableStateOf(true) }
    var botsError by remember { mutableStateOf<String?>(null) }
    var botsReload by remember { mutableStateOf(0) }

    val busy = uploading || submitting

    LaunchedEffect(botsReload) {
        botsLoading = true
        botsError = null
        when (val r = withContext(Dispatchers.IO) { ApiClient.fullBots(session.baseUrl, session.token) }) {
            is ApiResult.Ok -> bots = r.data.items.filter { it.botId.isNotBlank() }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else botsError = "加载 Bot 列表失败：${r.message}"
            }
        }
        botsLoading = false
    }

    // 系统文件选择器（OpenDocument）→ 读 OpenableColumns.DISPLAY_NAME/SIZE → ≤50MB 校验 → 流式上传。
    val pickLauncher = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null && !uploading && !submitting) {
            scope.launch {
                uploading = true
                uploadError = null
                uploaded = null
                try {
                    val meta = withContext(Dispatchers.IO) { readLitematicMeta(context, uri) }
                    pickedName = meta.name
                    pickedSize = meta.size
                    val r = withContext(Dispatchers.IO) {
                        ProjectionApi.uploadProjection(
                            session.baseUrl,
                            session.token,
                            meta.name,
                            context.contentResolver,
                            uri,
                            meta.size,
                        )
                    }
                    when (r) {
                        is ApiResult.Ok -> {
                            uploaded = r.data
                            litematicPath = r.data.filePath
                            if (name.isBlank()) {
                                name = r.data.name.ifBlank { meta.name.removeSuffix(".litematic") }
                            }
                        }
                        is ApiResult.Err -> {
                            if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                            else uploadError = "上传失败：${r.message}"
                        }
                    }
                } catch (e: IllegalArgumentException) {
                    uploadError = e.message ?: "文件不符合要求"
                } catch (e: Exception) {
                    uploadError = "读取所选文件失败：${e.message ?: "未知错误"}"
                } finally {
                    uploading = false
                }
            }
        }
    }

    val submit: () -> Unit = {
        if (!busy) {
            val nm = name.trim()
            val path = litematicPath.trim()
            val ox = originX.trim().toIntOrNull()
            val oy = originY.trim().toIntOrNull()
            val oz = originZ.trim().toIntOrNull()
            val rg = rangeText.trim().toIntOrNull()
            val bpt = blocksPerTickText.trim().toIntOrNull()
            val err = when {
                nm.isBlank() -> "请填写任务名称"
                path.isBlank() -> "请填写 .litematic 路径（可点上方「选择 .litematic 上传」）"
                ox == null || oy == null || oz == null -> "origin_x / origin_y / origin_z 必须是整数"
                rg == null || rg !in 1..6 -> "range 必须是 1-6 的整数"
                bpt == null || bpt !in 1..64 -> "blocksPerTick 必须是 1-64 的整数"
                else -> null
            }
            if (err != null) {
                submitError = err
            } else {
                submitting = true
                submitError = null
                scope.launch {
                    val cfg = ProjectionBuildConfig(
                        range = rg!!,
                        blocksPerTick = bpt!!,
                        allowScaffold = allowScaffold,
                        stairFacingMode = stairFacingMode,
                        verify = verify,
                    )
                    val r = withContext(Dispatchers.IO) {
                        ProjectionBuildApi.createTask(
                            session.baseUrl,
                            session.token,
                            nm,
                            path,
                            ox!!,
                            oy!!,
                            oz!!,
                            if (botId.isBlank()) null else botId,
                            description.trim(),
                            cfg,
                        )
                    }
                    submitting = false
                    when (r) {
                        is ApiResult.Ok -> onCreated()
                        is ApiResult.Err -> {
                            if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                            else submitError = "创建失败：${r.message}"
                        }
                    }
                }
            }
        }
    }

    Column(
        Modifier
            .fillMaxSize()
            .navigationBarsPadding()
            .imePadding()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp)
            .padding(top = 10.dp, bottom = 24.dp),
    ) {
        PageHeader(
            title = "新建投影建造任务",
            subtitle = "① 投影文件 → ② 原点与选项",
            onBack = onBack,
        )

        SectionTitle("① 投影文件")
        OutlinedTextField(
            value = name,
            onValueChange = { name = it },
            label = { Text("任务名称") },
            placeholder = { Text("如 3×3×3 空心壳") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(14.dp),
            colors = vmTextFieldColors(),
        )
        Spacer(Modifier.height(6.dp))
        OutlinedTextField(
            value = litematicPath,
            onValueChange = { litematicPath = it },
            label = { Text(".litematic 路径") },
            placeholder = { Text("后端可读的 .litematic 绝对路径") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(14.dp),
            colors = vmTextFieldColors(),
        )
        Spacer(Modifier.height(6.dp))
        OutlinedPillButton(
            text = if (uploading) "上传解析中…" else "选择 .litematic 上传",
            onClick = { pickLauncher.launch(arrayOf("*/*")) },
            modifier = Modifier.fillMaxWidth(),
            enabled = !busy,
        )
        if (pickedName.isNotBlank()) {
            Text(
                "已选：$pickedName（${formatUploadFileSize(pickedSize)}）",
                fontSize = 11.sp,
                color = VmColors.Muted,
                modifier = Modifier.padding(top = 3.dp),
            )
        }
        if (uploading) {
            Row(Modifier.fillMaxWidth().padding(top = 5.dp), verticalAlignment = Alignment.CenterVertically) {
                CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp, color = VmColors.Accent)
                Spacer(Modifier.width(8.dp))
                Text("正在上传并解析投影…", fontSize = 12.sp, color = VmColors.Muted)
            }
        }
        if (!uploadError.isNullOrBlank()) {
            Text(uploadError ?: "", fontSize = 12.sp, color = VmColors.Danger, modifier = Modifier.padding(top = 5.dp))
        }
        uploaded?.let { u ->
            VmNoticeBanner(
                text = "已上传：${u.name.ifBlank { "未命名投影" }} · ${formatInt(u.totalBlocks)} 块 · ${u.sizeX}×${u.sizeY}×${u.sizeZ}",
                tone = NoticeTone.Success,
                modifier = Modifier.padding(top = 6.dp),
            )
            if (u.author.isNotBlank() || u.materialCount > 0) {
                Text(
                    "作者：${u.author.ifBlank { "—" }} · 材料需求 ${u.materialCount} 种",
                    fontSize = 11.sp,
                    color = VmColors.Muted,
                    modifier = Modifier.padding(top = 2.dp),
                )
            }
        }
        Spacer(Modifier.height(6.dp))
        OutlinedTextField(
            value = description,
            onValueChange = { description = it },
            label = { Text("描述（可选）") },
            singleLine = false,
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(14.dp),
            colors = vmTextFieldColors(),
        )

        SectionTitle("② 原点与选项")
        Text(
            "原点坐标 origin_x / origin_y / origin_z（默认 0 / 64 / 0）",
            fontSize = 11.sp,
            color = VmColors.Muted,
        )
        Row(
            Modifier.fillMaxWidth().padding(top = 2.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            OutlinedTextField(
                value = originX,
                onValueChange = { originX = it },
                label = { Text("origin_x") },
                singleLine = true,
                modifier = Modifier.weight(1f),
                shape = RoundedCornerShape(12.dp),
                colors = vmTextFieldColors(),
            )
            OutlinedTextField(
                value = originY,
                onValueChange = { originY = it },
                label = { Text("origin_y") },
                singleLine = true,
                modifier = Modifier.weight(1f),
                shape = RoundedCornerShape(12.dp),
                colors = vmTextFieldColors(),
            )
            OutlinedTextField(
                value = originZ,
                onValueChange = { originZ = it },
                label = { Text("origin_z") },
                singleLine = true,
                modifier = Modifier.weight(1f),
                shape = RoundedCornerShape(12.dp),
                colors = vmTextFieldColors(),
            )
        }

        Spacer(Modifier.height(8.dp))
        Text("Bot（可不选）", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
        when {
            botsLoading -> Text("加载 Bot 列表…", fontSize = 12.sp, color = VmColors.Muted)
            !botsError.isNullOrBlank() -> Row(verticalAlignment = Alignment.CenterVertically) {
                Text(botsError ?: "", fontSize = 12.sp, color = VmColors.Danger)
                TextButton(onClick = { botsReload += 1 }) { Text("重试") }
            }
            bots.isEmpty() -> Text("没有可选的 Mineflayer Bot（可留空）", fontSize = 12.sp, color = VmColors.Muted)
            else -> Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 2.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                VmFilterChip(text = "不指定", selected = botId.isBlank(), onClick = { botId = "" })
                bots.forEach { b ->
                    val label = b.displayName.ifBlank { b.slug.ifBlank { b.botId } }
                    VmFilterChip(
                        text = label,
                        selected = botId == b.botId,
                        onClick = { botId = b.botId },
                    )
                }
            }
        }
        if (botId.isNotBlank()) {
            Text("已选 bot_id：$botId", fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 2.dp))
        }

        Spacer(Modifier.height(10.dp))
        VmExpandableCard(
            title = "高级参数",
            subtitle = "range · blocksPerTick · allow_scaffold · stair_facing_mode · verify",
            expanded = advancedOpen,
            onToggle = { advancedOpen = !advancedOpen },
            badge = "可选",
        ) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedTextField(
                    value = rangeText,
                    onValueChange = { rangeText = it },
                    label = { Text("range（1-6）") },
                    singleLine = true,
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(12.dp),
                    colors = vmTextFieldColors(),
                )
                OutlinedTextField(
                    value = blocksPerTickText,
                    onValueChange = { blocksPerTickText = it },
                    label = { Text("blocksPerTick（1-64）") },
                    singleLine = true,
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(12.dp),
                    colors = vmTextFieldColors(),
                )
            }
            Text(
                "range 默认 4；blocksPerTick 默认 8",
                fontSize = 11.sp,
                color = VmColors.Muted,
                modifier = Modifier.padding(top = 2.dp),
            )
            VmSwitchRow(
                title = "允许脚手架（allow_scaffold）",
                subtitle = "默认关闭；开启后对无立足点层调用 scaffold_to 搭路（临时方块用完不要求拆）",
                checked = allowScaffold,
                onCheckedChange = { allowScaffold = it },
            )
            Text(
                "stair_facing_mode（楼梯朝向，默认 stand）",
                fontSize = 13.sp,
                fontWeight = FontWeight.Medium,
                color = VmColors.Ink,
                modifier = Modifier.padding(top = 4.dp),
            )
            VmSegmentedControl(
                options = listOf("stand", "none"),
                selectedIndex = if (stairFacingMode == "none") 1 else 0,
                onSelect = { stairFacingMode = if (it == 1) "none" else "stand" },
                modifier = Modifier.padding(top = 2.dp),
            )
            VmSwitchRow(
                title = "verify（完成后校验）",
                subtitle = "默认开启",
                checked = verify,
                onCheckedChange = { verify = it },
            )
        }

        if (submitError != null) {
            VmNoticeBanner(
                text = submitError ?: "",
                tone = NoticeTone.Danger,
                modifier = Modifier.padding(top = 8.dp),
            )
        }
        Spacer(Modifier.height(14.dp))
        PillButton(
            text = if (submitting) "创建中…" else "创建任务",
            onClick = submit,
            modifier = Modifier.fillMaxWidth(),
            bg = VmColors.Accent,
            fg = VmColors.White,
            enabled = !busy,
            fontSize = 15,
            verticalPadding = 13.dp,
        )
    }
}

/** 从 content:// 读 OpenableColumns.DISPLAY_NAME/SIZE（同 v0.4 ProjectionUpload 的口径）。 */
private fun readLitematicMeta(context: Context, uri: Uri): LitematicPick {
    val resolver = context.contentResolver
    var displayName: String? = null
    var declaredSize = -1L
    try {
        resolver.query(
            uri,
            arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE),
            null, null, null,
        )?.use { c ->
            if (c.moveToFirst()) {
                val ni = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (ni >= 0 && !c.isNull(ni)) displayName = c.getString(ni)
                val si = c.getColumnIndex(OpenableColumns.SIZE)
                if (si >= 0 && !c.isNull(si)) declaredSize = c.getLong(si)
            }
        }
    } catch (_: Exception) {
        // 查询失败就回退到 uri.lastPathSegment。
    }
    val name = displayName?.takeIf { it.isNotBlank() }
        ?: uri.lastPathSegment?.substringAfterLast('/')?.takeIf { it.isNotBlank() }
        ?: "projection.litematic"
    if (!name.lowercase().endsWith(".litematic")) {
        throw IllegalArgumentException("仅支持 .litematic 投影文件（当前：$name）")
    }
    var actualSize = -1L
    try {
        resolver.openAssetFileDescriptor(uri, "r")?.use { fd -> actualSize = fd.length } ?: run { actualSize = -1L }
    } catch (_: Exception) {
        actualSize = -1L
    }
    val size = when {
        declaredSize >= 0 -> declaredSize
        actualSize >= 0 -> actualSize
        else -> -1L
    }
    if (size > PROJECTION_BUILD_MAX_UPLOAD_BYTES) {
        throw IllegalArgumentException("文件过大（超过 50MB 上限），请选择更小的投影文件")
    }
    return LitematicPick(name, size)
}

private fun formatUploadFileSize(bytes: Long): String = when {
    bytes >= 1024L * 1024L -> String.format(Locale.US, "%.1f MB", bytes / 1024.0 / 1024.0)
    bytes >= 1024L -> String.format(Locale.US, "%.1f KB", bytes / 1024.0)
    bytes >= 0L -> "$bytes B"
    else -> "大小未知"
}
