"""Short text buttons meet the 44px mobile touch floor (Ideas agent "Do").

Expected values, written before running:

1. At 375x812 light/dark and 320x568 light, the agent-suggestion "Do"
   button (`button[data-action="do"]`) is at least 44x44 CSS px and every
   visible `.btn` in the Ideas content is at least 44x44; the action row
   (Do / Snooze (Later) / Dismiss (Never)) stays inside the viewport and
   neither the card nor the document scrolls horizontally.
2. Clicking Do opens the "Make it real" modal (role=dialog, aria-modal,
   aria-label "Make it real") and Escape closes it, with no page errors.
3. Desktop 1280x800 keeps the pre-fix sizing: Do stays narrower than 44px
   (its original shrink-to-fit width) and the action row shows the same
   three buttons in the same order, with no overflow.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None

AGENT_IDEA = "Agent suggestion one"
USER_IDEA = "User idea one"

BOX_JS = r"""() => {
  const vis = (e) => {
    const cs = getComputedStyle(e);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const box = (e) => {
    const r = e.getBoundingClientRect();
    return {w: +r.width.toFixed(2), h: +r.height.toFixed(2),
      l: +r.left.toFixed(2), r: +r.right.toFixed(2),
      action: e.dataset.action || null,
      text: (e.textContent || '').trim().slice(0, 30)};
  };
  const doBtn = document.querySelector("button[data-action='do']");
  const buttons = [...document.querySelectorAll(".content .btn")].filter(vis).map(box);
  const row = doBtn ? doBtn.closest('.idea-actions') : null;
  const rr = row ? row.getBoundingClientRect() : null;
  const card = doBtn ? doBtn.closest('.card') : null;
  const cr = card ? card.getBoundingClientRect() : null;
  return {
    do: doBtn && vis(doBtn) ? box(doBtn) : null,
    buttons,
    rowButtons: row ? [...row.querySelectorAll('.btn')].map(box) : [],
    rowInViewport: !!(rr && rr.left >= -0.5 && rr.right <= innerWidth + 0.5),
    cardClipped: !!(card && card.scrollWidth > card.clientWidth + 1),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    vw: innerWidth,
  };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:260]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.idea_add(uid, AGENT_IDEA, "Try a compact local model", source="agent")
    store.idea_add(uid, USER_IDEA, "Automate the weekly checklist", source="user")
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def run_combo(browser, env, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    mobile = width <= 767
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=mobile, bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    if mobile:
        page.locator(".tab[data-tab='ideas']").click()
    else:
        page.evaluate("nav('ideas')")
    page.wait_for_selector("button[data-action='do']", timeout=15000)
    page.wait_for_timeout(500)

    st = page.evaluate(BOX_JS)
    if mobile:
        check(f"1. [{label}] Do button is at least 44x44",
              st["do"] is not None and st["do"]["w"] >= 44 and st["do"]["h"] >= 44,
              st["do"])
        bad = [b for b in st["buttons"] if b["w"] < 44 or b["h"] < 44]
        check(f"1. [{label}] every visible Ideas .btn is at least 44x44",
              bool(st["buttons"]) and not bad, bad[:6] or st["buttons"][:6])
        check(f"1. [{label}] action row stays inside the viewport",
              st["rowInViewport"]
              and all(b["l"] >= -0.5 and b["r"] <= st["vw"] + 0.5 for b in st["rowButtons"]),
              {"row": st["rowButtons"], "vw": st["vw"]})
        check(f"1. [{label}] card is not horizontally clipped",
              not st["cardClipped"], st["cardClipped"])
    else:
        check(f"3. [{label}] desktop Do keeps its shrink-to-fit width below 44px",
              st["do"] is not None and 30 <= st["do"]["w"] < 44 and st["do"]["h"] < 44,
              st["do"])
        labels = [b["text"] for b in st["rowButtons"]]
        check(f"3. [{label}] desktop action row keeps the same buttons in order",
              labels == ["Do", "Snooze (Later)", "Dismiss (Never)"], labels)
    check(f"1. [{label}] no document horizontal overflow",
          st["overflow"] <= 0, st["overflow"])
    shot(page, "ideas-buttons", width, dark)

    # 2. Do still opens Make it real; Escape closes it.
    page.locator("button[data-action='do']").click()
    page.wait_for_selector(".modal__card", timeout=8000)
    modal = page.locator(".modal__card")
    check(f"2. [{label}] click Do opens the Make it real dialog",
          modal.get_attribute("role") == "dialog"
          and modal.get_attribute("aria-modal") == "true"
          and modal.get_attribute("aria-label") == "Make it real")
    shot(page, "ideas-make-real", width, dark)
    page.keyboard.press("Escape")
    page.wait_for_selector(".modal__card", state="detached", timeout=5000)
    page.wait_for_timeout(150)
    check(f"2. [{label}] Escape closes the dialog", page.locator(".modal__card").count() == 0)
    check(f"4. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((375, 812, False), (375, 812, True),
                                (320, 568, False), (1280, 800, False)):
        env = Env(seed=seed).start()
        try:
            run_combo(browser, env, width, height, dark)
        finally:
            env.stop()
    browser.close()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
