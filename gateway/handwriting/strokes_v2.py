#!/usr/bin/env python3
"""Arabic handwriting strokes v2 — human pen dynamics on the Knowunity method.

Method (theirs): font glyph paths drawn as ink strokes. What makes it read as
a human hand (their board: points carry velocity + timestamp + taper between
minWidth/maxWidth) is the dynamics, which v1 lacked:

- Per-point width from the glyph itself (distance transform = the font's real
  thick/thin ductus), modulated by pen speed, with touchdown/liftoff taper.
- Speed profile from the two-thirds power law of handwriting (fast on straight
  runs, slow in curves), with acceleration limiting and stroke-end easing.
- Pen lifts take real time proportional to travel distance; word gaps pause.
- Spline-smoothed centerlines (no pixel-step jitter), human stroke order
  (connected body right-to-left, dots after the word body).

Output per word: strokes of points [x, y, w, t] in bitmap px at PX_PER_EM,
t = ms from word start. board_gen scales to board units and re-times words
onto speech word windows.
"""
import json
import math
import os
import sys

import numpy as np
from PIL import Image, ImageDraw
import uharfbuzz as hb
from scipy import ndimage
from skimage.morphology import skeletonize

PX_PER_EM = 1200

NEIGHBORS = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]


# ---------- font / shaping / bitmap (proven v1 path) ----------

def load_font(path):
    data = open(path, "rb").read()
    face = hb.Face(data)
    font = hb.Font(face)
    return font


def shape_text(font, text):
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(font, buf)
    return buf


def _draw_recording(draw, pen, ox, oy, scale):
    pts = []

    def P(p):
        return (ox + p[0] * scale, oy - p[1] * scale)

    for op, args in pen.value:
        if op == "moveTo":
            if len(pts) >= 3:
                draw.polygon(pts, fill=255)
            pts = [P(args[0])]
        elif op == "lineTo":
            pts.append(P(args[0]))
        elif op == "curveTo":
            p0 = pts[-1] if pts else P(args[0])
            p1, p2, p3 = P(args[0]), P(args[1]), P(args[2])
            for i in range(1, 25):
                t = i / 24
                mt = 1 - t
                x = mt**3 * p0[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t**3 * p3[0]
                y = mt**3 * p0[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t**3 * p3[1]
                pts.append((x, y))
        elif op == "qCurveTo":
            p0 = pts[-1] if pts else P(args[0])
            p1, p2 = P(args[0]), P(args[1])
            for i in range(1, 19):
                t = i / 18
                mt = 1 - t
                x = mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0]
                y = mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1]
                pts.append((x, y))
        elif op in ("closePath", "endPath"):
            if len(pts) >= 3:
                draw.polygon(pts, fill=255)
            pts = []
    if len(pts) >= 3:
        draw.polygon(pts, fill=255)


def render_word_bitmap(font, font_path, text, px_per_em=PX_PER_EM):
    buf = shape_text(font, text)
    infos = buf.glyph_infos
    positions = buf.glyph_positions
    upem = font.face.upem
    scale = px_per_em / upem
    total_adv = sum(p.x_advance for p in positions) * scale
    min_y, max_y = 10**9, -10**9
    for info, pos in zip(infos, positions):
        ext = font.get_glyph_extents(info.codepoint)
        if ext is None:
            continue
        min_y = min(min_y, ext.y_bearing + ext.height)
        max_y = max(max_y, ext.y_bearing)
    pad = int(0.22 * px_per_em)
    w = int(total_adv) + 2 * pad
    h = int((max_y - min_y) * scale) + 2 * pad
    img = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(img)
    baseline_y = pad + int(max_y * scale)
    from fontTools.ttLib import TTFont
    from fontTools.pens.recordingPen import DecomposingRecordingPen

    tt = TTFont(font_path)
    glyphset = tt.getGlyphSet()
    glyph_order = tt.getGlyphOrder()
    x = pad
    for info, pos in zip(infos, positions):
        gid = info.codepoint
        gname = glyph_order[gid]
        glyph = glyphset[gname]
        # Decomposing pen: Aref Ruqaa builds glyphs from components; a plain
        # RecordingPen drops them and letters render incomplete.
        pen = DecomposingRecordingPen(glyphset)
        glyph.draw(pen)
        adv = pos.x_advance * scale
        origin_x = x + pos.x_offset * scale
        origin_y = baseline_y - pos.y_offset * scale
        _draw_recording(draw, pen, origin_x, origin_y, scale)
        x += adv
    bmp = np.array(img) > 0
    return bmp, baseline_y, scale, pad


