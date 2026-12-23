package com.vmtools.app.ui

import android.content.Context
import android.widget.Toast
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
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import java.io.File
import java.net.URLEncoder
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * v0.3.0 · Bot 实时终端（C1–C9）。
 *
 * 与网页 MccWebTerminal 的功能等价、按手机习惯重排：
 * - 黑底 #141413 + 浅字 #F5F3EC + 等宽字体（C1）；
 * - 首拉 tail=500，之后 1.5s 一次 after_seq=<maxSeq> 增量轮询（C2，非 Socket.IO 推送）；
 * - 手指拖动滚动（LazyColumn 自带），默认自动吸底；上滑离底 → 暂停跟随 + 「↓ 回到底部」（C3）；
 * - 输入框 + 发送 → POST /api/mcc/instances/{id}/terminal/input（C4，本地乐观回显 + 去重）；
 * - § 格式码 / ANSI SGR 解析为 AnnotatedString 着色（C5，不显示原码、不崩溃）；
 * - 工具行：搜索（高亮 + 上/下一个）、自动滚动开关、清屏、重载、字号 −/+、行数、连接状态（C6）；
 * - 命令历史：每实例 SharedPreferences 最多 50 条，chips 点即填回输入框（C7）；
 * - 轮询由 LaunchedEffect 承载：离开终端 tab / 详情页即随组合销毁自动取消（C8）。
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

/** xterm 主题的 16 色板（与网页 MccWebTerminal / xterm theme 同源）。 */
private val ANSI16 = listOf(
    Color(0xFF141413), Color(0xFFE0665A), Color(0xFF7FB08A), Color(0xFFC9A05C),
    Color(0xFF7C8B7E), Color(0xFFB5564A), Color(0xFFB89B3E), Color(0xFFE8E8E8),
    Color(0xFF555555), Color(0xFFFF7875), Color(0xFF7CFF9B), Color(0xFFFFE066),
    Color(0xFF69A7FF), Color(0xFFFF75FF), Color(0xFF75FFFF), Color(0xFFFFFFFF),
)

/** 一条要显示的终端行（服务器历史行或本地乐观回显行）。 */
private data class TerminalDisplayLine(
    val key: String,
    val stream: String,
    val content: String,
    val createdAt: String,
    val localEcho: Boolean = false,
)

private data class LocalEcho(val id: Long, val text: String)

/** 终端文本样式（ANSI / § 码解析过程中的可变状态）。 */
private data class TermStyle(
    val fg: Color? = null,
    val bg: Color? = null,
    val bold: Boolean = false,
    val italic: Boolean = false,
    val underline: Boolean = false,
    val strike: Boolean = false,
)

/**
 * 实时终端组件入口。
 *
 * 调用方（BotDetailScreen）只在「终端」tab 选中时组合本组件；切到其它 tab 或退出详情页时
 * 本组件被移出组合 → LaunchedEffect 自动取消 → 轮询停止（C8）。
 */
