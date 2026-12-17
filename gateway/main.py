"""Med Pro board gateway — live assistant backend.

Endpoints (app-facing):
  POST /board/turn   {question} -> grounded board turn (strokes + speech text)
  POST /chat         {messages:[{role,content}]} -> {reply, sourceIds}
  POST /stt          {audio_b64} -> {text, language}
  POST /vision       {image_b64, prompt} -> {text}
  POST /flashcards   {text} -> {cards:[{front,back}]}
  POST /plan         {subject, days} -> {plan:[{day, title, tasks}]}
  POST /exam         {subject, count} -> {questions:[{stem, options, correctIndex, explanation}]}
  POST /feedback     {boardUuid, rating, note} -> {ok}
  GET  /health, GET /usage
All generation is grounded in our sources (sources.py); turns are cached.
"""
import base64
import json
import re

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

import board_gen
import cf_client
import sources

app = FastAPI(title="medpro-board-gateway")


@app.on_event("startup")
def _warm_refusal_strokes():
    # Refusal strokes ship precomputed (stroke_cache.json); building the
    # refusal turn once here only warms the in-memory turn cache.
    try:
        board_gen.refusal_turn("اشرح قصور الدرق")
    except Exception:
        pass

CHAT_SYSTEM = """أنت مساعد ميد برو الطبي لطلاب الطب. أجب بالعربية الفصحى البسيطة اعتمادًا على نص المصدر المرفق فقط.
إن لم تجد الجواب في المصدر قل صراحة إن المعلومة غير موجودة في مراجعنا. لا تخترع جرعات أو أرقامًا غير موجودة في المصدر.
التزم بمصطلحات المصدر كما هي حرفيًا: لا تذكر أسماء بديلة أو مرادفات أو مساواة بين مرضين غير موجودة في المصدر، ولا تربط موضوع السؤال بأي موضوع آخر. الصمام التاجي غير الصمام الأبهري — لا تخلط بين الصمامات أبدًا.
اكتب بالعربية فقط. اختصر الجواب ما لم يُطلب التفصيل."""


class TurnIn(BaseModel):
    question: str


class ChatIn(BaseModel):
    messages: list[dict]


class SttIn(BaseModel):
    audio_b64: str


class VisionIn(BaseModel):
    image_b64: str
    prompt: str = "اقرأ النص في هذه الصورة واشرحه باختصار بالعربية."


class FlashcardsIn(BaseModel):
    text: str
    count: int = 12


class PlanIn(BaseModel):
    subject: str
    days: int = 7


class ExamIn(BaseModel):
    subject: str
    count: int = 10


class FeedbackIn(BaseModel):
    boardUuid: str = ""
    rating: int = 0
    note: str = ""


def _json_from(text: str):
    m = re.search(r"(\{.*\}|\[.*\])", text, re.S)
    if not m:
        raise HTTPException(502, "model output not json")
    return json.loads(m.group(0))


@app.get("/health")
def health():
    return {"status": "ok", "service": "medpro-board-gateway",
            "corpus": len(sources.load_corpus())}


@app.get("/usage")
def usage():
    return cf_client.usage_report()


@app.post("/board/turn")
def board_turn(body: TurnIn):
    q = body.question.strip()
    if len(q) < 3:
        raise HTTPException(400, "question too short")
    try:
        return board_gen.build_turn(q)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except Exception as e:
        raise HTTPException(502, f"generation failed: {e}")


def _refusal_text() -> str:
    scope = sources.scope_summary()
    return (f"هذا الموضوع خارج مصادري الحالية، فلن أجيب عنه حتى لا أخلط بين المواضيع. "
            f"مصادري الحالية تغطي: {scope}. اسألني عن أحد هذه المواضيع، أو انتظر توسعة المصادر.")


def _chat_topic_query(messages: list[dict]) -> str:
    """Topic-bearing query for the gate: last user turn, widened with
    earlier user turns when it is a short follow-up («وما علاجه؟»)."""
    users = [m.get("content", "") for m in messages if m.get("role") == "user"]
    if not users:
        return ""
    query = users[-1]
    if len(sources.topic_terms(query)) < 2 and len(users) > 1:
        query = " ".join(users[-3:])
    return query


