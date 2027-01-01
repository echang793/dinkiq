"""Who is who, by shirt colour.

Players walk out of the picture between points and come back under a new tracker id, far too late for
tracking.TrackIndex's position stitching. Each fragment carries a median chest colour (sampled in the one decode),
and that decides whose it is. Every function returns None when colour can't settle it (not recorded, or shirts too
alike); the caller then keeps the position stitching.
"""

import numpy as np

from court import NET_Y, CourtCalibration, on_court_mask
from tracking import BEHIND_BASELINE_FT, SHIRT_COLS, STITCH_OVERLAP, TrackIndex, feet_px

# Lightness counts for little: the same shirt moves between
# sun and shade. Measured on one recording: your own fragments sit within ~5 of each other, the
# opponent ~20 away. Re-check against more footage.
SHIRT_L_WEIGHT = 0.3
SHIRT_SAME = 12.0            # further than this from your shirt is not you
SHIRT_MIN_CONTRAST = 12.0    # players' shirts closer than this can't be told apart
SHIRT_MIN_FRAMES = 5
FRAGMENT_ON_COURT = 0.5
SIDE_MEMORY = 600            # frames: how long "that side of the net is ours" stays good without a teammate in view


def _shirt_distance(a, b) -> float:
    return float(np.sqrt((SHIRT_L_WEIGHT * (a[0] - b[0])) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2))


def _fragments(idx: TrackIndex, calib: CourtCalibration) -> dict[int, dict]:
    """Per tracker id with a readable shirt: its colour, span, time on this court and side of the net."""
    frags: dict[int, dict] = {}
    if not set(SHIRT_COLS) <= set(idx.df.columns):
        return frags
    for tid, g in idx.by_id.items():
        seen = g[list(SHIRT_COLS)].dropna()
        if len(seen) < SHIRT_MIN_FRAMES:
            continue
        pts = calib.to_court(feet_px(g))
        on = on_court_mask(pts, margin=4.0, margin_y=BEHIND_BASELINE_FT)
        frags[tid] = {"lab": seen.median().to_numpy(dtype=float), "n": int(on.sum()), "on": float(on.mean()),
                      "f0": int(g["frame"].iloc[0]), "f1": int(g["frame"].iloc[-1]),
                      "side": float(np.sign(np.median(pts[:, 1]) - NET_Y))}
    return frags


def _shared(a: dict, b: dict) -> int:
    """Frames two fragments are on screen together; negative = the gap between them."""
    return min(a["f1"], b["f1"]) - max(a["f0"], b["f0"])


def singles_chains(idx: TrackIndex, calib: CourtCalibration, subject_id: int) -> tuple[list[int], list[int]] | None:
    """(your fragments, the opponent's fragments) over the whole video, by shirt colour.

    Players walk out of the picture between points and come back under a new id, far too late for
    position stitching. Every fragment that is mostly on this court goes to whichever of the two shirts
    it is closer to; two fragments on screen together are never the same person. None when colour can't
    settle it (not recorded, or both in similar shirts): the caller keeps position stitching."""
    frags = _fragments(idx, calib)
    if subject_id not in frags:
        return None
    mine = frags[subject_id]["lab"]
    playing = {t: f for t, f in frags.items() if t == subject_id or f["on"] >= FRAGMENT_ON_COURT}
    # the opponent's shirt: the most-seen on-court colour that clearly isn't yours
    others = [f for t, f in playing.items() if _shirt_distance(f["lab"], mine) > SHIRT_MIN_CONTRAST]
    if not others:
        return None
    theirs = max(others, key=lambda f: f["n"])["lab"]

    def claim(cands: list[tuple[float, int]], taken: list[int]) -> list[int]:
        """Best match first; a fragment that shares screen time with one already claimed is refused."""
        for _, t in sorted(cands):
            f = playing[t]
            if all(min(f["f1"], playing[o]["f1"]) - max(f["f0"], playing[o]["f0"]) <= STITCH_OVERLAP for o in taken):
                taken.append(t)
        return taken

    me_cands, opp_cands = [], []
    for t, f in playing.items():
        if t == subject_id:
            continue
        dm, do = _shirt_distance(f["lab"], mine), _shirt_distance(f["lab"], theirs)
        if dm <= SHIRT_SAME and dm < do:
            me_cands.append((dm, t))
        elif do < dm:
            opp_cands.append((-f["n"], t))      # their shirt may read very differently in sun and shade: longest first
    me = claim(me_cands, [subject_id])
    return me, claim(opp_cands, [])


