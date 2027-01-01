"""Chat rewind removal (#313) in the browser: no Edit & resend / Regenerate
controls, Up-arrow recall as a plain composer fill, and the stub for
stored (legacy) rewind events.

Each of 375x812 and 1280x800, in light and dark, gets its own server and
runs the absence + recall flow, with a second page ("device B") open on
the same chat from the start. A 1280-light legacy run seeds a stored
rewind event directly and proves the stub still renders it.

1. Idle chat: no .rwbtn and no button named "Edit & resend" or
   "Regenerate" anywhere; Copy buttons still show.
2. Up arrow on the empty composer loads the last typed message with no
   banner, no composer description, and focus in the field. Esc leaves
   the recalled text alone. Nothing happens with a draft present, during
   IME composition, with a menu open, or with a message queued.
3. Sending the recalled text is an ordinary new message: no rewind event
   is stored, the text appears once, and device B agrees.
4. No horizontal overflow and no page errors.
5. (1280 light) a stored rewind event shows one closed stub for the
   withdrawn rows, openable by keyboard, with no controls inside; a
   second device and a reload agree.
6. (1280 light) #282 follow-ups: Up recalls the last message the user
   typed past a later engine note, with its attachments in the tray; a
   withdrawn approval request in the stub has no Allow or Deny controls.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. The menu,
IME and queued cases in 2 are simulated in the page (a .menu element, a
keydown with isComposing, an entry in state.queued).
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

from agentcore.rewind import drop_rewound

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None
STUB = "replaced — side effects were not undone"
REPLY_A = "fresh reply A " + "and some more words " * 6
REPLY_B = "fresh reply B"
REPLY_SLOW = "slow reply " + "that takes a while to stream " * 24
STEPS = [{"content": REPLY_A}, {"content": REPLY_B}, {"content": REPLY_SLOW}]


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:300]}")


def seed(store, uid, chat):
    store.events_append(chat, "assistant_message", {"text": "Welcome back."})
    for i in (1, 2, 3):
        store.events_append(chat, "user_message", {"text": f"question {i}"})
        store.events_append(chat, "assistant_message", {"text": f"reply {i}"})
    store.claim_greeting(uid)


def seed_roomy(store, uid, chat):
    """The same chat with a window the flow never fills, so no compaction
    summary lands in the middle of it."""
    seed(store, uid, chat)
    store.settings_put(uid, {"context_window": 32768})


def seed_legacy(store, uid, chat):
    """A chat holding a stored rewind event from the removed controls:
    question 2 / reply 2 withdrawn, question 3 / reply 3 kept."""
    store.events_append(chat, "assistant_message", {"text": "Welcome back."})
    store.events_append(chat, "user_message", {"text": "question 1"})
    r1 = store.events_append(chat, "assistant_message", {"text": "reply 1"})["seq"]
    store.events_append(chat, "user_message", {"text": "question 2"})
    store.events_append(chat, "assistant_message", {"text": "reply 2"})
    store.events_append(chat, "rewind", {"from_seq": r1, "mode": "edit"})
    store.events_append(chat, "user_message", {"text": "question 3"})
    store.events_append(chat, "assistant_message", {"text": "reply 3"})
    store.claim_greeting(uid)
    store.settings_put(uid, {"context_window": 32768})


def seed_followups(store, uid, chat):
    """Rows the other seeds lack: an attachment-carrying message, an
    approval request that a stored rewind withdraws, and an engine note
    after the last message the user typed."""
    store.events_append(chat, "assistant_message", {"text": "Welcome back."})
    store.events_append(chat, "user_message", {"text": "typed one"})
    store.events_append(chat, "user_message", {
        "text": "typed two", "attachments": [{"id": 7, "name": "notes.txt"}]})
    store.events_append(chat, "assistant_message", {"text": "reply two"})
    store.events_append(chat, "approval_request", {
        "approval_id": 99, "tool": "shell", "args": {"cmd": "ls"}, "purpose": "list files"})
    store.events_append(chat, "approval_resolved", {"approval_id": 99, "decision": "allow"})
    store.events_append(chat, "rewind", {"from_seq": 3, "mode": "edit"})
    store.events_append(chat, "assistant_message", {"text": "reply after"})
    store.events_append(chat, "user_message", {"text": "nightly note", "source": "cron"})
    store.claim_greeting(uid)
    store.settings_put(uid, {"context_window": 32768})


MAIN_JS = r"""() => [...document.querySelectorAll(
  '.chat__inner > .bubble--user, .chat__inner > .bubble--agent')]
  .filter(b => !b.classList.contains('bubble--stream'))
  .map(b => b.querySelector('.b__body').textContent.trim())"""
STUBS_JS = r"""() => [...document.querySelectorAll('.chat__inner > .bubble--rewound > summary')]
  .map(s => s.textContent.trim())"""
FOCUS_JS = r"""() => { const a = document.activeElement; const cs = getComputedStyle(a);
  return {tag: a.tagName, cls: a.className, text: (a.textContent || '').trim().slice(0, 60),
          label: a.getAttribute('aria-label'), fv: a.matches(':focus-visible'),
          outline: cs.outlineStyle, width: cs.outlineWidth, opacity: cs.opacity,
          tab: a.tabIndex, type: a.type}; }"""


def server_view(env):
    """What the conversation holds for the model: message texts after
    the server's own drop_rewound."""
    evs = drop_rewound(env.store.events_after(env.chat, 0))
    return [e["payload"].get("text", "").strip() for e in evs
            if e["type"] in ("user_message", "assistant_message")]


