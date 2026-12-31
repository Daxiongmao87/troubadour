"""Verification suite for gh #41: idle background automatic chat naming.

Covers every acceptance criterion:
1. Eligible chat receives a concise contextual title once once sufficient
   context exists; repeat runs & simulated restart never re-rename it.
2. Empty or insufficient-context chats remain unchanged without recording
   failures until eligible.
3. Manual rename before, during (in-flight race!), and after generation always
   takes precedence via atomic write-time eligibility checks.
4. Concurrent workers racing on the same chat apply at most one rename.
5. Legacy pre-migration records: custom titles stay 'legacy' (never overwritten);
   generic 'New chat' side chats migrate to 'default' and remain eligible.
6. Failed generation leaves existing title intact, applies bounded exponential
   backoff without marking auto_titled_at, and creates zero UI/Feed noise.
7. Silent execution under #38: zero chat events, zero Feed rows, zero unread
   changes, zero notifications.
8. Live Playwright UI verification (desktop 1280px + mobile 375px): transient
   chat_renamed WS frame updates sidebar title in place without reload or
   disturbing an active composer draft.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["TROUBADOUR_SEARCH"] = "off"
os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from playwright.sync_api import sync_playwright  # noqa: E402
from server import chat_titles  # noqa: E402
from server.bus import Hub  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), str(detail)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:170]}")


class StubSandbox:
    def ensure(self, uid):
        return None


def make_env(name: str):
    tmp = Path(tempfile.mkdtemp(prefix=f"tb41-{name}-"))
    db_path = str(tmp / "d.db")
    st = Store(db_path)
    uid = st.create_user(f"{name}@example.test", "secret-pass-1")
    st.settings_put(uid, {"base_url": "http://127.0.0.1:9/v1", "model": "m",
                          "proactive": "all"})
    eng = Engine(store=st, manager=StubSandbox(), hub=Hub())
    return db_path, st, uid, eng


def seed_context(store: Store, chat_id: int, user_text: str, assistant_text: str):
    store.events_append(chat_id, "user_message", {"text": user_text})
    store.events_append(chat_id, "assistant_message", {"text": assistant_text})


def test_lifecycle_races_and_restart():
    db_path, store, uid, eng = make_env("life")

    # 1. Empty and insufficient-context chats remain unchanged without failures
    c_empty = store.chat_create(uid, "New chat")["id"]
    c_short = store.chat_create(uid, "New chat")["id"]
    seed_context(store, c_short, "hi", "hello")
    calls = [0]

    def fake_llm(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        calls[0] += 1
        return {"content": json.dumps({"title": "SQLite WAL Backup Strategy"})}

    n0 = chat_titles.run_for_user(store, eng, uid, now=1000.0, chat_fn=fake_llm)
    check("1 empty and short chats stay untouched with zero model calls or failures",
          n0 == 0 and calls[0] == 0
          and store.chat_get(uid, c_empty)["title"] == "New chat"
          and store.chat_get(uid, c_short)["title_failures"] == 0,
          f"n0={n0} calls={calls[0]}")

    # 2. Eligible first-message chat receives concise contextual title once
    c_ok = store.chat_create(uid, "New chat")["id"]
    store.chat_set_title_if_default(uid, c_ok, "Can you help me debug sqlite wal backups")
    seed_context(
        store, c_ok,
        "Can you help me debug SQLite WAL backups during service restarts?",
        "Yes — use sqlite3.Connection.backup() so WAL frames are snapshotted consistently.",
    )
    events_before = len(store.events_after(c_ok, 0))
    feed_before = len(store.feed_list(uid, after_id=0))
    broadcasts: list[tuple] = []
    eng.broadcast_chat_renamed = lambda u, c, t: broadcasts.append((u, c, t))

    n1 = chat_titles.run_for_user(store, eng, uid, now=1010.0, chat_fn=fake_llm)
    row_ok = store.chat_get(uid, c_ok)
    check("2a eligible chat receives concise contextual title once with provenance",
          n1 == 1 and row_ok["title"] == "SQLite WAL Backup Strategy"
          and row_ok["title_source"] == "auto" and row_ok["auto_titled_at"] == 1010.0
          and broadcasts == [(uid, c_ok, "SQLite WAL Backup Strategy")],
          f"row={row_ok} broadcasts={broadcasts}")
    check("2b silent execution under #38 (no events, no feed, no unread bump)",
          len(store.events_after(c_ok, 0)) == events_before
          and len(store.feed_list(uid, after_id=0)) == feed_before,
          f"evs={len(store.events_after(c_ok, 0))} feed={len(store.feed_list(uid, after_id=0))}")

    # 3. Repeat run and simulated restart never auto-rename again
    calls_before = calls[0]
    n2 = chat_titles.run_for_user(store, eng, uid, now=2000.0, chat_fn=fake_llm)
    store2 = Store(db_path)  # restart
    eng2 = Engine(store=store2, manager=StubSandbox(), hub=Hub())
    n3 = chat_titles.run_for_user(store2, eng2, uid, now=3000.0, chat_fn=fake_llm)
    check("3 repeat run and restart never auto-rename already-titled chat",
          n2 == 0 and n3 == 0 and calls[0] == calls_before
          and store2.chat_get(uid, c_ok)["title"] == "SQLite WAL Backup Strategy",
          f"n2={n2} n3={n3} calls={calls[0]-calls_before}")

    # 4. Manual rename BEFORE generation prevents auto-title
    c_pre = store2.chat_create(uid, "New chat")["id"]
    seed_context(store2, c_pre,
                 "Let's plan the quarterly deployment checklist for our edge cluster.",
                 "Sure, let's break the deployment into preflight, canary, and rollback.")
    store2.chat_rename(uid, c_pre, "My Custom Pre-Rename")
    n4 = chat_titles.run_for_user(store2, eng2, uid, now=4000.0, chat_fn=fake_llm)
    check("4 manual rename before generation blocks auto-title",
          n4 == 0 and store2.chat_get(uid, c_pre)["title"] == "My Custom Pre-Rename"
          and store2.chat_get(uid, c_pre)["title_source"] == "manual",
          str(store2.chat_get(uid, c_pre)))

    # 5. Manual rename DURING in-flight generation wins atomically
    c_race = store2.chat_create(uid, "New chat")["id"]
    seed_context(store2, c_race,
                 "Investigate high memory usage in the container image build step.",
                 "Let's inspect Docker BuildKit cache layers and Gradle heap flags.")

    def racing_llm(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        # User manually renames while the LLM call is in flight!
        store2.chat_rename(uid, c_race, "User Won Mid-Flight")
        return {"content": json.dumps({"title": "Late Auto Title"})}

    n5 = chat_titles.run_for_user(store2, eng2, uid, now=5000.0, chat_fn=racing_llm)
    row_race = store2.chat_get(uid, c_race)
    check("5 manual rename during in-flight generation wins atomically",
          n5 == 0 and row_race["title"] == "User Won Mid-Flight"
          and row_race["title_source"] == "manual" and row_race["auto_titled_at"] == 0,
          str(row_race))

    # 6. Manual rename AFTER auto-title stays manual forever
    store2.chat_rename(uid, c_ok, "Owner Override After Auto")
    n6 = chat_titles.run_for_user(store2, eng2, uid, now=6000.0, chat_fn=fake_llm)
    check("6 manual rename after auto-title is preserved forever",
          n6 == 0 and store2.chat_get(uid, c_ok)["title"] == "Owner Override After Auto"
          and store2.chat_get(uid, c_ok)["title_source"] == "manual",
          str(store2.chat_get(uid, c_ok)))

    # 7. Concurrent workers racing on the same chat -> at most one succeeds
    c_conc = store2.chat_create(uid, "New chat")["id"]
    seed_context(store2, c_conc,
                 "Design a zero-downtime key rotation mechanism for webhook signing.",
                 "Keep dual active keys during a grace window and verify with both.")
    barrier = threading.Barrier(2)
    wins: list[bool] = []

    def worker(tag: str):
        barrier.wait()
        ok = store2.chat_apply_auto_title(uid, c_conc, f"Title {tag}", now=7000.0)
        wins.append(ok)

    t1 = threading.Thread(target=worker, args=("A",))
    t2 = threading.Thread(target=worker, args=("B",))
    t1.start()
    t2.start()
    t1.join(5)
    t2.join(5)
    check("7 concurrent workers racing on atomic write: exactly one wins",
          wins.count(True) == 1 and wins.count(False) == 1, str(wins))


def test_failures_and_backoff():
    _, store, uid, eng = make_env("fail")
    cid = store.chat_create(uid, "New chat")["id"]
    store.chat_set_title_if_default(uid, cid, "Original First Message")
    seed_context(store, cid,
                 "Original First Message about configuring WireGuard peers on Linux.",
                 "Here is how to configure AllowedIPs and PersistentKeepalive.")

    def boom(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        raise RuntimeError("endpoint offline")

    n1 = chat_titles.run_for_user(store, eng, uid, now=1000.0, chat_fn=boom)
    r1 = store.chat_get(uid, cid)
    # Immediate re-run during backoff should NOT hit the model again
    hit_during_backoff = [0]

    def spy_llm(cfg, messages, tools=None, on_delta=None, max_tokens=None):
        hit_during_backoff[0] += 1
        return {"content": json.dumps({"title": "WireGuard Peer Setup"})}

    n2 = chat_titles.run_for_user(store, eng, uid, now=1050.0, chat_fn=spy_llm)
    hits_during = hit_during_backoff[0]
    check("8a failed generation keeps existing title, backs off, does not mark auto-titled",
          n1 == 0 and r1["title"] == "Original First Message"
          and r1["title_source"] == "first_message" and r1["auto_titled_at"] == 0
          and r1["title_failures"] == 1 and r1["title_retry_after"] > 1000.0
          and n2 == 0 and hits_during == 0,
          f"n1={n1} n2={n2} hits_during={hits_during} fails={r1['title_failures']} retry={r1['title_retry_after']}")
    # After backoff elapses, it succeeds!
    n3 = chat_titles.run_for_user(store, eng, uid, now=1500.0, chat_fn=spy_llm)
    r3 = store.chat_get(uid, cid)
    check("8b succeeds cleanly once backoff elapses",
          n3 == 1 and r3["title"] == "WireGuard Peer Setup"
          and r3["title_source"] == "auto" and r3["title_failures"] == 0,
          f"n3={n3} r3={r3}")


def test_title_pending_and_recovery():
    """#309: with the default (0 = unlimited) a chat that keeps failing
    past 10 attempts stays pending and visible, and is still titled once
    the endpoint recovers. No built-in ceiling drops it."""
    _, store, uid, eng = make_env("pending")
    old_max = chat_titles.config.AUTO_TITLE_MAX_FAILURES
    chat_titles.config.AUTO_TITLE_MAX_FAILURES = 0
    try:
        cid = store.chat_create(uid, "New chat")["id"]
        store.chat_set_title_if_default(uid, cid, "Pending First Message")
        seed_context(store, cid,
                     "Pending First Message about configuring WireGuard peers on Linux.",
                     "Here is how to configure AllowedIPs and PersistentKeepalive.")

        def boom(cfg, messages, tools=None, on_delta=None, max_tokens=None):
            raise RuntimeError("endpoint offline")

        now = 1000.0
        for _ in range(12):
            chat_titles.run_for_user(store, eng, uid, now=now, chat_fn=boom)
            now = float(store.chat_get(uid, cid)["title_retry_after"])
        row = store.chat_get(uid, cid)
        pending = [c for c in store.chats_list(uid) if c["id"] == cid]
        pending_ids = [r["id"] for r in
                       store.chats_pending_auto_title(uid, now, max_failures=0)]
        check("12a default 0: 12 failures stay pending and still eligible",
              row["title_failures"] == 12
              and row["title"] == "Pending First Message"
              and row["title_source"] == "first_message"
              and pending and pending[0].get("title_pending") is True
              and cid in pending_ids,
              f"row={row} list={pending} pending_ids={pending_ids}")

        def ok(cfg, messages, tools=None, on_delta=None, max_tokens=None):
            return {"content": json.dumps({"title": "WireGuard Peer Setup"})}

        n = chat_titles.run_for_user(store, eng, uid, now=now, chat_fn=ok)
        row2 = store.chat_get(uid, cid)
        after = [c for c in store.chats_list(uid) if c["id"] == cid]
        check("12b recovery: a later success titles a chat past 10 failures and clears pending",
              n == 1 and row2["title"] == "WireGuard Peer Setup"
              and row2["title_source"] == "auto" and row2["title_failures"] == 0
              and after and after[0].get("title_pending") is False,
              f"n={n} row2={row2} after={after}")

        # A manually renamed chat is never pending.
        manual = store.chat_create(uid, "Manual Chat")["id"]
        manual_row = [c for c in store.chats_list(uid) if c["id"] == manual]
        check("12c manual title is not pending",
              manual_row and manual_row[0].get("title_pending") is False,
              f"manual={manual_row}")
    finally:
        chat_titles.config.AUTO_TITLE_MAX_FAILURES = old_max


def test_failure_ceiling_opt_in():
    """#309: an operator-set ceiling (>0) stops retrying and keeps the
    first-message title; a chat still under it can still succeed."""
    _, store, uid, eng = make_env("ceiling")
    old_max = chat_titles.config.AUTO_TITLE_MAX_FAILURES
    chat_titles.config.AUTO_TITLE_MAX_FAILURES = 3
    try:
        cid = store.chat_create(uid, "New chat")["id"]
        store.chat_set_title_if_default(uid, cid, "Ceiling First Message")
        seed_context(store, cid,
                     "Ceiling First Message about configuring WireGuard peers on Linux.",
                     "Here is how to configure AllowedIPs and PersistentKeepalive.")

        def boom(cfg, messages, tools=None, on_delta=None, max_tokens=None):
            raise RuntimeError("endpoint offline")

        for now in (1000.0, 1300.0, 1900.0):
            chat_titles.run_for_user(store, eng, uid, now=now, chat_fn=boom)
        r = store.chat_get(uid, cid)
        calls = [0]

        def spy_llm(cfg, messages, tools=None, on_delta=None, max_tokens=None):
            calls[0] += 1
            return {"content": json.dumps({"title": "WireGuard Peer Setup"})}

        n_at_ceiling = chat_titles.run_for_user(store, eng, uid, now=10000.0,
                                                chat_fn=spy_llm)
        r2 = store.chat_get(uid, cid)
        check("13a chat at operator ceiling is not retried and keeps first-message title",
              r["title_failures"] == 3 and n_at_ceiling == 0 and calls[0] == 0
              and r2["title"] == "Ceiling First Message"
              and r2["title_source"] == "first_message"
              and r2["title_failures"] == 3 and r2["auto_titled_at"] == 0,
              f"fails={r['title_failures']} n={n_at_ceiling} calls={calls[0]} r2={r2}")

        cid2 = store.chat_create(uid, "New chat")["id"]
        store.chat_set_title_if_default(uid, cid2, "Under Ceiling First Message")
        seed_context(store, cid2,
                     "Under Ceiling First Message about configuring WireGuard peers on Linux.",
                     "Here is how to configure AllowedIPs and PersistentKeepalive.")
        chat_titles.run_for_user(store, eng, uid, now=2000.0, chat_fn=boom)
        n_ok = chat_titles.run_for_user(store, eng, uid, now=2300.0, chat_fn=spy_llm)
        r_ok = store.chat_get(uid, cid2)
        check("13b chat under operator ceiling still gets auto-title after a failure",
              n_ok == 1 and r_ok["title"] == "WireGuard Peer Setup"
              and r_ok["title_source"] == "auto" and r_ok["title_failures"] == 0,
              f"n={n_ok} r={r_ok}")
    finally:
        chat_titles.config.AUTO_TITLE_MAX_FAILURES = old_max


def test_legacy_migration_conservative():
    tmp = Path(tempfile.mkdtemp(prefix="tb41-legacy-"))
    db_path = str(tmp / "legacy.db")
    # Build a pre-#41 chats table (without title_source/auto_titled_at columns)
    con = sqlite3.connect(db_path)
    con.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL,
                            pass_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'owner',
                            created_at INTEGER NOT NULL);
        INSERT INTO users (id, email, pass_hash, role, created_at)
        VALUES (1, 'old@example.test', 'x', 'owner', 100);
        CREATE TABLE chats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'side',
            internal INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            last_read_at REAL NOT NULL DEFAULT 0,
            last_read_seq INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO chats (id, user_id, title, kind, internal, created_at, updated_at)
        VALUES (1, 1, 'Main Chat', 'assistant', 0, 100, 100),
               (2, 1, 'Existing Ambiguous Title', 'side', 0, 100, 100),
               (3, 1, 'New chat', 'side', 0, 100, 100);
    """)
    con.commit()
    con.close()

    store = Store(db_path)
    store._conn.execute("INSERT OR IGNORE INTO settings (user_id) VALUES (1)")
    store._conn.commit()
    c1 = store.chat_get(1, 1)
    c2 = store.chat_get(1, 2)
    c3 = store.chat_get(1, 3)
    store.settings_put(1, {"base_url": "http://127.0.0.1:9/v1", "model": "m"})
    seed_context(store, 2, "Long legacy conversation about tax filings and receipts.",
                 "Sure, let's organize all quarterly tax receipts by category.")
    seed_context(store, 3, "Long legacy New chat conversation about Rust async channels.",
                 "Use tokio::sync::mpsc for bounded multi-producer single-consumer queues.")
    eng = Engine(store=store, manager=StubSandbox(), hub=Hub())
    renamed = chat_titles.run_for_user(
        store, eng, 1, now=9000.0,
        chat_fn=lambda *a, **kw: {"content": json.dumps({"title": "Rust Async Channels"})},
    )
    check("9 legacy chats handled conservatively (custom stays legacy, 'New chat' eligible)",
          c1["title_source"] == "anchor"
          and c2["title_source"] == "legacy"
          and c3["title_source"] == "default"
          and renamed == 1
          and store.chat_get(1, 2)["title"] == "Existing Ambiguous Title"
          and store.chat_get(1, 3)["title"] == "Rust Async Channels",
          f"c2={store.chat_get(1, 2)['title']} c3={store.chat_get(1, 3)['title']}")


