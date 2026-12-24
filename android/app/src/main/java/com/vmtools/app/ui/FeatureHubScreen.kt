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
 * v0.5.0 功能中心：把「建造与物流」子抽屉里 App 已有/本轮新增的管理页聚到一个入口。
 *
 * 网页侧边栏把 5 个入口收进「建造与物流」子抽屉（2026-12-17 待办 6）；手机屏幕放不下一个
 * 常驻 5 项子菜单，这里用「主页 → 快捷入口 → 全部功能」+「MF 管理 → ⋯ → 功能中心」两处
 * 进入的轻量二级页承接（不占底部 4 tab）。
 */
@Composable
fun FeatureHubScreen(
    session: Session,
    onBack: () -> Unit,
    onOpenProjection: () -> Unit,
    onOpenAutoTrade: () -> Unit,
    onOpenWarehouse: () -> Unit,
    onOpenMapArt: () -> Unit,
) {
    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 14.dp)
            .padding(top = 4.dp, bottom = 20.dp),
    ) {
        PageHeader(
            title = "功能中心",
            subtitle = "建造与物流 · 仓库与扫描（v0.5.0 新增）",
            onBack = onBack,
        )

        Spacer(Modifier.height(6.dp))
        SectionTitle("建造与物流", modifier = Modifier.padding(top = 4.dp, bottom = 4.dp))
        FeatureEntryCard(
            iconRes = R.drawable.ic_bolt,
            iconBg = VmColors.AccentSoft,
            iconFg = VmColors.AccentDeep,
            title = "投影建造",
            subtitle = "Litematic 投影 3D 分层自动建造 · 任务/进度/控制",
            onClick = onOpenProjection,
        )
        Spacer(Modifier.height(8.dp))
        FeatureEntryCard(
            iconRes = R.drawable.ic_terminal,
            iconBg = VmColors.WarningBg,
            iconFg = VmColors.Warning,
            title = "自动交易",
            subtitle = "村民自动交易（villager_trade）· 开关 / 状态 / 配置",
            onClick = onOpenAutoTrade,
        )
        Spacer(Modifier.height(8.dp))
        FeatureEntryCard(
            iconRes = R.drawable.ic_image,
            iconBg = VmColors.InfoBg,
            iconFg = VmColors.Info,
            title = "地图画建造",
            subtitle = "任务列表 · 2D 预览 · 补货配置 · 编辑/删除",
            onClick = onOpenMapArt,
        )

        Spacer(Modifier.height(12.dp))
        SectionTitle("仓库与扫描", modifier = Modifier.padding(top = 4.dp, bottom = 4.dp))
        FeatureEntryCard(
            iconRes = R.drawable.ic_folder,
            iconBg = VmColors.SuccessBg,
            iconFg = VmColors.Success,
            title = "仓库扫描",
            subtitle = "仓库状态 · 物品搜索 · 扫描控制 · 与上次扫描对比",
            onClick = onOpenWarehouse,
        )

        Spacer(Modifier.height(12.dp))
        VmNoticeBanner(
            text = "其它管理页（调度中心 / 监控 / 打印任务 / 物流管理 / 成员配置）仍走网页端，本轮未做。",
            tone = NoticeTone.Info,
        )

        Spacer(Modifier.height(8.dp))
        Text(
            "账号：${session.gameId} · VMTools 安卓 APP v0.5.0",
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
