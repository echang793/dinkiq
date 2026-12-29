"""The highlight is ONE rally: the best one, cut exactly, with its sound.

It used to be the top five stitched together: on a 6-minute video with 8 rallies that was a minute of
footage when the user wanted to share a single point.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import media
import pipeline
from pipeline import SESSIONS


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    d = tmp_path_factory.mktemp("v")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=128x72:r=30:d=30",
                    "-c:v", "libx264", "-preset", "ultrafast", "-g", "90", str(d / "video.mp4")], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=440:r=22050:d=30",
                    str(d / "audio.wav")], check=True)
    return d


def _r(start, end, hits):
    return {"start": start, "end": end, "hits": hits, "duration": end - start}


def _session(video, rallies, audio=True, outcomes=None):
    d = SESSIONS / "hl"
    d.mkdir(parents=True)
    (d / "video.mp4").write_bytes((video / "video.mp4").read_bytes())
    if audio:
        (d / "audio.wav").write_bytes((video / "audio.wav").read_bytes())
    (d / "events.json").write_text(json.dumps({"rallies": rallies}))
    if outcomes:
        (d / "points.json").write_text(json.dumps({"outcomes": outcomes}))
    return d


def _probe(f):
    out = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration",
                                     "-of", "json", str(f)], capture_output=True, text=True).stdout)
    return float(out["format"]["duration"]), {s["codec_type"] for s in out["streams"]}


def test_only_the_best_rally_is_in_the_clip(video):
    d = _session(video, [_r(2, 5, 3), _r(10, 17, 9), _r(20, 26, 7)])
    dur, kinds = _probe(media.build_top_rally(d))
    assert dur == pytest.approx(7 + 2 * media.HIGHLIGHT_PAD_S, abs=0.3)    # one rally and its padding, no more
    assert kinds == {"video", "audio"}


def test_equal_hits_goes_to_the_longer_rally():
    assert media.top_rally_index([_r(0, 3, 5), _r(10, 20, 5), _r(30, 31, 4)], []) == 1


def test_a_rally_the_user_said_was_not_a_point_is_never_the_highlight():
    assert media.top_rally_index([_r(0, 9, 12), _r(10, 14, 4)], [{"not_point": True}, {}]) == 1
    assert media.top_rally_index([_r(0, 9, 12)], [{"not_point": True}]) is None


def test_a_video_without_sound_still_works(video):
    _, kinds = _probe(media.build_top_rally(_session(video, [_r(3, 6, 4)], audio=False)))
    assert kinds == {"video"}


def test_no_rallies_or_no_video_means_no_clip(video):
    d = _session(video, [])
    assert media.build_top_rally(d) is None
    (d / "events.json").write_text(json.dumps({"rallies": [_r(1, 2, 3)]}))
    (d / "video.mp4").unlink()
    assert media.build_top_rally(d) is None


def test_the_old_minute_long_reel_is_not_served_as_the_new_clip_and_reprocess_clears_both(video):
    d = _session(video, [_r(3, 6, 4)])
    (d / "highlights.mp4").write_bytes(b"old five-rally reel")
    assert not (d / media.TOP_RALLY).exists()
    (d / media.TOP_RALLY).write_bytes(b"x")
    pipeline.clear_derived(d)
    assert not (d / media.TOP_RALLY).exists() and not (d / "highlights.mp4").exists()
