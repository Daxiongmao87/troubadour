"""Chat rewind removal journeys, J03-E30..E34 (#313).

Binds the post-removal chat transitions of docs/journeys/J03-chat.json
to checks at desktop and mobile. tests/test_rewind_ui.py proves the
same UI in depth; this suite records each transition as a journey
verdict. Every edge gets its own server.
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


def seed(store, uid, chat):
    store.events_append(chat, "assistant_message", {"text": "Welcome back."})
    for i in (1, 2, 3):
        store.events_append(chat, "user_message", {"text": f"question {i}"})
        store.events_append(chat, "assistant_message", {"text": f"reply {i}"})
    store.claim_greeting(uid)
    store.settings_put(uid, {"context_window": 32768})  # no compaction mid-flow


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


def make(group):
    steps = [{"content": SLOW, "hold_after_first_content": True}] if group == "busy" else STEPS
    return Env(seed=seed_legacy if group == "stub" else seed, steps=steps,
               stream_delay=0.05, chunk=6)


def group(name):
    """A server per edge; the second viewport gets a fresh one."""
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
@group("absence")
def no_controls(ctx):
    page = opened(ctx)
    controls = page.evaluate(
        "() => [...document.querySelectorAll('.chat__inner button')]"
        ".filter(b => b.classList.contains('rwbtn')"
        " || /^(Regenerate|Edit & resend)/.test(b.textContent.trim())"
        " || /^(Regenerate|Edit & resend):/.test(b.getAttribute('aria-label') || ''))"
        ".map(b => b.textContent.trim())")
    assert controls == [], controls
    assert page.locator(".chat__inner .copybtn").count() > 0, "Copy buttons gone too"
    ctx.shot(page, "no-controls")
    return True, "no Edit & resend / Regenerate controls; Copy still present"


@edge("J03-E31")
@group("recall")
def recall(ctx):
    page = opened(ctx)
    ta = page.locator(".composer__ta")
    ta.focus()
    page.keyboard.press("ArrowUp")
    assert ta.input_value() == "question 3" and page.locator(".rw-edit").count() == 0, \
        ta.input_value()
    page.keyboard.press("Escape")
    assert ta.input_value() == "question 3", "Esc must not clear a plain recall"
    ta.fill("a draft")
    page.keyboard.press("ArrowUp")
    assert ta.input_value() == "a draft", "draft kept"
    ta.fill("")
    n = len(events(ctx))
    page.keyboard.press("ArrowUp")
    assert ta.input_value() == "question 3"
    page.keyboard.press("Enter")
    assert turn_end(ctx, n)
    assert not any(e["type"] == "rewind" for e in events(ctx)), "recall stored a rewind"
    assert agrees(page, ctx)[0]
    assert not page.errors
    ctx.shot(page, "recalled-sent")
    return True, "Up recalls, Esc leaves it, sending is an ordinary new message, no rewind stored"


@edge("J03-E32")
@group("stub")
def stub_everywhere(ctx):
    page = opened(ctx)
    assert page.evaluate(STUBS) == [f"2 messages {STUB}"], page.evaluate(STUBS)
    other = opened(ctx)
    assert other.evaluate(STUBS) == [f"2 messages {STUB}"], other.evaluate(STUBS)
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".bubble--rewound", timeout=30000)
    assert page.evaluate(STUBS) == [f"2 messages {STUB}"]
    assert not page.locator(".bubble--rewound[open]").count(), "closed after reload"
    page.locator(".chat__inner > .bubble--rewound > summary").focus()
    page.keyboard.press("Enter")
    assert wait(page, "() => document.querySelector('.bubble--rewound[open] .rewound__body .bubble--agent')")
    assert "reply 2" in page.locator(".rewound__body").first.text_content()
    assert not page.locator(".rewound__body .rwbtn").count(), "replaced rows have no controls"
    assert agrees(page, ctx)[0] and not page.errors and not other.errors
    ctx.shot(page, "stub-open")
    return True, "stored rewind stub on reload and on a second device, opens by keyboard"


@edge("J03-E33")
@group("busy")
def recall_while_running(ctx):
    page = opened(ctx)
    ta = page.locator(".composer__ta")
    rewind_requests = []
    page.on("request", lambda r: rewind_requests.append(r.url)
            if r.method == "POST" and r.url.endswith("/rewind") else None)
    ta.fill("slow one")
    page.keyboard.press("Enter")
    busy = "() => !!state.busy[state.chatId]"
    assert wait(page, f"() => ({MAIN})().includes('slow one') && ({busy})()")
    assert wait(page, """() => {
        const live = document.querySelector('.bubble--agent.bubble--stream .b__body');
        return live && live.textContent.includes('slow r');
    }"""), "original reply is streaming"
    ta.focus()
    page.keyboard.press("ArrowUp")
    assert ta.input_value() == "slow one" and page.locator(".rw-edit").count() == 0, \
        ta.input_value()
    ta.fill("slow one, fixed")
    page.keyboard.press("Enter")
    # A send while busy queues as an ordinary message; no rewind route exists.
    assert wait(page, "() => !document.querySelector('.composer__ta').value"
                      " && document.querySelector('.queued-row')"), "send did not queue"
    assert rewind_requests == [], rewind_requests
    assert not page.locator(".rw-note").count(), "no rewind alert"
    n = len(events(ctx))
    page.locator(".composer__stop").click()
    # The fake holds the stream after the first chunk until released
    # (same release the old busy-edit edge used after its Stop).
    requests.post(f"http://127.0.0.1:{ctx.env.fake_port}/v1/chat/completions/release",
                  timeout=5)
    assert turn_end(ctx, n, 30), "Stop ended the turn"
    assert not any(e["type"] == "rewind" for e in events(ctx)), "a rewind was stored"
    assert not page.errors
    ctx.shot(page, "busy-recall")
    return True, "Up recalls during a running turn; send queues as ordinary message; no /rewind"


@edge("J03-E34")
@group("absence")
def rewind_route_gone(ctx):
    page = opened(ctx)
    before = page.evaluate(MAIN)
    status = page.evaluate(
        """async () => {
            const r = await fetch('/api/chats/' + state.chatId + '/rewind',
                                  {method: 'POST', headers: {'Content-Type': 'application/json'},
                                   body: JSON.stringify({to_seq: 1, mode: 'regen'})});
            return r.status;
        }""")
    # No POST route remains: the static mount answers 405 (404 would also
    # prove it); either way no handler ran.
    assert status in (404, 405), status
    assert page.evaluate(MAIN) == before, "a POST /rewind changed the chat"
    assert not page.errors
    return True, "POST /api/chats/{id}/rewind is 404 and the chat is unchanged"


if __name__ == "__main__":
    sys.exit(run(lambda grp: make(grp), ("J03-E3",), only_registered=True))
