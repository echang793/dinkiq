"""Analysis stages: events -> shots -> points -> rating, orchestrated by analyze()."""

import logging
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd

import corrections
import flight
import media
import notify
import rally_edits
from court import NET_Y, CourtCalibration
from events import (corroborate_hits, detect_hits, detect_swings, hits_table,
                    rally_metrics, segment_rallies, wrist_speed)
from jsonio import atomic_write_json, load_json
from metrics import compute_metrics
from pipeline import FPS, MODELS, clear_clips
from points import MY_TEAM, attribute_hitters, rally_outcomes, side_by_rally, summarize
from session_status import get_status, set_status
from shirts import opponent_chains, singles_chains, team_chains
from tracking import (PlayerNotFound, TrackIndex, count_secondary_court_tracks,
                      pick_opponent_chains, pick_subject, run_tracking, stitch_subject,
                      subject_court_positions, tracks_are_stale)

log = logging.getLogger("dinkiq.stages")


def _swings_from_chain(chain: pd.DataFrame | None) -> np.ndarray:
    if chain is None or not len(chain):
        return np.array([])
    return detect_swings(wrist_speed(chain, FPS))


def _player_swings(tracks: pd.DataFrame, track_id: int | None) -> np.ndarray:
    if track_id is None or not len(tracks):
        return np.array([])
    return _swings_from_chain(stitch_subject(tracks, track_id))


def _to_ms(rallies: list[dict]) -> list[dict]:
    """Boundaries to the millisecond hits are stored with, so a rally's first hit is never just before its start."""
    return [{**r, "start": round(float(r["start"]), 3), "end": round(float(r["end"]), 3)} for r in rallies]


OPPONENT_PIECES = 40         # position chains looked at when joining two doubles opponents by shirt


def events(sdir: Path, tracks: pd.DataFrame, subject: int, partner: int | None,
          opponents: list[int], corners_px: list[list[float]],
          hit_times: np.ndarray | None = None,
          video_duration: float | None = None,
          chains: dict[str, pd.DataFrame] | None = None,
          cands: pd.DataFrame | None = None,
          calib: CourtCalibration | None = None):
    """M2: paddle hits from audio, rallies, swings, per-rally clips.

    Degrades gracefully: no/quiet audio -> events.json records zero rallies.
    hit_times may be precomputed (analyze runs audio concurrently with tracking).
    `partner` is None in singles; `opponents` has 1 id in singles, up to 2 in
    doubles. Returns (hit_times, team_hits, rallies, hitters, play) — hitters is a
    per-hit 'subject'/'partner'/'opponent1'/'opponent2'/'unknown' label for
    the points stage; team_hits is True for any hit attributed to subject OR
    partner (used for "my team's shots" downstream, identical to
    subject-only in singles since partner is always None there).

    `chains` ('subject'/'partner'/'opponent1'/'opponent2' -> that person's
    stitched track frame) is built once by analyze() with no fragment shared
    between players; without it each is stitched here from its track id.

    `cands` are the ball specks (flight.scan). When they form a path the sounds confirm, hits and
    rallies are read from the ball (`play`); otherwise play is None and sound plus swings decide.

    `video_duration` should be the real ffprobe duration — used as the
    play_time_pct denominator. Falls back to the last tracked frame only
    when the caller doesn't have it (e.g. tests): that fallback can
    under-report true length (players undetected near the end while a
    rally is still audible), which used to let play_time_pct exceed 100%.
    """
    audio = sdir / "audio.wav"
    duration = video_duration if video_duration else (
        float(tracks["frame"].max() + 1) / FPS if len(tracks) else 0.0)
    if hit_times is None:
        hit_times = detect_hits(audio) if audio.exists() else np.array([])

    def swings_of(label: str, track_id: int | None) -> np.ndarray:
        if chains is not None and label in chains:
            return _swings_from_chain(chains[label])
        return _player_swings(tracks, track_id)

    player_swings = {"subject": swings_of("subject", subject)}
    if partner is not None:
        player_swings["partner"] = swings_of("partner", partner)
    for i, opp_id in enumerate(opponents[:2]):
        player_swings[f"opponent{i + 1}"] = swings_of(f"opponent{i + 1}", opp_id)

    play = None
    if cands is not None and chains is not None:
        play = flight.read_play(cands, chains, np.asarray(hit_times, dtype=float), player_swings)
    if play is not None:
        hit_times, hitters = play.hit_times, play.hitters
        detected = flight.points_only(play, chains, calib) if calib is not None else play.rallies
    else:
        # drop audio "hits" with no matching wrist swing (warmup/pre-play noise)
        # before segmenting into rallies, so getting-ready footage isn't scored
        hit_times = corroborate_hits(hit_times, player_swings)
        detected = segment_rallies(hit_times)
        hitters = attribute_hitters(hit_times, player_swings)
    hit_times, detected = np.round(np.asarray(hit_times, dtype=float), 3), _to_ms(detected)
    edits = rally_edits.load(sdir)
    rallies = rally_edits.apply(detected, hit_times, edits) if edits else detected
    subject_hits = np.array([h == "subject" for h in hitters])
    team_hits = np.array([h in MY_TEAM for h in hitters])

    ev = rally_metrics(rallies, hit_times, subject_hits, duration)
    ev["swing_count"] = int(len(player_swings["subject"]))
    ev["partner_track_id"] = partner
    ev["partner_swing_count"] = int(len(player_swings.get("partner", [])))
    ev["opponent_track_ids"] = opponents
    ev["opponent_track_id"] = opponents[0] if opponents else None  # back-compat scalar
    ev["opponent_swing_count"] = int(len(player_swings.get("opponent1", [])))
    if edits:
        ev["detected_rallies"] = detected       # what an undone edit goes back to
    table = hits_table(hit_times, hitters, rallies, play.sure if play is not None else None,
                       flight.into_net(play.ball, hit_times, calib) if play is not None and calib is not None else None)
    # hits in no rally (>= 2 hits): serve faults, aces, unreturned serves, stray pops
    ev["isolated_hits"] = sum(1 for row in table if row["rally"] is None)
    atomic_write_json(sdir / "events.json", ev)
    atomic_write_json(sdir / "hits.json", table)

    for i in range(len(rallies)):
        media.rally_clip(sdir, i, rallies, duration)
    return hit_times, team_hits, rallies, hitters, play


