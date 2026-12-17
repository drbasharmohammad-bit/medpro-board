#!/usr/bin/env python3
"""Build the structured retrieval corpus for the Med Pro assistant gateway.

Doctor's directive: references must be prepared in a machine-readable
structured form (subject, topic/disease, disease-template fields) so the
assistant retrieves and answers directly without re-authoring.

Sources (read-only; app content is frozen and never modified):
  1. Damascus explained bank (dawrat_jami3at/damascus) — Q&A + why_correct
     + why_wrong + zubda, tagged by subject and topic.
  2. National bank (questions/) — Q&A + explanation + zubda (deduped).
  3. Topic digests: per-topic aggregated zubda (exam points) chunks.
  4. Davidson Arabic course units — heading/paragraph chunks.
  5. First Aid units — referenceMd sections.
  6. Library books (MarkItDown markdown in /tmp/books_md) — heading chunks.

Chunk schema:
  {id, subject, topic, source, fields{...}, text, s:[stem ids], ts:[topic stem ids]}
Top level: {"vocab": [stem, ...], "chunks": [...]}

`text` is the structured rendering the model reads: labeled lines
(المادة/الموضوع/السؤال/الإجابة الصحيحة/التعليل والآلية/استبعاد الخيارات/الزبدة).
Stemming is imported from sources.py so build-time and run-time agree.
"""
import glob
import gzip
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sources  # noqa: E402  (stemming/tokenization only; corpus not loaded)

V1 = os.path.expanduser("~/workspace/watani-content/public/v1")
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "corpus.jsonl.gz")
BOOKS_MD = "/tmp/books_md"

MAX_TEXT = 1700
chunks: list[dict] = []
seen_q: set[str] = set()
stats = Counter()


def qkey(stem_text: str, correct_text: str) -> str:
    h = hashlib.sha256()
    h.update(re.sub(r"\s+", " ", sources._norm(stem_text)).strip().encode())
    h.update(b"|")
    h.update(re.sub(r"\s+", " ", sources._norm(correct_text)).strip().encode())
    return h.hexdigest()[:16]


def correct_text(q: dict) -> str:
    opts = q.get("options") or []
    labels = q.get("optionLabels") or []
    corr = q.get("correct")
    idxs = q.get("correctIndices")
    if idxs:
        return "؛ ".join(opts[i] for i in idxs if 0 <= i < len(opts))
    if corr and labels and corr in labels:
        return opts[labels.index(corr)]
    return ""


def add_chunk(cid, subject, topic, source, fields, text):
    text = text.strip()
    if len(text) < 40:
        return
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT].rsplit(" ", 1)[0]
    chunks.append({
        "id": cid, "subject": subject, "topic": topic, "source": source,
        "fields": fields, "text": text,
    })
    stats[source] += 1


def structured_qa(subject, topic, q, source, cid):
    stem = (q.get("text") or "").strip()
    if not stem:
        return
    corr = correct_text(q)
    mech = (q.get("why_correct") or q.get("explanation") or "").strip()
    zubda = (q.get("zubda") or "").strip()
    if not mech and not zubda:
        return  # unexplained questions carry no teaching content
    key = qkey(stem, corr)
    if key in seen_q:
        stats["deduped"] += 1
        return
    seen_q.add(key)
    fields = {"question": stem}
    lines = [f"المادة: {subject}", f"الموضوع: {topic}", f"السؤال: {stem}"]
    if corr:
        fields["correct_answer"] = corr
        lines.append(f"الإجابة الصحيحة: {corr}")
    if mech:
        fields["mechanism"] = mech
        lines.append(f"التعليل والآلية: {mech}")
    ww = q.get("why_wrong") or {}
    if isinstance(ww, dict) and ww:
        dist = " ".join(f"({k}) {v}" for k, v in ww.items() if v)
        if dist:
            fields["distractors"] = dist[:600]
            lines.append(f"استبعاد الخيارات: {dist[:600]}")
    if zubda:
        fields["exam_points"] = zubda
        lines.append(f"الزبدة (نقطة امتحانية): {zubda}")
    add_chunk(cid, subject, topic, source, fields, "\n".join(lines))
    return zubda


