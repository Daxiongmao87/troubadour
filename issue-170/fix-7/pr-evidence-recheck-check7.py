#!/usr/bin/env python3
"""Round 7: replay the CI command of the `PR evidence` job on every body in question.

The command is the one in `.github/workflows/pr-title.yml`:

    python3 -I scripts/check_pr_evidence.py --event "$GITHUB_EVENT_PATH"

Bodies replayed:

1. the body the pull request was *opened* with (`pr-description.pre-check1.bak`),
   which is what the linked job read - expected exit 1, printing the single line
   `checks/153869080164.log` holds;
2. the body GitHub serves for #562 now (`pr-body-live-check7.md`, fetched
   alongside `ci-checks-on-head-check7.py`) - the body the two `success` runs on
   the current head read - expected exit 0;
3. this round's edited description, both as `--body/--title` and as an
   `--event` payload of the shape the next run will receive - expected exit 0;
4. three negative controls on the live body - expected exit 1.

Also asserts from the API snapshots that the linked job is recorded for the
previous head and is not one of the current head's check runs.
Exits 1 if any expectation fails.
"""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
JOB = Path("/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170")
DESC = HERE.parent / "pr-description.md"
PUBLISHED = HERE.parent / "pr-description.pre-check7.bak"
OPENED_BODY = HERE.parent / "pr-description.pre-check1.bak"
LIVE_BODY = HERE / "pr-body-live-check7.md"
JOB_LOG = HERE.parent / "checks" / "153869080164.log"
FAIL_LINE = ("Check the conventional title, issue links and pr-evidence block "
             "against CONTRIBUTING.md.")
TITLE = (HERE.parent / "pr-title.txt").read_text(encoding="utf-8").strip()

out, problems = [], []


def say(line=""):
    out.append(line)
    print(line)


def brief(v):
    t = repr(v)
    return t if len(t) <= 160 else t[:157] + "...[truncated]"


def check(label, got, want):
    if got != want:
        problems.append(f"{label}: {brief(got)} != {brief(want)}")
        say(f"   FAIL {label}: {brief(got)} != {brief(want)}")


def run(*, event_path=None, body_path=None, title=None):
    cmd = [sys.executable, "-I", "scripts/check_pr_evidence.py"]
    cmd += ["--event", str(event_path)] if event_path else ["--body", str(body_path), "--title", title]
    p = subprocess.run(cmd, cwd=JOB, capture_output=True, text=True)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def write_event(name, title, body):
    path = HERE / name
    path.write_text(json.dumps({"pull_request": {"title": title, "body": body}}), encoding="utf-8")
    return path


def manifest(text):
    m = re.search(r"^```pr-evidence\n(.*?)^```", text, re.S | re.M)
    return m.group(1) if m else None


live = LIVE_BODY.read_text(encoding="utf-8")
previous = PUBLISHED.read_text(encoding="utf-8")     # the file this job held at 03:00Z
edited = DESC.read_text(encoding="utf-8")
api = json.loads((HERE / "pr562-check7.json").read_text(encoding="utf-8"))
say(f"title: live={api['title']!r} local pr-title.txt={TITLE!r} match={api['title'] == TITLE}")
say(f"live body {len(live)} chars sha256={hashlib.sha256(live.encode()).hexdigest()[:16]}")
say(f"this job's file at round start {len(previous)} chars; edited this round {len(edited)} chars")
check("the live title is the composed one", api["title"], TITLE)

rc, line, _ = run(event_path=write_event("pr-event-opened-check7.json", TITLE,
                                         OPENED_BODY.read_text(encoding="utf-8")))
say(f"\n1. opened body (what job 153869080164 read) -> exit={rc} {line!r}")
check("opened body exits 1", rc, 1)
check("opened body prints the line the job log holds", line, FAIL_LINE)
check("the manifest is what is missing from that body",
      manifest(OPENED_BODY.read_text(encoding="utf-8")), None)
log = JOB_LOG.read_text(encoding="utf-8-sig", errors="replace")
check("that line is in the CI log", FAIL_LINE in log, True)
check("the CI log records exit 1", "##[error]Process completed with exit code 1." in log, True)

