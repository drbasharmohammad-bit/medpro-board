"""Live board-turn generation: grounded LLM steps -> validated -> laid out -> ink strokes.

The model writes step *content* (speech + board text + optional diagram
directive) strictly from retrieved source chunks. Layout and stroke
conversion are deterministic (our handwriting pipeline), so board quality
does not depend on model coordinates. A structure+grounding validator
rejects any step whose claims lack source support.
"""
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "handwriting"))
from strokes_v2 import load_font, word_strokes_v2  # noqa: E402
from ink_timing import align_step, dynamics_for_path  # noqa: E402
from diagram import diagram, line, arrow  # noqa: E402

import cf_client
import sources

FONT_PATH = os.path.join(os.path.dirname(__file__), "handwriting", "Marhey-Medium.ttf")
FONT = load_font(FONT_PATH)
BOARD_W, BOARD_H = 1600, 2400
COLORS = {"ink": "#1A237E", "red": "#C62828", "green": "#2E7D32", "amber": "#B8860B"}

_word_cache: dict[str, tuple] = {}
_turn_cache: dict[str, dict] = {}


def _flat(strokes) -> list:
    """Strokes as flat float arrays [x,y,w,t, x,y,w,t, ...] (low memory)."""
    from array import array

    out = []
    for s in strokes:
        flat = array("f")
        for p in s:
            flat.extend((float(p[0]), float(p[1]), float(p[2]), float(p[3])))
        out.append(flat)
    return out


def _load_stroke_cache() -> None:
    """Precomputed strokes shipped as an asset: layout on the small
    gateway instance must not skeletonize words at request time."""
    path = os.path.join(os.path.dirname(__file__), "handwriting", "stroke_cache.json.gz")
    try:
        import gzip

        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = json.load(f)
        for w, v in data.items():
            _word_cache[w] = (_flat(v["s"]), v["b"], v["p"], v["a"], v["h"])
    except Exception:
        pass


_load_stroke_cache()


def _word(w: str):
    # Diacritic-insensitive: board words rarely need vocalization marks,
    # and this keeps cache hit-rate high for model-generated variants.
    w = re.sub(r"[ً-ٰٟ]", "", w)
    if w not in _word_cache:
        # Uncached words are computed at reduced bitmap resolution: the
        # full-resolution skeletonize spikes memory past the small
        # instance limit. Cached words keep full quality.
        strokes, baseline, pad, adv, h = word_strokes_v2(FONT, FONT_PATH, w, px_per_em=400)
        _word_cache[w] = (_flat(strokes), baseline, pad, adv, h)
    return _word_cache[w]


def text_mark(text: str, right_x: float, baseline_y: float, em: float,
              color: str = "ink", align: str = "right") -> dict:
    words = text.split()
    data = []
    total = 0.0
    gap = em * 0.30
    for w in words:
        strokes, baseline, pad, adv_px, _h = _word(w)
        scale = em / 1200.0
        ww = adv_px * scale
        data.append((w, strokes, baseline, pad, scale, ww))
        total += ww + gap
    total -= gap
    x_cursor = (BOARD_W + total) / 2 if align == "center" else right_x
    paths = []
    word_spans = []
    for w, strokes, baseline, pad, scale, ww in data:
        x0 = x_cursor - ww
        # subtle human baseline jitter, deterministic per word
        jitter = ((hash(w) % 13) - 6) / 6.0 * em * 0.012
        y0 = baseline_y + jitter - baseline * scale
        start_idx = len(paths)
        for s in strokes:
            paths.append([[round(x0 + (s[i] - pad) * scale, 1),
                           round(y0 + s[i + 1] * scale, 1),
                           round(max(1.2, s[i + 2] * scale), 1),
                           int(s[i + 3])] for i in range(0, len(s), 4)])
        word_spans.append({"word": w, "pathStart": start_idx, "pathEnd": len(paths)})
        x_cursor -= ww + gap
    return {"kind": "text", "text": text, "color": COLORS[color],
            "thickness": round(em * 0.055, 1), "paths": paths,
            "wordSpans": word_spans}


def text_width(text: str, em: float) -> float:
    total = 0.0
    gap = em * 0.30
    for w in text.split():
        _, _, _, adv_px, _h = _word(w)
        total += adv_px * (em / 1200.0) + gap
    return total - gap


