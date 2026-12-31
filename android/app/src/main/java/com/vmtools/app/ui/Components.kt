package com.vmtools.app.ui

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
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
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextFieldColors
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.delay

/** 页面数据加载状态：加载中 / 成功 / 失败（可重试）。 */
sealed interface UiState<out T> {
    data object Loading : UiState<Nothing>
    data class Success<T>(val data: T) : UiState<T>
    data class Error(val message: String) : UiState<Nothing>
}

/** 反馈横幅等级。 */
enum class NoticeTone { Success, Warning, Danger, Info }

/** 统一输入框配色（匹配暖米色背景 + 陶土橙聚焦态）。 */
@Composable
fun vmTextFieldColors(): TextFieldColors = OutlinedTextFieldDefaults.colors(
    focusedBorderColor = VmColors.Accent,
    unfocusedBorderColor = VmColors.Border,
    disabledBorderColor = VmColors.BorderSubtle,
    focusedLabelColor = VmColors.Accent,
    unfocusedLabelColor = VmColors.Muted,
    cursorColor = VmColors.Accent,
    focusedContainerColor = VmColors.Elev,
    unfocusedContainerColor = VmColors.Elev,
    disabledContainerColor = VmColors.Track.copy(alpha = 0.5f),
    focusedTextColor = VmColors.Ink,
    unfocusedTextColor = VmColors.Ink,
    disabledTextColor = VmColors.Muted,
)

/** 统一 Switch 配色（避免默认紫色与暖色主题割裂）。 */
@Composable
fun vmSwitchColors() = SwitchDefaults.colors(
    checkedThumbColor = VmColors.White,
    checkedTrackColor = VmColors.Accent,
    checkedBorderColor = VmColors.Accent,
    uncheckedThumbColor = VmColors.Muted,
    uncheckedTrackColor = VmColors.Track,
    uncheckedBorderColor = VmColors.Border,
)

/** 统一进度条（支持已完成、剩余与异常态区分，使用 material3 1.2.0 lambda progress API）。 */
@Composable
fun VmProgressBar(
    progress: Float,
    modifier: Modifier = Modifier,
    height: Dp = 7.dp,
    color: Color = VmColors.Accent,
    trackColor: Color = VmColors.Track,
    errorTailFraction: Float = 0f,
    errorColor: Color = VmColors.Danger.copy(alpha = 0.45f),
) {
    val safeProgress = if (progress.isFinite()) progress else 0f
    val clamped = safeProgress.coerceIn(0f, 1f)
    val safeErr = if (errorTailFraction.isFinite()) errorTailFraction else 0f
    val errTail = safeErr.coerceIn(0f, (1f - clamped).coerceAtLeast(0f))
    if (errTail <= 0.001f) {
        LinearProgressIndicator(
            progress = { clamped },
            modifier = modifier.fillMaxWidth().height(height).clip(RoundedCornerShape(99.dp)),
            color = color,
            trackColor = trackColor,
        )
    } else {
        // 明确区分已完成 / 异常待补 / 剩余三段（按实际比例分配宽度）
        val remain = (1f - clamped - errTail).coerceAtLeast(0f)
        Row(
            modifier = modifier.fillMaxWidth().height(height).clip(RoundedCornerShape(99.dp)).background(trackColor),
        ) {
            if (clamped > 0f) {
                Box(Modifier.weight(clamped).height(height).background(color))
            }
            Box(Modifier.weight(errTail).height(height).background(errorColor))
            if (remain > 0.001f) {
                Spacer(Modifier.weight(remain).height(height))
            }
        }
    }
}

@Composable
fun LoadingView(modifier: Modifier = Modifier, text: String = "加载中…") {
    Box(modifier.fillMaxWidth().padding(vertical = 56.dp), contentAlignment = Alignment.Center) {
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            CircularProgressIndicator(color = VmColors.Accent, strokeWidth = 3.dp, modifier = Modifier.size(30.dp))
            Spacer(Modifier.height(10.dp))
            Text(text, color = VmColors.Muted, fontSize = 13.sp)
        }
    }
}

