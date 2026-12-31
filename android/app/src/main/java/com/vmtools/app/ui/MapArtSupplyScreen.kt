package com.vmtools.app.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.MapArtFoodBoxes
import com.vmtools.app.data.MapArtFoodConfig
import com.vmtools.app.data.MapArtSleepPoint
import com.vmtools.app.data.MapArtSupplyApi
import com.vmtools.app.data.MapArtSupplyBoxItem
import com.vmtools.app.data.MapArtSupplyConfig
import com.vmtools.app.data.MapArtSupplyCoord
import com.vmtools.app.data.MapArtSupplyTemplate
import com.vmtools.app.data.MapArtSummary
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/* ───────────────────────── 页面内部草稿模型（全部本地） ───────────────────────── */

/** 坐标三输入草稿：用字符串承接输入，保存时再校验整数。 */
private data class CoordDraft(
    val x: String = "0",
    val y: String = "0",
    val z: String = "0",
)

/** 单个材料的潜影盒草稿（含名称，便于展开卡标题）。 */
private data class SupplyBoxDraft(
    val itemId: String = "",
    val displayName: String = "",
    val boxes: List<CoordDraft> = emptyList(),
)

/** 指令段表单草稿。 */
private data class CommandDraft(
    val go: String = "",
    val save: String = "",
    val returnCmd: String = "",
    val returnFixed: String = "",
    val pathMode: String = "region",
    val stripResetMode: String = "",
)

/** 食物配置表单草稿（数字先以字符串收录，保存前校验）。 */
private data class FoodConfigDraft(
    val itemId: String = "",
    val goCommand: String = "",
    val waitAfterGoMs: String = "5000",
    val eatThresholdFood: String = "15",
    val eatThresholdHealth: String = "15",
    val autoEatEnabled: Boolean = false,
    val autoFoodRestockEnabled: Boolean = false,
)

/** 每 Bot 独立床行状态。 */
private data class BotSleepRow(
    val botId: String = "",
    val botName: String = "",
    val loaded: Boolean = false,
    val sleepPoint: MapArtSupplyCoord? = null,
    val error: String? = null,
    val x: String = "0",
    val y: String = "0",
    val z: String = "0",
)

/* ───────────────────────── 通用小部件 ───────────────────────── */

/** 紧凑输入框：统一 12dp 圆角 + 主题输入配色。 */
@Composable
private fun SupplyTextField(
    label: String,
    value: String,
    onValueChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    placeholder: String = "",
    numeric: Boolean = false,
) {
    OutlinedTextField(
        value = value,
        onValueChange = onValueChange,
        label = { Text(label, fontSize = 12.sp) },
        placeholder = { if (placeholder.isNotBlank()) Text(placeholder, fontSize = 12.sp, color = VmColors.Muted) },
        singleLine = true,
        textStyle = TextStyle(fontSize = 13.sp),
        keyboardOptions = KeyboardOptions(keyboardType = if (numeric) KeyboardType.Number else KeyboardType.Text),
        shape = RoundedCornerShape(12.dp),
        colors = vmTextFieldColors(),
        modifier = modifier,
    )
}

/** 简易下拉选择器（点开 DropdownMenu，不用 ExposedDropdown 实验 API）。 */
@Composable
private fun SupplyDropdown(
    label: String,
    value: String,
    options: List<Pair<String, String>>,
    onSelect: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    var open by remember { mutableStateOf(false) }
    val display = options.firstOrNull { it.first == value }?.second ?: value.ifBlank { "未选择" }
    Column(modifier.fillMaxWidth().padding(vertical = 4.dp)) {
        Text(label, fontSize = 12.sp, color = VmColors.Muted)
        Spacer(Modifier.height(3.dp))
        Box {
            Row(
                Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .background(VmColors.Elev)
                    .border(1.dp, VmColors.Border, RoundedCornerShape(12.dp))
                    .clickable { open = true }
                    .padding(horizontal = 12.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    display,
                    fontSize = 13.sp,
                    color = VmColors.Ink,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                Text("▾", fontSize = 13.sp, color = VmColors.Muted)
            }
            DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
                options.forEach { (v, l) ->
                    DropdownMenuItem(
                        text = { Text(if (v == value) "✓ $l" else l, fontSize = 13.sp) },
                        onClick = { open = false; onSelect(v) },
                    )
                }
            }
        }
    }
}

/** 一行坐标编辑器：#序号 + X/Y/Z 三输入 + 删除。 */
@Composable
private fun CoordEditRow(
    index: Int,
    coord: CoordDraft,
    onChange: (CoordDraft) -> Unit,
    onRemove: (() -> Unit)? = null,
) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 3.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Text("#${index + 1}", fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.width(20.dp))
        SupplyTextField("X", coord.x, { onChange(coord.copy(x = it)) }, Modifier.weight(1f))
        SupplyTextField("Y", coord.y, { onChange(coord.copy(y = it)) }, Modifier.weight(1f))
        SupplyTextField("Z", coord.z, { onChange(coord.copy(z = it)) }, Modifier.weight(1f))
        if (onRemove != null) {
            Box(
                Modifier
                    .heightIn(min = 44.dp)
                    .clip(RoundedCornerShape(10.dp))
                    .clickable(onClick = onRemove)
                    .padding(horizontal = 5.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text("删除", fontSize = 12.sp, color = VmColors.Danger)
            }
        }
    }
}

/** 小号“＋ 添加...”动作文字按钮。 */
@Composable
private fun AddActionRow(text: String, onClick: () -> Unit) {
    Box(
        Modifier
            .fillMaxWidth()
            .heightIn(min = 40.dp)
            .clip(RoundedCornerShape(10.dp))
            .clickable(onClick = onClick)
            .padding(horizontal = 2.dp),
        contentAlignment = Alignment.CenterStart,
    ) {
        Text(text, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.AccentDeep)
    }
}

private fun coordDraftFrom(c: MapArtSupplyCoord): CoordDraft =
    CoordDraft(x = c.x.toString(), y = c.y.toString(), z = c.z.toString())

