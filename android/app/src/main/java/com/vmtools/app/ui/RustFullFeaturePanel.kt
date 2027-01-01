package com.vmtools.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.RustBoatScanResult
import com.vmtools.app.data.RustBotApi
import com.vmtools.app.data.RustFollowStatus
import com.vmtools.app.data.RustMemoryInfo
import com.vmtools.app.data.RustPrinterStatus
import com.vmtools.app.data.RustServuxStatus
import com.vmtools.app.data.RustSwarmBotItem
import com.vmtools.app.data.RustTimeStatus
import com.vmtools.app.data.RustVillagerItem
import com.vmtools.app.data.RustVillagerTradeState
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.util.Locale

/**
 * Rust 全功能 Bot（`rust_afk`）实时状态与控制面板。
 *
 * 采用折叠式卡片分组（默认展开「内存与集群」，其余按需展开），全部按钮均真实经由
 * `RustBotApi` -> `POST /api/app/bots/{instance_id}/rpc` 调用后端代理接口。
 */
@Composable
fun RustFullFeaturePanel(
    session: Session,
    item: MfBotItem,
    onUnauthorized: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val instanceId = item.instanceId
    val scope = rememberCoroutineScope()

    var busy by remember(instanceId) { mutableStateOf(false) }
    var noticeText by remember(instanceId) { mutableStateOf<String?>(null) }
    var noticeTone by remember(instanceId) { mutableStateOf(NoticeTone.Info) }

    // 折叠展开状态（默认仅展开「内存与集群」，保证手机端整洁不杂乱）
    var expandSwarm by remember(instanceId) { mutableStateOf(true) }
    var expandMove by remember(instanceId) { mutableStateOf(false) }
    var expandBoat by remember(instanceId) { mutableStateOf(false) }
    var expandFollow by remember(instanceId) { mutableStateOf(false) }
    var expandBlock by remember(instanceId) { mutableStateOf(false) }
    var expandPrinter by remember(instanceId) { mutableStateOf(false) }
    var expandVillager by remember(instanceId) { mutableStateOf(false) }
    var expandWorld by remember(instanceId) { mutableStateOf(false) }

    // 1. 内存与集群状态
    var memoryInfo by remember(instanceId) { mutableStateOf<RustMemoryInfo?>(null) }
    var swarmRssMb by remember(instanceId) { mutableStateOf<Double?>(null) }
    var swarmBots by remember(instanceId) { mutableStateOf<List<RustSwarmBotItem>>(emptyList()) }

    // 2. 移动与寻路
    var moveX by remember(instanceId) { mutableStateOf(item.position?.x?.let { Math.round(it).toString() } ?: "") }
    var moveY by remember(instanceId) { mutableStateOf(item.position?.y?.let { Math.round(it).toString() } ?: "") }
    var moveZ by remember(instanceId) { mutableStateOf(item.position?.z?.let { Math.round(it).toString() } ?: "") }
    var sneakOn by remember(instanceId) { mutableStateOf(false) }
    var moveResult by remember(instanceId) { mutableStateOf<String?>(null) }

    // 2.2 附近船只识别与上下船
    var boatScanRadius by remember(instanceId) { mutableStateOf("8") }
    var boatScan by remember(instanceId) { mutableStateOf<RustBoatScanResult?>(null) }
    var selectedBoatId by remember(instanceId) { mutableStateOf<Int?>(null) }
    var boatMsg by remember(instanceId) { mutableStateOf<String?>(null) }

    // 2.5 自动追随玩家（坐到头上）
    var followPlayer by remember(instanceId) { mutableStateOf("") }
    var followDistance by remember(instanceId) { mutableStateOf("2.0") }
    var followUseTpask by remember(instanceId) { mutableStateOf(true) }
    var followUseExternalPos by remember(instanceId) { mutableStateOf(false) }
    var followStatus by remember(instanceId) { mutableStateOf<RustFollowStatus?>(null) }
    var followMsg by remember(instanceId) { mutableStateOf<String?>(null) }

    // 3. 方块与扫描
    var blkX by remember(instanceId) { mutableStateOf("") }
    var blkY by remember(instanceId) { mutableStateOf("") }
    var blkZ by remember(instanceId) { mutableStateOf("") }
    var blkX2 by remember(instanceId) { mutableStateOf("") }
    var blkY2 by remember(instanceId) { mutableStateOf("") }
    var blkZ2 by remember(instanceId) { mutableStateOf("") }
    var selectedFace by remember(instanceId) { mutableStateOf("top") }
    var easyPlaceV3 by remember(instanceId) { mutableStateOf(true) }
    var scanRadius by remember(instanceId) { mutableStateOf("16") }
    var scanFilter by remember(instanceId) { mutableStateOf("") }
    var blockResult by remember(instanceId) { mutableStateOf<String?>(null) }

    // 4. 打印机引擎
    var printerStatus by remember(instanceId) { mutableStateOf<RustPrinterStatus?>(null) }
    var printerMsg by remember(instanceId) { mutableStateOf<String?>(null) }

    // 5. 村民自动交易
    var villagers by remember(instanceId) { mutableStateOf<List<RustVillagerItem>>(emptyList()) }
    var selectedVillagerId by remember(instanceId) { mutableStateOf<Int?>(null) }
    var tradeIndexText by remember(instanceId) { mutableStateOf("0") }
    var maxTradesText by remember(instanceId) { mutableStateOf("16") }
    var autoDrop by remember(instanceId) { mutableStateOf(false) }
    var tradeState by remember(instanceId) { mutableStateOf<RustVillagerTradeState?>(null) }
    var villagerMsg by remember(instanceId) { mutableStateOf<String?>(null) }

    // 6. 睡眠、时间与 Servux
    var timeStatus by remember(instanceId) { mutableStateOf<RustTimeStatus?>(null) }
    var servuxStatus by remember(instanceId) { mutableStateOf<RustServuxStatus?>(null) }
    var previewX by remember(instanceId) { mutableStateOf("") }
    var previewY by remember(instanceId) { mutableStateOf("") }
    var previewZ by remember(instanceId) { mutableStateOf("") }
    var worldMsg by remember(instanceId) { mutableStateOf<String?>(null) }

    fun showNotice(text: String, tone: NoticeTone = NoticeTone.Success) {
        noticeText = text
        noticeTone = tone
    }

    fun <T> runRpc(
        label: String,
        call: () -> ApiResult<T>,
        onSuccess: (T) -> Unit,
    ) {
        if (busy) return
        busy = true
        scope.launch {
            val r = withContext(Dispatchers.IO) { call() }
            busy = false
            when (r) {
                is ApiResult.Ok -> {
                    onSuccess(r.data)
                    showNotice("$label 成功", NoticeTone.Success)
                }
                is ApiResult.Err -> {
                    if (r.code == 401) {
                        onUnauthorized("登录已过期，请重新登录")
                    } else {
                        showNotice("$label 失败：${r.message}", NoticeTone.Danger)
                    }
                }
            }
        }
    }

    Column(modifier = modifier.fillMaxWidth()) {
        SectionTitle(title = "Rust 全功能控制面板", modifier = Modifier.padding(top = 6.dp, bottom = 4.dp))

        if (!noticeText.isNullOrBlank()) {
            VmNoticeBanner(
                text = noticeText.orEmpty(),
                tone = noticeTone,
                onDismiss = { noticeText = null },
                modifier = Modifier.padding(bottom = 8.dp),
            )
        }

        // ── 1. 内存与集群 ──
        VmExpandableCard(
            title = "内存与集群",
            subtitle = "get_memory 真实 VmRSS · swarm_list 集群视图",
            expanded = expandSwarm,
            onToggle = { expandSwarm = !expandSwarm },
            badge = memoryInfo?.let { "${formatOneDecimal(it.rssMb)} MB" } ?: "rust_afk",
        ) {
            val mem = memoryInfo
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                RustStatTile(
                    label = "VmRSS 内存",
                    value = mem?.let { "${formatOneDecimal(it.rssMb)} MB" }
                        ?: swarmRssMb?.let { "${formatOneDecimal(it)} MB" }
                        ?: "—",
                    modifier = Modifier.weight(1f),
                )
                RustStatTile(
                    label = "总 Bot 数",
                    value = mem?.botCount?.toString() ?: if (swarmBots.isNotEmpty()) swarmBots.size.toString() else "—",
                    modifier = Modifier.weight(1f),
                )
                RustStatTile(
                    label = "在线数",
                    value = mem?.onlineCount?.toString()
                        ?: if (swarmBots.isNotEmpty()) swarmBots.count { it.loggedIn }.toString() else "—",
                    modifier = Modifier.weight(1f),
                )
            }
            Spacer(Modifier.height(10.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                PillButton(
                    text = "读取内存",
                    onClick = {
                        runRpc("读取内存", { RustBotApi.getMemory(session.baseUrl, session.token, instanceId) }) {
                            memoryInfo = it
                        }
                    },
                    modifier = Modifier.weight(1f),
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
                OutlinedPillButton(
                    text = "刷新集群视图",
                    onClick = {
                        runRpc("刷新集群视图", { RustBotApi.swarmList(session.baseUrl, session.token, instanceId) }) { (rss, list) ->
                            swarmRssMb = rss
                            swarmBots = list
                            if (memoryInfo == null) {
                                memoryInfo = RustMemoryInfo(rssMb = rss, botCount = list.size, onlineCount = list.count { it.loggedIn })
                            }
                        }
                    },
                    modifier = Modifier.weight(1f),
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
            }
            if (swarmBots.isNotEmpty()) {
                Spacer(Modifier.height(10.dp))
                Text("集群实例列表（${swarmBots.size}）", fontSize = 11.sp, color = VmColors.Muted, fontWeight = FontWeight.Medium)
                Spacer(Modifier.height(4.dp))
                swarmBots.forEachIndexed { idx, b ->
                    if (idx > 0) ThinDivider(Modifier.padding(vertical = 4.dp))
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f).padding(end = 6.dp)) {
                            Text(
                                b.username.ifBlank { b.botId.ifBlank { "未知 Bot" } },
                                fontSize = 13.sp,
                                fontWeight = FontWeight.SemiBold,
                                color = VmColors.Ink,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            val coord = if (b.x != null && b.y != null && b.z != null) {
                                " · (${Math.round(b.x)}, ${Math.round(b.y)}, ${Math.round(b.z)})"
                            } else ""
                            Text(
                                "${b.botId.ifBlank { "—" }}$coord",
                                fontSize = 10.sp,
                                fontFamily = FontFamily.Monospace,
                                color = VmColors.Muted,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        StatusChip(
                            text = if (b.loggedIn) "在线" else b.state.ifBlank { "离线" },
                            fg = if (b.loggedIn) VmColors.Success else VmColors.Muted,
                            bg = if (b.loggedIn) VmColors.SuccessBg else VmColors.Track,
                        )
                    }
                }
            }
        }

        Spacer(Modifier.height(8.dp))

        // ── 2. 移动与寻路 ──
        VmExpandableCard(
            title = "移动与寻路",
            subtitle = "目标 XYZ · move_to · A* baritone_move · 跳跃/潜行",
            expanded = expandMove,
            onToggle = { expandMove = !expandMove },
        ) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                RustCoordField("X", moveX, Modifier.weight(1f), allowDecimal = true) { moveX = it }
                RustCoordField("Y", moveY, Modifier.weight(1f), allowDecimal = true) { moveY = it }
                RustCoordField("Z", moveZ, Modifier.weight(1f), allowDecimal = true) { moveZ = it }
            }
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                PillButton(
                    text = "行走 move_to",
                    onClick = {
                        val x = moveX.trim().toDoubleOrNull()
                        val y = moveY.trim().toDoubleOrNull()
                        val z = moveZ.trim().toDoubleOrNull()
                        if (x == null || y == null || z == null) {
                            showNotice("请填写有效的目标坐标 X / Y / Z", NoticeTone.Warning)
                            return@PillButton
                        }
                        runRpc("行走 move_to", { RustBotApi.moveTo(session.baseUrl, session.token, instanceId, x, y, z) }) {
                            moveResult = summarizeJson(it)
                        }
                    },
                    modifier = Modifier.weight(1f),
                    bg = VmColors.Ink,
                    fg = VmColors.White,
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
                PillButton(
                    text = "A* 寻路",
                    onClick = {
                        val x = moveX.trim().toDoubleOrNull()
                        val y = moveY.trim().toDoubleOrNull()
                        val z = moveZ.trim().toDoubleOrNull()
                        if (x == null || y == null || z == null) {
                            showNotice("请填写有效的寻路目标坐标 X / Y / Z", NoticeTone.Warning)
                            return@PillButton
                        }
                        runRpc("A* 寻路", { RustBotApi.baritoneMove(session.baseUrl, session.token, instanceId, x, y, z) }) {
                            moveResult = summarizeJson(it)
                        }
                    },
                    modifier = Modifier.weight(1f),
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
            }
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                SoftPillButton(
                    text = "取消寻路",
                    onClick = {
                        runRpc("取消寻路", { RustBotApi.cancelMove(session.baseUrl, session.token, instanceId) }) {
                            moveResult = summarizeJson(it)
                        }
                    },
                    modifier = Modifier.weight(1f),
                    fg = VmColors.Warning,
                    bg = VmColors.WarningBg,
                    enabled = !busy,
                    fontSize = 12,
                )
                OutlinedPillButton(
                    text = "跳跃",
                    onClick = {
                        runRpc("跳跃", { RustBotApi.jump(session.baseUrl, session.token, instanceId) }) {
                            moveResult = summarizeJson(it)
                        }
                    },
                    modifier = Modifier.weight(1f),
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
            }
            Spacer(Modifier.height(6.dp))
            VmSwitchRow(
                title = "潜行状态",
                subtitle = "开启后 Bot 保持潜行姿态（防止掉落）",
                checked = sneakOn,
                enabled = !busy,
                onCheckedChange = { next ->
                    runRpc(if (next) "开启潜行" else "关闭潜行", {
                        RustBotApi.setSneak(session.baseUrl, session.token, instanceId, next)
                    }) {
                        sneakOn = next
                        moveResult = summarizeJson(it)
                    }
                },
            )
            if (!moveResult.isNullOrBlank()) {
                ResultPreviewBox(moveResult.orEmpty())
            }
        }

        Spacer(Modifier.height(8.dp))

        // ── 2.2 附近船只识别与上下船 ──
        VmExpandableCard(
            title = "上船 / 载具控制",
            subtitle = "识别旁边船只与竹筏 · 查看空位 · 一键坐上去或下船",
            expanded = expandBoat,
            onToggle = { expandBoat = !expandBoat },
            badge = boatScan?.let { st ->
                when {
                    st.inBoat -> "在船上"
                    st.inVehicle -> "在载具中"
                    st.boats.isNotEmpty() -> "${st.boats.size} 艘船"
                    else -> "无船"
                }
            },
        ) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                RustCoordField("扫描半径", boatScanRadius, Modifier.weight(0.65f), allowDecimal = true) {
                    boatScanRadius = it
                }
                OutlinedPillButton(
                    text = "扫描附近船",
                    onClick = {
                        val r = boatScanRadius.trim().toDoubleOrNull()?.coerceIn(1.0, 32.0) ?: 8.0
                        runRpc("扫描附近船", {
                            RustBotApi.scanNearbyBoats(session.baseUrl, session.token, instanceId, r)
                        }) { res ->
                            boatScan = res
                            val selectable = res.boats.firstOrNull { !it.isFull && !it.selfRiding }
                                ?: res.boats.firstOrNull()
                            if (selectedBoatId == null || res.boats.none { it.entityId == selectedBoatId }) {
                                selectedBoatId = selectable?.entityId
                            }
                            boatMsg = if (res.boats.isEmpty()) {
                                "半径 ${formatOneDecimal(r)} 格内未检测到船或竹筏"
                            } else {
                                "检测到 ${res.boats.size} 艘船/竹筏（空位 ${res.boats.count { !it.isFull }} 艘）"
                            }
                        }
                    },
                    modifier = Modifier.weight(1f),
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
            }

            val bs = boatScan
            if (bs != null) {
                Spacer(Modifier.height(8.dp))
                ThinDivider()
                Spacer(Modifier.height(4.dp))
                val rideStatus = when {
                    bs.inBoat -> "已坐在船上（${boatNameZh(bs.currentVehicleName)} #${bs.vehicleId ?: "—"}）"
                    bs.inVehicle -> "已乘坐其他载具（${bs.currentVehicleName.ifBlank { "未知" }} #${bs.vehicleId ?: "—"}）"
                    else -> "未乘坐载具"
                }
                InfoRow("当前状态", rideStatus, valueColor = if (bs.inVehicle) VmColors.Success else VmColors.Ink)

                if (bs.boats.isNotEmpty()) {
                    Spacer(Modifier.height(6.dp))
                    Text("选择目标船只（留空或未选时自动选最近空位船）", fontSize = 11.sp, color = VmColors.Muted)
                    Spacer(Modifier.height(4.dp))
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        bs.boats.forEach { b ->
                            val seatText = when {
                                b.selfRiding -> "当前乘坐"
                                b.isFull -> "已满 ${b.passengerCount}/${b.maxSeats}"
                                else -> "${b.passengerCount}/${b.maxSeats} 空"
                            }
                            val distText = b.distance?.let { " ${formatOneDecimal(it)}m" } ?: ""
                            VmFilterChip(
                                text = "${boatNameZh(b.name)} #${b.entityId}$distText · $seatText",
                                selected = selectedBoatId == b.entityId,
                                enabled = !busy,
                                onClick = {
                                    selectedBoatId = if (selectedBoatId == b.entityId) null else b.entityId
                                },
                            )
                        }
                    }
                }
            }

            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                PillButton(
                    text = if (selectedBoatId != null) "坐上选中船" else "坐上最近船",
                    onClick = {
                        val r = boatScanRadius.trim().toDoubleOrNull()?.coerceIn(1.0, 32.0) ?: 8.0
                        val targetId = selectedBoatId
                        runRpc("上船", {
                            RustBotApi.mountBoat(session.baseUrl, session.token, instanceId, targetId, r)
                        }) { res ->
                            val vid = res.optInt("vehicle_id", targetId ?: 0)
                            val bname = boatNameZh(res.optString("boat_name", ""))
                            val already = res.optBoolean("already_riding", false)
                            boatMsg = if (already) {
                                "Bot 已在 $bname #$vid 上"
                            } else {
                                "已坐上 $bname #$vid"
                            }
                            scope.launch {
                                val refreshed = withContext(Dispatchers.IO) {
                                    RustBotApi.scanNearbyBoats(session.baseUrl, session.token, instanceId, r)
                                }
                                if (refreshed is ApiResult.Ok) boatScan = refreshed.data
                            }
                        }
                    },
                    modifier = Modifier.weight(1f),
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
                SoftPillButton(
                    text = "下船",
                    onClick = {
                        val r = boatScanRadius.trim().toDoubleOrNull()?.coerceIn(1.0, 32.0) ?: 8.0
                        runRpc("下船", {
                            RustBotApi.dismountBoat(session.baseUrl, session.token, instanceId)
                        }) { res ->
                            val already = res.optBoolean("already_dismounted", false)
                            boatMsg = if (already) "当前未在载具上" else "已下船"
                            scope.launch {
                                val refreshed = withContext(Dispatchers.IO) {
                                    RustBotApi.scanNearbyBoats(session.baseUrl, session.token, instanceId, r)
                                }
                                if (refreshed is ApiResult.Ok) boatScan = refreshed.data
                            }
                        }
                    },
                    modifier = Modifier.weight(0.7f),
                    fg = VmColors.Danger,
                    bg = VmColors.DangerBg,
                    enabled = !busy,
                    fontSize = 12,
                )
            }
            if (!boatMsg.isNullOrBlank()) {
                ResultPreviewBox(boatMsg.orEmpty())
            }
        }

        Spacer(Modifier.height(8.dp))

        // ── 2.5 自动追随玩家（坐到头上） ──
        VmExpandableCard(
            title = "自动追随玩家（坐到头上）",
            subtitle = "持续寻路靠近 · 两格内切空手右键目标 · 目标蹲下掉落后自动重新坐上去",
            expanded = expandFollow,
            onToggle = { expandFollow = !expandFollow },
            badge = followStatus?.let { st ->
                when {
                    st.ridingTarget -> "坐在头上"
                    st.enabled -> followStateLabel(st.state).ifBlank { "追寻中" }
                    else -> "未开启"
                }
            },
        ) {
            OutlinedTextField(
                value = followPlayer,
                onValueChange = { followPlayer = it },
                label = { Text("目标在线玩家名", fontSize = 11.sp) },
                placeholder = { Text("例如 Steve（不区分大小写）", fontSize = 11.sp) },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
                textStyle = TextStyle(fontSize = 13.sp),
                shape = RoundedCornerShape(12.dp),
                colors = vmTextFieldColors(),
            )
            val onlineNames = followStatus?.onlinePlayers.orEmpty()
            if (onlineNames.isNotEmpty()) {
                Spacer(Modifier.height(6.dp))
                Text("在线玩家（点击填入目标）", fontSize = 11.sp, color = VmColors.Muted)
                Spacer(Modifier.height(4.dp))
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    onlineNames.take(60).forEach { name ->
                        VmFilterChip(
                            text = name,
                            selected = followPlayer.trim().equals(name, ignoreCase = true),
                            onClick = { followPlayer = name },
                        )
                    }
                }
            }
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                RustCoordField("交互距离", followDistance, Modifier.weight(1f), allowDecimal = true) { followDistance = it }
                OutlinedPillButton(
                    text = "刷新状态",
                    onClick = {
                        runRpc("刷新追随状态", {
                            RustBotApi.followPlayerStatus(session.baseUrl, session.token, instanceId)
                        }) { st ->
                            followStatus = st
                            if (st.player.isNotBlank()) followPlayer = st.player
                            followUseTpask = st.useTpask
                            followUseExternalPos = st.useExternalPos
                            followMsg = followStatusSummary(st)
                        }
                    },
                    modifier = Modifier.weight(1f),
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
            }
            Spacer(Modifier.height(6.dp))
            VmSwitchRow(
                title = "视野外使用 /tpask 传送",
                subtitle = "目标离开视野或瞬移后先蹲下恢复站立再发送 /tpask",
                checked = followUseTpask,
                enabled = !busy,
                onCheckedChange = { followUseTpask = it },
            )
            VmSwitchRow(
                title = "允许地图网站远距引导",
                subtitle = "默认关闭：只用游戏内实时实体坐标，避免地图延迟导致原地打转",
                checked = followUseExternalPos,
                enabled = !busy,
                onCheckedChange = { followUseExternalPos = it },
            )
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                PillButton(
                    text = "开始追随",
                    onClick = {
                        val name = followPlayer.trim()
                        if (name.isEmpty()) {
                            showNotice("请填写目标在线玩家名", NoticeTone.Warning)
                            return@PillButton
                        }
                        val dist = followDistance.trim().toDoubleOrNull()?.coerceIn(1.0, 6.0) ?: 2.0
                        runRpc("开始追随", {
                            RustBotApi.followPlayerStart(
                                session.baseUrl, session.token, instanceId, name, dist, followUseTpask, followUseExternalPos,
                            )
                        }) { st ->
                            followStatus = st
                            followPlayer = st.player.ifBlank { name }
                            followUseTpask = st.useTpask
                            followUseExternalPos = st.useExternalPos
                            followMsg = followStatusSummary(st)
                        }
                    },
                    modifier = Modifier.weight(1f),
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
                SoftPillButton(
                    text = "停止追随",
                    onClick = {
                        runRpc("停止追随", {
                            RustBotApi.followPlayerStop(session.baseUrl, session.token, instanceId)
                        }) { st ->
                            followStatus = st
                            followMsg = followStatusSummary(st)
                        }
                    },
                    modifier = Modifier.weight(1f),
                    fg = VmColors.Danger,
                    bg = VmColors.DangerBg,
                    enabled = !busy,
                    fontSize = 12,
                )
            }
            val st = followStatus
            if (st != null) {
                Spacer(Modifier.height(10.dp))
                ThinDivider()
                Spacer(Modifier.height(4.dp))
                InfoRow("追随状态", followStateLabel(st.state) + if (st.ridingTarget) "（已坐到目标头上）" else "")
                InfoRow("目标玩家", st.player.ifBlank { "—" })
                InfoRow(
                    "目标距离",
                    st.distance?.let { "${formatOneDecimal(it)} 格（阈值 ${formatOneDecimal(st.stopDistance)}）" } ?: "—",
                )
                InfoRow("坐标来源", followSourceLabel(st.targetSource))
                if (st.targetX != null && st.targetY != null && st.targetZ != null) {
                    InfoRow(
                        "目标坐标",
                        "(${Math.round(st.targetX)}, ${Math.round(st.targetY)}, ${Math.round(st.targetZ)})",
                    )
                }
                InfoRow("当前队形", "${followFormationText(st.formation)}（#${st.formationIndex + 1}/${st.formationTotal} · 间距 ${formatOneDecimal(st.formationSpacing)}格）")
                if (st.enabled) {
                    Spacer(Modifier.height(4.dp))
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        listOf(
                            "stack" to "叠罗汉",
                            "trail" to "沿路一字",
                            "crowd" to "簇拥环绕",
                            "line" to "横排",
                            "v_shape" to "V字",
                        ).forEach { (key, label) ->
                            VmFilterChip(
                                text = label,
                                selected = st.formation.equals(key, ignoreCase = true),
                                enabled = !busy,
                                onClick = {
                                    runRpc("切换队形", {
                                        RustBotApi.followPlayerConfig(
                                            session.baseUrl, session.token, instanceId, formation = key,
                                        )
                                    }) { next ->
                                        followStatus = next
                                        followMsg = followStatusSummary(next)
                                    }
                                },
                            )
                        }
                    }
                }
                InfoRow("右键/上车/掉落/下蹲恢复", "${st.interactAttempts} / ${st.mountCount} / ${st.dismountCount} / ${st.unmountSneakCount}")
                InfoRow(
                    "tpask 请求",
                    if (st.useTpask) "${st.tpaskAttempts} 次（每 ${st.tpaskIntervalMs}ms 重试）"
                    else "已关闭（${st.tpaskAttempts} 次历史）",
                )
                if (st.lastError.isNotBlank()) {
                    InfoRow("提示", st.lastError, valueColor = VmColors.Warning, maxLines = 3)
                }
                if (st.nearbyPlayers.isNotEmpty()) {
                    InfoRow("附近玩家", st.nearbyPlayers.take(8).joinToString("、"), maxLines = 2)
                }
            } else {
                Spacer(Modifier.height(8.dp))
                Text(
                    "尚未读取追随状态：填写玩家名后点「开始追随」，或点「刷新状态」查看实时状态与在线玩家列表。",
                    fontSize = 12.sp,
                    color = VmColors.Muted,
                )
            }
            if (!followMsg.isNullOrBlank()) {
                ResultPreviewBox(followMsg.orEmpty())
            }
        }

        Spacer(Modifier.height(8.dp))

        // ── 3. 方块与扫描 ──
        VmExpandableCard(
            title = "方块与扫描",
            subtitle = "轻松放置 V3 · 放置/挖掘 · 容器与区域方块扫描",
            expanded = expandBlock,
            onToggle = { expandBlock = !expandBlock },
            badge = if (easyPlaceV3) "V3" else null,
        ) {
            Text("目标坐标（放置 / 挖掘 / 扫描起点）", fontSize = 11.sp, color = VmColors.Muted)
            Spacer(Modifier.height(4.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                RustCoordField("X", blkX, Modifier.weight(1f)) { blkX = it }
                RustCoordField("Y", blkY, Modifier.weight(1f)) { blkY = it }
                RustCoordField("Z", blkZ, Modifier.weight(1f)) { blkZ = it }
            }
            Spacer(Modifier.height(8.dp))
            Text("方块面方向", fontSize = 11.sp, color = VmColors.Muted)
            Spacer(Modifier.height(4.dp))
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                listOf(
                    "top" to "顶面 top",
                    "bottom" to "底面 bottom",
                    "north" to "北 north",
                    "south" to "南 south",
                    "east" to "东 east",
                    "west" to "西 west",
                ).forEach { (face, label) ->
                    VmFilterChip(
                        text = label,
                        selected = selectedFace == face,
                        onClick = { selectedFace = face },
                    )
                }
            }
            Spacer(Modifier.height(6.dp))
            VmSwitchRow(
                title = "轻松放置 V3（EasyPlace V3）",
                subtitle = "精确编码方块面偏移，兼容朝向/半砖/楼梯等方块",
                checked = easyPlaceV3,
                onCheckedChange = { easyPlaceV3 = it },
                enabled = !busy,
            )
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                PillButton(
                    text = "放置方块",
                    onClick = {
                        val x = blkX.trim().toIntOrNull()
                        val y = blkY.trim().toIntOrNull()
                        val z = blkZ.trim().toIntOrNull()
                        if (x == null || y == null || z == null) {
                            showNotice("请填写整数坐标 X / Y / Z", NoticeTone.Warning)
                            return@PillButton
                        }
                        runRpc("放置方块", {
                            RustBotApi.placeBlock(session.baseUrl, session.token, instanceId, x, y, z, selectedFace, easyPlaceV3)
                        }) { blockResult = summarizeJson(it) }
                    },
                    modifier = Modifier.weight(1f),
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
                SoftPillButton(
                    text = "挖掘方块",
                    onClick = {
                        val x = blkX.trim().toIntOrNull()
                        val y = blkY.trim().toIntOrNull()
                        val z = blkZ.trim().toIntOrNull()
                        if (x == null || y == null || z == null) {
                            showNotice("请填写整数坐标 X / Y / Z", NoticeTone.Warning)
                            return@SoftPillButton
                        }
                        runRpc("挖掘方块", {
                            RustBotApi.digBlock(session.baseUrl, session.token, instanceId, x, y, z)
                        }) { blockResult = summarizeJson(it) }
                    },
                    modifier = Modifier.weight(1f),
                    fg = VmColors.Danger,
                    bg = VmColors.DangerBg,
                    enabled = !busy,
                    fontSize = 12,
                )
            }
            Spacer(Modifier.height(10.dp))
            ThinDivider()
            Spacer(Modifier.height(8.dp))
            Text("区域扫描终点（留空默认起点 +8 格）", fontSize = 11.sp, color = VmColors.Muted)
            Spacer(Modifier.height(4.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                RustCoordField("X2", blkX2, Modifier.weight(1f)) { blkX2 = it }
                RustCoordField("Y2", blkY2, Modifier.weight(1f)) { blkY2 = it }
                RustCoordField("Z2", blkZ2, Modifier.weight(1f)) { blkZ2 = it }
            }
            Spacer(Modifier.height(6.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                RustCoordField("半径", scanRadius, Modifier.weight(0.55f)) { scanRadius = it }
                OutlinedTextField(
                    value = scanFilter,
                    onValueChange = { scanFilter = it },
                    label = { Text("过滤方块（可选）", fontSize = 11.sp) },
                    placeholder = { Text("chest", fontSize = 11.sp) },
                    singleLine = true,
                    modifier = Modifier.weight(1f),
                    textStyle = TextStyle(fontSize = 12.sp),
                    shape = RoundedCornerShape(12.dp),
                    colors = vmTextFieldColors(),
                )
            }
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedPillButton(
                    text = "扫附近容器",
                    onClick = {
                        val r = scanRadius.trim().toIntOrNull()?.coerceIn(1, 64) ?: 16
                        runRpc("扫描附近容器", {
                            RustBotApi.scanContainers(session.baseUrl, session.token, instanceId, r)
                        }) { blockResult = summarizeJson(it) }
                    },
                    modifier = Modifier.weight(1f),
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
                OutlinedPillButton(
                    text = "区域方块扫描",
                    onClick = {
                        val x1 = blkX.trim().toIntOrNull() ?: 0
                        val y1 = blkY.trim().toIntOrNull() ?: 64
                        val z1 = blkZ.trim().toIntOrNull() ?: 0
                        val x2 = blkX2.trim().toIntOrNull() ?: (x1 + 8)
                        val y2 = blkY2.trim().toIntOrNull() ?: (y1 + 8)
                        val z2 = blkZ2.trim().toIntOrNull() ?: (z1 + 8)
                        runRpc("区域方块扫描", {
                            RustBotApi.scanRegionBlocks(session.baseUrl, session.token, instanceId, x1, y1, z1, x2, y2, z2, scanFilter)
                        }) { blockResult = summarizeJson(it) }
                    },
                    modifier = Modifier.weight(1f),
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
            }
            if (!blockResult.isNullOrBlank()) {
                ResultPreviewBox(blockResult.orEmpty())
            }
        }

        Spacer(Modifier.height(8.dp))

        // ── 4. 打印机引擎 ──
        VmExpandableCard(
            title = "打印机引擎",
            subtitle = "状态/进度/缺料/当前条带 · 暂停/继续/停止/清缺料",
            expanded = expandPrinter,
            onToggle = { expandPrinter = !expandPrinter },
            badge = printerStatus?.status,
        ) {
            val ps = printerStatus
            if (ps != null) {
                InfoRow("运行状态", ps.status.ifBlank { "idle" })
                ThinDivider()
                InfoRow("完成进度", "${ps.done} / ${ps.total}（${formatPercent(ps.progress)}）")
                Spacer(Modifier.height(4.dp))
                VmProgressBar(
                    progress = (ps.progress / 100.0).toFloat().coerceIn(0f, 1f),
                    height = 6.dp,
                    color = VmColors.Accent,
                )
                Spacer(Modifier.height(4.dp))
                InfoRow("缺料计数", ps.missingCount.toString(), valueColor = if (ps.missingCount > 0) VmColors.Warning else VmColors.Ink)
                ThinDivider()
                InfoRow("当前条带", ps.currentBand.ifBlank { "—" })
                if (ps.detail.isNotBlank()) {
                    ThinDivider()
                    InfoRow("详情", ps.detail, maxLines = 2)
                }
            } else {
                Text("尚未读取打印机状态，点击下方「刷新状态」获取实时进度。", fontSize = 12.sp, color = VmColors.Muted)
            }
            Spacer(Modifier.height(10.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                PillButton(
                    text = "刷新状态",
                    onClick = {
                        runRpc("读取打印机状态", { RustBotApi.printerStatus(session.baseUrl, session.token, instanceId) }) {
                            printerStatus = it
                            printerMsg = "已刷新：${it.status} · ${it.done}/${it.total}"
                        }
                    },
                    modifier = Modifier.weight(1f),
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                    horizontalPadding = 8.dp,
                )
                OutlinedPillButton(
                    text = "暂停",
                    onClick = {
                        runRpc("暂停打印机", { RustBotApi.printerPause(session.baseUrl, session.token, instanceId) }) {
                            printerMsg = summarizeJson(it)
                        }
                    },
                    modifier = Modifier.weight(0.75f),
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                    horizontalPadding = 8.dp,
                )
                OutlinedPillButton(
                    text = "继续",
                    onClick = {
                        runRpc("继续打印机", { RustBotApi.printerResume(session.baseUrl, session.token, instanceId) }) {
                            printerMsg = summarizeJson(it)
                        }
                    },
                    modifier = Modifier.weight(0.75f),
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                    horizontalPadding = 8.dp,
                )
            }
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                SoftPillButton(
                    text = "停止打印",
                    onClick = {
                        runRpc("停止打印", { RustBotApi.printerStop(session.baseUrl, session.token, instanceId) }) {
                            printerMsg = summarizeJson(it)
                        }
                    },
                    modifier = Modifier.weight(1f),
                    fg = VmColors.Danger,
                    bg = VmColors.DangerBg,
                    enabled = !busy,
                    fontSize = 12,
                )
                SoftPillButton(
                    text = "清理缺料",
                    onClick = {
                        runRpc("清理缺料记录", { RustBotApi.printerClearMissing(session.baseUrl, session.token, instanceId) }) {
                            printerMsg = summarizeJson(it)
                        }
                    },
                    modifier = Modifier.weight(1f),
                    fg = VmColors.Warning,
                    bg = VmColors.WarningBg,
                    enabled = !busy,
                    fontSize = 12,
                )
            }
            if (!printerMsg.isNullOrBlank()) {
                ResultPreviewBox(printerMsg.orEmpty())
            }
        }

        Spacer(Modifier.height(8.dp))

        // ── 5. 村民自动交易 ──
        VmExpandableCard(
            title = "村民自动交易",
            subtitle = "扫描附近村民 · 单轮/批量购买 · auto_drop 开关",
            expanded = expandVillager,
            onToggle = { expandVillager = !expandVillager },
            badge = tradeState?.let { if (it.active) "运行中" else "空闲" },
        ) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                PillButton(
                    text = "扫描附近村民",
                    onClick = {
                        runRpc("扫描附近村民", { RustBotApi.villagerTradeScan(session.baseUrl, session.token, instanceId, 12) }) { list ->
                            villagers = list
                            if (selectedVillagerId == null && list.isNotEmpty()) {
                                selectedVillagerId = list.first().entityId
                            }
                            villagerMsg = "扫描到 ${list.size} 个村民"
                        }
                    },
                    modifier = Modifier.weight(1f),
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
                OutlinedPillButton(
                    text = "查看交易状态",
                    onClick = {
                        runRpc("读取交易状态", { RustBotApi.villagerTradeState(session.baseUrl, session.token, instanceId) }) { st ->
                            tradeState = st
                            autoDrop = st.autoDrop
                            villagerMsg = "状态：${if (st.active) "交易中" else "空闲"} · 已完成 ${st.completedTrades} 次"
                        }
                    },
                    modifier = Modifier.weight(1f),
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
            }

            if (villagers.isNotEmpty()) {
                Spacer(Modifier.height(8.dp))
                Text("选择目标村民", fontSize = 11.sp, color = VmColors.Muted)
                Spacer(Modifier.height(4.dp))
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    villagers.forEach { v ->
                        val label = "${v.profession.ifBlank { v.name }} #${v.entityId}" +
                            (v.distance?.let { " (${formatOneDecimal(it)}m)" } ?: "")
                        VmFilterChip(
                            text = label,
                            selected = selectedVillagerId == v.entityId,
                            onClick = { selectedVillagerId = v.entityId },
                        )
                    }
                }
            }

            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                RustCoordField("交易槽位", tradeIndexText, Modifier.weight(1f)) { tradeIndexText = it }
                RustCoordField("批量次数", maxTradesText, Modifier.weight(1f)) { maxTradesText = it }
            }
            Spacer(Modifier.height(6.dp))
            VmSwitchRow(
                title = "自动丢弃产物（auto_drop）",
                subtitle = "交易完成后自动丢出背包产物，避免爆仓",
                checked = autoDrop,
                onCheckedChange = { autoDrop = it },
                enabled = !busy,
            )
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedPillButton(
                    text = "单轮购买",
                    onClick = {
                        val idx = tradeIndexText.trim().toIntOrNull()?.coerceAtLeast(0) ?: 0
                        runRpc("单轮购买", {
                            RustBotApi.villagerTradeBurst(session.baseUrl, session.token, instanceId, selectedVillagerId, idx, 1, autoDrop)
                        }) { villagerMsg = summarizeJson(it) }
                    },
                    modifier = Modifier.weight(1f),
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
                PillButton(
                    text = "批量购买",
                    onClick = {
                        val idx = tradeIndexText.trim().toIntOrNull()?.coerceAtLeast(0) ?: 0
                        val count = maxTradesText.trim().toIntOrNull()?.coerceIn(1, 256) ?: 16
                        runRpc("批量购买", {
                            RustBotApi.villagerTradeBurst(session.baseUrl, session.token, instanceId, selectedVillagerId, idx, count, autoDrop)
                        }) { villagerMsg = summarizeJson(it) }
                    },
                    modifier = Modifier.weight(1f),
                    bg = VmColors.Ink,
                    fg = VmColors.White,
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                )
            }
            if (!villagerMsg.isNullOrBlank()) {
                ResultPreviewBox(villagerMsg.orEmpty())
            }
        }

        Spacer(Modifier.height(8.dp))

        // ── 6. 睡眠、时间与 Servux ──
        VmExpandableCard(
            title = "睡眠 · 时间 · Servux",
            subtitle = "昼夜/雷暴状态 · 找床/起床 · Servux 握手与容器预览",
            expanded = expandWorld,
            onToggle = { expandWorld = !expandWorld },
            badge = servuxStatus?.let { if (it.supported) "Servux OK" else "未握手" },
        ) {
            val ts = timeStatus
            if (ts != null) {
                val clock = ts.timeOfDay?.let { tod ->
                    val norm = ((tod % 24000L) + 24000L) % 24000L
                    val hh = (norm / 1000L + 6L) % 24L
                    val mm = (norm % 1000L) * 60L / 1000L
                    "%02d:%02d".format(hh, mm)
                } ?: "—"
                val dayText = when (ts.isDay) {
                    true -> "白天"
                    false -> "夜晚"
                    null -> "—"
                }
                val weather = when {
                    ts.isThundering -> "雷暴"
                    ts.isRaining -> "下雨"
                    else -> "晴朗"
                }
                InfoRow("世界时间", "$clock · $dayText")
                ThinDivider()
                InfoRow("天气状态", weather, valueColor = if (ts.isThundering) VmColors.Warning else VmColors.Ink)
                ThinDivider()
                InfoRow("睡眠状态", if (ts.isSleeping) "睡觉中" else "清醒")
                if (ts.dimension.isNotBlank()) {
                    ThinDivider()
                    InfoRow("当前维度", dimensionLabel(ts.dimension))
                }
            } else {
                Text("点击「读取时间状态」获取当前昼夜与雷暴信息。", fontSize = 12.sp, color = VmColors.Muted)
            }
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                PillButton(
                    text = "时间状态",
                    onClick = {
                        runRpc("读取时间状态", { RustBotApi.getTimeStatus(session.baseUrl, session.token, instanceId) }) {
                            timeStatus = it
                            worldMsg = "已刷新时间与天气状态"
                        }
                    },
                    modifier = Modifier.weight(1f),
                    bg = VmColors.Accent,
                    fg = VmColors.White,
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                    horizontalPadding = 8.dp,
                )
                OutlinedPillButton(
                    text = "找床",
                    onClick = {
                        runRpc("找床", { RustBotApi.findBed(session.baseUrl, session.token, instanceId, 16) }) {
                            worldMsg = summarizeJson(it)
                        }
                    },
                    modifier = Modifier.weight(0.75f),
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                    horizontalPadding = 8.dp,
                )
                OutlinedPillButton(
                    text = "起床",
                    onClick = {
                        runRpc("起床", { RustBotApi.wakeUp(session.baseUrl, session.token, instanceId) }) {
                            worldMsg = summarizeJson(it)
                        }
                    },
                    modifier = Modifier.weight(0.75f),
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 8.dp,
                    horizontalPadding = 8.dp,
                )
            }

            Spacer(Modifier.height(10.dp))
            ThinDivider()
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f).padding(end = 8.dp)) {
                    Text("Servux 协议握手", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                    val sx = servuxStatus
                    Text(
                        if (sx == null) "未执行握手"
                        else if (sx.supported) "已支持 ${sx.protocolVersion.ifBlank { "" }} ${sx.message}".trim()
                        else "暂不支持或未握手：${sx.message.ifBlank { "—" }}",
                        fontSize = 11.sp,
                        color = if (sx?.supported == true) VmColors.Success else VmColors.Muted,
                    )
                }
                OutlinedPillButton(
                    text = "握手测试",
                    onClick = {
                        runRpc("Servux 握手", { RustBotApi.servuxHandshake(session.baseUrl, session.token, instanceId) }) {
                            servuxStatus = it
                            worldMsg = "Servux：${if (it.supported) "已支持" else "未支持"} ${it.protocolVersion}"
                        }
                    },
                    enabled = !busy,
                    fontSize = 12,
                    verticalPadding = 7.dp,
                    horizontalPadding = 12.dp,
                )
            }

            Spacer(Modifier.height(10.dp))
            Text("指定坐标容器预览（Servux preview_container_at）", fontSize = 11.sp, color = VmColors.Muted)
            Spacer(Modifier.height(4.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                RustCoordField("X", previewX, Modifier.weight(1f)) { previewX = it }
                RustCoordField("Y", previewY, Modifier.weight(1f)) { previewY = it }
                RustCoordField("Z", previewZ, Modifier.weight(1f)) { previewZ = it }
            }
            Spacer(Modifier.height(8.dp))
            OutlinedPillButton(
                text = "预览该坐标容器",
                onClick = {
                    val x = previewX.trim().toIntOrNull()
                    val y = previewY.trim().toIntOrNull()
                    val z = previewZ.trim().toIntOrNull()
                    if (x == null || y == null || z == null) {
                        showNotice("请填写有效的容器整数坐标 X / Y / Z", NoticeTone.Warning)
                        return@OutlinedPillButton
                    }
                    runRpc("预览容器", {
                        RustBotApi.previewContainerAt(session.baseUrl, session.token, instanceId, x, y, z)
                    }) { worldMsg = summarizeJson(it) }
                },
                modifier = Modifier.fillMaxWidth(),
                enabled = !busy,
                fontSize = 12,
                verticalPadding = 8.dp,
            )
            if (!worldMsg.isNullOrBlank()) {
                ResultPreviewBox(worldMsg.orEmpty())
            }
        }
    }
}

