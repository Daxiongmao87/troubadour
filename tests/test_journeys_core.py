"""Journeys J01-J04: onboarding, session resilience, chat, approvals.

Each ``@edge`` below is one transition from docs/journeys/*.json. The
expected result in every check was written down in that JSON before the
check existed (``expected_before_capture``); the check measures it in a
real Chromium at 1280x800 (``d``) and 375x812 (``m``) and saves a
screenshot under shots/journeys/. Edges with no check print NOTRUN with
a reason - never a silent pass. Pinned elsewhere: server close codes and
backoff (test_ws_contract, test_ws_reconnect). Edges that need their own
account, provider or state bring it up privately inside their check.

Script-style: PASS/FAIL per edge, TOTAL n FAIL m, non-zero on any FAIL.
"""
from __future__ import annotations

import json
import re
import time
from urllib.parse import parse_qs, urlsplit

import requests

from journey_kit import Env, edge, not_run, run, wait_sel
from playwright.sync_api import TimeoutError as PlaywrightTimeout  # noqa: E402
from _png import PNG_1X1
import _journey_core_extra as extra

LONGURL = "https://example.com/" + "a" * 220
MD = ("Intro\n\n| Name | Size |\n|---|---|\n| alpha | 1 GB |\n| beta | 2 GB |"
      "\n\n```bash\nfind /mnt -name 'x' -delete  # " + "z" * 140
      + "\n```\n\n> quoted wisdom here\n\n" + LONGURL)
XSS = "<img src=x onerror=window.__xss=1><b>bold</b> שלום \U0001F600"
FAKE_WS = """
(() => { const Real = window.WebSocket;
  window.__ws = { attempts: [], mode: 'real', code: 1006, dead: null };
  window.WebSocket = function (url, p) {
    const id = Number((url.match(/\\/ws\\/chat\\/(\\d+)/) || [])[1]);
    const attempt = { url, id, t: Date.now() };
    window.__ws.attempts.push(attempt);
    const w = window.__ws;
    const refuse = w.mode === 'fail' || (w.mode === 'chat' && id === w.dead);
    if (!refuse) return new Real(url, p);
    const f = { readyState: 0, close() {}, send() {}, onopen: null,
                onclose: null, onmessage: null };
    setTimeout(() => { f.readyState = 3; attempt.closed = Date.now();
      if (f.onclose) f.onclose({ code: w.mode === 'chat' ? 4404 : w.code }); }, 0);
    return f; };
  window.WebSocket.prototype = Real.prototype; })();
"""


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    def chat(title, kind="side"):
        cid = store.chat_create(uid, title, kind)["id"]
        store.events_append(cid, "user_message", {"text": f"opening {title}"})
        return cid
    c = chat("md-chat")
    store.events_append(c, "assistant_message", {"text": MD})
    c = chat("xss-chat")
    store.events_append(c, "assistant_message", {"text": XSS})
    c = chat("think-chat")
    store.events_append(c, "thinking", {"text": "weighing options", "ms": 4200, "words": 2})
    store.events_append(c, "assistant_message", {"text": "decided"})
    c = chat("long-chat")
    for i in range(60):
        store.events_append(c, "assistant_message", {"text": f"row {i} " + "word " * 30})
    c = chat("huge-chat")
    for i in range(1000):
        store.events_append(c, "assistant_message" if i % 2 else "user_message", {"text": f"event {i}"}, _commit=False)
    store._conn.commit()
    c = chat("expired-chat")
    aid = store.approvals_create(uid, c, "shell", "write", {"cmd": "rm x"}, "remove x")
    store.events_append(c, "approval_request", {"approval_id": aid, "tool": "shell",
                                                 "class": "write", "args": {}, "purpose": "remove x"})
    store.feed_add(uid, "needs_you", "Approval needed: shell", "remove x", chat_id=c,
                   important=True, ref_id=aid)


STEPS = [{"role": "assistant", "content": "All good."}]
TOOL = {"role": "assistant", "content": None, "tool_calls": [
    {"id": "c1", "function": {"name": "shell", "arguments": json.dumps({"cmd": "echo hi"})}}]}


def env_factory(group):
    if group == "approve":
        e = Env(seed=seed, steps=[TOOL, {"role": "assistant", "content": "done"}] * 6)
        # A summarizer would consume the next scripted approval response.
        e.store.settings_put(e.uid, {"policy": "cautious", "context_window": 32768})
        return e
    if group == "stream":
        return Env(seed=seed, steps=[{"role": "assistant", "content": "alpha bravo charlie " * 8}] * 8,
                   stream_delay=0.25, chunk=4)
    if group == "greet":
        return Env(seed=None, steps=[{"role": "assistant", "content": "Hello, I am your agent."}] * 3)
    if group == "isolated":
        return Env()
    if group == "dead":
        e = Env(seed=seed)
        e.store.settings_put(e.uid, {"base_url": "http://127.0.0.1:9/v1"})
        return e
    return Env(seed=seed, steps=[TOOL, {"role": "assistant", "content": "ran it"}] * 6)


def g(group):
    def deco(fn):
        fn.group = group
        return fn
    return deco


