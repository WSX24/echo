package echo

import androidx.test.platform.app.InstrumentationRegistry
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import org.junit.Assert.*
import org.junit.Test
import java.io.File
import java.io.RandomAccessFile
import java.net.SocketTimeoutException
import java.util.concurrent.TimeUnit.SECONDS
import javax.net.ssl.HttpsURLConnection

class OriginalRetryTest {
    private fun withServer(test: (File,MockWebServer,String) -> Unit) {
        val cache = InstrumentationRegistry.getInstrumentation().targetContext.cacheDir
        val dir = File(cache, uuid()).apply { check(mkdir()) }
        val cert = HeldCertificate.Builder().commonName("localhost")
            .addSubjectAlternativeName("localhost").addSubjectAlternativeName("127.0.0.1").build()
        val tls = HandshakeCertificates.Builder().heldCertificate(cert).build()
        val client = HandshakeCertificates.Builder().addTrustedCertificate(cert.certificate).build()
        val previous = HttpsURLConnection.getDefaultSSLSocketFactory()
        val server = MockWebServer()
        server.bodyLimit = 2048
        server.useHttps(tls.sslSocketFactory(), false)
        server.start()
        try {
            HttpsURLConnection.setDefaultSSLSocketFactory(client.sslSocketFactory())
            val base = server.url("/api/v1").toString()
            test(dir,server,base)
        } finally {
            HttpsURLConnection.setDefaultSSLSocketFactory(previous)
            dir.deleteRecursively()
            server.shutdown()
        }
    }

    @Test fun slowResponseAndIdempotentRetry() = withServer { dir,server,base ->
        val id = uuid()
        val size = 51L * 1024 * 1024 + 512 * 1024
        File(dir,"remote").writeText("lib1")
        File(dir,"$id.asset").writeText("asset1")
        File(dir,"$id.photo").writeText("{}")
        // Synthetic payload tests transport only. No camera roll or real credentials.
        RandomAccessFile(File(dir,"$id.jpg"),"rw").use { it.setLength(size) }
        fun response() = MockResponse().setBody("""{"original_ready":true}""")
        server.enqueue(response().setHeadersDelay(4, SECONDS))
        server.enqueue(response().setHeadersDelay(46, SECONDS))
        val ready = File(dir,"$id.ready")
        try {
            Upload(base,"test",originalTimeoutMs = 1500) {}.sync(dir,setOf(id))
            fail("Expected a read timeout")
        } catch (_: SocketTimeoutException) {
            assertFalse(ready.exists())
        }
        val first = server.takeRequest(5, SECONDS)!!
        assertTrue(first.bodySize > size)
        assertEquals("/api/v1/libraries/lib1/uploads", first.path)
        val uploader = Upload(base,"test") {}
        uploader.sync(dir,setOf(id))
        assertTrue(ready.exists())
        val retry = server.takeRequest(5, SECONDS)!!
        assertNotNull(first.getHeader("Idempotency-Key"))
        assertEquals(first.getHeader("Idempotency-Key"),retry.getHeader("Idempotency-Key"))
        assertEquals(first.bodySize,retry.bodySize)
        assertEquals(first.body.snapshot(),retry.body.snapshot())
        uploader.sync(dir,setOf(id))
        assertEquals(2,server.requestCount)
    }

