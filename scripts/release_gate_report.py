"""release_gate_report.py - say what the gate found: the recovery tails, the log
labels, the job summary, and the knob parsing that feeds them.

The reporting half of the release gate (#76), split out of `release_ci_gate.py` in
review round 13 on the repository's 1000-line rule, the same way the reading half
lives in `release_gate_api.py` and the workflow-shape half in
`release_gate_jobs.py`: `release_ci_gate.py` re-exports these names so the
workflow, the tests and the ledger keep naming one module for the gate.
Standard library only, like the rest of scripts/.
"""
from __future__ import annotations

import math
import os
from typing import TYPE_CHECKING

from release_gate_api import clean, md_escape_keep_urls

if TYPE_CHECKING:  # the verdict object itself lives in the deciding half
    from release_ci_gate import Gate

LABEL_W = 10


# What to do next, printed under a refusal. Every bound the gate has names the knob
# that moves it; this is the same rule for the verdict itself, because the refusal
# is the last thing a maintainer reads and the next step is not inferable from the
# workflow: a tag push is the only event that runs the release job, so re-running
# the Release workflow from the Actions tab selects the dry run and publishes
# nothing, and a run cancelled by a later push to main has to be re-run for that
# commit before this job will pass.
#
# One source string per message, rendered for both channels (review round 10):
# the log prints `  next: body`, the job summary prints `**next:** body` with the
# commands as code spans, so the two channels cannot drift into telling the
# operator different things - the hand-maintained duplicate pairs here had
# already drifted twice (round 8's "below"/"above", and "the checks" vs "the
# blocked checks"). The body stays true in both channels: report() prints the
# tail after the rows, so the rows sit above it in the log and the summary alike.
def _tail(prefix: str, body: str, summary: bool) -> str:
    """Render one message for the log (plain text, commands unquoted) or for the
    job summary (markdown: bold prefix, commands in code spans)."""
    text = body if summary else body.replace("`", "")
    return f"**{prefix}:** {text}" if summary else f"  {prefix}: {text}"


NEXT_BODY = ("make the blocking checks above pass for this commit - re-run the run "
             "that failed or was cancelled (`gh run rerun <run id>`), or start one "
             "for a commit that has none (`gh workflow run <the workflow file that "
             "blocker names> --ref <tag>`) - then re-run this job (`gh run rerun "
             "<this run's id>`). Re-running the Release workflow from the Actions "
             "tab cannot do it: only a tag push runs the release job. See "
             "CONTRIBUTING.md.")
# The next step when what refused is not the commit but the gate: the required
# workflow list, the workflow files the gate reads, the known-failures file, or an
# API read that refuses the gate's own inputs. A re-run cannot fix these - a tag
# push runs the `release.yml` committed to the tag, so the same defect answers the
# same way every time (CONTRIBUTING.md, gate defects) - and the only route out is
# to fix or revert the gate on `main` and cut a new tag. The blocker text itself
# may already say so (a stale waiver names the new tag); this is the tail, so the
# operator who reads only the last paragraph is sent the same way.
DEFECT_BODY = ("no re-run fixes this refusal - the blockers above are defects of "
               "the gate's own inputs (the required workflow list, a workflow name "
               "two files claim, the workflow files it reads, a job a workflow's own "
               "`if:` keeps off a push, the known-failures file, or an API read "
               "that refuses the gate's own request - a 401, 403, 404 or 422 for "
               "the --repo and --sha it was given, or the token's permissions), not "
               "of the commit, and a tag push re-runs the tag's own copy of the "
               "gate, so the same defect answers the same way. Fix the gate on main "
               "(or revert the change that introduced the defect), bump the version "
               "in pyproject.toml and CHANGELOG.md, and cut a new tag "
               "(CONTRIBUTING.md, gate defects).")
# When both kinds are present, the re-run route is still the one that gets the
# commit-class blockers cleared, but the operator must also be told that part of
# the list is not re-runnable, or following the first tail reproduces half the
# refusal forever.
MIXED_BODY = ("some of the blockers above are defects of the gate's own inputs, "
              "which no re-run fixes - clear them by fixing or reverting the gate "
              "on main and cutting a new tag (CONTRIBUTING.md, gate defects).")
