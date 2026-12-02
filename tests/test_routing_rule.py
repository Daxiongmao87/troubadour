"""gh #75 regression: the routing rule lives in the system prompt.

Three execution paths exist or are landing — cron (clock), subagent
delegation (a result the current reply needs), projects (long work
with a completion criterion, #72) — and #75's point is that the
model is the one choosing, so the taxonomy must be written where
the model reads it, with the issue's examples, or it is not a rule.

Expected values, written before implementing:

1. prompts.system() names all three paths (cron, subagent,
   project) and the decision question — "is there a clock".
2. The tie-breakers the issue calls testable are present with
   their examples: a stated time wins -> cron ("remind me"); a
   completion criterion with unknown steps -> long work, not a
   turn-stuffer; desktop work belongs to a subagent when one is
   offered; approvals never leave the main path (a delegated run
   has no one to ask).
3. The rule speaks conditionally about tools the account may not
   have: subagents are disabled in production today, so the prompt
   must not promise a tool schemas_for may not offer — the rule
   says "when one is offered", never "call project.add".
4. The cron grammar guard the issue asks for: the rejection of a
   5-field expression is actionable — the StoreError message names
   both forms _next_run actually accepts — and both accepted forms
   still schedule. (This half pins behavior that already exists at
   db.py `_next_run`; it is a guard against drift, not red-first.)

GPU-free script-style: temp store, no server, no endpoint.
exit = FAIL count.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import prompts  # noqa: E402
from server import config  # noqa: E402
from server.db import Store, StoreError  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:170]}")


tmp = Path(tempfile.mkdtemp(prefix="tb75-"))
config.UPLOAD_ROOT = str(tmp / "uploads")
store = Store(str(tmp / "t.db"))
uid = store.create_user("route@x.io", "pass-123")

sp = prompts.system(uid, store)

try:
    # 1. all three paths and the decision question.
    check("1a prompt names the three paths",
          all(w in sp for w in ("cron", "subagent", "project")))
    check("1b prompt carries the decision question",
          "is there a clock" in sp.lower())

    # 2. testable tie-breakers with the issue's examples.
    check("2a stated time wins -> cron, with its example",
          "stated time" in sp.lower() and "remind me" in sp.lower())
    check("2b completion criterion marks long work",
          "completion criterion" in sp.lower())
    check("2c desktop work belongs to a subagent",
          "desktop" in sp.lower() and "subagent" in sp.lower())
    check("2d approvals stay on the main path",
          "no one to ask" in sp.lower())

    # 3. conditional tool language: no promised tool that
    #    schemas_for may rebuild away.
    check("3 rule is conditional on offered tools",
          "offered" in sp.lower()
          and "project.add" not in sp and "subagent.spawn" not in sp,
          sp[:80])

    # 4. cron grammar guards (pin existing behavior, #75 §2 gap 1
    #    half that lives server-side; the UI label is the web half).
    msg = ""
    try:
        store.cron_add(uid, "p", "0 7 * * 1-5")
    except StoreError as exc:
        msg = str(exc)
    check("4a 5-field rejection names the real grammar",
          "seconds" in msg and "HH:MM" in msg, f"msg={msg!r}")
    try:
        r1 = store.cron_add(uid, "every hour-ish", "3600")
        r2 = store.cron_add(uid, "daily", "07:30")
        ok_forms = bool(r1) and bool(r2)
    except StoreError as exc:
        ok_forms, msg = False, str(exc)
    check("4b seconds and HH:MM still schedule", ok_forms,
          f"err={msg!r}")

except Exception as exc:  # noqa: BLE001 - a crash is a hard FAIL
    check("0 suite ran without crashing", False, repr(exc))

fails = sum(1 for _, ok in RESULTS if not ok)
print(f"\n{len(RESULTS) - fails}/{len(RESULTS)} checks passed")
sys.exit(fails)
