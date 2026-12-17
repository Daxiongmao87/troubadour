"""Bind suite waivers to a completed CI attempt and its evidence (#505)."""
import json
from pathlib import Path
import subprocess
import tempfile

from ci_gate import suite_names
from release_gate_api import md_escape, paged

KINDS = {"tests (no browser)": "fast", "tests (browser)": "browser"}
STEPS = {"fast": "Run the suites that need no browser",
         "browser": "Run the browser suites (pixel and journey checks)"}
ROLLUPS = {"CI ok": "Every job passed", "CI no new failures": "No failure that main does not have"}


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("ambiguous duplicate evidence field")
    return fields


MAX_ATTEMPTS = 2  # ci.yml sets RETRIES: "1", so run_all appends at most one retry


def _attempt(name, item, index):
    """One attempt, accepted only in a shape `run_all.attempt_result` can write.

    `status` is read with `.get` on purpose: an attempt carrying every counter but no status
    is as foreign to the runner as one missing a counter, and the gate has to say so in the
    suite's own name. Indexing it here raised KeyError, which the gate reports as a defect of
    its own inputs (exit 2, "no re-run fixes this") instead of a refusal naming the suite -
    sending the operator to the gate while the artifact stayed unexplained (#61, both
    reviewers).
    """
    if not isinstance(item, dict) or any(type(item.get(k)) is not int or item[k] < 0
                                         for k in ("pass", "fail", "skip", "rc")):
        raise ValueError(f"{name}: invalid or timed-out attempt {index}")
    if item["rc"] not in (0, 1):
        raise ValueError(f"{name}: abnormal exit on attempt {index}")
    status = item.get("status")
    if status == "fail" and item["fail"]:
        return
    if status == "pass" and not item["fail"] and item["pass"] and item["rc"] == 0:
        return
    raise ValueError(f"{name}: incomplete or inconsistent attempt {index}")


def _history(name, row):
    """One suite's attempts, accepted only in a history the runner could publish (#61).

    Three facts about `run_all.py` decide this, and the gate has to hold them because the
    artifact is the only record of what ran. A retry is entered only on a nonzero exit
    (line 279), so a first attempt that exited 0 is the only attempt there will ever be -
    which is what makes a pass anywhere but last, and any second attempt behind an exit-0
    first, evidence that did not come from the runner. `RETRIES: "1"` in ci.yml bounds the
    list to two. And `suite_evidence` derives the row's final status from the last attempt,
    so a row whose status disagrees with its own attempts is not the runner's summary.

    A history outside that grammar raises on both paths rather than becoming a suite to
    weigh or to waive: an allowance attached to evidence that cannot exist excuses nothing
    real, and a green job carrying it has told us nothing about the suite.
    """
    attempts = row.get("attempts") if isinstance(row, dict) else None
    if not isinstance(attempts, list) or not attempts:
        raise ValueError(f"{name}: missing attempts")
    if len(attempts) > MAX_ATTEMPTS:
        raise ValueError(f"{name}: {len(attempts)} attempts, ci.yml retries once")
    for index, item in enumerate(attempts, start=1):
        _attempt(name, item, index)
    for index, item in enumerate(attempts[:-1], start=1):
        if not item["rc"]:
            raise ValueError(f"{name}: retried after exit 0 on attempt {index}")
    final = ("flaky" if len(attempts) > 1 and attempts[-1]["status"] == "pass"
             else attempts[-1]["status"])
    if row.get("status") != final:
        raise ValueError(f"{name}: inconsistent final status")
    return attempts


def failed_suites(report, sha, kind):
    """Reject gaps and infrastructure failures before considering any waiver."""
    if not isinstance(report, dict) or report.get("sha") != sha or report.get("kind") != kind:
        raise ValueError("wrong suite evidence commit or kind")
    rows = report.get("suites")
    if not isinstance(rows, dict) or set(rows) != set(suite_names(kind)):
        raise ValueError("suite inventory differs from checkout")
    failed = set()
    for name, row in rows.items():
        attempts = _history(name, row)
        for index, item in enumerate(attempts, start=1):
            if item["skip"]:
                raise ValueError(f"{name}: skipped or abnormal exit on attempt {index}")
        if any(item["status"] == "fail" for item in attempts):
            failed.add(name)
    return failed


def _job_attempt(fetch, repo, sha, run, check, conclusion):
    """The run's one job named `check`, and the attempt number it ran on (#61).

    The artifact's attempt number belongs to the job that uploaded it, not to the
    run: `gh run rerun --failed` re-runs some jobs and leaves the rest as they
    were, so a run-level attempt asks for a file the untouched job never uploaded
    and reads instead whatever happened to be published under that name - which is
    the silent substitution the failed path must not make either.
    """
    run_id, attempt = run.get("id"), run.get("run_attempt")
    if any(type(v) is not int or v < 1 for v in (run_id, attempt)):
        raise ValueError("missing CI run or attempt")
    label = "failed" if conclusion == "failure" else "successful"
    jobs = [j for j in paged(
        fetch, f"/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs", {}, key="jobs")
        if j.get("name") == check]
    if (len(jobs) != 1 or jobs[0].get("head_sha") != sha
            or jobs[0].get("conclusion") != conclusion):
        raise ValueError(f"missing or ambiguous {label} CI job")
    own = jobs[0].get("run_attempt")
    if type(own) is not int or own < 1:
        raise ValueError(f"the {label} CI job reports no run attempt")
    return run_id, jobs[0], own


