"""Scoring a match by hand: play a rally, say who won it.

Ball tracking could not call a single point on either real recording, so win rate, errors and every
stat built on them stayed blank. A person can call a rally in a second.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fastapi.testclient import TestClient

import server
from pipeline import SESSIONS
from points import point_summary

client = TestClient(server.app)
N = 5


def _unknown(server_="subject", last="subject"):
    return {"server": server_, "last_hitter": last, "winner": "unknown", "unforced_error": None}


def _session(sid="rev", n=N, ball=False):
    d = SESSIONS / sid
    d.mkdir(parents=True)
    (d / "status.json").write_text(json.dumps({"stage": "done", "state": "done"}))
    (d / "meta.json").write_text("{}")
    rallies = [{"start": 10.0 * i, "end": 10.0 * i + 4 + i, "hits": 3 + 2 * i, "duration": 4.0 + i} for i in range(n)]
    (d / "events.json").write_text(json.dumps({"rallies": rallies, "rally_count": n, "avg_rally_hits": 7.0}))
    (d / "shots.json").write_text(json.dumps({"available": ball}))
    outs = [_unknown() for _ in range(n)]
    (d / "points.json").write_text(json.dumps({"outcomes": outs, **point_summary(outs, ball)}))
    (d / "metrics.json").write_text(json.dumps({"zone_pct": {"kitchen": 8.0}, "zone_scope": "all"}))
    (d / "dupr.json").write_text(json.dumps({"available": False}))
    return d


def _say(sid, i, winner, ue=False):
    r = client.patch(f"/api/session/{sid}/points/{i}", json={"winner": winner, "unforced_error": ue})
    assert r.status_code == 200, r.text
    return r.json()


def _row(sid):
    return next(s for s in client.get("/api/sessions").json() if s["session_id"] == sid)


def test_reviewing_every_rally_gives_a_real_score_and_drops_the_caveat():
    d = _session()
    for i, w in enumerate(["my_team", "opp_team", "my_team", "my_team"]):
        body = _say(d.name, i, w, ue=w == "opp_team")
    assert body["points_won"] == 3 and body["unforced_errors"] == 1
    assert "1 of 5" in body["caveat"]                       # one still to go, and it says which kind of gap
    body = _say(d.name, 4, "opp_team")
    assert body["win_pct"] == 60.0 and "caveat" not in body


def test_nothing_reviewed_still_explains_why_there_is_no_score():
    s = point_summary([_unknown()] * 3, False)
    assert "can't be determined" in s["caveat"] and s["ball_available"] is False


def test_a_reviewed_session_without_a_ball_is_not_later_mistaken_for_one_with_a_ball():
    """The missing caveat used to be read back as 'the ball was tracked'."""
    d = _session(n=2)
    _say(d.name, 0, "my_team")
    assert _say(d.name, 1, "my_team")["ball_available"] is False


def test_not_a_point_is_left_out_of_everything_and_can_be_undone():
    d = _session(n=3)
    _say(d.name, 0, "my_team")
    body = _say(d.name, 1, "not_point")
    o = body["outcomes"][1]
    assert o["not_point"] is True and o["winner"] == "unknown" and body["points_scored"] == 1
    body = client.delete(f"/api/session/{d.name}/points/1").json()
    assert "not_point" not in body["outcomes"][1] and "corrected" not in body["outcomes"][1]


def test_changing_your_mind_from_not_a_point_to_won():
    d = _session(n=2)
    _say(d.name, 0, "not_point")
    o = _say(d.name, 0, "my_team")["outcomes"][0]
    assert o["winner"] == "my_team" and "not_point" not in o


def test_the_session_list_says_what_needs_you():
    d = _session(n=2)
    assert _row(d.name)["needs"] == "review" and _row(d.name)["unreviewed"] == 2
    _say(d.name, 0, "my_team")
    _say(d.name, 1, "not_point")
    assert _row(d.name)["needs"] is None
    (d / "status.json").write_text(json.dumps({"stage": "ingest", "state": "done"}))
    assert _row(d.name)["needs"] == "calibrate"
    (d / "status.json").write_text(json.dumps({"stage": "tracking", "state": "running"}))
    assert _row(d.name)["needs"] is None


# ── the one-screen summary ──────────────────────────────────────────────

def _gist(sid):
    r = client.get(f"/api/session/{sid}/gist")
    assert r.status_code == 200, r.text
    return r.json()


def test_before_review_the_takeaway_uses_only_what_is_known():
    d = _session()
    g = _gist(d.name)
    assert "11 shots" in g["takeaway"] and "%" not in g["takeaway"]         # best rally; no invented win rate
    assert g["unreviewed"] == 5
    assert g["clips"][0]["rally"] == 4 and 1 <= len(g["clips"]) <= 3


def test_after_review_the_takeaway_is_the_score_and_what_cost_the_points():
    d = _session()
    for i, (w, ue) in enumerate([("my_team", False), ("opp_team", True), ("opp_team", True), ("my_team", False), ("opp_team", False)]):
        _say(d.name, i, w, ue)
    g = _gist(d.name)
    assert "2 of 5" in g["takeaway"] and "2 of the 3" in g["detail"]
    kinds = [c["why"] for c in g["clips"]]
    assert kinds[0] == "Your best rally" and any("error" in k.lower() for k in kinds)
    assert len({c["rally"] for c in g["clips"]}) == len(g["clips"])          # never the same clip twice


def test_position_claims_need_live_play_behind_them():
    """8% at the kitchen, measured over standing around between points, says nothing about play."""
    d = _session()
    assert "kitchen" not in json.dumps(_gist(d.name)).lower()


def test_a_session_with_no_rallies_says_so():
    d = _session(n=0)
    g = _gist(d.name)
    assert "no rallies" in g["takeaway"].lower() and g["clips"] == []


@pytest.mark.parametrize("bad", ["nobody", "", None])
def test_bad_winners_are_still_refused(bad):
    d = _session()
    assert client.patch(f"/api/session/{d.name}/points/0", json={"winner": bad}).status_code == 422


# ── the review screen's bookkeeping ─────────────────────────────────────

REVIEW_JS = (Path(__file__).resolve().parent.parent / "static" / "js" / "review.js").read_text()


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_calls_are_saved_in_order_one_at_a_time_and_only_open_rallies_are_asked():
    script = """
    const el = {}; const mk = id => el[id] = el[id] || {style: {}, hidden: true, currentTime: 0, readyState: 4, dataset: {}, addEventListener() {},
      play: async () => {}, pause() {}, removeAttribute() {}, load() {}, setAttribute() {}};
    globalThis.$ = mk; globalThis.document = {body: {style: {}}, querySelectorAll: () => [], addEventListener() {}};
    globalThis.history = {replaceState: (a, b, h) => log.push('hash ' + h)};
    const log = []; globalThis.DEMO = false; globalThis.BASE = ''; globalThis.sid = 's1'; globalThis.toast = () => {}; globalThis.fmtClock = String;
    globalThis.isMyTeam = w => w === 'my_team'; globalThis.isOppTeam = w => w === 'opp_team'; globalThis.nav = () => {};
    globalThis.showResults = () => log.push('results');
    let inflight = 0;
    globalThis.api = async (p, o) => { if (!o) return {}; if (++inflight > 1) log.push('OVERLAP');
      await new Promise(r => setTimeout(r, 5)); inflight--; log.push(p.split('/').pop() + ':' + JSON.parse(o.body).winner); return {}; };
    const u = {winner: 'unknown'}, R = i => ({start: i * 10, end: i * 10 + 3, hits: 3});
    globalThis.lastSession = {events: {rallies: [0, 1, 2, 3].map(R)}, points: {outcomes: [{...u}, {winner: 'my_team'}, {...u}, {...u, corrected: true}]}};
    """ + REVIEW_JS.replace("'use strict';", "") + """
    (async () => {
      openReview(); console.log(JSON.stringify(rv.list));
      rvCall('lost_ue'); rvPrev(); rvCall('won'); rvCall('not_point');      // changed my mind about the first
      await new Promise(r => setTimeout(r, 60));
      console.log(JSON.stringify(log)); console.log(rv);
    })();"""
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20)
    lines = out.stdout.split("\n")
    assert lines[0] == "[0,2]", out.stderr                  # 1 was called by the ball, 3 by the user already
    assert json.loads(lines[1]) == ["hash #/s/s1", "0:opp_team", "0:my_team", "2:not_point", "results"]
    assert lines[2] == "null"


def test_an_error_you_called_is_yours_whoever_the_app_thought_hit_last():
    """Who hit last is a guess from arm swings; the person watching knows."""
    import analytics
    outs = [{**_unknown("subject", "opponent1"), "winner": "opp_team", "unforced_error": True, "corrected": True},
            {**_unknown("subject", "subject"), "winner": "my_team", "unforced_error": True, "corrected": True}]
    ev = {"rallies": [{"start": 0, "end": 3, "hits": 3}, {"start": 9, "end": 12, "hits": 3}]}
    assert analytics.extras(ev, [], {"outcomes": outs}, {}, None)["errors"]["total"] == 1
    labels = [m["label"] for m in analytics.moments(ev, {"outcomes": outs}, {})["unforced_errors"]]
    assert "your error" in labels[0] and "opponent's error" in labels[1]
