package com.vmtools.app.ui

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.BotContainerBlock
import com.vmtools.app.data.BotInventorySlot
import com.vmtools.app.data.BotInventorySnapshot
import com.vmtools.app.data.BotManageApi
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.Session
import com.vmtools.app.data.str
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlin.math.roundToInt
import kotlin.math.sqrt

/**
 * 移动控制发送使用独立于 Compose 组合生命周期的应用级作用域：
 * 离开页面/切换分段导致 composition scope 被取消时，方向键松开（state=false）请求仍能发出，
 * 避免 Bot 在服务端一直保持移动状态。
 */
private val BotControlScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

/**
 * 背包 Tab（MF 独有，重构版）：
 * - 顶部三段式切换：`背包` | `移动与视角` | `附近箱子`，告别超长单页滚动；
 * - 背包合成栏改经典 2×2 → 输出格；
 * - 视角摇杆增加真实随手指偏移的中心球手柄与松手回中。
 */
@Composable
fun BotInventoryTab(
    session: Session,
    item: MfBotItem,
    onUnauthorized: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    if (item.botId.isBlank()) {
        InvNotice("该实例未绑定 Bot，无法使用此功能", modifier)
        return
    }
    val engLower = item.botEngine.trim().lowercase()
    if (engLower.isNotBlank() && engLower !in listOf("mineflayer", "mf", "rust_afk", "rust")) {
        InvNotice("该功能仅 Mineflayer / Rust 支持", modifier)
        return
    }

    val botId = item.botId
    val context = LocalContext.current
    var section by remember(botId) { mutableStateOf(0) } // 0 背包 / 1 移动 / 2 箱子
    var snapshot by remember(botId) { mutableStateOf<BotInventorySnapshot?>(null) }
    var loading by remember(botId) { mutableStateOf(true) }
    var loadErr by remember(botId) { mutableStateOf<String?>(null) }
    var refreshTick by remember(botId) { mutableStateOf(0) }
    var busy by remember(botId) { mutableStateOf(false) }
    var msg by remember(botId) { mutableStateOf<String?>(null) }
    var err by remember(botId) { mutableStateOf<String?>(null) }
    var detailSlotIndex by remember(botId) { mutableStateOf<Int?>(null) }
    var moveFrom by remember(botId) { mutableStateOf<Int?>(null) }
    var confirmDrop by remember(botId) { mutableStateOf<Pair<BotInventorySlot, Int>?>(null) }
    val scope = rememberCoroutineScope()

    fun reportErr(r: ApiResult.Err) {
        if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
        else err = r.message.ifBlank { "操作失败，请重试" }
    }

    fun doAction(okText: String, call: suspend () -> ApiResult<*>) {
        if (busy) return
        busy = true
        msg = null
        err = null
        scope.launch {
            val r = withContext(Dispatchers.IO) { call() }
            busy = false
            when (r) {
                is ApiResult.Ok -> {
                    msg = okText
                    refreshTick += 1
                }
                is ApiResult.Err -> reportErr(r)
            }
        }
    }

    LaunchedEffect(botId, refreshTick) {
        if (snapshot == null) loading = true
        val r = withContext(Dispatchers.IO) { BotManageApi.getInventory(session.baseUrl, session.token, botId) }
        loading = false
        when (r) {
            is ApiResult.Ok -> {
                snapshot = r.data
                loadErr = null
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else loadErr = r.message
            }
        }
    }

    val slotMap: Map<Int, BotInventorySlot> = remember(snapshot) {
        snapshot?.slots?.associateBy { it.slot } ?: emptyMap()
    }

    val onSlotClick: (Int) -> Unit = { idx ->
        val from = moveFrom
        if (from != null) {
            if (idx == from) {
                moveFrom = null
                msg = "已取消移动"
            } else {
                moveFrom = null
                doAction("已移动：槽位 $from → 槽位 $idx") {
                    BotManageApi.inventoryMove(session.baseUrl, session.token, botId, from, idx)
                }
            }
        } else {
            detailSlotIndex = if (slotMap[idx] != null) idx else null
        }
    }

    Column(modifier.fillMaxWidth().padding(bottom = 16.dp)) {
        VmSegmentedControl(
            options = listOf("背包", "移动与视角", "附近箱子"),
            selectedIndex = section,
            onSelect = { section = it },
            modifier = Modifier.padding(top = 2.dp, bottom = 10.dp),
        )

        val m0 = msg
        if (!m0.isNullOrBlank()) {
            VmNoticeBanner(m0, tone = NoticeTone.Success, onDismiss = { msg = null }, modifier = Modifier.padding(bottom = 8.dp))
        }
        if (!err.isNullOrBlank()) {
            VmNoticeBanner(err ?: "", tone = NoticeTone.Danger, onDismiss = { err = null }, modifier = Modifier.padding(bottom = 8.dp))
        }

        when (section) {
            0 -> {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    val snap = snapshot
                    val usedMainSlots = if (snap != null) snap.slots.count { it.slot in 0..35 } else 0
                    Text(
                        if (snap != null) "已用槽位 $usedMainSlots / 36 · 共 ${snap.totalItems} 件 · 手持 #${snap.selectedHotbar + 1}"
                        else "背包（主背包 36 槽）",
                        fontSize = 12.sp,
                        color = VmColors.Sec,
                        fontWeight = FontWeight.Medium,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    OutlinedPillButton(
                        text = if (loading) "刷新中…" else "刷新",
                        onClick = { refreshTick += 1 },
                        enabled = !loading,
                        fontSize = 12,
                    )
                }
                if (loadErr != null) {
                    VmNoticeBanner("加载背包失败：$loadErr", tone = NoticeTone.Danger, modifier = Modifier.padding(top = 6.dp))
                }
                Spacer(Modifier.height(6.dp))

                when {
                    snapshot == null && loading -> LoadingView()
                    snapshot == null && loadErr != null -> ErrorView(loadErr ?: "加载失败", onRetry = { refreshTick += 1 })
                    snapshot != null -> {
                        val snap = snapshot ?: return@Column
                        if (moveFrom != null) {
                            Row(
                                Modifier
                                    .fillMaxWidth()
                                    .padding(bottom = 6.dp)
                                    .clip(RoundedCornerShape(12.dp))
                                    .background(VmColors.WarningBg)
                                    .border(1.dp, VmColors.Warning.copy(alpha = 0.25f), RoundedCornerShape(12.dp))
                                    .padding(horizontal = 10.dp, vertical = 6.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    "移动模式：已选 ${invSlotLabel(moveFrom ?: 0)}，点击目标槽位",
                                    fontSize = 12.sp,
                                    color = VmColors.Warning,
                                    modifier = Modifier.weight(1f),
                                )
                                Text(
                                    "取消",
                                    fontSize = 12.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    color = VmColors.AccentDeep,
                                    modifier = Modifier.clickable { moveFrom = null }.padding(4.dp),
                                )
                            }
                        }

                        VmCard(padding = 10.dp, corner = 18.dp) {
                            InvInventoryGrid(
                                snapshot = snap,
                                slotMap = slotMap,
                                detailSlotIndex = detailSlotIndex,
                                moveFrom = moveFrom,
                                onSlotClick = onSlotClick,
                            )
                        }

                        // 点击格子改弹窗查看完整名称/ID/数量/槽位与操作，避免滑到页面底部找详情
                        val ds = detailSlotIndex?.let { slotMap[it] }
                        if (ds != null) {
                            AlertDialog(
                                onDismissRequest = { detailSlotIndex = null },
                                title = { Text(invSlotName(ds), maxLines = 1, overflow = TextOverflow.Ellipsis) },
                                text = {
                                    Column(
                                        modifier = Modifier.verticalScroll(rememberScrollState()),
                                        verticalArrangement = Arrangement.spacedBy(2.dp),
                                    ) {
                                        if (!ds.customName.isNullOrBlank()) {
                                            Text("自定义命名：${ds.customName}", fontSize = 12.sp, color = VmColors.Warning, modifier = Modifier.padding(bottom = 4.dp))
                                        }
                                        InfoRow(
                                            "物品 ID",
                                            truncateMiddle(ds.itemId, 12, 10),
                                            maxLines = 1,
                                            onCopy = { copyToClipboard(context, "物品 ID", ds.itemId) },
                                        )
                                        ThinDivider()
                                        InfoRow("数量", "${ds.count} / 上限 ${ds.maxStack}")
                                        ThinDivider()
                                        InfoRow("槽位", invSlotLabel(ds.slot))
                                        if (ds.durability != null && (ds.maxDurability ?: 0) > 0) {
                                            ThinDivider()
                                            InfoRow("耐久", "${ds.durability} / ${ds.maxDurability}")
                                        }
                                        if (ds.enchantments.isNotEmpty()) {
                                            ThinDivider()
                                            InfoRow("附魔", ds.enchantments.joinToString("、"))
                                        }
                                        if (ds.lore.isNotEmpty()) {
                                            Spacer(Modifier.height(4.dp))
                                            ds.lore.take(4).forEach { line -> Text("· $line", fontSize = 11.sp, color = VmColors.Sec) }
                                        }
                                        Spacer(Modifier.height(10.dp))
                                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                            if (ds.slot in 0..8) {
                                                PillButton(
                                                    "设为手持",
                                                    onClick = {
                                                        detailSlotIndex = null
                                                        doAction("已设为手持：快捷栏 ${ds.slot + 1}") {
                                                            BotManageApi.inventorySelectHotbar(session.baseUrl, session.token, botId, ds.slot)
                                                        }
                                                    },
                                                    modifier = Modifier.weight(1f),
                                                    bg = VmColors.Accent,
                                                    fg = VmColors.White,
                                                    enabled = !busy,
                                                    fontSize = 12,
                                                )
                                            }
                                            PillButton(
                                                "使用",
                                                onClick = {
                                                    detailSlotIndex = null
                                                    doAction("已使用：${invSlotName(ds)}") {
                                                        BotManageApi.inventoryUse(session.baseUrl, session.token, botId, ds.itemId, ds.slot)
                                                    }
                                                },
                                                modifier = Modifier.weight(1f),
                                                bg = VmColors.Ink,
                                                fg = VmColors.White,
                                                enabled = !busy,
                                                fontSize = 12,
                                            )
                                        }
                                        Spacer(Modifier.height(6.dp))
                                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                            OutlinedPillButton(
                                                "移动",
                                                onClick = { moveFrom = ds.slot; detailSlotIndex = null },
                                                modifier = Modifier.weight(1f),
                                                enabled = !busy,
                                                fontSize = 12,
                                            )
                                            SoftPillButton(
                                                "丢 1 个",
                                                onClick = { detailSlotIndex = null; confirmDrop = ds to 1 },
                                                modifier = Modifier.weight(1f),
                                                fg = VmColors.Warning,
                                                bg = VmColors.WarningBg,
                                                enabled = !busy,
                                                fontSize = 12,
                                            )
                                            SoftPillButton(
                                                "丢整组",
                                                onClick = { detailSlotIndex = null; confirmDrop = ds to ds.count },
                                                modifier = Modifier.weight(1f),
                                                fg = VmColors.Danger,
                                                bg = VmColors.DangerBg,
                                                enabled = !busy,
                                                fontSize = 12,
                                            )
                                        }
                                    }
                                },
                                confirmButton = {
                                    TextButton(onClick = { detailSlotIndex = null }) { Text("关闭") }
                                },
                            )
                        }
                    }
                }
            }

            1 -> {
                VmCard(padding = 14.dp, corner = 18.dp) {
                    InvMoveControlPad(
                        session = session,
                        botId = botId,
                        onUnauthorized = onUnauthorized,
                        onMessage = { msg = it },
                        onError = { err = it },
                    )
                }
            }

            2 -> {
                InvContainerPanel(
                    session = session,
                    item = item,
                    onUnauthorized = onUnauthorized,
                    onMessage = { msg = it },
                    onError = { err = it },
                )
            }
        }
    }

    val dropPair = confirmDrop
    if (dropPair != null) {
        val dropTarget = dropPair.first
        val dropCount = dropPair.second
        AlertDialog(
            onDismissRequest = { confirmDrop = null },
            title = { Text(if (dropCount <= 1) "确认丢弃 1 个？" else "确认丢弃整组？") },
            text = { Text("将丢弃「${invSlotName(dropTarget)}」共 $dropCount 个，无法撤销。") },
            confirmButton = {
                TextButton(onClick = {
                    confirmDrop = null
                    val okText = if (dropCount <= 1) "已丢弃 1 个：${invSlotName(dropTarget)}" else "已丢弃整组：${invSlotName(dropTarget)} ×$dropCount"
                    doAction(okText) {
                        BotManageApi.inventoryDrop(session.baseUrl, session.token, botId, dropTarget.itemId, dropCount, dropTarget.slot)
                    }
                }) { Text("确认丢弃", color = VmColors.Danger) }
            },
            dismissButton = { TextButton(onClick = { confirmDrop = null }) { Text("取消") } },
        )
    }
}

