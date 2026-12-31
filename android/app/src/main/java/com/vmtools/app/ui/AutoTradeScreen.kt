package com.vmtools.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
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
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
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
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.AutoTradeApi
import com.vmtools.app.data.AutoTradeBotStatus
import com.vmtools.app.data.AutoTradeConfigPayload
import com.vmtools.app.data.AutoTradePlugin
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import com.vmtools.app.data.Session
import com.vmtools.app.data.autoTradeDefaultConfig
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

/** 自动交易页一次加载到的全部只读数据。 */
private data class AutoTradePageData(
    val plugin: AutoTradePlugin?,
    val config: AutoTradeConfigPayload,
    val status: Map<String, AutoTradeBotStatus>,
    val names: Map<String, String>,
)

/**
 * v0.5.0 · 自动交易整页（villager_trade 插件）。
 *
 * 按「功能作用」重排（不照搬网页 12 列宽表）：
 * 顶部常驻默认全局关闭警告 → 全局启用卡（状态 + 开关）→ 按 Bot 开关行 →
 * 每 Bot 运行状态卡（running / 累计买入 / 累计丢出 / 最近一次结果）→
 * 配置（targets 动态行 + 扫描·上矿车 / 交易行为 / 超时·调试 三段折叠）→ 保存·恢复默认。
 *
 * 刷新：ContentRevisionEffect（auto_trade part 版本变化）→ reload += 1（1.5s 轻量版本检查）。
 */
