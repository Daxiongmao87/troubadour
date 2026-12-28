"""The harness for the release CI gate suites: a stand-in GitHub API and the two
ways to run the gate against it.

Split out of `tests/test_release_ci_gate.py` because CONTRIBUTING keeps a file
under 1000 lines and the checks about the rule have outgrown a file that also has
to build the world the rule runs in. The `_` prefix keeps `run_all.py` from
collecting this as a suite of its own (it has no checks).

Three things here that a check may be tempted to reinvent:

* `FakeAPI` answers the three endpoints the gate reads like GitHub does, and can
  be told to lie (`ignore_head_sha`) or to break (`fail=`); a run that goes
  green later is `GoingGreen`, the only stand-in the suites drive.
* `verdict()` runs `main()` in-process with a fake fetch; `cli()` runs the real
  script as a command against a real local HTTP server, which is the only way the
  reading of GitHub's rate-limit *headers* and the exit statuses are tested rather
  than asserted about.
* Both write the job summary to a file of their own, because inside CI
  `$GITHUB_STEP_SUMMARY` is the summary of the run that is running these checks
  and a fabricated refusal must not be appended to it.
"""
from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import release_gate_list as list_mod  # noqa: E402
import release_ci_gate as gate_mod  # noqa: E402

# A last day every known-failures entry here can carry (#505).
SOON = (datetime.datetime.now(datetime.timezone.utc).date() + datetime.timedelta(days=7)).isoformat()

RESULTS: list[tuple[str, bool]] = []
# A directory of this run's own. The gate appends to $GITHUB_STEP_SUMMARY, so a
# file named the same in an earlier run of this suite would be read back with the
# previous run's verdicts still in it - a refusal from last hour sitting in front of
# today's green section, which is how a check about the happy path reads a refusal.
TMP = Path(os.environ.get("TMPDIR", "/tmp")) / f"release-ci-gate-tests-{os.getpid()}"
TMP.mkdir(parents=True, exist_ok=True)

# Hermetic against the Actions environment. This suite runs inside CI, where
# $GITHUB_STEP_SUMMARY is the real job summary of the run that runs it and
# $GITHUB_ACTIONS is true - and the gate writes a summary section and `::error::`
# annotations whenever it sees either. Without this, every refusing verdict below
# appends a fabricated "Release gate for 0123..." section to the CI job summary, so
# the gate writes to a file of the check's own instead (see `verdict`), and the file
# standing in for the runner's own summary is checked at the end to prove nothing was
# written to it. The CLI cases set both variables explicitly; they are testing them.
RUNNER_SUMMARY = TMP / "runner-owned-job-summary.md"
RUNNER_SUMMARY.write_text("## CI job summary as the runner wrote it\n")
RUNNER_OWNED = Path(os.environ.get("GITHUB_STEP_SUMMARY") or RUNNER_SUMMARY)
RUNNER_BEFORE = RUNNER_OWNED.read_text() if RUNNER_OWNED.is_file() else ""
os.environ["GITHUB_STEP_SUMMARY"] = str(RUNNER_SUMMARY)
os.environ.pop("GITHUB_ACTIONS", None)
# The gate's own knobs, scrubbed the same way: a maintainer who exported
# RELEASE_REQUIRED_WORKFLOWS (or any of the others) while running the gate by
# hand would otherwise hand that shell state to every check here, and the
# happy path would fail on an environment variable no check set (review round
# 13). Checks that deliberately exercise a knob pass it through `cli(env=...)`
# or the flag of the same name, which overrides this.
RELEASE_KNOBS = ("RELEASE_REQUIRED_WORKFLOWS", "RELEASE_KNOWN_FAILURES",
                 "RELEASE_GATE_WAIT_MINUTES", "RELEASE_GATE_INTERVAL_SECONDS",
                 "RELEASE_GATE_MISSING_RUN_MINUTES")
for _knob in RELEASE_KNOBS:
    os.environ.pop(_knob, None)


@contextlib.contextmanager
def private_summary(path: Path):
    """Point $GITHUB_STEP_SUMMARY at `path` for the duration of one in-process call."""
    saved = os.environ.get("GITHUB_STEP_SUMMARY")
    os.environ["GITHUB_STEP_SUMMARY"] = str(path)
    try:
        yield path
    finally:
        if saved is None:
            os.environ.pop("GITHUB_STEP_SUMMARY", None)
        else:
            os.environ["GITHUB_STEP_SUMMARY"] = saved
