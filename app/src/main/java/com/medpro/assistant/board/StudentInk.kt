package com.medpro.assistant.board

import androidx.compose.ui.geometry.Offset
import kotlin.math.hypot

/**
 * Student ink — their WhiteboardInkController / InkPointerRouter / InkGrouping /
 * WhiteboardInkErasure roles: pen & marker tools, eraser (stroke removal),
 * grouping of nearby strokes, undo, draft ink kept until sent as a question.
 */
enum class InkTool { PEN, MARKER, ERASER }

class StudentInkController {
    var tool: InkTool = InkTool.PEN
    var penColor: Long = 0xFF212121
    var markerColor: Long = 0xFF1565C0
    var thickness: Float = 7f

    val groups = mutableListOf<InkGroup>()
    var liveStroke: InkStroke? = null
        private set
    private var nextIndex = 1
    private var strokeStartMs = 0L
    private var lastPoint: BoardPoint? = null
    private var lastTimeMs = 0L

    val hasInk: Boolean get() = groups.isNotEmpty() || liveStroke != null
    val hasUnsentInk: Boolean get() = hasInk

    fun onDown(point: BoardPoint, nowMs: Long) {
        when (tool) {
            InkTool.ERASER -> eraseAt(point)
            else -> {
                strokeStartMs = nowMs
                lastPoint = point
                lastTimeMs = nowMs
                val p = point.copy(timestampMs = 0)
                liveStroke = InkStroke(
                    points = listOf(p),
                    colorArgb = if (tool == InkTool.MARKER) markerColor else penColor,
                    thickness = if (tool == InkTool.MARKER) thickness * 2.2f else thickness,
                    index = nextIndex
                )
            }
        }
    }

    fun onMove(point: BoardPoint, nowMs: Long) {
        when (tool) {
            InkTool.ERASER -> eraseAt(point)
            else -> {
                val live = liveStroke ?: return
                val last = lastPoint ?: point
                val dt = (nowMs - lastTimeMs).coerceAtLeast(1)
                val dist = hypot(point.x - last.x, point.y - last.y)
                val velocity = dist / dt * 16f
                // taper: pressure simulated from velocity (their minWidth/maxWidth taper)
                val pressure = (1.1f - velocity / 900f).coerceIn(0.35f, 1f)
                val p = point.copy(
                    pressure = pressure,
                    velocity = velocity,
                    timestampMs = nowMs - strokeStartMs
                )
                liveStroke = live.copy(points = live.points + p)
                lastPoint = point
                lastTimeMs = nowMs
            }
        }
    }

    fun onUp() {
        val live = liveStroke ?: return
        liveStroke = null
        if (live.points.size < 2) return
        nextIndex++
        // grouping: attach to last group if close in space/time, else new group
        val lastGroup = groups.lastOrNull()
        val attach = lastGroup != null && lastGroup.strokes.isNotEmpty() &&
            distanceToStroke(live.points.first(), lastGroup.strokes.last()) < 220f
        if (attach && lastGroup != null) {
            groups[groups.lastIndex] = lastGroup.copy(strokes = lastGroup.strokes + live)
        } else {
            groups.add(InkGroup("g${live.index}", listOf(live)))
        }
    }

    fun discardStroke() {
        liveStroke = null
    }

    fun undo() {
        if (groups.isEmpty()) return
        val last = groups.last()
        if (last.strokes.size <= 1) {
            groups.removeAt(groups.lastIndex)
        } else {
            groups[groups.lastIndex] = last.copy(strokes = last.strokes.dropLast(1))
        }
    }

    fun clear() {
        groups.clear()
        liveStroke = null
    }

    fun loadGroups(loaded: List<InkGroup>) {
        groups.clear()
        groups.addAll(loaded)
        nextIndex = (loaded.flatMap { it.strokes }.maxOfOrNull { it.index } ?: 0) + 1
    }

    private fun eraseAt(point: BoardPoint) {
        val radius = thickness * 4f
        val toRemove = mutableListOf<Pair<Int, Int>>()
        for (gi in groups.indices) {
            for (si in groups[gi].strokes.indices) {
                if (distanceToStroke(point, groups[gi].strokes[si]) < radius) {
                    toRemove.add(gi to si)
                }
            }
        }
        if (toRemove.isEmpty()) return
        val byGroup = toRemove.groupBy({ it.first }, { it.second })
        for ((gi, sis) in byGroup.entries.sortedByDescending { it.key }) {
            val g = groups[gi]
            val kept = g.strokes.filterIndexed { idx, _ -> idx !in sis }
            if (kept.isEmpty()) groups.removeAt(gi)
            else groups[gi] = g.copy(strokes = kept)
        }
    }

    private fun distanceToStroke(p: BoardPoint, s: InkStroke): Float {
        var best = Float.MAX_VALUE
        for (pt in s.points) {
            val d = hypot(p.x - pt.x, p.y - pt.y)
            if (d < best) best = d
        }
        return best
    }
}