RECOVERY = _tail("next", NEXT_BODY, summary=False)
RECOVERY_SUMMARY = _tail("next", NEXT_BODY, summary=True)
RECOVERY_DEFECT = _tail("next", DEFECT_BODY, summary=False)
RECOVERY_SUMMARY_DEFECT = _tail("next", DEFECT_BODY, summary=True)
RECOVERY_MIXED_NOTE = _tail("note", MIXED_BODY, summary=False)
RECOVERY_SUMMARY_MIXED_NOTE = _tail("note", MIXED_BODY, summary=True)


def annotate(kind: str, line: str) -> str:
    """An Actions workflow command: one line, with `%` escaped as GitHub asks."""
    return f"::{kind}::{clean(line).replace('%', '%25')}"


def label(kind: str, text: str) -> str:
    """A verdict line: the label padded to the column every other label sits in."""
    return f"  {clean(kind):<{LABEL_W}} {clean(text)}"


# An unfinished row the gate stopped reading before it had an answer for. On the
# first poll GitHub creates a push run seconds after the commit lands, so a
# workflow with no run yet is "not waited on", not "never started" - the row must
# not claim a verdict the gate had no time to establish.
UNWAITED = ("(not waited on: another row in this release already refused it, so the gate "
            "stopped reading; this row is not a verdict on the workflow)")


def qualify_unwaited(gate: "Gate") -> "Gate":
    """Mark unfinished rows the gate stopped reading before it had an answer for.

    Rows in `gate.absent` are skipped: an absent run's "never started" row is an
    observation, while "(not waited on ...)" is the absence of one, and a row
    claiming both is the contradiction CONTRIBUTING's invariant forbids (r12).
    """
    if gate.blocked or gate.defects or gate.stale:
        gate.pending = [r if r in gate.absent else f"{r} {UNWAITED}" for r in gate.pending]
    return gate


def format_wait(minutes: float) -> str:
    """A bound in the words a person reads, singular or plural as it should be."""
    if minutes < 1:
        seconds = round(minutes * 60)
        return f"{seconds} second" + ("s" if seconds != 1 else "")
    return f"{minutes:g} minute" + ("s" if minutes != 1 else "")


def format_left(seconds: float) -> str:
    """What is left of the wait, in the words a person watching the log reads."""
    left = max(0.0, seconds)
    if left < 60:
        return f"{left:.0f}s"
    if left < 60 * 60 * 2:
        return f"{int(left // 60)}m {int(left % 60):02d}s"
    return f"{int(left // 3600)}h {int(left % 3600 // 60):02d}m"


