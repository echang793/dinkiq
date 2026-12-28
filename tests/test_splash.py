"""Opening the installed app must never show a bare black screen.

The boot screen existed but phones never saw it: it was skipped on touch devices and after the
first visit, it sat at the end of the page behind a render-blocking stylesheet, and iOS had no
launch image to show while the page was still on its way.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fastapi.testclient import TestClient

import server

client = TestClient(server.app)
STATIC = Path(__file__).resolve().parent.parent / "static"
STARTUP = re.compile(r'<link rel="apple-touch-startup-image" media="([^"]+)" href="([^"]+)">')


def _page():
    return client.get("/").text


def _split():
    head, body = _page().split("<body>", 1)
    return head, body


def test_the_splash_is_the_first_thing_in_the_body():
    assert re.match(r'\s*<div class="splash" id="splash"', _split()[1])


def test_nothing_render_blocking_comes_before_the_splash():
    head, body = _split()
    assert 'rel="stylesheet"' not in head and "<script src" not in head
    assert body.index('id="splash"') < body.index('rel="stylesheet"')


def test_the_splash_is_styled_and_animated_inline():
    style = re.search(r"<style>(.*?)</style>", _split()[0], re.S).group(1)
    assert ".splash{" in style and "@keyframes" in style
    assert "prefers-reduced-motion" in style


def test_the_splash_goes_away_even_if_the_scripts_never_run():
    style = re.search(r"<style>(.*?)</style>", _split()[0], re.S).group(1)
    failsafe = re.search(r"@keyframes spfail\{to\{([^}]*)\}\}", style)
    assert failsafe and "visibility:hidden" in failsafe.group(1)
    assert re.search(r"\.splash\{[^}]*animation:spfail", style)


def test_every_launch_image_is_served_at_exactly_its_devices_pixel_size():
    links = STARTUP.findall(_page())
    assert links
    for media, href in links:                       # iOS ignores an image that is off by one pixel
        w, h, d = (int(re.search(p, media).group(1)) for p in
                   (r"device-width: (\d+)px", r"device-height: (\d+)px", r"pixel-ratio: (\d)"))
        r = client.get("/" + href)
        assert r.status_code == 200 and r.headers["content-type"] == "image/png", href
        assert int.from_bytes(r.content[16:20], "big") == w * d, href
        assert int.from_bytes(r.content[20:24], "big") == h * d, href


def test_launch_images_cover_the_iphones_in_use():
    have = {tuple(int(n) for n in re.findall(r"(\d+)(?:px|\))", m)[:3]) for m, _ in STARTUP.findall(_page())}
    assert {(375, 667, 2), (375, 812, 3), (390, 844, 3), (393, 852, 3), (402, 874, 3), (414, 896, 2),
            (414, 896, 3), (420, 912, 3), (428, 926, 3), (430, 932, 3), (440, 956, 3)} <= have


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_the_splash_waits_for_the_first_screen_but_not_forever():
    js = (STATIC / "js" / "boot.js").read_text()
    fn = js[js.index("function splashUntil"):js.index("/* ---------------- boot sequence")]
    script = fn + """
    const log = [], el = {classList: {add: c => log.push(c)}, remove() {}};
    globalThis.$ = () => el;
    globalThis.matchMedia = () => ({matches: false});
    (async () => {
      let done; splashUntil(new Promise(r => { done = r; }), 5000);
      await new Promise(r => setTimeout(r, 30)); console.log(log.length);     // still loading: stays
      done(); await new Promise(r => setTimeout(r, 30)); console.log(log.length);
      log.length = 0; splashUntil(Promise.reject('offline'), 5000);
      await new Promise(r => setTimeout(r, 30)); console.log(log.length);     // a failed load still reveals the page
      log.length = 0; splashUntil(new Promise(() => {}), 40);
      await new Promise(r => setTimeout(r, 90)); console.log(log.length);     // a hung load: the cap
      process.exit(0);
    })();"""
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20)
    assert out.stdout.split() == ["0", "1", "1", "1"], out.stderr
