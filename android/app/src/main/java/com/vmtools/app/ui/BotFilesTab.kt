package com.vmtools.app.ui

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import android.util.Base64
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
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
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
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
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.BotFileContent
import com.vmtools.app.data.BotFileEntry
import com.vmtools.app.data.BotFileList
import com.vmtools.app.data.BotManageApi
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.util.Locale

/**
 * v0.3.0 文件 tab（网页 MccFileManagerPanel 的手机移植）：
 * - GET /api/mcc/instances/{id}/files?path= → 面包屑 + 文件列表；点目录进入、返回上级
 * - 点文本文件 → GET .../files/content → 编辑 → PUT .../files/content → 显示 save 的 diff 摘要
 * - 新建文件 POST .../files、新建目录 POST .../directories、重命名 POST .../files/rename、删除 DELETE .../files
 * - 下载 GET .../files/download → contentBase64 解码写到 filesDir 并提示路径
 * - 上传：系统文件选择器（GetContent）→ 读 bytes → android.util.Base64 → POST .../files/upload
 * - 403 → 显示「你没有权限访问此实例的文件」；401 → onUnauthorized；其它错误中文提示，不崩溃
 */
@Composable
fun BotFilesTab(
    session: Session,
    item: MfBotItem,
    onUnauthorized: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val iid = item.instanceId
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    var currentPath by remember(iid) { mutableStateOf("") }
    var reload by remember(iid) { mutableStateOf(0) }
    var listState by remember(iid) { mutableStateOf<UiState<BotFileList>>(UiState.Loading) }
    var permissionDenied by remember(iid) { mutableStateOf(false) }

    // 当前打开的文本文件（编辑器）
    var editing by remember(iid) { mutableStateOf<BotFileContent?>(null) }
    var editorContent by remember(iid) { mutableStateOf("") }
    var editorLoading by remember(iid) { mutableStateOf(false) }
    var lastDiff by remember(iid) { mutableStateOf("") }

    // 页内提示
    var message by remember(iid) { mutableStateOf<String?>(null) }
    var errorMsg by remember(iid) { mutableStateOf<String?>(null) }
    var busy by remember(iid) { mutableStateOf(false) }
    var downloadingPath by remember(iid) { mutableStateOf<String?>(null) }
    var uploadBusy by remember(iid) { mutableStateOf(false) }

    // 新建文件 / 新建目录 / 重命名 共用的输入弹窗状态
    var dialogKind by remember(iid) { mutableStateOf<String?>(null) }
    var dialogSource by remember(iid) { mutableStateOf("") }
    var dialogBusy by remember(iid) { mutableStateOf(false) }
    var dialogError by remember(iid) { mutableStateOf<String?>(null) }
    var deletePath by remember(iid) { mutableStateOf<String?>(null) }

    /** 统一错误处理：401 跳登录、403 显示无权限页、其它走页内错误条。 */
    fun reportError(r: ApiResult.Err, prefix: String) {
        when {
            r.code == 401 -> onUnauthorized("登录已过期，请重新登录")
            r.code == 403 -> permissionDenied = true
            else -> errorMsg = "$prefix：${r.message}"
        }
    }

    fun clearEditor() {
        editing = null
        editorContent = ""
        lastDiff = ""
        editorLoading = false
    }

    fun openDirectory(path: String) {
        clearEditor()
        message = null
        errorMsg = null
        currentPath = path
    }

    fun startDownload(path: String) {
        if (downloadingPath != null) return
        downloadingPath = path
        message = null
        errorMsg = null
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                BotManageApi.downloadFile(session.baseUrl, session.token, iid, path)
            }
            downloadingPath = null
            when (r) {
                is ApiResult.Ok -> {
                    try {
                        val bytes = Base64.decode(r.data.contentBase64, Base64.DEFAULT)
                        val safeName = r.data.downloadName.ifBlank { r.data.name }
                            .ifBlank { path.substringAfterLast('/') }.ifBlank { "download.bin" }
                        val dir = File(context.filesDir, "downloads")
                        if (!dir.exists()) dir.mkdirs()
                        val out = File(dir, safeName)
                        out.writeBytes(bytes)
                        message = "已下载到：${out.absolutePath}"
                    } catch (e: Exception) {
                        errorMsg = "下载失败：${e.message ?: "保存文件出错"}"
                    }
                }
                is ApiResult.Err -> reportError(r, "下载失败")
            }
        }
    }

    fun openFile(file: BotFileEntry) {
        if (file.type == "directory") {
            openDirectory(file.path)
            return
        }
        if (!file.editable) {
            if (file.downloadable) startDownload(file.path) else message = "该文件不可在线编辑或下载"
            return
        }
        clearEditor()
        message = null
        errorMsg = null
        editorLoading = true
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                BotManageApi.readFile(session.baseUrl, session.token, iid, file.path)
            }
            editorLoading = false
            when (r) {
                is ApiResult.Ok -> {
                    editing = r.data
                    editorContent = r.data.content
                    lastDiff = ""
                }
                is ApiResult.Err -> reportError(r, "读取文件失败")
            }
        }
    }

    fun saveEditing() {
        val e = editing ?: return
        if (busy) return
        busy = true
        message = null
        errorMsg = null
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                BotManageApi.saveFile(session.baseUrl, session.token, iid, e.path, editorContent)
            }
            busy = false
            when (r) {
                is ApiResult.Ok -> {
                    lastDiff = r.data.diff ?: ""
                    message = if (r.data.maskedSecretsPreserved) "文件已保存，脱敏密钥已保留原值" else "文件已保存"
                    editing = e.copy(size = r.data.size ?: e.size)
                }
                is ApiResult.Err -> reportError(r, "保存失败")
            }
        }
    }

    fun submitDialog(raw: String) {
        val path = raw.trim()
        if (path.isEmpty()) {
            dialogError = "请输入路径"
            return
        }
        val kind = dialogKind ?: return
        if (dialogBusy) return
        dialogBusy = true
        dialogError = null
        scope.launch {
            val r: ApiResult<*> = withContext(Dispatchers.IO) {
                when (kind) {
                    "newFile" -> BotManageApi.createFile(session.baseUrl, session.token, iid, path, "")
                    "newDir" -> BotManageApi.createDirectory(session.baseUrl, session.token, iid, path)
                    else -> BotManageApi.renameFile(session.baseUrl, session.token, iid, dialogSource, path)
                }
            }
            dialogBusy = false
            when (r) {
                is ApiResult.Ok -> {
                    if (kind == "rename" && editing?.path == dialogSource) clearEditor()
                    dialogKind = null
                    message = when (kind) {
                        "newFile" -> "文件已创建"
                        "newDir" -> "目录已创建"
                        else -> "文件已重命名"
                    }
                    reload += 1
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                    else if (r.code == 403) {
                        permissionDenied = true
                        dialogKind = null
                    } else dialogError = "操作失败：${r.message}"
                }
            }
        }
    }

    // 系统文件选择器：选中的文件读 bytes → Base64 → POST files/upload（与网页 1MB 上限同口径）
    val uploadLauncher = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (uri != null && !uploadBusy) {
            uploadBusy = true
            message = null
            errorMsg = null
            scope.launch {
                try {
                    val bytes = withContext(Dispatchers.IO) {
                        context.contentResolver.openInputStream(uri)?.use { it.readBytes() } ?: ByteArray(0)
                    }
                    if (bytes.isEmpty()) {
                        errorMsg = "读取所选文件失败：文件为空"
                    } else if (bytes.size > 1024 * 1024) {
                        errorMsg = "文件过大（${bytes.size / 1024} KB），在线写入上限 1 MB，请用其他方式传输"
                    } else {
                        val name = queryDisplayName(context, uri)
                            ?: uri.lastPathSegment?.substringAfterLast('/') ?: "upload.bin"
                        val target = if (currentPath.isBlank()) name else "$currentPath/$name"
                        val b64 = Base64.encodeToString(bytes, Base64.NO_WRAP)
                        val r = withContext(Dispatchers.IO) {
                            BotManageApi.uploadFile(session.baseUrl, session.token, iid, target, b64, false)
                        }
                        when (r) {
                            is ApiResult.Ok -> {
                                message = "文件已上传：$target"
                                reload += 1
                            }
                            is ApiResult.Err -> reportError(r, "上传失败")
                        }
                    }
                } catch (e: Exception) {
                    errorMsg = "上传失败：${e.message ?: "读取所选文件出错"}"
                }
                uploadBusy = false
            }
        }
    }

    LaunchedEffect(iid, currentPath, reload) {
        permissionDenied = false
        listState = UiState.Loading
        val r = withContext(Dispatchers.IO) {
            BotManageApi.listFiles(session.baseUrl, session.token, iid, currentPath)
        }
        when (r) {
            is ApiResult.Ok -> {
                listState = UiState.Success(r.data)
                permissionDenied = false
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                else if (r.code == 403) permissionDenied = true
                else listState = UiState.Error(r.message)
            }
        }
    }

    Column(modifier = modifier.fillMaxWidth().padding(bottom = 24.dp)) {
        if (permissionDenied) {
            FilePermissionDenied(onRetry = { reload += 1 })
        } else {
            // 面包屑（来自 GET files 的 breadcrumbs；root → 根目录）
            val crumbs = when (val s = listState) {
                is UiState.Success -> s.data.breadcrumbs
                else -> emptyList()
            }
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                if (crumbs.isEmpty()) {
                    Text("根目录", fontSize = 13.sp, color = VmColors.Muted, modifier = Modifier.padding(vertical = 10.dp))
                } else {
                    crumbs.forEachIndexed { index, c ->
                        if (index > 0) Text(" / ", fontSize = 13.sp, color = VmColors.Muted)
                        Box(
                            Modifier.heightIn(min = 44.dp).clickable { if (c.path != currentPath) openDirectory(c.path) }
                                .padding(horizontal = 4.dp),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                if (c.name == "root") "根目录" else c.name,
                                fontSize = 13.sp,
                                color = if (c.path == currentPath) VmColors.Ink else VmColors.Accent,
                            )
                        }
                    }
                }
            }

            // 工具栏
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(bottom = 6.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                FileToolButton("新建文件") { dialogKind = "newFile"; dialogSource = ""; dialogError = null }
                FileToolButton("新建目录") { dialogKind = "newDir"; dialogSource = ""; dialogError = null }
                FileToolButton(if (uploadBusy) "上传中…" else "上传", enabled = !uploadBusy) {
                    uploadLauncher.launch("*/*")
                }
                FileToolButton("刷新") { reload += 1 }
                if (currentPath.isNotBlank()) {
                    FileToolButton("↑ 返回上级") { openDirectory(currentPath.substringBeforeLast('/', "")) }
                }
            }

            val msg = message
            if (!msg.isNullOrBlank()) FileNotice(msg, danger = false)
            val err = errorMsg
            if (!err.isNullOrBlank()) FileNotice(err, danger = true)

            when (val s = listState) {
                is UiState.Loading -> LoadingView()
                is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
                is UiState.Success -> {
                    Text(
                        "共 ${s.data.items.size} 项 · 当前目录：/${s.data.path}",
                        fontSize = 11.sp,
                        color = VmColors.Muted,
                        modifier = Modifier.padding(start = 2.dp, bottom = 6.dp),
                    )
                    if (s.data.items.isEmpty()) {
                        EmptyView("此目录为空")
                    } else {
                        s.data.items.forEach { f ->
                            FileEntryRow(
                                file = f,
                                downloading = downloadingPath == f.path,
                                onOpen = { openFile(f) },
                                onDownload = { startDownload(f.path) },
                                onRename = { dialogKind = "rename"; dialogSource = f.path; dialogError = null },
                                onDelete = { deletePath = f.path },
                            )
                        }
                    }
                }
            }

            if (editorLoading) {
                Box(
                    Modifier.fillMaxWidth().padding(vertical = 16.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text("文件读取中…", fontSize = 12.sp, color = VmColors.Muted)
                }
            }
            val ed = editing
            if (ed != null && !editorLoading) {
                Spacer(Modifier.height(4.dp))
                VmCard(padding = 12.dp) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            ed.path,
                            fontSize = 12.sp,
                            fontFamily = FontFamily.Monospace,
                            color = VmColors.Sec,
                            modifier = Modifier.weight(1f),
                        )
                        if (ed.masked) SmallTag("敏感字段已脱敏", fg = VmColors.Warning, bg = VmColors.WarningBg)
                    }
                    Text(
                        "${ed.language.ifBlank { "文本" }} · ${botFilesFormatSize(ed.size)}",
                        fontSize = 11.sp,
                        color = VmColors.Muted,
                    )
                    Spacer(Modifier.height(6.dp))
                    OutlinedTextField(
                        value = editorContent,
                        onValueChange = { editorContent = it },
                        modifier = Modifier.fillMaxWidth(),
                        textStyle = TextStyle(fontFamily = FontFamily.Monospace, fontSize = 12.sp),
                        minLines = 8,
                        maxLines = 20,
                    )
                    Spacer(Modifier.height(8.dp))
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        PillButton(
                            text = "保存",
                            onClick = { saveEditing() },
                            modifier = Modifier.weight(1f).heightIn(min = 44.dp),
                            enabled = !busy,
                            fontSize = 14,
                        )
                        FileToolButton("重命名") { dialogKind = "rename"; dialogSource = ed.path; dialogError = null }
                        FileToolButton("删除", danger = true) { deletePath = ed.path }
                        FileToolButton("关闭") { clearEditor() }
                    }
                    if (lastDiff.isNotBlank()) {
                        Box(
                            Modifier.fillMaxWidth().padding(top = 8.dp).clip(RoundedCornerShape(12.dp))
                                .background(VmColors.DarkPreview).padding(10.dp),
                        ) {
                            Text(
                                "保存结果 diff：\n${lastDiff.take(2000)}",
                                fontSize = 11.sp,
                                color = VmColors.White,
                                fontFamily = FontFamily.Monospace,
                            )
                        }
                    }
                }
            }
        }
    }

    val dk = dialogKind
    if (dk != null) {
        FileInputDialog(
            title = when (dk) {
                "newFile" -> "新建文件"
                "newDir" -> "新建目录"
                else -> "重命名文件"
            },
            initial = when (dk) {
                "rename" -> dialogSource
                else -> if (currentPath.isBlank()) "" else "$currentPath/"
            },
            placeholder = when (dk) {
                "newFile" -> "输入相对路径，如 notes.txt"
                "newDir" -> "输入目录相对路径，如 config"
                else -> "输入新相对路径"
            },
            confirmLabel = when (dk) {
                "newFile" -> "创建"
                "newDir" -> "创建"
                else -> "重命名"
            },
            busy = dialogBusy,
            error = dialogError,
            onDismiss = { if (!dialogBusy) { dialogKind = null; dialogError = null } },
            onConfirm = { text -> submitDialog(text) },
        )
    }

    val dp = deletePath
    if (dp != null) {
        AlertDialog(
            onDismissRequest = { if (!busy) deletePath = null },
            title = { Text("确认删除") },
            text = { Text("确认删除 $dp？删除后不可恢复。") },
            confirmButton = {
                TextButton(
                    onClick = {
                        if (!busy) {
                            busy = true
                            message = null
                            errorMsg = null
                            scope.launch {
                                val r = withContext(Dispatchers.IO) {
                                    BotManageApi.deleteFile(session.baseUrl, session.token, iid, dp)
                                }
                                busy = false
                                deletePath = null
                                when (r) {
                                    is ApiResult.Ok -> {
                                        if (editing?.path == dp) clearEditor()
                                        message = "文件已删除"
                                        reload += 1
                                    }
                                    is ApiResult.Err -> reportError(r, "删除失败")
                                }
                            }
                        }
                    },
                    enabled = !busy,
                ) { Text("确认删除", color = VmColors.Danger) }
            },
            dismissButton = { TextButton(onClick = { deletePath = null }, enabled = !busy) { Text("取消") } },
        )
    }
}

