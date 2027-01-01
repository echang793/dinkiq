"""Wide-angle phones bend straight lines; eight taps are enough to measure how much (src/court.py)."""

import numpy as np
import pandas as pd

from court import CORNER_TARGETS, KITCHEN_TARGETS, CourtCalibration
from points import rally_outcomes

GROUND = np.vstack([CORNER_TARGETS, KITCHEN_TARGETS]).astype(float)
CENTRE, HALF_W = np.array([640.0, 360.0]), 640.0


def _camera(ft, bend=0.0):
    """A camera 25 ft to the side of the net post, 6 ft up; `bend` > 0 is barrel distortion."""
    x, y = ft[:, 0] + 25.0, ft[:, 1] - 22.0           # away from the camera, along the court
    px = np.column_stack([-y / x * 620.0, 6.0 / x * 620.0])
    r2 = (px ** 2).sum(1, keepdims=True) / HALF_W ** 2
    return CENTRE + px * (1 - bend * r2)


def _cal(bend, jitter=0.0):
    px = _camera(GROUND, bend) + np.random.default_rng(0).normal(0, jitter, (8, 2))
    return CourtCalibration(px[:4].tolist(), px[4:].tolist())


def _grid():
    return np.array([[x, y] for x in (2, 10, 18) for y in (3, 12, 22, 32, 41)], float)


def test_bent_lines_are_straightened():
    c, want = _cal(0.12), _grid()
    err = np.hypot(*(c.to_court(_camera(want, 0.12)) - want).T)
    assert c.bend != 0 and err.max() < 1.0
    assert c.error_ft < 0.7


def test_a_normal_lens_is_left_alone():
    c, want = _cal(0.0, jitter=1.0), _grid()
    assert c.bend == 0
    assert np.hypot(*(c.to_court(_camera(want)) - want).T).max() < 3.0


def test_four_corners_alone_fit_exactly_so_they_say_nothing_about_error():
    px = _camera(GROUND)
    c = CourtCalibration(px[:4].tolist())
    assert c.bend == 0 and c.error_ft is None


def _outcome(x, y, ex=0.0, ey=0.0, sure=None, hitter="subject"):
    b = pd.DataFrame({"x": [x], "y": [y], "t": [1.4], "ex": [ex], "ey": [ey]})
    return rally_outcomes([{"start": 0.0, "end": 1.0, "hits": 2}], np.array([0.0, 1.0]), ["opponent1", hitter],
                          b, my_side_by_rally=[1], sure=sure)[0]


def test_a_ball_too_close_to_the_line_to_judge_is_not_called():
    assert _outcome(10, -1.5)["winner"] == "opp_team"                   # clearly long
    assert _outcome(10, -1.5, ey=2.0)["winner"] == "unknown"            # within the error at that spot
    assert _outcome(10, 1.0, ey=2.0)["winner"] == "unknown"             # just inside is no surer
    assert _outcome(10, -4.0, ey=2.0)["error_kind"] == "long"
    assert _outcome(10, 8.0, ey=2.0)["winner"] == "my_team"
    assert _outcome(-5, 8.0, ex=6.0, ey=1.0)["winner"] == "unknown"     # a low camera can't judge the far sideline
    assert _outcome(-5, 8.0, ex=1.0, ey=1.0)["error_kind"] == "wide"
    assert _outcome(-5, -6.0, ex=6.0, ey=1.0)["error_kind"] == "long"   # long is sure even if wide isn't
    assert _outcome(10, 24.0, ey=3.0)["winner"] == "unknown"            # which side of the net?
    assert _outcome(10, 0.3)["winner"] == "my_team"                     # unchanged when nothing is uncertain


def test_a_rally_is_not_scored_off_a_hit_that_was_only_heard():
    assert _outcome(10, 8.0, sure=[True, False])["winner"] == "unknown"
    assert _outcome(10, 8.0, sure=[False, True])["winner"] == "my_team"


def test_the_error_of_a_spot_grows_toward_the_far_sideline_of_a_low_camera():
    c = _cal(0.0)
    near, far = c.spot_error(_camera(np.array([[18.0, 12.0], [2.0, 12.0]])))     # (18 ft across is the far side)
    assert near[0] > far[0] and near[0] > 1.0


def test_the_ground_is_a_ball_radius_below_the_ball():
    c, spots = _cal(0.0), np.array([[6.0, 12.0], [14.0, 30.0]])
    away = spots[:, 0] + 25.0
    ball = _camera(spots) - np.column_stack([np.zeros(2), 0.121 / away * 620.0])      # its centre, 0.121 ft up
    assert np.hypot(*(c.to_court(c.under_ball(ball)) - spots).T).max() < 0.15


def test_court_to_picture_and_back():
    for bend in (0.0, 0.12):
        c = _cal(bend)
        assert np.abs(c.to_court(c.to_image(_grid())) - _grid()).max() < 0.05
