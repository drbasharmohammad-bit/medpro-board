"""Source retrieval + topic-relevance gate — our references only.

Corpus: structured chunks built by build_corpus.py from our references
(explained banks, Davidson, First Aid, library books). Each chunk carries
subject, topic and disease-template fields rendered as labeled text, so
retrieval hands the model ready-to-answer material.

Retrieval is Arabic-aware (light stemming + IDF-weighted overlap) over
inverted indexes of precomputed stem ids — fast and light enough for the
small gateway instance at ~50k chunks.

Two guards keep the assistant from ever mixing topics:
1. Relevance gate (pre-generation): a question may only be answered when
   its topic terms are covered by the *subject-bearing* text of corpus
   chunks (topic + question/heading stems), anchored to a real topic.
   Incidental co-occurrence of words in a long text is not coverage:
   «نظرية النسبية» must not pass because «نسبة» and «النظر» happen to
   appear in obstetrics prose.
2. Topic consistency (post-generation): generated speech/board text must
   stay on the question's topic and within the retrieved subjects. A
   sentence tying the question's topic to another subject's topic stems
   (e.g. «قصور الدرق … يؤثر على الصمام التاجي») is rejected.
"""
import gzip
import json
import math
import os
import re
from array import array
import gc
import zlib
from collections import Counter, defaultdict

_DIR = os.path.dirname(__file__)
_CORPUS_GZ = os.path.join(_DIR, "corpus.json.gz")
_CORPUS_JSON = os.path.join(_DIR, "corpus.json")

_corpus: list[dict] = []
_vocab: list[str] = []
_vid: dict[str, int] = {}
_postings: dict[int, array] = {}
_gate_postings: dict[int, array] = {}
_idf: dict[int, float] = {}
_subject_topics: dict[str, set[int]] = {}
_subjects: list[str] = []

_STOP = set("في من إلى على أن إن ما لا لم لن هو هي كان كانت يكون تكون هذا هذه ذلك التي الذي مع عن عند بعد قبل بين غير كل أي كما أيضا قد لقد ثم أو أم بل لكن حتى إذا لو".split())

_GENERIC = set(
    "اشرح شرح اذكر عرف تعريف لخص ملخص ماذا كيف لماذا معلومات حول علاج اسباب سبب "
    "اعراض عرض علامات تشخيص مضاعفات اليه دور وظيفه اهم فرق مقارنه حاله مرض "
    "طبيه طبي سؤال جواب مثال امثله نوع انواع مراحل خطوات طريقه متى اين هل "
    "وضح بين قارن ناقش اكتب اعطني اريد بدي ممكن لو سمحت تفصيل اختصار موجز "
    "مفصل مبسط بسيط عربيه عربي انجليزيه لي لنا معنى يعني قصدك".split()
)

_SUFFIXES = ("يات", "ات", "ون", "ين", "ان", "ها", "هم", "هن", "نا", "كم", "كن", "يه", "ه", "ي", "ك")
_VALVES = ("تاج", "ابهر", "اورط", "شرف")


def _norm(text: str) -> str:
    text = re.sub(r"[ً-ٰٟ]", "", text)
    text = text.replace("إ", "ا").replace("أ", "ا").replace("آ", "ا")
    text = text.replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و").replace("ئ", "ي")
    return text


def _stem(tok: str) -> str:
    t = tok
    if t[:3] in ("وال", "بال", "كال", "فال") and len(t) > 5:
        t = t[3:]
    elif t.startswith("ال") and len(t) > 4:
        t = t[2:]
    for suf in _SUFFIXES:
        if t.endswith(suf) and len(t) - len(suf) >= 3:
            t = t[: -len(suf)]
            break
    return t


_WORD_RE = re.compile(r"[A-Za-zء-يٮ-ۓ]{3,}")


def _tokens(text: str) -> set[str]:
    toks = _WORD_RE.findall(_norm(text).lower())
    return {t for t in toks if t not in _STOP}


def _stems(text: str) -> set[str]:
    return {_stem(t) for t in _tokens(text)}


def _stem_list(text: str) -> list[str]:
    toks = _WORD_RE.findall(_norm(text).lower())
    return [_stem(t) for t in toks if t not in _STOP]


_GENERIC_STEMS = {_stem(t) for t in _GENERIC}


def _sid(stem: str) -> int:
    return _vid.get(stem, -1)


def _df_of(sid: int) -> int:
    p = _postings.get(sid)
    return len(p) if p is not None else 0


def _idf_of(sid: int) -> float:
    if sid in _idf:
        return _idf[sid]
    return math.log(len(_corpus) + 1) + 1.0


