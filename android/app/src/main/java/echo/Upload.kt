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

class UploadFailure(val http: Int, val code: String) : IOException(
    if (code == "MISSING_ORIGINALS") "云端原片已清理，请重新点「上传原片」确认"
    else "HTTP $http · $code"
)

class Upload(private val base: String, private val token: String,
             private val originalTimeoutMs: Int = 120_000,
             private val status: (String)->Unit) {
    private fun connect(path: String): HttpURLConnection {
        require(base.startsWith("https://")) { "请设置 HTTPS 服务地址" }
        return (URL(base.trimEnd('/') + path).openConnection() as HttpURLConnection).apply {
            instanceFollowRedirects = false
            connectTimeout = 10_000
            readTimeout = 45_000
            setRequestProperty("Authorization","Bearer $token")
        }
    }

    private fun response(conn: HttpURLConnection): JSONObject {
        val http = conn.responseCode
        if (http !in 200..299) {
            val code = runCatching {
                conn.errorStream?.bufferedReader()?.use {
                    JSONObject(it.readText()).getJSONObject("error").getString("code")
                }
            }.getOrNull()
            throw UploadFailure(http, code ?: "请求失败")
        }
        return conn.inputStream.bufferedReader().use { JSONObject(it.readText()) }
    }

    private fun post(path: String, key: String, meta: JSONObject, file: File? = null): JSONObject {
        val conn = connect(path)
        try {
            if (meta.optString("kind") == "original") conn.readTimeout = originalTimeoutMs
            conn.requestMethod = "POST"
            conn.doOutput = true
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
            return response(conn)
        } finally { conn.disconnect() }
    }

    // Read every page before touching local state. A failed refresh must not imply consent.
    fun missingOriginals(dir: File): List<File> {
        val remote = File(dir,"remote")
        val states = mutableMapOf<String,Boolean>()
        if (remote.exists()) {
            val path = "/libraries/${Uri.encode(remote.readText())}?limit=100"
            val seen = mutableSetOf<String>()
            var cursor = ""
            do {
                check(seen.add(cursor)) { "库详情游标重复，请重试" }
                val conn = connect(path + if (cursor.isEmpty()) "" else "&cursor=${Uri.encode(cursor)}")
                val page = try { response(conn) } finally { conn.disconnect() }
                val assets = page.getJSONArray("assets")
                for (i in 0 until assets.length()) {
                    val item = assets.getJSONObject(i)
                    states[item.getString("id")] = item.getBoolean("original_ready")
                }
                cursor = if (page.isNull("next_cursor")) "" else page.getString("next_cursor")
            } while (cursor.isNotEmpty())
        }
        val missing = linkedMapOf<String,File>()
        for (photo in dir.entries("photo")) {
            val id = photo.nameWithoutExtension
            val asset = File(dir,"$id.asset").takeIf { it.exists() }?.readText()
            val ready = File(dir,"$id.ready")
            if (asset == null) {
                missing.putIfAbsent("local:" + photo.json().optString("source_fingerprint",id),photo)
            } else if (states[asset] ?: error("服务端详情缺少本地素材，请重新同步")) {
                if (!ready.exists() || ready.readText() != asset) ready.persist(asset)
            } else {
                // A previously successful upload has expired. A timeout without a
                // receipt, in contrast, must keep the same confirmation for retry.
                if (ready.exists()) invalidate(dir,id)
                missing.putIfAbsent("remote:$asset",photo)
            }
        }
        return missing.values.toList()
    }

    private fun invalidate(dir: File, id: String) {
        for (suffix in listOf("confirm","ready")) {
            val file = File(dir,"$id.$suffix")
            if (file.exists() && !file.delete()) throw IOException("无法重置本地原片状态")
        }
    }

    private fun sendOriginal(path: String, dir: File, id: String, asset: String, jpeg: File) {
        val ready = File(dir,"$id.ready")
        if (ready.exists() && ready.readText() == asset) return
        if (ready.exists()) invalidate(dir,id)
        val receipt = File(dir,"$id.confirm")
        val saved = receipt.takeIf { it.exists() }?.readText()
        // Older clients persisted just the timestamp. Keep their in-flight key.
        val legacy = saved != null && !saved.startsWith("{")
        val previous = if (saved != null && !legacy) JSONObject(saved) else null
        val consent = previous?.takeIf { it.getString("asset_id") == asset }
            ?: JSONObject().put("asset_id",asset).put("confirmed_at",if (legacy) saved else now())
                .put("key",if (legacy) "original$id" else uuid())
        if (consent !== previous) receipt.persist(consent.toString())
        val meta = JSONObject().put("kind","original").put("asset_id",asset)
            .put("confirmed_at",consent.getString("confirmed_at"))
        try {
            val result = post(path,consent.getString("key"),meta,jpeg)
            check(result.getBoolean("original_ready"))
            ready.persist(asset)
        } catch (failure: UploadFailure) {
            if (failure.code == "MISSING_ORIGINALS") invalidate(dir,id)
            throw failure
        }
    }

    fun sync(dir: File, originals: Set<String>) {
        val remote = File(dir,"remote")
        if (!remote.exists()) remote.persist(post("/libraries",dir.name,
            JSONObject().put("name",File(dir,"name").readText())).getString("id"))
        val path = "/libraries/${Uri.encode(remote.readText())}/uploads"
        val voices = dir.entries("voice")
        val photos = dir.entries("photo")
        val assets = mutableMapOf<String,String>()
        val selected = mutableSetOf<String>()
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
            val asset = assets.getValue(id)
            if (id in originals && selected.add(asset)) sendOriginal(path,dir,id,asset,jpeg)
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

fun decodePhoto(file: File, sample: Int): Bitmap = file.inputStream().use { input ->
    // Keep one handle for both reads so a concurrent deletion cannot split them.
    val angle = androidx.exifinterface.media.ExifInterface(input).rotationDegrees
    input.channel.position(0)
    val options = BitmapFactory.Options().apply { inSampleSize = sample }
    val source = BitmapFactory.decodeStream(input,null,options)
        ?: throw IOException("无法解码照片")
    if (angle == 0) return@use source
    val matrix = Matrix().apply { postRotate(angle.toFloat()) }
    Bitmap.createBitmap(source,0,0,source.width,source.height,matrix,true).also { source.recycle() }
}
