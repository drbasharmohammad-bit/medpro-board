"""Source retrieval + topic-relevance gate — our references only.

Retrieval is Arabic-aware (light stemming + IDF-weighted overlap) over the
bundled corpus. Two guards keep the assistant from ever mixing topics:

1. Relevance gate (pre-generation): a question may only be answered when
   its *topic terms* are genuinely covered by the corpus — weighted by
   term rarity, anchored to a real corpus topic. A shared generic word
   (e.g. «قصور») is not enough: «قصور الدرق» must not retrieve cardiac
   chunks just because «قصور» appears in them.
2. Topic consistency (post-generation): generated speech/board text must
   stay on the question's topic. A sentence that ties a foreign question
   term to a corpus topic (e.g. «قصور الدرق … يؤثر على الصمام التاجي»)
   is rejected, as is text where foreign topic terms dominate and the
   question's own terms are absent.
"""
import json
import math
import os
import re
from collections import Counter

_CORPUS_PATH = os.path.join(os.path.dirname(__file__), "corpus.json")
_corpus: list[dict] = []
_df: Counter = Counter()
_idf: dict[str, float] = {}

_STOP = set("في من إلى على أن إن ما لا لم لن هو هي كان كانت يكون تكون هذا هذه ذلك التي الذي مع عن عند بعد قبل بين غير كل أي كما أيضا قد لقد ثم أو أم بل لكن حتى إذا لو".split())

# Instruction / aspect words: they frame a question but are not its topic.
_GENERIC = set(
    "اشرح شرح اذكر عرف تعريف لخص ملخص ماذا كيف لماذا معلومات حول علاج اسباب سبب "
    "اعراض عرض علامات تشخيص مضاعفات اليه دور وظيفه اهم فرق مقارنه حاله مرض "
    "طبيه طبي سؤال جواب مثال امثله نوع انواع مراحل خطوات طريقه متى اين هل "
    "وضح بين قارن ناقش اكتب اعطني اريد بدي ممكن لو سمحت تفصيل اختصار موجز "
    "مفصل مبسط بسيط عربيه عربي انجليزيه لي لنا معنى يعني قصدك".split()
)

_SUFFIXES = ("يات", "ات", "ون", "ين", "ان", "ها", "هم", "هن", "نا", "كم", "كن", "يه", "ه", "ي", "ك")


def _norm(text: str) -> str:
    text = re.sub(r"[ً-ٰٟ]", "", text)  # strip diacritics
    text = text.replace("إ", "ا").replace("أ", "ا").replace("آ", "ا")
    text = text.replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و").replace("ئ", "ي")
    return text


def _stem(tok: str) -> str:
    """Light Arabic stem: strip definite article + common suffixes."""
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


def load_corpus() -> list[dict]:
    global _corpus, _df, _idf
    if not _corpus:
        with open(_CORPUS_PATH, encoding="utf-8") as f:
            _corpus = json.load(f)
        for c in _corpus:
            c["_tokens"] = _tokens(c["text"] + " " + c.get("topic", ""))
            c["_stems"] = _stems(c["text"] + " " + c.get("topic", ""))
            c["_topic_stems"] = _stems(c.get("topic", ""))
        _df = Counter()
        for c in _corpus:
            for s in c["_stems"]:
                _df[s] += 1
        n = len(_corpus)
        _idf = {s: math.log((n + 1) / (d + 1)) + 1.0 for s, d in _df.items()}
    return _corpus


def _idf_of(stem: str) -> float:
    load_corpus()
    if stem in _idf:
        return _idf[stem]
    return math.log(len(_corpus) + 1) + 1.0  # unseen term: maximally distinctive


def topic_terms(query: str) -> set[str]:
    """The question's subject terms (stems), instruction/aspect words removed."""
    load_corpus()
    out: set[str] = set()
    for s in _stems(query):
        # Attached conjunction/preposition (وقصور، باختصار): canonicalize
        # only when the stripped form is a known corpus/generic stem, so
        # real و-initial words (وريقة، وذمة) are never mangled.
        if len(s) >= 5 and s[0] in "وفبل":
            cand = s[1:]
            if cand in _GENERIC_STEMS or _df.get(cand, 0) > 0:
                s = cand
        if s not in _GENERIC_STEMS:
            out.add(s)
    return out


def _chunk_coverage(terms: set[str], chunk: dict) -> float:
    total = sum(_idf_of(t) for t in terms)
    if total <= 0:
        return 0.0
    got = sum(_idf_of(t) for t in terms if t in chunk["_stems"])
    return got / total


