package com.medpro.assistant.data

import android.content.Context
import android.graphics.Bitmap
import com.medpro.assistant.board.BoardJson
import com.medpro.assistant.board.BoardPoint
import com.medpro.assistant.board.InkGroup
import com.medpro.assistant.board.InkStroke
import com.medpro.assistant.board.StoredBoard
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * Local persistence — their repository layer (session/draft/ink/history
 * repositories): boards stored as JSON documents with snapshot thumbnails,
 * version-checked on open ("whiteboard is newer than this app" guard).
 */
class BoardStore(private val context: Context) {

    private val dir: File get() = File(context.filesDir, "boards").apply { mkdirs() }
    private val thumbDir: File get() = File(context.filesDir, "board_thumbs").apply { mkdirs() }

    companion object {
        const val CURRENT_VERSION = 1
    }

    fun save(board: StoredBoard, thumbnail: Bitmap? = null) {
        val f = File(dir, "${board.boardUuid}.json")
        f.writeText(encode(board))
        if (thumbnail != null) {
            val tf = File(thumbDir, "${board.boardUuid}.png")
            tf.outputStream().use { thumbnail.compress(Bitmap.CompressFormat.PNG, 90, it) }
        }
    }

    fun load(boardUuid: String): StoredBoard? {
        val f = File(dir, "$boardUuid.json")
        if (!f.exists()) return null
        return try {
            decode(JSONObject(f.readText()))
        } catch (e: Exception) {
            null
        }
    }

    fun list(): List<StoredBoard> {
        val files = dir.listFiles { f -> f.extension == "json" } ?: return emptyList()
        return files.mapNotNull { f ->
            try { decode(JSONObject(f.readText())) } catch (e: Exception) { null }
        }.sortedByDescending { it.createdAtMs }
    }

    fun delete(boardUuid: String) {
        File(dir, "$boardUuid.json").delete()
        File(thumbDir, "$boardUuid.png").delete()
    }

    fun thumbnailFile(boardUuid: String): File? {
        val f = File(thumbDir, "$boardUuid.png")
        return if (f.exists()) f else null
    }

    /** Returns an error string when the stored board is newer than this app. */
    fun versionError(board: StoredBoard): String? =
        if (board.version > CURRENT_VERSION) "هذا اللوح أحدث من نسخة التطبيق" else null

    private fun encode(board: StoredBoard): String {
        val root = JSONObject()
        root.put("boardUuid", board.boardUuid)
        root.put("version", board.version)
        root.put("title", board.title)
        root.put("createdAtMs", board.createdAtMs)
        val turns = JSONArray()
        for (t in board.turns) turns.put(JSONObject(BoardJson.turnToJson(t)))
        root.put("turns", turns)
        val groups = JSONArray()
        for (g in board.studentInk) {
            val go = JSONObject()
            go.put("groupId", g.groupId)
            val strokes = JSONArray()
            for (s in g.strokes) {
                val so = JSONObject()
                so.put("color", s.colorArgb)
                so.put("thickness", s.thickness.toDouble())
                so.put("index", s.index)
                val pts = JSONArray()
                for (p in s.points) {
                    pts.put(
                        JSONObject()
                            .put("x", p.x.toDouble()).put("y", p.y.toDouble())
                            .put("pressure", p.pressure.toDouble())
                            .put("velocity", p.velocity.toDouble())
                            .put("timestamp", p.timestampMs)
                    )
                }
                so.put("points", pts)
                strokes.put(so)
            }
            go.put("strokes", strokes)
            groups.put(go)
        }
        root.put("studentInk", groups)
        return root.toString()
    }

    private fun decode(root: JSONObject): StoredBoard {
        val turns = mutableListOf<com.medpro.assistant.board.BoardTurn>()
        val turnsArr = root.optJSONArray("turns") ?: JSONArray()
        for (i in 0 until turnsArr.length()) {
            turns.add(BoardJson.parseTurn(turnsArr.getJSONObject(i).toString()))
        }
        val groups = mutableListOf<InkGroup>()
        val groupsArr = root.optJSONArray("studentInk") ?: JSONArray()
        for (i in 0 until groupsArr.length()) {
            val go = groupsArr.getJSONObject(i)
            val strokes = mutableListOf<InkStroke>()
            val strokesArr = go.optJSONArray("strokes") ?: JSONArray()
            for (j in 0 until strokesArr.length()) {
                val so = strokesArr.getJSONObject(j)
                val pts = mutableListOf<BoardPoint>()
                val ptsArr = so.optJSONArray("points") ?: JSONArray()
                for (k in 0 until ptsArr.length()) {
                    val po = ptsArr.getJSONObject(k)
                    pts.add(
                        BoardPoint(
                            po.optDouble("x").toFloat(), po.optDouble("y").toFloat(),
                            po.optDouble("pressure", 0.5).toFloat(),
                            po.optDouble("velocity").toFloat(),
                            po.optLong("timestamp")
                        )
                    )
                }
                strokes.add(
                    InkStroke(
                        pts,
                        so.optLong("color", 0xFF212121),
                        so.optDouble("thickness", 7.0).toFloat(),
                        so.optInt("index", j)
                    )
                )
            }
            groups.add(InkGroup(go.optString("groupId", "g$i"), strokes))
        }
        return StoredBoard(
            boardUuid = root.optString("boardUuid"),
            version = root.optInt("version", 1),
            title = root.optString("title"),
            createdAtMs = root.optLong("createdAtMs"),
            turns = turns,
            studentInk = groups
        )
    }
}
