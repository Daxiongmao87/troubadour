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
rate-limit header - refuse at once, with the permissions hint that fits them; a busy API
must not be reported to whoever is releasing as a token bug.
https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api

The one escape hatch is the committed known-failures list (default
`.github/release-known-failures.json`): it names a failing check exactly - the
workflow it belongs to, the job inside it, a reason and a linked issue - and only
lifts a job that reported `failure`. Nothing that is unfinished or unreported can be
accepted, no key may be a wildcard and no key may be left out: an entry covers one
job in one workflow, never a job name across all of them. `--lint-known-failures`
checks the file's shape on its own, so the release dry run can catch a malformed
list before a tag.

Exit status: 0 publish, 1 refused (each blocker printed and named, in the log, as an
Actions annotation and in the job summary), 2 bad input (a short or malformed SHA, a
required list that names nothing, a bound outside the values the gate can act on, a
known-failures file that does not parse - a broken gate must never read as
"no failures").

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
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

DEFAULT_WORKFLOWS = "CI,Security"
DEFAULT_KNOWN_FAILURES = ".github/release-known-failures.json"
DEFAULT_API = "https://api.github.com"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")

# Transport bounds, not work bounds: one hung HTTPS request must not hold the
# release job open, and every failed read is retried until the deadline below.
# The limit ledger (docs/generation-caps.md) carries this constant, the page size
# of paged() and the API error excerpt, each with the evidence behind it.
REQUEST_TIMEOUT_S = 30
# The largest page GitHub's list endpoints answer with; paged() keeps asking for
# pages until one comes back short, so the whole history is still reached.
PAGE_SIZE = 100
# An API error body quoted into one log line: GitHub's error JSON leads with
# `{"message": ...}`, and the excerpt also lands in the job summary.
ERROR_BODY_CHARS = 200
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

ENTRY_KEYS = {"check", "workflow", "reason", "issue"}

# A status GitHub only ever answers when it is turning the request away because of
# how often it is being asked. GitHub says a primary rate limit is answered with
# `403 or 429` (and `x-ratelimit-remaining: 0`) and a secondary one with `403 or
# 429` (and usually `retry-after`), so 403 belongs here and not in PERMANENT_STATUS:
# treating every 403 as a permissions bug turns a busy API into a refused release
# that sends the operator to fix a token that was fine.
RATE_LIMIT_STATUS = (403, 429)
# A read that waiting cannot fix: a token without the permission, a repository or
# commit that is not there, a request GitHub refuses outright. These refuse at once
# instead of holding the release job until the wait runs out.
PERMANENT_STATUS = (401, 404, 422)


class ApiError(Exception):
    """A read of the GitHub API that did not answer; never read as "no failures".

    `retry_after` is what GitHub asked us to wait, in seconds, when it answered a
    rate limit; None means the response carried no rate-limit header at all.
    """

    def __init__(self, message: str, status: int = 0, retry_after: float | None = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after

    @property
    def throttled(self) -> bool:
        """Whether the response said "ask again later" rather than "you may not".

        A 429 always did: GitHub's own guidance for a secondary limit with no
        `retry-after` is to wait at least a minute before retrying, so it is a
        waiting problem even when it names no clock.
        """
        return self.status == 429 or self.retry_after is not None

    @property
    def permanent(self) -> bool:
        """Whether re-reading can never change the answer, so the wait is pointless."""
        if self.throttled:
            return False
        return self.status in PERMANENT_STATUS or self.status in RATE_LIMIT_STATUS


def throttle_wait(status: int, headers, now: float) -> float | None:
    """How long GitHub asked us to wait before reading again, or None if it did not.

    The header, not the status, is what says "throttled", because GitHub answers a
    rate limit with 403 as often as with 429: `retry-after` (seconds) for a secondary
    limit, `x-ratelimit-remaining: 0` plus `x-ratelimit-reset` (UTC epoch seconds)
    for a primary one, and a one-minute floor when the message says secondary limit
    but names no clock. `headers` is the response's headers, or None.
    """
    if status not in RATE_LIMIT_STATUS:
        return None
    retry_after = (headers.get("retry-after") or "").strip() if headers else ""
    if retry_after.isdigit():
        return max(1.0, float(retry_after))
    remaining = (headers.get("x-ratelimit-remaining") or "").strip() if headers else ""
    if remaining == "0":
        reset = (headers.get("x-ratelimit-reset") or "").strip()
        if reset.isdigit():
            return max(1.0, float(reset) - now)
        return 60.0
    if status == 429:
        return 60.0
    return None


@dataclass
class Gate:
    """The verdict: blockers refuse, pending items are what is still unknown."""

    lines: list[str] = field(default_factory=list)      # what passed
    accepted: list[str] = field(default_factory=list)   # known failures used
    pending: list[str] = field(default_factory=list)    # unfinished or unreadable
    absent: list[str] = field(default_factory=list)     # pending entries: no run at all
    stale: list[str] = field(default_factory=list)      # allowances that matched nothing
    blocked: list[str] = field(default_factory=list)    # refuse, each naming a check
    wait_hint: float = 0.0                              # seconds GitHub asked for

    @property
    def throttled(self) -> bool:
        """Whether a rate limit is why this pass could not read the results."""
        return self.wait_hint > 0


def http_fetch(api: str, token: str):
    """A fetch(path, params) that GETs from the GitHub API and returns the JSON body.

    `api` is the runner's own API root ($GITHUB_API_URL, default api.github.com) or a
    value the operator passes to --api-base; it is never a value from outside, which is
    why the audited urlopen below is reviewed and marked nosec.
    """
    def fetch(path: str, params: dict) -> object:
        url = f"{api}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "troubadour-release-ci-gate"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_S) as resp:  # nosec B310
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:ERROR_BODY_CHARS].replace("\n", " ")
            raise ApiError(f"HTTP {exc.code} from {path}: {body}",
                           exc.code, throttle_wait(exc.code, exc.headers, time.time())) from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ApiError(f"{path}: {exc}") from exc
    return fetch


