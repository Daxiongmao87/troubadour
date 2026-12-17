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


def _ci_attempts(name, row):
    """CI allows at most one retry, and run_all retries only nonzero exits."""
    attempts = row.get("attempts") if isinstance(row, dict) else None
    if not isinstance(attempts, list) or not attempts:
        raise ValueError(f"{name}: missing attempts")
    if len(attempts) > 2:
        raise ValueError(f"{name}: too many attempts")
    if len(attempts) == 2 and isinstance(attempts[0], dict) and attempts[0].get("rc") == 0:
        raise ValueError(f"{name}: retry after successful exit")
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
        attempts = _ci_attempts(name, row)
        for index, item in enumerate(attempts):
            if not isinstance(item, dict) or any(type(item.get(k)) is not int or item[k] < 0
                                                for k in ("pass", "fail", "skip", "rc")):
                raise ValueError(f"{name}: invalid or timed-out attempt")
            if item["skip"] or item["rc"] not in (0, 1):
                raise ValueError(f"{name}: skipped or abnormal exit")
            if item["fail"] and item.get("status") == "fail":
                failed.add(name)
            elif (not item["fail"] and item["pass"] and item["rc"] == 0
                  and item.get("status") == "pass" and index == len(attempts) - 1):
                pass
            else:
                raise ValueError(f"{name}: incomplete or inconsistent result")
        status = item["status"]
        if status == "pass" and len(attempts) > 1:
            status = "flaky"
        if row.get("status") != status:
            raise ValueError(f"{name}: inconsistent final status")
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
    """One suite of a green job's evidence: every attempt checked, then the first scored.

    Reading only the attempt a rule is about is how a green job keeps a suite. A row can
    end in a failure, skip on its second attempt, carry an attempt with no counters in it,
    or state a final status its own attempts do not support, and a rule that looks at
    attempt one alone publishes all four (#61, review round bd4154).

    `failed_suites` does check every attempt, but its policy is the waiver path's: it
    refuses a skip outright, and here a skip has to survive as one named suite's problem so
    the known-failures file can carry it. That difference is why these are two functions
    rather than one, and it is the only difference - the structural checks are the same.

    Returns the suite's problem, or None when its first attempt is a clean pass.
    """
    attempts = _ci_attempts(name, row)
    skipped = 0
    for index, item in enumerate(attempts, start=1):
        if not isinstance(item, dict) or any(type(item.get(k)) is not int or item[k] < 0
                                             for k in ("pass", "fail", "skip", "rc")):
            raise ValueError(f"{name}: invalid or timed-out attempt {index}")
        if item["rc"] not in (0, 1):
            raise ValueError(f"{name}: abnormal exit on attempt {index}")
        if not ((item.get("status") == "fail" and item["fail"])
                or (item.get("status") == "pass" and not item["fail"] and item["rc"] == 0)):
            raise ValueError(f"{name}: incomplete or inconsistent attempt {index}")
        if item["status"] == "pass" and not item["pass"]:
            raise ValueError(f"{name}: passed without checks")
        skipped += item["skip"]
        last = item
    final = "flaky" if last["status"] == "pass" and len(attempts) > 1 else last["status"]
    if row.get("status") != final:
        raise ValueError(f"{name}: inconsistent final status")
    first = attempts[0]
    if last["status"] != "pass":
        raise ValueError(f"{name}: green job ended in failure")
    if skipped:
        return f"skipped {skipped} check(s)"
    if first["fail"] or first["rc"] or first.get("status") != "pass":
        return "passed only on a retry" if len(attempts) > 1 else "did not pass"
    return "ran no checks" if not first["pass"] else None


def green_problems(fetch, repo, sha, run, check):
    """Ask a job that concluded success what its suites actually did (#61).

    Returns `{suite: reason}` for what a green job can hide - a check skipped, a suite
    that needed the retry `RETRIES: "1"` allows, a suite that did not pass, a suite that
    ran no checks - and raises when the evidence cannot answer at all: another commit,
    another kind, an inventory that is not the one this checkout runs, or a job whose own
    attempt published nothing. A raise rather than a problem, because there is then no
    suite name for a known-failures entry to speak to.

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
