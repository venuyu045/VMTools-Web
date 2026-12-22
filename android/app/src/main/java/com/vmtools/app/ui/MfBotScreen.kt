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
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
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
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.MfBotsResponse
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private enum class BotFilter(val label: String) {
    All("全部"), Online("在线"), Offline("离线"), Error("异常")
}

/**
 * MF Bot 管理 / MCC 管理（v0.2.0 B1-B4）：
 * - 列表：GET /api/app/mf-bots 或 /api/app/mcc-instances
 * - 卡片：皮肤头像（失败回退首字母）、状态、健康/饱食/位置/延迟、任务、启动/停止快捷按钮
 * - 点卡片 → BotDetailScreen（详情 / 启停 / 重启 / 删除 / 自动重连 / 终端历史 / 背包快照 / 任务跳转）
 */
@Composable
fun MfBotScreen(
    session: Session,
    subTab: Int,
    onSubTabChange: (Int) -> Unit,
    onOpenTask: (String) -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var state by remember(subTab) { mutableStateOf<UiState<MfBotsResponse>>(UiState.Loading) }
    var reload by remember(subTab) { mutableStateOf(0) }
    var query by remember(subTab) { mutableStateOf("") }
    var filter by remember(subTab) { mutableStateOf(BotFilter.All) }
    var refreshErr by remember(subTab) { mutableStateOf<String?>(null) }
    var detailId by remember(subTab) { mutableStateOf<String?>(null) }
    var quickBusyId by remember { mutableStateOf<String?>(null) }
    var quickMsg by remember { mutableStateOf<String?>(null) }
    var quickErr by remember { mutableStateOf<String?>(null) }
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

    // B1：卡片上的启动/停止快捷按钮（online → 停止，否则 → 启动）。
    val quickAction: (MfBotItem) -> Unit = { item ->
        if (quickBusyId == null) {
            quickBusyId = item.instanceId
            quickMsg = null
            quickErr = null
            val act = if (item.online) "stop" else "start"
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.mfBotAction(session.baseUrl, session.token, item.instanceId, act)
                }
                quickBusyId = null
                when (r) {
                    is ApiResult.Ok -> {
                        quickMsg = "${item.displayName.ifBlank { item.slug }}：${
                            r.data.message.ifBlank { if (act == "start") "已发送启动指令" else "已发送停止指令" }
                        }"
                        reload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else quickErr = r.message
                    }
                }
            }
        }
    }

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
        }

        val qMsg = quickMsg
        if (!qMsg.isNullOrBlank()) {
            Box(Modifier.fillMaxWidth().padding(top = 4.dp).clip(RoundedCornerShape(12.dp))
                .background(VmColors.SuccessBg).padding(10.dp)) {
                Text(qMsg, fontSize = 12.sp, color = VmColors.Success)
            }
        }
        if (!quickErr.isNullOrBlank()) {
            Box(Modifier.fillMaxWidth().padding(top = 4.dp).clip(RoundedCornerShape(12.dp))
                .background(VmColors.DangerBg).padding(10.dp)) {
                Text("操作失败：$quickErr", fontSize = 12.sp, color = VmColors.Danger)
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
                onOpenTask = onOpenTask,
                onOpenDetail = { detailId = it.instanceId },
                onQuickAction = quickAction,
                quickBusyId = quickBusyId,
                session = session,
                subTab = subTab,
            )
        }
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
    onOpenTask: (String) -> Unit,
    onOpenDetail: (MfBotItem) -> Unit,
    onQuickAction: (MfBotItem) -> Unit,
    quickBusyId: String?,
    session: Session,
    subTab: Int,
) {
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

    when {
        data.items.isEmpty() -> EmptyView("暂无 Bot 实例")
        filtered.isEmpty() -> EmptyView("没有匹配的 Bot")
        else -> filtered.forEach { item ->
            BotCard(
                item = item,
                session = session,
                subTab = subTab,
                onOpenDetail = { onOpenDetail(item) },
                onQuickAction = { onQuickAction(item) },
                quickBusy = quickBusyId == item.instanceId,
                onOpenTask = onOpenTask,
            )
        }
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

@Composable
private fun BotCard(
    item: MfBotItem,
    session: Session,
    subTab: Int,
    onOpenDetail: () -> Unit,
    onQuickAction: () -> Unit,
    quickBusy: Boolean,
    onOpenTask: (String) -> Unit,
) {
    val isError = item.looksError()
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
    val meta = listOfNotNull(
        item.server.takeIf { it.isNotBlank() },
        item.mcVersion.takeIf { it.isNotBlank() },
        item.latencyMs?.let { "${it} ms" },
    ).joinToString(" · ").ifBlank { item.botEngine }

    Box(Modifier.fillMaxWidth().padding(bottom = 10.dp).clip(RoundedCornerShape(24.dp)).clickable(onClick = onOpenDetail)) {
        VmCard(padding = 14.dp) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                // B3：皮肤站头像（懒加载 + 内存缓存；失败回退首字母）。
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
                    Text(meta, fontSize = 11.sp, color = VmColors.Muted)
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
                if (item.autoReconnect) add("自动重连")
            }
            if (chips.isNotEmpty()) {
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 8.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    chips.forEach { SmallTag(it) }
                }
            }

            // B1：卡片底部 = 「查看任务 →」 + 启动/停止 快捷按钮。
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                if (item.task != null) {
                    Text(
                        "查看任务 →",
                        fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Accent,
                        modifier = Modifier.clickable { onOpenTask(item.task.taskId) }.padding(4.dp),
                    )
                }
                Spacer(Modifier.weight(1f))
                PillButton(
                    text = if (item.online) "停止" else "启动",
                    onClick = onQuickAction,
                    modifier = Modifier.width(84.dp),
                    bg = if (item.online) VmColors.Danger else VmColors.Success,
                    fg = VmColors.White,
                    enabled = !quickBusy,
                    fontSize = 13,
                )
            }
        }
    }
}

private fun MfBotItem.looksError(): Boolean {
    if (online) return false
    val s = status.lowercase()
    return s.contains("error") || s.contains("fail") || s.contains("crash")
}
