import os
#!/usr/bin/env python3
"""Arabic handwriting stroke extraction — Knowunity method (font glyph paths drawn as ink strokes).

Pipeline: HarfBuzz shape -> word bitmap -> skeletonize -> trace strokes -> order like a human hand
(body right-to-left, dots after) -> smooth polylines in board units.
"""
import json, math, sys
import numpy as np
from PIL import Image, ImageDraw
import uharfbuzz as hb
from skimage.morphology import skeletonize

FONT_PATH = os.path.join(os.path.dirname(__file__), "..", "fonts", "ArefRuqaa-Regular.ttf")
SCALE = 8  # render scale: board unit = 1/SCALE px at render

def load_font(path=FONT_PATH):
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

def render_word_bitmap(font, text, px_per_em=600):
    """Render one word (no spaces) to a binary bitmap. Returns (bitmap, baseline_y_px, scale)."""
    buf = shape_text(font, text)
    infos = buf.glyph_infos
    positions = buf.glyph_positions
    upem = font.face.upem
    scale = px_per_em / upem
    # total advance
    total_adv = sum(p.x_advance for p in positions) * scale
    # glyph extents
    min_y, max_y = 10**9, -10**9
    for info, pos in zip(infos, positions):
        ext = font.get_glyph_extents(info.codepoint)
        if ext is None:
            continue
        min_y = min(min_y, ext.y_bearing + ext.height)  # bottom (y down negative space in hb)
        max_y = max(max_y, ext.y_bearing)
    pad = int(0.25 * px_per_em)
    w = int(total_adv) + 2 * pad
    h = int((max_y - min_y) * scale) + 2 * pad
    img = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(img)
    baseline_y = pad + int(max_y * scale)
    # draw glyph outlines via fontTools pen -> polygons
    from fontTools.ttLib import TTFont
    from fontTools.pens.recordingPen import RecordingPen
    tt = TTFont(FONT_PATH)
    glyphset = tt.getGlyphSet()
    glyph_order = tt.getGlyphOrder()
    # HarfBuzz returns glyphs in visual (left-to-right on screen) order with positive advances.
    x = pad
    for info, pos in zip(infos, positions):
        gid = info.codepoint
        gname = glyph_order[gid]
        glyph = glyphset[gname]
        pen = RecordingPen()
        glyph.draw(pen)
        adv = pos.x_advance * scale
        origin_x = x + pos.x_offset * scale
        origin_y = baseline_y - pos.y_offset * scale
        _draw_recording(draw, pen, origin_x, origin_y, scale)
        x += adv
    bmp = np.array(img) > 0
    return bmp, baseline_y, scale, pad

def _draw_recording(draw, pen, ox, oy, scale):
    """Draw recording pen ops as filled polygons (font coords y-up -> image y-down)."""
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
            for i in range(1, 17):
                t = i / 16
                mt = 1 - t
                x = mt**3*p0[0] + 3*mt*mt*t*p1[0] + 3*mt*t*t*p2[0] + t**3*p3[0]
                y = mt**3*p0[1] + 3*mt*mt*t*p1[1] + 3*mt*t*t*p2[1] + t**3*p3[1]
                pts.append((x, y))
        elif op == "qCurveTo":
            p0 = pts[-1] if pts else P(args[0])
            p1, p2 = P(args[0]), P(args[1])
            for i in range(1, 13):
                t = i / 12
                mt = 1 - t
                x = mt*mt*p0[0] + 2*mt*t*p1[0] + t*t*p2[0]
                y = mt*mt*p0[1] + 2*mt*t*p1[1] + t*t*p2[1]
                pts.append((x, y))
        elif op in ("closePath", "endPath"):
            if len(pts) >= 3:
                draw.polygon(pts, fill=255)
            pts = []
    if len(pts) >= 3:
        draw.polygon(pts, fill=255)

NEIGHBORS = [(-1,-1),(-1,0),(-1,1),(0,-1),(0,1),(1,-1),(1,0),(1,1)]

def skeleton_graph(skel):
    ys, xs = np.nonzero(skel)
    pts = set(zip(xs.tolist(), ys.tolist()))
    deg = {}
    for p in pts:
        deg[p] = sum(1 for dx, dy in NEIGHBORS if (p[0]+dx, p[1]+dy) in pts)
    return pts, deg