@Composable
private fun InvNotice(text: String, modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().padding(vertical = 24.dp), contentAlignment = Alignment.Center) {
        Text(text, fontSize = 14.sp, color = VmColors.Muted, textAlign = TextAlign.Center)
    }
}

private fun invSlotLabel(slot: Int): String = when (slot) {
    in 0..8 -> "快捷栏 ${slot + 1}"
    in 9..35 -> "背包 ${slot - 8}"
    36 -> "头盔"
    37 -> "胸甲"
    38 -> "护腿"
    39 -> "靴子"
    40 -> "副手"
    in 41..44 -> "合成 ${slot - 40}"
    45 -> "合成输出"
    else -> "槽位 $slot"
}

private fun invSlotName(s: BotInventorySlot): String {
    return s.itemNameZh.ifBlank { s.displayName }.ifBlank { itemNameZhFallback(s.itemId) }
}

private fun invShortName(s: BotInventorySlot): String {
    val n = invSlotName(s).trim()
    return if (n.length > 4) n.take(4) else n
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun InvSlotCell(
    slot: BotInventorySlot?,
    selected: Boolean,
    moving: Boolean,
    corner: String?,
    onClick: () -> Unit,
    onLongClick: (() -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    val shape = RoundedCornerShape(8.dp)
    val borderColor = when {
        moving -> VmColors.Warning
        selected -> VmColors.Accent
        else -> VmColors.BorderSubtle
    }
    val bg = when {
        moving -> VmColors.WarningBg
        selected -> VmColors.AccentSoft
        slot != null -> VmColors.Elev
        else -> VmColors.Track.copy(alpha = 0.5f)
    }
    Box(
        modifier = modifier
            .height(42.dp)
            .clip(shape)
            .background(bg)
            .border(if (selected || moving) 2.dp else 1.dp, borderColor, shape)
            .combinedClickable(onClick = onClick, onLongClick = onLongClick)
            .padding(2.dp),
        contentAlignment = Alignment.Center,
    ) {
        if (slot != null) {
            Text(
                invShortName(slot),
                fontSize = 9.sp,
                lineHeight = 10.sp,
                color = VmColors.Ink,
                textAlign = TextAlign.Center,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            if (slot.count > 1) {
                Text(
                    "${slot.count}",
                    fontSize = 9.sp,
                    fontWeight = FontWeight.Bold,
                    color = VmColors.AccentDeep,
                    modifier = Modifier.align(Alignment.BottomEnd),
                )
            }
        }
        if (corner != null) {
            Text(corner, fontSize = 8.sp, color = VmColors.Muted, modifier = Modifier.align(Alignment.TopStart))
        }
    }
}

@Composable
private fun InvInventoryGrid(
    snapshot: BotInventorySnapshot,
    slotMap: Map<Int, BotInventorySlot>,
    detailSlotIndex: Int?,
    moveFrom: Int?,
    onSlotClick: (Int) -> Unit,
) {
    Column(Modifier.fillMaxWidth()) {
        // 护甲 / 副手 + 2×2 合成区（经典 MC 直观布局）
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.Top) {
            Column(Modifier.weight(1.25f)) {
                Text("护甲与副手", fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.padding(bottom = 4.dp))
                val armorLabels = listOf("头", "胸", "腿", "脚", "副")
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                    for (k in 0 until 5) {
                        val idx = 36 + k
                        InvSlotCell(
                            slot = slotMap[idx],
                            selected = detailSlotIndex == idx,
                            moving = moveFrom == idx,
                            corner = armorLabels[k],
                            onClick = { onSlotClick(idx) },
                            modifier = Modifier.weight(1f),
                        )
                    }
                }
            }
            Column(Modifier.weight(1f)) {
                Text("合成 2×2", fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.padding(bottom = 4.dp))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(3.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(2f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                        Row(horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                            // v0.5.0：InvSlotCell 新增 onLongClick 形参后，旧的位置实参 Modifier 会被当成 onLongClick（类型不符）→ 改 named。
                            InvSlotCell(slotMap[41], detailSlotIndex == 41, moveFrom == 41, null, { onSlotClick(41) }, modifier = Modifier.weight(1f))
                            InvSlotCell(slotMap[42], detailSlotIndex == 42, moveFrom == 42, null, { onSlotClick(42) }, modifier = Modifier.weight(1f))
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                            InvSlotCell(slotMap[43], detailSlotIndex == 43, moveFrom == 43, null, { onSlotClick(43) }, modifier = Modifier.weight(1f))
                            InvSlotCell(slotMap[44], detailSlotIndex == 44, moveFrom == 44, null, { onSlotClick(44) }, modifier = Modifier.weight(1f))
                        }
                    }
                    Text("→", fontSize = 13.sp, color = VmColors.Muted)
                    InvSlotCell(slotMap[45], detailSlotIndex == 45, moveFrom == 45, "出", { onSlotClick(45) }, modifier = Modifier.weight(1f))
                }
            }
        }

        Spacer(Modifier.height(10.dp))
        Text("主背包", fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.padding(bottom = 4.dp))
        for (row in 0 until 3) {
            Row(Modifier.fillMaxWidth().padding(bottom = 3.dp), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                for (col in 0 until 9) {
                    val idx = 9 + row * 9 + col
                    InvSlotCell(
                        slot = slotMap[idx],
                        selected = detailSlotIndex == idx,
                        moving = moveFrom == idx,
                        corner = null,
                        onClick = { onSlotClick(idx) },
                        modifier = Modifier.weight(1f),
                    )
                }
            }
        }

        Spacer(Modifier.height(6.dp))
        Text("快捷栏（高亮 = 当前手持）", fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.padding(bottom = 4.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
            for (i in 0 until 9) {
                InvSlotCell(
                    slot = slotMap[i],
                    selected = i == snapshot.selectedHotbar,
                    moving = moveFrom == i,
                    corner = "${i + 1}",
                    onClick = { onSlotClick(i) },
                    modifier = Modifier.weight(1f),
                )
            }
        }
    }
}

/* ───────────────────────── 移动控制与可视化摇杆 ───────────────────────── */

@Composable
private fun InvMoveControlPad(
    session: Session,
    botId: String,
    onUnauthorized: (String) -> Unit,
    onMessage: (String) -> Unit,
    onError: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var sneaking by remember(botId) { mutableStateOf(false) }
    var baseYaw by remember(botId) { mutableStateOf(0.0) }
    var basePitch by remember(botId) { mutableStateOf(0.0) }
    var pendingYaw by remember(botId) { mutableStateOf(0.0) }
    var pendingPitch by remember(botId) { mutableStateOf(0.0) }
    var lookDirty by remember(botId) { mutableStateOf(false) }
    var joySize by remember { mutableStateOf(IntSize.Zero) }
    var knobX by remember { mutableStateOf(0f) }
    var knobY by remember { mutableStateOf(0f) }
    var lastLookErrAt by remember { mutableStateOf(0L) }

    LaunchedEffect(botId) {
        when (val r = withContext(Dispatchers.IO) { BotManageApi.getBotState(session.baseUrl, session.token, botId) }) {
            is ApiResult.Ok -> {
                baseYaw = r.data.yaw
                basePitch = r.data.pitch
                pendingYaw = r.data.yaw
                pendingPitch = r.data.pitch
            }
            is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
        }
    }

    LaunchedEffect(botId) {
        while (isActive) {
            delay(80)
            if (lookDirty) {
                lookDirty = false
                val y = pendingYaw
                val p = pendingPitch
                when (val r = withContext(Dispatchers.IO) { BotManageApi.look(session.baseUrl, session.token, botId, y, p) }) {
                    is ApiResult.Ok -> {
                        // 仅在没有待提交的新拖拽增量时回填服务端视角，避免拖拽过程中画面回弹
                        if (!lookDirty) {
                            val ny = r.data.optDouble("yaw", Double.NaN)
                            val np = r.data.optDouble("pitch", Double.NaN)
                            if (ny.isFinite()) baseYaw = ny
                            if (np.isFinite()) basePitch = np
                        }
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) {
                            onUnauthorized("登录已过期，请重新登录")
                            return@LaunchedEffect
                        } else {
                            val now = System.currentTimeMillis()
                            if (now - lastLookErrAt > 5000) {
                                lastLookErrAt = now
                                onError("视角控制失败：${r.message}")
                            }
                        }
                    }
                }
            }
        }
    }

    val controlMutex = remember(botId) { kotlinx.coroutines.sync.Mutex() }
    val pressedDirections = remember(botId) { mutableSetOf<String>() }
    fun sendControl(direction: String, state: Boolean) {
        if (state) pressedDirections.add(direction) else pressedDirections.remove(direction)
        BotControlScope.launch {
            withContext(NonCancellable) {
                controlMutex.lock()
                try {
                    when (val r = withContext(Dispatchers.IO) { BotManageApi.control(session.baseUrl, session.token, botId, direction, state) }) {
                        is ApiResult.Ok -> Unit
                        is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else onError("移动控制失败：${r.message}")
                    }
                } finally {
                    controlMutex.unlock()
                }
            }
        }
    }

    // 离开组合时兜底释放仍按下的方向键
    DisposableEffect(botId) {
        onDispose {
            val dirs = pressedDirections.toList()
            pressedDirections.clear()
            for (d in dirs) {
                BotControlScope.launch {
                    withContext(Dispatchers.IO) {
                        runCatching { BotManageApi.control(session.baseUrl, session.token, botId, d, false) }
                    }
                }
            }
        }
    }

    fun doJump() {
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.jump(session.baseUrl, session.token, botId) }) {
                is ApiResult.Ok -> onMessage("已跳跃")
                is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else onError("跳跃失败：${r.message}")
            }
        }
    }

    fun toggleSneak() {
        val next = !sneaking
        sneaking = next
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.sneak(session.baseUrl, session.token, botId, next) }) {
                is ApiResult.Ok -> onMessage(if (next) "已蹲下" else "已站起")
                is ApiResult.Err -> {
                    sneaking = !next
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else onError("蹲伏切换失败：${r.message}")
                }
            }
        }
    }

    fun applyJoyPos(px: Float, py: Float) {
        val w = joySize.width.toFloat()
        val h = joySize.height.toFloat()
        if (w <= 0f || h <= 0f) return
        var dx = ((px - w / 2f) / (w / 2f)).coerceIn(-1f, 1f)
        var dy = ((py - h / 2f) / (h / 2f)).coerceIn(-1f, 1f)
        val len = sqrt(dx * dx + dy * dy)
        if (len > 1f) {
            dx /= len
            dy /= len
        }
        val maxPx = minOf(w, h) * 0.28f
        knobX = dx * maxPx
        knobY = dy * maxPx
        baseYaw -= dx * 0.09
        basePitch = (basePitch + dy * 0.09).coerceIn(-Math.PI / 2, Math.PI / 2)
        pendingYaw = baseYaw
        pendingPitch = basePitch
        lookDirty = true
    }

    Column(Modifier.fillMaxWidth()) {
        Text("按住方向键移动，松开即停；右侧控制跳跃与蹲伏。", fontSize = 11.sp, color = VmColors.Muted)
        Spacer(Modifier.height(10.dp))

        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1.35f)) {
                InvDPad(onControl = { direction, state -> sendControl(direction, state) })
            }
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                InvActionBox(text = "跳跃", onClick = { doJump() }, modifier = Modifier.fillMaxWidth().height(58.dp))
                InvActionBox(
                    text = if (sneaking) "蹲伏中" else "蹲伏",
                    onClick = { toggleSneak() },
                    modifier = Modifier.fillMaxWidth().height(58.dp),
                    active = sneaking,
                )
            }
        }

        Spacer(Modifier.height(14.dp))
        ThinDivider()
        Spacer(Modifier.height(12.dp))

        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Box(
                modifier = Modifier
                    .size(132.dp)
                    .clip(CircleShape)
                    .background(VmColors.Track)
                    .border(2.dp, VmColors.Border, CircleShape)
                    .onSizeChanged { joySize = it }
                    .pointerInput(botId) {
                        detectDragGestures(
                            onDragStart = { pos -> applyJoyPos(pos.x, pos.y) },
                            onDrag = { change, _ ->
                                change.consume()
                                applyJoyPos(change.position.x, change.position.y)
                            },
                            onDragEnd = {
                                knobX = 0f
                                knobY = 0f
                                lookDirty = true
                            },
                            onDragCancel = {
                                knobX = 0f
                                knobY = 0f
                                lookDirty = true
                            },
                        )
                    },
                contentAlignment = Alignment.Center,
            ) {
                Box(
                    modifier = Modifier
                        .offset { IntOffset(knobX.roundToInt(), knobY.roundToInt()) }
                        .size(48.dp)
                        .clip(CircleShape)
                        .background(VmColors.Elev)
                        .border(2.dp, VmColors.Accent, CircleShape),
                    contentAlignment = Alignment.Center,
                ) {
                    Box(Modifier.size(10.dp).clip(CircleShape).background(VmColors.Accent))
                }
            }
            Column(Modifier.weight(1f).padding(start = 14.dp)) {
                Text("视角摇杆", fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                Spacer(Modifier.height(4.dp))
                Text("拖动圆球调整左右转头与抬头低头，松手自动回中（80ms 节流）。", fontSize = 12.sp, color = VmColors.Sec)
                Spacer(Modifier.height(6.dp))
                SmallTag(
                    java.lang.String.format(
                        java.util.Locale.US,
                        "yaw %.1f° · pitch %.1f°",
                        Math.toDegrees(baseYaw),
                        Math.toDegrees(basePitch),
                    )
                )
            }
        }
    }
}

