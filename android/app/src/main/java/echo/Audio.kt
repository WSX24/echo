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
class Mic(private val dir: File, private val target: String?, private val done: (String?) -> Unit) {
    private val manual = target != null
    private val id = uuid()
    private val started = now()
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
        thread(name = "EchoPCM") {
            val temp = File(dir,"$id.part")
            try {
                var bytes = 0
                RandomAccessFile(temp,"rw").use { out ->
                    out.seek(44)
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
                if (manual && bytes < 32000) done("补录至少 1 秒")
                else {
                    if (ids.isNotEmpty() && bytes >= 32) {
                        check(temp.renameTo(File(dir,"$id.wav")))
                        File(dir,"$id.voice").persist(JSONObject().put("recorded_at",started)
                            .put("binding_source",if (manual) "manual" else "auto")
                            .put("photos",JSONArray(ids)).toString())
                    }
                    done(null)
                }
            } catch (_: Exception) {
                done("录音中断，请检查麦克风或存储空间")
            } finally {
                recorder.release()
                temp.delete()
            }
        }
    }
}