def open_chat(ctx, pg, title):
    wait_sel(pg, ".sidebar", timeout=10000, state="attached")
    if ctx.vp == "m":
        # open the drawer only if it is not already open (a second tap would
        # close it), then wait until the thread list is really on screen (#233)
        if not pg.evaluate("!!document.querySelector('.sidebar.open')"):
            pg.click(".hamburger")
        def reopen(pg):
            if not pg.evaluate("!!document.querySelector('.sidebar.open')"):
                pg.click(".hamburger")
        wait_sel(pg, f".sidebar.open .thread__title:text-is('{title}')", state="visible", timeout=15000, on_retry=reopen)
    already = pg.evaluate(
        "(t) => { const c = (state.chats || []).find((x) => x.title === t);"
        " return !!(c && state.view === 'chat' && state.chatId === c.id); }",
        title,
    )
    if already:
        pg.click(f".thread__title:text-is('{title}')")
    else:
        with pg.expect_response(
                lambda r: "/api/chats/" in r.url and "/events" in r.url and r.ok):
            pg.click(f".thread__title:text-is('{title}')")
    pg.wait_for_function(
        """(t) => {
            const c = (state.chats || []).find((x) => x.title === t);
            return !!(c && state.chatId === c.id && !filling && document.querySelector('.chat__inner'));
        }""",
        arg=title,
    )


def idle(ctx, secs=60):
    """Wait until no chat of the account is mid-turn. A check that starts a
    stream must not inherit the previous check's still-running turn."""
    end = time.time() + secs
    sess = ctx.env.session()
    while time.time() < end:
        if not any(c.get("busy") for c in sess.get(f"{ctx.env.base}/api/chats", timeout=10).json()):
            return
        time.sleep(0.5)


def send(pg, text):
    pg.fill(".composer__ta", text)
    pg.press(".composer__ta", "Enter")


def fresh_account(ctx, email):
    """Sign up through the UI as a brand-new account (no endpoint)."""
    pg = ctx.page(signed_in=False)
    wait_sel(pg, ".auth__card")
    pg.click(".auth__toggle button")
    pg.fill("#auth-email", email)
    pg.fill("#auth-pass", "journey-pass-1")
    pg.click(".auth__card .btn--primary")
    pg.wait_for_selector(".settings-layout", timeout=10000)
    return pg


# --------------------------------------------------------------------- J01
@edge("J01-E01")
def j01_e01(ctx):
    pg = ctx.page(signed_in=False)
    pg.wait_for_selector(".auth__card")
    ctx.shot(pg)
    return (pg.locator(".sidebar").count() == 0 and pg.locator("#auth-email").is_visible()
            and pg.locator("label[for=auth-email]").count() == 1, "card, labelled email, no shell")


@edge("J01-E02")
def j01_e02(ctx):
    pg = ctx.page(signed_in=False)
    pg.click(".auth__toggle button")
    h = pg.text_content(".auth__head h1")
    ac = pg.get_attribute("#auth-pass", "autocomplete")
    hint = pg.locator(".field__hint").text_content()
    ctx.shot(pg)
    return h == "Create account" and ac == "new-password" and "6" in hint, f"{h!r} {ac} {hint!r}"


@edge("J01-E03")
def j01_e03(ctx):
    pg = ctx.page(signed_in=False)
    pg.click(".auth__toggle button")
    pg.fill("#auth-email", "not-an-email"); pg.fill("#auth-pass", "abcdef")
    pg.click(".auth__card .btn--primary")
    pg.wait_for_selector(".auth__error:not([hidden])")
    txt = pg.text_content(".auth__error")
    kept = pg.input_value("#auth-email")
    ctx.shot(pg)
    return (not re.search(r"\b[45]\d\d\b|HTTP", txt) and kept == "not-an-email"
            and pg.get_attribute(".auth__error", "role") == "alert"), f"{txt!r} kept={kept!r}"


@edge("J01-E04")
def j01_e04(ctx):
    pg = fresh_account(ctx, f"e04{int(time.time()*1000)}@e.dev")
    top = pg.evaluate("document.querySelector('.settings-group').getBoundingClientRect().top")
    h = pg.locator(".settings-group h2").first.text_content()
    ctx.shot(pg)
    return h == "LLM endpoint" and top < 360, f"{h!r} top={top:.0f}"


@edge("J01-E05")
def j01_e05(ctx):
    pg = ctx.page(signed_in=False)
    pg.fill("#auth-email", ctx.env.email); pg.fill("#auth-pass", "wrong-password")
    pg.press("#auth-pass", "Enter")
    pg.wait_for_selector(".auth__error:not([hidden])")
    txt = pg.text_content(".auth__error")
    ctx.shot(pg)
    return ("invalid email or password" in txt and pg.get_attribute(".auth__error", "role") == "alert"
            and pg.input_value("#auth-email") == ctx.env.email), repr(txt)


@edge("J01-E06")
def j01_e06(ctx):
    pg = ctx.page(signed_in=False)
    pg.fill("#auth-email", ctx.env.email); pg.fill("#auth-pass", ctx.env.password)
    pg.click(".auth__card .btn--primary")
    pg.wait_for_selector(".thread.is-active", timeout=10000)
    ctx.shot(pg)
    return pg.locator(".thread.is-active .thread__title").text_content() == "Main Chat", "anchor open"


@edge("J01-E07")
def j01_e07(ctx):
    pg = fresh_account(ctx, f"e07{int(time.time()*1000)}@e.dev")
    pg.click(".tab[data-tab='chat']") if ctx.vp == "d" else pg.click(".tab[data-tab='chat']")
    pg.wait_for_selector(".composer__ta", timeout=8000)
    pg.wait_for_selector(".setup-banner", timeout=4000)
    ok = pg.locator(".setup-banner button").count() == 1
    ctx.shot(pg)
    return ok, "setup banner with a Settings button"


@edge("J01-E08")
def j01_e08(ctx):
    pg = fresh_account(ctx, f"e08{int(time.time()*1000)}@e.dev")
    pg.click(".tab[data-tab='chat']")
    pg.wait_for_selector(".composer__ta")
    send(pg, "hello")
    pg.wait_for_selector(".bubble--error", timeout=10000)
    fix = pg.locator(".bubble--error .bubble__fix").count()
    txt = pg.text_content(".bubble--error .b__body")
    ctx.shot(pg)
    return fix == 1 and "Settings" in txt, repr(txt[:80])


