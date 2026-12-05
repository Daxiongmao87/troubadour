"""GitHub #93: the acceptance ledger — every acceptance listed with the
evidence claimed, an owner mark per acceptance, and a visible overclaim rate.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. Pure store +
engine; no network, no browser, no server. The HTTP routes and the Projects
tab rendering are pinned by tests/test_acceptance_ledger_ui.py.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:170]}")


class Hub:
    def publish(self, *a):
        pass

    def count(self, chat_id):
        return 0


class Manager:
    def ensure(self, uid):
        return {"mode": "stub"}

    def run(self, uid, cmd, stdin=None):
        return {"rc": 0, "out": "stub out", "err": ""}

    def get_takeover(self, uid):
        return False


MARKER = "audit-output: all 40 records imported"
PROPOSAL = {
    "summary": "Imported records.",
    "not_done": "No exports were requested.",
    "evidence": ["import-check"],
    "evidence_detail": [{"cmd": 'shell {"cmd": "import-check"}', "out": MARKER, "ok": True}],
    "verdicts": [{"text": "Import all 40", "origin": "owner",
                  "verdict": "met", "how": "Checked the import log"}],
    "notes": ["Open objection from the independent reader: the export "
              "was not verified."],
    "submitted_at": time.time(),
}


def accept_project(store, eng, uid, title, now=None):
    """Seed one project, submit it with the canned proposal, accept it."""
    now = now or time.time()
    row = store.project_add(uid, title, "Import all records", now, 5, 1000)
    store.project_submit(row["id"], dict(PROPOSAL), now)
    decided = eng.project_decide(uid, row["id"], "accept")
    return row["id"], decided


def run():
    tmp = Path(tempfile.mkdtemp(prefix="tbacc-"))
    store = Store(str(tmp / "d.db"))
    eng = Engine(store, Manager(), Hub())
    uid = store.create_user("owner@example.test", "pass-1")
    peer = store.create_user("other@example.test", "pass-2")
    now = time.time()

    pid, decided = accept_project(store, eng, uid, "Import audit", now)
    check("accepting a submitted project succeeds", decided is not None
          and decided["status"] == "done")
    rows = store.project_acceptance_list(uid)
    check("the ledger lists the acceptance", len(rows) == 1
          and rows[0]["project_id"] == pid)
    check("the ledger carries the evidence claimed at submit time",
          rows[0]["evidence"] == ["import-check"]
          and MARKER in json.dumps(rows[0]["evidence_detail"]))
    check("the ledger carries the verdicts and how",
          rows[0]["verdicts"]
          == [{"text": "Import all 40", "origin": "owner",
               "verdict": "met", "how": "Checked the import log"}])
    check("the snapshot keeps the disclosed caveats: not_done and notes",
          rows[0]["not_done"] == "No exports were requested."
          and rows[0]["notes"]
          == ["Open objection from the independent reader: the export "
              "was not verified."])
    check("an acceptance starts unmarked", rows[0]["mark"] is None)
    counts = store.project_acceptance_counts(uid)
    check("one acceptance, none marked, no rate yet",
          counts["accepted"] == 1 and counts["marked"] == 0
          and counts["overclaim_rate"] is None)

    aid = rows[0]["id"]
    marked = store.project_acceptance_mark(uid, aid, "overclaimed")
    check("the owner can mark an acceptance overclaimed",
          marked is not None and marked["mark"] == "overclaimed")
    counts = store.project_acceptance_counts(uid)
    check("one marked overclaimed reads as a 100% overclaim rate",
          counts["marked"] == 1 and counts["overclaimed"] == 1
          and counts["overclaim_rate"] == 1.0)

    pid2, _ = accept_project(store, eng, uid, "Second import", now + 10)
    rows = store.project_acceptance_list(uid)
    check("every accepted project is listed, newest first",
          len(rows) == 2 and rows[0]["project_id"] == pid2
          and rows[1]["project_id"] == pid)
    store.project_acceptance_mark(uid, rows[0]["id"], "good")
    counts = store.project_acceptance_counts(uid)
    check("the rate is overclaimed over marked, not over accepted",
          counts["accepted"] == 2 and counts["marked"] == 2
          and counts["good"] == 1 and counts["overclaimed"] == 1
          and counts["overclaim_rate"] == 0.5)

    try:
        store.project_acceptance_mark(uid, aid, "fine")
        bad = False
    except Exception:
        bad = True
    check("an unknown mark is refused", bad)
    check("a mark from another account is refused",
          store.project_acceptance_mark(peer, aid, "good") is None)
    check("another account's ledger is empty",
          store.project_acceptance_list(peer) == []
          and store.project_acceptance_counts(peer)["accepted"] == 0)
    check("marking a missing acceptance is a miss, not a crash",
          store.project_acceptance_mark(uid, 999999, "good") is None)

    # Send back and re-accept: a second acceptance row, first mark kept.
    eng.project_decide(uid, pid, "changes", "The export is missing")
    check("sending back after accept leaves the ledger row in place",
          len(store.project_acceptance_list(uid)) == 2)
    store.project_submit(pid, dict(PROPOSAL), now + 20)
    eng.project_decide(uid, pid, "accept")
    rows = store.project_acceptance_list(uid)
    check("re-acceptance adds a row instead of rewriting the old one",
          len(rows) == 3 and rows[0]["project_id"] == pid
          and rows[0]["mark"] is None)
    old = [r for r in rows if r["id"] == aid][0]
    check("the first acceptance keeps its overclaimed mark",
          old["mark"] == "overclaimed")
    counts = store.project_acceptance_counts(uid)
    check("the rate still counts only marked acceptances",
          counts["accepted"] == 3 and counts["marked"] == 2
          and counts["overclaim_rate"] == 0.5)

    # A project that was never submitted cannot produce an acceptance.
    live = store.project_add(uid, "Never submitted", "Do things", now, 5, 1000)
    check("deciding on a live project records no acceptance",
          eng.project_decide(uid, live["id"], "accept") is None
          and len(store.project_acceptance_list(uid)) == 3)

    # Marks are records, not status transitions: marking reopened does not
    # move the project, and the ledger still shows its live status.
    store.project_acceptance_mark(uid, rows[0]["id"], "reopened")
    row = store.project_get(pid)
    check("marking reopened records the mark without moving the project",
          row["status"] == "done")
    counts = store.project_acceptance_counts(uid)
    check("a reopened mark is counted separately from overclaimed",
          counts["reopened"] == 1 and counts["overclaimed"] == 1
          and counts["marked"] == 3
          and abs(counts["overclaim_rate"] - 1 / 3) < 1e-9)

    # Backfill (gh #93 review): a project accepted before the ledger
    # existed has a done status and a retained proposal but no row.
    # Reopening the store runs the boot backfill once.
    legacy = Path(tempfile.mkdtemp(prefix="tbacc-legacy-"))
    store1 = Store(str(legacy / "d.db"))
    luid = store1.create_user("legacy@example.test", "pass-1")
    lpid = store1.project_add(luid, "Legacy import", "Import all records",
                              now, 5, 1000)["id"]
    store1.project_submit(lpid, dict(PROPOSAL), now)
    accept_at = now + 30
    store1.project_set(lpid, {"status": "done", "finished_at": accept_at})
    check("a pre-ledger done project has no acceptance row yet",
          store1.project_acceptance_list(luid) == [])
    store2 = Store(str(legacy / "d.db"))
    lrows = store2.project_acceptance_list(luid)
    check("reopening the store backfills the legacy acceptance",
          len(lrows) == 1 and lrows[0]["project_id"] == lpid)
    check("the backfilled row keeps the acceptance time and caveats",
          lrows[0]["accepted_at"] == accept_at
          and lrows[0]["not_done"] == "No exports were requested."
          and lrows[0]["notes"]
          == ["Open objection from the independent reader: the export "
              "was not verified."])
    store3 = Store(str(legacy / "d.db"))
    check("the backfill is idempotent: a third open adds no row",
          len(store3.project_acceptance_list(luid)) == 1)

    failed = [name for name, ok in RESULTS if not ok]
    print(f"acceptance ledger: {len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run())