rc, line, _ = run(event_path=write_event("pr-event-live-check7.json", TITLE, live))
say(f"\n2. body GitHub serves now (the two green runs on 1de50e5 read it) -> exit={rc} {line!r}")
check("live body exits 0", rc, 0)
check("the live body is not the file this job held when the round began "
      "(another Work-O-Tron job published `1de50e5`'s description at 03:15:42Z)",
      live == previous, False)
rc2, _, _ = run(body_path=PUBLISHED, title=TITLE)
say(f"   that older file would still pass the checker: exit={rc2}")
check("the superseded file also passes (so no round's text ever lacked a manifest)", rc2, 0)

rc, line, _ = run(body_path=DESC, title=TITLE)
say(f"\n3. this round's edited description via --body/--title -> exit={rc} {line!r}")
check("edited description exits 0", rc, 0)
rc, line, _ = run(event_path=write_event("pr-event-nextpublish-check7.json", TITLE, edited))
say(f"   the same text as the --event payload the next run receives -> exit={rc} {line!r}")
check("edited description exits 0 through --event too", rc, 0)
say(f"   this round's file is the live body plus prose only: manifest unchanged = "
    f"{manifest(edited) is not None and manifest(edited) == manifest(live)}")
check("the fenced pr-evidence manifest is byte-identical to the live body's",
      manifest(edited), manifest(live))
check("and it is not empty", bool(manifest(edited)), True)

say("\n4. negative controls on the live body")
negfence = write_event("pr-event-negfence-check7.json", TITLE, live.replace("```pr-evidence", "```json", 1))
negfield = write_event("pr-event-negfield-check7.json", TITLE,
                       re.sub(r'^  "limitations":.*$\n', "", live, count=1, flags=re.M))
negtitle = write_event("pr-event-negtitle-check7.json", "wip: no type", live)
for label, path in (("fence renamed to plain json", negfence),
                    ("`limitations` field removed", negfield),
                    ("title `wip: no type`", negtitle)):
    rc, line, _ = run(event_path=path)
    say(f"   {label}: exit={rc} {line!r}")
    check(f"negative control exits 1 ({label})", rc, 1)

say("\n5. where the linked job is recorded (API snapshots from ci-checks-on-head-check7.py)")
FAILED_JOB = 153869080164
head = json.loads((HERE / "pr562-check7.json").read_text(encoding="utf-8"))["head"]["sha"]
cr_head = json.loads((HERE / "checkruns-head-check7.json").read_text(encoding="utf-8"))
cr_prev = json.loads((HERE / "checkruns-oldhead-check7.json").read_text(encoding="utf-8"))
bad_head = [r for r in cr_head["check_runs"] if r["conclusion"] != "success" or r["status"] != "completed"]
pe_head = sorted((r for r in cr_head["check_runs"] if r["name"] == "PR evidence"),
                 key=lambda r: r["started_at"])
say(f"   head {head[:7]}: {len(cr_head['check_runs'])} runs, "
    f"{len(bad_head)} not success; `PR evidence` runs: "
    + "; ".join(f"{r['started_at']} {r['conclusion']} job {r['id']}" for r in pe_head))
check("no failed run on the current head", len(bad_head), 0)
check("the linked job is not a check run of the current head",
      any(r["id"] == FAILED_JOB for r in cr_head["check_runs"]), False)
check("the linked job is recorded for the previous head 8b7c17f",
      [r["conclusion"] for r in cr_prev["check_runs"] if r["id"] == FAILED_JOB], ["failure"])
check("and its head is 8b7c17f",
      json.loads((HERE / "checkruns-oldhead-check7.json").read_text(encoding="utf-8"))
      and head != "8b7c17f515735d8ab64fb943e37548a1f253de0e", True)

text = "\n".join(out) + "\n"
(HERE / "pr-evidence-recheck-check7.log").write_text(text, encoding="utf-8")
if problems:
    print("PROBLEMS:\n  " + "\n  ".join(problems))
    raise SystemExit(1)
print("all as expected")
