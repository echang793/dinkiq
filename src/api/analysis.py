"""Deeper looks at one finished session: extra analytics, clip windows, the full video."""

import io
import threading

import cv2
import numpy as np
import pandas as pd
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from PIL import Image

import analytics
import court_finder
from api.common import get_session_dir, read_artifact
from gist import gist
from jsonio import load_json
from session_status import get_status

router = APIRouter()


def _done_dir(sid: str):
    sdir = get_session_dir(sid)
    if get_status(sdir).get("stage") != "done":
        raise HTTPException(409, "session not ready")
    return sdir


@router.get("/api/session/{sid}/analytics")
def session_analytics(sid: str):
    """Win rate by rally length, pace, return-and-run, third-shot profile, error direction and
    where points end -- computed on demand from the stored artifacts, so older sessions get it
    without a reprocess. Each block carries its sample size and `available`."""
    sdir = _done_dir(sid)
    pos_f = sdir / "positions.parquet"
    try:
        positions = pd.read_parquet(pos_f) if pos_f.exists() else None
    except (OSError, ValueError):
        positions = None
    hits = load_json(sdir / "hits.json", default=[])
    return analytics.extras(read_artifact(sdir, "events.json"), hits if isinstance(hits, list) else [],
                            read_artifact(sdir, "points.json"), read_artifact(sdir, "shots.json"),
                            positions)


@router.get("/api/session/{sid}/gist")
def session_gist(sid: str):
    """The short version: one takeaway, up to three clips with why each is worth watching, one drill,
    and how many rallies still need the user's call."""
    sdir = _done_dir(sid)
    return gist(*(read_artifact(sdir, f) for f in ("metrics.json", "events.json", "points.json", "dupr.json")))


@router.get("/api/session/{sid}/moments")
def session_moments(sid: str):
    """Seekable windows into the full video behind each headline number (won/lost rallies,
    unforced errors, serves, each shot type, the longest rally)."""
    sdir = _done_dir(sid)
    return analytics.moments(read_artifact(sdir, "events.json"), read_artifact(sdir, "points.json"),
                             read_artifact(sdir, "shots.json"))


@router.get("/api/session/{sid}/video")
def session_video(sid: str):
    """The whole normalized match video. Served with Range support so a player can seek straight
    to a rally instead of downloading the file first."""
    f = get_session_dir(sid) / "video.mp4"
    if not f.exists():
        raise HTTPException(404, "video not found")
    return FileResponse(f, media_type="video/mp4")


_LOOKING = threading.Lock()         # a couple of seconds of CPU each: one at a time
MAX_PIXELS = 40_000_000


def _find_court(body: bytes) -> dict:
    try:
        with Image.open(io.BytesIO(body)) as im:        # reads the header only
            if im.width * im.height > MAX_PIXELS:
                raise HTTPException(413, "picture too large")
    except (OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(400, "not a picture")
    img = cv2.imdecode(np.frombuffer(body, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(400, "not a picture")
    with _LOOKING:
        got = court_finder.find(img)
    return {"found": True, **got, "frame_size": [img.shape[1], img.shape[0]]} if got else {"found": False}


@router.post("/api/court-guess")
async def court_guess(request: Request):
    """Where the court is in one frame (the body: a JPEG or PNG), for the user to check. Nothing is stored."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > court_finder.MAX_BYTES:
            raise HTTPException(413, "picture too large")
    return await run_in_threadpool(_find_court, bytes(body))
