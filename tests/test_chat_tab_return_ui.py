"""Returning to an already-loaded chat paints it at once (gh #247).

Expected values, written before running:

1. A seeded chat with 120 bubbles loads; every later visit to it in the same
   page has its events in state.events already.
2. Chat -> Approvals -> Chat with the page's /api/chats/<id>/events requests
   held for 1500 ms: all 120 bubbles are back in under 500 ms, because the
   cached transcript is painted before the gap-fill answers. On base
   32d1fe9 drawChat awaits /events and /queued before it paints, so the
   chat is empty for the whole 1500 ms: FAIL on base, PASS after the fix.
3. With no delay, 5 runs of the same return: median and worst time to all
   120 bubbles are printed (the ticket's loopback target is under 40 ms;
   base measured 97 ms median by gemini-neon). Printed, not gated, because
   absolute timings depend on host load.
4. A reader scrolled to the middle comes back to the same scrollTop (within
   2 px), both right after the paint and after the gap-fill has answered,
   when nothing new arrived. The bubble count stays 120 (no duplicates).
5. An assistant message stored while the reader is away appears exactly
   once after the return, and the view jumps to the bottom (the existing
   "new events while away" rule).
6. No .skeleton is ever painted during the return; no page errors.
Run at 1280x800 light and dark and 375x812. Script-style PASS/FAIL.
"""
from __future__ import annotations

import statistics
import sys

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
N = 120
ADDED = [0]  # AWAY-NEW messages earlier runs stored in the shared chat

INIT = r"""
(() => {
  window.__delayEvents = 0; window.__evPending = 0;
  const real = window.fetch.bind(window);
  window.fetch = async (url, opts) => {
    const u = String(url && url.url || url);
    if (/\/api\/chats\/\d+\/events/.test(u)) {
      window.__evPending += 1;
      try {
        if (window.__delayEvents) await new Promise((r) => setTimeout(r, window.__delayEvents));
        return await real(url, opts);
      } finally { window.__evPending -= 1; }
    }
    return real(url, opts);
  };
})();
"""

# Click Chat and time until all N bubbles are painted, noting any skeleton.
RETURN_JS = r"""(n) => new Promise((res) => {
  const t0 = performance.now(); let sk = false;
  document.querySelector('.tab[data-tab=chat]').click();
  const tick = () => {
    if (document.querySelector('.skeleton')) sk = true;
    const c = document.querySelectorAll('.chat__inner .bubble').length;
    if (c >= n) res({ ms: performance.now() - t0, sk, c });
    else if (performance.now() - t0 > 10000) res({ ms: null, sk, c });
    else requestAnimationFrame(tick);
  };
  tick();
})"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:300]}")


def seed(store, uid, anchor):
    for i in range(N // 2):
        store.events_append(anchor, "user_message", {"text": f"Question {i} for the return test."})
        store.events_append(anchor, "assistant_message", {"text": f"Answer {i}: a line of history."})
    store.claim_greeting(uid)


def to_approvals(page):
    page.click(".tab[data-tab=approvals]")
    page.wait_for_function("() => !document.querySelector('.chat__inner')", timeout=8000)


def settle(page):
    page.wait_for_function("() => window.__evPending === 0", timeout=10000)
    page.wait_for_timeout(300)


def run(browser, env, w, h, dark, timing):
    theme = "dark" if dark else "light"
    label = f"{w}x{h} {theme}"
    ctx = browser.new_context(viewport={"width": w, "height": h}, bypass_csp=True,
                              service_workers="block", color_scheme=theme)
    ctx.add_init_script(INIT)
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_function(f"() => document.querySelectorAll('.chat__inner .bubble').length >= {N}",
                           timeout=30000)
    settle(page)

    # 2: held gap-fill
    to_approvals(page)
    page.evaluate("window.__delayEvents = 1500")
    r = page.evaluate(RETURN_JS, N)
    check(f"[{label}] /events held 1500 ms: all {N} bubbles back in under 500 ms",
          r["ms"] is not None and r["ms"] < 500, r)
    check(f"[{label}] no skeleton painted on return", not r["sk"], r)
    settle(page)
    page.evaluate("window.__delayEvents = 0")

    # 3: loopback timing
    if timing:
        samples = []
        for _ in range(5):
            to_approvals(page)
            r = page.evaluate(RETURN_JS, N)
            samples.append(r["ms"])
            settle(page)
        ok = all(s is not None for s in samples)
        detail = (f"median={statistics.median(samples):.1f}ms worst={max(samples):.1f}ms "
                  f"samples={[round(s, 1) for s in samples]}") if ok else samples
        check(f"[{label}] 5 loopback returns all complete (timing printed)", ok, detail)

    # 4: scroll position kept, no duplicates
    saved = page.evaluate("""() => { const sc = document.querySelector('.content');
      sc.scrollTop = Math.floor((sc.scrollHeight - sc.clientHeight) / 2);
      sc.dispatchEvent(new Event('scroll')); return sc.scrollTop; }""")
    to_approvals(page)
    page.evaluate(RETURN_JS, N)
    page.wait_for_timeout(100)
    first = page.evaluate("document.querySelector('.content').scrollTop")
    settle(page)
    after = page.evaluate("document.querySelector('.content').scrollTop")
    count = page.locator(".chat__inner .bubble").count()
    check(f"[{label}] scroll position kept right after the paint and after the gap-fill",
          abs(first - saved) <= 2 and abs(after - saved) <= 2,
          f"saved={saved} first={first} after={after}")
    want = N + ADDED[0]
    check(f"[{label}] still exactly {want} bubbles after the gap-fill (no duplicates)",
          count == want, count)

    # 5: new message while away
    to_approvals(page)
    text = f"AWAY-NEW {label}"
    env.store.events_append(env.chat, "assistant_message", {"text": text})
    ADDED[0] += 1
    page.evaluate(RETURN_JS, N)
    page.wait_for_selector(f".bubble:has-text('{text}')", timeout=10000)
    settle(page)
    once = page.locator(f".bubble:has-text('{text}')").count()
    dist = page.evaluate("""() => { const sc = document.querySelector('.content');
      return sc.scrollHeight - sc.scrollTop - sc.clientHeight; }""")
    check(f"[{label}] a message stored while away shows once and the view is at the bottom",
          once == 1 and dist < 60, f"once={once} dist={dist}")
    check(f"[{label}] no page errors", not errors, errors[:3])
    ctx.close()


def main() -> int:
    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for w, h, dark, timing in ((1280, 800, False, True), (1280, 800, True, False),
                                       (375, 812, False, False)):
                try:
                    run(browser, env, w, h, dark, timing)
                except Exception as e:  # keep going; record the failure
                    check(f"run [{w}x{h} {'dark' if dark else 'light'}] completed", False,
                          str(e).splitlines()[0])
            browser.close()
    finally:
        env.stop()
    failed = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
