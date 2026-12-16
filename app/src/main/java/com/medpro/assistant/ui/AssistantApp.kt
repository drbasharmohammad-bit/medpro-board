package com.medpro.assistant.ui

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.pdf.PdfRenderer
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.util.Base64
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.medpro.assistant.board.BoardJson
import com.medpro.assistant.board.BoardTurn
import com.medpro.assistant.board.StoredBoard
import com.medpro.assistant.board.TurnPlayer
import com.medpro.assistant.data.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream

val Maroon = Color(0xFF6D1F2C)
val MaroonDark = Color(0xFF4A1420)
val Gold = Color(0xFFC9A227)
val Ivory = Color(0xFFF7F2E7)
val Ink = Color(0xFF2B2320)

enum class Screen { HOME, BOARD, CHAT, CARDS, PLAN, EXAM, VOICE, BOARDS }

@Composable
fun AssistantApp() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val gateway = remember { GatewayClient() }
    val boardStore = remember { BoardStore(context) }
    val chatStore = remember { ChatStore(context) }
    val cardStore = remember { FlashcardStore(context) }
    val speech = remember { CompositeSpeechOutput(context) }
    val player = remember { TurnPlayer(speech) }

    var screen by remember { mutableStateOf(Screen.HOME) }
    var currentTurn by remember { mutableStateOf<BoardTurn?>(null) }
    var busy by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf("") }

    fun openTurn(turn: BoardTurn) {
        speech.bindTexts(turn)
        player.load(turn)
        currentTurn = turn
        screen = Screen.BOARD
        player.play()
    }

    fun askBoard(question: String) {
        if (busy) return
        busy = true
        status = "المعلّم يجهّز الشرح من مراجعنا…"
        scope.launch {
            try {
                val turn = gateway.boardTurn(question)
                status = ""
                openTurn(turn)
            } catch (e: Exception) {
                status = "تعذّر تجهيز الشرح: ${e.message?.take(120)}"
            } finally {
                busy = false
            }
        }
    }

    fun explainBitmap(bmp: Bitmap, label: String) {
        if (busy) return
        busy = true
        status = "اللوح يقرأ $label…"
        scope.launch {
            try {
                val b64 = withContext(Dispatchers.Default) {
                    val out = ByteArrayOutputStream()
                    bmp.compress(Bitmap.CompressFormat.JPEG, 82, out)
                    Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP)
                }
                val read = gateway.vision(b64, "اقرأ كل النص الطبي في هذه الصورة حرفيًا ثم لخّص موضوعها في سطر واحد.")
                status = "قرأ اللوح المحتوى، يجهّز الشرح…"
                val turn = gateway.boardTurn("اشرح هذا المحتوى من مراجعنا: ${read.take(600)}")
                status = ""
                openTurn(turn)
            } catch (e: Exception) {
                status = "تعذّرت قراءة الملف: ${e.message?.take(120)}"
            } finally {
                busy = false
            }
        }
    }

    fun attach(uri: Uri) {
        scope.launch {
            try {
                val type = context.contentResolver.getType(uri) ?: ""
                if (type == "application/pdf") {
                    val bmp = withContext(Dispatchers.IO) { renderPdfFirstPage(context, uri) }
                    if (bmp != null) explainBitmap(bmp, "الملف") else status = "تعذّر فتح الملف"
                } else {
                    val bmp = withContext(Dispatchers.IO) {
                        context.contentResolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it) }
                    }
                    if (bmp != null) explainBitmap(bmp, "الصورة") else status = "تعذّر فتح الصورة"
                }
            } catch (e: Exception) {
                status = "تعذّر فتح المرفق: ${e.message?.take(100)}"
            }
        }
    }

    MaterialTheme(
        colorScheme = lightColorScheme(
            primary = Maroon, onPrimary = Color.White, secondary = Gold,
            background = Ivory, surface = Color.White, onSurface = Ink,
        ),
    ) {
        Surface(Modifier.fillMaxSize(), color = Ivory) {
            when (screen) {
                Screen.HOME -> HomeScreen(
                    busy = busy, status = status,
                    onOpenProof = {
                        scope.launch {
                            val turn = withContext(Dispatchers.IO) {
                                val json = context.assets.open("proof_turn.json").bufferedReader().readText()
                                BoardJson.parseTurn(json)
                            }
                            openTurn(turn)
                        }
                    },
                    onAsk = { askBoard(it) },
                    onNavigate = { screen = it },
                )
                Screen.BOARD -> {
                    val turn = currentTurn
                    if (turn == null) {
                        screen = Screen.HOME
                    } else {
                        BoardScreen(
                            turn = turn, player = player, boardStore = boardStore,
                            onBack = { player.pause(); screen = Screen.HOME },
                            onAsk = { askBoard(it) },
                            onAskInk = { explainBitmap(it, "حبرك") },
                            onAttach = { attach(it) },
                            onFeedback = { rating, note ->
                                scope.launch { gateway.feedback(turn.boardUuid, rating, note) }
                                status = "شكرًا، وصل تقييمك"
                            },
                            onOpenBoards = { screen = Screen.BOARDS },
                            busy = busy, statusText = status,
                        )
                    }
                }
                Screen.CHAT -> ChatScreen(
                    gateway = gateway, chatStore = chatStore,
                    onBack = { screen = Screen.HOME },
                    onExplainOnBoard = { askBoard(it) },
                    onAttach = { attach(it) },
                )
                Screen.CARDS -> CardsScreen(
                    gateway = gateway, cardStore = cardStore,
                    onBack = { screen = Screen.HOME },
                )
                Screen.PLAN -> PlanScreen(gateway = gateway, onBack = { screen = Screen.HOME })
                Screen.EXAM -> ExamScreen(gateway = gateway, onBack = { screen = Screen.HOME })
                Screen.VOICE -> VoicePracticeScreen(
                    gateway = gateway, cardStore = cardStore,
                    onBack = { screen = Screen.HOME },
                )
                Screen.BOARDS -> BoardsScreen(
                    boardStore = boardStore,
                    onBack = { screen = Screen.HOME },
                    onOpen = { stored ->
                        stored.turns.firstOrNull()?.let { openTurn(it) }
                    },
                )
            }
        }
    }
}

