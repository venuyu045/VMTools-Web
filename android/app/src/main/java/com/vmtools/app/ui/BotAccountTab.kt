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
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import com.vmtools.app.R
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
 * 账号 Tab（优化版）：
 * - 密码框增加显示/隐藏切换；
 * - 地址+端口、版本等紧凑排版；
 * - 认证高级项（认证服务器/API Path/Authlib Injector/MCP端口）支持折叠，非 Yggdrasil/自定义默认收起。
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
    val context = LocalContext.current

    var reload by remember(iid) { mutableStateOf(0) }
    var state by remember(iid) { mutableStateOf<UiState<BotAccountConfig>>(UiState.Loading) }
    var accountErrCode by remember(iid) { mutableStateOf<Int?>(null) }
    var showUsernamePlain by remember(iid) { mutableStateOf(false) }

    var authType by remember(iid) { mutableStateOf("offline") }
    var username by remember(iid) { mutableStateOf("") }
    var password by remember(iid) { mutableStateOf("") }
    var passwordSet by remember(iid) { mutableStateOf(false) }
    var showPassword by remember(iid) { mutableStateOf(false) }
    var authServerUrl by remember(iid) { mutableStateOf("") }
    var authApiPath by remember(iid) { mutableStateOf("") }
    var authlibInjectorPath by remember(iid) { mutableStateOf("") }
    var mcServerHost by remember(iid) { mutableStateOf("") }
    var mcServerPort by remember(iid) { mutableStateOf("25565") }
    var mcVersion by remember(iid) { mutableStateOf("") }
    var mcpPort by remember(iid) { mutableStateOf(0) }
    var advancedExpanded by remember(iid) { mutableStateOf(false) }

    var busy by remember(iid) { mutableStateOf(false) }
    var message by remember(iid) { mutableStateOf<String?>(null) }
    var errorMsg by remember(iid) { mutableStateOf<String?>(null) }
    var diffText by remember(iid) { mutableStateOf("") }
    var confirmRestart by remember(iid) { mutableStateOf(false) }

    var profiles by remember(iid) { mutableStateOf<List<BotAccountProfile>>(emptyList()) }
    var profilesLoading by remember(iid) { mutableStateOf(true) }
    var profilesErr by remember(iid) { mutableStateOf<String?>(null) }
    var profilesReload by remember(iid) { mutableStateOf(0) }
    var selectedProfileId by remember(iid) { mutableStateOf(item.accountProfileId) }
    var currentProfileId by remember(iid) { mutableStateOf(item.accountProfileId) }
    var confirmApplyProfile by remember(iid) { mutableStateOf(false) }
    var showCreateDialog by remember(iid) { mutableStateOf(false) }
    var createBusy by remember(iid) { mutableStateOf(false) }
    var createError by remember(iid) { mutableStateOf<String?>(null) }

    val fillForm: (BotAccountConfig) -> Unit = { c ->
        val normalizedType = accountAuthTypes.firstOrNull { it.first == c.authType }?.first ?: "offline"
        authType = normalizedType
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
        if (normalizedType == "yggdrasil" || normalizedType == "custom" || c.authServerUrl.isNotBlank()) {
            advancedExpanded = true
        }
    }

    LaunchedEffect(iid, reload) {
        if (state !is UiState.Success) state = UiState.Loading
        accountErrCode = null
        val r = withContext(Dispatchers.IO) {
            BotManageApi.getAccountConfig(session.baseUrl, session.token, iid)
        }
        when (r) {
            is ApiResult.Ok -> {
                fillForm(r.data)
                state = UiState.Success(r.data)
                accountErrCode = null
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else {
                    accountErrCode = r.code
                    state = UiState.Error(if (r.code == 403) "没有权限访问该实例的账号配置" else r.message)
                }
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
                    // 后端保存账号配置会解除模板关联（account_profile_id=None），本地同步清空当前模板标记
                    currentProfileId = ""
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
                        message = if (save.data.restartRequired) "配置已保存（建议重启生效）" else "配置已保存"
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
        diffText = ""
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                BotManageApi.applyAccountProfile(session.baseUrl, session.token, iid, pid)
            }
            busy = false
            when (r) {
                is ApiResult.Ok -> {
                    fillForm(r.data.config)
                    state = UiState.Success(r.data.config)
                    currentProfileId = pid
                    diffText = r.data.diff
                    message = "账号模板已应用，建议重启生效"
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

    Column(modifier = modifier.fillMaxWidth().padding(bottom = 16.dp)) {
        val msg = message
        if (!msg.isNullOrBlank()) {
            VmNoticeBanner(msg, tone = NoticeTone.Success, onDismiss = { message = null }, modifier = Modifier.padding(bottom = 8.dp))
        }
        val err = errorMsg
        if (!err.isNullOrBlank()) {
            VmNoticeBanner(err, tone = NoticeTone.Danger, onDismiss = { errorMsg = null }, modifier = Modifier.padding(bottom = 8.dp))
        }

        SectionTitle("账号与连接", modifier = Modifier.padding(top = 2.dp, bottom = 4.dp))
        when (val s = state) {
            is UiState.Loading -> Text("账号配置加载中…", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(vertical = 8.dp))
            is UiState.Error -> {
                // 紧凑内联错误条：绝不占满大半屏挤走下方「账号模板」
                val codePrefix = accountErrCode?.let { "HTTP $it · " } ?: ""
                Row(
                    Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(12.dp))
                        .background(VmColors.DangerBg)
                        .border(1.dp, VmColors.Danger.copy(alpha = 0.22f), RoundedCornerShape(12.dp))
                        .padding(horizontal = 12.dp, vertical = 9.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_warning),
                        contentDescription = null,
                        tint = VmColors.Danger,
                        modifier = Modifier.size(16.dp),
                    )
                    Spacer(Modifier.width(8.dp))
                    Text(
                        "${codePrefix}${s.message}",
                        fontSize = 12.sp,
                        color = VmColors.Danger,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    Spacer(Modifier.width(8.dp))
                    Text(
                        "重试",
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = VmColors.AccentDeep,
                        modifier = Modifier
                            .clip(RoundedCornerShape(8.dp))
                            .background(VmColors.Elev)
                            .clickable { reload += 1 }
                            .padding(horizontal = 10.dp, vertical = 5.dp),
                    )
                }
            }
            is UiState.Success -> {
                VmCard(padding = 14.dp) {
                    Text("登录方式", fontSize = 12.sp, color = VmColors.Sec, fontWeight = FontWeight.SemiBold)
                    Spacer(Modifier.height(6.dp))
                    AccountAuthTypeChips(authType) {
                        authType = it
                        if (it == "yggdrasil" || it == "custom") advancedExpanded = true
                    }
                    Spacer(Modifier.height(10.dp))

                    if (isEmailLike(username)) {
                        Row(
                            Modifier
                                .fillMaxWidth()
                                .padding(bottom = 6.dp)
                                .clip(RoundedCornerShape(10.dp))
                                .background(VmColors.Elev)
                                .padding(horizontal = 10.dp, vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                "当前账号：${if (showUsernamePlain) username else maskEmail(username)}",
                                fontSize = 11.sp,
                                color = VmColors.Sec,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f),
                            )
                            Text(
                                if (showUsernamePlain) "隐藏" else "查看",
                                fontSize = 11.sp,
                                color = VmColors.AccentDeep,
                                modifier = Modifier.clickable { showUsernamePlain = !showUsernamePlain }.padding(horizontal = 6.dp),
                            )
                            Text(
                                "复制",
                                fontSize = 11.sp,
                                color = VmColors.AccentDeep,
                                modifier = Modifier.clickable { copyToClipboard(context, "账号", username) }.padding(horizontal = 4.dp),
                            )
                        }
                    }
                    AccountTextField("用户名 / 邮箱", username, { username = it })
                    OutlinedTextField(
                        value = password,
                        onValueChange = { password = it },
                        label = { Text("密码", fontSize = 12.sp) },
                        placeholder = {
                            Text(if (passwordSet) "已保存；留空则不修改" else "可选", fontSize = 12.sp, color = VmColors.Muted)
                        },
                        singleLine = true,
                        visualTransformation = if (showPassword) VisualTransformation.None else PasswordVisualTransformation(),
                        trailingIcon = {
                            Text(
                                if (showPassword) "隐藏" else "显示",
                                fontSize = 12.sp,
                                color = VmColors.AccentDeep,
                                modifier = Modifier.clickable { showPassword = !showPassword }.padding(horizontal = 10.dp, vertical = 6.dp),
                            )
                        },
                        textStyle = TextStyle(fontSize = 14.sp),
                        modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp),
                        shape = RoundedCornerShape(14.dp),
                        colors = vmTextFieldColors(),
                    )
                    AccountTextField("MC 服务器", mcServerHost, { mcServerHost = it }, placeholder = "play.example.com")
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        AccountTextField(
                            label = "端口",
                            value = mcServerPort,
                            onValueChange = { v -> mcServerPort = v.filter { it.isDigit() }.take(5) },
                            keyboardType = KeyboardType.Number,
                            modifier = Modifier.weight(1f),
                        )
                        AccountTextField("游戏版本", mcVersion, { mcVersion = it }, modifier = Modifier.weight(1f))
                    }

                    if (diffText.isNotBlank()) AccountDiffBox(diffText)

                    Spacer(Modifier.height(8.dp))
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        PillButton(
                            text = if (busy) "保存中…" else "保存",
                            onClick = { saveAccount(false) },
                            modifier = Modifier.weight(1f),
                            bg = VmColors.Accent,
                            fg = VmColors.White,
                            enabled = !busy,
                            fontSize = 14,
                        )
                        SoftPillButton(
                            text = "保存并重启",
                            onClick = { if (validateAccountForm()) confirmRestart = true },
                            modifier = Modifier.weight(1f),
                            fg = VmColors.Warning,
                            bg = VmColors.WarningBg,
                            enabled = !busy,
                            fontSize = 14,
                        )
                    }
                }

                Spacer(Modifier.height(10.dp))
                VmExpandableCard(
                    title = "高级认证与端口",
                    subtitle = "认证服务器 / API Path / Authlib Injector / MCP 端口",
                    badge = if (authType == "yggdrasil" || authType == "custom") "当前需要" else null,
                    expanded = advancedExpanded,
                    onToggle = { advancedExpanded = !advancedExpanded },
                ) {
                    AccountTextField("认证服务器", authServerUrl, { authServerUrl = it }, placeholder = "https://auth.example.com")
                    AccountTextField("API Path", authApiPath, { authApiPath = it }, placeholder = "/api/yggdrasil")
                    AccountTextField("Authlib Injector", authlibInjectorPath, { authlibInjectorPath = it }, placeholder = "authlib-injector.jar 路径")
                    AccountTextField(
                        label = "MCP 端口（只读）",
                        value = mcpPort.toString(),
                        onValueChange = {},
                        enabled = false,
                        readOnly = true,
                    )
                }
            }
        }

        val switchingTemplate = selectedProfileId.isNotBlank() && selectedProfileId != currentProfileId
        SectionTitle("账号模板", actionLabel = "刷新", onAction = { profilesReload += 1 })
        when {
            profilesLoading && profiles.isEmpty() -> Text("账号模板加载中…", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(vertical = 8.dp))
            !profilesErr.isNullOrBlank() -> Row(
                Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .background(VmColors.WarningBg)
                    .padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("模板加载失败：$profilesErr", fontSize = 12.sp, color = VmColors.Warning, modifier = Modifier.weight(1f), maxLines = 2, overflow = TextOverflow.Ellipsis)
                Text("重试", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.AccentDeep, modifier = Modifier.clickable { profilesReload += 1 }.padding(horizontal = 8.dp, vertical = 4.dp))
            }
            profiles.isEmpty() -> VmCard(padding = 12.dp) {
                EmptyView("暂无账号模板", hint = "点击下方「新建模板」可复用账号配置")
            }
            else -> profiles.forEach { p ->
                AccountProfileRow(
                    profile = p,
                    isCurrent = p.profileId.isNotBlank() && p.profileId == currentProfileId,
                    selected = p.profileId == selectedProfileId,
                    onClick = { selectedProfileId = p.profileId },
                )
            }
        }

        Spacer(Modifier.height(8.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            PillButton(
                text = if (switchingTemplate) "应用并切换" else "应用选中模板",
                onClick = {
                    if (switchingTemplate) confirmApplyProfile = true else applySelectedProfile()
                },
                modifier = Modifier.weight(1f),
                bg = if (switchingTemplate) VmColors.Accent else VmColors.Ink,
                fg = VmColors.White,
                enabled = selectedProfileId.isNotBlank() && !busy,
                fontSize = 13,
            )
            OutlinedPillButton(
                text = "＋ 新建模板",
                onClick = { createError = null; showCreateDialog = true },
                modifier = Modifier.weight(1f),
                fg = VmColors.AccentDeep,
                borderColor = VmColors.Accent.copy(alpha = 0.5f),
                enabled = !busy,
                fontSize = 13,
            )
        }
    }

    if (confirmApplyProfile) {
        val target = profiles.firstOrNull { it.profileId == selectedProfileId }
        AlertDialog(
            onDismissRequest = { confirmApplyProfile = false },
            title = { Text("应用并切换账号模板？") },
            text = {
                Text("将把当前实例的账号配置切换为「${target?.name ?: shortId(selectedProfileId)}」（${maskEmail(target?.username.orEmpty())}），应用后建议重启实例生效。")
            },
            confirmButton = {
                TextButton(onClick = { confirmApplyProfile = false; applySelectedProfile() }) {
                    Text("确认切换", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
                }
            },
            dismissButton = { TextButton(onClick = { confirmApplyProfile = false }) { Text("取消") } },
        )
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

@Composable
private fun AccountAuthTypeChips(value: String, onChange: (String) -> Unit) {
    Row(
        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        accountAuthTypes.forEach { (key, label) ->
            VmFilterChip(text = label, selected = value == key, onClick = { onChange(key) })
        }
    }
}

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
        modifier = modifier.fillMaxWidth().padding(bottom = 8.dp),
        shape = RoundedCornerShape(14.dp),
        colors = vmTextFieldColors(),
    )
}

