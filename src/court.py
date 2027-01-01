"""Court geometry and pixel->court-coordinate homography.

Coordinate system (feet): x in [0, 20] across the width, y in [0, 44] along the
length. Net at y = 22. Non-volley-zone (kitchen) lines at y = 15 and y = 29.

Calibration corners are the four OUTER corners of the court, clicked in order:
far-left, far-right, near-right, near-left (as seen from the camera).
"""

import json
from pathlib import Path

import cv2
import numpy as np

COURT_W = 20.0
COURT_L = 44.0
NET_Y = 22.0
NVZ_DEPTH = 7.0  # kitchen line is 7 ft from the net on each side

# shared by points.py (in/out call) and shots.py (serve/landing lookup) so
# the two stages agree on which bounce belongs to which hit — they used to
# drift (2.0s vs 2.5s), which could make a shot plot as clearly out on the
# shot map while points.py reported no unforced error for the same rally
BOUNCE_LOOKUP_WINDOW_S = 2.5

# Court-space targets for the four clicked corners (same click order as docstring):
# far-left=(0,0), far-right=(20,0), near-right=(20,44), near-left=(0,44)
CORNER_TARGETS = np.array(
    [[0.0, 0.0], [COURT_W, 0.0], [COURT_W, COURT_L], [0.0, COURT_L]],
    dtype=np.float32,
)
# Kitchen (NVZ) line x sideline intersections, same click order:
# far-left=(0,15), far-right=(20,15), near-right=(20,29), near-left=(0,29)
KITCHEN_TARGETS = np.array(
    [[0.0, NET_Y - 7.0], [COURT_W, NET_Y - 7.0],
     [COURT_W, NET_Y + 7.0], [0.0, NET_Y + 7.0]],
    dtype=np.float32,
)


# An ultra-wide phone lens bends the court lines, which no homography can follow (measured: taps up to 19 px
# off a straight-line fit). One distortion number, about the centre of the 1280x720 analysis frame, is
# fitted to the eight taps -- and only used when it explains most of their misfit, so ordinary lenses and
# sloppy taps are not "corrected" into something worse.
LENS_CENTRE, LENS_HALF_W = np.array([640.0, 360.0]), 640.0
MAX_BEND = 0.3
BEND_MUST_EXPLAIN = 0.5      # share of the squared misfit it has to remove
BALL_RADIUS_FT = 0.121
SPOT_PX = 2.5                # how exactly a bounce is located in the picture
BEND_MIN_MISFIT_PX = 3.0     # below this the straight fit is already as good as taps get


def _straighten(px: np.ndarray, bend: float) -> np.ndarray:
    if not bend:
        return np.asarray(px)
    d = np.asarray(px, dtype=np.float64) - LENS_CENTRE
    return LENS_CENTRE + d / np.maximum(1 - bend * np.sum((d / LENS_HALF_W) ** 2, axis=1, keepdims=True), 0.2)


def _measure_bend(src8: np.ndarray) -> float:
    targets = np.vstack([CORNER_TARGETS, KITCHEN_TARGETS]).astype(np.float64)

    def misfit(bend: float) -> float:
        flat = _straighten(src8, bend).astype(np.float64)
        H, _ = cv2.findHomography(targets, flat, method=0)
        if H is None:
            return np.inf
        return float(np.mean(np.sum((cv2.perspectiveTransform(targets.reshape(-1, 1, 2), H).reshape(-1, 2) - flat) ** 2, axis=1)))

    straight = misfit(0.0)
    if not BEND_MIN_MISFIT_PX ** 2 < straight < np.inf:
        return 0.0
    best = min(np.linspace(0.0, MAX_BEND, 61), key=misfit)      # phones bend outwards (barrel) only
    return round(float(best), 3) if misfit(best) <= (1 - BEND_MUST_EXPLAIN) * straight else 0.0


