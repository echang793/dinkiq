"""Find the court in one picture.

Straight segments -> candidate lines -> every pair of "long" lines with every pair of "cross" lines is a possible
court under each labelling (which two of the sidelines/centre line, which two of the baselines/kitchen lines). Most
are impossible for an upright camera and are dropped by geometry alone; the rest are scored by how much of the whole
court's line work is really there, and the best is refined, lens bend included.

It suggests; the user checks. None when the evidence is thin.
"""

from itertools import combinations

import cv2
import numpy as np
from scipy.optimize import least_squares

from court import CORNER_TARGETS, KITCHEN_TARGETS, LENS_CENTRE, LENS_HALF_W, _straighten

W, H = 1280, 720
MAX_BYTES = 12 * 1024 * 1024
LINES = [((0, 0), (20, 0)), ((20, 0), (20, 44)), ((20, 44), (0, 44)), ((0, 44), (0, 0)),
         ((0, 15), (20, 15)), ((0, 29), (20, 29)), ((10, 0), (10, 15)), ((10, 29), (10, 44))]
CROSS = (0, 2, 4, 5)                                # the rest run along the court
PER_LINE = 24
LONG_LABELS, CROSS_LABELS = list(combinations((0, 10, 20), 2)), list(combinations((0, 15, 29, 44), 2))

BENDS = (0.0, 0.06, 0.12, 0.18)
MIN_SEGMENT = 28.0
TOP_LINES = 30
ANGLE_BINS = 12
NEAR_PX = 3.5
FOCALS = np.geomspace(0.35, 2.5, 9) * W             # ultra-wide to moderate tele
MIN_UPRIGHT = 0.55                                  # how vertical the court's normal must look to the camera
REFINE = 10                                         # of those, over all bends, refined
KEEP = 6                                            # distinct hypotheses kept per bend

MIN_SUPPORT = 0.62                                  # of the visible line work
MIN_LINE = 0.5                                      # a line with this much of it found counts as seen
MIN_SEEN_EACH_WAY = 2
MIN_FOUND_PX = 900.0
UNEXPLAINED_PX = 60.0
MIN_PAINT = 15.0                                    # grey levels a line stands out by
SNAP_STRETCH, SNAP_MAX = 160.0, (80.0, 8.0)         # px of line used beside a point; furthest a corner / kitchen corner may move
EDGE_COST = 30.0                                    # holds the second lens number at 0 unless the lines ask for it
NET_SLANT = 0.14                                    # sine of 8 degrees
CAMERA_HEIGHT_FT = (2.0, 60.0)
MIN_AREA = 0.02                                     # of the picture
REACH = 0.74                                        # corners, from the middle: what the marking screen can show


def _segments(gray: np.ndarray) -> np.ndarray:
    found = cv2.createLineSegmentDetector().detect(gray)[0]
    seg = np.asarray(found if found is not None else [], dtype=float).reshape(-1, 4)
    return seg[np.hypot(seg[:, 2] - seg[:, 0], seg[:, 3] - seg[:, 1]) >= MIN_SEGMENT]


def _merge(seg: np.ndarray) -> np.ndarray:
    """Collinear pieces (and the two edges of one painted line) as homogeneous lines, most evidence first."""
    length = np.hypot(seg[:, 2] - seg[:, 0], seg[:, 3] - seg[:, 1])
    left, out = list(np.argsort(-length)), []
    while left:
        i = left[0]
        a, b = seg[i, :2], seg[i, 2:]
        for _ in range(2):
            d = (b - a) / np.hypot(*(b - a))
            n = np.array([-d[1], d[0]])
            same = [j for j in left if max(abs((seg[j, :2] - a) @ n), abs((seg[j, 2:] - a) @ n)) < 5.0]
            same = same or [i]
            pts, w = np.vstack([seg[same, :2], seg[same, 2:]]), np.tile(length[same], 2)
            mid = np.average(pts, axis=0, weights=w)
            d = np.linalg.svd((pts - mid) * np.sqrt(w)[:, None])[2][0]
            a, b = mid, mid + 100 * d
        left = [j for j in left if j not in same and j != i]
        out.append((length[same].sum(), *np.cross([*a, 1.0], [*b, 1.0])))
    out.sort(key=lambda r: -r[0])
    lines = np.array(out)[:TOP_LINES, 1:]
    return lines / np.hypot(lines[:, 0], lines[:, 1])[:, None]


