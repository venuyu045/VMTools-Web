package com.vmtools.app.ui

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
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
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.DispatchAfkConfig
import com.vmtools.app.data.DispatchBotItem
import com.vmtools.app.data.DispatchOverview
import com.vmtools.app.data.DispatchQueueItem
import com.vmtools.app.data.DispatchServerStatus
import com.vmtools.app.data.DispatchTaskRow
import com.vmtools.app.data.Session
import com.vmtools.app.data.TasksDispatchApi
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneOffset

private fun dispatchServerLabel(state: String?): String = when (state?.uppercase()) {
    "RUNNING" -> "运行中"
    "SUSPECTED" -> "检测中"
    "MAINTENANCE" -> "维护中"
    else -> state?.ifBlank { "未知" } ?: "未知"
}

private fun dispatchServerColors(state: String?): StatusColors = when (state?.uppercase()) {
    "RUNNING" -> StatusColors(VmColors.Success, VmColors.SuccessBg)
    "SUSPECTED" -> StatusColors(VmColors.Warning, VmColors.WarningBg)
    "MAINTENANCE" -> StatusColors(VmColors.Danger, VmColors.DangerBg)
    else -> StatusColors(VmColors.Muted, VmColors.Track)
}

private fun dispatchRegionMeta(region: String): Pair<String, StatusColors> = when (region.lowercase()) {
    "build" -> "建造区" to StatusColors(VmColors.Success, VmColors.SuccessBg)
    "supply" -> "补货区" to StatusColors(VmColors.Warning, VmColors.WarningBg)
    "spawn" -> "主城" to StatusColors(VmColors.Info, VmColors.InfoBg)
    "unknown", "" -> "越界/未知" to StatusColors(VmColors.Muted, VmColors.Track)
    else -> region to StatusColors(VmColors.Sec, VmColors.Track)
}

private fun dispatchActionText(action: String): String = when (action.lowercase()) {
    "building" -> "建造中"
    "restocking" -> "补货中"
    "returning" -> "回区中"
    "waiting" -> "等待中"
    "afk" -> "挂机中"
    "recovering" -> "恢复中"
    "offline" -> "离线"
    else -> action.ifBlank { "空闲" }
}

private fun dispatchAfkStrategyLabel(s: String): String = when (s.lowercase()) {
    "wander" -> "随机游走"
    "command" -> "执行指令"
    else -> "原地待机"
}

private fun dispatchTaskTypeLabel(t: String): String = when (t.lowercase()) {
    "map_art" -> "地图画"
    "logistics" -> "物流"
    "scan" -> "仓库扫描"
    "projection" -> "投影"
    "manual" -> "手动"
    else -> t.ifBlank { "任务" }
}

private fun dispatchPauseReasonLabel(r: String): String = when (r.uppercase()) {
    "PAUSED_BY_USER" -> "用户暂停"
    "PAUSED_BY_MAINTENANCE" -> "维护暂停"
    "PAUSED_BY_DEATH_LOOP" -> "死亡循环"
    "PAUSED_BY_ENV_GUARD" -> "环境守卫"
    else -> r
}

private fun formatProbeCountdown(nextProbeAt: String?, nowMs: Long): Pair<String, Boolean> {
    if (nextProbeAt.isNullOrBlank()) return "未安排" to false
    val targetMs = runCatching { OffsetDateTime.parse(nextProbeAt).toInstant().toEpochMilli() }.getOrNull()
        ?: runCatching { Instant.parse(nextProbeAt).toEpochMilli() }.getOrNull()
        ?: runCatching {
            // SQLite 常见无偏移的 naive UTC 字符串（如 2026-12-31T12:34:56）
            LocalDateTime.parse(nextProbeAt.trim().replace(' ', 'T'))
                .toInstant(ZoneOffset.UTC).toEpochMilli()
        }.getOrNull()
        ?: return "—" to false
    val diffSec = ((targetMs - nowMs) / 1000L).toInt()
    if (diffSec <= 0) return "已到期" to true
    val h = diffSec / 3600
    val m = (diffSec % 3600) / 60
    val s = diffSec % 60
    val txt = when {
        h > 0 -> "${h}时${m}分${s}秒"
        m > 0 -> "${m}分${s}秒"
        else -> "${s}秒"
    }
    return txt to false
}

/**
 * 移植网站 DispatchCenterView.vue（调度中心）到 App：
 * - 有用的放外面：服务器维护状态与「立即探活」、4 格概览统计、Bot 实时状态与任务队列（↑↓调序/改优先级/删除/派发）、地图画快捷控制。
 * - 低频/占空间叠起来：探活参数配置、探活历史（最近 20 条）、每个 Bot 的背包快照、每个 Bot 的 AFK 策略表单默认折叠收起。
 */