class CourtCalibration:
    """Homography from clicked reference points.

    4 outer corners are required. 4 kitchen-line intersections are optional but
    strongly improve accuracy: baseline corners are often estimated (off-frame
    or far away), while kitchen corners sit near the net where the lines are
    clearly visible — 8 correspondences give a least-squares fit anchored
    exactly in the zone that kitchen-time metrics depend on.
    """

    def __init__(self, corners_px: list[list[float]],
                 kitchen_px: list[list[float]] | None = None):
        if len(corners_px) != 4:
            raise ValueError("need exactly 4 corners")
        if kitchen_px is not None and len(kitchen_px) != 4:
            raise ValueError("kitchen_px must have exactly 4 points when given")
        self.corners_px = corners_px
        self.kitchen_px = kitchen_px
        self.bend = 0.0                         # lens distortion, see _measure_bend
        self.error_ft: float | None = None      # typical miss of the marked points; None when 4 points fit exactly
        src = np.array(corners_px, dtype=np.float32)
        if kitchen_px is None:
            self.H = cv2.getPerspectiveTransform(src, CORNER_TARGETS)
        else:
            src8 = np.vstack([src, np.array(kitchen_px, dtype=np.float32)])
            dst8 = np.vstack([CORNER_TARGETS, KITCHEN_TARGETS])
            self.bend = _measure_bend(src8)
            # fitted court -> picture, then inverted: taps are off by pixels, not feet. Fitting in feet gives the far
            # side of a low camera, where a pixel is feet, most of the say (it put a corner 27 px from its tap).
            out, _ = cv2.findHomography(dst8.astype(np.float64), _straighten(src8, self.bend).astype(np.float64), method=0)
            if out is None or not np.isfinite(out).all() or abs(np.linalg.det(out)) < 1e-12:
                raise ValueError("degenerate calibration points")
            self.H = np.linalg.inv(out)
            self.error_ft = round(float(np.sqrt(np.mean(np.sum((self.to_court(src8) - dst8) ** 2, axis=1)))), 2)

    def to_court(self, points_px: np.ndarray) -> np.ndarray:
        """Map (N,2) pixel points to (N,2) court-feet coordinates."""
        pts = _straighten(np.asarray(points_px, dtype=np.float64).reshape(-1, 2), self.bend)
        out = cv2.perspectiveTransform(pts.reshape(-1, 1, 2).astype(np.float32), self.H)
        return out.reshape(-1, 2)

    def to_image(self, points_ft: np.ndarray) -> np.ndarray:
        """Map (N,2) court-feet points to (N,2) pixels: the inverse of to_court."""
        pts = np.asarray(points_ft, dtype=np.float64).reshape(-1, 1, 2)
        flat = cv2.perspectiveTransform(pts, np.linalg.inv(self.H)).reshape(-1, 2) - LENS_CENTRE
        d = flat
        for _ in range(20 if self.bend else 0):     # d = flat * (1 - bend * |d|^2), solved by iterating
            d = flat * np.maximum(1 - self.bend * np.sum((d / LENS_HALF_W) ** 2, axis=1, keepdims=True), 0.2)
        return LENS_CENTRE + d

    def under_ball(self, points_px: np.ndarray) -> np.ndarray:
        """Where the ball touches the ground, from where its centre is seen: a radius lower. Small, but from a low
        camera those 3 px are several feet of court width."""
        p = np.asarray(points_px, dtype=float).reshape(-1, 2)
        ft_per_px = np.hypot(*(self.to_court(p + [1.0, 0.0]) - self.to_court(p)).T)
        return p + np.column_stack([np.zeros(len(p)), BALL_RADIUS_FT / np.maximum(ft_per_px, 1e-3)])

    def spot_error(self, points_px: np.ndarray, px: float = SPOT_PX) -> np.ndarray:
        """(N,2) feet: how far off x and y can be where a ball touched the ground at these pixels. A few pixels
        are inches near the camera and many feet at the far side of a low one, so it is measured at each spot; how
        well the court was marked comes on top."""
        p = np.asarray(points_px, dtype=float).reshape(-1, 2)
        moved = [np.abs(self.to_court(p + d) - self.to_court(p - d)) / 2 for d in (np.array([px, 0.0]), np.array([0.0, px]))]
        return np.maximum(*moved) + (self.error_ft or 0.0)

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(
            {"corners_px": self.corners_px, "kitchen_px": self.kitchen_px}))

    @classmethod
    def load(cls, path: Path) -> "CourtCalibration":
        data = json.loads(path.read_text())
        return cls(data["corners_px"], data.get("kitchen_px"))


