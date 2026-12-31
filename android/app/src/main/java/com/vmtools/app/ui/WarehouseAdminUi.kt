package com.vmtools.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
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
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.Session
import com.vmtools.app.data.WarehouseGroup
import com.vmtools.app.data.WarehouseInfo
import com.vmtools.app.data.WarehouseZone
import com.vmtools.app.data.WarehouseApi
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * v0.9.0 · 仓库 CRUD + 仓库分组管理 + StorageZone 三维范围编辑的弹窗组件。
 *
 * 全部调用后端真实接口（backend/src/vmtools_next/api/routers/warehouse.py）：
 *  - 仓库：POST/PUT/DELETE /api/warehouses...
 *  - 分组：GET/POST/PUT/DELETE /api/warehouses/groups...
 *  - 区域：GET/POST/PUT/DELETE /api/warehouses/{warehouse_id}/zones...
 *
 * 复用 WarehouseScreen 的组件语言（VmColors / OutlinedTextField / AlertDialog）。
 */

/* ───────────────────────── 仓库新建 / 编辑弹窗 ───────────────────────── */

@Composable
fun WarehouseEditorDialog(
    session: Session,
    editing: WarehouseInfo?,
    onDismiss: () -> Unit,
    onSaved: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    val isEdit = editing != null
    var name by remember(editing?.warehouseId) { mutableStateOf(editing?.name ?: "") }
    var teleportCmd by remember(editing?.warehouseId) { mutableStateOf(editing?.teleportCmd ?: "") }
    var logisticsEnabled by remember(editing?.warehouseId) { mutableStateOf(editing?.logisticsEnabled ?: false) }
    var groupId by remember(editing?.warehouseId) { mutableStateOf(editing?.groupId ?: "") }
    var groups by remember { mutableStateOf<List<WarehouseGroup>>(emptyList()) }
    var showPicker by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    LaunchedEffect(Unit) {
        when (val r = withContext(Dispatchers.IO) { WarehouseApi.groups(session.baseUrl, session.token) }) {
            is ApiResult.Ok -> groups = r.data
            is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
        }
    }

    val groupName = groups.firstOrNull { it.id == groupId }?.name ?: if (groupId.isBlank()) "未分组" else "已选分组"

    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = VmColors.Bg,
        title = { Text(if (isEdit) "编辑仓库" else "新建仓库", fontSize = 18.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink) },
        text = {
            Column(Modifier.fillMaxWidth().heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
                OutlinedTextField(
                    value = name,
                    onValueChange = { name = it },
                    label = { Text("仓库名称", fontSize = 12.sp) },
                    singleLine = true,
                    colors = vmTextFieldColors(),
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(6.dp))
                OutlinedTextField(
                    value = teleportCmd,
                    onValueChange = { teleportCmd = it },
                    label = { Text("传送指令（可选，如 /res tp wh）", fontSize = 12.sp) },
                    singleLine = true,
                    colors = vmTextFieldColors(),
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(4.dp))
                VmSwitchRow(
                    title = "启用物流",
                    checked = logisticsEnabled,
                    onCheckedChange = { logisticsEnabled = it },
                )
                Spacer(Modifier.height(4.dp))
                Text("所属分组：$groupName", fontSize = 13.sp, color = VmColors.Sec)
                Spacer(Modifier.height(4.dp))
                OutlinedPillButton("选择分组", onClick = { showPicker = true }, fontSize = 12)
                if (!message.isNullOrBlank()) {
                    Spacer(Modifier.height(6.dp))
                    VmNoticeBanner(message ?: "", NoticeTone.Danger)
                }
            }
        },
        confirmButton = {
            TextButton(onClick = {
                if (busy) return@TextButton
                val n = name.trim()
                if (n.isEmpty()) {
                    message = "请填写仓库名称"
                    return@TextButton
                }
                busy = true
                message = null
                scope.launch {
                    val gid = groupId.takeIf { it.isNotBlank() }
                    val r = withContext(Dispatchers.IO) {
                        if (isEdit && editing != null) {
                            WarehouseApi.updateWarehouse(
                                session.baseUrl, session.token, editing.warehouseId, n, teleportCmd.trim(), gid, logisticsEnabled,
                            )
                        } else {
                            WarehouseApi.createWarehouse(session.baseUrl, session.token, n, teleportCmd.trim(), gid, logisticsEnabled)
                        }
                    }
                    busy = false
                    when (r) {
                        is ApiResult.Ok -> onSaved()
                        is ApiResult.Err -> {
                            if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                            else message = r.message
                        }
                    }
                }
            }) { Text(if (busy) "保存中…" else "保存", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("取消", color = VmColors.Sec) } },
    )

    if (showPicker) {
        AlertDialog(
            onDismissRequest = { showPicker = false },
            containerColor = VmColors.Bg,
            title = { Text("选择仓库分组", fontSize = 17.sp, fontWeight = FontWeight.Bold) },
            text = {
                Column(Modifier.fillMaxWidth().heightIn(max = 360.dp).verticalScroll(rememberScrollState())) {
                    WarehouseGroupPickRow("未分组", groupId.isBlank()) { groupId = ""; showPicker = false }
                    groups.forEach { g ->
                        WarehouseGroupPickRow(g.name.ifBlank { g.id }, groupId == g.id) { groupId = g.id; showPicker = false }
                    }
                    if (groups.isEmpty()) {
                        Text("暂无分组，可在「分组管理」里新建", fontSize = 12.sp, color = VmColors.Muted)
                    }
                }
            },
            confirmButton = { TextButton(onClick = { showPicker = false }) { Text("关闭") } },
        )
    }
}

