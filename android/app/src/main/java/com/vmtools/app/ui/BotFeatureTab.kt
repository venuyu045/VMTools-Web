package com.vmtools.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.BotManageApi
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/**
 * v0.3.0 · 功能 tab（MF 独有）：永昼 · 自动睡觉
 * - GET sleep/status → enabled / time_status / sleep_point / last_result / busy 展示
 * - 开关走插件 per-bot：BotManageApi.setPluginForBot("auto_sleep", botId, enabled)
 * - 睡觉点 x/y/z 保存/清除 → PUT/DELETE sleep/point
 * - 立即睡 → POST sleep；与床交互 → POST sleep/interact-bed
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

    // 插件 per-bot 开关：setPluginForBot("auto_sleep", botId, enabled)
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
                    val reason = res?.optString("reason").orEmpty().ifBlank { if (ok) "已入睡" else "失败" }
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
                        err = "与床交互失败：${res?.optString("reason").orEmpty().ifBlank { "未知原因" }}"
                    } else if (res?.optBoolean("day_time", false) == true) {
                        msg = res.optString("hint").ifBlank { "已与床交互；当前白天，原版服务器不会保存重生点" }
                    } else {
                        msg = res?.optString("hint").orEmpty().ifBlank { "已与床交互" }
                    }
                    reload += 1
                }
                is ApiResult.Err -> reportErr(r)
            }
            busy = false
        }
    }

    Column(modifier.fillMaxWidth()) {
        Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("功能（MF 独有）", fontSize = 16.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, modifier = Modifier.weight(1f))
            PillButton("刷新", onClick = { reload += 1 }, modifier = Modifier.heightIn(min = 44.dp), fontSize = 12, enabled = !loading)
        }
        if (loadErr != null) FeatureBanner("加载永昼状态失败：$loadErr", true)
        val m1 = msg
        if (!m1.isNullOrBlank()) FeatureBanner(m1, false)
        if (!err.isNullOrBlank()) FeatureBanner("操作失败：$err", true)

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
            val dimRaw = ts?.optString("dimension").orEmpty()
            val dim = when (dimRaw) {
                "overworld", "minecraft:overworld" -> "主世界"
                "the_nether", "minecraft:the_nether" -> "下界"
                "the_end", "minecraft:the_end" -> "末地"
                else -> dimRaw.ifBlank { "—" }
            }
            val busyFlag = st.optBoolean("busy", false)
            val combatMode = st.optString("combat_mode").orEmpty()
            val currentTask = st.optJSONObject("current_task")
            val busyText = when {
                combatMode.isNotBlank() -> "战斗中（$combatMode）"
                currentTask != null -> currentTask.optString("name").ifBlank { "任务中" }
                busyFlag -> "忙碌"
                else -> "空闲"
            }

            VmCard(padding = 12.dp) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("🌞 永昼 · 自动睡觉跳过黑夜", fontSize = 14.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, modifier = Modifier.weight(1f))
                    Switch(checked = enabledNow, onCheckedChange = { v -> toggleEnabled(v) }, enabled = !busy)
                }
                Row(Modifier.padding(top = 2.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    SmallTag(if (enabledNow) "已启用" else "已关闭", fg = if (enabledNow) VmColors.Success else VmColors.Muted, bg = if (enabledNow) VmColors.SuccessBg else VmColors.Elev)
                    if (!pluginEnabled) SmallTag("全局已禁用", fg = VmColors.Warning, bg = VmColors.WarningBg)
                }
                Text(
                    "夜晚（约 18:20 起）且 bot 空闲时，自动走到「睡觉点」睡觉；一人睡即跳过黑夜 → 天亮自动醒来。",
                    fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 4.dp),
                )

                InfoRow("服务器时间", "$clock$dayInfo")
                InfoRow("睡觉状态", if (isSleeping) "😴 睡觉中" else "醒着")
                InfoRow("维度", dim)
                InfoRow("忙碌（跳过睡觉）", busyText)
                if (lastResult != null) {
                    val ok = lastResult.optBoolean("ok", false)
                    Text(
                        "最近一次：${if (ok) "✅ " else "⛔ "}${lastResult.optString("reason").ifBlank { "—" }}  ${formatClockTime(lastResult.optString("at"))}",
                        fontSize = 11.sp, color = if (ok) VmColors.Success else VmColors.Danger,
                    )
                }
                if (ts?.optBoolean("do_daylight_cycle", true) == false) {
                    Text(
                        "⚠️ 服务器已关闭昼夜循环（doDaylightCycle=false），睡觉不会跳过时间，本功能无效。",
                        fontSize = 11.sp, color = VmColors.Warning, modifier = Modifier.padding(top = 4.dp),
                    )
                }

                Text("睡觉点（床的坐标）", fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.padding(top = 8.dp))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    FeaturePointField("X", pointX, Modifier.weight(1f)) { pointX = it }
                    FeaturePointField("Y", pointY, Modifier.weight(1f)) { pointY = it }
                    FeaturePointField("Z", pointZ, Modifier.weight(1f)) { pointZ = it }
                }
                if (sleepPoint == null) {
                    Text("尚未配置睡觉点：先在游戏里把一张床放好，再把床的方块坐标填到这里。", fontSize = 11.sp, color = VmColors.Muted)
                } else {
                    Text("当前睡觉点：(${sleepPoint.optInt("x", 0)}, ${sleepPoint.optInt("y", 0)}, ${sleepPoint.optInt("z", 0)})", fontSize = 11.sp, color = VmColors.Sec)
                }
                Row(Modifier.fillMaxWidth().padding(top = 4.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    PillButton("保存睡觉点", onClick = { savePoint() }, modifier = Modifier.weight(1f).heightIn(min = 44.dp), enabled = !busy, fontSize = 12)
                    PillButton("清除睡觉点", onClick = { clearPoint() }, modifier = Modifier.weight(1f).heightIn(min = 44.dp), enabled = !busy && sleepPoint != null, fontSize = 12, bg = VmColors.Warning)
                }
                Row(Modifier.fillMaxWidth().padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    PillButton(
                        "立即睡一次（测试）",
                        onClick = { sleepNow() },
                        modifier = Modifier.weight(1f).heightIn(min = 44.dp),
                        enabled = !busy && sleepPoint != null,
                        fontSize = 12,
                    )
                    PillButton(
                        "与床交互（设置重生点）",
                        onClick = { interactBed() },
                        modifier = Modifier.weight(1f).heightIn(min = 44.dp),
                        enabled = !busy && sleepPoint != null,
                        fontSize = 12,
                        bg = VmColors.Sec,
                    )
                }
                Text(
                    "提示：原版服务器只有夜晚成功入睡才保存重生点；白天点「与床交互」只右键床一次，不会保存重生点。",
                    fontSize = 10.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 4.dp),
                )
            }
        }
    }
}

/* ───────────────────────── 本文件私有小组件 ───────────────────────── */

@Composable
private fun FeatureNotice(text: String, modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().padding(vertical = 24.dp), contentAlignment = Alignment.Center) {
        Text(text, fontSize = 14.sp, color = VmColors.Muted, textAlign = TextAlign.Center)
    }
}

@Composable
private fun FeatureBanner(text: String, danger: Boolean) {
    Box(
        Modifier.fillMaxWidth().padding(top = 4.dp).clip(RoundedCornerShape(10.dp))
            .background(if (danger) VmColors.DangerBg else VmColors.SuccessBg).padding(8.dp),
    ) {
        Text(text, fontSize = 12.sp, color = if (danger) VmColors.Danger else VmColors.Success)
    }
}

@Composable
private fun FeaturePointField(label: String, value: String, modifier: Modifier = Modifier, onChange: (String) -> Unit) {
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        modifier = modifier,
        singleLine = true,
        label = { Text(label, fontSize = 11.sp) },
        textStyle = TextStyle(fontSize = 13.sp),
    )
}
