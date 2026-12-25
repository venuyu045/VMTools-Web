package com.vmtools.app.data

import android.content.Context
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest

/**
 * 本地数据缓存（v0.2.0）：filesDir/vmtools-cache/<key 的 SHA-256>.json。
 *
 * 文件格式：{"savedAt": 毫秒时间戳, "data": "接口原始 JSON 文本"}。
 * - 只缓存接口返回的「数据」，绝不缓存 token / 密码。
 * - 写入用「临时文件 → rename」保证原子性，避免半截文件。
 * - 初始化：MainActivity.onCreate 调 init(applicationContext)；退出登录：clearAll()。
 */
object AppCache {
    private const val DIR_NAME = "vmtools-cache"
    private const val FILE_SUFFIX = ".json"

    /** 所有读写都串行化（App 内一般只有主线程 + 少量 IO 线程）。 */
    private val lock = Any()

    @Volatile
    private var cacheDir: File? = null

    /** 初始化缓存目录（幂等）。必须在任何读写之前调用（MainActivity.onCreate）。 */
    fun init(context: Context) {
        synchronized(lock) {
            try {
                val dir = File(context.applicationContext.filesDir, DIR_NAME)
                if (!dir.exists()) dir.mkdirs()
                cacheDir = dir
            } catch (_: Exception) {
                cacheDir = null
            }
        }
    }

    /** key → 文件名：SHA-256 十六进制（避免 key 里的路径分隔符等非法字符）。 */
    private fun fileFor(key: String): File? {
        val dir = cacheDir ?: return null
        val digest = MessageDigest.getInstance("SHA-256").digest(key.toByteArray(Charsets.UTF_8))
        val name = digest.joinToString("") { "%02x".format(it.toInt() and 0xFF) } + FILE_SUFFIX
        return File(dir, name)
    }

    data class CacheEntry(val data: String, val savedAt: Long)

    /** 一次读盘同时取缓存原文与写入时间（避免 UI 连续两次读盘与解析 JSON）。 */
    fun getEntry(key: String): CacheEntry? {
        synchronized(lock) {
            return try {
                val f = fileFor(key) ?: return null
                if (!f.exists()) return null
                val obj = JSONObject(f.readText(Charsets.UTF_8))
                val data = obj.optString("data", "").takeIf { it.isNotEmpty() } ?: return null
                CacheEntry(data = data, savedAt = obj.optLong("savedAt", 0L))
            } catch (_: Exception) {
                null
            }
        }
    }

    /** 读缓存原文；没有 / 损坏 / 未初始化 → null。 */
    fun get(key: String): String? = getEntry(key)?.data

    /** 写缓存（覆盖）。value 是接口返回的原始 JSON 文本。 */
    fun put(key: String, value: String) {
        synchronized(lock) {
            try {
                val f = fileFor(key) ?: return
                val parent = f.parentFile
                if (parent != null && !parent.exists()) parent.mkdirs()
                val wrapper = JSONObject().put("savedAt", System.currentTimeMillis()).put("data", value)
                val tmp = File(parent, f.name + ".tmp")
                tmp.writeText(wrapper.toString(), Charsets.UTF_8)
                if (!tmp.renameTo(f)) {
                    // 部分文件系统 rename 不能覆盖已有文件 → 先删旧再改名，再退回复制。
                    f.delete()
                    if (!tmp.renameTo(f)) {
                        tmp.copyTo(f, overwrite = true)
                        tmp.delete()
                    }
                }
            } catch (_: Exception) {
                // 缓存失败不影响业务，静默忽略。
            }
        }
    }

    /** 该 key 的缓存写入时间（毫秒）；没有 → 0。 */
    fun savedAt(key: String): Long {
        synchronized(lock) {
            return try {
                val f = fileFor(key) ?: return 0L
                if (!f.exists()) return 0L
                JSONObject(f.readText(Charsets.UTF_8)).optLong("savedAt", 0L)
            } catch (_: Exception) {
                0L
            }
        }
    }

    /** 删除单个 key 的缓存。 */
    fun remove(key: String) {
        synchronized(lock) {
            try {
                fileFor(key)?.delete()
            } catch (_: Exception) {
            }
        }
    }

    /** 清空全部缓存（退出登录 / 换账号时调用）。 */
    fun clearAll() {
        synchronized(lock) {
            try {
                val dir = cacheDir ?: return
                dir.listFiles()?.forEach { it.delete() }
            } catch (_: Exception) {
            }
        }
    }
}