/** 403 无权限页（文案按验收点 E5 原样）。 */
@Composable
private fun FilePermissionDenied(onRetry: () -> Unit) {
    Column(
        Modifier.fillMaxWidth().padding(horizontal = 24.dp, vertical = 48.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text("你没有权限访问此实例的文件", fontSize = 18.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
        Spacer(Modifier.height(8.dp))
        Text(
            "只有实例创建者才能查看和管理文件，你可以联系创建者添加权限",
            fontSize = 13.sp,
            color = VmColors.Muted,
        )
        Spacer(Modifier.height(14.dp))
        PillButton("重试", onClick = onRetry)
    }
}

/** 文件时间/大小等格式化：B / KB / MB。 */
private fun botFilesFormatSize(size: Long): String = when {
    size < 1024 -> "$size B"
    size < 1024 * 1024 -> String.format(Locale.US, "%.1f KB", size / 1024.0)
    else -> String.format(Locale.US, "%.1f MB", size / 1024.0 / 1024.0)
}

/** 上传的 content Uri → 文件名（查 OpenableColumns.DISPLAY_NAME，失败返回 null）。 */
private fun queryDisplayName(context: Context, uri: Uri): String? {
    return try {
        context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) c.getString(0) else null
        }
    } catch (_: Exception) {
        null
    }
}

