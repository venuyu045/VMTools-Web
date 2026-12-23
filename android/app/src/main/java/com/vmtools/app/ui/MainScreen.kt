package com.vmtools.app.ui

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
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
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
    // v0.4.0 B5：非 null 时「管理」tab 显示 BotStatusScreen（"mcc" / "mineflayer"），null 回列表。
    var statusEngine by remember { mutableStateOf<String?>(null) }

    Scaffold(
        containerColor = VmColors.Bg,
        bottomBar = {
            Box(
                Modifier.fillMaxWidth().background(VmColors.Bg)
                    .padding(start = 16.dp, end = 16.dp, top = 2.dp, bottom = 12.dp),
            ) {
                VmBottomBar(current = tab, onSelect = { next ->
                    statusEngine = null
                    tab = next
                })
            }
        },
    ) { inner ->
        Box(Modifier.fillMaxSize().padding(inner)) {
            when (tab) {
                MainTab.Home -> HomeScreen(
                    session = session,
                    onOpenTask = { id -> taskId = id; tab = MainTab.Tasks },
                    onOpenMf = { manageTab = 0; statusEngine = null; tab = MainTab.Manage },
                    onOpenMcc = { manageTab = 1; statusEngine = null; tab = MainTab.Manage },
                    onOpenTasks = { tab = MainTab.Tasks },
                    onUnauthorized = onUnauthorized,
                )
                MainTab.Tasks -> MapArtScreen(
                    session = session,
                    taskId = taskId,
                    onSelectTask = { taskId = it },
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
                            onSubTabChange = { manageTab = it },
                            onOpenTask = { id -> taskId = id; tab = MainTab.Tasks },
                            onUnauthorized = onUnauthorized,
                            onOpenBotStatus = { statusEngine = it },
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
 * 底部导航重做版（修「主页图标歪」）：
 * - 图标一律用 24dp vector drawable（ic_nav_*），不用 emoji / 字符字形（旧版 ⌂▤◉◐ 已删）；
 * - 每个 tab 的图标容器 44×28dp、图标 24×24dp，Box contentAlignment=Center 精确居中；
 * - 每个 tab 占满 1/4 宽 × 64dp 高，触控区 ≥ 44dp。
 */
@Composable
private fun VmBottomBar(current: MainTab, onSelect: (MainTab) -> Unit) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(30.dp),
        color = VmColors.Elev,
        border = BorderStroke(1.dp, VmColors.Border),
        shadowElevation = 6.dp,
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().height(64.dp).padding(horizontal = 4.dp),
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
                            .size(width = 44.dp, height = 28.dp)
                            .clip(RoundedCornerShape(14.dp))
                            .background(if (on) VmColors.AccentSoft else Color.Transparent),
                        contentAlignment = Alignment.Center,
                    ) {
                        Icon(
                            painter = painterResource(item.iconRes),
                            contentDescription = item.label,
                            tint = if (on) VmColors.Accent else VmColors.Muted,
                            modifier = Modifier.size(24.dp),
                        )
                    }
                    Spacer(Modifier.height(1.dp))
                    Text(
                        item.label,
                        fontSize = 11.sp,
                        color = if (on) VmColors.Accent else VmColors.Muted,
                        fontWeight = if (on) FontWeight.SemiBold else FontWeight.Normal,
                    )
                }
            }
        }
    }
}
