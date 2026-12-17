#!/usr/bin/env python3
"""Round 5 replay of the `PR evidence` CI job for PR #562 (point check-1).

Reads only:
  * the API snapshots in this folder (r5/pr562.json, r5/checkruns-head.json),
    fetched from api.github.com during this round;
  * the failing job's log in ../checks/153869080164.log;
  * the bodies this PR has had (pr-description.pre-check1.bak = the body the
    PR was opened with, pr-description.md = the body Work-O-Tron publishes);
  * .github/rulesets/main.json for the required contexts.

Runs the exact CI command (`python3 -I scripts/check_pr_evidence.py`) over each
body and prints what the check does today. Exits non-zero if any expectation
fails, so it doubles as a regression probe.
"""
import copy
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path("/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170")
JOB = Path("/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170")
CHECKER = ROOT / "scripts" / "check_pr_evidence.py"
TITLE = (JOB / "pr-title.txt").read_text(encoding="utf-8").strip()

problems = []
print(f"title under test: {TITLE!r}")


def run(*argv):
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), *argv],
                          capture_output=True, text=True, cwd=ROOT)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def expect(label, got, want):
    ok = got == want
    print(f"  [{'ok ' if ok else 'FAIL'}] {label}: {got!r} (expected {want!r})")
    if not ok:
        problems.append(label)


def payload(title, body):
    return {"pull_request": {"title": title, "body": body, "state": "open"}}


def check_body(label, path_or_text, title=TITLE, want=0):
    path = JOB / path_or_text if isinstance(path_or_text, str) else path_or_text
    text = Path(path).read_text(encoding="utf-8")
    event = HERE / f"pr-event-{label}-check5.json"
    event.write_text(json.dumps(payload(title, text)), encoding="utf-8")
    rc_event, out_event = run("--event", str(event))
    rc_body, out_body = run("--body", str(path), "--title", title)
    print(f"  {path.name} via --event -> exit={rc_event} {out_event}")
    print(f"  {path.name} via --body/--title -> exit={rc_body} {out_body}")
    expect(f"{label}: --event exit", rc_event, want)
    expect(f"{label}: --body exit", rc_body, want)
    return text


print("\n== 1. the live pull request (api.github.com/repos/Daxiongmao87/troubadour/pulls/562) ==")
pr = json.loads((HERE / "pr562-check5.json").read_text(encoding="utf-8"))
body_live = pr["body"]
head = pr["head"]["sha"]
print(f"  state={pr['state']} merged={pr['merged']} draft={pr['draft']} "
      f"title={pr['title']!r}")
print(f"  head={head} base={pr['base']['sha']} created={pr['created_at']} updated={pr['updated_at']}")
print(f"  mergeable={pr['mergeable']} mergeable_state={pr['mergeable_state']} "
      f"(a required context red on this head would read mergeable_state=blocked)")
live_file = HERE / "pr-body-live-check5.md"
live_file.write_text(body_live, encoding="utf-8")
local = (JOB / "pr-description.md").read_text(encoding="utf-8")
published = (JOB / "pr-description.pre-check5.bak").read_text(encoding="utf-8")
fence = re.compile(r"```pr-evidence\n(.*?)\n```", re.S)
print(f"  body {len(body_live)} chars; byte-identical to the description published at "
      f"01:19:01Z: {body_live == published}; to this round's edited pr-description.md: "
      f"{body_live == local}")
print(f"  ...and the two descriptions differ only outside the manifest, whose text is "
      f"identical: {fence.search(body_live).group(1) == fence.search(local).group(1)}")
expect("live title == jobs/.../pr-title.txt", pr["title"], TITLE)

print("\n== 2. every check run recorded on this head "
      "(api.github.com/repos/.../commits/<head>/check-runs) ==")
runs = json.loads((HERE / "checkruns-head-check5.json").read_text(encoding="utf-8"))["check_runs"]
print(f"  {len(runs)} check runs on {head[:7]}")
by_name = {}
for run_obj in sorted(runs, key=lambda r: r["started_at"]):
    by_name.setdefault(run_obj["name"], []).append(run_obj)
for name, items in sorted(by_name.items()):
    latest = items[-1]
    print(f"  {name}: {len(items)} run(s), latest {latest['started_at']} "
          f"{latest['conclusion']} (job {latest['id']})")
