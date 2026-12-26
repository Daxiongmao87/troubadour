"""Chat rewind in the browser (#259): Edit & resend, Regenerate, Up-arrow
recall and the stub for replaced rows.

Expected values, written before running. Each of 375x812 and 1280x800, in
light and dark, gets its own server and runs the whole flow, with a second
page ("device B") open on the same chat from the start.

1. Idle chat: every message the user typed has an "Edit & resend" button
   and every reply to one has "Regenerate" (the greeting has none). They
   are <button>s in tab order, named after their message, and show the
   focus ring when reached with Tab.
2. Up arrow on the empty composer loads the last typed message with a
   banner; Esc puts the old (empty) draft back. Nothing happens with a
   draft present, during IME composition, with a menu open, or with a
   message queued.
3. Regenerate on the last reply (keyboard): while the turn runs the
   controls are gone and the send button is Stop; one stub reads
   "1 message replaced — side effects were not undone"; focus lands on the
   new reply; no dialog is shown; the main column equals the server's drop_rewound view (no
   duplicate bubbles) live, on device B and after a reload; the stub opens
   and shows the replaced reply.
4. Edit & resend on an older message: its text is in the composer with
   focus; the banner names how many later messages go; sending leaves one
   stub (the earlier one is inside its range) and the edited text; device
   B and a reload agree.
5. An edit sent while a turn runs gets an inline alert offering Stop; the
   turn keeps running and the text stays in the composer until Stop is
   pressed.
6. Regenerate on an older reply sends mode=regen at once (no dialog) and
   the later turns collapse behind the stub.
7. No horizontal overflow and no page errors.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. The menu,
IME and queued cases in 2 are simulated in the page (a .menu element, a
keydown with isComposing, an entry in state.queued).

8. (1280 light, the kit's small context window) a compaction summary that
   lands during the regenerated turn takes the controls off the messages
   it covers, live and after a reload.
9. (1280 light) #282: Up recalls the last typed message past an engine
   note, an edit resends the message's attachment ids, and a withdrawn
   approval request in the stub has no Allow or Deny controls.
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
    summary lands in the middle of it (check 8 uses the kit's small one)."""
    seed(store, uid, chat)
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
SHOWN_JS = r"""() => [...document.querySelectorAll('.rwbtn')]
  .filter(b => b.getClientRects().length).length"""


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
    withdrawn, none twice, and no pending row left over. (Rows that are
    not stored messages, such as a stopped turn's partial text, are not
    part of the comparison.)"""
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

        # 1. the controls on an idle chat
        labels = page.evaluate("() => [...document.querySelectorAll('.rwbtn')]"
                               ".map(b => [b.tagName, b.type, b.tabIndex, b.textContent, b.getAttribute('aria-label')])")
        want = []
        for i in (1, 2, 3):
            want.append(["BUTTON", "button", 0, "Edit & resend", f"Edit & resend: “question {i}”"])
            want.append(["BUTTON", "button", 0, "Regenerate", f"Regenerate: “reply {i}”"])
        check(f"1. [{label}] Edit & resend and Regenerate are named buttons; the greeting has none",
              labels == want, labels)
        page.locator(".bubble--user .copybtn").last.focus()
        page.keyboard.press("Tab")
        page.wait_for_timeout(300)   # the 0.12 s fade-in
        f = page.evaluate(FOCUS_JS)
        check(f"1. [{label}] Tab from Copy reaches Edit & resend with a visible focus ring",
              f["label"] == "Edit & resend: “question 3”" and f["fv"] and f["outline"] == "solid"
              and f["width"] != "0px" and f["opacity"] == "1", f)
        shot("1-controls-focus")

        # 2. Up-arrow recall
        ta.focus()
        page.keyboard.press("ArrowUp")
        f = page.evaluate(FOCUS_JS)
        check(f"2. [{label}] Up on the empty composer recalls the last message as an edit",
              ta.input_value() == "question 3" and page.locator(".rw-edit").count() == 1
              and f["tag"] == "TEXTAREA", [ta.input_value(), f["tag"]])
        shot("2-recall")
        described = page.evaluate(
            "() => { const t = document.querySelector('.composer__ta');"
            " const id = t.getAttribute('aria-describedby');"
            " const n = id && document.getElementById(id);"
            " return n ? n.textContent : null; }")
        check(f"2. [{label}] the focused composer is described by the replace warning",
              described and "Sending replaces it" in described
              and "not undone" in described, described)
        page.keyboard.press("Escape")
        check(f"2. [{label}] Esc cancels the edit and restores the draft",
              ta.input_value() == "" and page.locator(".rw-edit").count() == 0
              and page.evaluate(FOCUS_JS)["tag"] == "TEXTAREA", ta.input_value())
        check(f"2. [{label}] the composer's description is removed with the edit",
              ta.get_attribute("aria-describedby") is None,
              ta.get_attribute("aria-describedby"))
        page.locator(".chatbar__help").click()
        rows = page.locator(".overlay .shortcuts").evaluate(
            "d => [...d.querySelectorAll('dt')].map(t => t.textContent + ' ' + t.nextElementSibling.textContent)")
        check(f"2. [{label}] the shortcuts dialog lists Up arrow and Esc",
              any(r.startswith("Up arrow") and "edit" in r for r in rows)
              and any(r.startswith("Esc") and "Cancel" in r for r in rows), rows)
        page.keyboard.press("Escape")
        page.wait_for_selector(".overlay", state="detached", timeout=5000)
        ta.focus()
        ta.fill("a draft")
        page.keyboard.press("ArrowUp")
        check(f"2. [{label}] Up does nothing with a draft present",
              ta.input_value() == "a draft" and page.locator(".rw-edit").count() == 0)
        ta.fill("")
        page.evaluate("() => document.querySelector('.composer__ta').dispatchEvent("
                      "new KeyboardEvent('keydown', {key: 'ArrowUp', isComposing: true, bubbles: true}))")
        check(f"2. [{label}] Up does nothing during IME composition",
              ta.input_value() == "" and page.locator(".rw-edit").count() == 0)
        page.evaluate("() => { const m = document.createElement('div'); m.className = 'menu';"
                      " m.id = 'probe-menu'; document.body.appendChild(m); }")
        page.keyboard.press("ArrowUp")
        check(f"2. [{label}] Up does nothing with a menu open",
              ta.input_value() == "" and page.locator(".rw-edit").count() == 0)
        page.evaluate("() => document.getElementById('probe-menu').remove()")
        page.evaluate("() => state.queued.push({qid: 1, text: 'waiting', attachments: [], chat: state.chatId})")
        page.keyboard.press("ArrowUp")
        check(f"2. [{label}] Up does nothing with a message queued",
              ta.input_value() == "" and page.locator(".rw-edit").count() == 0)
        page.evaluate("() => { state.queued.length = 0; }")

        # 3. Regenerate the last reply, by keyboard
        page.locator(".bubble--agent .rwbtn").last.focus()
        n_regen = len(env.store.events_after(env.chat, 0))
        page.keyboard.press("Enter")
        busy = wait(page, f"() => document.querySelector('.chat--busy') && ({SHOWN_JS})() === 0"
                          " && document.querySelector('.composer__send.composer__stop')")
        check(f"3. [{label}] while the regenerated turn runs the controls are gone and Send is Stop",
              busy, page.evaluate(SHOWN_JS))
        check(f"3. [{label}] no confirmation was asked for the last reply",
              page.locator(".overlay").count() == 0)
        wait(page, f"() => ({STUBS_JS})().length === 1")
        check(f"3. [{label}] one stub with the count and the side-effects wording",
              page.evaluate(STUBS_JS) == [f"1 message {STUB}"], page.evaluate(STUBS_JS))
        wait_turn_end(env, n_regen + 1)
        got = wait(page, "() => { const a = document.activeElement;"
                         " return a && a.classList.contains('bubble--agent')"
                         " && a.textContent.includes('fresh reply A'); }")
        check(f"3. [{label}] focus is on the new reply's row", got, page.evaluate(FOCUS_JS))
        converged(page, env, label, "3. live")
        converged(page_b, env, label, "3. device B")
        check(f"3. [{label}] device B shows the same stub",
              page_b.evaluate(STUBS_JS) == [f"1 message {STUB}"], page_b.evaluate(STUBS_JS))
        check(f"3. [{label}] the controls are back after the turn",
              wait(page, f"() => ({SHOWN_JS})() === 6"), page.evaluate(SHOWN_JS))
        stub = page.locator(".chat__inner > .bubble--rewound > summary")
        stub.focus()
        page.keyboard.press("Enter")
        opened = wait(page, "() => document.querySelector('.bubble--rewound[open] .rewound__body .bubble--agent')")
        body = page.locator(".rewound__body").first.text_content() if opened else ""
        check(f"3. [{label}] the stub opens by keyboard and shows the replaced reply, without controls",
              opened and "reply 3" in body
              and page.locator(".rewound__body .rwbtn").count() == 0, body[:80])
        page.evaluate("() => document.querySelector('.bubble--rewound').scrollIntoView({block: 'center'})")
        page.wait_for_timeout(200)
        shot("3-stub-open")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".bubble--rewound", timeout=30000)
        converged(page, env, label, "3. reload")
        check(f"3. [{label}] reload shows the same stub, closed",
              page.evaluate(STUBS_JS) == [f"1 message {STUB}"]
              and page.locator(".bubble--rewound[open]").count() == 0, page.evaluate(STUBS_JS))

        # 4. Edit & resend on an older message
        page.locator(".bubble--user .rwbtn").nth(1).click()
        f = page.evaluate(FOCUS_JS)
        banner = page.locator(".rw-edit__text").text_content() if page.locator(".rw-edit").count() else ""
        check(f"4. [{label}] Edit puts the text in the composer, focuses it and says what is replaced",
              ta.input_value() == "question 2" and f["tag"] == "TEXTAREA"
              and "and the 3 messages after it" in banner and "not undone" in banner,
              [ta.input_value(), f["tag"], banner])
        described = page.evaluate(
            "() => { const t = document.querySelector('.composer__ta');"
            " const n = document.getElementById(t.getAttribute('aria-describedby') || '');"
            " return n ? n.textContent : null; }")
        check(f"4. [{label}] after Edit the composer is described by the same warning",
              described == banner and "not undone" in (described or ""), described)
        shot("4-editing")
        n0 = len(env.store.events_after(env.chat, 0))
        ta.fill("question two, reworded")
        page.keyboard.press("Enter")
        end = time.time() + 30
        while time.time() < end and not (
                len(env.store.events_after(env.chat, 0)) > n0 + 2 and last_type(env) == "assistant_message"):
            time.sleep(0.1)
        wait(page, f"() => ({STUBS_JS})().length === 1 && ({STUBS_JS})()[0].startsWith('5 ')")
        check(f"4. [{label}] one stub covers both rewinds: 5 messages",
              page.evaluate(STUBS_JS) == [f"5 messages {STUB}"], page.evaluate(STUBS_JS))
        check(f"4. [{label}] the composer is empty, the banner gone, focus still in the composer",
              ta.input_value() == "" and page.locator(".rw-edit").count() == 0
              and page.evaluate(FOCUS_JS)["tag"] == "TEXTAREA", ta.input_value())
        check(f"4. [{label}] the composer's description is gone after sending",
              ta.get_attribute("aria-describedby") is None,
              ta.get_attribute("aria-describedby"))
        converged(page, env, label, "4. live")
        converged(page_b, env, label, "4. device B")
        check(f"4. [{label}] the edited text is in the conversation once",
              page.evaluate(MAIN_JS).count("question two, reworded") == 1, page.evaluate(MAIN_JS))
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".bubble--rewound", timeout=30000)
        converged(page, env, label, "4. reload")
        check(f"4. [{label}] reload shows the same single stub",
              page.evaluate(STUBS_JS) == [f"5 messages {STUB}"], page.evaluate(STUBS_JS))
        shot("4-after-edit")

        # 5. an edit sent while a turn runs: inline alert, Stop offered, nothing stopped
        ta = page.locator(".composer__ta")
        ta.fill("slow one")
        page.keyboard.press("Enter")
        wait(page, f"() => ({MAIN_JS})().includes('slow one') && state.queued.length === 0"
                   " && document.querySelector('.chat--busy')")
        ta.focus()
        page.keyboard.press("ArrowUp")
        recalled = ta.input_value()
        ta.fill("slow one, fixed")
        n1 = len([e for e in env.store.events_after(env.chat, 0) if e["type"] == "rewind"])
        page.keyboard.press("Enter")
        noted = wait(page, "() => document.querySelector('.rw-note[role=alert]')")
        note = page.locator(".rw-note").text_content() if noted else ""
        page.wait_for_timeout(700)
        evs = env.store.events_after(env.chat, 0)
        check(f"5. [{label}] Up recalled the running turn's message",
              recalled == "slow one", recalled)
        check(f"5. [{label}] the 409 is an inline alert that offers Stop",
              noted and "still working" in note
              and page.locator(".rw-note button", has_text="Stop the turn").count() == 1, note)
        check(f"5. [{label}] nothing was stopped or written, and the text is kept",
              not any(e["type"] == "interrupted" for e in evs)
              and len([e for e in evs if e["type"] == "rewind"]) == n1
              and last_type(env) != "assistant_message"
              and ta.input_value() == "slow one, fixed"
              and page.evaluate("() => !!state.busy[state.chatId]"),
              [last_type(env), ta.input_value()])
        shot("5-refused")
        page_b.reload(wait_until="domcontentloaded")
        page_b.wait_for_selector(".bubble--agent", timeout=30000)
        hidden_b = wait(page_b, f"() => document.querySelector('.chat--busy') && ({SHOWN_JS})() === 0"
                                " && document.querySelectorAll('.rwbtn').length > 0", timeout=8000)
        check(f"5. [{label}] a page opened while the turn runs has the controls taken out",
              hidden_b and last_type(env) not in ("assistant_message", "interrupted"),
              page_b.evaluate(SHOWN_JS))
        n_stop = len(evs)
        page.locator(".rw-note button", has_text="Stop the turn").click()
        stopped = wait_turn_end(env, n_stop, 15)
        check(f"5. [{label}] pressing Stop is what stops the turn",
              stopped and last_type(env) in ("interrupted", "error", "assistant_message")
              and REPLY_SLOW.strip() not in server_view(env)
              and page.locator(".rw-note").count() == 0, last_type(env))
        page.keyboard.press("Escape")
        ta.fill("")

        # 6. Regenerate on an older reply goes straight to mode=regen
        wait(page, f"() => ({SHOWN_JS})() > 0")
        n2 = len(env.store.events_after(env.chat, 0))
        page.locator(".bubble--agent .rwbtn").first.click()
        wait_turn_end(env, n2 + 1)
        evs = env.store.events_after(env.chat, 0)
        new = [e for e in evs[n2:] if e["type"] == "rewind"]
        q1 = next(e["seq"] for e in evs if e["payload"].get("text") == "question 1")
        check(f"6. [{label}] Regenerate on an older reply sends mode=regen at once, no dialog",
              len(new) == 1 and new[0]["payload"].get("mode") == "regen"
              and new[0]["payload"].get("to_seq") == q1
              and page.locator(".overlay").count() == 0, [e["payload"] for e in new])
        converged(page, env, label, "6. live")
        converged(page_b, env, label, "6. device B")
        wait(page, f"() => ({SHOWN_JS})() > 0")
        shot("6-older-regen")

        # 6b. an edit does not outlive its composer: after the chat is redrawn
        # the next send is an ordinary message, not a rewind to the old target
        page.locator(".bubble--user .rwbtn").first.click()
        had = page.locator(".rw-edit").count()
        page.evaluate("() => { nav('feed'); nav('chat'); }")
        page.wait_for_selector(".composer__ta", timeout=15000)
        wait(page, f"() => ({MAIN_JS})().length > 0")
        ta = page.locator(".composer__ta")
        gone = page.locator(".rw-edit").count() == 0
        n3 = len(env.store.events_after(env.chat, 0))
        r3 = len([e for e in env.store.events_after(env.chat, 0) if e["type"] == "rewind"])
        ta.fill("a plain message")
        page.keyboard.press("Enter")
        wait_turn_end(env, n3 + 1)
        evs = env.store.events_after(env.chat, 0)
        check(f"6b. [{label}] after a redraw the open edit is over and Send sends a normal message",
              had == 1 and gone and len([e for e in evs if e["type"] == "rewind"]) == r3
              and "a plain message" in server_view(env) and "question 1" in server_view(env),
              [had, gone, server_view(env)[-3:]])
        converged(page, env, label, "6b. live")

        # 6c. races vesper found: a held POST /rewind answers after the user acts again
        held: list = []
        page.route("**/api/chats/*/rewind", lambda route: held.append(route))
        n4 = len(env.store.events_after(env.chat, 0))
        page.locator(".bubble--user .rwbtn").last.click()
        ta = page.locator(".composer__ta")
        ta.press("End")
        page.keyboard.type(" EDITED")
        page.keyboard.press("Enter")
        wait(page, "() => document.querySelector('.composer__ta').readOnly")
        page.keyboard.press("Escape")
        page.locator(".rw-edit button").click()
        check(f"6c. [{label}] while an edit is sending, Esc and Cancel leave it open and the box locked",
              page.locator(".rw-edit").count() == 1
              and page.evaluate("() => document.querySelector('.composer__ta').readOnly")
              and "EDITED" in ta.input_value() and len(held) == 1, [len(held), ta.input_value()])
        check(f"6c. [{label}] while an edit is sending, attach and record are locked too",
              page.evaluate("() => document.querySelector('.composer__clip').disabled"
                            " && document.querySelector('.composer__mic').disabled"
                            " && document.querySelector('.attach-tray').inert"), "")
        held[0].continue_()
        held.clear()
        wait_turn_end(env, n4 + 1)
        wait(page, "() => document.querySelector('.composer__ta').value === '' && !document.querySelector('.rw-edit')")
        check(f"6c. [{label}] the answer clears the composer and ends the edit; the box unlocks",
              not page.evaluate("() => document.querySelector('.composer__ta').readOnly")
              and not page.evaluate("() => document.querySelector('.composer__clip').disabled")
              and not page.evaluate("() => document.querySelector('.attach-tray').inert"), "")
        converged(page, env, label, "6c. edit")

        n5 = len(env.store.events_after(env.chat, 0))
        page.evaluate("() => { const b = document.querySelector('.rwbtn[aria-label^=\"Regenerate\"]');"
                      " b.click(); b.click(); }")
        page.wait_for_timeout(500)
        check(f"6d. [{label}] a double click on Regenerate posts once", len(held) == 1, len(held))
        held[0].continue_()
        held.clear()
        wait_turn_end(env, n5 + 1)
        check(f"6d. [{label}] no 'still working' note follows", page.locator(".rw-note").count() == 0, "")

        # a refusal that arrives after the chat changed is dropped, not shown in the new chat
        wait(page, f"() => ({MAIN_JS})().length > 0")
        page.locator(".bubble--user .rwbtn").last.click()
        page.keyboard.press("Enter")
        wait(page, "() => document.querySelector('.composer__ta').readOnly")
        was = page.evaluate("() => state.chatId")
        page.evaluate("() => { state.chatId = -1; }")
        held[0].fulfill(status=409, content_type="application/json",
                        body='{"detail":"a turn is running or messages are waiting"}')
        held.clear()
        page.wait_for_timeout(500)
        shown = page.locator(".rw-note").count()
        page.evaluate("(c) => { state.chatId = c; }", was)
        check(f"6e. [{label}] a refusal for another chat shows no note (and no Stop for the wrong chat)",
              shown == 0, shown)
        page.unroute("**/api/chats/*/rewind")
        page.keyboard.press("Escape")

        # 7. layout and errors
        overflow = page.evaluate(
            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
        check(f"7. [{label}] no horizontal overflow", overflow <= 0, overflow)
        check(f"7. [{label}] no page errors", not errors and not errors_b, errors + errors_b)
    finally:
        for c in ctxs:
            c.close()
        env.stop()


def run_summarised(browser):
    """8. With the kit's small window the regenerated turn compacts first
    and a summary lands live. The messages it covers can no longer be
    rewound (the server answers 409), so their controls go away on the
    open page, and a reload shows the same set."""
    env = Env(seed=seed, steps=STEPS, stream_delay=0.05, chunk=6).start()
    ctx = None
    try:
        ctx, page, errors = open_page(browser, env, 1280, 800, False)
        n0 = len(env.store.events_after(env.chat, 0))
        page.locator(".bubble--agent .rwbtn").last.click()
        wait_turn_end(env, n0 + 1)
        evs = env.store.events_after(env.chat, 0)
        covers = max([int(e["payload"].get("covers_to") or 0) for e in evs if e["type"] == "summary"] or [0])
        want = sorted(str(e["seq"]) for e in drop_rewound(evs)
                      if e["type"] == "user_message" and e["seq"] > covers)
        targets = ("() => [...new Set([...document.querySelectorAll('.chat__inner > .bubble .rwbtn')]"
                   ".map(b => b.dataset.rw))].sort()")
        ok = wait(page, f"(want) => JSON.stringify(({targets})()) === JSON.stringify(want)"
                        " && !document.querySelector('.chat--busy')", want)
        check("8. a live compaction summary removes the controls of the messages it covers",
              covers > 0 and ok, f"covers_to={covers} dom={page.evaluate(targets)} want={want}")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".bubble--agent", timeout=30000)
        ok = wait(page, f"(want) => JSON.stringify(({targets})()) === JSON.stringify(want)", want)
        check("8. a reload offers the same set", ok, page.evaluate(targets))
        check("8. no page errors", not errors, errors)
    finally:
        if ctx:
            ctx.close()
        env.stop()


def seed_followups(store, uid, chat):
    """Rows the other seeds lack: an attachment-carrying message, an
    approval request that a rewind withdraws, and an engine note after the
    last message the user typed."""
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


def run_followups(browser):
    """9. #282: Up recalls the last message the user typed (not an engine
    note); an edit carries the message's attachments; a withdrawn
    approval request in the stub has no Allow or Deny controls."""
    env = Env(seed=seed_followups, steps=STEPS, stream_delay=0.05, chunk=6).start()
    ctx = None
    try:
        ctx, page, errors = open_page(browser, env, 1280, 800, False)
        ta = page.locator(".composer__ta")
        ta.focus()
        page.keyboard.press("ArrowUp")
        check("9. Up recalls the last message the user typed, past a later engine note",
              ta.input_value() == "typed two" and page.locator(".rw-edit").count() == 1,
              ta.input_value())
        sent: list = []

        def fulfil(route):
            sent.append(route.request.post_data_json)
            route.abort()
        page.route("**/api/chats/*/rewind", fulfil)
        page.keyboard.press("Enter")
        wait(page, "() => true")
        page.wait_for_timeout(400)
        check("9. an edit of a message with attachments resends their ids",
              len(sent) == 1 and sent[0].get("attachments") == [7]
              and sent[0].get("mode") == "edit", sent)
        page.unroute("**/api/chats/*/rewind")
        page.keyboard.press("Escape")
        page.locator(".chat__inner > .bubble--rewound > summary").first.click()
        wait(page, "() => document.querySelector('.rewound__body .approval')")
        check("9. a withdrawn approval request shows no Allow or Deny controls",
              page.locator(".rewound__body .approval").count() == 1
              and page.locator(".rewound__body .approval button, .rewound__body .approval input").count() == 0,
              page.locator(".rewound__body").text_content()[:120])
        check("9. a resolved-then-withdrawn approval keeps its decision chip",
              page.locator(".rewound__body .approval .chip").count() == 1,
              page.locator(".rewound__body").text_content()[:160])
        check("9. no page errors", not errors, errors)
    finally:
        if ctx:
            ctx.close()
        env.stop()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    try:
        run_summarised(browser)
    except Exception as exc:  # noqa: BLE001
        check("8. ran to the end", False, repr(exc))
    try:
        run_followups(browser)
    except Exception as exc:  # noqa: BLE001
        check("9. ran to the end", False, repr(exc))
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
