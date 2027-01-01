"""The confirmed ball path drives hits, rallies and points; user edits to rallies survive re-analysis.

One simulated session goes through the real analyze() with its slow steps (pose, ball scan) already cached."""

import json
import shutil
import subprocess
import wave

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import corrections
import flight
import pipeline
import server
import session_status
import stages
import tracking
from test_flight import ME_X, OPP_X, _rally

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
SECONDS, LATE = 40, 0.19
# a side-on court: its length runs across the picture, x(px) = 24 * ft + 112 at the middle of its width
CORNERS = [[1100, 470], [1230, 530], [50, 530], [180, 470]]


def _wav(path, pops, sr=22050):
    y = np.random.default_rng(0).normal(0, 0.0008, SECONDS * sr)
    for t in pops:
        i, n = int(t * sr), int(0.03 * sr)
        y[i:i + n] += 0.5 * np.exp(-np.arange(n) / (0.004 * sr)) * np.sin(2 * np.pi * 2500 * np.arange(n) / sr)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(sr)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())


@pytest.fixture
def session(tmp_path):
    sdir = pipeline.SESSIONS / "ballsim"
    sdir.mkdir(parents=True)
    a, hits_a, bounce_a = _rally(f0=60, shots=8)
    b, hits_b, bounce_b = _rally(f0=600, shots=5, seed=1)
    cands = pd.concat([a[a.frame < 560], b[(b.frame >= 560) | (b.cb < -40)]]).sort_values("frame")
    cands.to_parquet(sdir / flight.CANDS, index=False)
    hit_frames = [f for f, _ in hits_a + hits_b]
    _wav(sdir / "audio.wav", [f / 30 + LATE for f in sorted(hit_frames + bounce_a + bounce_b)])
    rows = []
    for tid, x, lab in ((1, ME_X, (200.0, 128.0, 100.0)), (2, OPP_X, (60.0, 170.0, 150.0))):
        for f in range(0, SECONDS * 30, 2):
            rows.append((f, tid, x - 25, 360.0, x + 25, 505.0, 0.9, x, 430.0, x, 430.0, *lab))
    pd.DataFrame(rows, columns=tracking.COLUMNS).to_parquet(sdir / "tracks.parquet", index=False)
    pd.DataFrame({"frame": [0], "x": [0.0], "y": [0.0], "seg": [0]}).iloc[:0].to_parquet(sdir / "ball.parquet", index=False)
    (sdir / "cuts.json").write_text('{"cut_frames": []}')
    (sdir / "meta.json").write_text(json.dumps({"filename": "sim.mp4", "match_type": "singles"}))
    (sdir / "calibration.json").write_text(json.dumps({"corners_px": CORNERS, "self_px": [ME_X, 430]}))
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"color=gray:s=1280x720:r=30:d={SECONDS}", "-g", "30",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(sdir / "video.mp4")], check=True)
    stages.analyze(sdir)
    assert session_status.get_status(sdir)["stage"] == "done", session_status.get_status(sdir)
    return sdir, hits_a, hits_b


def _read(sdir, name):
    return json.loads((sdir / name).read_text())


def test_hits_rallies_and_bounces_come_from_the_ball(session):
    sdir, hits_a, hits_b = session
    ev, shots = _read(sdir, "events.json"), _read(sdir, "shots.json")
    assert [r["hits"] for r in ev["rallies"]] == [len(hits_a), len(hits_b)]     # not hits + bounces
    assert abs(ev["rallies"][0]["start"] - hits_a[0][0] / 30) < 0.07            # in the picture's time, not the sound's
    assert shots["available"] and shots["ball"]["confirmed"] and abs(shots["ball"]["sound_offset_s"] - LATE) < 0.03
    hitters = [h["hitter"] for h in _read(sdir, "hits.json")]
    assert hitters[:4] == ["subject", "opponent1", "subject", "opponent1"]


def test_without_proof_the_old_path_is_used(session):
    sdir, hits_a, _ = session
    _wav(sdir / "audio.wav", np.random.default_rng(3).uniform(1, SECONDS - 1, 30))   # sounds unrelated to the ball
    stages.analyze(sdir)
    assert not _read(sdir, "shots.json")["ball"].get("confirmed")