SUMMARY_IDS = iter(range(1, 1000))
SHA = "0123456789abcdef0123456789abcdef01234567"
OTHER = "9999999999999999999999999999999999999999"
REPO = "octo/troubadour"


def check(name: str, ok: bool, detail: object = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail).replace(chr(10), ' | ')[:220]}")


def wf_run(name, sha=SHA, status="completed", conclusion="success", event="push",
           run_id=1, suite=None):
    return {"id": run_id, "run_attempt": 1, "name": name, "head_sha": sha, "status": status,
            "conclusion": conclusion, "event": event, "run_number": run_id,
            "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
            "check_suite_id": suite if suite is not None else run_id * 10}


def job(name, suite, status="completed", conclusion="success", sha=SHA):
    return {"name": name, "head_sha": sha, "status": status, "conclusion": conclusion,
            "check_suite": {"id": suite}}


# The suite a kind's evidence names when a check asks what its job failed on. The
# inventory is read once and cached: `suite_names` opens every file under tests/, and a
# stand-in API built per check would otherwise read all 274 of them each time.
DEFAULT_FAILURE = {"fast": "test_issue_drafting.py", "browser": "test_owner_setup_ui.py"}
CI_RUN = 11                      # the CI run `green_api` judges
_INVENTORY: dict[str, list[str]] = {}
WORLD_IDS = iter(range(1, 100000))


def use_world(api) -> None:
    """Point the `gh` stand-in at one world's artifact store.

    The store is the world's, not the process's: a suite file builds a new GitHub for
    nearly every check, and a failing report published into a shared directory would go
    on to answer a later check's green job for the same run number. Called wherever a
    world is built and wherever one is run, so the store the gate reads is always the
    store the fake API seeded.

    A check may hand `verdict` a bare fetch that wraps a world rather than the world
    itself; that wrapper has no store to bind, and the world underneath it bound its own
    when it was built, so the binding is left as it stands.
    """
    store = getattr(api, "store", None)
    if store is not None:
        os.environ["RELEASE_ARTIFACT_STORE"] = str(store)


def evidence_name(kind, attempt=1, sha=SHA):
    """The artifact name a job publishes, which is also its filename in the store."""
    return f"evidence-{kind}-{sha}-{attempt}"


def write_evidence(kind, failed=(), retried=(), skipped=(), attempt=1, sha=SHA, run=CI_RUN,
                   store=None):
    """Publish one attempt's evidence for one kind, under the world and run that published it.

    Two directories deep on purpose. The outer is the world, because a suite file runs
    many checks and each builds its own GitHub: a store shared between them would let one
    check's failing report answer another check's green job, and the green rule would
    refuse a world that never had a failure. The inner is the run, because that is how
    GitHub scopes an artifact name - two runs of one commit both publish
    `evidence-fast-<sha>-1` and `gh run download` picks the one from the run it is
    pointed at, which is the substitution #61 is about.

    Green is the default because the artifact stands in for what a job published, and a
    job that concluded success published passes. `retried` is the #61 case a green job
    hides - a first attempt that failed and a retry that passed, which
    `run_all.suite_evidence` records as `flaky` over two attempts.
    """
    from ci_gate import suite_names
    if kind not in _INVENTORY:
        _INVENTORY[kind] = suite_names(kind)
    suites = {}
    for name in _INVENTORY[kind]:
        failed_here, retried_here = name in failed, name in retried
        item = {"rc": int(failed_here), "pass": int(not failed_here), "fail": int(failed_here),
                "skip": int(name in skipped), "status": "fail" if failed_here else "pass"}
        # A recovered failure is a real failing attempt followed by a real passing one,
        # because that is what `run_all.attempt_result` writes: its status is `fail`
        # whenever `rc != 0 or failed`, so an attempt that claims failure while recording
        # no failing check and no bad exit is a shape the runner cannot produce.
        recovered = {"rc": 1, "pass": 0, "fail": 1, "skip": 0, "status": "fail"}
        suites[name] = {
            "status": "flaky" if retried_here else item["status"],
            "attempts": ([recovered,
                          {"rc": 0, "pass": 1, "fail": 0, "skip": 0, "status": "pass"}]
                         if retried_here else [item])}
    folder = (store or TMP) / str(run)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / evidence_name(kind, attempt, sha)).write_text(
        json.dumps({"sha": sha, "kind": kind, "suites": suites}))