def shots_stage(sdir: Path, calib: CourtCalibration,
                pos: pd.DataFrame, hit_times, subject_hits, rallies,
                corners_px: list[list[float]],
                ball: pd.DataFrame, ball_stats: dict,
                hitters: list[str] | None = None,
                ws: pd.DataFrame | None = None,
                bounces: pd.DataFrame | None = None) -> pd.DataFrame:
    """M3: bounces, shot classification, serve depth (ball track prebuilt). `bounces` (frame, x, y, t in
    pixels) when the ball path already gave them.

    Returns bounces_court (court-feet coords) so the points stage can reuse
    it for in/out calls without recomputing bounce detection.
    """
    from ball import detect_bounces
    from shots import shot_report

    placed = bounces is not None
    if not placed:
        bounces = detect_bounces(ball, FPS)
    if len(bounces):
        seen_at = bounces[["x", "y"]].to_numpy()
        court_xy = calib.to_court(calib.under_ball(seen_at) if placed else seen_at)
        bounces_court = pd.DataFrame(
            {"x": court_xy[:, 0], "y": court_xy[:, 1], "t": bounces["t"]})
        if placed:      # only flight.py locates a bounce well enough for its error to mean something
            bounces_court[["ex", "ey"]] = calib.spot_error(bounces[["x", "y"]].to_numpy())
    else:
        bounces_court = pd.DataFrame(columns=["x", "y", "t"])

    report = shot_report(hit_times, subject_hits, ball, ball_stats, pos,
                         rallies, corners_px, bounces_court, FPS, hitters=hitters, ws=ws)
    # pixel-space bounce points (pre-projection) for the results-screen
    # trajectory overlay — capped so the JSON payload stays small
    BOUNCE_OVERLAY_CAP = 150
    if len(bounces):
        report["bounces_px"] = (bounces[["frame", "x", "y", "t"]]
                                .head(BOUNCE_OVERLAY_CAP).round(1).to_dict("records"))
    else:
        report["bounces_px"] = []
    atomic_write_json(sdir / "shots.json", report)
    bounces_court.to_parquet(sdir / "bounces.parquet", index=False)     # rebuild_rallies scores from these
    return bounces_court


