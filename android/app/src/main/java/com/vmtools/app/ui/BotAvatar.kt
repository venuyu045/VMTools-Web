package com.vmtools.app.ui

import android.content.Context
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.vmtools.app.data.ApiClient
import com.vmtools.app.data.Session
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap

/**
 * Bot 皮肤头像两级持久化缓存（内存 LruCache + 本地磁盘 filesDir/vmtools-avatars）：
 * - 冷启动秒开：优先命中内存，未命中直接读磁盘 PNG，无需每次重新下载；
 * - ETag/TTL 静默校验：磁盘缓存 24 小时内免请求网络；过期后先显示旧图，后台携带 If-None-Match 校验，
 *   304 仅更新时间戳（零图片流量），200 覆盖更新，失败保留旧图不闪回首字母；
 * - 并发去重：同一 key 同时被列表与弹窗请求时仅发起一次网络调用；
 * - 负缓存：404 等不可用头像在内存中短时冷却 5 分钟，避免上下滚动刷接口；
 * - 自动限容：最多保留 128 张磁盘头像文件，按最近修改时间淘汰旧文件。
 */
object BotAvatarCache {
    private const val DIR_NAME = "vmtools-avatars"
    private const val IMG_SUFFIX = ".png"
    private const val META_SUFFIX = ".meta"
    private const val MAX_DISK_ENTRIES = 128
    private const val DISK_TTL_MS = 24L * 60L * 60L * 1000L
    private const val NEGATIVE_TTL_MS = 5L * 60L * 1000L

    private val memoryCache = LruCache<String, ImageBitmap>(64)
    private val negativeCache = ConcurrentHashMap<String, Long>()
    private val inFlight = ConcurrentHashMap<String, CompletableDeferred<ImageBitmap?>>()
    private val diskLock = Any()

    @Volatile
    private var cacheDir: File? = null

    data class DiskEntry(
        val bitmap: ImageBitmap,
        val savedAt: Long,
        val etag: String?,
    )

    data class CacheStats(
        val count: Int,
        val bytes: Long,
    )

    /** 在 MainActivity.onCreate 中调用（幂等）。 */
    fun init(context: Context) {
        synchronized(diskLock) {
            try {
                val dir = File(context.applicationContext.filesDir, DIR_NAME)
                if (!dir.exists()) dir.mkdirs()
                cacheDir = dir
            } catch (_: Exception) {
                cacheDir = null
            }
        }
    }

    private fun ensureDir(context: Context?): File? {
        cacheDir?.let { return it }
        if (context != null) init(context)
        return cacheDir
    }

