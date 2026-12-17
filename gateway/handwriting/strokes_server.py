#!/usr/bin/env python3
"""Server-side Arabic handwriting stroke generation (Knowunity mechanism).

Their mechanism (proven from the app file, live-inspection REPORT.md):
letter strokes are computed on the server and streamed as ready points
inside the turn; the client only animates (pen head along the path, ink
tail, camera, speech sync by word index). This module is our server half:
it turns Arabic text into ordered, timed pen paths server-side, so the
gateway streams points exactly like theirs.

Path source: real human pen trajectories (POH-Db, writer 0f00b596,
80 pen boards with true pressure/timing; doctor-approved data use).
Letters are composed server-side with the v4 composition defects fixed:

- one baseline per word: every template is re-anchored so its entry/exit
  runs sit on y=0, letters chain exit->entry exactly, no per-letter
  baseline jitter (v4 jumped inside the word);
- per-letter size normalization to the letter-class median body height
  (v4 letters varied in size inside one word);
- joins are merged into a single pen path with spline smoothing across
  the junction (v4 drew a separate connector over template entry runs:
  double ink, word looked assembled, not written);
- qaf-final uses the final form with a compressed descender (v4 used the
  isolated form: the big U tail);
- final yeh descender compressed (Persian long tail neutralized);
- dad-medial (single sample) varied deterministically per occurrence;
- human timing: recorded letter dynamics slowed to teaching pace, real
  pen lifts between strokes/PAWs, dots after the body; speech alignment
  (ink_timing) may compress at most ~1.5x, never the v4 speech-locked
  rush.

Fallback: words with a letter/position missing from the templates fall
back to a centerline extraction from the Aref Ruqaa handwriting font
(strokes_v2 skeleton pipeline), converted to the same path format.

Output: word_paths(word, xh_px, thick) -> (paths, width_px, dur_ms)
paths are [x, y, w, t] in board px, x <= 0 (entry at 0, writing moves
left), baseline y = 0, t = ms from word start.
"""
import gzip
import hashlib
import json
import math
import os
import random
import statistics

_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_lib():
    with gzip.open(os.path.join(_DIR, "templates_raw.json.gz"), "rt", encoding="utf-8") as f:
        return json.load(f)


LIB = _load_lib()

RIGHT_JOINING = set("اآأإدذرزژوؤةى")
DUAL = set("بپتثجچحخسشصضطظعغفقكگلمنهيیئ")
AR_DOTS = {'ب': (1, 'below'), 'ت': (2, 'above'), 'ث': (3, 'above'), 'ج': (1, 'below'),
           'خ': (1, 'above'), 'ذ': (1, 'above'), 'ز': (1, 'above'), 'ش': (3, 'above'),
           'ض': (1, 'above'), 'ظ': (1, 'above'), 'غ': (1, 'above'), 'ف': (1, 'above'),
           'ق': (2, 'above'), 'ن': (1, 'above'), 'ي': (2, 'below'), 'ة': (2, 'above')}

TIME_SCALE = 0.62          # recorded tablet pace -> teaching pace (marks)
RESAMPLE_STEP = 0.045      # xh units between output points


# ---------- letter structure (from letters.py) ----------

def paw_split(letters, breaks):
    paws, cur = [], []
    for i, ch in enumerate(letters):
        cur.append(i)
        if ch in RIGHT_JOINING or i in breaks:
            paws.append(cur)
            cur = []
    if cur:
        paws.append(cur)
    return paws


def positions(letters, breaks):
    pos = []
    for i, ch in enumerate(letters):
        jp = i > 0 and letters[i - 1] in DUAL and (i - 1) not in breaks
        jn = ch in DUAL and i not in breaks and i < len(letters) - 1
        pos.append('medial' if jp and jn else 'initial' if jn else 'final' if jp else 'isolated')
    return pos


