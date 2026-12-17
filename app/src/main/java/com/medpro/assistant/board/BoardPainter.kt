package com.medpro.assistant.board

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Canvas
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import kotlin.math.max
import kotlin.math.min

/**
 * Board rendering — their BoardPainter / LiveInkPainter / BoardGrid / BoardPalette
 * roles, in Compose. One painter serves the live board view, snapshot thumbnails,
 * export, and the proof-video exporter, so what the doctor sees is one rendering.
 */
object BoardPalette {
    val Paper = Color(0xFFF9F5EA)
    val GridLine = Color(0xFFE7DFC9)
    val Ink = Color(0xFF1A237E)
    val PenHead = Color(0xFF6D1F2C)
    val PenRing = Color(0xFFC2A14D)
    // marker colors (their marker_blue/green/pink/yellow family)
    val MarkerBlue = Color(0xFF1565C0)
    val MarkerGreen = Color(0xFF2E7D32)
    val MarkerPink = Color(0xFFC2185B)
    val MarkerYellow = Color(0xFFF9A825)
    val PenBlack = Color(0xFF212121)
    val PenRed = Color(0xFFC62828)
    val PenAmber = Color(0xFFB8860B)
}

/**
 * Camera over the board surface (their BoardCamera): offset + scale + follow.
 * Coordinates: board units -> screen px via scale, centered on (cx, cy).
 */
class BoardCamera(
    var cx: Float = 800f,
    var cy: Float = 600f,
    var scale: Float = 0.5f,
    var following: Boolean = true
) {
    private var targetCx = cx
    private var targetCy = cy
    private var targetScale = scale

    /** Cumulative ink bounds [minX, minY, maxX, maxY] the camera must keep visible. */
    private var contentBounds: FloatArray? = null

    fun setFocus(
        focus: BoardFocus, viewportW: Float, viewportH: Float, boardW: Float,
        content: FloatArray? = null
    ) {
        // zoom 1.0 = board width fits viewport width
        val base = viewportW / boardW
        contentBounds = content
        var scaleWanted = base * focus.zoom
        var cxWanted = focus.cx
        var cyWanted = focus.cy
        if (content != null) {
            // Never let a focus zoom clip ink: fit the whole cumulative
            // content (plus a margin) inside the viewport, and clamp the
            // centre so every bound stays on screen. Proof frame of
            // 16 Dec 2026 clipped «الأيسر» at the left edge without this.
            val margin = 60f
            val w = (content[2] - content[0]) + margin * 2f
            val h = (content[3] - content[1]) + margin * 2f
            if (w > 0f && h > 0f) {
                val fit = min(viewportW / w, viewportH / h)
                scaleWanted = min(scaleWanted, fit)
            }
            val halfW = viewportW / scaleWanted / 2f
            val halfH = viewportH / scaleWanted / 2f
            cxWanted = clampCentre(cxWanted, content[0], content[2], halfW, margin)
            cyWanted = clampCentre(cyWanted, content[1], content[3], halfH, margin)
        }
        targetScale = scaleWanted
        targetCx = cxWanted
        targetCy = cyWanted
        following = true
    }

    private fun clampCentre(c: Float, lo: Float, hi: Float, half: Float, margin: Float): Float {
        val minC = hi + margin - half
        val maxC = lo - margin + half
        return if (minC <= maxC) c.coerceIn(minC, maxC) else (lo + hi) / 2f
    }

    fun followPen(pen: BoardPoint, viewportW: Float, viewportH: Float) {
        if (!following) return
        // keep pen inside central 60% of viewport; move target only when it exits
        val halfW = viewportW / scale / 2f
        val halfH = viewportH / scale / 2f
        val marginX = halfW * 0.55f
        val marginY = halfH * 0.55f
        if (pen.x < targetCx - marginX) targetCx = pen.x + marginX
        if (pen.x > targetCx + marginX) targetCx = pen.x - marginX
        if (pen.y < targetCy - marginY) targetCy = pen.y + marginY
        if (pen.y > targetCy + marginY) targetCy = pen.y - marginY
        // Pen-follow must never push already-written ink off screen.
        contentBounds?.let { b ->
            targetCx = clampCentre(targetCx, b[0], b[2], halfW, 60f)
            targetCy = clampCentre(targetCy, b[1], b[3], halfH, 60f)
        }
    }

    fun panBy(dxScreen: Float, dyScreen: Float) {
        following = false
        cx -= dxScreen / scale
        cy -= dyScreen / scale
        targetCx = cx
        targetCy = cy
    }

    fun zoomBy(factor: Float, viewportW: Float, boardW: Float) {
        following = false
        val base = viewportW / boardW
        scale = (scale * factor).coerceIn(base * 0.35f, base * 3.5f)
        targetScale = scale
    }

    /** Smooth step toward target (spring-ish lerp, frame-rate independent-ish). */
    fun tick(dtMs: Long) {
        val k = min(1f, dtMs / 90f)
        cx += (targetCx - cx) * k
        cy += (targetCy - cy) * k
        scale += (targetScale - scale) * k
    }

    fun boardToScreen(p: BoardPoint, viewportW: Float, viewportH: Float): Offset =
        Offset((p.x - cx) * scale + viewportW / 2f, (p.y - cy) * scale + viewportH / 2f)

    fun screenToBoard(o: Offset, viewportW: Float, viewportH: Float): BoardPoint =
        BoardPoint((o.x - viewportW / 2f) / scale + cx, (o.y - viewportH / 2f) / scale + cy)
}

