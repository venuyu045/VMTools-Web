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
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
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
    if (item.botId.isBlank()) {
        FeatureNotice("该实例未绑定 Bot，无法使用此功能", modifier)
        return
    }
    if (item.botEngine.isNotBlank() && !item.botEngine.equals("mineflayer", ignoreCase = true)) {
        FeatureNotice("该功能仅 Mineflayer 支持", modifier)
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
