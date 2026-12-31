package com.vmtools.app.ui

import android.content.Context
import android.widget.Toast
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.interaction.collectIsDraggedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import com.vmtools.app.R
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.Session
import com.vmtools.app.data.TerminalHistoryResponse
import com.vmtools.app.data.TerminalLogLine
import com.vmtools.app.data.parseTerminalHistory
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.net.URLEncoder
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Bot 实时终端（优化版）：
 * - 弹性填满父布局剩余高度，彻底告别 420dp 嵌套滚动打架；
 * - 搜索栏默认折叠，把屏幕高度最大程度还给日志；
 * - 监听 Lifecycle：App 退到后台自动暂停 1.5s 轮询，回前台立即恢复（修 QA P2-4）；
 * - 保留 § 格式码 / ANSI SGR / 256 色着色、搜索高亮、乐观回显去重、50 条命令历史。
 */

private const val TERMINAL_POLL_MS = 1500L
private const val TERMINAL_MAX_LINES = 1000
private const val TERMINAL_TEXT = 0xFFF5F3EC
private const val TERMINAL_BG = 0xFF141413
private const val TERMINAL_HISTORY_PREFS = "vmtools_terminal_cmd_history"

private val TermBg = Color(TERMINAL_BG)
private val TermFg = Color(TERMINAL_TEXT)
private val TermMuted = Color(0xFF8A877D)
private val TermRed = Color(0xFFE0665A)
private val TermCyan = Color(0xFF75FFFF)
private val TermYellow = Color(0xFFC9A05C)
private val REPLACEMENT_RUN_RE = Regex("\\uFFFD{3,}")

/**
 * 折叠终端展示层中连续出现 >=3 个的 Unicode 替换字符（），避免历史日志或服务端
 * 已损毁字节刷屏；原始后端日志数据保持不变。
 */
internal fun foldReplacementChars(text: String): String {
    if (!text.contains('\uFFFD')) return text
    return REPLACEMENT_RUN_RE.replace(text) { m -> "[?×${m.value.length}]" }
}

private val ANSI16 = listOf(
    Color(0xFF141413), Color(0xFFE0665A), Color(0xFF7FB08A), Color(0xFFC9A05C),
    Color(0xFF7C8B7E), Color(0xFFB5564A), Color(0xFFB89B3E), Color(0xFFE8E8E8),
    Color(0xFF555555), Color(0xFFFF7875), Color(0xFF7CFF9B), Color(0xFFFFE066),
    Color(0xFF69A7FF), Color(0xFFFF75FF), Color(0xFF75FFFF), Color(0xFFFFFFFF),
)

private data class TerminalDisplayLine(
    val key: String,
    val stream: String,
    val content: String,
    val createdAt: String,
    val localEcho: Boolean = false,
)

private data class LocalEcho(val id: Long, val text: String)

private data class TermStyle(
    val fg: Color? = null,
    val bg: Color? = null,
    val bold: Boolean = false,
    val italic: Boolean = false,
    val underline: Boolean = false,
    val strike: Boolean = false,
)

@Composable
fun BotTerminalPane(
    session: Session,
    instanceId: String,
    onUnauthorized: (String) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    key(instanceId) {
        BotTerminalPaneBody(
            session = session,
            instanceId = instanceId,
            onUnauthorized = onUnauthorized,
            modifier = modifier,
        )
    }
}