/** Ink drawing with taper (their taper between minWidth/maxWidth — pen pressure feel). */
object BoardInk {
    fun strokeWidthAt(base: Float, speedFactor: Float): Float {
        // faster pen -> thinner line, within [0.65, 1.15] of base
        val f = (1.15f - 0.5f * speedFactor.coerceIn(0f, 1f))
        return base * f
    }
}

class BoardPainter {

    fun drawBoard(
        scope: DrawScope,
        turn: BoardTurn?,
        player: TurnPlayer?,
        camera: BoardCamera,
        studentInk: List<InkGroup>,
        liveStudentStroke: InkStroke?,
        viewportW: Float,
        viewportH: Float,
        drawGrid: Boolean = true
    ) {
        scope.drawRect(BoardPalette.Paper, size = scope.size)
        if (drawGrid) drawGrid(scope, camera, viewportW, viewportH)
        if (turn != null && player != null) {
            drawTeacherInk(scope, turn, player, camera, viewportW, viewportH)
        }
        // student ink layer above teacher ink (their WhiteboardInkLayer separation)
        for (group in studentInk) {
            for (stroke in group.strokes) {
                drawInkStroke(scope, stroke, camera, viewportW, viewportH)
            }
        }
        liveStudentStroke?.let { drawInkStroke(scope, it, camera, viewportW, viewportH) }
        // pen head (smaller while lifted between strokes)
        player?.currentPenState()?.let { penState ->
            val o = camera.boardToScreen(penState.point, viewportW, viewportH)
            val ringR = if (penState.lifting) 9f else 13f
            scope.drawCircle(BoardPalette.PenRing, radius = ringR, center = o)
            scope.drawCircle(BoardPalette.PenHead, radius = ringR * 0.62f, center = o)
        }
    }

    private fun drawGrid(scope: DrawScope, camera: BoardCamera, vw: Float, vh: Float) {
        val step = 80f
        val topLeft = camera.screenToBoard(Offset(0f, 0f), vw, vh)
        val bottomRight = camera.screenToBoard(Offset(vw, vh), vw, vh)
        var x = (topLeft.x / step).toInt() * step
        while (x <= bottomRight.x) {
            val a = camera.boardToScreen(BoardPoint(x, topLeft.y), vw, vh)
            val b = camera.boardToScreen(BoardPoint(x, bottomRight.y), vw, vh)
            scope.drawLine(BoardPalette.GridLine, a, b, strokeWidth = 1f)
            x += step
        }
        var y = (topLeft.y / step).toInt() * step
        while (y <= bottomRight.y) {
            val a = camera.boardToScreen(BoardPoint(topLeft.x, y), vw, vh)
            val b = camera.boardToScreen(BoardPoint(bottomRight.x, y), vw, vh)
            scope.drawLine(BoardPalette.GridLine, a, b, strokeWidth = 1f)
            y += step
        }
    }

    private fun drawTeacherInk(
        scope: DrawScope,
        turn: BoardTurn,
        player: TurnPlayer,
        camera: BoardCamera,
        vw: Float,
        vh: Float
    ) {
        val steps = turn.timeline.steps
        for (si in steps.indices) {
            val step = steps[si]
            when {
                si < player.currentStepIndex -> drawStepFull(scope, step, camera, vw, vh)
                si == player.currentStepIndex -> {
                    if (player.stepIsTimed(step)) {
                        drawStepTimed(scope, step, player.inkTimeMs(), camera, vw, vh)
                    } else {
                        drawStep(scope, step, player.stepInkFraction(), camera, vw, vh)
                    }
                }
                else -> Unit
            }
        }
    }

