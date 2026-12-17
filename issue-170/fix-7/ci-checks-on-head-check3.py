#!/usr/bin/env python3
"""Round 3 answer to point check-1: what the checks on PR #562's head say NOW.

Reads only public REST endpoints (no token, read-only) and prints, for head
8b7c17f of Daxiongmao87/troubadour#562: every check run ordered by start time,
the latest conclusion per check name, the required contexts from
.github/rulesets/main.json, and the workflow runs that produced them.
"""
import json
import urllib.request
from collections import OrderedDict
from pathlib import Path

API = "https://api.github.com/repos/Daxiongmao87/troubadour"
HEAD = json.load(urllib.request.urlopen(f"{API}/pulls/562", timeout=30))["head"]["sha"]
RULESET = Path("/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170"
          "/.github/rulesets/main.json")


def get(path):
    req = urllib.request.Request(f"{API}{path}", headers={"User-Agent": "pr-562-evidence"})
    return json.load(urllib.request.urlopen(req, timeout=30))


runs = []
page = 1
while True:
    batch = get(f"/commits/{HEAD}/check-runs?per_page=100&page={page}")
    runs += batch["check_runs"]
    if len(runs) >= batch["total_count"] or not batch["check_runs"]:
        break
    page += 1
runs.sort(key=lambda r: r["started_at"])

latest = OrderedDict()
for r in runs:
    latest[r["name"]] = r

print(f"fetched      : {__import__('datetime').datetime.now(__import__('datetime').timezone.utc):%Y-%m-%dT%H:%M:%SZ}")
print(f"PR #562 head : {HEAD}")
print(f"check runs   : {len(runs)} on this head, {len(latest)} distinct names")
print()
print("== every check run on the head, oldest first ==")
for r in runs:
    print(f"  {r['started_at']}  {r['name']:<32s} {str(r['conclusion']):9s} run={r['id']//1000000}… job={r['id']}")
print()
print("== latest run per check name (what the merge box and the ruleset read) ==")
for name, r in sorted(latest.items()):
    earlier = [x["conclusion"] for x in runs if x["name"] == name][:-1]
    again = f"   (earlier runs of this name: {', '.join(map(str, earlier))})" if earlier else ""
    print(f"  {name:<32s} {str(r['conclusion']):9s} job={r['id']} started={r['started_at']}{again}")
print()
print("== required contexts in .github/rulesets/main.json vs that latest run ==")
try:
    rules = json.loads(RULESET.read_text())["rules"]
    required = [c["context"] for r in rules if r.get("type") == "required_status_checks"
                for c in r["parameters"]["required_status_checks"]]
except (OSError, KeyError, TypeError) as exc:
    required = []
    print(f"  (could not read {RULESET}: {exc})")
for context in required:
    r = latest.get(context)
    state = f"{r['conclusion']} (job {r['id']}, {r['started_at']})" if r else "no check run"
    print(f"  {context:<32s} {state}")
print()
print("== the PR evidence runs on this head, in order ==")
for r in runs:
    if r["name"] == "PR evidence":
        print(f"  job={r['id']} run={r['id']//1000000}… {r['started_at']} -> {r['conclusion']}  {r['html_url']}")
print()
print("== workflow runs on this head ==")
for w in get("/actions/runs?per_page=50")["workflow_runs"]:
    if w["head_sha"] == HEAD:
        print(f"  {w['created_at']}  {w['name']:<24s} {w['event']:<13s} {str(w['conclusion']):9s} run={w['id']} attempt={w['run_attempt']}")
