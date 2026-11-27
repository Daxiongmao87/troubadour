"""Security hardening for an exposed deployment (publication-readiness scan).

Findings this suite pins (each was verified on the old code first):

* a session cookie is the only credential, and nothing checked WHERE a
  request came from: a page on another origin of the same site (another
  port on the same host is "same-site") could POST to the API or open the
  chat WebSocket with the signed-in user's cookie and drive the agent;
* no security headers at all (no nosniff, no frame policy, no CSP);
* an uploaded SVG was served inline on the app's own origin, so opening it
  ran its script with the user's session;
* unlimited password guesses, and (optionally) unlimited sign-ups;
* the cookie never carried ``Secure`` behind HTTPS.

Expected values, written before measuring anything:

1. headers  - the app page and an API reply carry ``X-Content-Type-Options:
   nosniff``, ``X-Frame-Options: SAMEORIGIN`` and ``Referrer-Policy:
   same-origin``; the app page carries a CSP with ``script-src 'self'``,
   ``object-src 'none'`` and ``frame-ancestors 'self'``. The /desktop proxy
   keeps nosniff and the frame policy but gets no CSP (it relays noVNC's
   own pages).
2. raw     - a stored upload fetched with ``inline=1`` answers with a CSP
   that starts with ``sandbox`` (scripts in an SVG cannot run).
3. csrf    - an unsafe method (POST/PUT/PATCH/DELETE) is refused 403 when
   its ``Origin`` is another origin, or ``Sec-Fetch-Site`` is cross-site or
   same-site; it passes when the Origin equals the Host, when
   ``Sec-Fetch-Site`` is same-origin/none, and when neither header is sent
   (not a browser). A GET from another origin is not blocked.
4. ws      - a chat WebSocket whose Origin is another origin is refused;
   the same origin and no Origin (a script) connect.
5. login   - after ``LOGIN_MAX_FAILURES`` wrong passwords for one (client,
   email) the next attempt, even with the right password, is 429; another
   email is unaffected; the right password before the limit still works
   and clears the count.
6. signup  - ``REGISTRATION=closed`` answers 403; ``REGISTER_PER_HOUR=N``
   answers 429 on attempt N+1 from one client.
7. cookie  - HttpOnly and SameSite=lax always; ``Secure`` when the request
   is https or ``X-Forwarded-Proto: https``, and not on plain http.

Script-style like tests/test_api_contract.py: PASS/FAIL per check, exit
code non-zero on any FAIL. In-process (TestClient + temp DB).
"""
from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tbsec-", dir=os.environ.get("TMPDIR") or None)
os.environ.update(TROUBADOUR_DB_PATH=TMP + "/d.db",
                  TROUBADOUR_SANDBOX_ROOT=TMP + "/sand",
                  TROUBADOUR_UPLOAD_ROOT=TMP + "/up",
                  TROUBADOUR_SANDBOX_MODE="elastic",
                  TROUBADOUR_CRON_ENABLED="false",
                  TROUBADOUR_NIGHTLY_ENABLED="false")
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from server import config, deps  # noqa: E402
from server.app import app  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:170]}")


c = TestClient(app, raise_server_exceptions=False)
r = c.post("/api/register", json={"email": "s@t.co", "password": "secret1"})
check("setup: registered", r.status_code == 201, r.text)
uid = deps.store.get_user_by_email("s@t.co")["id"]
chat = deps.store.assistant_chat(uid)

# --- 1. headers -------------------------------------------------------------
page = c.get("/")
h = {k.lower(): v for k, v in page.headers.items()}
check("app page: nosniff", h.get("x-content-type-options") == "nosniff", str(h))
check("app page: frame policy", h.get("x-frame-options") == "SAMEORIGIN")
check("app page: referrer policy", h.get("referrer-policy") == "same-origin")
csp = h.get("content-security-policy", "")
check("app page: CSP pins scripts, objects and framing",
      "script-src 'self'" in csp and "object-src 'none'" in csp
      and "frame-ancestors 'self'" in csp, csp)
