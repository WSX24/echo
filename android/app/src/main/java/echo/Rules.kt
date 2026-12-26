package echo

import java.nio.ByteBuffer
import java.nio.ByteOrder

class Round(private var enabled: Boolean) {
    var live = enabled
        private set
    val photos = mutableListOf<String>()
    var last: Long? = null
        private set

    fun shutter(id: String, now: Long): Boolean {
        if (!enabled) return false
        val reopen = !live
        if (reopen) photos.clear()
        live = true
        photos.add(id)
        last = now
        return reopen
    }

    fun due(now: Long) = live && last?.let { now - it >= 5000 } == true

    fun stop(user: Boolean): List<String> {
        if (user) enabled = false
        if (!live) return emptyList()
        live = false
        return photos.toList()
    }
}

class Burst {
    private var last: Long? = null
    private var group = ""
    fun add(id: String, now: Long): String {
        if (last?.let { now - it in 0..4000 } != true) group = id
        last = now
        return group
    }
}

fun currentAfter(current: String?, library: String, on: Boolean) =
    if (on) library else current?.takeUnless { it == library }

class Drag {
    var armed = false
        private set
    fun hold(moved: Boolean): Boolean {
        if (armed || moved) return false
        armed = true
        return true
    }
    fun hit(x: Float, y: Float, radius: Float) = armed && x*x + y*y <= radius*radius
    fun release(x: Float, y: Float, radius: Float): Boolean {
        val close = hit(x, y, radius)
        armed = false
        return close
    }
}

const val CHUNK = 57600
fun wav(pcm: ByteArray, length: Int): ByteArray {
    require(length in 2..CHUNK && length % 2 == 0)
    return header(length) + pcm.copyOf(length)
}
fun header(length: Int) = java.nio.ByteBuffer.allocate(44).order(java.nio.ByteOrder.LITTLE_ENDIAN).apply {
    put("RIFF".toByteArray())
    putInt(length + 36)
    put("WAVEfmt ".toByteArray())
    putInt(16)
    putShort(1)
    putShort(1)
    putInt(16000)
    putInt(32000)
    putShort(2)
    putShort(16)
    put("data".toByteArray())
    putInt(length)
}.array()
