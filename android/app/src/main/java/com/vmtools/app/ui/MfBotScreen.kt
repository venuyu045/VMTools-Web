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
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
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
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.BotAccountProfile
import com.vmtools.app.data.BotManageApi
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.MfBotsResponse
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

private enum class BotFilter(val label: String) {
    All("全部"), Online("在线"), Offline("离线"), Error("异常")
}

/** A1：排序方式（与网页 sortedInstances 同口径）。 */
private enum class BotSort(val label: String) {
    Name("按名称"), Running("运行优先")
}

/** 新建实例表单（A4，9 字段）。 */
private data class BotCreateForm(
    val slug: String = "",
    val displayName: String = "",
    val botId: String = "",
    val accountProfileId: String = "",
    val mcUsername: String = "",
    val mcServerHost: String = "",
    val mcServerPort: String = "25565",
    val mcVersion: String = "1.21.1",
    val binaryMode: String = "symlink",
)

private val CREATE_SLUG_REGEX = Regex("^[a-z0-9][a-z0-9_-]{0,63}$")

/**
 * MF Bot 管理 / MCC 管理（v0.3.0 全量移植）：
 * - 列表：GET /api/app/mf-bots 或 /api/app/mcc-instances（v0.2 原有：搜索/筛选/头像/任务/启停）
 * - v0.3.0 新增：顶部「运行中 X / 共 Y 实例」、按名称/运行优先排序、一键停止、强制终止所有
 * - v0.3.0 新增：「＋ 新建实例」9 字段表单、卡片 启动/停止/详情/删除（running 禁用）/自动重连 Switch
 */