def _artifact_stub():
    gh = TMP / "gh"
    # The world comes from the environment, the run id selects its directory and the name
    # selects the file, which is all `gh run download` is addressed by. Neither the
    # repository nor the run number is asserted: a fixture that pinned them would refuse
    # a gate call over an unrelated detail, and the check would read as a gate refusal
    # when it was the stub.
    gh.write_text("""#!/bin/sh
set -eu
test "$1 $2 $4 $6 $8" = "run download --repo --name --dir"
cp "$RELEASE_ARTIFACT_STORE/$3/$7" "$9/evidence.json"
""")
    gh.chmod(0o700)
    os.environ["PATH"] = str(TMP) + os.pathsep + os.environ["PATH"]


_artifact_stub()


class FakeAPI:
    """The three endpoints the gate reads, answering like GitHub does.

    ignore_head_sha stands in for a proxy or a stale cache that hands back the
    branch head's runs when asked for one commit: the gate must not believe it.
    """

    def __init__(self, runs=(), checks=(), workflows=("CI", "Security", "CodeQL"),
                 ignore_head_sha=False, fail=None, fail_status=502, fail_retry_after=None,
                 fail_limit=None):
        self.runs, self.checks, self.workflows = list(runs), list(checks), list(workflows)
        self.ignore_head_sha, self.fail = ignore_head_sha, fail
        self.fail_status, self.fail_retry_after = fail_status, fail_retry_after
        self.fail_limit = fail_limit
        self.fail_count = 0
        self.calls: list[tuple[str, dict]] = []
        # Every run publishes the green evidence its successful jobs would have left,
        # seeded the first time its job history is read - a run appended after the world
        # was built is a run that ran too. `withdrawn` is how a check says a run published
        # nothing, and seeding honours it instead of resurrecting the artifact.
        self.seeded: set[int] = set()
        self.withdrawn: set[tuple[int, str, int]] = set()
        # This world's artifact store. Every check builds a new GitHub and reuses the same
        # run numbers, so a store shared across worlds would let one check's failing
        # report answer a later check's green job - the exact substitution #61 forbids.
        self.store = TMP / f"world-{next(WORLD_IDS)}"
        self.store.mkdir(parents=True, exist_ok=True)
        use_world(self)

    def _seed(self, run):
        """Give a run the green artifacts its successful jobs would have published.

        Only where nothing is published yet: a check that made a job fail writes that
        job's failing artifact first, and the run's history is read afterwards - seeding
        over it would hand the waiver path a green report and refuse for want of a failure.
        """
        run_id, attempt = run.get("id"), run.get("run_attempt", 1)
        if type(run_id) is not int or run_id in self.seeded:
            return
        self.seeded.add(run_id)
        for kind in DEFAULT_FAILURE:
            if (run_id, kind, attempt) in self.withdrawn:
                continue
            if (self.store / str(run_id) / evidence_name(kind, attempt)).exists():
                continue
            write_evidence(kind, attempt=attempt, run=run_id, store=self.store)

    def withdraw(self, kind, run_id=CI_RUN, attempt=1):
        """Take back one run's published artifact: the job ran and published nothing."""
        self.withdrawn.add((run_id, kind, attempt))
        self.seeded.add(run_id)
        (self.store / str(run_id) / evidence_name(kind, attempt)).unlink(missing_ok=True)

    def __call__(self, path, params):
        self.calls.append((path, dict(params)))
        if (self.fail and path.startswith(self.fail)
                and (self.fail_limit is None or self.fail_count < self.fail_limit)):
            self.fail_count += 1
            raise gate_mod.ApiError(f"HTTP {self.fail_status} from {path}: try again",
                                    self.fail_status, self.fail_retry_after)
        page, per = int(params.get("page", 1)), int(params.get("per_page", 30))
        if path.endswith("/jobs") and "/actions/runs/" in path:
            from release_suites import KINDS, STEPS
            run_id, asked = path.split("/actions/runs/")[1].split("/attempts/")
            attempt = int(asked.split("/")[0])
            run = next((r for r in self.runs if r.get("id") == int(run_id)), None)
            if run is not None:
                self._seed(run)
            # The jobs of the run named in the path, on the attempt named in the path.
            # Answering every run with one fixed run's jobs, at one fixed attempt, made a
            # read of attempt 2 die here with "unexpected path" rather than reach the
            # gate - so the check that claimed to pin attempt binding proved nothing.
            suite = run.get("check_suite_id") if run is not None else None
            head = run.get("head_sha") if run is not None else None

            def steps(c):
                if c["name"] == "CI no new failures":
                    return [{"name": "Validate reports and check Bandit", "conclusion": "success"},
                            {"name": "No failure that main does not have", "conclusion": c["conclusion"]}]
                return [{"name": STEPS.get(KINDS.get(c["name"]), "Every job passed"),
                         "conclusion": c["conclusion"]}]
            # GitHub's jobs endpoint answers with the run's own jobs: one row per job
            # name, each at the run's commit. `self.checks` is the world's check-run list,
            # which also carries superseded rows of a re-run and rows another app
            # reported against a different commit - handing those to a caller that asks
            # which job published this run's evidence gives it two rows for one job, and
            # it refuses, correctly, because it cannot tell which one did.
            rows = [c for c in self.checks
                    if c["check_suite"]["id"] == suite and c.get("head_sha") == head]
            newest: dict[str, dict] = {}
            for c in rows:
                held = newest.get(c["name"])
                if held is None or (c.get("id") or 0) > (held.get("id") or 0):
                    newest[c["name"]] = c
            return {"jobs": [dict(c, run_attempt=c.get("run_attempt", attempt),
                                  steps=c.get("steps", steps(c)))
                             for c in newest.values()]}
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


