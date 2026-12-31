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
import androidx.compose.foundation.text.KeyboardOptions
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
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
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

private enum class BotSort(val label: String) {
    Running("运行优先"), Name("按名称")
}

/** 新建实例表单（9 字段）。 */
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
 * MF Bot / MCC 实例管理列表页（重构版）：
 * - 顶部收口：新建(+) / 更多菜单(一键停止、强制终止所有、排序) / 刷新 全部收进 Header，首屏直见 Bot 卡片；
 * - 卡片瘦身：同一时间只展示有效主动作（启动/停止）+ 高频「终端」直达 + 「详情」+「⋯」低频菜单（重启/自动重连/删除）；
 * - 悬浮 Toast 统一呈现操作结果，避免操作完滑到底部看不到提示。
 */
@Composable
fun MfBotScreen(
    session: Session,
    subTab: Int,
    onSubTabChange: (Int) -> Unit,
    detailId: String?,
    detailInitialTab: Int,
    onOpenDetail: (String, Int) -> Unit,
    onCloseDetail: () -> Unit,
    pendingBotLookup: Pair<String, Int>? = null,
    onConsumeBotLookup: () -> Unit = {},
    onOpenTask: (String) -> Unit,
    onOpenBotStatus: (String) -> Unit = {},
    onOpenHub: () -> Unit = {},
    onUnauthorized: (String) -> Unit,
) {
    var state by remember(subTab) { mutableStateOf<UiState<MfBotsResponse>>(UiState.Loading) }
    var reload by remember(subTab) { mutableStateOf(0) }
    var query by remember(subTab) { mutableStateOf("") }
    var filter by remember(subTab) { mutableStateOf(BotFilter.All) }
    var sortMode by remember(subTab) { mutableStateOf(BotSort.Running) }
    var refreshErr by remember(subTab) { mutableStateOf<String?>(null) }

    var actionBusyId by remember { mutableStateOf<String?>(null) }
    var toastMsg by remember { mutableStateOf<String?>(null) }
    var toastTone by remember { mutableStateOf(NoticeTone.Success) }

    var showHeaderMenu by remember { mutableStateOf(false) }
    var confirmStopAll by remember { mutableStateOf(false) }
    var stopAllBusy by remember { mutableStateOf(false) }
    var confirmKillAll by remember { mutableStateOf(false) }
    var killAllBusy by remember { mutableStateOf(false) }
    var restartTarget by remember { mutableStateOf<MfBotItem?>(null) }
    var deleteTarget by remember { mutableStateOf<MfBotItem?>(null) }
    // 从「运行中」(subTab==3) 点进详情时记录真实引擎对应的子 Tab（0=MF, 1=MCC, 2=Rust）
    var detailEngineSubTab by remember(subTab) { mutableStateOf<Int?>(null) }

    var showCreate by remember(subTab) { mutableStateOf(false) }
    var createForm by remember(subTab) { mutableStateOf(BotCreateForm()) }
    var createErr by remember(subTab) { mutableStateOf<String?>(null) }
    var creating by remember(subTab) { mutableStateOf(false) }
    var lookupTabsTried by remember(pendingBotLookup) { mutableStateOf<Set<Int>>(emptySet()) }
    var profiles by remember { mutableStateOf<List<BotAccountProfile>>(emptyList()) }
    var profilesLoading by remember { mutableStateOf(false) }
    var profilesErr by remember { mutableStateOf<String?>(null) }

    val scope = rememberCoroutineScope()

    fun showToast(msg: String, tone: NoticeTone = NoticeTone.Success) {
        toastMsg = msg
        toastTone = tone
    }

    // 详情页：通过上层 MainScreen 接管返回键和隐藏底部导航栏。
    if (!detailId.isNullOrBlank()) {
        val effectiveSubTab = if (subTab == 3) (detailEngineSubTab ?: 0) else subTab
        BotDetailScreen(
            session = session,
            subTab = effectiveSubTab,
            instanceId = detailId,
            initialTab = detailInitialTab,
            onBack = {
                detailEngineSubTab = null
                onCloseDetail()
                reload += 1
            },
            onOpenTask = onOpenTask,
            onUnauthorized = onUnauthorized,
        )
        return
    }

    LaunchedEffect(subTab, reload) {
        if (state !is UiState.Success) state = UiState.Loading
        val r = withContext(Dispatchers.IO) {
            when (subTab) {
                0 -> ApiClient.mfBots(session.baseUrl, session.token)
                1 -> ApiClient.mccInstances(session.baseUrl, session.token)
                2 -> ApiClient.rustBots(session.baseUrl, session.token)
                else -> ApiClient.runningBots(session.baseUrl, session.token)
            }
        }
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

    // 按当前子 tab 的引擎分片监听；「运行中」与「Rust」监听 home 聚合分片实现实时刷新
    ContentRevisionEffect(
        session,
        part = when (subTab) {
            0 -> "mf_bots"
            1 -> "mcc_instances"
            else -> "home"
        },
        onUnauthorized = onUnauthorized,
    ) { reload += 1 }

    // 列表加载成功后自动匹配来自主页/地图画的 Bot 跳转请求；当前引擎未命中时自动切另一引擎再找一次
    fun engineTabOf(engine: String): Int = when (engine.trim().lowercase()) {
        "mineflayer", "mf" -> 0
        "rust_afk", "rust" -> 2
        else -> 1
    }
    LaunchedEffect(state, pendingBotLookup, subTab) {
        val lookup = pendingBotLookup ?: return@LaunchedEffect
        val loaded = (state as? UiState.Success)?.data?.items ?: return@LaunchedEffect
        val key = lookup.first.trim().lowercase()
        val target = loaded.firstOrNull {
            it.instanceId.equals(key, true) ||
                it.botId.equals(key, true) ||
                it.slug.equals(key, true) ||
                it.displayName.equals(key, true) ||
                it.mcUsername.equals(key, true)
        }
        if (target != null) {
            // 记下目标真实引擎页签，供运行中页签(subTab=3)进入详情时选择正确接口
            detailEngineSubTab = engineTabOf(target.botEngine)
            lookupTabsTried = emptySet()
            onConsumeBotLookup()
            onOpenDetail(target.instanceId, lookup.second)
        } else {
            val triedNow = if (subTab in 0..2) lookupTabsTried + subTab else lookupTabsTried
            lookupTabsTried = triedNow
            // 依次尝试 MF(0) / MCC(1) / Rust(2) 三个引擎页签，避免旧逻辑只轮询 MF/MCC 漏掉 Rust
            val nextTab = listOf(0, 1, 2).firstOrNull { it !in triedNow && it != subTab }
                ?: listOf(0, 1, 2).firstOrNull { it !in triedNow }
            if (nextTab != null) {
                lookupTabsTried = triedNow + nextTab
                onSubTabChange(nextTab)
            } else {
                lookupTabsTried = emptySet()
                onConsumeBotLookup()
                query = lookup.first
                showToast("在 MF / MCC / Rust 中均未找到匹配实例「${lookup.first}」", NoticeTone.Warning)
            }
        }
    }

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

    val doAction: (MfBotItem, String) -> Unit = { item, act ->
        if (actionBusyId == null) {
            actionBusyId = item.instanceId
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.mfBotAction(session.baseUrl, session.token, item.instanceId, act)
                }
                actionBusyId = null
                when (r) {
                    is ApiResult.Ok -> {
                        val def = when (act) {
                            "start" -> "已发送启动指令"
                            "stop" -> "已发送停止指令"
                            "restart" -> "已发送重启指令"
                            else -> "操作成功"
                        }
                        showToast("${item.displayName.ifBlank { item.slug }}：${r.data.message.ifBlank { def }}")
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else showToast("操作失败：${r.message}", NoticeTone.Danger)
                    }
                }
            }
        } else {
            showToast("请等待当前操作完成", NoticeTone.Warning)
        }
    }

    val doToggleAuto: (MfBotItem, Boolean) -> Unit = { item, enabled ->
        if (actionBusyId == null) {
            actionBusyId = item.instanceId
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.updateInstanceAutoReconnect(session.baseUrl, session.token, item.instanceId, enabled)
                }
                actionBusyId = null
                when (r) {
                    is ApiResult.Ok -> {
                        showToast("「${item.displayName.ifBlank { item.slug }}」自动重连已${if (enabled) "开启" else "关闭"}")
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else showToast("设置失败：${r.message}", NoticeTone.Danger)
                    }
                }
            }
        }
    }

    val doDelete: (MfBotItem) -> Unit = { item ->
        if (actionBusyId == null) {
            actionBusyId = item.instanceId
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.deleteInstance(session.baseUrl, session.token, item.instanceId)
                }
                actionBusyId = null
                when (r) {
                    is ApiResult.Ok -> {
                        showToast("已删除实例 ${item.slug}")
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else showToast("删除失败：${r.message}", NoticeTone.Danger)
                    }
                }
            }
        }
    }

    val doStopAll: () -> Unit = {
        if (!stopAllBusy) {
            val running = (state as? UiState.Success)?.data?.items
                ?.filter { it.status.equals("running", ignoreCase = true) }.orEmpty()
            if (running.isNotEmpty()) {
                stopAllBusy = true
                scope.launch {
                    var ok = 0
                    var firstErr: String? = null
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
                    if (firstErr != null) {
                        showToast("已停止 $ok 个实例（部分失败：$firstErr）", NoticeTone.Warning)
                    } else {
                        showToast("已停止 $ok 个运行中实例")
                    }
                    reload += 1
                }
            }
        }
    }

    val doKillAll: () -> Unit = {
        if (!killAllBusy) {
            killAllBusy = true
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    BotManageApi.killAllInstances(session.baseUrl, session.token)
                }
                killAllBusy = false
                when (r) {
                    is ApiResult.Ok -> {
                        showToast("已强制终止 ${r.data.killed} 个进程")
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else showToast("终止失败：${r.message}", NoticeTone.Danger)
                    }
                }
            }
        }
    }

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
                        .put("mc_version", createForm.mcVersion.trim().ifBlank { if (subTab == 2) "26.3" else "1.21.1" })
                        .put("binary_mode", createForm.binaryMode)
                        .put("bot_engine", when (subTab) {
                            0 -> "mineflayer"
                            2 -> "rust_afk"
                            else -> "mcc"
                        })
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
                            showToast("实例已创建：$slug")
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

    val loadedItems = (state as? UiState.Success)?.data?.items.orEmpty()
    val runningCount = loadedItems.count { it.status.equals("running", ignoreCase = true) }

    Box(Modifier.fillMaxSize()) {
        Column(
            Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 14.dp)
                .padding(top = 6.dp, bottom = 18.dp),
        ) {
            // 第 1 行：标题 + 紧凑 MF/MCC 分段切换 + 新建 + 「⋯」菜单（收纳刷新/一键停止/强杀）
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    "管理",
                    fontSize = 20.sp,
                    fontWeight = FontWeight.Bold,
                    color = VmColors.Ink,
                    maxLines = 1,
                )
                VmSegmentedControl(
                    options = listOf("MF", "MCC", "Rust", "运行中"),
                    selectedIndex = subTab.coerceIn(0, 3),
                    onSelect = onSubTabChange,
                    modifier = Modifier.weight(1f),
                )
                if (subTab != 3) {
                    RoundIconButton(
                        iconRes = R.drawable.ic_add,
                        contentDescription = "新建实例",
                        onClick = { createErr = null; showCreate = true },
                        size = 34.dp,
                        tint = VmColors.White,
                        bg = VmColors.Accent,
                        borderColor = VmColors.Accent,
                    )
                }
                Box {
                    RoundIconButton(
                        iconRes = R.drawable.ic_more_vert,
                        contentDescription = "更多操作",
                        onClick = { showHeaderMenu = true },
                        size = 34.dp,
                    )
                    DropdownMenu(expanded = showHeaderMenu, onDismissRequest = { showHeaderMenu = false }) {
                        DropdownMenuItem(
                            text = { Text("功能中心（投影建造 / 自动交易 / 仓库扫描）") },
                            onClick = {
                                showHeaderMenu = false
                                onOpenHub()
                            },
                        )
                        DropdownMenuItem(
                            text = {
                                Text(
                                    when (subTab) {
                                        0 -> "MF 状态总览"
                                        2 -> "Rust 状态总览"
                                        else -> "MCC 状态总览"
                                    },
                                )
                            },
                            onClick = {
                                showHeaderMenu = false
                                onOpenBotStatus(
                                    when (subTab) {
                                        0 -> "mineflayer"
                                        2 -> "rust_afk"
                                        else -> "mcc"
                                    },
                                )
                            },
                        )
                        DropdownMenuItem(
                            text = { Text("刷新列表") },
                            onClick = {
                                showHeaderMenu = false
                                reload += 1
                            },
                        )
                        DropdownMenuItem(
                            text = {
                                Text(
                                    if (stopAllBusy) "停止中…" else "一键停止运行中（$runningCount）",
                                    color = if (runningCount > 0 && !stopAllBusy) VmColors.Warning else VmColors.Muted,
                                )
                            },
                            enabled = runningCount > 0 && !stopAllBusy,
                            onClick = {
                                showHeaderMenu = false
                                confirmStopAll = true
                            },
                        )
                        DropdownMenuItem(
                            text = {
                                Text(
                                    if (killAllBusy) "终止中…" else "强制终止所有进程",
                                    color = VmColors.Danger,
                                )
                            },
                            enabled = !killAllBusy,
                            onClick = {
                                showHeaderMenu = false
                                confirmKillAll = true
                            },
                        )
                    }
                }
            }

            if (!refreshErr.isNullOrBlank()) {
                VmNoticeBanner(
                    text = "刷新失败：$refreshErr（已显示旧数据）",
                    tone = NoticeTone.Warning,
                    onDismiss = { refreshErr = null },
                    modifier = Modifier.padding(top = 6.dp),
                )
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
                    onToggleSort = { sortMode = if (sortMode == BotSort.Running) BotSort.Name else BotSort.Running },
                    onOpenTask = onOpenTask,
                    onOpenDetail = { item, initialTab ->
                        detailEngineSubTab = when (item.botEngine.trim().lowercase()) {
                            "mineflayer", "mf" -> 0
                            "rust_afk", "rust" -> 2
                            else -> 1
                        }
                        onOpenDetail(item.instanceId, initialTab)
                    },
                    onAction = doAction,
                    onRequestRestart = { restartTarget = it },
                    onToggleAuto = doToggleAuto,
                    onRequestDelete = { deleteTarget = it },
                    actionBusyId = actionBusyId,
                    session = session,
                    subTab = subTab,
                )
            }
        }

        // 悬浮操作反馈（操作卡片底部按钮也能第一时间看到结果）
        VmFloatingToast(
            text = toastMsg,
            tone = toastTone,
            onDismiss = { toastMsg = null },
            modifier = Modifier.align(Alignment.TopCenter).padding(top = 4.dp),
        )
    }

    if (confirmStopAll) {
        AlertDialog(
            onDismissRequest = { confirmStopAll = false },
            title = { Text("一键停止") },
            text = { Text("确认停止当前列表中所有 $runningCount 个运行中的实例？") },
            confirmButton = {
                TextButton(onClick = { confirmStopAll = false; doStopAll() }) {
                    Text("确认停止", color = VmColors.Warning)
                }
            },
            dismissButton = { TextButton(onClick = { confirmStopAll = false }) { Text("取消") } },
        )
    }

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

    val rTarget = restartTarget
    if (rTarget != null) {
        AlertDialog(
            onDismissRequest = { restartTarget = null },
            title = { Text("确认重启实例？") },
            text = { Text("将先停止再启动「${rTarget.displayName.ifBlank { rTarget.slug }}」，在线 Bot 会短暂断线。") },
            confirmButton = {
                TextButton(onClick = { restartTarget = null; doAction(rTarget, "restart") }) {
                    Text("确认重启", color = VmColors.Warning)
                }
            },
            dismissButton = { TextButton(onClick = { restartTarget = null }) { Text("取消") } },
        )
    }

    val dTarget = deleteTarget
    if (dTarget != null) {
        AlertDialog(
            onDismissRequest = { deleteTarget = null },
            title = { Text("删除实例") },
            text = { Text("确认删除实例 ${dTarget.slug}？当前只做软删除，不会删除服务器目录文件。") },
            confirmButton = {
                TextButton(onClick = { deleteTarget = null; doDelete(dTarget) }) {
                    Text("确认删除", color = VmColors.Danger)
                }
            },
            dismissButton = { TextButton(onClick = { deleteTarget = null }) { Text("取消") } },
        )
    }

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
private fun MfBotSuccess(
    data: MfBotsResponse,
    query: String,
    onQuery: (String) -> Unit,
    filter: BotFilter,
    onFilter: (BotFilter) -> Unit,
    sortMode: BotSort,
    onToggleSort: () -> Unit,
    onOpenTask: (String) -> Unit,
    onOpenDetail: (MfBotItem, Int) -> Unit,
    onAction: (MfBotItem, String) -> Unit,
    onRequestRestart: (MfBotItem) -> Unit,
    onToggleAuto: (MfBotItem, Boolean) -> Unit,
    onRequestDelete: (MfBotItem) -> Unit,
    actionBusyId: String?,
    session: Session,
    subTab: Int,
) {
    Spacer(Modifier.height(8.dp))

    // 第 2 行：紧凑搜索框 + 排序图标按钮
    Row(
        Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        OutlinedTextField(
            value = query,
            onValueChange = onQuery,
            placeholder = { Text("搜索 Bot / 服务器 / 任务", fontSize = 12.sp, color = VmColors.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis) },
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
                        Modifier.size(28.dp).clip(RoundedCornerShape(99.dp)).clickable { onQuery("") },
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
            modifier = Modifier.weight(1f),
            shape = RoundedCornerShape(14.dp),
            colors = vmTextFieldColors(),
        )
        Box(
            Modifier
                .heightIn(min = 40.dp)
                .clip(RoundedCornerShape(12.dp))
                .background(VmColors.Elev)
                .border(1.dp, VmColors.Border, RoundedCornerShape(12.dp))
                .clickable(onClick = onToggleSort)
                .padding(horizontal = 9.dp, vertical = 8.dp),
            contentAlignment = Alignment.Center,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(
                    painter = painterResource(R.drawable.ic_sort),
                    contentDescription = "切换排序",
                    tint = VmColors.Sec,
                    modifier = Modifier.size(15.dp),
                )
                Spacer(Modifier.width(3.dp))
                Text(if (sortMode == BotSort.Running) "在线" else "名称", fontSize = 11.sp, color = VmColors.Sec, fontWeight = FontWeight.Medium, maxLines = 1)
            }
        }
    }

    // 第 3 行：状态筛选胶囊（无重复纯文字统计行）
    Row(
        Modifier
            .fillMaxWidth()
            .horizontalScroll(rememberScrollState())
            .padding(top = 7.dp, bottom = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        BotFilter.values().forEach { f ->
            val count = when (f) {
                BotFilter.All -> data.summary.total
                BotFilter.Online -> data.summary.online
                BotFilter.Offline -> data.summary.offline
                BotFilter.Error -> data.summary.error
            }
            VmFilterChip("${f.label} $count", selected = filter == f, onClick = { onFilter(f) })
        }
    }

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
        data.items.isEmpty() -> VmCard {
            EmptyView(
                if (subTab == 3) "当前没有正在运行的 Bot" else "暂无 Bot 实例",
                hint = if (subTab == 3) "启动任意 MF / MCC / Rust 实例后会自动出现在这里" else "点击右上角「+」新建一个实例",
            )
        }
        sorted.isEmpty() -> VmCard {
            EmptyView("没有匹配的 Bot", hint = "尝试更换搜索关键词或筛选条件")
        }
        else -> sorted.forEach { item ->
            BotCard(
                item = item,
                session = session,
                subTab = subTab,
                onOpenOverview = { onOpenDetail(item, 1) },
                onOpenTerminal = { onOpenDetail(item, 0) },
                onStart = { onAction(item, "start") },
                onStop = { onAction(item, "stop") },
                onRequestRestart = { onRequestRestart(item) },
                onToggleAuto = { v -> onToggleAuto(item, v) },
                onRequestDelete = { onRequestDelete(item) },
                busy = actionBusyId != null,
                onOpenTask = onOpenTask,
            )
        }
    }
}

