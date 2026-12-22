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
import kotlinx.coroutines.withContext

private enum class BotFilter(val label: String) {
    All("全部"), Online("在线"), Offline("离线"), Error("异常")
}

/**
 * MF Bot 管理：GET /api/app/mf-bots（另：MCC 管理 tab → GET /api/app/mcc-instances，同结构）。
 * 搜索 + 全部/在线/离线/异常 筛选；Bot 卡展示 任务/背包/生命/饱食/位置。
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

    LaunchedEffect(subTab, reload) {
        if (state !is UiState.Success) state = UiState.Loading
        val r = withContext(Dispatchers.IO) {
            if (subTab == 0) ApiClient.mfBots(session.baseUrl, session.token)
            else ApiClient.mccInstances(session.baseUrl, session.token)
        }
        when (r) {
            is ApiResult.Ok -> state = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else state = UiState.Error(r.message)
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
        else -> filtered.forEach { item -> BotCard(item, onOpenTask) }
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
private fun BotCard(item: MfBotItem, onOpenTask: (String) -> Unit) {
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
    val avatarText = item.displayName.ifBlank { item.slug }.take(4).uppercase()
    val meta = listOfNotNull(
        item.server.takeIf { it.isNotBlank() },
        item.mcVersion.takeIf { it.isNotBlank() },
        item.latencyMs?.let { "${it} ms" },
    ).joinToString(" · ").ifBlank { item.botEngine }

    VmCard(padding = 14.dp, modifier = Modifier.padding(bottom = 10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(
                Modifier.size(46.dp).clip(RoundedCornerShape(16.dp)).background(avatarBg),
                contentAlignment = Alignment.Center,
            ) {
                Text(avatarText, color = VmColors.White, fontSize = 12.sp, fontWeight = FontWeight.Bold)
            }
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
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                Text(
                    "查看任务 →",
                    fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Accent,
                    modifier = Modifier.clickable { onOpenTask(item.task.taskId) }.padding(4.dp),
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
