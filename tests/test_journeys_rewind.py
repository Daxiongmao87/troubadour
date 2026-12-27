"""Chat rewind journeys, J03-E30..E34 (#267).

Binds the chat rewind transitions of docs/journeys/J03-chat.json to checks
at desktop and mobile. tests/test_rewind_ui.py proves the same UI in depth
(accessible names, races, compaction); this suite records each transition as
a journey verdict. Every edge gets its own server because a rewind changes
the chat it runs on.
"""
import sys
import time

import requests

from journey_kit import Env, edge, run

from agentcore.rewind import drop_rewound

STUB = "replaced — side effects were not undone"
SLOW = "slow reply " + "that takes a while to stream " * 24
STEPS = [{"content": "fresh reply A"}, {"content": "fresh reply B"}, {"content": SLOW}]
MAIN = """() => [...document.querySelectorAll(
  '.chat__inner > .bubble--user, .chat__inner > .bubble--agent')]
  .filter(b => !b.classList.contains('bubble--stream'))
  .map(b => b.querySelector('.b__body').textContent.trim())"""
STUBS = """() => [...document.querySelectorAll('.chat__inner > .bubble--rewound > summary')]
  .map(s => s.textContent.trim())"""
SHOWN = "() => [...document.querySelectorAll('.rwbtn')].filter(b => b.getClientRects().length).length"


def seed(store, uid, chat):
    store.events_append(chat, "assistant_message", {"text": "Welcome back."})
    for i in (1, 2, 3):
        store.events_append(chat, "user_message", {"text": f"question {i}"})
        store.events_append(chat, "assistant_message", {"text": f"reply {i}"})
    store.claim_greeting(uid)
    store.settings_put(uid, {"context_window": 32768})  # no compaction mid-flow


def make(group):
    steps = [{"content": SLOW, "hold_after_first_content": True}] if group == "busy" else STEPS
    return Env(seed=seed, steps=steps, stream_delay=0.05, chunk=6)


def group(name):
    """A server per edge; the second viewport gets a fresh one (a rewind edits the chat)."""
    def deco(fn):
        def wrapped(ctx):
            if ctx.vp == "d":
                return fn(ctx)
            fresh = make(name).start()
            ctx.env = fresh
            try:
                return fn(ctx)
            finally:
                fresh.stop()
        wrapped.group = name
        wrapped.__name__ = fn.__name__
        return wrapped
    return deco


def wait(page, js, arg=None, timeout=20000):
    try:
        page.wait_for_function(js, arg=arg, timeout=timeout)
        return True
    except Exception:  # noqa: BLE001 - a timeout is the False answer
        return False


def opened(ctx):
    page = ctx.page()
    page.wait_for_selector(".bubble--agent", timeout=30000)
    page.wait_for_timeout(600)
    return page


def events(ctx):
    return ctx.env.store.events_after(ctx.env.chat, 0)


