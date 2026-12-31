package com.vmtools.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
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
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.BotManageApi
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.Session
import com.vmtools.app.data.str
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/**
 * 功能 Tab（MF 独有 · 永昼自动睡觉，优化版）：
 * - 清晰拆为 3 块：状态与开关 / 睡觉点坐标 / 手动测试；
 * - 坐标输入框允许负号数字键盘输入；按钮精简干净。
 */
@Composable
fun BotFeatureTab(
    session: Session,
    item: MfBotItem,
    onUnauthorized: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val isRust = item.botEngine.equals("rust_afk", ignoreCase = true) ||
        item.botEngine.equals("rust", ignoreCase = true)
    if (isRust) {
        Column(modifier.fillMaxWidth().padding(bottom = 16.dp)) {
            BotRuntimeProfileCard(
                session = session,
                instanceId = item.instanceId,
                onUnauthorized = onUnauthorized,
                isRust = true,
            )
            Spacer(Modifier.height(10.dp))
            RustFullFeaturePanel(
                session = session,
                item = item,
                onUnauthorized = onUnauthorized,
            )
        }
        return
    }
    if (item.botId.isBlank()) {
        FeatureNotice("该实例未绑定 Bot，无法使用此功能", modifier)
        return
    }
    if (item.botEngine.isNotBlank() && !item.botEngine.equals("mineflayer", ignoreCase = true)) {
        FeatureNotice("该功能仅 Mineflayer / Rust 全功能引擎支持", modifier)
        return
    }

    val botId = item.botId
    val scope = rememberCoroutineScope()

    var status by remember(botId) { mutableStateOf<JSONObject?>(null) }
    var loading by remember(botId) { mutableStateOf(true) }
    var loadErr by remember(botId) { mutableStateOf<String?>(null) }
    var reload by remember(botId) { mutableStateOf(0) }
    var msg by remember(botId) { mutableStateOf<String?>(null) }
    var err by remember(botId) { mutableStateOf<String?>(null) }
    var busy by remember(botId) { mutableStateOf(false) }
    var enabledOverride by remember(botId) { mutableStateOf<Boolean?>(null) }

    var pointX by remember(botId) { mutableStateOf("") }
    var pointY by remember(botId) { mutableStateOf("") }
    var pointZ by remember(botId) { mutableStateOf("") }

    fun reportErr(r: ApiResult.Err) {
        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
        else err = r.message.ifBlank { "操作失败，请重试" }
    }

    LaunchedEffect(botId, reload) {
        if (status == null) loading = true
        when (val r = withContext(Dispatchers.IO) { BotManageApi.sleepStatus(session.baseUrl, session.token, botId) }) {
            is ApiResult.Ok -> {
                status = r.data
                enabledOverride = null
                loadErr = null
                val sp = r.data.optJSONObject("sleep_point")
                if (sp != null) {
                    pointX = sp.optInt("x", 0).toString()
                    pointY = sp.optInt("y", 0).toString()
                    pointZ = sp.optInt("z", 0).toString()
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else loadErr = r.message
            }
        }
        loading = false
    }

    // 永昼状态（服务器时间/昼夜/是否在睡觉/忙碌）需实时刷新：
    // 前台每 5 秒静默拉取，只更新状态卡，不回填坐标输入框，避免覆盖用户正在编辑的床坐标。
    val foreground = rememberAppForeground()
    LaunchedEffect(botId, foreground) {
        if (!foreground) return@LaunchedEffect
        while (true) {
            kotlinx.coroutines.delay(5_000)
            when (val r = withContext(Dispatchers.IO) {
                BotManageApi.sleepStatus(session.baseUrl, session.token, botId)
            }) {
                is ApiResult.Ok -> {
                    status = r.data
                    if (loadErr != null) loadErr = null
                }
                is ApiResult.Err -> {
                    if (r.code == 401) {
                        onUnauthorized("登录已过期，请重新登录")
                        break
                    }
                }
            }
        }
    }

    fun toggleEnabled(next: Boolean) {
        if (busy) return
        busy = true
        msg = null
        err = null
        scope.launch {
            when (val r = withContext(Dispatchers.IO) {
                BotManageApi.setPluginForBot(session.baseUrl, session.token, "auto_sleep", botId, next)
            }) {
                is ApiResult.Ok -> {
                    enabledOverride = next
                    msg = if (next) "永昼已启用" else "永昼已关闭"
                }
                is ApiResult.Err -> reportErr(r)
            }
            busy = false
        }
    }

    fun savePoint() {
        if (busy) return
        val x = pointX.trim().toIntOrNull()
        val y = pointY.trim().toIntOrNull()
        val z = pointZ.trim().toIntOrNull()
        if (x == null || y == null || z == null) {
            err = "睡觉点坐标需为整数（x / y / z）"
            return
        }
        if (x == 0 && y == 0 && z == 0) {
            err = "请填写有效的睡觉点坐标"
            return
        }
        busy = true
        msg = null
        err = null
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.saveSleepPoint(session.baseUrl, session.token, botId, x, y, z) }) {
                is ApiResult.Ok -> {
                    msg = "睡觉点已保存"
                    reload += 1
                }
                is ApiResult.Err -> reportErr(r)
            }
            busy = false
        }
    }

    fun clearPoint() {
        if (busy) return
        busy = true
        msg = null
        err = null
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.clearSleepPoint(session.baseUrl, session.token, botId) }) {
                is ApiResult.Ok -> {
                    pointX = ""
                    pointY = ""
                    pointZ = ""
                    msg = "睡觉点已清除"
                    reload += 1
                }
                is ApiResult.Err -> reportErr(r)
            }
            busy = false
        }
    }

    fun sleepNow() {
        if (busy) return
        busy = true
        msg = null
        err = null
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.sleepNow(session.baseUrl, session.token, botId) }) {
                is ApiResult.Ok -> {
                    val res = r.data.optJSONObject("result")
                    val ok = res?.optBoolean("success", r.data.optBoolean("success", false)) ?: r.data.optBoolean("success", false)
                    val reason = res?.str("reason").orEmpty().ifBlank { if (ok) "已入睡" else "失败" }
                    if (ok) msg = "睡觉结果：$reason" else err = "睡觉失败：$reason"
                    reload += 1
                }
                is ApiResult.Err -> reportErr(r)
            }
            busy = false
        }
    }

    fun interactBed() {
        if (busy) return
        busy = true
        msg = null
        err = null
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.interactBed(session.baseUrl, session.token, botId) }) {
                is ApiResult.Ok -> {
                    val res = r.data.optJSONObject("result")
                    val topSuccess = r.data.optBoolean("success", false)
                    if (!topSuccess) {
                        err = "与床交互失败：${res?.str("reason").orEmpty().ifBlank { "未知原因" }}"
                    } else if (res?.optBoolean("day_time", false) == true) {
                        msg = res.str("hint").ifBlank { "已与床交互；当前白天，原版服务器不会保存重生点" }
                    } else {
                        msg = res?.str("hint").orEmpty().ifBlank { "已与床交互" }
                    }
                    reload += 1
                }
                is ApiResult.Err -> reportErr(r)
            }
            busy = false
        }
    }

    Column(modifier.fillMaxWidth().padding(bottom = 16.dp)) {
        // 运行模式独立卡片（普通 / 挂机 / 超级挂机），仅调整内存与功能模块，不影响登录账号配置。
        BotRuntimeProfileCard(
            session = session,
            instanceId = item.instanceId,
            onUnauthorized = onUnauthorized,
        )
        Spacer(Modifier.height(10.dp))

        SectionTitle("永昼 · 自动睡觉", actionLabel = if (loading) "刷新中…" else "刷新", onAction = { reload += 1 })
        if (loadErr != null) {
            VmNoticeBanner("加载失败：$loadErr", tone = NoticeTone.Danger, modifier = Modifier.padding(bottom = 8.dp))
        }
        val m1 = msg
        if (!m1.isNullOrBlank()) {
            VmNoticeBanner(m1, tone = NoticeTone.Success, onDismiss = { msg = null }, modifier = Modifier.padding(bottom = 8.dp))
        }
        if (!err.isNullOrBlank()) {
            VmNoticeBanner(err ?: "", tone = NoticeTone.Danger, onDismiss = { err = null }, modifier = Modifier.padding(bottom = 8.dp))
        }

        if (status == null && loading) {
            LoadingView()
        } else if (status == null && loadErr != null) {
            ErrorView(loadErr ?: "加载失败", onRetry = { reload += 1 })
        } else if (status != null) {
            val st = status ?: return@Column
            val enabledNow = enabledOverride ?: st.optBoolean("enabled", false)
            val pluginEnabled = st.optBoolean("plugin_enabled", true)
            val ts = st.optJSONObject("time_status")
            val sleepPoint = st.optJSONObject("sleep_point")
            val lastResult = st.optJSONObject("last_result")
            val isSleeping = ts?.optBoolean("is_sleeping", false) ?: false
            val tod = ts?.optInt("time_of_day", -1) ?: -1
            val clock = if (tod >= 0) {
                val hh = (tod / 1000 + 6) % 24
                val mm = (tod % 1000) * 60 / 1000
                "%02d:%02d".format(hh, mm)
            } else "—"
            val dayInfo = if (ts?.optBoolean("is_day", false) == true) " · 白天" else if (ts != null) " · 夜晚" else ""
            val dimRaw = ts?.str("dimension").orEmpty()
            val dim = when (dimRaw) {
                "overworld", "minecraft:overworld" -> "主世界"
                "the_nether", "minecraft:the_nether" -> "下界"
                "the_end", "minecraft:the_end" -> "末地"
                else -> dimRaw.ifBlank { "—" }
            }
            val busyFlag = st.optBoolean("busy", false)
            val combatMode = st.str("combat_mode").orEmpty()
            val currentTask = st.optJSONObject("current_task")
            val busyText = when {
                combatMode.isNotBlank() -> "战斗中（$combatMode）"
                currentTask != null -> currentTask.str("name").ifBlank { "任务中" }
                busyFlag -> "忙碌"
                else -> "空闲"
            }

            // 卡片 1：开关 + 当前状态
            VmCard(padding = 14.dp) {
                VmSwitchRow(
                    title = "自动睡觉跳过黑夜",
                    subtitle = "夜晚约 18:20 起且 Bot 空闲时自动前往睡觉点",
                    checked = enabledNow,
                    onCheckedChange = { toggleEnabled(it) },
                    enabled = !busy,
                )
                Row(Modifier.padding(top = 4.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    SmallTag(
                        if (enabledNow) "本 Bot 已启用" else "本 Bot 已关闭",
                        fg = if (enabledNow) VmColors.Success else VmColors.Muted,
                        bg = if (enabledNow) VmColors.SuccessBg else VmColors.Track,
                    )
                    if (!pluginEnabled) {
                        SmallTag("全局已禁用", fg = VmColors.Warning, bg = VmColors.WarningBg)
                    }
                }
                Spacer(Modifier.height(8.dp))
                ThinDivider()
                InfoRow("服务器时间", "$clock$dayInfo")
                InfoRow("睡觉状态", if (isSleeping) "睡觉中" else "醒着")
                InfoRow("所在维度", dim)
                InfoRow("忙碌状态", busyText)
                if (lastResult != null) {
                    val ok = lastResult.optBoolean("ok", false)
                    VmNoticeBanner(
                        text = "最近一次：${lastResult.str("reason").ifBlank { "—" }} · ${formatClockTime(lastResult.str("at"))}",
                        tone = if (ok) NoticeTone.Success else NoticeTone.Danger,
                        modifier = Modifier.padding(top = 6.dp),
                    )
                }
                if (ts?.optBoolean("do_daylight_cycle", true) == false) {
                    VmNoticeBanner(
                        text = "服务器已关闭昼夜循环（doDaylightCycle=false），睡觉不会跳过时间。",
                        tone = NoticeTone.Warning,
                        modifier = Modifier.padding(top = 6.dp),
                    )
                }
            }

            // 卡片 2：睡觉点坐标
            SectionTitle("睡觉点坐标")
            VmCard(padding = 14.dp) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    FeaturePointField("X", pointX, Modifier.weight(1f)) { pointX = it }
                    FeaturePointField("Y", pointY, Modifier.weight(1f)) { pointY = it }
                    FeaturePointField("Z", pointZ, Modifier.weight(1f)) { pointZ = it }
                }
                Spacer(Modifier.height(4.dp))
                Text(
                    if (sleepPoint == null) "尚未配置：在游戏内放好床后填入方块坐标。"
                    else "当前已保存：(${sleepPoint.optInt("x", 0)}, ${sleepPoint.optInt("y", 0)}, ${sleepPoint.optInt("z", 0)})",
                    fontSize = 11.sp,
                    color = VmColors.Muted,
                )
                Spacer(Modifier.height(10.dp))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    PillButton(
                        "保存坐标",
                        onClick = { savePoint() },
                        modifier = Modifier.weight(1f),
                        bg = VmColors.Accent,
                        fg = VmColors.White,
                        enabled = !busy,
                        fontSize = 13,
                    )
                    SoftPillButton(
                        "清除",
                        onClick = { clearPoint() },
                        modifier = Modifier.weight(0.7f),
                        fg = VmColors.Danger,
                        bg = VmColors.DangerBg,
                        enabled = !busy && sleepPoint != null,
                        fontSize = 13,
                    )
                }
            }

            // 卡片 3：手动测试操作
            SectionTitle("手动操作")
            VmCard(padding = 14.dp) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    PillButton(
                        "立即入睡",
                        onClick = { sleepNow() },
                        modifier = Modifier.weight(1f),
                        bg = VmColors.Ink,
                        fg = VmColors.White,
                        enabled = !busy && sleepPoint != null,
                        fontSize = 13,
                    )
                    OutlinedPillButton(
                        "与床交互",
                        onClick = { interactBed() },
                        modifier = Modifier.weight(1f),
                        enabled = !busy && sleepPoint != null,
                        fontSize = 13,
                    )
                }
                Spacer(Modifier.height(6.dp))
                Text(
                    "原版服务器仅在夜晚成功入睡时保存重生点；白天点「与床交互」仅右键床一次。",
                    fontSize = 11.sp,
                    color = VmColors.Muted,
                )
            }
        }
    }
}

