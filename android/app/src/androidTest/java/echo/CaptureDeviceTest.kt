package echo

import android.Manifest.permission.RECORD_AUDIO
import android.content.pm.PackageManager
import android.os.SystemClock
import android.provider.Settings
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.datastore.preferences.core.edit
import androidx.test.runner.lifecycle.ActivityLifecycleMonitorRegistry
import androidx.test.runner.lifecycle.Stage
import android.os.ParcelFileDescriptor
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.Assert.*
import java.io.File

// Run only in the separate -PechoDeviceTest application, with consent and a safe scene.
class CaptureDeviceTest {
    @get:Rule val ui = createEmptyComposeRule()
    private val ctx = InstrumentationRegistry.getInstrumentation().targetContext
    private val libs = File(ctx.filesDir,"libraries")
    private val a = File(libs,uuid())
    private val b = File(libs,uuid())
    private val inst = InstrumentationRegistry.getInstrumentation()
    private lateinit var activity: Main
    private val prefix = "T" + a.name.take(5)

    @Before fun setup() {
        Assume.assumeTrue(ctx.packageName == "com.wsx24.echo.qa")
        check(ctx.getSharedPreferences("api",0).getString("base","").isNullOrBlank())
        listOf(a,b).forEachIndexed { i,d ->
            check(d.mkdirs())
            File(d,"name").writeText("$prefix$i")
        }
        runBlocking { ctx.store.edit { it.remove(current); it[automatic] = true } }
        val cmd = "am start -W -n ${ctx.packageName}/echo.Main"
        ParcelFileDescriptor.AutoCloseInputStream(inst.uiAutomation.executeShellCommand(cmd)).use { it.readBytes() }
        inst.runOnMainSync {
            activity = ActivityLifecycleMonitorRegistry.getInstance()
                .getActivitiesInStage(Stage.RESUMED).filterIsInstance<Main>().single()
        }
    }

    @After fun cleanup() {
        if (!::activity.isInitialized) return
        runBlocking {
            ctx.selectLibrary(a.name,false)
            ctx.selectLibrary(b.name,false)
        }
        inst.runOnMainSync { activity.finish() }
        inst.waitForIdleSync()
        a.deleteRecursively()
        b.deleteRecursively()
    }

