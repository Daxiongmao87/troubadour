"""Round thirteen's two unwired knobs: the environment half of the gate's
operator controls, each proved to reach the reader that consumes it.

CONTRIBUTING documents five `RELEASE_*` variables as "each the default of the
flag of the same name". The suites proved three of them; two had no check, and
the reviewer's case for why that mattered is exact: a typo in either
`os.environ.get(...)` name leaves a documented knob inert with every check
green. For `RELEASE_KNOWN_FAILURES` that is not cosmetic - the documented way
to accept nothing is an empty value, and a knob that never reaches the reader
silently falls back to the committed list, so a hand-run gate would honour
waivers the operator believes are off. These are the two checks the review
asked for, in the idiom the main suite already uses (`cli(..., env=...,
bare=True)`): the value the environment alone decides is observed at the exit
status and the log, not asserted about.

* `RELEASE_KNOWN_FAILURES` reaches `load_allowances`: a written entry lifts a
  failing job (exit 0, the accepted row), and a path that names no file refuses
  as bad input (exit 2, "no such file") - proving the value was read rather
  than the committed default.
* `RELEASE_GATE_INTERVAL_SECONDS` reaches the poll loop: the waiting line the
  gate prints reads the value, not `DEFAULT_INTERVAL_S`.

Standard library only, no network: the same local stand-in as the other gate
suites. The ambient `RELEASE_*` scrub lives in `tests/_releasegate_kit.py`, so
what a check sets here is what the command reads.
"""
from __future__ import annotations

import sys

from _releasegate_kit import (  # noqa: F401
    RESULTS, check, check_expectations_pinned, cli, fail_job, green_api,
    suite_jobs, wf_run, write_list, GoingGreen,
)


def main() -> int:
    check_expectations_pinned()

    # --- RELEASE_KNOWN_FAILURES reaches the waiver reader --------------------
    # The flag is left out (`known_failures=False`) so the environment is the
    # only input that can name a file; the entry waives the one job the
    # stand-in fails, exactly as the committed-list path would.
    entry = {"check": "tests (no browser)", "workflow": "CI",
             "reason": "flake accepted while #77 is open", "issue": "#77"}
    api = green_api()
    fail_job(api, 110, "tests (no browser)")
    code, out, _summary = cli(api, known_failures=False, bare=True,
                              env={"RELEASE_KNOWN_FAILURES":
                                   str(write_list({"failures": [entry]}))})
    check("RELEASE_KNOWN_FAILURES reaches the waiver reader: a written entry "
          "lifts the failing job and the release publishes",
          code == 0 and "with 1 accepted known failure" in out,
          out.strip()[-200:])

    # And the same value read as a path that names no file refuses at once, as
    # bad input - proof the value went to the loader, not to the committed
    # default (which is empty and would have refused nothing).
    code, out, _summary = cli(green_api(), known_failures=False, bare=True,
                              env={"RELEASE_KNOWN_FAILURES": "/no/such/list.json"})
    check("and a RELEASE_KNOWN_FAILURES that names no file is bad input, exit 2 "
          "with the no-such-file row - the value was read, not defaulted",
          code == 2 and "no such file" in out, out.strip()[-200:])

    code, out, summary = cli(green_api(), extra=["--repo", "é"],
                             env={"PYTHONIOENCODING": "ascii"})
    check("the CLI and summary preserve UTF-8 even with ASCII stdout",
          code == 2 and "é" in out and "é" in summary, out[-200:])

    # --- RELEASE_GATE_INTERVAL_SECONDS reaches the poll loop -----------------
    # One in-progress read, then green: the waiting line must print the
    # environment's interval, not the 20 s default the same line would show if
    # the variable were never read. The wait budget (0.05 min) keeps the real
    # sleep at seconds, and `bare=True` leaves out the flag so only the
    # environment can decide.
    api = GoingGreen(1, runs=[wf_run("CI", run_id=11, suite=110,
                                     status="in_progress", conclusion=None),
                              wf_run("Security", run_id=12, suite=120)],
                     checks=suite_jobs(110) + suite_jobs(120, "Security"))
    code, out, _summary = cli(api, bare=True, extra=["--wait-minutes", "0.05"],
                              env={"RELEASE_GATE_INTERVAL_SECONDS": "7"})
    check("RELEASE_GATE_INTERVAL_SECONDS reaches the poll loop: the waiting "
          "line reads 7s, not the 20 s default",
          code == 0 and "re-reading every 7s" in out and "20s" not in out,
          out.strip()[-200:])

    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
