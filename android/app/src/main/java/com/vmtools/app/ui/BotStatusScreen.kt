package com.vmtools.app.ui

import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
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
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.BotManageApi
import com.vmtools.app.data.BotStatusItem
import com.vmtools.app.data.BotStatusOverview
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import java.net.URLEncoder
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * v0.4.0（§1.3 B）· Bot 状态总览两页（MCC 状态 / MF 状态，只读）。
 *
 * - 数据：GET /api/mcc-bots/status/overview?engine=mcc|mineflayer
 * - 10 秒自动刷新 + 右上角「更新于 HH:mm:ss」+ 手动刷新按钮
 * - 每张卡片：name（大）+ bot_id（mono）+ 状态徽标 + 血量条（/20）+ 饱食度条（/20）
 *   + 当前工作（type 徽标 + name + progress%）+ 坐标 + 最近领地（label/owner/distance）
 * - 仅 MF：卡片有「视奸→」→ viewer-token → WebView {base}/viewer/{bot_id}/?t={token}
 * - 空态 / 加载中 / 错误态（不崩，可重试）
 */
private const val BOT_STATUS_REFRESH_MS = 10_000L

@Composable
fun BotStatusScreen(
    session: Session,
    engine: String,
    onBack: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    val isMf = engine == "mineflayer"
    val title = if (isMf) "MF 状态" else "MCC 状态"
    val engineLabel = if (isMf) "MF" else "MCC"

    var state by remember(engine) { mutableStateOf<UiState<BotStatusOverview>>(UiState.Loading) }
    var reload by remember(engine) { mutableStateOf(0) }
    var updatedAt by remember(engine) { mutableStateOf("") }
    var refreshErr by remember(engine) { mutableStateOf<String?>(null) }

    val foreground = rememberAppForeground()
    // 仅前台轮询，退后台暂停，避免持续耗电/耗流量。
    LaunchedEffect(engine, reload, foreground) {
        if (state !is UiState.Success) state = UiState.Loading
        if (!foreground) return@LaunchedEffect
        while (true) {
            val r = withContext(Dispatchers.IO) {
                BotManageApi.statusOverview(session.baseUrl, session.token, engine)
            }
            when (r) {
                is ApiResult.Ok -> {
                    state = UiState.Success(r.data)
                    updatedAt = SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date())
                    refreshErr = null
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    // 有旧数据就保留旧数据并提示刷新失败；首拉失败走整页错误态。
                    if (state is UiState.Success) refreshErr = r.message else state = UiState.Error(r.message)
                }
            }
            delay(BOT_STATUS_REFRESH_MS)
        }
    }

    LazyColumn(
        modifier = Modifier.fillMaxSize().navigationBarsPadding(),
        contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 10.dp, bottom = 28.dp),
    ) {
        item {
            PageHeader(
                title = title,
                subtitle = "只读状态 · 每 10 秒自动刷新",
                onBack = onBack,
                trailing = {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            "更新于 ${updatedAt.ifBlank { "--:--:--" }}",
                            fontSize = 11.sp,
                            color = VmColors.Muted,
                        )
                        Spacer(Modifier.width(6.dp))
                        RoundIconButton(R.drawable.ic_refresh, "刷新", onClick = { reload += 1 })
                    }
                },
            )
        }

        if (!refreshErr.isNullOrBlank()) {
            item {
                Box(
                    Modifier.fillMaxWidth().padding(vertical = 4.dp).clip(RoundedCornerShape(12.dp))
                        .background(VmColors.WarningBg).padding(10.dp),
                ) {
                    Text("刷新失败：$refreshErr（已显示旧数据）", fontSize = 12.sp, color = VmColors.Warning)
                }
            }
        }

        when (val s = state) {
            is UiState.Loading -> item { LoadingView() }
            is UiState.Error -> item { ErrorView(s.message, onRetry = { reload += 1 }) }
            is UiState.Success -> {
                if (s.data.items.isEmpty()) {
                    item {
                        Box(
                            Modifier.fillMaxWidth().padding(vertical = 48.dp),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                "暂无 $engineLabel bot（可前往对应管理页添加）",
                                fontSize = 13.sp,
                                color = VmColors.Muted,
                                textAlign = TextAlign.Center,
                            )
                        }
                    }
                } else {
                    item {
                        Text(
                            "共 ${s.data.items.size} 个 bot · 领地 ${s.data.residencesTotal} 个",
                            fontSize = 12.sp,
                            color = VmColors.Muted,
                            modifier = Modifier.padding(top = 4.dp, bottom = 2.dp),
                        )
                    }
                    itemsIndexed(
                        s.data.items,
                        key = { idx, it -> "$idx:${it.botId.ifBlank { it.name }}" },
                    ) { _, bot ->
                        BotStatusCard(
                            session = session,
                            isMf = isMf,
                            item = bot,
                            onUnauthorized = onUnauthorized,
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun BotStatusCard(
    session: Session,
    isMf: Boolean,
    item: BotStatusItem,
    onUnauthorized: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()

    // 「视奸→」展开态（仅 MF）：不开就不取 token / 不建 WebView；收起 = 移出组合 → onRelease destroy。
    var viewerOpen by remember(item.botId) { mutableStateOf(false) }
    var viewerUrl by remember(item.botId) { mutableStateOf<String?>(null) }
    var viewerLoading by remember(item.botId) { mutableStateOf(false) }
    var viewerErr by remember(item.botId) { mutableStateOf<String?>(null) }
    var viewerJob by remember(item.botId) { mutableStateOf<kotlinx.coroutines.Job?>(null) }

    fun toggleViewer() {
        if (viewerOpen) {
            viewerJob?.cancel()
            viewerJob = null
            viewerOpen = false
            viewerUrl = null
            viewerErr = null
            viewerLoading = false
            return
        }
        viewerJob?.cancel()
        viewerOpen = true
        viewerErr = null
        viewerUrl = null
        if (item.botId.isBlank()) {
            viewerErr = "该 bot 没有 bot_id，无法加载 3D 预览"
            return
        }
        viewerLoading = true
        viewerJob = scope.launch {
            val r = withContext(Dispatchers.IO) {
                BotManageApi.viewerToken(session.baseUrl, session.token)
            }
            if (!viewerOpen) return@launch
            viewerLoading = false
            when (r) {
                is ApiResult.Ok -> {
                    val base = ApiClient.normalizeBaseUrl(session.baseUrl).trimEnd('/')
                    val encodedBot = ApiClient.encPath(item.botId)
                    val token = r.data
                    viewerUrl = if (token.isBlank()) "$base/viewer/$encodedBot/"
                    else "$base/viewer/$encodedBot/?t=${ApiClient.enc(token)}"
                }
                is ApiResult.Err -> {
                    viewerErr = r.message
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                }
            }
        }
    }

    VmCard(padding = 12.dp, modifier = Modifier.padding(top = 8.dp)) {
        // 头部：name（大）+ bot_id（mono）+ 状态徽标
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(
                    item.name.ifBlank { item.botId.ifBlank { "—" } },
                    fontSize = 18.sp,
                    fontWeight = FontWeight.Bold,
                    color = VmColors.Ink,
                )
                Text(
                    item.botId,
                    fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace,
                    color = VmColors.Muted,
                )
                if (item.mcUsername.isNotBlank()) {
                    Text(item.mcUsername, fontSize = 11.sp, color = VmColors.Muted)
                }
            }
            val st = item.status.lowercase()
            val (stText, stFg, stBg) = when (st) {
                "online" -> Triple("在线", VmColors.Success, VmColors.SuccessBg)
                "error" -> Triple("异常", VmColors.Danger, VmColors.DangerBg)
                "starting" -> Triple("启动中", VmColors.Warning, VmColors.WarningBg)
                "offline" -> Triple("离线", VmColors.Muted, VmColors.Elev)
                else -> Triple(item.status.ifBlank { "未知" }, VmColors.Muted, VmColors.Elev)
            }
            StatusChip(stText, stFg, stBg)
        }

        Spacer(Modifier.height(8.dp))

        // 血量条 / 饱食度条（current_health / 20、current_food / 20）
        BotStatusVitalBar(
            label = "血量",
            value = item.currentHealth,
            max = 20.0,
            color = VmColors.Danger,
        )
        Spacer(Modifier.height(4.dp))
        BotStatusVitalBar(
            label = "饱食度",
            value = item.currentFood?.toDouble(),
            max = 20.0,
            color = VmColors.Warning,
        )

        Spacer(Modifier.height(8.dp))

        // 当前工作：type 徽标 + name + progress%
        Row(Modifier.fillMaxWidth().padding(vertical = 3.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("当前工作", fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.width(60.dp))
            val task = item.currentTask
            if (task == null) {
                Text("空闲", fontSize = 13.sp, color = VmColors.Muted)
            } else {
                SmallTag(taskTypeLabel(task.type), fg = VmColors.Accent, bg = VmColors.AccentSoft)
                Spacer(Modifier.width(6.dp))
                Text(
                    task.name.ifBlank { "—" },
                    fontSize = 13.sp,
                    color = VmColors.Ink,
                    modifier = Modifier.weight(1f),
                )
                if (task.progress != null) {
                    Text("${formatDecimal(task.progress)}%", fontSize = 12.sp, color = VmColors.Sec)
                }
            }
        }

        // 坐标
        Row(Modifier.fillMaxWidth().padding(vertical = 3.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("坐标", fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.width(60.dp))
            Text(botStatusCoordText(item), fontSize = 13.sp, color = VmColors.Ink, fontFamily = FontFamily.Monospace)
        }

        // 最近领地：label / owner / distance
        Row(Modifier.fillMaxWidth().padding(vertical = 3.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("最近领地", fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.width(60.dp))
            val nr = item.nearestResidence
            if (nr == null) {
                Text("—", fontSize = 13.sp, color = VmColors.Muted)
            } else {
                Text(
                    "${nr.label}（${nr.owner}${if (nr.world.isNotBlank()) " · ${nr.world}" else ""}）· ${formatDecimal(nr.distance)} 格",
                    fontSize = 13.sp,
                    color = VmColors.Ink,
                    modifier = Modifier.weight(1f),
                )
            }
        }

        // B4：MF 才有「视奸→」（viewer token → WebView）
        if (isMf) {
            Spacer(Modifier.height(6.dp))
            Text(
                if (viewerOpen) "收起视奸" else "视奸→",
                fontSize = 12.sp,
                fontWeight = FontWeight.SemiBold,
                color = VmColors.Accent,
                modifier = Modifier
                    .clip(RoundedCornerShape(99.dp))
                    .background(VmColors.AccentSoft)
                    .clickable { toggleViewer() }
                    .padding(horizontal = 12.dp, vertical = 8.dp),
            )
            if (viewerOpen) {
                Spacer(Modifier.height(6.dp))
                val u = viewerUrl
                when {
                    viewerLoading -> Text("3D 预览加载中…", fontSize = 12.sp, color = VmColors.Muted)
                    !viewerErr.isNullOrBlank() -> Text("3D 预览加载失败：$viewerErr", fontSize = 12.sp, color = VmColors.Danger)
                    u != null -> BotStatusViewerWebView(
                        url = u,
                        modifier = Modifier.fillMaxWidth().height(300.dp).clip(RoundedCornerShape(12.dp)),
                    )
                    else -> Text("3D 预览未加载", fontSize = 12.sp, color = VmColors.Muted)
                }
            }
        }
    }
}

/** 血量 / 饱食度条：条宽按 value/max 比例，右侧显示「值 / 20」。 */
@Composable
private fun BotStatusVitalBar(label: String, value: Double?, max: Double, color: Color) {
    val fraction = if (value == null) 0f else (value / max).toFloat().coerceIn(0f, 1f)
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label, fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.width(48.dp))
        Box(
            Modifier.weight(1f).height(10.dp).clip(RoundedCornerShape(5.dp)).background(VmColors.Elev)
                .border(1.dp, VmColors.Border, RoundedCornerShape(5.dp)),
        ) {
            Box(Modifier.fillMaxWidth(fraction).height(10.dp).background(color))
        }
        Text(
            if (value == null) "— / 20" else "${formatDecimal(value)} / 20",
            fontSize = 11.sp,
            color = VmColors.Sec,
            textAlign = TextAlign.End,
            modifier = Modifier.width(64.dp).padding(start = 4.dp),
        )
    }
}

private fun taskTypeLabel(type: String): String = when (type.lowercase()) {
    "logistics" -> "物流"
    "mapart" -> "地图画"
    "scan" -> "扫描"
    "manual" -> "手动"
    else -> type.ifBlank { "工作" }
}

private fun botStatusCoordText(item: BotStatusItem): String {
    val loc = item.currentLocation ?: return "—"
    return "x ${formatCoord(loc.x)} y ${formatCoord(loc.y)} z ${formatCoord(loc.z)}"
}

/** Android 系统 WebView 加载 viewer iframe 同款 URL；离开组合时 pause + destroy（同 BotDetailScreen）。 */
@Composable
private fun BotStatusViewerWebView(url: String, modifier: Modifier = Modifier) {
    AndroidView(
        modifier = modifier,
        factory = { ctx ->
            WebView(ctx).apply {
                settings.javaScriptEnabled = true
                settings.domStorageEnabled = true
                settings.mediaPlaybackRequiresUserGesture = false
                settings.useWideViewPort = true
                settings.loadWithOverviewMode = true
                webViewClient = WebViewClient()
                loadUrl(url)
            }
        },
        update = { wv -> if (wv.url != url) wv.loadUrl(url) },
        onRelease = { wv ->
            wv.onPause()
            wv.destroy()
        },
    )
}
