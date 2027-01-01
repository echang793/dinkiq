"""Following the ball through its flights (src/flight.py), on simulated rallies.

The simulation is a side-on camera: 28 px per foot, the ground at y=500, gravity ~1 px/frame². Two players
stand at the ends, the ball bounces once on each side, and skin-coloured specks follow the players around.
"""

import shutil
import subprocess

import numpy as np
import pandas as pd
import pytest

import flight

GROUND, G = 500.0, 1.0
ME_X, OPP_X = 200.0, 1080.0
BALL, SKIN = (-55.0, -8.0), (-14.0, 26.0)


def _arc(x0, y0, x1, y1, n):
    """Positions for n frames of free flight from one point to another under gravity."""
    t = np.arange(n + 1)
    return x0 + (x1 - x0) * t / n, y0 + ((y1 - y0) / n - G * n / 2) * t + G * t * t / 2


def _rally(f0=30, shots=6, noise=0.4, seed=0):
    """(candidates, hit frames with hitter, bounce frames): `shots` strokes, me first."""
    rng = np.random.default_rng(seed)
    rows, hits, bounces, f = [], [], [], f0
    for k in range(shots):
        mine = k % 2 == 0
        a, b = (ME_X + 20, OPP_X - 20) if mine else (OPP_X - 20, ME_X + 20)
        land = a + (b - a) * 0.72
        hits.append((f, "subject" if mine else "opponent1"))
        for (xa, ya, xb, yb, n) in ((a, 430.0, land, GROUND, 24), (land, GROUND, b, 430.0, 14)):
            xs, ys = _arc(xa, ya, xb, yb, n)
            rows += [(f + i, x, y, *BALL) for i, (x, y) in enumerate(zip(xs[:-1], ys[:-1]))]
            f += n
            if yb == GROUND:
                bounces.append(f)
    for fr in range(0, f + 30):             # arms and legs: skin-coloured, slow, always there
        for px in (ME_X, OPP_X):
            rows.append((fr, px + 8 * np.sin(fr / 7), 440 + 10 * np.cos(fr / 5), *SKIN))
    df = pd.DataFrame(rows, columns=["frame", "x", "y", "cb", "cr"])
    df[["x", "y"]] += rng.normal(0, noise, (len(df), 2))
    return df.assign(area=20.0), hits, bounces


def _players(frames=600):
    def box(x):
        return pd.DataFrame({"frame": np.arange(0, frames, 2), "x1": x - 25.0, "x2": x + 25.0, "y1": 360.0, "y2": 505.0})
    return {"subject": box(ME_X), "opponent1": box(OPP_X)}


def _contacts(cands, pops=()):
    ball = flight.follow(cands)
    return ball, flight.contacts(flight.turns(ball), _players(), np.asarray(pops, dtype=float))


def test_follows_the_ball_and_not_the_players_arms():
    cands, _, _ = _rally()
    ball = flight.follow(cands)
    truth = cands[cands.cb < -40]
    assert ball.frame.nunique() >= 0.9 * truth.frame.nunique()
    near_skin = ((ball.x - ME_X).abs() < 12) | ((ball.x - OPP_X).abs() < 12)
    assert near_skin.mean() < 0.03
    assert not ball.duplicated("frame").any()       # there is one ball


def test_no_ball_gives_an_empty_path_not_an_error():
    cands, _, _ = _rally()
    assert flight.follow(cands[cands.cb > -40]).empty
    assert flight.follow(cands.iloc[:0]).empty
    assert flight.turns(flight.follow(cands.iloc[:0])).empty


def test_tells_a_bounce_from_a_hit_and_who_hit_it():
    cands, hits, bounces = _rally()
    _, c = _contacts(cands, [f / 30 for f, _ in hits])
    got_b = c[c.kind == "bounce"].t.to_numpy() * 30
    assert len(got_b) == len(bounces) and np.abs(got_b - bounces).max() <= 1.5
    got = c[c.kind == "hit"]
    assert len(got) == len(hits) and np.abs(got.t.to_numpy() * 30 - [f for f, _ in hits]).max() <= 1.5
    assert got.who.tolist() == [w for _, w in hits]


def test_measures_how_late_the_sound_is():
    cands, hits, bounces = _rally(shots=10)
    rng = np.random.default_rng(1)
    pops = np.sort(np.array([f for f, _ in hits] + bounces) / 30 + 0.19 + rng.normal(0, 0.01, 20))
    s = flight.sync(flight.turns(flight.follow(cands)), pops)
    assert s["ok"] and abs(s["offset"] - 0.19) < 0.03


def test_sounds_unrelated_to_the_path_do_not_confirm_it():
    cands, _, _ = _rally(shots=10)
    turns = flight.turns(flight.follow(cands))
    for seed in range(20):
        pops = np.sort(np.random.default_rng(seed).uniform(0, cands.frame.max() / 30, 40))
        assert not flight.sync(turns, pops)["ok"], seed
    assert not flight.sync(turns, np.array([]))["ok"]


