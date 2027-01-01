"""M2 event detection: paddle hits (audio), rallies, swings, shot attribution.

Paddle contact is a sharp broadband transient ("pop"). We detect audio onsets,
group them into rallies by inter-hit gaps, and attribute hits to the subject
when a wrist-speed peak (swing) lands within a small window of the hit sound.
"""

import numpy as np
import pandas as pd

MIN_HIT_GAP_S = 0.25      # two paddle hits can't be closer than this
RALLY_GAP_S = 5.0         # silence longer than this ends a rally
MIN_RALLY_HITS = 2        # single bang (dropped paddle, door) is not a rally
SWING_MATCH_S = 0.25      # swing peak within this window of a hit = subject's shot
# Swings are wrist motion RELATIVE TO THE BODY, in body-heights per second.
# The first definition was absolute wrist speed over the court's pixel width: a
# jogging player's wrists move fast in the image, so every run was a "swing"
# (36-45% of frames for the sample's opponents), and swing peaks coincided with
# audio hits less often than random times do (lift 0.87). Measured against the
# audio pops on the sample, relative motion over the player's own height climbs
# above chance as the threshold rises: 1.5x at 2.0, 1.9x at 3.0. 2.0 keeps most
# genuine strokes; soft dinks barely move the wrist and stay below it -- a known
# limit of pose-only swing detection, tune it here (one clip's worth of evidence).
SWING_MIN_BODY_HEIGHTS_S = 2.0
PLAYER_HEIGHT_FT = 5.75     # only used to turn body-heights/s into an approximate mph
HEIGHT_SMOOTH_SAMPLES = 15  # ~1 s median of bbox height: the bbox jitters, the person doesn't
MAX_STEP_S = 0.2            # samples further apart than this are not "consecutive"


BAND_LO_HZ = 1200      # paddle pop concentrates 1-6 kHz; speech fundamentals,
BAND_HI_HZ = 6000      # court rumble and music bass live outside this band
ATTACK_RATIO = 2.5     # post/pre RMS ratio a true transient must exceed
HOP = 512              # onset-envelope hop (samples)
# Onset strength is judged against the recording's OWN background, not its loudest
# sound: z = (strength - median) / (1.4826 * MAD) is "robust sigmas above the usual
# background". The old threshold (35% of the session maximum) missed a quiet hit next
# to a loud one and was blocked by any loud steady sound. Scanned against synthetic
# audio, a broadcast-like mix and the real sample (hits found: 296 / 216 / 119 / 53 / 20
# for Z_MIN 5 / 6 / 8 / 10 / 12; the old detector found 71): lower finds more faint pops
# but on real broadcast audio becomes crowd and commentary, higher misses real ones.
# 10 sits just above where noise-only audio peaks (z~9-10). One clip's worth of
# evidence -- tune here; a quiet, near-court phone recording separates far more easily.
Z_MIN = 10.0
Z_SURE = 25.0          # so far above background that the RMS attack gate isn't needed
REFINE_BEFORE_S, REFINE_AFTER_S = 0.08, 0.04   # window searched for the pop itself
REFINE_RMS_S = 0.003


def _robust_z(env: np.ndarray) -> np.ndarray:
    med = float(np.median(env))
    mad = float(np.median(np.abs(env - med)))
    if mad < 1e-9:      # digital silence / synthetic: no background to measure against
        return np.zeros_like(env)
    return (env - med) / (1.4826 * mad)


def _local_peaks(z: np.ndarray, radius: int = 3) -> list[int]:
    return [i for i in range(len(z))
            if z[i] >= Z_MIN and z[i] >= z[max(0, i - radius):i + radius + 1].max()]


def _enforce_min_gap(cands: list[int], z: np.ndarray, min_gap_frames: int) -> list[int]:
    """Two paddle hits can't be closer than MIN_HIT_GAP_S: of any pair that is, keep
    the stronger (not simply the earlier)."""
    kept: list[int] = []
    for i in sorted(cands):
        if kept and i - kept[-1] < min_gap_frames:
            if z[i] > z[kept[-1]]:
                kept[-1] = i
        else:
            kept.append(i)
    return kept


def _refine_to_pop(yf: np.ndarray, sr: int, t: float) -> tuple[float, float]:
    """The onset frame is only accurate to a hop (~23 ms, and lags the pop). Find the
    energy peak of the pop itself around it. Returns (time, peak RMS)."""
    lo, hi = max(0, int((t - REFINE_BEFORE_S) * sr)), min(len(yf), int((t + REFINE_AFTER_S) * sr))
    if hi - lo < 8:
        return t, 0.0
    w = max(2, int(REFINE_RMS_S * sr))
    rms = np.sqrt(np.convolve(yf[lo:hi] ** 2, np.ones(w) / w, mode="same") + 1e-18)
    k = int(np.argmax(rms))
    return (lo + k) / sr, float(rms[k])


