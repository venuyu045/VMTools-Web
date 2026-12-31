package com.vmtools.app.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import com.vmtools.app.data.Session
import com.vmtools.app.data.SessionStore

/**
 * 应用根：有 token 进主界面，没有/401 回登录页。
 * 401 的 notice 会显示在登录页顶部（“登录已过期，请重新登录”）。
 */
@Composable
fun AppRoot() {
    val context = LocalContext.current
    var session by remember { mutableStateOf<Session?>(SessionStore.load(context)) }
    var notice by remember { mutableStateOf<String?>(null) }

    val current = session
    if (current == null) {
        LoginScreen(
            initialBaseUrl = SessionStore.baseUrl(context),
            initialGameId = SessionStore.lastGameId(context),
            notice = notice,
            onLoggedIn = { s ->
                session = s
                notice = null
            },
        )
    } else {
        MainScreen(
            session = current,
            onUnauthorized = { msg ->
                SessionStore.clearLogin(context)
                notice = msg.ifBlank { "登录已过期，请重新登录" }
                session = null
            },
            onLogout = {
                SessionStore.clearLogin(context)
                notice = null
                session = null
            },
        )
    }
}