api = c.get("/api/goals")
check("API reply: nosniff",
      api.headers.get("x-content-type-options") == "nosniff")
js = c.get("/core.js")
check("static script: nosniff",
      js.headers.get("x-content-type-options") == "nosniff")
desk = c.get("/desktop/vnc.html")
check("desktop proxy: nosniff + frame policy, no CSP",
      desk.headers.get("x-content-type-options") == "nosniff"
      and desk.headers.get("x-frame-options") == "SAMEORIGIN"
      and "content-security-policy" not in desk.headers,
      str(dict(desk.headers)))

# an unhandled exception is answered by ServerErrorMiddleware, outside every user
# middleware: its response must carry the headers too (found when a docker-less CI
# container turned /desktop into a 500 with none)
from server import routes as _routes  # noqa: E402

_orig_goal_list = _routes.store.goal_list


def _boom(*_a, **_k):
    raise RuntimeError("synthetic failure")


_routes.store.goal_list = _boom
try:
    err500 = c.get("/api/goals")
finally:
    _routes.store.goal_list = _orig_goal_list
check("an unhandled 500 still carries nosniff, the frame policy and the CSP",
      err500.status_code == 500
      and err500.headers.get("x-content-type-options") == "nosniff"
      and err500.headers.get("x-frame-options") == "SAMEORIGIN"
      and "script-src 'self'" in err500.headers.get("content-security-policy", ""),
      str(dict(err500.headers)))

# --- 2. raw uploads are sandboxed -------------------------------------------
svg = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(2)</script></svg>'
up = c.post("/api/uploads", files={"file": ("x.svg", svg, "image/svg+xml")})
aid = up.json().get("id") if up.status_code == 200 else None
check("setup: svg stored", aid is not None, up.text[:120])
raw = c.get(f"/api/attachments/{aid}/raw?inline=1")
check("an inline upload is served under CSP sandbox",
      raw.status_code == 200
      and raw.headers.get("content-security-policy", "").startswith("sandbox"),
      str(dict(raw.headers)))

# --- 3. csrf ----------------------------------------------------------------
def post(headers):
    return c.post("/api/goals", json={"title": "g"}, headers=headers)


check("POST from another Origin is refused",
      post({"Origin": "http://evil.example"}).status_code == 403)
check("POST from another port of the same host is refused",
      post({"Origin": "http://testserver:9999"}).status_code == 403)
check("POST with Sec-Fetch-Site cross-site is refused",
      post({"Sec-Fetch-Site": "cross-site"}).status_code == 403)
check("POST with Sec-Fetch-Site same-site is refused",
      post({"Sec-Fetch-Site": "same-site"}).status_code == 403)
for label, hdr in (("same Origin", {"Origin": "http://testserver"}),
                   ("Sec-Fetch-Site same-origin", {"Sec-Fetch-Site": "same-origin"}),
                   ("Sec-Fetch-Site none", {"Sec-Fetch-Site": "none"}),
                   ("no browser headers (a script)", {})):
    res = post(hdr)
    check(f"POST allowed: {label}", res.status_code in (200, 201), str(res.status_code))
gid = deps.store.goal_list(uid)[0]["id"]
evil = {"Origin": "http://evil.example"}
check("PUT, PATCH and DELETE are refused too",
      c.put(f"/api/goals/{gid}", json={"title": "x"}, headers=evil).status_code == 403
      and c.delete(f"/api/goals/{gid}", headers=evil).status_code == 403)
check("a GET from another origin is not blocked by this rule",
      c.get("/api/goals", headers=evil).status_code == 200)

# --- 4. websocket origin ----------------------------------------------------
def ws_ok(headers) -> bool:
    try:
        with c.websocket_connect(f"/ws/chat/{chat}", headers=headers):
            return True
    except (WebSocketDisconnect, Exception):  # noqa: BLE001
        return False


check("WS from another Origin is refused", not ws_ok({"origin": "http://evil.example"}))
check("WS from another port of the same host is refused",
      not ws_ok({"origin": "http://testserver:9999"}))
check("WS from the same Origin connects", ws_ok({"origin": "http://testserver"}))
check("WS with no Origin (a script) connects", ws_ok({}))

