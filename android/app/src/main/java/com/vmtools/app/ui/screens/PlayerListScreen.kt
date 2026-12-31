package com.vmtools.app.ui.screens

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
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.OnlinePlayerItem
import com.vmtools.app.data.PlayerBotGroup
import com.vmtools.app.data.PlayerJoinLeaveEvent
import com.vmtools.app.data.PlayerListApi
import com.vmtools.app.data.PlayerListSnapshot
import com.vmtools.app.data.PlayerStateTracker
import com.vmtools.app.data.Session
import com.vmtools.app.data.worldLabelZh
import com.vmtools.app.ui.EmptyView
import com.vmtools.app.ui.ErrorView
import com.vmtools.app.ui.LoadingView
import com.vmtools.app.ui.NoticeTone
import com.vmtools.app.ui.PageHeader
import com.vmtools.app.ui.RoundIconButton
import com.vmtools.app.ui.SectionTitle
import com.vmtools.app.ui.SmallTag
import com.vmtools.app.ui.ThinDivider
import com.vmtools.app.ui.UiState
import com.vmtools.app.ui.VmCard
import com.vmtools.app.ui.VmNoticeBanner
import com.vmtools.app.ui.rememberAppForeground
import com.vmtools.app.ui.theme.VmColors
import com.vmtools.app.ui.vmTextFieldColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 玩家列表页面（完整移植网页版「玩家列表」）：
 * - 顶部汇总卡：总在线、活跃真人、挂机真人、Bot 数、更新时间、手动刷新、搜索框（按玩家名/归属过滤）
 * - 「活跃玩家」分组（绿点 + 玩家名 + 世界标签 + 坐标如有）
 * - 「挂机玩家」分组（黄点 + 玩家名 + 世界标签 + 挂机时长如有）
 * - 「Bot」分组（蓝点 + 按归属玩家分组子块）
 * - 「上下线事件」面板（最多 200 条，时间 + 上线/离线圆点 + 玩家名 + 世界）
 * - 前台每 5 秒自动轮询，退后台自动暂停，切回前台自动恢复。
 */