print("\n  required contexts in .github/rulesets/main.json:")
ruleset = json.loads((ROOT / ".github" / "rulesets" / "main.json").read_text(encoding="utf-8"))
required = [c["context"] for rule in ruleset["rules"]
            if rule["type"] == "required_status_checks"
            for c in rule["parameters"]["required_status_checks"]]
for context in required:
    items = by_name.get(context, [])
    latest = items[-1]["conclusion"] if items else "never ran"
    print(f"    {context}: latest run -> {latest}")
    if latest != "success":
        problems.append(f"required context {context} latest run {latest}")
print("\n  every run named 'PR evidence', oldest first:")
for run_obj in by_name["PR evidence"]:
    print(f"    {run_obj['started_at']} {run_obj['conclusion']:<8} job {run_obj['id']} "
          f"run {run_obj['details_url'].split('/actions/runs/')[1].split('/')[0]}")
red = [r for r in runs if r["conclusion"] not in ("success", "skipped")]
print(f"\n  non-success runs on this head: {len(red)}")
for run_obj in red:
    print(f"    {run_obj['name']} job {run_obj['id']} started {run_obj['started_at']} "
          f"{run_obj['conclusion']} {run_obj['details_url']}")
expect("only the 22:43Z 'PR evidence' run is non-success",
       [(r["name"], r["id"]) for r in red], [("PR evidence", 153869080164)])
expect("latest run of every check name is success",
       [n for n, i in by_name.items() if i[-1]["conclusion"] != "success"], [])

print("\n== 3. the CI command replayed on each body this PR has had ==")
print("  body GitHub serves now:")
check_body("live", live_file, want=0)
print("  body Work-O-Tron publishes after this round (jobs/.../pr-description.md):")
check_body("nextpublish", "pr-description.md", want=0)
print("  body the linked job read at 22:43:17Z (pr-description.pre-check1.bak, "
      "the body the PR was opened with):")
opened_text = check_body("opened", "pr-description.pre-check1.bak", want=1)
print(f"  ```pr-evidence fences in that body: {opened_text.count('```pr-evidence')}")

print("\n  negative controls on the live body (the pass must not be a hole):")
renamed = body_live.replace("```pr-evidence", "```json", 1)
(HERE / "pr-body-negfence-check5.md").write_text(renamed, encoding="utf-8")
print("  the fence renamed to plain ```json```:")
check_body("negfence", HERE / "pr-body-negfence-check5.md", want=1)

manifest = re.search(r"```pr-evidence\n(.*?)\n```", body_live, re.S).group(1)
data = json.loads(manifest)
stripped = copy.deepcopy(data)
stripped.pop("limitations")
nofield = body_live.replace(manifest, json.dumps(stripped, indent=2))
(HERE / "pr-body-negfield-check5.md").write_text(nofield, encoding="utf-8")
print("  one evidence field (`limitations`) removed:")
check_body("negfield", HERE / "pr-body-negfield-check5.md", want=1)

print("  a malformed title prefix:")
check_body("negtitle", live_file, title="refused: bad prefix", want=1)

print("\n== 4. the failing job's own log ==")
log = (JOB / "checks" / "153869080164.log").read_text(encoding="utf-8", errors="replace")
line = "Check the conventional title, issue links and pr-evidence block against CONTRIBUTING.md."
rc_opened, out_opened = run("--body", str(JOB / "pr-description.pre-check1.bak"), "--title", TITLE)
print(f"  the log contains that line: {line in log}")
print(f"  replay of the 22:43 body prints exactly that line: {out_opened == line}")
print(f"  the log contains '##[error]Process completed with exit code 1.': "
      f"{'##[error]Process completed with exit code 1.' in log}")
print(f"  the log's command line: "
      f"{[s.strip() for s in log.splitlines() if 'check_pr_evidence.py --event' in s][:1]}")
expect("log shows the opened-body line", line in log, True)
expect("replay matches the log line", out_opened == line, True)

print("\n== 5. verdict ==")
if problems:
    print(f"  UNEXPECTED: {problems}")
    raise SystemExit(1)
print("  all as expected: the check is green on head 8b7c17f (latest run per name,")
print("  mergeable_state=clean) and red only in the 22:43:17Z run of the body that")
print("  had no manifest, which GitHub keeps as that commit's history.")
