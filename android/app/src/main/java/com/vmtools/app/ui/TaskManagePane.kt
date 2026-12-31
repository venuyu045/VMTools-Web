package com.vmtools.app.ui

import android.app.DatePickerDialog
import android.app.TimePickerDialog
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
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.Icon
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.ManualWorkBotItem
import com.vmtools.app.data.ScheduleTargetOption
import com.vmtools.app.data.ScheduledTaskItem
import com.vmtools.app.data.ScheduledTaskPayload
import com.vmtools.app.data.Session
import com.vmtools.app.data.TasksDispatchApi
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.Calendar
import java.util.Locale

private val WEEKDAY_LABELS = listOf("周一", "周二", "周三", "周四", "周五", "周六", "周日")

private fun schedTypeLabel(type: String): String = when (type.lowercase()) {
    "scan" -> "仓库扫描"
    "logistics" -> "物流任务"
    "map_art" -> "地图画"
    else -> type.ifBlank { "任务" }
}

private fun schedTypeColors(type: String): StatusColors = when (type.lowercase()) {
    "scan" -> StatusColors(VmColors.Info, VmColors.InfoBg)
    "logistics" -> StatusColors(Color(0xFF4F5D8A), Color(0xFFE8ECF5))
    "map_art" -> StatusColors(VmColors.AccentDeep, VmColors.AccentSoft)
    else -> StatusColors(VmColors.Sec, VmColors.Track)
}

private fun sysTaskTypeLabel(type: String): String = when (type.lowercase()) {
    "logistics" -> "物流"
    "mapart", "map_art" -> "地图画"
    "projection" -> "投影"
    "scan" -> "仓库扫描"
    "manual" -> "手动"
    else -> type.ifBlank { "工作" }
}

private fun manualBotStatusLabel(s: String): Pair<String, StatusColors> = when (s.lowercase()) {
    "online" -> "在线" to StatusColors(VmColors.Success, VmColors.SuccessBg)
    "connecting" -> "连接中" to StatusColors(VmColors.Warning, VmColors.WarningBg)
    "error" -> "异常" to StatusColors(VmColors.Danger, VmColors.DangerBg)
    else -> "离线" to StatusColors(VmColors.Muted, VmColors.Track)
}

/**
 * 移植网站 TaskManageView.vue（任务管理）到 App：
 * - 有用的放外面：定时任务卡片（名/类型/目标/时间/Bot/启用开关/编辑/删除）与 Bot 手动工作标记（状态/当前系统工作/工作中开关/名称编辑）。
 * - 低频/说明叠起来：长段教学说明收进「说明」弹窗，定时任务的自动上下线开关/上次执行时间/任务 ID 收进卡片折叠区。
 */
