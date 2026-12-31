package com.vmtools.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.data.ApiResult
import com.vmtools.app.data.BotManageApi
import com.vmtools.app.data.MfBotItem
import com.vmtools.app.data.Session
import com.vmtools.app.data.str
import com.vmtools.app.ui.theme.VmColors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/**
 * 插件 Tab（MF 独有，优化版）：统一主题色 Switch 与状态标签层级。
 */
@Composable
fun BotPluginTab(
    session: Session,
    item: MfBotItem,
    onUnauthorized: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    if (item.botId.isBlank()) {
        PluginNotice("该实例未绑定 Bot，无法使用此功能", modifier)
        return
    }
    val engLower = item.botEngine.trim().lowercase()
    if (engLower.isNotBlank() && engLower !in listOf("mineflayer", "mf", "rust_afk", "rust")) {
        PluginNotice("该功能仅 Mineflayer / Rust 支持", modifier)
        return
    }

    val botId = item.botId
    val scope = rememberCoroutineScope()

    var plugins by remember(botId) { mutableStateOf<List<BotPluginItem>>(emptyList()) }
    var loading by remember(botId) { mutableStateOf(true) }
    var loadErr by remember(botId) { mutableStateOf<String?>(null) }
    var reload by remember(botId) { mutableStateOf(0) }
    var msg by remember(botId) { mutableStateOf<String?>(null) }
    var err by remember(botId) { mutableStateOf<String?>(null) }
    var pending by remember(botId) { mutableStateOf(setOf<String>()) }

    LaunchedEffect(botId, reload) {
        loading = true
        when (val r = withContext(Dispatchers.IO) { BotManageApi.botPluginStatus(session.baseUrl, session.token, botId) }) {
            is ApiResult.Ok -> {
                plugins = parseBotPlugins(r.data)
                loadErr = null
            }
            is ApiResult.Err -> {
                if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else loadErr = r.message
            }
        }
        loading = false
    }

    fun toggle(p: BotPluginItem, next: Boolean) {
        if (p.name in pending) return
        pending = pending + p.name
        msg = null
        err = null
        scope.launch {
            when (val r = withContext(Dispatchers.IO) {
                BotManageApi.setPluginForBot(session.baseUrl, session.token, p.name, botId, next)
            }) {
                is ApiResult.Ok -> {
                    plugins = plugins.map { if (it.name == p.name) it.copy(botEnabled = next) else it }
                    msg = "插件 ${p.name} 已为本 Bot ${if (next) "启用" else "禁用"}"
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else err = r.message.ifBlank { "操作失败，请重试" }
                }
            }
            pending = pending - p.name
        }
    }

    Column(modifier.fillMaxWidth().padding(bottom = 16.dp)) {
        SectionTitle(
            title = "插件控制（${plugins.size}）",
            actionLabel = if (loading) "刷新中…" else "刷新",
            onAction = { reload += 1 },
        )
        Text(
            "开关仅影响当前 Bot，不改变全局插件配置。",
            fontSize = 11.sp,
            color = VmColors.Muted,
            modifier = Modifier.padding(bottom = 8.dp),
        )
        if (loadErr != null) VmNoticeBanner("获取插件状态失败：$loadErr", tone = NoticeTone.Danger, modifier = Modifier.padding(bottom = 6.dp))
        val m1 = msg
        if (!m1.isNullOrBlank()) VmNoticeBanner(m1, tone = NoticeTone.Success, onDismiss = { msg = null }, modifier = Modifier.padding(bottom = 6.dp))
        if (!err.isNullOrBlank()) VmNoticeBanner("操作失败：$err", tone = NoticeTone.Danger, onDismiss = { err = null }, modifier = Modifier.padding(bottom = 6.dp))

        when {
            loading && plugins.isEmpty() -> LoadingView()
            loadErr != null && plugins.isEmpty() -> ErrorView(loadErr ?: "加载失败", onRetry = { reload += 1 })
            plugins.isEmpty() -> VmCard(padding = 12.dp) {
                EmptyView("暂无可用插件")
            }
            else -> VmCard(padding = 6.dp, corner = 18.dp) {
                plugins.forEachIndexed { idx, p ->
                    Row(
                        Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f).padding(end = 10.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(p.name, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                                Spacer(Modifier.width(6.dp))
                                SmallTag(
                                    if (p.enabled) "全局开" else "全局关",
                                    fg = if (p.enabled) VmColors.Success else VmColors.Warning,
                                    bg = if (p.enabled) VmColors.SuccessBg else VmColors.WarningBg,
                                )
                            }
                            Spacer(Modifier.height(3.dp))
                            Text(p.description.ifBlank { "—" }, fontSize = 12.sp, color = VmColors.Sec)
                            Text("v${p.version} · ${p.engine}", fontSize = 10.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 2.dp))
                        }
                        Switch(
                            checked = p.botEnabled,
                            onCheckedChange = { next -> toggle(p, next) },
                            enabled = p.name !in pending,
                            colors = vmSwitchColors(),
                        )
                    }
                    if (idx < plugins.lastIndex) {
                        ThinDivider(Modifier.padding(horizontal = 10.dp))
                    }
                }
            }
        }
    }
}

private data class BotPluginItem(
    val name: String = "",
    val version: String = "",
    val engine: String = "",
    val description: String = "",
    val enabled: Boolean = false,
    val botEnabled: Boolean = false,
)

private fun parseBotPlugins(o: JSONObject): List<BotPluginItem> {
    val arr = o.optJSONArray("plugins") ?: return emptyList()
    val out = ArrayList<BotPluginItem>(arr.length())
    for (i in 0 until arr.length()) {
        val p = arr.optJSONObject(i) ?: continue
        out.add(
            BotPluginItem(
                name = p.str("name", ""),
                version = p.str("version", ""),
                engine = p.str("engine", ""),
                description = p.str("description", ""),
                enabled = p.optBoolean("enabled", false),
                botEnabled = p.optBoolean("bot_enabled", false),
            ),
        )
    }
    return out
}

@Composable
private fun PluginNotice(text: String, modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().padding(vertical = 24.dp), contentAlignment = Alignment.Center) {
        Text(text, fontSize = 14.sp, color = VmColors.Muted, textAlign = TextAlign.Center)
    }
}