@Composable
fun AutoTradeScreen(
    session: Session,
    onBack: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var pageState by remember { mutableStateOf<UiState<AutoTradePageData>>(UiState.Loading) }
    var reload by remember { mutableStateOf(0) }

    var form by remember { mutableStateOf(AutoTradeForm()) }
    var formDirty by remember { mutableStateOf(false) }
    var saving by remember { mutableStateOf(false) }
    var globalBusy by remember { mutableStateOf(false) }
    var botBusy by remember { mutableStateOf<Set<String>>(emptySet()) }
    var toastText by remember { mutableStateOf<String?>(null) }
    var toastTone by remember { mutableStateOf(NoticeTone.Success) }
    var scanExpanded by remember { mutableStateOf(false) }
    var tradeExpanded by remember { mutableStateOf(false) }
    var timeoutExpanded by remember { mutableStateOf(false) }

    val scope = rememberCoroutineScope()

    fun showToast(text: String, tone: NoticeTone = NoticeTone.Success) {
        toastText = text
        toastTone = tone
    }

    fun updateForm(next: AutoTradeForm) {
        form = next
        formDirty = true
    }

    fun handleGlobalToggle(next: Boolean) {
        if (globalBusy) return
        globalBusy = true
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                AutoTradeApi.setGlobalEnabled(session.baseUrl, session.token, next)
            }
            globalBusy = false
            when (r) {
                is ApiResult.Ok -> {
                    showToast(if (next) "已全局启用 villager_trade" else "已全局关闭 villager_trade")
                    reload += 1
                }
                is ApiResult.Err -> {
                    if (r.code == 401) {
                        onUnauthorized("登录已过期，请重新登录")
                    } else {
                        showToast("切换全局开关失败：${r.message}", NoticeTone.Danger)
                        reload += 1 // 失败后重新 load，把开关状态回滚为服务端真实值
                    }
                }
            }
        }
    }

    fun handleBotToggle(botId: String, next: Boolean) {
        if (botId in botBusy) return
        botBusy = botBusy + botId
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                AutoTradeApi.setBotEnabled(session.baseUrl, session.token, botId, next)
            }
            botBusy = botBusy - botId
            when (r) {
                is ApiResult.Ok -> {
                    showToast("已${if (next) "启用" else "关闭"} bot $botId 的自动交易")
                    reload += 1
                }
                is ApiResult.Err -> {
                    if (r.code == 401) {
                        onUnauthorized("登录已过期，请重新登录")
                    } else {
                        showToast("切换 bot 开关失败：${r.message}", NoticeTone.Danger)
                        reload += 1 // 失败后重新 load，把开关状态回滚为服务端真实值
                    }
                }
            }
        }
    }

    fun handleSave() {
        if (saving) return
        val invalid = validateAutoTradeForm(form)
        if (invalid != null) {
            showToast(invalid, NoticeTone.Warning)
            return
        }
        val payload = buildAutoTradeConfigJson(form)
        saving = true
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                AutoTradeApi.saveConfig(session.baseUrl, session.token, payload)
            }
            saving = false
            when (r) {
                is ApiResult.Ok -> {
                    formDirty = false
                    showToast("配置已保存并立即生效")
                    reload += 1 // 保存后重读：以服务端返回的 config 为准
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else showToast("保存配置失败：${r.message}", NoticeTone.Danger)
                }
            }
        }
    }

    LaunchedEffect(reload) {
        if (pageState !is UiState.Success) pageState = UiState.Loading
        val r = withContext(Dispatchers.IO) { fetchAutoTradePage(session) }
        when (r) {
            is ApiResult.Ok -> {
                pageState = UiState.Success(r.data)
                // 用户正在改表单时，不用后台轮询回来的旧配置覆盖它
                if (!formDirty) form = autoTradeFormFromPayload(r.data.config)
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (pageState !is UiState.Success) pageState = UiState.Error(r.message)
                else showToast("刷新失败：${r.message}", NoticeTone.Warning)
            }
        }
    }

    // v0.5.0：接 /api/app/revision 的 auto_trade part，版本变才 reload（退后台自动停）。
    // 表单保护已在 load 回填处（if (!formDirty) form = ...）；这里不能再用 formDirty 冻结整个页面，
    // 否则未保存草稿期间运行状态/开关等只读数据全部停止刷新。
    ContentRevisionEffect(session, part = "auto_trade", onUnauthorized = onUnauthorized) { reload += 1 }

    Box(Modifier.fillMaxSize().background(VmColors.Bg).navigationBarsPadding().imePadding()) {
        Column(
            Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp)
                .padding(top = 8.dp, bottom = 24.dp),
        ) {
            PageHeader(
                title = "自动交易",
                subtitle = "村民自动交易 · 坐矿车经过村民时自动买青金石",
                onBack = onBack,
                trailing = {
                    RoundIconButton(
                        iconRes = R.drawable.ic_refresh,
                        contentDescription = "刷新",
                        onClick = { reload += 1 },
                        size = 34.dp,
                    )
                },
            )

            Spacer(Modifier.height(4.dp))
            VmNoticeBanner(
                text = "此插件默认全局关闭（default_enabled=False，部署安全）。请确认配置后再为单个 bot 或全局启用。",
                tone = NoticeTone.Warning,
            )
            Spacer(Modifier.height(8.dp))

            when (val s = pageState) {
                is UiState.Loading -> LoadingView()
                is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
                is UiState.Success -> {
                    val data = s.data
                    val plugin = data.plugin
                    if (plugin == null) {
                        VmCard(padding = 6.dp, corner = 16.dp) {
                            EmptyView(
                                text = "后端未加载 villager_trade 插件",
                                hint = "请确认插件管理器已启动后重试",
                            )
                        }
                    } else {
                        val allBotIds = LinkedHashSet<String>()
                        allBotIds.addAll(data.status.keys)
                        plugin.bots.forEach { allBotIds.add(it.botId) }
                        val sortedBotIds = allBotIds.filter { it.isNotBlank() }
                            .sortedBy { (data.names[it] ?: it).lowercase() }
                        val runningCount = sortedBotIds.count { data.status[it]?.running == true }

                        // ① 全局启用卡：当前状态 chip + 开关（busy 防连点）
                        VmCard(padding = 12.dp, corner = 18.dp) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Column(Modifier.weight(1f).padding(end = 8.dp)) {
                                    Text(
                                        "全局启用",
                                        fontSize = 15.sp,
                                        fontWeight = FontWeight.SemiBold,
                                        color = VmColors.Ink,
                                    )
                                    Text(
                                        "所有全功能 Bot（Mineflayer / Rust）的默认开关；未单独设置的 bot 跟随全局。",
                                        fontSize = 11.sp,
                                        color = VmColors.Muted,
                                    )
                                }
                                StatusChip(
                                    text = if (plugin.enabled) "已启用" else "已关闭",
                                    fg = if (plugin.enabled) VmColors.Success else VmColors.Muted,
                                    bg = if (plugin.enabled) VmColors.SuccessBg else VmColors.Elev,
                                )
                                Spacer(Modifier.width(8.dp))
                                Switch(
                                    checked = plugin.enabled,
                                    onCheckedChange = { next -> handleGlobalToggle(next) },
                                    enabled = !globalBusy,
                                    colors = vmSwitchColors(),
                                )
                            }
                            Spacer(Modifier.height(4.dp))
                            Text(
                                "已运行 $runningCount / ${sortedBotIds.size} 个 bot · 版本变化自动刷新",
                                fontSize = 11.sp,
                                color = VmColors.Muted,
                            )
                        }

                        // ② 按 Bot 开关：每 bot 一行（名字 + bot_id 小字 + 已启用 chip + 开关）
                        SectionTitle("按 Bot 开关")
                        if (plugin.bots.isEmpty()) {
                            VmCard(padding = 6.dp, corner = 16.dp) {
                                EmptyView(text = "暂无可用 Bot", hint = "需先在 MF 或 Rust 管理页创建实例")
                            }
                        } else {
                            plugin.bots.forEach { bot ->
                                val botName = data.names[bot.botId]?.takeIf { it.isNotBlank() } ?: bot.botId
                                VmCard(modifier = Modifier.padding(bottom = 8.dp), padding = 12.dp, corner = 16.dp) {
                                    Row(verticalAlignment = Alignment.CenterVertically) {
                                        Column(Modifier.weight(1f).padding(end = 8.dp)) {
                                            Text(
                                                botName,
                                                fontSize = 14.sp,
                                                fontWeight = FontWeight.SemiBold,
                                                color = VmColors.Ink,
                                                maxLines = 1,
                                                overflow = TextOverflow.Ellipsis,
                                            )
                                            Text(
                                                bot.botId,
                                                fontSize = 11.sp,
                                                color = VmColors.Muted,
                                                maxLines = 1,
                                                overflow = TextOverflow.Ellipsis,
                                            )
                                        }
                                        StatusChip(
                                            text = if (bot.botEnabled) "已启用" else "已禁用",
                                            fg = if (bot.botEnabled) VmColors.Success else VmColors.Muted,
                                            bg = if (bot.botEnabled) VmColors.SuccessBg else VmColors.Elev,
                                        )
                                        Spacer(Modifier.width(8.dp))
                                        Switch(
                                            checked = bot.botEnabled,
                                            onCheckedChange = { next -> handleBotToggle(bot.botId, next) },
                                            enabled = bot.botId !in botBusy,
                                            colors = vmSwitchColors(),
                                        )
                                    }
                                }
                            }
                        }

                        // ③ 运行状态：每 bot 一张卡（running / 累计 / 最近一次结果）
                        SectionTitle("运行状态")
                        if (sortedBotIds.isEmpty()) {
                            VmCard(padding = 6.dp, corner = 16.dp) {
                                EmptyView(text = "暂无运行状态", hint = "启用插件并连接 bot 后自动刷新")
                            }
                        } else {
                            sortedBotIds.forEach { id ->
                                AutoTradeStatusCard(
                                    name = data.names[id]?.takeIf { it.isNotBlank() } ?: id,
                                    botId = id,
                                    status = data.status[id],
                                )
                            }
                        }

                        // ④ 配置：targets 动态行 + 3 个折叠段 + 保存 / 恢复默认
                        SectionTitle("配置")
                        Text(
                            "保存后立即生效（PUT /api/plugins/villager_trade/config）。",
                            fontSize = 11.sp,
                            color = VmColors.Muted,
                            modifier = Modifier.padding(bottom = 6.dp),
                        )

                        VmCard(padding = 12.dp, corner = 16.dp) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(
                                    "购买目标 targets",
                                    fontSize = 14.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    color = VmColors.Ink,
                                )
                                Spacer(Modifier.weight(1f))
                                SmallTag("${form.targets.size} 项")
                            }
                            form.targets.forEachIndexed { index, target ->
                                Column(Modifier.fillMaxWidth().padding(top = 8.dp)) {
                                    Row(verticalAlignment = Alignment.CenterVertically) {
                                        OutlinedTextField(
                                            value = target.item,
                                            onValueChange = { v ->
                                                form = form.copy(
                                                    targets = form.targets.mapIndexed { i, row ->
                                                        if (i == index) row.copy(item = v) else row
                                                    }
                                                )
                                                formDirty = true
                                            },
                                            placeholder = {
                                                Text("物品 id，如 minecraft:lapis_lazuli", fontSize = 12.sp, color = VmColors.Muted)
                                            },
                                            singleLine = true,
                                            textStyle = TextStyle(fontSize = 13.sp),
                                            modifier = Modifier.weight(1f),
                                            shape = RoundedCornerShape(12.dp),
                                            colors = vmTextFieldColors(),
                                        )
                                        Spacer(Modifier.width(6.dp))
                                        OutlinedTextField(
                                            value = target.maxPrice,
                                            onValueChange = { v ->
                                                form = form.copy(
                                                    targets = form.targets.mapIndexed { i, row ->
                                                        if (i == index) row.copy(maxPrice = v) else row
                                                    }
                                                )
                                                formDirty = true
                                            },
                                            placeholder = { Text("最高价", fontSize = 12.sp, color = VmColors.Muted) },
                                            singleLine = true,
                                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                                            textStyle = TextStyle(fontSize = 13.sp),
                                            modifier = Modifier.width(92.dp),
                                            shape = RoundedCornerShape(12.dp),
                                            colors = vmTextFieldColors(),
                                        )
                                    }
                                    Row(verticalAlignment = Alignment.CenterVertically) {
                                        Text(
                                            "目标 ${index + 1} · max_price 空=不限价",
                                            fontSize = 11.sp,
                                            color = VmColors.Muted,
                                            modifier = Modifier.weight(1f),
                                        )
                                        SoftPillButton(
                                            text = "删除",
                                            onClick = {
                                                form = form.copy(
                                                    targets = form.targets.filterIndexed { i, _ -> i != index }
                                                )
                                                formDirty = true
                                            },
                                            fg = VmColors.Danger,
                                            bg = VmColors.DangerBg,
                                            enabled = form.targets.size > 1,
                                            fontSize = 12,
                                        )
                                    }
                                }
                            }
                            Spacer(Modifier.height(6.dp))
                            OutlinedPillButton(
                                text = "＋ 添加目标",
                                onClick = {
                                    form = form.copy(targets = form.targets + AutoTradeTargetRow())
                                    formDirty = true
                                },
                                fontSize = 13,
                            )
                            Spacer(Modifier.height(4.dp))
                            Text(
                                "item 可带 minecraft: 前缀；max_price 为空表示不限价。",
                                fontSize = 11.sp,
                                color = VmColors.Muted,
                            )
                        }

                        Spacer(Modifier.height(8.dp))
                        VmExpandableCard(
                            title = "扫描 / 上矿车",
                            subtitle = "scan_radius · scan_interval_ms · auto_mount · mount_radius",
                            expanded = scanExpanded,
                            onToggle = { scanExpanded = !scanExpanded },
                            badge = "4 项",
                        ) {
                            AutoTradeNumberField(
                                label = "scan_radius（扫描半径）",
                                value = form.scanRadius,
                                hint = "0.5–8，默认 3.0",
                                onValueChange = { updateForm(form.copy(scanRadius = it)) },
                            )
                            AutoTradeNumberField(
                                label = "scan_interval_ms（轮询间隔，毫秒）",
                                value = form.scanIntervalMs,
                                hint = "10–5000，默认 20；矿车窗口很短，≤20 才稳",
                                onValueChange = { updateForm(form.copy(scanIntervalMs = it)) },
                                keyboardType = KeyboardType.Number,
                            )
                            VmSwitchRow(
                                title = "auto_mount（不在矿车时自动上最近矿车）",
                                checked = form.autoMount,
                                onCheckedChange = { updateForm(form.copy(autoMount = it)) },
                                subtitle = "默认开",
                            )
                            Spacer(Modifier.height(4.dp))
                            AutoTradeNumberField(
                                label = "mount_radius（找矿车半径）",
                                value = form.mountRadius,
                                hint = "0.5–8，默认 3.0",
                                onValueChange = { updateForm(form.copy(mountRadius = it)) },
                            )
                        }

                        Spacer(Modifier.height(6.dp))
                        VmExpandableCard(
                            title = "交易行为",
                            subtitle = "cooldown_ms · count_cap · max_price · daily_once · auto_drop",
                            expanded = tradeExpanded,
                            onToggle = { tradeExpanded = !tradeExpanded },
                            badge = "5 项",
                        ) {
                            AutoTradeNumberField(
                                label = "cooldown_ms（一次 burst 后的冷却，毫秒）",
                                value = form.cooldownMs,
                                hint = "0–60000，默认 200",
                                onValueChange = { updateForm(form.copy(cooldownMs = it)) },
                                keyboardType = KeyboardType.Number,
                            )
                            AutoTradeNumberField(
                                label = "count_cap（单次 burst 最多买几笔，空=不限）",
                                value = form.countCap,
                                hint = "默认不限",
                                onValueChange = { updateForm(form.copy(countCap = it)) },
                                keyboardType = KeyboardType.Number,
                            )
                            AutoTradeNumberField(
                                label = "max_price（全局单件价格上限，空=不限）",
                                value = form.maxPrice,
                                hint = "targets 的 max_price 优先；默认不限",
                                onValueChange = { updateForm(form.copy(maxPrice = it)) },
                            )
                            VmSwitchRow(
                                title = "daily_once（同一村民每天只交易一次）",
                                checked = form.dailyOnce,
                                onCheckedChange = { updateForm(form.copy(dailyOnce = it)) },
                                subtitle = "默认关",
                            )
                            VmSwitchRow(
                                title = "auto_drop（每次交易后就地丢出目标输出物，默认青金石）",
                                checked = form.autoDrop,
                                onCheckedChange = { updateForm(form.copy(autoDrop = it)) },
                                subtitle = "默认关；开启后每次村民交易后会就地丢出背包里该物品的全部持有量",
                            )
                        }

                        Spacer(Modifier.height(6.dp))
                        VmExpandableCard(
                            title = "超时 / 调试",
                            subtitle = "open_timeout_ms · burst_timeout_ms · verbose",
                            expanded = timeoutExpanded,
                            onToggle = { timeoutExpanded = !timeoutExpanded },
                            badge = "3 项",
                        ) {
                            AutoTradeNumberField(
                                label = "open_timeout_ms（开窗超时，毫秒）",
                                value = form.openTimeoutMs,
                                hint = "100–60000，默认 2500",
                                onValueChange = { updateForm(form.copy(openTimeoutMs = it)) },
                                keyboardType = KeyboardType.Number,
                            )
                            AutoTradeNumberField(
                                label = "burst_timeout_ms（交易阶段超时，毫秒）",
                                value = form.burstTimeoutMs,
                                hint = "100–60000，默认 1000（建议 800–1200）",
                                onValueChange = { updateForm(form.copy(burstTimeoutMs = it)) },
                                keyboardType = KeyboardType.Number,
                            )
                            VmSwitchRow(
                                title = "verbose（打更详细的调试日志）",
                                checked = form.verbose,
                                onCheckedChange = { updateForm(form.copy(verbose = it)) },
                                subtitle = "默认关",
                            )
                        }

                        Spacer(Modifier.height(14.dp))
                        Row(
                            Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            OutlinedPillButton(
                                text = "恢复默认",
                                onClick = {
                                    if (!saving) {
                                        form = autoTradeFormFromDefaults(data.config)
                                        formDirty = true
                                        showToast("已恢复默认配置，点击「保存配置」后生效", NoticeTone.Info)
                                    }
                                },
                                modifier = Modifier.weight(1f),
                                enabled = !saving,
                                fontSize = 14,
                            )
                            PillButton(
                                text = if (saving) "保存中…" else "保存配置",
                                onClick = { handleSave() },
                                modifier = Modifier.weight(1f),
                                enabled = !saving,
                                fontSize = 14,
                            )
                        }
                        Text(
                            "恢复默认只会回填表单，需点击「保存配置」才会生效。",
                            fontSize = 11.sp,
                            color = VmColors.Muted,
                            modifier = Modifier.padding(top = 4.dp),
                        )
                    }
                }
            }
        }

        VmFloatingToast(
            text = toastText,
            tone = toastTone,
            onDismiss = { toastText = null },
            modifier = Modifier.align(Alignment.TopCenter).padding(top = 54.dp),
        )
    }
}