@edge("J01-E09")
def j01_e09(ctx):
    pg = fresh_account(ctx, f"e09{int(time.time()*1000)}@e.dev")
    pg.fill("#set-1", f"http://127.0.0.1:{ctx.env.fake_port}/v1")
    pg.fill("#set-3", "fake")
    pg.click(".settings-group .btn--primary >> text=Save")
    pg.wait_for_selector(".toast:has-text('saved')", timeout=6000)
    pg.click(".tab[data-tab='chat']")
    pg.wait_for_selector(".composer__ta")
    ctx.shot(pg)
    return pg.locator(".setup-banner").count() == 0, "banner gone once an endpoint is saved"


@edge("J01-E11")
def j01_e11(ctx):
    pg = ctx.page(signed_in=False)
    pg.fill("#auth-email", ctx.env.email); pg.fill("#auth-pass", ctx.env.password)
    pg.press("#auth-pass", "Enter")
    pg.wait_for_selector(".sidebar", timeout=10000)
    return True, "Enter submitted"


@edge("J01-E12", vps=("m",))
def j01_e12(ctx):
    pg = ctx.page(signed_in=False)
    # DOMContentLoaded can precede the signed-out account response.
    email = pg.locator("#auth-email")
    email.wait_for(state="visible")
    sw = pg.evaluate("document.documentElement.scrollWidth")
    h = email.evaluate("field => field.getBoundingClientRect().height")
    ctx.shot(pg)
    return sw <= 375 and h >= 44, f"scrollWidth={sw} input h={h:.0f}"


@edge("J01-E10", vps=("d",))
@g("greet")
def j01_e10(ctx):
    pg = ctx.page()
    pg.wait_for_selector(".bubble--agent", timeout=15000)
    time.sleep(1.5)
    n1 = pg.locator(".bubble--agent").count()
    pg.reload(); pg.wait_for_selector(".bubble--agent"); time.sleep(2.5)
    n2 = pg.locator(".bubble--agent").count()
    ctx.shot(pg)
    return n1 == 1 and n2 == 1, f"before reload {n1}, after {n2}"


@edge("J01-E16", vps=("d", "m"))
@g("isolated")
def j01_e16(ctx):
    return extra.onboarding(ctx)


# --------------------------------------------------------------------- J02
def attempts(pg):
    return pg.evaluate("window.__ws.attempts")


@edge("J02-E01", vps=("d",))
def j02_e01(ctx):
    pg = ctx.page(init=FAKE_WS + "window.__ws.mode='fail';", clock=True)
    pg.wait_for_selector(".sidebar")
    pg.clock.run_for(40000)
    at = attempts(pg)
    # Time the wait from the simulated close, excluding the fake socket's
    # own timer. Five waits always fit in 40 s even at +20% (36 s).
    # Six never fit even at -20% (48 s). Independent jitter means the
    # ratio of the first two waits can be as low as 1600/1200.
    gaps = [b["t"] - a["closed"] for a, b in zip(at, at[1:])]
    ladder = (1000, 2000, 4000, 8000, 15000)
    timing = len(gaps) == len(ladder) and all(
        0.8 * base <= gap <= 1.2 * base for gap, base in zip(gaps, ladder)
    )
    ctx.shot(pg)
    banner = pg.text_content("#conn-banner") or ""
    return (timing and "reconnecting" in banner), f"{len(at)} attempts gaps={[round(x) for x in gaps]}"


@edge("J02-E02", vps=("d",))
def j02_e02(ctx):
    pg = ctx.page(init=FAKE_WS, clock=True)
    pg.wait_for_selector(".bubble", timeout=8000)
    pg.wait_for_function("state.ws?.readyState === 1", timeout=8000)
    # The server's close handshake is real I/O, not part of Playwright's
    # fake clock. Start the 1500ms clock window at the actual close event.
    pg.evaluate("""() => {
        window.__ws.closeMark = null;
        state.ws.addEventListener('close', () => {
            window.__ws.closeMark = {
                t: Date.now(), count: window.__ws.attempts.length,
                seq: maxSeq(state.chatId)
            };
        }, {once: true});
    }""")
    pg.evaluate("state.ws.close()")
    try:
        pg.wait_for_function("window.__ws.closeMark !== null", timeout=8000)
    except PlaywrightTimeout:
        return False, f"close event not received; {len(attempts(pg))} attempts"
    mark = pg.evaluate("window.__ws.closeMark")
    pg.clock.run_for(1500)
    at = attempts(pg)
    if len(at) <= mark["count"]:
        return False, f"no reconnect within 1500ms of close; {len(at)} attempts"
    attempt = at[mark["count"]]
    gap = attempt["t"] - mark["t"]
    after = parse_qs(urlsplit(attempt["url"]).query).get("after")
    # Opening the real socket is likewise real I/O. Await the actual banner
    # transition separately; it must not excuse a late reconnect attempt.
    try:
        pg.wait_for_function("""state.ws?.readyState === 1 &&
            document.getElementById('conn-banner')?.hidden""", timeout=8000)
        hidden = True
    except PlaywrightTimeout:
        hidden = False
    ok = (0 <= gap <= 1500 and mark["seq"] > 0
          and after == [str(mark["seq"])] and hidden)
    return ok, (f"{len(at)} attempts; close-to-reconnect={gap:.0f}ms; "
                f"after={after}, expected={mark['seq']}; banner hidden={hidden}")