def _download(run_id, repo, kind, sha, attempt):
    """One job attempt's own evidence, and nothing that stands in for it."""
    artifact = f"evidence-{kind}-{sha}-{attempt}"
    with tempfile.TemporaryDirectory() as folder:
        result = subprocess.run(["gh", "run", "download", str(run_id), "--repo", repo,
                                 "--name", artifact, "--dir", folder], capture_output=True)
        if result.returncode:
            raise ValueError(f"could not download {artifact}")
        return json.loads((Path(folder) / "evidence.json").read_bytes(),
                          object_pairs_hook=unique_fields)


def _green_row(name, row):
    """One suite of a green job's evidence: what the runner's own history says it did.

    Reading only the attempt a rule is about is how a green job keeps a suite - a row can
    end in a failure or skip on its second attempt, and a rule that looks at attempt one
    alone publishes it (#61, review rounds bd4154 and codex). So the history is validated
    first, by `_history`, the same function the waiver path uses, and only then classified.
    A skip is what the two paths still read differently: the waiver path refuses it, because
    a skip explains no failure, while here it is one named suite's problem so the
    known-failures file can carry it.

    Two ways a row can be wrong, and they are not alike. A history that does not end in a
    pass raises: `run_all.py` exits nonzero on any failed check or any nonzero suite exit, so
    a job that concluded success cannot have contained a suite that ended in failure, and an
    entry cannot promise to fix a failure its own job reports never happened (bd4154, #61).
    What is left is what a green job really can hold - a skipped check, or a suite that needed
    the one retry - named per suite so the file can carry it, which is the one way this
    differs from `failed_suites`. A skip stays a problem here and a refusal there, because a
    skip explains no failure.

    Returns the suite's problem, or None when its single attempt passed first time.
    """
    attempts = _history(name, row)
    if attempts[-1]["status"] != "pass":
        raise ValueError(f"{name}: ended in failure inside a job that concluded success")
    skipped = sum(item["skip"] for item in attempts)
    if skipped:
        return f"skipped {skipped} check(s)"
    return "passed only on a retry" if len(attempts) > 1 else None


def green_problems(fetch, repo, sha, run, check):
    """Ask a job that concluded success what its suites actually did (#61).

    Returns `{suite: reason}` for the two things a green job can genuinely hold - a check the
    runner skipped, and a suite that needed the retry `RETRIES: "1"` allows - and raises on
    everything else: a history that does not end in a pass, another commit, another kind, an
    inventory that is not the one this checkout runs, or a job whose own attempt published
    nothing. A raise rather than a problem for all of those, because a known-failures entry
    excuses a suite's behaviour, and none of it is behaviour the runner can produce inside a
    job that reported success.

    A problem, on the other hand, names one suite, and the file can carry it the way it
    carries any other - which is the one way in which this differs from `failed_suites`.
    """
    kind = KINDS[check]
    run_id, _job, attempt = _job_attempt(fetch, repo, sha, run, check, "success")
    report = _download(run_id, repo, kind, sha, attempt)
    if not isinstance(report, dict) or report.get("sha") != sha or report.get("kind") != kind:
        raise ValueError("wrong suite evidence commit or kind")
    rows = report.get("suites")
    if not isinstance(rows, dict) or set(rows) != set(suite_names(kind)):
        raise ValueError("suite inventory differs from checkout")
    problems = {}
    for name, row in rows.items():
        problem = _green_row(name, row)
        if problem:
            problems[name] = problem
    return problems


def verify(fetch, repo, sha, run, check, entry):
    """A failed setup, upload or unrelated step cannot ride on a suite waiver."""
    run_id, job, attempt = _job_attempt(fetch, repo, sha, run, check, "failure")
    kind = KINDS.get(check)
    expected = STEPS[kind] if entry else ROLLUPS[check]
    steps = job.get("steps") or []
    if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
        raise ValueError("invalid CI step evidence")
    failed_steps = [s for s in steps if s.get("conclusion") not in ("success", "skipped")]
    if len(failed_steps) != 1 or failed_steps[0].get("name") != expected:
        raise ValueError("failure outside the expected CI step")
    if failed_steps[0].get("conclusion") != "failure":
        raise ValueError("CI step did not report failure")
    if check == "CI no new failures":
        validation = [s["conclusion"] for s in steps if s.get("name") == "Validate reports and check Bandit"]
        if validation != ["success"]:
            raise ValueError("missing successful report and Bandit validation")
    if entry is None:
        return
    report = _download(run_id, repo, kind, sha, attempt)
    failed = failed_suites(report, sha, kind)
    if not any(row["status"] == "fail" for row in report["suites"].values()):
        raise ValueError("no final suite failure explains the job")
    if not failed or failed != set(entry["suites"]):
        raise ValueError("failed suites differ from waiver: " + ", ".join(sorted(failed)))


def notes(entries):
    if not entries:
        return ""
    lines = ["", "### Accepted test failures", ""]
    for entry in entries:
        suites = ", ".join(f"`{name}`" for name in entry["suites"])
        lines.append(f"- {suites} ({entry['issue']}, through {entry['expires']}) "
                     + md_escape(entry["reason"]))
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    from release_gate_list import load_allowances
    entries, errors = load_allowances(".github/release-known-failures.json")
    if errors:
        raise SystemExit("Invalid suite waivers")
    print(notes(entries), end="")