# ---------- 1+2: explained banks ----------
topic_zubda: dict[tuple, list[str]] = defaultdict(list)


def build_bank(path_glob, source, id_prefix):
    for path in sorted(glob.glob(path_glob)):
        d = json.load(open(path, encoding="utf-8"))
        subject = d.get("subject_name") or d.get("subject_id") or os.path.basename(path)[:-5]
        for t in d.get("topics") or []:
            topic = (t.get("name") or "").strip()
            if not topic:
                continue
            for q in t.get("questions") or []:
                cid = f"{id_prefix}:{subject}:{topic}:{q.get('id')}"
                z = structured_qa(subject, topic, q, source, cid)
                if z and z not in topic_zubda[(subject, topic)]:
                    topic_zubda[(subject, topic)].append(z)


build_bank(os.path.join(V1, "dawrat_jami3at/damascus/*.json"),
           "damascus-explained", "dm")
build_bank(os.path.join(V1, "questions/*.json"),
           "watani-national", "nat")

# ---------- 3: topic digests (exam points) ----------
for (subject, topic), zs in sorted(topic_zubda.items()):
    buf, part = [], 1
    def flush(buf, part):
        if not buf:
            return
        text = (f"المادة: {subject}\nالموضوع: {topic}\n"
                f"نقاط امتحانية مجمعة (الزبدة):\n" + "\n".join(f"- {z}" for z in buf))
        add_chunk(f"digest:{subject}:{topic}:{part}", subject, topic,
                  "topic-digest", {"exam_points": buf}, text)
    size = 0
    for z in zs:
        if size + len(z) > 1500 and buf:
            flush(buf, part)
            part += 1
            buf, size = [], 0
        buf.append(z)
        size += len(z)
    flush(buf, part)

# ---------- 4: Davidson Arabic ----------
for path in sorted(glob.glob(os.path.join(V1, "davidson/ar/units/*.json"))):
    u = json.load(open(path, encoding="utf-8"))
    chapter = u.get("chapterTitle") or "دافيدسون"
    subject = f"دافيدسون — {chapter}"
    heading, paras = "", []

    def flush_dav():
        if not paras:
            return
        body = " ".join(paras)
        topic = (heading or chapter)[:90]
        text = (f"المادة: {subject}\nالموضوع: {topic}\nالنص: {body}")
        add_chunk(f"davidson:{u.get('id')}:{abs(hash(topic)) % 99999}",
                  subject, topic, "davidson-ar",
                  {"heading": topic, "body": body[:1200]}, text)

    for b in u.get("blocks") or []:
        if b.get("type") == "heading":
            flush_dav()
            heading, paras = (b.get("text") or "").strip(), []
        elif b.get("type") == "paragraph" and b.get("text"):
            paras.append(b["text"].strip())
            if sum(len(p) for p in paras) > 1400:
                flush_dav()
                paras = []
    flush_dav()

# ---------- 5: First Aid ----------
for path in sorted(glob.glob(os.path.join(V1, "firstaid/units1/*.json"))):
    u = json.load(open(path, encoding="utf-8"))
    unit = u.get("unit") or {}
    subject = unit.get("sectionAr") or "First Aid"
    title = unit.get("titleAr") or unit.get("id") or ""
    md = u.get("referenceMd") or ""
    sections = re.split(r"\n##\s+", md)
    for i, sec in enumerate(sections):
        sec = sec.strip()
        if len(sec) < 80:
            continue
        head = sec.split("\n", 1)[0].strip().lstrip("# ").strip()
        body = re.sub(r"\*\*|__|`", "", sec)
        topic = f"{title} — {head}" if head and i else title
        text = (f"المادة: First Aid — {subject}\nالموضوع: {topic}\nالنص: {body}")
        add_chunk(f"firstaid:{unit.get('id')}:{i}", f"First Aid — {subject}",
                  topic, "firstaid", {"heading": head, "body": body[:1200]}, text)