@Composable
fun MfBotScreen(
    session: Session,
    subTab: Int,
    onSubTabChange: (Int) -> Unit,
    onOpenTask: (String) -> Unit,
    onUnauthorized: (String) -> Unit,
    onOpenBotStatus: (String) -> Unit = {},
) {
    var state by remember(subTab) { mutableStateOf<UiState<MfBotsResponse>>(UiState.Loading) }
    var reload by remember(subTab) { mutableStateOf(0) }
    var query by remember(subTab) { mutableStateOf("") }
    var filter by remember(subTab) { mutableStateOf(BotFilter.All) }
    var sortMode by remember(subTab) { mutableStateOf(BotSort.Running) }
    var refreshErr by remember(subTab) { mutableStateOf<String?>(null) }
    var detailId by remember(subTab) { mutableStateOf<String?>(null) }

    // 卡片动作统一 busy（一次只允许一个操作在途，防连点）。
    var actionBusyId by remember { mutableStateOf<String?>(null) }
    var feedbackMsg by remember { mutableStateOf<String?>(null) }
    var feedbackErr by remember { mutableStateOf<String?>(null) }

    // 危险操作确认
    var confirmStopAll by remember { mutableStateOf(false) }
    var stopAllBusy by remember { mutableStateOf(false) }
    var confirmKillAll by remember { mutableStateOf(false) }
    var killAllBusy by remember { mutableStateOf(false) }
    var deleteTarget by remember { mutableStateOf<MfBotItem?>(null) }

    // 新建实例表单
    var showCreate by remember { mutableStateOf(false) }
    var createForm by remember { mutableStateOf(BotCreateForm()) }
    var createErr by remember { mutableStateOf<String?>(null) }
    var creating by remember { mutableStateOf(false) }
    var profiles by remember { mutableStateOf<List<BotAccountProfile>>(emptyList()) }
    var profilesLoading by remember { mutableStateOf(false) }
    var profilesErr by remember { mutableStateOf<String?>(null) }

    val scope = rememberCoroutineScope()

    // 详情页：MfBotScreen 内管理 detail state（不区分子 tab）。
    if (detailId != null) {
        BotDetailScreen(
            session = session,
            subTab = subTab,
            instanceId = detailId ?: "",
            onBack = { detailId = null; reload += 1 },
            onOpenTask = onOpenTask,
            onUnauthorized = onUnauthorized,
        )
        return
    }

    LaunchedEffect(subTab, reload) {
        if (state !is UiState.Success) state = UiState.Loading
        val r = withContext(Dispatchers.IO) {
            if (subTab == 0) ApiClient.mfBots(session.baseUrl, session.token)
            else ApiClient.mccInstances(session.baseUrl, session.token)
        }
        when (r) {
            is ApiResult.Ok -> { state = UiState.Success(r.data); refreshErr = null }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (state is UiState.Success) refreshErr = r.message
                else state = UiState.Error(r.message)
            }
        }
    }

    // v0.4.0 A4（QA P1-1）：列表页也接 /api/app/revision 版本号驱动自动刷新（1.5s 轻量检查，变才 reload）
    ContentRevisionEffect(session) { reload += 1 }

    // 每次打开新建弹窗时拉一次账号模板下拉数据。
    LaunchedEffect(showCreate) {
        if (showCreate) {
            profilesLoading = true
            profilesErr = null
            val r = withContext(Dispatchers.IO) { BotManageApi.listAccountProfiles(session.baseUrl, session.token) }
            profilesLoading = false
            when (r) {
                is ApiResult.Ok -> profiles = r.data
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else profilesErr = r.message
                }
            }
        }
    }

    // ── 卡片动作：启动 / 停止 ──
    val doAction: (MfBotItem, String) -> Unit = { item, act ->
        if (actionBusyId == null) {
            actionBusyId = item.instanceId
            feedbackMsg = null
            feedbackErr = null
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.mfBotAction(session.baseUrl, session.token, item.instanceId, act)
                }
                actionBusyId = null
                when (r) {
                    is ApiResult.Ok -> {
                        feedbackMsg = "${item.displayName.ifBlank { item.slug }}：${
                            r.data.message.ifBlank { if (act == "start") "已发送启动指令" else "已发送停止指令" }
                        }"
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else feedbackErr = r.message
                    }
                }
            }
        }
    }

    // ── 卡片：自动重连 Switch ──
    val doToggleAuto: (MfBotItem, Boolean) -> Unit = { item, enabled ->
        if (actionBusyId == null) {
            actionBusyId = item.instanceId
            feedbackMsg = null
            feedbackErr = null
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.updateInstanceAutoReconnect(session.baseUrl, session.token, item.instanceId, enabled)
                }
                actionBusyId = null
                when (r) {
                    is ApiResult.Ok -> {
                        feedbackMsg = "「${item.displayName.ifBlank { item.slug }}」自动重连已${if (enabled) "开启" else "关闭"}"
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else feedbackErr = r.message
                    }
                }
            }
        }
    }

    // ── 卡片：删除（二次确认后调 DELETE）──
    val doDelete: (MfBotItem) -> Unit = { item ->
        if (actionBusyId == null) {
            actionBusyId = item.instanceId
            feedbackMsg = null
            feedbackErr = null
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.deleteInstance(session.baseUrl, session.token, item.instanceId)
                }
                actionBusyId = null
                when (r) {
                    is ApiResult.Ok -> {
                        feedbackMsg = "已删除实例 ${item.slug}"
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else feedbackErr = r.message
                    }
                }
            }
        }
    }

    // ── A2：一键停止（确认 → 对全部 running 逐个 stopInstanceForced）──
    val doStopAll: () -> Unit = {
        if (!stopAllBusy) {
            val running = (state as? UiState.Success)?.data?.items
                ?.filter { it.status.equals("running", ignoreCase = true) }.orEmpty()
            if (running.isNotEmpty()) {
                stopAllBusy = true
                feedbackMsg = null
                feedbackErr = null
                scope.launch {
                    var ok = 0
                    var firstErr: String? = null
                    // QA P2-3：并行停止（同网页 Promise.all），避免 N 个实例最坏 N×10s 串行。
                    val results = running.map { item ->
                        async(Dispatchers.IO) {
                            item.instanceId to BotManageApi.stopInstanceForced(session.baseUrl, session.token, item.instanceId)
                        }
                    }.awaitAll()
                    for ((_, r) in results) {
                        when (r) {
                            is ApiResult.Ok -> ok += 1
                            is ApiResult.Err -> {
                                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                                else if (firstErr == null) firstErr = r.message
                            }
                        }
                    }
                    stopAllBusy = false
                    feedbackMsg = "已停止 $ok 个实例" + if (firstErr != null) "（部分失败：$firstErr）" else ""
                    reload += 1
                }
            }
        }
    }

    // ── A3：强制终止所有（确认 → POST /api/mcc/instances/kill-all → killed 数）──
    val doKillAll: () -> Unit = {
        if (!killAllBusy) {
            killAllBusy = true
            feedbackMsg = null
            feedbackErr = null
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    BotManageApi.killAllInstances(session.baseUrl, session.token)
                }
                killAllBusy = false
                when (r) {
                    is ApiResult.Ok -> {
                        feedbackMsg = "已强制终止 ${r.data.killed} 个进程"
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else feedbackErr = r.message
                    }
                }
            }
        }
    }

    // ── A4：提交新建实例（slug 校验、防连点、body 带 bot_engine）──
    val submitCreate: () -> Unit = {
        if (!creating) {
            val slug = createForm.slug.trim().lowercase()
            val port = createForm.mcServerPort.trim().toIntOrNull()
            val err = when {
                slug.isEmpty() -> "请输入 slug（目录名）"
                !CREATE_SLUG_REGEX.matches(slug) -> "slug 只能包含小写字母、数字、_、-，以字母或数字开头（≤64 字符）"
                port == null || port !in 1..65535 -> "服务器端口需为 1–65535 的数字"
                else -> null
            }
            if (err != null) {
                createErr = err
            } else {
                creating = true
                createErr = null
                scope.launch {
                    val body = JSONObject()
                        .put("slug", slug)
                        .put("display_name", createForm.displayName.trim())
                        .put("mc_username", createForm.mcUsername.trim())
                        .put("mc_server_host", createForm.mcServerHost.trim())
                        .put("mc_server_port", port ?: 25565)
                        .put("mc_version", createForm.mcVersion.trim().ifBlank { "1.21.1" })
                        .put("binary_mode", createForm.binaryMode)
                        .put("bot_engine", if (subTab == 0) "mineflayer" else "mcc")
                    if (createForm.botId.isNotBlank()) body.put("bot_id", createForm.botId.trim())
                    if (createForm.accountProfileId.isNotBlank()) body.put("account_profile_id", createForm.accountProfileId)
                    val r = withContext(Dispatchers.IO) {
                        BotManageApi.createInstance(session.baseUrl, session.token, body)
                    }
                    creating = false
                    when (r) {
                        is ApiResult.Ok -> {
                            showCreate = false
                            createForm = BotCreateForm()
                            feedbackMsg = "实例已创建：$slug"
                            reload += 1
                        }
                        is ApiResult.Err -> {
                            if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                            else createErr = r.message
                        }
                    }
                }
            }
        }
    }

    // 顶部提示（成功 / 失败）
    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp).padding(top = 10.dp, bottom = 28.dp),
    ) {
        PageHeader(
            title = if (subTab == 0) "MF Bot 管理" else "MCC 管理",
            subtitle = if (subTab == 0) "Mineflayer 实例 · 管理权限" else "MCC 实例 · 管理权限",
            trailing = { RoundIconButton(R.drawable.ic_refresh, "刷新", onClick = { reload += 1 }) },
        )

        Row(
            Modifier.fillMaxWidth().padding(top = 10.dp, bottom = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            SubTabPill("MF 管理", subTab == 0) { onSubTabChange(0) }
            SubTabPill("MCC 管理", subTab == 1) { onSubTabChange(1) }
            Spacer(Modifier.weight(1f))
            // v0.4.0 B5：进入 BotStatusScreen（按当前 subTab 选引擎：0=MF / 1=MCC）。
            PillButton(
                text = if (subTab == 0) "MF 状态" else "MCC 状态",
                onClick = { onOpenBotStatus(if (subTab == 0) "mineflayer" else "mcc") },
                modifier = Modifier.heightIn(min = 44.dp),
                bg = VmColors.Accent, fg = VmColors.White,
                fontSize = 12,
            )
        }

        val qMsg = feedbackMsg
        if (!qMsg.isNullOrBlank()) {
            Box(Modifier.fillMaxWidth().padding(top = 4.dp).clip(RoundedCornerShape(12.dp))
                .background(VmColors.SuccessBg).padding(10.dp)) {
                Text(qMsg, fontSize = 12.sp, color = VmColors.Success)
            }
        }
        if (!feedbackErr.isNullOrBlank()) {
            Box(Modifier.fillMaxWidth().padding(top = 4.dp).clip(RoundedCornerShape(12.dp))
                .background(VmColors.DangerBg).padding(10.dp)) {
                Text("操作失败：$feedbackErr", fontSize = 12.sp, color = VmColors.Danger)
            }
        }
        if (!refreshErr.isNullOrBlank()) {
            Box(Modifier.fillMaxWidth().padding(top = 4.dp).clip(RoundedCornerShape(12.dp))
                .background(VmColors.WarningBg).padding(10.dp)) {
                Text("刷新失败：$refreshErr（已显示旧数据）", fontSize = 12.sp, color = VmColors.Warning)
            }
        }

        when (val s = state) {
            is UiState.Loading -> LoadingView()
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
            is UiState.Success -> MfBotSuccess(
                data = s.data,
                query = query,
                onQuery = { query = it },
                filter = filter,
                onFilter = { filter = it },
                sortMode = sortMode,
                onSortMode = { sortMode = it },
                onOpenTask = onOpenTask,
                onOpenDetail = { detailId = it.instanceId },
                onAction = doAction,
                onToggleAuto = doToggleAuto,
                onRequestDelete = { deleteTarget = it },
                onStopAll = { confirmStopAll = true },
                onKillAll = { confirmKillAll = true },
                onShowCreate = { createErr = null; showCreate = true },
                actionBusyId = actionBusyId,
                stopAllBusy = stopAllBusy,
                killAllBusy = killAllBusy,
                session = session,
                subTab = subTab,
            )
        }
    }

    // ── A2 确认：显示数量 ──
    if (confirmStopAll) {
        val count = (state as? UiState.Success)?.data?.items
            ?.count { it.status.equals("running", ignoreCase = true) } ?: 0
        AlertDialog(
            onDismissRequest = { confirmStopAll = false },
            title = { Text("一键停止") },
            text = { Text("确认停止所有 $count 个运行中的实例？") },
            confirmButton = {
                TextButton(onClick = { confirmStopAll = false; doStopAll() }) {
                    Text("确认停止", color = VmColors.Warning)
                }
            },
            dismissButton = { TextButton(onClick = { confirmStopAll = false }) { Text("取消") } },
        )
    }

    // ── A3 二级确认（红色）──
    if (confirmKillAll) {
        AlertDialog(
            onDismissRequest = { confirmKillAll = false },
            title = { Text("强制终止所有进程") },
            text = { Text("将立即强制终止服务器上所有 Bot 进程！\n\n包括：正在运行的实例 + 后端重启后残留的孤儿进程。") },
            confirmButton = {
                TextButton(onClick = { confirmKillAll = false; doKillAll() }) {
                    Text("确认终止", color = VmColors.Danger)
                }
            },
            dismissButton = { TextButton(onClick = { confirmKillAll = false }) { Text("取消") } },
        )
    }

    // ── A5 删除二次确认 ──
    val dTarget = deleteTarget
    if (dTarget != null) {
        AlertDialog(
            onDismissRequest = { deleteTarget = null },
            title = { Text("删除确认") },
            text = { Text("确认删除实例 ${dTarget.slug}？当前只软删除，不会删除目录文件。") },
            confirmButton = {
                TextButton(onClick = { deleteTarget = null; doDelete(dTarget) }) {
                    Text("确认删除", color = VmColors.Danger)
                }
            },
            dismissButton = { TextButton(onClick = { deleteTarget = null }) { Text("取消") } },
        )
    }

    // ── A4 新建实例表单弹窗 ──
    if (showCreate) {
        CreateInstanceDialog(
            subTab = subTab,
            form = createForm,
            onForm = { createForm = it },
            profiles = profiles,
            profilesLoading = profilesLoading,
            profilesErr = profilesErr,
            creating = creating,
            error = createErr,
            onDismiss = { if (!creating) showCreate = false },
            onSubmit = submitCreate,
        )
    }
}

