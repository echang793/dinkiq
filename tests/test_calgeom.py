"""The calibration screen fits the court to the user's taps in the browser, so they can see the
fitted court before analysing and get told which tap is off. That geometry is plain JS; run it
under node (skipped where node isn't installed)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parent.parent / "static" / "js" / "calgeom.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def run(script: str):
    prog = f"const g = require({json.dumps(str(JS))}); const out = (()=>{{ {script} }})(); console.log(JSON.stringify(out));"
    r = subprocess.run(["node", "-e", prog], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


# a plausible camera: a known court->image homography to generate "taps" from
H_TRUE = "[24.0, -3.0, 300.0, 1.5, 9.0, 120.0, 0.0004, 0.002]"


def pairs_js(n_kitchen: int = 4) -> str:
    return f"""
      const H = {H_TRUE}.concat([]);
      const proj = (x, y) => {{ const X = x/44, Y = y/44; const w = H[6]*X + H[7]*Y + 1;
        return [(H[0]*X + H[1]*Y + H[2])/w * 1000, (H[3]*X + H[4]*Y + H[5])/w * 1000]; }};
      const tg = g.CAL_CORNER_TARGETS.concat(g.CAL_KITCHEN_TARGETS).slice(0, 4 + {n_kitchen});
      const pairs = tg.map(t => [t, proj(t[0], t[1])]);
    """


def test_fit_recovers_a_known_camera():
    out = run(pairs_js() + """
      const fit = g.fitHomography(pairs, 1000);
      const probe = [[10, 22], [3, 40], [17, 8]];
      return probe.map(p => { const a = g.courtToImage(fit, p[0], p[1]); const b = proj(p[0], p[1]); return Math.hypot(a[0]-b[0], a[1]-b[1]); });
    """)
    assert max(out) < 1e-3          # px


def test_four_taps_are_enough_for_a_preview():
    out = run(pairs_js(0) + "const fit = g.fitHomography(pairs, 1000); return fit !== null && fit.length === 9;")
    assert out is True


def test_a_misplaced_kitchen_corner_is_named():
    out = run(pairs_js() + """
      pairs[6][1] = [pairs[6][1][0] + 45, pairs[6][1][1] - 20];      // K3 tapped ~49 px off
      const fit = g.fitHomography(pairs, 1000);
      const errs = g.reprojectionErrors(fit, pairs);
      return {worst: g.worstIndex(errs), max: Math.max(...errs)};
    """)
    assert out["worst"] == 6 and out["max"] > 15


def test_a_clean_fit_has_tiny_residuals():
    out = run(pairs_js() + "const fit = g.fitHomography(pairs, 1000); return Math.max(...g.reprojectionErrors(fit, pairs));")
    assert out < 1e-3


def test_collinear_taps_do_not_produce_a_fit():
    out = run("""
      const pairs = g.CAL_CORNER_TARGETS.map((t, i) => [t, [100 + i*50, 200]]);   // all on one line
      return g.fitHomography(pairs, 1000);
    """)
    assert out is None


# ── is this a good place for the camera? ────────────────────────────────

# the taps from the first real recording: a phone low on the sideline, on its widest lens
SIDELINE = [[911, 454], [1194, 490], [-55, 492], [283, 455], [701, 460], [817, 514], [388, 517], [500, 461]]
# a raised camera behind the baseline with everything in view
RAISED = [[430, 200], [850, 200], [1010, 560], [270, 560], [402, 292], [878, 292], [924, 398], [356, 398]]


def _check(taps, w=1280, h=720, scale=1):
    return run(f"""
      const taps = {json.dumps(taps)}.map(p => p.map(v => v * {scale}));
      const tg = g.CAL_CORNER_TARGETS.concat(g.CAL_KITCHEN_TARGETS);
      return g.courtCheck(g.fitHomography(taps.map((p, i) => [tg[i], p]), {w * scale}), {w * scale}, {h * scale});""")


def test_a_low_phone_on_the_sideline_is_called_out_with_what_to_do():
    r = _check(SIDELINE)
    text = " ".join(i["text"] for i in r["items"])
    assert r["verdict"] == "poor" and "Raise it" in text and "from the side" in text


def test_a_raised_camera_behind_the_baseline_passes():
    r = _check(RAISED)
    assert r["verdict"] == "good" and all(i["level"] == "good" for i in r["items"]), r


def test_the_verdict_does_not_depend_on_the_videos_resolution():
    a, b = _check(SIDELINE), _check(SIDELINE, scale=3)
    assert a["verdict"] == b["verdict"] and a["detail"] == pytest.approx(b["detail"], rel=0.01)


def test_upright_video_and_cut_off_corners_are_poor():
    assert _check(RAISED, w=700, h=1280)["verdict"] == "poor"
    assert any("cut off" in i["text"] for i in _check([[x - 500, y] for x, y in RAISED])["items"])


def test_taps_move_between_sizes_of_the_same_shape_only():
    assert run("return g.rescaleTaps([[1920, 1080]], [3840, 2160], [1280, 720]);") == [[640, 360]]
    assert run("return g.rescaleTaps([[1, 1]], [4032, 3024], [1280, 720]);") is None
    assert run("return g.rescaleTaps([[1, 1]], null, [1280, 720]);") is None


def test_the_preview_bends_with_a_wide_lens_exactly_like_the_server_does():
    """Real taps from an ultra-wide phone: straight green lines sat up to 19 px off correct taps and called them wrong."""
    import sys
    sys.path.insert(0, str(JS.parent.parent.parent / "src"))
    import numpy as np
    from court import CORNER_TARGETS, KITCHEN_TARGETS, CourtCalibration
    taps = [[911.5, 454.5], [1194.6, 489.7], [-54.7, 492.0], [282.7, 455.4], [701.5, 460.4], [817.1, 513.8], [387.7, 517.4], [499.8, 460.7]]
    cal = CourtCalibration(taps[:4], taps[4:])
    got = run(f"""const taps = {json.dumps(taps)}, tg = g.CAL_CORNER_TARGETS.concat(g.CAL_KITCHEN_TARGETS);
      const k = 1.5, pairs = taps.map((p, i) => [tg[i], p.map(v => v * k)]), H = g.fitCourt(pairs, 1280 * k, 720 * k);
      return {{bend: H[9], at: tg.map(t => g.courtToImage(H, t[0], t[1]).map(v => v / k)), worst: Math.max(...g.reprojectionErrors(H, pairs)) / k}};""")
    assert cal.bend > 0.05 and abs(got["bend"] - cal.bend) <= 0.01
    assert np.abs(np.array(got["at"]) - cal.to_image(np.vstack([CORNER_TARGETS, KITCHEN_TARGETS]))).max() < 4
    assert got["worst"] < 15


def test_an_ordinary_lens_is_left_straight():
    assert run(pairs_js() + "return g.fitCourt(pairs, 1000, 562)[9];") == 0