    private fun drawStepFull(
        scope: DrawScope,
        step: BoardTimelineStep,
        camera: BoardCamera,
        vw: Float,
        vh: Float
    ) {
        for (mark in step.marks.sortedBy { it.order }) {
            for (path in mark.paths) {
                if (path.isTimed) drawTimedPath(scope, path.points, mark, camera, vw, vh)
                else drawPath(scope, path.points, mark, camera, vw, vh, full = true)
            }
        }
    }

    private fun drawStepTimed(
        scope: DrawScope,
        step: BoardTimelineStep,
        nowMs: Long,
        camera: BoardCamera,
        vw: Float,
        vh: Float
    ) {
        var pathIndex = 0
        for (mark in step.marks.sortedBy { it.order }) {
            for (path in mark.paths) {
                if (!path.isTimed) continue
                val vis = path.visibleByTime(nowMs)
                val active = vis.isNotEmpty() && nowMs < path.endMs
                if (vis.isNotEmpty()) {
                    drawTimedPath(scope, vis, mark, camera, vw, vh, nowMs, active, pathIndex)
                }
                pathIndex++
            }
        }
    }

    private fun smoothstep01(x: Float): Float {
        val c = x.coerceIn(0f, 1f)
        return c * c * (3f - 2f * c)
    }

    /**
     * Segment ink with head/tail (their _segments/_length + _strokeHeadTween/
     * _strokeTailTween model): the pen head advances along the measured
     * segments; fresh ink just behind the head is thinner (wet) and settles
     * to full width over ~140ms (the tail), while light ink dust specks
     * (their InkDustPainter) sparkle deterministically around the head.
     * Per-point width carries the server-baked pressure/taper dynamics.
     */
    private fun drawTimedPath(
        scope: DrawScope,
        points: List<BoardPoint>,
        mark: BoardMark,
        camera: BoardCamera,
        vw: Float,
        vh: Float,
        nowMs: Long = Long.MAX_VALUE,
        active: Boolean = false,
        pathIndex: Int = 0
    ) {
        if (points.isEmpty()) return
        val color = Color(mark.colorArgb)
        val scale = camera.scale
        if (points.size == 1) {
            val o = camera.boardToScreen(points[0], vw, vh)
            scope.drawCircle(color, radius = max(1f, points[0].w * scale / 2f), center = o)
            return
        }
        fun tailFactor(ageMs: Long): Float =
            if (!active) 1f else 0.55f + 0.45f * smoothstep01(ageMs / 140f)
        val quad = Path()
        for (i in 1 until points.size) {
            val a = points[i - 1]
            val b = points[i]
            val oa = camera.boardToScreen(a, vw, vh)
            val ob = camera.boardToScreen(b, vw, vh)
            val dx = ob.x - oa.x
            val dy = ob.y - oa.y
            val len = kotlin.math.hypot(dx, dy).coerceAtLeast(0.001f)
            val nx = -dy / len
            val ny = dx / len
            val wa = max(0.8f, a.w * scale * tailFactor(nowMs - a.t)) / 2f
            val wb = max(0.8f, b.w * scale * tailFactor(nowMs - b.t)) / 2f
            quad.reset()
            quad.moveTo(oa.x + nx * wa, oa.y + ny * wa)
            quad.lineTo(ob.x + nx * wb, ob.y + ny * wb)
            quad.lineTo(ob.x - nx * wb, ob.y - ny * wb)
            quad.lineTo(oa.x - nx * wa, oa.y - ny * wa)
            quad.close()
            scope.drawPath(quad, color)
            scope.drawCircle(color, radius = wb, center = ob)
        }
        val first = camera.boardToScreen(points[0], vw, vh)
        scope.drawCircle(color, radius = max(0.8f, points[0].w * scale) / 2f, center = first)
        if (active) drawInkDust(scope, points.last(), color, camera, vw, vh, nowMs, pathIndex)
    }

