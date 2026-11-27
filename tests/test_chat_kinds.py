"""gh #63 + gh #64 regression: the chat-kind taxonomy and the anchor label.

Two defects share one table column.

#63: the anchored main thread is written as the literal ``'Assistant'``
by every write site, so the sidebar prints a word the owner never chose
and no data-only fix lasts (new registrations keep minting it). The
label of record is ``Main Chat``, and the rename must also heal the
rows the code already wrote.

#64: ``kind='main'`` is not a category. It is what a row was stamped
with before #48 anchored the main thread, and it is still being written
by ``POST /chats`` defaulting to it — so the sidebar renders a middle
``Chats`` heading for migration residue. The taxonomy is now
``assistant`` (the anchor) / ``side`` (the user's own threads, visible) /
``agent`` (machine transcripts, hidden behind the 🤖 toggle). ``side``
keeps its #35 meaning ONLY for machine rows; folding the user's own
threads into it would hide them behind the agent toggle, which is the
trap this suite also pins.

Checks:
 A1 anchor row carries the title ``Main Chat``.
 A2 ``chat_create`` defaults to ``side``, never ``main``.
 A3-A5 ``chat_create`` refuses ``assistant`` (no second anchor), the
    fossil ``main``, and anything outside the enum.
 A6 one anchor per user, created on demand, idempotent.
 B  legacy rows heal at boot: ``main``→``side`` (still visible), the
    literal ``Assistant`` anchor→``Main Chat``, a machine-only ``side``
    transcript→``agent``, a fresh empty ``side`` chat stays visible.
    Negative control reads the legacy shapes back BEFORE the reopen, so
    a migration that passes vacuously on rows that never existed fails.
 C  ``POST /api/chats``: no kind→``side``, ``main``→``side``,
    ``assistant``→400, ``agent``→``agent``.
 D1/D2 the agent tool hides ``agent`` chats and shows the user's own
   ``side`` threads; ``show_agent`` reveals the machine transcripts.
 D3 ``subagent.spawn`` writes its transcript as ``agent``.
 E  sidebar: the anchor reads ``Main Chat``, no ``Chats`` heading, a
    kind-less chat lands in ``Side chats`` visible without any toggle,
    an ``agent`` chat is hidden until the 🤖 toggle, and both widths
    (1280 / 375) overflow nothing.

Script-style like the other tests/: PASS/FAIL per check, exit non-zero
on any FAIL. Parts A-D are GPU-free (temp store, no endpoint). Part E
boots the real server on a dedicated port with a scripted FakeLLM and a
docker PATH stub, and writes its captures to shots/ (gitignored).
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ``server.routes`` builds its module-level Store from the config at
# import time. Pin that to a scratch file so merely collecting this
# suite never opens the real data/troubadour.db.
os.environ.setdefault("TROUBADOUR_DB_PATH",
                      f"/tmp/tb-kinds-import-{int(time.time())}.db")

from agentcore import loop, tools  # noqa: E402
from server import db, routes  # noqa: E402
from server.db import Store, StoreError  # noqa: E402

# Read, never assume: the suite must RUN against the pre-fix tree and
# fail on behaviour, so a missing constant is a failed check, not an
# ImportError that hides every other result.
ANCHOR_TITLE = getattr(db, "ANCHOR_TITLE", None)
CHAT_KINDS = getattr(db, "CHAT_KINDS", None)

PORT = os.environ.get("TB_PORT", "8944")
BASE = f"http://127.0.0.1:{PORT}"
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8945"))
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8947"))
SHOTS = ROOT / "shots"
TS = int(time.time())
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:150]}]" if detail else ""))


# ---------------------------------------------------------------- store


def kind_of(store, user_id, chat_id):
    row = store.chat_get(user_id, chat_id)
    return (row or {}).get("kind")


def raw(store, sql, vals=()):
    """Write legacy shapes straight into the table the store owns.

    The migration under test must heal rows the pre-fix code wrote, and
    the fixed ``chat_create`` refuses to create some of them, so the
    fixture bypasses the API on purpose.
    """
    with store._lock:
        store._conn.execute(sql, vals)
        store._conn.commit()


def part_a(tmp) -> None:
    store = Store(str(tmp / "a.db"))
    uid = store.create_user(f"kinds-a{TS}@x.io", "kinds-pass-1")
    anchor = [c for c in store.chats_list(uid) if c["kind"] == "assistant"]
    check("A1 anchor row carries the title Main Chat",
          len(anchor) == 1 and anchor[0]["title"] == "Main Chat",
          f"anchor={anchor}")

    created = store.chat_create(uid, "Thread A")
    check("A2 chat_create defaults to side",
          created["kind"] == "side", f"kind={created['kind']}")

    for bad, label in (("assistant", "A3 refuses assistant"),
                       ("main", "A4 refuses the main fossil"),
                       ("bogus", "A5 refuses a kind outside the enum")):
        try:
            store.chat_create(uid, "Nope", bad)
            check(f"{label} on chat_create", False, "no StoreError raised")
        except StoreError as exc:
            check(f"{label} on chat_create", True, str(exc)[:80])

    first = store.assistant_chat(uid)
    second = store.assistant_chat(uid)
    anchors = [c for c in store.chats_list(uid) if c["kind"] == "assistant"]
    check("A6 one anchor, created on demand, idempotent",
          first == second and len(anchors) == 1,
          f"first={first} second={second} anchors={len(anchors)}")
    check("A7 the store declares the kind enum and the anchor title",
          tuple(CHAT_KINDS or ()) == ("assistant", "side", "agent")
          and ANCHOR_TITLE == "Main Chat",
          f"kinds={CHAT_KINDS} anchor={ANCHOR_TITLE!r}")
    store._conn.close()


def part_b(tmp) -> None:
    """Heal legacy rows at boot, with the before-state read back first."""
    path = str(tmp / "b.db")
    store = Store(path)
    uid = store.create_user(f"kinds-b{TS}@x.io", "kinds-pass-1")
    anchor_id = store.assistant_chat(uid)
    legacy = store.chat_create(uid, "Old thread", "side")["id"]
    raw(store, "UPDATE chats SET kind = 'main' WHERE id = ?", (legacy,))
    store.events_append(legacy, "user_message", {"text": "hello"})
    machine = store.chat_create(uid, "Subtask", "side")["id"]
    store.events_append(machine, "user_message",
                        {"text": "do the thing", "source": "engine"})
    store.events_append(machine, "assistant_message", {"text": "done"})
    fresh = store.chat_create(uid, "New chat", "side")["id"]
    raw(store, "UPDATE chats SET title = 'Assistant' WHERE id = ?",
        (anchor_id,))

    con = sqlite3.connect(path)
    before = {row[0]: (row[1], row[2]) for row in con.execute(
        "SELECT id, kind, title FROM chats")}
    con.close()
    check("B0 control: the legacy shapes were really written",
          before[legacy][0] == "main" and before[machine][0] == "side"
          and before[anchor_id][1] == "Assistant",
          f"before={before}")
    store._conn.close()

    healed = Store(path)
    rows = {c["id"]: c for c in healed.chats_list(uid)}
    kinds = {cid: kind_of(healed, uid, cid) for cid in before}
    check("B1 no row keeps the main fossil",
          "main" not in set(kinds.values()), f"kinds={kinds}")
    check("B2 the legacy main row is a visible side chat",
          kinds[legacy] == "side" and legacy in rows, f"kind={kinds[legacy]}")
    check("B3 the literal Assistant anchor is renamed",
          kind_of(healed, uid, anchor_id) == "assistant"
          and rows.get(anchor_id, {}).get("title") == "Main Chat",
          f"anchor={rows.get(anchor_id)}")
    check("B4 a machine-only side transcript becomes agent",
          kinds[machine] == "agent", f"kind={kinds[machine]}")
    check("B5 a fresh empty side chat stays visible side",
          kinds[fresh] == "side" and fresh in rows, f"kind={kinds[fresh]}")

    snapshot = {cid: (kind_of(healed, uid, cid)) for cid in before}
    healed._conn.close()
    again = Store(path)
    check("B6 reopening heals nothing further (idempotent)",
          {cid: kind_of(again, uid, cid) for cid in before} == snapshot,
          f"snapshot={snapshot}")
    again._conn.close()


# ---------------------------------------------------------------- routes


class FakeRequest:
    """``user_from_request`` is monkeypatched, so the request is unused."""


def part_c(tmp) -> None:
    store = Store(str(tmp / "c.db"))
    uid = store.create_user(f"kinds-c{TS}@x.io", "kinds-pass-1")
    real_store, real_user = routes.store, routes.user_from_request
    routes.store = store
    routes.user_from_request = lambda request: {"id": uid}
    try:
        plain = routes.chats_create({"title": "Plain"}, FakeRequest())
        check("C1 POST /api/chats with no kind yields side",
              isinstance(plain, dict) and plain.get("kind") == "side",
              f"resp={str(plain)[:90]}")

        fossil = routes.chats_create({"title": "Fossil", "kind": "main"},
                                     FakeRequest())
        check("C2 POST with the main fossil yields side",
              isinstance(fossil, dict) and fossil.get("kind") == "side",
              f"resp={str(fossil)[:90]}")

        refused = routes.chats_create({"title": "Anchor", "kind": "assistant"},
                                      FakeRequest())
        check("C3 POST asking for a second anchor is a 400",
              getattr(refused, "status_code", None) == 400,
              f"resp={str(refused)[:90]}")
        check("C4 control: no second anchor was written",
              len([c for c in store.chats_list(uid)
                   if c["kind"] == "assistant"]) == 1,
              f"chats={store.chats_list(uid)}")

        machine = routes.chats_create({"title": "Transcript", "kind": "agent"},
                                      FakeRequest())
        check("C5 POST with kind=agent yields agent",
              isinstance(machine, dict) and machine.get("kind") == "agent",
              f"resp={str(machine)[:90]}")
    finally:
        routes.store, routes.user_from_request = real_store, real_user
    store._conn.close()


# ---------------------------------------------------------------- tools


def part_d(tmp) -> None:
    store = Store(str(tmp / "d.db"))
    uid = store.create_user(f"kinds-d{TS}@x.io", "kinds-pass-1")
    own = store.chat_create(uid, "My own thread", "side")["id"]
    transcript = store.chat_create(uid, "Machine transcript", "agent")["id"]

    ok, listed = tools._chat_list(store, uid, {})
    check("D1 chat.list shows the user's own side thread",
          ok and f"id={own} " in listed, f"listed={listed[:120]}")
    check("D2 chat.list hides the agent transcript",
          f"id={transcript} " not in listed, f"listed={listed[:120]}")
    ok2, shown = tools._chat_list(store, uid, {"show_agent": True})
    check("D3 show_agent reveals the agent transcript",
          ok2 and f"id={transcript} " in shown, f"listed={shown[:120]}")

    captured: list[int] = []
    real_turn = loop.run_turn

    def fake_turn(user_id, chat_id, task, **kw):
        captured.append(chat_id)
        kw["emit"]("assistant_message", {"text": "sub done"})

    loop.run_turn = fake_turn
    try:
        ok3, reply = tools._subagent(uid, "do the thing", store, None,
                                     {"subagent_max": 4})
    finally:
        loop.run_turn = real_turn
    check("D4 subagent.spawn writes its transcript as agent",
          ok3 and captured and kind_of(store, uid, captured[0]) == "agent",
          f"chat={captured and captured[0]} reply={str(reply)[:60]}")
    store._conn.close()


# ------------------------------------------------------------- browser


class OkHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class FakeLLM(BaseHTTPRequestHandler):
    """Scripted reply: assistant text, every call."""

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
        payload = json.dumps(
            {"choices": [{"message": {"role": "assistant",
                                      "content": "ok"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):
        pass


def write_stub(tmp):
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'case "$1" in\n'
        '  inspect) echo running ;;\n'
        f'  port) echo "6080/tcp -> 127.0.0.1:{NOVNC_PORT}" ;;\n'
        '  exec) cat >/dev/null; echo ok ;;\n'
        'esac\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def boot_server(tmp):
    stub = write_stub(tmp)
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "e.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1",
               TROUBADOUR_NIGHTLY_ENABLED="false")
    os.environ.update({k: env[k] for k in env if k.startswith("TROUBADOUR_")})
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    for handler in (ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), FakeLLM),
                    ThreadingHTTPServer(("127.0.0.1", NOVNC_PORT), OkHandler)):
        threading.Thread(target=handler.serve_forever, daemon=True).start()
    for _ in range(60):
        time.sleep(0.25)
        try:
            if requests.get(f"{BASE}/", timeout=1).status_code == 200:
                return srv
        except requests.RequestException:
            pass
    raise RuntimeError("server did not boot")


def titles(page):
    return page.eval_on_selector_all(
        ".sidebar__list .thread__title", "ns => ns.map(n => n.textContent)")


def headings(page):
    return page.eval_on_selector_all(
        ".sidebar__list .thread-group", "ns => ns.map(n => n.textContent)")


def part_e(tmp) -> None:
    srv = boot_server(tmp)
    try:
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": f"kinds-e{TS}@x.io",
                         "password": "kinds-pass-1"}, timeout=10)
        check("E0 register", r.status_code == 201, f"{r.status_code} {r.text[:90]}")
        if r.status_code != 201:
            return
        cookie = s.cookies.get("tb_session")
        own = s.post(f"{BASE}/api/chats", json={"title": "Own thread"},
                     timeout=10).json()
        transcript = s.post(f"{BASE}/api/chats",
                            json={"title": "Machine run", "kind": "agent"},
                            timeout=10).json()

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_context(bypass_csp=True, viewport={"width": 1280,
                                                 "height": 800}).new_page()
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)[:120]))
            page.goto(BASE, wait_until="domcontentloaded")
            page.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                          cookie)
            page.goto(BASE, wait_until="networkidle")
            page.wait_for_selector(".sidebar__list .thread__title",
                                   timeout=8000)
            ts = titles(page)
            hs = headings(page)
            check("E1 the anchor row reads Main Chat",
                  "Main Chat" in ts, f"titles={ts}")
            check("E2 no Chats heading survives the migration",
                  not any(h.strip().lower() == "chats" for h in hs),
                  f"headings={hs}")
            check("E3 the user's own thread is visible with no toggle",
                  "Own thread" in ts, f"titles={ts}")
            check("E4 a kind-less POST landed in Side chats",
                  own.get("kind") == "side", f"chat={str(own)[:90]}")
            check("E5 the agent transcript is hidden by default",
                  "Machine run" not in ts, f"titles={ts}")

            SHOTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOTS / "kinds_desktop.png"))

            overflow = page.evaluate(
                "() => document.documentElement.scrollWidth"
                " - document.documentElement.clientWidth")
            check("E6 no horizontal overflow at 1280", int(overflow) <= 1,
                  f"overflow={overflow}px")

            page.click(".sidebar__foot >> text=agent chats")
            revealed = False
            try:
                page.wait_for_function(
                    "() => [...document.querySelectorAll('.sidebar__list "
                    ".thread__title')].some(n => n.textContent"
                    " === 'Machine run')", timeout=8000)
                revealed = "Machine run" in titles(page)
            except Exception as exc:  # a reveal that never happens is a
                revealed = False      # FAIL to report, not a crash that
                print(f"  reveal wait: {str(exc)[:80]}")  # hides E8-E10
            check("E7 the toggle reveals the agent transcript", revealed,
                  f"titles={titles(page)}")
            check("E8 control: the transcript really exists server-side",
                  transcript.get("kind") == "agent", f"chat={str(transcript)[:90]}")

            page.set_viewport_size({"width": 375, "height": 720})
            time.sleep(0.4)
            over_m = page.evaluate(
                "() => document.documentElement.scrollWidth"
                " - document.documentElement.clientWidth")
            check("E9 no horizontal overflow at 375", int(over_m) <= 1,
                  f"overflow={over_m}px")
            page.screenshot(path=str(SHOTS / "kinds_mobile.png"))
            check("E10 no page errors", not errors, "; ".join(errors))
            browser.close()
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb-kinds-"))
    try:
        part_a(tmp)
        part_b(tmp)
        part_c(tmp)
        part_d(tmp)
        part_e(tmp)
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    bad = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(bad)}")
    if bad:
        print("failed: " + "; ".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
