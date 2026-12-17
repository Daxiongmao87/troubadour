#!/usr/bin/env python3
"""Round 7: what the `PR evidence` check looks like on the head GitHub holds now.

Rounds 5 and 6 showed the check green on head `8b7c17f`. Since then a further
commit (`1de50e5`, the reviewer's findings 2-5) moved the head, so this round
re-reads:

* `GET /pulls/562`            - the head, the merge state, the body GitHub serves;
* `GET /commits/<head>/check-runs`  - every check run recorded for the CURRENT head;
* `GET /commits/8b7c17f.../check-runs` - the PREVIOUS head, where the job the
  review links lives;
* `GET /pulls/562/reviews`    - whether a push would discard anything;
* `GET /actions/runs`         - the `PR title` workflow runs on each head, with
  their event and attempt, which is how the linked run can be dated.

Writes the raw JSON beside this file plus ci-checks-on-head-check7.txt.
Exits 1 if any expectation below is wrong, so the numbers cannot drift silently.
"""
import json
import urllib.error
import urllib.request
from collections import defaultdict

API = "https://api.github.com/repos/Daxiongmao87/troubadour"
HERE = "/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/evidence"
FAILED_JOB = 153869080164          # the job this review links
OLD_HEAD = "8b7c17f515735d8ab64fb943e37548a1f253de0e"
NAME = "PR evidence"

# The 12 required_status_checks contexts of .github/rulesets/main.json.
REQUIRED = ["CI no new failures", "release waiver review", "lint", "docs",
            "secrets", "dependencies", "dependency review", "conventional title",
            "PR evidence", "Analyze (python)", "Analyze (javascript-typescript)",
            "Android emulator journey (J13)"]

EXPECT = {}          # filled after the first read; see the printed ASSERT lines


def get(path):
    req = urllib.request.Request(API + path, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "work-o-tron-evidence"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def summarize(runs, label):
    by = defaultdict(list)
    for r in sorted(runs["check_runs"], key=lambda r: r["started_at"]):
        by[r["name"]].append(r)
    latest = {n: v[-1] for n, v in by.items()}
    bad = [r for r in runs["check_runs"]
           if r["status"] != "completed" or r["conclusion"] != "success"]
    lines = [f"{label}: total_count={runs['total_count']} names={len(by)} "
             f"not-success={len(bad)}"]
    for name in sorted(latest):
        r = latest[name]
        lines.append(f"    {name:40} latest {r['conclusion'] or r['status']:9} "
                     f"{r['started_at']} job {r['id']}{' *' if name in REQUIRED else ''}")
    return by, latest, bad, lines


pr = get("/pulls/562")
head = pr["head"]["sha"]
cr_new = get(f"/commits/{head}/check-runs?per_page=100")
cr_old = get(f"/commits/{OLD_HEAD}/check-runs?per_page=100")
reviews = get("/pulls/562/reviews?per_page=100")
try:
    wruns = get("/actions/runs?per_page=100")
except urllib.error.HTTPError as exc:          # anonymous access can be refused
    wruns = {"workflow_runs": [], "total_count": 0, "error": str(exc)}

for name, obj in [("pr562-check7.json", pr), ("checkruns-head-check7.json", cr_new),
                  ("checkruns-oldhead-check7.json", cr_old),
                  ("reviews-562-check7.json", reviews),
                  ("runs-prtitle-check7.json", wruns)]:
    with open(f"{HERE}/{name}", "w", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, indent=1))

by_new, latest_new, bad_new, l_new = summarize(cr_new, f"HEAD {head[:7]}")
by_old, latest_old, bad_old, l_old = summarize(cr_old, f"PREV {OLD_HEAD[:7]}")
open(f"{HERE}/pr-body-live-check7.md", "w", encoding="utf-8").write(pr["body"] or "")

prtitle = [r for r in wruns["workflow_runs"]
           if r["path"] == ".github/workflows/pr-title.yml"
           and r["head_sha"] in (head, OLD_HEAD)]

lines = [f"GET {API}/pulls/562",
         f"  state={pr['state']} merged={pr['merged']} title={pr['title']}",
         f"  head={head} base={pr['base']['sha'][:7]}",
         f"  created={pr['created_at']} updated={pr['updated_at']} "
         f"commits={pr['commits']} files={pr['changed_files']} +{pr['additions']}/-{pr['deletions']}",
         f"  mergeable={pr['mergeable']} mergeable_state={pr['mergeable_state']} "
         f"body_chars={len(pr['body'] or '')}",
         "", "  every commit on the head branch:"]
for c in get(f"/pulls/562/commits?per_page=20"):
    lines.append(f"    {c['sha'][:7]} {c['commit']['message'].splitlines()[0]}")
