package com.vmtools.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.ui.theme.VmColors

/** 页面数据加载状态：加载中 / 成功 / 失败（可重试）。 */
sealed interface UiState<out T> {
    data object Loading : UiState<Nothing>
    data class Success<T>(val data: T) : UiState<T>
    data class Error(val message: String) : UiState<Nothing>
}

@Composable
fun LoadingView(modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().padding(vertical = 64.dp), contentAlignment = Alignment.Center) {
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            CircularProgressIndicator(color = VmColors.Accent, strokeWidth = 3.dp)
            Spacer(Modifier.height(10.dp))
            Text("加载中…", color = VmColors.Muted, fontSize = 13.sp)
        }
    }
}

@Composable
fun ErrorView(message: String, onRetry: () -> Unit, modifier: Modifier = Modifier) {
    Column(
        modifier = modifier.fillMaxWidth().padding(horizontal = 24.dp, vertical = 48.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text("加载失败", fontSize = 16.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
        Spacer(Modifier.height(6.dp))
        Text(message, fontSize = 13.sp, color = VmColors.Muted, textAlign = TextAlign.Center)
        Spacer(Modifier.height(14.dp))
        PillButton(text = "重试", onClick = onRetry)
    }
}

@Composable
fun EmptyView(text: String, modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().padding(vertical = 48.dp), contentAlignment = Alignment.Center) {
        Text(text, fontSize = 13.sp, color = VmColors.Muted, textAlign = TextAlign.Center)
    }
}

/**
 * 本地缓存提示条（v0.2.0 A2）：
 * - 正在后台更新：「缓存于 MM-dd HH:mm · 正在更新…」
 * - 更新失败（保留旧数据）：「更新失败：xxx · 已显示缓存（缓存于 …）」
 */
@Composable
fun CacheBanner(
    savedAt: Long,
    updating: Boolean,
    error: String? = null,
    modifier: Modifier = Modifier,
) {
    val failed = !error.isNullOrBlank()
    val bg = if (failed) VmColors.DangerBg else VmColors.WarningBg
    val fg = if (failed) VmColors.Danger else VmColors.Warning
    val text = if (failed) {
        "更新失败：$error · 已显示缓存（缓存于 ${formatCacheTime(savedAt)}）"
    } else if (updating) {
        "缓存于 ${formatCacheTime(savedAt)} · 正在更新…"
    } else {
        "缓存于 ${formatCacheTime(savedAt)}"
    }
    Box(
        modifier.fillMaxWidth().padding(top = 4.dp, bottom = 4.dp)
            .clip(RoundedCornerShape(10.dp)).background(bg).padding(horizontal = 10.dp, vertical = 6.dp),
    ) {
        Text(text, fontSize = 11.sp, color = fg)
    }
}

@Composable
fun VmCard(
    modifier: Modifier = Modifier,
    padding: Dp = 16.dp,
    content: @Composable ColumnScope.() -> Unit,
) {
    val shape = RoundedCornerShape(24.dp)
    Column(
        modifier = modifier
            .fillMaxWidth()
            .clip(shape)
            .background(VmColors.Card)
            .border(1.dp, VmColors.Border, shape)
            .padding(padding),
        content = content,
    )
}

@Composable
fun SectionTitle(
    title: String,
    modifier: Modifier = Modifier,
    actionLabel: String? = null,
    onAction: (() -> Unit)? = null,
) {
    Row(
        modifier = modifier.fillMaxWidth().padding(top = 14.dp, bottom = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(title, fontSize = 17.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, modifier = Modifier.weight(1f))
        if (actionLabel != null) {
            Text(
                actionLabel,
                fontSize = 12.sp,
                color = VmColors.Accent,
                modifier = Modifier.clickable { onAction?.invoke() }.padding(4.dp),
            )
        }
    }
}

@Composable
fun StatusChip(text: String, fg: Color, bg: Color, modifier: Modifier = Modifier) {
    Box(
        modifier = modifier.clip(RoundedCornerShape(99.dp)).background(bg).padding(horizontal = 9.dp, vertical = 4.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(text, fontSize = 11.sp, color = fg, fontWeight = FontWeight.SemiBold)
    }
}

@Composable
fun RoundIconButton(
    iconRes: Int,
    contentDescription: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Box(
        modifier = modifier
            .size(40.dp)
            .clip(CircleShape)
            .background(VmColors.Elev)
            .border(1.dp, VmColors.Border, CircleShape)
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Icon(
            painter = painterResource(iconRes),
            contentDescription = contentDescription,
            tint = VmColors.Sec,
            modifier = Modifier.size(20.dp),
        )
    }
}

@Composable
fun PageHeader(
    title: String,
    subtitle: String? = null,
    onBack: (() -> Unit)? = null,
    trailing: @Composable () -> Unit = {},
) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(top = 8.dp, bottom = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (onBack != null) {
            RoundIconButton(R.drawable.ic_arrow_back, "返回", onBack)
            Spacer(Modifier.size(10.dp))
        }
        Column(Modifier.weight(1f)) {
            Text(title, fontSize = 24.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
            if (!subtitle.isNullOrBlank()) {
                Text(subtitle, fontSize = 12.sp, color = VmColors.Muted)
            }
        }
        trailing()
    }
}

@Composable
fun PillButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    bg: Color = VmColors.Ink,
    fg: Color = VmColors.White,
    enabled: Boolean = true,
    fontSize: Int = 15,
) {
    val shape = RoundedCornerShape(99.dp)
    Box(
        modifier = modifier
            .clip(shape)
            .background(if (enabled) bg else bg.copy(alpha = 0.35f))
            .clickable(enabled = enabled, onClick = onClick)
            .padding(horizontal = 16.dp, vertical = 12.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(text, color = fg, fontSize = fontSize.sp, fontWeight = FontWeight.SemiBold)
    }
}

@Composable
fun SmallTag(text: String, modifier: Modifier = Modifier, fg: Color = VmColors.Sec, bg: Color = VmColors.Elev) {
    Box(
        modifier = modifier.clip(RoundedCornerShape(9.dp)).background(bg).padding(horizontal = 8.dp, vertical = 5.dp),
    ) {
        Text(text, fontSize = 11.sp, color = fg)
    }
}

@Composable
fun InfoRow(label: String, value: String, modifier: Modifier = Modifier) {
    Row(modifier = modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.Top) {
        Text(label, fontSize = 13.sp, color = VmColors.Muted, modifier = Modifier.width(88.dp))
        Text(value, fontSize = 13.sp, color = VmColors.Ink, modifier = Modifier.weight(1f))
    }
}

@Composable
fun ThinDivider(modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().height(1.dp).background(VmColors.Border))
}
