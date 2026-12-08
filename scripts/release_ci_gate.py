#!/usr/bin/env python3
"""release_ci_gate.py - refuse to publish a release whose commit has red or unfinished CI.

    python3 scripts/release_ci_gate.py --repo OWNER/REPO --sha FULL_COMMIT_SHA
        [--workflows CI,Security] [--known-failures PATH]
        [--wait-minutes N] [--interval-seconds N] [--api-base URL]
    python3 scripts/release_ci_gate.py --lint-known-failures [PATH]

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

The one escape hatch is the committed known-failures list (default
`.github/release-known-failures.json`): it names a failing check exactly, with a
reason and a linked issue, and only lifts a job that reported `failure`. Nothing
that is unfinished or unreported can be accepted - the list accepts a known red
check, it does not excuse not knowing. `--lint-known-failures` checks the file's
shape on its own, so the release dry run can catch a malformed list before a tag.

Exit status: 0 publish, 1 refused (each blocker printed and named), 2 bad input
(a short or malformed SHA, a known-failures file that does not parse - a broken
gate must never read as "no failures").

Environment: GITHUB_TOKEN or GH_TOKEN authenticates the reads (`checks: read` and
`actions: read` are enough); GITHUB_API_URL or --api-base sets the API root.
Standard library only, like the rest of scripts/.
"""
from __future__ import annotations

import argparse
import json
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
REQUEST_TIMEOUT_S = 30
# #76's acceptance criterion: "a tag on a commit whose CI is still running is
# refused (or waits with a bounded timeout, then refuses)". The wait exists
# because a tag can be pushed minutes after its merge, while CI is still going;
# the bound is measured, not guessed - CI takes 5-7 minutes on main over the 51
# most recent push runs (read from the API on 2026-12-08), and the release job
# as a whole must stay well inside GitHub's 6-hour job limit. `--wait-minutes 0`
# refuses at once. Re-reading more often than this buys nothing: a run takes
# minutes, and every read is three requests under a 1000-per-hour token limit.
DEFAULT_WAIT_MINUTES = 60.0
DEFAULT_INTERVAL_S = 20.0

ENTRY_KEYS = {"check", "reason", "issue", "workflow"}


# A read that waiting cannot fix: a token without the permission, a repository
# or commit that is not there, a request GitHub refuses outright. These refuse at
# once instead of holding the release job until the wait runs out. Anything else
# (a timeout, a 5xx, a rate-limit 429) is retried inside the wait.
PERMANENT_STATUS = (401, 403, 404, 422)


