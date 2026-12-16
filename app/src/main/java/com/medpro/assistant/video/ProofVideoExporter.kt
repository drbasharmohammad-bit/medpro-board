package com.medpro.assistant.video

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas as AndroidCanvas
import android.media.*
import android.util.Log
import androidx.compose.ui.graphics.asAndroidBitmap
import com.medpro.assistant.board.*
import com.medpro.assistant.board.SilentSpeechOutput
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Proof-video exporter: renders the board turn frame by frame with the same
 * BoardPainter the app uses (camera follows the pen), encodes H.264 + AAC
 * into an MP4 in external files. Triggered via intent extra for CI/emulator.
 */
object ProofVideoExporter {
    private const val TAG = "ProofVideo"
    private const val W = 720
    private const val H = 1280
    private const val FPS = 24

    private val running = java.util.concurrent.atomic.AtomicBoolean(false)

    suspend fun export(
        context: Context,
        turnAsset: String = "proof_turn.json",
        outName: String = "proof_board.mp4"
    ): File = withContext(Dispatchers.Default) {
        // Single-flight: activity recreation must not start a second export
        // writing the same file (that interleaves two muxers into garbage).
        if (!running.compareAndSet(false, true)) {
            Log.i(TAG, "export already running; ignoring duplicate trigger")
            return@withContext File(context.getExternalFilesDir(null), outName)
        }
        try {
            exportInternal(context, turnAsset, outName)
        } finally {
            running.set(false)
        }
    }

