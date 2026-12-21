"""Quarantine issue filing, deduplication, recovery and expiry (app #528/#507)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "quarantine_issues.py"
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
SHA = "a" * 40
TODAY = datetime.now(timezone.utc).date()
EXPIRES = (TODAY + timedelta(days=14)).isoformat()
BOT = "github-actions[bot]"

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse
state = Path(os.environ["FAKE_GH_STATE"])
data = json.loads(state.read_text()) if state.exists() else {
    "issues": [], "next": 1, "calls": []}
args = sys.argv[1:]
data["calls"].append(args)

def save():
    state.write_text(json.dumps(data))

def find(number):
    return next(i for i in data["issues"] if i["number"] == number)

if args[:2] == ["api", "--paginate"]:
    path = args[2]
    creator = parse_qs(urlparse("http://x/" + path).query).get("creator", [""])[0]
    leak = os.environ.get("FAKE_GH_LEAK_UNTRUSTED") == "1"
    for issue in data["issues"]:
        if issue.get("pull_request"):
            continue
        if not leak and issue.get("author") != creator:
            continue
        print(json.dumps({k: issue.get(k) for k in
                          ("number", "title", "body", "state", "url", "author")}))
    save()
    sys.exit(0)
if args[:2] == ["issue", "create"]:
    number = data["next"]
    data["next"] += 1
    title = args[args.index("--title") + 1]
    body = args[args.index("--body") + 1]
    url = "https://github.com/o/app/issues/%d" % number
    data["issues"].append({"number": number, "title": title, "body": body,
                           "state": "OPEN", "url": url, "author": "github-actions[bot]"})
    save()
    print(url)
    sys.exit(0)
if args[:2] == ["issue", "edit"]:
    find(int(args[2]))["body"] = args[args.index("--body") + 1]
    save()
    sys.exit(0)
if args[:2] == ["issue", "reopen"]:
    find(int(args[2]))["state"] = "OPEN"
    save()
    sys.exit(0)
if args[:2] == ["issue", "close"]:
    issue = find(int(args[2]))
    issue["state"] = "CLOSED"
    issue["closed_comment"] = (args[args.index("--comment") + 1]
                               if "--comment" in args else "")
    save()
    sys.exit(0)
sys.exit("unexpected gh args: %r" % (args,))
'''


def suite(status: str, attempts: list[dict] | None = None) -> dict:
    first = {"rc": 1, "pass": 39, "fail": 1, "skip": 0, "status": "fail"}
    good = {"rc": 0, "pass": 40, "fail": 0, "skip": 0, "status": "pass"}
    if attempts is not None:
        return {"status": status, "attempts": attempts}
    return {"status": status, "attempts": [first, good] if status == "flaky" else [good]}


class Run:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.state = tmp / "gh-state.json"
        bin_dir = tmp / "bin"
        bin_dir.mkdir(exist_ok=True)
        gh = bin_dir / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
                        FAKE_GH_STATE=str(self.state))

    def evidence(self, kind: str, suites: dict, sha: str = SHA) -> tuple[Path, bytes]:
        data = {"sha": sha, "kind": kind, "suites": suites}
        raw = json.dumps(data, sort_keys=True).encode()
        path = self.tmp / f"evidence-{kind}-{hashlib.sha256(raw).hexdigest()[:10]}.json"
        path.write_bytes(raw)
        return path, raw

    def seed(self, issues: list[dict]) -> None:
        self.state.write_text(json.dumps({"issues": issues, "next": max(
            [i["number"] for i in issues] + [0]) + 1, "calls": []}))

    def gh_state(self) -> dict:
        return json.loads(self.state.read_text())

    def call(self, evidence: list[tuple[str, Path]], *extra: str,
             env_extra: dict | None = None):
        args = [sys.executable, str(SCRIPT), "--repo", "o/app", "--sha", SHA,
                "--run-id", "555", "--run-attempt", "2"]
        for kind, path in evidence:
            args += ["--evidence", f"{kind}={path}"]
        env = dict(self.env, **(env_extra or {}))
        return subprocess.run(args + list(extra), env=env, capture_output=True,
                              text=True, check=False)


def issue(number: int, kind: str, name: str, expires: str, state: str = "OPEN",
          author: str = BOT, body: str | None = None) -> dict:
    return {
        "number": number,
        "title": f"Quarantine flaky suite: {kind}/{name}",
        "body": body if body is not None else (
            f"<!-- quarantine-suite: {kind}/{name} -->\n"
            f"<!-- quarantine-expires: {expires} -->\nold evidence\n"),
        "state": state,
        "url": f"https://github.com/o/app/issues/{number}",
        "author": author,
    }


def mutations(state: dict) -> list:
    return [c for c in state["calls"] if c[0] == "issue"]


def main() -> int:
    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        results.append((name, bool(ok), str(detail)[:300]))

    with tempfile.TemporaryDirectory() as raw_tmp:
        tmp = Path(raw_tmp)
        r = Run(tmp)
        flaky_path, flaky_raw = r.evidence("fast", {"test_flaky.py": suite("flaky")})
        fast_pass, _ = r.evidence("fast", {"test_flaky.py": suite("pass")})
        browser_pass, _ = r.evidence("browser", {"test_other.py": suite("pass")})

        # 1. dry-run plans without writes and queries trusted creator paginated.
        r.seed([])
        result = r.call([("fast", flaky_path)])
        state = r.gh_state()
        calls = state["calls"]
        check("dry run plans a create, reads paginated creator filter, no mutation",
              result.returncode == 0 and "DRY-RUN CREATE fast/test_flaky.py" in result.stdout
              and len(calls) == 1 and calls[0][:2] == ["api", "--paginate"]
              and "creator=github-actions%5Bbot%5D" in calls[0][2]
              and not mutations(state),
              result.stdout + result.stderr)

        # 2. apply creates one issue with evidence and waiver-bounded expiry.
        r.seed([])
        result = r.call([("fast", flaky_path)], "--apply")
        state = r.gh_state()
        body = state["issues"][0]["body"] if state["issues"] else ""
        digest = hashlib.sha256(flaky_raw).hexdigest()
        check("apply creates one quarantine issue with evidence and 14-day UTC expiry",
              result.returncode == 0 and len(state["issues"]) == 1
              and "CREATED #1 fast/test_flaky.py" in result.stdout
              and "<!-- quarantine-suite: fast/test_flaky.py -->" in body
              and f"<!-- quarantine-expires: {EXPIRES} -->" in body
              and "Failure evidence: first attempt status=fail rc=1 pass=39 fail=1 skip=0" in body
              and "2 attempt(s), final status `flaky`" in body
              and f"evidence.json sha256 `{digest}`" in body
              and "https://github.com/o/app/actions/runs/555" in body
              and "#505" in body and "#58" not in body
              and "does not waive a release failure" in body,
              result.stdout + result.stderr + body[:500])

        # 3. duplicate report updates, never creates another issue.
        result = r.call([("fast", flaky_path)], "--apply")
        state = r.gh_state()
        creates = [c for c in state["calls"] if c[:2] == ["issue", "create"]]
        check("repeat flaky report updates existing issue without duplicate",
              result.returncode == 0 and len(state["issues"]) == 1
              and len(creates) == 1 and "UPDATED #1 fast/test_flaky.py" in result.stdout,
              result.stdout + result.stderr)

        # 4. one clean pass closes a stale open quarantine as recovered.
        r.seed([issue(4, "fast", "test_flaky.py", (TODAY + timedelta(days=5)).isoformat())])
        result = r.call([("fast", fast_pass), ("browser", browser_pass)], "--apply")
        state = r.gh_state()
        closed = state["issues"][0]
        check("clean pass closes stale quarantine as recovered",
              result.returncode == 0 and closed["state"] == "CLOSED"
              and "Recovered: fast/test_flaky.py passed cleanly" in closed["closed_comment"]
              and "CLOSED RECOVERED #4 fast/test_flaky.py" in result.stdout
              and not [c for c in state["calls"] if c[:2] in (["issue", "create"], ["issue", "edit"])],
              result.stdout + result.stderr + str(closed))

        # 5. expired open quarantine is refused without mutation.
        expired = (TODAY - timedelta(days=1)).isoformat()
        r.seed([issue(5, "fast", "test_flaky.py", expired)])
        before = json.loads(r.state.read_text())["issues"][0]["body"]
        result = r.call([("fast", flaky_path)], "--apply")
        state = r.gh_state()
        check("expired open quarantine is refused and not renewed or edited",
              result.returncode == 2 and "expired on" in result.stderr
              and len(state["calls"]) == 1 and not mutations(state)
              and state["issues"][0]["body"] == before,
              result.stdout + result.stderr)

        # 6. wrong commit evidence refused before any issue lookup.
        wrong_path, _ = r.evidence("fast", {"test_flaky.py": suite("flaky")}, sha="b" * 40)
        r.seed([])
        result = r.call([("fast", wrong_path)], "--apply")
        check("evidence for another commit is refused without gh calls",
              result.returncode == 2 and "not for commit" in result.stderr
              and r.state.read_text() == json.dumps({"issues": [], "next": 1, "calls": []}),
              result.stderr)

        # 7. expiry beyond waiver maximum or in the past is refused.
        r.seed([])
        too_far = (TODAY + timedelta(days=15)).isoformat()
        result = r.call([("fast", flaky_path)], "--apply", "--expires", too_far)
        past = r.call([("fast", flaky_path)], "--apply", "--expires", expired)
        check("expiry policy maximum and past dates are refused",
              result.returncode == 2 and "more than 14 days" in result.stderr
              and past.returncode == 2 and "expired on" in past.stderr
              and r.gh_state()["issues"] == [],
              result.stderr + past.stderr)

        # 8. closed prior issue is reopened and updated, not duplicated.
        r.seed([issue(7, "fast", "test_flaky.py", expired, state="CLOSED")])
        result = r.call([("fast", flaky_path)], "--apply")
        state = r.gh_state()
        row = state["issues"][0]
        check("closed prior issue is reopened with fresh 14-day expiry, no duplicate",
              result.returncode == 0 and len(state["issues"]) == 1
              and row["state"] == "OPEN" and row["number"] == 7
              and f"<!-- quarantine-expires: {EXPIRES} -->" in row["body"]
              and "REOPENED #7 fast/test_flaky.py" in result.stdout
              and not [c for c in state["calls"] if c[:2] == ["issue", "create"]],
              result.stdout + result.stderr)

        # 9. duplicate open issues collapse to the lowest number.
        valid = (TODAY + timedelta(days=3)).isoformat()
        r.seed([issue(9, "fast", "test_flaky.py", valid),
                issue(2, "fast", "test_flaky.py", valid)])
        result = r.call([("fast", flaky_path)], "--apply")
        state = r.gh_state()
        by_num = {i["number"]: i for i in state["issues"]}
        check("duplicate open quarantine issues collapse to lowest number",
              result.returncode == 0 and by_num[2]["state"] == "OPEN"
              and by_num[9]["state"] == "CLOSED"
              and "Duplicate of #2" in by_num[9]["closed_comment"]
              and "CLOSED DUPLICATE #9 fast/test_flaky.py" in result.stdout
              and not [c for c in state["calls"] if c[:2] == ["issue", "create"]],
              result.stdout + result.stderr)

        # 10. malformed evidence and suite names are refused before gh.
        bad = tmp / "bad.json"
        bad.write_text(json.dumps({"sha": SHA, "kind": "fast", "suites": {}}))
        r.seed([])
        result = r.call([("fast", bad)], "--apply")
        check("evidence with no suites is refused before gh",
              result.returncode == 2 and "has no suites" in result.stderr
              and r.gh_state()["calls"] == [], result.stderr)
        bad.write_text(json.dumps({"sha": SHA, "kind": "fast",
                                   "suites": {"bad name.py": suite("flaky")}}))
        result = r.call([("fast", bad)], "--apply")
        check("malformed suite name is refused before gh",
              result.returncode == 2 and "malformed suite entry" in result.stderr
              and r.gh_state()["calls"] == [], result.stderr)

        # 11. an open issue whose suite is absent from supplied evidence is untouched.
        r.seed([issue(11, "browser", "test_other.py", valid)])
        result = r.call([("fast", fast_pass)], "--apply")
        state = r.gh_state()
        check("valid open issue for evidence not supplied stays open and unchanged",
              result.returncode == 0 and state["issues"][0]["state"] == "OPEN"
              and len(state["calls"]) == 1 and not mutations(state),
              result.stdout + result.stderr)

        # 12. a pass with a skip is not a clean recovery and must not close.
        skip_pass, _ = r.evidence("fast", {"test_flaky.py": suite("pass", [
            {"rc": 0, "pass": 39, "fail": 0, "skip": 1, "status": "pass"}])})
        r.seed([issue(12, "fast", "test_flaky.py", valid)])
        result = r.call([("fast", skip_pass)], "--apply")
        state = r.gh_state()
        check("pass with a skip does not close an open quarantine as recovered",
              result.returncode == 0 and state["issues"][0]["state"] == "OPEN"
              and not mutations(state), result.stdout + result.stderr)

        # 13-15. malformed attempts are refused before gh.
        failed_rc, _ = r.evidence("fast", {"test_flaky.py": suite("pass", [
            {"rc": 1, "pass": 40, "fail": 0, "skip": 0, "status": "pass"}])})
        two_pass, _ = r.evidence("fast", {"test_flaky.py": suite("pass", [
            {"rc": 0, "pass": 40, "fail": 0, "skip": 0, "status": "pass"},
            {"rc": 0, "pass": 40, "fail": 0, "skip": 0, "status": "pass"}])})
        one_flaky, _ = r.evidence("fast", {"test_flaky.py": suite("flaky", [
            {"rc": 0, "pass": 40, "fail": 0, "skip": 0, "status": "pass"}])})
        for label, path in (("pass with failed rc", failed_rc),
                            ("two attempts marked pass", two_pass),
                            ("single attempt marked flaky", one_flaky)):
            r.seed([])
            result = r.call([("fast", path)], "--apply")
            check(f"malformed attempts refused before gh: {label}",
                  result.returncode == 2 and r.gh_state()["calls"] == [],
                  result.stderr)

        # 16. human-authored/untrusted issue with matching marker cannot hijack.
        human = issue(1, "fast", "test_flaky.py", expired, author="outsider")
        r.seed([human])
        result = r.call([("fast", flaky_path)], "--apply",
                        env_extra={"FAKE_GH_LEAK_UNTRUSTED": "1"})
        state = r.gh_state()
        by_num = {i["number"]: i for i in state["issues"]}
        check("untrusted human marker issue is ignored, untouched, cannot block or hijack",
              result.returncode == 0 and by_num[1]["state"] == "OPEN"
              and by_num[1]["body"] == human["body"]
              and by_num[2]["author"] == BOT and by_num[2]["state"] == "OPEN"
              and "CREATED #2 fast/test_flaky.py" in result.stdout
              and "DRY-RUN" not in result.stdout
              and not [c for c in state["calls"] if c[:2] in
                       (["issue", "edit"], ["issue", "close"], ["issue", "reopen"])],
              result.stdout + result.stderr + str(state["issues"])[:400])

        # 17. CI workflow activates issue writes for the quarantine job only and
        # cites public references only.
        workflow = WORKFLOW.read_text()
        script_text = SCRIPT.read_text()
        check("CI quarantine job files issues as github-actions[bot] with sole issues: write",
              "Quarantine flaky suites" in workflow
              and workflow.count("issues: write") == 1
              and "issues: read" not in workflow
              and '--trusted-author "github-actions[bot]"' in workflow
              and "--apply" in workflow and "scripts/quarantine_issues.py" in workflow
              and "READ-ONLY" not in workflow and "owner activation" not in workflow)
        check("script/workflow cite public issues, not Workboard-only IDs",
              "#505" in script_text and "#58" not in script_text
              and "#64" not in script_text and "#64" not in workflow
              and "#58" not in workflow)

    failed = 0
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f": {detail}"))
        failed += not ok
    print(f"TOTAL {len(results)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