@Composable
private fun WarehouseGroupPickRow(text: String, selected: Boolean, onClick: () -> Unit) {
    OutlinedPillButton(
        text = if (selected) "● 当前：$text" else "○ $text",
        onClick = onClick,
        modifier = Modifier.fillMaxWidth().padding(bottom = 4.dp),
        fontSize = 12,
        fg = if (selected) VmColors.AccentDeep else VmColors.Ink,
        bg = if (selected) VmColors.AccentSoft else VmColors.Elev,
    )
}

/* ───────────────────────── 仓库分组管理 ───────────────────────── */

@Composable
fun WarehouseGroupManagerDialog(
    session: Session,
    onDismiss: () -> Unit,
    onChanged: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var groups by remember { mutableStateOf<List<WarehouseGroup>>(emptyList()) }
    var reload by remember { mutableStateOf(0) }
    var editing by remember { mutableStateOf<WarehouseGroup?>(null) }
    var adding by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    LaunchedEffect(reload) {
        when (val r = withContext(Dispatchers.IO) { WarehouseApi.groups(session.baseUrl, session.token) }) {
            is ApiResult.Ok -> groups = r.data
            is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else message = r.message
        }
    }

    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = VmColors.Bg,
        title = { Text("仓库分组管理", fontSize = 18.sp, fontWeight = FontWeight.Bold) },
        text = {
            Column(Modifier.fillMaxWidth().heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
                Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                    OutlinedPillButton("＋ 新建分组", onClick = { adding = true }, fontSize = 12)
                    Spacer(Modifier.height(2.dp))
                    TextButton(onClick = { reload += 1 }) { Text("刷新", color = VmColors.AccentDeep) }
                }
                if (!message.isNullOrBlank()) VmNoticeBanner(message ?: "", NoticeTone.Danger)
                if (groups.isEmpty()) {
                    Text("暂无仓库分组", fontSize = 12.sp, color = VmColors.Muted)
                }
                groups.forEach { g ->
                    Spacer(Modifier.height(6.dp))
                    VmCard(padding = 10.dp, corner = 14.dp) {
                        Text(g.name.ifBlank { g.id }, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                        if (g.description.isNotBlank()) Text(g.description, fontSize = 11.sp, color = VmColors.Muted)
                        Text("排序 ${g.sortOrder} · 仓库 ${g.warehouseCount} 个", fontSize = 11.sp, color = VmColors.Muted)
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedPillButton("编辑", onClick = { editing = g }, fontSize = 11, modifier = Modifier.weight(1f))
                            OutlinedPillButton(
                                "删除",
                                onClick = {
                                    scope.launch {
                                        val r = withContext(Dispatchers.IO) {
                                            WarehouseApi.deleteGroup(session.baseUrl, session.token, g.id)
                                        }
                                        when (r) {
                                            is ApiResult.Ok -> { onChanged(); reload += 1 }
                                            is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else message = r.message
                                        }
                                    }
                                },
                                fg = VmColors.Danger, borderColor = VmColors.Danger.copy(alpha = 0.4f),
                                bg = VmColors.DangerBg, fontSize = 11, modifier = Modifier.weight(1f),
                            )
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("关闭", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold) } },
    )

    if (adding || editing != null) {
        WarehouseGroupEditDialog(
            session = session,
            editing = editing,
            onDismiss = { adding = false; editing = null },
            onSaved = { adding = false; editing = null; onChanged(); reload += 1 },
            onUnauthorized = onUnauthorized,
        )
    }
}

@Composable
private fun WarehouseGroupEditDialog(
    session: Session,
    editing: WarehouseGroup?,
    onDismiss: () -> Unit,
    onSaved: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var name by remember(editing?.id) { mutableStateOf(editing?.name ?: "") }
    var description by remember(editing?.id) { mutableStateOf(editing?.description ?: "") }
    var sortOrder by remember(editing?.id) { mutableStateOf((editing?.sortOrder ?: 0).toString()) }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = VmColors.Bg,
        title = { Text(if (editing == null) "新建分组" else "编辑分组", fontSize = 17.sp, fontWeight = FontWeight.Bold) },
        text = {
            Column(Modifier.fillMaxWidth()) {
                OutlinedTextField(name, { name = it }, label = { Text("分组名称") }, singleLine = true,
                    colors = vmTextFieldColors(), modifier = Modifier.fillMaxWidth())
                Spacer(Modifier.height(4.dp))
                OutlinedTextField(description, { description = it }, label = { Text("描述（可选）") }, colors = vmTextFieldColors(),
                    modifier = Modifier.fillMaxWidth())
                Spacer(Modifier.height(4.dp))
                OutlinedTextField(sortOrder, { sortOrder = it }, label = { Text("排序（数字，越小越前）") }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Text), colors = vmTextFieldColors(),
                    modifier = Modifier.fillMaxWidth())
                if (!message.isNullOrBlank()) { Spacer(Modifier.height(4.dp)); VmNoticeBanner(message ?: "", NoticeTone.Danger) }
            }
        },
        confirmButton = {
            TextButton(onClick = {
                if (busy) return@TextButton
                val n = name.trim()
                if (n.isEmpty()) { message = "请填写分组名称"; return@TextButton }
                val sortRaw = sortOrder.trim()
                val so = if (sortRaw.isEmpty()) 0 else sortRaw.toIntOrNull()
                if (so == null) { message = "排序必须是整数"; return@TextButton }
                busy = true
                scope.launch {
                    val r = withContext(Dispatchers.IO) {
                        if (editing == null) WarehouseApi.createGroup(session.baseUrl, session.token, n, description.trim(), so)
                        else WarehouseApi.updateGroup(session.baseUrl, session.token, editing.id, n, description.trim(), so)
                    }
                    busy = false
                    when (r) {
                        is ApiResult.Ok -> onSaved()
                        is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else message = r.message
                    }
                }
            }) { Text("保存", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("取消") } },
    )
}

