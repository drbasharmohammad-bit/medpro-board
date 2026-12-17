#!/usr/bin/env python3
"""Ink timing: human pen dynamics for diagram paths + speech alignment.

Text strokes arrive from strokes_v2 with per-point [x, y, w, t] (t = ms from
word start). Diagram/rule/arrow paths arrive as plain polylines and get the
same dynamics treatment here (geometry untouched: resample + timing/width
only). align_step then bakes absolute step-relative times into every point,
mapping text words onto their spoken word windows so the pen writes the word
as it is spoken (their board's speech-synced ink), with diagram strokes
filling the remaining time in authored order.
"""
import math
import re

from strokes_v2 import curvature_profile, lift_ms, resample_uniform, smoothstep01

DIAGRAM_MEAN_SPEED = 430.0  # board units / s for diagram drawing


def dynamics_for_path(pts, thickness, mean_speed=DIAGRAM_MEAN_SPEED):
    """Plain polyline -> [x, y, w, t] points with pen dynamics. Shape preserved."""
    pts = resample_uniform([(float(x), float(y)) for x, y in pts], 6.0)
    n = len(pts)
    if n < 2:
        return [[pts[0][0], pts[0][1], thickness, 0.0]] if pts else []
    ds = math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]) or 1.0
    total_len = ds * (n - 1)
    kap = curvature_profile(pts)
    k0 = 0.004
    raw = [(k + k0) ** (-1.0 / 3.0) for k in kap]
    mean_raw = sum(raw) / n
    v = [mean_speed * r / mean_raw for r in raw]
    v = [max(0.3 * mean_speed, min(2.2 * mean_speed, x)) for x in v]
    for i in range(n):
        s_frac = (i * ds) / total_len if total_len > 0 else 0.0
        ease_in = 0.25 + 0.75 * smoothstep01(s_frac / 0.12)
        ease_out = 0.3 + 0.7 * smoothstep01((1.0 - s_frac) / 0.12)
        v[i] *= min(ease_in, ease_out)
    accel = 9.0 * mean_speed
    for i in range(1, n):
        vmax = math.sqrt(v[i - 1] ** 2 + 2 * accel * ds)
        if v[i] > vmax:
            v[i] = vmax
    for i in range(n - 2, -1, -1):
        vmax = math.sqrt(v[i + 1] ** 2 + 2 * accel * ds)
        if v[i] > vmax:
            v[i] = vmax
    times = [0.0]
    for i in range(1, n):
        times.append(times[-1] + ds / max(0.5 * (v[i - 1] + v[i]), 1e-6) * 1000.0)
    out = []
    for i in range(n):
        s_frac = (i * ds) / total_len if total_len > 0 else 0.0
        speed_factor = max(0.7, min(1.22, 1.12 - 0.34 * (v[i] / mean_speed)))
        taper_in = 0.35 + 0.65 * smoothstep01(s_frac / 0.08)
        taper_out = 0.4 + 0.6 * smoothstep01((1.0 - s_frac) / 0.08)
        w = thickness * speed_factor * min(taper_in, taper_out)
        out.append([round(pts[i][0], 1), round(pts[i][1], 1), round(w, 1), round(times[i], 1)])
    return out


_DIAC = re.compile(r"[ً-ٰٟـ]")


def _norm_word(w: str) -> str:
    w = _DIAC.sub("", w or "")
    return re.sub(r"[^\w\u0621-\u064A]", "", w).strip()


def _word_variants(w: str):
    """Match variants: bare, without leading ال, without leading و."""
    base = _norm_word(w)
    out = {base}
    if base.startswith("ال") and len(base) > 3:
        out.add(base[2:])
    if base.startswith("و") and len(base) > 3:
        out.add(base[1:])
        if base[1:].startswith("ال") and len(base) > 5:
            out.add(base[3:])
    return out


def _unit_natural_ms(paths):
    ts = [p[3] for path in paths for p in path if len(p) >= 4]
    return (max(ts) - min(ts)) if ts else 0.0