@Composable
private fun RustStatTile(label: String, value: String, modifier: Modifier = Modifier) {
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(12.dp))
            .background(VmColors.Elev)
            .border(1.dp, VmColors.BorderSubtle, RoundedCornerShape(12.dp))
            .padding(vertical = 8.dp, horizontal = 6.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(value, fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, maxLines = 1, overflow = TextOverflow.Ellipsis)
        Text(label, fontSize = 10.sp, color = VmColors.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun RustCoordField(
    label: String,
    value: String,
    modifier: Modifier = Modifier,
    allowDecimal: Boolean = false,
    onChange: (String) -> Unit,
) {
    OutlinedTextField(
        value = value,
        onValueChange = { raw ->
            onChange(raw.filter { it.isDigit() || it == '-' || (allowDecimal && it == '.') })
        },
        modifier = modifier,
        singleLine = true,
        label = { Text(label, fontSize = 11.sp, maxLines = 1) },
        textStyle = TextStyle(fontSize = 13.sp, fontFamily = FontFamily.Monospace),
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Ascii),
        shape = RoundedCornerShape(12.dp),
        colors = vmTextFieldColors(),
    )
}

@Composable
private fun ResultPreviewBox(text: String) {
    Spacer(Modifier.height(8.dp))
    Box(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(VmColors.Elev)
            .border(1.dp, VmColors.BorderSubtle, RoundedCornerShape(10.dp))
            .padding(horizontal = 10.dp, vertical = 8.dp),
    ) {
        Text(
            text = text,
            fontSize = 11.sp,
            fontFamily = FontFamily.Monospace,
            color = VmColors.Sec,
            maxLines = 6,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

private fun followStateLabel(state: String): String = when (state.trim().lowercase()) {
    "idle" -> "空闲"
    "starting" -> "正在启动"
    "waiting_target" -> "等待目标上线"
    "target_offline" -> "目标已离开在线列表"
    "target_out_of_range" -> "目标超出视野（等待外部坐标）"
    "tpask_requested" -> "已发 /tpask 等待目标接受"
    "unmounting_sneak" -> "目标瞬移，先蹲下（Shift）恢复站立"
    "unmounting_stand" -> "已松开蹲下，等待起身准备传送"
    "target_entity_missing" -> "等待目标实体进入视野"
    "waiting_inventory" -> "等待背包同步"
    "switching_hand" -> "切换空手"
    "clearing_hand" -> "腾空主手"
    "no_empty_slot" -> "背包已满，无法空手"
    "in_range_waiting" -> "已到两格内，等待右键"
    "in_formation" -> "已在队形槽位到位"
    "interacting" -> "右键目标中"
    "riding" -> "已坐在目标头上"
    "dismounted" -> "掉落，重新追上去"
    "waiting_world" -> "等待世界区块开关"
    "waiting_chunks" -> "等待区块加载"
    "pathing" -> "寻路中"
    "pathing_partial" -> "部分寻路中"
    "path_failed" -> "寻路失败"
    "path_waiting" -> "等待重算路径"
    "respawned" -> "重生恢复中"
    "stopped" -> "已停止"
    "reconnecting" -> "重连中"
    "" -> "—"
    else -> state
}

private fun followFormationText(key: String): String = when (key.trim().lowercase()) {
    "stack" -> "叠罗汉坐头"
    "trail" -> "沿路一字"
    "crowd" -> "簇拥环绕"
    "line" -> "横排并列"
    "v_shape" -> "V字雁行"
    else -> key.ifBlank { "叠罗汉坐头" }
}

private fun followSourceLabel(source: String): String = when (source.trim().lowercase()) {
    "entity" -> "游戏内实时实体坐标"
    "external" -> "外部坐标（BlueMap）"
    "last_known" -> "最后实体坐标（短暂保留）"
    "none", "" -> "—"
    else -> source
}

private fun followStatusSummary(st: RustFollowStatus): String {
    val sb = StringBuilder()
    sb.append("玩家：").append(st.player.ifBlank { "—" })
    sb.append(" · 状态：").append(followStateLabel(st.state))
    if (st.ridingTarget) sb.append("（坐在头上）")
    st.distance?.let { sb.append(" · 距离 ").append(formatOneDecimal(it)).append(" 格") }
    sb.append("\n来源：").append(followSourceLabel(st.targetSource))
    sb.append(" · 右键 ").append(st.interactAttempts)
    sb.append(" 次 · 上车 ").append(st.mountCount)
    sb.append(" 次 · 掉落 ").append(st.dismountCount).append(" 次")
    if (st.useTpask) sb.append(" · tpask ").append(st.tpaskAttempts).append(" 次")
    if (st.lastError.isNotBlank()) sb.append("\n提示：").append(st.lastError)
    return sb.toString()
}

private fun boatNameZh(raw: String): String {
    val n = raw.trim().removePrefix("minecraft:").lowercase()
    return when (n) {
        "oak_boat" -> "橡木船"
        "oak_chest_boat" -> "橡木运输船"
        "spruce_boat" -> "云杉木船"
        "spruce_chest_boat" -> "云杉木运输船"
        "birch_boat" -> "白桦木船"
        "birch_chest_boat" -> "白桦木运输船"
        "jungle_boat" -> "丛林木船"
        "jungle_chest_boat" -> "丛林木运输船"
        "acacia_boat" -> "金合欢木船"
        "acacia_chest_boat" -> "金合欢木运输船"
        "cherry_boat" -> "樱花木船"
        "cherry_chest_boat" -> "樱花木运输船"
        "dark_oak_boat" -> "深色橡木船"
        "dark_oak_chest_boat" -> "深色橡木运输船"
        "pale_oak_boat" -> "苍白橡木船"
        "pale_oak_chest_boat" -> "苍白橡木运输船"
        "mangrove_boat" -> "红树木船"
        "mangrove_chest_boat" -> "红树木运输船"
        "poplar_boat" -> "杨木船"
        "poplar_chest_boat" -> "杨木运输船"
        "bamboo_raft" -> "竹筏"
        "bamboo_chest_raft" -> "运输竹筏"
        "minecart" -> "矿车"
        "" -> "船"
        else -> raw
    }
}

private fun formatOneDecimal(v: Double): String =
    if (v.isFinite()) String.format(Locale.US, "%.1f", v) else "—"

private fun summarizeJson(obj: JSONObject): String = try {
    val raw = obj.toString(2)
    if (raw.length > 360) raw.take(360) + "\n…" else raw
} catch (_: Exception) {
    obj.toString().take(360)
}
