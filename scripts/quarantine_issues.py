#!/usr/bin/env python3
"""File or update expiring quarantine issues for flaky CI suites (app #528).

Reads the sanitized suite evidence from the CI fast/browser jobs, finds suites
whose recorded status is `flaky` (passed only after retry), and plans one
GitHub issue per suite. Re-runs update the existing issue instead of opening a
duplicate; a closed issue for a still-flaky suite is reopened; an open issue
whose suite passed cleanly is closed as recovered. Expiry is enforced with the
same UTC-date waiver policy as `.github/release-known-failures.json`: at most
14 days ahead, inclusive end of day, and an expired open quarantine is refused
rather than silently renewed.

Without --apply the command is a dry run: it reads existing issues through gh
and prints the plan, but performs no issue create/edit/reopen/close. With
--apply it mutates issues; the CI quarantine job currently runs the dry run
only, read-only, pending owner activation of issue writes (app #528/#507).
Issue lookup is paginated and restricted to trusted automation-authored issues
(default github-actions[bot]); untrusted or human-authored issues are never
parsed or mutated. No credentials are printed, and failure evidence is the
sanitized evidence digest plus the first-attempt counts and the CI run/job URL.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_gate_list import MAX_WAIVER_DAYS, expiry_problem  # noqa: E402

KINDS = {"fast": "tests (no browser)", "browser": "tests (browser)"}
TRUSTED_AUTHORS = ("github-actions[bot]",)
ATTEMPT_STATUSES = {"pass", "fail", "inconclusive", "not-run"}
SUITE_STATUSES = ATTEMPT_STATUSES | {"flaky"}
MARKER = re.compile(r"<!-- quarantine-suite: (fast|browser)/([A-Za-z0-9_.-]+) -->")
EXPIRES = re.compile(r"<!-- quarantine-expires: (\d{4}-\d{2}-\d{2}) -->")
ISSUE_JQ = ('.[] | select(.pull_request == null) | '
            '{number,title,body,state,url:.html_url,author:.user.login} | tojson')


class Refused(Exception):
    """The quarantine report cannot be filed or verified safely."""


@dataclass
class Suite:
    kind: str
    name: str
    status: str
    attempts: list[dict]
    digest: str

    @property
    def key(self) -> tuple[str, str]:
        return (self.kind, self.name)

    @property
    def clean_pass(self) -> bool:
        """Recovery requires exactly one clean attempt: no skip, no failed rc."""
        if self.status != "pass" or len(self.attempts) != 1:
            return False
        only = self.attempts[0]
        return (only.get("status") == "pass" and only.get("rc") == 0
                and only.get("fail") == 0 and only.get("skip") == 0
                and isinstance(only.get("pass"), int) and only["pass"] > 0)


def gh(*args: str) -> str:
    done = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    if done.returncode:
        said = (done.stderr or done.stdout).strip().splitlines()
        raise Refused(f"gh {' '.join(args[:2])} failed: {said[-1] if said else done.returncode}")
    return done.stdout


def validate_attempt(label: str, name: str, attempt: object) -> dict:
    if not isinstance(attempt, dict):
        raise Refused(f"{label}/{name} has a non-object attempt")
    for key in ("rc", "pass", "fail", "skip", "status"):
        if key not in attempt:
            raise Refused(f"{label}/{name} attempt lacks {key}")
    rc = attempt["rc"]
    if type(rc) is not int and rc != "TIMEOUT":
        raise Refused(f"{label}/{name} attempt has invalid rc {rc!r}")
    counts = {}
    for key in ("pass", "fail", "skip"):
        value = attempt[key]
        if type(value) is not int or value < 0:
            raise Refused(f"{label}/{name} attempt has invalid {key} {value!r}")
        counts[key] = value
    status = attempt["status"]
    if status not in ATTEMPT_STATUSES:
        raise Refused(f"{label}/{name} attempt has invalid status {status!r}")
    if status == "pass":
        if rc != 0 or counts["fail"] != 0 or counts["pass"] <= 0:
            raise Refused(f"{label}/{name} pass attempt contradicts rc/counts")
    elif status == "fail":
        if rc == "TIMEOUT" or (counts["fail"] == 0 and rc == 0):
            raise Refused(f"{label}/{name} fail attempt contradicts rc/counts")
    elif status == "not-run":
        if rc != 0 or counts["fail"] or counts["pass"] or not counts["skip"]:
            raise Refused(f"{label}/{name} not-run attempt contradicts rc/counts")
    else:
        if not (rc == "TIMEOUT" or (rc == 0 and not counts["pass"] and not counts["skip"])):
            raise Refused(f"{label}/{name} inconclusive attempt contradicts rc/counts")
    return attempt


def validate_suite(label: str, name: str, status: object, attempts: object) -> list[dict]:
    if status not in SUITE_STATUSES:
        raise Refused(f"{label}/{name} has invalid status {status!r}")
    if not isinstance(attempts, list) or not attempts:
        raise Refused(f"{label}/{name} evidence lacks attempts")
    checked = [validate_attempt(label, name, attempt) for attempt in attempts]
    if status == "flaky":
        if len(checked) < 2:
            raise Refused(f"{label}/{name} flaky evidence needs at least two attempts")
        if checked[-1]["status"] != "pass":
            raise Refused(f"{label}/{name} flaky evidence does not end in a pass")
        if any(a["status"] == "pass" for a in checked[:-1]):
            raise Refused(f"{label}/{name} flaky evidence has an earlier pass")
    elif status == "pass":
        if len(checked) != 1 or checked[0]["status"] != "pass":
            raise Refused(f"{label}/{name} pass evidence must be one pass attempt")
    elif checked[-1]["status"] != status:
        raise Refused(f"{label}/{name} status {status!r} disagrees with its last attempt")
    return checked


def load_evidence(label: str, path: str, sha: str) -> dict[tuple[str, str], Suite]:
    if label not in KINDS:
        raise Refused(f"evidence label must be one of {sorted(KINDS)}, got {label!r}")
    try:
        raw = Path(path).read_bytes()
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise Refused(f"cannot read {label} evidence {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("sha") != sha:
        raise Refused(f"{label} evidence is not for commit {sha}: {data.get('sha') if isinstance(data, dict) else type(data).__name__}")
    if data.get("kind") != label:
        raise Refused(f"{label} evidence says kind {data.get('kind')!r}")
    suites = data.get("suites")
    if not isinstance(suites, dict) or not suites:
        raise Refused(f"{label} evidence has no suites")
    digest = hashlib.sha256(raw).hexdigest()
    out: dict[tuple[str, str], Suite] = {}
    for name, entry in suites.items():
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+\.py", name)
                or not isinstance(entry, dict)):
            raise Refused(f"{label} evidence has a malformed suite entry: {name!r}")
        status = entry.get("status")
        attempts = validate_suite(label, name, status, entry.get("attempts"))
        out[(label, name)] = Suite(label, name, status, attempts, digest)
    return out


def parse_issue(issue: dict) -> tuple[tuple[str, str] | None, str | None]:
    body = issue.get("body") or ""
    matches = list(MARKER.finditer(body))
    if not matches:
        return None, None
    if len(matches) != 1:
        raise Refused(f"issue #{issue.get('number')} has {len(matches)} quarantine markers")
    label, suite = matches[0].groups()
    exp = EXPIRES.findall(body)
    if len(exp) > 1:
        raise Refused(f"issue #{issue.get('number')} has {len(exp)} expiry markers")
    return (label, suite), (exp[0] if exp else None)


def author_login(issue: dict) -> str:
    author = issue.get("author")
    if isinstance(author, dict):
        return str(author.get("login") or "")
    return str(author or "")


def list_issues(repo: str, trusted_authors: list[str]) -> list[dict]:
    """Read all trusted automation-authored issues, paginated by creator filter."""
    trusted = {a.casefold() for a in trusted_authors}
    rows: dict[int, dict] = {}
    for author in trusted_authors:
        creator = quote(author, safe="")
        path = f"repos/{repo}/issues?state=all&per_page=100&creator={creator}"
        output = gh("api", "--paginate", path, "--jq", ISSUE_JQ)
        for line in output.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                issue = json.loads(line)
            except ValueError as exc:
                raise Refused(f"gh api issue page is not JSON: {exc}") from exc
            if not isinstance(issue, dict) or author_login(issue).casefold() not in trusted:
                continue
            number = issue.get("number")
            if type(number) is not int or number <= 0:
                raise Refused(f"gh api returned an invalid issue number: {number!r}")
            issue["state"] = str(issue.get("state") or "")
            rows[number] = issue
    return [rows[n] for n in sorted(rows)]


def issue_body(suite: Suite, sha: str, repo: str, run_id: str, attempt: str,
               expires: str) -> str:
    first = suite.attempts[0]
    url = f"https://github.com/{repo}/actions/runs/{run_id}"
    job = KINDS[suite.kind]
    return "\n".join([
        f"<!-- quarantine-suite: {suite.kind}/{suite.name} -->",
        f"<!-- quarantine-expires: {expires} -->",
        f"Flaky suite `{suite.kind}/{suite.name}` passed only after a retry in CI.",
        "",
        f"- Commit: `{sha}`",
        f"- Run: {url} (attempt {attempt}); job `{job}`",
        "- Failure evidence: "
        f"first attempt status={first.get('status')} rc={first.get('rc')} "
        f"pass={first.get('pass')} fail={first.get('fail')} skip={first.get('skip')}; "
        f"{len(suite.attempts)} attempt(s), final status `{suite.status}`; "
        f"evidence.json sha256 `{suite.digest}`",
        f"- Quarantine expires: {expires} (inclusive end of day UTC; "
        f"waiver policy maximum {MAX_WAIVER_DAYS} days)",
        "",
        "This issue tracks the flake; it does not waive a release failure. "
        "Suite waivers remain the reviewed tests (no browser)/tests (browser) "
        "entries in `.github/release-known-failures.json` (#505).",
        "",
    ])


def plan(evidence: dict[tuple[str, str], Suite], issues: list[dict], sha: str,
         repo: str, run_id: str, attempt: str, expires: str,
         today: date) -> list[tuple[str, int | None, str, str, str]]:
    """Return actions (op, number, key, title, text). Pure; no gh mutations."""
    by_key: dict[tuple[str, str], list[dict]] = {}
    parsed: dict[int, tuple[tuple[str, str], str | None]] = {}
    for issue in issues:
        key, exp = parse_issue(issue)
        if key is None:
            continue
        parsed[int(issue["number"])] = (key, exp)
        by_key.setdefault(key, []).append(issue)
    for rows in by_key.values():
        rows.sort(key=lambda i: int(i["number"]))

    flaky = {k: s for k, s in evidence.items() if s.status == "flaky"}
    actions: list[tuple[str, int | None, str, str, str]] = []

    def check_expiry(issue: dict, key: str) -> str:
        exp = parsed[int(issue["number"])][1]
        number = issue["number"]
        if exp is None:
            raise Refused(f"open quarantine issue #{number} for {key} has no expiry marker")
        problem = expiry_problem(exp, today)
        if problem:
            raise Refused(f"open quarantine issue #{number} for {key}: {problem}; "
                          "fix the suite or ask a maintainer for a fresh decision")
        return exp

    for key, suite in sorted(flaky.items()):
        rows = by_key.get(key, [])
        opened = [i for i in rows if str(i.get("state", "")).upper() == "OPEN"]
        closed = [i for i in rows if str(i.get("state", "")).upper() == "CLOSED"]
        title = f"Quarantine flaky suite: {key[0]}/{key[1]}"
        text = issue_body(suite, sha, repo, run_id, attempt, expires)
        if opened:
            primary = opened[0]
            exp = check_expiry(primary, f"{key[0]}/{key[1]}")
            actions.append(("update", int(primary["number"]), f"{key[0]}/{key[1]}",
                            primary.get("title") or title,
                            issue_body(suite, sha, repo, run_id, attempt, exp)))
            for extra in opened[1:]:
                actions.append(("close-duplicate", int(extra["number"]),
                                f"{key[0]}/{key[1]}", extra.get("title") or title,
                                f"Duplicate of #{primary['number']}."))
        elif closed:
            prior = closed[0]
            actions.append(("reopen", int(prior["number"]), f"{key[0]}/{key[1]}",
                            prior.get("title") or title, text))
        else:
            actions.append(("create", None, f"{key[0]}/{key[1]}", title, text))

    # Close open quarantines whose suite now passes cleanly in the current evidence.
    for key, rows in sorted(by_key.items()):
        if key in flaky:
            continue
        for issue in rows:
            if str(issue.get("state", "")).upper() != "OPEN":
                continue
            suite = evidence.get(key)
            if suite is not None and suite.clean_pass:
                actions.append((
                    "close-recovered", int(issue["number"]), f"{key[0]}/{key[1]}",
                    issue.get("title") or f"Quarantine flaky suite: {key[0]}/{key[1]}",
                    f"Recovered: {key[0]}/{key[1]} passed cleanly at {sha} "
                    f"(https://github.com/{repo}/actions/runs/{run_id})."))
                continue
            # Still unresolved and not cleanly passing: an expired open issue is
            # never allowed to linger as though it still granted quarantine.
            check_expiry(issue, f"{key[0]}/{key[1]}")
    return actions


def execute(actions: list[tuple[str, int | None, str, str, str]], repo: str,
            apply: bool) -> None:
    for op, number, key, title, text in actions:
        if not apply:
            print(f"DRY-RUN {op.upper()} {key} #{number or 'new'} {title}")
            continue
        if op == "create":
            url = gh("issue", "create", "--repo", repo, "--title", title, "--body", text).strip()
            found = re.search(r"/issues/(\d+)$", url)
            if not found:
                raise Refused(f"gh issue create for {key} did not return an issue URL: {url!r}")
            print(f"CREATED #{found.group(1)} {key}")
        elif op == "update":
            gh("issue", "edit", str(number), "--repo", repo, "--body", text)
            print(f"UPDATED #{number} {key}")
        elif op == "reopen":
            gh("issue", "reopen", str(number), "--repo", repo)
            gh("issue", "edit", str(number), "--repo", repo, "--body", text)
            print(f"REOPENED #{number} {key}")
        elif op == "close-recovered":
            gh("issue", "close", str(number), "--repo", repo, "--comment", text)
            print(f"CLOSED RECOVERED #{number} {key}")
        elif op == "close-duplicate":
            gh("issue", "close", str(number), "--repo", repo, "--comment", text)
            print(f"CLOSED DUPLICATE #{number} {key}")
        else:
            raise Refused(f"unknown action {op!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", default="1")
    parser.add_argument("--evidence", action="append", required=True,
                        metavar="KIND=PATH", help="fast=PATH or browser=PATH")
    parser.add_argument("--expires", help="last day YYYY-MM-DD (UTC); default today + 14 days")
    parser.add_argument("--trusted-author", action="append",
                        help="issue author login trusted to own quarantine issues "
                             "(default github-actions[bot]); repeatable")
    parser.add_argument("--apply", action="store_true", help="perform gh issue mutations")
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch(r"[0-9a-f]{40}", args.sha):
            raise Refused(f"--sha must be a full lowercase 40-hex commit, got {args.sha!r}")
        if not re.fullmatch(r"[0-9]+", args.run_id):
            raise Refused(f"--run-id must be numeric, got {args.run_id!r}")
        if not re.fullmatch(r"[0-9]+", args.run_attempt):
            raise Refused(f"--run-attempt must be numeric, got {args.run_attempt!r}")
        today = datetime.now(timezone.utc).date()
        expires = args.expires or (today + timedelta(days=MAX_WAIVER_DAYS)).isoformat()
        problem = expiry_problem(expires, today)
        if problem:
            raise Refused(problem)
        evidence: dict[tuple[str, str], Suite] = {}
        seen_labels: set[str] = set()
        for item in args.evidence:
            label, sep, path = item.partition("=")
            if not sep or not path:
                raise Refused(f"--evidence must be KIND=PATH, got {item!r}")
            if label in seen_labels:
                raise Refused(f"duplicate evidence label {label!r}")
            seen_labels.add(label)
            evidence.update(load_evidence(label, path, args.sha))
        authors = args.trusted_author or list(TRUSTED_AUTHORS)
        if any(not a.strip() for a in authors):
            raise Refused("trusted author login cannot be empty")
        issues = list_issues(args.repo, authors)
        actions = plan(evidence, issues, args.sha, args.repo, args.run_id,
                       args.run_attempt, expires, today)
        execute(actions, args.repo, args.apply)
    except Refused as exc:
        print(f"quarantine: refused: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
