"""The app works under its own Content-Security-Policy.

server/security.py sends a strict CSP with every app page (``script-src
'self'``, no inline script, no eval). Every other browser suite runs its
Chromium with ``bypass_csp=True``, because Playwright's string
``wait_for_function`` is itself an eval the policy would refuse; this one
suite is the opposite on purpose. Its Chromium enforces the policy exactly
as a user's browser does, and it proves the shipped front end never trips it.

Expected values, written before measuring anything:

1. delivered - the page response carries the policy, and an inline script
   injected by hand IS blocked (the control: a policy that blocks nothing
   would make every later zero meaningless).
2. quiet     - after visiting every tab, opening Settings, opening the
   sandbox pane and exchanging one chat message, the page has seen ZERO
   ``securitypolicyviolation`` events and no console error naming CSP.
3. working   - under the policy the page still renders its tabs, the reply
   arrives over the WebSocket, and the Feed shows its cards.

Script-style: PASS/FAIL per check, exit code non-zero on any FAIL. Boots a
private server and a scripted LLM (tests/journey_kit.Env).
"""
from __future__ import annotations

import sys

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
TABS = ["chat", "feed", "ideas", "goals", "library", "approvals", "projects"]


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:170]}")


def seed(store, uid, chat):
    store.feed_add(uid, "post", "A card under policy", "body text")
    store.idea_add(uid, "An idea", "details", source="agent")
    store.goal_add(uid, "A goal", "soon")


env = Env(seed=seed, steps=[{"role": "assistant", "content": "hello under CSP"}]).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1280, "height": 800})   # CSP enforced
        ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                          "url": env.base}])
        ctx.add_init_script("""
          window.__csp = [];
          document.addEventListener('securitypolicyviolation', (e) =>
            window.__csp.push(e.violatedDirective + ' ' + (e.blockedURI || '') + ' ' + (e.sourceFile || '')));""")
        page = ctx.new_page()
        console_csp: list[str] = []
        page.on("console", lambda m: console_csp.append(m.text)
                if m.type == "error" and "content security policy" in m.text.lower() else None)
        response = page.goto(env.base, wait_until="domcontentloaded")
        policy = response.headers.get("content-security-policy", "")
        check("the page is served with its CSP",
              "script-src 'self'" in policy and "object-src 'none'" in policy, policy)
        page.wait_for_selector(".composer__ta", timeout=20000)

        blocked = page.evaluate("""() => {
          const s = document.createElement('script');
          s.textContent = 'window.__injected = 1';
          document.body.appendChild(s);
          return window.__injected === 1; }""")
        check("control: an injected inline script is blocked", blocked is False,
              f"ran={blocked}")
        page.evaluate("window.__csp.length = 0")        # the control's own violation
        console_csp.clear()

        for view in TABS:
            page.click(f".tab[data-tab='{view}']")
            page.wait_for_timeout(400)
        page.evaluate("nav('settings')")
        page.wait_for_selector(".settings-layout", timeout=10000)
        page.click(".tab[data-tab='feed']")
        page.wait_for_selector(".feed-row", timeout=10000)
        feed_ok = page.locator(".feed-title:has-text('A card under policy')").count() == 1
        page.click(".tab[data-tab='chat']")
        page.click(".header__toggle")                    # the sandbox pane (an iframe)
        page.wait_for_timeout(800)
        page.fill(".composer__ta", "say hello")
        page.keyboard.press("Enter")
        try:
            page.wait_for_selector(".bubble--agent", timeout=20000)
            replied = "hello under CSP" in page.text_content(".chat__inner")
        except Exception:  # noqa: BLE001
            replied = False

        seen = page.evaluate("window.__csp")
        check("no policy violation after every tab, Settings, the pane and a chat turn",
              seen == [] and console_csp == [], f"events={seen[:3]} console={console_csp[:2]}")
        check("under the policy the Feed renders its cards", feed_ok)
        check("under the policy a reply arrives over the WebSocket", replied)
        browser.close()
finally:
    env.stop()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
