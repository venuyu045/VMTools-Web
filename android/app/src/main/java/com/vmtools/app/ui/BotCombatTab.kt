package com.vmtools.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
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
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.roundToInt

/**
 * v0.3.0 · 攻击 tab（MF 独有）：
 * - GET combat/status 显示当前模式 / 启用 / 主手武器耐久
 * - 挂机（不移动）& PVP（移动攻击）配置表单（字段齐全）→ POST combat/auto-attack
 * - 守护当前位置 → POST combat/guard；停止攻击 → POST combat/stop
 * - 附近实体列表（距离/名称/攻击按钮）→ POST combat/attack；攻击最近
 */
@Composable
fun BotCombatTab(
    session: Session,
    item: MfBotItem,
    onUnauthorized: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    if (item.botId.isBlank()) {
        CombatNotice("该实例未绑定 Bot，无法使用此功能", modifier)
        return
    }
    if (item.botEngine.isNotBlank() && !item.botEngine.equals("mineflayer", ignoreCase = true)) {
        CombatNotice("该功能仅 Mineflayer 支持", modifier)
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

    // 表单状态（字符串输入，提交时校验转数字）
    var enabled by remember(botId) { mutableStateOf(false) }
    var mode by remember(botId) { mutableStateOf("idle") }
    var scanRadius by remember(botId) { mutableStateOf("8") }
    var attackRadius by remember(botId) { mutableStateOf("3") }
    var targetTypes by remember(botId) { mutableStateOf(setOf<String>()) }
    var intervalTick by remember(botId) { mutableStateOf("20") }
    var intervalMode by remember(botId) { mutableStateOf("auto") }
    var stopPct by remember(botId) { mutableStateOf("10") }
    var sprintAttack by remember(botId) { mutableStateOf(true) }
    var jumpCrit by remember(botId) { mutableStateOf(true) }
    var wtap by remember(botId) { mutableStateOf(true) }
    var stap by remember(botId) { mutableStateOf(true) }
    var strafe by remember(botId) { mutableStateOf(true) }
    var antiAfk by remember(botId) { mutableStateOf(true) }
    var antiAfkSec by remember(botId) { mutableStateOf("60") }

    var entities by remember(botId) { mutableStateOf<List<CombatEntityItem>>(emptyList()) }
    var entityTick by remember(botId) { mutableStateOf(0) }
    var entityLoading by remember(botId) { mutableStateOf(false) }

    fun reportErr(r: ApiResult.Err) {
        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
        else err = r.message.ifBlank { "操作失败，请重试" }
    }

    // 把 combat/status 的 config 回填到表单。
    fun fillFromConfig(cfg: JSONObject?) {
        if (cfg == null) return
        enabled = cfg.optBoolean("enabled", false)
        mode = if (cfg.optBoolean("move_to_target", false)) "pvp" else "idle"
        scanRadius = cfg.optInt("scan_radius", cfg.optInt("radius", 8)).toString()
        val ar = cfg.optDouble("attack_radius", 3.0)
        attackRadius = if (ar == Math.floor(ar)) ar.toInt().toString() else String.format("%.1f", ar)
        val tts = cfg.optJSONArray("target_types")
        val set = LinkedHashSet<String>()
        if (tts != null) for (i in 0 until tts.length()) {
            val s = tts.optString(i, "")
            if (s.isNotBlank()) set.add(s)
        }
        targetTypes = set
        val tick = cfg.optInt("interval_tick", 0)
        intervalTick = (if (tick > 0) tick else (cfg.optInt("interval_ms", 1000) / 50).coerceAtLeast(1)).toString()
        intervalMode = if (cfg.optString("interval_mode", "auto") == "manual") "manual" else "auto"
        stopPct = (cfg.optDouble("stop_durability", 0.1) * 100).roundToInt().coerceIn(1, 100).toString()
        val tk = cfg.optJSONObject("tricks")
        sprintAttack = tk?.optBoolean("sprint", true) ?: true
        jumpCrit = tk?.optBoolean("jump_crit", true) ?: true
        wtap = tk?.optBoolean("wtap", true) ?: true
        stap = tk?.optBoolean("stap", true) ?: true
        strafe = tk?.optBoolean("strafe", true) ?: true
        antiAfk = cfg.optBoolean("anti_afk", true)
        antiAfkSec = ((cfg.optInt("anti_afk_interval_ms", 60000) / 1000).coerceAtLeast(10)).toString()
    }

    LaunchedEffect(botId, reload) {
        if (status == null) loading = true
        when (val r = withContext(Dispatchers.IO) { BotManageApi.combatStatus(session.baseUrl, session.token, botId) }) {
            is ApiResult.Ok -> {
                status = r.data
                fillFromConfig(r.data.optJSONObject("config"))
                loadErr = null
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else loadErr = r.message
            }
        }
        loading = false
    }

    LaunchedEffect(botId, entityTick) {
        entityLoading = true
        val radius = scanRadius.trim().toIntOrNull()?.coerceIn(1, 64) ?: 16
        when (val r = withContext(Dispatchers.IO) {
            BotManageApi.combatEntities(session.baseUrl, session.token, botId, radius, targetTypes.toList())
        }) {
            is ApiResult.Ok -> entities = parseCombatEntities(r.data)
            is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else err = "获取实体列表失败：${r.message}"
        }
        entityLoading = false
    }

    // 校验并构造 auto-attack 的 body；不合法时把中文错误写入 err 并返回 null。
    fun buildAutoBody(): JSONObject? {
        val sr = scanRadius.trim().toIntOrNull()
        if (sr == null || sr !in 1..64) {
            err = "扫描半径需为 1-64 的整数"
            return null
        }
        val ar = attackRadius.trim().toDoubleOrNull()
        if (ar == null || ar < 0.5 || ar > 64.0) {
            err = "攻击半径需为 0.5-64 的数字"
            return null
        }
        if (sr < ar) {
            err = "扫描半径必须 ≥ 攻击半径"
            return null
        }
        val itv = intervalTick.trim().toIntOrNull()
        if (itv == null || itv !in 1..1200) {
            err = "攻击间隔需为 1-1200 的整数（tick，20 tick = 1 秒）"
            return null
        }
        val stp = stopPct.trim().toIntOrNull()
        if (stp == null || stp !in 1..100) {
            err = "耐久阈值需为 1-100 的整数（%）"
            return null
        }
        val afs = antiAfkSec.trim().toIntOrNull()
        if (afs == null || afs !in 10..3600) {
            err = "防挂机心跳间隔需为 10-3600 秒"
            return null
        }
        return JSONObject()
            .put("enabled", enabled)
            .put("scan_radius", sr)
            .put("attack_radius", ar)
            .put("target_types", JSONArray(targetTypes.toList()))
            .put("interval_tick", itv)
            .put("interval_mode", if (intervalMode == "manual") "manual" else "auto")
            .put("stop_durability", stp / 100.0)
            .put("move_to_target", mode == "pvp")
            .put("enable_sprint_attack", sprintAttack)
            .put("enable_jump_crit", jumpCrit)
            .put("enable_wtap", wtap)
            .put("enable_stap", stap)
            .put("enable_strafe", strafe)
            .put("anti_afk", antiAfk)
            .put("anti_afk_interval_ms", afs * 1000)
    }

    fun saveAutoAttack() {
        if (busy) return
        val body = buildAutoBody() ?: return
        busy = true
        msg = null
        err = null
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.combatAutoAttack(session.baseUrl, session.token, botId, body) }) {
                is ApiResult.Ok -> {
                    msg = if (enabled) (if (mode == "pvp") "PVP 攻击配置已保存并开启" else "挂机攻击配置已保存并开启")
                    else "自动攻击配置已保存（当前关闭）"
                    reload += 1
                    entityTick += 1
                }
                is ApiResult.Err -> reportErr(r)
            }
            busy = false
        }
    }

    fun saveGuard() {
        if (busy) return
        val sr = scanRadius.trim().toIntOrNull()
        val ar = attackRadius.trim().toDoubleOrNull()
        val stp = stopPct.trim().toIntOrNull()
        val itv = intervalTick.trim().toIntOrNull()
        if (sr == null || sr !in 1..64 || ar == null || ar < 0.5 || ar > 64.0 || sr < ar) {
            err = "守护配置半径不合法：需 1-64，且扫描半径 ≥ 攻击半径"
            return
        }
        val body = JSONObject()
            .put("enabled", true)
            .put("scan_radius", sr)
            .put("attack_radius", ar)
            .put("target_types", JSONArray(targetTypes.toList()))
            .put("interval_tick", itv ?: 20)
            .put("interval_mode", if (intervalMode == "manual") "manual" else "auto")
            .put("stop_durability", (stp ?: 10) / 100.0)
            .put("move_to_target", true)
        busy = true
        msg = null
        err = null
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.combatGuard(session.baseUrl, session.token, botId, body) }) {
                is ApiResult.Ok -> {
                    msg = "守护模式已开启（守护当前位置）"
                    reload += 1
                }
                is ApiResult.Err -> reportErr(r)
            }
            busy = false
        }
    }

    fun stopCombat() {
        if (busy) return
        busy = true
        msg = null
        err = null
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.combatStop(session.baseUrl, session.token, botId) }) {
                is ApiResult.Ok -> {
                    msg = "已停止攻击"
                    enabled = false
                    reload += 1
                }
                is ApiResult.Err -> reportErr(r)
            }
            busy = false
        }
    }

    fun attackNearest() {
        if (busy) return
        val sr = scanRadius.trim().toIntOrNull()?.coerceIn(1, 64) ?: 16
        val ar = attackRadius.trim().toDoubleOrNull()?.coerceIn(0.5, 64.0) ?: 3.0
        val body = JSONObject()
            .put("scan_radius", sr)
            .put("attack_radius", ar)
            .put("move_to_target", mode == "pvp")
        busy = true
        msg = null
        err = null
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.combatAttack(session.baseUrl, session.token, botId, body) }) {
                is ApiResult.Ok -> {
                    val res = r.data.optJSONObject("result")
                    if (res?.has("success") == true && !res.optBoolean("success", true)) {
                        err = res.optString("error").ifBlank { "未找到目标" }
                    } else {
                        msg = "已攻击 ${res?.optString("target").orEmpty().ifBlank { "最近目标" }}"
                        entityTick += 1
                    }
                }
                is ApiResult.Err -> reportErr(r)
            }
            busy = false
        }
    }

    fun attackOne(id: Int, name: String) {
        if (busy) return
        val sr = scanRadius.trim().toIntOrNull()?.coerceIn(1, 64) ?: 16
        val ar = attackRadius.trim().toDoubleOrNull()?.coerceIn(0.5, 64.0) ?: 3.0
        val body = JSONObject()
            .put("target_id", id)
            .put("scan_radius", sr)
            .put("attack_radius", ar)
            .put("move_to_target", mode == "pvp")
        busy = true
        msg = null
        err = null
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.combatAttack(session.baseUrl, session.token, botId, body) }) {
                is ApiResult.Ok -> {
                    val res = r.data.optJSONObject("result")
                    if (res?.has("success") == true && !res.optBoolean("success", true)) {
                        err = res.optString("error").ifBlank { "攻击失败" }
                    } else {
                        msg = "已攻击 $name"
                        entityTick += 1
                    }
                }
                is ApiResult.Err -> reportErr(r)
            }
            busy = false
        }
    }

    Column(modifier.fillMaxWidth()) {
        Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("攻击（MF 独有）", fontSize = 16.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, modifier = Modifier.weight(1f))
            PillButton("刷新", onClick = { reload += 1; entityTick += 1 }, modifier = Modifier.heightIn(min = 44.dp), fontSize = 12, enabled = !loading)
        }
        if (loadErr != null) CombatBanner("加载战斗状态失败：$loadErr", true)
        val m1 = msg
        if (!m1.isNullOrBlank()) CombatBanner(m1, false)
        if (!err.isNullOrBlank()) CombatBanner("操作失败：$err", true)

        when {
            status == null && loading -> LoadingView()
            status == null && loadErr != null -> ErrorView(loadErr ?: "加载失败", onRetry = { reload += 1 })
            else -> {
                val st = status
                if (st != null) {
                    val active = st.optString("active_mode").orEmpty()
                    val stEnabled = st.optJSONObject("config")?.optBoolean("enabled", false) ?: false
                    val badge = when {
                        active == "guard" -> "● 守护中"
                        active == "auto" || stEnabled -> "● 攻击中"
                        else -> "○ 未启用"
                    }
                    val dur = st.optJSONObject("durability")
                    val ratio = (dur?.optDouble("ratio", 1.0) ?: 1.0).coerceIn(0.0, 1.0)
                    val pct = (ratio * 100).roundToInt()
                    val durName = dur?.optString("zh_name").orEmpty()
                        .ifBlank { dur?.optString("display_name").orEmpty() }
                        .ifBlank { dur?.optString("name").orEmpty() }
                        .ifBlank { "空手 / 无耐久" }
                    VmCard(padding = 12.dp) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text("战斗状态", fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink, modifier = Modifier.weight(1f))
                            StatusChip(
                                badge,
                                if (active.isNotBlank() || stEnabled) VmColors.Success else VmColors.Muted,
                                if (active.isNotBlank() || stEnabled) VmColors.SuccessBg else VmColors.Elev,
                            )
                        }
                        Text(
                            "当前模式：${when (active) { "auto" -> "自动攻击"; "guard" -> "守护"; else -> "未启用" }} · 实体数 ${st.optInt("entity_count", 0)}",
                            fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.padding(top = 4.dp),
                        )
                        Row(Modifier.fillMaxWidth().padding(top = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text("主手武器：$durName  $pct%", fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.weight(1f))
                        }
                        Box(Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(3.dp)).background(VmColors.Elev)) {
                            Box(
                                Modifier.fillMaxWidth(ratio.toFloat()).height(6.dp).clip(RoundedCornerShape(3.dp))
                                    .background(if (pct < 10) VmColors.Danger else if (pct < 30) VmColors.Warning else VmColors.Success),
                            )
                        }
                        Row(Modifier.fillMaxWidth().padding(top = 8.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            PillButton("停止攻击", onClick = { stopCombat() }, modifier = Modifier.weight(1f).heightIn(min = 44.dp), enabled = !busy, fontSize = 13, bg = VmColors.Danger)
                            PillButton("攻击最近", onClick = { attackNearest() }, modifier = Modifier.weight(1f).heightIn(min = 44.dp), enabled = !busy, fontSize = 13)
                        }
                    }
                }

                // ── 配置表单 ──
                Text("自动攻击配置", fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, modifier = Modifier.padding(top = 12.dp))
                Row(Modifier.fillMaxWidth().padding(top = 4.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    CombatModeChip("挂机（不移动）", mode == "idle", Modifier.weight(1f)) { mode = "idle" }
                    CombatModeChip("PVP（移动攻击）", mode == "pvp", Modifier.weight(1f)) { mode = "pvp" }
                }
                Text(
                    if (mode == "idle") "站在原地，只打攻击半径内的目标" else "寻路追到攻击半径内攻击",
                    fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 2.dp),
                )
                Row(Modifier.fillMaxWidth().padding(top = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text("启用自动攻击", fontSize = 13.sp, color = VmColors.Ink, modifier = Modifier.weight(1f))
                    Switch(checked = enabled, onCheckedChange = { enabled = it })
                }
                CombatField("扫描半径（格）", scanRadius) { scanRadius = it }
                CombatField("攻击半径（格）", attackRadius) { attackRadius = it }
                Text("目标类型（可多选，不选 = 全部实体）", fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.padding(top = 4.dp))
                val typeOptions = listOf("armor_stand" to "盔甲架", "player" to "玩家", "hostile" to "敌对生物", "object" to "物件类", "all" to "全部实体")
                typeOptions.chunked(3).forEach { row ->
                    Row(Modifier.fillMaxWidth().padding(top = 2.dp), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        row.forEach { (value, label) ->
                            CombatTypeChip(
                                label = label,
                                selected = value in targetTypes,
                                modifier = Modifier.weight(1f),
                            ) {
                                targetTypes = if (value in targetTypes) targetTypes - value else targetTypes + value
                            }
                        }
                    }
                }
                CombatField("攻击间隔（tick）", intervalTick) { intervalTick = it }
                Text("20 tick = 1 秒", fontSize = 10.sp, color = VmColors.Muted)
                Text("攻击节奏", fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.padding(top = 4.dp))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    CombatModeChip("自动（按武器攻速）", intervalMode == "auto", Modifier.weight(1f)) { intervalMode = "auto" }
                    CombatModeChip("手动（用上面间隔）", intervalMode == "manual", Modifier.weight(1f)) { intervalMode = "manual" }
                }
                CombatField("耐久阈值（%）", stopPct) { stopPct = it }
                Text("PVP 技巧", fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.padding(top = 4.dp))
                val trickRows = listOf(
                    Triple("冲刺攻击", sprintAttack) { v: Boolean -> sprintAttack = v },
                    Triple("跳劈", jumpCrit) { v: Boolean -> jumpCrit = v },
                    Triple("W-tap", wtap) { v: Boolean -> wtap = v },
                    Triple("S-tap", stap) { v: Boolean -> stap = v },
                    Triple("环绕走位", strafe) { v: Boolean -> strafe = v },
                )
                trickRows.chunked(2).forEach { row ->
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        row.forEach { (label, checked, setter) ->
                            CombatCheckChip(label, checked, Modifier.weight(1f)) { setter(!checked) }
                        }
                        if (row.size == 1) Spacer(Modifier.weight(1f))
                    }
                }
                Row(Modifier.fillMaxWidth().padding(top = 4.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    PillButton(
                        "激进预设",
                        onClick = {
                            sprintAttack = true; jumpCrit = true; wtap = false; stap = false; strafe = true
                            msg = "已套用激进预设，请点「保存并应用」"
                        },
                        modifier = Modifier.weight(1f).heightIn(min = 44.dp), enabled = !busy, fontSize = 12,
                    )
                    PillButton(
                        "稳健预设",
                        onClick = {
                            sprintAttack = true; jumpCrit = false; wtap = false; stap = false; strafe = false
                            msg = "已套用稳健预设，请点「保存并应用」"
                        },
                        modifier = Modifier.weight(1f).heightIn(min = 44.dp), enabled = !busy, fontSize = 12,
                        bg = VmColors.Sec,
                    )
                }
                Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text("防挂机心跳", fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.weight(1f))
                    Switch(checked = antiAfk, onCheckedChange = { antiAfk = it })
                }
                CombatField("心跳间隔（秒）", antiAfkSec) { antiAfkSec = it }
                Row(Modifier.fillMaxWidth().padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    PillButton("保存并应用（auto-attack）", onClick = { saveAutoAttack() }, modifier = Modifier.weight(1f).heightIn(min = 44.dp), enabled = !busy, fontSize = 12)
                }
                Row(Modifier.fillMaxWidth().padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    PillButton("守护当前位置（guard）", onClick = { saveGuard() }, modifier = Modifier.weight(1f).heightIn(min = 44.dp), enabled = !busy, fontSize = 12, bg = VmColors.Sec)
                }

                // ── 附近实体 ──
                Row(Modifier.fillMaxWidth().padding(top = 14.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text("附近实体（${entities.size}）", fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, modifier = Modifier.weight(1f))
                    PillButton("重新扫描", onClick = { entityTick += 1 }, modifier = Modifier.heightIn(min = 44.dp), fontSize = 12, enabled = !entityLoading)
                }
                if (entityLoading) Text("实体扫描中…", fontSize = 12.sp, color = VmColors.Muted)
                if (!entityLoading && entities.isEmpty()) Text("范围内无实体", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 4.dp))
                entities.forEach { e ->
                    Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text("${combatZhName(e.name)}（${e.name}）", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                            Text("距离 ${"%.1f".format(e.distance)} 米 · ${e.type}", fontSize = 11.sp, color = VmColors.Muted)
                        }
                        PillButton(
                            "攻击",
                            onClick = { attackOne(e.id, combatZhName(e.name)) },
                            modifier = Modifier.heightIn(min = 44.dp),
                            enabled = !busy,
                            fontSize = 12,
                        )
                    }
                }
            }
        }
    }
}

