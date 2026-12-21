"""Wait-status dedupe per turn and stop-notice punctuation (ticket #252).

Expected values, written before running:

1. a wait-note callback emits each distinct reason once per turn; a repeated
   second wait with the same reason adds no duplicate status row;
2. manager-stopped project notices end in exactly one period when the reason
   already ends in a period, when it has several, and when it has none;
3. an empty reason still yields the explicit "(it gave no reason)." text.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. No server.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["TROUBADOUR_ENV_FILE"] = ""
try:
    from agentcore import wait_status  # noqa: E402
except ImportError:  # red baseline on an unpatched tree
    wait_status = None
from server import supervisor  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


emitted: list[str] = []
seen: set = set()
once = getattr(wait_status, "once_wait_note", None)
if once is not None:
    note = once(lambda t, p: emitted.append(p.get("text")), seen)
    note("paused while you're chatting")
    note("paused while you're chatting")
    note("waiting for the model (it is busy with another request)")
    note("paused while you're chatting")
check("1. repeated wait reason emits once; a distinct reason still emits",
      emitted == ["paused while you're chatting",
                  "waiting for the model (it is busy with another request)"],
      emitted)

stop_notice = getattr(supervisor, "_stop_notice", lambda reason: None)
reason = ("Owner clarified they only wanted a GitHub issue created, "
          "not a project or worker stint.")
one = stop_notice(reason)
check("2a. reason ending in a period yields one terminal period",
      one == "Your agent stopped this project: " + reason[:-1] + "."
      and not one.endswith(".."), (one or "")[-80:])
multi = stop_notice("stopped with several periods...")
no_period = stop_notice("no punctuation here")
check("2b. multiple or missing trailing periods normalize to one",
      multi == "Your agent stopped this project: stopped with several periods."
      and no_period == "Your agent stopped this project: no punctuation here."
      and not multi.endswith(".."), f"{(multi or '')[-40:]} | {(no_period or '')[-40:]}")
check("3. empty reason keeps the explicit no-reason sentence",
      stop_notice("") ==
      "Your agent stopped this project (it gave no reason)."
      and stop_notice("  ") ==
      "Your agent stopped this project (it gave no reason).")

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
