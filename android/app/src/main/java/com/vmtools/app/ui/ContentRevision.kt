package com.vmtools.app.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.Session
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

/**
 * 统一前台生命周期状态（ON_START 为前台，ON_STOP 退后台）。
 * 所有轮询 Effect 共用此状态，避免 App 退后台或锁屏后持续耗电/耗流量。
 */
@Composable
fun rememberAppForeground(): Boolean {
    val lifecycleOwner = LocalLifecycleOwner.current
    var foreground by remember {
        mutableStateOf(lifecycleOwner.lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED))
    }
    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            when (event) {
                Lifecycle.Event.ON_STOP -> foreground = false
                Lifecycle.Event.ON_START -> foreground = true
                else -> {}
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }
    return foreground
}

/**
 * 数据版本号驱动的「实时快速内容刷新」。
 *
 * 每 1800ms 调一次 GET /api/app/revision：
 * - 若传入 [part]（如 "home" / "all_tasks" / "map_art" / "projection_build" /
 *   "warehouse" / "auto_trade" / "mf_bots" / "mcc_instances"），则**只比对该分片**，
 *   避免其它无关模块变动触发本页全量重拉；
 * - 若后端旧版尚未返回该 part，自动回退比对顶层 revision；
 * - 第一次成功只记基准，不调用 onChanged；
 * - ON_STOP 自动暂停，ON_START 恢复；失败静默忽略。
 */
@Composable
fun ContentRevisionEffect(
    session: Session,
    part: String? = null,
    enabled: Boolean = true,
    intervalMs: Long = 1800L,
    onUnauthorized: ((String) -> Unit)? = null,
    onChanged: () -> Unit,
) {
    val currentOnChanged by rememberUpdatedState(onChanged)
    val currentOnUnauthorized by rememberUpdatedState(onUnauthorized)
    val baseUrl = session.baseUrl
    val token = session.token
    val foreground = rememberAppForeground()
    // 切换监听分片（如 MF ↔ MCC）时重新建立基准，避免误触发一次额外 reload。
    var lastVersion by remember(part) { mutableStateOf<String?>(null) }

    LaunchedEffect(baseUrl, token, part, enabled, foreground, intervalMs) {
        if (!enabled || !foreground) return@LaunchedEffect
        var failStreak = 0
        while (true) {
            val result = withContext(Dispatchers.IO) {
                ApiClient.appRevisionSnapshot(baseUrl, token)
            }
            when (result) {
                is ApiResult.Ok -> {
                    failStreak = 0
                    val snap = result.data
                    val keyVal = if (!part.isNullOrBlank()) {
                        snap.parts[part]?.takeIf { it.isNotBlank() } ?: snap.revision
                    } else {
                        snap.revision
                    }
                    if (keyVal.isNotBlank()) {
                        if (lastVersion == null) {
                            lastVersion = keyVal
                        } else if (keyVal != lastVersion) {
                            lastVersion = keyVal
                            currentOnChanged()
                        }
                    }
                    delay(intervalMs)
                }
                is ApiResult.Err -> {
                    if (result.code == 401) {
                        currentOnUnauthorized?.invoke(result.message)
                        break
                    }
                    failStreak = (failStreak + 1).coerceAtMost(4)
                    val backoff = (intervalMs * (1L shl failStreak)).coerceAtMost(15_000L)
                    delay(backoff)
                }
            }
        }
    }
}
