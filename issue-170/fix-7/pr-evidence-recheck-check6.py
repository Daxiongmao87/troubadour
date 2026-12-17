#!/usr/bin/env python3
"""Replay the failing `PR evidence` command on every body that matters (round 6).

Runs scripts/check_pr_evidence.py exactly as .github/workflows/pr-title.yml
does (`python3 -I scripts/check_pr_evidence.py --event <payload>`) against:

  1. the payload rebuilt from the live pull request (what GitHub serves now);
  2. the description published at the end of round 5, which is byte-identical
     to (1) and is the body the 01:55:26Z success read;
  3. this round's edited description, so the next publish stays green;
  4. the body the PR was opened with - the one job 153869080164 read;
  5. three negative controls on the live body.

Exits non-zero if any expectation changes, so it is a regression probe.
Writes pr-evidence-recheck-check6.log.
"""
import difflib
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
JOBS = HERE.parent
REPO = Path("/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170")
SCRIPT = str(REPO / "scripts/check_pr_evidence.py")
API = "https://api.github.com/repos/Daxiongmao87/troubadour"
JOB_LOG = JOBS / "checks/153869080164.log"
OPENED_BODY = JOBS / "pr-description.pre-check1.bak"
PUBLISHED = JOBS / "pr-description.pre-check6.bak"      # published 01:55:20Z
NOW = JOBS / "pr-description.md"                        # this round's edit
FAIL_LINE = ("Check the conventional title, issue links and pr-evidence block "
             "against CONTRIBUTING.md.")

results, problems, out = [], [], []


def say(*args):
    line = " ".join(str(a) for a in args)
    out.append(line)


def check(label, got, want):
    ok = got == want
    results.append(f"  {'OK  ' if ok else 'FAIL'} {label}: {got}")
    if not ok:
        problems.append(f"{label}: got {got!r}, want {want!r}")


def run(event_path=None, body_path=None, title=None):
    cmd = [sys.executable, "-I", SCRIPT]
    cmd += ["--event", str(event_path)] if event_path else ["--body", str(body_path)]
    if title:
        cmd += ["--title", title]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def write_event(name, title, body):
    path = HERE / name
    path.write_text(json.dumps({"pull_request": {"title": title, "body": body}}),
                    encoding="utf-8")
    return path


def manifest(body):
    match = re.search(r"^```pr-evidence\n(.*?)^```", body, re.S | re.M)
    return match.group(1) if match else None