private fun renderPdfFirstPage(context: android.content.Context, uri: Uri): Bitmap? {
    val fd: ParcelFileDescriptor = context.contentResolver.openFileDescriptor(uri, "r") ?: return null
    val renderer = PdfRenderer(fd)
    if (renderer.pageCount == 0) { renderer.close(); fd.close(); return null }
    val page = renderer.openPage(0)
    val bmp = Bitmap.createBitmap(page.width * 2, page.height * 2, Bitmap.Config.ARGB_8888)
    bmp.eraseColor(android.graphics.Color.WHITE)
    page.render(bmp, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
    page.close(); renderer.close(); fd.close()
    return bmp
}

// ---------------- Home ----------------

@Composable
fun HomeScreen(
    busy: Boolean,
    status: String,
    onOpenProof: () -> Unit,
    onAsk: (String) -> Unit,
    onNavigate: (Screen) -> Unit,
) {
    var ask by remember { mutableStateOf("") }
    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
    ) {
        Spacer(Modifier.height(24.dp))
        Text("مساعد ميد برو", fontSize = 30.sp, fontWeight = FontWeight.Bold, color = Maroon)
        Text("معلّمك الذكي — يشرح على اللوح من مراجعنا، ويبني بطاقاتك وخطتك وامتحاناتك", fontSize = 15.sp, color = Ink)
        Spacer(Modifier.height(20.dp))

        Card(
            onClick = onOpenProof,
            colors = CardDefaults.cardColors(containerColor = Maroon),
            shape = RoundedCornerShape(18.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column(Modifier.padding(20.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Filled.Draw, null, tint = Gold, modifier = Modifier.size(34.dp))
                    Spacer(Modifier.width(12.dp))
                    Text("اللوح", color = Color.White, fontSize = 22.sp, fontWeight = FontWeight.Bold)
                }
                Spacer(Modifier.height(6.dp))
                Text("اسأل أي سؤال طبي، فيكتبه المعلّم ويرسمه لك على اللوح بصوته", color = Color(0xFFF3E6D8), fontSize = 14.sp)
                Spacer(Modifier.height(10.dp))
                Text("جرّب: شرح تضيّق الصمام التاجي", color = Gold, fontSize = 14.sp, fontWeight = FontWeight.SemiBold)
            }
        }
        Spacer(Modifier.height(14.dp))

        Row(verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(
                value = ask, onValueChange = { ask = it },
                placeholder = { Text("اسأل سؤالك الطبي…") },
                modifier = Modifier.weight(1f), singleLine = true,
            )
            Spacer(Modifier.width(8.dp))
            FilledIconButton(onClick = { if (ask.isNotBlank()) { onAsk(ask.trim()); ask = "" } }) {
                Icon(Icons.AutoMirrored.Filled.Send, "اسأل")
            }
        }
        if (busy) {
            Spacer(Modifier.height(8.dp))
            LinearProgressIndicator(Modifier.fillMaxWidth(), color = Maroon)
        }
        if (status.isNotBlank()) {
            Spacer(Modifier.height(6.dp))
            Text(status, color = MaroonDark, fontSize = 13.sp)
        }
        Spacer(Modifier.height(20.dp))

        val tiles = listOf(
            Triple(Screen.CHAT, "محادثة", "اسأل وجواب من مراجعنا"),
            Triple(Screen.CARDS, "بطاقات", "مراجعة ذكية FSRS"),
            Triple(Screen.PLAN, "خطة دراسة", "خطة يوم بيوم لامتحانك"),
            Triple(Screen.EXAM, "امتحان تجريبي", "أسئلة بمستوى الوطني"),
            Triple(Screen.VOICE, "ممارسة صوتية", "قل جوابك بصوتك ويُصحَّح"),
            Triple(Screen.BOARDS, "ألواحي", "ألواحك المحفوظة وسجلها"),
        )
        tiles.chunked(2).forEach { row ->
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                row.forEach { (target, title, sub) ->
                    Card(
                        onClick = { onNavigate(target) },
                        colors = CardDefaults.cardColors(containerColor = Color.White),
                        shape = RoundedCornerShape(16.dp),
                        modifier = Modifier.weight(1f),
                    ) {
                        Column(Modifier.padding(16.dp)) {
                            Text(title, fontSize = 17.sp, fontWeight = FontWeight.Bold, color = Maroon)
                            Spacer(Modifier.height(4.dp))
                            Text(sub, fontSize = 13.sp, color = Ink)
                        }
                    }
                }
            }
            Spacer(Modifier.height(12.dp))
        }
    }
}