def wait(page, js, arg=None, timeout=20000):
    try:
        page.wait_for_function(js, arg=arg, timeout=timeout)
        return True
    except Exception:  # noqa: BLE001 - a timeout is the False answer
        return False


def last_type(env):
    return env.store.events_after(env.chat, 0)[-1]["type"]


def wait_turn_end(env, after, timeout=30):
    """A turn outcome stored after the first ``after`` events."""
    end = time.time() + timeout
    while time.time() < end:
        evs = env.store.events_after(env.chat, 0)
        if len(evs) > after and evs[-1]["type"] in ("assistant_message", "error", "interrupted"):
            return True
        time.sleep(0.1)
    return False


def open_page(browser, env, width, height, dark):
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=(width <= 375), bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".bubble--agent", timeout=30000)
    page.wait_for_timeout(600)
    return ctx, page, errors


ROWS_JS = r"""(all) => [...document.querySelectorAll(
  '.chat__inner > .bubble--user, .chat__inner > .bubble--agent')]
  .filter(b => all.includes(Number(b.dataset.eventSeq)))
  .map(b => [Number(b.dataset.eventSeq), b.querySelector('.b__body').textContent.trim()])"""


def converged(page, env, label, where):
    """The stored user and assistant messages the main column shows, by
    seq, are exactly the ones the server's drop_rewound keeps: none
    withdrawn, none twice, and no pending row left over."""
    evs = env.store.events_after(env.chat, 0)
    msgs = ("user_message", "assistant_message")
    every = [e["seq"] for e in evs if e["type"] in msgs]
    want = [[e["seq"], e["payload"].get("text", "").strip()]
            for e in drop_rewound(evs) if e["type"] in msgs]
    ok = wait(page, f"([all, want]) => JSON.stringify(({ROWS_JS})(all)) === JSON.stringify(want)"
                    " && !document.querySelector('.queued-row')", [every, want])
    got = page.evaluate(ROWS_JS, every)
    check(f"[{label}] {where}: main column equals the server's view, no duplicates",
          ok, f"dom={[g[0] for g in got]} want={[w[0] for w in want]}"
              f" pending={page.locator('.queued-row').count()}")