@edge("J02-E03", vps=("d",))
def j02_e03(ctx):
    pg = ctx.page(init=FAKE_WS + "window.__ws.mode='fail';window.__ws.code=4401;", clock=True)
    pg.wait_for_selector(".auth__card", timeout=8000)
    pg.clock.run_for(30000)
    note = pg.text_content(".auth__error") or ""
    ctx.shot(pg)
    return len(attempts(pg)) == 1 and "session ended" in note, f"{len(attempts(pg))} attempt, {note!r}"


@edge("J02-E04", vps=("d",))
def j02_e04(ctx):
    pg = ctx.page(init=FAKE_WS + "window.__ws.mode='chat';", clock=True)
    pg.wait_for_selector(".sidebar")
    side = ctx.env.store.chat_create(ctx.env.uid, "gone-chat", "side")["id"]
    ctx.env.store.events_append(side, "user_message", {"text": "q"})
    pg.reload(); pg.wait_for_selector(".sidebar")
    pg.evaluate(f"window.__ws.dead={side}")
    pg.click(".thread__title:text-is('gone-chat')")
    pg.clock.run_for(2000); pg.wait_for_timeout(700)
    act = pg.text_content(".thread.is-active .thread__title")
    toast = pg.locator(".toast").all_text_contents()
    return act == "Main Chat" and any("no longer exists" in t for t in toast), f"{act} {toast}"


@edge("J02-E05", vps=("d",))
def j02_e05(ctx):
    pg = ctx.page(clock=True)
    pg.wait_for_selector(".sidebar")
    pg.route("**/api/approvals", lambda r: r.fulfill(status=401, body='{"detail":"not signed in"}',
                                                    headers={"content-type": "application/json"}))
    pg.clock.run_for(9000); pg.wait_for_timeout(800)
    ok = pg.locator(".auth__card").count() == 1
    note = pg.text_content(".auth__error") or ""
    ctx.shot(pg)
    return ok and "session ended" in note, f"{note!r}"


@edge("J02-E06", vps=("d",))
def j02_e06(ctx):
    pg = ctx.page()
    pg.wait_for_selector(".sidebar")
    pg.route("**/api/feed*", lambda r: r.fulfill(status=500, body='{"detail":"internal error"}',
                                                headers={"content-type": "application/json"}))
    pg.click(".tab[data-tab='feed']")
    pg.wait_for_selector(".toast--error", timeout=6000)
    txt = pg.text_content(".toast--error")
    return "internal error" in txt and not re.search(r"Traceback|File \"", txt), repr(txt)


@edge("J02-E07", vps=("d",))
def j02_e07(ctx):
    pg = ctx.page()
    pg.wait_for_selector(".sidebar")
    pg.route("**/api/feed*", lambda r: r.abort("connectionrefused"))
    pg.click(".tab[data-tab='feed']")
    pg.wait_for_selector(".toast--error", timeout=6000)
    txt = pg.text_content(".toast--error")
    return "reach the server" in txt, repr(txt)


@edge("J02-E08", vps=("d",))
def j02_e08(ctx):
    pg = ctx.page(init=FAKE_WS + "window.__ws.mode='fail';", clock=True)
    pg.wait_for_selector(".composer__ta")
    pg.fill(".composer__ta", "draft that must survive")
    pg.press(".composer__ta", "Enter")
    # The outbox contract: never silent, never lost -- the message waits on
    # the device as a row that says so, and the composer is free again.
    pg.wait_for_selector(".queued-row--offline:has-text('draft that must survive')",
                         timeout=4000)
    meta = pg.text_content(".queued-row--offline .queued-row__meta") or ""
    stored = pg.evaluate("localStorage.getItem('tb-outbox') || ''")
    free = pg.input_value(".composer__ta") == ""
    return ("waiting for a connection" in meta and "draft that must survive" in stored
            and free), f"{meta!r} free={free}"


@edge("J02-E09", vps=("d",))
def j02_e09(ctx):
    pg = ctx.page(init=FAKE_WS + "window.__ws.mode='fail';", clock=True)
    pg.wait_for_selector(".sidebar")
    pg.clock.run_for(40000)
    before = len(attempts(pg))
    pg.evaluate("window.__ws.mode='real'")
    pg.evaluate("window.dispatchEvent(new Event('online'))")
    pg.wait_for_timeout(1200)
    hidden = pg.evaluate("document.getElementById('conn-banner').hidden")
    return len(attempts(pg)) == before + 1 and hidden, f"{before} -> {len(attempts(pg))}"


@edge("J02-E11", vps=("d",))
def j02_e11(ctx):
    pg = ctx.page()
    pg.wait_for_selector(".bubble")
    pg.click("text=Sign out")
    other = requests.post(f"{ctx.env.base}/api/register", json={"email": f"b{int(time.time()*1000)}@e.dev",
                                                             "password": "journey-pass-1"}, timeout=10)
    em = json.loads(other.text)["email"]
    pg.fill("#auth-email", em); pg.fill("#auth-pass", "journey-pass-1"); pg.press("#auth-pass", "Enter")
    pg.wait_for_selector(".sidebar", timeout=10000); pg.wait_for_timeout(900)
    body = pg.text_content("body")
    ctx.shot(pg)
    return "Welcome back" not in body and "md-chat" not in body, "no trace of the first account"




@edge("J02-E10", vps=("d", "m"))
@g("isolated")
def j02_e10(ctx):
    return extra.restart_mid_turn(ctx)


