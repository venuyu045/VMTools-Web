package com.vmtools.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.BotAccountConfig
import com.vmtools.app.data.BotAccountProfile
import com.vmtools.app.data.BotManageApi
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/** 登录方式（与网页版账号表单的五选一完全一致，顺序同网页下拉）。 */
private val accountAuthTypes: List<Pair<String, String>> = listOf(
    "offline" to "离线模式",
    "microsoft" to "Microsoft 正版",
    "mojang" to "Mojang",
    "yggdrasil" to "Yggdrasil / 皮肤站",
    "custom" to "自定义认证",
)

private fun accountAuthTypeLabel(value: String): String =
    accountAuthTypes.firstOrNull { it.first == value }?.second ?: value.ifBlank { "未知" }

/**
 * v0.3.0 账号 tab（网页 BotManageView「账号」段的全量移植）：
 * - GET /api/mcc/instances/{id}/account-config → 填充账号配置表单
 * - 「保存」→ PUT .../account-config（password 留空则不传该字段）
 * - 「保存并重启」→ 保存成功后再 POST .../{id}/restart
 * - 账号模板：GET .../account-profiles 列表 → 选择 + 「应用模板」（POST .../account-config/apply-profile）
 *   + 「新建模板」（POST .../account-profiles）
 * - 401 → onUnauthorized；其它错误中文提示，不崩溃。
 */
