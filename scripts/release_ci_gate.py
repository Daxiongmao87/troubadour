#!/usr/bin/env python3
"""release_ci_gate.py - refuse to publish a release whose commit has red or unfinished CI.

    python3 scripts/release_ci_gate.py --repo OWNER/REPO --sha FULL_COMMIT_SHA
        [--workflows CI,Security] [--known-failures PATH]
        [--wait-minutes N] [--interval-seconds N] [--missing-run-minutes N]
        [--api-base URL]
    python3 scripts/release_ci_gate.py --lint-known-failures [PATH]
    python3 scripts/release_ci_gate.py --workflows CI,Security --list-required
    python3 scripts/release_ci_gate.py --workflows CI,Security --lint-required

Why this exists (#76). The *Release* workflow publishes a GitHub release, and the
updater (#43, PR #52) offers the newest GitHub release to every instance as the
latest stable version. A tag on a commit whose CI failed would therefore be handed
to every install, so publishing is gated on the same workflows that gate main.

What it requires, for the exact commit the tag points at:
  * every named workflow (default `CI` and `Security`) has a workflow run whose
    head_sha is that commit and whose conclusion is success;
  * a run that is missing, queued, in progress, cancelled, skipped or failed
    blocks, and so does a run reported for any other commit - a branch head or a
    later commit says nothing about the one being published;
  * inside a run that concluded success, every job the workflow's own file runs on a
    push must have reported: a job an `if:` takes off a push leaves the whole run
    green with that job never executed, which is a waiver no known-failures entry
    could leave a trace of (`job_gaps`);
  * the message names each blocking check: the workflow, and for a failed run the
    jobs inside it that did not pass.

Results are read for the given SHA only (`actions/runs?head_sha=` and
`commits/{sha}/check-runs`, each re-filtered on head_sha), never for a branch head.

What it does while it waits, and for how long.
Two bounds, because two different things are being waited for: a run that is going may
take as long as CI takes (`--wait-minutes`), while a workflow that has reported nothing
at all is a matter of seconds or nothing (`--missing-run-minutes`) - GitHub creates the
run seconds after the commit lands, so spending an hour on a run that never started
would be an hour of nothing. Every read prints what is still unfinished, what is left of
the bound and which flag and environment variable move it - a release job that prints
nothing for an hour looks exactly like a hung one, and an operator who has to cancel one
should not have to open this file to know why. A read GitHub turns away because the
token is being rate limited is waited out too: GitHub answers a rate limit with `403 or
429` and either `retry-after` or `x-ratelimit-remaining: 0`, so the header decides what
is transient, and the next read is held off for at least as long as the header asked.
Only the answers that cannot fix themselves - 401, 404, 422 and a 403 that carries no
rate-limit header - refuse at once, and each names its own cause: a 404 or a 422 is
about the repository or the commit, not about a token that was fine. A refusal also
says what to do next, because the tag push is the only event that runs the release
job and re-running the workflow from the Actions tab cannot recover it.
https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api

The API root is an input (`--api-base`, `$GITHUB_API_URL`) and this is the one request
that carries the runner's token, so it is checked before the token is attached and
again at every redirect: https only, or plain http to a loopback host
(`api_root_problem`, `CheckedRedirects`).

The one escape hatch is the committed known-failures list (default
`.github/release-known-failures.json`): it names a failing check exactly - the
workflow it belongs to, the job inside it, a reason and a linked issue - and only
lifts a job that reported `failure`. Nothing that is unfinished or unreported can be
accepted, no key may be a wildcard and no key may be left out: an entry covers one
job in one workflow, never a job name across all of them. `issue` must be `#123` or a
github.com issue or pull request link, because it is the evidence that a human made
the decision. An entry that matches nothing refuses like a blocker: a waiver whose
check has gone green has expired, and the committed file must describe the commit
being published. A path that was named and is not there is bad input, not an empty
list - the opt-out is `--known-failures ""`. `--lint-known-failures` checks the
file's shape on its own, so the release dry run can catch a malformed list before a
tag, and it exits with the same status the gate path gives the same defect.

Everything the gate prints is one line per item: values that come from the API or
from a committed file are collapsed (`clean`) before they reach the log, an Actions
annotation or the job summary, so no entry can split or reflow the audit line this
file promises a human will read at release time.

Exit status: 0 publish, 1 refused (each blocker printed and named, in the log, as an
Actions annotation and in the job summary, with what to do next), 2 bad input (a
short or malformed SHA or repo, an API root the token may not be sent to, a required
list that names nothing, a bound outside the values the gate can act on, a
known-failures file that cannot be read or does not parse - a broken gate must never
read as "no failures"). The same status in every mode: `--lint-known-failures` gives
a malformed file 2 as the gate does.

Environment: GITHUB_TOKEN or GH_TOKEN authenticates the reads (`checks: read` and
`actions: read` are enough); GITHUB_API_URL or --api-base sets the API root;
RELEASE_REQUIRED_WORKFLOWS, RELEASE_KNOWN_FAILURES, RELEASE_GATE_WAIT_MINUTES,
RELEASE_GATE_INTERVAL_SECONDS and RELEASE_GATE_MISSING_RUN_MINUTES are the defaults of
the five flags of the same name (the *Release* workflow sets the first through its own
`REQUIRED_WORKFLOWS`). All five are checked: a value that is not a number of minutes or
seconds, a negative bound, or an interval of 0 while a wait is configured, is bad input
and exits 2 rather than quietly changing what the gate does.
Standard library only, like the rest of scripts/.
"""
from __future__ import annotations