def report(gate: "Gate", repo: str, sha: str, workflows: list[str]) -> int:
    """Say what was found: plain text out, annotations for the Actions log, the same
    verdict in the job summary when one is being written."""
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    for line in gate.lines:
        print(label("ok", line))
    for line in gate.accepted:
        print(label("accepted", line))
        if in_actions:
            print(annotate("warning", line))
    # A roll-up carried by waivers alone gets its own label: the reason it passed
    # is an exception a human decided, and an `ok` row that says so only further
    # down the list contradicts itself in the one audit view a human reads.
    for line in gate.waived:
        print(label("waived", line))
        if in_actions:
            print(annotate("warning", line))
    for line in gate.pending:
        print(label("unfinished", line))
    # A waiver that matches nothing is a decision that has expired, so it refuses
    # like a blocker rather than as a note nobody has to act on: the committed file
    # must describe the commit being published.
    blockers = [clean(row) for row in (*gate.blocked, *gate.defects, *gate.stale)]
    refused = bool(blockers)
    if refused:
        print(f"REFUSED: {sha[:12]} is not publishable. Each blocking check:")
        for line in blockers:
            print(f"  - {line}")
            if in_actions:
                print(annotate("error", line))
        # The recovery prose follows the blocker class, not the verdict line
        # (review round 8): a re-run route is only true for a refusal of the
        # commit; a refusal of the gate's own inputs is cleared by fixing or
        # reverting the gate on main and cutting a new tag, and sending that
        # operator to `gh run rerun` makes them reproduce the identical refusal.
        commit_refusals = bool(gate.blocked)
        defect_refusals = bool(gate.defects or gate.stale)
        if defect_refusals and not commit_refusals:
            print(RECOVERY_DEFECT)
        else:
            print(RECOVERY)
            if defect_refusals:
                print(RECOVERY_MIXED_NOTE)
        verdict = "Refused: this commit may not be published"
    else:
        waived = len(gate.accepted)
        if waived:
            # Not "succeeded on this commit": a job was accepted by a known-failures
            # entry, and the verdict is the one line a person reads first, so it
            # says a waiver was used. "succeeded on this commit" would state a
            # success that did not happen.
            print(f"OK: {repo} {sha[:12]} passed {', '.join(workflows)} with {waived} "
                  f"accepted known failure(s); publishing may proceed")
            # Not "published": this step runs before the build and before `gh
            # release create`, and either can still fail. The word belongs to the
            # publish step.
            verdict = (f"Gate passed with {waived} accepted known failure(s): "
                       f"{', '.join(workflows)} passed on this commit except the waived "
                       f"jobs; publishing may proceed")
        else:
            print(f"OK: {repo} {sha[:12]} passed {', '.join(workflows)}; publishing may proceed")
            # Not "published": this step runs before the build and before `gh
            # release create`, and either can still fail. The word belongs to the
            # publish step.
            verdict = (f"Gate passed: {', '.join(workflows)} succeeded on this commit; "
                       f"publishing may proceed")

    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        # Every row escapes the values it does not control - a job name off the
        # API, a `reason` out of the committed list - while a plain https URL, the
        # run link, survives (review round 12). The log and annotations stay verbatim.
        rows = ([f"- ok {md_escape_keep_urls(line)}" for line in gate.lines]
                # The waived row carries its label like every other category: a
                # waiver is the one row that should not scan like an `ok` row in
                # the rendered list, because it is an exception a human decided.
                + [f"- accepted {md_escape_keep_urls(line)}" for line in gate.accepted]
                + [f"- waived {md_escape_keep_urls(line)}" for line in gate.waived]
                + [f"- unfinished {md_escape_keep_urls(line)}" for line in gate.pending]
                + [f"- **blocked** {md_escape_keep_urls(line)}" for line in blockers])
        # The next step reaches the summary too: it is where a refusal is actually
        # read, and the log's RECOVERY scrolls past while the operator is still
        # looking for what to do. It is routed by blocker class like the log's,
        # and it is appended after the rows, so "the blocked checks above" is the
        # direction that is true here.
        tail = ""
        if refused:
            commit_refusals = bool(gate.blocked)
            defect_refusals = bool(gate.defects or gate.stale)
            if defect_refusals and not commit_refusals:
                tail = f"\n\n{RECOVERY_SUMMARY_DEFECT}"
            else:
                tail = f"\n\n{RECOVERY_SUMMARY}"
                if defect_refusals:
                    tail += f"\n\n{RECOVERY_SUMMARY_MIXED_NOTE}"
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"\n## Release gate for {sha}\n\n{verdict}.\n\n"
                     + "\n".join(rows) + tail + "\n")
    return 1 if refused else 0


def number(cli: float | None, flag: str, env: str, default: float) -> tuple[float, str | None]:
    """A numeric knob from the command line, else from the environment, else the default.

    The environment is read here and not as an argparse default so that a value that
    is not a number is reported as bad input (exit 2) instead of raising on startup.
    """
    raw = cli if cli is not None else (os.environ.get(env) or "").strip()
    if raw == "":
        return default, None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default, f"{flag if cli is not None else env}={raw!r} is not a number"
    if not math.isfinite(value):
        return default, (f"{flag if cli is not None else env}={raw!r} is not a finite number "
                         f"of minutes or seconds")
    return value, None