# --------------------------------------------------------------------- J03
@edge("J03-E01")
def j03_e01(ctx):
    pg = ctx.page(); ta = pg.locator(".composer__ta")
    # The composer is drawn before the socket opens and the history loads. A
    # message sent earlier is kept and delivered, but this times a ready chat.
    pg.wait_for_function("""() => state.ws?.readyState === 1 && !filling
        && document.querySelector('.chat-start, .chat__inner > *')""", timeout=30000)
    text = f"journey hello {ctx.vp}"    # both sizes share a chat: only this one's message counts
    mine = pg.locator(".bubble--user", has_text=text)
    ta.fill(text)
    ta.dispatch_event("keydown", {"key": "Enter", "isComposing": True})
    composing = ta.input_value() == text and mine.count() == 0
    t0 = time.time(); ta.press("Enter")
    try:
        mine.wait_for(timeout=2000)
    except PlaywrightTimeout:
        return False, f"no bubble for this message in 2 s, draft kept while composing={composing}"
    dt = time.time() - t0
    cleared = ta.input_value() == ""
    ctx.shot(pg)
    return (composing and cleared and mine.count() == 1 and dt < 1.0,
            f"own bubble in {dt*1000:.0f} ms, composer cleared={cleared}, draft kept while composing={composing}")


@edge("J03-E02", vps=("d",))
@g("stream")
def j03_e02(ctx):
    pg = ctx.page(); pg.wait_for_selector(".composer__ta")
    send(pg, "stream please")
    pg.wait_for_selector(".bubble--stream", timeout=8000)
    stop = pg.evaluate("document.querySelector('.composer__send').classList.contains('composer__stop')")
    ctx.shot(pg, "streaming")
    return stop, "live bubble + Stop button"


@edge("J03-E03", vps=("d",))
@g("stream")
def j03_e03(ctx):
    idle(ctx)
    ctx.env.reset_llm()
    pg = ctx.page(); pg.wait_for_selector(".composer__ta")
    before = pg.locator(".bubble--agent").count()
    send(pg, "finish please")
    # the NEW reply: one more agent bubble than before the send, none streaming
    pg.wait_for_function(f"!document.querySelector('.bubble--stream') && document.querySelectorAll('.bubble--agent').length >= {before + 1}", timeout=40000)
    last = pg.locator(".bubble--agent .b__body").last.text_content()
    n_stream = pg.locator(".bubble--stream").count()
    return "alpha bravo" in last and n_stream == 0, f"stream bubbles left={n_stream}"


@edge("J03-E04", vps=("d",))
@g("stream")
def j03_e04(ctx):
    idle(ctx)
    ctx.env.reset_llm()
    pg = ctx.page(); pg.wait_for_selector(".composer__ta")
    send(pg, "stop me")
    pg.wait_for_selector(".bubble--stream", timeout=8000)
    t0 = time.time()
    pg.click(".composer__send")
    pg.wait_for_function("!document.querySelector('.composer__send').classList.contains('composer__stop')", timeout=8000)
    dt = time.time() - t0
    txt = pg.locator(".bubble--agent .b__body, .bubble--system .b__body").last.text_content()
    ctx.shot(pg)
    return dt < 4 and "Stopped" in txt, f"freed in {dt:.1f}s, last row {txt[:30]!r}"


@edge("J03-E05", vps=("d",))
@g("stream")
def j03_e05(ctx):
    idle(ctx)
    ctx.env.reset_llm()
    pg = ctx.page(); pg.wait_for_selector(".composer__ta")
    send(pg, "first")
    pg.wait_for_selector(".bubble--stream", timeout=8000)
    send(pg, "second")
    pg.wait_for_selector(".queued-row button >> nth=1", timeout=8000)   # the row, with both its buttons
    btns = pg.locator(".queued-row button").all_text_contents()
    ctx.shot(pg)
    return len(btns) >= 2, str(btns)


@edge("J03-E06", vps=("d",))
def j03_e06(ctx):
    idle(ctx)
    ctx.env.reset_llm()
    pg = ctx.page(); pg.wait_for_selector(".composer__ta")
    send(pg, "do the thing")
    pg.wait_for_selector(".actgroup", timeout=20000)
    ctx.shot(pg)
    return pg.locator(".actgroup").count() >= 1, "tool calls fold into one group"


@edge("J03-E08", vps=("d",))
def j03_e08(ctx):
    pg = ctx.page(); open_chat(ctx, pg, "think-chat")
    pg.wait_for_function(
        "() => document.querySelectorAll('.chat__inner details.think:not(.think--stream)').length === 1")
    det = pg.locator(".chat__inner details.think:not(.think--stream)")
    n = det.count()
    opened = det.first.get_attribute("open")
    txt = det.first.locator("summary").text_content()
    ctx.shot(pg)
    ok = n == 1 and opened is None and "Thought for" in txt
    return ok, f"count={n} open={opened!r} label={txt!r}"


@edge("J03-E09")
def j03_e09(ctx):
    pg = ctx.page(); open_chat(ctx, pg, "md-chat")
    pg.wait_for_selector("table.md__tbl")
    m = pg.evaluate("""() => { const t = document.querySelector('table.md__tbl');
      const th = t.querySelector('th'); const q = document.querySelector('blockquote.md__bq');
      const pre = document.querySelector('pre.codeblock'); const b = pre.closest('.bubble').getBoundingClientRect();
      const pr = pre.getBoundingClientRect();
      return { tblBorder: getComputedStyle(t).borderTopWidth, thBg: getComputedStyle(th).backgroundColor,
               bqBar: getComputedStyle(q).borderLeftWidth, preIn: pr.right <= b.right + 1,
               sw: document.scrollingElement.scrollWidth, iw: innerWidth }; }""")
    ctx.shot(pg)
    ok = (m["tblBorder"] != "0px" and m["thBg"] != "rgba(0, 0, 0, 0)" and m["bqBar"] == "3px"
          and m["preIn"] and m["sw"] <= m["iw"])
    return ok, json.dumps(m)


