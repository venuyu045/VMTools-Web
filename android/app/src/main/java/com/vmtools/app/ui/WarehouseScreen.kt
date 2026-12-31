package com.vmtools.app.ui

import androidx.activity.compose.BackHandler
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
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
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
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
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.Session
import com.vmtools.app.data.WarehouseInfo
import com.vmtools.app.data.WarehouseItemSearchItem
import com.vmtools.app.data.WarehouseItemSearchResponse
import com.vmtools.app.data.WarehouseMaterial
import com.vmtools.app.data.WarehouseMaterialsPage
import com.vmtools.app.data.WarehouseOverviewItem
import com.vmtools.app.data.WarehouseOverviewResponse
import com.vmtools.app.data.WarehouseScanDiffItem
import com.vmtools.app.data.WarehouseScanDiffResponse
import com.vmtools.app.data.WarehouseScanQueueItem
import com.vmtools.app.data.WarehouseScanQueueResponse
import com.vmtools.app.data.WarehouseScanStatus
import com.vmtools.app.data.WarehouseApi
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.Locale

/**
 * v0.5.0 · 仓库扫描（仓库状态 / 仓库详情）两页合一 Composable。
 *
 * - 首页：顶部物品搜索 → 仓库卡列表（2×2 数字格 + scan_status 状态 chip）→ 点卡进详情。
 * - 详情：仓库信息 → 扫描状态条 + 扫描控制 → 扫描队列 → 与上次扫描对比 → 材料 Top100。
 * - 数据默认走 GET /api/app/warehouses/overview 单接口聚合；详情各块独立加载，单块失败不拖垮整页。
 * - 接 ContentRevisionEffect：数据版本变 → reload += 1；401 统一 onUnauthorized。
 */

/* ───────────────────────── 状态中文 / 配色（与网页 WarehouseDetailView 同口径） ───────────────────────── */

private fun warehouseScanStatusLabel(raw: String): String = when (raw.trim().lowercase()) {
    "idle" -> "空闲"
    "queued" -> "排队中"
    "scanning" -> "扫描中"
    "paused" -> "已暂停"
    "finished" -> "已完成"
    "cancelled", "canceled" -> "已取消"
    "failed" -> "失败"
    else -> raw.ifBlank { "未知" }
}

private fun warehouseScanStatusColors(raw: String): StatusColors = when (raw.trim().lowercase()) {
    "scanning" -> StatusColors(VmColors.AccentDeep, VmColors.AccentSoft)
    "queued", "paused" -> StatusColors(VmColors.Warning, VmColors.WarningBg)
    "finished" -> StatusColors(VmColors.Success, VmColors.SuccessBg)
    "failed" -> StatusColors(VmColors.Danger, VmColors.DangerBg)
    "cancelled", "canceled" -> StatusColors(VmColors.Muted, VmColors.Elev)
    else -> StatusColors(VmColors.Muted, VmColors.Elev)
}

private fun warehouseQueueStatusLabel(raw: String): String = when (raw.trim().lowercase()) {
    "pending" -> "排队中"
    "running" -> "扫描中"
    "paused" -> "已暂停"
    "completed" -> "已完成"
    "failed" -> "失败"
    "cancelled", "canceled" -> "已取消"
    else -> raw.ifBlank { "未知" }
}

private fun warehouseDiffChangeLabel(raw: String): String = when (raw.trim().lowercase()) {
    "added" -> "新品种"
    "removed" -> "已清空"
    "increased" -> "增多"
    "decreased" -> "减少"
    "unchanged" -> "未变"
    else -> raw.ifBlank { "变化" }
}

private fun warehouseDiffChangeColors(raw: String): StatusColors = when (raw.trim().lowercase()) {
    "added" -> StatusColors(VmColors.Success, VmColors.SuccessBg)
    "removed" -> StatusColors(VmColors.Danger, VmColors.DangerBg)
    "increased" -> StatusColors(VmColors.Warning, VmColors.WarningBg)
    "decreased" -> StatusColors(VmColors.Info, VmColors.InfoBg)
    else -> StatusColors(VmColors.Muted, VmColors.Elev)
}

/** 扫描 Bot 汉化状态 + 颜色（排序权重：在线=0、运行中=1、异常=2、已停止/其他=3）。 */
private fun pickerBotStatusMeta(bot: MfBotItem): Triple<String, StatusColors, Int> {
    val st = bot.status.trim().lowercase()
    val isErr = !bot.online && (st.contains("error") || st.contains("fail") || st.contains("crash"))
    return when {
        bot.online -> Triple("在线", StatusColors(VmColors.Success, VmColors.SuccessBg), 0)
        isErr -> Triple("异常", StatusColors(VmColors.Danger, VmColors.DangerBg), 2)
        st == "running" -> Triple("运行中", StatusColors(VmColors.Warning, VmColors.WarningBg), 1)
        st == "stopped" || st == "offline" || st.isBlank() -> Triple("已停止", StatusColors(VmColors.Muted, VmColors.Track), 3)
        st == "starting" -> Triple("启动中", StatusColors(VmColors.Warning, VmColors.WarningBg), 1)
        else -> Triple(botStateLabel(st), StatusColors(VmColors.Muted, VmColors.Track), 3)
    }
}

/** 当前仓库在全局 pending 队列里的 1-based 位次（1=队首）；没有 pending 项 → null。 */
private fun warehouseQueuePosition(queue: List<WarehouseScanQueueItem>, warehouseId: String): Int? {
    val pendingAll = queue.filter {
        it.status.equals("pending", true) || it.status.equals("paused", true)
    }
        .sortedWith(compareBy<WarehouseScanQueueItem> { it.createdAt ?: "" }.thenBy { it.queueId })
    val mine = pendingAll.firstOrNull { it.warehouseId == warehouseId } ?: return null
    val idx = pendingAll.indexOfFirst { it.queueId == mine.queueId }
    return if (idx >= 0) idx + 1 else null
}

/** current_pos 后端存 "x,y,z" 字符串 → 展示成 "x, y, z"。 */
private fun warehousePosText(raw: String): String =
    raw.split(",").map { it.trim() }.filter { it.isNotEmpty() }.joinToString(", ")

private fun formatScanSpeed(speed: Double): String =
    if (speed > 0.0 && speed.isFinite()) String.format(Locale.US, "%.1f 箱/秒", speed) else ""

private fun formatScanDuration(seconds: Double?): String {
    if (seconds == null || !seconds.isFinite() || seconds < 0.0) return ""
    val s = seconds.toLong()
    val h = s / 3600L
    val m = (s % 3600L) / 60L
    val sec = s % 60L
    return when {
        h > 0 -> "${h}时${m}分"
        m > 0 -> "${m}分${sec}秒"
        else -> "${sec}秒"
    }
}

private fun warehouseScanActionText(action: String): String = when (action) {
    "start" -> "已提交开始扫描"
    "pause" -> "已提交暂停"
    "resume" -> "已提交继续"
    "cancel" -> "已提交取消"
    else -> "操作已提交"
}

