# dinkiq

## Purpose

DUPR skill estimation and analysis system: video analysis pipeline, rubric calibration, shot classification, and confidence scoring.

## Stack

Python 3.13, FastAPI, Pydantic v2, PyTorch (ultralytics YOLOv8-pose), ffmpeg, Parquet. State is plain files
under `data/` (JSON + parquet) — there is no database.

## Deployment (remote / phone access)

Runs under launchd and is reached through the shared "vantage hub", not
directly. Config lives outside this repo (same convention as the sibling
vantage projects — nothing here is checked in), so it is listed here
because its absence once made a total remote-access outage invisible:

- `~/Library/LaunchAgents/com.vantage.dinkiq.plist` — RunAtLoad + KeepAlive
- `~/.vantage/scripts/dinkiq-start.sh` — launcher (uses this repo's `.venv`)
- `~/.vantage/Caddyfile` — reverse-proxies :8100 at the funnel **root**
  (generated from `~/.vantage/projects.json`; do not hand-edit)
- Public URL: `https://<tailnet-host>/`, behind the app's login page (`DINKIQ_PASSWORD`)

**Auth model** (`src/auth.py`): the app does its own login; Caddy only forwards (`"auth": "self"` in `projects.json`, so
**`auth.py` is the only thing between the internet and the data**). The app listens on `127.0.0.1` only. Allowed: a genuinely
local request (loopback peer, loopback Host, no `X-Forwarded-*`/`Forwarded`; **never trust the Host header alone**), a valid
90-day session cookie (HMAC keyed by `DINKIQ_SESSION_SECRET` + the password, so changing `DINKIQ_PASSWORD` logs every device
out), or the password as Basic credentials (curl). Ten wrong passwords in 5 minutes shut off new logins until they age out.
Logged out, a page load gets `static/login.html` with a 401 (the watchdog expects that 401) and everything else a JSON 401.
Never send `WWW-Authenticate`: iOS answers it with a popup over a black screen on every launch. Public without login: only
`POST /login`, the manifest, PNGs in `static/icons/` and `static/splash/`, and the empty Share-menu shortcut (iOS fetches those with no credentials).
`GET /api/upload-token` gives a key that can only `POST /api/upload/quick`.
`http://<lan-ip>:8100` does not work; use the funnel URL, or localhost.

The funnel is dedicated to this project: `projects.json` sets
`"root_project": "dinkiq"`, which makes the `:8081` catch-all proxy here
instead of the hub, and every sibling project is `enabled=false`. To
un-dedicate it, drop `root_project`, re-enable the others, regenerate,
`launchctl kickstart -k gui/501/com.vantage.caddy`, and re-add the funnel
ports the root-mounted projects need (`tailscale funnel --https=<p> <p>`).

At the root there is no prefix to strip, so Caddy sends no
`X-Forwarded-Prefix` and `window.__BASE__` is unset — the frontend's
`BASE` falls back to `""`, same as localhost. **The prefix machinery is
still live and still required**: `server._spa()` injects `__BASE__` from
the header whenever one arrives, so if this app is ever moved back under
`/app/dinkiq/` it keeps working. Keep new frontend URLs `BASE`-prefixed;
without that a subpath mount loads the page but every `/api/...` call
404s against the hub origin and the app falls silently into demo mode.

Logs: the app writes `~/.vantage/logs/dinkiq-app.log` (rotating, 5 MB × 5, timestamped; uvicorn
access + errors too). `dinkiq.log` is launchd's stdout/stderr — startup and crash output only,
capped by the launcher.

**Ops (all outside the repo, in `~/.vantage/scripts/` + `~/Library/LaunchAgents/`):**
- `GET /api/health` — 200 only if ffmpeg/ffprobe are on PATH, disk > 2 GB, data dir writable,
  pose weights present, analysis worker alive. Else 503 with per-check detail.
- `com.vantage.dinkiq.watchdog` (every 5 min) checks app health, the Caddy gate **and the public
  URL**, and pushes to `DINKIQ_WEBHOOK_URL` (ntfy) after 2 failing runs, then again on recovery.
  The public-URL check is what catches a Funnel/hostname problem (the machine was renamed once
  and the Funnel silently kept the old name).
- `com.vantage.dinkiq.backup` (03:15 daily) hard-linked snapshots of `data/` + `.env` into
  `~/Backups/dinkiq/`, 14 days. Same disk — also use Time Machine or an offsite copy.
- The launcher backs off 300 s (instead of spinning) if the repo/venv is missing.
- On startup `jobs.recover_interrupted()` re-queues analyses a restart interrupted and restarts
  interrupted ingests (the queue is in memory only).

**launchd gives a minimal PATH without Homebrew.** The wrapper re-exports
`/opt/homebrew/bin` because the pipeline shells out to ffmpeg/ffprobe —
without it the server serves fine but every analysis dies with
`[Errno 2] ... 'ffprobe'`, i.e. silently broken.

Config lives in the repo's gitignored `.env`, loaded process-wide by
`server._load_dotenv()` (so `pipeline` sees it too):
`DINKIQ_PASSWORD`, `DINKIQ_SESSION_SECRET` (signs login cookies), `DINKIQ_PUBLIC_URL` (deep link in notifications; its host
also marks the login cookie Secure),
`DINKIQ_WEBHOOK_URL` (analysis finished/failed + ingest failed push; URLs containing `ntfy`
get a plain-text body, anything else Discord/Slack JSON).
Optional: `DINKIQ_KEEP_RAW_DAYS` (original uploads are swept N days after ingest; default 14,
`0` = right away, negative = keep), `DINKIQ_DATA_DIR` (relocate all mutable state; tests set
it to a temp dir), `DINKIQ_HOST` (bind address, default `127.0.0.1`), `DINKIQ_LOG_DIR`.

## Layout

- `src/auth.py` — login rules, session cookie, guess limit
- `src/server.py` — app wiring: login page + middleware, startup recovery, SPA pages, `/api/health`
- `src/api/` — routes by area: `uploads`, `sessions`, `rallies` (trim/join/split/undo), `trash`, `insights`, `exports`, `analysis`, `practice`; `maintenance`
  (hourly sweeps); `common` (paths, `iter_sessions`, shared helpers)
- `src/pipeline.py` — storage layout only (paths, session ids, derived artifacts)
- `src/session_status.py` · `src/media.py` (ffmpeg, ingest, highlights, cached ball scan) · `src/jobs.py` (worker,
  queue, recovery) · `src/stages.py` (events → shots → points → rating, `analyze()`) · `src/notify.py`
- `src/analytics.py` (stats and clip windows computed from stored artifacts on request) ·
  `src/practice.py` (changes since last session, goals, plan; store `data/goals.json`) ·
  `src/corrections.py` (manual point fixes, `corrections.json`, re-applied by the points stage) · `src/rally_edits.py` (the user's
  rally boundaries, kept in `corrections.json["rallies"]`; `stages.rebuild_rallies` redoes everything that depends on them without reading video) · `src/reel.py`
  (background clip of the ONE best rally) · `src/calibration.py` (court taps, including ones made while the video is still
  uploading: `pending_calibration.json`, applied by `media.finish_ingest`) · `src/gist.py` (the short results: takeaway, ≤3 clips, a drill)
- `src/flight.py` — the ball from its motion: candidates from the original upload (`ball_cands.parquet`), flights, hits, bounces
  (`bounces.parquet`) and rallies. Used only when its turns line up with the sound; otherwise `ball.py` + audio, as before.
- `src/shirts.py` — who is who by shirt colour, singles and doubles · `src/court_finder.py` — proposes the eight court points from one frame
  (`POST /api/court-guess`); the user always confirms, and it returns nothing when unsure
- CV/analysis: `tracking`, `ball`, `events`, `shots`, `points`, `court`, `metrics`, `dupr`, `feedback`
- `src/jsonio.py` — **all** JSON persistence goes through this (atomic writes, tolerant reads, NaN→null)
- `static/dashboard.html` (markup only) + `static/css/app.css` + `static/js/*.js` — **no build step**. The scripts are
  classic (non-module) and share one global scope, load order is the `<script>` order in the HTML (`core` first, `boot` last).
  `{{V}}` in the HTML is replaced per request by `webutil.asset_version()` (hash of css/js mtimes); `?v=` URLs are immutable-cached,
  everything else `no-cache`. Keep every URL relative / `BASE`-prefixed. `calgeom.js` is pure geometry, unit-tested under node
  (`tests/test_calgeom.py`). `sw.js` is the app-shell service worker: it must never cache `/api/`.
- Launch splash: `#splash` is the first element in `<body>`, styled inline in `<head>`, and `app.css` is linked **after** it. Never put a
  stylesheet or script `src` back in `<head>`: it blocks first paint and phones open to a black screen. `boot.js` `splashUntil()` hides it
  once the first view's loader resolves. `static/splash/*.png` (iOS launch images) come from `scripts/make_startup_images.py`; rerun it
  after changing the splash.
- Choosing a video goes through `picker.js` `pickVideo()`. From Photos (the way it is mainly used), iOS converts the whole clip with the sheet
  open and no progress before the page gets a `change` event; the page can only warn (`#iosNote`) and keep the screen on.
- Frontend flow: `localvideo.js` reads frames from the file on the phone so the court is marked while it uploads (`upJob`/`#upStrip` in
  `upload.js`); `review.js` is the who-won-it screen; results open on `#gistCard` with everything else in `#allStats`.
- Routes live in the URL hash (`#/`, `#/s/<id>`, `#/s/<id>/review`, `#/sessions`, `#/trends`, `#/practice`, `#/compare?ids=`); `routeSession()` picks the screen a
  session's state calls for. Sample data exists only behind `?demo=1` (banner); a failed fetch shows the offline banner, never fake data.
- `src/webutil.py` — versioned static serving + gzip that skips media (gzip breaks Range seeking on clips)
- `src/calibrate_rubric.py` — fit rubric vs known-DUPR sessions
- `docs/API.md` — the API contract; `tests/test_api_docs.py` fails if it drifts from the app

## Commands

```bash
.venv/bin/python src/server.py          # Serve at http://127.0.0.1:8100
.venv/bin/python -m pytest tests/       # Run all test suites
.venv/bin/python src/calibrate_rubric.py # Fit rubric vs known DUPR sessions
```

Venv is Python 3.13 (torch incompatible with system 3.14); ffmpeg via brew.
The live service does not hot-reload Python: after changing `src/`, `launchctl kickstart -k gui/501/com.vantage.dinkiq`
(static files are read per request and need no restart).

## Invariants

- **`dupr.RUBRIC`** is the single tuning point; `models/rubric_calibrated.json` overrides anchors only
- **One decode pass of `video.mp4`**: old ball detection and camera cuts are fed from the tracking loop; don't add another. The one exception is
  `media.scan_ball`, which reads the ORIGINAL upload (full colour, needed to see the ball) at the same time as tracking and caches the result
- **`tracks.parquet` / `ball.parquet` / `ball_cands.parquet` are pixel-space** and survive recalibration; court-derived data is disposable
- **Frame numbers in parquets are REAL video frames** (tracking stride=2); time = frame / FPS
- **Homography**: outer corners user-estimated; kitchen corners add four correspondences to an UNWEIGHTED least-squares fit (they do not "anchor" it), fitted in PIXELS together with one lens-bend number; `calgeom.fitCourt` mirrors it (parity-tested). Ball valid only at bounces
- **Calls stay blank when unsure**: each bounce carries `ex/ey` (feet of doubt at that spot) and nothing is called within it; hits that were only
  heard never decide a rally; `into_net` is judged only from a side-on camera
- **A rally starts with a serve** (`flight.points_only`, side-on camera only): one that starts well inside the court with no ball coming over the
  net is a ball being sent back between points, and is dropped
- **Hit times and rally boundaries are both rounded to 1 ms** before use, so a rebuild gives exactly what the analysis gave
- **Honest degradation**: gate shots on ball coverage; apply confidence penalties (short sample, geometry, camera cuts)
- **User input is never written only into derived files**: `clear_derived` deletes them on reprocess. Point fixes
  and rally edits live in `corrections.json`; goals/practice in `data/goals.json`
- **Identity is by shirt colour** (`shirts.singles_chains`, `team_chains`, `opponent_chains`): players leave the picture between points and return under a new id,
  so position stitching alone lost the user after 1 min of 6. Colours (`sl,sa,sb`) are sampled in the one decode. Falls back to stitching
  when shirts are too alike. Doubles by shirt has only synthetic tests and one broadcast clip behind it.
- **Single analysis worker** (`pipeline.enqueue_analyze`) — no parallel analyze threads (MPS contention)

## Gotchas

- PostToolUse hook runs `ruff check --fix` and DELETES unused imports — add imports in same edit as code
- **Repo lives at `~/dev/dinkiq`, deliberately outside iCloud Desktop.** iCloud once evicted ~25k files (mostly
  `.venv`) and the launchd service crash-looped on `Resource deadlock avoided`. Also: ultralytics silently strips
  `'` from weight paths, so never put the repo under a path containing one.
- **Tests never touch real data**: `tests/conftest.py` points `DINKIQ_DATA_DIR` at a temp dir and wipes it around
  every test. When monkeypatching, patch the name **on the module whose code looks it up** (`media.probe_video`,
  `notify.notify_webhook`, `jobs.enqueue_analyze`, `uploads.MAX_PARTIAL_UPLOADS`...); cross-module calls use the
  module attribute for exactly this reason. A patch on the wrong module is a silent no-op.
- Write JSON with `jsonio.atomic_write_json` and read with `jsonio.load_json`, never `write_text`/`json.loads` —
  one truncated file used to 500 every list endpoint, and a NaN used to 500 or crash iOS Safari.
- `py_compile` passes with missing imports — verify by importing the module
- Court lines are any color (not necessarily white)
- UI copy: DUPR estimates are "resembles ~X.X", never certified ratings — always with the range and confidence level
- **Tunable constants, each from ONE clip's evidence (the sample); re-check them against your own footage**:
  `events.SWING_MIN_BODY_HEIGHTS_S` (2.0), `events.Z_MIN` (10), `metrics.MIN_LIVE_SAMPLES` (~30 s),
  `shirts.SHIRT_*`, `calgeom.DETAIL_*` and the `court_finder` limits (from two recordings), the `flight` constants (one match), `shots.HIT_LIFT_MIN`/`HIT_RATE_MIN` (ball must follow hits 1.5x more than chance), `ball.MAX_SEGMENT_FRAMES`/
  `MIN_SEGMENT_*`. There is no labelled footage to validate any of them: the rating is an uncalibrated heuristic
  until `calibrate_rubric.py` has >= 4 known-rating sessions per match type.
- Pose runs on the GPU at imgsz 960 (`DINKIQ_DEVICE`, `DINKIQ_POSE_IMGSZ`); `tracks.meta.json` records what made the
  cache, and a different model/size discards it on re-analysis

