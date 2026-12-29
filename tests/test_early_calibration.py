"""Marking the court while the video is still on its way.

The taps are made on a frame read on the phone, at the phone's own resolution, before the server has a
usable video. They are kept with the session and applied by the server itself when it is ready, so the
phone can be put away.
"""

import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fastapi.testclient import TestClient

import auth
import calibration
import jobs
import media
import server
from api import uploads
from pipeline import SESSIONS

client = TestClient(server.app)
CORNERS = [[1200.0, 600.0], [2400.0, 600.0], [3600.0, 2000.0], [200.0, 2000.0]]
BODY = {"corners_px": CORNERS, "kitchen_px": CORNERS, "self_px": [1920.0, 1080.0], "self_t": 12.5,
        "frame_size": [3840, 2160]}


@pytest.fixture
def queued(monkeypatch):
    out = []
    monkeypatch.setattr(jobs, "enqueue_analyze", lambda d: out.append(d.name))
    return out


def _session(state="running", sid="early"):
    d = SESSIONS / sid
    d.mkdir(parents=True)
    (d / "status.json").write_text(json.dumps({"stage": "ingest", "state": state}))
    (d / "meta.json").write_text(json.dumps({"match_type": "singles"}))
    return d


def _ingested(d):
    (d / "ingest.json").write_text(json.dumps({"width": 1280, "height": 720}))


def test_taps_sent_while_the_video_is_being_prepared_wait_for_it(queued):
    d = _session()
    r = client.post(f"/api/session/{d.name}/calibrate", json=BODY)
    assert r.status_code == 200 and r.json()["pending"] is True
    assert queued == [] and not (d / "calibration.json").exists()
    assert client.get(f"/api/session/{d.name}").json()["calibration_pending"] is True
    _ingested(d)
    assert calibration.apply_pending(d) is True
    assert queued == [d.name] and not (d / calibration.PENDING).exists()


def test_taps_are_scaled_from_the_phones_frame_to_the_analysed_one(queued):
    d = _session("done")
    _ingested(d)
    client.post(f"/api/session/{d.name}/calibrate", json=BODY)
    c = json.loads((d / "calibration.json").read_text())
    assert c["self_px"] == [640.0, 360.0] and c["corners_px"][0] == [400.0, 200.0] and c["self_t"] == 12.5
    last = client.get("/api/last-calibration").json()
    assert last["frame_size"] == [1280, 720] and last["corners_px"][0] == [400.0, 200.0]


def test_without_a_frame_size_taps_are_used_as_they_are(queued):
    d = _session("done")
    _ingested(d)
    client.post(f"/api/session/{d.name}/calibrate", json={k: v for k, v in BODY.items() if k != "frame_size"})
    assert json.loads((d / "calibration.json").read_text())["self_px"] == [1920.0, 1080.0]


def test_nothing_pending_means_ingest_just_finishes():
    assert calibration.apply_pending(_session()) is False


def test_ingest_starts_the_analysis_itself_when_the_taps_are_already_in(queued, monkeypatch):
    d = _session()
    client.post(f"/api/session/{d.name}/calibrate", json=BODY)
    monkeypatch.setattr(media, "probe_video", lambda p: {"codec": "h264", "width": 1280, "height": 720, "duration": 5.0,
                                                         "fps": 30.0, "frames": 150, "rotation": 0, "vfr": False, "portrait": False})
    monkeypatch.setattr(media, "_run", lambda cmd: None)
    monkeypatch.setattr(media, "_has_audio", lambda p: False)
    media.ingest(d, d / "raw.mov")
    assert queued == [d.name] and (d / "calibration.json").exists()


def test_taps_landing_exactly_as_ingest_finishes_are_never_lost(queued):
    for i in range(25):
        d = _session(sid=f"race{i}")
        _ingested(d)
        t = threading.Thread(target=media.finish_ingest, args=(d,))
        t.start()
        assert client.post(f"/api/session/{d.name}/calibrate", json=BODY).status_code == 200
        t.join()
    assert sorted(queued) == sorted(f"race{i}" for i in range(25))      # each analysed, and only once


