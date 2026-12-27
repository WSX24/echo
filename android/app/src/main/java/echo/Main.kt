package echo

import android.Manifest.permission.*
import android.content.*
import android.content.pm.PackageManager
import androidx.compose.ui.platform.testTag
import android.media.MediaPlayer
import android.net.Uri
import android.os.*
import android.provider.Settings
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.*
import androidx.activity.result.contract.ActivityResultContracts.*
import androidx.camera.core.*
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.datastore.preferences.core.*
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.first
import org.json.JSONObject
import java.io.File

class Main : ComponentActivity() {
    private val root by lazy { File(filesDir,"libraries").apply { mkdirs() } }
    private var library by mutableStateOf<File?>(null)
    private var camera by mutableStateOf(false)
    private var guide by mutableStateOf(false)
    private var settings by mutableStateOf(false)
    private var version by mutableStateOf(0)
    private var pending by mutableStateOf(0)
    private var writing by mutableStateOf(0)
    private val queue = linkedSetOf<File>()
    private val connectivity by lazy { getSystemService(android.net.ConnectivityManager::class.java) }
    private val network = object : android.net.ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: android.net.Network) {
            runOnUiThread {
                if (!isDestroyed && base.startsWith("https://") && token.isNotBlank()) {
                    queue.addAll(root.listFiles().orEmpty().filter { File(it,"pending").exists() })
                    drain()
                }
            }
        }
    }
    override fun onDestroy() {
        connectivity.unregisterNetworkCallback(network)
        super.onDestroy()
    }

    private fun enqueue(dir: File) {
        if (base.startsWith("https://") && token.isNotBlank()) {
            File(dir,"pending").createNewFile()
            queue.add(dir)
        }
        drain()
    }
    private fun drain() {
        if (uploading || camera || pending > 0 || writing > 0 || isDestroyed) return
        val dir = queue.firstOrNull() ?: return
        queue.remove(dir)
        if (dir.exists()) upload(dir,false) else drain()
    }
    private var thumbnails = ThumbnailQuota()
    private var capture by mutableStateOf<ImageCapture?>(null)
    private var provider: ProcessCameraProvider? = null
    private var burst = Burst()
    private var round = Round(false)
    private var mic by mutableStateOf<Mic?>(null)
    private var manual: String? = null
    private var timeout: Job? = null
    private var player by mutableStateOf<MediaPlayer?>(null)
    private var overlayTarget: String? = null
    private var afterPermission: (() -> Unit)? = null
    private val permissions = registerForActivityResult(RequestMultiplePermissions()) {
        val action = afterPermission
        afterPermission = null
        action?.invoke()
    }
    private val overlays = registerForActivityResult(StartActivityForResult()) {
        overlayTarget?.let { id ->
            if (Settings.canDrawOverlays(this)) lifecycleScope.launch { selectLibrary(id,true) }
            else toast("未授权，仍可在库内拍照")
        }
        overlayTarget = null
    }
    private val prefs by lazy { getSharedPreferences("api",MODE_PRIVATE) }
    private var base by mutableStateOf("")
    private var token by mutableStateOf("")
    private var status by mutableStateOf("")
    private var uploading by mutableStateOf(false)
    private var uploadJob: Job? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        base = prefs.getString("base","").orEmpty()
        token = prefs.getString("token","").orEmpty()
        connectivity.registerDefaultNetworkCallback(network)
        setContent {
            val state by store.data.collectAsState(initial = emptyPreferences())
            MaterialTheme {
                Surface(Modifier.fillMaxSize()) {
                    Column(Modifier.padding(16.dp)) {
                        when {
                            camera -> CameraScreen()
                            settings -> SettingsScreen(state[automatic] == true)
                            library != null -> Detail(library!!,state[current])
                            else -> Libraries(state[current])
                        }
                    }
                    if (guide) AlertDialog(onDismissRequest = {},
                        title = { Text("拍照自动录音") },
                        text = { Text("进入相机即开麦，最后一张后 5 秒停止。可在设置中修改。") },
                        confirmButton = { Button({ choose(true) }) { Text("开启") } },
                        dismissButton = { TextButton({ choose(false) }) { Text("关闭") } })
                    BackHandler(camera || settings || library != null) {
                        if (camera && pending > 0) return@BackHandler
                        when {
                            camera -> leave("back")
                            settings -> settings = false
                            else -> { finishAudio(reason = "detail_back"); stopPlayer(); library = null }
                        }
                    }
                }
            }
        }
        shortcut(intent)
    }

    override fun onResume() {
        super.onResume()
        lifecycleScope.launch {
            val id = store.data.first()[current] ?: return@launch
            selectLibrary(id,Settings.canDrawOverlays(this@Main) && File(root,id).exists())
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        shortcut(intent)
    }

    private fun shortcut(intent: Intent) {
        if (intent.action != "echo.SHORTCUT") return
        lifecycleScope.launch {
            val id = store.data.first()[current] ?: return@launch
            if (camera && library?.name == id) {
                return@launch
            }
            leave("shortcut")
            settings = false
            library = File(root,id)
            openCamera()
        }
    }

    private fun toggle(dir: File, on: Boolean) {
        if (on && !Settings.canDrawOverlays(this)) {
            overlayTarget = dir.name
            runCatching { overlays.launch(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,Uri.parse("package:$packageName"))) }
                .onFailure { toast("请在系统设置中授权悬浮窗") }
        } else lifecycleScope.launch { selectLibrary(dir.name,on) }
    }

    private fun toast(s: String) = Toast.makeText(this,s,Toast.LENGTH_SHORT).show()
    private fun granted(p: String) = checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED
    private fun request(vararg names: String, action: () -> Unit) {
        val missing = names.filterNot(::granted)
        if (missing.isEmpty()) action()
        else {
            afterPermission = action
            permissions.launch(missing.toTypedArray())
        }
    }

    private fun choose(on: Boolean) {
        guide = false
        lifecycleScope.launch { store.edit { it[automatic] = on }; openCamera() }
    }

    private fun openCamera() {
        stopPlayer()
        finishAudio(reason = "open_camera")
        lifecycleScope.launch {
            val auto = store.data.first()[automatic]
            if (auto == null) { guide = true; return@launch }
            request(*if (auto) arrayOf(CAMERA, RECORD_AUDIO) else arrayOf(CAMERA)) {
                if (!granted(CAMERA)) toast("需要相机权限")
                else {
                    val enabled = auto && granted(RECORD_AUDIO)
                    if (auto && !enabled) toast("未开启麦克风，仅拍照")
                    burst = Burst()
                    thumbnails = ThumbnailQuota()
                    round = Round(enabled)
                    val entered = SystemClock.elapsedRealtimeNanos()
                    camera = true
                    if (enabled) begin(null, entered)
                }
            }
        }
    }

    private fun begin(id: String?, entered: Long = SystemClock.elapsedRealtimeNanos()) {
        stopPlayer()
        manual = id
        val dir = library ?: return
        try {
            lateinit var active: Mic
            active = Mic(dir,id,entered) { error, saved -> runOnUiThread {
                writing--
                if (mic === active) {
                    timeout?.cancel()
                    mic = null
                    round.stop(false)
                    manual = null
                }
                if (error != null) toast(error)
                if (saved) enqueue(dir) else drain()
                version++
            } }
            active.start()
            writing++
            mic = active
            if (id != null) timeout = lifecycleScope.launch {
                delay(60000)
                if (mic === active) finishAudio(reason = "manual_limit")
            }
        } catch (_: Exception) {
            round.stop(false)
            manual = null
            toast("麦克风不可用")
        }
    }

    private fun finishAudio(user: Boolean = false, reason: String) {
        timeout?.cancel()
        val ids = manual?.let { listOf(it) } ?: round.stop(user)
        mic?.stop(ids,reason)
        mic = null
        manual = null
    }

    private fun leave(reason: String) {
        finishAudio(reason = reason)
        stopPlayer()
        camera = false
        capture = null
        provider?.unbindAll()
        drain()
    }

    override fun onPause() {
        // Do not keep recording while the system animates the app into the background.
        if (camera || mic != null || player != null) leave("on_pause")
        super.onPause()
    }

    private fun shoot() {
        val device = capture ?: return
        val dir = library ?: return
        val id = uuid()
        val t = SystemClock.elapsedRealtime()
        if (round.due(t)) finishAudio(reason = "expired")
        if (round.shutter(id,t)) begin(null)
        android.util.Log.d("EchoCapture", "shutter session=${mic?.session} live=${round.live} count=${round.photos.size}")
        val meta = JSONObject().put("kind","photo").put("client_asset_id",id)
            .put("captured_at",now()).put("burst_id",burst.add(id,t))
            .put("thumbnail",thumbnails.take(t))
        if (round.live) {
            timeout?.cancel()
            val active = mic
            timeout = lifecycleScope.launch {
                delay(5000)
                if (active != null && mic === active && round.due(SystemClock.elapsedRealtime())) {
                    finishAudio(reason = "timeout")
                }
            }
        }
        val jpeg = File(dir,"$id.jpg")
        pending++
        device.takePicture(ImageCapture.OutputFileOptions.Builder(jpeg).build(),
            ContextCompat.getMainExecutor(this),object : ImageCapture.OnImageSavedCallback {
                override fun onImageSaved(result: ImageCapture.OutputFileResults) {
                    lifecycleScope.launch {
                        try {
                            withContext(Dispatchers.IO + NonCancellable) {
                                meta.put("source_fingerprint",jpeg.sourceFingerprint())
                                    .put("size_bytes",jpeg.length())
                                File(dir,"$id.photo").persist(meta.toString())
                            }
                            version++
                            enqueue(dir)
                        } catch (e: java.io.IOException) {
                            toast("照片登记失败")
                        } finally {
                            pending--
                            drain()
                        }
                    }
                }
                override fun onError(error: ImageCaptureException) {
                    pending--
                    jpeg.delete()
                    drain()
                    toast("拍摄失败，请重试")
                }
            })
    }

    @Composable private fun ColumnScope.CameraScreen() {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Button({ leave("back_button") },enabled = pending == 0) { Text("返回") }
            if (mic != null) Button({ finishAudio(true, "stop_button") }) { Text("录音中 · 说完了") }
            else Text("未录音")
        }
        AndroidView(modifier = Modifier.weight(1f).fillMaxWidth(), factory = { ctx ->
            PreviewView(ctx).also { view ->
                val future = ProcessCameraProvider.getInstance(ctx)
                view.post {
                    future.addListener({
                        if (camera && view.isAttachedToWindow) runCatching {
                            val source = future.get()
                            provider = source
                            val preview = Preview.Builder().build()
                            preview.setSurfaceProvider(view.surfaceProvider)
                            val device = ImageCapture.Builder().setTargetRotation(view.display.rotation)
                                .setCaptureMode(ImageCapture.CAPTURE_MODE_MINIMIZE_LATENCY).build()
                            source.bindToLifecycle(this@Main,CameraSelector.DEFAULT_BACK_CAMERA,preview,device)
                            capture = device
                        }.onFailure { toast("无法启动相机"); leave("camera_error") }
                    },ContextCompat.getMainExecutor(ctx))
                }
            }
        })
        Button({ shoot() },modifier = Modifier.fillMaxWidth().height(72.dp),enabled = capture != null) {
            Text("拍照 · $pending")
        }
    }

    private fun stopPlayer() { player?.release(); player = null }
    private fun play(file: File) {
        if (player != null) { stopPlayer(); return }
        runCatching {
            val p = MediaPlayer()
            player = p
            p.setDataSource(file.path)
            p.setOnCompletionListener { stopPlayer() }
            p.setOnErrorListener { _,_,_ -> stopPlayer(); true }
            p.prepare()
            p.start()
        }.onFailure { stopPlayer(); toast("无法播放") }
    }

    private fun upload(dir: File, originals: Boolean, allowed: Set<String> = emptySet(),
                       preview: ((List<File>) -> Unit)? = null) {
        if (uploading) return
        if (preview == null) queue.remove(dir)
        uploading = true
        status = "正在同步"
        val client = Upload(base,token) { s -> runOnUiThread { status = s } }
        uploadJob = lifecycleScope.launch {
            try {
                if (preview != null) {
                    val missing = runInterruptible(Dispatchers.IO) { client.missingOriginals(dir) }
                    status = if (missing.isEmpty()) "原片已全部就绪" else ""
                    if (library == dir && !camera && missing.isNotEmpty()) preview(missing)
                } else {
                    runInterruptible(Dispatchers.IO) { client.sync(dir,if (originals) allowed else emptySet()) }
                    if (dir !in queue) File(dir,"pending").delete()
                }
            }
            catch (_: CancellationException) {
                if (preview == null) {
                    queue.remove(dir)
                    File(dir,"pending").delete()
                }
                status = "已取消"
            }
            catch (_: java.net.SocketTimeoutException) {
                status = if (originals) "上传超时，请重新确认上传原片，已成功的文件会跳过" else "连接超时，请点同步 / 重试"
            }
            catch (e: Exception) { status = "失败 · ${e.message}" }
            finally { uploading = false; version++; drain() }
        }
    }

    @Composable private fun SettingsScreen(auto: Boolean) {
        Text("拍照自动录音")
        Switch(auto,{ on -> lifecycleScope.launch { store.edit { it[automatic] = on } } })
        OutlinedTextField(base,{ base = it.trim() },label = { Text("HTTPS 地址（含 /api/v1）") })
        OutlinedTextField(token,{ token = it.trim() },label = { Text("Bearer 凭证") },
            visualTransformation = PasswordVisualTransformation())
        Button({
            prefs.edit().putString("base",base).putString("token",token).apply()
            settings = false
        }) { Text("保存并返回") }
    }

    @Composable private fun Libraries(active: String?) {
        var name by remember { mutableStateOf("") }
        var deleting by remember { mutableStateOf<File?>(null) }
        var removing by remember { mutableStateOf(false) }
        Button({ settings = true }) { Text("设置") }
        OutlinedTextField(name,{ if (it.length <= 20) name = it },label = { Text("库名") })
        Button({
            val dir = File(root,uuid())
            dir.mkdirs()
            File(dir,"name").writeText(name.trim())
            version++
            library = dir
        },enabled = name.isNotBlank()) { Text("建库") }
        val dirs = remember(version) {
            root.listFiles().orEmpty().mapNotNull { dir ->
                try {
                    dir to File(dir,"name").readText()
                } catch (_: java.io.IOException) {
                    null
                }
            }
        }
        LazyColumn {
            items(dirs,key = { it.first.name }) { (dir,title) ->
                val on = dir.name == active
                TextButton({ library = dir }) { Text(title + if (on) " · 创建中" else "") }
                Row {
                    TextButton({ toggle(dir,!on) },Modifier.testTag("toggle-${dir.name}")) { Text(if (on) "取消创建中" else "设为当前创建中") }
                    TextButton({ deleting = dir },Modifier.testTag("delete-${dir.name}"),enabled = !uploading && pending == 0 && writing == 0) { Text("删除") }
                }
            }
        }
        deleting?.let { dir ->
            AlertDialog(onDismissRequest = { if (!removing) deleting = null },title = { Text("删除本地库及其照片和录音？") },
                confirmButton = { Button({ lifecycleScope.launch {
                    if (removing || uploading || pending != 0 || writing != 0) return@launch
                    removing = true
                    queue.remove(dir)
                    selectLibrary(dir.name,false)
                    val deleted = withContext(Dispatchers.IO) { dir.deleteRecursively() }
                    if (!deleted) toast("部分文件删除失败")
                    removing = false
                    deleting = null
                    version++
                } },enabled = !removing && !uploading) { Text("删除") } },
                dismissButton = { TextButton({ deleting = null },enabled = !removing) { Text("取消") } })
        }

    }

    @Composable private fun Detail(dir: File, active: String?) {
        val groups = remember(dir,version) { dir.entries("photo").groupBy { it.json().getString("burst_id") } }
        val voices = remember(dir,version) { dir.entries("voice").flatMap { f ->
            val ids = f.json().getJSONArray("photos")
            (0 until ids.length()).map { ids.getString(it) to File(dir,f.nameWithoutExtension+".wav") }
        }.groupBy({ it.first },{ it.second }) }
        var confirm by remember(dir) { mutableStateOf<List<File>?>(null) }
        Row {
            Text(File(dir,"name").readText(),Modifier.weight(1f))
            Button({ openCamera() }) { Text("相机") }
        }
        Row {
            Text("悬浮窗拍照")
            Switch(active == dir.name,{ toggle(dir,it) })
        }
        if (groups.isEmpty()) Button({ openCamera() }) { Text("去拍摄") }
        if (mic != null) Button({ finishAudio(reason = "manual_button") }) { Text("结束补录") }
        Row {
            Button({ upload(dir,false) },enabled = !uploading && pending == 0 && writing == 0) { Text("同步 / 重试") }
            if (uploading) TextButton({ uploadJob?.cancel() }) { Text("取消") }
            else TextButton({ upload(dir,true,preview = { confirm = it }) },enabled = groups.isNotEmpty() && pending == 0 && writing == 0) { Text("上传原片") }
        }
        Text(status)
        confirm?.let { missing ->
            val bytes = missing.sumOf { it.json().getLong("size_bytes") }
            AlertDialog(onDismissRequest = { confirm = null },
                title = { Text("确认上传 ${missing.size} 张原片（${bytes/1024} KB）？") },
                confirmButton = { Button({ confirm = null; upload(dir,true,missing.map { it.nameWithoutExtension }.toSet()) },enabled = !uploading) { Text("上传") } },
                dismissButton = { TextButton({ confirm = null }) { Text("取消") } })
        }
        LazyColumn {
            items(groups.values.toList().asReversed(),key = { it.first().name }) { group ->
                var expanded by remember { mutableStateOf(false) }
                if (group.size > 1) TextButton({ expanded = !expanded }) { Text("连拍 ×${group.size} · " + if (expanded) "收起" else "展开") }
                for (photo in if (expanded) group else group.take(1)) {
                    val id = photo.nameWithoutExtension
                    val image by produceState<Result<android.graphics.Bitmap>?>(null,id) {
                        value = withContext(Dispatchers.IO) {
                            try {
                                Result.success(decodePhoto(File(dir,"$id.jpg"),8))
                            } catch (e: java.io.IOException) {
                                Result.failure(e)
                            }
                        }
                    }
                    if (image?.isFailure == true) Text("照片已丢失或损坏")
                    image?.getOrNull()?.let { Image(it.asImageBitmap(),"照片",Modifier.height(160.dp)) }
                    voices[id]?.forEach { file ->
                        TextButton({ play(file) },enabled = mic == null) { Text(if (player == null) "播放原声" else "停止播放") }
                    }
                    TextButton({
                        request(RECORD_AUDIO) {
                            if (granted(RECORD_AUDIO)) begin(id) else toast("补录需要麦克风权限")
                        }
                    },enabled = mic == null) { Text("说句感受吧~") }
                }
            }
        }
    }
}