def write_list(body) -> Path:
    """A known-failures file on disk, for the checks that read one from a path."""
    path = TMP / f"known-failures-{next(SUMMARY_IDS)}.json"
    path.write_text(json.dumps(body))
    return path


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


def QUIET(line: str) -> None:
    """A progress sink that drops the line: for checks about the verdict, not the log."""
    return None


class Clock:
    """A clock the gate advances by sleeping, so a bounded wait is measured, not waited."""

    def __init__(self):
        self.t, self.slept = 0.0, []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds

    def now(self):
        return self.t


class AppearsAfter(FakeAPI):
    """A required workflow whose run is created `polls` reads into the wait.

    GitHub answers a push by creating the run seconds later, and a tag can follow its
    merge by less than that: this is the race the short `--missing-run-minutes` bound
    has to survive without waiting an hour for a run that was never coming.
    """

    def __init__(self, polls, late, **kw):
        super().__init__(**kw)
        self.polls, self.late, self.seen = polls, late, 0

    def __call__(self, path, params):
        if path.endswith("/actions/runs"):
            self.seen += 1
            if self.seen == self.polls + 1:
                self.runs.append(self.late)
        return super().__call__(path, params)


# The jobs each required workflow runs on a push, read from this repository's own
# `.github/workflows/ci.yml` and `security.yml` by the gate's own parser rather
# than hand-mirrored here: a second list is the drift the parser exists to prevent
# (review round 8), and adding a job to `ci.yml` would otherwise fail every
# `verdict()` happy path on job coverage because of a fixture, not the product.
# Security's `dependency review` is pull-request-only (`if: github.event_name ==
# 'pull_request' ...`), so `push_jobs` does not expect it and the stand-in does
# not report it; the gap checks stay honest because deleting a reported job from
# the stand-in remains an independent act.
CI_JOBS = gate_mod.push_jobs((ROOT / ".github" / "workflows" / "ci.yml")
                             .read_text().splitlines())
SECURITY_JOBS = gate_mod.push_jobs((ROOT / ".github" / "workflows" / "security.yml")
                                   .read_text().splitlines())

# The two lists above, pinned as literals beside the parser that derives them
# (review round 10). The fixture and the expectation are built from the same
# `push_jobs()` call, so a parser regression that silently drops a job shrinks
# both together and every coverage check stays green while the gate asks about
# fewer jobs than ci.yml actually runs. These literals exist nowhere else, and
# `check_expectations_pinned()` - which the suites call from their fast path -
# fails in `tests (no browser)` when either list drifts, in either direction.
EXPECTED_CI_PUSH_JOBS = ["lint", "docs", "tests (no browser)", "tests (browser)",
                         "tests (desktop X11)", "Sandbox image build", "CI ok", "Quarantine flaky suites",
                         "CI no new failures"]
EXPECTED_SECURITY_PUSH_JOBS = ["secrets", "dependencies", "static analysis"]


