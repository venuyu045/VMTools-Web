package com.vmtools.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.BuildConfig
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.Session
import com.vmtools.app.data.SessionStore
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * 登录页：服务器地址（默认 https://www.venusyu045.cn，可改）+ Game ID + 密码。
 * POST /api/auth/login；role 必须是 admin / site_admin，否则提示无权限；token 存 SharedPreferences。
 */
@Composable
fun LoginScreen(
    initialBaseUrl: String,
    initialGameId: String,
    notice: String?,
    onLoggedIn: (Session) -> Unit,
) {
    val context = LocalContext.current
    var baseUrl by remember { mutableStateOf(initialBaseUrl) }
    var gameId by remember { mutableStateOf(initialGameId) }
    var password by remember { mutableStateOf("") }
    var showPassword by remember { mutableStateOf(false) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    fun doLogin() {
        if (loading) return
        val normalized = ApiClient.normalizeBaseUrl(baseUrl)
        if (!ApiClient.isValidBaseUrl(normalized)) {
            error = "服务器地址格式不正确，请填写 http(s):// 开头的地址"
            return
        }
        if (gameId.isBlank() || password.isEmpty()) {
            error = "请填写 Game ID 和密码"
            return
        }
        loading = true
        error = null
        scope.launch {
            val result = withContext(Dispatchers.IO) { ApiClient.login(normalized, gameId.trim(), password) }
            loading = false
            when (result) {
                is ApiResult.Ok -> {
                    val d = result.data
                    if (d.role != "admin" && d.role != "site_admin") {
                        error = "该账号没有管理员权限（role=${d.role}），无法登录 VMTools App"
                    } else {
                        val session = Session(
                            baseUrl = normalized,
                            token = d.token,
                            userId = d.userId,
                            gameId = d.gameId.ifBlank { gameId.trim() },
                            role = d.role,
                        )
                        SessionStore.saveBaseUrl(context, normalized)
                        SessionStore.saveLogin(context, session)
                        onLoggedIn(session)
                    }
                }
                is ApiResult.Err -> error = result.message
            }
        }
    }

    Box(Modifier.fillMaxSize().background(VmColors.Bg)) {
        Column(
            Modifier.fillMaxSize().verticalScroll(rememberScrollState())
                .padding(horizontal = 24.dp).padding(top = 56.dp, bottom = 32.dp),
        ) {
            Box(
                modifier = Modifier.size(56.dp).clip(RoundedCornerShape(18.dp)).background(VmColors.Ink),
                contentAlignment = Alignment.Center,
            ) {
                Text("V", color = VmColors.White, fontSize = 26.sp, fontWeight = FontWeight.Bold)
            }
            Spacer(Modifier.height(18.dp))
            Text("VMTools", fontSize = 32.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
            Text("安卓管理端 · 管理员登录", fontSize = 14.sp, color = VmColors.Sec)

            Spacer(Modifier.height(24.dp))

            if (!notice.isNullOrBlank()) {
                Box(
                    Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(VmColors.WarningBg)
                        .padding(horizontal = 12.dp, vertical = 10.dp),
                ) {
                    Text(notice, fontSize = 13.sp, color = VmColors.Warning)
                }
                Spacer(Modifier.height(12.dp))
            }
            val errText = error
            if (!errText.isNullOrBlank()) {
                Box(
                    Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(VmColors.DangerBg)
                        .padding(horizontal = 12.dp, vertical = 10.dp),
                ) {
                    Text(errText, fontSize = 13.sp, color = VmColors.Danger)
                }
                Spacer(Modifier.height(12.dp))
            }

            OutlinedTextField(
                value = baseUrl,
                onValueChange = { baseUrl = it },
                label = { Text("服务器地址") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(14.dp),
            )
            Spacer(Modifier.height(4.dp))
            Text("默认 https://www.venusyu045.cn，可改（保存到本机）", fontSize = 11.sp, color = VmColors.Muted)

            Spacer(Modifier.height(12.dp))
            OutlinedTextField(
                value = gameId,
                onValueChange = { gameId = it },
                label = { Text("Game ID") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(14.dp),
            )

            Spacer(Modifier.height(12.dp))
            OutlinedTextField(
                value = password,
                onValueChange = { password = it },
                label = { Text("密码") },
                singleLine = true,
                visualTransformation = if (showPassword) VisualTransformation.None else PasswordVisualTransformation(),
                trailingIcon = {
                    Text(
                        if (showPassword) "隐藏" else "显示",
                        fontSize = 12.sp,
                        color = VmColors.Accent,
                        modifier = Modifier.clickable { showPassword = !showPassword }.padding(8.dp),
                    )
                },
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(14.dp),
            )

            Spacer(Modifier.height(22.dp))
            PillButton(
                text = if (loading) "登录中…" else "登录",
                onClick = { doLogin() },
                modifier = Modifier.fillMaxWidth(),
                bg = VmColors.Accent,
                fg = VmColors.White,
                enabled = !loading,
                fontSize = 16,
            )

            Spacer(Modifier.height(18.dp))
            Text(
                "v${BuildConfig.VERSION_NAME} · 仅限 admin / site_admin 账号",
                fontSize = 11.sp,
                color = VmColors.Muted,
            )
        }
    }
}