def paged(fetch, path: str, params: dict, key: str = "") -> list[dict]:
    """Every item of a list endpoint, page by page, so a long history is not cut short."""
    items: list[dict] = []
    page = 1
    while True:
        body = fetch(path, {**params, "per_page": PAGE_SIZE, "page": page})
        batch = body.get(key, []) if key else body
        items += batch
        if len(batch) < PAGE_SIZE:
            return items
        page += 1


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
    """The known-failures list, or the problems with it. A missing file means no exceptions."""
    if not path:
        return [], []
    if not os.path.exists(path):
        return [], []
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
        issue = str(entry.get("issue") or "").strip()
        if not (issue.startswith("https://") or issue.startswith("http://") or re.match(r"^#\d+$", issue)):
            problems.append(f"{where}: `issue` must link the issue that carries the decision "
                            f"(https://... or #123), not be empty or free text")
        if name and workflow:
            if (workflow, name) in seen:
                problems.append(f"{where}: `{workflow}` / `{name}` is listed twice")
            seen.add((workflow, name))
        out.append({**entry, "check": name, "workflow": workflow})
    return out, problems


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


def describe(entry: dict, workflow: str, check_name: str) -> str:
    return (f'{workflow}: job "{check_name}" accepted as a known failure - '
            f'{entry["reason"]} ({entry["issue"]}, listed in the known-failures file)')


def evaluate(fetch, repo: str, sha: str, workflows: list[str],
             allowances: list[dict]) -> Gate:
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
        if exc.permanent:
            # Only reachable for a 403 that carried no rate-limit header, so the
            # permissions hint is the right thing to say here and nowhere else.
            gate.blocked.append(unreadable + " - waiting will not help; check the token's "
                                             "actions:read and checks:read permissions")
        elif exc.retry_after:
            gate.pending.append(unreadable + f" - GitHub is rate limiting this token; reading "
                                             f"again in {exc.retry_after:g}s")
        else:
            gate.pending.append(unreadable)
        return gate

    for name in workflows:
        if defined and name not in defined:
            # Renamed or deleted: waiting cannot help, and a name nothing reports
            # would otherwise hold the release until the deadline.
            gate.blocked.append(f"{name}: no workflow named `{name}` in {repo}, so nothing can "
                                f"ever report it for {sha[:12]} - update the required list in "
                                f".github/workflows/release.yml")
            continue
        mine = [r for r in runs if r.get("name") == name]
        if not mine:
            # Not "unfinished and about to finish": nothing has been reported for this
            # commit at all. It is waited for briefly, because a tag can follow the
            # merge by seconds, but not for the whole wait - see DEFAULT_MISSING_RUN_MINUTES.
            missing = (f"{name}: no run reported for {sha[:12]} (never started, or reported "
                       f"against another commit)")
            gate.pending.append(missing)
            gate.absent.append(missing)
            continue
        # The tag must be on main, so the run a push to main made is the one that
        # gates it; a run for the same commit from another event is a fallback.
        run = max(mine, key=lambda r: (r.get("event") == "push", r.get("id") or 0))
        run_id, url = run.get("id"), run.get("html_url", "")
        if run.get("status") != "completed":
            gate.pending.append(f"{name}: {run.get('status') or 'unknown state'} "
                                f"(run {run_id}, {url})")
            continue
        if run.get("conclusion") == "success":
            gate.lines.append(f"{name}: success (run {run_id}, {url})")
            continue
        jobs = [c for c in checks
                if (c.get("check_suite") or {}).get("id") == run.get("check_suite_id")]
        bad = [c for c in jobs if job_blocking(c)]
        names = sorted({c.get("name") or "(unnamed job)" for c in bad})
        if not names:
            gate.blocked.append(f"{name}: run {run_id} concluded {run.get('conclusion')} "
                                f"({url}) and named no failing job to look at")
            continue
        left: list[tuple[str, list[dict]]] = []
        for check_name in names:
            failing = [c for c in bad if (c.get("name") or "(unnamed job)") == check_name]
            # Only a reported failure can be accepted: a job that is unfinished,
            # cancelled or skipped says nothing about the commit.
            reported_failure = all(c.get("status") == "completed"
                                   and c.get("conclusion") == "failure" for c in failing)
            entry = allowance_for(allowances, name, check_name) if reported_failure else None
            if entry is None:
                left.append((check_name, failing))
            else:
                used.add((name, check_name))
                gate.accepted.append(describe(entry, name, check_name))
        for check_name, failing in left:
            states = sorted({job_state(c) for c in failing})
            gate.blocked.append(f'{name}: job "{check_name}" {", ".join(states)} '
                                f"(run {run_id}, {url})")
        if not left:
            gate.lines.append(f"{name}: run {run_id} concluded {run.get('conclusion')}, every "
                              f"failing job accepted by the known-failures file")
    for entry in allowances:
        pair = (str(entry.get("workflow") or "*"), entry["check"])
        if pair not in used:
            gate.stale.append(f'the known-failures file still accepts {pair[0]} job "{pair[1]}", '
                              f'which is not failing on {sha[:12]}; remove that entry')
    return gate