def test_doubles_still_needs_a_partner_even_early():
    d = _session()
    (d / "meta.json").write_text(json.dumps({"match_type": "doubles"}))
    assert client.post(f"/api/session/{d.name}/calibrate", json=BODY).status_code == 400


@pytest.mark.parametrize("fs", [[0, 100], [100], [-5, 5], ["a", 1], [1e9, 1]])
def test_a_nonsense_frame_size_is_refused(fs):
    d = _session("done")
    assert client.post(f"/api/session/{d.name}/calibrate", json={**BODY, "frame_size": fs}).status_code == 422


# ── a frame from any moment ─────────────────────────────────────────────

def test_a_frame_can_be_asked_for_at_any_moment():
    d = _session("done")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=128x72:r=30:d=4",
                    str(d / "video.mp4")], check=True)
    a, b = (client.get(f"/api/session/{d.name}/frame?t={t}") for t in (0.5, 3))
    assert a.status_code == b.status_code == 200 and a.headers["content-type"] == "image/jpeg"
    assert a.content[:2] == b"\xff\xd8" and a.content != b.content
    assert client.get(f"/api/session/{d.name}/frame?t=999").status_code == 200      # past the end: the last frame
    for bad in ("-1", "nan", "x"):
        assert client.get(f"/api/session/{d.name}/frame?t={bad}").status_code == 422


# ── straight from the Share menu ────────────────────────────────────────

REMOTE = {"host": "box.ts.net", "x-forwarded-for": "203.0.113.9"}


@pytest.fixture
def gate(monkeypatch):
    monkeypatch.setattr(auth, "PASSWORD", b"pw")
    monkeypatch.setattr(auth, "SESSION_SECRET", b"s" * 32)
    monkeypatch.setattr(uploads, "_start_session", lambda sdir, raw, name, mt: {"session_id": sdir.name, "raw": raw.read_bytes().decode()})
    auth.reset_failures()


def _token():
    return TestClient(server.app, client=("127.0.0.1", 5000)).get("/api/upload-token", headers={"host": "localhost"}).json()["token"]


def _quick(token, path="/api/upload/quick?filename=IMG_1.MOV", method="post", **kw):
    return getattr(client, method)(path, headers={**REMOTE, "authorization": f"Bearer {token}"}, **kw)


def test_the_share_menu_can_send_a_video_in_one_request(gate):
    r = _quick(_token(), content=b"movie")
    assert r.status_code == 200 and r.json()["raw"] == "movie"
    assert "mark the court" in r.json()["message"].lower()


def test_the_upload_token_opens_nothing_else(gate):
    t = _token()
    for method, path in [("get", "/api/sessions"), ("get", "/api/upload-token"), ("post", "/api/sessions/delete"),
                         ("get", "/"), ("get", "/api/upload/quick"), ("delete", "/api/goals/x")]:
        assert _quick(t, path, method).status_code == 401, path
    assert _quick("wrong", content=b"x").status_code == 401
    assert _quick("", content=b"x").status_code == 401


def test_the_token_is_only_shown_to_someone_logged_in(gate):
    assert client.get("/api/upload-token", headers=REMOTE).status_code == 401


def test_changing_the_password_kills_the_token(gate, monkeypatch):
    t = _token()
    monkeypatch.setattr(auth, "PASSWORD", b"new")
    assert _quick(t, content=b"x").status_code == 401


def test_a_shared_file_obeys_the_same_limits(gate, monkeypatch):
    t = _token()
    assert _quick(t, "/api/upload/quick?filename=notes.txt", content=b"x").status_code == 400
    assert _quick(t, content=b"").status_code == 400
    monkeypatch.setattr(uploads, "MAX_UPLOAD_BYTES", 5)
    assert _quick(t, content=b"far too long").status_code == 413
    assert not list(uploads.UPLOADS.glob("*.part"))
