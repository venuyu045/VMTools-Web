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
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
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
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlin.math.sqrt

/**
 * v0.3.0 · 背包 tab（MF 独有）：
 * - 46 槽背包网格：0-8 快捷栏 / 9-35 主背包 / 36-39 护甲 / 40 副手 / 41-45 合成
 * - 点槽 → 物品详情 + 设为手持 / 使用 / 丢 1 个 / 丢整组 / 移动（选目标槽）
 * - MoveControlPad：四向键 press-hold、跳、蹲、视角摇杆
 * - ContainerPanel：扫描容器 → 前往打开 → 快照格子 → 点击槽位 → 关闭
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
    if (item.botEngine.isNotBlank() && !item.botEngine.equals("mineflayer", ignoreCase = true)) {
        InvNotice("该功能仅 Mineflayer 支持", modifier)
        return
    }

    val botId = item.botId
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

    // 统一动作执行：成功后提示 + 刷新背包。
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

    // 点槽：移动模式下选目标槽（空槽也可作目标）；普通模式打开物品详情。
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

    Column(modifier.fillMaxWidth()) {
        // ── 顶部：标题 + 刷新 ──
        Row(
            Modifier.fillMaxWidth().padding(top = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("背包（46 槽）", fontSize = 16.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, modifier = Modifier.weight(1f))
            PillButton(
                text = if (loading) "刷新中…" else "刷新",
                onClick = { refreshTick += 1 },
                modifier = Modifier.heightIn(min = 44.dp),
                enabled = !loading,
                fontSize = 12,
            )
        }
        if (loadErr != null) {
            InvBanner("加载背包失败：$loadErr", danger = true)
        }
        val m0 = msg
        if (!m0.isNullOrBlank()) InvBanner(m0, danger = false)
        if (!err.isNullOrBlank()) InvBanner("操作失败：$err", danger = true)

        when {
            snapshot == null && loading -> LoadingView()
            snapshot == null && loadErr != null -> ErrorView(loadErr ?: "加载失败", onRetry = { refreshTick += 1 })
            snapshot != null -> {
                val snap = snapshot ?: return@Column
                Text(
                    "共 ${snap.totalItems} 件物品 · 空位 ${snap.emptySlots} 个 · 手持：快捷栏 ${snap.selectedHotbar + 1}",
                    fontSize = 12.sp, color = VmColors.Muted,
                    modifier = Modifier.padding(top = 4.dp, bottom = 4.dp),
                )
                if (moveFrom != null) {
                    InvBanner("移动模式：当前从槽位 ${moveFrom} 出发，点击目标槽位完成移动（再点原槽位取消）", danger = false)
                }
                InvInventoryGrid(
                    snapshot = snap,
                    slotMap = slotMap,
                    detailSlotIndex = detailSlotIndex,
                    moveFrom = moveFrom,
                    onSlotClick = onSlotClick,
                )
                val ds = detailSlotIndex?.let { slotMap[it] }
                if (ds != null) {
                    InvDetailCard(
                        slot = ds,
                        busy = busy,
                        onClose = { detailSlotIndex = null },
                        onSelectHotbar = {
                            doAction("已设为手持：快捷栏 ${ds.slot + 1}") {
                                BotManageApi.inventorySelectHotbar(session.baseUrl, session.token, botId, ds.slot)
                            }
                        },
                        onUse = {
                            doAction("已使用：${invSlotName(ds)}") {
                                BotManageApi.inventoryUse(session.baseUrl, session.token, botId, ds.itemId, ds.slot)
                            }
                        },
                        onDropOne = { confirmDrop = ds to 1 },
                        onDropStack = { confirmDrop = ds to ds.count },
                        onMove = {
                            moveFrom = ds.slot
                            detailSlotIndex = null
                            msg = "已选择「${invSlotName(ds)}」，请点击目标槽位完成移动（再点原槽位取消）"
                        },
                    )
                }
            }
        }

        // ── 移动控制 ──
        InvDivider()
        InvSectionHeader("移动控制")
        InvMoveControlPad(
            session = session,
            botId = botId,
            onUnauthorized = onUnauthorized,
            onMessage = { msg = it },
            onError = { err = it },
        )

        // ── 附加箱子 ──
        InvDivider()
        InvSectionHeader("附加箱子")
        InvContainerPanel(
            session = session,
            item = item,
            onUnauthorized = onUnauthorized,
            onMessage = { msg = it },
            onError = { err = it },
        )
    }

    // 丢弃二次确认（丢 1 个 / 丢整组）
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

/* ───────────────────────── 通用小组件（本文件私有） ───────────────────────── */

