package com.vmtools.app.ui

import androidx.compose.foundation.Canvas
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
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.LinearProgressIndicator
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
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.MapArtBot
import com.vmtools.app.data.MapArtMaterial
import com.vmtools.app.data.MapArtPreview
import com.vmtools.app.data.MapArtSummary
import com.vmtools.app.data.MapArtTaskItem
import com.vmtools.app.data.MapArtTasksResponse
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * 任务 tab = 地图画建造：
 * - 任务列表：GET /api/app/map-art/tasks
 * - 详情：GET .../summary + GET .../preview（palette+runs 本地 Canvas 自绘 2D 预览）
 * - 暂停/继续/停止：POST /api/build/map-art/tasks/{id}/control 后刷新
 */
@Composable
fun MapArtScreen(
    session: Session,
    taskId: String?,
    onSelectTask: (String?) -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    if (taskId.isNullOrBlank()) {
        MapArtTaskList(session, onSelectTask = { onSelectTask(it) }, onUnauthorized = onUnauthorized)
    } else {
        MapArtDetail(
            session = session,
            taskId = taskId,
            onBack = { onSelectTask(null) },
            onUnauthorized = onUnauthorized,
        )
    }
}

@Composable
private fun MapArtTaskList(
    session: Session,
    onSelectTask: (String) -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var state by remember { mutableStateOf<UiState<MapArtTasksResponse>>(UiState.Loading) }
    var reload by remember { mutableStateOf(0) }

    LaunchedEffect(reload) {
        if (state !is UiState.Success) state = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { ApiClient.mapArtTasks(session.baseUrl, session.token) }) {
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
            title = "地图画建造",
            subtitle = "地图画任务 · 选择要查看的任务",
            trailing = { RoundIconButton(R.drawable.ic_refresh, "刷新", onClick = { reload += 1 }) },
        )
        when (val s = state) {
            is UiState.Loading -> LoadingView()
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
            is UiState.Success -> {
                if (s.data.tasks.isEmpty()) {
                    EmptyView("暂无地图画任务")
                } else {
                    Text("共 ${s.data.total} 个任务", fontSize = 12.sp, color = VmColors.Muted,
                        modifier = Modifier.padding(top = 4.dp, bottom = 10.dp))
                    s.data.tasks.forEach { task -> TaskCard(task) { onSelectTask(task.taskId) } }
                }
            }
        }
    }
}

@Composable
private fun TaskCard(task: MapArtTaskItem, onClick: () -> Unit) {
    Box(Modifier.fillMaxWidth().padding(bottom = 10.dp).clip(RoundedCornerShape(24.dp)).clickable(onClick = onClick)) {
        VmCard(padding = 14.dp) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(task.name.ifBlank { "未命名任务" }, fontSize = 18.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                    Text("${task.taskId} · ${task.sizeX} × ${task.sizeZ}", fontSize = 11.sp, color = VmColors.Muted)
                }
                val c = mapStatusColors(task.status)
                StatusChip(mapStatusLabel(task.status), c.fg, c.bg)
            }
            Spacer(Modifier.height(8.dp))
            LinearProgressIndicator(
                progress = (task.percent / 100.0).toFloat().coerceIn(0f, 1f),
                modifier = Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(99.dp)),
                color = VmColors.Accent,
                trackColor = VmColors.Border,
            )
            Row(Modifier.fillMaxWidth().padding(top = 6.dp)) {
                Text("${formatPercent(task.percent)} · ${formatInt(task.placed)} / ${formatInt(task.total)} 块",
                    fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.weight(1f))
                Text("更新 ${formatTime(task.updatedAt)}", fontSize = 11.sp, color = VmColors.Muted)
            }
        }
    }
}