import argparse
import math
import os
import pathlib
import re
import sys
import time
from dataclasses import dataclass, field

# The reading half lives in its own module (paging, rate limits, and the API root
# the runner's token may be sent to); these names are re-exported so that the
# workflow, the tests and the ledger all name one module, `release_ci_gate.py`.
from release_gate_api import (  # noqa: F401
    ApiError, CheckedRedirects, ERROR_BODY_CHARS, LOOPBACK_HOSTS, PAGE_SIZE,
    PERMANENT_HINT, PERMANENT_STATUS, RATE_LIMIT_STATUS, REQUEST_TIMEOUT_S,
    api_root_problem, clean, excerpt, http_fetch, in_suite, md_escape,
    md_escape_keep_urls, paged, suite_id_of, throttle_wait,
)
from release_gate_list import (  # noqa: F401
    ENTRY_KEYS, ISSUE_RE, allowance_for, load_allowances, validate_allowances, waiver_verdicts)
# The job-coverage reading half lives in its own module (the workflow file's own
# expectation of what must report on a push); these names are re-exported so that
# the workflow, the tests and the ledger all name one module, `release_ci_gate.py`.
from release_gate_jobs import (  # noqa: F401
    _name_value, _pull_request_only, _workflow_file, job_expectation_problems,
    job_gaps, name_claims, push_job_problems, push_jobs,
)

DEFAULT_WORKFLOWS = "CI,Security"
DEFAULT_KNOWN_FAILURES = ".github/release-known-failures.json"
DEFAULT_API = "https://api.github.com"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# --repo lands in the path of every request the token is sent on, so it is held to
# the same standard as --sha: exactly two path segments, no query, fragment or
# extra segments that would change what the request asks for - and a `.` or `..`
# segment, which an upstream normalizer would turn into a read of another path.
REPO_RE = re.compile(r"^[-\w.]+/[-\w.]+$")
# The one column the gate's verdict lines align to, so every label sits in it.
LABEL_W = 10

# #76's acceptance criterion: "a tag on a commit whose CI is still running is
# refused (or waits with a bounded timeout, then refuses)". The wait exists
# because a tag can be pushed minutes after its merge, while CI is still going;
# the bound is measured, not guessed - over the 50 most recent completed `CI` and
# `Security` push runs (API, 2026-12-09) a run takes median 3.0 minutes, p95 6.6 and
# at worst 8.0, and the release job as a whole must stay well inside GitHub's 6-hour
# job limit. `0` refuses at
# once; there is no "wait forever", because a job that waits forever is a job
# GitHub cancels at that 6-hour limit and the release then says nothing at all.
# Re-reading more often than DEFAULT_INTERVAL_S buys nothing (a run takes minutes)
# and 3 reads per poll against the 1000-per-hour-per-repository token budget is
# the request volume this loop is sized for; see the ledger row.
DEFAULT_WAIT_MINUTES = 60.0
DEFAULT_INTERVAL_S = 20.0
# The ceiling on the wait, and the reason it is a ceiling: 360 minutes is GitHub's
# whole job limit, and the build and `gh release create` after the gate need room
# inside it, so a wait that cannot finish inside the limit is bad input here
# rather than the outcome this default exists to prevent - a job the runner kills
# at 360 minutes publishes nothing and leaves the release no verdict at all: no
# annotation, no summary row, nothing for CONTRIBUTING's triage route to read
# (review round 9).
MAX_WAIT_MINUTES = 300.0
# How long to wait for a required workflow's run to appear at all. Measured on the
# live API (the 15 most recent push runs of this repository, 2026-12-09): GitHub
# creates the run 3-4 seconds after the commit lands on main, and the release job
# only reaches this step tens of seconds after the tag push. 2 minutes is thirty
# times that, and it is the difference between a short wait and an hour spent
# waiting for a run that was never going to come. `0` refuses at once.
DEFAULT_MISSING_RUN_MINUTES = 2.0
# How an operator moves each bound, spelled out wherever the bound is named: a limit
# that fired has to say which knob moves it (CONTRIBUTING.md, limit rules).
WAIT_KNOB = "raise --wait-minutes / RELEASE_GATE_WAIT_MINUTES"
INTERVAL_KNOB = "raise --interval-seconds / RELEASE_GATE_INTERVAL_SECONDS"
MISSING_KNOB = "raise --missing-run-minutes / RELEASE_GATE_MISSING_RUN_MINUTES"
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
               "`if:` keeps off a push, the known-failures file, or an API read that "
               "answers 401, 404 or 422 for the --repo and --sha it was given), not "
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