def test_a_bounce_or_a_noise_in_mid_air_is_not_counted_as_a_hit():
    cands, hits, bounces = _rally()
    mid_air = [hits[2][0] + 10, hits[3][0] + 12]
    pops = np.sort(np.array([f for f, _ in hits] + bounces + mid_air) / 30)
    ball, c = _contacts(cands, pops)
    t, who, sure = flight.hits(c, ball, pops, {"subject": pops, "opponent1": pops})
    assert all(sure) and len(t) == len(hits) and who == [w for _, w in hits]


def test_a_hit_the_camera_missed_is_kept_when_someone_swung_at_it():
    cands, hits, bounces = _rally()
    gone = hits[3][0]                         # the ball is hidden around this hit
    cands = cands[(cands.frame < gone - 15) | (cands.frame > gone + 15) | (cands.cb > -40)]
    pops = np.sort(np.array([f for f, _ in hits] + bounces) / 30)
    ball, c = _contacts(cands, pops)
    swing = {"subject": np.array([]), "opponent1": np.array([gone / 30])}
    t, who, sure = flight.hits(c, ball, pops, swing)
    i = int(np.argmin(np.abs(t - gone / 30)))
    assert abs(t[i] - gone / 30) < 0.1 and who[i] == "opponent1" and not sure[i]


def _c(rows):
    return pd.DataFrame(rows, columns=["t", "kind", "who"])


def test_a_ball_that_bounced_twice_ends_the_rally():
    t = np.array([1.0, 2.0, 4.5, 5.4, 6.3])
    who = ["subject", "opponent1", "subject", "opponent1", "subject"]
    bounces = _c([(1.5, "bounce", None), (2.6, "bounce", None), (3.1, "bounce", None), (5.0, "bounce", None)])
    r = flight.rallies(t, who, bounces)
    assert [(x["start"], x["end"], x["hits"]) for x in r] == [(1.0, 2.0, 2), (4.5, 6.3, 3)]


def test_a_pause_ends_the_rally_and_a_lone_hit_is_not_one():
    t = np.array([1.0, 2.0, 6.0, 12.0, 12.4])
    who = ["subject", "opponent1", "subject", "opponent1", "opponent1"]
    r = flight.rallies(t, who, _c([]))
    assert [(x["start"], x["hits"]) for x in r] == [(1.0, 2)]     # the last two: one player tapping the ball up