@Composable
private fun MapArtDetail(
    session: Session,
    taskId: String,
    onBack: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var summaryState by remember(taskId) { mutableStateOf<UiState<MapArtSummary>>(UiState.Loading) }
    var previewState by remember(taskId) { mutableStateOf<UiState<MapArtPreview>>(UiState.Loading) }
    var reload by remember(taskId) { mutableStateOf(0) }
    var previewReload by remember(taskId) { mutableStateOf(0) }
    var busy by remember { mutableStateOf(false) }
    var actionMsg by remember { mutableStateOf<String?>(null) }
    var actionErr by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    LaunchedEffect(taskId, reload) {
        if (summaryState !is UiState.Success) summaryState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { ApiClient.mapArtSummary(session.baseUrl, session.token, taskId) }) {
            is ApiResult.Ok -> summaryState = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else summaryState = UiState.Error(r.message)
            }
        }
    }

    LaunchedEffect(taskId, previewReload) {
        if (previewState !is UiState.Success) previewState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { ApiClient.mapArtPreview(session.baseUrl, session.token, taskId) }) {
            is ApiResult.Ok -> previewState = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else previewState = UiState.Error(r.message)
            }
        }
    }

    // 详情页每 5 秒自动刷新 summary（不重复拉 preview，省流量）。
    LaunchedEffect(taskId) {
        while (true) {
            delay(5_000)
            reload += 1
        }
    }

    val doControl: (String) -> Unit = { action ->
        if (!busy) {
            busy = true
            actionMsg = null
            actionErr = null
            scope.launch {
                val r = withContext(Dispatchers.IO) {
                    ApiClient.control(session.baseUrl, session.token, taskId, action)
                }
                busy = false
                when (r) {
                    is ApiResult.Ok -> {
                        actionMsg = r.data.message.ifBlank { "操作成功" }
                        reload += 1
                        previewReload += 1
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                        else actionErr = r.message
                    }
                }
            }
        }
    }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp).padding(top = 10.dp, bottom = 28.dp),
    ) {
        val summaryData = when (val s = summaryState) {
            is UiState.Success -> s.data
            else -> null
        }
        PageHeader(
            title = "地图画建造",
            subtitle = "地图画任务 / $taskId",
            onBack = onBack,
            trailing = {
                if (summaryData != null) {
                    val c = mapStatusColors(summaryData.status)
                    StatusChip(mapStatusLabel(summaryData.status), c.fg, c.bg)
                }
            },
        )

        when (val s = summaryState) {
            is UiState.Loading -> LoadingView()
            is UiState.Error -> {
                ErrorView(s.message, onRetry = { reload += 1 })
                Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                    PillButton("返回任务列表", onClick = onBack)
                }
            }
            is UiState.Success -> {
                val sum = s.data
                Spacer(Modifier.height(4.dp))
                PreviewCard(previewState = previewState, summary = sum, onRetry = { previewReload += 1 })
                Spacer(Modifier.height(10.dp))
                ProgressCard(
                    s = sum,
                    busy = busy,
                    onAction = doControl,
                    actionMsg = actionMsg,
                    actionErr = actionErr,
                    onRefresh = { reload += 1; previewReload += 1 },
                )

                if (sum.errorMessage.isNotBlank()) {
                    Box(Modifier.fillMaxWidth().padding(top = 8.dp).clip(RoundedCornerShape(14.dp))
                        .background(VmColors.DangerBg).padding(10.dp)) {
                        Text("错误：${sum.errorMessage}", fontSize = 12.sp, color = VmColors.Danger)
                    }
                }
                if (!sum.pauseReason.isNullOrBlank()) {
                    Text("暂停原因：${sum.pauseReason}", fontSize = 12.sp, color = VmColors.Warning,
                        modifier = Modifier.padding(top = 8.dp))
                }

                if (sum.bots.isNotEmpty()) {
                    SectionTitle("建造 Bot（${sum.bots.size}）")
                    sum.bots.forEach { bot -> BotRow(bot) }
                }
                if (sum.bands.isNotEmpty()) {
                    SectionTitle("扫描带（${sum.bands.size}）")
                    val b = sum.bands.first()
                    VmCard(padding = 12.dp, modifier = Modifier.padding(bottom = 8.dp)) {
                        Text("当前扫描带", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                        Text(
                            "X ${b.x0}–${b.x1} · Z ${b.z0}–${b.z1} · ${b.x1 - b.x0} × ${b.z1 - b.z0}",
                            fontSize = 11.sp, color = VmColors.Muted,
                        )
                    }
                }
                if (sum.materials.isNotEmpty()) {
                    SectionTitle("材料（${sum.materials.size}）")
                    VmCard(padding = 12.dp) {
                        sum.materials.forEach { m -> MaterialRow(m) }
                    }
                }

                Spacer(Modifier.height(14.dp))
                Text("数据更新于 ${formatTime(sum.updatedAt)} · 每 5 秒自动刷新", fontSize = 11.sp, color = VmColors.Muted)
            }
        }
    }
}