def align_step(marks, word_timings, duration_ms):
    """Bake absolute step-relative times into all mark points (in place).

    marks: list of mark dicts with "paths" of [x,y,w,t] points (t relative to
    each unit's own start). Text marks carry "wordSpans":
    [{word, pathStart, pathEnd}] indexing into the mark's paths.
    word_timings: [{word, startMs, endMs}] from the voice (may be empty).
    duration_ms: step speech duration (0 = estimate from ink).
    """
    # Build units in authored order.
    units = []  # {paths: [path,...], word: str|None, natural: ms}
    for mark in marks:
        paths = mark.get("paths") or []
        spans = mark.get("wordSpans")
        if spans:
            for sp in spans:
                upaths = paths[sp["pathStart"]:sp["pathEnd"]]
                if upaths:
                    units.append({"paths": upaths, "word": sp["word"],
                                  "natural": _unit_natural_ms(upaths)})
        else:
            for p in paths:
                if p:
                    units.append({"paths": [p], "word": None,
                                  "natural": _unit_natural_ms([p])})
    if not units:
        return marks

    # Match text units to spoken words sequentially (anchors).
    speech_words = [(w, _word_variants(w.get("word", ""))) for w in (word_timings or [])]
    si = 0
    for u in units:
        u["win"] = None
        if u["word"]:
            variants = _word_variants(u["word"])
            for j in range(si, min(len(speech_words), si + 6)):
                if variants & speech_words[j][1]:
                    w = speech_words[j][0]
                    u["win"] = (float(w["startMs"]), float(w["endMs"]))
                    si = j + 1
                    break

    total_natural = sum(max(u["natural"], 120.0) for u in units)
    if duration_ms <= 0:
        duration_ms = int(total_natural * 1.15) + 300
    limit = duration_ms - 100.0

    # Anchors pin matched words to their spoken windows. Unmatched units
    # share the gaps between anchors proportionally to natural duration
    # (compressed as needed) so word-sync never drifts.
    anchors = [(i, u) for i, u in enumerate(units) if u["win"]]
    starts = {}
    ends = {}
    for k, (i, u) in enumerate(anchors):
        w0, w1 = u["win"]
        start = max(0.0, w0 - 30.0)
        natural = max(u["natural"], 120.0)
        # Natural teaching pace first: ink may run past the spoken word
        # (the teacher keeps writing a beat), compressed at most ~1.5x
        # and stretched at most 1.2x relative to its recorded rhythm.
        window = (w1 + 140.0) - start
        dur = min(max(natural, window * 0.85), natural * 1.2)
        dur = max(dur, natural * 0.62)
        end = start + dur
        if k + 1 < len(anchors):
            next_start = max(0.0, anchors[k + 1][1]["win"][0] - 30.0)
            end = min(end, next_start - 40.0)
            end = max(end, start + min(150.0, natural * 0.62))
        starts[i] = start
        ends[i] = end

    def fill_gap(idxs, gap_start, gap_end):
        if not idxs:
            return
        gap_end = max(gap_end, gap_start + 60.0 * len(idxs))
        naturals = [max(units[i]["natural"], 120.0) for i in idxs]
        total = sum(naturals)
        cursor = gap_start
        for n_i, i in enumerate(idxs):
            share = (gap_end - gap_start) * (naturals[n_i] / total)
            starts[i] = cursor
            ends[i] = cursor + share
            cursor += share

    if anchors:
        first_i = anchors[0][0]
        fill_gap(list(range(0, first_i)), 0.0, starts[first_i] - 30.0)
        for k in range(len(anchors)):
            i = anchors[k][0]
            nxt = anchors[k + 1][0] if k + 1 < len(anchors) else len(units)
            gap_idxs = list(range(i + 1, nxt))
            if k + 1 < len(anchors):
                fill_gap(gap_idxs, ends[i] + 30.0, starts[nxt] - 30.0)
            else:
                # tail: natural pace; the step duration grows to fit the
                # ink (layout_turn extends speechDurationMs to ink end).
                need = sum(max(units[j]["natural"], 120.0) for j in gap_idxs)
                fill_gap(gap_idxs, ends[i] + 30.0, ends[i] + 30.0 + need)
    else:
        fill_gap(list(range(len(units))), 0.0, total_natural)

    # Bake times (profile shape preserved per unit). Lift travel is absorbed
    # into each unit's window start so anchors hold.
    prev_end_point = None
    prev_end = 0.0
    for i, u in enumerate(units):
        start = starts.get(i, prev_end)
        end = max(ends.get(i, start + 150.0), start + 60.0)
        first_pt = u["paths"][0][0]
        if prev_end_point is not None:
            d = math.hypot(first_pt[0] - prev_end_point[0], first_pt[1] - prev_end_point[1])
            lift = lift_ms(d, DIAGRAM_MEAN_SPEED)
            if start < prev_end + lift and not u["win"]:
                start = prev_end + lift
                end = max(end, start + 60.0)
        natural = max(u["natural"], 120.0)
        t0 = min(p[3] for path in u["paths"] for p in path)
        # Speed cap: never rush the pen past ~1.6x its recorded rhythm.
        scale = max(0.62, min(1.3, (end - start) / natural))
        end = start + natural * scale
        for path in u["paths"]:
            for p in path:
                p[3] = round(start + (p[3] - t0) * scale, 1)
        last_pt = u["paths"][-1][-1]
        prev_end_point = (last_pt[0], last_pt[1])
        prev_end = end

    for mark in marks:
        mark.pop("wordSpans", None)
    return marks
