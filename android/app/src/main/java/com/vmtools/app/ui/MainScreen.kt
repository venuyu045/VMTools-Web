package com.vmtools.app.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.Session
import com.vmtools.app.ui.screens.MonitorScreen
import com.vmtools.app.ui.theme.VmColors

/** 底部 4 Tab：主页 / 任务 / 管理 / 我的。 */
enum class MainTab(val label: String, val iconRes: Int) {
    Home("主页", R.drawable.ic_nav_home),
    Tasks("任务", R.drawable.ic_nav_tasks),
    Manage("管理", R.drawable.ic_nav_manage),
    Profile("我的", R.drawable.ic_nav_profile),
}

@Composable
fun MainScreen(
    session: Session,
    onUnauthorized: (String) -> Unit,
    onLogout: () -> Unit,
) {
    var tab by remember { mutableStateOf(MainTab.Home) }
    // 非 null 时「任务」tab 进入地图画列表("")或某条地图画详情(taskId)；null 显示统一任务中心。
    var mapArtRoute by remember { mutableStateOf<String?>(null) }
    var tasksSection by remember { mutableStateOf(0) } // 0=总览 1=任务管理 2=调度中心
    var manageTab by remember { mutableStateOf(0) }
    // 把 Bot 详情状态提升到主框架：进入二级页时自动隐藏底部导航栏，并统一接管系统返回键。
    var botDetailId by remember { mutableStateOf<String?>(null) }
    var botDetailInitialTab by remember { mutableStateOf(0) }
    // 非 null 时「管理」tab 显示 BotStatusScreen（"mcc" / "mineflayer"），null 回列表。
    var statusEngine by remember { mutableStateOf<String?>(null) }
    // 支持按 botId / botName / slug 跳转到管理页后自动解析成真实 instanceId（避免直接传 botId 进详情页 404）。
    var pendingBotLookup by remember { mutableStateOf<Pair<String, Int>?>(null) }
    // 二级 overlay：null | "hub" | "projection" | "auto_trade" | "warehouse"
    var overlay by remember { mutableStateOf<String?>(null) }
    var overlayReturnToHub by remember { mutableStateOf(false) }
    var overlayWarehouseId by remember { mutableStateOf<String?>(null) }
    // 底部「任务」Tab 活跃运行任务计数角标（低调圆点提示）
    var runningTaskCount by remember { mutableStateOf(0) }

    val openOverlay: (String, Boolean, String?) -> Unit = { target, fromHub, whId ->
        overlayReturnToHub = fromHub
        overlayWarehouseId = whId
        overlay = target
    }

    val closeOverlay: () -> Unit = {
        when {
            overlay == "hub" -> {
                overlay = null
                overlayReturnToHub = false
                overlayWarehouseId = null
            }
            overlay != null && overlayReturnToHub -> {
                overlayWarehouseId = null
                overlay = "hub"
            }
            else -> {
                overlay = null
                overlayReturnToHub = false
                overlayWarehouseId = null
            }
        }
    }

    val inDetailPage = overlay != null ||
        (tab == MainTab.Tasks && mapArtRoute != null) ||
        (tab == MainTab.Manage && (!botDetailId.isNullOrBlank() || !statusEngine.isNullOrBlank()))

    // 统一跳往指定 Bot 详情页（优先通过列表自动匹配真实 instanceId，兼容主页 botName 与地图画 botId）
    val openBotById: (String, Int) -> Unit = { key, initialTab ->
        val trimmed = key.trim()
        if (trimmed.isNotBlank()) {
            overlay = null
            overlayReturnToHub = false
            manageTab = 0
            statusEngine = null
            botDetailId = null
            botDetailInitialTab = initialTab
            pendingBotLookup = trimmed to initialTab
            tab = MainTab.Manage
        }
    }

    val openMapArt: (String) -> Unit = { route ->
        overlay = null
        overlayReturnToHub = false
        mapArtRoute = route
        tab = MainTab.Tasks
    }

    // 系统返回键 / 侧滑返回：二级页先退回来源页，其他一级页先退回主页。
    BackHandler(enabled = inDetailPage || tab != MainTab.Home) {
        when {
            overlay != null -> closeOverlay()
            tab == MainTab.Tasks && mapArtRoute != null -> {
                // 详情态（非空字符串）先退回任务列表页（""），列表态再退回任务中心（null）
                mapArtRoute = if (mapArtRoute!!.isNotEmpty()) "" else null
            }
            tab == MainTab.Manage && !botDetailId.isNullOrBlank() -> botDetailId = null
            tab == MainTab.Manage && !statusEngine.isNullOrBlank() -> statusEngine = null
            tab != MainTab.Home -> tab = MainTab.Home
        }
    }

    // 统一关闭 Scaffold 自动 WindowInsets，由顶部 statusBarsPadding 与底栏/二级页 navigationBarsPadding 单点消费，彻底消除双重留白与状态栏截断。
    Scaffold(
        containerColor = VmColors.Bg,
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        bottomBar = {
            if (!inDetailPage) {
                Box(
                    Modifier
                        .fillMaxWidth()
                        .background(VmColors.Bg)
                        .navigationBarsPadding()
                        .padding(start = 16.dp, end = 16.dp, top = 4.dp, bottom = 10.dp),
                ) {
                    VmBottomBar(
                        current = tab,
                        runningTaskCount = runningTaskCount,
                        onSelect = { next ->
                            statusEngine = null
                            if (next == MainTab.Tasks && tab == MainTab.Tasks) {
                                mapArtRoute = null
                                tasksSection = 0
                            }
                            tab = next
                        },
                    )
                }
            }
        },
    ) { inner ->
        Box(
            Modifier
                .fillMaxSize()
                .background(VmColors.Bg)
                .statusBarsPadding()
                .padding(inner),
        ) {
            if (overlay != null) {
                when (overlay) {
                    "hub" -> FeatureHubScreen(
                        session = session,
                        onBack = { closeOverlay() },
                        onOpenProjection = { openOverlay("projection", true, null) },
                        onOpenAutoTrade = { openOverlay("auto_trade", true, null) },
                        onOpenWarehouse = { openOverlay("warehouse", true, null) },
                        onOpenMapArt = { openMapArt("") },
                        onOpenTaskManage = {
                            overlay = null
                            overlayReturnToHub = false
                            mapArtRoute = null
                            tasksSection = 1
                            tab = MainTab.Tasks
                        },
                        onOpenDispatch = {
                            overlay = null
                            overlayReturnToHub = false
                            mapArtRoute = null
                            tasksSection = 2
                            tab = MainTab.Tasks
                        },
                        onOpenMonitor = { openOverlay("monitor", true, null) },
                    )
                    "projection" -> ProjectionBuildScreen(
                        session = session,
                        onBack = { closeOverlay() },
                        onUnauthorized = onUnauthorized,
                    )
                    "auto_trade" -> AutoTradeScreen(
                        session = session,
                        onBack = { closeOverlay() },
                        onUnauthorized = onUnauthorized,
                    )
                    "warehouse" -> WarehouseScreen(
                        session = session,
                        initialWarehouseId = overlayWarehouseId,
                        onBack = { closeOverlay() },
                        onUnauthorized = onUnauthorized,
                    )
                    "monitor" -> MonitorScreen(
                        session = session,
                        onBack = { closeOverlay() },
                        onUnauthorized = onUnauthorized,
                    )
                }
            } else when (tab) {
                MainTab.Home -> HomeScreen(
                    session = session,
                    onOpenTask = { id -> openMapArt(id) },
                    onOpenProjection = { openOverlay("projection", false, null) },
                    onOpenWarehouse = { whId -> openOverlay("warehouse", false, whId) },
                    onOpenAutoTrade = { openOverlay("auto_trade", false, null) },
                    onOpenMf = {
                        botDetailId = null
                        statusEngine = null
                        manageTab = 0
                        tab = MainTab.Manage
                    },
                    onOpenMcc = {
                        botDetailId = null
                        statusEngine = null
                        manageTab = 1
                        tab = MainTab.Manage
                    },
                    onOpenTasks = {
                        mapArtRoute = null
                        tab = MainTab.Tasks
                    },
                    onOpenBot = { botNameOrId ->
                        openBotById(botNameOrId, 0)
                    },
                    onOpenHub = { openOverlay("hub", false, null) },
                    onRunningCountChange = { runningTaskCount = it },
                    onUnauthorized = onUnauthorized,
                )
                MainTab.Tasks -> {
                    val maRoute = mapArtRoute
                    if (maRoute != null) {
                        MapArtScreen(
                            session = session,
                            taskId = maRoute.ifBlank { null },
                            onSelectTask = { nextId ->
                                mapArtRoute = nextId
                            },
                            onBackToCenter = { mapArtRoute = null },
                            onOpenBot = { botId, initialTab -> openBotById(botId, initialTab) },
                            onUnauthorized = onUnauthorized,
                        )
                    } else {
                        TaskCenterScreen(
                            session = session,
                            initialSection = tasksSection,
                            onOpenMapArtTask = { id -> mapArtRoute = id },
                            onOpenMapArtList = { mapArtRoute = "" },
                            onOpenProjection = { openOverlay("projection", false, null) },
                            onOpenWarehouse = { whId -> openOverlay("warehouse", false, whId) },
                            onOpenAutoTrade = { openOverlay("auto_trade", false, null) },
                            onOpenBot = { botKey -> openBotById(botKey, 0) },
                            onRunningCountChange = { runningTaskCount = it },
                            onUnauthorized = onUnauthorized,
                        )
                    }
                }
                MainTab.Manage -> {
                    val engine = statusEngine
                    if (engine != null) {
                        BotStatusScreen(
                            session = session,
                            engine = engine,
                            onBack = { statusEngine = null },
                            onUnauthorized = onUnauthorized,
                        )
                    } else {
                        MfBotScreen(
                            session = session,
                            subTab = manageTab,
                            onSubTabChange = {
                                manageTab = it
                                botDetailId = null
                            },
                            detailId = botDetailId,
                            detailInitialTab = botDetailInitialTab,
                            onOpenDetail = { id, initialTab ->
                                pendingBotLookup = null
                                botDetailInitialTab = initialTab
                                botDetailId = id
                            },
                            onCloseDetail = { botDetailId = null },
                            pendingBotLookup = pendingBotLookup,
                            onConsumeBotLookup = { pendingBotLookup = null },
                            onOpenTask = { id -> openMapArt(id) },
                            onOpenBotStatus = { statusEngine = it },
                            onOpenHub = { openOverlay("hub", false, null) },
                            onUnauthorized = onUnauthorized,
                        )
                    }
                }
                MainTab.Profile -> ProfileScreen(
                    session = session,
                    onLogout = onLogout,
                    onUnauthorized = onUnauthorized,
                )
            }
        }
    }
}

