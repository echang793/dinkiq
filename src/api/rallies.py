"""Fixing where rallies start and end: trim, join, split, undo."""

import threading

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import media
import rally_edits
import stages
from api.common import get_session_dir, read_artifact
from session_status import get_status

router = APIRouter()


class RallyTrim(BaseModel):
    start: float = Field(ge=0, le=86_400, allow_inf_nan=False)
    end: float = Field(ge=0, le=86_400, allow_inf_nan=False)


class RallySplit(BaseModel):
    at: float = Field(ge=0, le=86_400, allow_inf_nan=False)


_EDITING = threading.Lock()     # each edit rewrites several files that have to agree


def _edit_rally(sid: str, idx: int, change) -> dict:
    sdir = get_session_dir(sid)
    with _EDITING:
        if get_status(sdir).get("stage") != "done":
            raise HTTPException(409, "session not ready")
        rallies = read_artifact(sdir, "events.json").get("rallies") or []
        if not 0 <= idx < len(rallies):
            raise HTTPException(404, "rally index out of range")
        try:
            edits = change(sdir, rallies)
        except rally_edits.Overlap as e:
            raise HTTPException(409, str(e))
        except rally_edits.BadEdit as e:
            raise HTTPException(400, str(e))
        stages.rebuild_rallies(sdir, edits)
        return {k: read_artifact(sdir, f"{k}.json") for k in ("events", "points", "hits", "shots", "dupr")}


@router.patch("/api/session/{sid}/rallies/{idx}")
def trim_rally(sid: str, idx: int, body: RallyTrim):
    """Set where a rally starts and ends (seconds into the video). Hits, points and the rating follow."""
    end_of_video = read_artifact(get_session_dir(sid), "ingest.json").get("duration") or media.probe_video(
        get_session_dir(sid) / "video.mp4")["duration"]
    return _edit_rally(sid, idx, lambda d, r: rally_edits.trim(d, r, idx, body.start, body.end, end_of_video))


@router.post("/api/session/{sid}/rallies/{idx}/join")
def join_rally(sid: str, idx: int):
    """This rally and the next one were a single point."""
    return _edit_rally(sid, idx, lambda d, r: rally_edits.join(d, r, idx))


@router.post("/api/session/{sid}/rallies/{idx}/split")
def split_rally(sid: str, idx: int, body: RallySplit):
    """This rally was really two points, divided at `at` seconds."""
    return _edit_rally(sid, idx, lambda d, r: rally_edits.split(d, r, idx, body.at))


@router.delete("/api/session/{sid}/rallies/{idx}/edit")
def undo_rally_edit(sid: str, idx: int):
    """Go back to what the analysis found for the stretch this rally's edit covers."""
    return _edit_rally(sid, idx, lambda d, r: rally_edits.undo(d, r, idx))
