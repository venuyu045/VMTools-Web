package com.vmtools.app.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.vmtools.app.R
import com.vmtools.app.data.MapArtPreview
import com.vmtools.app.data.MapArtSummary
import com.vmtools.app.ui.theme.VmColors
import java.util.Locale
import kotlin.math.max
import kotlin.math.min

/**
 * 地图画 2D 预览（手势隔离重构版）：
 * - 详情页默认使用 interactive = false：仅做轻预览渲染，避免与竖向滚动冲突，且画布内零标题文字重叠；
 * - 点击右上角「全屏」进入独立全屏 Dialog，提供双指缩放（1x–8x）、拖动平移、双击复位及叠加层开关。
 */
@Composable
fun MapArtPreviewCanvas(
    preview: MapArtPreview,
    summary: MapArtSummary,
    modifier: Modifier = Modifier,
    interactive: Boolean = false,
    showBands: Boolean = true,
    showBots: Boolean = true,
    onOpenFullscreen: (() -> Unit)? = null,
) {
    var zoom by remember(preview.taskId) { mutableStateOf(1f) }
    var pan by remember(preview.taskId) { mutableStateOf(Offset.Zero) }
    var viewport by remember { mutableStateOf(IntSize.Zero) }
    // 调色板只解析一次，避免每帧对每条 run 重复做正则与十六进制解析
    val paletteColors = remember(preview.palette) {
        preview.palette.map { parseHexColor(it) ?: Color.DarkGray }
    }

    fun clampPan(candidate: Offset, z: Float): Offset {
        val w = viewport.width.toFloat()
        val h = viewport.height.toFloat()
        if (w <= 0f || h <= 0f || preview.gridW <= 0 || preview.gridH <= 0) return Offset.Zero
        val base = min(w / preview.gridW, h / preview.gridH)
        val maxX = max(0f, (preview.gridW * base * z - w) / 2f)
        val maxY = max(0f, (preview.gridH * base * z - h) / 2f)
        return Offset(candidate.x.coerceIn(-maxX, maxX), candidate.y.coerceIn(-maxY, maxY))
    }

    val canvasModifier = Modifier
        .fillMaxSize()
        .onSizeChanged { viewport = it }
        .then(
            if (interactive) {
                Modifier
                    .pointerInput(preview.taskId, preview.gridW, preview.gridH) {
                        detectTransformGestures { centroid, panChange, zoomChange, _ ->
                            val old = zoom
                            val newZoom = (old * zoomChange).coerceIn(1f, 8f)
                            if (newZoom != old) {
                                val center = Offset(viewport.width / 2f, viewport.height / 2f)
                                val d = centroid - center
                                val ratio = newZoom / old
                                val next = (pan - d) * ratio + d
                                zoom = newZoom
                                pan = clampPan(next + panChange, newZoom)
                            } else {
                                pan = clampPan(pan + panChange, old)
                            }
                        }
                    }
                    .pointerInput(preview.taskId) {
                        detectTapGestures(onDoubleTap = {
                            zoom = 1f
                            pan = Offset.Zero
                        })
                    }
            } else {
                Modifier.clickable(enabled = onOpenFullscreen != null) { onOpenFullscreen?.invoke() }
            },
        )

    Box(modifier) {
        Canvas(canvasModifier) {
            val w = size.width
            val h = size.height
            val gridW = preview.gridW
            val gridH = preview.gridH
            if (gridW <= 0 || gridH <= 0) return@Canvas

            val base = min(w / gridW, h / gridH)
            val unit = base * zoom
            val left = (w - gridW * unit) / 2f + pan.x
            val top = (h - gridH * unit) / 2f + pan.y

            for (r in preview.runs) {
                if (r.size < 4) continue
                val z = r[0]
                val x0 = r[1]
                val x1 = r[2]
                val idx = r[3]
                if (z < 0 || z >= gridH || x0 < 0 || x0 >= gridW || idx !in preview.palette.indices) continue
                val color = paletteColors.getOrElse(idx) { Color.DarkGray }
                val xe = x1.coerceAtMost(gridW - 1).coerceAtLeast(x0)
                val wPx = (xe - x0 + 1).toFloat() * unit
                drawRect(
                    color = color,
                    topLeft = Offset(left + x0 * unit, top + z * unit),
                    size = Size(wPx, unit),
                )
            }

            val blockScale = preview.scale.coerceAtLeast(1)
            if (showBands) {
                for (b in summary.bands) {
                    val bx = left + ((b.x0 - summary.originX) / blockScale).toFloat() * unit
                    val by = top + ((b.z0 - summary.originZ) / blockScale).toFloat() * unit
                    val bw = ((b.x1 - b.x0 + 1).toFloat() / blockScale) * unit
                    val bh = ((b.z1 - b.z0 + 1).toFloat() / blockScale) * unit
                    drawRect(Color(0x337FB08A), Offset(bx, by), Size(bw, bh))
                    drawRect(Color(0xFF7FB08A), Offset(bx, by), Size(bw, bh), style = Stroke(width = 2.dp.toPx()))
                }
            }

            if (showBots) {
                for (bot in summary.bots) {
                    val bxp = bot.x ?: continue
                    val bzp = bot.z ?: continue
                    val gx = left + ((bxp - summary.originX) / blockScale).toFloat() * unit
                    val gz = top + ((bzp - summary.originZ) / blockScale).toFloat() * unit
                    if (gx < 0f || gx > w || gz < 0f || gz > h) continue
                    drawCircle(Color(0xFFFFB08C), radius = 7.dp.toPx(), center = Offset(gx, gz))
                    drawCircle(Color.White, radius = 3.5.dp.toPx(), center = Offset(gx, gz))
                }
            }
        }

        // 详情页精简态：右上角仅保留「全屏查看」半透明胶囊，零标题重叠
        if (!interactive && onOpenFullscreen != null) {
            Row(
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .padding(10.dp)
                    .clip(RoundedCornerShape(99.dp))
                    .background(Color(0xCC0A0F1A))
                    .border(1.dp, Color.White.copy(alpha = 0.18f), RoundedCornerShape(99.dp))
                    .clickable(onClick = onOpenFullscreen)
                    .padding(horizontal = 10.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(
                    painter = painterResource(R.drawable.ic_fullscreen),
                    contentDescription = "全屏查看",
                    tint = Color.White,
                    modifier = Modifier.size(14.dp),
                )
                Spacer(Modifier.width(4.dp))
                Text("全屏查看", fontSize = 11.sp, color = Color.White, fontWeight = FontWeight.Medium)
            }
        }
    }
}

/** 独立全屏 2D 预览 Dialog：完整手势缩放/拖动 + 叠加层开关 + 底部独立工具条。 */
@Composable
fun MapArtFullscreenPreviewDialog(
    preview: MapArtPreview,
    summary: MapArtSummary,
    onDismiss: () -> Unit,
) {
    var zoom by remember(preview.taskId) { mutableStateOf(1f) }
    var pan by remember(preview.taskId) { mutableStateOf(Offset.Zero) }
    // 全屏缩放/拖动会持续重绘，调色板预解析一次避免每帧重复解析
    val paletteColors = remember(preview.palette) {
        preview.palette.map { parseHexColor(it) ?: Color.DarkGray }
    }
    var viewport by remember { mutableStateOf(IntSize.Zero) }
    var showBands by remember { mutableStateOf(true) }
    var showBots by remember { mutableStateOf(true) }

    fun clampPan(candidate: Offset, z: Float): Offset {
        val w = viewport.width.toFloat()
        val h = viewport.height.toFloat()
        if (w <= 0f || h <= 0f || preview.gridW <= 0 || preview.gridH <= 0) return Offset.Zero
        val base = min(w / preview.gridW, h / preview.gridH)
        val maxX = max(0f, (preview.gridW * base * z - w) / 2f)
        val maxY = max(0f, (preview.gridH * base * z - h) / 2f)
        return Offset(candidate.x.coerceIn(-maxX, maxX), candidate.y.coerceIn(-maxY, maxY))
    }

    fun changeZoom(target: Float) {
        val ns = target.coerceIn(1f, 8f)
        if (ns == zoom) return
        val ratio = ns / zoom
        val np = pan * ratio
        zoom = ns
        pan = if (ns <= 1f) Offset.Zero else clampPan(np, ns)
    }

    fun resetZoom() {
        zoom = 1f
        pan = Offset.Zero
    }

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Column(
            Modifier
                .fillMaxSize()
                .background(VmColors.DarkPreview)
                .statusBarsPadding()
                .navigationBarsPadding(),
        ) {
            // 顶部独立信息栏（零叠字）
            Row(
                Modifier
                    .fillMaxWidth()
                    .background(Color(0xFF0A0F1A))
                    .padding(horizontal = 12.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Column(Modifier.weight(1f)) {
                    Text(
                        summary.name.ifBlank { "2D 全屏预览" },
                        fontSize = 15.sp,
                        fontWeight = FontWeight.Bold,
                        color = Color.White,
                        maxLines = 1,
                    )
                    Text(
                        "${preview.width} × ${preview.height} · 采样 ${preview.gridW} × ${preview.gridH}",
                        fontSize = 11.sp,
                        color = Color(0xFFB5B9C4),
                        maxLines = 1,
                    )
                }
                ZoomControlButton("扫描带", active = showBands) { showBands = !showBands }
                ZoomControlButton("Bot", active = showBots) { showBots = !showBots }
                Box(
                    Modifier
                        .size(34.dp)
                        .clip(RoundedCornerShape(9.dp))
                        .background(Color(0x33FFFFFF))
                        .clickable(onClick = onDismiss),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_fullscreen_exit),
                        contentDescription = "退出全屏",
                        tint = Color.White,
                        modifier = Modifier.size(18.dp),
                    )
                }
            }

            // 中间可双指缩放与拖动的主画布
            Box(Modifier.weight(1f).fillMaxWidth()) {
                Canvas(
                    Modifier
                        .fillMaxSize()
                        .onSizeChanged { viewport = it }
                        .pointerInput(preview.taskId, preview.gridW, preview.gridH) {
                            detectTransformGestures { centroid, panChange, zoomChange, _ ->
                                val old = zoom
                                val newZoom = (old * zoomChange).coerceIn(1f, 8f)
                                if (newZoom != old) {
                                    val center = Offset(viewport.width / 2f, viewport.height / 2f)
                                    val d = centroid - center
                                    val ratio = newZoom / old
                                    val next = (pan - d) * ratio + d
                                    zoom = newZoom
                                    pan = clampPan(next + panChange, newZoom)
                                } else {
                                    pan = clampPan(pan + panChange, old)
                                }
                            }
                        }
                        .pointerInput(preview.taskId) {
                            detectTapGestures(onDoubleTap = { resetZoom() })
                        },
                ) {
                    val w = size.width
                    val h = size.height
                    val gridW = preview.gridW
                    val gridH = preview.gridH
                    if (gridW <= 0 || gridH <= 0) return@Canvas

                    val base = min(w / gridW, h / gridH)
                    val unit = base * zoom
                    val left = (w - gridW * unit) / 2f + pan.x
                    val top = (h - gridH * unit) / 2f + pan.y

                    for (r in preview.runs) {
                        if (r.size < 4) continue
                        val z = r[0]
                        val x0 = r[1]
                        val x1 = r[2]
                        val idx = r[3]
                        if (z < 0 || z >= gridH || x0 < 0 || x0 >= gridW || idx !in preview.palette.indices) continue
                        val color = paletteColors.getOrElse(idx) { Color.DarkGray }
                        val xe = x1.coerceAtMost(gridW - 1).coerceAtLeast(x0)
                        val wPx = (xe - x0 + 1).toFloat() * unit
                        drawRect(
                            color = color,
                            topLeft = Offset(left + x0 * unit, top + z * unit),
                            size = Size(wPx, unit),
                        )
                    }

                    val blockScale = preview.scale.coerceAtLeast(1)
                    if (showBands) {
                        for (b in summary.bands) {
                            val bx = left + ((b.x0 - summary.originX) / blockScale).toFloat() * unit
                            val by = top + ((b.z0 - summary.originZ) / blockScale).toFloat() * unit
                            val bw = ((b.x1 - b.x0 + 1).toFloat() / blockScale) * unit
                            val bh = ((b.z1 - b.z0 + 1).toFloat() / blockScale) * unit
                            drawRect(Color(0x337FB08A), Offset(bx, by), Size(bw, bh))
                            drawRect(Color(0xFF7FB08A), Offset(bx, by), Size(bw, bh), style = Stroke(width = 2.dp.toPx()))
                        }
                    }

                    if (showBots) {
                        for (bot in summary.bots) {
                            val bxp = bot.x ?: continue
                            val bzp = bot.z ?: continue
                            val gx = left + ((bxp - summary.originX) / blockScale).toFloat() * unit
                            val gz = top + ((bzp - summary.originZ) / blockScale).toFloat() * unit
                            if (gx < 0f || gx > w || gz < 0f || gz > h) continue
                            drawCircle(Color(0xFFFFB08C), radius = 7.dp.toPx(), center = Offset(gx, gz))
                            drawCircle(Color.White, radius = 3.5.dp.toPx(), center = Offset(gx, gz))
                        }
                    }
                }
            }

            // 底部独立工具条：− / 1.0× / + / 重置 / 退出
            Row(
                Modifier
                    .fillMaxWidth()
                    .background(Color(0xFF0A0F1A))
                    .padding(horizontal = 14.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                ZoomControlButton("−") { changeZoom(zoom / 1.5f) }
                Text(
                    "${String.format(Locale.US, "%.1f", zoom)}×",
                    fontSize = 13.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = Color.White,
                    modifier = Modifier.padding(horizontal = 4.dp),
                )
                ZoomControlButton("+") { changeZoom(zoom * 1.5f) }
                ZoomControlButton("重置") { resetZoom() }
                Spacer(Modifier.weight(1f))
                Text(
                    "退出全屏",
                    fontSize = 12.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = VmColors.Accent,
                    modifier = Modifier
                        .clip(RoundedCornerShape(8.dp))
                        .clickable(onClick = onDismiss)
                        .padding(horizontal = 10.dp, vertical = 6.dp),
                )
            }
        }
    }
}

@Composable
private fun ZoomControlButton(text: String, active: Boolean = false, onClick: () -> Unit) {
    val wide = text.length > 1
    Box(
        modifier = Modifier
            .size(width = if (wide) 54.dp else 36.dp, height = 34.dp)
            .clip(RoundedCornerShape(9.dp))
            .background(if (active) VmColors.Accent else Color(0x28FFFFFF))
            .border(1.dp, if (active) VmColors.Accent else Color.White.copy(alpha = 0.18f), RoundedCornerShape(9.dp))
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(text, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = Color.White)
    }
}