@Composable
fun DispatchCenterPane(
    session: Session,
    externalReloadKey: Int = 0,
    onOpenMapArtTask: (String) -> Unit,
    onToast: (String, NoticeTone) -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    val foreground = rememberAppForeground()
    var reload by remember { mutableStateOf(0) }
    var overviewState by remember { mutableStateOf<UiState<DispatchOverview>>(UiState.Loading) }
    var serverState by remember { mutableStateOf<DispatchServerStatus?>(null) }
    var botsState by remember { mutableStateOf<UiState<List<DispatchBotItem>>>(UiState.Loading) }
    var botInstanceMap by remember { mutableStateOf<Map<String, String>>(emptyMap()) }

    var nowMs by remember { mutableStateOf(System.currentTimeMillis()) }
    var probing by remember { mutableStateOf(false) }
    var savingServer by remember { mutableStateOf(false) }
    var serverConfigExpanded by remember { mutableStateOf(false) }
    var serverHistoryExpanded by remember { mutableStateOf(false) }

    var expandedInvBots by remember { mutableStateOf<Set<String>>(emptySet()) }
    var expandedAfkBots by remember { mutableStateOf<Set<String>>(emptySet()) }
    var busyBotActionIds by remember { mutableStateOf<Set<String>>(emptySet()) }

    var taskTab by remember { mutableStateOf("all") }
    var addQueueTargetBot by remember { mutableStateOf<DispatchBotItem?>(null) }
    var editQueueItem by remember { mutableStateOf<DispatchQueueItem?>(null) }
    var dispatchTaskDialog by remember { mutableStateOf<DispatchTaskRow?>(null) }
    var deleteTaskConfirm by remember { mutableStateOf<DispatchTaskRow?>(null) }

    // 每秒刷新下次探活倒计时（仅前台）
    LaunchedEffect(foreground) {
        if (!foreground) return@LaunchedEffect
        while (true) {
            nowMs = System.currentTimeMillis()
            delay(1000L)
        }
    }

    LaunchedEffect(reload, externalReloadKey) {
        if (overviewState !is UiState.Success) overviewState = UiState.Loading
        if (botsState !is UiState.Success) botsState = UiState.Loading
        val (ovR, srvR, botsR, mfR) = coroutineScope {
            val a = async(Dispatchers.IO) { TasksDispatchApi.getOverview(session.baseUrl, session.token) }
            val b = async(Dispatchers.IO) { TasksDispatchApi.getServer(session.baseUrl, session.token) }
            val c = async(Dispatchers.IO) { TasksDispatchApi.listDispatchBots(session.baseUrl, session.token) }
            val d = async(Dispatchers.IO) { ApiClient.fullBots(session.baseUrl, session.token) }
            listOf(a.await(), b.await(), c.await(), d.await())
        }
        @Suppress("UNCHECKED_CAST")
        when (val ov = ovR as ApiResult<DispatchOverview>) {
            is ApiResult.Ok -> {
                overviewState = UiState.Success(ov.data)
                if (serverState == null && ov.data.server != null) serverState = ov.data.server
            }
            is ApiResult.Err -> {
                if (ov.code == 401) { onUnauthorized("登录已过期，请重新登录"); return@LaunchedEffect }
                if (overviewState !is UiState.Success) overviewState = UiState.Error(ov.message)
            }
        }
        @Suppress("UNCHECKED_CAST")
        when (val srv = srvR as ApiResult<DispatchServerStatus>) {
            is ApiResult.Ok -> serverState = srv.data
            is ApiResult.Err -> if (srv.code == 401) { onUnauthorized("登录已过期，请重新登录"); return@LaunchedEffect }
        }
        @Suppress("UNCHECKED_CAST")
        when (val bt = botsR as ApiResult<List<DispatchBotItem>>) {
            is ApiResult.Ok -> botsState = UiState.Success(bt.data)
            is ApiResult.Err -> {
                if (bt.code == 401) { onUnauthorized("登录已过期，请重新登录"); return@LaunchedEffect }
                if (botsState !is UiState.Success) botsState = UiState.Error(bt.message)
            }
        }
        @Suppress("UNCHECKED_CAST")
        when (val mf = mfR as ApiResult<com.vmtools.app.data.MfBotsResponse>) {
            is ApiResult.Ok -> {
                botInstanceMap = mf.data.items.filter { it.botId.isNotBlank() && it.instanceId.isNotBlank() }
                    .associate { it.botId to it.instanceId }
            }
            else -> {}
        }
    }

    ContentRevisionEffect(session, part = "dispatch", onUnauthorized = onUnauthorized) { reload += 1 }

    val overview = (overviewState as? UiState.Success)?.data
    val botCards = (botsState as? UiState.Success)?.data ?: emptyList()
    val allTasks = overview?.tasks ?: emptyList()

    fun moveBotQueue(bot: DispatchBotItem, index: Int, dir: Int) {
        val target = index + dir
        if (target < 0 || target >= bot.queue.size || bot.botId in busyBotActionIds) return
        val mutable = bot.queue.toMutableList()
        val tmp = mutable[index]
        mutable[index] = mutable[target]
        mutable[target] = tmp
        val orderedIds = mutable.map { it.id }
        busyBotActionIds = busyBotActionIds + bot.botId
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                TasksDispatchApi.reorderQueue(session.baseUrl, session.token, bot.botId, orderedIds)
            }
            busyBotActionIds = busyBotActionIds - bot.botId
            when (r) {
                is ApiResult.Ok -> reload += 1
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else onToast("调序失败：${r.message}", NoticeTone.Danger)
                }
            }
        }
    }

    fun removeQueueItem(botId: String, q: DispatchQueueItem) {
        if (botId in busyBotActionIds) return
        busyBotActionIds = busyBotActionIds + botId
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                TasksDispatchApi.deleteQueue(session.baseUrl, session.token, q.id)
            }
            busyBotActionIds = busyBotActionIds - botId
            when (r) {
                is ApiResult.Ok -> {
                    onToast("已从队列移除「${q.name}」", NoticeTone.Success)
                    reload += 1
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else onToast(r.message, NoticeTone.Danger)
                }
            }
        }
    }

    fun controlMapArt(row: DispatchTaskRow, action: String) {
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                ApiClient.control(session.baseUrl, session.token, row.id, action)
            }
            when (r) {
                is ApiResult.Ok -> {
                    val label = when (action) {
                        "pause" -> "已暂停"
                        "resume" -> "已恢复"
                        "stop" -> "已停止"
                        else -> "已执行"
                    }
                    onToast("${row.name}：$label", NoticeTone.Success)
                    reload += 1
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else onToast(r.message, NoticeTone.Danger)
                }
            }
        }
    }

    Column(Modifier.fillMaxWidth()) {
        // ── 1. 服务器状态精简卡（配置与历史默认折叠） ──
        DispatchServerCard(
            server = serverState,
            botCards = botCards,
            nowMs = nowMs,
            probing = probing,
            saving = savingServer,
            configExpanded = serverConfigExpanded,
            historyExpanded = serverHistoryExpanded,
            onToggleConfig = { serverConfigExpanded = !serverConfigExpanded },
            onToggleHistory = { serverHistoryExpanded = !serverHistoryExpanded },
            onProbeNow = {
                if (probing) return@DispatchServerCard
                probing = true
                scope.launch {
                    val r = withContext(Dispatchers.IO) { TasksDispatchApi.probeServer(session.baseUrl, session.token) }
                    probing = false
                    when (r) {
                        is ApiResult.Ok -> {
                            serverState = r.data
                            // PUT/POST 返回不含 history，补拉完整状态避免探活历史被清空
                            val full = withContext(Dispatchers.IO) {
                                TasksDispatchApi.getServer(session.baseUrl, session.token)
                            }
                            if (full is ApiResult.Ok) serverState = full.data
                            onToast("已完成一次探活", NoticeTone.Success)
                        }
                        is ApiResult.Err -> {
                            if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                            else onToast("探活失败：${r.message}", NoticeTone.Danger)
                        }
                    }
                }
            },
            onSaveConfig = { threshold, intervalS, probeBotId ->
                if (savingServer) return@DispatchServerCard
                savingServer = true
                scope.launch {
                    val r = withContext(Dispatchers.IO) {
                        TasksDispatchApi.updateServerConfig(session.baseUrl, session.token, threshold, intervalS, probeBotId)
                    }
                    savingServer = false
                    when (r) {
                        is ApiResult.Ok -> {
                            serverState = r.data
                            val full = withContext(Dispatchers.IO) {
                                TasksDispatchApi.getServer(session.baseUrl, session.token)
                            }
                            if (full is ApiResult.Ok) serverState = full.data
                            serverConfigExpanded = false
                            onToast("探活配置已保存", NoticeTone.Success)
                        }
                        is ApiResult.Err -> {
                            if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                            else onToast("保存失败：${r.message}", NoticeTone.Danger)
                        }
                    }
                }
            },
        )

        // ── 2. 4 格概览统计 ──
        if (overview != null) {
            val st = overview.stats
            Row(
                Modifier.fillMaxWidth().padding(bottom = 10.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                MiniStatBox("运行中", st.running.toString(), VmColors.AccentDeep, Modifier.weight(1f))
                MiniStatBox("排队中", st.queued.toString(), VmColors.Warning, Modifier.weight(1f))
                MiniStatBox("已完成", st.completed.toString(), VmColors.Success, Modifier.weight(1f))
                MiniStatBox("空闲 Bot", "${st.botIdle}/${st.botTotal}", VmColors.Info, Modifier.weight(1f))
            }
        }

        // ── 3. Bot 状态与任务排布 ──
        SectionTitle("Bot 状态与任务排布 (${botCards.size})", modifier = Modifier.padding(top = 2.dp, bottom = 4.dp))
        when (val bs = botsState) {
            is UiState.Loading -> VmCard { LoadingView() }
            is UiState.Error -> VmCard { ErrorView(bs.message, onRetry = { reload += 1 }) }
            is UiState.Success -> {
                if (bs.data.isEmpty()) {
                    VmCard(modifier = Modifier.padding(bottom = 8.dp)) {
                        EmptyView("暂无调度 Bot", hint = "需创建 mineflayer 或 rust_afk 实例后才会在此显示。")
                    }
                } else {
                    bs.data.forEach { bot ->
                        DispatchBotCard(
                            session = session,
                            bot = bot,
                            instanceId = botInstanceMap[bot.botId].orEmpty(),
                            busy = bot.botId in busyBotActionIds,
                            invExpanded = bot.botId in expandedInvBots,
                            afkExpanded = bot.botId in expandedAfkBots,
                            onToggleInv = {
                                expandedInvBots = if (bot.botId in expandedInvBots) expandedInvBots - bot.botId else expandedInvBots + bot.botId
                            },
                            onToggleAfk = {
                                expandedAfkBots = if (bot.botId in expandedAfkBots) expandedAfkBots - bot.botId else expandedAfkBots + bot.botId
                            },
                            onMoveQueue = { idx, dir -> moveBotQueue(bot, idx, dir) },
                            onEditQueue = { q -> editQueueItem = q },
                            onRemoveQueue = { q -> removeQueueItem(bot.botId, q) },
                            onAddQueue = { addQueueTargetBot = bot },
                            onSaveAfk = { cfg ->
                                busyBotActionIds = busyBotActionIds + bot.botId
                                scope.launch {
                                    val r = withContext(Dispatchers.IO) {
                                        TasksDispatchApi.saveAfk(session.baseUrl, session.token, bot.botId, cfg)
                                    }
                                    busyBotActionIds = busyBotActionIds - bot.botId
                                    when (r) {
                                        is ApiResult.Ok -> {
                                            expandedAfkBots = expandedAfkBots - bot.botId
                                            onToast("${bot.name} 的 AFK 策略已保存", NoticeTone.Success)
                                            reload += 1
                                        }
                                        is ApiResult.Err -> {
                                            if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                                            else onToast("保存失败：${r.message}", NoticeTone.Danger)
                                        }
                                    }
                                }
                            },
                        )
                    }
                }
            }
        }

        // ── 4. 可派发 / 快捷控制任务列表 ──
        SectionTitle("可调度任务列表", modifier = Modifier.padding(top = 8.dp, bottom = 4.dp))
        Row(
            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(bottom = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            listOf("all" to "全部", "map_art" to "地图画", "logistics" to "物流", "scan" to "仓库扫描").forEach { (k, label) ->
                VmFilterChip(text = label, selected = taskTab == k, onClick = { taskTab = k })
            }
        }
        val shownTasks = allTasks.filter { taskTab == "all" || it.type == taskTab }.take(30)
        when (val ovs = overviewState) {
            is UiState.Loading -> VmCard { LoadingView() }
            is UiState.Error -> VmCard { ErrorView(ovs.message, onRetry = { reload += 1 }) }
            is UiState.Success -> {
                if (shownTasks.isEmpty()) {
                    VmCard { EmptyView("暂无匹配任务") }
                } else {
                    shownTasks.forEach { row ->
                        DispatchTaskQuickCard(
                            row = row,
                            onOpen = { if (row.type == "map_art") onOpenMapArtTask(row.id) },
                            onControl = { action -> controlMapArt(row, action) },
                            onDispatch = { dispatchTaskDialog = row },
                            onDelete = { deleteTaskConfirm = row },
                        )
                    }
                }
            }
        }
    }

    // ── 为指定 Bot 加入任务到队列弹窗 ──
    addQueueTargetBot?.let { bot ->
        AddQueueDialog(
            title = "加入队列 · ${bot.name}",
            fixedBot = bot,
            bots = botCards,
            allTasks = allTasks,
            onDismiss = { addQueueTargetBot = null },
            onSubmit = { targetBotId, taskType, taskId, priority ->
                addQueueTargetBot = null
                scope.launch {
                    val r = withContext(Dispatchers.IO) {
                        TasksDispatchApi.addQueue(session.baseUrl, session.token, targetBotId, taskType, taskId, priority)
                    }
                    when (r) {
                        is ApiResult.Ok -> {
                            onToast("已加入队列", NoticeTone.Success)
                            reload += 1
                        }
                        is ApiResult.Err -> {
                            if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                            else onToast(r.message, NoticeTone.Danger)
                        }
                    }
                }
            },
        )
    }

    // ── 从任务列表派发到任意 Bot 队列弹窗 ──
    dispatchTaskDialog?.let { row ->
        DispatchOneTaskDialog(
            row = row,
            bots = botCards,
            onDismiss = { dispatchTaskDialog = null },
            onConfirm = { botId, priority ->
                dispatchTaskDialog = null
                val queueType = if (row.type == "scan") "scan" else if (row.type == "logistics") "logistics" else "map_art"
                scope.launch {
                    val r = withContext(Dispatchers.IO) {
                        TasksDispatchApi.addQueue(session.baseUrl, session.token, botId, queueType, row.id, priority)
                    }
                    when (r) {
                        is ApiResult.Ok -> {
                            onToast("已派发「${row.name}」到 $botId 队列", NoticeTone.Success)
                            reload += 1
                        }
                        is ApiResult.Err -> {
                            if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                            else onToast(r.message, NoticeTone.Danger)
                        }
                    }
                }
            },
        )
    }

    // ── 编辑队列项（改优先级 / 转派其他 Bot） ──
    editQueueItem?.let { q ->
        var prioText by remember(q.id) { mutableStateOf(q.priority.toString()) }
        var targetBot by remember(q.id) { mutableStateOf(q.botId) }
        AlertDialog(
            onDismissRequest = { editQueueItem = null },
            containerColor = VmColors.Bg,
            title = { Text("编辑队列项", fontWeight = FontWeight.Bold) },
            text = {
                Column(Modifier.imePadding(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("[${dispatchTaskTypeLabel(q.taskType)}] ${q.name}", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                    OutlinedTextField(
                        value = prioText,
                        onValueChange = { prioText = it.filter { ch -> ch.isDigit() } },
                        label = { Text("优先级（0-99）") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                        singleLine = true,
                        colors = vmTextFieldColors(),
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Text("所属 Bot", fontSize = 12.sp, color = VmColors.Sec)
                    Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        botCards.forEach { b ->
                            VmFilterChip(text = b.name, selected = targetBot == b.botId, onClick = { targetBot = b.botId })
                        }
                    }
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    val prio = prioText.toIntOrNull()?.coerceIn(0, 99) ?: q.priority
                    editQueueItem = null
                    scope.launch {
                        val r = withContext(Dispatchers.IO) {
                            TasksDispatchApi.updateQueue(session.baseUrl, session.token, q.id, priority = prio, botId = targetBot)
                        }
                        when (r) {
                            is ApiResult.Ok -> {
                                onToast("队列项已更新", NoticeTone.Success)
                                reload += 1
                            }
                            is ApiResult.Err -> {
                                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                                else onToast(r.message, NoticeTone.Danger)
                            }
                        }
                    }
                }) {
                    Text("保存", color = VmColors.AccentDeep, fontWeight = FontWeight.Bold)
                }
            },
            dismissButton = {
                TextButton(onClick = { editQueueItem = null }) { Text("取消") }
            },
        )
    }

    // ── 删除地图画任务二次确认 ──
    deleteTaskConfirm?.let { row ->
        AlertDialog(
            onDismissRequest = { deleteTaskConfirm = null },
            containerColor = VmColors.Bg,
            title = { Text("删除任务？", fontWeight = FontWeight.Bold) },
            text = { Text("确认删除地图画任务「${row.name}」吗？此操作不可撤销。") },
            confirmButton = {
                TextButton(onClick = {
                    deleteTaskConfirm = null
                    scope.launch {
                        val r = withContext(Dispatchers.IO) {
                            TasksDispatchApi.deleteMapArtTask(session.baseUrl, session.token, row.id)
                        }
                        when (r) {
                            is ApiResult.Ok -> {
                                onToast("已删除「${row.name}」", NoticeTone.Success)
                                reload += 1
                            }
                            is ApiResult.Err -> {
                                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                                else onToast(r.message, NoticeTone.Danger)
                            }
                        }
                    }
                }) {
                    Text("确认删除", color = VmColors.Danger, fontWeight = FontWeight.Bold)
                }
            },
            dismissButton = {
                TextButton(onClick = { deleteTaskConfirm = null }) { Text("取消") }
            },
        )
    }
}

@Composable
private fun DispatchServerCard(
    server: DispatchServerStatus?,
    botCards: List<DispatchBotItem>,
    nowMs: Long,
    probing: Boolean,
    saving: Boolean,
    configExpanded: Boolean,
    historyExpanded: Boolean,
    onToggleConfig: () -> Unit,
    onToggleHistory: () -> Unit,
    onProbeNow: () -> Unit,
    onSaveConfig: (Int, Int, String?) -> Unit,
) {
    val sc = dispatchServerColors(server?.state)
    VmCard(modifier = Modifier.padding(bottom = 10.dp), padding = 14.dp, corner = 18.dp) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("服务器状态", fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, modifier = Modifier.weight(1f))
            StatusChip(dispatchServerLabel(server?.state), sc.fg, sc.bg)
        }
        if (server == null) {
            Spacer(Modifier.height(6.dp))
            Text("等待获取调度服务器状态…", fontSize = 12.sp, color = VmColors.Muted)
        } else {
            val (countdown, overdue) = formatProbeCountdown(server.nextProbeAt, nowMs)
            val probeBotName = botCards.firstOrNull { it.botId == server.probeBotId }?.name ?: server.probeBotId.ifBlank { "自动" }
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                MetricMini(
                    label = "连续失败",
                    value = "${server.consecutiveFailures} / ${server.failureThreshold}",
                    valueColor = if (server.consecutiveFailures >= server.failureThreshold) VmColors.Danger else VmColors.Ink,
                    modifier = Modifier.weight(1f),
                )
                MetricMini(
                    label = "下次探活",
                    value = countdown,
                    valueColor = if (overdue) VmColors.Warning else VmColors.Ink,
                    modifier = Modifier.weight(1f),
                )
            }
            Spacer(Modifier.height(6.dp))
            InfoRow("探测 Bot", probeBotName)
            InfoRow("最近结果", server.lastProbeResult.ifBlank { "—" })

            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                PillButton(
                    text = if (probing) "探活中…" else "立即探活",
                    onClick = onProbeNow,
                    enabled = !probing,
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    fontSize = 12,
                    verticalPadding = 7.dp,
                    modifier = Modifier.weight(1f),
                )
                OutlinedPillButton(
                    text = if (configExpanded) "收起配置" else "探活配置",
                    onClick = onToggleConfig,
                    fontSize = 12,
                    verticalPadding = 7.dp,
                    modifier = Modifier.weight(1f),
                )
            }

            // 折叠：低频探活参数配置
            AnimatedVisibility(visible = configExpanded) {
                var thrText by remember(server.failureThreshold, configExpanded) { mutableStateOf(server.failureThreshold.toString()) }
                var intText by remember(server.probeIntervalS, configExpanded) { mutableStateOf(server.probeIntervalS.toString()) }
                var pickedBot by remember(server.probeBotId, configExpanded) { mutableStateOf(server.probeBotId) }

                Column(Modifier.fillMaxWidth().padding(top = 10.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    ThinDivider()
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(
                            value = thrText,
                            onValueChange = { thrText = it.filter { ch -> ch.isDigit() } },
                            label = { Text("失败阈值") },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                            singleLine = true,
                            colors = vmTextFieldColors(),
                            shape = RoundedCornerShape(12.dp),
                            modifier = Modifier.weight(1f),
                        )
                        OutlinedTextField(
                            value = intText,
                            onValueChange = { intText = it.filter { ch -> ch.isDigit() } },
                            label = { Text("探活间隔(秒)") },
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                            singleLine = true,
                            colors = vmTextFieldColors(),
                            shape = RoundedCornerShape(12.dp),
                            modifier = Modifier.weight(1f),
                        )
                    }
                    Text("探测 Bot（不选则自动）", fontSize = 11.sp, color = VmColors.Muted)
                    Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        VmFilterChip(text = "自动", selected = pickedBot.isBlank(), onClick = { pickedBot = "" })
                        botCards.forEach { b ->
                            VmFilterChip(text = b.name, selected = pickedBot == b.botId, onClick = { pickedBot = b.botId })
                        }
                    }
                    PillButton(
                        text = if (saving) "保存中…" else "保存配置",
                        enabled = !saving,
                        onClick = {
                            val thr = thrText.toIntOrNull()?.coerceIn(1, 99) ?: server.failureThreshold
                            val iv = intText.toIntOrNull()?.coerceIn(30, 86400) ?: server.probeIntervalS
                            onSaveConfig(thr, iv, pickedBot.ifBlank { null })
                        },
                        bg = VmColors.Ink,
                        fg = VmColors.White,
                        modifier = Modifier.fillMaxWidth(),
                        fontSize = 12,
                        verticalPadding = 7.dp,
                    )
                }
            }

            // 折叠：探活历史记录
            if (server.history.isNotEmpty()) {
                Spacer(Modifier.height(6.dp))
                Text(
                    if (historyExpanded) "收起探活历史 (${server.history.size})" else "展开探活历史 (${server.history.size}) ›",
                    fontSize = 12.sp,
                    color = VmColors.AccentDeep,
                    fontWeight = FontWeight.Medium,
                    modifier = Modifier.clickable(onClick = onToggleHistory).padding(vertical = 4.dp),
                )
                AnimatedVisibility(visible = historyExpanded) {
                    Column(Modifier.fillMaxWidth().padding(top = 4.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        server.history.take(20).forEach { h ->
                            Row(
                                Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(10.dp))
                                    .background(VmColors.Elev)
                                    .padding(horizontal = 8.dp, vertical = 6.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Column(Modifier.weight(1f).padding(end = 6.dp)) {
                                    Text(
                                        "${formatTime(h.ts)} · ${h.stateFrom.ifBlank { "-" }} → ${h.stateTo.ifBlank { "-" }}",
                                        fontSize = 11.sp,
                                        color = VmColors.Ink,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                    if (h.detail.isNotBlank() || h.method.isNotBlank()) {
                                        Text(
                                            listOfNotNull(h.method.takeIf { it.isNotBlank() }, h.detail.takeIf { it.isNotBlank() }).joinToString(" · "),
                                            fontSize = 10.sp,
                                            color = VmColors.Muted,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                    }
                                }
                                SmallTag(
                                    if (h.ok) "成功" else "失败",
                                    fg = if (h.ok) VmColors.Success else VmColors.Danger,
                                    bg = if (h.ok) VmColors.SuccessBg else VmColors.DangerBg,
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
private fun MetricMini(label: String, value: String, valueColor: Color, modifier: Modifier = Modifier) {
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(12.dp))
            .background(VmColors.Elev)
            .padding(horizontal = 10.dp, vertical = 8.dp),
    ) {
        Text(label, fontSize = 11.sp, color = VmColors.Muted)
        Text(value, fontSize = 15.sp, fontWeight = FontWeight.Bold, color = valueColor, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun MiniStatBox(label: String, value: String, color: Color, modifier: Modifier = Modifier) {
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(12.dp))
            .background(VmColors.Card)
            .border(1.dp, VmColors.Border, RoundedCornerShape(12.dp))
            .padding(vertical = 8.dp, horizontal = 4.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(value, fontSize = 16.sp, fontWeight = FontWeight.Bold, color = color, maxLines = 1)
        Text(label, fontSize = 10.sp, color = VmColors.Muted, maxLines = 1)
    }
}

@Composable
private fun DispatchBotCard(
    session: Session,
    bot: DispatchBotItem,
    instanceId: String,
    busy: Boolean,
    invExpanded: Boolean,
    afkExpanded: Boolean,
    onToggleInv: () -> Unit,
    onToggleAfk: () -> Unit,
    onMoveQueue: (Int, Int) -> Unit,
    onEditQueue: (DispatchQueueItem) -> Unit,
    onRemoveQueue: (DispatchQueueItem) -> Unit,
    onAddQueue: () -> Unit,
    onSaveAfk: (DispatchAfkConfig) -> Unit,
) {
    val (regionText, regionColors) = dispatchRegionMeta(bot.regionLabel)
    val subTab = when (bot.engine.trim().lowercase()) {
        "mcc" -> 1
        "rust_afk", "rust" -> 2
        else -> 0
    }
    val posStr = if (bot.posX != null && bot.posY != null && bot.posZ != null) {
        "${bot.posX.toInt()}, ${bot.posY.toInt()}, ${bot.posZ.toInt()}"
    } else "坐标未知"

    VmCard(modifier = Modifier.padding(bottom = 10.dp), padding = 12.dp, corner = 18.dp) {
        // 头部：头像 + 名称 + 引擎 + 在线
        Row(verticalAlignment = Alignment.CenterVertically) {
            if (instanceId.isNotBlank()) {
                BotAvatar(
                    session = session,
                    subTab = subTab,
                    instanceId = instanceId,
                    name = bot.name,
                    size = 38.dp,
                    corner = 12.dp,
                    bgColor = if (bot.online) Color(0xFF8C5A43) else Color(0xFF9A958A),
                )
                Spacer(Modifier.width(10.dp))
            }
            Column(Modifier.weight(1f).padding(end = 6.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(bot.name, fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    SmallTag(
                        if (subTab == 1) "MCC" else "MF",
                        fg = if (subTab == 1) VmColors.Info else VmColors.AccentDeep,
                        bg = if (subTab == 1) VmColors.InfoBg else VmColors.AccentSoft,
                    )
                }
                Text(
                    "$regionText · ${dispatchActionText(bot.action)} · $posStr",
                    fontSize = 11.sp,
                    color = VmColors.Sec,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            StatusChip(
                if (bot.online) "在线" else "离线",
                if (bot.online) VmColors.Success else VmColors.Muted,
                if (bot.online) VmColors.SuccessBg else VmColors.Track,
            )
        }

        // 血量 / 饱食紧凑双条
        if (bot.health != null || bot.food != null) {
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                VitalBar("血量", bot.health, 20.0, Modifier.weight(1f))
                VitalBar("饱食", bot.food, 20.0, Modifier.weight(1f))
            }
        }

        // 外露高频：任务队列
        Spacer(Modifier.height(8.dp))
        ThinDivider()
        Spacer(Modifier.height(6.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                "任务队列 (${bot.queue.size})",
                fontSize = 12.sp,
                fontWeight = FontWeight.SemiBold,
                color = VmColors.Ink,
                modifier = Modifier.weight(1f),
            )
            Text(
                "+ 加入队列",
                fontSize = 12.sp,
                fontWeight = FontWeight.SemiBold,
                color = VmColors.AccentDeep,
                modifier = Modifier.clickable(enabled = !busy, onClick = onAddQueue).padding(horizontal = 6.dp, vertical = 2.dp),
            )
        }
        if (bot.queue.isEmpty()) {
            Text("队列为空", fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.padding(vertical = 4.dp))
        } else {
            Spacer(Modifier.height(4.dp))
            bot.queue.forEachIndexed { idx, q ->
                Row(
                    Modifier
                        .fillMaxWidth()
                        .padding(vertical = 2.dp)
                        .clip(RoundedCornerShape(10.dp))
                        .background(VmColors.Elev)
                        .clickable { onEditQueue(q) }
                        .padding(horizontal = 8.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("${idx + 1}", fontSize = 11.sp, fontFamily = FontFamily.Monospace, color = VmColors.Muted, modifier = Modifier.width(16.dp))
                    SmallTag(dispatchTaskTypeLabel(q.taskType), fg = VmColors.AccentDeep, bg = VmColors.AccentSoft)
                    Spacer(Modifier.width(6.dp))
                    Text(
                        q.name,
                        fontSize = 12.sp,
                        color = VmColors.Ink,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    Text("P${q.priority}", fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.padding(horizontal = 4.dp))
                    Text(
                        "↑",
                        fontSize = 14.sp,
                        color = if (idx > 0 && !busy) VmColors.Ink else VmColors.Muted.copy(alpha = 0.4f),
                        modifier = Modifier.clickable(enabled = idx > 0 && !busy) { onMoveQueue(idx, -1) }.padding(horizontal = 5.dp),
                    )
                    Text(
                        "↓",
                        fontSize = 14.sp,
                        color = if (idx < bot.queue.lastIndex && !busy) VmColors.Ink else VmColors.Muted.copy(alpha = 0.4f),
                        modifier = Modifier.clickable(enabled = idx < bot.queue.lastIndex && !busy) { onMoveQueue(idx, 1) }.padding(horizontal = 5.dp),
                    )
                    Text(
                        "删",
                        fontSize = 11.sp,
                        color = VmColors.Danger,
                        fontWeight = FontWeight.Medium,
                        modifier = Modifier.clickable(enabled = !busy) { onRemoveQueue(q) }.padding(start = 6.dp),
                    )
                }
            }
        }

        // 折叠低频 1：背包快照 + AFK 策略双触发栏
        Spacer(Modifier.height(6.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                if (invExpanded) "收起背包 (${bot.inventory.size})" else "背包快照 (${bot.inventory.size}) ›",
                fontSize = 11.sp,
                color = VmColors.Sec,
                fontWeight = FontWeight.Medium,
                modifier = Modifier
                    .clip(RoundedCornerShape(8.dp))
                    .background(VmColors.Elev)
                    .clickable(onClick = onToggleInv)
                    .padding(horizontal = 8.dp, vertical = 5.dp),
            )
            val afkSummary = if (bot.afk.enabled) "开 · ${dispatchAfkStrategyLabel(bot.afk.strategy)}" else "关"
            Text(
                if (afkExpanded) "收起 AFK 设置" else "AFK $afkSummary ›",
                fontSize = 11.sp,
                color = if (bot.afk.enabled) VmColors.Success else VmColors.Sec,
                fontWeight = FontWeight.Medium,
                modifier = Modifier
                    .clip(RoundedCornerShape(8.dp))
                    .background(if (bot.afk.enabled) VmColors.SuccessBg else VmColors.Elev)
                    .clickable(onClick = onToggleAfk)
                    .padding(horizontal = 8.dp, vertical = 5.dp),
            )
        }

        // 展开背包快照
        AnimatedVisibility(visible = invExpanded) {
            Column(Modifier.fillMaxWidth().padding(top = 8.dp)) {
                if (bot.inventory.isEmpty()) {
                    Text("背包为空 / 未采集", fontSize = 11.sp, color = VmColors.Muted)
                } else {
                    bot.inventory.chunked(2).forEach { pair ->
                        Row(Modifier.fillMaxWidth().padding(bottom = 4.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            pair.forEach { itEntry ->
                                Row(
                                    Modifier
                                        .weight(1f)
                                        .clip(RoundedCornerShape(8.dp))
                                        .background(VmColors.Elev)
                                        .padding(horizontal = 8.dp, vertical = 4.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Text(
                                        itEntry.item.substringAfter(':'),
                                        fontSize = 11.sp,
                                        color = VmColors.Ink,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        modifier = Modifier.weight(1f),
                                    )
                                    Text("×${itEntry.count}", fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = VmColors.AccentDeep)
                                }
                            }
                            if (pair.size == 1) Spacer(Modifier.weight(1f))
                        }
                    }
                }
            }
        }

        // 展开 AFK 策略编辑表单
        AnimatedVisibility(visible = afkExpanded) {
            var enabled by remember(bot.botId, afkExpanded) { mutableStateOf(bot.afk.enabled) }
            var strategy by remember(bot.botId, afkExpanded) { mutableStateOf(bot.afk.strategy) }
            var intervalText by remember(bot.botId, afkExpanded) { mutableStateOf(bot.afk.intervalS.toString()) }
            var cmd by remember(bot.botId, afkExpanded) { mutableStateOf(bot.afk.command) }

            Column(
                Modifier
                    .fillMaxWidth()
                    .padding(top = 8.dp)
                    .clip(RoundedCornerShape(12.dp))
                    .background(VmColors.Elev)
                    .padding(10.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text("启用 AFK 策略", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink, modifier = Modifier.weight(1f))
                    Switch(
                        checked = enabled,
                        onCheckedChange = { enabled = it },
                        colors = SwitchDefaults.colors(checkedThumbColor = VmColors.White, checkedTrackColor = VmColors.Accent),
                    )
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    listOf("idle" to "原地待机", "wander" to "随机游走", "command" to "执行指令").forEach { (k, label) ->
                        VmFilterChip(text = label, selected = strategy == k, onClick = { if (enabled) strategy = k })
                    }
                }
                OutlinedTextField(
                    value = intervalText,
                    onValueChange = { intervalText = it.filter { ch -> ch.isDigit() } },
                    label = { Text("间隔（秒，5-3600）") },
                    enabled = enabled,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    singleLine = true,
                    colors = vmTextFieldColors(),
                    shape = RoundedCornerShape(10.dp),
                    modifier = Modifier.fillMaxWidth(),
                )
                if (strategy == "command") {
                    OutlinedTextField(
                        value = cmd,
                        onValueChange = { cmd = it },
                        label = { Text("AFK 指令") },
                        placeholder = { Text("如 /warp afk") },
                        enabled = enabled,
                        singleLine = true,
                        colors = vmTextFieldColors(),
                        shape = RoundedCornerShape(10.dp),
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                PillButton(
                    text = if (busy) "保存中…" else "保存 AFK 策略",
                    enabled = !busy,
                    onClick = {
                        val iv = intervalText.toIntOrNull()?.coerceIn(5, 3600) ?: 60
                        onSaveAfk(DispatchAfkConfig(enabled = enabled, strategy = strategy, command = cmd, intervalS = iv))
                    },
                    bg = VmColors.Ink,
                    fg = VmColors.White,
                    fontSize = 12,
                    verticalPadding = 7.dp,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
    }
}

@Composable
private fun VitalBar(label: String, value: Double?, max: Double, modifier: Modifier = Modifier) {
    val pct = if (value != null && value.isFinite()) (value / max).toFloat().coerceIn(0f, 1f) else 0f
    val color = when {
        value == null -> VmColors.Muted
        pct <= 0.3f -> VmColors.Danger
        pct <= 0.6f -> VmColors.Warning
        else -> VmColors.Success
    }
    Column(modifier) {
        Row(Modifier.fillMaxWidth()) {
            Text(label, fontSize = 10.sp, color = VmColors.Muted, modifier = Modifier.weight(1f))
            Text(value?.toInt()?.toString() ?: "—", fontSize = 10.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
        }
        Spacer(Modifier.height(2.dp))
        VmProgressBar(progress = pct, height = 5.dp, color = color)
    }
}

@Composable
private fun DispatchTaskQuickCard(
    row: DispatchTaskRow,
    onOpen: () -> Unit,
    onControl: (String) -> Unit,
    onDispatch: () -> Unit,
    onDelete: () -> Unit,
) {
    val stColors = mapStatusColors(row.status)
    val summary = when (row.type) {
        "scan" -> "容器 ${row.scannedContainers}/${row.totalContainers} · ${formatInt(row.itemsScanned)} 物品"
        "logistics" -> buildString {
            append("${row.percent.toInt()}%")
            if (row.loopCount > 0) append(" · 循环 ${row.loopCount} 次")
            if (!row.currentState.isNullOrBlank()) append(" · ${row.currentState}")
        }
        else -> if (row.total > 0) "${formatInt(row.placed)} / ${formatInt(row.total)} (${row.percent.toInt()}%)" else "${row.percent.toInt()}%"
    }
    val canDispatch = row.type in setOf("map_art", "logistics", "scan")

    VmCard(modifier = Modifier.padding(bottom = 8.dp), padding = 12.dp, corner = 16.dp, onClick = if (row.type == "map_art") onOpen else null) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f).padding(end = 6.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    SmallTag(dispatchTaskTypeLabel(row.type), fg = VmColors.AccentDeep, bg = VmColors.AccentSoft)
                    Text(row.name, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                Spacer(Modifier.height(2.dp))
                Text(
                    buildString {
                        append(summary)
                        if (row.botNames.isNotEmpty()) append(" · ${row.botNames.joinToString("、")}")
                        if (!row.pauseReason.isNullOrBlank()) append(" · ${dispatchPauseReasonLabel(row.pauseReason)}")
                    },
                    fontSize = 11.sp,
                    color = VmColors.Muted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            StatusChip(row.statusLabel.ifBlank { mapStatusLabel(row.status) }, stColors.fg, stColors.bg)
        }
        if (row.type == "map_art" || canDispatch) {
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                if (row.type == "map_art") {
                    if (row.status == "running") {
                        OutlinedPillButton("暂停", { onControl("pause") }, fontSize = 11, verticalPadding = 4.dp, horizontalPadding = 10.dp)
                    }
                    if (row.status == "paused") {
                        OutlinedPillButton("恢复", { onControl("resume") }, fontSize = 11, verticalPadding = 4.dp, horizontalPadding = 10.dp)
                    }
                    if (row.status == "running" || row.status == "paused") {
                        OutlinedPillButton(
                            "停止",
                            { onControl("stop") },
                            fg = VmColors.Danger,
                            borderColor = VmColors.Danger.copy(alpha = 0.35f),
                            bg = VmColors.DangerBg,
                            fontSize = 11,
                            verticalPadding = 4.dp,
                            horizontalPadding = 10.dp,
                        )
                    }
                    if (row.status != "running") {
                        OutlinedPillButton(
                            "删除",
                            onDelete,
                            fg = VmColors.Danger,
                            borderColor = VmColors.Danger.copy(alpha = 0.35f),
                            bg = VmColors.DangerBg,
                            fontSize = 11,
                            verticalPadding = 4.dp,
                            horizontalPadding = 10.dp,
                        )
                    }
                }
                if (canDispatch) {
                    OutlinedPillButton(
                        "派发到队列",
                        onDispatch,
                        fg = VmColors.AccentDeep,
                        borderColor = VmColors.Accent.copy(alpha = 0.45f),
                        bg = VmColors.AccentSoft,
                        fontSize = 11,
                        verticalPadding = 4.dp,
                        horizontalPadding = 10.dp,
                    )
                }
            }
        }
    }
}

@Composable
private fun AddQueueDialog(
    title: String,
    fixedBot: DispatchBotItem,
    bots: List<DispatchBotItem>,
    allTasks: List<DispatchTaskRow>,
    onDismiss: () -> Unit,
    onSubmit: (String, String, String, Int) -> Unit,
) {
    val selectableTasks = remember(allTasks) {
        allTasks.filter { it.type in setOf("map_art", "logistics", "scan") }
    }
    var selectedTaskKey by remember { mutableStateOf(selectableTasks.firstOrNull()?.let { "${it.type}::${it.id}" }.orEmpty()) }
    var prioText by remember { mutableStateOf("0") }

    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = VmColors.Bg,
        title = { Text(title, fontWeight = FontWeight.Bold) },
        text = {
            Column(Modifier.imePadding(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("目标 Bot：${fixedBot.name}（${fixedBot.botId}）", fontSize = 12.sp, color = VmColors.Sec)
                OutlinedTextField(
                    value = prioText,
                    onValueChange = { prioText = it.filter { ch -> ch.isDigit() } },
                    label = { Text("优先级（0-99）") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    singleLine = true,
                    colors = vmTextFieldColors(),
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.fillMaxWidth(),
                )
                Text("选择要加入的任务", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Sec)
                if (selectableTasks.isEmpty()) {
                    EmptyView("暂无可调度任务")
                } else {
                    Column(
                        Modifier
                            .heightIn(max = 260.dp)
                            .fillMaxWidth()
                            .verticalScroll(rememberScrollState()),
                        verticalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        selectableTasks.forEach { t ->
                            val k = "${t.type}::${t.id}"
                            val selected = k == selectedTaskKey
                            Row(
                                Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(10.dp))
                                    .background(if (selected) VmColors.AccentSoft else VmColors.Card)
                                    .border(1.dp, if (selected) VmColors.Accent else VmColors.Border, RoundedCornerShape(10.dp))
                                    .clickable { selectedTaskKey = k }
                                    .padding(horizontal = 10.dp, vertical = 8.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                SmallTag(dispatchTaskTypeLabel(t.type), fg = VmColors.AccentDeep, bg = VmColors.AccentSoft)
                                Spacer(Modifier.width(6.dp))
                                Text(
                                    t.name,
                                    fontSize = 12.sp,
                                    color = if (selected) VmColors.AccentDeep else VmColors.Ink,
                                    fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(
                enabled = selectedTaskKey.contains("::"),
                onClick = {
                    val parts = selectedTaskKey.split("::", limit = 2)
                    val prio = prioText.toIntOrNull()?.coerceIn(0, 99) ?: 0
                    onSubmit(fixedBot.botId, parts[0], parts[1], prio)
                },
            ) {
                Text("加入队列", color = VmColors.AccentDeep, fontWeight = FontWeight.Bold)
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("取消") }
        },
    )
}

@Composable
private fun DispatchOneTaskDialog(
    row: DispatchTaskRow,
    bots: List<DispatchBotItem>,
    onDismiss: () -> Unit,
    onConfirm: (String, Int) -> Unit,
) {
    var selectedBotId by remember { mutableStateOf(bots.firstOrNull()?.botId.orEmpty()) }
    var prioText by remember { mutableStateOf("0") }

    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = VmColors.Bg,
        title = { Text("派发任务到 Bot 队列", fontWeight = FontWeight.Bold) },
        text = {
            Column(Modifier.imePadding(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("[${dispatchTaskTypeLabel(row.type)}] ${row.name}", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                Text("选择目标 Bot", fontSize = 12.sp, color = VmColors.Sec)
                if (bots.isEmpty()) {
                    Text("暂无可用 Bot", fontSize = 12.sp, color = VmColors.Muted)
                } else {
                    Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        bots.forEach { b ->
                            VmFilterChip(text = b.name, selected = selectedBotId == b.botId, onClick = { selectedBotId = b.botId })
                        }
                    }
                }
                OutlinedTextField(
                    value = prioText,
                    onValueChange = { prioText = it.filter { ch -> ch.isDigit() } },
                    label = { Text("优先级（0-99）") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    singleLine = true,
                    colors = vmTextFieldColors(),
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        },
        confirmButton = {
            TextButton(
                enabled = selectedBotId.isNotBlank(),
                onClick = { onConfirm(selectedBotId, prioText.toIntOrNull()?.coerceIn(0, 99) ?: 0) },
            ) {
                Text("派发", color = VmColors.AccentDeep, fontWeight = FontWeight.Bold)
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("取消") }
        },
    )
}
