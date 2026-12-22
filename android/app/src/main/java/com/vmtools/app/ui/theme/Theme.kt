package com.vmtools.app.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

/** 与网站 frontend/src/styles/variables.css 的亮色主题同源。 */
object VmColors {
    val Bg = Color(0xFFECE9E0)
    val Card = Color(0xFFF5F3EC)
    val Elev = Color(0xFFFBF9F4)
    val Ink = Color(0xFF141413)
    val Sec = Color(0xFF6B6860)
    val Muted = Color(0xFF8A877D)
    val Accent = Color(0xFFD97757)
    val AccentSoft = Color(0xFFF2DFD5)
    val Border = Color(0xFFD8D5CC)
    val Success = Color(0xFF4A7C59)
    val SuccessBg = Color(0xFFE8EFE4)
    val Warning = Color(0xFF9A6B1F)
    val WarningBg = Color(0xFFF5EDE2)
    val Danger = Color(0xFFC0453A)
    val DangerBg = Color(0xFFF9E8E6)
    val White = Color(0xFFFFFFFF)
    val DarkPreview = Color(0xFF101826)
}

private val VmColorScheme = lightColorScheme(
    primary = VmColors.Accent,
    onPrimary = VmColors.White,
    primaryContainer = VmColors.AccentSoft,
    onPrimaryContainer = VmColors.Ink,
    background = VmColors.Bg,
    onBackground = VmColors.Ink,
    surface = VmColors.Card,
    onSurface = VmColors.Ink,
    surfaceVariant = VmColors.Elev,
    onSurfaceVariant = VmColors.Sec,
    outline = VmColors.Border,
    error = VmColors.Danger,
)

@Composable
fun VMToolsTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = VmColorScheme, content = content)
}
