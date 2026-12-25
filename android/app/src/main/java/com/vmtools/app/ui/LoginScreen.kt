package com.vmtools.app.ui

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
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
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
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
 * 登录页：聚焦 Game ID + 密码，服务器地址默认收起到可展开面板（减少干扰）。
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
    var showServerField by remember { mutableStateOf(false) }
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
            showServerField = true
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
                        SessionStore.saveLogin(context, session)
                        onLoggedIn(session)
                    }
                }
                is ApiResult.Err -> {
                    error = if (result.message.contains("User not approved", ignoreCase = true)) {
                        "账号尚未通过管理员审核，请等待审批后再登录"
                    } else {
                        result.message
                    }
                }
            }
        }
    }

    Box(
        Modifier
            .fillMaxSize()
            .background(VmColors.Bg)
            .statusBarsPadding()
            .navigationBarsPadding()
            .imePadding(),
    ) {
        Column(
            Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 24.dp)
                .padding(top = 64.dp, bottom = 32.dp),
        ) {
            Box(
                modifier = Modifier.size(54.dp).clip(RoundedCornerShape(16.dp)).background(VmColors.Ink),
                contentAlignment = Alignment.Center,
            ) {
                Text("V", color = VmColors.White, fontSize = 26.sp, fontWeight = FontWeight.Bold)
            }
            Spacer(Modifier.height(18.dp))
            Text("VMTools", fontSize = 30.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
            Text("安卓管理端 · 仅限管理员账号登录", fontSize = 13.sp, color = VmColors.Sec)

            Spacer(Modifier.height(22.dp))

            if (!notice.isNullOrBlank()) {
                VmNoticeBanner(notice, tone = NoticeTone.Warning, modifier = Modifier.padding(bottom = 12.dp))
            }
            val errText = error
            if (!errText.isNullOrBlank()) {
                VmNoticeBanner(errText, tone = NoticeTone.Danger, onDismiss = { error = null }, modifier = Modifier.padding(bottom = 12.dp))
            }

            VmCard(padding = 16.dp, corner = 22.dp) {
                OutlinedTextField(
                    value = gameId,
                    onValueChange = { gameId = it },
                    label = { Text("Game ID") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(14.dp),
                    colors = vmTextFieldColors(),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Next),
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
                            fontWeight = FontWeight.Medium,
                            color = VmColors.AccentDeep,
                            modifier = Modifier
                                .clip(RoundedCornerShape(8.dp))
                                .clickable { showPassword = !showPassword }
                                .padding(horizontal = 10.dp, vertical = 6.dp),
                        )
                    },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(14.dp),
                    colors = vmTextFieldColors(),
                    keyboardOptions = KeyboardOptions(
                        keyboardType = KeyboardType.Password,
                        imeAction = ImeAction.Done,
                    ),
                    keyboardActions = KeyboardActions(onDone = { doLogin() }),
                )

                Spacer(Modifier.height(16.dp))
                PillButton(
                    text = if (loading) "登录中…" else "登录",
                    onClick = { doLogin() },
                    modifier = Modifier.fillMaxWidth(),
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !loading,
                    fontSize = 15,
                    verticalPadding = 13.dp,
                )

                Spacer(Modifier.height(12.dp))
                Row(
                    Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .clickable { showServerField = !showServerField }
                        .padding(vertical = 4.dp, horizontal = 2.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        "服务器：${baseUrl.ifBlank { "未填写" }}",
                        fontSize = 11.sp,
                        color = VmColors.Muted,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        if (showServerField) "收起" else "更改",
                        fontSize = 11.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = VmColors.AccentDeep,
                    )
                }

                AnimatedVisibility(visible = showServerField) {
                    Column(Modifier.padding(top = 8.dp)) {
                        OutlinedTextField(
                            value = baseUrl,
                            onValueChange = { baseUrl = it },
                            label = { Text("服务器地址") },
                            placeholder = { Text("https://www.venusyu045.cn", fontSize = 12.sp) },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(14.dp),
                            colors = vmTextFieldColors(),
                        )
                        Spacer(Modifier.height(4.dp))
                        val isCleartext = baseUrl.trim().lowercase().startsWith("http://")
                        Text(
                            if (isCleartext) "⚠️ 当前为 http:// 明文传输，登录密码与令牌存在泄露风险，建议改用 https://"
                            else "默认 https://www.venusyu045.cn，修改后保存到本机",
                            fontSize = 11.sp,
                            color = if (isCleartext) VmColors.Warning else VmColors.Muted,
                        )
                    }
                }
            }

            Spacer(Modifier.height(18.dp))
            Text(
                "v${BuildConfig.VERSION_NAME} · admin / site_admin 专用",
                fontSize = 11.sp,
                color = VmColors.Muted,
                modifier = Modifier.padding(start = 4.dp),
            )
        }
    }
}