@Composable
fun PlayerListScreen(
    session: Session,
    onBack: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    val tracker = remember(session.baseUrl) { PlayerStateTracker(afkThresholdMs = 60_000L, maxEvents = 200) }
    var state by remember { mutableStateOf<UiState<PlayerListSnapshot>>(UiState.Loading) }
    var reload by remember { mutableStateOf(0) }
    var refreshErr by remember { mutableStateOf<String?>(null) }
    var query by remember { mutableStateOf("") }
    var lastUpdatedMs by remember { mutableStateOf(0L) }
    val foreground = rememberAppForeground()

    // 首次进入 / 手动刷新 / 错误重试
    LaunchedEffect(reload, session.baseUrl, session.token) {
        if (state !is UiState.Success) state = UiState.Loading
        when (val r = withContext(Dispatchers.IO) {
            PlayerListApi.fetchSnapshot(session.baseUrl, session.token, tracker, includeTracking = true)
        }) {
            is ApiResult.Ok -> {
                state = UiState.Success(r.data)
                lastUpdatedMs = System.currentTimeMillis()
                refreshErr = null
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (state is UiState.Success) refreshErr = r.message
                else state = UiState.Error(r.message)
            }
        }
    }

    // 前台每 5s 自动轮询，切后台自动暂停（回前台恢复）
    LaunchedEffect(foreground, session.baseUrl, session.token) {
        if (!foreground) return@LaunchedEffect
        while (true) {
            delay(5000L)
            when (val r = withContext(Dispatchers.IO) {
                PlayerListApi.fetchSnapshot(session.baseUrl, session.token, tracker, includeTracking = false)
            }) {
                is ApiResult.Ok -> {
                    state = UiState.Success(r.data)
                    lastUpdatedMs = System.currentTimeMillis()
                    refreshErr = null
                }
                is ApiResult.Err -> {
                    if (r.code == 401) {
                        onUnauthorized("登录已过期，请重新登录")
                        break
                    } else if (state is UiState.Success) {
                        refreshErr = r.message
                    }
                }
            }
        }
    }

    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .navigationBarsPadding()
            .padding(horizontal = 16.dp)
            .padding(top = 6.dp, bottom = 24.dp),
    ) {
        PageHeader(
            title = "玩家列表",
            subtitle = "实时在线 · 活跃/挂机判定 · Bot 归属与上下线记录",
            onBack = onBack,
            trailing = {
                RoundIconButton(R.drawable.ic_refresh, "手动刷新", onClick = { reload += 1 }, size = 34.dp)
            },
        )

        if (!foreground) {
            VmNoticeBanner(
                text = "App 已退到后台：5 秒自动轮询已暂停，回到前台自动恢复",
                tone = NoticeTone.Info,
                modifier = Modifier.padding(bottom = 8.dp),
            )
        }
        if (!refreshErr.isNullOrBlank()) {
            VmNoticeBanner(
                text = "刷新失败：$refreshErr（已保留上次数据）",
                tone = NoticeTone.Warning,
                onDismiss = { refreshErr = null },
                modifier = Modifier.padding(bottom = 8.dp),
            )
        }

        when (val s = state) {
            is UiState.Loading -> LoadingView(text = "正在获取在线玩家…")
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
            is UiState.Success -> {
                val snap = s.data
                PlayerSummaryCard(
                    snapshot = snap,
                    lastUpdatedMs = lastUpdatedMs,
                    query = query,
                    onQueryChange = { query = it },
                )

                val q = query.trim().lowercase()
                val matchPlayer: (OnlinePlayerItem) -> Boolean = { p ->
                    q.isEmpty() ||
                        p.name.lowercase().contains(q) ||
                        (p.owner?.lowercase()?.contains(q) == true) ||
                        worldLabelZh(p.world).lowercase().contains(q)
                }

                val filteredActive = snap.activeHumans.filter(matchPlayer)
                val filteredAfk = snap.afkHumans.filter(matchPlayer)
                val filteredBotGroups = snap.botGroups.mapNotNull { g ->
                    val list = g.players.filter(matchPlayer)
                    if (list.isEmpty()) null else g.copy(players = list)
                }
                val filteredBotTotal = filteredBotGroups.sumOf { it.players.size }
                val hasAnyResult = filteredActive.isNotEmpty() || filteredAfk.isNotEmpty() || filteredBotTotal > 0

                if (snap.players.isEmpty()) {
                    Spacer(Modifier.height(10.dp))
                    VmCard {
                        EmptyView("当前暂无在线玩家", hint = "前台每 5 秒自动同步一次 BlueMap 状态")
                    }
                } else if (!hasAnyResult) {
                    Spacer(Modifier.height(10.dp))
                    VmCard {
                        EmptyView("未找到匹配的玩家", hint = "尝试更换玩家名、归属或世界关键词")
                    }
                } else {
                    if (filteredActive.isNotEmpty()) {
                        Spacer(Modifier.height(8.dp))
                        PlayerGroupSection(
                            title = "活跃玩家",
                            count = filteredActive.size,
                            dotColor = VmColors.Success,
                            players = filteredActive,
                            isAfk = false,
                        )
                    }
                    if (filteredAfk.isNotEmpty()) {
                        Spacer(Modifier.height(8.dp))
                        PlayerGroupSection(
                            title = "挂机玩家",
                            count = filteredAfk.size,
                            dotColor = VmColors.Warning,
                            players = filteredAfk,
                            isAfk = true,
                        )
                    }
                    if (filteredBotGroups.isNotEmpty()) {
                        Spacer(Modifier.height(8.dp))
                        BotGroupsSection(
                            total = filteredBotTotal,
                            groups = filteredBotGroups,
                        )
                    }
                }

                Spacer(Modifier.height(10.dp))
                JoinLeaveEventsPanel(
                    events = snap.events,
                    onClear = {
                        tracker.clearEvents()
                        reload += 1
                    },
                )
            }
        }
    }
}