@Composable
fun WarehouseScreen(
    session: Session,
    initialWarehouseId: String? = null,
    onBack: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    // 同一个 Composable 内的两级页面状态：null = 仓库列表，非 null = 该仓详情。
    var selectedWarehouseId by remember(initialWarehouseId) { mutableStateOf(initialWarehouseId) }
    val currentId = selectedWarehouseId

    // 详情页系统返回 → 回仓库列表（不退出到功能中心）。
    BackHandler(enabled = currentId != null) { selectedWarehouseId = null }

    if (currentId == null) {
        WarehouseListPage(
            session = session,
            onBack = onBack,
            onOpenWarehouse = { selectedWarehouseId = it },
            onUnauthorized = onUnauthorized,
        )
    } else {
        WarehouseDetailPage(
            session = session,
            warehouseId = currentId,
            onBack = { selectedWarehouseId = null },
            onUnauthorized = onUnauthorized,
        )
    }
}

/* ───────────────────────── 首页：仓库状态列表 + 物品搜索 ───────────────────────── */

@Composable
private fun WarehouseListPage(
    session: Session,
    onBack: () -> Unit,
    onOpenWarehouse: (String) -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var state by remember { mutableStateOf<UiState<WarehouseOverviewResponse>>(UiState.Loading) }
    var reload by remember { mutableStateOf(0) }
    var query by remember { mutableStateOf("") }
    var searchSeq by remember { mutableStateOf(0) }
    var searching by remember { mutableStateOf(false) }
    var searchResult by remember { mutableStateOf<WarehouseItemSearchResponse?>(null) }
    var searchError by remember { mutableStateOf<String?>(null) }
    var searchedKeyword by remember { mutableStateOf("") }
    var expandedItems by remember { mutableStateOf<Set<String>>(emptySet()) }
    // v0.9.0：仓库新建 / 分组管理弹窗
    var showCreateWarehouse by remember { mutableStateOf(false) }
    var showGroupManager by remember { mutableStateOf(false) }

    // 仓库总览：进页拉一次 + reload（手动刷新 / 版本驱动）。
    LaunchedEffect(reload) {
        if (state !is UiState.Success) state = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { WarehouseApi.overview(session.baseUrl, session.token) }) {
            is ApiResult.Ok -> state = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (state !is UiState.Success) state = UiState.Error(r.message)
            }
        }
    }

    // 物品搜索：按回车或按钮触发（searchSeq 自增）。
    LaunchedEffect(searchSeq) {
        if (searchSeq == 0) return@LaunchedEffect
        val keyword = query.trim()
        if (keyword.isBlank()) return@LaunchedEffect
        searching = true
        searchError = null
        searchResult = null
        val r = try {
            withContext(Dispatchers.IO) { WarehouseApi.searchItems(session.baseUrl, session.token, keyword, 50) }
        } finally {
            // 必须无条件复位，否则关键词在请求期间被修改/清空时提前 return 会让 searching 永久为 true
            searching = false
        }
        // 若搜索期间用户已清空关键词或发起了新搜索，丢弃过期响应
        if (query.trim() != keyword || keyword.isBlank()) return@LaunchedEffect
        when (r) {
            is ApiResult.Ok -> {
                searchResult = r.data
                searchedKeyword = keyword
                expandedItems = emptySet()
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else searchError = r.message
            }
        }
    }

    ContentRevisionEffect(session, part = "warehouse", onUnauthorized = onUnauthorized) { reload += 1 }

    // 列表中有活跃扫描仓库时启用 0.8s 轻量轮询，实时显示进度与速度（多少箱/秒）
    val foreground = rememberAppForeground()
    val hasActiveScan = (state as? UiState.Success)?.data?.items?.any {
        it.scanStatus.lowercase() in setOf("scanning", "queued", "paused")
    } == true
    LaunchedEffect(hasActiveScan, foreground) {
        if (!hasActiveScan || !foreground) return@LaunchedEffect
        while (true) {
            delay(800L)
            when (val r = withContext(Dispatchers.IO) { WarehouseApi.overview(session.baseUrl, session.token) }) {
                is ApiResult.Ok -> state = UiState.Success(r.data)
                is ApiResult.Err -> {
                    if (r.code == 401) {
                        onUnauthorized("登录已过期，请重新登录")
                        break
                    }
                }
            }
        }
    }

    val clearSearch: () -> Unit = {
        searching = false
        query = ""
        searchResult = null
        searchError = null
        searchedKeyword = ""
        expandedItems = emptySet()
    }

    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp)
            .padding(top = 10.dp, bottom = 28.dp)
            .navigationBarsPadding(),
    ) {
        PageHeader(
            title = "仓库状态",
            subtitle = "仓库库存总览 · 物品搜索 · 扫描控制",
            onBack = onBack,
            trailing = {
                RoundIconButton(R.drawable.ic_refresh, "刷新", onClick = { reload += 1 }, size = 34.dp)
            },
        )

        Spacer(Modifier.height(4.dp))
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(
                value = query,
                onValueChange = { query = it },
                placeholder = { Text("搜索物品：中文名 / 英文名 / ID，如 钻石、diamond", fontSize = 13.sp, color = VmColors.Muted) },
                leadingIcon = {
                    Icon(
                        painter = painterResource(R.drawable.ic_search),
                        contentDescription = null,
                        tint = VmColors.Muted,
                        modifier = Modifier.size(18.dp),
                    )
                },
                trailingIcon = {
                    if (query.isNotEmpty()) {
                        Box(
                            Modifier.size(30.dp).clip(RoundedCornerShape(99.dp)).clickable { clearSearch() },
                            contentAlignment = Alignment.Center,
                        ) {
                            Icon(
                                painter = painterResource(R.drawable.ic_close),
                                contentDescription = "清除搜索",
                                tint = VmColors.Muted,
                                modifier = Modifier.size(16.dp),
                            )
                        }
                    }
                },
                singleLine = true,
                shape = RoundedCornerShape(16.dp),
                colors = vmTextFieldColors(),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = {
                    if (query.isNotBlank() && !searching) searchSeq += 1
                }),
                modifier = Modifier.weight(1f),
            )
            Spacer(Modifier.width(8.dp))
            PillButton(
                text = if (searching) "搜索中…" else "搜索",
                onClick = { if (query.isNotBlank() && !searching) searchSeq += 1 },
                enabled = query.isNotBlank() && !searching,
                bg = VmColors.Accent,
                fg = VmColors.White,
                fontSize = 13,
                verticalPadding = 9.dp,
                horizontalPadding = 12.dp,
            )
        }

        if (searchError != null) {
            Spacer(Modifier.height(6.dp))
            VmNoticeBanner(text = "搜索失败：${searchError}", tone = NoticeTone.Danger)
        }
        if (searching) {
            LoadingView(text = "搜索中…")
        } else {
            val result = searchResult
            if (result != null) {
                Spacer(Modifier.height(8.dp))
                SectionTitle("搜索结果（${result.total}）")
                Text(
                    "关键词「$searchedKeyword」· 点击卡片展开仓库 / 箱子明细",
                    fontSize = 11.sp,
                    color = VmColors.Muted,
                    modifier = Modifier.padding(bottom = 6.dp),
                )
                if (result.items.isEmpty()) {
                    VmCard { EmptyView("未找到匹配物品", hint = "试试中文名 / 英文名 / item id") }
                } else {
                    result.items.forEach { item ->
                        WarehouseSearchResultCard(
                            item = item,
                            expanded = item.itemId in expandedItems,
                            onToggle = {
                                expandedItems = if (item.itemId in expandedItems) expandedItems - item.itemId else expandedItems + item.itemId
                            },
                        )
                    }
                }
            }
        }

        Spacer(Modifier.height(10.dp))
        SectionTitle("仓库总览")
        Row(Modifier.fillMaxWidth().padding(bottom = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedPillButton(
                text = "＋ 新建仓库",
                onClick = { showCreateWarehouse = true },
                fontSize = 12,
                modifier = Modifier.weight(1f),
            )
            OutlinedPillButton(
                text = "分组管理",
                onClick = { showGroupManager = true },
                fontSize = 12,
                modifier = Modifier.weight(1f),
            )
        }

        when (val s = state) {
            is UiState.Loading -> LoadingView()
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
            is UiState.Success -> {
                if (s.data.items.isEmpty()) {
                    VmCard { EmptyView("暂无仓库", hint = "请先到网页端创建仓库") }
                } else {
                    s.data.items.forEach { item ->
                        WarehouseOverviewCard(item = item, onClick = { onOpenWarehouse(item.warehouseId) })
                    }
                }
            }
        }
    }

    if (showCreateWarehouse) {
        WarehouseEditorDialog(
            session = session,
            editing = null,
            onDismiss = { showCreateWarehouse = false },
            onSaved = { showCreateWarehouse = false; reload += 1 },
            onUnauthorized = onUnauthorized,
        )
    }
    if (showGroupManager) {
        WarehouseGroupManagerDialog(
            session = session,
            onDismiss = { showGroupManager = false },
            onChanged = { reload += 1 },
            onUnauthorized = onUnauthorized,
        )
    }
}

