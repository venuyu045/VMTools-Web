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
import androidx.compose.ui.draw.clip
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
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.roundToInt

/**
 * 攻击 Tab（MF 独有，重构版）：
 * - 状态卡 + 核心控制（停止攻击 / 攻击最近 / 模式切换 / 总开关）；
 * - 其余表单按「范围与目标」「攻击节奏与防挂机」「PVP 技巧与预设」折叠分组，大幅降噪；
 * - 去掉按钮文案里的 `(auto-attack)` / `(guard)` 开发者括号尾巴。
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
    val engLower = item.botEngine.trim().lowercase()
    if (engLower.isNotBlank() && engLower !in listOf("mineflayer", "mf", "rust_afk", "rust")) {
        CombatNotice("该功能仅 Mineflayer / Rust 支持", modifier)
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

    var rangeExpanded by remember(botId) { mutableStateOf(true) }
    var rhythmExpanded by remember(botId) { mutableStateOf(false) }
    var pvpExpanded by remember(botId) { mutableStateOf(false) }

    var entities by remember(botId) { mutableStateOf<List<CombatEntityItem>>(emptyList()) }
    var entityTick by remember(botId) { mutableStateOf(0) }
    var entityLoading by remember(botId) { mutableStateOf(false) }

    fun reportErr(r: ApiResult.Err) {
        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
        else err = r.message.ifBlank { "操作失败，请重试" }
    }

    fun fillFromConfig(cfg: JSONObject?, activeMode: String?) {
        if (cfg == null) return
        // 「启用自动攻击」开关反映真实运行态：只有 active_mode 非空时才视为已启用
        enabled = !activeMode.isNullOrBlank() && cfg.optBoolean("enabled", false)
        mode = if (cfg.optBoolean("move_to_target", false)) "pvp" else "idle"
        scanRadius = cfg.optInt("scan_radius", cfg.optInt("radius", 8)).toString()
        val ar = cfg.optDouble("attack_radius", 3.0)
        attackRadius = if (ar == Math.floor(ar)) ar.toInt().toString() else String.format(java.util.Locale.US, "%.1f", ar)
        val tts = cfg.optJSONArray("target_types")
        val set = LinkedHashSet<String>()
        if (tts != null) for (i in 0 until tts.length()) {
            val s = tts.optString(i, "")
            if (s.isNotBlank()) set.add(s)
        }
        targetTypes = set
        val tick = cfg.optInt("interval_tick", 0)
        intervalTick = (if (tick > 0) tick else (cfg.optInt("interval_ms", 1000) / 50).coerceAtLeast(1)).toString()
        intervalMode = if (cfg.str("interval_mode", "auto") == "manual") "manual" else "auto"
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
                fillFromConfig(r.data.optJSONObject("config"), r.data.str("active_mode"))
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
                        err = res.str("error").ifBlank { "未找到目标" }
                    } else {
                        msg = "已攻击 ${res?.str("target").orEmpty().ifBlank { "最近目标" }}"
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
                        err = res.str("error").ifBlank { "攻击失败" }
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

    Column(modifier.fillMaxWidth().padding(bottom = 16.dp)) {
        SectionTitle(
            title = "战斗控制",
            actionLabel = if (loading) "刷新中…" else "刷新",
            onAction = { reload += 1; entityTick += 1 },
        )
        if (loadErr != null) VmNoticeBanner("加载战斗状态失败：$loadErr", tone = NoticeTone.Danger, modifier = Modifier.padding(bottom = 6.dp))
        val m1 = msg
        if (!m1.isNullOrBlank()) VmNoticeBanner(m1, tone = NoticeTone.Success, onDismiss = { msg = null }, modifier = Modifier.padding(bottom = 6.dp))
        if (!err.isNullOrBlank()) VmNoticeBanner(err ?: "", tone = NoticeTone.Danger, onDismiss = { err = null }, modifier = Modifier.padding(bottom = 6.dp))

        when {
            status == null && loading -> LoadingView()
            status == null && loadErr != null -> ErrorView(loadErr ?: "加载失败", onRetry = { reload += 1 })
            else -> {
                val st = status
                if (st != null) {
                    val active = st.str("active_mode").orEmpty()
                    val isOn = active.isNotBlank()
                    val badge = when {
                        active == "guard" -> "守护中"
                        active == "auto" -> "攻击中"
                        else -> "未启用"
                    }
                    val dur = st.optJSONObject("durability")
                    val ratio = (dur?.optDouble("ratio", 1.0) ?: 1.0).coerceIn(0.0, 1.0)
                    val pct = (ratio * 100).roundToInt()
                    val durName = dur?.str("zh_name").orEmpty()
                        .ifBlank { dur?.str("display_name").orEmpty() }
                        .ifBlank { dur?.str("name").orEmpty() }
                        .ifBlank { "空手 / 无耐久" }

                    VmCard(padding = 14.dp) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text("当前状态", fontSize = 14.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                                Text(
                                    "附近实体 ${st.optInt("entity_count", 0)} · 模式 ${when (active) { "auto" -> "自动攻击"; "guard" -> "守护"; else -> "待命" }}",
                                    fontSize = 11.sp,
                                    color = VmColors.Muted,
                                )
                            }
                            StatusChip(
                                badge,
                                if (isOn) VmColors.Success else VmColors.Muted,
                                if (isOn) VmColors.SuccessBg else VmColors.Track,
                            )
                        }
                        Spacer(Modifier.height(10.dp))
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Text("主手武器：$durName", fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.weight(1f))
                            Text("$pct%", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                        }
                        Spacer(Modifier.height(4.dp))
                        VmProgressBar(
                            progress = ratio.toFloat(),
                            height = 6.dp,
                            color = if (pct < 10) VmColors.Danger else if (pct < 30) VmColors.Warning else VmColors.Success,
                        )
                        Spacer(Modifier.height(10.dp))
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            SoftPillButton(
                                "停止攻击",
                                onClick = { stopCombat() },
                                modifier = Modifier.weight(1f),
                                fg = VmColors.Danger,
                                bg = VmColors.DangerBg,
                                enabled = !busy,
                                fontSize = 13,
                            )
                            PillButton(
                                "攻击最近",
                                onClick = { attackNearest() },
                                modifier = Modifier.weight(1f),
                                bg = VmColors.Ink,
                                fg = VmColors.White,
                                enabled = !busy,
                                fontSize = 13,
                            )
                        }
                    }
                }

                Spacer(Modifier.height(10.dp))
                VmCard(padding = 14.dp) {
                    VmSegmentedControl(
                        options = listOf("挂机（原地）", "PVP（追击）"),
                        selectedIndex = if (mode == "pvp") 1 else 0,
                        onSelect = { mode = if (it == 1) "pvp" else "idle" },
                    )
                    Spacer(Modifier.height(4.dp))
                    VmSwitchRow(
                        title = "启用自动攻击",
                        subtitle = if (mode == "idle") "原地攻击半径内目标" else "寻路追击目标并攻击",
                        checked = enabled,
                        onCheckedChange = { enabled = it },
                    )
                }

                Spacer(Modifier.height(8.dp))
                VmExpandableCard(
                    title = "范围与目标",
                    subtitle = "扫描 ${scanRadius} 格 · 攻击 ${attackRadius} 格",
                    expanded = rangeExpanded,
                    onToggle = { rangeExpanded = !rangeExpanded },
                ) {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        CombatCompactField("扫描半径（格）", scanRadius, Modifier.weight(1f)) { scanRadius = it }
                        CombatCompactField("攻击半径（格）", attackRadius, Modifier.weight(1f)) { attackRadius = it }
                    }
                    Text("目标类型（不选 = 全部）", fontSize = 12.sp, color = VmColors.Sec, modifier = Modifier.padding(top = 8.dp, bottom = 4.dp))
                    val typeOptions = listOf("armor_stand" to "盔甲架", "player" to "玩家", "hostile" to "敌对生物", "object" to "物件类", "all" to "全部实体")
                    typeOptions.chunked(3).forEach { row ->
                        Row(Modifier.fillMaxWidth().padding(bottom = 6.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            row.forEach { (value, label) ->
                                VmFilterChip(
                                    text = label,
                                    selected = value in targetTypes,
                                    modifier = Modifier.weight(1f),
                                    onClick = {
                                        targetTypes = if (value in targetTypes) targetTypes - value else targetTypes + value
                                    },
                                )
                            }
                            if (row.size < 3) {
                                repeat(3 - row.size) { Spacer(Modifier.weight(1f)) }
                            }
                        }
                    }
                }

                Spacer(Modifier.height(8.dp))
                VmExpandableCard(
                    title = "节奏与防挂机",
                    subtitle = "间隔 ${intervalTick} tick · 耐久阈值 ${stopPct}%",
                    expanded = rhythmExpanded,
                    onToggle = { rhythmExpanded = !rhythmExpanded },
                ) {
                    VmSegmentedControl(
                        options = listOf("自动攻速", "手动间隔"),
                        selectedIndex = if (intervalMode == "manual") 1 else 0,
                        onSelect = { intervalMode = if (it == 1) "manual" else "auto" },
                    )
                    Spacer(Modifier.height(8.dp))
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        CombatCompactField("间隔（tick）", intervalTick, Modifier.weight(1f)) { intervalTick = it }
                        CombatCompactField("耐久阈值（%）", stopPct, Modifier.weight(1f)) { stopPct = it }
                    }
                    Text("20 tick = 1 秒", fontSize = 10.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 2.dp))
                    Spacer(Modifier.height(6.dp))
                    VmSwitchRow(title = "防挂机心跳", checked = antiAfk, onCheckedChange = { antiAfk = it })
                    CombatCompactField("心跳间隔（秒）", antiAfkSec, Modifier.fillMaxWidth()) { antiAfkSec = it }
                }

                Spacer(Modifier.height(8.dp))
                VmExpandableCard(
                    title = "PVP 技巧与预设",
                    subtitle = "冲刺 / 跳劈 / W-tap / S-tap / 环绕",
                    expanded = pvpExpanded,
                    onToggle = { pvpExpanded = !pvpExpanded },
                ) {
                    val trickRows = listOf(
                        Triple("冲刺攻击", sprintAttack) { v: Boolean -> sprintAttack = v },
                        Triple("跳劈", jumpCrit) { v: Boolean -> jumpCrit = v },
                        Triple("W-tap", wtap) { v: Boolean -> wtap = v },
                        Triple("S-tap", stap) { v: Boolean -> stap = v },
                        Triple("环绕走位", strafe) { v: Boolean -> strafe = v },
                    )
                    trickRows.chunked(2).forEach { row ->
                        Row(Modifier.fillMaxWidth().padding(bottom = 6.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            row.forEach { (label, checked, setter) ->
                                CombatCheckChip(label, checked, Modifier.weight(1f)) { setter(!checked) }
                            }
                            if (row.size == 1) Spacer(Modifier.weight(1f))
                        }
                    }
                    Row(Modifier.fillMaxWidth().padding(top = 4.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedPillButton(
                            "套用激进预设",
                            onClick = {
                                sprintAttack = true; jumpCrit = true; wtap = false; stap = false; strafe = true
                                msg = "已套用激进预设，请点击「保存配置」生效"
                            },
                            modifier = Modifier.weight(1f),
                            enabled = !busy,
                            fontSize = 12,
                        )
                        OutlinedPillButton(
                            "套用稳健预设",
                            onClick = {
                                sprintAttack = true; jumpCrit = false; wtap = false; stap = false; strafe = false
                                msg = "已套用稳健预设，请点击「保存配置」生效"
                            },
                            modifier = Modifier.weight(1f),
                            enabled = !busy,
                            fontSize = 12,
                        )
                    }
                }

                Spacer(Modifier.height(10.dp))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    PillButton(
                        "保存配置",
                        onClick = { saveAutoAttack() },
                        modifier = Modifier.weight(1f),
                        bg = VmColors.Accent,
                        fg = VmColors.White,
                        enabled = !busy,
                        fontSize = 14,
                    )
                    OutlinedPillButton(
                        "守护当前位置",
                        onClick = { saveGuard() },
                        modifier = Modifier.weight(1f),
                        enabled = !busy,
                        fontSize = 14,
                    )
                }

                SectionTitle(
                    title = "附近实体（${entities.size}）",
                    actionLabel = if (entityLoading) "扫描中…" else "重新扫描",
                    onAction = { entityTick += 1 },
                )
                if (!entityLoading && entities.isEmpty()) {
                    VmCard(padding = 10.dp) {
                        EmptyView("扫描范围内无实体")
                    }
                } else if (entities.isNotEmpty()) {
                    VmCard(padding = 6.dp, corner = 18.dp) {
                        entities.forEachIndexed { idx, e ->
                            Row(
                                Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 8.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Column(Modifier.weight(1f)) {
                                    Text("${combatZhName(e.name)}（${e.name}）", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                                    Text(
                                        java.lang.String.format(java.util.Locale.US, "距离 %.1f 米 · %s", e.distance, e.type),
                                        fontSize = 11.sp,
                                        color = VmColors.Muted,
                                    )
                                }
                                SoftPillButton(
                                    "攻击",
                                    onClick = { attackOne(e.id, combatZhName(e.name)) },
                                    enabled = !busy,
                                    fontSize = 12,
                                )
                            }
                            if (idx < entities.lastIndex) ThinDivider(Modifier.padding(horizontal = 8.dp))
                        }
                    }
                }
            }
        }
    }
}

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
                name = e.str("name", ""),
                displayName = e.str("displayName", ""),
                type = e.str("type", ""),
                distance = e.optDouble("distance", 0.0),
            ),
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
    "stray" -> "流浪者"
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
private fun CombatCompactField(
    label: String,
    value: String,
    modifier: Modifier = Modifier,
    onChange: (String) -> Unit,
) {
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        label = { Text(label, fontSize = 11.sp) },
        modifier = modifier,
        singleLine = true,
        textStyle = TextStyle(fontSize = 13.sp),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
        shape = RoundedCornerShape(12.dp),
        colors = vmTextFieldColors(),
    )
}

@Composable
private fun CombatCheckChip(label: String, checked: Boolean, modifier: Modifier = Modifier, onClick: () -> Unit) {
    val shape = RoundedCornerShape(10.dp)
    Box(
        modifier = modifier
            .heightIn(min = 38.dp)
            .clip(shape)
            .background(if (checked) VmColors.AccentSoft else VmColors.Elev)
            .border(1.dp, if (checked) VmColors.Accent else VmColors.Border, shape)
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            (if (checked) "✓ " else "") + label,
            fontSize = 12.sp,
            fontWeight = if (checked) FontWeight.SemiBold else FontWeight.Normal,
            color = if (checked) VmColors.AccentDeep else VmColors.Sec,
        )
    }
}