@Composable
private fun SubTabPill(text: String, selected: Boolean, onClick: () -> Unit) {
    val shape = RoundedCornerShape(99.dp)
    Text(
        text,
        fontSize = 13.sp,
        color = if (selected) VmColors.White else VmColors.Muted,
        fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
        modifier = Modifier
            .clip(shape)
            .background(if (selected) VmColors.Ink else VmColors.Elev)
            .border(1.dp, if (selected) VmColors.Ink else VmColors.Border, shape)
            .clickable(onClick = onClick)
            .padding(horizontal = 18.dp, vertical = 8.dp),
    )
}

@Composable
private fun MfBotSuccess(
    data: MfBotsResponse,
    query: String,
    onQuery: (String) -> Unit,
    filter: BotFilter,
    onFilter: (BotFilter) -> Unit,
    sortMode: BotSort,
    onSortMode: (BotSort) -> Unit,
    onOpenTask: (String) -> Unit,
    onOpenDetail: (MfBotItem) -> Unit,
    onAction: (MfBotItem, String) -> Unit,
    onToggleAuto: (MfBotItem, Boolean) -> Unit,
    onRequestDelete: (MfBotItem) -> Unit,
    onStopAll: () -> Unit,
    onKillAll: () -> Unit,
    onShowCreate: () -> Unit,
    actionBusyId: String?,
    stopAllBusy: Boolean,
    killAllBusy: Boolean,
    session: Session,
    subTab: Int,
) {
    val runningCount = data.items.count { it.status.equals("running", ignoreCase = true) }

    // A6：顶部统计「运行中 X / 共 Y 实例」（按引擎 = 当前 subTab 的列表）。
    Text(
        "运行中 $runningCount / 共 ${data.items.size} 实例",
        fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink,
        modifier = Modifier.padding(top = 8.dp),
    )
    Spacer(Modifier.height(2.dp))

    // A1：排序切换（按名称 / 运行优先）
    Row(
        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text("排序", fontSize = 12.sp, color = VmColors.Muted)
        BotSort.values().forEach { s ->
            FilterChip(s.label, selected = sortMode == s) { onSortMode(s) }
        }
    }

    // A2 / A3 / A4：顶部操作按钮
    Row(
        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 6.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        PillButton(
            text = if (stopAllBusy) "停止中…" else "一键停止",
            onClick = onStopAll,
            enabled = runningCount > 0 && !stopAllBusy,
            bg = VmColors.Warning, fg = VmColors.White, fontSize = 12,
        )
        PillButton(
            text = if (killAllBusy) "终止中…" else "强制终止所有",
            onClick = onKillAll,
            enabled = !killAllBusy,
            bg = VmColors.Danger, fg = VmColors.White, fontSize = 12,
        )
        PillButton(
            text = "＋ 新建实例",
            onClick = onShowCreate,
            bg = VmColors.Accent, fg = VmColors.White, fontSize = 12,
        )
    }

    Spacer(Modifier.height(10.dp))
    OutlinedTextField(
        value = query,
        onValueChange = onQuery,
        placeholder = { Text("搜索 Bot / 服务器 / 任务…", fontSize = 13.sp, color = VmColors.Muted) },
        leadingIcon = {
            Icon(
                painter = painterResource(R.drawable.ic_search),
                contentDescription = null,
                tint = VmColors.Muted,
                modifier = Modifier.size(18.dp),
            )
        },
        singleLine = true,
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(18.dp),
    )

    Row(
        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        BotFilter.values().forEach { f ->
            val count = when (f) {
                BotFilter.All -> data.summary.total
                BotFilter.Online -> data.summary.online
                BotFilter.Offline -> data.summary.offline
                BotFilter.Error -> data.summary.error
            }
            FilterChip("${f.label} $count", selected = filter == f) { onFilter(f) }
        }
    }
    Text(
        "${data.summary.online} 在线 · ${data.summary.offline} 离线 · ${data.summary.error} 异常 · 共 ${data.summary.total} 个",
        fontSize = 12.sp, color = VmColors.Muted,
        modifier = Modifier.padding(start = 4.dp, top = 6.dp, bottom = 10.dp),
    )

    val q = query.trim().lowercase()
    val filtered = data.items.filter { item ->
        val okFilter = when (filter) {
            BotFilter.All -> true
            BotFilter.Online -> item.online
            BotFilter.Offline -> !item.online && !item.looksError()
            BotFilter.Error -> item.looksError()
        }
        val hay = listOf(
            item.displayName, item.slug, item.mcUsername, item.server, item.mcVersion,
            item.task?.name ?: "",
        ).joinToString(" ").lowercase()
        val okQuery = q.isEmpty() || hay.contains(q)
        okFilter && okQuery
    }
    val sorted = sortBots(filtered, sortMode)

    when {
        data.items.isEmpty() -> EmptyView("暂无 Bot 实例")
        sorted.isEmpty() -> EmptyView("没有匹配的 Bot")
        else -> sorted.forEach { item ->
            BotCard(
                item = item,
                session = session,
                subTab = subTab,
                onOpenDetail = { onOpenDetail(item) },
                onStart = { onAction(item, "start") },
                onStop = { onAction(item, "stop") },
                onToggleAuto = { v -> onToggleAuto(item, v) },
                onRequestDelete = { onRequestDelete(item) },
                busy = actionBusyId == item.instanceId,
                onOpenTask = onOpenTask,
            )
        }
    }
}

