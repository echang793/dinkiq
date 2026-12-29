"""Who gets in.

The app does its own login (Caddy only forwards). A request is let through when it is
  (a) genuinely local: loopback peer, no forwarding headers, loopback Host (the Host check keeps
      DNS-rebinding pages out), or
  (b) carrying a valid session cookie, set by the login page and good for 90 days, or
  (c) carrying the password as Basic credentials (curl, scripts).
The logo, launch images and manifest are public, because iOS fetches them without any login: behind
the gate they came back 401 and the installed app opened to a black screen.

The browser's own password popup is gone on purpose: iOS showed it over a black screen on every launch.
"""

import base64
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fastapi.testclient import TestClient

import auth
import server

PASSWORD = "correct horse"
LOOPBACK = ("127.0.0.1", 50000)
LAN = ("192.168.1.50", 50000)
FUNNEL_HOST = "box.tail1234.ts.net"
# what a request looks like once Caddy has forwarded it: loopback peer, public Host, forwarding headers
PROXIED = {"host": FUNNEL_HOST, "x-forwarded-for": "203.0.113.9", "x-forwarded-proto": "http"}
HTML = {"accept": "text/html,application/xhtml+xml"}


@pytest.fixture(autouse=True)
def _auth_on(monkeypatch):
    monkeypatch.setattr(auth, "PASSWORD", PASSWORD.encode())
    monkeypatch.setattr(auth, "SESSION_SECRET", b"session-secret-for-tests")
    monkeypatch.setattr(auth, "PUBLIC_HOST", FUNNEL_HOST)
    auth.reset_failures()
    yield
    auth.reset_failures()


def _client(peer=LOOPBACK, headers=PROXIED):
    return TestClient(server.app, client=peer, headers=headers, base_url=f"https://{FUNNEL_HOST}",
                      follow_redirects=False)


def _get(peer, headers=None, path="/api/sessions"):
    return TestClient(server.app, client=peer).get(path, headers=headers or {})