/* ───────────────────────── 本文件私有小组件 ───────────────────────── */

private data class CombatEntityItem(
    val id: Int = 0,
    val name: String = "",
    val displayName: String = "",
    val type: String = "",
    val distance: Double = 0.0,
)

private fun parseCombatEntities(o: JSONObject): List<CombatEntityItem> {
    val arr = o.optJSONArray("entities") ?: return emptyList()
    val out = ArrayList<CombatEntityItem>(arr.length())
    for (i in 0 until arr.length()) {
        val e = arr.optJSONObject(i) ?: continue
        out.add(
            CombatEntityItem(
                id = e.optInt("id", 0),
                name = e.optString("name", ""),
                displayName = e.optString("displayName", ""),
                type = e.optString("type", ""),
                distance = e.optDouble("distance", 0.0),
            )
        )
    }
    return out
}

private fun combatZhName(name: String): String = when (name.lowercase()) {
    "zombie" -> "僵尸"
    "skeleton" -> "骷髅"
    "creeper" -> "苦力怕"
    "spider" -> "蜘蛛"
    "enderman" -> "末影人"
    "player" -> "玩家"
    "armor_stand" -> "盔甲架"
    "item" -> "掉落物"
    "cow" -> "牛"
    "pig" -> "猪"
    "sheep" -> "羊"
    "chicken" -> "鸡"
    "villager" -> "村民"
    "iron_golem" -> "铁傀儡"
    "blaze" -> "烈焰人"
    "witch" -> "女巫"
    "slime" -> "史莱姆"
    "wolf" -> "狼"
    "horse" -> "马"
    "husk" -> "尸壳"
    "drowned" -> "溺尸"
    "stray" -> "流髅"
    "phantom" -> "幻翼"
    "warden" -> "循声守卫"
    "piglin" -> "猪灵"
    else -> name
}

