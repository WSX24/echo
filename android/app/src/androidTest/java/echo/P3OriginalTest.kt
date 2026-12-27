package echo

import android.graphics.Bitmap
import android.util.Base64
import androidx.test.platform.app.InstrumentationRegistry
import okhttp3.tls.HandshakeCertificates
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.net.URL
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import javax.net.ssl.HttpsURLConnection

// Opt-in loopback fixture only. No account from the installed app is accessed.
class P3OriginalTest {
    @Test fun clearReconfirmAndDeduplicate() {
        val ctx = InstrumentationRegistry.getInstrumentation().targetContext
        val args = InstrumentationRegistry.getArguments()
        val cert = args.getString("localCert")
        assumeTrue(ctx.packageName.endsWith(".qa") && cert != null)
        val leaf = CertificateFactory.getInstance("X.509").generateCertificate(
            Base64.decode(cert!!,Base64.DEFAULT).inputStream()) as X509Certificate
        val old = HttpsURLConnection.getDefaultSSLSocketFactory()
        val root = File(ctx.cacheDir,uuid()).apply { check(mkdir()) }
        val base = "https://127.0.0.1:18787/api/v1"
        val owner = "local-owner-".repeat(4)
        val speech = args.getString("worker") == "yes"
        val other = "local-other-".repeat(4)
        try {
            HttpsURLConnection.setDefaultSSLSocketFactory(HandshakeCertificates.Builder()
                .addTrustedCertificate(leaf).build().sslSocketFactory())
            val jpg = File(root,"source.jpg")
            val image = Bitmap.createBitmap(600,800,Bitmap.Config.ARGB_8888)
            image.eraseColor(0xff226699.toInt())
            if (speech) {
                // An artificial high-contrast pattern gives P4 measurable detail.
                val canvas = android.graphics.Canvas(image)
                val paint = android.graphics.Paint()
                for (x in 0 until 600 step 40) for (y in 0 until 800 step 40) {
                    paint.color = if ((x + y) % 80 == 0) 0xffebb674.toInt() else 0xff15534d.toInt()
                    canvas.drawCircle(x+20f,y+20f,17f,paint)
                }
            }
            jpg.outputStream().use { check(image.compress(Bitmap.CompressFormat.JPEG,90,it)) }
            image.recycle()
            fun library() = File(root,uuid()).apply { check(mkdir()); File(this,"name").writeText("联调") }
            fun add(dir: File): String {
                val id = uuid()
                val file = jpg.copyTo(File(dir,"$id.jpg"))
                val meta = JSONObject().put("kind","photo").put("client_asset_id",id)
                    .put("source_fingerprint",file.sourceFingerprint()).put("captured_at",now())
                    .put("burst_id",id).put("thumbnail",true).put("size_bytes",file.length())
                File(dir,"$id.photo").persist(meta.toString())
                return id
            }
            val dir = library()
            val id = add(dir)
            val alias = add(dir)
            // Only test fixtures are uploaded, never the microphone or camera roll.
            val recording = uuid()
            if (speech) {
                val wav = File(dir,"$recording.wav")
                val conn = URL("https://127.0.0.1:18787/fixture.wav").openConnection() as HttpsURLConnection
                conn.instanceFollowRedirects = false
                conn.connectTimeout = 5000
                conn.readTimeout = 10000
                try {
                    conn.inputStream.use { input -> wav.outputStream().use { input.copyTo(it) } }
                } finally { conn.disconnect() }
                File(dir,"$recording.voice").persist(JSONObject()
                    .put("photos",org.json.JSONArray(listOf(id,alias)))
                    .put("binding_source","auto").put("recorded_at",now()).toString())
                val uploader = Upload(base,owner) {}
                uploader.sync(dir,emptySet())
                check(File(dir,"$recording.index").readText().toInt() > 1)
                val chosen = uploader.missingOriginals(dir).single().nameWithoutExtension
                uploader.sync(dir,setOf(chosen))
                assertTrue(uploader.missingOriginals(dir).isEmpty())
                return
            }
            val pcmSize = 122 * 32000
            File(dir,"$recording.wav").outputStream().use { stream ->
                stream.write(header(pcmSize))
                val second = ByteArray(32000)
                repeat(122) { stream.write(second) }
            }
            File(dir,"$recording.voice").persist(JSONObject()
                .put("photos",org.json.JSONArray(listOf(id,alias)))
                .put("binding_source","auto").put("recorded_at",now()).toString())
            val upload = Upload(base,owner) {}
            upload.sync(dir,emptySet())
            val lib = File(dir,"remote").readText()
            val url = "$base/libraries/$lib"
            fun detail(): JSONObject {
                val conn = URL(url).openConnection() as HttpsURLConnection
                conn.setRequestProperty("Authorization","Bearer $owner")
                return try { conn.inputStream.bufferedReader().use { JSONObject(it.readText()) } }
                finally { conn.disconnect() }
            }
            fun clear() {
                val conn = URL("$url/originals").openConnection() as HttpsURLConnection
                conn.requestMethod = "DELETE"
                conn.setRequestProperty("Authorization","Bearer $owner")
                conn.setRequestProperty("Idempotency-Key",uuid())
                try { assertEquals(204,conn.responseCode) } finally { conn.disconnect() }
            }
            val asset = File(dir,"$id.asset").readText()
            assertEquals(asset,File(dir,"$alias.asset").readText())
            val initial = detail()
            assertEquals(1,initial.getJSONArray("assets").length())
            val voice = initial.getJSONArray("voices").getJSONObject(0)
            assertEquals(122000,voice.getInt("duration_ms"))
            assertEquals(1,voice.getJSONArray("asset_ids").length())
            assertEquals(asset,voice.getJSONArray("asset_ids").getString(0))
            assertEquals("68",File(dir,"$recording.index").readText())
            fun registerElsewhere(token: String): String {
                val second = library()
                val different = add(second)
                Upload(base,token) {}.sync(second,emptySet())
                return File(second,"$different.asset").readText()
            }
            assertEquals(asset,registerElsewhere(owner))
            assertNotEquals(asset,registerElsewhere(other))
            val chosen = upload.missingOriginals(dir).single().nameWithoutExtension
            val selection = setOf(chosen)
            upload.sync(dir,selection)
            val confirm = File(dir,"$chosen.confirm")
            val firstKey = confirm.json().getString("key")
            assertTrue(upload.missingOriginals(dir).isEmpty())
            clear()
            val revision = detail().getString("revision")
            assertEquals(chosen,upload.missingOriginals(dir).single().nameWithoutExtension)
            assertFalse(confirm.exists())
            upload.sync(dir,emptySet())
            assertEquals(1,detail().getJSONObject("missing_originals").getInt("count"))
            upload.sync(dir,selection)
            assertNotEquals(firstKey,confirm.json().getString("key"))
            val after = detail()
            assertNotEquals(revision,after.getString("revision"))
            assertTrue(after.getJSONArray("assets").getJSONObject(0).getBoolean("original_ready"))
            // Simulate loss of the acknowledgement and subsequent server eviction.
            val secondKey = confirm.json().getString("key")
            check(File(dir,"$chosen.ready").delete())
            clear()
            try {
                upload.sync(dir,selection)
                fail("Expected MISSING_ORIGINALS")
            } catch (e: UploadFailure) {
                assertEquals(409,e.http)
                assertEquals("MISSING_ORIGINALS",e.code)
            }
            assertFalse(confirm.exists())
            upload.sync(dir,selection)
            assertNotEquals(secondKey,confirm.json().getString("key"))
            assertTrue(upload.missingOriginals(dir).isEmpty())
        } finally {
            HttpsURLConnection.setDefaultSSLSocketFactory(old)
            root.deleteRecursively()
        }
    }
}
