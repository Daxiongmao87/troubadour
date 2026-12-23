"""Inline chat approval cards keep keyboard focus after a decision.

Expected values, written before running:

1. Keyboard Deny / Allow / Allow always on pending inline Main Chat
   approval cards paints the matching chip (`denied`/`allowed`/`always
   allowed` with chip--deny/chip--allow/chip--always), removes the
   action buttons, and leaves activeElement off BODY on the decided
   `.approval` card itself (tabIndex=-1, visible) at 375x812 light/dark
   and 1280x800 light/dark.
2. A simulated 500 rolls the optimistic chip back to the pending
   Deny/Allow/Allow always buttons, shows an error toast, and returns
   focus to the original clicked button inside the same card.
3. Request payloads still carry deny / allow_once / always; no page
   errors or horizontal overflow.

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

CARDS = [
    ("Inline deny", "shell", "write", {"cmd": "ls"}, "Check inline deny"),
    ("Inline allow", "shell", "write", {"cmd": "pwd"}, "Check inline allow"),
    ("Inline always", "shell", "write", {"cmd": "whoami"}, "Check inline always"),
    ("Inline failure", "shell", "write", {"cmd": "date"}, "Check inline failure"),
    ("Inline delayed", "shell", "write", {"cmd": "true"}, "Check delayed failure"),
]


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:300]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Please review these requests."})
    store.claim_greeting(uid)


def seed_post_boot(env):
    """Pending approvals created after boot survive the startup sweep."""
    for purpose, tool, cls, args, text in CARDS:
        aid = env.store.approvals_create(env.uid, env.chat, tool, cls, args, purpose)
        env.store.events_append(env.chat, "approval_request", {
            "approval_id": aid, "tool": tool, "class": cls,
            "args": args, "purpose": purpose})


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


STATE_JS = r"""() => {
  const a = document.activeElement;
  const r = a ? a.getBoundingClientRect() : null;
  const card = a && a.closest ? a.closest('.approval') : null;
  const purposeEl = card ? card.querySelector('.approval__purpose') : null;
  return {
    body: a === document.body,
    tag: a ? a.tagName : null,
    text: a ? (a.getAttribute('aria-label') || a.textContent || '').trim().slice(0, 40) : null,
    cls: a && typeof a.className === 'string' ? a.className : '',
    tabIndex: a ? a.tabIndex : null,
    visible: !!(r && r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0
      && r.top < innerHeight && r.left < innerWidth),
    unobscured: !!(r && a.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2))),
    inApproval: !!card,
    purpose: purposeEl ? purposeEl.textContent.trim() : null,
    cards: [...document.querySelectorAll('.approval')].map((c) => ({
      purpose: ((c.querySelector('.approval__purpose') || {}).textContent || '').trim(),
      buttons: [...c.querySelectorAll('.approval__actions button')].map((b) => b.textContent.trim()),
      chips: [...c.querySelectorAll('.approval__actions .chip')].map((ch) => ({
        text: ch.textContent.trim(), cls: ch.className,
      })),
    })),
    errorToasts: document.querySelectorAll('#toasts .toast--error').length,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""


def card(page, purpose):
    return page.locator(".approval").filter(
        has=page.locator(f".approval__purpose:text-is('{purpose}')")).first


def wait_card(page, purpose, chip_text, chip_cls):
    page.wait_for_function(
        """([p, text, cls]) => {
          const c = [...document.querySelectorAll('.approval')].find(c =>
            ((c.querySelector('.approval__purpose') || {}).textContent || '').trim() === p);
          if (!c) return false;
          const ch = c.querySelector('.approval__actions .chip');
          return !!(ch && ch.textContent.trim() === text
            && ch.className.split(/\\s+/).includes(cls)
            && !c.querySelector('.approval__actions button'));
        }""", arg=[purpose, chip_text, chip_cls], timeout=6000)
    page.wait_for_timeout(280)