@Composable
fun ErrorView(message: String, onRetry: () -> Unit, modifier: Modifier = Modifier) {
    Column(
        modifier = modifier.fillMaxWidth().padding(horizontal = 24.dp, vertical = 40.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Box(
            Modifier.size(44.dp).clip(CircleShape).background(VmColors.DangerBg),
            contentAlignment = Alignment.Center,
        ) {
            Text("!", fontSize = 20.sp, fontWeight = FontWeight.Bold, color = VmColors.Danger)
        }
        Spacer(Modifier.height(10.dp))
        Text("加载失败", fontSize = 16.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
        Spacer(Modifier.height(6.dp))
        Text(message, fontSize = 13.sp, color = VmColors.Muted, textAlign = TextAlign.Center)
        Spacer(Modifier.height(16.dp))
        PillButton(text = "重新加载", onClick = onRetry, bg = VmColors.Accent, fg = VmColors.White)
    }
}

@Composable
fun EmptyView(text: String, modifier: Modifier = Modifier, hint: String? = null) {
    Column(
        modifier = modifier.fillMaxWidth().padding(vertical = 40.dp, horizontal = 24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(text, fontSize = 14.sp, fontWeight = FontWeight.Medium, color = VmColors.Sec, textAlign = TextAlign.Center)
        if (!hint.isNullOrBlank()) {
            Spacer(Modifier.height(4.dp))
            Text(hint, fontSize = 12.sp, color = VmColors.Muted, textAlign = TextAlign.Center)
        }
    }
}

/**
 * 统一提示横幅（支持成功/警告/危险/信息四种色调与可选关闭按钮）。
 */
@Composable
fun VmNoticeBanner(
    text: String,
    tone: NoticeTone = NoticeTone.Info,
    modifier: Modifier = Modifier,
    onDismiss: (() -> Unit)? = null,
) {
    val (bg, fg, dot) = when (tone) {
        NoticeTone.Success -> Triple(VmColors.SuccessBg, VmColors.Success, VmColors.Success)
        NoticeTone.Warning -> Triple(VmColors.WarningBg, VmColors.Warning, VmColors.Warning)
        NoticeTone.Danger -> Triple(VmColors.DangerBg, VmColors.Danger, VmColors.Danger)
        NoticeTone.Info -> Triple(VmColors.InfoBg, VmColors.Info, VmColors.Info)
    }
    Row(
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(bg)
            .border(1.dp, fg.copy(alpha = 0.16f), RoundedCornerShape(12.dp))
            .padding(start = 12.dp, end = if (onDismiss != null) 4.dp else 12.dp, top = 8.dp, bottom = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(7.dp).clip(CircleShape).background(dot))
        Spacer(Modifier.width(8.dp))
        Text(
            text = text,
            fontSize = 12.sp,
            lineHeight = 17.sp,
            color = fg,
            modifier = Modifier.weight(1f),
        )
        if (onDismiss != null) {
            Box(
                Modifier.size(28.dp).clip(CircleShape).clickable(onClick = onDismiss),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    painter = painterResource(R.drawable.ic_close),
                    contentDescription = "关闭提示",
                    tint = fg.copy(alpha = 0.75f),
                    modifier = Modifier.size(14.dp),
                )
            }
        }
    }
}

/**
 * 悬浮反馈条（用于页面底部操作后仍能让用户一眼看见结果，成功态 3.2s 自动关闭）。
 */
@Composable
fun VmFloatingToast(
    text: String?,
    tone: NoticeTone,
    onDismiss: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val currentOnDismiss by rememberUpdatedState(onDismiss)
    LaunchedEffect(text, tone) {
        if (!text.isNullOrBlank() && tone != NoticeTone.Danger) {
            delay(3200)
            currentOnDismiss()
        }
    }
    AnimatedVisibility(
        visible = !text.isNullOrBlank(),
        enter = fadeIn() + expandVertically(),
        exit = fadeOut() + shrinkVertically(),
        modifier = modifier,
    ) {
        if (!text.isNullOrBlank()) {
            VmNoticeBanner(
                text = text,
                tone = tone,
                onDismiss = onDismiss,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 6.dp),
            )
        }
    }
}

/**
 * 本地缓存提示条（先读缓存秒开 → 后台更新）：
 * - 正在更新：「缓存于 MM-dd HH:mm · 正在更新…」
 * - 更新失败（保留旧数据）：「更新失败：xxx · 已显示缓存」
 */
@Composable
fun CacheBanner(
    savedAt: Long,
    updating: Boolean,
    error: String? = null,
    modifier: Modifier = Modifier,
) {
    val failed = !error.isNullOrBlank()
    val tone = if (failed) NoticeTone.Danger else NoticeTone.Warning
    val text = when {
        failed -> "更新失败：$error · 已显示缓存（${formatCacheTime(savedAt)}）"
        updating -> "已显示缓存（${formatCacheTime(savedAt)}）· 正在同步…"
        else -> "缓存于 ${formatCacheTime(savedAt)}"
    }
    VmNoticeBanner(text = text, tone = tone, modifier = modifier.padding(vertical = 4.dp))
}

@Composable
fun VmCard(
    modifier: Modifier = Modifier,
    padding: Dp = 14.dp,
    corner: Dp = 20.dp,
    borderColor: Color = VmColors.Border,
    bgColor: Color = VmColors.Card,
    onClick: (() -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    val shape = RoundedCornerShape(corner)
    Column(
        modifier = modifier
            .fillMaxWidth()
            .clip(shape)
            .background(bgColor)
            .border(1.dp, borderColor, shape)
            .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier)
            .padding(padding),
        content = content,
    )
}

/** 可折叠卡片：把低频配置项收起来，避免手机端表单一滑十屏。 */
@Composable
fun VmExpandableCard(
    title: String,
    subtitle: String? = null,
    expanded: Boolean,
    onToggle: () -> Unit,
    modifier: Modifier = Modifier,
    badge: String? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    val arrowRot by animateFloatAsState(targetValue = if (expanded) 180f else 0f, label = "expand_arrow")
    VmCard(modifier = modifier, padding = 0.dp, corner = 18.dp) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .clickable(onClick = onToggle)
                .padding(horizontal = 14.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(title, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                    if (!badge.isNullOrBlank()) {
                        Spacer(Modifier.width(6.dp))
                        SmallTag(badge, fg = VmColors.Accent, bg = VmColors.AccentSoft)
                    }
                }
                if (!subtitle.isNullOrBlank()) {
                    Text(subtitle, fontSize = 11.sp, color = VmColors.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
            Icon(
                painter = painterResource(R.drawable.ic_expand_more),
                contentDescription = if (expanded) "收起" else "展开",
                tint = VmColors.Muted,
                modifier = Modifier.size(20.dp).rotate(arrowRot),
            )
        }
        AnimatedVisibility(visible = expanded) {
            Column(Modifier.fillMaxWidth().padding(start = 14.dp, end = 14.dp, bottom = 14.dp)) {
                ThinDivider(Modifier.padding(bottom = 10.dp))
                content()
            }
        }
    }
}

/** 统一开关行（标题 + 辅助说明 + 主题色 Switch）。 */
@Composable
fun VmSwitchRow(
    title: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
    subtitle: String? = null,
    enabled: Boolean = true,
) {
    Row(
        modifier = modifier
            .fillMaxWidth()
            .clickable(enabled = enabled) { onCheckedChange(!checked) }
            .padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f).padding(end = 10.dp)) {
            Text(title, fontSize = 14.sp, fontWeight = FontWeight.Medium, color = if (enabled) VmColors.Ink else VmColors.Muted)
            if (!subtitle.isNullOrBlank()) {
                Text(subtitle, fontSize = 11.sp, color = VmColors.Muted)
            }
        }
        Switch(
            checked = checked,
            onCheckedChange = onCheckedChange,
            enabled = enabled,
            colors = vmSwitchColors(),
        )
    }
}

