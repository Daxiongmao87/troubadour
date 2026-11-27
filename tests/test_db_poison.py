"""gh #50 regression: a failed write must not poison the shared DB.

Incident (2026-11-16, live unit): one request raised between its
first INSERT and its commit; the thread-local sqlite connection kept
the WAL write transaction open forever, and every later write 500'd
'database is locked' for ALL accounts until the process restarted.
The natural same-email race no longer poisons (the IntegrityError
lands on an EMPTY transaction, which takes no WAL write lock -
observed [400, 400] with later writes fine), so this suite forces
the poisoning shape directly: a raise on the statement AFTER a
successful write.

Checks (Store-level, the layer where the defect and the fix live;
no server, no ports):
1. Worker A runs create_user with an injected raise on the second
   statement: it propagates (the route would 500).
2. Worker B (fresh Store, fresh connection - another pool worker or
   the engine thread) creates an UNRELATED user within 2 s.
3. The half-created user (users row without settings) is invisible -
   not from B, and not after worker A's NEXT create_user commits
   from its own connection (the stale-transaction join is the
   silent half of the incident).
4. A's connection still works afterwards, and A's next commit does
   not resurrect the half-created rows.
5. Source-level pin: every method of the Store (server/db.py and the
   mixins in server/storage/*.py) carrying a write
   keyword carries @_rolls_back (decorator loss or a new undecorated
   write method reopens the incident; negative control proves the
   scanner bites).
Script-style: PASS/FAIL lines, exit = fail count.
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:180]}]" if detail else ""))


class _BoomConn:
    """Connection proxy: forwards everything, raises on the Nth
    execute. Stands in for 'a later statement blew up' - which
    statement and why is irrelevant to the expected behavior."""

    def __init__(self, real: sqlite3.Connection, boom_at: int) -> None:
        self._real = real
        self._n = 0
        self._boom_at = boom_at

    def execute(self, sql, *a, **k):
        self._n += 1
        if self._n == self._boom_at:
            raise RuntimeError("injected mid-transaction failure")
        return self._real.execute(sql, *a, **k)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _lookup(db: str, email: str):
    """Reader that reports poisoning as a failure detail, never a
    traceback: on the poisoned tree even Store() schema init blocks."""
    try:
        return Store(db).get_user_by_email(email), None
    except BaseException as exc:  # noqa: BLE001
        return None, repr(exc)[:120]


def _undecorated_writes(src: str) -> list[str]:
    """Names of write-carrying methods missing @_rolls_back.

    gh #50's fix owner is the decorator; the enumeration is the
    fragile half (the first keyword pass missed grant_add's
    'INSERT OR IGNORE INTO'), so it is scanned over-broad (any
    INSERT/UPDATE/DELETE/REPLACE word) and pinned here instead of
    remembered. False positives are harmless — the decorator is a
    no-op on a clean connection; misses are the incident.
    """
    lines = src.split("\n")
    defs = [(i, m.group(1)) for i, ln in enumerate(lines)
            if (m := re.match(r"    def (\w+)\(", ln))]
    missing = []
    for k, (dl, name) in enumerate(defs):
        end = defs[k + 1][0] if k + 1 < len(defs) else len(lines)
        # A 4-space def's body ends where its block does: the first
        # column-0 line below it. Without that cut, a nested def that
        # is not a class method (`_rolls_back`'s own `inner`) sweeps
        # the module-level schema constants under it and reads their
        # ON DELETE CASCADE as a write of its own. The cut is above
        # the grant_add span, so the negative control still bites.
        for j in range(dl + 1, end):
            if lines[j][:1] not in (" ", "\t", ""):
                end = j
                break
        if not any(re.search(r"\bINSERT\b|\bUPDATE\b|\bDELETE\b"
                             r"|\bREPLACE\b", b) for b in lines[dl:end]):
            continue
        head = "\n".join(lines[max(0, dl - 3):dl])
        if "@_rolls_back" not in head:
            missing.append(name)
    return missing


def main() -> int:
    db = os.path.join(tempfile.mkdtemp(prefix="tb-poison50-"), "t.db")

    # A's worker: schema init ran its executes BEFORE injection, so
    # boom_at=2 lands on the INSERT settings, after INSERT users.
    sa = Store(db)
    err_a: list[BaseException] = []

    def worker_a() -> None:
        try:
            sa._local.conn = _BoomConn(sa._conn, 2)
            sa.create_user("poison@x.io", "pass-1234")
        except BaseException as exc:  # noqa: BLE001
            err_a.append(exc)

    ta = threading.Thread(target=worker_a)
    ta.start()
    ta.join(timeout=15)
    check("A's mid-transaction raise propagates",
          bool(err_a) and "injected" in str(err_a[0]),
          repr(err_a[:1])[:120])

    # B: another worker's fresh connection must still be able to write.
    err_b: list[BaseException] = []
    uid_b: list[int] = []

    def worker_b() -> None:
        try:
            uid_b.append(Store(db).create_user("victim@x.io",
                                               "pass-1234"))
        except BaseException as exc:  # noqa: BLE001
            err_b.append(exc)

    t0 = time.time()
    tb = threading.Thread(target=worker_b)
    tb.start()
    tb.join(timeout=2.0)
    dt = time.time() - t0
    check("B creates an unrelated user despite A's failure",
          not err_b and not tb.is_alive(),
          f"{dt:.2f}s " + (repr(err_b[:1])[:140] if err_b else ""))

    half, err_open = _lookup(db, "poison@x.io")
    check("half-created poison user invisible to B",
          half is None and err_open is None,
          str(err_open if err_open else half)[:100])

    # A's own next commit must not sweep the stale transaction in.
    err_a2: list[BaseException] = []

    def worker_a2() -> None:
        try:
            sa.create_user("third@x.io", "pass-1234")
        except BaseException as exc:  # noqa: BLE001
            err_a2.append(exc)

    ta2 = threading.Thread(target=worker_a2)
    ta2.start()
    ta2.join(timeout=10)
    check("A's connection still usable afterwards",
          not err_a2 and not ta2.is_alive(), repr(err_a2[:1])[:140])

    half2, err_open2 = _lookup(db, "poison@x.io")
    check("poison user still absent after A's next commit",
          half2 is None and err_open2 is None,
          str(err_open2 if err_open2 else half2)[:100])

    # the Store is assembled from mixins (server/storage/): scan them all
    parts = [ROOT / "server" / "db.py",
             *sorted((ROOT / "server" / "storage").glob("*.py"))]
    src = "\n".join(p.read_text() for p in parts)
    check("the scan covers every mixin module",
          len(parts) >= 12 and "def grant_add" in src
          and "def create_user" in src, f"{len(parts)} files")
    check("every write method carries @_rolls_back",
          _undecorated_writes(src) == [],
          str(_undecorated_writes(src))[:140])
    mutated = src.replace("    @_rolls_back\n    def grant_add",
                          "    def grant_add")
    bitten = mutated != src and _undecorated_writes(mutated) == ["grant_add"]
    check("negative control: scanner reports a stripped decorator",
          bitten, f"changed={mutated != src}")

    return sum(1 for _, ok, _ in RESULTS if not ok)


if __name__ == "__main__":
    sys.exit(main())