# ---------- skeleton tracing (v1 logic, tuned) ----------

def skeleton_graph(skel):
    ys, xs = np.nonzero(skel)
    pts = set(zip(xs.tolist(), ys.tolist()))
    deg = {}
    for p in pts:
        deg[p] = sum(1 for dx, dy in NEIGHBORS if (p[0] + dx, p[1] + dy) in pts)
    return pts, deg


def prune_spurs(skel, dist, min_ratio=1.15, min_abs=7):
    """Remove endpoint branches shorter than ~min_ratio x local half-width x2.

    Skeleton spurs at glyph joins are short relative to the local stroke width;
    real letter parts (teeth, tails) are longer. Iterate to fixpoint.
    """
    skel = skel.copy()
    while True:
        pts, deg = skeleton_graph(skel)
        removed = False
        for ep in [p for p in pts if deg[p] == 1]:
            # walk from endpoint to first junction
            path = [ep]
            prev, cur = None, ep
            hit_junction = False
            while True:
                nbs = [(cur[0] + dx, cur[1] + dy) for dx, dy in NEIGHBORS
                       if (cur[0] + dx, cur[1] + dy) in pts and (cur[0] + dx, cur[1] + dy) != prev]
                if not nbs:
                    break
                nxt = nbs[0]
                if deg[nxt] > 2:
                    hit_junction = True
                    break
                path.append(nxt)
                prev, cur = cur, nxt
                if len(path) > 400:
                    break
            if not hit_junction:
                continue
            local_w = 2.0 * float(dist[ep[1], ep[0]])
            if len(path) <= max(min_abs, min_ratio * local_w):
                for (x, y) in path:
                    skel[y, x] = False
                removed = True
        if not removed:
            break
    return skel


def trace_strokes(skel):
    pts, deg = skeleton_graph(skel)
    visited_edges = set()
    strokes = []
    endpoints = [p for p in pts if deg[p] == 1]
    junctions = set(p for p in pts if deg[p] > 2)

    def edge_key(a, b):
        return (a, b) if a < b else (b, a)

    def neighbors(p):
        return [(p[0] + dx, p[1] + dy) for dx, dy in NEIGHBORS if (p[0] + dx, p[1] + dy) in pts]

    def walk(start, nxt):
        path = [start, nxt]
        visited_edges.add(edge_key(start, nxt))
        prev, cur = start, nxt
        while True:
            if cur in junctions or deg[cur] == 1:
                break
            nbs = [n for n in neighbors(cur) if n != prev and edge_key(cur, n) not in visited_edges]
            if not nbs:
                break
            nxt2 = nbs[0]
            visited_edges.add(edge_key(cur, nxt2))
            path.append(nxt2)
            prev, cur = cur, nxt2
        return path

    endpoints.sort(key=lambda p: (-p[0], p[1]))
    for ep in endpoints:
        for nb in neighbors(ep):
            if edge_key(ep, nb) not in visited_edges:
                strokes.append(walk(ep, nb))
    for j in sorted(junctions, key=lambda p: (-p[0], p[1])):
        for nb in neighbors(j):
            if edge_key(j, nb) not in visited_edges:
                strokes.append(walk(j, nb))
    for p in pts:
        for nb in neighbors(p):
            if edge_key(p, nb) not in visited_edges:
                strokes.append(walk(p, nb))
    return strokes