/** 每 Bot 的运行状态卡：running 状态 + 累计买入 / 累计丢出 + 最近一次结果。 */
@Composable
private fun AutoTradeStatusCard(name: String, botId: String, status: AutoTradeBotStatus?) {
    val running = status?.running == true
    VmCard(modifier = Modifier.padding(bottom = 8.dp), padding = 12.dp, corner = 16.dp) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f).padding(end = 8.dp)) {
                Text(
                    name,
                    fontSize = 14.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = VmColors.Ink,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    botId,
                    fontSize = 11.sp,
                    color = VmColors.Muted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            StatusChip(
                text = if (running) "运行中" else "未运行",
                fg = if (running) VmColors.Success else VmColors.Muted,
                bg = if (running) VmColors.SuccessBg else VmColors.Elev,
            )
        }
        Spacer(Modifier.height(8.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            AutoTradeStatTile("累计买入", status?.totalBought ?: 0L, Modifier.weight(1f))
            AutoTradeStatTile("累计丢出", status?.totalDropped ?: 0L, Modifier.weight(1f))
        }
        Spacer(Modifier.height(8.dp))
        val last = status?.lastResult
        if (last == null) {
            Text("最近一次结果：暂无记录", fontSize = 12.sp, color = VmColors.Muted)
        } else {
            Row(verticalAlignment = Alignment.CenterVertically) {
                StatusChip(
                    text = if (last.ok) "成功" else "失败",
                    fg = if (last.ok) VmColors.Success else VmColors.Danger,
                    bg = if (last.ok) VmColors.SuccessBg else VmColors.DangerBg,
                )
                Spacer(Modifier.width(6.dp))
                Text("最近一次结果", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Sec)
                Spacer(Modifier.weight(1f))
                if (!last.ts.isNullOrBlank()) {
                    Text(formatTime(last.ts), fontSize = 11.sp, color = VmColors.Muted)
                }
            }
            Spacer(Modifier.height(2.dp))
            Text(
                "reason=${last.reason.ifBlank { "—" }} · bought=${last.bought} · dropped=${last.dropped}",
                fontSize = 12.sp,
                color = VmColors.Sec,
            )
            if (!last.dropError.isNullOrBlank()) {
                Text("drop_error=${last.dropError}", fontSize = 12.sp, color = VmColors.Danger)
            }
        }
    }
}