def ar_letters(word):
    letters, breaks, shadda = [], set(), set()
    for ch in word:
        if ch == 'ّ':
            if letters:
                shadda.add(len(letters) - 1)
            continue
        if ch in 'ًٌٍَُِْٰـ':
            continue
        if ch == '\u200c':
            if letters:
                breaks.add(len(letters) - 1)
            continue
        if ch in '.،؟:«»؛':
            continue
        letters.append(ch)
    return letters, breaks, shadda


# ---------- template metrics / ranking ----------

def _flat(s):
    return [p for st in s['body'] for p in st]


def _baseline_offset(s):
    """Median y of near-baseline points: the template's own baseline error."""
    ys = sorted(p[1] for p in _flat(s) if -0.4 < p[1] < 0.4)
    if not ys:
        return 0.0
    return ys[len(ys) // 2]


def _anchors(s, off):
    pts = _flat(s)
    ex = pts[0][0]
    for p in pts:
        if p[1] - off > -0.4:
            ex = p[0]
            break
    xx = pts[-1][0]
    for p in reversed(pts):
        if p[1] - off > -0.4:
            xx = p[0]
            break
    return ex, xx


def _has_loop(s):
    pts = _flat(s)
    step = max(1, len(pts) // 40)
    sub = pts[::step]
    for i in range(len(sub)):
        for j in range(i + 4, len(sub)):
            if math.hypot(sub[i][0] - sub[j][0], sub[i][1] - sub[j][1]) < 0.14:
                return True
    return False


LOOP_LETTERS = set('هوصضقف عغ'.replace(' ', '')) | {'م', 'و'}


def _body_metric(s, off):
    pts = _flat(s)
    asc = off - min(p[1] for p in pts)
    desc = max(p[1] for p in pts) - off
    return asc, desc


def _ranked(letter, pos):
    samples = LIB.get(f'{letter}|{pos}', [])
    if not samples:
        return []
    ws = sorted(s['width'] for s in samples)
    med = ws[len(ws) // 2]
    WR = {'ا': (0.1, 0.7), 'ل': (0.25, 1.3), 'ب': (0.35, 1.3), 'ت': (0.35, 1.3), 'ث': (0.35, 1.3),
          'ن': (0.35, 1.9), 'ي': (0.35, 1.7), 'ف': (0.4, 1.4), 'ق': (0.4, 1.7), 'س': (1.0, 2.8),
          'ش': (1.0, 2.8), 'ص': (0.9, 2.3), 'ض': (0.9, 2.3), 'م': (0.4, 1.5), 'ه': (0.4, 1.4),
          'و': (0.4, 1.4), 'ر': (0.25, 1.1), 'ز': (0.25, 1.1), 'د': (0.35, 1.2), 'ذ': (0.35, 1.2),
          'ج': (0.5, 1.9), 'ح': (0.5, 1.9), 'خ': (0.5, 1.9), 'ع': (0.5, 1.9), 'غ': (0.5, 1.9),
          'ط': (0.5, 1.7), 'ظ': (0.5, 1.7), 'ك': (0.5, 1.7)}

    def score(s):
        off = _baseline_offset(s)
        npts = len(_flat(s))
        ex, xx = _anchors(s, off)
        adv = ex - xx
        sc = abs(s['width'] - med) - min(npts, 60) * 0.002
        if letter in LOOP_LETTERS and not _has_loop(s):
            sc += 1.5
        if letter in 'بتثني' and pos in ('initial', 'medial') and _has_loop(s):
            sc += 2.0
        asc, desc = _body_metric(s, off)
        h = asc + desc
        if h > 3.0:
            sc += 6.0 * (h - 3.0)
        if desc > 1.8:
            sc += 6.0 * (desc - 1.8)
        if asc > 2.7:
            sc += 4.0 * (asc - 2.7)
        if letter in 'طظ' and desc > 0.7:
            sc += 3.0 * (desc - 0.7)
        if letter == 'ي' and pos == 'final' and desc > 1.1:
            sc += 1.5 * (desc - 1.1)
        if letter == 'ق' and pos == 'final' and desc > 1.15:
            sc += 3.0 * (desc - 1.15)
        if s.get('kind') == 'split':
            sc += 0.8
        if adv < 0.12 or adv > 2.4:
            sc += 1.0
        lo, hi = WR.get(letter, (0.2, 2.5))
        if s['width'] < lo:
            sc += 3.0 * (lo - s['width'])
        if s['width'] > hi:
            sc += 3.0 * (s['width'] - hi)
        return sc

    return sorted(samples, key=score)


_RANKED = {}
_NORM = {}


def get_samples(letter, pos):
    key = (letter, pos)
    if key not in _RANKED:
        if letter == 'ج' and pos == 'initial':
            fin = [s for s in LIB.get('ج|final', [])
                   if max(p[1] for st in s['body'] for p in st) >= 0.45]
            _RANKED[key] = fin if fin else _ranked(letter, pos)
        else:
            _RANKED[key] = _ranked(letter, pos)
    return _RANKED[key]


def _norm_scale(letter, pos, sample):
    """Scale so this sample's body height matches the class median.

    Body metric = ascender + capped descender, same for every letter:
    ascender-only metrics made short alefs explode (v5 sheet defect).
    Tight clamp: templates are already x-height normalized at extraction,
    this only removes per-sample size noise."""
    key = (letter, pos)
    samples = get_samples(letter, pos)
    if len(samples) < 4:
        return 1.0
    if key not in _NORM:
        vals = []
        for s in samples:
            asc, desc = _body_metric(s, _baseline_offset(s))
            vals.append(asc + min(desc, 1.0))
        _NORM[key] = statistics.median(vals) if vals else 1.0
    asc, desc = _body_metric(sample, _baseline_offset(sample))
    mine = asc + min(desc, 1.0)
    if mine <= 0.05:
        return 1.0
    return max(0.90, min(1.12, _NORM[key] / mine))


# ---------- marks pool ----------

def _build_pools():
    dots, hamzas = [], []
    for key, samples in LIB.items():
        letter = key.split('|')[0]
        for s in samples:
            for m in s['marks']:
                xs = [p[0] for p in m]
                ys = [p[1] for p in m]
                ln = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(m, m[1:]))
                w = max(xs) - min(xs)
                h = max(ys) - min(ys)
                cx = sum(xs) / len(xs)
                cy = sum(ys) / len(ys)
                norm = [[round(p[0] - cx, 4), round(p[1] - cy, 4), p[2], p[3]] for p in m]
                if letter in 'ئأآؤ' and h > 0.22 and ln > 0.3:
                    hamzas.append(norm)
                elif ln < 0.55 and w < 0.4 and h < 0.4:
                    dots.append(norm)
    return dots, hamzas


DOTS, HAMZAS = _build_pools()


def _dot_stats():
    P_DOTS = {'ب': (1, 'below'), 'ت': (2, 'above'), 'ث': (3, 'above'), 'ج': (1, 'below'),
              'خ': (1, 'above'), 'ذ': (1, 'above'), 'ز': (1, 'above'), 'ش': (3, 'above'),
              'ض': (1, 'above'), 'ظ': (1, 'above'), 'غ': (1, 'above'), 'ف': (1, 'above'),
              'ق': (2, 'above'), 'ن': (1, 'above')}
    per = {}
    for key, samples in LIB.items():
        letter = key.split('|')[0]
        if letter not in P_DOTS:
            continue
        exp, side = P_DOTS[letter]
        vals = []
        for s in samples:
            if len(s['marks']) != exp:
                continue
            bxs = [p[0] for st in s['body'] for p in st]
            bcx = (min(bxs) + max(bxs)) / 2
            for m in s['marks']:
                cx = sum(p[0] for p in m) / len(m)
                cy = sum(p[1] for p in m) / len(m)
                vals.append((cx - bcx, cy))
        if vals:
            per[letter] = (statistics.median([v[0] for v in vals]),
                           statistics.median([v[1] for v in vals]), side)
    return per


DSTATS = _dot_stats()
GENERIC = {'above': (-0.03, -1.45), 'below': (-0.05, 1.15)}


def _shadda_template():
    for s in get_samples('س', 'medial'):
        pts = _flat(s)
        tops = []
        for i in range(1, len(pts) - 1):
            if pts[i][1] <= pts[i - 1][1] and pts[i][1] <= pts[i + 1][1] and pts[i][1] < -0.25:
                if not tops or i - tops[-1] > 4:
                    tops.append(i)
        if len(tops) >= 3:
            seg = pts[max(0, tops[0] - 2):tops[2] + 2]
            xs = [p[0] for p in seg]
            ys = [p[1] for p in seg]
            w = max(xs) - min(xs) or 1
            sc = 0.34 / w
            cx = (min(xs) + max(xs)) / 2
            cy = (min(ys) + max(ys)) / 2
            t0 = seg[0][3]
            return [[round((p[0] - cx) * sc, 4), round((p[1] - cy) * sc, 4), p[2],
                     round(p[3] - t0, 4)] for p in seg]
    return None


SHADDA = _shadda_template()


def resolve(letter, pos):
    if letter == 'ة':
        return ('ه', 'final', [('dots', 2, 'above')])
    if letter == 'ى':
        return ('ي', 'final', [])
    if letter == 'أ':
        return ('ا', pos if pos in ('final', 'isolated') else 'final', [('hamza',)])
    if letter == 'إ':
        return ('ا', pos if pos in ('final', 'isolated') else 'final', [('hamza_below',)])
    if letter == 'آ':
        return ('ا', pos if pos in ('final', 'isolated') else 'final', [('madda',)])
    if letter == 'ؤ':
        return ('و', pos, [('hamza',)])
    if letter == 'ئ':
        return ('ي', pos, [('hamza',)])
    if letter == 'ذ':
        if get_samples('ذ', pos):
            return ('ذ', pos, [])
        return ('د', pos, [('dots', 1, 'above')])
    if letter == 'ض' and pos == 'medial' and not get_samples('ض', 'medial'):
        return ('ص', 'medial', [('dots', 1, 'above')])
    if letter == 'ق' and pos == 'final' and not get_samples('ق', 'final'):
        return ('ق', 'isolated', [])
    if letter == 'ح' and pos == 'medial' and not get_samples('ح', 'medial'):
        return ('ح', 'initial', [])
    dots = []
    if letter in AR_DOTS:
        n, side = AR_DOTS[letter]
        dots = [('dots', n, side)]
    return (letter, pos, dots)


# ---------- geometry helpers ----------

def _compress_descender(pts, y0, factor):
    out = []
    for p in pts:
        y = p[1] if p[1] <= y0 else y0 + (p[1] - y0) * factor
        out.append([p[0], y, p[2], p[3]])
    return out


def _resample(pts, step):
    if len(pts) < 2:
        return pts
    out = [pts[0]]
    acc = 0.0
    for i in range(1, len(pts)):
        a, b = pts[i - 1], pts[i]
        d = math.hypot(b[0] - a[0], b[1] - a[1])
        if d <= 0:
            continue
        n = max(1, int(d / step))
        for k in range(1, n + 1):
            r = k / n
            out.append([a[0] + (b[0] - a[0]) * r, a[1] + (b[1] - a[1]) * r,
                        a[2] + (b[2] - a[2]) * r, a[3] + (b[3] - a[3]) * r])
        acc += d
    return out


def _smooth(pts, passes=2):
    pts = [list(p) for p in pts]
    for _ in range(passes):
        if len(pts) < 3:
            break
        out = [pts[0]]
        for i in range(1, len(pts) - 1):
            out.append([0.25 * pts[i - 1][0] + 0.5 * pts[i][0] + 0.25 * pts[i + 1][0],
                        0.25 * pts[i - 1][1] + 0.5 * pts[i][1] + 0.25 * pts[i + 1][1],
                        pts[i][2], pts[i][3]])
        out.append(pts[-1])
        pts = out
    return pts


def _join_smooth(path, join_idx):
    """Spline-blend +-4 points around a letter junction inside one path."""
    lo = max(1, join_idx - 4)
    hi = min(len(path) - 1, join_idx + 4)
    if hi - lo < 2:
        return path
    seg = _smooth(path[lo - 1:hi + 1], passes=3)
    return path[:lo - 1] + seg + path[hi + 1:]


# ---------- composition ----------

def _pick(letter, pos, rng, used):
    samples = get_samples(letter, pos)
    if not samples:
        return None
    pool = samples[:min(6, len(samples))]
    s = rng.choice(pool)
    tries = 0
    while id(s) in used and tries < 5:
        s = rng.choice(pool)
        tries += 1
    used.add(id(s))
    return s


def _place_dots(n, side, letter, bbox, rng, t_cursor):
    paths = []
    dx, dy, _ = DSTATS.get(letter, (GENERIC[side][0], GENERIC[side][1], side))
    if letter == 'ي':
        dx, dy = DSTATS.get('ب', GENERIC['below'])[:2]
        dy = 0.82
    if letter == 'ة':
        dx, dy = DSTATS.get('ت', GENERIC['above'])[:2]
    bcx = (bbox[0] + bbox[1]) / 2
    offs = [0.0] if n == 1 else [-0.17, 0.17] if n == 2 else [-0.18, 0.0, 0.18]
    for k, off in enumerate(offs):
        if not DOTS:
            break
        d = rng.choice(DOTS)
        cx = bcx + dx + off + rng.uniform(-0.03, 0.03)
        cy = dy + rng.uniform(-0.05, 0.05)
        if n == 3 and k == 1:
            cy += 0.14 if side == 'above' else -0.14
        t_cursor += rng.uniform(0.06, 0.12)
        pts = [[round(cx + p[0], 4), round(cy + p[1], 4), p[2],
                round(t_cursor + p[3] * TIME_SCALE, 4)] for p in d]
        paths.append(pts)
        t_cursor = max(p[3] for p in pts)
    return paths, t_cursor


def compose_word(word, rng, debug=False):
    """Compose one word. Returns {'paths','width','dur'} local xh coords
    (entry x=0 moving left, baseline y=0, t seconds) or None on missing
    template. Paths are merged pen strokes: one path per PAW body run."""
    letters, breaks, shadda = ar_letters(word)
    if not letters:
        return None
    pos = positions(letters, breaks)
    paws = paw_split(letters, breaks)
    used = set()
    paths = []
    t = 0.0
    cursor_x = 0.0
    occ = {}
    for pi, paw in enumerate(paws):
        if pi > 0:
            cursor_x -= 0.30
            t += rng.uniform(0.17, 0.26)
        paw_marks = []
        cur_path = None      # current merged body path (list of pts)
        prev_exit_pt = None  # (x, y) of last body point placed
        for li in paw:
            letter = letters[li]
            occ[letter] = occ.get(letter, 0) + 1
            tl, tp, mspec = resolve(letter, pos[li])
            s = _pick(tl, tp, rng, used)
            if s is None:
                return None
            off = _baseline_offset(s)
            sc = _norm_scale(tl, tp, s)
            sx = sc
            rot = 0.0
            if tl == 'ض' and tp == 'medial':
                o = occ[letter]
                sx = sc * (1.0 + ((o * 37) % 5 - 2) * 0.03)
                rot = math.radians(((o * 53) % 5 - 2) * 0.6)
            cosr, sinr = math.cos(rot), math.sin(rot)
            body_src = [list(st) for st in s['body']]
            if s.get('kind') == 'split':
                flat = [p for st in body_src for p in st]
                ei = next((i for i, p in enumerate(flat) if p[1] - off > -0.4), 0)
                xi = next((i for i in range(len(flat) - 1, -1, -1) if flat[i][1] - off > -0.4),
                          len(flat) - 1)
                trimmed, idx = [], 0
                for st in body_src:
                    keep = [p for j, p in enumerate(st) if ei <= idx + j <= xi]
                    idx += len(st)
                    if keep:
                        trimmed.append(keep)
                if trimmed:
                    body_src = trimmed
            # Touchdown chaining: the letter's entry anchor lands on the
            # cursor. Entry anchor = pen touchdown for stem letters
            # (ل/ا/ك start high), else the rightmost near-baseline point
            # of the first stroke's entry run (some templates' first
            # point sits left of the true entry and would stack letters).
            st0 = body_src[0]
            if st0[0][1] - off < -1.0:
                entry_x = st0[0][0]
            else:
                cand = [p for p in st0[:max(2, int(len(st0) * 0.7))]
                        if p[1] - off > -1.15]
                entry_x = max((p[0] for p in cand), default=st0[0][0])
            ox = cursor_x - entry_x * sx
            oy = -off * sc
            letter_paths = []
            xs_all = []
            for st in body_src:
                pts = []
                for p in st:
                    x = p[0] * sx
                    y = p[1] * sc
                    xr = x * cosr - y * sinr
                    yr = x * sinr + y * cosr
                    pts.append([round(ox + xr, 4), round(oy + yr, 4), p[2], p[3]])
                    xs_all.append(ox + xr)
                letter_paths.append(pts)
            if tl == 'ق' and tp == 'final':
                letter_paths = [_compress_descender(p, 0.55, 0.35) for p in letter_paths]
            if tl == 'ي' and tp == 'final':
                letter_paths = [_compress_descender(p, 0.40, 0.45) for p in letter_paths]
            if tl == 'ج' and tp == 'final':
                letter_paths = [_compress_descender(p, 0.45, 0.6) for p in letter_paths]
            if tl == 'م' and tp == 'final':
                letter_paths = [_compress_descender(p, 0.5, 0.7) for p in letter_paths]
            # overlap guard: letter ink may reach at most 0.25xh right of
            # its cursor (entry-run allowance); shift left otherwise so
            # letters never stack regardless of template quirks.
            if xs_all and max(xs_all) > cursor_x + 0.25:
                dx = (cursor_x + 0.25) - max(xs_all)
                letter_paths = [[[p[0] + dx, p[1], p[2], p[3]] for p in lp]
                                for lp in letter_paths]
                xs_all = [x + dx for x in xs_all]
                ox += dx
            # per-letter time warp: recorded duration -> teaching pace
            rec_dur = max(s['dur'], 0.05)
            target_dur = max(0.15, min(0.60, rec_dur * 0.62))
            tscale = target_dur / rec_dur
            first = letter_paths[0]
            fx, fy = first[0][0], first[0][1]
            merge = (cur_path is not None and prev_exit_pt is not None
                     and fy > -0.35)
            if merge:
                ex, ey = prev_exit_pt
                d = math.hypot(fx - ex, fy - ey)
                t_start = cur_path[-1][3] + max(0.015, d * 0.05)
                shift = t_start - first[0][3] * tscale
                for lp in letter_paths:
                    for p in lp:
                        p[3] = round(shift + p[3] * tscale, 4)
                if d > 0.09:
                    n = max(2, int(d / RESAMPLE_STEP))
                    t0 = cur_path[-1][3]
                    bridge = [[round(ex + (fx - ex) * (k / n), 4),
                               round(ey + (fy - ey) * (k / n), 4), 0.5,
                               round(t0 + (t_start - t0) * (k / n), 4)]
                              for k in range(1, n)]
                    cur_path.extend(bridge)
                join_idx = len(cur_path)
                cur_path.extend(first)
                cur_path[:] = _join_smooth(cur_path, join_idx)
                letter_paths = letter_paths[1:]
                t = max(t, cur_path[-1][3])
            else:
                shift = t - first[0][3] * tscale
                for lp in letter_paths:
                    for p in lp:
                        p[3] = round(shift + p[3] * tscale, 4)
                cur_path = list(first)
                letter_paths = letter_paths[1:]
                paths.append(cur_path)
                t = max(t, cur_path[-1][3])
            for extra in letter_paths:
                paths.append(extra)
                cur_path = extra
                t = max(t, extra[-1][3])
            prev_exit_pt = (cur_path[-1][0], cur_path[-1][1])
            bbox = (min(xs_all), max(xs_all))
            exit_x = prev_exit_pt[0]
            CAP = {'ا': 0.5, 'ل': 1.1, 'ب': 1.15, 'ت': 1.1, 'ث': 1.1, 'ن': 1.5, 'ي': 1.3,
                   'ف': 1.1, 'ق': 1.4, 'س': 2.2, 'ش': 2.2, 'ص': 1.9, 'ض': 1.9, 'م': 1.3,
                   'ه': 1.15, 'و': 1.1, 'ر': 0.9, 'ز': 0.9, 'د': 0.9, 'ذ': 0.9, 'ج': 1.5,
                   'ح': 1.5, 'خ': 1.5, 'ع': 1.5, 'غ': 1.5, 'ط': 1.3, 'ظ': 1.3, 'ك': 1.3,
                   'ة': 1.2, 'ى': 1.3}
            adv = min(max(0.18, cursor_x - exit_x), CAP.get(letter, 1.4))
            adv = max(adv, (cursor_x - min(xs_all)) - 0.22)
            if debug:
                print(f"  {letter} {tp} cursor={cursor_x:.2f} entry_x={entry_x:.2f} "
                      f"xs=[{min(xs_all):.2f},{max(xs_all):.2f}] exit={exit_x:.2f} "
                      f"adv={adv:.2f} merge={merge}")
            cursor_x -= adv + 0.02
            spec = list(mspec)
            if li in shadda:
                spec.append(('shadda',))
            paw_marks.append((li, letter, spec, s, bbox, ox, oy, sc, sx, cosr, sinr, off))
            t += rng.uniform(0.015, 0.045)
        # dots phase after the PAW body (human habit)
        for (li, letter, spec, s, bbox, ox, oy, sc, sx, cosr, sinr, off) in paw_marks:
            has_pool_dots = any(sp[0] == 'dots' for sp in spec)
            if s['marks'] and not has_pool_dots and letter != 'ي':
                for m in s['marks']:
                    t += rng.uniform(0.05, 0.10)
                    pts = []
                    for p in m:
                        x = p[0] * sx
                        y = p[1] * sc
                        xr = x * cosr - y * sinr
                        yr = x * sinr + y * cosr
                        pts.append([round(ox + xr, 4), round(oy + yr, 4), p[2],
                                    round(t + p[3] * TIME_SCALE, 4)])
                    paths.append(pts)
                    t = max(p[3] for p in pts)
            for sp in spec:
                if sp[0] == 'dots':
                    dp, t = _place_dots(sp[1], sp[2], letter, bbox, rng, t)
                    paths.extend(dp)
                elif sp[0] in ('hamza', 'hamza_below', 'madda') and HAMZAS:
                    hz = rng.choice(HAMZAS)
                    bcx = (bbox[0] + bbox[1]) / 2
                    top = min(p[1] for st in s['body'] for p in st) * sc + oy
                    bot = max(p[1] for st in s['body'] for p in st) * sc + oy
                    cy = bot + 0.30 if sp[0] == 'hamza_below' else top - 0.32
                    t += rng.uniform(0.06, 0.11)
                    pts = [[round(bcx + p[0], 4), round(cy + p[1], 4), p[2],
                            round(t + p[3] * TIME_SCALE, 4)] for p in hz]
                    paths.append(pts)
                    t = max(p[3] for p in pts)
                elif sp[0] == 'shadda' and SHADDA:
                    bcx = (bbox[0] + bbox[1]) / 2
                    t += rng.uniform(0.06, 0.11)
                    pts = [[round(bcx + p[0], 4), round(-1.32 + p[1], 4), p[2],
                            round(t + p[3] * TIME_SCALE, 4)] for p in SHADDA]
                    paths.append(pts)
                    t = max(p[3] for p in pts)
    xs = [p[0] for st in paths for p in st]
    if xs:
        mx = max(xs)
        if mx > 0:
            paths = [[[p[0] - mx, p[1], p[2], p[3]] for p in st] for st in paths]
            xs = [p[0] for st in paths for p in st]
    # resample + light smoothing per path (uniform segments for the client)
    paths = [_smooth(_resample(p, RESAMPLE_STEP), passes=2) for p in paths if len(p) >= 2]
    width = (max(xs) - min(xs)) if xs else 0
    return {'paths': paths, 'width': width, 'dur': t}


# ---------- board conversion ----------

def _smoothstep(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


def _to_board(paths_local, xh_px, thick):
    out = []
    for st in paths_local:
        # arc fractions for touchdown/liftoff taper
        total = 0.0
        lens = []
        for i in range(1, len(st)):
            d = math.hypot(st[i][0] - st[i - 1][0], st[i][1] - st[i - 1][1])
            lens.append(d)
            total += d
        pts = []
        acc = 0.0
        Fs = [p[2] for p in st]
        for i, p in enumerate(st):
            if i > 0:
                acc += lens[i - 1]
            frac = acc / total if total > 0 else 0.0
            f = Fs[i]
            if 0 < i < len(Fs) - 1:
                f = (Fs[i - 1] + 2 * Fs[i] + Fs[i + 1]) / 4.0
            taper = min(0.45 + 0.55 * _smoothstep(frac / 0.08),
                        0.5 + 0.5 * _smoothstep((1 - frac) / 0.08))
            w = thick * (0.55 + 0.95 * max(0.0, min(1.0, f))) * taper
            pts.append([round(p[0] * xh_px, 1), round(p[1] * xh_px, 1),
                        round(w, 2), round(p[3] * 1000.0, 1)])
        out.append(pts)
    return out


_cache = {}


def word_paths(word, xh_px, thick):
    """(paths, width_px, dur_ms) in board px, entry at x=0. Cached per word."""
    key = (word, round(xh_px, 1), round(thick, 2))
    if key in _cache:
        return _cache[key]
    seed = int(hashlib.sha256(word.encode()).hexdigest()[:8], 16)
    comp = compose_word(word, random.Random(seed))
    if comp is None:
        result = _centerline_paths(word, xh_px, thick)
    else:
        paths = _to_board(comp['paths'], xh_px, thick)
        dur = max((p[-1][3] for p in paths if p), default=0.0)
        result = (paths, comp['width'] * xh_px, dur)
    _cache[key] = result
    return result


def word_width(word, xh_px):
    seed = int(hashlib.sha256(word.encode()).hexdigest()[:8], 16)
    comp = compose_word(word, random.Random(seed))
    if comp is not None:
        return comp['width'] * xh_px
    return _centerline_paths(word, xh_px, 1.0)[1]


# ---------- centerline fallback (Aref Ruqaa skeleton) ----------

_cl_font = None
_cl_xh_ratio = None


def _centerline_paths(word, xh_px, thick):
    global _cl_font, _cl_xh_ratio
    from strokes_v2 import load_font, word_strokes_v2
    font_path = os.path.join(_DIR, "..", "fonts", "ArefRuqaa-Regular.ttf")
    if _cl_font is None:
        _cl_font = load_font(font_path)
        from fontTools.ttLib import TTFont
        tt = TTFont(font_path)
        upem = tt['head'].unitsPerEm
        gs = tt.getGlyphSet()
        # x-height proxy: yMax of isolated beh body
        g = gs[tt.getBestCmap()[0x0628]]
        _cl_xh_ratio = (g.yMax if hasattr(g, 'yMax') else upem * 0.5) / upem
        if not (0.2 < _cl_xh_ratio < 0.9):
            _cl_xh_ratio = 0.5
    strokes, baseline, pad, adv, h = word_strokes_v2(_cl_font, font_path, word, px_per_em=600)
    # strokes px at 600/em; scale so font x-height == xh_px
    f = xh_px / (600.0 * _cl_xh_ratio)
    paths = []
    for s in strokes:
        pts = [[round(-(adv - (p[0] - pad)) * f, 1), round((p[1] - baseline) * f, 1),
                round(max(1.2, thick * (0.6 + 0.5 * min(1.0, p[2] / 30.0))), 2),
                round(p[3] * 1.25, 1)] for p in s]
        if len(pts) >= 2:
            paths.append(pts)
    dur = max((p[-1][3] for p in paths if p), default=0.0)
    return paths, adv * f, dur