private fun parseCoordDraft(c: CoordDraft): MapArtSupplyCoord? {
    val x = c.x.trim().toIntOrNull() ?: return null
    val y = c.y.trim().toIntOrNull() ?: return null
    val z = c.z.trim().toIntOrNull() ?: return null
    return MapArtSupplyCoord(x = x, y = y, z = z)
}

/* ───────────────────────── 页面主体 ───────────────────────── */

/**
 * 地图画「补货配置」页（v0.5.0 §1.2 A1~A9）。
 *
 * 四段：指令 / 潜影盒 / 食物 / 睡眠。每段一屏、一个主保存按钮，结果走 VmFloatingToast。
 * 数据由 ContentRevisionEffect 版本驱动自动刷新（reload += 1）。
 */
@Composable
fun MapArtSupplyScreen(
    session: Session,
    taskId: String,
    onBack: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    // v0.5.0 QA P2-1：系统返回键先回地图画详情（不是直接跳回任务列表）。
    BackHandler(onBack = onBack)
    var section by remember(taskId) { mutableStateOf(0) }
    var reload by remember(taskId) { mutableStateOf(0) }
    var toastMsg by remember(taskId) { mutableStateOf<String?>(null) }
    var toastTone by remember(taskId) { mutableStateOf(NoticeTone.Success) }
    val scope = rememberCoroutineScope()

    fun showToast(msg: String, tone: NoticeTone = NoticeTone.Success) {
        toastMsg = msg
        toastTone = tone
    }

    /* ── 指令段状态 ── */
    var cfgState by remember(taskId) { mutableStateOf<UiState<MapArtSupplyConfig>>(UiState.Loading) }
    var cmdDraft by remember(taskId) { mutableStateOf(CommandDraft()) }
    var cfgSaving by remember(taskId) { mutableStateOf(false) }
    var cfgDirty by remember(taskId) { mutableStateOf(false) }

    /* ── 潜影盒段状态 ── */
    var boxState by remember(taskId) { mutableStateOf<UiState<List<MapArtSupplyBoxItem>>>(UiState.Loading) }
    var boxDrafts by remember(taskId) { mutableStateOf<List<SupplyBoxDraft>>(emptyList()) }
    var boxExpanded by remember(taskId) { mutableStateOf<Set<String>>(emptySet()) }
    var boxSaving by remember(taskId) { mutableStateOf(false) }
    var boxDirty by remember(taskId) { mutableStateOf(false) }
    var templateState by remember(taskId) { mutableStateOf<UiState<List<MapArtSupplyTemplate>>>(UiState.Loading) }
    var pendingTemplate by remember(taskId) { mutableStateOf<MapArtSupplyTemplate?>(null) }
    var templateApplying by remember(taskId) { mutableStateOf(false) }

    /* ── 食物段状态（全局共享） ── */
    var foodState by remember(taskId) { mutableStateOf<UiState<MapArtFoodConfig>>(UiState.Loading) }
    var foodDraft by remember(taskId) { mutableStateOf(FoodConfigDraft()) }
    var foodSaving by remember(taskId) { mutableStateOf(false) }
    var foodDirty by remember(taskId) { mutableStateOf(false) }
    var foodBoxState by remember(taskId) { mutableStateOf<UiState<MapArtFoodBoxes>>(UiState.Loading) }
    var foodBoxItemId by remember(taskId) { mutableStateOf("") }
    var foodBoxDrafts by remember(taskId) { mutableStateOf<List<CoordDraft>>(emptyList()) }
    var foodBoxSaving by remember(taskId) { mutableStateOf(false) }
    var foodBoxDirty by remember(taskId) { mutableStateOf(false) }

    /* ── 睡眠段状态 ── */
    var sleepState by remember(taskId) { mutableStateOf<UiState<MapArtSleepPoint>>(UiState.Loading) }
    var sleepDraft by remember(taskId) { mutableStateOf(CoordDraft()) }
    var sleepSaving by remember(taskId) { mutableStateOf(false) }
    var sleepDirty by remember(taskId) { mutableStateOf(false) }
    var summaryState by remember(taskId) { mutableStateOf<UiState<MapArtSummary>>(UiState.Loading) }
    var botSleepRows by remember(taskId) { mutableStateOf<List<BotSleepRow>>(emptyList()) }
    var botSleepLoading by remember(taskId) { mutableStateOf(false) }
    var botSleepBusyId by remember(taskId) { mutableStateOf<String?>(null) }
    // 记录正在编辑但尚未保存的 Bot 独立床，避免版本刷新覆盖用户输入
    var botSleepDirtyIds by remember(taskId) { mutableStateOf<Set<String>>(emptySet()) }
    // 自动刷新节流：map_art 分片含进度版本（任务运行时约 2 秒变化一次），
    // 补货配置页无需跟随进度重拉，限制为最多每 10 秒一次，且草稿未保存时不刷新。
    var lastAutoReloadAt by remember(taskId) { mutableStateOf(0L) }

    /* ───────────────────────── 数据加载（reload 变更即重拉） ───────────────────────── */

    // 指令段：GET /api/build/map-art/tasks/{id}/supply-config
    LaunchedEffect(taskId, reload) {
        if (cfgState !is UiState.Success) cfgState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { MapArtSupplyApi.getSupplyConfig(session.baseUrl, session.token, taskId) }) {
            is ApiResult.Ok -> {
                cfgState = UiState.Success(r.data)
                if (!cfgDirty) {
                    cmdDraft = CommandDraft(
                        go = r.data.go,
                        save = r.data.save,
                        returnCmd = r.data.returnCmd,
                        returnFixed = r.data.returnFixed,
                        pathMode = r.data.pathMode.ifBlank { "region" },
                        stripResetMode = r.data.stripResetMode,
                    )
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (cfgState !is UiState.Success) cfgState = UiState.Error(r.message)
            }
        }
    }

    // 潜影盒段：GET /api/build/map-art/tasks/{id}/supply-boxes
    LaunchedEffect(taskId, reload) {
        if (boxState !is UiState.Success) boxState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { MapArtSupplyApi.getSupplyBoxes(session.baseUrl, session.token, taskId) }) {
            is ApiResult.Ok -> {
                boxState = UiState.Success(r.data)
                if (!boxDirty) {
                    boxDrafts = r.data.map { item ->
                        SupplyBoxDraft(
                            itemId = item.itemId,
                            displayName = item.displayName,
                            boxes = item.boxes.map { coordDraftFrom(it) },
                        )
                    }
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (boxState !is UiState.Success) boxState = UiState.Error(r.message)
            }
        }
    }

    // 食物配置：GET .../food-config（全局共享）
    LaunchedEffect(taskId, reload) {
        if (foodState !is UiState.Success) foodState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { MapArtSupplyApi.getFoodConfig(session.baseUrl, session.token, taskId) }) {
            is ApiResult.Ok -> {
                foodState = UiState.Success(r.data)
                if (!foodDirty) {
                    foodDraft = FoodConfigDraft(
                        itemId = r.data.itemId,
                        goCommand = r.data.goCommand,
                        waitAfterGoMs = r.data.waitAfterGoMs.toString(),
                        eatThresholdFood = r.data.eatThresholdFood.toString(),
                        eatThresholdHealth = r.data.eatThresholdHealth.toString(),
                        autoEatEnabled = r.data.autoEatEnabled,
                        autoFoodRestockEnabled = r.data.autoFoodRestockEnabled,
                    )
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (foodState !is UiState.Success) foodState = UiState.Error(r.message)
            }
        }
    }

    // 食物潜影盒：GET .../food-boxes（全局共享）
    LaunchedEffect(taskId, reload) {
        if (foodBoxState !is UiState.Success) foodBoxState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { MapArtSupplyApi.getFoodBoxes(session.baseUrl, session.token, taskId) }) {
            is ApiResult.Ok -> {
                foodBoxState = UiState.Success(r.data)
                foodBoxItemId = r.data.itemId
                if (!foodBoxDirty) foodBoxDrafts = r.data.boxes.map { coordDraftFrom(it) }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (foodBoxState !is UiState.Success) foodBoxState = UiState.Error(r.message)
            }
        }
    }

    // 任务睡觉点：GET .../sleep-point
    LaunchedEffect(taskId, reload) {
        if (sleepState !is UiState.Success) sleepState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { MapArtSupplyApi.getSleepPoint(session.baseUrl, session.token, taskId) }) {
            is ApiResult.Ok -> {
                sleepState = UiState.Success(r.data)
                if (!sleepDirty) {
                    sleepDraft = CoordDraft(
                        x = (r.data.x ?: 0).toString(),
                        y = (r.data.y ?: 0).toString(),
                        z = (r.data.z ?: 0).toString(),
                    )
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (sleepState !is UiState.Success) sleepState = UiState.Error(r.message)
            }
        }
    }

    // 补货模板列表
    LaunchedEffect(taskId, reload) {
        if (templateState !is UiState.Success) templateState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { MapArtSupplyApi.getSupplyTemplates(session.baseUrl, session.token) }) {
            is ApiResult.Ok -> templateState = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (templateState !is UiState.Success) templateState = UiState.Error(r.message)
            }
        }
    }

    // 任务 summary 的 bots → 逐个 GET /api/mcc-bots/{bot_id}/sleep/status 取 sleep_point
    LaunchedEffect(taskId, reload) {
        if (summaryState !is UiState.Success) summaryState = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { ApiClient.mapArtSummary(session.baseUrl, session.token, taskId) }) {
            is ApiResult.Ok -> {
                summaryState = UiState.Success(r.data)
                val bots = r.data.bots
                if (bots.isEmpty()) {
                    botSleepRows = emptyList()
                    botSleepDirtyIds = emptySet()
                    botSleepLoading = false
                } else {
                    botSleepLoading = true
                    // 并行读取每个 Bot 的睡眠状态，避免 Bot 较多时串行 N+1 放大耗时
                    val results = bots.map { b ->
                        async(Dispatchers.IO) {
                            b to MapArtSupplyApi.getBotSleepStatus(session.baseUrl, session.token, b.botId)
                        }
                    }.awaitAll()
                    val rows = ArrayList<BotSleepRow>()
                    var unauthorizedMessage: String? = null
                    for ((b, sr) in results) {
                        when (sr) {
                            is ApiResult.Ok -> rows.add(
                                BotSleepRow(
                                    botId = b.botId,
                                    botName = b.botName,
                                    loaded = true,
                                    sleepPoint = sr.data.sleepPoint,
                                    x = (sr.data.sleepPoint?.x ?: 0).toString(),
                                    y = (sr.data.sleepPoint?.y ?: 0).toString(),
                                    z = (sr.data.sleepPoint?.z ?: 0).toString(),
                                )
                            )
                            is ApiResult.Err -> {
                                if (sr.code == 401) {
                                    unauthorizedMessage = sr.message
                                    break
                                }
                                rows.add(
                                    BotSleepRow(
                                        botId = b.botId,
                                        botName = b.botName,
                                        loaded = false,
                                        error = sr.message,
                                    )
                                )
                            }
                        }
                    }
                    if (unauthorizedMessage != null) {
                        botSleepLoading = false
                        onUnauthorized(unauthorizedMessage)
                        return@LaunchedEffect
                    }
                    // 有未保存编辑时保留当前行，仅追加新出现的 Bot 行
                    if (botSleepDirtyIds.isEmpty()) {
                        botSleepRows = rows
                    } else {
                        val known = botSleepRows.map { it.botId }.toSet()
                        botSleepRows = botSleepRows + rows.filter { it.botId !in known }
                    }
                    botSleepLoading = false
                }
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (summaryState !is UiState.Success) summaryState = UiState.Error(r.message)
            }
        }
    }

    // 按 map_art 分片监听（避免无关模块变动触发补货页重拉）
    ContentRevisionEffect(session, part = "map_art") {
        val anyDirty = cfgDirty || boxDirty || foodDirty || foodBoxDirty || sleepDirty || botSleepDirtyIds.isNotEmpty()
        val now = System.currentTimeMillis()
        if (!anyDirty && now - lastAutoReloadAt >= 10_000L) {
            lastAutoReloadAt = now
            reload += 1
        }
    }

    /* ───────────────────────── 保存动作 ───────────────────────── */

    fun doSaveCommand() {
        if (cfgSaving) return
        cfgSaving = true
        scope.launch {
            val payload = MapArtSupplyConfig(
                go = cmdDraft.go.trim(),
                save = cmdDraft.save.trim(),
                returnCmd = cmdDraft.returnCmd.trim(),
                returnFixed = cmdDraft.returnFixed.trim(),
                pathMode = cmdDraft.pathMode,
                stripResetMode = cmdDraft.stripResetMode,
            )
            val r = withContext(Dispatchers.IO) {
                MapArtSupplyApi.saveSupplyConfig(session.baseUrl, session.token, taskId, payload)
            }
            cfgSaving = false
            when (r) {
                is ApiResult.Ok -> {
                    cfgDirty = false
                    showToast("补货指令已保存")
                    reload += 1
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else showToast("保存失败：${r.message}", NoticeTone.Danger)
                }
            }
        }
    }

    fun doSaveBoxes() {
        if (boxSaving) return
        val payload = ArrayList<MapArtSupplyBoxItem>()
        var droppedZeros = 0
        for (item in boxDrafts) {
            val coords = ArrayList<MapArtSupplyCoord>()
            for (c in item.boxes) {
                val parsed = parseCoordDraft(c)
                if (parsed == null) {
                    showToast("潜影盒坐标必须是整数", NoticeTone.Danger)
                    return
                }
                if (parsed.x == 0 && parsed.y == 0 && parsed.z == 0) {
                    droppedZeros += 1
                    continue
                }
                coords.add(parsed)
            }
            payload.add(MapArtSupplyBoxItem(itemId = item.itemId, displayName = item.displayName, boxes = coords))
        }
        boxSaving = true
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                MapArtSupplyApi.saveSupplyBoxes(session.baseUrl, session.token, taskId, payload)
            }
            boxSaving = false
            when (r) {
                is ApiResult.Ok -> {
                    boxDirty = false
                    val note = if (droppedZeros > 0) "（已忽略 $droppedZeros 个 (0,0,0) 占位行）" else ""
                    showToast("潜影盒配置已保存（${r.data} 个坐标）$note", if (droppedZeros > 0) NoticeTone.Warning else NoticeTone.Success)
                    reload += 1
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else showToast("保存失败：${r.message}", NoticeTone.Danger)
                }
            }
        }
    }

    fun doSaveFoodConfig() {
        if (foodSaving) return
        val wait = foodDraft.waitAfterGoMs.trim().toIntOrNull()
        val tf = foodDraft.eatThresholdFood.trim().toIntOrNull()
        val th = foodDraft.eatThresholdHealth.trim().toIntOrNull()
        if (wait == null || wait < 0) {
            showToast("「指令后等待」必须是大于等于 0 的整数（毫秒）", NoticeTone.Danger)
            return
        }
        if (tf == null || tf !in 1..20 || th == null || th !in 1..20) {
            showToast("进食阈值必须是 1~20 的整数", NoticeTone.Danger)
            return
        }
        foodSaving = true
        scope.launch {
            val payload = MapArtFoodConfig(
                itemId = foodDraft.itemId.trim(),
                goCommand = foodDraft.goCommand.trim(),
                waitAfterGoMs = wait,
                eatThresholdFood = tf,
                eatThresholdHealth = th,
                autoEatEnabled = foodDraft.autoEatEnabled,
                autoFoodRestockEnabled = foodDraft.autoFoodRestockEnabled,
            )
            val r = withContext(Dispatchers.IO) {
                MapArtSupplyApi.saveFoodConfig(session.baseUrl, session.token, taskId, payload)
            }
            foodSaving = false
            when (r) {
                is ApiResult.Ok -> {
                    foodDirty = false
                    showToast("食物配置已保存（全局共享）")
                    reload += 1
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else showToast("保存失败：${r.message}", NoticeTone.Danger)
                }
            }
        }
    }

    fun doSaveFoodBoxes() {
        if (foodBoxSaving) return
        val coords = ArrayList<MapArtSupplyCoord>()
        for (c in foodBoxDrafts) {
            val parsed = parseCoordDraft(c)
            if (parsed == null) {
                showToast("食物潜影盒坐标必须是整数", NoticeTone.Danger)
                return
            }
            if (parsed.x == 0 && parsed.y == 0 && parsed.z == 0) continue
            coords.add(parsed)
        }
        val itemId = foodDraft.itemId.trim().ifBlank { foodBoxItemId }
        if (itemId.isBlank()) {
            showToast("请先填写食物类型 item_id", NoticeTone.Danger)
            return
        }
        foodBoxSaving = true
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                MapArtSupplyApi.saveFoodBoxes(session.baseUrl, session.token, taskId, itemId, coords)
            }
            foodBoxSaving = false
            when (r) {
                is ApiResult.Ok -> {
                    foodBoxDirty = false
                    showToast("食物潜影盒坐标已保存")
                    reload += 1
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else showToast("保存失败：${r.message}", NoticeTone.Danger)
                }
            }
        }
    }

    fun doSaveSleepPoint() {
        if (sleepSaving) return
        val x = sleepDraft.x.trim().toIntOrNull()
        val y = sleepDraft.y.trim().toIntOrNull()
        val z = sleepDraft.z.trim().toIntOrNull()
        if (x == null || y == null || z == null) {
            showToast("睡觉点坐标必须是整数", NoticeTone.Danger)
            return
        }
        sleepSaving = true
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                MapArtSupplyApi.saveSleepPoint(session.baseUrl, session.token, taskId, x, y, z)
            }
            sleepSaving = false
            when (r) {
                is ApiResult.Ok -> {
                    sleepDirty = false
                    showToast("睡觉点已保存（全 0 = 清空）")
                    reload += 1
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else showToast("保存失败：${r.message}", NoticeTone.Danger)
                }
            }
        }
    }

    fun doSaveBotSleep(row: BotSleepRow) {
        if (botSleepBusyId != null) return
        val x = row.x.trim().toIntOrNull()
        val y = row.y.trim().toIntOrNull()
        val z = row.z.trim().toIntOrNull()
        if (x == null || y == null || z == null) {
            showToast("该 Bot 的床坐标必须是整数", NoticeTone.Danger)
            return
        }
        if (x == 0 && y == 0 && z == 0) {
            showToast("请先填写该 Bot 的床坐标（全 0 请用「清除」）", NoticeTone.Warning)
            return
        }
        botSleepBusyId = row.botId
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                MapArtSupplyApi.saveBotSleepPoint(session.baseUrl, session.token, row.botId, x, y, z)
            }
            botSleepBusyId = null
            when (r) {
                is ApiResult.Ok -> {
                    botSleepDirtyIds = botSleepDirtyIds - row.botId
                    showToast("${row.botName.ifBlank { shortId(row.botId) }} 的独立床已保存（优先于默认床）")
                    reload += 1
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else showToast("保存失败：${r.message}", NoticeTone.Danger)
                }
            }
        }
    }

    fun doClearBotSleep(row: BotSleepRow) {
        if (botSleepBusyId != null) return
        botSleepBusyId = row.botId
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                MapArtSupplyApi.clearBotSleepPoint(session.baseUrl, session.token, row.botId)
            }
            botSleepBusyId = null
            when (r) {
                is ApiResult.Ok -> {
                    botSleepDirtyIds = botSleepDirtyIds - row.botId
                    showToast("${row.botName.ifBlank { shortId(row.botId) }} 的独立床已清除（回退默认床）")
                    botSleepRows = botSleepRows.map {
                        if (it.botId == row.botId) it.copy(sleepPoint = null, x = "0", y = "0", z = "0") else it
                    }
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else showToast("清除失败：${r.message}", NoticeTone.Danger)
                }
            }
        }
    }

    val taskName = (summaryState as? UiState.Success)?.data?.name.orEmpty()

    /* ───────────────────────── 页面骨架 ───────────────────────── */

    Box(Modifier.fillMaxSize().background(VmColors.Bg).navigationBarsPadding().imePadding()) {
        Column(
            Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 14.dp)
                .padding(top = 8.dp, bottom = 24.dp),
        ) {
            PageHeader(
                title = "补货配置",
                subtitle = if (taskName.isNotBlank()) "任务：$taskName · 改「补什么、去哪拿、睡哪」" else "改「补什么、去哪拿、睡哪」的补货配置",
                onBack = onBack,
                trailing = {
                    RoundIconButton(R.drawable.ic_refresh, "刷新", onClick = { reload += 1 }, size = 34.dp)
                },
            )
            VmSegmentedControl(
                options = listOf("指令", "潜影盒", "食物", "睡眠"),
                selectedIndex = section,
                onSelect = { section = it },
            )
            Spacer(Modifier.height(10.dp))

            when (section) {
                /* ════════════════════ 0 · 指令 ════════════════════ */
                0 -> when (val st = cfgState) {
                    is UiState.Loading -> LoadingView()
                    is UiState.Error -> ErrorView(st.message, onRetry = { reload += 1 })
                    is UiState.Success -> {
                        SectionTitle("补货传送指令")
                        VmCard(padding = 14.dp, corner = 16.dp) {
                            SupplyTextField(
                                "前往补给点（go）", cmdDraft.go,
                                { cmdDraft = cmdDraft.copy(go = it); cfgDirty = true },
                                Modifier.fillMaxWidth(), "/ehomes mdssj",
                            )
                            Spacer(Modifier.height(6.dp))
                            SupplyTextField(
                                "暂存当前位置（save）", cmdDraft.save,
                                { cmdDraft = cmdDraft.copy(save = it); cfgDirty = true },
                                Modifier.fillMaxWidth(), "/esethome dth",
                            )
                            Spacer(Modifier.height(6.dp))
                            SupplyTextField(
                                "返回工作位置（return）", cmdDraft.returnCmd,
                                { cmdDraft = cmdDraft.copy(returnCmd = it); cfgDirty = true },
                                Modifier.fillMaxWidth(), "/ehomes dth",
                            )
                            Spacer(Modifier.height(6.dp))
                            SupplyTextField(
                                "固定返回（兜底，return_fixed）", cmdDraft.returnFixed,
                                { cmdDraft = cmdDraft.copy(returnFixed = it); cfgDirty = true },
                                Modifier.fillMaxWidth(), "/ehomes mapart",
                            )
                            Spacer(Modifier.height(6.dp))
                            Text(
                                "补货流程：暂存当前位置 → 前往补给点取货 → 返回工作位置；回不去时自动用「固定返回」兜底。",
                                fontSize = 11.sp, color = VmColors.Muted,
                            )
                        }
                        Spacer(Modifier.height(10.dp))
                        SectionTitle("建造推进模式")
                        VmCard(padding = 14.dp, corner = 16.dp) {
                            SupplyDropdown(
                                label = "推进模式 path_mode",
                                value = cmdDraft.pathMode,
                                options = listOf(
                                    "region" to "默认（区域前沿爬行 · 稳）",
                                    "strip_band" to "长条带直走（推荐 · 带宽 8 × 段长 64 S 型往返）",
                                    "strip_sweep" to "条带扫掠（16×16 小区 · 多 Bot 可并行）",
                                ),
                                onSelect = { cmdDraft = cmdDraft.copy(pathMode = it); cfgDirty = true },
                            )
                            SupplyDropdown(
                                label = "每区复位方式 strip_reset_mode",
                                value = cmdDraft.stripResetMode,
                                options = listOf(
                                    "" to "跟随全局（默认 /ehomes dth）",
                                    "ehomes" to "/ehomes 锚点复位（无 /tp 服推荐）",
                                    "tp" to "/tp 直接传送复位（需 OP 权限）",
                                    "off" to "不复位（纯 pathfinder 跨区寻路）",
                                ),
                                onSelect = { cmdDraft = cmdDraft.copy(stripResetMode = it); cfgDirty = true },
                            )
                            Text(
                                "推荐 strip_band（单 Bot 沿带宽中线 S 型直走，少转圈少复位）；多 Bot 并行请选 strip_sweep。",
                                fontSize = 11.sp, color = VmColors.Muted,
                            )
                        }
                        Spacer(Modifier.height(12.dp))
                        PillButton(
                            "保存指令与推进模式",
                            onClick = { doSaveCommand() },
                            modifier = Modifier.fillMaxWidth(),
                            bg = VmColors.Accent,
                            fg = VmColors.White,
                            enabled = !cfgSaving,
                            fontSize = 14,
                        )
                    }
                }

                /* ════════════════════ 1 · 潜影盒 ════════════════════ */
                1 -> when (val st = boxState) {
                    is UiState.Loading -> LoadingView()
                    is UiState.Error -> ErrorView(st.message, onRetry = { reload += 1 })
                    is UiState.Success -> {
                        if (boxDrafts.isEmpty()) {
                            VmCard(padding = 12.dp, corner = 16.dp) {
                                EmptyView("暂无材料需求", hint = "任务需先解析投影生成材料后才能配置潜影盒坐标")
                            }
                        } else {
                            Text(
                                "共 ${boxDrafts.size} 种材料 · 已配置 ${boxDrafts.sumOf { it.boxes.size }} 个坐标",
                                fontSize = 12.sp, color = VmColors.Muted,
                            )
                            Spacer(Modifier.height(6.dp))
                            boxDrafts.forEachIndexed { idx, item ->
                                SupplyBoxItemEditor(
                                    item = item,
                                    expanded = item.itemId in boxExpanded,
                                    onToggle = {
                                        boxExpanded = if (item.itemId in boxExpanded) boxExpanded - item.itemId else boxExpanded + item.itemId
                                    },
                                    onChange = { changed ->
                                        boxDrafts = boxDrafts.mapIndexed { i, old -> if (i == idx) changed else old }
                                        boxDirty = true
                                    },
                                )
                            }
                            Spacer(Modifier.height(8.dp))
                            PillButton(
                                "保存潜影盒配置",
                                onClick = { doSaveBoxes() },
                                modifier = Modifier.fillMaxWidth(),
                                bg = VmColors.Accent,
                                fg = VmColors.White,
                                enabled = !boxSaving,
                                fontSize = 14,
                            )
                        }

                        Spacer(Modifier.height(16.dp))
                        SectionTitle("补货模板")
                        when (val ts = templateState) {
                            is UiState.Loading -> LoadingView()
                            is UiState.Error -> ErrorView(ts.message, onRetry = { reload += 1 })
                            is UiState.Success -> {
                                if (ts.data.isEmpty()) {
                                    VmCard(padding = 12.dp, corner = 14.dp) {
                                        EmptyView("暂无补货模板", hint = "可在网页端把常用潜影盒坐标保存为模板")
                                    }
                                } else {
                                    ts.data.forEach { tpl ->
                                        VmCard(padding = 12.dp, corner = 16.dp, modifier = Modifier.padding(bottom = 8.dp)) {
                                            Row(verticalAlignment = Alignment.CenterVertically) {
                                                Column(Modifier.weight(1f)) {
                                                    Text(
                                                        tpl.name.ifBlank { "未命名模板" },
                                                        fontSize = 14.sp,
                                                        fontWeight = FontWeight.SemiBold,
                                                        color = VmColors.Ink,
                                                        maxLines = 1,
                                                        overflow = TextOverflow.Ellipsis,
                                                    )
                                                    Text(
                                                        "${tpl.materialCount} 种材料" + if (tpl.createdAt.isNotBlank()) " · ${formatTime(tpl.createdAt)}" else "",
                                                        fontSize = 11.sp, color = VmColors.Muted,
                                                    )
                                                }
                                                SoftPillButton(
                                                    "应用到本任务",
                                                    onClick = { pendingTemplate = tpl },
                                                    fontSize = 12,
                                                )
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }

                /* ════════════════════ 2 · 食物 ════════════════════ */
                2 -> {
                    VmNoticeBanner(
                        text = "食物配置为全局共享，改一处所有任务生效",
                        tone = NoticeTone.Warning,
                    )
                    Spacer(Modifier.height(8.dp))
                    when (val st = foodState) {
                        is UiState.Loading -> LoadingView()
                        is UiState.Error -> ErrorView(st.message, onRetry = { reload += 1 })
                        is UiState.Success -> {
                            SectionTitle("食物配置（全局）")
                            VmCard(padding = 14.dp, corner = 16.dp) {
                                SupplyTextField(
                                    "食物类型 item_id", foodDraft.itemId,
                                    { foodDraft = foodDraft.copy(itemId = it); foodDirty = true },
                                    Modifier.fillMaxWidth(), "minecraft:cooked_porkchop",
                                )
                                Spacer(Modifier.height(6.dp))
                                SupplyTextField(
                                    "前往食物仓库指令 go_command", foodDraft.goCommand,
                                    { foodDraft = foodDraft.copy(goCommand = it); foodDirty = true },
                                    Modifier.fillMaxWidth(), "/res tp lixiangxiang.qwp",
                                )
                                Spacer(Modifier.height(6.dp))
                                SupplyTextField(
                                    "指令后等待（毫秒）wait_after_go_ms", foodDraft.waitAfterGoMs,
                                    { foodDraft = foodDraft.copy(waitAfterGoMs = it); foodDirty = true },
                                    Modifier.fillMaxWidth(), "5000", numeric = true,
                                )
                                Spacer(Modifier.height(6.dp))
                                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                    SupplyTextField(
                                        "饱食度阈值 eat_threshold_food", foodDraft.eatThresholdFood,
                                        { foodDraft = foodDraft.copy(eatThresholdFood = it); foodDirty = true },
                                        Modifier.weight(1f), "15", numeric = true,
                                    )
                                    SupplyTextField(
                                        "血量阈值 eat_threshold_health", foodDraft.eatThresholdHealth,
                                        { foodDraft = foodDraft.copy(eatThresholdHealth = it); foodDirty = true },
                                        Modifier.weight(1f), "15", numeric = true,
                                    )
                                }
                                Spacer(Modifier.height(4.dp))
                                VmSwitchRow(
                                    title = "自动进食 auto_eat_enabled",
                                    subtitle = "饱食度/血量低于阈值时自动吃背包里的食物",
                                    checked = foodDraft.autoEatEnabled,
                                    onCheckedChange = { foodDraft = foodDraft.copy(autoEatEnabled = it); foodDirty = true },
                                )
                                VmSwitchRow(
                                    title = "自动补食物 auto_food_restock_enabled",
                                    subtitle = "食物不足时自动前往食物仓库补货",
                                    checked = foodDraft.autoFoodRestockEnabled,
                                    onCheckedChange = { foodDraft = foodDraft.copy(autoFoodRestockEnabled = it); foodDirty = true },
                                )
                            }
                            Spacer(Modifier.height(10.dp))
                            PillButton(
                                "保存食物配置",
                                onClick = { doSaveFoodConfig() },
                                modifier = Modifier.fillMaxWidth(),
                                bg = VmColors.Accent,
                                fg = VmColors.White,
                                enabled = !foodSaving,
                                fontSize = 14,
                            )
                        }
                    }

                    Spacer(Modifier.height(16.dp))
                    SectionTitle("食物潜影盒坐标（全局共享）")
                    when (val st = foodBoxState) {
                        is UiState.Loading -> LoadingView()
                        is UiState.Error -> ErrorView(st.message, onRetry = { reload += 1 })
                        is UiState.Success -> {
                            VmCard(padding = 12.dp, corner = 16.dp) {
                                if (foodBoxDrafts.isEmpty()) {
                                    Text("未配置食物潜影盒坐标", fontSize = 12.sp, color = VmColors.Muted)
                                } else {
                                    foodBoxDrafts.forEachIndexed { i, c ->
                                        CoordEditRow(
                                            index = i,
                                            coord = c,
                                            onChange = { nc ->
                                                foodBoxDrafts = foodBoxDrafts.mapIndexed { j, old -> if (j == i) nc else old }
                                                foodBoxDirty = true
                                            },
                                            onRemove = {
                                                foodBoxDrafts = foodBoxDrafts.filterIndexed { j, _ -> j != i }
                                                foodBoxDirty = true
                                            },
                                        )
                                    }
                                }
                                AddActionRow("＋ 添加食物潜影盒坐标") {
                                    foodBoxDrafts = foodBoxDrafts + CoordDraft()
                                    foodBoxDirty = true
                                }
                            }
                            Spacer(Modifier.height(8.dp))
                            PillButton(
                                "保存食物潜影盒坐标",
                                onClick = { doSaveFoodBoxes() },
                                modifier = Modifier.fillMaxWidth(),
                                bg = VmColors.Accent,
                                fg = VmColors.White,
                                enabled = !foodBoxSaving,
                                fontSize = 14,
                            )
                        }
                    }
                }

                /* ════════════════════ 3 · 睡眠 ════════════════════ */
                3 -> {
                    when (val st = sleepState) {
                        is UiState.Loading -> LoadingView()
                        is UiState.Error -> ErrorView(st.message, onRetry = { reload += 1 })
                        is UiState.Success -> {
                            SectionTitle("默认床（任务级睡觉点）")
                            VmCard(padding = 14.dp, corner = 16.dp) {
                                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                    SupplyTextField(
                                        "X", sleepDraft.x,
                                        { sleepDraft = sleepDraft.copy(x = it); sleepDirty = true },
                                        Modifier.weight(1f),
                                    )
                                    SupplyTextField(
                                        "Y", sleepDraft.y,
                                        { sleepDraft = sleepDraft.copy(y = it); sleepDirty = true },
                                        Modifier.weight(1f),
                                    )
                                    SupplyTextField(
                                        "Z", sleepDraft.z,
                                        { sleepDraft = sleepDraft.copy(z = it); sleepDirty = true },
                                        Modifier.weight(1f),
                                    )
                                }
                                Spacer(Modifier.height(4.dp))
                                Text(
                                    "填床的方块坐标（世界坐标）；全 0 = 清空（不自动睡觉）。",
                                    fontSize = 11.sp, color = VmColors.Muted,
                                )
                            }
                            Spacer(Modifier.height(10.dp))
                            PillButton(
                                "保存默认床",
                                onClick = { doSaveSleepPoint() },
                                modifier = Modifier.fillMaxWidth(),
                                bg = VmColors.Accent,
                                fg = VmColors.White,
                                enabled = !sleepSaving,
                                fontSize = 14,
                            )
                        }
                    }

                    Spacer(Modifier.height(16.dp))
                    SectionTitle("各 Bot 独立床（可选，覆盖默认床）")
                    when (val ss = summaryState) {
                        is UiState.Loading -> LoadingView()
                        is UiState.Error -> ErrorView(ss.message, onRetry = { reload += 1 })
                        is UiState.Success -> {
                            if (botSleepLoading) {
                                Text("正在读取各 Bot 的睡眠状态…", fontSize = 12.sp, color = VmColors.Muted)
                            }
                            if (ss.data.bots.isEmpty()) {
                                VmCard(padding = 12.dp, corner = 14.dp) {
                                    EmptyView("暂无任务 Bot", hint = "任务启动后显示可绑定独立床的 Bot")
                                }
                            } else {
                                botSleepRows.forEach { row ->
                                    BotSleepCard(
                                        row = row,
                                        busy = botSleepBusyId == row.botId,
                                        onChange = { changed ->
                                            botSleepDirtyIds = botSleepDirtyIds + row.botId
                                            botSleepRows = botSleepRows.map { if (it.botId == row.botId) changed else it }
                                        },
                                        onSave = { doSaveBotSleep(row) },
                                        onClear = { doClearBotSleep(row) },
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }

        VmFloatingToast(
            text = toastMsg,
            tone = toastTone,
            onDismiss = { toastMsg = null },
            modifier = Modifier.align(Alignment.TopCenter).padding(top = 54.dp),
        )
    }

    /* ───────────────────────── 模板应用二次确认 ───────────────────────── */
    pendingTemplate?.let { tpl ->
        AlertDialog(
            onDismissRequest = { if (!templateApplying) pendingTemplate = null },
            title = { Text("应用到本任务？") },
            text = {
                Text(
                    "将把模板「${tpl.name}」的 ${tpl.materialCount} 种材料潜影盒坐标应用到本任务；" +
                        "只导入本任务存在的材料，并覆盖当前潜影盒配置。"
                )
            },
            confirmButton = {
                TextButton(
                    enabled = !templateApplying,
                    onClick = {
                        if (!templateApplying) {
                            templateApplying = true
                            scope.launch {
                                val r = withContext(Dispatchers.IO) {
                                    MapArtSupplyApi.applySupplyTemplate(session.baseUrl, session.token, tpl.id, taskId)
                                }
                                templateApplying = false
                                when (r) {
                                    is ApiResult.Ok -> {
                                        pendingTemplate = null
                                        boxDirty = false
                                        showToast("已应用模板：${r.data.saved} 个坐标")
                                        reload += 1
                                    }
                                    is ApiResult.Err -> {
                                        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                                        else showToast("应用模板失败：${r.message}", NoticeTone.Danger)
                                    }
                                }
                            }
                        }
                    },
                ) { Text(if (templateApplying) "应用中…" else "确认应用", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold) }
            },
            dismissButton = {
                TextButton(enabled = !templateApplying, onClick = { pendingTemplate = null }) { Text("取消") }
            },
        )
    }
}

/* ───────────────────────── 潜影盒材料折叠卡 ───────────────────────── */

@Composable
private fun SupplyBoxItemEditor(
    item: SupplyBoxDraft,
    expanded: Boolean,
    onToggle: () -> Unit,
    onChange: (SupplyBoxDraft) -> Unit,
) {
    VmExpandableCard(
        title = item.displayName.ifBlank { itemNameZhFallback(item.itemId) },
        subtitle = "${item.itemId} · ${item.boxes.size} 个坐标",
        expanded = expanded,
        onToggle = onToggle,
        badge = if (item.boxes.isEmpty()) "未配置" else "${item.boxes.size} 个",
        modifier = Modifier.padding(bottom = 8.dp),
    ) {
        if (item.boxes.isEmpty()) {
            Text("未配置（回退旧补货方式）", fontSize = 11.sp, color = VmColors.Muted)
        }
        item.boxes.forEachIndexed { i, c ->
            CoordEditRow(
                index = i,
                coord = c,
                onChange = { nc ->
                    onChange(item.copy(boxes = item.boxes.mapIndexed { j, old -> if (j == i) nc else old }))
                },
                onRemove = { onChange(item.copy(boxes = item.boxes.filterIndexed { j, _ -> j != i })) },
            )
        }
        Spacer(Modifier.height(2.dp))
        AddActionRow("＋ 添加潜影盒坐标") { onChange(item.copy(boxes = item.boxes + CoordDraft())) }
    }
}

/* ───────────────────────── 每 Bot 独立床卡 ───────────────────────── */

@Composable
private fun BotSleepCard(
    row: BotSleepRow,
    busy: Boolean,
    onChange: (BotSleepRow) -> Unit,
    onSave: () -> Unit,
    onClear: () -> Unit,
) {
    VmCard(padding = 12.dp, corner = 16.dp, modifier = Modifier.padding(bottom = 8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                row.botName.ifBlank { shortId(row.botId) },
                fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold,
                color = VmColors.Ink,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            if (row.sleepPoint != null) {
                StatusChip("已设独立床", VmColors.Success, VmColors.SuccessBg)
            } else {
                StatusChip("未设独立床", VmColors.Muted, VmColors.Elev)
            }
        }
        Text(
            when {
                row.error != null -> "读取失败：${row.error}"
                row.sleepPoint != null -> "当前床：${row.sleepPoint.x}, ${row.sleepPoint.y}, ${row.sleepPoint.z}"
                else -> "未设置独立床（回退默认床）"
            },
            fontSize = 11.sp,
            color = if (row.error != null) VmColors.Danger else VmColors.Muted,
            modifier = Modifier.padding(top = 2.dp),
        )
        Spacer(Modifier.height(4.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            SupplyTextField(
                "X", row.x,
                { onChange(row.copy(x = it)) },
                Modifier.weight(1f),
            )
            SupplyTextField(
                "Y", row.y,
                { onChange(row.copy(y = it)) },
                Modifier.weight(1f),
            )
            SupplyTextField(
                "Z", row.z,
                { onChange(row.copy(z = it)) },
                Modifier.weight(1f),
            )
        }
        Spacer(Modifier.height(4.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            PillButton(
                if (busy) "保存中…" else "保存",
                onClick = onSave,
                modifier = Modifier.weight(1f),
                bg = VmColors.Accent,
                fg = VmColors.White,
                enabled = !busy,
                fontSize = 13,
            )
            if (row.sleepPoint != null) {
                SoftPillButton(
                    "清除",
                    onClick = onClear,
                    modifier = Modifier.weight(0.6f),
                    fg = VmColors.Danger,
                    bg = VmColors.DangerBg,
                    enabled = !busy,
                    fontSize = 13,
                )
            }
        }
    }
}
