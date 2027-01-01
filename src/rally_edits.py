"""The user's own rally boundaries: trim, join, split.

An edit says "between `from` and `to` the rallies are exactly these `windows`" (all in seconds), so a trim
is one window, a join is one window over two rallies and a split is two. Edits live in corrections.json next to the
point calls, because events.json is rebuilt by every analysis; apply() lays them over whatever it finds.
"""

from pathlib import Path

import numpy as np

import corrections
from jsonio import load_json

MIN_RALLY_S = 0.3
SNAP_S = 2.0        # a boundary this close to a hit is that hit: clips already add a lead-in and a follow-through


class BadEdit(ValueError):
    """The edit makes no sense: no length, or outside the rally or the video."""


class Overlap(BadEdit):
    """The edit runs into a neighbouring rally, or there is no neighbour to join."""


def load(sdir: Path) -> list[dict]:
    data = load_json(sdir / corrections.FILE)
    items = data.get("rallies") if isinstance(data, dict) else None
    return [e for e in items if isinstance(e, dict) and {"from", "to", "windows"} <= set(e)] if isinstance(items, list) else []


def _rally(window: list[float], hit_times: np.ndarray) -> dict:
    a, b = window
    inside = hit_times[(hit_times >= a - 1e-6) & (hit_times <= b + 1e-6)] if len(hit_times) else np.array([])
    start = float(inside[0]) if len(inside) and inside[0] - a <= SNAP_S else a
    end = float(inside[-1]) if len(inside) and b - inside[-1] <= SNAP_S and inside[-1] > start else b
    return {"start": start, "end": end, "hits": int(len(inside)), "duration": round(end - start, 2), "window": [a, b]}


def apply(detected: list[dict], hit_times: np.ndarray, edits: list[dict]) -> list[dict]:
    """The detected rallies with each edited stretch replaced by the user's windows. New list."""
    kept = [r for r in detected if not any(e["from"] <= (r["start"] + r["end"]) / 2 <= e["to"] for e in edits)]
    return sorted(kept + [_rally(w, hit_times) for e in edits for w in e["windows"]], key=lambda r: r["start"])


def _window(r: dict) -> list[float]:
    return list(r.get("window") or [r["start"], r["end"]])


def _replace(sdir: Path, rallies: list[dict], first: int, last: int, windows: list[list[float]]) -> list[dict]:
    """The stored edits with rallies first..last replaced by `windows`. Edits it touches are folded into one."""
    lo = min(_window(rallies[first])[0], windows[0][0])
    hi = max(_window(rallies[last])[1], windows[-1][1])
    edits, apart = load(sdir), []
    touched = [e for e in edits if e["from"] <= hi and e["to"] >= lo]
    apart = [e for e in edits if e not in touched]
    lo, hi = min([lo, *(e["from"] for e in touched)]), max([hi, *(e["to"] for e in touched)])
    others = [_window(r) for i, r in enumerate(rallies)
              if not first <= i <= last and any(w == _window(r) for e in touched for w in e["windows"])]
    new = {"from": round(lo, 3), "to": round(hi, 3),
           "windows": sorted([round(a, 3), round(b, 3)] for a, b in others + windows)}
    return sorted([*apart, new], key=lambda e: e["from"])


def trim(sdir: Path, rallies: list[dict], i: int, start: float, end: float, duration: float) -> list[dict]:
    if end - start < MIN_RALLY_S:
        raise BadEdit("the end has to come after the start")
    if start < 0 or end > duration + 0.5:
        raise BadEdit("that is outside the video")
    if (i and start <= rallies[i - 1]["end"]) or (i + 1 < len(rallies) and end >= rallies[i + 1]["start"]):
        raise Overlap("that runs into the next rally; join them instead")
    return _replace(sdir, rallies, i, i, [[start, end]])


def join(sdir: Path, rallies: list[dict], i: int) -> list[dict]:
    if i + 1 >= len(rallies):
        raise Overlap("there is no rally after this one")
    return _replace(sdir, rallies, i, i + 1, [[_window(rallies[i])[0], _window(rallies[i + 1])[1]]])


def split(sdir: Path, rallies: list[dict], i: int, at: float) -> list[dict]:
    a, b = _window(rallies[i])
    if not a + MIN_RALLY_S <= at <= b - MIN_RALLY_S:
        raise BadEdit("split somewhere inside the rally")
    return _replace(sdir, rallies, i, i, [[a, at], [round(at + 0.01, 3), b]])


def undo(sdir: Path, rallies: list[dict], i: int) -> list[dict]:
    """Back to what was detected, for the whole stretch this rally's edit covered."""
    a, b = _window(rallies[i])
    return [e for e in load(sdir) if not (e["from"] <= (a + b) / 2 <= e["to"])]


def carry(old: list[dict], new: list[dict], calls: list[dict], notes: dict[str, str]) -> tuple[list[dict], dict[str, str]]:
    """Point calls and clip notes moved onto the new rallies. A call is about how the rally ENDED, so it follows
    the end; a note stays with the rally that covers most of what it was written on."""
    def owner(r: dict, by_end: bool) -> int | None:
        if by_end:
            mid = r["end"]
            hit = [k for k, n in enumerate(new) if n["start"] - 0.5 <= mid <= max(n["end"], _window(n)[1]) + 0.5]
            if hit:
                return hit[-1]
        over = [(min(r["end"], n["end"]) - max(r["start"], n["start"]), k) for k, n in enumerate(new)]
        best = max(over, default=(-1.0, None))
        return best[1] if best[0] >= 0 else None

    moved: dict[int, dict] = {}
    for c in sorted(calls, key=lambda c: c["start"]):
        r = min(old, key=lambda r: abs(r["start"] - c["start"]), default=None)
        k = owner(r, True) if r and abs(r["start"] - c["start"]) <= corrections.START_TOL_S else None
        if k is not None:
            moved[k] = {**c, "start": round(float(new[k]["start"]), 2)}       # of two joined, the later call decides
    texts: dict[str, str] = {}
    for key, text in notes.items():
        i = int(key) if key.isdigit() else -1
        k = owner(old[i], False) if 0 <= i < len(old) else None
        if k is not None:
            texts[str(k)] = f"{texts[str(k)]} / {text}" if str(k) in texts else text
    return list(moved.values()), texts
