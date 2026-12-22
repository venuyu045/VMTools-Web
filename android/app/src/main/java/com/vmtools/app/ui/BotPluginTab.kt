package com.vmtools.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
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
import androidx.compose.ui.draw.clip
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
 * v0.3.0 · 插件 tab（MF 独有）：
 * GET /api/plugins/status?bot_id= → plugins 数组
 * 字段 name / version / engine / description / enabled（全局）/ bot_enabled（本 bot）
 * Switch 调 BotManageApi.setPluginForBot(name, botId, enabled) → /api/plugins/{name}/enable|disable?bot_id=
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
    if (item.botEngine.isNotBlank() && !item.botEngine.equals("mineflayer", ignoreCase = true)) {
        PluginNotice("该功能仅 Mineflayer 支持", modifier)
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
                    plugins = plugins // 触发重组（列表本身已 replace）
                    msg = "插件 ${p.name} 已为本 bot ${if (next) "启用" else "禁用"}"
                }
                is ApiResult.Err -> {
                    if (r.code == 401) onUnauthorized("登录已过期，请重新登录") else err = r.message.ifBlank { "操作失败，请重试" }
                }
            }
            pending = pending - p.name
        }
    }

    Column(modifier.fillMaxWidth()) {
        Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("插件（MF 独有）", fontSize = 16.sp, fontWeight = FontWeight.Bold, color = VmColors.Ink, modifier = Modifier.weight(1f))
            Text("${plugins.size} 个", fontSize = 12.sp, color = VmColors.Muted)
            PillButton("刷新", onClick = { reload += 1 }, modifier = Modifier.heightIn(min = 44.dp).padding(start = 6.dp), fontSize = 12, enabled = !loading)
        }
        Text(
            "按 bot 控制插件开关：只对本 bot 生效（不改变全局设置）。插件监听 bot 事件并在 bot 进入服务器后自动执行。",
            fontSize = 11.sp, color = VmColors.Muted, modifier = Modifier.padding(top = 2.dp, bottom = 4.dp),
        )
        if (loadErr != null) PluginBanner("获取插件状态失败：$loadErr", true)
        val m1 = msg
        if (!m1.isNullOrBlank()) PluginBanner(m1, false)
        if (!err.isNullOrBlank()) PluginBanner("操作失败：$err", true)

        when {
            loading && plugins.isEmpty() -> LoadingView()
            loadErr != null && plugins.isEmpty() -> ErrorView(loadErr ?: "加载失败", onRetry = { reload += 1 })
            plugins.isEmpty() -> Text("暂无可用插件", fontSize = 12.sp, color = VmColors.Muted, modifier = Modifier.padding(vertical = 24.dp))
            else -> plugins.forEach { p ->
                val shape = RoundedCornerShape(12.dp)
                Row(
                    Modifier.fillMaxWidth().padding(top = 6.dp).clip(shape)
                        .background(VmColors.Card)
                        .border(1.dp, VmColors.Border, shape)
                        .padding(10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(p.name, fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = VmColors.Ink)
                            Text(
                                if (p.botEnabled) " 本 bot 启用" else " 本 bot 禁用",
                                fontSize = 11.sp, color = if (p.botEnabled) VmColors.Success else VmColors.Muted,
                            )
                            Text(
                                if (p.enabled) " · 全局启用" else " · 全局禁用",
                                fontSize = 11.sp, color = if (p.enabled) VmColors.Sec else VmColors.Warning,
                            )
                        }
                        Text(p.description.ifBlank { "—" }, fontSize = 11.sp, color = VmColors.Sec, modifier = Modifier.padding(top = 2.dp))
                        Text("v${p.version} · ${p.engine}", fontSize = 10.sp, color = VmColors.Muted)
                    }
                    Switch(
                        checked = p.botEnabled,
                        onCheckedChange = { next -> toggle(p, next) },
                        enabled = p.name !in pending,
                    )
                }
            }
        }
    }
}

/* ───────────────────────── 本文件私有 ───────────────────────── */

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
            )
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

@Composable
private fun PluginBanner(text: String, danger: Boolean) {
    Box(
        Modifier.fillMaxWidth().padding(top = 4.dp).clip(RoundedCornerShape(10.dp))
            .background(if (danger) VmColors.DangerBg else VmColors.SuccessBg).padding(8.dp),
    ) {
        Text(text, fontSize = 12.sp, color = if (danger) VmColors.Danger else VmColors.Success)
    }
}
