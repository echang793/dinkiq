"""Choosing a video on an iPhone, from Photos.

iOS keeps the Photos sheet open while it converts the WHOLE clip (and fetches it from iCloud), with no
progress shown, and tells the page nothing until that is done. For a full game that is minutes of
looking stuck. The page can't shorten it, so it says so where the user taps, keeps the phone awake
meanwhile, and doesn't refuse the result for being bigger than the original.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from api import uploads

STATIC = Path(__file__).resolve().parent.parent / "static"
HTML = (STATIC / "dashboard.html").read_text()
UPLOAD = (STATIC / "js" / "upload.js").read_text()
JS = (STATIC / "js" / "picker.js").read_text()
GB = 1 << 30
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node not installed")


def test_one_tap_opens_the_picker_with_nothing_in_between():
    assert "pickHelp" not in HTML + JS and "fileFiles" not in HTML + JS


def test_every_way_to_choose_a_video_goes_through_the_picker():
    everything = HTML + "".join(p.read_text() for p in (STATIC / "js").glob("*.js") if p.name != "picker.js")
    assert "fileIn.click()" not in everything
    assert not re.search(r"mReuploadFile\W+\)\.click\(\)", everything)
    assert "pickVideo(" in everything and everything.count("replaceVideo()") >= 3


def test_the_picker_loads_before_the_code_that_uses_it():
    assert HTML.index("js/core.js") < HTML.index("js/picker.js") < HTML.index("js/upload.js")


def test_an_iphone_is_told_to_leave_photos_open_and_how_to_skip_the_wait():
    note = re.search(r'<[^>]*id="iosNote"[^>]*>(.*?)</div>', HTML, re.S)
    assert note and "hidden" in note.group(0).split(">")[0]           # only shown on iOS
    assert "stay open" in note.group(1) and "Most Compatible" in note.group(1)


def test_a_full_game_converted_by_the_iphone_fits():
    """1080p30 H.264 from an iPhone is about 130 MB a minute."""
    assert uploads.MAX_UPLOAD_BYTES >= 40 * 130 * 1_000_000


def test_the_page_and_the_server_agree_on_the_limit_everywhere_it_is_stated():
    limit = uploads.MAX_UPLOAD_BYTES // GB
    assert int(re.search(r"const UPLOAD_MAX_GB = (\d+);", UPLOAD).group(1)) == limit
    stated = re.findall(r"up to (\d+) GB", HTML)
    assert stated and all(int(n) == limit for n in stated)
    assert not re.search(r"limit is \d", UPLOAD)                       # built from the constant, never typed in


STUB = """
const el = {}, calls = [], lock = [];
const mk = id => el[id] = el[id] || {id, files: [], value: '', L: {}, hidden: true,
  addEventListener(k, f) { this.L[k] = f; }, click() { calls.push(id); }};
globalThis.$ = mk;
globalThis.holdScreen = () => lock.push('hold'); globalThis.releaseScreen = () => lock.push('release');
const setUA = (ua, platform, touch) => Object.defineProperty(globalThis, 'navigator',
  {value: {userAgent: ua, platform, maxTouchPoints: touch}, configurable: true});
const IPHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15';
const say = x => console.log(JSON.stringify(x));
setUA(IPHONE, 'iPhone', 5);
"""


def _node(body):
    out = subprocess.run(["node", "-e", STUB + JS.replace("'use strict';", "") + body],
                         capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return out.stdout.split("\n")[:-1]


@needs_node
def test_iphones_and_ipads_are_recognised_and_macs_are_not():
    assert _node("""
    say(isIOS()); setUA('Macintosh', 'MacIntel', 5); say(isIOS()); setUA('Macintosh', 'MacIntel', 0); say(isIOS());
    """) == ["true", "true", "false"]


@needs_node
def test_the_file_goes_to_whoever_asked_and_the_same_file_can_be_picked_twice():
    assert _node("""
    const got = [];
    pickVideo($('file'), f => got.push(f.name)); say(calls);
    $('file').files = [{name: 'game.MOV'}]; $('file').value = 'x'; $('file').L.change(); say(got);
    pickVideo($('mReuploadFile'), f => got.push('new ' + f.name)); $('mReuploadFile').files = [{name: 'b.mov'}];
    $('mReuploadFile').L.change(); say(got);
    pickVideo($('file'), () => {}); say($('file').value);        // cleared before opening, or a repeat pick is silent
    """) == ['["file"]', '["game.MOV"]', '["game.MOV","new b.mov"]', '""']


@needs_node
def test_the_screen_stays_on_while_ios_converts_and_lets_go_when_cancelled():
    """A phone that locks mid-conversion starts it all over."""
    assert _node("""
    let dropped = 0;
    pickVideo($('file'), () => {}, () => dropped++); say(lock); $('file').L.cancel(); say([lock, dropped]);
    setUA('Macintosh', 'MacIntel', 0); lock.length = 0; pickVideo($('file'), () => {}); say(lock);
    """) == ['["hold"]', '[["hold","release"],1]', '[]']


def test_the_page_says_something_the_moment_a_file_arrives():
    body = UPLOAD[UPLOAD.index("async function doUpload"):]
    assert body.index("Checking your video") < body.index("await openLocalVideo")