/** 运行状态卡里的数字格：用 formatCompactCount 做紧凑展示。 */
@Composable
private fun AutoTradeStatTile(label: String, value: Long, modifier: Modifier = Modifier) {
    Column(
        modifier
            .clip(RoundedCornerShape(12.dp))
            .background(VmColors.Elev)
            .padding(horizontal = 10.dp, vertical = 8.dp),
    ) {
        Text(label, fontSize = 11.sp, color = VmColors.Muted)
        Text(formatCompactCount(value), fontSize = 18.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
    }
}

/** 配置里用的数字输入框（统一样式 vmTextFieldColors）。 */
@Composable
private fun AutoTradeNumberField(
    label: String,
    value: String,
    hint: String,
    onValueChange: (String) -> Unit,
    keyboardType: KeyboardType = KeyboardType.Decimal,
) {
    Column(Modifier.fillMaxWidth().padding(bottom = 8.dp)) {
        OutlinedTextField(
            value = value,
            onValueChange = onValueChange,
            label = { Text(label, fontSize = 12.sp) },
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = keyboardType),
            textStyle = TextStyle(fontSize = 14.sp),
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(14.dp),
            colors = vmTextFieldColors(),
        )
        if (hint.isNotBlank()) {
            Text(
                hint,
                fontSize = 11.sp,
                color = VmColors.Muted,
                modifier = Modifier.padding(start = 4.dp, top = 2.dp),
            )
        }
    }
}

