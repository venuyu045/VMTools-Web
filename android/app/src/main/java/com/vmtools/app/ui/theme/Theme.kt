package com.vmtools.app.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

/**
 * 与网站 frontend/src/styles/variables.css 亮色主题同源的视觉令牌。
 * 本次优化补充了辅助底色、分割线与语义渐变色，避免各页面硬编码颜色导致不一致。
 */
object VmColors {
    val Bg = Color(0xFFECE9E0)
    val Card = Color(0xFFF6F4EE)
    val Elev = Color(0xFFFCFAF5)
    val Track = Color(0xFFE3DFD5)
    val Ink = Color(0xFF141413)
    val Sec = Color(0xFF5E5B53)
    val Muted = Color(0xFF837F75)
    val Accent = Color(0xFFD97757)
    val AccentDeep = Color(0xFFC46243)
    val AccentSoft = Color(0xFFF2DFD5)
    val Border = Color(0xFFD9D5CB)
    val BorderSubtle = Color(0xFFE5E1D8)
    val Success = Color(0xFF3E704D)
    val SuccessBg = Color(0xFFE6EFE2)
    val Warning = Color(0xFF946519)
    val WarningBg = Color(0xFFF6ECE0)
    val Danger = Color(0xFFBD4035)
    val DangerBg = Color(0xFFF9E6E4)
    val Info = Color(0xFF3B6B82)
    val InfoBg = Color(0xFFE4EFF4)
    val White = Color(0xFFFFFFFF)
    val DarkPreview = Color(0xFF101826)
}

private val VmColorScheme = lightColorScheme(
    primary = VmColors.Accent,
    onPrimary = VmColors.White,
    primaryContainer = VmColors.AccentSoft,
    onPrimaryContainer = VmColors.Ink,
    secondary = VmColors.Ink,
    onSecondary = VmColors.White,
    secondaryContainer = VmColors.Track,
    onSecondaryContainer = VmColors.Ink,
    background = VmColors.Bg,
    onBackground = VmColors.Ink,
    surface = VmColors.Card,
    onSurface = VmColors.Ink,
    surfaceVariant = VmColors.Elev,
    onSurfaceVariant = VmColors.Sec,
    outline = VmColors.Border,
    outlineVariant = VmColors.BorderSubtle,
    error = VmColors.Danger,
    onError = VmColors.White,
    errorContainer = VmColors.DangerBg,
    onErrorContainer = VmColors.Danger,
)

@Composable
fun VMToolsTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = VmColorScheme, content = content)
}
