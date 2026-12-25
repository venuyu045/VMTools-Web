package com.vmtools.app.ui

import android.graphics.BitmapFactory
import android.util.LruCache
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.Session
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** 皮肤头像内存缓存（限容 64 张，按 server baseUrl 隔离避免切服串头像）。 */
private val avatarMemoryCache = LruCache<String, ImageBitmap>(64)

/**
 * Bot 皮肤头像（v0.2.0 B3）。
 * 懒加载 GET /api/app/{mf-bots|mcc-instances}/{instanceId}/avatar（带 Authorization，ApiClient.fetchBytes）。
 * 失败（404 / 网络错）→ 回退原来的首字母头像，不阻塞列表。
 */
@Composable
fun BotAvatar(
    session: Session,
    subTab: Int,
    instanceId: String,
    name: String,
    modifier: Modifier = Modifier,
    size: Dp = 46.dp,
    corner: Dp = 16.dp,
    bgColor: Color = Color(0xFF9A958A),
) {
    val key = "${session.baseUrl}|$subTab|$instanceId"
    var bitmap by remember(key) { mutableStateOf(avatarMemoryCache.get(key)) }
    LaunchedEffect(key, session.token) {
        if (bitmap != null) return@LaunchedEffect
        val loaded = withContext(Dispatchers.IO) {
            val basePath = if (subTab == 0) "/api/app/mf-bots" else "/api/app/mcc-instances"
            val encId = ApiClient.encPath(instanceId)
            val bytes = ApiClient.fetchBytes(session.baseUrl, session.token, "$basePath/$encId/avatar")
            if (bytes == null) null
            else runCatching { BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap() }.getOrNull()
        }
        if (loaded != null) {
            avatarMemoryCache.put(key, loaded)
            bitmap = loaded
        }
    }
    Box(
        modifier = modifier.size(size).clip(RoundedCornerShape(corner)).background(bgColor),
        contentAlignment = Alignment.Center,
    ) {
        val bmp = bitmap
        if (bmp != null) {
            Image(
                bitmap = bmp,
                contentDescription = null,
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize(),
            )
        } else {
            // 失败回退：原字母头像（取显示名首字母）。
            Text(
                name.ifBlank { instanceId }.take(1).uppercase(),
                color = Color.White,
                fontSize = 14.sp,
                fontWeight = FontWeight.Bold,
            )
        }
    }
}
