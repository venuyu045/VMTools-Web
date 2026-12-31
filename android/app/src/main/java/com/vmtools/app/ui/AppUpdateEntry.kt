package com.vmtools.app.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.BuildConfig
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.AppUpdateDownloadResult
import com.vmtools.app.data.AppUpdateInfo
import com.vmtools.app.data.AppUpdateInstallResult
import com.vmtools.app.data.AppUpdater
import com.vmtools.app.data.Session
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * v0.9.0 · 「我的」页「关于应用」里的「检查更新」入口。
 *
 * 点击 → AppUpdater.checkUpdate（GET /api/app/update/check）→ 弹窗显示新版本说明 →
 * 「下载并安装」→ AppUpdater.downloadApk（cacheDir/updates + SHA-256 校验）→
 * AppUpdater.installApk（FileProvider + 系统安装器；未知来源权限仅在此时按需引导）。
 */
@Composable
fun AppUpdateEntry(
    session: Session,
    onUnauthorized: (String) -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var checking by remember { mutableStateOf(false) }
    var info by remember { mutableStateOf<AppUpdateInfo?>(null) }
    var showDialog by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf("检查服务器是否有新版本") }
    var downloading by remember { mutableStateOf(false) }

    Row(
        modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text("应用更新", fontSize = 13.sp, color = VmColors.Muted)
            Text(status, fontSize = 13.sp, fontWeight = FontWeight.Medium, color = VmColors.Ink)
        }
        OutlinedPillButton(
            text = if (checking) "检查中…" else "检查更新",
            onClick = {
                if (checking) return@OutlinedPillButton
                checking = true
                status = "正在检查更新…"
                scope.launch {
                    val r = withContext(Dispatchers.IO) { AppUpdater.checkUpdate(session.baseUrl, session.token) }
                    checking = false
                    when (r) {
                        is ApiResult.Ok -> {
                            info = r.data
                            showDialog = true
                            status = if (r.data.hasUpdate) "发现新版本 v${r.data.latestVersion}" else "已是最新版本"
                        }
                        is ApiResult.Err -> {
                            if (r.code == 401) onUnauthorized("登录已过期，请重新登录")
                            else status = "检查更新失败：${r.message}"
                        }
                    }
                }
            },
            enabled = !checking,
            fontSize = 12,
        )
    }

    if (showDialog) {
        val current = info
        val hasUpdate = current?.hasUpdate == true
        AlertDialog(
            onDismissRequest = { if (!downloading) showDialog = false },
            containerColor = VmColors.Bg,
            title = { Text(if (hasUpdate) "发现新版本" else "检查更新", fontSize = 18.sp, fontWeight = FontWeight.Bold) },
            text = {
                Column(Modifier.fillMaxWidth()) {
                    if (hasUpdate && current != null) {
                        Text(
                            "当前 v${BuildConfig.VERSION_NAME}（${BuildConfig.VERSION_CODE}） → 最新 v${current.latestVersion}（${current.latestVersionCode}）",
                            fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink,
                        )
                        Spacer(Modifier.height(6.dp))
                        Text(
                            current.releaseNotes.ifBlank { "暂无更新说明" },
                            fontSize = 12.sp, color = VmColors.Sec,
                        )
                        if (current.force) {
                            Spacer(Modifier.height(4.dp))
                            Text("本次为强制更新", fontSize = 12.sp, color = VmColors.Warning)
                        }
                    } else {
                        Text("当前版本 v${BuildConfig.VERSION_NAME}（${BuildConfig.VERSION_CODE}）已是最新版本。", fontSize = 13.sp)
                    }
                    Spacer(Modifier.height(6.dp))
                    Text(status, fontSize = 12.sp, color = VmColors.Muted)
                }
            },
            confirmButton = {
                if (hasUpdate && current != null) {
                    TextButton(onClick = {
                        if (downloading) return@TextButton
                        downloading = true
                        status = "正在下载安装包…"
                        scope.launch {
                            val result = withContext(Dispatchers.IO) {
                                AppUpdater.downloadApk(
                                    context,
                                    current,
                                    session.token,
                                    baseUrl = session.baseUrl,
                                )
                            }
                            downloading = false
                            when (result) {
                                is AppUpdateDownloadResult.Err -> status = result.message
                                is AppUpdateDownloadResult.Ok -> {
                                    when (val installed = AppUpdater.installApk(context, result.file)) {
                                        is AppUpdateInstallResult.Started -> {
                                            status = "已调起系统安装器，请按提示完成安装"
                                            showDialog = false
                                        }
                                        is AppUpdateInstallResult.NeedsPermission -> status = installed.message
                                        is AppUpdateInstallResult.Err -> status = installed.message
                                    }
                                }
                            }
                        }
                    }) {
                        Text(
                            if (downloading) "下载中…" else "下载并安装",
                            color = VmColors.AccentDeep,
                            fontWeight = FontWeight.SemiBold,
                        )
                    }
                } else {
                    TextButton(onClick = { showDialog = false }) { Text("好", color = VmColors.AccentDeep) }
                }
            },
            dismissButton = {
                if (hasUpdate) {
                    TextButton(onClick = { showDialog = false }, enabled = !downloading) { Text("稍后再说") }
                }
            },
        )
    }
}
