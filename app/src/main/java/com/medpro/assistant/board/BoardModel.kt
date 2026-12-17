package com.medpro.assistant.board

import org.json.JSONArray
import org.json.JSONObject

/**
 * Board engine model — structure follows the Knowunity whiteboard design
 * extracted in BOARD_SPEC.md (BoardScene / BoardItem / BoardMark / BoardPath /
 * BoardInk / BoardTimeline / BoardTimelineStep / BoardSpeech), reimplemented
 * in Kotlin/Compose. JSON keys are camelCase per spec (boardUuid, speechText...).
 */

data class BoardPoint(
    val x: Float,
    val y: Float,
    val pressure: Float = 0.5f,
    val velocity: Float = 0f,
    val timestampMs: Long = 0L,
    /** Ink width at this point (board units); 0 = legacy uniform width. */
    val w: Float = 0f,
    /** Step-relative time (ms) when the pen reaches this point; -1 = legacy. */
    val t: Long = -1L
)

data class BoardPath(val points: List<BoardPoint>) {
    /** Cumulative arc length at each point (their _segments/_length model):
     *  the stroke is drawn by segments, the pen head advances along the
     *  measured length, and the ink tail settles behind it. */
    val segments: FloatArray by lazy {
        val out = FloatArray(points.size)
        var sum = 0f
        for (i in 1 until points.size) {
            val dx = points[i].x - points[i - 1].x
            val dy = points[i].y - points[i - 1].y
            sum += kotlin.math.sqrt(dx * dx + dy * dy)
            out[i] = sum
        }
        out
    }

    val length: Float get() = if (points.isEmpty()) 0f else segments[points.size - 1]

    /** Point at arc length [s] (clamped), interpolated between segments. */
    fun pointAtLength(s: Float): BoardPoint {
        if (points.isEmpty()) return BoardPoint(0f, 0f)
        if (s <= 0f) return points.first()
        if (s >= length) return points.last()
        var lo = 1
        var hi = points.size - 1
        while (lo < hi) {
            val mid = (lo + hi) / 2
            if (segments[mid] < s) lo = mid + 1 else hi = mid
        }
        val a = points[lo - 1]
        val b = points[lo]
        val seg = (segments[lo] - segments[lo - 1]).coerceAtLeast(0.001f)
        val r = (s - segments[lo - 1]) / seg
        return BoardPoint(
            a.x + (b.x - a.x) * r, a.y + (b.y - a.y) * r,
            w = a.w + (b.w - a.w) * r, t = a.t + ((b.t - a.t) * r).toLong()
        )
    }

    /** Pen head state at [tMs]: head point + arc length travelled + speed. */
    data class HeadState(val point: BoardPoint, val arc: Float, val speed: Float)

    fun headAtTime(tMs: Long): HeadState? {
        val vis = visibleByTime(tMs)
        if (vis.isEmpty()) return null
        val head = vis.last()
        val arc = if (vis.size >= 2) segments[vis.size - 2] +
            kotlin.math.hypot(head.x - vis[vis.size - 2].x, head.y - vis[vis.size - 2].y)
        else 0f
        val speed = if (vis.size >= 2) {
            val dt = (head.t - vis[vis.size - 2].t).coerceAtLeast(1)
            kotlin.math.hypot(head.x - vis[vis.size - 2].x, head.y - vis[vis.size - 2].y) / dt * 1000f
        } else 0f
        return HeadState(head, arc, speed)
    }

    val isTimed: Boolean get() = points.isNotEmpty() && points[0].t >= 0
    val startMs: Long get() = if (points.isEmpty()) 0 else points.first().t
    val endMs: Long get() = if (points.isEmpty()) 0 else points.last().t

    /** Visible points at [tMs] (step-relative), head interpolated. Empty before start. */
    fun visibleByTime(tMs: Long): List<BoardPoint> {
        if (points.isEmpty() || tMs < points[0].t) return emptyList()
        if (tMs >= points.last().t) return points
        val out = ArrayList<BoardPoint>(points.size)
        for (i in points.indices) {
            val p = points[i]
            if (p.t <= tMs) {
                out.add(p)
            } else {
                val prev = points[i - 1]
                val span = (p.t - prev.t).coerceAtLeast(1)
                val r = (tMs - prev.t).toFloat() / span
                out.add(
                    BoardPoint(
                        prev.x + (p.x - prev.x) * r,
                        prev.y + (p.y - prev.y) * r,
                        w = prev.w + (p.w - prev.w) * r,
                        t = tMs
                    )
                )
                break
            }
        }
        return out
    }

    fun pointAtTime(tMs: Long): BoardPoint? = visibleByTime(tMs).lastOrNull()