@Composable
private fun BotRuntimeProfileCard(
    session: Session,
    instanceId: String,
    onUnauthorized: (String) -> Unit,
    isRust: Boolean = false,
) {
    val scope = rememberCoroutineScope()
    var savedProfile by remember(instanceId) { mutableStateOf("normal") }
    var selectedProfile by remember(instanceId) { mutableStateOf("normal") }
    var running by remember(instanceId) { mutableStateOf(false) }
    var loading by remember(instanceId) { mutableStateOf(true) }
    var busy by remember(instanceId) { mutableStateOf(false) }
    var okMsg by remember(instanceId) { mutableStateOf<String?>(null) }
    var errMsg by remember(instanceId) { mutableStateOf<String?>(null) }
    var confirmRestart by remember(instanceId) { mutableStateOf(false) }
    var reloadKey by remember(instanceId) { mutableStateOf(0) }

    val options = if (isRust) {
        listOf(
            Triple("normal", "Rust 全功能", "原生异步引擎 · 低内存 ~10-25MB · 寻路/建造/打印机/交易/Servux"),
            Triple("afk", "挂机模式", "精简轮询 · 保留重连与保活 · 超低占用"),
            Triple("ultra_afk", "超级挂机", "极限裁剪 · 仅维持连接与心跳"),
        )
    } else {
        listOf(
            Triple("normal", "普通模式", "全功能（建造/扫描/自动交易）"),
            Triple("afk", "挂机模式", "视距2 · 禁用重型模块 · ~60-85MB"),
            Triple("ultra_afk", "超级挂机", "极限裁剪 · 48MB堆 · ~45-65MB"),
        )
    }

    fun profileLabel(key: String): String = options.firstOrNull { it.first == key }?.second ?: key

    LaunchedEffect(instanceId, reloadKey) {
        loading = true
        when (val r = withContext(Dispatchers.IO) {
            BotManageApi.getRuntimeProfile(session.baseUrl, session.token, instanceId)
        }) {
            is ApiResult.Ok -> {
                val p = r.data.str("profile").ifBlank { "normal" }
                savedProfile = p
                selectedProfile = p
                running = r.data.optBoolean("running", false)
                errMsg = null
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else errMsg = r.message
            }
        }
        loading = false
    }

    fun applyMode(restart: Boolean) {
        if (busy) return
        busy = true
        okMsg = null
        errMsg = null
        scope.launch {
            when (val r = withContext(Dispatchers.IO) {
                BotManageApi.setRuntimeProfile(session.baseUrl, session.token, instanceId, selectedProfile, restart)
            }) {
                is ApiResult.Ok -> {
                    val p = r.data.str("profile").ifBlank { selectedProfile }
                    savedProfile = p
                    selectedProfile = p
                    running = r.data.optBoolean("running", running)
                    val restarted = r.data.optBoolean("restarted", false)
                    val restartErr = r.data.str("restart_error")
                    if (restartErr.isNotBlank()) {
                        errMsg = "模式已保存为${profileLabel(p)}，但重启失败：$restartErr"
                    } else if (restarted) {
                        okMsg = "已切换为${profileLabel(p)}并重启 Bot（登录账号未变动）"
                    } else if (running) {
                        okMsg = "已保存为${profileLabel(p)}（下次重启 Bot 后生效，账号未变动）"
                    } else {
                        okMsg = "已保存为${profileLabel(p)}（启动 Bot 时生效，账号未变动）"
                    }
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else errMsg = r.message
                }
            }
            busy = false
        }
    }

    SectionTitle(
        if (isRust) "运行模式 · Rust 全功能引擎" else "运行模式 · 内存优化",
        actionLabel = if (loading) "读取中…" else "刷新",
        onAction = { reloadKey += 1 },
    )
    if (!okMsg.isNullOrBlank()) {
        VmNoticeBanner(okMsg ?: "", tone = NoticeTone.Success, onDismiss = { okMsg = null }, modifier = Modifier.padding(bottom = 8.dp))
    }
    if (!errMsg.isNullOrBlank()) {
        VmNoticeBanner(errMsg ?: "", tone = NoticeTone.Danger, onDismiss = { errMsg = null }, modifier = Modifier.padding(bottom = 8.dp))
    }

    VmCard(padding = 14.dp) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            options.forEach { (key, label, _) ->
                val selected = selectedProfile == key
                if (selected) {
                    PillButton(
                        text = label,
                        onClick = { if (!busy) selectedProfile = key },
                        modifier = Modifier.weight(1f),
                        bg = if (key == "ultra_afk") VmColors.Success else if (key == "afk") VmColors.Info else VmColors.Ink,
                        fg = VmColors.White,
                        fontSize = 12,
                        verticalPadding = 8.dp,
                        horizontalPadding = 6.dp,
                    )
                } else {
                    OutlinedPillButton(
                        text = label,
                        onClick = { if (!busy) selectedProfile = key },
                        modifier = Modifier.weight(1f),
                        fontSize = 12,
                        verticalPadding = 8.dp,
                        horizontalPadding = 6.dp,
                    )
                }
            }
        }
        Spacer(Modifier.height(8.dp))
        val desc = options.firstOrNull { it.first == selectedProfile }?.third.orEmpty()
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            SmallTag(
                text = "当前已保存：${profileLabel(savedProfile)}",
                fg = if (savedProfile == "normal") VmColors.Ink else VmColors.Success,
                bg = if (savedProfile == "normal") VmColors.Track else VmColors.SuccessBg,
            )
            if (isRust) {
                SmallTag("rust_afk", fg = VmColors.Success, bg = VmColors.SuccessBg)
            }
            if (running) {
                SmallTag("运行中", fg = VmColors.Success, bg = VmColors.SuccessBg)
            }
        }
        Spacer(Modifier.height(6.dp))
        Text(
            "$desc\n仅调整内存上限与功能模块，不会修改或清空登录账号与密码配置。",
            fontSize = 11.sp,
            color = VmColors.Muted,
        )
        Spacer(Modifier.height(10.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedPillButton(
                text = "仅保存",
                onClick = { applyMode(restart = false) },
                modifier = Modifier.weight(1f),
                enabled = !busy && !loading,
                fontSize = 13,
            )
            PillButton(
                text = if (running) "保存并重启" else "保存模式",
                onClick = {
                    if (running) confirmRestart = true else applyMode(restart = false)
                },
                modifier = Modifier.weight(1f),
                bg = VmColors.Accent,
                fg = VmColors.White,
                enabled = !busy && !loading,
                fontSize = 13,
            )
        }
    }

    if (confirmRestart) {
        AlertDialog(
            onDismissRequest = { confirmRestart = false },
            title = { Text("确认保存并重启 Bot？") },
            text = {
                val warnExtra = if (selectedProfile != "normal") {
                    "\n\n注意：挂机/超级挂机模式会禁用建造/扫描/寻路等模块，请确认当前没有正在执行的地图画或扫描任务。"
                } else ""
                Text("将切换为「${profileLabel(selectedProfile)}」并重启当前 Bot 进程以生效。\n\n登录账号、密码及端口配置保持不变。$warnExtra")
            },
            confirmButton = {
                TextButton(onClick = {
                    confirmRestart = false
                    applyMode(restart = true)
                }) { Text("确认重启", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold) }
            },
            dismissButton = {
                TextButton(onClick = { confirmRestart = false }) { Text("取消") }
            },
        )
    }
}

@Composable
private fun FeatureNotice(text: String, modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().padding(vertical = 24.dp), contentAlignment = Alignment.Center) {
        Text(text, fontSize = 14.sp, color = VmColors.Muted, textAlign = TextAlign.Center)
    }
}

@Composable
private fun FeaturePointField(label: String, value: String, modifier: Modifier = Modifier, onChange: (String) -> Unit) {
    OutlinedTextField(
        value = value,
        onValueChange = { raw -> onChange(raw.filter { it.isDigit() || it == '-' }) },
        modifier = modifier,
        singleLine = true,
        label = { Text(label, fontSize = 12.sp) },
        textStyle = TextStyle(fontSize = 13.sp),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Ascii),
        shape = RoundedCornerShape(12.dp),
        colors = vmTextFieldColors(),
    )
}