def _chunk_hook(d: dict):
    # Runs per JSON object during parse: slim chunk dicts immediately so
    # peak memory stays low (fields duplicate the structured text).
    if "s" in d and "text" in d:
        d.pop("fields", None)
        d["s"] = array("i", d["s"])
        d["qs"] = array("i", d.get("qs") or [])
        d["ts"] = tuple(d.get("ts") or [])
        d["tz"] = zlib.compress(d.pop("text").encode("utf-8"), 6)
    return d


def load_corpus() -> list[dict]:
    global _corpus, _vocab, _vid, _postings, _gate_postings, _idf, _subject_topics, _subjects
    if _corpus:
        return _corpus
    jsonl = os.path.join(_DIR, "corpus.jsonl.gz")
    if os.path.exists(jsonl):
        # Streamed line-by-line: parse peak stays near one chunk.
        import sys as _sys
        with gzip.open(jsonl, "rt", encoding="utf-8") as f:
            _vocab = json.loads(f.readline())["vocab"]
            for line in f:
                if not line.strip():
                    continue
                c = json.loads(line)
                c.pop("fields", None)
                c["s"] = array("i", c["s"])
                c["qs"] = array("i", c.get("qs") or [])
                c["ts"] = tuple(c.get("ts") or [])
                # Text kept zlib-compressed: only the <=8 chunks a turn
                # uses are decompressed (512MB free instance budget).
                c["tz"] = zlib.compress(c.pop("text").encode("utf-8"), 6)
                c["subject"] = _sys.intern(c.get("subject") or "")
                c["topic"] = _sys.intern(c.get("topic") or "")
                c["source"] = _sys.intern(c.get("source") or "")
                _corpus.append(c)
    elif os.path.exists(_CORPUS_GZ):
        with gzip.open(_CORPUS_GZ, "rt", encoding="utf-8") as f:
            data = json.load(f, object_hook=_chunk_hook)
        _vocab = data["vocab"]
        _corpus = data["chunks"]
        del data
    else:
        with open(_CORPUS_JSON, encoding="utf-8") as f:
            _corpus = json.load(f)
        _vocab = []
        vmap: dict[str, int] = {}

        def ids(text):
            out = []
            for s in _stems(text):
                if s not in vmap:
                    vmap[s] = len(_vocab)
                    _vocab.append(s)
                out.append(vmap[s])
            return array("i", sorted(out))

        for c in _corpus:
            c["s"] = ids(c["text"] + " " + c.get("topic", ""))
            c["qs"] = ids(c.get("topic", ""))
            c["ts"] = tuple(ids(c.get("topic", "")))
            c["vc"] = [0, 0, 0, 0]
    _vid = {s: i for i, s in enumerate(_vocab)}
    postings: dict[int, array] = {}
    gate_postings: dict[int, array] = {}
    subj_topics: dict[str, set[int]] = defaultdict(set)
    subjects: list[str] = []
    for i, c in enumerate(_corpus):
        for sid in c["s"]:
            p = postings.get(sid)
            if p is None:
                p = postings[sid] = array("i")
            p.append(i)
        for sid in c["qs"]:
            p = gate_postings.get(sid)
            if p is None:
                p = gate_postings[sid] = array("i")
            p.append(i)
        subj = c.get("subject") or ""
        if subj and subj not in subjects:
            subjects.append(subj)
        subj_topics[subj].update(c["ts"])
    _postings = postings
    _gate_postings = gate_postings
    _subject_topics = dict(subj_topics)
    _subjects = subjects
    n = len(_corpus)
    _idf = {sid: math.log((n + 1) / (len(p) + 1)) + 1.0 for sid, p in _postings.items()}
    # Topic-subject spread per stem: distinctive topic stems are those
    # naming few subjects and not corpus-ubiquitous.
    global _topic_spread, _topic_phrases
    _topic_spread = {}
    for tids in _subject_topics.values():
        for t in tids:
            _topic_spread[t] = _topic_spread.get(t, 0) + 1
    seen_phrases = set()
    _topic_phrases = []
    for c in _corpus:
        ts = frozenset(c["ts"])
        if 2 <= len(ts) <= 6:
            key = (c.get("subject"), ts)
            if key not in seen_phrases:
                seen_phrases.add(key)
                _topic_phrases.append(key)
    return _corpus


_topic_spread: dict[int, int] = {}
_topic_phrases: list = []
_RELATIONAL_WORDS = (
    "يؤثر تؤثر أثر تأثير يسبب تسبب سبب يؤدي تؤدي أدى يحدث تحدث حدث ينتج تنتج نتج "
    "يرفع ترفع رفع يخفض تخفض خفض يزيد تزيد زاد ينقص تنقص نقص يرتبط ترتبط يصاحب تصاحب يترافق تترافق"
).split()
_LATIN_OK = {"HBsAg", "HBeAg", "HBV", "DNA", "ECG", "VIP", "CEA", "CRP", "ESR", "MRI", "TSH", "T3", "T4"}