/* ───────────────────────── 2D 预览 Canvas ───────────────────────── */

@Composable
private fun PreviewCard(
    previewState: UiState<MapArtPreview>,
    summary: MapArtSummary,
    onRetry: () -> Unit,
) {
    val shape = RoundedCornerShape(26.dp)
    Box(Modifier.fillMaxWidth().height(270.dp).clip(shape).background(VmColors.DarkPreview)) {
        when (previewState) {
            is UiState.Loading -> CircularProgressIndicator(
                color = VmColors.White, strokeWidth = 3.dp,
                modifier = Modifier.align(Alignment.Center),
            )
            is UiState.Error -> Column(
                Modifier.align(Alignment.Center).padding(20.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text("预览加载失败：${previewState.message}", fontSize = 12.sp, color = Color.White.copy(alpha = 0.85f))
                Spacer(Modifier.height(8.dp))
                Text("点击重试", fontSize = 12.sp, color = VmColors.Accent,
                    modifier = Modifier.clickable(onClick = onRetry).padding(6.dp))
            }
            is UiState.Success -> {
                val p = previewState.data
                if (p.gridW <= 0 || p.gridH <= 0 || p.runs.isEmpty()) {
                    Text("暂无预览数据", fontSize = 13.sp, color = Color.White.copy(alpha = 0.8f),
                        modifier = Modifier.align(Alignment.Center))
                } else {
                    Canvas(Modifier.fillMaxSize()) {
                        val cw = size.width / p.gridW
                        val ch = size.height / p.gridH
                        for (r in p.runs) {
                            if (r.size < 4) continue
                            val z = r[0]
                            val x0 = r[1]
                            val x1 = r[2]
                            val idx = r[3]
                            if (z < 0 || z >= p.gridH || x0 < 0 || idx !in p.palette.indices) continue
                            val color = parseHexColor(p.palette[idx]) ?: Color.DarkGray
                            // x1 是闭区间：宽度 = (x1 - x0 + 1) 格（QA P1-1，少画 1 格会留竖缝）。
                            val wPx = (x1 - x0 + 1).coerceAtLeast(1) * cw
                            drawRect(
                                color = color,
                                topLeft = Offset(x0 * cw, z * ch),
                                size = Size(wPx, ch),
                            )
                        }
                        // 扫描带（绿色框）：坐标来自 summary.bands，按预览比例换算。
                        val sx = if (summary.sizeX > 0) size.width / summary.sizeX else 0f
                        val sz = if (summary.sizeZ > 0) size.height / summary.sizeZ else 0f
                        for (b in summary.bands) {
                            // summary.bands 是世界坐标，preview 是 0-based 网格：先减 origin 再乘比例（QA P1-2）。
                            val left = (b.x0 - summary.originX).toFloat() * sx
                            val top = (b.z0 - summary.originZ).toFloat() * sz
                            val right = (b.x1 - summary.originX).toFloat() * sx
                            val bottom = (b.z1 - summary.originZ).toFloat() * sz
                            val bw = right - left
                            val bh = bottom - top
                            drawRect(Color(0x337FB08A), Offset(left, top), Size(bw, bh))
                            drawRect(Color(0xFF7FB08A), Offset(left, top), Size(bw, bh), style = Stroke(width = 2.dp.toPx()))
                        }
                        // Bot 点（橙色圆点 + 白芯）：bot 坐标相对 origin，按 scale 换算到预览网格。
                        val scale = p.scale.coerceAtLeast(1)
                        for (bot in summary.bots) {
                            // 无坐标（null）的 bot 不画假点（QA P1-5）。
                            val bx = bot.x ?: continue
                            val bz = bot.z ?: continue
                            val gx = ((bx - summary.originX) / scale).toFloat() * cw
                            val gz = ((bz - summary.originZ) / scale).toFloat() * ch
                            if (gx < 0f || gx > size.width || gz < 0f || gz > size.height) continue
                            drawCircle(Color(0xFFFFB08C), radius = 7.dp.toPx(), center = Offset(gx, gz))
                            drawCircle(Color.White, radius = 3.5.dp.toPx(), center = Offset(gx, gz))
                        }
                    }
                    Text(
                        "2D 实时预览 · ${p.width} × ${p.height} · 网格 ${p.gridW} × ${p.gridH}",
                        fontSize = 11.sp, color = Color.White.copy(alpha = 0.9f),
                        modifier = Modifier.align(Alignment.TopStart).padding(10.dp)
                            .clip(RoundedCornerShape(8.dp)).background(Color(0xB30A0F1A))
                            .padding(horizontal = 8.dp, vertical = 4.dp),
                    )
                    Text(
                        "本地渲染",
                        fontSize = 11.sp, color = Color.White.copy(alpha = 0.9f),
                        modifier = Modifier.align(Alignment.TopEnd).padding(10.dp)
                            .clip(RoundedCornerShape(8.dp)).background(Color(0xB30A0F1A))
                            .padding(horizontal = 8.dp, vertical = 4.dp),
                    )
                    Text(
                        "绿框 = 扫描带 · 橙点 = Bot 位置",
                        fontSize = 10.sp, color = Color(0xFFE8E3D8),
                        modifier = Modifier.align(Alignment.BottomStart).padding(10.dp)
                            .clip(RoundedCornerShape(8.dp)).background(Color(0xB30A0F1A))
                            .padding(horizontal = 8.dp, vertical = 4.dp),
                    )
                }
            }
        }
    }
}

/* ───────────────────────── 进度 / 控制卡 ───────────────────────── */

@Composable
private fun ProgressCard(
    s: MapArtSummary,
    busy: Boolean,
    onAction: (String) -> Unit,
    actionMsg: String?,
    actionErr: String?,
    onRefresh: () -> Unit,
) {
    VmCard {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(s.name.ifBlank { "未命名任务" }, fontSize = 20.sp, fontWeight = FontWeight.Bold,
                color = VmColors.Ink, modifier = Modifier.weight(1f))
            Text("刷新", fontSize = 12.sp, color = VmColors.Accent,
                modifier = Modifier.clickable(onClick = onRefresh).padding(4.dp))
        }
        Text("任务 ${s.taskId} · 建造模式 ${s.buildMode.ifBlank { "—" }} · 原点 (${formatCoord(s.originX)}, ${formatCoord(s.originY)}, ${formatCoord(s.originZ)})",
            fontSize = 11.sp, color = VmColors.Muted)

        Spacer(Modifier.height(10.dp))
        Row(verticalAlignment = Alignment.Bottom) {
            Text(formatPercent(s.percent), fontSize = 36.sp, fontWeight = FontWeight.Bold,
                color = VmColors.Ink, modifier = Modifier.weight(1f))
            Column(horizontalAlignment = Alignment.End) {
                Text("${formatInt(s.placed)} / ${formatInt(s.total)} 块", fontSize = 12.sp, color = VmColors.Sec)
                Text("${formatRate(s.rate)} · ${formatEta(s.etaSeconds)}", fontSize = 12.sp, color = VmColors.Sec)
            }
        }
        Spacer(Modifier.height(8.dp))
        LinearProgressIndicator(
            progress = (s.percent / 100.0).toFloat().coerceIn(0f, 1f),
            modifier = Modifier.fillMaxWidth().height(10.dp).clip(RoundedCornerShape(99.dp)),
            color = VmColors.Accent,
            trackColor = VmColors.Border,
        )
        Row(Modifier.fillMaxWidth().padding(top = 8.dp)) {
            Text("已校验 ${formatInt(s.verified)}", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.weight(1f))
            Text("扫描带 ${s.bands.size}", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.weight(1f))
            Text("${s.bots.count { it.state == "building" }} 个 Bot 建造中", fontSize = 12.sp,
                color = VmColors.Muted, modifier = Modifier.weight(1f))
        }

        val st = s.status.lowercase()
        if (st == "running" || st == "paused") {
            Row(Modifier.fillMaxWidth().padding(top = 10.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (st == "running") {
                    PillButton("暂停", onClick = { onAction("pause") }, modifier = Modifier.weight(1f),
                        enabled = !busy, fontSize = 15)
                } else {
                    PillButton("继续", onClick = { onAction("resume") }, modifier = Modifier.weight(1f),
                        enabled = !busy, fontSize = 15)
                }
                PillButton("停止", onClick = { onAction("stop") }, modifier = Modifier.weight(0.6f),
                    bg = VmColors.Danger, fg = VmColors.White, enabled = !busy, fontSize = 15)
            }
        } else {
            Text("当前状态（${mapStatusLabel(s.status)}）不支持控制操作", fontSize = 12.sp,
                color = VmColors.Muted, modifier = Modifier.padding(top = 10.dp))
        }

        if (!actionMsg.isNullOrBlank()) {
            Box(Modifier.fillMaxWidth().padding(top = 8.dp).clip(RoundedCornerShape(12.dp))
                .background(VmColors.SuccessBg).padding(10.dp)) {
                Text(actionMsg, fontSize = 12.sp, color = VmColors.Success)
            }
        }
        if (!actionErr.isNullOrBlank()) {
            Box(Modifier.fillMaxWidth().padding(top = 8.dp).clip(RoundedCornerShape(12.dp))
                .background(VmColors.DangerBg).padding(10.dp)) {
                Text("操作失败：$actionErr", fontSize = 12.sp, color = VmColors.Danger)
            }
        }
    }
}

@Composable
private fun BotRow(bot: MapArtBot) {
    VmCard(padding = 12.dp, modifier = Modifier.padding(bottom = 8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(bot.botName.ifBlank { bot.botId }, fontSize = 15.sp, fontWeight = FontWeight.SemiBold,
                color = VmColors.Ink, modifier = Modifier.weight(1f))
            StatusChip(botStateLabel(bot.state), VmColors.Success, VmColors.SuccessBg)
        }
        val bx = bot.x
        val by = bot.y
        val bz = bot.z
        val posText = if (bx != null && by != null && bz != null) {
            "位置 ${formatCoord(bx)}, ${formatCoord(by)}, ${formatCoord(bz)}"
        } else {
            "位置 —"
        }
        Text(
            "$posText · ${formatRate(bot.rate)}" +
                (bot.band?.takeIf { it.size >= 4 }?.let { " · 带 ${it[0]}–${it[2]}×${it[1]}–${it[3]}" } ?: ""),
            fontSize = 11.sp, color = VmColors.Muted,
        )
    }
}

@Composable
private fun MaterialRow(m: MapArtMaterial) {
    Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(14.dp).clip(CircleShape).background(parseHexColor(m.colorHex) ?: VmColors.Muted))
        Text(m.displayName.ifBlank { m.itemId }, fontSize = 13.sp, color = VmColors.Ink,
            modifier = Modifier.weight(1f).padding(start = 8.dp))
        Text("${formatInt(m.placed)} / ${formatInt(m.required)}", fontSize = 12.sp, color = VmColors.Sec)
    }
}