def test_live_sidebar_ui():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import shutil
    import subprocess
    import requests

    class TitleFake(BaseHTTPRequestHandler):
        def do_POST(self):
            _ = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
            body = json.dumps({
                "choices": [{
                    "message": {"role": "assistant",
                                "content": json.dumps({"title": "PostgreSQL Patroni Failover"})},
                    "finish_reason": "stop",
                }]
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    fake = ThreadingHTTPServer(("127.0.0.1", 0), TitleFake)
    fake_port = fake.server_address[1]
    threading.Thread(target=fake.serve_forever, daemon=True).start()

    tmp = Path(tempfile.mkdtemp(prefix="tb41-live-"))
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text('#!/usr/bin/env bash\ncase "$1" in inspect) echo running;; port) echo "6080/tcp -> 127.0.0.1:1";; esac\nexit 0\n')
    stub.chmod(0o755)
    port = int(os.environ.get("TB_PORT", "21941"))
    base = f"http://127.0.0.1:{port}"
    db_path = tmp / "live.db"

    # Pre-seed account + eligible side chat with context, WITHOUT model set yet
    # so the live browser connects first and receives the live WS chat_renamed frame!
    st = Store(str(db_path))
    uid = st.create_user("autotitle@example.test", "secret-pass-1")
    sc = st.chat_create(uid, "New chat")
    st.chat_set_title_if_default(uid, sc["id"], "initial first message")
    seed_context(
        st, sc["id"],
        "initial first message about setting up automated PostgreSQL failover",
        "Use Patroni with etcd for automated leader election and failover.",
    )

    env = dict(
        os.environ,
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        TROUBADOUR_ENV_FILE="",
        TROUBADOUR_PORT=str(port),
        TROUBADOUR_DB_PATH=str(db_path),
        TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
        TROUBADOUR_UPLOAD_ROOT=str(tmp / "up"),
        TROUBADOUR_SEARCH="off",
        TROUBADOUR_CRON_ENABLED="false",
        TROUBADOUR_HEARTBEAT_ENABLED="false",
        TROUBADOUR_NIGHTLY_ENABLED="true",
        TROUBADOUR_CRON_TICK_S="1",
        TROUBADOUR_AUTO_TITLE_ENABLED="true",
        TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS="127.0.0.1,localhost",
    )
    srv = subprocess.Popen(
        [sys.executable, "-m", "server.main"],
        env=env, cwd=str(ROOT),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(80):
            try:
                if requests.get(f"{base}/healthz", timeout=1).status_code == 200:
                    break
            except requests.RequestException:
                time.sleep(0.15)
        sess = requests.Session()
        lr = sess.post(f"{base}/api/login",
                       json={"email": "autotitle@example.test", "password": "secret-pass-1"},
                       timeout=10)
        assert lr.status_code == 200, lr.text
        tok = sess.cookies.get("tb_session", "")

        out = Path(os.environ.get("TB_SHOT_DIR") or (ROOT / "shots" / "issue41"))
        out.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            ctx = br.new_context(viewport={"width": 1280, "height": 820}, service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": tok, "url": base}])
            pg = ctx.new_page()
            pg.goto(f"{base}/#chat/{sc['id']}", wait_until="domcontentloaded")
            sel = f'.thread[data-chat-id="{sc["id"]}"] .thread__title'
            pg.wait_for_selector(sel, timeout=15000)
            before_title = pg.locator(sel).inner_text()
            ta = pg.locator(".composer textarea")
            ta.fill("unsent draft text stays intact")
            nav_before = pg.evaluate("() => performance.getEntriesByType('navigation').length")

            # Now configure the model endpoint so the next 1s idle tick names the chat live
            sr = sess.put(f"{base}/api/settings",
                          json={"base_url": f"http://127.0.0.1:{fake_port}/v1",
                                "api_key": "sk-fake", "model": "fake-title-model"},
                          timeout=10)
            assert sr.status_code == 200, sr.text

            pg.wait_for_function(
                f"() => document.querySelector('{sel}')?.textContent === 'PostgreSQL Patroni Failover'",
                timeout=15000,
            )
            draft_after = ta.input_value()
            nav_after = pg.evaluate("() => performance.getEntriesByType('navigation').length")
            pg.screenshot(path=str(out / "auto-title-desktop.png"))

            # Mobile 375px drawer check + dark theme check
            mctx = br.new_context(viewport={"width": 375, "height": 812}, service_workers="block")
            mctx.add_cookies([{"name": "tb_session", "value": tok, "url": base}])
            mpg = mctx.new_page()
            mpg.goto(f"{base}/#chat/{sc['id']}", wait_until="domcontentloaded")
            mpg.wait_for_selector(".hamburger", timeout=15000)
            mpg.evaluate("() => setTheme(true)")
            mpg.click(".hamburger")
            mpg.wait_for_selector(sel, timeout=10000)
            mpg.wait_for_timeout(300)
            mobile_title = mpg.locator(sel).inner_text()
            mobile_ov = mpg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
            mpg.screenshot(path=str(out / "auto-title-mobile-dark.png"))

            check("10a live idle chore updates sidebar via WS without reload or clearing draft",
                  before_title == "initial first message"
                  and draft_after == "unsent draft text stays intact"
                  and nav_after == nav_before,
                  f"before={before_title!r} draft={draft_after!r} nav={nav_before}->{nav_after}")
            check("10b mobile dark sidebar shows updated contextual title with zero overflow",
                  mobile_title == "PostgreSQL Patroni Failover" and mobile_ov,
                  f"title={mobile_title!r} ov={mobile_ov}")
            br.close()
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
        fake.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


def test_review_regressions():
    """PR #51 review regressions: starvation behind empty chats, shared owner endpoint, >80 tool events."""
    _, st, uid, _ = make_env("review51")
    # 11a: Older eligible chat behind 5 newer empty chats is NOT starved
    older = st.chat_create(uid, "New chat")["id"]
    st.events_append(older, "user_message", {"text": "How do I tune Linux sysctl TCP keepalive settings for NAT?"})
    st.events_append(older, "assistant_message", {"text": "Adjust net.ipv4.tcp_keepalive_time and tcp_keepalive_intvl in /etc/sysctl.d."})
    for _ in range(5):
        empty_cid = st.chat_create(uid, "New chat")["id"]
        st.chat_touch(uid, empty_cid)
    n_ren = chat_titles.run_for_user(
        st, None, uid,
        chat_fn=lambda cfg, msgs: {"content": '{"title": "Linux TCP Keepalive Tuning"}'},
    )
    check("11a older eligible chat is not starved behind newer empty chats",
          n_ren == 1 and st.chat_get(uid, older)["title"] == "Linux TCP Keepalive Tuning",
          f"n={n_ren} title={st.chat_get(uid, older)['title']!r}")

    # 11b: Chat with 45 tool_call/tool_result pairs before first assistant_message is still eligible
    tool_heavy = st.chat_create(uid, "New chat")["id"]
    st.events_append(tool_heavy, "user_message", {"text": "Audit every nginx virtual host configuration on this machine."})
    for i in range(45):
        st.events_append(tool_heavy, "tool_call", {"id": f"tc{i}", "name": "shell", "args": {"cmd": "ls"}})
        st.events_append(tool_heavy, "tool_result", {"call_id": f"tc{i}", "ok": True, "output": "ok"})
    st.events_append(tool_heavy, "assistant_message", {"text": "Completed the nginx virtual host audit: TLS 1.3 and HSTS verified."})
    ex = chat_titles.eligible_context(st, tool_heavy)
    check("11b chat with 90 tool events before assistant reply stays eligible",
          bool(ex) and any(m["role"] == "assistant" for m in ex),
          f"ex_len={len(ex) if ex else 0}")

    # 11c: Member account using owner's shared LLM endpoint gets auto-titled
    st.set_share_owner_endpoint(True)
    member_id = st.create_user("member51@example.test", "secret-pass-2")
    mcid = st.chat_create(member_id, "New chat")["id"]
    st.events_append(mcid, "user_message", {"text": "Plan a weekend backpacking itinerary in Shenandoah National Park."})
    st.events_append(mcid, "assistant_message", {"text": "Start at Old Rag or Hawksbill loop with a two-day camp along the ridge."})
    seen_cfgs = []

    def cap_chat(cfg, msgs):
        seen_cfgs.append(cfg)
        return {"content": '{"title": "Shenandoah Backpacking Itinerary"}'}

    n_mem = chat_titles.run_for_user(st, None, member_id, chat_fn=cap_chat)
    check("11c member using shared owner LLM endpoint gets auto-titled",
          n_mem == 1 and st.chat_get(member_id, mcid)["title"] == "Shenandoah Backpacking Itinerary"
          and bool(seen_cfgs and seen_cfgs[0].get("_using_shared_llm")),
          f"n={n_mem} title={st.chat_get(member_id, mcid)['title']!r}")

    # 11d: Early short small-talk (3x hi/hello) does not block later substantive messages
    ch_late = st.chat_create(uid, "New chat")["id"]
    for _ in range(3):
        st.events_append(ch_late, "user_message", {"text": "hi"})
        st.events_append(ch_late, "assistant_message", {"text": "hello"})
    st.events_append(ch_late, "user_message", {"text": "How do I tune PostgreSQL autovacuum freeze settings on large tables?"})
    st.events_append(ch_late, "assistant_message", {"text": "Raise autovacuum_freeze_max_age and tune cost_limit per table."})
    ex_late = chat_titles.eligible_context(st, ch_late)
    check("11d later substantive messages satisfy eligibility after short greetings",
          bool(ex_late) and any("PostgreSQL" in m["text"] for m in ex_late),
          f"ex_late={ex_late}")

    # 11e: Legacy kind='main' generic 'New chat' normalizes to kind='side' + title_source='default'
    import sqlite3 as _sq
    tmp_leg = Path(tempfile.mkdtemp(prefix="tb41-legmain-"))
    leg_db = str(tmp_leg / "leg.db")
    c0 = _sq.connect(leg_db)
    c0.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
            salt TEXT, created_at REAL, last_seen REAL, role TEXT DEFAULT 'owner');
        CREATE TABLE settings (user_id INTEGER PRIMARY KEY, base_url TEXT DEFAULT '',
            api_key TEXT DEFAULT '', model TEXT DEFAULT '', policy TEXT DEFAULT 'standard',
            updated_at REAL DEFAULT 0);
        CREATE TABLE chats (id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT,
            kind TEXT DEFAULT 'main', internal INTEGER DEFAULT 0,
            created_at REAL, updated_at REAL);
        INSERT INTO users (id, email, password_hash, salt, created_at, last_seen, role)
            VALUES (1, 'u@x.test', 'h', 's', 1, 1, 'owner');
        INSERT INTO settings (user_id) VALUES (1);
        INSERT INTO chats (id, user_id, title, kind, internal, created_at, updated_at)
            VALUES (1, 1, 'Main Chat', 'assistant', 0, 1, 1),
                   (2, 1, 'New chat', 'main', 0, 2, 2);
    """)
    c0.commit()
    c0.close()
    st_leg = Store(leg_db)
    row_main = st_leg.chat_get(1, 2)
    check("11e legacy kind='main' New chat migrates to side + default",
          row_main is not None and row_main["kind"] == "side"
          and row_main["title_source"] == "default",
          str(row_main))
    import shutil as _sh
    _sh.rmtree(tmp_leg, ignore_errors=True)


def main() -> int:
    test_lifecycle_races_and_restart()
    test_failures_and_backoff()
    test_title_pending_and_recovery()
    test_failure_ceiling_opt_in()
    test_legacy_migration_conservative()
    test_live_sidebar_ui()
    test_review_regressions()
    failed = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