def points_stage(sdir: Path, rallies: list[dict], hit_times, hitters: list[str],
                 bounces_court: pd.DataFrame, ball_available: bool,
                 shots_report: dict, pos: pd.DataFrame | None = None,
                 table: list[dict] | None = None) -> None:
    """Rally winners + serve/return win rates from hitter attribution, plus
    serve-placement and shot-type breakdowns joined against shots_report --
    two views the app already computes both halves of but never
    cross-references (see points.serve_side_win_rates/shot_type_outcomes).
    `table` is hits.json, one row per hit, with what the ball track said about each."""
    outcomes = rally_outcomes(rallies, hit_times, hitters,
                              bounces_court if ball_available else None,
                              my_side_by_rally=side_by_rally(rallies, pos),
                              sure=[not h.get("heard_only") for h in table] if table else None,
                              into_net=[bool(h.get("net")) for h in table] if table else None)
    # the user's manual fixes outlive reprocess: they live in corrections.json, not here
    outcomes = corrections.apply(outcomes, rallies, corrections.load(sdir))
    summary = summarize(outcomes, ball_available, rallies, shots_report, hitters=hitters)
    atomic_write_json(sdir / "points.json", {"outcomes": outcomes, **summary})


def rating_stage(sdir: Path, calib_data: dict) -> None:
    from dupr import estimate
    from feedback import coach_tips, drills_for_weak, fatigue_note
    metrics = load_json(sdir / "metrics.json")
    rating = estimate(metrics, load_json(sdir / "events.json"), load_json(sdir / "shots.json"),
                      calibration=calib_data, hits=load_json(sdir / "hits.json", default=[]))
    rating["tips"] = coach_tips(rating)
    note = fatigue_note(metrics.get("movement_curve") or [])
    if note:
        rating["tips"].append(note)
    rating["drills"] = drills_for_weak(rating)
    atomic_write_json(sdir / "dupr.json", rating)


def rebuild_rallies(sdir: Path, edits: list[dict]) -> None:
    """Store the user's rally edits and bring everything that depends on rallies in step, from the saved
    artifacts: no video is read, so it is quick enough to do while they wait. Calls and notes move along.
    (Time-in-zone stays as it was until the next analysis; a boundary moves it by seconds.)"""
    ev, hits = load_json(sdir / "events.json"), load_json(sdir / "hits.json", default=[])
    old = _to_ms(ev.get("rallies") or [])       # analyses from before both were stored to the millisecond
    detected = _to_ms(ev.get("detected_rallies") or old)
    hit_times, hitters = np.array([h["t"] for h in hits], dtype=float), [h["hitter"] for h in hits]
    rallies = rally_edits.apply(detected, hit_times, edits)
    meta = load_json(sdir / "meta.json")
    calls, notes = rally_edits.carry(old, rallies, corrections.load(sdir), meta.get("clip_notes") or {})
    corrections.save(sdir, calls, rallies=edits)
    if notes != (meta.get("clip_notes") or {}):
        atomic_write_json(sdir / "meta.json", {**meta, "clip_notes": notes})

    subject = np.array([h == "subject" for h in hitters], dtype=bool)
    duration = load_json(sdir / "ingest.json").get("duration") or media.probe_video(sdir / "video.mp4")["duration"]
    ev = {k: v for k, v in ev.items() if k != "detected_rallies"} | rally_metrics(rallies, hit_times, subject, duration)
    ev["rallies"] = rallies
    if edits:
        ev["detected_rallies"] = detected
    table = hits_table(hit_times, hitters, rallies, [not h.get("heard_only") for h in hits], [bool(h.get("net")) for h in hits])
    ev["isolated_hits"] = sum(1 for row in table if row["rally"] is None)
    pos_f, bounce_f = sdir / "positions.parquet", sdir / "bounces.parquet"
    pos = pd.read_parquet(pos_f) if pos_f.exists() else None
    bounces = pd.read_parquet(bounce_f) if bounce_f.exists() else pd.DataFrame(columns=["x", "y", "t"])
    shots_report = load_json(sdir / "shots.json")
    if shots_report.get("available") and len(hit_times):
        from shots import serve_metrics
        for k in ("serves", "serves_measured", "avg_serve_depth_from_baseline_ft", "deep_serve_pct", "serve_side_counts"):
            shots_report.pop(k, None)
        shots_report.update(serve_metrics(rallies, subject, hit_times, bounces, pos=pos))
        atomic_write_json(sdir / "shots.json", shots_report)
    atomic_write_json(sdir / "hits.json", table)
    atomic_write_json(sdir / "events.json", ev)
    calib_data = load_json(sdir / "calibration.json")
    points_stage(sdir, rallies, hit_times, hitters, bounces, ball_available=bool(shots_report.get("available")),
                 shots_report=shots_report, pos=pos, table=table)
    rating_stage(sdir, calib_data)
    clear_clips(sdir)           # numbered by rally; the clip endpoint cuts them again when asked