@edge("J03-E10", vps=("d",))
@g("dead")
def j03_e10(ctx):
    pg = ctx.page(); pg.wait_for_selector(".composer__ta")
    send(pg, "anyone there")
    pg.wait_for_selector(".bubble--error", timeout=15000)
    txt = pg.text_content(".bubble--error .b__body")
    fix = pg.locator(".bubble--error .bubble__fix").count()
    ctx.shot(pg)
    return "Couldn't reach" in txt and "Settings" in txt and fix == 1, repr(txt[:100])


@edge("J03-E13")
def j03_e13(ctx):
    pg = ctx.page(); open_chat(ctx, pg, "long-chat")
    pg.wait_for_selector(".bubble"); pg.wait_for_timeout(500)
    pg.evaluate("document.querySelector('.content').scrollTop = 0"); pg.wait_for_timeout(400)
    shown = pg.evaluate("!document.querySelector('.newmsg').hidden")
    pg.click(".newmsg"); pg.wait_for_timeout(400)
    dist = pg.evaluate("(() => { const c = document.querySelector('.content'); return c.scrollHeight - c.scrollTop - c.clientHeight; })()")
    ctx.shot(pg)
    return shown and dist < 60, f"pill shown={shown}, bottom distance after click={dist:.0f}"


@edge("J03-E14")
def j03_e14(ctx):
    pg = ctx.page(); pg.wait_for_selector(".composer__ta")
    pg.wait_for_selector(".bubble", timeout=5000)
    # history paints in chunks: count only once it has finished, or late
    # seeded bubbles look like "sent" ones (#233)
    pg.wait_for_function("typeof filling !== 'undefined' && !filling")
    before = pg.locator(".bubble--user").count()
    pg.click(".composer__ta"); pg.keyboard.type("a"); pg.keyboard.press("Shift+Enter"); pg.keyboard.type("b")
    v = pg.input_value(".composer__ta")
    for _ in range(14):
        pg.keyboard.press("Shift+Enter"); pg.keyboard.type("more")
    h = pg.evaluate("document.querySelector('.composer__ta').getBoundingClientRect().height")
    users = pg.locator(".bubble--user").count()
    return v == "a\nb" and users == before and h <= 175, f"value={v!r} h={h:.0f} sent={users - before}"


@edge("J03-E15", vps=("d",))
def j03_e15(ctx):
    pg = ctx.page(); open_chat(ctx, pg, "think-chat")
    pg.context.grant_permissions(["clipboard-read", "clipboard-write"])
    btn = pg.locator(".bubble--agent .copybtn").last
    btn.click(); pg.wait_for_timeout(300)
    label = btn.text_content()
    clip = pg.evaluate("navigator.clipboard.readText()")
    return label == "Copied" and clip == "decided", f"{label!r} {clip!r}"


@edge("J03-E16", vps=("d",))
def j03_e16(ctx):
    pg = ctx.page(); pg.wait_for_selector(".composer__ta")
    pg.click(".chatbar button")
    pg.wait_for_selector(".overlay", timeout=3000)
    ctx.shot(pg)
    pg.keyboard.press("Escape"); pg.wait_for_timeout(300)
    return pg.locator(".overlay").count() == 0, "overlay opens and Esc closes"


@edge("J03-E17", vps=("d",))
def j03_e17(ctx):
    pg = ctx.page(init="window.__lt=[];new PerformanceObserver(l=>l.getEntries().forEach(e=>window.__lt.push(e.duration))).observe({type:'longtask',buffered:true});")
    open_chat(ctx, pg, "huge-chat")
    pg.wait_for_function("document.querySelectorAll('.bubble').length >= 900", timeout=20000)
    worst = pg.evaluate("Math.max(0, ...window.__lt)")
    return worst <= 400, f"worst long task {worst:.0f} ms over 1000 events"


@edge("J03-E18")
def j03_e18(ctx):
    pg = ctx.page(); open_chat(ctx, pg, "xss-chat")
    pg.wait_for_selector(".bubble--agent")
    ran = pg.evaluate("window.__xss === 1")
    injected = pg.locator(".bubble--agent img").count() + pg.locator(".bubble--agent b").count()
    shown = pg.text_content(".bubble--agent .b__body")
    ctx.shot(pg)
    return (not ran) and injected == 0 and "<img" in shown, f"ran={ran} injected={injected}"


@edge("J03-E11", vps=("d", "m"))
def j03_e11(ctx):
    pg = ctx.page(); pg.wait_for_selector(".composer__ta")
    png = PNG_1X1
    pg.set_input_files(".composer__file", files=[{"name": "dot.png", "mimeType": "image/png", "buffer": png}])
    pg.wait_for_selector(".attach-chip:has-text('dot.png')", timeout=12000)
    ctx.shot(pg)
    return pg.locator(".attach-chip__x").count() == 1, "chip with name and remove control"


@edge("J03-E12", vps=("d", "m"))
def j03_e12(ctx):
    ctx.env.reset_llm()
    pg = ctx.page(); pg.wait_for_selector(".composer__ta")
    png = PNG_1X1
    pg.set_input_files(".composer__file", files=[{"name": "dot.png", "mimeType": "image/png", "buffer": png}])
    pg.wait_for_selector(".attach-chip:has-text('dot.png')", timeout=12000)
    send(pg, "see attached")
    pg.wait_for_selector(".bubble--user .b__attach img", timeout=12000)
    pg.wait_for_function("document.querySelector('.bubble--user .b__attach img').naturalWidth > 0", timeout=8000)
    pg.click(".bubble--user .b__attach img"); pg.wait_for_selector(".lightbox", timeout=3000)
    pg.keyboard.press("Escape"); pg.wait_for_timeout(300)
    left = pg.locator(".lightbox").count()
    return left == 0, f"lightbox after Esc: {left}"




