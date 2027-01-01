"""Telling four players apart by shirt when they keep leaving the picture.

Doubles only had position stitching, which gives up after 1.5 s: anyone who walked off between points came
back as a stranger, so the user's later shots went to nobody.
"""

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from shirts import opponent_chains, team_chains
from test_shirt_identity import BLACK, BLUE, CAL, ME, THEM, WHITE, _frag
from tracking import TrackIndex

RED = (90, 175, 155)


def _team(me=BLUE, partner=WHITE, a=BLACK, b=RED, switch=False):
    """Ids: me 1, 11, 21; partner 2, 12, 22; opponents 3, 13, 23 and 4, 14, 24. Gaps of 15 s between points."""
    out = []
    for k, (t0, t1) in enumerate([(0, 20), (35, 60), (75, 100)]):
        near, far = (THEM, ME) if switch and k == 2 else (ME, THEM)
        out += [_frag(10 * k + 1, t0, t1, near, me, x=5), _frag(10 * k + 2, t0 + 1, t1 - 1, near, partner, x=15),
                _frag(10 * k + 3, t0, t1 - 2, far, a, x=5), _frag(10 * k + 4, t0 + 2, t1, far, b, x=15)]
    return TrackIndex(pd.concat(out, ignore_index=True))


def test_both_partners_are_followed_through_absences():
    t = team_chains(_team(), CAL, 1, 2)
    assert sorted(t["subject"]) == [1, 11, 21] and sorted(t["partner"]) == [2, 12, 22]


def test_switching_ends_does_not_change_who_is_who():
    t = team_chains(_team(switch=True), CAL, 1, 2)
    assert sorted(t["subject"]) == [1, 11, 21] and sorted(t["partner"]) == [2, 12, 22]


def test_an_opponent_in_the_same_shirt_is_told_apart_by_the_net():
    for switch in (False, True):
        t = team_chains(_team(a=BLUE, switch=switch), CAL, 1, 2)
        assert sorted(t["subject"]) == [1, 11, 21], switch


def test_partners_in_matching_shirts_fall_back_to_position():
    assert team_chains(_team(partner=BLUE), CAL, 1, 2) is None


def test_no_recorded_colours_falls_back_to_position():
    assert team_chains(_team(me=(None, None, None)), CAL, 1, 2) is None


def test_pieces_of_one_opponent_are_not_two_opponents():
    chains = opponent_chains(_team(), [[13], [23], [3], [14], [4], [24]])
    assert [sorted(c) for c in chains] == [[3, 13, 23], [4, 14, 24]]


def test_opponents_in_matching_shirts_keep_the_position_chains():
    assert opponent_chains(_team(a=RED, b=RED), [[13], [14], [3], [4]]) is None