    /** Point at [fraction] of arc length, plus the partial polyline up to it. */
    fun partialAt(fraction: Float): Pair<BoardPoint, List<BoardPoint>> {
        if (points.isEmpty()) return BoardPoint(0f, 0f) to emptyList()
        if (fraction >= 1f) return points.last() to points
        val target = length * fraction
        var acc = 0f
        val out = mutableListOf(points[0])
        for (i in 1 until points.size) {
            val a = points[i - 1]
            val b = points[i]
            val seg = kotlin.math.hypot(b.x - a.x, b.y - a.y)
            if (acc + seg >= target) {
                val r = if (seg > 0f) (target - acc) / seg else 0f
                val p = BoardPoint(a.x + (b.x - a.x) * r, a.y + (b.y - a.y) * r)
                out.add(p)
                return p to out
            }
            out.add(b)
            acc += seg
        }
        return points.last() to out
    }
}

enum class BoardMarkKind {
    TEXT, PATH, ARROW, RULE, FRAME, RING, HIGHLIGHT, NOTE;

    companion object {
        fun fromWire(s: String): BoardMarkKind = when (s.lowercase()) {
            "text" -> TEXT
            "arrow" -> ARROW
            "rule" -> RULE
            "frame" -> FRAME
            "ring", "circle" -> RING
            "highlight" -> HIGHLIGHT
            "note" -> NOTE
            else -> PATH
        }
    }
}

data class BoardMark(
    val kind: BoardMarkKind,
    val paths: List<BoardPath>,
    val colorArgb: Long,
    val thickness: Float,
    val text: String? = null,
    val order: Int = 0
) {
    val totalLength: Float get() = paths.sumOf { it.length.toDouble() }.toFloat()
}

data class BoardItem(
    val id: String,
    val marks: List<BoardMark>
)

data class WordTiming(val word: String, val startMs: Long, val endMs: Long)

data class BoardFocus(val cx: Float, val cy: Float, val zoom: Float)

data class BoardTimelineStep(
    val index: Int,
    val marks: List<BoardMark>,
    val speechText: String,
    val speechAudio: String? = null,
    val speechDurationMs: Long = 0L,
    val wordTimings: List<WordTiming> = emptyList(),
    val focus: BoardFocus? = null,
    val delayMs: Long = 0L
) {
    val totalInkLength: Float get() = marks.sumOf { it.totalLength.toDouble() }.toFloat()
}

data class BoardTimeline(val steps: List<BoardTimelineStep>)

data class BoardTurn(
    val boardUuid: String,
    val question: String,
    val boardWidth: Float,
    val boardHeight: Float,
    val timeline: BoardTimeline
)

/** Student ink (their WhiteboardInkStroke / WhiteboardInkGroup). */
data class InkStroke(
    val points: List<BoardPoint>,
    val colorArgb: Long,
    val thickness: Float,
    val index: Int
)

data class InkGroup(val groupId: String, val strokes: List<InkStroke>)

/** Stored board (their WhiteboardStoredBoard) — local persistence unit. */
data class StoredBoard(
    val boardUuid: String,
    val version: Int,
    val title: String,
    val createdAtMs: Long,
    val turns: List<BoardTurn>,
    val studentInk: List<InkGroup>,
    val thumbnailPath: String? = null
)

object BoardJson {

    fun parseTurn(json: String): BoardTurn {
        val root = JSONObject(json)
        val board = root.optJSONObject("board") ?: JSONObject()
        val stepsArr = root.optJSONArray("steps") ?: JSONArray()
        val steps = mutableListOf<BoardTimelineStep>()
        for (i in 0 until stepsArr.length()) {
            val s = stepsArr.getJSONObject(i)
            val marks = mutableListOf<BoardMark>()
            val marksArr = s.optJSONArray("marks") ?: JSONArray()
            for (j in 0 until marksArr.length()) {
                marks.add(parseMark(marksArr.getJSONObject(j), j))
            }
            val words = mutableListOf<WordTiming>()
            val wordsArr = s.optJSONArray("wordTimings") ?: JSONArray()
            for (k in 0 until wordsArr.length()) {
                val w = wordsArr.getJSONObject(k)
                words.add(
                    WordTiming(
                        w.optString("word"),
                        w.optLong("startMs"),
                        w.optLong("endMs")
                    )
                )
            }
            val focusObj = s.optJSONObject("focus")
            steps.add(
                BoardTimelineStep(
                    index = s.optInt("index", i),
                    marks = marks,
                    speechText = s.optString("speechText"),
                    speechAudio = s.optString("speechAudio").ifBlank { null },
                    speechDurationMs = s.optLong("speechDurationMs"),
                    wordTimings = words,
                    focus = focusObj?.let {
                        BoardFocus(
                            it.optDouble("cx").toFloat(),
                            it.optDouble("cy").toFloat(),
                            it.optDouble("zoom", 1.0).toFloat()
                        )
                    },
                    delayMs = s.optLong("delayMs")
                )
            )
        }
        return BoardTurn(
            boardUuid = root.optString("boardUuid", "proof"),
            question = root.optString("question"),
            boardWidth = board.optDouble("width", 1600.0).toFloat(),
            boardHeight = board.optDouble("height", 2400.0).toFloat(),
            timeline = BoardTimeline(steps)
        )
    }

