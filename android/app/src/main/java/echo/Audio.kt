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

    val session = recorder.audioSessionId
    private fun trace(event: String) {
        val elapsed = (android.os.SystemClock.elapsedRealtimeNanos() - entered) / 1_000_000
        android.util.Log.d("EchoCapture", "session=$session elapsedMs=$elapsed $event")
    }

    fun stop(ids: List<String>, reason: String) {
        trace("request reason=$reason count=${ids.size}")
        binding = ids
    }

    fun start() {
        try {
            recorder.startRecording()
            check(recorder.recordingState == AudioRecord.RECORDSTATE_RECORDING)
        } catch (e: Exception) {
            trace("stop reason=start_error type=${e.javaClass.simpleName}")
            recorder.release()
            throw e
        }
        val opened = android.os.SystemClock.elapsedRealtimeNanos()
        thread(name = "EchoPCM") {
            runCatching { android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_AUDIO) }
            val first = ByteArray(320)
            val count = try { recorder.read(first,0,first.size) } catch (e: Exception) {
                trace("first_read_exception type=${e.javaClass.simpleName}")
                -1
            }
            val received = android.os.SystemClock.elapsedRealtimeNanos()
            val captured = OffsetDateTime.now()
            val id = uuid()
            val started = captured.minusNanos(received - opened)
                .format(java.time.format.DateTimeFormatter.ISO_OFFSET_DATE_TIME)
            if (count > 0) android.util.Log.d("EchoCapture",
                "session=$session manual=$manual openUs=${(opened-entered)/1000} firstPcmUs=${(received-entered)/1000}")
            val temp = File(dir,"$id.part")
            var stage = "first_read"
            var saved = false
            var error: String? = null
            try {
                if (count <= 0) trace("read_error stage=first_read code=$count")
                check(count > 0)
                stage = "file_open"
                var bytes = count
                RandomAccessFile(temp,"rw").use { out ->
                    out.seek(44)
                    out.write(first,0,count)
                    val buffer = ByteArray(1280)
                    while (binding == null && (!manual || bytes < 1920000)) {
                        stage = "pcm_read"
                        val n = recorder.read(buffer,0,if (manual) minOf(buffer.size,1920000-bytes) else buffer.size)
                        if (n <= 0) trace("read_error stage=pcm_read code=$n")
                        check(n > 0)
                        stage = "file_write"
                        out.write(buffer,0,n)
                        bytes += n
                    }
                    out.seek(0)
                    out.write(header(bytes))
                }
                stage = "finalize"
                if (binding == null && manual) trace("stop reason=manual_sample_limit")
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
            } catch (e: Exception) {
                trace("stop reason=error stage=$stage type=${e.javaClass.simpleName}")
                error = "录音中断，请检查麦克风或存储空间"
            } finally {
                recorder.release()
                temp.delete()
                trace("released saved=$saved failed=${error != null}")
                done(error, saved)
            }
        }
    }
}