def _evidence(seg: np.ndarray) -> np.ndarray:
    """(bins, H, W): distance to the nearest segment running roughly that way."""
    ang = np.arctan2(seg[:, 3] - seg[:, 1], seg[:, 2] - seg[:, 0]) % np.pi
    maps = []
    for k in range(ANGLE_BINS):
        off = np.abs((ang - (k + 0.5) * np.pi / ANGLE_BINS + np.pi / 2) % np.pi - np.pi / 2)
        canvas = np.full((H, W), 255, np.uint8)
        for x1, y1, x2, y2 in seg[off < np.pi / ANGLE_BINS].round().astype(int):
            cv2.line(canvas, (x1, y1), (x2, y2), 0, 1)
        maps.append(np.minimum(cv2.distanceTransform(canvas, cv2.DIST_L2, 3), 50.0) if (canvas == 0).any()
                    else np.full((H, W), 50.0, np.float32))
    return np.array(maps, dtype=np.float32)


_T = np.array([np.linspace(a, b, PER_LINE) for a, b in LINES], dtype=float)           # (8, PER_LINE, 2)
_TH = np.concatenate([_T, np.ones((*_T.shape[:2], 1))], axis=2)


def _support(Hs: np.ndarray, maps: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per homography (court -> picture) and line: visible length in px, share of it found, mean distance."""
    p = np.einsum("nij,lkj->nlki", Hs, _TH)
    with np.errstate(divide="ignore", invalid="ignore"):
        xy = p[..., :2] / p[..., 2:]
    xy = np.where(np.isfinite(xy), np.clip(xy, -1e5, 1e5), -1e5)
    step = np.diff(xy, axis=2, append=xy[:, :, -1:] * 2 - xy[:, :, -2:-1])
    k = ((np.arctan2(step[..., 1], step[..., 0]) % np.pi) / np.pi * ANGLE_BINS).astype(int) % ANGLE_BINS
    xi, yi = xy[..., 0].round().astype(int), xy[..., 1].round().astype(int)
    vis = (xi >= 2) & (xi < W - 2) & (yi >= 2) & (yi < H - 2)
    d = np.where(vis, maps[k, np.clip(yi, 0, H - 1), np.clip(xi, 0, W - 1)], 50.0)
    w = np.where(vis, np.minimum(np.hypot(step[..., 0], step[..., 1]), 200.0), 0.0)
    length = w.sum(axis=2)
    return length, (w * (d < NEAR_PX)).sum(axis=2) / np.maximum(length, 1e-6), (w * d).sum(axis=2) / np.maximum(length, 1e-6)


def _score(Hs: np.ndarray, maps: np.ndarray) -> np.ndarray:
    length, share, _ = _support(Hs, maps)
    return (length * (share - 0.45)).sum(axis=1)


def _plausible(Hs: np.ndarray) -> np.ndarray:
    """Could an upright camera with some ordinary lens see a flat 20 x 44 ft court like this?"""
    C = np.array([[1, 0, -W / 2], [0, 1, -H / 2], [0, 0, 1.0]]) @ Hs
    z = np.einsum("nj,kj->nk", Hs[:, 2], np.array([[0, 0, 1], [20, 0, 1], [20, 44, 1], [0, 44, 1.0]]))
    C = C * np.sign(z[:, :1])[:, None]
    ok = (np.abs(np.sign(z).sum(axis=1)) == 4)
    best, up, high = np.full(len(Hs), np.inf), np.zeros(len(Hs)), np.zeros(len(Hs))
    for f in FOCALS:
        r = C / np.array([f, f, 1.0])[None, :, None]
        n1, n2 = np.linalg.norm(r[:, :, 0], axis=1) + 1e-12, np.linalg.norm(r[:, :, 1], axis=1) + 1e-12
        bad = np.abs((r[:, :, 0] * r[:, :, 1]).sum(axis=1) / (n1 * n2)) + np.abs(np.log(n1 / n2))
        normal = np.cross(r[:, :, 0], r[:, :, 1]) / (n1 * n2)[:, None]
        up = np.where(bad < best, np.abs(normal[:, 1]), up)
        high = np.where(bad < best, np.abs((normal * r[:, :, 2]).sum(axis=1)) / np.sqrt(n1 * n2), high)
        best = np.minimum(best, bad)
    return ok & (best < 0.22) & (up > MIN_UPRIGHT) & (high > CAMERA_HEIGHT_FT[0]) & (high < CAMERA_HEIGHT_FT[1])


def _hypotheses(lines: np.ndarray) -> np.ndarray:
    n = len(lines)
    if n < 4:
        return np.empty((0, 3, 3))
    pairs = np.array(list(combinations(range(n), 2)))
    meet = np.cross(lines[:, None], lines[None, :])
    with np.errstate(divide="ignore", invalid="ignore"):
        meet = meet[..., :2] / meet[..., 2:]
    L, X = np.meshgrid(np.arange(len(pairs)), np.arange(len(pairs)), indexing="ij")
    a, b = pairs[L.ravel()].T
    c, d = pairs[X.ravel()].T
    use = (a != c) & (a != d) & (b != c) & (b != d)
    a, b, c, d = a[use], b[use], c[use], d[use]
    q = np.stack([meet[a, c], meet[b, c], meet[b, d], meet[a, d]], axis=1)
    near = np.isfinite(q).all(axis=(1, 2)) & (np.abs(q - [W / 2, H / 2]) < [1.3 * W, 1.3 * H]).all(axis=(1, 2))
    q = q[near]
    e = np.roll(q, -1, axis=1) - q
    turn = e[:, :, 0] * np.roll(e, -1, axis=1)[:, :, 1] - e[:, :, 1] * np.roll(e, -1, axis=1)[:, :, 0]
    flip = (turn < 0).all(axis=1)
    q[flip] = q[flip][:, [3, 2, 1, 0]]                   # mirror images become the right way round
    q = q[((turn > 0).all(axis=1) | flip) & (np.abs(turn).min(axis=1) > 250)]
    # unit square -> quad
    x, y = q[..., 0], q[..., 1]
    dx1, dx2, sx = x[:, 1] - x[:, 2], x[:, 3] - x[:, 2], x[:, 0] - x[:, 1] + x[:, 2] - x[:, 3]
    dy1, dy2, sy = y[:, 1] - y[:, 2], y[:, 3] - y[:, 2], y[:, 0] - y[:, 1] + y[:, 2] - y[:, 3]
    den = dx1 * dy2 - dx2 * dy1
    g, h = (sx * dy2 - dx2 * sy) / den, (dx1 * sy - sx * dy1) / den
    Q = np.stack([x[:, 1] - x[:, 0] + g * x[:, 1], x[:, 3] - x[:, 0] + h * x[:, 3], x[:, 0],
                  y[:, 1] - y[:, 0] + g * y[:, 1], y[:, 3] - y[:, 0] + h * y[:, 3], y[:, 0],
                  g, h, np.ones_like(g)], axis=1).reshape(-1, 3, 3)
    out = []
    for x0, x1 in LONG_LABELS:
        for y0, y1 in CROSS_LABELS:
            A = np.array([[1 / (x1 - x0), 0, -x0 / (x1 - x0)], [0, 1 / (y1 - y0), -y0 / (y1 - y0)], [0, 0, 1.0]])
            Hs = Q @ A
            out.append(Hs[_plausible(Hs)])
    return np.concatenate(out)


def _bend_back(flat: np.ndarray, bend: float, edge: float = 0.0) -> np.ndarray:
    """`edge` eases the bend toward the sides of the picture, as wide phone lenses do after their own correction."""
    d = u = np.clip(flat - LENS_CENTRE, -1e5, 1e5)
    for _ in range(20 if bend or edge else 0):
        r2 = np.minimum(np.sum((d / LENS_HALF_W) ** 2, axis=-1, keepdims=True), 4.0)
        d = u * np.clip(1 - bend * r2 + edge * r2 ** 2, 0.2, 1.5)
    return LENS_CENTRE + d


def _project(par: np.ndarray, pts: np.ndarray) -> np.ndarray:
    p = np.concatenate([pts, np.ones((*pts.shape[:-1], 1))], axis=-1) @ np.append(par[:8], 1.0).reshape(3, 3).T
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        flat = np.nan_to_num(p[..., :2] / p[..., 2:], nan=1e5, posinf=1e5, neginf=-1e5)
    return _bend_back(flat, *par[8:])


_SCALE = np.array([10, 10, 100, 10, 10, 100, .01, .01, .1, .1])


def _refine(Hm: np.ndarray, bend: float, maps: np.ndarray) -> np.ndarray:
    """Slide the whole court onto the segments of the ORIGINAL picture; homography and bend together."""
    smooth = np.array([cv2.GaussianBlur(m, (3, 3), 0) for m in maps])
    par = np.append((Hm / Hm[2, 2]).ravel()[:8], bend)

    def residuals(v: np.ndarray, cap: float) -> np.ndarray:
        xy = _project(v, _T)
        step = np.gradient(xy, axis=1)
        k = ((np.arctan2(step[..., 1], step[..., 0]) % np.pi) / np.pi * ANGLE_BINS).astype(int) % ANGLE_BINS
        out = np.zeros(k.shape)
        for b in np.unique(k):
            m = k == b
            out[m] = cv2.remap(smooth[b], xy[m][:, 0].astype(np.float32), xy[m][:, 1].astype(np.float32),
                               cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0).ravel()
        return np.append(np.minimum(out, cap).ravel(), 20 * max(0.0, -v[8]) + 20 * max(0.0, v[8] - 0.3))

    for cap in (14.0, 6.0):
        par = least_squares(residuals, par, args=(cap,), x_scale=_SCALE[:9], diff_step=1e-4, max_nfev=25).x
    return par


def _paint(xy: np.ndarray, gray: np.ndarray, reach: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For points along lines (..., n, 2): the normals, how far along them the middle of a bright stripe is, and
    whether there is one."""
    step = np.gradient(xy, axis=-2)
    n = np.stack([-step[..., 1], step[..., 0]], axis=-1) / np.maximum(np.linalg.norm(step, axis=-1, keepdims=True), 1e-9)
    off = np.arange(-float(reach), reach + 1)
    at = (xy[..., None, :] + off[:, None] * n[..., None, :]).astype(np.float32).reshape(-1, len(off), 2)
    prof = cv2.remap(gray, at[..., 0], at[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0).astype(float)
    over = prof - np.maximum(np.median(prof, axis=1), np.maximum(prof[:, 0], prof[:, -1]))[:, None]
    peak = over.max(axis=1)
    w = np.where(over > 0.5 * peak[:, None], over, 0.0)
    ok = (peak > MIN_PAINT) & (prof.min(axis=1) > 0) & ((w > 0).sum(axis=1) < 9)
    return n, ((w @ off) / np.maximum(w.sum(axis=1), 1e-9)).reshape(xy.shape[:-1]), ok.reshape(xy.shape[:-1])


def _polish(par: np.ndarray, gray: np.ndarray) -> np.ndarray:
    """From the edge of the paint to the middle of it."""
    par = np.append(par, 0.0)
    for _ in range(6):                                  # each round brings more of the paint within reach
        xy = _project(par, _T)
        normal, off, use = _paint(xy, gray, 8)
        if use.sum() < 40:
            break
        base, norm, goal, court = xy[use], normal[use], off[use], _T[use]
        par = least_squares(lambda v: np.append(((_project(v, court) - base) * norm).sum(axis=1) - goal,
                                                EDGE_COST * v[9]), par, loss="soft_l1",
                            x_scale=_SCALE, max_nfev=15).x
    return par


def _snap(par: np.ndarray, gray: np.ndarray) -> np.ndarray:
    """The eight points, each moved to where the two painted lines beside it really cross. A court seen from low
    down has needle-sharp corners, where a line 2 px off puts the crossing 50 px off."""
    targets = np.vstack([CORNER_TARGETS, KITCHEN_TARGETS]).astype(float)
    pts = _project(par, targets)
    for i, (x, y) in enumerate(targets):
        fits = []
        for toward in ([20 - x, y], [x, 22.0 if y in (0, 44) else (0.0 if y == 15 else 44.0)]):
            line = np.linspace([x, y], toward, 200)
            xy = _project(par, line)
            near = np.hypot(*(xy - pts[i]).T) < SNAP_STRETCH
            if near.sum() < 2:
                break
            xy = _project(par, np.linspace(line[0], line[near][-1], 40))
            normal, off, ok = _paint(xy, gray, 9)
            good = (xy + off[..., None] * normal)[ok]
            for _ in range(3):
                if len(good) < 12:
                    break
                mid = good.mean(axis=0)
                d = np.linalg.svd(good - mid)[2][0]
                miss = np.abs((good - mid) @ [-d[1], d[0]])
                if miss.max() < 1.0:
                    break
                good = good[miss <= max(1.0, 2 * np.median(miss))]
            if len(good) < 12:
                break
            fits.append(np.cross([*mid, 1.0], [*(mid + 100 * d), 1.0]))
        if len(fits) == 2:
            p = np.cross(*fits)
            if abs(p[2]) > 1e-9 and np.hypot(*(p[:2] / p[2] - pts[i])) < SNAP_MAX[i >= 4]:
                pts[i] = p[:2] / p[2]
    return pts


def _sane(par: np.ndarray) -> bool:
    """Still a court after refining: big enough to be the one being filmed, and its corners within reach."""
    c = _project(par, CORNER_TARGETS.astype(float))
    return bool(np.isfinite(c).all() and (np.abs(c - [W / 2, H / 2]) <= [REACH * W, REACH * H]).all()
                and cv2.contourArea(c.astype(np.float32)) >= MIN_AREA * W * H and -0.05 <= par[8] <= 0.6
                and _plausible(np.append(par[:8], 1.0).reshape(1, 3, 3))[0])


def _unexplained(xy: np.ndarray, seg: np.ndarray) -> float:
    """Length of long straight lines on the supposed court that are none of its lines: the real court's own lines,
    when this one is a wrong reading of them."""
    mid = (seg[:, :2] + seg[:, 2:]) / 2
    poly = np.nan_to_num(np.clip(xy[:4], -1e4, 1e4)).astype(np.float32).reshape(-1, 1, 2)      # the outline, curved if the lens is
    length = np.hypot(seg[:, 2] - seg[:, 0], seg[:, 3] - seg[:, 1])
    out, net = 0.0, xy[4:6].mean(axis=0)                # halfway between the kitchen lines
    along = net[-1] - net[0]
    for m, s, n in zip(mid, seg, length):
        slant = abs(np.cross(np.append(along, 0), np.append(s[2:] - s[:2], 0))[2]) / max(np.hypot(*along) * n, 1e-9)
        if n < UNEXPLAINED_PX or slant < NET_SLANT or cv2.pointPolygonTest(poly, (float(m[0]), float(m[1])), True) < 6:
            continue
        ends = np.stack([s[:2], m, s[2:]])
        gap = np.sqrt(((xy[:, :, None] - ends) ** 2).sum(axis=-1)).min(axis=1).max(axis=1)     # per line: its worst end
        reach = np.hypot(*(xy[:, 1] - xy[:, 0]).T) / 2 + 8                                       # samples are this far apart
        if (gap > reach).all():
            out += n
    return out


def _judge(par: np.ndarray, maps: np.ndarray, seg: np.ndarray) -> tuple[float, bool]:
    """(score, good enough to show) against the original picture."""
    xy = _project(par, _T)
    step = np.gradient(xy, axis=1)
    k = ((np.arctan2(step[..., 1], step[..., 0]) % np.pi) / np.pi * ANGLE_BINS).astype(int) % ANGLE_BINS
    xi, yi = (np.clip(np.nan_to_num(xy[..., j]), -1e5, 1e5).round().astype(int) for j in (0, 1))
    vis = (xi >= 2) & (xi < W - 2) & (yi >= 2) & (yi < H - 2)
    hit = vis & (maps[k, np.clip(yi, 0, H - 1), np.clip(xi, 0, W - 1)] < NEAR_PX)
    w = np.hypot(step[..., 0], step[..., 1]) * vis
    length, found = w.sum(axis=1), (w * hit).sum(axis=1)
    seen = (found / np.maximum(length, 1e-6) >= MIN_LINE) & (length > 25)
    across = sum(bool(seen[i]) for i in CROSS)
    along = int(seen[1]) + int(seen[3]) + int(seen[6] or seen[7])
    good = (found.sum() >= MIN_SUPPORT * length.sum() and found.sum() >= MIN_FOUND_PX
            and across >= MIN_SEEN_EACH_WAY and along >= MIN_SEEN_EACH_WAY)
    odd = _unexplained(xy, seg)
    return float(found.sum() - 0.45 * length.sum() - 1.5 * odd), bool(good and odd < 0.5 * found.sum())


def find(img: np.ndarray) -> dict | None:
    """{corners_px, kitchen_px} in the pixels of `img` (the order calibration uses), or None."""
    h, w = img.shape[:2]
    gray = cv2.cvtColor(cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    seg = _segments(gray)
    if len(seg) < 4:
        return None
    maps = _evidence(seg)
    tries: list[tuple[float, bool, np.ndarray]] = []
    for bend in BENDS:
        flat = np.hstack([_straighten(seg[:, :2], bend), _straighten(seg[:, 2:], bend)])
        Hs = _hypotheses(_merge(flat))
        if not len(Hs):
            continue
        flat_maps = _evidence(flat) if bend else maps
        score = np.concatenate([_score(c, flat_maps) for c in np.array_split(Hs, len(Hs) // 4000 + 1)])
        picked: list[np.ndarray] = []
        for i in np.argsort(-score)[:100 * KEEP]:
            c = cv2.perspectiveTransform(CORNER_TARGETS.reshape(-1, 1, 2).astype(float), Hs[i]).reshape(-1, 2)
            if all(np.abs(c - o).max() > 12 for o in picked):
                picked.append(c)
                par = np.append((Hs[i] / Hs[i][2, 2]).ravel()[:8], bend)
                tries.append((_judge(par, maps, seg)[0], False, par))
            if len(picked) >= KEEP:
                break
    if not tries:
        return None
    tries.sort(key=lambda t: -t[0])
    done, seen = [], []
    for _, _, par in tries:
        c = _project(par, CORNER_TARGETS.astype(float))
        if len(seen) >= REFINE or any(np.abs(c - o).max() < 15 for o in seen):
            continue                                    # the same court, found again with another bend
        seen.append(c)
        par = _refine(np.append(par[:8], 1.0).reshape(3, 3), par[8], maps)
        if _sane(par):
            done.append((*_judge(par, maps, seg), par))
    score, good, par = max(done, key=lambda t: t[0], default=(0.0, False, None))
    if not good:
        return None
    better = _polish(par, gray)
    par = better if _sane(better) else par
    pts = _snap(par, gray)
    corners, kitchen = pts[:4], pts[4:]
    lower = corners[:2].mean(axis=0) - corners[2:].mean(axis=0)
    # the far end is the one higher up in the picture; seen from the side neither is, so always the right-hand one
    if lower[1] > 0.1 * abs(lower[0]) or (abs(lower[1]) <= 0.1 * abs(lower[0]) and lower[0] < 0):
        corners, kitchen = corners[[2, 3, 0, 1]], kitchen[[2, 3, 0, 1]]
    to = np.array([w / W, h / H])
    return {"corners_px": (corners * to).round(1).tolist(), "kitchen_px": (kitchen * to).round(1).tolist()}