def test_scan_finds_a_small_yellow_ball_in_a_real_video(tmp_path):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    W, H, n = 1920, 1080, 40
    raw = bytearray()
    for i in range(n):
        im = np.full((H, W, 3), (70, 95, 60), np.uint8)
        x, y = 300 + 25 * i, 400 + i * i // 4
        im[y - 4:y + 4, x - 4:x + 4] = (200, 230, 40)
        raw += im.tobytes()
    vid = tmp_path / "raw.mov"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", "30", "-i", "-",
                    "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", str(vid)], input=bytes(raw), check=True)
    c = flight.scan(vid, 1280, 720)
    assert c.frame.nunique() >= n - 6
    want_x, want_y = (300 + 25 * c.frame) * 720 / 1080, (400 + c.frame ** 2 // 4) * 720 / 1080
    assert (np.hypot(c.x - want_x, c.y - want_y) < 4).mean() > 0.95       # in the 720p video's own pixels and frames


def test_scan_says_so_when_the_video_cannot_be_read(tmp_path):
    bad = tmp_path / "raw.mov"
    bad.write_bytes(b"not a video")
    with pytest.raises(RuntimeError):
        flight.scan(bad, 1280, 720)


def test_a_bounce_between_two_frames_is_placed_on_the_ground():
    """At 30 fps the lowest point is usually missed; averaging the frames around it hangs the ball in the air."""
    down = [(f, 400.0 + 9 * f, 500 - 11 * (10.5 - f) + 0.2 * (10.5 - f) ** 2) for f in range(0, 11)]
    up = [(f, 400.0 + 9 * f, 500 - 9 * (f - 10.5) + 0.2 * (f - 10.5) ** 2) for f in range(11, 20)]
    ball = pd.DataFrame([(*r, 0) for r in down] + [(*r, 1) for r in up], columns=["frame", "x", "y", "seg"])
    b = flight.turns(ball).iloc[-1]
    assert b.kind == "bounce"
    assert abs(b.y - 500) < 1.5 and abs(b.x - 494.5) < 1.5 and abs(b.t * 30 - 10.5) < 0.3


def test_sounds_alone_do_not_make_a_rally():
    t, who = np.array([1.0, 2.0, 8.0, 9.0]), ["subject", "opponent1", "subject", "opponent1"]
    r = flight.rallies(t, who, _c([]), sure=[False, False, False, True])
    assert [x["start"] for x in r] == [8.0]


SIDE_ON = [[1100, 470], [1230, 530], [50, 530], [180, 470]]       # the court's length runs across the picture
BEHIND = [[440, 300], [840, 300], [1180, 680], [100, 680]]        # and here away from the camera


def _last_shot(stop_x, seen_after=None):
    """One hit by the left player at frame 30 whose flight is last seen at stop_x (the net is at x = 640)."""
    n = int(abs(stop_x - 220) / 14)
    xs, ys = _arc(220.0, 430.0, stop_x, 470.0, n)
    rows = [(30 + i, x, y, 0) for i, (x, y) in enumerate(zip(xs, ys))]
    if seen_after:
        rows += [(30 + n + 6 + i, seen_after + 10 * i, 480.0, 1) for i in range(6)]
    return pd.DataFrame(rows, columns=["frame", "x", "y", "seg"])


def test_a_ball_that_gets_to_the_net_and_no_further_went_into_it():
    from court import CourtCalibration
    side, behind = CourtCalibration(SIDE_ON), CourtCalibration(BEHIND)
    t = np.array([1.0])
    assert flight.into_net(_last_shot(630), t, side) == [True]
    assert flight.into_net(_last_shot(630, seen_after=600), t, side) == [True]      # dropped back on their own side
    assert flight.into_net(_last_shot(630, seen_after=760), t, side) == [False]     # it cleared the net
    assert flight.into_net(_last_shot(400), t, side) == [False]                     # lost on the way: unknown
    assert flight.into_net(_last_shot(900), t, side) == [False]
    assert flight.into_net(_last_shot(630), np.array([1.0, 1.4]), side)[0] is False   # somebody hit it again
    assert flight.into_net(_last_shot(630), t, behind) == [False]                   # can't be judged from behind


def test_a_ball_into_the_net_is_the_hitters_error():
    from points import rally_outcomes
    o = rally_outcomes([{"start": 0.0, "end": 1.0, "hits": 2}], np.array([0.0, 1.0]), ["subject", "opponent1"],
                       pd.DataFrame(columns=["x", "y", "t"]), into_net=[False, True])[0]
    assert (o["winner"], o["unforced_error"], o["error_kind"]) == ("my_team", True, "net")


def _play(ball_at, bounces=(), hitter_ft=7.0):
    """One 2-hit "rally" starting at t=3 by the left-hand player, `hitter_ft` from the net, and where the ball was
    before it: {frame: x}."""
    from court import CourtCalibration
    calib = CourtCalibration(SIDE_ON)
    (net, _), (end, _) = calib.to_image([[10, 22], [10, 0]])
    (stand, feet), (other, _) = calib.to_image([[10, 22 - hitter_ft], [10, 44]])
    if stand > net:         # the left-hand side of this picture is the other end of the court
        (stand, feet), (other, _) = calib.to_image([[10, 22 + hitter_ft], [10, 0]])
    f = np.arange(60, 130)
    chains = {who: pd.DataFrame({"frame": f, "x1": x - 20, "x2": x + 20, "y1": feet - 90, "y2": feet})
              for who, x in (("opponent1", stand), ("subject", other))}
    ball = pd.DataFrame([(k, x, 400.0, 0) for k, x in ball_at(net).items()], columns=flight.BALL_COLUMNS)
    marks = pd.DataFrame({"frame": [int(t * 30) for t in bounces], "x": net, "y": 480.0, "t": list(bounces)})
    rally = {"start": 3.0, "end": 4.5, "hits": 2, "duration": 1.5}
    return flight.Play(ball, marks, np.array([3.0, 4.5]), ["opponent1", "subject"], [True, True], [rally], {}), chains, calib


def _coming_over(net):
    return {k: net + 300 - 10 * (k - 50) for k in range(50, 88)}       # right to left, over the net


def _lying_there(net):
    return {k: net - 60.0 for k in range(50, 88)}


def test_a_ball_tossed_back_between_points_is_not_a_rally():
    """Real match: the opponent picked the ball up at the net and hit it over for the next serve. It was counted as
    a point the user lost "into the net"."""
    assert flight.points_only(*_play(_lying_there)) == []


def test_picking_up_a_ball_that_bounced_twice_is_not_a_rally():
    assert flight.points_only(*_play(_coming_over, bounces=[2.72, 2.9])) == []


def test_a_rally_whose_first_hits_were_missed_is_kept():
    assert len(flight.points_only(*_play(_coming_over, bounces=[2.7]))) == 1
    assert len(flight.points_only(*_play(_coming_over))) == 1


def test_a_serve_from_the_baseline_is_kept_whatever_the_ball_did_before():
    assert len(flight.points_only(*_play(_lying_there, hitter_ft=21.0))) == 1


def test_from_behind_the_court_nothing_is_dropped():
    from court import CourtCalibration
    play, chains, _ = _play(_lying_there)
    assert len(flight.points_only(play, chains, CourtCalibration(BEHIND))) == 1
