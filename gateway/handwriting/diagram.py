#!/usr/bin/env python3
"""Author the mitral valve diagram as pen strokes (no images). Board coords 1600x2400."""
import json, math
from PIL import Image, ImageDraw

def bez(p0, p1, p2, p3, n=40):
    pts = []
    for i in range(n + 1):
        t = i / n
        mt = 1 - t
        x = mt**3*p0[0] + 3*mt*mt*t*p1[0] + 3*mt*t*t*p2[0] + t**3*p3[0]
        y = mt**3*p0[1] + 3*mt*mt*t*p1[1] + 3*mt*t*t*p2[1] + t**3*p3[1]
        pts.append((x, y))
    return pts

def line(p0, p1, n=20):
    return [(p0[0] + (p1[0]-p0[0])*i/n, p0[1] + (p1[1]-p0[1])*i/n) for i in range(n+1)]

def arc(cx, cy, rx, ry, a0, a1, n=40):
    return [(cx + rx*math.cos(a0 + (a1-a0)*i/n), cy + ry*math.sin(a0 + (a1-a0)*i/n)) for i in range(n+1)]

def arrow(p0, p1, head=26, spread=0.5):
    """Shaft + two head strokes."""
    shaft = line(p0, p1, 24)
    ang = math.atan2(p1[1]-p0[1], p1[0]-p0[0])
    h1 = line(p1, (p1[0] - head*math.cos(ang-spread), p1[1] - head*math.sin(ang-spread)), 8)
    h2 = line(p1, (p1[0] - head*math.cos(ang+spread), p1[1] - head*math.sin(ang+spread)), 8)
    return [shaft, h1, h2]

# Diagram geometry (center x=800). Atrium top chamber, valve ring y=980, ventricle below.
CX = 800
# Atrium: rounded chamber outline (open at bottom into valve)
atrium = (bez((560, 980), (520, 760), (600, 600), (800, 590)) +
          bez((800, 590), (1000, 600), (1080, 760), (1040, 980))[1:])
# Ventricle: larger chamber below
ventricle = (bez((560, 980), (540, 1250), (640, 1420), (800, 1430)) +
             bez((800, 1430), (960, 1420), (1060, 1250), (1040, 980))[1:])
# Valve ring (annulus) short ticks at y=980
ring_l = line((560, 980), (640, 980), 10)
ring_r = line((960, 980), (1040, 980), 10)
# Leaflets (normal, open): two curved leaflets hanging into ventricle, tips apart
leaflet_l = bez((640, 980), (700, 1030), (730, 1090), (745, 1150))
leaflet_r = bez((960, 980), (900, 1030), (870, 1090), (855, 1150))
# Stenotic leaflets: thickened, tips close together, small orifice
leaflet_l_s = bez((640, 980), (720, 1010), (770, 1060), (788, 1120))
leaflet_r_s = bez((960, 980), (880, 1010), (830, 1060), (812, 1120))
# Blood flow arrow through valve (normal, wide)
flow_normal = arrow((800, 760), (800, 1080), head=34)
# Restricted flow: thin arrow + squeeze marks
flow_restricted = arrow((800, 820), (800, 1060), head=24)
# Enlarged atrium outline (dashed effect via short segments)
enlarged = []
for i in range(24):
    a0 = math.pi + i * (math.pi / 24)
    a1 = a0 + (math.pi / 24) * 0.55
    seg = arc(800, 980, 330, 470, a0, a1, 6)
    enlarged.append(seg)
# Pressure up arrow inside atrium (offset left so it never overlaps the flow arrow)
pressure_arrow = arrow((690, 930), (690, 720), head=30)

diagram = {
    "atrium": [atrium],
    "ventricle": [ventricle],
    "ring": [ring_l, ring_r],
    "leaflets_normal": [leaflet_l, leaflet_r],
    "leaflets_stenotic": [leaflet_l_s, leaflet_r_s],
    "flow_normal": flow_normal,
    "flow_restricted": flow_restricted,
    "atrium_enlarged": enlarged,
    "pressure_arrow": pressure_arrow,
}

def render(diagram, path, stenotic=False, enlarged_on=False):
    img = Image.new("RGB", (1600, 1600), (250, 248, 240))
    d = ImageDraw.Draw(img)
    def draw_strokes(strokes, color, w=7):
        for s in strokes:
            pts = [(x, y - 500) for x, y in s]
            if len(pts) >= 2:
                d.line(pts, fill=color, width=w, joint="curve")
    draw_strokes(diagram["atrium"], (25, 25, 110))
    draw_strokes(diagram["ventricle"], (25, 25, 110))
    draw_strokes(diagram["ring"], (25, 25, 110), 10)
    draw_strokes(diagram["leaflets_stenotic" if stenotic else "leaflets_normal"], (160, 40, 40), 8)
    draw_strokes(diagram["flow_restricted" if stenotic else "flow_normal"], (30, 120, 60), 8)
    if enlarged_on:
        draw_strokes(diagram["atrium_enlarged"], (150, 100, 20), 5)
        draw_strokes(diagram["pressure_arrow"], (150, 100, 20), 8)
    img.save(path)
    print("saved", path)

if __name__ == "__main__":
    render(diagram, "handwriting/diagram_normal.png", stenotic=False)
    render(diagram, "handwriting/diagram_stenotic.png", stenotic=True, enlarged_on=True)
    json.dump({k: [[[round(x,1), round(y,1)] for x, y in s] for s in v] for k, v in diagram.items()},
              open("handwriting/diagram.json", "w"))