@Composable
private fun CombatNotice(text: String, modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().padding(vertical = 24.dp), contentAlignment = Alignment.Center) {
        Text(text, fontSize = 14.sp, color = VmColors.Muted, textAlign = TextAlign.Center)
    }
}

@Composable
private fun CombatBanner(text: String, danger: Boolean) {
    Box(
        Modifier.fillMaxWidth().padding(top = 4.dp).clip(RoundedCornerShape(10.dp))
            .background(if (danger) VmColors.DangerBg else VmColors.SuccessBg).padding(8.dp),
    ) {
        Text(text, fontSize = 12.sp, color = if (danger) VmColors.Danger else VmColors.Success)
    }
}

@Composable
private fun CombatField(label: String, value: String, onChange: (String) -> Unit) {
    Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(label, fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.width(100.dp))
        OutlinedTextField(
            value = value,
            onValueChange = onChange,
            modifier = Modifier.weight(1f),
            singleLine = true,
            textStyle = TextStyle(fontSize = 13.sp),
        )
    }
}

@Composable
private fun CombatModeChip(text: String, selected: Boolean, modifier: Modifier = Modifier, onClick: () -> Unit) {
    val shape = RoundedCornerShape(12.dp)
    Box(
        modifier = modifier.heightIn(min = 44.dp).clip(shape)
            .background(if (selected) VmColors.AccentSoft else VmColors.Elev)
            .border(1.dp, if (selected) VmColors.Accent else VmColors.Border, shape)
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(text, fontSize = 12.sp, fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal, color = if (selected) VmColors.Accent else VmColors.Sec)
    }
}

@Composable
private fun CombatTypeChip(label: String, selected: Boolean, modifier: Modifier = Modifier, onClick: () -> Unit) {
    val shape = RoundedCornerShape(99.dp)
    Box(
        modifier = modifier.heightIn(min = 44.dp).clip(shape)
            .background(if (selected) VmColors.AccentSoft else VmColors.Elev)
            .border(1.dp, if (selected) VmColors.Accent else VmColors.Border, shape)
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(label, fontSize = 11.sp, color = if (selected) VmColors.Accent else VmColors.Sec)
    }
}

@Composable
private fun CombatCheckChip(label: String, checked: Boolean, modifier: Modifier = Modifier, onClick: () -> Unit) {
    val shape = RoundedCornerShape(10.dp)
    Box(
        modifier = modifier.heightIn(min = 44.dp).clip(shape)
            .background(if (checked) VmColors.AccentSoft else VmColors.Elev)
            .border(1.dp, if (checked) VmColors.Accent else VmColors.Border, shape)
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text((if (checked) "✓ " else "") + label, fontSize = 12.sp, color = if (checked) VmColors.Accent else VmColors.Sec)
    }
}