    /** Deterministic ink-dust specks around the pen head (90ms buckets). */
    private fun drawInkDust(
        scope: DrawScope,
        head: BoardPoint,
        color: Color,
        camera: BoardCamera,
        vw: Float,
        vh: Float,
        nowMs: Long,
        pathIndex: Int
    ) {
        val o = camera.boardToScreen(head, vw, vh)
        val bucket = (nowMs / 90L).toInt()
        val fade = 1f - ((nowMs % 90L) / 90f)
        for (k in 0 until 7) {
            val seed = (pathIndex * 131 + k * 17 + bucket * 7) % 997
            val ang = (seed % 360) * Math.PI / 180.0
            val rad = (4 + (seed % 11)) * camera.scale * 2.2f
            val x = o.x + (kotlin.math.cos(ang) * rad).toFloat()
            val y = o.y + (kotlin.math.sin(ang) * rad).toFloat()
            val r = max(0.6f, 1.6f * fade)
            scope.drawCircle(color.copy(alpha = 0.55f * fade), radius = r, center = Offset(x, y))
        }
    }

    private fun drawStep(
        scope: DrawScope,
        step: BoardTimelineStep,
        fraction: Float,
        camera: BoardCamera,
        vw: Float,
        vh: Float
    ) {
        if (fraction <= 0f) return
        val total = step.totalInkLength
        if (total <= 0f) return
        var budget = total * fraction
        for (mark in step.marks.sortedBy { it.order }) {
            for (path in mark.paths) {
                if (budget <= 0f) return
                val len = path.length
                if (budget >= len) {
                    drawPath(scope, path.points, mark, camera, vw, vh, full = true)
                    budget -= len
                } else {
                    val (_, partial) = path.partialAt(budget / len)
                    drawPath(scope, partial, mark, camera, vw, vh, full = false)
                    budget = 0f
                }
            }
        }
    }

    private fun drawPath(
        scope: DrawScope,
        points: List<BoardPoint>,
        mark: BoardMark,
        camera: BoardCamera,
        vw: Float,
        vh: Float,
        full: Boolean
    ) {
        if (points.size < 2) return
        val path = Path()
        val first = camera.boardToScreen(points[0], vw, vh)
        path.moveTo(first.x, first.y)
        for (i in 1 until points.size) {
            val o = camera.boardToScreen(points[i], vw, vh)
            path.lineTo(o.x, o.y)
        }
        val widthPx = max(1.5f, mark.thickness * camera.scale)
        scope.drawPath(
            path = path,
            color = Color(mark.colorArgb),
            style = Stroke(width = widthPx, cap = StrokeCap.Round, join = StrokeJoin.Round)
        )
    }

    private fun drawInkStroke(
        scope: DrawScope,
        stroke: InkStroke,
        camera: BoardCamera,
        vw: Float,
        vh: Float
    ) {
        if (stroke.points.size < 2) return
        val path = Path()
        val first = camera.boardToScreen(stroke.points[0], vw, vh)
        path.moveTo(first.x, first.y)
        for (i in 1 until stroke.points.size) {
            val o = camera.boardToScreen(stroke.points[i], vw, vh)
            path.lineTo(o.x, o.y)
        }
        scope.drawPath(
            path = path,
            color = Color(stroke.colorArgb),
            style = Stroke(
                width = max(1.5f, stroke.thickness * camera.scale),
                cap = StrokeCap.Round,
                join = StrokeJoin.Round
            )
        )
    }
}

/** Snapshot rendering (their InkSnapshotFrame): render board state to a bitmap. */
fun renderBoardSnapshot(
    turn: BoardTurn?,
    player: TurnPlayer?,
    studentInk: List<InkGroup>,
    widthPx: Int,
    heightPx: Int
): androidx.compose.ui.graphics.ImageBitmap {
    val bitmap = androidx.compose.ui.graphics.ImageBitmap(widthPx, heightPx)
    val canvas = Canvas(bitmap)
    val scope = androidx.compose.ui.graphics.drawscope.CanvasDrawScope()
    val camera = BoardCamera()
    if (turn != null) {
        camera.cx = turn.boardWidth / 2f
        camera.cy = turn.boardHeight / 2f
        camera.scale = min(widthPx / turn.boardWidth, heightPx / turn.boardHeight)
        camera.following = false
    }
    scope.draw(
        androidx.compose.ui.unit.Density(1f),
        androidx.compose.ui.unit.LayoutDirection.Ltr,
        canvas,
        androidx.compose.ui.geometry.Size(widthPx.toFloat(), heightPx.toFloat())
    ) {
        BoardPainter().drawBoard(
            this, turn, player, camera, studentInk, null,
            widthPx.toFloat(), heightPx.toFloat(), drawGrid = true
        )
    }
    return bitmap
}