def press_button(page, loc):
    loc.scroll_into_view_if_needed()
    loc.focus()
    page.keyboard.press("Enter")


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
    sent = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: sent.append((r.url, r.post_data))
            if "/api/approvals/" in r.url and r.method == "POST" else None)
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".approval", timeout=30000)
    page.wait_for_timeout(500)

    st0 = page.evaluate(STATE_JS)
    ok0 = (len(st0["cards"]) >= 4 and all(c["buttons"] == ["Deny", "Allow", "Allow always"]
                                          and c["chips"] == [] for c in st0["cards"][:4]))
    check(f"0. [{label}] four pending inline approval cards with three buttons each",
          ok0, st0["cards"])

    # 1. Deny -> chip--deny, focus stays on that approval card.
    press_button(page, card(page, "Inline deny").locator("button:text-is('Deny')"))
    wait_card(page, "Inline deny", "denied", "chip--deny")
    st = page.evaluate(STATE_JS)
    denied = next(c for c in st["cards"] if c["purpose"] == "Inline deny")
    check(f"1. [{label}] Deny paints denied/chip--deny and focuses the decided card",
          denied["buttons"] == [] and not st["body"] and st["inApproval"]
          and st["purpose"] == "Inline deny" and st["visible"]
          and st["tag"] == "DIV" and st["tabIndex"] == -1, st)

    # 2. Allow -> chip--allow, focus on the decided card.
    press_button(page, card(page, "Inline allow").locator("button:text-is('Allow')"))
    wait_card(page, "Inline allow", "allowed", "chip--allow")
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] Allow paints allowed/chip--allow and focuses the decided card",
          not st["body"] and st["inApproval"] and st["purpose"] == "Inline allow"
          and st["visible"] and st["tag"] == "DIV" and st["tabIndex"] == -1, st)

    # 3. Allow always -> chip--always, focus on the decided card.
    press_button(page, card(page, "Inline always").locator("button:text-is('Allow always')"))
    wait_card(page, "Inline always", "always allowed", "chip--always")
    st = page.evaluate(STATE_JS)
    check(f"3. [{label}] Allow always paints always allowed/chip--always and focuses card",
          not st["body"] and st["inApproval"] and st["purpose"] == "Inline always"
          and st["visible"] and st["tag"] == "DIV" and st["tabIndex"] == -1, st)
    shot(page, "inline-approval-decided", width, dark)

    # 4. Simulated 500: optimistic chip rolls back to buttons, focus returns
    #    to the clicked Deny button, error toast shows.
    failed = {"once": False}

    def fail_decision(route):
        if not failed["once"]:
            failed["once"] = True
            route.fulfill(status=500, content_type="application/json",
                          body='{"detail":"simulated decision failure"}')
        else:
            route.continue_()

    page.route("**/api/approvals/*", fail_decision)
    fail_deny = card(page, "Inline failure").locator("button:text-is('Deny')")
    press_button(page, fail_deny)
    page.wait_for_function(
        """() => {
          const c = [...document.querySelectorAll('.approval')].find(c =>
            ((c.querySelector('.approval__purpose') || {}).textContent || '').trim() === 'Inline failure');
          return !!(c && c.querySelectorAll('.approval__actions button').length === 3
            && document.querySelectorAll('#toasts .toast--error').length > 0);
        }""", timeout=6000)
    page.wait_for_timeout(300)
    st = page.evaluate(STATE_JS)
    failed_card = next(c for c in st["cards"] if c["purpose"] == "Inline failure")
    unroute_ok = True
    page.unroute("**/api/approvals/*", fail_decision)
    check(f"4. [{label}] failed decision restores pending buttons, toast, and Deny button focus",
          failed["once"] and failed_card["buttons"] == ["Deny", "Allow", "Allow always"]
          and failed_card["chips"] == [] and st["errorToasts"] > 0
          and not st["body"] and st["inApproval"] and st["purpose"] == "Inline failure"
          and st["tag"] == "BUTTON" and st["text"] == "Deny" and st["visible"] and st["unobscured"],
          st)
    shot(page, "inline-approval-rollback", width, dark)

    # A late failure must not take focus back after the user moves on.
    page.evaluate("""() => { const original = window.fetch;
      window.fetch = (url, options) => String(url).includes('/api/approvals/')
        && options?.method === 'POST' ? new Promise(resolve => {
          window.finishFailure = () => resolve(new Response(JSON.stringify({detail:'delayed failure'}),
            {status:500, headers:{'Content-Type':'application/json'}}));
        }) : original(url, options);
    }""")
    press_button(page, card(page, "Inline delayed").locator("button:text-is('Deny')"))
    page.wait_for_function("() => typeof window.finishFailure === 'function'")
    page.locator('.composer__ta').focus()
    page.evaluate('() => window.finishFailure()')
    page.wait_for_function("""() => [...document.querySelectorAll('.approval')].some(c =>
      c.querySelector('.approval__purpose')?.textContent.trim() === 'Inline delayed'
      && c.querySelectorAll('.approval__actions button').length === 3)""")
    check(f"4b. [{label}] delayed failure preserves focus moved to composer",
          page.locator('.composer__ta').evaluate('(el) => document.activeElement === el'))

    # 5. Request bodies preserved and no page errors / overflow.
    decisions = []
    for url, data in sent:
        try:
            import json
            body = json.loads(data or "{}")
            decisions.append(body.get("decision"))
        except Exception:
            decisions.append(None)
    check(f"5. [{label}] decision request bodies are deny, allow_once, always, deny",
          decisions == ["deny", "allow_once", "always", "deny"], decisions)
    check(f"5. [{label}] no page errors", not errors, errors[:3])
    check(f"5. [{label}] no horizontal overflow", st["overflow"] <= 0, st["overflow"])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((375, 812, False), (375, 812, True),
                                (1280, 800, False), (1280, 800, True)):
        env = Env(seed=seed).start()
        try:
            seed_post_boot(env)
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
