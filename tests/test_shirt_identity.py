"""Following one singles player who keeps walking out of the picture.

On the first real recording (a phone on the sideline) both players left the frame behind their
baselines, and every return was a new tracker id. Position stitching gives up after 1.5 s, so the
user's track ended at 0:52 of 5:52: no position for any later rally, "0 s of live play" and a level
estimated from the warm-up. Shirt colour, sampled during the one decode, tells the two apart.
"""

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import tracking
from court import CourtCalibration
from shirts import singles_chains
from tracking import SHIRT_COLS, PlayerNotFound, TrackIndex, pick_subject, shirt_lab

# 10 px per foot, straight down: court x,y (ft) -> px (100 + 10x, 100 + 10y)
CAL = CourtCalibration([[100, 100], [300, 100], [300, 540], [100, 540]])
BLUE, WHITE, BLACK = (86, 129, 105), (150, 133, 119), (17, 132, 122)
ME, THEM = 2.0, 42.0     # court y: far baseline, near baseline


def _frag(tid, t0, t1, y, shirt, x=10.0, jitter=4):
    f = np.arange(int(t0 * 30), int(t1 * 30), 2)
    rng = np.random.default_rng(tid)
    px, py = 100 + 10 * x, 100 + 10 * y
    d = pd.DataFrame({"frame": f, "track_id": tid, "x1": px - 10.0, "y1": py - 60.0, "x2": px + 10.0, "y2": py,
                      "conf": .9, "lwx": 0., "lwy": 0., "rwx": 0., "rwy": 0.})
    for c, v in zip(SHIRT_COLS, shirt):
        d[c] = v + rng.normal(0, jitter, len(f)) if v is not None else np.nan
    return d


def _game(*extra, me=BLUE, them=WHITE):
    return pd.concat([_frag(1, 0, 20, ME, me), _frag(2, 0, 25, THEM, them),
                      _frag(3, 40, 60, ME, me), _frag(4, 38, 70, THEM, them),
                      _frag(5, 90, 120, ME, me), _frag(6, 88, 120, THEM, them), *extra], ignore_index=True)


def test_the_player_is_followed_through_long_absences():
    me, opp = singles_chains(TrackIndex(_game()), CAL, 1)
    assert sorted(me) == [1, 3, 5] and sorted(opp) == [2, 4, 6]


def test_a_bystander_behind_the_court_is_nobody():
    me, opp = singles_chains(TrackIndex(_game(_frag(9, 0, 120, -14.0, BLACK))), CAL, 1)
    assert 9 not in me + opp


def test_switching_ends_does_not_swap_the_players():
    d = pd.concat([_frag(1, 0, 20, ME, BLUE), _frag(2, 0, 20, THEM, WHITE),
                   _frag(3, 60, 90, THEM, BLUE), _frag(4, 60, 90, ME, WHITE)], ignore_index=True)
    me, opp = singles_chains(TrackIndex(d), CAL, 1)
    assert sorted(me) == [1, 3] and sorted(opp) == [2, 4]


def test_a_wrong_position_stitch_is_undone_by_colour():
    """The opponent walks past right where you were last seen (it happened at 0:52)."""
    d = pd.concat([_frag(1, 0, 20, ME, BLUE), _frag(7, 20.2, 30, ME, WHITE), _frag(2, 0, 20, THEM, WHITE),
                   _frag(3, 40, 60, ME, BLUE)], ignore_index=True)
    me, _ = singles_chains(TrackIndex(d), CAL, 1)
    assert sorted(me) == [1, 3]


def test_two_people_on_screen_at_once_are_never_both_you():
    """Someone else in blue on the court at the same moment."""
    d = _game(_frag(8, 45, 58, 10.0, (92, 129, 108)))
    me, _ = singles_chains(TrackIndex(d), CAL, 1)
    assert 3 in me and 8 not in me


def test_matching_shirts_change_nothing():
    """No contrast: colour can't decide, so say so instead of guessing."""
    assert singles_chains(TrackIndex(_game(them=BLUE)), CAL, 1) is None


def test_tracks_from_before_colours_were_recorded_change_nothing():
    d = _game().drop(columns=list(SHIRT_COLS))
    assert singles_chains(TrackIndex(d), CAL, 1) is None


def test_a_player_whose_shirt_was_never_seen_changes_nothing():
    assert singles_chains(TrackIndex(_game(me=(None, None, None))), CAL, 1) is None


def test_the_shirt_is_read_from_the_chest_not_the_background():
    img = np.zeros((200, 200, 3), np.uint8)
    img[:] = (40, 160, 40)                                  # green court
    img[60:100, 80:120] = (200, 120, 40)                    # blue shirt (BGR)
    L, a, b = shirt_lab(img, (75, 40, 125, 160))
    assert b < 115                                          # blue, not green
    assert shirt_lab(img, (75, 40, 77, 44)) == (None, None, None)          # too small to read
    assert shirt_lab(img, (-500, -500, -400, -300)) == (None, None, None)  # off the picture


def test_old_tracks_without_colours_are_redone_on_the_next_analysis(monkeypatch):
    meta = {"model": tracking.MODEL_NAME, "imgsz": tracking.pose_imgsz()}
    assert tracking.tracks_are_stale(meta) is True
    assert tracking.tracks_are_stale({**meta, "shirts": True}) is False
    assert tracking.tracks_are_stale(None) is False         # no record at all: still trusted


# ── tapping yourself at a moment you are actually on screen ─────────────

def test_a_tap_is_looked_up_at_the_moment_it_was_made():
    d = pd.concat([_frag(1, 0, 5, 20, WHITE), _frag(2, 30, 40, 20, BLUE)], ignore_index=True)
    at = (200.0, 270.0)
    assert pick_subject(d, at) == 1
    assert pick_subject(d, at, at_frame=33 * 30) == 2


def test_the_nearest_moment_wins_even_if_it_is_just_before():
    d = pd.concat([_frag(1, 28, 29.9, 20, BLUE), _frag(2, 32, 40, 20, WHITE)], ignore_index=True)
    assert pick_subject(d, (200.0, 270.0), at_frame=30 * 30) == 1


def test_a_tap_on_nobody_still_says_so():
    with pytest.raises(PlayerNotFound):
        pick_subject(_frag(1, 0, 5, 20, WHITE), (200.0, 270.0), at_frame=100 * 30)


def test_the_calibration_accepts_the_moment_and_rejects_nonsense():
    from pydantic import ValidationError

    from api.sessions import Calibration
    base = {"corners_px": [[0, 0], [1, 0], [1, 1], [0, 1]], "self_px": [0.5, 0.5]}
    assert Calibration(**base).self_t is None
    assert Calibration(**base, self_t=12.5).self_t == 12.5
    for bad in (-1, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            Calibration(**base, self_t=bad)
    assert json.loads(Calibration(**base, self_t=3).model_dump_json())["self_t"] == 3