// ---------------- Chat ----------------

@Composable
fun ChatScreen(
    gateway: GatewayClient,
    chatStore: ChatStore,
    onBack: () -> Unit,
    onExplainOnBoard: (String) -> Unit,
    onAttach: (Uri) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var messages by remember { mutableStateOf(chatStore.load()) }
    var input by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var recording by remember { mutableStateOf(false) }
    val recorder = remember { VoiceRecorder() }

    val attachLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri -> if (uri != null) onAttach(uri) }

    fun send(text: String) {
        if (text.isBlank() || busy) return
        messages = (messages + ChatMessage("user", text)).toMutableList()
        chatStore.save(messages)
        busy = true
        scope.launch {
            try {
                val history = messages.map { it.role to it.content }
                val (reply, _) = gateway.chat(history)
                messages = (messages + ChatMessage("assistant", reply)).toMutableList()
            } catch (e: Exception) {
                messages = (messages + ChatMessage("assistant", "تعذّر الرد الآن: ${e.message?.take(100)}")).toMutableList()
            } finally {
                chatStore.save(messages)
                busy = false
            }
        }
    }

    Column(Modifier.fillMaxSize()) {
        TopBar("محادثة المساعد", onBack) {
            IconButton(onClick = { messages = mutableListOf(); chatStore.clear() }) {
                Icon(Icons.Filled.Delete, "مسح المحادثة")
            }
        }
        LazyColumn(Modifier.weight(1f).padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            items(messages) { m ->
                val mine = m.role == "user"
                Row(Modifier.fillMaxWidth(), horizontalArrangement = if (mine) Arrangement.Start else Arrangement.End) {
                    Surface(
                        color = if (mine) Maroon else Color.White,
                        shape = RoundedCornerShape(14.dp),
                        modifier = Modifier.fillMaxWidth(0.85f),
                    ) {
                        Column(Modifier.padding(12.dp)) {
                            Text(m.content, color = if (mine) Color.White else Ink, fontSize = 15.sp)
                            if (!mine) {
                                TextButton(onClick = { onExplainOnBoard(m.content.take(200)) }) {
                                    Text("اشرحها على اللوح", color = Gold, fontSize = 13.sp)
                                }
                            }
                        }
                    }
                }
            }
            if (busy) item { LinearProgressIndicator(Modifier.fillMaxWidth(), color = Maroon) }
        }
        Row(Modifier.padding(10.dp), verticalAlignment = Alignment.CenterVertically) {
            IconButton(onClick = { attachLauncher.launch(arrayOf("image/*", "application/pdf")) }) {
                Icon(Icons.Filled.AttachFile, "إرفاق")
            }
            IconButton(onClick = {
                if (!recording) {
                    recorder.start(); recording = true
                } else {
                    recording = false
                    scope.launch {
                        val wav = withContext(Dispatchers.IO) { recorder.stop() }
                        if (wav != null) {
                            busy = true
                            try {
                                val text = gateway.transcribe(Base64.encodeToString(wav, Base64.NO_WRAP))
                                if (text.isNotBlank()) send(text)
                            } catch (e: Exception) {
                                messages = (messages + ChatMessage("assistant", "تعذّر فهم الصوت")).toMutableList()
                            } finally { busy = false }
                        }
                    }
                }
            }) {
                Icon(
                    if (recording) Icons.Filled.Stop else Icons.Filled.Mic, "صوت",
                    tint = if (recording) Color.Red else Maroon,
                )
            }
            OutlinedTextField(
                value = input, onValueChange = { input = it },
                placeholder = { Text("اكتب سؤالك…") },
                modifier = Modifier.weight(1f), singleLine = true,
            )
            IconButton(onClick = { send(input.trim()); input = "" }) {
                Icon(Icons.AutoMirrored.Filled.Send, "إرسال", tint = Maroon)
            }
        }
    }
}