lines += ["", *l_new]
lines += ["", f"  every run of the name `{NAME}` on the current head, oldest first:"]
for r in by_new.get(NAME, []):
    run_id = r["html_url"].split("/jobs/")[0].rsplit("/runs/", 1)[1]
    lines.append(f"    {r['started_at']} -> {r['completed_at']} {r['conclusion']:8} "
                 f"job {r['id']} run {run_id}")
lines += ["", f"  runs on the current head that are not `success`: {len(bad_new)}"]
for r in bad_new:
    lines.append(f"    {r['name']} job {r['id']} {r['conclusion']} started {r['started_at']}")
lines += ["", *l_old]
lines += ["", f"  is the linked job {FAILED_JOB} one of the current head's runs?  "
        + str(any(r["id"] == FAILED_JOB for r in cr_new["check_runs"]))]
lines += ["  the linked job's own record:",
          f"    {json.dumps({k: v for k, v in next(r for r in cr_old['check_runs'] if r['id'] == FAILED_JOB).items()
                            if k in ('name', 'status', 'conclusion', 'started_at', 'completed_at', 'html_url')})}"]
lines += ["", f"GET {API}/pulls/562/reviews?per_page=100",
          f"  submitted reviews: {len(reviews)}"
          + ("" if not reviews else " " + ", ".join(
              f"{r['user']['login']}:{r['state']}" for r in reviews))]
lines += ["", f"GET {API}/actions/runs?per_page=100 -> .github/workflows/pr-title.yml",
          f"  {len(prtitle)} runs on the current and previous head, oldest first:"]
for r in sorted(prtitle, key=lambda r: r["created_at"]):
    lines.append(f"    run {r['id']} head={r['head_sha'][:7]} event={r['event']} "
                 f"attempt={r['run_attempt']} {r['created_at']} {r['status']}/{r['conclusion']}")

# --- assertions -----------------------------------------------------------
EXPECT = {
    "head": "1de50e5b55a2f35db320dd984f8c2c7c89a7a2bd",
    "mergeable": True, "mergeable_state": "clean",
    "names_on_head": 19, "runs_on_head": 22, "not_success_on_head": 0,
    "pr_evidence_runs_on_head": 2,
    "pr_evidence_latest": (154012861267, "success"),
    "linked_job_on_head": False,
    "pr_evidence_runs_on_prev_head": 8,
    "failed_job_on_prev_head": True,
    "reviews": 0,
    "required_all_success": True,
}
problems = []


def check(label, got, want):
    ok = got == want
    print(("  ok   " if ok else "  FAIL ") + f"{label}: {got!r}" + ("" if ok else f" != {want!r}"))
    if not ok:
        problems.append(label)


print("\nASSERT")
check("head sha", head, EXPECT["head"])
check("mergeable", pr["mergeable"], EXPECT["mergeable"])
check("mergeable_state", pr["mergeable_state"], EXPECT["mergeable_state"])
check(f"check names on head", len(by_new), EXPECT["names_on_head"])
check(f"check runs on head", len(cr_new["check_runs"]), EXPECT["runs_on_head"])
check(f"runs on head not success", len(bad_new), EXPECT["not_success_on_head"])
check(f"`{NAME}` runs on head", len(by_new.get(NAME, [])), EXPECT["pr_evidence_runs_on_head"])
check("`PR evidence` latest run on head",
      (latest_new[NAME]["id"], latest_new[NAME]["conclusion"]), EXPECT["pr_evidence_latest"])
check(f"linked job {FAILED_JOB} present on head",
      any(r["id"] == FAILED_JOB for r in cr_new["check_runs"]), EXPECT["linked_job_on_head"])
check(f"`PR evidence` runs on previous head", len(by_old[NAME]), EXPECT["pr_evidence_runs_on_prev_head"])
check(f"linked job recorded on previous head",
      any(r["id"] == FAILED_JOB for r in cr_old["check_runs"]), EXPECT["failed_job_on_prev_head"])
check("submitted reviews", len(reviews), EXPECT["reviews"])
check("every required context green on head",
      all(latest_new[c]["conclusion"] == "success" for c in REQUIRED if c in latest_new),
      EXPECT["required_all_success"])
check("all 12 required contexts are reported",
      sum(1 for c in REQUIRED if c in latest_new), 12)

text = "\n".join(lines) + "\n\nASSERT\n"
with open(f"{HERE}/ci-checks-on-head-check7.txt", "w", encoding="utf-8") as fh:
    fh.write(text)
print(text[-1:] if text.endswith("\n") else "")
if problems:
    print("PROBLEMS:\n  " + "\n  ".join(problems))
    raise SystemExit(1)
print("all as expected")