/** 顶部汇总卡片：总在线 / 活跃真人 / 挂机真人 / Bot 数 / 更新时间 / 搜索框。 */
@Composable
private fun PlayerSummaryCard(
    snapshot: PlayerListSnapshot,
    lastUpdatedMs: Long,
    query: String,
    onQueryChange: (String) -> Unit,
) {
    VmCard(padding = 12.dp, corner = 18.dp) {
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            SummaryMetricCell("总在线", snapshot.players.size, VmColors.Ink, Modifier.weight(1f))
            SummaryMetricCell("活跃真人", snapshot.activeHumans.size, VmColors.Success, Modifier.weight(1f))
            SummaryMetricCell("挂机真人", snapshot.afkHumans.size, VmColors.Warning, Modifier.weight(1f))
            SummaryMetricCell("Bot", snapshot.botTotal, VmColors.Info, Modifier.weight(1f))
        }
        Spacer(Modifier.height(8.dp))
        Row(
            Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            val timeText = formatClockHms(if (lastUpdatedMs > 0L) lastUpdatedMs else snapshot.serverTimeMs)
            Text(
                "更新于 $timeText · 前台 5s 自动刷新",
                fontSize = 11.sp,
                color = VmColors.Muted,
                modifier = Modifier.weight(1f),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (snapshot.trackingEnabled != null) {
                SmallTag(
                    text = if (snapshot.trackingEnabled) "追踪已开启" else "追踪未开启",
                    fg = if (snapshot.trackingEnabled) VmColors.Success else VmColors.Muted,
                    bg = if (snapshot.trackingEnabled) VmColors.SuccessBg else VmColors.Track,
                )
            }
        }
        Spacer(Modifier.height(8.dp))
        OutlinedTextField(
            value = query,
            onValueChange = onQueryChange,
            placeholder = {
                Text("搜索玩家名 / Bot 归属 / 世界", fontSize = 12.sp, color = VmColors.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
            },
            leadingIcon = {
                Icon(
                    painter = painterResource(R.drawable.ic_search),
                    contentDescription = null,
                    tint = VmColors.Muted,
                    modifier = Modifier.size(17.dp),
                )
            },
            trailingIcon = {
                if (query.isNotEmpty()) {
                    Box(
                        Modifier.size(28.dp).clip(CircleShape).clickable { onQueryChange("") },
                        contentAlignment = Alignment.Center,
                    ) {
                        Icon(
                            painter = painterResource(R.drawable.ic_close),
                            contentDescription = "清除搜索",
                            tint = VmColors.Muted,
                            modifier = Modifier.size(15.dp),
                        )
                    }
                }
            },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(14.dp),
            colors = vmTextFieldColors(),
        )
    }
}

@Composable
private fun SummaryMetricCell(
    label: String,
    value: Int,
    color: Color,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(12.dp))
            .background(VmColors.Elev)
            .border(1.dp, VmColors.BorderSubtle, RoundedCornerShape(12.dp))
            .padding(vertical = 8.dp, horizontal = 4.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(value.toString(), fontSize = 19.sp, fontWeight = FontWeight.Bold, color = color, maxLines = 1)
        Text(label, fontSize = 10.sp, color = VmColors.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

/** 活跃 / 挂机真人分组卡片。 */
@Composable
private fun PlayerGroupSection(
    title: String,
    count: Int,
    dotColor: Color,
    players: List<OnlinePlayerItem>,
    isAfk: Boolean,
) {
    VmCard(padding = 12.dp, corner = 18.dp) {
        GroupHeader(title = title, count = count, dotColor = dotColor)
        Spacer(Modifier.height(6.dp))
        players.forEachIndexed { idx, p ->
            if (idx > 0) ThinDivider(Modifier.padding(vertical = 4.dp))
            PlayerListRow(player = p, dotColor = dotColor, showAfkDuration = isAfk, showCoord = !isAfk)
        }
    }
}

/** Bot 分组卡片（按归属玩家分子块展示）。 */
@Composable
private fun BotGroupsSection(
    total: Int,
    groups: List<PlayerBotGroup>,
) {
    VmCard(padding = 12.dp, corner = 18.dp) {
        GroupHeader(title = "Bot", count = total, dotColor = VmColors.Info)
        groups.forEachIndexed { gIdx, g ->
            Spacer(Modifier.height(if (gIdx == 0) 8.dp else 10.dp))
            Column(
                Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .background(VmColors.Elev)
                    .border(1.dp, VmColors.BorderSubtle, RoundedCornerShape(12.dp))
                    .padding(horizontal = 10.dp, vertical = 8.dp),
            ) {
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        g.label,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = VmColors.Sec,
                        modifier = Modifier.weight(1f),
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    SmallTag("${g.players.size}", fg = VmColors.Info, bg = VmColors.InfoBg)
                }
                Spacer(Modifier.height(4.dp))
                g.players.forEachIndexed { idx, p ->
                    if (idx > 0) ThinDivider(Modifier.padding(vertical = 3.dp))
                    PlayerListRow(player = p, dotColor = VmColors.Info, showAfkDuration = false, showCoord = true)
                }
            }
        }
    }
}

@Composable
private fun GroupHeader(title: String, count: Int, dotColor: Color) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(8.dp).clip(CircleShape).background(dotColor))
        Spacer(Modifier.width(7.dp))
        Text(title, fontSize = 14.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
        Spacer(Modifier.width(6.dp))
        SmallTag("$count", fg = dotColor, bg = dotColor.copy(alpha = 0.12f))
    }
}