    private fun parseMark(m: JSONObject, order: Int): BoardMark {
        val paths = mutableListOf<BoardPath>()
        val pathsArr = m.optJSONArray("paths") ?: JSONArray()
        for (i in 0 until pathsArr.length()) {
            val ptsArr = pathsArr.getJSONArray(i)
            val pts = mutableListOf<BoardPoint>()
            for (j in 0 until ptsArr.length()) {
                val el = ptsArr.get(j)
                when (el) {
                    is JSONArray -> pts.add(
                        if (el.length() >= 4) BoardPoint(
                            el.optDouble(0).toFloat(), el.optDouble(1).toFloat(),
                            w = el.optDouble(2).toFloat(), t = el.optLong(3)
                        ) else BoardPoint(
                            el.optDouble(0).toFloat(), el.optDouble(1).toFloat()
                        )
                    )
                    is JSONObject -> pts.add(
                        BoardPoint(
                            el.optDouble("x").toFloat(),
                            el.optDouble("y").toFloat(),
                            el.optDouble("pressure", 0.5).toFloat(),
                            el.optDouble("velocity").toFloat(),
                            el.optLong("timestamp"),
                            w = el.optDouble("w").toFloat(),
                            t = el.optLong("t", -1)
                        )
                    )
                }
            }
            if (pts.size >= 2) paths.add(BoardPath(pts))
        }
        return BoardMark(
            kind = BoardMarkKind.fromWire(m.optString("kind", "path")),
            paths = paths,
            colorArgb = parseColor(m.optString("color", "#1A237E")),
            thickness = m.optDouble("thickness", m.optDouble("width", 7.0)).toFloat(),
            text = m.optString("text").ifBlank { null },
            order = m.optInt("order", order)
        )
    }

    fun parseColor(hex: String): Long {
        val clean = hex.removePrefix("#")
        return try {
            val v = clean.toLong(16)
            if (clean.length == 6) 0xFF000000L or v else v
        } catch (e: Exception) {
            0xFF1A237EL
        }
    }

    fun turnToJson(turn: BoardTurn): String {
        val root = JSONObject()
        root.put("boardUuid", turn.boardUuid)
        root.put("question", turn.question)
        root.put("board", JSONObject().put("width", turn.boardWidth).put("height", turn.boardHeight))
        val steps = JSONArray()
        for (s in turn.timeline.steps) {
            val so = JSONObject()
            so.put("index", s.index)
            so.put("speechText", s.speechText)
            so.put("speechAudio", s.speechAudio ?: "")
            so.put("speechDurationMs", s.speechDurationMs)
            val marks = JSONArray()
            for (m in s.marks) {
                val mo = JSONObject()
                mo.put("kind", m.kind.name.lowercase())
                mo.put("color", String.format("#%06X", m.colorArgb and 0xFFFFFF))
                mo.put("thickness", m.thickness)
                m.text?.let { mo.put("text", it) }
                val paths = JSONArray()
                for (p in m.paths) {
                    val pts = JSONArray()
                    for (pt in p.points) {
                        if (pt.t >= 0) {
                            pts.put(
                                JSONArray().put(pt.x.toDouble()).put(pt.y.toDouble())
                                    .put(pt.w.toDouble()).put(pt.t)
                            )
                        } else {
                            pts.put(JSONArray().put(pt.x.toDouble()).put(pt.y.toDouble()))
                        }
                    }
                    paths.put(pts)
                }
                mo.put("paths", paths)
                marks.put(mo)
            }
            so.put("marks", marks)
            val words = JSONArray()
            for (w in s.wordTimings) {
                words.put(JSONObject().put("word", w.word).put("startMs", w.startMs).put("endMs", w.endMs))
            }
            so.put("wordTimings", words)
            s.focus?.let {
                so.put("focus", JSONObject().put("cx", it.cx).put("cy", it.cy).put("zoom", it.zoom))
            }
            steps.put(so)
        }
        root.put("steps", steps)
        return root.toString()
    }
}
