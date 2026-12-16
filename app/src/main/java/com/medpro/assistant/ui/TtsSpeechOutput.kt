package com.medpro.assistant.ui

import android.content.Context
import android.os.Bundle
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import com.medpro.assistant.board.BoardSpeechOutput
import com.medpro.assistant.board.BoardTurn
import com.medpro.assistant.board.MediaPlayerSpeechOutput
import com.medpro.assistant.board.ResolvedAudio
import java.util.Locale

/**
 * Composite speech: recorded audio (Nabra proof assets / gateway files) via
 * MediaPlayer when a step carries an audioRef; device TTS otherwise — the
 * multi-source speech design from the spec (on-device model, device voice,
 * server voice), with recorded audio preferred.
 */
class CompositeSpeechOutput(context: Context) : BoardSpeechOutput {
    private val media = MediaPlayerSpeechOutput(context) { ref ->
        when {
            ref.isNullOrBlank() -> null
            ref.startsWith("voice/") -> ResolvedAudio.Asset(ref)
            else -> ResolvedAudio.FilePath(ref)
        }
    }
    private val tts = TtsSpeechOutput(context)
    private val mediaSteps = mutableSetOf<Int>()
    private var currentIsMedia = false

    fun bindTexts(turn: BoardTurn) = tts.bindTexts(turn)

    override fun prepare(stepIndex: Int, audioRef: String?) {
        if (!audioRef.isNullOrBlank()) {
            mediaSteps.add(stepIndex)
            media.prepare(stepIndex, audioRef)
        }
    }

    override fun play(stepIndex: Int) {
        currentIsMedia = stepIndex in mediaSteps && media.hasPrepared(stepIndex)
        if (currentIsMedia) media.play(stepIndex) else tts.play(stepIndex)
    }

    override fun pause() { media.pause(); tts.pause() }
    override fun resume() { if (currentIsMedia) media.resume() else tts.resume() }
    override fun stop() { media.stop(); tts.stop() }
    override fun setSpeed(rate: Float) { media.setSpeed(rate); tts.setSpeed(rate) }
    override fun setMuted(muted: Boolean) { media.setMuted(muted); tts.setMuted(muted) }
    override fun positionMs(): Long = if (currentIsMedia) media.positionMs() else tts.positionMs()
    override fun isPlaying(): Boolean = if (currentIsMedia) media.isPlaying() else tts.isPlaying()
}

/**
 * Device-voice speech source (their on-device TTS fallback): speaks step text
 * with the system Arabic voice when no recorded/Nabra audio is attached.
 * Position is tracked from utterance start so ink stays synced to speech.
 */
class TtsSpeechOutput(context: Context) : BoardSpeechOutput {
    private var tts: TextToSpeech? = null
    private var ready = false
    private var arabicAvailable = false
    private var texts: Map<Int, String> = emptyMap()
    private var playingIndex = -1
    private var startedAtMs = 0L
    private var pausedAtMs = 0L
    private var speed = 1f
    private var muted = false
    @Volatile private var speaking = false

    init {
        tts = TextToSpeech(context.applicationContext) { status ->
            if (status == TextToSpeech.SUCCESS) {
                val res = tts?.setLanguage(Locale("ar"))
                arabicAvailable = res != TextToSpeech.LANG_MISSING_DATA && res != TextToSpeech.LANG_NOT_SUPPORTED
                ready = arabicAvailable
                tts?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                    override fun onStart(id: String?) { speaking = true }
                    override fun onDone(id: String?) { speaking = false }
                    @Deprecated("deprecated") override fun onError(id: String?) { speaking = false }
                })
            }
        }
    }

    fun bindTexts(turn: BoardTurn) {
        texts = turn.timeline.steps.associate { it.index to it.speechText }
    }

    override fun prepare(stepIndex: Int, audioRef: String?) { /* TTS needs no prefetch */ }

    override fun play(stepIndex: Int) {
        if (!ready || muted) return
        val text = texts[stepIndex] ?: return
        playingIndex = stepIndex
        startedAtMs = System.currentTimeMillis()
        pausedAtMs = 0L
        tts?.setSpeechRate(speed)
        tts?.speak(text, TextToSpeech.QUEUE_FLUSH, Bundle(), "step-$stepIndex")
    }

    override fun pause() {
        if (speaking) {
            pausedAtMs = System.currentTimeMillis()
            tts?.stop()
            speaking = false
        }
    }

    override fun resume() {
        if (playingIndex >= 0) play(playingIndex)
    }

    override fun stop() {
        tts?.stop()
        speaking = false
        playingIndex = -1
    }

    override fun setSpeed(rate: Float) {
        speed = rate
        tts?.setSpeechRate(rate)
    }

    override fun setMuted(muted: Boolean) {
        this.muted = muted
        if (muted) tts?.stop()
    }

    override fun positionMs(): Long {
        if (playingIndex < 0 || startedAtMs == 0L) return 0L
        val end = if (pausedAtMs > 0) pausedAtMs else System.currentTimeMillis()
        return ((end - startedAtMs) * speed).toLong()
    }

    override fun isPlaying(): Boolean = speaking
}