def path_mark(strokes, color="ink", thickness=8, kind="path"):
    return {"kind": kind, "color": COLORS[color], "thickness": thickness,
            "paths": [dynamics_for_path(s, thickness) for s in strokes]}


def arrow_mark(p0, p1, color="ink", thickness=7, head=28):
    return path_mark(arrow(p0, p1, head=head), color, thickness, kind="arrow")


def rule_mark(p0, p1, color="ink", thickness=6):
    return path_mark([line(p0, p1, 30)], color, thickness, kind="rule")


# ---------------- generation ----------------

GEN_PROMPT = """أنت معلّم طب يشرح على لوح. اكتب خطوات شرح لسؤال الطالب اعتمادًا على نص المصدر المرفق فقط.
قواعد صارمة:
- لا معلومة من خارج نص المصدر. كل خطوة يجب أن تستند إلى جمل موجودة في المصدر.
- اللغة العربية الفصحى البسيطة. المصطلحات الطبية دقيقة كما في المصدر.
- 6 إلى 8 خطوات بترتيب قالب المرض: عنوان، تعريف، آلية، أسباب، أعراض ونتائج، علامات وفحص، علاج، نقاط امتحانية. استخدم حقول المصدر المهيكلة كما هي (التعليل والآلية للآلية، والزبدة للنقاط الامتحانية) واذكر معرّف المصدر بين قوسين عند الاستناد إليه.
- كل خطوة: كلام منطوق (جملة أو جملتان غنيتان) + نص قصير يُكتب على اللوح (سطر إلى 3 أسطر).
- الخطوة الأولى: speechText يقدّم الدرس، وboardText فارغ أو سطر واحد.
- إن كان الدرس عن الصمام التاجي: الخطوة الثانية حتمًا تحمل "diagram": "mitral_valve"، وخطوة الآلية تحمل "diagramState": "stenotic"، وخطوة النتائج تحمل "diagramState": "pressure" ثم "lungs" عند ذكر الرئتين.
- أعد JSON فقط بهذا الشكل:
{"title": "...", "steps": [{"speechText": "...", "boardText": ["...", "..."], "diagram": null, "diagramState": null, "highlight": "..."}]}
highlight: أهم عبارة بالخطوة تُكتب بالأحمر (اختياري، وإلا null).
لا تكتب أي نص خارج JSON."""


def _extract_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no json in model output")
    return json.loads(m.group(0))


def generate_steps(question: str, chunks: list[dict], strong: bool = False) -> dict:
    ctx = sources.context_text(chunks)
    messages = [
        {"role": "system", "content": GEN_PROMPT},
        {"role": "user", "content": f"سؤال الطالب: {question}\n\nنص المصدر:\n{ctx}"},
    ]
    raw = cf_client.chat_text(messages, strong=strong, max_tokens=1500, temperature=0.25)
    return _extract_json(raw)


def _gen_texts(gen: dict) -> list[str]:
    texts = [(gen.get("title") or "").strip()]
    for s in gen.get("steps") or []:
        texts.append((s.get("speechText") or "").strip())
        texts.extend(str(b).strip() for b in (s.get("boardText") or []))
    return [t for t in texts if t]


def validate_steps(gen: dict, chunks: list[dict], question: str = "") -> list[str]:
    """Returns list of problems; empty = valid.

    Structure + per-step source support + topic consistency over the
    spoken text and board text alike (a generated sentence tying the
    question's topic to a foreign topic is rejected here).
    """
    problems = []
    steps = gen.get("steps")
    if not isinstance(steps, list) or not (4 <= len(steps) <= 10):
        return ["steps count invalid"]
    for i, s in enumerate(steps):
        speech = (s.get("speechText") or "").strip()
        board = s.get("boardText") or []
        if len(speech) < 15:
            problems.append(f"step {i}: speech too short")
        if not isinstance(board, list) or not board or any(len(str(b).strip()) < 2 for b in board):
            problems.append(f"step {i}: boardText invalid")
        if any("diagram" in str(b).lower() for b in board):
            problems.append(f"step {i}: boardText echoes a directive")
        # grounding: key medical terms of the step must be supported by sources
        # (step 0 is the title/intro — its phrasing is presentational, exempt)
        if i > 0:
            score = sources.support_score(speech + " " + " ".join(map(str, board)), chunks)
            if score < 0.38:
                problems.append(f"step {i}: weak source support {score:.2f}")
    if question:
        problems.extend(sources.topic_consistency(question, _gen_texts(gen), chunks))
    return problems