@edge("J03-E07", vps=("d", "m"))
@g("isolated")
def j03_e07(ctx):
    return extra.tool_expand(ctx)


# --------------------------------------------------------------------- J04
def ask(ctx, pg, text="run it"):
    ctx.env.reset_llm()
    wait_sel(pg, ".composer__ta")
    send(pg, text)
    pg.wait_for_selector(".approval:not(.approval--resolved) .btn", timeout=20000)


def tool_results(ctx):
    s = ctx.env.session()
    out = []
    for c in s.get(f"{ctx.env.base}/api/chats", timeout=10).json():
        for e in s.get(f"{ctx.env.base}/api/chats/{c['id']}/events?after=0", timeout=10).json():
            if e["type"] == "tool_result":
                out.append(e["payload"])
    return out


@edge("J04-E01", vps=("d",))
@g("approve")
def j04_e01(ctx):
    pg = ctx.page(); ask(ctx, pg)
    ctx.shot(pg, "card")
    pg.click(".approval .btn--primary")
    pg.wait_for_selector(".approval--resolved", timeout=6000)
    pg.wait_for_function("document.querySelectorAll('.tool__head').length >= 2", timeout=20000)
    # Do not reset the fake provider for E02 during the first turn.
    pg.wait_for_function("document.querySelector('.composer__send:not(.composer__stop)')", timeout=20000)
    res = tool_results(ctx)
    ran = any(r.get("ok") and "user denied" not in str(r.get("output")) for r in res)
    return ran and "allowed" in pg.text_content(".approval--resolved"), f"tool results {[r.get('ok') for r in res]}"


@edge("J04-E02", vps=("d",))
@g("approve")
def j04_e02(ctx):
    seq = ctx.env.store.events_last_seq(ctx.env.chat)
    pg = ctx.page(); ask(ctx, pg, "run it again")
    pg.click(".approval:not(.approval--resolved) .btn--danger-ghost")
    pg.wait_for_function("document.querySelectorAll('.approval--resolved').length >= 2", timeout=20000)
    pg.wait_for_function("document.querySelector('.composer__send:not(.composer__stop)')", timeout=20000)
    events = ctx.env.store.events_after(ctx.env.chat, seq)
    turn = next((i for i, ev in enumerate(events)
                 if ev["type"] == "user_message" and ev["payload"].get("text") == "run it again"), None)
    denied = turn is not None and any(
        ev["type"] == "tool_result" and not ev["payload"].get("ok")
        and ev["payload"].get("output") == "user denied" for ev in events[turn + 1:])
    return denied, "the agent was told 'user denied'"


@edge("J04-E03", vps=("d",))
@g("approve")
def j04_e03(ctx):
    pg = ctx.page(); ask(ctx, pg, "always run")
    pg.click(".approval:not(.approval--resolved) .btn--ghost")
    pg.wait_for_function("document.querySelector('.composer__send:not(.composer__stop)')", timeout=25000)
    n0 = len(ctx.env.session().get(f"{ctx.env.base}/api/approvals", timeout=10).json())
    ctx.env.reset_llm(); send(pg, "again")
    pg.wait_for_function("document.querySelectorAll('.tool__head').length >= 8", timeout=25000)
    n1 = len(ctx.env.session().get(f"{ctx.env.base}/api/approvals", timeout=10).json())
    # an "always" grant outlives this check and would silence every later
    # approval in the group: revoke it so the next checks see a card again
    with ctx.env.store._lock:
        ctx.env.store._conn.execute("DELETE FROM grants")
        ctx.env.store._conn.commit()
    return n1 == n0, f"approvals {n0} -> {n1}"


@edge("J04-E04", vps=("d",))
@g("approve")
def j04_e04(ctx):
    pg = ctx.page(); ask(ctx, pg, "badge test")
    pg.click(".tab[data-tab='feed']")
    pg.wait_for_function("document.title.startsWith('(')", timeout=14000)
    badge = pg.evaluate("document.querySelector('[data-tab=approvals] .tab__badge').textContent")
    ctx.shot(pg)
    return int(badge) >= 1, f"badge {badge}, title {pg.title()!r}"


@edge("J04-E05", vps=("d",))
@g("approve")
def j04_e05(ctx):
    pg = ctx.page()
    pg.wait_for_selector(".sidebar")
    pg.click(".tab[data-tab='approvals']"); pg.wait_for_selector(".list-item")
    first = pg.locator(".list-item").first
    pending = [a for a in ctx.env.store.approvals_list(ctx.env.uid) if a["status"] == "pending"]
    if not pending or not first.locator(".chip--pending").is_visible():
        return False, "first row is not pending"
    target = max(pending, key=lambda a: a["id"])
    first.locator(".btn--primary").click()
    first.locator(".chip--allow").wait_for(state="visible", timeout=10000)
    ctx.shot(pg, "history")
    saved = next(a for a in ctx.env.store.approvals_list(ctx.env.uid) if a["id"] == target["id"])
    history = (saved["status"] == "resolved" and saved["decision"] == "allow_once"
               and first.locator(".chip--allow").inner_text() == "allowed"
               and first.locator(".approval__actions").count() == 0)
    pg.locator(f'.thread[data-chat-id="{target["chat_id"]}"] .thread__title').click(timeout=10000)
    card = pg.locator(f'.approval--resolved[data-approval-id="{target["id"]}"]')
    card.locator(".chip--allow").wait_for(state="visible", timeout=10000)
    ctx.shot(pg)
    settled = card.locator(".chip--allow").inner_text() == "allowed" and not card.locator("button").count()
    return history and settled, f"pending first, history={history}, chat resolved={settled}"


