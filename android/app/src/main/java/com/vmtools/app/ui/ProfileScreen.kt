package com.vmtools.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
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
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.BuildConfig
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.Session
import com.vmtools.app.data.UserInfo
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** 我的：GET /api/auth/me 用户信息 + 服务器地址 + 版本 + 退出登录。 */
@Composable
fun ProfileScreen(
    session: Session,
    onLogout: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var state by remember { mutableStateOf<UiState<UserInfo>>(UiState.Loading) }
    var reload by remember { mutableStateOf(0) }

    LaunchedEffect(reload) {
        if (state !is UiState.Success) state = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { ApiClient.me(session.baseUrl, session.token) }) {
            is ApiResult.Ok -> state = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else state = UiState.Error(r.message)
            }
        }
    }

    val user = when (val s = state) {
        is UiState.Success -> s.data
        else -> null
    }
    val displayName = user?.displayName?.takeIf { it.isNotBlank() } ?: session.gameId
    val role = user?.role?.takeIf { it.isNotBlank() } ?: session.role

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp).padding(top = 10.dp, bottom = 28.dp),
    ) {
        PageHeader(
            title = "我的",
            subtitle = "账号信息",
            trailing = { RoundIconButton(R.drawable.ic_refresh, "刷新", onClick = { reload += 1 }) },
        )

        VmCard(padding = 18.dp) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(
                    Modifier.size(56.dp).clip(RoundedCornerShape(18.dp)).background(VmColors.Ink),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(displayName.take(1).uppercase(), fontSize = 24.sp, fontWeight = FontWeight.Bold, color = VmColors.White)
                }
                Column(Modifier.weight(1f).padding(start = 12.dp)) {
                    Text(displayName, fontSize = 22.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                    Text("Game ID：${user?.gameId?.ifBlank { session.gameId } ?: session.gameId}", fontSize = 12.sp, color = VmColors.Muted)
                }
                StatusChip(roleLabel(role), VmColors.Accent, VmColors.AccentSoft)
            }
        }

        Spacer(Modifier.height(12.dp))
        when (val s = state) {
            is UiState.Loading -> LoadingView()
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
            is UiState.Success -> {
                val u = s.data
                VmCard(padding = 14.dp) {
                    InfoRow("用户 ID", u.id.ifBlank { "—" })
                    InfoRow("Game ID", u.gameId.ifBlank { session.gameId })
                    InfoRow("角色", roleLabel(u.role))
                    InfoRow("状态", u.status.ifBlank { "—" })
                    InfoRow("最近上线", formatTime(u.lastSeenAt))
                }
            }
        }

        Spacer(Modifier.height(12.dp))
        VmCard(padding = 14.dp) {
            InfoRow("服务器", session.baseUrl)
            InfoRow("应用版本", "v${BuildConfig.VERSION_NAME}（${BuildConfig.VERSION_CODE}）")
            InfoRow("数据刷新", "各页面点刷新按钮 / 地图画每 5 秒自动刷新")
        }

        Spacer(Modifier.height(18.dp))
        PillButton(
            text = "退出登录",
            onClick = onLogout,
            modifier = Modifier.fillMaxWidth(),
            bg = VmColors.Danger,
            fg = VmColors.White,
            fontSize = 16,
        )
        Spacer(Modifier.height(10.dp))
        Text("退出后将清除本机 token，回到登录页（服务器地址保留）", fontSize = 11.sp, color = VmColors.Muted)
    }
}

private fun roleLabel(role: String): String = when (role) {
    "site_admin" -> "站点管理员"
    "admin" -> "管理员"
    "user" -> "普通用户"
    else -> role.ifBlank { "未知" }
}