def run_gate(fetch, repo: str, sha: str, workflows: list[str], allowances: list[dict],
             wait_minutes: float, interval_s: float, sleep=time.sleep,
             clock=time.monotonic, say=print,
             missing_minutes: float = DEFAULT_MISSING_RUN_MINUTES) -> Gate:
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
        gate = evaluate(fetch, repo, sha, workflows, allowances)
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
            say(f"  waiting  up to {format_wait(wait_minutes)} for unfinished runs "
                f"({WAIT_KNOB}), {format_wait(absent_minutes)} for a run that has not "
                f"appeared ({MISSING_KNOB}), re-reading every {interval_s:g}s "
                f"({INTERVAL_KNOB}; see docs/generation-caps.md)")
            announced = True
        say(f"  waiting  read {polls}: {' ; '.join(gate.pending)}")
        say(f"  waiting  re-reading in {pause:g}s, {format_left(left)} of the "
            f"{format_wait(wait_minutes)} wait left ({WAIT_KNOB})")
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
    annotate = os.environ.get("GITHUB_ACTIONS") == "true"
    for line in gate.lines:
        print(f"  ok       {line}")
    for line in gate.accepted:
        print(f"  accepted {line}")
        if annotate:
            print(f"::warning::{line}")
    for line in gate.stale:
        print(f"  note     {line}")
        if annotate:
            print(f"::warning::{line}")
    for line in gate.pending:
        print(f"  unfinished {line}")
    refused = bool(gate.blocked)
    if refused:
        print(f"REFUSED: {sha[:12]} is not publishable. Each blocking check:")
        for line in gate.blocked:
            print(f"  - {line}")
            if annotate:
                print(f"::error::{line}")
        verdict = "Refused: this commit may not be published"
    else:
        print(f"OK: {repo} {sha[:12]} passed {', '.join(workflows)}; publishing may proceed")
        # Not "published": this step runs before the build and before `gh release
        # create`, and either can still fail. The word belongs to the publish step.
        verdict = (f"Gate passed: {', '.join(workflows)} succeeded on this commit; "
                   f"publishing may proceed")

    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        rows = ([f"- ok {line}" for line in gate.lines]
                + [f"- {line}" for line in gate.accepted]
                + [f"- {line}" for line in gate.stale]
                + [f"- unfinished {line}" for line in gate.pending]
                + [f"- **blocked** {line}" for line in gate.blocked])
        with open(path, "a") as fh:
            fh.write(f"\n## Release gate for {sha}\n\n{verdict}.\n\n"
                     + "\n".join(rows) + "\n")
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
        path = args.lint_known_failures or args.known_failures
        _, problems = load_allowances(path)
        if problems:
            for problem in problems:
                print(f"  - {problem}")
            print(f"REFUSED: {path} is not a valid known-failures list")
            return 1
        entries, _ = load_allowances(path)
        print(f"{path}: {len(entries)} accepted failure(s)"
              + ("" if entries else "; nothing is accepted, which is the default"))
        return 0

    workflows = parse_workflows(args.workflows)
    if not workflows:
        print("BAD INPUT: --workflows names nothing; refusing without a gate")
        return 2
    if not args.repo or "/" not in args.repo:
        print(f"BAD INPUT: --repo must be OWNER/REPO, got {args.repo!r}")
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
    return report(run_gate(fetch, args.repo, args.sha, workflows, allowances,
                           wait_minutes, interval_s, missing_minutes=missing_minutes),
                  args.repo, args.sha, workflows)


if __name__ == "__main__":
    sys.exit(main())
