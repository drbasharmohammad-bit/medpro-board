package com.medpro.assistant.ui

import android.graphics.Bitmap
import android.graphics.pdf.PdfDocument
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asAndroidBitmap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.medpro.assistant.board.*
import com.medpro.assistant.data.BoardStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.io.FileOutputStream

enum class BoardMode { WATCH, DRAW, ERASE }

private val BoardMaroon = Color(0xFF6D1F2C)
private val BoardGold = Color(0xFFC9A227)
private val Cream = Color(0xFFE8DCC3)
private val DarkBar = Color(0xE61F1418)

@Composable
fun BoardScreen(
    turn: BoardTurn,
    player: TurnPlayer,
    boardStore: BoardStore,
    onBack: () -> Unit,
    onAsk: (question: String) -> Unit,
    onAskInk: (Bitmap) -> Unit,
    onAttach: (Uri) -> Unit,
    onFeedback: (Int, String) -> Unit,
    onOpenBoards: () -> Unit,
    busy: Boolean,
    statusText: String,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val camera = remember { BoardCamera() }
    val painter = remember { BoardPainter() }
    val ink = remember { StudentInkController() }
    var mode by remember { mutableStateOf(BoardMode.WATCH) }
    var showOptions by remember { mutableStateOf(false) }
    var showFeedback by remember { mutableStateOf(false) }
    var askText by remember { mutableStateOf("") }
    var saved by remember { mutableStateOf(false) }
    var sentInkCount by remember { mutableIntStateOf(-1) }
    var viewport by remember { mutableStateOf(IntSize.Zero) }
    var frame by remember { mutableLongStateOf(0L) }
    var scanProgress by remember { mutableFloatStateOf(-1f) }

    val attachLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri -> if (uri != null) onAttach(uri) }

    // frame loop: player clock + camera smoothing + pen following
    LaunchedEffect(player, turn) {
        var last = 0L
        var lastStep = -1
        while (true) {
            withFrameNanos { now ->
                if (last != 0L) {
                    val dt = (now - last) / 1_000_000
                    player.tick(dt)
                    camera.tick(dt)
                    if (viewport.width > 0) {
                        if (player.currentStepIndex != lastStep) {
                            lastStep = player.currentStepIndex
                            player.currentStep()?.focus?.let {
                                // Cumulative ink bounds up to this step: the
                                // camera fits them all, so no written word
                                // is ever clipped at a screen edge.
                                var minX = Float.MAX_VALUE; var minY = Float.MAX_VALUE
                                var maxX = -Float.MAX_VALUE; var maxY = -Float.MAX_VALUE
                                for (si in 0..player.currentStepIndex) {
                                    for (m in turn.timeline.steps[si].marks) for (p in m.paths) for (pt in p.points) {
                                        if (pt.x < minX) minX = pt.x
                                        if (pt.y < minY) minY = pt.y
                                        if (pt.x > maxX) maxX = pt.x
                                        if (pt.y > maxY) maxY = pt.y
                                    }
                                }
                                val bounds = if (minX <= maxX)
                                    floatArrayOf(minX, minY, maxX, maxY) else null
                                camera.setFocus(
                                    it, viewport.width.toFloat(), viewport.height.toFloat(),
                                    turn.boardWidth, bounds
                                )
                            }
                        }
                        player.currentPenPoint()?.let {
                            camera.followPen(it, viewport.width.toFloat(), viewport.height.toFloat())
                        }
                    }
                }
                last = now
                frame++
            }
        }
    }

    LaunchedEffect(busy) {
        if (busy) {
            scanProgress = 0f
            while (true) {
                kotlinx.coroutines.delay(30)
                scanProgress += 0.02f
                if (scanProgress >= 1f) scanProgress = 0f
            }
        } else scanProgress = -1f
    }

    Box(Modifier.fillMaxSize().background(Color(0xFF2A1A1E))) {
        Canvas(
            Modifier.fillMaxSize()
                .onSizeChanged { viewport = it }
                .pointerInput(mode) {
                    if (mode == BoardMode.WATCH) {
                        detectTransformGestures { _, pan, zoom, _ ->
                            camera.panBy(pan.x, pan.y)
                            camera.zoomBy(zoom, size.width.toFloat(), turn.boardWidth)
                        }
                    }
                }
                .pointerInput(mode) {
                    if (mode != BoardMode.WATCH) {
                        detectDragGestures(
                            onDragStart = { off ->
                                ink.onDown(camera.screenToBoard(off, size.width.toFloat(), size.height.toFloat()), System.currentTimeMillis())
                                frame++
                            },
                            onDrag = { change, _ ->
                                ink.onMove(camera.screenToBoard(change.position, size.width.toFloat(), size.height.toFloat()), System.currentTimeMillis())
                                frame++
                            },
                            onDragEnd = { ink.onUp(); frame++ },
                        )
                    }
                },
        ) {
            frame // subscribe to frame ticks
            painter.drawBoard(
                this, turn, player, camera, ink.groups, ink.liveStroke,
                size.width, size.height, drawGrid = true,
            )
            if (scanProgress >= 0f) {
                val y = size.height * scanProgress
                drawRect(Color(0x22C9A227), Offset(0f, y - 60f), Size(size.width, 60f))
                drawLine(BoardGold, Offset(0f, y), Offset(size.width, y), strokeWidth = 4f)
            }
        }

        // top bar
        Row(
            Modifier.fillMaxWidth().padding(8.dp).align(Alignment.TopCenter),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            IconButton(onClick = onBack) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, "رجوع", tint = Color.White)
            }
            Text(
                turn.question.take(40), color = Color.White, fontSize = 15.sp,
                fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f),
            )
            IconButton(onClick = { showOptions = true }) {
                Icon(Icons.Filled.MoreVert, "خيارات اللوح", tint = Color.White)
            }
        }

        // caption with word-sync marker
        val step = player.currentStep()
        if (step != null && step.speechText.isNotBlank()) {
            val elapsed = (player.stepInkFraction() * player.stepDurationMs(step)).toLong()
            val currentWord = step.wordTimings.indexOfLast { elapsed >= it.startMs }
            Surface(
                color = DarkBar, shape = RoundedCornerShape(12.dp),
                modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 176.dp, start = 16.dp, end = 16.dp),
            ) {
                Text(
                    step.speechText + if (currentWord >= 0) "  ●" else "",
                    color = Color.White, fontSize = 15.sp,
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                )
            }
        }

        // bottom controls
        Column(
            Modifier.align(Alignment.BottomCenter).fillMaxWidth()
                .background(DarkBar).padding(horizontal = 12.dp, vertical = 8.dp),
        ) {
            if (statusText.isNotBlank()) {
                Text(statusText, color = Cream, fontSize = 13.sp)
                Spacer(Modifier.height(4.dp))
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                turn.timeline.steps.forEachIndexed { i, _ ->
                    Box(
                        Modifier.weight(1f).height(4.dp).background(
                            when {
                                i == player.currentStepIndex -> BoardGold
                                i < player.currentStepIndex -> Color(0xFF8A6D2F)
                                else -> Color(0xFF4A3438)
                            },
                            RoundedCornerShape(2.dp),
                        ),
                    )
                }
            }
            Spacer(Modifier.height(6.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                IconButton(onClick = { player.restart() }) {
                    Icon(Icons.Filled.Replay, "من البداية", tint = Color.White)
                }
                IconButton(onClick = {
                    player.seekToStep((player.currentStepIndex - 1).coerceAtLeast(0))
                }) {
                    Icon(Icons.Filled.SkipPrevious, "الخطوة السابقة", tint = Color.White)
                }
                FilledIconButton(
                    onClick = {
                        when {
                            player.isPlaying -> player.pause()
                            player.state == PlayerState.PAUSED -> player.resume()
                            else -> player.play()
                        }
                    },
                    colors = IconButtonDefaults.filledIconButtonColors(containerColor = BoardMaroon),
                ) {
                    Icon(
                        if (player.isPlaying) Icons.Filled.Pause else Icons.Filled.PlayArrow,
                        "تشغيل/إيقاف", tint = Color.White,
                    )
                }
                IconButton(onClick = {
                    player.seekToStep((player.currentStepIndex + 1).coerceAtMost(turn.timeline.steps.lastIndex))
                }) {
                    Icon(Icons.Filled.SkipNext, "الخطوة التالية", tint = Color.White)
                }
                IconButton(onClick = { player.replayStep(player.currentStepIndex) }) {
                    Icon(Icons.Filled.Refresh, "إعادة الخطوة", tint = Color.White)
                }
                Spacer(Modifier.weight(1f))
                TextButton(onClick = {
                    val next = when (player.speedRate) {
                        1f -> 1.25f; 1.25f -> 1.5f; 1.5f -> 0.75f; else -> 1f
                    }
                    player.setSpeed(next)
                }) { Text("${player.speedRate}×", color = Cream) }
                IconButton(onClick = { player.setMuted(!player.muted) }) {
                    Icon(
                        if (player.muted) Icons.Filled.VolumeOff else Icons.Filled.VolumeUp,
                        "الصوت", tint = Color.White,
                    )
                }
                IconButton(onClick = {
                    mode = if (mode == BoardMode.DRAW) BoardMode.WATCH else BoardMode.DRAW
                    if (mode == BoardMode.DRAW) ink.tool = InkTool.PEN
                }) {
                    Icon(Icons.Filled.Edit, "رسم", tint = if (mode == BoardMode.DRAW) BoardGold else Color.White)
                }
            }
            if (mode != BoardMode.WATCH) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    TextButton(onClick = { ink.tool = InkTool.PEN; mode = BoardMode.DRAW }) {
                        Text("قلم", color = if (ink.tool == InkTool.PEN && mode == BoardMode.DRAW) BoardGold else Color.White)
                    }
                    TextButton(onClick = { ink.tool = InkTool.MARKER; mode = BoardMode.DRAW }) {
                        Text("تظليل", color = if (ink.tool == InkTool.MARKER && mode == BoardMode.DRAW) BoardGold else Color.White)
                    }
                    TextButton(onClick = { ink.tool = InkTool.ERASER; mode = BoardMode.ERASE }) {
                        Text("ممحاة", color = if (mode == BoardMode.ERASE) BoardGold else Color.White)
                    }
                    IconButton(onClick = { ink.undo(); frame++ }) {
                        Icon(Icons.Filled.Undo, "تراجع", tint = Color.White)
                    }
                    Spacer(Modifier.weight(1f))
                    val inkCount = ink.groups.sumOf { it.strokes.size }
                    if (ink.hasInk && inkCount != sentInkCount) {
                        Button(onClick = {
                            scope.launch {
                                val bmp = withContext(Dispatchers.Default) {
                                    renderBoardSnapshot(turn, player, ink.groups, 1200, 1800).asAndroidBitmap()
                                }
                                sentInkCount = inkCount
                                onAskInk(bmp)
                            }
                        }) { Text("اسأل بحبري") }
                    }
                }
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                IconButton(onClick = { attachLauncher.launch(arrayOf("image/*", "application/pdf")) }) {
                    Icon(Icons.Filled.AttachFile, "إرفاق ملف", tint = Color.White)
                }
                OutlinedTextField(
                    value = askText, onValueChange = { askText = it },
                    placeholder = { Text("اسأل المعلّم…", color = Color(0xFFB9A98F)) },
                    modifier = Modifier.weight(1f),
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedTextColor = Color.White, unfocusedTextColor = Color.White,
                        focusedBorderColor = BoardGold, unfocusedBorderColor = Color(0xFF4A3438),
                    ),
                    singleLine = true,
                )
                IconButton(onClick = {
                    if (askText.isNotBlank()) { onAsk(askText.trim()); askText = "" }
                }) {
                    Icon(Icons.AutoMirrored.Filled.Send, "إرسال", tint = BoardGold)
                }
            }
        }

        if (showOptions) {
            AlertDialog(
                onDismissRequest = { showOptions = false },
                title = { Text("خيارات اللوح") },
                text = {
                    Column {
                        TextButton(onClick = {
                            scope.launch {
                                val thumb = withContext(Dispatchers.Default) {
                                    renderBoardSnapshot(turn, player, ink.groups, 600, 900).asAndroidBitmap()
                                }
                                withContext(Dispatchers.IO) {
                                    boardStore.save(
                                        StoredBoard(
                                            turn.boardUuid, 1, turn.question,
                                            System.currentTimeMillis(), listOf(turn), ink.groups,
                                        ),
                                        thumb,
                                    )
                                }
                                saved = true
                            }
                            showOptions = false
                        }) { Text(if (saved) "حُفظ اللوح ✓" else "حفظ اللوح في سجلي") }
                        TextButton(onClick = {
                            scope.launch { exportBoard(context, turn, player, ink.groups, pdf = false) }
                            showOptions = false
                        }) { Text("تصدير صورة PNG") }
                        TextButton(onClick = {
                            scope.launch { exportBoard(context, turn, player, ink.groups, pdf = true) }
                            showOptions = false
                        }) { Text("تصدير PDF") }
                        TextButton(onClick = { showOptions = false; onOpenBoards() }) { Text("ألواحي المحفوظة") }
                        TextButton(onClick = { showOptions = false; showFeedback = true }) { Text("تقييم الشرح") }
                    }
                },
                confirmButton = { TextButton(onClick = { showOptions = false }) { Text("إغلاق") } },
            )
        }

        if (showFeedback) {
            var rating by remember { mutableIntStateOf(0) }
            var note by remember { mutableStateOf("") }
            AlertDialog(
                onDismissRequest = { showFeedback = false },
                title = { Text("تقييم الشرح") },
                text = {
                    Column {
                        Row {
                            (1..5).forEach { s ->
                                IconButton(onClick = { rating = s }) {
                                    Icon(
                                        Icons.Filled.Star, "$s",
                                        tint = if (s <= rating) BoardGold else Color.Gray,
                                    )
                                }
                            }
                        }
                        OutlinedTextField(note, { note = it }, placeholder = { Text("ملاحظة (اختياري)") })
                    }
                },
                confirmButton = {
                    TextButton(onClick = { onFeedback(rating, note); showFeedback = false }) { Text("إرسال") }
                },
                dismissButton = { TextButton(onClick = { showFeedback = false }) { Text("إلغاء") } },
            )
        }
    }
}