/** 统一分段选择器（适用于 2–4 个平级子视图切换）。 */
@Composable
fun VmSegmentedControl(
    options: List<String>,
    selectedIndex: Int,
    onSelect: (Int) -> Unit,
    modifier: Modifier = Modifier,
) {
    val containerShape = RoundedCornerShape(14.dp)
    Row(
        modifier = modifier
            .fillMaxWidth()
            .clip(containerShape)
            .background(VmColors.Track)
            .border(1.dp, VmColors.BorderSubtle, containerShape)
            .padding(3.dp),
        horizontalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        options.forEachIndexed { idx, label ->
            val on = idx == selectedIndex
            val itemShape = RoundedCornerShape(11.dp)
            Box(
                modifier = Modifier
                    .weight(1f)
                    .heightIn(min = 36.dp)
                    .clip(itemShape)
                    .background(if (on) VmColors.Elev else Color.Transparent)
                    .then(if (on) Modifier.border(1.dp, VmColors.BorderSubtle, itemShape) else Modifier)
                    .clickable { onSelect(idx) }
                    .padding(horizontal = 6.dp, vertical = 6.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    text = label,
                    fontSize = 12.sp,
                    fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal,
                    color = if (on) VmColors.Ink else VmColors.Sec,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

/** 统一筛选 / 模式胶囊芯片。 */
@Composable
fun VmFilterChip(
    text: String,
    selected: Boolean,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    onClick: () -> Unit,
) {
    val shape = RoundedCornerShape(99.dp)
    val bg = if (selected) VmColors.AccentSoft else VmColors.Elev
    val border = if (selected) VmColors.Accent.copy(alpha = 0.55f) else VmColors.Border
    val fg = when {
        !enabled -> VmColors.Muted.copy(alpha = 0.5f)
        selected -> VmColors.AccentDeep
        else -> VmColors.Sec
    }
    Box(
        modifier = modifier
            .heightIn(min = 34.dp)
            .clip(shape)
            .background(bg)
            .border(1.dp, border, shape)
            .clickable(enabled = enabled, onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 6.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = text,
            fontSize = 12.sp,
            color = fg,
            fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
fun SectionTitle(
    title: String,
    modifier: Modifier = Modifier,
    actionLabel: String? = null,
    onAction: (() -> Unit)? = null,
) {
    Row(
        modifier = modifier.fillMaxWidth().padding(top = 14.dp, bottom = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(title, fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, modifier = Modifier.weight(1f))
        if (actionLabel != null && onAction != null) {
            Text(
                actionLabel,
                fontSize = 12.sp,
                fontWeight = FontWeight.SemiBold,
                color = VmColors.AccentDeep,
                modifier = Modifier
                    .clip(RoundedCornerShape(99.dp))
                    .clickable { onAction() }
                    .padding(horizontal = 8.dp, vertical = 4.dp),
            )
        }
    }
}

@Composable
fun StatusChip(
    text: String,
    fg: Color,
    bg: Color,
    modifier: Modifier = Modifier,
    showDot: Boolean = true,
) {
    Row(
        modifier = modifier
            .clip(RoundedCornerShape(99.dp))
            .background(bg)
            .padding(horizontal = 9.dp, vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (showDot) {
            Box(Modifier.size(6.dp).clip(CircleShape).background(fg))
            Spacer(Modifier.width(5.dp))
        }
        Text(text, fontSize = 11.sp, color = fg, fontWeight = FontWeight.SemiBold, maxLines = 1)
    }
}

@Composable
fun RoundIconButton(
    iconRes: Int,
    contentDescription: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    size: Dp = 38.dp,
    tint: Color = VmColors.Sec,
    bg: Color = VmColors.Elev,
    borderColor: Color = VmColors.Border,
) {
    Box(
        modifier = modifier
            .size(size)
            .clip(CircleShape)
            .background(bg)
            .border(1.dp, borderColor, CircleShape)
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Icon(
            painter = painterResource(iconRes),
            contentDescription = contentDescription,
            tint = tint,
            modifier = Modifier.size(18.dp),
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
        modifier = Modifier.fillMaxWidth().padding(top = 6.dp, bottom = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (onBack != null) {
            RoundIconButton(R.drawable.ic_arrow_back, "返回", onBack)
            Spacer(Modifier.size(10.dp))
        }
        Column(Modifier.weight(1f).padding(end = 6.dp)) {
            Text(
                title,
                fontSize = 21.sp,
                fontWeight = FontWeight.Bold,
                color = VmColors.Ink,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (!subtitle.isNullOrBlank()) {
                Text(
                    subtitle,
                    fontSize = 11.sp,
                    color = VmColors.Muted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
        trailing()
    }
}

/** 实心主操作胶囊按钮。 */
@Composable
fun PillButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    bg: Color = VmColors.Ink,
    fg: Color = VmColors.White,
    enabled: Boolean = true,
    fontSize: Int = 14,
    verticalPadding: Dp = 10.dp,
    horizontalPadding: Dp = 14.dp,
) {
    val shape = RoundedCornerShape(99.dp)
    Box(
        modifier = modifier
            .heightIn(min = 38.dp)
            .clip(shape)
            .background(if (enabled) bg else bg.copy(alpha = 0.35f))
            .clickable(enabled = enabled, onClick = onClick)
            .padding(horizontal = horizontalPadding, vertical = verticalPadding),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = text,
            color = if (enabled) fg else fg.copy(alpha = 0.78f),
            fontSize = fontSize.sp,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

/** 描边次级操作按钮（视觉更轻，避免卡片满屏大色块）。 */
@Composable
fun OutlinedPillButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    fg: Color = VmColors.Ink,
    borderColor: Color = VmColors.Border,
    bg: Color = VmColors.Elev,
    enabled: Boolean = true,
    fontSize: Int = 13,
    horizontalPadding: Dp = 12.dp,
    verticalPadding: Dp = 8.dp,
) {
    val shape = RoundedCornerShape(99.dp)
    Box(
        modifier = modifier
            .heightIn(min = if (verticalPadding < 8.dp) 32.dp else 38.dp)
            .clip(shape)
            .background(if (enabled) bg else bg.copy(alpha = 0.5f))
            .border(1.dp, if (enabled) borderColor else VmColors.BorderSubtle, shape)
            .clickable(enabled = enabled, onClick = onClick)
            .padding(horizontal = horizontalPadding, vertical = verticalPadding),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = text,
            color = if (enabled) fg else VmColors.Muted.copy(alpha = 0.6f),
            fontSize = fontSize.sp,
            fontWeight = FontWeight.Medium,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

/** 柔和底色强调按钮（用于辅助高频动作或轻危险动作）。 */
@Composable
fun SoftPillButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    fg: Color = VmColors.AccentDeep,
    bg: Color = VmColors.AccentSoft,
    enabled: Boolean = true,
    fontSize: Int = 13,
) {
    val shape = RoundedCornerShape(99.dp)
    Box(
        modifier = modifier
            .heightIn(min = 38.dp)
            .clip(shape)
            .background(if (enabled) bg else bg.copy(alpha = 0.45f))
            .clickable(enabled = enabled, onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 8.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = text,
            color = if (enabled) fg else fg.copy(alpha = 0.5f),
            fontSize = fontSize.sp,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
fun SmallTag(
    text: String,
    modifier: Modifier = Modifier,
    fg: Color = VmColors.Sec,
    bg: Color = VmColors.Elev,
) {
    Box(
        modifier = modifier
            .clip(RoundedCornerShape(8.dp))
            .background(bg)
            .border(1.dp, fg.copy(alpha = 0.08f), RoundedCornerShape(8.dp))
            .padding(horizontal = 7.dp, vertical = 3.dp),
    ) {
        Text(text, fontSize = 11.sp, color = fg, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
fun InfoRow(
    label: String,
    value: String,
    modifier: Modifier = Modifier,
    valueColor: Color = VmColors.Ink,
    maxLines: Int = Int.MAX_VALUE,
    onCopy: (() -> Unit)? = null,
) {
    Row(
        modifier = modifier.fillMaxWidth().padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            label,
            fontSize = 12.sp,
            color = VmColors.Muted,
            modifier = Modifier.width(80.dp),
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        Text(
            value,
            fontSize = 13.sp,
            color = valueColor,
            maxLines = maxLines,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        if (onCopy != null) {
            Spacer(Modifier.width(4.dp))
            Box(
                Modifier
                    .size(28.dp)
                    .clip(CircleShape)
                    .clickable(onClick = onCopy),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    painter = painterResource(R.drawable.ic_copy),
                    contentDescription = "复制$label",
                    tint = VmColors.Muted,
                    modifier = Modifier.size(14.dp),
                )
            }
        }
    }
}

@Composable
fun ThinDivider(modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().height(1.dp).background(VmColors.BorderSubtle))
}
