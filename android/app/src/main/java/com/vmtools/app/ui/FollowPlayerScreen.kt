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
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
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
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.FollowBotEntry
import com.vmtools.app.data.FollowHistoryItem
import com.vmtools.app.data.FollowOverview
import com.vmtools.app.data.FollowTargetGroup
import com.vmtools.app.data.RustBotApi
import com.vmtools.app.data.RustFollowStatus
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import androidx.compose.ui.platform.LocalContext
import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.Locale

/**
 * 自动追随统一管理页（对标投影建造页）：
 * 1. 顶部 4 格总览 KPI：在线 Bot / 追随中 / 骑乘中 / 被追随者；
 * 2. 分段视图：总览 / 被追随者 / Bot 列表；
 * 3. 被追随者分组卡：一眼看清每个玩家正在被哪些 Bot 追随、状态与坐标来源，支持一键增派或停止；
 * 4. 底部批量派发弹窗：选择在线目标玩家 + 多选 Rust Bot + 实时实体优先策略（默认关闭地图网站回退）。
 */
@Composable
fun FollowPlayerScreen(
    session: Session,
    onBack: () -> Unit,
    onOpenBot: (String, Int) -> Unit = { _, _ -> },
    onUnauthorized: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val prefs = remember { context.getSharedPreferences("vmtools_follow_prefs", Context.MODE_PRIVATE) }
    var localLastPlayer by remember { mutableStateOf(prefs.getString("last_player", "").orEmpty()) }
    var state by remember { mutableStateOf<UiState<FollowOverview>>(UiState.Loading) }
    var reload by remember { mutableStateOf(0) }
    var section by remember { mutableStateOf(0) } // 0=总览 1=被追随者 2=Bot列表
    var busy by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf<Pair<String, NoticeTone>?>(null) }

    // 分配弹窗状态
    var showAssignDialog by remember { mutableStateOf(false) }
    var assignPlayer by remember { mutableStateOf("") }
    var assignSelectedIds by remember { mutableStateOf<Set<String>>(emptySet()) }
    var assignDistance by remember { mutableStateOf("2.0") }
    var assignUseTpask by remember { mutableStateOf(true) }
    var assignUseExternalPos by remember { mutableStateOf(false) }
    var assignFormation by remember { mutableStateOf("stack") }
    var assignSpacing by remember { mutableStateOf(1.8) }
    var assignError by remember { mutableStateOf<String?>(null) }

    val loadOverview: suspend (Boolean) -> Unit = { showSpinner ->
        if (showSpinner && state !is UiState.Success) state = UiState.Loading
        val r = withContext(Dispatchers.IO) { RustBotApi.followOverview(session.baseUrl, session.token, force = showSpinner) }
        when (r) {
            is ApiResult.Ok -> {
                state = UiState.Success(r.data)
                r.data.lastFollowed?.player?.takeIf { it.isNotBlank() }?.let { lp ->
                    if (lp != localLastPlayer) {
                        localLastPlayer = lp
                        prefs.edit().putString("last_player", lp).apply()
                    }
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) {
                    onUnauthorized("登录已过期，请重新登录")
                } else if (state !is UiState.Success) {
                    state = UiState.Error(r.message)
                } else if (showSpinner) {
                    notice = r.message to NoticeTone.Warning
                }
            }
        }
    }

    LaunchedEffect(reload) { loadOverview(true) }

    // 页面可见且无操作弹窗时，每 0.7 秒静默拉取后端内存实时快照
    LaunchedEffect(showAssignDialog, busy) {
        if (showAssignDialog || busy) return@LaunchedEffect
        while (true) {
            delay(700)
            loadOverview(false)
        }
    }

    val openAssignWithHistory: (FollowHistoryItem) -> Unit = { h ->
        val ov = (state as? UiState.Success)?.data
        val onlineBotIds = ov?.bots?.filter { it.wsConnected }?.map { it.instanceId }?.toSet().orEmpty()
        val matched = h.botIds.filter { it in onlineBotIds }.toSet()
        assignPlayer = h.player
        assignSelectedIds = if (matched.isNotEmpty()) matched else onlineBotIds.take(1).toSet()
        assignDistance = String.format(Locale.US, "%.1f", h.distance)
        assignUseTpask = h.useTpask
        assignUseExternalPos = h.useExternalPos
        assignFormation = h.formation.ifBlank { "stack" }
        assignSpacing = h.formationSpacing
        assignError = null
        showAssignDialog = true
    }

    val resumeLast: () -> Unit = {
        if (!busy) {
            busy = true
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    RustBotApi.followResumeLast(session.baseUrl, session.token)
                }
                busy = false
                when (r) {
                    is ApiResult.Ok -> {
                        val msg = if (r.data.okCount > 0 && r.data.failCount == 0) {
                            "已恢复追随上次玩家（${r.data.okCount} 个 Bot）"
                        } else if (r.data.okCount > 0) {
                            "部分恢复追随：成功 ${r.data.okCount}，失败 ${r.data.failCount}（${r.data.firstError}）"
                        } else {
                            "恢复追随失败：${r.data.firstError.ifBlank { "无可用历史或在线 Bot" }}"
                        }
                        notice = msg to if (r.data.okCount > 0 && r.data.failCount == 0) NoticeTone.Success else NoticeTone.Warning
                        loadOverview(false)
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else notice = "恢复追随失败：${r.message}" to NoticeTone.Danger
                    }
                }
            }
        }
    }

    val clearHistory: () -> Unit = {
        if (!busy) {
            busy = true
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    RustBotApi.followDeleteHistory(session.baseUrl, session.token, null)
                }
                busy = false
                when (r) {
                    is ApiResult.Ok -> {
                        localLastPlayer = ""
                        prefs.edit().remove("last_player").apply()
                        notice = "已清空追随历史" to NoticeTone.Success
                        loadOverview(false)
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else notice = "清空历史失败：${r.message}" to NoticeTone.Danger
                    }
                }
            }
        }
    }

    val openAssign: (String?, Set<String>?) -> Unit = { presetPlayer, presetBotIds ->
        val ov = (state as? UiState.Success)?.data
        val targetName = presetPlayer.orEmpty()
        val hist = if (targetName.isNotBlank()) {
            ov?.history?.firstOrNull { it.player.equals(targetName, ignoreCase = true) }
        } else null
        assignPlayer = targetName
        assignSelectedIds = presetBotIds ?: ov?.bots
            ?.filter { it.wsConnected && it.follow?.enabled != true }
            ?.map { it.instanceId }
            ?.take(1)
            ?.toSet()
            .orEmpty()
        assignDistance = hist?.let { String.format(Locale.US, "%.1f", it.distance) } ?: "2.0"
        assignUseTpask = hist?.useTpask ?: true
        assignUseExternalPos = hist?.useExternalPos ?: false
        assignFormation = ov?.targets?.firstOrNull { it.player.equals(targetName, ignoreCase = true) }?.formation
            ?: hist?.formation
            ?: "stack"
        assignSpacing = ov?.targets?.firstOrNull { it.player.equals(targetName, ignoreCase = true) }?.formationSpacing
            ?: hist?.formationSpacing
            ?: 1.8
        assignError = null
        showAssignDialog = true
    }

    val stopBots: (List<String>, String?, String) -> Unit = { ids, player, label ->
        if (!busy) {
            busy = true
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    RustBotApi.followBatchStop(session.baseUrl, session.token, ids, player)
                }
                busy = false
                when (r) {
                    is ApiResult.Ok -> {
                        val msg = if (r.data.failCount > 0) {
                            "${label}：成功停止 ${r.data.okCount} 个，失败 ${r.data.failCount} 个（${r.data.firstError}）"
                        } else {
                            "${label}：已停止 ${r.data.okCount} 个 Bot"
                        }
                        notice = msg to if (r.data.failCount > 0) NoticeTone.Warning else NoticeTone.Success
                        loadOverview(false)
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else notice = "${label}失败：${r.message}" to NoticeTone.Danger
                    }
                }
            }
        }
    }

    val switchFormation: (String, String, Double?) -> Unit = { playerName, formation, spacing ->
        if (!busy) {
            busy = true
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    RustBotApi.followSetFormation(
                        baseUrl = session.baseUrl,
                        token = session.token,
                        formation = formation,
                        player = playerName,
                        formationSpacing = spacing,
                    )
                }
                busy = false
                when (r) {
                    is ApiResult.Ok -> {
                        val label = followFormationLabel(formation)
                        val msg = if (r.data.failCount > 0) {
                            "切换 $playerName 队形为「$label」：成功 ${r.data.okCount}，失败 ${r.data.failCount}（${r.data.firstError}）"
                        } else if (spacing != null) {
                            "已将 $playerName 切换为「$label」（间距 ${String.format(Locale.US, "%.1f", spacing)} 格）"
                        } else {
                            "已将 $playerName 实时切换为「$label」"
                        }
                        notice = msg to if (r.data.failCount > 0) NoticeTone.Warning else NoticeTone.Success
                        loadOverview(false)
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else notice = "切换队形失败：${r.message}" to NoticeTone.Danger
                    }
                }
            }
        }
    }

    Column(
        Modifier
            .fillMaxSize()
            .navigationBarsPadding()
            .padding(horizontal = 16.dp),
    ) {
        val liveSubtitle = (state as? UiState.Success)?.data?.let { ov ->
            "实时快照 0.7s · 延迟 ${ov.snapshotAgeMs}ms"
        } ?: "统一管理被追随玩家与追随中的 Bot"
        PageHeader(
            title = "自动追随",
            subtitle = liveSubtitle,
            onBack = onBack,
            trailing = {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    RoundIconButton(
                        iconRes = R.drawable.ic_add,
                        contentDescription = "分配追随",
                        onClick = { openAssign(null, null) },
                        size = 36.dp,
                        tint = VmColors.White,
                        bg = VmColors.Accent,
                        borderColor = VmColors.Accent,
                    )
                    RoundIconButton(
                        iconRes = R.drawable.ic_refresh,
                        contentDescription = "刷新",
                        onClick = { reload += 1 },
                        size = 36.dp,
                    )
                }
            },
        )

        notice?.let { (text, tone) ->
            Spacer(Modifier.height(4.dp))
            VmNoticeBanner(text = text, tone = tone, onDismiss = { notice = null })
        }

        Spacer(Modifier.height(6.dp))

        when (val s = state) {
            is UiState.Loading -> LoadingView(Modifier.weight(1f))
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 }, modifier = Modifier.weight(1f))
            is UiState.Success -> {
                val ov = s.data
                Column(
                    Modifier
                        .weight(1f)
                        .verticalScroll(rememberScrollState())
                        .padding(bottom = 18.dp),
                ) {
                    FollowSummaryRow(ov)
                    Spacer(Modifier.height(10.dp))

                    // 上次追随与追随历史卡片
                    val lastItem = ov.lastFollowed
                    if (lastItem != null || localLastPlayer.isNotBlank()) {
                        FollowHistoryCard(
                            last = lastItem,
                            fallbackName = localLastPlayer,
                            history = ov.history,
                            busy = busy,
                            hasConnectedBot = ov.summary.connectedBots > 0,
                            onResumeLast = {
                                if (lastItem != null) resumeLast()
                                else openAssign(localLastPlayer, null)
                            },
                            onPickHistory = { openAssignWithHistory(it) },
                            onClearHistory = clearHistory,
                        )
                        Spacer(Modifier.height(10.dp))
                    }

                    VmSegmentedControl(
                        options = listOf(
                            "总览",
                            "被追随者 (${ov.summary.targetCount})",
                            "Bot (${ov.summary.connectedBots}/${ov.summary.totalBots})",
                        ),
                        selectedIndex = section,
                        onSelect = { section = it },
                    )
                    Spacer(Modifier.height(10.dp))

                    // 快捷操作栏
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        PillButton(
                            text = "＋ 分配追随",
                            onClick = { openAssign(null, null) },
                            modifier = Modifier.weight(1f),
                            bg = VmColors.Accent,
                            fg = VmColors.White,
                            enabled = !busy && ov.summary.connectedBots > 0,
                            fontSize = 13,
                        )
                        SoftPillButton(
                            text = "全部停止",
                            onClick = { stopBots(emptyList(), null, "全部停止") },
                            modifier = Modifier.weight(1f),
                            fg = VmColors.Danger,
                            bg = VmColors.DangerBg,
                            enabled = !busy && ov.summary.followingBots > 0,
                            fontSize = 13,
                        )
                    }

                    // 在线玩家快选
                    if (ov.onlinePlayers.isNotEmpty() && section != 2) {
                        Spacer(Modifier.height(10.dp))
                        Text("在线玩家（点击快速指派）", fontSize = 11.sp, color = VmColors.Muted)
                        Spacer(Modifier.height(4.dp))
                        Row(
                            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            ov.onlinePlayers.take(40).forEach { name ->
                                val active = ov.targets.any { it.player.equals(name, ignoreCase = true) }
                                VmFilterChip(
                                    text = if (active) "$name · 追随中" else name,
                                    selected = active,
                                    onClick = { openAssign(name, null) },
                                )
                            }
                        }
                    }

                    if (section == 0 || section == 1) {
                        SectionTitle(
                            title = "被追随者分组",
                            actionLabel = if (ov.targets.isNotEmpty()) "${ov.targets.size} 位" else null,
                            onAction = null,
                        )
                        if (ov.targets.isEmpty()) {
                            VmCard {
                                EmptyView(
                                    text = "暂无正在被追随的玩家",
                                    hint = "点击「＋ 分配追随」选择目标玩家与在线 Rust Bot",
                                )
                            }
                        } else {
                            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                ov.targets.forEach { group ->
                                    FollowTargetCard(
                                        group = group,
                                        busy = busy,
                                        onAddBot = { openAssign(group.player, null) },
                                        onStopAll = { stopBots(emptyList(), group.player, "停止追随 ${group.player}") },
                                        onStopOne = { iid, name -> stopBots(listOf(iid), null, "停止 $name") },
                                        onSwitchFormation = { form, spacing -> switchFormation(group.player, form, spacing) },
                                        onOpenBot = { botId -> onOpenBot(botId, 0) },
                                    )
                                }
                            }
                        }
                    }

                    if (section == 0 || section == 2) {
                        SectionTitle(
                            title = "Rust Bot 状态",
                            actionLabel = "${ov.summary.connectedBots}/${ov.summary.totalBots} 在线",
                            onAction = null,
                        )
                        if (ov.bots.isEmpty()) {
                            VmCard {
                                EmptyView(
                                    text = "暂无 Rust Bot 实例",
                                    hint = "请先在「管理」页创建并启动 Rust 挂机 Bot",
                                )
                            }
                        } else {
                            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                ov.bots.forEach { bot ->
                                    FollowBotCard(
                                        bot = bot,
                                        busy = busy,
                                        onStart = { openAssign(bot.follow?.player?.takeIf { it.isNotBlank() }, setOf(bot.instanceId)) },
                                        onStop = { stopBots(listOf(bot.instanceId), null, "停止 ${bot.displayName}") },
                                        onOpenDetail = { onOpenBot(bot.botId.ifBlank { bot.instanceId }, 0) },
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    if (showAssignDialog) {
        val ov = (state as? UiState.Success)?.data
        val onlineBots = ov?.bots?.filter { it.wsConnected }.orEmpty()
        FollowAssignDialog(
            player = assignPlayer,
            onPlayerChange = { assignPlayer = it },
            onlinePlayers = ov?.onlinePlayers.orEmpty(),
            history = ov?.history.orEmpty(),
            onApplyHistory = { h ->
                assignPlayer = h.player
                assignFormation = h.formation
                assignSpacing = h.formationSpacing
                assignDistance = String.format(Locale.US, "%.1f", h.distance)
                assignUseTpask = h.useTpask
                assignUseExternalPos = h.useExternalPos
            },
            onlineBots = onlineBots,
            selectedIds = assignSelectedIds,
            onToggleId = { id ->
                assignSelectedIds = if (id in assignSelectedIds) assignSelectedIds - id else assignSelectedIds + id
            },
            onSelectAll = {
                assignSelectedIds = if (assignSelectedIds.size == onlineBots.size) emptySet()
                else onlineBots.map { it.instanceId }.toSet()
            },
            distance = assignDistance,
            onDistanceChange = { assignDistance = it },
            useTpask = assignUseTpask,
            onUseTpaskChange = { assignUseTpask = it },
            useExternalPos = assignUseExternalPos,
            onUseExternalPosChange = { assignUseExternalPos = it },
            formation = assignFormation,
            onFormationChange = { assignFormation = it },
            spacing = assignSpacing,
            onSpacingChange = { assignSpacing = it },
            busy = busy,
            errorText = assignError,
            onDismiss = { if (!busy) showAssignDialog = false },
            onConfirm = {
                val target = assignPlayer.trim()
                val ids = assignSelectedIds.toList()
                when {
                    target.isEmpty() -> assignError = "请输入或选择目标玩家名"
                    ids.isEmpty() -> assignError = "请至少选择一个在线 Rust Bot"
                    else -> {
                        assignError = null
                        val dist = assignDistance.trim().toDoubleOrNull()?.coerceIn(1.0, 6.0) ?: 2.0
                        busy = true
                        scope.launch {
                            val r = withContext(Dispatchers.IO) {
                                RustBotApi.followBatchStart(
                                    baseUrl = session.baseUrl,
                                    token = session.token,
                                    player = target,
                                    instanceIds = ids,
                                    distance = dist,
                                    useTpask = assignUseTpask,
                                    useExternalPos = assignUseExternalPos,
                                    formation = assignFormation,
                                    formationSpacing = assignSpacing,
                                )
                            }
                            busy = false
                            when (r) {
                                is ApiResult.Ok -> {
                                    showAssignDialog = false
                                    val msg = if (r.data.failCount > 0) {
                                        "追随 $target：成功 ${r.data.okCount} 个，失败 ${r.data.failCount} 个（${r.data.firstError}）"
                                    } else {
                                        "已指派 ${r.data.okCount} 个 Bot 追随 $target"
                                    }
                                    notice = msg to if (r.data.failCount > 0) NoticeTone.Warning else NoticeTone.Success
                                    localLastPlayer = target
                                    prefs.edit().putString("last_player", target).apply()
                                    loadOverview(false)
                                }
                                is ApiResult.Err -> {
                                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                                    else assignError = "指派失败：${r.message}"
                                }
                            }
                        }
                    }
                }
            },
        )
    }
}

@Composable
private fun FollowSummaryRow(ov: FollowOverview) {
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        FollowKpiCard("在线 Bot", "${ov.summary.connectedBots}/${ov.summary.totalBots}", VmColors.Info, Modifier.weight(1f))
        FollowKpiCard("追随中", ov.summary.followingBots.toString(), VmColors.AccentDeep, Modifier.weight(1f))
        FollowKpiCard("骑乘中", ov.summary.ridingBots.toString(), VmColors.Success, Modifier.weight(1f))
        FollowKpiCard("被追随", ov.summary.targetCount.toString(), VmColors.Warning, Modifier.weight(1f))
    }
}

@Composable
private fun FollowKpiCard(label: String, value: String, color: Color, modifier: Modifier = Modifier) {
    VmCard(modifier = modifier, padding = 10.dp, corner = 14.dp) {
        Text(value, fontSize = 18.sp, fontWeight = FontWeight.Bold, color = color, maxLines = 1)
        Spacer(Modifier.height(2.dp))
        Text(label, fontSize = 11.sp, color = VmColors.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun FollowHistoryCard(
    last: FollowHistoryItem?,
    fallbackName: String,
    history: List<FollowHistoryItem>,
    busy: Boolean,
    hasConnectedBot: Boolean,
    onResumeLast: () -> Unit,
    onPickHistory: (FollowHistoryItem) -> Unit,
    onClearHistory: () -> Unit,
) {
    val displayName = last?.player?.ifBlank { fallbackName } ?: fallbackName
    if (displayName.isBlank()) return
    VmCard(padding = 12.dp, corner = 16.dp) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    SmallTag(text = "上次追随", fg = VmColors.AccentDeep, bg = VmColors.AccentSoft)
                    Text(displayName, fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, maxLines = 1)
                }
                Spacer(Modifier.height(3.dp))
                val meta = if (last != null) {
                    buildString {
                        append(followFormationLabel(last.formation))
                        if (!last.formation.equals("stack", ignoreCase = true)) {
                            append(" · ${String.format(Locale.US, "%.1f", last.formationSpacing)}格")
                        }
                        if (last.botIds.isNotEmpty()) append(" · ${last.botIds.size} Bot")
                        if (last.followCount > 1) append(" · 追随${last.followCount}次")
                    }
                } else {
                    "点击一键重新追随该玩家"
                }
                Text(meta, fontSize = 11.sp, color = VmColors.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            Spacer(Modifier.width(6.dp))
            PillButton(
                text = "一键重追",
                onClick = onResumeLast,
                bg = VmColors.Accent,
                fg = VmColors.White,
                enabled = !busy && hasConnectedBot,
                fontSize = 11,
                horizontalPadding = 12.dp,
                verticalPadding = 7.dp,
            )
            if (last != null) {
                Spacer(Modifier.width(4.dp))
                OutlinedPillButton(
                    text = "编辑",
                    onClick = { onPickHistory(last) },
                    enabled = !busy,
                    fontSize = 11,
                    horizontalPadding = 9.dp,
                    verticalPadding = 6.dp,
                )
            }
        }
        if (history.size > 1) {
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text("追随历史", fontSize = 10.sp, color = VmColors.Muted, modifier = Modifier.weight(1f))
                Text(
                    "清空",
                    fontSize = 10.sp,
                    color = VmColors.Danger,
                    modifier = Modifier.clickable(enabled = !busy) { onClearHistory() }.padding(horizontal = 4.dp, vertical = 2.dp),
                )
            }
            Spacer(Modifier.height(4.dp))
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                history.take(10).forEach { h ->
                    VmFilterChip(
                        text = "${h.player} · ${followFormationLabel(h.formation)}",
                        selected = false,
                        enabled = !busy,
                        onClick = { onPickHistory(h) },
                    )
                }
            }
        }
    }
}

@Composable
private fun FollowTargetCard(
    group: FollowTargetGroup,
    busy: Boolean,
    onAddBot: () -> Unit,
    onStopAll: () -> Unit,
    onStopOne: (String, String) -> Unit,
    onSwitchFormation: (String, Double?) -> Unit,
    onOpenBot: (String) -> Unit,
) {
    VmCard(padding = 12.dp, corner = 16.dp) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(group.player, fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, maxLines = 1)
                    SmallTag(
                        text = if (group.online) "在线" else "离线",
                        fg = if (group.online) VmColors.Success else VmColors.Muted,
                        bg = if (group.online) VmColors.SuccessBg else VmColors.Elev,
                    )
                    SmallTag(
                        text = followFormationLabel(group.formation),
                        fg = VmColors.AccentDeep,
                        bg = VmColors.AccentSoft,
                    )
                }
                Spacer(Modifier.height(3.dp))
                Text(
                    buildString {
                        append("${group.botCount} 个 Bot")
                        if (group.ridingCount > 0) append(" · ${group.ridingCount} 骑乘")
                        if (group.sneakingCount > 0) append(" · ${group.sneakingCount} 下蹲恢复")
                        if (group.pathingCount > 0) append(" · ${group.pathingCount} 寻路/到位")
                        if (group.tpaskCount > 0) append(" · ${group.tpaskCount} 待TP")
                    },
                    fontSize = 11.sp,
                    color = VmColors.Sec,
                )
            }
            OutlinedPillButton(
                text = "＋ 增派",
                onClick = onAddBot,
                enabled = !busy,
                fontSize = 11,
                horizontalPadding = 10.dp,
                verticalPadding = 6.dp,
            )
            Spacer(Modifier.width(6.dp))
            SoftPillButton(
                text = "全停",
                onClick = onStopAll,
                fg = VmColors.Danger,
                bg = VmColors.DangerBg,
                enabled = !busy,
                fontSize = 11,
            )
        }
        Spacer(Modifier.height(8.dp))
        Text("实时切换队形（点选即刻生效）", fontSize = 10.sp, color = VmColors.Muted)
        Spacer(Modifier.height(4.dp))
        Row(
            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            FOLLOW_FORMATIONS.forEach { (key, label) ->
                VmFilterChip(
                    text = label,
                    selected = group.formation.equals(key, ignoreCase = true),
                    enabled = !busy,
                    onClick = { onSwitchFormation(key, group.formationSpacing) },
                )
            }
        }
        if (!group.formation.equals("stack", ignoreCase = true)) {
            Spacer(Modifier.height(5.dp))
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("间距", fontSize = 10.sp, color = VmColors.Muted)
                listOf(1.2, 1.8, 2.4, 3.2).forEach { sp ->
                    VmFilterChip(
                        text = "${String.format(Locale.US, "%.1f", sp)}格",
                        selected = kotlin.math.abs(group.formationSpacing - sp) < 0.25,
                        enabled = !busy,
                        onClick = { onSwitchFormation(group.formation, sp) },
                    )
                }
            }
        }
        Spacer(Modifier.height(8.dp))
        ThinDivider()
        Spacer(Modifier.height(6.dp))
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            group.bots.sortedBy { it.formationIndex }.forEach { ref ->
                val (fg, bg) = followStateColors(ref.state, ref.ridingTarget, ref.sneakingToUnmount)
                Row(
                    Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(VmColors.Track)
                        .clickable { onOpenBot(ref.botId.ifBlank { ref.instanceId }) }
                        .padding(horizontal = 10.dp, vertical = 7.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(
                            "#${ref.formationIndex + 1}/${ref.formationTotal} ${ref.displayName}",
                            fontSize = 13.sp,
                            fontWeight = FontWeight.SemiBold,
                            color = VmColors.Ink,
                            maxLines = 1,
                        )
                        val meta = buildString {
                            append(followSourceShort(ref.targetSource))
                            ref.distance?.let { append(" · ${String.format(Locale.US, "%.1f", it)}m") }
                            if (ref.sprinting) append(" · 疾跑")
                            if (ref.formation.equals("trail", ignoreCase = true) && ref.trailPoints > 0) {
                                append(" · 足迹${ref.trailPoints}点")
                            }
                            if (ref.unmountSneakCount > 0) append(" · 下蹲恢复${ref.unmountSneakCount}次")
                        }
                        Text(meta, fontSize = 10.sp, color = VmColors.Muted, maxLines = 1)
                    }
                    StatusChip(
                        text = followStateShort(ref.state, ref.ridingTarget),
                        fg = fg,
                        bg = bg,
                    )
                    Spacer(Modifier.width(6.dp))
                    Text(
                        "停止",
                        fontSize = 11.sp,
                        color = VmColors.Danger,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier
                            .clip(RoundedCornerShape(8.dp))
                            .clickable(enabled = !busy) { onStopOne(ref.instanceId, ref.displayName) }
                            .padding(horizontal = 6.dp, vertical = 4.dp),
                    )
                }
            }
        }
    }
}