// ---------------- Cards ----------------

@Composable
fun CardsScreen(gateway: GatewayClient, cardStore: FlashcardStore, onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    var cards by remember { mutableStateOf(cardStore.load()) }
    var reviewIdx by remember { mutableIntStateOf(0) }
    var showBack by remember { mutableStateOf(false) }
    var sourceText by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf("") }

    val due = cards.filter { it.dueAt <= System.currentTimeMillis() }

    Column(Modifier.fillMaxSize()) {
        TopBar("بطاقات المراجعة", onBack)
        Column(Modifier.padding(16.dp).verticalScroll(rememberScrollState())) {
            Text("عندك ${cards.size} بطاقة، المستحقة الآن ${due.size}", fontSize = 15.sp, color = Ink)
            Spacer(Modifier.height(12.dp))
            if (due.isNotEmpty() && reviewIdx < due.size) {
                val card = due[reviewIdx]
                Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(16.dp)) {
                    Column(Modifier.padding(20.dp)) {
                        Text(card.front, fontSize = 18.sp, fontWeight = FontWeight.SemiBold, color = MaroonDark)
                        if (showBack) {
                            Spacer(Modifier.height(10.dp))
                            HorizontalDivider(color = Gold)
                            Spacer(Modifier.height(10.dp))
                            Text(card.back, fontSize = 16.sp, color = Ink)
                        }
                    }
                }
                Spacer(Modifier.height(10.dp))
                if (!showBack) {
                    Button(onClick = { showBack = true }, Modifier.fillMaxWidth()) { Text("أظهر الجواب") }
                } else {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        listOf(1 to "مجددًا", 2 to "صعب", 3 to "جيد", 4 to "سهل").forEach { (grade, label) ->
                            Button(
                                onClick = {
                                    Fsrs.review(card, grade)
                                    cardStore.save(cards)
                                    showBack = false
                                    reviewIdx++
                                },
                                modifier = Modifier.weight(1f),
                            ) { Text(label, fontSize = 13.sp) }
                        }
                    }
                }
            } else {
                Text("لا بطاقات مستحقة الآن. أنشئ بطاقات من محاضرة أو نص:", fontSize = 15.sp, color = Ink)
            }
            Spacer(Modifier.height(20.dp))
            OutlinedTextField(
                value = sourceText, onValueChange = { sourceText = it },
                placeholder = { Text("الصق نص المحاضرة أو الدرس هنا…") },
                modifier = Modifier.fillMaxWidth().height(140.dp),
            )
            Spacer(Modifier.height(8.dp))
            Button(
                onClick = {
                    if (sourceText.isBlank()) return@Button
                    busy = true; status = "يولّد المساعد البطاقات من النص…"
                    scope.launch {
                        try {
                            val made = gateway.flashcards(sourceText)
                            val newCards = made.mapIndexed { i, (f, b) ->
                                Flashcard("c-${System.currentTimeMillis()}-$i", f, b)
                            }
                            cards = (cards + newCards).toMutableList()
                            cardStore.save(cards)
                            status = "أُضيفت ${newCards.size} بطاقة"
                            sourceText = ""
                        } catch (e: Exception) {
                            status = "تعذّر التوليد: ${e.message?.take(100)}"
                        } finally { busy = false }
                    }
                },
                enabled = !busy, modifier = Modifier.fillMaxWidth(),
            ) { Text("ولّد بطاقات من النص") }
            if (busy) LinearProgressIndicator(Modifier.fillMaxWidth().padding(top = 8.dp), color = Maroon)
            if (status.isNotBlank()) Text(status, fontSize = 13.sp, color = MaroonDark, modifier = Modifier.padding(top = 6.dp))
        }
    }
}

