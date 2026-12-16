package com.medpro.assistant.data

import com.medpro.assistant.BuildConfig
import com.medpro.assistant.board.BoardJson
import com.medpro.assistant.board.BoardTurn
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/** Gateway client — all assistant intelligence runs server-side (grounded in our sources). */
class GatewayClient {
    private val client = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(180, TimeUnit.SECONDS)
        .build()

    val baseUrl: String get() = BuildConfig.BOARD_GATEWAY_URL.trimEnd('/')
    val configured: Boolean get() = baseUrl.isNotBlank()

    private suspend fun post(path: String, body: JSONObject): JSONObject = withContext(Dispatchers.IO) {
        if (!configured) throw IllegalStateException("gateway_not_configured")
        val req = Request.Builder()
            .url("$baseUrl$path")
            .post(body.toString().toRequestBody("application/json".toMediaType()))
            .build()
        client.newCall(req).execute().use { resp ->
            val text = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) throw RuntimeException("gateway_${resp.code}: ${text.take(200)}")
            JSONObject(text)
        }
    }

    suspend fun boardTurn(question: String): BoardTurn {
        val json = post("/board/turn", JSONObject().put("question", question))
        return BoardJson.parseTurn(json.toString())
    }

    suspend fun chat(messages: List<Pair<String, String>>): Pair<String, List<String>> {
        val arr = JSONArray()
        messages.forEach { (role, content) -> arr.put(JSONObject().put("role", role).put("content", content)) }
        val json = post("/chat", JSONObject().put("messages", arr))
        val sources = mutableListOf<String>()
        json.optJSONArray("sourceIds")?.let { for (i in 0 until it.length()) sources.add(it.optString(i)) }
        return json.optString("reply") to sources
    }

    suspend fun transcribe(audioB64: String): String =
        post("/stt", JSONObject().put("audio_b64", audioB64)).optString("text")

    suspend fun vision(imageB64: String, prompt: String): String =
        post("/vision", JSONObject().put("image_b64", imageB64).put("prompt", prompt)).optString("text")

    suspend fun flashcards(text: String, count: Int = 12): List<Pair<String, String>> {
        val json = post("/flashcards", JSONObject().put("text", text).put("count", count))
        val out = mutableListOf<Pair<String, String>>()
        json.optJSONArray("cards")?.let {
            for (i in 0 until it.length()) {
                val c = it.optJSONObject(i) ?: continue
                out.add(c.optString("front") to c.optString("back"))
            }
        }
        return out
    }

    suspend fun plan(subject: String, days: Int): List<Triple<Int, String, List<String>>> {
        val json = post("/plan", JSONObject().put("subject", subject).put("days", days))
        val out = mutableListOf<Triple<Int, String, List<String>>>()
        json.optJSONArray("plan")?.let {
            for (i in 0 until it.length()) {
                val d = it.optJSONObject(i) ?: continue
                val tasks = mutableListOf<String>()
                d.optJSONArray("tasks")?.let { t -> for (j in 0 until t.length()) tasks.add(t.optString(j)) }
                out.add(Triple(d.optInt("day", i + 1), d.optString("title"), tasks))
            }
        }
        return out
    }

    data class ExamQuestion(val stem: String, val options: List<String>, val correctIndex: Int, val explanation: String)

    suspend fun exam(subject: String, count: Int): List<ExamQuestion> {
        val json = post("/exam", JSONObject().put("subject", subject).put("count", count))
        val out = mutableListOf<ExamQuestion>()
        json.optJSONArray("questions")?.let {
            for (i in 0 until it.length()) {
                val q = it.optJSONObject(i) ?: continue
                val opts = mutableListOf<String>()
                q.optJSONArray("options")?.let { o -> for (j in 0 until o.length()) opts.add(o.optString(j)) }
                out.add(ExamQuestion(q.optString("stem"), opts, q.optInt("correctIndex"), q.optString("explanation")))
            }
        }
        return out
    }

    suspend fun feedback(boardUuid: String, rating: Int, note: String) {
        runCatching {
            post("/feedback", JSONObject().put("boardUuid", boardUuid).put("rating", rating).put("note", note))
        }
    }
}