def _distinctive(sid: int) -> bool:
    return _topic_spread.get(sid, 99) <= 6 and _df_of(sid) <= 4000


def topic_terms(query: str) -> set[str]:
    load_corpus()
    out: set[str] = set()
    for s in _stems(query):
        if len(s) >= 5 and s[0] in "وفبل":
            cand = s[1:]
            if cand in _GENERIC_STEMS or _df_of(_sid(cand)) > 0:
                s = cand
        if s not in _GENERIC_STEMS:
            out.add(s)
    return out


def assess_relevance(query: str, k: int = 6) -> dict:
    """Decide whether the corpus genuinely covers the question's topic."""
    corpus = load_corpus()
    terms = topic_terms(query)
    result = {
        "ok": False, "terms": sorted(terms), "matched": [], "foreign": sorted(terms),
        "coverage": 0.0, "best_coverage": 0.0, "gate_coverage": 0.0, "anchor": False,
        "chunks": [], "scope": scope_subjects(),
    }
    if not terms:
        return result
    term_ids = {_sid(t) for t in terms}
    matched_ids = {t for t in term_ids if t >= 0 and _df_of(t) > 0}
    total_w = sum(_idf_of(t) for t in term_ids)
    coverage = sum(_idf_of(t) for t in matched_ids) / total_w if total_w else 0.0
    result.update({
        "matched": sorted(_vocab[t] for t in matched_ids),
        "foreign": sorted(terms - {_vocab[t] for t in matched_ids}),
        "coverage": round(coverage, 3),
    })
    if not matched_ids or coverage < 0.6:
        return result

    # Weighted coverage accumulation over inverted indexes.
    full_acc: dict[int, float] = defaultdict(float)
    gate_acc: dict[int, float] = defaultdict(float)
    for t in matched_ids:
        w = _idf_of(t)
        for i in _postings[t]:
            full_acc[i] += w
        gp = _gate_postings.get(t)
        if gp is not None:
            for i in gp:
                gate_acc[i] += w
    if not gate_acc:
        return result
    gate_best = max(gate_acc.values()) / total_w
    best_cov = max(full_acc.values()) / total_w
    result.update({"best_coverage": round(best_cov, 3), "gate_coverage": round(gate_best, 3)})

    def _score(i: int) -> float:
        c = corpus[i]
        s = full_acc[i] / total_w + 0.15 * len(term_ids & set(c["ts"]))
        if c.get("source") == "topic-digest":
            s += 0.05
        return s

    ranked = sorted(full_acc, key=lambda i: -_score(i))
    # Valve demotion on the head of the ranking only (precomputed counts).
    valve_pos = {v: n for n, v in enumerate(_VALVES)}
    q_valves = {valve_pos[v] for v in _VALVES if _sid(v) in term_ids}
    if q_valves:
        head = ranked[:60]

        def _adj(i: int) -> float:
            vc = corpus[i].get("vc") or [0, 0, 0, 0]
            foreign_n = sum(vc[p] for p in range(4) if p not in q_valves)
            own_n = sum(vc[p] for p in q_valves)
            return _score(i) - (0.25 if foreign_n > own_n else 0.0)

        ranked = sorted(head, key=lambda i: -_adj(i)) + ranked[60:]

    anchor = any(
        (term_ids & set(corpus[i]["ts"])) and gate_acc.get(i, 0.0) / total_w >= 0.6
        for i in ranked[:200]
    )
    result["anchor"] = anchor
    if gate_best >= 0.6 and anchor:
        chunks = []
        per_topic: Counter = Counter()
        for i in ranked:
            if full_acc[i] / total_w < 0.34:
                continue
            c = corpus[i]
            key = (c.get("subject"), c.get("topic"))
            if per_topic[key] >= 3:
                continue
            per_topic[key] += 1
            chunks.append(c)
            if len(chunks) >= k:
                break
        if chunks:
            result["ok"] = True
            result["chunks"] = chunks
    return result


def scope_subjects() -> list[str]:
    load_corpus()
    return list(_subjects)


def scope_summary() -> str:
    subs = scope_subjects()
    core = [s for s in subs if not s.startswith(("دافيدسون", "First Aid"))]
    head = "، ".join(core[:6])
    rest = len(subs) - 6
    return f"{head}، و{rest} مادة ومصدرًا آخر" if rest > 0 else head


def scope_topics() -> list[str]:
    return scope_subjects()


def retrieve(query: str, k: int = 6) -> list[dict]:
    return assess_relevance(query, k=k)["chunks"]


_SOURCE_ORDER = {"damascus-explained": 0, "watani-national": 1, "topic-digest": 2,
                 "davidson-ar": 3, "firstaid": 4, "book": 5}