def refusal_turn(question: str) -> dict:
    """Clean, instant refusal in the exact turn shape the app parses."""
    scope = sources.scope_summary()
    gen = {
        "title": "خارج مصادري الحالية",
        "steps": [
            {
                "speechText": "سؤالك عن موضوع خارج مصادري الحالية، فلن أشرحه حتى لا أخلط بين المواضيع.",
                "boardText": ["خارج مصادري الحالية"],
            },
            {
                "speechText": f"مصادري الحالية تغطي: {scope}. اسألني عن أحد هذه المواضيع، أو انتظر توسعة المصادر.",
                "boardText": ["مصادري الحالية", f"{len(sources.scope_subjects())} مادة ومصدرًا"],
            },
        ],
    }
    turn = layout_turn(question, gen)
    turn["sourceIds"] = []
    turn["refused"] = True
    turn["refusalReason"] = "out_of_scope"
    return turn


# ---------------- layout ----------------

def layout_turn(question: str, gen: dict) -> dict:
    steps_out = []
    y = 250.0
    title = (gen.get("title") or question).strip()
    diagram_drawn = False
    for i, s in enumerate(gen["steps"]):
        marks = []
        speech = (s.get("speechText") or "").strip()
        board_lines = [str(b).strip() for b in (s.get("boardText") or [])
                       if str(b).strip() and "diagram" not in str(b).lower()]
        highlight = (s.get("highlight") or "").strip() or None
        focus = {"cx": 800, "cy": min(y + 200, 2100), "zoom": 1.0}

        if i == 0:
            marks.append(text_mark(title, 0, 250, 165, "ink", align="center"))
            marks.append(rule_mark((430, 305), (1170, 305), "red", 7))
            y = 430
            focus = {"cx": 800, "cy": 230, "zoom": 1.15}
        else:
            # diagram directives
            if s.get("diagram") == "mitral_valve" and not diagram_drawn:
                marks.append(path_mark(diagram["atrium"], "ink", 8))
                marks.append(path_mark(diagram["ventricle"], "ink", 8))
                marks.append(path_mark(diagram["ring"], "ink", 11))
                marks.append(path_mark(diagram["leaflets_normal"], "red", 9))
                marks.append(text_mark("الأذين الأيسر", 1560, 730, 98, "ink"))
                marks.append(arrow_mark((1150, 765), (1055, 790), "ink", 6, 24))
                marks.append(text_mark("البطين الأيسر", 1560, 1270, 98, "ink"))
                marks.append(arrow_mark((1150, 1305), (1055, 1290), "ink", 6, 24))
                marks.append(text_mark("وريقتان", 430, 1050, 98, "red"))
                marks.append(arrow_mark((470, 1030), (700, 1045), "red", 6, 24))
                diagram_drawn = True
                y = 1520
                focus = {"cx": 800, "cy": 1010, "zoom": 0.95}
            state = s.get("diagramState")
            if state == "stenotic" and diagram_drawn:
                marks.append(path_mark(diagram["leaflets_stenotic"], "red", 12))
                marks.append(path_mark(diagram["flow_restricted"], "green", 9, kind="arrow"))
                marks.append(text_mark("فوهة ضيقة", 430, 880, 98, "red"))
                marks.append(arrow_mark((470, 890), (770, 1030), "red", 6, 24))
                focus = {"cx": 800, "cy": 1000, "zoom": 1.25}
            elif state == "pressure" and diagram_drawn:
                marks.append(path_mark(diagram["atrium_enlarged"], "amber", 6))
                marks.append(path_mark(diagram["pressure_arrow"], "amber", 9, kind="arrow"))
                marks.append(text_mark("ارتفاع الضغط", 430, 700, 98, "amber"))
                marks.append(arrow_mark((470, 700), (640, 740), "amber", 6, 24))
                focus = {"cx": 800, "cy": 800, "zoom": 1.1}
            elif state == "lungs" and diagram_drawn:
                marks.append(arrow_mark((560, 700), (330, 560), "amber", 8, 28))
                marks.append(text_mark("إلى الرئتين", 430, 520, 98, "amber"))
                focus = {"cx": 800, "cy": 1100, "zoom": 0.95}

            # board text lines flow downward; the board surface grows (camera pans)
            for ln in board_lines[:3]:
                em = 108
                w = text_width(ln, em)
                if w > 1380:
                    em = max(72, em * 1380 / w)
                color = "red" if (highlight and highlight in ln) else "ink"
                marks.append(text_mark(ln, 1520, y, em, color))
                y += em * 1.5
            focus = {"cx": 800, "cy": max(y - 300, 300), "zoom": 1.0} if not diagram_drawn or state else focus

        duration_ms = int(len(speech) / 13.5 * 1000)
        align_step(marks, [], duration_ms)
        steps_out.append({
            "index": i,
            "marks": marks,
            "speechText": speech,
            "speechAudio": "",
            "speechDurationMs": duration_ms,
            "wordTimings": [],
            "focus": focus,
        })

    return {
        "boardUuid": "live-" + hashlib.sha256(question.encode()).hexdigest()[:12],
        "question": question,
        "board": {"width": BOARD_W, "height": int(max(BOARD_H, y + 220))},
        "steps": steps_out,
    }


