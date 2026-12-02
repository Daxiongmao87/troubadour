"""A project's approval is a standing permission, and answering it works
(reliability audit E-5).

Mechanism pinned: an unattended project turn cannot wait on a person, so
``Engine._project_gate`` records the approval, tells the Feed, and denies
the call at once. That left Allow a no-op: no thread waited on the row,
the decision was only written down, and the project stayed parked. The
one decision a later retry can honour is a grant, so for these approvals:

  * ``allow_once`` is refused (400: nothing could honour "once"), and the
    approval list says why a button is missing: ``unattended: true``;
  * ``always`` stores the grant, tells the project ("approved, retry")
    in its own transcript, and queues the project to check again;
  * ``deny`` tells the project too and queues it, so it reconsiders;
  * an ordinary chat approval is untouched (``unattended`` false, a
    once-allow still works).

Script-style like the other tests/: PASS/FAIL per check, non-zero exit on
any FAIL. In-process: temp store, stub sandbox.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tbpa-", dir=os.environ.get("TMPDIR") or None)
os.environ.update(TROUBADOUR_DB_PATH=TMP + "/d.db",
                  TROUBADOUR_SANDBOX_ROOT=TMP + "/sand")
sys.path.insert(0, ROOT)

from server.bus import Hub  # noqa: E402
from server.db import Store, StoreError  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


store = Store(TMP + "/d.db")
uid = store.create_user("pa@t.co", "secret1")
eng = Engine(store=store, manager=None, hub=Hub())


def parked_project(title):
    """A project whose turn hit the unattended gate and parked waiting."""
    p = store.project_add(uid, title, "spec", time.time(), 10, 10000)
    store.project_set(p["id"], {"status": "waiting", "next_check_at": 0})
    blocked = threading.Event()
    eng._project_gate(uid, p["chat_id"], "shell", "write", {"cmd": "x"},
                      "run x", blocked)
    aid = [a for a in store.approvals_list(uid)
           if a["chat_id"] == p["chat_id"]][0]["id"]
    return p, aid


def notes(chat_id):
    return [e["payload"].get("text", "") for e in store.events_after(chat_id, 0)
            if e["type"] == "user_message"]


# --- the list says which approvals are unattended ----------------------------
p1, a1 = parked_project("allow me")
chat_a = store.assistant_chat(uid)
ordinary = store.approvals_create(uid, chat_a, "fs.write", "write", {}, "w")
rows = {a["id"]: a for a in store.approvals_list(uid)}
check("a project approval is flagged unattended",
      rows[a1].get("unattended") is True, str(rows[a1]))
check("an ordinary approval is not", rows[ordinary].get("unattended") is False,
      str(rows[ordinary]))

# --- allow_once is refused ----------------------------------------------------
err = None
try:
    eng.resolve_approval(uid, a1, "allow_once")
except StoreError as exc:
    err = str(exc)
check("allow_once on a project approval is refused with the reason",
      err is not None and "Allow always" in err, str(err))
check("...and the approval is still pending",
      store.approvals_get(a1)["status"] == "pending")

# --- always: grant + note + requeue ------------------------------------------
eng.resolve_approval(uid, a1, "always")
check("always stores the grant", store.grant_check(uid, "shell"))
txt = notes(p1["chat_id"])
check("the project is told, in its own transcript, to retry",
      any("approved" in t and "shell" in t and "retry" in t.lower()
          for t in txt), str(txt))
proj = store.project_get(p1["id"])
check("a waiting project is queued to check again",
      proj["status"] == "queued", proj["status"])

# --- deny: note + requeue -----------------------------------------------------
p2, a2 = parked_project("deny me")
eng.resolve_approval(uid, a2, "deny")
txt2 = notes(p2["chat_id"])
check("a denial reaches the project too",
      any("denied" in t and "shell" in t for t in txt2), str(txt2))
check("...and it is queued to reconsider",
      store.project_get(p2["id"])["status"] == "queued")

# --- an ordinary approval still takes a once-allow ---------------------------
eng.resolve_approval(uid, ordinary, "allow_once")
check("an ordinary approval still accepts allow_once",
      store.approvals_get(ordinary)["decision"] == "allow_once")

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
