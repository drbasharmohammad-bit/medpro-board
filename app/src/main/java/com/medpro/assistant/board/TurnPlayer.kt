package com.medpro.assistant.board

/**
 * Turn player — their BoardTimeline execution (spec section 3):
 * steps play sequentially; each step's speech and ink run together, ink
 * progress proportional to elapsed speech time (arc-length distribution);
 * speech is prefetched ahead so playback never gaps.
 */
enum class PlayerState { IDLE, PREPARING, PLAYING, PAUSED, FINISHED, ERROR }

class TurnPlayer(
    private val speech: BoardSpeechOutput,
    private val onStepStart: (BoardTimelineStep) -> Unit = {},
    private val onFinished: () -> Unit = {}
) {
    var state: PlayerState = PlayerState.IDLE
        private set
    var turn: BoardTurn? = null
        private set
    var currentStepIndex: Int = 0
        private set
    var speedRate: Float = 1f
        private set
    var muted: Boolean = false
        private set

    private var stepElapsedMs: Float = 0f
    private var buffer: BoardSpeechBuffer? = null

    val isPlaying: Boolean get() = state == PlayerState.PLAYING
    val isSpeaking: Boolean get() = isPlaying && !muted

    fun load(turn: BoardTurn) {
        this.turn = turn
        currentStepIndex = 0
        stepElapsedMs = 0f
        state = PlayerState.IDLE
        buffer = BoardSpeechBuffer(speech)
        buffer?.prefetch(turn.timeline.steps, 0)
    }

    fun play() {
        val t = turn ?: return
        if (state == PlayerState.FINISHED) {
            currentStepIndex = 0
            stepElapsedMs = 0f
        }
        state = PlayerState.PLAYING
        startStep(currentStepIndex)
    }

    fun pause() {
        if (state != PlayerState.PLAYING) return
        state = PlayerState.PAUSED
        speech.pause()
    }

    fun resume() {
        if (state != PlayerState.PAUSED) return
        state = PlayerState.PLAYING
        speech.resume()
    }

    fun restart() {
        currentStepIndex = 0
        stepElapsedMs = 0f
        state = PlayerState.PLAYING
        startStep(0)
    }

    fun replayStep(index: Int) {
        val t = turn ?: return
        if (index !in t.timeline.steps.indices) return
        currentStepIndex = index
        stepElapsedMs = 0f
        state = PlayerState.PLAYING
        startStep(index)
    }

    fun seekToStep(index: Int, autoplay: Boolean = true) {
        val t = turn ?: return
        if (index !in t.timeline.steps.indices) return
        currentStepIndex = index
        stepElapsedMs = 0f
        if (autoplay) {
            state = PlayerState.PLAYING
            startStep(index)
        } else {
            state = PlayerState.PAUSED
        }
    }

    fun setSpeed(rate: Float) {
        speedRate = rate
        speech.setSpeed(rate)
    }

    fun setMuted(muted: Boolean) {
        this.muted = muted
        speech.setMuted(muted)
    }

    fun stop() {
        state = PlayerState.IDLE
        speech.stop()
    }

    /** Export mode: mark playing so the painter draws partial ink + pen, without audio. */
    fun forcePlayingForExport() {
        state = PlayerState.PLAYING
    }

    private fun startStep(index: Int) {
        val t = turn ?: return
        val step = t.timeline.steps[index]
        buffer?.prefetch(t.timeline.steps, index)
        preparePen(step)
        speech.play(index)
        onStepStart(step)
    }

    /**
     * Preparing-pen state (their whiteboardPreparingPenLabel): precompute
     * segment lengths for this step's paths so the first writing frame
     * never stalls on geometry setup.
     */
    private fun preparePen(step: BoardTimelineStep) {
        for (mark in step.marks) {
            for (path in mark.paths) {
                @Suppress("UNUSED_EXPRESSION")
                path.segments
            }
        }
    }

    fun currentStep(): BoardTimelineStep? = turn?.timeline?.steps?.getOrNull(currentStepIndex)

    /** Effective step duration: speech duration when present, else ink-paced estimate. */
    fun stepDurationMs(step: BoardTimelineStep): Long {
        if (step.speechDurationMs > 0) return step.speechDurationMs
        // ink-paced fallback: ~1400 board units per second + pauses
        val inkMs = (step.totalInkLength / 1.4f).toLong()
        val speechEst = (step.speechText.length * 75L)
        return maxOf(inkMs, speechEst, 1200L)
    }

    fun stepInkFraction(): Float {
        val step = currentStep() ?: return 0f
        val dur = stepDurationMs(step).toFloat()
        if (dur <= 0f) return 1f
        return (stepElapsedMs / dur).coerceIn(0f, 1f)
    }

    /** Step-relative ink clock (ms) — drives time-based ink reveal. */
    fun inkTimeMs(): Long = stepElapsedMs.toLong()

    data class PenState(val point: BoardPoint, val lifting: Boolean)

    private var timedPathsCache: Pair<Int, List<BoardPath>>? = null

    private fun timedPaths(step: BoardTimelineStep): List<BoardPath> {
        timedPathsCache?.let { if (it.first == step.index) return it.second }
        val paths = step.marks.sortedBy { it.order }.flatMap { it.paths }
            .filter { it.isTimed }
        timedPathsCache = step.index to paths
        return paths
    }

    fun stepIsTimed(step: BoardTimelineStep): Boolean = timedPaths(step).isNotEmpty()

    /**
     * Current pen state for timed ink: writing inside a stroke, or travelling
     * (lifted, slight arc) between strokes. Null before the step's first ink
     * or after its last stroke ends.
     */
    fun currentPenState(): PenState? {
        if (state != PlayerState.PLAYING && state != PlayerState.PAUSED) return null
        val step = currentStep() ?: return null
        val paths = timedPaths(step)
        if (paths.isEmpty()) return currentPenPointLegacy()?.let { PenState(it, false) }
        val now = inkTimeMs()
        var prev: BoardPath? = null
        for (path in paths) {
            when {
                now < path.startMs -> {
                    val from = prev?.points?.lastOrNull() ?: return null
                    val to = path.points.first()
                    val span = (path.startMs - from.t).coerceAtLeast(1)
                    val r = ((now - from.t).toFloat() / span).coerceIn(0f, 1f)
                    val e = r * r * (3 - 2 * r)
                    val bulge = kotlin.math.sin(r * Math.PI).toFloat() * 16f
                    return PenState(
                        BoardPoint(
                            from.x + (to.x - from.x) * e,
                            from.y + (to.y - from.y) * e - bulge
                        ), lifting = true
                    )
                }
                now <= path.endMs -> return path.pointAtTime(now)?.let { PenState(it, false) }
                else -> prev = path
            }
        }
        return null
    }

    /** Current pen position (board units) or null when no ink is mid-flight. */
    fun currentPenPoint(): BoardPoint? = currentPenState()?.point

    private fun currentPenPointLegacy(): BoardPoint? {
        val step = currentStep() ?: return null
        val fraction = stepInkFraction()
        if (fraction >= 1f) return null
        var budget = step.totalInkLength * fraction
        for (mark in step.marks.sortedBy { it.order }) {
            for (path in mark.paths) {
                val len = path.length
                if (budget < len) {
                    return path.partialAt(if (len > 0f) budget / len else 0f).first
                }
                budget -= len
            }
        }
        return null
    }

    /** Advance playback. Call from the frame ticker. */
    fun tick(dtMs: Long) {
        if (state != PlayerState.PLAYING) return
        val t = turn ?: return
        val step = currentStep() ?: return
        // Speech clock is the sync source of truth when audio is playing.
        val speechPos = speech.positionMs()
        if (speechPos >= 0 && speech.isPlaying()) {
            stepElapsedMs = speechPos.toFloat()
        } else {
            stepElapsedMs += dtMs * speedRate
        }
        val dur = stepDurationMs(step)
        if (stepElapsedMs >= dur) {
            if (currentStepIndex < t.timeline.steps.lastIndex) {
                currentStepIndex++
                stepElapsedMs = 0f
                startStep(currentStepIndex)
            } else {
                state = PlayerState.FINISHED
                onFinished()
            }
        }
    }

    /** Absolute timeline position (ms) across all steps — used by the video exporter. */
    fun totalDurationMs(): Long {
        val t = turn ?: return 0L
        return t.timeline.steps.sumOf { stepDurationMs(it) + it.delayMs }
    }

    fun seekAbsolute(ms: Long) {
        val t = turn ?: return
        var acc = 0L
        for ((i, step) in t.timeline.steps.withIndex()) {
            val dur = stepDurationMs(step)
            if (ms < acc + dur) {
                currentStepIndex = i
                stepElapsedMs = (ms - acc).toFloat()
                return
            }
            acc += dur + step.delayMs
        }
        currentStepIndex = t.timeline.steps.lastIndex
        stepElapsedMs = stepDurationMs(t.timeline.steps.last()).toFloat()
    }
}
