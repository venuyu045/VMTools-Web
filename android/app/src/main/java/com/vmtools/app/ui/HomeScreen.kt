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
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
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
import androidx.compose.ui.text.font.FontWeight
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
 * 主页：GET /api/app/home/summary → 三格统计 + 当前任务 hero 卡 + 快捷入口 + 最近活动。
 * 加载失败显示错误态 + 重试；刷新按钮重新拉取。
 */
@Composable
fun HomeScreen(
    session: Session,
    onOpenTask: (String) -> Unit,
    onOpenMf: () -> Unit,
    onOpenMcc: () -> Unit,
    onOpenTasks: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    val cacheKey = "home:summary"
    // A2：先同步读本地缓存（有缓存立即显示，不闪 Loading），再后台拉新。
    val cached = remember { AppCache.get(cacheKey)?.let { raw -> runCatching { parseHomeSummary(JSONObject(raw)) }.getOrNull() } }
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
                // C5：刷新失败保留旧数据，只提示小错误（不清屏）。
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
    onRefresh: () -> Unit,
    cacheShown: Boolean,
    cacheAt: Long,
    refreshing: Boolean,
    refreshErr: String?,
) {
    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp).padding(top = 10.dp, bottom = 28.dp),
    ) {
        if (cacheShown || refreshErr != null) {
            CacheBanner(savedAt = cacheAt, updating = refreshing, error = refreshErr)
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(
                Modifier.size(40.dp).clip(RoundedCornerShape(14.dp)).background(VmColors.Ink),
                contentAlignment = Alignment.Center,
            ) {
                Text("V", color = VmColors.White, fontSize = 17.sp, fontWeight = FontWeight.Bold)
            }
            Column(Modifier.weight(1f).padding(start = 10.dp)) {
                Text("VMTools", fontSize = 22.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                Text("你好，${session.gameId}", fontSize = 12.sp, color = VmColors.Sec)
            }
            RoundIconButton(R.drawable.ic_refresh, "刷新", onRefresh)
        }

        Spacer(Modifier.height(14.dp))
        Text(greetingText(), fontSize = 26.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
        Text("服务器运行正常，${data.stats.onlineBots} 个 Bot 在线", fontSize = 13.sp, color = VmColors.Muted)

        Spacer(Modifier.height(14.dp))
        val task = data.currentTask
        if (task != null) {
            HeroCard(task, onOpen = { onOpenTask(task.taskId) })
        } else {
            VmCard {
                Text("暂无运行中的地图画任务", fontSize = 16.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                Spacer(Modifier.height(4.dp))
                Text("当前没有正在进行的任务，可去任务列表查看全部任务。", fontSize = 13.sp, color = VmColors.Muted)
                Spacer(Modifier.height(10.dp))
                PillButton("查看任务列表", onClick = onOpenTasks)
            }
        }

        Spacer(Modifier.height(14.dp))
        // A1：Row 取 IntrinsicSize.Min 高度，三个 StatCell fillMaxHeight → 三卡等高（「仓库」不再高一截）。
        Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            StatCell(Modifier.weight(1f).fillMaxHeight(), "${data.stats.onlineBots} / ${data.stats.totalBots}", "在线 Bot")
            StatCell(Modifier.weight(1f).fillMaxHeight(), data.stats.onlinePlayers.toString(), "在线玩家")
            StatCell(Modifier.weight(1f).fillMaxHeight(), data.stats.warehouses.toString(), "仓库", "物品 ${formatInt(data.stats.totalItems)}")
        }

        SectionTitle("快捷入口")
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            QuickCard(
                Modifier.weight(1f), "MF", VmColors.AccentSoft, VmColors.Accent,
                "MF Bot 管理", "${data.quick.mfOnline} 在线 / ${data.quick.mfTotal} 实例", onOpenMf,
            )
            QuickCard(
                Modifier.weight(1f), "MC", VmColors.SuccessBg, VmColors.Success,
                "MCC 管理", "${data.quick.mccOnline} 在线 / ${data.quick.mccTotal} 实例", onOpenMcc,
            )
        }
        Spacer(Modifier.height(10.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            QuickCard(
                Modifier.weight(1f), "调", VmColors.WarningBg, VmColors.Warning,
                "调度中心", "${data.quick.dispatchQueue} 个任务排队", onOpenTasks,
            )
            QuickCard(
                Modifier.weight(1f), "图", VmColors.DangerBg, VmColors.Danger,
                "地图画建造", "${data.quick.mapArtRunning} 个任务运行中", onOpenTasks,
            )
        }

        SectionTitle("最近活动")
        if (data.recentActivity.isEmpty()) {
            EmptyView("暂无最近活动")
        } else {
            data.recentActivity.forEach { ActivityRow(it) }
        }

        Spacer(Modifier.height(8.dp))
        Text("更新于 ${formatTime(data.generatedAt)}", fontSize = 11.sp, color = VmColors.Muted)
    }
}

@Composable
private fun HeroCard(task: HomeCurrentTask, onOpen: () -> Unit) {
    val shape = RoundedCornerShape(30.dp)
    Column(
        Modifier.fillMaxWidth().clip(shape)
            .background(Brush.linearGradient(listOf(VmColors.Accent, Color(0xFFE08A6C))))
            .clickable(onClick = onOpen)
            .padding(horizontal = 22.dp, vertical = 20.dp),
    ) {
        Box(
            Modifier.clip(RoundedCornerShape(99.dp)).background(Color.White.copy(alpha = 0.22f))
                .padding(horizontal = 10.dp, vertical = 3.dp),
        ) {
            Text("●  ${mapStatusLabel(task.status)} · 地图画建造", fontSize = 12.sp, color = VmColors.White)
        }
        Spacer(Modifier.height(8.dp))
        Text(task.name.ifBlank { "未命名任务" }, fontSize = 27.sp, fontWeight = FontWeight.Bold, color = VmColors.White)
        Text(
            "${task.taskId} · ${task.sizeX} × ${task.sizeZ} · ${task.botName}",
            fontSize = 13.sp, color = Color.White.copy(alpha = 0.82f),
        )
        Spacer(Modifier.height(6.dp))
        Row(verticalAlignment = Alignment.Bottom) {
            Text(
                formatPercent(task.percent),
                fontSize = 42.sp, fontWeight = FontWeight.Bold, color = VmColors.White,
                modifier = Modifier.weight(1f),
            )
            Column(horizontalAlignment = Alignment.End) {
                Text(
                    "${formatInt(task.placed)} / ${formatInt(task.total)} 块",
                    fontSize = 12.sp, color = Color.White.copy(alpha = 0.85f),
                )
                Text(
                    "${formatRate(task.rate)} · ${formatEta(task.etaSeconds)}",
                    fontSize = 12.sp, color = Color.White.copy(alpha = 0.85f),
                )
            }
        }
        Spacer(Modifier.height(8.dp))
        LinearProgressIndicator(
            progress = (task.percent / 100.0).toFloat().coerceIn(0f, 1f),
            modifier = Modifier.fillMaxWidth().height(8.dp).clip(RoundedCornerShape(99.dp)),
            color = VmColors.White,
            trackColor = Color.White.copy(alpha = 0.25f),
        )
        Spacer(Modifier.height(10.dp))
        Row {
            Text("查看任务 →", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.White)
        }
    }
}

@Composable
private fun StatCell(modifier: Modifier, value: String, label: String, caption: String? = null) {
    val shape = RoundedCornerShape(22.dp)
    Column(
        modifier = modifier.clip(shape).background(VmColors.Card).border(1.dp, VmColors.Border, shape)
            .padding(horizontal = 14.dp, vertical = 12.dp),
    ) {
        Text(value, fontSize = 22.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
        Text(label, fontSize = 12.sp, color = VmColors.Muted)
        if (caption != null) Text(caption, fontSize = 10.sp, color = VmColors.Muted)
    }
}

@Composable
private fun QuickCard(
    modifier: Modifier,
    badge: String,
    badgeBg: Color,
    badgeFg: Color,
    title: String,
    sub: String,
    onClick: () -> Unit,
) {
    val shape = RoundedCornerShape(24.dp)
    Row(
        modifier = modifier.clip(shape).background(VmColors.Card).border(1.dp, VmColors.Border, shape)
            .clickable(onClick = onClick).padding(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            Modifier.size(42.dp).clip(RoundedCornerShape(15.dp)).background(badgeBg),
            contentAlignment = Alignment.Center,
        ) {
            Text(badge, fontSize = 14.sp, fontWeight = FontWeight.Bold, color = badgeFg)
        }
        Column(Modifier.weight(1f).padding(start = 10.dp)) {
            Text(title, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
            Text(sub, fontSize = 11.sp, color = VmColors.Muted)
        }
    }
}

@Composable
private fun ActivityRow(item: ActivityItem) {
    val dotColor = when (item.kind) {
        "map_art" -> VmColors.Accent
        "bot" -> VmColors.Success
        "error" -> VmColors.Danger
        else -> VmColors.Muted
    }
    Row(
        Modifier.fillMaxWidth().padding(bottom = 8.dp).clip(RoundedCornerShape(18.dp))
            .background(VmColors.Card).border(1.dp, VmColors.Border, RoundedCornerShape(18.dp))
            .padding(horizontal = 14.dp, vertical = 11.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(28.dp).clip(CircleShape).background(VmColors.AccentSoft), contentAlignment = Alignment.Center) {
            Box(Modifier.size(8.dp).clip(CircleShape).background(dotColor))
        }
        Text(
            item.text,
            fontSize = 13.sp,
            color = VmColors.Ink,
            modifier = Modifier.weight(1f).padding(start = 10.dp),
        )
        Spacer(Modifier.width(6.dp))
        Text(formatTime(item.time), fontSize = 11.sp, color = VmColors.Muted)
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
