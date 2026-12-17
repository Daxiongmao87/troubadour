#!/usr/bin/env python3
"""Snapshot the check runs GitHub records for PR #562's head commit (round 5).

Reads only the public API; writes ci-checks-on-head-check5.txt plus the raw
responses pr562-check5.json and checkruns-head-check5.json, which
pr-evidence-recheck-check5.py replays against.
"""
import json
import urllib.request

API = "https://api.github.com/repos/Daxiongmao87/troubadour"
HERE = __file__.rsplit("/", 1)[0]


def get(url):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "work-o-tron-evidence"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


pr = get(f"{API}/pulls/562")
head = pr["head"]["sha"]
runs = get(f"{API}/commits/{head}/check-runs?per_page=100")
open(f"{HERE}/pr562-check5.json", "w").write(json.dumps(pr, indent=1))
open(f"{HERE}/checkruns-head-check5.json", "w").write(json.dumps(runs, indent=1))

out = [f"GET {API}/pulls/562",
       f"  state={pr['state']} merged={pr['merged']} title={pr['title']}",
       f"  head={head} base={pr['base']['sha']} created={pr['created_at']} "
       f"updated={pr['updated_at']}",
       f"  mergeable={pr['mergeable']} mergeable_state={pr['mergeable_state']}",
       "", f"GET {API}/commits/{head}/check-runs?per_page=100",
       f"  total_count={runs['total_count']}"]
by = {}
for r in sorted(runs["check_runs"], key=lambda r: r["started_at"]):
    by.setdefault(r["name"], []).append(r)
out.append("\n  latest run per check name:")
for name in sorted(by):
    latest = by[name][-1]
    out.append(f"    {name:<34} {len(by[name])} run(s)  latest {latest['started_at']} "
               f"{latest['conclusion']}  job {latest['id']}")
out.append("\n  all 'PR evidence' runs, oldest first:")
for r in by["PR evidence"]:
    out.append(f"    {r['started_at']} {r['conclusion']:<8} job {r['id']} {r['details_url']}")
out.append("\n  non-success runs on this head:")
for r in runs["check_runs"]:
    if r["conclusion"] not in ("success", "skipped"):
        out.append(f"    {r['name']} job {r['id']} {r['started_at']} {r['conclusion']} "
                   f"{r['details_url']}")
text = "\n".join(out) + "\n"
open(f"{HERE}/ci-checks-on-head-check5.txt", "w").write(text)
print(text, end="")