@Composable
fun TaskManagePane(
    session: Session,
    externalReloadKey: Int = 0,
    openCreateTrigger: Int = 0,
    onToast: (String, NoticeTone) -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var reload by remember { mutableStateOf(0) }
    var botsState by remember { mutableStateOf<UiState<List<ManualWorkBotItem>>>(UiState.Loading) }
    var schedState by remember { mutableStateOf<UiState<List<ScheduledTaskItem>>>(UiState.Loading) }
    var botInstanceMap by remember { mutableStateOf<Map<String, String>>(emptyMap()) }
    var botEngineMap by remember { mutableStateOf<Map<String, String>>(emptyMap()) }
    var busyBotIds by remember { mutableStateOf<Set<String>>(emptySet()) }
    var busySchedIds by remember { mutableStateOf<Set<String>>(emptySet()) }
    var expandedSchedIds by remember { mutableStateOf<Set<String>>(emptySet()) }

    var showHelp by remember { mutableStateOf(false) }
    var manualEditBot by remember { mutableStateOf<ManualWorkBotItem?>(null) }
    var showSchedEditor by remember { mutableStateOf(false) }
    var editingSched by remember { mutableStateOf<ScheduledTaskItem?>(null) }
    var deleteConfirm by remember { mutableStateOf<ScheduledTaskItem?>(null) }

    // 响应父级「新建定时任务」快捷触发
    LaunchedEffect(openCreateTrigger) {
        if (openCreateTrigger > 0) {
            editingSched = null
            showSchedEditor = true
        }
    }

    LaunchedEffect(reload, externalReloadKey) {
        if (botsState !is UiState.Success) botsState = UiState.Loading
        if (schedState !is UiState.Success) schedState = UiState.Loading
        val (br, sr, mfR) = coroutineScope {
            val b = async(Dispatchers.IO) { TasksDispatchApi.getManualWork(session.baseUrl, session.token) }
            val s = async(Dispatchers.IO) { TasksDispatchApi.listScheduled(session.baseUrl, session.token) }
            val m = async(Dispatchers.IO) { ApiClient.fullBots(session.baseUrl, session.token) }
            Triple(b.await(), s.await(), m.await())
        }
        when (mfR) {
            is ApiResult.Ok -> {
                botInstanceMap = mfR.data.items.filter { it.botId.isNotBlank() && it.instanceId.isNotBlank() }
                    .associate { it.botId to it.instanceId }
                botEngineMap = mfR.data.items.filter { it.botId.isNotBlank() }
                    .associate { it.botId to it.botEngine }
            }
            else -> {}
        }
        when (br) {
            is ApiResult.Ok -> botsState = UiState.Success(br.data)
            is ApiResult.Err -> {
                if (br.code == 401) { onUnauthorized("登录已过期，请重新登录"); return@LaunchedEffect }
                if (botsState !is UiState.Success) botsState = UiState.Error(br.message)
            }
        }
        when (sr) {
            is ApiResult.Ok -> schedState = UiState.Success(sr.data)
            is ApiResult.Err -> {
                if (sr.code == 401) { onUnauthorized("登录已过期，请重新登录"); return@LaunchedEffect }
                if (schedState !is UiState.Success) schedState = UiState.Error(sr.message)
            }
        }
    }

    ContentRevisionEffect(session, part = "scheduled", onUnauthorized = onUnauthorized) { reload += 1 }

    val botItems = (botsState as? UiState.Success)?.data ?: emptyList()

    fun saveManualWork(bot: ManualWorkBotItem, working: Boolean, workName: String) {
        if (bot.botId in busyBotIds) return
        busyBotIds = busyBotIds + bot.botId
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                TasksDispatchApi.setManualWork(session.baseUrl, session.token, bot.botId, working, workName.trim())
            }
            busyBotIds = busyBotIds - bot.botId
            when (r) {
                is ApiResult.Ok -> {
                    onToast(
                        if (working) "${bot.botId} 已标记「${workName.trim()}」" else "${bot.botId} 已解除工作标记",
                        NoticeTone.Success,
                    )
                    reload += 1
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else onToast(r.message, NoticeTone.Danger)
                }
            }
        }
    }

    fun patchScheduled(item: ScheduledTaskItem, enabled: Boolean? = null, autoManage: Boolean? = null) {
        if (item.id in busySchedIds) return
        busySchedIds = busySchedIds + item.id
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                TasksDispatchApi.patchScheduled(session.baseUrl, session.token, item.id, enabled = enabled, autoManage = autoManage)
            }
            busySchedIds = busySchedIds - item.id
            when (r) {
                is ApiResult.Ok -> {
                    val msg = when {
                        enabled != null -> if (enabled) "已启用「${item.name}」" else "已停用「${item.name}」"
                        autoManage != null -> if (autoManage) "已开启自动上下线" else "已关闭自动上下线"
                        else -> "已更新"
                    }
                    onToast(msg, NoticeTone.Success)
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
        // 顶部快捷操作栏（说明文字折叠进弹窗，不霸占首屏）
        Row(
            Modifier.fillMaxWidth().padding(bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            PillButton(
                text = "+ 新建定时任务",
                onClick = {
                    editingSched = null
                    showSchedEditor = true
                },
                bg = VmColors.Accent,
                fg = VmColors.White,
                fontSize = 13,
                verticalPadding = 8.dp,
                horizontalPadding = 12.dp,
            )
            Spacer(Modifier.weight(1f))
            OutlinedPillButton(
                text = "说明",
                onClick = { showHelp = true },
                fontSize = 12,
                verticalPadding = 6.dp,
                horizontalPadding = 10.dp,
            )
        }

        // ── 区块 1：定时任务（编辑/启停/新建） ──
        val schedList = (schedState as? UiState.Success)?.data ?: emptyList()
        SectionTitle(
            title = "定时任务 (${schedList.size})",
            modifier = Modifier.padding(top = 2.dp, bottom = 4.dp),
        )
        when (val ss = schedState) {
            is UiState.Loading -> VmCard { LoadingView() }
            is UiState.Error -> VmCard { ErrorView(ss.message, onRetry = { reload += 1 }) }
            is UiState.Success -> {
                if (ss.data.isEmpty()) {
                    VmCard(modifier = Modifier.padding(bottom = 8.dp)) {
                        EmptyView("暂无定时任务", hint = "点击上方「+ 新建定时任务」按计划自动执行扫描、物流或地图画。")
                    }
                } else {
                    ss.data.forEach { t ->
                        val expanded = t.id in expandedSchedIds
                        ScheduledTaskCard(
                            item = t,
                            busy = t.id in busySchedIds,
                            expanded = expanded,
                            onToggleExpand = {
                                expandedSchedIds = if (expanded) expandedSchedIds - t.id else expandedSchedIds + t.id
                            },
                            onToggleEnabled = { patchScheduled(t, enabled = it) },
                            onToggleAutoManage = { patchScheduled(t, autoManage = it) },
                            onEdit = {
                                editingSched = t
                                showSchedEditor = true
                            },
                            onDelete = { deleteConfirm = t },
                        )
                    }
                }
            }
        }

        // ── 区块 2：Bot 手动工作标记 ──
        SectionTitle(
            title = "手动工作标记 (${botItems.size})",
            modifier = Modifier.padding(top = 8.dp, bottom = 4.dp),
        )
        when (val bs = botsState) {
            is UiState.Loading -> VmCard { LoadingView() }
            is UiState.Error -> VmCard { ErrorView(bs.message, onRetry = { reload += 1 }) }
            is UiState.Success -> {
                if (bs.data.isEmpty()) {
                    VmCard { EmptyView("暂无可用 Bot", hint = "请先在管理页创建 mineflayer 或 rust_afk 实例并分配 bot_id。") }
                } else {
                    bs.data.forEach { bot ->
                        ManualWorkBotCard(
                            session = session,
                            instanceId = botInstanceMap[bot.botId].orEmpty(),
                            engine = botEngineMap[bot.botId].orEmpty(),
                            bot = bot,
                            busy = bot.botId in busyBotIds,
                            onToggle = { turnOn ->
                                if (!turnOn) {
                                    saveManualWork(bot, false, bot.manualName)
                                } else {
                                    val existingName = bot.manualName.trim()
                                    if (existingName.isNotEmpty()) {
                                        saveManualWork(bot, true, existingName)
                                    } else {
                                        manualEditBot = bot
                                    }
                                }
                            },
                            onEditName = { manualEditBot = bot },
                        )
                    }
                }
            }
        }
    }

    // ── 使用说明弹窗（把网页大段灰字说明收进这里） ──
    if (showHelp) {
        AlertDialog(
            onDismissRequest = { showHelp = false },
            containerColor = VmColors.Bg,
            title = { Text("任务管理说明", fontWeight = FontWeight.Bold, color = VmColors.Ink) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        "• 手动工作标记：自定义 MF Bot 正在做的事情（如挂机 farm、刷铁机），跨上下线保持。被标记「工作中」的 Bot 不会被自动调度派活（地图画 / 物流 / 仓库扫描 / 定时任务都会跳过它）。",
                        fontSize = 13.sp,
                        color = VmColors.Sec,
                    )
                    Text(
                        "• 定时任务：支持一次性 / 每天 / 每周定时调度仓库扫描、物流任务或地图画启动。开启「自动上下线」后到点会自动启动离线 Bot，任务结束且空闲后自动下线。",
                        fontSize = 13.sp,
                        color = VmColors.Sec,
                    )
                    Text(
                        "• 时间基准：定时任务按服务器业务时区（北京时间 Asia/Shanghai）匹配执行；终态任务记录默认保留 7 天。",
                        fontSize = 12.sp,
                        color = VmColors.Muted,
                    )
                }
            },
            confirmButton = {
                TextButton(onClick = { showHelp = false }) {
                    Text("知道了", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
                }
            },
        )
    }

    // ── 编辑/开启手动工作名称弹窗 ──
    manualEditBot?.let { bot ->
        var nameInput by remember(bot.botId) { mutableStateOf(bot.manualName) }
        AlertDialog(
            onDismissRequest = { manualEditBot = null },
            containerColor = VmColors.Bg,
            title = { Text("标记工作中 · ${bot.name.ifBlank { bot.botId }}", fontSize = 17.sp, fontWeight = FontWeight.Bold) },
            text = {
                Column(Modifier.imePadding()) {
                    Text(
                        "开启后将阻止自动调度向该 Bot 派活，直到手动解除。",
                        fontSize = 12.sp,
                        color = VmColors.Muted,
                    )
                    Spacer(Modifier.height(10.dp))
                    OutlinedTextField(
                        value = nameInput,
                        onValueChange = { nameInput = it },
                        label = { Text("工作名称（必填）") },
                        placeholder = { Text("如：挂机farm、刷铁机…") },
                        singleLine = true,
                        colors = vmTextFieldColors(),
                        shape = RoundedCornerShape(12.dp),
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            },
            confirmButton = {
                TextButton(
                    enabled = nameInput.trim().isNotEmpty(),
                    onClick = {
                        val finalName = nameInput.trim()
                        manualEditBot = null
                        saveManualWork(bot, true, finalName)
                    },
                ) {
                    Text("保存并标记", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
                }
            },
            dismissButton = {
                TextButton(onClick = { manualEditBot = null }) { Text("取消") }
            },
        )
    }

    // ── 新建 / 完整编辑定时任务弹窗 ──
    if (showSchedEditor) {
        ScheduledTaskEditorDialog(
            session = session,
            initial = editingSched,
            bots = botItems,
            onDismiss = {
                showSchedEditor = false
                editingSched = null
            },
            onSaved = { msg ->
                showSchedEditor = false
                editingSched = null
                onToast(msg, NoticeTone.Success)
                reload += 1
            },
            onError = { msg -> onToast(msg, NoticeTone.Danger) },
            onUnauthorized = onUnauthorized,
        )
    }

    // ── 删除定时任务确认 ──
    deleteConfirm?.let { t ->
        AlertDialog(
            onDismissRequest = { deleteConfirm = null },
            containerColor = VmColors.Bg,
            title = { Text("删除定时任务？", fontWeight = FontWeight.Bold) },
            text = { Text("确认删除「${t.name}」吗？删除后不会再按计划执行。") },
            confirmButton = {
                TextButton(onClick = {
                    val target = t
                    deleteConfirm = null
                    busySchedIds = busySchedIds + target.id
                    scope.launch {
                        val r = withContext(Dispatchers.IO) {
                            TasksDispatchApi.deleteScheduled(session.baseUrl, session.token, target.id)
                        }
                        busySchedIds = busySchedIds - target.id
                        when (r) {
                            is ApiResult.Ok -> {
                                onToast("已删除「${target.name}」", NoticeTone.Success)
                                reload += 1
                            }
                            is ApiResult.Err -> {
                                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                                else onToast(r.message, NoticeTone.Danger)
                            }
                        }
                    }
                }) {
                    Text("确认删除", color = VmColors.Danger, fontWeight = FontWeight.SemiBold)
                }
            },
            dismissButton = {
                TextButton(onClick = { deleteConfirm = null }) { Text("取消") }
            },
        )
    }
}

@Composable
private fun ScheduledTaskCard(
    item: ScheduledTaskItem,
    busy: Boolean,
    expanded: Boolean,
    onToggleExpand: () -> Unit,
    onToggleEnabled: (Boolean) -> Unit,
    onToggleAutoManage: (Boolean) -> Unit,
    onEdit: () -> Unit,
    onDelete: () -> Unit,
) {
    val tc = schedTypeColors(item.taskType)
    val prettyTime = remember(item.scheduleKind, item.scheduleText, item.runAt, item.scheduleTime, item.scheduleWeekday) {
        when (item.scheduleKind) {
            "once" -> "一次性 · ${item.runAt?.take(16)?.replace('T', ' ') ?: item.scheduleText}"
            "weekly" -> "每周${WEEKDAY_LABELS.getOrElse(item.scheduleWeekday) { "?" }} ${item.scheduleTime}"
            else -> "每天 ${item.scheduleTime.ifBlank { item.scheduleText }}"
        }
    }

    VmCard(modifier = Modifier.padding(bottom = 8.dp), padding = 12.dp, corner = 18.dp) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f).padding(end = 8.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(
                        item.name.ifBlank { "未命名定时任务" },
                        fontSize = 15.sp,
                        fontWeight = FontWeight.Bold,
                        color = VmColors.Ink,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f, fill = false),
                    )
                    SmallTag(schedTypeLabel(item.taskType), fg = tc.fg, bg = tc.bg)
                }
                Spacer(Modifier.height(3.dp))
                Text(
                    "$prettyTime · ${item.targetName.ifBlank { item.targetId }}",
                    fontSize = 12.sp,
                    color = VmColors.Sec,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            Switch(
                checked = item.enabled,
                onCheckedChange = onToggleEnabled,
                enabled = !busy,
                colors = SwitchDefaults.colors(
                    checkedThumbColor = VmColors.White,
                    checkedTrackColor = VmColors.Accent,
                ),
            )
        }

        Spacer(Modifier.height(6.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                "Bot：${if (item.botIds.isEmpty()) "未指定" else item.botIds.joinToString("、")}",
                fontSize = 11.sp,
                color = VmColors.Muted,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).padding(end = 8.dp),
            )
            Text(
                if (expanded) "收起详情" else "更多设置",
                fontSize = 11.sp,
                color = VmColors.AccentDeep,
                fontWeight = FontWeight.Medium,
                modifier = Modifier.clickable(onClick = onToggleExpand).padding(horizontal = 4.dp, vertical = 2.dp),
            )
        }

        // 次要字段默认折叠，需要时展开查看或改自动上下线
        AnimatedVisibility(visible = expanded) {
            Column(Modifier.fillMaxWidth().padding(top = 8.dp)) {
                ThinDivider()
                Spacer(Modifier.height(6.dp))
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text("自动上下线 Bot", fontSize = 13.sp, color = VmColors.Ink, fontWeight = FontWeight.Medium)
                        Text("到点自动上线，任务完成空闲后下线", fontSize = 11.sp, color = VmColors.Muted)
                    }
                    Switch(
                        checked = item.autoManage,
                        onCheckedChange = onToggleAutoManage,
                        enabled = !busy,
                        colors = SwitchDefaults.colors(
                            checkedThumbColor = VmColors.White,
                            checkedTrackColor = VmColors.Success,
                        ),
                    )
                }
                Spacer(Modifier.height(4.dp))
                InfoRow("上次执行", if (item.lastRunAt.isNullOrBlank()) "尚未执行" else formatTime(item.lastRunAt))
                InfoRow("任务 ID", shortId(item.id))
            }
        }

        Spacer(Modifier.height(8.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedPillButton(
                text = "编辑任务",
                onClick = onEdit,
                modifier = Modifier.weight(1f),
                enabled = !busy,
                fontSize = 12,
                verticalPadding = 6.dp,
            )
            OutlinedPillButton(
                text = "删除",
                onClick = onDelete,
                modifier = Modifier.weight(1f),
                fg = VmColors.Danger,
                borderColor = VmColors.Danger.copy(alpha = 0.35f),
                bg = VmColors.DangerBg,
                enabled = !busy,
                fontSize = 12,
                verticalPadding = 6.dp,
            )
        }
    }
}