/* ───────────────────────── 数据加载 ───────────────────────── */

private suspend fun fetchAutoTradePage(session: Session): ApiResult<AutoTradePageData> {
    val pluginsResult = AutoTradeApi.listPlugins(session.baseUrl, session.token)
    if (pluginsResult is ApiResult.Err) return pluginsResult
    val plugins = when (pluginsResult) {
        is ApiResult.Ok -> pluginsResult.data
        is ApiResult.Err -> return pluginsResult
    }
    val plugin = plugins.firstOrNull { it.name == AutoTradeApi.PLUGIN_NAME }
    if (plugin == null) {
        return ApiResult.Ok(
            AutoTradePageData(
                plugin = null,
                config = AutoTradeConfigPayload(),
                status = emptyMap(),
                names = emptyMap(),
            )
        )
    }

    val (configResult, statusResult, botsResult) = coroutineScope {
        val cDef = async { AutoTradeApi.getConfig(session.baseUrl, session.token) }
        val sDef = async { AutoTradeApi.getStatus(session.baseUrl, session.token) }
        val bDef = async { ApiClient.fullBots(session.baseUrl, session.token) }
        Triple(cDef.await(), sDef.await(), bDef.await())
    }
    val configData = when (configResult) {
        is ApiResult.Ok -> configResult.data
        is ApiResult.Err -> return configResult
    }
    val statusData = when (statusResult) {
        is ApiResult.Ok -> statusResult.data
        is ApiResult.Err -> return statusResult
    }
    val botsData = when (botsResult) {
        is ApiResult.Ok -> botsResult.data
        is ApiResult.Err -> return botsResult
    }
    val names = HashMap<String, String>()
    for (b in botsData.items) {
        val key = b.botId.ifBlank { b.instanceId }
        if (key.isNotBlank()) {
            names[key] = b.displayName.ifBlank { b.mcUsername }.ifBlank { key }
        }
    }
    return ApiResult.Ok(
        AutoTradePageData(
            plugin = plugin,
            config = configData,
            status = statusData,
            names = names,
        )
    )
}

