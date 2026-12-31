package com.vmtools.app.ui

import android.content.ContentResolver
import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.URL
import java.net.UnknownHostException
import java.util.Locale
import java.util.UUID

/** v0.4.0 投影文件上限：与后端 upload_projection 的 50MB 校验同口径。 */
private const val PROJECTION_MAX_BYTES = 50 * 1024 * 1024

/**
 * v0.4.0 D3：POST /api/build/map-art/projections/upload 的解析结果。
 * filePath 原样传给 POST /api/build/map-art/tasks 的 projection_file_path。
 */
data class ProjectionUploadResult(
    val filePath: String,
    val name: String,
    val author: String,
    val totalBlocks: Long,
    val sizeX: Int,
    val sizeY: Int,
    val sizeZ: Int,
    val materialCount: Int,
)

/**
 * v0.4.0 D3 / D6：纯函数，手工拼 multipart/form-data 请求体（不引第三方库）。
 *
 * 结构严格按后端 FastAPI UploadFile 的解析要求：
 *   --boundary\r\n
 *   Content-Disposition: form-data; name="file"; filename="<转义>"\r\n
 *   Content-Type: application/octet-stream\r\n
 *   \r\n
 *   <bytes>\r\n
 *   --boundary--\r\n
 * 文件名先转义（\ / " / CR / LF），防 header 注入与 multipart 结构被文件名破坏。
 */
internal fun buildProjectionMultipartBody(boundary: String, filename: String, bytes: ByteArray): ByteArray {
    val safeName = filename
        .replace("\\", "\\\\")
        .replace("\"", "\\\"")
        .replace("\r", " ")
        .replace("\n", " ")
    val header = "--$boundary\r\n" +
        "Content-Disposition: form-data; name=\"file\"; filename=\"$safeName\"\r\n" +
        "Content-Type: application/octet-stream\r\n\r\n"
    val out = ByteArrayOutputStream()
    out.write(header.toByteArray(Charsets.UTF_8))
    out.write(bytes)
    out.write("\r\n--$boundary--\r\n".toByteArray(Charsets.UTF_8))
    return out.toByteArray()
}

/**
 * v0.4.0 新投影文件上传 + 新建地图画任务（§1.3 D）的接口封装。
 * 全部走 HttpURLConnection（同 ApiClient，无第三方网络库）。
 */
object ProjectionApi {
    private const val CONNECT_TIMEOUT_MS = 8_000
    // 上传 50MB + 后端解析投影，读取超时给足 60 秒（ApiClient 的 30 秒不够）。
    private const val READ_TIMEOUT_MS = 60_000

