package com.vmtools.app.data

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import com.vmtools.app.BuildConfig
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

/**
 * v0.9.0 · APP 自更新框架（零第三方依赖）。
 *
 * 1) [checkUpdate] 调后端轻量只读接口 GET /api/app/update/check（见
 *    backend/src/vmtools_next/api/routers/app_update.py）；老后端没有该路由时只是返回错误提示，不崩。
 * 2) [downloadApk] 用 Android 原生 HttpURLConnection 把 APK 下载到
 *    cacheDir/updates/vmtools-<版本>.apk；若接口带回 sha256 则逐字节流式 SHA-256 校验，
 *    不一致直接删除并报错。
 * 3) [installApk] 通过 FileProvider 生成 content:// URI 调起系统安装器。
 *    只有用户点「下载并安装」时才会检查「安装未知应用」权限并引导授权（最低权限原则）。
 *
 * AndroidManifest.xml 需要：
 *   <uses-permission android:name="android.permission.REQUEST_INSTALL_PACKAGES"/>
 *   <provider android:name="androidx.core.content.FileProvider"
 *             android:authorities="${applicationId}.fileprovider"
 *             android:exported="false" android:grantUriPermissions="true">
 *       <meta-data android:name="android.support.FILE_PROVIDER_PATHS"
 *                  android:resource="@xml/file_paths"/>
 *   </provider>
 * res/xml/file_paths.xml 需要 <cache-path name="updates" path="updates/"/>。
 */

data class AppUpdateInfo(
    val hasUpdate: Boolean = false,
    val latestVersion: String = "",
    val latestVersionCode: Int = 0,
    val downloadUrl: String = "",
    val sha256: String = "",
    val releaseNotes: String = "",
    val force: Boolean = false,
)

sealed class AppUpdateDownloadResult {
    data class Ok(val file: File) : AppUpdateDownloadResult()
    data class Err(val message: String) : AppUpdateDownloadResult()
}

sealed class AppUpdateInstallResult {
    data object Started : AppUpdateInstallResult()
    data class NeedsPermission(val message: String) : AppUpdateInstallResult()
    data class Err(val message: String) : AppUpdateInstallResult()
}

object AppUpdater {

    private const val CONNECT_TIMEOUT_MS = 15_000
    private const val READ_TIMEOUT_MS = 30_000
    /** 安装包体积上限：256MB，防止恶意/异常响应写满缓存目录或耗尽存储。 */
    private const val MAX_APK_BYTES = 256L * 1024L * 1024L
    /** 下载重定向最大跳数（与常见浏览器/HTTP 客户端一致）。 */
    private const val MAX_REDIRECTS = 5

    /**
     * 计算 URL 的 origin（scheme://host:port）；非 http/https、缺少 host 或带 userinfo 时返回 null。
     * 用途：只有与服务器同源的下载地址才允许携带 Bearer token，避免把登录凭据发给第三方域名。
     */
    private fun originOf(raw: String): String? {
        return try {
            val uri = java.net.URI(raw.trim())
            val scheme = uri.scheme?.lowercase() ?: return null
            if (scheme != "http" && scheme != "https") return null
            if (uri.userInfo != null) return null
            val host = uri.host?.lowercase() ?: return null
            if (host.isBlank()) return null
            val port = when {
                uri.port > 0 -> uri.port
                scheme == "https" -> 443
                else -> 80
            }
            "$scheme://$host:$port"
        } catch (_: Exception) {
            null
        }
    }

    /** 解析下载地址；拒绝非 http(s)、带 userinfo、Host 为空，以及从 https 服务器降级到 http 的地址。 */
    private fun parseDownloadUrl(raw: String, baseUrl: String): URL? {
        val uri = try {
            java.net.URI(raw.trim())
        } catch (_: Exception) {
            return null
        }
        val scheme = uri.scheme?.lowercase() ?: return null
        if (scheme != "http" && scheme != "https") return null
        if (uri.userInfo != null || uri.host.isNullOrBlank()) return null
        val baseScheme = try {
            java.net.URI(baseUrl.trim()).scheme?.lowercase()
        } catch (_: Exception) {
            null
        }
        if (baseScheme == "https" && scheme != "https") return null
        return try {
            URL(uri.toString())
        } catch (_: Exception) {
            null
        }
    }

    /** 检查更新：GET /api/app/update/check?current_version=...&current_version_code=...。 */
    fun checkUpdate(baseUrl: String, token: String): ApiResult<AppUpdateInfo> {
        val path = "/api/app/update/check?current_version=${ApiClient.enc(BuildConfig.VERSION_NAME)}" +
            "&current_version_code=${BuildConfig.VERSION_CODE}"
        return when (val r = ApiClient.request("GET", baseUrl, path, token = token)) {
            is ApiResult.Err -> r
            is ApiResult.Ok -> try {
                ApiResult.Ok(parseAppUpdateInfo(r.data))
            } catch (e: Exception) {
                ApiResult.Err("数据解析失败：${e.message ?: "返回格式不对"}")
            }
        }
    }

