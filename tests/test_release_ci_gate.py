"""scripts/release_ci_gate.py: never publish a release whose commit is red or unfinished (#76).

The gate stands between `git push --tags` and a GitHub release that the updater
offers to every instance (#43), so it is tested the way that matters: each rule
gets the verdict that must be refused, with the blocking check named, and the one
that must publish. Expected values, written first:

* green `CI` and `Security` for the exact commit publish;
* a failed, cancelled, skipped, unfinished or missing run refuses, and the log
  says which workflow and which job;
* results reported for any other commit - a branch head, a later commit - never
  satisfy the gate, even when the API hands them back;
* an unfinished run is waited for, then refused when the wait runs out, and
  publishes if it goes green inside the wait;
* the escape hatch is the committed known-failures list: it lifts a job that
  reported failure, only with a reason and a linked issue, never a wildcard,
  never an unfinished or cancelled job, and it never silences the API itself.

Standard library only, and no network: the unit tests hand the gate a fake
fetch, the command tests run the real script against a local stand-in for the
GitHub API.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import release_ci_gate as gate_mod  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
TMP = Path(os.environ.get("TMPDIR", "/tmp")) / "release-ci-gate-tests"
TMP.mkdir(parents=True, exist_ok=True)
SUMMARY_IDS = iter(range(1, 1000))
SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER = "9999999999999999999999999999999999999999"
REPO = "octo/troubadour"


def check(name: str, ok: bool, detail: object = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail).replace(chr(10), ' | ')[:220]}")


def wf_run(name, sha=SHA, status="completed", conclusion="success", event="push",
           run_id=1, suite=None):
    return {"id": run_id, "name": name, "head_sha": sha, "status": status,
            "conclusion": conclusion, "event": event, "run_number": run_id,
            "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
            "check_suite_id": suite if suite is not None else run_id * 10}


def job(name, suite, status="completed", conclusion="success", sha=SHA):
    return {"name": name, "head_sha": sha, "status": status, "conclusion": conclusion,
            "check_suite": {"id": suite}}


class FakeAPI:
    """The three endpoints the gate reads, answering like GitHub does.

    ignore_head_sha stands in for a proxy or a stale cache that hands back the
    branch head's runs when asked for one commit: the gate must not believe it.
    """

    def __init__(self, runs=(), checks=(), workflows=("CI", "Security", "CodeQL"),
                 ignore_head_sha=False, fail=None, fail_status=502):
        self.runs, self.checks, self.workflows = list(runs), list(checks), list(workflows)
        self.ignore_head_sha, self.fail = ignore_head_sha, fail
        self.fail_status = fail_status
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, path, params):
        self.calls.append((path, dict(params)))
        if self.fail and path.startswith(self.fail):
            raise gate_mod.ApiError(f"HTTP {self.fail_status} from {path}: try again",
                                    self.fail_status)
        page, per = int(params.get("page", 1)), int(params.get("per_page", 30))
        if path.endswith("/actions/runs"):
            want = params.get("head_sha")
            body = self.runs if self.ignore_head_sha else [r for r in self.runs if r["head_sha"] == want]
            return {"workflow_runs": page_of(body, page, per)}
        if path.endswith("/check-runs"):
            want = path.split("/commits/")[1].split("/")[0]
            body = [c for c in self.checks
                    if self.ignore_head_sha or c["head_sha"] == want]
            return {"check_runs": page_of(body, page, per)}
        if path.endswith("/actions/workflows"):
            return {"total_count": len(self.workflows),
                    "workflows": page_of([{"name": w} for w in self.workflows], page, per)}
        raise AssertionError(f"unexpected path {path}")


def page_of(body, page, per):
    return body[(page - 1) * per:page * per]

class GoingGreen(FakeAPI):
    """CI is still running for the first `polls` reads of the runs, then succeeds."""

    def __init__(self, polls, **kw):
        super().__init__(**kw)
        self.polls, self.seen = polls, 0

    def __call__(self, path, params):
        if path.endswith("/actions/runs"):
            self.seen += 1
            if self.seen > self.polls:
                for r in self.runs:
                    r["status"], r["conclusion"] = "completed", "success"
        return super().__call__(path, params)


class Clock:
    """A clock the gate advances by sleeping, so a bounded wait is measured, not waited."""

    def __init__(self):
        self.t, self.slept = 0.0, []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds

    def now(self):
        return self.t


def green_api(**kw):
    return FakeAPI(runs=[wf_run("CI", run_id=11, suite=110), wf_run("Security", run_id=12, suite=120)],
                   checks=[job("lint", 110), job("tests (no browser)", 110), job("CI ok", 110),
                           job("secrets", 120), job("static analysis", 120)], **kw)


def verdict(api, extra=()) -> tuple[int, str]:
    """main() with the API handed in: the contract the workflow step relies on."""
    out = io.StringIO()
    argv = ["--repo", REPO, "--sha", SHA, "--known-failures", "", "--wait-minutes", "0", *extra]
    with redirect_stdout(out):
        code = gate_mod.main(argv, fetch=api)
    return code, out.getvalue()


class ApiHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's name
        url = urlparse(self.path)
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            body = self.server.routes(url.path, params)
            status, payload = 200, json.dumps(body)
        except gate_mod.ApiError as exc:  # the stand-in answers a broken read like GitHub
            status, payload = 502, json.dumps({"message": str(exc)})
        raw = payload.encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def cli(api, extra=(), env=None) -> tuple[int, str, str]:
    """Run the real script as a command against a local stand-in for the GitHub API.

    Returns the exit status, what the job log saw, and what the run wrote to the
    job summary file the Actions runner would have set.
    """
    server = ThreadingHTTPServer(("127.0.0.1", 0), ApiHandler)
    server.routes = lambda path, params: api(path, params)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    summary = TMP / f"summary-{next(SUMMARY_IDS)}"
    cmd = [sys.executable, str(ROOT / "scripts" / "release_ci_gate.py"),
           "--repo", REPO, "--sha", SHA, "--api-base", f"http://127.0.0.1:{server.server_address[1]}",
           "--known-failures", "", "--wait-minutes", "0", "--interval-seconds", "0", *extra]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              env={**os.environ, "GITHUB_ACTIONS": "true",
                                   "GITHUB_STEP_SUMMARY": str(summary), **(env or {})})
    finally:
        server.shutdown()
        server.server_close()
    text = summary.read_text() if summary.exists() else ""
    return proc.returncode, proc.stdout + proc.stderr, text


def main() -> int:
    # The happy path, which must stay open.
    code, out = verdict(green_api())
    check("green CI and Security on the tagged commit publish", code == 0 and "OK:" in out, out.strip())

    # A failing run refuses, naming the workflow and the job.
    api = green_api()
    api.runs[0]["conclusion"] = "failure"
    api.checks[1].update(conclusion="failure")
    code, out = verdict(api)
    check("a tag on a commit whose CI run failed is refused", code == 1 and "REFUSED" in out, out.strip())
    check("the refusal names the failing job",
          'CI: job "tests (no browser)" concluded failure' in out, out)
    check("the refusal links the run", "actions/runs/11" in out, out)

    api = green_api()
    api.runs[1]["conclusion"] = "failure"
    api.checks[4].update(conclusion="failure")
    code, out = verdict(api)
    check("a failing Security job is refused too, by name",
          code == 1 and 'Security: job "static analysis"' in out, out)

    for conclusion in ("cancelled", "skipped", "timed_out", "action_required"):
        api = green_api()
        api.runs[0].update(conclusion=conclusion)
        code, out = verdict(api)
        check(f"a CI run concluded {conclusion} blocks rather than publishes",
              code == 1 and f"CI: run 11 concluded {conclusion}" in out, out.strip())

    # Unfinished or missing results block; they never read as a pass.
    api = green_api()
    api.runs[0].update(status="in_progress", conclusion=None)
    code, out = verdict(api)
    check("a CI run still going blocks", code == 1 and "CI: in_progress" in out, out.strip())

    api = green_api()
    api.runs = [api.runs[0]]
    code, out = verdict(api)
    check("a missing Security run blocks, and is named",
          code == 1 and "Security: no run reported" in out, out.strip())

    clock = Clock()
    api = green_api()
    api.runs[0].update(status="queued", conclusion=None)
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                               sleep=clock.sleep, clock=clock.now)
    check("an unfinished run is waited for, bounded, then refused",
          blocked.blocked and any("CI: queued" in b and "60 minutes" in b for b in blocked.blocked),
          blocked.blocked)
    check("the wait actually waited", len(clock.slept) > 2 and sum(clock.slept) >= 60, clock.slept)

    clock = Clock()
    api = GoingGreen(2, runs=[wf_run("CI", run_id=11, suite=110, status="in_progress", conclusion=None),
                             wf_run("Security", run_id=12, suite=120)],
                     checks=[job("tests (no browser)", 110)])
    verdict_after = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                                     sleep=clock.sleep, clock=clock.now)
    check("a run that goes green inside the wait publishes",
          not verdict_after.blocked and len(clock.slept) == 2, verdict_after.blocked or clock.slept)

    # Only the tagged commit's results count.
    code, out = verdict(FakeAPI(runs=[wf_run("CI", sha=OTHER), wf_run("Security", sha=OTHER)],
                               ignore_head_sha=True))
    check("a green run for another commit does not publish this one",
          code == 1 and "CI: no run reported" in out and "Security: no run reported" in out, out.strip())

    code, out = verdict(FakeAPI(runs=[wf_run("CI", sha=OTHER, conclusion="failure"),
                                     wf_run("CI", run_id=2, suite=20),
                                     wf_run("Security", run_id=3, suite=30)],
                                checks=[job("tests (browser)", 20, conclusion="failure")],
                                ignore_head_sha=True))
    check("a branch head's failing run is not read for the tagged commit", code == 0, out.strip())

    api = FakeAPI(runs=[wf_run("CI", run_id=2, suite=20, conclusion="failure"),
                       wf_run("CI", sha=OTHER, run_id=9, conclusion="success"),
                       wf_run("Security", run_id=3, suite=30)],
                  checks=[job("tests (browser)", 20, conclusion="failure")])
    code, out = verdict(api)
    check("a later commit's green CI does not clear the tagged one",
          code == 1 and 'CI: job "tests (browser)"' in out, out.strip())

    # The newest run decides; a push run is the one that gates main.
    api = green_api()
    api.runs.insert(0, wf_run("CI", run_id=5, suite=50, conclusion="failure"))
    code, out = verdict(api)
    check("a re-run that passed clears the earlier failure", code == 0, out.strip())

    api = green_api()
    api.runs.append(wf_run("CI", run_id=99, suite=990, event="pull_request", conclusion="failure"))
    code, out = verdict(api)
    check("the run a push to main made gates the commit, not a pull request run", code == 0, out.strip())

    # A repository that renamed the workflow would otherwise wait out the clock.
    clock = Clock()
    api = green_api(workflows=("CI", "CodeQL"))
    result = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                              sleep=clock.sleep, clock=clock.now)
    check("a required workflow the repository does not define refuses at once",
          result.blocked and any("no workflow named `Security`" in b for b in result.blocked)
          and not clock.slept, result.blocked or clock.slept)

    # The known-failures escape hatch.
    failing = green_api()
    failing.runs[0]["conclusion"] = "failure"
    failing.checks[1].update(conclusion="failure")
    entry = {"check": "tests (no browser)", "workflow": "CI",
             "reason": "quarantined while the flake is fixed", "issue": "#77"}
    out = io.StringIO()
    with redirect_stdout(out):
        blocked = gate_mod.run_gate(failing, REPO, SHA, ["CI", "Security"], [entry], 0, 0)
    check("an accepted failing check publishes, said out loud",
          not blocked.blocked and any("accepted as a known failure" in a and "#77" in a
                                      for a in blocked.accepted), blocked.accepted or blocked.blocked)

    wrong = {**entry, "workflow": "Security"}
    out = io.StringIO()
    with redirect_stdout(out):
        blocked = gate_mod.run_gate(failing, REPO, SHA, ["CI", "Security"], [wrong], 0, 0)
    check("an entry for another workflow does not lift this one",
          blocked.blocked and not blocked.accepted, blocked.blocked)

    api = green_api()
    api.runs[0].update(status="in_progress", conclusion=None)
    api.checks[1].update(status="in_progress", conclusion=None)
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"],
                                [{**entry, "check": "tests (no browser)"}], 0, 0)
    check("an unfinished job can never be accepted away",
          blocked.blocked and not blocked.accepted, blocked.blocked)

    api = green_api()
    api.runs[0].update(conclusion="cancelled")
    api.checks[1].update(conclusion="cancelled")
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [entry], 0, 0)
    check("a cancelled job cannot be accepted away either",
          blocked.blocked and not blocked.accepted, blocked.blocked)

    api = green_api()
    api.runs[0].update(conclusion="failure")
    api.checks = [c for c in api.checks if c["check_suite"]["id"] != 110]
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [entry], 0, 0)
    check("a failed run whose jobs cannot be seen is refused, never accepted",
          blocked.blocked and any("named no failing job" in b for b in blocked.blocked), blocked.blocked)

    blocked = gate_mod.run_gate(green_api(), REPO, SHA, ["CI", "Security"], [entry], 0, 0)
    check("an allowance that matches nothing is said out loud and removed by whoever added it",
          not blocked.blocked and any("remove that entry" in s for s in blocked.stale), blocked.stale)

    # The API itself is not something the list can waive.
    api = green_api(fail=f"/repos/{REPO}/actions/runs")
    code, out = verdict(api, [])
    check("an unreadable API is a refusal, not a pass",
          code == 1 and "could not be read" in out, out.strip())
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [entry], 0, 0)
    check("the known-failures list cannot waive an unreadable API",
          blocked.blocked and not blocked.accepted, blocked.blocked)

    clock = Clock()
    api = green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=502)
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                                sleep=clock.sleep, clock=clock.now)
    check("a failed read is retried inside the wait, then refused with the reason",
          blocked.blocked and len(clock.slept) > 2 and "502" in blocked.blocked[0],
          (blocked.blocked[:1], len(clock.slept)))

    clock = Clock()
    api = green_api(fail=f"/repos/{REPO}/actions/runs", fail_status=403)
    blocked = gate_mod.run_gate(api, REPO, SHA, ["CI", "Security"], [], 60, 20,
                                sleep=clock.sleep, clock=clock.now)
    check("a read the token is not allowed to make refuses at once, not after an hour",
          blocked.blocked and not clock.slept and "actions:read" in blocked.blocked[0],
          (blocked.blocked[:1], clock.slept))

    # Pagination: the answer that matters may be on the last page.
    many = [wf_run("CI", run_id=i + 1, suite=(i + 1) * 10) for i in range(140)]
    api = FakeAPI(runs=many + [wf_run("Security", run_id=999, suite=9990),
                               wf_run("Security", run_id=1000, suite=10000, conclusion="failure")],
                  checks=[job("dependencies", 10000, conclusion="failure"),
                          job("secrets", 10000)])
    code, out = verdict(api)
    check("every page is read, so the newest Security run is the one judged",
          code == 1 and 'Security: job "dependencies" concluded failure' in out
          and "run 1000" in out, out.strip()[:300])

    # Bad input is exit 2 and says so: a broken gate must not look like a clean one.
    code, out = verdict(green_api(), ["--sha", "main"])
    check("a branch name instead of a commit id is refused as bad input",
          code == 2 and "40-character commit id" in out, out.strip())
    code, out = verdict(green_api(), ["--sha", SHA[:8]])
    check("an abbreviated commit id is refused as bad input", code == 2, out.strip())
    code, out = verdict(green_api(), ["--workflows", " "])
    check("an empty required list is refused as bad input", code == 2, out.strip())
    code, out = verdict(green_api(), ["--repo", "troubadour"])
    check("a repo without an owner is refused as bad input", code == 2, out.strip())

    # The known-failures file's own rules.
    def lint_problems(body) -> list[str]:
        return gate_mod.validate_allowances(body, "list.json")[1]

    ok_entry = {"check": "tests (browser)", "workflow": "CI", "reason": "flake", "issue": "#77"}
    check("a complete entry is accepted", lint_problems({"failures": [ok_entry]}) == [],
          lint_problems({"failures": [ok_entry]}))
    check("a wildcard is refused", lint_problems({"failures": [{**ok_entry, "check": "*"}]}),
          lint_problems({"failures": [{**ok_entry, "check": "*"}]}))
    check("a wildcard inside a longer name is refused",
          lint_problems({"failures": [{**ok_entry, "check": "tests*"}]}))
    no_reason = {k: v for k, v in ok_entry.items() if k != "reason"}
    no_issue = {k: v for k, v in ok_entry.items() if k != "issue"}
    check("an entry with no reason is refused", lint_problems({"failures": [no_reason]}))
    check("an entry with no linked issue is refused", lint_problems({"failures": [no_issue]}))
    check("an entry whose issue is free text is refused",
          lint_problems({"failures": [{**ok_entry, "issue": "the maintainer said so"}]}))
    check("an entry naming no check is refused",
          lint_problems({"failures": [{**ok_entry, "check": "  "}]}))
    check("an unknown key is refused", lint_problems({"failures": [{**ok_entry, "forever": True}]}))
    check("an unknown top-level key is refused", lint_problems({"failures": [], "skip": True}))
    check("the same check twice is refused", lint_problems({"failures": [ok_entry, dict(ok_entry)]}))
    check("a list that is not an object is refused", lint_problems([ok_entry]))
    check("failures that is not a list is refused", lint_problems({"failures": {"a": 1}}))
    check("a bare issue number counts as a link",
          lint_problems({"failures": [{**ok_entry, "issue": "#77"}]}) == [])

    broken = TMP / "broken-known-failures.json"
    broken.write_text("{ not json")
    code, out = verdict(green_api(), ["--known-failures", str(broken)])
    check("a known-failures file that does not parse is bad input, not an empty list",
          code == 2 and "cannot be read" in out, out.strip())
    bad_list = broken.with_name("wildcard-known-failures.json")
    bad_list.write_text(json.dumps({"failures": [{**ok_entry, "check": "*"}]}))
    code, out = verdict(green_api(), ["--known-failures", str(bad_list)])
    check("a wildcard in the committed file stops the release as bad input", code == 2, out.strip())
    linted = io.StringIO()
    with redirect_stdout(linted):
        code = gate_mod.main(["--lint-known-failures", str(bad_list)])
    check("--lint-known-failures reports the same defect for the dry run",
          code == 1 and "wildcard" in linted.getvalue(), linted.getvalue().strip())

    # The file this repository commits, and how the workflow calls it.
    committed = ROOT / ".github" / "release-known-failures.json"
    linted = io.StringIO()
    with redirect_stdout(linted):
        code = gate_mod.main(["--lint-known-failures", str(committed)])
    body = json.loads(committed.read_text())
    check("this repository's known-failures list is valid", code == 0, linted.getvalue().strip())
    check("and accepts nothing today, so every release needs a green commit",
          body.get("failures") == [], body)

    # End to end: the same decisions through the command line and a real HTTP API.
    code, out, summary = cli(green_api())
    check("the command publishes on green", code == 0 and "OK:" in out, out.strip())
    check("the job summary says the commit may be published, and why",
          SHA in summary and "Published:" in summary and "CI: success (run 11" in summary, summary)
    check("the job summary holds no runner commands, only what a person reads",
          "::" not in summary, summary)

    api = green_api()
    api.runs[0]["conclusion"] = "failure"
    api.checks[1].update(conclusion="failure")
    code, out, summary = cli(api)
    check("the command refuses a failing CI run and names the job",
          code == 1 and 'CI: job "tests (no browser)" concluded failure' in out, out.strip())
    check("and annotates the refusal for the Actions log", "::error::" in out, out.strip())
    check("and writes the same named blockers to the job summary",
          code == 1 and "Refused" in summary
          and 'blocked** CI: job "tests (no browser)" concluded failure' in summary, summary)
    code, out, _ = cli(api, env={"GITHUB_ACTIONS": "false"})
    check("outside Actions the log stays plain text", code == 1 and "::error::" not in out, out.strip())

    code, out, _ = cli(green_api(fail=f"/repos/{REPO}/commits"))
    check("the command refuses when the API will not answer", code == 1 and "could not be read" in out,
          out.strip()[:300])
    code, out, _ = cli(green_api(), ["--sha", SHA[:12]])
    check("the command will not run on an abbreviated commit id", code == 2, out.strip())

    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