@Composable
private fun WarehouseOverviewCard(item: WarehouseOverviewItem, onClick: () -> Unit) {
    val sc = warehouseScanStatusColors(item.scanStatus)
    val statusLower = item.scanStatus.trim().lowercase()

    VmCard(modifier = Modifier.padding(bottom = 10.dp), padding = 14.dp, corner = 20.dp, onClick = onClick) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f).padding(end = 8.dp)) {
                Text(
                    item.name.ifBlank { "未命名仓库" },
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Bold,
                    color = VmColors.Ink,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    "ID ${shortId(item.warehouseId)}",
                    fontSize = 11.sp,
                    color = VmColors.Muted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            StatusChip(warehouseScanStatusLabel(item.scanStatus), sc.fg, sc.bg)
        }

        Spacer(Modifier.height(10.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            WarehouseStatTile("物品总数", item.totalItems, Modifier.weight(1f))
            WarehouseStatTile("容器数", item.containerCount.toLong(), Modifier.weight(1f))
        }
        Spacer(Modifier.height(6.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            WarehouseStatTile("物品种类", item.materialCount.toLong(), Modifier.weight(1f))
            WarehouseTextTile("上次扫描", formatTime(item.lastScanTime), Modifier.weight(1f))
        }

        if (statusLower == "scanning" || statusLower == "paused" || statusLower == "queued") {
            val animProgress by animateFloatAsState(
                targetValue = (item.scanProgress / 100.0).toFloat().coerceIn(0f, 1f),
                animationSpec = tween(durationMillis = 350),
                label = "wh_list_scan_progress",
            )
            Spacer(Modifier.height(8.dp))
            VmProgressBar(
                progress = animProgress,
                height = 6.dp,
                color = if (statusLower == "paused") VmColors.Warning else VmColors.Accent,
            )
            Spacer(Modifier.height(4.dp))
            Text(
                buildString {
                    append(warehouseScanStatusLabel(item.scanStatus))
                    append(" · ")
                    append(formatPercent(item.scanProgress))
                    append(" · ")
                    append(formatInt(item.scanScanned.toLong()))
                    append("/")
                    append(formatInt(item.scanTotal.toLong()))
                    append(" 箱")
                    if (item.scanSpeed > 0.0 && statusLower == "scanning") {
                        append(" · ")
                        append(formatScanSpeed(item.scanSpeed))
                    }
                    val etaTxt = formatScanDuration(item.scanEtaSeconds)
                    if (etaTxt.isNotBlank() && statusLower == "scanning" && (item.scanEtaSeconds ?: 0.0) > 0.0) {
                        append(" · 剩 ")
                        append(etaTxt)
                    }
                    if (item.scanItems > 0) {
                        append(" · ")
                        append(formatInt(item.scanItems))
                        append(" 物品")
                    }
                    if (item.queuePosition != null) {
                        append(" · 队列第 ")
                        append(item.queuePosition)
                        append(" 位")
                    }
                },
                fontSize = 11.sp,
                color = VmColors.Sec,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        } else if (item.queuePosition != null) {
            Spacer(Modifier.height(4.dp))
            Text("队列第 ${item.queuePosition} 位", fontSize = 11.sp, color = VmColors.Warning)
        }
    }
}

/** 2×2 数字格的一格：缩写显示，点击弹精确值（§3「数字紧凑缩写 + 点击看精确」）。 */
@Composable
private fun WarehouseStatTile(label: String, value: Long, modifier: Modifier = Modifier) {
    var showExact by remember { mutableStateOf(false) }
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(12.dp))
            .background(VmColors.Elev)
            .clickable { showExact = true }
            .padding(horizontal = 10.dp, vertical = 8.dp),
    ) {
        Text(
            formatCompactCount(value),
            fontSize = 18.sp,
            fontWeight = FontWeight.Bold,
            color = VmColors.Ink,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        Text(label, fontSize = 11.sp, color = VmColors.Muted, maxLines = 1)
    }
    if (showExact) {
        AlertDialog(
            onDismissRequest = { showExact = false },
            title = { Text(label) },
            text = { Text("${formatInt(value)}（精确值）") },
            confirmButton = { TextButton(onClick = { showExact = false }) { Text("关闭") } },
        )
    }
}

@Composable
private fun WarehouseTextTile(label: String, value: String, modifier: Modifier = Modifier) {
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(12.dp))
            .background(VmColors.Elev)
            .padding(horizontal = 10.dp, vertical = 8.dp),
    ) {
        Text(
            value,
            fontSize = 14.sp,
            fontWeight = FontWeight.SemiBold,
            color = VmColors.Sec,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        Text(label, fontSize = 11.sp, color = VmColors.Muted, maxLines = 1)
    }
}

/* ───────────────────────── 物品搜索：结果卡（展开 → 仓库 → 箱子坐标/槽位/数量） ───────────────────────── */