    private fun tap(label: String) {
        ui.waitUntil(8000) { ui.onAllNodesWithText(label).fetchSemanticsNodes().isNotEmpty() }
        ui.onNodeWithText(label).performClick()
    }
    private fun back() {
        inst.runOnMainSync { activity.onBackPressedDispatcher.onBackPressed() }
        ui.waitForIdle()
    }
    private fun shoot(dir: File) {
        val n = dir.entries("photo").size
        ui.waitUntil(10000) {
            ui.onAllNodes(hasText("拍照 · 0") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        // Allow camera exposure to settle before the first capture.
        Thread.sleep(700)
        tap("拍照 · 0")
        ui.waitUntil(10000) { dir.entries("photo").size > n }
    }
    private fun selected() = runBlocking { ctx.store.data.first()[current] }

    @Test fun manualLimit() {
        tap("设置")
        ui.onNode(isToggleable()).performClick()
        ui.waitUntil(3000) { runBlocking { ctx.store.data.first()[automatic] == false } }
        tap("保存并返回")
        assertEquals(PackageManager.PERMISSION_GRANTED,ctx.checkSelfPermission(RECORD_AUDIO))
        tap("${prefix}0")
        tap("去拍摄")
        shoot(a)
        ui.onNodeWithText("未录音").assertExists()
        tap("返回")
        assertTrue(a.entries("wav").isEmpty())
        val start = SystemClock.elapsedRealtime()
        tap("说句感受吧~")
        ui.waitUntil(65000) { a.entries("voice").isNotEmpty() }
        val elapsed = SystemClock.elapsedRealtime()-start
        val bytes = a.entries("wav").single().length()-44
        android.util.Log.i("EchoQA","manual wallMs=$elapsed pcmMs=${bytes/32}")
        assertTrue(bytes in 59000L*32..60000L*32)
        assertEquals("manual",a.entries("voice").single().json().getString("binding_source"))
        val photo = a.entries("photo").single().nameWithoutExtension
        assertEquals(photo,a.entries("voice").single().json().getJSONArray("photos").getString(0))
    }

    @Test fun noShotDiscardAndStopLock() {
        tap("${prefix}0")
        repeat(3) {
            tap("相机")
            Thread.sleep(900)
            ui.onNodeWithText("录音中 · 说完了").assertExists()
            tap("返回")
            Thread.sleep(300)
            assertTrue(a.entries("wav").isEmpty() && a.entries("part").isEmpty())
        }
        tap("相机")
        shoot(a)
        tap("录音中 · 说完了")
        shoot(a)
        ui.onNodeWithText("未录音").assertExists()
        tap("返回")
        ui.waitUntil(3000) { a.entries("voice").isNotEmpty() }
        assertEquals(1,a.entries("voice").single().json().getJSONArray("photos").length())
        a.entries("jpg").forEach {
            val image = decodePhoto(it,8)
            android.util.Log.i("EchoQA","portrait ${image.width} x ${image.height}")
            assertTrue(image.height > image.width)
            image.recycle()
        }
    }

    @Test fun crossLibrary() {
        Assume.assumeTrue(Settings.canDrawOverlays(ctx))
        assertNull(selected())
        tap("${prefix}0")
        ui.onNode(isToggleable()).performClick()
        ui.waitUntil(3000) { selected() == a.name }
        back()
        ui.onNodeWithText("${prefix}0 · 创建中").assertExists()
        tap("${prefix}1")
        tap("相机")
        shoot(b)
        tap("返回")
        assertEquals(a.name,selected())
        back()
        ui.onNodeWithTag("toggle-${b.name}").performClick()
        ui.waitUntil(3000) { selected() == b.name }
        tap("${prefix}0")
        inst.runOnMainSync {
            activity.startActivity(android.content.Intent(activity,Main::class.java).setAction("echo.SHORTCUT"))
        }
        shoot(b)
        tap("返回")
        ui.onNodeWithText("${prefix}1").assertExists()
        assertTrue(a.entries("photo").isEmpty())
        assertEquals(2,b.entries("photo").size)
        ui.onNode(isToggleable()).performClick()
        ui.waitUntil(3000) { selected() == null }
        back()
        ui.onNodeWithTag("toggle-${b.name}").performClick()
        ui.waitUntil(3000) { selected() == b.name }
        tap("取消创建中")
        ui.waitUntil(3000) { selected() == null }
        ui.onNodeWithTag("toggle-${b.name}").performClick()
        ui.waitUntil(3000) { selected() == b.name }
        ui.onNodeWithTag("delete-${b.name}").performClick()
        ui.onNode(hasText("删除") and hasAnyAncestor(isDialog())).performClick()
        ui.waitUntil(5000) { !b.exists() && selected() == null }
        assertTrue(a.exists())
    }

    @Test fun shortManualDiscardAndBackground() {
        tap("${prefix}0")
        tap("相机")
        shoot(a)
        Thread.sleep(300)
        back()
        ui.waitUntil(3000) { a.entries("voice").size == 1 }
        tap("说句感受吧~")
        tap("结束补录")
        Thread.sleep(400)
        assertEquals(1,a.entries("voice").size)
        assertTrue(a.entries("part").isEmpty())
        tap("相机")
        Thread.sleep(500)
        ui.onNodeWithText("录音中 · 说完了").assertExists()
        inst.runOnMainSync { activity.moveTaskToBack(true) }
        val deadline = SystemClock.elapsedRealtime() + 3000
        while (a.entries("part").isNotEmpty() && SystemClock.elapsedRealtime() < deadline) {
            Thread.sleep(50)
        }
        assertTrue(a.entries("part").isEmpty())
        assertEquals(1,a.entries("wav").size)
    }

    @Test fun tenShotsAndReopen() {
        tap("${prefix}0")
        tap("相机")
        shoot(a)
        repeat(9) {
            ui.onNodeWithText("拍照 · ",substring=true).performClick()
            Thread.sleep(360)
        }
        ui.waitUntil(12000) { a.entries("voice").size == 1 && a.entries("photo").size == 10 }
        val ids = a.entries("voice").single().json().getJSONArray("photos")
        assertEquals(10,ids.length())
        assertEquals(a.entries("jpg").map { it.nameWithoutExtension }.toSet(),
            (0 until ids.length()).map { ids.getString(it) }.toSet())
        assertEquals(1,a.entries("photo").map { it.json().getString("burst_id") }.distinct().size)
        shoot(a)
        tap("返回")
        ui.waitUntil(4000) { a.entries("voice").size == 2 }
        assertEquals(listOf(1,10),a.entries("voice").map { it.json().getJSONArray("photos").length() }.sorted())
    }
}