def _end_dir(path, at_start):
    if len(path) < 3:
        return (0.0, 0.0)
    if at_start:
        a, b = path[0], path[min(5, len(path) - 1)]
        return (b[0] - a[0], b[1] - a[1])
    a, b = path[-1], path[max(0, len(path) - 6)]
    return (a[0] - b[0], a[1] - b[1])


def merge_strokes(strokes):
    """Merge segments at junctions by smoothest continuation (human flow)."""
    strokes = [list(s) for s in strokes if len(s) >= 2]
    changed = True
    while changed:
        changed = False
        ends = {}
        for i, s in enumerate(strokes):
            ends.setdefault(s[0], []).append((i, "start"))
            ends.setdefault(s[-1], []).append((i, "end"))
        for pt, lst in ends.items():
            if len(lst) < 2:
                continue
            best = None
            for a in range(len(lst)):
                for b in range(len(lst)):
                    if a == b:
                        continue
                    ia, ea = lst[a]
                    ib, eb = lst[b]
                    if ia == ib:
                        continue
                    da = _end_dir(strokes[ia], ea == "start")
                    db = _end_dir(strokes[ib], eb == "start")
                    vin = (-da[0], -da[1]) if ea == "end" else da
                    vout = db if eb == "start" else (-db[0], -db[1])
                    na = math.hypot(*vin) or 1
                    nb = math.hypot(*vout) or 1
                    cosang = (vin[0] * vout[0] + vin[1] * vout[1]) / (na * nb)
                    if best is None or cosang > best[0]:
                        best = (cosang, ia, ea, ib, eb)
            if best and best[0] > -0.3:
                _, ia, ea, ib, eb = best
                sa = strokes[ia] if ea == "end" else list(reversed(strokes[ia]))
                sb = strokes[ib] if eb == "start" else list(reversed(strokes[ib]))
                merged = sa + sb[1:]
                strokes = [s for k, s in enumerate(strokes) if k not in (ia, ib)] + [merged]
                changed = True
                break
    return strokes


def bridge_gaps(strokes, max_gap):
    strokes = [list(s) for s in strokes]
    changed = True
    while changed:
        changed = False
        best = None
        for i in range(len(strokes)):
            for j in range(len(strokes)):
                if i == j:
                    continue
                for ei, pi in (("s", strokes[i][0]), ("e", strokes[i][-1])):
                    for ej, pj in (("s", strokes[j][0]), ("e", strokes[j][-1])):
                        d = math.hypot(pi[0] - pj[0], pi[1] - pj[1])
                        if d <= max_gap and (best is None or d < best[0]):
                            best = (d, i, ei, j, ej)
        if best:
            _, i, ei, j, ej = best
            si = strokes[i] if ei == "e" else list(reversed(strokes[i]))
            sj = strokes[j] if ej == "s" else list(reversed(strokes[j]))
            merged = si + sj[1:]
            strokes = [s for k, s in enumerate(strokes) if k not in (i, j)] + [merged]
            changed = True
    return strokes


# ---------- spline smoothing + resampling ----------

def resample_uniform(pts, step):
    """Resample polyline at uniform arc-length step. Returns list of (x, y)."""
    if len(pts) < 2:
        return [(float(pts[0][0]), float(pts[0][1]))] if pts else []
    pts = [(float(x), float(y)) for x, y in pts]
    segs = []
    total = 0.0
    for i in range(1, len(pts)):
        d = math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1])
        segs.append(d)
        total += d
    if total <= 0:
        return [pts[0]]
    n = max(2, int(total / step) + 1)
    out = []
    target = 0.0
    acc = 0.0
    i = 1
    for k in range(n + 1):
        target = total * k / n
        while i < len(pts) and acc + segs[i - 1] < target:
            acc += segs[i - 1]
            i += 1
        if i >= len(pts):
            out.append(pts[-1])
            break
        seg = segs[i - 1] or 1.0
        r = (target - acc) / seg
        a, b = pts[i - 1], pts[i]
        out.append((a[0] + (b[0] - a[0]) * r, a[1] + (b[1] - a[1]) * r))
    return out