/** A1：运行优先 = running 在前、其余按名称（同网页 sortedInstances）。 */
private fun sortBots(items: List<MfBotItem>, mode: BotSort): List<MfBotItem> {
    val byName = compareBy<MfBotItem> { it.displayName.ifBlank { it.slug }.lowercase() }
    return when (mode) {
        BotSort.Name -> items.sortedWith(byName)
        BotSort.Running -> items.sortedWith(
            compareBy<MfBotItem> { if (it.status.equals("running", ignoreCase = true)) 0 else 1 }.then(byName)
        )
    }
}

@Composable
private fun FilterChip(text: String, selected: Boolean, onClick: () -> Unit) {
    val shape = RoundedCornerShape(99.dp)
    Text(
        text,
        fontSize = 12.sp,
        color = if (selected) VmColors.Accent else VmColors.Muted,
        fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
        modifier = Modifier
            .clip(shape)
            .background(if (selected) VmColors.AccentSoft else VmColors.Elev)
            .border(1.dp, if (selected) VmColors.Accent.copy(alpha = 0.45f) else VmColors.Border, shape)
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 6.dp),
    )
}

/**
 * A5：卡片 = 头像/显示名/slug/状态/连接状态/服务器/HP/Food/POS/任务
 * + 启动/停止/详情/删除（running 禁用）/自动重连 Switch。
 */
