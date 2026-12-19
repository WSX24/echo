package echo

import org.junit.Assert.*
import org.junit.Test
import java.nio.*

class RulesTest {
    @Test fun disabledByDefault() {
        val r = Round(false)
        assertFalse(r.live)
        assertFalse(r.shutter("a",0))
        assertTrue(r.photos.isEmpty())
    }

    @Test fun noShutterNoTimeoutOrBinding() {
        val r = Round(true)
        assertTrue(r.live)
        assertFalse(r.due(120000))
        assertTrue(r.stop(false).isEmpty())
    }

    @Test fun timerResetsAcrossBursts() {
        val r = Round(true)
        val b = Burst()
        assertFalse(r.shutter("a",0))
        assertFalse(r.shutter("b",4500))
        assertNotEquals(b.add("a",0),b.add("b",4500))
        assertFalse(r.due(9499))
        assertTrue(r.due(9500))
        assertEquals(listOf("a","b"),r.stop(false))
        assertTrue(r.shutter("c",9600))
        assertEquals(listOf("c"),r.stop(false))
    }

    @Test fun manualStopLocksSession() {
        val r = Round(true)
        repeat(10) { r.shutter(it.toString(),it*4000L) }
        assertEquals(10,r.stop(true).size)
        assertFalse(r.shutter("next",42000))
        assertFalse(r.live)
    }

    @Test fun burstUsesAdjacentInterval() {
        val b = Burst()
        assertEquals("a",b.add("a",1))
        assertEquals("a",b.add("b",4001))
        assertEquals("a",b.add("c",8001))
        assertEquals("d",b.add("d",12002))
    }

    @Test fun singleSharedSelection() {
        val first = currentAfter(null,"a",true)
        val second = currentAfter(first,"b",true)
        assertEquals("b",second)
        assertEquals("b",currentAfter(second,"a",false))
        assertNull(currentAfter(second,"b",false))
    }

    @Test fun normalDragCannotDismiss() {
        val d = Drag()
        assertFalse(d.hold(true))
        assertFalse(d.armed)
        assertFalse(d.release(0f,0f,28f))
    }

    @Test fun vibrateOnceAndReleaseOutside() {
        val d = Drag()
        assertTrue(d.hold(false))
        assertTrue(d.armed)
        assertFalse(d.hold(false))
        assertTrue(d.hit(0f,28f,28f))
        assertFalse(d.release(28f,28f,28f))
        assertFalse(d.armed)
    }

    @Test fun dropClearsSharedSelection() {
        val d = Drag()
        d.hold(false)
        val close = d.release(1f,1f,28f)
        assertTrue(close)
        assertNull(currentAfter("a","a",!close))
        assertFalse(d.armed)
    }

    @Test fun waveFraming() {
        for (n in listOf(32,1234,CHUNK)) {
            val bytes = wav(ByteArray(CHUNK) { 42 },n)
            val buffer = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
            assertTrue(bytes.size <= 60000)
            assertEquals(n+44,bytes.size)
            assertEquals(n,buffer.getInt(40))
            assertEquals(16000,buffer.getInt(24))
            assertEquals(42,bytes.last().toInt())
        }
    }
}