def team_chains(idx: TrackIndex, calib: CourtCalibration, subject: int, partner: int) -> dict[str, list[int]] | None:
    """Your fragments and your partner's, in doubles. Partners share a side of the net, so where an opponent wears
    the same colour as one of you, a fragment only counts if it is on your side at that time."""
    frags = _fragments(idx, calib)
    if subject not in frags or partner not in frags:
        return None
    shirt = {"subject": frags[subject]["lab"], "partner": frags[partner]["lab"]}
    if _shirt_distance(shirt["subject"], shirt["partner"]) < SHIRT_MIN_CONTRAST:
        return None
    team = {"subject": [subject], "partner": [partner]}
    rest = {t: f for t, f in frags.items() if t not in (subject, partner) and f["on"] >= FRAGMENT_ON_COURT}

    def lookalike(name: str) -> bool:
        """Is somebody across the net, seen together with either of you, in this colour too?"""
        return any(_shirt_distance(f["lab"], shirt[name]) <= SHIRT_MIN_CONTRAST and _shared(f, frags[s]) > STITCH_OVERLAP
                   and f["side"] == -frags[s]["side"] for f in rest.values() for s in (subject, partner))

    def our_side(f: dict) -> float | None:
        near = max((frags[t] for ids in team.values() for t in ids), key=lambda o: _shared(f, o))
        return near["side"] if _shared(f, near) >= -SIDE_MEMORY else None

    unsure = {name: lookalike(name) for name in team}
    changed = True
    while changed:                      # a fragment placed for one of you can vouch for the other's side
        changed = False
        for name in sorted(team, key=lambda n: unsure[n]):
            other = "partner" if name == "subject" else "subject"
            for d, t in sorted((_shirt_distance(f["lab"], shirt[name]), t) for t, f in rest.items()):
                f = rest[t]
                if (d > SHIRT_SAME or d >= _shirt_distance(f["lab"], shirt[other])
                        or any(_shared(f, frags[o]) > STITCH_OVERLAP for o in team[name])
                        or (unsure[name] and our_side(f) != f["side"])):
                    continue
                team[name].append(t)
                del rest[t]
                changed = True
    return team


def opponent_chains(idx: TrackIndex, chains: list[list[int]]) -> list[list[int]] | None:
    """Position chains across the net (best first), joined into two people by shirt."""
    people: list[dict] = []
    for ids in chains:
        g = idx.frame_for(ids)
        seen = g[list(SHIRT_COLS)].dropna() if set(SHIRT_COLS) <= set(g.columns) else g.iloc[:0]
        if len(seen) < SHIRT_MIN_FRAMES:
            continue
        lab, span = seen.median().to_numpy(dtype=float), {"f0": int(g["frame"].min()), "f1": int(g["frame"].max())}
        near = min(people, key=lambda p: _shirt_distance(p["lab"], lab), default=None)
        d = _shirt_distance(near["lab"], lab) if near else float("inf")
        if d <= SHIRT_SAME:
            if any(_shared(s, span) > STITCH_OVERLAP for s in near["spans"]):
                if len(people) < 2:
                    return None         # two people at once in one colour: matching shirts
                continue
            near["ids"] += ids
            near["spans"].append(span)
        elif len(people) < 2 and d > SHIRT_MIN_CONTRAST:
            people.append({"lab": lab, "ids": list(ids), "spans": [span]})
    return [p["ids"] for p in people] if len(people) == 2 else None