// ---------------- Plan ----------------

@Composable
fun PlanScreen(gateway: GatewayClient, onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    var subject by remember { mutableStateOf("القلبية") }
    var days by remember { mutableStateOf("7") }
    var plan by remember { mutableStateOf<List<Triple<Int, String, List<String>>>>(emptyList()) }
    var busy by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf("") }

    Column(Modifier.fillMaxSize()) {
        TopBar("خطة الدراسة", onBack)
        Column(Modifier.padding(16.dp)) {
            OutlinedTextField(subject, { subject = it }, label = { Text("المادة") }, modifier = Modifier.fillMaxWidth())
            Spacer(Modifier.height(8.dp))
            OutlinedTextField(days, { days = it.filter { c -> c.isDigit() } }, label = { Text("عدد الأيام") }, modifier = Modifier.fillMaxWidth())
            Spacer(Modifier.height(10.dp))
            Button(
                onClick = {
                    busy = true; status = ""
                    scope.launch {
                        try {
                            plan = gateway.plan(subject, days.toIntOrNull() ?: 7)
                        } catch (e: Exception) {
                            status = "تعذّر بناء الخطة: ${e.message?.take(100)}"
                        } finally { busy = false }
                    }
                },
                enabled = !busy, modifier = Modifier.fillMaxWidth(),
            ) { Text("ابنِ خطتي") }
            if (busy) LinearProgressIndicator(Modifier.fillMaxWidth().padding(top = 8.dp), color = Maroon)
            if (status.isNotBlank()) Text(status, color = MaroonDark, fontSize = 13.sp, modifier = Modifier.padding(top = 6.dp))
            Spacer(Modifier.height(12.dp))
            LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                items(plan) { (day, title, tasks) ->
                    Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(14.dp)) {
                        Column(Modifier.padding(14.dp)) {
                            Text("اليوم $day — $title", fontWeight = FontWeight.Bold, color = Maroon, fontSize = 16.sp)
                            tasks.forEach { t -> Text("• $t", fontSize = 14.sp, color = Ink) }
                        }
                    }
                }
            }
        }
    }
}

// ---------------- Exam ----------------