def trace_strokes(skel):
    """Trace skeleton into ordered strokes (list of point lists)."""
    pts, deg = skeleton_graph(skel)
    visited_edges = set()
    strokes = []
    endpoints = [p for p in pts if deg[p] == 1]
    junctions = set(p for p in pts if deg[p] > 2)
    def edge_key(a, b):
        return (a, b) if a < b else (b, a)
    def neighbors(p):
        return [(p[0]+dx, p[1]+dy) for dx, dy in NEIGHBORS if (p[0]+dx, p[1]+dy) in pts]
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
    # start from endpoints (rightmost first = larger x first for RTL)
    endpoints.sort(key=lambda p: (-p[0], p[1]))
    for ep in endpoints:
        for nb in neighbors(ep):
            if edge_key(ep, nb) not in visited_edges:
                strokes.append(walk(ep, nb))
    # junction-to-junction leftovers and cycles
    for j in sorted(junctions, key=lambda p: (-p[0], p[1])):
        for nb in neighbors(j):
            if edge_key(j, nb) not in visited_edges:
                strokes.append(walk(j, nb))
    # pure cycles (loops with no endpoints/junctions)
    for p in pts:
        for nb in neighbors(p):
            if edge_key(p, nb) not in visited_edges:
                strokes.append(walk(p, nb))
    return strokes

def merge_strokes(strokes, junctions_pts):
    """Merge stroke segments at junctions choosing smoothest continuation (min turning angle)."""
    # Build endpoint map
    def end_dir(path, at_start):
        if len(path) < 3:
            return (0, 0)
        if at_start:
            a, b = path[0], path[min(4, len(path)-1)]
            return (b[0]-a[0], b[1]-a[1])
        a, b = path[-1], path[max(0, len(path)-5)]
        return (a[0]-b[0], a[1]-b[1])
    changed = True
    strokes = [list(s) for s in strokes if len(s) >= 2]
    while changed:
        changed = False
        # map junction point -> list of (stroke_idx, which_end)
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
                    ia, ea = lst[a]; ib, eb = lst[b]
                    if ia == ib:
                        continue
                    da = end_dir(strokes[ia], ea == "start")
                    db = end_dir(strokes[ib], eb == "start")
                    # direction into junction for a (reverse if a ends at junction), out of junction for b
                    vin = (-da[0], -da[1]) if ea == "end" else da
                    vout = db if eb == "start" else (-db[0], -db[1])
                    na = math.hypot(*vin) or 1; nb = math.hypot(*vout) or 1
                    cosang = (vin[0]*vout[0] + vin[1]*vout[1]) / (na*nb)
                    if best is None or cosang > best[0]:
                        best = (cosang, ia, ea, ib, eb)
            if best and best[0] > -0.35:
                _, ia, ea, ib, eb = best
                sa = strokes[ia] if ea == "end" else list(reversed(strokes[ia]))
                sb = strokes[ib] if eb == "start" else list(reversed(strokes[ib]))
                merged = sa + sb[1:]
                strokes = [s for k, s in enumerate(strokes) if k not in (ia, ib)] + [merged]
                changed = True
                break
    return strokes

def smooth_polyline(pts, iterations=2):
    pts = [(float(x), float(y)) for x, y in pts]
    for _ in range(iterations):
        if len(pts) < 3:
            break
        out = [pts[0]]
        for i in range(len(pts)-1):
            p, q = pts[i], pts[i+1]
            out.append((0.75*p[0]+0.25*q[0], 0.75*p[1]+0.25*q[1]))
            out.append((0.25*p[0]+0.75*q[0], 0.25*p[1]+0.75*q[1]))
        out.append(pts[-1])
        pts = out
    return pts

def simplify(pts, eps=1.2):
    if len(pts) < 3:
        return pts
    # Ramer-Douglas-Peucker
    def rdp(points, e):
        if len(points) < 3:
            return points
        a, b = points[0], points[-1]
        dmax, idx = 0, 0
        for i in range(1, len(points)-1):
            p = points[i]
            num = abs((b[1]-a[1])*p[0] - (b[0]-a[0])*p[1] + b[0]*a[1] - b[1]*a[0])
            den = math.hypot(b[1]-a[1], b[0]-a[0]) or 1
            d = num/den
            if d > dmax:
                dmax, idx = d, i
        if dmax > e:
            return rdp(points[:idx+1], e)[:-1] + rdp(points[idx:], e)
        return [a, b]
    return rdp(pts, eps)