def run_combo(browser, width, height, dark):
    label = f"{width}px {'dark' if dark else 'light'}"
    env = Env(seed=seed_roomy, steps=STEPS, stream_delay=0.05, chunk=6).start()
    ctxs = []
    try:
        ctx, page, errors = open_page(browser, env, width, height, dark)
        ctx_b, page_b, errors_b = open_page(browser, env, width, height, dark)
        ctxs = [ctx, ctx_b]

        def shot(name):
            if SHOTS is not None:
                SHOTS.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))

        ta = page.locator(".composer__ta")

        # 1. the controls are gone
        controls = page.evaluate(
            "() => [...document.querySelectorAll('.chat__inner button')]"
            ".filter(b => b.classList.contains('rwbtn')"
            " || /^(Regenerate|Edit & resend)/.test(b.textContent.trim())"
            " || /^(Regenerate|Edit & resend):/.test(b.getAttribute('aria-label') || ''))"
            ".map(b => b.textContent.trim())")
        check(f"1. [{label}] no Edit & resend / Regenerate controls on an idle chat",
              controls == [], controls)
        check(f"1. [{label}] Copy buttons still show",
              page.locator(".chat__inner .copybtn").count() > 0,
              page.locator(".chat__inner .copybtn").count())
        shot("1-no-controls")

        # 2. Up-arrow recall: a plain composer fill, no banner, no edit
        ta.focus()
        page.keyboard.press("ArrowUp")
        f = page.evaluate(FOCUS_JS)
        check(f"2. [{label}] Up on the empty composer recalls the last message, no banner",
              ta.input_value() == "question 3" and page.locator(".rw-edit").count() == 0
              and page.locator(".rw-note").count() == 0
              and ta.get_attribute("aria-describedby") is None
              and f["tag"] == "TEXTAREA", [ta.input_value(), f["tag"]])
        shot("2-recall")
        page.keyboard.press("Escape")
        check(f"2. [{label}] Esc leaves the recalled text in the composer",
              ta.input_value() == "question 3", ta.input_value())
        ta.fill("")
        page.locator(".chatbar__help").click()
        rows = page.locator(".overlay .shortcuts").evaluate(
            "d => [...d.querySelectorAll('dt')].map(t => t.textContent + ' ' + t.nextElementSibling.textContent)")
        check(f"2. [{label}] the shortcuts dialog lists Up-arrow recall, no Cancel-an-edit",
              any(r.startswith("Up arrow") and "recall" in r for r in rows)
              and not any("Cancel an edit" in r for r in rows), rows)
        page.keyboard.press("Escape")
        page.wait_for_selector(".overlay", state="detached", timeout=5000)
        ta.focus()
        ta.fill("a draft")
        page.keyboard.press("ArrowUp")
        check(f"2. [{label}] Up does nothing with a draft present",
              ta.input_value() == "a draft")
        ta.fill("")
        page.evaluate("() => document.querySelector('.composer__ta').dispatchEvent("
                      "new KeyboardEvent('keydown', {key: 'ArrowUp', isComposing: true, bubbles: true}))")
        check(f"2. [{label}] Up does nothing during IME composition",
              ta.input_value() == "")
        page.evaluate("() => { const m = document.createElement('div'); m.className = 'menu';"
                      " m.id = 'probe-menu'; document.body.appendChild(m); }")
        page.keyboard.press("ArrowUp")
        check(f"2. [{label}] Up does nothing with a menu open",
              ta.input_value() == "")
        page.evaluate("() => document.getElementById('probe-menu').remove()")
        page.evaluate("() => { state.queued.push({qid: 1, text: 'waiting', attachments: [], chat: state.chatId}); }")
        page.keyboard.press("ArrowUp")
        check(f"2. [{label}] Up does nothing with a message queued",
              ta.input_value() == "")
        page.evaluate("() => { state.queued.length = 0; }")

        # 3. sending the recalled text is an ordinary new message
        ta.focus()
        page.keyboard.press("ArrowUp")
        assert ta.input_value() == "question 3", ta.input_value()
        n0 = len(env.store.events_after(env.chat, 0))
        page.keyboard.press("Enter")
        check(f"3. [{label}] the recalled text sends and the composer clears",
              wait_turn_end(env, n0) and ta.input_value() == "", ta.input_value())
        evs = env.store.events_after(env.chat, 0)
        check(f"3. [{label}] no rewind event stored; the text appears once more",
              not any(e["type"] == "rewind" for e in evs)
              and server_view(env).count("question 3") == 2, server_view(env)[-3:])
        converged(page, env, label, "3. live")
        converged(page_b, env, label, "3. device B")
        shot("3-recalled-sent")

        # 4. layout and errors
        overflow = page.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
        check(f"4. [{label}] no horizontal overflow", overflow <= 0, overflow)
        check(f"4. [{label}] no page errors", not errors and not errors_b, errors + errors_b)
    finally:
        for c in ctxs:
            c.close()
        env.stop()