@Composable
fun ExamScreen(gateway: GatewayClient, onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    var subject by remember { mutableStateOf("القلبية") }
    var questions by remember { mutableStateOf<List<GatewayClient.ExamQuestion>>(emptyList()) }
    var answers by remember { mutableStateOf<Map<Int, Int>>(emptyMap()) }
    var finished by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf("") }

    Column(Modifier.fillMaxSize()) {
        TopBar("امتحان تجريبي", onBack)
        Column(Modifier.padding(16.dp)) {
            if (questions.isEmpty()) {
                OutlinedTextField(subject, { subject = it }, label = { Text("المادة") }, modifier = Modifier.fillMaxWidth())
                Spacer(Modifier.height(10.dp))
                Button(
                    onClick = {
                        busy = true; status = ""
                        scope.launch {
                            try {
                                questions = gateway.exam(subject, 10)
                                answers = emptyMap(); finished = false
                            } catch (e: Exception) {
                                status = "تعذّر توليد الامتحان: ${e.message?.take(100)}"
                            } finally { busy = false }
                        }
                    },
                    enabled = !busy, modifier = Modifier.fillMaxWidth(),
                ) { Text("ابدأ امتحانًا من 10 أسئلة") }
                if (busy) LinearProgressIndicator(Modifier.fillMaxWidth().padding(top = 8.dp), color = Maroon)
                if (status.isNotBlank()) Text(status, color = MaroonDark, fontSize = 13.sp, modifier = Modifier.padding(top = 6.dp))
            } else {
                if (finished) {
                    val score = questions.countIndexed { i, q -> answers[i] == q.correctIndex }
                    Text("نتيجتك: $score من ${questions.size}", fontSize = 20.sp, fontWeight = FontWeight.Bold, color = Maroon)
                    Spacer(Modifier.height(10.dp))
                }
                LazyColumn(verticalArrangement = Arrangement.spacedBy(12.dp), modifier = Modifier.weight(1f)) {
                    items(questions.withIndex().toList()) { (qi, q) ->
                        Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(14.dp)) {
                            Column(Modifier.padding(14.dp)) {
                                Text("${qi + 1}. ${q.stem}", fontWeight = FontWeight.SemiBold, color = Ink, fontSize = 15.sp)
                                q.options.forEachIndexed { oi, opt ->
                                    val selected = answers[qi] == oi
                                    val correct = finished && oi == q.correctIndex
                                    val wrong = finished && selected && oi != q.correctIndex
                                    Surface(
                                        color = when {
                                            correct -> Color(0xFFDFF2E3)
                                            wrong -> Color(0xFFF8DEDC)
                                            selected -> Color(0xFFF3E6D8)
                                            else -> Ivory
                                        },
                                        shape = RoundedCornerShape(10.dp),
                                        modifier = Modifier.fillMaxWidth().padding(top = 6.dp)
                                            .clickable(enabled = !finished) { answers = answers + (qi to oi) },
                                    ) {
                                        Text(opt, Modifier.padding(10.dp), fontSize = 14.sp, color = Ink)
                                    }
                                }
                                if (finished) {
                                    Spacer(Modifier.height(6.dp))
                                    Text(q.explanation, fontSize = 13.sp, color = MaroonDark)
                                }
                            }
                        }
                    }
                }
                Spacer(Modifier.height(10.dp))
                if (!finished) {
                    Button(
                        onClick = { finished = true },
                        enabled = answers.size == questions.size,
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("سلّم الامتحان (${answers.size}/${questions.size})") }
                } else {
                    Button(onClick = { questions = emptyList() }, Modifier.fillMaxWidth()) { Text("امتحان جديد") }
                }
            }
        }
    }
}

private fun <T> List<T>.countIndexed(pred: (Int, T) -> Boolean): Int =
    withIndex().count { (i, v) -> pred(i, v) }

// ---------------- Voice practice ----------------

