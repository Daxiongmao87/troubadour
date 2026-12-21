"""gh #65 acceptance test, as written in the issue: two clients, one of
them NOT on the chat the turn runs on, plus a reconnect assertion.

    1. Run a turn where the agent calls identity.set {name, avatar} in
       chat X.
    2. Assert client B's .avatar__circle repaints WITHOUT a reload, and
       /api/me from a third fresh client agrees.
    3. Kill B's socket and let it reconnect; assert the avatar still
       matches the DB after the transcript replay.

Step 3 fails by construction for anything event-only: ``identity_updated``
is transient, so a reconnect replays no identity row. So the client whose
reconnect is asserted here (C) is a page whose socket is DOWN across the
change -- no broadcast can reach it, and only the 8-second shell poll
re-reading /api/me (fix B) can heal it. That is the strictest client there
is, and it is what the issue's step 3 is really about.

Fix A (server/engine.py -> server/fanout.py) repaints B instantly; the
two fixes are deliberately tested apart so a regression in either one
shows up as one FAIL and not as a mystery.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. Drives real
Chromium against a real server with a scripted LLM (tests/journey_kit).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.journey_kit import Env  # noqa: E402
from tests._png import PNG_1X1  # noqa: E402
NEW_NAME = "Vigil"
# Env boots a private database, so the seeded avatar is attachment 1 in
# it. Asserted below rather than trusted.
ATT_ID = 1
STEPS = [
    {"tool_calls": [{"name": "identity.set",
                     "arguments": json.dumps({"name": NEW_NAME,
                                              "avatar_attachment_id": ATT_ID})}]},
    {"content": "renamed myself"},
]
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), str(detail)[:200]))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


def seed(store, uid, main_chat):
    """One upload usable as an avatar, plus two side chats.

    B sits on one and C on the other, so neither page holds the socket of
    the chat the turn runs in -- which is the whole defect."""
    store.claim_greeting(uid)
    up_root = Path(os.environ.get("TROUBADOUR_UPLOAD_ROOT")
                   or (Path(store._db_path).parent / "uploads"))
    (up_root / str(uid)).mkdir(parents=True, exist_ok=True)
    rel = f"{uid}/avatar.png"
    (up_root / rel).write_bytes(PNG_1X1)
    att = store.attachment_add(uid, main_chat, "avatar.png", "image/png",
                               len(PNG_1X1), rel)
    seed.att_id = att["id"]
    seed.chat_b = store.chat_create(uid, "second tab", "side")["id"]
    seed.chat_c = store.chat_create(uid, "phone", "side")["id"]


def header_state(page):
    """What the top-right avatar actually shows, read out of the DOM."""
    return page.evaluate("""() => {
      const img = document.querySelector('.avatar__circle img');
      return {
        name: document.querySelector('.avatar__name')?.textContent || '',
        src: img ? (img.getAttribute('src') || '') : '',
        loaded: img ? (img.complete && img.naturalWidth > 0) : false,
        left: window.__left || 0,
      };
    }""")


def wait_header(page, want: str, timeout_ms: int):
    """Wait for the header to show ``want``, deterministically where possible.

    paintAgentIdentity sets ``window.__identityHealed`` on every real repaint,
    so the wait is a Playwright wait_for_function on that signal instead of a
    fixed-interval loop -- this suite waits on an 8-second shell poll, and a
    wall-clock loop is the most CI-contention-sensitive thing in the file.
    The DOM is then read ONCE and returned, so a failure still reports what is
    painted (the signal proves the code ran; only the DOM proves the header is
    right). If the signal never appears the DOM read still runs, so a real
    regression reports a stale header rather than a TimeoutError.
    """
    try:
        page.wait_for_function(
            "want => window.__identityHealed === want", arg=want,
            timeout=timeout_ms)
    except Exception:  # noqa: BLE001 - the FAIL below carries the real detail
        pass
    return header_state(page)


def main() -> int:
    env = Env(seed=seed, steps=STEPS).start()
    try:
        check("control: the seeded avatar is the attachment the script names",
              seed.att_id == ATT_ID, f"seeded={seed.att_id} script={ATT_ID}")
        with sync_playwright() as pw:
            browser = pw.chromium.launch()

            def page_on(chat_id):
                ctx = browser.new_context(viewport={"width": 1280, "height": 800},
                                          service_workers="block")
                ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                                  "url": env.base}])
                pg = ctx.new_page()
                pg.goto(f"{env.base}/#chat/{chat_id}", wait_until="domcontentloaded")
                pg.wait_for_selector(".avatar__name", timeout=20000)
                # A reload would be cheating: catch it and say so.
                pg.evaluate("window.__left = 0;"
                            "addEventListener('pagehide', () => window.__left = 1);")
                return ctx, pg

            ctx_a, page_a = page_on(env.chat)     # A: where the turn runs
            ctx_b, page_b = page_on(seed.chat_b)  # B: another chat, another tab
            ctx_c, page_c = page_on(seed.chat_c)  # C: the socket that is down

            check("control: client A holds the socket of the chat it fires in",
                  page_a.evaluate(f"!!state.ws && state.ws.readyState === 1"
                                  f" && state.chatId === {env.chat}"),
                  str(page_a.evaluate("state.chatId")))
            check("control: client B's live socket is on a DIFFERENT chat",
                  page_b.evaluate(f"!!state.ws && state.ws.readyState === 1"
                                  f" && state.chatId === {seed.chat_b}"
                                  f" && state.chatId !== {env.chat}"),
                  str(page_b.evaluate("state.chatId")))
            check("control: every tab starts on the old identity",
                  header_state(page_b)["name"] != NEW_NAME,
                  str(header_state(page_b)))

            # C loses its socket before the change, the way a phone in a
            # pocket does: no broadcast can reach it.
            page_c.evaluate("disconnectWs()")
            check("client C's socket is down before the turn",
                  page_c.evaluate("state.ws === null || state.ws.readyState > 1"),
                  str(page_c.evaluate("state.ws ? state.ws.readyState : 'null'")))

            box = page_a.locator(".composer__ta")
            box.fill("rename yourself")
            box.press("Enter")
            page_a.get_by_text("renamed myself", exact=False).wait_for(timeout=30000)

            st_a = wait_header(page_a, NEW_NAME, 8000)
            check("control: client A (the chat it fired in) repaints, no reload",
                  st_a["name"] == NEW_NAME and not st_a["left"], str(st_a))

            st_b = wait_header(page_b, NEW_NAME, 8000)
            check("gh #65 fix A: client B, on a chat the turn did NOT run in,"
                  " repaints name AND avatar image with no reload",
                  st_b["name"] == NEW_NAME
                  and f"/api/attachments/{ATT_ID}/raw" in st_b["src"]
                  and st_b["loaded"] and not st_b["left"], str(st_b))

            # The third fresh client the issue asks for: the server agrees.
            with env.session() as sess:
                me = sess.get(f"{env.base}/api/me", timeout=10).json()
            db = env.store.settings_get(env.uid)
            check("a fresh /api/me agrees with the DB",
                  me["agent_name"] == db["agent_name"] == NEW_NAME
                  and me["agent_avatar"] == db["agent_avatar"] == ATT_ID,
                  f"api={me['agent_name']!r}/{me['agent_avatar']}"
                  f" db={db['agent_name']!r}/{db['agent_avatar']}")

            # Fix B: C was unreachable, so its healed header IS the poll.
            st_c = wait_header(page_c, NEW_NAME, 20000)
            check("gh #65 fix B: the tab whose socket was DOWN heals from the"
                  " shell poll, with no reload",
                  st_c["name"] == NEW_NAME
                  and f"/api/attachments/{ATT_ID}/raw" in st_c["src"]
                  and not st_c["left"], str(st_c))

            # WCAG 4.1.3: healing a stale header is a status message, not
            # only a repaint. B never got the frame, so its announcement can
            # only come from the poll path -- exactly the surface an
            # assistive-tech user would otherwise get nothing on.
            live = page_b.evaluate("""() => {
              const l = document.getElementById('identity-live');
              return { text: l ? l.textContent : '(no region)',
                       live: l ? l.getAttribute('aria-live') : null,
                       clipped: l ? getComputedStyle(l).position === 'absolute'
                                    || !!l.classList.contains('sr-only') : false };
            }""")
            check("gh #65 a11y: the healed header announces the change"
                  " politely (WCAG 4.1.3)",
                  live["live"] == "polite" and "Vigil" in (live["text"] or ""),
                  str(live))
            check("gh #65 a11y control: the announcement region is not"
                  " painted over the header", bool(live["clipped"]), str(live))

            # The same assertion on the tab that heals EXCLUSIVELY through
            # the poll: B was already painted by the broadcast frame, so B
            # alone could be satisfied by the WS handler. C's socket was down
            # for the whole change, so if C announces, the announcement cannot
            # be an artefact of the broadcast path -- and a backgrounded phone
            # is exactly where a screen-reader user needs it.
            live_c = page_c.evaluate("""() => {
              const l = document.getElementById('identity-live');
              return { text: l ? l.textContent : '(no region)',
                       live: l ? l.getAttribute('aria-live') : null,
                       n: document.querySelectorAll('#identity-live').length };
            }""")
            check("gh #65 a11y on the POLL-healed tab C, not the broadcast"
                  " path: the change is announced politely",
                  live_c["live"] == "polite"
                  and "Vigil" in (live_c["text"] or ""), str(live_c))
            check("gh #65 a11y: exactly one announcement region per tab",
                  live_c["n"] == 1, str(live_c))

            # The harm a duplicate handler does is a DUPLICATE REQUEST on
            # every focus, so that is what is counted. Counting registrations
            # instead was my first attempt and it returned 2 -- truthfully:
            # web/updates.js:267 already keeps its own visibilitychange handler
            # for the update chip, which is nobody's bug. The invariant that
            # matters is ONE /api/me per focus, independent of how many
            # unrelated concerns listen. The 8 s pollers are disabled in this
            # context so the count cannot depend on where a tick lands.
            ctx_v = browser.new_context(viewport={"width": 1280, "height": 800},
                                        service_workers="block")
            ctx_v.add_init_script("""(() => {
              const orig = window.setInterval;
              window.setInterval = (fn, ms, ...rest) =>
                (ms >= 5000 ? 0 : orig(fn, ms, ...rest));
            })()""")
            ctx_v.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                                "url": env.base}])
            page_v = ctx_v.new_page()
            me_calls = []
            page_v.on("request", lambda r: me_calls.append(r.url)
                      if r.url.endswith("/api/me") else None)
            page_v.goto(env.base, wait_until="domcontentloaded")
            page_v.wait_for_selector(".avatar__name", timeout=20000)
            page_v.wait_for_timeout(1500)
            me_calls.clear()                       # ignore the boot-time read
            page_v.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            page_v.wait_for_timeout(1500)
            check("gh #65: ONE /api/me per focus event -- the identity heal "
                  "rides the shell's existing visibilitychange handler, so a "
                  "second listener cannot double the request rate",
                  len(me_calls) == 1, f"requests={len(me_calls)} {me_calls[:3]}")
            ctx_v.close()
            # SMOKE, not the fix-B regression guard: B was already painted by
            # fix A, so its header also survives a reconnect on `state.user`
            # persistence alone -- deleting the poll line in web/sandbox.js
            # would NOT turn this red. The poller's guard is client C below.
            # Kept because the issue states step 3 literally as "kill the app"
            # and a reconnect after a replay must not clobber a good header.
            # The issue's literal step 3, on B: kill the socket, let it
            # reconnect, replay the transcript. It goes RED before the fix
            # (measured 4 FAIL, this check among them) because B was never
            # painted at all; a tab that HAS been painted would keep
            # state.user across a reconnect, which is why the C case below
            # is the one that isolates fix B from fix A.
            page_b.evaluate("state.ws.close()")
            page_b.wait_for_timeout(2500)
            check("gh #65 step 3 (literal, on B): kill B's socket, reconnect,"
                  " and the header matches the DB after the replay",
                  header_state(page_b)["name"] == db["agent_name"]
                  and page_b.evaluate(
                      "!!state.ws && state.ws.readyState === 1"),
                  str(header_state(page_b)))

            # Acceptance step 3: reconnect, replay the transcript, and the
            # header must still match the DB.
            page_c.evaluate("state.events = []; connectWs()")
            page_c.wait_for_timeout(3000)
            replayed = page_c.evaluate(
                "state.events.filter(e => e.type === 'identity_updated').length")
            check("control: the replay carries no identity row (transient"
                  " frames are never stored)", replayed == 0, str(replayed))
            st_c2 = header_state(page_c)
            check("gh #65: after a socket reconnect and transcript replay the"
                  " header still matches the DB",
                  st_c2["name"] == db["agent_name"]
                  and f"/api/attachments/{db['agent_avatar']}/raw" in st_c2["src"],
                  str(st_c2))

            # The offline case the poller has to survive: the service
            # worker answers /api/me from the device's saved copy and marks
            # it X-TB-Offline. That copy is the identity as of the last
            # reachable moment, so painting it would move a correct header
            # BACKWARD. Stub it the way the worker does (a real SW cannot
            # run in this suite -- service_workers="block") and assert the
            # header holds.
            ctx_e = browser.new_context(viewport={"width": 1280, "height": 800},
                                        service_workers="block")
            ctx_e.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                                "url": env.base}])
            page_e = ctx_e.new_page()
            page_e.goto(env.base, wait_until="domcontentloaded")
            page_e.wait_for_selector(".avatar__name", timeout=20000)
            page_e.wait_for_timeout(1000)
            check("control: a tab that starts after the change needs no"
                  " healing", header_state(page_e)["name"] == NEW_NAME,
                  str(header_state(page_e)))
            stale = json.dumps({
                "email": env.email, "role": "member", "is_owner": True,
                "agent_name": "Assistant", "agent_avatar": None,
                "scrolling_headlines": 0, "scrolling_headlines_chars": 0,
                "show_feed_count": 1, "fresh": False})
            page_e.route("**/api/me", lambda route: route.fulfill(
                status=200, body=stale,
                headers={"Content-Type": "application/json",
                         "X-TB-Offline": "1"}))
            page_e.wait_for_timeout(11000)        # more than one 8 s tick
            st_e = header_state(page_e)
            check("gh #65: a SAVED copy of /api/me never repaints the header"
                  " back to the old identity", st_e["name"] == NEW_NAME,
                  str(st_e))
            # A saved copy is not recovery. Only a fresh answer may clear the
            # offline line, or the next socket retry says "reconnecting".
            offline_state = """async () => {
              await refreshAgentIdentity();
              return [!!state.savedCopy,
                      document.getElementById('conn-banner')?.textContent || ''];
            }"""
            page_e.evaluate("api('/api/me')")
            held = page_e.evaluate(offline_state)
            check("a SAVED identity poll leaves the offline line in place",
                  held == [True, "offline \u2014 showing what was saved"], str(held))
            page_e.route("**/api/me", lambda route: route.continue_())
            cleared = page_e.evaluate(offline_state)
            check("control: a fresh identity poll clears the offline line",
                  cleared == [False, ""], str(cleared))
            ctx_e.close()

            # A client that starts AFTER the change: the owner's literal
            # repro was an app killed and reopened.
            ctx_d = browser.new_context(viewport={"width": 1280, "height": 800},
                                        service_workers="block")
            ctx_d.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                                "url": env.base}])
            page_d = ctx_d.new_page()
            page_d.goto(env.base, wait_until="domcontentloaded")
            page_d.wait_for_selector(".avatar__name", timeout=20000)
            page_d.wait_for_timeout(1000)
            st_d = header_state(page_d)
            check("a client that starts after the change shows the new name"
                  " and avatar image",
                  st_d["name"] == NEW_NAME
                  and f"/api/attachments/{ATT_ID}/raw" in st_d["src"]
                  and st_d["loaded"], str(st_d))

            for c in (ctx_a, ctx_b, ctx_c, ctx_d):
                c.close()
            browser.close()
    finally:
        env.stop()

    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
