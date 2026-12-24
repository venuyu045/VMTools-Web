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
    var taskId by remember { mutableStateOf<String?>(null) }
    var manageTab by remember { mutableStateOf(0) }
    // 把 Bot 详情状态提升到主框架：进入二级页时自动隐藏底部导航栏，并统一接管系统返回键。
    var botDetailId by remember { mutableStateOf<String?>(null) }
    var botDetailInitialTab by remember { mutableStateOf(0) }
    // v0.4.0 B5：非 null 时「管理」tab 显示 BotStatusScreen（"mcc" / "mineflayer"），null 回列表。
    var statusEngine by remember { mutableStateOf<String?>(null) }
    // 支持按 botId / botName / slug 跳转到管理页后自动解析成真实 instanceId（避免直接传 botId 进详情页 404）。
    var pendingBotLookup by remember { mutableStateOf<Pair<String, Int>?>(null) }
    // v0.5.0：功能中心与四个新管理页（不占底部 tab 的二级 overlay）。
    // null | "hub" | "projection" | "auto_trade" | "warehouse"
    var overlay by remember { mutableStateOf<String?>(null) }

    val inDetailPage = overlay != null ||
        (tab == MainTab.Tasks && !taskId.isNullOrBlank()) ||
        (tab == MainTab.Manage && (!botDetailId.isNullOrBlank() || !statusEngine.isNullOrBlank()))

    // 统一跳往指定 Bot 详情页（优先通过列表自动匹配真实 instanceId，兼容主页 botName 与地图画 botId）
    val openBotById: (String, Int) -> Unit = { key, initialTab ->
        val trimmed = key.trim()
        if (trimmed.isNotBlank()) {
            manageTab = 0
            statusEngine = null
            botDetailId = null
            botDetailInitialTab = initialTab
            pendingBotLookup = trimmed to initialTab
            tab = MainTab.Manage
        }
    }

    // 系统返回键 / 侧滑返回：二级页先退回列表，其他一级页先退回主页。
    BackHandler(enabled = inDetailPage || tab != MainTab.Home) {
        when {
            overlay == "hub" -> overlay = null
            overlay != null -> overlay = "hub"
            tab == MainTab.Tasks && !taskId.isNullOrBlank() -> taskId = null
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
                    VmBottomBar(current = tab, onSelect = { next ->
                        statusEngine = null
                        tab = next
                    })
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
                        onBack = { overlay = null },
                        onOpenProjection = { overlay = "projection" },
                        onOpenAutoTrade = { overlay = "auto_trade" },
                        onOpenWarehouse = { overlay = "warehouse" },
                        onOpenMapArt = {
                            overlay = null
                            taskId = null
                            tab = MainTab.Tasks
                        },
                    )
                    "projection" -> ProjectionBuildScreen(
                        session = session,
                        onBack = { overlay = "hub" },
                        onUnauthorized = onUnauthorized,
                    )
                    "auto_trade" -> AutoTradeScreen(
                        session = session,
                        onBack = { overlay = "hub" },
                        onUnauthorized = onUnauthorized,
                    )
                    "warehouse" -> WarehouseScreen(
                        session = session,
                        onBack = { overlay = "hub" },
                        onUnauthorized = onUnauthorized,
                    )
                }
            } else when (tab) {
                MainTab.Home -> HomeScreen(
                    session = session,
                    onOpenTask = { id ->
                        taskId = id
                        tab = MainTab.Tasks
                    },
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
                        taskId = null
                        tab = MainTab.Tasks
                    },
                    onOpenBot = { botNameOrId ->
                        openBotById(botNameOrId, 0)
                    },
                    onOpenHub = { overlay = "hub" },
                    onUnauthorized = onUnauthorized,
                )
                MainTab.Tasks -> MapArtScreen(
                    session = session,
                    taskId = taskId,
                    onSelectTask = { taskId = it },
                    onOpenBot = { botId, initialTab -> openBotById(botId, initialTab) },
                    onUnauthorized = onUnauthorized,
                )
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
                            onOpenTask = { id ->
                                taskId = id
                                tab = MainTab.Tasks
                            },
                            onOpenBotStatus = { statusEngine = it },
                            onOpenHub = { overlay = "hub" },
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
 * - 图标一律使用 24dp vector drawable，居中放在 44×28dp 胶囊容器里；
 * - 二级详情页自动隐藏，给终端输入框、表单和移动摇杆腾出完整高度。
 */
@Composable
private fun VmBottomBar(current: MainTab, onSelect: (MainTab) -> Unit) {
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
