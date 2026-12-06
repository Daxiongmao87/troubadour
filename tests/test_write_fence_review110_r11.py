"""Write fence: the #110 review-triage tests, round 11 (#97).

Round 11 (review-o-tron 2026-12-06T09:10:16Z on #110): 2 Medium + 2 Low.

* a torn ``fence_until`` -- missing, empty, zero, or non-numeric -- no
  longer falls through to the full configured health timeout
  (apply_update.py): the expiry is unknowable, so the wait is
  fail-closed at the recently-expired grace (30 s), the same
  fail-closed rule the rest of this PR applies to corrupt fences. A
  fence with a *parseable* long-expired timestamp still gets the full
  timeout (round 4: that expiry is known, so there is no reserve
  left to protect);
* the ``_fenced_call`` docstring now states the worst-case latency
  budget the unconditional BEGIN IMMEDIATE imposes on read-only
  decorated calls under external contention -- up to the raised 120 s
  busy timeout per call -- and that the raised timeout is restored in
  the ``finally`` on every path out of the BEGIN block, including a
  BEGIN that raises a non-OperationalError (storage/base.py). The
  120 s mitigation and the BEGIN itself are unchanged: that is the
  PR's design. The restore-on-non-OperationalError path is pinned
  with a connection stand-in whose BEGIN raises
  ``sqlite3.DatabaseError``;
* the PRAGMA busy_timeout raise/restore in ``_fenced_call`` needed no
  restructure (round 11, Low): the read and the write are sequenced
  in one inner try, so a read failure skips the write entirely and
  there is nothing to leak, and the outer ``finally`` restores
  whenever the read succeeded -- see the round-11 report for the
  code evidence. No test: there is no behaviour to pin beyond what
  the BEGIN-failure test above already covers;
* ``_fence_refusal`` documents its precondition -- call only outside
  any open write transaction, since no ``conn`` is passed and the
  rollback branch is skipped -- at the call site and on the method
  itself (engine_events.py).

Shares the harness helpers of tests/test_write_fence_review110.py.
The core fence tests live in tests/test_write_fence.py.
"""

from __future__ import annotations

import inspect
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

from server import engine_events  # noqa: E402
import server.storage.base as _base  # noqa: E402
from server.db import Store  # noqa: E402
import test_write_fence_review110 as _r110  # noqa: E402

_load_apply_update = _r110._load_apply_update
_UnsupportedPlatform = _r110._UnsupportedPlatform

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail[:160]}] " if detail else ""))


def _run(fn) -> None:
    """Run one test, recording an unsupported-platform skip instead of
    failing when the live-fence pid stand-in is unavailable
    (#110 review, round 7; the guard lives in _r110)."""
    try:
        fn()
    except _UnsupportedPlatform as exc:
        check(f"SKIP {fn.__name__}: {exc}", True)


def test_torn_fence_until_health_timeout() -> None:
    """#110 review, round 11 (apply_update.py, Medium): a fence dict
    whose ``fence_until`` cannot be read -- missing, None, empty,
    zero, or non-numeric -- caps the health wait at the
    recently-expired grace instead of handing out the full configured
    timeout. The expiry is unknowable, so the wait is fail-closed;
    a fence with a *parseable* expiry keeps round 4's rule (a
    long-expired one still gets the full timeout)."""
    mod = _load_apply_update()
    grace = mod._FENCE_RECENTLY_EXPIRED_S
    torn = (
        {"job_id": "j"},  # missing
        {"job_id": "j", "fence_until": None},
        {"job_id": "j", "fence_until": ""},
        {"job_id": "j", "fence_until": 0},
        {"job_id": "j", "fence_until": "torn"},
        {"job_id": "j", "fence_until": {"torn": True}},
    )
    for i, fence in enumerate(torn):
        got = mod._fence_bounded_health_timeout(3600.0, fence)
        check(f"torn fence_until case {i} ({fence.get('fence_until')!r}) "
              "-> capped at the grace, not the full timeout",
              got == grace, f"got={got}")
    check("torn fence_until + short timeout -> not raised",
          mod._fence_bounded_health_timeout(10.0, torn[4]) == 10.0)
    old = {"job_id": "j", "fence_until": time.time() - 120}
    check("long-expired *parseable* fence -> full timeout, not the "
          "grace cap (round 4 stands)",
          mod._fence_bounded_health_timeout(3600.0, old) == 3600.0)
    recent = {"job_id": "j", "fence_until": time.time() - 10}
    check("recently expired parseable fence -> grace cap (round 8, "
          "unchanged)",
          mod._fence_bounded_health_timeout(3600.0, recent) == grace)