/**
 * 底部浮动导航栏：
 * - 图标一律使用 24dp vector drawable，居中放在 46×28dp 胶囊容器里；
 * - 「任务」Tab 在存在运行中任务时显示克制的右上角小圆点；
 * - 二级详情页自动隐藏，给终端输入框、表单和移动摇杆腾出完整高度。
 */
@Composable
private fun VmBottomBar(
    current: MainTab,
    runningTaskCount: Int = 0,
    onSelect: (MainTab) -> Unit,
) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(28.dp),
        color = VmColors.Elev,
        border = BorderStroke(1.dp, VmColors.Border),
        shadowElevation = 4.dp,
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().height(62.dp).padding(horizontal = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            MainTab.values().forEach { item ->
                val on = item == current
                val showBadge = item == MainTab.Tasks && runningTaskCount > 0 && !on
                Column(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxHeight()
                        .clip(RoundedCornerShape(20.dp))
                        .clickable { onSelect(item) }
                        .padding(vertical = 4.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.Center,
                ) {
                    Box(
                        modifier = Modifier
                            .size(width = 46.dp, height = 28.dp)
                            .clip(RoundedCornerShape(14.dp))
                            .background(if (on) VmColors.AccentSoft else Color.Transparent),
                        contentAlignment = Alignment.Center,
                    ) {
                        Icon(
                            painter = painterResource(item.iconRes),
                            contentDescription = item.label,
                            tint = if (on) VmColors.AccentDeep else VmColors.Muted,
                            modifier = Modifier.size(22.dp),
                        )
                        if (showBadge) {
                            Box(
                                Modifier
                                    .align(Alignment.TopEnd)
                                    .padding(top = 3.dp, end = 6.dp)
                                    .size(7.dp)
                                    .clip(RoundedCornerShape(99.dp))
                                    .background(VmColors.Accent),
                            )
                        }
                    }
                    Spacer(Modifier.height(1.dp))
                    Text(
                        item.label,
                        fontSize = 11.sp,
                        color = if (on) VmColors.AccentDeep else VmColors.Muted,
                        fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal,
                    )
                }
            }
        }
    }
}
