package echo

import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class PhotoTest {
    @get:Rule val temp = TemporaryFolder()

    private fun ten(enabled: Boolean, stopAfter: Int? = null): List<Boolean> {
        val round = Round(enabled)
        val quota = ThumbnailQuota()
        return (1..10).map { n ->
            val now = n * 600L
            round.shutter(n.toString(),now)
            if (n == stopAfter) round.stop(true)
            quota.take(now)
        }
    }

    @Test fun disabledAndDeniedHaveSameQuotaAsRecording() {
        val expected = List(10) { it < 3 }
        assertEquals(expected,ten(true))
        assertEquals(expected,ten(false))
    }

    @Test fun manualStopDoesNotResetQuota() {
        for (n in listOf(1,3,5)) assertEquals(ten(true),ten(true,n))
    }

    @Test fun burstBoundaryIsNotRoundBoundary() {
        val quota = ThumbnailQuota()
        assertTrue(quota.take(0))
        assertTrue(quota.take(1))
        assertTrue(quota.take(2))
        assertFalse(quota.take(5001))
        assertTrue(quota.take(10001))
        assertTrue(quota.take(10002))
        assertTrue(quota.take(10003))
        assertFalse(quota.take(10004))
    }

    @Test fun knownDigestAndStableReimport() {
        val a = temp.newFile("a.jpg")
        val b = temp.newFile("b.jpg")
        a.writeText("abc")
        assertEquals("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",a.sourceFingerprint())
        a.writeBytes(ByteArray(132000) { it.toByte() })
        a.copyTo(b,overwrite=true)
        assertEquals(a.sourceFingerprint(),b.sourceFingerprint())
        b.appendBytes(byteArrayOf(1))
        assertNotEquals(a.sourceFingerprint(),b.sourceFingerprint())
    }
}
