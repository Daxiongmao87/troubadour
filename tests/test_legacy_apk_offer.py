"""A legacy Android APK must still be offered its update (#43, PR #52 review).

An APK built before #43 announces itself with only the web-build and signer user-
agent tokens - no TroubadourAppCode, no TroubadourAppVersion, and no
TroubadourApp bridge. compareApkUpdate() therefore skipped both version
comparisons and fell through to 'current', which hid the navbar update indicator
and removed the Settings -> Android app action while telling the user their app
was up to date. The fallback now compares the web build the installed APK carries
against the build the server publishes for its APK.

Lives in its own suite because the behaviour is Android-legacy-specific and
tests/test_update_management.py is at the repo's 1000-line ceiling.
"""
from __future__ import annotations

import hashlib
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

from playwright.sync_api import sync_playwright  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
SHOTS = ROOT / "shots" / "issue43"

# A web build id is 16 hex digits (server/webbuild.py) and the client parses the
# UA token with /[0-9a-f]+, so the fixture uses a realistic hex id.
INSTALLED_BUILD = "aa11bb22cc33dd44"
SERVED_BUILD = "cc33dd44ee55ff66"
SIGNER = "aabbccdd11223344"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(("PASS" if ok else "FAIL"), name, detail)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class _FakeReleases(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps([{
            "tag_name": "v1.4.0", "prerelease": False, "draft": False,
            "html_url": "https://github.com/Daxiongmao87/troubadour/releases/tag/v1.4.0",
            "published_at": "2026-12-03T00:00:00Z",
            "body": "## Highlights\n- Integrated update management",
        }]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main() -> int:
    import requests

    SHOTS.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="tblg-"))
    ghp = free_port()
    gsrv = http.server.ThreadingHTTPServer(("127.0.0.1", ghp), _FakeReleases)
    threading.Thread(target=gsrv.serve_forever, daemon=True).start()

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    android = tmp / "android"
    android.mkdir()
    apk = b"PK\x03\x04legacy-fixture-payload"
    (android / "troubadour.apk").write_bytes(apk)
    (android / "build.json").write_text(json.dumps({
        "version": "1.1.0", "version_code": 200, "web_build": SERVED_BUILD,
        "signer": SIGNER, "size": len(apk),
        "sha256": hashlib.sha256(apk).hexdigest(), "built_at": time.time(),
    }))
    env = dict(os.environ)
    env.update({
        "TROUBADOUR_BIND": "127.0.0.1", "TROUBADOUR_PORT": str(port),
        "TROUBADOUR_DB_PATH": str(tmp / "t.db"),
        "TROUBADOUR_SANDBOX_ROOT": str(tmp / "sb"),
        "TROUBADOUR_UPLOAD_ROOT": str(tmp / "up"),
        "TROUBADOUR_ANDROID_DIR": str(android),
        "TROUBADOUR_UPDATE_DIR": str(tmp / "upd"),
        "TROUBADOUR_UPDATE_API_URL": f"http://127.0.0.1:{ghp}/repos/x/y/releases",
        "TROUBADOUR_UPDATE_CHECK_TTL_S": "3600",
        "TROUBADOUR_REGISTRATION": "open", "TROUBADOUR_CRON_ENABLED": "false",
    })
    srv = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "warning"],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        ready = False
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if srv.poll() is not None:
                break
            try:
                if requests.get(f"{base}/healthz", timeout=2).status_code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.25)
        check("fixture server boots", ready, f"child exit={srv.returncode}" if srv.returncode is not None else "")
        if not ready:
            return 1
        requests.post(f"{base}/api/register",
                      json={"email": "owner@example.com", "password": "pass-123"},
                      timeout=10)
        se = requests.Session()
        se.post(f"{base}/api/login",
                json={"email": "owner@example.com", "password": "pass-123"}, timeout=10)
        cookie = se.cookies.get("tb_session")
        check("owner logged in for the browser contexts", bool(cookie))
        if not cookie:
            return 1

        # The legacy user agent: build + signer tokens only.
        legacy_ua = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
                     "Mobile Safari/537.36 TroubadourAndroid/" + INSTALLED_BUILD
                     + " TroubadourSigner/" + SIGNER)

        def open_ctx(browser, *, route_same_build):
            ctx = browser.new_context(viewport={"width": 375, "height": 812},
                                      user_agent=legacy_ua)
            ctx.add_cookies([{"name": "tb_session", "value": cookie, "url": base}])
            ctx.add_init_script("localStorage.setItem('tb-theme', 'light');")
            pg = ctx.new_page()
            if route_same_build:
                def _same(route):
                    payload = route.fetch().json()
                    payload["app_build"] = INSTALLED_BUILD
                    route.fulfill(status=200, json=payload)
                # Context-level, not page-level: the SPA's fetch is issued through
                # the service worker and a page-level route never sees it (measured
                # 2026-12-04: 0 vs 1 intercepted responses).
                ctx.route("**/api/android", _same)
            pg.goto(base, wait_until="networkidle")
            pg.wait_for_selector(".header", timeout=10000)
            pg.wait_for_timeout(500)
            return ctx, pg

        app_sel = '.header__update-btn[data-update-kind="app"]'
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                probe = browser.new_page()
                probe.evaluate("window.TroubadourApp = {requestDeviceProfile() {}}")
                probe.add_script_tag(path=str(ROOT / "web" / "updates.js"))
                probe.evaluate("""window.dispatchEvent(new MessageEvent('message', {
                    origin:'https://other.invalid', data:'tb-device:{"sdk":12,"abis":["x86"]}'}))""")
                check("unrelated message cannot set device profile", probe.evaluate("_apkDevice === null"))
                check("pending native profile ignores the browser estimate", probe.evaluate("""() => {
                    const fit = apkFit({min_sdk:35, abis:[], platformVersion:'7.0.0'});
                    return !fit.blocked && fit.note.includes('unknown');
                }"""))
                check("malformed SDK and ABI reports stay unknown", probe.evaluate("""() => {
                    for (const profile of [{sdk:0, abis:['x86']}, {sdk:34, abis:[]},
                        {sdk:34, abis:[null]}, {sdk:34, abis:['arm64-v8a', 'bogus']}]) {
                        window.__troubadourDeviceProfile(profile);
                        const fit = apkFit({min_sdk:26, abis:['x86'], platformVersion:'7.0.0'});
                        if (_apkDevice || fit.blocked || !fit.note.includes('unknown')) return false;
                    }
                    return true;
                }"""))
                probe.evaluate("window.__troubadourDeviceProfile({sdk:34, abis:['arm64-v8a']})")
                check("shell can deliver profile once", probe.evaluate(
                    "_apkDevice.sdk === 34 && !window.__troubadourDeviceProfile"))
                probe.close()

                # 1. Installed build differs from the published one -> offer it.
                c1, p1 = open_ctx(browser, route_same_build=False)
                ind = p1.locator(app_sel)
                check("legacy APK (no version metadata) gets the app update indicator",
                      ind.is_visible(),
                      "hidden means compareApkUpdate fell through to 'current'")
                p1.screenshot(path=str(SHOTS / "07-legacy-apk-indicator.png"))
                p1.evaluate("""() => {
                    _updState.nativeJob = {status:'install_failed', retryable:true};
                }""")
                ind.click()
                action = p1.locator(".update-modal .btn--primary")
                check("missing installer overrides stale retry", action.inner_text() == "Download APK")
                with p1.expect_download(timeout=5000) as event:
                    action.click()
                check("download contains the served APK", event.value.path().read_bytes() == apk)
                check("manual steps without simulated install progress",
                      "Downloads" in p1.locator(".update-modal").inner_text()
                      and not p1.locator(".update-modal__bar").is_visible()
                      and action.is_enabled())
                p1.screenshot(path=str(SHOTS / "07d-legacy-download.png"))
                p1.get_by_role("button", name="Close", exact=True).last.click()
                check("manual download and close retain badge", ind.is_visible())
                ind.click()
                check("reopening still offers download", action.inner_text() == "Download APK")
                p1.locator(".update-modal .btn--ghost").click()
                p1.goto(f"{base}/#settings", wait_until="networkidle")
                p1.wait_for_selector(".settings-android", timeout=8000)
                grp = p1.locator(".settings-android")
                grp.get_by_text("This server offers", exact=False).wait_for(timeout=10000)
                btns = grp.locator("a.btn, button.btn")
                link_txt = " / ".join(btns.nth(k).inner_text() for k in range(btns.count()))
                grp_txt = grp.inner_text().lower()
                check("legacy APK is offered the app update in Settings, not 'up to date'",
                      "up to date" not in grp_txt and "Update the app" in link_txt,
                      f"link={link_txt!r}")
                p1.screenshot(path=str(SHOTS / "07b-legacy-apk-settings.png"))
                c1.close()

                # 2. Control: publish the SAME build the installed APK reports.
                #    Equality must read current, so the fallback is a real
                #    comparison and not "metadata absent -> always newer".
                c2, p2 = open_ctx(browser, route_same_build=True)
                check("matching legacy APK build reports current (no false update)",
                      not p2.locator(app_sel).is_visible(),
                      "visible means equal builds compared as 'newer'")
                p2.screenshot(path=str(SHOTS / "07c-legacy-apk-matching.png"))
                c2.close()

                # New build metadata is advisory. Check both entry points on real pages.
                for name, version, hint, blocked, uncertain, width, theme in (
                    ("old", "7.1", "", True, False, 375, "light"),
                    ("hints", "10", "7.0.0", True, False, 1280, "dark"),
                    ("conflict", "7.1", "14.0.0", False, True, 375, "light"),
                    ("invalid", "7.1", "1.0.0", False, True, 1280, "light"),
                    ("foreign", "7.1", "14.0.0", False, True, 375, "dark"),
                    ("frozen", "10", "", False, True, 375, "dark"),
                    ("tablet", "10", "14.0.0", False, False, 1280, "light"),
                    ("unknown", "X", "", False, True, 375, "light"),
                ):
                    ctx = browser.new_context(viewport={"width": width, "height": 812},
                                              user_agent=f"Mozilla/5.0 (Linux; Android {version}; K)")
                    ctx.add_cookies([{"name": "tb_session", "value": cookie, "url": base}])
                    ctx.add_init_script(f"""localStorage.setItem('tb-theme', '{theme}');
                        Object.defineProperty(navigator, 'userAgentData', {{value: {{
                            platform:'{"Windows" if name == "foreign" else "Android"}', getHighEntropyValues: async () =>
                                ({{platformVersion:'{hint}'}})
                        }}}});""")

                    def metadata(route):
                        payload = route.fetch().json()
                        payload.update(min_sdk=26, abis=[], variant="release")
                        route.fulfill(status=200, json=payload)

                    ctx.route("**/api/android", metadata)
                    page = ctx.new_page()
                    page.goto(f"{base}/#settings", wait_until="networkidle")
                    group = page.locator(".settings-android")
                    group.get_by_text("This server offers", exact=False).wait_for(timeout=10000)
                    page.evaluate("refreshUpdateIndicators()")
                    check(name + " navbar reflects compatibility",
                          page.locator(app_sel).is_visible() == (not blocked))
                    check(name + " Settings offers only eligible downloads",
                          group.locator('a[href$=".apk"]').count() == int(not blocked)
                          and ("requires Android" in group.inner_text()) == blocked
                          and ("Compatibility is unknown" in group.inner_text()) == uncertain)
                    group.scroll_into_view_if_needed()
                    page.screenshot(path=str(SHOTS / f"compat-{name}.png"))
                    if uncertain:
                        page.locator(app_sel).click()
                        check(name + " modal explains uncertainty",
                              "Compatibility is unknown" in page.locator(".update-modal").inner_text())
                    if name == "tablet":
                        check("native SDK and ABI override browser evidence", page.evaluate("""() => {
                            _apkDevice = {sdk: 30, abis: ['arm64-v8a']};
                            return apkFit({min_sdk:31, abis:[]}).blocked &&
                                apkFit({min_sdk:26, abis:['x86']}).blocked &&
                                !apkFit({min_sdk:26, abis:['arm64-v8a']}).blocked;
                        }"""))
                    ctx.close()
            finally:
                browser.close()
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
            srv.wait()
        gsrv.shutdown()

    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
