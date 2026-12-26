package echo

import android.app.*
import android.content.*
import android.graphics.PixelFormat
import android.os.*
import android.provider.Settings
import android.view.*
import android.view.WindowManager.LayoutParams
import android.widget.ImageView
import androidx.datastore.preferences.core.*
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.*

val Context.store by preferencesDataStore("capture")
val current = stringPreferencesKey("current")
val automatic = booleanPreferencesKey("automatic")

suspend fun Context.selectLibrary(id: String, on: Boolean) {
    if (on && !Settings.canDrawOverlays(this)) return
    val state = store.edit {
        val next = currentAfter(it[current], id, on)
        if (next == null) it.remove(current) else it[current] = next
    }
    val intent = Intent(this, Bubble::class.java)
    if (state[current] == null) stopService(intent)
    else if (on) startForegroundService(intent)
}

class Bubble : Service() {
    private val scope = MainScope()
    private val wm by lazy { getSystemService(WindowManager::class.java) }
    private val size by lazy { (56 * resources.displayMetrics.density).toInt() }
    private lateinit var icon: ImageView
    private lateinit var bin: ImageView
    override fun onBind(intent: Intent?) = null

    private fun params(bottom: Boolean) = LayoutParams(size, size,
        LayoutParams.TYPE_APPLICATION_OVERLAY,
        LayoutParams.FLAG_NOT_FOCUSABLE or (if (bottom) LayoutParams.FLAG_NOT_TOUCHABLE else 0),
        PixelFormat.TRANSLUCENT).apply {
        gravity = if (bottom) Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL else Gravity.TOP or Gravity.LEFT
        y = if (bottom) size / 2 else size * 3
    }

    override fun onCreate() {
        super.onCreate()
        getSystemService(NotificationManager::class.java).createNotificationChannel(
            NotificationChannel("shortcut","拍照快捷入口",NotificationManager.IMPORTANCE_LOW))
        startForeground(1, Notification.Builder(this,"shortcut")
            .setContentTitle("回声 · 悬浮窗拍照已开启")
            .setSmallIcon(android.R.drawable.ic_menu_camera).build())
        icon = ImageView(this).apply {
            setImageResource(android.R.drawable.ic_menu_camera)
            setBackgroundColor(0xdd15564c.toInt())
            contentDescription = "拍照"
        }
        bin = ImageView(this).apply {
            setImageResource(android.R.drawable.ic_menu_delete)
            visibility = View.INVISIBLE
            setBackgroundColor(0xffbe2634.toInt())
        }
        val pos = params(false)
        try {
            wm.addView(icon, pos)
            // Keep the non-touchable drop target visible above the dragged button.
            wm.addView(bin, params(true))
        } catch (_: RuntimeException) {
            scope.launch { store.edit { it.remove(current) }; stopSelf() }
            return
        }
        val drag = Drag()
        var x = 0f
        var y = 0f
        var left = 0
        var top = 0
        var moved = false
        val hold = Runnable {
            if (drag.hold(moved)) {
                icon.performHapticFeedback(HapticFeedbackConstants.LONG_PRESS)
                bin.setBackgroundColor(0xffbe2634.toInt())
                bin.visibility = View.VISIBLE
            }
        }
        val slop = ViewConfiguration.get(this).scaledTouchSlop
        icon.setOnClickListener {
            startActivity(Intent(this, Main::class.java)
                .setAction("echo.SHORTCUT").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
        icon.setOnTouchListener { _, e ->
            val location = IntArray(2)
            bin.getLocationOnScreen(location)
            val dx = e.rawX - location[0] - size/2
            val dy = e.rawY - location[1] - size/2
            val radius = size / 2f
            when (e.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    x = e.rawX
                    y = e.rawY
                    left = pos.x
                    top = pos.y
                    moved = false
                    icon.postDelayed(hold, 500)
                }
                MotionEvent.ACTION_MOVE -> {
                    if (Math.hypot((e.rawX-x).toDouble(), (e.rawY-y).toDouble()) > slop) moved = true
                    if (moved) {
                        pos.x = left + (e.rawX-x).toInt()
                        pos.y = top + (e.rawY-y).toInt()
                        wm.updateViewLayout(icon, pos)
                    }
                    bin.setBackgroundColor(if (drag.hit(dx,dy,radius)) 0xffff7544.toInt() else 0xffbe2634.toInt())
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    icon.removeCallbacks(hold)
                    val click = !moved && !drag.armed
                    val close = drag.release(dx,dy,radius) && moved
                    bin.visibility = View.INVISIBLE
                    if (e.actionMasked == MotionEvent.ACTION_UP) scope.launch {
                        val id = store.data.first()[current] ?: return@launch
                        if (close) selectLibrary(id,false)
                        else if (click) icon.performClick()
                    }
                }
            }
            true
        }
    }

    override fun onDestroy() {
        scope.cancel()
        listOf(icon,bin).filter { it.isAttachedToWindow }.forEach { wm.removeView(it) }
        super.onDestroy()
    }
}