@Composable
fun BotAccountTab(
    session: Session,
    item: MfBotItem,
    onUnauthorized: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val iid = item.instanceId
    val scope = rememberCoroutineScope()

    var reload by remember(iid) { mutableStateOf(0) }
    var state by remember(iid) { mutableStateOf<UiState<BotAccountConfig>>(UiState.Loading) }

    // 账号配置表单字段（与 GET account-config 返回一一对应）
    var authType by remember(iid) { mutableStateOf("offline") }
    var username by remember(iid) { mutableStateOf("") }
    var password by remember(iid) { mutableStateOf("") }
    var passwordSet by remember(iid) { mutableStateOf(false) }
    var authServerUrl by remember(iid) { mutableStateOf("") }
    var authApiPath by remember(iid) { mutableStateOf("") }
    var authlibInjectorPath by remember(iid) { mutableStateOf("") }
    var mcServerHost by remember(iid) { mutableStateOf("") }
    var mcServerPort by remember(iid) { mutableStateOf("25565") }
    var mcVersion by remember(iid) { mutableStateOf("") }
    var mcpPort by remember(iid) { mutableStateOf(0) }

    var busy by remember(iid) { mutableStateOf(false) }
    var message by remember(iid) { mutableStateOf<String?>(null) }
    var errorMsg by remember(iid) { mutableStateOf<String?>(null) }
    var diffText by remember(iid) { mutableStateOf("") }
    var confirmRestart by remember(iid) { mutableStateOf(false) }

    // 账号模板列表
    var profiles by remember(iid) { mutableStateOf<List<BotAccountProfile>>(emptyList()) }
    var profilesLoading by remember(iid) { mutableStateOf(true) }
    var profilesErr by remember(iid) { mutableStateOf<String?>(null) }
    var profilesReload by remember(iid) { mutableStateOf(0) }
    var selectedProfileId by remember(iid) { mutableStateOf(item.accountProfileId) }
    var showCreateDialog by remember(iid) { mutableStateOf(false) }
    var createBusy by remember(iid) { mutableStateOf(false) }
    var createError by remember(iid) { mutableStateOf<String?>(null) }

    /** 把接口返回的账号配置写回表单（密码永远清空，只留 passwordSet 占位）。 */
    val fillForm: (BotAccountConfig) -> Unit = { c ->
        authType = accountAuthTypes.firstOrNull { it.first == c.authType }?.first ?: "offline"
        username = c.username
        password = ""
        passwordSet = c.passwordSet
        authServerUrl = c.authServerUrl
        authApiPath = c.authApiPath
        authlibInjectorPath = c.authlibInjectorPath
        mcServerHost = c.mcServerHost
        mcServerPort = c.mcServerPort.toString()
        mcVersion = c.mcVersion
        mcpPort = c.mcpPort
    }

    LaunchedEffect(iid, reload) {
        state = UiState.Loading
        val r = withContext(Dispatchers.IO) {
            BotManageApi.getAccountConfig(session.baseUrl, session.token, iid)
        }
        when (r) {
            is ApiResult.Ok -> {
                fillForm(r.data)
                state = UiState.Success(r.data)
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else state = UiState.Error(if (r.code == 403) "没有权限访问该实例的账号配置" else r.message)
            }
        }
    }

    LaunchedEffect(iid, profilesReload) {
        profilesLoading = true
        val r = withContext(Dispatchers.IO) {
            BotManageApi.listAccountProfiles(session.baseUrl, session.token)
        }
        profilesLoading = false
        when (r) {
            is ApiResult.Ok -> {
                profiles = r.data
                profilesErr = null
                if (selectedProfileId.isNotBlank() && r.data.none { it.profileId == selectedProfileId }) {
                    selectedProfileId = ""
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else profilesErr = r.message
            }
        }
    }

    fun validateAccountForm(): Boolean {
        if (username.isBlank()) {
            errorMsg = "请填写用户名"
            return false
        }
        val p = mcServerPort.trim().toIntOrNull()
        if (p == null || p !in 1..65535) {
            errorMsg = "服务器端口须为 1-65535 的整数"
            return false
        }
        return true
    }

    fun buildAccountBody(): JSONObject {
        val body = JSONObject()
            .put("auth_type", authType)
            .put("username", username.trim())
            .put("auth_server_url", authServerUrl.trim())
            .put("auth_api_path", authApiPath.trim())
            .put("authlib_injector_path", authlibInjectorPath.trim())
            .put("mc_server_host", mcServerHost.trim())
            .put("mc_server_port", mcServerPort.trim().toInt())
            .put("mc_version", mcVersion.trim())
        // 密码留空 = 不修改（不传 password 字段，后端保留原密码）
        if (password.isNotBlank()) body.put("password", password)
        return body
    }

    fun saveAccount(restartAfter: Boolean) {
        if (busy || !validateAccountForm()) return
        val body = buildAccountBody()
        busy = true
        message = null
        errorMsg = null
        scope.launch {
            val save = withContext(Dispatchers.IO) {
                BotManageApi.saveAccountConfig(session.baseUrl, session.token, iid, body)
            }
            when (save) {
                is ApiResult.Err -> {
                    busy = false
                    if (save.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else errorMsg = "保存失败：${save.message}"
                }
                is ApiResult.Ok -> {
                    fillForm(save.data.config)
                    state = UiState.Success(save.data.config)
                    diffText = save.data.diff
                    if (restartAfter) {
                        val rr = withContext(Dispatchers.IO) {
                            ApiClient.instanceAction(session.baseUrl, session.token, iid, "restart")
                        }
                        busy = false
                        when (rr) {
                            is ApiResult.Ok -> message = "配置已保存，已发送重启指令"
                            is ApiResult.Err ->
                                if (rr.code == 401) onUnauthorized("登录已过期，请重新登录")
                                else errorMsg = "配置已保存，但重启失败：${rr.message}"
                        }
                    } else {
                        busy = false
                        message = if (save.data.restartRequired) "配置已保存（建议重启）" else "配置已保存"
                    }
                }
            }
        }
    }

    fun applySelectedProfile() {
        val pid = selectedProfileId
        if (pid.isBlank() || busy) return
        busy = true
        message = null
        errorMsg = null
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                BotManageApi.applyAccountProfile(session.baseUrl, session.token, iid, pid)
            }
            busy = false
            when (r) {
                is ApiResult.Ok -> {
                    fillForm(r.data.config)
                    state = UiState.Success(r.data.config)
                    diffText = r.data.diff
                    message = "账号模板已应用，建议重启 MCC 生效"
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else errorMsg = "应用模板失败：${r.message}"
                }
            }
        }
    }

    fun createProfile(d: AccountProfileDraft) {
        if (createBusy) return
        val port = d.mcServerPort.trim().toIntOrNull()
        if (port == null || port !in 1..65535) {
            createError = "服务器端口须为 1-65535 的整数"
            return
        }
        val body = JSONObject()
            .put("name", d.name.trim())
            .put("auth_type", d.authType)
            .put("username", d.username.trim())
            .put("auth_server_url", d.authServerUrl.trim())
            .put("auth_api_path", d.authApiPath.trim())
            .put("authlib_injector_path", d.authlibInjectorPath.trim())
            .put("mc_server_host", d.mcServerHost.trim())
            .put("mc_server_port", port)
            .put("mc_version", d.mcVersion.trim())
        if (d.password.isNotBlank()) body.put("password", d.password)
        createBusy = true
        createError = null
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                BotManageApi.createAccountProfile(session.baseUrl, session.token, body)
            }
            createBusy = false
            when (r) {
                is ApiResult.Ok -> {
                    profiles = profiles + r.data
                    selectedProfileId = r.data.profileId
                    showCreateDialog = false
                    message = "账号模板已创建"
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else createError = "创建失败：${r.message}"
                }
            }
        }
    }

    Column(modifier = modifier.fillMaxWidth().padding(bottom = 24.dp)) {
        SectionTitle("账号配置")
        when (val s = state) {
            is UiState.Loading -> LoadingView()
            is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
            is UiState.Success -> {
                VmCard(padding = 14.dp) {
                    Text("登录方式", fontSize = 13.sp, color = VmColors.Sec, fontWeight = FontWeight.SemiBold)
                    Spacer(Modifier.height(4.dp))
                    AccountAuthTypeChips(authType) { authType = it }
                    Spacer(Modifier.height(8.dp))

                    AccountTextField("用户名 / 邮箱", username, { username = it })
                    AccountTextField(
                        label = "密码",
                        value = password,
                        onValueChange = { password = it },
                        placeholder = if (passwordSet) "已保存；留空则不修改" else "可选",
                        password = true,
                    )
                    AccountTextField("认证服务器", authServerUrl, { authServerUrl = it }, placeholder = "https://auth.example.com")
                    AccountTextField("API Path", authApiPath, { authApiPath = it }, placeholder = "/api/yggdrasil")
                    AccountTextField("Authlib Injector", authlibInjectorPath, { authlibInjectorPath = it }, placeholder = "authlib-injector.jar 路径")
                    AccountTextField("MC 服务器", mcServerHost, { mcServerHost = it }, placeholder = "play.example.com")
                    AccountTextField(
                        label = "服务器端口",
                        value = mcServerPort,
                        onValueChange = { v -> mcServerPort = v.filter { it.isDigit() }.take(5) },
                        keyboardType = KeyboardType.Number,
                    )
                    AccountTextField("游戏版本", mcVersion, { mcVersion = it })
                    AccountTextField(
                        label = "MCP 端口（只读）",
                        value = mcpPort.toString(),
                        onValueChange = {},
                        enabled = false,
                        readOnly = true,
                    )

                    val msg = message
                    if (!msg.isNullOrBlank()) AccountNotice(msg, danger = false)
                    val err = errorMsg
                    if (!err.isNullOrBlank()) AccountNotice(err, danger = true)
                    if (diffText.isNotBlank()) AccountDiffBox(diffText)

                    Spacer(Modifier.height(6.dp))
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        PillButton(
                            text = "保存",
                            onClick = { saveAccount(false) },
                            modifier = Modifier.weight(1f).heightIn(min = 44.dp),
                            enabled = !busy,
                            fontSize = 14,
                        )
                        PillButton(
                            text = "保存并重启",
                            onClick = { if (validateAccountForm()) confirmRestart = true },
                            modifier = Modifier.weight(1f).heightIn(min = 44.dp),
                            bg = VmColors.Warning,
                            enabled = !busy,
                            fontSize = 14,
                        )
                    }
                }
            }
        }

        SectionTitle("账号模板")
        when {
            profilesLoading && profiles.isEmpty() -> Text(
                "账号模板加载中…",
                fontSize = 12.sp,
                color = VmColors.Muted,
                modifier = Modifier.padding(vertical = 8.dp),
            )
            !profilesErr.isNullOrBlank() -> ErrorView(
                profilesErr ?: "",
                onRetry = { profilesReload += 1 },
            )
            profiles.isEmpty() -> Text(
                "暂无账号模板",
                fontSize = 12.sp,
                color = VmColors.Muted,
                modifier = Modifier.padding(vertical = 8.dp),
            )
            else -> {
                profiles.forEach { p ->
                    AccountProfileRow(
                        profile = p,
                        selected = p.profileId == selectedProfileId,
                        onClick = { selectedProfileId = p.profileId },
                    )
                }
            }
        }
        Spacer(Modifier.height(6.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            PillButton(
                text = "应用模板",
                onClick = { applySelectedProfile() },
                modifier = Modifier.weight(1f).heightIn(min = 44.dp),
                enabled = selectedProfileId.isNotBlank() && !busy,
                fontSize = 14,
            )
            PillButton(
                text = "新建模板",
                onClick = { createError = null; showCreateDialog = true },
                modifier = Modifier.weight(1f).heightIn(min = 44.dp),
                bg = VmColors.Accent,
                enabled = !busy,
                fontSize = 14,
            )
            PillButton(
                text = "刷新",
                onClick = { profilesReload += 1 },
                modifier = Modifier.heightIn(min = 44.dp),
                bg = VmColors.Elev,
                fg = VmColors.Ink,
                enabled = !profilesLoading,
                fontSize = 14,
            )
        }
    }

    if (confirmRestart) {
        AlertDialog(
            onDismissRequest = { if (!busy) confirmRestart = false },
            title = { Text("确认保存并重启？") },
            text = { Text("保存账号配置后会立即重启该实例，确认继续？") },
            confirmButton = {
                TextButton(onClick = {
                    confirmRestart = false
                    saveAccount(true)
                }) { Text("确认重启", color = VmColors.Warning) }
            },
            dismissButton = { TextButton(onClick = { confirmRestart = false }) { Text("取消") } },
        )
    }

    if (showCreateDialog) {
        AccountProfileCreateDialog(
            busy = createBusy,
            error = createError,
            onDismiss = { if (!createBusy) showCreateDialog = false },
            onConfirm = { d -> createProfile(d) },
        )
    }
}

