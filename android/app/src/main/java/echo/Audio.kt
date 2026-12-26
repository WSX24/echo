package echo

import android.annotation.SuppressLint
import android.media.*
import org.json.*
import java.io.*
import java.time.OffsetDateTime
import java.util.UUID
import kotlin.concurrent.thread

fun uuid() = UUID.randomUUID().toString()
fun now() = OffsetDateTime.now().format(java.time.format.DateTimeFormatter.ISO_OFFSET_DATE_TIME)

@SuppressLint("MissingPermission")
class Mic(private val dir: File, private val target: String?, private val entered: Long,
          private val done: (String?, Boolean) -> Unit) {
    private val manual = target != null
    private val recorder = AudioRecord(MediaRecorder.AudioSource.MIC, 16000,
        AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
        maxOf(8192, AudioRecord.getMinBufferSize(16000, AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT)))
    @Volatile private var binding: List<String>? = null

    fun stop(ids: List<String>) { binding = ids }

    fun start() {
        try {
            recorder.startRecording()
            check(recorder.recordingState == AudioRecord.RECORDSTATE_RECORDING)
        } catch (e: Exception) {
            recorder.release()
            throw e
        }
        val opened = android.os.SystemClock.elapsedRealtimeNanos()
        thread(name = "EchoPCM") {
            runCatching { android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_AUDIO) }
            val first = ByteArray(320)
            val count = try { recorder.read(first,0,first.size) } catch (_: Exception) { -1 }
            val received = android.os.SystemClock.elapsedRealtimeNanos()
            val captured = OffsetDateTime.now()
            val id = uuid()
            val started = captured.minusNanos(received - opened)
                .format(java.time.format.DateTimeFormatter.ISO_OFFSET_DATE_TIME)
            if (count > 0) android.util.Log.d("EchoCapture",
                "manual=$manual openUs=${(opened-entered)/1000} firstPcmUs=${(received-entered)/1000}")
            val temp = File(dir,"$id.part")
            var saved = false
            var error: String? = null
            try {
                check(count > 0)
                var bytes = count
                RandomAccessFile(temp,"rw").use { out ->
                    out.seek(44)
                    out.write(first,0,count)
                    val buffer = ByteArray(1280)
                    while (binding == null && (!manual || bytes < 1920000)) {
                        val n = recorder.read(buffer,0,if (manual) minOf(buffer.size,1920000-bytes) else buffer.size)
                        check(n > 0)
                        out.write(buffer,0,n)
                        bytes += n
                    }
                    out.seek(0)
                    out.write(header(bytes))
                }
                val ids = binding ?: listOfNotNull(target)
                if (manual && bytes < 32000) error = "补录至少 1 秒"
                else {
                    if (ids.isNotEmpty() && bytes >= 32) {
                        check(temp.renameTo(File(dir,"$id.wav")))
                        File(dir,"$id.voice").persist(JSONObject().put("recorded_at",started)
                            .put("binding_source",if (manual) "manual" else "auto")
                            .put("photos",JSONArray(ids)).toString())
                        saved = true
                    }
                }
            } catch (_: Exception) {
                error = "录音中断，请检查麦克风或存储空间"
            } finally {
                recorder.release()
                temp.delete()
                done(error, saved)
            }
        }
    }
}