def context_text(chunks: list[dict], max_chars: int = 7000) -> str:
    """Compact, rich context for Workers AI: retrieval-ranked structured
    chunks (subject/topic/disease-template fields + source id), at most
    two chunks per topic so one topic cannot crowd out the rest."""
    parts = []
    total = 0
    per_topic: Counter = Counter()
    for c in chunks:
        key = (c.get("subject"), c.get("topic"))
        if per_topic[key] >= 2:
            continue
        t = f"[{c['id']}]\n{zlib.decompress(c['tz']).decode('utf-8')}"
        if total + len(t) > max_chars:
            continue
        per_topic[key] += 1
        parts.append(t)
        total += len(t)
    return "\n\n".join(parts)


def support_score(claim: str, chunks: list[dict]) -> float:
    load_corpus()
    ct = _stems(claim)
    if not ct:
        return 1.0
    src: set[int] = set()
    for c in chunks:
        src.update(c["s"])
    hit = sum(1 for s in ct if _sid(s) in src)
    return hit / len(ct)


# ---------------- post-generation topic consistency ----------------

_SENT_SPLIT = re.compile(r"[.؟!؛\n]+")
_CONTEXT_STEMS = {"قلب"}


def topic_consistency(question: str, texts: list[str], chunks: list[dict] | None = None) -> list[str]:
    """Reject generated text that drifts off the question's topic/subjects."""
    problems: list[str] = []
    load_corpus()
    terms = topic_terms(question)
    if not terms:
        return problems
    term_ids = {_sid(t) for t in terms}
    retrieved_subjects = {c.get("subject") for c in (chunks or [])}
    own_topic_ids: set[int] = set(term_ids)
    for s in retrieved_subjects:
        own_topic_ids |= _subject_topics.get(s, set())
    own_topic_ids |= {_sid(s) for s in _CONTEXT_STEMS}
    foreign_by_subject: dict[str, set[int]] = {}
    for subj, tids in _subject_topics.items():
        if subj in retrieved_subjects:
            continue
        f = tids - own_topic_ids
        if f:
            foreign_by_subject[subj] = f

    joined = "\n".join(texts)
    if re.search(r"[一-鿿぀-ヿ가-힯Ḁ-ỿЀ-ӿ԰-֏֐-׿Ͱ-Ͽ]", joined):
        problems.append("foreign script in generated text")
    for w in re.findall(r"[A-Za-z]{4,}", joined):
        if not w.isupper() and w not in _LATIN_OK:
            problems.append("foreign script in generated text")
            break
    gen_counts = Counter(_sid(s) for s in _stem_list(joined))
    valve_ids = {_sid(v) for v in _VALVES} - {-1}
    q_valves = term_ids & valve_ids

    # A foreign phrase only counts as mixing when the retrieved sources
    # do not support it: symptom phrases grounded in the chunks (e.g.
    # ضيق النفس in a mitral lesson) are legitimate medicine.
    src_ids: set[int] = set()
    for c in (chunks or []):
        src_ids.update(c["s"])
    foreign_phrases = []
    for subj, ts in _topic_phrases:
        if subj in retrieved_subjects:
            continue
        fpart = ts - own_topic_ids - src_ids
        if len(fpart) >= 2:
            foreign_phrases.append(fpart)
    relational_ids = {_sid(_stem(_norm(w))) for w in _RELATIONAL_WORDS} - {-1}
    valve_stem = _sid("صمام")
    valve_disease = {_sid(s) for s in ("تضيق", "قصور", "ارتجاع", "تدلي", "توسع")} - {-1}
    for sent in _SENT_SPLIT.split(joined):
        s_ids = {_sid(s) for s in _stem_list(sent)}
        if not (s_ids & term_ids):
            continue
        relational = bool(s_ids & relational_ids)
        if relational:
            # Foreign disease phrase asserted about the question's topic.
            # The matched stems must include a distinctive one: generic
            # heading fragments from books (e.g. «يمكن أن يحدث») are not
            # disease phrases and must not block clean lessons.
            if any(len(s_ids & fp) >= 2 and any(_distinctive(t) for t in (s_ids & fp))
                   for fp in foreign_phrases):
                problems.append("foreign topic linkage in generated text")
                break
            if valve_stem in s_ids and (s_ids & (valve_ids | valve_disease)) and not (s_ids & valve_ids & src_ids):
                problems.append("foreign topic linkage in generated text")
                break
        if q_valves and (s_ids & (valve_ids - q_valves)):
            problems.append("valve confusion in generated text")
            break

    q_hits = sum(gen_counts.get(t, 0) for t in term_ids)
    if q_hits == 0:
        problems.append("question topic absent from generated text")
        return problems
    for subj, fids in foreign_by_subject.items():
        hits = sum(gen_counts.get(t, 0) for t in fids if _distinctive(t) and t not in src_ids)
        if hits > 3 * q_hits and hits >= 6:
            problems.append(f"foreign subject dominance ({subj}: {hits} vs {q_hits})")
            break
    return problems
