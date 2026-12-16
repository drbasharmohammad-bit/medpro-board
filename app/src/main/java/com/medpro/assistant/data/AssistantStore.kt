package com.medpro.assistant.data

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow

data class ChatMessage(val role: String, val content: String, val ts: Long = System.currentTimeMillis())

/** Persistent chat threads (files in filesDir/chat). */
class ChatStore(context: Context) {
    private val file = File(context.filesDir, "chat_history.json")

    fun load(): MutableList<ChatMessage> {
        if (!file.exists()) return mutableListOf()
        return runCatching {
            val arr = JSONArray(file.readText())
            MutableList(arr.length()) { i ->
                val o = arr.getJSONObject(i)
                ChatMessage(o.optString("role"), o.optString("content"), o.optLong("ts"))
            }
        }.getOrElse { mutableListOf() }
    }

    fun save(messages: List<ChatMessage>) {
        val arr = JSONArray()
        messages.takeLast(200).forEach {
            arr.put(JSONObject().put("role", it.role).put("content", it.content).put("ts", it.ts))
        }
        file.writeText(arr.toString())
    }

    fun clear() { file.delete() }
}

/**
 * Flashcards with FSRS scheduling (simplified FSRS-4.5 parameters, same model
 * family the app already uses: stability/difficulty per card, desired
 * retention 0.9, grades again/hard/good/easy).
 */
data class Flashcard(
    val id: String,
    val front: String,
    val back: String,
    var stability: Double = 0.0,
    var difficulty: Double = 5.0,
    var dueAt: Long = System.currentTimeMillis(),
    var reps: Int = 0,
    var lapses: Int = 0,
    var lastReview: Long = 0L,
) {
    fun toJson(): JSONObject = JSONObject()
        .put("id", id).put("front", front).put("back", back)
        .put("stability", stability).put("difficulty", difficulty)
        .put("dueAt", dueAt).put("reps", reps).put("lapses", lapses).put("lastReview", lastReview)

    companion object {
        fun fromJson(o: JSONObject): Flashcard = Flashcard(
            o.optString("id"), o.optString("front"), o.optString("back"),
            o.optDouble("stability"), o.optDouble("difficulty", 5.0),
            o.optLong("dueAt"), o.optInt("reps"), o.optInt("lapses"), o.optLong("lastReview"),
        )
    }
}

object Fsrs {
    // FSRS-4.5 default weights (first 17)
    private val w = doubleArrayOf(
        0.4872, 1.4003, 3.7145, 13.8206, 5.1618, 1.2298, 0.8975, 0.031,
        1.6474, 0.1367, 1.0461, 2.1072, 0.0793, 0.3246, 1.587, 0.2272, 2.8755,
    )
    private const val DECAY = -0.5
    private const val FACTOR = 19.0 / 81.0
    private const val DESIRED_RETENTION = 0.9
    private const val DAY_MS = 86_400_000L

    fun retrievability(card: Flashcard, now: Long): Double {
        if (card.lastReview == 0L || card.stability <= 0) return 1.0
        val elapsedDays = max(0.0, (now - card.lastReview) / DAY_MS.toDouble())
        return (1.0 + FACTOR * elapsedDays / card.stability).pow(DECAY)
    }

    fun intervalDays(stability: Double): Double =
        stability / FACTOR * (DESIRED_RETENTION.pow(1.0 / DECAY) - 1.0)

    /** grade: 1=again, 2=hard, 3=good, 4=easy */
    fun review(card: Flashcard, grade: Int, now: Long = System.currentTimeMillis()) {
        val r = retrievability(card, now)
        if (card.reps == 0) {
            card.stability = w[grade - 1]
            card.difficulty = clamp(w[4] - (grade - 3) * w[5], 1.0, 10.0)
        } else {
            val d = card.difficulty
            val deltaD = -w[6] * (grade - 3)
            card.difficulty = clamp(d + deltaD * (10.0 - d) / 9.0, 1.0, 10.0)
            card.stability = if (grade == 1) {
                card.lapses++
                min(
                    w[11] * d.pow(-w[12]) * ((card.stability + 1).pow(w[13]) - 1) *
                        kotlin.math.exp(w[14] * (1 - r)),
                    card.stability,
                )
            } else {
                val hardPenalty = if (grade == 2) w[15] else 1.0
                val easyBonus = if (grade == 4) w[16] else 1.0
                card.stability * (1 + kotlin.math.exp(w[8]) * (11 - d) *
                    card.stability.pow(-w[9]) * (kotlin.math.exp(w[10] * (1 - r)) - 1) *
                    hardPenalty * easyBonus)
            }
        }
        card.reps++
        card.lastReview = now
        val interval = if (grade == 1) 0.007 else max(1.0, intervalDays(card.stability))
        card.dueAt = now + (interval * DAY_MS).toLong()
    }

    private fun clamp(v: Double, lo: Double, hi: Double) = max(lo, min(hi, v))
}

class FlashcardStore(context: Context) {
    private val file = File(context.filesDir, "flashcards.json")

    fun load(): MutableList<Flashcard> {
        if (!file.exists()) return mutableListOf()
        return runCatching {
            val arr = JSONArray(file.readText())
            MutableList(arr.length()) { Flashcard.fromJson(arr.getJSONObject(it)) }
        }.getOrElse { mutableListOf() }
    }

    fun save(cards: List<Flashcard>) {
        val arr = JSONArray()
        cards.forEach { arr.put(it.toJson()) }
        file.writeText(arr.toString())
    }
}