@Composable
private fun InvDPad(onControl: (String, Boolean) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Spacer(Modifier.weight(1f))
            InvDirButton("▲", "forward", onControl, Modifier.weight(1f))
            Spacer(Modifier.weight(1f))
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            InvDirButton("◀", "left", onControl, Modifier.weight(1f))
            InvDirButton("▼", "back", onControl, Modifier.weight(1f))
            InvDirButton("▶", "right", onControl, Modifier.weight(1f))
        }
    }
}

@Composable
private fun InvDirButton(
    label: String,
    direction: String,
    onControl: (String, Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    var pressed by remember { mutableStateOf(false) }
    val shape = RoundedCornerShape(14.dp)
    Box(
        modifier = modifier
            .height(58.dp)
            .clip(shape)
            .background(if (pressed) VmColors.Accent else VmColors.Elev)
            .border(1.dp, if (pressed) VmColors.Accent else VmColors.Border, shape)
            .pointerInput(direction) {
                detectTapGestures(
                    onPress = {
                        pressed = true
                        onControl(direction, true)
                        try {
                            tryAwaitRelease()
                        } finally {
                            pressed = false
                            onControl(direction, false)
                        }
                    },
                )
            },
        contentAlignment = Alignment.Center,
    ) {
        Text(label, fontSize = 20.sp, fontWeight = FontWeight.Bold, color = if (pressed) VmColors.White else VmColors.Ink)
    }
}

@Composable
private fun InvActionBox(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    active: Boolean = false,
) {
    val shape = RoundedCornerShape(14.dp)
    Box(
        modifier = modifier
            .clip(shape)
            .background(if (active) VmColors.Accent else VmColors.Elev)
            .border(1.dp, if (active) VmColors.Accent else VmColors.Border, shape)
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(text, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = if (active) VmColors.White else VmColors.Ink)
    }
}

/* ───────────────────────── 附近箱子（ContainerPanel） ───────────────────────── */

private fun invBlockNameZh(name: String): String {
    val n = name.substringAfter(':').ifBlank { name }
    return when {
        n == "chest" -> "箱子"
        n == "trapped_chest" -> "陷阱箱"
        n == "barrel" -> "木桶"
        n == "ender_chest" -> "末影箱"
        n == "hopper" -> "漏斗"
        n == "dispenser" -> "发射器"
        n == "dropper" -> "投掷器"
        n.contains("shulker") -> "潜影盒"
        else -> n
    }
}

/** v0.4.0 C4：容器窗口栈的一层（返回上一层时恢复 id / block / slots / 坐标）。 */
private data class ContainerWin(
    val id: String,
    val block: String,
    val slots: Int,
    val coord: Triple<Int, Int, Int>?,
)

@Composable
private fun InvContainerPanel(
    session: Session,
    item: MfBotItem,
    onUnauthorized: (String) -> Unit,
    onMessage: (String) -> Unit,
    onError: (String) -> Unit,
) {
    val botId = item.botId
    val scope = rememberCoroutineScope()
    var containers by remember(botId) { mutableStateOf<List<BotContainerBlock>>(emptyList()) }
    var scanned by remember(botId) { mutableStateOf(false) }
    var scanning by remember(botId) { mutableStateOf(false) }
    var busy by remember(botId) { mutableStateOf(false) }
    var activeId by remember(botId) { mutableStateOf<String?>(null) }
    var activeBlock by remember(botId) { mutableStateOf("") }
    var activeSlots by remember(botId) { mutableStateOf(0) }
    var activeCoord by remember(botId) { mutableStateOf<Triple<Int, Int, Int>?>(null) }
    var snapItems by remember(botId) { mutableStateOf<List<BotInventorySlot>>(emptyList()) }
    var snapLoading by remember(botId) { mutableStateOf(false) }
    var snapTick by remember(botId) { mutableStateOf(0) }
    var selectedSlot by remember(botId) { mutableStateOf<Int?>(null) }
    // v0.4.0 C4：容器窗口栈 + 「用方块打开」确认弹窗开关。
    val winStack = remember(botId) { mutableStateListOf<ContainerWin>() }
    var blockOpenConfirm by remember(botId) { mutableStateOf(false) }
    // 离开容器面板（切段/返回/切换实例）时自动关闭服务端窗口，避免残留窗口状态
    val latestActiveId by rememberUpdatedState(activeId)
    DisposableEffect(botId) {
        onDispose {
            val cid = latestActiveId
            if (!cid.isNullOrBlank()) {
                BotControlScope.launch {
                    withContext(Dispatchers.IO) {
                        runCatching { BotManageApi.closeContainer(session.baseUrl, session.token, botId, cid) }
                    }
                }
            }
        }
    }

    fun scan() {
        if (scanning) return
        scanning = true
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.scanContainers(session.baseUrl, session.token, botId, 300) }) {
                is ApiResult.Ok -> {
                    containers = r.data
                    scanned = true
                    onMessage(if (r.data.isEmpty()) "未发现容器方块" else "发现 ${r.data.size} 个容器")
                }
                is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else onError("扫描失败：${r.message}")
            }
            scanning = false
        }
    }

    fun openAt(c: BotContainerBlock) {
        if (busy) return
        busy = true
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.openContainer(session.baseUrl, session.token, botId, c.x, c.y, c.z) }) {
                is ApiResult.Ok -> {
                    val cid = r.data.str("container_id")
                    if (cid.isBlank()) {
                        onError("打开容器失败：${r.data.str("error").ifBlank { "未返回容器 ID" }}")
                    } else {
                        // C4：已有窗口时打开新容器 = 嵌套打开 → 把当前窗口压栈（返回上一层用）。
                        val prevId = activeId
                        if (prevId != null && activeCoord != Triple(c.x, c.y, c.z)) {
                            winStack.add(ContainerWin(prevId, activeBlock, activeSlots, activeCoord))
                        }
                        activeId = cid
                        activeBlock = r.data.str("block_name").ifBlank { c.name }
                        activeSlots = r.data.optInt("slot_count")
                        val posObj = r.data.optJSONObject("position")
                        val actualX = posObj?.optInt("x", c.x) ?: c.x
                        val actualY = posObj?.optInt("y", c.y) ?: c.y
                        val actualZ = posObj?.optInt("z", c.z) ?: c.z
                        activeCoord = Triple(actualX, actualY, actualZ)
                        snapItems = emptyList()
                        selectedSlot = null
                        snapTick += 1
                        if (r.data.optBoolean("fallback_used", false)) {
                            onMessage("目标位置无容器，已打开附近容器：${invBlockNameZh(activeBlock)} ($actualX,$actualY,$actualZ)")
                        } else {
                            onMessage("已打开容器：${invBlockNameZh(activeBlock)}")
                        }
                    }
                }
                is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else onError("打开容器失败：${r.message}")
            }
            busy = false
        }
    }

    LaunchedEffect(botId, activeId, snapTick) {
        val cid = activeId ?: return@LaunchedEffect
        snapLoading = true
        when (val r = withContext(Dispatchers.IO) { BotManageApi.containerSnapshot(session.baseUrl, session.token, botId, cid) }) {
            is ApiResult.Ok -> {
                snapItems = r.data.items
                if (r.data.slotCount > 0) activeSlots = r.data.slotCount
                if (r.data.blockName.isNotBlank()) activeBlock = r.data.blockName
            }
            is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else onError("读取容器失败：${r.message}")
        }
        snapLoading = false
    }

    fun clickSlot(slot: Int, mouseButton: Int, mode: Int = 0) {
        if (busy) return
        val cid = activeId ?: return
        busy = true
        scope.launch {
            when (val r = withContext(Dispatchers.IO) {
                BotManageApi.inventoryClick(session.baseUrl, session.token, botId, "container", slot, mouseButton, cid, mode)
            }) {
                is ApiResult.Ok -> {
                    val newCid = r.data.str("new_container_id")
                    if (newCid.isNotBlank()) {
                        // 快捷潜影盒等场景：点击后服务器弹出新窗口，切换并压栈旧窗口
                        val prevId = activeId
                        if (prevId != null) {
                            winStack.add(ContainerWin(prevId, activeBlock, activeSlots, activeCoord))
                        }
                        activeId = newCid
                        activeBlock = "容器"
                        activeSlots = 27
                        snapItems = emptyList()
                        snapTick += 1
                        onMessage("已切换到新打开的容器")
                    } else {
                        val holding = r.data.optBoolean("holding", false)
                        val actionText = when {
                            mode == 1 -> "已快速转移槽位 ${slot + 1}"
                            mouseButton == 0 -> "已点击槽位 ${slot + 1}"
                            else -> "已右键半组：槽位 ${slot + 1}"
                        }
                        onMessage(if (holding) "$actionText（光标上有物品）" else actionText)
                    }
                    selectedSlot = null
                    snapTick += 1
                }
                is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else onError("窗口点击失败：${r.message}")
            }
            busy = false
        }
    }

    fun closeActive() {
        if (busy) return
        val cid = activeId ?: return
        busy = true
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.closeContainer(session.baseUrl, session.token, botId, cid) }) {
                is ApiResult.Ok -> {
                    activeId = null
                    activeBlock = ""
                    activeSlots = 0
                    activeCoord = null
                    snapItems = emptyList()
                    selectedSlot = null
                    winStack.clear()
                    onMessage("已关闭容器")
                }
                is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else onError("关闭容器失败：${r.message}")
            }
            busy = false
        }
    }

    // v0.4.0 C4：返回上一层 —— 关闭当前窗口 → 恢复栈顶窗口信息 → snapTick 让快照重新拉。
    fun goBackLevel() {
        val cid = activeId ?: return
        if (winStack.isEmpty() || busy) return
        busy = true
        scope.launch {
            when (val r = withContext(Dispatchers.IO) {
                BotManageApi.closeContainer(session.baseUrl, session.token, botId, cid)
            }) {
                is ApiResult.Ok -> {
                    val prev = winStack.removeAt(winStack.lastIndex)
                    activeId = prev.id
                    activeBlock = prev.block
                    activeSlots = prev.slots
                    activeCoord = prev.coord
                    snapItems = emptyList()
                    selectedSlot = null
                    snapTick += 1
                    onMessage("已返回上一层容器")
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else onError("返回上层失败：${r.message}")
                }
            }
            busy = false
        }
    }

    // v0.4.0 C4：右键容器方块打开（activate-block）。
    fun activateBlockAtActive() {
        val coord = activeCoord ?: return
        if (busy) return
        busy = true
        scope.launch {
            when (val r = withContext(Dispatchers.IO) {
                BotManageApi.inventoryActivateBlock(session.baseUrl, session.token, botId, coord.first, coord.second, coord.third)
            }) {
                is ApiResult.Ok -> {
                    val res = r.data.optJSONObject("result")
                    val newId = res?.optString("new_container_id").orEmpty()
                        .ifBlank { r.data.optString("new_container_id") }
                    if (newId.isNotBlank()) {
                        val prevId = activeId
                        if (prevId != null) winStack.add(ContainerWin(prevId, activeBlock, activeSlots, activeCoord))
                        activeId = newId
                        activeBlock = res?.optString("block_name")?.ifBlank { "容器" } ?: "容器"
                        activeSlots = res?.optInt("slot_count", 0)?.takeIf { it > 0 } ?: 27
                        activeCoord = coord
                        snapItems = emptyList()
                        selectedSlot = null
                        snapTick += 1
                        onMessage("已用方块打开新容器")
                    } else {
                        onMessage("已右键方块（activate-block）")
                    }
                }
                is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else onError("用方块打开失败：${r.message}")
            }
            busy = false
        }
    }

    Column(Modifier.fillMaxWidth()) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text("附近容器", fontSize = 14.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, modifier = Modifier.weight(1f))
            PillButton(
                text = if (scanning) "扫描中…" else "扫描容器",
                onClick = { scan() },
                bg = VmColors.Accent,
                fg = VmColors.White,
                enabled = !scanning,
                fontSize = 12,
                verticalPadding = 8.dp,
            )
        }
        Spacer(Modifier.height(8.dp))

        val cid = activeId
        if (cid != null) {
            VmCard(padding = 12.dp, corner = 18.dp, borderColor = VmColors.Success.copy(alpha = 0.4f), modifier = Modifier.padding(bottom = 10.dp)) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        "${invBlockNameZh(activeBlock)} · ${if (activeSlots > 0) activeSlots else 27} 格",
                        fontSize = 14.sp,
                        fontWeight = FontWeight.Bold,
                        color = VmColors.Ink,
                        modifier = Modifier.weight(1f),
                    )
                    if (winStack.isNotEmpty()) {
                        OutlinedPillButton("返回上层", onClick = { goBackLevel() }, enabled = !busy, fontSize = 11)
                        Spacer(Modifier.width(4.dp))
                    }
                    OutlinedPillButton(if (snapLoading) "读取中…" else "刷新", onClick = { snapTick += 1 }, enabled = !snapLoading, fontSize = 11)
                    Spacer(Modifier.width(6.dp))
                    SoftPillButton("关闭", onClick = { closeActive() }, fg = VmColors.Warning, bg = VmColors.WarningBg, enabled = !busy, fontSize = 11)
                }
                Row(Modifier.fillMaxWidth().padding(top = 2.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text("点选拿/放，长按槽位用方块打开", fontSize = 10.sp, color = VmColors.Muted, modifier = Modifier.weight(1f))
                    Text(
                        "用方块打开",
                        fontSize = 11.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = if (!busy && activeCoord != null) VmColors.AccentDeep else VmColors.Muted,
                        modifier = Modifier
                            .clip(RoundedCornerShape(8.dp))
                            .clickable(enabled = !busy && activeCoord != null) { blockOpenConfirm = true }
                            .padding(horizontal = 6.dp, vertical = 2.dp),
                    )
                }
                val total = (if (activeSlots > 0) activeSlots else 27).coerceIn(1, 54)
                val map = snapItems.associateBy { it.slot }
                var rowIndex = 0
                while (rowIndex * 9 < total) {
                    Row(Modifier.fillMaxWidth().padding(bottom = 3.dp), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                        for (col in 0 until 9) {
                            val idx = rowIndex * 9 + col
                            if (idx < total) {
                                InvSlotCell(
                                    slot = map[idx],
                                    selected = selectedSlot == idx,
                                    moving = false,
                                    corner = null,
                                    onClick = { selectedSlot = idx },
                                    onLongClick = { blockOpenConfirm = true },
                                    modifier = Modifier.weight(1f),
                                )
                            } else {
                                Spacer(Modifier.weight(1f))
                            }
                        }
                    }
                    rowIndex += 1
                }
                val sel = selectedSlot
                if (sel != null) {
                    val s = map[sel]
                    Spacer(Modifier.height(6.dp))
                    Text(
                        "槽位 ${sel + 1}：${if (s != null) invSlotName(s) + " ×${s.count}" else "空槽"}",
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = VmColors.Ink,
                    )
                    Spacer(Modifier.height(6.dp))
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        PillButton("左键拿/放", onClick = { clickSlot(sel, 0) }, modifier = Modifier.weight(1f), bg = VmColors.Ink, fg = VmColors.White, enabled = !busy, fontSize = 12)
                        SoftPillButton("右键半组", onClick = { clickSlot(sel, 1) }, modifier = Modifier.weight(1f), fg = VmColors.AccentDeep, bg = VmColors.AccentSoft, enabled = !busy, fontSize = 12)
                        SoftPillButton("快速转移", onClick = { clickSlot(sel, 0, 1) }, modifier = Modifier.weight(1f), fg = VmColors.Info, bg = VmColors.InfoBg, enabled = !busy, fontSize = 12)
                        OutlinedPillButton("取消", onClick = { selectedSlot = null }, fontSize = 12)
                    }
                }
            }
        }

        if (!scanned) {
            VmCard(padding = 12.dp) {
                EmptyView("尚未扫描附近容器", hint = "点击上方「扫描容器」查找附近的箱子、木桶和潜影盒")
            }
        } else if (containers.isEmpty()) {
            VmCard(padding = 12.dp) {
                EmptyView("范围内未发现容器方块")
            }
        } else {
            VmCard(padding = 6.dp, corner = 18.dp) {
                containers.forEachIndexed { idx, c ->
                    val isActive = activeCoord == Triple(c.x, c.y, c.z)
                    Row(
                        Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text(invBlockNameZh(c.name), fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                            val p = item.position
                            val distText = if (p != null) {
                                val dx = c.x - p.x
                                val dy = c.y - p.y
                                val dz = c.z - p.z
                                java.lang.String.format(java.util.Locale.US, " · %.1f 米", sqrt(dx * dx + dy * dy + dz * dz))
                            } else ""
                            Text("(${c.x}, ${c.y}, ${c.z})$distText", fontSize = 11.sp, color = VmColors.Muted)
                        }
                        if (isActive) {
                            StatusChip("已打开", VmColors.Success, VmColors.SuccessBg)
                        } else {
                            SoftPillButton("前往打开", onClick = { openAt(c) }, enabled = !busy, fontSize = 12)
                        }
                    }
                    if (idx < containers.lastIndex) ThinDivider(Modifier.padding(horizontal = 8.dp))
                }
            }
        }
    }

    if (blockOpenConfirm) {
        val c = activeCoord
        AlertDialog(
            onDismissRequest = { blockOpenConfirm = false },
            title = { Text("用方块打开") },
            text = {
                Text(
                    if (c != null) "对当前容器方块 (${c.first}, ${c.second}, ${c.third}) 右键使用（activate-block）？"
                    else "当前没有可用的容器坐标",
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    blockOpenConfirm = false
                    if (c != null) activateBlockAtActive()
                }) { Text("用方块打开", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold) }
            },
            dismissButton = { TextButton(onClick = { blockOpenConfirm = false }) { Text("取消") } },
        )
    }
}