def ensure_cuts(sdir: Path, video: Path, stride: int) -> int:
    """Camera-cut count for confidence scoring (metrics.py docks confidence
    above CutDetector.CORR_THRESHOLD-triggered cuts). cuts.json is written
    once during a session's first (fresh-tracking) analysis, for free, as a
    byproduct of that decode -- and it's calibration-independent, so cached-
    track recalibrations correctly never need to redo it. But a session
    whose cuts.json is missing (predates cut detection, or an interrupted
    first run) would otherwise read back a silent, permanent default of 0
    every time (cached-track analysis never re-derives it). Self-heal that
    one case with a standalone decode; every other call is a free file read.
    """
    cuts_f = sdir / "cuts.json"
    cuts = load_json(cuts_f)
    if "cut_frames" not in cuts:  # missing, or corrupt -> regenerate, never a silent 0
        from ball import detect_cuts
        cuts = {"cut_frames": detect_cuts(video, stride=stride)}
        atomic_write_json(cuts_f, cuts)
    return len(cuts["cut_frames"])


def discard_stale_tracks(sdir: Path) -> bool:
    """Drop cached detection that came from a different pose model/input size, so
    this run redoes it. Tracks without metadata (made before it existed) are kept."""
    tracks_pq = sdir / "tracks.parquet"
    if tracks_pq.exists() and tracks_are_stale(load_json(sdir / "tracks.meta.json")):
        log.info("cached tracks for %s came from a different pose model/size; redoing detection", sdir.name)
        for name in ("tracks.parquet", "ball.parquet", "tracks.meta.json", "cuts.json"):
            (sdir / name).unlink(missing_ok=True)
        return True
    return False