/** 登录方式五选一：横向滚动的胶囊 chip（触控目标 ≥44dp）。 */
@Composable
private fun AccountAuthTypeChips(value: String, onChange: (String) -> Unit) {
    Row(
        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        accountAuthTypes.forEach { (key, label) ->
            val selected = value == key
            val shape = RoundedCornerShape(99.dp)
            Box(
                Modifier.heightIn(min = 44.dp).clip(shape)
                    .background(if (selected) VmColors.AccentSoft else VmColors.Elev)
                    .border(1.dp, if (selected) VmColors.Accent else VmColors.Border, shape)
                    .clickable { onChange(key) }
                    .padding(horizontal = 12.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    label,
                    fontSize = 12.sp,
                    color = if (selected) VmColors.Accent else VmColors.Sec,
                    fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                )
            }
        }
    }
}

/** 账号配置单行输入框（统一 14sp 圆角样式）。 */
@Composable
private fun AccountTextField(
    label: String,
    value: String,
    onValueChange: (String) -> Unit,
    placeholder: String = "",
    password: Boolean = false,
    keyboardType: KeyboardType = KeyboardType.Text,
    enabled: Boolean = true,
    readOnly: Boolean = false,
    modifier: Modifier = Modifier,
) {
    OutlinedTextField(
        value = value,
        onValueChange = onValueChange,
        label = { Text(label, fontSize = 12.sp) },
        placeholder = { if (placeholder.isNotBlank()) Text(placeholder, fontSize = 12.sp, color = VmColors.Muted) },
        singleLine = true,
        enabled = enabled,
        readOnly = readOnly,
        visualTransformation = if (password) PasswordVisualTransformation() else VisualTransformation.None,
        keyboardOptions = KeyboardOptions(keyboardType = keyboardType),
        textStyle = TextStyle(fontSize = 14.sp),
        modifier = modifier.fillMaxWidth().padding(bottom = 6.dp),
        shape = RoundedCornerShape(14.dp),
    )
}