def prune_spurs(skel, min_len=14):
    """Iteratively remove short endpoint branches (skeleton spurs) shorter than min_len px."""
    skel = skel.copy()
    while True:
        pts, deg = skeleton_graph(skel)
        endpoints = [p for p in pts if deg[p] == 1]
        removed = False
        for ep in endpoints:
            # walk from endpoint until junction or length exceeded
            path = [ep]
            prev, cur = None, ep
            while True:
                nbs = [(cur[0]+dx, cur[1]+dy) for dx, dy in NEIGHBORS
                       if (cur[0]+dx, cur[1]+dy) in pts and (cur[0]+dx, cur[1]+dy) != prev]
                if not nbs:
                    break
                nxt = nbs[0]
                if deg[nxt] > 2:
                    break
                path.append(nxt)
                prev, cur = cur, nxt
                if len(path) > min_len:
                    break
            if len(path) <= min_len and path[-1] != ep or (len(path) <= min_len and deg[path[-1]] <= 2 and len(path) < min_len):
                # only prune if branch ends at a junction (spur), not a whole tiny component handled later
                last = path[-1]
                nbs = [(last[0]+dx, last[1]+dy) for dx, dy in NEIGHBORS if (last[0]+dx, last[1]+dy) in pts]
                if any(deg[n] > 2 for n in nbs):
                    for (x, y) in path:
                        skel[y, x] = False
                    removed = True
        if not removed:
            break
    return skel

def bridge_gaps(strokes, max_gap=26):
    """Connect stroke endpoints that nearly touch (skeleton breaks at thin joins)."""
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
                        d = math.hypot(pi[0]-pj[0], pi[1]-pj[1])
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

def normalize_direction(strokes):
    """Body strokes should start at the rightmost end (RTL flow) or top for vertical strokes."""
    out = []
    for s in strokes:
        if len(s) < 2:
            out.append(s)
            continue
        a, b = s[0], s[-1]
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        if abs(dx) >= abs(dy):
            if dx > 0:  # flows left-to-right; reverse to start at right
                s = list(reversed(s))
        else:
            if dy < 0:  # flows bottom-to-top; reverse to start at top
                s = list(reversed(s))
        out.append(s)
    return out

def word_strokes(font, text):
    bmp, baseline_y, scale, pad = render_word_bitmap(font, text)
    from skimage.morphology import binary_closing, disk
    bmp = binary_closing(bmp, disk(2))
    skel = skeletonize(bmp)
    skel = prune_spurs(skel, min_len=int(0.03 * bmp.shape[0]))
    raw = trace_strokes(skel)
    pts_all, deg = skeleton_graph(skel)
    junctions = [p for p in pts_all if deg[p] > 2]
    merged = merge_strokes(raw, junctions)
    merged = bridge_gaps(merged, max_gap=int(0.045 * bmp.shape[0]))
    merged = normalize_direction(merged)
    # classify: body strokes (long or touching baseline band) vs dots (small, off baseline)
    body, dots = [], []
    for s in merged:
        ys = [p[1] for p in s]
        length = sum(math.hypot(s[i+1][0]-s[i][0], s[i+1][1]-s[i][1]) for i in range(len(s)-1))
        near_baseline = min(abs(y - baseline_y) for y in ys) < 0.12 * bmp.shape[0]
        if length < 0.35 * scale * 100 and not near_baseline:
            dots.append(s)
        else:
            body.append(s)
    # order body right-to-left by stroke start x (descending), dots right-to-left
    def start_key(s):
        return -max(p[0] for p in s)
    body.sort(key=start_key)
    dots.sort(key=start_key)
    ordered = body + dots
    out = []
    for s in ordered:
        sm = smooth_polyline([(float(x), float(y)) for x, y in s], 2)
        sm = simplify(sm, 1.0)
        out.append(sm)
    # advance width in bitmap px (glyph-space width, pad excluded)
    buf = shape_text(font, text)
    adv_px = sum(p.x_advance for p in buf.glyph_positions) * scale
    return out, bmp, baseline_y, pad, adv_px

def main():
    font = load_font()
    words = sys.argv[1:] or ["الصمام", "التاجي", "قصور", "الأذين", "الأيسر", "الحمى", "الروماتيزمية"]
    result = {}
    for w in words:
        strokes, bmp, baseline, pad, adv = word_strokes(font, w)
        result[w] = {"strokes": [[[round(x,1), round(y,1)] for x, y in s] for s in strokes],
                     "w": int(bmp.shape[1]), "h": int(bmp.shape[0]), "baseline": int(baseline)}
        print(w, "strokes:", len(strokes))
    json.dump(result, open("handwriting/test_strokes.json", "w"), ensure_ascii=False)

if __name__ == "__main__":
    main()