def check_expectations_pinned() -> None:
    """Both required workflows' push-job expectations, against the literals above.
    Call once per suite; the results land in this kit's RESULTS, which every
    suite reports in its own TOTAL."""
    check("the jobs ci.yml runs on a push are the eight every tag is held to, pinned "
          "as a literal beside the parser that derives them",
          CI_JOBS == EXPECTED_CI_PUSH_JOBS, CI_JOBS)
    check("and security.yml's three likewise, so neither fixture expectation can "
          "shrink with the parser",
          SECURITY_JOBS == EXPECTED_SECURITY_PUSH_JOBS, SECURITY_JOBS)
    protected = set(SECURITY_JOBS) | {"dependency review"}
    check("all security checks are non-waivable",
          protected <= list_mod.NON_WAIVABLE, protected - list_mod.NON_WAIVABLE)


def suite_jobs(suite, workflow="CI"):
    """The check runs one workflow's run reports, job names and all."""
    names = CI_JOBS if workflow == "CI" else SECURITY_JOBS
    return [job(name, suite) for name in names]


def fail_job(api, suite, name):
    """Make one job of one run fail, the way a red job reports itself.

    A suite job's failure also publishes the artifact that job would have left under its
    own run: the waiver path reads it to ask which suites failed, and an artifact left
    green would make every waiver refuse for having nothing to waive.
    """
    from release_suites import KINDS
    for entry in api.checks:
        if entry["check_suite"]["id"] == suite and entry["name"] == name:
            entry.update(conclusion="failure")
            if name in KINDS:
                kind = KINDS[name]
                run = next((r for r in api.runs if r.get("check_suite_id") == suite), {})
                write_evidence(kind, failed=[DEFAULT_FAILURE[kind]], attempt=run.get("run_attempt", 1),
                               run=run.get("id", CI_RUN), store=api.store)
            return
    raise AssertionError(f"no job {name!r} in suite {suite}")


def green_api(**kw):
    return FakeAPI(runs=[wf_run("CI", run_id=11, suite=110), wf_run("Security", run_id=12, suite=120)],
                   checks=suite_jobs(110) + suite_jobs(120, "Security"), **kw)


def verdict(api, extra=()) -> tuple[int, str, str]:
    """main() with the API handed in: the contract the workflow step relies on.

    Returns the exit status, what the log saw and what the gate wrote to the job
    summary, which is written to a file of the check's own so that nothing this suite
    invents can reach the summary of the CI run that runs it.
    """
    out = io.StringIO()
    summary = TMP / f"summary-{next(SUMMARY_IDS)}"
    argv = ["--repo", REPO, "--sha", SHA, "--known-failures", "", "--wait-minutes", "0", *extra]
    with redirect_stdout(out), private_summary(summary):
        use_world(api)
        code = gate_mod.main(argv, fetch=api)
    return code, out.getvalue(), summary.read_text() if summary.exists() else ""


class ApiHandler(BaseHTTPRequestHandler):
    """The three endpoints over real HTTP.

    `throttle` makes the first that-many reads answer the way GitHub answers a rate
    limit - a 403 with `Retry-After` and `x-ratelimit-remaining: 0` - because the
    gate's whole reading of a 403 turns on headers it cannot invent.
    """

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's name
        # Recorded, not asserted here: a check that the gate really puts the
        # runner's token on the wire reads `server.auth` (review round 5).
        self.server.auth.append(self.headers.get("Authorization", ""))
        url = urlparse(self.path)
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        headers: dict[str, str] = {"Content-Type": "application/json"}
        status = 200
        if self.server.throttle and self.server.throttled < self.server.throttle:
            self.server.throttled += 1
            status = self.server.throttle_status
            headers.update({"Retry-After": str(self.server.throttle_after),
                            "x-ratelimit-remaining": "0",
                            "x-ratelimit-reset": str(int(time.time())
                                                     + self.server.throttle_after)})
            payload = json.dumps({"message": "You have exceeded a secondary rate limit"})
        else:
            try:
                body = self.server.routes(url.path, params)
                payload = json.dumps(body)
            except gate_mod.ApiError as exc:  # a broken read answers like GitHub
                status, payload = 502, json.dumps({"message": str(exc)})
        raw = payload.encode()
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class RedirectHandler(BaseHTTPRequestHandler):
    """Answers one request with a redirect, to prove the gate re-checks the hop.

    `served` counts the requests it answered, so a test can prove the gate asked
    once and never went to the host the redirect names, instead of inferring it
    from the refusal text.
    """

    served = 0
    # Where the one request is redirected. The default is the case the original
    # check pinned - a downgrade to plain http on another host - and a test that
    # needs a different hop (an https host the token was not checked for) sets
    # this and restores it (review round 5).
    location = "http://example.invalid/stolen"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's name
        RedirectHandler.served += 1
        self.send_response(302)
        self.send_header("Location", RedirectHandler.location)
        self.send_header("Content-Length", "0")
        self.end_headers()


