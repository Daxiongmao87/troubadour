"""gh #27 regression: Take control must derive from server truth, not
stale client state, and must be disabled while the sandbox is not
running.

Mechanism pinned:
  1. Clicking Take control POSTs `on` derived from a FRESH
     GET /api/sandbox (pre-fix: `on: !state.takeover`, a toggle
     against a client cache that can be stale -> silent no-op).
  2. The toast reflects the POST response (the server echoes the
     resulting takeover flag), not the pre-click cache.
  3. `stopped`/`missing` -> Take control disabled with the
     "not live yet" title (gh #39 wording names the automatic
     start); running -> enabled.

Runs against the private fixture server or an explicit TB_BASE with a
throwaway account. The stopped phase is held by PAUSE: under #39's
always-on default the app auto-starts an unpaused desktop the moment
it polls status (app.js:1901), so Pause is the supported way to keep
a stopped sandbox observable. The derivation checks stub the sandbox
endpoints with Playwright routes so the client cache provably
disagrees with the stubbed truth (negative control asserts the
disagreement).
"""
import os
import time

import requests
from playwright.sync_api import sync_playwright

from _tbbase import base  # noqa: E402
BASE = base()
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail}]" if detail else ""))


def main(url, inspection=None):
    ts = int(time.time())
    s = requests.Session()
    r = s.post(f"{url}/api/register",
               json={"email": f"tk{ts}@x.io", "password": "pass-123"}, timeout=10)
    # 201 is HEAD's committed contract (routes.py:30
    # status_code=201 since 9d89d28); older suites that assert 200
    # encoded a stale long-running process, not HEAD.
    assert r.status_code == 201, r.text
    cookie = s.cookies.get("tb_session")

    # gh #39: hold the stopped state via Pause (paused chip suppresses
    # the auto-ensure, warm_start skips paused accounts).
    pr = s.put(f"{url}/api/settings", json={"paused": True}, timeout=10)
    assert pr.status_code == 200, pr.text

    # precondition: this fresh account's sandbox is not running
    st = s.get(f"{url}/api/sandbox", timeout=10).json()
    if inspection is not None:
        check("precondition sandbox not running",
              inspection.exists() and st.get("status") == "missing", f"status={st.get('status')}")
    elif st.get("status") == "running":
        # A paused, brand-new account has no desktop. "running" here means the
        # server is talking to a stubbed docker whose `inspect` always says
        # running (tests/run_all.py): the real state is not observable, and
        # every check below stubs the sandbox endpoints with Playwright routes
        # precisely so that it does not depend on it.
        print("SKIP precondition sandbox not running [docker is stubbed: "
              "status=running for a fresh paused account]")
    else:
        check("precondition sandbox not running", True,
              f"status={st.get('status')}")

    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(bypass_csp=True, service_workers="block", viewport={"width": 1280, "height": 800})

        def inject(p):
            p.goto(url, wait_until="domcontentloaded")
            p.evaluate("c => document.cookie='tb_session='+c+'; path=/'", cookie)

        inject(pg)
        pg.goto(url, wait_until="networkidle")
        if not pg.evaluate("state.paneOpen"):  # tb-pane persists (app.js:10)
            pg.click(".header__toggle")
        pg.wait_for_selector("button:has-text('Take control')")
        tk = pg.locator("button:has-text('Take control')")
        check("stopped: take-control disabled", tk.is_disabled())
        title = tk.get_attribute("title") or ""
        check("stopped: tooltip says start first", "start" in title.lower(),
              f"title={title!r}")

        # --- derivation vs server truth (stubbed) ---
        # Stub: server says takeover=false / running. Client cache is
        # then poisoned to true (simulating a raced poll or another tab).
        seen = {}

        def handle_get(route):
            route.fulfill(status=200, content_type="application/json",
                          body='{"status":"running","takeover":false}')

        def handle_post(route):
            seen["body"] = route.request.post_data
            seen["resp"] = route.request.method
            route.fulfill(status=200, content_type="application/json",
                          body='{"takeover":true}')

        pg.route("**/api/sandbox/takeover", handle_post)
        pg.route("**/api/sandbox", handle_get)
        inject(pg)
        pg.goto(url, wait_until="networkidle")
        if not pg.evaluate("state.paneOpen"):  # already open from section 1
            pg.click(".header__toggle")
        pg.wait_for_selector("button:has-text('Take control')")
        running_enabled = pg.locator(
            "button:has-text('Take control')").is_enabled()
        check("running: take-control enabled", running_enabled)
        pg.evaluate("state.takeover = true")  # poison: stale != truth(false)
        stale = pg.evaluate("state.takeover")
        truth = False  # per the GET stub
        check("negative control: cache disagrees with server", stale != truth,
              f"cache={stale} truth={truth}")
        pg.click("button:has-text('Take control')")
        try:
            pg.wait_for_function("() => document.querySelectorAll"
                                 "('.toast').length > 0", timeout=5000)
        except Exception:
            pass
        toast = pg.locator(".toast").last.text_content() or ""
        if "body" not in seen:
            check("click posted takeover", False, "no POST captured")
        else:
            import json
            body = json.loads(seen["body"])
            # truth takeover=false -> desired on=true
            check("POST derives from server truth", body.get("on") is True,
                  f"body={seen['body']}")
            check("toast from response, not stale cache",
                  "hand back" not in toast.lower(), f"toast={toast!r}")
        b.close()

    total = len(results)
    print(f"TOTAL {sum(results)}/{total}")
    raise SystemExit(0 if all(results) else 1)


if __name__ == "__main__":
    if "TB_FIXTURE_DOCKER" in os.environ:
        from _desktop_fixture import missing_desktop
        with missing_desktop(os.environ["TB_FIXTURE_DOCKER"]) as fixture:
            main(*fixture)
    else:
        main(BASE)