    @Test fun audioDisconnectResumesAtMissingChunk() = withServer { dir,server,base ->
        val id = uuid()
        File(dir,"remote").writeText("lib1")
        File(dir,"p.asset").writeText("asset1")
        File(dir,"p.photo").writeText("{}")
        File(dir,"$id.voice").writeText("""{"photos":["p"],"binding_source":"manual","recorded_at":"2026-12-01T12:00:00+08:00"}""")
        val pcm = ByteArray(CHUNK + 1600)
        File(dir,"$id.wav").writeBytes(header(pcm.size) + pcm)
        val upload = Upload(base,"test") {}
        server.enqueue(MockResponse().setBody("""{"received":true}"""))
        server.enqueue(MockResponse().setSocketPolicy(okhttp3.mockwebserver.SocketPolicy.DISCONNECT_AFTER_REQUEST))
        try {
            upload.sync(dir,emptySet())
            fail("Expected disconnect")
        } catch (_: java.io.IOException) {
            assertEquals("1",File(dir,"$id.index").readText())
            assertFalse(File(dir,"$id.sent").exists())
        }
        server.enqueue(MockResponse().setBody("""{"received":true}"""))
        server.enqueue(MockResponse().setBody("""{"voice_id":"v1"}"""))
        upload.sync(dir,emptySet())
        assertEquals("v1",File(dir,"$id.sent").readText())
        val requests = List(4) { server.takeRequest(3,SECONDS)!! }
        assertTrue(requests[0].body.readUtf8().contains("\"index\":0"))
        assertEquals(requests[1].getHeader("Idempotency-Key"),requests[2].getHeader("Idempotency-Key"))
        assertEquals(requests[1].body.snapshot(),requests[2].body.snapshot())
        assertTrue(requests[2].body.readUtf8().contains("\"index\":1"))
        val finish = requests[3].body.readUtf8()
        assertTrue(finish.contains("audio_finish") && finish.contains("asset1"))
        upload.sync(dir,emptySet())
        assertEquals(4,server.requestCount)
    }

    @Test fun refreshAllPagesAndReconfirmAfterCleanup() = withServer { dir,server,base ->
        val upload = Upload(base,"test") {}
        File(dir,"remote").writeText("lib1")
        val photo = File(dir,"p.photo").apply { writeText("{}") }
        File(dir,"p.asset").writeText("a1")
        File(dir,"p.jpg").writeText("transport fixture")
        fun success() = MockResponse().setBody("""{"original_ready":true}""")
        fun detail(ready: Boolean) = MockResponse().setBody(
            """{"assets":[{"id":"a1","original_ready":$ready}],"next_cursor":null}""")
        server.enqueue(success())
        upload.sync(dir,setOf("p"))
        val first = server.takeRequest(2,SECONDS)!!
        val key = first.getHeader("Idempotency-Key")
        server.enqueue(detail(true))
        assertTrue(upload.missingOriginals(dir).isEmpty())
        server.takeRequest(2,SECONDS)
        server.enqueue(MockResponse().setBody("""{"assets":[],"next_cursor":"next/page"}"""))
        server.enqueue(detail(false))
        assertEquals(listOf(photo),upload.missingOriginals(dir))
        assertEquals("GET",server.takeRequest(2,SECONDS)!!.method)
        assertTrue(server.takeRequest(2,SECONDS)!!.path!!.contains("cursor=next%2Fpage"))
        assertFalse(File(dir,"p.confirm").exists())
        upload.sync(dir,emptySet())
        assertEquals(4,server.requestCount)
        server.enqueue(success())
        upload.sync(dir,setOf("p"))
        val again = server.takeRequest(2,SECONDS)!!
        assertNotEquals(key,again.getHeader("Idempotency-Key"))
        assertEquals("a1",File(dir,"p.ready").readText())
    }

    @Test fun missingOriginalsOnRetryDoesNotResendWithoutConsent() = withServer { dir,server,base ->
        val upload = Upload(base,"test") {}
        File(dir,"remote").writeText("lib1")
        File(dir,"p.photo").writeText("{}")
        File(dir,"p.asset").writeText("a1")
        File(dir,"p.jpg").writeText("data")
        File(dir,"p.confirm").writeText("2026-12-01T12:00:00+08:00")
        server.enqueue(MockResponse().setResponseCode(409).setBody(
            """{"error":{"code":"MISSING_ORIGINALS","details":{"asset_ids":["a1"]}}}"""))
        try {
            upload.sync(dir,setOf("p"))
            fail("Expected a new confirmation")
        } catch(e: UploadFailure) {
            assertEquals("MISSING_ORIGINALS",e.code)
        }
        val stale = server.takeRequest(2,SECONDS)!!
        assertFalse(File(dir,"p.confirm").exists())
        upload.sync(dir,emptySet())
        assertEquals(1,server.requestCount)
        server.enqueue(MockResponse().setBody("""{"original_ready":true}"""))
        upload.sync(dir,setOf("p"))
        val fresh = server.takeRequest(2,SECONDS)!!
        assertNotEquals(stale.getHeader("Idempotency-Key"),fresh.getHeader("Idempotency-Key"))
        assertFalse(fresh.body.readUtf8().contains("2026-12-01"))
    }
}
