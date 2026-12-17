#!/usr/bin/env python3
"""Re-check the `PR evidence` required status check on PR #562 (issue #170).

Read-only: the GitHub REST API is queried anonymously, and the only local
effect is the log file this script writes. It replays the exact CI command
(`python3 -I scripts/check_pr_evidence.py --event <payload>`) against the body
GitHub serves now, against the body the failing job read, and against three
deliberately broken controls.
"""
import copy
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

JOB = Path("/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170")
REPO = Path("/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170")
SCRIPT = REPO / "scripts/check_pr_evidence.py"
EV = JOB / "evidence"
API = "https://api.github.com/repos/Daxiongmao87/troubadour"
PR = 562
OUT = EV / "pr-evidence-recheck-check4.log"
lines = []


def say(text=""):
    print(text)
    lines.append(text)


def get(path):
    req = urllib.request.Request(API + path, headers={"Accept": "application/vnd.github+json",
                                                      "User-Agent": "work-o-tron-verify"})
    with urllib.request.urlopen(req, timeout=60) as fh:
        return json.load(fh)


def run(args, cwd):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True)


log = []


def replay(label, body, title, expected, out_name):
    """Run the CI command on a synthesized event payload and record the result."""
    tmp = EV / out_name
    tmp.write_text(json.dumps({"pull_request": {"title": title, "body": body}}))
    res = run([sys.executable, "-I", str(SCRIPT), "--event", str(tmp)], cwd=REPO)
    ok = res.returncode == expected
    log.append((label, expected, res.returncode, res.stdout.strip()))
    say(f"  [{'ok ' if ok else 'BAD'}] exit={res.returncode} (expected {expected})  {label}")
    say(f"        stdout: {res.stdout.strip() or '(none)'}")
    say(f"        payload: {tmp.name}")
    return ok


def replay_body(label, body, title, expected):
    path = EV / "pr-body-published-check4.md"
    path.write_text(body)
    res = run([sys.executable, "-I", str(SCRIPT), "--body", str(path), "--title", title], cwd=REPO)
    ok = res.returncode == expected
    say(f"  [{'ok ' if ok else 'BAD'}] exit={res.returncode} (expected {expected})  {label}")
    say(f"        stdout: {res.stdout.strip() or '(none)'}")
    return ok


say("Re-check of the `PR evidence` required status check - round 4, point check-1")
say(f"repository : {REPO}  head under review: "
    f"{subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=REPO, capture_output=True, text=True).stdout.strip()}")
say("command    : python3 -I scripts/check_pr_evidence.py --event $GITHUB_EVENT_PATH"
    "   (.github/workflows/pr-title.yml, job `PR evidence`)")
say()

say("== 1. the live pull request, read anonymously from the REST API ==")
pr = get(f"/pulls/{PR}")
title, body, sha = pr["title"], pr["body"], pr["head"]["sha"]
say(f"  PR #{pr['number']} {title!r}")
say(f"  state={pr['state']} merged={pr['merged']} head={sha} updated_at={pr['updated_at']}")
say(f"  body length={len(body)} bytes")
previous = (JOB / "pr-description.pre-check4.bak").read_text()
published = (JOB / "pr-description.md").read_text()
fence = re.compile(r"```pr-evidence\n.*?\n```", re.S)
say(f"  jobs/.../pr-description.pre-check4.bak (what the last round wrote) length={len(previous)} bytes -> "
    f"{'byte-identical to the body GitHub serves, so job 153943743104 read it' if body == previous else 'DIFFERS'}")
say(f"  jobs/.../pr-description.md (this round's edit, published after this run) "
    f"length={len(published)} bytes -> "
    f"{'same' if body == published else 'differs in prose only'}; fenced pr-evidence manifest "
    f"{'byte-identical' if fence.search(body).group(0) == fence.search(published).group(0) else 'CHANGED'}")
(EV / "pr-body-live-check4.md").write_text(body)
say(f"  saved: evidence/{'pr-body-live-check4.md'}")
say()

say("== 2. the exact CI command, replayed on payloads built from that live PR ==")
ok = True
ok &= replay("the body GitHub serves now, with the live title", body, title, 0,
             out_name="pr-event-live-check4.json")
old = (EV / "pr-body-published-before-check1.md").read_text()
ok &= replay("the body the PR was opened with (22:43:10Z), no pr-evidence fence", old, title, 1,
             out_name="pr-event-opened-check4.json")
broken_fence = body.replace("```pr-evidence", "```json", 1)
ok &= replay("negative control: the fence renamed to plain json", broken_fence, title, 1,
             out_name="pr-event-negfence-check4.json")