def smooth_spline(pts, passes=3):
    """Light binomial smoothing on uniformly resampled points (kills pixel jitter,
    keeps letter shape). Endpoints pinned."""
    pts = list(pts)
    for _ in range(passes):
        if len(pts) < 3:
            break
        out = [pts[0]]
        for i in range(1, len(pts) - 1):
            x = 0.25 * pts[i - 1][0] + 0.5 * pts[i][0] + 0.25 * pts[i + 1][0]
            y = 0.25 * pts[i - 1][1] + 0.5 * pts[i][1] + 0.25 * pts[i + 1][1]
            out.append((x, y))
        out.append(pts[-1])
        pts = out
    return pts


def curvature_profile(pts):
    """Smoothed curvature (1/px) at each point of a uniformly spaced polyline."""
    n = len(pts)
    if n < 3:
        return [0.0] * n
    ds = math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]) or 1.0
    kap = [0.0] * n
    for i in range(1, n - 1):
        ax, ay = pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]
        bx, by = pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]
        na = math.hypot(ax, ay) or 1.0
        nb = math.hypot(bx, by) or 1.0
        cosang = max(-1.0, min(1.0, (ax * bx + ay * by) / (na * nb)))
        ang = math.acos(cosang)
        kap[i] = ang / ds
    kap[0] = kap[1]
    kap[-1] = kap[-2]
    # smooth curvature over ~7 points
    out = []
    for i in range(n):
        lo = max(0, i - 3)
        hi = min(n, i + 4)
        out.append(sum(kap[lo:hi]) / (hi - lo))
    return out


# ---------- human pen dynamics ----------

def smoothstep01(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


def stroke_dynamics(pts, widths_font, mean_speed):
    """Given uniformly spaced points + font widths, return (widths, times_ms).

    Speed: two-thirds power law v ~ (kappa + k0)^(-1/3), normalized to mean
    speed, acceleration-limited, eased at stroke ends. Width: font width
    modulated by speed with touchdown/liftoff taper.
    """
    n = len(pts)
    if n < 2:
        return widths_font[:], [0.0] * n
    ds = math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]) or 1.0
    total_len = ds * (n - 1)
    kap = curvature_profile(pts)
    k0 = 0.012  # curvature floor (1/px) — straight runs stay finite
    raw = [(k + k0) ** (-1.0 / 3.0) for k in kap]
    mean_raw = sum(raw) / n
    v = [mean_speed * r / mean_raw for r in raw]
    v = [max(0.30 * mean_speed, min(2.3 * mean_speed, x)) for x in v]
    # stroke-end easing (touchdown / liftoff)
    for i in range(n):
        s_frac = (i * ds) / total_len if total_len > 0 else 0.0
        ease_in = 0.22 + 0.78 * smoothstep01(s_frac / 0.14)
        ease_out = 0.26 + 0.74 * smoothstep01((1.0 - s_frac) / 0.14)
        v[i] *= min(ease_in, ease_out)
    # acceleration limiting (forward/backward passes)
    accel = 9.0 * mean_speed  # px/s^2 scale: reach mean speed in ~0.11s
    for i in range(1, n):
        vmax = math.sqrt(v[i - 1] ** 2 + 2 * accel * ds)
        if v[i] > vmax:
            v[i] = vmax
    for i in range(n - 2, -1, -1):
        vmax = math.sqrt(v[i + 1] ** 2 + 2 * accel * ds)
        if v[i] > vmax:
            v[i] = vmax
    # integrate time
    times = [0.0]
    for i in range(1, n):
        vavg = 0.5 * (v[i - 1] + v[i])
        times.append(times[-1] + ds / max(vavg, 1e-6) * 1000.0)
    # width: font width x speed factor x taper
    vref = mean_speed
    widths = []
    for i in range(n):
        s_frac = (i * ds) / total_len if total_len > 0 else 0.0
        speed_factor = max(0.66, min(1.28, 1.16 - 0.42 * (v[i] / vref)))
        taper_in = 0.30 + 0.70 * smoothstep01(s_frac / 0.09)
        taper_out = 0.34 + 0.66 * smoothstep01((1.0 - s_frac) / 0.09)
        widths.append(widths_font[i] * speed_factor * min(taper_in, taper_out))
    # light width smoothing
    widths = [widths[0]] + [
        0.25 * widths[i - 1] + 0.5 * widths[i] + 0.25 * widths[i + 1]
        for i in range(1, n - 1)
    ] + [widths[-1]] if n > 2 else widths
    return widths, times


