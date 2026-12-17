#!/usr/bin/env python3
"""Round-6 record of the `release waiver review` check on PR #564.

Reads only public, unauthenticated GitHub REST endpoints and prints what GitHub
records for the job the review point cites, for the same workflow on the same
head sha, and for the pull request itself. Run:

    python3 evidence/waiver-check6.py > evidence/waiver-check-runs-check6.txt
"""
import json
import sys
import urllib.error
import urllib.request

API = "https://api.github.com/repos/Daxiongmao87/troubadour"
CITED_JOB = 154247173544
CITED_RUN = 50036442676
WORKFLOW = 451882434          # .github/workflows/waiver-review.yml
PR = 564
HEAD = "7141bec7069c6bac1a39cb02fafed4941d637b6c"
ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
NEXT = sys.argv[2] if len(sys.argv) > 2 else ""


def get(route):
    request = urllib.request.Request(
        API + route, headers={"Accept": "application/vnd.github+json",
                              "User-Agent": "waiver-check6"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response), response.status
    except urllib.error.HTTPError as error:
        return json.load(error), error.code


def line(*parts):
    print(" ".join(str(p) for p in parts))


body, _ = get("")
line("# release waiver review - live GitHub records for PR #564, head", HEAD[:11])
line("# read unauthenticated from", API, "-", body.get("updated_at") or "github.com")
line("# the review point cites")
line(f"# https://github.com/Daxiongmao87/troubadour/actions/runs/{CITED_RUN}/job/{CITED_JOB}")
line()

line("A. the cited job", CITED_JOB)
job, _ = get(f"/actions/jobs/{CITED_JOB}")
for key in ("status", "conclusion", "started_at", "completed_at", "html_url"):
    line(f"   {key:14s} {job[key]}")
steps = job.get("steps") or []
line(f"   steps          {steps if steps else '[]  <- not one step ran (no checkout, no policy step)'}")
line()

line("B. the same workflow's other jobs on this head sha, newest first")
runs, _ = get(f"/actions/workflows/{WORKFLOW}/runs?head_sha={HEAD}&per_page=20")
for run in runs["workflow_runs"]:
    jobs, _ = get(f"/actions/runs/{run['id']}/jobs")
    for row in jobs["jobs"]:
        line(f"   run {run['id']} job {row['id']} {row['conclusion']:8s} "
             f"{row['started_at']} -> {row['completed_at']} steps="
             f"{sum(1 for s in row['steps'] if s['conclusion'] == 'success')}/"
             f"{len(row['steps'])} ok, {run['html_url']}")
        for step in row["steps"]:
            line(f"       step {step['number']:2d} {step['name'][:52]:52s} "
                 f"{step['conclusion']}  {step['started_at']} -> {step['completed_at']}")
line("   -> the step named in the workflow is 'Check authorship and current owner approval'")
line()

line("B2. every workflow run on this head sha, grouped by workflow file")
import os
import re
allruns, _ = get(f"/actions/runs?head_sha={HEAD}&per_page=100")
by_file = {}
for run in allruns["workflow_runs"]:
    by_file.setdefault(run.get("path") or run["name"], []).append(run)
for path in sorted(by_file):
    runs = sorted(by_file[path], key=lambda r: r["created_at"])
    text = ""
    local = os.path.join(ROOT, path or "")
    if path and os.path.exists(local):
        text = open(local).read()
        on = re.search(r"^on:\n((?:[ ].*\n|\n)*?)(?=^\S)", text, re.M)
        types = re.findall(r"types: \[([^\]]*)\]", on.group(1) if on else "")
        edited = "edited" in " ".join(types)
        group = re.search(r"^concurrency:\n\s+group: (.*)$", text, re.M)
        cancel = bool(re.search(r"cancel-in-progress: true", text))
    else:
        edited, group, cancel = "?", None, False
    line(f"   {path}: {len(runs)} run(s); answers `edited`: {edited}; "
         f"concurrency group: {group.group(1).strip() if group else 'none'}"
         f"{'; cancel-in-progress: true' if cancel else ''}")
    for run in runs:
        line(f"       {run['id']} {run['status']}/{run['conclusion']} "
             f"{run['created_at']} -> {run['updated_at']}")
line("   -> the two files that answer `edited` are the two that ran twice, and of")
line("      those only the one with a concurrency group lost a run to cancellation")
line()

line("C. every check run GitHub lists for this head sha")
checks, _ = get(f"/commits/{HEAD}/check-runs?per_page=100")
rows = [(c["name"], c["status"], c["conclusion"], c["started_at"], c["completed_at"])
        for c in checks["check_runs"]]
for row in sorted(rows):
    line("  ", row)
names = {}
for name, status, conclusion, started, completed in rows:
    key = (name,)
    current = names.get(key)
    if current is None or completed > current[4]:
        names[key] = (name, status, conclusion, started, completed)
line()
line("   rows that are not success :", sorted({r[0] for r in rows if r[2] != "success"}))
line("   latest row per name       :",
     ", ".join(f"{v[0]}={v[2]}" for v in sorted(names.values())))
line("   non-success latest rows   :",
     sorted(v[0] for v in names.values() if v[2] != "success") or "none")
line()

line("D. the pull request, as GitHub's merge box sees it")
pr, _ = get(f"/pulls/{PR}")
line(f"   state={pr['state']} draft={pr['draft']} mergeable={pr['mergeable']} "
     f"mergeable_state={pr['mergeable_state']}")
line(f"   head={pr['head']['sha'][:11]} base={pr['base']['sha'][:11]} "
     f"updated_at={pr['updated_at']}")
ruleset = json.load(open(f"{ROOT}/.github/rulesets/main.json"))
required = sorted({c["context"] for r in ruleset["rules"]
                   if r["type"] == "required_status_checks"
                   for c in r["parameters"]["required_status_checks"]})
line(f"   required contexts checked in (.github/rulesets/main.json): {len(required)}")
for context in required:
    latest = names.get((context,))
    line(f"     {context:34s} latest row = {latest[2] if latest else 'no row'}")
line("   mergeable_state=clean means GitHub itself counts every required context as satisfied")
line()

line("E. the head this round commits, and what GitHub lists for it")
if NEXT:
    nxt, code = get(f"/commits/{NEXT}/check-runs?per_page=100")
    line(f"   head {NEXT}")
    if code == 200:
        line(f"   check rows GitHub lists for it: {nxt['total_count']}")
    else:
        line(f"   GET /commits/{NEXT}/check-runs -> HTTP {code}: "
             f"{nxt.get('message') if isinstance(nxt, dict) else nxt}")
        line("   check rows: none, because the commit is not on GitHub yet")
    line("   (the branch is not pushed from this worktree, so the workflows have not")
    line("    run against it yet; no row of any kind, least of all the cancelled one,")
    line("    belongs to a commit that did not exist when it was cancelled)")
    old, _ = get(f"/actions/runs/{CITED_RUN}")
    line(f"   the cancelled run 50036442676 keeps head_sha {old['head_sha']}")
    line(f"   and conclusion {old['conclusion']}: a finished run never moves to a new commit.")
    line()

line("F. why no log can be attached to the cited job")
logs, code = get(f"/actions/jobs/{CITED_JOB}/logs")
line(f"   GET /actions/jobs/{CITED_JOB}/logs -> HTTP {code}")
line(f"   {logs if isinstance(logs, dict) else 'log bytes (needs admin rights)'}")