@Composable
private fun WarehouseSearchResultCard(
    item: WarehouseItemSearchItem,
    expanded: Boolean,
    onToggle: () -> Unit,
) {
    val displayName = item.itemNameZh.ifBlank { item.displayName }.ifBlank { item.itemId }
    VmCard(modifier = Modifier.padding(bottom = 8.dp), padding = 0.dp, corner = 18.dp) {
        Column {
            Row(
                modifier = Modifier.fillMaxWidth().clickable(onClick = onToggle).padding(horizontal = 14.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f).padding(end = 8.dp)) {
                    Text(
                        displayName,
                        fontSize = 15.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = VmColors.Ink,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        item.itemId,
                        fontSize = 11.sp,
                        color = VmColors.Muted,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                Column(horizontalAlignment = Alignment.End) {
                    Text(
                        formatCompactCount(item.totalCount),
                        fontSize = 18.sp,
                        fontWeight = FontWeight.Bold,
                        color = VmColors.AccentDeep,
                    )
                    Text("总数量 · 精确 ${formatInt(item.totalCount)}", fontSize = 11.sp, color = VmColors.Muted)
                }
                Spacer(Modifier.width(6.dp))
                Text(if (expanded) "收起" else "展开", fontSize = 12.sp, color = VmColors.AccentDeep)
            }

            if (expanded) {
                ThinDivider()
                Column(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp)) {
                    if (item.warehouses.isEmpty()) {
                        Text("暂无仓库分布", fontSize = 12.sp, color = VmColors.Muted)
                    } else {
                        item.warehouses.forEach { wh ->
                            Row(Modifier.fillMaxWidth().padding(top = 4.dp, bottom = 2.dp), verticalAlignment = Alignment.CenterVertically) {
                                Text(
                                    wh.warehouseName.ifBlank { wh.warehouseId },
                                    fontSize = 13.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    color = VmColors.Ink,
                                    modifier = Modifier.weight(1f),
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Text("${formatCompactCount(wh.count)} 件", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.AccentDeep)
                            }
                            if (wh.containers.isEmpty()) {
                                Text("无箱子明细（请重新扫描仓库后查看具体位置）", fontSize = 11.sp, color = VmColors.Muted)
                            } else {
                                wh.containers.take(20).forEach { c ->
                                    Row(
                                        Modifier.fillMaxWidth().padding(vertical = 2.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                    ) {
                                        Text("箱子 (${c.x}, ${c.y}, ${c.z})", fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.weight(1f))
                                        Text(
                                            "槽位 ${if (c.slot >= 0) "#${c.slot}" else "—"} · 数量 ${formatInt(c.count)}",
                                            fontSize = 12.sp,
                                            color = VmColors.Sec,
                                        )
                                    }
                                }
                                if (wh.containers.size > 20) {
                                    Text("仅显示前 20 个箱子，共 ${wh.containers.size} 个", fontSize = 11.sp, color = VmColors.Muted)
                                }
                            }
                            Spacer(Modifier.height(4.dp))
                        }
                    }
                }
            }
        }
    }
}

/* ───────────────────────── 详情页：仓库信息 / 扫描状态 / 扫描控制 / 对比 / 材料 / 队列 ───────────────────────── */

@Composable
private fun WarehouseDetailPage(
    session: Session,
    warehouseId: String,
    onBack: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var detailState by remember(warehouseId) { mutableStateOf<UiState<WarehouseInfo>>(UiState.Loading) }
    var scanState by remember(warehouseId) { mutableStateOf<UiState<WarehouseScanStatus>>(UiState.Loading) }
    var diffState by remember(warehouseId) { mutableStateOf<UiState<WarehouseScanDiffResponse>>(UiState.Loading) }
    var materialsState by remember(warehouseId) { mutableStateOf<UiState<WarehouseMaterialsPage>>(UiState.Loading) }
    var queueState by remember(warehouseId) { mutableStateOf<UiState<WarehouseScanQueueResponse>>(UiState.Loading) }
    var botsState by remember(warehouseId) { mutableStateOf<UiState<List<MfBotItem>>>(UiState.Loading) }

    var reload by remember(warehouseId) { mutableStateOf(0) }
    var controlBusy by remember { mutableStateOf(false) }
    var selectedBotId by remember { mutableStateOf("") }
    var showBotPicker by remember { mutableStateOf(false) }
    var toastText by remember { mutableStateOf<String?>(null) }
    var toastTone by remember { mutableStateOf(NoticeTone.Info) }
    // v0.9.0：仓库编辑 / 删除
    var showWarehouseEditor by remember(warehouseId) { mutableStateOf(false) }
    var showWarehouseDelete by remember(warehouseId) { mutableStateOf(false) }
    val scope = rememberCoroutineScope()

    // 五块数据各自独立加载：一块失败不拖垮整页（整页级错误只看 detailState）。
    LaunchedEffect(warehouseId, reload) {
        if (detailState !is UiState.Success) detailState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { WarehouseApi.detail(session.baseUrl, session.token, warehouseId) }) {
            is ApiResult.Ok -> detailState = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (detailState !is UiState.Success) detailState = UiState.Error(r.message)
            }
        }
    }
    LaunchedEffect(warehouseId, reload) {
        if (scanState !is UiState.Success) scanState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { WarehouseApi.scanStatus(session.baseUrl, session.token, warehouseId) }) {
            is ApiResult.Ok -> scanState = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (scanState !is UiState.Success) scanState = UiState.Error(r.message)
            }
        }
    }
    LaunchedEffect(warehouseId, reload) {
        if (diffState !is UiState.Success) diffState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { WarehouseApi.scanDiff(session.baseUrl, session.token, warehouseId) }) {
            is ApiResult.Ok -> diffState = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (diffState !is UiState.Success) diffState = UiState.Error(r.message)
            }
        }
    }
    LaunchedEffect(warehouseId, reload) {
        if (materialsState !is UiState.Success) materialsState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { WarehouseApi.materials(session.baseUrl, session.token, warehouseId, 1, 100) }) {
            is ApiResult.Ok -> materialsState = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (materialsState !is UiState.Success) materialsState = UiState.Error(r.message)
            }
        }
    }
    LaunchedEffect(warehouseId, reload) {
        if (queueState !is UiState.Success) queueState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { WarehouseApi.scanQueue(session.baseUrl, session.token) }) {
            is ApiResult.Ok -> queueState = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (queueState !is UiState.Success) queueState = UiState.Error(r.message)
            }
        }
    }
    LaunchedEffect(warehouseId, reload) {
        if (botsState !is UiState.Success) botsState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { ApiClient.fullBots(session.baseUrl, session.token) }) {
            is ApiResult.Ok -> botsState = UiState.Success(r.data.items.filter { it.botId.isNotBlank() })
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (botsState !is UiState.Success) botsState = UiState.Error(r.message)
            }
        }
    }

    // 活跃扫描期间仅启用轻量 0.5s 实时进度轮询（后端直读内存快照，零 DB 压力）；
    // 平时不频繁重拉 detail / diff / materials / queue / bots 5 个重接口。
    val foreground = rememberAppForeground()
    val currentScanStatusRaw = (scanState as? UiState.Success)?.data?.status?.trim()?.lowercase().orEmpty()
    val isLiveScanActive = currentScanStatusRaw in setOf("scanning", "queued", "paused")
    LaunchedEffect(warehouseId, isLiveScanActive, foreground) {
        if (!isLiveScanActive || !foreground) return@LaunchedEffect
        var prevStatus = currentScanStatusRaw
        while (true) {
            val delayMs = when (prevStatus) {
                "scanning" -> 500L
                "queued" -> 1000L
                else -> 2000L
            }
            delay(delayMs)
            when (val r = withContext(Dispatchers.IO) { WarehouseApi.scanStatus(session.baseUrl, session.token, warehouseId) }) {
                is ApiResult.Ok -> {
                    scanState = UiState.Success(r.data)
                    val nextStatus = r.data.status.trim().lowercase()
                    if (nextStatus != prevStatus) {
                        prevStatus = nextStatus
                        // 发生跨态切换（如排队→扫描、扫描→完成/失败/取消）时刷新全部关联区块
                        reload += 1
                        if (nextStatus !in setOf("scanning", "queued", "paused")) break
                    }
                }
                is ApiResult.Err -> {
                    if (r.code == 401) {
                        onUnauthorized("登录已过期，请重新登录")
                        break
                    }
                }
            }
        }
    }

    // 非活跃扫描态下依赖 revision 监听仓库变化；扫描进行中则由上面的 0.5s 实时通道接管，避免 6 接口抖动
    ContentRevisionEffect(
        session,
        part = "warehouse",
        enabled = !isLiveScanActive,
        onUnauthorized = onUnauthorized,
    ) { reload += 1 }

    fun runScanControl(action: String, botId: String? = null) {
        if (controlBusy) return
        controlBusy = true
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                WarehouseApi.scanControl(session.baseUrl, session.token, warehouseId, action, botId)
            }
            controlBusy = false
            when (r) {
                is ApiResult.Ok -> {
                    toastText = r.data.message.ifBlank { warehouseScanActionText(action) }
                    toastTone = if (r.data.ok) NoticeTone.Success else NoticeTone.Danger
                    reload += 1
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else {
                        toastText = r.message
                        toastTone = NoticeTone.Danger
                    }
                }
            }
        }
    }

    val detailData = (detailState as? UiState.Success)?.data
    val queueItems = (queueState as? UiState.Success)?.data?.items ?: emptyList()
    val queuePos = warehouseQueuePosition(queueItems, warehouseId)
    // v0.5.0 QA P1-1：扫描按钮状态以「本仓 active queue 的 status」为准（后端 pause 写
    // ScanQueueModel.status；旧 bundle 的 ScanStatusModel.status 可能仍是 scanning）。
    // active = pending/running/paused；映射成与 scan_status 同一套状态词。
    val activeQueue = queueItems.firstOrNull {
        it.warehouseId == warehouseId &&
            it.status.lowercase() in setOf("pending", "running", "paused")
    }
    val queueDerivedStatus = when (activeQueue?.status?.lowercase()) {
        "paused" -> "paused"
        "running" -> "scanning"
        "pending" -> "queued"
        else -> ""
    }
    val botItems = (botsState as? UiState.Success)?.data ?: emptyList()
    val botsError = (botsState as? UiState.Error)?.message

    Box(Modifier.fillMaxSize().background(VmColors.Bg).navigationBarsPadding()) {
        Column(
            Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp)
                .padding(top = 10.dp, bottom = 28.dp),
        ) {
            PageHeader(
                title = detailData?.name?.ifBlank { "仓库详情" } ?: "仓库详情",
                subtitle = "仓库库存 · 扫描状态 · 扫描控制 · 与上次扫描对比",
                onBack = onBack,
                trailing = {
                    RoundIconButton(R.drawable.ic_refresh, "刷新", onClick = { reload += 1 }, size = 34.dp)
                },
            )

            when (val ds = detailState) {
                is UiState.Loading -> LoadingView()
                is UiState.Error -> ErrorView(ds.message, onRetry = { reload += 1 })
                is UiState.Success -> {
                    WarehouseInfoCard(ds.data)
                    Spacer(Modifier.height(4.dp))
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedPillButton(
                            text = "编辑仓库",
                            onClick = { showWarehouseEditor = true },
                            fontSize = 12,
                            modifier = Modifier.weight(1f),
                        )
                        OutlinedPillButton(
                            text = "删除仓库",
                            onClick = { showWarehouseDelete = true },
                            fontSize = 12,
                            fg = VmColors.Danger,
                            borderColor = VmColors.Danger.copy(alpha = 0.4f),
                            bg = VmColors.DangerBg,
                            modifier = Modifier.weight(1f),
                        )
                    }

                    WarehouseZonesSection(
                        session = session,
                        warehouseId = warehouseId,
                        onUnauthorized = onUnauthorized,
                    )

                    SectionTitle("扫描状态")
                    when (val ss = scanState) {
                        is UiState.Loading -> VmCard { LoadingView() }
                        is UiState.Error -> VmCard { ErrorView(ss.message, onRetry = { reload += 1 }) }
                        is UiState.Success -> WarehouseScanStatusCard(
                            scan = ss.data,
                            queueDerivedStatus = queueDerivedStatus,
                            queuePosition = queuePos,
                            bots = botItems,
                            botsError = botsError,
                            selectedBotId = selectedBotId,
                            busy = controlBusy,
                            onPickBot = { showBotPicker = true },
                            onStart = { runScanControl("start", selectedBotId) },
                            onAction = { runScanControl(it) },
                        )
                    }

                    SectionTitle("扫描队列")
                    WarehouseScanQueueSection(state = queueState, warehouseId = warehouseId, onRetry = { reload += 1 })

                    SectionTitle("与上次扫描对比")
                    when (val df = diffState) {
                        is UiState.Loading -> VmCard { LoadingView() }
                        is UiState.Error -> VmCard { ErrorView(df.message, onRetry = { reload += 1 }) }
                        is UiState.Success -> WarehouseScanDiffCard(diff = df.data)
                    }

                    SectionTitle("材料 Top 100")
                    when (val ms = materialsState) {
                        is UiState.Loading -> VmCard { LoadingView() }
                        is UiState.Error -> VmCard { ErrorView(ms.message, onRetry = { reload += 1 }) }
                        is UiState.Success -> WarehouseMaterialsCard(page = ms.data)
                    }
                }
            }
        }

        VmFloatingToast(
            text = toastText,
            tone = toastTone,
            onDismiss = { toastText = null },
            modifier = Modifier.align(Alignment.TopCenter).padding(top = 4.dp),
        )
    }

    if (showBotPicker) {
        WarehouseBotPickerDialog(
            session = session,
            bots = botItems,
            selectedBotId = selectedBotId,
            onSelect = {
                selectedBotId = it
                showBotPicker = false
            },
            onDismiss = { showBotPicker = false },
        )
    }

    if (showWarehouseEditor && detailData != null) {
        WarehouseEditorDialog(
            session = session,
            editing = detailData,
            onDismiss = { showWarehouseEditor = false },
            onSaved = { showWarehouseEditor = false; reload += 1 },
            onUnauthorized = onUnauthorized,
        )
    }
    if (showWarehouseDelete) {
        WarehouseDeleteConfirmDialog(
            session = session,
            warehouseId = warehouseId,
            onDismiss = { showWarehouseDelete = false },
            onDeleted = { showWarehouseDelete = false; onBack() },
            onUnauthorized = onUnauthorized,
        )
    }
}