/** 文件 tab 顶部操作按钮（≥44dp 触控高度）。 */
@Composable
private fun FileToolButton(
    text: String,
    danger: Boolean = false,
    enabled: Boolean = true,
    onClick: () -> Unit,
) {
    val shape = RoundedCornerShape(12.dp)
    Box(
        Modifier.heightIn(min = 44.dp).clip(shape)
            .background(VmColors.Elev)
            .border(1.dp, if (danger) VmColors.Danger.copy(alpha = 0.5f) else VmColors.Border, shape)
            .clickable(enabled = enabled, onClick = onClick)
            .padding(horizontal = 10.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text,
            fontSize = 12.sp,
            color = if (!enabled) VmColors.Muted else if (danger) VmColors.Danger else VmColors.Ink,
            fontWeight = FontWeight.SemiBold,
        )
    }
}

/** 页内成功 / 失败提示条。 */
@Composable
private fun FileNotice(text: String, danger: Boolean) {
    Box(
        Modifier.fillMaxWidth().padding(vertical = 4.dp).clip(RoundedCornerShape(12.dp))
            .background(if (danger) VmColors.DangerBg else VmColors.SuccessBg).padding(10.dp),
    ) {
        Text(text, fontSize = 12.sp, color = if (danger) VmColors.Danger else VmColors.Success)
    }
}