/* ───────────────────────── 配置表单 ───────────────────────── */

private data class AutoTradeTargetRow(
    val item: String = "",
    val maxPrice: String = "",
)

/**
 * 自动交易配置表单模型（数字字段用 String 承载输入，提交前统一校验）。
 * 默认值与后端 villager_trade.Plugin.default_config 对齐。
 */
private data class AutoTradeForm(
    val targets: List<AutoTradeTargetRow> = listOf(AutoTradeTargetRow(item = "minecraft:lapis_lazuli")),
    val scanRadius: String = "3.0",
    val scanIntervalMs: String = "20",
    val autoMount: Boolean = true,
    val mountRadius: String = "3.0",
    val cooldownMs: String = "200",
    val countCap: String = "",
    val dailyOnce: Boolean = false,
    val autoDrop: Boolean = false,
    val maxPrice: String = "",
    val openTimeoutMs: String = "2500",
    val burstTimeoutMs: String = "1000",
    val verbose: Boolean = false,
)

/** 内置默认 ← default_config ← config（后者覆盖前者）。 */
private fun mergeAutoTradeConfig(defaultConfig: JSONObject, config: JSONObject): JSONObject {
    val out = autoTradeDefaultConfig()
    for (layer in listOf(defaultConfig, config)) {
        val keys = layer.keys()
        while (keys.hasNext()) {
            val key = keys.next()
            if (layer.has(key)) out.put(key, layer.opt(key))
        }
    }
    return out
}