@Composable
private fun WarehouseInfoCard(info: WarehouseInfo) {
    VmCard(modifier = Modifier.padding(bottom = 10.dp)) {
        Text(
            info.name.ifBlank { "未命名仓库" },
            fontSize = 18.sp,
            fontWeight = FontWeight.Bold,
            color = VmColors.Ink,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        Text(
            "仓库 ID：${info.warehouseId}",
            fontSize = 11.sp,
            color = VmColors.Muted,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        Spacer(Modifier.height(8.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            WarehouseStatTile("物品总数", info.totalItems, Modifier.weight(1f))
            WarehouseStatTile("容器数", info.containerCount.toLong(), Modifier.weight(1f))
            WarehouseStatTile("物品种类", info.materialCount.toLong(), Modifier.weight(1f))
        }
        Spacer(Modifier.height(4.dp))
        InfoRow("上次扫描", formatTime(info.lastScanTime))
        if (info.teleportCmd.isNotBlank()) InfoRow("前往指令", info.teleportCmd)
        if (info.logisticsEnabled) InfoRow("物流", "已启用")
    }
}

@Composable
private fun WarehouseScanStatusCard(
    scan: WarehouseScanStatus,
    queueDerivedStatus: String = "",
    queuePosition: Int?,
    bots: List<MfBotItem>,
    botsError: String?,
    selectedBotId: String,
    busy: Boolean,
    onPickBot: () -> Unit,
    onStart: () -> Unit,
    onAction: (String) -> Unit,
) {
    // QA P1-1：active queue 状态优先（pause 后 scan_status 可能仍 scanning）。
    val status = queueDerivedStatus.ifBlank { scan.status }.trim().lowercase()
    val sc = warehouseScanStatusColors(status)
    val progressColor = when (status) {
        "finished" -> VmColors.Success
        "failed" -> VmColors.Danger
        "paused" -> VmColors.Warning
        else -> VmColors.Accent
    }
    val selectedBot = bots.firstOrNull { it.botId == selectedBotId }
    val selectedName = selectedBot?.let { it.displayName.ifBlank { it.botId } }

    val animScanProgress by animateFloatAsState(
        targetValue = (scan.progress / 100.0).toFloat().coerceIn(0f, 1f),
        animationSpec = tween(durationMillis = 320),
        label = "wh_detail_scan_progress",
    )
    val speedText = formatScanSpeed(scan.speed)
    val etaText = formatScanDuration(scan.etaSeconds)
    val elapsedText = formatScanDuration(scan.elapsedSeconds)

    VmCard(modifier = Modifier.padding(bottom = 10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("当前状态", fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, modifier = Modifier.weight(1f))
            if (status == "scanning" && speedText.isNotBlank()) {
                SmallTag(speedText, fg = VmColors.AccentDeep, bg = VmColors.AccentSoft)
                Spacer(Modifier.width(6.dp))
            }
            StatusChip(warehouseScanStatusLabel(status), sc.fg, sc.bg)
        }
        Spacer(Modifier.height(8.dp))
        VmProgressBar(progress = animScanProgress, height = 8.dp, color = progressColor)
        Spacer(Modifier.height(6.dp))
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(
                "${warehouseScanStatusLabel(status)} · ${formatPercent(scan.progress)}",
                fontSize = 13.sp,
                fontWeight = FontWeight.SemiBold,
                color = VmColors.Ink,
                modifier = Modifier.weight(1f),
            )
            if (status == "scanning" && etaText.isNotBlank() && (scan.etaSeconds ?: 0.0) > 0.0) {
                Text("预计剩余 $etaText", fontSize = 11.sp, fontWeight = FontWeight.Medium, color = VmColors.AccentDeep)
            } else if (status == "finished" && speedText.isNotBlank()) {
                Text("平均 $speedText", fontSize = 11.sp, fontWeight = FontWeight.Medium, color = VmColors.Success)
            }
        }
        // 实时速度 / 并发 / 耗时 紧凑指标条（扫描中或刚完成且有统计时展示）
        if (status == "scanning" || (scan.elapsedSeconds != null && scan.elapsedSeconds > 0.0)) {
            Spacer(Modifier.height(4.dp))
            val metricParts = buildList {
                if (status == "scanning") {
                    add("速度 ${speedText.ifBlank { "计算中…" }}")
                    if (elapsedText.isNotBlank()) add("已用 $elapsedText")
                } else {
                    if (elapsedText.isNotBlank()) add("总耗时 $elapsedText")
                    if (speedText.isNotBlank()) add("均速 $speedText")
                }
                if (scan.concurrency != null && scan.concurrency > 1) {
                    add("并发 ${scan.concurrency}")
                }
            }
            if (metricParts.isNotEmpty()) {
                Text(metricParts.joinToString(" · "), fontSize = 11.sp, color = VmColors.Sec)
            }
        }
        Spacer(Modifier.height(2.dp))
        Text(
            "已扫描 ${formatInt(scan.scannedContainers.toLong())} / ${formatInt(scan.totalContainers.toLong())} 箱 · ${formatInt(scan.itemsScanned)} 物品",
            fontSize = 12.sp,
            color = VmColors.Sec,
        )
        if (scan.failedContainers > 0) {
            Text("失败容器 ${formatInt(scan.failedContainers.toLong())}", fontSize = 12.sp, color = VmColors.Danger)
        }
        if (!scan.currentPos.isNullOrBlank()) {
            Text("当前坐标：${warehousePosText(scan.currentPos.orEmpty())}", fontSize = 12.sp, color = VmColors.Sec)
        }
        val timeLine = listOfNotNull(
            scan.startedAt?.takeIf { it.isNotBlank() }?.let { "开始 ${formatTime(it)}" },
            scan.finishedAt?.takeIf { it.isNotBlank() }?.let { "结束 ${formatTime(it)}" },
        ).joinToString(" · ")
        if (timeLine.isNotBlank()) Text(timeLine, fontSize = 11.sp, color = VmColors.Muted)
        if (queuePosition != null) Text("排队位置：第 $queuePosition 位", fontSize = 12.sp, color = VmColors.Warning)

        Spacer(Modifier.height(8.dp))
        when (status) {
            "scanning" -> {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    PillButton(
                        text = "暂停", onClick = { onAction("pause") }, modifier = Modifier.weight(1f),
                        bg = VmColors.Accent, fg = VmColors.White, enabled = !busy,
                    )
                    OutlinedPillButton(
                        text = "取消", onClick = { onAction("cancel") }, modifier = Modifier.weight(1f),
                        fg = VmColors.Danger, borderColor = VmColors.Danger.copy(alpha = 0.4f), bg = VmColors.DangerBg,
                        enabled = !busy,
                    )
                }
            }
            "paused" -> {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    PillButton(
                        text = "继续", onClick = { onAction("resume") }, modifier = Modifier.weight(1f),
                        bg = VmColors.Accent, fg = VmColors.White, enabled = !busy,
                    )
                    OutlinedPillButton(
                        text = "取消", onClick = { onAction("cancel") }, modifier = Modifier.weight(1f),
                        fg = VmColors.Danger, borderColor = VmColors.Danger.copy(alpha = 0.4f), bg = VmColors.DangerBg,
                        enabled = !busy,
                    )
                }
            }
            "queued" -> {
                Text("排队中，等待扫描调度…", fontSize = 12.sp, color = VmColors.Warning)
                Spacer(Modifier.height(6.dp))
                OutlinedPillButton(
                    text = "取消", onClick = { onAction("cancel") }, modifier = Modifier.fillMaxWidth(),
                    fg = VmColors.Danger, borderColor = VmColors.Danger.copy(alpha = 0.4f), bg = VmColors.DangerBg,
                    enabled = !busy,
                )
            }
            else -> {
                val selMeta = selectedBot?.let { pickerBotStatusMeta(it) }
                OutlinedPillButton(
                    text = if (selectedBotId.isBlank()) {
                        "选择扫描 Bot（MF / Rust）"
                    } else {
                        "扫描 Bot：${selectedName ?: selectedBotId}${selMeta?.let { "（${it.first}）" }.orEmpty()}"
                    },
                    onClick = onPickBot,
                    modifier = Modifier.fillMaxWidth(),
                )
                if (selectedBot != null && !selectedBot.online) {
                    Spacer(Modifier.height(4.dp))
                    Text(
                        "提示：所选 Bot 当前${selMeta?.first ?: "未在线"}，开始扫描前请确保已上线。",
                        fontSize = 11.sp,
                        color = VmColors.Warning,
                    )
                }
                if (bots.isEmpty()) {
                    Spacer(Modifier.height(4.dp))
                    Text(
                        if (!botsError.isNullOrBlank()) "Bot 列表加载失败：$botsError" else "暂无可用 Bot（需 mineflayer / rust_afk 实例）",
                        fontSize = 11.sp,
                        color = if (!botsError.isNullOrBlank()) VmColors.Danger else VmColors.Muted,
                    )
                }
                Spacer(Modifier.height(6.dp))
                PillButton(
                    text = "开始扫描",
                    onClick = onStart,
                    modifier = Modifier.fillMaxWidth(),
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !busy && selectedBotId.isNotBlank() && bots.any { it.botId == selectedBotId },
                )
            }
        }
        if (busy) {
            Spacer(Modifier.height(4.dp))
            Text("操作中…", fontSize = 11.sp, color = VmColors.Muted)
        }
    }
}

