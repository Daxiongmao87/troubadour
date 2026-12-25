"""Optimistic Ideas removals reconcile empty states like a reload.

Expected values, written before running:

1. Dismissing the last open agent suggestion shows the Suggestions
   empty-state text immediately (same string as reload); Unsnoozing the
   last snoozed card removes the whole Snoozed section/heading; deleting
   the last user idea shows the Your ideas empty-state text. Focus stays
   off BODY on the Idea title input fallback.
2. After those removals the view has zero `.card`, exactly the two
   expected `.empty--section` placeholders (no duplicates) and no
   "Snoozed" heading, and a reload produces the same DOM state/copy.
3. A simulated 500 on the last card in each group (agent Dismiss, snoozed
   Unsnooze, user Delete) rolls back the card at its original position,
   removes any optimistic placeholder, reattaches the Snoozed section,
   shows an error toast and returns focus to the card's original action
   button.
4. No page errors or horizontal overflow at 375x812 light/dark and
   1280x800 light.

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

AGENT_EMPTY = "No suggestions right now. Your agent adds one when it spots something worth doing."
USER_EMPTY = "No ideas yet — add one above and your agent can help you act on it."


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:280]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    store.idea_add(uid, "Agent open", "Open", source="agent")
    sid = store.idea_add(uid, "Agent snoozed", "Snoozed", source="agent")
    store.idea_set_state(uid, sid, "snoozed")
    store.idea_add(uid, "User only", "User", source="user")
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


STATE_JS = r"""() => {
  const a = document.activeElement;
  const r = a ? a.getBoundingClientRect() : null;
  const row = a && a.closest ? a.closest('.card') : null;
  const title = row ? row.querySelector('.card__title') : null;
  return {
    body: a === document.body,
    tag: a ? a.tagName : null,
    text: a ? (a.getAttribute('aria-label') || a.textContent || '').trim().slice(0, 32) : null,
    visible: !!(r && r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0
      && r.top < innerHeight && r.left < innerWidth),
    cardTitle: title ? title.textContent.trim() : null,
    cards: [...document.querySelectorAll('.card__title')].map((e) => e.textContent.trim()),
    empties: [...document.querySelectorAll('.empty--section')].map((e) => e.textContent.trim()),
    headings: [...document.querySelectorAll('h2.section__title')].map((e) => e.textContent.trim()),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def card(page, title):
    return page.locator(".card").filter(
        has=page.locator(f".card__title:text-is('{title}')")).first


def goto_ideas(page, mobile):
    if mobile:
        page.locator(".tab[data-tab='ideas']").click()
    else:
        page.evaluate("() => nav('ideas')")
    page.wait_for_selector(".create-row", timeout=15000)
    page.wait_for_timeout(350)


def press_button(page, loc):
    loc.scroll_into_view_if_needed()
    loc.focus()
    page.keyboard.press("Enter")


def wait_title(page, title, present=True, timeout=5000):
    page.wait_for_function(
        "([t, want]) => [...document.querySelectorAll('.card__title')]"
        ".some(e => e.textContent.trim() === t) === want",
        arg=[title, present], timeout=timeout)
    page.wait_for_timeout(220)


def fail_once(page, method, body_substr=None):
    state = {"done": False}

    def handler(route):
        req = route.request
        data = req.post_data or ""
        if (not state["done"] and req.method == method
                and (body_substr is None or body_substr in data)):
            state["done"] = True
            route.fulfill(status=500, content_type="application/json",
                          body='{"detail":"simulated failure"}')
        else:
            route.continue_()

    page.route("**/api/ideas/*", handler)
    return lambda: page.unroute("**/api/ideas/*", handler)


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
    page.wait_for_timeout(600)
    goto_ideas(page, mobile)
    st0 = page.evaluate(STATE_JS)
    check(f"0. [{label}] seeded cards and Snoozed section render",
          sorted(st0["cards"]) == ["Agent open", "Agent snoozed", "User only"]
          and "Snoozed" in st0["headings"] and st0["empties"] == [],
          st0)

    # 1. Rollback: failed agent Dismiss on the last open card.
    unroute = fail_once(page, "POST", '"dismissed"')
    press_button(page, card(page, "Agent open").locator("button[data-action='dismiss']"))
    wait_title(page, "Agent open", True)
    page.wait_for_timeout(300)
    st = page.evaluate(STATE_JS)
    toast_n = page.locator("#toasts .toast--error").count()
    unroute()
    check(f"1. [{label}] failed Dismiss rollback removes placeholder, restores card+focus",
          "Agent open" in st["cards"] and AGENT_EMPTY not in st["empties"]
          and not st["body"] and st["cardTitle"] == "Agent open"
          and st["text"] == "Dismiss (Never)" and toast_n > 0, st)

    # 2. Rollback: failed Unsnooze on the last snoozed card reattaches section.
    unroute = fail_once(page, "POST", '"open"')
    press_button(page, card(page, "Agent snoozed").locator("button[data-action='unsnooze']"))
    wait_title(page, "Agent snoozed", True)
    page.wait_for_timeout(300)
    st = page.evaluate(STATE_JS)
    toast_n = page.locator("#toasts .toast--error").count()
    unroute()
    check(f"2. [{label}] failed Unsnooze rollback restores Snoozed section+card+focus",
          "Agent snoozed" in st["cards"] and "Snoozed" in st["headings"]
          and not st["body"] and st["cardTitle"] == "Agent snoozed"
          and st["text"] == "Unsnooze (restore)" and toast_n > 0, st)

    # 3. Rollback: failed Delete of the last user card removes placeholder.
    unroute = fail_once(page, "DELETE")
    press_button(page, card(page, "User only").locator("button[data-action='delete']"))
    page.wait_for_selector(".modal__card", timeout=4000)
    page.wait_for_timeout(180)
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    wait_title(page, "User only", True)
    page.wait_for_timeout(300)
    st = page.evaluate(STATE_JS)
    toast_n = page.locator("#toasts .toast--error").count()
    unroute()
    check(f"3. [{label}] failed Delete rollback removes placeholder, restores card+focus",
          "User only" in st["cards"] and USER_EMPTY not in st["empties"]
          and not st["body"] and st["cardTitle"] == "User only"
          and st["text"] == "Delete idea" and toast_n > 0, st)

    # 4. Dismiss last open agent suggestion -> Suggestions empty state.
    press_button(page, card(page, "Agent open").locator("button[data-action='dismiss']"))
    wait_title(page, "Agent open", False)
    st = page.evaluate(STATE_JS)
    check(f"4. [{label}] dismissing last open suggestion inserts Suggestions empty state",
          "Agent open" not in st["cards"]
          and st["empties"].count(AGENT_EMPTY) == 1
          and USER_EMPTY not in st["empties"]
          and not st["body"] and st["tag"] == "INPUT" and st["visible"], st)
    shot(page, "ideas-empty-suggestions", width, dark)

    # 5. Unsnooze last snoozed card -> Snoozed section removed entirely.
    press_button(page, card(page, "Agent snoozed").locator("button[data-action='unsnooze']"))
    wait_title(page, "Agent snoozed", False)
    st = page.evaluate(STATE_JS)
    check(f"5. [{label}] unsnoozing last snoozed card removes the Snoozed section",
          "Snoozed" not in st["headings"] and "Agent snoozed" not in st["cards"]
          and not st["body"] and st["tag"] == "INPUT" and st["visible"], st)
    shot(page, "ideas-empty-snoozed", width, dark)

    # Reload: the unsnoozed agent suggestion is back in Suggestions now.
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".header__tabs", timeout=15000)
    page.wait_for_timeout(600)
    goto_ideas(page, mobile)
    st = page.evaluate(STATE_JS)
    check(f"5. [{label}] after reload unsnoozed agent is open and Snoozed section absent",
          "Agent snoozed" in st["cards"] and "Snoozed" not in st["headings"]
          and AGENT_EMPTY not in st["empties"], st)

    # 6. Dismiss that open agent, then delete the last user idea.
    press_button(page, card(page, "Agent snoozed").locator("button[data-action='dismiss']"))
    wait_title(page, "Agent snoozed", False)
    press_button(page, card(page, "User only").locator("button[data-action='delete']"))
    page.wait_for_selector(".modal__card", timeout=4000)
    page.wait_for_timeout(180)
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    wait_title(page, "User only", False)
    st = page.evaluate(STATE_JS)
    empty_set = sorted(st["empties"])
    check(f"6. [{label}] all groups empty: zero cards, two exact placeholders, no Snoozed heading",
          st["cards"] == [] and empty_set == sorted([AGENT_EMPTY, USER_EMPTY])
          and "Snoozed" not in st["headings"]
          and not st["body"] and st["tag"] == "INPUT" and st["visible"], st)
    shot(page, "ideas-empty-all", width, dark)

    # 7. Reload gives the same DOM state and copy.
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".header__tabs", timeout=15000)
    page.wait_for_timeout(600)
    goto_ideas(page, mobile)
    st2 = page.evaluate(STATE_JS)
    check(f"7. [{label}] reload matches optimistic empty state",
          st2["cards"] == [] and sorted(st2["empties"]) == empty_set
          and "Snoozed" not in st2["headings"], st2)
    check(f"7. [{label}] no page errors", not errors, errors[:3])
    check(f"7. [{label}] no horizontal overflow", st2["overflow"] <= 0, st2["overflow"])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((375, 812, False), (375, 812, True),
                                (1280, 800, False)):
        env = Env(seed=seed).start()
        try:
            try:
                run_combo(browser, env, width, height, dark)
            except Exception as e:
                check(f"run [{width}x{height} {'dark' if dark else 'light'}] completed without error",
                      False, str(e).splitlines()[0])
        finally:
            env.stop()
    browser.close()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