@Composable
private fun InvNotice(text: String, modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().padding(vertical = 24.dp), contentAlignment = Alignment.Center) {
        Text(text, fontSize = 14.sp, color = VmColors.Muted, textAlign = TextAlign.Center)
    }
}

@Composable
private fun InvBanner(text: String, danger: Boolean) {
    Box(
        Modifier.fillMaxWidth().padding(top = 4.dp).clip(RoundedCornerShape(10.dp))
            .background(if (danger) VmColors.DangerBg else VmColors.SuccessBg).padding(8.dp),
    ) {
        Text(text, fontSize = 12.sp, color = if (danger) VmColors.Danger else VmColors.Success)
    }
}

@Composable
private fun InvDivider() {
    Box(Modifier.fillMaxWidth().padding(top = 12.dp).height(1.dp).background(VmColors.Border))
}

@Composable
private fun InvSectionHeader(text: String) {
    Text(text, fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, modifier = Modifier.padding(top = 10.dp, bottom = 4.dp))
}

/* ───────────────────────── 46 槽背包网格 ───────────────────────── */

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
    val n = s.itemNameZh.ifBlank { s.displayName }.ifBlank { s.itemId.substringAfter(':').replace('_', ' ') }
    return n.ifBlank { "未知物品" }
}

private fun invShortName(s: BotInventorySlot): String {
    val n = invSlotName(s).trim()
    return if (n.length > 4) n.take(4) else n
}

