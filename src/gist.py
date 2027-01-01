"""The one screen worth reading after a match: a takeaway, up to three clips, one drill.

Everything here is something the session actually supports. Win/loss claims need called rallies (by the
ball or by the user), and position claims need live play behind them.
"""

from collections import Counter

from analytics import _rally_moment, action
from points import MY_TEAM, TEAM_OF

MIN_CALLED = 4            # called rallies before the score is worth leading with
MIN_LIVE_S = 30
MIN_HABIT = 3             # errors the same way before it is worth saying


def _s(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _clip(i: int, r: dict, why: str) -> dict:
    return {**_rally_moment(i, r), "why": why}


def _habit(kinds: list[str | None]) -> str:
    """Where most of the errors went, once there are enough of them to call it a habit."""
    kind, n = (Counter(k for k in kinds if k).most_common(1) or [(None, 0)])[0]
    if n < MIN_HABIT or n * 2 <= len(kinds):
        return ""
    return f" You put {'all' if n == len(kinds) else n} of them {'into the net' if kind == 'net' else kind}."


def gist(metrics: dict, events: dict, points: dict, dupr: dict) -> dict:
    outcomes = points.get("outcomes") or []
    rows = [(i, r, outcomes[i] if i < len(outcomes) else {}) for i, r in enumerate(events.get("rallies") or [])]
    rows = [(i, r, o) for i, r, o in rows if not o.get("not_point")]
    unreviewed = sum(1 for _, _, o in rows if o.get("winner", "unknown") == "unknown" and not o.get("corrected"))
    if not rows:
        return {"takeaway": "No rallies were found in this video.",
                "detail": "Rallies are found by the sound of paddle hits: check that the clip has sound and some full points.",
                "clips": [], "drill": None, "unreviewed": 0, "action": {"rallies": 0, "seconds": 0}}

    def team(o):
        return TEAM_OF.get(o.get("winner"), o.get("winner"))

    won = [x for x in rows if team(x[2]) == "my_team"]
    lost = [x for x in rows if team(x[2]) == "opp_team"]
    my_errors = [x for x in lost if x[2].get("unforced_error")
                 and (x[2].get("corrected") or x[2].get("last_hitter") in MY_TEAM)]
    best = max(rows, key=lambda x: (x[1].get("hits") or 0, x[1]["end"] - x[1]["start"]))
    called = len(won) + len(lost)

    live = metrics.get("zone_scope") == "live" and (metrics.get("live_seconds") or 0) >= MIN_LIVE_S
    kitchen = (metrics.get("zone_pct") or {}).get("kitchen") if live else None
    if called >= MIN_CALLED:
        takeaway = f"You won {len(won)} of {called} points."
        if my_errors and len(my_errors) * 2 >= len(lost):
            detail = f"{len(my_errors)} of the {len(lost)} you lost were your own errors, so fewer misses is the quickest gain."
            detail += _habit([x[2].get("error_kind") for x in my_errors])
        elif lost and len(lost) >= len(won):
            detail = f"Only {len(my_errors)} of the {len(lost)} you lost were your own errors: they were mostly won off you."
        else:
            detail = f"Your best rally went {_s(best[1].get('hits') or 0, 'shot')}."
    else:
        short = sum(1 for _, r, _ in rows if (r.get("hits") or 0) <= 4)
        takeaway = f"Your best rally went {_s(best[1].get('hits') or 0, 'shot')}."
        detail = f"{short} of {len(rows)} rallies ended within 4 shots." if short else \
                 f"All {len(rows)} rallies went past 4 shots."
    if kitchen is not None and kitchen < 25:
        detail += f" You were at the kitchen line for {kitchen:.0f}% of live play."

    clips, used = [_clip(best[0], best[1], "Your best rally")], {best[0]}
    for pool, why in ((my_errors, "A point lost to an error"), (won, "A point you won"), (lost, "A point you lost"),
                      (rows, "Another long one")):
        left = [x for x in pool if x[0] not in used]
        if left and len(clips) < 3:
            i, r, _ = max(left, key=lambda x: x[1].get("hits") or 0)
            clips.append(_clip(i, r, why))
            used.add(i)
    drills = dupr.get("drills") or []
    play = action(events, points)
    return {"takeaway": takeaway, "detail": detail, "clips": clips, "drill": drills[0] if drills else None,
            "unreviewed": unreviewed,
            "action": {"rallies": len(play), "seconds": round(sum(c["end"] - c["start"] for c in play))}}