class RudeHandler(BaseHTTPRequestHandler):
    """Starts a response and hangs up mid-body, like an API or intermediary dropping.

    The failure this produces is an `http.client.IncompleteRead` (or a
    `RemoteDisconnected`), and neither is a `URLError`: urllib only wraps the
    request half of the exchange, `h.getresponse()` and the body read sit
    outside its guard (review round 13). A gate that catches only `URLError`
    leaks this as a bare exception; the kit's suites pin that it lands in the
    retried transport path instead.
    """

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's name
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "500")   # more than the body written
        self.end_headers()
        self.wfile.write(b'{"workflow_runs": [')    # a body cut short mid-object
        try:
            self.wfile.flush()
        except OSError:
            pass
        self.close_connection = True


def serve(api, throttle=0, throttle_status=403, throttle_after=1,
          handler=ApiHandler) -> tuple[ThreadingHTTPServer, str]:
    """Serve `api` on a loopback port and hand back the server and its API root."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.auth = []
    server.routes = lambda path, params: api(path, params)
    server.throttle, server.throttled = throttle, 0
    server.throttle_status, server.throttle_after = throttle_status, throttle_after
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def gate_command(api_base, extra=()) -> list[str]:
    return [sys.executable, str(ROOT / "scripts" / "release_ci_gate.py"),
            "--repo", REPO, "--sha", SHA, "--api-base", api_base,
            "--known-failures", "", "--wait-minutes", "0", "--interval-seconds", "0", *extra]


def cli(api, extra=(), env=None, bare=False, cwd=None, api_env=False,
        known_failures=True) -> tuple[int, str, str]:
    """Run the real script as a command against a local stand-in for the GitHub API.

    Returns the exit status, what the job log saw, and what the run wrote to the
    job summary file the Actions runner would have set. `bare` leaves out the
    wait and interval flags, so a test can see what the environment alone decides.
    `cwd` runs the command from another working directory, so a test can pin that
    the gate's own workflow lookup is resolved from the script, not the cwd
    (review round 8). `api_env` leaves out `--api-base` and sets
    `GITHUB_API_URL` to the stand-in instead, so a test can pin that the
    environment default is read - the input that decides where the runner's
    credential is sent (review round 12). `known_failures=False` leaves the
    `--known-failures` flag out as well, so a check can pin that the
    `RELEASE_KNOWN_FAILURES` environment default reaches the waiver reader
    (review round 13); the ambient knobs are scrubbed at import, so what a
    check sets here is what the command reads.
    """
    server, api_base = serve(api)
    summary = TMP / f"summary-{next(SUMMARY_IDS)}"
    use_world(api)
    base = [] if api_env else ["--api-base", api_base]
    kf = [] if not known_failures else ["--known-failures", ""]
    cmd = ([sys.executable, str(ROOT / "scripts" / "release_ci_gate.py"),
            "--repo", REPO, "--sha", SHA, *base, *kf, *extra] if bare else
           [sys.executable, str(ROOT / "scripts" / "release_ci_gate.py"),
            "--repo", REPO, "--sha", SHA, *base, *kf,
            "--wait-minutes", "0", "--interval-seconds", "0", *extra])
    try:
        # The token is pinned empty before the caller's env is merged: the gate
        # reads GITHUB_TOKEN/GH_TOKEN from the environment, and a machine with a
        # real `gh` token exported would otherwise send it, as
        # `Authorization: Bearer ...`, to the loopback stand-in over plain http -
        # with `ApiHandler` recording every header it receives into a check
        # detail one env-ordering edit away from putting a live credential in a
        # CI log (review round 9). The checks that deliberately put a credential
        # on the wire pass one through `env=`, which overrides this pin.
        proc = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd,
                              env={**os.environ, "GITHUB_TOKEN": "", "GH_TOKEN": "",
                                   "GITHUB_ACTIONS": "true",
                                   "GITHUB_STEP_SUMMARY": str(summary),
                                   **({"GITHUB_API_URL": api_base} if api_env else {}),
                                   **(env or {})})
    finally:
        server.shutdown()
        server.server_close()
    text = summary.read_text() if summary.exists() else ""
    return proc.returncode, proc.stdout + proc.stderr, text