@Composable
private fun FollowBotCard(
    bot: FollowBotEntry,
    busy: Boolean,
    onStart: () -> Unit,
    onStop: () -> Unit,
    onOpenDetail: () -> Unit,
) {
    val st = bot.follow
    val enabled = st?.enabled == true
    val (chipFg, chipBg) = when {
        !bot.wsConnected -> VmColors.Muted to VmColors.Track
        st == null -> VmColors.Warning to VmColors.WarningBg
        enabled -> followStateColors(st.state, st.ridingTarget, st.sneakingToUnmount)
        else -> VmColors.Sec to VmColors.Track
    }
    val chipText = when {
        !bot.wsConnected -> "未连接"
        st == null -> "状态未知"
        enabled -> followStateShort(st.state, st.ridingTarget)
        else -> "空闲"
    }

    VmCard(padding = 12.dp, corner = 16.dp) {
        Row(
            Modifier.fillMaxWidth().clickable { onOpenDetail() },
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text(bot.displayName.ifBlank { bot.botId }, fontSize = 14.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, maxLines = 1)
                Text(
                    if (enabled) "目标：${st?.player.orEmpty().ifBlank { "—" }}" else bot.mcUsername.ifBlank { bot.botId },
                    fontSize = 11.sp,
                    color = VmColors.Sec,
                    maxLines = 1,
                )
            }
            StatusChip(text = chipText, fg = chipFg, bg = chipBg)
        }
        if (st != null && enabled) {
            Spacer(Modifier.height(6.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                val srcColor = when (st.targetSource.lowercase()) {
                    "entity" -> VmColors.Success to VmColors.SuccessBg
                    "external" -> VmColors.Warning to VmColors.WarningBg
                    else -> VmColors.Muted to VmColors.Track
                }
                SmallTag(followSourceShort(st.targetSource), fg = srcColor.first, bg = srcColor.second)
                st.distance?.let {
                    SmallTag("${String.format(Locale.US, "%.1f", it)}m", fg = VmColors.Sec, bg = VmColors.Track)
                }
                SmallTag(followFormationLabel(st.formation), fg = VmColors.AccentDeep, bg = VmColors.AccentSoft)
                if (st.unmountSneakCount > 0) {
                    SmallTag("下蹲恢复 ${st.unmountSneakCount}", fg = VmColors.Info, bg = VmColors.InfoBg)
                }
                if (st.tpaskAttempts > 0) {
                    SmallTag("TP ${st.tpaskAttempts}", fg = VmColors.Sec, bg = VmColors.Track)
                }
            }
            if (st.lastError.isNotBlank()) {
                Spacer(Modifier.height(4.dp))
                Text(st.lastError, fontSize = 11.sp, color = VmColors.Warning, maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
        } else if (bot.error.isNotBlank()) {
            Spacer(Modifier.height(4.dp))
            Text(bot.error, fontSize = 11.sp, color = VmColors.Danger, maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
        Spacer(Modifier.height(8.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (enabled) {
                OutlinedPillButton(
                    text = "更换目标",
                    onClick = onStart,
                    modifier = Modifier.weight(1f),
                    enabled = !busy && bot.wsConnected,
                    fontSize = 12,
                    verticalPadding = 7.dp,
                )
                SoftPillButton(
                    text = "停止追随",
                    onClick = onStop,
                    modifier = Modifier.weight(1f),
                    fg = VmColors.Danger,
                    bg = VmColors.DangerBg,
                    enabled = !busy && bot.wsConnected,
                    fontSize = 12,
                )
            } else {
                PillButton(
                    text = "指派追随",
                    onClick = onStart,
                    modifier = Modifier.weight(1f),
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !busy && bot.wsConnected,
                    fontSize = 12,
                    verticalPadding = 7.dp,
                )
                OutlinedPillButton(
                    text = "详情",
                    onClick = onOpenDetail,
                    modifier = Modifier.weight(1f),
                    fontSize = 12,
                    verticalPadding = 7.dp,
                )
            }
        }
    }
}

@Composable
private fun FollowAssignDialog(
    player: String,
    onPlayerChange: (String) -> Unit,
    onlinePlayers: List<String>,
    history: List<FollowHistoryItem> = emptyList(),
    onApplyHistory: (FollowHistoryItem) -> Unit = {},
    onlineBots: List<FollowBotEntry>,
    selectedIds: Set<String>,
    onToggleId: (String) -> Unit,
    onSelectAll: () -> Unit,
    distance: String,
    onDistanceChange: (String) -> Unit,
    useTpask: Boolean,
    onUseTpaskChange: (Boolean) -> Unit,
    useExternalPos: Boolean,
    onUseExternalPosChange: (Boolean) -> Unit,
    formation: String,
    onFormationChange: (String) -> Unit,
    spacing: Double,
    onSpacingChange: (Double) -> Unit,
    busy: Boolean,
    errorText: String? = null,
    onDismiss: () -> Unit,
    onConfirm: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("分配追随任务", fontSize = 17.sp, fontWeight = FontWeight.Bold) },
        text = {
            Column(
                Modifier
                    .fillMaxWidth()
                    .heightIn(max = 420.dp)
                    .verticalScroll(rememberScrollState()),
            ) {
                OutlinedTextField(
                    value = player,
                    onValueChange = onPlayerChange,
                    label = { Text("被追随玩家名", fontSize = 11.sp) },
                    placeholder = { Text("例如 Steve（不区分大小写）", fontSize = 11.sp) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                    textStyle = TextStyle(fontSize = 13.sp),
                    shape = RoundedCornerShape(12.dp),
                    colors = vmTextFieldColors(),
                )
                if (history.isNotEmpty()) {
                    Spacer(Modifier.height(6.dp))
                    Text("追随历史（点击填入上次玩家与队形）", fontSize = 10.sp, color = VmColors.Muted)
                    Spacer(Modifier.height(3.dp))
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        history.take(8).forEach { h ->
                            VmFilterChip(
                                text = "历史 · ${h.player}",
                                selected = player.trim().equals(h.player, ignoreCase = true),
                                onClick = { onApplyHistory(h) },
                            )
                        }
                    }
                }
                if (onlinePlayers.isNotEmpty()) {
                    Spacer(Modifier.height(6.dp))
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        onlinePlayers.take(40).forEach { name ->
                            VmFilterChip(
                                text = name,
                                selected = player.trim().equals(name, ignoreCase = true),
                                onClick = { onPlayerChange(name) },
                            )
                        }
                    }
                }
                Spacer(Modifier.height(10.dp))
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        "选择在线 Rust Bot（已选 ${selectedIds.size}/${onlineBots.size}）",
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = VmColors.Ink,
                        modifier = Modifier.weight(1f),
                    )
                    if (onlineBots.isNotEmpty()) {
                        Text(
                            if (selectedIds.size == onlineBots.size) "全不选" else "全选",
                            fontSize = 11.sp,
                            color = VmColors.AccentDeep,
                            fontWeight = FontWeight.SemiBold,
                            modifier = Modifier.clickable { onSelectAll() }.padding(horizontal = 4.dp, vertical = 2.dp),
                        )
                    }
                }
                Spacer(Modifier.height(4.dp))
                if (onlineBots.isEmpty()) {
                    Text("当前没有已连接的 Rust Bot", fontSize = 12.sp, color = VmColors.Muted)
                } else {
                    onlineBots.forEach { bot ->
                        val checked = bot.instanceId in selectedIds
                        Row(
                            Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(10.dp))
                                .background(if (checked) VmColors.AccentSoft else VmColors.Track)
                                .clickable { onToggleId(bot.instanceId) }
                                .padding(horizontal = 6.dp, vertical = 2.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Checkbox(checked = checked, onCheckedChange = { onToggleId(bot.instanceId) })
                            Column(Modifier.weight(1f)) {
                                Text(bot.displayName.ifBlank { bot.botId }, fontSize = 13.sp, color = VmColors.Ink, maxLines = 1)
                                val sub = if (bot.follow?.enabled == true) "当前追随：${bot.follow.player}" else "空闲"
                                Text(sub, fontSize = 10.sp, color = VmColors.Muted, maxLines = 1)
                            }
                        }
                        Spacer(Modifier.height(4.dp))
                    }
                }
                Spacer(Modifier.height(8.dp))
                Text("初始队形（运行中随时可实时切换）", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                Spacer(Modifier.height(4.dp))
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    FOLLOW_FORMATIONS.forEach { (key, label) ->
                        VmFilterChip(
                            text = label,
                            selected = formation.equals(key, ignoreCase = true),
                            onClick = { onFormationChange(key) },
                        )
                    }
                }
                if (!formation.equals("stack", ignoreCase = true)) {
                    Spacer(Modifier.height(6.dp))
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text("间距", fontSize = 11.sp, color = VmColors.Muted)
                        listOf(1.2, 1.8, 2.4, 3.2).forEach { sp ->
                            VmFilterChip(
                                text = "${String.format(Locale.US, "%.1f", sp)}格",
                                selected = kotlin.math.abs(spacing - sp) < 0.25,
                                onClick = { onSpacingChange(sp) },
                            )
                        }
                    }
                }
                Spacer(Modifier.height(8.dp))
                OutlinedTextField(
                    value = distance,
                    onValueChange = onDistanceChange,
                    label = { Text("右键交互距离（格，默认 2.0）", fontSize = 11.sp) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                    textStyle = TextStyle(fontSize = 13.sp),
                    shape = RoundedCornerShape(12.dp),
                    colors = vmTextFieldColors(),
                )
                Spacer(Modifier.height(6.dp))
                VmSwitchRow(
                    title = "视野外 /tpask 传送",
                    subtitle = "目标离开视野或瞬移后自动先蹲下起身再发送 /tpask",
                    checked = useTpask,
                    enabled = !busy,
                    onCheckedChange = onUseTpaskChange,
                )
                VmSwitchRow(
                    title = "允许地图网站远距引导",
                    subtitle = "默认关闭：只用游戏内实时实体坐标，避免地图延迟导致原地打转",
                    checked = useExternalPos,
                    enabled = !busy,
                    onCheckedChange = onUseExternalPosChange,
                )
                if (!errorText.isNullOrBlank()) {
                    Spacer(Modifier.height(6.dp))
                    Text(errorText, fontSize = 11.sp, color = VmColors.Danger)
                }
            }
        },
        confirmButton = {
            TextButton(enabled = !busy, onClick = onConfirm) {
                Text(if (busy) "提交中…" else "开始追随", fontWeight = FontWeight.Bold)
            }
        },
        dismissButton = {
            TextButton(enabled = !busy, onClick = onDismiss) { Text("取消") }
        },
    )
}