def assess_relevance(query: str, k: int = 5) -> dict:
    """Decide whether the corpus genuinely covers the question's topic.

    Returns ok=True only when the question's topic terms are covered
    (IDF-weighted) and anchored to a real corpus topic. Otherwise the
    caller must refuse cleanly instead of generating.
    """
    corpus = load_corpus()
    terms = topic_terms(query)
    result = {
        "ok": False,
        "terms": sorted(terms),
        "matched": [],
        "foreign": sorted(terms),
        "coverage": 0.0,
        "best_coverage": 0.0,
        "anchor": False,
        "chunks": [],
        "scope": scope_topics(),
    }
    if not terms:
        return result
    matched = {t for t in terms if _df.get(t, 0) > 0}
    foreign = terms - matched
    total_w = sum(_idf_of(t) for t in terms)
    coverage = sum(_idf_of(t) for t in matched) / total_w if total_w else 0.0
    def _score(c: dict) -> float:
        s = _chunk_coverage(terms, c) + 0.15 * len(terms & c["_topic_stems"])
        # A chunk dominated by a different valve than the question's is
        # a confusion risk (aortic text for a mitral question): demote it.
        valve_stems = {"تاج", "ابهر", "اورط", "شرف"}
        q_valves = terms & valve_stems
        if q_valves:
            counts = Counter(_stem_list(c["text"]))
            foreign_n = sum(counts.get(v, 0) for v in valve_stems - q_valves)
            own_n = sum(counts.get(v, 0) for v in q_valves)
            if foreign_n > own_n:
                s -= 0.25
        return s

    scored = sorted(corpus, key=lambda c: -_score(c))
    best_cov = _chunk_coverage(terms, scored[0]) if scored else 0.0
    # Anchor: a chunk whose declared topic matches the question and which
    # itself covers the question well, or any chunk covering it almost
    # fully (covers English questions matching Davidson text directly).
    anchor = any(
        (terms & c["_topic_stems"]) and _chunk_coverage(terms, c) >= 0.5
        for c in corpus
    ) or best_cov >= 0.8
    result.update({
        "matched": sorted(matched),
        "foreign": sorted(foreign),
        "coverage": round(coverage, 3),
        "best_coverage": round(best_cov, 3),
        "anchor": anchor,
    })
    if coverage >= 0.6 and best_cov >= 0.5 and anchor:
        chunks = []
        davidson_count = 0
        for c in scored:
            if _chunk_coverage(terms, c) < 0.34:
                continue
            if c["id"].startswith("davidson:"):
                if davidson_count >= 3:
                    continue
                davidson_count += 1
            chunks.append(c)
            if len(chunks) >= k:
                break
        if chunks:
            result["ok"] = True
            result["chunks"] = chunks
    return result


def scope_topics() -> list[str]:
    corpus = load_corpus()
    seen: list[str] = []
    for c in corpus:
        t = (c.get("topic") or "").strip()
        if t and t not in seen:
            seen.append(t)
    return seen


def retrieve(query: str, k: int = 5) -> list[dict]:
    """Relevant chunks only; empty when the topic is outside the corpus."""
    return assess_relevance(query, k=k)["chunks"]


def context_text(chunks: list[dict], max_chars: int = 4500) -> str:
    # Arabic source chunks first: the model grounds Arabic answers in
    # Arabic text far more reliably than in English course text.
    ordered = sorted(chunks, key=lambda c: 1 if c["id"].startswith("davidson:") else 0)
    parts = []
    total = 0
    for c in ordered:
        t = f"[{c['id']}] {c['text']}"
        if total + len(t) > max_chars:
            break
        parts.append(t)
        total += len(t)
    return "\n\n".join(parts)


def support_score(claim: str, chunks: list[dict]) -> float:
    """Fraction of claim content stems present in retrieved sources."""
    ct = _stems(claim)
    if not ct:
        return 1.0
    src: set[str] = set()
    for c in chunks:
        src |= c["_stems"]
    return len(ct & src) / len(ct)


# ---------------- post-generation topic consistency ----------------

_SENT_SPLIT = re.compile(r"[.؟!؛\n]+")
# Organ-context stems that may legitimately appear around any cardiac topic.
_CONTEXT_STEMS = {"قلب"}


def _foreign_topic_stems(terms: set[str]) -> set[str]:
    corpus = load_corpus()
    foreign: set[str] = set()
    for c in corpus:
        foreign |= c["_topic_stems"]
    return foreign - terms - _CONTEXT_STEMS


def topic_consistency(question: str, texts: list[str]) -> list[str]:
    """Reject generated text that drifts off the question's topic.

    Checks speech and board text alike:
    - foreign linkage: a sentence tying a question term that is foreign
      to the corpus (e.g. «الدرق») to a corpus topic («الصمام التاجي»);
    - anchor absence: none of the question's topic terms appears at all;
    - foreign dominance: foreign topic terms swamp the question's terms.
    """
    problems: list[str] = []
    terms = topic_terms(question)
    if not terms:
        return problems
    load_corpus()
    foreign_q = {t for t in terms if _df.get(t, 0) == 0}
    foreign_topics = _foreign_topic_stems(terms)
    joined = "\n".join(texts)
    if re.search(r"[一-鿿぀-ヿ가-힯Ḁ-ỿ]", joined):
        problems.append("foreign script in generated text")
    gen_stems = _stem_list(joined)
    gen_counts = Counter(gen_stems)

    for sent in _SENT_SPLIT.split(joined):
        s_stems = set(_stem_list(sent))
        if foreign_q and (s_stems & foreign_q) and (s_stems & foreign_topics):
            problems.append("foreign topic linkage in generated text")
            break
        # Valve confusion: a sentence tying the question's valve to a
        # different valve (e.g. mitral «also known as aortic») is mixing.
        valve_stems = {"تاج", "ابهر", "اورط", "شرف"}
        q_valves = terms & valve_stems
        if q_valves and (s_stems & q_valves) and (s_stems & (valve_stems - q_valves)):
            problems.append("valve confusion in generated text")
            break

    q_hits = sum(gen_counts.get(t, 0) for t in terms)
    if q_hits == 0:
        problems.append("question topic absent from generated text")
        return problems
    foreign_hits = sum(gen_counts.get(t, 0) for t in foreign_topics)
    if foreign_hits > 4 * q_hits:
        problems.append(f"foreign topic dominance ({foreign_hits} vs {q_hits})")
    return problems