    /**
     * D3：手工 multipart/form-data 上传 .litematic 投影。
     * POST /api/build/map-art/projections/upload，Authorization: Bearer <token>。
     * 成功解析 file_path + projection_info（name/author/total_blocks/size）+ material_requirements 数量。
     */
    fun uploadProjection(
        baseUrl: String,
        token: String,
        filename: String,
        bytes: ByteArray,
    ): ApiResult<ProjectionUploadResult> {
        var conn: HttpURLConnection? = null
        try {
            val boundary = "----VMToolsBoundary" + UUID.randomUUID().toString().replace("-", "")
            val url = URL(ApiClient.normalizeBaseUrl(baseUrl) + "/api/build/map-art/projections/upload")
            conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = CONNECT_TIMEOUT_MS
                readTimeout = READ_TIMEOUT_MS
                useCaches = false
                doOutput = true
                setRequestProperty("Accept", "application/json")
                setRequestProperty("Authorization", "Bearer $token")
                setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")
            }
            val body = buildProjectionMultipartBody(boundary, filename, bytes)
            conn.setFixedLengthStreamingMode(body.size)
            conn.outputStream.use { it.write(body) }

            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            if (code !in 200..299) {
                val detail = try {
                    JSONObject(text).optString("detail", "")
                } catch (_: Exception) {
                    ""
                }
                val message = when (code) {
                    401 -> "登录已过期，请重新登录"
                    403 -> "没有管理员权限（需管理员账号）"
                    415 -> "只支持 .litematic 投影文件"
                    else -> detail.ifBlank { "上传失败（HTTP $code）" }
                }
                return ApiResult.Err(message, code)
            }
            val json = if (text.isBlank()) JSONObject() else JSONObject(text)
            return parseProjectionUploadResult(json)
        } catch (e: SocketTimeoutException) {
            return ApiResult.Err("上传超时（60 秒），请检查服务器地址或网络后重试")
        } catch (e: UnknownHostException) {
            return ApiResult.Err("无法解析服务器地址，请检查服务器地址是否正确")
        } catch (e: IOException) {
            return ApiResult.Err("网络连接失败：${e.message ?: "未知错误"}")
        } catch (e: JSONException) {
            return ApiResult.Err("数据解析失败：${e.message ?: "返回格式不对"}")
        } catch (e: Exception) {
            return ApiResult.Err("上传出错：${e.message ?: "未知错误"}")
        } finally {
            conn?.disconnect()
        }
    }

    /**
     * D4：上传成功后用投影建任务。
     * POST /api/build/map-art/tasks；bot_ids 用 org.json.JSONArray（空数组会被后端 400 拒绝）。
     * build_mode 由 UI 固定传 "printer"。
     */
    fun createTask(
        baseUrl: String,
        token: String,
        name: String,
        filePath: String,
        originX: Int,
        originY: Int,
        originZ: Int,
        rotation: Int,
        buildMode: String,
        botIds: List<String>,
    ): ApiResult<JSONObject> {
        val ids = JSONArray()
        botIds.forEach { ids.put(it) }
        val body = JSONObject()
            .put("name", name)
            .put("projection_file_path", filePath)
            .put("origin_x", originX)
            .put("origin_y", originY)
            .put("origin_z", originZ)
            .put("rotation", rotation)
            .put("build_mode", buildMode)
            .put("bot_ids", ids)
        // 大投影创建任务会再次解析并批量插入方块，耗时可能超过默认 30 秒；放宽到 120 秒
        return ApiClient.request(
            "POST", baseUrl, "/api/build/map-art/tasks", body, token, readTimeoutMs = 120_000,
        )
    }

    /**
     * v0.4.0 QA P1-3：流式 multipart 上传（不把 50MB 文件整读进 ByteArray，避免 OOM）。
     * 直接 resolver.openInputStream → copyTo(outputStream)（8KB 缓冲），setFixedLengthStreamingMode。
     */
    fun uploadProjection(
        baseUrl: String,
        token: String,
        filename: String,
        resolver: ContentResolver,
        uri: Uri,
        contentLength: Long,
    ): ApiResult<ProjectionUploadResult> {
        var conn: HttpURLConnection? = null
        try {
            val boundary = "----VMToolsBoundary" + UUID.randomUUID().toString().replace("-", "")
            val url = URL(ApiClient.normalizeBaseUrl(baseUrl) + "/api/build/map-art/projections/upload")
            val header = buildProjectionMultipartPartHeader(boundary, filename).toByteArray(Charsets.UTF_8)
            val trailer = "\r\n--$boundary--\r\n".toByteArray(Charsets.UTF_8)
            conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = CONNECT_TIMEOUT_MS
                readTimeout = READ_TIMEOUT_MS
                useCaches = false
                doOutput = true
                setRequestProperty("Accept", "application/json")
                setRequestProperty("Authorization", "Bearer $token")
                setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")
            }
            if (contentLength > 0L) {
                conn.setFixedLengthStreamingMode(header.size.toLong() + contentLength + trailer.size)
            } else {
                conn.setChunkedStreamingMode(0)
            }
            conn.outputStream.use { out ->
                out.write(header)
                val input = resolver.openInputStream(uri) ?: throw IOException("无法读取所选文件")
                input.use { stream ->
                    val buf = ByteArray(8192)
                    var total = 0L
                    while (true) {
                        val n = stream.read(buf)
                        if (n <= 0) break
                        total += n
                        if (total > PROJECTION_MAX_BYTES) {
                            throw IOException("文件超过 50 MB 上限，已中止上传")
                        }
                        out.write(buf, 0, n)
                    }
                }
                out.write(trailer)
            }

            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            if (code !in 200..299) {
                val detail = ApiClient.parseErrorDetail(text)
                val message = when (code) {
                    401 -> "登录已过期，请重新登录"
                    403 -> "没有管理员权限（需管理员账号）"
                    415 -> "只支持 .litematic 投影文件"
                    else -> detail.ifBlank { "上传失败（HTTP $code）" }
                }
                return ApiResult.Err(message, code)
            }
            val json = if (text.isBlank()) JSONObject() else JSONObject(text)
            return parseProjectionUploadResult(json)
        } catch (e: SocketTimeoutException) {
            return ApiResult.Err("上传超时（60 秒），请检查服务器地址或网络后重试")
        } catch (e: UnknownHostException) {
            return ApiResult.Err("无法解析服务器地址，请检查服务器地址是否正确")
        } catch (e: IOException) {
            return ApiResult.Err("网络连接失败：${e.message ?: "未知错误"}")
        } catch (e: JSONException) {
            return ApiResult.Err("数据解析失败：${e.message ?: "返回格式不对"}")
        } catch (e: Exception) {
            return ApiResult.Err("上传出错：${e.message ?: "未知错误"}")
        } finally {
            conn?.disconnect()
        }
    }

    /** 流式 multipart 的头部（boundary 前缀 + 单 part 的 Content-Disposition/Type + 空行）。 */
    internal fun buildProjectionMultipartPartHeader(boundary: String, filename: String): String {
        val safeName = filename.replace("\\", "\\\\").replace("\"", "\\\"")
            .replace("\r", " ").replace("\n", " ")
        return "--$boundary\r\n" +
            "Content-Disposition: form-data; name=\"file\"; filename=\"$safeName\"\r\n" +
            "Content-Type: application/octet-stream\r\n\r\n"
    }

    /** 解析 upload 响应（字段缺失给出中文错误，不崩）。 */
    private fun parseProjectionUploadResult(o: JSONObject): ApiResult<ProjectionUploadResult> {
        return try {
            val filePath = o.optString("file_path", "")
            if (filePath.isBlank()) return ApiResult.Err("上传响应缺少 file_path")
            val info = o.optJSONObject("projection_info") ?: JSONObject()
            val size = info.optJSONObject("size") ?: JSONObject()
            val reqs = o.optJSONArray("material_requirements")
            ApiResult.Ok(
                ProjectionUploadResult(
                    filePath = filePath,
                    name = info.optString("name", ""),
                    author = info.optString("author", ""),
                    totalBlocks = info.optLong("total_blocks", 0L),
                    sizeX = size.optInt("x", 0),
                    sizeY = size.optInt("y", 0),
                    sizeZ = size.optInt("z", 0),
                    materialCount = reqs?.length() ?: 0,
                )
            )
        } catch (e: Exception) {
            ApiResult.Err("数据解析失败：${e.message ?: "返回格式不对"}")
        }
    }
}

