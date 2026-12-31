package com.vmtools.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import com.vmtools.app.data.AppCache
import com.vmtools.app.ui.AppRoot
import com.vmtools.app.ui.BotAvatarCache
import com.vmtools.app.ui.theme.VMToolsTheme

/**
 * VMTools 安卓 APP v0.2.0 · 单 Activity（Kotlin + Jetpack Compose）。
 *
 * 登录页 → 主页 / 任务（地图画建造）/ 管理（MF Bot 管理）/ 我的，底部 4 Tab。
 */
class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // v0.2.0：初始化本地数据缓存（filesDir/vmtools-cache），页面先读缓存再后台刷新。
        AppCache.init(applicationContext)
        // v0.8.0：初始化 Bot 头像磁盘缓存（filesDir/vmtools-avatars），冷启动秒开免重复加载。
        BotAvatarCache.init(applicationContext)
        setContent {
            VMToolsTheme {
                AppRoot()
            }
        }
    }
}
