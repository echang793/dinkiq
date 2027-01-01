"""Following the ball, by its colour, from the original upload.

A pickleball is a few pixels wide and phones store colour at half resolution, so in the 720p analysis
video its colour is ~2 px across and mostly gone. Read at 1080p with full colour it is a clean moving
yellow speck. The steps:

  scan()      moving yellow specks in every frame (the one slow step; cached as ball_cands.parquet)
  follow()    smooth runs of specks -> the single best path of ball-coloured flights
  turns()     where that path changes direction sharply
  sync()      do those turns line up with the paddle and bounce sounds? The proof that it IS the ball,
              and the measure of how late this phone records sound
  contacts()  which turns are bounces, which are hits, and whose
  hits() / rallies()   the sounds re-read with that knowledge

Everything after scan() is in the 720p video's pixels and real frames, like the other tracks. A path that
sync() can't confirm is not used at all: the older detector in ball.py takes over, behind its own gates.
Limits: the camera must stand still, and the ball must be yellow, green or orange (not white or pink).
Constants come from one recording; re-check them against more footage.
"""

import bisect
import subprocess
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

from court import COURT_L, NET_Y, CourtCalibration
from points import MY_TEAM, TEAM_OF
from tracking import feet_px

FPS = 30.0
CANDS = "ball_cands.parquet"
SCAN_HEIGHT = 1080
CAND_COLUMNS = ["frame", "x", "y", "area", "cb", "cr"]
BALL_COLUMNS = ["frame", "x", "y", "seg"]
TURN_COLUMNS = ["t", "x", "y", "kind", "ax", "ay", "bx", "by"]

# scan
MIN_DROP = 12               # how much yellower than 2 frames before AND after (Cb levels)
MAX_SPECK_PX, MAX_SPECK_SIDE = 500, 50     # at 1080p
MAX_SPECKS = 400            # more than this in one frame is a camera move or a cut, not a ball
# runs of specks (720p px per frame)
MIN_RUN, MAX_MISSED, MAX_STEP_PX = 4, 2, 75.0
MAX_PULL = 4.0              # downward acceleration a flight may have
# the path
SURE = {"net": 200, "speed": 9.0, "res": 2.5, "n": 10}     # flights nothing but a ball makes: they teach the colour
MIN_SURE = 3
MIN_FLIGHT_SPEED = 3.0
COLOUR_SHARE, COLOUR_COS = 0.3, 0.85       # shade fades the ball's colour but keeps its hue
LOST_COST = 5.0             # starting again somewhere unconnected
MAX_LINK_GAP = 14
# turns and contacts
MAX_TURN_GAP = 20           # frames the ball may be hidden (behind the hitter) at a turn
REACH = 1.0                 # body-heights from a player that still counts as at their paddle
MIN_CONTACT_HEIGHT = 0.12   # of body height above the feet; lower is the ground
HEARD_S = 0.09
LAUNCH_SPEED = 5.0
# sync
SYNC_RANGE_S, SYNC_WINDOW_S = 0.5, 0.05
MIN_SYNCED, MIN_SYNC_RATE, MIN_SYNC_SIGMA = 8, 0.35, 5.0      # sigma: above what unrelated sounds do by luck
# hits and rallies
SAME_HIT_S = 0.25
DOUBLE_TOUCH_S = 0.6        # the same side "hitting" again this soon is the same stroke
RALLY_GAP_S = 3.0           # the ball is accounted for, so less silence than events.RALLY_GAP_S is needed

# into the net (feet along the court)
NET_WATCH_S = 2.0
NET_REACH_FT, NET_PAST_FT = 3.0, 1.0
# a point starts with a serve: the first hitter's feet are about 22 ft from the net (measured 20.5-27 over 16 serves;
# 2.7-14.7 in the 4 that were something else)
SERVE_MIN_FT = 17.0
INCOMING_S = 2.5            # how long before a hit the ball may have come over the net


# ---- scan ----