/**
 * v0.4.0 D1-D4：投影上传 + 新建任务 对话框。
 *
 * 流程：系统文件选择器（OpenDocument，任意 MIME 类型）→ ContentResolver 读 DISPLAY_NAME/bytes（Dispatchers.IO）
 * → 只收 .litematic、>50MB 直接拦截 → multipart 上传 → 显示「已上传：name · N 块 · X×Y×Z」
 * → 新建任务表单（name/origin xyz/rotation/build_mode=printer/MF bot 多选）→ createTask → onCreated()+onDismiss()。
 */
@Composable
fun ProjectionUploadDialog(
    session: Session,
    onDismiss: () -> Unit,
    onCreated: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    var pickedName by remember { mutableStateOf("") }
    var pickedSize by remember { mutableStateOf(0L) }
    var uploading by remember { mutableStateOf(false) }
    var uploaded by remember { mutableStateOf<ProjectionUploadResult?>(null) }
    var uploadError by remember { mutableStateOf<String?>(null) }

    var taskName by remember { mutableStateOf("") }
    var originX by remember { mutableStateOf("0") }
    var originY by remember { mutableStateOf("64") }
    var originZ by remember { mutableStateOf("0") }
    var rotation by remember { mutableStateOf("0") }

    var botsLoading by remember { mutableStateOf(false) }
    var botsError by remember { mutableStateOf<String?>(null) }
    var bots by remember { mutableStateOf<List<MfBotItem>>(emptyList()) }
    var selectedBots by remember { mutableStateOf<Set<String>>(emptySet()) }

    var submitting by remember { mutableStateOf(false) }
    var submitError by remember { mutableStateOf<String?>(null) }
    val busy = uploading || submitting

    // D1/D2：系统文件选择器（ACTION_OPEN_DOCUMENT，*/*）→ 在 IO 线程读 content://。
    val pickLauncher = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null && !busy) {
            scope.launch {
                uploading = true
                uploadError = null
                uploaded = null
                submitError = null
                try {
                    val picked = withContext(Dispatchers.IO) { readProjectionFile(context, uri) }
                    pickedName = picked.name
                    pickedSize = picked.size
                    // 任务名称默认 = 文件名去 .litematic 后缀。
                    taskName = picked.name.replace(Regex("\\.litematic$", RegexOption.IGNORE_CASE), "")
                    val r = withContext(Dispatchers.IO) {
                        ProjectionApi.uploadProjection(
                            session.baseUrl, session.token, picked.name,
                            context.contentResolver, picked.uri, picked.size,
                        )
                    }
                    when (r) {
                        is ApiResult.Ok -> uploaded = r.data
                        is ApiResult.Err -> uploadError = "上传失败：${readableError(r)}"
                    }
                } catch (e: IllegalArgumentException) {
                    uploadError = e.message ?: "文件不符合要求"
                } catch (e: Exception) {
                    uploadError = "读取所选文件失败：${e.message ?: "未知错误"}"
                } finally {
                    uploading = false
                }
            }
        }
    }

    // 上传成功后拉取全功能 bot 列表（mineflayer + rust_afk）中 botId 非空者。
    LaunchedEffect(uploaded != null) {
        if (uploaded != null) {
            botsLoading = true
            botsError = null
            when (val r = withContext(Dispatchers.IO) { ApiClient.fullBots(session.baseUrl, session.token) }) {
                is ApiResult.Ok -> bots = r.data.items.filter { it.botId.isNotBlank() }
                is ApiResult.Err -> botsError = "加载 Bot 列表失败：${readableError(r)}"
            }
            botsLoading = false
        }
    }

    val doSubmit: () -> Unit = {
        val up = uploaded
        if (up != null && !submitting && !uploading) {
            val ox = originX.trim().toIntOrNull()
            val oy = originY.trim().toIntOrNull()
            val oz = originZ.trim().toIntOrNull()
            val rot = rotation.trim().toIntOrNull()
            if (taskName.isBlank()) {
                submitError = "请输入任务名称"
            } else if (ox == null || oy == null || oz == null) {
                submitError = "origin_x / origin_y / origin_z 必须是整数"
            } else if (rot == null || rot !in 0..3) {
                submitError = "rotation 必须是 0-3 的整数"
            } else if (selectedBots.isEmpty()) {
                submitError = "请至少选择 1 个 Mineflayer Bot"
            } else {
                submitting = true
                submitError = null
                scope.launch {
                    val r = withContext(Dispatchers.IO) {
                        ProjectionApi.createTask(
                            session.baseUrl,
                            session.token,
                            taskName.trim(),
                            up.filePath,
                            ox,
                            oy,
                            oz,
                            rot,
                            "printer",
                            selectedBots.toList(),
                        )
                    }
                    submitting = false
                    when (r) {
                        is ApiResult.Ok -> {
                            onCreated()
                            onDismiss()
                        }
                        is ApiResult.Err -> submitError = "创建任务失败：${readableError(r)}"
                    }
                }
            }
        }
    }

    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text("上传新投影") },
        text = {
            Column(Modifier.heightIn(max = 520.dp).verticalScroll(rememberScrollState())) {
                Text(
                    "选择一个 .litematic 投影文件（最大 50MB）。上传成功后可继续填表，用该投影新建地图画任务。",
                    fontSize = 12.sp,
                    color = VmColors.Muted,
                )
                Spacer(Modifier.height(8.dp))
                PillButton(
                    text = if (uploading) "上传解析中…" else "选择 .litematic 文件",
                    onClick = { pickLauncher.launch(arrayOf("*/*")) },
                    modifier = Modifier.fillMaxWidth(),
                    enabled = !busy,
                    fontSize = 14,
                )
                if (pickedName.isNotBlank()) {
                    Text(
                        "已选：$pickedName（${formatProjectionFileSize(pickedSize)}）",
                        fontSize = 12.sp,
                        color = VmColors.Sec,
                        modifier = Modifier.padding(top = 4.dp),
                    )
                }
                if (uploading) {
                    Row(
                        Modifier.fillMaxWidth().padding(top = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp, color = VmColors.Accent)
                        Spacer(Modifier.size(8.dp))
                        Text("正在上传并解析投影…", fontSize = 12.sp, color = VmColors.Muted)
                    }
                }
                if (!uploadError.isNullOrBlank()) {
                    Text(
                        uploadError ?: "",
                        fontSize = 12.sp,
                        color = VmColors.Danger,
                        modifier = Modifier.padding(top = 6.dp),
                    )
                }
                val up = uploaded
                if (up != null) {
                    Box(
                        Modifier.fillMaxWidth().padding(top = 8.dp).clip(RoundedCornerShape(12.dp))
                            .background(VmColors.SuccessBg).padding(10.dp),
                    ) {
                        Text(
                            "已上传：${up.name} · ${formatInt(up.totalBlocks)} 块 · ${up.sizeX}×${up.sizeY}×${up.sizeZ}",
                            fontSize = 13.sp,
                            color = VmColors.Success,
                            fontWeight = FontWeight.SemiBold,
                        )
                    }
                    if (up.author.isNotBlank()) {
                        Text("作者：${up.author}", fontSize = 11.sp, color = VmColors.Muted,
                            modifier = Modifier.padding(top = 2.dp))
                    }
                    Text("材料需求：${up.materialCount} 种", fontSize = 11.sp, color = VmColors.Muted,
                        modifier = Modifier.padding(top = 2.dp))

                    Spacer(Modifier.height(10.dp))
                    Text("用此投影新建任务", fontSize = 15.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink)
                    Spacer(Modifier.height(4.dp))
                    OutlinedTextField(
                        value = taskName,
                        onValueChange = { taskName = it },
                        label = { Text("任务名称") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Spacer(Modifier.height(4.dp))
                    Text("建造原点（origin_x / origin_y / origin_z，默认 0 / 64 / 0）", fontSize = 11.sp,
                        color = VmColors.Muted)
                    Row(Modifier.fillMaxWidth().padding(top = 2.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        OutlinedTextField(
                            value = originX, onValueChange = { originX = it },
                            label = { Text("origin_x") }, singleLine = true,
                            modifier = Modifier.weight(1f),
                        )
                        OutlinedTextField(
                            value = originY, onValueChange = { originY = it },
                            label = { Text("origin_y") }, singleLine = true,
                            modifier = Modifier.weight(1f),
                        )
                        OutlinedTextField(
                            value = originZ, onValueChange = { originZ = it },
                            label = { Text("origin_z") }, singleLine = true,
                            modifier = Modifier.weight(1f),
                        )
                    }
                    Spacer(Modifier.height(4.dp))
                    OutlinedTextField(
                        value = rotation,
                        onValueChange = { rotation = it },
                        label = { Text("rotation（0-3）") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Text("0=北 · 1=东 · 2=南 · 3=西；建造模式固定 printer（打印机）", fontSize = 11.sp,
                        color = VmColors.Muted, modifier = Modifier.padding(top = 2.dp))

                    Spacer(Modifier.height(6.dp))
                    Text("选择建造 Bot（至少 1 个）：", fontSize = 13.sp, fontWeight = FontWeight.SemiBold,
                        color = VmColors.Ink)
                    when {
                        botsLoading -> Text("加载 MF Bot 列表…", fontSize = 12.sp, color = VmColors.Muted)
                        !botsError.isNullOrBlank() -> Text(botsError ?: "", fontSize = 12.sp, color = VmColors.Danger)
                        bots.isEmpty() -> Text("没有可选的 Mineflayer Bot（botId 为空）", fontSize = 12.sp,
                            color = VmColors.Muted)
                        else -> bots.forEach { b ->
                            val checked = b.botId in selectedBots
                            Row(
                                Modifier.fillMaxWidth().clickable {
                                    selectedBots = if (checked) selectedBots - b.botId else selectedBots + b.botId
                                }.padding(vertical = 2.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Checkbox(
                                    checked = checked,
                                    onCheckedChange = { on ->
                                        selectedBots = if (on) selectedBots + b.botId else selectedBots - b.botId
                                    },
                                )
                                Column(Modifier.weight(1f)) {
                                    Text(
                                        b.displayName.ifBlank { b.slug.ifBlank { b.botId } },
                                        fontSize = 13.sp, color = VmColors.Ink,
                                    )
                                    Text(b.botId, fontSize = 10.sp, color = VmColors.Muted)
                                }
                            }
                        }
                    }

                    if (!submitError.isNullOrBlank()) {
                        Text(submitError ?: "", fontSize = 12.sp, color = VmColors.Danger,
                            modifier = Modifier.padding(top = 6.dp))
                    }
                    Spacer(Modifier.height(10.dp))
                    PillButton(
                        text = if (submitting) "创建中…" else "创建任务",
                        onClick = doSubmit,
                        modifier = Modifier.fillMaxWidth(),
                        bg = VmColors.Accent,
                        fg = VmColors.White,
                        enabled = !busy,
                        fontSize = 15,
                    )
                }
            }
        },
        confirmButton = {
            TextButton(onClick = { if (!busy) onDismiss() }, enabled = !busy) { Text("取消") }
        },
    )
}

/** 从 content:// 取文件名 + 元数据（流式上传，不再整读进 ByteArray —— QA P1-3 防 OOM）。 */
private data class PickedProjectionFile(val name: String, val uri: Uri, val size: Long)

private fun readProjectionFile(context: Context, uri: Uri): PickedProjectionFile {
    val resolver = context.contentResolver
    var displayName: String? = null
    var declaredSize = -1L
    try {
        resolver.query(
            uri,
            arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE),
            null, null, null,
        )?.use { c ->
            if (c.moveToFirst()) {
                val ni = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (ni >= 0 && !c.isNull(ni)) displayName = c.getString(ni)
                val si = c.getColumnIndex(OpenableColumns.SIZE)
                if (si >= 0 && !c.isNull(si)) declaredSize = c.getLong(si)
            }
        }
    } catch (_: Exception) {
        // 查询失败就回退到 uri.lastPathSegment。
    }
    val name = displayName?.takeIf { it.isNotBlank() }
        ?: uri.lastPathSegment?.substringAfterLast('/')?.takeIf { it.isNotBlank() }
        ?: "projection.litematic"
    if (!name.lowercase().endsWith(".litematic")) {
        throw IllegalArgumentException("仅支持 .litematic 投影文件（当前：$name）")
    }
    var actualSize = -1L
    try {
        resolver.openAssetFileDescriptor(uri, "r")?.use { fd -> actualSize = fd.length } ?: run {
            actualSize = -1L
        }
    } catch (_: Exception) { actualSize = -1L }
    val size = when {
        // SIZE 为 0 在部分 ContentProvider 表示未知，不能当作真实长度（固定长度流式上传会失败）
        declaredSize > 0L -> declaredSize
        actualSize > 0L -> actualSize
        else -> -1L
    }
    if (size > PROJECTION_MAX_BYTES) {
        throw IllegalArgumentException("文件过大（超过 50MB 上限），请选择更小的投影文件")
    }
    // 不再 readBytes()（50MB 全量读 + multipart 复制 = 2~3×内存）：上传时流式读 + copyTo。
    // 服务端历史上按小写 .litematic 校验；统一规范扩展名，兼容 .LITEMATIC 文件名
    val normalizedName = name.dropLast(".litematic".length) + ".litematic"
    return PickedProjectionFile(normalizedName, uri, size)
}

/** 把 ApiResult.Err 转成中文提示（401/403 的英文 detail 归一到中文）。 */
private fun readableError(r: ApiResult.Err): String = when (r.code) {
    401 -> "登录已过期，请重新登录"
    403 -> "没有管理员权限（需管理员账号）"
    else -> r.message.ifBlank { "请求失败（HTTP ${r.code ?: "?"}）" }
}

private fun formatProjectionFileSize(bytes: Long): String = when {
    bytes >= 1024 * 1024 -> String.format(Locale.US, "%.1f MB", bytes / 1024.0 / 1024.0)
    bytes >= 1024 -> String.format(Locale.US, "%.1f KB", bytes / 1024.0)
    else -> "$bytes B"
}