@Composable
private fun ManualWorkBotCard(
    session: Session,
    instanceId: String,
    engine: String,
    bot: ManualWorkBotItem,
    busy: Boolean,
    onToggle: (Boolean) -> Unit,
    onEditName: () -> Unit,
) {
    val (stLabel, stColors) = manualBotStatusLabel(bot.status)
    val avatarSubTab = when (engine.trim().lowercase()) {
        "rust_afk", "rust" -> 2
        "mcc" -> 1
        else -> 0
    }
    VmCard(
        modifier = Modifier.padding(bottom = 8.dp),
        padding = 12.dp,
        corner = 18.dp,
        borderColor = if (bot.manualWorking) VmColors.Success.copy(alpha = 0.45f) else VmColors.Border,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            if (instanceId.isNotBlank()) {
                BotAvatar(
                    session = session,
                    subTab = avatarSubTab,
                    instanceId = instanceId,
                    name = bot.name.ifBlank { bot.botId },
                    size = 36.dp,
                    corner = 11.dp,
                    bgColor = if (bot.status.equals("online", true)) Color(0xFF8C5A43) else Color(0xFF9A958A),
                )
                Spacer(Modifier.width(10.dp))
            }
            Column(Modifier.weight(1f).padding(end = 8.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(
                        bot.botId,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.Bold,
                        color = VmColors.Ink,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    StatusChip(stLabel, stColors.fg, stColors.bg)
                }
                val sys = bot.systemTask
                Text(
                    if (sys != null) "系统：${sysTaskTypeLabel(sys.type)} · ${sys.name}" else "系统：空闲",
                    fontSize = 12.sp,
                    color = if (sys != null) VmColors.Sec else VmColors.Muted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.padding(top = 2.dp),
                )
            }
            Switch(
                checked = bot.manualWorking,
                onCheckedChange = onToggle,
                enabled = !busy,
                colors = SwitchDefaults.colors(
                    checkedThumbColor = VmColors.White,
                    checkedTrackColor = VmColors.Success,
                ),
            )
        }
        // 已开启工作标记时才展开自定义工作名与修改入口，避免空闲列表满屏输入框
        if (bot.manualWorking) {
            Spacer(Modifier.height(6.dp))
            Row(
                Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .background(VmColors.SuccessBg)
                    .clickable(enabled = !busy, onClick = onEditName)
                    .padding(horizontal = 10.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    "标记中：${bot.manualName.ifBlank { "手动工作" }}",
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Medium,
                    color = VmColors.Success,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Text("修改", fontSize = 12.sp, color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
            }
        }
    }
}

@Composable
private fun ScheduledTaskEditorDialog(
    session: Session,
    initial: ScheduledTaskItem?,
    bots: List<ManualWorkBotItem>,
    onDismiss: () -> Unit,
    onSaved: (String) -> Unit,
    onError: (String) -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val isEdit = initial != null

    var name by remember { mutableStateOf(initial?.name.orEmpty()) }
    var taskType by remember { mutableStateOf(initial?.taskType ?: "scan") }
    var targetId by remember { mutableStateOf(initial?.targetId.orEmpty()) }
    var selectedBots by remember { mutableStateOf(initial?.botIds?.toSet() ?: emptySet()) }
    var scheduleKind by remember { mutableStateOf(initial?.scheduleKind ?: "daily") }
    var scheduleTime by remember { mutableStateOf(initial?.scheduleTime?.ifBlank { "14:30" } ?: "14:30") }
    var scheduleWeekday by remember { mutableStateOf(initial?.scheduleWeekday ?: 0) }
    var runAt by remember {
        mutableStateOf(
            initial?.runAt?.take(19) ?: run {
                val cal = Calendar.getInstance().apply { add(Calendar.HOUR_OF_DAY, 1); set(Calendar.MINUTE, 0); set(Calendar.SECOND, 0) }
                String.format(
                    Locale.US,
                    "%04d-%02d-%02dT%02d:%02d:00",
                    cal.get(Calendar.YEAR),
                    cal.get(Calendar.MONTH) + 1,
                    cal.get(Calendar.DAY_OF_MONTH),
                    cal.get(Calendar.HOUR_OF_DAY),
                    cal.get(Calendar.MINUTE),
                )
            }
        )
    }
    var autoManage by remember { mutableStateOf(initial?.autoManage ?: true) }
    var targetOptions by remember { mutableStateOf<List<ScheduleTargetOption>>(emptyList()) }
    var loadingTargets by remember { mutableStateOf(false) }
    var saving by remember { mutableStateOf(false) }
    var showTargetPicker by remember { mutableStateOf(false) }

    LaunchedEffect(taskType) {
        loadingTargets = true
        val r = withContext(Dispatchers.IO) { TasksDispatchApi.loadTargetOptions(session.baseUrl, session.token, taskType) }
        loadingTargets = false
        when (r) {
            is ApiResult.Ok -> {
                targetOptions = r.data
                if (targetId.isNotBlank() && r.data.none { it.value == targetId }) {
                    targetId = ""
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else onError("加载目标失败：${r.message}")
            }
        }
    }

    val currentTargetLabel = targetOptions.firstOrNull { it.value == targetId }?.label
        ?: if (targetId.isNotBlank()) initial?.targetName?.ifBlank { targetId } ?: targetId else ""

    fun pickTime() {
        val parts = scheduleTime.split(":")
        val h = parts.getOrNull(0)?.toIntOrNull() ?: 14
        val m = parts.getOrNull(1)?.toIntOrNull() ?: 30
        TimePickerDialog(context, { _, hour, minute ->
            scheduleTime = String.format(Locale.US, "%02d:%02d", hour, minute)
        }, h, m, true).show()
    }

    fun pickDateTime() {
        val cal = Calendar.getInstance()
        runCatching {
            val datePart = runAt.substringBefore('T').split("-")
            val timePart = runAt.substringAfter('T', "12:00:00").split(":")
            cal.set(
                datePart[0].toInt(),
                datePart[1].toInt() - 1,
                datePart[2].toInt(),
                timePart[0].toInt(),
                timePart[1].toInt(),
            )
        }
        DatePickerDialog(context, { _, year, month, day ->
            TimePickerDialog(context, { _, hour, minute ->
                runAt = String.format(Locale.US, "%04d-%02d-%02dT%02d:%02d:00", year, month + 1, day, hour, minute)
            }, cal.get(Calendar.HOUR_OF_DAY), cal.get(Calendar.MINUTE), true).show()
        }, cal.get(Calendar.YEAR), cal.get(Calendar.MONTH), cal.get(Calendar.DAY_OF_MONTH)).show()
    }

    AlertDialog(
        onDismissRequest = { if (!saving) onDismiss() },
        containerColor = VmColors.Bg,
        title = { Text(if (isEdit) "编辑定时任务" else "新建定时任务", fontSize = 18.sp, fontWeight = FontWeight.Bold) },
        text = {
            Column(
                Modifier
                    .heightIn(max = 460.dp)
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .imePadding(),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                OutlinedTextField(
                    value = name,
                    onValueChange = { name = it },
                    label = { Text("任务名称") },
                    placeholder = { Text("如：每日 14:30 扫描主仓库") },
                    singleLine = true,
                    colors = vmTextFieldColors(),
                    shape = RoundedCornerShape(12.dp),
                    modifier = Modifier.fillMaxWidth(),
                )

                Text("任务类型", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Sec)
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    listOf("scan" to "仓库扫描", "logistics" to "物流任务", "map_art" to "地图画").forEach { (k, label) ->
                        VmFilterChip(
                            text = label,
                            selected = taskType == k,
                            onClick = {
                                if (taskType != k) {
                                    taskType = k
                                    targetId = ""
                                }
                            },
                        )
                    }
                }

                Text("执行目标", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Sec)
                OutlinedPillButton(
                    text = when {
                        loadingTargets -> "加载目标列表中…"
                        currentTargetLabel.isNotBlank() -> currentTargetLabel
                        else -> "点击选择目标"
                    },
                    onClick = { if (!loadingTargets) showTargetPicker = true },
                    modifier = Modifier.fillMaxWidth(),
                )

                Text("调度方式", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Sec)
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    listOf("daily" to "每天", "weekly" to "每周", "once" to "一次性").forEach { (k, label) ->
                        VmFilterChip(text = label, selected = scheduleKind == k, onClick = { scheduleKind = k })
                    }
                }

                if (scheduleKind == "weekly") {
                    Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        WEEKDAY_LABELS.forEachIndexed { idx, w ->
                            VmFilterChip(text = w, selected = scheduleWeekday == idx, onClick = { scheduleWeekday = idx })
                        }
                    }
                }

                if (scheduleKind == "once") {
                    OutlinedPillButton(
                        text = "执行时间：${runAt.take(16).replace('T', ' ')}（点击修改）",
                        onClick = { pickDateTime() },
                        modifier = Modifier.fillMaxWidth(),
                    )
                } else {
                    OutlinedPillButton(
                        text = "执行时间：$scheduleTime（点击修改）",
                        onClick = { pickTime() },
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                Text("按服务器业务时区（北京时间）触发执行", fontSize = 11.sp, color = VmColors.Muted)

                Text("执行 Bot（可多选，已选 ${selectedBots.size}）", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Sec)
                if (bots.isEmpty()) {
                    Text("暂无可用 MF Bot", fontSize = 12.sp, color = VmColors.Muted)
                } else {
                    Column(
                        Modifier
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .background(VmColors.Elev)
                            .border(1.dp, VmColors.Border, RoundedCornerShape(12.dp))
                            .padding(vertical = 4.dp),
                    ) {
                        bots.forEach { b ->
                            val checked = b.botId in selectedBots
                            Row(
                                Modifier
                                    .fillMaxWidth()
                                    .clickable {
                                        selectedBots = if (checked) selectedBots - b.botId else selectedBots + b.botId
                                    }
                                    .padding(horizontal = 8.dp, vertical = 2.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Checkbox(
                                    checked = checked,
                                    onCheckedChange = {
                                        selectedBots = if (it) selectedBots + b.botId else selectedBots - b.botId
                                    },
                                    colors = CheckboxDefaults.colors(checkedColor = VmColors.Accent),
                                )
                                Text(
                                    "${b.botId}（${b.name.ifBlank { b.botId }}）",
                                    fontSize = 13.sp,
                                    color = VmColors.Ink,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                        }
                    }
                }

                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text("自动上下线 Bot", fontSize = 13.sp, fontWeight = FontWeight.Medium, color = VmColors.Ink)
                        Text("到点自动上线执行，完成且空闲后自动下线", fontSize = 11.sp, color = VmColors.Muted)
                    }
                    Switch(
                        checked = autoManage,
                        onCheckedChange = { autoManage = it },
                        colors = SwitchDefaults.colors(
                            checkedThumbColor = VmColors.White,
                            checkedTrackColor = VmColors.Accent,
                        ),
                    )
                }
            }
        },
        confirmButton = {
            TextButton(
                enabled = !saving,
                onClick = {
                    val trimmedName = name.trim()
                    if (trimmedName.isEmpty()) { onError("请填写任务名称"); return@TextButton }
                    if (targetId.isBlank()) { onError("请选择执行目标"); return@TextButton }
                    if (selectedBots.isEmpty()) { onError("请至少选择一个 Bot"); return@TextButton }
                    saving = true
                    val payload = ScheduledTaskPayload(
                        name = trimmedName,
                        taskType = taskType,
                        targetId = targetId,
                        botIds = selectedBots.toList(),
                        scheduleKind = scheduleKind,
                        runAt = if (scheduleKind == "once") runAt else null,
                        scheduleTime = if (scheduleKind == "once") "" else scheduleTime,
                        scheduleWeekday = scheduleWeekday,
                        autoManage = autoManage,
                        enabled = initial?.enabled,
                    )
                    scope.launch {
                        val r = withContext(Dispatchers.IO) {
                            if (isEdit && initial != null) {
                                TasksDispatchApi.updateScheduled(session.baseUrl, session.token, initial.id, payload)
                            } else {
                                TasksDispatchApi.createScheduled(session.baseUrl, session.token, payload)
                            }
                        }
                        saving = false
                        when (r) {
                            is ApiResult.Ok -> onSaved(if (isEdit) "定时任务已更新" else "定时任务已创建")
                            is ApiResult.Err -> {
                                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                                else onError(r.message)
                            }
                        }
                    }
                },
            ) {
                Text(if (saving) "保存中…" else if (isEdit) "保存" else "创建", color = VmColors.AccentDeep, fontWeight = FontWeight.Bold)
            }
        },
        dismissButton = {
            TextButton(enabled = !saving, onClick = onDismiss) { Text("取消") }
        },
    )

    if (showTargetPicker) {
        AlertDialog(
            onDismissRequest = { showTargetPicker = false },
            containerColor = VmColors.Bg,
            title = { Text("选择${schedTypeLabel(taskType)}目标", fontWeight = FontWeight.Bold) },
            text = {
                if (targetOptions.isEmpty()) {
                    EmptyView("暂无可选目标", hint = "请先在对应模块创建仓库 / 物流模板 / 地图画任务。")
                } else {
                    Column(
                        Modifier
                            .heightIn(max = 360.dp)
                            .fillMaxWidth()
                            .verticalScroll(rememberScrollState()),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        targetOptions.forEach { opt ->
                            val selected = opt.value == targetId
                            Row(
                                Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(12.dp))
                                    .background(if (selected) VmColors.AccentSoft else VmColors.Card)
                                    .border(1.dp, if (selected) VmColors.Accent else VmColors.Border, RoundedCornerShape(12.dp))
                                    .clickable {
                                        targetId = opt.value
                                        showTargetPicker = false
                                    }
                                    .padding(horizontal = 12.dp, vertical = 10.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    opt.label,
                                    fontSize = 13.sp,
                                    color = if (selected) VmColors.AccentDeep else VmColors.Ink,
                                    fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                                    modifier = Modifier.weight(1f),
                                )
                                if (selected) {
                                    Box(Modifier.size(8.dp).clip(CircleShape).background(VmColors.Accent))
                                }
                            }
                        }
                    }
                }
            },
            confirmButton = {
                TextButton(onClick = { showTargetPicker = false }) { Text("关闭") }
            },
        )
    }
}