@Composable
fun VoicePracticeScreen(gateway: GatewayClient, cardStore: FlashcardStore, onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    var cards by remember { mutableStateOf(cardStore.load()) }
    var card by remember { mutableStateOf<Flashcard?>(null) }
    var recording by remember { mutableStateOf(false) }
    var heard by remember { mutableStateOf("") }
    var verdict by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    val recorder = remember { VoiceRecorder() }

    Column(Modifier.fillMaxSize()) {
        TopBar("ممارسة صوتية", onBack)
        Column(Modifier.padding(16.dp)) {
            Text("اختر سؤالًا، ثم قل جوابك بصوتك وسنصحّحه من مراجعنا.", fontSize = 15.sp, color = Ink)
            Spacer(Modifier.height(12.dp))
            if (cards.isEmpty()) {
                Text("لا بطاقات بعد — أنشئ بطاقات أولًا من قسم البطاقات.", color = MaroonDark, fontSize = 14.sp)
            } else {
                Button(onClick = {
                    card = cards.random(); heard = ""; verdict = ""
                }, Modifier.fillMaxWidth()) { Text("سؤال جديد") }
                card?.let { c ->
                    Spacer(Modifier.height(12.dp))
                    Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(16.dp)) {
                        Column(Modifier.padding(18.dp)) {
                            Text(c.front, fontSize = 18.sp, fontWeight = FontWeight.SemiBold, color = MaroonDark)
                        }
                    }
                    Spacer(Modifier.height(14.dp))
                    Button(
                        onClick = {
                            if (!recording) {
                                recorder.start(); recording = true
                            } else {
                                recording = false
                                scope.launch {
                                    busy = true
                                    try {
                                        val wav = withContext(Dispatchers.IO) { recorder.stop() }
                                        if (wav != null) {
                                            val text = gateway.transcribe(Base64.encodeToString(wav, Base64.NO_WRAP))
                                            heard = text
                                            val (reply, _) = gateway.chat(
                                                listOf(
                                                    "user" to "قيّم جواب الطالب على هذا السؤال من مراجعنا فقط. السؤال: ${c.front}\nالجواب الصحيح: ${c.back}\nجواب الطالب: $text\nقل باختصار: صحيح أم ناقص أم خطأ، وما الناقص إن وجد.",
                                                )
                                            )
                                            verdict = reply
                                        }
                                    } catch (e: Exception) {
                                        verdict = "تعذّر التقييم: ${e.message?.take(100)}"
                                    } finally { busy = false }
                                }
                            }
                        },
                        colors = ButtonDefaults.buttonColors(containerColor = if (recording) Color.Red else Maroon),
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text(if (recording) "أوقف التسجيل" else "تكلّم — اضغط ثم أجب بصوتك") }
                    if (busy) LinearProgressIndicator(Modifier.fillMaxWidth().padding(top = 8.dp), color = Maroon)
                    if (heard.isNotBlank()) {
                        Spacer(Modifier.height(10.dp))
                        Text("سمعناك تقول: $heard", fontSize = 14.sp, color = Ink)
                    }
                    if (verdict.isNotBlank()) {
                        Spacer(Modifier.height(8.dp))
                        Card(colors = CardDefaults.cardColors(containerColor = Color(0xFFF3E6D8)), shape = RoundedCornerShape(14.dp)) {
                            Text(verdict, Modifier.padding(14.dp), fontSize = 15.sp, color = Ink)
                        }
                        Spacer(Modifier.height(8.dp))
                        Text("الجواب الصحيح: ${c.back}", fontSize = 14.sp, color = MaroonDark)
                    }
                }
            }
        }
    }
}

// ---------------- Boards ----------------