private suspend fun exportBoard(
    context: android.content.Context,
    turn: BoardTurn,
    player: TurnPlayer,
    ink: List<InkGroup>,
    pdf: Boolean,
) {
    val h = (1200 * turn.boardHeight / turn.boardWidth).toInt().coerceAtLeast(600)
    val bmp = withContext(Dispatchers.Default) {
        renderBoardSnapshot(turn, player, ink, 1200, h).asAndroidBitmap()
    }
    withContext(Dispatchers.IO) {
        val dir = File(context.getExternalFilesDir(null), "boards").apply { mkdirs() }
        val file = if (pdf) {
            val doc = PdfDocument()
            val page = doc.startPage(PdfDocument.PageInfo.Builder(bmp.width, bmp.height, 1).create())
            page.canvas.drawBitmap(bmp, 0f, 0f, null)
            doc.finishPage(page)
            File(dir, "board-${turn.boardUuid}.pdf").also { f ->
                FileOutputStream(f).use { doc.writeTo(it) }
                doc.close()
            }
        } else {
            File(dir, "board-${turn.boardUuid}.png").also { f ->
                FileOutputStream(f).use { bmp.compress(Bitmap.CompressFormat.PNG, 100, it) }
            }
        }
        val uri = androidx.core.content.FileProvider.getUriForFile(context, "${context.packageName}.files", file)
        val intent = android.content.Intent(android.content.Intent.ACTION_SEND).apply {
            type = if (pdf) "application/pdf" else "image/png"
            putExtra(android.content.Intent.EXTRA_STREAM, uri)
            addFlags(android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        context.startActivity(android.content.Intent.createChooser(intent, "تصدير اللوح"))
    }
}