@Composable
private fun PlayerListRow(
    player: OnlinePlayerItem,
    dotColor: Color,
    showAfkDuration: Boolean,
    showCoord: Boolean,
) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 3.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(7.dp).clip(CircleShape).background(dotColor))
        Spacer(Modifier.width(8.dp))
        Column(Modifier.weight(1f).padding(end = 6.dp)) {
            Text(
                player.name,
                fontSize = 13.sp,
                fontWeight = FontWeight.Medium,
                color = VmColors.Ink,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (showCoord && player.hasPosition) {
                val coord = "${Math.round(player.x ?: 0.0)}, ${Math.round(player.y ?: 0.0)}, ${Math.round(player.z ?: 0.0)}"
                Text(
                    coord,
                    fontSize = 10.sp,
                    fontFamily = FontFamily.Monospace,
                    color = VmColors.Muted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            } else if (showAfkDuration && player.afkSeconds > 0L) {
                Text(
                    "已挂机 ${formatDurationZh(player.afkSeconds)}",
                    fontSize = 10.sp,
                    color = VmColors.Warning,
                    maxLines = 1,
                )
            }
        }
        val (wFg, wBg) = worldTagColors(player.world)
        SmallTag(worldLabelZh(player.world), fg = wFg, bg = wBg)
    }
}

/** 上下线事件面板（最多 200 条）。 */
@Composable
private fun JoinLeaveEventsPanel(
    events: List<PlayerJoinLeaveEvent>,
    onClear: () -> Unit,
) {
    SectionTitle(
        title = "上下线事件（${events.size}/200）",
        actionLabel = if (events.isNotEmpty()) "清空" else null,
        onAction = if (events.isNotEmpty()) onClear else null,
        modifier = Modifier.padding(top = 4.dp, bottom = 6.dp),
    )
    VmCard(padding = 12.dp, corner = 18.dp) {
        if (events.isEmpty()) {
            EmptyView("暂无上下线事件", hint = "页面停留或前台轮询期间检测到玩家进出将自动记录")
        } else {
            events.take(200).forEachIndexed { idx, ev ->
                if (idx > 0) ThinDivider(Modifier.padding(vertical = 4.dp))
                Row(
                    Modifier.fillMaxWidth().padding(vertical = 2.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        formatClockHms(ev.timestampMs),
                        fontSize = 11.sp,
                        fontFamily = FontFamily.Monospace,
                        color = VmColors.Muted,
                        modifier = Modifier.width(62.dp),
                    )
                    Box(
                        Modifier
                            .size(7.dp)
                            .clip(CircleShape)
                            .background(if (ev.isJoin) VmColors.Success else VmColors.Danger),
                    )
                    Spacer(Modifier.width(7.dp))
                    Text(
                        ev.name,
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = VmColors.Ink,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f, fill = false),
                    )
                    Spacer(Modifier.width(5.dp))
                    Text(
                        if (ev.isJoin) "上线了" else "离线了",
                        fontSize = 11.sp,
                        color = if (ev.isJoin) VmColors.Success else VmColors.Muted,
                        maxLines = 1,
                    )
                    if (ev.world.isNotBlank()) {
                        Spacer(Modifier.width(6.dp))
                        Text(
                            "(${worldLabelZh(ev.world)})",
                            fontSize = 11.sp,
                            color = VmColors.Muted,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
            }
        }
    }
}

private fun worldTagColors(worldId: String): Pair<Color, Color> = when (worldId.trim().lowercase()) {
    "world_nether", "the_nether", "nether", "minecraft:the_nether" -> VmColors.Danger to VmColors.DangerBg
    "world_the_end", "the_end", "end", "minecraft:the_end" -> VmColors.AccentDeep to VmColors.AccentSoft
    else -> VmColors.Success to VmColors.SuccessBg
}

private fun formatClockHms(epochMs: Long): String {
    if (epochMs <= 0L) return "—"
    return try {
        SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date(epochMs))
    } catch (_: Exception) {
        "—"
    }
}

private fun formatDurationZh(seconds: Long): String {
    val s = seconds.coerceAtLeast(0L)
    val h = s / 3600L
    val m = (s % 3600L) / 60L
    val sec = s % 60L
    return when {
        h > 0L -> "${h}小时${m}分"
        m > 0L -> "${m}分${sec}秒"
        else -> "${sec}秒"
    }
}