def test_a_failed_ball_scan_does_not_fail_the_analysis(session, monkeypatch):
    sdir, _, _ = session
    (sdir / flight.CANDS).unlink()
    monkeypatch.setattr(flight, "scan", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no")))
    stages.analyze(sdir)
    assert session_status.get_status(sdir)["stage"] == "done"
    assert not (sdir / flight.CANDS).exists()          # nothing half-made is cached


# ---- trim, join, split ----

def _api():
    return TestClient(server.app, base_url="http://127.0.0.1:8100", client=("127.0.0.1", 5000))


def test_join_split_and_undo(session):
    sdir, hits_a, hits_b = session
    api, url = _api(), "/api/session/ballsim/rallies"
    before = _read(sdir, "events.json")["rallies"]
    r = api.post(f"{url}/0/join")
    assert r.status_code == 200, r.text
    assert [x["hits"] for x in r.json()["events"]["rallies"]] == [len(hits_a) + len(hits_b)]
    assert len(r.json()["points"]["outcomes"]) == 1
    at = (before[0]["end"] + before[1]["start"]) / 2
    r = api.post(f"{url}/0/split", json={"at": at})
    assert [x["hits"] for x in r.json()["events"]["rallies"]] == [len(hits_a), len(hits_b)]
    r = api.delete(f"{url}/0/edit")
    after = r.json()["events"]["rallies"]
    assert [(x["start"], x["end"]) for x in after] == [(x["start"], x["end"]) for x in before]
    assert not any("window" in x for x in after)


def test_trim_survives_reanalysis_and_keeps_the_call_and_the_note(session):
    sdir, hits_a, _ = session
    api, url = _api(), "/api/session/ballsim"
    api.patch(f"{url}/points/0", json={"winner": "opp_team", "unforced_error": True, "error_kind": "net"})
    api.patch(f"{url}/clip/1/note", json={"note": "nice"})
    start, end = hits_a[2][0] / 30 - 1, hits_a[5][0] / 30 + 0.5
    r = api.patch(f"{url}/rallies/0", json={"start": start, "end": end})
    assert r.status_code == 200, r.text
    assert r.json()["events"]["rallies"][0]["hits"] == 4        # hits 2 to 5
    for _ in range(2):
        ev, pts = _read(sdir, "events.json"), _read(sdir, "points.json")
        assert pts["outcomes"][0]["corrected"] and pts["outcomes"][0]["error_kind"] == "net"
        assert ev["rallies"][0]["window"] == [pytest.approx(start, abs=0.01), pytest.approx(end, abs=0.01)]
        pipeline.clear_derived(sdir)
        stages.analyze(sdir)
    assert _read(sdir, "meta.json")["clip_notes"] == {"1": "nice"}


def test_split_moves_later_notes_and_the_call_goes_with_the_ending(session):
    sdir, hits_a, _ = session
    api, url = _api(), "/api/session/ballsim"
    api.patch(f"{url}/points/0", json={"winner": "my_team", "unforced_error": False})
    api.patch(f"{url}/clip/1/note", json={"note": "nice"})
    r = api.post(f"{url}/rallies/0/split", json={"at": (hits_a[3][0] + hits_a[4][0]) / 60})
    out = r.json()["points"]["outcomes"]
    assert len(out) == 3 and not out[0].get("corrected") and out[1]["winner"] == "my_team"
    assert _read(sdir, "meta.json")["clip_notes"] == {"2": "nice"}


@pytest.mark.parametrize("method,path,body,code", [
    ("patch", "0", {"start": 5, "end": 5.1}, 400),           # no length
    ("patch", "0", {"start": 2, "end": 500}, 400),           # past the end of the video
    ("patch", "0", {"start": 2, "end": 25}, 409),            # into the next rally
    ("patch", "9", {"start": 2, "end": 5}, 404),
    ("post", "1/join", None, 409),                           # nothing after the last one
    ("post", "0/split", {"at": 39}, 400),
    ("patch", "0", {"start": float("1e999"), "end": 5}, 422),
])
def test_bad_edits_are_refused(session, method, path, body, code):
    sdir, _, _ = session
    before = _read(sdir, "events.json")
    content = json.dumps(body) if body is not None else None
    r = _api().request(method.upper(), f"/api/session/ballsim/rallies/{path}", content=content,
                       headers={"Content-Type": "application/json"})
    assert r.status_code == code, r.text
    assert _read(sdir, "events.json") == before


def test_clips_are_cut_again_for_the_new_rallies(session):
    sdir, hits_a, hits_b = session
    api = _api()
    assert api.get("/api/session/ballsim/clip/1").status_code == 200
    api.post("/api/session/ballsim/rallies/0/join")
    assert api.get("/api/session/ballsim/clip/1").status_code == 404
    import media
    assert api.get("/api/session/ballsim/clip/0").status_code == 200
    assert media.probe_video(sdir / "clips" / "rally_00.mp4")["duration"] > 15


def test_saving_a_call_keeps_the_rally_edits(session):
    sdir, _, _ = session
    _api().post("/api/session/ballsim/rallies/0/join")
    _api().patch("/api/session/ballsim/points/0", json={"winner": "my_team"})
    data = _read(sdir, corrections.FILE)
    assert len(data["points"]) == 1 and len(data["rallies"]) == 1


def test_how_it_ended_is_checked_counted_and_undone(session):
    sdir, _, _ = session
    api, url = _api(), "/api/session/ballsim"
    assert api.patch(f"{url}/points/0", json={"winner": "opp_team", "unforced_error": True, "error_kind": "sideways"}).status_code == 422
    api.patch(f"{url}/points/0", json={"winner": "opp_team", "unforced_error": True, "error_kind": "long"})
    assert api.get(f"{url}/analytics").json()["errors"]["long"] == 1
    # calling it again without saying how must not leave the old answer behind
    api.patch(f"{url}/points/0", json={"winner": "opp_team", "unforced_error": True})
    assert api.get(f"{url}/analytics").json()["errors"]["long"] == 0
    api.delete(f"{url}/points/0")
    assert "error_kind" not in _read(sdir, "points.json")["outcomes"][0] or not _read(sdir, "points.json")["outcomes"][0].get("corrected")


def test_an_undone_edit_leaves_every_number_as_the_analysis_had_it(session):
    """Hits were stored to the millisecond and rally starts weren't, so a rebuild could lose a rally's first hit and
    hand out different winners (seen on a real match: 9 calls became 10, several of them changed)."""
    sdir, _, _ = session
    names = ("events.json", "hits.json", "points.json", "shots.json", "dupr.json")
    before = {n: _read(sdir, n) for n in names}
    stages.rebuild_rallies(sdir, [])
    assert {n: _read(sdir, n) for n in names} == before


def test_every_rally_boundary_is_exactly_a_stored_hit(session):
    sdir, _, _ = session
    times = {h["t"] for h in _read(sdir, "hits.json")}
    assert all(r["start"] in times and r["end"] in times for r in _read(sdir, "events.json")["rallies"])
