"""Render the iOS launch images from the splash in static/dashboard.html.

Each image is the splash's first animation frame at one iPhone's exact pixel size, so the still
that iOS shows on tap and the page's own animation line up. Needs Google Chrome and Pillow.

    .venv/bin/python scripts/make_startup_images.py
"""

import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

STATIC = Path(__file__).resolve().parent.parent / "static"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
LINK = re.compile(r'device-width: (\d+)px\).*?device-height: (\d+)px\).*?pixel-ratio: (\d)\).*?href="static/splash/([^"]+)"')


def render(job: tuple[str, str, str, str], style: str, splash: str) -> str:
    w, h, d = (int(v) for v in job[:3])
    out = STATIC / "splash" / job[3]
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "splash.html"
        # zoom instead of a device scale factor: Chrome won't open a window as narrow as a phone
        page.write_text(f"<!doctype html><meta charset=utf-8>{style}<style>.splash{{zoom:{d}}}"
                        f"*{{animation-play-state:paused!important}}</style><body>{splash}")
        shot = Path(tmp) / "shot.png"
        subprocess.run([CHROME, "--headless=new", "--hide-scrollbars", "--force-device-scale-factor=1",
                        f"--user-data-dir={tmp}/profile", f"--window-size={w * d},{h * d}",
                        f"--screenshot={shot}", page.as_uri()], check=True, capture_output=True, timeout=60)
        img = Image.open(shot).convert("RGB")
        if img.size != (w * d, h * d):
            raise RuntimeError(f"{job[3]}: Chrome rendered {img.size}")
        if len(img.getcolors(1 << 24) or []) < 10:
            raise RuntimeError(f"{job[3]}: the splash did not render")
        img.quantize(64).save(out, optimize=True)
    return f"{job[3]} {out.stat().st_size // 1024} KB"


def main() -> None:
    html = (STATIC / "dashboard.html").read_text()
    style = re.search(r"<style>.*?</style>", html, re.S).group(0)
    splash = html[html.index('<div class="splash"'):html.index('<link rel="stylesheet"')]
    (STATIC / "splash").mkdir(exist_ok=True)
    with ThreadPoolExecutor(3) as pool:
        for line in pool.map(lambda job: render(job, style, splash), LINK.findall(html)):
            print(line)


if __name__ == "__main__":
    main()