    /** 解析 update/check 响应（字段缺省宽容；has_update 缺失时按版本号自算）。 */
    fun parseAppUpdateInfo(o: JSONObject): AppUpdateInfo {
        val latestVersion = o.str("latest_version").ifBlank { o.str("version") }.trim()
        val latestCode = o.int("latest_version_code", o.int("version_code", 0))
        val hasField = !o.isNull("has_update")
        val computed = latestCode > BuildConfig.VERSION_CODE ||
            (latestVersion.isNotBlank() && compareVersions(latestVersion, BuildConfig.VERSION_NAME) > 0)
        return AppUpdateInfo(
            hasUpdate = if (hasField) o.bool("has_update") else computed,
            latestVersion = latestVersion,
            latestVersionCode = latestCode,
            downloadUrl = o.str("download_url"),
            sha256 = o.str("sha256").trim().lowercase(),
            releaseNotes = o.str("release_notes").ifBlank { o.str("changelog") },
            force = o.bool("force"),
        )
    }

    private fun compareVersions(a: String, b: String): Int {
        val ap = a.trim().trimStart('v', 'V').split('.').map { it.toIntOrNull() ?: 0 }
        val bp = b.trim().trimStart('v', 'V').split('.').map { it.toIntOrNull() ?: 0 }
        val n = maxOf(ap.size, bp.size)
        for (i in 0 until n) {
            val x = ap.getOrElse(i) { 0 }
            val y = bp.getOrElse(i) { 0 }
            if (x != y) return if (x > y) 1 else -1
        }
        return 0
    }

    /** 更新缓存目录：cacheDir/updates/（FileProvider 的 cache-path 指向它）。 */
    fun updatesDir(context: Context): File = File(context.cacheDir, "updates").apply { mkdirs() }

    /**
     * 下载 APK 到 cacheDir/updates/ 并做 SHA-256 校验（阻塞调用，请放在 Dispatchers.IO）。
     *
     * @param expectedSha256 接口返回的 SHA-256；HTTPS 下为空时仅依赖 TLS 完整性，HTTP 下为空直接拒绝
     * @param baseUrl 当前登录的服务器地址，用于判断同源（仅同源下载才附带 Bearer token）
     */
    fun downloadApk(
        context: Context,
        info: AppUpdateInfo,
        token: String? = null,
        expectedSha256: String = info.sha256,
        baseUrl: String = "",
    ): AppUpdateDownloadResult {
        val url = info.downloadUrl.trim()
        if (url.isBlank()) return AppUpdateDownloadResult.Err("服务器没有返回下载地址")
        val parsedUrl = parseDownloadUrl(url, baseUrl)
            ?: return AppUpdateDownloadResult.Err("下载地址不安全（仅支持 HTTPS，或与服务器同源的 HTTP）")
        val dir = updatesDir(context)
        val safeVersion = (info.latestVersion.ifBlank { "update" }).replace(Regex("[^0-9A-Za-z._-]"), "_")
        val target = File(dir, "vmtools-$safeVersion.apk")
        val temp = File(dir, "vmtools-$safeVersion.apk.part")
        val expected = expectedSha256.trim().lowercase()
        // 明文 HTTP 下载必须提供 SHA-256：TLS 缺失时只能依赖哈希保证完整性。
        if (parsedUrl.protocol.equals("http", ignoreCase = true) && expected.isBlank()) {
            return AppUpdateDownloadResult.Err("HTTP 下载地址缺少 SHA-256 校验值，已拒绝下载")
        }

        try {
            if (target.exists() && expected.isNotBlank() && sha256(target).equals(expected, true)) {
                return AppUpdateDownloadResult.Ok(target)
            }
            temp.delete()
            var conn: HttpURLConnection? = null
            var currentUrl = parsedUrl
            val authOrigin = if (baseUrl.isBlank()) null else originOf(baseUrl)
            var redirects = 0
            var total = 0L
            var downloadCompleted = false
            try {
                while (true) {
                    conn?.disconnect()
                    val http = (currentUrl.openConnection() as HttpURLConnection).apply {
                        requestMethod = "GET"
                        connectTimeout = CONNECT_TIMEOUT_MS
                        readTimeout = READ_TIMEOUT_MS
                        // 关闭自动跟随重定向：逐跳校验协议/域名，避免把 Authorization 头带给第三方主机。
                        instanceFollowRedirects = false
                        useCaches = false
                        // 仅同源下载才附带登录 token，跨源下载（如对象存储/CDN）不泄露凭据。
                        if (!token.isNullOrBlank() && authOrigin != null &&
                            originOf(currentUrl.toString()) == authOrigin
                        ) {
                            setRequestProperty("Authorization", "Bearer $token")
                        }
                    }
                    conn = http
                    val code = http.responseCode
                    if (code in 300..399) {
                        val location = http.getHeaderField("Location")
                        if (location.isNullOrBlank() || redirects >= MAX_REDIRECTS) {
                            return AppUpdateDownloadResult.Err("下载重定向次数过多或缺少目标地址")
                        }
                        val next = try {
                            URL(currentUrl, location)
                        } catch (_: Exception) {
                            return AppUpdateDownloadResult.Err("下载重定向地址无效")
                        }
                        currentUrl = parseDownloadUrl(next.toString(), baseUrl)
                            ?: return AppUpdateDownloadResult.Err("下载重定向到了不安全的地址")
                        redirects += 1
                        continue
                    }
                    if (code !in 200..299) {
                        return AppUpdateDownloadResult.Err("下载失败（HTTP $code）")
                    }
                    val declaredLength = http.contentLengthLong
                    if (declaredLength > MAX_APK_BYTES) {
                        return AppUpdateDownloadResult.Err("安装包超过 256MB 上限，已取消下载")
                    }
                    http.inputStream.use { input ->
                        temp.outputStream().use { output ->
                            val buf = ByteArray(8192)
                            while (true) {
                                val n = input.read(buf)
                                if (n <= 0) break
                                total += n
                                if (total > MAX_APK_BYTES) {
                                    return AppUpdateDownloadResult.Err("安装包超过 256MB 上限，已取消下载")
                                }
                                output.write(buf, 0, n)
                            }
                        }
                    }
                    break
                }
                downloadCompleted = true
            } finally {
                conn?.disconnect()
                // 提前返回（超限/重定向错误等）时清理半截临时文件；正常下载完成则保留给后续校验与改名。
                if (!downloadCompleted && temp.exists()) {
                    temp.delete()
                }
            }

            if (expected.isNotBlank()) {
                val actual = sha256(temp)
                if (!actual.equals(expected, true)) {
                    temp.delete()
                    return AppUpdateDownloadResult.Err("SHA-256 校验失败（下载文件可能已损坏）")
                }
            }
            if (target.exists()) target.delete()
            if (!temp.renameTo(target)) {
                temp.copyTo(target, overwrite = true)
                temp.delete()
            }
            // 安装包就绪后清理旧版本缓存，避免更新包长期累积占用存储（保留本次 target）
            try {
                updatesDir(context).listFiles()?.forEach { f ->
                    if (f.name != target.name) f.delete()
                }
            } catch (_: Exception) {
            }
            return AppUpdateDownloadResult.Ok(target)
        } catch (e: Exception) {
            temp.delete()
            return AppUpdateDownloadResult.Err("下载失败：${e.message ?: "未知错误"}")
        }
    }