def lift_ms(dist, mean_speed):
    """Pen-up travel time between strokes."""
    return max(45.0, min(320.0, dist / (3.1 * mean_speed) * 1000.0))


# ---------- word assembly ----------

def word_strokes_v2(font, font_path, text, mean_speed=None, px_per_em=PX_PER_EM):
    """Returns (strokes, baseline_y, pad, adv_px, height).

    strokes: list of strokes; each stroke is a list of [x, y, w, t_ms]
    in bitmap px (PX_PER_EM), t relative to word start. With a lower
    px_per_em the bitmap work shrinks quadratically (small-instance
    fallback for uncached words); outputs are scaled back to PX_PER_EM.
    """
    bmp, baseline_y, scale, pad = render_word_bitmap(font, font_path, text, px_per_em=px_per_em)
    from skimage.morphology import binary_closing, disk

    bmp = binary_closing(bmp, disk(max(1, round(2 * px_per_em / PX_PER_EM))))
    dist = ndimage.distance_transform_edt(bmp)
    skel = skeletonize(bmp)
    skel = prune_spurs(skel, dist)
    raw = trace_strokes(skel)
    merged = merge_strokes(raw)
    merged = bridge_gaps(merged, max_gap=int(0.04 * bmp.shape[0]))

    em_px = px_per_em
    k = px_per_em / PX_PER_EM
    if mean_speed is None:
        mean_speed = 2.6 * em_px  # px/s: ~2.6 em per second natural pace

    # classify strokes: body vs dots (small + off baseline band)
    def stroke_len(s):
        return sum(math.hypot(s[i + 1][0] - s[i][0], s[i + 1][1] - s[i][1]) for i in range(len(s) - 1))

    body, dots = [], []
    for s in merged:
        ys = [p[1] for p in s]
        near_baseline = min(abs(y - baseline_y) for y in ys) < 0.13 * bmp.shape[0]
        if stroke_len(s) < 0.16 * em_px and not near_baseline:
            dots.append(s)
        else:
            body.append(s)

    # direction: body strokes flow right-to-left (start at right end);
    # strongly vertical strokes start at top.
    def normalize(s):
        a, b = s[0], s[-1]
        dx, dy = b[0] - a[0], b[1] - a[1]
        if abs(dx) >= abs(dy):
            return list(reversed(s)) if dx > 0 else s
        return list(reversed(s)) if dy < 0 else s

    body = [normalize(s) for s in body]
    dots = [normalize(s) for s in dots]
    # order: body right-to-left by rightmost point; dots after, right-to-left
    body.sort(key=lambda s: -max(p[0] for p in s))
    dots.sort(key=lambda s: -max(p[0] for p in s))
    ordered = body + dots

    out = []
    t_cursor = 0.0
    prev_end = None
    step_px = 4.0 * k
    for s in ordered:
        pts = resample_uniform(s, step_px)
        if len(pts) < 2:
            # dot stamp: keep as a 2-point micro-stroke so dots never vanish
            if pts:
                x, y = pts[0]
                xi = max(0, min(bmp.shape[1] - 1, int(round(x))))
                yi = max(0, min(bmp.shape[0] - 1, int(round(y))))
                w_dot = max(4.0 * k, 2.0 * float(dist[yi, xi]))
                if prev_end is not None:
                    d = math.hypot(x - prev_end[0], y - prev_end[1])
                    t_cursor += lift_ms(d, mean_speed)
                out.append([
                    [round(x, 1), round(y, 1), round(w_dot * 0.4, 1), round(t_cursor, 1)],
                    [round(x + 1.5 * k, 1), round(y + 1.0 * k, 1), round(w_dot, 1), round(t_cursor + 55.0, 1)],
                    [round(x + 3.0 * k, 1), round(y + 2.0 * k, 1), round(w_dot * 0.35, 1), round(t_cursor + 95.0, 1)],
                ])
                t_cursor += 95.0
                prev_end = (x + 3.0 * k, y + 2.0 * k)
            continue
        pts = smooth_spline(pts, passes=3)
        # font width per point from distance transform (full width = 2*dist)
        wf = []
        for (x, y) in pts:
            xi = max(0, min(bmp.shape[1] - 1, int(round(x))))
            yi = max(0, min(bmp.shape[0] - 1, int(round(y))))
            wf.append(max(3.0 * k, 2.0 * float(dist[yi, xi])))
        # ink slightly thinner than the font body keeps counters (ض/ع/ص loops)
        # open; clamp junction blobs to 1.4x stroke median
        med = sorted(wf)[len(wf) // 2]
        wf = [min(w, 1.4 * med) * 0.92 for w in wf]
        # smooth font widths
        if len(wf) > 2:
            wf = [wf[0]] + [0.25 * wf[i - 1] + 0.5 * wf[i] + 0.25 * wf[i + 1] for i in range(1, len(wf) - 1)] + [wf[-1]]
        widths, times = stroke_dynamics(pts, wf, mean_speed)
        if prev_end is not None:
            d = math.hypot(pts[0][0] - prev_end[0], pts[0][1] - prev_end[1])
            t_cursor += lift_ms(d, mean_speed)
        stroke_out = []
        for (x, y), w, t in zip(pts, widths, times):
            stroke_out.append([round(x, 1), round(y, 1), round(w, 1), round(t_cursor + t, 1)])
        t_cursor += times[-1] if times else 0.0
        prev_end = pts[-1]
        out.append(stroke_out)

    buf = shape_text(font, text)
    adv_px = sum(p.x_advance for p in buf.glyph_positions) * scale
    if px_per_em != PX_PER_EM:
        f = PX_PER_EM / px_per_em
        out = [[[round(p[0] * f, 1), round(p[1] * f, 1), round(p[2] * f, 1), p[3]] for p in s] for s in out]
        return out, baseline_y * f, pad * f, adv_px * f, bmp.shape[0] * f
    return out, baseline_y, pad, adv_px, bmp.shape[0]


if __name__ == "__main__":
    font_path = sys.argv[1] if len(sys.argv) > 1 else "fonts/ArefRuqaa-Regular.ttf"
    words = sys.argv[2:] or ["تضيّق", "الصمام", "التاجي", "الأذين", "الأيسر", "الحمى", "الروماتيزمية", "وريقتان"]
    font = load_font(font_path)
    result = {}
    for w in words:
        strokes, baseline, pad, adv, h = word_strokes_v2(font, font_path, w)
        dur = max((s[-1][3] for s in strokes if s), default=0)
        result[w] = {"strokes": strokes, "baseline": baseline, "pad": pad, "adv": adv, "h": h}
        print(f"{w}: {len(strokes)} strokes, word time {dur:.0f}ms")
    json.dump(result, open("handwriting/v2/test_strokes_v2.json", "w"), ensure_ascii=False)
    print("written handwriting/v2/test_strokes_v2.json")