private fun autoTradeNumberText(o: JSONObject, key: String): String {
    if (!o.has(key) || o.isNull(key)) return ""
    val d = o.optDouble(key, Double.NaN)
    if (d.isNaN() || d.isInfinite()) return ""
    return if (d == Math.floor(d)) d.toLong().toString() else d.toString()
}

private fun autoTradeFormFromJson(o: JSONObject): AutoTradeForm {
    val rows = ArrayList<AutoTradeTargetRow>()
    val arr = o.optJSONArray("targets")
    if (arr != null) {
        for (i in 0 until arr.length()) {
            val t = arr.optJSONObject(i) ?: continue
            val item = t.optString("item", "")
            if (item.isBlank()) continue
            rows.add(AutoTradeTargetRow(item = item, maxPrice = autoTradeNumberText(t, "max_price")))
        }
    }
    if (rows.isEmpty()) rows.add(AutoTradeTargetRow(item = "minecraft:lapis_lazuli"))
    return AutoTradeForm(
        targets = rows,
        scanRadius = autoTradeNumberText(o, "scan_radius"),
        scanIntervalMs = autoTradeNumberText(o, "scan_interval_ms"),
        autoMount = o.optBoolean("auto_mount", true),
        mountRadius = autoTradeNumberText(o, "mount_radius"),
        cooldownMs = autoTradeNumberText(o, "cooldown_ms"),
        countCap = autoTradeNumberText(o, "count_cap"),
        dailyOnce = o.optBoolean("daily_once", false),
        autoDrop = o.optBoolean("auto_drop", false),
        maxPrice = autoTradeNumberText(o, "max_price"),
        openTimeoutMs = autoTradeNumberText(o, "open_timeout_ms"),
        burstTimeoutMs = autoTradeNumberText(o, "burst_timeout_ms"),
        verbose = o.optBoolean("verbose", false),
    )
}

