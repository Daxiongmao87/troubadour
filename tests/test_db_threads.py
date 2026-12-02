"""Short-lived threads do not leak database file handles; account jobs are capped.

Expected values, written before running (live 2026-11-30: "Too many open files" after a
change started a background thread per account per tick; each thread opened its own
SQLite connection and none was ever closed):

1. after 300 short threads have each read the store, the connections of the ended threads
   are closed: the store tracks no more connections than threads alive, and the WAL handles
   are released
2. round after round of 300 threads, the process's open files do not grow
3. account jobs: no more than MAX_RUNNING run at once; the rest are refused (tried again on
   the loop's next tick)

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["TROUBADOUR_ENV_FILE"] = ""
from server import account_jobs  # noqa: E402
from server.db import Store  # noqa: E402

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
store = Store(os.path.join(d, "t.db"))
uid = store.create_user("fd@e.dev", "pass-123")


def burst(n=300):
    ts = [threading.Thread(target=lambda: store.settings_get(uid)) for _ in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    t = threading.Thread(target=lambda: store.settings_get(uid))   # a new thread reaps
    t.start(); t.join()


burst()
check("1. ended threads' connections are closed: tracked <= alive, WAL handles released",
      len(store._conns) <= threading.active_count() + 1 and fds("t.db-wal") <= 3,
      f"tracked={len(store._conns)} wal={fds('t.db-wal')}")
first = fds()
burst(); burst()
check("2. round after round, open files do not grow (a leak adds ~300 a round)", fds() <= first + 30, f"{first} -> {fds()}")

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
