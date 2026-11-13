"""Regression tests for gh #20 (server db): REST reads must not share
the writer's sqlite connection.

Script-style like the other tests/: plain checks, one PASS/FAIL line per
check, exit non-zero on any FAIL. Pure store, no server: a writer thread
opens a transaction, inserts an event, and holds it uncommitted for
~0.5s; readers on other threads must (1) not see the uncommitted row
through the store API (dirty read — the shared-connection defect),
(2) complete with no sqlite errors while the writer is mid-transaction,
(3) concurrent events_append writers still produce unique seqs.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


tmp = tempfile.mkdtemp()
store = Store(os.path.join(tmp, "t.db"))
uid = store.create_user("threads@x.io", "pass-123")
chat = store.chat_create(uid, "t")
before = len(store.events_after(chat["id"], 0))

errs: list[str] = []
dirty: list[int] = []


def reader():
    try:
        for _ in range(50):
            n = len(store.events_after(chat["id"], 0))
            if n != before:
                dirty.append(n)
            time.sleep(0.01)
    except Exception as exc:  # noqa: BLE001 - the defect under test
        errs.append(repr(exc))


def writer():
    try:
        conn = store._conn
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO events (chat_id, seq, type, payload, created_at)"
            " VALUES (?, 999999, 'x', '{}', 0)", (chat["id"],))
        time.sleep(0.5)
        conn.execute("DELETE FROM events WHERE seq = 999999")
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        errs.append(f"writer: {exc!r}")


threads = [threading.Thread(target=reader) for _ in range(4)]
threads.append(threading.Thread(target=writer))
t0 = time.time()
for t in threads:
    t.start()
for t in threads:
    t.join(timeout=10)

check("no_errors_during_write_tx", not errs, "; ".join(errs[:2]))
check("no_dirty_read", not dirty, f"readers saw {dirty[:3]}")
check("reads_fast", time.time() - t0 < 3, f"{time.time() - t0:.2f}s")

seqs: list[list[int]] = []
werr: list[str] = []


def appender():
    try:
        out = [store.events_append(chat["id"], "t", {"i": i})["seq"]
               for i in range(10)]
        seqs.append(out)
    except Exception as exc:  # noqa: BLE001
        werr.append(repr(exc))


ws = [threading.Thread(target=appender) for _ in range(6)]
for t in ws:
    t.start()
for t in ws:
    t.join(timeout=10)
all_seqs = [s for part in seqs for s in part]
check("concurrent_append_no_errors", not werr, "; ".join(werr[:2]))
check("seqs_unique", len(all_seqs) == 60 and len(set(all_seqs)) == 60,
      f"n={len(all_seqs)} unique={len(set(all_seqs))}")

fails = sum(1 for _, ok in RESULTS if not ok)
print(f"TOTAL {len(RESULTS)} FAIL {fails}")
sys.exit(1 if fails else 0)