@Composable
private fun BotCard(
    item: MfBotItem,
    session: Session,
    subTab: Int,
    onOpenDetail: () -> Unit,
    onStart: () -> Unit,
    onStop: () -> Unit,
    onToggleAuto: (Boolean) -> Unit,
    onRequestDelete: () -> Unit,
    busy: Boolean,
    onOpenTask: (String) -> Unit,
) {
    val isError = item.looksError()
    val isRunning = item.status.equals("running", ignoreCase = true)
    val (statusText, statusFg, statusBg) = when {
        item.online -> Triple("在线", VmColors.Success, VmColors.SuccessBg)
        isError -> Triple("异常", VmColors.Danger, VmColors.DangerBg)
        else -> Triple("离线", VmColors.Muted, VmColors.Elev)
    }
    val avatarBg = when {
        item.online -> Color(0xFF8C5A43)
        isError -> Color(0xFFB08D57)
        else -> Color(0xFF9A958A)
    }
    val serverText = if (item.mcServerHost.isNotBlank()) "${item.mcServerHost}:${item.mcServerPort}" else item.server
    val meta = listOfNotNull(
        serverText.takeIf { it.isNotBlank() },
        item.mcVersion.takeIf { it.isNotBlank() },
        item.latencyMs?.let { "${it} ms" },
    ).joinToString(" · ").ifBlank { item.botEngine }

    Box(Modifier.fillMaxWidth().padding(bottom = 10.dp).clip(RoundedCornerShape(24.dp)).clickable(onClick = onOpenDetail)) {
        VmCard(padding = 14.dp) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                BotAvatar(
                    session = session,
                    subTab = subTab,
                    instanceId = item.instanceId,
                    name = item.displayName.ifBlank { item.slug },
                    size = 46.dp,
                    corner = 16.dp,
                    bgColor = avatarBg,
                )
                Column(Modifier.weight(1f).padding(start = 10.dp)) {
                    Text(item.displayName.ifBlank { item.slug }, fontSize = 18.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                    Text("连接状态：${if (item.online) "已连接" else "未连接"} · $meta", fontSize = 11.sp, color = VmColors.Muted)
                }
                StatusChip(statusText, statusFg, statusBg)
            }

            Spacer(Modifier.height(8.dp))
            Text(
                item.task?.let { "当前任务：${it.name} · ${formatPercent(it.progress)}" } ?: "当前任务：无",
                fontSize = 12.sp, color = VmColors.Sec,
            )

            val chips = buildList {
                item.inventoryUsed?.let { add("背包 $it/${item.inventoryTotal ?: 36}") }
                item.health?.let { add("生命 ${formatDecimal(it)}/20") }
                item.food?.let { add("饱食 ${formatDecimal(it)}/20") }
                item.position?.let { add("位置 ${formatCoord(it.x)}, ${formatCoord(it.y)}, ${formatCoord(it.z)}") }
                if (item.action.isNotBlank()) add("动作 ${item.action}")
            }
            if (chips.isNotEmpty()) {
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 8.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    chips.forEach { SmallTag(it) }
                }
            }

            if (item.task != null) {
                Spacer(Modifier.height(6.dp))
                Text(
                    "查看任务 →",
                    fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Accent,
                    modifier = Modifier.clickable { onOpenTask(item.task.taskId) }.padding(4.dp),
                )
            }

            // A5：卡片 4 动作 + 自动重连 Switch。
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                PillButton("启动", onClick = onStart, modifier = Modifier.weight(1f),
                    enabled = !busy && !isRunning, fontSize = 12)
                PillButton("停止", onClick = onStop, modifier = Modifier.weight(1f),
                    bg = VmColors.Warning, fg = VmColors.White, enabled = !busy && isRunning, fontSize = 12)
                PillButton("详情", onClick = onOpenDetail, modifier = Modifier.weight(1f), fontSize = 12)
                PillButton("删除", onClick = onRequestDelete, modifier = Modifier.weight(1f),
                    bg = VmColors.Danger, fg = VmColors.White, enabled = !busy && !isRunning, fontSize = 12)
            }
            Spacer(Modifier.height(4.dp))
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text("自动重连", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink,
                    modifier = Modifier.weight(1f))
                Text(if (item.autoReconnect) "已开启" else "已关闭", fontSize = 11.sp, color = VmColors.Muted)
                Spacer(Modifier.width(4.dp))
                Switch(
                    checked = item.autoReconnect,
                    onCheckedChange = onToggleAuto,
                    enabled = !busy,
                )
            }
        }
    }
}