def detect_hits(audio_path, sr_target: int = 22050) -> np.ndarray:
    """Hit times (seconds) from session audio, robust to speech/music/wind.

    Band-pass isolates the paddle-pop band; onset strength is scored in robust
    sigmas above the recording's own background (scale-free: loud and quiet
    recordings, strong and weak hits alike); the timestamp is refined to the pop
    itself. Unless the onset is overwhelming (Z_SURE), a transient gate also
    requires a sharp attack -- sustained sounds ramp, pops don't.
    """
    import librosa  # local import: heavy, and audio may be absent entirely
    from scipy.signal import butter, sosfiltfilt

    y, sr = librosa.load(str(audio_path), sr=sr_target, mono=True)
    if len(y) < sr:  # under a second of audio
        return np.array([])
    sos = butter(4, [BAND_LO_HZ, BAND_HI_HZ], btype="band", fs=sr, output="sos")
    yf = sosfiltfilt(sos, y)
    env = librosa.onset.onset_strength(y=yf, sr=sr, hop_length=HOP)
    z = _robust_z(env)
    frames = _enforce_min_gap(_local_peaks(z), z, int(MIN_HIT_GAP_S * sr / HOP))
    keep = []
    for f in frames:
        t_pop, peak = _refine_to_pop(yf, sr, float(librosa.frames_to_time(f, sr=sr, hop_length=HOP)))
        i = int(t_pop * sr)
        base_seg = yf[max(0, i - int(0.15 * sr)):max(1, i - int(0.05 * sr))]
        base = np.sqrt(np.mean(base_seg ** 2) + 1e-12)
        if z[f] >= Z_SURE or peak / base >= ATTACK_RATIO:
            keep.append(float(t_pop))
    return np.asarray(keep)


def segment_rallies(hit_times: np.ndarray) -> list[dict]:
    """Group hit times into rallies split on RALLY_GAP_S silences."""
    if len(hit_times) == 0:
        return []
    rallies, group = [], [float(hit_times[0])]
    for t in hit_times[1:]:
        if t - group[-1] > RALLY_GAP_S:
            rallies.append(group)
            group = []
        group.append(float(t))
    rallies.append(group)
    return [
        {"start": g[0], "end": g[-1], "hits": len(g), "duration": round(g[-1] - g[0], 2)}
        for g in rallies if len(g) >= MIN_RALLY_HITS
    ]


def wrist_speed(sub: pd.DataFrame, fps: float) -> pd.DataFrame:
    """Per-sample max wrist speed relative to the body, in body-heights/s.

    The wrist is measured against the bbox centre, so walking and running (where
    the wrist travels with the body) read ~0 and only motion of the arm relative to
    the torso counts. Dividing by the player's own smoothed bbox height makes a far
    (small) and a near (large) player's identical swing identical. Keypoints at
    (0,0) mean the wrist wasn't detected -- masked. Steps across a gap (> MAX_STEP_S)
    or between two different track ids are masked: a stitched handover is a
    different detection whose centre/wrist can jump without any real motion.
    """
    sub = sub.sort_values("frame").reset_index(drop=True)
    t = sub["frame"].to_numpy() / fps
    h = (sub["y2"] - sub["y1"]).clip(lower=1.0)
    h = h.rolling(HEIGHT_SMOOTH_SAMPLES, center=True, min_periods=1).median().to_numpy()
    cx, cy = ((sub["x1"] + sub["x2"]) / 2.0).to_numpy(), ((sub["y1"] + sub["y2"]) / 2.0).to_numpy()
    dt = np.diff(t)
    step_ok = dt < MAX_STEP_S
    if "track_id" in sub:
        step_ok &= sub["track_id"].to_numpy()[1:] == sub["track_id"].to_numpy()[:-1]
    speeds = []
    for pre in ("lw", "rw"):
        wx, wy = sub[f"{pre}x"].to_numpy(), sub[f"{pre}y"].to_numpy()
        seen = (wx != 0) | (wy != 0)
        rx, ry = wx - cx, wy - cy
        v = np.full(len(sub), np.nan)
        d = np.hypot(np.diff(rx), np.diff(ry)) / np.clip(dt, 1e-3, None)
        valid = seen[1:] & seen[:-1] & step_ok
        v[1:][valid] = d[valid] / h[1:][valid]
        speeds.append(v)
    stacked = np.column_stack(speeds)
    best = np.full(len(stacked), np.nan)
    any_valid = ~np.isnan(stacked).all(axis=1)  # frames where neither wrist seen stay NaN
    best[any_valid] = np.nanmax(stacked[any_valid], axis=1)
    return pd.DataFrame({"t": t, "speed": best})


