package com.vmtools.app.data

import android.content.Context
import android.content.SharedPreferences

/** 登录会话：token 等存 SharedPreferences 私有文件（MODE_PRIVATE）。 */
data class Session(
    val baseUrl: String,
    val token: String,
    val userId: String,
    val gameId: String,
    val role: String,
)

object SessionStore {
    const val DEFAULT_BASE_URL = "https://www.venusyu045.cn"
    private const val PREFS_NAME = "vmtools_session"

    private fun sp(context: Context): SharedPreferences =
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    fun baseUrl(context: Context): String {
        val v = sp(context).getString("base_url", null)
        return if (v.isNullOrBlank()) DEFAULT_BASE_URL else v
    }

    fun lastGameId(context: Context): String =
        sp(context).getString("last_game_id", "") ?: ""

    fun load(context: Context): Session? {
        val p = sp(context)
        val token = p.getString("token", null)
        if (token.isNullOrBlank()) return null
        return Session(
            baseUrl = baseUrl(context),
            token = token,
            userId = p.getString("user_id", "") ?: "",
            gameId = p.getString("game_id", "") ?: "",
            role = p.getString("role", "") ?: "",
        )
    }

    fun saveLogin(context: Context, session: Session) {
        sp(context).edit()
            .putString("base_url", session.baseUrl)
            .putString("token", session.token)
            .putString("user_id", session.userId)
            .putString("game_id", session.gameId)
            .putString("last_game_id", session.gameId)
            .putString("role", session.role)
            .apply()
    }

    fun saveBaseUrl(context: Context, baseUrl: String) {
        sp(context).edit().putString("base_url", baseUrl).apply()
    }

    /**
     * 退出登录：只清 token 等会话字段，保留服务器地址与上次 Game ID，方便再次登录。
     * v0.2.0：同时清空本地数据缓存（切换账号 / 退出登录后不允许看到上一账号的缓存数据）。
     */
    fun clearLogin(context: Context) {
        sp(context).edit()
            .remove("token").remove("user_id").remove("game_id").remove("role")
            .apply()
        AppCache.clearAll()
    }
}