/* ───────────────────────── StorageZone 三维范围 ───────────────────────── */

@Composable
fun WarehouseZonesSection(
    session: Session,
    warehouseId: String,
    onUnauthorized: (String) -> Unit,
) {
    var state by remember(warehouseId) { mutableStateOf<UiState<List<WarehouseZone>>>(UiState.Loading) }
    var reload by remember(warehouseId) { mutableStateOf(0) }
    var showCreate by remember(warehouseId) { mutableStateOf(false) }
    var editingZone by remember(warehouseId) { mutableStateOf<WarehouseZone?>(null) }
    var message by remember(warehouseId) { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    LaunchedEffect(warehouseId, reload) {
        if (state !is UiState.Success) state = UiState.Loading
        when (val r = withContext(Dispatchers.IO) { WarehouseApi.zones(session.baseUrl, session.token, warehouseId) }) {
            is ApiResult.Ok -> state = UiState.Success(r.data)
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else state = UiState.Error(r.message)
            }
        }
    }

    SectionTitle(
        title = "StorageZone 三维范围",
        actionLabel = "＋ 新建区域",
        onAction = { showCreate = true },
    )
    when (val s = state) {
        is UiState.Loading -> VmCard { LoadingView() }
        is UiState.Error -> VmCard { ErrorView(s.message, onRetry = { reload += 1 }) }
        is UiState.Success -> {
            if (s.data.isEmpty()) {
                VmCard { EmptyView("暂无 StorageZone 区域", hint = "点右上「＋ 新建区域」配置三维范围") }
            } else {
                s.data.forEach { zone ->
                    VmCard(modifier = Modifier.padding(bottom = 8.dp), padding = 12.dp, corner = 16.dp) {
                        Text(zone.name.ifBlank { "未命名区域" }, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                        Text(
                            "X ${zone.rangeMinX} ~ ${zone.rangeMaxX} · Y ${zone.rangeMinY} ~ ${zone.rangeMaxY} · Z ${zone.rangeMinZ} ~ ${zone.rangeMaxZ}",
                            fontSize = 12.sp,
                            color = VmColors.Sec,
                        )
                        Spacer(Modifier.height(4.dp))
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedPillButton("编辑", onClick = { editingZone = zone }, fontSize = 11, modifier = Modifier.weight(1f))
                            OutlinedPillButton(
                                "删除",
                                onClick = {
                                    scope.launch {
                                        val r = withContext(Dispatchers.IO) {
                                            WarehouseApi.deleteZone(session.baseUrl, session.token, warehouseId, zone.zoneId)
                                        }
                                        when (r) {
                                            is ApiResult.Ok -> { message = "已删除区域 ${zone.name}"; reload += 1 }
                                            is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else message = r.message
                                        }
                                    }
                                },
                                fg = VmColors.Danger, borderColor = VmColors.Danger.copy(alpha = 0.4f), bg = VmColors.DangerBg,
                                fontSize = 11, modifier = Modifier.weight(1f),
                            )
                        }
                    }
                }
            }
            if (!message.isNullOrBlank()) VmNoticeBanner(message ?: "", NoticeTone.Info)
        }
    }

    if (showCreate || editingZone != null) {
        WarehouseZoneEditDialog(
            session = session,
            warehouseId = warehouseId,
            editing = editingZone,
            onDismiss = { showCreate = false; editingZone = null },
            onSaved = { showCreate = false; editingZone = null; reload += 1 },
            onUnauthorized = onUnauthorized,
        )
    }
}