/** 单个槽位格：高 44dp（满足触控高度），数量角标右下，快捷栏序号左上。 */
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
        else -> VmColors.Border
    }
    val bg = when {
        moving -> VmColors.WarningBg
        selected -> VmColors.AccentSoft
        slot != null -> VmColors.Card
        else -> VmColors.Elev
    }
    Box(
        modifier = modifier
            .height(44.dp)
            .clip(shape)
            .background(bg)
            .border(if (selected || moving) 2.dp else 1.dp, borderColor, shape)
            .combinedClickable(onClick = onClick, onLongClick = onLongClick)
            .padding(1.dp),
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
                    color = VmColors.Ink,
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
        // 主背包 9-35（3 行 × 9 列）
        Text("主背包", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 2.dp, bottom = 2.dp))
        for (row in 0 until 3) {
            Row(
                Modifier.fillMaxWidth().padding(bottom = 2.dp),
                horizontalArrangement = Arrangement.spacedBy(2.dp),
            ) {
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

        // 快捷栏 0-8（高亮当前手持）
        Text(
            "快捷栏（高亮 = 当前手持，快捷栏 ${snapshot.selectedHotbar + 1}）",
            fontSize = 12.sp, color = VmColors.Muted,
            modifier = Modifier.padding(top = 4.dp, bottom = 2.dp),
        )
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(2.dp)) {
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

        // 护甲 36-39 + 副手 40
        Text("护甲 / 副手", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 6.dp, bottom = 2.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(2.dp)) {
            val armorLabels = listOf("头", "胸", "腿", "脚", "副")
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

        // 合成 41-44 + 输出 45
        Text("合成", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 6.dp, bottom = 2.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(2.dp)) {
            for (idx in 41..45) {
                InvSlotCell(
                    slot = slotMap[idx],
                    selected = detailSlotIndex == idx,
                    moving = moveFrom == idx,
                    corner = if (idx == 45) "输" else "${idx - 40}",
                    onClick = { onSlotClick(idx) },
                    modifier = Modifier.weight(1f),
                )
            }
        }
    }
}

/** 物品详情卡：名称/ID/数量/槽位/最大堆叠/耐久/附魔/lore + 操作按钮。 */
@Composable
private fun InvDetailCard(
    slot: BotInventorySlot,
    busy: Boolean,
    onClose: () -> Unit,
    onSelectHotbar: () -> Unit,
    onUse: () -> Unit,
    onDropOne: () -> Unit,
    onDropStack: () -> Unit,
    onMove: () -> Unit,
) {
    val shape = RoundedCornerShape(14.dp)
    Column(
        Modifier.fillMaxWidth().padding(top = 8.dp).clip(shape)
            .background(VmColors.Card).border(1.dp, VmColors.Accent.copy(alpha = 0.55f), shape).padding(12.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(invSlotName(slot), fontSize = 16.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                if (!slot.customName.isNullOrBlank()) {
                    Text("命名：${slot.customName}", fontSize = 12.sp, color = VmColors.Warning)
                }
                Text("ID：${slot.itemId}", fontSize = 11.sp, color = VmColors.Muted)
            }
            TextButton(onClick = onClose) { Text("关闭") }
        }
        InfoRow("数量", "${slot.count} / 最大堆叠 ${slot.maxStack}")
        InfoRow("槽位", invSlotLabel(slot.slot))
        if (slot.durability != null && (slot.maxDurability ?: 0) > 0) {
            InfoRow("耐久", "${slot.durability} / ${slot.maxDurability}")
        }
        if (slot.enchantments.isNotEmpty()) {
            InfoRow("附魔", slot.enchantments.joinToString("、"))
        }
        if (slot.lore.isNotEmpty()) {
            Text("描述", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 4.dp))
            slot.lore.forEach { line -> Text("· $line", fontSize = 12.sp, color = VmColors.Sec) }
        }
        Spacer(Modifier.height(6.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            if (slot.slot in 0..8) {
                PillButton("设为手持", onClick = onSelectHotbar, modifier = Modifier.weight(1f).heightIn(min = 44.dp), enabled = !busy, fontSize = 13)
            }
            PillButton("使用", onClick = onUse, modifier = Modifier.weight(1f).heightIn(min = 44.dp), enabled = !busy, fontSize = 13, bg = VmColors.Sec)
        }
        Spacer(Modifier.height(6.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            PillButton("丢 1 个", onClick = onDropOne, modifier = Modifier.weight(1f).heightIn(min = 44.dp), enabled = !busy, fontSize = 13, bg = VmColors.Warning)
            PillButton("丢整组", onClick = onDropStack, modifier = Modifier.weight(1f).heightIn(min = 44.dp), enabled = !busy, fontSize = 13, bg = VmColors.Danger)
        }
        Spacer(Modifier.height(6.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            PillButton("移动物品（选目标槽）", onClick = onMove, modifier = Modifier.weight(1f).heightIn(min = 44.dp), enabled = !busy, fontSize = 13)
        }
    }
}

/* ───────────────────────── 移动控制（MoveControlPad） ───────────────────────── */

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
    var lastLookErrAt by remember { mutableStateOf(0L) }

    // 视角基准：进入时 getBotState 拿 yaw/pitch。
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

    // 视角 look 节流：每 80ms 发一次最新目标（同网页 setInterval 80ms 的口径）。
    LaunchedEffect(botId) {
        while (isActive) {
            delay(80)
            if (lookDirty) {
                lookDirty = false
                val y = pendingYaw
                val p = pendingPitch
                when (val r = withContext(Dispatchers.IO) { BotManageApi.look(session.baseUrl, session.token, botId, y, p) }) {
                    is ApiResult.Ok -> {
                        val ny = r.data.optDouble("yaw", Double.NaN)
                        val np = r.data.optDouble("pitch", Double.NaN)
                        if (!ny.isNaN()) baseYaw = ny
                        if (!np.isNaN()) basePitch = np
                    }
                    is ApiResult.Err -> {
                        if (r.code == 401) {
                            onUnauthorized("登录已过期，请重新登录")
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

    fun sendControl(direction: String, state: Boolean) {
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.control(session.baseUrl, session.token, botId, direction, state) }) {
                is ApiResult.Ok -> Unit
                is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else onError("移动控制失败：${r.message}")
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

    Column(Modifier.fillMaxWidth()) {
        Text("按住方向键持续移动，松开即停；点「跳」跳跃，点「蹲」切换蹲伏。", fontSize = 11.sp, color = VmColors.Muted)

        Row(Modifier.fillMaxWidth().padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            // 十字方向键：pointerInput + detectTapGestures onPress { tryAwaitRelease() } 实现 press-hold
            Column(Modifier.weight(1f)) {
                InvDPad(onControl = { direction, state -> sendControl(direction, state) })
            }
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                InvActionBox(text = "跳", onClick = { doJump() }, modifier = Modifier.fillMaxWidth().height(56.dp))
                InvActionBox(
                    text = if (sneaking) "蹲（已蹲下）" else "蹲",
                    onClick = { toggleSneak() },
                    modifier = Modifier.fillMaxWidth().height(56.dp),
                    active = sneaking,
                )
            }
        }

        // 视角摇杆：拖动 → 累计 yaw/pitch → 80ms 节流 look
        Row(Modifier.fillMaxWidth().padding(top = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(
                modifier = Modifier
                    .size(120.dp)
                    .clip(RoundedCornerShape(60.dp))
                    .background(VmColors.Elev)
                    .border(1.dp, VmColors.Border, RoundedCornerShape(60.dp))
                    .onSizeChanged { joySize = it }
                    .pointerInput(botId) {
                        detectDragGestures(
                            onDragStart = { pos ->
                                val w = joySize.width.toFloat()
                                val h = joySize.height.toFloat()
                                if (w > 0f && h > 0f) {
                                    var dx = ((pos.x - w / 2f) / (w / 2f)).coerceIn(-1f, 1f)
                                    var dy = ((pos.y - h / 2f) / (h / 2f)).coerceIn(-1f, 1f)
                                    val len = sqrt(dx * dx + dy * dy)
                                    if (len > 1f) {
                                        dx /= len
                                        dy /= len
                                    }
                                    baseYaw -= dx * 0.09
                                    basePitch = (basePitch + dy * 0.09).coerceIn(-Math.PI / 2, Math.PI / 2)
                                    pendingYaw = baseYaw
                                    pendingPitch = basePitch
                                    lookDirty = true
                                }
                            },
                            onDrag = { change, _ ->
                                change.consume()
                                val pos = change.position
                                val w = joySize.width.toFloat()
                                val h = joySize.height.toFloat()
                                if (w > 0f && h > 0f) {
                                    var dx = ((pos.x - w / 2f) / (w / 2f)).coerceIn(-1f, 1f)
                                    var dy = ((pos.y - h / 2f) / (h / 2f)).coerceIn(-1f, 1f)
                                    val len = sqrt(dx * dx + dy * dy)
                                    if (len > 1f) {
                                        dx /= len
                                        dy /= len
                                    }
                                    baseYaw -= dx * 0.09
                                    basePitch = (basePitch + dy * 0.09).coerceIn(-Math.PI / 2, Math.PI / 2)
                                    pendingYaw = baseYaw
                                    pendingPitch = basePitch
                                    lookDirty = true
                                }
                            },
                            onDragEnd = { lookDirty = true },
                            onDragCancel = { lookDirty = true },
                        )
                    },
                contentAlignment = Alignment.Center,
            ) {
                Text("视角\n摇杆", fontSize = 12.sp, color = VmColors.Muted, textAlign = TextAlign.Center)
            }
            Column(Modifier.weight(1f).padding(start = 10.dp)) {
                Text("视角摇杆", fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                Text("按住摇杆拖动：左右转头、上下抬头/低头（80ms 节流发送 look）", fontSize = 11.sp, color = VmColors.Muted)
                Text("当前基准 yaw=${"%.1f".format(baseYaw)}° pitch=${"%.1f".format(Math.toDegrees(basePitch))}°", fontSize = 10.sp, color = VmColors.Muted)
            }
        }
    }
}

@Composable
private fun InvDPad(onControl: (String, Boolean) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            Spacer(Modifier.weight(1f))
            InvDirButton("▲", "forward", onControl, Modifier.weight(1f))
            Spacer(Modifier.weight(1f))
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            InvDirButton("◀", "left", onControl, Modifier.weight(1f))
            InvDirButton("▼", "back", onControl, Modifier.weight(1f))
            InvDirButton("▶", "right", onControl, Modifier.weight(1f))
        }
    }
}

/** 方向键：按下 → control(direction, true)，松手/取消 → tryAwaitRelease 的 finally → control(direction, false)。 */
@Composable
private fun InvDirButton(
    label: String,
    direction: String,
    onControl: (String, Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    var pressed by remember { mutableStateOf(false) }
    val shape = RoundedCornerShape(12.dp)
    Box(
        modifier = modifier
            .height(56.dp)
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
    val shape = RoundedCornerShape(12.dp)
    Box(
        modifier = modifier
            .clip(shape)
            .background(if (active) VmColors.Accent else VmColors.Elev)
            .border(1.dp, if (active) VmColors.Accent else VmColors.Border, shape)
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(text, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, color = if (active) VmColors.White else VmColors.Ink)
    }
}

/* ───────────────────────── 附加箱子（ContainerPanel） ───────────────────────── */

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
                        activeCoord = Triple(c.x, c.y, c.z)
                        snapItems = emptyList()
                        selectedSlot = null
                        snapTick += 1
                        onMessage("已打开容器：${invBlockNameZh(activeBlock)}")
                    }
                }
                is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else onError("打开容器失败：${r.message}")
            }
            busy = false
        }
    }

    // 容器快照：activeId 或 snapTick 变化时重拉。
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

    fun clickSlot(slot: Int, mouseButton: Int) {
        val cid = activeId ?: return
        busy = true
        scope.launch {
            when (val r = withContext(Dispatchers.IO) {
                BotManageApi.inventoryClick(session.baseUrl, session.token, botId, "container", slot, mouseButton, cid)
            }) {
                is ApiResult.Ok -> {
                    // inventoryClick 返回 ApiResult<Unit>：结果由快照刷新体现。
                    onMessage(if (mouseButton == 0) "已点击槽位 ${slot + 1}" else "已右键槽位 ${slot + 1}")
                    selectedSlot = null
                    snapTick += 1
                }
                is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else onError("窗口点击失败：${r.message}")
            }
            busy = false
        }
    }

    fun closeActive() {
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
        if (busy || winStack.isEmpty()) return
        val cid = activeId ?: return
        busy = true
        scope.launch {
            when (val r = withContext(Dispatchers.IO) { BotManageApi.closeContainer(session.baseUrl, session.token, botId, cid) }) {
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
                is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else onError("返回上一层失败：${r.message}")
            }
            busy = false
        }
    }

    // v0.4.0 C4：用方块打开 —— 对 activeCoord 调 inventoryActivateBlock（右键方块）。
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
            Text("附加箱子", fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink, modifier = Modifier.weight(1f))
            PillButton(
                text = if (scanning) "扫描中…" else "扫描附近容器",
                onClick = { scan() },
                modifier = Modifier.heightIn(min = 44.dp),
                enabled = !scanning,
                fontSize = 12,
            )
        }
        if (!scanned) {
            Text("未扫描 / 范围内无容器", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 4.dp))
        } else if (containers.isEmpty()) {
            Text("未发现容器方块", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 4.dp))
        } else {
            containers.forEach { c ->
                val isActive = activeCoord == Triple(c.x, c.y, c.z)
                Row(
                    Modifier.fillMaxWidth().padding(top = 4.dp).clip(RoundedCornerShape(10.dp))
                        .background(if (isActive) VmColors.SuccessBg else VmColors.Elev)
                        .border(1.dp, if (isActive) VmColors.Success else VmColors.Border, RoundedCornerShape(10.dp))
                        .padding(horizontal = 8.dp, vertical = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(invBlockNameZh(c.name), fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                        val p = item.position
                        val distText = if (p != null) {
                            val dx = c.x - p.x
                            val dy = c.y - p.y
                            val dz = c.z - p.z
                            " · %.1f 米".format(sqrt(dx * dx + dy * dy + dz * dz))
                        } else ""
                        Text("(${c.x}, ${c.y}, ${c.z})$distText", fontSize = 11.sp, color = VmColors.Muted)
                    }
                    PillButton(
                        text = if (isActive) "已打开" else "前往",
                        onClick = { openAt(c) },
                        modifier = Modifier.heightIn(min = 44.dp),
                        enabled = !busy,
                        fontSize = 12,
                    )
                }
            }
        }

        val cid = activeId
        if (cid != null) {
            Spacer(Modifier.height(6.dp))
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text(
                    "容器：${invBlockNameZh(activeBlock)} · ${if (activeSlots > 0) activeSlots else 27} 格",
                    fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink, modifier = Modifier.weight(1f),
                )
                if (winStack.isNotEmpty()) {
                    PillButton(
                        text = "返回上一层",
                        onClick = { goBackLevel() },
                        modifier = Modifier.heightIn(min = 44.dp),
                        enabled = !busy,
                        fontSize = 12,
                    )
                    Spacer(Modifier.width(4.dp))
                }
                PillButton(
                    text = if (snapLoading) "读取中…" else "刷新",
                    onClick = { snapTick += 1 },
                    modifier = Modifier.heightIn(min = 44.dp),
                    enabled = !snapLoading,
                    fontSize = 12,
                )
                Spacer(Modifier.width(4.dp))
                PillButton(
                    text = "关闭",
                    onClick = { closeActive() },
                    modifier = Modifier.heightIn(min = 44.dp),
                    enabled = !busy,
                    fontSize = 12,
                    bg = VmColors.Warning,
                )
            }
            Text("点击槽位 = 左键拿/放整组；先点「右键半组」再点槽位 = 右键拿/放半组", fontSize = 10.sp, color = VmColors.Muted)
            Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                Text("长按槽位可「用方块打开」（右键方块）", fontSize = 10.sp, color = VmColors.Muted, modifier = Modifier.weight(1f))
                PillButton(
                    text = "用方块打开",
                    onClick = { blockOpenConfirm = true },
                    modifier = Modifier.heightIn(min = 44.dp),
                    enabled = !busy && activeCoord != null,
                    fontSize = 12,
                )
            }
            val total = (if (activeSlots > 0) activeSlots else 27).coerceIn(1, 54)
            val map = snapItems.associateBy { it.slot }
            var rowIndex = 0
            while (rowIndex * 9 < total) {
                Row(Modifier.fillMaxWidth().padding(top = 2.dp), horizontalArrangement = Arrangement.spacedBy(2.dp)) {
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
                Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        "槽位 ${sel + 1}：${if (s != null) invSlotName(s) + " ×${s.count}" else "空"}",
                        fontSize = 12.sp, color = VmColors.Ink, modifier = Modifier.weight(1f),
                    )
                    PillButton("左键拿/放", onClick = { clickSlot(sel, 0) }, modifier = Modifier.heightIn(min = 44.dp), enabled = !busy, fontSize = 12)
                    Spacer(Modifier.width(4.dp))
                    PillButton("右键半组", onClick = { clickSlot(sel, 1) }, modifier = Modifier.heightIn(min = 44.dp), enabled = !busy, fontSize = 12, bg = VmColors.Sec)
                    Spacer(Modifier.width(4.dp))
                    PillButton("取消", onClick = { selectedSlot = null }, modifier = Modifier.heightIn(min = 44.dp), enabled = true, fontSize = 12, bg = VmColors.Muted)
                }
            }
        } else {
            Text("未打开容器 · 从上方列表「前往」打开", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 6.dp))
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
                }) { Text("用方块打开") }
            },
            dismissButton = { TextButton(onClick = { blockOpenConfirm = false }) { Text("取消") } },
        )
    }
}