@edge("J04-E06", vps=("d",))
@g("approve")
def j04_e06(ctx):
    pg = ctx.page(); pg.wait_for_selector(".sidebar")
    pg.click(".tab[data-tab='approvals']"); pg.wait_for_selector(".list-item")
    for _ in range(6):
        b = pg.locator(".list-item .chip--pending")
        if b.count() == 0:
            break
        pg.locator(".list-item .btn--danger-ghost").first.click(); pg.wait_for_timeout(500)
    pg.wait_for_timeout(9000)
    hidden = pg.evaluate("document.querySelector('[data-tab=approvals] .tab__badge') === null || document.querySelector('[data-tab=approvals] .tab__badge').hidden")
    return hidden, "badge hidden after the last pending decision"


@edge("J04-E07", vps=("d",))
@g("approve")
def j04_e07(ctx):
    pg = ctx.page(); ask(ctx, pg, "stop while waiting")
    pg.click(".composer__send")
    pg.wait_for_function("document.querySelector('.composer__send:not(.composer__stop)')", timeout=8000)
    cards = pg.locator(".approval--resolved").count()
    return cards >= 1, f"{cards} card(s) settled after Stop"


@edge("J04-E08")
def j04_e08(ctx):
    pg = ctx.page(); open_chat(ctx, pg, "expired-chat")
    pg.wait_for_selector(".approval", timeout=6000)
    btn = pg.locator(".approval .btn").count()
    chip = pg.locator(".approval .chip--expired").count()
    ctx.shot(pg)
    return btn == 0 and chip == 1, f"live buttons={btn} expired chip={chip}"


@edge("J04-E10", vps=("m",))
@g("approve")
def j04_e10(ctx):
    pg = ctx.page(); ask(ctx, pg, "phone approval")
    buttons = pg.locator(".approval:not(.approval--resolved) .btn")
    boxes = buttons.evaluate_all("""els => els.map(b => {
      const {left, right, width, height} = b.getBoundingClientRect();
      return [left, right, width, height];
    })""")
    ctx.shot(pg)
    ok = len(boxes) == 3 and all(
        buttons.nth(i).is_visible() and left >= 0 and right <= 375 and min(w, h) >= 44
        for i, (left, right, w, h) in enumerate(boxes))
    return ok and pg.evaluate("document.documentElement.scrollWidth <= innerWidth"), str(boxes)


@edge("J04-E11", vps=("d",))
@g("approve")
def j04_e11(ctx):
    pg = ctx.page(); ask(ctx, pg, "keyboard approval")
    pg.focus(".approval:not(.approval--resolved) .btn--danger-ghost")
    pg.keyboard.press("Tab")
    pg.keyboard.press("Enter")
    pg.wait_for_selector(".approval--resolved", timeout=6000)
    return pg.locator(".approval--resolved").count() >= 1, "Tab to Allow then Enter resolved the card"


@edge("J04-E09", vps=("d",))
@g("approve")
def j04_e09(ctx):
    # An approval is a notification: it lives in its chat and the Approvals
    # tab, never in the Feed (which holds researched posts only), and opening
    # Feed leaves the approval pending.
    pg = ctx.page(); ask(ctx, pg, "feed route")
    pg.click(".tab[data-tab='feed']"); pg.wait_for_timeout(1200)
    in_feed = pg.locator(".feed-row[data-kind='needs_you']").count()
    feed_badge = pg.locator("[data-tab='feed'] .tab__badge:visible").count()
    appr_badge = pg.evaluate("(document.querySelector('[data-tab=approvals] .tab__badge')||{}).textContent||''")
    pg.click(".tab[data-tab='approvals']")
    pg.wait_for_selector(".list-item .chip--pending", timeout=8000)
    still_pending = pg.locator(".list-item .chip--pending").count() >= 1
    ctx.shot(pg)
    return in_feed == 0 and feed_badge == 0 and appr_badge.strip() not in ("", "0") and still_pending, \
        f"feed needs_you rows={in_feed} feed badge={feed_badge} approvals badge={appr_badge!r} pending={still_pending}"


@edge("J03-E25", vps=("d",))
@g("isolated")
def j03_e25(ctx):
    return extra.image_replay(ctx)


@edge("J03-E26", vps=("d", "m"))
@g("isolated")
def j03_e26(ctx):
    return extra.progress_copy(ctx)


@edge("J03-E27", vps=("d", "m"))
@g("isolated")
def j03_e27(ctx):
    return extra.frame_pixels(ctx)


not_run({eid: "owned by tests/test_journeys_backlog.py" for eid in (
    "J01-E13", "J01-E14", "J01-E15",
    "J02-E12", "J02-E13",
    "J03-E19", "J03-E20", "J03-E21", "J03-E22", "J03-E23",
)})
not_run({"J03-E24": "owned by tests/test_external_links_ui.py"})
not_run({"J03-E29": "owned by tests/test_extension_management.py"})
not_run({eid: "owned by tests/test_journeys_rewind.py" for eid in (
    "J03-E30", "J03-E31", "J03-E32", "J03-E33", "J03-E34")})
not_run({"J03-E28": "owned by tests/test_extension_safe_ui.py"})
not_run({eid: "owned by tests/test_chat_delegation_ui.py" for eid in ("J03-E35", "J03-E36")})


if __name__ == "__main__":
    import sys
    sys.exit(run(env_factory, ("J01-", "J02-", "J03-", "J04-")))