    private suspend fun exportInternal(
        context: Context,
        turnAsset: String,
        outName: String
    ): File {
        val json = context.assets.open(turnAsset).bufferedReader().readText()
        val turn = BoardJson.parseTurn(json)
        val player = TurnPlayer(SilentSpeechOutput())
        player.load(turn)
        val totalMs = player.totalDurationMs()
        Log.i(TAG, "turn ${turn.boardUuid} steps=${turn.timeline.steps.size} totalMs=$totalMs")

        val outFile = File(context.getExternalFilesDir(null), outName)
        val tmpFile = File(
            context.getExternalFilesDir(null),
            "$outName.${System.currentTimeMillis()}.tmp.mp4"
        )
        val muxer = MediaMuxer(tmpFile.absolutePath, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4)

        // ---- video encoder (surface input) ----
        val videoFormat = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, W, H).apply {
            setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface)
            setInteger(MediaFormat.KEY_BIT_RATE, 2_500_000)
            setInteger(MediaFormat.KEY_FRAME_RATE, FPS)
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 2)
        }
        val videoCodec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
        videoCodec.configure(videoFormat, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        val inputSurface = videoCodec.createInputSurface()
        videoCodec.start()

        // ---- audio: decode step wavs to PCM, encode AAC ----
        val sampleRate = 24000
        val pcmSegments = mutableListOf<Pair<Long, ShortArray>>() // startMs -> pcm
        var accMs = 0L
        for (step in turn.timeline.steps) {
            val dur = player.stepDurationMs(step)
            val ref = step.speechAudio
            if (!ref.isNullOrBlank()) {
                val pcm = decodeAssetToPcm(context, ref, sampleRate)
                if (pcm != null) pcmSegments.add(accMs to pcm)
            }
            accMs += dur + step.delayMs
        }
        val totalSamples = (totalMs * sampleRate / 1000).toInt()
        val mix = ShortArray(totalSamples)
        for ((startMs, pcm) in pcmSegments) {
            val off = (startMs * sampleRate / 1000).toInt()
            for (i in pcm.indices) {
                val idx = off + i
                if (idx in mix.indices) {
                    mix[idx] = (mix[idx] + pcm[i]).coerceIn(-32768, 32767).toShort()
                }
            }
        }
        val audioFormat = MediaFormat.createAudioFormat(MediaFormat.MIMETYPE_AUDIO_AAC, sampleRate, 1).apply {
            setInteger(MediaFormat.KEY_AAC_PROFILE, MediaCodecInfo.CodecProfileLevel.AACObjectLC)
            setInteger(MediaFormat.KEY_BIT_RATE, 96_000)
            setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 16384)
        }
        val audioCodec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_AAC)
        audioCodec.configure(audioFormat, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        audioCodec.start()

        var videoTrack = -1
        var audioTrack = -1
        var muxerStarted = false
        var videoPtsOffsetUs = -1L // surface timestamps have arbitrary origin; normalize to 0
        val bufferInfo = MediaCodec.BufferInfo()

        fun drain(codec: MediaCodec, isVideo: Boolean, endOfStream: Boolean) {
            while (true) {
                val idx = codec.dequeueOutputBuffer(bufferInfo, if (endOfStream) 10_000 else 0)
                when {
                    idx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                        if (isVideo) videoTrack = muxer.addTrack(codec.outputFormat)
                        else audioTrack = muxer.addTrack(codec.outputFormat)
                        if (videoTrack >= 0 && audioTrack >= 0 && !muxerStarted) {
                            muxer.start(); muxerStarted = true
                        }
                    }
                    idx >= 0 -> {
                        val buf = codec.getOutputBuffer(idx)
                        if (buf != null && bufferInfo.size > 0 && muxerStarted) {
                            buf.position(bufferInfo.offset)
                            buf.limit(bufferInfo.offset + bufferInfo.size)
                            if (isVideo) {
                                if (videoPtsOffsetUs < 0) videoPtsOffsetUs = bufferInfo.presentationTimeUs
                                bufferInfo.presentationTimeUs -= videoPtsOffsetUs
                            }
                            muxer.writeSampleData(if (isVideo) videoTrack else audioTrack, buf, bufferInfo)
                        }
                        val eos = bufferInfo.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0
                        codec.releaseOutputBuffer(idx, false)
                        if (eos) return
                    }
                    else -> return
                }
            }
        }

        // feed audio fully first (encoder buffers), drain as we go
        var audioPos = 0
        val pcmBytes = ByteBuffer.allocate(mix.size * 2).order(ByteOrder.LITTLE_ENDIAN)
        mix.forEach { pcmBytes.putShort(it) }
        val pcmArr = pcmBytes.array()
        var audioDone = false
        fun feedAudio() {
            if (audioDone) return
            val idx = audioCodec.dequeueInputBuffer(0)
            if (idx < 0) return
            val buf = audioCodec.getInputBuffer(idx) ?: return
            buf.clear()
            val chunk = minOf(buf.capacity(), pcmArr.size - audioPos)
            if (chunk <= 0) {
                audioCodec.queueInputBuffer(idx, 0, 0, totalMs * 1000, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                audioDone = true
            } else {
                buf.put(pcmArr, audioPos, chunk)
                val ptsUs = audioPos / 2 * 1_000_000L / sampleRate
                audioCodec.queueInputBuffer(idx, 0, chunk, ptsUs, 0)
                audioPos += chunk
            }
        }

        // ---- render frames ----
        val camera = BoardCamera()
        camera.following = true
        val painter = BoardPainter()
        val frameCount = (totalMs * FPS / 1000).toInt().coerceAtLeast(1)
        var lastStep = -1
        val frameBitmap = Bitmap.createBitmap(W, H, Bitmap.Config.ARGB_8888)

        val exportStartNs = System.nanoTime()
        for (f in 0 until frameCount) {
            val tMs = f * 1000L / FPS
            // pace surface posting to real-time FPS so encoder timestamps are correct
            val dueNs = exportStartNs + tMs * 1_000_000L
            val waitNs = dueNs - System.nanoTime()
            if (waitNs > 0) Thread.sleep(waitNs / 1_000_000, (waitNs % 1_000_000).toInt())
            player.seekAbsolute(tMs)
            val step = player.currentStep()
            if (step != null && step.index != lastStep) {
                lastStep = step.index
                step.focus?.let { camera.setFocus(it, W.toFloat(), H.toFloat(), turn.boardWidth) }
            }
            // simulate playback state so painter draws partial step + pen
            player.forcePlayingForExport()
            player.currentPenState()?.let { camera.followPen(it.point, W.toFloat(), H.toFloat()) }
            camera.tick(1000L / FPS)

            val img = renderFrame(painter, turn, player, camera)
            val canvas: AndroidCanvas = inputSurface.lockCanvas(null)
            canvas.drawBitmap(img, 0f, 0f, null)
            inputSurface.unlockCanvasAndPost(canvas)

            feedAudio()
            drain(videoCodec, true, false)
            drain(audioCodec, false, false)
            if (f % 48 == 0) Log.i(TAG, "frame $f/$frameCount")
        }
        videoCodec.signalEndOfInputStream()
        while (!audioDone) { feedAudio(); drain(audioCodec, false, false) }
        drain(videoCodec, true, true)
        drain(audioCodec, false, true)

        videoCodec.stop(); videoCodec.release()
        audioCodec.stop(); audioCodec.release()
        if (muxerStarted) muxer.stop()
        muxer.release()
        inputSurface.release()
        tmpFile.renameTo(outFile)
        Log.i(TAG, "done: ${outFile.absolutePath} ${outFile.length()} bytes")
        return outFile
    }

    private fun renderFrame(
        painter: BoardPainter,
        turn: BoardTurn,
        player: TurnPlayer,
        camera: BoardCamera,
    ): Bitmap {
        val img = androidx.compose.ui.graphics.ImageBitmap(W, H)
        val canvas = androidx.compose.ui.graphics.Canvas(img)
        val scope = androidx.compose.ui.graphics.drawscope.CanvasDrawScope()
        scope.draw(
            androidx.compose.ui.unit.Density(1f),
            androidx.compose.ui.unit.LayoutDirection.Ltr,
            canvas,
            androidx.compose.ui.geometry.Size(W.toFloat(), H.toFloat()),
        ) {
            painter.drawBoard(this, turn, player, camera, emptyList(), null, W.toFloat(), H.toFloat(), drawGrid = true)
        }
        return img.asAndroidBitmap()
    }

    /** Decode an asset audio file (wav/mp3/m4a) to mono PCM16 at target rate (nearest resample). */
    private fun decodeAssetToPcm(context: Context, asset: String, targetRate: Int): ShortArray? {
        return try {
            val tmp = File(context.cacheDir, "decode_${asset.replace('/', '_')}")
            context.assets.open(asset).use { input -> tmp.outputStream().use { input.copyTo(it) } }
            val extractor = MediaExtractor()
            extractor.setDataSource(tmp.absolutePath)
            var track = -1
            var format: MediaFormat? = null
            for (i in 0 until extractor.trackCount) {
                val f = extractor.getTrackFormat(i)
                if (f.getString(MediaFormat.KEY_MIME)?.startsWith("audio/") == true) {
                    track = i; format = f; break
                }
            }
            if (track < 0 || format == null) return null
            extractor.selectTrack(track)
            val srcRate = format.getInteger(MediaFormat.KEY_SAMPLE_RATE)
            val channels = format.getInteger(MediaFormat.KEY_CHANNEL_COUNT)
            val codec = MediaCodec.createDecoderByType(format.getString(MediaFormat.KEY_MIME)!!)
            codec.configure(format, null, null, 0)
            codec.start()
            val out = mutableListOf<Short>()
            val info = MediaCodec.BufferInfo()
            var inputDone = false
            var outputDone = false
            while (!outputDone) {
                if (!inputDone) {
                    val idx = codec.dequeueInputBuffer(10_000)
                    if (idx >= 0) {
                        val buf = codec.getInputBuffer(idx)!!
                        val n = extractor.readSampleData(buf, 0)
                        if (n < 0) {
                            codec.queueInputBuffer(idx, 0, 0, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                            inputDone = true
                        } else {
                            codec.queueInputBuffer(idx, 0, n, extractor.sampleTime, 0)
                            extractor.advance()
                        }
                    }
                }
                val idx = codec.dequeueOutputBuffer(info, 10_000)
                if (idx >= 0) {
                    val buf = codec.getOutputBuffer(idx)
                    if (buf != null && info.size > 0) {
                        buf.position(info.offset); buf.limit(info.offset + info.size)
                        val shorts = ShortArray(info.size / 2)
                        buf.order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().get(shorts)
                        if (channels == 1) {
                            out.addAll(shorts.toList())
                        } else {
                            var i = 0
                            while (i + 1 < shorts.size) {
                                out.add(((shorts[i] + shorts[i + 1]) / 2).toShort()); i += 2
                            }
                        }
                    }
                    codec.releaseOutputBuffer(idx, false)
                    if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) outputDone = true
                }
            }
            codec.stop(); codec.release(); extractor.release()
            val mono = out.toShortArray()
            if (srcRate == targetRate) mono else resample(mono, srcRate, targetRate)
        } catch (e: Exception) {
            Log.w(TAG, "decode failed $asset: ${e.message}")
            null
        }
    }

    private fun resample(input: ShortArray, from: Int, to: Int): ShortArray {
        val outLen = (input.size.toLong() * to / from).toInt()
        val out = ShortArray(outLen)
        for (i in 0 until outLen) {
            val pos = i.toDouble() * from / to
            val i0 = pos.toInt().coerceIn(0, input.lastIndex)
            val i1 = (i0 + 1).coerceAtMost(input.lastIndex)
            val frac = pos - i0
            out[i] = (input[i0] * (1 - frac) + input[i1] * frac).toInt().toShort()
        }
        return out
    }
}

private fun MutableList<Short>.toShortArray(): ShortArray {
    val arr = ShortArray(size)
    forEachIndexed { i, v -> arr[i] = v }
    return arr
}