@Composable
private fun BotTerminalPaneBody(
    session: Session,
    instanceId: String,
    onUnauthorized: (String) -> Unit,
    modifier: Modifier,
) {
    val ctx = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val scope = rememberCoroutineScope()
    val listState = rememberLazyListState()

    var appInForeground by remember { mutableStateOf(lifecycleOwner.lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) }
    var resumeTick by remember { mutableStateOf(0) }
    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_START -> {
                    appInForeground = true
                    resumeTick += 1
                }
                Lifecycle.Event.ON_STOP -> appInForeground = false
                else -> Unit
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }

    var lines by remember { mutableStateOf<List<TerminalLogLine>>(emptyList()) }
    var lastSeq by remember { mutableStateOf(0) }
    var localEchoes by remember { mutableStateOf<List<LocalEcho>>(emptyList()) }
    var echoId by remember { mutableStateOf(0L) }
    var initialLoading by remember { mutableStateOf(true) }
    var loadError by remember { mutableStateOf<String?>(null) }
    var connected by remember { mutableStateOf(true) }
    var reloadKey by remember { mutableStateOf(0) }

    var autoScroll by remember { mutableStateOf(true) }
    var showJumpToBottom by remember { mutableStateOf(false) }
    var fontSize by remember { mutableStateOf(12f) }

    var showSearch by remember { mutableStateOf(false) }
    var showMoreMenu by remember { mutableStateOf(false) }
    var query by remember { mutableStateOf("") }
    var matchIndex by remember { mutableStateOf(0) }

    var input by remember { mutableStateOf("") }
    var sending by remember { mutableStateOf(false) }
    var sendError by remember { mutableStateOf<String?>(null) }
    var showClearConfirm by remember { mutableStateOf(false) }

    var history by remember { mutableStateOf<List<String>>(emptyList()) }
    var historyIndex by remember { mutableStateOf(-1) }

    LaunchedEffect(instanceId) {
        history = loadCommandHistory(ctx, instanceId)
    }

    val displayLines = remember(lines, localEchoes) {
        lines.map { TerminalDisplayLine("s-${it.seq}", it.stream, it.content, it.createdAt) } +
            localEchoes.map { TerminalDisplayLine("e-${it.id}", "stdin", "> ${it.text}", "", localEcho = true) }
    }

    val matches = remember(query, displayLines) {
        val q = query.trim()
        if (q.isEmpty()) emptyList()
        else displayLines.indices.filter { displayLines[it].content.contains(q, ignoreCase = true) }
    }
    LaunchedEffect(query) { matchIndex = 0 }

    // 仅在前台时轮询，退后台自动暂停（省电省流量；ON_START 增量补拉不丢滚动历史）。
    LaunchedEffect(reloadKey, instanceId, resumeTick, appInForeground) {
        if (!appInForeground) return@LaunchedEffect
        val incremental = lines.isNotEmpty() && lastSeq > 0
        if (!incremental) initialLoading = true
        loadError = null
        val first = withContext(Dispatchers.IO) {
            fetchTerminalHistory(session.baseUrl, session.token, instanceId, 500, if (incremental) lastSeq else null)
        }
        when (first) {
            is ApiResult.Ok -> {
                val sorted = first.data.items.sortedBy { it.seq }
                if (incremental) {
                    val fresh = sorted.filter { it.seq > lastSeq }
                    if (fresh.isNotEmpty()) {
                        localEchoes = consumeLocalEchoes(localEchoes, fresh)
                        lines = (lines + fresh).takeLast(TERMINAL_MAX_LINES)
                        lastSeq = maxOf(lastSeq, fresh.maxOf { it.seq })
                    }
                } else {
                    localEchoes = consumeLocalEchoes(localEchoes, sorted)
                    lines = sorted.takeLast(TERMINAL_MAX_LINES)
                    lastSeq = maxOf(first.data.lastSeq, sorted.lastOrNull()?.seq ?: 0)
                }
                initialLoading = false
                connected = true
                while (true) {
                    delay(TERMINAL_POLL_MS)
                    when (val r = withContext(Dispatchers.IO) {
                        fetchTerminalHistory(session.baseUrl, session.token, instanceId, 500, lastSeq)
                    }) {
                        is ApiResult.Ok -> {
                            connected = true
                            val fresh = r.data.items.sortedBy { it.seq }.filter { it.seq > lastSeq }
                            if (fresh.isNotEmpty()) {
                                localEchoes = consumeLocalEchoes(localEchoes, fresh)
                                lines = (lines + fresh).takeLast(TERMINAL_MAX_LINES)
                                lastSeq = maxOf(lastSeq, fresh.maxOf { it.seq })
                            }
                        }
                        is ApiResult.Err -> {
                            connected = false
                            if (r.code == 401) {
                                onUnauthorized("登录已过期，请重新登录")
                                break
                            }
                        }
                    }
                }
            }
            is ApiResult.Err -> {
                initialLoading = false
                connected = false
                loadError = first.message
                if (first.code == 401) onUnauthorized("登录已过期，请重新登录")
            }
        }
    }

    LaunchedEffect(displayLines.lastOrNull()?.key) {
        if (autoScroll && displayLines.isNotEmpty()) {
            listState.scrollToItem(displayLines.lastIndex)
        }
    }

    val isDragged by listState.interactionSource.collectIsDraggedAsState()
    LaunchedEffect(isDragged) {
        if (isDragged) {
            snapshotFlow { listState.layoutInfo.visibleItemsInfo.lastOrNull()?.index to listState.layoutInfo.totalItemsCount }
                .collect { (last, total) ->
                    if (total > 0 && last != null && last < total - 1) {
                        autoScroll = false
                        showJumpToBottom = true
                    }
                }
        }
    }
    LaunchedEffect(listState) {
        snapshotFlow { listState.isScrollInProgress }.collect { scrolling ->
            if (!scrolling) {
                val info = listState.layoutInfo
                val last = info.visibleItemsInfo.lastOrNull()?.index ?: -1
                val atBottom = info.totalItemsCount == 0 || last >= info.totalItemsCount - 1
                if (atBottom) {
                    showJumpToBottom = false
                } else if (!autoScroll) {
                    showJumpToBottom = true
                } else if (info.totalItemsCount > 0 && last >= 0) {
                    autoScroll = false
                    showJumpToBottom = true
                }
            }
        }
    }

    val doSend: () -> Unit = {
        val text = input.trim()
        if (text.isNotEmpty() && !sending) {
            sending = true
            sendError = null
            echoId += 1
            val echo = LocalEcho(echoId, text)
            localEchoes = localEchoes + echo
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.terminalInput(session.baseUrl, session.token, instanceId, text, appendNewline = true)
                }
                sending = false
                when (r) {
                    is ApiResult.Ok -> {
                        if (input.trim() == text) input = ""
                        val updated = (listOf(text) + history.filter { it != text }).take(50)
                        history = updated
                        historyIndex = -1
                        saveCommandHistory(ctx, instanceId, updated)
                        reloadKey += 1
                    }
                    is ApiResult.Err -> {
                        localEchoes = localEchoes.filter { it.id != echo.id }
                        sendError = r.message
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    }
                }
            }
        }
    }

    fun jumpToMatch(to: Int) {
        if (matches.isEmpty()) return
        val i = ((to % matches.size) + matches.size) % matches.size
        matchIndex = i
        scope.launch { listState.animateScrollToItem(matches[i]) }
    }

    // v0.4.0 C5：历史上下键循环最近 50 条命令历史（history[0] 为最新）。
    fun historyPrev() {
        if (history.isEmpty()) return
        historyIndex = if (historyIndex < 0) 0 else (historyIndex + 1) % history.size
        input = history[historyIndex]
    }

    fun historyNext() {
        if (history.isEmpty()) return
        historyIndex = if (historyIndex <= 0) history.lastIndex else historyIndex - 1
        input = history[historyIndex]
    }

    // v0.4.0 C1：导出当前屏幕终端日志 → filesDir/downloads/vmtools-terminal-*.txt（IO 线程执行）
    fun exportTerminalLogs() {
        val snapshot = displayLines.toList()
        scope.launch {
            val res = withContext(Dispatchers.IO) {
                runCatching {
                    val dir = File(ctx.filesDir, "downloads")
                    if (!dir.exists()) dir.mkdirs()
                    val now = Date()
                    val stamp = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(now)
                    val safeId = instanceId.replace(Regex("[^a-zA-Z0-9_-]"), "_")
                    val file = File(dir, "vmtools-terminal-$safeId-$stamp.txt")
                    val clock = SimpleDateFormat("HH:mm:ss", Locale.US)
                    val body = snapshot.joinToString("\n") { d ->
                        val t = if (d.localEcho) clock.format(now) else formatClockTime(d.createdAt)
                        "[$t] [${d.stream.ifBlank { "-" }}] ${d.content}"
                    }
                    file.writeText(if (body.isEmpty()) body else body + "\n", Charsets.UTF_8)
                    file.absolutePath
                }
            }
            res.onSuccess { Toast.makeText(ctx, "日志已导出：$it", Toast.LENGTH_LONG).show() }
                .onFailure { e -> Toast.makeText(ctx, "导出日志失败：${e.message ?: "未知错误"}", Toast.LENGTH_SHORT).show() }
        }
    }

    Column(modifier = modifier.fillMaxSize().imePadding()) {
        // ── 极简顶部工具条（状态 + 搜索 + ⋯ 收纳次要工具） ──
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val statusColor = when {
                !initialLoading && connected && appInForeground -> VmColors.Success
                initialLoading || !appInForeground -> VmColors.Muted
                else -> VmColors.Danger
            }
            val statusText = when {
                initialLoading -> "连接中"
                !appInForeground -> "已暂停"
                connected -> "实时"
                else -> "已断开"
            }
            StatusChip("${displayLines.size}行 · $statusText", statusColor, statusColor.copy(alpha = 0.12f))
            Spacer(Modifier.weight(1f))
            TermActionChip(
                text = if (showSearch) "收起搜索" else "搜索",
                onClick = {
                    showSearch = !showSearch
                    if (!showSearch) query = ""
                },
                selected = showSearch || query.isNotBlank(),
            )
            Box {
                Box(
                    Modifier
                        .size(30.dp)
                        .clip(RoundedCornerShape(8.dp))
                        .background(VmColors.Elev)
                        .border(1.dp, VmColors.Border, RoundedCornerShape(8.dp))
                        .clickable { showMoreMenu = true },
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_more_vert),
                        contentDescription = "终端工具",
                        tint = VmColors.Sec,
                        modifier = Modifier.size(16.dp),
                    )
                }
                DropdownMenu(expanded = showMoreMenu, onDismissRequest = { showMoreMenu = false }) {
                    DropdownMenuItem(
                        text = { Text(if (autoScroll) "关闭自动滚底" else "开启自动滚底") },
                        onClick = {
                            showMoreMenu = false
                            autoScroll = !autoScroll
                            if (autoScroll && displayLines.isNotEmpty()) {
                                showJumpToBottom = false
                                scope.launch { listState.scrollToItem(displayLines.lastIndex) }
                            }
                        },
                    )
                    DropdownMenuItem(
                        text = { Text("重载历史日志") },
                        onClick = {
                            showMoreMenu = false
                            // 清空本地游标强制下一次 effect 走全量拉取（仅自增 reloadKey 会被 incremental 复用旧 lastSeq）
                            lines = emptyList()
                            localEchoes = emptyList()
                            lastSeq = 0
                            reloadKey += 1
                        },
                    )
                    DropdownMenuItem(
                        text = { Text("导出终端日志") },
                        onClick = { showMoreMenu = false; exportTerminalLogs() },
                    )
                    DropdownMenuItem(
                        text = { Text("增大字号（${fontSize.toInt()}sp）") },
                        enabled = fontSize < 20f,
                        onClick = { fontSize = (fontSize + 1f).coerceAtMost(20f) },
                    )
                    DropdownMenuItem(
                        text = { Text("减小字号（${fontSize.toInt()}sp）") },
                        enabled = fontSize > 9f,
                        onClick = { fontSize = (fontSize - 1f).coerceAtLeast(9f) },
                    )
                    DropdownMenuItem(
                        text = { Text("清屏（仅本机）", color = VmColors.Danger) },
                        onClick = { showMoreMenu = false; showClearConfirm = true },
                    )
                }
            }
        }

        // 可折叠搜索条
        AnimatedVisibility(visible = showSearch) {
            Row(
                Modifier.fillMaxWidth().padding(top = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                OutlinedTextField(
                    value = query,
                    onValueChange = { query = it },
                    placeholder = { Text("搜索终端输出", fontSize = 12.sp, color = VmColors.Muted) },
                    singleLine = true,
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(12.dp),
                    colors = vmTextFieldColors(),
                )
                TermActionChip("↑", onClick = { jumpToMatch(matchIndex - 1) }, enabled = matches.isNotEmpty())
                TermActionChip("↓", onClick = { jumpToMatch(matchIndex + 1) }, enabled = matches.isNotEmpty())
                if (query.isNotBlank()) {
                    Text(
                        if (matches.isEmpty()) "0/0" else "${matchIndex.coerceIn(0, matches.lastIndex) + 1}/${matches.size}",
                        fontSize = 11.sp,
                        color = VmColors.Muted,
                    )
                }
            }
        }

        if (loadError != null && !initialLoading && lines.isNotEmpty()) {
            VmNoticeBanner(
                text = "刷新失败：$loadError（已显示旧内容）",
                tone = NoticeTone.Danger,
                modifier = Modifier.padding(top = 6.dp),
            )
        }

        // ── 黑底终端输出区（弹性占满全部剩余高度） ──
        Spacer(Modifier.height(6.dp))
        Box(
            Modifier
                .fillMaxWidth()
                .weight(1f)
                .clip(RoundedCornerShape(16.dp))
                .background(TermBg),
        ) {
            when {
                initialLoading -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Text("终端历史加载中…", fontSize = 12.sp, color = TermMuted)
                }
                loadError != null && lines.isEmpty() -> Column(
                    Modifier.fillMaxSize(),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.Center,
                ) {
                    Text("终端历史加载失败：$loadError", fontSize = 12.sp, color = TermRed)
                    Spacer(Modifier.height(8.dp))
                    SoftPillButton("重试", onClick = { reloadKey += 1 }, fg = VmColors.White, bg = VmColors.Accent)
                }
                displayLines.isEmpty() -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Text("暂无终端输出", fontSize = 12.sp, color = TermMuted)
                }
                else -> LazyColumn(
                    state = listState,
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 8.dp),
                    verticalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    itemsIndexed(displayLines, key = { _, d -> d.key }) { _, d ->
                        TerminalLineRow(d, fontSize, query)
                    }
                }
            }

            if (showJumpToBottom && displayLines.isNotEmpty()) {
                Box(
                    Modifier
                        .align(Alignment.BottomEnd)
                        .padding(10.dp)
                        .clip(RoundedCornerShape(99.dp))
                        .background(VmColors.Accent)
                        .clickable {
                            autoScroll = true
                            showJumpToBottom = false
                            scope.launch { listState.scrollToItem(displayLines.lastIndex) }
                        }
                        .padding(horizontal = 12.dp, vertical = 7.dp),
                ) {
                    Text("↓ 回到底部", fontSize = 12.sp, color = VmColors.White, fontWeight = FontWeight.SemiBold)
                }
            }
        }

        // ── 最近命令快捷条（紧凑单行：↑/↓ 循环 + 历史胶囊） ──
        if (history.isNotEmpty()) {
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 6.dp),
                horizontalArrangement = Arrangement.spacedBy(5.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                TermActionChip("↑", onClick = { historyPrev() })
                TermActionChip("↓", onClick = { historyNext() })
                history.take(10).forEach { cmd ->
                    TermActionChip(cmd, onClick = { input = cmd; historyIndex = -1 })
                }
            }
        }

        // ── 固定底部输入栏 ──
        Row(
            Modifier.fillMaxWidth().padding(top = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            OutlinedTextField(
                value = input,
                onValueChange = { input = it; historyIndex = -1 },
                placeholder = { Text("消息或 /命令", fontSize = 13.sp, color = VmColors.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                singleLine = true,
                modifier = Modifier.weight(1f),
                shape = RoundedCornerShape(14.dp),
                colors = vmTextFieldColors(),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                keyboardActions = KeyboardActions(onSend = { doSend() }),
            )
            Spacer(Modifier.width(6.dp))
            PillButton(
                text = if (sending) "发送中" else "发送",
                onClick = doSend,
                bg = VmColors.Accent,
                fg = VmColors.White,
                enabled = !sending && input.isNotBlank(),
                fontSize = 13,
                verticalPadding = 12.dp,
                horizontalPadding = 16.dp,
            )
        }
        if (!sendError.isNullOrBlank()) {
            Text(
                "发送失败：$sendError（输入已保留）",
                fontSize = 11.sp,
                color = VmColors.Danger,
                modifier = Modifier.padding(top = 4.dp),
            )
        }
    }

    if (showClearConfirm) {
        AlertDialog(
            onDismissRequest = { showClearConfirm = false },
            title = { Text("确认清屏？") },
            text = { Text("只清除本机当前屏幕上的终端显示，不会删除服务器上的终端历史。") },
            confirmButton = {
                TextButton(onClick = {
                    showClearConfirm = false
                    lines = emptyList()
                    localEchoes = emptyList()
                }) { Text("确认清屏", color = VmColors.Danger) }
            },
            dismissButton = { TextButton(onClick = { showClearConfirm = false }) { Text("取消") } },
        )
    }
}

private val CHAT_BOT_PREFIX_REGEX = Regex("""^\[chat]\[[^]]+]\s*""")

/** 剥离历史或 Swarm 模式留下的 `[chat][bot-id] ` 路由前缀，避免误以为非 Bot 消息是 Bot 发送。 */
private fun cleanTerminalContent(content: String): String =
    content.replaceFirst(CHAT_BOT_PREFIX_REGEX, "")

@Composable
private fun TerminalLineRow(d: TerminalDisplayLine, fontSize: Float, query: String) {
    val annotated = remember(d.content, d.stream, d.createdAt, d.localEcho, query) {
        val streamLower = d.stream.lowercase()
        val isStdout = streamLower == "stdout" || streamLower.isBlank()
        val cleanContent = if (d.localEcho) d.content else cleanTerminalContent(d.content)
        val base = buildAnnotatedString {
            withStyle(SpanStyle(color = TermMuted)) {
                append("[")
                append(if (d.localEcho) "刚刚" else formatClockTime(d.createdAt))
                append("] ")
            }
            // 仅保留 stderr / stdin / system 等非 stdout 标签，隐藏冗余 [stdout] 节省手机端行宽
            if (!isStdout) {
                withStyle(SpanStyle(color = streamColor(d.stream))) {
                    append("[")
                    append(d.stream)
                    append("] ")
                }
            }
            if (d.localEcho) {
                withStyle(SpanStyle(color = TermCyan)) { append(cleanContent) }
            } else {
                // stdout 正文默认使用亮前景色，避免无颜色码的群聊/系统消息发灰难读
                val bodyFg = if (isStdout) TermFg else streamColor(d.stream)
                append(buildTerminalAnnotatedString(cleanContent, bodyFg))
            }
        }
        highlightQuery(base, query)
    }
    Text(
        annotated,
        fontFamily = FontFamily.Monospace,
        fontSize = fontSize.sp,
        lineHeight = (fontSize * 1.35f).sp,
        color = TermFg,
        modifier = Modifier.fillMaxWidth().padding(vertical = 1.dp),
    )
}

private fun streamColor(stream: String): Color = when (stream.lowercase()) {
    "stderr" -> TermRed
    "stdin" -> TermCyan
    "system" -> TermYellow
    else -> TermMuted
}

private fun highlightQuery(base: AnnotatedString, query: String): AnnotatedString {
    val q = query.trim()
    if (q.isEmpty()) return base
    val text = base.text
    return buildAnnotatedString {
        append(base)
        var i = text.indexOf(q, 0, ignoreCase = true)
        while (i >= 0) {
            addStyle(SpanStyle(background = Color(0xFFF2C94C), color = Color(0xFF141413)), i, i + q.length)
            i = text.indexOf(q, i + q.length, ignoreCase = true)
        }
    }
}

private fun buildTerminalAnnotatedString(text: String, defaultFg: Color = TermFg): AnnotatedString {
    val safeText = foldReplacementChars(text)
    val out = AnnotatedString.Builder()
    var style = TermStyle()
    val chunk = StringBuilder()

    fun flush() {
        if (chunk.isEmpty()) return
        val decorations = ArrayList<TextDecoration>()
        if (style.underline) decorations.add(TextDecoration.Underline)
        if (style.strike) decorations.add(TextDecoration.LineThrough)
        val span = SpanStyle(
            color = style.fg ?: defaultFg,
            background = style.bg ?: Color.Transparent,
            fontWeight = if (style.bold) FontWeight.Bold else null,
            fontStyle = if (style.italic) FontStyle.Italic else null,
            textDecoration = if (decorations.isEmpty()) null else TextDecoration.combine(decorations),
        )
        out.pushStyle(span)
        out.append(chunk.toString())
        out.pop()
        chunk.clear()
    }

    var i = 0
    while (i < safeText.length) {
        val c = safeText[i]
        if (c == '\u00A7' && i + 1 < safeText.length) {
            flush()
            style = applyMcFormat(style, safeText[i + 1])
            i += 2
            continue
        }
        if (c == '\u001B' && i + 1 < safeText.length && safeText[i + 1] == '[') {
            var j = i + 2
            while (j < safeText.length && safeText[j] !in '@'..'~') j++
            if (j < safeText.length) {
                flush()
                if (safeText[j] == 'm') style = applyAnsiSgr(style, safeText.substring(i + 2, j))
                i = j + 1
                continue
            }
            i = safeText.length
            continue
        }
        chunk.append(c)
        i++
    }
    flush()
    return out.toAnnotatedString()
}

private fun applyMcFormat(st: TermStyle, raw: Char): TermStyle = when (raw.lowercaseChar()) {
    '0' -> st.copy(fg = ANSI16[0])
    '1' -> st.copy(fg = ANSI16[4])
    '2' -> st.copy(fg = ANSI16[2])
    '3' -> st.copy(fg = ANSI16[6])
    '4' -> st.copy(fg = ANSI16[1])
    '5' -> st.copy(fg = ANSI16[5])
    '6' -> st.copy(fg = ANSI16[3])
    '7' -> st.copy(fg = ANSI16[7])
    '8' -> st.copy(fg = ANSI16[8])
    '9' -> st.copy(fg = ANSI16[12])
    'a' -> st.copy(fg = ANSI16[10])
    'b' -> st.copy(fg = ANSI16[14])
    'c' -> st.copy(fg = ANSI16[9])
    'd' -> st.copy(fg = ANSI16[13])
    'e' -> st.copy(fg = ANSI16[11])
    'f' -> st.copy(fg = ANSI16[15])
    'l' -> st.copy(bold = true)
    'm' -> st.copy(strike = true)
    'n' -> st.copy(underline = true)
    'o' -> st.copy(italic = true)
    'r' -> TermStyle()
    else -> st
}

private fun applyAnsiSgr(st: TermStyle, params: String): TermStyle {
    if (params.isBlank()) return TermStyle()
    val parts = params.split(';')
    var s = st
    var i = 0
    while (i < parts.size) {
        val n = parts[i].toIntOrNull() ?: 0
        when {
            n == 0 -> s = TermStyle()
            n == 1 -> s = s.copy(bold = true)
            n == 3 -> s = s.copy(italic = true)
            n == 4 -> s = s.copy(underline = true)
            n == 9 -> s = s.copy(strike = true)
            n == 22 -> s = s.copy(bold = false)
            n == 23 -> s = s.copy(italic = false)
            n == 24 -> s = s.copy(underline = false)
            n == 29 -> s = s.copy(strike = false)
            n in 30..37 -> s = s.copy(fg = ANSI16[n - 30])
            n == 39 -> s = s.copy(fg = null)
            n in 40..47 -> s = s.copy(bg = ANSI16[n - 40])
            n == 49 -> s = s.copy(bg = null)
            n in 90..97 -> s = s.copy(fg = ANSI16[8 + n - 90])
            n in 100..107 -> s = s.copy(bg = ANSI16[8 + n - 100])
            n == 38 || n == 48 -> {
                val mode = parts.getOrNull(i + 1)?.toIntOrNull()
                if (mode == 5) {
                    val v = parts.getOrNull(i + 2)?.toIntOrNull() ?: 0
                    s = if (n == 38) s.copy(fg = ansi256Color(v)) else s.copy(bg = ansi256Color(v))
                    i += 2
                } else if (mode == 2) {
                    val r = parts.getOrNull(i + 2)?.toIntOrNull() ?: 0
                    val g = parts.getOrNull(i + 3)?.toIntOrNull() ?: 0
                    val b = parts.getOrNull(i + 4)?.toIntOrNull() ?: 0
                    val c = Color(r.coerceIn(0, 255), g.coerceIn(0, 255), b.coerceIn(0, 255))
                    s = if (n == 38) s.copy(fg = c) else s.copy(bg = c)
                    i += 4
                }
            }
        }
        i++
    }
    return s
}

private fun ansi256Color(v: Int): Color {
    val n = v.coerceIn(0, 255)
    if (n < 16) return ANSI16[n]
    if (n < 232) {
        val c = n - 16
        val levels = intArrayOf(0, 95, 135, 175, 215, 255)
        return Color(levels[c / 36], levels[(c % 36) / 6], levels[c % 6])
    }
    val g = 8 + (n - 232) * 10
    return Color(g, g, g)
}

private fun fetchTerminalHistory(
    baseUrl: String,
    token: String,
    instanceId: String,
    tail: Int,
    afterSeq: Int?,
): ApiResult<TerminalHistoryResponse> {
    val enc = URLEncoder.encode(instanceId, "UTF-8")
    val path = buildString {
        append("/api/mcc/instances/").append(enc).append("/terminal/history?tail=").append(tail)
        if (afterSeq != null) append("&after_seq=").append(afterSeq)
    }
    return when (val r = ApiClient.request("GET", baseUrl, path, null, token)) {
        is ApiResult.Err -> r
        is ApiResult.Ok -> try {
            ApiResult.Ok(parseTerminalHistory(r.data))
        } catch (e: Exception) {
            ApiResult.Err("数据解析失败：${e.message ?: "返回格式不对"}")
        }
    }
}

private fun consumeLocalEchoes(echoes: List<LocalEcho>, incoming: List<TerminalLogLine>): List<LocalEcho> {
    if (echoes.isEmpty()) return echoes
    val remain = echoes.toMutableList()
    for (line in incoming) {
        if (line.stream != "stdin") continue
        val text = line.content.trim().removePrefix(">").trim()
        val idx = remain.indexOfFirst { it.text == text }
        if (idx >= 0) remain.removeAt(idx)
    }
    return remain
}

private fun historyKey(instanceId: String): String = "h_$instanceId"

/** 服务器登录/注册/改密类命令可能携带明文口令，禁止落盘到 SharedPreferences。 */
private val SENSITIVE_COMMAND_RE = Regex(
    "^/(?:login|l|register|reg|changepassword|changepass|password|email|setemail|2fa|auth|verify)(?:\\s|$)",
    RegexOption.IGNORE_CASE,
)

private fun isSensitiveCommand(cmd: String): Boolean = SENSITIVE_COMMAND_RE.containsMatchIn(cmd.trim())

private fun loadCommandHistory(context: Context, instanceId: String): List<String> {
    val raw = context.getSharedPreferences(TERMINAL_HISTORY_PREFS, Context.MODE_PRIVATE)
        .getString(historyKey(instanceId), "") ?: ""
    if (raw.isBlank()) return emptyList()
    return raw.split('\n').map { it.trim() }.filter { it.isNotEmpty() && !isSensitiveCommand(it) }.take(50)
}

private fun saveCommandHistory(context: Context, instanceId: String, commands: List<String>) {
    val safe = commands.map { it.trim() }.filter { it.isNotEmpty() && !isSensitiveCommand(it) }.take(50)
    context.getSharedPreferences(TERMINAL_HISTORY_PREFS, Context.MODE_PRIVATE).edit()
        .putString(historyKey(instanceId), safe.joinToString("\n"))
        .apply()
}

@Composable
private fun TermActionChip(
    text: String,
    onClick: () -> Unit,
    selected: Boolean = false,
    enabled: Boolean = true,
) {
    val shape = RoundedCornerShape(99.dp)
    Box(
        Modifier
            .heightIn(min = 32.dp)
            .clip(shape)
            .background(if (selected) VmColors.AccentSoft else VmColors.Elev)
            .border(1.dp, if (selected) VmColors.Accent.copy(alpha = 0.5f) else VmColors.Border, shape)
            .clickable(enabled = enabled, onClick = onClick)
            .padding(horizontal = 10.dp, vertical = 5.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text,
            fontSize = 11.sp,
            color = if (!enabled) VmColors.Muted.copy(alpha = 0.5f) else if (selected) VmColors.AccentDeep else VmColors.Sec,
            fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
            maxLines = 1,
        )
    }
}