def analyze(sdir: Path) -> None:
    """Track players, project subject positions, compute metrics.

    Speed design: ONE video decode — ball candidates are detected inside the
    tracking loop (frame_cb); audio hit detection runs concurrently in its own
    thread; tracks/ball parquets are reused on recalibration.
    """
    from ball import build_ball_track, run_ball_tracking, validate_segments
    from tracking import TRACK_STRIDE

    try:
        calib_data = load_json(sdir / "calibration.json")
        if not calib_data.get("corners_px") or not calib_data.get("self_px"):
            raise RuntimeError("calibration.json is missing or unreadable — recalibrate this session")
        calib = CourtCalibration(calib_data["corners_px"], calib_data.get("kitchen_px"))
        info = media.probe_video(sdir / "video.mp4")
        total_frames = max(1, info["frames"])

        # audio hit detection is independent of tracking — run concurrently
        audio_result: dict = {}

        def _audio_job():
            audio = sdir / "audio.wav"
            audio_result["hits"] = detect_hits(audio) if audio.exists() else np.array([])

        audio_thread = threading.Thread(target=_audio_job, daemon=True)
        audio_thread.start()

        # the second reader of the video, and the only one that sees it at full colour (see flight.py):
        # alongside tracking, which keeps the GPU busy while this keeps one core busy
        ball_scan: dict = {}
        scan_thread = threading.Thread(target=lambda: ball_scan.update(cands=media.scan_ball(sdir, info["width"], info["height"])),
                                       daemon=True)
        scan_thread.start()

        set_status(sdir, "tracking", "running", progress=0.0)
        tracks_pq = sdir / "tracks.parquet"
        ball_pq = sdir / "ball.parquet"
        discard_stale_tracks(sdir)
        if tracks_pq.exists():
            tracks = pd.read_parquet(tracks_pq)  # recalibration: reuse detection
            if ball_pq.exists():
                raw_ball = pd.read_parquet(ball_pq)
                # validate on load too: sessions analysed before validation existed
                # still hold every junk segment in their parquet
                ball = validate_segments(raw_ball)
                sampled = max(1, total_frames // TRACK_STRIDE)
                ball_stats = {"coverage": round(float(ball["frame"].nunique()) / sampled, 3)
                              if len(ball) else 0.0,
                              "segments": int(ball["seg"].nunique()) if len(ball) else 0,
                              "raw_segments": int(raw_ball["seg"].nunique()) if len(raw_ball) else 0,
                              "frames": total_frames, "stride": TRACK_STRIDE}
            else:
                ball, ball_stats = run_ball_tracking(sdir / "video.mp4", tracks,
                                                     ball_pq, FPS, stride=TRACK_STRIDE)
        else:
            from ball import BallDetector, CutDetector
            balldet = BallDetector()
            cutdet = CutDetector()
            t0 = time.monotonic()

            def _progress(real_f: int) -> None:
                frac = min(1.0, real_f / total_frames)
                elapsed = time.monotonic() - t0
                eta = (elapsed / frac - elapsed) / 0.80 if frac > 0.02 else None
                set_status(sdir, "tracking", "running", progress=frac,
                           eta_seconds=eta)

            def _frame_cb(f, img, boxes):
                balldet.update(f, img, boxes)
                cutdet.update(f, img)

            tracks = run_tracking(sdir / "video.mp4", tracks_pq, MODELS,
                                  progress_cb=_progress, frame_cb=_frame_cb)
            ball, ball_stats = build_ball_track(
                balldet.candidates, total_frames, ball_pq, stride=TRACK_STRIDE)
            atomic_write_json(sdir / "cuts.json", {"cut_frames": cutdet.cut_frames})

        set_status(sdir, "metrics", "running")
        meta = load_json(sdir / "meta.json")
        match_type = meta.get("match_type", "singles")
        doubles = match_type == "doubles"

        index = TrackIndex(tracks) if len(tracks) else None
        # A tap that lands on nobody fails the analysis with a message that says so
        # (PlayerNotFound -> status error) rather than quietly analysing someone else.
        def tapped_at(key: str) -> int | None:
            return round(calib_data[key] * FPS) if calib_data.get(key) is not None else None

        subject = pick_subject(tracks, tuple(calib_data["self_px"]), at_frame=tapped_at("self_t"))
        partner = None
        identity_issues: list[str] = []
        if doubles and calib_data.get("partner_px"):
            try:
                partner = pick_subject(tracks, tuple(calib_data["partner_px"]),
                                       exclude_ids={subject}, at_frame=tapped_at("partner_t"))
            except PlayerNotFound:
                # the partner is secondary: analyse the subject alone and say so
                identity_issues.append("partner_not_found")
        # one exclusive chain per person: no fragment is ever shared between players
        subject_ids = index.chain_ids(subject, exclude={partner} if partner is not None else ())
        partner_ids = (index.chain_ids(partner, exclude=set(subject_ids))
                       if partner is not None else [])
        by_shirt = singles_chains(index, calib, subject) if not doubles and index is not None else None
        if by_shirt:
            subject_ids = by_shirt[0]
        elif partner is not None and (team := team_chains(index, calib, subject, partner)):
            subject_ids, partner_ids = team["subject"], team["partner"]
        chains: dict[str, pd.DataFrame] = {"subject": index.frame_for(subject_ids)}
        if partner is not None:
            chains["partner"] = index.frame_for(partner_ids)

        pos = subject_court_positions(tracks, subject, calib, FPS, chain=chains["subject"])
        pos.to_parquet(sdir / "positions.parquet", index=False)

        subject_median_y = float(np.median(pos["y"])) if len(pos) else NET_Y
        exclude_ids = set(subject_ids) | set(partner_ids)
        if by_shirt:
            opp_chains = [by_shirt[1]] if by_shirt[1] else []
        else:
            opp_chains = pick_opponent_chains(
                tracks, calib, exclude_ids, pos, subject_median_y,
                n=OPPONENT_PIECES if doubles else 1, index=index)
            if doubles:
                opp_chains = opponent_chains(index, opp_chains) or opp_chains[:2]
        opponents = [c[0] for c in opp_chains]
        opponent_ids: set[int] = set()
        for i, chain_ids in enumerate(opp_chains):
            chains[f"opponent{i + 1}"] = index.frame_for(chain_ids)
            opponent_ids |= set(chain_ids)

        # 4 known players is expected in doubles, not an ambiguity signal —
        # only dock confidence for an unexpected extra person in singles.
        secondary_court_tracks = 0
        if not doubles and len(tracks):
            secondary_court_tracks = count_secondary_court_tracks(
                tracks, calib, exclude_ids | opponent_ids, index=index)

        n_cuts = ensure_cuts(sdir, sdir / "video.mp4", TRACK_STRIDE)
        # Hits and rallies first: positioning is judged during LIVE PLAY, so the metrics need
        # the rally windows. (The status labels keep their usual order for the progress bar.)
        audio_thread.join(timeout=120)
        scan_thread.join()
        hit_times, team_hits, rallies, hitters, play = events(
            sdir, tracks, subject, partner, opponents, calib_data["corners_px"],
            hit_times=audio_result.get("hits"), video_duration=info["duration"],
            chains=chains, cands=ball_scan.get("cands"), calib=calib)
        if play is not None:
            ball, ball_stats = play.ball, play.stats(total_frames)
        m = compute_metrics(pos, FPS, camera_cuts=n_cuts,
                            secondary_court_tracks=secondary_court_tracks,
                            play_windows=[(r["start"], r["end"]) for r in rallies])
        m["match_type"] = match_type
        m["identity_issues"] = identity_issues
        if "partner_not_found" in identity_issues:
            m["warnings"].append(
                "Couldn't find your partner where you tapped — analysing you alone; "
                "your partner's shots aren't separated from the opponents'. Recalibrate and "
                "tap directly on your partner.")
        m["subject_track_id"] = subject
        m["partner_track_id"] = partner
        m["opponent_track_ids"] = opponents
        m["opponent_track_id"] = opponents[0] if opponents else None  # back-compat scalar
        atomic_write_json(sdir / "metrics.json", m)

        set_status(sdir, "events", "running")

        set_status(sdir, "shots", "running")
        subject_chain = chains["subject"]
        ws_subject = (wrist_speed(subject_chain, FPS)
                     if len(subject_chain) else pd.DataFrame(columns=["t", "speed"]))
        # shot stats are the SUBJECT's: `pos` (what speed/type/serve are joined to) is
        # the subject's own track, so passing the whole team's hits (partner included)
        # attributed the partner's shots to the subject's position
        subject_hit_mask = np.array([h == "subject" for h in hitters], dtype=bool)
        bounces_court = shots_stage(sdir, calib, pos, hit_times, subject_hit_mask, rallies,
                                    calib_data["corners_px"], ball, ball_stats,
                                    hitters=hitters, ws=ws_subject,
                                    bounces=play.bounces if play is not None else None)

        set_status(sdir, "points", "running")
        shots_report = load_json(sdir / "shots.json")
        points_stage(sdir, rallies, hit_times, hitters, bounces_court,
                    ball_available=bool(shots_report.get("available")),
                    shots_report=shots_report, pos=pos, table=load_json(sdir / "hits.json", default=[]))

        set_status(sdir, "rating", "running")
        rating_stage(sdir, calib_data)
        set_status(sdir, "done", "done")
        notify.notify_webhook(sdir, ok=True)
    except Exception as e:
        log.exception("analysis failed for %s", sdir.name)
        set_status(sdir, get_status(sdir).get("stage", "analyze"), "error", str(e))
        notify.notify_webhook(sdir, ok=False, error=str(e))