@app.post("/chat")
def chat(body: ChatIn):
    query = _chat_topic_query(body.messages)
    rel = sources.assess_relevance(query, k=8)
    if not rel["ok"]:
        return {"reply": _refusal_text(), "sourceIds": [], "refused": True}
    chunks = rel["chunks"]
    ctx = sources.context_text(chunks)
    messages = [{"role": "system", "content": CHAT_SYSTEM + "\n\nنص المصدر:\n" + ctx}]
    messages += [m for m in body.messages if m.get("role") in ("user", "assistant")][-8:]
    def _reply_problems(text: str) -> list[str]:
        probs = sources.topic_consistency(query, [text], chunks)
        if sources.support_score(text, chunks) < 0.35:
            probs.append("weak source support")
        if re.search(r"[一-鿿぀-ヿ가-힯]", text):
            probs.append("foreign script in reply")
        return probs

    neurons0 = cf_client.usage_report().get("neurons", 0.0)
    reply = cf_client.chat_text(messages, strong=True, max_tokens=900, temperature=0.2)
    problems = _reply_problems(reply)
    if problems:
        retry = messages + [{"role": "system", "content":
            f"جوابك السابق رُفض لهذه الأسباب: {'; '.join(problems)}. "
            "أعد الجواب ملتزمًا بالمصدر حرفيًا وبمصطلحاته فقط، بلا أي اسم بديل أو ربط بموضوع آخر."}]
        reply = cf_client.chat_text(retry, strong=True, max_tokens=900,
                                    temperature=0.15, cache=False)
        if _reply_problems(reply):
            return {"reply": _refusal_text(), "sourceIds": [], "refused": True}
    return {"reply": reply, "sourceIds": [c["id"] for c in chunks],
            "neurons": round(cf_client.usage_report().get("neurons", 0.0) - neurons0, 1)}


@app.post("/stt")
def stt(body: SttIn):
    return cf_client.transcribe(body.audio_b64)


@app.post("/vision")
def vision(body: VisionIn):
    img = base64.b64decode(body.image_b64)
    text = cf_client.vision_read(img, body.prompt)
    return {"text": text}


@app.post("/flashcards")
def flashcards(body: FlashcardsIn):
    prompt = f"""حوّل النص التالي إلى بطاقات مراجعة سؤال/جواب بالعربية من النص نفسه فقط، بلا أي إضافة خارجه.
أعد JSON فقط: {{"cards": [{{"front": "...", "back": "..."}}]}} بعدد {body.count} بطاقة كحد أقصى.
النص:
{body.text[:6000]}"""
    raw = cf_client.chat_text([{"role": "user", "content": prompt}], strong=True,
                              max_tokens=1600, temperature=0.3)
    data = _json_from(raw)
    cards = [c for c in data.get("cards", []) if c.get("front") and c.get("back")]
    if not cards:
        raise HTTPException(422, "no cards generated")
    return {"cards": cards[: body.count]}


@app.post("/plan")
def plan(body: PlanIn):
    rel = sources.assess_relevance(body.subject, k=5)
    if not rel["ok"]:
        return {"plan": [], "refused": True, "reply": _refusal_text()}
    chunks = rel["chunks"]
    topics = sorted({c.get("topic", "") for c in chunks if c.get("topic")})
    prompt = f"""ابنِ خطة دراسة {body.days} أيام لمادة «{body.subject}» اعتمادًا على مواضيع مراجعنا: {', '.join(topics) or 'المواضيع الأساسية'}.
أعد JSON فقط: {{"plan": [{{"day": 1, "title": "...", "tasks": ["...", "..."]}}]}}
كل يوم: عنوان و2-4 مهام قصيرة (قراءة، بطاقات، أسئلة، مراجعة)."""
    raw = cf_client.chat_text([{"role": "user", "content": prompt}], strong=True,
                              max_tokens=1400, temperature=0.3)
    data = _json_from(raw)
    if not data.get("plan"):
        raise HTTPException(422, "no plan generated")
    return data


@app.post("/exam")
def exam(body: ExamIn):
    rel = sources.assess_relevance(body.subject, k=6)
    if not rel["ok"]:
        return {"questions": [], "sourceIds": [], "refused": True, "reply": _refusal_text()}
    chunks = rel["chunks"]
    ctx = sources.context_text(chunks)
    prompt = f"""اكتب {body.count} أسئلة اختيار من متعدد بالعربية من نص المصدر فقط، بمستوى امتحان وطني.
أعد JSON فقط: {{"questions": [{{"stem": "...", "options": ["...", "...", "...", "..."], "correctIndex": 0, "explanation": "..."}}]}}
نص المصدر:
{ctx}"""
    raw = cf_client.chat_text([{"role": "user", "content": prompt}], strong=True,
                              max_tokens=2600, temperature=0.3)
    data = _json_from(raw)
    qs = [q for q in data.get("questions", [])
          if q.get("stem") and len(q.get("options", [])) == 4 and 0 <= q.get("correctIndex", -1) < 4]
    # Topic consistency: drop any question drifting off the subject.
    qs = [q for q in qs
          if not sources.topic_consistency(
              body.subject,
              [q.get("stem", ""), q.get("explanation", "")] + list(q.get("options", [])), chunks)]
    if not qs:
        return {"questions": [], "sourceIds": [], "refused": True, "reply": _refusal_text()}
    return {"questions": qs, "sourceIds": [c["id"] for c in chunks]}


@app.post("/feedback")
def feedback(body: FeedbackIn):
    # step-1: accepted and logged server-side (persistent store arrives with accounts stage)
    print(f"feedback board={body.boardUuid} rating={body.rating} note={body.note[:200]}")
    return {"ok": True}