@Composable
private fun WarehouseZoneEditDialog(
    session: Session,
    warehouseId: String,
    editing: WarehouseZone?,
    onDismiss: () -> Unit,
    onSaved: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var name by remember(editing?.zoneId) { mutableStateOf(editing?.name ?: "") }
    var minX by remember(editing?.zoneId) { mutableStateOf((editing?.rangeMinX ?: 0).toString()) }
    var minY by remember(editing?.zoneId) { mutableStateOf((editing?.rangeMinY ?: 0).toString()) }
    var minZ by remember(editing?.zoneId) { mutableStateOf((editing?.rangeMinZ ?: 0).toString()) }
    var maxX by remember(editing?.zoneId) { mutableStateOf((editing?.rangeMaxX ?: 0).toString()) }
    var maxY by remember(editing?.zoneId) { mutableStateOf((editing?.rangeMaxY ?: 0).toString()) }
    var maxZ by remember(editing?.zoneId) { mutableStateOf((editing?.rangeMaxZ ?: 0).toString()) }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = VmColors.Bg,
        title = { Text(if (editing == null) "新建 StorageZone" else "编辑 StorageZone", fontSize = 17.sp, fontWeight = FontWeight.Bold) },
        text = {
            Column(Modifier.fillMaxWidth().heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
                OutlinedTextField(name, { name = it }, label = { Text("区域名称") }, singleLine = true,
                    colors = vmTextFieldColors(), modifier = Modifier.fillMaxWidth())
                Spacer(Modifier.height(4.dp))
                Text("范围最小角（x, y, z）", fontSize = 12.sp, color = VmColors.Muted)
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    IntField(minX, { minX = it }, "minX", Modifier.weight(1f))
                    IntField(minY, { minY = it }, "minY", Modifier.weight(1f))
                    IntField(minZ, { minZ = it }, "minZ", Modifier.weight(1f))
                }
                Spacer(Modifier.height(4.dp))
                Text("范围最大角（x, y, z）", fontSize = 12.sp, color = VmColors.Muted)
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    IntField(maxX, { maxX = it }, "maxX", Modifier.weight(1f))
                    IntField(maxY, { maxY = it }, "maxY", Modifier.weight(1f))
                    IntField(maxZ, { maxZ = it }, "maxZ", Modifier.weight(1f))
                }
                if (!message.isNullOrBlank()) { Spacer(Modifier.height(4.dp)); VmNoticeBanner(message ?: "", NoticeTone.Danger) }
            }
        },
        confirmButton = {
            TextButton(onClick = {
                if (busy) return@TextButton
                val x1 = minX.toIntOrNull(); val y1 = minY.toIntOrNull(); val z1 = minZ.toIntOrNull()
                val x2 = maxX.toIntOrNull(); val y2 = maxY.toIntOrNull(); val z2 = maxZ.toIntOrNull()
                if (x1 == null || y1 == null || z1 == null || x2 == null || y2 == null || z2 == null) {
                    message = "坐标必须是整数"
                    return@TextButton
                }
                if (x1 > x2 || y1 > y2 || z1 > z2) {
                    message = "最小角不能大于最大角"
                    return@TextButton
                }
                busy = true
                scope.launch {
                    val r = withContext(Dispatchers.IO) {
                        if (editing == null) {
                            WarehouseApi.createZone(session.baseUrl, session.token, warehouseId, name.trim(), x1, y1, z1, x2, y2, z2)
                        } else {
                            WarehouseApi.updateZone(session.baseUrl, session.token, warehouseId, editing.zoneId, name.trim(), x1, y1, z1, x2, y2, z2)
                        }
                    }
                    busy = false
                    when (r) {
                        is ApiResult.Ok -> onSaved()
                        is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else message = r.message
                    }
                }
            }) { Text(if (busy) "保存中…" else "保存", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("取消") } },
    )
}