private fun sortBots(items: List<MfBotItem>, mode: BotSort): List<MfBotItem> {
    val byName = compareBy<MfBotItem> { it.displayName.ifBlank { it.slug }.lowercase() }
    return when (mode) {
        BotSort.Name -> items.sortedWith(byName)
        BotSort.Running -> items.sortedWith(
            compareBy<MfBotItem> { if (it.status.equals("running", ignoreCase = true)) 0 else 1 }.then(byName),
        )
    }
}

/**
 * 瘦身后清爽卡片：
 * - 点卡片主体直接进「终端」（手机最刚需高频入口）；
 * - 底部单行只保留：主启停按钮（根据 running 动态二选一）+ 「终端」+「概览」+ 「⋯」菜单（重启/自动重连/删除）。
 */
@Composable
private fun BotCard(
    item: MfBotItem,
    session: Session,
    subTab: Int,
    onOpenOverview: () -> Unit,
    onOpenTerminal: () -> Unit,
    onStart: () -> Unit,
    onStop: () -> Unit,
    onRequestRestart: () -> Unit,
    onToggleAuto: (Boolean) -> Unit,
    onRequestDelete: () -> Unit,
    busy: Boolean,
    onOpenTask: (String) -> Unit,
) {
    var menuOpen by remember(item.instanceId) { mutableStateOf(false) }

    val isError = item.looksError()
    val statusLower = item.status.trim().lowercase()
    val isStarting = statusLower == "starting"
    val isStopping = statusLower == "stopping"
    val isRunning = statusLower == "running" || isStarting
    val (statusText, statusFg, statusBg) = when {
        item.online -> Triple("在线", VmColors.Success, VmColors.SuccessBg)
        isError -> Triple("异常", VmColors.Danger, VmColors.DangerBg)
        isStarting -> Triple("启动中", VmColors.Warning, VmColors.WarningBg)
        isStopping -> Triple("停止中", VmColors.Muted, VmColors.Track)
        isRunning -> Triple("运行中", VmColors.Warning, VmColors.WarningBg)
        else -> Triple("离线", VmColors.Muted, VmColors.Track)
    }
    val avatarBg = when {
        item.online -> Color(0xFF8C5A43)
        isError -> Color(0xFFB08D57)
        else -> Color(0xFF9A958A)
    }
    val serverText = when {
        item.mcServerHost.isNotBlank() && item.mcServerPort > 0 -> "${item.mcServerHost}:${item.mcServerPort}"
        item.mcServerHost.isNotBlank() -> item.mcServerHost
        else -> item.server
    }.trim().trimEnd('·', ' ')
    val meta = listOfNotNull(
        serverText.takeIf { it.isNotBlank() },
        item.mcVersion.takeIf { it.isNotBlank() },
        item.latencyMs?.let { "${it}ms" },
    ).joinToString(" · ").ifBlank { botEngineLabel(item.botEngine) }

    val avatarSubTab = if (subTab == 3) {
        when (item.botEngine.trim().lowercase()) {
            "mineflayer", "mf" -> 0
            "rust_afk", "rust" -> 2
            else -> 1
        }
    } else subTab
    VmCard(
        padding = 12.dp,
        corner = 18.dp,
        modifier = Modifier.padding(bottom = 8.dp),
        onClick = onOpenTerminal,
    ) {
        // 头部：小尺寸头像 + 实例名 + 引擎徽章（运行中页）+ 状态徽章 + 右上角「⋯」菜单
        Row(verticalAlignment = Alignment.CenterVertically) {
            BotAvatar(
                session = session,
                subTab = avatarSubTab,
                instanceId = item.instanceId,
                name = item.displayName.ifBlank { item.slug },
                size = 38.dp,
                corner = 12.dp,
                bgColor = avatarBg,
            )
            Column(Modifier.weight(1f).padding(start = 9.dp, end = 6.dp)) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                ) {
                    Text(
                        item.displayName.ifBlank { item.slug },
                        fontSize = 15.sp,
                        fontWeight = FontWeight.Bold,
                        color = VmColors.Ink,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f, fill = false),
                    )
                    if (subTab == 3) {
                        val (engTag, engFg, engBg) = when (item.botEngine.trim().lowercase()) {
                            "mineflayer", "mf" -> Triple("MF", VmColors.AccentDeep, VmColors.AccentSoft)
                            "rust_afk", "rust" -> Triple("Rust", VmColors.Success, VmColors.SuccessBg)
                            else -> Triple("MCC", VmColors.Info, VmColors.InfoBg)
                        }
                        SmallTag(engTag, fg = engFg, bg = engBg)
                    }
                }
                Text(meta, fontSize = 11.sp, color = VmColors.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            StatusChip(statusText, statusFg, statusBg)
            Spacer(Modifier.width(2.dp))
            Box {
                Box(
                    Modifier.size(30.dp).clip(RoundedCornerShape(99.dp)).clickable { menuOpen = true },
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_more_vert),
                        contentDescription = "更多操作",
                        tint = VmColors.Muted,
                        modifier = Modifier.size(17.dp),
                    )
                }
                DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                    DropdownMenuItem(
                        text = { Text("查看详情 / 概览") },
                        onClick = { menuOpen = false; onOpenOverview() },
                    )
                    DropdownMenuItem(
                        text = { Text("打开终端") },
                        onClick = { menuOpen = false; onOpenTerminal() },
                    )
                    DropdownMenuItem(
                        text = { Text("重启实例") },
                        enabled = !busy,
                        onClick = { menuOpen = false; onRequestRestart() },
                    )
                    DropdownMenuItem(
                        text = { Text(if (item.autoReconnect) "关闭自动重连" else "开启自动重连") },
                        enabled = !busy,
                        onClick = { menuOpen = false; onToggleAuto(!item.autoReconnect) },
                    )
                    DropdownMenuItem(
                        text = { Text("删除实例", color = if (isRunning) VmColors.Muted else VmColors.Danger) },
                        enabled = !busy && !isRunning,
                        onClick = { menuOpen = false; onRequestDelete() },
                    )
                }
            }
        }

        // 当前任务行（可直达地图画任务详情）
        val task = item.task
        if (task != null) {
            Row(
                Modifier
                    .fillMaxWidth()
                    .padding(top = 7.dp)
                    .clip(RoundedCornerShape(9.dp))
                    .background(VmColors.Elev)
                    .border(1.dp, VmColors.BorderSubtle, RoundedCornerShape(9.dp))
                    .clickable { onOpenTask(task.taskId) }
                    .padding(horizontal = 9.dp, vertical = 5.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(
                    painter = painterResource(R.drawable.ic_image),
                    contentDescription = null,
                    tint = VmColors.AccentDeep,
                    modifier = Modifier.size(13.dp),
                )
                Spacer(Modifier.width(5.dp))
                Text(
                    task.name.ifBlank { shortId(task.taskId) },
                    fontSize = 11.sp,
                    color = VmColors.Ink,
                    fontWeight = FontWeight.Medium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Spacer(Modifier.width(6.dp))
                Text(
                    formatPercent(task.progress),
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = VmColors.AccentDeep,
                    maxLines = 1,
                )
            }
        }

        // 核心指标一行紧凑展示 + 右侧动态 1 个主按钮（自动重连改为小标签）
        val metrics = buildList {
            item.inventoryUsed?.let { add("包 $it/${item.inventoryTotal ?: 36}") }
            item.health?.let { add("血 ${formatDecimal(it)}") }
            item.food?.let { add("食 ${formatDecimal(it)}") }
            if (item.action.isNotBlank()) add(botActionLabel(item.action))
        }
        Row(
            Modifier.fillMaxWidth().padding(top = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                Modifier.weight(1f).horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(5.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                if (item.autoReconnect) {
                    SmallTag("自动重连", fg = VmColors.Info, bg = VmColors.InfoBg)
                }
                metrics.forEach { SmallTag(it) }
                if (!item.autoReconnect && metrics.isEmpty()) {
                    Text(
                        if (isRunning) "点击进入终端" else "离线 · 点击查看",
                        fontSize = 11.sp,
                        color = VmColors.Muted,
                        maxLines = 1,
                    )
                }
            }
            if (isRunning) {
                SoftPillButton(
                    text = if (busy) "…" else "停止",
                    onClick = onStop,
                    fg = VmColors.Warning,
                    bg = VmColors.WarningBg,
                    enabled = !busy,
                    fontSize = 12,
                )
            } else {
                PillButton(
                    text = if (busy) "…" else "启动",
                    onClick = onStart,
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 7.dp,
                    horizontalPadding = 16.dp,
                )
            }
        }
    }
}

/** 新建实例 9 字段表单弹窗。 */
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
        title = {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    when (subTab) {
                        0 -> "新建 MF 实例"
                        2 -> "新建 Rust 实例"
                        else -> "新建 MCC 实例"
                    },
                )
                if (subTab == 2) {
                    SmallTag("rust_afk 全功能", fg = VmColors.Success, bg = VmColors.SuccessBg)
                }
            }
        },
        text = {
            Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
                if (!error.isNullOrBlank()) {
                    VmNoticeBanner("创建失败：$error", tone = NoticeTone.Danger, modifier = Modifier.padding(bottom = 8.dp))
                }
                OutlinedTextField(
                    value = form.slug,
                    onValueChange = { onForm(form.copy(slug = it)) },
                    label = { Text("目录名 slug（必填）", fontSize = 12.sp) },
                    placeholder = { Text("bot-alice", fontSize = 12.sp) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
                    shape = RoundedCornerShape(12.dp),
                    colors = vmTextFieldColors(),
                )
                OutlinedTextField(
                    value = form.displayName,
                    onValueChange = { onForm(form.copy(displayName = it)) },
                    label = { Text("显示名", fontSize = 12.sp) },
                    placeholder = { Text("Alice Bot", fontSize = 12.sp) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
                    shape = RoundedCornerShape(12.dp),
                    colors = vmTextFieldColors(),
                )
                OutlinedTextField(
                    value = form.botId,
                    onValueChange = { onForm(form.copy(botId = it)) },
                    label = { Text("Bot ID", fontSize = 12.sp) },
                    placeholder = { Text("可选：关联已有 Bot，留空自动生成", fontSize = 12.sp) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
                    shape = RoundedCornerShape(12.dp),
                    colors = vmTextFieldColors(),
                )

                Box(Modifier.fillMaxWidth().padding(bottom = 6.dp)) {
                    val pshape = RoundedCornerShape(12.dp)
                    Box(
                        Modifier
                            .fillMaxWidth()
                            .clip(pshape)
                            .background(VmColors.Elev)
                            .border(1.dp, VmColors.Border, pshape)
                            .clickable { profileMenu = true }
                            .padding(horizontal = 12.dp, vertical = 12.dp),
                    ) {
                        Text(
                            selectedProfile?.let { "账号模板：${it.name} · ${maskEmail(it.username)}" } ?: "账号模板：不使用",
                            fontSize = 13.sp,
                            color = if (selectedProfile == null) VmColors.Muted else VmColors.Ink,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    DropdownMenu(expanded = profileMenu, onDismissRequest = { profileMenu = false }) {
                        DropdownMenuItem(
                            text = { Text("不使用账号模板") },
                            onClick = { profileMenu = false; onForm(form.copy(accountProfileId = "")) },
                        )
                        profiles.forEach { p ->
                            DropdownMenuItem(
                                text = { Text("${p.name} · ${maskEmail(p.username)}", maxLines = 1, overflow = TextOverflow.Ellipsis) },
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
                    colors = vmTextFieldColors(),
                )
                OutlinedTextField(
                    value = form.mcServerHost,
                    onValueChange = { onForm(form.copy(mcServerHost = it)) },
                    label = { Text("服务器地址", fontSize = 12.sp) },
                    placeholder = { Text("play.example.com", fontSize = 12.sp) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
                    shape = RoundedCornerShape(12.dp),
                    colors = vmTextFieldColors(),
                )
                Row(Modifier.fillMaxWidth().padding(bottom = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(
                        value = form.mcServerPort,
                        onValueChange = { onForm(form.copy(mcServerPort = it)) },
                        label = { Text("端口", fontSize = 12.sp) },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(12.dp),
                        colors = vmTextFieldColors(),
                    )
                    OutlinedTextField(
                        value = form.mcVersion,
                        onValueChange = { onForm(form.copy(mcVersion = it)) },
                        label = { Text("游戏版本", fontSize = 12.sp) },
                        placeholder = { Text(if (subTab == 2) "26.3" else "1.21.1", fontSize = 12.sp) },
                        singleLine = true,
                        modifier = Modifier.weight(1f),
                        shape = RoundedCornerShape(12.dp),
                        colors = vmTextFieldColors(),
                    )
                }

                Text("程序模式", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 2.dp, bottom = 4.dp))
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    listOf("symlink" to "符号链接（推荐）", "copy" to "复制程序", "external" to "外部路径").forEach { (value, label) ->
                        VmFilterChip(
                            text = label,
                            selected = form.binaryMode == value,
                            onClick = { onForm(form.copy(binaryMode = value)) },
                        )
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onSubmit, enabled = !creating) {
                Text(if (creating) "创建中…" else "创建", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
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
