"""#300: a sandbox reported running but with no live noVNC upstream must
show the desktop hint without a logged 502 console error.

The journey docker stub answers ``inspect`` with ``running`` and
``port`` with ``6080 -> 127.0.0.1:1`` (nothing listening), so
``/api/sandbox`` says running while the proxy 502s. The pane must
discover that server-side via ``/api/desktop/available`` (always 200
JSON) and never fetch ``/desktop/vnc.html`` in the browser.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import sys

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.claim_greeting(uid)


env = Env(seed=seed).start()
try:
    s = env.session()
    status = s.get(env.base + "/api/sandbox", timeout=10).json()
    check("precondition: sandbox reported running", status.get("status") == "running", status)
    avail = s.get(env.base + "/api/desktop/available", timeout=10)
    check("probe answers 200 JSON", avail.status_code == 200, avail.status_code)
    check("probe reports unavailable upstream", avail.json() == {"available": False}, avail.text[:120])
    direct = s.get(env.base + "/desktop/vnc.html", timeout=10)
    check("proxy still 502s direct viewer loads", direct.status_code == 502, direct.status_code)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 800},
                                  bypass_csp=True, service_workers="block")
        ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
        page = ctx.new_page()
        console, bad, vnc_fetches, pageerrors = [], [], [], []
        page.on("console", lambda m: console.append(m.text)
                if m.type == "error" else None)
        page.on("response", lambda r: bad.append(f"{r.status} {r.url}")
                if r.status >= 400 else None)
        page.on("request", lambda r: vnc_fetches.append(r.url)
                if "/desktop/vnc.html" in r.url else None)
        page.on("pageerror", lambda e: pageerrors.append(str(e)[:160]))
        page.goto(env.base, wait_until="domcontentloaded")
        page.wait_for_selector(".composer__ta", timeout=30000)
        page.wait_for_timeout(800)
        page.locator(".header__toggle").focus()
        page.keyboard.press("Enter")
        page.wait_for_selector(".pane.open", timeout=6000)
        # refreshSandbox re-polls every 5s and briefly resets the hint to
        # "Connecting…" while it re-probes, so poll until the unavailable
        # hint + Retry button are present together.
        hint = ""
        for _ in range(24):
            state = page.evaluate("""() => {
              const h = document.querySelector('.pane__hint');
              return {text: h ? h.textContent : '', button: !!h?.querySelector('button')};
            }""")
            if "Could not reach the desktop" in state["text"] and state["button"]:
                hint = state["text"]
                break
            page.wait_for_timeout(500)
        check("hint shows Could not reach the desktop", "Could not reach the desktop" in hint, hint)
        check("browser never fetched /desktop/vnc.html", not vnc_fetches, vnc_fetches[:3])
        check("no >=400 responses in browser", not bad, bad[:3])
        check("no 502 console errors", not [c for c in console if "502" in c], console[:3])
        check("no page errors", not pageerrors, pageerrors[:3])
        browser.close()
finally:
    env.stop()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