def turn_end(ctx, after, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        evs = events(ctx)
        if len(evs) > after and evs[-1]["type"] in ("assistant_message", "error", "interrupted"):
            return True
        time.sleep(0.1)
    return False


def agrees(page, ctx):
    """The stored messages the page shows are exactly the server's drop_rewound view."""
    evs = events(ctx)
    want = [e["payload"].get("text", "").strip() for e in drop_rewound(evs)
            if e["type"] in ("user_message", "assistant_message")]
    return wait(page, f"(want) => JSON.stringify(({MAIN})()) === JSON.stringify(want)"
                      " && !document.querySelector('.queued-row')", want), want


@edge("J03-E30")
@group("edit")
def edit_resend(ctx):
    page, other = opened(ctx), opened(ctx)
    page.locator(".bubble--user .rwbtn").nth(1).click()
    ta = page.locator(".composer__ta")
    banner = page.locator(".rw-edit__text").text_content()
    assert ta.input_value() == "question 2" and "and the 3 messages after it" in banner, banner
    n = len(events(ctx))
    ta.fill("question two, reworded")
    page.keyboard.press("Enter")
    assert turn_end(ctx, n + 1)
    assert wait(page, f"() => ({STUBS})().length === 1")
    assert page.evaluate(STUBS) == [f"4 messages {STUB}"], page.evaluate(STUBS)
    ok, want = agrees(page, ctx)
    assert ok and want.count("question two, reworded") == 1, want
    assert agrees(other, ctx)[0], "device B differs"
    assert not page.errors and not other.errors
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    ctx.shot(page, "edited")
    return True, "edit older message, one stub, composer reset, device B agrees"


@edge("J03-E31")
@group("regen")
def regenerate(ctx):
    page, other = opened(ctx), opened(ctx)
    n = len(events(ctx))
    page.locator(".bubble--agent .rwbtn").last.focus()
    page.keyboard.press("Enter")
    assert wait(page, f"() => document.querySelector('.chat--busy') && ({SHOWN})() === 0"
                      " && document.querySelector('.composer__stop')"), "controls stay while busy"
    assert not page.locator(".overlay").count(), "no dialog"
    assert turn_end(ctx, n + 1)
    assert wait(page, f"() => ({STUBS})().length === 1")
    assert page.evaluate(STUBS) == [f"1 message {STUB}"]
    assert wait(page, "() => document.activeElement && document.activeElement.classList"
                      ".contains('bubble--agent') && document.activeElement.textContent"
                      ".includes('fresh reply A')"), "focus on the new reply"
    assert agrees(page, ctx)[0] and agrees(other, ctx)[0]
    assert wait(page, f"() => ({SHOWN})() === 6")
    assert not page.errors and not other.errors
    ctx.shot(page, "regenerated")
    return True, "Regenerate last reply, no dialog, stub, focus on reply, device B agrees"


@edge("J03-E32")
@group("recall")
def recall(ctx):
    page = opened(ctx)
    ta = page.locator(".composer__ta")
    ta.focus()
    page.keyboard.press("ArrowUp")
    assert ta.input_value() == "question 3" and page.locator(".rw-edit").count() == 1
    ctx.shot(page, "recalled")
    page.keyboard.press("Escape")
    assert ta.input_value() == "" and not page.locator(".rw-edit").count()
    ta.fill("a draft")
    page.keyboard.press("ArrowUp")
    assert ta.input_value() == "a draft" and not page.locator(".rw-edit").count(), "draft kept"
    assert not page.errors
    return True, "Up recalls last message, Esc restores the empty draft, a draft blocks recall"


@edge("J03-E33")
@group("busy")
def edit_while_running(ctx):
    page = opened(ctx)
    ta = page.locator(".composer__ta")
    ta.fill("slow one")
    page.keyboard.press("Enter")
    # The fixture holds after the first actual content chunk, so even a
    # delayed runner cannot mistake normal completion for an active turn.
    busy = "() => !!state.busy[state.chatId] && !!document.querySelector('.chat--busy')"
    assert wait(page, f"() => ({MAIN})().includes('slow one') && ({busy})()")
    assert wait(page, """() => {
        const live = document.querySelector('.bubble--agent.bubble--stream .b__body');
        return live && live.textContent.includes('slow r');
    }"""), "original reply is streaming"
    ta.focus()
    page.keyboard.press("ArrowUp")
    assert ta.input_value() == "slow one"
    ta.fill("slow one, fixed")
    before = events(ctx)
    n = len(before)
    with page.expect_response(lambda r: r.request.method == "POST"
                              and r.url.endswith("/rewind")) as rejected:
        page.keyboard.press("Enter")
    assert rejected.value.status == 409, "real server refusal"
    assert wait(page, "() => document.querySelector('.rw-note[role=alert]')"), "inline alert"
    stop = page.locator(".rw-note button", has_text="Stop the turn")
    assert stop.count() == 1 and page.evaluate(busy), "original turn still busy"
    assert not any(e["type"] in ("user_message", "rewind", "interrupted", "error", "assistant_message")
                   for e in events(ctx)[n:]), "nothing written or stopped"
    assert ta.input_value() == "slow one, fixed", "text kept"
    ctx.shot(page, "refused")
    assert page.evaluate(busy), "original turn still running immediately before Stop"
    with page.expect_response(lambda r: r.request.method == "POST"
                              and r.url.endswith("/stop")) as accepted:
        stop.click()
    assert accepted.value.ok and accepted.value.json().get("stopped") is True, "Stop accepted"
    # Permit the next model chunk only after the real Stop response. This
    # exercises the real stream cancellation check without relying on sleeps.
    release = requests.post(f"http://127.0.0.1:{ctx.env.fake_port}/v1/chat/completions/release",
                            timeout=5)
    release.raise_for_status()
    assert turn_end(ctx, n, 15), "Stop ended the turn"
    suffix = events(ctx)[n:]
    terminal = suffix[-1]
    assert terminal["type"] == "assistant_message" and terminal["payload"].get("harness") is True \
        and terminal["payload"].get("text") == "Stopped.", terminal
    assert not any(e["type"] in ("user_message", "rewind") or
                   e["payload"].get("text", "").strip() == SLOW.strip()
                   for e in suffix), "no edit, rewind or full normally completed reply"
    assert wait(page, f"() => !({busy})() && !document.querySelector('.rw-note')"), "idle, alert gone"
    assert wait(page, f"() => ({MAIN})().includes('Stopped.')"), "visible Stopped reply"
    assert ta.input_value() == "slow one, fixed", "draft remains available to retry"
    assert not page.errors
    ctx.shot(page, "stopped")
    return True, "real 409; held stream still busy; real Stop accepted; persisted/visible Stopped, draft kept"


@edge("J03-E34")
@group("stub")
def stub_everywhere(ctx):
    page = opened(ctx)
    n = len(events(ctx))
    page.locator(".bubble--agent .rwbtn").last.click()
    assert turn_end(ctx, n + 1)
    assert wait(page, f"() => ({STUBS})().length === 1")
    other = opened(ctx)
    assert other.evaluate(STUBS) == [f"1 message {STUB}"], other.evaluate(STUBS)
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".bubble--rewound", timeout=30000)
    assert page.evaluate(STUBS) == [f"1 message {STUB}"]
    assert not page.locator(".bubble--rewound[open]").count(), "closed after reload"
    page.locator(".chat__inner > .bubble--rewound > summary").focus()
    page.keyboard.press("Enter")
    assert wait(page, "() => document.querySelector('.bubble--rewound[open] .rewound__body .bubble--agent')")
    assert "reply 3" in page.locator(".rewound__body").first.text_content()
    assert not page.locator(".rewound__body .rwbtn").count(), "replaced rows have no controls"
    assert agrees(page, ctx)[0] and not page.errors and not other.errors
    ctx.shot(page, "stub-open")
    return True, "stub on reload and on a second device, opens by keyboard, no duplicates"


if __name__ == "__main__":
    sys.exit(run(lambda grp: make(grp), ("J03-E3",), only_registered=True))
