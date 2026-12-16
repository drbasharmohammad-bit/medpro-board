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

    # Match text units to spoken words sequentially.
    speech_words = [(_norm_word(w.get("word", "")), w) for w in (word_timings or [])]
    si = 0
    for u in units:
        u["win"] = None
        if u["word"]:
            target = _norm_word(u["word"])
            # search forward from si (allow skipping unmatched spoken words)
            for j in range(si, min(len(speech_words), si + 6)):
                if speech_words[j][0] == target:
                    w = speech_words[j][1]
                    u["win"] = (float(w["startMs"]), float(w["endMs"]))
                    si = j + 1
                    break

    total_natural = sum(max(u["natural"], 120.0) for u in units)
    if duration_ms <= 0:
        duration_ms = int(total_natural * 1.15) + 300

    cursor = 0.0
    prev_end_point = None
    for u in units:
        natural = max(u["natural"], 120.0)
        if u["win"]:
            w0, w1 = u["win"]
            start = max(cursor, w0 - 30.0)
            end = w1 + 160.0
            # avoid over-compression: writing may spill past the spoken word
            min_dur = natural * 0.42
            if end - start < min_dur:
                end = start + min_dur
        else:
            start = cursor
            end = start + natural
        # pen lift travel from previous unit end
        first_pt = u["paths"][0][0]
        if prev_end_point is not None:
            d = math.hypot(first_pt[0] - prev_end_point[0], first_pt[1] - prev_end_point[1])
            lift = lift_ms(d, DIAGRAM_MEAN_SPEED)
            if start < cursor + lift:
                shift = (cursor + lift) - start
                start += shift
                end += shift
        # remap unit times into [start, end] preserving profile shape
        t0 = min(p[3] for path in u["paths"] for p in path)
        span = max(end - start, 1.0)
        scale = span / natural if natural > 0 else 1.0
        for path in u["paths"]:
            for p in path:
                p[3] = round(start + (p[3] - t0) * scale, 1)
        last_pt = u["paths"][-1][-1]
        prev_end_point = (last_pt[0], last_pt[1])
        cursor = end + (70.0 if u["word"] else 35.0)

    # If we overran the speech duration, compress globally (keeps sync shape).
    end_max = max(p[3] for u in units for path in u["paths"] for p in path)
    limit = duration_ms - 120.0
    if end_max > limit and end_max > 0:
        f = limit / end_max
        for u in units:
            for path in u["paths"]:
                for p in path:
                    p[3] = round(p[3] * f, 1)

    for mark in marks:
        mark.pop("wordSpans", None)
    return marks
