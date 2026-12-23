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
 * v0.4.0 A3：数据版本号驱动的「实时快速内容刷新」。
 *
 * 每 1500ms 调一次 GET /api/app/revision（极轻，只返回 revision 字符串 + 分片版本）。
 * - 第一次成功读到 revision：只记基准，不调用 onChanged（首拉不算变化）。
 * - 之后 revision 字符串变了才调用 onChanged()（调用方通常写 reload += 1 → 触发当前页重拉）。
 * - 用 rememberUpdatedState 包 onChanged：组合更新后的新闭包始终生效，不会用到旧闭包。
 * - LaunchedEffect：离开组合（切 tab / 关页面）自动取消循环，不会在后台继续轮询。
 * - v0.4.0 QA P1-2：生命周期门控 —— ON_STOP 暂停（退后台不轮询）、ON_START 恢复；
 *   用 LocalLifecycleOwner + LifecycleEventObserver 实现（与 BotTerminalPane C3 同款）。
 * - 失败一律静默（含 401）：不强制登出、不提示；下一轮自动再试（页面自己的请求负责 401 提示）。
 */
@Composable
fun ContentRevisionEffect(
    session: Session,
    enabled: Boolean = true,
    onChanged: () -> Unit,
) {
    // rememberUpdatedState：保持 onChanged 为最新闭包（避免 LaunchedEffect 记住创建时的旧回调）。
    val currentOnChanged by rememberUpdatedState(onChanged)
    val baseUrl = session.baseUrl
    val token = session.token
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
    // 跨前后台记住上次 revision：后台期间数据变了，回前台第一次检查即触发 reload。
    var lastRevision by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(baseUrl, token, enabled, foreground) {
        if (!enabled || !foreground) return@LaunchedEffect
        while (true) {
            val result = withContext(Dispatchers.IO) {
                ApiClient.appRevision(baseUrl, token)
            }
            if (result is ApiResult.Ok) {
                val rev = result.data
                if (rev.isNotBlank()) {
                    if (lastRevision == null) {
                        // 首次只记基准，不算变化。
                        lastRevision = rev
                    } else if (rev != lastRevision) {
                        lastRevision = rev
                        currentOnChanged()
                    }
                }
            }
            // 任何失败（含 401）都静默：不强制登出，不打扰用户。
            delay(1500)
        }
    }
}