def court_px_width(corners_px: list[list[float]]) -> float:
    """Average of the two baseline pixel lengths -- the pixel-to-feet scale
    for the session's actual camera framing. Screen-space speeds (ball mph,
    wrist-swing speed) are meaningless as raw px/s across sessions shot at
    different distances/zooms; dividing by this first makes them comparable
    (see shots.mph_from_norm)."""
    (flx, fly), (frx, fry), (nrx, nry), (nlx, nly) = corners_px
    return (np.hypot(frx - flx, fry - fly) + np.hypot(nrx - nlx, nry - nly)) / 2.0


def dist_from_net(y: float) -> float:
    return abs(y - NET_Y)


def zone_for(y: float) -> str:
    """Coarse positional zone by distance from the net.

    kitchen: at/inside NVZ line (+1ft buffer for foot placement noise)
    transition: classic "no man's land"
    baseline: back of the court (includes standing behind the baseline)
    """
    d = dist_from_net(y)
    if d <= NVZ_DEPTH + 1.0:
        return "kitchen"
    if d <= 15.0:
        return "transition"
    return "baseline"


def on_court(x: float, y: float, margin: float = 4.0) -> bool:
    """Whether a point is on or near the court (margin allows out-of-bounds play)."""
    return -margin <= x <= COURT_W + margin and -margin <= y <= COURT_L + margin


def on_court_mask(points: np.ndarray, margin: float = 4.0,
                  margin_y: float | None = None) -> np.ndarray:
    """Vectorised on_court for an (N, 2) array of court-feet points. margin_y, when
    given, is the allowance past each BASELINE (the court's length axis) separately
    from the sideline margin: players routinely stand several feet behind it."""
    pts = np.asarray(points, dtype=float).reshape(-1, 2)
    my = margin if margin_y is None else margin_y
    return ((pts[:, 0] >= -margin) & (pts[:, 0] <= COURT_W + margin)
            & (pts[:, 1] >= -my) & (pts[:, 1] <= COURT_L + my))


# How far past the court boundary a bounce can plausibly be and still be a real shot
# landing, as opposed to a glare/reflection/spectator misdetection the classical ball
# detector locked onto. points.py's OUT_MARGIN (0.5 ft) is the strict in/out call; this
# just rejects bounces that can't belong to this court at all. (Was 15 ft: x=34 and
# y=-11 passed on the sample.)
PLAUSIBLE_BOUNCE_MARGIN = 8.0


def first_bounce_after(bounces, t0: float, until: float | None = None,
                       margin: float = PLAUSIBLE_BOUNCE_MARGIN):
    """The earliest plausible bounce after a hit at t0, or None.

    The one lookup shared by serve landings, opponent landings and rally outcomes
    (they used three slightly different ones and could disagree about the same
    shot). The window is BOUNCE_LOOKUP_WINDOW_S, but never past `until` -- pass the
    time of the NEXT hit, because a bounce after that belongs to that shot."""
    if bounces is None or not len(bounces):
        return None
    hi = t0 + BOUNCE_LOOKUP_WINDOW_S if until is None else min(t0 + BOUNCE_LOOKUP_WINDOW_S, until)
    b = bounces[(bounces["t"] > t0) & (bounces["t"] < hi)]
    if not len(b):
        return None
    ok = b[on_court_mask(b[["x", "y"]].to_numpy(), margin)]
    return ok.sort_values("t").iloc[0] if len(ok) else None