@Composable
private fun AccountDiffBox(diff: String) {
    Box(
        Modifier
            .fillMaxWidth()
            .padding(top = 6.dp)
            .clip(RoundedCornerShape(12.dp))
            .background(VmColors.DarkPreview)
            .padding(10.dp),
    ) {
        Text(
            "变更摘要：\n${diff.take(2000)}",
            fontSize = 11.sp,
            color = VmColors.White,
            fontFamily = FontFamily.Monospace,
        )
    }
}

@Composable
private fun AccountProfileRow(
    profile: BotAccountProfile,
    isCurrent: Boolean,
    selected: Boolean,
    onClick: () -> Unit,
) {
    val shape = RoundedCornerShape(14.dp)
    val borderColor = when {
        selected -> VmColors.Accent
        isCurrent -> VmColors.Success.copy(alpha = 0.5f)
        else -> VmColors.Border
    }
    Row(
        Modifier
            .fillMaxWidth()
            .padding(bottom = 6.dp)
            .heightIn(min = 48.dp)
            .clip(shape)
            .background(if (selected) VmColors.AccentSoft else VmColors.Card)
            .border(if (selected || isCurrent) 1.5.dp else 1.dp, borderColor, shape)
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (selected) {
            Icon(
                painter = painterResource(R.drawable.ic_check_circle),
                contentDescription = "已选中",
                tint = VmColors.AccentDeep,
                modifier = Modifier.size(18.dp),
            )
        } else {
            Box(
                Modifier
                    .size(16.dp)
                    .clip(CircleShape)
                    .border(1.5.dp, VmColors.Muted, CircleShape),
            )
        }
        Column(Modifier.weight(1f).padding(start = 10.dp, end = 6.dp)) {
            Text(
                profile.name.ifBlank { "（未命名模板）" },
                fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold,
                color = VmColors.Ink,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                "${accountAuthTypeLabel(profile.authType)} · ${maskEmail(profile.username.ifBlank { "—" })}${if (profile.passwordSet) " · 已存密码" else ""}",
                fontSize = 11.sp,
                color = VmColors.Muted,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        if (isCurrent) {
            SmallTag("当前使用", fg = VmColors.Success, bg = VmColors.SuccessBg)
        } else if (selected) {
            SmallTag("待切换", fg = VmColors.AccentDeep, bg = VmColors.Elev)
        }
    }
}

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
            Column(Modifier.heightIn(max = 420.dp).fillMaxWidth().verticalScroll(rememberScrollState())) {
                AccountTextField("模板名", name, { name = it }, placeholder = "Alice 正版账号")
                Text("登录方式", fontSize = 12.sp, color = VmColors.Sec)
                Spacer(Modifier.height(4.dp))
                AccountAuthTypeChips(authType) { authType = it }
                Spacer(Modifier.height(8.dp))
                AccountTextField("用户名 / 邮箱", username, { username = it })
                AccountTextField("密码", password, { password = it }, password = true)
                AccountTextField("MC 服务器", mcServerHost, { mcServerHost = it })
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    AccountTextField(
                        label = "端口",
                        value = mcServerPort,
                        onValueChange = { v -> mcServerPort = v.filter { it.isDigit() }.take(5) },
                        keyboardType = KeyboardType.Number,
                        modifier = Modifier.weight(1f),
                    )
                    AccountTextField("游戏版本", mcVersion, { mcVersion = it }, modifier = Modifier.weight(1f))
                }
                if (authType == "yggdrasil" || authType == "custom") {
                    AccountTextField("认证服务器", authServerUrl, { authServerUrl = it })
                    AccountTextField("API Path", authApiPath, { authApiPath = it })
                    AccountTextField("Authlib Injector", authlibInjectorPath, { authlibInjectorPath = it })
                }
                val shown = localError ?: error
                if (!shown.isNullOrBlank()) {
                    VmNoticeBanner(shown, tone = NoticeTone.Danger, modifier = Modifier.padding(top = 4.dp))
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
                            ),
                        )
                    }
                },
                enabled = !busy,
            ) { Text("创建", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold) }
        },
        dismissButton = { TextButton(onClick = onDismiss, enabled = !busy) { Text("取消") } },
    )
}
