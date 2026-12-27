package echo

import java.io.File
import java.security.MessageDigest

// A capture round ends after five seconds without a shutter, even when muted.
// A 4 s burst split only changes presentation.
class ThumbnailQuota {
    private var last: Long? = null
    private var used = 0

    fun take(now: Long): Boolean {
        if (last?.let { now - it >= 5000 } == true) used = 0
        last = now
        if (used >= 3) return false
        used++
        return true
    }
}

fun File.sourceFingerprint(): String {
    val digest = MessageDigest.getInstance("SHA-256")
    inputStream().buffered().use { input ->
        val buffer = ByteArray(64 * 1024)
        while (true) {
            val n = input.read(buffer)
            if (n < 0) break
            digest.update(buffer,0,n)
        }
    }
    val hex = "0123456789abcdef"
    return buildString(64) {
        for (byte in digest.digest()) {
            val value = byte.toInt() and 255
            append(hex[value ushr 4])
            append(hex[value and 15])
        }
    }
}