private fun autoTradeFormFromPayload(payload: AutoTradeConfigPayload): AutoTradeForm =
    autoTradeFormFromJson(mergeAutoTradeConfig(payload.defaultConfig, payload.config))

/** 恢复默认：内置默认 ← default_config（只回填表单，不自动保存）。 */
private fun autoTradeFormFromDefaults(payload: AutoTradeConfigPayload): AutoTradeForm =
    autoTradeFormFromJson(mergeAutoTradeConfig(payload.defaultConfig, JSONObject()))

private fun validateAutoTradeForm(f: AutoTradeForm): String? {
    if (f.targets.isEmpty()) return "至少需要一个购买目标（targets）"
    f.targets.forEachIndexed { i, t ->
        if (t.item.isBlank()) return "第 ${i + 1} 个购买目标的物品 id 不能为空"
        if (t.maxPrice.isNotBlank()) {
            val v = t.maxPrice.trim().toDoubleOrNull()
            if (v == null || !v.isFinite() || v < 0) return "第 ${i + 1} 个购买目标的 max_price 需为不小于 0 的有限数字，或留空"
        }
    }
    val scanRadius = f.scanRadius.trim().toDoubleOrNull()
    if (scanRadius == null || !scanRadius.isFinite() || scanRadius < 0.5 || scanRadius > 8.0) return "scan_radius 需为 0.5–8 之间的数字"
    val scanInterval = f.scanIntervalMs.trim().toIntOrNull()
    if (scanInterval == null || scanInterval < 10 || scanInterval > 5000) return "scan_interval_ms 需为 10–5000 之间的整数"
    val mountRadius = f.mountRadius.trim().toDoubleOrNull()
    if (mountRadius == null || !mountRadius.isFinite() || mountRadius < 0.5 || mountRadius > 8.0) return "mount_radius 需为 0.5–8 之间的数字"
    val cooldown = f.cooldownMs.trim().toIntOrNull()
    if (cooldown == null || cooldown < 0 || cooldown > 60000) return "cooldown_ms 需为 0–60000 之间的整数"
    if (f.countCap.isNotBlank()) {
        val n = f.countCap.trim().toIntOrNull()
        if (n == null || n < 1) return "count_cap 需为不小于 1 的整数，或留空"
    }
    if (f.maxPrice.isNotBlank()) {
        val n = f.maxPrice.trim().toDoubleOrNull()
        if (n == null || !n.isFinite() || n < 0) return "max_price 需为不小于 0 的有限数字，或留空"
    }
    val openTimeout = f.openTimeoutMs.trim().toIntOrNull()
    if (openTimeout == null || openTimeout < 100 || openTimeout > 60000) return "open_timeout_ms 需为 100–60000 之间的整数"
    val burstTimeout = f.burstTimeoutMs.trim().toIntOrNull()
    if (burstTimeout == null || burstTimeout < 100 || burstTimeout > 60000) return "burst_timeout_ms 需为 100–60000 之间的整数"
    return null
}

/** 组装 PUT /api/plugins/villager_trade/config 的「完整配置对象」（13 字段全带）。 */
private fun buildAutoTradeConfigJson(f: AutoTradeForm): JSONObject {
    val targets = JSONArray()
    f.targets.forEach { t ->
        val row = JSONObject().put("item", t.item.trim())
        row.put("max_price", if (t.maxPrice.isBlank()) JSONObject.NULL else t.maxPrice.trim().toDouble())
        targets.put(row)
    }
    return JSONObject()
        .put("targets", targets)
        .put("scan_radius", f.scanRadius.trim().toDouble())
        .put("scan_interval_ms", f.scanIntervalMs.trim().toInt())
        .put("auto_mount", f.autoMount)
        .put("mount_radius", f.mountRadius.trim().toDouble())
        .put("cooldown_ms", f.cooldownMs.trim().toInt())
        .put("count_cap", if (f.countCap.isBlank()) JSONObject.NULL else f.countCap.trim().toInt())
        .put("daily_once", f.dailyOnce)
        .put("auto_drop", f.autoDrop)
        .put("max_price", if (f.maxPrice.isBlank()) JSONObject.NULL else f.maxPrice.trim().toDouble())
        .put("open_timeout_ms", f.openTimeoutMs.trim().toInt())
        .put("burst_timeout_ms", f.burstTimeoutMs.trim().toInt())
        .put("verbose", f.verbose)
}