@Composable
private fun WarehouseScanQueueSection(
    state: UiState<WarehouseScanQueueResponse>,
    warehouseId: String,
    onRetry: () -> Unit,
) {
    when (state) {
        is UiState.Loading -> VmCard { LoadingView() }
        is UiState.Error -> VmCard { ErrorView(state.message, onRetry = onRetry) }
        is UiState.Success -> {
            val all = state.data.items
            val mine = all.filter { it.warehouseId == warehouseId }.sortedBy { it.createdAt ?: "" }
            val pendingAll = all.filter {
                it.status.equals("pending", true) || it.status.equals("paused", true)
            }
                .sortedWith(compareBy<WarehouseScanQueueItem> { it.createdAt ?: "" }.thenBy { it.queueId })
            val posMap = pendingAll.mapIndexed { index, q -> q.queueId to index + 1 }.toMap()

            if (mine.isEmpty()) {
                VmCard { EmptyView("本仓暂无扫描队列记录", hint = "发起扫描后会在这里显示排队位置与状态") }
            } else {
                VmCard(modifier = Modifier.padding(bottom = 10.dp)) {
                    Text("本仓队列 ${mine.size} 条", fontSize = 12.sp, color = VmColors.Muted)
                    mine.forEachIndexed { index, q ->
                        if (index > 0) ThinDivider(Modifier.padding(vertical = 6.dp))
                        Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f).padding(end = 8.dp)) {
                                Text(
                                    "${warehouseQueueStatusLabel(q.status)} · ${formatPercent(q.progress)}",
                                    fontSize = 13.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    color = VmColors.Ink,
                                )
                                Text(
                                    "queue ${shortId(q.queueId)} · Bot ${q.botId.ifBlank { "—" }} · ${formatInt(q.scannedContainers.toLong())}/${formatInt(q.totalContainers.toLong())} 容器 · ${formatInt(q.itemsScanned)} 物品",
                                    fontSize = 11.sp,
                                    color = VmColors.Muted,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                if (!q.error.isNullOrBlank()) {
                                    Text("错误：${q.error}", fontSize = 11.sp, color = VmColors.Danger, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                }
                            }
                            val pos = posMap[q.queueId]
                            if (pos != null) {
                                Text("第 $pos 位", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Warning)
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun WarehouseScanDiffCard(diff: WarehouseScanDiffResponse) {
    // 点击顶部统计块可按类型筛选变化明细（仅 4 类变化支持筛选；未变仅作计数）
    var filterChange by remember(diff.curScanTime, diff.prevScanTime) { mutableStateOf<String?>(null) }
    val filteredItems = remember(diff.items, filterChange) {
        val f = filterChange
        if (f == null) diff.items else diff.items.filter { it.change.equals(f, ignoreCase = true) }
    }

    VmCard(modifier = Modifier.padding(bottom = 10.dp)) {
        if (!diff.hasPrevious) {
            EmptyView("首次扫描，暂无对比", hint = "完成两次完整扫描后可查看变化")
        } else {
            Text(
                "上次扫描 ${formatTime(diff.prevScanTime)} → 本次扫描 ${formatTime(diff.curScanTime)}",
                fontSize = 12.sp,
                color = VmColors.Muted,
            )
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                WarehouseDiffChip(
                    label = "新品种",
                    value = diff.summary.added,
                    fg = VmColors.Success,
                    bg = VmColors.SuccessBg,
                    selected = filterChange == "added",
                    onClick = { filterChange = if (filterChange == "added") null else "added" },
                    modifier = Modifier.weight(1f),
                )
                WarehouseDiffChip(
                    label = "已清空",
                    value = diff.summary.removed,
                    fg = VmColors.Danger,
                    bg = VmColors.DangerBg,
                    selected = filterChange == "removed",
                    onClick = { filterChange = if (filterChange == "removed") null else "removed" },
                    modifier = Modifier.weight(1f),
                )
                WarehouseDiffChip(
                    label = "增多",
                    value = diff.summary.increased,
                    fg = VmColors.Warning,
                    bg = VmColors.WarningBg,
                    selected = filterChange == "increased",
                    onClick = { filterChange = if (filterChange == "increased") null else "increased" },
                    modifier = Modifier.weight(1f),
                )
                WarehouseDiffChip(
                    label = "减少",
                    value = diff.summary.decreased,
                    fg = VmColors.Info,
                    bg = VmColors.InfoBg,
                    selected = filterChange == "decreased",
                    onClick = { filterChange = if (filterChange == "decreased") null else "decreased" },
                    modifier = Modifier.weight(1f),
                )
                WarehouseDiffChip(
                    label = "未变",
                    value = diff.summary.unchanged,
                    fg = VmColors.Muted,
                    bg = VmColors.Elev,
                    selected = false,
                    onClick = null,
                    modifier = Modifier.weight(1f),
                )
            }
            Spacer(Modifier.height(6.dp))
            Text(
                "按物品种类统计：新品种（0→有）· 已清空（有→0）· 增多 · 减少 · 未变",
                fontSize = 10.sp,
                color = VmColors.Muted,
            )
            if (filterChange != null) {
                Spacer(Modifier.height(4.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        "当前筛选：${warehouseDiffChangeLabel(filterChange.orEmpty())}（${filteredItems.size}）",
                        fontSize = 11.sp,
                        color = VmColors.AccentDeep,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        "清除筛选",
                        fontSize = 11.sp,
                        color = VmColors.AccentDeep,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.clickable { filterChange = null }.padding(horizontal = 4.dp, vertical = 2.dp),
                    )
                }
            }
            Spacer(Modifier.height(8.dp))
            if (filteredItems.isEmpty()) {
                Text(
                    if (filterChange == null) "与上次扫描相比无变化" else "该分类下暂无变化物品",
                    fontSize = 13.sp,
                    color = VmColors.Muted,
                )
            } else {
                filteredItems.take(30).forEach { item -> WarehouseScanDiffRow(item) }
                if (filteredItems.size > 30) {
                    Text(
                        "共 ${filteredItems.size} 条变化，仅显示前 30 条",
                        fontSize = 11.sp,
                        color = VmColors.Muted,
                        modifier = Modifier.padding(top = 4.dp),
                    )
                }
            }
        }
    }
}

@Composable
private fun WarehouseDiffChip(
    label: String,
    value: Int,
    fg: Color,
    bg: Color,
    selected: Boolean = false,
    onClick: (() -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    val shape = RoundedCornerShape(10.dp)
    Column(
        modifier = modifier
            .clip(shape)
            .background(bg)
            .then(if (selected) Modifier.border(1.5.dp, fg, shape) else Modifier)
            .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier)
            .padding(horizontal = 4.dp, vertical = 6.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text("$value", fontSize = 14.sp, fontWeight = FontWeight.Bold, color = fg, maxLines = 1)
        Text(label, fontSize = 10.sp, color = fg, maxLines = 1)
    }
}

@Composable
private fun WarehouseScanDiffRow(item: WarehouseScanDiffItem) {
    val name = item.itemNameZh.ifBlank { item.displayName }.ifBlank { item.itemId }
    val changeColors = warehouseDiffChangeColors(item.change)
    val deltaColor = when {
        item.delta > 0 -> VmColors.Success
        item.delta < 0 -> VmColors.Danger
        else -> VmColors.Muted
    }
    Row(Modifier.fillMaxWidth().padding(vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f).padding(end = 8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(
                    name,
                    fontSize = 13.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = VmColors.Ink,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f, fill = false),
                )
                SmallTag(warehouseDiffChangeLabel(item.change), fg = changeColors.fg, bg = changeColors.bg)
            }
            Text(item.itemId, fontSize = 11.sp, color = VmColors.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        Column(horizontalAlignment = Alignment.End) {
            Text("${formatInt(item.before)} → ${formatInt(item.after)}", fontSize = 12.sp, color = VmColors.Sec)
            Text(
                buildString {
                    if (item.delta > 0) append("+")
                    append(formatInt(item.delta))
                },
                fontSize = 12.sp,
                fontWeight = FontWeight.SemiBold,
                color = deltaColor,
            )
        }
    }
}

@Composable
private fun WarehouseMaterialsCard(page: WarehouseMaterialsPage) {
    VmCard(modifier = Modifier.padding(bottom = 10.dp)) {
        Text(
            "共 ${page.total} 种，显示前 100",
            fontSize = 12.sp,
            color = VmColors.Muted,
            modifier = Modifier.padding(bottom = 4.dp),
        )
        if (page.items.isEmpty()) {
            EmptyView("暂无材料数据", hint = "请先扫描仓库")
        } else {
            page.items.forEachIndexed { index, m -> WarehouseMaterialRow(index + 1, m) }
        }
    }
}

@Composable
private fun WarehouseMaterialRow(rank: Int, m: WarehouseMaterial) {
    val name = m.itemNameZh.ifBlank { m.displayName }.ifBlank { m.itemId }
    Row(
        Modifier.fillMaxWidth().padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text("$rank", fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.width(22.dp))
        Column(Modifier.weight(1f).padding(end = 8.dp)) {
            Text(name, fontSize = 13.sp, fontWeight = FontWeight.Medium, color = VmColors.Ink, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(m.itemId, fontSize = 11.sp, color = VmColors.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        WarehouseCompactCount(m.count)
    }
}

@Composable
private fun WarehouseCompactCount(value: Long) {
    var showExact by remember { mutableStateOf(false) }
    Text(
        formatCompactCount(value),
        fontSize = 14.sp,
        fontWeight = FontWeight.SemiBold,
        color = VmColors.AccentDeep,
        modifier = Modifier.clickable { showExact = true },
    )
    if (showExact) {
        AlertDialog(
            onDismissRequest = { showExact = false },
            title = { Text("精确数量") },
            text = { Text(formatInt(value)) },
            confirmButton = { TextButton(onClick = { showExact = false }) { Text("关闭") } },
        )
    }
}

@Composable
private fun WarehouseBotPickerDialog(
    session: Session,
    bots: List<MfBotItem>,
    selectedBotId: String,
    onSelect: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    // 在线优先 → 运行中未就绪 → 异常 → 已停止，再按名称/ID 稳定排序
    val sortedBots = remember(bots) {
        bots.sortedWith(
            compareBy<MfBotItem> { pickerBotStatusMeta(it).third }
                .thenBy { it.displayName.ifBlank { it.botId }.lowercase() },
        )
    }
    val onlineCount = remember(sortedBots) { sortedBots.count { it.online } }

    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = VmColors.Bg,
        title = {
            Column {
                Text("选择扫描 Bot", fontSize = 18.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                Spacer(Modifier.height(2.dp))
                Text(
                    "在线 $onlineCount / ${sortedBots.size} · 已按在线状态排序，建议选空闲在线 Bot",
                    fontSize = 12.sp,
                    color = VmColors.Muted,
                )
            }
        },
        text = {
            if (sortedBots.isEmpty()) {
                EmptyView("暂无可用 Bot", hint = "需要 mineflayer / rust_afk 实例才能执行仓库扫描")
            } else {
                Column(
                    Modifier
                        .heightIn(max = 420.dp)
                        .fillMaxWidth()
                        .verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    sortedBots.forEach { bot ->
                        val (statusLabel, statusColors, _) = pickerBotStatusMeta(bot)
                        val selected = bot.botId == selectedBotId
                        val cardShape = RoundedCornerShape(14.dp)
                        val borderColor = when {
                            selected -> VmColors.Accent
                            bot.online -> VmColors.Success.copy(alpha = 0.35f)
                            else -> VmColors.Border
                        }
                        val bgColor = when {
                            selected -> VmColors.AccentSoft
                            bot.online -> VmColors.Card
                            else -> VmColors.Elev
                        }
                        val task = bot.task
                        val hintText = when {
                            task != null -> "执行中：${task.name.ifBlank { shortId(task.taskId) }}"
                            bot.online -> "空闲可用"
                            bot.status.equals("running", true) -> "进程已启动，等待上线"
                            else -> "未启动（扫描前需先上线）"
                        }
                        val hintColor = when {
                            task != null -> VmColors.Warning
                            bot.online -> VmColors.Success
                            else -> VmColors.Muted
                        }

                        Row(
                            Modifier
                                .fillMaxWidth()
                                .clip(cardShape)
                                .background(bgColor)
                                .border(if (selected) 1.5.dp else 1.dp, borderColor, cardShape)
                                .clickable { onSelect(bot.botId) }
                                .padding(horizontal = 10.dp, vertical = 10.dp)
                                .alpha(if (bot.online || selected) 1f else 0.78f),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            BotAvatar(
                                session = session,
                                subTab = 0,
                                instanceId = bot.instanceId,
                                name = bot.displayName.ifBlank { bot.botId },
                                size = 38.dp,
                                corner = 11.dp,
                                bgColor = if (bot.online) Color(0xFF8C5A43) else Color(0xFF9A958A),
                            )
                            Spacer(Modifier.width(10.dp))
                            Column(Modifier.weight(1f).padding(end = 6.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                    Text(
                                        bot.displayName.ifBlank { bot.botId },
                                        fontSize = 14.sp,
                                        fontWeight = FontWeight.SemiBold,
                                        color = VmColors.Ink,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        modifier = Modifier.weight(1f, fill = false),
                                    )
                                    StatusChip(statusLabel, statusColors.fg, statusColors.bg)
                                }
                                Spacer(Modifier.height(2.dp))
                                Text(
                                    bot.botId,
                                    fontSize = 11.sp,
                                    fontFamily = FontFamily.Monospace,
                                    color = VmColors.Muted,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Text(
                                    hintText,
                                    fontSize = 11.sp,
                                    color = hintColor,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                            if (selected) {
                                Icon(
                                    painter = painterResource(R.drawable.ic_check_circle),
                                    contentDescription = "已选中",
                                    tint = VmColors.AccentDeep,
                                    modifier = Modifier.size(20.dp),
                                )
                            } else {
                                Box(
                                    Modifier
                                        .size(18.dp)
                                        .clip(CircleShape)
                                        .border(1.5.dp, VmColors.Muted.copy(alpha = 0.6f), CircleShape),
                                )
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) {
                Text("取消", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
            }
        },
    )
}