def _frames(src: Path, w: int, h: int):
    """Every frame as (3, h, w) Y/Cb/Cr, re-timed exactly like ingest re-times video.mp4, so frame n here
    is frame n there. Raises when ffmpeg fails: half a ball track must not pass for a whole one."""
    size = w * h * 3
    cmd = ["ffmpeg", "-loglevel", "error", "-hwaccel", "auto", "-i", str(src), "-an", "-vf", f"scale={w}:{h}:flags=area",
           "-fps_mode", "cfr", "-r", str(int(FPS)), "-pix_fmt", "yuv444p", "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=size)
    n = 0
    try:
        while len(buf := p.stdout.read(size)) == size:
            n += 1
            yield np.frombuffer(buf, np.uint8).reshape(3, h, w)
        if p.wait() != 0 or n == 0:
            raise RuntimeError(f"ffmpeg could not read {src.name} (exit {p.returncode}, {n} frames)")
    finally:
        p.stdout.close()
        if p.poll() is None:
            p.kill()
            p.wait()


def scan(src: Path, width: int, height: int) -> pd.DataFrame:
    """Specks that are yellower than the same spot two frames earlier and two frames later.
    `width` x `height` is the analysis video's size: positions come back in its pixels."""
    h = SCAN_HEIGHT
    w = round(width * h / height / 2) * 2
    sx, sy = width / w, height / h
    window: list[np.ndarray] = []
    rows = []
    for n, f in enumerate(_frames(src, w, h)):
        window.append(f)
        if len(window) < 5:
            continue
        before, now, after = window[0], window[2], window[4]
        window.pop(0)
        drop = cv2.subtract(cv2.min(before[1], after[1]), now[1])
        mask = cv2.compare(drop, MIN_DROP, cv2.CMP_GE)
        if not cv2.countNonZero(mask):
            continue
        k, labels, stats, centres = cv2.connectedComponentsWithStats(mask)
        if k > MAX_SPECKS:
            continue
        for i in range(1, k):
            x, y, bw, bh, area = stats[i]
            if area < 3 or area > MAX_SPECK_PX or max(bw, bh) > MAX_SPECK_SIDE:
                continue
            strength = np.where(labels[y:y + bh, x:x + bw] == i, drop[y:y + bh, x:x + bw], 0)
            jy, jx = np.unravel_index(int(np.argmax(strength)), strength.shape)
            rows.append((n - 2, centres[i][0] * sx, centres[i][1] * sy, area * sx * sy,
                         float(now[1][y + jy, x + jx]) - 128.0, float(now[2][y + jy, x + jx]) - 128.0))
    return pd.DataFrame(rows, columns=CAND_COLUMNS)


# ---- specks -> the ball's path ----

def _runs(F: np.ndarray, P: np.ndarray) -> list[list[int]]:
    """Smooth runs: from each pair of neighbouring specks, keep adding the speck the motion predicts."""
    by: dict[int, list[int]] = {}
    for i, f in enumerate(F):
        by.setdefault(int(f), []).append(i)
    used: set[tuple[int, int]] = set()
    runs = []
    for f in sorted(by):
        for i in by[f]:
            for j in by.get(f + 1, ()):
                v = P[j] - P[i]
                if (i, j) in used or not 1.0 <= np.hypot(*v) <= MAX_STEP_PX:
                    continue
                run, missed, pull = [i, j], 0, 0.0
                while missed <= MAX_MISSED:
                    last, dt = run[-1], missed + 1
                    want = P[last] + v * dt + np.array([0.0, pull * dt * dt / 2])
                    gate = (3.0 + 0.10 * np.hypot(*v)) * (1 + 0.4 * missed) + (4.0 if len(run) == 2 else 0.0)
                    d, k = min(((float(np.hypot(*(P[k] - want))), k) for k in by.get(int(F[last]) + dt, ())),
                               default=(np.inf, -1))
                    if d > gate:
                        missed += 1
                        continue
                    if not missed:
                        used.add((last, k))
                    run.append(k)
                    missed = 0
                    idx = run[-6:]
                    t = F[idx] - F[k]
                    if len(idx) >= 5:
                        c2, vy, _ = np.polyfit(t, P[idx, 1], 2)
                        pull = float(np.clip(2 * c2, -0.5, MAX_PULL))
                    else:
                        vy, pull = np.polyfit(t, P[idx, 1], 1)[0], 0.0
                    v = np.array([np.polyfit(t, P[idx, 0], 1)[0], vy])
                if len(run) >= MIN_RUN:
                    runs.append(run)
    return runs


def _describe(F, P, C, runs) -> pd.DataFrame:
    rows = []
    for r in runs:
        t, (x, y) = F[r] - F[r[0]], P[r].T
        deg = min(2, len(r) - 2)
        fy = np.polyfit(t, y, deg)
        res = np.sqrt(np.mean((y - np.polyval(fy, t)) ** 2 + (x - np.polyval(np.polyfit(t, x, deg), t)) ** 2))
        rows.append((F[r[0]], F[r[-1]], len(r), np.hypot(x[-1] - x[0], y[-1] - y[0]),
                     np.hypot(np.diff(x), np.diff(y)).sum() / max(1, t[-1]), fy[0] if deg == 2 else 0.0, res,
                     *np.median(C[r], axis=0)))
    return pd.DataFrame(rows, columns=["f0", "f1", "n", "net", "speed", "pull", "res", "cb", "cr"])


def follow(cands: pd.DataFrame) -> pd.DataFrame:
    """The ball's path: frame, x, y, seg (one seg per smooth flight), at most one position per frame.
    Empty when nothing in the video moves like a ball."""
    empty = pd.DataFrame(columns=BALL_COLUMNS).astype({"frame": int, "x": float, "y": float, "seg": int})
    if not len(cands):
        return empty
    F, P = cands["frame"].to_numpy(int), cands[["x", "y"]].to_numpy(float)
    runs = _runs(F, P)
    if not runs:
        return empty
    T = _describe(F, P, cands[["cb", "cr"]].to_numpy(float), runs)
    sure = T[(T.net >= SURE["net"]) & (T.speed >= SURE["speed"]) & (T.res < SURE["res"]) & (T.n >= SURE["n"]) & (T.pull > 0)]
    if len(sure) < MIN_SURE:
        return empty
    colour = np.array([sure.cb.median(), sure.cr.median()])
    size, strength = float(np.hypot(*colour)), np.hypot(T.cb, T.cr)
    hue = (T.cb * colour[0] + T.cr * colour[1]) / np.maximum(strength * size, 1e-6)
    ok = ((strength >= COLOUR_SHARE * size) & (hue >= COLOUR_COS) & (T.speed >= MIN_FLIGHT_SPEED)
          & (T.res < 3.0 + 0.15 * T.speed)).to_numpy()
    f0, f1, speed = T.f0.to_numpy(), T.f1.to_numpy(), T.speed.to_numpy()
    worth = T.n.to_numpy() * np.minimum(1.0, speed / 6.0) - 2.0

    # the best chain of flights that don't overlap in time (one ball), preferring ones that join up
    order = sorted(np.flatnonzero(ok), key=lambda i: f1[i])
    ends = [f1[i] for i in order]
    score: dict[int, float] = {}
    prev: dict[int, int | None] = {}
    top: list[tuple[float, int]] = []          # best chain ending at or before each position in `order`
    for q, i in enumerate(order):
        before = bisect.bisect_right(ends, f0[i] + 1, 0, q)
        s, b = 0.0, None
        if before and top[before - 1][0] - LOST_COST > s:
            s, b = top[before - 1][0] - LOST_COST, top[before - 1][1]
        for r in range(before - 1, -1, -1):
            j = order[r]
            gap = f0[i] - f1[j]
            if gap > MAX_LINK_GAP:
                break
            if np.hypot(*(P[runs[i][0]] - P[runs[j][-1]])) > 10 + 1.3 * max(speed[i], speed[j]) * max(gap, 1):
                continue
            if (joined := score[j] - 0.15 * max(gap, 0) - 0.5) > s:
                s, b = joined, j
        score[i], prev[i] = s + worth[i], b
        top.append(max(top[-1], (score[i], i)) if top else (score[i], i))
    chain, i = [], top[-1][1] if top else None
    while i is not None:
        chain.append(i)
        i = prev[i]
    rows = [(int(F[k]), P[k, 0], P[k, 1], s) for s, r in enumerate(reversed(chain)) for k in runs[r]]
    return pd.DataFrame(rows, columns=BALL_COLUMNS).drop_duplicates("frame", keep="last").reset_index(drop=True) if rows else empty


# ---- turns ----

def turns(ball: pd.DataFrame) -> pd.DataFrame:
    """Where one flight becomes the next: time, place, velocity before (ax, ay) and after (bx, by).
    kind: 'reverse' (left-right direction flips), 'bounce' (down becomes up), 'start' (out of nowhere), 'turn'."""
    def speed_at(g: pd.DataFrame, end: bool) -> tuple[float, float]:
        """Velocity at the very end (or start) of a flight; gravity has to be in the fit to get it right."""
        d = g.tail(6) if end else g.head(6)
        t = d["frame"] - d["frame"].iloc[-1 if end else 0]
        return float(np.polyfit(t, d["x"], 1)[0]), float(np.polyfit(t, d["y"], 2 if len(d) >= 5 else 1)[-2])

    rows = []
    last = None
    for _, g in ball.groupby("seg"):
        if len(g) < MIN_RUN:
            continue
        bx, by = speed_at(g, False)
        f, x, y = int(g["frame"].iloc[0]), float(g["x"].iloc[0]), float(g["y"].iloc[0])
        gap = f - int(last["frame"].iloc[-1]) if last is not None else 10 ** 6
        if gap > MAX_TURN_GAP:
            rows.append((f / FPS, x, y, "start", 0.0, 0.0, bx, by))
        else:
            ax, ay = speed_at(last, True)
            if ax * bx < 0 and min(abs(ax), abs(bx)) > 1:
                kind = "reverse"
            else:
                kind = "bounce" if ay > 1 and by < -0.5 and gap <= 8 else "turn"
            px, py = float(last["x"].iloc[-1]), float(last["y"].iloc[-1])
            at, tx, ty = gap / 2, (x + px) / 2, (y + py) / 2
            if kind == "bounce":
                # it touched down between two frames, lower than either shows: where the two flights meet
                at = float(np.clip((y - by * gap - py) / (ay - by), 0.0, gap))
                tx, ty = ((px + ax * at) + (x - bx * (gap - at))) / 2, py + ay * at
            rows.append(((f - gap + at) / FPS, tx, ty, kind, ax, ay, bx, by))
        last = g
    return pd.DataFrame(rows, columns=TURN_COLUMNS)


def sync(turn: pd.DataFrame, pops: np.ndarray) -> dict:
    """How late the sound is, and whether the path is real. A ball makes a sound where it turns, so the time
    from turns to sounds piles up at ONE value; anything else spreads evenly. {ok, offset, matched, rate, chance}"""
    t = turn[turn["kind"].isin(["reverse", "bounce"])]["t"].to_numpy(float) if len(turn) else np.array([])
    none = {"ok": False, "offset": 0.0, "matched": 0, "rate": 0.0, "chance": 0.0}
    if not len(t) or not len(pops):
        return none
    gaps = (np.asarray(pops, float)[:, None] - t[None]).ravel()
    grid = np.arange(-SYNC_RANGE_S, SYNC_RANGE_S + 1e-9, 0.01)
    heard = np.array([np.sum(np.abs(gaps - g) <= SYNC_WINDOW_S) for g in grid])
    k = int(np.argmax(heard))
    offset = float(np.median(gaps[np.abs(gaps - grid[k]) <= SYNC_WINDOW_S]))
    chance = float(np.median(heard))
    rate = float(heard[k] / len(t))
    return {"ok": bool(heard[k] >= MIN_SYNCED and rate >= MIN_SYNC_RATE and heard[k] >= chance + MIN_SYNC_SIGMA * max(chance, 1.0) ** 0.5),
            "offset": round(offset, 3), "matched": int(heard[k]), "rate": round(rate, 2),
            "chance": round(chance / len(t), 2)}


# ---- contacts ----

def _nearest(chains: dict[str, pd.DataFrame], t: float, x: float, y: float) -> tuple[float, str | None, float]:
    """(distance in body-heights, who, height above their feet in body-heights) of the closest player."""
    best: tuple[float, str | None, float] = (np.inf, None, 0.0)
    for who, g in chains.items():
        if not len(g):
            continue
        frames = g["frame"].to_numpy()
        i = min(int(np.searchsorted(frames, t * FPS)), len(frames) - 1)
        if i and abs(frames[i - 1] - t * FPS) < abs(frames[i] - t * FPS):
            i -= 1
        if abs(frames[i] - t * FPS) > 8:
            continue
        r = g.iloc[i]
        h = max(1.0, float(r["y2"] - r["y1"]))
        d = float(np.hypot(max(r["x1"] - x, 0.0, x - r["x2"]), max(r["y1"] - y, 0.0, y - r["y2"]))) / h
        if d < best[0]:
            best = (d, who, float(r["y2"] - y) / h)
    return best


def contacts(turn: pd.DataFrame, chains: dict[str, pd.DataFrame], pops: np.ndarray) -> pd.DataFrame:
    """The turns that are a bounce or a hit: t, x, y, kind, who, heard. `pops` must already be in video time."""
    rows = []
    for r in turn.itertuples():
        near = np.abs(pops - r.t) if len(pops) else np.array([np.inf])
        heard = bool(near.min() <= HEARD_S)
        d, who, height = _nearest(chains, r.t, r.x, r.y)
        at_player = d <= REACH and height >= MIN_CONTACT_HEIGHT
        kind = None
        if at_player and (r.kind == "reverse" or (r.kind == "start" and heard and np.hypot(r.bx, r.by) >= LAUNCH_SPEED)
                          or (heard and np.hypot(r.bx - r.ax, r.by - r.ay) >= LAUNCH_SPEED and d <= 0.5 and height > 0.3)):
            kind = "hit"
        elif r.kind == "bounce" and not (d == 0 and height > 0.3):    # at someone's waist it is their arm, not the ground
            kind, who = "bounce", None
        if kind:
            t = float(pops[int(np.argmin(near))]) if heard and kind == "hit" else float(r.t)
            rows.append((t, r.x, r.y, kind, who, heard))
    return pd.DataFrame(rows, columns=["t", "x", "y", "kind", "who", "heard"])


def _in_flight(ball: pd.DataFrame, t: float) -> bool:
    """Is the ball plainly in mid-air (the same smooth flight before and after) at t?"""
    w = ball[(ball["frame"] >= t * FPS - 5) & (ball["frame"] <= t * FPS + 5)]
    return len(w) >= 7 and w["seg"].nunique() == 1


def hits(contact: pd.DataFrame, ball: pd.DataFrame, pops: np.ndarray,
         swings: dict[str, np.ndarray]) -> tuple[np.ndarray, list[str], list[bool]]:
    """Hit times, hitters, and whether each was seen (not just heard). Seen hits come first; a sound adds one only where the ball wasn't seen and
    somebody swung. Sounds that are bounces, or while the ball is in mid-air, are not hits."""
    seen = contact[contact["kind"] == "hit"]
    found = [(float(r.t), str(r.who), True) for r in seen.itertuples()]
    explained = contact["t"].to_numpy(float)
    for p in pops:
        if (len(explained) and np.abs(explained - p).min() <= SAME_HIT_S) or _in_flight(ball, float(p)):
            continue
        d, who = min(((float(np.abs(s - p).min()), w) for w, s in swings.items() if len(s)), default=(np.inf, ""))
        if d <= SAME_HIT_S:
            found.append((float(p), who, False))
    # the ball goes back and forth: a heard-only hit that would be the same side's second in a row is noise
    out: list[tuple[float, str, bool]] = []
    for t, who, sure in sorted(found):
        if out and TEAM_OF.get(who) == TEAM_OF.get(out[-1][1]) and t - out[-1][0] <= RALLY_GAP_S:
            if not sure or t - out[-1][0] < DOUBLE_TOUCH_S and out[-1][2]:
                continue
            if not out[-1][2]:
                out.pop()
        out.append((t, who, sure))
    return np.array([t for t, _, _ in out]), [w for _, w, _ in out], [s for _, _, s in out]


def rallies(hit_times: np.ndarray, hitters: list[str], contact: pd.DataFrame,
            sure: list[bool] | None = None) -> list[dict]:
    """Hits grouped into rallies. A rally is over after a pause, or once the ball has bounced twice with
    nobody hitting it. One side touching the ball by itself is not a rally, and neither are sounds alone."""
    bounce = contact[contact["kind"] == "bounce"]["t"].to_numpy(float) if len(contact) else np.array([])
    groups: list[list[int]] = []
    for i, t in enumerate(hit_times):
        if i:
            since = np.sum((bounce > hit_times[i - 1]) & (bounce < t))
            if t - hit_times[i - 1] <= RALLY_GAP_S and since < 2:
                groups[-1].append(i)
                continue
        groups.append([i])
    out = []
    for g in groups:
        sides = {hitters[i] in MY_TEAM for i in g if hitters[i] in TEAM_OF}
        if len(g) < 2 or len(sides) < 2 or (sure is not None and not any(sure[i] for i in g)):
            continue
        a, b = float(hit_times[g[0]]), float(hit_times[g[-1]])
        out.append({"start": a, "end": b, "hits": len(g), "duration": round(b - a, 2)})
    return out


@dataclass
class Play:
    """What a confirmed ball path says about the match. Times are the picture's, not the sound's."""
    ball: pd.DataFrame
    bounces: pd.DataFrame       # frame, x, y (pixels), t
    hit_times: np.ndarray
    hitters: list[str]
    sure: list[bool]            # per hit: seen, not just heard
    rallies: list[dict]
    sound: dict

    def stats(self, total_frames: int) -> dict:
        return {"confirmed": True, "coverage": round(float(len(self.ball)) / max(1, total_frames), 3),
                "segments": int(self.ball["seg"].nunique()), "frames": total_frames, "stride": 1,
                "sound_offset_s": self.sound["offset"], "turns_heard": self.sound["matched"]}


def _net_strip(calib: CourtCalibration) -> tuple[float, float, float] | None:
    """(left, right, pixels per foot) of the net, or None unless the camera is side-on: only there is it a thin
    upright strip that the ball is either short of or past."""
    (x0, y0), (x1, y1), (far_x, _), (near_x, _) = calib.to_image([[10, 0], [10, 44], [0, NET_Y], [20, NET_Y]])
    length = abs(x1 - x0)
    if length < 2 * abs(y1 - y0) or abs(far_x - near_x) > 0.15 * length:
        return None
    return min(far_x, near_x), max(far_x, near_x), length / COURT_L


def points_only(play: Play, chains: dict[str, pd.DataFrame], calib: CourtCalibration) -> list[dict]:
    """The rallies that are points, not a ball picked up or sent back between them. Those start well inside the
    court with no ball on its way there; a real rally that does had its first hits missed, and then the ball has
    just come over the net (and bounced once at most)."""
    strip = _net_strip(calib)
    if strip is None:
        return play.rallies
    lo, hi, _ = strip
    frames, xs = play.ball["frame"].to_numpy(), play.ball["x"].to_numpy()
    out = []
    for r in play.rallies:
        t = r["start"]
        chain = chains.get(play.hitters[int(np.abs(play.hit_times - t).argmin())])
        near = chain[(chain["frame"] / FPS - t).abs() < SAME_HIT_S] if chain is not None else []
        if not len(near) or abs(float(np.median(calib.to_court(feet_px(near))[:, 1])) - NET_Y) >= SERVE_MIN_FT:
            out.append(r)
            continue
        on_left = float(np.median(feet_px(near)[:, 0])) < (lo + hi) / 2
        before = (frames >= (t - INCOMING_S) * FPS) & (frames < t * FPS)
        other_side = frames[before & (xs > hi if on_left else xs < lo)]
        if len(other_side) and ((play.bounces["t"] > other_side.max() / FPS) & (play.bounces["t"] < t)).sum() < 2:
            out.append(r)
    return out


def into_net(ball: pd.DataFrame, hit_times: np.ndarray, calib: CourtCalibration) -> list[bool]:
    """Per hit: did the ball get to the net and no further? From behind the court that can't be seen."""
    strip = _net_strip(calib)
    if strip is None:
        return [False] * len(hit_times)
    lo, hi, foot = strip
    frames, xs = ball["frame"].to_numpy(), ball["x"].to_numpy()
    out = []
    for i, t in enumerate(hit_times):
        until = t + NET_WATCH_S
        if i + 1 < len(hit_times) and hit_times[i + 1] < until:
            out.append(False)
            continue
        x = xs[(frames > t * FPS + 1) & (frames <= until * FPS)]
        if len(x) < MIN_RUN:
            out.append(False)
            continue
        from_left = x[0] < (lo + hi) / 2
        reached = x.max() >= lo - NET_REACH_FT * foot if from_left else x.min() <= hi + NET_REACH_FT * foot
        beyond = x.max() > hi + NET_PAST_FT * foot if from_left else x.min() < lo - NET_PAST_FT * foot
        out.append(bool(reached and not beyond))
    return out


# ---- all of it ----

def read_play(cands: pd.DataFrame, chains: dict[str, pd.DataFrame], pops: np.ndarray,
              swings: dict[str, np.ndarray]) -> Play | None:
    """Everything above, in order. None unless the sounds confirm the path and it holds at least one rally."""
    ball = follow(cands)
    turn = turns(ball)
    sound = sync(turn, pops)
    if not sound["ok"]:
        return None
    pops = np.asarray(pops, float) - sound["offset"]
    c = contacts(turn, chains, pops)
    t, who, sure = hits(c, ball, pops, swings)
    found = rallies(t, who, c, sure)
    if not found:
        return None
    b = c[c["kind"] == "bounce"]
    bounces = pd.DataFrame({"frame": (b["t"] * FPS).round().astype(int), "x": b["x"].astype(float),
                            "y": b["y"].astype(float), "t": b["t"].astype(float)}).reset_index(drop=True)
    return Play(ball, bounces, t, who, sure, found, sound)
