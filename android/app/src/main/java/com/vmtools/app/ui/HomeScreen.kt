package com.vmtools.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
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
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ActivityItem
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.AppCache
import com.vmtools.app.data.HomeCurrentTask
import com.vmtools.app.data.HomeSummary
import com.vmtools.app.data.Session
import com.vmtools.app.data.parseHomeSummary
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.time.LocalTime

/**
 * 主页：GET /api/app/home/summary
 * - Hero 主卡跨全任务类型（地图画 / 投影建造 / 仓库扫描 / 物流 / 自动交易 / 手动工作），
 *   优先显示最新运行中任务，无运行中则显示上一个已完成/刚变更任务；
 * - 存在多个并发运行任务时，主卡下方紧凑提示条一键直达「任务中心」；
 * - 快捷入口去重收敛为高频直达（MF Bot / 投影建造 / 仓库扫描 / 自动交易），低频收进「全部功能」；
 * - 最近活动默认收起为 5 条，支持展开全部并点击直达；
 * - 仅监听 /api/app/revision 的 home 分片，平时同步只在顶栏 Chip 显示状态，不弹黄条挤跳布局。
 */
@Composable
fun HomeScreen(
    session: Session,
    onOpenTask: (String) -> Unit,
    onOpenProjection: () -> Unit = {},
    onOpenWarehouse: (String?) -> Unit = {},
    onOpenAutoTrade: () -> Unit = {},
    onOpenFollowPlayer: () -> Unit = {},
    onOpenMf: () -> Unit,
    onOpenMcc: () -> Unit,
    onOpenTasks: () -> Unit,
    onOpenBot: (String) -> Unit = {},
    onOpenHub: () -> Unit = {},
    onRunningCountChange: (Int) -> Unit = {},
    onUnauthorized: (String) -> Unit,
) {
    val cacheKey = "home:summary"
    val cached = remember {
        AppCache.get(cacheKey)?.let { raw -> runCatching { parseHomeSummary(JSONObject(raw)) }.getOrNull() }
    }
    var state by remember { mutableStateOf<UiState<HomeSummary>>(cached?.let { UiState.Success(it) } ?: UiState.Loading) }
    var reload by remember { mutableStateOf(0) }
    var cacheAt by remember { mutableStateOf(if (cached != null) AppCache.savedAt(cacheKey) else 0L) }
    var refreshing by remember { mutableStateOf(false) }
    var refreshErr by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(reload) {
        if (state !is UiState.Success) state = UiState.Loading
        refreshing = true
        val r = withContext(Dispatchers.IO) { ApiClient.homeSummaryRaw(session.baseUrl, session.token) }
        refreshing = false
        when (r) {
            is ApiResult.Ok -> {
                val parsed = runCatching { parseHomeSummary(JSONObject(r.data)) }.getOrNull()
                if (parsed != null) {
                    AppCache.put(cacheKey, r.data)
                    state = UiState.Success(parsed)
                    cacheAt = AppCache.savedAt(cacheKey)
                    refreshErr = null
                    onRunningCountChange(parsed.quick.totalRunning)
                } else if (state !is UiState.Success) {
                    state = UiState.Error("数据解析失败")
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (state is UiState.Success) refreshErr = r.message
                else state = UiState.Error(r.message)
            }
        }
    }

    // 仅监听 home 分片（聚合 Bot、地图画、投影、扫描、物流、自动交易、仓库状态）
    ContentRevisionEffect(session, part = "home") { reload += 1 }

    Box(Modifier.fillMaxSize()) {
        when (val s = state) {
            is UiState.Loading -> LoadingView()
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
            is UiState.Success -> HomeContent(
                data = s.data,
                session = session,
                onOpenTask = onOpenTask,
                onOpenProjection = onOpenProjection,
                onOpenWarehouse = onOpenWarehouse,
                onOpenAutoTrade = onOpenAutoTrade,
                onOpenFollowPlayer = onOpenFollowPlayer,
                onOpenMf = onOpenMf,
                onOpenMcc = onOpenMcc,
                onOpenTasks = onOpenTasks,
                onOpenBot = onOpenBot,
                onOpenHub = onOpenHub,
                onRefresh = { reload += 1 },
                cacheAt = cacheAt,
                refreshing = refreshing,
                refreshErr = refreshErr,
            )
        }
    }
}

@Composable
private fun HomeContent(
    data: HomeSummary,
    session: Session,
    onOpenTask: (String) -> Unit,
    onOpenProjection: () -> Unit,
    onOpenWarehouse: (String?) -> Unit,
    onOpenAutoTrade: () -> Unit,
    onOpenFollowPlayer: () -> Unit,
    onOpenMf: () -> Unit,
    onOpenMcc: () -> Unit,
    onOpenTasks: () -> Unit,
    onOpenBot: (String) -> Unit,
    onOpenHub: () -> Unit,
    onRefresh: () -> Unit,
    cacheAt: Long,
    refreshing: Boolean,
    refreshErr: String?,
) {
    var showWarehouseExact by remember { mutableStateOf(false) }
    var expandActivity by remember { mutableStateOf(false) }

    val openHeroTarget: (HomeCurrentTask) -> Unit = { task ->
        when (task.taskType.lowercase()) {
            "map_art" -> onOpenTask(task.taskId)
            "projection" -> onOpenProjection()
            "scan" -> onOpenWarehouse(task.warehouseId.ifBlank { null })
            "auto_trade" -> onOpenAutoTrade()
            "manual" -> if (task.botName.isNotBlank()) onOpenBot(task.botName) else onOpenTasks()
            else -> onOpenTasks()
        }
    }

    val openActivityTarget: (ActivityItem) -> Unit = { item ->
        when (item.kind.lowercase()) {
            "map_art" -> if (item.targetId.isNotBlank()) onOpenTask(item.targetId) else onOpenTasks()
            "projection" -> onOpenProjection()
            "scan" -> onOpenWarehouse(item.targetId.ifBlank { null })
            "auto_trade" -> onOpenAutoTrade()
            else -> onOpenTasks()
        }
    }

    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp)
            .padding(top = 6.dp, bottom = 14.dp),
    ) {
        // 仅在同步失败时展示提示条，平时同步中由顶栏徽章静默呈现，避免页面跳动
        if (refreshErr != null) {
            CacheBanner(savedAt = cacheAt, updating = false, error = refreshErr)
        }

        // 顶部品牌与刷新栏
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(
                Modifier.size(36.dp).clip(RoundedCornerShape(11.dp)).background(VmColors.Ink),
                contentAlignment = Alignment.Center,
            ) {
                Text("V", color = VmColors.White, fontSize = 17.sp, fontWeight = FontWeight.Bold)
            }
            Column(Modifier.weight(1f).padding(start = 10.dp, end = 6.dp)) {
                Text("VMTools", fontSize = 19.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, maxLines = 1)
                Text(
                    "${greetingText()}，${session.gameId}",
                    fontSize = 11.sp,
                    color = VmColors.Sec,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            StatusChip(
                text = if (refreshing) "同步中" else "${data.stats.onlineBots} 在线",
                fg = if (data.stats.onlineBots > 0) VmColors.Success else VmColors.Muted,
                bg = if (data.stats.onlineBots > 0) VmColors.SuccessBg else VmColors.Elev,
                modifier = Modifier.clip(RoundedCornerShape(99.dp)).clickable(onClick = onOpenMf),
            )
            Spacer(Modifier.width(6.dp))
            RoundIconButton(R.drawable.ic_refresh, "刷新", onRefresh, size = 34.dp)
        }

        Spacer(Modifier.height(10.dp))

        // 跨类型任务 Hero 卡（优先运行中，无运行中则显示上一个已完成/刚变更任务）
        val task = data.currentTask
        if (task != null) {
            HeroCard(
                task = task,
                onOpen = { openHeroTarget(task) },
                onOpenBot = { onOpenBot(task.botName) },
            )
            // 多任务并发提示：还有其他正在运行或暂停/排队任务时给出清晰直达条
            val extraRunning = (data.quick.totalRunning - if (task.status.lowercase() in setOf("running", "scanning")) 1 else 0).coerceAtLeast(0)
            if (extraRunning > 0 || data.pausedOrQueuedCount > 0) {
                Spacer(Modifier.height(7.dp))
                val tipText = when {
                    extraRunning > 0 && data.pausedOrQueuedCount > 0 ->
                        "另有 $extraRunning 个任务正在运行 · ${data.pausedOrQueuedCount} 个暂停/排队"
                    extraRunning > 0 ->
                        "另有 $extraRunning 个任务正在运行"
                    else ->
                        "有 ${data.pausedOrQueuedCount} 个任务暂停或排队中"
                }
                Row(
                    Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(12.dp))
                        .background(VmColors.Card)
                        .border(1.dp, VmColors.Border, RoundedCornerShape(12.dp))
                        .clickable(onClick = onOpenTasks)
                        .padding(horizontal = 12.dp, vertical = 7.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Box(
                        Modifier
                            .size(7.dp)
                            .clip(CircleShape)
                            .background(if (extraRunning > 0) VmColors.Accent else VmColors.Warning),
                    )
                    Spacer(Modifier.width(7.dp))
                    Text(
                        tipText,
                        fontSize = 12.sp,
                        color = VmColors.Ink,
                        fontWeight = FontWeight.Medium,
                        modifier = Modifier.weight(1f),
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text("查看全部 ›", fontSize = 11.sp, color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
                }
            }
        } else {
            VmCard(padding = 14.dp, corner = 20.dp) {
                Text("暂无任务记录", fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                Spacer(Modifier.height(4.dp))
                Text("当前没有运行或历史任务，可以前往任务中心创建或查看。", fontSize = 12.sp, color = VmColors.Muted)
                Spacer(Modifier.height(10.dp))
                PillButton("打开任务中心", onClick = onOpenTasks, bg = VmColors.Accent, fg = VmColors.White, fontSize = 13, verticalPadding = 8.dp)
            }
        }

        Spacer(Modifier.height(10.dp))

        // 三格等高统计卡（点击 Bot 进管理、点击仓库进精确弹窗并可一键进仓库扫描）
        Row(
            Modifier.fillMaxWidth().height(IntrinsicSize.Min),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            StatCell(
                modifier = Modifier.weight(1f).fillMaxHeight(),
                value = "${data.stats.onlineBots}/${data.stats.totalBots}",
                label = "在线 Bot",
                caption = "MF ${data.quick.mfOnline} · MCC ${data.quick.mccOnline}",
                onClick = onOpenMf,
            )
            StatCell(
                modifier = Modifier.weight(1f).fillMaxHeight(),
                value = formatCompactCount(data.stats.onlinePlayers.toLong()),
                label = "在线玩家",
                caption = "当前服",
            )
            StatCell(
                modifier = Modifier.weight(1f).fillMaxHeight(),
                value = data.stats.warehouses.toString(),
                label = "仓库",
                caption = "共 ${formatCompactCount(data.stats.totalItems)} 件",
                onClick = { showWarehouseExact = true },
            )
        }

        // 高频直达入口（去重：底部 Tab 已有「任务中心」，这里直达高频子系统）
        SectionTitle(
            title = "快捷入口",
            actionLabel = "全部功能 ›",
            onAction = onOpenHub,
            modifier = Modifier.padding(top = 8.dp, bottom = 4.dp),
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            QuickCard(
                modifier = Modifier.weight(1f),
                iconRes = R.drawable.ic_terminal,
                iconBg = VmColors.AccentSoft,
                iconFg = VmColors.AccentDeep,
                title = "MF Bot",
                sub = "${data.quick.mfOnline}/${data.quick.mfTotal} 在线",
                onClick = onOpenMf,
            )
            QuickCard(
                modifier = Modifier.weight(1f),
                iconRes = R.drawable.ic_bolt,
                iconBg = VmColors.InfoBg,
                iconFg = VmColors.Info,
                title = "投影建造",
                sub = if (data.quick.projectionRunning > 0) "${data.quick.projectionRunning} 运行中" else "3D 分层",
                onClick = onOpenProjection,
            )
        }
        Spacer(Modifier.height(8.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            QuickCard(
                modifier = Modifier.weight(1f),
                iconRes = R.drawable.ic_folder,
                iconBg = VmColors.SuccessBg,
                iconFg = VmColors.Success,
                title = "仓库扫描",
                sub = if (data.quick.scanRunning > 0) "${data.quick.scanRunning} 扫描中" else "查库存/扫描",
                onClick = { onOpenWarehouse(null) },
            )
            QuickCard(
                modifier = Modifier.weight(1f),
                iconRes = R.drawable.ic_terminal,
                iconBg = VmColors.WarningBg,
                iconFg = VmColors.Warning,
                title = "自动交易",
                sub = if (data.quick.autoTradeRunning > 0) "${data.quick.autoTradeRunning} 交易中" else "配置/状态",
                onClick = onOpenAutoTrade,
            )
        }
        Spacer(Modifier.height(8.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            QuickCard(
                modifier = Modifier.weight(1f),
                iconRes = R.drawable.ic_nav_profile,
                iconBg = VmColors.InfoBg,
                iconFg = VmColors.Info,
                title = "自动追随",
                sub = "被追随者/Bot",
                onClick = onOpenFollowPlayer,
            )
            QuickCard(
                modifier = Modifier.weight(1f),
                iconRes = R.drawable.ic_nav_manage,
                iconBg = VmColors.AccentSoft,
                iconFg = VmColors.AccentDeep,
                title = "全部功能",
                sub = "任务/玩家/监控",
                onClick = onOpenHub,
            )
        }

        // 最近活动（默认展示前 5 条，收起过长历史；点击条目可直达对应页面）
        val activities = data.recentActivity
        val hasMoreActivity = activities.size > 5
        val shownActivities = if (expandActivity) activities else activities.take(5)
        SectionTitle(
            title = "最近活动",
            actionLabel = if (hasMoreActivity) (if (expandActivity) "收起" else "展开全部 (${activities.size})") else null,
            onAction = if (hasMoreActivity) ({ expandActivity = !expandActivity }) else null,
            modifier = Modifier.padding(top = 10.dp, bottom = 4.dp),
        )
        if (shownActivities.isEmpty()) {
            VmCard(padding = 12.dp, corner = 16.dp) {
                Text("暂无最近活动", fontSize = 13.sp, color = VmColors.Muted)
            }
        } else {
            VmCard(padding = 6.dp, corner = 16.dp) {
                shownActivities.forEachIndexed { idx, it ->
                    ActivityRow(it, onClick = { openActivityTarget(it) })
                    if (idx < shownActivities.lastIndex) {
                        ThinDivider(Modifier.padding(start = 34.dp, top = 1.dp, bottom = 1.dp))
                    }
                }
            }
        }

        Spacer(Modifier.height(8.dp))
        Text(
            "更新于 ${formatTime(data.generatedAt)}",
            fontSize = 11.sp,
            color = VmColors.Muted,
            modifier = Modifier.padding(horizontal = 4.dp),
        )
    }

    if (showWarehouseExact) {
        AlertDialog(
            onDismissRequest = { showWarehouseExact = false },
            title = { Text("仓库库存精确统计") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    InfoRow("仓库总数", "${formatInt(data.stats.warehouses.toLong())} 个")
                    ThinDivider()
                    InfoRow("物品总件数", "${formatInt(data.stats.totalItems)} 件")
                    if (data.quick.scanRunning > 0) {
                        ThinDivider()
                        InfoRow("正在扫描", "${data.quick.scanRunning} 个任务")
                    }
                    Text(
                        "卡片默认缩写显示，可直接进入仓库扫描查看详情。",
                        fontSize = 11.sp,
                        color = VmColors.Muted,
                        modifier = Modifier.padding(top = 4.dp),
                    )
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    showWarehouseExact = false
                    onOpenWarehouse(null)
                }) {
                    Text("进入仓库扫描", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
                }
            },
            dismissButton = {
                TextButton(onClick = { showWarehouseExact = false }) {
                    Text("关闭")
                }
            },
        )
    }
}

@Composable
private fun HeroCard(task: HomeCurrentTask, onOpen: () -> Unit, onOpenBot: () -> Unit) {
    val st = task.status.lowercase()
    val isFailed = st == "failed" || st == "error" || st == "cancelled" || st == "canceled" || st == "stopped"
    val isPaused = st == "paused" || st == "pending" || st == "queued"
    val isCompleted = st == "completed" || st == "finished"
    val isRunning = st == "running" || st == "scanning"
    val gradient = when {
        isFailed -> listOf(Color(0xFFC24136), Color(0xFF9E3027))
        isPaused -> listOf(Color(0xFFB57B26), Color(0xFF8C5D18))
        isCompleted -> listOf(Color(0xFF427552), Color(0xFF2F573B))
        else -> listOf(VmColors.Accent, VmColors.AccentDeep)
    }
    val hasQuant = task.total > 0L
    val doneFraction = when {
        isCompleted && !hasQuant -> 1f
        else -> (task.percent / 100.0).toFloat().coerceIn(0f, 1f)
    }
    val errTail = if (isFailed && hasQuant && doneFraction < 1f) (1f - doneFraction) else 0f
    val typeText = task.typeLabel.ifBlank { taskTypeLabelZh(task.taskType) }
    val statusText = task.statusLabel.ifBlank { mapStatusLabel(task.status) }
    val dimText = when {
        task.sizeX > 0 && task.sizeY > 0 && task.sizeZ > 0 -> "${task.sizeX} × ${task.sizeY} × ${task.sizeZ}"
        task.sizeX > 0 && task.sizeZ > 0 -> "${task.sizeX} × ${task.sizeZ}"
        else -> ""
    }
    val timeIso = task.finishedAt.ifBlank { task.updatedAt }
    val unitLabel = if (task.taskType.lowercase() == "scan") "容器" else "块"
    val shape = RoundedCornerShape(22.dp)

    Column(
        Modifier
            .fillMaxWidth()
            .clip(shape)
            .background(Brush.linearGradient(gradient))
            .clickable(onClick = onOpen)
            .padding(horizontal = 16.dp, vertical = 13.dp),
    ) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Box(
                Modifier
                    .clip(RoundedCornerShape(99.dp))
                    .background(Color.White.copy(alpha = 0.22f))
                    .padding(horizontal = 9.dp, vertical = 2.dp),
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (isFailed) {
                        Icon(
                            painter = painterResource(R.drawable.ic_warning),
                            contentDescription = null,
                            tint = VmColors.White,
                            modifier = Modifier.size(12.dp),
                        )
                        Spacer(Modifier.width(4.dp))
                    } else if (isCompleted) {
                        Icon(
                            painter = painterResource(R.drawable.ic_check_circle),
                            contentDescription = null,
                            tint = VmColors.White,
                            modifier = Modifier.size(12.dp),
                        )
                        Spacer(Modifier.width(4.dp))
                    }
                    Text(
                        "$statusText · $typeText",
                        fontSize = 11.sp,
                        color = VmColors.White,
                        maxLines = 1,
                    )
                }
            }
            Spacer(Modifier.weight(1f))
            if (dimText.isNotBlank()) {
                Text(dimText, fontSize = 11.sp, color = Color.White.copy(alpha = 0.85f), maxLines = 1)
            } else if (timeIso.isNotBlank()) {
                Text(formatRelativeTime(timeIso), fontSize = 11.sp, color = Color.White.copy(alpha = 0.85f), maxLines = 1)
            }
        }
        Spacer(Modifier.height(7.dp))
        Text(
            task.name.ifBlank { "未命名任务" },
            fontSize = 20.sp,
            fontWeight = FontWeight.Bold,
            color = VmColors.White,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        val subLine = buildList {
            add(task.botName.ifBlank { "未分配 Bot" })
            if (task.taskId.isNotBlank()) add(shortId(task.taskId))
            if (timeIso.isNotBlank() && dimText.isNotBlank()) {
                val verb = when {
                    isCompleted -> "完成于 "
                    isFailed -> "中断于 "
                    else -> "更新于 "
                }
                add("$verb${formatRelativeTime(timeIso)}")
            }
        }.joinToString(" · ")
        Text(
            subLine,
            fontSize = 11.sp,
            color = Color.White.copy(alpha = 0.82f),
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )

        Spacer(Modifier.height(7.dp))
        if (hasQuant || task.percent > 0.0 || isCompleted) {
            Row(verticalAlignment = Alignment.Bottom) {
                Text(
                    formatPercent(if (isCompleted && !hasQuant && task.percent <= 0.0) 100.0 else task.percent),
                    fontSize = 32.sp,
                    fontWeight = FontWeight.Bold,
                    color = VmColors.White,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                )
                Column(horizontalAlignment = Alignment.End) {
                    if (hasQuant) {
                        Text(
                            "${formatInt(task.placed)} / ${formatInt(task.total)} $unitLabel",
                            fontSize = 12.sp,
                            color = Color.White.copy(alpha = 0.92f),
                            maxLines = 1,
                        )
                    } else if (task.progressText.isNotBlank()) {
                        Text(
                            task.progressText,
                            fontSize = 12.sp,
                            color = Color.White.copy(alpha = 0.92f),
                            maxLines = 1,
                        )
                    }
                    when {
                        isRunning && task.rate > 0.0 -> Text(
                            "${formatRate(task.rate)} · ${formatEta(task.etaSeconds)}",
                            fontSize = 10.sp,
                            color = Color.White.copy(alpha = 0.82f),
                            maxLines = 1,
                        )
                        isCompleted -> Text(
                            "上一个已完成任务",
                            fontSize = 10.sp,
                            color = Color.White.copy(alpha = 0.88f),
                            maxLines = 1,
                        )
                        isFailed || isPaused -> {
                            val missing = (task.total - task.placed).coerceAtLeast(0L)
                            Text(
                                if (hasQuant && missing > 0) "尚缺 ${formatInt(missing)} $unitLabel" else "等待排查",
                                fontSize = 10.sp,
                                color = Color.White.copy(alpha = 0.9f),
                                maxLines = 1,
                            )
                        }
                    }
                }
            }
            Spacer(Modifier.height(6.dp))
            VmProgressBar(
                progress = doneFraction,
                height = 6.dp,
                color = VmColors.White,
                trackColor = Color.White.copy(alpha = 0.25f),
                errorTailFraction = errTail,
                errorColor = Color.White.copy(alpha = 0.35f),
            )
        } else {
            Text(
                task.progressText.ifBlank { if (isRunning) "任务正在执行中" else statusText },
                fontSize = 15.sp,
                fontWeight = FontWeight.SemiBold,
                color = Color.White.copy(alpha = 0.95f),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }

        Spacer(Modifier.height(9.dp))
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(
                Modifier
                    .clip(RoundedCornerShape(99.dp))
                    .background(Color.White.copy(alpha = 0.22f))
                    .clickable(onClick = onOpen)
                    .padding(horizontal = 11.dp, vertical = 5.dp),
            ) {
                Text(
                    when {
                        isFailed -> "查看原因 / 补建"
                        isPaused -> "查看 / 继续"
                        isCompleted -> "查看成果"
                        else -> "查看详情"
                    },
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = VmColors.White,
                    maxLines = 1,
                )
            }
            if (task.botName.isNotBlank()) {
                Box(
                    Modifier
                        .clip(RoundedCornerShape(99.dp))
                        .border(1.dp, Color.White.copy(alpha = 0.45f), RoundedCornerShape(99.dp))
                        .clickable(onClick = onOpenBot)
                        .padding(horizontal = 10.dp, vertical = 5.dp),
                ) {
                    Text(
                        "管理 Bot",
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Medium,
                        color = VmColors.White,
                        maxLines = 1,
                    )
                }
            }
            Spacer(Modifier.weight(1f))
            Icon(
                painter = painterResource(R.drawable.ic_chevron_right),
                contentDescription = "进入详情",
                tint = VmColors.White.copy(alpha = 0.85f),
                modifier = Modifier.size(16.dp),
            )
        }
    }
}

@Composable
private fun StatCell(
    modifier: Modifier,
    value: String,
    label: String,
    caption: String? = null,
    onClick: (() -> Unit)? = null,
) {
    val shape = RoundedCornerShape(16.dp)
    Column(
        modifier = modifier
            .clip(shape)
            .background(VmColors.Card)
            .border(1.dp, VmColors.Border, shape)
            .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier)
            .padding(horizontal = 11.dp, vertical = 9.dp),
        verticalArrangement = Arrangement.Top,
    ) {
        Text(
            value,
            fontSize = 19.sp,
            lineHeight = 22.sp,
            fontWeight = FontWeight.Bold,
            color = VmColors.Ink,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        Spacer(Modifier.height(2.dp))
        Text(label, fontSize = 11.sp, color = VmColors.Sec, fontWeight = FontWeight.Medium, maxLines = 1)
        if (!caption.isNullOrBlank()) {
            Text(
                caption,
                fontSize = 10.sp,
                color = if (onClick != null) VmColors.AccentDeep else VmColors.Muted,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@Composable
private fun QuickCard(
    modifier: Modifier,
    iconRes: Int,
    iconBg: Color,
    iconFg: Color,
    title: String,
    sub: String,
    onClick: () -> Unit,
) {
    val shape = RoundedCornerShape(16.dp)
    Row(
        modifier = modifier
            .clip(shape)
            .background(VmColors.Card)
            .border(1.dp, VmColors.Border, shape)
            .clickable(onClick = onClick)
            .padding(horizontal = 10.dp, vertical = 9.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            Modifier.size(34.dp).clip(RoundedCornerShape(10.dp)).background(iconBg),
            contentAlignment = Alignment.Center,
        ) {
            Icon(
                painter = painterResource(iconRes),
                contentDescription = null,
                tint = iconFg,
                modifier = Modifier.size(18.dp),
            )
        }
        Column(Modifier.weight(1f).padding(start = 9.dp)) {
            Text(title, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(sub, fontSize = 10.sp, color = VmColors.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}

@Composable
private fun ActivityRow(item: ActivityItem, onClick: () -> Unit) {
    val (dotBg, dotColor, iconRes) = when (item.kind.lowercase()) {
        "map_art" -> Triple(VmColors.AccentSoft, VmColors.AccentDeep, R.drawable.ic_image)
        "projection" -> Triple(VmColors.InfoBg, VmColors.Info, R.drawable.ic_bolt)
        "scan" -> Triple(VmColors.SuccessBg, VmColors.Success, R.drawable.ic_folder)
        "auto_trade" -> Triple(VmColors.WarningBg, VmColors.Warning, R.drawable.ic_terminal)
        "bot" -> Triple(VmColors.SuccessBg, VmColors.Success, R.drawable.ic_terminal)
        "error" -> Triple(VmColors.DangerBg, VmColors.Danger, R.drawable.ic_warning)
        else -> Triple(VmColors.Track, VmColors.Muted, R.drawable.ic_bolt)
    }
    Row(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .clickable(onClick = onClick)
            .padding(horizontal = 6.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(24.dp).clip(CircleShape).background(dotBg), contentAlignment = Alignment.Center) {
            Icon(
                painter = painterResource(iconRes),
                contentDescription = null,
                tint = dotColor,
                modifier = Modifier.size(13.dp),
            )
        }
        Text(
            item.text,
            fontSize = 12.sp,
            color = VmColors.Ink,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f).padding(start = 8.dp),
        )
        Spacer(Modifier.width(6.dp))
        Text(formatRelativeTime(item.time), fontSize = 10.sp, color = VmColors.Muted, maxLines = 1)
    }
}

private fun greetingText(): String {
    val hour = LocalTime.now().hour
    return when {
        hour in 5..11 -> "上午好"
        hour in 12..17 -> "下午好"
        hour in 18..22 -> "晚上好"
        else -> "夜深了"
    }
}