@Composable
fun BoardsScreen(boardStore: BoardStore, onBack: () -> Unit, onOpen: (StoredBoard) -> Unit) {
    var boards by remember { mutableStateOf(boardStore.list()) }
    var query by remember { mutableStateOf("") }
    Column(Modifier.fillMaxSize()) {
        TopBar("ألواحي المحفوظة", onBack)
        Column(Modifier.padding(16.dp)) {
            OutlinedTextField(
                query, { query = it }, placeholder = { Text("ابحث في ألواحك…") },
                modifier = Modifier.fillMaxWidth(), singleLine = true,
            )
            Spacer(Modifier.height(12.dp))
            val shown = boards.filter { query.isBlank() || it.title.contains(query, ignoreCase = true) }
            if (shown.isEmpty()) {
                Text("لا ألواح محفوظة بعد. افتح لوحًا واحفظه من خياراته.", fontSize = 14.sp, color = Ink)
            }
            LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                items(shown) { b ->
                    Card(
                        onClick = { onOpen(b) },
                        colors = CardDefaults.cardColors(containerColor = Color.White),
                        shape = RoundedCornerShape(14.dp),
                    ) {
                        Row(Modifier.padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
                            val thumbFile = boardStore.thumbnailFile(b.boardUuid)
                            if (thumbFile != null) {
                                val bmp = remember(b.boardUuid) { BitmapFactory.decodeFile(thumbFile.absolutePath) }
                                if (bmp != null) {
                                    Image(bmp.asImageBitmap(), null, Modifier.size(56.dp, 84.dp))
                                    Spacer(Modifier.width(12.dp))
                                }
                            }
                            Column(Modifier.weight(1f)) {
                                Text(b.title, fontWeight = FontWeight.SemiBold, color = MaroonDark, fontSize = 15.sp)
                                Text(
                                    java.text.SimpleDateFormat("yyyy-MM-dd HH:mm", java.util.Locale.US)
                                        .format(java.util.Date(b.createdAtMs)),
                                    fontSize = 12.sp, color = Ink,
                                )
                            }
                            IconButton(onClick = {
                                boardStore.delete(b.boardUuid)
                                boards = boardStore.list()
                            }) { Icon(Icons.Filled.Delete, "حذف", tint = Maroon) }
                        }
                    }
                }
            }
        }
    }
}

// ---------------- shared ----------------

@Composable
fun TopBar(title: String, onBack: () -> Unit, actions: @Composable () -> Unit = {}) {
    Row(
        Modifier.fillMaxWidth().background(Maroon).padding(horizontal = 8.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        IconButton(onClick = onBack) {
            Icon(Icons.AutoMirrored.Filled.ArrowBack, "رجوع", tint = Color.White)
        }
        Text(title, color = Color.White, fontSize = 18.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
        actions()
    }
}

/** Minimal 16kHz mono WAV recorder for STT. */
class VoiceRecorder {
    private var record: AudioRecord? = null
    private var thread: Thread? = null
    @Volatile private var running = false
    private val pcm = ByteArrayOutputStream()

    fun start() {
        val rate = 16000
        val minBuf = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        @Suppress("MissingPermission")
        record = AudioRecord(MediaRecorder.AudioSource.MIC, rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, minBuf * 2)
        pcm.reset()
        running = true
        record?.startRecording()
        thread = Thread {
            val buf = ByteArray(minBuf)
            while (running) {
                val n = record?.read(buf, 0, buf.size) ?: 0
                if (n > 0) pcm.write(buf, 0, n)
            }
        }.apply { start() }
    }

    fun stop(): ByteArray? {
        running = false
        thread?.join(500)
        record?.stop(); record?.release(); record = null
        val data = pcm.toByteArray()
        if (data.isEmpty()) return null
        return wavWrap(data, 16000)
    }

    private fun wavWrap(pcmData: ByteArray, rate: Int): ByteArray {
        val out = ByteArrayOutputStream()
        val byteRate = rate * 2
        fun writeStr(s: String) = out.write(s.toByteArray(Charsets.US_ASCII))
        fun writeInt(v: Int) { out.write(v and 0xFF); out.write(v shr 8 and 0xFF); out.write(v shr 16 and 0xFF); out.write(v shr 24 and 0xFF) }
        fun writeShort(v: Int) { out.write(v and 0xFF); out.write(v shr 8 and 0xFF) }
        writeStr("RIFF"); writeInt(36 + pcmData.size); writeStr("WAVE")
        writeStr("fmt "); writeInt(16); writeShort(1); writeShort(1)
        writeInt(rate); writeInt(byteRate); writeShort(2); writeShort(16)
        writeStr("data"); writeInt(pcmData.size)
        out.write(pcmData)
        return out.toByteArray()
    }
}