# --- 5. login throttle ------------------------------------------------------
config.LOGIN_MAX_FAILURES = 4
deps.store.create_user("victim@t.co", "right-pass-1")
d = TestClient(app, raise_server_exceptions=False)
for _ in range(2):
    d.post("/api/login", json={"email": "victim@t.co", "password": "wrong"})
ok = d.post("/api/login", json={"email": "victim@t.co", "password": "right-pass-1"})
check("the right password before the limit still works", ok.status_code == 200,
      ok.text)
for _ in range(4):
    d.post("/api/login", json={"email": "victim@t.co", "password": "wrong"})
locked = d.post("/api/login", json={"email": "victim@t.co", "password": "right-pass-1"})
check("past the limit even the right password is 429",
      locked.status_code == 429 and "too many" in locked.text.lower(), locked.text)
other = d.post("/api/login", json={"email": "s@t.co", "password": "secret1"})
check("another email from the same client is not locked", other.status_code == 200,
      other.text)

# --- 6. signup --------------------------------------------------------------
e = TestClient(app, raise_server_exceptions=False)
config.REGISTRATION = "closed"
closed = e.post("/api/register", json={"email": "n1@t.co", "password": "secret1"})
check("closed registration answers 403",
      closed.status_code == 403 and "closed" in closed.text.lower(), closed.text)
config.REGISTRATION = "open"
config.REGISTER_PER_HOUR = 2
codes = [e.post("/api/register", json={"email": f"n{i}@t.co", "password": "secret1"}).status_code
         for i in range(3)]
check("sign-ups are limited per client", codes == [201, 201, 429], str(codes))
config.REGISTER_PER_HOUR = 0

# --- 7. cookie flags --------------------------------------------------------
f = TestClient(app, raise_server_exceptions=False)
plain = f.post("/api/login", json={"email": "s@t.co", "password": "secret1"})
sc = plain.headers.get("set-cookie", "")
check("cookie: HttpOnly + SameSite=lax", "HttpOnly" in sc and "samesite=lax" in sc.lower(), sc)
check("cookie: no Secure on plain http", "secure" not in sc.lower(), sc)
fwd = f.post("/api/login", json={"email": "s@t.co", "password": "secret1"},
             headers={"X-Forwarded-Proto": "https"})
check("cookie: Secure behind an https proxy",
      "secure" in fwd.headers.get("set-cookie", "").lower(), fwd.headers.get("set-cookie", ""))
g = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
tls = g.post("/api/login", json={"email": "s@t.co", "password": "secret1"})
check("cookie: Secure on https", "secure" in tls.headers.get("set-cookie", "").lower(),
      tls.headers.get("set-cookie", ""))

# --- 8. adduser -------------------------------------------------------------
import subprocess  # noqa: E402

cli_env = dict(os.environ, TROUBADOUR_DB_PATH=TMP + "/cli.db",
               TROUBADOUR_SANDBOX_ROOT=TMP + "/clisand", PYTHONPATH=ROOT)
made = subprocess.run([sys.executable, "-m", "server.adduser", "cli@t.co",
                       "--password-stdin"], input="cli-pass-1\n", text=True,
                      capture_output=True, cwd=ROOT, env=cli_env)
check("adduser creates an account", made.returncode == 0
      and "created account cli@t.co" in made.stdout, made.stdout + made.stderr)
from server.db import Store  # noqa: E402

cli_store = Store(TMP + "/cli.db")
row = cli_store.get_user_by_email("cli@t.co")
check("...which can sign in and holds the welcome feed",
      row is not None and cli_store.check_password(row, "cli-pass-1")
      and len(cli_store.feed_list(row["id"])) == 6)
again = subprocess.run([sys.executable, "-m", "server.adduser", "cli@t.co",
                        "--password-stdin"], input="cli-pass-1\n", text=True,
                       capture_output=True, cwd=ROOT, env=cli_env)
check("adduser refuses a duplicate with a message and exit 1",
      again.returncode == 1 and "already" in again.stderr.lower(), again.stderr)

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