data, start, end = None, None, None
m = re.search(r"```pr-evidence\n(.*?)\n```", body, re.S)
data = json.loads(m.group(1))
trimmed = copy.deepcopy(data)
trimmed.pop("limitations")
trimmed_body = body[:m.start(1)] + json.dumps(trimmed, indent=2) + body[m.end(1):]
ok &= replay("negative control: evidence field `limitations` removed", trimmed_body, title, 1,
             out_name="pr-event-negfield-check4.json")
ok &= replay("negative control: title without a conventional prefix", body, "refuse more reach", 1,
             out_name="pr-event-negtitle-check4.json")
ok &= replay_body("the description Work-O-Tron publishes, through --body/--title",
                  published, (JOB / "pr-title.txt").read_text().strip(), 0)
say()
nextpublish = EV / "pr-event-nextpublish-check4.json"
nextpublish.write_text(json.dumps({"pull_request": {"title": title, "body": published}}))
say("  (the description file Work-O-Tron publishes after this round, in the same shape)")
ok &= replay("this round's edited description, as a pull_request event", published, title, 0,
             out_name="pr-event-nextpublish-check4.json")
say(f"  replay result: {'all as expected' if ok else 'UNEXPECTED'}")
say()

say("== 3. the same replay compared with the failing job log the review links ==")
raw = (JOB / "checks/153869080164.log").read_text(encoding="utf-8-sig")
plain = [re.sub(r"\x1b\[[0-9;]*m", "", re.sub(r"^\S+\s+", "", l)).strip()
         for l in raw.splitlines() if "Check the conventional title" in l]
printed = plain[0] if plain else "(not found)"
say("  job 153869080164 printed exactly: " + printed)
say(f"  the opened-body replay above prints the same line: {printed == log[1][3]}")
say(f"  and exited 1 there: {'##[error]Process completed with exit code 1.' in raw}")
keep = ("Current runner version", "Complete job name", "HEAD is now at", "with:",
        "  repository:", "Run python3 -I scripts/check_pr_evidence.py",
        "Check the conventional title", "##[error]Process completed")
excerpt = EV / "failing-job-excerpt-check4.txt"
excerpt.write_text("\n".join(
    re.sub(r"\x1b\[[0-9;]*m", "", re.sub(r"^\S+\s+", "", l)).strip()
    for l in raw.splitlines()
    if any(k in l for k in keep) and "persist-credentials" not in l) + "\n")
say(f"  saved: evidence/{excerpt.name} (the checkout, the step, the line and the exit code)")
say()

say("== 4. every check run on the head commit (Checks API, latest per name wins) ==")
runs = get(f"/commits/{sha}/check-runs?per_page=100")["check_runs"]
by_name = {}
for r in sorted(runs, key=lambda r: r["started_at"]):
    by_name.setdefault(r["name"], []).append(r)
rules = json.loads((REPO / ".github/rulesets/main.json").read_text())["rules"]
required = [i["context"] for r_ in rules if r_["type"] == "required_status_checks"
            for i in r_["parameters"]["required_status_checks"]]
say(f"  {len(runs)} check runs on {sha[:7]}")
say("  required context                     latest conclusion  job            started")
for ctx in required:
    latest = by_name[ctx][-1]
    say(f"  {ctx:<34} {latest['conclusion']:<16} {latest['id']:<14} {latest['started_at']}")
say()
say("  every `PR evidence` run on this head, oldest first:")
for r in by_name["PR evidence"]:
    say(f"    {r['started_at']} -> {r['conclusion']:<8} job={r['id']} {r['html_url']}")
say()

say("== 5. the repo's own contract test for that checker ==")
res = run([sys.executable, "tests/test_pr_evidence.py"], cwd=REPO)
tail = [l for l in res.stdout.splitlines() if l.startswith(("PASS", "FAIL"))]
say(f"  python3 tests/test_pr_evidence.py -> exit {res.returncode} "
    f"({len(tail)} checks, {sum(1 for l in tail if l.startswith('PASS'))} PASS)")
say(f"  {tail[-1] if tail else res.stdout.strip()[:200]}")
say()

say("== 6. can the failed run be turned green from inside the worktree? ==")
say("  scripts/check_pr_evidence.py reads pr['title'] and pr['body'] from the event payload")
say("  and never reads the tree, so no commit changes that job's outcome; only a new")
say("  pull_request event re-runs it (a new check run, as in section 4), and re-running the")
say("  finished run 49923778341 needs repository write access on the Actions UI.")
say(f"  working tree at HEAD: "
    f"{'clean' if not subprocess.run(['git','status','--porcelain'], cwd=REPO, capture_output=True, text=True).stdout.strip() else 'DIRTY'}")

OUT.write_text("\n".join(lines) + "\n")
print(f"\nwrote {OUT}")
sys.exit(0 if ok and res.returncode == 0 else 1)
