"""Regression test for #114: a message sent while the chat history request
is slow stays visible continuously (as a pending row, then its bubble) on
desktop and mobile, is painted exactly once, and keeps its order.

Before the fix, the server echo retired the local pending row even though
the delayed /events history had not painted the bubble yet, so the sent
message disappeared for seconds (history delayed 3 s: base first visible
~2.9 s, after the history response; fixed: pending row from ~0.03 s and
the bubble at history completion, same frame).
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.journey_kit import Env  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), str(detail)[:300]))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:300]}", flush=True)


INIT_DELAY = """
window.__TB_DELAY_RE = null;
window.__TB_DELAY_MS = 0;
(() => {
  const orig = window.fetch;
  window.fetch = async (u, o) => {
    const url = String((u && u.url) || u);
    if (window.__TB_DELAY_RE && new RegExp(window.__TB_DELAY_RE).test(url)) {
      await new Promise((r) => setTimeout(r, window.__TB_DELAY_MS));
    }
    return orig(u, o);
  };
})();
"""

STATE = """(msg) => {
  const inner = document.querySelector('.chat__inner');
  const bubbles = inner ? [...inner.querySelectorAll('.bubble--user')] : [];
  const rows = inner ? [...inner.querySelectorAll('.queued-row')] : [];
  return {
    bub: bubbles.filter((b) => b.textContent.includes(msg)).length,
    allBubbles: bubbles.map((b) => b.textContent.trim()),
    row: rows.filter((r) => r.textContent.includes(msg)).map((r) => r.className),
    draft: document.querySelector('.composer__ta')?.value ?? null,
  };
}"""


def seed(store, uid, main_chat):
    store.events_append(main_chat, "user_message", {"text": "prior question"})
    store.events_append(main_chat, "assistant_message", {"text": "prior answer"})


def run_case(p, env, name, size, delay_ms):
    b = p.chromium.launch()
    c = b.new_context(viewport=size, service_workers="block", bypass_csp=True)
    c.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                    "url": env.base}])
    pg = c.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.add_init_script(
        INIT_DELAY
        + ("window.__TB_DELAY_RE = '/events'; window.__TB_DELAY_MS = %d;" % delay_ms
           if delay_ms else "window.__TB_DELAY_RE = null; window.__TB_DELAY_MS = 0;"))
    pg.goto(env.base, wait_until="domcontentloaded")
    pg.wait_for_selector(".composer__ta", timeout=60000)
    msg = "msg-" + name.replace(" ", "_")
    pg.fill(".composer__ta", msg)
    t0 = time.time()
    pg.press(".composer__ta", "Enter")
    first_vis = None
    first_bub = None
    last_vis = None
    max_gap = 0.0
    final = None
    while time.time() - t0 < (delay_ms / 1000.0 + 5.0):
        now = time.time() - t0
        s = pg.evaluate(STATE, msg)
        if s["bub"] or s["row"]:
            if first_vis is None:
                first_vis = round(now, 3)
            if last_vis is not None:
                max_gap = max(max_gap, now - last_vis)
            last_vis = now
        elif first_vis is not None and first_bub is None and last_vis is not None:
            max_gap = max(max_gap, now - last_vis)
        if s["bub"] and first_bub is None:
            first_bub = round(now, 3)
        final = s
        if first_bub is not None and now >= first_bub + 0.8:
            break
        pg.wait_for_timeout(40)
    pg.wait_for_timeout(200)
    final = pg.evaluate(STATE, msg)
    allb = final["allBubbles"]
    i_prior = next((i for i, t in enumerate(allb) if "prior question" in t), -1)
    i_msg = next((i for i, t in enumerate(allb) if msg in t), -1)
    order_ok = 0 <= i_prior < i_msg
    continuous = bool(first_vis is not None and first_vis <= 1.0
                      and max_gap <= 0.5
                      and final["bub"] == 1 and not final["row"] and not errs)
    check(f"#114 {name}: sent message stays visible continuously while "
          f"/events is delayed {delay_ms} ms, painted once, order unchanged",
          continuous and order_ok,
          f"first_vis={first_vis} first_bub={first_bub} "
          f"max_gap={round(max_gap, 3)} final_bub={final['bub']} "
          f"final_rows={len(final['row'])} order_ok={order_ok} errs={errs[:1]}")
    b.close()


def main() -> int:
    env = Env(seed=seed, steps=[{"role": "assistant", "content": "ok."}],
              email="j114@e.dev").start()
    try:
        with sync_playwright() as p:
            run_case(p, env, "d plain", {"width": 1280, "height": 800}, 0)
            run_case(p, env, "d events3s", {"width": 1280, "height": 800}, 3000)
            run_case(p, env, "m plain", {"width": 375, "height": 812}, 0)
            run_case(p, env, "m events3s", {"width": 375, "height": 812}, 3000)
    finally:
        env.stop()
    return 0 if RESULTS and all(ok for _, ok, _ in RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