@Composable
fun BotTerminalPane(
    session: Session,
    instanceId: String,
    onUnauthorized: (String) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    // 以 instanceId 为 key：切换实例时重置所有本地状态（滚动位置 / 搜索 / 字号 / 输入草稿）。
    key(instanceId) {
        BotTerminalPaneBody(session, instanceId, onUnauthorized, modifier)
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
    val scope = rememberCoroutineScope()
    val listState = rememberLazyListState()

    // C3：前后台感知 —— ON_STOP 暂停轮询（appActive=false 时循环只 delay 不请求），
    // ON_START 恢复并把 resumeTick+1 让轮询 LaunchedEffect 立即重启补拉一次。
    val lifecycleOwner = LocalLifecycleOwner.current
    var appActive by remember { mutableStateOf(lifecycleOwner.lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) }
    var resumeTick by remember { mutableStateOf(0) }
    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_STOP -> appActive = false
                Lifecycle.Event.ON_START -> {
                    appActive = true
                    resumeTick += 1
                }
                else -> {}
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }

    // 服务器返回的终端行（seq 升序）。
    var lines by remember { mutableStateOf<List<TerminalLogLine>>(emptyList()) }
    var lastSeq by remember { mutableStateOf(0) }
    // 本地乐观回显（发送成功先上屏，服务器 stdin 回显到达后按文本匹配去重）。
    var localEchoes by remember { mutableStateOf<List<LocalEcho>>(emptyList()) }
    var echoId by remember { mutableStateOf(0L) }
    var initialLoading by remember { mutableStateOf(true) }
    var loadError by remember { mutableStateOf<String?>(null) }
    var connected by remember { mutableStateOf(true) }
    var reloadKey by remember { mutableStateOf(0) }

    var autoScroll by remember { mutableStateOf(true) }
    var showJumpToBottom by remember { mutableStateOf(false) }
    var fontSize by remember { mutableStateOf(12f) }

    var query by remember { mutableStateOf("") }
    var matchIndex by remember { mutableStateOf(0) }

    var input by remember { mutableStateOf("") }
    var sending by remember { mutableStateOf(false) }
    var sendError by remember { mutableStateOf<String?>(null) }
    var showClearConfirm by remember { mutableStateOf(false) }

    var history by remember { mutableStateOf<List<String>>(emptyList()) }
    var historyIndex by remember { mutableStateOf(-1) }

    // 命令历史：每实例独立存 SharedPreferences，最多 50 条（C7）。
    LaunchedEffect(instanceId) {
        history = loadCommandHistory(ctx, instanceId)
    }

    val displayLines = remember(lines, localEchoes) {
        lines.map { TerminalDisplayLine("s-${it.seq}", it.stream, it.content, it.createdAt) } +
            localEchoes.map { TerminalDisplayLine("e-${it.id}", "stdin", "> ${it.text}", "", localEcho = true) }
    }

    // 搜索匹配（C6：匹配高亮 + 上/下一个）。
    val matches = remember(query, displayLines) {
        val q = query.trim()
        if (q.isEmpty()) emptyList() else displayLines.indices.filter { displayLines[it].content.contains(q, ignoreCase = true) }
    }
    LaunchedEffect(query) { matchIndex = 0 }

    // ── C2：首拉 tail=500，之后每 1500ms 用 after_seq=lastSeq 增量轮询（只追加 seq > lastSeq 的行） ──
    LaunchedEffect(reloadKey, instanceId, resumeTick) {
        if (lines.isEmpty()) initialLoading = true
        loadError = null
        when (val first = withContext(Dispatchers.IO) {
            fetchTerminalHistory(session.baseUrl, session.token, instanceId, 500, null)
        }) {
            is ApiResult.Ok -> {
                val sorted = first.data.items.sortedBy { it.seq }
                // QA P2-1：首拉/重载同样要对本地乐观回显去重（server stdin 回显通常已在这批里）。
                localEchoes = consumeLocalEchoes(localEchoes, sorted)
                lines = sorted.takeLast(TERMINAL_MAX_LINES)
                lastSeq = maxOf(first.data.lastSeq, sorted.lastOrNull()?.seq ?: 0)
                initialLoading = false
                connected = true
                while (true) {
                    delay(TERMINAL_POLL_MS)
                    if (!appActive) continue // C3：退后台不轮询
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
                            if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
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

    // 新行到达且自动滚动开启 → 滚到底部（C3）。
    // QA P2-2：用最后一行 key 作为 key（size 到 1000 上限后不再变化，旧写法会停滚）。
    LaunchedEffect(displayLines.lastOrNull()?.key) {
        if (autoScroll && displayLines.isNotEmpty()) {
            listState.scrollToItem(displayLines.lastIndex)
        }
    }

    // 用户拖动滚动检测：离开底部 → 暂停自动滚动 + 显示「回到底部」（C3）。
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
    // 惯性滚动/松手之后也判定一次：不在底部则保持暂停状态，回到底部则恢复跟随。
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
                    // 用户上滑离开底部：暂停自动滚动并露出「回到底部」按钮
                    autoScroll = false
                    showJumpToBottom = true
                }
            }
        }
    }

    // C4：发送输入（/ 开头 = 服务器命令，其余 = 游戏聊天；后端 write_stdin 已按此分流）。
    val doSend: () -> Unit = {
        val text = input.trim()
        if (text.isNotEmpty() && !sending) {
            sending = true
            sendError = null
            echoId += 1
            val echo = LocalEcho(echoId, text)
            localEchoes = localEchoes + echo // 本地乐观回显「> 文本」
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.terminalInput(session.baseUrl, session.token, instanceId, text, appendNewline = true)
                }
                sending = false
                when (r) {
                    is ApiResult.Ok -> {
                        input = ""
                        val updated = (listOf(text) + history.filter { it != text }).take(50)
                        history = updated
                        historyIndex = -1
                        saveCommandHistory(ctx, instanceId, updated)
                        reloadKey += 1 // 立即刷新一次（下一轮 after_seq 轮询也会拿到 server 的 stdin 回显）
                    }
                    is ApiResult.Err -> {
                        // 失败：撤掉乐观回显、保留输入不丢。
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

    // C5：历史上下键 —— 在最近 50 条命令历史里循环（history[0] 是最新一条）。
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

    // C1：导出当前屏幕上的终端文本 → filesDir/downloads/vmtools-terminal-{instanceId}-{yyyyMMdd-HHmmss}.txt
    fun exportTerminalLogs() {
        try {
            val dir = File(ctx.filesDir, "downloads")
            if (!dir.exists()) dir.mkdirs()
            val now = Date()
            val stamp = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(now)
            val file = File(dir, "vmtools-terminal-$instanceId-$stamp.txt")
            val clock = SimpleDateFormat("HH:mm:ss", Locale.US)
            val body = displayLines.joinToString("\n") { d ->
                val t = if (d.localEcho) clock.format(now) else formatClockTime(d.createdAt)
                "[$t] [${d.stream.ifBlank { "-" }}] ${d.content}"
            }
            file.writeText(if (body.isEmpty()) body else body + "\n", Charsets.UTF_8)
            Toast.makeText(ctx, "日志已导出：${file.absolutePath}", Toast.LENGTH_LONG).show()
        } catch (e: Exception) {
            Toast.makeText(ctx, "导出日志失败：${e.message ?: "未知错误"}", Toast.LENGTH_SHORT).show()
        }
    }

    Column(modifier = modifier.fillMaxWidth()) {
        // ── 搜索行（C6）──
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(
                value = query,
                onValueChange = { query = it },
                placeholder = { Text("搜索终端内容", fontSize = 12.sp, color = VmColors.Muted) },
                singleLine = true,
                modifier = Modifier.weight(1f),
                shape = RoundedCornerShape(12.dp),
            )
            TermActionChip("↑", onClick = { jumpToMatch(matchIndex - 1) }, enabled = matches.isNotEmpty())
            TermActionChip("↓", onClick = { jumpToMatch(matchIndex + 1) }, enabled = matches.isNotEmpty())
            if (query.isNotBlank()) {
                Text(
                    if (matches.isEmpty()) "0/0" else "${matchIndex.coerceIn(0, matches.lastIndex) + 1}/${matches.size}",
                    fontSize = 11.sp, color = VmColors.Muted,
                    modifier = Modifier.padding(start = 4.dp),
                )
            }
        }

        // ── 工具行（C6）：自动滚动开关 / 清屏 / 重载 / 字号 / 行数 / 连接状态 ──
        Row(
            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            TermActionChip(
                text = if (autoScroll) "自动滚动：开" else "自动滚动：关",
                onClick = {
                    autoScroll = !autoScroll
                    if (autoScroll && displayLines.isNotEmpty()) {
                        showJumpToBottom = false
                        scope.launch { listState.scrollToItem(displayLines.lastIndex) }
                    }
                },
                selected = autoScroll,
            )
            TermActionChip("清屏", onClick = { showClearConfirm = true })
            TermActionChip("重载历史", onClick = { reloadKey += 1 })
            TermActionChip("导出日志", onClick = { exportTerminalLogs() })
            TermActionChip("字号 −", onClick = { if (fontSize > 9f) fontSize -= 1f })
            TermActionChip("字号 +", onClick = { if (fontSize < 20f) fontSize += 1f })
            Text("${displayLines.size} 行", fontSize = 11.sp, color = VmColors.Muted)
            Text(
                if (initialLoading) "● 连接中…" else if (connected) "● 轮询中" else "● 已断开",
                fontSize = 11.sp,
                color = if (!initialLoading && connected) VmColors.Success else if (initialLoading) VmColors.Muted else VmColors.Danger,
            )
        }

        if (loadError != null && !initialLoading && lines.isNotEmpty()) {
            Text("终端刷新失败：$loadError（已显示旧内容）", fontSize = 11.sp, color = VmColors.Danger,
                modifier = Modifier.padding(top = 4.dp))
        }

        // ── 黑底终端显示区（C1）：固定高度 420dp，可手指拖动滚动 ──
        Spacer(Modifier.height(6.dp))
        Box(
            Modifier.fillMaxWidth().height(420.dp).clip(RoundedCornerShape(16.dp)).background(TermBg),
        ) {
            when {
                initialLoading -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Text("终端历史加载中…", fontSize = 12.sp, color = TermMuted)
                }
                loadError != null && lines.isEmpty() -> Column(
                    Modifier.fillMaxSize(), horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.Center,
                ) {
                    Text("终端历史加载失败：$loadError", fontSize = 12.sp, color = TermRed)
                    Spacer(Modifier.height(8.dp))
                    TermActionChip("重试", onClick = { reloadKey += 1 })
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

            // C3：「↓ 回到底部」浮动按钮（用户上滑离底、自动滚动被暂停时出现）
            if (showJumpToBottom && displayLines.isNotEmpty()) {
                Box(
                    Modifier.align(Alignment.BottomEnd).padding(10.dp)
                        .clip(RoundedCornerShape(99.dp)).background(VmColors.Accent)
                        .clickable {
                            autoScroll = true
                            showJumpToBottom = false
                            scope.launch { listState.scrollToItem(displayLines.lastIndex) }
                        }
                        .padding(horizontal = 12.dp, vertical = 8.dp),
                ) {
                    Text("↓ 回到底部", fontSize = 12.sp, color = VmColors.White, fontWeight = FontWeight.SemiBold)
                }
            }
        }

        // ── C5：历史上下键（↑ 上一条 / ↓ 下一条，循环当前历史；下方 chips 保留）──
        Row(
            Modifier.fillMaxWidth().padding(top = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            TermActionChip("↑ 上一条", onClick = { historyPrev() }, enabled = history.isNotEmpty())
            TermActionChip("↓ 下一条", onClick = { historyNext() }, enabled = history.isNotEmpty())
            if (history.isNotEmpty()) {
                Text("命令历史 ${if (historyIndex in history.indices) "${historyIndex + 1}/${history.size}" else ""}",
                    fontSize = 11.sp, color = VmColors.Muted)
            }
        }

        // ── C4：输入框 + 发送 ──
        Row(Modifier.fillMaxWidth().padding(top = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(
                value = input,
                onValueChange = { input = it; historyIndex = -1 },
                placeholder = { Text("输入命令或聊天，回车发送（/ 开头为服务器命令）", fontSize = 12.sp, color = VmColors.Muted) },
                singleLine = true,
                modifier = Modifier.weight(1f),
                shape = RoundedCornerShape(12.dp),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                keyboardActions = KeyboardActions(onSend = { doSend() }),
            )
            Spacer(Modifier.width(6.dp))
            PillButton(text = if (sending) "发送中…" else "发送", onClick = doSend, enabled = !sending, fontSize = 13)
        }
        if (!sendError.isNullOrBlank()) {
            Text("发送失败：$sendError（输入已保留）", fontSize = 11.sp, color = VmColors.Danger,
                modifier = Modifier.padding(top = 4.dp))
        }

        // ── C7：最近命令 chips（点一下填回输入框）──
        if (history.isNotEmpty()) {
            Text("最近命令（点一下填入）", fontSize = 11.sp, color = VmColors.Muted,
                modifier = Modifier.padding(top = 6.dp))
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 4.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                history.take(10).forEach { cmd ->
                    TermActionChip(cmd, onClick = { input = cmd })
                }
            }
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
                }) { Text("确认清屏", color = VmColors.Danger) }
            },
            dismissButton = { TextButton(onClick = { showClearConfirm = false }) { Text("取消") } },
        )
    }
}

@Composable
private fun TerminalLineRow(d: TerminalDisplayLine, fontSize: Float, query: String) {
    val annotated = remember(d.content, d.stream, d.createdAt, d.localEcho, query) {
        val base = buildAnnotatedString {
            withStyle(SpanStyle(color = TermMuted)) {
                append("[")
                append(if (d.localEcho) "刚刚" else formatClockTime(d.createdAt))
                append("] ")
            }
            withStyle(SpanStyle(color = streamColor(d.stream))) {
                append("[")
                append(d.stream.ifBlank { "-" })
                append("] ")
            }
            if (d.localEcho) {
                withStyle(SpanStyle(color = TermCyan)) { append(d.content) }
            } else {
                append(buildTerminalAnnotatedString(d.content, streamColor(d.stream)))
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

/** 搜索匹配高亮：把命中片段加黄色底（不改变原 ANSI 配色语义的文本内容）。 */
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

/* ───────────────────────── § 格式码 / ANSI SGR 解析（C5） ───────────────────────── */

/** 把 Minecraft § 格式码 + ANSI SGR 转义解析成带颜色的 AnnotatedString；未知码直接丢弃、不显示原码。 */
private fun buildTerminalAnnotatedString(text: String, defaultFg: Color = TermFg): AnnotatedString {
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
    while (i < text.length) {
        val c = text[i]
        if (c == '\u00A7' && i + 1 < text.length) {
            flush()
            style = applyMcFormat(style, text[i + 1])
            i += 2
            continue
        }
        if (c == '\u001B' && i + 1 < text.length && text[i + 1] == '[') {
            // CSI 序列：找到最终字节（@ 到 ~）；只有 m 结尾的 SGR 参与着色，其余（清屏/移光标等）跳过不显示。
            var j = i + 2
            while (j < text.length && text[j] !in '@'..'~') j++
            if (j < text.length) {
                flush()
                if (text[j] == 'm') style = applyAnsiSgr(style, text.substring(i + 2, j))
                i = j + 1
                continue
            }
            i = text.length
            continue
        }
        chunk.append(c)
        i++
    }
    flush()
    return out.toAnnotatedString()
}

/** § 格式码（与网页 MccWebTerminal 的 MC_FORMAT_TO_ANSI 同口径，使用 bright 色系）。 */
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

/** ANSI SGR 参数（如 "1;32" "0" "38;5;196"）→ 新样式。 */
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

/** ANSI 256 色 → Compose Color（16 基础色 + 6×6×6 立方 + 灰度）。 */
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

/* ───────────────────────── 小工具 / 数据请求 ───────────────────────── */

/** 终端历史（支持 after_seq 增量）：与 /api/mcc/instances/{id}/terminal/history 同口径。 */
private fun fetchTerminalHistory(
    baseUrl: String, token: String, instanceId: String, tail: Int, afterSeq: Int?,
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

/** 服务器 stdin 回显（content 为 "> 文本"）到达后，把对应本地乐观回显移除（去重展示）。 */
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

private fun loadCommandHistory(context: Context, instanceId: String): List<String> {
    val raw = context.getSharedPreferences(TERMINAL_HISTORY_PREFS, Context.MODE_PRIVATE)
        .getString(historyKey(instanceId), "") ?: ""
    if (raw.isBlank()) return emptyList()
    return raw.split('\n').map { it.trim() }.filter { it.isNotEmpty() }.take(50)
}

private fun saveCommandHistory(context: Context, instanceId: String, commands: List<String>) {
    context.getSharedPreferences(TERMINAL_HISTORY_PREFS, Context.MODE_PRIVATE).edit()
        .putString(historyKey(instanceId), commands.take(50).joinToString("\n"))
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
            .heightIn(min = 44.dp)
            .clip(shape)
            .background(if (selected) VmColors.AccentSoft else VmColors.Elev)
            .border(1.dp, if (selected) VmColors.Accent.copy(alpha = 0.45f) else VmColors.Border, shape)
            .clickable(enabled = enabled, onClick = onClick)
            .padding(horizontal = 10.dp, vertical = 8.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text,
            fontSize = 12.sp,
            color = if (!enabled) VmColors.Muted.copy(alpha = 0.5f) else if (selected) VmColors.Accent else VmColors.Sec,
            fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
        )
    }
}
