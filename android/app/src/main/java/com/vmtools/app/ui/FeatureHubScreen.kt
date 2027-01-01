package com.vmtools.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors

/**
 * 功能中心：把低频与进阶管理页聚合到一个清爽入口，避免主导航栏臃肿。
 */
@Composable
fun FeatureHubScreen(
    session: Session,
    onBack: () -> Unit,
    onOpenProjection: () -> Unit,
    onOpenAutoTrade: () -> Unit,
    onOpenFollowPlayer: () -> Unit = {},
    onOpenWarehouse: () -> Unit,
    onOpenMapArt: () -> Unit,
    onOpenTaskManage: () -> Unit = {},
    onOpenDispatch: () -> Unit = {},
    onOpenMonitor: () -> Unit = {},
    onOpenPlayerList: () -> Unit = {},
) {
    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .navigationBarsPadding()
            .padding(horizontal = 16.dp)
            .padding(top = 6.dp, bottom = 20.dp),
    ) {
        PageHeader(
            title = "全部功能",
            subtitle = "建造 · 自动化 · 仓库与扫描",
            onBack = onBack,
        )

        Spacer(Modifier.height(4.dp))
        SectionTitle("建造任务", modifier = Modifier.padding(top = 4.dp, bottom = 4.dp))
        FeatureEntryCard(
            iconRes = R.drawable.ic_image,
            iconBg = VmColors.AccentSoft,
            iconFg = VmColors.AccentDeep,
            title = "地图画建造",
            subtitle = "2D 预览 · 补货配置 · 进度与日志",
            onClick = onOpenMapArt,
        )
        Spacer(Modifier.height(8.dp))
        FeatureEntryCard(
            iconRes = R.drawable.ic_bolt,
            iconBg = VmColors.InfoBg,
            iconFg = VmColors.Info,
            title = "投影建造 2.0",
            subtitle = "3D 分层建造 · 上传 .litematic · 启停控制",
            onClick = onOpenProjection,
        )

        Spacer(Modifier.height(10.dp))
        SectionTitle("自动化与资源", modifier = Modifier.padding(top = 4.dp, bottom = 4.dp))
        FeatureEntryCard(
            iconRes = R.drawable.ic_folder,
            iconBg = VmColors.SuccessBg,
            iconFg = VmColors.Success,
            title = "仓库扫描",
            subtitle = "仓库总览 · 物品搜索 · 扫描控制与对比",
            onClick = onOpenWarehouse,
        )
        Spacer(Modifier.height(8.dp))
        FeatureEntryCard(
            iconRes = R.drawable.ic_terminal,
            iconBg = VmColors.WarningBg,
            iconFg = VmColors.Warning,
            title = "自动交易",
            subtitle = "村民自动交易 · 开关 / 运行状态 / 参数",
            onClick = onOpenAutoTrade,
        )
        Spacer(Modifier.height(8.dp))
        FeatureEntryCard(
            iconRes = R.drawable.ic_nav_profile,
            iconBg = VmColors.InfoBg,
            iconFg = VmColors.Info,
            title = "自动追随",
            subtitle = "管理被追随玩家 · 多 Bot 骑乘追随 · 蹲下防滞空传送",
            onClick = onOpenFollowPlayer,
        )

        Spacer(Modifier.height(10.dp))
        SectionTitle("任务与调度", modifier = Modifier.padding(top = 4.dp, bottom = 4.dp))
        FeatureEntryCard(
            iconRes = R.drawable.ic_nav_tasks,
            iconBg = VmColors.AccentSoft,
            iconFg = VmColors.AccentDeep,
            title = "任务管理",
            subtitle = "定时任务新建/编辑/启停 · Bot 手动工作标记",
            onClick = onOpenTaskManage,
        )
        Spacer(Modifier.height(8.dp))
        FeatureEntryCard(
            iconRes = R.drawable.ic_nav_manage,
            iconBg = VmColors.InfoBg,
            iconFg = VmColors.Info,
            title = "调度中心",
            subtitle = "服务器维护状态探活 · Bot 排布 · 队列与 AFK",
            onClick = onOpenDispatch,
        )

        Spacer(Modifier.height(10.dp))
        SectionTitle("服务器与运维", modifier = Modifier.padding(top = 4.dp, bottom = 4.dp))
        FeatureEntryCard(
            iconRes = R.drawable.ic_nav_profile,
            iconBg = VmColors.SuccessBg,
            iconFg = VmColors.Success,
            title = "玩家列表",
            subtitle = "实时在线玩家 · 活跃/挂机分组 · Bot 归属与上下线事件",
            onClick = onOpenPlayerList,
        )
        Spacer(Modifier.height(8.dp))
        FeatureEntryCard(
            iconRes = R.drawable.ic_warning,
            iconBg = VmColors.WarningBg,
            iconFg = VmColors.Warning,
            title = "系统监控",
            subtitle = "CPU / 内存 / 磁盘 / 网络 · 进程资源 · 告警规则与事件",
            onClick = onOpenMonitor,
        )

        Spacer(Modifier.height(14.dp))
        Text(
            "物流模板配置、监控与成员权限请在网页端管理 · ${session.gameId}",
            fontSize = 11.sp,
            color = VmColors.Muted,
            modifier = Modifier.padding(horizontal = 4.dp),
        )
    }
}

@Composable
private fun FeatureEntryCard(
    iconRes: Int,
    iconBg: Color,
    iconFg: Color,
    title: String,
    subtitle: String,
    onClick: () -> Unit,
) {
    val shape = RoundedCornerShape(18.dp)
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(shape)
            .background(VmColors.Card)
            .border(1.dp, VmColors.Border, shape)
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            Modifier.size(40.dp).clip(RoundedCornerShape(12.dp)).background(iconBg),
            contentAlignment = Alignment.Center,
        ) {
            Icon(
                painter = painterResource(iconRes),
                contentDescription = null,
                tint = iconFg,
                modifier = Modifier.size(20.dp),
            )
        }
        Column(Modifier.weight(1f).padding(start = 10.dp)) {
            Text(title, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(subtitle, fontSize = 11.sp, color = VmColors.Muted, maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
        Text("›", fontSize = 22.sp, color = VmColors.Muted)
    }
}