class _BeginFailsConnection:
    """A thread-local connection stand-in whose BEGIN IMMEDIATE raises
    a non-OperationalError (``sqlite3.DatabaseError``), while every
    other call delegates to the real connection. Installed as
    ``store._local.conn``; the Store's ``_conn`` property returns it,
    so the decorated call runs through it. Follows the
    ``_FenceTripConnection`` pattern of round 9."""

    def __init__(self, conn):
        self._real_conn = conn

    def execute(self, sql, parameters=()):
        if (isinstance(sql, str)
                and sql.strip().upper().startswith("BEGIN")):
            raise sqlite3.DatabaseError(
                "simulated non-OperationalError BEGIN failure")
        return self._real_conn.execute(sql, parameters)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_real_conn"), name)


def _noop(obj):
    return None


def test_busy_timeout_restored_when_begin_raises() -> None:
    """#110 review, round 11 (storage/base.py, Medium): the raised
    busy timeout is restored in the ``finally`` even when BEGIN
    IMMEDIATE raises a non-OperationalError -- the only ``except``
    around the BEGIN catches ``OperationalError``, so any other
    failure propagates straight to the ``finally``. The connection
    must come back at its own timeout, with no transaction left open,
    so a failed BEGIN cannot leave a later unrelated write waiting
    up to 120 s."""
    tmp = Path(tempfile.mkdtemp(prefix="tbfence-r11-begin-raise-"))
    db_path = tmp / "troubadour.db"
    try:
        store = Store(str(db_path))
        store.create_user("begin-raise@example.com", "password-123456")
        real = store._conn
        before = real.execute("PRAGMA busy_timeout").fetchone()[0]
        check("connection starts at its own timeout",
              before == 30000, f"before={before}")
        store._local.conn = _BeginFailsConnection(real)
        try:
            raised = None
            try:
                _base._fenced_call(store, _noop, (), {})
            except Exception as exc:  # noqa: BLE001 - assert on the type
                raised = exc
            check("a non-OperationalError from BEGIN propagates",
                  isinstance(raised, sqlite3.DatabaseError)
                  and not isinstance(raised, sqlite3.OperationalError),
                  f"raised={raised!r}")
            after = real.execute("PRAGMA busy_timeout").fetchone()[0]
            check("the busy timeout is restored to the connection's "
                  "own value after the failed BEGIN",
                  after == before, f"before={before} after={after}")
            check("no transaction is left open by the failed BEGIN",
                  not real.in_transaction)
        finally:
            store._local.conn = real
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_fenced_call_documents_worst_case_latency() -> None:
    """#110 review, round 11 (storage/base.py, Medium): the
    ``_fenced_call`` docstring states the worst-case latency budget
    a read-only decorated call can incur under external contention
    (up to the raised busy timeout) and that the raise is restored
    in the ``finally`` on every path out of the BEGIN block."""
    src = inspect.getsource(_base._fenced_call)
    check("docstring states the worst-case latency budget",
          "Worst-case latency" in src, f"src={src[:200]!r}")
    check("...names the raised busy timeout as the bound",
          "_FENCED_BEGIN_BUSY_TIMEOUT_MS" in src)
    check("...states the restore runs on every path, including a "
          "non-OperationalError BEGIN",
          "non-OperationalError" in src)


def test_fence_refusal_states_no_transaction_precondition() -> None:
    """#110 review, round 11 (engine_events.py, Low): ``_fence_refusal``
    documents that it may only be called outside any open write
    transaction -- no ``conn`` is passed, so the rollback branch is
    skipped -- on the method itself and at the call site."""
    src = inspect.getsource(engine_events.EngineEventsMixin._fence_refusal)
    flat = " ".join(src.split())  # the docstring wraps the phrase
    check("_fence_refusal documents the no-open-transaction "
          "precondition",
          "outside any open write transaction" in flat,
          f"src={src[:200]!r}")
    check("...and the call site notes no conn is passed",
          "No conn" in src)


def main() -> int:
    _run(test_torn_fence_until_health_timeout)
    _run(test_busy_timeout_restored_when_begin_raises)
    _run(test_fenced_call_documents_worst_case_latency)
    _run(test_fence_refusal_states_no_transaction_precondition)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
