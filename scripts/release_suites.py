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


def failed_suites(report, sha, kind):
    """Reject gaps and infrastructure failures before considering any waiver."""
    if not isinstance(report, dict) or report.get("sha") != sha or report.get("kind") != kind:
        raise ValueError("wrong suite evidence commit or kind")
    rows = report.get("suites")
    if not isinstance(rows, dict) or set(rows) != set(suite_names(kind)):
        raise ValueError("suite inventory differs from checkout")
    failed = set()
    for name, row in rows.items():
        attempts = row.get("attempts") if isinstance(row, dict) else None
        if not isinstance(attempts, list) or not attempts:
            raise ValueError(f"{name}: missing attempts")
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


def verify(fetch, repo, sha, run, check, entry):
    """A failed setup, upload or unrelated step cannot ride on a suite waiver."""
    run_id, attempt = run.get("id"), run.get("run_attempt")
    if any(type(v) is not int or v < 1 for v in (run_id, attempt)):
        raise ValueError("missing CI run or attempt")
    kind = KINDS.get(check)
    expected = STEPS[kind] if entry else ROLLUPS[check]
    path = f"/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs"
    jobs = [j for j in paged(fetch, path, {}, key="jobs") if j.get("name") == check]
    if (len(jobs) != 1 or jobs[0].get("head_sha") != sha
            or jobs[0].get("conclusion") != "failure"):
        raise ValueError("missing or ambiguous failed CI job")
    steps = jobs[0].get("steps") or []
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
    with tempfile.TemporaryDirectory() as folder:
        artifact = f"evidence-{kind}-{sha}-{attempt}"
        result = subprocess.run(["gh", "run", "download", str(run_id), "--repo", repo,
                                 "--name", artifact, "--dir", folder], capture_output=True)
        if result.returncode:
            raise ValueError(f"could not download {artifact}")
        report = json.loads((Path(folder) / "evidence.json").read_bytes(), object_pairs_hook=unique_fields)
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