DAILY_NEURON_BUDGET = 9500.0  # Workers AI free tier: 10,000 neurons/day


def _quota_exhausted() -> bool:
    return cf_client.usage_report().get("neurons", 0.0) >= DAILY_NEURON_BUDGET


def build_turn(question: str) -> dict:
    key = hashlib.sha256(("turn:" + question.strip()).encode()).hexdigest()
    if key in _turn_cache:
        hit = dict(_turn_cache[key])
        hit["usage"] = {"neurons": 0.0, "cached": True}
        return hit
    if _quota_exhausted():
        turn = refusal_turn(question)
        turn["refusalReason"] = "daily_quota"
        turn["steps"][0]["speechText"] = "حصة الذكاء المجانية لليوم انتهت، فأوقف الشرح حتى لا أجيب بلا مصدر. عود غدًا أو اسأل عن درس محفوظ."
        turn["steps"][0]["boardText"] = ["انتهت حصة اليوم"]
        return turn
    # Relevance gate: no genuine topic coverage -> instant clean refusal,
    # never generation from nearest-but-foreign chunks.
    rel = sources.assess_relevance(question, k=8)
    if not rel["ok"]:
        turn = refusal_turn(question)
        _turn_cache[key] = turn
        return turn
    chunks = rel["chunks"]
    # Strong model directly: the fast model proved too weak for Arabic
    # medical steps (failed validation, doubled latency). Speed comes
    # from the relevance-filtered context and pre-warmed stroke cache.
    import time as _time
    t0 = _time.time()
    neurons0 = cf_client.usage_report().get("neurons", 0.0)
    gen = generate_steps(question, chunks, strong=True)
    gen_ms = int((_time.time() - t0) * 1000)
    problems = validate_steps(gen, chunks, question)
    if problems:
        ctx = sources.context_text(chunks)
        messages = [
            {"role": "system", "content": GEN_PROMPT},
            {"role": "user", "content": f"سؤال الطالب: {question}\n\nنص المصدر:\n{ctx}\n\n"
                                        f"محاولتك السابقة رُفضت لهذه الأسباب: {'; '.join(problems)}. أعد كتابة JSON ملتزمًا بالمصدر حرفيًا وبموضوع السؤال وحده."},
        ]
        raw = cf_client.chat_text(messages, strong=True, max_tokens=1500, temperature=0.2, cache=False)
        gen = _extract_json(raw)
        problems = validate_steps(gen, chunks, question)
        if problems:
            # last resort: drop unsupported steps (keep title + supported core)
            kept = [gen["steps"][0]]
            for i, s in enumerate(gen["steps"][1:], start=1):
                score = sources.support_score(
                    (s.get("speechText") or "") + " " + " ".join(map(str, s.get("boardText") or [])), chunks)
                if score >= 0.34:
                    kept.append(s)
            candidate = dict(gen, steps=kept)
            if len(kept) >= 5 and not sources.topic_consistency(question, _gen_texts(candidate), chunks):
                gen = candidate
            else:
                # Never ship a mixed-topic turn: refuse cleanly instead.
                turn = refusal_turn(question)
                _turn_cache[key] = turn
                return turn
    t1 = _time.time()
    turn = layout_turn(question, gen)
    turn["timingMs"] = {"generate": gen_ms, "layout": int((_time.time() - t1) * 1000)}
    turn["usage"] = {"neurons": round(cf_client.usage_report().get("neurons", 0.0) - neurons0, 1),
                     "cached": False}
    turn["sourceIds"] = [c["id"] for c in chunks]
    _turn_cache[key] = turn
    return turn

