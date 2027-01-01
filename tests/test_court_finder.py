"""Finding the court lines in a picture, so the user checks eight points instead of placing them."""

import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fastapi.testclient import TestClient

import court_finder
import server
from court import CORNER_TARGETS, KITCHEN_TARGETS, CourtCalibration

client = TestClient(server.app)
BEHIND = [[440, 300], [840, 300], [1180, 680], [100, 680]]
TARGETS = np.vstack([CORNER_TARGETS, KITCHEN_TARGETS])


def _picture(corners, clutter=True, court=True, bend=0.0):
    """A court as a phone sees it: coloured ground, white lines, a fence, a person, grain."""
    rng = np.random.default_rng(3)
    img = np.full((720, 1280, 3), (70, 110, 80), np.uint8)
    cal = CourtCalibration(corners)
    cal.bend = bend
    if court:
        cv2.fillPoly(img, [cal.to_image(CORNER_TARGETS).astype(np.int32)], (150, 90, 40))
        for a, b in court_finder.LINES:
            pts = cal.to_image(np.linspace(a, b, 40)).round().astype(np.int32)
            cv2.polylines(img, [pts], False, (235, 235, 235), 3, cv2.LINE_AA)
    if clutter:
        cv2.rectangle(img, (0, 0), (1280, 200), (40, 60, 40), -1)
        for x in range(60, 1280, 170):
            cv2.line(img, (x, 30), (x, 200), (120, 120, 120), 3)
        cv2.rectangle(img, (560, 330), (620, 470), (200, 60, 60), -1)
    return cv2.GaussianBlur(np.clip(img + rng.normal(0, 5, img.shape), 0, 255).astype(np.uint8), (3, 3), 0)


def _seen_from(x, y, height, f, look=(10, 24)):
    """The corners as a level camera at court position (x, y) ft sees them."""
    eye, at = np.array([x, y, height]), np.array([*look, 0.0])
    fwd = (at - eye) / np.linalg.norm(at - eye)
    right = np.cross(fwd, [0, 0, 1.0])
    right /= np.linalg.norm(right)
    down = np.cross(fwd, right)
    out = []
    for cx, cy in CORNER_TARGETS:
        v = np.array([20 - cx, cy, 0.0]) - eye         # court x, y is left-handed seen from above
        out.append([640 + f * v @ right / (v @ fwd), 360 + f * v @ down / (v @ fwd)])
    return out


def _miss(found, corners, bend=0.0):
    cal = CourtCalibration(corners)
    cal.bend = bend
    truth = cal.to_image(TARGETS)
    got = np.array(found["corners_px"] + found["kitchen_px"], dtype=float)
    turned = np.vstack([got[[2, 3, 0, 1]], got[[6, 7, 4, 5]]])       # either end may be called "far"
    return min(np.abs(got - truth).max(), np.abs(turned - truth).max())


def test_a_court_seen_from_behind_is_found():
    got = court_finder.find(_picture(BEHIND))
    assert got and _miss(got, BEHIND) < 6
    c = np.array(got["corners_px"])
    assert c[:2, 1].mean() < c[2:, 1].mean() and c[0, 0] < c[1, 0]       # C1 is the far-left corner as you look at it


def test_a_court_off_to_one_side_with_a_corner_cut_off():
    corners = _seen_from(x=27.0, y=58.0, height=9.0, f=1000.0)
    assert max(c[0] for c in corners) > 1280 or min(c[0] for c in corners) < 0
    got = court_finder.find(_picture(corners))
    assert got and _miss(got, corners) < 15


def test_a_phone_on_the_sideline():
    corners = _seen_from(x=42.0, y=22.0, height=6.0, f=560.0, look=(10, 22))
    got = court_finder.find(_picture(corners))
    assert got and _miss(got, corners) < 12


def test_a_wide_lens_that_bends_the_lines():
    got = court_finder.find(_picture(BEHIND, bend=0.12))
    assert got and _miss(got, BEHIND, bend=0.12) < 10


def test_no_court_is_said_so_rather_than_guessed():
    assert court_finder.find(_picture(BEHIND, court=False)) is None
    assert court_finder.find(np.zeros((720, 1280, 3), np.uint8)) is None


def _lines_px(corners, bend=0.0):
    cal = CourtCalibration(corners)
    cal.bend = bend
    return np.stack([cal.to_image(np.linspace(a, b, court_finder.PER_LINE)) for a, b in court_finder.LINES])


def test_a_reading_that_ignores_painted_lines_on_the_court_is_marked_down():
    """Both of these fit the outline in a real side-on recording; the second was offered although it left the
    kitchen lines unexplained."""
    right = _lines_px([[901, 457], [1143, 490], [-5, 491], [286, 456]], bend=0.1)
    wrong = _lines_px([[352, 451], [848, 449], [1196, 489], [-58, 490]], bend=0.1)
    painted = np.hstack([right[:, 0], right[:, -1]])
    assert court_finder._unexplained(right, painted) == 0
    assert court_finder._unexplained(wrong, painted) > 100


def test_the_net_is_not_held_against_the_right_court():
    lines = _lines_px(BEHIND)
    net = lines[4:6].mean(axis=0)
    assert court_finder._unexplained(lines, np.hstack([net[0], net[-1]])[None]) == 0


def test_points_at_the_horizon_stay_finite():
    """One real frame crashed the search: a candidate with a point on the horizon gave the solver an infinity."""
    par = np.array([10.0, 1, 100, 1, 10, 100, -0.05, 0, 0.2, 0.1])          # x = 20 ft lies exactly on the horizon
    assert np.isfinite(court_finder._project(par, TARGETS.astype(float))).all()


def _post(body):
    return client.post("/api/court-guess", content=body, headers={"Content-Type": "image/jpeg"})


def test_the_answer_is_in_the_pixels_of_the_picture_that_was_sent():
    img = cv2.resize(_picture(BEHIND), (1920, 1080))
    r = _post(cv2.imencode(".jpg", img)[1].tobytes())
    assert r.status_code == 200 and r.json()["found"] is True
    assert r.json()["frame_size"] == [1920, 1080]
    got = {k: (np.array(r.json()[k]) / 1.5).tolist() for k in ("corners_px", "kitchen_px")}
    assert _miss(got, BEHIND) < 8


@pytest.mark.parametrize("body, code", [(b"not a picture", 400), (b"", 400), (b"x" * (court_finder.MAX_BYTES + 1), 413)],
                         ids=["junk", "empty", "huge"])
def test_junk_is_refused(body, code):
    assert _post(body).status_code == code


def test_nothing_found_is_an_answer_not_an_error():
    r = _post(cv2.imencode(".jpg", _picture(BEHIND, court=False))[1].tobytes())
    assert r.status_code == 200 and r.json() == {"found": False}