    private fun hashKey(key: String): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(key.toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it.toInt() and 0xFF) }
    }

    private fun imageFile(dir: File, hash: String): File = File(dir, hash + IMG_SUFFIX)
    private fun metaFile(dir: File, hash: String): File = File(dir, hash + META_SUFFIX)

    fun getMemory(key: String): ImageBitmap? = memoryCache.get(key)

    fun isNegativeFresh(key: String): Boolean {
        val exp = negativeCache[key] ?: return false
        if (System.currentTimeMillis() < exp) return true
        negativeCache.remove(key)
        return false
    }

    fun readDisk(key: String, context: Context? = null): DiskEntry? {
        val dir = ensureDir(context) ?: return null
        val hash = hashKey(key)
        return synchronized(diskLock) {
            try {
                val img = imageFile(dir, hash)
                if (!img.exists() || img.length() <= 0L) return@synchronized null
                val bytes = img.readBytes()
                val bmp = BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap()
                    ?: return@synchronized null
                var savedAt = img.lastModified()
                var etag: String? = null
                val meta = metaFile(dir, hash)
                if (meta.exists()) {
                    runCatching {
                        val o = JSONObject(meta.readText(Charsets.UTF_8))
                        savedAt = o.optLong("savedAt", savedAt)
                        etag = o.optString("etag", "").takeIf { it.isNotBlank() }
                    }
                }
                memoryCache.put(key, bmp)
                DiskEntry(bitmap = bmp, savedAt = savedAt, etag = etag)
            } catch (_: Exception) {
                null
            }
        }
    }

    fun isExpired(entry: DiskEntry): Boolean =
        (System.currentTimeMillis() - entry.savedAt) > DISK_TTL_MS

    private fun writeFileAtomic(target: File, content: ByteArray) {
        val parent = target.parentFile
        if (parent != null && !parent.exists()) parent.mkdirs()
        val tmp = File(parent, target.name + ".tmp")
        tmp.writeBytes(content)
        if (!tmp.renameTo(target)) {
            target.delete()
            if (!tmp.renameTo(target)) {
                tmp.copyTo(target, overwrite = true)
                tmp.delete()
            }
        }
    }

    private fun writeMeta(dir: File, hash: String, etag: String?) {
        val json = JSONObject()
            .put("savedAt", System.currentTimeMillis())
            .put("etag", etag ?: "")
            .toString()
            .toByteArray(Charsets.UTF_8)
        writeFileAtomic(metaFile(dir, hash), json)
    }

    private fun pruneIfNeeded(dir: File) {
        val imgs = dir.listFiles { f -> f.isFile && f.name.endsWith(IMG_SUFFIX) } ?: return
        if (imgs.size <= MAX_DISK_ENTRIES) return
        val sorted = imgs.sortedBy { it.lastModified() }
        val toDelete = imgs.size - MAX_DISK_ENTRIES
        for (i in 0 until toDelete) {
            val f = sorted[i]
            val h = f.name.removeSuffix(IMG_SUFFIX)
            f.delete()
            metaFile(dir, h).delete()
        }
    }

    fun saveDisk(key: String, bytes: ByteArray, etag: String?, context: Context? = null): ImageBitmap? {
        val bmp = runCatching { BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap() }.getOrNull()
            ?: return null
        val dir = ensureDir(context)
        if (dir != null) {
            val hash = hashKey(key)
            synchronized(diskLock) {
                try {
                    writeFileAtomic(imageFile(dir, hash), bytes)
                    writeMeta(dir, hash, etag)
                    pruneIfNeeded(dir)
                } catch (_: Exception) {
                    // 落盘失败不影响内存展示
                }
            }
        }
        negativeCache.remove(key)
        memoryCache.put(key, bmp)
        return bmp
    }

    fun touchMeta(key: String, etag: String?, context: Context? = null) {
        val dir = ensureDir(context) ?: return
        val hash = hashKey(key)
        synchronized(diskLock) {
            try {
                writeMeta(dir, hash, etag)
                imageFile(dir, hash).setLastModified(System.currentTimeMillis())
            } catch (_: Exception) {
            }
        }
    }

    /** 后台条件拉取头像（带并发去重、ETag 304 协商、404 负缓存）。 */
    suspend fun fetchAndCache(
        key: String,
        baseUrl: String,
        token: String,
        path: String,
        existingEtag: String?,
        hasDiskFallback: Boolean,
        context: Context? = null,
    ): ImageBitmap? {
        val existingTask = inFlight[key]
        if (existingTask != null) return existingTask.await()

        val deferred = CompletableDeferred<ImageBitmap?>()
        val winner = inFlight.putIfAbsent(key, deferred)
        if (winner != null) return winner.await()

        return try {
            val res = withContext(Dispatchers.IO) {
                ApiClient.fetchBytesConditional(baseUrl, token, path, existingEtag)
            }
            val resultBmp = when (res) {
                is ApiClient.FetchBytesResult.Ok -> {
                    withContext(Dispatchers.IO) { saveDisk(key, res.bytes, res.etag, context) }
                }
                is ApiClient.FetchBytesResult.NotModified -> {
                    withContext(Dispatchers.IO) { touchMeta(key, existingEtag, context) }
                    memoryCache.get(key)
                }
                is ApiClient.FetchBytesResult.Error -> {
                    // 404（且本地无旧图）记录短时负缓存；401 / 网络抖动不记负缓存
                    if (res.code == 404 && !hasDiskFallback) {
                        negativeCache[key] = System.currentTimeMillis() + NEGATIVE_TTL_MS
                    }
                    null
                }
            }
            deferred.complete(resultBmp)
            resultBmp
        } catch (t: Throwable) {
            deferred.complete(null)
            null
        } finally {
            inFlight.remove(key, deferred)
        }
    }

    /** 统计本地磁盘头像缓存数量与占用字节数（用于「我的」页展示）。 */
    fun stats(context: Context? = null): CacheStats {
        val dir = ensureDir(context) ?: return CacheStats(0, 0L)
        return synchronized(diskLock) {
            val files = dir.listFiles { f -> f.isFile && f.name.endsWith(IMG_SUFFIX) } ?: emptyArray()
            CacheStats(count = files.size, bytes = files.sumOf { it.length() })
        }
    }

    /** 清空全部内存与磁盘头像缓存。 */
    fun clearAll(context: Context? = null) {
        memoryCache.evictAll()
        negativeCache.clear()
        val dir = ensureDir(context) ?: return
        synchronized(diskLock) {
            try {
                dir.listFiles()?.forEach { it.delete() }
            } catch (_: Exception) {
            }
        }
    }
}

/**
 * Bot 皮肤头像（内存 + 本地磁盘持久化缓存 + ETag/304 静默校验）。
 * 失败且本地无缓存 → 回退首字母头像，不阻塞列表。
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
    val context = LocalContext.current
    val key = "${session.baseUrl}|$subTab|$instanceId"
    var bitmap by remember(key) { mutableStateOf(BotAvatarCache.getMemory(key)) }

    LaunchedEffect(key, session.token) {
        // 1) 先命中内存：秒开且不阻塞
        val mem = BotAvatarCache.getMemory(key)
        if (mem != null) {
            bitmap = mem
            return@LaunchedEffect
        }

        // 2) 读本地磁盘缓存（冷启动免网络秒开）
        val disk = withContext(Dispatchers.IO) { BotAvatarCache.readDisk(key, context) }
        if (disk != null) {
            bitmap = disk.bitmap
            // 未超过 24h TTL → 直接复用本地缓存，不发网络请求
            if (!BotAvatarCache.isExpired(disk)) return@LaunchedEffect
        } else if (BotAvatarCache.isNegativeFresh(key)) {
            return@LaunchedEffect
        }

        // 3) 本地无缓存或已过期 → 携带 ETag 静默拉取/校验；失败时保留磁盘旧图
        val basePath = when (subTab) {
            0 -> "/api/app/mf-bots"
            2 -> "/api/app/rust-bots"
            else -> "/api/app/mcc-instances"
        }
        val encId = ApiClient.encPath(instanceId)
        val loaded = BotAvatarCache.fetchAndCache(
            key = key,
            baseUrl = session.baseUrl,
            token = session.token,
            path = "$basePath/$encId/avatar",
            existingEtag = disk?.etag,
            hasDiskFallback = disk != null,
            context = context,
        )
        if (loaded != null) {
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
            Text(
                name.ifBlank { instanceId }.take(1).uppercase(),
                color = Color.White,
                fontSize = 14.sp,
                fontWeight = FontWeight.Bold,
            )
        }
    }
}
