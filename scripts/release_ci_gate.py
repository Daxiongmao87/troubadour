#!/usr/bin/env python3
"""release_ci_gate.py - refuse to publish a release whose commit has red or unfinished CI.

    python3 scripts/release_ci_gate.py --repo OWNER/REPO --sha FULL_COMMIT_SHA
        [--workflows CI,Security] [--known-failures PATH]
        [--wait-minutes N] [--interval-seconds N] [--missing-run-minutes N]
        [--api-base URL]
    python3 scripts/release_ci_gate.py --lint-known-failures [PATH]
    python3 scripts/release_ci_gate.py --workflows CI,Security --list-required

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
import json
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
    api_root_problem, clean, excerpt, http_fetch, paged, throttle_wait,
)

DEFAULT_WORKFLOWS = "CI,Security"
DEFAULT_KNOWN_FAILURES = ".github/release-known-failures.json"
DEFAULT_API = "https://api.github.com"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# An entry's `issue` is the only free text the gate prints, and the link is the
# evidence that a human made the decision. `#123`, or an issue or pull request on
# github.com over https - not any URL, and not plain http, which is printed into
# the release job's summary as though it were the decision.
ISSUE_RE = re.compile(r"^https://github\.com/[\w.-]+/[\w.-]+/(issues|pull)/\d+$")
# --repo lands in the path of every request the token is sent on, so it is held to
# the same standard as --sha: exactly two path segments, no query, fragment or
# extra segments that would change what the request asks for.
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
RECOVERY = ("  next: make the checks above pass for this commit - re-run the run that failed or "
            "was cancelled (gh run rerun <run id>), or start one for a commit that has none "
            "(gh workflow run <the workflow file that blocker names> --ref <tag>) - then "
            "re-run this job (gh run rerun <this run's id>). Re-running the Release workflow "
            "from the Actions tab cannot do it: only a tag push runs the release job. See "
            "CONTRIBUTING.md.")
# The same next step in the summary's own words. The summary is where a refusal is
# actually read - the log scrolls past - and its layout puts the blockers *below*
# the verdict, so "the checks above" would point at the wrong end of the page.
RECOVERY_SUMMARY = (
    "**next:** make the blocked checks below pass for this commit - re-run the run "
    "that failed or was cancelled (`gh run rerun <run id>`), or start one for a "
    "commit that has none (`gh workflow run <the workflow file that blocker names> "
    "--ref <tag>`) - then re-run this job (`gh run rerun <this run's id>`). "
    "Re-running the Release workflow from the Actions tab cannot do it: only a "
    "tag push runs the release job. See CONTRIBUTING.md.")

ENTRY_KEYS = {"check", "workflow", "reason", "issue"}
# Where the required workflows' own files are, resolved from this script rather
# than from the working directory, so the job check reads the repository's own
# workflows whatever directory the release job runs the gate from.
WORKFLOWS_DIR = str(pathlib.Path(__file__).resolve().parent.parent / ".github" / "workflows")


@dataclass
class Gate:
    """The verdict: blockers refuse, pending items are what is still unknown."""

    lines: list[str] = field(default_factory=list)      # what passed
    accepted: list[str] = field(default_factory=list)   # known failures used
    pending: list[str] = field(default_factory=list)    # unfinished or unreadable
    absent: list[str] = field(default_factory=list)     # pending entries: no run at all
    stale: list[str] = field(default_factory=list)      # allowances that matched nothing
    notes: list[str] = field(default_factory=list)      # said out loud, never deciding
    blocked: list[str] = field(default_factory=list)    # refuse, each naming a check
    wait_hint: float = 0.0                              # seconds GitHub asked for


def annotate(kind: str, line: str) -> str:
    """An Actions workflow command: one line, with `%` escaped as GitHub asks."""
    return f"::{kind}::{clean(line).replace('%', '%25')}"


def label(kind: str, text: str) -> str:
    """A verdict line: the label padded to the column every other label sits in."""
    return f"  {clean(kind):<{LABEL_W}} {clean(text)}"


def job_state(run: dict) -> str:
    """How a job that did not pass reported itself, in the words the log should use."""
    if run.get("status") != "completed":
        return str(run.get("status") or "in an unknown state")
    return f"concluded {run.get('conclusion') or 'with no conclusion'}"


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


def load_allowances(path: str | None) -> tuple[list[dict], list[str]]:
    """The known-failures list, or the problems with it.

    No path at all is the documented opt-out (`--known-failures ""`): nothing is
    accepted. A path that was *named* and is not there is bad input instead - the
    same as a file that does not parse - because a typo in the flag or a relative
    default that does not resolve from this directory would otherwise read as "no
    exceptions", silently disabling the one mechanism the rule says must be
    explicit, and reporting nothing while an entry that matches nothing is reported
    at every release.
    """
    if not path:
        return [], []
    if not os.path.exists(path):
        return [], [f"{path}: no such file; a known-failures list that was named and is not "
                    f"there is not an empty one (pass --known-failures \"\" to accept nothing)"]
    try:
        with open(path) as fh:
            body = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        return [], [f"{path}: cannot be read ({exc}); a broken known-failures file is not a pass"]
    return validate_allowances(body, path)


def validate_allowances(body: object, path: str) -> tuple[list[dict], list[str]]:
    """Each entry names one job in one workflow, with a reason and a linked issue."""
    problems: list[str] = []
    if not isinstance(body, dict):
        return [], [f"{path}: expected an object with a `failures` list"]
    for key in body:
        if key not in ("_about", "failures"):
            problems.append(f"{path}: unknown key `{key}`; the file holds `failures` only")
    entries = body.get("failures", [])
    if not isinstance(entries, list):
        return [], [f"{path}: `failures` must be a list"]
    seen: set[tuple[str, str]] = set()
    out: list[dict] = []
    for i, entry in enumerate(entries):
        where = f"{path}: entry {i}"
        if not isinstance(entry, dict):
            problems.append(f"{where}: expected an object with check, workflow, reason and issue")
            continue
        for key in entry:
            if key not in ENTRY_KEYS:
                problems.append(f"{where}: unknown key `{key}`; allowed: {sorted(ENTRY_KEYS)}")
        name = str(entry.get("check") or "").strip()
        workflow = str(entry.get("workflow") or "").strip()
        if not name:
            problems.append(f"{where}: `check` must name the check run exactly")
        if any(c in name for c in "*?"):
            problems.append(f"{where}: `{name}` uses a wildcard; accept checks one by one, never a pattern")
        # An entry without a workflow is a wildcard smuggled in through a missing key:
        # it would lift this job name in every required workflow at once, and this is
        # the one place where a missing key can turn into a published release.
        if not workflow:
            problems.append(f"{where}: `workflow` must name the workflow the check belongs to "
                            f"(CI, Security); without it the entry would accept a same-named "
                            f"job in every required workflow")
        if any(c in workflow for c in "*?"):
            problems.append(f"{where}: `{workflow}` uses a wildcard; name one workflow exactly")
        if not str(entry.get("reason") or "").strip():
            problems.append(f"{where}: `reason` must say why this failure is accepted")
        issue = clean(entry.get("issue"))
        if not issue:
            problems.append(f"{where}: `issue` must link the issue that carries the decision "
                            f"(#123 or a github.com issue/pull link), not be empty")
        elif not (re.match(r"^#\d+$", issue) or ISSUE_RE.match(issue)):
            problems.append(f"{where}: `issue` must be #123 or "
                            f"https://github.com/OWNER/REPO/(issues|pull)/123, got {issue!r}; "
                            f"free text and plain http are not a decision anyone can check")
        if name and workflow:
            if (workflow, name) in seen:
                problems.append(f"{where}: `{workflow}` / `{name}` is listed twice")
            seen.add((workflow, name))
        out.append({**entry, "check": name, "workflow": workflow, "issue": issue,
                    "reason": clean(entry.get("reason"))})
    return out, problems


def _workflow_file(directory: str, workflow: str) -> tuple[str, list[str]] | None:
    """The workflow file in `directory` that names `workflow`, and its lines."""
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return None
    for name in names:
        if not name.endswith((".yml", ".yaml")):
            continue
        path = os.path.join(directory, name)
        try:
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        for line in lines:
            # The workflow's own `name:` is at column 0; a job's `name:` is
            # indented, and YAML allows the quotes the API does not echo back.
            # Comparing the raw line to `name: <workflow>` let one quote
            # character (`name: "CI"`) make the API's name unresolvable locally,
            # which used to switch the job-coverage check off behind one `"` .
            if line.startswith("name:") and line[len("name:"):].strip().strip("\"'") == workflow:
                return path, lines
    return None


def push_jobs(lines: list[str]) -> list[str]:
    """The job names a workflow runs on a `push`, read from its own file.

    The gate's pass condition is a whole run's conclusion, so a job that stops
    running is invisible in it: `if: github.event_name != 'push'` on one job leaves
    the run concluding `success` with that job never executed, which is a waiver
    that needs no entry, names no issue and leaves no trace. The workflow file is
    the single source of truth for what runs on a push - a job whose own `if:`
    mentions a pull request does not (Security's `dependency review` is exactly
    that) - so the expectation is derived from it instead of kept as a second list
    that can drift from the workflows it describes.

    Deliberately small: job blocks are two-space indented under `jobs:`, and a job's
    own `name:` and `if:` are the four-space keys inside one. Step-level `if:` lines
    are deeper and start with `- `, so they are not read as job conditions.
    """
    jobs: list[str] = []
    in_jobs = False
    name: str | None = None
    conditional = False
    def flush() -> None:
        nonlocal name, conditional
        if name and not conditional:
            jobs.append(name)
        name, conditional = None, False
    for line in lines:
        if not line.strip():
            continue          # a blank line is not a top-level key
        if not line.startswith(" "):
            if in_jobs:
                flush()
            in_jobs = line.rstrip() == "jobs:"
            continue
        if not in_jobs:
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 2 and line.rstrip().endswith(":") and line[2] != " ":
            flush()
        elif indent == 4 and line.startswith("    name: "):
            name = line[len("    name: "):].strip()
        elif indent == 4 and line.startswith("    if: ") and "pull_request" in line:
            # A job that only runs on a pull request does not run on a push, and
            # a tag commit has no pull request. Read the comparison, not the
            # word: `if: github.event_name != 'pull_request'` runs the job on
            # every push to main, and dropping it from the expectation set would
            # be the untraceable waiver this check exists to catch.
            conditional = _pull_request_only(line)
    flush()
    return jobs


def _pull_request_only(line: str) -> bool:
    """Whether a job's `if:` admits an event other than a pull request.

    Small on purpose: it reads the comparisons against `github.event_name` in one
    line of a workflow file, not the expression language. A job is read as
    pull-request-only when every event comparison in the line is `==` against
    `pull_request`; anything else - an `!=`, an `==` against another event, or a
    line this cannot read at all - is treated as running on a push, because a job
    asked about twice can only block a release and a job never asked about is the
    waiver this check exists to find.
    """
    expr = line[len("    if: "):]
    comparisons = re.findall(r"github\.event_name\s*(==|!=)\s*['\"]?([A-Za-z_]+)", expr)
    if not comparisons:
        return False
    return all(op == "==" and event == "pull_request" for op, event in comparisons)


def job_gaps(directory: str | None, workflow: str, run_id: object, url: str,
             jobs: list[dict], sha: str) -> list[str]:
    """What a completed run never reported, and what this gate could not ask at all.

    A blocker is a job the workflow's own file runs on a push that this run either
    skipped or never reported at all - and, because this is the one place an
    unreadable input used to become a pass, a workflow file the local lookup
    cannot resolve: `gate.notes` decides nothing, so the control that catches a
    job an `if:` takes off a push must not switch itself off behind one quote
    character or a moved `scripts/`. An unresolvable expectation is a refusal,
    like every other missing source of truth here.
    """
    if not directory:
        return []
    found = _workflow_file(directory, workflow)
    if found is None:
        return [f"{clean(workflow)}: {directory} holds no file naming it, so which jobs had to "
                f"report for run {run_id} is unknown; refusing a run this gate cannot ask about"]
    _, lines = found
    expected = push_jobs(lines)
    if not expected:
        return [f"{clean(workflow)}: no job names could be read from {found[0]}, so nothing "
                f"inside run {run_id} can be checked; refusing a run this gate cannot ask about"]
    reported = {}
    for job in jobs:
        reported.setdefault(clean(job.get("name") or ""), job)
    gaps: list[str] = []
    for job_name in expected:
        job = reported.get(job_name)
        if job is None:
            gaps.append(f"{clean(workflow)}: job \"{job_name}\" never reported for "
                        f"{sha[:12]} although the workflow runs it on a push (run {run_id}, "
                        f"{url}) - a success that skipped it publishes without it")
        elif job.get("status") == "completed" and job.get("conclusion") == "skipped":
            gaps.append(f"{clean(workflow)}: job \"{job_name}\" was skipped on run {run_id} "
                        f"({url}) although {os.path.basename(found[0])} runs it on every push; "
                        f"an `if:` that skips it here is a waiver no known-failures entry can "
                        f"lift and no one would see")
    return gaps


def allowance_for(allowances: list[dict], workflow: str, check_name: str) -> dict | None:
    """The entry for this one workflow and job, or None.

    Both halves must match, so an entry written for a CI job can never lift a
    same-named job in Security; an entry with no workflow matches nothing at all and
    is refused by validate_allowances before it could ever be used.
    """
    for entry in allowances:
        if entry["check"] == check_name and str(entry.get("workflow") or "") == workflow:
            return entry
    return None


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
             allowances: list[dict], workflow_dir: str | None = None) -> Gate:
    """One pass over the API: what is green, what is red, what is not known yet."""
    gate = Gate()
    used: set[tuple[str, str]] = set()
    try:
        runs = [r for r in paged(fetch, f"/repos/{repo}/actions/runs", {"head_sha": sha},
                                 key="workflow_runs") if r.get("head_sha") == sha]
        checks = [c for c in paged(fetch, f"/repos/{repo}/commits/{sha}/check-runs",
                                   {"filter": "latest"}, key="check_runs")
                  if c.get("head_sha") == sha]
        defined = {w.get("name") for w in paged(fetch, f"/repos/{repo}/actions/workflows", {},
                                                key="workflows")}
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
            gate.blocked.append(f"GitHub API: the results for {sha[:12]} were refused at the "
                                f"destination ({exc}); {exc.hint}, and waiting cannot change "
                                f"the destination, so the wait ends here")
            return gate
        if exc.permanent:
            # permanent is PERMANENT_STATUS or a 403 that carried no rate-limit
            # header, so the hint is chosen per status: a 422 for a commit GitHub
            # has never heard of must not send the operator to audit a token.
            gate.blocked.append(unreadable + " - waiting will not help; " + exc.hint)
        elif exc.retry_after:
            gate.pending.append(unreadable + f" - GitHub is rate limiting this token; reading "
                                             f"again in {exc.retry_after:g}s")
        else:
            gate.pending.append(unreadable)
        return gate

    if not defined:
        # An answer that lists no workflows at all is not "every workflow is fine":
        # it says nothing about which ones must report, and reading it as a pass is
        # exactly the inversion that would publish a red commit.
        gate.blocked.append(f"{clean(repo)}: the API listed no workflows at all, so which "
                            f"workflows must report for {sha[:12]} cannot be checked; refusing "
                            f"rather than reading an empty answer as a pass")
        return gate

    for name in workflows:
        if name not in defined:
            # Renamed or deleted: waiting cannot help, and a name nothing reports
            # would otherwise hold the release until the deadline.
            gate.blocked.append(f"{clean(name)}: no workflow named `{clean(name)}` in "
                                f"{clean(repo)}, so nothing can ever report it for "
                                f"{sha[:12]} - update the required list in "
                                f".github/workflows/release.yml")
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
        run_id, url = run.get("id"), clean(run.get("html_url", ""))
        if run.get("status") != "completed":
            gate.pending.append(f"{clean(name)}: {clean(run.get('status') or 'unknown state')} "
                                f"(run {run_id}, {url})")
            continue
        jobs = [c for c in checks
                if (c.get("check_suite") or {}).get("id") == run.get("check_suite_id")]
        # Every completed run the gate is about to accept is asked which jobs the
        # workflow's own file runs on a push - including a run whose failing jobs
        # are about to be waived. A `skipped` job is not blocking by conclusion,
        # so on the waiver path it would otherwise land in neither the failures
        # nor a gap: Bandit never ran, and the gate said every failing job was
        # accepted. The question is asked before that verdict, not only inside a
        # run that concluded `success`.
        gate.blocked += job_gaps(workflow_dir, name, run_id, url, jobs, sha)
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
                gate.lines.append(f"{clean(name)}: run {run_id} concluded success, every "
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
            gate.lines.append(f"{clean(name)}: run {run_id} concluded "
                              f"{clean(run.get('conclusion'))}, every failing job accepted by "
                              f"the known-failures file")
    for entry in allowances:
        pair = (str(entry.get("workflow") or "*"), entry["check"])
        if pair not in used:
            gate.stale.append(f'the known-failures file still accepts {pair[0]} job "{pair[1]}", '
                              f'which is not failing on {sha[:12]}: the entry no longer describes '
                              f'this commit, so remove it from .github/release-known-failures.json')
    return gate


def run_gate(fetch, repo: str, sha: str, workflows: list[str], allowances: list[dict],
             wait_minutes: float, interval_s: float, sleep=time.sleep,
             clock=time.monotonic, say=print,
             missing_minutes: float = DEFAULT_MISSING_RUN_MINUTES,
             workflow_dir: str | None = None) -> Gate:
    """Wait while the results are unfinished, then decide; a blocker refuses at once.

    Two bounds, because two things are being waited for: a run that is going may take
    as long as CI takes (`wait_minutes`), while a run that has not been reported at all
    is a matter of seconds or nothing (`missing_minutes`). Waiting the full wait for a
    workflow that never started would spend an hour learning what the first poll said.

    Every pass prints what is being waited for, so a release job that waits for an hour
    shows an hour of progress rather than a hang, and says what it found when it stops.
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
        gate = evaluate(fetch, repo, sha, workflows, allowances, workflow_dir)
        if gate.blocked or not gate.pending:
            return gate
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
            # change the answer. The remaining unfinished runs are still printed.
            return gate
        if left <= 0:
            gate.blocked += [f"{p} - still not finished after waiting {format_wait(wait_minutes)}"
                             f" ({WAIT_KNOB}; see docs/generation-caps.md)" for p in gate.pending]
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
    for line in gate.notes:
        print(label("note", line))
        if in_actions:
            print(annotate("warning", line))
    for line in gate.pending:
        print(label("unfinished", line))
    # A waiver that matches nothing is a decision that has expired, so it refuses
    # like a blocker rather than as a note nobody has to act on: the committed file
    # must describe the commit being published.
    blockers = list(gate.blocked) + list(gate.stale)
    refused = bool(blockers)
    if refused:
        print(f"REFUSED: {sha[:12]} is not publishable. Each blocking check:")
        for line in blockers:
            print(f"  - {line}")
            if in_actions:
                print(annotate("error", line))
        print(RECOVERY)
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
        rows = ([f"- ok {line}" for line in gate.lines]
                # The waived row carries its label like every other category: a
                # waiver is the one row that should not scan like an `ok` row in
                # the rendered list, because it is an exception a human decided.
                + [f"- accepted {line}" for line in gate.accepted]
                + [f"- note {line}" for line in gate.notes]
                + [f"- unfinished {line}" for line in gate.pending]
                + [f"- **blocked** {line}" for line in blockers])
        # The next step reaches the summary too: it is where a refusal is actually
        # read, and the log's RECOVERY scrolls past while the operator is still
        # looking for what to do.
        tail = f"\n\n{RECOVERY_SUMMARY}" if refused else ""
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
             f"$RELEASE_GATE_WAIT_MINUTES); 0 refuses at once, and there is no wait-forever: "
             f"the release job has GitHub's 6-hour limit")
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
    args = ap.parse_args(argv)

    if args.list_required:
        names = parse_workflows(args.workflows)
        if not names:
            print(f"BAD INPUT: --workflows {args.workflows!r} names nothing; refusing without a "
                  f"gate")
            return 2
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
            for problem in problems:
                print(f"  - {problem}")
            print(f"BAD INPUT: {path} is not a valid known-failures list")
            return 2
        print(f"{path}: {len(entries)} accepted failure(s)"
              + ("" if entries else "; nothing is accepted, which is the default"))
        return 0

    workflows = parse_workflows(args.workflows)
    if not workflows:
        print("BAD INPUT: --workflows names nothing; refusing without a gate")
        return 2
    if not args.repo or not REPO_RE.match(args.repo):
        print(f"BAD INPUT: --repo must be exactly OWNER/REPO, got {args.repo!r}. It is put in "
              f"the path of every request the token is sent on, so extra segments, a query or "
              f"a fragment are refused as the abbreviated SHA above is.")
        return 2
    problem = api_root_problem(args.api_base)
    if problem:
        print(f"BAD INPUT: {problem}")
        return 2
    if not args.sha or not SHA_RE.match(args.sha):
        print(f"BAD INPUT: --sha must be a full 40-character commit id, got {args.sha!r}. The gate "
              f"reads results for that SHA only, so an abbreviated or branch name is refused.")
        return 2
    # A knob that is not a number of minutes or seconds would silently change what the
    # gate does instead of failing: a negative wait refuses at once while looking like a
    # wait, and a zero interval re-reads the API as fast as it can, which is the pattern
    # GitHub's secondary rate limit exists to answer. Everything else about the
    # arguments is checked the same way, with exit 2 and the reason.
    wait_minutes, problem = number(args.wait_minutes, "--wait-minutes",
                                   "RELEASE_GATE_WAIT_MINUTES", DEFAULT_WAIT_MINUTES)
    if problem:
        print(f"BAD INPUT: {problem}")
        return 2
    interval_s, problem = number(args.interval_seconds, "--interval-seconds",
                                 "RELEASE_GATE_INTERVAL_SECONDS", DEFAULT_INTERVAL_S)
    if problem:
        print(f"BAD INPUT: {problem}")
        return 2
    missing_minutes, problem = number(args.missing_run_minutes, "--missing-run-minutes",
                                      "RELEASE_GATE_MISSING_RUN_MINUTES",
                                      DEFAULT_MISSING_RUN_MINUTES)
    if problem:
        print(f"BAD INPUT: {problem}")
        return 2
    if missing_minutes < 0:
        print(f"BAD INPUT: --missing-run-minutes {missing_minutes:g} is not a value the gate "
              f"can act on: 0 refuses a workflow that has reported nothing at once, and a "
              f"negative bound would refuse before the first read.")
        return 2
    if wait_minutes < 0:
        print(f"BAD INPUT: --wait-minutes {wait_minutes:g} is not a value the gate can act on. "
              f"0 refuses at once and a negative wait is not a wait; there is no wait-forever "
              f"value, because a job that waits forever is one GitHub cancels at its 6-hour "
              f"job limit and the release then says nothing at all.")
        return 2
    if wait_minutes > 0 and interval_s <= 0:
        print(f"BAD INPUT: --interval-seconds {interval_s:g} while waiting "
              f"{format_wait(wait_minutes)}: a pause of 0 re-reads the API as fast as it "
              f"answers, which is the pattern GitHub's secondary rate limit exists to answer. "
              f"Raise it ({INTERVAL_KNOB}), or pass --wait-minutes 0 to refuse at once.")
        return 2
    allowances, problems = load_allowances(args.known_failures or None)
    if problems:
        for problem in problems:
            print(f"  - {problem}")
        print("BAD INPUT: the known-failures file cannot be used; refusing to guess")
        return 2
    if fetch is None:
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
        fetch = http_fetch(args.api_base.rstrip("/"), token)

    print(f"Release gate for {args.repo} {args.sha}")
    print(f"required: {', '.join(workflows)}")
    # Which list was consulted, printed beside the required workflows: a list that
    # was never opened used to be indistinguishable from an empty one.
    print(f"known failures: {args.known_failures}" if args.known_failures
          else "known failures: none (--known-failures is empty, so nothing is accepted)")
    return report(run_gate(fetch, args.repo, args.sha, workflows, allowances,
                           wait_minutes, interval_s, missing_minutes=missing_minutes,
                           workflow_dir=WORKFLOWS_DIR),
                  args.repo, args.sha, workflows)


if __name__ == "__main__":
    sys.exit(main())
