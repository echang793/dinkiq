"""Storing the court taps, including taps that arrive before the video does.

The phone can show a frame of the video it is still uploading, so the taps may land while the server is
receiving or preparing it. Those wait in PENDING and ingest applies them the moment the video is ready:
the phone doesn't have to be there. LOCK makes "is ingest still running? then wait" and "ingest is done;
anything waiting?" one step each, so taps landing right at the end are neither lost nor run twice.
"""

import threading
from pathlib import Path

import jobs
import pipeline
from jsonio import atomic_write_json, load_json
from pipeline import SESSIONS

PENDING = "pending_calibration.json"
LAST_CALIBRATION_PATH = SESSIONS.parent / "last_calibration.json"
LOCK = threading.Lock()


def _fit(cal: dict, size: tuple[int, int] | None) -> dict:
    """Taps moved from the frame they were made on to the analysed video's pixels."""
    made_on = cal.get("frame_size")
    out = {k: v for k, v in cal.items() if k != "frame_size"}
    if not made_on or not size or list(made_on) == list(size):
        return out
    sx, sy = size[0] / made_on[0], size[1] / made_on[1]
    for key in ("corners_px", "kitchen_px"):
        if out.get(key):
            out[key] = [[x * sx, y * sy] for x, y in out[key]]
    for key in ("self_px", "partner_px"):
        if out.get(key):
            out[key] = [out[key][0] * sx, out[key][1] * sy]
    return out


def video_size(sdir: Path) -> tuple[int, int] | None:
    info = load_json(sdir / "ingest.json")
    if not (info.get("width") and info.get("height")) and (sdir / "frame0.jpg").exists():
        import media
        info = media.probe_video(sdir / "frame0.jpg")   # sessions from before ingest.json; ffprobe reads stills too
    return (info["width"], info["height"]) if info.get("width") and info.get("height") else None


def store(sdir: Path, cal: dict) -> None:
    """Make `cal` this session's calibration and start the analysis."""
    size = video_size(sdir)
    cal = _fit(cal, size)
    pipeline.clear_derived(sdir)  # keep tracks/ball parquets: pixel-space, reusable
    atomic_write_json(sdir / "calibration.json", cal)
    # the court is worth reusing for a fixed camera; who you are needs a fresh tap every session
    atomic_write_json(LAST_CALIBRATION_PATH, {"corners_px": cal["corners_px"], "kitchen_px": cal.get("kitchen_px"),
                                              "frame_size": list(size) if size else None})
    jobs.enqueue_analyze(sdir)


def hold(sdir: Path, cal: dict) -> None:
    atomic_write_json(sdir / PENDING, cal)


def apply_pending(sdir: Path) -> bool:
    """Start the analysis with taps that were waiting. False when there were none."""
    f = sdir / PENDING
    if not f.exists():
        return False
    cal = load_json(f)
    f.unlink()
    if not cal.get("corners_px") or not cal.get("self_px"):
        return False
    store(sdir, cal)
    return True
