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
 * 主页：GET /api/app/home/summary → 状态概览 + 当前任务 Hero 卡 + 三格统计（可点击跳转）+ 快捷入口 + 最近活动。
 */
@Composable
fun HomeScreen(
    session: Session,
    onOpenTask: (String) -> Unit,
    onOpenMf: () -> Unit,
    onOpenMcc: () -> Unit,
    onOpenTasks: () -> Unit,
    onOpenBot: (String) -> Unit = {},
    onOpenHub: () -> Unit = {},
    onUnauthorized: (String) -> Unit,
) {
    val cacheKey = "home:summary"
    val cached = remember {
        AppCache.get(cacheKey)?.let { raw -> runCatching { parseHomeSummary(JSONObject(raw)) }.getOrNull() }
    }
    var state by remember { mutableStateOf<UiState<HomeSummary>>(cached?.let { UiState.Success(it) } ?: UiState.Loading) }
    var reload by remember { mutableStateOf(0) }
    var cacheShown by remember { mutableStateOf(cached != null) }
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
                    cacheShown = false
                    cacheAt = AppCache.savedAt(cacheKey)
                    refreshErr = null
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

    // v0.4.0 A4：首页接 /api/app/revision 版本号轮询（1.5s 轻量检查，版本变了才 reload）。
    ContentRevisionEffect(session) { reload += 1 }

    Box(Modifier.fillMaxSize()) {
        when (val s = state) {
            is UiState.Loading -> LoadingView()
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
            is UiState.Success -> HomeContent(
                data = s.data,
                session = session,
                onOpenTask = onOpenTask,
                onOpenMf = onOpenMf,
                onOpenMcc = onOpenMcc,
                onOpenTasks = onOpenTasks,
                onOpenBot = onOpenBot,
                onOpenHub = onOpenHub,
                onRefresh = { reload += 1 },
                cacheShown = cacheShown,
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
    onOpenMf: () -> Unit,
    onOpenMcc: () -> Unit,
    onOpenTasks: () -> Unit,
    onOpenBot: (String) -> Unit,
    onOpenHub: () -> Unit,
    onRefresh: () -> Unit,
    cacheShown: Boolean,
    cacheAt: Long,
    refreshing: Boolean,
    refreshErr: String?,
) {
    var showWarehouseExact by remember { mutableStateOf(false) }

    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp)
            .padding(top = 6.dp, bottom = 14.dp),
    ) {
        if (cacheShown || refreshErr != null) {
            CacheBanner(savedAt = cacheAt, updating = refreshing, error = refreshErr)
        }

        // 顶部品牌与刷新栏（紧凑收紧垂直密度）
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
            )
            Spacer(Modifier.width(6.dp))
            RoundIconButton(R.drawable.ic_refresh, "刷新", onRefresh, size = 34.dp)
        }

        Spacer(Modifier.height(10.dp))

        // 当前任务 / 异常任务 Hero 卡
        val task = data.currentTask
        if (task != null) {
            HeroCard(
                task = task,
                onOpen = { onOpenTask(task.taskId) },
                onOpenBot = { onOpenBot(task.botName) },
            )
        } else {
            VmCard(padding = 14.dp, corner = 20.dp) {
                Text("暂无运行中的地图画任务", fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                Spacer(Modifier.height(4.dp))
                Text("当前没有正在执行的任务，你可以前往任务列表查看或启动。", fontSize = 12.sp, color = VmColors.Muted)
                Spacer(Modifier.height(10.dp))
                PillButton("前往任务列表", onClick = onOpenTasks, bg = VmColors.Accent, fg = VmColors.White, fontSize = 13, verticalPadding = 8.dp)
            }
        }

        Spacer(Modifier.height(10.dp))

        // 三格等高统计卡（统一数字基线；亿级大数默认缩写，点击仓库看精确值）
        Row(
            Modifier.fillMaxWidth().height(IntrinsicSize.Min),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            StatCell(
                modifier = Modifier.weight(1f).fillMaxHeight(),
                value = "${data.stats.onlineBots}/${data.stats.totalBots}",
                label = "在线 Bot",
                caption = "点此管理",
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

        SectionTitle("快捷入口", actionLabel = "全部功能 ›", onAction = onOpenHub, modifier = Modifier.padding(top = 8.dp, bottom = 4.dp))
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
                iconRes = R.drawable.ic_nav_manage,
                iconBg = VmColors.SuccessBg,
                iconFg = VmColors.Success,
                title = "MCC 实例",
                sub = "${data.quick.mccOnline}/${data.quick.mccTotal} 在线",
                onClick = onOpenMcc,
            )
        }
        Spacer(Modifier.height(8.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            QuickCard(
                modifier = Modifier.weight(1f),
                iconRes = R.drawable.ic_bolt,
                iconBg = VmColors.WarningBg,
                iconFg = VmColors.Warning,
                title = "任务排队",
                sub = "${data.quick.dispatchQueue} 排队中",
                onClick = onOpenTasks,
            )
            QuickCard(
                modifier = Modifier.weight(1f),
                iconRes = R.drawable.ic_image,
                iconBg = VmColors.InfoBg,
                iconFg = VmColors.Info,
                title = "地图画建造",
                sub = "${data.quick.mapArtRunning} 运行中",
                onClick = onOpenTasks,
            )
        }

        SectionTitle("最近活动", modifier = Modifier.padding(top = 10.dp, bottom = 4.dp))
        if (data.recentActivity.isEmpty()) {
            VmCard(padding = 12.dp, corner = 16.dp) {
                Text("暂无最近活动", fontSize = 13.sp, color = VmColors.Muted)
            }
        } else {
            VmCard(padding = 8.dp, corner = 16.dp) {
                data.recentActivity.forEachIndexed { idx, it ->
                    ActivityRow(it)
                    if (idx < data.recentActivity.lastIndex) {
                        ThinDivider(Modifier.padding(start = 34.dp, top = 2.dp, bottom = 2.dp))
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
                    Text("提示：卡片默认缩写显示，点击可随时查看完整精确数值。", fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 4.dp))
                }
            },
            confirmButton = {
                TextButton(onClick = { showWarehouseExact = false }) {
                    Text("知道了", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
                }
            },
        )
    }
}

@Composable
private fun HeroCard(task: HomeCurrentTask, onOpen: () -> Unit, onOpenBot: () -> Unit) {
    val st = task.status.lowercase()
    val isFailed = st == "failed" || st == "error" || st == "cancelled" || st == "canceled"
    val isPaused = st == "paused"
    val gradient = when {
        isFailed -> listOf(Color(0xFFC24136), Color(0xFF9E3027))
        isPaused -> listOf(Color(0xFFB57B26), Color(0xFF8C5D18))
        else -> listOf(VmColors.Accent, VmColors.AccentDeep)
    }
    val doneFraction = (task.percent / 100.0).toFloat().coerceIn(0f, 1f)
    val errTail = if (isFailed && doneFraction < 1f) (1f - doneFraction) else 0f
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
                    }
                    Text(
                        "${mapStatusLabel(task.status)} · 地图画",
                        fontSize = 11.sp,
                        color = VmColors.White,
                        maxLines = 1,
                    )
                }
            }
            Spacer(Modifier.weight(1f))
            Text("${task.sizeX} × ${task.sizeZ}", fontSize = 11.sp, color = Color.White.copy(alpha = 0.85f), maxLines = 1)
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
        Text(
            "${task.botName.ifBlank { "未分配 Bot" }} · ${shortId(task.taskId)}",
            fontSize = 11.sp,
            color = Color.White.copy(alpha = 0.82f),
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        Spacer(Modifier.height(7.dp))
        Row(verticalAlignment = Alignment.Bottom) {
            Text(
                formatPercent(task.percent),
                fontSize = 32.sp,
                fontWeight = FontWeight.Bold,
                color = VmColors.White,
                modifier = Modifier.weight(1f),
                maxLines = 1,
            )
            Column(horizontalAlignment = Alignment.End) {
                Text(
                    "${formatInt(task.placed)} / ${formatInt(task.total)} 块",
                    fontSize = 12.sp,
                    color = Color.White.copy(alpha = 0.92f),
                    maxLines = 1,
                )
                if (!isFailed && !isPaused) {
                    Text(
                        "${formatRate(task.rate)} · ${formatEta(task.etaSeconds)}",
                        fontSize = 10.sp,
                        color = Color.White.copy(alpha = 0.82f),
                        maxLines = 1,
                    )
                } else {
                    val missing = (task.total - task.placed).coerceAtLeast(0L)
                    Text(
                        if (missing > 0) "尚缺 ${formatInt(missing)} 块" else "等待排查",
                        fontSize = 10.sp,
                        color = Color.White.copy(alpha = 0.9f),
                        maxLines = 1,
                    )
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
                        isPaused -> "继续建造"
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
private fun ActivityRow(item: ActivityItem) {
    val (dotBg, dotColor, iconRes) = when (item.kind) {
        "map_art" -> Triple(VmColors.AccentSoft, VmColors.AccentDeep, R.drawable.ic_image)
        "bot" -> Triple(VmColors.SuccessBg, VmColors.Success, R.drawable.ic_terminal)
        "error" -> Triple(VmColors.DangerBg, VmColors.Danger, R.drawable.ic_warning)
        else -> Triple(VmColors.Track, VmColors.Muted, R.drawable.ic_bolt)
    }
    Row(
        Modifier.fillMaxWidth().padding(horizontal = 4.dp, vertical = 5.dp),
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
        Text(formatTime(item.time), fontSize = 10.sp, color = VmColors.Muted, maxLines = 1)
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
