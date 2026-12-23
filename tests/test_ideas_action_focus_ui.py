"""Ideas card actions that remove a card keep keyboard focus in Ideas.

Expected values, written before running:

1. Agent suggestion Snooze (Later) and Dismiss (Never): activating via
   keyboard removes the card and leaves document.activeElement off BODY on
   a visible control: the adjacent remaining agent card's same action
   button (next if present, else previous), or the Ideas "Idea title"
   input when no agent cards remain.
2. User idea Delete via the confirm dialog removes the card and focuses
   the adjacent remaining user idea's Delete button, or the "Idea title"
   input when that was the last user idea; Cancel changes nothing.
3. Snoozed cards: Unsnooze (restore) and Dismiss (Never) move focus to the
   adjacent snoozed card's same action button, or the "Idea title" input
   when none remain; the focused target is visible in the viewport.
4. A failed action request (simulated 500) rolls the optimistic removal
   back, reinserts the card, and returns focus to its original action
   button instead of BODY.
5. No page errors and no horizontal overflow at 375x812 light/dark and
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

AGENTS = [f"Agent idea {n}" for n in range(1, 7)]
USERS = ["User idea A", "User idea B"]
SNOOZED = ["Snoozed idea A", "Snoozed idea B"]

STATE_JS = r"""() => {
  const a = document.activeElement;
  const card = a && a.closest ? a.closest('.card') : null;
  const title = card ? card.querySelector('.card__title') : null;
  const r = a ? a.getBoundingClientRect() : null;
  return {
    body: a === document.body,
    tag: a ? a.tagName : null,
    cls: a && typeof a.className === 'string' ? a.className : '',
    action: a && a.dataset ? (a.dataset.action || null) : null,
    label: a ? (a.getAttribute('aria-label') || a.textContent || '').trim().slice(0, 30) : '',
    cardTitle: title ? title.textContent.trim() : null,
    inputFocused: !!(a && a.matches && a.matches('input[aria-label="Idea title"]')),
    visible: !!(r && r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0
      && r.top < innerHeight && r.left < innerWidth),
    hasDialog: !!document.querySelector('.overlay [role="dialog"]'),
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""

TITLES_JS = r"""action => {
  const cards = [...document.querySelectorAll('.card')];
  return cards.filter(c => c.querySelector(`button[data-action="${action}"]`))
    .map(c => c.querySelector('.card__title').textContent.trim());
}"""

NEIGHBOR_JS = r"""([title, action]) => {
  const card = [...document.querySelectorAll('.card')].find(c =>
    c.querySelector('.card__title') && c.querySelector('.card__title').textContent.trim() === title);
  if (!card) return { neighbor: null, hasAction: false };
  const grid = card.parentElement;
  const cards = [...grid.children].filter(e => e.classList && e.classList.contains('card'));
  const i = cards.indexOf(card);
  const nb = cards[i + 1] || cards[i - 1] || null;
  return {
    neighbor: nb ? nb.querySelector('.card__title').textContent.trim() : null,
    hasAction: !!(nb && nb.querySelector(`button[data-action="${action}"]`)),
  };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:280]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    for title in AGENTS:
        store.idea_add(uid, title, "Try a compact local model", source="agent")
    for title in USERS:
        store.idea_add(uid, title, "Automate the weekly checklist", source="user")
    for title in SNOOZED:
        sid = store.idea_add(uid, title, "Revisit later", source="agent")
        store.idea_set_state(uid, sid, "snoozed")
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def card(page, title):
    return page.locator(".card").filter(
        has=page.locator(f".card__title:text-is('{title}')")).first


def wait_title(page, title, present=True, timeout=6000):
    page.wait_for_function(
        """([title, present]) => {
          const has = [...document.querySelectorAll('.card .card__title')]
            .some(e => e.textContent.trim() === title);
          return present ? has : !has;
        }""", arg=[title, present], timeout=timeout)


def activate(page, title, action):
    btn = card(page, title).locator(f"button[data-action='{action}']")
    btn.scroll_into_view_if_needed()
    page.wait_for_timeout(120)
    btn.focus()
    page.keyboard.press("Enter")


def expect_focus(page, label, action, neighbor, prefix):
    st = page.evaluate(STATE_JS)
    if neighbor is not None:
        ok = (not st["body"] and st["visible"] and st["action"] == action
              and st["cardTitle"] == neighbor)
        want = f"{neighbor} {action}"
    else:
        ok = (not st["body"] and st["visible"] and st["inputFocused"]
              and st["label"] == "Idea title")
        want = 'input "Idea title"'
    check(prefix, ok, {"body": st["body"], "visible": st["visible"],
                       "action": st["action"], "card": st["cardTitle"],
                       "input": st["inputFocused"], "label": st["label"], "want": want})
    return st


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
    page.locator(".tab[data-tab='ideas']").click()
    page.wait_for_selector(".card__title", timeout=15000)
    page.wait_for_timeout(500)

    # 3. Snoozed section: Unsnooze neighbor then Dismiss fallback input.
    titles = page.evaluate(TITLES_JS, "unsnooze")
    check(f"3. [{label}] two seeded snoozed cards are visible", len(titles) == 2, titles)
    while titles:
        title = titles[0]
        has_neighbor = page.evaluate(NEIGHBOR_JS, [title, "unsnooze"])["neighbor"] is not None
        if has_neighbor:
            nb = page.evaluate(NEIGHBOR_JS, [title, "unsnooze"])
            activate(page, title, "unsnooze")
            wait_title(page, title, present=False)
            expect_focus(page, label, "unsnooze",
                         nb["neighbor"] if nb["hasAction"] else None,
                         f"3. [{label}] Unsnooze focuses the adjacent snoozed card")
        else:
            nb = page.evaluate(NEIGHBOR_JS, [title, "dismiss"])
            activate(page, title, "dismiss")
            wait_title(page, title, present=False)
            expect_focus(page, label, "dismiss",
                         nb["neighbor"] if nb["hasAction"] else None,
                         f"3. [{label}] dismissing the last snoozed card falls back to Idea title input")
        titles = page.evaluate(TITLES_JS, "unsnooze")
        if titles and not has_neighbor:
            check(f"3. [{label}] snoozed list unexpectedly still has cards", False, titles)
            break
    shot(page, "after-snoozed", width, dark)

    # 4. Simulated 500: optimistic removal rolls back and focus returns to
    # the card's own action button, not BODY.
    victim = page.evaluate(TITLES_JS, "snooze")[0]
    failed = {"once": False}

    def fail_once(route, request):
        if request.method == "POST" and not failed["once"]:
            failed["once"] = True
            route.fulfill(status=500, content_type="application/json",
                          body='{"detail":"simulated failure"}')
        else:
            route.continue_()

    page.route("**/api/ideas/*", fail_once)
    page.evaluate("""title => {
      const card = [...document.querySelectorAll('.card')].find(c =>
        c.querySelector('.card__title').textContent.trim() === title);
      window.__removedOptimistically = false;
      const obs = new MutationObserver(() => {
        if (!card.isConnected) { window.__removedOptimistically = true; obs.disconnect(); }
      });
      obs.observe(card.parentElement, { childList: true });
    }""", victim)
    activate(page, victim, "snooze")
    page.wait_for_selector("#toasts .toast--error", timeout=5000)
    wait_title(page, victim, present=True, timeout=6000)
    page.wait_for_timeout(300)
    st = page.evaluate(STATE_JS)
    check(f"4. [{label}] failed Snooze rolls back after an optimistic removal",
          page.evaluate("window.__removedOptimistically") is True,
          page.evaluate("window.__removedOptimistically"))
    check(f"4. [{label}] failed Snooze focuses its own action button",
          not st["body"] and st["visible"] and st["action"] == "snooze"
          and st["cardTitle"] == victim,
          {"body": st["body"], "action": st["action"], "card": st["cardTitle"], "want": victim})
    page.unroute("**/api/ideas/*", fail_once)
    page.locator("#toasts .toast--error").click()
    page.wait_for_timeout(200)

    # 1a. Agent Snooze: focus moves to the adjacent card's Snooze button.
    title = page.evaluate(TITLES_JS, "snooze")[0]
    nb = page.evaluate(NEIGHBOR_JS, [title, "snooze"])
    check(f"1. [{label}] fixture has an adjacent agent card", nb["neighbor"] is not None, nb)
    activate(page, title, "snooze")
    wait_title(page, title, present=False)
    expect_focus(page, label, "snooze", nb["neighbor"] if nb["hasAction"] else None,
                 f"1. [{label}] Snooze moves focus off BODY to the adjacent Snooze button")
    shot(page, "after-snooze", width, dark)

    if dark:
        # 1b. Continue Snoozing to the last agent card: fallback input.
        last_neighbor = None
        while True:
            titles = page.evaluate(TITLES_JS, "snooze")
            if not titles:
                break
            title = titles[0]
            nb = page.evaluate(NEIGHBOR_JS, [title, "snooze"])
            activate(page, title, "snooze")
            wait_title(page, title, present=False)
            last_neighbor = nb
            st = expect_focus(page, label, "snooze",
                              nb["neighbor"] if nb["hasAction"] else None,
                              f"1. [{label}] Snooze chain focus for {title}")
            if not titles[1:]:
                break
        check(f"1. [{label}] last Snooze falls back to the Idea title input",
              last_neighbor is not None and last_neighbor["neighbor"] is None
              and st["body"] is False and st["inputFocused"] is True,
              {"neighbor": last_neighbor, "input": st["inputFocused"]})
    else:
        # 1c. Agent Dismiss: adjacent Dismiss button, then input fallback
        # when the last card is dismissed.
        last_neighbor = None
        while True:
            titles = page.evaluate(TITLES_JS, "dismiss")
            if not titles:
                break
            title = titles[0]
            nb = page.evaluate(NEIGHBOR_JS, [title, "dismiss"])
            activate(page, title, "dismiss")
            wait_title(page, title, present=False)
            last_neighbor = nb
            st = expect_focus(page, label, "dismiss",
                              nb["neighbor"] if nb["hasAction"] else None,
                              f"1. [{label}] Dismiss chain focus for {title}")
            if not titles[1:]:
                break
        check(f"1. [{label}] last Dismiss falls back to the Idea title input",
              last_neighbor is not None and last_neighbor["neighbor"] is None
              and st["body"] is False and st["inputFocused"] is True,
              {"neighbor": last_neighbor, "input": st["inputFocused"]})

    # 2. User idea Delete through the confirm dialog (keyboard).
    while True:
        titles = page.evaluate(TITLES_JS, "delete")
        if not titles:
            break
        title = titles[0]
        nb = page.evaluate(NEIGHBOR_JS, [title, "delete"])
        activate(page, title, "delete")
        page.wait_for_selector('.overlay [role="dialog"]', timeout=4000)
        st = page.evaluate(STATE_JS)
        check(f"2. [{label}] Delete opens the confirm dialog", st["hasDialog"], st["label"])
        page.keyboard.press("Tab")
        st = page.evaluate(STATE_JS)
        check(f"2. [{label}] Tab reaches the dialog Delete button",
              st["label"] == "Delete", st["label"])
        page.keyboard.press("Enter")
        wait_title(page, title, present=False)
        expect_focus(page, label, "delete",
                     nb["neighbor"] if nb["hasAction"] else None,
                     f"2. [{label}] deleting {title} focuses neighbor Delete or Idea title input")
    # Reload and add a fresh user idea to verify Cancel keeps it intact and
    # returns focus to its Delete trigger (the server keeps the deleted ones
    # gone and the snoozed cards intact).
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".tab[data-tab='ideas']", timeout=30000)
    page.locator(".tab[data-tab='ideas']").click()
    page.wait_for_selector(".card__title", timeout=15000)
    page.wait_for_timeout(500)
    # Seed a user idea through the form for the Cancel path.
    page.locator('input[aria-label="Idea title"]').fill("Cancel idea")
    page.locator('input[aria-label="Idea details (optional)"]').fill("keep me")
    page.locator('.create-row button', has_text="Add").click()
    page.wait_for_selector(".card__title:text-is('Cancel idea')", timeout=6000)
    page.wait_for_timeout(200)
    activate(page, "Cancel idea", "delete")
    page.wait_for_selector('.overlay [role="dialog"]', timeout=4000)
    page.keyboard.press("Escape")
    page.wait_for_selector('.overlay [role="dialog"]', state="detached", timeout=4000)
    page.wait_for_timeout(200)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] Cancel keeps the idea and returns focus to its Delete button",
          page.locator(".card__title:text-is('Cancel idea')").count() == 1
          and not st["body"] and st["action"] == "delete" and st["cardTitle"] == "Cancel idea",
          {"body": st["body"], "action": st["action"], "card": st["cardTitle"]})
    # The seeded user cards are gone after the delete loop + same server;
    # the only open agent cards are those not removed in this combo (dark
    # slept all; light/desktop dismissed all), and the Cancel idea remains.

    check(f"5. [{label}] no document horizontal overflow",
          page.evaluate(STATE_JS)["overflow"] <= 0, page.evaluate(STATE_JS)["overflow"])
    check(f"5. [{label}] no page errors", not errors, errors[:3])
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