# ---------- 6: library books (MarkItDown markdown) ----------
BOOK_SUBJECT = {
    "القلب": "أمراض القلب", "الأطفال": "الأطفال", "الغدد": "الغدد الصم",
    "الطوارئ": "طب الطوارئ", "الهضمي": "أمراض الجهاز الهضمي والكبد",
    "الدم": "أمراض الدم والأورام", "الإنتانية": "الأمراض الإنتانية",
    "الرئوية": "الأمراض الرئوية والعناية الحرجة", "العصبية": "الأمراض العصبية",
    "العضلية": "الأمراض العضلية الهيكلية والروماتيزمية",
    "الكلوية": "الأمراض الكلوية والبولية", "النفسية": "الأمراض النفسية",
    "الجراحة": "الجراحة والتخدير", "السلوكية": "العلوم السلوكية",
    "النسائية": "النسائية والتوليد", "الوبائيات": "الوبائيات والإحصاء",
    "ليلة_الامتحان": "مراجعة ليلة الامتحان",
}


def book_subject(name: str) -> str:
    for k, v in BOOK_SUBJECT.items():
        if k in name:
            return v
    return "كتب المكتبة"


for path in sorted(glob.glob(os.path.join(BOOKS_MD, "*.md"))):
    name = os.path.basename(path)[:-3]
    subject = book_subject(name)
    md = open(path, encoding="utf-8", errors="ignore").read()
    parts = re.split(r"\n#{1,3}\s+", md)
    for i, part in enumerate(parts):
        part = re.sub(r"\n{3,}", "\n\n", part).strip()
        if len(part) < 120:
            continue
        head = part.split("\n", 1)[0].strip()[:80]
        # split long sections into ~1500-char windows on paragraph bounds
        paras = [p.strip() for p in part.split("\n\n") if len(p.strip()) > 30]
        buf = ""
        w = 0
        for p in paras:
            if len(buf) + len(p) > 1500 and buf:
                text = (f"المادة: {subject}\nالموضوع: {head}\nالنص: {buf}")
                add_chunk(f"book:{name}:{i}:{w}", subject, head, "book",
                          {"heading": head, "body": buf[:1200]}, text)
                w += 1
                buf = ""
            buf += (" " if buf else "") + p
        if len(buf) > 120:
            text = (f"المادة: {subject}\nالموضوع: {head}\nالنص: {buf}")
            add_chunk(f"book:{name}:{i}:{w}", subject, head, "book",
                      {"heading": head, "body": buf[:1200]}, text)

# ---------- vocab + stem ids ----------
vocab: list[str] = []
vid: dict[str, int] = {}


def stem_ids(text: str) -> list[int]:
    out = []
    for s in sources._stems(text):
        if s not in vid:
            vid[s] = len(vocab)
            vocab.append(s)
        out.append(vid[s])
    return sorted(out)


VALVES = ["تاج", "ابهر", "اورط", "شرف"]
for c in chunks:
    c["s"] = stem_ids(c["text"] + " " + c.get("topic", ""))
    f = c.get("fields") or {}
    # Topic stems must come from short topic names only: long course
    # headings would pollute topic vocabulary with ordinary words.
    topic_short = " ".join((c.get("topic") or "").split()[:8])
    c["ts"] = stem_ids(topic_short)
    gate_src = topic_short + " " + " ".join((f.get("question") or f.get("heading") or "").split()[:14])
    c["qs"] = stem_ids(gate_src)
    counts = Counter(sources._stem_list(c["text"]))
    c["vc"] = [counts.get(v, 0) for v in VALVES]

with gzip.open(OUT, "wt", encoding="utf-8") as f:
    f.write(json.dumps({"vocab": vocab}, ensure_ascii=False) + "\n")
    for c in chunks:
        f.write(json.dumps(c, ensure_ascii=False) + "\n")

print(f"chunks: {len(chunks)}  vocab: {len(vocab)}  size: {os.path.getsize(OUT)/1e6:.1f}MB gz")
for k, v in sorted(stats.items()):
    print(f"  {k}: {v}")
subj = Counter(c["subject"] for c in chunks)
print(f"subjects: {len(subj)}")
for k, v in subj.most_common():
    print(f"  {k}: {v}")
sample = next(c for c in chunks if "درق" in c["topic"] and c["source"] == "damascus-explained")
print("\nSAMPLE CHUNK:\n", json.dumps(sample, ensure_ascii=False)[:1600])