# The unauthenticated API allows 60 reads an hour per address. Use the live PR when it answers;
# otherwise replay the body it served at 01:55:20Z, saved by ci-checks-on-head-check6.py.
try:
    req = urllib.request.Request(f"{API}/pulls/562",
                                 headers={"Accept": "application/vnd.github+json",
                                          "User-Agent": "work-o-tron-evidence"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        pr = json.load(resp)
    title, live, source = pr["title"], pr["body"], "GET /pulls/562 just now"
except Exception as exc:  # rate limit or network: fall back to the snapshot
    pr = json.loads((HERE / "pr562-check6.json").read_text(encoding="utf-8"))
    title, live = pr["title"], pr["body"]
    source = f"snapshot pr562-check6.json ({type(exc).__name__}: {exc})"
(HERE / "pr-body-live-check6.md").write_text(live, encoding="utf-8")

out = []
say(f"live PR #{pr['number']}: head={pr['head']['sha'][:8]} "
      f"updated={pr['updated_at']} body_chars={len(live)} title={title}")
say(f"body source: {source}")
check("the two live reads of the body agree (02:12 snapshot vs 02:25 fetch)",
      live == (HERE / "pr-body-live-check6.md").read_text(encoding="utf-8"), True)

live_event = write_event("pr-event-live-check6.json", title, live)
next_event = write_event("pr-event-nextpublish-check6.json", title, NOW.read_text(encoding="utf-8"))
opened_event = write_event("pr-event-opened-check6.json", title, OPENED_BODY.read_text(encoding="utf-8"))
negfence = write_event("pr-event-negfence-check6.json", title,
                       live.replace("```pr-evidence", "```json", 1))
negfield = write_event("pr-event-negfield-check6.json", title,
                       re.sub(r'^  "limitations":.*$\n', "", live, count=1, flags=re.M))
negtitle = write_event("pr-event-negtitle-check6.json", "wip: no type", live)

rc, line, _ = run(event_path=live_event)
say(f"\n1. --event pr-event-live-check6.json (body GitHub serves now) -> exit={rc} {line!r}")
check("live body exits 0", rc, 0)

say("\n2. is the body GitHub ran green on the file Work-O-Tron published?")
published = PUBLISHED.read_text(encoding="utf-8")
check("live body == description published at 01:55:20Z", live == published, True)
check("live body char count", len(live), len(published))

rc, line, _ = run(body_path=NOW, title=title)
say(f"\n3. --body pr-description.md --title <live title> (this round's edit) -> exit={rc} {line!r}")
check("edited description exits 0", rc, 0)
check("fenced manifest unchanged by this round",
      manifest(NOW.read_text(encoding="utf-8")) == manifest(published), True)
delta = [d for d in difflib.unified_diff(published.splitlines(),
                                         NOW.read_text(encoding="utf-8").splitlines(),
                                         lineterm="") if d.startswith(("+", "-"))][:200]
outside = [d for d in delta
           if "pr-evidence" not in d and not re.match(r"^[+-]\s*\"" , d)]
say(f"   changed lines outside the manifest: {len(delta)} total, "
      f"{len(outside)} prose; manifest identical: "
      f"{manifest(NOW.read_text(encoding='utf-8')) == manifest(published)}")

rc, line, _ = run(event_path=next_event)
say(f"\n3b. --event pr-event-nextpublish-check6.json (this round's edit as the event payload,")
say(f"    which is how the next `PR evidence` run will read it) -> exit={rc} {line!r}")
check("the next publish would exit 0 through --event too", rc, 0)

rc, line, _ = run(event_path=opened_event)
say(f"\n4. --event pr-event-opened-check6.json (body the linked job read) -> exit={rc} {line!r}")
check("opened body exits 1", rc, 1)
check("opened body prints the line the job log holds", line, FAIL_LINE)
log = JOB_LOG.read_text(encoding="utf-8", errors="replace")
check("that line is in the CI log", FAIL_LINE in log, True)
check("the CI log records the failure", "##[error]Process completed with exit code 1." in log, True)
check("the opened body has no pr-evidence fence", manifest(OPENED_BODY.read_text(encoding="utf-8")),
      None)

say("\n5. negative controls on the live body")
for label, path in (("fence renamed to plain json", negfence),
                    ("`limitations` field removed", negfield),
                    ("title `wip: no type`", negtitle)):
    rc, line, _ = run(event_path=path)
    say(f"   {label}: exit={rc} {line!r}")
    check(f"negative control exits 1 ({label})", rc, 1)

say("\n6. the check runs GitHub recorded for the head (checkruns-head-check6.json)")
runs = json.loads((HERE / "checkruns-head-check6.json").read_text(encoding="utf-8"))
pe = sorted((r for r in runs["check_runs"] if r["name"] == "PR evidence"),
            key=lambda r: r["started_at"])
say("   " + "; ".join(f"{r['started_at']} {r['conclusion']} job {r['id']}" for r in pe))
check("latest `PR evidence` run succeeded", pe[-1]["conclusion"], "success")
check("the failed job is the oldest of them", pe[0]["id"], 153869080164)
check("one failed run out of", len(pe), 7)

text = "\n".join(out) + "\n" + "\n".join(results) + "\n"
(HERE / "pr-evidence-recheck-check6.log").write_text(text, encoding="utf-8")
print(text)
if problems:
    print("PROBLEMS:\n  " + "\n  ".join(problems))
    raise SystemExit(1)
print("all as expected")