def _basic(pw, user="eric"):
    return {"authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}


def _login(c, pw=PASSWORD):
    return c.post("/login", json={"password": pw})


# ── local and remote ────────────────────────────────────────────────────

def test_spoofed_localhost_host_from_lan_is_rejected():
    for host in ("127.0.0.1:8100", "localhost", "127.0.0.1", ""):
        assert _get(LAN, {"host": host}).status_code == 401, f"Host={host!r} bypassed auth"


def test_genuine_local_request_needs_no_password():
    assert _get(LOOPBACK, {"host": "127.0.0.1:8100"}).status_code == 200
    assert _get(LOOPBACK, {"host": "localhost:8100"}).status_code == 200


def test_loopback_with_foreign_host_is_rejected():
    """DNS rebinding: a web page resolving its own name to 127.0.0.1."""
    assert _get(LOOPBACK, {"host": "evil.example"}).status_code == 401


def test_a_proxied_request_never_rides_the_loopback_exemption():
    for h in ({"x-forwarded-for": "203.0.113.9"}, {"x-forwarded-host": FUNNEL_HOST},
              {"forwarded": "for=203.0.113.9"}):
        assert _get(LOOPBACK, {"host": "127.0.0.1:8100", **h}).status_code == 401, h


def test_the_old_proxy_header_no_longer_opens_anything():
    """Caddy used to vouch for a request after its own password check. It no longer checks, so
    nothing may vouch."""
    assert _client().get("/api/sessions", headers={"x-dinkiq-proxy": "anything"}).status_code == 401
    assert "x-dinkiq-proxy" not in (Path(auth.__file__).read_text() + Path(server.__file__).read_text()).lower()


@pytest.mark.parametrize("method, path", [("GET", "/api/home"), ("GET", "/api/session/x/video"), ("GET", "/sw.js"),
                                          ("POST", "/api/sessions/delete"), ("DELETE", "/api/goals/x"),
                                          ("GET", "/openapi.json"), ("GET", "/docs"), ("GET", "/backyard"),
                                          ("GET", "/static/js/core.js"), ("GET", "/static/dashboard.html")])
def test_everything_else_is_locked(method, path):
    assert _client().request(method, path).status_code == 401


# ── Basic, for scripts ──────────────────────────────────────────────────

def test_basic_password_still_works_for_scripts():
    assert _client().get("/api/sessions", headers=_basic(PASSWORD)).status_code == 200
    assert _client().get("/api/sessions", headers=_basic("wrong")).status_code == 401
    assert _client().get("/api/sessions", headers=_basic("")).status_code == 401


def test_malformed_authorization_header_is_rejected_not_500():
    for bad in ("Basic !!!notbase64", "Basic ", "Bearer abc", "Basic " + base64.b64encode(b"nocolon").decode()):
        assert _client().get("/api/sessions", headers={"authorization": bad}).status_code == 401, bad


# ── the login page ──────────────────────────────────────────────────────

def test_opening_the_app_logged_out_shows_the_login_page_and_no_browser_popup():
    r = _client().get("/", headers=HTML)
    assert r.status_code == 401 and "text/html" in r.headers["content-type"]     # 401: the watchdog looks for it
    assert "www-authenticate" not in r.headers
    assert 'type="password"' in r.text and 'autocomplete="current-password"' in r.text
    assert "no-store" in r.headers["cache-control"]


def test_an_api_call_logged_out_gets_json_and_no_browser_popup():
    r = _client().get("/api/home")
    assert r.status_code == 401 and "www-authenticate" not in r.headers
    assert "log in" in r.json()["detail"].lower()


def test_the_login_page_reveals_nothing_but_the_brand():
    text = _client().get("/", headers=HTML).text
    assert "<script src" not in text and "/api/" not in text and "{{" not in text
    assert 'rel="apple-touch-startup-image"' in text and 'class="splogo"' in text     # and looks like the splash


def test_the_login_template_is_filled_exactly_once():
    """A placeholder named in a comment was filled too, and its content spilled onto the page."""
    text = _client().get("/", headers=HTML).text
    assert text.count('rel="manifest"') == 1 and text.count('class="splogo"') == 1


def test_the_right_password_logs_in_and_stays_logged_in():
    c = _client()
    r = _login(c)
    assert r.status_code == 204
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" in cookie
    assert int(re.search(r"max-age=(\d+)", cookie).group(1)) == 90 * 86400
    assert c.get("/api/sessions").status_code == 200
    assert 'id="splash"' in c.get("/", headers=HTML).text


def test_the_form_works_without_javascript():
    c = _client()
    r = c.post("/login", data={"password": PASSWORD})
    assert r.status_code == 303 and c.get("/api/sessions").status_code == 200


def test_a_wrong_password_sets_no_cookie():
    r = _login(_client(), "nope")
    assert r.status_code == 401 and "set-cookie" not in r.headers


@pytest.mark.parametrize("body", [b"", b"{", b"[]", b'{"password": 5}', b'{"password": null}', b"\xff\xfe",
                                  b'{"password": "' + b"x" * 100_000 + b'"}'])
def test_junk_login_bodies_are_refused_not_500(body):
    r = _client().post("/login", content=body, headers={"content-type": "application/json"})
    assert r.status_code in (400, 401, 413)


# ── the session cookie ──────────────────────────────────────────────────

def _with_cookie(value):
    return _client().get("/api/sessions", headers={"cookie": f"{auth.COOKIE}={value}"}).status_code


def test_forged_expired_and_garbled_cookies_are_rejected():
    now = 1_800_000_000
    good = auth.make_token(now)
    exp, sig = good.split(".")
    assert auth.token_expiry(good, now) == int(exp)
    assert auth.token_expiry(good, now + auth.SESSION_S + 1) is None                 # expired
    assert auth.token_expiry(f"{int(exp) + 999999}.{sig}", now) is None              # extended by hand
    for bad in ("", ".", "x", f"{exp}.", f".{sig}", f"{exp}.{sig}x", "1e99.a", "é.é", "-1." + sig):
        assert auth.token_expiry(bad, now) is None, bad
        if bad.isascii():
            assert _with_cookie(bad) == 401, bad


def test_changing_the_password_logs_every_device_out(monkeypatch):
    c = _client()
    _login(c)
    monkeypatch.setattr(auth, "PASSWORD", b"a new one")
    assert c.get("/api/sessions").status_code == 401


def test_using_the_app_renews_the_login(monkeypatch):
    """90 days since the last visit, not since the login."""
    import time
    old = auth.make_token(int(time.time()) - 60 * 86400)
    r = _client().get("/", headers={**HTML, "cookie": f"{auth.COOKIE}={old}"})
    assert r.status_code == 200 and auth.COOKIE in r.headers["set-cookie"]
    fresh = auth.make_token(int(time.time()))
    assert "set-cookie" not in _client().get("/", headers={**HTML, "cookie": f"{auth.COOKIE}={fresh}"}).headers


# ── guessing ────────────────────────────────────────────────────────────

def test_repeated_wrong_guesses_are_shut_off_even_with_the_right_password():
    c = _client()
    for _ in range(auth.MAX_FAILURES):
        assert _login(c, "guess").status_code == 401
    r = _login(c)
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0


def test_basic_guesses_count_too():
    for _ in range(auth.MAX_FAILURES):
        _client().get("/api/sessions", headers=_basic("guess"))
    assert _client().get("/api/sessions", headers=_basic(PASSWORD)).status_code == 401
    assert _login(_client()).status_code == 429


def test_a_guessing_attack_does_not_log_out_a_device_that_is_already_in():
    c = _client()
    _login(c)
    for _ in range(auth.MAX_FAILURES + 5):
        _login(_client(), "guess")
    assert c.get("/api/sessions").status_code == 200


def test_the_shutoff_lifts(monkeypatch):
    for _ in range(auth.MAX_FAILURES):
        _login(_client(), "guess")
    real = auth._clock
    monkeypatch.setattr(auth, "_clock", lambda: real() + auth.FAILURE_WINDOW_S + 1)
    assert _login(_client()).status_code == 204


# ── what iOS fetches with no login ──────────────────────────────────────

def test_every_brand_asset_the_page_links_is_public():
    html = (server.STATIC / "dashboard.html").read_text()
    hrefs = re.findall(r'<link rel="(?:apple-touch-startup-image|apple-touch-icon|icon|manifest)"[^>]*href="([^"]+)"', html)
    assert len(hrefs) >= 14
    for h in hrefs:
        assert _client().get("/" + h).status_code == 200, h


@pytest.mark.parametrize("path", ["/static/icons/../js/core.js", "/static/icons/%2e%2e/js/core.js", "/static/splash/",
                                  "/static/icons/..%2fdashboard.html", "/static/splash/x.png/../../dashboard.html"])
def test_the_public_paths_cannot_be_used_to_reach_anything_else(path):
    assert _client().get(path).status_code in (401, 404)


def test_the_public_shortcut_holds_no_address_or_key():
    """It is signed by Apple and served to anyone, so it must ask for both when it is added."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("make_shortcut", server.ROOT / "scripts" / "make_shortcut.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    SHORTCUT = mod.SHORTCUT
    assert _client().get("/static/shortcut/send-to-dinkiq.shortcut").status_code == 200
    assert len(SHORTCUT["WFWorkflowImportQuestions"]) == 2
    text = repr(SHORTCUT)
    assert "Bearer" not in text and "http" not in text.replace("WFHTTP", "").replace("downloadurl", "").lower().replace("wfhttp", "")


def test_only_reads_are_public():
    assert _client().post("/static/icons/icon-192.png").status_code == 401


# ── configuration ───────────────────────────────────────────────────────

def test_no_password_configured_means_open(monkeypatch):
    monkeypatch.setattr(auth, "PASSWORD", None)
    assert _get(LAN, {"host": FUNNEL_HOST}).status_code == 200


def test_without_a_session_secret_a_random_one_is_used(monkeypatch):
    """A missing secret must not leave cookies signed with something guessable."""
    monkeypatch.setenv("DINKIQ_PASSWORD", "pw")
    monkeypatch.delenv("DINKIQ_SESSION_SECRET", raising=False)
    auth.configure()
    first = auth.SESSION_SECRET
    auth.configure()
    assert len(first) >= 32 and auth.SESSION_SECRET != first


def test_server_binds_loopback_by_default():
    assert server.DEFAULT_HOST == "127.0.0.1"
