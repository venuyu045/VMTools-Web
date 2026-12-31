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
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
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
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.R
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
 * 文件管理 Tab（优化版）：
 * - 每行文件告别「下方 3 个带框大按钮」，收口为清爽单行 + 右侧「⋮」菜单（下载/重命名/删除）；
 * - 文件夹/文件统一矢量图标，点击行即进入目录或打开编辑；
 * - 顶部面包屑 + 精简工具行清晰直观。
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

    var editing by remember(iid) { mutableStateOf<BotFileContent?>(null) }
    var editorContent by remember(iid) { mutableStateOf("") }
    var editorLoading by remember(iid) { mutableStateOf(false) }
    var lastDiff by remember(iid) { mutableStateOf("") }
    var editorMenu by remember(iid) { mutableStateOf(false) }

    var message by remember(iid) { mutableStateOf<String?>(null) }
    var errorMsg by remember(iid) { mutableStateOf<String?>(null) }
    var busy by remember(iid) { mutableStateOf(false) }
    var downloadingPath by remember(iid) { mutableStateOf<String?>(null) }
    var uploadBusy by remember(iid) { mutableStateOf(false) }

    var dialogKind by remember(iid) { mutableStateOf<String?>(null) }
    var dialogSource by remember(iid) { mutableStateOf("") }
    var dialogBusy by remember(iid) { mutableStateOf(false) }
    var dialogError by remember(iid) { mutableStateOf<String?>(null) }
    var deletePath by remember(iid) { mutableStateOf<String?>(null) }
    var infoTarget by remember(iid) { mutableStateOf<BotFileEntry?>(null) }
    var openFileSeq by remember(iid) { mutableStateOf(0) }

    fun reportError(r: ApiResult.Err, prefix: String) {
        when {
            r.code == 401 -> onUnauthorized("登录已过期，请重新登录")
            // 单次操作（保存/上传/重命名等）的 403 只提示该操作被拒绝，
            // 不能把整个文件浏览器替换成「无权限访问」空态（只有列表加载 403 才代表实例级无权限）。
            r.code == 403 -> errorMsg = "$prefix：没有权限执行该操作"
            else -> errorMsg = "$prefix：${r.message}"
        }
    }

    fun clearEditor() {
        openFileSeq += 1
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
            when (r) {
                is ApiResult.Ok -> {
                    val saved = withContext(Dispatchers.IO) {
                        runCatching {
                            val bytes = Base64.decode(r.data.contentBase64, Base64.DEFAULT)
                            val rawName = r.data.downloadName.ifBlank { r.data.name }
                                .ifBlank { path.substringAfterLast('/') }.ifBlank { "download.bin" }
                            // 防路径遍历：剥离任何目录分隔符与 .. 片段，并校验 canonicalPath 前缀
                            val safeName = rawName.replace('\\', '/').substringAfterLast('/')
                                .replace("..", "_").ifBlank { "download.bin" }
                            val dir = File(context.filesDir, "downloads")
                            if (!dir.exists()) dir.mkdirs()
                            val out = File(dir, safeName)
                            val dirCanon = dir.canonicalPath + File.separator
                            if (!out.canonicalPath.startsWith(dirCanon)) {
                                throw SecurityException("非法文件名")
                            }
                            out.writeBytes(bytes)
                            out.absolutePath
                        }
                    }
                    downloadingPath = null
                    saved.onSuccess { message = "已下载到：$it" }
                        .onFailure { e -> errorMsg = "下载失败：${e.message ?: "保存文件出错"}" }
                }
                is ApiResult.Err -> {
                    downloadingPath = null
                    reportError(r, "下载失败")
                }
            }
        }
    }

    fun openFile(file: BotFileEntry) {
        if (file.type == "directory") {
            openDirectory(file.path)
            return
        }
        // 综合判定：禁止二进制/可执行文件与 > 512KB 大文件进入在线编辑器
        val canEdit = isEditableBotFile(file.name, file.size, file.editable)
        if (!canEdit) {
            infoTarget = file
            return
        }
        clearEditor()
        val mySeq = openFileSeq
        message = null
        errorMsg = null
        editorLoading = true
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                BotManageApi.readFile(session.baseUrl, session.token, iid, file.path)
            }
            if (mySeq != openFileSeq) return@launch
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
        val savingContent = editorContent
        busy = true
        message = null
        errorMsg = null
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                BotManageApi.saveFile(session.baseUrl, session.token, iid, e.path, savingContent, e.encoding)
            }
            busy = false
            when (r) {
                is ApiResult.Ok -> {
                    if (editing?.path == e.path) {
                        lastDiff = r.data.diff ?: ""
                        editing = e.copy(size = r.data.size ?: e.size)
                    }
                    message = if (r.data.maskedSecretsPreserved) "已保存（脱敏密钥已保留原值）" else "文件已保存"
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
                        dialogError = "操作失败：没有权限"
                    } else dialogError = "操作失败：${r.message}"
                }
            }
        }
    }

    val uploadLauncher = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (uri != null && !uploadBusy) {
            uploadBusy = true
            message = null
            errorMsg = null
            scope.launch {
                val maxBytes = 1024 * 1024
                try {
                    val outcome = withContext(Dispatchers.IO) {
                        val name = queryDisplayName(context, uri)
                            ?: uri.lastPathSegment?.substringAfterLast('/') ?: "upload.bin"
                        val out = java.io.ByteArrayOutputStream()
                        var tooLarge = false
                        val input = context.contentResolver.openInputStream(uri)
                            ?: return@withContext ApiResult.Err("无法打开所选文件")
                        input.use { stream ->
                            val buf = ByteArray(8192)
                            var total = 0
                            while (true) {
                                val n = stream.read(buf)
                                if (n <= 0) break
                                total += n
                                if (total > maxBytes) {
                                    tooLarge = true
                                    break
                                }
                                out.write(buf, 0, n)
                            }
                        }
                        if (tooLarge) return@withContext ApiResult.Err("文件超过 1 MB 在线上传上限")
                        val bytes = out.toByteArray()
                        if (bytes.isEmpty()) return@withContext ApiResult.Err("读取所选文件失败：文件为空")
                        val target = if (currentPath.isBlank()) name else "$currentPath/$name"
                        val b64 = Base64.encodeToString(bytes, Base64.NO_WRAP)
                        when (val r = BotManageApi.uploadFile(session.baseUrl, session.token, iid, target, b64, false)) {
                            is ApiResult.Ok -> ApiResult.Ok(target)
                            is ApiResult.Err -> r
                        }
                    }
                    when (outcome) {
                        is ApiResult.Ok -> {
                            message = "已上传：${outcome.data}"
                            reload += 1
                        }
                        is ApiResult.Err -> reportError(outcome, "上传失败")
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

    Column(modifier = modifier.fillMaxWidth().padding(bottom = 16.dp)) {
        if (permissionDenied) {
            FilePermissionDenied(onRetry = { reload += 1 })
        } else {
            // 面包屑导航
            val crumbs = (listState as? UiState.Success)?.data?.breadcrumbs.orEmpty()
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                if (crumbs.isEmpty()) {
                    Text("根目录", fontSize = 13.sp, color = VmColors.Sec, fontWeight = FontWeight.Medium, modifier = Modifier.padding(vertical = 8.dp))
                } else {
                    crumbs.forEachIndexed { index, c ->
                        if (index > 0) Text(" / ", fontSize = 12.sp, color = VmColors.Muted)
                        Text(
                            if (c.name == "root") "根目录" else c.name,
                            fontSize = 13.sp,
                            fontWeight = if (c.path == currentPath) FontWeight.SemiBold else FontWeight.Normal,
                            color = if (c.path == currentPath) VmColors.Ink else VmColors.AccentDeep,
                            modifier = Modifier
                                .clip(RoundedCornerShape(8.dp))
                                .clickable { if (c.path != currentPath) openDirectory(c.path) }
                                .padding(horizontal = 6.dp, vertical = 6.dp),
                        )
                    }
                }
            }

            // 精简工具行
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(top = 4.dp, bottom = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                if (currentPath.isNotBlank()) {
                    VmFilterChip("↑ 上级", selected = false, onClick = { openDirectory(currentPath.substringBeforeLast('/', "")) })
                }
                VmFilterChip("＋ 文件", selected = false, onClick = { dialogKind = "newFile"; dialogSource = ""; dialogError = null })
                VmFilterChip("＋ 目录", selected = false, onClick = { dialogKind = "newDir"; dialogSource = ""; dialogError = null })
                VmFilterChip(
                    text = if (uploadBusy) "上传中…" else "上传",
                    selected = false,
                    enabled = !uploadBusy,
                    onClick = { uploadLauncher.launch("*/*") },
                )
                VmFilterChip("刷新", selected = false, onClick = { reload += 1 })
            }

            val msg = message
            if (!msg.isNullOrBlank()) {
                VmNoticeBanner(msg, tone = NoticeTone.Success, onDismiss = { message = null }, modifier = Modifier.padding(bottom = 8.dp))
            }
            val err = errorMsg
            if (!err.isNullOrBlank()) {
                VmNoticeBanner(err, tone = NoticeTone.Danger, onDismiss = { errorMsg = null }, modifier = Modifier.padding(bottom = 8.dp))
            }

            // 编辑器优先展示在顶部，点完文件无需往下滑找编辑框
            if (editorLoading) {
                LoadingView(text = "正在读取文件…")
            }
            val ed = editing
            if (ed != null && !editorLoading) {
                VmCard(padding = 12.dp, corner = 18.dp, modifier = Modifier.padding(bottom = 10.dp), borderColor = VmColors.Accent.copy(alpha = 0.5f)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(
                                ed.path,
                                fontSize = 12.sp,
                                fontFamily = FontFamily.Monospace,
                                fontWeight = FontWeight.SemiBold,
                                color = VmColors.Ink,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                "${ed.language.ifBlank { "文本" }} · ${botFilesFormatSize(ed.size)}",
                                fontSize = 11.sp,
                                color = VmColors.Muted,
                            )
                        }
                        if (ed.masked) SmallTag("已脱敏", fg = VmColors.Warning, bg = VmColors.WarningBg)
                        Spacer(Modifier.width(4.dp))
                        Box {
                            RoundIconButton(R.drawable.ic_more_vert, "文件操作", onClick = { editorMenu = true }, size = 34.dp)
                            DropdownMenu(expanded = editorMenu, onDismissRequest = { editorMenu = false }) {
                                DropdownMenuItem(
                                    text = { Text("重命名") },
                                    onClick = { editorMenu = false; dialogKind = "rename"; dialogSource = ed.path; dialogError = null },
                                )
                                DropdownMenuItem(
                                    text = { Text("删除文件", color = VmColors.Danger) },
                                    onClick = { editorMenu = false; deletePath = ed.path },
                                )
                                DropdownMenuItem(
                                    text = { Text("关闭编辑器") },
                                    onClick = { editorMenu = false; clearEditor() },
                                )
                            }
                        }
                    }
                    Spacer(Modifier.height(8.dp))
                    OutlinedTextField(
                        value = editorContent,
                        onValueChange = { editorContent = it },
                        modifier = Modifier.fillMaxWidth(),
                        textStyle = TextStyle(fontFamily = FontFamily.Monospace, fontSize = 12.sp, lineHeight = 17.sp),
                        minLines = 8,
                        maxLines = 18,
                        shape = RoundedCornerShape(12.dp),
                        colors = vmTextFieldColors(),
                    )
                    Spacer(Modifier.height(8.dp))
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        PillButton(
                            text = if (busy) "保存中…" else "保存修改",
                            onClick = { saveEditing() },
                            modifier = Modifier.weight(1f),
                            bg = VmColors.Accent,
                            fg = VmColors.White,
                            enabled = !busy,
                            fontSize = 13,
                        )
                        OutlinedPillButton(
                            text = "关闭",
                            onClick = { clearEditor() },
                            fontSize = 13,
                        )
                    }
                    if (lastDiff.isNotBlank()) {
                        Box(
                            Modifier
                                .fillMaxWidth()
                                .padding(top = 8.dp)
                                .clip(RoundedCornerShape(10.dp))
                                .background(VmColors.DarkPreview)
                                .padding(10.dp),
                        ) {
                            Text(
                                "保存 diff：\n${lastDiff.take(2000)}",
                                fontSize = 11.sp,
                                color = VmColors.White,
                                fontFamily = FontFamily.Monospace,
                            )
                        }
                    }
                }
            }

            when (val s = listState) {
                is UiState.Loading -> LoadingView()
                is UiState.Error -> ErrorView(s.message, onRetry = { reload += 1 })
                is UiState.Success -> {
                    Text(
                        "共 ${s.data.items.size} 项 · /${s.data.path}",
                        fontSize = 11.sp,
                        color = VmColors.Muted,
                        modifier = Modifier.padding(start = 2.dp, bottom = 6.dp),
                    )
                    if (s.data.items.isEmpty()) {
                        VmCard(padding = 12.dp) {
                            EmptyView("此目录为空")
                        }
                    } else {
                        VmCard(padding = 4.dp, corner = 18.dp) {
                            s.data.items.forEachIndexed { idx, f ->
                                FileEntryRow(
                                    file = f,
                                    downloading = downloadingPath == f.path,
                                    active = editing?.path == f.path,
                                    onOpen = { openFile(f) },
                                    onInfo = { infoTarget = f },
                                    onDownload = { startDownload(f.path) },
                                    onRename = { dialogKind = "rename"; dialogSource = f.path; dialogError = null },
                                    onDelete = { deletePath = f.path },
                                )
                                if (idx < s.data.items.lastIndex) {
                                    ThinDivider(Modifier.padding(start = 52.dp, end = 10.dp))
                                }
                            }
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
                else -> "重命名"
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
            confirmLabel = if (dk == "rename") "重命名" else "创建",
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
                                when (r) {
                                    is ApiResult.Ok -> {
                                        deletePath = null
                                        if (editing?.path == dp) clearEditor()
                                        message = "文件已删除"
                                        reload += 1
                                    }
                                    is ApiResult.Err -> {
                                        if (r.code == 401 || r.code == 403) deletePath = null
                                        reportError(r, "删除失败")
                                    }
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

    val info = infoTarget
    if (info != null) {
        val isDir = info.type == "directory"
        val canEdit = !isDir && isEditableBotFile(info.name, info.size, info.editable)
        AlertDialog(
            onDismissRequest = { infoTarget = null },
            title = { Text("文件属性", maxLines = 1) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    InfoRow(
                        "名称",
                        truncateMiddle(info.name, 14, 12),
                        maxLines = 1,
                        onCopy = { copyToClipboard(context, "文件名", info.name) },
                    )
                    ThinDivider()
                    InfoRow(
                        "路径",
                        truncateMiddle(info.path, 12, 14),
                        maxLines = 1,
                        onCopy = { copyToClipboard(context, "路径", info.path) },
                    )
                    ThinDivider()
                    InfoRow("类型", if (isDir) "目录" else info.language.ifBlank { "二进制/通用文件" })
                    if (!isDir) {
                        ThinDivider()
                        InfoRow("大小", botFilesFormatSize(info.size))
                        ThinDivider()
                        InfoRow(
                            "在线编辑",
                            when {
                                canEdit -> "支持"
                                info.size > MAX_EDITABLE_FILE_BYTES -> "禁止（超过 512 KB）"
                                else -> "禁止（二进制或受保护类型）"
                            },
                        )
                    }
                }
            },
            confirmButton = {
                if (!isDir && info.downloadable) {
                    TextButton(onClick = { infoTarget = null; startDownload(info.path) }) {
                        Text("下载", color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
                    }
                } else {
                    TextButton(onClick = { infoTarget = null }) {
                        Text("关闭", color = VmColors.AccentDeep)
                    }
                }
            },
            dismissButton = {
                if (!isDir && info.downloadable) {
                    TextButton(onClick = { infoTarget = null }) { Text("关闭") }
                }
            },
        )
    }
}

@Composable
private fun FilePermissionDenied(onRetry: () -> Unit) {
    Column(
        Modifier.fillMaxWidth().padding(horizontal = 24.dp, vertical = 48.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text("你没有权限访问此实例的文件", fontSize = 17.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
        Spacer(Modifier.height(8.dp))
        Text("只有实例创建者才能查看和管理文件，你可以联系创建者添加权限", fontSize = 13.sp, color = VmColors.Muted)
        Spacer(Modifier.height(14.dp))
        PillButton("重试", onClick = onRetry, bg = VmColors.Accent, fg = VmColors.White)
    }
}

private fun botFilesFormatSize(size: Long): String = when {
    size < 1024 -> "$size B"
    size < 1024 * 1024 -> String.format(Locale.US, "%.1f KB", size / 1024.0)
    else -> String.format(Locale.US, "%.1f MB", size / 1024.0 / 1024.0)
}

private fun queryDisplayName(context: Context, uri: Uri): String? {
    return try {
        context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) c.getString(0) else null
        }
    } catch (_: Exception) {
        null
    }
}

/** 单行清爽文件项：矢量图标 + 长文件名中间省略 + 右侧「⋮」操作菜单（禁止编辑二进制与 > 2 MB 文件）。 */
@Composable
private fun FileEntryRow(
    file: BotFileEntry,
    downloading: Boolean,
    active: Boolean,
    onOpen: () -> Unit,
    onInfo: () -> Unit,
    onDownload: () -> Unit,
    onRename: () -> Unit,
    onDelete: () -> Unit,
) {
    var menuOpen by remember(file.path) { mutableStateOf(false) }
    val isDir = file.type == "directory"
    val canEdit = !isDir && isEditableBotFile(file.name, file.size, file.editable)
    val shownName = remember(file.name) { truncateMiddle(file.name, head = 14, tail = 12) }

    Row(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(if (active) VmColors.AccentSoft else VmColors.Card)
            .clickable(onClick = onOpen)
            .padding(start = 10.dp, end = 4.dp, top = 7.dp, bottom = 7.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            Modifier
                .size(34.dp)
                .clip(RoundedCornerShape(9.dp))
                .background(if (isDir) VmColors.WarningBg else VmColors.Track),
            contentAlignment = Alignment.Center,
        ) {
            Icon(
                painter = painterResource(if (isDir) R.drawable.ic_folder else R.drawable.ic_file),
                contentDescription = null,
                tint = if (isDir) VmColors.Warning else VmColors.Sec,
                modifier = Modifier.size(18.dp),
            )
        }
        Column(Modifier.weight(1f).padding(horizontal = 9.dp)) {
            Text(
                shownName,
                fontSize = 13.sp,
                fontWeight = FontWeight.Medium,
                color = VmColors.Ink,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (!isDir) {
                val sub = buildString {
                    append(botFilesFormatSize(file.size))
                    if (file.language.isNotBlank()) append(" · ${file.language}")
                    if (!canEdit) append(" · 不可编辑")
                    if (downloading) append(" · 下载中…")
                }
                Text(sub, fontSize = 11.sp, color = VmColors.Muted, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
        Box {
            Box(
                Modifier.size(34.dp).clip(RoundedCornerShape(99.dp)).clickable { menuOpen = true },
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    painter = painterResource(R.drawable.ic_more_vert),
                    contentDescription = "更多操作",
                    tint = VmColors.Muted,
                    modifier = Modifier.size(17.dp),
                )
            }
            DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                if (isDir) {
                    DropdownMenuItem(
                        text = { Text("打开文件夹") },
                        onClick = { menuOpen = false; onOpen() },
                    )
                } else if (canEdit) {
                    DropdownMenuItem(
                        text = { Text("编辑文件") },
                        onClick = { menuOpen = false; onOpen() },
                    )
                }
                if (!isDir && file.downloadable) {
                    DropdownMenuItem(
                        text = { Text(if (downloading) "下载中…" else "下载到本地") },
                        enabled = !downloading,
                        onClick = { menuOpen = false; onDownload() },
                    )
                }
                DropdownMenuItem(
                    text = { Text("属性") },
                    onClick = { menuOpen = false; onInfo() },
                )
                DropdownMenuItem(
                    text = { Text("重命名") },
                    onClick = { menuOpen = false; onRename() },
                )
                if (!isDir) {
                    DropdownMenuItem(
                        text = { Text("删除", color = VmColors.Danger) },
                        onClick = { menuOpen = false; onDelete() },
                    )
                }
            }
        }
    }
}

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
                    shape = RoundedCornerShape(12.dp),
                    colors = vmTextFieldColors(),
                )
                if (!error.isNullOrBlank()) {
                    VmNoticeBanner(error, tone = NoticeTone.Danger, modifier = Modifier.padding(top = 6.dp))
                }
            }
        },
        confirmButton = {
            TextButton(onClick = { onConfirm(text) }, enabled = !busy) {
                Text(confirmLabel, color = VmColors.AccentDeep, fontWeight = FontWeight.SemiBold)
            }
        },
        dismissButton = { TextButton(onClick = onDismiss, enabled = !busy) { Text("取消") } },
    )
}