def run_legacy(browser):
    """5. A stored rewind event still renders its stub, on a second
    device and after a reload, with no controls inside."""
    env = Env(seed=seed_legacy, steps=STEPS, stream_delay=0.05, chunk=6).start()
    ctxs = []
    try:
        ctx, page, errors = open_page(browser, env, 1280, 800, False)
        ctx_b, page_b, errors_b = open_page(browser, env, 1280, 800, False)
        ctxs = [ctx, ctx_b]
        check("5. a stored rewind shows one stub for its withdrawn rows",
              page.evaluate(STUBS_JS) == [f"2 messages {STUB}"], page.evaluate(STUBS_JS))
        check("5. no Edit & resend / Regenerate controls anywhere",
              page.locator(".rwbtn").count() == 0, page.locator(".rwbtn").count())
        converged(page, env, "legacy", "5. live")
        converged(page_b, env, "legacy", "5. device B")
        check("5. a second device shows the same stub",
              page_b.evaluate(STUBS_JS) == [f"2 messages {STUB}"], page_b.evaluate(STUBS_JS))
        check("5. the stub starts closed",
              page.locator(".bubble--rewound[open]").count() == 0,
              page.locator(".bubble--rewound[open]").count())
        stub = page.locator(".chat__inner > .bubble--rewound > summary")
        stub.focus()
        page.keyboard.press("Enter")
        opened = wait(page, "() => document.querySelector('.bubble--rewound[open] .rewound__body .bubble--agent')")
        body = page.locator(".rewound__body").first.text_content() if opened else ""
        check("5. the stub opens by keyboard and shows the replaced reply, without controls",
              opened and "reply 2" in body
              and page.locator(".rewound__body .rwbtn").count() == 0, body[:80])
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".bubble--rewound", timeout=30000)
        converged(page, env, "legacy", "5. reload")
        check("5. reload shows the same stub, closed",
              page.evaluate(STUBS_JS) == [f"2 messages {STUB}"]
              and page.locator(".bubble--rewound[open]").count() == 0, page.evaluate(STUBS_JS))
        check("5. no page errors", not errors and not errors_b, errors + errors_b)
    finally:
        for c in ctxs:
            c.close()
        env.stop()


def run_followups(browser):
    """6. #282: Up recalls the last message the user typed (not an engine
    note), with its attachments; a withdrawn approval request in the
    stub has no Allow or Deny controls."""
    env = Env(seed=seed_followups, steps=STEPS, stream_delay=0.05, chunk=6).start()
    ctx = None
    try:
        ctx, page, errors = open_page(browser, env, 1280, 800, False)
        ta = page.locator(".composer__ta")
        check("6. the stored rewind shows one stub",
              page.evaluate(STUBS_JS) == [f"1 message {STUB}"], page.evaluate(STUBS_JS))
        ta.focus()
        page.keyboard.press("ArrowUp")
        pending = page.evaluate("() => JSON.stringify(state.composer.pending)")
        check("6. Up recalls the last typed message, past a later engine note, with its attachment",
              ta.input_value() == "typed two" and page.locator(".rw-edit").count() == 0
              and '"id":7' in pending, [ta.input_value(), pending])
        n0 = len(env.store.events_after(env.chat, 0))
        page.keyboard.press("Enter")
        check("6. sending the recall is an ordinary message, no rewind stored",
              wait_turn_end(env, n0)
              and not any(e["type"] == "rewind" and e["seq"] > n0
                          for e in env.store.events_after(env.chat, 0)), "")
        page.locator(".chat__inner > .bubble--rewound > summary").first.click()
        wait(page, "() => document.querySelector('.rewound__body .approval')")
        check("6. a withdrawn approval request shows no Allow or Deny controls",
              page.locator(".rewound__body .approval").count() == 1
              and page.locator(".rewound__body .approval button, .rewound__body .approval input").count() == 0,
              page.locator(".rewound__body").text_content()[:120])
        check("6. a resolved-then-withdrawn approval keeps its decision chip",
              page.locator(".rewound__body .approval .chip").count() == 1,
              page.locator(".rewound__body").text_content()[:160])
        check("6. no page errors", not errors, errors)
    finally:
        if ctx:
            ctx.close()
        env.stop()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    try:
        run_legacy(browser)
    except Exception as exc:  # noqa: BLE001
        check("5. ran to the end", False, repr(exc))
    try:
        run_followups(browser)
    except Exception as exc:  # noqa: BLE001
        check("6. ran to the end", False, repr(exc))
    for width, height in ((375, 812), (1280, 800)):
        for dark in (False, True):
            try:
                run_combo(browser, width, height, dark)
            except Exception as exc:  # noqa: BLE001 - a crash is a failed combo, not a silent one
                check(f"[{width}px {'dark' if dark else 'light'}] ran to the end", False, repr(exc))
    browser.close()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