private fun followStateColors(state: String, riding: Boolean, sneaking: Boolean): Pair<Color, Color> = when {
    riding || state.equals("riding", ignoreCase = true) -> VmColors.Success to VmColors.SuccessBg
    sneaking || state in setOf("unmounting_sneak", "unmounting_stand") -> VmColors.Warning to VmColors.WarningBg
    state in setOf("pathing", "pathing_partial", "interacting", "switching_hand", "clearing_hand", "in_range_waiting", "in_formation") ->
        VmColors.Info to VmColors.InfoBg
    state in setOf("path_failed", "no_empty_slot", "target_offline") -> VmColors.Danger to VmColors.DangerBg
    else -> VmColors.AccentDeep to VmColors.AccentSoft
}

private fun followStateShort(state: String, riding: Boolean): String = when {
    riding -> "骑乘中"
    else -> when (state.trim().lowercase()) {
        "idle" -> "空闲"
        "starting" -> "启动中"
        "waiting_target" -> "待上线"
        "target_offline" -> "已离线"
        "target_out_of_range" -> "超出视野"
        "tpask_requested" -> "等待TP"
        "target_entity_missing" -> "待实体出现"
        "unmounting_sneak" -> "蹲下恢复"
        "unmounting_stand" -> "起身待TP"
        "waiting_inventory" -> "待背包同步"
        "switching_hand" -> "切空手"
        "clearing_hand" -> "腾主手"
        "no_empty_slot" -> "背包已满"
        "in_range_waiting" -> "待右键"
        "in_formation" -> "已到位"
        "interacting" -> "右键中"
        "riding" -> "骑乘中"
        "dismounted" -> "已掉落"
        "waiting_world" -> "待开区块"
        "waiting_chunks" -> "待加载区块"
        "pathing" -> "寻路中"
        "pathing_partial" -> "部分寻路"
        "path_failed" -> "寻路失败"
        "path_waiting" -> "待重算"
        "respawned" -> "重生恢复"
        "stopped" -> "已停止"
        "reconnecting" -> "重连中"
        else -> state.ifBlank { "追随中" }
    }
}

private val FOLLOW_FORMATIONS = listOf(
    "stack" to "叠罗汉坐头",
    "trail" to "沿路一字",
    "crowd" to "簇拥环绕",
    "line" to "横排并列",
    "v_shape" to "V字雁行",
)

private fun followFormationLabel(key: String): String = when (key.trim().lowercase()) {
    "stack" -> "叠罗汉坐头"
    "trail" -> "沿路一字"
    "crowd" -> "簇拥环绕"
    "line" -> "横排并列"
    "v_shape" -> "V字雁行"
    else -> key.ifBlank { "叠罗汉坐头" }
}

private fun followSourceShort(source: String): String = when (source.trim().lowercase()) {
    "entity" -> "游戏实时"
    "swarm" -> "队友实时"
    "external" -> "地图网站"
    "last_known" -> "最后位置"
    else -> "无坐标"
}