/** 成功 / 失败提示条。 */
@Composable
private fun AccountNotice(text: String, danger: Boolean) {
    Box(
        Modifier.fillMaxWidth().padding(vertical = 4.dp).clip(RoundedCornerShape(12.dp))
            .background(if (danger) VmColors.DangerBg else VmColors.SuccessBg).padding(10.dp),
    ) {
        Text(text, fontSize = 12.sp, color = if (danger) VmColors.Danger else VmColors.Success)
    }
}

/** 保存结果 diff 摘要（代码样式小框）。 */
@Composable
private fun AccountDiffBox(diff: String) {
    Box(
        Modifier.fillMaxWidth().padding(top = 6.dp).clip(RoundedCornerShape(12.dp))
            .background(VmColors.DarkPreview).padding(10.dp),
    ) {
        Text(
            "变更摘要：\n${diff.take(2000)}",
            fontSize = 11.sp,
            color = VmColors.White,
            fontFamily = FontFamily.Monospace,
        )
    }
}

/** 账号模板列表的一行：点击选中（选中态高亮）。 */
@Composable
private fun AccountProfileRow(profile: BotAccountProfile, selected: Boolean, onClick: () -> Unit) {
    val shape = RoundedCornerShape(14.dp)
    Row(
        Modifier.fillMaxWidth().padding(bottom = 6.dp).heightIn(min = 48.dp)
            .clip(shape)
            .background(if (selected) VmColors.AccentSoft else VmColors.Elev)
            .border(1.dp, if (selected) VmColors.Accent else VmColors.Border, shape)
            .clickable(onClick = onClick)
            .padding(horizontal = 10.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(if (selected) "●" else "○", fontSize = 14.sp, color = if (selected) VmColors.Accent else VmColors.Muted)
        Column(Modifier.weight(1f).padding(start = 8.dp)) {
            Text(
                profile.name.ifBlank { "（未命名模板）" },
                fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold,
                color = VmColors.Ink,
            )
            Text(
                "${accountAuthTypeLabel(profile.authType)} · ${profile.username.ifBlank { "—" }}${if (profile.passwordSet) " · 已存密码" else ""}",
                fontSize = 11.sp,
                color = VmColors.Muted,
            )
        }
        if (selected) SmallTag("已选中", fg = VmColors.Accent, bg = VmColors.AccentSoft)
    }
}

/** 新建账号模板的草稿（弹窗收集完统一提交）。 */
private data class AccountProfileDraft(
    val name: String,
    val authType: String,
    val username: String,
    val password: String,
    val authServerUrl: String,
    val authApiPath: String,
    val authlibInjectorPath: String,
    val mcServerHost: String,
    val mcServerPort: String,
    val mcVersion: String,
)

/** 「新建账号模板」弹窗（字段对齐网页版新建模板对话框）。 */
@Composable
private fun AccountProfileCreateDialog(
    busy: Boolean,
    error: String?,
    onDismiss: () -> Unit,
    onConfirm: (AccountProfileDraft) -> Unit,
) {
    var name by remember { mutableStateOf("") }
    var authType by remember { mutableStateOf("offline") }
    var username by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var authServerUrl by remember { mutableStateOf("") }
    var authApiPath by remember { mutableStateOf("") }
    var authlibInjectorPath by remember { mutableStateOf("") }
    var mcServerHost by remember { mutableStateOf("") }
    var mcServerPort by remember { mutableStateOf("25565") }
    var mcVersion by remember { mutableStateOf("1.21.1") }
    var localError by remember { mutableStateOf<String?>(null) }

    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text("新建账号模板") },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState())) {
                AccountTextField("模板名", name, { name = it }, placeholder = "Alice 正版账号")
                Text("登录方式", fontSize = 12.sp, color = VmColors.Sec)
                Spacer(Modifier.height(4.dp))
                AccountAuthTypeChips(authType) { authType = it }
                Spacer(Modifier.height(8.dp))
                AccountTextField("用户名 / 邮箱", username, { username = it })
                AccountTextField("密码", password, { password = it }, password = true)
                AccountTextField("认证服务器", authServerUrl, { authServerUrl = it })
                AccountTextField("API Path", authApiPath, { authApiPath = it })
                AccountTextField("Authlib Injector", authlibInjectorPath, { authlibInjectorPath = it })
                AccountTextField("MC 服务器", mcServerHost, { mcServerHost = it })
                AccountTextField(
                    label = "服务器端口",
                    value = mcServerPort,
                    onValueChange = { v -> mcServerPort = v.filter { it.isDigit() }.take(5) },
                    keyboardType = KeyboardType.Number,
                )
                AccountTextField("游戏版本", mcVersion, { mcVersion = it })
                val shown = localError ?: error
                if (!shown.isNullOrBlank()) {
                    Text(shown, fontSize = 12.sp, color = VmColors.Danger, modifier = Modifier.padding(top = 4.dp))
                }
            }
        },
        confirmButton = {
            TextButton(
                onClick = {
                    val port = mcServerPort.trim().toIntOrNull()
                    if (name.isBlank() || username.isBlank()) {
                        localError = "请填写模板名和用户名"
                    } else if (port == null || port !in 1..65535) {
                        localError = "服务器端口须为 1-65535 的整数"
                    } else {
                        localError = null
                        onConfirm(
                            AccountProfileDraft(
                                name = name,
                                authType = authType,
                                username = username,
                                password = password,
                                authServerUrl = authServerUrl,
                                authApiPath = authApiPath,
                                authlibInjectorPath = authlibInjectorPath,
                                mcServerHost = mcServerHost,
                                mcServerPort = mcServerPort,
                                mcVersion = mcVersion,
                            )
                        )
                    }
                },
                enabled = !busy,
            ) { Text("创建") }
        },
        dismissButton = { TextButton(onClick = onDismiss, enabled = !busy) { Text("取消") } },
    )
}