    /**
     * 用 FileProvider 调起系统安装器。
     *
     * 只在用户点击「下载并安装」时调用：若尚未授予「安装未知应用」权限，就跳系统设置页引导
     * （Android 8+ 的 per-app 授权），不在检查更新 / 下载阶段索取任何权限。
     */
    fun installApk(context: Context, apkFile: File): AppUpdateInstallResult {
        if (!apkFile.exists()) return AppUpdateInstallResult.Err("安装包不存在，请重新下载")
        // 仅允许安装本应用更新缓存目录内的 .apk，防止调用方传入任意路径安装。
        try {
            val canonical = apkFile.canonicalFile
            val updatesDir = updatesDir(context).canonicalFile
            if (!canonical.name.endsWith(".apk", ignoreCase = true) ||
                canonical.parentFile != updatesDir
            ) {
                return AppUpdateInstallResult.Err("安装包路径不合法")
            }
        } catch (_: Exception) {
            return AppUpdateInstallResult.Err("安装包路径校验失败")
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
            !context.packageManager.canRequestPackageInstalls()
        ) {
            return try {
                val intent = Intent(
                    Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:${context.packageName}"),
                ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                context.startActivity(intent)
                AppUpdateInstallResult.NeedsPermission("请在系统设置中允许本应用「安装未知应用」，返回后再点一次安装")
            } catch (e: Exception) {
                AppUpdateInstallResult.Err("无法打开系统设置：${e.message ?: "未知错误"}")
            }
        }
        return try {
            val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", apkFile)
            val intent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            context.startActivity(intent)
            AppUpdateInstallResult.Started
        } catch (e: ActivityNotFoundException) {
            AppUpdateInstallResult.Err("系统没有可用的安装器：${e.message ?: ""}")
        } catch (e: Exception) {
            AppUpdateInstallResult.Err("调起安装器失败：${e.message ?: "未知错误"}")
        }
    }

    /** 清理 cacheDir/updates 下的旧安装包（可选，在「检查更新」前调用）。 */
    fun clearOldUpdates(context: Context) {
        try {
            updatesDir(context).listFiles()?.forEach { it.delete() }
        } catch (_: Exception) {
        }
    }

    /** 流式 SHA-256（十六进制小写）。 */
    fun sha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buf = ByteArray(8192)
            while (true) {
                val n = input.read(buf)
                if (n <= 0) break
                digest.update(buf, 0, n)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it.toInt() and 0xFF) }
    }
}
