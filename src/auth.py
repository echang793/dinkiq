"""Login: who may use the app from outside this machine.

The app is on the public internet (Tailscale Funnel -> Caddy -> here) and does its own login; Caddy only
forwards. A request is allowed when it is genuinely local, carries a valid session cookie, or carries
the password as Basic credentials (curl). Everything else gets the login page (page loads) or a JSON
401. Neither sends WWW-Authenticate: that header is what makes iOS put its password popup over a black
screen each time the installed app opens.

The cookie is `<expiry>.<HMAC>`, keyed by a server secret AND the password, so nothing is stored and
changing DINKIQ_PASSWORD logs every device out.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from collections import deque
from urllib.parse import parse_qs, urlparse

from fastapi import Request

COOKIE = "dinkiq_session"
SESSION_S = 90 * 86400
RENEW_AFTER_S = 7 * 86400        # a visit this long after the cookie was issued starts the 90 days again
QUICK_UPLOAD = "/api/upload/quick"
MAX_BODY = 4096                  # the login endpoint reads bodies from strangers

# Guessing is limited for everyone together: behind the funnel there is no trustworthy client address
# to limit by. Devices already logged in are not affected.
MAX_FAILURES = 10
FAILURE_WINDOW_S = 300
_failures: deque[float] = deque(maxlen=MAX_FAILURES)
_clock = time.monotonic

PASSWORD: bytes | None = None    # None = no login at all (development)
SESSION_SECRET: bytes = b""
PUBLIC_HOST: str | None = None

# iOS fetches the home-screen icon, launch image and manifest with no credentials, and hands a tapped
# shortcut (which holds no address or key) to another app the same way
PUBLIC_ASSET = re.compile(r"/manifest\.webmanifest|/static/shortcut/send-to-dinkiq\.shortcut|/static/(?:icons|splash)/[A-Za-z0-9_-]+\.png")

LOCAL_PEERS = ("127.0.0.1", "::1")
LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")
FORWARDING_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip", "forwarded")


def configure() -> None:
    """Read settings from the environment (server calls this once .env is loaded)."""
    global PASSWORD, SESSION_SECRET, PUBLIC_HOST
    PASSWORD = os.environ.get("DINKIQ_PASSWORD", "").strip().encode() or None
    # without a configured secret, logins simply don't survive a restart
    SESSION_SECRET = os.environ.get("DINKIQ_SESSION_SECRET", "").strip().encode() or secrets.token_bytes(32)
    PUBLIC_HOST = urlparse(os.environ.get("DINKIQ_PUBLIC_URL", "").strip()).hostname


# ── local requests ──────────────────────────────────────────────────────

def _host_without_port(host: str) -> str:
    host = host.strip().lower()
    if host.startswith("["):  # [::1]:8100
        return host[:host.find("]") + 1] if "]" in host else host
    return host.rsplit(":", 1)[0] if ":" in host else host


def is_local_request(request: Request) -> bool:
    """Loopback peer, not forwarded, loopback Host. The Host header alone proves nothing (any client
    picks its own); it is checked only to keep DNS-rebinding pages out."""
    peer = request.client.host if request.client else ""
    if peer not in LOCAL_PEERS or any(h in request.headers for h in FORWARDING_HEADERS):
        return False
    return _host_without_port(request.headers.get("host", "")) in LOCAL_HOSTS


# ── password ────────────────────────────────────────────────────────────

def reset_failures() -> None:
    _failures.clear()


def retry_after() -> int:
    """Seconds until guesses are accepted again; 0 when they are."""
    if len(_failures) < MAX_FAILURES:
        return 0
    left = _failures[0] + FAILURE_WINDOW_S - _clock()
    return int(left) + 1 if left > 0 else 0


def check_password(provided: bytes) -> bool:
    """Constant-time check that counts failures. While shut off, even the right password is refused:
    otherwise the shutoff would tell an attacker nothing was lost by guessing on."""
    if PASSWORD is None or retry_after():
        return False
    if hmac.compare_digest(provided, PASSWORD):
        return True
    _failures.append(_clock())
    return False


def _basic_password(header: str) -> bytes | None:
    if not header.startswith("Basic "):
        return None
    try:
        user_pass = base64.b64decode(header[6:]).split(b":", 1)
    except ValueError:
        return None
    return user_pass[1] if len(user_pass) == 2 else None


async def password_from_body(request: Request) -> bytes | None:
    """The submitted password (JSON or a plain form post), or None if the body is junk or oversized."""
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            return None
    try:
        text = body.decode()
        if "json" in request.headers.get("content-type", ""):
            data = json.loads(text)
            value = data.get("password") if isinstance(data, dict) else None
        else:
            value = parse_qs(text, keep_blank_values=True).get("password", [None])[0]
        return value.encode() if isinstance(value, str) else None
    except ValueError:
        return None


# ── session cookie ──────────────────────────────────────────────────────

def _sign(expiry: str) -> str:
    key = hashlib.sha256(b"dinkiq-session\0" + SESSION_SECRET + b"\0" + (PASSWORD or b"")).digest()
    return hmac.new(key, expiry.encode(), hashlib.sha256).hexdigest()


def make_token(now: float) -> str:
    expiry = str(int(now) + SESSION_S)
    return f"{expiry}.{_sign(expiry)}"


def token_expiry(token: str, now: float) -> int | None:
    """When this cookie runs out, or None if it is not a valid, unexpired one of ours."""
    expiry, _, sig = token.partition(".")
    if not re.fullmatch(r"[0-9]{1,12}", expiry) or not hmac.compare_digest(sig.encode(), _sign(expiry).encode()):
        return None
    return int(expiry) if int(expiry) > now else None


def upload_token() -> str:
    """A key that can only add a video (POST QUICK_UPLOAD), for the iPhone Share-menu shortcut: safer to
    leave lying in a shortcut than the password. Changes with the password."""
    return _sign("upload-only")


def _is_quick_upload(request: Request) -> bool:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return (request.method == "POST" and request.scope["path"] == QUICK_UPLOAD and scheme == "Bearer"
            and hmac.compare_digest(token.strip().encode(), upload_token().encode()))


def set_session_cookie(request: Request, response) -> None:
    # Caddy sees plain HTTP from the funnel and reports that, so the public hostname is what says "HTTPS"
    https = (request.headers.get("x-forwarded-proto") == "https"
             or (PUBLIC_HOST and _host_without_port(request.headers.get("host", "")) == PUBLIC_HOST))
    response.set_cookie(COOKIE, make_token(time.time()), max_age=SESSION_S, path="/",
                        httponly=True, samesite="lax", secure=bool(https))


# ── the decision ────────────────────────────────────────────────────────

def is_public(request: Request) -> bool:
    path = request.scope["path"]
    if path == "/login":
        return request.method == "POST"
    return request.method in ("GET", "HEAD") and PUBLIC_ASSET.fullmatch(path) is not None


def authorize(request: Request) -> tuple[bool, bool]:
    """(allowed, cookie is due for renewal)."""
    if PASSWORD is None or is_public(request) or is_local_request(request) or _is_quick_upload(request):
        return True, False
    now = time.time()
    expiry = token_expiry(request.cookies.get(COOKIE, ""), now)
    if expiry is not None:
        return True, expiry - now < SESSION_S - RENEW_AFTER_S
    basic = _basic_password(request.headers.get("authorization", ""))
    return basic is not None and check_password(basic), False


def wants_page(request: Request) -> bool:
    return (request.method == "GET" and "text/html" in request.headers.get("accept", "")
            and not request.scope["path"].startswith("/api/"))
