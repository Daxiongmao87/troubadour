"""Short-lived threads do not leak database file handles; account jobs are capped.

Expected values, written before running (live 2026-11-30: "Too many open files" after a
change started a background thread per account per tick; each thread opened its own
SQLite connection and none was ever closed):

1. after 300 short threads have each read the store, the connections of the ended threads
   are closed: the store tracks no more connections than threads alive, and the WAL handles
   are released
2. every round closes all 300 connections and final shutdown releases every database handle
3. account jobs: no more than MAX_RUNNING run at once; the rest are refused (tried again on
   the loop's next tick)

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["TROUBADOUR_ENV_FILE"] = ""
from server import account_jobs
from server.db import Store

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def fds(suffix=None):
    n = 0
    for f in os.listdir(f"/proc/{os.getpid()}/fd"):
        try:
            target = os.readlink(f"/proc/{os.getpid()}/fd/{f}")
        except OSError:
            continue
        if suffix is None or target.endswith(suffix):
            n += 1
    return n


d = tempfile.mkdtemp(prefix="tbfd-", dir="/dev/shm" if os.path.isdir("/dev/shm") else None)
db = os.path.join(d, "t.db")
baseline = fds()
store = Store(db)
uid = store.create_user("fd@e.dev", "pass-123")


def burst(n=300):
    connections = []

    def read():
        store.settings_get(uid)
        # Hold a reference so garbage collection cannot hide a missed close.
        connections.append(store._conn)

    ts = [threading.Thread(target=read) for _ in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    t = threading.Thread(target=lambda: store.settings_get(uid))   # a new thread reaps
    t.start(); t.join()

    closed = 0
    for conn in connections:
        try:
            conn.execute("SELECT 1")
        except sqlite3.ProgrammingError as exc:
            if "closed" not in str(exc):
                raise
            closed += 1
    check("all worker connections explicitly closed", closed == n, f"{closed}/{n}")
    check("only main and reaper remain", len(store._conns) == 2 and fds(db + "-wal") == 2,
          f"tracked={len(store._conns)} wal={fds(db + '-wal')}")


for _ in range(3):
    burst()

# SQLite can defer closing database descriptors while locks are held.
# Check the whole process after releasing the final lock, including any
# descriptors left behind outside the store's registry.
store._reap()
store._conn.close()
check("no database descriptors remain", not any(fds(db + suffix) for suffix in ("", "-wal", "-shm")))
check("open files return to baseline", fds() <= baseline, f"{baseline} -> {fds()}")

gate = threading.Event()
started = [account_jobs.spawn("cap", i, gate.wait, 10) for i in range(account_jobs.MAX_RUNNING + 3)]
time.sleep(0.2)
check("3. no more than MAX_RUNNING account jobs at once",
      sum(started) == account_jobs.MAX_RUNNING and not any(started[account_jobs.MAX_RUNNING:]),
      f"started={sum(started)} of {len(started)}")
gate.set()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
