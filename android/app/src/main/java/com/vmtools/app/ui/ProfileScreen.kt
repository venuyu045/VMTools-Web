package com.vmtools.app.ui

import androidx.compose.foundation.background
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
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.BuildConfig
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.AppCache
import com.vmtools.app.data.Session
import com.vmtools.app.data.UserInfo
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.util.Locale

/** 我的：GET /api/auth/me 用户信息 + 服务器与版本 + 退出登录（二次确认防误触）。 */
@Composable
fun ProfileScreen(
    session: Session,
    onLogout: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var state by remember { mutableStateOf<UiState<UserInfo>>(UiState.Loading) }
    var reload by remember { mutableStateOf(0) }
    var confirmLogout by remember { mutableStateOf(false) }
    var cacheClearedMsg by remember { mutableStateOf<String?>(null) }
    var avatarStats by remember { mutableStateOf(BotAvatarCache.CacheStats(0, 0L)) }
    val context = LocalContext.current

    LaunchedEffect(reload, cacheClearedMsg) {
        avatarStats = withContext(Dispatchers.IO) { BotAvatarCache.stats(context) }
    }

    LaunchedEffect(reload) {
        if (state !is UiState.Success) state = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { ApiClient.me(session.baseUrl, session.token) }) {
            is ApiResult.Ok -> state = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) {
                    onUnauthorized("登录已过期，请重新登录")
                } else if (state !is UiState.Success) {
                    state = UiState.Error(r.message)
                }
            }
        }
    }

    val user = (state as? UiState.Success)?.data
    val displayName = user?.displayName?.takeIf { it.isNotBlank() } ?: session.gameId
    val role = user?.role?.takeIf { it.isNotBlank() } ?: session.role

    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp)
            .padding(top = 10.dp, bottom = 20.dp),
    ) {
        PageHeader(
            title = "我的",
            subtitle = "账号与连接信息",
            trailing = { RoundIconButton(R.drawable.ic_refresh, "刷新", onClick = { reload += 1 }) },
        )

        Spacer(Modifier.height(6.dp))
        VmCard(padding = 16.dp, corner = 22.dp) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(
                    Modifier.size(54.dp).clip(RoundedCornerShape(16.dp)).background(VmColors.Ink),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(displayName.take(1).uppercase(), fontSize = 23.sp, fontWeight = FontWeight.Bold, color = VmColors.White)
                }
                Column(Modifier.weight(1f).padding(start = 12.dp)) {
                    Text(displayName, fontSize = 20.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                    Text("Game ID：${user?.gameId?.ifBlank { session.gameId } ?: session.gameId}", fontSize = 12.sp, color = VmColors.Muted)
                }
                StatusChip(roleLabel(role), VmColors.AccentDeep, VmColors.AccentSoft, showDot = false)
            }
        }

        SectionTitle("账号详情")
        when (val s = state) {
            is UiState.Loading -> LoadingView()
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
            is UiState.Success -> {
                val u = s.data
                VmCard(padding = 12.dp) {
                    InfoRow(
                        "用户 ID",
                        shortId(u.id.ifBlank { "—" }),
                        maxLines = 1,
                        onCopy = if (u.id.isNotBlank()) ({ copyToClipboard(context, "用户 ID", u.id) }) else null,
                    )
                    ThinDivider()
                    InfoRow("Game ID", u.gameId.ifBlank { session.gameId }, maxLines = 1)
                    ThinDivider()
                    InfoRow("权限角色", roleLabel(u.role), maxLines = 1)
                    ThinDivider()
                    InfoRow("账号状态", userStatusLabel(u.status), maxLines = 1)
                    ThinDivider()
                    InfoRow("最近上线", formatTime(u.lastSeenAt), maxLines = 1)
                }
            }
        }

        SectionTitle("关于应用")
        VmCard(padding = 14.dp) {
            InfoRow("服务器", session.baseUrl)
            ThinDivider()
            InfoRow("应用版本", "v${BuildConfig.VERSION_NAME}（build ${BuildConfig.VERSION_CODE}）")
            ThinDivider()
            AppUpdateEntry(session = session, onUnauthorized = onUnauthorized)
            ThinDivider()
            InfoRow("实时机制", "终端 1.5s · 扫描进度 0.5s 实时直读 · 页面 1.8s 版本驱动")
            ThinDivider()
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.weight(1f)) {
                    Text("本地头像缓存", fontSize = 13.sp, color = VmColors.Muted)
                    Text(
                        "${avatarStats.count} 张 · ${formatCacheBytes(avatarStats.bytes)}",
                        fontSize = 13.sp,
                        fontWeight = FontWeight.Medium,
                        color = VmColors.Ink,
                    )
                }
                OutlinedPillButton(
                    text = "清理缓存",
                    onClick = {
                        BotAvatarCache.clearAll(context)
                        AppCache.clearAll()
                        cacheClearedMsg = "已清空本地头像与数据缓存"
                    },
                    fontSize = 12,
                )
            }
            cacheClearedMsg?.let { msg ->
                Spacer(Modifier.height(6.dp))
                Text(msg, fontSize = 11.sp, color = VmColors.Success)
            }
        }

        Spacer(Modifier.height(20.dp))
        SoftPillButton(
            text = "退出登录",
            onClick = { confirmLogout = true },
            modifier = Modifier.fillMaxWidth().padding(horizontal = 2.dp),
            fg = VmColors.Danger,
            bg = VmColors.DangerBg,
            fontSize = 15,
        )
        Spacer(Modifier.height(8.dp))
        Text(
            "退出后仅清除本机登录凭据，服务器地址将保留。",
            fontSize = 11.sp,
            color = VmColors.Muted,
            modifier = Modifier.padding(horizontal = 6.dp),
        )
    }

    if (confirmLogout) {
        AlertDialog(
            onDismissRequest = { confirmLogout = false },
            title = { Text("退出登录？") },
            text = { Text("退出后将清除本机 token，回到登录页（服务器地址会保留）。") },
            confirmButton = {
                TextButton(onClick = {
                    confirmLogout = false
                    onLogout()
                }) { Text("确认退出", color = VmColors.Danger) }
            },
            dismissButton = {
                TextButton(onClick = { confirmLogout = false }) { Text("取消") }
            },
        )
    }
}

private fun formatCacheBytes(bytes: Long): String = when {
    bytes >= 1024L * 1024L -> String.format(Locale.US, "%.2f MB", bytes / (1024.0 * 1024.0))
    bytes >= 1024L -> String.format(Locale.US, "%.1f KB", bytes / 1024.0)
    else -> "$bytes B"
}

private fun roleLabel(role: String): String = when (role) {
    "site_admin" -> "站点管理员"
    "admin" -> "管理员"
    "user" -> "普通用户"
    else -> role.ifBlank { "未知" }
}
