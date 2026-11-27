"""gh #65 regression: a dead turn must not own the Send button.

The client re-derived "busy" by replaying each chat's own transcript, so
a chat whose newest stored row is not terminal painted a red ■ Stop
forever. The lie was rebuilt from the database at every boot, so it
survived a reload, a server restart and a redeploy, while
``GET /api/chats`` said ``busy:false`` and the header chip read
"ready" on the same screen (owner's account, chat 405).

Two owners of one flag was the defect, so the fix names exactly one
source per path and closes the transcript that lied:

 A  store: a chat whose newest row is not terminal gets exactly one
    closing ``interrupted`` row at boot; a terminal tail and a chat with
    no events are untouched; a second boot heals nothing. The tails are
    read back BEFORE the reopen, so a heal that passes vacuously on rows
    that never existed cannot.
 B  route control: the API answers ``busy:false`` for a stuck chat, so
    the browser checks below cannot pass vacuously through a server
    filter that hid the chat.
 C  browser, the pair that separates a fix from a mute:
    C1 stuck chat (non-terminal tail, server says not busy) -> ➤ Send
    C2 a genuinely running turn -> ■ Stop, and back to ➤ when it ends
    C3 an inert Stop says "nothing was running" instead of no-ops
 D  kill the server mid-turn: the tab keeps ■ Stop while the process is
    gone, then the WS reconnect clears it WITHOUT a reload, the boot
    heal closes the turn, and the reloaded transcript says so.

Script-style like the other tests/: PASS/FAIL per check, exit non-zero
on any FAIL. Boots its own server on $TB_PORT with a scripted fake
OpenAI endpoint on $TB_FAKE_PORT and a scratch DB; captures land in
shots/ (gitignored).
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# The suite's own server reads this at import; pin it so importing
# server.db can never touch a real data/troubadour.db.
os.environ.setdefault("TROUBADOUR_DB_PATH",
                      f"/tmp/tb-busy-import-{int(time.time())}.db")

from server.db import Store  # noqa: E402

PORT = os.environ.get("TB_PORT", "8951")
FAKE_PORT = os.environ.get("TB_FAKE_PORT", "8952")
BASE = f"http://127.0.0.1:{PORT}"
SHOTS = ROOT / "shots"
TS = int(time.time())
RESULTS: list[tuple[str, bool, str]] = []

# A streamed reply long enough that the turn is unmistakably live for a
# long while: 150 chunks x 0.2 s = 30 s. The kill in part D lands inside
# that window, which is the whole point. (0.05 s, a 7.5 s window, was
# outlasted by Playwright's own round trips on a loaded host: the turn
# finished normally before the kill and D1/D4/D5 judged a clean exit.)
LONG_REPLY = "The quick brown fox jumps over the lazy dog. " * 20
FAKE_STEPS = json.dumps([{"content": LONG_REPLY}])

SHOTS = ROOT / "shots"
SHOTS.mkdir(parents=True, exist_ok=True)

def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:150]}")


def boot(tmp: Path, db: Path) -> list[subprocess.Popen]:
    """Fake endpoint + app server on the scratch DB; both from this tree."""
    env = dict(os.environ,
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(db),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1",
               FAKE_STEPS=FAKE_STEPS,
               FAKE_STREAM_CHUNK="6",
               FAKE_STREAM_DELAY_S="0.2")
    procs = [subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "scripts.fake_llm:app",
         "--port", FAKE_PORT, "--log-level", "warning"],
        cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)]
    procs.append(subprocess.Popen(
        [sys.executable, "-m", "server.main"], cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    for _ in range(80):
        time.sleep(0.25)
        try:
            if requests.get(f"{BASE}/", timeout=1).status_code == 200:
                return procs
        except requests.RequestException:
            pass
    raise RuntimeError("server did not boot")


def send_state(page) -> dict:
    return page.evaluate(
        "() => { const s = document.querySelector('.composer__send');"
        " return s ? {stop: s.classList.contains('composer__stop'),"
        " text: s.textContent, label: s.getAttribute('aria-label')}"
        " : {stop: null}; }")


def toasts(page) -> str:
    return " | ".join(page.eval_on_selector_all(
        ".toast", "ns => ns.map(n => n.textContent)"))


def tail_type(s: requests.Session, chat_id: int) -> str | None:
    rows = s.get(f"{BASE}/api/chats/{chat_id}/events?after=0",
                 timeout=10).json()
    return rows[-1]["type"] if rows else None


def part_a(tmp: Path) -> None:
    """The store-side heal, with the pre-reopen control."""
    db = tmp / "a.db"
    store = Store(str(db))
    uid = store.create_user(f"busy-a{TS}@x.io", "busy-pass-1")
    stuck = store.chat_create(uid, "Stuck", "side")["id"]
    clean = store.chat_create(uid, "Clean", "side")["id"]
    empty = store.chat_create(uid, "Empty", "side")["id"]
    store.events_append(stuck, "user_message", {"text": "do the thing"})
    store.events_append(stuck, "tool_call",
                        {"call_id": "c1", "name": "shell",
                         "args": {"cmd": "echo hi"}})
    store.events_append(stuck, "tool_result",
                        {"call_id": "c1", "ok": True, "output": "hi"})
    store.events_append(clean, "user_message", {"text": "hi"})
    store.events_append(clean, "assistant_message", {"text": "done"})

    def tail_of(chat_id):
        rows = store.events_after(chat_id, 0)
        return rows[-1]["type"] if rows else None

    check("A0 control: the dead turn's tail is non-terminal BEFORE boot",
          tail_of(stuck) == "tool_result", f"tail={tail_of(stuck)}")
    check("A0b control: the finished turn's tail is terminal",
          tail_of(clean) == "assistant_message",
          f"tail={tail_of(clean)}")
    n_before = len(store.events_after(stuck, 0))
    store._conn.close()

    reopened = Store(str(db))
    check("A1 boot writes the closing row for the dead turn",
          (reopened.events_after(stuck, 0) or [{}])[-1].get("type")
          == "interrupted",
          f"tail={(reopened.events_after(stuck, 0) or [{}])[-1]}")
    check("A2 a finished turn gains nothing",
          (reopened.events_after(clean, 0) or [{}])[-1].get("type")
          == "assistant_message")
    check("A2b a chat with no events is left alone",
          reopened.events_after(empty, 0) == [])
    n_after = len(reopened.events_after(stuck, 0))
    check("A2c the closing row says what happened",
          "ended before it finished" in json.dumps(
              reopened.events_after(stuck, 0)), "")
    reopened._conn.close()

    again = Store(str(db))
    check("A3 a second boot heals nothing further (idempotent)",
          len(again.events_after(stuck, 0)) == n_after == n_before + 1,
          f"before={n_before} after={n_after} "
          f"again={len(again.events_after(stuck, 0))}")
    again._conn.close()


def plant_legacy_rows(db: Path, chat_id: int) -> None:
    """Write a dead turn's rows into a RUNNING server's DB.

    The boot heal has already run, so this is the one shape that still
    reaches the client: a non-terminal tail with the server honestly
    reporting busy:false. It pins the client-side guard alone, with no
    migration in the path.
    """
    conn = sqlite3.connect(str(db))
    now = int(time.time())
    seq = conn.execute("SELECT COALESCE(MAX(seq),0) FROM events"
                       " WHERE chat_id = ?", (chat_id,)).fetchone()[0]
    for etype, payload in (
            ("user_message", {"text": "do the other thing"}),
            ("tool_call", {"call_id": "c9", "name": "shell",
                           "args": {"cmd": "echo hi"}}),
            ("tool_result", {"call_id": "c9", "ok": True,
                             "output": "hi"})):
        seq += 1
        conn.execute("INSERT INTO events (chat_id, seq, type, payload,"
                     " created_at) VALUES (?, ?, ?, ?, ?)",
                     (chat_id, seq, etype, json.dumps(payload), now))
    conn.commit()
    conn.close()


def part_bcde(tmp: Path) -> None:
    db = tmp / "e.db"
    procs = boot(tmp, db)
    srv = procs[1]
    try:
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": f"busy-e{TS}@x.io",
                         "password": "busy-pass-1"}, timeout=10)
        check("B0 register", r.status_code == 201,
              f"{r.status_code} {r.text[:80]}")
        if r.status_code != 201:
            return
        cookie = s.cookies.get("tb_session")
        s.put(f"{BASE}/api/settings",
              json={"base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
                    "api_key": "sk-a", "model": "fake",
                    "policy": "standard"}, timeout=10)
        dead = s.post(f"{BASE}/api/chats", json={"title": "Dead turn"},
                      timeout=10).json()
        live = s.post(f"{BASE}/api/chats", json={"title": "Live turn"},
                      timeout=10).json()
        plant_legacy_rows(db, dead["id"])
        check("B1 control: the planted tail is non-terminal server-side",
              tail_type(s, dead["id"]) == "tool_result",
              f"tail={tail_type(s, dead['id'])}")
        busy_map = {c["id"]: c.get("busy")
                    for c in s.get(f"{BASE}/api/chats", timeout=10).json()}
        check("B2 AUTHORITATIVE busy from the API is false",
              busy_map.get(dead["id"]) is False, f"busy={busy_map}")

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            ctx = browser.new_context(bypass_csp=True, viewport={"width": 1280,
                                                "height": 800})
            page = ctx.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)[:120]))
            page.goto(BASE, wait_until="domcontentloaded")
            page.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                          cookie)
            page.goto(BASE, wait_until="networkidle")
            page.wait_for_selector(".sidebar__list .thread__title",
                                   timeout=8000)

            page.click(".thread__title >> text=Dead turn")
            time.sleep(0.6)
            st = send_state(page)
            check("C1 the dead turn shows SEND, not the authoritative"
                  " false busy flag replayed as Stop",
                  st.get("stop") is False, f"send={st}")
            check("C1b the chip and the composer agree",
                  st.get("label") == "Send message", f"send={st}")

            # C3: an inert Stop must say so. The client is made to
            # believe a turn is running -- exactly the stale belief this
            # issue is about -- and the server's answer must surface.
            page.evaluate("() => { state.busy[state.chatId] = true;"
                          " state.refreshSend(); }")
            time.sleep(0.3)
            check("C2a control: a busy flag really does render Stop",
                  send_state(page).get("stop") is True,
                  f"send={send_state(page)}")
            page.click(".composer__send")
            try:
                page.wait_for_function(
                    "() => [...document.querySelectorAll('.toast')]"
                    ".some(n => /nothing was running/i.test(n.textContent))",
                    timeout=8000)
                said = True
            except Exception:  # a silent no-op is the defect, not a crash
                said = False
            check("C3 Stop with nothing running says so", said,
                  f"toasts={toasts(page)[:90]}")

            # C2: a genuinely running turn still shows Stop, and gives
            # it back when the reply lands. Without this row, "the dead
            # turn now shows Send" is what a muted button also looks like.
            page.click(".thread__title >> text=Live turn")
            time.sleep(0.4)
            page.fill(".composer__ta", "tell me the fox again")
            page.keyboard.press("Enter")
            running = False
            for _ in range(20):
                time.sleep(0.25)
                if send_state(page).get("stop") is True:
                    running = True
                    break
            check("C2 a live turn renders STOP", running,
                  f"send={send_state(page)}")
            page.screenshot(path=str(SHOTS / "busy_running.png"))
            settled = False
            try:
                page.wait_for_function(
                    "() => !document.querySelector('.composer__stop')",
                    timeout=40000)
                settled = True
            except Exception:
                settled = False
            check("C2b the button hands back when the turn ends", settled,
                  f"send={send_state(page)}")

            # D: the owner's exact shape -- the process dies mid-turn.
            page.fill(".composer__ta", "and again, slowly")
            page.keyboard.press("Enter")
            mid = False
            for _ in range(20):
                time.sleep(0.25)
                if send_state(page).get("stop") is True:
                    mid = True
                    break
            check("D0 control: a turn is live before the kill", mid,
                  f"send={send_state(page)}")
            procs[1].kill()
            time.sleep(1.5)
            check("D1 with the process gone the tab still shows STOP",
                  send_state(page).get("stop") is True,
                  f"send={send_state(page)}")
            procs[1] = boot(tmp, db)[1]
            cleared = False
            try:
                page.wait_for_function(
                    "() => !document.querySelector('.composer__stop')",
                    timeout=30000)
                cleared = True
            except Exception:
                cleared = False
            check("D2 the WS reconnect clears the stale STOP, no reload",
                  cleared, f"send={send_state(page)}")
            busy_map2 = {c["id"]: c.get("busy") for c in
                         s.get(f"{BASE}/api/chats", timeout=10).json()}
            check("D3 control: the restarted server says busy:false",
                  busy_map2.get(live["id"]) is False, f"busy={busy_map2}")
            check("D4 boot closed the turn the kill interrupted",
                  tail_type(s, live["id"]) == "interrupted",
                  f"tail={tail_type(s, live['id'])}")
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".sidebar__list .thread__title",
                                   timeout=8000)
            page.click(".thread__title >> text=Live turn")
            time.sleep(0.8)
            body = page.inner_text(".chat__inner")
            check("D5 the transcript says the turn was interrupted",
                  "ended before it finished" in body,
                  f"tail_of_transcript={body[-120:]!r}")
            check("D6 no page errors", not errors, "; ".join(errors))
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOTS / "busy_after_restart.png"))
            browser.close()
    finally:
        for pr in procs:
            try:
                pr.kill()
            except Exception:
                pass


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix=f"tb-busy-{TS}-"))
    part_a(tmp)
    part_bcde(tmp)
    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{'FAIL ' + str(bad) if bad else 'ALL PASS'} "
          f"({len(RESULTS)} checks)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