@Composable
private fun IntField(value: String, onChange: (String) -> Unit, label: String, modifier: Modifier = Modifier) {
    OutlinedTextField(
        value = value,
        // 坐标大量为负数：使用文本键盘并允许首位负号，避免 Number 键盘缺少负号导致无法输入
        onValueChange = { raw ->
            val filtered = buildString {
                raw.forEachIndexed { index, ch ->
                    if (ch.isDigit() || (ch == '-' && index == 0)) append(ch)
                }
            }
            onChange(filtered)
        },
        label = { Text(label, fontSize = 10.sp) },
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Text),
        colors = vmTextFieldColors(),
        modifier = modifier,
    )
}

/* ───────────────────────── 删除仓库确认 ───────────────────────── */

@Composable
fun WarehouseDeleteConfirmDialog(
    session: Session,
    warehouseId: String,
    onDismiss: () -> Unit,
    onDeleted: () -> Unit,
    onUnauthorized: (String) -> Unit,
) {
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()

    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = VmColors.Bg,
        title = { Text("删除仓库？", fontSize = 17.sp, fontWeight = FontWeight.Bold) },
        text = {
            Column(Modifier.fillMaxWidth()) {
                Text("删除后该仓库及其扫描对比记录将被清除，此操作无法撤销。", fontSize = 13.sp, color = VmColors.Sec)
                if (!message.isNullOrBlank()) { Spacer(Modifier.height(4.dp)); VmNoticeBanner(message ?: "", NoticeTone.Danger) }
            }
        },
        confirmButton = {
            TextButton(onClick = {
                if (busy) return@TextButton
                busy = true
                scope.launch {
                    val r = withContext(Dispatchers.IO) {
                        WarehouseApi.deleteWarehouse(session.baseUrl, session.token, warehouseId)
                    }
                    busy = false
                    when (r) {
                        is ApiResult.Ok -> onDeleted()
                        is ApiResult.Err -> if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else message = r.message
                    }
                }
            }) { Text(if (busy) "删除中…" else "确认删除", color = VmColors.Danger, fontWeight = FontWeight.SemiBold) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("取消") } },
    )
}
