"""Structure detector for board turns (quality gate 3).

Every step must carry marks + speech; every mark must carry paths with at
least 2 points; all coordinates inside board bounds. Usage:
  python3 detector.py <turn.json> [more.json ...]
Exit code 0 = clean.
"""
import json
import sys


def check(turn: dict) -> list[str]:
    problems = []
    board = turn.get("board", {})
    w = board.get("width", 1600)
    h = board.get("height", 2400)
    steps = turn.get("steps", [])
    if not steps:
        problems.append("no steps")
    for s in steps:
        idx = s.get("index", "?")
        if not s.get("marks"):
            problems.append(f"step {idx}: no marks")
        if not (s.get("speechText") or "").strip():
            problems.append(f"step {idx}: no speechText")
        for mi, m in enumerate(s.get("marks", [])):
            paths = m.get("paths", [])
            if not paths:
                problems.append(f"step {idx} mark {mi}: no paths")
            for p in paths:
                if len(p) < 2:
                    problems.append(f"step {idx} mark {mi}: degenerate path")
                for pt in p:
                    x, y = (pt[0], pt[1]) if isinstance(pt, list) else (pt["x"], pt["y"])
                    if not (0 <= x <= w and 0 <= y <= h):
                        problems.append(f"step {idx} mark {mi}: out of bounds ({x},{y})")
                        break
    return problems


if __name__ == "__main__":
    failed = False
    for path in sys.argv[1:]:
        turn = json.load(open(path))
        problems = check(turn)
        if problems:
            failed = True
            print(f"{path}: {len(problems)} problems")
            for p in problems[:20]:
                print("  ", p)
        else:
            print(f"{path}: CLEAN ({len(turn['steps'])} steps)")
    sys.exit(1 if failed else 0)