/** A4：新建实例 9 字段表单弹窗（AlertDialog 内可滚动）。 */
@Composable
private fun CreateInstanceDialog(
    subTab: Int,
    form: BotCreateForm,
    onForm: (BotCreateForm) -> Unit,
    profiles: List<BotAccountProfile>,
    profilesLoading: Boolean,
    profilesErr: String?,
    creating: Boolean,
    error: String?,
    onDismiss: () -> Unit,
    onSubmit: () -> Unit,
) {
    var profileMenu by remember { mutableStateOf(false) }
    val selectedProfile = profiles.firstOrNull { it.profileId == form.accountProfileId }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(if (subTab == 0) "新建 MF 实例" else "新建 MCC 实例") },
        text = {
            Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
                if (!error.isNullOrBlank()) {
                    Text("创建失败：$error", fontSize = 12.sp, color = VmColors.Danger,
                        modifier = Modifier.padding(bottom = 6.dp))
                }
                OutlinedTextField(
                    value = form.slug,
                    onValueChange = { onForm(form.copy(slug = it)) },
                    label = { Text("目录名 slug（必填）", fontSize = 12.sp) },
                    placeholder = { Text("bot-alice", fontSize = 12.sp) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
                    shape = RoundedCornerShape(12.dp),
                )
                OutlinedTextField(
                    value = form.displayName,
                    onValueChange = { onForm(form.copy(displayName = it)) },
                    label = { Text("显示名", fontSize = 12.sp) },
                    placeholder = { Text("Alice Bot", fontSize = 12.sp) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
                    shape = RoundedCornerShape(12.dp),
                )
                OutlinedTextField(
                    value = form.botId,
                    onValueChange = { onForm(form.copy(botId = it)) },
                    label = { Text("Bot ID", fontSize = 12.sp) },
                    placeholder = { Text("可选：关联已有 Bot，留空自动生成", fontSize = 12.sp) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
                    shape = RoundedCornerShape(12.dp),
                )

                // 账号模板下拉
                Box(Modifier.fillMaxWidth().padding(bottom = 6.dp)) {
                    val pshape = RoundedCornerShape(12.dp)
                    Box(
                        Modifier.fillMaxWidth().clip(pshape).background(VmColors.Elev)
                            .border(1.dp, VmColors.Border, pshape)
                            .clickable { profileMenu = true }.padding(horizontal = 12.dp, vertical = 12.dp),
                    ) {
                        Text(
                            selectedProfile?.let { "${it.name} · ${it.username}" } ?: "账号模板：不使用",
                            fontSize = 13.sp, color = if (selectedProfile == null) VmColors.Muted else VmColors.Ink,
                        )
                    }
                    DropdownMenu(expanded = profileMenu, onDismissRequest = { profileMenu = false }) {
                        DropdownMenuItem(
                            text = { Text("不使用账号模板") },
                            onClick = { profileMenu = false; onForm(form.copy(accountProfileId = "")) },
                        )
                        profiles.forEach { p ->
                            DropdownMenuItem(
                                text = { Text("${p.name} · ${p.username}") },
                                onClick = { profileMenu = false; onForm(form.copy(accountProfileId = p.profileId)) },
                            )
                        }
                    }
                }
                if (profilesLoading) Text("账号模板加载中…", fontSize = 11.sp, color = VmColors.Muted)
                if (!profilesErr.isNullOrBlank()) Text("账号模板加载失败：$profilesErr", fontSize = 11.sp, color = VmColors.Danger)

                OutlinedTextField(
                    value = form.mcUsername,
                    onValueChange = { onForm(form.copy(mcUsername = it)) },
                    label = { Text("MC 用户名", fontSize = 12.sp) },
                    placeholder = { Text("离线名/账号名", fontSize = 12.sp) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
                    shape = RoundedCornerShape(12.dp),
                )
                OutlinedTextField(
                    value = form.mcServerHost,
                    onValueChange = { onForm(form.copy(mcServerHost = it)) },
                    label = { Text("服务器地址", fontSize = 12.sp) },
                    placeholder = { Text("play.example.com", fontSize = 12.sp) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
                    shape = RoundedCornerShape(12.dp),
                )
                OutlinedTextField(
                    value = form.mcServerPort,
                    onValueChange = { onForm(form.copy(mcServerPort = it)) },
                    label = { Text("服务器端口", fontSize = 12.sp) },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
                    shape = RoundedCornerShape(12.dp),
                )
                OutlinedTextField(
                    value = form.mcVersion,
                    onValueChange = { onForm(form.copy(mcVersion = it)) },
                    label = { Text("游戏版本", fontSize = 12.sp) },
                    placeholder = { Text("1.21.1", fontSize = 12.sp) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
                    shape = RoundedCornerShape(12.dp),
                )

                Text("程序模式", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(bottom = 4.dp))
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    listOf("symlink" to "符号链接（推荐）", "copy" to "复制程序", "external" to "外部路径").forEach { (value, label) ->
                        FilterChip(label, selected = form.binaryMode == value) { onForm(form.copy(binaryMode = value)) }
                    }
                }
                if (profiles.isNotEmpty() && selectedProfile == null && form.accountProfileId.isNotBlank()) {
                    Text("所选账号模板不存在", fontSize = 11.sp, color = VmColors.Danger)
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onSubmit, enabled = !creating) {
                Text(if (creating) "创建中…" else "创建")
            }
        },
        dismissButton = { TextButton(onClick = onDismiss, enabled = !creating) { Text("取消") } },
    )
}

private fun MfBotItem.looksError(): Boolean {
    if (online) return false
    val s = status.lowercase()
    return s.contains("error") || s.contains("fail") || s.contains("crash")
}