/** 文件列表一行：名称/类型/大小 + 打开 + 下载/重命名/删除。 */
@Composable
private fun FileEntryRow(
    file: BotFileEntry,
    downloading: Boolean,
    onOpen: () -> Unit,
    onDownload: () -> Unit,
    onRename: () -> Unit,
    onDelete: () -> Unit,
) {
    val shape = RoundedCornerShape(16.dp)
    Column(
        Modifier.fillMaxWidth().padding(bottom = 8.dp).clip(shape).background(VmColors.Card)
            .border(1.dp, VmColors.Border, shape).clickable(onClick = onOpen)
            .padding(start = 12.dp, end = 8.dp, top = 10.dp, bottom = 2.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            SmallTag(
                if (file.type == "directory") "目录"
                else file.language.uppercase(Locale.US).ifBlank { "文件" }.take(4),
            )
            Column(Modifier.weight(1f).padding(horizontal = 8.dp)) {
                Text(file.name, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                Text(
                    if (file.type == "directory") "目录"
                    else "${botFilesFormatSize(file.size)} · ${file.language.ifBlank { "—" }}",
                    fontSize = 11.sp,
                    color = VmColors.Muted,
                )
            }
            Text(if (file.type == "directory") "进入 ›" else "编辑 ›", fontSize = 12.sp, color = VmColors.Accent)
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End, verticalAlignment = Alignment.CenterVertically) {
            if (file.type != "directory" && file.downloadable) {
                FileToolButton(if (downloading) "下载中…" else "下载", enabled = !downloading, onClick = onDownload)
            }
            FileToolButton("重命名", onClick = onRename)
            if (file.type != "directory") FileToolButton("删除", danger = true, onClick = onDelete)
        }
    }
}

/** 新建文件 / 新建目录 / 重命名 三用输入弹窗。 */
@Composable
private fun FileInputDialog(
    title: String,
    initial: String,
    placeholder: String,
    confirmLabel: String,
    busy: Boolean,
    error: String?,
    onDismiss: () -> Unit,
    onConfirm: (String) -> Unit,
) {
    var text by remember(initial) { mutableStateOf(initial) }
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text(title) },
        text = {
            Column {
                OutlinedTextField(
                    value = text,
                    onValueChange = { text = it },
                    placeholder = { Text(placeholder, fontSize = 12.sp, color = VmColors.Muted) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                if (!error.isNullOrBlank()) {
                    Text(error, fontSize = 12.sp, color = VmColors.Danger, modifier = Modifier.padding(top = 4.dp))
                }
            }
        },
        confirmButton = {
            TextButton(onClick = { onConfirm(text) }, enabled = !busy) { Text(confirmLabel) }
        },
        dismissButton = { TextButton(onClick = onDismiss, enabled = !busy) { Text("取消") } },
    )
}
