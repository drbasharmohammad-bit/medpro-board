"""Source retrieval — our references only (bank explanations + Davidson course).

Retrieval is Arabic-aware token overlap over the bundled corpus; every
generated answer/step must be grounded in retrieved chunks (validator in
board_gen enforces support before anything reaches the student).
"""
import json
import os
import re

_CORPUS_PATH = os.path.join(os.path.dirname(__file__), "corpus.json")
_corpus: list[dict] = []

_STOP = set("في من إلى على أن إن ما لا لم لن هو هي كان كانت يكون تكون هذا هذه ذلك التي الذي مع عن عند بعد قبل بين غير كل أي كما أيضا قد لقد ثم أو أم بل لكن حتى إذا لو".split())


def _norm(text: str) -> str:
    text = re.sub(r"[ً-ٰٟ]", "", text)  # strip diacritics
    text = text.replace("إ", "ا").replace("أ", "ا").replace("آ", "ا")
    text = text.replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و").replace("ئ", "ي")
    return text


def _tokens(text: str) -> set[str]:
    toks = re.findall(r"[؀-ۿa-zA-Z]{3,}", _norm(text).lower())
    return {t for t in toks if t not in _STOP}


def load_corpus() -> list[dict]:
    global _corpus
    if not _corpus:
        with open(_CORPUS_PATH, encoding="utf-8") as f:
            _corpus = json.load(f)
        for c in _corpus:
            c["_tokens"] = _tokens(c["text"] + " " + c.get("topic", ""))
    return _corpus


def retrieve(query: str, k: int = 5) -> list[dict]:
    corpus = load_corpus()
    q = _tokens(query)
    if not q:
        return corpus[:k]
    scored = []
    for c in corpus:
        overlap = len(q & c["_tokens"])
        topic_overlap = len(q & _tokens(c.get("topic", "")))
        score = overlap * 2 + topic_overlap
        if score:
            scored.append((score, c))
    scored.sort(key=lambda x: -x[0])
    # balanced mix: cap reference-course (English) chunks at 3 so Arabic bank
    # explanations keep representation, and vice versa
    top: list[dict] = []
    davidson_count = 0
    for _, c in scored:
        if c["id"].startswith("davidson:"):
            if davidson_count >= 3:
                continue
            davidson_count += 1
        top.append(c)
        if len(top) >= k + 2:
            break
    return top


def context_text(chunks: list[dict], max_chars: int = 6000) -> str:
    parts = []
    total = 0
    for c in chunks:
        t = f"[{c['id']}] {c['text']}"
        if total + len(t) > max_chars:
            break
        parts.append(t)
        total += len(t)
    return "\n\n".join(parts)


def support_score(claim: str, chunks: list[dict]) -> float:
    """Fraction of claim content tokens present in retrieved sources."""
    ct = _tokens(claim)
    if not ct:
        return 1.0
    src: set[str] = set()
    for c in chunks:
        src |= c["_tokens"]
    return len(ct & src) / len(ct)
