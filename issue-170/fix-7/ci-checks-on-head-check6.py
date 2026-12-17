#!/usr/bin/env python3
"""Snapshot PR #562's state, its head's check runs and its reviews (round 6).

Same public endpoints as round 5, plus /pulls/562/reviews and the
`PR title` workflow-run list, because round 6 asks who can clear the one
failed run and what a push would cost.  Writes
ci-checks-on-head-check6.txt beside the raw responses
pr562-check6.json, checkruns-head-check6.json,
reviews-562-check6.json and runs-prtitle-check6.json.
Exits non-zero if any expectation in EXPECT is wrong.
"""
import json
import sys
import urllib.request

API = "https://api.github.com/repos/Daxiongmao87/troubadour"
HERE = __file__.rsplit("/", 1)[0]
FAILED_JOB = 153869080164          # the run this review links
NAME = "PR evidence"

# The 12 required_status_checks contexts of .github/rulesets/main.json.
REQUIRED = ["CI no new failures", "release waiver review", "lint", "docs",
            "secrets", "dependencies", "dependency review",
            "conventional title", "PR evidence", "Analyze (python)",
            "Analyze (javascript-typescript)", "Android emulator journey (J13)"]

# What this round claims; every entry is checked and printed.
EXPECT = {
    "head_sha": "8b7c17f515735d8ab64fb943e37548a1f253de0e",
    "mergeable": True,
    "mergeable_state": "clean",
    "pr_evidence_runs": 7,
    "latest_pr_evidence": (153975310709, "success", "2026-12-17T01:55:26Z"),
    "nonsuccess_runs_on_head": [FAILED_JOB],
    "reviews": 0,
}


def get(url):
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "work-o-tron-evidence"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


pr = get(f"{API}/pulls/562")
head = pr["head"]["sha"]
runs = get(f"{API}/commits/{head}/check-runs?per_page=100")
reviews = get(f"{API}/pulls/562/reviews?per_page=100")
wruns = get(f"{API}/actions/runs?per_page=100")

for name, obj in [("pr562-check6.json", pr), ("checkruns-head-check6.json", runs),
                  ("reviews-562-check6.json", reviews), ("runs-prtitle-check6.json", wruns)]:
    with open(f"{HERE}/{name}", "w", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, indent=1))

by = {}
for r in sorted(runs["check_runs"], key=lambda r: r["started_at"]):
    by.setdefault(r["name"], []).append(r)
latest = {n: v[-1] for n, v in by.items()}
nonsuccess = [r for r in runs["check_runs"]
              if r["status"] != "completed" or r["conclusion"] != "success"]
prtitle = [r for r in wruns["workflow_runs"]
           if r["head_sha"] == head
           and r["path"] == ".github/workflows/pr-title.yml"]

lines = [f"GET {API}/pulls/562",
         f"  state={pr['state']} merged={pr['merged']} title={pr['title']}",
         f"  head={head} base={pr['base']['sha']} created={pr['created_at']}",
         f"  updated={pr['updated_at']}  body_chars={len(pr['body'] or '')}",
         f"  mergeable={pr['mergeable']} mergeable_state={pr['mergeable_state']}",
         "",
         f"GET {API}/commits/{head}/check-runs?per_page=100",
         f"  total_count={runs['total_count']}  distinct names={len(by)}",
         "",
         "  latest run per check name (required context marked *):"]
for name in sorted(latest):
    r = latest[name]
    lines.append(f"    {name:40} {r['conclusion'] or r['status']:9} "
                 f"{r['started_at']} job {r['id']}{' *' if name in REQUIRED else ''}")
lines += ["", f"  every run of the name `{NAME}`, oldest first:"]
for r in by[NAME]:
    run_id = r["html_url"].rsplit("/jobs/", 1)[0].rsplit("/runs/", 1)[1]
    lines.append(f"    {r['started_at']} -> {r['completed_at']} {r['conclusion']:8} "
                 f"job {r['id']}  run {run_id}")
lines += ["", f"  runs on this head that are not `success`: {len(nonsuccess)}"]
for r in nonsuccess:
    lines.append(f"    {r['name']} job {r['id']} {r['conclusion']} started {r['started_at']}")
lines += ["",
          f"GET {API}/pulls/562/reviews?per_page=100",
          f"  submitted reviews: {len(reviews)}"
          + ("" if not reviews else " " + ", ".join(f"{r['user']['login']}:{r['state']}"
                                                   for r in reviews)),
          "",
          f"GET {API}/actions/runs?per_page=100 (filtered: pr-title.yml on this head)",
          f"  {len(prtitle)} runs of the `PR title` workflow on {head[:8]}, oldest first:"]
for r in sorted(prtitle, key=lambda r: r["created_at"]):
    lines.append(f"    run {r['id']} event={r['event']} attempt={r['run_attempt']} "
                 f"{r['created_at']} {r['conclusion']}")

checks = [
    ("head sha", head, EXPECT["head_sha"]),
    ("mergeable", pr["mergeable"], EXPECT["mergeable"]),
    ("mergeable_state", pr["mergeable_state"], EXPECT["mergeable_state"]),
    (f"runs of `{NAME}`", len(by[NAME]), EXPECT["pr_evidence_runs"]),
    ("latest PR evidence run",
     (latest[NAME]["id"], latest[NAME]["conclusion"], latest[NAME]["started_at"]),
     EXPECT["latest_pr_evidence"]),
    ("non-success runs on head", sorted(r["id"] for r in nonsuccess),
     sorted(EXPECT["nonsuccess_runs_on_head"])),
    ("submitted reviews", len(reviews), EXPECT["reviews"]),
    ("latest run of every required context",
     {n: latest[n]["conclusion"] for n in REQUIRED if n in latest},
     {n: "success" for n in REQUIRED}),
    ("latest run of every check name",
     {n: v["conclusion"] for n, v in latest.items() if v["conclusion"] != "success"}, {}),
]
lines += ["", "expectations:"]
bad = []
for label, got, want in checks:
    ok = got == want
    bad.append(label) if not ok else None
    lines.append(f"  {'OK  ' if ok else 'FAIL'} {label}: {got}")

text = "\n".join(lines) + "\n"
with open(f"{HERE}/ci-checks-on-head-check6.txt", "w", encoding="utf-8") as fh:
    fh.write(text)
print(text)
if bad:
    print("MISMATCH:", ", ".join(bad))
    raise SystemExit(1)
print("all as expected")