# Where the required workflows' own files are, resolved from this script rather
# than from the working directory, so the job check reads the repository's own
# workflows whatever directory the release job runs the gate from.
WORKFLOWS_DIR = str(pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows")


@dataclass
class Gate:
    """The verdict: blockers refuse, pending items are what is still unknown."""

    lines: list[str] = field(default_factory=list)      # what passed
    accepted: list[str] = field(default_factory=list)   # known failures used
    waived: list[str] = field(default_factory=list)     # a roll-up carried by waivers alone
    pending: list[str] = field(default_factory=list)    # unfinished or unreadable
    absent: list[str] = field(default_factory=list)     # pending entries: no run at all
    stale: list[str] = field(default_factory=list)      # allowances that matched nothing
    blocked: list[str] = field(default_factory=list)    # refuse: the commit is not publishable
    defects: list[str] = field(default_factory=list)    # refuse: the gate's own inputs are broken
    wait_hint: float = 0.0                              # seconds GitHub asked for


def annotate(kind: str, line: str) -> str:
    """An Actions workflow command: one line, with `%` escaped as GitHub asks."""
    return f"::{kind}::{clean(line).replace('%', '%25')}"


def label(kind: str, text: str) -> str:
    """A verdict line: the label padded to the column every other label sits in."""
    return f"  {clean(kind):<{LABEL_W}} {clean(text)}"


def job_state(run: dict) -> str:
    """How a job that did not pass reported itself, in the words the log should use.

    The state fields come off the API and this row reaches the job summary, so
    they go through `clean` like every other API-sourced value: a newline in
    one would open a new bullet in the audit line (review round 13).
    """
    if run.get("status") != "completed":
        return clean(run.get("status") or "in an unknown state")
    return f"concluded {clean(run.get('conclusion') or 'with no conclusion')}"


def job_blocking(run: dict) -> bool:
    """A job that does not say the commit is good: failed, cancelled, or still going."""
    return run.get("status") != "completed" or run.get("conclusion") not in ("success", "skipped")


def parse_workflows(spec: str) -> list[str]:
    """The required workflow names, split once and the same way everywhere.

    Workflow names hold spaces (`PR title`, `Release dry run`), so a comma is the only
    separator and whitespace around a name is not part of it. The *Release* workflow's
    dry run asks for this list instead of splitting the string itself, so a name the
    gate would accept cannot be rejected - or split in two - by the check that is
    supposed to catch a typo.
    """
    return [name.strip() for name in spec.split(",") if name.strip()]


def _classify_failing(bad: list[dict], workflow: str, run_id: object, url: str,
                      allowances: list[dict], used: set, gate: "Gate"
                      ) -> list[tuple[str, list[dict]]]:
    """Split a run's jobs that did not pass into waived and still blocking.

    Only a reported failure can be accepted: a job that is unfinished, cancelled
    or skipped says nothing about the commit, so only every check run of one job
    that completed with `failure` is eligible for a known-failures entry, and
    lifting it costs a committed entry with a reason and a linked issue like any
    other failure. Returns the jobs still blocking, by name.
    """
    names = sorted({clean(c.get("name") or "(unnamed job)") for c in bad})
    left: list[tuple[str, list[dict]]] = []
    for check_name in names:
        failing = [c for c in bad if clean(c.get("name") or "(unnamed job)") == check_name]
        reported_failure = all(c.get("status") == "completed"
                               and c.get("conclusion") == "failure" for c in failing)
        entry = allowance_for(allowances, workflow, check_name) if reported_failure else None
        if entry is None:
            left.append((check_name, failing))
        else:
            used.add((workflow, check_name))
            gate.accepted.append(describe(entry, workflow, check_name))
    return left


def describe(entry: dict, workflow: str, check_name: str) -> str:
    """One line naming the decision this entry records, from the entry's own text.

    `reason` and `issue` come from a committed file, so they are collapsed here
    rather than at the two places they are printed: the annotation and the job
    summary each read their input, and a multi-line reason would split the audit
    line this module promises a human will read at release time.
    """
    return (f'{workflow}: job "{clean(check_name)}" accepted as a known failure - '
            f'{clean(entry["reason"])} ({clean(entry["issue"])}, listed in the '
            f'known-failures file)')


def evaluate(fetch, repo: str, sha: str, workflows: list[str],
             allowances: list[dict], workflow_dir: str | None) -> Gate:
    """One pass over the API: what is green, what is red, what is not known yet.

    `workflow_dir` is where the job-coverage expectation lives, and it has no
    default (review round 10): a caller that dropped it by omission would
    silently turn off the one question the workflow files are read for - did
    every job the workflow runs on a push actually report - and a green commit
    would log the same verdict with coverage never asked. Pass `WORKFLOWS_DIR`
    in every shipped path; pass `None` only to turn coverage off deliberately,
    as the test fixtures that are not about coverage do.
    """
    gate = Gate()
    used: set[tuple[str, str]] = set()
    try:
        runs = [r for r in paged(fetch, f"/repos/{repo}/actions/runs", {"head_sha": sha},
                                 key="workflow_runs") if r.get("head_sha") == sha]
        checks = [c for c in paged(fetch, f"/repos/{repo}/commits/{sha}/check-runs",
                                   {"filter": "all"}, key="check_runs")
                  if c.get("head_sha") == sha]
        # A check run with no check-suite id belongs to no workflow run, and
        # keeping one in the (suite, name) dedupe key would let the `None`
        # collide with a run whose own `check_suite_id` the API also omitted
        # (review round 13); `in_suite` below refuses suite-less membership,
        # so dropping them here changes no verdict, only the key's honesty.
        checks = [c for c in checks if suite_id_of(c) is not None]
        # `filter=all` because everything downstream is partitioned by
        # `check_suite_id`, and a job missing from `jobs` becomes a hard "never
        # reported" blocker: the answer must contain one check run per (job,
        # suite), and `latest` is documented only as "the most recent check
        # runs", which a same-named check run arriving later - a job name shared
        # between two workflows, or another app reporting under one - is not
        # documented to preserve (review round 9). `all` also answers with
        # superseded check runs of a re-run, so dedupe by (suite, name) keeping
        # the newest id: a stale `failure` under the name of the run that passed
        # after it must not stand in for it.
        newest: dict[tuple[object, str], dict] = {}
        for c in checks:
            key = ((c.get("check_suite") or {}).get("id"), clean(c.get("name") or ""))
            held = newest.get(key)
            if held is None or (c.get("id") or 0) > (held.get("id") or 0):
                newest[key] = c
        checks = list(newest.values())
        workflows_listed = paged(fetch, f"/repos/{repo}/actions/workflows", {},
                                 key="workflows")
    except ApiError as exc:
        if exc.retry_after:
            gate.wait_hint = max(gate.wait_hint, exc.retry_after)
        unreadable = (f"GitHub API: the results for {sha[:12]} could not be read ({exc}); the gate "
                      f"cannot tell success from failure without them")
        if exc.policy:
            # Refused by this gate, not by GitHub: the results are readable, the
            # destination is not one the token may be sent to. Not "could not be
            # read", and the wait ends at the first read instead of polling a
            # request that will be refused the same way every time.
            gate.defects.append(f"GitHub API: the results for {sha[:12]} were refused at the "
                                f"destination ({exc}); {exc.hint}, and waiting cannot change "
                                f"the destination, so the wait ends here")
            return gate
        if exc.permanent:
            # permanent is PERMANENT_STATUS (401/404/422) or a 403 that carried no
            # rate-limit header, so the hint is chosen per status: a 422 for a
            # commit GitHub has never heard of must not send the operator to audit
            # a token. The two classes route differently (review round 10): in the
            # release job every read names `--repo "$GITHUB_REPOSITORY"` and
            # `--sha "$COMMIT"`, so a 401, 404 or 422 can only come from the
            # gate's own inputs - the repository it was given, the commit it was
            # given, or the token it carries - never from the commit's CI state,
            # and it belongs with the other gate defects under the
            # fix-or-revert-and-re-tag tail; the row above would otherwise send
            # the operator to `gh run rerun` for a run that never answered. A 403
            # with no header may be GitHub's secondary rate limit answering
            # without one, so it stays a blocker of the commit that waiting can
            # clear.
            refusal = unreadable + " - waiting will not help; " + exc.hint
            if exc.status in (401, 404, 422):
                gate.defects.append(refusal)
            else:
                gate.blocked.append(refusal)
        elif exc.retry_after:
            gate.pending.append(unreadable + f" - GitHub is rate limiting this token; reading "
                                             f"again in {exc.retry_after:g}s")
        else:
            gate.pending.append(unreadable)
        return gate

    defined = {w.get("name") for w in workflows_listed}

    if not defined:
        # An answer that lists no workflows at all is not "every workflow is fine":
        # it says nothing about which ones must report, and reading it as a pass is
        # exactly the inversion that would publish a red commit.
        gate.defects.append(f"{clean(repo)}: the API listed no workflows at all, so which "
                            f"workflows must report for {sha[:12]} cannot be checked; refusing "
                            f"rather than reading an empty answer as a pass")
        return gate

    for name in workflows:
        if name not in defined:
            # Renamed or deleted: waiting cannot help, and a name nothing reports
            # would otherwise hold the release until the deadline.
            gate.defects.append(f"{clean(name)}: no workflow named `{clean(name)}` in "
                                f"{clean(repo)}, so nothing can ever report it for "
                                f"{sha[:12]} - update the required list in "
                                f".github/workflows/release.yml")
            continue
        claimants = [w for w in workflows_listed if w.get("name") == name]
        if len(claimants) > 1:
            # A required workflow is identified by its display name, so two files
            # claiming one name collapse into a single requirement: the newest run
            # of either would judge it, and the job-coverage expectation would
            # come from the alphabetically-first file claiming the name - a green
            # run of one standing for the red run of the other, with the gate
            # printing `ok`. Every other ambiguous input here refuses, so this
            # one refuses too (review round 9).
            gate.defects.append(f"{clean(name)}: {clean(repo)} lists {len(claimants)} "
                                f"workflows named `{clean(name)}` (ids "
                                + ", ".join(str(w.get("id")) for w in claimants) + "), so "
                                "a green run of one could stand for the red run of the "
                                "other and the gate cannot tell them apart - rename or "
                                "delete one and re-run the gate")
            continue
        # A pull request run reports a PR head before the merge, and a tag can
        # only be on main, so it never stands in for the merge. Among the runs
        # that are about this commit, the newest decides: the recovery tells the
        # operator to start one with `gh workflow run` (a workflow_dispatch run),
        # and a weekly schedule run can replace a push run it cancelled - an
        # older push run preferred over a newer one would ignore the run they
        # just started and name the stale one it replaced.
        mine = [r for r in runs if r.get("name") == name and r.get("event") != "pull_request"]
        if not mine:
            # Not "unfinished and about to finish": nothing has been reported for this
            # commit at all. It is waited for briefly, because a tag can follow the
            # merge by seconds, but not for the whole wait - see DEFAULT_MISSING_RUN_MINUTES.
            # The blocker names the file the next `gh workflow run` must target:
            # hardcoding ci.yml sent whoever was releasing to start the wrong
            # workflow when Security was the one that had never run.
            found = _workflow_file(workflow_dir, name) if workflow_dir else None
            start = (f"; start it with gh workflow run {os.path.basename(found[0])} --ref <tag>"
                     if found else "; see CONTRIBUTING.md for starting a required workflow")
            missing = (f"{clean(name)}: no run reported for {sha[:12]} (never started, or "
                       f"reported against another commit){start}")
            gate.pending.append(missing)
            gate.absent.append(missing)
            continue
        run = max(mine, key=lambda r: r.get("id") or 0)
        run_id, url = clean(run.get("id")), clean(run.get("html_url", ""))
        # (run_id and url were collapsed above, at the source: both fields
        # come off the API and reach the summary through `md_escape_keep_urls`,
        # which escapes markdown but by design keeps control characters - the
        # invariant every other API-sourced value already keeps, review round
        # 13. The `max` comparison above stays on the raw ids: it must compare
        # numbers, not their collapsed spellings.)
        if run.get("status") != "completed":
            gate.pending.append(f"{clean(name)}: {clean(run.get('status') or 'unknown state')} "
                                f"(run {run_id}, {url})")
            continue
        if run.get("check_suite_id") is None:
            # Without a check-suite id no reported check run can be shown to
            # belong to this run: the membership test would match two missing
            # ids (review round 13), letting unrelated check runs for the same
            # head SHA decide the verdict. A run the API answers without one
            # is refused rather than trusted; a re-run answers with a fresh
            # run that carries it.
            gate.blocked.append(
                f"{clean(name)}: run {run_id} ({url}) reports no check-suite id, "
                f"so no reported check run can be shown to belong to it and its "
                f"jobs cannot be judged - refusing the run as lacking reliable "
                f"identity; a re-run of the workflow answers with a run that "
                f"carries one (`gh run rerun {run_id}`)")
            continue
        if run.get("conclusion") not in ("success", "failure"):
            # The waiver path below accepts only jobs that reported a plain
            # `failure`, and a run concluded `cancelled`, `timed_out` or
            # `action_required` may leave nothing but such rows - job-level
            # failures with the cancellation itself recorded elsewhere. Every
            # row would then be accepted and the run recorded as waived,
            # although the documented rule is that a cancelled or unfinished
            # run blocks (review round 13): the conclusion is constrained
            # before any job is classified.
            gate.blocked.append(
                f"{clean(name)}: run {run_id} concluded "
                f"{clean(run.get('conclusion') or 'unknown')} ({url}) - only a "
                f"run that concluded `success` publishes, and only a run that "
                f"concluded `failure` has jobs a known-failures entry can "
                f"accept; a run in any other state blocks whatever its job "
                f"rows say")
            continue
        jobs = [c for c in checks if in_suite(c, run)]
        # Every completed run the gate is about to accept is asked which jobs the
        # workflow's own file runs on a push - including a run whose failing jobs
        # are about to be waived. A `skipped` job is not blocking by conclusion,
        # so on the waiver path it would otherwise land in neither the failures
        # nor a gap: Bandit never ran, and the gate said every failing job was
        # accepted. The question is asked before that verdict, not only inside a
        # run that concluded `success`. The two gap lists route differently
        # (review round 9): a job that never reported can be answered by a re-run
        # and stays a blocker of the commit, while a job reported `skipped` is
        # skipped again on every re-run of the same commit, so it refuses as a
        # defect of the tag's own inputs with the revert-and-re-tag tail.
        gate.defects += job_expectation_problems(workflow_dir, name, run_id)
        never, skipped = job_gaps(workflow_dir, name, run_id, url, jobs, sha,
                                  run.get("conclusion"))
        gate.blocked += never
        gate.defects += skipped
        bad = [c for c in jobs if job_blocking(c)]
        if run.get("conclusion") == "success":
            # The conclusion is the whole pass condition, so what the run did
            # *not* run was asked above. What the run did report, and reported
            # badly, is asked here: a job under `continue-on-error: true` leaves
            # the run concluding `success` with its own check run saying it did
            # not pass, and one line in a workflow would otherwise turn a red
            # Bandit run into a green release with nothing recorded anywhere.
            if not bad:
                gate.lines.append(f"{clean(name)}: success (run {run_id}, {url})")
                continue
            left = _classify_failing(bad, name, run_id, url, allowances, used, gate)
            for check_name, failing in left:
                states = sorted({job_state(c) for c in failing})
                gate.blocked.append(f'{clean(name)}: job "{check_name}" {", ".join(states)} '
                                    f"inside a run that concluded success (run {run_id}, {url}) - "
                                    f"the roll-up is not the job's answer; a `continue-on-error: "
                                    f"true` job looks exactly like this, and only a committed "
                                    f"known-failures entry lifts a reported failure")
            if not left:
                # Not an `ok` row: the run concluded success but only because every
                # badly-reported job was waived, and the one audit view a human is
                # promised to read at release time should not label that `ok` while
                # the reason sits on another row further down (review round 8).
                gate.waived.append(f"{clean(name)}: run {run_id} concluded success, every "
                                   f"badly-reported job accepted by the known-failures file")
            continue
        if not bad:
            # A run can conclude badly with nothing inside it saying so - cancelled
            # by a later push, action_required, timed out before a job ran. Say what
            # the run said, and do not claim a failing job exists when none does.
            said = ("and named no failing job to look at" if run.get("conclusion") == "failure"
                    else "and no job inside it reported a failure either")
            gate.blocked.append(f"{clean(name)}: run {run_id} concluded "
                                f"{clean(run.get('conclusion'))} ({url}) {said}")
            continue
        left = _classify_failing(bad, name, run_id, url, allowances, used, gate)
        for check_name, failing in left:
            states = sorted({job_state(c) for c in failing})
            gate.blocked.append(f'{clean(name)}: job "{check_name}" {", ".join(states)} '
                                f"(run {run_id}, {url})")
        if not left:
            gate.waived.append(f"{clean(name)}: run {run_id} concluded "
                              f"{clean(run.get('conclusion'))}, every failing job accepted by "
                              f"the known-failures file")
    # An unmatched waiver is decided here, and only once every required workflow has
    # concluded (`gate.pending` empty): while a run is going its jobs have not reported,
    # so an entry matches nothing *yet* - a verdict then is a race, not a fact (round 12).
    # Unreadable-API paths return above; the rows live in the list module.
    if not gate.pending:
        stale, rerun = waiver_verdicts(runs, checks, allowances, used, sha)
        gate.stale.extend(stale)
        gate.blocked.extend(rerun)
    return gate


def run_gate(fetch, repo: str, sha: str, workflows: list[str], allowances: list[dict],
             wait_minutes: float, interval_s: float, sleep=time.sleep,
             clock=time.monotonic, say=print,
             missing_minutes: float = DEFAULT_MISSING_RUN_MINUTES,
             *, workflow_dir: str | None) -> Gate:
    """Wait while the results are unfinished, then decide; a blocker, a defect of the
    gate's own inputs or a stale waiver refuses at once.

    Two bounds, because two things are being waited for: a run that is going may take
    as long as CI takes (`wait_minutes`), while a run that has not been reported at all
    is a matter of seconds or nothing (`missing_minutes`). Waiting the full wait for a
    workflow that never started would spend an hour learning what the first poll said.

    Every pass prints what is being waited for, so a release job that waits for an hour
    shows an hour of progress rather than a hang, and says what it found when it stops.

    `workflow_dir` is keyword-only and has no default, so it cannot be dropped by
    omission (review round 10): see evaluate()'s docstring for what passing `None`
    turns off.
    """
    started = clock()
    deadline = started + wait_minutes * 60.0
    # A run that has not been reported is not going to be reported after the whole
    # wait either, so the two bounds never add up: the missing one is the earlier of
    # the two, and a wait of 0 refuses everything at once.
    absent_minutes = min(missing_minutes, wait_minutes)
    absent_deadline = started + absent_minutes * 60.0
    polls = 0
    announced = False
    while True:
        gate = evaluate(fetch, repo, sha, workflows, allowances, workflow_dir=workflow_dir)
        if gate.blocked or not gate.pending:
            return qualify_unwaited(gate)
        if gate.defects or gate.stale:
            # A defect of the gate's own inputs - an unresolvable workflow file, a
            # required name two files claim, a waiver that matches nothing - is a
            # settled fact: no re-read of the same commit changes it, and the
            # pending rows beside it cannot turn it into a pass. Waiting them out
            # for the full --wait-minutes would hold the release job, including a
            # fast-tracked security patch, for an hour on a refusal no re-run can
            # clear (review round 9). The unfinished rows are still reported,
            # marked as not waited on.
            return qualify_unwaited(gate)
        now = clock()
        left = deadline - now
        absent_left = absent_deadline - now
        gone = [p for p in gate.pending if p in gate.absent]
        if gone and absent_left <= 0:
            if absent_minutes <= 0:
                reason = (f"nothing reported it, and the gate was told not to wait "
                          f"({MISSING_KNOB} / {WAIT_KNOB}; see docs/generation-caps.md)")
            elif missing_minutes <= wait_minutes:
                reason = (f"nothing reported it within {format_wait(absent_minutes)} of the "
                          f"release job asking ({MISSING_KNOB}; see docs/generation-caps.md)")
            else:
                reason = (f"still not reported after waiting {format_wait(wait_minutes)} "
                          f"({WAIT_KNOB}; see docs/generation-caps.md)")
            for p in gone:
                gate.blocked.append(f"{p} - {reason}")
                gate.pending.remove(p)
            # A release that is already refused needs nothing else: name what refused
            # it and stop, rather than hold the job open for runs whose verdict cannot
            # change the answer. The remaining unfinished runs are still printed, and
            # marked as not waited on - the gate never read them to an answer.
            return qualify_unwaited(gate)
        if left <= 0:
            # The row names what clears the refusal - the re-run - because neither knob
            # is reachable for a tag already pushed: it reads the tag's own release.yml (r12).
            gate.blocked += [
                f"{p} - still not finished after waiting {format_wait(wait_minutes)}; "
                f"re-running this job starts a fresh wait and usually clears it, while "
                f"raising the bound ({WAIT_KNOB}; docs/generation-caps.md) needs a commit "
                f"on main and a new tag, because a tag push runs the tag's own copy of "
                f"the workflow (CONTRIBUTING.md, when a release is refused)"
                for p in gate.pending]
            gate.pending = []
            return gate
        # GitHub's rate-limit header outranks our own interval: reading sooner than it
        # asked would only earn the same answer again.
        pause = max(interval_s, gate.wait_hint) if gate.wait_hint else interval_s
        pause = max(min(pause, left, absent_left if gone else left), 0.0)
        polls += 1
        if not announced:
            say(label("waiting", f"up to {format_wait(wait_minutes)} for unfinished runs "
                f"({WAIT_KNOB}), {format_wait(absent_minutes)} for a run that has not "
                f"appeared ({MISSING_KNOB}), re-reading every {interval_s:g}s "
                f"({INTERVAL_KNOB}; see docs/generation-caps.md)"))
            announced = True
        say(label("waiting", f"read {polls}: {' ; '.join(gate.pending)}"))
        say(label("waiting", f"re-reading in {pause:g}s, {format_left(left)} of the "
                             f"{format_wait(wait_minutes)} wait left ({WAIT_KNOB})"))
        sleep(pause)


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


def report(gate: Gate, repo: str, sha: str, workflows: list[str]) -> int:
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
    blockers = list(gate.blocked) + list(gate.defects) + list(gate.stale)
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
        with open(path, "a") as fh:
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


def main(argv: list[str] | None = None, fetch=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""),
                    help="OWNER/REPO; defaults to $GITHUB_REPOSITORY")
    # No default on purpose: $GITHUB_SHA is the run's own commit, which is not the
    # tagged one. Whoever calls the gate says which commit they mean.
    ap.add_argument("--sha", default="", help="the full commit id the tag points at")
    ap.add_argument("--workflows", default=os.environ.get("RELEASE_REQUIRED_WORKFLOWS",
                                                          DEFAULT_WORKFLOWS),
                    help=f"comma-separated workflow names that must be green ({DEFAULT_WORKFLOWS})")
    ap.add_argument("--known-failures", default=os.environ.get("RELEASE_KNOWN_FAILURES",
                                                               DEFAULT_KNOWN_FAILURES),
                    help="committed list of accepted failing checks; empty to allow none")
    ap.add_argument("--wait-minutes", type=float, default=None,
        help=f"how long to wait for unfinished runs (default {DEFAULT_WAIT_MINUTES:g}, or "
             f"$RELEASE_GATE_WAIT_MINUTES); 0 refuses at once, and a wait above "
             f"{MAX_WAIT_MINUTES:g} minutes is bad input: GitHub's 6-hour job limit is "
             f"shared with the build and the publish steps that follow the gate")
    ap.add_argument("--interval-seconds", type=float, default=None,
        help=f"how often to re-read the results (default {DEFAULT_INTERVAL_S:g}, or "
             f"$RELEASE_GATE_INTERVAL_SECONDS); must be above 0 whenever a wait is configured")
    ap.add_argument("--missing-run-minutes", type=float, default=None,
        help=f"how long to wait for a required workflow's run to appear at all (default "
             f"{DEFAULT_MISSING_RUN_MINUTES:g}, or $RELEASE_GATE_MISSING_RUN_MINUTES); "
             f"GitHub creates the run seconds after the commit lands, so this is short "
             f"on purpose and `0` refuses at once")
    ap.add_argument("--api-base", default=os.environ.get("GITHUB_API_URL", DEFAULT_API),
                    help="API root; defaults to $GITHUB_API_URL")
    ap.add_argument("--lint-known-failures", metavar="PATH", nargs="?", const="", default=None,
                    help="check the known-failures file and exit without reading the API")
    ap.add_argument("--list-required", action="store_true",
                    help="print the required workflow names, one per line, and exit; this is "
                         "the list the gate would use, so nothing else has to parse it")
    ap.add_argument("--lint-required", action="store_true",
                    help="resolve each --workflows name through this module's own workflow "
                         "lookup and exit; the dry run resolves names through this instead of "
                         "a shell grep, so there is one parser of workflow names here")
    args = ap.parse_args(argv)

    def bad_input(problem: str, label: str = "bad input",
                  heading: str = "Release gate input") -> int:
        """Refuse this gate's own input or its own failure, in every channel report() writes to.

        Exit 2 alone leaves the Actions run with no annotation and an empty job
        summary, and CONTRIBUTING.md sends an operator to triage at the summary's
        first refusal line - so a step that dies on its input has to be as legible
        there as one that refuses a commit. `label`/`heading` carry the one call
        that is not an input problem: the gate failing between read and report (r12).
        """
        print(f"{'BAD INPUT' if label == 'bad input' else label.upper()}: {problem}")
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(annotate("error", problem))
        path = os.environ.get("GITHUB_STEP_SUMMARY")
        if path:
            with open(path, "a") as fh:
                fh.write(f"\n## {heading}\n\n"
                         f"- **{label}** {md_escape(problem)}; this is a defect of the gate, "
                         f"not a verdict on the commit\n")
        return 2

    if args.list_required or args.lint_required:
        names = parse_workflows(args.workflows)
        if not names:
            return bad_input(f"--workflows {args.workflows!r} names nothing; refusing without "
                             f"a gate")
        if args.lint_required:
            # One parser of "which workflow is named X": the dry run resolves its
            # names through this lookup instead of a shell grep, which had its own
            # quoting and extension rules and could disagree with the gate.
            unresolved = [n for n in names if _workflow_file(WORKFLOWS_DIR, n) is None]
            if unresolved:
                return bad_input("no workflow in .github/workflows is named "
                                 + ", ".join(repr(n) for n in unresolved)
                                 + "; update REQUIRED_WORKFLOWS in release.yml")
            # A required name is identified by its display name, so a second file
            # claiming one is a collision the gate would resolve silently - the
            # newest run of either judging the requirement, the expectation coming
            # from whichever file sorts first. The dry run refuses it here, where
            # a pull request can still fix it (review round 9).
            claims = name_claims(WORKFLOWS_DIR)
            duplicated = {n: claims.get(n, []) for n in names if len(claims.get(n, [])) > 1}
            if duplicated:
                return bad_input("more than one workflow file in .github/workflows is named "
                                 + "; ".join(f"{n} ({', '.join(files)})"
                                             for n, files in sorted(duplicated.items()))
                                 + "; the gate would read whichever it found first, so a "
                                   "green run of one could stand for the red run of the "
                                   "other - rename or delete one")
        for name in names:
            print(name)
        return 0

    if args.lint_known_failures is not None:
        # A file that cannot be read or parsed is bad input here exactly as it is on
        # the gate path (exit 2), not a refusal: the exit status is the only
        # machine-readable signal the step has, and the two modes must not read the
        # same broken file as two different things.
        path = args.lint_known_failures or args.known_failures
        entries, problems = load_allowances(path)
        if problems:
            for one in problems:
                print(f"  - {one}")
            print(f"BAD INPUT: {path} is not a valid known-failures list")
            return 2
        print(f"{path}: {len(entries)} accepted failure(s)"
              + ("" if entries else "; nothing is accepted, which is the default")
              + "; issue links are shape-checked only here - this mode has no repository to "
                "scope them to")
        return 0

    workflows = parse_workflows(args.workflows)
    if not workflows:
        return bad_input("--workflows names nothing; refusing without a gate")
    if (not args.repo or not REPO_RE.fullmatch(args.repo)
            or any(seg in (".", "..") for seg in args.repo.split("/"))):
        return bad_input(f"--repo must be exactly OWNER/REPO, got {args.repo!r}. It is put in "
                         f"the path of every request the token is sent on, so extra segments, "
                         f"a query, a fragment - or a `.`/`..` segment, which an upstream "
                         f"normalizer would resolve into another path - are refused as the "
                         f"abbreviated SHA below is.")
    problem = api_root_problem(args.api_base)
    if problem:
        return bad_input(problem)
    if not args.sha or not SHA_RE.fullmatch(args.sha):
        return bad_input(f"--sha must be a full 40-character commit id, got {args.sha!r}. The "
                         f"gate reads results for that SHA only, so an abbreviated or branch "
                         f"name is refused.")
    # A knob that is not a number of minutes or seconds would silently change what the
    # gate does instead of failing: a negative wait refuses at once while looking like a
    # wait, and a zero interval re-reads the API as fast as it can, which is the pattern
    # GitHub's secondary rate limit exists to answer. Everything else about the
    # arguments is checked the same way, with exit 2 and the reason.
    wait_minutes, problem = number(args.wait_minutes, "--wait-minutes",
                                   "RELEASE_GATE_WAIT_MINUTES", DEFAULT_WAIT_MINUTES)
    if problem:
        return bad_input(problem)
    interval_s, problem = number(args.interval_seconds, "--interval-seconds",
                                 "RELEASE_GATE_INTERVAL_SECONDS", DEFAULT_INTERVAL_S)
    if problem:
        return bad_input(problem)
    missing_minutes, problem = number(args.missing_run_minutes, "--missing-run-minutes",
                                      "RELEASE_GATE_MISSING_RUN_MINUTES",
                                      DEFAULT_MISSING_RUN_MINUTES)
    if problem:
        return bad_input(problem)
    if missing_minutes < 0:
        return bad_input(f"--missing-run-minutes {missing_minutes:g} is not a value the gate "
                         f"can act on: 0 refuses a workflow that has reported nothing at "
                         f"once, and a negative bound would refuse before the first read.")
    if wait_minutes < 0:
        return bad_input(f"--wait-minutes {wait_minutes:g} is not a value the gate can act on. "
                         f"0 refuses at once and a negative wait is not a wait; there is no "
                         f"wait-forever value, because a job that waits forever is one GitHub "
                         f"cancels at its 6-hour job limit and the release then says nothing "
                         f"at all.")
    if wait_minutes > MAX_WAIT_MINUTES:
        return bad_input(f"--wait-minutes {wait_minutes:g} cannot fit inside GitHub's "
                         f"360-minute job limit with room for the build and the publish steps "
                         f"that follow the gate, so it is refused here instead: a job the "
                         f"runner kills at the limit publishes nothing and leaves the release "
                         f"no verdict to triage - the very outcome the bounded wait exists to "
                         f"prevent. Lower it (--wait-minutes / RELEASE_GATE_WAIT_MINUTES); the "
                         f"measured p95 of a CI run on main is 6.6 minutes "
                         f"(docs/generation-caps.md), so the default {DEFAULT_WAIT_MINUTES:g} "
                         f"is far above what a wait needs.")
    if wait_minutes > 0 and interval_s <= 0:
        return bad_input(f"--interval-seconds {interval_s:g} while waiting "
                         f"{format_wait(wait_minutes)}: a pause of 0 re-reads the API as "
                         f"fast as it answers, which is the pattern GitHub's secondary rate "
                         f"limit exists to answer. Raise it ({INTERVAL_KNOB}), or pass "
                         f"--wait-minutes 0 to refuse at once.")
    allowances, problems = load_allowances(args.known_failures or None, repo=args.repo)
    if problems:
        for one in problems:
            print(f"  - {one}")
        return bad_input("the known-failures file cannot be used; refusing to guess")
    if fetch is None:
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
        fetch = http_fetch(args.api_base.rstrip("/"), token)

    print(f"Release gate for {args.repo} {args.sha}")
    print(f"required: {', '.join(workflows)}")
    # Which list was consulted, printed beside the required workflows: a list that
    # was never opened used to be indistinguishable from an empty one.
    print(f"known failures: {args.known_failures}" if args.known_failures
          else "known failures: none (--known-failures is empty, so nothing is accepted)")
    # A failure between the read and the report must not die on a bare traceback
    # with an empty job summary: it refuses like every unreadable input - exit 2,
    # an annotation, a summary row, nothing published (review round 12).
    try:
        return report(run_gate(fetch, args.repo, args.sha, workflows, allowances,
                               wait_minutes, interval_s, missing_minutes=missing_minutes,
                               workflow_dir=WORKFLOWS_DIR),
                      args.repo, args.sha, workflows)
    except Exception as exc:  # not SystemExit/KeyboardInterrupt: those propagate
        return bad_input(f"the gate failed before it reached a verdict "
                         f"({type(exc).__name__}: {exc}); nothing was published "
                         f"(CONTRIBUTING.md, gate defects)", label="the gate failed",
                         heading="Release gate failure")


if __name__ == "__main__":
    sys.exit(main())
