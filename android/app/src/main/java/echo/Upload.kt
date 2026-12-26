package echo

import android.graphics.*
import android.net.Uri
import org.json.*
import java.io.*
import java.net.*
import java.util.UUID

fun File.entries(ext: String) = listFiles().orEmpty().filter { it.extension == ext }.sortedBy { it.lastModified() }
fun File.json() = JSONObject(readText())
fun File.persist(text: String) {
    val tmp = File(parentFile,"$name.tmp")
    tmp.writeText(text)
    check(tmp.renameTo(this))
}

class Upload(private val base: String, private val token: String,
             private val originalTimeoutMs: Int = 120_000,
             private val status: (String)->Unit) {
    private fun post(path: String, key: String, meta: JSONObject, file: File? = null): JSONObject {
        require(base.startsWith("https://")) { "请设置 HTTPS 服务地址" }
        val url = URL(base.trimEnd('/') + path)
        val conn = url.openConnection() as HttpURLConnection
        try {
            conn.instanceFollowRedirects = false
            conn.connectTimeout = 10000
            conn.readTimeout = if (meta.optString("kind") == "original") originalTimeoutMs else 45_000
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.setRequestProperty("Authorization","Bearer $token")
            val uuid = UUID.nameUUIDFromBytes(key.toByteArray())
            conn.setRequestProperty("Idempotency-Key",uuid.toString())
            val boundary = "Echo$uuid"
            val multipart = meta.has("kind")
            val type = if (multipart) "multipart/form-data; boundary=$boundary" else "application/json"
            conn.setRequestProperty("Content-Type", type)
            val head = buildString {
                if (multipart) append("--$boundary\r\nContent-Disposition: form-data; name=\"meta\"\r\nContent-Type: application/json\r\n\r\n")
                append(meta)
                if (file != null) {
                    append("\r\n--$boundary\r\nContent-Disposition: form-data; name=\"file\"; filename=\"part.${file.extension}\"\r\n")
                    append("Content-Type: " + (if (file.extension == "wav") "audio/wav" else "image/jpeg") + "\r\n\r\n")
                }
            }.toByteArray()
            val tail = if (multipart) "\r\n--$boundary--\r\n".toByteArray() else byteArrayOf()
            conn.setFixedLengthStreamingMode(head.size + (file?.length() ?: 0L) + tail.size)
            conn.outputStream.buffered().use { out ->
                out.write(head)
                file?.inputStream()?.use { input ->
                    val buf = ByteArray(65536)
                    var sent = 0L
                    while (true) {
                        if (Thread.interrupted()) throw InterruptedIOException()
                        val n = input.read(buf)
                        if (n < 0) break
                        out.write(buf,0,n)
                        sent += n
                        if (meta.optString("kind") == "original") status("原片 ${sent*100/file.length()}%")
                    }
                }
                out.write(tail)
            }
            check(conn.responseCode in 200..299) { "HTTP ${conn.responseCode} · ${meta.optString("kind","建库")}" }
            return conn.inputStream.bufferedReader().use { JSONObject(it.readText()) }
        } finally { conn.disconnect() }
    }

    fun sync(dir: File, originals: Set<String>) {
        val remote = File(dir,"remote")
        if (!remote.exists()) remote.persist(post("/libraries",dir.name,
            JSONObject().put("name",File(dir,"name").readText())).getString("id"))
        val path = "/libraries/${Uri.encode(remote.readText())}/uploads"
        val voices = dir.entries("voice")
        val photos = dir.entries("photo")
        val assets = mutableMapOf<String,String>()
        photos.forEachIndexed { i, f ->
            val id = f.nameWithoutExtension
            val mapping = File(dir,"$id.asset")
            val jpeg = File(dir,"$id.jpg")
            if (!mapping.exists()) {
                status("照片 ${i+1}/${photos.size}")
                val data = f.json()
                val thumb = if (data.remove("thumbnail") == true) thumbnail(jpeg) else null
                mapping.persist(post(path,id,data,thumb).getString("asset_id"))
                thumb?.delete()
            }
            assets[id] = mapping.readText()
            val ready = File(dir,"$id.ready")
            if (id in originals && !ready.exists()) {
                val consent = File(dir,"$id.confirm")
                if (!consent.exists()) consent.persist(now())
                val result = post(path,"original$id",JSONObject().put("kind","original")
                    .put("asset_id",mapping.readText()).put("confirmed_at",consent.readText()),jpeg)
                check(result.getBoolean("original_ready"))
                ready.persist("ok")
            }
        }
        for (f in voices) {
            val id = f.nameWithoutExtension
            val receipt = File(dir,"$id.sent")
            if (receipt.exists()) continue
            val meta = f.json()
            val local = meta.remove("photos") as JSONArray
            val ids = (0 until local.length()).mapNotNull { assets[local.getString(it)] }.distinct()
            if (ids.isEmpty()) continue
            val checkpoint = File(dir,"$id.index")
            var index = if (checkpoint.exists()) checkpoint.readText().toInt() else 0
            RandomAccessFile(File(dir,"$id.wav"),"r").use { audio ->
                audio.seek(44L + index.toLong()*CHUNK)
                val pcm = ByteArray(CHUNK)
                while (audio.filePointer < audio.length()) {
                    val n = minOf(CHUNK.toLong(),audio.length()-audio.filePointer).toInt()
                    audio.readFully(pcm,0,n)
                    val part = File(dir,"$id.chunk.wav")
                    part.writeBytes(wav(pcm,n))
                    status("录音 ${audio.filePointer*100/audio.length()}%")
                    post(path,"$id/$index",JSONObject().put("kind","audio_chunk")
                        .put("recording_id",id).put("index",index).put("duration_ms",maxOf(1,n/32)),part)
                    part.delete()
                    checkpoint.persist((++index).toString())
                }
            }
            val result = post(path,"finish$id",meta.put("kind","audio_finish").put("recording_id",id)
                .put("chunk_count",index).put("asset_ids",JSONArray(ids)))
            receipt.persist(result.getString("voice_id"))
        }
        status("上传完成")
    }

    private fun thumbnail(file: File): File {
        val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(file.path,options)
        val longest = maxOf(options.outWidth,options.outHeight)
        options.inJustDecodeBounds = false
        options.inSampleSize = maxOf(1,longest/512)
        val src = decodePhoto(file,options.inSampleSize)
        val scale = minOf(1.0,512.0/maxOf(src.width,src.height))
        val small = Bitmap.createScaledBitmap(src,maxOf(1,(src.width*scale).toInt()),maxOf(1,(src.height*scale).toInt()),true)
        val out = File(file.parentFile,"preview.jpg")
        out.outputStream().use { check(small.compress(Bitmap.CompressFormat.JPEG,85,it)) }
        small.recycle()
        src.recycle()
        return out
    }
}

fun decodePhoto(file: File, sample: Int): Bitmap {
    val source = BitmapFactory.decodeFile(file.path,BitmapFactory.Options().apply { inSampleSize = sample })
    val angle = androidx.exifinterface.media.ExifInterface(file).rotationDegrees
    if (angle == 0) return source
    val matrix = Matrix().apply { postRotate(angle.toFloat()) }
    return Bitmap.createBitmap(source,0,0,source.width,source.height,matrix,true).also { source.recycle() }
}