class ApiError(Exception):
    """A read of the GitHub API that did not answer; never read as "no failures"."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status

    @property
    def permanent(self) -> bool:
        return self.status in PERMANENT_STATUS


@dataclass
class Gate:
    """The verdict: blockers refuse, pending items are what is still unknown."""

    lines: list[str] = field(default_factory=list)      # what passed
    accepted: list[str] = field(default_factory=list)   # known failures used
    pending: list[str] = field(default_factory=list)    # unfinished or unreadable
    stale: list[str] = field(default_factory=list)      # allowances that matched nothing
    blocked: list[str] = field(default_factory=list)    # refuse, each naming a check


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
            body = exc.read().decode("utf-8", "replace")[:200].replace("\n", " ")
            raise ApiError(f"HTTP {exc.code} from {path}: {body}", exc.code) from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ApiError(f"{path}: {exc}") from exc
    return fetch


def paged(fetch, path: str, params: dict, key: str = "") -> list[dict]:
    """Every item of a list endpoint, page by page, so a long history is not cut short."""
    items: list[dict] = []
    page = 1
    while True:
        body = fetch(path, {**params, "per_page": 100, "page": page})
        batch = body.get(key, []) if key else body
        items += batch
        if len(batch) < 100:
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
    """Each entry names one check exactly, with a reason and a linked issue."""
    problems: list[str] = []
    if not isinstance(body, dict):
        return [], [f"{path}: expected an object with a `failures` list"]
    for key in body:
        if key not in ("_about", "failures"):
            problems.append(f"{path}: unknown key `{key}`; the file holds `failures` only")
    entries = body.get("failures", [])
    if not isinstance(entries, list):
        return [], [f"{path}: `failures` must be a list"]
    seen: set[str] = set()
    out: list[dict] = []
    for i, entry in enumerate(entries):
        where = f"{path}: entry {i}"
        if not isinstance(entry, dict):
            problems.append(f"{where}: expected an object with check, reason and issue")
            continue
        for key in entry:
            if key not in ENTRY_KEYS:
                problems.append(f"{where}: unknown key `{key}`; allowed: {sorted(ENTRY_KEYS)}")
        name = str(entry.get("check") or "").strip()
        if not name:
            problems.append(f"{where}: `check` must name the check run exactly")
        if any(c in name for c in "*?"):
            problems.append(f"{where}: `{name}` uses a wildcard; accept checks one by one, never a pattern")
        if not str(entry.get("reason") or "").strip():
            problems.append(f"{where}: `reason` must say why this failure is accepted")
        issue = str(entry.get("issue") or "").strip()
        if not (issue.startswith("https://") or issue.startswith("http://") or re.match(r"^#\d+$", issue)):
            problems.append(f"{where}: `issue` must link the issue that carries the decision "
                            f"(https://... or #123), not be empty or free text")
        if name:
            if name in seen:
                problems.append(f"{where}: `{name}` is listed twice")
            seen.add(name)
        out.append({**entry, "check": name})
    return out, problems


def allowance_for(allowances: list[dict], workflow: str, check_name: str) -> dict | None:
    for entry in allowances:
        if entry["check"] != check_name:
            continue
        if entry.get("workflow") and entry["workflow"] != workflow:
            continue
        return entry
    return None


def describe(entry: dict, workflow: str, check_name: str) -> str:
    return (f'{workflow}: job "{check_name}" accepted as a known failure - '
            f'{entry["reason"]} ({entry["issue"]}, listed in the known-failures file)')


def evaluate(fetch, repo: str, sha: str, workflows: list[str],
             allowances: list[dict]) -> Gate:
    """One pass over the API: what is green, what is red, what is not known yet."""
    gate = Gate()
    used: set[str] = set()
    try:
        runs = [r for r in paged(fetch, f"/repos/{repo}/actions/runs", {"head_sha": sha},
                                 key="workflow_runs") if r.get("head_sha") == sha]
        checks = [c for c in paged(fetch, f"/repos/{repo}/commits/{sha}/check-runs",
                                   {"filter": "latest"}, key="check_runs")
                  if c.get("head_sha") == sha]
        defined = {w.get("name") for w in paged(fetch, f"/repos/{repo}/actions/workflows", {},
                                                key="workflows")}
    except ApiError as exc:
        unreadable = (f"GitHub API: the results for {sha[:12]} could not be read ({exc}); the gate "
                      f"cannot tell success from failure without them")
        if exc.permanent:
            gate.blocked.append(unreadable + " - waiting will not help; check the token's "
                                "actions:read and checks:read permissions")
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
            gate.pending.append(f"{name}: no run reported for {sha[:12]} (never started, or "
                                f"reported against another commit)")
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
                used.add(check_name)
                gate.accepted.append(describe(entry, name, check_name))
        for check_name, failing in left:
            states = sorted({job_state(c) for c in failing})
            gate.blocked.append(f'{name}: job "{check_name}" {", ".join(states)} '
                                f"(run {run_id}, {url})")
        if not left:
            gate.lines.append(f"{name}: run {run_id} concluded {run.get('conclusion')}, every "
                              f"failing job accepted by the known-failures file")
    for entry in allowances:
        if entry["check"] not in used:
            gate.stale.append(f"the known-failures file still accepts "
                              f'\"{entry["check"]}\", which is not failing on {sha[:12]}; '
                              f"remove that entry")
    return gate


def run_gate(fetch, repo: str, sha: str, workflows: list[str], allowances: list[dict],
             wait_minutes: float, interval_s: float, sleep=time.sleep,
             clock=time.monotonic) -> Gate:
    """Wait while the results are unfinished, then decide; a blocker refuses at once."""
    deadline = clock() + wait_minutes * 60.0
    while True:
        gate = evaluate(fetch, repo, sha, workflows, allowances)
        if gate.blocked or not gate.pending:
            return gate
        left = deadline - clock()
        if left <= 0:
            gate.blocked = [f"{p} - still not finished after waiting "
                            f"{format_wait(wait_minutes)}" for p in gate.pending]
            gate.pending = []
            return gate
        sleep(min(interval_s, left))


def format_wait(minutes: float) -> str:
    if minutes < 1:
        return f"{minutes * 60:.0f} seconds"
    return f"{minutes:g} minutes"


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
        verdict = f"Published: {', '.join(workflows)} succeeded on this commit"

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
    ap.add_argument("--wait-minutes", type=float, default=float(os.environ.get(
        "RELEASE_GATE_WAIT_MINUTES", DEFAULT_WAIT_MINUTES)),
        help=f"how long to wait for unfinished runs (default {DEFAULT_WAIT_MINUTES:g}; 0 refuses at once)")
    ap.add_argument("--interval-seconds", type=float, default=float(os.environ.get(
        "RELEASE_GATE_INTERVAL_SECONDS", DEFAULT_INTERVAL_S)),
        help=f"how often to re-read the results (default {DEFAULT_INTERVAL_S:g})")
    ap.add_argument("--api-base", default=os.environ.get("GITHUB_API_URL", DEFAULT_API),
                    help="API root; defaults to $GITHUB_API_URL")
    ap.add_argument("--lint-known-failures", metavar="PATH", nargs="?", const="", default=None,
                    help="check the known-failures file and exit without reading the API")
    args = ap.parse_args(argv)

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

    workflows = [w.strip() for w in args.workflows.split(",") if w.strip()]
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
    print(f"required: {', '.join(workflows)}; waiting up to {format_wait(args.wait_minutes)} "
          f"for unfinished runs, re-reading every {args.interval_seconds:g}s")
    return report(run_gate(fetch, args.repo, args.sha, workflows, allowances,
                           args.wait_minutes, args.interval_seconds),
                  args.repo, args.sha, workflows)


if __name__ == "__main__":
    sys.exit(main())