def detect_swings(ws: pd.DataFrame) -> np.ndarray:
    """Swing times: local maxima of relative wrist speed above threshold, debounced."""
    s = ws["speed"].to_numpy()
    t = ws["t"].to_numpy()
    swings = []
    for i in range(1, len(s) - 1):
        if (np.isfinite(s[i]) and s[i] >= SWING_MIN_BODY_HEIGHTS_S
                and s[i] >= np.nan_to_num(s[i - 1]) and s[i] >= np.nan_to_num(s[i + 1])
                and (not swings or t[i] - swings[-1] > MIN_HIT_GAP_S)):
            swings.append(float(t[i]))
    return np.asarray(swings)


def attribute_hits(hit_times: np.ndarray, swing_times: np.ndarray) -> np.ndarray:
    """Boolean per hit: True when a subject swing coincides with the hit sound."""
    if len(swing_times) == 0:
        return np.zeros(len(hit_times), dtype=bool)
    return np.array([bool(np.min(np.abs(swing_times - h)) <= SWING_MATCH_S)
                     for h in hit_times])


def corroborate_hits(hit_times: np.ndarray,
                     player_swings: dict[str, np.ndarray]) -> np.ndarray:
    """Drop audio "hits" with no matching wrist swing from any tracked player.

    Pre-play noise (footsteps, paddle taps while setting up, talking) can
    pass the audio transient gate but has no swing behind it — filtering on
    swing corroboration keeps warmup/dead air from being scored as a rally.
    Generalizes from 2 players (singles) to up to 4 (doubles) — a hit counts
    if ANY tracked player has a matching swing. If nobody has any tracked
    swings at all (e.g. tracking degraded), skip filtering rather than
    silently zeroing out every rally.
    """
    if len(hit_times) == 0:
        return hit_times
    if all(len(s) == 0 for s in player_swings.values()):
        return hit_times
    ok = np.zeros(len(hit_times), dtype=bool)
    for swings in player_swings.values():
        ok |= attribute_hits(hit_times, swings)
    return hit_times[ok]


def hits_table(hit_times: np.ndarray, hitters: list[str], rallies: list[dict],
               sure: list[bool] | None = None, into_net: list[bool] | None = None) -> list[dict]:
    """One row per corroborated hit: {t, hitter, rally, n} -- who hit it, which rally
    it belongs to (index into `rallies`, None for an isolated hit) and its 0-based
    position within that rally. Isolated hits are kept: they are serve faults, aces
    and unreturned serves, which the rally list (>= 2 hits) leaves out. `sure` False marks
    a hit as heard_only: the ball was being followed but this one wasn't seen;
    `into_net` True marks one that was seen to stop at the net (`net`)."""
    rows = []
    seen_in_rally: dict[int, int] = {}
    for k, (t, who) in enumerate(zip(hit_times, hitters)):
        t = float(t)
        ri = next((i for i, r in enumerate(rallies)
                   if r["start"] - 1e-6 <= t <= r["end"] + 1e-6), None)
        n = None
        if ri is not None:
            n = seen_in_rally.get(ri, 0)
            seen_in_rally[ri] = n + 1
        rows.append({"t": round(t, 3), "hitter": who, "rally": ri, "n": n,
                     **({"heard_only": True} if sure is not None and not sure[k] else {}),
                     **({"net": True} if into_net is not None and into_net[k] else {})})
    return rows


def rally_metrics(rallies: list[dict], hit_times: np.ndarray,
                  subject_hits: np.ndarray, video_duration: float) -> dict:
    if not rallies:
        return {"rally_count": 0, "note": "no rallies detected (missing/quiet audio?)"}
    hits_per = [r["hits"] for r in rallies]
    durations = [r["duration"] for r in rallies]
    play_time = float(sum(durations))
    return {
        "rally_count": len(rallies),
        "total_hits": int(len(hit_times)),
        "subject_shots": int(subject_hits.sum()),
        "avg_rally_hits": round(float(np.mean(hits_per)), 1),
        "max_rally_hits": int(max(hits_per)),
        "avg_rally_seconds": round(float(np.mean(durations)), 1),
        "play_time_pct": round(100.0 * play_time / video_duration, 1) if video_duration else 0.0,
        "rallies": rallies,
    }
