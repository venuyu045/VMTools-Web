package com.vmtools.app.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.data.MapArtPreview
import com.vmtools.app.data.MapArtSummary
import java.util.Locale
import kotlin.math.max
import kotlin.math.min

/**
 * 地图画 2D 预览（v0.2.0 A3）。
 *
 * - 双指缩放 1x~8x（以双指中心为缩放中心）+ 单指拖动平移（限制边界，不露出异色底）；
 * - 双击复位、右上角 + / − / 重置 按钮；
 * - 保持纵横比：single scale = min(宽/gridW, 高/gridH)，居中留边（不再分别拉伸 cw/ch）；
 * - 全部矢量 drawRect 重绘（放大也清晰），不用 bitmap 放大；
 * - 绿色扫描带框、橙色 Bot 点沿用 summary 坐标，随缩放同步换算。
 */
@Composable
fun MapArtPreviewCanvas(
    preview: MapArtPreview,
    summary: MapArtSummary,
    modifier: Modifier = Modifier,
) {
    var zoom by remember(preview.taskId) { mutableStateOf(1f) }
    var pan by remember(preview.taskId) { mutableStateOf(Offset.Zero) }
    var viewport by remember { mutableStateOf(IntSize.Zero) }

    /** 把平移量限制在「内容仍铺满视口」的范围内（缩放后不露异色底）。 */
    fun clampPan(candidate: Offset, z: Float): Offset {
        val w = viewport.width.toFloat()
        val h = viewport.height.toFloat()
        if (w <= 0f || h <= 0f || preview.gridW <= 0 || preview.gridH <= 0) return Offset.Zero
        val base = min(w / preview.gridW, h / preview.gridH)
        val maxX = max(0f, (preview.gridW * base * z - w) / 2f)
        val maxY = max(0f, (preview.gridH * base * z - h) / 2f)
        return Offset(candidate.x.coerceIn(-maxX, maxX), candidate.y.coerceIn(-maxY, maxY))
    }

    /** 按钮缩放：以视口中心为锚点。 */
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

    Box(modifier) {
        Canvas(
            Modifier.fillMaxSize()
                .onSizeChanged { viewport = it }
                .pointerInput(preview.taskId, preview.gridW, preview.gridH) {
                    detectTransformGestures { centroid, panChange, zoomChange, _ ->
                        val old = zoom
                        val newZoom = (old * zoomChange).coerceIn(1f, 8f)
                        if (newZoom != old) {
                            // 以双指中心为缩放中心：screen = center + (content - center) * zoom + pan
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

            // 单一比例：min(宽/gridW, 高/gridH)，居中留边 → 不再被拉伸。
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
                val color = parseHexColor(preview.palette[idx]) ?: Color.DarkGray
                val xe = x1.coerceAtMost(gridW - 1).coerceAtLeast(x0)
                // x1 是闭区间：宽度 = (x1 - x0 + 1) 格。
                val wPx = (xe - x0 + 1).toFloat() * unit
                drawRect(
                    color = color,
                    topLeft = Offset(left + x0 * unit, top + z * unit),
                    size = Size(wPx, unit),
                )
            }

            // 扫描带（绿色框）：summary 是世界坐标（方块），除 preview.scale 后转成网格坐标。
            val blockScale = preview.scale.coerceAtLeast(1)
            for (b in summary.bands) {
                val bx = left + ((b.x0 - summary.originX) / blockScale).toFloat() * unit
                val by = top + ((b.z0 - summary.originZ) / blockScale).toFloat() * unit
                val bw = ((b.x1 - b.x0 + 1).toFloat() / blockScale) * unit
                val bh = ((b.z1 - b.z0 + 1).toFloat() / blockScale) * unit
                drawRect(Color(0x337FB08A), Offset(bx, by), Size(bw, bh))
                drawRect(Color(0xFF7FB08A), Offset(bx, by), Size(bw, bh), style = Stroke(width = 2.dp.toPx()))
            }

            // Bot 点（橙色圆点 + 白芯）。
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

        // 左上：尺寸信息 + 当前缩放倍率
        PreviewChip(
            text = "2D 实时预览 · ${preview.width} × ${preview.height} · 网格 ${preview.gridW} × ${preview.gridH}" +
                " · 本地渲染 · ${String.format(Locale.US, "%.1f", zoom)}×",
            modifier = Modifier.align(Alignment.TopStart).padding(10.dp),
        )

        // 右上：+ / − / 重置 按钮
        Row(
            modifier = Modifier.align(Alignment.TopEnd).padding(10.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            ZoomControlButton("−") { changeZoom(zoom / 1.5f) }
            ZoomControlButton("+") { changeZoom(zoom * 1.5f) }
            ZoomControlButton("重置") { resetZoom() }
        }

        // 左下：图例 + 手势提示
        PreviewChip(
            text = "绿框 = 扫描带 · 橙点 = Bot 位置 · 双指缩放 · 拖动平移 · 双击复位",
            modifier = Modifier.align(Alignment.BottomStart).padding(10.dp),
        )
    }
}

@Composable
private fun PreviewChip(text: String, modifier: Modifier = Modifier) {
    Text(
        text,
        fontSize = 10.sp,
        color = Color(0xFFE8E3D8),
        modifier = modifier.clip(RoundedCornerShape(8.dp)).background(Color(0xB30A0F1A))
            .padding(horizontal = 8.dp, vertical = 4.dp),
    )
}

@Composable
private fun ZoomControlButton(text: String, onClick: () -> Unit) {
    Box(
        modifier = Modifier.size(width = if (text == "重置") 44.dp else 32.dp, height = 32.dp)
            .clip(RoundedCornerShape(8.dp)).background(Color(0xCC0A0F1A)).clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(text, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = Color.White)
    }
}
